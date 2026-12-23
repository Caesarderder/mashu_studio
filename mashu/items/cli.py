"""命令行：mashu task …（Task）和 mashu hub …（工作区、bot）。默认输出很短，全量要显式要（--full / --events / --json）。

身份：不在麻薯会话里 = 机主本人；会话里按角色限权（麻薯 / bot / worker / 执行者）。
"""
import json
import sys
from pathlib import Path

from . import api, bots, bus, db as dbm, demo, host, importers, maintain, memory, proposals, runtime, service, store, sync, types

LIST_LIMIT = 20


def add_parsers(add):
    s = add('task', aliases=['item'], help='Task：add / list / show / update / dispatch / msg / ask / deliver / wait / done / propose …')
    sub = s.add_subparsers(dest='task_action', required=True)

    def cmd(name, help_, ref=True, parent=sub):
        p = parent.add_parser(name, help=help_)
        p.add_argument('--json', action='store_true', default=False, dest='item_json')
        if ref:
            p.add_argument('ref', help='Task 编号（12 或 #12）')
        return p

    def common(p):
        p.add_argument('--key', help='幂等键：同一个键重复提交只生效一次')
        p.add_argument('--version', type=int, help='你看到的版本号；对不上就报冲突')

    def fields(p):
        p.add_argument('--field', action='append', default=[], metavar='名=值', help='类型字段；值是 JSON 就按 JSON 解析，可重复')
        p.add_argument('--fields', help='类型字段的 JSON 对象（- 从标准输入读）')

    p = cmd('add', '机主列表里新增一个 Task（机主和麻薯用；bot 请用 propose）', ref=False)
    p.add_argument('--title', required=True)
    p.add_argument('--type', default=types.DEFAULT_TYPE)
    p.add_argument('--headline', default='')
    p.add_argument('--group', default='')
    p.add_argument('--bot', default='', help='负责的工作区 bot')
    p.add_argument('--project', default='')
    p.add_argument('--done-means', default='')
    p.add_argument('--feature', help='关联已有功能 <项目>/<功能编号>')
    p.add_argument('--brief', default='', help='交给 bot 时附的背景和要求')
    p.add_argument('--focus', action='store_true', help='同时放进今日关注')
    p.add_argument('--key')
    fields(p)

    p = cmd('list', '列 Task（默认只列没结束的）', ref=False)
    p.add_argument('--status'); p.add_argument('--group'); p.add_argument('--type'); p.add_argument('--bot')
    p.add_argument('--q'); p.add_argument('--all', action='store_true', help='含已完成 / 已取消')
    p.add_argument('--records', action='store_true', help='全部记录（含不在机主列表里的）')
    p.add_argument('--limit', type=int, default=LIST_LIMIT)

    p = cmd('show', '看一个 Task')
    p.add_argument('--full', action='store_true', help='含字段、步骤、附件、worker')
    p.add_argument('--events', action='store_true', help='含时间线')

    p = cmd('update', '改一句现状、字段、归类、负责 / 协作 bot')
    p.add_argument('--title'); p.add_argument('--headline'); p.add_argument('--group'); p.add_argument('--bot')
    p.add_argument('--helper', action='append', help='协作 bot（可重复，整体替换）')
    p.add_argument('--project'); p.add_argument('--done-means'); p.add_argument('--status', choices=['planned', 'working'])
    p.add_argument('--note', help='记一条进展（只进时间线，不打扰任何人）')
    p.add_argument('--brief', default='', help='换负责 bot 时附的说明')
    fields(p); common(p)

    p = cmd('dispatch', '负责的 bot 派一个 worker 推进这个 Task')
    p.add_argument('--brief', required=True, help='目标、约束、怎么算做完（- 从标准输入读）')
    p.add_argument('--cli', default='', choices=['', 'claude', 'codex']); p.add_argument('--model', default='')
    p.add_argument('--effort', default=''); p.add_argument('--cwd', default=''); p.add_argument('--step', type=int)
    p.add_argument('--key')

    p = cmd('msg', '给这件 Task 上的人带话（status 不叫醒任何人）')
    p.add_argument('text')
    p.add_argument('--type', choices=bus.TYPES, default='status')
    p.add_argument('--to', default='', help='mashu / <bot> / worker:<n>；不写按层级：worker→bot，bot→最近的 worker，麻薯→负责 bot')
    p.add_argument('--key')

    p = cmd('step', '步骤清单：add "<内容>" / set <步骤号> --state doing|done')
    p.add_argument('op', choices=['add', 'set']); p.add_argument('value', help='add：步骤内容；set：步骤号')
    p.add_argument('--who'); p.add_argument('--state', choices=store.STEP_STATES); p.add_argument('--key')

    p = cmd('ask', '请人拍板：麻薯 / 机主 → 进机主「等你处理」；bot → 交给麻薯；worker → 交给 bot')
    p.add_argument('question')
    p.add_argument('--options', help='用 | 分隔')
    p.add_argument('--recommend', help='推荐项（文字或 A/B）')
    p.add_argument('--kind', choices=['decision', 'problem', 'reminder'], default='decision')
    p.add_argument('--gate', help='危险操作审批（prod / irreversible），批准后限时有效')
    p.add_argument('--why', help='为什么推荐这个（一句话，给机主看）')
    p.add_argument('--headline'); common(p)

    p = cmd('answer', '机主回答当前问题'); p.add_argument('text'); p.add_argument('--key')

    p = cmd('deliver', '交付成品：worker → 交给 bot 核对；bot / 麻薯 → 交机主验收')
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
    g.add_argument('--wake-item', help='那个 Task 结束时叫醒')
    g.add_argument('--wake-note', help='外部事件：写清谁、什么时候会 mashu task wake')
    common(p)

    p = cmd('wake', '外部事件到了，叫醒等待中的 Task'); p.add_argument('note', nargs='?', default=''); p.add_argument('--key')
    p = cmd('done', '结束 Task'); p.add_argument('comment', nargs='?', default=''); common(p)
    p = cmd('cancel', '取消 Task'); p.add_argument('comment'); common(p)
    p = cmd('comment', '留言'); p.add_argument('text'); p.add_argument('--key')
    p = cmd('call', '调用类型自定义方法'); p.add_argument('method'); p.add_argument('--input', default='{}'); common(p)
    for name, help_ in (('hold', '先放着：不推进、不花 token'), ('resume', '重新拿起来'),
                        ('keep', '从全部记录挑进机主列表'), ('unlist', '移出机主列表')):
        p = cmd(name, help_); p.add_argument('--key')
    p = cmd('order', '按给的顺序手动排序', ref=False); p.add_argument('refs', nargs='+')
    p = cmd('focus', '今日关注名单（不带编号就列出）', ref=False)
    p.add_argument('refs', nargs='*'); p.add_argument('--remove', action='store_true')
    p = cmd('propose', 'bot / worker 提议新 Task（机主同意才进列表）', ref=False)
    p.add_argument('title'); p.add_argument('--why', required=True); p.add_argument('--type', default=types.DEFAULT_TYPE)
    p.add_argument('--group', default='')
    p = cmd('proposal', '提议：list / ask <编号> / drop <编号>', ref=False)
    p.add_argument('op', choices=['list', 'ask', 'drop']); p.add_argument('pid', nargs='?', type=int)
    p.add_argument('--title'); p.add_argument('--why'); p.add_argument('--merge', type=int, action='append', default=[])
    cmd('types', '有哪些 Task 类型', ref=False)
    p = cmd('type-check', '检查类型定义文件和现有 Task', ref=False); p.add_argument('file', nargs='?')
    p = cmd('group', '归类：list / add <id> <名字>', ref=False)
    p.add_argument('op', choices=['list', 'add']); p.add_argument('id', nargs='?'); p.add_argument('title', nargs='?')
    p.add_argument('--parent', default=''); p.add_argument('--project', action='append', default=[])
    p = cmd('demo', '生成演示数据（只用于单独的数据目录）', ref=False)
    p.add_argument('--force', action='store_true')

    h = add('hub', help='工作区和 bot：tree / bots / bot add|set|show|propose|archive / workspace / msg / migrate')
    hs = h.add_subparsers(dest='hub_action', required=True)
    cmd('tree', '工作区 → bot → worker', ref=False, parent=hs)
    cmd('bots', '所有 bot 的一行摘要', ref=False, parent=hs)
    p = cmd('bot', 'add <名字> / set <bot> / show <bot> / propose <名字> / archive <bot>', ref=False, parent=hs)
    p.add_argument('op', choices=['add', 'set', 'show', 'propose', 'archive', 'chat']); p.add_argument('name')
    p.add_argument('--title', help='chat：新聊天的标题')
    p.add_argument('--workspace'); p.add_argument('--purpose'); p.add_argument('--cli'); p.add_argument('--model')
    p.add_argument('--effort'); p.add_argument('--rename')
    p = cmd('workspace', 'list / add <id> <名字>（不带代码目录的工作区）/ release <id>（放开派工）/ protect <id>（暂不派工）',
            ref=False, parent=hs)
    p.add_argument('op', choices=['list', 'add', 'release', 'protect']); p.add_argument('id', nargs='?'); p.add_argument('title', nargs='?')
    p.add_argument('--group', default='')
    p.add_argument('--quote', default='', help='release / protect：麻薯代做时要带机主这一轮的原话')
    p.add_argument('--dir', action='append', default=[], help='protect：这些目录里的文件也不改、worker 不进（可重复）')
    p = cmd('msg', '麻薯和 bot 之间带话', ref=False, parent=hs)
    p.add_argument('to'); p.add_argument('text'); p.add_argument('--type', choices=bus.TYPES, default='status')
    p.add_argument('--item'); p.add_argument('--key')
    p = cmd('migrate', '把项目下的 bot 登记成工作区 bot（复制人格与记忆，原文件不动）', ref=False, parent=hs)
    p.add_argument('--dry-run', action='store_true')
    cmd('stop', '收掉所有 bot / worker 会话（回退到旧版本前用）', ref=False, parent=hs)

    p = cmd('maintain', '自动维护：status / enable-all / disable / run / check / brief / undo <记录号>', ref=False, parent=hs)
    p.add_argument('op', choices=['status', 'enable-all', 'disable', 'run', 'check', 'brief', 'undo'])
    p.add_argument('run', nargs='?', help='undo：整理记录号')
    p.add_argument('--bot', default='', help='run：只整理这一个')
    p = cmd('memory', '记忆：add / replace / forget / list / undo（听到机主的偏好、规矩就当场记）', ref=False, parent=hs)
    p.add_argument('op', choices=['add', 'replace', 'forget', 'list', 'undo'])
    p.add_argument('text', nargs='?', help='add：内容；forget：要忘掉的条目里的几个字；undo：改动编号（不写 = 最近一次）')
    p.add_argument('--old', help='replace：旧条目里的几个字'); p.add_argument('--new', help='replace：新内容')
    p.add_argument('--topic', default='', help='记到 memory/<主题>.md'); p.add_argument('--quote', default='', help='依据的原话')
    p.add_argument('--shared', action='store_true', help='所有 bot 共用的机主偏好（只有麻薯和机主能改）')
    p.add_argument('--bot', default='', help='机主在终端里指定哪个 bot')
    p = cmd('soul', 'Soul：show / edit / undo / propose', ref=False, parent=hs)
    p.add_argument('op', choices=['show', 'edit', 'undo', 'propose'])
    p.add_argument('text', nargs='?', help='undo：改动编号；propose：建议怎么改')
    p.add_argument('--old'); p.add_argument('--new'); p.add_argument('--add')
    p.add_argument('--section', choices=['职责', '经验'], default='经验')
    p.add_argument('--quote', default='', help='机主这一轮的原话（agent 改 Soul 必填）')
    p.add_argument('--bot', default='')


