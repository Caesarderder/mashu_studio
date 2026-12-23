"""网页接口的数据（docs/references/items-api.md；字段形状按网页样板 web/next/DESIGN.md）。

列表里一个 Task 只占：标题、状态、一句现在怎么样；细节点开才有，过程日志默认只给最近 5 条。
首页的上限在这里由代码保证：等你处理最多 5 件，今日关注最多 7 件，其余给「还有 N 件」。
机主的 Task 列表只含机主自己定的；系统、导入和审批卡生成的记录在「全部记录」里。
图片和附件地址不带令牌，页面放进 <img> 时自己接 ?token=。
"""
import datetime
import re
import struct
from pathlib import Path

from . import bots, bus, db as dbm, host, memory, proposals, runtime, store, sync, types

NEEDS_YOU_MAX = 5
FOCUS_MAX = 7
PAGE_SIZE = 30
PER_STATUS = 12
RECENT_EVENTS = 5
MESSAGE_PAGE = 50
WORKER_STATE = dict(queued='working', running='working', asked='waiting', waiting='waiting', reported='waiting',
                    delivered='done', failed='failed', canceled='canceled')


# ---------- 图片尺寸 ----------

def image_size(path):
    """从文件头读宽高（png / gif / jpeg / webp）；读不出返回 (0, 0)。"""
    try:
        with open(path, 'rb') as f:
            head = f.read(32)
            if head[:8] == b'\x89PNG\r\n\x1a\n':
                return struct.unpack('>II', head[16:24])
            if head[:6] in (b'GIF87a', b'GIF89a'):
                return struct.unpack('<HH', head[6:10])
            if head[:4] == b'RIFF' and head[8:12] == b'WEBP':
                if head[12:16] == b'VP8X':
                    return (int.from_bytes(head[24:27], 'little') + 1, int.from_bytes(head[27:30], 'little') + 1)
                if head[12:16] == b'VP8 ':
                    return tuple(v & 0x3fff for v in struct.unpack('<HH', head[26:30]))
                if head[12:16] == b'VP8L':
                    bits = int.from_bytes(head[21:25], 'little')
                    return ((bits & 0x3fff) + 1, ((bits >> 14) & 0x3fff) + 1)
            if head[:2] == b'\xff\xd8':
                f.seek(2)
                while True:
                    marker = f.read(4)
                    if len(marker) < 4 or marker[0] != 0xff:
                        break
                    size = struct.unpack('>H', marker[2:])[0]
                    if marker[1] in (0xc0, 0xc1, 0xc2, 0xc3):
                        h, w = struct.unpack('>HH', f.read(5)[1:5])
                        return (w, h)
                    f.seek(size - 2, 1)
    except (OSError, struct.error, ValueError):
        pass
    return (0, 0)


def _media(conn, item_id):
    return dbm.rows(conn, 'SELECT * FROM item_assets WHERE item_id=? AND (mime LIKE "image/%" OR mime LIKE "video/%") ORDER BY id',
                    item_id)


def _picture(item_id, asset, alt):
    w, h = image_size(asset['path']) if asset.get('path') else (0, 0)
    return dict(src=f'/api/items/{item_id}/assets/{asset["id"]}', alt=alt, w=w or 1280, h=h or 720)


def _shown_status(item):
    """网页把「先放着」当成 planned。"""
    return 'planned' if item['held'] and item['status'] not in store.CLOSED else item['status']


