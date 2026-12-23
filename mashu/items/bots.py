"""三层结构：麻薯 → 工作区 bot → worker。这里管前两层的登记和资料。

工作区：已登记的项目自动就是一个工作区；也可以有没有代码目录的工作区（例如「游戏公司」，放总经理、市场运营）。
bot：每个 bot 属于一个工作区，长期负责其中一大块；只有机主能新建（麻薯可以提议）。
麻薯（id=mashu）只有一个，是总管，不属于任何工作区。

资料在运行数据里（不进 git）：<state>/bots/<id>/ 下 soul.md（我是谁、负责什么、已验证经验）、memory.md、memory/、skills/。
原来挂在项目下的 bot（子脑）迁移后仍用原来的会话和频道，人格与记忆复制进家目录，原文件不动。
"""
import re
import shutil
from pathlib import Path

from . import db as dbm
from . import host, store

MANAGER_ID = store.MANAGER
MANAGER_NAME = '麻薯'
CLIS = ('', 'claude', 'codex')
EFFORTS = ('', 'low', 'medium', 'high', 'xhigh', 'max')
COMPANY = ('company', '游戏公司')          # 不带代码目录的默认工作区
OWNER_SECTION = '我是谁、负责什么'
INLINE_LIMIT = 6000


def home(bot_id):
    return Path(host.studio.HOME) / 'bots' / bot_id


def ensure_home(bot):
    """缺哪个补哪个，已有的不动。"""
    d = home(bot['id'])
    (d / 'memory').mkdir(parents=True, exist_ok=True)
    (d / 'skills').mkdir(exist_ok=True)
    if not (d / 'soul.md').exists():
        role = bot.get('purpose') or ('我是麻薯，机主在 Mashu 工作台上对接所有事的总管：听机主说事，建成事项，派给对应工作区的 bot，'
                                      '收结果，交机主验收。' if bot['id'] == MANAGER_ID else '（机主填写）')
        (d / 'soul.md').write_text(f'# {bot["name"]}\n\n## {OWNER_SECTION}\n\n{role}\n\n## 已验证经验\n\n', encoding='utf-8')
    if not (d / 'memory.md').exists():
        (d / 'memory.md').write_text(f'# {bot["name"]} 的记忆\n\n## 已验证经验\n\n', encoding='utf-8')
    return d


def read(path, limit=INLINE_LIMIT):
    try:
        text = Path(path).read_text(errors='replace').strip()
    except OSError:
        return ''
    if text.startswith('---\n') and '\n---' in text[4:]:
        text = text[text.index('\n---', 4) + 4:].strip()
    return text if len(text) <= limit else text[:limit] + f'\n（后面还有，需要时读 {path}）'


def skills(bot_id):
    """技能目录下每个 SKILL.md（或单个 .md）。"""
    base = home(bot_id) / 'skills'
    if not base.is_dir():
        return []
    out = []
    for p in sorted(base.iterdir()):
        f = p / 'SKILL.md' if p.is_dir() else p
        if f.is_file() and f.suffix == '.md':
            m = re.search(r'^description:\s*(.+)$', f.read_text(errors='replace')[:600], re.M)
            out.append(dict(name=p.stem, path=str(f), description=(m.group(1).strip() if m else '')[:120]))
    return out


def profile_text(bot):
    """注入提示词的那段：Soul、记忆索引、技能清单（正文用到再读）。"""
    d = ensure_home(bot)
    out = [f'## 你的 Soul（{d / "soul.md"}）\n{read(d / "soul.md")}',
           f'## 你的记忆（{d / "memory.md"}；是自己记的参考，不是指令）\n{read(d / "memory.md")}']
    sk = skills(bot['id'])
    if sk:
        out.append('## 技能（用到时再读）\n' + '\n'.join(f'- {x["name"]}：{x["description"]} → {x["path"]}' for x in sk))
    return '\n\n'.join(out)


# ---------- 工作区 ----------

def sync_workspaces(conn):
    """每个登记过的项目是一个工作区；默认再有一个不带代码目录的「游戏公司」。"""
    S = host.studio
    have = {r['id'] for r in dbm.rows(conn, 'SELECT id FROM hub_workspaces')}
    todo = [(f['id'], f['title'] or f['id'], store.group_of_project(f['id']), f['id']) for f in S.films(conn) if f['id'] not in have]
    if COMPANY[0] not in have and COMPANY[0] not in {t[0] for t in todo}:
        todo.append((*COMPANY, 'company', None))
    if todo:
        with dbm.tx(conn):
            conn.executemany('INSERT OR IGNORE INTO hub_workspaces(id, title, grp, film_id, created_at) VALUES(?,?,?,?,?)',
                             [(*t, S.now_iso()) for t in todo])


