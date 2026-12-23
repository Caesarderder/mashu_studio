"""每日自迭代：调度器每天用便宜模型跑一次 claude -p，复盘最近 24 小时，产出改进建议，由主脑决定采纳哪些。

不建 tmux 会话、不占并发槽：tick 在网页服务进程里开后台线程跑；`mashu self-iterate run` 同步跑。
studio.py 只有入口（tick 钩子、CLI、简报一行、status_data 字段），逻辑都在这里。
"""
import datetime
import hashlib
import json
import os
from pathlib import Path
import re
import signal
import sqlite3
import subprocess
import threading
import time
import traceback

import selfiter_metrics as metrics
import studio
from studio import cfg, one, rows

for _k, _v in dict(self_iterate_enabled=True, self_iterate_time='03:00', self_iterate_model='claude-sonnet-5-5',
                   self_iterate_hours=24, self_iterate_max_chars=80000, self_iterate_budget_usd=1.0,
                   self_iterate_timeout_minutes=15, self_iterate_incident_enabled=True,
                   self_iterate_incident_max_per_day=4, self_iterate_incident_max_chars=40000,
                   # #55 闭环：验效基线 / 样本门槛 / 提示词类生效宽限；独立复核；每周一张多题卡；减法与规则台账；回归场景
                   self_iterate_baseline_days=7, self_iterate_min_sample=3, self_iterate_prompt_grace_hours=12,
                   self_iterate_review_enabled=True, self_iterate_review_budget_usd=0.3, self_iterate_review_daily_usd=1.0,
                   self_iterate_weekly_enabled=True, self_iterate_weekly_day='mon', self_iterate_weekly_time='09:00',
                   self_iterate_weekly_max_questions=4, self_iterate_subtraction_max=3, self_iterate_rule_stale_days=30,
                   self_iterate_regress_enabled=True, self_iterate_regress_times=3).items():
    studio.DEFAULTS.setdefault(_k, _v)

TABLES = """
CREATE TABLE IF NOT EXISTS self_iterate_runs(
  id INTEGER PRIMARY KEY AUTOINCREMENT, day TEXT, trigger TEXT, status TEXT, started_at REAL, ended_at REAL, pid INTEGER,
  model TEXT, input_chars INTEGER, tokens_in INTEGER, tokens_out INTEGER, cache_read INTEGER, cache_write INTEGER, cost REAL,
  error TEXT, archive TEXT, report TEXT);
CREATE TABLE IF NOT EXISTS self_iterate_items(
  id INTEGER PRIMARY KEY AUTOINCREMENT, run_id INTEGER, day TEXT, section TEXT, area TEXT, target TEXT, title TEXT,
  evidence TEXT, change TEXT, priority TEXT, status TEXT DEFAULT '待定', note TEXT, decided_by TEXT, decided_at TEXT);
CREATE TABLE IF NOT EXISTS self_iterate_incidents(
  id INTEGER PRIMARY KEY AUTOINCREMENT, key TEXT, kind TEXT, title TEXT, detail TEXT, ts REAL, status TEXT DEFAULT 'pending',
  run_id INTEGER);
"""
# signal：怎么看出这条改动生效了（JSON：kind/query/expect）；source：日报 / 事故 / 验效（自动补的复发条目）；superseded_by：被哪条新条目接替
# #55 闭环：route 分流（主脑 / 用户）、scope 范围、feature / commit_sha 落实挂号、landed_* 上线时间、guard 守护、
# recur_count 复发次数、review 独立复核结论、card_id 周卡
ITEM_COLUMNS = (('signal', 'TEXT'), ('source', 'TEXT'), ('superseded_by', 'INTEGER'),
                ('route', 'TEXT'), ('scope', 'TEXT'), ('feature', 'TEXT'), ('commit_sha', 'TEXT'), ('landed_at', 'REAL'),
                ('landed_sha', 'TEXT'), ('guard', 'TEXT'), ('guard_note', 'TEXT'), ('guard_state', 'TEXT'),
                ('recur_count', 'INTEGER'), ('review', 'TEXT'), ('card_id', 'INTEGER'))
SECTIONS = {'suggestion': '改进建议', 'memory': '记忆候选', 'workflow': '固定工作流候选'}
AREAS = ('prompt', 'memory', 'workflow', 'rules', 'harness')
# 已覆盖：别的改动已经解决了；过时：情况变了，问题不再成立。和「不采纳」分开，采纳率才看得准
STATUS_OF = {'adopt': '采纳', 'reject': '不采纳', 'cover': '已覆盖', 'outdated': '过时', 'reset': '待定'}
THREADS = []                      # tick 启动的后台线程（测试里 join）


def migrate_known_items(conn):
    """安全迁移历史已知条目：#28/#45/#60 信号改读 {{default_session_budget}}（#77）；#40/#61 关联 superseded_by=#47（#79）。
    仅按精确内容匹配，不影响单测临时库。"""
    changed = False
    old_tok = "json_extract(detail,'$.tokens')>30000000"
    new_tok = "json_extract(detail,'$.tokens')>{{default_session_budget}}"
    for iid in (28, 45, 60):
        r = one(conn, 'SELECT id, title, signal FROM self_iterate_items WHERE id=?', iid)
        if r and r.get('signal') and old_tok in r['signal'] and any(k in (r['title'] or '') for k in ('预算', 'token', '余额')):
            conn.execute('UPDATE self_iterate_items SET signal=? WHERE id=?', (r['signal'].replace(old_tok, new_tok), iid))
            changed = True
    r47 = one(conn, 'SELECT id, title FROM self_iterate_items WHERE id=47')
    if r47 and '2FA' in (r47['title'] or ''):
        for iid in (40, 61):
            r = one(conn, 'SELECT id, title, superseded_by FROM self_iterate_items WHERE id=?', iid)
            if r and not r.get('superseded_by') and ('2FA' in (r['title'] or '') or '验证码' in (r['title'] or '')):
                conn.execute('UPDATE self_iterate_items SET superseded_by=47 WHERE id=?', (iid,))
                changed = True
    # 12-02（#114 修补）：#29/#46/#59 的挂久 SQL 原先统计所有 executive 上报，完成通报等告知类也算进来，只统计请示与申请审批（ask/gate/confirm）；
    # #57 的信号「代批」改为 event:card-human-autostop/info（人工卡自动阻塞的次数）
    for iid in (29, 46, 59):
        r = one(conn, 'SELECT id, signal FROM self_iterate_items WHERE id=?', iid)
        sig = (r or {}).get('signal') or ''
        old = "WHERE holder='executive' AND (answered_by"
        if old in sig and "kind IN ('ask'" not in sig:
            conn.execute('UPDATE self_iterate_items SET signal=? WHERE id=?',
                         (sig.replace(old, "WHERE holder='executive' AND kind IN ('ask','gate','confirm') AND (answered_by"), iid))
            changed = True
    r57 = one(conn, 'SELECT id, title, signal FROM self_iterate_items WHERE id=57')
    if r57 and '代批' in (r57.get('signal') or '') and 'card-human-autostop' not in (r57.get('signal') or ''):
        conn.execute('UPDATE self_iterate_items SET signal=? WHERE id=57',
                     (json.dumps(dict(kind='event', query='card-human-autostop/info', expect='下降'), ensure_ascii=False),))
        changed = True
    if changed:
        conn.commit()


def ensure_tables(conn):
    conn.executescript(TABLES)
    have = {r[1] for r in conn.execute('PRAGMA table_info(self_iterate_items)')}
    added = False
    for col, typ in ITEM_COLUMNS:
        if col not in have:
            conn.execute(f'ALTER TABLE self_iterate_items ADD COLUMN {col} {typ}')
            added = True
    if added:
        conn.commit()
    migrate_known_items(conn)
    try:
        import selfiter_loop
        import selfiter_ledger
        conn.executescript(selfiter_ledger.TABLE)
        selfiter_loop.ensure(conn)
    except Exception:
        traceback.print_exc()


def clip(text, n):
    text = text or ''
    if len(text) <= n:
        return text
    note = f'\n（已截断，原 {len(text)} 字）'
    return text[:max(0, n - len(note))] + note


def short(text, n):
    """单行截断：行内用，末尾加…（clip 会另起一行写说明）。"""
    text = (text or '').replace('\n', ' ')
    return text if len(text) <= n else text[:max(0, n - 1)] + '…'


def iso(ts):
    return datetime.datetime.fromtimestamp(ts).astimezone().isoformat(timespec='seconds')


def hm(ts):
    return datetime.datetime.fromtimestamp(ts).strftime('%m-%d %H:%M') if ts else '—'


def run_row(conn, rid):
    return one(conn, 'SELECT * FROM self_iterate_runs WHERE id=?', rid)


# ---------- 调度与占位 ----------

def due_slot(now):
    try:
        hh, mm = (int(x) for x in str(cfg('self_iterate_time')).split(':'))
        return datetime.datetime.combine(now.date(), datetime.time(hh, mm))
    except ValueError:
        return None


def maybe_run(conn):
    """tick 钩子：到点且今天还没有运行记录 → 占位并开后台线程。任何异常都不外抛。"""
    try:
        ensure_tables(conn)
        reap_stale(conn)
        _loop().loop_tick(conn)
        if not cfg('self_iterate_enabled'):
            return None
        since = studio.meta_get(conn, 'self_iterate_since')
        if since is None:
            studio.meta_set(conn, 'self_iterate_since', time.time())
            return None
        now = datetime.datetime.now()
        slot = due_slot(now)
        if slot and now >= slot and slot.timestamp() > float(since):
            try:
                rid = claim_run(conn, 'tick')
            except RuntimeError:
                rid = None
            if rid:
                return start_thread(rid)
        if cfg('self_iterate_incident_enabled'):
            scan_incidents(conn)
            return run_pending_incident(conn)
        return None
    except Exception:
        traceback.print_exc()
        return None


def start_thread(rid, incident_id=None):
    t = threading.Thread(target=execute, args=(rid, incident_id), name=f'selfiter-{rid}', daemon=False)
    THREADS.append(t)
    t.start()
    return t


def claim_run(conn, trigger, force=False):
    """原子地检查并占位，返回 run_id；冲突抛 RuntimeError。"""
    ensure_tables(conn)
    if conn.in_transaction:
        conn.commit()
    conn.execute('BEGIN IMMEDIATE')
    try:
        r = one(conn, 'SELECT * FROM self_iterate_runs WHERE status="running" ORDER BY id DESC LIMIT 1')
        if r:
            raise RuntimeError(f'已有一次自迭代在跑（#{r["id"]}，开始于 {hm(r["started_at"])}）')
        # 事故小复盘不算「今天跑过」，不挡日报
        r = one(conn, 'SELECT * FROM self_iterate_runs WHERE day=? AND trigger!="incident" ORDER BY id DESC LIMIT 1', studio.today())
        if r and not force and trigger != 'incident':
            raise RuntimeError(f'今天已跑过（#{r["id"]} {r["status"]}），重跑加 --force')
        cur = conn.execute('INSERT INTO self_iterate_runs(day, trigger, status, started_at, pid, model) VALUES(?,?,?,?,?,?)',
                           (studio.today(), trigger, 'running', time.time(), os.getpid(), cfg('self_iterate_model')))
        conn.commit()
        return cur.lastrowid
    except BaseException:
        conn.rollback()
        raise


def pid_alive(pid):
    try:
        os.kill(int(pid), 0)
        return True
    except (OSError, TypeError, ValueError):
        return False


def reap_stale(conn):
    """进程没了或超时太久的 running → failed（服务重启时会这样；不通知，避免刷屏）。"""
    limit = (float(cfg('self_iterate_timeout_minutes')) + 5) * 60
    for r in rows(conn, 'SELECT * FROM self_iterate_runs WHERE status="running"'):
        same = r['pid'] == os.getpid()
        if (not same and not pid_alive(r['pid'])) or time.time() - (r['started_at'] or 0) > limit:
            fail(conn, r['id'], '运行中断（进程退出或超时，可能是服务重启）', notify=False)
    for r in rows(conn, 'SELECT i.id FROM self_iterate_incidents i JOIN self_iterate_runs r ON r.id=i.run_id '
                        'WHERE i.status="running" AND r.status!="running"'):
        conn.execute('UPDATE self_iterate_incidents SET status="failed" WHERE id=?', (r['id'],))
        conn.commit()


# ---------- 事故即时小复盘 ----------
# 触发后不等第二天日报：tick 扫一遍近 1 小时，命中的记一条 incident；同一触发 6 小时内只记一次，每天最多跑 N 次。
INCIDENT_DEDUPE_HOURS = 6
INCIDENT_WINDOW_HOURS = 2           # 素材取触发前 2 小时到现在
ERROR_RUN = 5                       # 同一 where 的 error 连续 5 次
RESTART_CLICKS = 3                  # 用户 1 小时内点重启 / 发布 3 次
SCAN_EVERY = 60


def incident_candidates(conn, now):
    """近 1 小时命中的触发 → [(key, kind, title, detail, ts)]。只读，不写库。"""
    hour, hour_iso = now - 3600, iso(now - 3600)
    out = []
    try:
        conn.executescript(studio.EVENTS_SCHEMA)
        errs = rows(conn, 'SELECT * FROM events WHERE level="error" AND ts>? ORDER BY id', hour)
    except Exception:
        errs = []
    run_where, run = None, []
    for e in errs:
        d = json.loads(e['detail'] or '{}')
        where = d.get('where') or e['kind']
        run = run + [(e, d)] if where == run_where else [(e, d)]
        run_where = where
        if len(run) == ERROR_RUN:
            out.append((f'error:{where}', 'error', f'同一处报错连续 {ERROR_RUN} 次：{where}',
                        short(str(d.get('err') or ''), 300), e['ts']))
    try:
        for kind in ('release-fail', 'incident-declared'):
            for e in rows(conn, 'SELECT * FROM events WHERE kind=? AND ts>? ORDER BY id DESC', kind, hour):
                d = json.loads(e['detail'] or '{}')
                if metrics.classify(kind, e['level'], d) != 'fault':
                    continue
                if kind == 'release-fail':
                    out.append((kind, 'release', f'发布后故障：{d.get("code") or ""}',
                                short(str(d.get('err') or ''), 300), e['ts']))
                else:
                    out.append((f'incident:{d.get("where") or kind}', 'incident', '已核实的事故',
                                short(str(d.get('text') or ''), 300), e['ts']))
                break
    except Exception:
        pass
    for a in rows(conn, 'SELECT * FROM audit WHERE action="release-rollback" AND ts>? ORDER BY id', hour_iso)[-1:]:
        out.append(('release-rollback', 'release', '线上快照回滚', short(f'{a["actor"]}：{a["detail"]}', 300), ts_of(a['ts'])))
    # 只数网页点击（#65）：CLI 的发布记会话编号，网页点击的审计带「入口=web」
    clicks = rows(conn, 'SELECT * FROM audit WHERE actor="executive" AND action IN ("restart-server","release") AND ts>? '
                        'AND detail LIKE "入口=web%" ORDER BY id', hour_iso)
    if len(clicks) >= RESTART_CLICKS:
        out.append(('restart-clicks', 'user', f'用户 1 小时内点了 {len(clicks)} 次重启 / 发布',
                    '；'.join(f'{c["ts"][11:16]} {c["action"]} {short(c["detail"], 60)}' for c in clicks[-6:]), ts_of(clicks[-1]['ts'])))
    return out


def scan_incidents(conn, now=None):
    """tick 钩子：近 1 小时命中的触发记成待跑的 incident（去重、限次）。返回新记的条数。"""
    ensure_tables(conn)
    now = now or time.time()
    last = studio.meta_get(conn, 'self_iterate_incident_scan')
    if last and now - float(last) < SCAN_EVERY:
        return 0
    studio.meta_set(conn, 'self_iterate_incident_scan', now)
    n = 0
    for key, kind, title, detail, ts in incident_candidates(conn, now):
        if one(conn, 'SELECT id FROM self_iterate_incidents WHERE key=? AND ts>?', key, now - INCIDENT_DEDUPE_HOURS * 3600):
            continue
        day0 = datetime.datetime.combine(datetime.date.fromtimestamp(now), datetime.time()).timestamp()
        used = one(conn, 'SELECT COUNT(*) n FROM self_iterate_incidents WHERE ts>=? AND status!="capped"', day0)['n']
        status = 'pending' if used < int(cfg('self_iterate_incident_max_per_day')) else 'capped'
        conn.execute('INSERT INTO self_iterate_incidents(key, kind, title, detail, ts, status) VALUES(?,?,?,?,?,?)',
                     (key, kind, title, detail, ts or now, status))
        conn.commit()
        # #101：incident 按 release / restart-clicks / manual / error 区分 where，供各建议分开验效
        inc_where = 'release' if kind == 'release' else ('restart-clicks' if key == 'restart-clicks' else ('manual' if kind == 'decide' else kind))
        studio.log_event(conn, 'incident', level='warn', where=inc_where, key=key, title=title, status=status)
        n += 1
    return n


def run_pending_incident(conn):
    """有待跑的事故且没有别的自迭代在跑 → 占位、开后台线程。"""
    inc = one(conn, 'SELECT * FROM self_iterate_incidents WHERE status="pending" ORDER BY id LIMIT 1')
    if not inc:
        return None
    try:
        rid = claim_run(conn, 'incident')
    except RuntimeError:
        return None                      # 日报或别的复盘在跑，下一拍再来
    conn.execute('UPDATE self_iterate_incidents SET status="running", run_id=? WHERE id=?', (rid, inc['id']))
    conn.commit()
    return start_thread(rid, inc['id'])


def ts_of(v):
    """epoch 数字或 ISO 文本 → epoch；解析不了返回 None。"""
    if v is None:
        return None
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(v)
    except ValueError:
        pass
    try:
        dt = datetime.datetime.fromisoformat(str(v).replace('Z', '+00:00'))
    except ValueError:
        return None
    return (dt if dt.tzinfo else dt.astimezone()).timestamp()


