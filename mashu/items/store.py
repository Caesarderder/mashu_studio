"""事项账本。当前状态带版本号，item_events 只追加；写操作可带幂等键。

这里只管账本本身和它的硬规则，不发消息、不开会话（那些在 service.py / runtime.py）。
硬规则（代码强制，不靠提示词）：
- waiting 必须写明等什么、什么会叫醒它；
- needs_you 只能由一个待答的问题或一个可验收的成品产生，两者都没有就自动离开 needs_you；
- headline 最多 40 个字；
- 做过派工的事项，只有机主验收通过（或机主本人结束）才能变 done。
"""
import datetime
import hashlib
import json
import mimetypes
import re
import shutil
import uuid
from pathlib import Path

from . import db as dbm
from . import host, types

STATUSES = ('planned', 'working', 'waiting', 'needs_you', 'done', 'canceled')
OPEN = ('planned', 'working', 'waiting', 'needs_you')
CLOSED = ('done', 'canceled')
STATUS_LABEL = dict(planned='计划中', working='进行中', waiting='等外部', needs_you='等你处理', done='完成', canceled='已取消')
HEADLINE_MAX = 40
TITLE_MAX = 80
QUESTION_MAX = 300
ASSET_MAX = 50 * 1024 * 1024
OWNER = 'owner'
MANAGER = 'mashu'
ASK_KINDS = ('decision', 'accept', 'problem', 'reminder')


class ItemError(ValueError):
    def __init__(self, code, message, **data):
        super().__init__(message)
        self.code, self.message, self.data = code, message, data


def fail(code, message, **data):
    raise ItemError(code, message, **data)


# ---------- 读 ----------

def _row(r):
    if not r:
        return None
    r['fields'] = json.loads(r['fields'] or '{}')
    r['helpers'] = json.loads(r.get('helpers') or '[]')
    r['wake'] = json.loads(r['wake']) if r['wake'] else None
    return r


def get(conn, ref):
    """id、编号（12 / #12）都认。"""
    text = str(ref or '').strip()
    if re.fullmatch(r'#?\d+', text):
        r = dbm.one(conn, 'SELECT * FROM items WHERE num=?', int(text.lstrip('#')))
    else:
        r = dbm.one(conn, 'SELECT * FROM items WHERE id=?', text)
    if not r:
        fail('not_found', f'没有这个事项：{text}')
    return _row(r)


def find(conn, ref):
    try:
        return get(conn, ref)
    except ItemError:
        return None


def items(conn, *, status=None, group=None, type_id=None, bot_id=None, q=None, film=None, include_closed=False):
    sql, args = 'SELECT * FROM items WHERE 1', []
    if status:
        states = status.split(',') if isinstance(status, str) else list(status)
        bad = [s for s in states if s not in STATUSES]
        if bad:
            fail('invalid', f'状态只能是 {" / ".join(STATUSES)}')
        sql += f' AND status IN ({",".join("?" * len(states))})'
        args += states
    elif not include_closed:
        sql += f' AND status IN ({",".join("?" * len(OPEN))})'
        args += OPEN
    if group:
        sql += ' AND (grp=? OR grp LIKE ?)'
        args += [group, group + '.%']
    for col, v in (('type', type_id), ('bot_id', bot_id), ('film_id', film)):
        if v:
            sql += f' AND {col}=?'
            args.append(v)
    if q:
        like = '%' + str(q).replace('\\', '\\\\').replace('%', r'\%').replace('_', r'\_') + '%'
        sql += " AND (title LIKE ? ESCAPE '\\' OR headline LIKE ? ESCAPE '\\')"
        args += [like, like]
    sql += ' ORDER BY updated_at DESC, num DESC'
    return [_row(r) for r in dbm.rows(conn, sql, *args)]


def open_asks(conn, item_id):
    """待答的问题，出问题的排最前，其余按提出顺序：一次只给机主第一条。"""
    out = dbm.rows(conn, 'SELECT * FROM item_asks WHERE item_id=? AND status="open" '
                         'ORDER BY CASE kind WHEN "problem" THEN 0 ELSE 1 END, id', item_id)
    for a in out:
        a['options'] = json.loads(a['options'] or '[]')
        a['meta'] = json.loads(a['meta'] or '{}')
    return out


def ask_row(conn, ask_id):
    a = dbm.one(conn, 'SELECT * FROM item_asks WHERE id=?', int(ask_id))
    if a:
        a['options'] = json.loads(a['options'] or '[]')
        a['meta'] = json.loads(a['meta'] or '{}')
    return a


