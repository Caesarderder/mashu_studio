"""规则台账与减法（#55）：守则、用户偏好、方针、各角色提示词、各项目 rules.md 里的每条规则一行。

台账记：规则原文、来源条目（哪条自迭代建议加的）、守护（测试 / hook / 检查脚本）、最近一次被触发的时间和计数、首次出现时间。
「被触发」按规则里的 `命令` / mashu 子命令这类可测的词，在近 N 天的消息里找；规则里没有可测的词就标「不可测」，不算没触发。
减法候选（每周）：N 天没被触发且没有守护的规则、重复的规则、#52 报的超预算项。进同一套分流，建议删除或合并。
总量上限复用 #52 的预算（context_budget.rules_items 等）；超上限时新规则必须先删一条旧的（adopt --replaces）。
局部修改：规则文件只能经 `mashu self-iterate rule add|edit|archive` 一行一行改，由脚本合并，不让模型整份重写。
"""
import datetime
import difflib
import hashlib
import json
from pathlib import Path
import re
import subprocess
import time

import studio
from studio import cfg, one, rows

import context_budget as ctxbudget

TABLE = """
CREATE TABLE IF NOT EXISTS self_iterate_rules(
  id TEXT PRIMARY KEY, file TEXT, category TEXT, text TEXT, source_item INTEGER, guard TEXT, first_seen REAL, last_seen REAL,
  last_hit REAL, hits INTEGER DEFAULT 0, measurable INTEGER DEFAULT 0, removed_at REAL);
"""
_BACKTICK = re.compile(r'`([^`\n]{4,60})`')
_MASHU_CMD = re.compile(r'\bmashu(?:-dev)? [a-z][\w-]+')
_GENERIC = {'mashu', 'main', 'json', 'true', 'false', 'none', 'git add', 'git commit'}


def si():
    import selfiter
    return selfiter


def short(t, n):
    return si().short(t, n)


def rule_files(conn):
    """[(显示名, 路径, 类别)]。守则 → rules_items（有上限）；其余没有条数上限。"""
    out = []
    for name in si().RULE_FILES:
        out.append((f'docs/memory/{name}', studio.MEMORY / name, 'rules_items' if name == '守则.md' else 'memory'))
    for name in si().RULE_PROMPTS:
        out.append((f'mashu/prompts/{name}', studio.PROMPTS / name, 'prompt'))
    for f in studio.films(conn):
        out.append((f'{f["id"]}/.mashu/rules.md', studio.film_docs(f) / 'rules.md', f'project:{f["id"]}'))
    return [(n, p, c) for n, p, c in out if Path(p).exists()]


def norm(line):
    t = re.sub(r'^\s*(?:[-*+]|\d+[.、)])\s+', '', line)
    return re.sub(r'\s+', ' ', t).strip()


def parse_rules(text):
    """顶格的列表条目 → [规则原文]（缩进的子项归上一条，不单算）。"""
    body = studio.strip_frontmatter(text or '')
    return [norm(l) for l in body.splitlines() if ctxbudget.ITEM.match(l) and len(norm(l)) >= 12]


def rule_id(file, text):
    return hashlib.sha1(f'{file}\n{text}'.encode()).hexdigest()[:10]


def tokens_of(text):
    """规则里能拿来数「有没有被用到」的词：反引号里的命令 / 文件名 / 配置键，和 mashu 子命令。"""
    toks = [t.strip() for t in _BACKTICK.findall(text)] + _MASHU_CMD.findall(text)
    out = []
    for t in toks:
        if len(t) >= 4 and t.lower() not in _GENERIC and t not in out and not re.fullmatch(r'[\d.\-/ ]+', t):
            out.append(t)
    return out[:4]


def _first_seen(repo, path, text):
    """规则第一次出现的时间：git 里第一次加这行的提交；查不到用文件修改时间。"""
    try:
        rel = Path(path).resolve().relative_to(Path(repo).resolve())
        r = subprocess.run(['git', '-C', str(repo), 'log', '--format=%ct', '--reverse', '-S', text[:60], '--', str(rel)],
                           capture_output=True, text=True, timeout=10)
        first = (r.stdout or '').split()
        if first:
            return float(first[0])
    except Exception:
        pass
    try:
        return Path(path).stat().st_mtime
    except OSError:
        return time.time()