# ---------- 生效信号与自动验效 ----------
# signal = {"kind": event|audit|msg|sql|none, "query": "...", "expect": 降到0|下降|不再出现}
# 简写：「event:launch-fail | 降到0」「event:error@tick | 下降」「audit:restart-server@executive | 下降」「msg:打回了结单请求 | 下降」
#      「sql:SELECT ts FROM events WHERE … | 降到0」（只读，第一列是时间：epoch 或 ISO 文本）；无法量化写「无」
SIGNAL_KINDS = ('event', 'audit', 'msg', 'sql', 'none')
TRENDS = ('降到0', '下降', '不再出现')
SIGNAL_HELP = ('生效信号：event:<kind>[/<level>][@<where>] | audit:<action>[@<actor>] | msg:<关键词> | '
               'sql:SELECT <时间列> FROM …（只读）；后面接「| 降到0 / 下降 / 不再出现」；无法量化写「无」')


def norm_trend(t):
    t = re.sub(r'\s+', '', str(t or ''))
    if t in ('0', '降为0', '降到零', '归零', '为0'):
        return '降到0'
    return t if t in TRENDS else '下降'


def parse_signal(v):
    """dict / JSON 文本 / 简写 → {kind, query, expect}；空返回 None；格式不对抛 ValueError。"""
    if v is None:
        return None
    if isinstance(v, str):
        s = v.strip()
        if not s:
            return None
        if s in ('无', 'none', '-'):
            return dict(kind='none', query='', expect='')
        if s.startswith('{'):
            try:
                v = json.loads(s)
            except ValueError as exc:
                raise ValueError(f'信号 JSON 不合法：{exc}')
        else:
            expect = ''
            head, sep, tail = s.rpartition('|')
            if sep and tail.strip() and re.sub(r'\s+', '', tail) in TRENDS + ('0', '降为0', '归零'):
                s, expect = head.strip(), tail
            kind, sep, query = s.partition(':')
            if not sep:
                raise ValueError(f'信号要以 event: / audit: / msg: / sql: 开头：{v}')
            v = dict(kind=kind.strip().lower(), query=query.strip(), expect=expect)
    if not isinstance(v, dict):
        raise ValueError('信号要是对象或简写文本')
    kind = str(v.get('kind') or '').strip().lower()
    if kind not in SIGNAL_KINDS:
        raise ValueError(f'信号类型 {kind or "（空）"} 不认识，只能是 {" / ".join(SIGNAL_KINDS)}')
    if kind == 'none':
        return dict(kind='none', query='', expect='')
    query = str(v.get('query') or '').strip()
    if not query:
        raise ValueError('信号缺 query')
    if kind == 'sql':
        q = query.rstrip().rstrip(';')
        if ';' in q or not re.match(r'(?is)\s*(select|with)\b', q):
            raise ValueError('sql 信号只能是一条 SELECT')
        query = q
    out = dict(kind=kind, query=query, expect=norm_trend(v.get('expect')))
    for key, allowed in (('exposure', ('sessions', 'releases')), ('category', tuple(metrics.LABELS))):
        if v.get(key):
            if kind != 'event' or v[key] not in allowed:
                raise ValueError(f'{key} 仅用于 event 信号，取值为 {" / ".join(allowed)}')
            out[key] = v[key]
    if kind == 'event' and isinstance(v.get('project'), str) and v['project'].strip():
        out['project'] = v['project'].strip()
    return out


def signal_text(sig):
    if not sig:
        return '（无）'
    if sig['kind'] == 'none':
        return '无法量化'
    label = f'{sig["kind"]}:{sig["query"]} | {sig["expect"]}'
    options = [sig[k] for k in ('project', 'category', 'exposure') if sig.get(k)]
    return f'{label}（{" / ".join(options)}）' if options else label


def load_signal(raw):
    try:
        return parse_signal(raw)
    except ValueError:
        return None


_ARCHIVE_BATCH_RE = re.compile(r'批次=(\S+)')
_ARCHIVE_SRC_RE = re.compile(r'来源=(auto|bulk|single)')


def _expand_signal_query(q):
    """信号 SQL 里的动态配置占位符（如 {{default_session_budget}}）按当前配置展开（#77）。"""
    if '{{default_session_budget}}' in q:
        q = q.replace('{{default_session_budget}}', str(int(cfg('default_session_budget') or 80_000_000)))
    return q


def signal_sql(sig):
    k, q = sig['kind'], sig['query']
    if k == 'event':
        name, _, where = q.partition('@')
        kind, _, level = name.partition('/')
        sql, a = 'SELECT ts FROM events WHERE kind=?', [kind.strip()]
        if level.strip():
            sql, a = sql + ' AND level=?', a + [level.strip()]
        if where.strip():
            sql, a = sql + " AND json_valid(detail) AND COALESCE(json_extract(detail, '$.where'), json_extract(detail, '$.source')) LIKE ?", a + [f'%{where.strip()}%']
        return sql, a
    if k == 'audit':
        action, _, actor = q.partition('@')
        sql, a = 'SELECT ts, detail FROM audit WHERE action=?', [action.strip()]
        if actor.strip():
            sql, a = sql + ' AND actor=?', a + [actor.strip()]
        return sql, a
    if k == 'msg':      # 同一条通知会 cc 到几个频道，按发送者 + 原文去重；自迭代自己的通知不算
        return ("SELECT MIN(ts) FROM messages WHERE text LIKE ? AND text NOT LIKE '%自迭代%' GROUP BY sender, text", [f'%{q}%'])
    return _expand_signal_query(q), []


def signal_times(conn, sig, new_after=None):
    """信号命中的时间点（epoch）。sql 用只读连接跑，写不了库。查询出错抛 ValueError。
    audit:archive 按批次号去重（一键批量归档按 1 次用户操作计，#80）。
    new_after（#55）：只改了提示词的条目只数落实之后新启动的会话——event 信号里 new_after 之后的命中，只留会话启动时间 >= new_after 的。"""
    sql, a = signal_sql(sig)
    if new_after is not None and sig['kind'] == 'event':
        sql += ' AND (ts < ? OR camera_id IS NULL OR camera_id IN (SELECT id FROM cameras WHERE started_at >= ?))'
        a = list(a) + [new_after, new_after]
    path = studio.HOME / 'studio.db'
    ro = None
    try:
        if sig['kind'] == 'sql':
            ro = sqlite3.connect(f'file:{path}?mode=ro', uri=True, timeout=15)
            ro.execute('PRAGMA query_only=ON')
            got = ro.execute(sql, a).fetchall()
        else:
            got = conn.execute(sql, a).fetchall()
    except Exception as exc:
        raise ValueError(f'信号查询出错：{exc}')
    finally:
        if ro:
            ro.close()
    if sig['kind'] == 'audit' and sig['query'].partition('@')[0].strip() == 'archive':
        batches = {}
        out = []
        for r in got:
            t = ts_of(r[0])
            if t is None:
                continue
            detail = r[1] if len(r) > 1 else ''
            m = _ARCHIVE_BATCH_RE.search(detail or '')
            if m:
                bid = m.group(1)
                if bid not in batches or t < batches[bid]:
                    batches[bid] = t
            else:
                out.append(t)
        return sorted(out + list(batches.values()))
    return sorted(t for t in (ts_of(r[0]) for r in got) if t is not None)


def signal_problems(conn, sig):
    """采纳时校验信号（#55）→ (错误, 警告)。错误：拿自迭代机制自己发的事件当信号（自己给自己判分）。警告：近 30 天从没命中过。"""
    import selfiter_loop as L
    errs, warns = [], []
    k, q = sig['kind'], sig['query']
    if k == 'event':
        name = q.partition('@')[0].partition('/')[0].strip()
        if name in L.SELF_EVENTS:
            errs.append(f'事件 {name} 是自迭代机制自己发出的，不能当生效信号；换一个反映问题本身的事件 / 审计 / 消息')
    elif k == 'audit' and q.partition('@')[0].strip().startswith(L.SELF_AUDIT_PREFIX):
        errs.append('self-iterate-* 审计是自迭代自己写的，不能当生效信号')
    elif k == 'msg' and '自迭代' in q:
        errs.append('含「自迭代」的消息是机制自己发的，不能当生效信号')
    elif k == 'sql' and re.search(r'self_iterate|selfiter', q):
        errs.append('sql 信号不能查自迭代自己的表')
    if not errs and k != 'none':
        try:
            ts = signal_times(conn, sig)
            if not [t for t in ts if t >= time.time() - 30 * 86400]:
                warns.append('这个信号近 30 天一次都没命中过：验效会判「看不出」。确认事件名 / 动作名没拼错，或换一个有数据的信号')
        except ValueError as exc:
            errs.append(f'信号查不了：{exc}')
    suggestion = metrics.advice(sig)
    if suggestion:
        warns.append(suggestion)
    return errs, warns


def evaluate_signal(conn, sig, decided_ts, now=None, before_days=None, new_sessions_only=False, project=None):
    """落实前 N 天（默认 7，配置 self_iterate_baseline_days）vs 落实后到现在：次数、日均、每日计数、判定。
    样本门槛（#55）：落实前后都不足 min_sample（默认 3）次判「看不出」；「降到 0」类落实后 1 次、7 天内只算「观察」，≥2 次才判复发。
    new_sessions_only：只改了提示词 / 规则的，event 信号只数新启动的会话，其余信号落实后留 grace 小时让旧会话退场。"""
    now = now or time.time()
    before_days = float(before_days or cfg('self_iterate_baseline_days') or 7)
    min_n = int(cfg('self_iterate_min_sample') or 3)
    start = decided_ts - before_days * 86400
    skip = decided_ts + (float(cfg('self_iterate_prompt_grace_hours') or 0) * 3600 if new_sessions_only and sig['kind'] != 'event' else 0)
    name = sig['query'].partition('@')[0].partition('/')[0].strip()
    suggestion = metrics.advice(sig)
    category = sig.get('category', 'fault')
    project = sig.get('project') or project
    classified = sig['kind'] == 'event' and (name in (
        metrics.SESSION_SIGNALS | metrics.PROTECTIONS | metrics.REMINDERS | {'release-fail'})
        or sig.get('exposure') or sig.get('category') or project)
    counts = {}
    if classified:
        sql, args = signal_sql(sig)
        if new_sessions_only:
            sql += ' AND (ts < ? OR camera_id IS NULL OR camera_id IN (SELECT id FROM cameras WHERE started_at >= ?))'
            args += [decided_ts, decided_ts]
        ts, counts = metrics.select_events(metrics.event_details(conn, sql, args, start, now), project, category)
    else:
        ts = [t for t in signal_times(conn, sig, new_after=decided_ts if new_sessions_only else None) if start <= t <= now]
    before = [t for t in ts if t < decided_ts]
    after = [t for t in ts if t >= skip]
    after_days = max(0.0, (now - skip) / 86400)
    rb, ra = len(before) / before_days, (len(after) / after_days if after_days else 0.0)
    daily = {}
    for t in ts:
        if decided_ts <= t < skip:
            continue
        d = datetime.date.fromtimestamp(t).isoformat()
        daily.setdefault(d, [0, 0])[0 if t < decided_ts else 1] += 1
    note = ''
    if after_days < 0.5:
        verdict = '待观察'
    elif sig['expect'] in ('降到0', '不再出现'):
        if not after:
            verdict = '生效' if len(before) >= min_n else '看不出'
            if verdict == '看不出':
                note = f'落实前只有 {len(before)} 次（不足 {min_n}），说明不了降到 0'
        elif len(after) == 1 and after_days <= 7:
            verdict, note = '待观察', '落实后出现 1 次，先只记观察（≥2 次才判复发）'
        else:
            verdict = '复发'
    elif len(before) < min_n and len(after) < min_n:
        verdict, note = '看不出', f'落实前后都不足 {min_n} 次（{len(before)} / {len(after)}），样本太少'
    elif len(before) < min_n:
        verdict = '复发'
    else:
        verdict = '生效' if ra <= rb * 0.5 else '未见效'
    out = dict(before=len(before), after=len(after), before_days=before_days, after_days=round(after_days, 1),
               rate_before=round(rb, 2), rate_after=round(ra, 2), daily=daily, verdict=verdict, note=note)
    if classified:
        out['category_counts'] = counts
        out['category_text'] = ' · '.join(f'{label} {counts.get(key, 0)}' for key, label in metrics.LABELS.items())
        out.update(metrics.compare(conn, sig, ts, start, decided_ts, skip, now,
                                   min_n=min_n, project=project)
                   or dict(verdict='看不出', note='缺少匹配的业务量分母'))
    broad = name in ('incident-declared', 'release-fail') and '@' not in sig['query'] and not sig.get('category')
    if broad and classified:
        out.update(verdict='看不出', note='信号涵盖不同故障或保护场景，收窄后再判断')
    elif (suggestion and (not classified or not ts)) or category in ('protection', 'reminder', 'unknown'):
        out.update(verdict='看不出', note='信号缺少可归因的故障或漏报证据')
    if suggestion:
        out['suggestion'] = suggestion
    return out


def daily_text(daily, decided_day):
    out = []
    for d in sorted(daily):
        b, a = daily[d]
        out.append(f'{d[5:]} 前{b}/后{a}' if d == decided_day else f'{d[5:]} {b + a}')
    return ' · '.join(out) or '无'


_FEAT_RE = re.compile(r'并进\s*(麻薯|cysj|caesar[-_]?games|caesar)?\s*#(\d+)', re.I)
_FEAT_FILM = {'麻薯': 'mashu', 'cysj': 'cysj', 'caesar': 'caesar-games'}


def pending_feature(conn, note):
    """处理记录写了「并进麻薯 #N」的：返回 {label, done_ts}；功能没做完 done_ts=None。找不到功能返回 None。"""
    m = _FEAT_RE.search(note or '')
    if not m:
        return None
    film_id = _FEAT_FILM.get((m.group(1) or '麻薯').lower().replace('_', '-').split('-')[0], 'mashu')
    seq = studio.one(conn, 'SELECT key FROM sequences WHERE film_id=? AND num=?', film_id, int(m.group(2)))
    f = studio.one(conn, 'SELECT * FROM films WHERE id=?', film_id)
    if not seq or not f:
        return None
    data = studio.seq_state(f, seq['key'])
    done = studio._seq_done_timestamp(data) if studio.seq_done(data) else None
    return dict(label=f'{film_id} #{m.group(2)}', done_ts=done)


def user_active_since(conn, since, now):
    """since 之后用户（executive）有没有发过消息或在网页上做过操作。"""
    for table, col in (('messages', 'sender'), ('audit', 'actor')):
        for r in rows(conn, f"SELECT ts FROM {table} WHERE {col}='executive' ORDER BY id DESC LIMIT 200"):
            t = ts_of(r['ts'])
            if t is not None and since <= t <= now:
                return True
    return False


def _resolve_superseder(conn, item):
    """沿 superseded_by 链路找最终接替条目（带防环）。没有接替返回 None。"""
    seen = {item['id']}
    cur = item
    target = None
    while cur and cur.get('superseded_by'):
        nid = int(cur['superseded_by'])
        if nid in seen:
            break
        seen.add(nid)
        nxt = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', nid)
        if not nxt:
            break
        target = nxt
        cur = nxt
    return target


def _effective_decided(conn, item):
    """计算一条建议的实际生效起点：(decided_ts, decided_at_iso, pending_feature_dict_or_None)。"""
    decided = ts_of(item.get('decided_at'))
    decided_at = item.get('decided_at') or ''
    feat = pending_feature(conn, item.get('note') or '')
    if feat and feat['done_ts'] is None:
        return None, decided_at, feat
    if feat:
        if feat['done_ts'] > (decided or 0):
            decided = feat['done_ts']
            decided_at = iso(decided)
    return decided, decided_at, None


def _unmet(base, verdict, reason, **kw):
    return dict(base, verdict=verdict, reason=reason, **kw)


def effects(conn, now=None, days=14):
    """近 N 天采纳 / 已覆盖的建议逐条验效 → [dict]（复发在前）。没写信号的 verdict=无信号。
    带 superseded_by 的条目从接替条目的落实时间起算（#79）。
    #55：挂了功能号 / 提交号的条目，从「落实时间 landed_at」（已合 main、线上包含、有守护）起算；没落实不判；
    没挂号的新采纳判「待挂号」；闭环上线前就采纳的老条目仍按老办法（note 里的「并进 #N」或决定时间）。"""
    import selfiter_loop as L
    import selfiter_regress
    ensure_tables(conn)
    now = now or time.time()
    L.refresh_landing(conn, now)
    day = (datetime.date.fromtimestamp(now) - datetime.timedelta(days=days)).isoformat()
    out = []
    for x in rows(conn, 'SELECT * FROM self_iterate_items WHERE status IN ("采纳","已覆盖") AND section="suggestion" AND '
                        '(day>=? OR (landed_at IS NOT NULL AND landed_at>=?) OR (landed_at IS NULL AND ((feature IS NOT NULL AND feature!="") '
                        'OR (commit_sha IS NOT NULL AND commit_sha!="")))) ORDER BY id', day, now - days * 86400):
        sig = load_signal(x.get('signal'))
        linked = bool((x.get('feature') or '').strip() or (x.get('commit_sha') or '').strip())
        label = (x.get('feature') or x.get('commit_sha') or '').strip()
        base = dict(id=x['id'], title=x['title'], status=x['status'], decided_at=x.get('decided_at') or '', signal=signal_text(sig),
                    scope=x.get('scope') or '', recur_count=int(x.get('recur_count') or 0))
        if linked:
            if not x.get('landed_at'):
                res = L.landing(conn, x, now)
                out.append(_unmet(base, '待落实', res['reason'], feature=label))
                continue
            decided = float(x['landed_at'])
            base['decided_at'] = iso(decided)
            if L.gate_applies(conn, x) and not L.guard_ok(x):
                need = '守护文件（测试 / hook / lint / 检查脚本）' if L.guard_required(x) == 'file' else '守护（文件，或 --guard-note 写人工确认方法）'
                out.append(_unmet(base, '待守护', f'已上线 {iso(decided)[5:16]}，但还没有{need}：没有守护不算落实，先不验效', feature=label))
                continue
            scene_bad = x.get('guard_state') == '失败' or (selfiter_regress.scene_ok(conn, Path(L.guard_path(x)).name) is False
                                                           if L.guard_path(x).startswith('tests/regressions/') else False)
            if scene_bad:
                out.append(_unmet(base, '复发', f'守护 {x.get("guard")} 现在不通过：问题回来了（守护红）', feature=label,
                                  before=0, after=0, before_days=0, after_days=0, rate_before=0, rate_after=0, daily={}, daily_text=''))
                continue
            new_only = x.get('area') != 'harness'
        else:
            if L.legacy_item(conn, x) or not x.get('decided_at'):
                sup = _resolve_superseder(conn, x)
                eff_item = sup or x
                decided, decided_at, pend = _effective_decided(conn, eff_item)
                base['decided_at'] = decided_at
                if sup:
                    base['superseded_by'] = sup['id']
                if pend:      # 改法并进的功能还没做完：不判生效 / 复发
                    out.append(dict(base, verdict='待落实', feature=pend['label'], reason=f'功能 {pend["label"]} 还没做完'))
                    continue
                new_only = x.get('area') != 'harness'
            else:
                out.append(_unmet(base, '待挂号', '采纳了但没挂功能号或提交号：没人落实就没法验效', feature=''))
                continue
        if not sig or sig['kind'] == 'none' or not (decided if linked else decided):
            out.append(dict(base, verdict='无信号' if not sig else '无法量化'))
            continue
        try:
            scope = x.get('scope') or ''
            project_key = scope.removeprefix('项目:') if scope.startswith('项目:') else (
                scope.removeprefix('bot:').partition('/')[0] if scope.startswith('bot:') else '')
            project = studio.film(conn, project_key) if project_key else None
            ev = evaluate_signal(conn, sig, decided, now, new_sessions_only=new_only,
                                 project=(project or {}).get('id') or project_key or None)
        except ValueError as exc:
            out.append(dict(base, verdict='查询出错', error=str(exc)))
            continue
        if ev['verdict'] in ('生效', '看不出') and not ev['after'] and 'executive' in base['signal'] \
                and not user_active_since(conn, decided, now):
            ev['verdict'] = '看不出'               # 信号靠用户行为，采纳后用户一条消息、一个操作都没有：0 次说明不了什么
        out.append(dict(base, **ev, daily_text=daily_text(ev['daily'], (base['decided_at'] or '')[:10])))
    order = {'复发': 0, '未见效': 1, '查询出错': 2, '生效': 3, '待观察': 4, '待守护': 5, '待落实': 5, '待挂号': 5, '持平': 6, '看不出': 6, '无法量化': 7, '无信号': 8}
    res = sorted(out, key=lambda e: (order.get(e['verdict'], 9), e['id']))
    try:
        studio.meta_set(conn, 'selfiter_effects_last', json.dumps({str(e['id']): e['verdict'] for e in res}))
    except Exception:
        pass
    return res


