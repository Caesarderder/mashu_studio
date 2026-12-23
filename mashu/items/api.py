"""网页接口约定 v1 的数据（docs/references/items-api.md）。

列表里一个 Task 只占：标题、状态、一句现在怎么样；细节点开才有，过程日志默认只给最近 5 条。
首页的上限在这里由代码保证：等你处理最多 5 件，今日关注最多 7 件，其余给「还有 N 件」。
机主的 Task 列表（tasks）只含机主自己定的，系统、导入和审批卡生成的记录在「全部记录」里。
"""
import base64
import json
from pathlib import Path

from . import bots, bus, db as dbm, host, memory, proposals, runtime, store, sync, types

NEEDS_YOU_MAX = 5
FOCUS_MAX = 7
PAGE_SIZE = 30
RECENT_EVENTS = 5


class Cards:
    """一次请求里复用 bot 和工作区。"""

    def __init__(self, conn):
        self.conn = conn
        self.workspaces = {w['id']: w for w in bots.workspaces(conn)}
        self._bots = {}

    def bot(self, bot_id):
        key = bot_id or store.MANAGER
        if key not in self._bots:
            self._bots[key] = bots.get(self.conn, key) or dict(id=key, name=key, workspace='')
        return self._bots[key]

    def workspace(self, item):
        ws = self.workspaces.get(self.bot(item['bot_id']).get('workspace') or item['project'])
        return dict(id=ws['id'], title=ws['title']) if ws else dict(id='', title='')

    def card(self, item):
        definition = types.fallback(item['type'])
        bot = self.bot(item['bot_id'])
        workers = runtime.of_item(self.conn, item['id'])
        out = dict(id=item['id'], num=item['num'], title=item['title'], type=item['type'],
                   type_label=definition.get('label') or item['type'], group=item['grp'], status=item['status'],
                   headline=item['headline'], bot=dict(id=bot['id'], name=bot['name']), workspace=self.workspace(item),
                   workers=dict(running=sum(w['state'] in runtime.ACTIVE_STATES for w in workers), total=len(workers)),
                   listed=bool(item['listed']), held=bool(item['held']), updated_at=dbm.iso(item['updated_at']),
                   unseen=item['notable'] > item['seen'])
        asks = store.open_asks(self.conn, item['id'])
        if asks:
            a = asks[0]                      # 一次只问一个
            out['ask'] = dict(id=a['id'], question=a['question'], options=a['options'], recommended=a['recommended'])
        steps = store.steps(self.conn, item['id'])
        progress = sync.feature_progress(self.conn, item) \
            or (dict(done=sum(s['state'] == 'done' for s in steps), total=len(steps)) if steps else None) \
            or types.progress(definition, item['fields'])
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
    out = [i for i in store.items(conn, status='needs_you') if not i['held']]
    out.sort(key=lambda i: _urgency(conn, i))        # 出问题的最前，同级里等得最久的在前
    return out


def focused(conn):
    return sorted((i for i in store.items(conn) if i['focused_at']), key=lambda i: i['focused_at'])


def task_list(conn):
    """机主列表里所有没结束的：等机主处理的最前，放着的最后，其余按机主排的顺序。"""
    mine = [i for i in store.items(conn) if i['listed']]
    return sorted(mine, key=lambda i: (2 if i['held'] else 0 if i['status'] == 'needs_you' else 1, i['rank'], i['num']))


def running_count(conn):
    S = host.studio
    n = dbm.one(conn, 'SELECT COUNT(*) n FROM item_workers WHERE state IN ("queued","running")')['n']
    return n + S.one(conn, f'SELECT COUNT(*) n FROM cameras WHERE role="crew" AND state IN {S.LIVE} AND last_active>last_stop')['n']


def group_counts(conn):
    counts = {}
    for i in store.items(conn):
        parts = i['grp'].split('.') if i['grp'] else ['']
        for depth in range(1, len(parts) + 1):
            c = counts.setdefault('.'.join(parts[:depth]), {})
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


def _manager(conn):
    boss = bots.manager(conn)
    return dict(id=boss['id'], name=boss['name'], state=bots.state(conn, boss))


def home(conn):
    sync.reconcile(conn)
    cards = Cards(conn)
    return dict(manager=_manager(conn), needs_you=_clip_list(cards, needs_you(conn), NEEDS_YOU_MAX),
                focus=_clip_list(cards, focused(conn), FOCUS_MAX), tasks=[cards.card(i) for i in task_list(conn)],
                groups=group_counts(conn), running=running_count(conn))


def _cursor(item):
    return base64.urlsafe_b64encode(json.dumps([item['updated_at'], item['num']]).encode()).decode()


def listing(conn, query):
    sync.reconcile(conn)
    q = {k: (v or '').strip() for k, v in query.items()}
    found = store.items(conn, status=q.get('status') or None, group=q.get('group') or None, type_id=q.get('type') or None,
                        bot_id=q.get('bot') or None, q=q.get('q') or None)
    if q.get('listed') in ('0', '1'):
        found = [i for i in found if bool(i['listed']) == (q['listed'] == '1')]
    if q.get('cursor'):
        try:
            at, num = json.loads(base64.urlsafe_b64decode(q['cursor']))
            found = [i for i in found if (i['updated_at'], i['num']) < (float(at), int(num))]
        except (ValueError, TypeError):
            store.fail('invalid', '翻页游标不对')
    cards = Cards(conn)
    page = found[:PAGE_SIZE]
    return dict(items=[cards.card(i) for i in page], next_cursor=_cursor(page[-1]) if len(found) > PAGE_SIZE else None)