def sync_rules(conn, now=None):
    """读各规则文件，台账补新规则、标记消失的、刷新触发情况。返回 dict(total, new, removed)。"""
    now = now or time.time()
    conn.executescript(TABLE)
    seen, new = set(), 0
    items = rows(conn, 'SELECT id, change, guard, title FROM self_iterate_items WHERE status IN ("采纳","已覆盖") AND section="suggestion"')
    for name, path, cat in rule_files(conn):
        for text in parse_rules(Path(path).read_text(errors='replace')):
            rid = rule_id(name, text)
            seen.add(rid)
            toks = tokens_of(text)
            have = one(conn, 'SELECT id FROM self_iterate_rules WHERE id=?', rid)
            if have:
                conn.execute('UPDATE self_iterate_rules SET last_seen=?, removed_at=NULL, measurable=? WHERE id=?', (now, 1 if toks else 0, rid))
                continue
            src = next((x for x in items if len(text) >= 14 and text[:24] in (x['change'] or '')), None)
            conn.execute('INSERT INTO self_iterate_rules(id, file, category, text, source_item, guard, first_seen, last_seen, measurable) '
                         'VALUES(?,?,?,?,?,?,?,?,?)', (rid, name, cat, text, src['id'] if src else None, (src or {}).get('guard') or '',
                                                       _first_seen(studio.CONTENT, path, text), now, 1 if toks else 0))
            new += 1
    removed = 0
    for r in rows(conn, 'SELECT id FROM self_iterate_rules WHERE removed_at IS NULL'):
        if r['id'] not in seen:
            conn.execute('UPDATE self_iterate_rules SET removed_at=? WHERE id=?', (now, r['id']))
            removed += 1
    conn.commit()
    refresh_hits(conn, now)
    return dict(total=len(seen), new=new, removed=removed)


def refresh_hits(conn, now=None, days=None):
    """规则里可测的词在近 N 天消息里出现的最近时间和次数。"""
    now = now or time.time()
    days = int(days or cfg('self_iterate_rule_stale_days') or 30)
    msgs = [(si().ts_of(m['ts']) or 0, m['text'] or '') for m in
            rows(conn, 'SELECT ts, text FROM messages WHERE sender NOT IN ("executive") ORDER BY id DESC LIMIT 30000')]
    msgs = [(t, x) for t, x in msgs if now - t <= days * 86400]
    for r in rows(conn, 'SELECT id, text FROM self_iterate_rules WHERE removed_at IS NULL'):
        toks = tokens_of(r['text'])
        if not toks:
            continue
        hits, last = 0, None
        for t, x in msgs:
            if any(k in x for k in toks):
                hits += 1
                last = max(last or 0, t)
        conn.execute('UPDATE self_iterate_rules SET hits=?, last_hit=? WHERE id=?', (hits, last, r['id']))
    conn.commit()


def stale_rules(conn, now=None, days=None):
    """N 天没被触发、可测、没有守护、也不是刚加的规则。"""
    now = now or time.time()
    days = int(days or cfg('self_iterate_rule_stale_days') or 30)
    return [r for r in rows(conn, 'SELECT * FROM self_iterate_rules WHERE removed_at IS NULL AND measurable=1 AND hits=0 '
                                   'AND (guard IS NULL OR guard="") ORDER BY first_seen')
            if now - float(r['first_seen'] or now) >= days * 86400]


def duplicate_rules(conn, ratio=0.86):
    out = []
    by = {}
    for r in rows(conn, 'SELECT * FROM self_iterate_rules WHERE removed_at IS NULL ORDER BY first_seen'):
        by.setdefault(r['category'], []).append(r)
    for cat, rs in by.items():
        for i, a in enumerate(rs):
            for b in rs[i + 1:]:
                sm = difflib.SequenceMatcher(None, a['text'], b['text'])
                if sm.real_quick_ratio() >= ratio and sm.quick_ratio() >= ratio and sm.ratio() >= ratio:
                    out.append((a, b))
    return out


