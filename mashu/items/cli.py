"""命令行：mashu item …。默认输出很短，全量要显式要（--full / --events / --json）。

身份：没有麻薯会话环境 = 机主本人；会话里按角色（麻薯 / bot / worker / 执行者）限权。
"""
import json
import sys
from pathlib import Path

from . import api, bots, bus, db as dbm, demo, host, runtime, service, store, sync, types

LIST_LIMIT = 20


def add_parsers(add):
    s = add('item', help='事项：add / list / show / update / ask / deliver / wait / done / cancel / focus / types / type-check')
    sub = s.add_subparsers(dest='item_action', required=True)

    def cmd(name, help_, ref=True):
        p = sub.add_parser(name, help=help_)
        p.add_argument('--json', action='store_true', default=False, dest='item_json')
        if ref:
            p.add_argument('ref', help='事项编号（12 或 #12）')
        return p

    def common(p):
        p.add_argument('--key', help='幂等键：同一个键重复提交只生效一次')
        p.add_argument('--version', type=int, help='你看到的版本号；对不上就报冲突')

    def fields(p):
        p.add_argument('--field', action='append', default=[], metavar='名=值', help='类型字段；值是 JSON 就按 JSON 解析，可重复')
        p.add_argument('--fields', help='类型字段的 JSON 对象（- 从标准输入读）')

    p = cmd('add', '新建事项（--bot 会顺手派给它）', ref=False)
    p.add_argument('--title', required=True)
    p.add_argument('--type', default=types.DEFAULT_TYPE)
    p.add_argument('--headline', default='')
    p.add_argument('--group', default='')
    p.add_argument('--bot', default='')
    p.add_argument('--project', default='')
    p.add_argument('--done-means', default='')
    p.add_argument('--feature', help='关联已有功能 <项目>/<功能编号>')
    p.add_argument('--brief', help='派给 bot 时附的说明（不写用标题和完成标准）')
    p.add_argument('--no-handoff', action='store_true')
    p.add_argument('--focus', action='store_true', help='同时放进今日关注')
    p.add_argument('--key')
    fields(p)

    p = cmd('list', '列事项（默认只列没结束的）', ref=False)
    p.add_argument('--status'); p.add_argument('--group'); p.add_argument('--type'); p.add_argument('--bot')
    p.add_argument('--q'); p.add_argument('--all', action='store_true', help='含已完成 / 已取消')
    p.add_argument('--limit', type=int, default=LIST_LIMIT)

    p = cmd('show', '看一个事项')
    p.add_argument('--full', action='store_true', help='含字段、附件、worker')
    p.add_argument('--events', action='store_true', help='含时间线')

    p = cmd('update', '改一句现状、字段、归类、负责 bot')
    p.add_argument('--title'); p.add_argument('--headline'); p.add_argument('--group'); p.add_argument('--bot')
    p.add_argument('--project'); p.add_argument('--done-means'); p.add_argument('--status', choices=['planned', 'working'])
    p.add_argument('--note', help='记一条进展（只进时间线，不打扰任何人）')
    fields(p); common(p)

    p = cmd('ask', '请机主拍板（事项进「等你处理」）')
    p.add_argument('question')
    p.add_argument('--options', help='用 | 分隔')
    p.add_argument('--recommend', help='推荐项（文字或 A/B）')
    p.add_argument('--kind', choices=['decision', 'problem', 'reminder'], default='decision')
    p.add_argument('--headline'); common(p)

    p = cmd('answer', '机主回答当前问题'); p.add_argument('text'); p.add_argument('--key')

    p = cmd('deliver', '交付成品等机主验收')
    p.add_argument('summary')
    p.add_argument('--file', action='append', default=[], help='截图、文档等附件，可重复')
    p.add_argument('--link', action='append', default=[], metavar='[标签=]URL')
    p.add_argument('--headline'); common(p)

    p = cmd('accept', '机主验收通过'); p.add_argument('comment', nargs='?', default=''); p.add_argument('--key')
    p = cmd('return', '机主退回'); p.add_argument('comment'); p.add_argument('--key')

    p = cmd('wait', '标成等外部：必须写明等什么、什么会叫醒它')
    p.add_argument('waiting_for')
    g = p.add_mutually_exclusive_group(required=True)
    g.add_argument('--wake-at', help='到这个时间叫醒，如 2026-12-24T09:00')
    g.add_argument('--wake-item', help='那个事项结束时叫醒')
    g.add_argument('--wake-note', help='外部事件：写清谁、什么时候会 mashu item wake')
    common(p)

    p = cmd('wake', '外部事件到了，叫醒等待中的事项'); p.add_argument('note', nargs='?', default=''); p.add_argument('--key')
    p = cmd('done', '结束事项'); p.add_argument('comment', nargs='?', default=''); common(p)
    p = cmd('cancel', '取消事项'); p.add_argument('comment'); common(p)
    p = cmd('comment', '留言'); p.add_argument('text'); p.add_argument('--key')
    p = cmd('call', '调用类型自定义方法'); p.add_argument('method'); p.add_argument('--input', default='{}'); common(p)
    p = cmd('focus', '今日关注名单（不带编号就列出）', ref=False)
    p.add_argument('refs', nargs='*'); p.add_argument('--remove', action='store_true')
    cmd('types', '有哪些事项类型', ref=False)
    p = cmd('type-check', '检查类型定义文件和现有事项', ref=False); p.add_argument('file', nargs='?')
    p = cmd('group', '归类：list / add <id> <名字>', ref=False)
    p.add_argument('op', choices=['list', 'add']); p.add_argument('id', nargs='?'); p.add_argument('title', nargs='?')
    p.add_argument('--parent', default=''); p.add_argument('--project', action='append', default=[])
    p = cmd('demo', '生成演示数据（只用于单独的数据目录）', ref=False)
    p.add_argument('--force', action='store_true')