# ---------- 卡片 ----------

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
        return dict(id=ws['id'], title=bots.shown_title(ws)) if ws else None

    def held_note(self, item):
        return bots.held(self.bot(item['bot_id']).get('workspace') or item['project'])

    def ask(self, item):
        asks = store.open_asks(self.conn, item['id'])
        if not asks:
            return None
        a = asks[0]                      # 一次只问一个
        out = dict(id=a['id'], kind='accept' if a['kind'] == 'accept' else 'choose', question=a['question'],
                   recommended=a['recommended'])
        notes = a['meta'].get('notes') or {}
        out['options'] = [] if a['kind'] == 'accept' else [dict(id=o, label=o, note=notes.get(o, '')) for o in a['options']]
        if a['meta'].get('why'):
            out['why'] = a['meta']['why']
        if len(asks) > 1:
            out['merged'] = len(asks)
        return out

    def progress(self, item, definition):
        S = host.studio
        if item['film_id'] and item['seq_key']:
            f = S.film(self.conn, item['film_id'])
            stages = (S.seq_state(f, item['seq_key']) or {}).get('stages') if f else None
            if stages:
                return dict(done=sum(s.get('status') in S.DONE for s in stages), total=len(stages),
                            steps=[s.get('name') or str(s.get('id')) for s in stages])
        steps = store.steps(self.conn, item['id'])
        if steps:
            return dict(done=sum(s['state'] == 'done' for s in steps), total=len(steps), steps=[s['title'] for s in steps])
        out = types.progress(definition, item['fields'])
        if out:
            out['label'] = (definition.get('fields', {}).get(definition.get('progress')) or {}).get('title', '')
        return out

    def card(self, item):
        definition = types.fallback(item['type'])
        bot = self.bot(item['bot_id'])
        workers = runtime.of_item(self.conn, item['id'])
        running = sum(w['state'] in runtime.ACTIVE_STATES for w in workers)
        out = dict(id=item['id'], num=item['num'], title=item['title'], type=item['type'],
                   type_label=definition.get('label') or item['type'], mark=definition.get('mark') or '事',
                   group=item['grp'], status=_shown_status(item), headline=item['headline'],
                   bot=dict(id=bot['id'], name=bot['name']), workspace=self.workspace(item), version=item['version'],
                   workers_running=running, workers=dict(running=running, total=len(workers)), listed=bool(item['listed']),
                   held=bool(item['held']), updated_at=dbm.iso(item['updated_at']), unseen=item['notable'] > item['seen'])
        if definition.get('layout'):
            out['layout'] = definition['layout']
        ask = self.ask(item)
        if ask:
            out['ask'] = ask
        elif item['status'] not in store.CLOSED and self.held_note(item):
            out['headline'] = self.held_note(item)          # 不派工要看得出来，不能看着像卡住
        progress = self.progress(item, definition)
        if progress:
            out['progress'] = progress
        media = _media(self.conn, item['id'])
        if media:
            out['media_count'] = len(media)
            images = [a for a in media if a['mime'].startswith('image/')]
            if images:
                out['cover'] = _picture(item['id'], images[-1], item['title'])
        return out


def card(conn, item):
    return Cards(conn).card(item)


# ---------- 首页和列表 ----------

def _urgency(conn, item):
    asks = store.open_asks(conn, item['id'])
    if not asks:
        return (3, item['updated_at'])
    rank = dict(problem=0, accept=1, decision=1, reminder=2)
    return (rank.get(asks[0]['kind'], 1), asks[0]['created_at'])


def needs_you(conn):
    # 提议单独走首页的 proposals，不在这里重复
    out = [i for i in store.items(conn, status='needs_you') if not i['held'] and i['merge_key'] != 'proposals']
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


def _brief(waiting):
    """麻薯的一句话：按现状拼，不调模型。"""
    if waiting:
        return f'有 {len(waiting)} 件事等你定，先看「{store.clip(waiting[0]["title"], 20)}」。'
    return '今天没有要你定的事。'


def proposal_cards(conn):
    return [dict(id=str(p['id']), title=p['title'], why=p['why'], **{'from': bus.name_of(conn, p['bot_id'])})
            for p in proposals.listing(conn, ('asked',))]


