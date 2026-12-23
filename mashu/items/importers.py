"""从 Orca 和 Task Workbench 一次性导入。来源一律只读；默认只预演，--apply 才写；重复执行不会重复。

- 每个 Orca Bot 对应一个工作区 bot（名叫「麻薯」的那个并进麻薯）：Soul → 「我是谁、负责什么」，记忆 → 记忆，技能 → 技能。
- Orca 专属的规则和命令、依赖旧插件的技能、含敏感信息的行不导入，并列出剔除了什么（敏感内容只报类别和位置）。
- 事项进「全部记录」，不自动进机主的 Task 列表；旧系统里的「等你处理 / 等外部」不会变成现在的待办。
"""
import hashlib
import json
import re
import sqlite3
import subprocess
from pathlib import Path

from . import bots, db as dbm, memory, store, types
from . import host

# 只剔命令和机制：正文里单纯提到这个产品名（项目历史）保留
ORCA_RX = re.compile(r'(?i)(\borca\s+(-|[a-z]{2,})|\bORCA_[A-Z_]+|~/\.orca|/\.orca/|\borchestration\b|\bhome chat\b|'
                     r'\bbot (item|post|reply|chats?)\b|worker[-_](start|done|read|stop)|--dispatch-id|--task-id|'
                     r'\borca\s*(事项|技能|插件|会话|工作区|侧栏|主脑|邮件)|(用|在|通过)\s*orca\b)')
PLUGIN_SKILLS = re.compile(r'(?i)^(orca.*|mashu-home|mashu-cli|homechat|task-workbench|computer-use|linear-tickets)$')
TEXT_SUFFIXES = {'.md', '.txt', '.sh', '.py', '.json', '.yaml', '.yml', '.js'}
SKILL_FILE_MAX = 200 * 1024
DONE_STATES = {'done', 'completed', '完成', '已完成'}
CANCEL_STATES = {'canceled', 'cancelled', 'dismissed', '已取消'}


# ---------- 清洗 ----------

def scrub(text, where, removed):
    """只去敏感内容（事项是机主的历史，内容原样保留）。"""
    out = []
    for n, line in enumerate(text.split('\n'), 1):
        label = next((label for label, rx in memory._SENSITIVE if rx.search(line)), '')
        if label:
            removed.append(dict(where=f'{where}:{n}', why=f'敏感内容（{label}）', text=''))
        else:
            out.append(line)
    return '\n'.join(out).strip()


def clean(text, where, removed):
    """Bot 的设定、记忆和技能：按行剔除 Orca 的命令、机制和敏感内容。代码块里只要有一行命中，整块去掉。"""
    out, block, fence = [], [], None

    def flush():
        hits = [l for _, l in block if ORCA_RX.search(l)]
        if hits:
            removed.append(dict(where=f'{where}:{block[0][0]}', why='Orca 专属命令（整段代码块）', text=hits[0].strip()[:120]))
        else:
            out.extend(l for _, l in block)

    for n, line in enumerate(text.split('\n'), 1):
        label = next((label for label, rx in memory._SENSITIVE if rx.search(line)), '')
        if label:
            removed.append(dict(where=f'{where}:{n}', why=f'敏感内容（{label}）', text=''))
            continue
        if line.lstrip().startswith('```'):
            if fence is None:
                fence, block = True, [(n, line)]
            else:
                block.append((n, line))
                flush()
                fence, block = None, []
            continue
        if fence:
            block.append((n, line))
        elif ORCA_RX.search(line):
            removed.append(dict(where=f'{where}:{n}', why='Orca 专属规则', text=line.strip()[:120]))
        else:
            out.append(line)
    if fence:
        flush()
    return re.sub(r'\n{3,}', '\n\n', '\n'.join(out)).strip()


def _body(text):
    """去掉 frontmatter 和最外层标题，其余标题降一级，好放进现成的分节里。"""
    if text.startswith('---\n') and '\n---' in text[4:]:
        text = text[text.index('\n---', 4) + 4:]
    text = re.sub(r'\A\s*# [^\n]*\n', '', text)
    return re.sub(r'(?m)^(#{1,5}) ', r'#\1 ', text).strip()


def _read(path):
    try:
        return path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return ''


def _slug(text):
    """工作区 / 归类 id：小写字母、数字、汉字。"""
    s = re.sub(r'[^a-z0-9\u4e00-\u9fff]+', '-', text.lower()).strip('-')[:24]
    return s or 'x' + hashlib.sha1(text.encode()).hexdigest()[:6]


