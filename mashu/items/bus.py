"""bot、worker 与麻薯之间的消息。五种类型，status 永远不叫醒任何人（代码强制）：
status 只记进 hub_mail 和事项时间线，不进投递队列，调度器看不到它，自然不会为它开会话。

地址：mashu（麻薯）| <bot id 或名字> | worker:<事项编号>。
"""
from . import bots, db as dbm, host, store

TYPES = ('handoff', 'question', 'reply', 'done', 'status')
TYPE_LABEL = dict(handoff='派活', question='提问', reply='回复', done='交回结果', status='进展')
SENDER = 'hub'          # 消息表里的发送者标记：不是 assistant / producer，回复不会被自动转呈、也就不会顺带叫醒麻薯


def resolve(conn, address):
    """地址 → dict(kind, id, name, target, channel)。"""
    text = str(address or '').strip()
    if text.startswith('worker:'):
        item = store.get(conn, text.split(':', 1)[1])
        return dict(kind='worker', id=f'worker:{item["num"]}', name=f'#{item["num"]} 的 worker',
                    target=f'worker:{item["num"]}', channel=f'item:{item["num"]}', item=item)
    if text.startswith('bot:'):
        text = text[4:]
    b = bots.require(conn, text)
    return dict(kind='manager' if b['is_manager'] else 'bot', id=b['id'], name=b['name'],
                target=bots.target(b), channel=bots.channel(b), bot=b)


def name_of(conn, sender):
    if sender == store.OWNER:
        return '机主'
    if sender == 'system':
        return '系统'
    if sender.startswith('worker:'):
        return f'#{sender.split(":", 1)[1]} 的 worker'
    b = bots.get(conn, sender.split(':', 1)[1] if sender.startswith('bot:') else sender)
    return b['name'] if b else sender


def _hint(conn, mtype, sender, item):
    num = f' --item {item["num"]}' if item else ''
    if mtype in ('handoff', 'question'):
        who = 'mashu' if sender in (store.MANAGER, store.OWNER, 'system') else sender.replace('bot:', '')
        tail = f'；看事项：mashu item show {item["num"]}' if item else ''
        return f'\n（要回话：mashu hub send {who} --type reply{num} "…"{tail}）'
    return ''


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
    body = (f'[麻薯事项邮件 · {TYPE_LABEL[mtype]}{about} · 来自{name_of(conn, sender)}]\n{text[:8000]}'
            + _hint(conn, mtype, sender, item))
    mid = host.studio.post(conn, SENDER, dest['channel'], 'mail', body, target=dest['target'])
    conn.execute('UPDATE hub_mail SET message_id=? WHERE id=?', (mid, mail_id))
    conn.commit()
    return dict(id=mail_id, delivered_to=dest['id'], wakes=True)
