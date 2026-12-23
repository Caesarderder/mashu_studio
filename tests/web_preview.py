#!/usr/bin/env python3
"""隔离预览：用编出来的项目、对话和 Task 打开网页，不碰正式数据，也不改任何全局配置。

    python3 tests/web_preview.py                      # 平常的一天，http://127.0.0.1:8796/
    python3 tests/web_preview.py --data stress        # 压力数据；empty 是没有等处理的事
    python3 tests/web_preview.py --web <另一份 web/>   # 用同一份数据打开别的网页版本，做对比

和正式服务的区别：HOME、state、tmux、hooks 全指到一个临时目录，不跑调度器，不走 server.main()（它会改写全局 hooks 并装 git 钩子）。
Task 接口在后台线合入前由本文件按约定应答；合入后删掉 Demo 这一段，页面不用改。
"""
import argparse
import atexit
import copy
import json
import os
import re
import secrets
import shutil
import sys
import tempfile
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

ROOT = Path(__file__).resolve().parent.parent
FIXTURE = ROOT / 'tests' / 'fixtures' / 'task_demo.json'
SHOTS = ROOT / '.mashu' / 'preview' / 'shots'      # 真实画面只在本机，不进 git；没有时网页显示占位


def isolate(base, port):
    """必须在 import studio 之前调用。HOME 也换掉：Path.home() 下的账号、hooks、记录一概读不到、写不到。"""
    for key in [k for k in os.environ if k.startswith('MASHU_')]:
        del os.environ[key]
    env = dict(HOME=base / 'home', MASHU_HOME=base / 'state', MASHU_CONTENT=base / 'content', MASHU_MEMORY=base / 'content' / 'memory',
               MASHU_AGY_HOOKS=base / 'home' / 'agy-hooks.json', MASHU_GEMINI_HOME=base / 'home' / 'gemini', MASHU_CODEX_USER_HOME=base / 'home' / 'codex')
    for p in (base / 'home', base / 'state', base / 'content' / 'memory'):
        p.mkdir(parents=True, exist_ok=True)
    shutil.copytree(ROOT / 'playbooks', base / 'content' / 'playbooks', dirs_exist_ok=True)
    os.environ.update({k: str(v) for k, v in env.items()})
    os.environ.update(MASHU_PORT=str(port), MASHU_TMUX=f'mashu-preview-{port}', MASHU_TMUX_SOCKET=f'mashu-preview-{port}', MASHU_NO_BG_REFRESH='1')
    sys.path.insert(0, str(ROOT / 'mashu'))


# ---------- Task：按接口约定应答（只在内存里） ----------
CARD = ('id', 'num', 'title', 'type', 'type_label', 'mark', 'layout', 'group', 'status', 'headline', 'ask', 'bot', 'workspace', 'progress',
        'cover', 'media_count', 'updated_at', 'unseen', 'version', 'workers_running')
ORDER = dict(needs_you=0, working=1, waiting=2, planned=3, done=4, canceled=5)


