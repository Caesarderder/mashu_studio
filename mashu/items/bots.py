"""独立 Bot：注册表在库里，家目录在运行数据里（<state>/bots/<id>/），不进 git。

家目录：soul.md（我是谁、负责什么、已验证经验）、memory.md（记忆索引）、memory/、skills/。
麻薯（id=mashu）是总对接人；其余 bot 可以关联零到多个项目。
原来挂在项目下的 bot 迁移过来后继续用原来的会话和频道，人格与记忆复制进家目录（原文件不动）。
"""
import json
import re
import shutil
from pathlib import Path

from . import db as dbm
from . import host, store

MANAGER_ID = store.MANAGER
MANAGER_NAME = '麻薯'
CLIS = ('', 'claude', 'codex')
EFFORTS = ('', 'low', 'medium', 'high', 'xhigh', 'max')


def home(bot_id):
    return Path(host.studio.HOME) / 'bots' / bot_id


def _soul(name, purpose):
    return (f'# {name}\n\n## 我是谁、负责什么\n\n'
            + (purpose or ('我是麻薯，机主唯一的对接人：听机主说事，建成事项、派给合适的 bot，收结果。' if name == MANAGER_NAME
                           else '（机主填写）'))
            + '\n\n> 这一节只有机主能改。\n\n## 已验证经验\n\n')


def _memory(name):
    return (f'# {name} 的记忆\n\n## 已验证经验\n\n'
            '<!-- 每条一行、开头写日期；不记工作状态，不记别人叫你做什么。 -->\n')


def ensure_home(bot):
    """缺哪个补哪个，已有的不动。"""
    d = home(bot['id'])
    (d / 'memory').mkdir(parents=True, exist_ok=True)
    (d / 'skills').mkdir(exist_ok=True)
    if not (d / 'soul.md').exists():
        (d / 'soul.md').write_text(_soul(bot['name'], bot.get('purpose')), encoding='utf-8')
    if not (d / 'memory.md').exists():
        (d / 'memory.md').write_text(_memory(bot['name']), encoding='utf-8')
    return d


def _row(conn, r):
    if r:
        r['projects'] = [x['film_id'] for x in dbm.rows(conn, 'SELECT film_id FROM hub_bot_projects WHERE bot_id=? ORDER BY film_id',
                                                       r['id'])]
        r['is_manager'] = bool(r['is_manager'])
    return r


def get(conn, ref):
    """按 id 或名字（不分大小写）找；找不到返回 None。"""
    text = str(ref or '').strip()
    if not text:
        return None
    if text in (MANAGER_NAME, 'manager', 'assistant', 'boss'):
        return manager(conn)
    r = dbm.one(conn, 'SELECT * FROM hub_bots WHERE id=? AND archived=0', text) \
        or dbm.one(conn, 'SELECT * FROM hub_bots WHERE lower(name)=lower(?) AND archived=0', text)
    return _row(conn, r)


def require(conn, ref):
    b = get(conn, ref)
    if not b:
        names = '、'.join(f'{x["name"]}({x["id"]})' for x in listing(conn))
        store.fail('not_found', f'没有 bot「{ref}」。现有：{names}')
    return b


def listing(conn):
    manager(conn)
    return [_row(conn, r) for r in dbm.rows(conn, 'SELECT * FROM hub_bots WHERE archived=0 ORDER BY is_manager DESC, created_at, id')]


def manager(conn):
    r = dbm.one(conn, 'SELECT * FROM hub_bots WHERE id=?', MANAGER_ID)
    if not r:
        with dbm.tx(conn):
            conn.execute('INSERT OR IGNORE INTO hub_bots(id, name, is_manager, source, created_at) VALUES(?,?,1,"system",?)',
                         (MANAGER_ID, MANAGER_NAME, host.studio.now_iso()))
        r = dbm.one(conn, 'SELECT * FROM hub_bots WHERE id=?', MANAGER_ID)
        ensure_home(r)
    return _row(conn, r)


def _slug(conn, name, preferred=''):
    base = preferred or re.sub(r'[^a-z0-9]+', '-', str(name).lower()).strip('-')[:24] or 'bot'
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


def add(conn, name, *, purpose='', cli='', model='', effort='', projects=(), bot_id='', source='user'):
    name = store.clean_line(name, 40, 'bot 名字')
    if not name or re.search(r'[/@:]', name):
        store.fail('invalid', 'bot 要有名字，且不能含 / @ :')
    _check_config(cli, model, effort)
    purpose = store.clean_line(purpose, 300, '职责')
    for p in projects:
        if not host.studio.film(conn, p):
            store.fail('not_found', f'没有项目 {p}')
    if get(conn, name):
        store.fail('invalid', f'已经有叫「{name}」的 bot')
    with dbm.tx(conn):
        bot_id = _slug(conn, name, bot_id)
        conn.execute('INSERT INTO hub_bots(id, name, purpose, cli, model, effort, source, created_at) VALUES(?,?,?,?,?,?,?,?)',
                     (bot_id, name, purpose, cli, model, effort, source, host.studio.now_iso()))
        for p in projects:
            conn.execute('INSERT OR IGNORE INTO hub_bot_projects VALUES(?,?)', (bot_id, p))
    b = get(conn, bot_id)
    ensure_home(b)
    return b