def current_actor(conn):
    """(actor, 会话行)。机主 = 不在麻薯会话里。"""
    S = host.studio
    c = S.env_camera(conn)
    if not c:
        return store.OWNER, None
    if c['role'] == 'assistant':
        return store.MANAGER, c
    if c['role'] == 'worker':
        return c['seq_key'].replace('item:', 'worker:'), c
    if c['role'] == 'crew':
        return f'crew:{c["film_id"]}/{c["seq_key"]}', c
    b = bots.of_camera(conn, c)
    if not b and c['role'] == 'producer':
        bots.sync_project_bots(conn)
        b = bots.of_camera(conn, c)
    if not b:
        store.fail('rule', '认不出当前会话属于哪个 bot（mashu hub bot list）')
    return b['id'], c


def require_owner(actor):
    S = host.studio
    if actor != store.OWNER or S.agent_depth() > 0:
        store.fail('rule', '这一步只能机主本人做（网页上点，或在自己的终端里运行）')


def check_scope(conn, actor, c, item):
    """写权限：麻薯和机主不限；bot 只动自己名下的（或没人认领的）；worker / 执行者只动自己那件。"""
    if actor in (store.OWNER, store.MANAGER):
        return
    if actor.startswith('worker:'):
        if actor != f'worker:{item["num"]}':
            store.fail('rule', f'你是 {actor.split(":")[1]} 号事项的 worker，不能改 #{item["num"]}')
        runtime.check_current_worker(conn, c, item)
    elif actor.startswith('crew:'):
        if (item['film_id'], item['seq_key']) != (c['film_id'], c['seq_key']):
            store.fail('rule', '执行者只能更新关联自己功能的事项')
    elif item['bot_id'] not in ('', actor):
        store.fail('rule', f'事项 #{item["num"]} 归别的 bot 管；要转交找麻薯')


def _values(args):
    S = host.studio
    out = {}
    if getattr(args, 'fields', None):
        out.update(json.loads(S.read_text_arg(args.fields, what='字段')))
    for pair in getattr(args, 'field', []) or []:
        name, sep, value = pair.partition('=')
        if not sep:
            store.fail('invalid', f'--field 写成 名=值：{pair}')
        try:
            out[name] = json.loads(value)
        except ValueError:
            out[name] = value
    return out