def events(conn, item_id, *, limit=5, before=None):
    """最近的事件（新的在前），before 是上一页最后一条的编号。"""
    out = dbm.rows(conn, 'SELECT * FROM item_events WHERE item_id=? AND id<? ORDER BY id DESC LIMIT ?',
                   item_id, int(before) if before else 2 ** 62, int(limit) + 1)
    more = len(out) > limit
    out = out[:limit]
    for e in out:
        e['data'] = json.loads(e['data'] or '{}')
    return out, (str(out[-1]['id']) if more else None)


def assets(conn, item_id):
    out = dbm.rows(conn, 'SELECT * FROM item_assets WHERE item_id=? ORDER BY id', item_id)
    for a in out:
        a['href'] = a['url'] or f'/api/items/{item_id}/assets/{a["id"]}'
    return out


def dispatch_count(conn, item_id):
    return dbm.one(conn, 'SELECT COUNT(*) n FROM item_workers WHERE item_id=?', item_id)['n']


def accepted(conn, item_id):
    return bool(dbm.one(conn, 'SELECT 1 x FROM item_events WHERE item_id=? AND kind="accept"', item_id))


# ---------- 写 ----------

def _signature(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, default=str).encode()).hexdigest()


def receipt(conn, key, request):
    """幂等键查重：同键同请求返回上次结果，同键不同请求报错。"""
    if not key:
        return None
    if not re.fullmatch(r'[A-Za-z0-9_.:#-]{1,150}', str(key)):
        fail('invalid', '幂等键只用字母、数字和 _.:#- ，最长 150')
    r = dbm.one(conn, 'SELECT * FROM item_receipts WHERE key=?', str(key))
    if not r:
        return None
    if r['signature'] != _signature(request):
        fail('idempotency_conflict', f'幂等键 {key} 已经用在另一个请求上')
    return json.loads(r['response'])


def store_receipt(conn, key, request, response):
    if key:
        conn.execute('INSERT OR IGNORE INTO item_receipts(key, signature, response, ts) VALUES(?,?,?,?)',
                     (str(key), _signature(request), json.dumps(response, ensure_ascii=False), dbm.now()))


def add_event(conn, item_id, actor, kind, version, data=None):
    return conn.execute('INSERT INTO item_events(item_id, ts, actor, kind, version, data) VALUES(?,?,?,?,?,?)',
                        (item_id, dbm.now(), actor, kind, version, json.dumps(data or {}, ensure_ascii=False))).lastrowid


def clean_line(text, limit, what):
    text = re.sub(r'\s+', ' ', str(text or '')).strip()
    if len(text) > limit:
        fail('invalid', f'{what}最多 {limit} 个字（现在 {len(text)} 个）')
    return text


def clip(text, limit=HEADLINE_MAX):
    """系统自己生成的一句话：超长截断。"""
    text = re.sub(r'\s+', ' ', str(text or '')).strip()
    return text if len(text) <= limit else text[:limit - 1] + '…'


def mutate(conn, ref, actor, kind, apply, *, version=None, key=None, request=None, notable=False):
    """所有写操作的唯一入口：查幂等键 → 核版本 → apply(item) 给出改动 → 归一状态 → 版本 +1、记事件。
    apply 返回 (列改动 dict, 事件数据 dict)。返回写后的事项。"""
    sig = [kind, str(ref), actor, request]
    with dbm.tx(conn):
        prior = receipt(conn, key, sig)
        if prior:
            return get(conn, prior['id'])
        item = get(conn, ref)
        if version is not None and int(version) != item['version']:
            fail('version_conflict', f'事项 #{item["num"]} 已经变了（现在版本 {item["version"]}，你带的是 {version}），刷新后重试',
                 version=item['version'])
        before = item['status']
        changes, data = apply(item)
        status = changes.get('status', before)
        now = dbm.now()
        if status in CLOSED:
            changes.setdefault('closed_at', item['closed_at'] or now)
            conn.execute('UPDATE item_asks SET status="withdrawn", closed_at=? WHERE item_id=? AND status="open"', (now, item['id']))
        else:
            changes['closed_at'] = None
            has_ask = bool(dbm.one(conn, 'SELECT 1 x FROM item_asks WHERE item_id=? AND status="open"', item['id']))
            if has_ask and status != 'needs_you':
                changes['resume_status'] = status if status != 'waiting' else 'working'
                status = 'needs_you'
            elif not has_ask and status == 'needs_you':
                status = changes.get('resume_status') or item['resume_status'] or 'planned'
                if status in ('needs_you', 'waiting'):
                    status = 'planned'
        if status != before:
            changes['status'] = status
            data = dict(data, status=[before, status])
        if status != 'waiting':
            changes.update(waiting_for=None, wake=None)
        changes['updated_at'] = now
        changes['version'] = item['version'] + 1
        for col in ('fields', 'wake'):
            if isinstance(changes.get(col), dict):
                changes[col] = json.dumps(changes[col], ensure_ascii=False)
        conn.execute(f'UPDATE items SET {", ".join(k + "=?" for k in changes)} WHERE id=?', (*changes.values(), item['id']))
        eid = add_event(conn, item['id'], actor, kind, changes['version'], data)
        if (notable or status != before) and actor != OWNER:
            conn.execute('UPDATE items SET notable=? WHERE id=?', (eid, item['id']))
        store_receipt(conn, key, sig, dict(id=item['id']))
        return get(conn, item['id'])


