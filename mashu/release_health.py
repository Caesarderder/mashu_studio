"""发布后健康检查（#64/#71/#72/#73）：切换快照并重启后，由脱离的子进程请求新实例 /api/state，不过就自动切回。

只用标准库、不 import studio：发布进程（网页服务自己）马上会被重启，新快照的代码也可能是坏的。
发布进程在内存里持有本文件源码，用 `python3 -c <源码> <参数 JSON>` 起子进程（见 studio.spawn_release_health）。

参数显式给端口（port）和数据目录（home）。目标是正式端口、数据目录却不是 <仓库>/state 时直接报错退出：
否则单测之类的临时实例会去请求、重启正式服务（11-29 22:12 发生过）。

检查（冷启动、缓存后各请求一次，只认 server.started 晚于切换时间 switched_at 的新实例；连不上、旧实例应答都在 wait_up 内重试）：
HTTP 200、runtime.sha 等于新版本、耗时不超过上限、项目数和预设数不少于切换前。
- 通过：runtime.json 记 last_healthy_sha = 新版本。
- 不过：先在 <home>/logs/release-health-*.json 写结构化记录（新旧 sha、失败步骤、每次请求的开始时间 / 耗时 / 异常类型 /
  应答进程的 pid 和 server.started、新旧进程 pid、监听端口的 pid），新版本进隔离清单（runtime.json quarantine），
  快照切回 last_healthy_sha（没有就 prev_sha）、重启服务，再用旧版代码记 error 事件（where=release-health）、审计和主对话提示（附记录路径）。
"""
import http.client
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

OFFICIAL_PORT = 8770
QUARANTINE_KEEP = 20


class GuardError(RuntimeError):
    pass


def guard(cfg):
    """正式端口只能配正式数据目录（<仓库>/state）。不满足就抛 GuardError，什么都不做。"""
    port = int(cfg['port'])
    home = Path(cfg['home']).resolve()
    official = (Path(cfg['content']) / 'state').resolve()
    if port == int(cfg.get('official_port') or OFFICIAL_PORT) and home != official:
        raise GuardError(f'目标是正式端口 {port}，数据目录却是 {home}（不是 {official}），拒绝检查和回滚')


def state_url(cfg):
    return cfg.get('url') or f'http://127.0.0.1:{int(cfg["port"])}/api/state'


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
        raise ConnectionError(f'{type(exc.reason).__name__}: {exc.reason}') from exc
    except (ConnectionError, OSError, http.client.HTTPException) as exc:
        raise ConnectionError(f'{type(exc).__name__}: {exc}') from exc
    try:
        data = json.loads(body.decode('utf-8'))
    except ValueError:
        data = {}
    return status, data if isinstance(data, dict) else {}, time.time() - t0


def listen_pid(port):
    """监听该端口的进程 pid（lsof），拿不到返回 None。"""
    try:
        r = subprocess.run(['lsof', '-nP', f'-iTCP:{int(port)}', '-sTCP:LISTEN', '-t'], capture_output=True, text=True, timeout=10)
        pids = [int(x) for x in r.stdout.split() if x.strip().isdigit()]
        return pids[0] if pids else None
    except (OSError, subprocess.SubprocessError, ValueError):
        return None


def cold_limit(cfg):
    """冷启动那一次的耗时上限：新进程刚起来、首拍调度和缓存都没热，比稳态宽（默认 2 倍、至少 10 秒）。
    稳态（缓存后）仍按 limit 判；切换前的真实数据测速也仍是 limit（11-30 21:43 a526fab 冷启动 5.04s 被误判，同机对照新旧一样快）。"""
    return float(cfg.get('cold_limit') or max(cfg['limit'] * 2, 10))


def judge(status, data, secs, cfg, label, limit=None):
    """一次请求的结论：None 表示通过，否则返回原因。"""
    limit = cfg['limit'] if limit is None else limit
    if status != 200:
        return f'{label}请求返回 HTTP {status}'
    sha = ((data.get('runtime') or {}).get('sha') or '')
    if sha != cfg['new_sha']:
        return f'{label}线上版本是 {sha[:7] or "未知"}，不是 {cfg["new_sha"][:7]}'
    if secs > limit:
        return f'{label}状态接口耗时 {secs:.1f}s，超过 {limit:g}s'
    before = cfg.get('before') or {}
    for key, name in (('films', '项目数'), ('presets', '预设数')):
        n = len(data.get(key) or [])
        if n < int(before.get(key) or 0):
            return f'{label}{name} {n} 少于切换前的 {before[key]}'
    return None


