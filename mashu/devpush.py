"""#60 A（自迭代 #128）：发布后只把线上版本推到 origin/main。

12-12 #388 发布 fb09e68 后手敲 `git push origin main`，把 main 上还没发布的 3839dcd 带上了 origin（#472）。
「只推线上版本」写在规则里，但没有命令去执行它。

入口：
  bin/mashu-dev push [--dry-run] [--remote origin]   推线上 sha 到 <remote>/main（git push <remote> <sha>:refs/heads/main）
  bin/mashu-dev push --install-hook                  只安装 pre-push 钩子
推之前核对（任一不满足就拒绝，记 push-guard/warn 事件）：
  1. 线上 sha（state/runtime 快照的 HEAD，没有快照用 runtime.json 的 sha）是 origin/main 的快进后代（先 fetch）；
  2. 本机 /api/state 返回的 runtime.sha 等于它（服务真的在跑这个版本）。
pre-push 钩子：推送目标是 refs/heads/main 时，推的 sha 必须等于线上 sha，否则拒绝；推分支不受影响。
已有的 pre-push 钩子改名为 pre-push.mashu-chained，由新钩子先链式调用。
"""
import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.error
import urllib.request

sys.path.insert(0, str(Path(__file__).resolve().parent))

HOOK_MARK = 'mashu-pre-push-guard'
CHAINED = 'pre-push.mashu-chained'
ZERO = '0' * 40

HOOK_SRC = r'''#!/bin/sh
# mashu-pre-push-guard：推到 main 的只能是线上版本（mashu-dev 安装，见 mashu/devpush.py，#60 A / 自迭代 #128）
hookdir=$(cd "$(dirname "$0")" && pwd)
input=$(cat)
if [ -x "$hookdir/pre-push.mashu-chained" ]; then
  printf '%s\n' "$input" | "$hookdir/pre-push.mashu-chained" "$@" || exit $?
fi
common=$(git rev-parse --path-format=absolute --git-common-dir 2>/dev/null || git rev-parse --git-common-dir)
root=$(cd "$common/.." && pwd)
home=${MASHU_HOME:-$root/state}
live=''
if [ -e "$home/runtime/.git" ] && [ -f "$home/runtime/mashu/studio.py" ]; then
  live=$(git -C "$home/runtime" rev-parse HEAD 2>/dev/null)
fi
if [ -z "$live" ] && [ -f "$home/runtime.json" ]; then
  live=$(sed -n 's/^  "sha": *"\([0-9a-f]*\)".*/\1/p' "$home/runtime.json" | head -1)
fi
bad=$(printf '%s\n' "$input" | while read -r lref lsha rref rsha; do
  [ "$rref" = "refs/heads/main" ] || continue
  if [ "$lsha" = "0000000000000000000000000000000000000000" ]; then echo "不允许删除远端 main"; continue; fi
  if [ -z "$live" ]; then echo "找不到线上版本（$home/runtime），不推 main"; continue; fi
  if [ "$lsha" != "$live" ]; then echo "要推的 $lsha 不是线上版本 $live"; fi
done)
if [ -n "$bad" ]; then
  echo "[麻薯] 拒绝推送 main：$bad" >&2
  echo "[麻薯] 发布后只用 bin/mashu-dev push 推线上版本；main 的 HEAD 不等于线上版本时，先查是谁动了 main。" >&2
  exit 1
fi
exit 0
'''


def _git(repo, *args, timeout=60):
    r = subprocess.run(['git', '-C', str(repo), *args], capture_output=True, text=True, timeout=timeout)
    return r.returncode, (r.stdout or '').strip(), (r.stderr or '').strip()


def is_ancestor(repo, ancestor, descendant):
    rc, _, _ = _git(repo, 'merge-base', '--is-ancestor', ancestor, descendant)
    return {0: True, 1: False}.get(rc)


def fetch_origin_main(repo):
    """刷新 origin/main，即使仓库使用自定义 fetch refspec。返回 (sha, 告警)。"""
    ref = 'refs/remotes/origin/main'
    try:
        rc, _, _ = _git(repo, 'fetch', '--quiet', '--no-tags', '--no-recurse-submodules', '--no-write-fetch-head',
                        'origin', f'+refs/heads/main:{ref}', timeout=10)
        if rc != 0:
            return '', '告警：git fetch origin main 失败，跳过 origin/main 检查'
        rc, sha, _ = _git(repo, 'rev-parse', '--verify', '--quiet', ref)
        if rc == 0 and sha:
            return sha, ''
    except subprocess.TimeoutExpired:
        return '', '告警：刷新 origin/main 超时，跳过 origin/main 检查'
    except OSError:
        return '', '告警：无法运行 Git，跳过 origin/main 检查'
    return '', '告警：找不到 origin/main，跳过 origin/main 检查'


