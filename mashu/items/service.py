"""机主对事项做动作，以及动作带来的副作用：批审批卡、把回复交给提问的 bot / worker。

网页（POST /api/items/<id>/action）和命令行（机主在终端里）走同一套。
"""
from . import api, bots, bus, db as dbm, host, runtime, store, sync

ACTIONS = ('answer', 'accept', 'return', 'comment', 'focus', 'unfocus', 'set_status', 'call')


def responsible(conn, item):
    """现在该把话递给谁：在跑的 worker > 负责的 bot > 麻薯。"""
    if runtime.active_dispatch(conn, item['id']):
        return f'worker:{item["num"]}'
    b = bots.get(conn, item['bot_id']) if item['bot_id'] else None
    return b['id'] if b else store.MANAGER


def _route(conn, item, address, mtype, text, key):
    if not address:
        return
    try:
        bus.send(conn, store.OWNER, address, mtype, text, item=item, key=key)
    except store.ItemError as exc:           # 提问的 bot 已经被删：交给麻薯，不丢
        if exc.code != 'not_found':
            raise
        bus.send(conn, store.OWNER, store.MANAGER, mtype, text, item=item, key=key)


def _answer_report(conn, ask, text, answers, trusted):
    S = host.studio
    r = S.report(conn, ask['report_id'])
    S.answer_report(conn, r['id'], None, text, answers=answers, trusted_bot_action=trusted and r['kind'] == 'bot-action',
                    trusted_land=trusted and r['gate'] == 'land')


def answer(conn, item, text, *, ask_id=None, version=None, key=None, trusted=False):
    asks = store.open_asks(conn, item['id'])
    ask = next((a for a in asks if ask_id is None or str(a['id']) == str(ask_id)), None)
    if not ask:
        store.fail('rule', '这个问题已经处理过了' if ask_id else '现在没有要你回答的问题')
    text = str(text or '').strip()
    if not text:
        store.fail('invalid', '回答不能为空（选一个选项或写一句）')
    if ask['kind'] == 'accept':
        if text == '通过':
            return accept(conn, item, version=version, key=key)
        return send_back(conn, item, text.removeprefix('退回').lstrip('：: ') or text, version=version, key=key)
    meta = ask['meta']
    if ask['report_id'] and meta.get('questions'):
        return _answer_multi(conn, item, ask, text, version=version, key=key, trusted=trusted)
    if ask['report_id']:
        _answer_report(conn, ask, text, None, trusted)
    out = store.close_ask(conn, ask['id'], answer=text, actor=store.OWNER, key=key)
    if ask['report_id']:
        out = sync.settle_auto(conn, out['id'])
    elif meta.get('effect'):
        out = runtime.apply_effect(conn, out, ask, text)
    else:
        _route(conn, out, ask['reply_to'], 'reply', f'机主对「{ask["question"]}」的回答：{text}', f'answer:{ask["id"]}')
    return out


def _answer_multi(conn, item, ask, text, *, version, key, trusted):
    """多问题卡一题一题给机主；最后一题答完才批那张卡。"""
    meta = ask['meta']
    qs, index = meta['questions'], meta.get('index', 0)
    answers = dict(meta.get('answers') or {}, **{str(index + 1): text})
    if index + 1 >= len(qs):
        _answer_report(conn, ask, '', answers, trusted)
        out = store.close_ask(conn, ask['id'], answer=text, actor=store.OWNER, key=key)
        return sync.settle_auto(conn, out['id'])
    q = qs[index + 1]
    options = [o['label'] for o in q.get('options') or []]

    def apply(cur):
        import json
        conn.execute('UPDATE item_asks SET question=?, options=?, recommended=?, meta=? WHERE id=?',
                     (store.clip(q['question'], store.QUESTION_MAX), json.dumps(options, ensure_ascii=False),
                      q.get('recommend') or (options[0] if options else ''),
                      json.dumps(dict(meta, index=index + 1, answers=answers), ensure_ascii=False), ask['id']))
        return dict(headline=store.clip(q['question'])), dict(ask=ask['id'], question=ask['question'], answer=text)

    return store.mutate(conn, item['id'], store.OWNER, 'answer', apply, version=version, key=key,
                        request=dict(ask=ask['id'], answer=text, index=index))