def home(conn):
    sync.reconcile(conn)
    cards = Cards(conn)
    waiting = needs_you(conn)
    listed = [i for i in store.items(conn) if i['listed']]
    order = sorted((i for i in listed if not i['held'] and i['status'] != 'needs_you'), key=lambda i: (i['rank'], i['num']))
    midnight = datetime.datetime.combine(datetime.date.today(), datetime.time()).timestamp()
    done = [i for i in store.items(conn, status='done') if i['listed'] and (i['closed_at'] or 0) >= midnight]
    focus = focused(conn)
    total = dbm.one(conn, 'SELECT COUNT(*) n FROM items WHERE merge_key IS NOT "proposals"')['n']
    running = running_count(conn)
    boss = _manager(conn)
    boss['brief'] = dict(text=_brief(waiting), at=dbm.iso(dbm.now()))
    return dict(manager=boss, needs_you=[cards.card(i) for i in waiting[:NEEDS_YOU_MAX]],
                needs_you_more=max(0, len(waiting) - NEEDS_YOU_MAX),
                focus=dict(items=[cards.card(i) for i in focus[:FOCUS_MAX]], more=max(0, len(focus) - FOCUS_MAX)),
                tasks=[cards.card(i) for i in order], done_today=[cards.card(i) for i in done[:30]],
                parked=[cards.card(i) for i in sorted((i for i in listed if i['held']), key=lambda i: i['rank'])],
                proposals=proposal_cards(conn), total=total, groups=group_counts(conn), workers=dict(running=running),
                running=running)


def listing(conn, query):
    """全部记录。不带 status：每种状态各给前 12 件；带 status：按 cursor 翻页。"""
    sync.reconcile(conn)
    q = {k: (v or '').strip() for k, v in query.items()}
    word = q.get('q', '').lstrip('#').lower()
    cards = Cards(conn)
    found = [i for i in store.items(conn, group=q.get('group') or None, bot_id=q.get('bot') or None, include_closed=True)
             if i['merge_key'] != 'proposals']
    if word:
        found = [i for i in found if word in
                 f'{i["num"]} {i["title"]} {i["headline"]} {types.fallback(i["type"]).get("label", "")} '
                 f'{cards.bot(i["bot_id"])["name"]} {(cards.workspace(i) or {}).get("title", "")}'.lower()]
    if q.get('listed') in ('0', '1'):
        found = [i for i in found if bool(i['listed']) == (q['listed'] == '1')]
    facets = dict(status={}, type=[])
    seen = {}
    for i in found:
        facets['status'][_shown_status(i)] = facets['status'].get(_shown_status(i), 0) + 1
        if i['type'] not in seen:
            d = types.fallback(i['type'])
            seen[i['type']] = dict(type=i['type'], label=d.get('label') or i['type'], mark=d.get('mark') or '事', count=0)
            facets['type'].append(seen[i['type']])
        seen[i['type']]['count'] += 1
    if q.get('type'):
        found = [i for i in found if i['type'] == q['type']]
    wanted = [s for s in q.get('status', '').split(',') if s]
    if any(s not in store.STATUSES for s in wanted):
        store.fail('invalid', f'状态只能是 {" / ".join(store.STATUSES)}')
    order = dict(needs_you=0, working=1, waiting=2, planned=3, done=4, canceled=5)
    found.sort(key=lambda i: (order[_shown_status(i)], -i['updated_at'], -i['num']))
    if not wanted:
        count, page = {}, []
        for i in found:
            count[_shown_status(i)] = count.get(_shown_status(i), 0) + 1
            if count[_shown_status(i)] <= PER_STATUS:
                page.append(i)
        return dict(items=[cards.card(i) for i in page], next_cursor=None, facets=facets)
    found = [i for i in found if _shown_status(i) in wanted]
    try:
        start = max(0, int(q.get('cursor') or 0))
        size = min(100, max(1, int(q.get('limit') or PAGE_SIZE)))
    except ValueError:
        store.fail('invalid', '翻页参数不对')
    return dict(items=[cards.card(i) for i in found[start:start + size]],
                next_cursor=str(start + size) if len(found) > start + size else None, facets=facets)


# ---------- 详情 ----------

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
    name = bus.name_of(conn, e['actor'])
    return dict(id=e['id'], at=dbm.iso(e['ts']), actor=e['actor'], actor_name=name, who=name, kind=e['kind'], text=event_text(e))


