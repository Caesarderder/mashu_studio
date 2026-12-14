"""执行者按功能开的 git worktree（#23，借鉴 Orca）。

开不开由子脑按功能决定（mashu new-feature --worktree、mashu worktree on|off --feature）；
工程可放 `.mashu/worktree.json` 写配置和默认值：
    {"enabled": false, "share": ["node_modules"], "copy": [".env"], "setup": "pnpm install"}
worktree 放在工程目录外（`<MASHU_HOME>/worktrees/<项目>/<功能>`），分支 `mashu/<功能key>`。
本模块只做 git 与文件操作，不碰数据库；状态文件的读写由 studio.py 负责。
"""
import contextlib
import fcntl
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

CONF_NAME = 'worktree.json'
SETUP_TIMEOUT = 600
LAND_RETRIES = 6
LAND_BACKOFF = (0.5, 1, 2, 4, 8)       # 撞上 index.lock / main 又前进时的退避（秒），合计约 15 秒
LAND_LOCK_WAIT = 600                   # 等别的执行者合回的最长时间：rebase 最长 300 秒 + merge 120 秒，留余量
LAND_LOCK_NAME = 'mashu-land.lock'


class WorktreeError(Exception):
    def __init__(self, code, msg, files=None):
        super().__init__(msg)
        self.code = code
        self.msg = msg
        self.files = files or []


def _git(cwd, *args, timeout=120):
    try:
        r = subprocess.run(['git', *args], cwd=str(cwd), capture_output=True, text=True, timeout=timeout,
                           env={**os.environ, 'GIT_TERMINAL_PROMPT': '0', 'GIT_EDITOR': 'true'})
    except (OSError, subprocess.TimeoutExpired) as e:
        return 1, '', str(e)
    return r.returncode, r.stdout.rstrip(), r.stderr.strip()      # 只去尾部：porcelain 行首的空格有意义


def load_conf(root):
    """读 `<root>/.mashu/worktree.json`：项目的 worktree 配置（share / copy / setup）和默认值（enabled = 新功能默认隔离）。
    开不开由子脑按功能决定（mashu worktree on|off、new-feature --worktree），这里的 enabled 只是没决定时的默认。
    没有或写坏返回 None。"""
    try:
        raw = json.loads((Path(root) / '.mashu' / CONF_NAME).read_text())
    except (OSError, ValueError):
        return None
    if not isinstance(raw, dict):
        return None

    def paths(k):
        v = raw.get(k) or []
        return [str(x).strip().strip('/') for x in v if isinstance(x, str) and str(x).strip().strip('/')
                and not os.path.isabs(str(x)) and '..' not in Path(str(x)).parts][:100]
    setup = raw.get('setup')
    return dict(enabled=raw.get('enabled') is True, share=paths('share'), copy=paths('copy'),
                setup=setup.strip() if isinstance(setup, str) and setup.strip() else '')


def repo_branch(root):
    """root 是 git 顶层且在某个分支上 → 返回分支名，否则 None。"""
    rc, top, _ = _git(root, 'rev-parse', '--show-toplevel')
    if rc or Path(top).resolve() != Path(root).resolve():
        return None
    rc, br, _ = _git(root, 'symbolic-ref', '--quiet', '--short', 'HEAD')
    return br if not rc and br else None


def branch_name(key):
    return f'mashu/{key}'


def is_worktree(path):
    p = Path(path)
    if not (p / '.git').exists():
        return False
    rc, top, _ = _git(p, 'rev-parse', '--show-toplevel')
    return not rc and Path(top).resolve() == p.resolve()


def _ignored(root, rel):
    rc, _, _ = _git(root, 'check-ignore', '-q', rel)
    return rc == 0