def _bot_id(name, folder):
    ascii_name = re.sub(r'[^a-z0-9]+', '-', name.lower()).strip('-')
    return ascii_name if re.fullmatch(r'[a-z0-9-]+', name.lower().replace('_', '-')) else re.sub(r'[^a-z0-9]+', '-', folder.lower())


def mapped(conn, source, key):
    r = dbm.one(conn, 'SELECT target FROM item_imports WHERE source=? AND key=?', source, key)
    return r['target'] if r else None


def remember(conn, source, key, target):
    conn.execute('INSERT OR IGNORE INTO item_imports(source, key, target, ts) VALUES(?,?,?,?)', (source, key, target, dbm.now()))
    conn.commit()


# ---------- Orca 的 bot ----------

def place(conn, name, overrides):
    """这个 Orca Bot 放到哪个工作区。返回 ('manager'|工作区 id, 新工作区要用的 (标题, 归类) 或 None)。"""
    if name in overrides:
        target = overrides[name]
        if target == 'manager':
            return target, None
        return target, None if bots.workspace(conn, target) else (target, '')
    if name == '麻薯':
        return 'manager', None
    bare = re.sub(r'^(w|h|cg)_', '', name)
    for f in host.studio.films(conn):
        if bare.lower() == f['id'].lower() or bare.lower() in re.split(r'[/\s·]+', str(f.get('title', '')).lower()):
            return f['id'], None
    if name.startswith('cg_'):
        if re.search(r'(?i)ceo|engineer|市场|运营|总经理|行政', bare):
            return 'company', None
        return f'game-{_slug(bare)}', (bare, f'studio.{_slug(bare)}')
    slug = _slug(bare)
    return slug, None if bots.workspace(conn, slug) else (bare, '')


def plan_bot(conn, folder, overrides):
    """一个 Orca Bot 目录 → 导入计划（不写任何东西）。"""
    try:
        meta = json.loads((folder / 'bot.json').read_text())
    except (OSError, ValueError):
        return None
    name = meta.get('name') or folder.name
    removed, files, skipped = [], [], []
    workspace, create = place(conn, name, overrides)
    soul = clean(_read(folder / 'SOUL.md'), f'{name}/SOUL.md', removed)
    if soul:
        files.append(dict(source='SOUL.md', target='soul.md', text=_body(soul)))
    mem = clean(_read(folder / 'MEMORY.md'), f'{name}/MEMORY.md', removed)
    if mem:
        files.append(dict(source='MEMORY.md', target='memory.md', text=_body(mem)))
    topics = folder / 'memory'
    if topics.is_dir() and not topics.is_symlink():
        for p in sorted(topics.rglob('*.md')):
            if p.is_symlink() or not p.is_file():
                continue
            rel = p.relative_to(topics).as_posix()
            text = clean(_read(p), f'{name}/memory/{rel}', removed)
            if not text:
                skipped.append(dict(source=f'memory/{rel}', why='剔除后是空的'))
                continue
            stem = re.sub(r'[^a-z0-9_\-一-龥]+', '-', p.relative_to(topics).with_suffix('').as_posix().lower()).strip('-')[:40]
            files.append(dict(source=f'memory/{rel}', target=f'memory/{stem}.md', text=text))
    skills = folder / 'skills'
    if skills.is_dir():
        for d in sorted(p for p in skills.iterdir() if p.is_dir()):
            if PLUGIN_SKILLS.match(d.name):
                skipped.append(dict(source=f'skills/{d.name}', why='Orca / 旧插件专用的技能'))
                continue
            for p in sorted(d.rglob('*')):
                rel = p.relative_to(skills).as_posix()
                if p.is_symlink() or not p.is_file():
                    continue
                if p.suffix.lower() not in TEXT_SUFFIXES or p.stat().st_size > SKILL_FILE_MAX:
                    skipped.append(dict(source=f'skills/{rel}', why='不是文本文件或超过 200 KB'))
                    continue
                raw = _read(p)
                if p.suffix.lower() == '.md':
                    text = clean(raw, f'{name}/skills/{rel}', removed)
                elif any(rx.search(raw) for _, rx in memory._SENSITIVE) or ORCA_RX.search(raw):
                    skipped.append(dict(source=f'skills/{rel}', why='脚本里有 Orca 调用或敏感内容'))
                    continue
                else:
                    text = raw
                if text:
                    files.append(dict(source=f'skills/{rel}', target=f'skills/{rel}', text=text))
    for extra in ('AGENTS.md', 'CLAUDE.md'):
        if (folder / extra).is_file():
            skipped.append(dict(source=extra, why='Orca 生成的运行说明'))
    cli = meta.get('agent') if meta.get('agent') in ('claude', 'codex') else ''
    bot_id = bots.MANAGER_ID if workspace == 'manager' else _bot_id(name, folder.name)
    return dict(name=name, folder=folder.name, bot_id=bot_id, workspace=workspace, new_workspace=create, cli=cli,
                files=files, removed=removed, skipped=skipped, already=bool(mapped(conn, 'orca-bot', folder.name)))


