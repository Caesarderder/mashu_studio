"""全机只跑一份全量单测的锁（#53）。

12-12 实测：各个 worktree 里同时有六七份全量单测在跑，load 50–90，互相拖慢、还造成超时误报。
f2b6d29 的锁只在 .mashu/check.sh 里，执行者直接敲 python3 -m unittest discover -s tests 就绕过了。

- 锁文件：MASHU_CHECK_LOCK，默认 /tmp/mashu-check.lock（flock，进程退出自动释放；不会被子进程继承）。
- 拿到锁后在 <锁>.holder 写下持有者（pid、目录、命令、开始时间）；排队的人读它，打印「前面是谁在跑」。
- 拿到锁的进程设 MASHU_CHECK_LOCKED=1，子进程（check.sh 里的分模块 discover 等）不再重复排队。

入口：
  bin/mashu-dev test [unittest 参数]      带锁 + nice 10 跑单测（不带参数 = 下一行的全量并行）
  python3 mashu/testlock.py --suite [目录]  带锁全量并行（#59，check.sh 也用它）：按测试类切块、最慢的先跑，打印总耗时
  python3 mashu/testlock.py -- <命令…>     给任意命令加这把锁（check.sh 用）
  tests/test_00_lock.py                    全量 discover 时在导入阶段自己排队拿锁，直接敲 unittest 也绕不过；只跑单个模块（-p / 指定模块）不排队

只用标准库。
"""
import fcntl
import json
import os
import signal
import subprocess
import sys
import tempfile
import time
import uuid
from pathlib import Path

try:
    from . import check_result
except ImportError:
    import check_result

DEFAULT_LOCK = '/tmp/mashu-check.lock'
_HELD = []          # 拿到锁的 fd 留在进程里直到退出


def lock_path():
    return os.environ.get('MASHU_CHECK_LOCK') or DEFAULT_LOCK


def holder_path(lock=None):
    return (lock or lock_path()) + '.holder'


def read_holder(lock=None):
    """当前持有者信息；文件不在、坏了、持有进程已经不在都返回 None。"""
    try:
        with open(holder_path(lock)) as fh:
            info = json.load(fh)
        os.kill(int(info['pid']), 0)
        return info
    except (OSError, ValueError, KeyError, TypeError):
        return None


def queue_dir(lock=None):
    """排队登记目录（#60 C）：每个排队的进程放一个 <pid>.json，拿到锁或退出就删。调度器据此判断「这个会话在等测试锁」，不当空闲收工。"""
    return (lock or lock_path()) + '.queue'


def _whoami():
    return dict(pid=os.getpid(), cwd=os.getcwd(), cmd=' '.join(sys.argv)[:300], since=time.time(),
                session=os.environ.get('MASHU_SESSION') or '')


def _enqueue(lock):
    path = os.path.join(queue_dir(lock), f'{os.getpid()}.json')
    try:
        os.makedirs(queue_dir(lock), exist_ok=True)
        with open(path, 'w') as fh:
            json.dump(_whoami(), fh)
    except OSError:
        return None
    return path


def _dequeue(path):
    if path:
        try:
            os.unlink(path)
        except OSError:
            pass


def _alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, ValueError, TypeError):
        return False


def lock_held(lock=None):
    """锁现在有没有人拿着（试拿共享锁，拿到就马上放）。holder 文件拿完锁不删，pid 还可能被复用，只看 pid 活着不够。"""
    try:
        fd = os.open(lock or lock_path(), os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_SH | fcntl.LOCK_NB)
        fcntl.flock(fd, fcntl.LOCK_UN)
        return False
    except BlockingIOError:
        return True
    finally:
        os.close(fd)


def waiting_and_running(lock=None):
    """全机测试锁的持有者 + 排队者（进程还活着的）：[dict(pid, cwd, cmd, since, session, state=running|queued)]。
    死掉的排队登记顺手清掉；锁没人拿着时 holder 文件是上一个持有者留下的，不算。"""
    out = []
    holder = read_holder(lock)
    if holder and lock_held(lock):
        out.append(dict(holder, state='running'))
    qd = queue_dir(lock)
    try:
        names = os.listdir(qd)
    except OSError:
        names = []
    for name in names:
        if not name.endswith('.json'):
            continue
        path = os.path.join(qd, name)
        try:
            with open(path) as fh:
                info = json.load(fh)
        except (OSError, ValueError):
            continue
        if not _alive(info.get('pid')):
            _dequeue(path)
            continue
        out.append(dict(info, state='queued'))
    return out