def hooks_dir(repo):
    rc, out, _ = _git(repo, 'rev-parse', '--path-format=absolute', '--git-common-dir')
    if rc != 0 or not out:
        rc, out, _ = _git(repo, 'rev-parse', '--git-common-dir')
        out = str((Path(repo) / out).resolve()) if rc == 0 and out and not Path(out).is_absolute() else out
    if not out:
        return None
    rc2, hp, _ = _git(repo, 'config', '--local', '--get', 'core.hooksPath')
    if rc2 == 0 and hp:       # 只认仓库自己的 hooksPath：全局 hooksPath 会把钩子装进别的仓库也用的目录，推那些仓库的 main 全被拒
        return Path(hp) if Path(hp).is_absolute() else Path(out).parent / hp
    rc3, ghp, _ = _git(repo, 'config', '--get', 'core.hooksPath')
    if rc3 == 0 and ghp:
        return None           # 全局 hooksPath 生效时 .git/hooks 不会被执行，装了也没用：不装，调用方报 skip
    return Path(out) / 'hooks'


def install_hook(repo):
    """装 pre-push 钩子：已是我们的就更新；别人的改名为 pre-push.mashu-chained 链式调用。返回 installed / present / chained / skip。"""
    d = hooks_dir(repo)
    if not d:
        return 'skip'
    d.mkdir(parents=True, exist_ok=True)
    hook = d / 'pre-push'
    status = 'installed'
    if hook.exists():
        cur = hook.read_text(errors='ignore')
        if HOOK_MARK in cur:
            if cur == HOOK_SRC:
                return 'present'
        else:
            chained = d / CHAINED
            if chained.exists():
                raise RuntimeError(f'{hook} 和 {chained} 都已存在，不知道该链哪个；请人工合并后再装')
            hook.rename(chained)
            status = 'chained'
    hook.write_text(HOOK_SRC)
    hook.chmod(0o755)
    return status


def live_sha(home):
    """线上快照的 sha：state/runtime 快照的 HEAD，没有快照用 runtime.json 的 sha。"""
    rdir = Path(home) / 'runtime'
    if (rdir / '.git').exists() and (rdir / 'mashu' / 'studio.py').is_file():
        rc, out, _ = _git(rdir, 'rev-parse', 'HEAD')
        if rc == 0 and out:
            return out
    try:
        return (json.loads((Path(home) / 'runtime.json').read_text()).get('sha') or '').strip()
    except (OSError, ValueError, AttributeError):
        return ''


def served_sha(port, token, home=None, timeout=20):
    """本机服务 /api/state 返回的 runtime.sha；连不上返回 ''。
    runtime.sha 读的是磁盘上的快照，旧进程也会答新 sha（release_health.is_new_instance 的教训）：
    服务进程启动时间（server.started）早于这次发布（runtime.json released_at）时返回 ''，当成「服务没在跑这个版本」。"""
    req = urllib.request.Request(f'http://127.0.0.1:{int(port)}/api/state', headers={'X-Mashu-Token': token or ''})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode('utf-8'))
    except (OSError, ValueError, urllib.error.URLError):
        return ''
    if not isinstance(data, dict):
        return ''
    sha = str((data.get('runtime') or {}).get('sha') or '')
    if sha and home and process_older_than_release(data, home):
        return ''
    return sha


def process_older_than_release(data, home):
    """/api/state 的 server.started 早于 runtime.json 的 released_at（留 5 秒余量）→ 进程还是发布前起的。拿不到时间不判。"""
    import datetime
    try:
        started = float((data.get('server') or {}).get('started') or 0)
        rel = (json.loads((Path(home) / 'runtime.json').read_text()).get('released_at') or '').strip()
        rel_ts = datetime.datetime.fromisoformat(rel).timestamp() if rel else 0
    except (OSError, ValueError, TypeError, AttributeError):
        return False
    return bool(started and rel_ts and started + 5 < rel_ts)


