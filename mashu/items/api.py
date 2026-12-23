"""网页接口约定 v1 的数据（docs/references/items-api.md）。

列表里一个事项只占：标题、状态、一句现在怎么样；细节点开才有，过程日志默认只给最近 5 条。
首页的上限在这里由代码保证：等你处理最多 5 件，今日关注最多 7 件，其余给「还有 N 件」。
"""
import base64
import json
from pathlib import Path

from . import bots, db as dbm, host, store, sync, types

NEEDS_YOU_MAX = 5
FOCUS_MAX = 7
PAGE_SIZE = 30
RECENT_EVENTS = 5


class Cards:
    """一次请求里复用 bot 名和归类。"""

    def __init__(self, conn):
        self.conn = conn
        self._bots = {}

    def bot(self, bot_id):
        key = bot_id or store.MANAGER
        if key not in self._bots:
            b = bots.get(self.conn, key)
            self._bots[key] = dict(id=key, name=b['name'] if b else key)
        return self._bots[key]

    def card(self, item):
        definition = types.fallback(item['type'])
        out = dict(id=item['id'], num=item['num'], title=item['title'], type=item['type'],
                   type_label=definition.get('label') or item['type'], group=item['grp'], status=item['status'],
                   headline=item['headline'], bot=self.bot(item['bot_id']), updated_at=dbm.iso(item['updated_at']),
                   unseen=item['notable'] > item['seen'])
        asks = store.open_asks(self.conn, item['id'])
        if asks:
            a = asks[0]                      # 一次只问一个
            out['ask'] = dict(id=a['id'], question=a['question'], options=a['options'], recommended=a['recommended'])
        progress = sync.feature_progress(self.conn, item) or types.progress(definition, item['fields'])
        if progress:
            out['progress'] = progress
        cover = dbm.one(self.conn, 'SELECT id FROM item_assets WHERE item_id=? AND mime LIKE "image/%" ORDER BY id DESC LIMIT 1',
                        item['id'])
        if cover:
            out['cover'] = f'/api/items/{item["id"]}/assets/{cover["id"]}'
        return out


def _clip_list(cards, items, limit):
    return dict(items=[cards.card(i) for i in items[:limit]], more=max(0, len(items) - limit))


def _urgency(conn, item):
    asks = store.open_asks(conn, item['id'])
    if not asks:
        return (3, item['updated_at'])
    rank = dict(problem=0, accept=1, decision=1, reminder=2)
    return (rank.get(asks[0]['kind'], 1), asks[0]['created_at'])


def needs_you(conn):
    out = store.items(conn, status='needs_you')
    out.sort(key=lambda i: _urgency(conn, i))        # 出问题的最前，同级里等得最久的在前
    return out


def focused(conn):
    return sorted((i for i in store.items(conn) if i['focused_at']), key=lambda i: i['focused_at'])


def running_count(conn):
    S = host.studio
    n = dbm.one(conn, 'SELECT COUNT(*) n FROM hub_dispatches WHERE state IN ("queued","running")')['n']
    return n + S.one(conn, f'SELECT COUNT(*) n FROM cameras WHERE role="crew" AND state IN {S.LIVE} AND last_active>last_stop')['n']


def group_counts(conn):
    counts = {}
    for i in store.items(conn):
        parts = i['grp'].split('.') if i['grp'] else ['']
        for depth in range(1, len(parts) + 1):
            key = '.'.join(parts[:depth])
            c = counts.setdefault(key, {})
            c[i['status']] = c.get(i['status'], 0) + 1
    out = []
    for g in store.groups():
        entry = dict(id=g['id'], title=g['title'], counts=counts.get(g['id'], {}))
        if g.get('parent'):
            entry['parent'] = g['parent']
        out.append(entry)
    if counts.get(''):
        out.append(dict(id='', title='未归类', counts=counts['']))
    return out


def home(conn):
    sync.reconcile(conn)
    cards = Cards(conn)
    boss = bots.manager(conn)
    return dict(manager=dict(id=boss['id'], name=boss['name'], state=bots.state(conn, boss)),
                needs_you=_clip_list(cards, needs_you(conn), NEEDS_YOU_MAX),
                focus=_clip_list(cards, focused(conn), FOCUS_MAX),
                groups=group_counts(conn), running=running_count(conn))


def _cursor(item):
    return base64.urlsafe_b64encode(json.dumps([item['updated_at'], item['num']]).encode()).decode()


def listing(conn, query):
    sync.reconcile(conn)
    q = {k: (v or '').strip() for k, v in query.items()}
    found = store.items(conn, status=q.get('status') or None, group=q.get('group') or None, type_id=q.get('type') or None,
                        bot_id=q.get('bot') or None, q=q.get('q') or None)
    if q.get('cursor'):
        try:
            at, num = json.loads(base64.urlsafe_b64decode(q['cursor']))
            found = [i for i in found if (i['updated_at'], i['num']) < (float(at), int(num))]
        except (ValueError, TypeError):
            store.fail('invalid', '翻页游标不对')
    cards = Cards(conn)
    page = found[:PAGE_SIZE]
    return dict(items=[cards.card(i) for i in page], next_cursor=_cursor(page[-1]) if len(found) > PAGE_SIZE else None)