def effect_line(e):
    sup = f'（由 #{e["superseded_by"]} 接替）' if e.get('superseded_by') else ''
    rc = f'[复发 ×{e["recur_count"]}]' if e.get('recur_count') else ''
    head = f'#{e["id"]} [{e["status"]}]{rc}{sup} {short(e["title"], 80)}'
    if e['verdict'] in ('无信号', '无法量化'):
        return f'- {head} → {e["verdict"]}'
    if e['verdict'] == '待落实':
        return f'- {head} → 待落实（{e.get("reason") or "改法在 " + str(e.get("feature"))}；落实后才开始计数）'
    if e['verdict'] in ('待挂号', '待守护'):
        return f'- {head} → {e["verdict"]}（{e.get("reason")}）'
    if e['verdict'] == '查询出错':
        return f'- {head} · 信号 {e["signal"]} → 查询出错：{short(e.get("error"), 160)}'
    if not e.get('daily_text') and e.get('reason'):
        return f'- {head} → **{e["verdict"]}**（{e["reason"]}）'
    extra = ' · '.join(e[k] for k in ('exposure_text', 'category_text', 'suggestion') if e.get(k))
    cover = '（当时判「已覆盖」，也算复发）' if e['verdict'] in ('复发', '未见效') and e['status'] == '已覆盖' else ''
    return (f'- {head} · 信号 {short(e["signal"], 200)} · 落实 {e["decided_at"][5:16]}：落实前 {e["before_days"]:g} 天 {e["before"]} 次'
            f'（{e["rate_before"]}/天）→ 之后 {e["after_days"]} 天 {e["after"]} 次（{e["rate_after"]}/天）；每日 {e["daily_text"]}'
            f' → **{e["verdict"]}**{cover}' + (f'（{e["note"]}）' if e.get('note') else '') + (f' · {extra}' if extra else ''))


def sec_effects(conn, effs=None):
    effs = effects(conn) if effs is None else effs
    bad = [e for e in effs if e['verdict'] in ('复发', '未见效')]
    nosig = [e for e in effs if e['verdict'] == '无信号']
    out = [f'## 上次采纳的效果（自动验效：近 14 天采纳 / 已覆盖 {len(effs)} 条，复发或未见效 {len(bad)} 条，没写信号 {len(nosig)} 条）',
           '复发 / 未见效的条目系统会直接并回原条目（累加次数、追加证据，不新建）；你要在 recurrence_notes 里写清上次的改法为什么没起作用'
           '（item 写 #编号，why 写原因），判「已覆盖」的复发了同样算。待挂号 / 待落实 / 待守护的还没到验效，不要当生效或复发。']
    out += [effect_line(e) for e in effs if e['verdict'] != '无信号']
    if nosig:
        out.append('- 没写信号、看不出效果：' + '，'.join(f'#{e["id"]}' for e in nosig))
    return '\n'.join(out)


def recurrence_items(conn, run, effs, notes=None):
    """复发 / 未见效（#55）：不新建「复发：」条目，并回原条目——累加 recur_count、追加证据（日期 + 数字）、回到待定、优先级升高、
    标题前缀「复发 ×N」。notes：{条目编号: 模型写的「为什么上次没生效」}。返回被更新的条目编号。"""
    import selfiter_loop as L
    eff_ids = {e['id'] for e in effs}
    made = []
    for e in effs:
        if e['verdict'] not in ('复发', '未见效'):
            continue
        if e.get('superseded_by') and e['superseded_by'] in eff_ids:
            continue
        cur = one(conn, 'SELECT status FROM self_iterate_items WHERE id=?', e['id'])
        if not cur or cur['status'] not in ('采纳', '已覆盖'):
            continue                                       # 已经并回、回到待定的，同一次验效不重复累加
        x = L.absorb_recurrence(conn, e['id'], effect_line(e)[2:], (notes or {}).get(e['id'], ''), run['day'])
        if x:
            made.append(e['id'])
    return made


# ---------- 素材汇总 ----------

def headings(path, limit=40):
    try:
        lines = path.read_text(errors='replace').splitlines()
    except OSError:
        return []
    return [x.strip() for x in lines if re.match(r'#{1,2}\s', x)][:limit]


def failed_lines(f, key, rel):
    try:
        text = (studio.seq_dir(f, key) / rel).read_text(errors='replace')
    except (OSError, TypeError):
        return []
    return [x.strip()[:200] for x in text.splitlines() if re.search(r'ERROR|FAIL', x)][:10]


def sec_sessions(conn, since, since_iso):
    cams = rows(conn, 'SELECT * FROM cameras WHERE started_at>? OR last_active>? ORDER BY id', since, since)
    out = [f'## 1 会话（{len(cams)} 个）']
    for c in cams:
        f = studio.film(conn, c['film_id']) if c['film_id'] else None
        where = (f['title'] if f else c['film_id'] or '全局') + (f' #{studio.seq_num(c["seq_key"])}' if c['seq_key'] else '')
        role = studio.LEVEL_LABEL.get(c['role'], c['role']) + (f'·{c["crew_role"]} 阶段{c["stage_no"]}' if c['crew_role'] else '')
        tokens = sum(c[k] or 0 for k in ('tokens_in', 'tokens_out', 'cache_read', 'cache_write'))
        out.append(f'\n### #{c["id"]}「{c["name"]}」{role} · {where}')
        out.append(f'- 状态：{c["state"]}' + (f'，结束原因 {c["ended_reason"]}' if c['ended_reason'] else '')
                   + (f'，交接原因 {short(c["wrap_reason"], 120)}' if c['wrap_reason'] else '')
                   + f'；开始 {hm(c["started_at"])}，时长 {studio.camera_minutes(c) or 0:.0f} 分钟'
                   + f'；token {tokens:,}' + (f'，上下文 {c["context_pct"]:.0%}' if c['context_pct'] else '')
                   + (f'，模型 {c["model"]}' if c['model'] else '') + (f'；由 {c["last_from"]} 唤起' if c['last_from'] else ''))
        out.append('- 目的：' + short((c['prompt'] or '').replace('\n', ' '), 300))
        kinds = rows(conn, 'SELECT kind, COUNT(*) n FROM messages WHERE camera_id=? GROUP BY kind', c['id'])
        reps = rows(conn, 'SELECT id, kind, status, answered_by, summary FROM reports WHERE source_camera=? ORDER BY id', c['id'])
        out.append('- 链路：消息 ' + ('，'.join(f'{k["kind"]} {k["n"]}' for k in kinds) or '无')
                   + '；发起上报 ' + ('，'.join(f'#{r["id"]} {studio.KIND_LABEL.get(r["kind"], r["kind"])}→{r["status"]}'
                                              f'{"/" + studio.LEVEL_LABEL.get(r["answered_by"], r["answered_by"]) if r["answered_by"] else ""}'
                                              for r in reps) or '无'))
        replies = rows(conn, 'SELECT text FROM messages WHERE camera_id=? AND kind="reply" AND ts>? ORDER BY id DESC LIMIT 2',
                       c['id'], since_iso)
        for r in reversed(replies):
            out.append('- 效果（回复）：' + short((r['text'] or '').replace('\n', ' '), 400))
    return '\n'.join(out), len(cams)


_DEFER_RE = re.compile(r'稍后|晚点|过会|换设备后再看|先放着|先不用管|明天再看')


def stale_card_audit(conn, since, now=None):
    """#78 验效：统计 #21 上线后（或窗口内）创建且等待超 2 小时的阻塞用户卡，
    按「已记 card-stale-notify」「用户静默/稍后看」「疑似漏提醒（调度器缺陷）」三类分开。"""
    now = now or time.time()
    remind_sec = (cfg('user_ask_remind_minutes') or 120) * 60
    floor = since
    # 若项目里有 mashu #21（2 小时提醒上线），只统计它完工之后创建的卡
    f21 = studio.film(conn, 'mashu')
    if f21:
        s21 = one(conn, 'SELECT key FROM sequences WHERE film_id="mashu" AND num=21')
        if s21:
            d21 = studio.seq_state(f21, s21['key'])
            t21 = studio._seq_done_timestamp(d21) if studio.seq_done(d21) else None
            if t21:
                floor = max(floor, t21)
    rs = rows(conn, 'SELECT * FROM reports WHERE holder="executive" AND created_at>=? ORDER BY id', floor)
    notified_ids = set()
    try:
        for e in rows(conn, 'SELECT detail FROM events WHERE kind="card-stale-notify"'):
            d = json.loads(e['detail'] or '{}')
            if d.get('card_id'):
                notified_ids.add(int(d['card_id']))
            for cid in d.get('cards') or []:
                notified_ids.add(int(cid))
    except Exception:
        pass
    notified, deferred, missed = [], [], []
    for r in rs:
        if not studio.is_blocking_user_card(r, allow_closed=True):
            continue
        if r.get('film_id') and studio.is_film_paused(conn, r['film_id']):
            continue
        start = r.get('holder_since') or r.get('created_at') or now
        end = r.get('closed_at') or now
        if end - start < remind_sec:
            continue
        rid = r['id']
        if rid in notified_ids:
            notified.append(rid)
            continue
        is_def = (r.get('status') == 'muted') or bool(_DEFER_RE.search((r.get('answer') or '') + ' ' + (r.get('route') or '')))
        if is_def:
            deferred.append(rid)
        else:
            missed.append(rid)
    return dict(notified=notified, deferred=deferred, missed=missed)


def sec_reports(conn, since):
    rs = rows(conn, 'SELECT * FROM reports WHERE created_at>? OR closed_at>? ORDER BY id', since, since)
    out = [f'## 2 上报与处理（{len(rs)} 张）']
    for r in rs:
        route = json.loads(r['route'] or '[]')
        levels = [studio.LEVEL_LABEL.get(x['level'], x['level']) for x in route if x.get('level')]
        auto = sum(1 for x in route if x.get('auto'))
        took = f'，{(r["closed_at"] - r["created_at"]) / 60:.0f} 分钟结案' if r['closed_at'] and r['created_at'] else ''
        out.append(f'- #{r["id"]} {studio.KIND_LABEL.get(r["kind"], r["kind"])}' + (f'[{r["gate"]}]' if r['gate'] else '')
                   + f'「{short(r["summary"], 80)}」来自 {r["source_name"] or r["source_role"]}'
                   + (f'；经 {"→".join(levels)}' if levels else '') + (f'；超时自动上交 {auto} 次' if auto else '')
                   + f'；{r["status"]}' + (f' by {studio.LEVEL_LABEL.get(r["answered_by"], r["answered_by"])}' if r['answered_by'] else '')
                   + (f'：{short((r["answer"] or "").replace(chr(10), " "), 200)}' if r['answer'] else '') + took)
    sa = stale_card_audit(conn, since)
    if sa['notified'] or sa['deferred'] or sa['missed']:
        parts = []
        if sa['notified']:
            parts.append('已提醒 ' + '、'.join(f'#{i}' for i in sa['notified']))
        if sa['deferred']:
            parts.append('用户静默/稍后看（不算漏提醒）' + '、'.join(f'#{i}' for i in sa['deferred']))
        if sa['missed']:
            parts.append('⚠ 疑似漏提醒（调度器缺陷）' + '、'.join(f'#{i}' for i in sa['missed']))
        out.append('- 阻塞卡 2 小时提醒核对：' + '；'.join(parts))
    return '\n'.join(out), len(rs)


def sec_features(conn, since):
    out = ['## 3 功能与阶段']
    for f in studio.films(conn):
        for s in studio.sequences(conn, f):
            data = studio.seq_state(f, s['key']) or {}
            stamps = []
            for st in data.get('stages', []):
                try:
                    stamps.append((st, datetime.datetime.fromisoformat(st['updated_at']).timestamp()))
                except (KeyError, TypeError, ValueError):
                    pass
            if not any(t > since for _, t in stamps):
                continue
            name = lambda n: studio.stage_def(data, n).get('name', str(n))  # noqa: E731
            spans = [f'{name(a["id"])} {max(0, tb - ta) / 3600:.1f}h' for (a, ta), (_, tb) in zip(stamps, stamps[1:])]
            retakes = one(conn, 'SELECT COUNT(*) n FROM cameras WHERE role="crew" AND film_id=? AND seq_key=? AND ended_reason="retake"',
                          f['id'], s['key'])['n']
            out.append(f'\n### {studio.seq_label(f, s["key"])}')
            out.append('- 阶段：' + ' → '.join(f'{name(st["id"])}[{st["status"]}]' for st in data.get('stages', []))
                       + (f'；耗时 {"、".join(spans)}' if spans else '') + f'；重启 {retakes} 次')
            if data.get('blocker'):     # #44：只有要用户动手的才叫阻塞，等别人推进的写「等待」
                out.append(f'- {"等待" if studio.blocker_kind(data) == "wait" else "阻塞"}：{short(data["blocker"], 200)}')
            h = data.get('handoff') or {}
            if h:
                out.append(f'- 交接：做到 {short(h.get("progress"), 200)}；下一步 {short(h.get("next"), 200)}')
            feat_cr = data.get('check_review') if isinstance(data.get('check_review'), dict) else {}
            for st in data.get('stages', []):
                cr = st.get('check_result')
                if not isinstance(cr, dict):
                    continue
                ev_path = cr.get('evidence') or cr.get('path')
                waived = (
                    not cr.get('ok')
                    and (
                        bool(cr.get('waived_by'))
                        or (feat_cr.get('status') == 'approved' and int(feat_cr.get('stage') or st['id']) == st['id'])
                    )
                )
                if cr.get('ok'):
                    lbl = '通过'
                elif waived:
                    why = cr.get('waived_reason') or feat_cr.get('reason') or '子脑已放行'
                    lbl = f'失败（子脑已放行：{short(why, 100)}）'
                else:
                    lbl = '失败'
                out.append(f'- 自动检查 阶段{st["id"]}：{lbl}' + (f'（{ev_path}）' if ev_path else ''))
                if not cr.get('ok') and not waived:
                    out += [f'  - {x}' for x in failed_lines(f, s['key'], ev_path)]
    return '\n'.join(out)


def sec_user(conn, since_iso):
    ms = rows(conn, 'SELECT * FROM (SELECT * FROM messages WHERE sender="executive" AND kind="chat" AND ts>? ORDER BY id DESC LIMIT 30) '
                    'ORDER BY id', since_iso)
    out = [f'## 4 用户原话（{len(ms)} 条）']
    out += [f'- [{m["ts"][5:16]} {m["channel"]}] {short((m["text"] or "").replace(chr(10), " "), 300)}' for m in ms]
    return '\n'.join(out), len(ms)


def sec_decisions(conn, since_iso):
    ds = rows(conn, 'SELECT * FROM decisions WHERE ts>? ORDER BY id', since_iso)
    over = rows(conn, 'SELECT * FROM decisions WHERE status="已推翻" ORDER BY id DESC LIMIT 5')
    out = [f'## 5 决策（{len(ds)} 条）']
    out += [f'- {d["actor_name"]}：{short(d["summary"], 200)}（{d["status"]}）' for d in ds]
    out += [f'- 被推翻：{d["actor_name"]}：{short(d["summary"], 150)}' + (f'（用户：{short(d["review_note"], 150)}）' if d['review_note'] else '')
            for d in over]
    return '\n'.join(out)


def sec_usage(conn, since):
    day = datetime.date.fromtimestamp(since).isoformat()
    us = rows(conn, 'SELECT role, model, SUM(tokens_in) ti, SUM(tokens_out) tout, SUM(cache_read) cr, SUM(cache_write) cw, '
                    'SUM(cost) cost FROM usage WHERE day>=? GROUP BY role, model ORDER BY role', day)
    out = ['## 6 用量']
    out += [f'- {studio.LEVEL_LABEL.get(u["role"], u["role"])} {u["model"] or "?"}：输入 {u["ti"] or 0:,} 输出 {u["tout"] or 0:,} '
            f'缓存读 {u["cr"] or 0:,} 缓存写 {u["cw"] or 0:,}' + (f'，${u["cost"]:.2f}' if u['cost'] else '') for u in us]
    top = rows(conn, 'SELECT id, name, role, tokens_in+tokens_out+cache_read+cache_write t FROM cameras '
                     'WHERE started_at>? OR last_active>? ORDER BY t DESC LIMIT 10', since, since)
    if top:
        out.append('- token 最多的会话：' + '，'.join(f'#{c["id"]}「{c["name"]}」{c["t"] or 0:,}' for c in top))
    return '\n'.join(out)


