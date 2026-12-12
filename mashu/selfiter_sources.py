"""自迭代素材的「覆盖面」数据源（#56）：网页使用、远程网关、agent team 指标、用户纠正。

和 mashu/selfiter.py 的接口只有一个：`sections(conn, since, since_iso) -> [(优先级, 文字, 最大字数)]`，
由 `collect_material` 调用（#55 挂接）。每一节各自兜底：取数失败只写一行「本节取数失败：原因」，不影响别的节，更不影响日报。
另外提供网页埋点的入库函数 `ingest_ui_events`（server.py 的 `/api/ui-events` 调用）。

隐私：网页埋点只记操作类型（面板名、按钮的动作名、接口路径、报错消息、耗时），不记输入框内容、聊天文字或任何账号信息。
"""
import datetime
import difflib
import json
import os
from pathlib import Path
import re
import statistics
import threading
import time
import urllib.error
import urllib.request

import studio
from studio import cfg, one, rows

# 纠正词表可在 studio.json 里改（selfiter_correction_words）；这里只给默认。别用单字（「别」「又」误报太多），用能看出在纠正的短语
for _k, _v in dict(selfiter_correction_words=[
        '不对', '不是这样', '不是这个', '不是我要', '不是让你', '我说的是', '我说过', '说了多少遍', '怎么又', '又来', '又出', '还是不行',
        '还是没', '还是这样', '别再', '别这样', '别发', '别弄', '错了', '搞错', '理解错', '没生效', '没有生效', '怎么还'],
        selfiter_ui_retention_days=30, selfiter_gateway_timeout=5).items():
    studio.DEFAULTS.setdefault(_k, _v)

UI_TYPES = ('view', 'click', 'error', 'slow', 'repeat', 'search')
MAX_BODY = 64 * 1024
MAX_EVENTS = 50                   # 一次请求最多收几条
MAX_REQ_PER_SEC = 5               # 全局每秒最多几次请求（超了返回 429）
NAME_RX = re.compile(r'^[A-Za-z0-9_:./\-]{1,60}$')
PAGE_RX = re.compile(r'^[a-z0-9_\-]{1,24}$')
URL_QUERY_RX = re.compile(r'\?[^\s)\]\'"]*')
CTRL_RX = re.compile(r'[\x00-\x1f\x7f]+')

_RATE = {'sec': 0, 'n': 0}
_PURGE = {'at': 0.0}
_LOCK = threading.Lock()


class RateLimited(Exception):
    pass


# ---------- 埋点入库 ----------

def ensure_ui_table(conn):
    conn.executescript(studio.UI_EVENTS_SCHEMA)


def ua_class(user_agent, remote=False):
    ua = (user_agent or '')
    kind = 'mobile' if re.search(r'Mobile|iPhone|iPad|Android', ua) else 'desktop'
    return kind + ('-remote' if remote else '')


def _scrub(text, n):
    text = URL_QUERY_RX.sub('', CTRL_RX.sub(' ', str(text or ''))).strip()
    return re.sub(r'\s+', ' ', text)[:n]


def _api_path(name):
    """慢接口：去掉查询串，数字 / 长十六进制换成占位符，只留路径形状。"""
    p = str(name or '').split('?', 1)[0].split('#', 1)[0]
    if not p.startswith('/api/'):
        return ''
    p = re.sub(r'[0-9a-fA-F]{8,}', ':h', p)
    p = re.sub(r'\d+', ':n', p)
    return p if NAME_RX.match(p) else ''