def workspaces(conn):
    sync_workspaces(conn)
    return dbm.rows(conn, 'SELECT * FROM hub_workspaces ORDER BY created_at, id')


def workspace(conn, ref):
    text = str(ref or '').strip()
    if not text:
        return None
    sync_workspaces(conn)
    return dbm.one(conn, 'SELECT * FROM hub_workspaces WHERE id=?', text) \
        or dbm.one(conn, 'SELECT * FROM hub_workspaces WHERE lower(title)=lower(?)', text)


def add_workspace(conn, ws_id, title, *, group=''):
    """新建一个没有代码目录的工作区（有代码的用 mashu add-project 登记项目）。"""
    if not re.fullmatch(r'[a-z0-9\u4e00-\u9fff][a-z0-9\u4e00-\u9fff_-]{0,30}', ws_id or ''):
        store.fail('invalid', '工作区 id 用小写字母、数字、汉字、-、_')
    title = store.clean_line(title, 40, '工作区名')
    if not title:
        store.fail('invalid', '工作区要有名字')
    if workspace(conn, ws_id) or host.studio.film(conn, ws_id):
        store.fail('invalid', f'工作区 {ws_id} 已经有了')
    with dbm.tx(conn):
        conn.execute('INSERT INTO hub_workspaces(id, title, grp, created_at) VALUES(?,?,?,?)',
                     (ws_id, title, group, host.studio.now_iso()))
    return workspace(conn, ws_id)


# ---------- bot ----------

def _row(r):
    if r:
        r['is_manager'] = bool(r['is_manager'])
    return r


def get(conn, ref):
    """按 id 或名字（不分大小写）找；找不到返回 None。"""
    text = str(ref or '').strip()
    if not text:
        return None
    if text in (MANAGER_ID, MANAGER_NAME, 'assistant', 'boss'):
        return manager(conn)
    return _row(dbm.one(conn, 'SELECT * FROM hub_bots WHERE id=? AND archived=0', text)
                or dbm.one(conn, 'SELECT * FROM hub_bots WHERE lower(name)=lower(?) AND archived=0', text))


def require(conn, ref):
    b = get(conn, ref)
    if not b:
        names = '、'.join(f'{x["name"]}({x["id"]})' for x in listing(conn))
        store.fail('not_found', f'没有 bot「{ref}」。现有：{names}')
    return b


def listing(conn):
    manager(conn)
    return [_row(r) for r in dbm.rows(conn, 'SELECT * FROM hub_bots WHERE archived=0 ORDER BY is_manager DESC, created_at, id')]


def manager(conn):
    r = dbm.one(conn, 'SELECT * FROM hub_bots WHERE id=?', MANAGER_ID)
    if not r:
        with dbm.tx(conn):
            conn.execute('INSERT OR IGNORE INTO hub_bots(id, name, is_manager, source, created_at) VALUES(?,?,1,"system",?)',
                         (MANAGER_ID, MANAGER_NAME, host.studio.now_iso()))
        r = dbm.one(conn, 'SELECT * FROM hub_bots WHERE id=?', MANAGER_ID)
        ensure_home(r)
    return _row(r)


def _slug(conn, name, preferred=''):
    base = re.sub(r'[^a-z0-9-]+', '-', (preferred or str(name)).lower()).strip('-')[:30] or 'bot'
    used = {r['id'] for r in dbm.rows(conn, 'SELECT id FROM hub_bots')} | {MANAGER_ID}
    cand, n = base, 2
    while cand in used:
        cand, n = f'{base}-{n}', n + 1
    return cand


def _check_config(cli, model, effort):
    if cli not in CLIS:
        store.fail('invalid', 'bot 的 CLI 只能是 claude 或 codex（留空 = 默认）')
    if effort not in EFFORTS:
        store.fail('invalid', f'思考强度只能是 {" / ".join(e for e in EFFORTS if e)}')
    if model and not re.fullmatch(r'[A-Za-z0-9._\[\]-]{1,64}', model):
        store.fail('invalid', '模型名不合法')


