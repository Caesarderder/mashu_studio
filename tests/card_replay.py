#!/usr/bin/env python3
"""#51 卡片减量：按最近 N 天的真实数据分类「到用户手上的卡」，并回放新规则量出每天剩几张。

只读：用 sqlite 的 mode=ro 打开数据库，不写任何东西。建议先做一份副本：
    sqlite3 "file:state/studio.db?mode=ro" ".backup /tmp/m51/studio.db"
    python3 tests/card_replay.py /tmp/m51/studio.db [--days 14] [--end 时间戳] [--json]

「到用户手上」= 卡的 holder 最后是 executive，或路由里有从 executive 手上转走的记录。
不是 unittest 用例（文件名不以 test_ 开头），测试会 import 这里的分类函数。
"""
import argparse
import collections
import datetime
import json
import re
import sqlite3
import sys
import time

# 必须用户拍板、合并也不能丢的类别（AC3）
MUST = ('kickoff', 'accept', 'release', 'irreversible', 'human')
CAT_LABEL = {
    'repeat': '重复刷卡（被取代）', 'notify': '通报（fyi/done/tell）', 'sysremind': '系统提醒（预算等）',
    'kickoff': '开工', 'accept': '验收 / 看效果', 'release': '上线 / 发布批准', 'irreversible': '不可逆 / 生产操作',
    'human': '需要真人（--human）', 'ext-ask': '外部工单提问 / 补证', 'direction': '方向 / 产品决定',
    'ops': '运维 / 工程内部（可代答）',
}
SYNC_MINUTES = 10           # 卡发出前这么久内用户在同项目或主对话说过话 = 用户正在对话里（同步卡）

_ACC = re.compile(r'验收|截图|录屏|看效果|试玩|试听|还要改')
_REL = re.compile(r'上线|发布|release|合入\s*main|合回\s*main|推送\s*origin|部署')
_OPS = re.compile(r'磁盘|内存|进程|重启|续做|开新会话|新会话|清理|Docker|槽位|推送方式|止血')
_EXT_TYPE = re.compile(r'/req/\d+\s*([^：:]+)[：:]')


def meta_of(r):
    try:
        m = json.loads(r.get('meta') or '{}')
        return m if isinstance(m, dict) else {}
    except (TypeError, ValueError):
        return {}


def route_of(r):
    try:
        return json.loads(r.get('route') or '[]')
    except (TypeError, ValueError):
        return []


def msg_type(r):
    mt = r.get('msg_type')
    if mt:
        return mt
    if r.get('gate') or r.get('kind') in ('gate', 'confirm'):
        return 'approve'
    if r.get('kind') == 'ask':
        return 'ask'
    if r.get('kind') in ('stage-done', 'sequence-done'):
        return 'done'
    return 'fyi'


def reached_user(r):
    if r.get('holder') == 'executive':
        return True
    return any(s.get('level') == 'executive' and s.get('action') == 'pass' for s in route_of(r))


def user_answer(r):
    for s in route_of(r):
        if s.get('action') == 'answer' and s.get('level') == 'executive':
            return s
    return None


def category(r):
    """一张到用户手上的卡属于哪一类（按优先级，先命中先算）。"""
    m = meta_of(r)
    summ = r.get('summary') or ''
    if r.get('status') == 'superseded':
        return 'repeat'
    if r.get('kind') in ('tell', 'report', 'stage-done', 'sequence-done') or msg_type(r) in ('fyi', 'done'):
        return 'notify'
    if (r.get('dedupe_key') or '').startswith(('budget-', 'stale-')):
        return 'sysremind'
    if r.get('gate') == 'kickoff':
        return 'kickoff'
    if r.get('gate') in ('prod', 'irreversible'):
        return 'irreversible'
    if m.get('external'):
        t = _EXT_TYPE.search(summ)
        t = t.group(1).strip() if t else ''
        if t in ('发布批准', '上线确认'):
            return 'release'
        if t == '验收':
            return 'accept'
        if t == '方案确认':
            return 'direction'
        return 'ext-ask'
    if m.get('human'):
        return 'human'
    opts = r.get('options') or ''
    if _ACC.search(summ) or '还要改' in opts:
        return 'accept'
    if _REL.search(summ):
        return 'release'
    if _OPS.search(summ):
        return 'ops'
    return 'direction'