def clean_event(raw, remote_default=False):
    """一条上报 → (type, name, page, value, remote) 或 None。白名单之外的类型、字段、不合格的名字一律丢弃。"""
    if not isinstance(raw, dict):
        return None
    typ = raw.get('type')
    if typ not in UI_TYPES:
        return None
    name = raw.get('name')
    if typ == 'error':
        name = _scrub(name, 200)
    elif typ == 'slow':
        name = _api_path(name)
    else:
        name = name if isinstance(name, str) and NAME_RX.match(name) else ''
    if not name:
        return None
    page = raw.get('page')
    page = page if isinstance(page, str) and PAGE_RX.match(page) else ''
    try:
        value = float(raw.get('value') or 0)
    except (TypeError, ValueError):
        value = 0.0
    if value != value or value in (float('inf'), float('-inf')):
        value = 0.0
    value = max(0.0, min(value, 1e7))
    return typ, name, page, value, bool(raw.get('remote'))


def ingest_ui_events(conn, payload, user_agent='', now=None):
    """校验并写入一批网页埋点。返回 {'accepted': n, 'dropped': n}；超过每秒限流抛 RateLimited。只收白名单事件，其余字段丢弃。"""
    now = now or time.time()
    with _LOCK:
        sec = int(now)
        if _RATE['sec'] != sec:
            _RATE['sec'], _RATE['n'] = sec, 0
        _RATE['n'] += 1
        if _RATE['n'] > MAX_REQ_PER_SEC:
            raise RateLimited('埋点上报太频繁')
    events = payload.get('events') if isinstance(payload, dict) else None
    if not isinstance(events, list):
        raise ValueError('events 要是数组')
    ensure_ui_table(conn)
    good = []
    for raw in events[:MAX_EVENTS]:
        e = clean_event(raw)
        if e:
            good.append((now, e[0], e[1], e[2], e[3], ua_class(user_agent, e[4])))
    if good:
        conn.executemany('INSERT INTO ui_events(ts, type, name, page, value, ua) VALUES(?,?,?,?,?,?)', good)
        conn.commit()
    if now - _PURGE['at'] > 3600:
        _PURGE['at'] = now
        days = float(cfg('selfiter_ui_retention_days') or 30)
        conn.execute('DELETE FROM ui_events WHERE ts<?', (now - days * 86400,))
        conn.commit()
    return {'accepted': len(good), 'dropped': len(events) - len(good)}


# ---------- 公共小工具 ----------

def _short(text, n=80):
    text = (text or '').replace('\n', ' ')
    return text if len(text) <= n else text[:max(0, n - 1)] + '…'


def _iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


def _epoch(iso_text):
    try:
        return datetime.datetime.fromisoformat(iso_text).timestamp()
    except (TypeError, ValueError):
        return None


def _hours(sec):
    return f'{sec / 3600:.1f} 小时'


def _cmp(cur, prev, worse='up', unit=''):
    """「本期（上期 x）」，往坏的方向动了至少 25% 且差 2 以上标「⚠变差」。"""
    out = f'{cur:g}{unit}（上期 {prev:g}{unit}）'
    diff = (cur - prev) if worse == 'up' else (prev - cur)
    if diff >= 2 and diff >= 0.25 * max(prev, 1e-9):
        out += ' ⚠变差'
    return out


def _guard(title, fn, *args):
    try:
        return fn(*args)
    except Exception as exc:                                   # 一节失败不连累别的节
        return f'## {title}\n- 本节取数失败：{type(exc).__name__}: {exc}'


# ---------- 网页使用 ----------

