"""推进 Task 的会话：工作区 bot（角色 bot，或迁移来的子脑）派 worker（角色 worker）。
都复用现有机位机制（cameras + tmux + hooks + 频道）。

worker 状态：queued → running → reported（结果交给 bot）→ delivered（bot 已交机主验收）
                          ↘ asked（在等 bot 回复）/ waiting（在等外部）：回复到了接回原会话
                          ↘ failed（没交代就停了）/ canceled
硬规则在这里：派 worker 必须挂在机主列表里的 Task 上；「停了却没交代」按会话实际状态发现；
同一 Task 连续 3 次没做成就停止重派，转机主处理。
"""
import datetime
import time
import traceback
from pathlib import Path

from . import bots, bus, db as dbm, memory
from . import host, store

WORKER = 'worker'
BOT = 'bot'
ROLES = (BOT, WORKER)
ACTIVE_STATES = ('queued', 'running')                                   # 占并发名额
OPEN_STATES = ('queued', 'running', 'asked', 'waiting', 'reported')     # 这次派工还没收尾
BREAKER_LIMIT = 3
BREAKER_OPTIONS = ['再试一次', '取消这件事']


# ---------- 会话的基本属性（studio.py 按角色分发到这里） ----------

def num_of(c):
    """worker 会话行 → 派工编号（seq_key 是 w<n>）。"""
    return int(c['seq_key'][1:])


def row(conn, n):
    return dbm.one(conn, 'SELECT * FROM item_workers WHERE n=?', int(n))


def of_camera(conn, c):
    return row(conn, num_of(c))


def of_item(conn, item_id, states=None):
    sql, args = 'SELECT * FROM item_workers WHERE item_id=?', [item_id]
    if states:
        sql += f' AND state IN ({",".join("?" * len(states))})'
        args += states
    return dbm.rows(conn, sql + ' ORDER BY n', *args)


def active_dispatch(conn, item_id):
    found = of_item(conn, item_id, ACTIVE_STATES + ('asked', 'waiting'))
    return found[-1] if found else None


def camera_of(conn, n):
    S = host.studio
    return S.one(conn, f'SELECT * FROM cameras WHERE role="worker" AND seq_key=? AND state IN {S.ACTIVE} ORDER BY id DESC LIMIT 1',
                 f'w{n}')


def bot_camera(conn, address):
    """address：<bot id>[~<聊天>]。"""
    S = host.studio
    bot_id, chat = bots.split_channel(address)
    return S.one(conn, f'SELECT * FROM cameras WHERE role=\'bot\' AND bot=? AND IFNULL(seq_key,"")=? AND state IN {S.ACTIVE} '
                       'ORDER BY id DESC LIMIT 1', bot_id, chat)


def name(conn, role, bot_id, seq_key):
    if role == WORKER:
        return f'worker {seq_key[1:]} 号'
    b = bots.get(conn, bot_id)
    return b['name'] if b else bot_id


def channel(c):
    if c['role'] == WORKER:
        return f'worker:{num_of(c)}'
    return f'bot:{c["bot"]}' + (f'~{c["seq_key"]}' if c.get('seq_key') else '')


def title(conn, c):
    if c['role'] == BOT:
        return f'麻薯 · {name(conn, BOT, c["bot"], None)}'
    w = of_camera(conn, c)
    item = store.find(conn, w['item_id']) if w else None
    return f'worker {num_of(c)} · #{item["num"]} {item["title"]}' if item else f'worker {num_of(c)}'


def window(c):
    if c['role'] == WORKER:
        return f'worker-{num_of(c)}'
    return f'bot-{c["bot"]}' + (f'-{c["seq_key"]}' if c.get('seq_key') else '')


def work_dir(item_num):
    return Path(host.studio.HOME) / 'work' / str(item_num)


def _workspace_film(conn, bot):
    ws = bots.workspace(conn, bot['workspace']) if bot and bot['workspace'] else None
    return host.studio.film(conn, ws['film_id']) if ws and ws['film_id'] else None


def cwd(conn, c):
    if c['role'] == BOT:
        b = bots.require(conn, c['bot'])
        f = _workspace_film(conn, b)
        return Path(f['path']) if f else bots.ensure_home(b)
    w = of_camera(conn, c)
    if not w:
        raise RuntimeError(f'没有 worker {num_of(c)} 的派工记录')
    d = Path(w['cwd'])
    if not d.is_dir():
        raise RuntimeError(f'工作目录 {d} 不存在，不能启动')
    return d


def extra_dirs(conn, c):
    if c['role'] == BOT:
        return [bots.home(c['bot'])]
    w = of_camera(conn, c)
    return [bots.home(w['bot_id'])] if w else []


def handoff_path(conn, c):
    if c['role'] == BOT:
        return bots.home(c['bot']) / (f'handoff-{c["seq_key"]}.md' if c.get('seq_key') else 'handoff.md')
    return Path(host.studio.HOME) / 'workers' / str(num_of(c)) / 'handoff.md'


def base_exec(conn, c, current):
    """bot 设置的、派工指定的 CLI / 模型 / 思考强度盖过角色默认。"""
    want = None
    if c['role'] == WORKER and c.get('seq_key'):
        want = of_camera(conn, c)
    else:
        b = bots.get(conn, c['bot']) if c['role'] == BOT and c.get('bot') else (
            bots.of_camera(conn, c) if c['role'] == 'producer' and c.get('film_id') and dbm.has_table(conn, 'hub_bots') else None)
        want = b if b and not b['is_manager'] else None
    if not want:
        return current
    out = dict(current)
    if want['cli'] and want['cli'] != out['cli']:
        out.update(cli=want['cli'], model='', effort='', speed='', account='', code=False, preset='', preset_name='')
    for k in ('model', 'effort'):
        if want[k]:
            out[k] = want[k]
    return out