def _materialize(root, wt, conf):
    """share 建软链、copy 复制；只处理被 gitignore 且主检出里存在的路径。返回提醒列表。"""
    notes = []
    for rel in conf.get('share') or []:
        src, dst = Path(root) / rel, Path(wt) / rel
        if not src.is_dir() or not _ignored(root, rel):
            notes.append(f'share 跳过 {rel}（主检出里没有这个目录，或它没被 gitignore）')
            continue
        if dst.exists() or dst.is_symlink():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        dst.symlink_to(src.resolve(), target_is_directory=True)
    for rel in conf.get('copy') or []:
        src, dst = Path(root) / rel, Path(wt) / rel
        if not src.exists() or not _ignored(root, rel):
            notes.append(f'copy 跳过 {rel}（主检出里没有，或它没被 gitignore）')
            continue
        if dst.exists():
            continue
        dst.parent.mkdir(parents=True, exist_ok=True)
        if src.is_dir():
            shutil.copytree(src, dst, symlinks=True)
        else:
            shutil.copy2(src, dst)
    # 工程的 check.sh 没进 git（例如麻薯自身 .mashu/ 整个被忽略）：复制一份，检查才会跑 worktree 里的代码
    chk_src, chk_dst = Path(root) / '.mashu' / 'check.sh', Path(wt) / '.mashu' / 'check.sh'
    if chk_src.is_file() and not chk_dst.exists():
        chk_dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(chk_src, chk_dst)
    return notes


def ensure(root, wt, key, conf, log_path=None):
    """建好（或补建）功能的 worktree。返回 dict(path, branch, base, base_sha, created, notes)。
    分支已存在就直接挂上（目录被误删后的重建），否则从 root 当前分支的 HEAD 开新分支。"""
    root, wt = Path(root).resolve(), Path(wt)
    base = repo_branch(root)
    if not base:
        raise WorktreeError('not_git_branch', f'{root} 不是 git 顶层目录，或当前不在某个分支上')
    br = branch_name(key)
    if is_worktree(wt):
        return dict(path=str(wt), branch=br, base=base, base_sha='', created=False, notes=[])
    wt.parent.mkdir(parents=True, exist_ok=True)
    _git(root, 'worktree', 'prune')
    rc, _, _ = _git(root, 'rev-parse', '--verify', '--quiet', f'refs/heads/{br}')
    if rc == 0:
        rc, _, err = _git(root, 'worktree', 'add', str(wt), br)
    else:
        rc, _, err = _git(root, 'worktree', 'add', '-b', br, str(wt), base)
    if rc:
        raise WorktreeError('worktree_failed', f'git worktree add 失败：{err}')
    _, base_sha, _ = _git(root, 'merge-base', base, br)
    notes = _materialize(root, wt, conf)
    if conf.get('setup'):
        notes += run_setup(wt, conf['setup'], log_path)
    return dict(path=str(wt), branch=br, base=base, base_sha=base_sha, created=True, notes=notes)


def run_setup(wt, cmd, log_path=None):
    try:
        r = subprocess.run(['bash', '-lc', cmd], cwd=str(wt), capture_output=True, text=True, timeout=SETUP_TIMEOUT)
        code, out = r.returncode, (r.stdout or '') + (r.stderr or '')
    except subprocess.TimeoutExpired:
        code, out = 124, f'setup 超时（{SETUP_TIMEOUT} 秒）'
    except OSError as e:
        code, out = 1, str(e)
    if log_path:
        try:
            Path(log_path).parent.mkdir(parents=True, exist_ok=True)
            Path(log_path).write_text(f'$ {cmd}\n{out}\n[exit {code}]\n')
        except OSError:
            pass
    return [] if code == 0 else [f'setup 失败（退出码 {code}）' + (f'，日志 {log_path}' if log_path else '')]


def dirty_files(wt):
    rc, out, _ = _git(wt, 'status', '--porcelain', '-uall')
    if rc:
        return []
    files = []
    for line in out.splitlines():
        p = line[3:].split(' -> ')[-1].strip('"')
        if p and not p.startswith('.mashu/'):
            files.append(p)
    return files