def sec_web_usage(conn, since):
    ensure_ui_table(conn)
    now = time.time()
    span = max(now - since, 3600)
    prev0 = since - span
    n_all = one(conn, 'SELECT COUNT(*) n FROM ui_events')['n']
    title = f'网页使用（最近 {span / 3600:g} 小时；只记操作类型，不含输入内容）'
    if not n_all:
        return f'## {title}\n- 无数据（埋点刚上线，或这段时间没人打开网页）'
    cur = one(conn, 'SELECT COUNT(*) n FROM ui_events WHERE ts>=?', since)['n']
    by_ua = rows(conn, 'SELECT ua, COUNT(*) n FROM ui_events WHERE ts>=? GROUP BY ua ORDER BY n DESC', since)
    out = [f'## {title}', f'- 事件 {cur} 条（上一时段 {one(conn, "SELECT COUNT(*) n FROM ui_events WHERE ts>=? AND ts<?", prev0, since)["n"]} 条）；设备类别：'
           + ('，'.join(f'{x["ua"]} {x["n"]}' for x in by_ua) or '无')]
    top = rows(conn, 'SELECT type, name, COUNT(*) n FROM ui_events WHERE ts>=? AND type IN ("view","click") '
                     'GROUP BY type, name ORDER BY n DESC LIMIT 12', since)
    out.append('- 最常用：' + ('，'.join(f'{x["type"]}:{x["name"]} {x["n"]}' for x in top) or '无'))
    month = now - float(cfg('selfiter_ui_retention_days') or 30) * 86400
    quiet = rows(conn, 'SELECT type, name, COUNT(*) n, SUM(ts>=?) cur FROM ui_events WHERE ts>=? AND type IN ("view","click") '
                       'GROUP BY type, name HAVING cur=0 ORDER BY n DESC LIMIT 10', since, month)
    out.append('- 近 30 天用过、这一时段没人用：' + ('，'.join(f'{x["type"]}:{x["name"]}（30 天 {x["n"]} 次）' for x in quiet) or '无'))
    errs = rows(conn, 'SELECT name, COUNT(*) n FROM ui_events WHERE ts>=? AND type="error" GROUP BY name ORDER BY n DESC LIMIT 8', since)
    errs_prev = {x['name']: x['n'] for x in rows(conn, 'SELECT name, COUNT(*) n FROM ui_events WHERE ts>=? AND ts<? AND type="error" '
                                                       'GROUP BY name', prev0, since)}
    out.append('- 前端报错 Top：' + ('；'.join(f'{x["name"]} {_cmp(x["n"], errs_prev.get(x["name"], 0), unit="次")}' for x in errs) or '无'))
    slow = rows(conn, 'SELECT name, COUNT(*) n, AVG(value) avg, MAX(value) mx FROM ui_events WHERE ts>=? AND type="slow" '
                      'GROUP BY name ORDER BY n DESC, mx DESC LIMIT 8', since)
    slow_prev = {x['name']: x['n'] for x in rows(conn, 'SELECT name, COUNT(*) n FROM ui_events WHERE ts>=? AND ts<? AND type="slow" '
                                                     'GROUP BY name', prev0, since)}
    out.append('- 慢接口 Top（超过 2 秒）：' + ('；'.join(
        f'{x["name"]} {_cmp(x["n"], slow_prev.get(x["name"], 0), unit="次")}，平均 {x["avg"] / 1000:.1f} 秒，最慢 {x["mx"] / 1000:.1f} 秒'
        for x in slow) or '无'))
    rep = rows(conn, 'SELECT name, COUNT(*) n, MAX(value) mx FROM ui_events WHERE ts>=? AND type="repeat" GROUP BY name '
                     'ORDER BY n DESC LIMIT 8', since)
    out.append('- 短时间重复点同一处（可能没反应或不确定）：' + ('，'.join(f'{x["name"]} ×{x["n"]}（最多连点 {x["mx"]:.0f} 下）' for x in rep) or '无'))
    sv = [x['value'] for x in rows(conn, 'SELECT value FROM ui_events WHERE ts>=? AND type="search"', since)]
    out.append('- 找东西（搜索框到点开结果）：' + (f'{len(sv)} 次，中位 {statistics.median(sv):.0f} 秒，最长 {max(sv):.0f} 秒' if sv else '无'))
    return '\n'.join(out)


# ---------- 远程网关 ----------

def remote_home():
    return Path(os.environ.get('MASHU_REMOTE_HOME') or Path.home() / '.mashu-remote')