def sec_system(conn, since_iso):
    # 同一条通知会同时 cc 到功能频道和项目频道，按内容去重后再计数，免得被当成重复事件
    cnt = rows(conn, 'SELECT kind, COUNT(DISTINCT text) n FROM messages WHERE kind IN ("notice","event") AND ts>? GROUP BY kind', since_iso)
    ms = rows(conn, 'SELECT * FROM (SELECT kind, text, MIN(id) id, MIN(ts) ts FROM messages WHERE kind IN ("notice","event") AND ts>? '
                    'GROUP BY kind, text ORDER BY id DESC LIMIT 15) ORDER BY id', since_iso)
    au = rows(conn, 'SELECT action, COUNT(*) n FROM audit WHERE ts>? GROUP BY action ORDER BY n DESC', since_iso)
    out = ['## 7 系统事件', '- 计数：' + ('，'.join(f'{x["kind"]} {x["n"]}' for x in cnt) or '无')]
    out += [f'- [{m["ts"][11:16]}] {short((m["text"] or "").replace(chr(10), " "), 150)}' for m in ms]
    out.append('- 审计：' + ('，'.join(f'{x["action"]} {x["n"]}' for x in au) or '无'))
    return '\n'.join(out)


def _median(xs):
    xs = sorted(x for x in xs if x is not None)
    return xs[len(xs) // 2] if xs else None


def sec_runtime(conn, since):
    """运行日志（events 表）：本窗口 vs 前 7 天的日均，量化哪里在变好 / 变坏；错误按内容去重列出。"""
    try:
        conn.executescript(studio.EVENTS_SCHEMA)
    except Exception:
        return '## 11 运行日志\n- （没有事件表）'
    week = since - 7 * 86400
    evs = rows(conn, 'SELECT * FROM events WHERE ts>? ORDER BY id', week)
    if not evs:
        return '## 11 运行日志（结构化事件）\n- 窗口内没有事件（事件日志 2026-11-16 起记录）'
    first = evs[0]['ts']
    days_before = max(0.0, (since - max(week, first)) / 86400)
    cur = [e for e in evs if e['ts'] > since]
    old = [e for e in evs if e['ts'] <= since]
    det = lambda e: json.loads(e['detail'] or '{}')  # noqa: E731
    out = ['## 11 运行日志（结构化事件；mashu logs 可查原始记录。建议优先引用这里的数字）']
    kinds = sorted({(e['kind'], e['level']) for e in evs})
    line = []
    for k, lv in kinds:
        n = sum(1 for e in cur if e['kind'] == k and e['level'] == lv)
        m = sum(1 for e in old if e['kind'] == k and e['level'] == lv)
        line.append(f'{k}/{lv} {n}' + (f'（前期日均 {m / days_before:.1f}）' if days_before >= 1 else ''))
    out.append('- 事件计数：' + '，'.join(line))
    ends = [e for e in cur if e['kind'] == 'session-end']
    for role in sorted({e['role'] or '?' for e in ends}):
        es = [e for e in ends if (e['role'] or '?') == role]
        ds = [det(e) for e in es]
        reasons = {}
        for d in ds:
            reasons[d.get('reason') or '?'] = reasons.get(d.get('reason') or '?', 0) + 1
        cost = sum(d.get('cost') or 0 for d in ds)
        out.append(f'- 会话结束 · {studio.LEVEL_LABEL.get(role, role)} {len(es)} 个：时长中位数 {_median([e["value"] for e in es]) or 0:.0f} 分钟，'
                   f'token 中位数 {_median([d.get("tokens") for d in ds]) or 0:,}，结束时上下文中位数 {(_median([d.get("ctx") for d in ds]) or 0):.0%}'
                   + (f'，费用合计 ${cost:.2f}' if cost else '') + '；原因 ' + '，'.join(f'{k} {v}' for k, v in sorted(reasons.items(), key=lambda x: -x[1])))
    hand = [e for e in ends if det(e).get('reason') in ('handoff', 'handoff-forced')]
    if hand:
        forced = sum(1 for e in hand if det(e).get('reason') == 'handoff-forced')
        out.append(f'- 上下文交接 {len(hand)} 次，其中强制 {forced} 次；提醒 {sum(1 for e in cur if e["kind"] == "ctx-warn")} 次')
    for e in [e for e in cur if e['kind'] in ('ctx-anomaly', 'handoff-forced', 'launch-fail')][-8:]:
        d = det(e)
        out.append(f'- [{hm(e["ts"])}] {e["kind"]} #{e["camera_id"] or "-"} {e["film_id"] or ""}/{e["seq_key"] or ""} value={e["value"]} '
                   + short(json.dumps(d, ensure_ascii=False), 200))
    errs = {}
    for e in cur:
        if e['level'] == 'error':
            d = det(e)
            key = (d.get('where') or e['kind'], (d.get('err') or '')[:160])
            errs.setdefault(key, []).append(e['ts'])
    if errs:
        out.append('- 错误（按内容去重）：')
        out += [f'  - {w}：{err}（{len(ts)} 次，最近 {hm(max(ts))}）' for (w, err), ts in sorted(errs.items(), key=lambda x: -len(x[1]))[:10]]
    slow = [e['value'] for e in cur if e['kind'] == 'tick-slow']
    if slow:
        out.append(f'- 调度器慢拍 {len(slow)} 次，最长 {max(slow):.1f} 秒')
    return '\n'.join(out)


def si_hm(ts):
    return hm(ts) if ts else '—'


def sec_past(conn):
    day = (datetime.date.today() - datetime.timedelta(days=14)).isoformat()
    items = rows(conn, 'SELECT * FROM self_iterate_items WHERE day>=? ORDER BY id', day)
    out = [f'## 9 往期建议（最近 14 天 {len(items)} 条；待定以外的都不要再提，待定的可以合并；复发的写进 followups）']
    out += [f'- #{x["id"]} [{x["status"]}]' + (f'[{x["route"]}]' if x.get('route') else '') + f' {short(x["title"], 120)}'
            + (f'（主脑：{short(x["note"], 120)}）' if x['note'] else '') for x in items]
    done = [x for x in items if x['status'] == '采纳' and x['decided_at']]
    out.append(f'\n### 9b 已采纳的改动（{len(done)} 条，逐条看落实时间之后的素材：问题还在吗；复发的条目标题前有「复发 ×N」，要补「为什么上次没生效」写进 recurrence_notes）')
    out += [f'- #{x["id"]} ' + (f'落实于 {si_hm(x["landed_at"])}' if x.get('landed_at') else f'决定于 {x["decided_at"][5:16]}，还没落实上线')
            + f'：{short(x["title"], 100)}' for x in done]
    return '\n'.join(out)


RULE_FILES = ('守则.md', '用户.md', '方针.md')
RULE_PROMPTS = ('crew.md', 'producer.md', 'assistant.md', 'direct.md')


def sec_rules(conn):
    """现行规则原文：模型只看标题时判断不了某条规则在不在，会提重复或过时的建议。"""
    demote = lambda t: re.sub(r'(?m)^(#{1,2})(?=\s)', r'\1##', t.strip())  # noqa: E731  文件里的 # / ## 降两级，不和素材的节混
    out = ['## 10 现行规则原文（提建议前先查这里：已经写了的不要再提；写了但没被遵守的，建议要说明为什么没生效）']
    for name in RULE_FILES:
        p = studio.MEMORY / name
        if p.exists():
            out.append(f'\n### docs/memory/{name}\n' + demote(studio.strip_frontmatter(p.read_text(errors='replace'))))
    for name in RULE_PROMPTS:
        p = studio.PROMPTS / name
        if p.exists():
            out.append(f'\n### mashu/prompts/{name}\n' + demote(p.read_text(errors='replace')))
    return '\n'.join(out)


def sec_files(conn):
    out = ['## 13 提示词 / 记忆 / 工作流文件索引']
    files = sorted(studio.PROMPTS.glob('*.md')) + sorted(studio.MEMORY.glob('**/*.md')) + sorted(studio.PLAYBOOKS.glob('*.json'))
    for f in studio.films(conn):
        p = studio.film_docs(f) / 'rules.md'
        if p.exists():
            files.append(p)
    for p in files:
        try:
            n = len(p.read_text(errors='replace'))
        except OSError:
            continue
        rel = str(p.relative_to(studio.CODE)) if studio.CODE in p.parents else str(p)
        hs = headings(p) if p.suffix == '.md' else []
        out.append(f'- {rel}（{n} 字）' + (('：' + ' / '.join(hs)) if hs else ''))
    readme = studio.MEMORY_INDEX
    if readme.exists():
        out.append('\n### docs/memory/index.md\n' + clip(studio.strip_frontmatter(readme.read_text(errors='replace')), 1500))
    return '\n'.join(out)


def sec_changes(conn, since):
    """最近改过的代码 / 文档和最近完成的功能：建议前先对照，已经做了的不要再提。"""
    out = ['## 12 已经改过什么（提建议前先对照：素材里的问题如果发生在这些改动之前，先判断是否已解决）']
    week = time.time() - 7 * 86400
    for f in studio.films(conn):
        for s in studio.sequences(conn, f):
            data = studio.seq_state(f, s['key']) or {}
            if not studio.seq_done(data):
                continue
            ts = [st.get('updated_at') for st in data.get('stages', []) if st.get('updated_at')]
            try:
                if not ts or datetime.datetime.fromisoformat(max(ts)).timestamp() < week:
                    continue
            except ValueError:
                continue
            h = data.get('handoff') or {}
            out.append(f'- 已完成 {studio.seq_label(f, s["key"])}（{max(ts)[:16]}）：{short(h.get("progress") or data.get("title") or "", 300)}'
                       + (f'；改动：{short(h.get("files"), 200)}' if h.get('files') else ''))
    files = []
    for base in (studio.CODE / 'mashu', studio.CODE / 'web', studio.CODE / 'docs', studio.CODE / 'playbooks'):
        if base.is_dir():
            files += [p for p in base.rglob('*') if p.is_file() and p.suffix in ('.py', '.js', '.md', '.json', '.html', '.css')]
    recent = sorted(((p.stat().st_mtime, p) for p in files if p.stat().st_mtime > since), reverse=True)[:40]
    out.append('- 窗口内改过的文件：' + ('，'.join(f'{p.relative_to(studio.CODE)}（{hm(t)}）' for t, p in recent) or '无'))
    return '\n'.join(out)


def _docs_tool_text(content):
    if isinstance(content, str):
        return content
    return '\n'.join(x.get('text', '') for x in content if isinstance(x, dict) and x.get('type') == 'text') \
        if isinstance(content, list) else ''


def claude_docs_usage(transcript, root, since=None):
    seen, validations = {}, {}
    for entry in studio.read_transcript(transcript):
        if not isinstance(entry, dict) or entry.get('isSidechain'):
            continue
        stamp = ts_of(entry.get('timestamp'))
        if since and (stamp is None or stamp < since):
            continue
        seen['observed'] = True
        content = (entry.get('message') or {}).get('content')
        for tool in content if isinstance(content, list) else []:
            if not isinstance(tool, dict):
                continue
            if entry.get('type') == 'assistant' and tool.get('type') == 'tool_use' and isinstance(tool.get('input'), dict):
                args = tool['input']
                studio.docs.update_usage(seen, tool.get('name', ''), args, root, entry.get('cwd') or root)
                path = str(args.get('file_path') or args.get('notebook_path') or '')
                if tool.get('name') in CODE_TOOLS and path and not path.endswith('.md'):
                    seen['code_edits'] = seen.get('code_edits', 0) + 1
                command = args.get('command')
                if tool.get('id') and studio.docs.validation_candidate(command):
                    validations[tool['id']] = command
            elif entry.get('type') == 'user' and tool.get('type') == 'tool_result':
                command = validations.pop(tool.get('tool_use_id'), None)
                if command:
                    studio.docs.validation_result(seen, command, _docs_tool_text(tool.get('content')),
                                                  success=not tool.get('is_error', False))
    for command in validations.values():
        studio.docs.validation_result(seen, command)
    return seen


def codex_docs_usage(transcript, root, since=None):
    seen, validations = {}, {}
    for entry in studio.read_transcript(transcript):
        if not isinstance(entry, dict):
            continue
        stamp = ts_of(entry.get('timestamp'))
        if since and (stamp is None or stamp < since):
            continue
        item = entry.get('payload') or {}
        if entry.get('type') != 'response_item' or not isinstance(item, dict):
            continue
        seen['observed'] = True
        kind = item.get('type')
        call_id = item.get('call_id')
        if kind in ('function_call', 'custom_tool_call') and item.get('name') in (
                'exec_command', 'shell', 'local_shell', 'unified_exec', 'exec'):
            if kind == 'custom_tool_call':
                tool, command = studio.plat._js_cmd(item.get('input'))
                args = dict(command=command) if tool == 'Bash' else {}
            else:
                try:
                    args = json.loads(item.get('arguments') or '{}')
                except ValueError:
                    continue
            if not isinstance(args, dict):
                continue
            command = args.get('cmd') or args.get('command')
            if isinstance(command, list):
                command = ' '.join(str(part) for part in command)
            studio.docs.update_usage(seen, 'Bash', {'command': command}, root, args.get('workdir') or root)
            if call_id and studio.docs.validation_candidate(command):
                validations[call_id] = command
        elif kind in ('function_call_output', 'custom_tool_call_output') and call_id in validations:
            command = validations.pop(call_id)
            raw = item.get('output') or ''
            output = _docs_tool_text(raw)
            try:
                data = json.loads(output)
            except ValueError:
                data = None
            if isinstance(data, dict):
                meta = data.get('metadata')
                code = data.get('exit_code', meta.get('exit_code') if isinstance(meta, dict) else None)
                stdout = data.get('output') or data.get('stdout')
                output = (_docs_tool_text(stdout) if stdout else output) + '\n' + _docs_tool_text(data.get('stderr'))
            else:
                match = re.search(r'^(?:Process exited with code|Exit code:) (-?\d+)\s*$', output, re.M)
                code = int(match[1]) if match else None
            studio.docs.validation_result(seen, command, output, code == 0 if code is not None else None)
    for command in validations.values():
        studio.docs.validation_result(seen, command)
    return seen


CODE_TOOLS = ('Edit', 'Write', 'MultiEdit', 'NotebookEdit')


DRIFT_NOTICE_DAYS = 5                       # #194：漂移条目集合连续这么多天没变，给主脑发一条 fyi（每个集合只发一次）
DRIFT_WATCH_KEY, DRIFT_FIRST_KEY = 'docs-drift:watch', 'docs-drift:first-seen'


def drift_watch(conn, drift, now=None):
    """记录每条漂移的首次出现时间（meta），返回 {路径: 首次出现的时间戳}。
    条目集合（路径 + 状态）连续 DRIFT_NOTICE_DAYS 天没变：给主脑发一条 fyi，写清条数、`mashu docs-sync --fix` 和报告路径。
    集合一变就重新计时，之后才可能再发；集合为空不发。"""
    now = time.time() if now is None else now
    entries = sorted(f'{row["path"]}|{row["status"]}' for row in drift)
    sig = hashlib.sha256('\n'.join(entries).encode()).hexdigest()[:16] if entries else ''
    state = json.loads(studio.meta_get(conn, DRIFT_WATCH_KEY) or '{}')
    if state.get('sig') != sig:
        state = dict(sig=sig, since=now, notified=False)
    old = json.loads(studio.meta_get(conn, DRIFT_FIRST_KEY) or '{}')
    first = {row['path']: old.get(row['path'], now) for row in drift}
    studio.meta_set(conn, DRIFT_FIRST_KEY, json.dumps(first))
    if entries and not state['notified'] and now - state['since'] >= DRIFT_NOTICE_DAYS * 86400:
        paths = '、'.join(row['path'] for row in drift[:8]) + (f' 等 {len(drift)} 条' if len(drift) > 8 else '')
        studio.create_report(
            conn, 'tell', None, None, None,
            f'caesar-docs 漂移已连续 {DRIFT_NOTICE_DAYS} 天没变，共 {len(drift)} 条（{paths}）。\n'
            f'能自动修的（缺失补软链、需改软链先备份）请跑 `mashu docs-sync --fix`；本地改过的不会被覆盖，只出 diff，'
            f'报告在 {studio.skills_dist.REPORT}，请对应项目子脑核对后处理。',
            summary=f'caesar-docs 漂移 {len(drift)} 条连续 {DRIFT_NOTICE_DAYS} 天未变', holder='assistant', msg_type='fyi')
        state['notified'] = True
    studio.meta_set(conn, DRIFT_WATCH_KEY, json.dumps(state))
    return first


def docs_sections(conn, since):
    names, films = studio.cfg('skills_self_managed') or [], studio.films(conn)
    drift = [row for row in studio.skill_inventory(conn)
             if (row['status'] not in ('来源', '一致', *studio.skills_dist.PINNED)
                 or row['project'] is None and row['status'] == '一致' and not row['linked'])
             and not studio.skills_dist.self_managed(row['path'], films, names, row.get('project'))]     # 自管项目不计入（#194）
    first = drift_watch(conn, drift)
    lines = ['## caesar-docs 漂移', *(f'- {row["status"] if row["status"] != "一致" else "需改为软链接"} {row["path"]}'
                                     + (f'（首次 {datetime.datetime.fromtimestamp(first[row["path"]]):%m-%d %H:%M}）'
                                        if row['path'] in first else '') for row in drift)]
    if drift:
        lines.append(f'- 能自动修的跑 `mashu docs-sync --fix`；本地改过的不覆盖，报告见 {studio.skills_dist.REPORT}')
    if not drift:
        lines.append('所有已登记安装位置一致。')
    totals, odd = {}, []
    cameras = rows(conn, '''SELECT c.*, m.v AS docs_usage,
                           EXISTS(SELECT 1 FROM cameras prev WHERE prev.id<c.id
                                  AND prev.role=c.role AND prev.film_id IS c.film_id
                                  AND prev.seq_key IS c.seq_key AND prev.bot IS c.bot
                                  AND prev.started_at IS NOT NULL) AS has_previous
                           FROM cameras c LEFT JOIN meta m ON m.k='docs-usage:' || c.id
                           WHERE c.started_at>? OR c.last_active>? ORDER BY c.id''', since, since)
    for cam in cameras:
        f = studio.f_of(conn, cam)
        project = cam['film_id'] or '全局'
        role = studio.LEVEL_LABEL.get(cam['role'], cam['role'])
        prompt = cam['prompt'] or ''
        handoff = (cam['resume_sid'] or cam['last_from'] in ('handoff', 'health-recovery')
                   or ('前任（同一个你）已交接' in prompt and 'handoff.md' in prompt))
        mode = '交接续做' if handoff else '按需' if cam['has_previous'] else '首次'
        counts = totals.setdefault((project, role, mode), dict(total=0, observed=0, first=0, read=0, edited=0, coded=0))
        counts['total'] += 1
        seen = json.loads(cam['docs_usage'] or '{}')
        provider = studio.cam_provider(conn, cam)
        reader = {'claude': claude_docs_usage, 'codex': codex_docs_usage}.get(provider)
        if reader:
            root = (studio.set_dir(f, cam['seq_key']) if f else studio.CONTENT).resolve()
            parsed = reader(studio.transcript_file(conn, cam), root, cam['started_at'] if cam['resume_sid'] else None)
            seen = dict(seen, **parsed)
        read = seen.get('read') or []
        first = bool(read and read[0].endswith(str(studio.docs.ENTRY)))
        edited, code = bool(seen.get('edited')), seen.get('code_edits') or 0
        validation = seen.get('validation') or {}
        if not validation:
            unknown = not seen.get('observed') or seen.get('validated') or seen.get('validation_attempt')
            validation = {'unknown' if unknown else 'not_run': 1}
        for key in validation:
            counts[key] = counts.get(key, 0) + 1
        counts['observed'] += bool(seen)
        counts['first'] += first and mode == '首次'
        counts['read'] += len(read)
        counts['edited'] += edited
        counts['coded'] += bool(code)
        miss = []
        if code and f and mode == '首次' and not first and (Path(f['path']) / studio.docs.ENTRY).is_file():
            miss.append('首次未观察到先读入口')
        if edited and not validation.get('passed') and any(validation.get(x) for x in ('failed', 'skipped', 'not_run')):
            miss.append('文档改动缺少通过的校验')
        if miss:
            odd.append(f'- #{cam["id"]} {project} · {role} · {mode} · {"、".join(miss)}')
    lines += ['', '## docs 使用统计', '按项目、角色和会话入口汇总。阅读与写入来自工具记录，校验通过需要关联的执行结果。']
    for (project, role, mode), counts in sorted(totals.items()):
        status = ' · '.join(f'{label} {counts.get(key, 0)}' for key, label in studio.docs.VALIDATION_LABELS.items())
        lines.append(f'- {project} · {role} · {mode} · 会话 {counts["total"]}（有记录 {counts["observed"]}） · '
                     f'首读入口 {counts["first"]} · 阅读合计 {counts["read"]} 篇 · docs 写入 {counts["edited"]} · '
                     f'改了代码 {counts["coded"]} · 校验 {status}')
    lines += ['', f'### 异常会话（{len(odd)} 个）'] + (odd[:20] or ['无'])
    if len(odd) > 20:
        lines.append(f'- 其余 {len(odd) - 20} 个略')
    return '\n'.join(lines)


ACTION_LABEL = {'restart-server': '重启服务', 'release': '发布并重启', 'release-rollback': '回滚', 'sign': '签收 / 批复',
                'kickoff': '批准开工', 'kickoff-exec': '开工执行配置', 'archive': '归档', 'external-answer': '回复外部请求',
                'interrupt': '打断会话', 'mute': '静音', 'cut': '停止会话', 'retake': '重开会话', 'preset-save': '保存预设',
                'reject': '打回'}
# 高频操作是被什么引出来的：在别人发的消息 / 卡片里找这些说法
ACTION_CUES = {'restart-server': ('重启服务',), 'release': ('重启服务', '发布'), 'kickoff': ('批准开工',),
               'kickoff-exec': ('批准开工',), 'sign': ('批准', '签收'), 'archive': ('归档',), 'external-answer': ('批准',),
               'interrupt': ('打断',), 'cut': ('停掉', '停止')}
HEAVY_PER_DAY = 10


def fmt_tok(n):
    n = n or 0
    if n >= 1e8:
        return f'{n / 1e8:.2f} 亿'
    if n >= 1e4:
        return f'{n / 1e4:.0f} 万'
    return f'{n:,}'


def cue_sources(conn, cues, day):
    """某天里提到这些说法的消息 / 卡片，按来源计数；再在提示词和角色手册里找同样的说法。"""
    like = ' OR '.join('text LIKE ?' for _ in cues)
    a = [f'%{c}%' for c in cues]
    ms = rows(conn, f'SELECT sender, camera_name, channel, MIN(text) text, COUNT(*) n FROM (SELECT * FROM messages '
                    f'WHERE substr(ts,1,10)=? AND sender NOT IN ("executive") AND kind!="chat" AND ({like}) GROUP BY sender, text) '
                    f'GROUP BY sender, camera_name ORDER BY n DESC LIMIT 5', day, *a)
    out = [f'{studio.LEVEL_LABEL.get(m["sender"], m["sender"])}{("「" + m["camera_name"] + "」") if m["camera_name"] else ""}'
           f' {m["n"]} 条（如：{short((m["text"] or "").replace(chr(10), " "), 80)}）' for m in ms]
    files = []
    for base in (studio.PROMPTS, studio.KMAP / 'references' / 'roles', studio.MEMORY):
        for p in sorted(base.glob('*.md')) if base.is_dir() else []:
            try:
                for i, line in enumerate(p.read_text(errors='replace').splitlines(), 1):
                    if any(c in line for c in cues) and re.search(r'点|请用户|让用户|告诉用户', line):
                        files.append(f'{p.name}:{i} {short(line.strip(), 80)}')
            except OSError:
                continue
    return out, files[:5]


def _archive_ops_stats(audit_rows):
    """按批次号去重统计归档操作：一键批量归档按 1 次用户操作计（#80）。
    返回 (总操作次数, 单点次数, 批量次数, 批量归档总条数)。"""
    single = 0
    bulk_batches = {}
    legacy = 0
    for r in audit_rows:
        detail = r.get('detail') or ''
        ms = _ARCHIVE_SRC_RE.search(detail)
        mb = _ARCHIVE_BATCH_RE.search(detail)
        src = ms.group(1) if ms else ''
        if src == 'bulk' and mb:
            bulk_batches[mb.group(1)] = bulk_batches.get(mb.group(1), 0) + 1
        elif src == 'single':
            single += 1
        elif mb:
            bulk_batches[mb.group(1)] = bulk_batches.get(mb.group(1), 0) + 1
        else:
            legacy += 1
    bulk_ops = len(bulk_batches)
    bulk_items = sum(bulk_batches.values())
    total_ops = single + bulk_ops + legacy
    return total_ops, single + legacy, bulk_ops, bulk_items


def sec_user_ops(conn, since, since_iso):
    """用户自己的操作：最耗用户精力的地方（11-26/27 一天点 35 次重启，日报一直没看见）。
    一键批量归档按 1 次用户操作统计（#80）。"""
    day0 = datetime.date.fromtimestamp(since).isoformat()
    out = ['## 用户操作（网页 / 终端里用户亲手做的事；同类一天 ≥10 次的单列并找出是谁引出来的）']
    au_rows = rows(conn, 'SELECT action, detail FROM audit WHERE actor="executive" AND ts>?', since_iso)
    counts = {}
    arch_rows = []
    for x in au_rows:
        if x['action'] == 'archive':
            arch_rows.append(x)
        else:
            counts[x['action']] = counts.get(x['action'], 0) + 1
    arch_note = ''
    if arch_rows:
        ops, s_cnt, b_ops, b_items = _archive_ops_stats(arch_rows)
        counts['archive'] = ops
        if b_ops:
            arch_note = f'（单点 {s_cnt}、批量 {b_ops} 次共 {b_items} 个）'
    au_sorted = sorted(counts.items(), key=lambda kv: -kv[1])
    out.append('- 窗口内按类型：' + ('，'.join(
        f'{ACTION_LABEL.get(k, k)} {v}' + (arch_note if k == 'archive' else '') for k, v in au_sorted
    ) or '无'))
    rs = rows(conn, 'SELECT kind, msg_type, gate, answer, meta FROM reports WHERE answered_by="executive" AND closed_at>?', since)
    if rs:
        by = {}
        rec = hit = 0
        for r in rs:
            label = studio.KIND_LABEL.get(r['kind'], r['kind']) + (f'[{r["gate"]}]' if r['gate'] else '')
            by[label] = by.get(label, 0) + 1
            meta = json.loads(r['meta'] or '{}') if (r['meta'] or '').startswith('{') else {}
            if meta.get('recommend'):
                rec += 1
                hit += (r['answer'] or '').strip().startswith(str(meta['recommend']).strip())
        out.append(f'- 用户批复卡片 {len(rs)} 张：' + '，'.join(f'{k} {v}' for k, v in sorted(by.items(), key=lambda x: -x[1]))
                   + (f'；带推荐项的 {rec} 张，点了推荐 {hit} 张（{hit / rec:.0%}）' if rec else '；都没带推荐项'))
    chats = rows(conn, 'SELECT channel, COUNT(*) n FROM messages WHERE sender="executive" AND kind="chat" AND ts>? '
                       'GROUP BY channel ORDER BY n DESC', since_iso)
    out.append(f'- 聊天 {sum(c["n"] for c in chats)} 条' + (('：' + '，'.join(f'{c["channel"]} {c["n"]}' for c in chats[:6])) if chats else ''))
    day_rows = rows(conn, 'SELECT substr(ts,1,10) d, action, detail FROM audit WHERE actor="executive" AND substr(ts,1,10)>=?', day0)
    by_day_act = {}
    for r in day_rows:
        by_day_act.setdefault((r['d'], r['action']), []).append(r)
    heavy = []
    for (d, act), grp in by_day_act.items():
        if act == 'archive':
            n, _, _, _ = _archive_ops_stats(grp)
        else:
            n = len(grp)
        if n >= HEAVY_PER_DAY:
            heavy.append(dict(d=d, action=act, n=n))
    heavy.sort(key=lambda h: (h['d'], -h['n']))
    for h in heavy:
        label = ACTION_LABEL.get(h['action'], h['action'])
        out.append(f'\n### {h["d"][5:]} {label} {h["n"]} 次（全天计数）')
        details = rows(conn, 'SELECT detail, COUNT(*) n FROM audit WHERE actor="executive" AND action=? AND substr(ts,1,10)=? '
                             'GROUP BY detail ORDER BY n DESC LIMIT 3', h['action'], h['d'])
        out.append('- 记录：' + '，'.join(f'{short(x["detail"] or "（无说明）", 60)} ×{x["n"]}' for x in details))
        cues = ACTION_CUES.get(h['action'])
        if cues:
            src, files = cue_sources(conn, cues, h['d'])
            out.append('- 当天提到「' + '/'.join(cues) + '」的消息：' + ('；'.join(src) or '没找到'))
            if files:
                out.append('- 提示词 / 手册里同样的说法：' + '；'.join(files))
    return '\n'.join(out)


def plan_text(f, key):
    d = studio.seq_dir(f, key)
    parts = []
    for p in [d / 'docs' / 'plan.md', *sorted((d / 'docs').glob('*.md')), d / 'plan.md'] if d else []:
        try:
            if p.is_file():
                parts.append(p.read_text(errors='replace'))
        except OSError:
            continue
    return '\n'.join(parts)


def sec_usage_anomaly(conn, since):
    out = ['## 用量异常（token 含缓存读写）']
    cams = rows(conn, 'SELECT id, name, role, film_id, seq_key, COALESCE(tokens_in,0)+COALESCE(tokens_out,0)+COALESCE(cache_read,0)'
                      '+COALESCE(cache_write,0) t FROM cameras WHERE started_at>? OR last_active>?', since, since)
    med = _median([c['t'] for c in cams if c['t']]) or 0
    big = sorted((c for c in cams if med and c['t'] > 5 * med), key=lambda c: -c['t'])
    where = lambda c: (c['film_id'] or '全局') + (f' #{studio.seq_num(c["seq_key"])}' if c['seq_key'] else '')  # noqa: E731
    out.append(f'- 会话 {len(cams)} 个，token 中位数 {fmt_tok(med)}；超过 5 倍的 {len(big)} 个'
               + ('：' + '，'.join(f'#{c["id"]}「{c["name"]}」{studio.LEVEL_LABEL.get(c["role"], c["role"])} {where(c)} '
                                  f'{fmt_tok(c["t"])}（{c["t"] / med:.0f} 倍）' for c in big[:10]) if big else ''))
    today = datetime.date.today()
    days = [(today - datetime.timedelta(days=i)).isoformat() for i in range(5, -1, -1)]
    us = rows(conn, 'SELECT COALESCE(film_id, "全局") f, day, SUM(COALESCE(tokens_in,0)+COALESCE(tokens_out,0)+COALESCE(cache_read,0)'
                    '+COALESCE(cache_write,0)) t FROM usage WHERE day>=? GROUP BY f, day', days[0])
    per = {}
    for u in us:
        per.setdefault(u['f'], {})[u['day']] = u['t'] or 0
    for fid, by in sorted(per.items(), key=lambda x: -sum(x[1].values())):
        recent = [d for d in days[-3:]]
        cells = []
        for d in recent:
            prev = [by.get(x, 0) for x in days[days.index(d) - 3: days.index(d)]]
            avg = sum(prev) / 3
            v = by.get(d, 0)
            flag = ('' if v <= 1e7 or v < 2 * avg else
                    f'（前 3 天均 {fmt_tok(avg)}，**{v / avg:.1f} 倍**）' if avg else '（前 3 天没有用量，**新增**）')
            cells.append(f'{d[5:]} {fmt_tok(v)}' + ('（进行中）' if d == today.isoformat() else '') + flag)
        out.append(f'- {fid} 每日：' + ' · '.join(cells))
    return '\n'.join(out)


def sec_incidents(conn, since):
    ensure_tables(conn)
    xs = rows(conn, 'SELECT * FROM self_iterate_incidents WHERE ts>? ORDER BY id', since)
    out = [f'## 事故复盘（窗口内 {len(xs)} 次；已出条目在「往期建议」里，来源标「事故」）']
    for x in xs:
        n = one(conn, 'SELECT COUNT(*) n FROM self_iterate_items WHERE run_id=?', x['run_id'])['n'] if x['run_id'] else 0
        out.append(f'- [{hm(x["ts"])}] {x["title"]}（{x["status"]}' + (f'，复盘 #{x["run_id"]} 出 {n} 条' if x['run_id'] else '')
                   + f'）：{short(x["detail"], 160)}')
    return '\n'.join(out)


def sec_context_budget(conn):
    """#52 上下文预算：各项目各角色常驻系统提示的估算 token、最大的几段、hook 注入、超标项。只报告，不自动删改。"""
    rep = studio.context_report(conn, days=7)
    lim = rep['limits']
    out = [f'## 上下文预算（常驻 ≤{lim["resident_tokens"]} token · soul ≤{lim["soul_lines"]} 行 · 记忆 ≤{lim["memory_items"]} 条 · '
           f'法典 ≤{lim["codex_lines"]} 行 · 守则 ≤{lim["rules_items"]} 条；超标 {len(rep["over"])} 项，只报告不自动删改）']
    for e in rep['entries']:
        who = f'{e["project"] or "全局"} · {studio.CONTEXT_ROLE_LABEL[e["role"]]}'
        if not e['camera']:
            continue
        top = sorted(e['parts'], key=lambda p: -p['tokens'])[:3]
        h = e.get('hooks') or {}
        out.append(f'- {"⚠ " if e["over"] else ""}{who}：{e["chars"]} 字 ≈ {e["tokens"]} token；最大：'
                   + '、'.join(f'{p["label"]} {p["tokens"]}' for p in top)
                   + (f'；hook 每轮平均 {h["turn"]["avg"]} 字、最大 {h["turn"]["max"]} 字' if h.get('sessions') else ''))
    for x in rep['checks']:
        if x['over']:
            out.append(f'- ⚠ {(x["project"] + " · ") if x["project"] else ""}{x["reason"]}')
    return '\n'.join(out)


def context_section(conn):
    """报告里的上下文预算一节；出错不影响自迭代本身。"""
    try:
        return sec_context_budget(conn)
    except Exception as exc:
        return f'## 上下文预算\n- 没算出来：{type(exc).__name__}: {exc}'


def assemble(parts, limit):
    """parts = [(优先级, 文字, 单节上限)]：先按单节上限截，再按优先级（数小的先）分总预算，超出的截断或省略，并写明省略了什么。
    输出保持 parts 的顺序。"""
    limit = int(limit)
    texts = [clip(t, n) for _, t, n in parts]
    budget = limit - 600                         # 给省略说明留位置
    keep = [''] * len(parts)
    notes = []
    for i in sorted(range(len(parts)), key=lambda i: (parts[i][0], i)):
        t = texts[i]
        title = (t.splitlines() or [''])[0].lstrip('# ')[:40]
        if len(t) + 2 <= budget:
            keep[i], budget = t, budget - len(t) - 2
        elif budget > 800:
            keep[i] = clip(t, budget - 2)
            notes.append(f'截断「{title}」（原 {len(t)} 字，留 {budget - 2} 字）')
            budget = 0
        else:
            notes.append(f'省略「{title}」（{len(t)} 字）')
    text = '\n\n'.join(t for t in keep if t)
    if notes:
        tail = f'\n\n## 已截断 / 省略的节（总长上限 {limit} 字，按「用户原话与操作 > 事故与复发 > 异常 > 其余」保留）\n' + '\n'.join(f'- {n}' for n in notes)
        if len(text) + len(tail) > limit:                # #56：来源多了，说明本身会超出预留的 600 字，正文让位保证总长不超上限
            text = clip(text, max(0, limit - len(tail)))
        text += tail
    return text


def extra_sections(conn, since, since_iso):
    """#55：回归场景、规则台账、selfiter_sources（#56 的各来源，先是空占位）；任何一节出错都只记日志。"""
    parts = []
    try:
        import selfiter_regress
        parts.append((2, selfiter_regress.section_text(conn), 2500))
    except Exception:
        traceback.print_exc()
    try:
        import selfiter_ledger
        parts.append((4, '## 规则台账\n' + selfiter_ledger.ledger_text(conn), 3000))
    except Exception:
        traceback.print_exc()
    try:
        import selfiter_sources
        parts += [tuple(x) for x in selfiter_sources.sections(conn, since, since_iso) or []]
    except Exception:
        traceback.print_exc()
    return parts


def collect_material(conn, hours=None, governance=None, incident=None, context=None):
    """最近 N 小时的素材 → (文字, 是否有活动)。incident：只复盘这一件事故的小素材。"""
    ensure_tables(conn)
    if incident:
        since = min(float(incident['ts'] or time.time()), time.time()) - INCIDENT_WINDOW_HOURS * 3600
        hours = (time.time() - since) / 3600
    else:
        hours = float(hours or cfg('self_iterate_hours'))
        since = time.time() - hours * 3600
    since_iso = iso(since)
    s1, n_cam = sec_sessions(conn, since, since_iso)
    s2, n_rep = sec_reports(conn, since)
    s4, n_user = sec_user(conn, since_iso)
    if incident:
        head = (f'# 麻薯电脑秘书 · 事故小复盘素材（{iso(since)} 至 {studio.now_iso()}）\n\n## 0 事故\n'
                f'- 触发：{incident["title"]}（{incident["key"]}，{hm(incident["ts"])}）\n- 详情：{incident["detail"] or "无"}\n'
                '- 只复盘这一件事：原因、影响、为什么没被拦住、怎么防止再发生。sessions 只写和它有关的会话，建议最多 4 条。')
        parts = [(0, head, 3000), (1, sec_user_ops(conn, since, since_iso), 3000), (1, s4, 4000),
                 (2, sec_runtime(conn, since), 5000), (2, sec_system(conn, since_iso), 3000), (2, sec_effects(conn), 4000),
                 (3, s1, 10000), (3, s2, 5000), (3, sec_decisions(conn, since_iso), 2000), (4, sec_changes(conn, since), 3000),
                 (4, sec_past(conn), 4000), (4, sec_rules(conn), 12000)]
        return assemble(parts, cfg('self_iterate_incident_max_chars')), True
    head = (f'# 麻薯电脑秘书 · 最近 {hours:g} 小时素材（{iso(since)} 至 {studio.now_iso()}）\n\n## 0 概况\n'
            f'- 项目：' + ('，'.join(f'{f["title"]}[{f["id"]}]' for f in studio.films(conn)) or '无') +
            f'\n- 会话 {n_cam} 个，上报 {n_rep} 张，用户消息 {n_user} 条')
    # 优先级：用户原话与操作 > 事故与复发 > 异常（用量、docs、运行日志）> 往期 / 规则 / 改动（防重复建议）> 其余明细
    parts = [(0, head, 2000), (1, sec_user_ops(conn, since, since_iso), 5000), (1, s4, 6000),
             (2, sec_incidents(conn, since), 3000), (2, sec_effects(conn), 8000), (2, sec_runtime(conn, since), 4000),
             (3, sec_usage_anomaly(conn, since), 4000), (3, governance if governance is not None else docs_sections(conn, since), 5000),
             (4, sec_past(conn), 5000), (4, sec_rules(conn), 18000), (4, sec_changes(conn, since), 4000),
             (4, context if context is not None else context_section(conn), 3000),
             (5, s1, 20000), (5, s2, 8000), (5, sec_features(conn, since), 8000), (5, sec_decisions(conn, since_iso), 3000),
             (5, sec_usage(conn, since), 2000), (5, sec_system(conn, since_iso), 3000),
             (6, '## 8 复盘数据（近 7 天）\n' + studio.retro_text(conn, days=7), 5000), (6, sec_files(conn), 4000)]
    parts += extra_sections(conn, since, since_iso)
    return assemble(parts, cfg('self_iterate_max_chars')), bool(n_cam or n_rep or n_user)


# ---------- 调用与解析 ----------

def call_claude(material, system=None, budget=None, timeout_minutes=None):
    """一次性 claude -p。返回 (stdout, stderr, 退出码)；超时抛 TimeoutError，找不到可执行文件抛 FileNotFoundError。
    system / budget / timeout_minutes：独立复核（#55）用自己的系统提示和更小的预算。"""
    cmd = [cfg('claude'), '-p', '--model', cfg('self_iterate_model'), '--output-format', 'json', '--tools', '',
           '--max-budget-usd', str(budget if budget is not None else cfg('self_iterate_budget_usd')), '--no-session-persistence',
           '--strict-mcp-config', '--system-prompt', system if system is not None else (studio.PROMPTS / 'self-iterate.md').read_text()]
    env = {k: v for k, v in os.environ.items() if not k.startswith('MASHU_') and k != 'CLAUDECODE'}   # 不被 hooks 算进任何会话
    cwd = studio.HOME / 'self-iterate'                                                                  # 中性目录，不读项目的 CLAUDE.md
    cwd.mkdir(parents=True, exist_ok=True)
    timeout = float(timeout_minutes or cfg('self_iterate_timeout_minutes')) * 60
    p = subprocess.Popen(cmd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, cwd=cwd,
                         env=env, start_new_session=True)
    try:
        out, err = p.communicate(material, timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(p.pid, signal.SIGKILL)
        except OSError:
            pass
        p.communicate()
        raise TimeoutError(f'超时（{timeout / 60:g} 分钟），已杀掉')
    return out or '', err or '', p.returncode


def parse_cli_output(stdout, stderr, code):
    """找 type=result 的 JSON，其余行（模型目录警告等）忽略。返回 (结果, 错误)。"""
    res = None
    for line in reversed((stdout or '').splitlines()):
        s = line.strip()
        if s.startswith('{'):
            try:
                d = json.loads(s)
            except ValueError:
                continue
            if isinstance(d, dict) and d.get('type') == 'result':
                res = d
                break
    if res is None:
        try:
            d = json.loads(stdout)
            res = d if isinstance(d, dict) and d.get('type') == 'result' else None
        except ValueError:
            pass
    if res is None:
        return None, f'claude 没有返回结果（退出码 {code}）：' + ((stderr or stdout or '').strip()[-400:] or '无输出')
    if res.get('is_error') or res.get('subtype') != 'success':
        return res, f'claude 报错：{res.get("subtype")} {str(res.get("result") or "")[:300]}'.strip()
    return res, None


def _loop():
    import selfiter_loop
    return selfiter_loop


def _s(v, n=1000):
    return clip(v if isinstance(v, str) else ('' if v is None else json.dumps(v, ensure_ascii=False)), n)


def _lst(v):
    return [x for x in v if isinstance(x, dict)] if isinstance(v, list) else []


def parse_report(text):
    """模型输出 → 报告 dict；先找 ```json 围栏，否则取第一个 { 到最后一个 }。不合法抛 ValueError。"""
    text = text or ''
    m = re.search(r'```(?:json)?\s*(\{.*\})\s*```', text, re.S)
    raw = m.group(1) if m else text[text.find('{'): text.rfind('}') + 1]
    d = json.loads(raw)
    if not isinstance(d, dict):
        raise ValueError('不是 JSON 对象')
    pick = lambda x, keys: {k: _s(x.get(k)) for k in keys}  # noqa: E731
    out = dict(summary=_s(d.get('summary'), 600),
               sessions=[pick(x, ('session', 'role', 'project', 'purpose', 'chain', 'effect', 'comment'))
                         for x in _lst(d.get('sessions'))[:40]],
               suggestions=[pick(x, ('area', 'target', 'title', 'evidence', 'change', 'priority', 'route', 'scope'))
                            for x in _lst(d.get('suggestions'))[:12]],
               memory_candidates=[pick(x, ('target', 'title', 'evidence', 'change', 'scope')) for x in _lst(d.get('memory_candidates'))[:8]],
               workflow_candidates=[pick(x, ('target', 'title', 'evidence', 'change', 'scope')) for x in _lst(d.get('workflow_candidates'))[:4]],
               followups=[pick(x, ('item', 'status', 'evidence')) for x in _lst(d.get('followups'))[:20]],
               recurrence_notes=[pick(x, ('item', 'why')) for x in _lst(d.get('recurrence_notes'))[:20]])
    for k in ('suggestions', 'memory_candidates', 'workflow_candidates'):
        out[k] = [x for x in out[k] if x['title'].strip()]
        for x in out[k]:
            x['scope'] = _loop().normalize_scope(x.get('scope'))
    raw = [x for x in _lst(d.get('suggestions'))[:12] if _s(x.get('title')).strip()]
    for x, r in zip(out['suggestions'], raw):
        x['area'] = x['area'] if x['area'] in AREAS else 'other'
        x['route'] = _loop().normalize_route(x.get('route'))
        sig = load_signal(r.get('signal'))
        x['signal'] = json.dumps(sig, ensure_ascii=False) if sig else ''
        if x['title'].startswith('复发'):
            x['priority'] = '高'
    return out


# ---------- 运行、入库、存档 ----------

def pre_run(conn):
    """日报开跑前（#55）：判落实、应用用户已答的周卡、跑回归场景、核对守护。每步出错只记日志，不影响日报。"""
    L = _loop()
    steps = [lambda: L.refresh_landing(conn), lambda: L.apply_weekly(conn)]
    if cfg('self_iterate_regress_enabled'):
        import selfiter_regress
        steps.append(lambda: selfiter_regress.run_all(conn))
    steps.append(lambda: L.check_guards(conn))
    for fn in steps:
        try:
            fn()
        except Exception:
            traceback.print_exc()


def _tell_owner(conn, text):
    """直接出现在机主对话里的自迭代通知。工作台模式下不发（建议条数跟着每日简报说），只记日志。"""
    if studio.hub_bots.active(conn):
        studio.log_event(conn, 'selfiter-quiet', text=text[:300])
        return
    studio.post(conn, 'system', 'assistant', 'notice', text, target='web')


def archive_dir(run):
    d = studio.HOME / 'self-iterate' / f'{run["day"]}-{run["id"]}'
    d.mkdir(parents=True, exist_ok=True)
    return d


def fail(conn, rid, why, notify=True):
    conn.execute('UPDATE self_iterate_runs SET status="failed", error=?, ended_at=? WHERE id=?', (why, time.time(), rid))
    conn.commit()
    conn.execute('UPDATE self_iterate_incidents SET status="failed" WHERE run_id=?', (rid,))
    conn.commit()
    if notify:
        r = run_row(conn, rid)
        if r['trigger'] == 'incident':
            studio.post(conn, 'system', 'assistant', 'notice', f'事故小复盘（#{rid}）失败：{why}。这件事请主脑直接看日志处理。', target='web')
            return
        _tell_owner(conn, f'自迭代（{r["day"]}）失败：{why}。今天不再自动重试；要重跑：mashu self-iterate run --force')


def record_cost(conn, rid, res):
    if not res:
        return
    u = res.get('usage') or {}
    t = dict(tokens_in=u.get('input_tokens') or 0, tokens_out=u.get('output_tokens') or 0,
             cache_read=u.get('cache_read_input_tokens') or 0, cache_write=u.get('cache_creation_input_tokens') or 0)
    cost = res.get('total_cost_usd')
    model = next(iter(res.get('modelUsage') or {}), None) or cfg('self_iterate_model')
    conn.execute('UPDATE self_iterate_runs SET tokens_in=?, tokens_out=?, cache_read=?, cache_write=?, cost=?, model=? WHERE id=?',
                 (t['tokens_in'], t['tokens_out'], t['cache_read'], t['cache_write'], cost, model, rid))
    if any(t.values()) or cost:
        conn.execute('INSERT INTO usage(day, camera_id, role, film_id, seq_key, model, tokens_in, tokens_out, cache_read, '
                     'cache_write, cost) VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                     (studio.today(), None, 'self-iterate', None, None, model, t['tokens_in'], t['tokens_out'], t['cache_read'],
                      t['cache_write'], cost))
    conn.commit()


def report_md(run, rep, items):
    out = [f'# 自迭代报告 {run["day"]}（#{run["id"]}）', '', rep['summary'] or '（没有总结）']
    for sec, label in SECTIONS.items():
        xs = [x for x in items if x['section'] == sec]
        out += ['', f'## {label}（{len(xs)}）'] + (['无'] if not xs else [])
        for x in xs:
            out += [f'- #{x["id"]} [{x["status"]}]' + (f'[{x["area"]}]' if sec == 'suggestion' else '')
                    + (f'[{x["priority"]}]' if x['priority'] else '') + f' {x["title"]}',
                    f'  - 位置：{x["target"]}', f'  - 依据：{x["evidence"]}', f'  - 改法：{x["change"]}']
            if x.get('signal'):
                out.append(f'  - 生效信号：{signal_text(load_signal(x["signal"]))}')
    effs = rep.get('effects') or []
    if effs:
        out += ['', f'## 自动验效（{len(effs)}）'] + [effect_line(e) for e in effs]
    fu = rep.get('followups') or []
    out += ['', f'## 已采纳改动的效果（{len(fu)}）'] + [f'- {x["item"]} {x["status"]}：{x["evidence"]}' for x in fu]
    out += ['', f'## 会话 review（{len(rep["sessions"])}）']
    out += [f'- {s["session"]}（{s["role"]} · {s["project"]}）效果 {s["effect"]}：目的 {s["purpose"]}；链路 {s["chain"]}；{s["comment"]}'
            for s in rep['sessions']]
    if rep.get('docs_governance'):
        out += ['', rep['docs_governance']]
    if rep.get('context_budget'):
        out += ['', rep['context_budget']]
    return '\n'.join(out) + '\n'


_RECUR_TITLE = re.compile(r'^\s*复发[：:]\s*#(\d+)')


def store_report(conn, rid, rep, incident=None):
    L = _loop()
    run = run_row(conn, rid)
    source = '事故' if incident else '日报'
    effs = rep.get('effects') or []
    flagged = {e['id'] for e in effs if e['verdict'] in ('复发', '未见效')}
    notes = {}                                   # 模型对「为什么上次没生效」的说明，按原条目编号
    for n in rep.get('recurrence_notes') or []:
        m = re.search(r'#?(\d+)', n.get('item') or '')
        if m and n.get('why'):
            notes[int(m.group(1))] = n['why']
    merged = []
    groups = (('suggestion', rep['suggestions']), ('memory', rep['memory_candidates']), ('workflow', rep['workflow_candidates']))
    for sec, xs in groups:
        for x in xs:
            m = _RECUR_TITLE.match(x['title']) if sec == 'suggestion' else None
            tgt = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', int(m.group(1))) if m else None
            if tgt:                              # 模型自己写的「复发：#N …」：并回 #N，不新建
                why = f'{x["evidence"]}；改法：{x["change"]}'
                if tgt['id'] in flagged or tgt['status'] not in ('采纳', '已覆盖'):
                    notes[tgt['id']] = notes.get(tgt['id']) or why
                    if tgt['status'] == '待定':
                        L.absorb_recurrence(conn, tgt['id'], '', why, run['day'], bump=False)
                else:
                    L.absorb_recurrence(conn, tgt['id'], f'日报复盘判为复发：{short(x["evidence"], 300)}', x['change'], run['day'])
                merged.append(tgt['id'])
                continue
            route = x.get('route') or L.default_route(dict(x, area=x.get('area') or sec))
            conn.execute('INSERT INTO self_iterate_items(run_id, day, section, area, target, title, evidence, change, priority, '
                         'signal, source, route, scope) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         (rid, run['day'], sec, x.get('area') or sec, x['target'], x['title'], x['evidence'], x['change'],
                          x.get('priority') or '', x.get('signal') or '', source, route if sec == 'suggestion' else '主脑',
                          x.get('scope') or '麻薯'))
    conn.commit()
    auto = recurrence_items(conn, run, effs, notes) if not incident else []
    conn.execute('UPDATE self_iterate_runs SET status="ok", ended_at=?, report=? WHERE id=?',
                 (time.time(), json.dumps(dict(summary=rep['summary'], sessions=rep['sessions'], followups=rep.get('followups') or [],
                                               docs_governance=rep.get('docs_governance', ''), effects=effs,
                                               context_budget=rep.get('context_budget', ''),
                                               incident=dict(incident) if incident else None),
                                          ensure_ascii=False), rid))
    if incident:
        conn.execute('UPDATE self_iterate_incidents SET status="done" WHERE id=?', (incident['id'],))
    conn.commit()
    items = rows(conn, 'SELECT * FROM self_iterate_items WHERE run_id=? ORDER BY id', rid)
    d = archive_dir(run)
    (d / 'report.json').write_text(json.dumps(rep, ensure_ascii=False, indent=1))
    (d / 'report.md').write_text(report_md(run, rep, items))
    n = len([x for x in items if x['section'] == 'suggestion'])
    brain_n = len([x for x in items if x['section'] == 'suggestion' and x.get('route') == '主脑'])
    guide = ('分流（用户 12-12 定）：route=主脑 的（低风险、事实明确）你直接处理——adopt 要挂 --feature "#N" 或 --commit <sha>，'
             '调度器 / 规则类落实时还要 --guard；route=用户 的（方向 / 花钱 / 用户看得见 / 删改守则）不要 adopt，留待定，每周一张多题卡给用户。'
             '事实可核对的 reject / cover / outdated 照常处理，每周卡末尾会列给用户，可推翻')
    if incident:
        lines = '\n'.join(f'- #{x["id"]} [{x["priority"] or "-"}·{x.get("route") or "-"}] {x["title"]}' for x in items) or '- （没有建议）'
        studio.post(conn, 'system', 'assistant', 'report',
                    f'[系统] 事故小复盘（#{rid}）：{incident["title"]}。\n{clip(rep["summary"], 300)}\n{lines}\n{guide}。'
                    f'看全文：mashu self-iterate list --status 待定；不用打扰用户，结果会写进下一份简报。报告：{d / "report.md"}', target='assistant')
        return items
    bad = [e for e in effs if e['verdict'] in ('复发', '未见效')]
    unlinked = [e for e in effs if e['verdict'] == '待挂号']
    _tell_owner(conn,
                f'自迭代报告（{run["day"]}）好了：{n} 条改进建议（其中 {brain_n} 条归你处理）、{len(items) - n} 条可沉淀项待定'
                + (f'；自动验效发现 {len(bad)} 条复发 / 未见效（' + '、'.join(f'#{e["id"]}' for e in bad) + '），已并回原条目、回到待定' if bad else '')
                + (f'；{len(unlinked)} 条采纳了但没挂功能号（' + '、'.join(f'#{e["id"]}' for e in unlinked[:8]) + '），请 mashu self-iterate link 补上' if unlinked else '')
                + f'。{guide}')
    return items