def check(repo, sha, served, remote='origin', branch='main', fetch=True):
    """推送前核对。返回 (可以推?, 说明, 远端 sha)。可以推但远端已经是它时说明里写「已是最新」。"""
    if not sha:
        return False, '找不到线上版本（state/runtime 快照和 runtime.json 都没有 sha）', ''
    rc, full, _ = _git(repo, 'rev-parse', '--verify', '--quiet', f'{sha}^{{commit}}')
    if rc != 0:
        return False, f'线上版本 {sha[:12]} 不在本地仓库里', ''
    if served != full:
        return False, (f'本机服务 /api/state 的 runtime.sha 是 {served[:12] or "（拿不到，服务没起来？）"}，不等于线上版本 {full[:12]}；'
                       '先确认服务真的在跑这个版本再推'), ''
    if fetch:
        rc, _, err = _git(repo, 'fetch', '--quiet', remote, branch, timeout=120)
        if rc != 0:
            return False, f'git fetch {remote} {branch} 失败：{err[-300:]}', ''
    rc, rsha, _ = _git(repo, 'rev-parse', '--verify', '--quiet', f'refs/remotes/{remote}/{branch}')
    if rc != 0 or not rsha:
        return False, f'找不到 {remote}/{branch}（先 git fetch {remote}）', ''
    if rsha == full:
        return True, f'{remote}/{branch} 已经是线上版本 {full[:12]}，不用推', rsha
    if not is_ancestor(repo, rsha, full):
        return False, (f'线上版本 {full[:12]} 不是 {remote}/{branch}（{rsha[:12]}）的快进后代：远端有本地没有的提交，'
                       '或线上版本回滚过；先查清楚再推，不要强推'), rsha
    return True, f'{remote}/{branch} {rsha[:12]} → 线上版本 {full[:12]}（快进）', rsha


def _log(kind, level='info', **detail):
    try:
        import studio
        conn = studio.db()
        try:
            studio.log_event(conn, kind, level=level, **detail)
        finally:
            conn.close()
    except Exception:
        pass


def main(argv=None):
    ap = argparse.ArgumentParser(prog='mashu-dev push', description='只把线上版本推到 origin/main（#60 A）')
    ap.add_argument('--remote', default='origin')
    ap.add_argument('--dry-run', action='store_true', help='只核对，不推')
    ap.add_argument('--install-hook', action='store_true', help='只安装 pre-push 钩子')
    args = ap.parse_args(argv)
    import studio
    repo = studio.CONTENT
    try:
        hook = install_hook(repo)
    except RuntimeError as exc:
        print(f'pre-push 钩子没装上：{exc}', file=sys.stderr)
        hook = 'skip'
    if args.install_hook:
        print(f'pre-push 钩子：{ {"installed": "已安装", "present": "已是最新", "chained": "已安装（原钩子改名为 pre-push.mashu-chained 链式调用）", "skip": "没装（不是 git 仓库）"}[hook] }')
        return 0
    sha = live_sha(studio.HOME)
    import release_progress
    meta = studio.read_runtime_meta()
    push_attempt = meta.get('release_attempt') if meta.get('sha') == sha and args.remote == 'origin' and not args.dry_run else None
    started = time.monotonic()

    def receipt(status, reason=None):
        release_progress.receipt(studio.HOME, sha, 'push', status, attempt=push_attempt, reason=reason,
                                 seconds=None if status == 'running' else time.monotonic() - started)

    receipt('running')
    try:
        token = studio.cfgfile.ensure_web_token(studio.HOME / 'studio.json')
    except Exception:
        token = ''
    served = served_sha(int(studio.cfg('port')), token, home=studio.HOME)
    try:
        ok, why, rsha = check(repo, sha, served, remote=args.remote)
    except (OSError, subprocess.TimeoutExpired):
        receipt('failed', '推送前检查出错或超时')
        raise
    if not ok:
        receipt('failed', '推送门禁未通过，核对线上版本与远端主线')
        _log('push-guard', level='warn', sha=sha[:12], served=served[:12], remote=f'{args.remote}/main', why=why[:300])
        print(f'拒绝推送：{why}', file=sys.stderr)
        return 1
    if rsha == sha or args.dry_run:
        receipt('completed')
        print(why + ('（--dry-run，没推）' if args.dry_run and rsha != sha else ''))
        return 0
    try:
        r = subprocess.run(['git', '-C', str(repo), 'push', args.remote, f'{sha}:refs/heads/main'], text=True)
    except OSError:
        receipt('failed', 'Git 推送无法执行')
        raise
    if r.returncode != 0:
        receipt('failed', 'Git 推送失败')
        _log('push-guard', level='warn', sha=sha[:12], remote=f'{args.remote}/main', why='git push 失败')
        print('git push 失败（见上面的输出）', file=sys.stderr)
        return r.returncode
    _log('push-main', sha=sha[:12], remote=f'{args.remote}/main', prev=rsha[:12])
    receipt('completed')
    print(f'已推送：{why}')
    return 0


if __name__ == '__main__':
    sys.exit(main())