def apply_bot(conn, plan):
    if plan['already']:
        return False
    if plan['workspace'] == 'manager':
        bot = bots.manager(conn)
    else:
        if plan['new_workspace'] and not bots.workspace(conn, plan['workspace']):
            title, group = plan['new_workspace']
            if group and not any(g['id'] == group for g in store.groups()):
                store.add_group(group, title, parent='studio')
            bots.add_workspace(conn, plan['workspace'], title or plan['workspace'], group=group)
        bot = bots.get(conn, plan['bot_id'])
        if not bot:
            name = plan['name']
            if bots.get(conn, name):
                name = f'{name}（导入）'
            soul = next((f['text'] for f in plan['files'] if f['target'] == 'soul.md'), '')
            purpose = re.sub(r'[#*\s>-]+', ' ', soul).strip()[:200]
            bot = bots.add(conn, name, plan['workspace'], purpose=purpose, cli=plan['cli'], bot_id=plan['bot_id'], source='orca')
    home = bots.ensure_home(bot)
    memory.capture(conn, bot['id'])
    heading = f'导入的设定（{plan["name"]}）'
    for f in plan['files']:
        if f['target'] == 'soul.md':
            if plan['workspace'] == 'manager':      # 麻薯自己的职责已经写好，旧设定作为经验附上
                memory.change(conn, bot['id'], 'soul.md', lambda old: old.rstrip() + f'\n\n### {heading}\n\n{f["text"]}\n',
                              actor='system', source='owner', reason='从旧系统导入')
            else:
                text = f'# {bot["name"]}\n\n## {bots.OWNER_SECTION}\n\n{f["text"]}\n\n## {memory.EXPERIENCE}\n\n'
                memory.change(conn, bot['id'], 'soul.md', lambda old, text=text: text, actor='system', source='owner',
                              reason='从旧系统导入')
        elif f['target'] == 'memory.md':
            memory.change(conn, bot['id'], 'memory.md', lambda old, f=f: old.rstrip() + f'\n\n### {heading}\n\n{f["text"]}\n',
                          actor='system', source='owner', reason='从旧系统导入')
        elif f['target'].startswith('memory/'):
            if not (home / f['target']).exists():
                memory.change(conn, bot['id'], f['target'], lambda old, f=f: f['text'] + '\n', actor='system', source='owner',
                              reason='从旧系统导入')
        else:
            dest = home / f['target']
            if home.resolve() in dest.resolve().parents and not dest.exists():
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_text(f['text'] + '\n', encoding='utf-8')
    remember(conn, 'orca-bot', plan['folder'], bot['id'])
    return True


# ---------- Orca 事项 ----------

def orca_json(*args):
    """只读调用 orca CLI（只在导入时）。"""
    r = subprocess.run(['orca', *args, '--json'], capture_output=True, text=True, timeout=120)
    data = json.loads(r.stdout or '{}')
    if not data.get('ok'):
        raise RuntimeError(f'orca {" ".join(args[:3])} 失败：{(data.get("error") or {}).get("message") or r.stderr[-200:]}')
    return data['result']


def orca_items(bot_names):
    out = []
    for name in bot_names:
        cursor = None
        for _ in range(200):
            res = orca_json('bot', 'item', 'list', '--bot', name, '--all', '--limit', '100', *(['--cursor', cursor] if cursor else []))
            out += [dict(x, _bot=name) for x in res.get('items') or []]
            cursor = res.get('nextCursor')
            if not cursor:
                break
    return out


def _text(value):
    if isinstance(value, dict):
        value = value.get('text') or value.get('question') or value.get('note') or value.get('reason') or ''
    return str(value or '').strip()