def fetch_gateway_stats(since, opener=None):
    """用本机设备密钥向网关取汇总数字（只读，不含正文）。本机没接入网关抛 LookupError；网关没部署新版本 / 不可达抛 OSError。"""
    f = remote_home() / 'device.json'
    if not f.exists():
        raise LookupError('本机没有接入远程网关')
    dev = json.loads(f.read_text())
    url = f'{str(dev["gateway"]).rstrip("/")}/device/stats?since={int(since)}'
    req = urllib.request.Request(url, headers={'Authorization': f'Bearer {dev["key"]}', 'User-Agent': 'mashu-selfiter'})
    try:
        with (opener or urllib.request.urlopen)(req, timeout=float(cfg('selfiter_gateway_timeout') or 5)) as r:
            return json.loads(r.read())
    except urllib.error.HTTPError as exc:
        raise OSError(f'网关返回 {exc.code}（可能还没部署带统计接口的版本）')
    except ValueError as exc:
        raise OSError(f'网关返回的不是 JSON：{exc}')


def connector_status():
    f = remote_home() / 'status.json'
    try:
        return json.loads(f.read_text())
    except (OSError, ValueError):
        return None


def sec_gateway(conn, since, fetch=None):
    title = '远程网关（只取汇总数字，不取正文）'
    try:
        st = (fetch or fetch_gateway_stats)(since)
    except LookupError as exc:
        return f'## {title}\n- 无数据：{exc}'
    except OSError as exc:
        return f'## {title}\n- 无数据：{exc}'
    if not isinstance(st, dict):
        return f'## {title}\n- 无数据：网关返回格式不对'
    g = lambda k: int(st.get(k) or 0)  # noqa: E731
    out = [f'## {title}',
           f'- 登录：失败 {g("login_fail")}（两步验证失败 {g("login_totp_fail")}），被锁定 {g("login_locked")}；'
           f'设备连接失败 {g("device_connect_fail")}；代理被拒 {g("proxy_denied")}、被拦 {g("proxy_blocked")}、打开被拒 {g("open_denied")}']
    d = st.get('device') or {}
    if d:
        out.append(f'- 本机设备「{d.get("name", "")}」：窗口内上线 {d.get("online_events", 0)} 次、下线 {d.get("offline_events", 0)} 次'
                   f'（下线多说明隧道不稳）')
    if st.get('devices_total'):
        out.append(f'- 设备在线 {st.get("devices_online_now", 0)}/{st["devices_total"]}')
    cs = connector_status()
    if cs:
        out.append(f'- 本机隧道：{"已连接" if cs.get("connected") else "断开中"}，进程启动以来重连 {cs.get("reconnects", 0)} 次'
                   + (f'；最近错误：{_short(cs.get("last_error"), 80)}' if cs.get('last_error') else ''))
    mb = st.get('mailbox')
    if isinstance(mb, dict):
        out.append(f'- 邮箱：排队 {mb.get("queued", 0)}，过期 {mb.get("expired", 0)}')
    top = st.get('denied_top') or []
    out.append('- 审计里的拒绝类动作 Top：' + ('，'.join(f'{a} {n}' for a, n in top[:6]) if top else '无'))
    ui = st.get('ui') or {}
    if ui:
        out.append('- 网关页面操作：' + '，'.join(f'{k} {v}' for k, v in sorted(ui.items(), key=lambda kv: -kv[1])[:8]))
    return '\n'.join(out)


# ---------- agent team 指标 ----------

def _per_film(conn, sql, *args):
    return {r['film_id']: r['n'] for r in rows(conn, sql, *args) if r['film_id']}