def status(root, wt, branch, base):
    """ahead / behind 相对 base 分支，未提交文件。"""
    info = dict(path=str(wt), branch=branch, base=base, exists=is_worktree(wt), ahead=0, behind=0, dirty=[])
    rc, out, _ = _git(root, 'rev-list', '--left-right', '--count', f'{base}...{branch}')
    if not rc and out:
        behind, ahead = (int(x) for x in out.split()[:2])
        info.update(ahead=ahead, behind=behind)
    if info['exists']:
        info['dirty'] = dirty_files(wt)
    return info


@contextlib.contextmanager
def land_lock(root, wait=None):
    """同一仓库的合回串行化（#49 跟进）：在 git 公共目录下拿 fcntl 排他锁，跨进程、跨 worktree 都生效。
    两个执行者同时标完成时后到的等前一个合完，不再撞 index.lock 被判 ff_failed。等满 wait 秒还拿不到抛 WorktreeError('locked')。"""
    wait = LAND_LOCK_WAIT if wait is None else wait
    rc, gdir, _ = _git(root, 'rev-parse', '--git-common-dir')
    gdir = Path(gdir) if not rc and gdir else Path(root) / '.git'
    if not gdir.is_absolute():
        gdir = Path(root) / gdir
    fd = os.open(str(gdir / LAND_LOCK_NAME), os.O_RDWR | os.O_CREAT, 0o644)
    try:
        deadline = time.time() + wait
        while True:
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.time() >= deadline:
                    raise WorktreeError('locked', f'等别的合回超过 {wait:g} 秒还没结束（锁 {gdir / LAND_LOCK_NAME}）')
                time.sleep(0.2)
        yield
    finally:
        os.close(fd)          # 关掉即释放 flock


def unlanded_count(root, branch, base):
    """分支上还没进 base 的提交数，按内容算（#49 跟进）：rev-list 数提交之后，再用 git cherry（patch-id）去掉
    被 cherry-pick 进 base 的；剩下的再试合一次（merge-tree），合完 base 的树不变就说明是 squash 合入，算 0。
    分支不存在返回 0。"""
    rc, n, _ = _git(root, 'rev-list', '--count', f'{base}..{branch}')
    if rc or not int(n or 0):
        return 0
    rc, out, _ = _git(root, 'cherry', base, branch)
    plus = sum(1 for line in out.splitlines() if line.startswith('+')) if not rc else int(n)
    if not plus:
        return 0
    rc, tree, _ = _git(root, 'merge-tree', '--write-tree', base, branch)
    rc2, base_tree, _ = _git(root, 'rev-parse', f'{base}^{{tree}}')
    if not rc and not rc2 and tree.splitlines()[:1] == [base_tree]:
        return 0
    return plus


def _conflict_lines(root, tree, path):
    """合并预演树里 path 的冲突块行号 [(起, 止)]（找 <<<<<<< 到 >>>>>>>）；读不到返回空。"""
    rc, text, _ = _git(root, 'show', f'{tree}:{path}')
    if rc:
        return []
    spans, start = [], None
    for i, line in enumerate(text.splitlines(), 1):
        if line.startswith('<<<<<<< '):
            start = i
        elif line.startswith('>>>>>>> ') and start:
            spans.append((start, i))
            start = None
    return spans[:6]


def merge_conflicts(root, a, b):
    """git merge-tree 预演 a 与 b 的三方合并（不动任何检出）。返回冲突文件列表
    [dict(file, lines=[(起,止)…], a_commit, b_commit)]；没有冲突返回 []；预演本身失败（或 git 太旧）返回 None。
    a_commit / b_commit 是各自一侧最后改过该文件的短提交号。"""
    rc, out, _ = _git(root, 'merge-tree', '--write-tree', '--name-only', '--no-messages', a, b)
    if rc == 0:
        return []
    if rc != 1 or not out:
        return None
    lines = out.splitlines()
    tree = lines[0]
    files = []
    for ln in lines[1:]:
        if not ln.strip():
            break
        files.append(ln.strip())
    rc, mb, _ = _git(root, 'merge-base', a, b)
    res = []
    for fn in files[:20]:
        row = dict(file=fn, lines=_conflict_lines(root, tree, fn), a_commit='', b_commit='')
        if not rc and mb:
            for side, k in ((a, 'a_commit'), (b, 'b_commit')):
                r2, sha, _ = _git(root, 'log', '-1', '--format=%h', f'{mb}..{side}', '--', fn)
                row[k] = sha if not r2 else ''
        res.append(row)
    return res


