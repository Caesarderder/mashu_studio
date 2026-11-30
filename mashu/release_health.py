"""发布后健康检查（#64）：切换快照并重启后，由脱离的子进程请求新实例 /api/state，不过就自动切回旧版。

只用标准库、不 import studio：发布进程（网页服务自己）马上会被重启，新快照的代码也可能是坏的。
发布进程在内存里持有本文件源码，用 `python3 -c <源码> <参数 JSON>` 起子进程（见 studio.spawn_release_health）。

检查（冷启动、缓存后各请求一次）：HTTP 200、runtime.sha 等于新版本、耗时不超过上限、
项目数和预设数不少于切换前。任一不过：快照切回 prev_sha、写 runtime.json、重启服务，
再用旧版代码记 error 事件（where=release-health）、审计和主对话提示。
"""
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path


def fetch_state(url, token, timeout):
    """返回 (status, data, 秒)；连不上抛 ConnectionError，超时抛 TimeoutError。"""
    req = urllib.request.Request(url, headers={'X-Mashu-Token': token})
    t0 = time.time()
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            body = r.read()
            status = r.status
    except urllib.error.HTTPError as exc:
        return exc.code, {}, time.time() - t0
    except (socket.timeout, TimeoutError) as exc:
        raise TimeoutError(str(exc)) from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, (socket.timeout, TimeoutError)):
            raise TimeoutError(str(exc.reason)) from exc
        raise ConnectionError(str(exc.reason)) from exc
    except (ConnectionError, OSError) as exc:
        raise ConnectionError(str(exc)) from exc
    try:
        data = json.loads(body.decode('utf-8'))
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}, time.time() - t0


def judge(status, data, secs, cfg, label):
    """一次请求的结论：None 表示通过，否则返回原因。"""
    if status != 200:
        return f'{label}请求返回 HTTP {status}'
    sha = ((data.get('runtime') or {}).get('sha') or '')
    if sha != cfg['new_sha']:
        return f'{label}线上版本是 {sha[:7] or "未知"}，不是 {cfg["new_sha"][:7]}'
    if secs > cfg['limit']:
        return f'{label}状态接口耗时 {secs:.1f}s，超过 {cfg["limit"]:g}s'
    before = cfg.get('before') or {}
    for key, name in (('films', '项目数'), ('presets', '预设数')):
        n = len(data.get(key) or [])
        if n < int(before.get(key) or 0):
            return f'{label}{name} {n} 少于切换前的 {before[key]}'
    return None


def wait_new(cfg, fetch, sleep, clock):
    """等新实例起来并拿到第一份状态（冷启动）。返回 (status, data, secs) 或 (None, 原因)。"""
    deadline = clock() + cfg['wait_up']
    last = '新实例没有响应'
    while clock() < deadline:
        try:
            status, data, secs = fetch(cfg['url'], cfg['token'], cfg['limit'] + 1)
        except TimeoutError:
            return None, f'冷启动状态接口超过 {cfg["limit"] + 1:g}s 没返回'
        except ConnectionError as exc:
            last = f'新实例连不上：{exc}'
            sleep(1)
            continue
        sha = ((data.get('runtime') or {}).get('sha') or '')
        if status == 200 and sha and sha != cfg['new_sha'] and sha == cfg.get('prev_sha'):
            last = '旧实例还没退出'
            sleep(1)
            continue
        return (status, data, secs), None
    return None, f'{cfg["wait_up"]}s 内{last}'


def check(cfg, fetch=fetch_state, sleep=time.sleep, clock=time.time):
    """返回 dict(ok, reason, cold, cached)。"""
    got, why = wait_new(cfg, fetch, sleep, clock)
    if got is None:
        return dict(ok=False, reason=why, cold=None, cached=None)
    status, data, cold = got
    why = judge(status, data, cold, cfg, '冷启动：')
    if why:
        return dict(ok=False, reason=why, cold=round(cold, 2), cached=None)
    try:
        status, data, cached = fetch(cfg['url'], cfg['token'], cfg['limit'] + 1)
    except TimeoutError:
        return dict(ok=False, reason=f'缓存后状态接口超过 {cfg["limit"] + 1:g}s 没返回', cold=round(cold, 2), cached=None)
    except ConnectionError as exc:
        return dict(ok=False, reason=f'缓存后连不上：{exc}', cold=round(cold, 2), cached=None)
    why = judge(status, data, cached, cfg, '缓存后：')
    return dict(ok=not why, reason=why, cold=round(cold, 2), cached=round(cached, 2))