def team_stats(conn, t0, t1):
    """[t0, t1) 内每个项目的 agent team 指标，外加 '*' 合计。"""
    i0, i1 = _iso(t0), _iso(t1)
    films = [f['id'] for f in studio.films(conn)]
    m = {}
    ev = lambda kind: _per_film(conn, 'SELECT film_id, COUNT(*) n FROM events WHERE kind=? AND ts>=? AND ts<? GROUP BY film_id', kind, t0, t1)  # noqa: E731
    m['returned'] = ev('archive-wake')           # post-done-followup 是每次巡检的状态判定，会重复记，不算
    m['returned_un'] = _per_film(conn, 'SELECT film_id, COUNT(*) n FROM audit WHERE action="unarchive" AND ts>=? AND ts<? GROUP BY film_id', i0, i1)
    unl = ev('unlanded-done')
    for kind in ('done-land-fail', 'archive-skip-unlanded'):
        for k, v in ev(kind).items():
            unl[k] = unl.get(k, 0) + v
    m['unlanded'] = unl
    m['review_bounced'] = ev('close-review-bounced')
    m['review_ok'] = ev('close-review-approved')
    m['card_notify'] = ev('card-stale-notify')
    m['card_merged'] = ev('card-merged')
    m['card_quiet'] = ev('card-quiet')
    m['sessions'] = _per_film(conn, 'SELECT film_id, COUNT(*) n FROM cameras WHERE role="crew" AND started_at>=? AND started_at<? GROUP BY film_id', t0, t1)
    m['features'] = _per_film(conn, 'SELECT film_id, COUNT(DISTINCT seq_key) n FROM cameras WHERE role="crew" AND started_at>=? AND started_at<? '
                                    'GROUP BY film_id', t0, t1)
    m['msgs'] = _per_film(conn, 'SELECT film_id, COUNT(*) n FROM messages WHERE sender IN ("crew","producer") AND kind IN ("forward","note") '
                                'AND ts>=? AND ts<? GROUP BY film_id', i0, i1)
    m['user_cards'] = _per_film(conn, 'SELECT film_id, COUNT(*) n FROM reports WHERE created_at>=? AND created_at<? AND '
                                      '(holder="executive" OR route LIKE \'%"level": "executive"%\') GROUP BY film_id', t0, t1)
    m['cards_all'] = _per_film(conn, 'SELECT film_id, COUNT(*) n FROM reports WHERE created_at>=? AND created_at<? GROUP BY film_id', t0, t1)
    lead_done, lead_land, done_n = {}, {}, {}
    for r in rows(conn, 'SELECT film_id, seq_key, MIN(created_at) ts FROM reports WHERE kind="sequence-done" AND created_at>=? AND created_at<? '
                        'GROUP BY film_id, seq_key', t0, t1):
        k = one(conn, 'SELECT ts FROM audit WHERE action="kickoff" AND film_id=? AND seq_key=? ORDER BY id LIMIT 1', r['film_id'], r['seq_key'])
        start = _epoch(k['ts']) if k else None
        if start is None:
            c = one(conn, 'SELECT MIN(started_at) s FROM cameras WHERE role="crew" AND film_id=? AND seq_key=? AND started_at>0', r['film_id'], r['seq_key'])
            start = (c or {}).get('s')
        done_n[r['film_id']] = done_n.get(r['film_id'], 0) + 1
        if start and r['ts'] > start:
            lead_done.setdefault(r['film_id'], []).append(r['ts'] - start)
            land = one(conn, 'SELECT MIN(ts) t FROM events WHERE kind="done-land" AND film_id=? AND seq_key=? AND ts>=?', r['film_id'], r['seq_key'], start)
            if land and land['t']:
                lead_land.setdefault(r['film_id'], []).append(land['t'] - start)
    m['done'], m['lead_done'], m['lead_land'] = done_n, lead_done, lead_land
    board = _board_counts(conn, t0, t1)
    out = {}
    for fid in films:
        g = lambda k: m[k].get(fid, 0)  # noqa: E731
        ld, ll = lead_done.get(fid, []), lead_land.get(fid, [])
        out[fid] = dict(done=g('done'), lead_done=statistics.median(ld) if ld else None, lead_land=statistics.median(ll) if ll else None,
                        landed=len(ll), sessions=g('sessions'), features=g('features'), returned=g('returned') + g('returned_un'),
                        msgs=g('msgs') + board.get(fid, 0), unlanded=g('unlanded'), review_bounced=g('review_bounced'),
                        review_ok=g('review_ok'), user_cards=g('user_cards'), cards_all=g('cards_all'), card_notify=g('card_notify'),
                        card_merged=g('card_merged'), card_quiet=g('card_quiet'))
    return out