def load(db, days, end):
    conn = sqlite3.connect(f'file:{db}?mode=ro', uri=True)
    conn.row_factory = sqlite3.Row
    start = end - days * 86400
    cards = [dict(r) for r in conn.execute('SELECT * FROM reports WHERE created_at>? AND created_at<=? ORDER BY id', (start, end))]
    iso0 = datetime.datetime.fromtimestamp(start - 86400).astimezone().isoformat()
    msgs = []
    for m in conn.execute('SELECT ts, channel FROM messages WHERE sender="executive" AND ts>=? ORDER BY id', (iso0,)):
        try:
            msgs.append((datetime.datetime.fromisoformat(m['ts']).timestamp(), m['channel'] or ''))
        except (TypeError, ValueError):
            continue
    for a in conn.execute('SELECT ts, film_id FROM audit WHERE actor="executive" AND ts>=?', (iso0,)):
        try:        # 用户在网页上的操作（答卡、开工……）也算在场；没有项目的操作按主对话算，对所有项目都成立
            msgs.append((datetime.datetime.fromisoformat(a['ts']).timestamp(), a['film_id'] or 'assistant'))
        except (TypeError, ValueError):
            continue
    msgs.sort()
    nudges = conn.execute('SELECT COUNT(*) FROM messages WHERE sender="assistant" AND text LIKE "还有 % 张卡在等你%" AND ts>=?',
                          (datetime.datetime.fromtimestamp(start).astimezone().isoformat(),)).fetchone()[0]
    conn.close()
    return [r for r in cards if reached_user(r)], msgs, nudges


def is_sync(r, msgs, minutes=SYNC_MINUTES):
    """发卡前 minutes 分钟内，用户在这个项目或主对话说过话、或在网页上操作过这个项目：用户正坐在对话前（同 studio.user_in_dialog）。"""
    t = r['created_at']
    chans = (r.get('film_id') or 'assistant', 'assistant')
    for ts, ch in reversed(msgs):
        if ts > t:
            continue
        if t - ts > minutes * 60:
            return False
        if any(ch == c or ch.startswith(c + '/') for c in chans):
            return True
    return False


def day_of(t):
    return datetime.datetime.fromtimestamp(t).strftime('%m-%d')


def replay(cards, msgs, rules):
    """按规则回放：返回 [(卡, 去向)]。去向：card（单独一张）/ merged:<头卡id> / digest / drop。
    rules：repeat、notify、sysremind、ops（代答，按提示词估算）、merge（同项目同轮合并：头卡还没被用户回答、10 分钟内）。"""
    out = []
    heads = {}
    seen = {}
    for r in sorted(cards, key=lambda x: x['created_at']):
        cat = category(r)
        if cat == 'repeat' and 'repeat' in rules:
            out.append((r, 'drop'))
            continue
        if 'repeat' in rules:       # 同功能、同来源、同内容 30 分钟内还开着：返回旧卡（studio.DUP_CARD_SECONDS）
            k = (r.get('film_id'), r.get('seq_key'), r.get('source_role'), r.get('kind'), r.get('summary'), r.get('text'))
            prev = seen.get(k)
            seen[k] = r
            if prev and r['created_at'] - prev['created_at'] <= 1800 and (prev.get('closed_at') or 1e18) > r['created_at']:
                out.append((r, f'merged:{prev["id"]}'))
                continue
        if cat in ('notify', 'sysremind') and cat in rules:
            out.append((r, 'digest'))
            continue
        if cat == 'ops' and 'ops' in rules:
            out.append((r, 'delegated'))
            continue
        if 'merge' in rules:        # 同 studio.merge_head_for：必须卡（五类 + 外部卡）不并入别的卡，但可以当头卡
            key = r.get('film_id') or '-'
            h = heads.get(key)
            t = r['created_at']
            must = cat in MUST or meta_of(r).get('external')
            if not must and h and t - h['created_at'] <= 600 and (h.get('closed_at') or 1e18) > t:
                out.append((r, f'merged:{h["id"]}'))
                continue
            heads[key] = r
        out.append((r, 'card'))
    return out


STEPS = [
    ('现状（含重复刷卡）', set()),
    ('① 重复刷卡合并', {'repeat'}),
    ('② 通报 + 系统提醒进简报', {'repeat', 'notify', 'sysremind'}),
    ('③ 同项目同轮合并（10 分钟内、头卡未答，必须卡不并入）', {'repeat', 'notify', 'sysremind', 'merge'}),
    ('④ 运维/工程内部类由子脑代答（提示词，估算上限）', {'repeat', 'notify', 'sysremind', 'merge', 'ops'}),
    ('⑤ 用户在对话中不弹通知 + 10 分钟内只弹一次（卡照样进待处理）', {'repeat', 'notify', 'sysremind', 'merge', 'ops', 'quiet'}),
]