def is_new_instance(data, cfg):
    """按实例判断新旧：响应里的 server.started 晚于切换时间才是新进程。
    不能看 runtime.sha：它读的是磁盘上已改好的 runtime.json，旧进程被杀之前也会答新 sha（11-29 22:26 a539d94 误判回滚）。"""
    switched = cfg.get('switched_at')
    if not switched:
        return True
    try:
        return float((data.get('server') or {}).get('started') or 0) > float(switched)
    except (TypeError, ValueError):
        return False


def _fetch_new(cfg, fetch, sleep, clock, deadline, label, attempts, limit=None):
    """在 deadline 前拿到一份新实例的状态：连不上、旧实例应答、非 200、超时都继续重试。每次请求记进 attempts。
    返回 ((status, data, secs), None) 或 (None, 原因)。"""
    last = '新实例没有响应'
    limit = cfg['limit'] if limit is None else limit
    while clock() < deadline:
        rec = dict(step=label.rstrip('：'), start=round(time.time(), 3))
        attempts.append(rec)
        try:
            status, data, secs = fetch(state_url(cfg), cfg['token'], limit + 1)
        except TimeoutError as exc:
            rec.update(secs=limit + 1, error='TimeoutError', detail=str(exc)[:200])
            last = f'{label}状态接口超过 {limit + 1:g}s 没返回'
            continue
        except ConnectionError as exc:
            rec.update(secs=round(time.time() - rec['start'], 3), error='ConnectionError', detail=str(exc)[:200])
            last = f'{label}连不上：{exc}'
            sleep(1)
            continue
        srv = data.get('server') or {}
        new = is_new_instance(data, cfg)
        rec.update(secs=round(secs, 3), status=status, sha=((data.get('runtime') or {}).get('sha') or '')[:12],
                   pid=srv.get('pid'), started=srv.get('started'), instance='new' if new else 'old',
                   lock_wait=srv.get('lock_wait'), lock_holder=srv.get('lock_holder'),
                   first_tick=srv.get('first_tick'))
        if status != 200:
            last = f'{label}请求返回 HTTP {status}'
            sleep(1)
            continue
        if not new:
            last = f'{label}一直是旧实例在应答'
            sleep(1)
            continue
        return (status, data, secs), None
    return None, f'{cfg["wait_up"]}s 内{last}'


def check(cfg, fetch=fetch_state, sleep=time.sleep, clock=time.time):
    """返回 dict(ok, reason, step, cold, cached, attempts)。冷启动、缓存后各要一份新实例的应答。"""
    attempts = []
    deadline = clock() + cfg['wait_up']
    got, why = _fetch_new(cfg, fetch, sleep, clock, deadline, '冷启动：', attempts, limit=cold_limit(cfg))
    if got is None:
        return dict(ok=False, reason=why, step='冷启动', cold=None, cached=None, attempts=attempts)
    status, data, cold = got
    why = judge(status, data, cold, cfg, '冷启动：', limit=cold_limit(cfg))
    if why:
        return dict(ok=False, reason=why, step='冷启动', cold=round(cold, 2), cached=None, attempts=attempts)
    got, why = _fetch_new(cfg, fetch, sleep, clock, max(deadline, clock() + 30), '缓存后：', attempts)
    if got is None:
        return dict(ok=False, reason=why, step='缓存后', cold=round(cold, 2), cached=None, attempts=attempts)
    status, data, cached = got
    why = judge(status, data, cached, cfg, '缓存后：')
    return dict(ok=not why, reason=why, step='缓存后' if why else '', cold=round(cold, 2), cached=round(cached, 2),
                attempts=attempts)


def _env(cfg):
    env = {k: v for k, v in os.environ.items()
           if k not in ('MASHU_SESSION', 'MASHU_ROLE', 'MASHU_NAME', 'MASHU_FILM', 'MASHU_SEQ', 'MASHU_SEQ_DIR', 'MASHU_DEV')}
    env.update(NO_OPEN='1', MASHU_HOME=cfg['home'], MASHU_CONTENT=cfg['content'])
    return env


def _meta_path(cfg):
    return Path(cfg['home']) / 'runtime.json'


def _read_meta(cfg):
    try:
        d = json.loads(_meta_path(cfg).read_text())
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def _write_meta(cfg, meta):
    p = _meta_path(cfg)
    tmp = p.with_name('.runtime.json.health.tmp')
    tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2) + '\n')
    os.replace(tmp, p)


