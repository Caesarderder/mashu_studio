"""发布与批处理共用一个槽位，批处理逐项让出槽位。"""
import argparse
from contextlib import contextmanager
import fcntl
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time
import uuid

try:
    from . import check_result
except ImportError:
    import check_result

FAIR_WAIT = 120
TASK_TIMEOUT = 600


def _paths(home):
    root = Path(home)
    return root / 'heavy-tasks.json', root / '.heavy-register.lock', root / '.heavy-slot.lock'


def _alive(job):
    try:
        os.kill(job['pid'], 0)
        return True
    except (OSError, KeyError, TypeError):
        return False


def _active(state):
    return {key: job for key, job in state.items()
            if isinstance(job, dict) and {'state', 'kind', 'queued_at', 'urgent'} <= job.keys() and _alive(job)}


def _next(state, now):
    def priority(item):
        job = item[1]
        if job['urgent']:
            return 0, job['queued_at']
        if job['kind'] == 'release' or now - job['queued_at'] >= FAIR_WAIT:
            return 1, job['queued_at']
        return 2, job['queued_at']
    return min((item for item in state.items() if item[1]['state'] == 'queued'), key=priority,
               default=(None, None))[0]


@contextmanager
def slot(home, kind, source, *, urgent=False, clock=time.time, sleep=time.sleep):
    index, registry, lease = _paths(home)
    index.parent.mkdir(parents=True, exist_ok=True)
    ident = uuid.uuid4().hex
    job = dict(kind=kind, source=source, pid=os.getpid(), urgent=urgent, state='queued', queued_at=clock())
    with open(lease, 'a') as handle:
        try:
            while True:
                with check_result.locked(registry):
                    jobs = _active(check_result.read(index))
                    jobs[ident] = job
                    acquired = False
                    if _next(jobs, clock()) == ident:
                        try:
                            fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                            acquired = True
                            job.update(state='running', started_at=clock())
                        except BlockingIOError:
                            pass
                    check_result.write(index, jobs)
                if acquired:
                    break
                sleep(0.5)
            yield handle.fileno()
        finally:
            with check_result.locked(registry):
                jobs = _active(check_result.read(index))
                jobs.pop(ident, None)
                check_result.write(index, jobs)


def snapshot(home):
    index, _, _ = _paths(home)
    return list(_active(check_result.read(index)).values())[:20]


def _process(kind, source, outdir, fd):
    tool = shutil.which('ffmpeg')
    if not tool:
        raise ValueError('缺少 FFmpeg，请安装 ffmpeg 和 ffprobe')
    if not source.is_file():
        raise ValueError(f'找不到输入文件 {source}')
    if kind == 'verify':
        probe = shutil.which('ffprobe')
        if not probe:
            raise ValueError('缺少 ffprobe')
        metadata = subprocess.run([probe, '-v', 'error', '-show_streams', '-of', 'json', '-i', str(source)],
                                  check=True, capture_output=True, text=True, timeout=30, pass_fds=(fd,))
        subprocess.run([tool, '-nostdin', '-v', 'error', '-xerror', '-threads', '2', '-i', str(source),
                        '-map', '0:v?', '-map', '0:a?', '-f', 'null', '-'],
                       check=True, timeout=TASK_TIMEOUT, pass_fds=(fd,))
        print(metadata.stdout.strip(), flush=True)
        return
    ext = '.mp4' if kind == 'transcode' else '.jpg'
    target = outdir / (source.name + ext)
    options = (['-map', '0:v:0', '-map', '0:a?', '-c:v', 'libx264', '-c:a', 'aac', '-movflags', '+faststart']
               if kind == 'transcode' else ['-vf', 'scale=640:-2', '-frames:v', '1'])
    with tempfile.TemporaryDirectory(prefix='.mashu-media-', dir=outdir) as tmp:
        staged = Path(tmp) / target.name
        subprocess.run([tool, '-nostdin', '-hide_banner', '-loglevel', 'error', '-threads', '2', '-i',
                        str(source), *options, '-threads', '2', str(staged)],
                       check=True, timeout=TASK_TIMEOUT, pass_fds=(fd,))
        os.link(staged, target)  # 原子交付，已有文件保留
    print(target, flush=True)


def main(args=None):
    parser = argparse.ArgumentParser(prog='mashu-dev heavy', description='按文件调度媒体批处理')
    parser.add_argument('kind', choices=['transcode', 'thumbnail', 'verify', 'status'])
    parser.add_argument('files', nargs='*', type=Path)
    parser.add_argument('--output-dir', type=Path)
    parser.add_argument('--urgent', action='store_true', help='紧急批处理优先排下一个槽位')
    opt = parser.parse_args(args)
    home = Path(os.environ['MASHU_HOME'])
    if opt.kind == 'status':
        import json
        print(json.dumps(snapshot(home), ensure_ascii=False, indent=2))
        return 0
    if not opt.files or (opt.kind != 'verify' and not opt.output_dir):
        parser.error('需要输入文件，转码或缩略图还需指定 --output-dir')
    if opt.output_dir:
        opt.output_dir.mkdir(parents=True, exist_ok=True)
    failed = False
    source = os.environ.get('MASHU_SESSION') or 'cli'
    for path in opt.files:
        try:
            with slot(home, opt.kind, source, urgent=opt.urgent) as fd:
                _process(opt.kind, path.resolve(), opt.output_dir, fd)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            failed = True
            print(f'处理失败 {path}：{exc}', file=sys.stderr)
    return int(failed)


if __name__ == '__main__':
    sys.exit(main())