def line(conn, card):
    bot = card['bot']['name']
    flag = '●' if card.get('unseen') else ' '
    out = f'{flag}#{card["num"]} [{store.STATUS_LABEL[card["status"]]}] {card["title"]}'
    if card.get('headline'):
        out += f' — {card["headline"]}'
    out += f'（{bot}）'
    if card.get('progress'):
        out += f' {card["progress"]["done"]}/{card["progress"]["total"]}'
    return out


def _show(conn, item, full, with_events):
    d = api.detail(conn, item['id'])
    lines = [line(conn, d), f'类型：{d["type_label"]}　版本：{d["version"]}', f'怎样算完成：{d["done_means"] or "（没写）"}']
    if d.get('ask'):
        a = d['ask']
        lines.append(f'等机主：{a["question"]}' + (f'　选项：{" | ".join(a["options"])}（推荐 {a["recommended"]}）' if a['options'] else ''))
    if d.get('waiting_for'):
        lines.append(f'在等：{d["waiting_for"]}　唤醒：{json.dumps(d["wake"], ensure_ascii=False)}')
    if full:
        if d['fields']:
            lines.append('字段：' + json.dumps(d['fields'], ensure_ascii=False))
        for a in d['assets']:
            lines.append(f'附件：{a["name"]} {a["url"]}')
        for w in d['workers']:
            lines.append(f'worker：{w["id"]} {w["state"]} {w["model"]} {w.get("reason") or ""}')
        definition = types.fallback(d['type'])
        for name, text in (definition.get('prompts') or {}).items():
            lines.append(f'做法（{name}）：{text}')
    if with_events:
        for e in reversed(api.events_page(conn, item['id'], limit=50)['events']):
            lines.append(f'  {e["at"][5:16]} {e["actor_name"]}：{e["text"]}')
    elif not full:
        lines.append(f'（--full 看字段和附件，--events 看时间线）')
    return d, '\n'.join(lines)


def run(args):
    S = host.studio
    try:
        _run(args)
    except store.ItemError as exc:
        codes = dict(not_found=S.EXIT_NOT_FOUND, version_conflict=S.EXIT_CONFLICT, idempotency_conflict=S.EXIT_CONFLICT,
                     already_closed=S.EXIT_CONFLICT, rule=S.EXIT_RULE, invalid=S.EXIT_USAGE)
        S.fail(exc.code, exc.message, exit_code=codes.get(exc.code, S.EXIT_ERR), data=exc.data or None)
    except types.TypeError_ as exc:
        S.fail('invalid', str(exc), exit_code=S.EXIT_USAGE)


def _out(args, payload, text):
    host.studio.out_ok(payload, text, as_json=bool(getattr(args, 'item_json', False) or getattr(args, 'json', False)))