_EVENT_TEXT = dict(create='建立事项', focus='加入今日关注', unfocus='移出今日关注')


def event_text(e):
    d, kind = e['data'], e['kind']
    if kind == 'ask':
        return f'提问：{d.get("question", "")}'
    if kind == 'answer':
        return f'「{d.get("question", "")}」→ {d.get("answer", "")}'
    if kind == 'deliver':
        return f'交付：{d.get("summary", "")}'
    if kind == 'accept':
        return '验收通过' + (f'：{d["comment"]}' if d.get('comment') else '')
    if kind == 'return':
        return f'退回：{d.get("comment", "")}'
    if kind == 'wait':
        return f'开始等：{d.get("waiting_for", "")}'
    if kind in ('done', 'cancel'):
        return ('完成' if kind == 'done' else '取消') + (f'：{d["comment"]}' if d.get('comment') else '')
    if kind == 'call':
        return f'操作：{d.get("method", "")}'
    if kind == 'update':
        if d.get('note'):
            return d['note']
        return '更新：' + '、'.join(str(x) for x in (d.get('fields') or [k for k in d if k != 'status']))
    return d.get('text') or _EVENT_TEXT.get(kind, kind)


def event_view(conn, e):
    from . import bus
    return dict(id=e['id'], at=dbm.iso(e['ts']), actor=e['actor'], actor_name=bus.name_of(conn, e['actor']), kind=e['kind'],
                text=event_text(e))


def events_page(conn, ref, cursor=None, limit=30):
    item = store.get(conn, ref)
    out, nxt = store.events(conn, item['id'], limit=limit, before=cursor or None)
    return dict(events=[event_view(conn, e) for e in out], next_cursor=nxt)


def workers(conn, item):
    out = [dict(id=d['id'], kind='worker', bot=d['bot_id'], state=d['state'], model=d['model'] or d['cli'],
                channel=f'item:{item["num"]}', started_at=dbm.iso(d['created_at']), ended_at=dbm.iso(d['ended_at']),
                reason=d['reason'])
           for d in dbm.rows(conn, 'SELECT * FROM hub_dispatches WHERE item_id=? ORDER BY created_at DESC', item['id'])]
    S = host.studio
    if item['film_id'] and item['seq_key']:
        for c in S.rows(conn, f'SELECT * FROM cameras WHERE role="crew" AND film_id=? AND seq_key=? AND state IN {S.ACTIVE}',
                        item['film_id'], item['seq_key']):
            out.append(dict(id=str(c['id']), kind='crew', bot=item['bot_id'], state=c['state'], model=c['model'] or '',
                            channel=f'{c["film_id"]}/{c["seq_key"]}', started_at=dbm.iso(c['started_at'])))
    return out


def detail(conn, ref, *, mark_seen=False):
    sync.reconcile(conn)
    item = store.get(conn, ref)
    definition = types.fallback(item['type'])
    cards = Cards(conn)
    assets = store.assets(conn, item['id'])
    recent, cursor = store.events(conn, item['id'], limit=RECENT_EVENTS)
    out = cards.card(item)
    blocks = types.blocks(definition, item['fields'], assets)
    if out.get('ask'):
        blocks.insert(0, dict(kind='question', title='要你决定', ask=out['ask']))
    out.update(version=item['version'], done_means=item['done_means'], fields=item['fields'], blocks=blocks,
               assets=[dict(id=a['id'], name=a['name'], mime=a['mime'], size=a['size'], url=a['href']) for a in assets],
               workers=workers(conn, item), events=[event_view(conn, e) for e in recent], events_cursor=cursor,
               pending_asks=len(store.open_asks(conn, item['id'])), focused=bool(item['focused_at']),
               methods=[dict(name=n, label=m.get('label') or n, handler=m['handler'])
                        for n, m in (definition.get('methods') or {}).items()])
    if item['status'] == 'waiting':
        out.update(waiting_for=item['waiting_for'], wake=item['wake'])
    if mark_seen:
        store.mark_seen(conn, item)
    return out


def asset_file(conn, ref, asset_id):
    item = store.get(conn, ref)
    a = dbm.one(conn, 'SELECT * FROM item_assets WHERE item_id=? AND id=?', item['id'], int(asset_id))
    if not a or not a['path']:
        store.fail('not_found', '没有这个附件')
    path = Path(a['path'])
    base = (Path(host.studio.HOME) / 'items' / 'assets').resolve()
    if base not in path.resolve().parents or not path.is_file():
        store.fail('not_found', '附件文件不在了')
    return path, a['mime'], a['name']