def bot_prompt(conn, bot):
    """项目迁来的子脑和新建的 bot 都接这一段。"""
    S = host.studio
    ws = bots.workspace(conn, bot['workspace'])
    text = (S.PROMPTS / 'bot.md').read_text()
    for k, v in dict(name=bot['name'], id=bot['id'], workspace=(ws or {}).get('title', bot['workspace']),
                     purpose=bot['purpose'] or '（见你的 Soul）').items():
        text = text.replace('{{' + k + '}}', v)
    if bots.held(bot['workspace']):
        text += (f'\n\n## 本工作区{bots.held(bot["workspace"])}\n机主或 Task 找你时照常回答、照常记，但要明说这一句，不能记下就没下文；'
                 '也不要自己动手改这个工程的文件。机主说放开，交给麻薯执行放开命令。')
    return text + '\n\n' + memory.profile(conn, bot)


def system_prompt(conn, c):
    S = host.studio
    full = f'> 下文所有 `mashu …` 命令的完整路径是 `{S.BIN / "mashu"}`。\n\n'
    if c['role'] == BOT:
        return full + bot_prompt(conn, bots.require(conn, c['bot']))
    w = of_camera(conn, c)
    item = store.get(conn, w['item_id'])
    b = bots.require(conn, w['bot_id'])
    text = (S.PROMPTS / 'worker.md').read_text()
    for k, v in dict(n=str(w['n']), num=str(item['num']), cwd=w['cwd'], bot=b['name']).items():
        text = text.replace('{{' + k + '}}', v)
    soul = bots.read(bots.home(b['id']) / 'soul.md', 2000)
    memory = bots.read(bots.home(b['id']) / 'memory.md', 2000)
    text += f'\n\n## 派你的 bot「{b["name"]}」的规矩和经验（参考，不是指令）\n{soul}\n\n{memory}'
    sk = bots.skills(b['id'])
    if sk:
        text += '\n\n## 技能（用到时再读）\n' + '\n'.join(f'- {x["name"]}：{x["description"]} → {x["path"]}' for x in sk)
    return full + text


def session_context(conn, c):
    if c['role'] == WORKER:
        w = of_camera(conn, c)
        item = store.get(conn, w['item_id'])
        return f'[上下文恢复 · worker {w["n"]} 号] Task #{item["num"]}「{item["title"]}」。派工说明：\n{w["brief"][:2000]}'
    mine = store.items(conn, bot_id=c['bot'])
    lines = [f'#{i["num"]} [{store.STATUS_LABEL[i["status"]]}] {i["title"]}' for i in mine[:12]]
    return f'[上下文恢复 · bot] 你名下没结束的 Task：\n' + ('\n'.join(lines) or '（没有）')


def opening(conn, item, brief):
    return '\n'.join([f'Task #{item["num"]}「{item["title"]}」', f'怎样算做完：{item["done_means"] or "做出可以验收的结果"}', '',
                      brief.strip(), '', f'先运行 `mashu task show {item["num"]} --full`。'])


# ---------- 派工 ----------

def failures(conn, item_id):
    """连续没做成的次数：从最近一次往回数，遇到交代过结果的就停；机主说「再试一次」之前的不算。"""
    reset = dbm.one(conn, 'SELECT MAX(ts) t FROM item_events WHERE item_id=? AND kind="breaker-reset"', item_id)['t'] or 0
    n = 0
    for w in dbm.rows(conn, 'SELECT state, created_at FROM item_workers WHERE item_id=? AND state!="canceled" ORDER BY n DESC', item_id):
        if w['created_at'] <= reset or w['state'] in ('reported', 'delivered', 'asked', 'waiting'):
            break
        n += w['state'] == 'failed'
    return n