def mark_healthy(cfg, result=None):
    """通过：只有通过上线后检查的版本才记为 last_healthy_sha（#73），并记上次发布成功结果（#91）。线上已经不是这个版本就不记。"""
    meta = _read_meta(cfg)
    if meta.get('sha') == cfg['new_sha']:
        now = time.strftime('%Y-%m-%dT%H:%M:%S%z')
        meta['last_healthy_sha'] = cfg['new_sha']
        meta['last_healthy_at'] = now
        cold = (result or {}).get('cold')
        cached = (result or {}).get('cached')
        detail = f'冷启动 {cold}s / 缓存后 {cached}s' if cold is not None and cached is not None else '上线自检通过'
        meta['last_result'] = dict(status='ok', kind='release', sha=cfg['new_sha'],
                                   prev_sha=cfg.get('prev_sha') or '', at=now, ts=time.time(),
                                   cold=cold, cached=cached, summary=f'上线自检通过（{detail}）')
        _write_meta(cfg, meta)


def _mark_health_failed(cfg, reason):
    """自检失败但未完成回滚时，也更新 last_result 避免一直停在自检中（#91）。"""
    meta = _read_meta(cfg)
    if meta:
        now = time.strftime('%Y-%m-%dT%H:%M:%S%z')
        meta['last_result'] = dict(status='failed', kind='release', sha=cfg['new_sha'],
                                   prev_sha=cfg.get('prev_sha') or '', at=now, ts=time.time(),
                                   reason=reason or '上线后自检未通过')
        _write_meta(cfg, meta)


def rollback_target(cfg):
    return cfg.get('rollback_to') or cfg.get('prev_sha') or ''


def _loadavg():
    try:
        return [round(x, 2) for x in os.getloadavg()]
    except OSError:
        return []


def write_record(cfg, result):
    """#71/#97：回滚前写结构化诊断记录（含各次耗时、阈值、负载、锁等待与持有者、首拍 tick 起止），返回路径。"""
    logs = Path(cfg['home']) / 'logs'
    logs.mkdir(parents=True, exist_ok=True)
    attempts = result.get('attempts') or []
    new_att = [a for a in attempts if a.get('instance') == 'new']
    old_att = [a for a in attempts if a.get('instance') == 'old']
    # 取最后一次带锁/首拍信息的应答（优先新实例）
    diag_att = next((a for a in reversed(new_att) if a.get('lock_wait') is not None or a.get('first_tick')), None) or (
        new_att[-1] if new_att else (attempts[-1] if attempts else {})
    )
    cold_secs = [a['secs'] for a in attempts if '冷启动' in str(a.get('step') or '') and a.get('secs') is not None]
    cached_secs = [a['secs'] for a in attempts if '缓存' in str(a.get('step') or '') and a.get('secs') is not None]
    load = _loadavg()
    ncpu = os.cpu_count()
    lim = cfg.get('limit')
    clim = cold_limit(cfg)
    lock_wait = diag_att.get('lock_wait')
    lock_holder = diag_att.get('lock_holder')
    first_tick = diag_att.get('first_tick')
    rec = dict(at=time.strftime('%Y-%m-%dT%H:%M:%S%z'), new_sha=cfg['new_sha'], prev_sha=cfg.get('prev_sha') or '',
               rollback_to=rollback_target(cfg), switched_at=cfg.get('switched_at'), port=cfg['port'], home=cfg['home'],
               step=result.get('step'), reason=result.get('reason'), cold=result.get('cold'), cached=result.get('cached'),
               cold_secs=cold_secs, cached_secs=cached_secs, limit=lim, cold_limit=clim, load=load, ncpu=ncpu,
               lock_wait=lock_wait, lock_holder=lock_holder, first_tick=first_tick,
               old_pid=cfg.get('old_pid') or (old_att[-1].get('pid') if old_att else None),
               old_started=old_att[-1].get('started') if old_att else None,
               new_pid=new_att[-1].get('pid') if new_att else None,
               new_started=new_att[-1].get('started') if new_att else None,
               listen_pid=listen_pid(cfg['port']), attempts=attempts)
    result.update(load=load, ncpu=ncpu, limit=lim, cold_limit=clim, cold_secs=cold_secs, cached_secs=cached_secs,
                  lock_wait=lock_wait, lock_holder=lock_holder, first_tick=first_tick)
    path = logs / f'release-health-{time.strftime("%Y%m%d-%H%M%S")}-{cfg["new_sha"][:7]}.json'
    path.write_text(json.dumps(rec, ensure_ascii=False, indent=2) + '\n')
    return str(path)


