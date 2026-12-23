"""机主的动作，以及动作带来的副作用：批审批卡、把回复交给提问的 bot / worker、让人接着推进。

网页（POST /api/items…）和命令行（机主在终端里）走同一套。
"""
from . import api, bots, bus, db as dbm, host, memory, proposals, runtime, store, sync, types

ACTIONS = ('answer', 'accept', 'return', 'comment', 'focus', 'unfocus', 'set_status', 'call', 'hold', 'resume', 'keep', 'unlist',
           'move')


def responsible(conn, item):
    """现在该把话递给谁：在等回复的 worker > 负责的 bot > 麻薯。"""
    asked = runtime.of_item(conn, item['id'], ('asked',))
    if asked:
        return f'worker:{asked[-1]["n"]}'
    b = bots.get(conn, item['bot_id']) if item['bot_id'] else None
    return b['id'] if b else store.MANAGER


def _route(conn, item, address, mtype, text, key):
    if not address:
        return
    try:
        bus.send(conn, store.OWNER, address, mtype, text, item=item, key=key)
    except store.ItemError as exc:           # 提问的 bot 已经归档：交给麻薯，不丢
        if exc.code != 'not_found':
            raise
        address = store.MANAGER
        bus.send(conn, store.OWNER, address, mtype, text, item=item, key=key)
    if address != store.MANAGER and mtype == 'reply':      # 麻薯记一笔就够，不叫醒
        bus.send(conn, store.OWNER, store.MANAGER, 'status', text, item=item, key=key and f'{key}:copy')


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
    if meta.get('effect') == 'proposal' and text not in proposals.OPTIONS:
        store.fail('invalid', f'提议只能回答 {" 或 ".join(proposals.OPTIONS)}')
    if ask['report_id']:
        _answer_report(conn, ask, text, None, trusted)
    out = store.close_ask(conn, ask['id'], answer=text, actor=store.OWNER, key=key)
    if ask['report_id']:
        return sync.settle_auto(conn, out['id'])
    if meta.get('effect'):
        return runtime.apply_effect(conn, out, ask, text)
    _route(conn, out, ask['reply_to'], 'reply', f'机主对「{ask["question"]}」的回答：{text}', f'answer:{ask["id"]}')
    return out


def _answer_multi(conn, item, ask, text, *, version, key, trusted):
    """多问题卡一题一题给机主；最后一题答完才批那张卡。"""
    import json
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
    if ask and bots.get(conn, out['bot_id']) and out['bot_id'] != store.MANAGER:
        bus.send(conn, store.OWNER, out['bot_id'], 'status', '机主验收通过' + (f'：{comment}' if comment else ''), item=out,
                 key=f'accept:{ask["id"]}')
    return out


def send_back(conn, item, comment, *, version=None, key=None):
    ask = next((a for a in store.open_asks(conn, item['id']) if a['kind'] == 'accept'), None)
    out = store.send_back(conn, item['id'], comment, version=version, key=key)
    bot = bots.get(conn, out['bot_id']) if out['bot_id'] else None
    reply_to = (ask or {}).get('reply_to') or runtime.reply_to_for_delivery(conn, out) or (bot['id'] if bot else store.MANAGER)
    _route(conn, out, reply_to, 'handoff', f'机主退回了这次交付：{comment}\n改完再 mashu task deliver {out["num"]}。',
           f'return:{(ask or {}).get("id")}')
    return out


def comment(conn, item, text, *, version=None, key=None):
    if not str(text or '').strip():
        store.fail('invalid', '留言不能为空')
    out = store.mutate(conn, item['id'], store.OWNER, 'comment', lambda cur: ({}, dict(text=str(text).strip()[:4000])),
                       version=version, key=key, request=dict(text=text))
    if not out['held'] and out['status'] not in store.CLOSED:
        _route(conn, out, responsible(conn, out), 'handoff', f'机主在 Task 上留言：{text}', f'comment:{key}' if key else None)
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


def hold(conn, item, on, *, actor=store.OWNER, version=None, key=None):
    out = store.set_held(conn, item['id'], on, actor=actor, version=version, key=key)
    if on:
        runtime.on_hold(conn, out)
    elif item['held']:
        runtime.on_resume(conn, out)
    return out


def keep(conn, item, on, *, actor=store.OWNER, version=None, key=None):
    """从「全部记录」挑进机主列表，或移出。"""
    out = store.set_listed(conn, item['id'], on, actor=actor, version=version, key=key)
    if on and not item['listed']:
        runtime.announce(conn, out, actor)
    return out