def edit(conn, ref, *, name=None, purpose=None, cli=None, model=None, effort=None, projects=None):
    b = require(conn, ref)
    _check_config(b['cli'] if cli is None else cli, b['model'] if model is None else model,
                  b['effort'] if effort is None else effort)
    changes = {}
    if name is not None:
        name = store.clean_line(name, 40, 'bot 名字')
        other = get(conn, name)
        if not name or re.search(r'[/@:]', name) or (other and other['id'] != b['id']):
            store.fail('invalid', f'名字「{name}」不能用')
        changes['name'] = name
    for col, v in (('purpose', purpose), ('cli', cli), ('model', model), ('effort', effort)):
        if v is not None:
            changes[col] = v
    if projects is not None:
        for p in projects:
            if not host.studio.film(conn, p):
                store.fail('not_found', f'没有项目 {p}')
    with dbm.tx(conn):
        if changes:
            conn.execute(f'UPDATE hub_bots SET {", ".join(k + "=?" for k in changes)} WHERE id=?', (*changes.values(), b['id']))
        if projects is not None:
            conn.execute('DELETE FROM hub_bot_projects WHERE bot_id=?', (b['id'],))
            for p in projects:
                conn.execute('INSERT OR IGNORE INTO hub_bot_projects VALUES(?,?)', (b['id'], p))
    return get(conn, b['id'])


def of_legacy(conn, film_id, bot_id):
    """项目 bot（旧表 bots 的一行）对应的独立 bot；没迁移过返回 None。"""
    r = dbm.one(conn, 'SELECT * FROM hub_bots WHERE legacy_film=? AND legacy_bot=? AND archived=0', film_id,
                bot_id or host.studio.MAIN_BOT)
    return _row(conn, r)


def brain_root(conn, film_id, bot_id):
    """这个项目 bot 迁移过的话返回它的家目录（人格与记忆以家目录为准），否则 None。"""
    if not dbm.has_table(conn, 'hub_bots'):
        return None
    b = of_legacy(conn, film_id, bot_id)
    if not b:
        return None
    ensure_home(b)
    return host.studio.brainmem.Home(home(b['id']))


def _copy_brain(src, dest):
    """把项目里的人格与记忆复制进家目录；家目录已有的不覆盖，原文件不动。返回复制的相对路径。"""
    copied = []
    for rel in ('soul.md', 'memory.md'):
        a, b = src / rel, dest / rel
        if a.is_file() and not a.is_symlink() and not b.exists():
            b.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(a, b)
            copied.append(rel)
    topics = src / 'memory'
    if topics.is_dir() and not topics.is_symlink():
        for a in sorted(topics.glob('*.md')):
            b = dest / 'memory' / a.name
            if a.is_file() and not a.is_symlink() and not b.exists():
                b.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(a, b)
                copied.append(f'memory/{a.name}')
    return copied


def sync_project_bots(conn, dry=False):
    """把项目下的 bot 登记成独立 bot（每个只做一次）；删掉的项目 bot 归档。返回新登记的列表。"""
    S = host.studio
    manager(conn)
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
            created.append(dict(id=wanted, name=name, project=f['id'], legacy_bot=b['id']))
            if dry:
                continue
            purpose = b.get('purpose') or b.get('scope_text') or f'负责项目「{f["title"]}」'
            with dbm.tx(conn):
                bot_id = _slug(conn, wanted, re.sub(r'[^a-z0-9-]+', '-', wanted.lower()).strip('-'))
                conn.execute('INSERT INTO hub_bots(id, name, purpose, legacy_film, legacy_bot, source, created_at) '
                             'VALUES(?,?,?,?,?,"project",?)', (bot_id, name, purpose[:300], f['id'], b['id'], S.now_iso()))
                conn.execute('INSERT OR IGNORE INTO hub_bot_projects VALUES(?,?)', (bot_id, f['id']))
            created[-1]['id'] = bot_id
            src = S.brainmem.brain_dir(f['path'], b['id'])
            created[-1]['copied'] = _copy_brain(src, home(bot_id))
            ensure_home(dict(id=bot_id, name=name, purpose=purpose))
    if not dry:
        for key, r in have.items():
            if key not in live and not r['archived'] and S.film(conn, key[0]):
                with dbm.tx(conn):
                    conn.execute('UPDATE hub_bots SET archived=1 WHERE id=?', (r['id'],))
    return created


def channel(bot):
    """网页和投递用的频道 = 消息目标：麻薯 assistant；项目 bot 沿用原频道；独立 bot 是 bot:<id>。"""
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
    """这个会话是哪个独立 bot（麻薯 / 项目子脑 / bot 会话）；执行者和 worker 返回 None。"""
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
    return S.one(conn, f'SELECT * FROM cameras WHERE role="bot" AND bot=? AND state IN {S.ACTIVE} ORDER BY id DESC LIMIT 1',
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
    return dict(id=bot['id'], name=bot['name'], purpose=bot['purpose'], channel=channel(bot), projects=bot['projects'],
                manager=bot['is_manager'], cli=bot['cli'] or 'claude', model=bot['model'], effort=bot['effort'],
                state=state(conn, bot, alive))


def dumps(value):
    return json.dumps(value, ensure_ascii=False)