def create(conn, *, title, actor, type_id=types.DEFAULT_TYPE, headline='', group='', bot_id='', project='', fields=None,
           done_means='', status='planned', key=None, source=None, source_key=None, film_id=None, seq_key=None, merge_key=None,
           listed=None):
    """listed：进不进机主的 Task 列表。不写 = 机主 / 麻薯建的进，系统和导入建的只进「全部记录」。
    bot 和 worker 不能往列表里加，只能提议（propose）。"""
    if actor not in (OWNER, MANAGER, 'system') and (listed or listed is None) and source is None:
        fail('rule', 'Task 列表由机主定：bot 和 worker 只能提议（mashu task propose "标题" --why "…"）')
    if listed is None:
        listed = actor in (OWNER, MANAGER) and source in (None, 'demo')
    definition = types.get(type_id)
    title = clean_line(title, TITLE_MAX, '标题')
    if not title:
        fail('invalid', '事项要有标题')
    headline = clean_line(headline, HEADLINE_MAX, '一句话现状')
    fields = dict(fields or {})
    types.check_fields(definition, fields, require=True)
    if status not in ('planned', 'working'):
        fail('invalid', '新建事项只能是 planned 或 working（等待、等你处理、完成走各自的命令）')
    if group and group not in {g['id'] for g in groups()}:
        fail('invalid', f'没有归类 {group}（mashu item group list 查看，group add 新增）')
    request = dict(title=title, type=type_id, headline=headline, group=group, bot=bot_id, project=project, fields=fields,
                   done_means=done_means, status=status, film=film_id, seq=seq_key)
    sig = ['create', actor, request]
    with dbm.tx(conn):
        prior = receipt(conn, key, sig)
        if prior:
            return get(conn, prior['id'])
        if source_key:
            old = dbm.one(conn, 'SELECT id FROM items WHERE source=? AND source_key=?', source, source_key)
            if old:
                return get(conn, old['id'])
        now = dbm.now()
        item_id = 'it_' + uuid.uuid4().hex[:12]
        num = dbm.one(conn, 'SELECT IFNULL(MAX(num),0)+1 n FROM items')['n']
        conn.execute('INSERT INTO items(id, num, type, title, headline, status, grp, bot_id, project, fields, done_means, '
                     'merge_key, source, source_key, film_id, seq_key, created_at, updated_at, listed, rank) '
                     'VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                     (item_id, num, type_id, title, headline, status, group, bot_id, project,
                      json.dumps(fields, ensure_ascii=False), done_means or definition.get('done_means', ''),
                      merge_key, source, source_key, film_id, seq_key, now, now, int(bool(listed)), _next_rank(conn)))
        eid = add_event(conn, item_id, actor, 'create', 1, dict(title=title, type=type_id, status=status))
        if actor != OWNER:
            conn.execute('UPDATE items SET notable=? WHERE id=?', (eid, item_id))
        store_receipt(conn, key, sig, dict(id=item_id))
        return get(conn, item_id)


def _next_rank(conn):
    return dbm.one(conn, 'SELECT IFNULL(MAX(rank),0)+1 n FROM items')['n']


