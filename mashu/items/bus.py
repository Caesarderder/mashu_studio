"""麻薯、bot、worker 之间的消息（机主的回复、系统发现的问题也走这里）。

五种类型，status 永远不叫醒任何人（代码强制）：status 只记进 hub_mail 和事项时间线，
不进投递队列，调度器看不到它，自然不会为它开会话。

地址：mashu（麻薯）| <bot id 或名字> | worker:<编号>。
"""
from . import bots, db as dbm
from . import host, store

TYPES = ('handoff', 'question', 'reply', 'done', 'status')
TYPE_LABEL = dict(handoff='派活', question='提问', reply='回复', done='交回结果', status='进展')
SENDER = 'hub'          # 消息表里的发送者标记：不是 assistant / producer，回复不会被自动转呈、顺带叫醒别人


def worker_row(conn, address):
    text = str(address or '').strip()
    num = text.split(':', 1)[1] if text.startswith('worker:') else ''
    if not num.isdigit():
        return None
    return dbm.one(conn, 'SELECT * FROM item_workers WHERE n=?', int(num))


def resolve(conn, address):
    """地址 → dict(kind, id, target, channel)。"""
    text = str(address or '').strip()
    if text.startswith('worker:'):
        w = worker_row(conn, text)
        if not w:
            store.fail('not_found', f'没有 {text}')
        return dict(kind='worker', id=f'worker:{w["n"]}', target=f'worker:{w["n"]}', channel=f'worker:{w["n"]}', worker=w)
    b = bots.require(conn, text.removeprefix('bot:'))
    # 给麻薯的内部邮件不放进机主和麻薯的对话里（照样投给它的会话）
    return dict(kind='manager' if b['is_manager'] else 'bot', id=b['id'], target=bots.target(b),
                channel='mail:mashu' if b['is_manager'] else bots.channel(b), bot=b)


def name_of(conn, sender):
    if sender == store.OWNER:
        return '机主'
    if sender == 'system':
        return '系统'
    if sender.startswith('worker:'):
        return f'worker {sender.split(":", 1)[1]} 号'
    if sender.startswith('crew:'):
        return f'执行者（{sender.split(":", 1)[1]}）'
    b = bots.get(conn, sender)
    return b['name'] if b else sender


def send(conn, sender, recipient, mtype, text, *, item=None, key=None):
    """发一条。返回 dict(id, delivered_to, wakes)。同一个 key 只发一次。"""
    if mtype not in TYPES:
        store.fail('invalid', f'消息类型只能是 {" / ".join(TYPES)}')
    text = str(text or '').strip()
    if not text:
        store.fail('invalid', '内容不能为空')
    dest = resolve(conn, recipient)
    if item is not None and not isinstance(item, dict):
        item = store.get(conn, item)
    if key:
        old = dbm.one(conn, 'SELECT * FROM hub_mail WHERE key=?', key)
        if old:
            return dict(id=old['id'], delivered_to=old['recipient'], wakes=old['type'] != 'status', duplicate=True)
    with dbm.tx(conn):
        mail_id = conn.execute('INSERT INTO hub_mail(ts, sender, recipient, type, item_id, text, key) VALUES(?,?,?,?,?,?,?)',
                               (dbm.now(), sender, dest['id'], mtype, item['id'] if item else None, text[:8000], key)).lastrowid
    if mtype == 'status':
        if item:
            store.note(conn, item['id'], text, actor=sender, kind='status', data=dict(to=dest['id']))
        return dict(id=mail_id, delivered_to=dest['id'], wakes=False)
    about = f' · 事项 #{item["num"]}「{item["title"]}」' if item else ''
    body = f'[工作台邮件 · {TYPE_LABEL[mtype]}{about} · 来自{name_of(conn, sender)}]\n{text[:8000]}'
    mid = host.studio.post(conn, SENDER, dest['channel'], 'mail', body, target=dest['target'])
    conn.execute('UPDATE hub_mail SET message_id=? WHERE id=?', (mid, mail_id))
    conn.commit()
    return dict(id=mail_id, delivered_to=dest['id'], wakes=True)


def asking_bot(conn, item_id):
    """这件事上最近一个向麻薯提问、还没得到机主答复的 bot。"""
    q = dbm.one(conn, 'SELECT sender, ts FROM hub_mail WHERE item_id=? AND type="question" AND recipient=? ORDER BY id DESC LIMIT 1',
                item_id, store.MANAGER)
    if not q:
        return ''
    if dbm.one(conn, 'SELECT 1 x FROM hub_mail WHERE item_id=? AND type="reply" AND recipient=? AND ts>?', item_id,
               q['sender'], q['ts']):
        return ''
    return q['sender']