def add_import_parser(add):
    s = add('import', help='从 Orca / Task Workbench / 旧功能线一次性导入（默认只预演，--apply 才写）')
    s.add_argument('source', choices=['orca', 'workbench', 'features'])
    s.add_argument('--apply', action='store_true', help='真正写入；重复执行不会重复')
    s.add_argument('--root', help='orca：bot 目录（默认 ~/.orca/bots）')
    s.add_argument('--bot', action='append', default=[], help='orca：只导这个 bot（可重复）')
    s.add_argument('--map', action='append', default=[], metavar='BOT=工作区', help='orca：指定某个 bot 放哪个工作区（manager = 并进麻薯）')
    s.add_argument('--items-json', help='orca：用这个 JSON 文件当事项来源，不调用 orca 命令')
    s.add_argument('--no-items', action='store_true', help='orca：只导 bot 的 Soul、记忆和技能')
    s.add_argument('--db', help='workbench：库文件（默认 ~/.mashu-workbench/tasks.sqlite）')
    s.add_argument('--out', help='把完整清单写到这个文件')


def run_import(args):
    _wrap(args, _run_import)


def _run_import(args):
    S = host.studio
    conn = S.db()
    actor, _ = current_actor(conn)
    require_owner(actor)
    if args.source == 'orca':
        overrides = {}
        for pair in args.map:
            name, sep, target = pair.partition('=')
            if not sep or not target:
                store.fail('invalid', f'--map 写成 BOT=工作区：{pair}')
            overrides[name] = target
        result = importers.run_orca(conn, root=args.root, only=args.bot, apply=args.apply, overrides=overrides,
                                    items_file=args.items_json, with_items=not args.no_items)
    elif args.source == 'features':
        result = importers.run_features(conn, apply=args.apply)
    else:
        result = importers.run_workbench(conn, path=args.db, apply=args.apply)
    text = importers.report(result)
    if args.out:
        Path(args.out).write_text(text + '\n', encoding='utf-8')
        text = '\n'.join(l for l in text.split('\n') if not l.startswith('    ')) + f'\n完整清单：{args.out}'
    S.out_ok(importers.summary(result), text, as_json=args.json)


