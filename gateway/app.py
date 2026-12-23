"""网关应用：按 Host 分流。

- 主站 <base_domain>：登录、设备列表、账号 / 设备 / 授权 / 访客链接 / 审计管理接口，设备注册与隧道接入。
- 设备子域名 <设备名>.<base_domain>：校验设备会话与授权后，经隧道转发到该设备本机的麻薯网页服务。

浏览器拿不到设备密钥；主站会话 cookie 只在主站域名，设备子域名的 cookie 由一次性跳转票据换取，按子域名隔离。
"""
import asyncio
import datetime
import hashlib
import json
import sqlite3
import posixpath
import re
import time
import urllib.parse
import zlib
from urllib.parse import parse_qs, quote, unquote, urlparse, urlsplit

from . import mux, portal, security as sec, reset_auth, reset_challenges, reset_grants, reset_reminders
from .httpd import HTTPError, Response, UPGRADED, html_response, json_response, redirect
from .store import Store, StoreError
from .preview import CheckedStream, Previews
from .superadmin import ACTIONS, AdminActions
from .tunnel import Hub, Tunnel, TunnelError
from .wsproto import WSClosed, WSConn, accept_key

SAFE_METHODS = ('GET', 'HEAD', 'OPTIONS')
MAIN_BODY_LIMIT = 1024 * 1024


def reset_details_allowed(user, device):
    return bool(user and device and user.get('id') is not None and user.get('role') != 'guest'
                and device.get('owner_id') == user.get('id'))


def reset_candidate_view(details, account):
    if not isinstance(details, dict) or details.get('account') != account:
        return None
    account_hash, email, credits, usage = (details.get('account_hash'), details.get('email'),
                                            details.get('reset_credits'), details.get('usage'))
    if (not isinstance(account_hash, str) or not re.fullmatch('[0-9a-f]{64}', account_hash)
            or not isinstance(email, str) or not email or len(email) > 200 or not isinstance(credits, dict)
            or type(credits.get('available_count')) is not int or credits['available_count'] < 0
            or not isinstance(usage, dict)):
        return None
    raw = credits.get('credits')
    if raw is not None and not isinstance(raw, list):
        return None
    rows = None if raw is None else []
    for c in (raw or [])[:100]:
        if not isinstance(c, dict):
            continue
        ref, expiry = c.get('ref'), c.get('expires_at')
        if (not isinstance(ref, str) or not re.fullmatch('[0-9a-f]{64}', ref)
                or (expiry is not None and (type(expiry) not in (int, float) or not 0 <= expiry <= 253402300799))):
            continue
        rows.append({'ref': ref, 'type': 'codexRateLimits' if c.get('type') == 'codexRateLimits' else 'unknown',
                     'expires_at': expiry, 'expiry_known': c.get('expiry_known') is True})
    windows = {}
    for key in ('primary', 'secondary'):
        value = usage.get(key)
        windows[key] = value if type(value) in (int, float) and 0 <= value <= 100 else None
    return {'account': account, 'email': email, 'account_hash': account_hash,
            'reset_credits': {'available_count': credits['available_count'], 'credits': rows}, 'usage': windows,
            'reset_blocked': details.get('reset_blocked') is True, 'remote_available': details.get('remote_available') is True}


def shared_quota(quota):
    out = dict(quota)
    items = []
    for item in quota.get('items', []):
        if not isinstance(item, dict):
            continue
        item = {k: v for k, v in item.items() if k != 'account'}
        credits = item.get('reset_credits')
        if isinstance(credits, dict):
            credits = dict(credits)
            if isinstance(credits.get('credits'), list):
                credits['credits'] = [{k: v for k, v in row.items() if k != 'ref'}
                                      for row in credits['credits'] if isinstance(row, dict)]
            item['reset_credits'] = credits
        items.append(item)
    out['items'] = items
    return out


def policy_paths(target):
    """一个请求目标在下游可能被解析成的所有路径（小写），供拒绝规则比对。

    设备上的麻薯（server.py）用 urllib.parse.urlparse 取路径：它会去掉最后一段的「;参数」，
    所以 /api/reveal;x 在麻薯那边就是 /api/reveal。这里把 ;参数、百分号编码、重复斜杠、./.. 都折算掉，
    任何一种形态命中就算命中（宁可多拦，不能漏拦）。"""
    raw = (target or '/').split('?', 1)[0].split('#', 1)[0]
    cands = {raw, urlsplit(target or '/').path, urlparse(target or '/').path}
    out = set()
    for c in cands:
        for v in (c, unquote(c), unquote(unquote(c))):
            v = '/'.join(seg.split(';', 1)[0] for seg in v.replace('\\', '/').split('/'))
            v = re.sub(r'/{2,}', '/', '/' + v.lstrip('/'))
            out.add(v.lower())
            out.add(posixpath.normpath(v).lower())
    return out


# 设备上麻薯的运行状态目录（state/）里有主配置 studio.json（网页令牌、各平台账号令牌）、数据库等；
# 远程经 /api/blob 一律不给读，只放行上传目录和功能工作区。
STATE_OPEN_DIRS = ('uploads', 'worktrees')
SECRET_FILE_NAMES = ('studio.json', 'studio.db', 'studio.db-wal', 'studio.db-shm', 'gateway.db')


def sensitive_device_file(raw):
    """/api/blob 的 path 参数是不是指向设备上麻薯的状态目录 / 密钥文件（远程拒绝）。"""
    p = (raw or '').replace('\\', '/')
    parts = [x for x in posixpath.normpath('/' + p.lstrip('/')).lower().split('/') if x and x != '.']
    if '.mashu-remote' in parts:
        return True
    for i, x in enumerate(parts):
        if x == 'state' and (i + 1 >= len(parts) or parts[i + 1] not in STATE_OPEN_DIRS or i + 2 >= len(parts)):
            return True
    name = parts[-1] if parts else ''
    return name in SECRET_FILE_NAMES or name.endswith(('.db', '.sqlite', '.sqlite3'))


# ---------- 统一界面摘要（/api/overview） ----------
OVERVIEW_TTL = 5.0             # 每台设备的摘要缓存秒数：同一账号多标签、多账号看同一台设备都不重复打设备
OVERVIEW_TIMEOUT = 3.0         # /api/overview 最多等单台设备这么久；没等到不取消，取数在后台继续
OVERVIEW_FETCH_TIMEOUT = 15.0  # 单台设备取数超时（取令牌 + 取状态合计）：跨境链路偶尔一个请求就要好几秒
OVERVIEW_STALE = 60.0          # 在线设备偶尔没取到时，这么久以内照用上一次成功的状态，不报错
TEAM_WAIT = 1.0                # 独立 bot / worker 最多多等这么久
PAGE_RECHECK = 300             # 隔这么久重读一次设备首页，看是不是换了版本
QUICK_WAIT = 0.5               # 打开页面的第一次：摘要没好就先告诉页面设备在线，马上能打开
OVERVIEW_MAX_BYTES = 32 * 1024 * 1024
# ---- #50 设备邮箱 ----
MAIL_TYPES = ('ask', 'fyi', 'handoff', 'done', 'blocked', 'reply')   # ask = question；reply 必须对上一条原消息
MAIL_ID_RX = re.compile(r'^[A-Za-z0-9_.-]{8,80}$')
MAIL_ADDR_RX = re.compile(r'^dev:([a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])?)/([^\s]{1,200})$')
MAIL_MAX_BODY = 32 * 1024
MAIL_TTL = 24 * 3600              # handoff / question / reply 都是 24 小时（设计 4.2）
MAIL_NOTICE_TTL = 7 * 86400       # 网关发的「已过期」通知留 7 天
MAIL_PULL_LIMIT = 50
MAIL_MAX_QUEUED = 1000            # 一台设备最多排这么多条没取走的消息，再多就拒收（防刷）
MAIL_MAX_PER_SENDER = 200         # 其中同一台发件设备最多占这么多条：一个发件方占不满对方的邮箱
MAIL_MAX_ITEM = MAIL_MAX_BODY + 4 * 1024   # 整条消息（含地址、戳）序列化后的字节上限
MAIL_PULL_MAX_BYTES = 2 * 1024 * 1024      # 一次拉取的总字节上限（connector 单帧上限 16MB，留足余量）
MAIL_RATE = 30                    # 每台发件设备每 MAIL_RATE_WINDOW 秒最多交这么多次 put（含被拒的）
MAIL_RATE_WINDOW = 60
AUTH_TIMEOUT = 10.0               # 登记了公钥的设备：连上后这么久没答对挑战就断开
CAP_MAIL, CAP_SIG = 'mail1', 'sig1'
TOKEN_RX = re.compile(rb'window\.MASHU_TOKEN\s*=\s*"([A-Za-z0-9_\-]{8,200})"')
SHELL_MARK = b'id="gwDock"'      # 新版设备页给网关留的那一行（web/index.html）：有它就能在网关里显示自己的完整侧栏
# 与麻薯网页左栏（web/app.js 的 SEQ_ST / needOf / camState）同一套状态键，状态点颜色一致
SEQ_ST = {'stuck': 'stuck', 'apierr': 'apierr', 'terminal': 'terminal', 'sign': 'answer', 'asking': 'relay', 'queued': 'queued',
          'shooting': 'busy', 'waiting': 'waiting', 'peer': 'peer', 'followup': 'followup',
          'close_pending': 'close_pending', 'idle': 'idle', 'blocked': 'blocked', 'wait': 'wait',
          'done': 'done', 'closed': 'done', 'archived': 'archived', 'stopped': 'off'}
ST_RANK = {'approve': 0, 'answer': 0, 'blocked': 1, 'terminal': 1, 'stuck': 1, 'apierr': 1, 'relay': 2, 'busy': 2, 'followup': 2,
           'close_pending': 3, 'queued': 3, 'waiting': 3, 'peer': 3, 'wait': 3, 'done': 4, 'idle': 5, 'off': 6,
           'rest': 6, 'archived': 7}


def _s(v, n=120):
    return str(v if v is not None else '')[:n]


def _since(v):
    """状态说明的起始时间（秒级时间戳，侧栏算「已持续多久」）；旧版设备没有或格式不对时给 None。"""
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) and 0 < v < 1e11 else None


def _worker_activity(crew, now):
    if not isinstance(crew, dict):
        return None
    stamps = (_since(crew.get(key)) for key in ('last_active', 'last_stop'))
    return max((stamp for stamp in stamps if stamp is not None and stamp <= now), default=None)


def _need(reports):
    if not reports:
        return None
    return 'approve' if any(r.get('gate') or r.get('kind') == 'confirm' for r in reports) else 'answer'


def _cam_state(c, off='rest'):
    if not isinstance(c, dict):
        return off
    if c.get('state') == 'queued':
        return 'queued'
    if not c.get('alive'):
        return off
    if c.get('health') in ('stuck', 'apierr'):
        return c['health']
    return 'busy' if c.get('busy') else ('waiting' if c.get('bg') else 'idle')


def _ctx(c):
    """会话的上下文占比（0–100 整数）：只在会话在跑且有数时给，其余 None。"""
    if not isinstance(c, dict) or not c.get('alive'):
        return None
    v = c.get('context_pct')
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    return max(0, min(100, int(round(v * 100))))


def _ctx_f(c):
    n = _ctx(c)
    return {} if n is None else {'ctx': n}


def _pct(v):
    return None if isinstance(v, bool) or not isinstance(v, (int, float)) else max(0, min(100, int(round(v))))


def _win(w):
    """一个额度窗口 → {used: 已用百分比, resets_at: 秒级时间戳}；没数据给 None。"""
    if not isinstance(w, dict):
        return None
    used = _pct(w.get('used_percentage'))
    if used is None:
        return None
    r = w.get('resets_at')
    r = r if isinstance(r, (int, float)) and not isinstance(r, bool) and r > 0 else None
    if r and r > 1e12:
        r = r / 1000.0
    return {'used': used, 'resets_at': int(r) if r else None}


def _gem_win(b):
    if not isinstance(b, dict) or not isinstance(b.get('remaining'), (int, float)) or isinstance(b.get('remaining'), bool):
        return None
    r = b.get('reset')
    r = r if isinstance(r, (int, float)) and not isinstance(r, bool) and r > 0 else None
    return {'used': _pct(100 - b['remaining'] * 100), 'resets_at': int(r / 1000.0 if r and r > 1e12 else r) if r else None}


def summarize_quota(lim):
    """设备 limits → 左下角白名单摘要；券仅保留次数、类型、期限和不透明选择符。
    邮箱样标签换成「账号 N」；共享视图另去掉账号编号和券选择符。"""
    lim = lim if isinstance(lim, dict) else {}
    items = []
    cl = lim.get('claude') if isinstance(lim.get('claude'), dict) else (lim if lim.get('five_hour') or lim.get('seven_day') else {})
    h5, wk = _win(cl.get('five_hour')), _win(cl.get('seven_day'))
    if h5 or wk:
        items.append({'cli': 'claude', 'label': 'Claude', 'h5': h5, 'wk': wk})
    cx = lim.get('codex') if isinstance(lim.get('codex'), dict) else {}
    accts = [a for a in (cx.get('accounts') or []) if isinstance(a, dict)][:20]
    if accts:
        for i, a in enumerate(accts, 1):
            if a.get('disabled') or (a.get('status') and a.get('status') != 'ok') or a.get('kind') == 'api':
                continue
            q = a.get('quota') if isinstance(a.get('quota'), dict) else {}
            if q.get('billing') == 'usage':
                continue
            h5, wk = _win(q.get('five_hour')), _win(q.get('seven_day'))
            raw = a.get('reset_credits')
            credits = None
            if isinstance(raw, dict) and type(raw.get('available_count')) is int and raw['available_count'] >= 0:
                details = raw.get('credits')
                if details is None or isinstance(details, list):
                    rows = None if details is None else []
                    for credit in (details or [])[:100]:
                        if not isinstance(credit, dict):
                            continue
                        expiry = credit.get('expires_at')
                        if expiry is not None and (type(expiry) not in (int, float) or not 0 <= expiry <= 8640000000000):
                            continue
                        ref = credit.get('ref')
                        rows.append({'type': 'codexRateLimits' if credit.get('type') == 'codexRateLimits' else 'unknown',
                                     'expires_at': expiry, 'expiry_known': credit.get('expiry_known') is True,
                                     'ref': ref if isinstance(ref, str) and re.fullmatch('[0-9a-f]{64}', ref) else None})
                    at = raw.get('at')
                    credits = {'available_count': raw['available_count'], 'credits': rows,
                               'at': at if type(at) in (int, float) and 0 < at <= 8640000000000 else None}
            if h5 or wk or credits:
                name = _s(a.get('label'), 40)
                aid = a.get('id') if isinstance(a.get('id'), str) and re.fullmatch(r'[A-Za-z0-9_-]{1,80}', a['id']) else None
                items.append({'cli': 'codex', 'label': 'Codex' + (f' · {name if name and "@" not in name else f"账号 {i}"}' if len(accts) > 1 else ''),
                              'h5': h5, 'wk': wk, 'reset_credits': credits, 'reset_blocked': a.get('reset_blocked') is True, 'account': aid})
    else:
        h5, wk = _win(cx.get('five_hour')), _win(cx.get('seven_day'))
        if h5 or wk:
            items.append({'cli': 'codex', 'label': 'Codex', 'h5': h5, 'wk': wk})
    gm = lim.get('gemini') if isinstance(lim.get('gemini'), dict) else {}
    if gm.get('source') != 'api_placeholder' and isinstance(gm.get('remaining'), (int, float)) and not isinstance(gm.get('remaining'), bool):
        gh5 = gwk = None
        for g in (gm.get('groups') or [])[:1]:
            for b in (g.get('buckets') or []) if isinstance(g, dict) else []:
                if isinstance(b, dict) and b.get('window') == '5h' and not gh5:
                    gh5 = _gem_win(b)
                elif isinstance(b, dict) and b.get('window') == 'weekly' and not gwk:
                    gwk = _gem_win(b)
        if not (gh5 or gwk):
            gwk = _gem_win({'remaining': gm['remaining'], 'reset': gm.get('reset')})
        items.append({'cli': 'gemini', 'label': 'Gemini', 'h5': gh5, 'wk': gwk})
    oc = lim.get('opencode') if isinstance(lim.get('opencode'), dict) else {}
    today, week = oc.get('today'), oc.get('week')
    if all(isinstance(x, (int, float)) and not isinstance(x, bool) for x in (today or 0, week or 0)) and ((today or 0) > 0 or (week or 0) > 0):
        items.append({'cli': 'opencode', 'label': 'OpenCode', 'cost_today': round(float(today or 0), 2), 'cost_week': round(float(week or 0), 2)})
    ats = [x for x in (cl.get('at'), cx.get('at'), gm.get('at'), oc.get('at')) if isinstance(x, (int, float)) and not isinstance(x, bool) and x > 0]
    at = max(ats) if ats else None
    return {'items': items, 'at': int(at / 1000 if at and at > 1e12 else at) if at else None}