def _stamp(value):
    """毫秒 / 秒时间戳或 ISO 字符串 → 秒。"""
    if isinstance(value, (int, float)):
        return value / 1000 if value > 1e11 else float(value)
    try:
        import datetime
        return datetime.datetime.fromisoformat(str(value).replace('Z', '+00:00')).timestamp()
    except ValueError:
        return None


def plan_orca_item(conn, raw, bot_ids, removed):
    uid = str(raw.get('uid') or raw.get('id') or '')
    if not uid:
        return None
    where = f'事项 #{raw.get("number")}'
    title = scrub(_text(raw.get('title')), where, removed) or f'（导入的事项 {raw.get("number")}）'
    status = str(raw.get('status') or '')
    state = 'done' if status in DONE_STATES else 'canceled' if status in CANCEL_STATES else 'planned'
    note = dict(needs_you='旧系统里在等你处理', waiting='旧系统里在等外部', in_progress='旧系统里进行中', working='旧系统里进行中') \
        .get(status, '')
    detail = scrub(_text(raw.get('description')), where, removed)
    for label, key in (('当时的问题', 'question'), ('当时在等', 'wait'), ('结束说明', 'closeNote')):
        value = scrub(_text(raw.get(key)), where, removed)
        if value:
            detail += f'\n\n{label}：{value}'
    links = []
    for link in raw.get('links') or []:
        url = link.get('url') if isinstance(link, dict) else link
        if isinstance(url, str) and url.startswith(('https://', 'http://')) and not any(rx.search(url) for _, rx in memory._SENSITIVE):
            links.append(dict(label=str((link.get('title') if isinstance(link, dict) else '') or url)[:80], url=url))
    fields = {}
    if detail.strip():
        fields['detail'] = detail.strip()[:19000]
    if links:
        fields['links'] = links[:50]
    return dict(source='orca', key=uid, title=store.clip(title, store.TITLE_MAX), type='task', state=state, headline=note,
                fields=fields, done_means=scrub(_text(raw.get('doneMeans')), where, removed)[:2000],
                bot_id=bot_ids.get(raw.get('_bot'), ''), created=_stamp(raw.get('createdAt')), updated=_stamp(raw.get('updatedAt')),
                events=[], raw=dict(number=raw.get('number'), status=status, bot=raw.get('_bot')),
                already=bool(mapped(conn, 'orca', uid)))


def run_orca(conn, *, root=None, only=(), apply=False, overrides=None, items_file=None, with_items=True):
    root = Path(root or Path.home() / '.orca' / 'bots').expanduser()
    if not root.is_dir():
        store.fail('not_found', f'没有这个目录：{root}')
    plans = [p for p in (plan_bot(conn, d, overrides or {}) for d in sorted(root.iterdir()) if d.is_dir()) if p]
    if only:
        missing = set(only) - {p['name'] for p in plans}
        if missing:
            store.fail('not_found', f'没有这个 bot：{"、".join(sorted(missing))}（有 {"、".join(p["name"] for p in plans)}）')
        plans = [p for p in plans if p['name'] in only]
    item_plans, removed, problems = [], [], []
    if not items_file:          # 只剩目录、Orca 里已经没有的 bot 默认不导
        try:
            live = {b['name'] for b in orca_json('bot', 'list').get('bots') or []}
        except (OSError, subprocess.SubprocessError, RuntimeError, ValueError) as exc:
            live, problems = None, [f'没查到 Orca 现有 bot 名单（按目录全部处理）：{exc}']
        if live is not None:
            for p in plans:
                p['retired'] = p['name'] not in live and p['name'] not in only
    if with_items:
        bot_ids = {p['name']: (p['bot_id'] if p['bot_id'] != bots.MANAGER_ID else '') for p in plans}
        try:
            if items_file:
                raw = json.loads(Path(items_file).read_text())
                raw = raw.get('items', raw) if isinstance(raw, dict) else raw
                raw = [r for r in raw if not only or r.get('_bot') in only]
            else:
                raw = []
                for p in plans:
                    if p.get('retired'):
                        continue
                    try:
                        raw += orca_items([p['name']])
                    except (RuntimeError, ValueError) as exc:
                        problems.append(f'{p["name"]}：{exc}')
            seen = set()
            for r in raw:
                plan = plan_orca_item(conn, r, bot_ids, removed)
                if plan and plan['key'] not in seen:
                    seen.add(plan['key'])
                    item_plans.append(plan)
        except (OSError, subprocess.SubprocessError, ValueError) as exc:
            problems.append(f'读不到 Orca 事项：{exc}')
    done = dict(bots=0, items=0)
    if apply:
        for p in plans:
            if not p.get('retired'):
                done['bots'] += apply_bot(conn, p)
        for p in item_plans:
            done['items'] += apply_item(conn, p)
    return dict(source='orca', applied=apply, bots=plans, items=item_plans, removed=removed, problems=problems, written=done)