def accept(conn, item, *, comment='', version=None, key=None):
    ask = next((a for a in store.open_asks(conn, item['id']) if a['kind'] == 'accept'), None)
    out = store.accept(conn, item['id'], comment=comment, version=version, key=key)
    runtime.item_closed(conn, out)
    if ask and out['bot_id'] and out['bot_id'] != store.MANAGER:
        bus.send(conn, store.OWNER, out['bot_id'], 'status', '机主验收通过' + (f'：{comment}' if comment else ''), item=out,
                 key=f'accept:{ask["id"]}')
    return out


def send_back(conn, item, comment, *, version=None, key=None):
    ask = next((a for a in store.open_asks(conn, item['id']) if a['kind'] == 'accept'), None)
    out = store.send_back(conn, item['id'], comment, version=version, key=key)
    reply_to = (ask or {}).get('reply_to') or responsible(conn, out)
    _route(conn, out, reply_to, 'handoff', f'机主退回了这次交付：{comment}\n改完再 mashu item deliver {out["num"]}。',
           f'return:{(ask or {}).get("id")}')
    return out


def comment(conn, item, text, *, version=None, key=None):
    def apply(cur):
        return {}, dict(text=str(text).strip()[:4000])

    if not str(text or '').strip():
        store.fail('invalid', '留言不能为空')
    out = store.mutate(conn, item['id'], store.OWNER, 'comment', apply, version=version, key=key, request=dict(text=text))
    _route(conn, out, responsible(conn, out), 'reply', f'机主在事项上留言：{text}', f'comment:{key}' if key else None)
    return out


def set_status(conn, item, status, *, waiting_for='', wake=None, comment='', version=None, key=None):
    if status == 'waiting':
        return store.wait(conn, item['id'], waiting_for, wake or {}, actor=store.OWNER, version=version, key=key)
    if status in store.CLOSED:
        out = store.close(conn, item['id'], status, actor=store.OWNER, comment=comment, version=version, key=key)
        runtime.item_closed(conn, out)
        return out
    if status == 'needs_you':
        store.fail('invalid', '「等你处理」只能由问题或成品产生')
    return store.update(conn, item['id'], actor=store.OWNER, status=status, version=version, key=key)


def action(conn, ref, body, *, trusted=False):
    """网页动作：{action, version, key, ...}。版本不符抛 version_conflict；同 key 重复提交只生效一次。"""
    if not isinstance(body, dict):
        store.fail('invalid', '请求体要是对象')
    name, version, key = body.get('action'), body.get('version'), str(body.get('key') or '')
    if name not in ACTIONS:
        store.fail('invalid', f'action 只能是 {" / ".join(ACTIONS)}')
    if not isinstance(version, int) or isinstance(version, bool):
        store.fail('invalid', '要带 version（你看到的事项版本）')
    if not key:
        store.fail('invalid', '要带 key（防重复提交）')
    item = store.get(conn, ref)
    request = [item['id'], {k: v for k, v in body.items() if k != 'key'}]
    api_key = f'api:{key}'
    if store.receipt(conn, api_key, request):            # 重复提交：直接回当前状态，不再做一遍
        return api.detail(conn, item['id'])
    if version != item['version']:
        store.fail('version_conflict', f'事项 #{item["num"]} 已经变了，刷新后重试', version=item['version'])
    inner = f'act:{key}'
    if name == 'answer':
        answer(conn, item, body.get('choice') or body.get('text'), ask_id=body.get('ask_id'), version=None, key=inner,
               trusted=trusted)
    elif name == 'accept':
        accept(conn, item, comment=str(body.get('comment') or ''), version=version, key=inner)
    elif name == 'return':
        send_back(conn, item, body.get('comment') or body.get('text'), version=version, key=inner)
    elif name == 'comment':
        comment(conn, item, body.get('text') or body.get('comment'), version=version, key=inner)
    elif name in ('focus', 'unfocus'):
        store.focus(conn, item['id'], name == 'focus', actor=store.OWNER, version=version, key=inner)
    elif name == 'set_status':
        set_status(conn, item, body.get('status'), waiting_for=body.get('waiting_for') or '', wake=body.get('wake'),
                   comment=str(body.get('comment') or ''), version=version, key=inner)
    else:
        store.call(conn, item['id'], str(body.get('method') or ''), body.get('input') or {}, actor=store.OWNER,
                   version=version, key=inner)
    with dbm.tx(conn):
        store.store_receipt(conn, api_key, request, dict(id=item['id']))
    return api.detail(conn, item['id'])