def ahead_count(root, branch, base):
    """分支比 base 多几个提交；出错按 0（当作还没提交）。"""
    rc, n, _ = _git(root, 'rev-list', '--count', f'{base}..{branch}')
    try:
        return int(n) if not rc else 0
    except ValueError:
        return 0


def dirty_snapshot(root):
    """主检出里未提交的已跟踪改动，做成一个只读的提交对象（不动工作区和暂存区）。
    返回 (提交号, 树号)；没有改动或失败返回 (None, None)。"""
    rc, sha, _ = _git(root, 'stash', 'create')
    if rc or not sha:
        return None, None
    rc, tree, _ = _git(root, 'rev-parse', f'{sha}^{{tree}}')
    return (sha, tree) if not rc else (None, None)


def land(root, wt, branch, base=None, lock_wait=None, precheck=None):
    """把功能分支合回 root 当前分支：worktree 里 rebase，再在 root 里 --ff-only。整段拿仓库合回锁（land_lock）。
    precheck：拿到锁后、动手前调用（可抛 WorktreeError 放弃，如 main 冻结 code=frozen，#60 D：排队等锁期间开了冻结也不合）。
    返回 dict(landed=提交数, sha)；失败抛 WorktreeError（code: dirty / conflict / root_dirty / detached / ff_failed / locked）。"""
    root = Path(root).resolve()
    with land_lock(root, lock_wait):
        pinned = precheck() if precheck else None
        if pinned:
            return _land_pinned(root, wt, branch, base or pinned['base'], pinned)
        return _land_locked(root, wt, branch, base)


def _land_pinned(root, wt, branch, base, approved):
    """快进到已批准的对象，锁内复核源和目标。基线变化时由执行者重新合并并验收。"""
    head, base_sha = approved['head'], approved['base_sha']
    if (repo_branch(root) != base or repo_branch(wt) != branch
            or _git(root, 'rev-parse', f'refs/heads/{base}')[1] != base_sha
            or _git(wt, 'rev-parse', 'HEAD')[1] != head):
        raise WorktreeError('approval_stale', '待合入提交或目标基线已变化')
    dirty = dirty_files(wt)
    if dirty:
        raise WorktreeError('dirty', 'worktree 里还有未提交的改动', dirty)
    if _git(root, 'merge-base', '--is-ancestor', base_sha, head)[0]:
        raise WorktreeError('approval_stale', '待合入提交还未包含目标基线')
    rc, count, _ = _git(root, 'rev-list', '--count', f'{base_sha}..{head}')
    if rc:
        raise WorktreeError('approval_stale', '无法计算已批准的提交范围')
    rc, _, err = _git(root, 'merge', '--ff-only', head)
    if rc:
        raise WorktreeError('root_dirty' if 'overwritten' in err else 'ff_failed', '已批准的提交无法快进到目标分支')
    return dict(landed=int(count), sha=head)