# ---------- Task Workbench ----------

def _lines(value):
    if isinstance(value, list):
        return '\n'.join(f'- {_lines(x)}' for x in value)
    if isinstance(value, dict):
        return '；'.join(f'{k}：{_lines(v)}' for k, v in value.items())
    return str(value)


def _checks(value):
    return [dict(text=store.clip(_lines(x), 500), done=False) for x in (value or [])][:200]


def map_task(task_type, data, state, visuals):
    """一条 Workbench 任务 → (类型, 字段, 完成标准)。认不得的字段写进说明，什么都不丢。"""
    data = dict(data)
    title_keys = {'title'}
    done_means = str(data.pop('doneMeans', '') or '')
    fields, used = {}, set(title_keys)
    diagrams = [v['source'] for v in visuals if v.get('kind') in ('mermaid', 'mindmap') and v.get('source')]
    kind = task_type.split('@')[0]
    if kind in ('builda.issue', 'builda.local', 'builda.records'):
        target = 'builda.ticket'
        for src, dst, limit in (('source', 'source', 20000), ('solution', 'solution', 200), ('focus', 'focus', 200),
                                ('implementationMindmap', 'diagram', 20000)):
            if data.get(src):
                value = str(data[src])
                if len(value) <= limit:
                    fields[dst], _ = value, used.add(src)
        if data.get('acceptanceCriteria'):
            fields['criteria'], _ = _checks(data['acceptanceCriteria']), used.add('acceptanceCriteria')
    elif kind == 'game.feature':
        target = 'game.feature'
        if data.get('goal') and len(str(data['goal'])) <= 300:
            fields['goal'], _ = str(data['goal']), used.add('goal')
    else:
        target = 'task'
        if data.get('exitCriteria'):
            value = data['exitCriteria']
            fields['checks'], _ = _checks(value if isinstance(value, list) else [value]), used.add('exitCriteria')
    if diagrams and target == 'builda.ticket' and 'diagram' not in fields:
        fields['diagram'], diagrams = diagrams[0], diagrams[1:]
    rest = [f'{k}：{_lines(v)}' for k, v in data.items() if k not in used and v not in (None, '', [], {})]
    rest += [f'图：\n```mermaid\n{d}\n```' for d in diagrams]
    for v in visuals:
        if v.get('kind') == 'table':
            rest.append(f'表「{v.get("title", "")}」：\n' + '\n'.join(' | '.join(map(str, r)) for r in [v.get('columns', [])] + v.get('rows', [])))
    if rest:
        fields['detail'] = '\n\n'.join(rest)[:19000]
    return target, fields, done_means