def update(conn, ref, *, actor, title=None, headline=None, group=None, bot_id=None, project=None, fields=None,
           done_means=None, status=None, progress_note=None, helpers=None, version=None, key=None):
    request = dict(title=title, headline=headline, group=group, bot=bot_id, project=project, fields=fields,
                   done_means=done_means, status=status, note=progress_note, helpers=helpers)
    if headline is not None:
        headline = clean_line(headline, HEADLINE_MAX, '一句话现状')
    if title is not None:
        title = clean_line(title, TITLE_MAX, '标题')
        if not title:
            fail('invalid', '标题不能为空')
    if group and group not in {g['id'] for g in groups()}:
        fail('invalid', f'没有归类 {group}')
    if status is not None and status not in ('planned', 'working'):
        fail('invalid', 'update 只能把状态设为 planned / working；等待用 wait，提问用 ask，结束用 done / cancel')

    def apply(item):
        if item['status'] in CLOSED and status is None:
            fail('rule', f'事项 #{item["num"]} 已{STATUS_LABEL[item["status"]]}，要继续先把状态设回 working')
        if item['status'] in CLOSED and actor != OWNER and actor != MANAGER:
            fail('rule', '只有机主或麻薯能重开已结束的事项')
        changes, data = {}, {}
        for col, v in (('title', title), ('headline', headline), ('grp', group), ('bot_id', bot_id), ('project', project),
                       ('done_means', done_means), ('status', status)):
            if v is not None:
                changes[col] = v
                data[col] = v
        if headline is not None and actor != OWNER and actor in item['helpers'] and actor != item['bot_id']:
            fail('rule', '一句现状由负责的 bot 更新；协作的 bot 改步骤清单或记 --note')
        if helpers is not None:
            changes['helpers'] = json.dumps(sorted(set(helpers)), ensure_ascii=False)
            data['helpers'] = sorted(set(helpers))
        if fields:
            definition = types.get(item['type'])
            types.check_fields(definition, fields)
            merged = {**item['fields'], **fields}
            changes['fields'] = merged
            data['fields'] = sorted(fields)
        if progress_note:
            data['note'] = clean_line(progress_note, 500, '进展说明')
        if not changes and not data:
            fail('invalid', '没有要改的内容')
        return changes, data

    return mutate(conn, ref, actor, 'update', apply, version=version, key=key, request=request)


def call(conn, ref, method, data, *, actor, version=None, key=None):
    """调用类型自定义方法。"""
    def apply(item):
        if item['status'] in CLOSED:
            fail('rule', f'事项 #{item["num"]} 已结束')
        definition = types.get(item['type'])
        return dict(fields=types.apply_method(definition, item['fields'], method, data, owner=actor == OWNER)), \
            dict(method=method, input=data)

    return mutate(conn, ref, actor, 'call', apply, version=version, key=key, request=dict(method=method, input=data))


def note(conn, ref, text, *, actor, kind='note', key=None, data=None, notable=False):
    """往事项时间线记一笔（进度、评论、系统发现）。"""
    text = str(text or '').strip()[:4000]
    if not text:
        fail('invalid', '内容不能为空')
    return mutate(conn, ref, actor, kind, lambda item: ({}, dict(data or {}, text=text)), key=key,
                  request=dict(text=text), notable=notable)


def _options(options, recommended):
    options = [clean_line(o, 120, '选项') for o in options or [] if str(o).strip()]
    if len(options) != len(set(options)):
        fail('invalid', '选项不能重复')
    if len(options) > 6:
        fail('invalid', '选项最多 6 个')
    rec = str(recommended or '').strip()
    if rec and options and rec not in options:
        if len(rec) == 1 and rec.upper().isalpha() and ord(rec.upper()) - 65 < len(options):
            rec = options[ord(rec.upper()) - 65]
        else:
            fail('invalid', f'推荐项「{rec}」不在选项里')
    return options, rec


def add_ask(conn, item_id, *, kind, question, options, recommended, asked_by, reply_to='', report_id=None, meta=None):
    """只插问题行；要和事项状态一起生效请走 ask()/deliver()（它们在 mutate 里调这个）。"""
    return conn.execute('INSERT INTO item_asks(item_id, kind, question, options, recommended, asked_by, reply_to, report_id, '
                        'meta, created_at) VALUES(?,?,?,?,?,?,?,?,?,?)',
                        (item_id, kind, question, json.dumps(options, ensure_ascii=False), recommended, asked_by, reply_to,
                         report_id, json.dumps(meta or {}, ensure_ascii=False), dbm.now())).lastrowid