def current_actor(conn):
    """(actor, 会话行)。机主 = 不在麻薯会话里。"""
    S = host.studio
    c = S.env_camera(conn)
    if not c:
        return store.OWNER, None
    if c['role'] == 'assistant':
        return store.MANAGER, c
    if c['role'] == 'worker':
        return f'worker:{runtime.num_of(c)}', c
    if c['role'] == 'crew':
        return f'crew:{c["film_id"]}/{c["seq_key"]}', c
    b = bots.of_camera(conn, c)
    if not b and c['role'] == 'producer':
        bots.sync_project_bots(conn)
        b = bots.of_camera(conn, c)
    if not b:
        store.fail('rule', '认不出当前会话属于哪个 bot（mashu hub bots）')
    return b['id'], c


def _is_bot(actor):
    return actor not in (store.OWNER, store.MANAGER) and not actor.startswith(('worker:', 'crew:'))


def require_owner(actor):
    if actor != store.OWNER or host.studio.agent_depth() > 0:
        store.fail('rule', '这一步只能机主本人做（网页上点，或在自己的终端里运行）')


def require_list_keeper(actor):
    if actor not in (store.OWNER, store.MANAGER):
        store.fail('rule', '这是机主的决定（麻薯按机主的话代办）')


def check_scope(conn, actor, c, item):
    """写权限：麻薯和机主不限；bot 只动自己负责或协作的；worker / 执行者只动自己那件。"""
    if actor in (store.OWNER, store.MANAGER):
        return
    if actor.startswith('worker:'):
        runtime.current(conn, c, item)
    elif actor.startswith('crew:'):
        if (item['film_id'], item['seq_key']) != (c['film_id'], c['seq_key']):
            store.fail('rule', '执行者只能更新关联自己功能的 Task')
    elif actor != item['bot_id'] and actor not in item['helpers']:
        store.fail('rule', f'#{item["num"]} 不归你负责，也没让你协作；要接手找麻薯')


def _values(args):
    out = {}
    if getattr(args, 'fields', None):
        out.update(json.loads(host.studio.read_text_arg(args.fields, label='字段')))
    for pair in getattr(args, 'field', []) or []:
        name, sep, value = pair.partition('=')
        if not sep:
            store.fail('invalid', f'--field 写成 名=值：{pair}')
        try:
            out[name] = json.loads(value)
        except ValueError:
            out[name] = value
    return out


def line(card):
    flag = '●' if card.get('unseen') else ' '
    status = '先放着' if card.get('held') else store.STATUS_LABEL[card['status']]
    out = f'{flag}#{card["num"]} [{status}] {card["title"]}'
    if card.get('headline'):
        out += f' — {card["headline"]}'
    out += f'（{card["bot"]["name"]}）'
    if card.get('progress'):
        out += f' {card["progress"]["done"]}/{card["progress"]["total"]}'
    return out


def _show(conn, item, full, with_events):
    d = api.detail(conn, item['id'])
    lines = [line(d), f'类型：{d["type_label"]}　版本：{d["version"]}', f'怎样算完成：{d["done_means"] or "（没写）"}']
    if d.get('ask'):
        a = d['ask']
        labels = ' | '.join(o['label'] for o in a['options'])
        lines.append(f'等机主：{a["question"]}' + (f'　选项：{labels}（推荐 {a["recommended"]}）' if labels else ''))
    if d.get('waiting_for'):
        lines.append(f'在等：{d["waiting_for"]}　唤醒：{json.dumps(d["wake"], ensure_ascii=False)}')
    if full:
        if d['fields']:
            lines.append('字段：' + json.dumps(d['fields'], ensure_ascii=False))
        for s in d['steps']:
            lines.append(f'步骤 {s["id"]} [{s["state"]}] {s["title"]}' + (f'（{s["who"]}）' if s['who'] else ''))
        for a in d['assets']:
            lines.append(f'附件：{a["name"]} {a["url"]}')
        for w in d['workers']:
            lines.append(f'worker {w["id"]} {w["state"]} {w["model"]} {w["note"]}')
        for name, text in (types.fallback(d['type']).get('prompts') or {}).items():
            lines.append(f'做法（{name}）：{text}')
    if with_events:
        for e in reversed(api.events_page(conn, item['id'], limit=50)['events']):
            lines.append(f'  {e["at"][5:16]} {e["actor_name"]}：{e["text"]}')
    elif not full:
        lines.append('（--full 看字段、步骤和附件，--events 看时间线）')
    return d, '\n'.join(lines)