def caps(conn):
    """每类规则的条数与上限：守则用 #52 的 rules_items；其余没有上限。"""
    lim = studio.context_limits()
    n = one(conn, 'SELECT COUNT(*) n FROM self_iterate_rules WHERE removed_at IS NULL AND category="rules_items"')['n']
    return dict(rules_items=dict(count=n, limit=lim['rules_items'], over=n > lim['rules_items']))


def summary(conn):
    conn.executescript(TABLE)
    live = rows(conn, 'SELECT category, COUNT(*) n, SUM(measurable) m, SUM(CASE WHEN guard!="" AND guard IS NOT NULL THEN 1 ELSE 0 END) g '
                      'FROM self_iterate_rules WHERE removed_at IS NULL GROUP BY category')
    return dict(by_category=live, total=sum(x['n'] for x in live), stale=[dict(id=r['id'], file=r['file'], text=r['text'])
                                                                          for r in stale_rules(conn)][:20],
                caps=caps(conn))


def ledger_text(conn):
    s = summary(conn)
    out = [f'规则台账：{s["total"]} 条（来源：守则 / 用户偏好 / 方针 / 各角色提示词 / 各项目 rules.md）']
    for x in s['by_category']:
        out.append(f'  {x["category"]}：{x["n"]} 条，可测 {x["m"] or 0}，有守护 {x["g"] or 0}')
    for k, c in s['caps'].items():
        out.append(f'  上限 {k}：{c["count"]}/{c["limit"]}' + ('（超了：新规则必须先删一条旧的，adopt --replaces）' if c['over'] else ''))
    out.append(f'  {cfg("self_iterate_rule_stale_days")} 天没被触发、可测、没守护的：{len(s["stale"])} 条')
    out += [f'    - [{x["file"]}] {short(x["text"], 90)}（{x["id"]}）' for x in s['stale']]
    return '\n'.join(out)


# ---------- 减法候选 ----------

def _exists(conn, title):
    return one(conn, 'SELECT id FROM self_iterate_items WHERE title=? AND day>=?', title,
               (datetime.date.today() - datetime.timedelta(days=60)).isoformat())


def subtraction_candidates(conn, create=True, limit=None):
    """每周一组减法候选：→ [dict(title, evidence, change, target)]；create=True 时写成待定条目（route=用户，source=减法）。"""
    limit = int(limit or cfg('self_iterate_subtraction_max') or 3)
    cands = []
    try:
        rep = studio.context_report(conn, days=7)
        for x in (rep.get('checks') or []):
            if x.get('over'):
                cands.append(dict(title=f'减法：{x["label"]}超预算，删一批再加新的', target=x.get('path') or '', area='rules',
                                  evidence=f'#52 上下文预算：{x["reason"]}',
                                  change=f'{x["label"]} 现 {x["value"]}{x["unit"]}，上限 {x["limit"]}。挑最久没触发或已写进代码的条目移入存档，直到不超标。'))
        for e in (rep.get('entries') or []):
            if e.get('over'):
                who = f'{e.get("project") or "全局"} · {studio.CONTEXT_ROLE_LABEL[e["role"]]}'
                cands.append(dict(title=f'减法：{who}的常驻提示 {e["tokens"]} token 超预算', target=who, area='prompt',
                                  evidence=f'#52 上下文预算：{who} 常驻 {e["chars"]} 字 ≈ {e["tokens"]} token',
                                  change='按「最大的几段」逐段看哪些是一次性的事或已有代码强制的，删或移走。'))
    except Exception:
        pass
    for r in stale_rules(conn)[:2]:
        cands.append(dict(title=f'减法：{r["file"]} 里一条规则 {cfg("self_iterate_rule_stale_days")} 天没触发过：{short(r["text"], 40)}',
                          target=r['file'], area='rules',
                          evidence=f'规则台账：「{short(r["text"], 120)}」近 {cfg("self_iterate_rule_stale_days")} 天消息里没出现它提到的 {"、".join(tokens_of(r["text"]))}，没有守护，来源条目 {r["source_item"] or "无"}',
                          change=f'删除或移入存档：mashu self-iterate rule archive --file {Path(r["file"]).name} --match "{short(r["text"], 24)}"'))
    for a, b in duplicate_rules(conn)[:1]:
        cands.append(dict(title=f'减法：重复规则合并：{short(a["text"], 40)}', target=f'{a["file"]}；{b["file"]}', area='rules',
                          evidence=f'规则台账：两条内容几乎一样：「{short(a["text"], 100)}」≈「{short(b["text"], 100)}」',
                          change='保留写得更清楚的一条，另一条移入存档。'))
    out = []
    for c in cands:
        if len(out) >= limit:
            break
        if _exists(conn, c['title']):
            continue
        out.append(c)
        if create:
            run = one(conn, 'SELECT id FROM self_iterate_runs ORDER BY id DESC LIMIT 1')
            conn.execute('INSERT INTO self_iterate_items(run_id, day, section, area, target, title, evidence, change, priority, status, '
                         'signal, source, route, scope, guard_note) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)',
                         ((run or {}).get('id') or 0, studio.today(), 'suggestion', c['area'], c['target'], c['title'], c['evidence'],
                          c['change'], '低', '待定', json.dumps(dict(kind='none', query='', expect=''), ensure_ascii=False), '减法', '用户',
                          '麻薯', '人工确认：删除后一周内没有 agent 因缺这条规则犯同类错'))
    if create and out:
        conn.commit()
    return out


