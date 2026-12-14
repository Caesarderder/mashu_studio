"""同一检查环境只合并重叠的全量。锁和结果目录由调用方的全机测试锁确定。"""
import contextlib
import fcntl
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

# 这些字段只控制调用者的进度和临时文件位置。
_SHELL_STATE = {'_', 'PWD', 'OLDPWD', 'SHLVL'}
SUITE_DROP = {
    'MASHU_HOME', 'MASHU_CONTENT', 'MASHU_MEMORY', 'MASHU_DEV', 'MASHU_SESSION', 'MASHU_ROLE',
    'MASHU_NAME', 'MASHU_FILM', 'MASHU_SEQ', 'MASHU_SEQ_DIR', 'MASHU_TMUX', 'MASHU_TMUX_SOCKET',
    'MASHU_STATE_PROBE', 'MASHU_FEATURE', 'MASHU_FEATURE_PATHS', 'MASHU_DOCS_MANAGED',
    'MASHU_CHECK_STARTED_FILE', 'MASHU_CHECK_METRICS_FILE', 'MASHU_CHECK_REQUESTED_AT',
}


def read(path):
    try:
        value = json.loads(Path(path).read_text())
        return value if isinstance(value, dict) else {}
    except (OSError, ValueError):
        return {}


def write(path, value):
    path = Path(path)
    with tempfile.NamedTemporaryFile(mode='w', dir=path.parent, delete=False) as fh:
        name = fh.name
        try:
            json.dump(value, fh, ensure_ascii=False)
            fh.flush()
            os.replace(name, path)
        finally:
            Path(name).unlink(missing_ok=True)


def _changed(repo, porcelain):
    for entry in porcelain.split(b'\0'):
        if not entry:
            continue
        # 全量子进程使用隔离的字节码缓存前缀，源目录里的 Python 缓存不参与检查。
        if not entry.startswith(b'!! ') or not entry.endswith(b'__pycache__/'):
            return True
        cache = repo / os.fsdecode(entry[3:])
        if cache.name != '__pycache__' or any(
            child.suffix != '.pyc' or child.is_symlink() or not child.is_file() for child in cache.iterdir()
        ):
            return True
    return False


def identity(start, serial):
    """保守判定。忽略文件也可能参与测试，外部 Python 搜索路径视为环境未知。"""
    import importlib.metadata
    import platform
    if any(os.environ.get(name) for name in ('PYTHONPATH', 'PYTHONHOME', 'GIT_DIR', 'GIT_WORK_TREE',
                                               'VIRTUAL_ENV', 'CONDA_PREFIX', 'MASHU_CHECK_LOCKED')):
        return None
    if any(not os.path.isabs(item) for item in os.get_exec_path()):
        return None

    def git(*args):
        return subprocess.check_output(['git', *args], stderr=subprocess.DEVNULL, timeout=5)

    try:
        repo = Path(git('rev-parse', '--show-toplevel').decode().strip()).resolve()
        if Path.cwd() != repo:
            return None
        sha, tree = git('rev-parse', 'HEAD', 'HEAD^{tree}').decode().splitlines()
        scope = str(Path(start).resolve(strict=True).relative_to(repo))
        state = git('status', '--porcelain=v1', '-z', '--ignored=matching', '--untracked-files=all',
                    '--ignore-submodules=none')
        if _changed(repo, state):
            return None
        if any(path[:1] in b'Sabcdefghijklmnopqrstuvwxyz' for path in git('ls-files', '-v', '-z').split(b'\0') if path):
            return None
        if any(path.startswith((b'120000 ', b'160000 ')) for path in git('ls-files', '--stage', '-z').split(b'\0')):
            return None
        # 跳过 worktree 专属路径，保留仓库和用户的 Git 配置。
        config = git('config', '--null', '--list')
        tools = {}
        for command in ('git', 'bash', 'tmux', 'node', 'npm', 'nice', 'python3'):
            exe = shutil.which(command)
            if exe:
                info = os.stat(exe)
                tools[command] = (os.path.realpath(exe), info.st_size, info.st_mtime_ns)
        packages = []
        for dist in importlib.metadata.distributions():
            origin = dist.read_text('direct_url.json')
            if origin and json.loads(origin).get('dir_info', {}).get('editable'):
                return None
            location = Path(dist.locate_file(''))
            packages.append((dist.metadata['Name'] or '', dist.version or '', str(location), location.stat().st_mtime_ns))
        env = {k: v for k, v in os.environ.items() if k not in _SHELL_STATE | SUITE_DROP}
        parts = (sha, tree, scope, serial, sys.version, sys.executable, platform.platform(),
                 os.cpu_count(), tools, sorted(packages), hashlib.sha256(config).hexdigest(), env)
        key = hashlib.sha256(json.dumps(parts, sort_keys=True).encode()).hexdigest()
        return dict(key=key, sha=sha, tree=tree, scope=scope)
    except (OSError, ValueError, subprocess.SubprocessError):
        return None


@contextlib.contextmanager
def locked(path):
    with open(path, 'a') as handle:
        fcntl.flock(handle, fcntl.LOCK_EX)
        yield


def _take_lease(handle):
    try:
        fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except BlockingIOError:
        return False


class Group:
    def __init__(self, lock, fingerprint, clock=time.time, sleep=time.sleep):
        self.root = Path(f'{lock}.results') / fingerprint['key']
        self.root.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.fingerprint = fingerprint
        self.clock = clock
        self.sleep = sleep
        self.current = self.root / 'current.json'
        self.guard = self.root / 'register.lock'
        self.lease = open(self.root / 'owner.lock', 'a')

    def claim(self, requested=None):
        """在同一把登记锁里观察当前尝试及占用状态。"""
        with locked(self.guard):
            active = read(self.current)
            if not self._lease_held():
                previous = self.root / f"{active.get('attempt', '')}.json"
                result = read(previous)
                if requested is not None and result.get('state') == 'finished' and result['finished'] >= requested:
                    self.path = previous
                    fcntl.flock(self.lease, fcntl.LOCK_UN)
                    return False
                attempt = uuid.uuid4().hex
                self.path = self.root / f'{attempt}.json'
                write(self.path, dict(self.fingerprint, attempt=attempt, state='queued', created=self.clock()))
                write(self.current, {'attempt': attempt})
                for old in self.root.glob('*.json'):
                    if old != self.current and self.clock() - old.stat().st_mtime > 86400:
                        old.unlink(missing_ok=True)
                return True
            self.path = self.root / f"{active['attempt']}.json"
            return False

    def _lease_held(self):
        return not _take_lease(self.lease)

    def update(self, **values):
        write(self.path, dict(read(self.path), **values))

    def result(self, started):
        seen_start = False
        while True:
            with locked(self.guard):
                record = read(self.path)
                if record.get('started') and not seen_start:
                    started()
                    seen_start = True
                if record.get('state') == 'finished':
                    return record
                if read(self.current).get('attempt') != record.get('attempt'):
                    return None
                if _take_lease(self.lease):
                    fcntl.flock(self.lease, fcntl.LOCK_UN)
                    return None
            self.sleep(0.2)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.lease.close()


def results(lock, fingerprint):
    """供合入检查读取精确环境下最近的结果。调用者自行决定时效与门禁。"""
    if not fingerprint:
        return {}
    root = Path(f'{lock}.results') / fingerprint['key']
    attempt = read(root / 'current.json').get('attempt')
    if not attempt:
        return {}
    record = read(root / f'{attempt}.json')
    return {k: v for k, v in record.items() if k != 'output'} if record.get('state') == 'finished' else {}