def describe(info):
    if not info:
        return '另一份检查'
    mins = max(0, int((time.time() - float(info.get('since') or time.time())) / 60))
    return f'pid {info.get("pid")}（已跑 {mins} 分钟）在 {info.get("cwd")} 跑：{str(info.get("cmd"))[:120]}'


def _say(text):
    print(text, flush=True)


def _mark_started():
    """告诉外层（发布门禁）「锁拿到了、检查真正开始跑」：门禁的超时从这一刻起算，排队不算。"""
    mark = os.environ.get('MASHU_CHECK_STARTED_FILE')
    if mark:
        try:
            with open(mark, 'w') as fh:
                fh.write(str(time.time()))
        except OSError:
            pass


def acquire(label='', say=_say, lock=None, poll=0.5):
    """拿全机锁，拿不到就排队（打印前面是谁在跑）。已经持有（MASHU_CHECK_LOCKED=1）就直接返回 None。
    返回 fd；调用方一直持有到进程结束。"""
    if os.environ.get('MASHU_CHECK_LOCKED') == '1':
        _mark_started()
        return None
    lock = lock or lock_path()
    fd = os.open(lock, os.O_CREAT | os.O_RDWR, 0o666)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        info = None
        for _ in range(20):                  # 持有者刚拿到锁、还没来得及写 holder 文件：等它一会儿再读
            info = read_holder(lock)
            if info:
                break
            time.sleep(0.1)
        mine = _enqueue(lock)          # 先登记再打印：调度器看到登记就知道这个会话在等测试，不当空闲收工（#60 C）
        t0, last = time.time(), time.time()
        try:
            say(f'另一份检查在跑，排队中。前面：{describe(info)}')
            while True:
                try:
                    fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                    break
                except BlockingIOError:
                    time.sleep(poll)
                    if time.time() - last >= 60:
                        last = time.time()
                        say(f'仍在排队（已等 {int((time.time() - t0) / 60)} 分钟）。前面：{describe(read_holder(lock))}')
        finally:
            _dequeue(mine)
        say(f'排到了（等了 {int(time.time() - t0)} 秒）')
    try:
        with open(holder_path(lock), 'w') as fh:
            json.dump(dict(_whoami(), cmd=label or ' '.join(sys.argv)), fh)
    except OSError:
        pass
    _HELD.append(fd)
    os.environ['MASHU_CHECK_LOCKED'] = '1'
    _mark_started()
    return fd


def is_full_discover(argv):
    """argv 是不是「跑全部测试」：python -m unittest 不带模块，或 discover 且没有 -p / --pattern。"""
    args = [a for a in argv[1:]]
    if '-p' in args or any(a.startswith('--pattern') for a in args) or any(a.startswith('-p') and len(a) > 2 and not a.startswith('--') for a in args):
        return False
    pos = []
    skip = False
    for a in args:
        if skip:
            skip = False
            continue
        if a in ('-s', '--start-directory', '-t', '--top-level-directory', '-k'):
            skip = True
            continue
        if a.startswith('-'):
            continue
        pos.append(a)
    return not pos or pos[0] == 'discover'


def run(cmd, nice=10):
    """持锁跑命令（nice 降优先级），转发 SIGINT / SIGTERM，返回退出码。"""
    acquire(' '.join(cmd))
    proc = subprocess.Popen(['nice', '-n', str(nice), *cmd], env=dict(os.environ, MASHU_CHECK_LOCKED='1'))

    def fwd(signum, _frame):
        if proc.poll() is None:
            proc.send_signal(signum)
    for sig in (signal.SIGTERM, signal.SIGINT):
        signal.signal(sig, fwd)
    return proc.wait()


# ---------------------------------------------------------------- 全量并行（#59）
# 全量单测按「测试类」切块、按上次耗时最长的先跑（LPT），限量并行 + nice 10。check.sh 与 bin/mashu-dev test（不带参数）共用。
# 耗时记在 MASHU_TEST_DURATIONS（默认 /tmp/mashu-test-durations.json，各 worktree 共用），没记录的按每个用例 0.5 秒估。
SUITE_BUDGET = 180            # 用户 12-12 规定：全量 ≤ 3 分钟
SLOW_TEST = 5.0               # 单个用例超过这个秒数就列出来
_UNIT_SPLIT = 20.0            # 一个测试类估计超过这个秒数就按用例再切
_SMALL_CLASS = 3.0            # 同一模块里估计不到这个秒数的类合成一块跑（省进程启动）

