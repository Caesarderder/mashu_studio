"""自迭代闭环（#55）：分流、落实挂号与守护、复发归并与迁移、独立复核、周卡。

状态机（status 是决定，stage 是闭环位置，由 item_stage 现算）：
  待定 →（分流 route）→ 主脑直接处理 / 周卡给用户 →（决定）→ 采纳 / 不采纳 / 已覆盖 / 过时
  采纳 / 已覆盖 → 待挂号（没功能号或提交号）→ 待落实（功能没做完 / 没合回 / 没上线）→ 待守护（上线了但没有守护）
  → 已落实（落实时间 landed_at 起才验效）→ 生效 / 复发 / 未见效 / 看不出
复发不新建条目：在原条目上累加 recur_count、追加证据、回到待定。
selfiter.py 只做入口，这里不被 studio 直接引用；本模块在函数里 import selfiter，避免循环。
"""
import datetime
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import traceback

import studio
from studio import cfg, one, rows

ROUTES = ('主脑', '用户')
STAGES = ('待定', '待挂号', '待落实', '待守护', '已落实', '验效中', '生效', '复发', '未见效', '看不出', '已关闭')
SCOPE_FIXED = ('麻薯', '网页', 'agent team', '网关')
USER_ROUTE_WORDS = ('删除', '删掉', '删去', '界面', '用户可见', '费用', '预算', '付费', '收费', '方向', '取消', '权限', '放权', '守则',
                    '改人格', '人格', '改名')
# 自产事件：自迭代机制自己发出的事件，不能当「生效信号」（#213）：拿它验效等于自己给自己判分
SELF_EVENTS = ('incident', 'selfiter-landed', 'selfiter-weekly', 'selfiter-review', 'selfiter-migrate', 'self-iterate',
               'selfiter-regress')
SELF_AUDIT_PREFIX = 'self-iterate'


def si():
    import selfiter
    return selfiter


def _git(repo, *args, timeout=20):
    try:
        r = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, timeout=timeout)
        return r.returncode, (r.stdout or '').strip(), (r.stderr or '').strip()
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, '', str(exc)


def repo_root():
    return Path(studio.CONTENT)


def live_sha():
    """线上快照正在跑的 sha；测试里可替换。拿不到返回空（开发环境没有快照）。"""
    try:
        return studio._live_runtime_sha() or ''
    except Exception:
        return ''


# ---------- 表与迁移 ----------

def ensure(conn):
    """ensure_tables 末尾调用：补回填（并进 #N → feature）、记闭环起点（旧条目不套守护门槛）。"""
    since = studio.meta_get(conn, 'selfiter_loop_since')
    if since is None:
        studio.meta_set(conn, 'selfiter_loop_since', time.time())
    changed = False
    for x in rows(conn, 'SELECT id, note FROM self_iterate_items WHERE status IN ("采纳","已覆盖") AND (feature IS NULL OR feature="") '
                        'AND (commit_sha IS NULL OR commit_sha="") AND note LIKE "%并进%"'):
        ref = parse_feature(x['note'])
        if ref:
            conn.execute('UPDATE self_iterate_items SET feature=? WHERE id=?', (feature_text(*ref), x['id']))
            changed = True
    if changed:
        conn.commit()


def loop_since(conn):
    try:
        return float(studio.meta_get(conn, 'selfiter_loop_since') or 0)
    except ValueError:
        return 0.0


# ---------- 功能号 / 提交号 ----------

_FEAT_ANY = re.compile(r'(?:并进\s*)?(?:(麻薯|mashu|cysj|caesar[-_]?games|caesar)\s*)?#(\d+)', re.I)


def parse_feature(text):
    """「#55」「mashu#55」「并进麻薯 #55」「55」→ (film_id, num)；认不出返回 None。项目别名沿用 selfiter._FEAT_FILM（测试里可替换）。"""
    t = str(text or '').strip()
    if not t:
        return None
    if t.isdigit():
        return ('mashu', int(t))
    m0 = re.fullmatch(r'([A-Za-z0-9_-]+)\s*#(\d+)', t)                  # 存储格式「项目编号#N」，项目编号可以是任意登记过的项目
    if m0:
        name = m0.group(1).lower()
        return (si()._FEAT_FILM.get(name.replace('_', '-').split('-')[0], m0.group(1)) if name in ('mashu', 'cysj', 'caesar', 'caesar-games')
                or name.split('-')[0] in si()._FEAT_FILM else m0.group(1), int(m0.group(2)))
    m = _FEAT_ANY.search(t)
    if not m:
        return None
    name = (m.group(1) or '麻薯').lower().replace('_', '-').split('-')[0]
    film = si()._FEAT_FILM.get(name, name if name in ('mashu', 'cysj') else 'mashu')
    return (film, int(m.group(2)))


def feature_text(film_id, num):
    return f'{film_id}#{num}'


def resolve_feature(conn, ref):
    """(film_id, num) → dict(film, key, data, label)；找不到抛 ValueError。"""
    film_id, num = ref
    f = studio.one(conn, 'SELECT * FROM films WHERE id=?', film_id)
    seq = studio.one(conn, 'SELECT key FROM sequences WHERE film_id=? AND num=?', film_id, num)
    if not f or not seq:
        raise ValueError(f'找不到功能 {film_id} #{num}（mashu status 看现有功能；直接提交的写 --commit <sha>）')
    return dict(film=f, key=seq['key'], data=studio.seq_state(f, seq['key']), label=f'{film_id} #{num}')


# #60 E：跨项目挂号。--commit / --guard 可以写「<项目>:<sha>」「<项目>:<路径>」，项目按 mashu status 的项目 key 解析
# （也认 _ / - 互换和仓库目录名，如 caesar_games → caesar-games）；不带前缀仍按麻薯仓库。存储时保留前缀（项目 key 规范化）。
_PROJ_PREFIX = re.compile(r'([A-Za-z0-9][A-Za-z0-9_.-]*):(?!:)(.+)', re.S)


def resolve_project(name):
    """项目名 → films 行（id 精确、_/- 互换、仓库目录名都认）；找不到返回 None。"""
    name = str(name or '').strip()
    if not name:
        return None
    conn = studio.db()
    try:
        fs = rows(conn, 'SELECT * FROM films')
    finally:
        conn.close()
    norm = lambda t: str(t or '').lower().replace('_', '-')
    for f in fs:
        if f['id'] == name:
            return f
    for f in fs:
        if norm(f['id']) == norm(name) or norm(Path(f.get('path') or '').name) == norm(name):
            return f
    return None