def execute(rid, incident_id=None):
    """跑一次（已占位的 running 记录）。在后台线程或 CLI 里调用，用自己的连接；任何异常都记成 failed。"""
    conn = studio.db()
    try:
        ensure_tables(conn)
        run = run_row(conn, rid)
        d = archive_dir(run)
        incident = one(conn, 'SELECT * FROM self_iterate_incidents WHERE id=?', incident_id) if incident_id else None
        try:
            if incident:
                governance, effs, ctx = '', [], ''
                text, active = collect_material(conn, incident=incident)
            else:
                pre_run(conn)
                governance = docs_sections(conn, time.time() - float(cfg('self_iterate_hours')) * 3600)
                effs = effects(conn)
                ctx = context_section(conn)
                text, active = collect_material(conn, governance=governance, context=ctx)
            (d / 'input.md').write_text(text)
            conn.execute('UPDATE self_iterate_runs SET input_chars=?, archive=? WHERE id=?', (len(text), str(d), rid))
            conn.commit()
            if not active:
                conn.execute('UPDATE self_iterate_runs SET status="skipped", error=?, ended_at=? WHERE id=?',
                             (f'最近 {cfg("self_iterate_hours")} 小时没有活动', time.time(), rid))
                conn.commit()
                return
            try:
                out, err, code = call_claude(text)
            except TimeoutError as exc:
                (d / 'output.txt').write_text(str(exc))
                return fail(conn, rid, str(exc))
            except FileNotFoundError:
                return fail(conn, rid, f'找不到 claude 可执行文件：{cfg("claude")}')
            (d / 'output.txt').write_text(out + '\n--- stderr ---\n' + err)
            res, e = parse_cli_output(out, err, code)
            record_cost(conn, rid, res)
            if e:
                return fail(conn, rid, e)
            try:
                rep = parse_report(res.get('result'))
            except ValueError as exc:
                return fail(conn, rid, f'报告不是合法 JSON：{exc}')
            rep['docs_governance'] = governance
            rep['context_budget'] = ctx
            rep['effects'] = effs
            store_report(conn, rid, rep, incident)
            try:
                _loop().review_new_items(conn, rid, text)            # 高优先级新建议：独立复核前提
            except Exception:
                traceback.print_exc()
        except Exception as exc:
            traceback.print_exc()
            fail(conn, rid, f'{type(exc).__name__}: {exc}')
    finally:
        conn.close()