def plan_workbench(conn, path):
    path = Path(path).expanduser()
    if not path.is_file():
        store.fail('not_found', f'没有这个库：{path}')
    src = sqlite3.connect(f'file:{path}?mode=ro', uri=True)
    src.row_factory = sqlite3.Row
    try:
        def table(sql):
            try:
                return [dict(r) for r in src.execute(sql)]
            except sqlite3.OperationalError:
                return []

        links, visuals, progress = {}, {}, {}
        for r in table('SELECT uid, task_id, snapshot FROM orca_items'):
            links.setdefault(r['task_id'], []).append({**json.loads(r['snapshot']), 'uid': r['uid']})
        for r in table('SELECT task_id, data FROM task_visuals'):
            visuals[r['task_id']] = json.loads(r['data'])
        for r in table('SELECT task_id, entry, recorded_at FROM task_progress ORDER BY seq'):
            progress.setdefault(r['task_id'], []).append(dict(json.loads(r['entry']), at=r['recorded_at']))
        focus_day = max((r['day'] for r in table('SELECT DISTINCT day FROM task_focus')), default=None)
        focused = {r['task_id'] for r in table('SELECT day, task_id FROM task_focus') if r['day'] == focus_day}
        out, removed = [], []
        for row in table('SELECT seq, id, type, revision, data FROM tasks ORDER BY seq'):
            data = json.loads(row['data'])
            where = f'任务 {row["id"]}'

            def clear(value):
                if isinstance(value, str):
                    return scrub(value, where, removed) if any(rx.search(value) for _, rx in memory._SENSITIVE) else value
                if isinstance(value, list):
                    return [clear(x) for x in value]
                if isinstance(value, dict):
                    return {k: clear(v) for k, v in value.items()}
                return value

            data = clear(data)
            related = links.get(row['id'], [])
            status = data.get('status') or data.get('stage') or data.get('disposition') or (related[-1].get('status') if related else '')
            state = 'done' if status in DONE_STATES else 'canceled' if status in CANCEL_STATES else 'planned'
            target, fields, done_means = map_task(row['type'], data, state, visuals.get(row['id'], []))
            headline = ''
            if progress.get(row['id']):
                headline = store.clip(str(progress[row['id']][-1].get('result', '')))
            events = [dict(at=_stamp(p.get('at')), text='；'.join(f'{k}：{_lines(v)}' for k, v in clear(p).items() if k != 'at'))
                      for p in progress.get(row['id'], [])]
            out.append(dict(source='workbench', key=row['id'], title=store.clip(data.get('title') or row['id'], store.TITLE_MAX),
                            type=target, state=state, headline=headline, fields=fields, done_means=done_means[:2000], bot_id='',
                            created=None, updated=events[-1]['at'] if events else None, events=events,
                            raw=dict(id=row['id'], type=row['type'], revision=row['revision'], status=status),
                            links=[x['uid'] for x in related], focused=row['id'] in focused and state == 'planned',
                            already=bool(mapped(conn, 'workbench', row['id']))))
        return out, removed
    finally:
        src.close()


def run_workbench(conn, *, path=None, apply=False):
    plans, removed = plan_workbench(conn, path or Path.home() / '.mashu-workbench' / 'tasks.sqlite')
    written = 0
    if apply:
        for p in plans:
            written += apply_item(conn, p)
    return dict(source='workbench', applied=apply, items=plans, removed=removed, problems=[], written=dict(items=written))


# ---------- 写事项 ----------

def apply_item(conn, p):
    """一条计划 → 一个只在「全部记录」里的 Task。两个来源是同一件事的并成一个，内容以更全的 Workbench 为准。"""
    if mapped(conn, p['source'], p['key']):
        if p['source'] == 'orca' and not mapped(conn, 'orca-merged', p['key']):
            _merge_orca_into(conn, mapped(conn, 'orca', p['key']), p)
        return False
    existing = next((mapped(conn, 'orca', uid) for uid in p.get('links') or [] if mapped(conn, 'orca', uid)), None)
    if existing and store.find(conn, existing):
        _merge_workbench_into(conn, existing, p)
        return True
    item = store.create(conn, title=p['title'], actor=store.OWNER, type_id=p['type'], bot_id=p['bot_id'],
                        fields=p['fields'], done_means=p['done_means'], headline=p['headline'], listed=False,
                        source=p['source'], source_key=p['key'])
    store.note(conn, item['id'], f'从{"旧事项系统" if p["source"] == "orca" else " Task Workbench"}导入', actor=store.OWNER,
               kind='import', data=dict(origin=p['raw']))
    for e in p['events']:
        _history(conn, item['id'], e)
    if p['state'] in store.CLOSED:
        store.close(conn, item['id'], p['state'], actor=store.OWNER, comment=p['headline'] or '导入时已结束')
    if p.get('focused'):
        _take_over(conn, item['id'])
    created, updated = p.get('created'), p.get('updated')
    conn.execute('UPDATE items SET created_at=IFNULL(?, created_at), updated_at=IFNULL(?, updated_at) WHERE id=?',
                 (created, updated or created, item['id']))
    conn.commit()
    remember(conn, p['source'], p['key'], item['id'])
    for uid in p.get('links') or []:
        remember(conn, 'orca', uid, item['id'])
    return True


def _take_over(conn, item_id):
    """旧系统「今日关注」里没做完的：进机主列表并标今日关注，但先放着——机主自己点开始才推进，不会自动派给谁。"""
    if store.get(conn, item_id)['status'] in store.CLOSED:
        return
    store.set_held(conn, item_id, True, actor=store.OWNER)
    store.set_listed(conn, item_id, True, actor=store.OWNER)
    store.focus(conn, item_id, True, actor=store.OWNER)


# ---------- 旧功能线 ----------