def split_project(text):
    """「项目:其余」→ (films 行 / None, 其余, 前缀原文)。没有项目前缀返回 (None, 原文, '')；
    前缀像项目名但没登记过抛 ValueError（不当成麻薯仓库里的路径，免得挂到错的仓库）。"""
    t = str(text or '').strip()
    m = _PROJ_PREFIX.fullmatch(t)
    if not m or '/' in m.group(1):
        return None, t, ''
    f = resolve_project(m.group(1))
    if not f:
        raise ValueError(f'找不到项目 {m.group(1)}（写 mashu status 里的项目 key，如 caesar-games:<sha>）')
    return f, m.group(2).strip(), m.group(1)


def project_root(f):
    """项目仓库根；麻薯自己（或没给项目）用 repo_root()。"""
    if not f or _same_repo(f.get('path') or ''):
        return repo_root()
    return Path(f['path'])


def _commit_in(repo, sha):
    if not re.fullmatch(r'[0-9a-fA-F]{7,40}', str(sha or '')):
        return None
    rc, out, _ = _git(repo, 'rev-parse', '--verify', '--quiet', f'{sha}^{{commit}}')
    return out if rc == 0 and out else None


def commit_exists(sha):
    """提交号 → 完整 sha（不带前缀）或「项目:完整 sha」（跨项目）；找不到返回 None，项目没登记抛 ValueError。"""
    f, rest, _ = split_project(sha)
    full = _commit_in(project_root(f), rest)
    if not full:
        return None
    return f'{f["id"]}:{full}' if f and not _same_repo(f.get('path') or '') else full


def is_ancestor(sha, tip, repo=None):
    rc, _, _ = _git(repo or repo_root(), 'merge-base', '--is-ancestor', sha, tip)
    return rc == 0


# ---------- 落实判定 ----------

def _same_repo(path):
    try:
        return Path(path).resolve() == repo_root().resolve()
    except OSError:
        return False


def _newest(repo, shas):
    shas = [s for s in shas if s]
    if len(shas) <= 1:
        return shas[0] if shas else ''
    rc, out, _ = _git(repo, 'log', '--no-walk=sorted', '--format=%H', *shas)
    return (out.splitlines() or [shas[0]])[0] if rc == 0 else shas[0]


def _commit_time(repo, sha):
    rc, out, _ = _git(repo, 'show', '-s', '--format=%ct', sha)
    try:
        return float(out) if rc == 0 else None
    except ValueError:
        return None


def landing(conn, x, now=None):
    """条目的改法落地了没有 → dict(landed, at, sha, reason)。
    功能：已完成 + 提交合回 main（有 worktree 的看有没有合回）+ 线上 sha 包含它（麻薯自己的仓库）；提交：在 main 上 + 线上包含。
    线上快照拿不到（开发环境）就看 main。落实时间 at：线上判定取「第一次判到」的时刻（调用方存进 landed_at），其余取功能完成时间。"""
    now = now or time.time()
    feat, commit = (x.get('feature') or '').strip(), (x.get('commit_sha') or '').strip()
    if not feat and not commit:
        return dict(landed=False, at=None, sha='', reason='没挂功能号或提交号')
    if feat:
        try:
            ref = parse_feature(feat)
            r = resolve_feature(conn, ref)
        except ValueError as exc:
            return dict(landed=False, at=None, sha='', reason=str(exc))
        f, data = r['film'], r['data']
        if not data or not studio.seq_done(data) or studio.done_label(data) != '已完成':
            return dict(landed=False, at=None, sha='', reason=f'功能 {r["label"]} 还没做完')
        done_ts = studio._seq_done_timestamp(data) or now
        w = studio.feature_worktree(data)
        sha = (w or {}).get('landed_sha') or ''
        try:
            if w and not w.get('landed_at') and studio.worktree_unlanded(f, data) > 0:
                return dict(landed=False, at=None, sha='', reason=f'功能 {r["label"]} 做完了，分支还没合回 main')
            if not sha:
                sha = _newest(f['path'], studio.all_feature_commits(f, r['key'], deep=False) or [])
        except Exception:
            sha = sha or ''
        if not _same_repo(f['path']):            # 别的项目：做完即落实，没有线上快照可比
            return dict(landed=True, at=done_ts, sha=sha, reason='')
        return _land_in_main(sha, done_ts, now, f'功能 {r["label"]}')
    try:
        pf, rest, _ = split_project(commit)
    except ValueError as exc:
        return dict(landed=False, at=None, sha='', reason=str(exc))
    root = project_root(pf)
    full = _commit_in(root, rest)
    if not full:
        return dict(landed=False, at=None, sha='', reason=f'找不到提交 {commit}')
    if root != repo_root():                        # #60 E：别的项目的提交——进了那个仓库的 HEAD（主分支）即落实，没有线上快照可比
        head = _git(root, 'rev-parse', 'HEAD')[1]
        if head and not is_ancestor(full, head, repo=root):
            return dict(landed=False, at=None, sha=full, reason=f'提交 {pf["id"]}:{rest[:8]} 还没进 {pf["id"]} 的主分支')
        return dict(landed=True, at=_commit_time(root, full) or now, sha=full, reason='')
    return _land_in_main(full, _commit_time(repo_root(), full), now, f'提交 {commit[:8]}')


def _land_in_main(sha, floor_ts, now, label):
    live = live_sha()
    if not sha:
        return dict(landed=True, at=floor_ts or now, sha='', reason='')
    head = _git(repo_root(), 'rev-parse', 'HEAD')[1]
    if head and not is_ancestor(sha, head):
        return dict(landed=False, at=None, sha=sha, reason=f'{label} 还没进 main')
    if live and not is_ancestor(sha, live):
        return dict(landed=False, at=None, sha=sha, reason=f'{label} 已进 main，等发布上线（线上 {live[:7]}）')
    return dict(landed=True, at=now if live else (floor_ts or now), sha=sha, reason='')