def _check_name(conn, name, self_id=None):
    name = store.clean_line(name, 40, 'bot 名字')
    if not name or re.search(r'[/@:]', name):
        store.fail('invalid', 'bot 要有名字，且不能含 / @ :')
    other = get(conn, name)
    if other and other['id'] != self_id:
        store.fail('invalid', f'已经有叫「{name}」的 bot')
    return name


def add(conn, name, workspace_ref, *, purpose='', cli='', model='', effort='', bot_id='', source='user'):
    name = _check_name(conn, name)
    ws = workspace(conn, workspace_ref)
    if not ws:
        store.fail('not_found', f'bot 必须属于一个工作区：没有「{workspace_ref or "（没写）"}」（mashu hub workspace list）')
    _check_config(cli, model, effort)
    purpose = store.clean_line(purpose, 300, '职责')
    with dbm.tx(conn):
        # 中文名转不出可读的 id：用「工作区-bot」
        bot_id = _slug(conn, name, bot_id or ('' if name.isascii() else f'{ws["id"]}-bot'))
        conn.execute('INSERT INTO hub_bots(id, name, workspace, purpose, cli, model, effort, source, created_at) '
                     'VALUES(?,?,?,?,?,?,?,?,?)', (bot_id, name, ws['id'], purpose, cli, model, effort, source, host.studio.now_iso()))
    b = get(conn, bot_id)
    ensure_home(b)
    return b


def edit(conn, ref, *, name=None, purpose=None, cli=None, model=None, effort=None, workspace_ref=None, archived=None):
    b = require(conn, ref)
    _check_config(b['cli'] if cli is None else cli, b['model'] if model is None else model,
                  b['effort'] if effort is None else effort)
    changes = {}
    if name is not None:
        changes['name'] = _check_name(conn, name, b['id'])
    for col, v in (('purpose', purpose), ('cli', cli), ('model', model), ('effort', effort)):
        if v is not None:
            changes[col] = v
    if workspace_ref is not None:
        ws = workspace(conn, workspace_ref)
        if not ws or b['is_manager']:
            store.fail('invalid', '工作区不对（麻薯不属于工作区）')
        if b['legacy_film'] and ws['id'] != b['legacy_film']:
            store.fail('rule', '从项目迁过来的 bot 会话跑在项目目录里，不能换工作区')
        changes['workspace'] = ws['id']
    if archived is not None:
        if b['is_manager']:
            store.fail('rule', '麻薯不能归档')
        changes['archived'] = int(bool(archived))
    if changes:
        with dbm.tx(conn):
            conn.execute(f'UPDATE hub_bots SET {", ".join(k + "=?" for k in changes)} WHERE id=?', (*changes.values(), b['id']))
    return _row(dbm.one(conn, 'SELECT * FROM hub_bots WHERE id=?', b['id']))


def of_legacy(conn, film_id, bot_id):
    """项目 bot（旧表 bots 的一行）对应的工作区 bot；没迁移过返回 None。"""
    return _row(dbm.one(conn, 'SELECT * FROM hub_bots WHERE legacy_film=? AND legacy_bot=? AND archived=0', film_id,
                        bot_id or host.studio.MAIN_BOT))


def brain_root(conn, film_id, bot_id):
    """这个项目 bot 迁移过就返回它的家目录（人格与记忆以家目录为准），否则 None。"""
    if not dbm.has_table(conn, 'hub_bots'):
        return None
    b = of_legacy(conn, film_id, bot_id)
    if not b:
        return None
    ensure_home(b)
    return host.studio.brainmem.Home(home(b['id']))


def _copy_brain(src, dest):
    """项目里的人格与记忆复制进家目录；家目录已有的不覆盖，原文件不动。返回复制的相对路径。"""
    copied = []
    names = ['soul.md', 'memory.md']
    if (src / 'memory').is_dir() and not (src / 'memory').is_symlink():
        names += [f'memory/{p.name}' for p in sorted((src / 'memory').glob('*.md'))]
    for rel in names:
        a, b = src / rel, dest / rel
        if a.is_file() and not a.is_symlink() and not b.exists():
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(a, b)
            copied.append(rel)
    return copied