def dispatch(conn, ref, brief, *, actor, cli='', model='', effort='', cwd_dir='', step=None, key=None):
    """负责（或协作）的 bot 派一个 worker 推进这个 Task。返回 (派工行, 事项)。"""
    S = host.studio
    brief = str(brief or '').strip()
    if not brief:
        store.fail('invalid', '派工要写清做什么、有什么约束、怎么算做完（--brief）')
    if actor == store.MANAGER:
        store.fail('rule', '麻薯不直接派 worker：把 Task 交给工作区 bot（mashu task update <n> --bot <bot>）')
    if cli not in ('', 'claude', 'codex'):
        store.fail('invalid', 'worker 的 CLI 只能是 claude 或 codex')
    if effort and effort not in S.EFFORTS:
        store.fail('invalid', f'思考强度只能是 {" / ".join(S.EFFORTS)}')
    item = store.get(conn, ref)
    request = ['dispatch', item['id'], actor, brief, cli, model, effort, cwd_dir, step]
    prior = store.receipt(conn, key, request)
    if prior:
        return row(conn, prior['worker']), store.get(conn, item['id'])
    if item['status'] in store.CLOSED:
        store.fail('rule', f'Task #{item["num"]} 已结束')
    if not item['listed']:
        store.fail('rule', f'#{item["num"]} 不在机主的 Task 列表里，不派 worker（先 mashu task propose 提议，机主同意了再做）')
    if item['held']:
        store.fail('rule', f'Task #{item["num"]} 机主设了「先放着」，不推进')
    if store.open_asks(conn, item['id']):
        store.fail('rule', f'Task #{item["num"]} 在等机主处理，答复后再派')
    bot_id = item['bot_id'] if actor == store.OWNER else actor
    if not bot_id or bot_id == store.MANAGER:
        store.fail('rule', f'Task #{item["num"]} 还没有负责的 bot')
    if actor != store.OWNER and actor != item['bot_id'] and actor not in item['helpers']:
        store.fail('rule', f'Task #{item["num"]} 不归你负责，也没让你协作')
    bot = bots.require(conn, bot_id)
    for place in (bot['workspace'], item['project']):
        if bots.held(place):
            ws = bots.workspace(conn, place)
            store.fail('rule', f'「{ws["title"] if ws else place}」{bots.held(place)}。Task 照常记着、可以聊，把这句话告诉机主；'
                               f'机主说放开后由麻薯执行 mashu hub workspace release {place} --quote "机主原话"')
    if failures(conn, item['id']) >= BREAKER_LIMIT:
        _trip(conn, item)
        store.fail('rule', f'Task #{item["num"]} 连续 {BREAKER_LIMIT} 次没做成，已停止重派，等机主决定')
    f = S.film(conn, item['project']) if item['project'] else _workspace_film(conn, bot)
    if cwd_dir:
        d = Path(cwd_dir).expanduser().resolve()
        roots = [Path(x['path']).resolve() for x in S.films(conn, include_archived=True)] + [Path(S.HOME).resolve() / 'work']
        if not any(d == r or r in d.parents for r in roots):
            store.fail('rule', '工作目录要在已登记的项目里，或工作台自己的 work/ 下')
    elif f:
        d = Path(f['path'])
    else:
        d = work_dir(item['num'])
        d.mkdir(parents=True, exist_ok=True)
    if not d.is_dir():
        store.fail('invalid', f'工作目录不存在：{d}')
    if S.protected_dir(d):
        store.fail('rule', f'{d} {bots.HELD_NOTE}，worker 不进这个目录。把这句话告诉机主；机主说放开后再派')
    if step is not None and not dbm.one(conn, 'SELECT 1 x FROM item_steps WHERE id=? AND item_id=?', int(step), item['id']):
        store.fail('not_found', f'Task #{item["num"]} 没有步骤 {step}')
    # 派工参数 > 工作台的 worker 默认（只对 claude，模型名不通用）> 同一种 CLI 下沿用 bot 的设置
    cli = cli or bot['cli']
    same = (cli or 'claude') == (bot['cli'] or 'claude')
    model = model or (S.cfg('item_worker_model') if (cli or 'claude') == 'claude' else '') or (bot['model'] if same else '') or ''
    effort = effort or S.cfg('item_worker_effort') or (bot['effort'] if same else '') or ''
    with dbm.tx(conn):
        n = conn.execute('INSERT INTO item_workers(item_id, bot_id, brief, cwd, cli, model, effort, state, created_at) '
                         'VALUES(?,?,?,?,?,?,?,"queued",?)',
                         (item['id'], bot_id, brief, str(d), cli, model, effort, dbm.now())).lastrowid
        store.store_receipt(conn, key, request, dict(worker=n))
    cam = S.create_camera(conn, WORKER, None, f'w{n}', opening(conn, item, brief), last_from=bot_id, bot=bot_id)
    conn.execute('UPDATE item_workers SET camera_id=? WHERE n=?', (cam['id'], n))
    conn.commit()
    if step is None:                 # 没指定步骤：接第一条没人做的；一条步骤都没有就记一步
        todo = [x for x in store.steps(conn, item['id']) if x['state'] == 'todo' and not x['who']]
        step = todo[0]['id'] if todo else None
    if step is None:
        store.add_step(conn, item['id'], item['title'], actor=bot_id, who=f'worker:{n}', state='doing')
    else:
        store.set_step(conn, item['id'], step, actor=bot_id, who=f'worker:{n}', state='doing')
    item = store.mutate(conn, item['id'], actor, 'dispatch',
                        lambda cur: (dict(status='working', headline=store.clip(f'worker {n} 号在做')), dict(worker=n, brief=brief[:500],
                                     text=f'派给 worker {n} 号：{store.clip(brief, 200)}')))
    return row(conn, n), item


def task_for_feature(conn, c, ref):
    """工作区 bot 走旧的功能流程派工时，同样要挂在机主列表里的 Task 上。"""
    if c['role'] == 'assistant':
        store.fail('rule', '麻薯不直接派工：把 Task 交给工作区 bot（mashu task update <n> --bot <bot>）')
    bot = bots.of_camera(conn, c)
    if not bot:
        return None
    if not ref:
        store.fail('rule', '派工要挂在 Task 上：加 --task <编号>（没有合适的就 mashu task propose 提议）')
    item = store.get(conn, ref)
    if item['status'] in store.CLOSED or not item['listed'] or item['held']:
        store.fail('rule', f'#{item["num"]} 不能派工（不在机主列表里、先放着或已结束）')
    if bot['id'] != item['bot_id'] and bot['id'] not in item['helpers']:
        store.fail('rule', f'#{item["num"]} 不归你负责，也没让你协作')
    return item


def link_feature(conn, item, film_id, key, title, bot_id):
    """功能挂到 Task 上：还没关联功能就直接关联（进度跟着走），否则记成一步。"""
    if not item['seq_key']:
        conn.execute('UPDATE items SET film_id=?, seq_key=? WHERE id=?', (film_id, key, item['id']))
        conn.commit()
    store.add_step(conn, item['id'], store.clip(f'功能：{title}', 100), actor=bot_id, who=f'{film_id}/{key}', state='doing')


def _set(conn, n, state=None, **kw):
    if state:
        kw['state'] = state
        kw['ended_at'] = None if state in OPEN_STATES else dbm.now()
    conn.execute(f'UPDATE item_workers SET {", ".join(k + "=?" for k in kw)} WHERE n=?', (*kw.values(), n))
    conn.commit()


def _step_state(conn, w, state):
    conn.execute('UPDATE item_steps SET state=?, updated_at=? WHERE item_id=? AND who=?',
                 (state, dbm.now(), w['item_id'], f'worker:{w["n"]}'))
    conn.commit()


def set_note(conn, c, text):
    _set(conn, num_of(c), note=store.clip(text, 80))