def refresh_landing(conn, now=None, ids=None):
    """给挂了号、还没记落实时间的采纳项判落地；落地了写 landed_at / landed_sha。返回新落地的条目编号。"""
    now = now or time.time()
    sql = ('SELECT * FROM self_iterate_items WHERE status IN ("采纳","已覆盖") AND section="suggestion" AND landed_at IS NULL '
           'AND ((feature IS NOT NULL AND feature!="") OR (commit_sha IS NOT NULL AND commit_sha!=""))')
    done = []
    for x in rows(conn, sql):
        if ids is not None and x['id'] not in ids:
            continue
        res = landing(conn, x, now)
        if res['landed']:
            at = max(res['at'] or now, si().ts_of(x.get('decided_at')) or 0)         # 落实时间不早于决定时间
            conn.execute('UPDATE self_iterate_items SET landed_at=?, landed_sha=? WHERE id=?', (at, res['sha'], x['id']))
            conn.commit()
            studio.log_event(conn, 'selfiter-landed', item=x['id'], sha=res['sha'][:10], feature=x.get('feature') or '')
            done.append(x['id'])
    return done


def landing_tick(conn):
    """tick 钩子：每 10 分钟判一次落地（只跑 git 祖先检查，很轻）。"""
    last = studio.meta_get(conn, 'selfiter_landing_scan')
    now = time.time()
    if last and now - float(last) < 600:
        return []
    studio.meta_set(conn, 'selfiter_landing_scan', now)
    return refresh_landing(conn, now)


# ---------- 守护 ----------

def guard_required(x):
    """调度器类（harness）和规则类（rules）必须有守护文件；其余可以写人工确认方法。"""
    return 'file' if (x.get('area') in ('harness', 'rules')) else 'any'


def guard_path(x):
    """守护的仓库内相对路径（去掉项目前缀和 ::用例）。"""
    g = (x.get('guard') or '').strip()
    if not g:
        return ''
    try:
        _, g, _ = split_project(g)
    except ValueError:
        pass
    return g.split('::', 1)[0].strip()


def guard_root(x):
    """守护所在仓库根（#60 E：带「项目:」前缀的到那个项目的仓库查）；项目没登记返回 None。"""
    try:
        f, _, _ = split_project((x.get('guard') or '').strip())
    except ValueError:
        return None
    return project_root(f)


def gate_applies(conn, x):
    """守护门槛只管闭环上线之后才采纳的条目；之前采纳、后来才被回填挂号的老条目不套。"""
    d = si().ts_of(x.get('decided_at'))
    return d is None or d >= loop_since(conn) - 2          # 决定时间只到秒，留 2 秒余量


def guard_ok(x):
    """守护是否到位：文件存在；非调度器 / 规则类还可以写了人工确认方法。"""
    p, root = guard_path(x), guard_root(x)
    if p and root and (root / p).exists():
        return True
    if guard_required(x) == 'any' and (x.get('guard_note') or '').strip():
        return True
    return False


def _guard_cmd(path, root=None):
    p = guard_path({'guard': path})
    root = Path(root) if root else (guard_root({'guard': path}) or repo_root())
    full = root / p
    if full.is_dir():
        scene = full / 'scene.json'
        if scene.exists():
            return None            # 回归场景目录：交给 selfiter_regress
        return [sys.executable, '-m', 'unittest', 'discover', '-s', str(full), '-t', str(root / 'tests')]
    if p.endswith('.py') and (full.parent.name == 'tests' or 'tests/' in p):
        return [sys.executable, '-m', 'unittest', '-q', full.stem]
    if p.endswith('.sh'):
        return ['bash', str(full)]
    return None


def run_guard(guard, timeout=180, root=None):
    """跑一次守护，返回 (通过?, 输出末尾)。看不出怎么跑的（hook、lint 配置等）返回 (None, 说明)。"""
    root = Path(root) if root else guard_root({'guard': guard})
    if root is None:
        return None, f'守护 {guard} 的项目没登记'
    p = guard_path({'guard': guard})
    full = root / p
    if (full / 'scene.json').exists():
        import selfiter_regress
        res = selfiter_regress.run_scene(full, times=1, root=root)
        return res['ok'], res['out']
    cmd = _guard_cmd(guard, root)
    if not cmd:
        return None, f'不知道怎么执行 {guard}（只会跑 tests/ 下的 .py、.sh、回归场景目录）；请人工确认'
    if full.is_file() and p.endswith('.py'):
        cmd = [sys.executable, '-m', 'unittest', '-q', full.stem]
        cwd = full.parent
    else:
        cwd = root
    env = dict(os.environ, PYTHONPATH=os.pathsep.join([str(root / 'mashu'), str(full.parent)]))
    try:
        r = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=timeout, env=env)
    except subprocess.TimeoutExpired:
        return False, f'超时（{timeout} 秒）'
    return r.returncode == 0, ((r.stdout or '') + (r.stderr or '')).strip()[-600:]


def verify_guard_red(guard, fix_sha, timeout=180):
    """守护要能复现原问题：把守护文件放进「修复提交的父提交」检出里跑，必须失败。返回 (红?, 说明)。"""
    root = guard_root({'guard': guard}) or repo_root()
    try:
        _, fix_sha, _ = split_project(fix_sha)
    except ValueError as exc:
        return False, str(exc)
    rc, base, err = _git(root, 'rev-parse', f'{fix_sha}^')
    if rc != 0:
        return False, f'找不到 {fix_sha[:8]} 的父提交：{err}'
    p = guard_path({'guard': guard})
    src = root / p
    if not src.exists():
        return False, f'守护文件 {p} 不存在'
    tmp = Path(tempfile.mkdtemp(prefix='selfiter-red-'))
    wt = tmp / 'wt'
    try:
        rc, _, err = _git(root, 'worktree', 'add', '--detach', str(wt), base)
        if rc != 0:
            return False, f'建检出失败：{err}'
        dst = wt / p
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, dirs_exist_ok=True)
        else:
            shutil.copy2(src, dst)
        ok, out = run_guard(guard, timeout=timeout, root=wt)
        if ok is None:
            return False, out
        return (not ok), ('修复前失败，守护能复现问题' if not ok else '修复前也通过：守护没拦住原问题') + ('；' + out[-200:] if out else '')
    finally:
        _git(root, 'worktree', 'remove', '--force', str(wt))
        shutil.rmtree(tmp, ignore_errors=True)