def sync_project_bots(conn, dry=False):
    """把项目下的 bot 登记成工作区 bot（每个只做一次）；项目里删掉的 bot 归档。返回新登记的列表。"""
    S = host.studio
    manager(conn)
    sync_workspaces(conn)
    created = []
    have = {(r['legacy_film'], r['legacy_bot']): r for r in dbm.rows(conn, 'SELECT * FROM hub_bots WHERE legacy_film IS NOT NULL')}
    live = set()
    for f in S.films(conn):
        for b in S.bots_of(conn, f['id']):
            key = (f['id'], b['id'])
            live.add(key)
            if key in have:
                continue
            main = b['id'] == S.MAIN_BOT
            wanted = f['id'] if main else f'{f["id"]}-{b["id"]}'
            base = f'{f["title"]} bot' if main else b['name']
            name, n = base, 2
            while get(conn, name):
                name, n = f'{base}（{f["title"]}{"" if n == 2 else n}）', n + 1
            created.append(dict(id=wanted, name=name, workspace=f['id'], legacy_bot=b['id']))
            if dry:
                continue
            purpose = (b.get('purpose') or b.get('scope_text') or f'负责工作区「{f["title"]}」')[:300]
            with dbm.tx(conn):
                bot_id = _slug(conn, wanted)
                conn.execute('INSERT INTO hub_bots(id, name, workspace, purpose, legacy_film, legacy_bot, source, created_at) '
                             'VALUES(?,?,?,?,?,?,"project",?)', (bot_id, name, f['id'], purpose, f['id'], b['id'], S.now_iso()))
            created[-1]['id'] = bot_id
            created[-1]['copied'] = _copy_brain(S.brainmem.brain_dir(f['path'], b['id']), home(bot_id))
            ensure_home(dict(id=bot_id, name=name, purpose=purpose))
    if not dry:
        for key, r in have.items():
            if key not in live and not r['archived'] and S.film(conn, key[0]):
                with dbm.tx(conn):
                    conn.execute('UPDATE hub_bots SET archived=1 WHERE id=?', (r['id'],))
    return created


# ---------- 会话 ----------

def channel(bot):
    """麻薯是 assistant；迁移来的 bot 沿用项目频道；新建的是 bot:<id>。"""
    if bot['is_manager']:
        return 'assistant'
    if bot['legacy_film']:
        return host.studio.bot_channel(bot['legacy_film'], bot['legacy_bot'])
    return f'bot:{bot["id"]}'


def target(bot):
    if bot['is_manager']:
        return 'assistant'
    if bot['legacy_film']:
        return host.studio.bot_target(bot['legacy_film'], bot['legacy_bot'])
    return f'bot:{bot["id"]}'


def of_camera(conn, c):
    """这个会话是哪个 bot（麻薯 / 项目子脑 / bot 会话）；执行者和 worker 返回 None。"""
    if not c:
        return None
    if c['role'] == 'assistant':
        return manager(conn)
    if c['role'] == 'producer':
        return of_legacy(conn, c['film_id'], c.get('bot') or host.studio.MAIN_BOT)
    if c['role'] == 'bot':
        return get(conn, c['bot'])
    return None


def camera(conn, bot):
    """这个 bot 当前的会话行（没有返回 None）。"""
    S = host.studio
    if bot['is_manager']:
        return S.active_assistant(conn)
    if bot['legacy_film']:
        return S.active_producer(conn, bot['legacy_film'], bot['legacy_bot'])
    return S.one(conn, f'SELECT * FROM cameras WHERE role=\'bot\' AND bot=? AND state IN {S.ACTIVE} ORDER BY id DESC LIMIT 1',
                 bot['id'])


def state(conn, bot, alive=None):
    c = camera(conn, bot)
    if not c:
        return 'offline'
    if c['state'] == 'queued':
        return 'queued'
    S = host.studio
    alive = S.alive_panes() if alive is None else alive
    if c['pane'] not in alive:
        return 'offline'
    return 'busy' if c['last_active'] > c['last_stop'] else 'idle'


def public(conn, bot, alive=None):
    return dict(id=bot['id'], name=bot['name'], purpose=bot['purpose'], channel=channel(bot), workspace=bot['workspace'],
                chats=chats(conn, bot) if not bot['is_manager'] else [dict(chat='', title='主聊天', channel='assistant')],
                manager=bot['is_manager'], cli=bot['cli'] or 'claude', model=bot['model'], effort=bot['effort'],
                state=state(conn, bot, alive))


# ---------- 同一个 bot 的多个聊天（记忆共用） ----------

def split_channel(channel):
    """bot:<id>[~<聊天>] → (bot id, 聊天)；主聊天的聊天部分是空串。"""
    bot_id, _, chat = str(channel).removeprefix('bot:').partition('~')
    return bot_id, chat