class Demo:
    def __init__(self, mode, uploads):
        self.src = json.loads(FIXTURE.read_text(encoding='utf-8'))
        self.mode, self.uploads, self.now, self.lock = mode, uploads, time.time(), threading.RLock()
        self.done, self.log = {}, []
        raws = copy.deepcopy(self.src['normal'])
        if mode == 'empty':
            for r in raws:
                if str(r['num']) in self.src['empty']:
                    r.update(self.src['empty'][str(r['num'])])
                    r.pop('ask', None)
        if mode == 'stress':
            raws += copy.deepcopy(self.src['stress'])
        raws = [dict(r, order=i) for i, r in enumerate(raws)] + self.src['past'][:205 if mode == 'stress' else 42]
        self.proposals = [] if mode == 'empty' else copy.deepcopy(self.src['proposals'])
        self.items = [self.finish(r) for r in raws]

    def stamp(self, ago=0):
        return self.now - ago * 60

    def pic(self, x):
        if x and x.get('file'):
            x['path'] = str(self.uploads / x.pop('file'))
        return x

    def bot_of(self, bid):
        for w in self.src['workspaces']:
            for i, b in enumerate(w['bots']):
                if b['id'] == bid:
                    return dict(b, channel=w['id'] if i == 0 else f'{w["id"]}@{b["id"]}'), dict(id=w['id'], title=w['title'])
        return dict(id='mashu', name='麻薯', channel='assistant'), None

    def finish(self, r):
        t, num = self.src['types'][r['type']], r['num']
        bot, space = self.bot_of(self.src['owner'].get(str(num)) or self.src['by_group'][r['group']])
        ws = r.get('workers') or []
        if isinstance(ws, int):
            role = self.src['roles'].get(r['type'], '处理')
            ws = [dict(name=f'{role} {i + 1}', state='working', note=r['headline']) for i in range(ws)]
        ws = [dict(w, id=f'w{num}-{i + 1}', channel=f'{(space or {}).get("id", "")}/w{num}-{i + 1}', started_at=self.stamp(r['ago'] + 45 + i * 30)) for i, w in enumerate(ws)]
        for b in r.get('blocks') or []:
            if b['kind'] == 'gallery':
                b['items'] = [self.pic(x) for x in b['items']]
        return dict(id=f'it_{num}', num=num, title=r['title'], type=r['type'], type_label=t['label'], mark=t['mark'], layout=t['layout'], group=r['group'],
                    status=r['status'], headline=r['headline'], ask=dict(r['ask'], id=f'ask_{num}') if r.get('ask') and r['status'] == 'needs_you' else None,
                    bot=bot, workspace=space, progress=r.get('progress'), cover=self.pic(r.get('cover')), media_count=r.get('media_count') or 0,
                    updated_at=self.stamp(r['ago']), unseen=bool(r.get('unseen')), version=1, order=r.get('order', 10**6), done_means=r.get('done_means') or '',
                    fields={}, blocks=r.get('blocks') or [], assets=[], workers=ws, workers_running=sum(w['state'] == 'working' for w in ws), steps=self.plan(r, ws),
                    events=[dict(id=f'e{num}-{i}', at=self.stamp(e['ago']), who=bot['name'] if e['who'] == '麻薯' else e['who'], text=e['text']) for i, e in enumerate(r.get('events') or [])])

    def plan(self, r, ws):
        if r.get('steps'):
            return [dict(title=s[0], state=s[1], workers=[ws[s[2]]] if len(s) > 2 else []) for s in r['steps']]
        p = r.get('progress') or {}
        if p.get('steps') and r['status'] != 'done':
            out = []
            for i, name in enumerate(p['steps']):
                st = 'done' if i < p['done'] else 'now' if i == p['done'] else 'todo'
                mine = [w for w in ws if w['state'] == 'working'] if st == 'now' else [w for w in ws if w['state'] != 'working'] if i == p['done'] - 1 else []
                out.append(dict(title=name, state=st, workers=mine))
            return out
        return [dict(title=w['name'], state='now' if w['state'] == 'working' else 'done', workers=[w]) for w in ws]

    @staticmethod
    def card(it):
        return {k: it[k] for k in CARD if it.get(k) is not None}

    def find(self, ref):
        return next((i for i in self.items if ref in (i['id'], str(i['num']))), None)

    def within(self, gid):
        return {gid} | {g['id'] for g in self.src['groups'] if g.get('parent') == gid}

    def home(self):
        pick = lambda *st: sorted((i for i in self.items if i['status'] in st), key=lambda i: i['order'])      # noqa: E731
        groups = []
        for g in self.src['groups']:
            counts = {}
            for i in self.items:
                if i['group'] in self.within(g['id']):
                    counts[i['status']] = counts.get(i['status'], 0) + 1
            groups.append(dict(g, counts=counts))
        return dict(manager=dict(id='mashu', name='麻薯', state='idle', brief=dict(text=self.src['brief'][self.mode], at=self.stamp(50))),
                    needs_you=[self.card(i) for i in pick('needs_you')], tasks=[self.card(i) for i in pick('working', 'waiting')], parked=[self.card(i) for i in pick('planned')],
                    done_today=[self.card(i) for i in pick('done') if i['updated_at'] > self.now - 12 * 3600], proposals=self.proposals, total=len(self.items), groups=groups,
                    workers=dict(running=sum(i['workers_running'] for i in self.items)))

    def listing(self, q):
        one = lambda k: (q.get(k) or [''])[0]      # noqa: E731
        items = [i for i in self.items if not one('group') or i['group'] in self.within(one('group'))]
        word = one('q').strip().lower().lstrip('#')
        if word:
            items = [i for i in items if word in f'{i["num"]} {i["title"]} {i["headline"]} {i["type_label"]} {(i["workspace"] or {}).get("title", "")} {i["bot"]["name"]}'.lower()]
        for key in ('type', 'status'):
            if one(key):
                items = [i for i in items if i[key] == one(key)]
        items.sort(key=lambda i: -i['updated_at'])
        at, size = int(one('cursor') or 0), int(one('limit') or 60)
        return dict(items=[self.card(i) for i in items[at:at + size]], next_cursor=str(at + size) if len(items) > at + size else None, total=len(items))

    def act(self, ref, d):
        it = self.find(ref)
        if not it:
            return 404, {'error': '没有这件 Task'}
        if not d.get('key'):
            return 400, {'error': '缺少 key'}
        if d['key'] in self.done:
            return 200, dict(self.done[d['key']], duplicate=True)
        if d.get('version') != it['version']:
            return 409, {'error': '这件 Task 刚更新过', 'item': self.card(it)}
        say = lambda text: it['events'].insert(0, dict(id=secrets.token_hex(4), at=time.time(), who='你', text=text))      # noqa: E731
        action, text = d.get('action'), str(d.get('text') or '').strip()
        if action == 'answer':
            opt = next((o for o in (it.get('ask') or {}).get('options', []) if o['id'] == d.get('option')), None)
            if not opt:
                return 400, {'error': '这个选项不在里面'}
            say(f'选了「{opt["label"]}」')
            it.update(status='working', headline=f'你定了「{opt["label"]}」，正在照办', ask=None)
        elif action == 'accept':
            say('验收通过')
            it.update(status='done', headline='你验收通过了', ask=None)
        elif action == 'return':
            if not text:
                return 400, {'error': '退回要写一句原因'}
            say(f'退回：{text}')
            it.update(status='working', headline='你退回了，正在按你说的改', ask=None)
        elif action == 'comment' and text:
            say(text)
        elif action == 'set_status' and d.get('status') in ORDER:
            it.update(status=d['status'], headline='拿回来了，麻薯在安排谁来做' if d['status'] == 'working' else it['headline'])
        elif action == 'move':
            rest = sorted((i for i in self.items if i is not it and i['status'] in ('working', 'waiting')), key=lambda i: i['order'])
            at = next((n for n, i in enumerate(rest) if i['id'] == d.get('before')), len(rest))
            for n, i in enumerate(rest[:at] + [it] + rest[at:]):
                i['order'] = n
        else:
            return 400, {'error': f'不认识的动作 {action}'}
        if action != 'move':
            it.update(version=it['version'] + 1, updated_at=time.time())
        self.log.append(dict(num=it['num'], action=action))
        self.done[d['key']] = dict(ok=True, item=self.card(it))
        return 200, self.done[d['key']]

    def add(self, text):
        has = lambda *ws: any(w in text for w in ws)      # noqa: E731
        group = 'xianjue' if has('仙诀') else 'sanguo' if has('三国') else 'builda' if has('工单', 'Builda', 'builda', '网页', 'App') else 'company'
        kind = 'research' if has('调研', '查一下') else 'reminder' if has('提醒', '记得') else {'builda': 'ticket', 'company': 'research'}.get(group, 'feature')
        num = max(i['num'] for i in self.items) + 1
        it = self.finish(dict(num=num, title=re.sub(r'[。.!！]+$', '', text)[:60], type=kind, group=group, status='working', headline='刚加上，在看怎么做', ago=0,
                              order=min(i['order'] for i in self.items) - 1, events=[dict(ago=0, who='你', text='加了这件 Task')]))
        it.update(updated_at=time.time(), headline=f'刚加上，{it["bot"]["name"]}在看怎么做')
        self.items.append(it)
        return it

    def once(self, key, run):
        if not key:
            return 400, {'error': '缺少 key'}
        if key not in self.done:
            self.done[key] = run()
        return 200, self.done[key]

    def propose(self, d):
        def run():
            yes = [self.card(self.add(p['title'])) for p in self.proposals if p['id'] in d.get('accept', [])]
            self.proposals = [p for p in self.proposals if p['id'] not in d.get('accept', []) + d.get('reject', [])]
            return dict(ok=True, tasks=yes)
        return self.once(d.get('key'), run)

    def handle(self, method, path, q, body):
        """返回 (状态码, 数据)；不是 Task 接口返回 None，交给原来的服务。"""
        seg = [unquote(s) for s in path.strip('/').split('/')][1:]
        with self.lock:
            if method == 'GET' and seg == ['home']:
                return 200, self.home()
            if method == 'GET' and seg == ['items']:
                return 200, self.listing(q)
            if method == 'GET' and seg[:1] == ['items'] and len(seg) == 2:
                it = self.find(seg[1])
                if not it:
                    return 404, {'error': '没有这件 Task'}
                it['unseen'] = False
                return 200, {k: v for k, v in dict(it, events=it['events'][:5], events_cursor='5' if len(it['events']) > 5 else None).items() if v is not None}
            if method == 'POST' and seg == ['items']:
                text = str(body.get('text') or '').strip()
                return self.once(body.get('key'), lambda: dict(item=self.card(self.add(text)))) if text else (400, {'error': '写一句要做什么'})
            if method == 'POST' and seg[:1] == ['items'] and seg[2:] == ['action']:
                return self.act(seg[1], body)
            if method == 'POST' and seg == ['proposals']:
                return self.propose(body)
        return None