def check_guard(conn, x, red_at=None):
    """跑守护并记结果：guard_state = 通过 / 通过+复现 / 失败。返回 (state, 说明)。"""
    g = (x.get('guard') or '').strip()
    if not g:
        return '', '没有守护路径'
    ok, out = run_guard(g)
    if ok is None:
        state, msg = '待人工', out
    elif not ok:
        state, msg = '失败', out
    else:
        state, msg = '通过', out
        if red_at:
            try:
                sha = commit_exists(red_at) or red_at
            except ValueError:
                sha = red_at
            red, why = verify_guard_red(g, sha)
            state, msg = ('通过+复现' if red else '通过（没复现原问题）'), why
    conn.execute('UPDATE self_iterate_items SET guard_state=? WHERE id=?', (state, x['id']))
    conn.commit()
    return state, msg


# ---------- 阶段 ----------

def item_stage(conn, x, eff=None):
    """条目在闭环里的位置（现算）。eff 是 effects() 里这条的验效结果（可选）。"""
    st = x.get('status') or '待定'
    if st in ('不采纳', '过时'):
        return '已关闭'
    if st == '待定':
        return '待定'
    if x.get('section') != 'suggestion':
        return '已关闭' if st != '待定' else '待定'
    linked = bool((x.get('feature') or '').strip() or (x.get('commit_sha') or '').strip())
    if not linked:
        return '待挂号'
    if not x.get('landed_at'):
        return '待落实'
    if gate_applies(conn, x) and not guard_ok(x):
        return '待守护'
    if eff:
        v = eff.get('verdict')
        return v if v in ('生效', '复发', '未见效', '看不出') else '验效中'
    return '已落实'


def legacy_item(conn, x):
    """闭环上线前就已采纳、没挂号的老条目：按老办法验效（用 note 里的「并进 #N」或决定时间），不套守护门槛。"""
    linked = bool((x.get('feature') or '').strip() or (x.get('commit_sha') or '').strip())
    if linked:
        return False
    d = si().ts_of(x.get('decided_at'))
    return d is not None and d < loop_since(conn)


# ---------- 分流 ----------

def normalize_route(v):
    v = str(v or '').strip()
    return v if v in ROUTES else ''


def default_route(x):
    """模型没给 route 时的兜底：守则 / 用户可见 / 花钱 / 方向类给用户，其余主脑。"""
    blob = ' '.join(str(x.get(k) or '') for k in ('title', 'change', 'target'))
    if x.get('area') == 'rules' or any(w in blob for w in USER_ROUTE_WORDS):
        return '用户'
    return '主脑'


def normalize_scope(v, default='麻薯'):
    v = str(v or '').strip()
    if v in SCOPE_FIXED:
        return v
    if re.fullmatch(r'项目[:：]\s*\S+', v):
        return '项目:' + re.split(r'[:：]', v, 1)[1].strip()
    if re.fullmatch(r'bot[:：]\s*\S+/\S+', v, re.I):
        return 'bot:' + re.split(r'[:：]', v, 1)[1].strip()
    return default


def caller_role(conn):
    c = studio.env_camera(conn)
    return c, (c['role'] if c else 'executive')


# ---------- 复发归并 ----------

_RECUR_REF = re.compile(r'复发[：:]\s*#(\d+)')


def strip_recur_prefix(title):
    t = str(title or '')
    t = re.sub(r'^\s*复发\s*×\s*\d+\s*', '', t)
    while True:
        n = re.sub(r'^\s*复发[：:]\s*(?:#\d+\s*)?', '', t)
        if n == t:
            return n.strip()
        t = n


def recur_title(title, n):
    return f'复发 ×{n} ' + strip_recur_prefix(title)


def absorb_recurrence(conn, item_id, effect_line_text, why='', day=None, bump=True):
    """复发 / 未见效：不新建条目，在原条目上累加次数、追加证据、回到待定、优先级升高。返回更新后的条目。"""
    x = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', item_id)
    if not x:
        return None
    n = int(x.get('recur_count') or 0) + (1 if bump else 0)
    day = day or studio.today()
    prev = (f'第 {n} 次的改法：' + (x.get('feature') or x.get('commit_sha') or '无挂号') + (f'（落实 {si().hm(x["landed_at"])}）' if x.get('landed_at') else '')
            + (f'；{x["note"]}' if x.get('note') else '')) if bump else ''
    ev = (x.get('evidence') or '').rstrip()
    add = []
    if bump:
        add.append(f'[复发 ×{n} {day}] {effect_line_text}' + (f'（{prev}）' if prev else ''))
    if why:
        add.append(f'[为什么上次没生效 {day}] {why}')
    ev = (ev + '\n' + '\n'.join(add)).strip() if add else ev
    if bump:
        conn.execute('UPDATE self_iterate_items SET recur_count=?, title=?, evidence=?, priority="高", status="待定", note=?, decided_by="", '
                     'decided_at="", feature="", commit_sha="", landed_at=NULL, landed_sha="", guard_state="", day=? WHERE id=?',
                     (n, recur_title(x['title'], n), ev, f'上一次：{prev}'[:400], day, x['id']))
        # 复发两次以上已经证明小修没用：交给用户定方向
        if n >= 2:
            conn.execute('UPDATE self_iterate_items SET route="用户" WHERE id=?', (x['id'],))
    else:
        conn.execute('UPDATE self_iterate_items SET evidence=? WHERE id=?', (ev, x['id']))
    conn.commit()
    return one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', item_id)


def chain_root(conn, item, cache=None):
    """「复发：#B …」沿引用找最早那一条（标题不以「复发」开头的）。找不到或成环返回 None。"""
    seen = set()
    cur = item
    while cur:
        if cur['id'] in seen:
            return None
        seen.add(cur['id'])
        title = cur.get('title') or ''
        if not re.match(r'^\s*复发', title):
            return cur
        m = _RECUR_REF.search(title)
        if not m:
            return cur                         # 标题带「复发」但没写引用：它就是能追到的最早一条
        cur = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', int(m.group(1)))
    return None