def _wrap(args, fn):
    S = host.studio
    try:
        fn(args)
    except store.ItemError as exc:
        codes = dict(not_found=S.EXIT_NOT_FOUND, version_conflict=S.EXIT_CONFLICT, idempotency_conflict=S.EXIT_CONFLICT,
                     already_closed=S.EXIT_CONFLICT, rule=S.EXIT_RULE, invalid=S.EXIT_USAGE)
        S.fail(exc.code, exc.message, exit_code=codes.get(exc.code, S.EXIT_ERR), data=exc.data or None)
    except types.TypeError_ as exc:
        S.fail('invalid', str(exc), exit_code=S.EXIT_USAGE)


def run(args):
    _wrap(args, _run)


def run_hub(args):
    _wrap(args, _run_hub)


def _out(args, payload, text):
    host.studio.out_ok(payload, text, as_json=bool(getattr(args, 'item_json', False) or getattr(args, 'json', False)))


def _run(args):
    S = host.studio
    conn = S.db()
    action = args.task_action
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
            require_list_keeper(actor)
            if not args.id or not args.title:
                store.fail('invalid', '写 mashu task group add <id> <名字> [--parent 父]')
            g = store.add_group(args.id, args.title, args.parent, args.project)
            return _out(args, dict(group=g), f'归类 {g["id"]}（{g["title"]}）已保存')
        gs = store.groups()
        return _out(args, dict(groups=gs), '\n'.join(f'{g["id"]}  {g["title"]}' for g in gs))
    if action == 'demo':
        res = demo.generate(conn, force=args.force)
        return _out(args, res, f'演示数据已生成：{res["items"]} 个 Task，bot {", ".join(res["bots"])}')

    sync.reconcile(conn)
    if action == 'add':
        return _add(conn, args, actor)
    if action == 'list':
        return _list(conn, args, actor, c)
    if action == 'propose':
        who = runtime.of_camera(conn, c)['bot_id'] if actor.startswith('worker:') else actor
        if who == store.OWNER or who.startswith('crew:'):
            store.fail('rule', '提议是给 bot 和 worker 用的；机主直接 mashu task add')
        p = proposals.propose(conn, who, args.title, why=args.why, type_id=args.type, group=args.group)
        return _out(args, dict(proposal=p), f'已提议（{p["id"]} 号），机主同意才进列表')
    if action == 'proposal':
        if args.op == 'list':
            found = api.proposal_list(conn)['proposals']
            return _out(args, dict(proposals=found), '\n'.join(
                f'{p["id"]} [{p["status"]}] {p["title"]} — {p["why"]}（{p["bot"]["name"]}）' for p in found) or '没有待处理的提议')
        require_list_keeper(actor)
        if not args.pid:
            store.fail('invalid', '写提议编号')
        p = proposals.ask_owner(conn, args.pid, title=args.title, why=args.why, merge=args.merge, actor=actor) if args.op == 'ask' \
            else proposals.drop(conn, args.pid, actor=actor)
        return _out(args, dict(proposal=p), f'提议 {p["id"]}：' + ('已问机主' if args.op == 'ask' else '已丢掉'))
    if action == 'order':
        require_list_keeper(actor)
        store.reorder(conn, args.refs, actor=actor)
        return _out(args, dict(ok=True), '顺序已改')
    if action == 'focus':
        if not args.refs:
            cards = api.Cards(conn)
            shown = [cards.card(i) for i in api.focused(conn)]
            return _out(args, dict(items=shown), '\n'.join(line(x) for x in shown) or '今日关注是空的')
        done = [store.focus(conn, ref, not args.remove, actor=actor)['num'] for ref in args.refs]
        return _out(args, dict(items=done), ('移出' if args.remove else '加入') + '今日关注：' + ' '.join(f'#{n}' for n in done))

    item = store.get(conn, args.ref)
    if action == 'show':
        d, text = _show(conn, item, args.full, args.events)
        if not (args.full or args.events):
            d = {k: d[k] for k in ('id', 'num', 'title', 'type', 'status', 'headline', 'bot', 'version', 'done_means', 'ask') if k in d}
        return _out(args, d, text)
    out = _act(conn, args, action, actor, c, item)
    card = api.Cards(conn).card(out)
    _out(args, dict(item=card, version=out['version']), f'{line(card)}（版本 {out["version"]}）')