def add_task(conn, body):
    """网页上机主新加一个 Task：{text 或 title, key, type?, group?, bot?, done_means?, note?}。只写一句话时由麻薯补齐。"""
    if isinstance(body, dict) and body.get('text') and not body.get('title'):
        text = str(body['text']).strip()
        body = dict(body, title=store.clip(text.rstrip('。.!！'), store.TITLE_MAX), note=body.get('note') or text)
    if not isinstance(body, dict) or not str(body.get('key') or ''):
        store.fail('invalid', '要带 key（防重复提交）')
    bot = bots.require(conn, body['bot']) if body.get('bot') else None
    note = str(body.get('note') or '').strip()
    type_id = str(body.get('type') or types.DEFAULT_TYPE)
    item = store.create(conn, title=body.get('title'), actor=store.OWNER, type_id=type_id,
                        group=str(body.get('group') or ''), bot_id=bot['id'] if bot and not bot['is_manager'] else '',
                        done_means=str(body.get('done_means') or ''), key=f'api:add:{body["key"]}')
    runtime.announce(conn, item, store.OWNER, note)
    return dict(ok=True, item=api.card(conn, store.get(conn, item['id'])))


def reorder(conn, body):
    if not isinstance(body, dict) or not isinstance(body.get('ids'), list) or not str(body.get('key') or ''):
        store.fail('invalid', '要带 ids（按想要的顺序）和 key')
    store.reorder(conn, body['ids'], actor=store.OWNER, key=f'api:order:{body["key"]}')
    return dict(ok=True)


def decide_proposals(conn, body):
    """一次处理几条提议：{accept: [id], reject: [id], key}。"""
    if not isinstance(body, dict) or not str(body.get('key') or ''):
        store.fail('invalid', '要带 accept / reject 和 key')
    tasks = []
    for name in ('accept', 'reject'):
        for pid in body.get(name) or []:
            out = decide_proposal(conn, pid, dict(action=name))
            if out['item']:
                tasks.append(out['item'])
    return dict(ok=True, tasks=tasks)


def move(conn, item, before, *, key=None):
    """把这件排到 before 前面；before 为空就是排到最后。只改顺序，不动版本。"""
    order = [i['id'] for i in api.task_list(conn) if not i['held'] and i['id'] != item['id']]
    target = store.get(conn, before)['id'] if before else None
    at = order.index(target) if target in order else len(order)
    order.insert(at, item['id'])
    ranks = sorted(store.get(conn, i)['rank'] for i in order)
    with dbm.tx(conn):
        for item_id, rank in zip(order, ranks):
            conn.execute('UPDATE items SET rank=? WHERE id=?', (rank, item_id))


def decide_proposal(conn, pid, body):
    name = (body or {}).get('action')
    if name not in ('accept', 'reject'):
        store.fail('invalid', 'action 只能是 accept / reject')
    p = proposals.get(conn, pid)
    if p['status'] in ('accepted', 'rejected') and (p['status'] == 'accepted') == (name == 'accept'):
        item = store.find(conn, p['item_id']) if p['item_id'] else None      # 重复提交
    else:
        ask = store.ask_row(conn, p['ask_id']) if p['ask_id'] else None
        answered = store.find(conn, ask['item_id']) if ask else None
        item = proposals.decide(conn, p['id'], name == 'accept', answered_item=answered)
    return dict(ok=True, item=api.Cards(conn).card(item) if name == 'accept' and item else None)


def add_chat(conn, bot_id, body):
    """机主给某个 bot 另开一个聊天：{title, key}。"""
    if not isinstance(body, dict) or not str(body.get('key') or ''):
        store.fail('invalid', '要带 key（防重复提交）')
    request, key = [bot_id, str(body.get('title') or '')], f'api:chat:{body["key"]}'
    prior = store.receipt(conn, key, request)
    if prior:
        return prior
    out = bots.add_chat(conn, bot_id, body.get('title'))
    with dbm.tx(conn):
        store.store_receipt(conn, key, request, out)
    return out


def undo_change(conn, bot_id, change_id, body):
    if not isinstance(body, dict) or not str(body.get('key') or ''):
        store.fail('invalid', '要带 key（防重复提交）')
    edit_profile(conn, bot_id, dict(action='undo', change=int(change_id), key=f'undo:{body["key"]}'))
    return dict(ok=True, **api.changes(conn, bot_id))


def send_message(conn, bot_id, body):
    """机主对麻薯 / 某个 bot 说一句：{text, key, item_id?, chat?}。回复是异步的，读消息接口拿。"""
    S = host.studio
    if not isinstance(body, dict) or not str(body.get('key') or '') or not str(body.get('text') or '').strip():
        store.fail('invalid', '要带 text 和 key')
    b = bots.require(conn, bot_id)
    chat = str(body.get('chat') or '')
    if chat and (b['is_manager'] or not bots.has_chat(conn, b['id'], chat)):
        store.fail('not_found', '没有这个聊天')
    request, key = [b['id'], body['text'], body.get('item_id'), chat], f'api:say:{body["key"]}'
    prior = store.receipt(conn, key, request)
    if prior:
        return prior
    text = str(body['text']).strip()
    if body.get('item_id'):
        item = store.get(conn, body['item_id'])
        text = f'（关于 Task #{item["num"]}「{item["title"]}」） {text}'
    channel = f'bot:{b["id"]}~{chat}' if chat else bots.channel(b)
    target = channel if chat else bots.target(b)
    if b['legacy_film'] and not chat:
        mid = S.user_chat(conn, channel, text, target)
    else:
        mid = S.post(conn, 'executive', channel, 'chat', text, target=target)
    row = S.one(conn, 'SELECT ts FROM messages WHERE id=?', mid)
    out = dict(message=dict(id=mid, who='me', text=str(body['text']).strip(), at=row['ts']))
    with dbm.tx(conn):
        store.store_receipt(conn, key, request, out)
    return out