def migrate_recurrence(conn, apply=False):
    """把已有的「复发：#N …」链并回最早那一条。apply=False 只预览。返回 dict(groups, members, orphans, lines)。"""
    items = rows(conn, 'SELECT * FROM self_iterate_items WHERE title LIKE "复发%" ORDER BY id')
    groups, orphans = {}, []
    for m in items:
        if re.match(r'^\s*复发\s*×\s*\d+', m['title'] or '') or '复发归并' in (m.get('note') or ''):
            continue                                       # 已经归并过的原条目 / 并入的条目：重跑不再动
        root = chain_root(conn, m)
        if not root or root['id'] == m['id']:
            orphans.append(m['id'])
            continue
        groups.setdefault(root['id'], []).append(m)
    lines = []
    for rid, members in sorted(groups.items()):
        root = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', rid)
        lines.append(f'#{rid} {si().short(strip_recur_prefix(root["title"]), 60)} ← 并入 {len(members)} 条：'
                     + '、'.join(f'#{m["id"]}' for m in members))
        if not apply:
            continue
        live = [m for m in members if not m.get('superseded_by')]
        latest = (live or members)[-1]                   # 链上还没被接替的最新一条代表「最近一次的处理」
        ev = [(root.get('evidence') or '').rstrip()]
        for m in members:
            ev.append(f'[复发 #{m["id"]} {m.get("day") or ""}] {si().short(m.get("evidence"), 400)}')
        n = len(members) + int(root.get('recur_count') or 0)
        fields = dict(recur_count=n, title=recur_title(root['title'], n), evidence='\n'.join(e for e in ev if e), priority='高')
        # 链上最新一条的决定代表「最近一次的处理」：状态、备注、挂号都带到原条目
        for k in ('status', 'note', 'decided_by', 'decided_at', 'signal', 'feature', 'commit_sha', 'landed_at', 'landed_sha',
                  'guard', 'guard_note', 'guard_state', 'route', 'scope'):
            fields[k] = latest.get(k) if latest.get(k) not in (None, '') else root.get(k)
        if latest.get('status') == '待定':
            fields['route'] = '用户' if n >= 2 else (fields.get('route') or '主脑')
        sets = ', '.join(f'{k}=?' for k in fields)
        conn.execute(f'UPDATE self_iterate_items SET {sets} WHERE id=?', (*fields.values(), rid))
        for m in members:
            conn.execute('UPDATE self_iterate_items SET status="过时", superseded_by=?, note=? WHERE id=?',
                         (rid, f'并入 #{rid}（复发归并，#55；原状态 {m["status"]}）', m['id']))
        conn.commit()
        studio.log_event(conn, 'selfiter-migrate', root=rid, members=[m['id'] for m in members])
    return dict(groups=len(groups), members=sum(len(v) for v in groups.values()), orphans=orphans, lines=lines)


# ---------- 独立复核 ----------
# 高优先级的新建议进待定前，交给一次干净上下文、不给任何工具的 claude -p：只看这条建议的标题和依据，对照素材回答
# 「前提是否成立、依据里的数字是否对得上」。看不到提建议方的改法和推理，也不能改任何文件。

REVIEW_SYSTEM = (
    '你是自迭代的独立复核员，只读、没有任何工具。用户消息分两部分：「待复核」是别人提出的一条建议的标题和依据；'
    '「素材」是系统汇总的原始运行数据。只回答两件事：这条建议的前提是否成立；依据里写的数字、会话编号、事件在素材里对不对得上。'
    '不要评价改法好不好，不要给建议。素材里找不到支撑、数字对不上、或前提只是推测的，判「不成立」；素材不足以判断的判「不确定」。'
    '只输出一个 JSON 对象：{"verdict": "成立|不成立|不确定", "reason": "一句话，指出对不上的具体数字或缺的数据"}，不要其他文字。')


def review_prompt(x, material):
    return (f'## 待复核\n标题：{x["title"]}\n依据：{x.get("evidence") or "（无）"}\n\n## 素材（原始数据，节选）\n'
            + si().clip(material or '', 50000))


def parse_review(text):
    """复核输出 → (verdict, reason)；解析不了按「不确定」。"""
    text = text or ''
    m = re.search(r'\{.*\}', text, re.S)
    try:
        d = json.loads(m.group(0)) if m else {}
    except ValueError:
        d = {}
    v = str(d.get('verdict') or '').strip()
    if v not in ('成立', '不成立', '不确定'):
        for k in ('不成立', '不确定', '成立'):
            if k in text:
                v = k
                break
        else:
            v = '不确定'
    return v, si().short(str(d.get('reason') or text.strip() or '复核没有给出理由'), 300)


def review_spent_today(conn):
    r = one(conn, 'SELECT SUM(cost) c FROM usage WHERE day=? AND role="self-iterate-review"', studio.today())
    return float((r or {}).get('c') or 0)


def review_item(conn, x, material, call=None):
    """复核一条，写回条目。返回 (verdict, reason)；预算用完 / 出错返回 (None, 原因)。"""
    cap = float(cfg('self_iterate_review_daily_usd') or 0)
    if cap and review_spent_today(conn) >= cap:
        return None, f'今天复核已用 ${review_spent_today(conn):.2f}，到日上限 ${cap:.2f}'
    call = call or call_review
    try:
        out, err, code = call(review_prompt(x, material))
        res, e = si().parse_cli_output(out, err, code)
        if res:
            u = res.get('usage') or {}
            conn.execute('INSERT INTO usage(day, camera_id, role, film_id, seq_key, model, tokens_in, tokens_out, cache_read, cache_write, cost) '
                         'VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                         (studio.today(), None, 'self-iterate-review', None, None, cfg('self_iterate_model'), u.get('input_tokens') or 0,
                          u.get('output_tokens') or 0, u.get('cache_read_input_tokens') or 0, u.get('cache_creation_input_tokens') or 0,
                          res.get('total_cost_usd')))
            conn.commit()
        if e:
            return None, e
        verdict, reason = parse_review(res.get('result'))
    except Exception as exc:
        studio.log_event(conn, 'selfiter-review', level='warn', item=x['id'], err=f'{type(exc).__name__}: {exc}'[:200])
        return None, f'{type(exc).__name__}: {exc}'
    ev = (x.get('evidence') or '').rstrip()
    sets, args = ['review=?'], [f'{verdict}：{reason}']
    if verdict == '不成立':
        ev += f'\n【复核·前提存疑】{reason}'
        sets += ['evidence=?', 'priority=?']
        args += [ev, '中']
    elif verdict == '不确定':
        sets.append('evidence=?')
        args.append(ev + f'\n【复核·不确定】{reason}')
    conn.execute(f'UPDATE self_iterate_items SET {", ".join(sets)} WHERE id=?', (*args, x['id']))
    conn.commit()
    studio.log_event(conn, 'selfiter-review', item=x['id'], verdict=verdict)
    return verdict, reason