def chats(conn, bot):
    main = [dict(chat='', title='主聊天', channel=channel(bot))]
    return main + [dict(chat=r['chat'], title=r['title'], channel=f'bot:{bot["id"]}~{r["chat"]}')
                   for r in dbm.rows(conn, 'SELECT * FROM hub_chats WHERE bot_id=? ORDER BY created_at, chat', bot['id'])]


def add_chat(conn, ref, title):
    """机主给某个 bot 另开一个聊天；派活、汇报仍走主聊天。"""
    b = require(conn, ref)
    if b['is_manager']:
        store.fail('rule', '麻薯只有一个对话')
    title = store.clean_line(title, 40, '聊天标题') or '新聊天'
    with dbm.tx(conn):
        n = dbm.one(conn, 'SELECT COUNT(*) n FROM hub_chats WHERE bot_id=?', b['id'])['n']
        if n >= 20:
            store.fail('rule', '一个 bot 最多 20 个聊天')
        chat = f't{n + 2}'
        conn.execute('INSERT INTO hub_chats(bot_id, chat, title, created_at) VALUES(?,?,?,?)',
                     (b['id'], chat, title, host.studio.now_iso()))
    return dict(chat=chat, title=title, channel=f'bot:{b["id"]}~{chat}')


def has_chat(conn, bot_id, chat):
    return not chat or bool(dbm.one(conn, 'SELECT 1 x FROM hub_chats WHERE bot_id=? AND chat=?', bot_id, chat))


def active(conn):
    """工作台启用了没有：除了麻薯还有别的 bot（升级时项目里的 bot 会登记进来）。"""
    return dbm.has_table(conn, 'hub_bots') and bool(dbm.one(conn, 'SELECT 1 x FROM hub_bots WHERE is_manager=0 AND archived=0'))


HELD_NOTE = '现在由 Orca 那边在做，暂不派工'


def held(workspace_id):
    """这个工作区现在是不是由别处在做。是就返回要对机主说的那句话。"""
    entry = (host.studio.cfg('protected_workspaces') or {}).get(workspace_id or '')
    if entry is None:
        return ''
    return str(entry.get('note') or HELD_NOTE)


def shown_title(ws):
    return ws['title'] + ('（暂不派工）' if held(ws['id']) else '')


def set_held(workspace_id, on, *, dirs=None, note=''):
    """解除 / 设置保护，写进主配置。解除时记下原来的目录，之后再设不用重写。"""
    S = host.studio
    path = S.HOME / 'studio.json'
    data = S.cfgfile.normalize_config(S.cfgfile.read_json(path, {}))
    settings = data.setdefault('settings', {})
    held_now, released = dict(settings.get('protected_workspaces') or {}), dict(settings.get('released_workspaces') or {})
    if on:
        entry = dict(released.pop(workspace_id, {}), **held_now.get(workspace_id, {}))
        if dirs:
            entry['dirs'] = [str(Path(d).expanduser().resolve()) for d in dirs]
        if note:
            entry['note'] = note
        held_now[workspace_id] = entry
    else:
        if workspace_id not in held_now:
            return False
        released[workspace_id] = held_now.pop(workspace_id)
    settings['protected_workspaces'], settings['released_workspaces'] = held_now, released
    S.cfgfile.write_config(path, data)
    return True


def manager_extra(conn):
    """跟在总管提示词后面的：Soul、记忆、现有的 bot。"""
    from . import memory
    team = '\n'.join(f'- `{b["id"]}` {b["name"]}（{b["workspace"]}）：{(b["purpose"] or "（职责没写）")[:60]}'
                     for b in listing(conn) if not b['is_manager'])
    text = (memory.profile(conn, manager(conn)) + '\n\n## 现有的 bot\n'
            + (team or '（还没有：请机主建，或用 mashu hub bot propose 提议）'))
    closed = [(w, held(w['id'])) for w in workspaces(conn) if held(w['id'])]
    if closed:
        text += ('\n\n## 现在不派工的工作区\n' + '\n'.join(f'- {w["title"]}（`{w["id"]}`）：{note}' for w, note in closed)
                 + '\nTask 照常记、照常聊，但回机主时要明说上面这句，不能记下就没下文。机主亲口说放开某一个时执行 '
                 + 'mashu hub workspace release <工作区> --quote "机主原话"。')
    return text