def _run(args):
    S = host.studio
    conn = S.db()
    action = args.item_action
    actor, c = current_actor(conn)

    if action == 'types':
        good, bad = types.load()
        rows_ = [dict(type=t, label=d['label'], fields=list(d.get('fields', {})), methods=list(d.get('methods') or {}),
                      description=d.get('description', '')) for t, d in sorted(good.items())]
        text = '\n'.join(f'{r["type"]}  {r["label"]}：{r["description"]}' for r in rows_)
        if bad:
            text += '\n' + '\n'.join(f'定义有问题：{p}：{"；".join(x)}' for p, x in bad)
        return _out(args, dict(types=rows_, broken=bad), text)
    if action == 'type-check':
        return _type_check(conn, args)
    if action == 'group':
        if args.op == 'add':
            if actor not in (store.OWNER, store.MANAGER):
                store.fail('rule', '归类由机主定（麻薯按机主的话代设）')
            if not args.id or not args.title:
                store.fail('invalid', '写 mashu item group add <id> <名字> [--parent 父]')
            g = store.add_group(args.id, args.title, args.parent, args.project)
            return _out(args, dict(group=g), f'归类 {g["id"]}（{g["title"]}）已保存')
        gs = store.groups()
        return _out(args, dict(groups=gs), '\n'.join(f'{g["id"]}  {g["title"]}' for g in gs))
    if action == 'demo':
        res = demo.generate(conn, force=args.force)
        return _out(args, res, f'演示数据已生成：{res["items"]} 个事项，bot {", ".join(res["bots"])}')

    sync.reconcile(conn)
    cards = api.Cards(conn)
    if action == 'add':
        return _add(conn, args, actor, c)
    if action == 'list':
        bot = bots.require(conn, args.bot)['id'] if args.bot else None
        if not bot and actor not in (store.OWNER, store.MANAGER) and not actor.startswith(('worker:', 'crew:')):
            bot = actor
        found = store.items(conn, status=args.status, group=args.group, type_id=args.type, bot_id=bot, q=args.q,
                            include_closed=args.all)
        if actor.startswith('worker:'):
            found = [i for i in found if f'worker:{i["num"]}' == actor]
        shown = [cards.card(i) for i in found[:max(1, args.limit)]]
        text = '\n'.join(line(conn, x) for x in shown) or '没有事项'
        if len(found) > len(shown):
            text += f'\n（还有 {len(found) - len(shown)} 件，--limit 加大或用 --status / --group 缩小范围）'
        return _out(args, dict(items=shown, more=len(found) - len(shown)), text)
    if action == 'focus':
        if not args.refs:
            shown = [cards.card(i) for i in api.focused(conn)]
            return _out(args, dict(items=shown), '\n'.join(line(conn, x) for x in shown) or '今日关注是空的')
        done = [store.focus(conn, ref, not args.remove, actor=actor)['num'] for ref in args.refs]
        return _out(args, dict(items=done), ('移出' if args.remove else '加入') + '今日关注：' + ' '.join(f'#{n}' for n in done))

    item = store.get(conn, args.ref)
    if action == 'show':
        d, text = _show(conn, item, args.full, args.events)
        if not (args.full or args.events):
            d = {k: d[k] for k in ('id', 'num', 'title', 'type', 'status', 'headline', 'bot', 'version', 'done_means') if k in d} \
                | ({'ask': d['ask']} if d.get('ask') else {})
        return _out(args, d, text)

    check_scope(conn, actor, c, item)
    key = getattr(args, 'key', None)
    version = getattr(args, 'version', None)
    if action == 'update':
        bot = bots.require(conn, args.bot)['id'] if args.bot else None
        if bot and actor not in (store.OWNER, store.MANAGER) and bot != actor:
            store.fail('rule', '转给别的 bot 由麻薯来做')
        fields = _values(args)
        out = store.update(conn, item['id'], actor=actor, title=args.title, headline=args.headline, group=args.group,
                           bot_id=bot, project=args.project, fields=fields or None, done_means=args.done_means,
                           status=args.status, progress_note=args.note, version=version, key=key)
        if bot and bot != item['bot_id'] and bot != actor:
            bus.send(conn, actor, bot, 'handoff', _handoff_text(out, ''), item=out, key=f'assign:{out["id"]}:{out["version"]}')
    elif action == 'ask':
        options = [o.strip() for o in (args.options or '').split('|') if o.strip()]
        out = store.ask(conn, item['id'], args.question, actor=actor, options=options, recommended=args.recommend or '',
                        kind=args.kind, reply_to=actor if actor != store.OWNER else '', headline=args.headline,
                        version=version, key=key)
        runtime.on_ask(conn, out, actor, c)
    elif action == 'answer':
        require_owner(actor)
        out = service.answer(conn, item, args.text, key=key, trusted=True)
    elif action == 'deliver':
        out = store.deliver(conn, item['id'], args.summary, actor=actor, reply_to=actor if actor != store.OWNER else '',
                            headline=args.headline, files=[_local_file(f) for f in args.file], links=args.link,
                            version=version, key=key)
        runtime.on_deliver(conn, out, actor, c, args.summary)
    elif action == 'accept':
        require_owner(actor)
        out = service.accept(conn, item, comment=args.comment, key=key)
    elif action == 'return':
        require_owner(actor)
        out = service.send_back(conn, item, args.comment, key=key)
    elif action == 'wait':
        wake = dict(type='time', at=args.wake_at) if args.wake_at else \
            dict(type='item', id=args.wake_item) if args.wake_item else dict(type='external', note=args.wake_note)
        out = store.wait(conn, item['id'], args.waiting_for, wake, actor=actor, version=version, key=key)
        runtime.on_wait(conn, out, actor, c)
    elif action == 'wake':
        out = runtime.wake(conn, item, args.note or '等的事到了', actor=actor, key=key)
    elif action in ('done', 'cancel'):
        out = store.close(conn, item['id'], 'done' if action == 'done' else 'canceled', actor=actor, comment=args.comment,
                          version=version, key=key)
        runtime.item_closed(conn, out)
    elif action == 'comment':
        if actor == store.OWNER and S.agent_depth() == 0:
            out = service.comment(conn, item, args.text, key=key)
        else:
            out = store.note(conn, item['id'], args.text, actor=actor, key=key)
    elif action == 'call':
        out = store.call(conn, item['id'], args.method, json.loads(args.input), actor=actor, version=version, key=key)
    else:
        store.fail('invalid', f'不认识的动作 {action}')
    card = api.Cards(conn).card(out)
    _out(args, dict(item=card, version=out['version']), f'{line(conn, card)}（版本 {out["version"]}）')