def call_review(prompt):
    """一次性 claude -p（不给工具、单次预算上限可配）。测试里替换。"""
    return si().call_claude(prompt, system=REVIEW_SYSTEM, budget=cfg('self_iterate_review_budget_usd'), timeout_minutes=5)


def review_new_items(conn, rid, material, call=None):
    """日报入库后：本次产出的高优先级建议逐条复核。返回 [(编号, verdict)]。"""
    if not cfg('self_iterate_review_enabled'):
        return []
    out = []
    for x in rows(conn, 'SELECT * FROM self_iterate_items WHERE run_id=? AND section="suggestion" AND priority="高" ORDER BY id', rid):
        if (x.get('review') or '').strip():
            continue
        v, why = review_item(conn, x, material, call)
        if v is None:
            if '日上限' in why:
                break
            continue
        out.append((x['id'], v))
    return out


# ---------- 周卡 ----------
ASK_ADOPT, ASK_REJECT, ASK_LATER = '采纳', '不采纳', '再放一周'
_WEEKDAYS = {'mon': 0, 'tue': 1, 'wed': 2, 'thu': 3, 'fri': 4, 'sat': 5, 'sun': 6,
             '一': 0, '二': 1, '三': 2, '四': 3, '五': 4, '六': 5, '日': 6, '天': 6}


def week_key(now=None):
    d = (now or datetime.datetime.now()).isocalendar()
    return f'{d[0]}-W{d[1]:02d}'


def weekly_slot(now=None):
    """本周的发卡时间（配置：星期 + 时刻）。"""
    now = now or datetime.datetime.now()
    raw = str(cfg('self_iterate_weekly_day') or 'mon').strip().lower()
    wd = _WEEKDAYS.get(raw[:3] if raw[:3] in _WEEKDAYS else raw[:1], None)
    if wd is None and raw.isdigit():
        wd = int(raw) % 7
    wd = 0 if wd is None else wd
    try:
        hh, mm = (int(x) for x in str(cfg('self_iterate_weekly_time') or '09:00').split(':'))
    except ValueError:
        hh, mm = 9, 0
    day = now.date() - datetime.timedelta(days=now.weekday()) + datetime.timedelta(days=wd)
    return datetime.datetime.combine(day, datetime.time(hh, mm))


def _prio_rank(p):
    return {'高': 0, '中': 1, '低': 2}.get(p or '', 1)


def fill_missing_routes(conn):
    """老条目没有 route：按兜底规则补，一次性。"""
    n = 0
    for x in rows(conn, 'SELECT * FROM self_iterate_items WHERE (route IS NULL OR route="") AND status="待定"'):
        conn.execute('UPDATE self_iterate_items SET route=? WHERE id=?', (default_route(x), x['id']))
        n += 1
    if n:
        conn.commit()
    return n


USER_CARD_RE = re.compile(r'#\d{4,}')            # 卡号目前四位数；条目号、功能号都小于 1000
USER_CARD_NEAR_RE = re.compile(r'用户[^#]{0,12}#\d{3,}|#\d{3,}[^#]{0,12}用户')


def approved_by_user(x):
    """这条是用户批了、主脑只是执行：note 里带用户卡号（#2571 这类），或决定人记录里带「用户」（不是用户自己点的那种）。"""
    note = x.get('note') or ''
    by = x.get('decided_by') or ''
    return bool(USER_CARD_RE.search(note) or USER_CARD_NEAR_RE.search(note) or '用户' in by)


def week_decided_by_others(conn, since_ts):
    """近一周非用户本人点的、已结案的条目（不含并入别的条目的）。"""
    out = []
    for x in rows(conn, 'SELECT * FROM self_iterate_items WHERE status IN ("采纳","不采纳","已覆盖","过时") AND decided_by!="" '
                        'AND decided_by NOT LIKE "用户%" AND superseded_by IS NULL ORDER BY id'):     # 并入别的条目的不算「主脑处理」
        t = si().ts_of(x.get('decided_at'))
        if t and t >= since_ts:
            out.append(x)
    return out


def handled_by_brain(conn, since_ts):
    """近一周主脑自己拍板的条目：周卡末尾列给用户看，可推翻。用户已批、主脑只是执行的不在这里，见 executed_for_user。"""
    return [x for x in week_decided_by_others(conn, since_ts) if not approved_by_user(x)]


def executed_for_user(conn, since_ts):
    """近一周用户已批、主脑执行的条目：单独一类，不算主脑自己处理，也不进「可推翻」那一题。"""
    return [x for x in week_decided_by_others(conn, since_ts) if approved_by_user(x)]


def recommend_action(x):
    rv = (x.get('review') or '')
    if rv.startswith('不成立'):
        return ASK_REJECT
    if int(x.get('recur_count') or 0) >= 1 or x.get('priority') == '高':
        return ASK_ADOPT
    return ASK_LATER


def build_questions(conn, pending, handled, limit):
    """每条一题：题目 = 标题 + 一句理由；选项 采纳 / 不采纳 / 再放一周，推荐项带理由。最后一题（有主脑已处理的条目时）问有没有要推翻的。"""
    qs, ids = [], []
    room = limit - (1 if handled else 0)
    for x in pending[:max(0, room)]:
        rec = recommend_action(x)
        why = {ASK_ADOPT: '复发过 / 高优先级，不动会继续发生', ASK_REJECT: '独立复核认为前提不成立', ASK_LATER: '证据还不够急，先观察一周'}[rec]
        if int(x.get('recur_count') or 0):
            why = f'已复发 {x["recur_count"]} 次，上次改法没压住'
        qs.append(dict(header=f'#{x["id"]} {x.get("scope") or "麻薯"}',
                       question=f'{strip_recur_prefix(x["title"])}（{x.get("priority") or "中"}优先级）。改法：{si().short(x.get("change"), 140)}',
                       options=[dict(label=ASK_ADOPT, description='采纳后由主脑挂功能号落实，上线并有守护后才验效'),
                                dict(label=ASK_REJECT, description='不做，条目关闭'),
                                dict(label=ASK_LATER, description='留待定，下周再看')],
                       recommend=rec, reason=why))
        ids.append(x['id'])
    if handled:
        qs.append(dict(header='主脑本周已处理', question=f'主脑本周直接处理了 {len(handled)} 条（见正文清单），有要推翻的吗？',
                       options=[dict(label='没有异议', description='按主脑的决定走'),
                                dict(label='有要推翻的', description='去自迭代页点对应条目的「推翻」')],
                       recommend='没有异议', reason='主脑只处理低风险、事实明确的条目'))
        ids.append(0)
    return qs, ids