def _board_counts(conn, t0, t1):
    """协作板消息数（不含调度器自动贴的）。"""
    out = {}
    for f in studio.films(conn):
        p = Path(f['path']) / '.mashu' / 'board.jsonl'
        try:
            n = 0
            with p.open('rb') as fh:
                fh.seek(max(0, p.stat().st_size - 400_000))        # 只看尾部，够一周用，不读全文件
                for line in fh.read().decode('utf-8', 'ignore').splitlines()[1:]:
                    try:
                        d = json.loads(line)
                    except ValueError:
                        continue
                    ts = _epoch(d.get('ts'))
                    if ts and t0 <= ts < t1 and d.get('author') != '调度器':
                        n += 1
            out[f['id']] = n
        except OSError:
            continue
    return out


def sec_agent_team(conn, since):
    now = time.time()
    week = 7 * 86400
    cur, prev = team_stats(conn, now - week, now), team_stats(conn, now - 2 * week, now - week)
    out = ['## agent team 指标（近 7 天，括号里是再往前 7 天；⚠变差 = 往坏的方向变了 25% 以上）']
    tot = {k: 0 for k in ('done', 'sessions', 'features', 'returned', 'msgs', 'unlanded', 'review_bounced', 'user_cards', 'cards_all')}
    ptot = dict(tot)
    for fid in cur:
        c, p = cur[fid], prev[fid]
        if not any(c[k] for k in ('done', 'sessions', 'msgs', 'returned', 'unlanded', 'user_cards', 'cards_all')):
            continue
        for k in tot:
            tot[k] += c[k]
            ptot[k] += p[k]
        line = [f'- 项目 {fid}：完成 {c["done"]} 个功能（上期 {p["done"]}）']
        if c['lead_done'] is not None:
            line.append(f'开工→完成中位 {_hours(c["lead_done"])}' + (f'（上期 {_hours(p["lead_done"])}）' if p['lead_done'] else ''))
        if c['lead_land'] is not None:
            line.append(f'开工→合回 main 中位 {_hours(c["lead_land"])}（{c["landed"]} 个有合回记录）')
        line.append(f'会话 {c["sessions"]} 个/{c["features"]} 个功能（每功能 {c["sessions"] / c["features"]:.1f} 个）' if c['features'] else f'会话 {c["sessions"]} 个')
        line.append(f'返工（完成 / 归档后又被唤起）{_cmp(c["returned"], p["returned"])}')
        line.append(f'标完成未合回 {_cmp(c["unlanded"], p["unlanded"])}')
        line.append(f'跨会话消息 {c["msgs"]} 条' + (f'（每功能 {c["msgs"] / c["features"]:.1f} 条）' if c['features'] else ''))
        line.append(f'独立评审退回 {c["review_bounced"]}/通过 {c["review_ok"]}')
        line.append(f'卡：全部 {c["cards_all"]}，到用户手上 {_cmp(c["user_cards"], p["user_cards"])}，过期提醒 {c["card_notify"]}，合并 {c["card_merged"]}，静默 {c["card_quiet"]}')
        out.append('；'.join(line))
    if len(out) == 1:
        out.append('- 近 7 天没有 agent 活动')
    else:
        out.append(f'- 合计：完成 {tot["done"]} 个（上期 {ptot["done"]}），返工 {_cmp(tot["returned"], ptot["returned"])}，'
                   f'标完成未合回 {_cmp(tot["unlanded"], ptot["unlanded"])}，到用户手上的卡 {_cmp(tot["user_cards"], ptot["user_cards"])}')
        out.append('- 口径：返工 = 归档 / 已完成后又被唤起（archive-wake 事件 + 取消归档）；未合回 = unlanded-done / done-land-fail / archive-skip-unlanded 事件；'
                   '到用户手上的卡 = 持有人是用户或用户处理过的上报。各角色常驻上下文见「上下文预算」一节（mashu context）')
    return '\n'.join(out)