def plan_features(conn):
    """项目里登记过的旧功能 → 只进「全部记录」的 Task。不和功能关联：旧功能以后怎么变都不会自己冒出验收或推进。"""
    S = host.studio
    out, removed = [], []
    for f in S.films(conn, include_archived=True):
        for s in S.sequences(conn, f):
            data = S.seq_state(f, s['key']) or {}
            key = f'{f["id"]}/{s["key"]}'
            where = f'功能 {key}'
            title = scrub(str(data.get('title') or s.get('title') or s['key']), where, removed) or s['key']
            done = bool(data) and S.seq_done(data) or bool(s.get('archived'))
            note = '' if done else '旧系统里还没做完'
            brief = scrub(str(data.get('brief') or s.get('brief') or ''), where, removed)
            detail = f'旧功能线：{f["title"]} #{s["num"]}（{key}）' + (f'\n\n{brief}' if brief else '')
            out.append(dict(source='feature', key=key, title=store.clip(title, store.TITLE_MAX), type='task',
                            state='done' if done else 'planned', headline=note, fields=dict(detail=detail[:19000]), done_means='',
                            bot_id='', created=_stamp(s.get('created_at')), updated=_stamp(data.get('updated_at') or s.get('created_at')),
                            events=[], raw=dict(feature=key), already=bool(mapped(conn, 'feature', key))))
    return out, removed


def run_features(conn, *, apply=False):
    plans, removed = plan_features(conn)
    written = sum(bool(apply_item(conn, p)) for p in plans) if apply else 0
    return dict(source='features', applied=apply, items=plans, removed=removed, problems=[], written=dict(items=written))


def _join_detail(first, label, second):
    second = (second or '').strip()
    if not second or second in (first or ''):
        return (first or '')[:19000]
    return ((first + '\n\n') if first else '')[:14000] + f'{label}：\n{second}'[:5000]


def _merge_workbench_into(conn, item_id, p):
    """旧事项已经导进来了：换成 Workbench 的类型和字段，原正文附在详情里，状态沿用旧事项（它是实时的）。"""
    item = store.find(conn, item_id)
    fields = dict(p['fields'])
    detail = _join_detail(fields.get('detail'), '旧事项正文', item['fields'].get('detail'))
    if detail:
        fields['detail'] = detail
    if item['fields'].get('links') and p['type'] == 'task':
        fields['links'] = item['fields']['links']
    types.check_fields(types.get(p['type']), fields, require=True)
    for link in item['fields'].get('links') or []:
        if p['type'] != 'task':
            store.add_asset(conn, item_id, url=link['url'], name=link.get('label') or '', actor=store.OWNER)
    store.mutate(conn, item_id, store.OWNER, 'import',
                 lambda cur: ({}, dict(text='并入 Task Workbench 里的同一条任务', origin=p['raw'])))
    conn.execute('UPDATE items SET type=?, fields=?, title=?, done_means=IIF(?!="", ?, done_means), headline=IIF(?!="", ?, headline) '
                 'WHERE id=?', (p['type'], json.dumps(fields, ensure_ascii=False), p['title'], p['done_means'], p['done_means'],
                                p['headline'], p['headline'], item_id))
    conn.commit()
    for e in p['events']:
        _history(conn, item_id, e)
    if p['state'] in store.CLOSED and item['status'] not in store.CLOSED:
        store.close(conn, item_id, p['state'], actor=store.OWNER, comment='导入时已结束')
    if p.get('focused'):
        _take_over(conn, item_id)
    remember(conn, p['source'], p['key'], item_id)
    remember(conn, 'orca-merged', (p.get('links') or [''])[0], item_id)
    for uid in p.get('links') or []:
        remember(conn, 'orca', uid, item_id)


def _merge_orca_into(conn, item_id, p):
    """Workbench 先导进来的：把旧事项的正文和链接补上。"""
    item = store.find(conn, item_id)
    if not item or item['source'] == 'orca':          # 本来就是从旧事项建的，没什么要补
        return
    fields = dict(item['fields'])
    detail = _join_detail(fields.get('detail'), '旧事项正文', p['fields'].get('detail'))
    if detail:
        fields['detail'] = detail
    for link in p['fields'].get('links') or []:
        store.add_asset(conn, item_id, url=link['url'], name=link.get('label') or '', actor=store.OWNER)
    store.mutate(conn, item_id, store.OWNER, 'import',
                 lambda cur: (dict(fields=fields, **({'bot_id': p['bot_id']} if p['bot_id'] and not cur['bot_id'] else {})),
                              dict(text='补上旧事项系统里的正文', origin=p['raw'])))
    if p['state'] in store.CLOSED and item['status'] not in store.CLOSED:
        store.close(conn, item_id, p['state'], actor=store.OWNER, comment='导入时已结束')
    remember(conn, 'orca-merged', p['key'], item_id)