def events_page(conn, ref, cursor=None, limit=30):
    item = store.get(conn, ref)
    out, nxt = store.events(conn, item['id'], limit=limit, before=cursor or None)
    return dict(events=[event_view(conn, e) for e in out], next_cursor=nxt)


def _worker_name(conn, w):
    step = dbm.one(conn, 'SELECT title FROM item_steps WHERE item_id=? AND who=? ORDER BY id LIMIT 1', w['item_id'], f'worker:{w["n"]}')
    return store.clip(step['title'] if step else w['brief'], 40)


def _worker_row(cards, w, item):
    bot = cards.bot(w['bot_id'])
    ws = cards.workspaces.get(bot.get('workspace'))
    return dict(id=f'w{w["n"]}', kind='worker', name=_worker_name(cards.conn, w), bot=dict(id=bot['id'], name=bot['name']),
                workspace=dict(id=ws['id'], title=ws['title']) if ws else None,
                item=dict(id=item['id'], num=item['num'], title=item['title']), state=WORKER_STATE.get(w['state'], w['state']),
                phase=w['state'], note=w['note'] or w['reason'], model=w['model'] or w['cli'] or 'claude',
                channel=f'worker:{w["n"]}', started_at=dbm.iso(w['created_at']), ended_at=dbm.iso(w['ended_at']))


def workers(conn, query=None):
    """谁在做、属于哪个 Task、状态、一句进展。没收尾的派工 + 在跑的功能执行者。可按 bot、state 筛。"""
    S = host.studio
    cards = Cards(conn)
    q = query or {}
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
        busy = c['state'] == 'queued' or c['last_active'] > c['last_stop']
        out.append(dict(id=f'c{c["id"]}', kind='crew', name=c['name'], bot=dict(id=bot['id'], name=bot['name']) if bot else None,
                        workspace=dict(id=ws['id'], title=ws['title']) if ws else None,
                        item=dict(id=item['id'], num=item['num'], title=item['title']) if item else None,
                        state='working' if busy else 'waiting', phase=c['state'], note=c['name'], model=c['model'] or '',
                        channel=f'{c["film_id"]}/{c["seq_key"]}', started_at=dbm.iso(c['started_at'])))
    if q.get('bot'):
        out = [w for w in out if w['bot'] and w['bot']['id'] == q['bot']]
    if q.get('state'):
        out = [w for w in out if w['state'] == q['state']]
    return dict(workers=out)


def worker(conn, ref):
    """一个 worker 和它的对话（lead = 派它的 bot）。"""
    m = re.fullmatch(r'w(\d+)', str(ref))
    w = runtime.row(conn, m.group(1)) if m else None
    item = store.find(conn, w['item_id']) if w else None
    if not item:
        store.fail('not_found', '没有这个 worker')
    out = _worker_row(Cards(conn), w, item)
    first = dbm.one(conn, 'SELECT prompt FROM cameras WHERE role="worker" AND seq_key=? ORDER BY id LIMIT 1', f'w{w["n"]}')
    log = dbm.rows(conn, 'SELECT * FROM messages WHERE channel=? AND kind IN ("reply","mail","chat") ORDER BY id DESC LIMIT ?',
                   f'worker:{w["n"]}', MESSAGE_PAGE)[::-1]
    out['messages'] = [dict(id=0, who='lead', text=(first or {}).get('prompt') or w['brief'], at=out['started_at'])] + [
        dict(id=r['id'], who='worker' if r['kind'] == 'reply' else 'lead' if r['kind'] == 'mail' else 'me', text=r['text'], at=r['ts'])
        for r in log]
    return out