def _act(conn, args, action, actor, c, item):
    """作用在一个 Task 上的动作，返回写后的 Task。"""
    S = host.studio
    key = getattr(args, 'key', None)
    version = getattr(args, 'version', None)
    if action in ('hold', 'resume', 'keep', 'unlist'):
        require_list_keeper(actor)
        if action in ('hold', 'resume'):
            return service.hold(conn, item, action == 'hold', actor=actor, key=key)
        return service.keep(conn, item, action == 'keep', actor=actor, key=key)
    if action == 'answer':
        require_owner(actor)
        return service.answer(conn, item, args.text, key=key, trusted=True)
    if action == 'accept':
        require_owner(actor)
        return service.accept(conn, item, comment=args.comment, key=key)
    if action == 'return':
        require_owner(actor)
        return service.send_back(conn, item, args.comment, key=key)
    if action == 'msg':
        return _msg(conn, args, actor, c, item)
    if action == 'dispatch':
        if actor.startswith(('worker:', 'crew:')):
            store.fail('rule', 'worker 不能再派 worker')
        _, out = runtime.dispatch(conn, item['id'], S.read_text_arg(args.brief, label='派工说明'), actor=actor, cli=args.cli,
                                  model=args.model, effort=args.effort, cwd_dir=args.cwd, step=args.step, key=key)
        return out

    check_scope(conn, actor, c, item)
    if action == 'update':
        bot = bots.require(conn, args.bot)['id'] if args.bot else None
        if bot == store.MANAGER:
            bot = ''
        if bot is not None and actor not in (store.OWNER, store.MANAGER) and bot != actor:
            store.fail('rule', '换负责的 bot 由麻薯或机主来做')
        helpers = [bots.require(conn, h)['id'] for h in args.helper] if args.helper else None
        if actor.startswith(('worker:', 'crew:')) and any(
                v is not None for v in (args.title, args.group, bot, args.project, args.done_means, args.status, helpers)):
            store.fail('rule', 'worker 只更新进展（--note / --headline / 类型字段）')
        out = store.update(conn, item['id'], actor=actor, title=args.title, headline=args.headline, group=args.group,
                           bot_id=bot, project=args.project, fields=_values(args) or None, done_means=args.done_means,
                           status=args.status, progress_note=args.note, helpers=helpers, version=version, key=key)
        if actor.startswith('worker:') and (args.note or args.headline):
            runtime.set_note(conn, c, args.note or args.headline)
        if bot and bot != item['bot_id'] and bot != actor:
            runtime.announce(conn, out, actor, args.brief)
        return out
    if action == 'step':
        if args.op == 'add':
            return store.add_step(conn, item['id'], args.value, actor=actor, who=args.who or '', state=args.state or 'todo', key=key)
        return store.set_step(conn, item['id'], args.value, actor=actor, state=args.state, who=args.who, key=key)
    if action == 'ask':
        options = [o.strip() for o in (args.options or '').split('|') if o.strip()]
        if args.gate:
            options, args.recommend = ['批准', '驳回'], '批准'
            meta = dict(effect='gate', gate=args.gate, worker=runtime.num_of(c) if actor.startswith('worker:') else None)
            out = store.ask(conn, item['id'], args.question, actor=actor, options=options, recommended='批准', meta=meta,
                            headline=args.headline, version=version, key=key)
            if actor.startswith('worker:'):
                runtime._set(conn, runtime.num_of(c), 'asked', note='在等机主审批')
            return out
        if actor.startswith('worker:'):
            text = args.question + (f'　选项：{" | ".join(options)}（建议 {args.recommend}）' if options else '')
            return runtime.ask_bot(conn, c, item, text)
        if _is_bot(actor):
            return runtime.ask_manager(conn, actor, item, args.question, options, args.recommend or '')
        reply_to = ''
        if actor == store.MANAGER:
            asked = runtime.of_item(conn, item['id'], ('asked',))
            reply_to = bus.asking_bot(conn, item['id']) or (f'worker:{asked[-1]["n"]}' if asked else store.MANAGER)
        return store.ask(conn, item['id'], args.question, actor=actor, options=options, recommended=args.recommend or '',
                         kind=args.kind, reply_to=reply_to, headline=args.headline, version=version, key=key,
                         meta=dict(why=store.clip(args.why, 200)) if args.why else None)
    if action == 'deliver':
        files = [_local_file(f) for f in args.file]
        if actor.startswith('worker:'):
            return runtime.report(conn, c, item, args.summary, files=files, links=args.link, key=key)
        reply_to = actor if _is_bot(actor) else runtime.reply_to_for_delivery(conn, item)
        out = store.deliver(conn, item['id'], args.summary, actor=actor, reply_to=reply_to, headline=args.headline, files=files,
                            links=args.link, version=version, key=key)
        runtime.on_delivered(conn, out, actor)
        return out
    if action == 'wait':
        wake = dict(type='time', at=args.wake_at) if args.wake_at else \
            dict(type='item', id=args.wake_item) if args.wake_item else dict(type='external', note=args.wake_note)
        out = store.wait(conn, item['id'], args.waiting_for, wake, actor=actor, version=version, key=key)
        if actor.startswith('worker:'):
            runtime.on_wait(conn, c, out)
        return out
    if action == 'wake':
        return runtime.wake(conn, item, args.note or '等的事到了', actor=actor, key=key)
    if action in ('done', 'cancel'):
        out = store.close(conn, item['id'], 'done' if action == 'done' else 'canceled', actor=actor, comment=args.comment,
                          version=version, key=key)
        runtime.item_closed(conn, out)
        return out
    if action == 'comment':
        if actor == store.OWNER and S.agent_depth() == 0:
            return service.comment(conn, item, args.text, key=key)
        return store.note(conn, item['id'], args.text, actor=actor, key=key)
    if action == 'call':
        return store.call(conn, item['id'], args.method, json.loads(args.input), actor=actor, version=version, key=key)
    store.fail('invalid', f'不认识的动作 {action}')


def _msg(conn, args, actor, c, item):
    """按层级默认收件人；worker 只能发给派它的 bot。"""
    text = host.studio.read_text_arg(args.text, label='内容')
    to = args.to
    if actor.startswith('worker:'):
        w = runtime.current(conn, c, item)
        if to and bus.resolve(conn, to)['id'] != w['bot_id']:
            store.fail('rule', 'worker 只向派它的 bot 汇报')
        if args.type == 'question':
            return runtime.ask_bot(conn, c, item, text)
        if args.type == 'status':
            runtime.set_note(conn, c, text)
        bus.send(conn, actor, w['bot_id'], args.type, text, item=item, key=args.key)
        return store.get(conn, item['id'])
    check_scope(conn, actor, c, item)
    if not to and actor == store.MANAGER:
        if not item['bot_id']:
            store.fail('rule', f'#{item["num"]} 还没有负责的 bot（--to 指定）')
        to = item['bot_id']
    if to and not to.startswith('worker:'):
        if actor == store.MANAGER or _is_bot(actor):
            bus.send(conn, actor, to, args.type, text, item=item, key=args.key)
            return store.get(conn, item['id'])
        store.fail('rule', '机主在网页上直接和 bot 聊')
    if actor == store.MANAGER and to.startswith('worker:'):
        store.fail('rule', '麻薯不直接指挥 worker，发给负责它的 bot')
    n = int(to.split(':', 1)[1]) if to else None
    runtime.message_worker(conn, actor, item, args.type, text, n=n, key=args.key)
    return store.get(conn, item['id'])