def rollback(cfg, reason=''):
    """新版本进隔离清单，快照切回 last_healthy_sha（没有就 prev_sha），写 runtime.json、重启服务。返回出错原因或 None。"""
    guard(cfg)
    target = rollback_target(cfg)
    rdir = cfg['runtime_dir']
    for args in (['checkout', '--detach', '--force', target], ['clean', '-fd']):
        r = subprocess.run(['git', '-C', rdir, *args], capture_output=True, text=True, timeout=60)
        if r.returncode != 0:
            return f'git {args[0]} 失败：{r.stderr.strip()[:300]}'
    meta = _read_meta(cfg)
    now = time.strftime('%Y-%m-%dT%H:%M:%S%z')
    q = [x for x in (meta.get('quarantine') or []) if x != cfg['new_sha']] + [cfg['new_sha']]
    rb_res = dict(status='rollback', kind='release', sha=cfg['new_sha'], rollback_to=target,
                  at=now, ts=time.time(), reason=reason or '上线后自检未通过')
    meta.update(sha=target, prev_sha=cfg['new_sha'], released_by='release-health', quarantine=q[-QUARANTINE_KEEP:],
                released_at=now, reason='新版本没通过上线后检查，自动回到上一个健康版本',
                last_result=rb_res, last_rollback=rb_res)
    _write_meta(cfg, meta)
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
    if hasattr(studio, 'on_release_verified'):
        studio.on_release_verified(conn, a['new_sha'], cold=a.get('cold'), cached=a.get('cached'))
else:
    back = a.get('rollback_to') or a.get('prev_sha') or ''
    studio.log_event(conn, 'error', level='error', where='release-health', err=a['reason'], sha=a['new_sha'], step=a.get('step'),
                     prev=a.get('prev_sha'), rollback_to=a.get('rollback_to'), cold=a.get('cold'), cached=a.get('cached'),
                     rolled_back=a.get('rolled_back'), record=a.get('record'))
    if hasattr(studio, 'record_release_failure'):
        studio.record_release_failure(
            conn, source='release-health', code='health_failed', err=a['reason'], step=a.get('step') or '',
            actor='release-health', entry='health', sha=a['new_sha'], rollback_sha=back,
            rollback=bool(a.get('rolled_back')), cold=a.get('cold'), cached=a.get('cached'),
            attempts=a.get('attempts'), limit=a.get('limit'), cold_limit=a.get('cold_limit'),
            load=a.get('load'), ncpu=a.get('ncpu'), lock_wait=a.get('lock_wait'),
            lock_holder=a.get('lock_holder'), first_tick=a.get('first_tick'), diag_path=a.get('record'),
        )
    else:
        studio.log_event(conn, 'release-fail', level='warn', source='release-health', code='health_failed',
                         err=a['reason'], step=a.get('step'), sha=a['new_sha'], target_sha=a['new_sha'],
                         rollback_sha=back, rollback=bool(a.get('rolled_back')),
                         cold=a.get('cold'), cached=a.get('cached'), cold_secs=a.get('cold_secs'),
                         cached_secs=a.get('cached_secs'), limit=a.get('limit'), cold_limit=a.get('cold_limit'),
                         load=a.get('load'), ncpu=a.get('ncpu'), lock_wait=a.get('lock_wait'),
                         lock_holder=a.get('lock_holder'), first_tick=a.get('first_tick'),
                         diag_path=a.get('record'), record=a.get('record'))
    studio.audit(conn, 'release-health', 'release-rollback' if a.get('rolled_back') else 'release-health-fail', None, None,
                 f"{a['new_sha'][:7]} -> {(a.get('rollback_to') or '')[:7]}：{a['reason']}（记录 {a.get('record') or '无'}）")
    studio.post(conn, 'system', 'assistant', 'report', a['text'], target='assistant')
    if hasattr(studio, 'on_release_rollback'):
        studio.on_release_rollback(conn, a['new_sha'], back, a['reason'], rolled_back=bool(a.get('rolled_back')))
    elif hasattr(studio, 'notify_release'):
        studio.notify_release(conn, a['new_sha'], False,
                              f"{a['new_sha'][:7]} 已回滚，线上仍是 {back[:7] or '未知'}，原因：{a['reason']}，这些改动没生效。")
    conn.commit()
