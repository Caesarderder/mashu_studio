"""审批卡 / 功能 ↔ 事项。待办只有一套真相：审批卡是谁的就以谁为准，事项照着反映。

- 一张发给机主的开着的审批卡 = 某个事项上的一个待答问题（report_id 唯一）。功能有事项就挂上去，没有就建一个；
  同一功能（或同一项目里不挂功能的卡）合并到同一个事项。
- 卡在旧页面被答、被收回、被转给别人 → 问题跟着关掉；在事项页答 → 直接批那张卡（service.answer）。
- 关联了功能的事项：进度跟功能阶段走；功能做完了，问机主验收。
reconcile 幂等，调度器每拍和接口读之前都跑。
"""
import json
import traceback

from . import bots, db as dbm
from . import host, store

QUESTIONS_KEY = 'questions'


def _report_item(conn, r):
    """这张卡该挂在哪个事项上（没有就建）。"""
    S = host.studio
    film, seq = r['film_id'] or '', r['seq_key'] or ''
    if film and seq:
        row = dbm.one(conn, f'SELECT id FROM items WHERE film_id=? AND seq_key=? AND status IN ({",".join("?" * len(store.OPEN))}) '
                            'ORDER BY num DESC LIMIT 1', film, seq, *store.OPEN)
    else:
        row = dbm.one(conn, f'SELECT id FROM items WHERE merge_key=? AND status IN ({",".join("?" * len(store.OPEN))}) '
                            'ORDER BY num DESC LIMIT 1', f'cards:{film}', *store.OPEN)
    if row:
        return store.get(conn, row['id'])
    f = S.film(conn, film) if film else None
    if f and seq:
        data = S.seq_state(f, seq) or {}
        title = data.get('title') or seq
    else:
        title = f'{f["title"]} 的决定' if f else '麻薯要你拍板的事'
    bot = bots.of_legacy(conn, film, r.get('bot')) if film else None
    return store.create(conn, title=store.clip(title, store.TITLE_MAX), actor='system', headline=store.clip(r['summary'] or r['text']),
                        group=store.group_of_project(film), project=film, status='working', source='report',
                        bot_id=bot['id'] if bot else '', source_key=str(r['id']), film_id=film or None, seq_key=seq or None,
                        merge_key=None if seq else f'cards:{film}', listed=False)


def _question_of(r, meta):
    qs = meta.get('questions') or []
    if qs:
        q = qs[0]
        return q.get('question') or r['summary'], [o['label'] for o in q.get('options') or []], q.get('recommend') or \
            (q.get('options') or [{}])[0].get('label', ''), dict(questions=qs, index=0, answers={})
    options = [str(o) for o in json.loads(r['options'] or '[]')]
    rec = str(meta.get('recommend') or '')
    if options and rec not in options:
        rec = options[0]
    text = r['text'] or ''
    question = r['summary'] or text.strip().splitlines()[0]
    return question, options, rec, {}


def _open_cards(conn):
    S = host.studio
    marks = ','.join('?' * len(S.NOTIFY_KINDS))
    return S.rows(conn, f'SELECT * FROM reports WHERE status="open" AND holder="executive" AND kind NOT IN ({marks}) ORDER BY id',
                  *S.NOTIFY_KINDS)


def _mirror_cards(conn):
    have = {r['report_id'] for r in dbm.rows(conn, 'SELECT report_id FROM item_asks WHERE report_id IS NOT NULL')}
    for r in _open_cards(conn):
        if r['id'] in have:
            continue
        meta = json.loads(r['meta'] or '{}')
        question, options, rec, extra = _question_of(r, meta)
        item = _report_item(conn, r)
        options = [store.clip(o, 120) for o in options]
        options = list(dict.fromkeys(options))[:6]
        rec = rec if rec in options else (options[0] if options else '')
        extra.update(kind=r['kind'], gate=r['gate'] or '')
        store.ask(conn, item['id'], store.clip(question, store.QUESTION_MAX), actor='system', options=options, recommended=rec,
                  report_id=r['id'], meta=extra, headline=store.clip(r['summary'] or question), key=f'card:{r["id"]}')