_EVENT_TEXT = dict(create='建立 Task', focus='加入今日关注', unfocus='移出今日关注', list='加进机主列表', unlist='移出机主列表',
                   hold='先放着', resume='重新拿起来')


def event_text(e):
    d, kind = e['data'], e['kind']
    if d.get('text'):
        return d['text']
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
    return _EVENT_TEXT.get(kind, kind)


def event_view(conn, e):
    return dict(id=e['id'], at=dbm.iso(e['ts']), actor=e['actor'], actor_name=bus.name_of(conn, e['actor']), kind=e['kind'],
                text=event_text(e))


def events_page(conn, ref, cursor=None, limit=30):
    item = store.get(conn, ref)
    out, nxt = store.events(conn, item['id'], limit=limit, before=cursor or None)
    return dict(events=[event_view(conn, e) for e in out], next_cursor=nxt)


def _worker_row(cards, w, item):
    bot = cards.bot(w['bot_id'])
    ws = cards.workspaces.get(bot.get('workspace'))
    return dict(id=f'w{w["n"]}', kind='worker', bot=dict(id=bot['id'], name=bot['name']),
                workspace=dict(id=ws['id'], title=ws['title']) if ws else dict(id='', title=''),
                item=dict(id=item['id'], num=item['num'], title=item['title']), state=w['state'],
                note=w['note'] or w['reason'], model=w['model'] or w['cli'] or 'claude', channel=f'worker:{w["n"]}',
                started_at=dbm.iso(w['created_at']), ended_at=dbm.iso(w['ended_at']))


def workers(conn):
    """谁在做、属于哪个 Task、状态、一句进展。没收尾的派工 + 在跑的功能执行者。"""
    S = host.studio
    cards = Cards(conn)
    marks = ','.join('?' * len(runtime.OPEN_STATES))
    out = []
    for w in dbm.rows(conn, f'SELECT * FROM item_workers WHERE state IN ({marks}) ORDER BY n DESC', *runtime.OPEN_STATES):
        item = store.find(conn, w['item_id'])
        if item:
            out.append(_worker_row(cards, w, item))
    for c in S.rows(conn, f'SELECT * FROM cameras WHERE role="crew" AND state IN {S.ACTIVE} ORDER BY id DESC'):
        row = dbm.one(conn, 'SELECT id FROM items WHERE film_id=? AND seq_key=? ORDER BY num DESC LIMIT 1', c['film_id'], c['seq_key'])
        item = store.find(conn, row['id']) if row else None
        bot = bots.of_legacy(conn, c['film_id'], S.seq_bot(conn, c['film_id'], c['seq_key']))
        ws = cards.workspaces.get(c['film_id'])
        out.append(dict(id=f'c{c["id"]}', kind='crew', bot=dict(id=bot['id'], name=bot['name']) if bot else None,
                        workspace=dict(id=ws['id'], title=ws['title']) if ws else dict(id='', title=''),
                        item=dict(id=item['id'], num=item['num'], title=item['title']) if item else None,
                        state=c['state'], note=c['name'], model=c['model'] or '', channel=f'{c["film_id"]}/{c["seq_key"]}',
                        started_at=dbm.iso(c['started_at'])))
    return dict(workers=out)


def tree(conn):
    """工作区 → bot → worker 的层级和状态。"""
    S = host.studio
    cards = Cards(conn)
    alive = S.alive_panes()
    live = workers(conn)['workers']
    counts = {}
    for i in store.items(conn):
        c = counts.setdefault(i['bot_id'], {})
        c[i['status']] = c.get(i['status'], 0) + 1
    team = bots.listing(conn)
    out = []
    for ws in cards.workspaces.values():
        members = [dict(id=b['id'], name=b['name'], purpose=b['purpose'], state=bots.state(conn, b, alive),
                        channel=bots.channel(b), counts=counts.get(b['id'], {}),
                        workers=[w for w in live if w['bot'] and w['bot']['id'] == b['id']])
                   for b in team if b['workspace'] == ws['id']]
        out.append(dict(id=ws['id'], title=ws['title'], group=ws['grp'], has_code=bool(ws['film_id']), bots=members))
    return dict(manager=_manager(conn), workspaces=out)


def bot_list(conn):
    alive = host.studio.alive_panes()
    return dict(bots=[bots.public(conn, b, alive) for b in bots.listing(conn)])


def bot_profile(conn, bot_id):
    """Soul、记忆、改动历史。bot_id 是 shared 时是所有 bot 共用的机主偏好。"""
    if bot_id != memory.SHARED:
        bot_id = bots.require(conn, bot_id)['id']
    return memory.view(conn, bot_id)


def proposal_list(conn):
    return dict(proposals=[dict(id=p['id'], title=p['title'], why=p['why'], type=p['type'], group=p['grp'], status=p['status'],
                                bot=dict(id=p['bot_id'], name=bus.name_of(conn, p['bot_id'])), at=dbm.iso(p['created_at']))
                           for p in proposals.listing(conn)])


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
    mine = [_worker_row(cards, w, item) for w in reversed(runtime.of_item(conn, item['id']))]
    out.update(version=item['version'], done_means=item['done_means'], fields=item['fields'], blocks=blocks,
               steps=[dict(id=s['id'], title=s['title'], who=s['who'], state=s['state']) for s in store.steps(conn, item['id'])],
               helpers=[dict(id=h, name=cards.bot(h)['name']) for h in item['helpers']],
               assets=[dict(id=a['id'], name=a['name'], mime=a['mime'], size=a['size'], url=a['href']) for a in assets],
               workers=mine, workers_summary=out['workers'], events=[event_view(conn, e) for e in recent], events_cursor=cursor,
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