def _local_file(path):
    p = Path(path).expanduser()
    if not p.is_absolute():
        p = Path.cwd() / p
    return p


def _handoff_text(item, brief):
    return (brief.strip() + '\n' if brief.strip() else '') + f'怎样算做完：{item["done_means"] or "做完给机主看并通过"}\n' \
        f'先看 mashu item show {item["num"]} --full；要动手的活用 mashu hub dispatch {item["num"]} --brief "…" 派 worker。'


def _add(conn, args, actor, c):
    S = host.studio
    if actor.startswith(('worker:', 'crew:')):
        store.fail('rule', '新事项由麻薯或 bot 建；发现了要办的事告诉派你的人')
    bot = None
    if args.bot:
        bot = bots.get(conn, args.bot)
        if not bot:
            bots.sync_project_bots(conn)
            bot = bots.require(conn, args.bot)
    bot_id = bot['id'] if bot else (actor if actor not in (store.OWNER, store.MANAGER) else '')
    project = args.project or (bot['projects'][0] if bot and len(bot['projects']) == 1 else '')
    if project and not S.film(conn, project):
        store.fail('not_found', f'没有项目 {project}')
    film = seq = None
    if args.feature:
        f, s = S.resolve_ref(conn, args.feature)
        film, seq, project = f['id'], s['key'], f['id']
    item = store.create(conn, title=args.title, actor=actor, type_id=args.type, headline=args.headline,
                        group=args.group or (store.group_of_project(project) if project else ''), bot_id=bot_id,
                        project=project, fields=_values(args), done_means=args.done_means, key=args.key,
                        film_id=film, seq_key=seq, status='working' if bot_id or seq else 'planned')
    if args.focus:
        item = store.focus(conn, item['id'], True, actor=actor)
    handed = False
    if bot and not args.no_handoff and bot['id'] != actor and not bot['is_manager']:
        bus.send(conn, actor, bot['id'], 'handoff', _handoff_text(item, args.brief or item['title']), item=item,
                 key=f'assign:{item["id"]}')
        handed = True
    card = api.Cards(conn).card(item)
    _out(args, dict(item=card, version=item['version'], handed_off=handed),
         f'{line(conn, card)}' + (f'\n已派给 {bot["name"]}' if handed else ''))


def _type_check(conn, args):
    S = host.studio
    if args.file:
        try:
            problems = types.check_definition(types.jsonc(Path(args.file).read_text(encoding='utf-8')))
        except (ValueError, OSError) as exc:
            problems = [f'读不了：{exc}']
        report = [dict(file=args.file, problems=problems)]
    else:
        _, bad = types.load()
        report = [dict(file=p, problems=x) for p, x in bad]
        for item in store.items(conn, include_closed=True):
            definition = types.load()[0].get(item['type'])
            try:
                if not definition:
                    raise types.TypeError_(f'类型 {item["type"]} 没有定义文件了')
                types.check_fields(definition, item['fields'])
            except types.TypeError_ as exc:
                report.append(dict(file=f'事项 #{item["num"]}', problems=[str(exc)]))
    failed = [r for r in report if r['problems']]
    text = '\n'.join(f'{r["file"]}：{"；".join(r["problems"])}' for r in failed) or '类型定义和现有事项都对得上'
    _out(args, dict(ok=not failed, report=failed), text)
    if failed:
        sys.exit(S.EXIT_ERR)