def settle_auto(conn, item_id):
    """系统为审批卡建的事项：卡都处理完了，功能还在做就回到进行中，否则结束。"""
    S = host.studio
    item = store.get(conn, item_id)
    if item['source'] != 'report' or item['status'] in store.CLOSED or store.open_asks(conn, item['id']):
        return item
    if item['film_id'] and item['seq_key']:
        f = S.film(conn, item['film_id'])
        data = S.seq_state(f, item['seq_key']) if f else None
        if data and not S.seq_done(data):
            if item['status'] != 'working':
                item = store.update(conn, item['id'], actor='system', status='working', headline='已答复，功能继续做')
            return item
    return store.close(conn, item['id'], 'done', actor='system', comment='已处理')


def _close_stale_cards(conn):
    S = host.studio
    for a in dbm.rows(conn, 'SELECT * FROM item_asks WHERE report_id IS NOT NULL AND status="open"'):
        r = S.one(conn, 'SELECT * FROM reports WHERE id=?', a['report_id'])
        if r and r['status'] == 'open' and r['holder'] == 'executive':
            continue
        if r and r['status'] == 'open':
            answer, status = '已转给别人处理', 'withdrawn'
        else:
            answer = (r or {}).get('answer') or '卡片已撤销'
            status = 'answered' if r and r['answer'] else 'withdrawn'
        store.close_ask(conn, a['id'], answer=answer, actor='system', status=status)
        settle_auto(conn, a['item_id'])


def _follow_features(conn):
    S = host.studio
    linked = dbm.rows(conn, f'SELECT id FROM items WHERE film_id IS NOT NULL AND seq_key IS NOT NULL AND source IS NOT "report" '
                            f'AND status IN ({",".join("?" * len(store.OPEN))})', *store.OPEN)
    for row in linked:
        item = store.get(conn, row['id'])
        f = S.film(conn, item['film_id'])
        data = S.seq_state(f, item['seq_key']) if f else None
        if not data:
            continue
        if S.seq_done(data):
            if not store.open_asks(conn, item['id']) and not dbm.one(
                    conn, 'SELECT 1 x FROM item_asks WHERE item_id=? AND kind="accept"', item['id']):
                store.deliver(conn, item['id'], f'功能「{data.get("title") or item["title"]}」已做完', actor='system',
                              key=f'feature-done:{item["id"]}')
            continue
        blocker = data.get('blocker')
        if blocker and S.blocker_kind(data) == 'wait' and item['status'] == 'working':
            store.wait(conn, item['id'], store.clip(blocker, 200), dict(type='external', note='功能阻塞解除后自动恢复'),
                       actor='system')
        elif not blocker and item['status'] == 'waiting' and (item['wake'] or {}).get('note') == '功能阻塞解除后自动恢复':
            store.update(conn, item['id'], actor='system', status='working', headline='阻塞解除，继续做')


def feature_progress(conn, item):
    S = host.studio
    if not (item['film_id'] and item['seq_key']):
        return None
    f = S.film(conn, item['film_id'])
    data = S.seq_state(f, item['seq_key']) if f else None
    stages = (data or {}).get('stages') or []
    if not stages:
        return None
    return dict(done=sum(1 for s in stages if s.get('status') in S.DONE), total=len(stages))


def reconcile(conn):
    """任何一步出错只记日志：审批卡本身的流程不能被事项页拖垮。"""
    for step in (_mirror_cards, _close_stale_cards, _follow_features):
        try:
            step(conn)
        except Exception as exc:
            if conn.in_transaction:
                conn.rollback()
            host.studio.log_event(conn, 'error', level='error', where=f'items.sync.{step.__name__}',
                                  err=f'{type(exc).__name__}: {exc}', tb=traceback.format_exc()[-1500:])