# ---------- 查询（CLI / 网页 / 简报） ----------

def pending_count(conn):
    ensure_tables(conn)
    return one(conn, 'SELECT COUNT(*) n FROM self_iterate_items WHERE status="待定"')['n']


def digest_line(conn):
    n = pending_count(conn)
    incs = rows(conn, 'SELECT title, status FROM self_iterate_incidents WHERE ts>? ORDER BY id', time.time() - 86400)
    inc = ('；近 24 小时事故复盘 ' + str(len(incs)) + ' 次：' + '；'.join(f'{x["title"]}（{x["status"]}）' for x in incs[-3:])) if incs else ''
    if not n and not inc:
        return ''
    return f'7. 自迭代：{n} 条待定（mashu self-iterate show）' + inc


def api_data(conn, day=''):
    ensure_tables(conn)
    days = rows(conn, 'SELECT day, GROUP_CONCAT(status) statuses FROM self_iterate_runs GROUP BY day ORDER BY day DESC LIMIT 14')
    day = day or (days[0]['day'] if days else '')
    runs = rows(conn, 'SELECT id, day, trigger, status, started_at, ended_at, model, input_chars, tokens_in, tokens_out, cache_read, '
                      'cache_write, cost, error, archive FROM self_iterate_runs WHERE day=? ORDER BY id', day)
    ok = one(conn, 'SELECT id, report FROM self_iterate_runs WHERE day=? AND status="ok" AND trigger!="incident" '
                   'ORDER BY id DESC LIMIT 1', day)
    report = json.loads(ok['report'] or '{}') if ok else {}
    items = rows(conn, 'SELECT * FROM self_iterate_items WHERE run_id=? ORDER BY id', ok['id']) if ok else []
    # 当天的事故复盘：条目单列，来源标「事故」
    incidents = []
    for r in rows(conn, 'SELECT id, report FROM self_iterate_runs WHERE day=? AND status="ok" AND trigger="incident" ORDER BY id', day):
        rr = json.loads(r['report'] or '{}')
        incidents.append(dict(run_id=r['id'], incident=rr.get('incident') or {}, summary=rr.get('summary') or '',
                              items=rows(conn, 'SELECT * FROM self_iterate_items WHERE run_id=? ORDER BY id', r['id'])))
    for x in items + [y for i in incidents for y in i['items']]:
        x['signal_text'] = signal_text(load_signal(x.get('signal'))) if x.get('signal') else ''
    return dict(days=days, day=day, runs=runs, run_id=ok['id'] if ok else None, report=report, items=items,
                incidents=incidents, pending=pending_count(conn), **loop_view(conn))