PROFILE_ACTIONS = ('save', 'add', 'replace', 'forget', 'undo')


def edit_profile(conn, bot_id, body):
    """机主在网页上改某个 bot 的 Soul / 记忆或撤回改动。"""
    if not isinstance(body, dict) or body.get('action') not in PROFILE_ACTIONS or not str(body.get('key') or ''):
        store.fail('invalid', f'要带 action（{" / ".join(PROFILE_ACTIONS)}）和 key')
    if bot_id != memory.SHARED:
        bot_id = bots.require(conn, bot_id)['id']
    memory.ensure(conn, bot_id)
    name, request = body['action'], [bot_id, {k: v for k, v in body.items() if k != 'key'}]
    api_key = f'api:profile:{body["key"]}'
    if store.receipt(conn, api_key, request):
        return api.bot_profile(conn, bot_id)
    kw = dict(actor=store.OWNER, source='owner')
    if name == 'save':
        memory.save(conn, bot_id, str(body.get('file') or ''), body.get('text'), base_text=body.get('base'),
                    version=body.get('version'))
    elif name == 'add':
        memory.add(conn, bot_id, body.get('text'), **kw)
    elif name == 'replace':
        memory.replace(conn, bot_id, body.get('old'), body.get('new'), **kw)
    elif name == 'forget':
        memory.forget(conn, bot_id, body.get('text'), **kw)
    else:
        memory.undo(conn, bot_id, body.get('change'), **kw)
    with dbm.tx(conn):
        store.store_receipt(conn, api_key, request, dict(ok=True))
    return api.bot_profile(conn, bot_id)


def action(conn, ref, body, *, trusted=False):
    """网页动作：{action, version, key, ...}。版本不符抛 version_conflict；同 key 重复提交只生效一次。"""
    if not isinstance(body, dict):
        store.fail('invalid', '请求体要是对象')
    name, version, key = body.get('action'), body.get('version'), str(body.get('key') or '')
    if name not in ACTIONS:
        store.fail('invalid', f'action 只能是 {" / ".join(ACTIONS)}')
    if not isinstance(version, int) or isinstance(version, bool):
        store.fail('invalid', '要带 version（你看到的版本）')
    if not key:
        store.fail('invalid', '要带 key（防重复提交）')
    item = store.get(conn, ref)
    request = [item['id'], {k: v for k, v in body.items() if k != 'key'}]
    api_key = f'api:{key}'

    def result(**extra):
        return dict(ok=True, item=api.card(conn, store.get(conn, item['id'])), **extra)

    if store.receipt(conn, api_key, request):            # 重复提交：直接回当前状态，不再做一遍
        return result(duplicate=True)
    if version != item['version']:
        store.fail('version_conflict', f'#{item["num"]} 已经变了，刷新后重试', version=item['version'],
                   item=api.card(conn, item))
    inner = f'act:{key}'
    if name == 'answer':
        answer(conn, item, body.get('option') or body.get('choice') or body.get('text'), ask_id=body.get('ask_id'), key=inner,
               trusted=trusted)
    elif name == 'accept':
        accept(conn, item, comment=str(body.get('comment') or ''), version=version, key=inner)
    elif name == 'return':
        send_back(conn, item, body.get('comment') or body.get('text'), version=version, key=inner)
    elif name == 'comment':
        comment(conn, item, body.get('text') or body.get('comment'), version=version, key=inner)
    elif name in ('focus', 'unfocus'):
        store.focus(conn, item['id'], name == 'focus', actor=store.OWNER, version=version, key=inner)
    elif name in ('hold', 'resume'):
        hold(conn, item, name == 'hold', version=version, key=inner)
    elif name in ('keep', 'unlist'):
        keep(conn, item, name == 'keep', version=version, key=inner)
    elif name == 'move':
        move(conn, item, body.get('before'))
    elif name == 'set_status' and body.get('status') == 'planned':           # 网页的「先放着」
        hold(conn, item, True, version=version, key=inner)
    elif name == 'set_status' and body.get('status') == 'working' and item['held']:
        hold(conn, item, False, version=version, key=inner)
    elif name == 'set_status':
        set_status(conn, item, body.get('status'), waiting_for=body.get('waiting_for') or '', wake=body.get('wake'),
                   comment=str(body.get('comment') or ''), version=version, key=inner)
    else:
        store.call(conn, item['id'], str(body.get('method') or ''), body.get('input') or {}, actor=store.OWNER,
                   version=version, key=inner)
    with dbm.tx(conn):
        store.store_receipt(conn, api_key, request, dict(id=item['id']))
    return result()