# ---------- 用户纠正 ----------

def _norm(text):
    return re.sub(r'[\s，。,.！!？?、：:；;（）()「」\"\']+', '', text or '')


def _similar(a, b):
    a, b = _norm(a), _norm(b)
    if len(a) < 6 or len(b) < 6:
        return 0.0
    return difflib.SequenceMatcher(None, a, b).ratio()


def sec_user_corrections(conn, since_iso):
    words = [w for w in (cfg('selfiter_correction_words') or []) if isinstance(w, str) and w]
    since = _epoch(since_iso) or time.time() - 86400
    out = ['## 用户纠正与反馈（用户原话里的纠正、驳回、推翻、重复说）']
    msgs = rows(conn, 'SELECT id, ts, channel, film_id, seq_key, camera_name, kind, text FROM messages WHERE sender="executive" '
                      'AND kind IN ("chat","answer") AND ts>? ORDER BY id', since_iso)
    hit = []
    for x in msgs:
        t = x['text'] or ''
        w = next((w for w in words if w in t), None)
        if w:
            hit.append((x, w))
    out.append(f'- 带纠正口吻的原话（{len(hit)} 条，词表 selfiter_correction_words 可配）：' + ('' if hit else '无'))
    out += [f'  - [{x["ts"][5:16]} {x["channel"]}{"/" + x["seq_key"] if x["seq_key"] else ""}] 「{w}」{_short(x["text"], 160)}' for x, w in hit[-12:]]
    bounced = rows(conn, 'SELECT id, film_id, seq_key, answer FROM reports WHERE answered_by IS NOT NULL AND closed_at>=? AND '
                         '(answer LIKE "%还要改%" OR answer LIKE "%驳回%" OR answer LIKE "%不通过%") ORDER BY id DESC LIMIT 10', since)
    out.append(f'- 选「还要改」/ 驳回的卡（{len(bounced)} 张）：' + ('' if bounced else '无'))
    out += [f'  - #{x["id"]} {x["film_id"] or ""}/{x["seq_key"] or ""}：{_short(x["answer"], 160)}' for x in bounced]
    over = rows(conn, 'SELECT id, actor_name, film_id, seq_key, summary, review_note FROM decisions WHERE status="已推翻" AND '
                      'IFNULL(reviewed_at,"")>? ORDER BY id DESC LIMIT 8', since_iso)
    out.append(f'- 用户推翻的主脑 / 子脑代答（{len(over)} 条）：' + ('' if over else '无'))
    out += [f'  - #{x["id"]} {x["actor_name"]} {x["film_id"] or ""}/{x["seq_key"] or ""}：{_short(x["summary"], 100)}'
            + (f'（用户：{_short(x["review_note"], 100)}）' if x['review_note'] else '') for x in over]
    twice = []
    chat = [x for x in msgs if x['kind'] == 'chat'][-200:]
    for i, a in enumerate(chat):
        ta = _epoch(a['ts'])
        for b in chat[i + 1:i + 8]:
            tb = _epoch(b['ts'])
            if a['channel'] == b['channel'] and ta and tb and tb - ta < 6 * 3600 and _similar(a['text'], b['text']) >= 0.6:
                twice.append((a, b))
                break
    out.append(f'- 同一件事说了第二遍（{len(twice)} 处，6 小时内、同一频道、文字相似度 ≥ 0.6）：' + ('' if twice else '无'))
    out += [f'  - [{a["ts"][5:16]} → {b["ts"][11:16]} {a["channel"]}] {_short(a["text"], 100)}' for a, b in twice[-8:]]
    return '\n'.join(out)


# ---------- bot 提建议（mashu self-iterate propose） ----------

PROPOSE_MAX_PER_DAY = 3           # 同一个 scope 每天最多提几条
PROPOSE_AREAS = ('prompt', 'memory', 'workflow', 'rules', 'harness', 'other')