'''


def notify(cfg, result):
    """用当前快照（回滚后就是旧版）的代码记事件、审计、主对话提示、请求方通知与结案。"""
    new7, back7 = cfg['new_sha'][:7], rollback_target(cfg)[:7]
    rec = f'检查记录：{result["record"]}。' if result.get('record') else ''
    if result['ok']:
        text = ''
    elif result.get('rolled_back'):
        text = (f'[系统] 新版本 {new7} 没通过上线后检查（{result["reason"]}），已回到旧版 {back7}，数据未动。'
                f'{new7} 已进隔离清单，网页按钮和 release 不会再切到它。{rec}查清原因前不要重发同一版本。')
    else:
        text = (f'[系统] 新版本 {new7} 没通过上线后检查（{result["reason"]}），'
                + (f'自动回到旧版也失败了：{result.get("rollback_err")}。' if result.get('rollback_err') else '没有可回退的旧版。')
                + f'数据未动。{rec}请主脑手动 mashu-dev release --rollback 或修复。')
    arg = dict(ok=result['ok'], reason=result.get('reason'), step=result.get('step'), cold=result.get('cold'),
               cached=result.get('cached'), cold_secs=result.get('cold_secs'), cached_secs=result.get('cached_secs'),
               attempts=result.get('attempts'), limit=result.get('limit', cfg.get('limit')),
               cold_limit=result.get('cold_limit', cold_limit(cfg)),
               load=result.get('load'), ncpu=result.get('ncpu'),
               lock_wait=result.get('lock_wait'), lock_holder=result.get('lock_holder'),
               first_tick=result.get('first_tick'),
               rolled_back=result.get('rolled_back'), record=result.get('record'),
               new_sha=cfg['new_sha'], prev_sha=cfg.get('prev_sha') or '', rollback_to=rollback_target(cfg), text=text)
    subprocess.run([cfg.get('python') or sys.executable, '-c', NOTIFY_SNIPPET, json.dumps(arg, ensure_ascii=False)],
                   cwd=cfg['runtime_dir'], env=_env(cfg), capture_output=True, text=True, timeout=120)


def run(cfg, fetch=fetch_state, sleep=time.sleep, clock=time.time, do_rollback=rollback, do_notify=notify):
    guard(cfg)
    result = check(cfg, fetch=fetch, sleep=sleep, clock=clock)
    attempt = cfg.get('release_attempt')
    if not attempt:
        return _apply_result(cfg, result, fetch, sleep, clock, do_rollback, do_notify)
    # Launched with -c from the project root, independent of the new runtime snapshot.
    from mashu import check_result, release_progress
    with check_result.locked(Path(cfg['home']) / '.release.lock'):
        meta = _read_meta(cfg)
        if meta.get('sha') != cfg['new_sha'] or meta.get('release_attempt') != attempt:
            return dict(result, stale=True)
        result = _apply_result(cfg, result, fetch, sleep, clock, do_rollback, None)
        status = 'completed' if result['ok'] else 'rollback' if result.get('rolled_back') else 'failed'
        release_progress.receipt(cfg['home'], cfg['new_sha'], 'device', status, attempt=attempt,
                                 reason=None if result['ok'] else f'{result.get("step") or "设备自检"}未通过',
                                 seconds=clock() - cfg['switched_at'])
    do_notify(cfg, result)
    return result


def _apply_result(cfg, result, fetch, sleep, clock, do_rollback, do_notify):
    if result['ok']:
        mark_healthy(cfg, result)
    else:
        result['record'] = write_record(cfg, result)
        if rollback_target(cfg):
            err = rollback(cfg, reason=result.get('reason') or '') if do_rollback is rollback else do_rollback(cfg)
            result['rolled_back'] = err is None
            if err:
                result['rollback_err'] = err
                _mark_health_failed(cfg, result.get('reason') or '')
            else:
                # 等旧版起来再记，免得写进正在重启的库连接里
                deadline = clock() + cfg.get('wait_back', 60)
                while clock() < deadline:
                    try:
                        fetch(state_url(cfg), cfg['token'], 10)
                        break
                    except (ConnectionError, TimeoutError):
                        sleep(1)
        else:
            _mark_health_failed(cfg, result.get('reason') or '')
    if do_notify:
        do_notify(cfg, result)
    return result


if __name__ == '__main__':
    try:
        run(json.loads(sys.argv[1]))
    except GuardError as exc:
        print(f'release-health 拒绝运行：{exc}', file=sys.stderr)
        sys.exit(2)