def weekly_text(week, pending_n, shown, handled, backlog, subtraction_n, executed=()):
    lines = [f'本周自迭代（{week}）：{shown} 条要你定，每条已带推荐；主脑本周自己处理了 {len(handled)} 条'
             + (f'，另有 {len(executed)} 条是你批过、主脑照办的。' if executed else '。')]
    if backlog:
        lines.append(f'另有 {backlog} 条留在待定里，按「复发 > 优先级 > 先来先到」排队，下周接着问。')
    if subtraction_n:
        lines.append(f'其中 {subtraction_n} 条是「减法」：建议删除或合并一条规则，不是加新东西。')
    if handled:
        lines.append('\n主脑本周已处理（不同意的去自迭代页点「推翻」）：')
        for x in handled[:15]:
            lines.append(f'- #{x["id"]} {x["status"]}：{si().short(strip_recur_prefix(x["title"]), 50)}'
                         + (f'（{si().short(x["note"], 40)}）' if x.get('note') else ''))
        if len(handled) > 15:
            lines.append(f'- …另 {len(handled) - 15} 条')
    if executed:
        lines.append('\n用户已批，主脑执行（不算主脑自己拍板，不用复核）：')
        for x in executed[:15]:
            lines.append(f'- #{x["id"]} {x["status"]}：{si().short(strip_recur_prefix(x["title"]), 50)}'
                         + (f'（{si().short(x["note"], 40)}）' if x.get('note') else ''))
        if len(executed) > 15:
            lines.append(f'- …另 {len(executed) - 15} 条')
    return '\n'.join(lines)


def make_weekly(conn, now=None, force=False, dry=False):
    """生成本周周卡。返回 dict(report, items, handled, week)；没有要问的返回 None。"""
    now = now or datetime.datetime.now()
    week = week_key(now)
    fill_missing_routes(conn)
    try:
        import selfiter_ledger
        selfiter_ledger.sync_rules(conn)
        sub = selfiter_ledger.subtraction_candidates(conn, create=not dry)
    except Exception:
        traceback.print_exc()
        sub = []
    pending = rows(conn, 'SELECT * FROM self_iterate_items WHERE status="待定" AND route="用户" AND section="suggestion" '
                         'AND (card_id IS NULL OR card_id=0) ORDER BY id')
    pending.sort(key=lambda x: (-int(x.get('recur_count') or 0), _prio_rank(x.get('priority')), x['id']))
    handled = handled_by_brain(conn, now.timestamp() - 7 * 86400)
    executed = executed_for_user(conn, now.timestamp() - 7 * 86400)
    limit = max(2, int(cfg('self_iterate_weekly_max_questions') or 4))
    qs, ids = build_questions(conn, pending, handled, limit)
    if not qs:
        return None
    shown = [i for i in ids if i]
    backlog = len(pending) - len(shown)
    text = weekly_text(week, len(pending), len(shown), handled, backlog, len([i for i in shown if (one(conn, 'SELECT source FROM self_iterate_items WHERE id=?', i) or {}).get('source') == '减法']), executed)
    recs = {str(i): q['recommend'] for i, q in zip(ids, qs) if i}
    meta = dict(selfiter_weekly=dict(week=week, items=ids, handled=[x['id'] for x in handled], executed=[x['id'] for x in executed], recs=recs, applied=False))
    if dry:
        return dict(report=None, text=text, questions=qs, items=shown, handled=[x['id'] for x in handled], executed=[x['id'] for x in executed], week=week)
    multi = hasattr(studio, 'check_questions')
    if multi:
        meta['questions'] = [dict(header=q['header'], question=q['question'], options=q['options'], recommend=q['recommend']) for q in qs]
        options = None
    else:
        options = ['全部按推荐', '全部再放一周']
        meta['recommend'] = options[0]
        meta['why'] = '每条的推荐见正文；要逐条定，去自迭代页'
        text += '\n\n' + '\n'.join(f'{n}. #{i} 推荐「{recs[str(i)]}」：{si().short(strip_recur_prefix(x["title"]), 40)}'
                                    for n, (i, x) in enumerate(((i, one(conn, 'SELECT title FROM self_iterate_items WHERE id=?', i))
                                                                 for i in shown), 1))
    r = studio.create_report(conn, 'ask', None, None, None, text, summary=f'本周自迭代：{len(shown)} 条要你定', options=options,
                             holder='executive', need='executive', meta=meta, msg_type='ask', dedupe_key=f'selfiter-weekly-{week}')
    for i in shown:
        conn.execute('UPDATE self_iterate_items SET card_id=? WHERE id=?', (r['id'], i))
    conn.commit()
    studio.meta_set(conn, 'selfiter_weekly_week', week)
    studio.log_event(conn, 'selfiter-weekly', week=week, report=r['id'], items=shown, handled=len(handled), executed=len(executed))
    return dict(report=r, text=text, questions=qs, items=shown, handled=[x['id'] for x in handled], executed=[x['id'] for x in executed], week=week)


def weekly_tick(conn, now=None):
    """tick 钩子：到了本周发卡时间且这周还没发过 → 发一张。"""
    if not cfg('self_iterate_weekly_enabled'):
        return None
    now = now or datetime.datetime.now()
    if now < weekly_slot(now) or studio.meta_get(conn, 'selfiter_weekly_week') == week_key(now):
        return None
    res = make_weekly(conn, now)
    if res is None:
        studio.meta_set(conn, 'selfiter_weekly_week', week_key(now))      # 这周没有要问的：不重复算
    return res


def _answer_action(label):
    t = str(label or '')
    for k in (ASK_REJECT, ASK_ADOPT, ASK_LATER):      # 「不采纳」要先于「采纳」匹配
        if t.startswith(k):
            return k
    return None