def _list(conn, args, actor, c):
    bot = bots.require(conn, args.bot)['id'] if args.bot else (actor if _is_bot(actor) else None)
    found = store.items(conn, status=args.status, group=args.group, type_id=args.type, bot_id=bot, q=args.q,
                        include_closed=args.all)
    if actor.startswith('worker:'):
        mine = runtime.of_camera(conn, c)['item_id']
        found = [i for i in found if i['id'] == mine]
    elif not args.records:
        if actor in (store.OWNER, store.MANAGER):
            found = [i for i in found if i['listed'] or i['status'] == 'needs_you']
        found.sort(key=lambda i: (2 if i['held'] else 0 if i['status'] == 'needs_you' else 1, i['rank'], i['num']))
    cards = api.Cards(conn)
    shown = [cards.card(i) for i in found[:max(1, args.limit)]]
    text = '\n'.join(line(x) for x in shown) or '没有 Task'
    if len(found) > len(shown):
        text += f'\n（还有 {len(found) - len(shown)} 件，--limit 加大或用 --status / --group 缩小范围）'
    _out(args, dict(items=shown, more=len(found) - len(shown)), text)


def _local_file(path):
    p = Path(path).expanduser()
    return p if p.is_absolute() else Path.cwd() / p


def _add(conn, args, actor):
    S = host.studio
    if actor not in (store.OWNER, store.MANAGER):
        store.fail('rule', 'Task 列表由机主定：bot 和 worker 只能提议（mashu task propose "标题" --why "…"）')
    bot = None
    if args.bot:
        bot = bots.get(conn, args.bot)
        if not bot:
            bots.sync_project_bots(conn)
            bot = bots.require(conn, args.bot)
    bot_id = bot['id'] if bot and not bot['is_manager'] else ''
    ws = bots.workspace(conn, bot['workspace']) if bot_id else None
    project = args.project or (ws['film_id'] if ws and ws['film_id'] else '')
    if project and not S.film(conn, project):
        store.fail('not_found', f'没有项目 {project}')
    film = seq = None
    if args.feature:
        f, s = S.resolve_ref(conn, args.feature)
        film, seq, project = f['id'], s['key'], f['id']
    group = args.group or (ws['grp'] if ws else '') or (store.group_of_project(project) if project else '')
    item = store.create(conn, title=args.title, actor=actor, type_id=args.type, headline=args.headline, group=group,
                        bot_id=bot_id, project=project, fields=_values(args), done_means=args.done_means, key=args.key,
                        film_id=film, seq_key=seq, status='working' if bot_id or seq else 'planned')
    if args.focus:
        item = store.focus(conn, item['id'], True, actor=actor)
    runtime.announce(conn, item, actor, args.brief)
    card = api.Cards(conn).card(item)
    _out(args, dict(item=card, version=item['version']), line(card) + (f'\n已交给 {bot["name"]}' if bot_id else ''))


def _type_check(conn, args):
    S = host.studio
    if args.file:
        try:
            problems = types.check_definition(types.jsonc(Path(args.file).read_text(encoding='utf-8')))
        except (ValueError, OSError) as exc:
            problems = [f'读不了：{exc}']
        report = [dict(file=args.file, problems=problems)]
    else:
        good, bad = types.load()
        report = [dict(file=p, problems=x) for p, x in bad]
        for item in store.items(conn, include_closed=True):
            try:
                if item['type'] not in good:
                    raise types.TypeError_(f'类型 {item["type"]} 没有定义文件了')
                types.check_fields(good[item['type']], item['fields'])
            except types.TypeError_ as exc:
                report.append(dict(file=f'Task #{item["num"]}', problems=[str(exc)]))
    failed = [r for r in report if r['problems']]
    text = '\n'.join(f'{r["file"]}：{"；".join(r["problems"])}' for r in failed) or '类型定义和现有 Task 都对得上'
    _out(args, dict(ok=not failed, report=failed), text)
    if failed:
        sys.exit(S.EXIT_ERR)


def _run_hub(args):
    S = host.studio
    conn = S.db()
    actor, _ = current_actor(conn)
    action = args.hub_action
    if action == 'tree':
        t = api.tree(conn)
        lines = [f'麻薯（{t["manager"]["state"]}）']
        for ws in t['workspaces']:
            lines.append(f'  {ws["title"]} [{ws["id"]}]')
            for b in ws['bots']:
                lines.append(f'    {b["name"]} [{b["id"]}] {b["state"]} ' + ' '.join(f'{k}:{v}' for k, v in b['counts'].items()))
                lines += [f'      {w["id"]} {w["state"]} #{w["item"]["num"]} {w["note"]}' for w in b['workers'] if w['item']]
        return _out(args, t, '\n'.join(lines))
    if action == 'bots':
        found = [bots.public(conn, b) for b in bots.listing(conn)]
        return _out(args, dict(bots=found), '\n'.join(
            f'{b["id"]}  {b["name"]}（{b["workspace"] or "总管"}，{b["state"]}）{b["purpose"][:60]}' for b in found))
    if action == 'workspace':
        if args.op == 'add':
            require_owner(actor)
            ws = bots.add_workspace(conn, args.id, args.title, group=args.group)
            return _out(args, dict(workspace=ws), f'工作区 {ws["id"]}（{ws["title"]}）已建')
        if args.op in ('release', 'protect'):
            if actor != store.OWNER:
                if actor != store.MANAGER:
                    store.fail('rule', '放开或暂停派工由机主定：跟麻薯说一声')
                memory.owner_said(conn, _, args.quote)          # 没有机主原话就拒绝
            ws = bots.workspace(conn, args.id) if args.id else None
            if not ws:
                store.fail('not_found', f'没有工作区「{args.id or "（没写）"}」')
            done = bots.set_held(ws['id'], args.op == 'protect', dirs=args.dir)
            text = (f'「{ws["title"]}」已放开，可以派工了' if done else f'「{ws["title"]}」本来就没有限制') if args.op == 'release' \
                else f'「{ws["title"]}」{bots.held(ws["id"])}'
            for b in bots.listing(conn):
                if done and b['workspace'] == ws['id']:
                    bus.send(conn, 'system', b['id'], 'status', f'机主{"放开了" if args.op == "release" else "暂停了"}本工作区的派工')
            return _out(args, dict(workspace=ws['id'], held=bool(bots.held(ws['id']))), text)
        found = bots.workspaces(conn)
        return _out(args, dict(workspaces=found), '\n'.join(
            f'{w["id"]}  {w["title"]}' + ('' if w['film_id'] else '（无代码目录）')
            + (f'　{bots.held(w["id"])}' if bots.held(w['id']) else '') for w in found))
    if action == 'bot':
        return _bot(conn, args, actor)
    if action == 'maintain':
        return _maintain(conn, args, actor)
    if action in ('memory', 'soul'):
        return _memory(conn, args, actor, _)
    if action == 'msg':
        if actor.startswith(('worker:', 'crew:')):
            store.fail('rule', 'worker 用 mashu task msg 向自己的 bot 汇报')
        if actor == store.OWNER:
            store.fail('rule', '机主在网页上直接和 bot 聊')
        res = bus.send(conn, actor, args.to, args.type, S.read_text_arg(args.text, label='内容'), item=args.item, key=args.key)
        return _out(args, res, f'已发给 {res["delivered_to"]}' + ('' if res['wakes'] else '（status，不叫醒）'))
    if action == 'migrate':
        require_list_keeper(actor)
        created = bots.sync_project_bots(conn, dry=args.dry_run)
        text = '\n'.join(f'{b["id"]}  {b["name"]}（工作区 {b["workspace"]}）复制 {len(b.get("copied", []))} 个文件'
                         for b in created) or '没有要迁移的'
        return _out(args, dict(bots=created, dry_run=args.dry_run), text)
    if action == 'stop':
        require_owner(actor)
        cams = S.rows(conn, f'SELECT id FROM cameras WHERE role IN (\'bot\',\'worker\') AND state IN {S.ACTIVE}')
        for c in cams:
            S.end_camera(conn, c['id'], 'stopped', '机主收掉会话')
        conn.execute('UPDATE item_workers SET state="canceled", reason="机主收掉会话", ended_at=? '
                     'WHERE state IN ("queued","running","asked","waiting")', (dbm.now(),))
        conn.commit()
        return _out(args, dict(ended=len(cams)), f'收掉 {len(cams)} 个会话')