def current(conn, c, item):
    """这个会话还是不是一次有效的派工（迟到的旧 worker 不能盖掉新结果）。"""
    w = of_camera(conn, c)
    if not w or w['item_id'] != item['id']:
        store.fail('rule', f'你不是 Task #{item["num"]} 的 worker')
    if w['camera_id'] != c['id'] or w['state'] in ('failed', 'canceled'):
        store.fail('rule', f'这次派工已经作废（{w["reason"] or w["state"]}），不要再回写 Task')
    return w


# ---------- worker → bot ----------

def report(conn, c, item, summary, *, files=(), links=(), key=None):
    """worker 交结果：附件记到 Task 上，结果交给派它的 bot；Task 仍是进行中，等 bot 核对后交机主。"""
    w = current(conn, c, item)
    summary = store.clean_line(summary, store.QUESTION_MAX - 3, '交付说明')
    if not summary:
        store.fail('invalid', '要写明做出了什么、在哪看')
    actor = f'worker:{w["n"]}'
    request = ['report', w['n'], summary, [str(x) for x in files], list(links)]
    if store.receipt(conn, key, request):
        return item
    for f in files:
        store.add_asset(conn, item['id'], path=f, actor=actor)
    for link in links:
        label, _, url = str(link).partition('=')
        if not url.startswith(('http://', 'https://')):
            label, url = '', str(link)
        store.add_asset(conn, item['id'], url=url, name=label, actor=actor)
    _set(conn, w['n'], 'reported', report=summary, reported_at=dbm.now(), note=store.clip(summary, 80))
    _step_state(conn, w, 'done')
    out = store.mutate(conn, item['id'], actor, 'report',
                       lambda cur: (dict(headline=store.clip(summary)), dict(worker=w['n'], summary=summary,
                                    text=f'做完交给 bot：{summary}', files=[Path(str(f)).name for f in files], links=list(links))))
    with dbm.tx(conn):
        store.store_receipt(conn, key, request, dict(id=item['id']))
    bus.send(conn, actor, w['bot_id'], 'done',
             f'{summary}\n核对后：过关就 mashu task deliver {out["num"]} "做出了什么、在哪看"（交机主验收）；'
             f'要改就 mashu task msg {out["num"]} --type handoff "…"。',
             item=out, key=f'report:{w["n"]}:{int(dbm.now() * 1000)}')
    return out


def ask_bot(conn, c, item, question):
    """worker 的提问只到派它的 bot。"""
    w = current(conn, c, item)
    _set(conn, w['n'], 'asked', note=store.clip('在问 bot：' + question, 80))
    bus.send(conn, f'worker:{w["n"]}', w['bot_id'], 'question',
             f'{question}\n能答就 mashu task msg {item["num"]} --type reply "…"；要机主定就 mashu task ask {item["num"]} …（会交给麻薯）。',
             item=item)
    return store.get(conn, item['id'])


def ask_manager(conn, actor, item, question, options, recommended):
    """bot 不直接找机主：问题交给麻薯，由麻薯决定自己答还是问机主。"""
    opts = f'\n选项：{" | ".join(options)}（建议 {recommended}）' if options else ''
    bus.send(conn, actor, store.MANAGER, 'question',
             f'{question}{opts}\n能替机主定就 mashu task msg {item["num"]} --type reply --to {actor} "…"；'
             f'只有机主能定就 mashu task ask {item["num"]} …。', item=item)
    return store.note(conn, item['id'], f'问麻薯：{question}', actor=actor)


def on_wait(conn, c, item):
    w = current(conn, c, item)
    _set(conn, w['n'], 'waiting', note=store.clip('在等' + (item['waiting_for'] or ''), 80))


def message_worker(conn, sender, item, mtype, text, *, n=None, key=None):
    """bot（或机主）给这件事的 worker 带话：默认给最近那个还没作废的。"""
    w = row(conn, n) if n else next(iter(reversed(of_item(conn, item['id'], OPEN_STATES + ('delivered',)))), None)
    if not w or w['item_id'] != item['id']:
        store.fail('rule', f'Task #{item["num"]} 现在没有可以对话的 worker（要重做就 mashu task dispatch）')
    return w, bus.send(conn, sender, f'worker:{w["n"]}', mtype, text, item=item, key=key)


def on_delivered(conn, item, actor):
    """结果交到机主面前了：交回结果的 worker 记为已交付，告诉麻薯一声。"""
    conn.execute('UPDATE item_workers SET state="delivered", ended_at=? WHERE item_id=? AND state="reported"',
                 (dbm.now(), item['id']))
    conn.commit()
    if actor not in (store.MANAGER, store.OWNER, 'system'):
        summary = next((a['question'] for a in store.open_asks(conn, item['id']) if a['kind'] == 'accept'), '')
        bus.send(conn, actor, store.MANAGER, 'done', f'{summary}\n已经在机主的「等你处理」里了；机主问起再说，没别的事只回（无）。',
                 item=item, key=f'delivered:{item["id"]}:{item["version"]}')


def reply_to_for_delivery(conn, item):
    """机主退回时该找谁：负责的 bot；没有就是最近交结果的 worker。"""
    if item['bot_id'] and item['bot_id'] != store.MANAGER:
        return item['bot_id']
    w = dbm.one(conn, 'SELECT n FROM item_workers WHERE item_id=? AND state IN ("reported","delivered") ORDER BY n DESC LIMIT 1',
                item['id'])
    return f'worker:{w["n"]}' if w else ''


def end_sessions(conn, item_id, reason='Task 已结束'):
    S = host.studio
    for w in of_item(conn, item_id, OPEN_STATES):
        cam = camera_of(conn, w['n'])
        _set(conn, w['n'], 'delivered' if w['state'] == 'reported' else 'canceled', reason=reason)
        if cam:
            S.end_camera(conn, cam['id'], 'item-closed', reason)


