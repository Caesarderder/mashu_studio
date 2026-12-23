"""提议：bot 和 worker 不能往机主的 Task 列表里加，只能提议。
bot 提出（pending）→ 麻薯合并、挑出值得问的交给机主（asked）→ 机主同意（accepted，进列表）或不要（rejected）。
没同意的不出现在列表，也不派 worker。问题挂在一个固定的、不进列表的事项上，一次问一个。
"""
import time

from . import bots, bus, db as dbm
from . import host, runtime, store, types

OPTIONS = ['加入', '不要']


def _inbox(conn):
    row = dbm.one(conn, 'SELECT id FROM items WHERE merge_key="proposals" AND status NOT IN ("done","canceled") ORDER BY num DESC LIMIT 1')
    if row:
        return store.get(conn, row['id'])
    return store.create(conn, title='要不要加进 Task 列表', actor='system', source='system', merge_key='proposals', listed=False)


def requests_inbox(conn):
    """建 bot、改 Soul 这类要机主点头的事，和 Task 提议分开放（提议在首页单独成块）。"""
    row = dbm.one(conn, 'SELECT id FROM items WHERE merge_key="requests" AND status NOT IN ("done","canceled") ORDER BY num DESC LIMIT 1')
    if row:
        return store.get(conn, row['id'])
    return store.create(conn, title='要你点头的事', actor='system', source='system', merge_key='requests', listed=False)


def get(conn, pid):
    p = dbm.one(conn, 'SELECT * FROM item_proposals WHERE id=?', int(pid))
    if not p:
        store.fail('not_found', f'没有提议 {pid}')
    return p


def listing(conn, status=('pending', 'asked')):
    marks = ','.join('?' * len(status))
    return dbm.rows(conn, f'SELECT * FROM item_proposals WHERE status IN ({marks}) ORDER BY id', *status)


def propose(conn, actor, title, *, why='', type_id=types.DEFAULT_TYPE, group=''):
    title = store.clean_line(title, store.TITLE_MAX, '标题')
    why = store.clean_line(why, 200, '理由')
    if not title or not why:
        store.fail('invalid', '提议要有标题和理由（--why）')
    types.get(type_id)
    same = dbm.one(conn, 'SELECT * FROM item_proposals WHERE lower(title)=lower(?) AND status IN ("pending","asked")', title)
    if same:
        return same
    with dbm.tx(conn):
        pid = conn.execute('INSERT INTO item_proposals(title, why, type, grp, bot_id, created_at) VALUES(?,?,?,?,?,?)',
                           (title, why, type_id, group, actor, dbm.now())).lastrowid
    if actor != store.MANAGER:
        bus.send(conn, actor, store.MANAGER, 'question',
                 f'提议新 Task {pid} 号：「{title}」——{why}\n值得问机主就 mashu task proposal ask {pid}（和别的重复先合并：'
                 f'mashu task proposal ask {pid} --title "合并后的标题"），不值得就 mashu task proposal drop {pid}。',
                 key=f'proposal:{pid}')
    return get(conn, pid)


def ask_owner(conn, pid, *, title=None, why=None, merge=(), actor=store.MANAGER):
    """麻薯把一条提议交给机主；merge 里的提议并进这一条。"""
    if actor not in (store.MANAGER, store.OWNER, 'system'):
        store.fail('rule', '提议由麻薯合并后问机主')
    p = get(conn, pid)
    if p['status'] != 'pending':
        store.fail('rule', f'提议 {pid} 已经处理过（{p["status"]}）')
    title = store.clean_line(title, store.TITLE_MAX, '标题') if title else p['title']
    why = store.clean_line(why, 200, '理由') if why else p['why']
    for other in merge:
        if int(other) != p['id'] and get(conn, other)['status'] == 'pending':
            _finish(conn, int(other), 'dropped')
    conn.execute('UPDATE item_proposals SET title=?, why=? WHERE id=?', (title, why, p['id']))
    conn.commit()
    inbox = _inbox(conn)
    who = bus.name_of(conn, p['bot_id'])
    out = store.ask(conn, inbox['id'], store.clip(f'要不要加 Task「{title}」？{who}的理由：{why}', store.QUESTION_MAX), actor='system',
                    options=OPTIONS, recommended=OPTIONS[0], meta=dict(effect='proposal', proposal=p['id']),
                    headline=store.clip('提议：' + title))
    ask_id = store.open_asks(conn, out['id'])[-1]['id']
    conn.execute('UPDATE item_proposals SET status="asked", ask_id=? WHERE id=?', (ask_id, p['id']))
    conn.commit()
    return get(conn, p['id'])


def _finish(conn, pid, status, item_id=None):
    conn.execute('UPDATE item_proposals SET status=?, item_id=?, decided_at=? WHERE id=?', (status, item_id, dbm.now(), pid))
    conn.commit()


def drop(conn, pid, *, actor=store.MANAGER):
    if actor not in (store.MANAGER, store.OWNER):
        store.fail('rule', '提议由麻薯处理')
    p = get(conn, pid)
    if p['status'] != 'pending':
        store.fail('rule', f'提议 {pid} 已经处理过（{p["status"]}）')
    _finish(conn, p['id'], 'dropped')
    bus.send(conn, actor, p['bot_id'], 'status', f'提议「{p["title"]}」没有往机主那儿送')
    return get(conn, p['id'])


def decide(conn, pid, accept, *, answered_item=None):
    """机主拍板。同意才建 Task、进列表、交给提议的 bot。返回相关事项。"""
    p = get(conn, pid)
    if p['status'] not in ('pending', 'asked'):
        store.fail('already_closed', f'提议 {pid} 已经处理过')
    if p['ask_id']:
        a = store.ask_row(conn, p['ask_id'])
        if a and a['status'] == 'open':
            store.close_ask(conn, a['id'], answer=OPTIONS[0] if accept else OPTIONS[1], actor=store.OWNER)
    item = None
    if accept:
        bot = bots.get(conn, p['bot_id'])
        item = store.create(conn, title=p['title'], actor=store.OWNER, type_id=p['type'], group=p['grp'],
                            bot_id=bot['id'] if bot and not bot['is_manager'] else '', headline=store.clip(p['why']))
        _finish(conn, p['id'], 'accepted', item['id'])
        runtime.announce(conn, item, store.OWNER)
    else:
        _finish(conn, p['id'], 'rejected')
        if p['bot_id'] != store.MANAGER and bots.get(conn, p['bot_id']):
            bus.send(conn, store.OWNER, p['bot_id'], 'status', f'机主没要提议「{p["title"]}」')
    inbox = store.find(conn, answered_item['id']) if answered_item else None
    if inbox and inbox['status'] not in store.CLOSED and not store.open_asks(conn, inbox['id']):
        inbox = store.close(conn, inbox['id'], 'done', actor='system', comment='提议都处理完了')
    return item or inbox


def check_pending(conn):
    """麻薯迟迟没处理的提议，到点直接问机主，免得悄悄丢了。"""
    S = host.studio
    limit = S.cfg('item_handover_minutes') * 60
    boss = S.active_assistant(conn)
    if boss and boss['last_active'] > boss['last_stop']:
        return
    for p in listing(conn, ('pending',)):
        if time.time() - p['created_at'] > limit:
            ask_owner(conn, p['id'], actor='system')