def ask(conn, ref, question, *, actor, options=(), recommended='', kind='decision', reply_to='', report_id=None, meta=None,
        headline=None, version=None, key=None):
    question = clean_line(question, QUESTION_MAX, '问题')
    if not question:
        fail('invalid', '问题不能为空')
    if kind not in ASK_KINDS:
        fail('invalid', f'问题类型只能是 {" / ".join(ASK_KINDS)}')
    options, recommended = _options(options, recommended)
    if options and not recommended:
        fail('invalid', '给了选项就要指一个推荐项（--recommend）')
    if headline is not None:
        headline = clean_line(headline, HEADLINE_MAX, '一句话现状')

    def apply(item):
        if item['status'] in CLOSED:
            fail('rule', f'事项 #{item["num"]} 已结束，不能再提问')
        ask_id = add_ask(conn, item['id'], kind=kind, question=question, options=options, recommended=recommended,
                         asked_by=actor, reply_to=reply_to, report_id=report_id, meta=meta)
        changes = {'headline': headline if headline is not None else clip(question)}
        return changes, dict(ask=ask_id, question=question, options=options)

    return mutate(conn, ref, actor, 'ask', apply, version=version, key=key,
                  request=dict(question=question, options=options, recommended=recommended, kind=kind, report=report_id),
                  notable=True)


def close_ask(conn, ask_id, *, answer, actor, status='answered', version=None, key=None, kind='answer'):
    a = ask_row(conn, ask_id)
    if not a:
        fail('not_found', f'没有这个问题：{ask_id}')

    def apply(item):
        cur = conn.execute('UPDATE item_asks SET status=?, answer=?, closed_at=? WHERE id=? AND status="open"',
                           (status, answer, dbm.now(), a['id']))
        if cur.rowcount != 1:
            fail('already_closed', '这个问题已经处理过了')
        return {}, dict(ask=a['id'], question=a['question'], answer=answer)

    return mutate(conn, a['item_id'], actor, kind, apply, version=version, key=key, request=dict(ask=a['id'], answer=answer))


def deliver(conn, ref, summary, *, actor, reply_to='', headline=None, files=(), links=(), version=None, key=None):
    """交付一个可验收的成品：事项进 needs_you，问机主通过还是退回。"""
    summary = clean_line(summary, QUESTION_MAX - 3, '交付说明')
    if not summary:
        fail('invalid', '交付要写明做出了什么（机主看这句判断要不要点开）')
    if headline is not None:
        headline = clean_line(headline, HEADLINE_MAX, '一句话现状')
    request = dict(summary=summary, files=[str(f) for f in files], links=list(links))
    sig = ['deliver', str(ref), actor, request]
    with dbm.tx(conn):
        prior = receipt(conn, key, sig)
        if prior:
            return get(conn, prior['id'])
        item = get(conn, ref)
        if item['status'] in CLOSED:
            fail('rule', f'事项 #{item["num"]} 已结束')
        for f in files:
            add_asset(conn, item['id'], path=f, actor=actor)
        for link in links:
            label, _, url = str(link).partition('=')
            if not re.match(r'https?://', url):
                label, url = '', str(link)
            add_asset(conn, item['id'], url=url, name=label, actor=actor)

        def apply(cur):
            conn.execute('UPDATE item_asks SET status="withdrawn", closed_at=? WHERE item_id=? AND status="open" AND kind="accept"',
                         (dbm.now(), cur['id']))
            ask_id = add_ask(conn, cur['id'], kind='accept', question=f'验收：{summary}', options=['通过', '退回'],
                             recommended='通过', asked_by=actor, reply_to=reply_to)
            return {'headline': headline if headline is not None else clip(summary)}, \
                dict(ask=ask_id, summary=summary, files=[Path(str(f)).name for f in files], links=list(links))

        out = mutate(conn, item['id'], actor, 'deliver', apply, version=version, notable=True)
        store_receipt(conn, key, sig, dict(id=item['id']))
        return out


def _accept_ask(conn, item):
    a = next((a for a in open_asks(conn, item['id']) if a['kind'] == 'accept'), None)
    if not a:
        fail('rule', f'事项 #{item["num"]} 没有等验收的成品')
    return a


def accept(conn, ref, *, actor=OWNER, comment='', version=None, key=None):
    if actor != OWNER:
        fail('rule', '验收只能由机主点')

    def apply(item):
        a = _accept_ask(conn, item)
        conn.execute('UPDATE item_asks SET status="answered", answer="通过", closed_at=? WHERE id=?', (dbm.now(), a['id']))
        return dict(status='done', headline='已验收通过'), dict(ask=a['id'], comment=str(comment)[:2000])

    return mutate(conn, ref, actor, 'accept', apply, version=version, key=key, request=dict(comment=comment))