# ---------- 项目、bot、worker 会话和聊天：写进临时库，由原来的服务按真实逻辑读出来 ----------
def seed(studio, demo):
    conn = studio.db()
    studio.CONFIG_OVERRIDES.update(notify=False, self_iterate_weekly_enabled=False, scan_roots=[], tmux_socket=os.environ['MASHU_TMUX_SOCKET'])
    for w in demo.src['workspaces']:
        d = studio.CONTENT / 'projects' / w['id']
        d.mkdir(parents=True, exist_ok=True)
        studio.greenlight(conn, str(d), w['id'], w['title'])
        studio.ensure_main_bot(conn, w['id'])
        main = studio.default_bot(conn, w['id'])['id']
        for i, b in enumerate(w['bots']):
            if i:
                got = studio.bot_add(conn, w['id'], b['id'])['id']
                studio.bot_edit(conn, w['id'], got, name=b['name'])
            else:
                studio.bot_edit(conn, w['id'], main, name=b['name'])
    detail = {}
    for it in sorted(demo.items, key=lambda i: i['num']):
        for w in it['workers']:
            film = it['workspace']['id']
            key = w['channel'].split('/')[1]
            bid = studio.default_bot(conn, film)['id'] if '@' not in it['bot']['channel'] else it['bot']['id']
            studio.film_dir(film).mkdir(parents=True, exist_ok=True)
            num = (studio.one(conn, 'SELECT MAX(num) n FROM sequences WHERE film_id=?', film)['n'] or 0) + 1
            conn.execute('INSERT INTO sequences(film_id,key,num,slug,title,brief,created_at,bot) VALUES(?,?,?,?,?,?,?,?)', (film, key, num, key, w['name'], it['title'], studio.now_iso(), bid))
            sd = studio.seq_dir(studio.film(conn, film), key)
            sd.mkdir(parents=True, exist_ok=True)
            st = studio.new_seq_state(key, w['name'], it['title'])
            (sd / 'state.json').write_text(json.dumps(st, ensure_ascii=False), encoding='utf-8')
            detail[w['channel']] = dict(status='shooting' if w['state'] == 'working' else 'done', detail=w['note'], since=w['started_at'], seen=True)
            say = lambda ago, who, kind, text, ch=w['channel']: message(studio, conn, ago, who, ch, kind, text)      # noqa: E731
            t0 = (demo.now - w['started_at']) / 60
            say(t0, 'producer', 'mail', f'**{it["title"]}**\n\n' + (f'怎样算做完：{it["done_means"]}\n\n' if it['done_means'] else '') + '只做这一件，做完把结果交给我。')
            say(max(1, t0 - 24), 'crew', 'reply', w['note'] + ('。做完了，结果和截图已经放到 Task 上。' if w['state'] == 'done' else '。'))
    for m in demo.src['chat'][demo.mode]:
        ago = -(time.mktime(time.strptime(m['at'][:19], '%Y-%m-%dT%H:%M:%S')) - time.timezone) / 60
        message(studio, conn, ago, 'executive' if m['who'] == 'me' else 'assistant', 'assistant', 'chat' if m['who'] == 'me' else 'reply', m['text'])
    for w in demo.src['workspaces']:
        for i, b in enumerate(w['bots']):
            mine = [x for x in demo.items if x['bot']['id'] == b['id'] and x['status'] in ('needs_you', 'working', 'waiting')]
            ch = w['id'] if i == 0 else f'{w["id"]}@{b["id"]}'
            run = sum(x['workers_running'] for x in mine)
            detail[ch] = dict(status='shooting' if run else 'idle', detail=f'{run} 个 worker 在做' if run else '没有在跑的事', since=demo.now - 900)
            for n, x in enumerate(mine[:3]):
                message(studio, conn, 300 - n * 60, 'assistant', ch, 'mail', f'#{x["num"]} {x["title"]}\n\n' + (f'怎样算做完：{x["done_means"]}' if x['done_means'] else '先看怎么做。'))
                message(studio, conn, 280 - n * 60, 'producer', ch, 'reply', x['headline'] + '。')
    conn.execute('INSERT OR REPLACE INTO meta(k,v) VALUES("preview","1")')
    conn.commit()
    return detail