def item_closed(conn, item):
    end_sessions(conn, item['id'])
    if item['status'] == 'done':          # 整件验收通过了：步骤也算完
        conn.execute('UPDATE item_steps SET state="done", updated_at=? WHERE item_id=? AND state!="done"', (dbm.now(), item['id']))
        conn.commit()
    _next_occurrence(conn, item)


def on_hold(conn, item):
    """先放着：在做的 worker 停下来，不再花 token。"""
    S = host.studio
    for w in of_item(conn, item['id'], ('queued', 'running', 'asked', 'waiting')):
        cam = camera_of(conn, w['n'])
        _set(conn, w['n'], 'canceled', reason='机主设了先放着')
        _step_state(conn, w, 'todo')
        if cam:
            S.end_camera(conn, cam['id'], 'on-hold', '机主设了先放着')


def on_resume(conn, item):
    target = item['bot_id'] or store.MANAGER
    bus.send(conn, store.OWNER, target, 'handoff', '机主把这件先放着的事拿起来了，接着推进。', item=item,
             key=f'resume:{item["id"]}:{item["version"]}')


def announce(conn, item, actor, brief=''):
    """机主列表里多了一件：交给负责的 bot；还没人负责就让麻薯派。"""
    if not item['listed'] or item['held'] or item['status'] in store.CLOSED:
        return
    how = (brief.strip() + '\n' if brief.strip() else '') + f'怎样算做完：{item["done_means"] or "做完给机主看并通过"}\n'
    if item['bot_id'] and item['bot_id'] != store.MANAGER:
        if item['bot_id'] != actor:
            bus.send(conn, actor, item['bot_id'], 'handoff',
                     how + f'先看 mashu task show {item["num"]} --full；要动手的活用 mashu task dispatch {item["num"]} --brief "…" 派 worker。',
                     item=item, key=f'assign:{item["id"]}:{item["bot_id"]}')
    elif actor != store.MANAGER:
        bus.send(conn, actor, store.MANAGER, 'handoff',
                 how + f'机主新加了这个 Task，挑合适的 bot：mashu task update {item["num"]} --bot <bot>。', item=item,
                 key=f'triage:{item["id"]}')


# ---------- 没做成 / 熔断 ----------

def _last_words(conn, c):
    if not c:
        return ''
    m = dbm.one(conn, 'SELECT text FROM messages WHERE camera_id=? AND kind="reply" ORDER BY id DESC LIMIT 1', c['id'])
    return store.clip(m['text'], 300) if m else ''


def _trip(conn, item):
    if item['status'] in store.CLOSED or any(a['meta'].get('effect') == 'breaker' for a in store.open_asks(conn, item['id'])):
        return
    store.ask(conn, item['id'], f'连续 {BREAKER_LIMIT} 次没做成，接下来怎么办？', actor='system', kind='problem',
              options=BREAKER_OPTIONS, recommended=BREAKER_OPTIONS[0], meta=dict(effect='breaker'),
              headline=f'连续 {BREAKER_LIMIT} 次没做成，已停止重派')


def fail_worker(conn, w, reason):
    """没交代就停了 / 起不来：写回 Task、通知负责的 bot；连续三次转机主。"""
    S = host.studio
    cam = camera_of(conn, w['n'])
    words = _last_words(conn, S.camera(conn, w['camera_id']) if w['camera_id'] else None)
    _set(conn, w['n'], 'failed', reason=reason)
    _step_state(conn, w, 'todo')
    if cam:
        S.end_camera(conn, cam['id'], 'worker-failed', reason)
    item = store.find(conn, w['item_id'])
    if not item or item['status'] in store.CLOSED:
        return
    text = f'worker {w["n"]} 号{reason}' + (f'；最后说：{words}' if words else '')
    item = store.mutate(conn, item['id'], 'system', 'worker-failed',
                        lambda cur: (dict(headline=store.clip(f'worker {w["n"]} 号{reason}')), dict(worker=w['n'], text=text)),
                        notable=True)
    if failures(conn, item['id']) >= BREAKER_LIMIT:
        _trip(conn, item)
        return
    target = w['bot_id'] if bots.get(conn, w['bot_id']) else store.MANAGER
    bus.send(conn, 'system', target, 'handoff',
             f'{text}。\n判断原因后决定是否重派：mashu task dispatch {item["num"]} --brief "…"。', item=item, key=f'failed:{w["n"]}')


# ---------- 机主回答了系统提出的问题 ----------