def _env(cfg):
    env = {k: v for k, v in os.environ.items()
           if k not in ('MASHU_SESSION', 'MASHU_ROLE', 'MASHU_NAME', 'MASHU_FILM', 'MASHU_SEQ', 'MASHU_SEQ_DIR', 'MASHU_DEV')}
    env.update(NO_OPEN='1', MASHU_HOME=cfg['home'], MASHU_CONTENT=cfg['content'])
    return env


def rollback(cfg):
    """快照切回 prev_sha、写 runtime.json、重启服务。返回出错原因或 None。"""
    rdir = cfg['runtime_dir']
    for args in (['checkout', '--detach', '--force', cfg['prev_sha']], ['clean', '-fd']):
        r = subprocess.run(['git', '-C', rdir, *args], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return f'git {args[0]} 失败：{r.stderr.strip()[:300]}'
    meta_path = Path(cfg['home']) / 'runtime.json'
    try:
        meta = json.loads(meta_path.read_text())
    except (OSError, ValueError):
        meta = {}
    meta.update(sha=cfg['prev_sha'], prev_sha=cfg['new_sha'], released_by='release-health',
                released_at=time.strftime('%Y-%m-%dT%H:%M:%S%z'), reason='新版本没通过上线后检查，自动回到旧版')
    tmp = meta_path.with_name('.runtime.json.tmp')
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
    os.replace(tmp, meta_path)
    subprocess.run(cfg['restart_cmd'], cwd=cfg['content'], env=_env(cfg), stdin=subprocess.DEVNULL,
                   stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=120)
    return None


NOTIFY_SNIPPET = r'''
import json, sys
sys.path.insert(0, 'mashu')
import studio
a = json.loads(sys.argv[1])
conn = studio.db()
if a['ok']:
    studio.log_event(conn, 'release-health', level='info', value=a.get('cold'), sha=a['new_sha'], cold=a.get('cold'), cached=a.get('cached'))
else:
    studio.log_event(conn, 'error', level='error', where='release-health', err=a['reason'], sha=a['new_sha'],
                     prev=a.get('prev_sha'), cold=a.get('cold'), cached=a.get('cached'), rolled_back=a.get('rolled_back'))
    studio.audit(conn, 'release-health', 'release-rollback' if a.get('rolled_back') else 'release-health-fail', None, None,
                 f"{a['new_sha'][:7]} -> {(a.get('prev_sha') or '')[:7]}：{a['reason']}")
    studio.post(conn, 'system', 'assistant', 'report', a['text'], target='assistant')
    conn.commit()
'''


def notify(cfg, result):
    """用当前快照（回滚后就是旧版）的代码记事件、审计、主对话提示。"""
    new7, prev7 = cfg['new_sha'][:7], (cfg.get('prev_sha') or '')[:7]
    if result['ok']:
        text = ''
    elif result.get('rolled_back'):
        text = (f'[系统] 新版本 {new7} 没通过上线后检查（{result["reason"]}），已回到旧版 {prev7}，数据未动。'
                '请排查后重新提交，再走 mashu-dev release。')
    else:
        text = (f'[系统] 新版本 {new7} 没通过上线后检查（{result["reason"]}），'
                + (f'自动回到旧版也失败了：{result.get("rollback_err")}。' if result.get('rollback_err') else '没有可回退的旧版。')
                + '数据未动，请主脑手动 mashu-dev release --rollback 或修复。')
    arg = dict(result, new_sha=cfg['new_sha'], prev_sha=cfg.get('prev_sha') or '', text=text)
    subprocess.run([cfg.get('python') or sys.executable, '-c', NOTIFY_SNIPPET, json.dumps(arg, ensure_ascii=False)],
                   cwd=cfg['runtime_dir'], env=_env(cfg), capture_output=True, text=True, timeout=120)


def run(cfg, fetch=fetch_state, sleep=time.sleep, clock=time.time, do_rollback=rollback, do_notify=notify):
    result = check(cfg, fetch=fetch, sleep=sleep, clock=clock)
    if not result['ok'] and cfg.get('prev_sha'):
        err = do_rollback(cfg)
        result['rolled_back'] = err is None
        if err:
            result['rollback_err'] = err
        else:
            # 等旧版起来再记，免得写进正在重启的库连接里
            deadline = clock() + cfg.get('wait_back', 60)
            while clock() < deadline:
                try:
                    fetch(cfg['url'], cfg['token'], 10)
                    break
                except (ConnectionError, TimeoutError):
                    sleep(1)
    do_notify(cfg, result)
    return result


if __name__ == '__main__':
    run(json.loads(sys.argv[1]))