def _bot(conn, args, actor):
    if args.op == 'show':
        b = bots.require(conn, args.name)
        info = bots.public(conn, b)
        info['home'] = str(bots.home(b['id']))
        info['tasks'] = [f'#{i["num"]} {i["title"]}' for i in store.items(conn, bot_id=b['id'])][:10]
        return _out(args, info, '\n'.join(f'{k}：{v}' for k, v in info.items()))
    if args.op == 'propose':
        if actor != store.MANAGER:
            store.fail('rule', '新 bot 由麻薯提议、机主决定')
        ws = bots.workspace(conn, args.workspace)
        if not ws:
            store.fail('not_found', f'bot 必须属于一个工作区：没有「{args.workspace or "（没写）"}」')
        item = proposals.requests_inbox(conn)
        spec = dict(name=args.name, workspace=ws['id'], purpose=args.purpose or '')
        store.ask(conn, item['id'], store.clip(f'要不要在「{ws["title"]}」建 bot「{args.name}」？{args.purpose or ""}', store.QUESTION_MAX),
                  actor='system', options=['建', '不建'], recommended='建', meta=dict(effect='bot', spec=spec),
                  headline=store.clip('提议建 bot：' + args.name))
        return _out(args, dict(ok=True), '已问机主')
    require_owner(actor)          # 新建和改 bot 只有机主
    if args.op == 'chat':
        chat = bots.add_chat(conn, args.name, args.title)
        return _out(args, chat, f'开了一个新聊天「{chat["title"]}」：{chat["channel"]}')
    if args.op == 'add':
        b = bots.add(conn, args.name, args.workspace, purpose=args.purpose or '', cli=args.cli or '', model=args.model or '',
                     effort=args.effort or '')
    else:
        b = bots.edit(conn, args.name, name=args.rename, purpose=args.purpose, cli=args.cli, model=args.model,
                      effort=args.effort, workspace_ref=args.workspace, archived=True if args.op == 'archive' else None)
    return _out(args, dict(bot=b), f'{b["id"]}  {b["name"]}（{b["workspace"]}）' + (' 已归档' if args.op == 'archive' else ''))


def _memory_target(conn, args, actor, writing):
    """改哪个 bot 的：会话里只能是自己的；机主可以用 --bot 指定（默认麻薯）。"""
    if actor.startswith(('worker:', 'crew:')):
        if writing:
            store.fail('rule', 'worker 不能改 Soul 和记忆：值得记的写在交付里「建议记下：…」，由它的 bot 决定')
        store.fail('rule', 'worker 不读 bot 的记忆命令')
    if getattr(args, 'shared', False):
        if actor not in (store.OWNER, store.MANAGER):
            store.fail('rule', '共用的机主偏好由麻薯维护：mashu hub msg mashu --type handoff "…"')
        return memory.SHARED
    want = bots.require(conn, args.bot)['id'] if args.bot else None
    mine = store.MANAGER if actor == store.OWNER else actor
    if want and want != mine and actor != store.OWNER:
        store.fail('rule', '只能改自己的 Soul 和记忆；只和某个 bot 有关的规矩转给它记（mashu hub msg）')
    return want or mine