_LIST_SRC = r'''
import json, sys, unittest
sys.path.insert(0, sys.argv[1])
def walk(s):
    for t in s:
        if isinstance(t, unittest.TestSuite):
            yield from walk(t)
        else:
            yield t.id()
s = unittest.defaultTestLoader.discover(sys.argv[1], pattern='test*.py', top_level_dir=sys.argv[1])
print(json.dumps(list(walk(s))))
'''
_RUN_SRC = ('import sys, unittest; sys.path.insert(0, sys.argv[1]); '
            "unittest.main(module=None, argv=['unittest', '--durations', '0', *sys.argv[2:]])")


def durations_path():
    return os.environ.get('MASHU_TEST_DURATIONS') or '/tmp/mashu-test-durations.json'


def _load_durations():
    try:
        with open(durations_path()) as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _save_durations(new):
    d = _load_durations()
    d.update(new)
    tmp = durations_path() + f'.{os.getpid()}'
    try:
        with open(tmp, 'w') as fh:
            json.dump(d, fh)
        os.replace(tmp, durations_path())
    except OSError:
        pass


def plan_units(ids, known, default=0.5):
    """把用例 id 切成并行单元：[(估计秒数, 显示名, [id…])]，估计最长的在前。
    同模块的小类合成一块；估计超过 _UNIT_SPLIT 的类按用例切成约 _UNIT_SPLIT/2 一块。"""
    classes = {}
    for tid in ids:
        mod, _, rest = tid.partition('.')
        cls = rest.rsplit('.', 1)[0] if '.' in rest else rest
        classes.setdefault((mod, cls), []).append(tid)
    units, small = [], {}
    for (mod, cls), tids in classes.items():
        est = [float(known.get(t, default)) for t in tids]
        total = sum(est)
        if total < _SMALL_CLASS:
            small.setdefault(mod, []).append((total, tids))
            continue
        if total <= _UNIT_SPLIT:
            units.append((total, f'{mod}.{cls}', tids))
            continue
        chunk, secs, part = [], 0.0, 1
        for t, e in sorted(zip(tids, est), key=lambda x: -x[1]):
            chunk.append(t)
            secs += e
            if secs >= _UNIT_SPLIT / 2:
                units.append((secs, f'{mod}.{cls}#{part}', chunk))
                chunk, secs, part = [], 0.0, part + 1
        if chunk:
            units.append((secs, f'{mod}.{cls}#{part}', chunk))
    for mod, parts in small.items():
        units.append((sum(p[0] for p in parts), mod, [t for p in parts for t in p[1]]))
    units.sort(key=lambda u: (-u[0], u[1]))
    return units


def _fail_blocks(out):
    """每个失败用例的 unittest 块（FAIL/ERROR 头 + 断言全文），不截断；拿不到块时返回空列表。"""
    import re
    sep = '=' * 70
    parts = ('\n' + out).split('\n' + sep + '\n')
    blocks = []
    for p in parts[1:]:
        if not re.match(r'(FAIL|ERROR): ', p):
            continue
        blocks.append(sep + '\n' + re.split(r'\n-{70}\nRan ', p)[0].rstrip('\n'))
    return blocks