def summarize(cards, msgs, days, rules):
    res = replay(cards, msgs, rules)
    shown = [r for r, d in res if d == 'card']
    sync = [r for r in shown if is_sync(r, msgs)]
    per_day = collections.Counter(day_of(r['created_at']) for r in shown)
    pushes, last = [], {}
    for r in shown:             # 打断用户 = 真正弹出的通知：用户不在对话中，且 10 分钟内（不分项目）没弹过（同 studio.deliver_report）
        if 'quiet' not in rules:        # 旧行为：除通报外每张到用户的卡都弹桌面通知
            if category(r) != 'notify':
                pushes.append(r)
            continue
        if is_sync(r, msgs):
            continue
        k = 'push'
        if k in last and r['created_at'] - last[k] <= 600:
            continue
        last[k] = r['created_at']
        pushes.append(r)
    per_day_async = collections.Counter(day_of(r['created_at']) for r in pushes)
    must_total = sum(1 for r in cards if category(r) in MUST)
    must_kept = sum(1 for r, d in res if category(r) in MUST and (d == 'card' or d.startswith('merged:')))
    return dict(cards=len(shown), per_day=round(len(shown) / days, 1), max_day=max(per_day.values() or [0]),
                async_cards=len(pushes), async_per_day=round(len(pushes) / days, 1),
                async_max_day=max(per_day_async.values() or [0]), must_total=must_total, must_kept=must_kept,
                daily=dict(sorted(per_day.items())), daily_async=dict(sorted(per_day_async.items())))


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument('db')
    ap.add_argument('--days', type=int, default=14)
    ap.add_argument('--end', type=float, default=None, help='回放窗口终点（unix 秒），默认现在')
    ap.add_argument('--json', action='store_true')
    a = ap.parse_args(argv)
    end = a.end or time.time()
    cards, msgs, nudges = load(a.db, a.days, end)
    total = len(cards)
    cats = collections.Counter(category(r) for r in cards)
    table = []
    for cat, n in cats.most_common():
        rs = [r for r in cards if category(r) == cat]
        st = collections.Counter(r['status'] for r in rs)
        ans = [user_answer(r) for r in rs]
        ans = [x for x in ans if x]
        lat = sorted(((r['closed_at'] or 0) - (r['holder_since'] or r['created_at'])) / 60 for r in rs if user_answer(r))
        rec = [x.get('chose_recommended') for x in ans if x.get('chose_recommended') is not None]
        sync = sum(1 for r in rs if is_sync(r, msgs))
        table.append(dict(cat=cat, label=CAT_LABEL.get(cat, cat), n=n, pct=round(100 * n / total, 1),
                          status=dict(st), user_answered=len(ans),
                          median_min=round(lat[len(lat) // 2], 1) if lat else None,
                          chose_rec=f'{sum(rec)}/{len(rec)}' if rec else '—', sync=sync, must=cat in MUST))
    steps = [dict(step=name, **summarize(cards, msgs, a.days, rules)) for name, rules in STEPS]
    out = dict(window_days=a.days, end=datetime.datetime.fromtimestamp(end).isoformat(timespec='minutes'),
               total=total, nudges=nudges, categories=table, steps=steps)
    if a.json:
        print(json.dumps(out, ensure_ascii=False, indent=1))
        return out
    print(f'窗口：{a.days} 天，截至 {out["end"]}；到用户手上的卡 {total} 张；「还有 N 张卡在等你」催办 {nudges} 条')
    print('\n| 类别 | 张数 | 占比 | 必须用户 | 结局 | 用户答 | 回复中位(分) | 选推荐 | 用户在对话中 |')
    print('|---|---|---|---|---|---|---|---|---|')
    for t in table:
        print(f'| {t["label"]} | {t["n"]} | {t["pct"]}% | {"是" if t["must"] else ""} | '
              f'{", ".join(f"{k} {v}" for k, v in t["status"].items())} | {t["user_answered"]} | {t["median_min"]} | '
              f'{t["chose_rec"]} | {t["sync"]} |')
    print('\n| 规则 | 到用户卡 | 每天 | 峰值日 | 打断用户（弹通知） | 每天 | 峰值日 | 必须类保留 |')
    print('|---|---|---|---|---|---|---|---|')
    for s in steps:
        print(f'| {s["step"]} | {s["cards"]} | {s["per_day"]} | {s["max_day"]} | {s["async_cards"]} | {s["async_per_day"]} | '
              f'{s["async_max_day"]} | {s["must_kept"]}/{s["must_total"]} |')
    last = steps[-1]
    print('\n逐日（最后一步）：', ' '.join(f'{d}:{n}' for d, n in last['daily'].items()))
    print('逐日打扰（最后一步）：', ' '.join(f'{d}:{n}' for d, n in last['daily_async'].items()))
    return out


if __name__ == '__main__':
    main(sys.argv[1:])