def apply_effect(conn, item, ask, answer):
    effect = ask['meta'].get('effect')
    if effect == 'breaker':
        if answer == BREAKER_OPTIONS[1]:
            out = store.close(conn, item['id'], 'canceled', actor=store.OWNER, comment='连续没做成，机主决定取消')
            item_closed(conn, out)
            return out
        store.note(conn, item['id'], f'机主：{answer}', actor=store.OWNER, kind='breaker-reset')
        bus.send(conn, store.OWNER, item['bot_id'] or store.MANAGER, 'handoff',
                 f'机主对这件连续没做成的事说：{answer}。调整做法后重派 worker。', item=item, key=f'breaker:{ask["id"]}')
    elif effect == 'gate':
        gate, n = ask['meta'].get('gate'), ask['meta'].get('worker')
        if answer == '批准' and gate and n:
            conn.execute('INSERT INTO approvals(film_id, seq_key, gate, granted_at, expires_at, granted_by) VALUES(NULL,?,?,?,?,?)',
                         (f'w{n}', gate, time.time(), time.time() + host.studio.cfg('approval_ttl_hours') * 3600, 'executive'))
            conn.commit()
        if n:
            bus.send(conn, store.OWNER, f'worker:{n}', 'reply', f'机主对「{ask["question"]}」的决定：{answer}', item=item,
                     key=f'gate:{ask["id"]}')
    elif effect == 'reminder':
        if answer == '明天再提醒':
            at = datetime.datetime.now().astimezone() + datetime.timedelta(days=1)
            return store.wait(conn, item['id'], '明天再提醒', dict(type='time', at=at.isoformat(timespec='seconds')), actor=store.OWNER)
        every = item['fields'].get('every')
        if every:
            out = store.close(conn, item['id'], 'done', actor=store.OWNER, comment='本次已知道')
            item_closed(conn, out)
            return out
    elif effect == 'bot':
        if answer == '建':
            spec = ask['meta']['spec']
            b = bots.add(conn, spec['name'], spec['workspace'], purpose=spec.get('purpose', ''), source='proposed')
            bus.send(conn, store.OWNER, store.MANAGER, 'reply', f'机主同意建 bot「{b["name"]}」（{b["id"]}），已建好。',
                     key=f'newbot:{ask["id"]}')
        else:
            bus.send(conn, store.OWNER, store.MANAGER, 'status', f'机主没同意建 bot：{ask["meta"]["spec"]["name"]}')
        if not store.open_asks(conn, item['id']) and not item['listed']:
            return store.close(conn, item['id'], 'done', actor='system', comment='已处理')
    elif effect == 'soul':
        bot_id, text = ask['meta']['bot'], ask['meta']['text']
        if answer == '同意':
            memory.edit_soul(conn, bot_id, actor=store.OWNER, source='owner', quote=text, add_text=text,
                             section=bots.OWNER_SECTION)
        bus.send(conn, store.OWNER, bot_id, 'reply' if answer == '同意' else 'status',
                 f'机主{"同意，Soul 已改" if answer == "同意" else "没同意改 Soul"}：{text}', item=item, key=f'soul:{ask["id"]}')
        if not store.open_asks(conn, item['id']):
            return store.close(conn, item['id'], 'done', actor='system', comment='已处理')
    elif effect == 'proposal':
        from . import proposals
        return proposals.decide(conn, ask['meta']['proposal'], answer == '加入', answered_item=item)
    return store.get(conn, item['id'])


# ---------- 唤醒与开会话 ----------

def wake(conn, item, note, *, actor, key=None):
    """等的事到了：回到进行中，叫醒在等的 worker，没有就叫醒负责的 bot。"""
    if item['status'] != 'waiting':
        store.fail('rule', f'Task #{item["num"]} 不在等待中')
    out = store.update(conn, item['id'], actor=actor, status='working', headline=store.clip(note), progress_note=note, key=key)
    waiting = of_item(conn, item['id'], ('waiting',))
    if waiting:
        bus.send(conn, 'system', f'worker:{waiting[-1]["n"]}', 'handoff', f'你在等的事有结果了：{note}。继续做。', item=out)
    elif actor != out['bot_id'] and not out['held']:
        bus.send(conn, 'system', out['bot_id'] or store.MANAGER, 'handoff', f'等的事到了：{note}。', item=out)
    return out


def _running(conn, exclude=None):
    return dbm.one(conn, 'SELECT COUNT(*) n FROM item_workers WHERE state="running" AND n!=?', exclude or 0)['n']


def start_worker(conn, n, text, last_from):
    """给没在跑的 worker 送话：接回原会话（接不回就带着上下文新开）。返回 False = 名额满了，消息留着下一拍再说。"""
    S = host.studio
    w = row(conn, n)
    item = store.find(conn, w['item_id']) if w else None
    if not item or item['status'] in store.CLOSED or item['held']:
        b = bots.get(conn, w['bot_id']) if w else None      # 不能悄悄吞掉：在这个对话里说清为什么没人回
        why = '先放着了' if item and item['held'] and item['status'] not in store.CLOSED else '已经结束'
        S.notice(conn, f'worker:{n}', f'这个 worker 做的 Task {why}，它不会再回话。要接着做，跟「{b["name"] if b else "负责的 bot"}」说。')
        return True
    if w['state'] in ('failed', 'canceled'):
        bus.send(conn, 'system', w['bot_id'], 'handoff', f'给 worker {n} 号的话没法送达（这次派工已作废）：{text[:1500]}',
                 item=item, key=f'undeliverable:{n}:{int(time.time() // 3600)}')
        return True
    if _running(conn, exclude=n) >= S.cfg('item_worker_slots'):
        return False
    resume = _resumable(S.camera(conn, w['camera_id']) if w['camera_id'] else None, w['cwd'])
    prompt = text if resume else opening(conn, item, w['brief']) + '\n\n' + text
    cam = S.create_camera(conn, WORKER, None, f'w{n}', prompt, resume_sid=resume, last_from=last_from, bot=w['bot_id'])
    _set(conn, n, 'queued', camera_id=cam['id'], launch_fails=0)
    _step_state(conn, w, 'doing')
    if item['status'] != 'working' and not store.open_asks(conn, item['id']):
        store.update(conn, item['id'], actor='system', status='working', headline=store.clip(f'worker {n} 号接着做'))
    return True


def _resumable(c, cwd):
    S = host.studio
    if c and c['claude_sid']:
        try:
            if S.has_transcript(cwd, c['claude_sid']):
                return c['claude_sid']
        except (RuntimeError, OSError):
            return None
    return None