def send_back(conn, ref, comment, *, actor=OWNER, version=None, key=None):
    if actor != OWNER:
        fail('rule', '退回只能由机主点')
    comment = str(comment or '').strip()[:2000]
    if not comment:
        fail('invalid', '退回要写一句哪里不对')

    def apply(item):
        a = _accept_ask(conn, item)
        conn.execute('UPDATE item_asks SET status="answered", answer=?, closed_at=? WHERE id=?',
                     ('退回：' + comment, dbm.now(), a['id']))
        return dict(status='working', resume_status='working', headline=clip('退回修改：' + comment)), \
            dict(ask=a['id'], comment=comment)

    return mutate(conn, ref, actor, 'return', apply, version=version, key=key, request=dict(comment=comment))


def parse_wake(value):
    """唤醒条件：{type: time, at} / {type: item, id} / {type: external, note}。三种都要能说清谁来叫醒。"""
    if not isinstance(value, dict):
        fail('invalid', 'waiting 要写明什么会叫醒它（--wake-at / --wake-item / --wake-note）')
    kind = value.get('type')
    if kind == 'time':
        try:
            at = datetime.datetime.fromisoformat(str(value.get('at')))
        except ValueError:
            fail('invalid', '时间要写成 2026-12-24T09:00 这样')
        return dict(type='time', at=(at if at.tzinfo else at.astimezone()).isoformat(timespec='seconds'))
    if kind == 'item':
        if not str(value.get('id') or '').strip():
            fail('invalid', '要写等哪个事项')
        return dict(type='item', id=str(value['id']).strip())
    if kind == 'external':
        note_ = clean_line(value.get('note'), 200, '唤醒说明')
        if not note_:
            fail('invalid', '要写清谁、在什么时候会叫醒它')
        return dict(type='external', note=note_)
    fail('invalid', '唤醒条件类型只能是 time / item / external')


def wait(conn, ref, waiting_for, wake, *, actor, headline=None, version=None, key=None):
    waiting_for = clean_line(waiting_for, 200, '在等什么')
    if not waiting_for:
        fail('invalid', 'waiting 要写明在等什么')
    wake = parse_wake(wake)
    if headline is not None:
        headline = clean_line(headline, HEADLINE_MAX, '一句话现状')

    def apply(item):
        if item['status'] in CLOSED:
            fail('rule', f'事项 #{item["num"]} 已结束')
        if open_asks(conn, item['id']):
            fail('rule', f'事项 #{item["num"]} 还有等机主处理的问题，不能标成等外部')
        w = wake
        if w['type'] == 'item':
            other = get(conn, w['id'])
            if other['id'] == item['id']:
                fail('invalid', '不能等自己')
            if other['status'] in CLOSED:
                fail('rule', f'#{other["num"]} 已经结束了，不用等')
            w = dict(type='item', id=other['id'])
        return dict(status='waiting', waiting_for=waiting_for, wake=w,
                    headline=headline if headline is not None else clip('在等' + waiting_for)), \
            dict(waiting_for=waiting_for, wake=w)

    return mutate(conn, ref, actor, 'wait', apply, version=version, key=key, request=dict(waiting_for=waiting_for, wake=wake))


def close(conn, ref, status, *, actor, comment='', version=None, key=None):
    if status not in CLOSED:
        fail('invalid', '只能结束为 done 或 canceled')
    comment = str(comment or '').strip()[:2000]

    def apply(item):
        if item['status'] in CLOSED:
            fail('rule', f'事项 #{item["num"]} 已经{STATUS_LABEL[item["status"]]}')
        if actor != OWNER:
            if actor.startswith('worker:'):
                fail('rule', 'worker 不能结束事项：做完用 mashu item deliver 交给机主验收')
            if open_asks(conn, item['id']):
                fail('rule', f'事项 #{item["num"]} 在等机主处理，只有机主能结束它')
            if status == 'done' and dispatch_count(conn, item['id']) and not accepted(conn, item['id']):
                fail('rule', '派过 worker 的事项要机主验收才算完成：先 mashu item deliver')
            if status == 'canceled' and not comment:
                fail('invalid', '取消要写原因')
        changes = dict(status=status)
        changes['headline'] = clip(comment) if comment else ('已完成' if status == 'done' else '已取消')
        return changes, dict(comment=comment)

    return mutate(conn, ref, actor, 'done' if status == 'done' else 'cancel', apply, version=version, key=key,
                  request=dict(status=status, comment=comment))