def default_scope(cam):
    """bot（子脑 producer）在自己项目里提建议时的默认 scope：bot:<项目 id>；其余角色必须自己写 --scope。"""
    if cam and cam.get('role') == 'producer' and cam.get('film_id'):
        return f'bot:{cam["film_id"]}'
    return ''


def propose(conn, cam, scope, title, evidence, change, area='other', priority='', signal=None):
    """写一条 bot 提的改进建议到 self_iterate_items（source=bot:<scope>，待定）。返回新条目。
    挂在今天（没有就取最近一次）成功的日报上，网页「自迭代」页才看得到；还没有任何日报时 run_id 为空，mashu self-iterate list 能看到。"""
    selfiter = __import__('selfiter')
    selfiter.ensure_tables(conn)
    scope = (scope or default_scope(cam) or '').strip()
    if not scope:
        raise ValueError('要带 --scope（bot:<项目>/<bot>，或「麻薯」表示涉及麻薯本身）')
    title, evidence, change = (str(x or '').strip() for x in (title, evidence, change))
    if not title or not evidence or not change:
        raise ValueError('--title、--evidence（证据：编号 / 日期 / 原话）、--change（改哪里、怎么改）都要写；没有证据的建议不提')
    area = area or 'other'
    if area not in PROPOSE_AREAS:
        raise ValueError(f'--area 只能是 {" / ".join(PROPOSE_AREAS)}')
    sig = selfiter.parse_signal(signal) if signal is not None else None
    sig_json = json.dumps(sig, ensure_ascii=False) if sig else ''
    have = {r[1] for r in conn.execute('PRAGMA table_info(self_iterate_items)')}
    if 'scope' not in have:
        conn.execute('ALTER TABLE self_iterate_items ADD COLUMN scope TEXT')
    day = studio.today()
    n = one(conn, 'SELECT COUNT(*) n FROM self_iterate_items WHERE day=? AND source=?', day, f'bot:{scope}')['n']
    if n >= PROPOSE_MAX_PER_DAY:
        raise ValueError(f'{scope} 今天已经提了 {n} 条，每天最多 {PROPOSE_MAX_PER_DAY} 条；挑最有证据的')
    dup = one(conn, 'SELECT id FROM self_iterate_items WHERE title=? AND status="待定" AND source LIKE "bot:%"', title)
    if dup:
        raise ValueError(f'已经有一条待定的同标题建议 #{dup["id"]}，不重复提')
    run = (one(conn, 'SELECT id FROM self_iterate_runs WHERE day=? AND status="ok" AND trigger!="incident" ORDER BY id DESC LIMIT 1', day)
           or one(conn, 'SELECT id FROM self_iterate_runs WHERE status="ok" AND trigger!="incident" ORDER BY id DESC LIMIT 1'))
    cur = conn.execute('INSERT INTO self_iterate_items(run_id, day, section, area, target, title, evidence, change, priority, '
                       'signal, source, scope) VALUES(?,?,?,?,?,?,?,?,?,?,?,?)',
                       (run['id'] if run else None, day, 'suggestion', area, scope, title[:200], evidence[:1500], change[:1500],
                        priority or '', sig_json, f'bot:{scope}', scope))
    conn.commit()
    who = studio.actor_label(cam)
    studio.audit(conn, who, 'self-iterate-propose', detail=f'#{cur.lastrowid} [{scope}] {title[:120]}')
    return one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', cur.lastrowid)


# ---------- 接口 ----------

def sections(conn, since, since_iso):
    """自迭代素材的覆盖面各节：[(优先级, 文字, 最大字数)]。优先级沿用 collect_material：用户原话与操作 1，异常 2~3，其余 5。"""
    return [(1, _guard('用户纠正与反馈', sec_user_corrections, conn, since_iso), 5000),
            (2, _guard('网页使用', sec_web_usage, conn, since), 4000),
            (3, _guard('agent team 指标', sec_agent_team, conn, since), 5000),
            (3, _guard('远程网关', sec_gateway, conn, since), 2500)]