def workspaces(conn):
    """工作区 → bot：每个 bot 带在做和没动静的 worker 数、等机主几件。"""
    cards = Cards(conn)
    live = workers(conn)['workers']
    waiting = {}
    for i in needs_you(conn):
        key = i['bot_id'] or store.MANAGER
        waiting[key] = waiting.get(key, 0) + 1
    team = bots.listing(conn)
    out = []
    for ws in cards.workspaces.values():
        members = []
        for b in team:
            if b['workspace'] != ws['id']:
                continue
            mine = [w for w in live if w['bot'] and w['bot']['id'] == b['id']]
            running = sum(w['state'] == 'working' for w in mine)
            members.append(dict(id=b['id'], name=b['name'], state='working' if running or bots.state(conn, b) == 'busy' else 'idle',
                                workers=dict(running=running, quiet=len(mine) - running), needs_you=waiting.get(b['id'], 0),
                                chats=bots.chats(conn, b)))
        out.append(dict(id=ws['id'], title=bots.shown_title(ws), group=ws['grp'], has_code=bool(ws['film_id']), bots=members))
    return dict(manager=_manager(conn), workspaces=out)


def tree(conn):
    """工作区 → bot → worker 的层级和状态（命令行用）。"""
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
        out.append(dict(id=ws['id'], title=bots.shown_title(ws), group=ws['grp'], has_code=bool(ws['film_id']), bots=members))
    return dict(manager=_manager(conn), workspaces=out)


def bot_list(conn):
    alive = host.studio.alive_panes()
    return dict(bots=[bots.public(conn, b, alive) for b in bots.listing(conn)])


def bot_profile(conn, bot_id):
    """Soul、记忆、改动历史。bot_id 是 shared 时是所有 bot 共用的机主偏好。每个文件带 version。"""
    if bot_id != memory.SHARED:
        bot_id = bots.require(conn, bot_id)['id']
    view = memory.view(conn, bot_id)
    view['files'] = [dict(f, version=memory.version_of(f['text'])) for f in view['files']]
    return view


def change_view(row):
    lines = memory.diff(row['before'], row['after'])
    added = [l[1:].strip() for l in lines if l[0] == '+']
    removed = [l[1:].strip() for l in lines if l[0] == '-']
    by = 'upkeep' if row['source'] == 'maintenance' else 'owner' if row['actor'] == store.OWNER else 'bot'
    return dict(id=row['id'], at=dbm.iso(row['ts']), file='soul' if row['file'] == 'soul.md' else 'memory', path=row['file'],
                summary=store.clip(f'{row["reason"]}：{(added or removed or [""])[0]}', 80), before='\n'.join(removed),
                after='\n'.join(added), by=by, quote=row['quote'], undone_at=dbm.iso(row['undone_at']))


def changes(conn, bot_id, cursor=None, limit=30):
    if bot_id != memory.SHARED:
        bot_id = bots.require(conn, bot_id)['id']
    memory.capture(conn, bot_id)
    rows = dbm.rows(conn, 'SELECT * FROM memory_changes WHERE bot_id=? AND id<? ORDER BY id DESC LIMIT ?', bot_id,
                    int(cursor) if cursor else 2 ** 62, limit + 1)
    return dict(changes=[change_view(r) for r in rows[:limit]], next_cursor=str(rows[limit - 1]['id']) if len(rows) > limit else None)


_ABOUT = re.compile(r'^（关于 Task #(\d+)「(.*?)」）\s*')