# ---------- 局部修改规则文件 ----------

def rule_path(name):
    p = Path(name)
    if p.is_absolute() or '..' in p.parts or p.suffix != '.md':
        raise ValueError(f'规则文件要写 docs/memory 下的文件名（如 守则.md）：{name}')
    full = Path(studio.MEMORY) / p
    if not full.exists():
        raise ValueError(f'找不到 {full}')
    return full


def rule_edit(op, name, text='', match=''):
    """加一行 / 改一行 / 移入存档。match 必须在文件里恰好命中一行。返回说明。"""
    path = rule_path(name)
    lines = path.read_text().splitlines()
    if op == 'add':
        t = text.strip()
        if not t:
            raise ValueError('add 要 --text')
        t = t if re.match(r'^(?:[-*+]|\d+[.、)])\s', t) else '- ' + t
        if any(norm(l) == norm(t) for l in lines):
            raise ValueError('这一行已经有了')
        last = max((i for i, l in enumerate(lines) if ctxbudget.ITEM.match(l)), default=len(lines) - 1)
        lines.insert(last + 1, t)
        path.write_text('\n'.join(lines) + '\n')
        return f'已在 {path.name} 加一行'
    hit = [i for i, l in enumerate(lines) if match and match in l]
    if len(hit) != 1:
        raise ValueError(f'--match「{match}」要恰好命中一行，实际 {len(hit)} 行' + ('：' + '；'.join(short(lines[i], 40) for i in hit[:4]) if hit else ''))
    i = hit[0]
    if op == 'edit':
        if not text.strip():
            raise ValueError('edit 要 --text（新的整行）')
        new = text.strip()
        if not re.match(r'^(?:[-*+]|\d+[.、)])\s', new):
            m = re.match(r'^\s*(?:[-*+]|\d+[.、)])\s+', lines[i])
            new = (m.group(0) if m else '') + new
        lines[i] = new
        path.write_text('\n'.join(lines) + '\n')
        return f'已改 {path.name} 第 {i + 1} 行'
    if op == 'archive':
        arch = Path(studio.MEMORY) / 'archive' / '规则存档.md'
        arch.parent.mkdir(parents=True, exist_ok=True)
        with open(arch, 'a') as fh:
            fh.write(f'- [{datetime.date.today().isoformat()} 来自 {path.name}] {lines[i].lstrip("-*+ ").strip()}\n')
        del lines[i]
        path.write_text('\n'.join(lines) + '\n')
        return f'已把 {path.name} 第 {i + 1} 行移入 archive/规则存档.md'
    raise ValueError(f'未知操作 {op}')