def default_jobs():
    raw = os.environ.get('MASHU_TEST_JOBS', '').strip()
    if raw:
        return max(1, int(raw))
    return min(4, max(1, (os.cpu_count() or 2) // 2))


def _suite_env():
    env = {k: v for k, v in os.environ.items() if k not in check_result.SUITE_DROP}
    if env.get('PYTHONPYCACHEPREFIX'):
        env.pop('PYTHONDONTWRITEBYTECODE', None)
    else:
        env['PYTHONDONTWRITEBYTECODE'] = '1'
    return dict(env, MASHU_CHECK_LOCKED='1', MASHU_NO_BG_REFRESH='1')


def suite(start='tests', jobs=None, say=_say, budget=SUITE_BUDGET, *, pass_fds=()):
    """全量并行跑 start 目录下的单测。返回退出码；打印总数、失败全文、总耗时（超 budget 警告）和超过 SLOW_TEST 秒的用例。"""
    import concurrent.futures
    import re
    t0 = time.time()
    start = os.path.abspath(start)
    try:
        jobs = jobs or default_jobs()
    except ValueError:
        say(f'ERROR 非法 MASHU_TEST_JOBS={os.environ.get("MASHU_TEST_JOBS")!r}')
        return 2
    env = _suite_env()
    p = subprocess.run([sys.executable, '-c', _LIST_SRC, start], capture_output=True, text=True, env=env,
                       pass_fds=pass_fds)
    try:
        ids = json.loads(p.stdout.strip().splitlines()[-1])
    except (ValueError, IndexError):
        say(p.stdout + p.stderr)
        say('ERROR 列不出单测（导入失败？见上）')
        return 1
    if not ids:
        say(f'ERROR 未找到 {start}/test_*.py')
        return 1
    loaders = [t for t in ids if t.startswith('unittest.loader.')]       # 导入失败的模块：discover 给的是占位用例
    ids = [t for t in ids if t not in loaders]
    known = _load_durations()
    units = plan_units(ids, known)
    mods = {t.split('.', 1)[0] for t in ids}

    def run_unit(u):
        est, name, tids = u
        a = time.time()
        r = subprocess.run(['nice', '-n', '10', sys.executable, '-c', _RUN_SRC, start, *tids],
                           stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True, env=env,
                           cwd=os.path.dirname(start), pass_fds=pass_fds)
        return name, r.returncode, r.stdout or '', time.time() - a

    results = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=max(1, min(jobs, len(units)))) as ex:
        for fut in concurrent.futures.as_completed([ex.submit(run_unit, u) for u in units]):
            results.append(fut.result())
    total, failed, seen, slow = 0, [], {}, []
    for name, rc, out, _secs in sorted(results):
        m = re.findall(r'^Ran (\d+) tests? in ', out, flags=re.M)
        total += int(m[-1]) if m else 0
        for secs, tid in re.findall(r'^([\d.]+)s\s+\S+ \(([^)]+)\)', out, flags=re.M):
            seen[tid] = float(secs)
            if float(secs) > SLOW_TEST:
                slow.append((float(secs), tid))
        if rc != 0:
            failed.append((name, out))
    if seen:
        _save_durations(seen)
    wall = time.time() - t0
    if failed:
        for name, out in failed:
            say(f'---------- {name} ----------')
            blocks = _fail_blocks(out)
            if blocks:
                say('\n'.join(blocks))
                say(f'---------- {name} 失败用例 {len(blocks)} 个（全文如上）----------')
            else:
                say('\n'.join(out.splitlines()[-60:]))
    say(f'Ran {total} tests（{len(mods)} 个模块，并发上限 {jobs}，nice 10）')
    if slow:
        slow.sort(reverse=True)
        say(f'慢用例（单个超过 {SLOW_TEST:g} 秒，{len(slow)} 个）：' + '；'.join(f'{t} {s:.1f}s' for s, t in slow[:10]))
    load = os.getloadavg()[0] if hasattr(os, 'getloadavg') else 0
    say(f'全量单测耗时 {wall:.0f} 秒（上限 {budget} 秒；load {load:.1f}，{os.cpu_count()} 核）')
    if wall > budget:
        say(f'WARN 全量单测 {wall:.0f} 秒，超过 {budget} 秒规定：交付前先把慢用例提速，或者看看负载是不是太高')
    if loaders:
        say('ERROR 导入失败的测试模块：' + ' '.join(t.rsplit('.', 1)[-1] for t in loaders) + \
            '（单独跑 python3 -m unittest discover -s tests -p <模块>.py 看报错）')
    if failed or loaders:
        say('ERROR 麻薯单测失败：' + ' '.join(n for n, _ in failed))
        return 1
    say('OK')
    return 0


def _suite_metrics(record, requested, shared=False):
    mark = os.environ.get('MASHU_CHECK_METRICS_FILE')
    if mark:
        check_result.write(mark, dict(
            attempt=record.get('attempt'), key=record.get('key'), shared=shared,
            queue_seconds=round(max(0, min(record['started'], time.time()) - requested), 3),
            wall_seconds=round(time.time() - max(requested, record['started']), 3),
            reported_at=time.time(),
            suite_seconds=record['suite_seconds'], status=record['status'],
        ))


def run_suite(start='tests', *, serial=False, strict=False):
    requested = time.time()
    try:
        entered = float(os.environ.get('MASHU_CHECK_REQUESTED_AT') or requested)
    except ValueError:
        entered = requested
    if not requested - 3600 <= entered <= requested:
        entered = requested
    fingerprint = check_result.identity(start, serial)

    def finish(record, shared=False):
        _suite_metrics(record, requested, shared)
        return record['rc'] or int(strict and record['status'] == 'over_budget')

    def perform(group=None):
        # acquire() 标记开始，旧版发布检查也可以读取。
        inherited = os.environ.get('MASHU_CHECK_LOCKED') == '1'
        fd = acquire('全量单测 ' + os.getcwd())
        started = time.time()
        if group:
            group.update(started=started, state='running')
        pass_fds = tuple(f for f in (fd, group.lease.fileno() if group else None) if f is not None)
        output = []

        def say(line):
            output.append(line)
            _say(line)

        try:
            with tempfile.TemporaryDirectory(prefix='mashu-check-gemini.') as temp:
                defaults = {'MASHU_AGY_HOOKS': f'{temp}/hooks.json',
                            'MASHU_GEMINI_HOME': f'{temp}/antigravity-cli',
                            'PYTHONPYCACHEPREFIX': f'{temp}/bytecode'}
                original = {k: os.environ.get(k) for k in defaults
                            if k == 'PYTHONPYCACHEPREFIX' or not os.environ.get(k)}
                os.environ.update({k: defaults[k] for k in original})
                try:
                    if serial:
                        env = _suite_env()
                        run = subprocess.run(['nice', '-n', '10', sys.executable, '-m', 'unittest',
                                              'discover', '-s', start], env=env, text=True,
                                             stdout=subprocess.PIPE, stderr=subprocess.STDOUT, pass_fds=pass_fds)
                        rc = run.returncode
                        say(run.stdout)
                    else:
                        rc = suite(start, say=say, pass_fds=pass_fds)
                finally:
                    for key, value in original.items():
                        if value is None:
                            os.environ.pop(key, None)
                        else:
                            os.environ[key] = value
        finally:
            if not inherited:
                os.environ.pop('MASHU_CHECK_LOCKED', None)
        seconds = round(time.time() - started, 3)
        status = 'failed' if rc else 'over_budget' if seconds > SUITE_BUDGET else 'passed'
        if status == 'over_budget':
            say(f'全量单测耗时 {seconds:.3f} 秒，超过 {SUITE_BUDGET} 秒，未达标')
        record = dict(rc=rc, status=status, started=started, suite_seconds=seconds, finished=time.time())
        if group:
            # 等锁或执行期间工作区、解释器或环境有变化时，已登记的调用方各自重跑。
            state = 'finished' if check_result.identity(start, serial) == fingerprint else 'invalidated'
            group.update(**record, state=state, output=output if state == 'finished' else [])
            return finish(dict(check_result.read(group.path), **record))
        attempt = uuid.uuid4().hex
        return finish(dict(record, attempt=attempt))

    if not fingerprint:
        return perform()
    with check_result.Group(lock_path(), fingerprint) as group:
        if group.claim(entered):
            return perform(group)
        _say('同一提交和检查环境已有全量，等待共享结果')
        registration = _enqueue(lock_path())
        try:
            result = group.result(_mark_started)
        finally:
            _dequeue(registration)
        if result and check_result.identity(start, serial) == fingerprint:
            for line in result['output']:
                _say(line)
            return finish(result, shared=True)
    _say('原检查已退出或环境有变化，重新登记全量')
    return run_suite(start, serial=serial, strict=strict)


if __name__ == '__main__':
    argv = sys.argv[1:]
    if argv[:1] == ['--suite']:
        sys.exit(run_suite(*(argv[1:2] or ['tests']), serial='--serial' in argv[2:],
                           strict='--strict-budget' in argv[2:]))
    if argv[:1] == ['--']:
        argv = argv[1:]
    if not argv:
        print('用法：python3 mashu/testlock.py -- <命令…>', file=sys.stderr)
        sys.exit(2)
    sys.exit(run(argv))