def _next_weekly(L):
    slot = L.weekly_slot()
    return (slot if slot > datetime.datetime.now() else slot + datetime.timedelta(days=7)).strftime('%m-%d %H:%M')


def loop_view(conn):
    """#55 闭环看板：所有待定 + 近 30 天的条目按阶段分栏（阶段现算，验效结论用最近一次日报存下的）、周卡、规则台账、回归场景。"""
    L = _loop()
    try:
        last = json.loads(studio.meta_get(conn, 'selfiter_effects_last') or '{}')
    except ValueError:
        last = {}
    since = (datetime.date.today() - datetime.timedelta(days=30)).isoformat()
    cols = ('id', 'day', 'section', 'area', 'title', 'status', 'priority', 'scope', 'route', 'source', 'feature', 'commit_sha',
            'landed_at', 'guard', 'guard_note', 'guard_state', 'recur_count', 'review', 'note', 'decided_by', 'decided_at',
            'superseded_by', 'card_id', 'target', 'change')
    board = []
    for x in rows(conn, f'SELECT {", ".join(cols)}, signal FROM self_iterate_items WHERE (status="待定" OR day>=?) '
                        'AND superseded_by IS NULL ORDER BY id DESC LIMIT 400', since):
        x['stage'] = L.item_stage(conn, x, dict(verdict=last[str(x['id'])]) if str(x['id']) in last else None)
        x['signal_text'] = signal_text(load_signal(x.get('signal'))) if x.get('signal') else ''
        x.pop('signal', None)
        board.append(x)
    counts = {}
    for x in board:
        counts[x['stage']] = counts.get(x['stage'], 0) + 1
    out = dict(board=board, stage_counts=counts, scopes=sorted({x['scope'] or '麻薯' for x in board}))
    try:
        card = one(conn, 'SELECT id, status, created_at, summary FROM reports WHERE dedupe_key LIKE "selfiter-weekly-%" ORDER BY id DESC LIMIT 1')
        out['weekly'] = dict(week=studio.meta_get(conn, 'selfiter_weekly_week') or '', card=card,
                             next=_next_weekly(L) if cfg('self_iterate_weekly_enabled') else '')
    except Exception:
        out['weekly'] = {}
    try:
        import selfiter_ledger
        import selfiter_regress
        out['ledger'] = selfiter_ledger.summary(conn)
        out['regress'] = dict(scenes=selfiter_regress.load_scenes(), last=selfiter_regress.last_results(conn))
    except Exception:
        out['ledger'], out['regress'] = {}, {}
    return out


# ---------- CLI ----------

# 12-01（#100）：靠关键词匹配、容易误报 / 漏报的旧信号，对齐到调度器直接写的结构化事件
#  #29/#46/#59：用户卡挂久 → card-stale-blocking/warn（仅「阻塞功能且用户活跃时段累计 >6 小时」才是 warn，离线夜晚不算）
#  #57：人工卡被转回 / 催办给子脑 → human-card-reassigned/warn
SIGNAL_ALIGN = {
    29: 'event:card-stale-blocking/warn | 下降',
    46: 'event:card-stale-blocking/warn | 下降',
    59: 'event:card-stale-blocking/warn | 下降',
    57: 'event:human-card-reassigned/warn | 降到0',
}


def align_signals(conn, mapping=None):
    """把 SIGNAL_ALIGN 里列的条目的生效信号改成结构化事件信号（只改存在且信号不同的条目；不改状态、不改落实时间）。返回 [(编号, 旧信号文本, 新信号文本)]。"""
    ensure_tables(conn)
    done = []
    for iid, text in (mapping or SIGNAL_ALIGN).items():
        x = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', iid)
        if not x:
            continue
        new = parse_signal(text)
        old = load_signal(x.get('signal'))
        if old == new:
            continue
        conn.execute('UPDATE self_iterate_items SET signal=? WHERE id=?', (json.dumps(new, ensure_ascii=False), iid))
        done.append((iid, signal_text(old), signal_text(new)))
    conn.commit()
    return done


ACTIONS = ['run', 'material', 'show', 'list', 'effects', 'adopt', 'reject', 'cover', 'outdated', 'reset', 'signal', 'supersede',
           'align-signals', 'link', 'route', 'sync', 'guard-check', 'ledger', 'regress', 'weekly', 'migrate-recur', 'overturn', 'rule']


def add_parser(sub):
    s = sub.add_parser('self-iterate', help='每日自迭代报告与闭环')
    s.add_argument('action', choices=ACTIONS)
    s.add_argument('ids', nargs='*', help='adopt/reject/cover/outdated/reset/signal/supersede/link/route/overturn/guard-check：条目编号；'
                                          'show：日期；rule：add / edit / archive；route：编号前不用写，--route 给值')
    s.add_argument('--force', action='store_true'); s.add_argument('--note'); s.add_argument('--status')
    s.add_argument('--signal', help='采纳 / 已覆盖时写明怎么看出生效（signal 动作只改信号不改状态）。' + SIGNAL_HELP
                   + '。例：--signal "audit:restart-server@executive | 下降"')
    s.add_argument('--superseded-by', '--by', dest='superseded_by', help='接替该条目的新条目编号（0 表示清除，#79）')
    s.add_argument('--days', type=int, default=14); s.add_argument('--hours', type=float)
    # #55 闭环
    s.add_argument('--feature', help='采纳：改法并进哪个功能，如 "#55" 或 "cysj#7"（采纳必须挂功能号或提交号）')
    s.add_argument('--commit', help='采纳：主脑直接小修的提交号（在 main 上）')
    s.add_argument('--guard', help='守护文件路径（仓库内的测试 / hook / lint / 检查脚本，或 tests/regressions/<场景>）；调度器 / 规则类落实时必须有')
    s.add_argument('--guard-note', dest='guard_note', help='没有文件守护时，写明人工确认的方法（提示词 / 记忆 / 工作流类可用；信号写「无」时必填）')
    s.add_argument('--red-at', dest='red_at', help='guard-check：修复提交号。守护在它的父提交上必须失败，才算能复现原问题')
    s.add_argument('--route', help='分流：主脑 | 用户（route 动作；也可在 link 时一并改）')
    s.add_argument('--scope', help='范围：麻薯 / 网页 / agent team / 网关 / 项目:<id> / bot:<项目>/<bot>；list 时按它筛选')
    s.add_argument('--replaces', help='规则总量到上限时，新规则要先删哪条旧的（规则编号，mashu self-iterate ledger 里有）')
    s.add_argument('--stage', help='list：按闭环阶段筛选（待定 / 待挂号 / 待落实 / 待守护 / 已落实 / 生效 / 复发 …）')
    s.add_argument('--apply', action='store_true', help='migrate-recur：真正执行（默认只预览）')
    s.add_argument('--dry-run', dest='dry_run', action='store_true', help='weekly：只预览周卡，不发')
    s.add_argument('--times', type=int, default=None, help='regress：每个场景连跑几次（默认 3，pass^3）')
    s.add_argument('--file', help='rule：docs/memory 下的规则文件名，如 守则.md')
    s.add_argument('--text', help='rule add / edit：整行新内容')
    s.add_argument('--match', help='rule edit / archive：要命中恰好一行的子串')


def item_line(x):
    return (f'#{x["id"]} [{x["status"]}][{SECTIONS.get(x["section"], x["section"])}' + (f'·{x["area"]}' if x['section'] == 'suggestion' else '')
            + (f'·{x["priority"]}' if x['priority'] else '') + (f'·分流{x["route"]}' if x.get('route') else '')
            + (f'·{x["scope"]}' if x.get('scope') and x['scope'] != '麻薯' else '') + f'] {x["title"]}'
            + (f'\n    位置：{x["target"]}' if x['target'] else '') + (f'\n    依据：{x["evidence"]}' if x['evidence'] else '')
            + (f'\n    改法：{x["change"]}' if x['change'] else '')
            + (f'\n    生效信号：{signal_text(load_signal(x["signal"]))}' if x.get('signal') else '')
            + (f'\n    接替：由 #{x["superseded_by"]} 接替' if x.get('superseded_by') else '')
            + (f'\n    落实：{x.get("feature") or ""} {_short_commit(x.get("commit_sha"))}'.rstrip() + (f'，上线 {hm(x["landed_at"])}' if x.get('landed_at') else '，还没落实上线')
               if (x.get('feature') or x.get('commit_sha')) else '')
            + (f'\n    守护：{x["guard"]}（{x.get("guard_state") or "未验证"}）' if x.get('guard') else '')
            + (f'\n    人工确认：{x["guard_note"]}' if x.get('guard_note') else '')
            + (f'\n    复核：{x["review"]}' if x.get('review') else '')
            + (f'\n    来源：{x["source"]}' if x.get('source') and x['source'] != '日报' else '')
            + (f'\n    备注：{x["note"]}（{x["decided_by"]}）' if x['note'] else ''))


def show_text(conn, day=''):
    data = api_data(conn, day)
    if not data['runs']:
        return '还没有自迭代记录' + (f'（{day}）' if day else '')
    out = [f'自迭代 {data["day"]}']
    for r in data['runs']:
        out.append(f'  运行 #{r["id"]} {r["trigger"]} {r["status"]} 模型 {r["model"]}'
                   + (f' ${r["cost"]:.4f}' if r['cost'] else '') + (f' 原因：{r["error"]}' if r['error'] else ''))
    if data['run_id']:
        rep = data['report']
        out += ['', '总结：' + (rep.get('summary') or '（无）'), '', '条目：'] + [item_line(x) for x in data['items']]
        if not data['items']:
            out.append('  没有建议')
        effs = rep.get('effects') or []
        if effs:
            out += ['', f'自动验效（{len(effs)}）：'] + ['  ' + effect_line(e)[2:] for e in effs]
        fu = rep.get('followups') or []
        if fu:
            out += ['', f'已采纳改动的效果（{len(fu)}）：'] + [f'  {x["item"]} {x["status"]}：{x["evidence"]}' for x in fu]
        out += ['', f'会话 review（{len(rep.get("sessions") or [])}）：']
        out += [f'  {s["session"]} {s["role"]} {s["effect"]}：{s["comment"]}' for s in rep.get('sessions') or []]
        if rep.get('docs_governance'):
            out += ['', rep['docs_governance']]
        if rep.get('context_budget'):
            out += ['', rep['context_budget']]
    for inc in data['incidents']:
        out += ['', f'事故小复盘 #{inc["run_id"]}：{inc["incident"].get("title", "")}', '  ' + (inc['summary'] or '（无总结）')]
        out += [item_line(x) for x in inc['items']]
    if data['run_id'] or data['incidents']:
        out += ['', '采纳：mashu self-iterate adopt <编号…> --signal "…" --note "怎么落实"；不采纳：reject；已被别的改动解决：cover（--note 写清是哪个机制覆盖的）；'
                '不再成立：outdated；撤销：reset；只补信号：signal <编号> --signal "…"；验效：effects']
    return '\n'.join(out)


def _need_brain(conn):
    c = studio.env_camera(conn)
    if c and c['role'] != 'assistant':
        raise SystemExit('只有主脑能标记自迭代建议（或用户在终端里）')
    return c


def _stage_of(conn, x):
    try:
        last = json.loads(studio.meta_get(conn, 'selfiter_effects_last') or '{}')
    except ValueError:
        last = {}
    return _loop().item_stage(conn, x, dict(verdict=last[str(x['id'])]) if str(x['id']) in last else None)


def _short_commit(sha):
    """显示用：「项目:sha」保留项目前缀（#60 E），sha 取 8 位。"""
    proj, _, rest = str(sha or '').rpartition(':')
    return f'{proj}:{rest[:8]}' if proj else rest[:8]


ADOPT_HELP = ('采纳必须挂功能号或提交号（没人落实的采纳不算数）：--feature "#N"（改法并进的功能）或 --commit <sha>（主脑直接小修的提交）。'
              '调度器 / 规则类落实时还要 --guard <守护文件>（修复前必须能复现问题），其余可 --guard-note 写人工确认方法')


def _link_args(conn, args, x):
    """从 --feature / --commit / --guard / --guard-note 解析出要写的列（校验过）。没给的不返回。"""
    L = _loop()
    out = {}
    if getattr(args, 'feature', None):
        ref = L.parse_feature(args.feature)
        if not ref:
            raise SystemExit(f'--feature 看不懂：{args.feature}（写 "#55" 或 "cysj#7"）')
        try:
            L.resolve_feature(conn, ref)
        except ValueError as exc:
            raise SystemExit(str(exc))
        out['feature'] = L.feature_text(*ref)
    if getattr(args, 'commit', None):
        try:
            full = L.commit_exists(args.commit)
        except ValueError as exc:
            raise SystemExit(str(exc))
        if not full:
            raise SystemExit(f'找不到提交 {args.commit}（麻薯仓库的提交号至少 7 位；别的项目写 <项目>:<sha>，如 caesar-games:8bcf479）')
        out['commit_sha'] = full
    if getattr(args, 'guard', None):
        try:
            gf, rest, _ = L.split_project(args.guard)
        except ValueError as exc:
            raise SystemExit(str(exc))
        root = L.project_root(gf)
        gp = rest.split('::', 1)[0].strip()
        if not (root / gp).exists():
            raise SystemExit(f'守护文件 {gp} 不存在（在 {root} 里找的：测试、hook、lint 或检查脚本，或 tests/regressions/<场景>；'
                             '别的项目写 <项目>:<路径>）')
        out['guard'] = (f'{gf["id"]}:{rest}' if root != L.repo_root() else rest).strip()
    if getattr(args, 'guard_note', None):
        out['guard_note'] = args.guard_note.strip()
    if getattr(args, 'scope', None):
        out['scope'] = L.normalize_scope(args.scope)
    if getattr(args, 'route', None):
        if args.route not in L.ROUTES:
            raise SystemExit(f'--route 只能是 {" / ".join(L.ROUTES)}')
        out['route'] = args.route
    return out