def messages(conn, bot_id, *, before=None, chat=''):
    """和麻薯 / 某个 bot 的对话。who：me = 机主，bot = 它的回复，lead = 别人交给它的话。"""
    b = bots.require(conn, bot_id)
    if chat and (b['is_manager'] or not bots.has_chat(conn, b['id'], chat)):
        store.fail('not_found', '没有这个聊天')
    channel = f'bot:{b["id"]}~{chat}' if chat else bots.channel(b)
    rows = dbm.rows(conn, 'SELECT * FROM messages WHERE channel=? AND id<? AND kind IN ("chat","reply","mail","notice") '
                          'ORDER BY id DESC LIMIT ?', channel, int(before) if before else 2 ** 62, MESSAGE_PAGE + 1)
    more = len(rows) > MESSAGE_PAGE
    history = dbm.rows(conn, 'SELECT * FROM memory_changes WHERE bot_id IN (?, ?) AND source="chat" ORDER BY id DESC LIMIT 100',
                       b['id'], memory.SHARED if b['is_manager'] else b['id'])
    out, previous = [], None
    for r in rows[:MESSAGE_PAGE][::-1]:
        who = 'me' if r['sender'] == 'executive' and r['kind'] == 'chat' else 'lead' if r['kind'] == 'mail' else 'bot'
        m = dict(id=r['id'], who=who, text=r['text'], at=r['ts'])
        hit = _ABOUT.match(r['text'] or '')
        if hit:
            m['item'] = dict(num=int(hit.group(1)), title=hit.group(2))
            m['text'] = r['text'][hit.end():]
        if r['kind'] == 'reply':
            at = datetime.datetime.fromisoformat(r['ts']).timestamp()
            mine = [change_view(c) for c in history if (previous or at - 900) < c['ts'] <= at + 1]
            if mine:
                m['changes'] = mine[::-1]
            previous = at
        out.append(m)
    return dict(messages=out, more=more)


def proposal_list(conn):
    return dict(proposals=[dict(id=p['id'], title=p['title'], why=p['why'], type=p['type'], group=p['grp'], status=p['status'],
                                bot=dict(id=p['bot_id'], name=bus.name_of(conn, p['bot_id'])), at=dbm.iso(p['created_at']))
                           for p in proposals.listing(conn)])


def _web_blocks(item, definition, assets):
    """按网页要的形状输出区块。"""
    out = []
    by_id = {a['id']: a for a in assets}
    for b in types.blocks(definition, item['fields'], assets):
        kind = b['kind']
        if kind == 'facts':
            out.append(dict(kind=kind, title=b['title'], items=b['rows']))
        elif kind == 'gallery':
            images = [dict(_picture(item['id'], by_id[i], by_id[i]['name']), caption=by_id[i]['name']) for i in b['assets']
                      if by_id[i]['mime'].startswith('image/')]
            if images:
                out.append(dict(kind=kind, title=b['title'], items=images))
            out += [dict(kind='link', title=b['title'], href=by_id[i]['href'], text=by_id[i]['name'], note='视频')
                    for i in b['assets'] if not by_id[i]['mime'].startswith('image/')]
        elif kind == 'link':
            out += [dict(kind=kind, title=b['title'], href=x['url'], text=x['label'], note='') for x in b['links']]
        elif kind == 'diagram':
            out.append(dict(kind=kind, title=b['title'], source=b['mermaid']))
        else:
            out.append(b)
    out += [dict(kind='link', title='附件', href=a['href'], text=a['name'], note='') for a in assets
            if not a['url'] and not a['mime'].startswith(('image/', 'video/'))]
    return out


def detail(conn, ref, *, mark_seen=False):
    sync.reconcile(conn)
    item = store.get(conn, ref)
    definition = types.fallback(item['type'])
    cards = Cards(conn)
    assets = store.assets(conn, item['id'])
    recent, cursor = store.events(conn, item['id'], limit=RECENT_EVENTS)
    out = cards.card(item)
    blocks = _web_blocks(item, definition, assets)
    if out.get('ask'):
        blocks.insert(0, dict(kind='question', title='要你决定', ask=out['ask']))
    mine = [_worker_row(cards, w, item) for w in reversed(runtime.of_item(conn, item['id']))]
    by_who = {f'worker:{w["id"][1:]}': w for w in mine}
    steps = [dict(id=s['id'], title=s['title'], state='now' if s['state'] == 'doing' else s['state'], who=s['who'],
                  workers=[{k: by_who[s['who']][k] for k in ('id', 'name', 'state', 'note')}] if s['who'] in by_who else [])
             for s in store.steps(conn, item['id'])]
    out.update(version=item['version'], done_means=item['done_means'], fields=item['fields'], blocks=blocks, steps=steps,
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