def summarize_state(st):
    """把设备麻薯的 /api/state 提炼成设备树要的几个字段（白名单），其余一律丢掉。"""
    st = st if isinstance(st, dict) else {}
    inbox = [r for r in (st.get('inbox') or []) if isinstance(r, dict)]
    running = dict(claude=0, codex=0)
    now = time.time()

    def count_running(camera, state):
        # 和原侧栏 RUN 口径一致。设备状态已经带有会话 provider。
        if isinstance(camera, dict) and state in ('busy', 'followup', 'relay', 'queued', 'waiting', 'peer'):
            cli = camera.get('provider')
            if cli in ('claude', 'codex'):
                running[cli] += 1

    projects = []
    for f in st.get('films') or []:
        if not isinstance(f, dict):
            continue
        fid = f.get('id')
        fin = [r for r in inbox if r.get('film_id') == fid]
        raw_bots = [b for b in (f.get('bots') or []) if isinstance(b, dict) and b.get('id')][:40]
        dflt = next((b['id'] for b in raw_bots if b.get('is_default')), raw_bots[0]['id'] if raw_bots else None)
        sessions, archived = [], 0
        for s in f.get('sequences') or []:
            if not isinstance(s, dict):
                continue
            if s.get('status') == 'archived':
                archived += 1
                continue
            sin = [r for r in fin if r.get('seq_key') == s.get('key')]
            num = s.get('num')
            status = s.get('status')
            state = _need(sin) or (SEQ_ST.get(status, 'unknown') if isinstance(status, str) and status else 'off')
            crew = s.get('crew')
            activity = _worker_activity(crew, now) if state in ('idle', 'off', 'rest') else None
            count_running(crew, state)
            sessions.append({'key': _s(s.get('key'), 200), 'num': num if isinstance(num, int) else None,
                             'title': _s(s.get('title')), 'state': state,
                             'pending': len(sin), 'detail': _s(s.get('detail')),
                             'detail_since': _since(s.get('detail_since')),
                             **_ctx_f(crew),
                             **({'last_activity': activity} if activity is not None else {}),
                             'blocker_kind': s.get('blocker_kind') if s.get('blocker_kind') in ('user', 'wait') else None,
                             **({'bot': _s(s.get('bot'), 80)} if s.get('bot') else {})})
        sessions.sort(key=lambda x: (ST_RANK.get(x['state'], 9), -(x['num'] or 0)))
        prod = f.get('producer')
        state = _need(fin) or ('relay' if f.get('reports') else None)
        if not state:
            state = _cam_state(prod)
            if state == 'idle' and f.get('waits'):
                state = 'peer'
        prod_since = prod.get('detail_since') if isinstance(prod, dict) else None
        # bot（子脑）那一行的状态说明：项目上没挂时从 producer 取（老版本设备只在 producer 上有）
        prod_detail = prod.get('detail') if isinstance(prod, dict) else None
        # #58 工作区的 bot（白名单：名字、默认、状态、待处理、状态说明）；频道 <项目> 是默认的老频道，<项目>@<id> 是别的 bot
        bots = []
        for b in raw_bots:
            bid = _s(b['id'], 80)
            bin_ = [r for r in fin if (r.get('bot') or dflt) == b['id']]
            bprod = b.get('producer')
            bstate = _need(bin_) or ('relay' if b.get('reports') else None)
            if not bstate:
                bstate = _cam_state(bprod)
                if bstate == 'idle' and b.get('waits'):
                    bstate = 'peer'
            count_running(bprod, bstate)
            bots.append({'id': bid, 'name': _s(b.get('name') or bid, 60), 'is_default': bool(b.get('is_default')),
                         'channel': _s(fid, 200) if bid == 'main' else f'{_s(fid, 200)}@{bid}',
                         'state': bstate, 'pending': len(bin_), **_ctx_f(bprod),
                         'detail': _s(b.get('detail') or (bprod.get('detail') if isinstance(bprod, dict) else '')),
                         'detail_since': _since(b.get('detail_since') or (bprod.get('detail_since') if isinstance(bprod, dict) else None))})
        if not bots:
            count_running(prod, state)
        projects.append({'id': _s(fid, 200), 'title': _s(f.get('title') or fid), 'state': state, 'pending': len(fin),
                         'detail': _s(f.get('detail') or prod_detail), 'detail_since': _since(f.get('detail_since') or prod_since),
                         **_ctx_f(prod), 'sessions': sessions, 'archived': archived, **({'bots': bots} if bots else {})})
    main_in = [r for r in inbox if not r.get('film_id')]
    assistant_state = _need(main_in) or _cam_state(st.get('assistant'))
    count_running(st.get('assistant'), assistant_state)
    return {'assistant': {'state': assistant_state, 'pending': len(main_in),
                          'detail': _s(st.get('assistant_detail')),
                          'detail_since': _since(st.get('assistant_detail_since')), **_ctx_f(st.get('assistant'))},
            'projects': projects, 'pending': len(inbox), 'quota': summarize_quota(st.get('limits')),
            'running_by_cli': running}


HUB_CH_RX = re.compile(r'^(bot|worker):[^\s~/]{1,120}$')
HUB_BOT_ST = {'working': 'busy', 'offline': 'off', 'idle': 'idle'}
HUB_WORKER_ST = {'working': 'busy', 'waiting': 'waiting', 'failed': 'stuck', 'done': 'done'}


def _iso(v):
    """新版设备的时间是 ISO 字符串，换成秒级时间戳；不对就 None。"""
    try:
        return _since(datetime.datetime.fromisoformat(v).timestamp())
    except (TypeError, ValueError, OverflowError, OSError):
        return None


def merge_team(out, spaces, workers, home=None):
    """新版设备的独立 bot（bot:<id>）和 worker（worker:<n>）并进摘要的 projects，形状和原来的项目一样，另带 hub / channel。
    只取白名单字段；老版设备没有这组接口，不会走到这里。"""
    lst = lambda v, n: [x for x in v if isinstance(x, dict)][:n] if isinstance(v, list) else []
    dic = lambda v: v if isinstance(v, dict) else {}
    cnt = lambda v: v if type(v) is int and 0 < v < 10000 else 0
    jobs = {}
    for w in lst(dic(workers).get('workers'), 400):
        ch = w.get('channel')
        if not isinstance(ch, str) or not HUB_CH_RX.match(ch):
            continue
        state = HUB_WORKER_ST.get(w.get('state') if isinstance(w.get('state'), str) else '', 'idle')
        jobs.setdefault(str(dic(w.get('bot')).get('id')), []).append({
            'key': _s(w.get('id'), 80), 'channel': ch, 'num': None, 'title': _s(w.get('name') or dic(w.get('item')).get('title') or w.get('id')),
            'state': state, 'pending': 0, 'detail': _s(w.get('note') or dic(w.get('item')).get('title')),
            'detail_since': _iso(w.get('started_at')), 'blocker_kind': None, 'bot': _s(dic(w.get('bot')).get('id'), 80),
            **({'cli': w['model']} if w.get('model') in ('claude', 'codex') else {})})
    by_id = {p['id']: p for p in out['projects']}
    for sp in lst(dic(spaces).get('workspaces'), 200):
        for b in lst(sp.get('bots'), 40):
            ch = b.get('channel') or next((c.get('channel') for c in lst(b.get('chats'), 20)), None)
            if not isinstance(ch, str) or not HUB_CH_RX.match(ch):
                continue
            pid = _s(sp.get('id'), 200)
            proj = by_id.get(pid)
            if proj is None:
                proj = by_id[pid] = {'id': pid, 'title': _s(sp.get('title') or pid), 'state': 'off', 'pending': 0, 'detail': '',
                                     'detail_since': None, 'sessions': [], 'archived': 0, 'hub': True, 'bots': []}
                out['projects'].append(proj)
            mine, need = sorted(jobs.get(str(b.get('id')), []), key=lambda x: ST_RANK.get(x['state'], 9)), cnt(b.get('needs_you'))
            state = 'answer' if need else HUB_BOT_ST.get(b.get('state') if isinstance(b.get('state'), str) else '', 'idle')
            proj.setdefault('bots', []).append({'id': _s(b.get('id'), 80), 'name': _s(b.get('name') or b.get('id'), 60), 'is_default': False,
                                                'channel': ch, 'state': state, 'pending': need, 'detail': f'{need} 件等你处理' if need else '',
                                                'detail_since': None})
            proj['sessions'] += mine
            proj['pending'] += need
            out['pending'] += need
            if ST_RANK.get(state, 9) < ST_RANK.get(proj['state'], 9):
                proj['state'] = state
            for x in mine:
                cli = x.pop('cli', None)
                if cli and x['state'] in ('busy', 'waiting'):
                    out['running_by_cli'][cli] += 1
    home = dic(home)
    if isinstance(home.get('needs_you'), list):          # 和设备页 Task 标签上的数字同一个算法
        out['needs'] = len(home['needs_you']) + cnt(home.get('needs_you_more')) + (1 if home.get('proposals') else 0)
    return out


def _int(v, what='编号'):
    try:
        return int(v)
    except (TypeError, ValueError):
        raise HTTPError(400, f'{what}不对')