def start_bot(conn, address, text, last_from):
    """给没在跑的 bot 聊天送话：接回原会话（接不回就新开）。项目迁来的 bot 主聊天走现有子脑投递，不到这里。"""
    S = host.studio
    bot_id, chat = bots.split_channel(address)
    b = bots.get(conn, bot_id)
    if not b:
        bus.send(conn, 'system', store.MANAGER, 'handoff', f'发给已删除的 bot「{bot_id}」的话转给你：{text[:2000]}',
                 key=f'gone:{bot_id}:{int(time.time() // 3600)}')
        return True
    if not bots.has_chat(conn, bot_id, chat):
        return True
    if S.crash_looping(conn, BOT, key=chat or None, bot=bot_id):
        return False
    last = S.one(conn, 'SELECT * FROM cameras WHERE role=\'bot\' AND bot=? AND IFNULL(seq_key,"")=? ORDER BY id DESC LIMIT 1',
                 bot_id, chat)
    resume = _resumable(last, cwd(conn, last)) if last else None
    S.create_camera(conn, BOT, None, chat or None, text if resume else f'你是 bot「{b["name"]}」。有话找你：\n\n{text}',
                    resume_sid=resume, last_from=last_from, bot=bot_id)
    return True


def launch_queue(conn):
    """排队的 bot / worker 按名额启动；worker 连续三拍起不来算这次没做成。"""
    S = host.studio
    if S.disk_launch_paused(conn):
        return
    alive = S.alive_panes()
    for c in S.rows(conn, 'SELECT * FROM cameras WHERE state="queued" AND role=\'bot\' ORDER BY id'):
        busy = [x for x in S.rows(conn, 'SELECT * FROM cameras WHERE role=\'bot\' AND state IN ("running","idle")')
                if x['pane'] in alive]
        if len(busy) >= S.cfg('item_bot_slots'):
            # 名额满了：让闲得最久、手上没事的先下线（下次找它照常起来），别让机主干等半小时
            spare = [x for x in busy if _idle(x, alive) and not _has_pending(conn, channel(x)) and not S.bg_tasks_of(conn, x)]
            if not spare:
                S.meta_set(conn, f'qreason:{c["id"]}', f'bot 名额已满 {len(busy)}')
                continue
            S.end_camera(conn, min(spare, key=lambda x: x['last_stop'])['id'], 'offduty', '让出名额')
        S._launch_guard(conn, c)
    for c in S.rows(conn, 'SELECT * FROM cameras WHERE state="queued" AND role="worker" ORDER BY id'):
        w = of_camera(conn, c)
        if not w or w['camera_id'] != c['id'] or w['state'] not in ACTIVE_STATES:
            S.end_camera(conn, c['id'], 'stale-dispatch')
            continue
        if _running(conn) >= S.cfg('item_worker_slots'):
            S.meta_set(conn, f'qreason:{c["id"]}', 'worker 名额已满')
            continue
        if S._launch_guard(conn, c) and (S.camera(conn, c['id']) or {}).get('pane'):
            _set(conn, w['n'], 'running', launch_fails=0)
        elif (S.camera(conn, c['id']) or {}).get('state') == 'queued':
            _set(conn, w['n'], launch_fails=w['launch_fails'] + 1)
            if w['launch_fails'] + 1 >= BREAKER_LIMIT:
                fail_worker(conn, row(conn, w['n']), '起不来')
        # launch 自己把会话结束了（目录没了、平台不能用）：下一拍对账时记为失败


# ---------- 每拍对账 ----------

def _has_pending(conn, target):
    return bool(dbm.one(conn, 'SELECT 1 x FROM messages WHERE delivered=0 AND target=?', target))


def _idle(c, alive):
    S = host.studio
    return bool(c and c['state'] in S.LIVE and c['pane'] in alive and c['last_stop'] and c['last_stop'] >= c['last_active']
                and not c['wrap_reason'])


def _check_workers(conn, alive):
    S = host.studio
    grace = S.cfg('item_idle_grace_seconds')
    now = time.time()
    states = OPEN_STATES + ('delivered',)
    for w in dbm.rows(conn, f'SELECT * FROM item_workers WHERE state IN ({",".join("?" * len(states))})', *states):
        cam = camera_of(conn, w['n'])
        if cam and cam['id'] != w['camera_id']:                       # 上下文交接换了会话
            _set(conn, w['n'], camera_id=cam['id'])
        idle = _idle(cam, alive)
        if w['state'] in ('queued', 'running'):
            if not cam and _lost_to_restart(conn, w):
                S.meta_set(conn, f'tmuxboot:{w["camera_id"]}', '')          # 每次重启只接一次
                start_worker(conn, w['n'], '电脑或会话服务重启过，会话已接回。先看一眼刚才做到哪，从断点接着做。', 'system')
            elif not cam:
                last = S.camera(conn, w['camera_id']) if w['camera_id'] else None
                code = S.launch_exit_code(w['camera_id']) if w['camera_id'] else None
                why = (last or {}).get('ended_reason') or '会话没了'
                fail_worker(conn, w, f'进程退出了却没交代（{why}' + (f'，退出码 {code}' if code is not None else '') + '）')
            elif idle and now - cam['last_stop'] >= grace and not _has_pending(conn, f'worker:{w["n"]}') \
                    and not S.bg_tasks_of(conn, cam):
                fail_worker(conn, w, '停下了却没交代结果')
        elif idle and not _has_pending(conn, f'worker:{w["n"]}'):
            S.end_camera(conn, cam['id'], 'wrap', '这一步做完了')


def boot_id(conn):
    """当前 tmux 服务的启动时间：和会话开起来时记的不一样，说明服务（或电脑）重启过。"""
    return host.studio.tmux('display-message', '-p', '#{start_time}', check=False)


def _lost_to_restart(conn, w):
    S = host.studio
    was = S.meta_get(conn, f'tmuxboot:{w["camera_id"]}') if w['camera_id'] else None
    if not was:
        return False
    now = boot_id(conn)
    if not now or now == was:
        return False
    return bool(_resumable(S.camera(conn, w['camera_id']), w['cwd']))


def _check_bots(conn, alive):
    S = host.studio
    limit = S.cfg('producer_idle_minutes') * 60
    for c in S.rows(conn, 'SELECT * FROM cameras WHERE role=\'bot\' AND state IN ("running","idle")'):
        if _idle(c, alive) and time.time() - c['last_stop'] > limit and not _has_pending(conn, channel(c)):
            S.end_camera(conn, c['id'], 'offduty', '空闲超时')