def _history(conn, item_id, e):
    """旧系统的进展按原时间追加进时间线。"""
    version = store.get(conn, item_id)['version']
    conn.execute('INSERT INTO item_events(item_id, ts, actor, kind, version, data) VALUES(?,?,?,?,?,?)',
                 (item_id, e.get('at') or dbm.now(), 'system', 'note', version, json.dumps(dict(text=e['text'][:4000]), ensure_ascii=False)))
    conn.commit()


# ---------- 预演清单 ----------

def report(result):
    """给人看的清单：写明数量、去向和剔除内容。"""
    mode = '已写入' if result['applied'] else '预演（没有写任何东西；加 --apply 才写）'
    lines = [f'导入来源：{result["source"]}　{mode}']
    for p in result.get('bots', []):
        counts = dict(soul=0, memory=0, topics=0, skills=0)
        for f in p['files']:
            key = 'soul' if f['target'] == 'soul.md' else 'memory' if f['target'] == 'memory.md' else \
                'topics' if f['target'].startswith('memory/') else 'skills'
            counts[key] += 1
        where = '麻薯本人' if p['workspace'] == 'manager' else f'工作区 {p["workspace"]}' + ('（新建）' if p['new_workspace'] else '') \
            + f' 的 bot {p["bot_id"]}'
        if p.get('retired'):
            lines.append(f'\nbot「{p["name"]}」：Orca 里已经没有它（只剩目录），默认不导；要导就加 --bot {p["name"]}')
            continue
        lines.append(f'\nbot「{p["name"]}」→ {where}' + ('（已导过，跳过）' if p['already'] else ''))
        lines.append(f'  Soul {counts["soul"]}，记忆索引 {counts["memory"]}，主题记忆 {counts["topics"]}，技能文件 {counts["skills"]}')
        for f in p['files']:
            lines.append(f'    {f["source"]} → {f["target"]}')
        for s in p['skipped']:
            lines.append(f'  跳过 {s["source"]}：{s["why"]}')
        if p['removed']:
            by = {}
            for r in p['removed']:
                by[r['why']] = by.get(r['why'], 0) + 1
            lines.append('  剔除：' + '，'.join(f'{k} {v} 处' for k, v in by.items()))
            lines += [f'    {r["where"]}　{r["why"]}　{r["text"]}' for r in p['removed']]
    items = result['items']
    by_state, by_type = {}, {}
    for p in items:
        by_state[p['state']] = by_state.get(p['state'], 0) + 1
        by_type[p['type']] = by_type.get(p['type'], 0) + 1
    fresh = sum(not p['already'] for p in items)
    lines.append(f'\nTask：{len(items)} 条（新 {fresh}，已导过 {len(items) - fresh}）；状态 '
                 + '，'.join(f'{store.STATUS_LABEL[k]} {v}' for k, v in by_state.items())
                 + ('；类型 ' + '，'.join(f'{k} {v}' for k, v in by_type.items()) if by_type else '')
                 + '。进「全部记录」；旧系统今日关注且没做完的 '
                 + f'{sum(bool(p.get("focused")) for p in items)} 条进机主列表并先放着。')
    if result['removed']:
        lines.append(f'Task 里剔除 {len(result["removed"])} 处：')
        lines += [f'  {r["where"]}　{r["why"]}　{r["text"]}' for r in result['removed']]
    for p in result['problems']:
        lines.append(f'没读到：{p}')
    if result['applied']:
        w = result['written']
        lines.append(f'写入：' + '，'.join(f'{dict(bots="bot", items="Task")[k]} {v}' for k, v in w.items()))
    return '\n'.join(lines)


def summary(result):
    """清单的数字版（--json 默认不带正文）。"""
    return dict(source=result['source'], applied=result['applied'], written=result['written'], problems=result['problems'],
                bots=[dict(name=p['name'], workspace=p['workspace'], bot=p['bot_id'], already=p['already'], retired=bool(p.get('retired')),
                           files=len(p['files']), removed=len(p['removed']), skipped=len(p['skipped'])) for p in result.get('bots', [])],
                items=len(result['items']), new_items=sum(not p['already'] for p in result['items']),
                removed=len(result['removed']))