def message(studio, conn, ago, who, channel, kind, text):
    mid = studio.post(conn, who, channel, kind, text, target='assistant' if who == 'executive' else 'web')
    ts = time.strftime('%Y-%m-%dT%H:%M:%S', time.localtime(time.time() - ago * 60))
    conn.execute('UPDATE messages SET ts=?, delivered=1 WHERE id=?', (ts, mid))
    conn.commit()


def build(mode='normal', port=8796, web=None, base=None):
    """建好隔离环境并返回 (http 服务, Demo)。测试和命令行共用。"""
    base = Path(base or tempfile.mkdtemp(prefix='mashu-preview-'))
    atexit.register(shutil.rmtree, base, True)
    isolate(base, port)
    import server
    studio = server.studio
    uploads = studio.HOME / 'uploads' / 'demo'
    uploads.mkdir(parents=True, exist_ok=True)
    for f in SHOTS.glob('*.webp') if SHOTS.is_dir() else []:
        shutil.copy2(f, uploads / f.name)
    demo = Demo(mode, uploads)
    server.Handler.token = server.load_token()
    detail = seed(studio, demo)
    reads = {r['channel']: r['m'] for r in studio.rows(studio.db(), 'SELECT channel, MAX(id) m FROM messages GROUP BY channel')}
    if web:
        server.WEB = Path(web).resolve()

    def dress(state):      # 没有真的会话在跑：把演示里的状态贴到真实状态接口的结果上
        for f in state.get('films') or []:
            for s in f['sequences']:
                x = detail.get(f'{f["id"]}/{s["key"]}')
                if x:
                    s.update(status=x['status'], detail=x['detail'], detail_since=x['since'], seen=True)
            for b in f.get('bots') or []:
                x = detail.get(b['channel'])
                if x:
                    b.update(detail=x['detail'], detail_since=x['since'], producer=dict(b.get('producer') or {}, id=0, state=x['status'], alive=True, busy=x['status'] == 'shooting', name=b['name'], detail=x['detail'], detail_since=x['since']))
                    if b.get('is_default'):
                        f.update(producer=b['producer'], detail=x['detail'], detail_since=x['since'])
        state['assistant'] = dict(state.get('assistant') or {}, id=0, name='麻薯', alive=True, busy=False, state='idle')
        state['assistant_detail'] = '看了 6 个 bot 的汇报'
        return state

    class Handler(server.Handler):
        def _task(self, method):
            url = urlparse(self.path)
            q = parse_qs(url.query)
            if not re.match(r'^/api/(home|items|proposals)(/|$)', url.path):
                return False
            if not self.api_ok(q):
                self.send_json({'error': 'forbidden'}, 403)
                return True
            res = demo.handle(method, url.path, q, self.body() if method == 'POST' else {})
            if res is None:
                self.send_json({'error': 'not found'}, 404)
            else:
                self.send_json(res[1], res[0])
            return True

        def do_GET(self):
            return None if self._task('GET') else super().do_GET()

        def send_body(self, body, ctype, *args, **kw):
            if urlparse(self.path).path == '/' and ctype.startswith('text/html'):      # 演示里的旧消息都当读过，免得满屏未读数字
                body = body.replace(b'</head>', b"<script>if(!localStorage.getItem('mashu.seen'))localStorage.setItem('mashu.seen'," + json.dumps(json.dumps(reads)).encode() + b')</script></head>')
            return super().send_body(body, ctype, *args, **kw)

        def do_POST(self):
            return None if self._task('POST') else super().do_POST()

        def _send_state(self, conn, d, started, trace):
            return super()._send_state(conn, dress(copy.deepcopy(d)), started, trace)

    Handler.port = port
    httpd = server.ThreadingHTTPServer(('127.0.0.1', port), Handler)
    httpd.daemon_threads = True
    Handler.port = httpd.server_address[1]
    return httpd, demo


def main():
    p = argparse.ArgumentParser(description='隔离预览 Mashu 工作台网页（演示数据）')
    p.add_argument('--port', type=int, default=8796)
    p.add_argument('--data', choices=('normal', 'empty', 'stress'), default='normal')
    p.add_argument('--web', help='换一份 web/ 目录，默认是本仓库的')
    a = p.parse_args()
    if a.port in (8770, 18794):
        p.error('这个端口是正式服务的')
    httpd, _ = build(a.data, a.port, a.web)
    print(f'Mashu 工作台预览：http://127.0.0.1:{a.port}/　（演示数据，Ctrl+C 结束，结束后临时数据自动删除）', flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == '__main__':
    main()