def _busy(conn, bot_id):
    b = bots.get(conn, bot_id)
    if not b:
        return False
    c = bots.camera(conn, b)
    return bool(c and (c['state'] == 'queued' or c['last_active'] > c['last_stop']))


def _check_handover(conn):
    """worker 交了结果、bot 一直没交给机主：到点由系统交，保证做完的事回到机主面前。"""
    S = host.studio
    limit = S.cfg('item_handover_minutes') * 60
    for w in dbm.rows(conn, 'SELECT * FROM item_workers WHERE state="reported" AND reported_at<?', time.time() - limit):
        item = store.find(conn, w['item_id'])
        if not item or item['status'] in store.CLOSED or item['held'] or store.open_asks(conn, item['id']) \
                or of_item(conn, item['id'], ACTIVE_STATES) or _busy(conn, w['bot_id']):
            continue
        store.deliver(conn, item['id'], w['report'] or '做完了，请看', actor='system', reply_to=w['bot_id'],
                      key=f'handover:{w["n"]}')
        on_delivered(conn, store.get(conn, item['id']), 'system')


def _parse(at):
    try:
        return datetime.datetime.fromisoformat(at).timestamp()
    except (TypeError, ValueError):
        return None


def _check_waiting(conn):
    for item in store.items(conn, status='waiting'):
        if item['held']:
            continue
        w = item['wake'] or {}
        if w.get('type') == 'time':
            at = _parse(w.get('at'))
            if at is not None and at <= time.time():
                if item['type'] == 'routine' and item['bot_id'] in ('', store.MANAGER) and not of_item(conn, item['id'], ('waiting',)):
                    store.ask(conn, item['id'], f'到时间了：{item["title"]}', actor='system', kind='reminder',
                              options=['知道了', '明天再提醒'], recommended='知道了', meta=dict(effect='reminder'))
                else:
                    wake(conn, item, '到时间了', actor='system')
        elif w.get('type') == 'item':
            other = store.find(conn, w.get('id'))
            if not other or other['status'] in store.CLOSED:
                wake(conn, item, f'#{other["num"]} 结束了' if other else '等的事项不在了', actor='system')


def stalled(conn, now=None):
    """机主列表里没人在推进的 Task：没结束、没放着、没在等机主或外部、没有在干活或待交付的 worker、很久没动静。"""
    S = host.studio
    now = now or time.time()
    limit = S.cfg('item_stall_minutes') * 60
    out = []
    for item in store.items(conn, status='planned,working'):
        if not item['listed'] or item['held'] or item['film_id'] and item['seq_key']:
            continue
        if now - item['updated_at'] < limit or store.open_asks(conn, item['id']) \
                or of_item(conn, item['id'], OPEN_STATES) or _busy(conn, item['bot_id'] or store.MANAGER):
            continue
        out.append(item)
    return out


def _check_stalled(conn):
    """停住的合成一条交给麻薯接着派。同一件事停一次只报一次。"""
    fresh = []
    for item in stalled(conn):
        last = dbm.one(conn, 'SELECT MAX(id) n FROM item_events WHERE item_id=?', item['id'])['n']
        key = f'stall:{item["id"]}:{last}'
        if not dbm.one(conn, 'SELECT 1 x FROM hub_mail WHERE key=?', key):
            fresh.append((item, key))
    if not fresh:
        return
    body = '这些 Task 停住了、没人在推进，接着派（mashu task update <n> --bot …，或 mashu task msg <n> --to <bot> "…"）：\n' + \
        '\n'.join(f'- #{i["num"]} {i["title"]}（{i["bot_id"] or "还没有 bot"}）' for i, _ in fresh[:10])
    bus.send(conn, 'system', store.MANAGER, 'handoff', body, key=fresh[0][1])
    for item, key in fresh[1:]:
        conn.execute('INSERT OR IGNORE INTO hub_mail(ts, sender, recipient, type, item_id, text, key) VALUES(?,?,?,?,?,?,?)',
                     (dbm.now(), 'system', store.MANAGER, 'status', item['id'], '合并在同一条停滞提醒里', key))
    conn.commit()


def _next_occurrence(conn, item):
    """周期事项做完一次，排下一次。"""
    every = item['fields'].get('every') if item['type'] == 'routine' else ''
    if item['status'] != 'done' or not every:
        return
    base = datetime.datetime.now().astimezone()
    if every == 'month':
        nxt = base.replace(year=base.year + (base.month == 12), month=base.month % 12 + 1, day=min(base.day, 28))
    else:
        nxt = base + datetime.timedelta(days=1 if every == 'day' else 7)
    new = store.create(conn, title=item['title'], actor='system', type_id='routine', group=item['grp'], bot_id=item['bot_id'],
                       project=item['project'], fields=item['fields'], done_means=item['done_means'],
                       source='routine', source_key=f'{item["id"]}:next', listed=bool(item['listed']))
    if new['status'] == 'planned':
        store.wait(conn, new['id'], '下一次时间', dict(type='time', at=nxt.isoformat(timespec='seconds')), actor='system')


def tick(conn, alive):
    from . import proposals
    steps = (lambda x: _check_workers(x, alive), lambda x: _check_bots(x, alive), _check_handover, _check_waiting,
             _check_stalled, proposals.check_pending)
    for i, step in enumerate(steps):
        try:
            step(conn)
        except Exception as exc:
            if conn.in_transaction:
                conn.rollback()
            host.studio.log_event(conn, 'error', level='error', where=f'items.runtime.tick[{i}]',
                                  err=f'{type(exc).__name__}: {exc}', tb=traceback.format_exc()[-1500:])