def focus(conn, ref, on, *, actor, version=None, key=None):
    if actor not in (OWNER, MANAGER):
        fail('rule', '今日关注名单只由机主定（麻薯按机主的话代设）')
    return mutate(conn, ref, actor, 'focus' if on else 'unfocus',
                  lambda item: (dict(focused_at=dbm.now() if on else None), {}), version=version, key=key, request=dict(on=on))


def mark_seen(conn, item):
    if item['notable'] > item['seen']:
        with dbm.tx(conn):
            conn.execute('UPDATE items SET seen=notable WHERE id=?', (item['id'],))


# ---------- 附件 ----------

_SECRET_NAMES = re.compile(r'^(\.env.*|.*\.pem|.*\.key|id_rsa.*|id_ed25519.*|studio\.json|auth\.json|credentials.*)$', re.I)


def add_asset(conn, item_id, *, path=None, url=None, name='', actor=''):
    if url:
        if not re.match(r'https?://', url):
            fail('invalid', f'链接要以 http(s):// 开头：{url[:80]}')
        if re.match(r'https?://[^/]*@', url):
            fail('invalid', '链接里不能带账号密码')
        with dbm.tx(conn):
            return conn.execute('INSERT INTO item_assets(item_id, name, url, added_by, created_at) VALUES(?,?,?,?,?)',
                                (item_id, clean_line(name, 80, '链接名') or url[:80], url, actor, dbm.now())).lastrowid
    src = Path(str(path)).expanduser()
    if not src.is_file():
        fail('invalid', f'附件不存在：{path}')
    src = src.resolve()
    if _SECRET_NAMES.match(src.name):
        fail('rule', f'{src.name} 看起来是密钥或配置文件，不能作为附件')
    size = src.stat().st_size
    if size > ASSET_MAX:
        fail('invalid', f'附件最大 {ASSET_MAX // 1024 // 1024} MB')
    digest = hashlib.sha256(src.read_bytes()).hexdigest()
    home = Path(host.studio.HOME) / 'items' / 'assets' / item_id
    home.mkdir(parents=True, exist_ok=True)
    dest = home / f'{digest[:12]}-{src.name}'
    with dbm.tx(conn):
        old = dbm.one(conn, 'SELECT id FROM item_assets WHERE item_id=? AND sha=? AND name=?', item_id, digest, name or src.name)
        if old:
            return old['id']
        if not dest.exists():
            shutil.copyfile(src, dest)
        return conn.execute('INSERT INTO item_assets(item_id, name, path, mime, size, sha, added_by, created_at) VALUES(?,?,?,?,?,?,?,?)',
                            (item_id, name or src.name, str(dest), mimetypes.guess_type(src.name)[0] or 'application/octet-stream',
                             size, digest, actor, dbm.now())).lastrowid


# ---------- Task 列表（机主定） ----------

def set_listed(conn, ref, on, *, actor, version=None, key=None):
    if actor not in (OWNER, MANAGER):
        fail('rule', 'Task 列表由机主定（麻薯按机主的话代办）')

    def apply(item):
        changes = dict(listed=int(on))
        if on and not item['listed']:
            changes['rank'] = _next_rank(conn)
        return changes, {}

    return mutate(conn, ref, actor, 'list' if on else 'unlist', apply, version=version, key=key, request=dict(on=on))


def set_held(conn, ref, on, *, actor, version=None, key=None):
    """先放着：不推进、不派 worker、不花 token。"""
    if actor not in (OWNER, MANAGER):
        fail('rule', '先放着 / 拿起来由机主定')

    def apply(item):
        if item['status'] in CLOSED:
            fail('rule', f'事项 #{item["num"]} 已结束')
        return dict(held=int(on)), {}

    return mutate(conn, ref, actor, 'hold' if on else 'resume', apply, version=version, key=key, request=dict(on=on))


