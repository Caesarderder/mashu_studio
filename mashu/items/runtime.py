"""bot 与 worker 的会话（派工在下一段接上）。"""
from . import db as dbm


def active_dispatch(conn, item_id):
    return dbm.one(conn, 'SELECT * FROM hub_dispatches WHERE item_id=? AND state IN ("queued","running","asked") '
                         'ORDER BY created_at DESC LIMIT 1', item_id)


def item_closed(conn, item):
    """事项结束：还挂着的派工记为取消。"""
    with dbm.tx(conn):
        conn.execute('UPDATE hub_dispatches SET state="canceled", ended_at=? WHERE item_id=? AND state IN ("queued","running","asked")',
                     (dbm.now(), item['id']))


def apply_effect(conn, item, ask, answer):
    return item


def check_current_worker(conn, c, item):
    return None


def on_ask(conn, item, actor, c):
    return None


def on_deliver(conn, item, actor, c, summary):
    return None


def on_wait(conn, item, actor, c):
    return None


def wake(conn, item, note, *, actor, key=None):
    """等的事到了：回到进行中。"""
    from . import store
    if item['status'] != 'waiting':
        store.fail('rule', f'事项 #{item["num"]} 不在等待中')
    return store.update(conn, item['id'], actor=actor, status='working', headline=store.clip(note), progress_note=note, key=key)