def _memory(conn, args, actor, c):
    S = host.studio
    if args.command == 'hub' and args.hub_action == 'soul':
        return _soul(conn, args, actor, c)
    bot_id = _memory_target(conn, args, actor, args.op != 'list')
    memory.ensure(conn, bot_id)
    source = 'owner' if actor == store.OWNER else 'chat'
    quote = args.quote
    if actor != store.OWNER and not quote:       # 没给原话就记下这一轮机主说的那条（有的话），历史里能看出依据
        rows_ = S.one(conn, 'SELECT text FROM messages WHERE channel=? AND sender="executive" AND kind="chat" ORDER BY id DESC LIMIT 1',
                      S.channel_of(c))
        quote = store.clip((rows_ or {}).get('text') or '', 200)
    kw = dict(actor=actor, source=source, quote=quote)
    mark = _last_change(conn)
    if args.op == 'list':
        view = memory.view(conn, bot_id, history_limit=10)
        text = '\n\n'.join(f'== {f["path"]} ==\n{f["text"].strip()}' for f in view['files'] if f['name'] != 'soul.md')
        text += '\n\n最近改动：\n' + '\n'.join(f'{h["id"]} {h["at"][5:16]} {h["file"]} {h["reason"]}' for h in view['history'])
        return _out(args, view, text)
    if args.op == 'add':
        cid = memory.add(conn, bot_id, args.text, topic=args.topic, **kw)
        return _out(args, dict(change=cid), f'记下了（改动 {cid}）' if cid else '已经记过这一条')
    if args.op == 'replace':
        if not (args.old and args.new):
            store.fail('invalid', 'replace 要给 --old 和 --new')
        cid = memory.replace(conn, bot_id, args.old, args.new, topic=args.topic, **kw)
        return _out(args, dict(change=cid), f'改好了（改动 {cid}），旧的那条进了归档' + _voided(conn, bot_id, mark))
    if args.op == 'forget':
        cid = memory.forget(conn, bot_id, args.text or args.old, topic=args.topic, **kw)
        return _out(args, dict(change=cid), f'忘掉了（改动 {cid}），原条目进了归档' + _voided(conn, bot_id, mark))
    row = dbm.one(conn, 'SELECT file FROM memory_changes WHERE bot_id=? AND id=?', bot_id, int(args.text)) if args.text else \
        dbm.one(conn, 'SELECT file FROM memory_changes WHERE bot_id=? AND undone_at IS NULL AND undoes IS NULL ORDER BY id DESC', bot_id)
    if row and row['file'] == 'soul.md' and actor != store.OWNER:
        kw['quote'] = memory.owner_said(conn, c, args.quote)
    done = memory.undo(conn, bot_id, args.text, **kw)
    return _out(args, dict(undone=done), '已撤回改动 ' + '、'.join(map(str, done)) + _voided(conn, bot_id, mark))


def _last_change(conn):
    return dbm.one(conn, 'SELECT IFNULL(MAX(id),0) n FROM memory_changes')['n']


def _voided(conn, bot_id, after_id):
    gone = memory.voided(conn, bot_id, after_id)
    return '\n' + memory.VOID + '\n' + '\n'.join(gone) if gone else ''


def _soul(conn, args, actor, c):
    bot_id = _memory_target(conn, args, actor, args.op != 'show')
    memory.ensure(conn, bot_id)
    if args.op == 'show':
        text = memory.read(bot_id, 'soul.md')
        return _out(args, dict(bot=bot_id, soul=text), text.strip())
    if args.op == 'propose':
        if actor == store.OWNER or not args.text:
            store.fail('invalid', 'propose 是给 bot 用的：写清想怎么改（机主自己改用 soul edit）')
        item = proposals.requests_inbox(conn)
        store.ask(conn, item['id'], store.clip(f'{bus.name_of(conn, actor)} 想改自己的 Soul：{args.text}', store.QUESTION_MAX),
                  actor='system', options=['同意', '不改'], recommended='同意',
                  meta=dict(effect='soul', bot=actor, text=args.text), headline=store.clip('提议改 Soul'))
        return _out(args, dict(ok=True), '已问机主')
    quote = args.quote
    if actor != store.OWNER:
        quote = memory.owner_said(conn, c, args.quote)
    source = 'owner' if actor == store.OWNER else 'chat'
    if args.op == 'undo':
        row = dbm.one(conn, 'SELECT id FROM memory_changes WHERE bot_id=? AND file="soul.md" AND undone_at IS NULL '
                            'AND undoes IS NULL ORDER BY id DESC', bot_id)
        if not (args.text or row):
            store.fail('not_found', '没有可以撤回的 Soul 改动')
        mark = _last_change(conn)
        done = memory.undo(conn, bot_id, args.text or row['id'], actor=actor, source=source, quote=quote)
        return _out(args, dict(undone=done), '已撤回改动 ' + '、'.join(map(str, done)) + _voided(conn, bot_id, mark))
    section = bots.OWNER_SECTION if args.section == '职责' else memory.EXPERIENCE
    cid = memory.edit_soul(conn, bot_id, actor=actor, source=source, quote=quote, old=args.old or '', new=args.new or '',
                           add_text=args.add or '', section=section)
    return _out(args, dict(change=cid), f'Soul 已改（改动 {cid}）' if cid else 'Soul 里已经是这样')


def _maintain(conn, args, actor):
    op = args.op
    if op == 'status':
        st = maintain.status(conn)
        lines = [f'自动维护：{"开" if st["enabled"] else "关"}；模型 {st["model"]}；今天 {st["used_today"]}/{st["daily_tokens"]} token；'
                 f'每天 {st["time"]}']
        lines += [f'  {r["id"]} {r["ts"][5:16]} {r["kind"]} {r["bot_id"]} {r["status"]} {r["tokens"]}' for r in st['runs'][:10]]
        return _out(args, st, '\n'.join(lines))
    if op in ('enable-all', 'disable'):
        require_owner(actor)
        on = maintain.set_enabled(op == 'enable-all')
        return _out(args, dict(enabled=on), '自动维护已全部开启' if on else '自动维护已关闭')
    require_list_keeper(actor)
    if op == 'run':
        bot = bots.require(conn, args.bot)['id'] if args.bot else None
        res = maintain.tidy_all(conn, only=bot)
        return _out(args, dict(results=res), '\n'.join(
            f'{r["bot"]}：{r["status"]}，改 {r["applied"]} 条，拒 {r["rejected"]} 条，{r["tokens"]} token（记录 {r["run"]}）' for r in res))
    if op == 'check':
        res = maintain.self_check(conn)
        return _out(args, res, '\n'.join(res['fixed'] + res['doubts']) or '没有发现问题')
    if op == 'brief':
        text = maintain.brief(conn)
        return _out(args, dict(brief=text), text or '没有实质变化，不发')
    if not args.run:
        store.fail('invalid', 'undo 要给整理记录号（mashu hub maintain status）')
    done = maintain.undo_run(conn, args.run)
    return _out(args, dict(undone=done), f'已撤回整理 {args.run}')