class Gateway:
    def __init__(self, cfg, store=None, clock=time.time):
        self.cfg = cfg
        self.clock = clock
        self.store = store or Store(cfg.db_path, clock=clock)
        self.hub = Hub()
        self.idle = float(cfg.session_idle_hours) * 3600
        self.max_age = float(cfg.session_max_days) * 86400
        self._gc_at = 0
        self._ov_cache = {}        # 设备 id → (monotonic 时刻, 摘要)
        self._ov_inflight = {}     # 设备 id → 正在取的 Future（并发请求合并成一次）
        self._ov_good = {}         # 设备 id → (monotonic 时刻, 最后一次成功的摘要)
        self._quota_last = {}      # 设备 id → (取到时的墙钟秒, 额度摘要)：设备离线 / 取数失败时左下角显示最后一次数据
        self._dev_tokens = {}      # 设备 id → (隧道, 设备麻薯网页令牌)：只在内存，换隧道即作废，从不返回给页面
        self._dev_shell = {}       # 设备 id → 隧道：这条隧道上的设备页是新版，能在网关里显示自己的完整侧栏
        self._page_at = {}         # 设备 id → 上次读它首页的 monotonic 时刻
        self._team_jobs = {}       # 设备 id → 正在取的那条任务
        self._team_last = {}       # 设备 id → (隧道, 独立 bot / worker / 待办, 多久以后再问)
        self.mail_ttl = float(cfg.mail_ttl_seconds or MAIL_TTL)
        self.mail_sweep_every = float(cfg.mail_sweep_seconds or 30)
        self._mail_task = None
        self.mail_rate = MAIL_RATE
        self._mail_rate = {}
        self.previews = Previews(self)
        self.reset_challenges = reset_challenges.Challenges(clock=clock)
        self.reset_grants = reset_grants.Grants(self.store.conn, clock=clock)
        self.admin_actions = AdminActions(self)
        self._routes = self._build_routes()

    # ---------- 基础 ----------
    def cookie_name(self, kind, dev=None):
        base = 'mg_s' if kind == 'main' else 'mg_d'
        if kind != 'main' and self.cfg.port_mode and dev is not None:
            # 端口模式下所有设备共用一个主机名，cookie 不按端口隔离：每台设备用自己的 cookie 名，可以同时开多台
            base = f"mg_d{int(dev['id'])}"
        return f'__Host-{base}' if self.cfg.cookie_secure else base

    def is_gateway_cookie(self, name):
        return name.removeprefix('__Host-').startswith(('mg_s', 'mg_d'))

    def set_cookie(self, kind, value, max_age, dev=None):
        parts = [f'{self.cookie_name(kind, dev)}={value}', 'Path=/', 'HttpOnly', 'SameSite=Strict', f'Max-Age={int(max_age)}']
        if self.cfg.cookie_secure:
            parts.append('Secure')
        return ('Set-Cookie', '; '.join(parts))

    def clear_cookie(self, kind, dev=None):
        return self.set_cookie(kind, '', 0, dev)

    def frame_src(self):
        """统一界面 /app 的 CSP frame-src：只允许嵌本网关的设备页（子域名或设备端口）。"""
        c = self.cfg
        if c.port_mode:
            return f"{c.public_scheme}://{c.base_domain}:*"
        return f"{c.public_scheme}://*.{c.base_domain}{c.public_suffix}"

    def device_frame_headers(self):
        """设备页可被主站统一界面嵌入（只此一家，加设备自己）；其余来源一律不许嵌。"""
        return [('Content-Security-Policy', f"frame-ancestors 'self' {self.cfg.main_origin}")]

    def client_ip(self, req):
        if req.peer in (self.cfg.trusted_proxies or []):
            fwd = req.h.get('x-forwarded-for')
            if fwd:
                return fwd.split(',')[-1].strip()[:64]
        return req.peer

    def request_port(self, req):
        if req.peer in (self.cfg.trusted_proxies or []) and req.h.get('x-forwarded-port'):
            return req.h.get('x-forwarded-port').strip()
        h = req.host
        return h.rsplit(':', 1)[1] if ':' in h and not h.endswith(']') else ''

    def device_name_of(self, req):
        host = req.hostname
        base = self.cfg.base_domain
        if self.cfg.port_mode:
            if host != base:
                return None
            port = self.request_port(req)
            if str(port) == str(self.cfg.public_port):
                return ''
            slot = self.cfg.slot_of_port(port)
            if slot is None:
                return None
            d = self.store.device_by_slot(slot)
            return d['name'] if d else f'#{slot}'
        if host == base:
            return ''
        if host.endswith('.' + base):
            label = host[:-len(base) - 1]
            if label and '.' not in label:
                return label
        return None

    def body_limit(self, req):
        name = self.device_name_of(req)
        if name:
            mb = self.cfg.max_body_mb if req.path in (self.cfg.upload_paths or []) else self.cfg.max_api_body_mb
            return int(float(mb) * 1024 * 1024)
        return MAIN_BODY_LIMIT

    def origin_ok(self, req):
        origin = req.h.get('origin')
        if not origin:
            return False
        return urlsplit(origin).netloc.lower() == req.host

    def gc(self):
        now = time.monotonic()
        if now - self._gc_at > 300:
            self._gc_at = now
            self.store.gc()
            self.previews.gc()

    async def handle(self, req):
        self.gc()
        name = self.device_name_of(req)
        if name is None:
            return Response(404, '未知域名', ctype='text/plain; charset=utf-8')
        if name:
            return await self.device_request(req, name)
        return await self.main_request(req)

    # ---------- 会话 ----------
    def main_session(self, req):
        tok = req.cookies().get(self.cookie_name('main'))
        s = self.store.session(tok, self.idle)
        if not s or s['kind'] != 'main':
            return None, None
        u = self.store.user(s['user_id'])
        if not self.store.user_active(u):
            self.store.kill_session_hash(s['id_hash'])
            return None, None
        return s, u

    def totp_needed(self, u):
        """这个身份是否必须二次验证：默认管理员和开发者；访客永远不用（也不能开）。"""
        return u['role'] != 'guest' and u['role'] in (self.cfg.totp_required_roles or ['admin', 'member'])

    def must_totp(self, u):
        return self.totp_needed(u) and not u['totp_enabled']

    def require(self, req, admin=False, allow_restricted=False):
        s, u = self.main_session(req)
        if not u:
            raise HTTPError(401, '请先登录')
        if self.must_totp(u) and not allow_restricted:
            raise HTTPError(403, '需要先开启二次验证（TOTP）')
        if admin and u['role'] != 'admin':
            raise HTTPError(403, '只有管理员可以操作')
        return s, u

    def user_view(self, u):
        role = self.store.effective_role(u)
        return {'id': u['id'], 'username': u['username'], 'role': role, 'totp_enabled': bool(u['totp_enabled']),
                'disabled': bool(u['disabled']), 'note': u['note'] or '', 'created': u['created'],
                'guest_link_id': u['guest_link_id'],
                'totp_required': self.totp_needed(u) or (bool(u['totp_enabled']) and role == 'superadmin')}

    def device_view(self, d, perm=None):
        t = self.hub.get(d['id'])
        return {'id': d['id'], 'name': d['name'], 'label': d['label'] or '', 'online': t is not None,
                'last_seen': d['last_seen'], 'disabled': bool(d['disabled']), 'registered': bool(d['key_hash']),
                'perm': perm, 'url': self.cfg.device_origin(d), 'owner': d.get('owner') or '',
                'owner_id': d['owner_id'],
                'connector': (t.hello.get('connector') if t else '') or '',
                'queued': self.mail_queued(d['id'])}

    # ---------- 主站 ----------
    def _build_routes(self):
        R = []

        def route(method, pattern, fn, origin=True):
            R.append((method, re.compile('^' + pattern + '$'), fn, origin))

        route('GET', r'/auth/me', self.api_me)
        route('POST', r'/auth/login', self.api_login)
        route('POST', r'/auth/register', self.api_register)
        route('POST', r'/auth/logout', self.api_logout)
        route('POST', r'/auth/logout-all', self.api_logout_all)
        route('POST', r'/auth/password', self.api_password)
        route('POST', r'/api/superadmin/deployment-proof', self.admin_actions.deployment_proof)
        route('POST', r'/auth/totp/setup', self.api_totp_setup)
        route('POST', r'/auth/totp/confirm', self.api_totp_confirm)
        route('POST', r'/auth/totp/disable', self.api_totp_disable)
        route('GET', r'/auth/guest/([A-Za-z0-9_-]+)', self.api_guest_info)
        route('POST', r'/auth/guest/redeem', self.api_guest_redeem)
        route('GET', r'/api/devices', self.api_devices)
        route('GET', r'/api/overview', self.api_overview)
        route('GET', r'/api/my/sidebar-order', self.api_sidebar_order)               # #63：侧栏 Bots 的设备顺序 / 组内 bot 顺序；#65：被隐藏的 bot；#70：置顶的 bot（按账号存，POST 按字段合并）
        route('POST', r'/api/my/sidebar-order', self.api_sidebar_order_set)
        route('POST', r'/api/devices/([a-z0-9-]+)/open', self.api_device_open)
        route('GET', r'/api/devices/([a-z0-9-]+)/reset-candidates', self.api_reset_candidates)
        route('POST', r'/api/devices/([a-z0-9-]+)/reset-authorize', self.api_reset_authorize)
        route('POST', r'/api/devices/([a-z0-9-]+)/reset-status', self.api_reset_status)
        route('POST', r'/api/devices/([a-z0-9-]+)/reset-remind', self.api_reset_remind)
        route('POST', r'/api/devices/([a-z0-9-]+)/preview', self.previews.open)
        route('POST', r'/__preview/start', self.previews.start)
        route('GET', r'/__preview/sandbox', self.previews.sandbox)
        route('POST', r'/__preview/read', self.previews.read)
        route('GET', r'/api/admin/users', self.api_users)
        route('POST', r'/api/admin/users', self.api_user_create)
        route('POST', r'/api/admin/users/(\d+)', self.api_user_update)
        route('DELETE', r'/api/admin/users/(\d+)', self.api_user_delete)
        route('POST', r'/api/admin/users/(\d+)/kick', self.api_user_kick)
        route('GET', r'/api/my/devices', self.api_my_devices)
        route('POST', r'/api/my/devices', self.api_device_create)
        route('POST', r'/api/my/devices/(\d+)', self.api_device_update)
        route('POST', r'/api/my/devices/(\d+)/code', self.api_device_code)
        route('POST', r'/api/my/devices/(\d+)/transfer', self.api_device_transfer)
        route('POST', r'/api/my/devices/(\d+)/unlink', self.api_device_unlink)
        route('DELETE', r'/api/my/devices/(\d+)', self.api_device_delete)
        route('POST', r'/api/my/devices/(\d+)/shares', self.api_share_set)
        route('POST', r'/api/my/devices/(\d+)/shares/delete', self.api_share_delete)
        route('GET', r'/api/my/guest-links', self.api_links)
        route('POST', r'/api/my/guest-links', self.api_link_create)
        route('POST', r'/api/my/guest-links/(\d+)/revoke', self.api_link_revoke)
        route('GET', r'/api/admin/audit', self.api_audit)
        route('GET', r'/api/admin/gateway-audit', self.api_gateway_audit)
        route('GET', r'/device/stats', self.api_device_stats, origin=False)       # #56：设备用自己的密钥取汇总数字（自迭代素材）
        route('POST', r'/device/reset/claim', self.api_device_reset_claim, origin=False)
        route('POST', r'/device/reset/capabilities', self.api_device_reset_capabilities, origin=False)
        route('POST', r'/device/reset/reminder', self.api_device_reset_reminder, origin=False)
        route('POST', r'/device/reset/finish', self.api_device_reset_finish, origin=False)
        route('POST', r'/device/reset/local-acquire', self.api_device_reset_local_acquire, origin=False)
        route('POST', r'/device/reset/local-release', self.api_device_reset_local_release, origin=False)
        route('POST', r'/auth/ui-events', self.api_ui_events)                     # #56：网关页面埋点（只记操作类型）
        route('POST', r'/device/register', self.api_device_register, origin=False)
        return R

    async def main_request(self, req):
        p = req.path
        if req.method in ('GET', 'HEAD'):
            if p == '/' or p.startswith('/guest/'):
                return html_response(portal.PAGE, headers=portal.SECURITY_HEADERS)
            if p == '/app':
                return html_response(portal.APP_PAGE, headers=portal.app_headers(self.frame_src()))
            if p == '/healthz':
                return Response(200, 'ok', ctype='text/plain')
            if p == '/favicon.ico':
                return Response(204)
            if p == '/__gw/tls-ask':
                return self.tls_ask(req)
            if p == '/device/connect':
                return await self.device_connect(req)
        for method, rx, fn, origin in self._routes:
            m = rx.match(p)
            if not m:
                continue
            if method != req.method:
                continue
            if origin and req.method not in SAFE_METHODS and not self.origin_ok(req):
                return json_response({'error': '来源校验失败'}, 403)
            try:
                if fn.__name__ in ACTIONS:
                    return await self.admin_actions.dispatch(fn, req, m.groups())
                return await fn(req, *m.groups())
            except StoreError as exc:
                return json_response({'error': str(exc)}, 400)
            except HTTPError as exc:
                return json_response({'error': str(exc), 'must_totp': exc.status == 403 and 'TOTP' in str(exc)},
                                     exc.status)
        if any(rx.match(p) for _, rx, _, _ in self._routes):
            return json_response({'error': 'method not allowed'}, 405)
        return json_response({'error': 'not found'}, 404)

    def tls_ask(self, req):
        # 只给本机 Caddy 的 on_demand ask 用；经 Caddy 转进来的公网请求带 X-Forwarded-For，一律拒绝（防枚举设备名）
        if req.peer not in (self.cfg.trusted_proxies or []) or req.h.get('x-forwarded-for'):
            return Response(403)
        domain = (req.query.get('domain') or '').lower().rstrip('.')
        base = self.cfg.base_domain
        if domain == base:
            return Response(200, 'ok')
        if domain.endswith('.' + base):
            label = domain[:-len(base) - 1]
            if '.' not in label and self.store.device_by_name(label):
                return Response(200, 'ok')
        return Response(404)

    # --- 登录 ---
    async def api_login(self, req):
        data = req.json()
        username = str(data.get('username') or '').strip()
        password = str(data.get('password') or '')
        code = str(data.get('totp') or '').strip()
        ip = req.client_ip
        window = float(self.cfg.login_window_minutes) * 60
        uk, ik = 'u:' + username.lower(), 'ip:' + ip
        for key, limit in ((uk, self.cfg.login_max_user_failures), (ik, self.cfg.login_max_ip_failures)):
            f = self.store.failures(key, window)
            if f['n'] >= int(limit):
                wait = max(1, int((f['first'] + window - self.clock()) // 60) + 1)
                self.store.audit('login_locked', user=username, ip=ip, status=429)
                return json_response({'error': f'失败次数太多，请 {wait} 分钟后再试', 'retry_minutes': wait}, 429,
                                     headers=[('Retry-After', str(wait * 60))])
        # 先按失败占位再去算哈希：算哈希要让出事件循环，并发打进来的请求如果等算完才记失败，
        # 会在记上之前全部通过上面的次数检查（一次并发几百个就绕过了锁定）。密码对了再撤掉占位。
        pending = self.store.record_failure(uk, ik)
        loop = asyncio.get_running_loop()
        u = self.store.user_by_name(username) if username else None
        if not u:
            await loop.run_in_executor(None, sec.burn_password_check, password)
            ok = False
        else:
            ok = await loop.run_in_executor(None, sec.verify_password, password, u['pw_hash'])
        if not ok:
            self.store.audit('login_fail', user=username, ip=ip, status=401)
            return json_response({'error': '用户名或密码不对'}, 401)
        with self.store.write_transaction():
            saved_hash = u['pw_hash']
            u = self.store.user(u['id'])        # 哈希校验完成后检查凭据仍是同一版本
            if u and u['pw_hash'] != saved_hash:
                return json_response({'error': '凭据已变更，请重新登录'}, 401)
            if not self.store.user_active(u):
                self.store.forget_failures(pending)
                self.store.audit('login_inactive', user=username, ip=ip, status=403)
                return json_response({'error': '账号已停用或访客链接已失效'}, 403)
            if u['totp_enabled']:
                if not code:
                    self.store.forget_failures(pending)
                    return json_response({'error': '请输入二次验证码', 'need_totp': True}, 401)
                if not self.store.totp_check(u, code):
                    self.store.audit('login_totp_fail', user=username, ip=ip, status=401)
                    return json_response({'error': '二次验证码不对', 'need_totp': True}, 401)
            self.store.forget_failures(pending)
            self.store.clear_failures(uk)
            tok = self.store.create_session(
                u['id'], self.max_age, ip=ip, ua=req.h.get('user-agent', ''),
                assist_mfa=bool(u['totp_enabled'] and req.h.get('origin') == self.cfg.main_origin))
        self.store.audit('login', user=u['username'], ip=ip, status=200)
        return json_response({'ok': True, 'user': self.user_view(u), 'must_totp': self.must_totp(u)},
                             headers=[self.set_cookie('main', tok, self.max_age)])

    async def api_register(self, req):
        """自助注册：只要用户名和密码，身份固定是访客（看不到任何设备，等设备主人分配权限）。"""
        if not self.cfg.allow_register:
            return json_response({'error': '暂未开放注册'}, 403)
        data = req.json()
        ip = req.client_ip
        window = float(self.cfg.register_window_minutes) * 60
        for key, limit in (('reg:' + ip, self.cfg.register_max_per_ip), ('regfail:' + ip, self.cfg.register_max_fail_per_ip)):
            f = self.store.failures(key, window)
            if f['n'] >= int(limit):
                wait = max(1, int((f['first'] + window - self.clock()) // 60) + 1)
                self.store.audit('register_locked', ip=ip, status=429)
                return json_response({'error': f'注册太频繁，请 {wait} 分钟后再试', 'retry_minutes': wait}, 429,
                                     headers=[('Retry-After', str(wait * 60))])
        username = str(data.get('username') or '').strip()
        try:
            u = self.store.create_user(username, str(data.get('password') or ''), role='guest', note='自助注册')
        except StoreError as exc:
            self.store.record_failure('regfail:' + ip)
            self.store.audit('register_fail', user=username, ip=ip, detail=str(exc), status=400)
            return json_response({'error': str(exc)}, 400)
        self.store.record_failure('reg:' + ip)
        tok = self.store.create_session(u['id'], self.max_age, ip=ip, ua=req.h.get('user-agent', ''))
        self.store.audit('register', user=u['username'], ip=ip, status=200)
        return json_response({'ok': True, 'user': self.user_view(u), 'must_totp': False},
                             headers=[self.set_cookie('main', tok, self.max_age)])

    async def api_me(self, req):
        s, u = self.main_session(req)
        if not u:
            return json_response({'error': '未登录', 'allow_register': bool(self.cfg.allow_register)}, 401)
        return json_response({'user': self.user_view(u), 'must_totp': self.must_totp(u),
                              'base_domain': self.cfg.base_domain, 'route_by': self.cfg.route_by or 'host'})

    async def api_logout(self, req):
        s, u = self.main_session(req)
        if s:
            self.store.kill_session_hash(s['id_hash'])
            self.store.audit('logout', user=u['username'], ip=req.client_ip)
        return json_response({'ok': True}, headers=[self.clear_cookie('main')])

    async def api_logout_all(self, req):
        s, u = self.require(req, allow_restricted=True)
        self.store.kill_user_sessions(u['id'])
        self.store.audit('logout_all', user=u['username'], ip=req.client_ip)
        return json_response({'ok': True}, headers=[self.clear_cookie('main')])

    async def api_password(self, req):
        s, u = self.require(req, allow_restricted=True)
        if self.store.is_superadmin(u):
            return await self.admin_actions.dispatch(self.api_admin_password, req, ())
        data = req.json()
        loop = asyncio.get_running_loop()
        if not await loop.run_in_executor(None, sec.verify_password, str(data.get('old') or ''), u['pw_hash']):
            return json_response({'error': '原密码不对'}, 400)
        with self.store.write_transaction():
            current, user = self.main_session(req)
            if not current or user['pw_hash'] != u['pw_hash'] or self.store.is_superadmin(user):
                raise HTTPError(403, '登录或凭据已变更')
            return self._change_own_password(req, current, user)

    def api_admin_password(self, req):
        s, u = self.require(req)
        if not self.store.is_superadmin(u):
            raise HTTPError(403, '仅限超级管理员')
        return self._change_own_password(req, s, u)

    def _change_own_password(self, req, s, u):
        self.store.set_password(u['id'], str(req.json().get('new') or ''), verified_self=True)
        # 改密码后踢掉其他会话，保留当前这个
        for other in self.store.sessions_of(u['id']):
            if other['id_hash'] != s['id_hash'] and (other['kind'] == 'main' or self.store.is_superadmin(u)):
                self.store.kill_session_hash(other['id_hash'])
        if self.store.is_superadmin(u):
            self.store.x('DELETE FROM tickets WHERE session_hash=?', (s['id_hash'],))
        self.store.audit('password_change', user=u['username'], ip=req.client_ip)
        return json_response({'ok': True})

    async def api_totp_setup(self, req):
        s, u = self.require(req, allow_restricted=True)
        if self.store.is_superadmin(u):
            return await self.admin_actions.dispatch(self.api_admin_totp_setup, req, ())
        return self._begin_totp(u)

    def api_admin_totp_setup(self, req):
        _, u = self.require(req, allow_restricted=True)
        if not self.store.is_superadmin(u):
            raise HTTPError(403, '仅限超级管理员')
        return self._begin_totp(u)

    def _begin_totp(self, u):
        if u['role'] == 'guest':
            return json_response({'error': '访客不需要二次验证'}, 400)
        if u['totp_enabled']:
            return json_response({'error': '已经开启了二次验证'}, 400)
        secret = self.store.totp_begin(u['id'])
        return json_response({'secret': secret, 'uri': sec.totp_uri(secret, f"{u['username']}@{self.cfg.base_domain}")})

    async def api_totp_confirm(self, req):
        s, u = self.require(req, allow_restricted=True)
        if self.store.is_superadmin(u) and u['totp_enabled']:
            raise HTTPError(403, '超级管理员二次验证已启用')
        self.store.totp_confirm(u['id'], str(req.json().get('code') or ''))
        self.store.audit('totp_enable', user=u['username'], ip=req.client_ip)
        return json_response({'ok': True})

    async def api_totp_disable(self, req):
        s, u = self.require(req)
        if self.totp_needed(u) or self.store.is_superadmin(u):
            return json_response({'error': '你的身份必须开启二次验证'}, 400)
        loop = asyncio.get_running_loop()
        if not await loop.run_in_executor(None, sec.verify_password, str(req.json().get('password') or ''), u['pw_hash']):
            return json_response({'error': '密码不对'}, 400)
        with self.store.write_transaction():
            current, user = self.main_session(req)
            if (not current or user['pw_hash'] != u['pw_hash'] or self.totp_needed(user)
                    or self.store.is_superadmin(user)):
                raise HTTPError(403, '登录或权限已变更')
            self.store.totp_disable(u['id'])
        self.store.audit('totp_disable', user=u['username'], ip=req.client_ip)
        return json_response({'ok': True})

    # --- 访客链接（访客自己用） ---
    def _link_public(self, link):
        names = [d['label'] or d['name'] for d in (self.store.device(i) for i in json.loads(link['devices'])) if d]
        return {'usable': self.store.guest_link_usable(link), 'perm': link['perm'], 'devices': names,
                'expires': link['expires'], 'label': link['label'] or ''}

    async def api_guest_info(self, req, token):
        link = self.store.guest_link_by_token(token)
        if not link:
            return json_response({'error': '访客链接无效'}, 404)
        return json_response(self._link_public(link))

    async def api_guest_redeem(self, req):
        data = req.json()
        ip = req.client_ip
        f = self.store.failures('ip:' + ip, float(self.cfg.login_window_minutes) * 60)
        if f['n'] >= int(self.cfg.login_max_ip_failures):
            return json_response({'error': '尝试次数太多，请稍后再试'}, 429)
        link = self.store.guest_link_by_token(str(data.get('token') or ''))
        if not self.store.guest_link_usable(link):
            self.store.record_failure('ip:' + ip)
            return json_response({'error': '访客链接无效、已过期或已用完'}, 403)
        u = self.store.redeem_guest_link(str(data.get('token')), str(data.get('username') or ''),
                                         str(data.get('password') or ''))
        tok = self.store.create_session(u['id'], min(self.max_age, max(60, link['expires'] - self.clock())), ip=ip,
                                        ua=req.h.get('user-agent', ''))
        self.store.audit('guest_redeem', user=u['username'], ip=ip, detail=f'link #{link["id"]}')
        return json_response({'ok': True, 'user': self.user_view(u)},
                             headers=[self.set_cookie('main', tok, self.max_age)])

    # --- 设备列表与打开 ---
    async def api_devices(self, req):
        s, u = self.require(req)
        out = []
        for d in self.store.devices():
            perm = self.store.device_perm(u, d)
            if perm or self.store.is_superadmin(u):
                out.append(self.browser_device_view(u, d, perm))
        out.sort(key=lambda v: (not v['mine'], v['owner'], v['name']))
        return json_response({'devices': out})

    def browser_device_view(self, user, device, perm):
        view = self.device_view(device, perm)
        view['mine'] = device['owner_id'] == user['id']
        view['access_source'] = ('owner' if view['mine'] else 'superadmin' if self.store.is_superadmin(user)
                                 else 'share')
        return view

    async def api_overview(self, req):
        """统一界面的设备树：当前账号可见的每台设备 + 在线设备的项目 / 会话状态摘要。"""
        s, u = self.require(req)
        vis = []
        for d in self.store.devices():
            perm = self.store.device_perm(u, d)
            if perm or self.store.is_superadmin(u):
                vis.append((d, perm))
        quick = req.query.get('quick') == '1'
        sums = await asyncio.gather(*((self._quick_summary if quick else self.device_summary)(d) for d, _ in vis))
        current, u = self.require(req)
        if current['id_hash'] != s['id_hash']:
            raise HTTPError(401, '请重新登录')
        out = []
        latest = {d['id']: d for d in self.store.devices()}
        for (original, _), summ in zip(vis, sums):
            d = latest.get(original['id'])
            if not d or any(d[k] != original[k] for k in ('name', 'owner_id', 'key_hash', 'created', 'connection_epoch')):
                continue
            perm = self.store.device_perm(u, d)
            if not perm and not self.store.is_superadmin(u):
                continue
            v = self.browser_device_view(u, d, perm)
            if not v['mine'] and isinstance(summ.get('quota'), dict):
                summ = dict(summ)
                summ['quota'] = shared_quota(summ['quota'])
            v.update(summ)
            v['online'] = summ['status'] != 'offline'
            out.append(v)
        out.sort(key=lambda v: (not v['mine'], v['owner'], v['name']))
        return json_response({'devices': out, 'ttl': OVERVIEW_TTL})

    @staticmethod
    def _order_list(v, max_items, max_len):
        if not isinstance(v, list):
            raise HTTPError(400, '顺序需要是数组')
        out = []
        for x in v[:max_items]:
            if not isinstance(x, str) or not x or len(x) > max_len:
                raise HTTPError(400, '顺序里只能是非空短字符串')
            if x not in out:
                out.append(x)
        return out

    async def api_sidebar_order(self, req):
        s, u = self.require(req)
        d = self.store.sidebar_order(u['id'])
        return json_response({'devices': d.get('devices') or [], 'bots': d.get('bots') or {}, 'hidden': d.get('hidden') or {},
                              'pinned': d.get('pinned') or [], 'workers': d.get('workers') or {}})

    PIN_MAX = 50

    @classmethod
    def _pin_list(cls, v):
        """#70 置顶：有序的 [{dev: 设备名, ch: bot 频道}…]，按 (dev, ch) 去重，最多 PIN_MAX 项（超出 400，不悄悄截断）。"""
        if not isinstance(v, list) or len(v) > cls.PIN_MAX:
            raise HTTPError(400, f'pinned 需要是最多 {cls.PIN_MAX} 项的数组')
        out, seen = [], set()
        for x in v:
            if not isinstance(x, dict):
                raise HTTPError(400, 'pinned 每项需要是 {dev, ch} 对象')
            dev, ch = x.get('dev'), x.get('ch')
            if not isinstance(dev, str) or not dev or len(dev) > 64 or not isinstance(ch, str) or not ch or len(ch) > 200:
                raise HTTPError(400, 'pinned 里的设备名或 bot 频道不对')
            if (dev, ch) not in seen:
                seen.add((dev, ch))
                out.append({'dev': dev, 'ch': ch})
        return out

    @classmethod
    def _dev_lists(cls, v, what):
        if not isinstance(v, dict) or len(v) > 200:
            raise HTTPError(400, f'{what} 需要是 {{设备名: [频道…]}} 对象')
        clean = {}
        for k, x in v.items():
            if not isinstance(k, str) or not k or len(k) > 64:
                raise HTTPError(400, '设备名不对')
            clean[k] = cls._order_list(x, 500, 200)
        return clean

    @classmethod
    def _worker_order(cls, v):
        if not isinstance(v, dict):
            raise HTTPError(400, 'worker_order 需要是对象')
        dev, ch, tier = (v.get(k) for k in ('dev', 'ch', 'tier'))
        if not isinstance(dev, str) or not 0 < len(dev) <= 64 or '\n' in dev:
            raise HTTPError(400, '设备名不对')
        if not isinstance(ch, str) or not 0 < len(ch) <= 200 or '\n' in ch:
            raise HTTPError(400, 'bot 频道不对')
        if tier not in ('attention', 'running', 'recent', 'other'):
            raise HTTPError(400, 'worker 分层不对')
        return '\n'.join((dev, ch, tier)), cls._order_list(v.get('order'), 500, 401)

    async def api_sidebar_order_set(self, req):
        """只能写自己账号的侧栏偏好：设备名顺序 devices、每台设备内 bot 频道顺序 bots、被隐藏的 bot hidden（#65）、置顶的 bot pinned（#70）。
        置顶和隐藏互斥由前端保证（同一个请求里一起写两个字段）。按字段合并：请求里带了哪个字段就只覆盖哪个，没带的保持原样（只改排序不清隐藏，只改隐藏不清排序）；不看设备权限（只是显示偏好，不泄露什么）。"""
        s, u = self.require(req)
        body = req.json()
        if not isinstance(body, dict):
            raise HTTPError(400, '请求格式不对')
        upd = {}
        if 'devices' in body:
            upd['devices'] = self._order_list(body['devices'], 200, 64)
        if 'bots' in body:
            upd['bots'] = self._dev_lists(body['bots'], 'bots')
        if 'hidden' in body:
            upd['hidden'] = self._dev_lists(body['hidden'], 'hidden')
        if 'pinned' in body:
            upd['pinned'] = self._pin_list(body['pinned'])
        cur = self.store.sidebar_order(u['id'])
        if 'worker_order' in body:
            key, order = self._worker_order(body['worker_order'])
            workers = cur.get('workers') or {}
            workers.pop(key, None)
            if order:
                workers[key] = order
            upd['workers'] = dict(list(workers.items())[-200:])
        cur.update(upd)
        self.store.set_sidebar_order(u['id'], cur)
        return json_response({'ok': True})

    async def _quick_summary(self, d):
        try:
            return await asyncio.wait_for(self.device_summary(d), QUICK_WAIT)       # 里面取数的任务不会被取消，下一次直接用
        except asyncio.TimeoutError:
            return {'status': 'ok', 'loading': True} if self.hub.online(d['id']) else {'status': 'offline'}

    async def device_summary(self, d):
        did = d['id']
        if d.get('disabled'):
            self._ov_good.pop(did, None)
            return {'status': 'offline'}
        if not self.hub.online(did):
            self._ov_cache.pop(did, None)
            self._ov_good.pop(did, None)
            return {'status': 'offline', **self._last_quota(did)}
        hit = self._ov_cache.get(did)
        if hit and time.monotonic() - hit[0] < OVERVIEW_TTL:
            return hit[1]
        fut = self._ov_inflight.get(did)
        if fut is None:
            fut = asyncio.ensure_future(self._summary_fetch(d))
            self._ov_inflight[did] = fut
            def forget(done):
                if self._ov_inflight.get(did) is done:
                    self._ov_inflight.pop(did, None)
            fut.add_done_callback(forget)
        try:
            return await asyncio.wait_for(asyncio.shield(fut), OVERVIEW_TIMEOUT)
        except asyncio.TimeoutError:
            return self._or_last_good(did, {'status': 'error', 'error': '设备响应超时', **self._last_quota(did)})

    def _or_last_good(self, did, failed):
        hit = self._ov_good.get(did)
        return hit[1] if hit and time.monotonic() - hit[0] < OVERVIEW_STALE else failed

    def _last_quota(self, did):
        hit = self._quota_last.get(did)
        return {'quota': hit[1], 'quota_seen_at': int(hit[0])} if hit else {}

    async def _summary_fetch(self, d):
        did = d['id']
        task = asyncio.current_task()
        try:
            ask = self._team_task(d)                                  # 和状态同时取，不排队
            st = await asyncio.wait_for(self._fetch_state(d), OVERVIEW_FETCH_TIMEOUT)
            out = {'status': 'ok', **summarize_state(st)}
            t = self.hub.get(did)
            if t and self._dev_shell.get(did) is t:                  # 新版设备页：能在网关里显示自己的完整侧栏
                out['shell'] = True
                ask = ask or self._team_task(d)
                if ask:
                    await asyncio.wait({ask}, timeout=TEAM_WAIT)      # 慢就先用上一次的，这次的结果留给下一轮
                last = self._team_last.get(did)
                if last and last[0] is t and last[1]:
                    out = merge_team(out, *last[1])
            if self._ov_inflight.get(did) is task and (out.get('quota') or {}).get('items'):
                self._quota_last[did] = (self.clock(), out['quota'])
        except asyncio.TimeoutError:
            out = {'status': 'error', 'error': '设备响应超时', **self._last_quota(d['id'])}
        except TunnelError as exc:
            out = {'status': 'offline', **self._last_quota(d['id'])} if not self.hub.online(d['id']) else {'status': 'error', 'error': _s(exc, 80), **self._last_quota(d['id'])}
        except Exception:
            out = {'status': 'error', 'error': '取数失败', **self._last_quota(d['id'])}
        if self._ov_inflight.get(did) is task:      # 设备被重置 / 转移后，旧的取数结果不落任何缓存
            if out['status'] == 'ok':
                self._ov_good[did] = (time.monotonic(), out)
            elif out['status'] == 'error':
                out = self._or_last_good(did, out)
            self._ov_cache[did] = (time.monotonic(), out)
        return out

    async def _device_get(self, t, target, headers, *, timeout=OVERVIEW_TIMEOUT):
        """经隧道对设备麻薯发一个 GET，读完响应体（有上限，gzip 自动解）。"""
        status, rh, body = await t.request('GET', target, headers, b'', header_timeout=timeout)
        chunks, n = [], 0
        try:
            async for c in body:
                n += len(c)
                if n > OVERVIEW_MAX_BYTES:
                    raise TunnelError('响应太大')
                chunks.append(c)
        finally:
            await body.aclose()
        data = b''.join(chunks)
        if any(k.lower() == 'content-encoding' and 'gzip' in str(v).lower() for k, v in rh):
            z = zlib.decompressobj(16 + zlib.MAX_WBITS)          # 解压也有上限：设备回压缩炸弹不至于撑爆网关
            data = z.decompress(data, OVERVIEW_MAX_BYTES)
            if z.unconsumed_tail:
                raise TunnelError('响应太大')
        return status, data

    async def _fetch_state(self, d):
        """只读：只发 GET。令牌从设备首页取一次缓存在内存（隧道换了就重取），被拒再重取一次。"""
        t = self.hub.get(d['id'])
        if not t:
            raise TunnelError('设备离线')
        base = [('X-Mashu-Gateway', '1'), ('Accept-Encoding', 'gzip')]
        for attempt in range(2):
            cached = self._dev_tokens.get(d['id'])
            tok = cached[1] if cached and cached[0] is t else None
            now = time.monotonic()
            if not tok or now - self._page_at.get(d['id'], 0) > PAGE_RECHECK:      # 设备升级后令牌不变、隧道不断，也要能认出新版页面
                self._page_at[d['id']] = now
                status, page = await self._device_get(t, '/', base, timeout=OVERVIEW_FETCH_TIMEOUT)
                m = TOKEN_RX.search(page) if status == 200 else None
                if m:
                    tok = m.group(1).decode()
                    self._dev_tokens[d['id']] = (t, tok)
                    if SHELL_MARK in page:
                        self._dev_shell[d['id']] = t
                    else:
                        self._dev_shell.pop(d['id'], None)
                elif not tok:
                    raise TunnelError('读不到设备麻薯的页面')
            status, data = await self._device_get(t, '/api/state', base + [('X-Mashu-Token', tok)],
                                                  timeout=OVERVIEW_FETCH_TIMEOUT)
            if status == 403 and attempt == 0:
                self._dev_tokens.pop(d['id'], None)
                continue
            if status != 200:
                raise TunnelError(f'设备返回 {status}')
            return json.loads(data)
        raise TunnelError('设备拒绝访问')

    def _team_task(self, d):
        """独立 bot、worker 和待办数，单独一条任务去取，结果放 _team_last；同一台设备同时只有一条。设备不是新版（或还没取过首页）返回 None。"""
        did, t = d['id'], self.hub.get(d['id'])
        if not t or self._dev_shell.get(did) is not t:
            return None
        cur = self._team_jobs.get(did)
        if cur and not cur.done():
            return cur
        job = self._team_jobs[did] = asyncio.ensure_future(self._fetch_team(did, t))
        return job

    async def _fetch_team(self, did, t):
        """取不到就保留上一次的；设备说没有这组接口（404）歇 5 分钟再问。"""
        cached, last = self._dev_tokens.get(did), self._team_last.get(did)
        if not cached or cached[0] is not t or (last and last[0] is t and last[2] > time.monotonic()):
            return
        head = [('X-Mashu-Gateway', '1'), ('Accept-Encoding', 'gzip'), ('X-Mashu-Token', cached[1])]
        try:
            got = await asyncio.wait_for(asyncio.gather(*(self._device_get(t, '/api/' + x, head, timeout=OVERVIEW_FETCH_TIMEOUT) for x in ('workspaces', 'workers', 'home'))), OVERVIEW_FETCH_TIMEOUT)
            if any(status == 404 for status, _ in got[:2]):
                self._team_last[did] = (t, None, time.monotonic() + 300)
            elif all(status == 200 for status, _ in got[:2]):
                self._team_last[did] = (t, tuple(json.loads(data) if status == 200 else None for status, data in got), 0)
        except (TunnelError, ValueError, asyncio.TimeoutError):
            pass

    async def api_reset_candidates(self, req, name):
        _, user = self.require(req)
        dev = self.store.device_by_name(name)
        if not reset_details_allowed(user, dev) or self.store.device_perm(user, dev) != 'control':
            return json_response({'error': '只有设备所有者可以查看兑换详情'}, 403)
        account = req.query.get('account') or ''
        if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', account):
            return json_response({'error': '账号无效'}, 400)
        try:
            await asyncio.wait_for(self._fetch_state(dev), 5)
            tunnel = self.hub.get(dev['id'])
            cached = self._dev_tokens.get(dev['id'])
            if not tunnel or not cached or cached[0] is not tunnel:
                raise TunnelError('设备离线')
            status, data = await asyncio.wait_for(
                self._device_get(tunnel, '/api/reset/details?account=' + quote(account),
                                 [('X-Mashu-Gateway', '1'), ('X-Mashu-Token', cached[1])], timeout=15), 18)
            if status != 200:
                return json_response({'error': '设备未提供兑换详情'}, 503)
            details = json.loads(data).get('details')
        except (TunnelError, ValueError, TypeError, AttributeError, asyncio.TimeoutError):
            return json_response({'error': '设备详情暂不可用'}, 503)
        _, current = self.main_session(req)
        latest = self.store.device(dev['id'])
        if not current or current['id'] != user['id'] or not reset_details_allowed(current, latest) or self.store.device_perm(current, latest) != 'control':
            return json_response({'error': '设备权限已变化'}, 403)
        details = reset_candidate_view(details, account)
        if not details:
            return json_response({'error': '账号详情不可用'}, 503)
        for credit in details['reset_credits']['credits'] or []:
            expiry = credit['expires_at']
            if (details['remote_available'] and not details['reset_blocked'] and details['reset_credits']['available_count'] > 0 and credit['type'] == 'codexRateLimits'
                    and credit['expiry_known'] and (expiry is None or expiry > self.clock())
                    and any(v is not None for v in details['usage'].values())):
                credit['challenge'] = self.reset_challenges.issue(user['id'], dev['id'], details, credit)
        return json_response({'details': details})

    async def api_reset_authorize(self, req, name):
        _, user = self.require(req)
        dev = self.store.device_by_name(name)
        if not reset_details_allowed(user, dev) or self.store.device_perm(user, dev) != 'control':
            return json_response({'error': '只有设备所有者可以兑换'}, 403)
        data = req.json()
        token = data.get('challenge')
        challenge = self.reset_challenges.verify(token, user['id'], dev['id'])
        if not challenge:
            return json_response({'error': '确认信息已失效，请重新查看'}, 409)
        password, code = data.pop('password', None), data.pop('totp', '') or ''
        req.body = b''
        try:
            ok = await reset_auth.verify_owner(self.store, user['id'], dev['id'], password, code,
                                               window=float(self.cfg.login_window_minutes) * 60,
                                               user_limit=int(self.cfg.login_max_user_failures),
                                               ip_limit=int(self.cfg.login_max_ip_failures), ip=req.client_ip)
        finally:
            password = code = None
        if not ok:
            self.store.audit('reset_auth_failed', user=user['username'], ip=req.client_ip, device=dev['name'], status=403)
            return json_response({'error': '身份验证失败'}, 403)
        # Re-read the displayed data and session after the slow password check.
        old_query = req.query
        try:
            req.query = {'account': challenge['account']}
            response = await self.api_reset_candidates(req, name)
        finally:
            req.query = old_query
        if response.status != 200:
            return response
        details = json.loads(response.body).get('details') or {}
        matches = [x for x in (details.get('reset_credits', {}).get('credits') or []) if x.get('ref') == challenge['ref']]
        if (len(matches) != 1 or matches[0].get('expires_at') != challenge['expiry'] or not matches[0].get('challenge')
                or any(details.get(k) != challenge.get(k) for k in ('account', 'account_hash', 'email', 'usage'))
                or not self.reset_challenges.verify(token, user['id'], dev['id'])):
            return json_response({'error': '账号、券或用量已变化，请重新查看'}, 409)
        binding = {k: challenge[k] for k in ('account', 'account_hash', 'email', 'ref', 'expiry', 'usage')}
        grant = self.reset_grants.issue(user['id'], dev['id'], challenge['account_hash'], challenge['ref'], token, binding)
        if not grant:
            return json_response({'error': '这次确认已经使用'}, 409)
        self.store.audit('reset_authorized', user=user['username'], ip=req.client_ip, device=dev['name'], status=200)
        tunnel = self.hub.get(dev['id'])
        cached = self._dev_tokens.get(dev['id'])
        if not tunnel or not cached or cached[0] is not tunnel:
            return json_response({'error': '设备离线，未执行兑换'}, 503)
        payload = json.dumps({'account': challenge['account'], 'ref': challenge['ref'],
                              'owner_id': user['id'], 'grant': grant}).encode()
        headers = [('X-Mashu-Gateway', '1'), ('X-Mashu-Token', cached[1]), ('Content-Type', 'application/json')]
        try:
            status, _, stream = await tunnel.request('POST', '/api/reset/remote', headers, payload, header_timeout=150)
            chunks, size = [], 0
            async def read_response():
                nonlocal size
                async for chunk in stream:
                    size += len(chunk)
                    if size > 65536:
                        raise TunnelError('设备响应过大')
                    chunks.append(chunk)
            try:
                await asyncio.wait_for(read_response(), 110)
            finally:
                await stream.aclose()
            result = json.loads(b''.join(chunks))
        except (TunnelError, ValueError, TypeError, asyncio.TimeoutError):
            return json_response({'error': '兑换结果未确认，请勿重复尝试'}, 503)
        outcome = result.get('outcome') if isinstance(result, dict) else None
        if status == 200 and outcome in ('reset', 'alreadyRedeemed', 'nothingToReset', 'noCredit', 'notDispatched', 'unknown'):
            self._ov_cache.pop(dev['id'], None)
            self._ov_good.pop(dev['id'], None)
            self.store.audit('reset_result', user=user['username'], ip=req.client_ip, device=dev['name'], detail=outcome, status=200)
            return json_response({'outcome': outcome})
        return json_response({'error': '兑换结果未确认，请勿重复尝试'}, 503)

    def _reset_device(self, req):
        auth = req.h.get('authorization') or ''
        dev = self.store.device_by_key(auth[7:].strip() if auth.lower().startswith('bearer ') else '')
        owner = self.store.user(dev['owner_id']) if dev and dev.get('owner_id') else None
        if not dev or dev.get('disabled') or not owner or not self.store.user_active(owner) or owner.get('role') == 'guest':
            return None
        return dev

    async def api_reset_status(self, req, name):
        _, user = self.require(req)
        dev = self.store.device_by_name(name)
        if not reset_details_allowed(user, dev) or self.store.device_perm(user, dev) != 'control':
            return json_response({'error': '没有权限'}, 403)
        result = self.reset_grants.status(req.json().get('challenge'), user['id'], dev['id'])
        return json_response({'status': result})

    async def api_reset_remind(self, req, name):
        _, user = self.require(req)
        dev = self.store.device_by_name(name)
        if not reset_details_allowed(user, dev) or self.store.device_perm(user, dev) != 'control':
            return json_response({'error': '没有权限'}, 403)
        data = req.json()
        account, ref = data.get('account'), data.get('ref')
        if not isinstance(account, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', account) or not isinstance(ref, str) or not re.fullmatch('[0-9a-f]{64}', ref):
            return json_response({'error': '请求无效'}, 400)
        try:
            await asyncio.wait_for(self._fetch_state(dev), 5)
            tunnel = self.hub.get(dev['id'])
            cached = self._dev_tokens.get(dev['id'])
            if not tunnel or not cached or cached[0] is not tunnel:
                raise TunnelError('设备离线')
            body = json.dumps({'account': account, 'ref': ref}).encode()
            status, _, stream = await tunnel.request('POST', '/api/reset/remind',
                                                      [('X-Mashu-Gateway', '1'), ('X-Mashu-Token', cached[1]),
                                                       ('Content-Type', 'application/json')], body, header_timeout=35)
            async def read_body():
                chunks, size = [], 0
                async for chunk in stream:
                    size += len(chunk)
                    if size > 4096:
                        raise TunnelError('响应过大')
                    chunks.append(chunk)
                return b''.join(chunks)
            try:
                result = json.loads(await asyncio.wait_for(read_body(), 35))
            finally:
                await stream.aclose()
        except (TunnelError, ValueError, TypeError, asyncio.TimeoutError):
            return json_response({'error': '提醒暂不可用'}, 503)
        _, current = self.main_session(req)
        latest = self.store.device(dev['id'])
        if not current or current['id'] != user['id'] or not reset_details_allowed(current, latest) or self.store.device_perm(current, latest) != 'control':
            return json_response({'error': '设备权限已变化'}, 403)
        if status != 200 or not isinstance(result, dict) or type(result.get('remind')) is not bool:
            return json_response({'error': '提醒暂不可用'}, 503)
        return json_response({'remind': result['remind']})

    async def api_device_reset_claim(self, req):
        dev = self._reset_device(req)
        if not dev:
            return json_response({'error': '设备身份无效'}, 401)
        data = req.json()
        result = self.reset_grants.claim(data.get('grant'), dev['owner_id'], dev['id'], data.get('account_hash'), data.get('ref'), data.get('binding'))
        if not result:
            return json_response({'error': '授权无效、已失效或账号忙'}, 403)
        result['owner_id'] = dev['owner_id']
        return json_response(result)

    async def api_device_reset_capabilities(self, req):
        return json_response({'ok': True}) if self._reset_device(req) else json_response({'error': '设备身份无效'}, 401)

    async def api_device_reset_reminder(self, req):
        dev = self._reset_device(req)
        if not dev:
            return json_response({'error': '设备身份无效'}, 401)
        data = req.json()
        hits = self.__dict__.setdefault('_reset_reminder_hits', {})
        now = self.clock()
        hits[dev['id']] = [t for t in hits.get(dev['id'], []) if now - t < 60]
        if len(hits[dev['id']]) >= 30:
            return json_response({'error': '请求过于频繁'}, 429)
        hits[dev['id']].append(now)
        reminded = reset_reminders.claim(self.store.conn, data.get('account_hash'), data.get('credit_hash'),
                                         data.get('expires_at'), now=now)
        return json_response({'remind': reminded})

    async def api_device_reset_finish(self, req):
        dev = self._reset_device(req)
        if not dev:
            return json_response({'error': '设备身份无效'}, 401)
        data = req.json()
        if not self.reset_grants.finish(data.get('grant'), dev['owner_id'], dev['id'], data.get('outcome')):
            return json_response({'error': '授权状态无效'}, 409)
        return json_response({'ok': True})

    async def api_device_reset_local_acquire(self, req):
        dev = self._reset_device(req)
        if not dev:
            return json_response({'error': '设备身份无效'}, 401)
        data = req.json()
        ok = self.reset_grants.local_acquire(dev['owner_id'], dev['id'], data.get('account_hash'), data.get('attempt_hash'))
        return json_response({'ok': ok}, 200 if ok else 409)

    async def api_device_reset_local_release(self, req):
        dev = self._reset_device(req)
        if not dev:
            return json_response({'error': '设备身份无效'}, 401)
        data = req.json()
        ok = self.reset_grants.local_release(dev['owner_id'], dev['id'], data.get('account_hash'), data.get('attempt_hash'))
        return json_response({'ok': ok}, 200 if ok else 409)

    async def api_device_open(self, req, name):
        s, u = self.require(req)
        d = self.store.device_by_name(name)
        perm = self.store.device_perm(u, d) if d else None
        if not perm:
            self.store.audit('open_denied', user=u['username'], ip=req.client_ip, device=name, status=403)
            disabled = d and d['disabled'] and self.store.is_superadmin(u)
            return json_response({'error': '请先启用这台设备' if disabled else '没有这台设备的权限',
                                  'code': 'device_disabled' if disabled else 'device_denied'}, 403)
        if self.store.is_superadmin(u):
            self.store.audit('superadmin_open', user=u['username'], ip=req.client_ip, device=name, status=200)
        t = self.store.new_ticket(s['id_hash'], d['id'])
        return json_response({'url': f"{self.cfg.device_origin(d)}/__gw/enter?t={quote(t)}", 'perm': perm,
                              'online': self.hub.online(d['id'])})

    # --- 管理：账号 ---
    async def api_users(self, req):
        self.require(req, admin=True)
        grants, owned = {}, {}
        for g in self.store.grants():
            dv = self.store.device(g['device_id'])
            grants.setdefault(g['user_id'], []).append({'device_id': g['device_id'], 'device': (dv and dv['label']) or g['device'],
                                                        'perm': g['perm']})
        for d in self.store.devices():
            owned.setdefault(d['owner_id'], []).append(d['label'] or d['name'])
        out = []
        for u in self.store.users():
            v = self.user_view(u)
            v['grants'] = grants.get(u['id'], [])
            v['owned'] = owned.get(u['id'], [])
            v['active'] = self.store.user_active(u)
            v['sessions'] = len([x for x in self.store.sessions_of(u['id']) if x['kind'] == 'main'])
            out.append(v)
        return json_response({'users': out})

    def api_user_create(self, req):
        s, me = self.require(req, admin=True)
        data = req.json()
        role = str(data.get('role') or 'member')
        u = self.store.create_user(str(data.get('username') or ''), str(data.get('password') or ''), role,
                                   note=str(data.get('note') or ''))
        self.store.audit('user_create', user=me['username'], ip=req.client_ip, detail=f"{u['username']} ({role})")
        return json_response({'user': self.user_view(u)})

    def api_user_update(self, req, uid):
        s, me = self.require(req, admin=True)
        uid = _int(uid)
        data = req.json()
        if uid == me['id'] and (data.get('disabled') or (data.get('role') and data.get('role') != 'admin')):
            return json_response({'error': '不能停用或降级自己'}, 400)
        before = self.store.user(uid)
        u = self.store.update_user(uid, role=data.get('role'), disabled=data.get('disabled'), note=data.get('note'))
        if data.get('password'):
            self.store.set_password(uid, str(data['password']))
            self.store.kill_user_sessions(uid)
        if data.get('reset_totp'):
            self.store.totp_disable(uid)
            self.store.kill_user_sessions(uid)
        if data.get('role') and before and data.get('role') != before['role']:
            self.store.kill_user_sessions(uid)      # 角色变了重登，权限按新角色算
        self.store.audit('user_update', user=me['username'], ip=req.client_ip,
                         detail=f"{u['username']}: " + ','.join(k for k in data if k != 'password') +
                                (',password' if data.get('password') else ''))
        return json_response({'user': self.user_view(self.store.user(uid))})

    def api_user_delete(self, req, uid):
        s, me = self.require(req, admin=True)
        uid = _int(uid)
        if uid == me['id']:
            return json_response({'error': '不能删除自己'}, 400)
        u = self.store.user(uid)
        req.gateway_device_drops.update(d['id'] for d in self.store.devices_owned(uid))
        self.store.delete_user(uid)
        self.store.audit('user_delete', user=me['username'], ip=req.client_ip, detail=u['username'] if u else str(uid))
        return json_response({'ok': True})

    def api_user_kick(self, req, uid):
        s, me = self.require(req, admin=True)
        uid = _int(uid)
        u = self.store.user(uid)
        if not u:
            return json_response({'error': '没有这个用户'}, 404)
        self.store.kill_user_sessions(uid)
        self.store.audit('user_kick', user=me['username'], ip=req.client_ip, detail=u['username'])
        return json_response({'ok': True})

    # --- 我的设备（主人管理；管理员可看全部、可停用 / 删除任何设备，但不能替别人分享） ---
    def _owned_device(self, me, did, admin_ok=False):
        d = self.store.device(_int(did))
        if not d:
            raise HTTPError(404, '没有这台设备')
        if d['owner_id'] != me['id'] and not (admin_ok and me['role'] == 'admin' or self.store.is_superadmin(me)):
            raise HTTPError(403, '只有设备主人可以操作')
        return d

    def _member(self, req):
        s, me = self.require(req)
        if me['role'] == 'guest' or me['guest_link_id']:
            raise HTTPError(403, '访客不能绑定或分享设备')
        return s, me

    def owned_view(self, d, *, temporary=False):
        v = self.device_view(d, None if d['disabled'] else 'control')
        v['shares'] = [s for s in self.store.shares(d['id']) if temporary or not s['guest_link_id']]
        return v

    async def api_my_devices(self, req):
        s, me = self._member(req)
        if self.store.is_superadmin(me):
            devices = [self.owned_view(d, temporary=True) for d in self.store.devices()]
            for d in devices:
                d['mine'] = d['owner_id'] == me['id']
                d['access_source'] = 'owner' if d['mine'] else 'superadmin'
            return json_response({'devices': devices, 'others': []})
        mine = [self.owned_view(d) for d in self.store.devices_owned(me['id'])]
        others = []
        if me['role'] == 'admin':
            others = [self.device_view(d, None) for d in self.store.devices() if d['owner_id'] != me['id']]
        return json_response({'devices': mine, 'others': others})

    def api_device_create(self, req):
        s, me = self._member(req)
        data = req.json()
        d = self.store.create_device(str(data.get('name') or ''), str(data.get('label') or ''), owner_id=me['id'],
                                         max_slots=self.cfg.device_port_max if self.cfg.port_mode else None)
        code = self.store.new_device_code(d['id'])
        self.store.audit('device_create', user=me['username'], ip=req.client_ip, device=d['name'])
        return json_response({'device': self.owned_view(self.store.device_by_name(d['name'])), 'code': code,
                              'command': self.register_command(code)})

    def register_command(self, code):
        return f'bin/mashu-remote register {code} --gateway {self.cfg.main_origin} && bin/mashu-remote install'

    def api_device_update(self, req, did):
        s, me = self._member(req)
        data = req.json()
        previous = self._owned_device(me, did, admin_ok=set(data) <= {'disabled'})
        d = self.store.update_device(previous['id'], label=data.get('label'), disabled=data.get('disabled'))
        if (previous['disabled'] and not d['disabled']) or (data.get('disabled') and self.store.is_superadmin(me)):
            self.store.invalidate_device_access(d['id'])
        if data.get('disabled'):
            self.store.x('DELETE FROM tickets WHERE device_id=?', (d['id'],))
            self.store.x('DELETE FROM device_codes WHERE device_id=?', (d['id'],))
            req.gateway_device_drops.add(d['id'])
        self.store.audit('device_update', user=me['username'], ip=req.client_ip, device=d['name'],
                         detail=','.join(data))
        return json_response({'ok': True})

    def api_device_code(self, req, did):
        s, me = self._member(req)
        d = self._owned_device(me, did)
        code = self.store.new_device_code(d['id'])
        self.store.audit('device_code', user=me['username'], ip=req.client_ip, device=d['name'])
        return json_response({'code': code, 'command': self.register_command(code)})

    def api_device_delete(self, req, did):
        s, me = self._member(req)
        d = self._owned_device(me, did, admin_ok=True)
        req.gateway_device_drops.add(d['id'])
        self.store.delete_device(d['id'])
        self.store.audit('device_delete', user=me['username'], ip=req.client_ip, device=d['name'])
        return json_response({'ok': True})

    def api_device_unlink(self, req, did):
        _, me = self._member(req)
        if not self.store.is_superadmin(me):
            raise HTTPError(403, '仅限超级管理员')
        d = self._owned_device(me, did)
        self.store.unlink_device(d['id'])
        req.gateway_device_drops.add(d['id'])
        return json_response({'ok': True})

    def api_device_transfer(self, req, did):
        _, me = self._member(req)
        if not self.store.is_superadmin(me):
            raise HTTPError(403, '仅限超级管理员')
        d = self._owned_device(me, did)
        data = req.json()
        target = self.store.user_by_name(str(data.get('username') or ''))
        if not self.store.user_active(target) or target['role'] == 'guest' or target['guest_link_id']:
            raise HTTPError(400, '请指定一个已启用的正式账号')
        if target['id'] == d['owner_id']:
            raise HTTPError(400, '该账号已经是设备主人')
        self.store.transfer_device(d['id'], d['owner_id'], target['id'], data.get('keep_shares') is True)
        req.gateway_device_drops.add(d['id'])
        return json_response({'ok': True})

    async def drop_managed_devices(self, devices):
        # 先摘下全部旧隧道，再等待关闭，避免在 await 中继续使用旧连接。
        old = []
        for did in devices:
            tunnel = self.hub.get(did)
            if tunnel:
                self.hub.detach(did, tunnel)
                old.append(tunnel)
            self._ov_cache.pop(did, None)
            self._ov_good.pop(did, None)
            self._quota_last.pop(did, None)
            self._ov_inflight.pop(did, None)
            for cache in (self._dev_tokens, self._dev_shell, self._page_at, self._team_last, self._team_jobs):
                cache.pop(did, None)
        await asyncio.gather(*(tunnel.close() for tunnel in old), return_exceptions=True)

    # --- 分享：主人把自己的设备分享给其他账号 ---
    def api_share_set(self, req, did):
        s, me = self._member(req)
        d = self._owned_device(me, did)
        data = req.json()
        target = self.store.user_by_name(str(data.get('username') or ''))
        if not target or not self.store.user_active(target):
            return json_response({'error': '没有这个账号'}, 404)
        if target['id'] in (me['id'], d['owner_id']):
            return json_response({'error': '该账号已经拥有设备权限'}, 400)
        perm = str(data.get('perm') or 'read')
        if target['guest_link_id']:
            if not self.store.is_superadmin(me):
                return json_response({'error': '访客链接来的访客不能直接分享，请用访客链接'}, 400)
            self.store.set_temporary_share(target, d, perm)
        else:
            self.store.set_grant(target['id'], d['id'], perm)
        if perm == 'read' or self.store.is_superadmin(me):
            self.store.invalidate_device_access(d['id'], target['id'])
        self.store.audit('share_set', user=me['username'], ip=req.client_ip, device=d['name'],
                         detail=f"{target['username']} {perm}")
        return json_response({'ok': True, 'shares': self.owned_view(d, temporary=self.store.is_superadmin(me))['shares']})

    def api_share_delete(self, req, did):
        s, me = self._member(req)
        d = self._owned_device(me, did)
        uid = _int(req.json().get('user_id'))
        self.store.delete_grant(uid, d['id'])
        self.store.invalidate_device_access(d['id'], uid)
        target = self.store.user(uid)
        self.store.audit('share_delete', user=me['username'], ip=req.client_ip, device=d['name'],
                         detail=target['username'] if target else str(uid))
        return json_response({'ok': True, 'shares': self.owned_view(d, temporary=self.store.is_superadmin(me))['shares']})

    # --- 访客链接：主人给自己的设备发；管理员能看到并撤销全部 ---
    def link_view(self, link):
        v = dict(link)
        v.pop('token_hash', None)
        v['devices'] = json.loads(link['devices'])
        v['device_names'] = [d['label'] or d['name'] for d in (self.store.device(i) for i in v['devices']) if d]
        v['usable'] = self.store.guest_link_usable(link)
        creator = self.store.user(link['created_by']) if link['created_by'] else None
        v['creator'] = creator['username'] if creator else ''
        v['guests'] = [x['username'] for x in self.store.q('SELECT username FROM users WHERE guest_link_id=?', (link['id'],))]
        return v

    async def api_links(self, req):
        s, me = self._member(req)
        links = self.store.guest_links()
        if me['role'] != 'admin':
            links = [x for x in links if x['created_by'] == me['id']]
        return json_response({'links': [self.link_view(x) for x in links]})

    def api_link_create(self, req):
        s, me = self._member(req)
        data = req.json()
        ids = data.get('devices') or []
        if not isinstance(ids, list):
            raise HTTPError(400, '请选择设备')
        for did in ids:
            self._owned_device(me, did)
        link, token = self.store.create_guest_link(me['id'], ids, str(data.get('perm') or 'read'),
                                                   data.get('ttl_hours') or 24, data.get('max_uses') or 1,
                                                   str(data.get('label') or ''), across_owners=self.store.is_superadmin(me))
        self.store.audit('guest_link_create', user=me['username'], ip=req.client_ip,
                         detail=f"#{link['id']} {link['perm']} devices={link['devices']}")
        return json_response({'link': self.link_view(link), 'url': f'{self.cfg.main_origin}/guest/{token}'})

    def api_link_revoke(self, req, lid):
        s, me = self._member(req)
        link = self.store.guest_link(_int(lid))
        if not link:
            return json_response({'error': '没有这个链接'}, 404)
        if link['created_by'] != me['id'] and me['role'] != 'admin':
            return json_response({'error': '只能撤销自己发的链接'}, 403)
        self.store.revoke_guest_link(link['id'])
        self.store.audit('guest_link_revoke', user=me['username'], ip=req.client_ip, detail=f'#{lid}')
        return json_response({'ok': True})

    async def api_audit(self, req):
        self.require(req, admin=True)
        limit = max(1, min(500, _int(req.query.get('limit') or 200)))
        before = _int(req.query['before']) if 'before' in req.query else None
        rows_ = self.store.audit_log(limit + 1, before)
        return json_response({'audit': [r for r in rows_[:limit] if r.get('action') != 'ui'],
                              'before': rows_[limit - 1]['id'] if len(rows_) > limit else None})

    # --- #56 自迭代素材：只给汇总数字，不给任何正文、账号名、IP ---
    DENY_ACTIONS = ('login_fail', 'login_locked', 'login_totp_fail', 'login_inactive', 'device_connect_fail', 'device_register_fail',
                    'proxy_denied', 'proxy_blocked', 'open_denied', 'register_fail', 'register_locked')
    UI_EVENT_TYPES = ('view', 'click', 'error')
    UI_NAME_RX = re.compile(r'^[A-Za-z0-9_:./\-]{1,60}$')

    def gateway_stats(self, dev, since):
        counts = {r['action']: r['n'] for r in self.store.q('SELECT action, COUNT(*) n FROM audit WHERE ts>=? GROUP BY action', (since,))}
        mine = {r['action']: r['n'] for r in self.store.q(
            'SELECT action, COUNT(*) n FROM audit WHERE ts>=? AND device=? AND action IN ("device_online","device_offline") GROUP BY action',
            (since, dev['name']))}
        devs = self.store.devices()
        out = {k: counts.get(k, 0) for k in self.DENY_ACTIONS}
        out.update(since=since, devices_total=len(devs), devices_online_now=sum(1 for d in devs if self.hub.online(d['id'])),
                   device={'name': dev['name'], 'online_events': mine.get('device_online', 0), 'offline_events': mine.get('device_offline', 0)},
                   denied_top=sorted(([k, counts[k]] for k in self.DENY_ACTIONS if counts.get(k)), key=lambda x: -x[1])[:8],
                   ui={r['detail']: r['n'] for r in self.store.q(
                       'SELECT detail, COUNT(*) n FROM audit WHERE action="ui" AND ts>=? GROUP BY detail ORDER BY n DESC LIMIT 12', (since,))})
        mb = getattr(self.store, 'mailbox_stats', None)       # #50 上线后才有
        if callable(mb):
            try:
                out['mailbox'] = mb(since)
            except Exception:
                pass
        return out

    async def api_device_stats(self, req):
        auth = req.h.get('authorization') or ''
        dev = self.store.device_by_key(auth[7:].strip() if auth.lower().startswith('bearer ') else '')
        if not dev:
            self.store.audit('device_stats_fail', ip=req.client_ip, status=401)
            return json_response({'error': '设备密钥无效'}, 401)
        now = self.clock()
        try:
            since = float(req.query.get('since') or now - 86400)
        except (TypeError, ValueError):
            since = now - 86400
        return json_response(self.gateway_stats(dev, min(now, max(since, now - 30 * 86400))))

    async def api_ui_events(self, req):
        s, u = self.require(req)
        now = self.clock()
        hits = self.__dict__.setdefault('_ui_hits', {})
        key = u['id']
        hits[key] = [t for t in hits.get(key, []) if now - t < 60]
        if len(hits[key]) >= 6 or len(hits) > 5000:
            return json_response({'error': '太频繁'}, 429)
        hits[key].append(now)
        events = req.json().get('events')
        if not isinstance(events, list):
            return json_response({'error': 'events 要是数组'}, 400)
        n = 0
        for e in events[:20]:
            if isinstance(e, dict) and e.get('type') in self.UI_EVENT_TYPES and isinstance(e.get('name'), str) \
                    and self.UI_NAME_RX.match(e['name']):
                self.store.audit('ui', detail=f"{e['type']}:{e['name']}")       # 不带账号、IP、设备，只记「哪类操作发生了几次」
                n += 1
        return json_response({'accepted': n})

    async def api_gateway_audit(self, req):
        """#50 设备间消息的审计（只有正文哈希）。"""
        self.require(req, admin=True)
        return json_response({'audit': self.store.gateway_audit_log(min(500, _int(req.query.get('limit') or 200)))})

    # --- 设备注册与接入 ---
    async def api_device_register(self, req):
        ip = req.client_ip
        f = self.store.failures('ip:' + ip, float(self.cfg.login_window_minutes) * 60)
        if f['n'] >= int(self.cfg.login_max_ip_failures):
            return json_response({'error': '尝试次数太多，请稍后再试'}, 429)
        try:
            data = req.json()
            pub = data.get('pubkey') if isinstance(data.get('pubkey'), str) else None
            with self.store.write_transaction():
                dev, key = self.store.redeem_device_code(str(data.get('code') or ''), pubkey=pub)
        except StoreError as exc:
            self.store.record_failure('ip:' + ip)
            self.store.audit('device_register_fail', ip=ip, status=400)
            return json_response({'error': str(exc)}, 400)
        await self.drop_managed_devices({dev['id']})
        self.store.audit('device_register', ip=ip, device=dev['name'], detail='带公钥' if dev.get('pubkey') else '')
        return json_response({'device': dev['name'], 'key': key, 'gateway': self.cfg.main_origin,
                              'url': self.cfg.device_origin(dev)})

    async def device_connect(self, req):
        auth = req.h.get('authorization') or ''
        key = auth[7:].strip() if auth.lower().startswith('bearer ') else ''
        dev = self.store.device_by_key(key)
        if not dev:
            self.store.audit('device_connect_fail', ip=req.client_ip, status=401)
            return json_response({'error': '设备密钥无效'}, 401)
        wskey = req.h.get('sec-websocket-key')
        if (req.h.get('upgrade') or '').lower() != 'websocket' or not wskey:
            return json_response({'error': '需要 WebSocket'}, 400)
        req.writer.write(('HTTP/1.1 101 Switching Protocols\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                          f'Sec-WebSocket-Accept: {accept_key(wskey)}\r\n\r\n').encode())
        await req.writer.drain()
        ws = WSConn(req.reader, req.writer, client=False)
        tunnel = Tunnel(ws, dev, timeout=float(self.cfg.device_timeout), on_ctrl=self._on_ctrl)
        owner = self.store.user(dev['owner_id']) if dev['owner_id'] else None
        tunnel.account = owner['username'] if owner else ''
        tunnel.verified = False
        tunnel.nonce = sec.new_token(24)          # 一次性：只对这条连接有效
        tunnel.ip = req.client_ip
        # 挑战绑定网关地址、账号、设备名和随机数；老 connector 不认识 CTRL 帧，直接忽略
        await tunnel.send_ctrl({'op': 'challenge', 'alg': 'ed25519', 'nonce': tunnel.nonce, 'gateway': self.cfg.main_origin,
                                'account': tunnel.account, 'device': dev['name']})
        if dev.get('sig_required') and dev.get('pubkey'):
            reason = await self._await_auth(tunnel, dev)
            if reason:
                self.store.audit('device_auth_fail', ip=req.client_ip, device=dev['name'], detail=reason, status=401)
                self.store.gateway_audit('device_auth', 'rejected', account=tunnel.account, from_device=dev['name'],
                                         caller_kind='device', reason=reason)
                await ws.close(4401)
                try:
                    req.writer.transport.abort()
                except Exception:
                    pass
                return UPGRADED
        current = self.store.device_by_key(key)
        if (not current or current['id'] != dev['id'] or current['owner_id'] != dev['owner_id']
                or current['connection_epoch'] != dev['connection_epoch']):
            await tunnel.close()
            return UPGRADED
        await self.hub.attach(dev['id'], tunnel)
        if self.hub.get(dev['id']) is not tunnel:
            return UPGRADED
        self.store.touch_device(dev['id'])
        self.store.audit('device_online', ip=req.client_ip, device=dev['name'], detail='已签名' if tunnel.verified else '')
        self._mail_start()
        if tunnel.verified:
            await self._mail_hello(tunnel)
        try:
            await tunnel.run()
        finally:
            self.hub.detach(dev['id'], tunnel)
            current = self.store.device(dev['id'])
            if current and current['key_hash'] == dev['key_hash'] and current['connection_epoch'] == dev['connection_epoch']:
                self.store.touch_device(dev['id'])
            self.store.audit('device_offline', ip=req.client_ip, device=dev['name'])
        return UPGRADED

    # ---------- #50 设备身份（Ed25519 挑战） ----------
    def _auth_ok(self, tunnel, pub_hex, sig_hex):
        try:
            pub, sig = bytes.fromhex(pub_hex or ''), bytes.fromhex(sig_hex or '')
        except ValueError:
            return False
        msg = sec.device_auth_message(self.cfg.main_origin, tunnel.account, tunnel.device['name'], tunnel.nonce)
        return sec.ed25519_verify(pub, msg, sig)

    async def _await_auth(self, tunnel, dev):
        """登记了公钥的设备：挂上隧道前先读它的应答帧，签名对了才算这台设备。返回失败原因，成功返回空串。"""
        ws = tunnel.ws
        end = time.monotonic() + AUTH_TIMEOUT
        while True:
            left = end - time.monotonic()
            if left <= 0:
                return '没有在时限内回答签名挑战（设备可能还是老版本 connector）'
            try:
                raw = await asyncio.wait_for(ws.recv(), left)
            except asyncio.TimeoutError:
                continue
            except WSClosed:
                return '签名前连接断开'
            if isinstance(raw, str):
                continue
            try:
                sid, kind, payload = mux.unpack(raw)
                body = json.loads(payload or b'{}')
            except ValueError:
                continue
            if kind == mux.HELLO and isinstance(body, dict):
                tunnel.hello = body
                continue
            if kind != mux.CTRL or sid != 0 or not isinstance(body, dict) or body.get('op') != 'auth':
                continue
            if str(body.get('pub') or '').lower() != dev['pubkey']:
                return '设备出示的公钥和网关登记的不一致'
            if not self._auth_ok(tunnel, dev['pubkey'], body.get('sig')):
                return '签名校验失败'
            tunnel.verified = True
            return ''

    def _on_auth_late(self, tunnel, m):
        """没登记公钥的设备（老设备第一次升级）：连上后用令牌 + 签名把公钥登记上，以后就必须签名。"""
        if tunnel.verified:
            return
        dev = self._current_tunnel_device(tunnel)
        if not dev or dev.get('pubkey'):
            return            # 已经登记过：只能走挂隧道前的校验，这里不接受换公钥
        pub = str(m.get('pub') or '').lower()
        if not self._auth_ok(tunnel, pub, m.get('sig')):
            self.store.gateway_audit('device_key_register', 'rejected', account=tunnel.account, from_device=dev['name'],
                                     caller_kind='device', reason='签名校验失败')
            return
        try:
            self.store.set_device_pubkey(dev['id'], pub)
        except StoreError as exc:
            self.store.gateway_audit('device_key_register', 'rejected', account=tunnel.account, from_device=dev['name'],
                                     caller_kind='device', reason=str(exc))
            return
        tunnel.verified = True
        self.store.audit('device_key_register', ip=getattr(tunnel, 'ip', ''), device=dev['name'])
        self.store.gateway_audit('device_key_register', 'accepted', account=tunnel.account, from_device=dev['name'],
                                 caller_kind='device')
        asyncio.ensure_future(self._mail_hello(tunnel))

    # ---------- #50 设备邮箱 ----------
    def _current_tunnel_device(self, tunnel):
        snapshot = tunnel.device
        did = snapshot['id']
        if self.hub.get(did) is not tunnel:
            return None
        device = self.store.device(did)
        if (device and not device['disabled'] and device['key_hash'] == snapshot['key_hash']
                and device['connection_epoch'] == snapshot['connection_epoch']):
            return device
        return None

    def mail_queued(self, did):
        r = self.store.one('SELECT COUNT(*) n FROM mailbox WHERE to_device=? AND expires>?', (did, self.clock()))
        return r['n'] if r else 0

    def _on_ctrl(self, tunnel, m):
        op = m.get('op')
        if op == 'auth':
            self._on_auth_late(tunnel, m)
            return
        if op in ('put', 'pull', 'ack', 'devices'):
            asyncio.ensure_future(self._mail_op(tunnel, op, m))

    async def _mail_hello(self, tunnel):
        if not self._current_tunnel_device(tunnel):
            return
        await tunnel.send_ctrl({'op': 'hello', 'caps': [CAP_MAIL], 'account': tunnel.account,
                                'device': tunnel.device['name'], 'verified': bool(tunnel.verified)})
        if self.mail_queued(tunnel.device['id']):
            await tunnel.send_ctrl({'op': 'wake'})

    async def _mail_op(self, tunnel, op, m):
        if not self._current_tunnel_device(tunnel):
            return
        rid = m.get('rid')
        try:
            if not tunnel.verified:
                res = {'ok': False, 'code': 'unverified', 'error': '这台设备还没通过签名校验，不能收发消息'}
            elif op == 'put':
                res = self.mail_put(tunnel, m.get('msg') if isinstance(m.get('msg'), dict) else {})
            elif op == 'pull':
                self.mail_sweep()
                res = self.mail_pull(tunnel, _int(m.get('after') or 0))
            elif op == 'ack':
                res = self.mail_ack(tunnel, m.get('seqs') if isinstance(m.get('seqs'), list) else [])
            else:
                res = await self.mail_devices(tunnel)
        except HTTPError as exc:
            res = {'ok': False, 'code': 'bad_request', 'error': str(exc)}
        except Exception as exc:          # 网关内部出错：回失败，设备留在 outbox 里稍后重发
            res = {'ok': False, 'code': 'internal', 'error': f'网关内部错误：{type(exc).__name__}', 'retry': True}
        res.update(op=op + '.r', rid=rid)
        if self._current_tunnel_device(tunnel):
            await tunnel.send_ctrl(res)

    def mail_put(self, tunnel, msg):
        dev = self.store.device(tunnel.device['id'])
        owner = self.store.user(dev['owner_id']) if dev and dev['owner_id'] else None
        account = owner['username'] if owner else ''
        msg_id = str(msg.get('msg_id') or '')
        typ = str(msg.get('type') or '')
        to = str(msg.get('to') or '')
        body = msg.get('body') if isinstance(msg.get('body'), str) else ''
        reply_to = str(msg.get('reply_to') or '')
        from_addr = str(msg.get('from_addr') or '')
        audit = dict(type_='mail', account=account, from_device=dev['name'] if dev else '', caller_kind='agent',
                     msg_id=msg_id[:80], purpose=typ[:20], body_hash=sec.body_hash(body))

        def reject(code, reason, to_device=''):
            self.store.gateway_audit(decision='rejected', reason=reason, to_device=to_device[:40], **audit)
            return {'ok': False, 'code': code, 'error': reason}

        # 限速放最前面：超了不写审计、不建线程（每个窗口只记一条），免得被刷爆 gateway_audit / mail_threads
        limited = self._mail_rate_hit(tunnel.device['id'])
        if limited:
            if limited == 1:
                self.store.gateway_audit(decision='rejected', reason=f'发得太快（每 {MAIL_RATE_WINDOW} 秒最多 '
                                         f'{self.mail_rate} 条），本窗口内后续被拒的不再逐条记', **audit)
            return {'ok': False, 'code': 'rate_limited', 'retry': True,
                    'error': f'发得太快：每台设备每 {MAIL_RATE_WINDOW} 秒最多 {self.mail_rate} 条，稍后自动重发'}
        if not dev or dev['disabled']:
            return reject('device', '发件设备已停用或删除')
        if not owner or not self.store.user_active(owner) or owner['role'] == 'guest':
            return reject('visitor', '访客账号（或已停用的账号）不能发消息')
        if not MAIL_ID_RX.match(msg_id):
            return reject('bad_request', 'msg_id 格式不对')
        if typ not in MAIL_TYPES:
            return reject('bad_request', f'消息类型只能是 {"/".join(MAIL_TYPES)}')
        if len(body.encode()) > MAIL_MAX_BODY:
            return reject('too_large', f'正文太长（上限 {MAIL_MAX_BODY // 1024} KB）')
        if not body.strip():
            return reject('bad_request', '正文不能为空')
        fm = MAIL_ADDR_RX.match(from_addr)
        if not fm or fm.group(1) != dev['name']:
            return reject('bad_request', '发件地址必须是本设备的地址（dev:<本设备>/<boss|项目>[#N]，不超过 200 字）')
        if reply_to and not MAIL_ID_RX.match(reply_to):
            return reject('bad_request', 'reply_to 格式不对')
        mt = MAIL_ADDR_RX.match(to)
        if not mt:
            return reject('bad_request', '收件地址要写成 dev:<设备名>/<boss|项目>[#N]')
        target = self.store.device_by_name(mt.group(1))
        th = self.store.mail_thread(msg_id)
        if th:                       # 重发（断线后 outbox 再交一次）：同一台设备的同一 msg_id 视为已收
            if th['from_device'] == dev['id']:
                return {'ok': True, 'msg_id': msg_id, 'duplicate': True}
            return reject('conflict', 'msg_id 和别的设备冲突', to_device=mt.group(1))
        if not target or target['disabled']:
            return reject('not_found', f'网关上没有设备 {mt.group(1)}（或已停用）', to_device=mt.group(1))
        if typ == 'reply':
            orig = self.store.mail_thread(reply_to) if reply_to else None
            if not orig or orig['from_device'] != target['id'] or orig['to_device'] != dev['id']:
                return reject('route_denied', '回信对不上原消息（原消息不是这台设备发给你的，或已超过 7 天）',
                              to_device=target['name'])
            perm = 'reply'
        else:
            perm = self.store.device_perm(owner, target, browser=False)
            if not perm:
                return reject('route_denied', f'账号 {account} 没有设备 {target["name"]} 的权限', to_device=target['name'])
            if perm == 'read' and typ != 'ask':
                return reject('route_denied', f'设备 {target["name"]} 只读分享给你：只能发 question（--type ask），不能发 {typ}',
                              to_device=target['name'])
        if self.mail_queued(target['id']) >= MAIL_MAX_QUEUED:
            return reject('mailbox_full', f'设备 {target["name"]} 已有 {MAIL_MAX_QUEUED} 条消息没取走，先别再发',
                          to_device=target['name'])
        if self.store.mail_queued_from(target['id'], dev['id']) >= MAIL_MAX_PER_SENDER:
            return reject('mailbox_full', f'你已经有 {MAIL_MAX_PER_SENDER} 条消息在设备 {target["name"]} 排队没取走，先别再发',
                          to_device=target['name'])
        now = self.clock()
        item = {'msg_id': msg_id, 'type': typ, 'to': to, 'from_addr': from_addr, 'body': body, 'reply_to': reply_to,
                'created': now,
                # 戳：只由网关加，收件设备只信这里的来源，不信正文里的自称
                'stamp': {'caller_kind': 'agent', 'account': account, 'from_device': dev['name'], 'from_addr': from_addr,
                          'perm': perm}}
        if len(json.dumps(item, ensure_ascii=False).encode()) > MAIL_MAX_ITEM:
            return reject('too_large', f'整条消息太长（上限 {MAIL_MAX_ITEM // 1024} KB）', to_device=target['name'])
        try:
            self.store.mail_put(target['id'], dev['id'], msg_id, typ, item, self.mail_ttl,
                                audit=dict(decision='accepted', to_device=target['name'], **audit),
                                thread={'from_addr': from_addr, 'to_addr': to})
        except sqlite3.IntegrityError:
            return {'ok': True, 'msg_id': msg_id, 'duplicate': True}
        self._wake(target['id'])
        return {'ok': True, 'msg_id': msg_id, 'to_device': target['name'], 'queued': not self.hub.online(target['id'])}

    def _mail_rate_hit(self, did):
        """按发件设备限速（滑动窗口，只在内存里）。没超返回 0；超了返回本窗口内第几次超（第 1 次记审计）。"""
        now = time.monotonic()
        win = self._mail_rate.setdefault(did, {'hits': [], 'over': 0})
        win['hits'] = [t for t in win['hits'] if now - t < MAIL_RATE_WINDOW]
        if not win['hits']:
            win['over'] = 0
        if len(win['hits']) >= self.mail_rate:
            win['over'] += 1
            return win['over']
        win['hits'].append(now)
        return 0

    def mail_pull(self, tunnel, after):
        """取一批：按条数和总字节两道上限分批；投递前按发件方当前的权限重算（撤销分享后排着的也不送）。"""
        items, total, last = [], 0, after
        while True:
            rows = self.store.mail_pending(tunnel.device['id'], MAIL_PULL_LIMIT, after=last)
            if not rows:
                return {'ok': True, 'items': items}
            for r in rows:
                last = r['seq']
                try:
                    item = json.loads(r['item'])
                except ValueError:
                    self.store.mail_drop(r['seq'])
                    continue
                why = self._mail_still_allowed(tunnel.device['id'], r, item)
                if why:
                    self._mail_revoke(r, item, why)
                    continue
                size = len(r['item'])
                if items and (len(items) >= MAIL_PULL_LIMIT or total + size > MAIL_PULL_MAX_BYTES):
                    return {'ok': True, 'items': items, 'more': True}
                items.append(dict(item, seq=r['seq'], expires=r['expires']))
                total += size

    def _mail_still_allowed(self, to_did, row, item):
        """发件方现在还能不能给这台设备发这条：能返回空串，不能返回原因。回信和网关通知不重算。"""
        st = item.get('stamp') or {}
        if st.get('caller_kind') == 'gateway' or item.get('type') == 'reply' or not row['from_device']:
            return ''
        src = self.store.device(row['from_device'])
        owner = self.store.user(src['owner_id']) if src and src['owner_id'] else None
        target = self.store.device(to_did)
        if not src or src['disabled'] or not owner or not self.store.user_active(owner) or owner['role'] == 'guest':
            return '发件设备或账号已停用'
        perm = self.store.device_perm(owner, target, browser=False)
        if not perm:
            return f'账号 {owner["username"]} 对设备 {target["name"] if target else "?"} 的分享已撤销'
        if perm == 'read' and item.get('type') != 'ask':
            return f'分享已改成只读，{item.get("type")} 不再送达'
        return ''

    def _mail_revoke(self, row, item, why):
        """权限没了：删掉这条，记审计，给发件设备回一条「对方没收到」。"""
        if not self.store.mail_drop(row['seq']):
            return
        st = item.get('stamp') or {}
        src = self.store.device(row['from_device']) if row['from_device'] else None
        to_dev = self.store.device(row['to_device'])
        self.store.gateway_audit('mail', 'revoked', account=st.get('account', ''),
                                 from_device=src['name'] if src else '', to_device=to_dev['name'] if to_dev else '',
                                 caller_kind=st.get('caller_kind', ''), msg_id=row['msg_id'], purpose=row['type'],
                                 reason=why, body_hash=sec.body_hash(item.get('body') or ''))
        if src and not src['disabled']:
            self._mail_notice(src, 'rejected', row['msg_id'], item.get('from_addr', ''),
                              f'你发给 {item.get("to", "")} 的消息没送到：{why}，对方取件前已撤下。',
                              reason='撤销通知', prefix='rvk')

    def _mail_notice(self, dev, typ, orig_msg_id, to_addr, body, reason='', prefix='exp'):
        notice = {'msg_id': f'{prefix}-{orig_msg_id}', 'type': typ, 'to': to_addr,
                  'from_addr': 'gateway', 'reply_to': orig_msg_id, 'created': self.clock(), 'body': body,
                  'stamp': {'caller_kind': 'gateway', 'account': '', 'from_device': '', 'from_addr': 'gateway', 'perm': ''}}
        try:
            self.store.mail_put(dev['id'], None, notice['msg_id'], typ, notice, MAIL_NOTICE_TTL,
                                audit=dict(type_='mail', decision='accepted', to_device=dev['name'],
                                           caller_kind='gateway', msg_id=notice['msg_id'], purpose=typ,
                                           reason=reason or f'{typ} 通知', body_hash=sec.body_hash(body)))
        except sqlite3.IntegrityError:
            return
        self._wake(dev['id'])

    def mail_ack(self, tunnel, seqs):
        dev = tunnel.device
        done = self.store.mail_ack(dev['id'], [s for s in seqs[:500] if isinstance(s, int)])
        for r in done:
            self.store.gateway_audit('mail', 'delivered', account=tunnel.account, to_device=dev['name'],
                                     caller_kind='device', msg_id=r['msg_id'], purpose=r['type'])
        return {'ok': True, 'acked': [r['seq'] for r in done]}

    def _wake(self, did):
        t = self.hub.get(did)
        if t and getattr(t, 'verified', False):
            asyncio.ensure_future(t.send_ctrl({'op': 'wake'}))   # 不带内容：对方自己来拉

    def mail_sweep(self):
        """过期的消息删掉，并给发件设备回一条「已过期，对方没收到」（网关通知自己过期就只删）。"""
        for row in self.store.mail_expired():
            if not self.store.mail_drop(row['seq']):
                continue
            try:
                item = json.loads(row['item'])
            except ValueError:
                item = {}
            to_dev = self.store.device(row['to_device'])
            from_dev = self.store.device(row['from_device']) if row['from_device'] else None
            self.store.gateway_audit('mail', 'expired', account=(item.get('stamp') or {}).get('account', ''),
                                     from_device=from_dev['name'] if from_dev else '', to_device=to_dev['name'] if to_dev else '',
                                     caller_kind=(item.get('stamp') or {}).get('caller_kind', ''), msg_id=row['msg_id'],
                                     purpose=row['type'], reason='收件设备在有效期内没有取走')
            if row['type'] in ('expired', 'rejected') or not from_dev:
                continue
            hours = max(1, round((row['expires'] - row['created']) / 3600))
            self._mail_notice(from_dev, 'expired', row['msg_id'], item.get('from_addr', ''),
                              f'你发给 {item.get("to", "")} 的消息已过期：{hours} 小时内对方设备没有取走，对方没收到。',
                              reason='过期通知')

    def _mail_start(self):
        if self._mail_task is None or self._mail_task.done():
            self._mail_task = asyncio.ensure_future(self._mail_loop())

    async def _mail_loop(self):
        while True:
            await asyncio.sleep(self.mail_sweep_every)
            try:
                self.mail_sweep()
            except Exception:
                pass

    async def mail_devices(self, tunnel):
        """这台设备的账号能发的设备：自己的 + 分享来的（只读 / 可控制），带在线状态、排队条数和项目（供写地址）。"""
        dev = self.store.device(tunnel.device['id'])
        owner = self.store.user(dev['owner_id']) if dev and dev['owner_id'] else None
        if not owner or not self.store.user_active(owner) or owner['role'] == 'guest':
            return {'ok': False, 'code': 'visitor', 'error': '访客账号（或已停用的账号）不能发消息'}
        vis = []
        for d in self.store.devices():
            perm = self.store.device_perm(owner, d, browser=False)
            if perm:
                vis.append((d, perm))
        sums = await asyncio.gather(*(self.device_summary(d) for d, _ in vis), return_exceptions=True)
        out = []
        for (d, perm), summ in zip(vis, sums):
            t = self.hub.get(d['id'])
            summ = summ if isinstance(summ, dict) else {}
            projects = [{'id': p.get('id'), 'title': p.get('title'),
                         'sessions': [x.get('num') for x in p.get('sessions') or [] if isinstance(x.get('num'), int)]}
                        for p in summ.get('projects') or [] if isinstance(p, dict)]
            out.append({'name': d['name'], 'label': d['label'] or '', 'owner': d.get('owner') or '',
                        'mine': d['owner_id'] == owner['id'], 'self': d['id'] == dev['id'], 'perm': perm,
                        'online': t is not None, 'mail': bool(t and CAP_MAIL in t.caps() and getattr(t, 'verified', False)),
                        'last_seen': d['last_seen'], 'queued': self.mail_queued(d['id']), 'projects': projects})
        out.sort(key=lambda v: (not v['self'], not v['mine'], v['name']))
        return {'ok': True, 'account': owner['username'], 'device': dev['name'], 'devices': out}

    # ---------- 设备子域名 ----------
    def _device_session(self, req, dev):
        tok = req.cookies().get(self.cookie_name('device', dev))
        s = self.store.session(tok, self.idle)
        if not s or s['kind'] != 'device' or s['device_id'] != dev['id']:
            return None, None, None
        u = self.store.user(s['user_id'])
        perm = self.store.device_perm(u, dev)
        if not perm or self.must_totp(u):
            return s, u, None
        return s, u, perm

    def _unauth(self, req, dev_name, status=401, msg='请先登录'):
        if req.path.startswith('/api/') or req.method not in ('GET', 'HEAD'):
            return json_response({'error': msg, 'login': self.cfg.main_origin}, status)
        if status == 403:
            return html_response(portal.message_page('没有权限', msg, self.cfg.main_origin), 403,
                                 headers=portal.framed_headers(self.cfg.main_origin))
        if (req.h.get('sec-fetch-dest') or '').lower() == 'iframe':
            # 统一界面里嵌着的设备页登录过期：主站页面不许被嵌，跳过去只会白屏，就地提示重新打开
            return html_response(portal.message_page('登录已过期', '请在左侧重新点这台设备（或刷新统一界面）。',
                                                     self.cfg.main_origin + '/app'), 401,
                                 headers=portal.framed_headers(self.cfg.main_origin))
        return redirect(f'{self.cfg.main_origin}/?open={quote(dev_name)}')

    async def device_request(self, req, name):
        dev = self.store.device_by_name(name)
        if not dev:
            return html_response(portal.message_page('没有这台设备', f'{name} 还没在网关登记。', self.cfg.main_origin), 404,
                                 headers=portal.framed_headers(self.cfg.main_origin))
        if req.path == '/__gw/enter':
            return self.device_enter(req, dev)
        if req.path == '/__gw/logout':
            tok = req.cookies().get(self.cookie_name('device', dev))
            s = self.store.session(tok, self.idle)
            if s and s['kind'] == 'device' and s['device_id'] == dev['id']:
                self.store.kill_session_hash(s['id_hash'])
            return redirect(self.cfg.main_origin + '/', headers=[self.clear_cookie('device', dev)])
        s, u, perm = self._device_session(req, dev)
        if not s:
            return self._unauth(req, dev['name'])
        if not perm:
            self.store.audit('proxy_denied', user=u['username'] if u else '', ip=req.client_ip, device=dev['name'],
                             detail=f'{req.method} {req.path}', status=403)
            return self._unauth(req, dev['name'], 403, '你没有这台设备的权限')
        if req.method not in SAFE_METHODS:
            if not self.origin_ok(req):
                return json_response({'error': '来源校验失败'}, 403)
            if perm != 'control':
                return json_response({'error': '只读权限，不能操作'}, 403)
        if req.path == '/__gw/me':       # 设备页右上角显示「当前网关账号」，点击回主站账号管理
            return json_response({'username': u['username'], 'role': self.store.effective_role(u), 'perm': perm, 'device': dev['label'] or dev['name'],
                                  'main_origin': self.cfg.main_origin})
        paths = policy_paths(req.target)
        if '/api/reset/remote' in paths:
            return json_response({'error': '兑换须从网关本人验证入口发起', 'code': 'owner_confirmation_required'}, 403)
        if paths & {'/api/reset/details', '/api/reset/remind'} and not reset_details_allowed(u, dev):
            return json_response({'error': '只有设备所有者可以查看兑换详情'}, 403)
        if paths & {x.lower() for x in (self.cfg.deny_paths or [])}:
            self.store.audit('proxy_blocked', user=u['username'], ip=req.client_ip, device=dev['name'],
                             detail=f'{req.method} {req.path}', status=403)
            return json_response({'error': '远程访问不允许这个操作'}, 403)
        if '/api/blob' in paths:
            wanted = [v for k, vs in parse_qs(urlsplit(req.target).query).items() if k == 'path' for v in vs]
            if any(sensitive_device_file(v) for v in wanted):
                self.store.audit('proxy_blocked', user=u['username'], ip=req.client_ip, device=dev['name'],
                                 detail='blob of mashu state', status=403)
                return json_response({'error': '远程访问不允许读取麻薯的运行状态和密钥文件'}, 403)
        if '/api/config/export' in paths:
            try:
                with_secrets = bool(json.loads(req.body or b'{}').get('with_secrets'))
            except (ValueError, AttributeError):
                with_secrets = True
            if with_secrets or req.query.get('with_secrets') not in (None, '', '0', 'false'):
                self.store.audit('proxy_blocked', user=u['username'], ip=req.client_ip, device=dev['name'],
                                 detail='config export with secrets', status=403)
                return json_response({'error': '远程访问不允许导出密钥'}, 403)
        tunnel = self.hub.get(dev['id'])
        if not tunnel:
            if req.path.startswith('/api/'):
                return json_response({'error': '设备离线', 'offline': True}, 503)
            return html_response(portal.message_page('设备离线', f'{dev["label"] or dev["name"]} 现在没有连上网关，'
                                                     '设备恢复联网后会自动连上，稍后刷新即可。', self.cfg.main_origin),
                                 503, headers=portal.framed_headers(self.cfg.main_origin))
        headers = self._forward_headers(req, dev)
        if paths & {'/api/send', '/api/answer', '/api/workbench'}:
            session_scope = f'{u["id"]}:{dev["id"]}:{s["id_hash"]}'
            headers.append(('X-Mashu-Workbench-Session', hashlib.sha256(session_scope.encode()).hexdigest()))
        try:
            status, rh, body = await tunnel.request(req.method, req.target, headers, req.body)
        except TunnelError as exc:
            return json_response({'error': f'设备转发失败：{exc}'}, 502)
        def check_access():
            latest = self.store.device(dev['id'])
            if (not latest or latest['connection_epoch'] != dev['connection_epoch']
                    or self.hub.get(dev['id']) is not tunnel or self._device_session(req, latest)[2] != perm):
                raise HTTPError(403, '设备访问权限已变更')
        try:
            check_access()
        except HTTPError as exc:
            if hasattr(body, 'aclose'):
                await body.aclose()
            return json_response({'error': str(exc), 'code': 'device_access_changed'}, exc.status)
        if hasattr(body, 'aclose'):
            body = CheckedStream(body, check_access)
        if req.method not in SAFE_METHODS or self.cfg.audit_reads or self.store.is_superadmin(u):
            self.store.audit('proxy', user=u['username'], ip=req.client_ip, device=dev['name'],
                             detail=f'{req.method} {req.path}', status=status)
        return Response(status, body, self._response_headers(rh) + self.device_frame_headers())

    def _response_headers(self, rh):
        """设备回来的响应头：去掉逐跳头、带换行的头；设备不能设置网关自己的 cookie
        （端口模式下所有端口共用一个主机名的 cookie，否则设备能顶掉主站会话、塞入别人的会话）。"""
        out = []
        for k, v in rh:
            k, v = str(k), str(v)
            if k.lower() in mux.HOP_BY_HOP or any(c in k + v for c in '\r\n\0'):
                continue
            if k.lower() == 'set-cookie' and self.is_gateway_cookie(v.split('=', 1)[0].strip()):
                continue
            out.append((k, v))
        return out

    def device_enter(self, req, dev):
        t = self.store.take_ticket(req.query.get('t'))
        if not t or t['device_id'] != dev['id']:
            return html_response(portal.message_page('链接已失效', '请回到主站重新打开设备。', self.cfg.main_origin), 403,
                                 headers=portal.framed_headers(self.cfg.main_origin))
        parent = self.store.session_by_hash(t['session_hash'], self.idle)
        u = self.store.user(parent['user_id']) if parent else None
        if not parent or not self.store.device_perm(u, dev) or self.must_totp(u):
            return html_response(portal.message_page('没有权限', '请回到主站重新登录。', self.cfg.main_origin), 403,
                                 headers=portal.framed_headers(self.cfg.main_origin))
        ttl = max(60, parent['expires'] - self.clock())
        tok = self.store.create_session(u['id'], ttl, kind='device', device_id=dev['id'], parent=parent['id_hash'],
                                        ip=req.client_ip, ua=req.h.get('user-agent', ''))
        self.store.audit('device_enter', user=u['username'], ip=req.client_ip, device=dev['name'])
        # 不用 302：从主站跳过来的重定向链里，浏览器可能不带刚设的 SameSite=Strict cookie（跨站发起）。
        # 回一个同源小页面，由本页脚本跳到 /，这次导航由设备子域名自己发起，cookie 一定带上。
        return html_response(portal.enter_page(self.cfg.main_origin), headers=[self.set_cookie('device', tok, ttl, dev)]
                             + portal.framed_headers(self.cfg.main_origin, referrer='no-referrer'))

    def _forward_headers(self, req, dev=None):
        # x-mashu-gateway / x-mashu-device-name 只由网关设置：客户端自带的一律剥掉，防伪造
        drop = mux.HOP_BY_HOP | {'host', 'cookie', 'content-length', 'authorization',
                                 'x-mashu-gateway', 'x-mashu-device-name', 'x-mashu-workbench-session'}
        out = [(k, v) for k, v in req.headers if k.lower() not in drop]
        # 网关自己的 cookie（主站会话、任何设备的会话）一律不转给设备
        rest = [f'{k}={v}' for k, v in req.cookies().items() if not self.is_gateway_cookie(k)]
        if rest:
            out.append(('Cookie', '; '.join(rest)))
        out.append(('X-Mashu-Gateway', '1'))
        if dev:
            name = (dev['label'] or dev['name'] or '').replace('\r', ' ').replace('\n', ' ').strip()
            if name:
                out.append(('X-Mashu-Device-Name', urllib.parse.quote(name, safe='')))   # 名字可能是中文，头里只放 ASCII
        return out