def _land_locked(root, wt, branch, base):
    cur = repo_branch(root)
    if not cur:
        raise WorktreeError('detached', f'主检出 {root} 不在任何分支上，没法合回')
    base = base or cur
    if base != cur:
        raise WorktreeError('base_moved', f'主检出当前在 {cur}，不是开工时的 {base}；请子脑决定合到哪')
    if is_worktree(wt):
        dirty = dirty_files(wt)
        if dirty:
            raise WorktreeError('dirty', 'worktree 里还有未提交的改动：' + '、'.join(dirty[:10]), dirty)
    err = ''
    for attempt in range(LAND_RETRIES):
        rc, n, _ = _git(root, 'rev-list', '--count', f'{base}..{branch}')
        if rc:
            raise WorktreeError('no_branch', f'找不到分支 {branch}')
        if int(n or 0) == 0:
            _, sha, _ = _git(root, 'rev-parse', base)
            return dict(landed=0, sha=sha)
        rc, behind, _ = _git(root, 'rev-list', '--count', f'{branch}..{base}')
        if int(behind or 0) and is_worktree(wt):
            # 分支里已经有合并 base 的提交（执行者按要求 merge main 解过冲突），rebase 会把那些冲突重放一遍：
            # 这种分支直接在 worktree 里 merge base；没有合并提交的照旧先 rebase，rebase 冲突时再退回 merge 试一次（12-12 #36/#37/#56）。
            _, merges, _ = _git(wt, 'rev-list', '--merges', '--count', f'{base}..{branch}')
            rc, rerr = 1, ''
            if not int(merges or 0):
                rc, _, rerr = _git(wt, 'rebase', base, timeout=300)
                if rc:
                    _git(wt, 'rebase', '--abort')
                    if 'index.lock' in rerr and attempt < LAND_RETRIES - 1:
                        err = rerr
                        time.sleep(LAND_BACKOFF[min(attempt, len(LAND_BACKOFF) - 1)])
                        continue
            if rc:
                rc, _, merr = _git(wt, 'merge', '--no-edit', base, timeout=120)
                if rc:
                    _, files, _ = _git(wt, 'diff', '--name-only', '--diff-filter=U')
                    _git(wt, 'merge', '--abort')
                    if 'index.lock' in merr and attempt < LAND_RETRIES - 1:
                        err = merr
                        time.sleep(LAND_BACKOFF[min(attempt, len(LAND_BACKOFF) - 1)])
                        continue
                    raise WorktreeError('conflict', f'把 {base} 合进 {branch} 时有冲突（rebase 和 merge 都试过）',
                                        files.splitlines())
        rc, _, err = _git(root, 'merge', '--ff-only', branch)
        if rc == 0:
            _, sha, _ = _git(root, 'rev-parse', 'HEAD')
            return dict(landed=int(n), sha=sha)
        if 'overwritten' in err or 'would be overwritten' in err:
            raise WorktreeError('root_dirty', f'主检出里有未提交的改动会被这次合并覆盖：{err[-400:]}')
        if attempt < LAND_RETRIES - 1:
            # 主检出有人正在提交（index.lock）或 main 期间又前进了：退避后重新 rebase 再试
            time.sleep(LAND_BACKOFF[min(attempt, len(LAND_BACKOFF) - 1)])
    why = '主检出的 index.lock 一直被占着（有人在主目录提交 / git 进程卡住）' if 'index.lock' in err else err[-300:]
    raise WorktreeError('ff_failed', f'快进合并 {branch} 到 {base} 连续 {LAND_RETRIES} 次失败：{why}')


def remove(root, wt, branch):
    """合回后清理：worktree 干净才删（不 --force），分支已合入才删（-d）。返回 (是否删了, 说明)。"""
    if is_worktree(wt):
        if dirty_files(wt):
            return False, 'worktree 里有未提交改动，保留'
        chk = Path(wt) / '.mashu' / 'check.sh'
        if chk.is_file() and _git(wt, 'ls-files', '--error-unmatch', '.mashu/check.sh')[0]:
            chk.unlink()          # ensure() 复制进来的检查脚本，不删 git worktree remove 会当成未跟踪文件拒绝
        rc, _, err = _git(root, 'worktree', 'remove', str(wt))
        if rc:
            return False, f'git worktree remove 失败：{err}'
    _git(root, 'worktree', 'prune')
    rc, _, _ = _git(root, 'branch', '-d', branch)
    return True, '已清理' + ('' if rc == 0 else f'（分支 {branch} 未合入，保留）')