def reorder(conn, refs, *, actor, key=None):
    """机主手动排序：按给的顺序排到一起（没给到的位置不变）。"""
    if actor not in (OWNER, MANAGER):
        fail('rule', 'Task 的顺序由机主定')
    ids = [get(conn, r)['id'] for r in refs]
    if len(ids) != len(set(ids)):
        fail('invalid', '排序里有重复的 Task')
    request = ['reorder', ids]
    with dbm.tx(conn):
        if receipt(conn, key, request):
            return ids
        if ids:
            marks = ','.join('?' * len(ids))
            ranks = sorted(r['rank'] for r in dbm.rows(conn, f'SELECT rank FROM items WHERE id IN ({marks})', *ids))
            for item_id, rank in zip(ids, ranks):
                conn.execute('UPDATE items SET rank=? WHERE id=?', (rank, item_id))
        store_receipt(conn, key, request, dict(ids=ids))
    return ids


# ---------- 步骤清单（拆出来的活是 Task 里的步骤，不另开 Task） ----------

STEP_STATES = ('todo', 'doing', 'done')


def steps(conn, item_id):
    return dbm.rows(conn, 'SELECT * FROM item_steps WHERE item_id=? ORDER BY id', item_id)


def add_step(conn, ref, title, *, actor, who='', state='todo', key=None):
    title = clean_line(title, 120, '步骤')
    if not title or state not in STEP_STATES:
        fail('invalid', f'步骤要有内容，状态是 {" / ".join(STEP_STATES)}')

    def apply(item):
        if item['status'] in CLOSED:
            fail('rule', f'事项 #{item["num"]} 已结束')
        if len(steps(conn, item['id'])) >= 50:
            fail('rule', '一个 Task 最多 50 步')
        sid = conn.execute('INSERT INTO item_steps(item_id, title, who, state, updated_at) VALUES(?,?,?,?,?)',
                           (item['id'], title, clean_line(who, 40, '谁在做'), state, dbm.now())).lastrowid
        return {}, dict(step=sid, text=f'加步骤：{title}')

    return mutate(conn, ref, actor, 'step', apply, key=key, request=dict(title=title, who=who, state=state))


def set_step(conn, ref, step_id, *, actor, state=None, who=None, title=None, key=None):
    if state is not None and state not in STEP_STATES:
        fail('invalid', f'步骤状态是 {" / ".join(STEP_STATES)}')

    def apply(item):
        row = dbm.one(conn, 'SELECT * FROM item_steps WHERE id=? AND item_id=?', int(step_id), item['id'])
        if not row:
            fail('not_found', f'事项 #{item["num"]} 没有步骤 {step_id}')
        changes = {k: v for k, v in (('state', state), ('who', who), ('title', title)) if v is not None}
        if not changes:
            fail('invalid', '没有要改的内容')
        changes['updated_at'] = dbm.now()
        conn.execute(f'UPDATE item_steps SET {", ".join(k + "=?" for k in changes)} WHERE id=?', (*changes.values(), row['id']))
        return {}, dict(step=row['id'], text=f'步骤「{row["title"]}」' + (f' → {state}' if state else ' 更新'))

    return mutate(conn, ref, actor, 'step', apply, key=key, request=dict(step=step_id, state=state, who=who, title=title))


# ---------- 归类 ----------

def _groups_file():
    return Path(host.studio.HOME) / 'item-groups.jsonc'


def groups():
    path = _groups_file()
    if not path.is_file():
        path = Path(__file__).resolve().parent / 'groups.jsonc'
    try:
        data = types.jsonc(path.read_text(encoding='utf-8'))
        return [g for g in data if isinstance(g, dict) and g.get('id') and g.get('title')]
    except (ValueError, OSError):
        return []


def add_group(group_id, title, parent='', projects=()):
    if not re.fullmatch(r'[a-z0-9][a-z0-9_-]*(\.[a-z0-9\u4e00-\u9fff_-]+)*', group_id):
        fail('invalid', '归类 id 用小写字母、数字、-、_，子类写成 父.子')
    out = groups()
    if parent and parent not in {g['id'] for g in out}:
        fail('invalid', f'没有父归类 {parent}')
    entry = next((g for g in out if g['id'] == group_id), None)
    if not entry:
        entry = dict(id=group_id)
        out.append(entry)
    entry['title'] = clean_line(title, 40, '归类名')
    if parent:
        entry['parent'] = parent
    if projects:
        entry['projects'] = sorted(set(entry.get('projects') or []) | set(projects))
    path = _groups_file()
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('// 事项归类（机主可改）\n' + json.dumps(out, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    return entry


def group_of_project(film_id):
    return next((g['id'] for g in groups() if film_id in (g.get('projects') or [])), '')
