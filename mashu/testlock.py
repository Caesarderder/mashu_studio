"""全机只跑一份全量单测的锁（#53）。

12-12 实测：各个 worktree 里同时有六七份全量单测在跑，load 50–90，互相拖慢、还造成超时误报。
f2b6d29 的锁只在 .mashu/check.sh 里，执行者直接敲 python3 -m unittest discover -s tests 就绕过了。

- 锁文件：MASHU_CHECK_LOCK，默认 /tmp/mashu-check.lock（flock，进程退出自动释放；不会被子进程继承）。
- 拿到锁后在 <锁>.holder 写下持有者（pid、目录、命令、开始时间）；排队的人读它，打印「前面是谁在跑」。
- 拿到锁的进程设 MASHU_CHECK_LOCKED=1，子进程（check.sh 里的分模块 discover 等）不再重复排队。

入口：
  bin/mashu-dev test [unittest 参数]      带锁 + nice 10 跑单测（不带参数 = discover -s tests）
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
import time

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


if __name__ == '__main__':
    argv = sys.argv[1:]
    if argv[:1] == ['--']:
        argv = argv[1:]
    if not argv:
        print('用法：python3 mashu/testlock.py -- <命令…>', file=sys.stderr)
        sys.exit(2)
    sys.exit(run(argv))