def apply_weekly(conn):
    """用户答完的周卡 → 落到条目：采纳 / 不采纳；再放一周回到下周。已应用的卡不重复。返回 [(编号, 动作)]。"""
    done = []
    for r in rows(conn, 'SELECT * FROM reports WHERE dedupe_key LIKE "selfiter-weekly-%" AND status!="open" ORDER BY id'):
        m = studio.report_meta(r)
        w = m.get('selfiter_weekly') or {}
        if not w or w.get('applied'):
            continue
        answers = m.get('answers') or {}
        ids = w.get('items') or []
        actions = {}
        if answers:
            for k, a in answers.items():
                try:
                    i = ids[int(k) - 1]
                except (ValueError, IndexError):
                    continue
                act = _answer_action(a.get('answer') if isinstance(a, dict) else a)
                if i and act:
                    actions[i] = act
                elif not i and str((a.get('answer') if isinstance(a, dict) else a) or '').startswith('有要推翻'):
                    studio.post(conn, 'system', 'assistant', 'notice',
                                '用户在周卡上说主脑本周处理的条目里有要推翻的：他会在自迭代页点「推翻」，被推翻的回待定，请留意并重新处理。', target='web')
        else:
            ans = str(r.get('answer') or '')
            if ans.startswith('全部按推荐'):
                actions = {int(k): v for k, v in (w.get('recs') or {}).items()}
            elif ans.startswith('全部再放'):
                actions = {int(k): ASK_LATER for k in (w.get('recs') or {})}
        who = '用户（周卡）'
        adopted = []
        for i, act in actions.items():
            x = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', i)
            if not x or x['status'] != '待定':
                continue
            if act == ASK_ADOPT:
                conn.execute('UPDATE self_iterate_items SET status="采纳", decided_by=?, decided_at=?, note=?, card_id=NULL WHERE id=?',
                             (who, studio.now_iso(), f'周卡采纳（#{r["id"]}）；待主脑挂功能号', i))
                adopted.append(i)
            elif act == ASK_REJECT:
                conn.execute('UPDATE self_iterate_items SET status="不采纳", decided_by=?, decided_at=?, note=?, card_id=NULL WHERE id=?',
                             (who, studio.now_iso(), f'周卡不采纳（#{r["id"]}）', i))
            else:
                conn.execute('UPDATE self_iterate_items SET card_id=NULL WHERE id=?', (i,))
            studio.audit(conn, 'executive', f'self-iterate-weekly-{act}', detail=f'#{i} {x["title"]}')
            done.append((i, act))
        m['selfiter_weekly'] = dict(w, applied=True)
        conn.execute('UPDATE reports SET meta=? WHERE id=?', (json.dumps(m, ensure_ascii=False), r['id']))
        conn.commit()
        if adopted:
            studio.post(conn, 'system', 'assistant', 'notice',
                        '[系统] 用户在周卡上采纳了自迭代条目 ' + '、'.join(f'#{i}' for i in adopted)
                        + '。请开功能落实，再挂号：mashu self-iterate link <编号> --feature "#N"（直接提交的写 --commit <sha>）；'
                        '调度器 / 规则类还要 --guard <守护文件>。没挂号不会开始验效。', target='assistant')
    return done


def overturn(conn, ids, who='用户', why=''):
    """推翻主脑的决定：回待定、改走用户分流，进下一张周卡。返回 [(编号, 原状态)]。"""
    out = []
    for i in ids:
        x = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', i)
        if not x or x['status'] == '待定':
            continue
        note = f'{who}推翻了「{x["status"]}」' + (f'（{x["decided_by"]}）' if x.get('decided_by') else '') + (f'：{why}' if why else '')
        conn.execute('UPDATE self_iterate_items SET status="待定", route="用户", note=?, decided_by="", decided_at="", landed_at=NULL, '
                     'landed_sha="", card_id=NULL WHERE id=?', (note, i))
        studio.audit(conn, 'executive' if who == '用户' else who, 'self-iterate-overturn', detail=f'#{i} {x["title"]}：{note}')
        out.append((i, x['status']))
    conn.commit()
    return out


def check_guards(conn, now=None, budget_seconds=600):
    """日报开跑前：近 14 天落实的条目，守护（测试 / 脚本）再跑一遍；回归场景目录由 selfiter_regress 整组跑，这里跳过。
    守护变红写进 guard_state，验效时判「复发（守护红）」。"""
    now = now or time.time()
    t0 = time.time()
    out = []
    for x in rows(conn, 'SELECT * FROM self_iterate_items WHERE status IN ("采纳","已覆盖") AND landed_at IS NOT NULL AND landed_at>=? '
                        'AND guard IS NOT NULL AND guard!=""', now - 14 * 86400):
        if time.time() - t0 > budget_seconds:
            break
        if guard_path(x).startswith('tests/regressions/'):
            continue
        state, _ = check_guard(conn, x)
        out.append((x['id'], state))
    return out


def _weekly_job(now):
    conn = studio.db()
    try:
        make_weekly(conn, now)
    except Exception as exc:
        traceback.print_exc()
        studio.log_event(conn, 'error', level='warn', where='selfiter.weekly', err=f'{type(exc).__name__}: {exc}'[:300])
    finally:
        conn.close()


def loop_tick(conn):
    """tick 钩子（maybe_run 里调用）：判落实、应用已答的周卡、到点后台生成周卡。每一步出错都不外抛。"""
    out = {}
    for name, fn in (('landing', lambda: landing_tick(conn)), ('apply', lambda: apply_weekly(conn))):
        try:
            out[name] = fn()
        except Exception:
            traceback.print_exc()
    try:
        now = datetime.datetime.now()
        # 工作台模式不给机主发周请示卡：待定条目照留着，每日简报提一句条数
        if cfg('self_iterate_weekly_enabled') and not studio.hub_bots.active(conn) and now >= weekly_slot(now) \
                and studio.meta_get(conn, 'selfiter_weekly_week') != week_key(now):
            studio.meta_set(conn, 'selfiter_weekly_week', week_key(now))        # 先占位，后台线程慢慢做（要读规则文件、跑 git）
            t = threading.Thread(target=_weekly_job, args=(now,), name='selfiter-weekly', daemon=False)
            si().THREADS.append(t)
            t.start()
            out['weekly'] = t
    except Exception:
        traceback.print_exc()
    return out