def _set_cols(conn, iid, cols):
    if cols:
        conn.execute(f'UPDATE self_iterate_items SET {", ".join(f"{k}=?" for k in cols)} WHERE id=?', (*cols.values(), iid))
        conn.commit()


def _get_items(conn, ids):
    out = []
    for i in ids:
        x = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', int(i.lstrip('#'))) if i.lstrip('#').isdigit() else None
        if not x:
            raise SystemExit(f'没有条目 {i}')
        out.append(x)
    return out


def cmd_loop(conn, args):
    """#55 闭环的子动作。返回 True 表示已处理。"""
    L = _loop()
    a = args.action
    if a == 'sync':
        landed = L.refresh_landing(conn)
        done = L.apply_weekly(conn)
        print('新落实：' + ('、'.join(f'#{i}' for i in landed) or '无') + '；周卡应用：' + ('、'.join(f'#{i} {act}' for i, act in done) or '无'))
        for x in rows(conn, 'SELECT * FROM self_iterate_items WHERE status IN ("采纳","已覆盖") AND section="suggestion" '
                            'AND (landed_at IS NULL OR guard IS NULL OR guard="") ORDER BY id DESC LIMIT 30'):
            print(f'  #{x["id"]} {_stage_of(conn, x)} {short(x["title"], 60)}')
        return True
    if a == 'link':
        who = studio.actor_label(_need_brain(conn))
        if not args.ids:
            raise SystemExit('给出条目编号：mashu self-iterate link 12 --feature "#55" [--guard tests/test_x.py]')
        for x in _get_items(conn, args.ids):
            if x['status'] not in ('采纳', '已覆盖'):
                raise SystemExit(f'#{x["id"]} 现在是「{x["status"]}」，只有采纳 / 已覆盖的条目才能挂号')
            cols = _link_args(conn, args, x)
            if not cols:
                raise SystemExit('link 要至少给一个：--feature / --commit / --guard / --guard-note / --scope / --route')
            if 'feature' in cols or 'commit_sha' in cols:
                cols.update(landed_at=None, landed_sha='')
            _set_cols(conn, x['id'], cols)
            L.refresh_landing(conn, ids={x['id']})
            x2 = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', x['id'])
            studio.audit(conn, who, 'self-iterate-link', detail=f'#{x["id"]} ' + ' '.join(f'{k}={v}' for k, v in cols.items() if v not in (None, '')))
            print(f'#{x["id"]} → {_stage_of(conn, x2)}'
                  + (f'（{L.landing(conn, x2)["reason"]}）' if _stage_of(conn, x2) == '待落实' else ''))
        return True
    if a == 'route':
        who = studio.actor_label(_need_brain(conn))
        if args.route not in L.ROUTES:
            raise SystemExit('route 动作要 --route 主脑|用户')
        for x in _get_items(conn, args.ids):
            _set_cols(conn, x['id'], dict(route=args.route))
            studio.audit(conn, who, 'self-iterate-route', detail=f'#{x["id"]} → {args.route}')
            print(f'#{x["id"]} 分流 → {args.route}')
        return True
    if a == 'guard-check':
        _need_brain(conn)
        for x in _get_items(conn, args.ids):
            state, msg = L.check_guard(conn, x, args.red_at)
            print(f'#{x["id"]} 守护 {x.get("guard") or "（没有）"} → {state or "无"}：{short(msg, 200)}')
        return True
    if a == 'ledger':
        import selfiter_ledger
        r = selfiter_ledger.sync_rules(conn)
        print(f'（台账同步：{r["total"]} 条，新增 {r["new"]}，消失 {r["removed"]}）')
        print(selfiter_ledger.ledger_text(conn))
        return True
    if a == 'regress':
        import selfiter_regress
        res = selfiter_regress.run_all(conn, args.times, set(args.ids) or None)
        for r in res:
            print(f'{"通过" if r["ok"] else "失败"} {r["id"]}（{r["passed"]}/{r["runs"]} 次，{r["secs"]} 秒）' + (f'\n    {r["out"][-300:]}' if not r['ok'] else ''))
        if not res:
            print('tests/regressions 里没有场景' if not args.ids else f'没有场景 {args.ids}')
        elif not all(r['ok'] for r in res):
            raise SystemExit(1)
        return True
    if a == 'weekly':
        res = L.make_weekly(conn, dry=args.dry_run)
        if not res:
            print('这周没有要问用户的条目')
            return True
        print(res['text'])
        for i, q in enumerate(res['questions'], 1):
            print(f'\n{i}. {q["header"]}：{q["question"]}\n   选项：' + ' | '.join(o['label'] for o in q['options']) + f'；推荐：{q["recommend"]}（{q.get("reason", "")}）')
        print('\n（预览，没有发卡）' if args.dry_run else f'\n已发卡 #{res["report"]["id"]}')
        return True
    if a == 'migrate-recur':
        if args.apply:
            studio_c = studio.env_camera(conn)
            if studio_c and studio_c['role'] != 'assistant':
                raise SystemExit('只有主脑能执行复发归并（或用户在终端里）；不带 --apply 可以预览')
        r = L.migrate_recurrence(conn, apply=args.apply)
        print('\n'.join(r['lines']) or '没有需要归并的复发链')
        print(f'{"已归并" if args.apply else "预览"}：{r["groups"]} 条原条目，并入 {r["members"]} 条复发条目'
              + (f'；{len(r["orphans"])} 条找不到原条目没动：' + '、'.join(f'#{i}' for i in r['orphans'][:20]) if r['orphans'] else '')
              + ('' if args.apply else '。确认后加 --apply'))
        return True
    if a == 'overturn':
        c = studio.env_camera(conn)
        who = '用户' if not c else studio.actor_label(c)
        done = L.overturn(conn, [int(i.lstrip('#')) for i in args.ids if i.lstrip('#').isdigit()], who, args.note or '')
        print('\n'.join(f'#{i} 原「{st}」→ 待定（走用户分流，进下一张周卡）' for i, st in done) or '没有可推翻的条目（待定的不用推翻）')
        return True
    if a == 'rule':
        import selfiter_ledger
        _need_brain(conn)
        op = args.ids[0] if args.ids else ''
        if op not in ('add', 'edit', 'archive') or not args.file:
            raise SystemExit('用法：mashu self-iterate rule add --file 守则.md --text "…" | edit --file 守则.md --match "旧行里的一段" --text "新整行" | '
                             'archive --file 守则.md --match "…"（一次只改一行，由脚本合并，不整份重写）')
        try:
            msg = selfiter_ledger.rule_edit(op, args.file, args.text or '', args.match or '')
        except ValueError as exc:
            raise SystemExit(str(exc))
        studio.audit(conn, studio.actor_label(studio.env_camera(conn)), f'self-iterate-rule-{op}', detail=f'{args.file} {args.match or ""} {short(args.text, 60)}')
        print(msg)
        return True
    return False


def cmd(args):
    conn = studio.db()
    ensure_tables(conn)
    if args.action in ('sync', 'link', 'route', 'guard-check', 'ledger', 'regress', 'weekly', 'migrate-recur', 'overturn', 'rule'):
        cmd_loop(conn, args)
        return
    if args.action == 'material':
        text, active = collect_material(conn, args.hours)
        print(text)
        print(f'\n---\n{len(text)} 字；' + ('有活动' if active else '没有活动（run 会记为 skipped）'))
    elif args.action == 'run':
        rid = claim_run(conn, 'manual', args.force)
        print(f'自迭代 #{rid} 开始（模型 {cfg("self_iterate_model")}，可能要几分钟）…', flush=True)
        execute(rid)
        r = run_row(conn, rid)
        if r['status'] != 'ok':
            print(f'#{rid} {r["status"]}：{r["error"]}' + (f'\n存档：{r["archive"]}' if r['archive'] else ''))
            return
        print(show_text(conn, r['day']))
    elif args.action == 'show':
        print(show_text(conn, args.ids[0] if args.ids else ''))
    elif args.action == 'effects':
        effs = effects(conn, days=args.days)
        print('\n'.join(effect_line(e) for e in effs) or '近期没有采纳 / 已覆盖的建议')
    elif args.action == 'align-signals':
        c = studio.env_camera(conn)
        if c and c['role'] != 'assistant':
            raise SystemExit('只有主脑能改自迭代建议的信号（或用户在终端里）')
        changed = align_signals(conn)
        for iid, a, b in changed:
            studio.audit(conn, studio.actor_label(c), 'self-iterate-signal', detail=f'#{iid} {b}（对齐结构化事件）')
        print('\n'.join(f'#{i} 信号 {a} → {b}' for i, a, b in changed) or '没有需要对齐的条目')
    elif args.action == 'list':
        day = (datetime.date.today() - datetime.timedelta(days=args.days)).isoformat()
        sql, a = 'SELECT * FROM self_iterate_items WHERE day>=?', [day]
        if args.status:
            sql, a = sql + ' AND status=?', a + [args.status]
        if args.scope:
            sql, a = sql + ' AND IFNULL(NULLIF(scope,""),"麻薯")=?', a + [_loop().normalize_scope(args.scope)]
        if args.route:
            sql, a = sql + ' AND route=?', a + [args.route]
        items = rows(conn, sql + ' ORDER BY id', *a)
        if args.stage:
            items = [x for x in items if _stage_of(conn, x) == args.stage]
        print('\n'.join(item_line(x) for x in items) or '没有条目')
    else:
        decide(conn, args)


def decide(conn, args):
    """adopt / reject / cover / outdated / reset / signal / supersede。"""
    L = _loop()
    c = _need_brain(conn)
    if not args.ids:
        raise SystemExit('给出条目编号，如 mashu self-iterate adopt 12 13')
    who = studio.actor_label(c)
    try:
        given = parse_signal(args.signal) if args.signal is not None else None
    except ValueError as exc:
        raise SystemExit(f'--signal 不对：{exc}\n{SIGNAL_HELP}')
    if given and given['kind'] != 'none':
        try:
            signal_times(conn, given)
        except ValueError as exc:
            raise SystemExit(f'--signal 查不了：{exc}')
    if args.action == 'signal' and not given:
        raise SystemExit('signal 动作要带 --signal "…"。' + SIGNAL_HELP)
    sup_raw = getattr(args, 'superseded_by', None)
    sup_id = None
    if sup_raw is not None:
        s_val = str(sup_raw).strip().lstrip('#')
        if not s_val.isdigit():
            raise SystemExit(f'--superseded-by 要给条目编号（或 0 清除）：{sup_raw}')
        sup_id = int(s_val)
        if sup_id and not one(conn, 'SELECT id FROM self_iterate_items WHERE id=?', sup_id):
            raise SystemExit(f'找不到接替条目 #{sup_id}')
    if args.action == 'supersede' and sup_raw is None:
        raise SystemExit('supersede 动作要带 --by <接替条目编号>（如 mashu self-iterate supersede 40 61 --by 47；0 表示清除）')
    items = []
    for i in args.ids:
        x = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', int(i.lstrip('#'))) if i.lstrip('#').isdigit() else None
        if not x:
            raise SystemExit(f'没有条目 {i}')
        if sup_id and sup_id == x['id']:
            raise SystemExit(f'#{x["id"]} 不能接替自己')
        if sup_id:
            cur = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', sup_id)
            seen = {x['id']}
            while cur and cur.get('superseded_by'):
                if int(cur['superseded_by']) in seen:
                    raise SystemExit(f'#{x["id"]} → #{sup_id} 会形成循环接替')
                seen.add(int(cur['superseded_by']))
                cur = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', int(cur['superseded_by']))
        sig = given or load_signal(x.get('signal'))
        cols = {}
        if args.action in ('adopt', 'cover') and x['section'] == 'suggestion':
            if not sig:
                raise SystemExit(f'#{x["id"]} 没有生效信号，采纳 / 判已覆盖要带 --signal（之后的报告据此自动验效；确实无法量化写 --signal 无，'
                                 '同时 --guard-note 写人工确认的方法）。\n' + SIGNAL_HELP)
            cols = _link_args(conn, args, x)
            feature = cols.get('feature') or (x.get('feature') or '')
            commit = cols.get('commit_sha') or (x.get('commit_sha') or '')
            if not feature and not commit and 'feature' not in cols:
                ref = L.parse_feature(args.note or x.get('note') or '') if '并进' in (args.note or x.get('note') or '') else None
                if ref:
                    try:
                        L.resolve_feature(conn, ref)
                        feature = cols['feature'] = L.feature_text(*ref)
                    except ValueError:
                        pass
            if args.action == 'adopt' and not (feature or commit):
                raise SystemExit(f'#{x["id"]} 没挂功能号或提交号，不能采纳。\n{ADOPT_HELP}\n例：mashu self-iterate adopt {x["id"]} --signal "…" --feature "#55"')
            if args.action == 'cover' and not (feature or commit or (args.note or x.get('note') or '').strip()):
                raise SystemExit(f'#{x["id"]} 判已覆盖要指出覆盖它的具体机制：--note 写提交 / 函数 / 规则原文，或 --feature / --commit')
            if c and x.get('route') == '用户' and args.action == 'adopt':
                raise SystemExit(f'#{x["id"]} 是方向类（route=用户：方向 / 花钱 / 用户看得见 / 删改守则），主脑不能自行采纳，'
                                 '留待定，每周一张多题卡由用户定；认为分流错了用 mashu self-iterate route {} --route 主脑 改'.format(x['id']))
            if sig['kind'] == 'none' and not (cols.get('guard_note') or x.get('guard_note') or cols.get('guard') or x.get('guard')):
                raise SystemExit(f'#{x["id"]} 信号写「无」（无法量化）时必须 --guard-note 写明人工确认的方法（或给 --guard 守护文件）')
            if given and given['kind'] != 'none':
                errs, warns = signal_problems(conn, given)
                if errs:
                    raise SystemExit(f'#{x["id"]} 信号不合格：' + '；'.join(errs))
                for w in warns:
                    print(f'#{x["id"]} 提醒：{w}')
            if args.action == 'adopt' and x.get('area') == 'rules' and '守则' in (x.get('target') or ''):
                import selfiter_ledger
                cap = selfiter_ledger.caps(conn)['rules_items']
                if cap['over'] and not args.replaces:
                    raise SystemExit(f'#{x["id"]} 要加守则，但守则已经 {cap["count"]} 条、超过上限 {cap["limit"]}：新规则要先删一条旧的。'
                                     '加 --replaces <规则编号>（mashu self-iterate ledger 列出 30 天没触发的，rule archive 移入存档）')
            if 'feature' in cols or 'commit_sha' in cols:
                cols.update(landed_at=None, landed_sha='', guard_state='')
        elif args.action == 'reset':
            cols = dict(feature='', commit_sha='', landed_at=None, landed_sha='', guard_state='')
        items.append((x, sig, cols))
    for x, sig, cols in items:
        sig_json = json.dumps(sig, ensure_ascii=False) if sig else (x.get('signal') or '')
        if args.action == 'supersede':
            new_sup = sup_id if sup_id else None
            conn.execute('UPDATE self_iterate_items SET superseded_by=? WHERE id=?', (new_sup, x['id']))
            conn.commit()
            desc = f'由 #{new_sup} 接替' if new_sup else '清除接替'
            studio.audit(conn, who, 'self-iterate-supersede', detail=f'#{x["id"]} {desc}')
            print(f'#{x["id"]} → {desc}')
            continue
        if args.action == 'signal':
            conn.execute('UPDATE self_iterate_items SET signal=? WHERE id=?', (sig_json, x['id']))
            if sup_raw is not None:
                conn.execute('UPDATE self_iterate_items SET superseded_by=? WHERE id=?', (sup_id if sup_id else None, x['id']))
            conn.commit()
            studio.audit(conn, who, 'self-iterate-signal', detail=f'#{x["id"]} {signal_text(sig)}')
            print(f'#{x["id"]} 信号 → {signal_text(sig)}')
            continue
        status = STATUS_OF[args.action]
        note = args.note if args.note is not None else ('' if args.action == 'reset' else x['note'])
        if args.replaces and args.action == 'adopt':
            note = ((note or '') + f'；替换规则 {args.replaces}').strip('；')
        new_sup = (sup_id if sup_id else None) if sup_raw is not None else (None if args.action == 'reset' else x.get('superseded_by'))
        conn.execute('UPDATE self_iterate_items SET status=?, note=?, decided_by=?, decided_at=?, signal=?, superseded_by=? WHERE id=?',
                     (status, note, '' if args.action == 'reset' else who,
                      '' if args.action == 'reset' else studio.now_iso(), sig_json, new_sup, x['id']))
        _set_cols(conn, x['id'], cols)
        conn.commit()
        landed = L.refresh_landing(conn, ids={x['id']}) if args.action in ('adopt', 'cover') else []
        studio.audit(conn, who, f'self-iterate-{args.action}', detail=f'#{x["id"]} {x["title"]}' + (f'：{note}' if note else ''))
        tail = ''
        if args.action in ('adopt', 'cover') and x['section'] == 'suggestion':
            x2 = one(conn, 'SELECT * FROM self_iterate_items WHERE id=?', x['id'])
            st = _stage_of(conn, x2)
            tail = f'（{st}' + (f'：{L.landing(conn, x2)["reason"]}' if st == '待落实' else '') + '）'
            if st in ('待守护',) or (st == '待落实' and L.guard_required(x2) == 'file' and not L.guard_ok(x2)):
                tail += '；落实时还要 --guard（调度器 / 规则类没有守护不算落实）'
        print(f'#{x["id"]} → {status}：{x["title"]}' + (f'（信号 {signal_text(sig)}）' if sig else '')
              + (f'（由 #{new_sup} 接替）' if new_sup else '') + tail)
