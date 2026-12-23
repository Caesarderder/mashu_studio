"""聊天「详细」模式的过程数据、多窗口订阅与断线续传、窗口里打开网页和本机文件、打码与越权。"""
import datetime
import http.client
import json
import os
import tempfile
import threading
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlsplit

from items_base import ItemsCase, bots, studio

import chat_trace  # noqa: E402
import open_window  # noqa: E402
import server  # noqa: E402

SECRETS = ['sk-ant-api03-ABCDEFGHIJKLMNOPQRSTUVWX', 'ghp_abcdefghijklmnopqrstuvwxyz012345', 'Bearer abcdef.ghijklmn-opqrstuv',
           'MASHU_API_TOKEN=s3cr3tValue99', '"password": "hunter2hunter2"', 'https://bob:pa55word@example.com/x',
           '?access_token=zzzz1111yyyy', '-----BEGIN RSA PRIVATE KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE KEY-----']
LEAKS = ['ABCDEFGHIJKLMNOPQRSTUVWX', 'ghp_abcdefghij', 'abcdef.ghijklmn', 's3cr3tValue99', 'hunter2hunter2', 'pa55word',
         'zzzz1111yyyy', 'MIIEowIBAAKCAQEA']


def stamp(n):
    return (datetime.datetime(2026, 12, 23, 1, 0, tzinfo=datetime.timezone.utc) + datetime.timedelta(seconds=n)).isoformat().replace('+00:00', 'Z')


class Transcript:
    """按 Claude 记录的形状一行行写。"""

    def __init__(self, path):
        self.path, self.n = Path(path), 0
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.path.touch()

    def add(self, kind, content, partial=False, **extra):
        self.n += 1
        entry = dict(type=kind, uuid=f'{self.path.stem}-{self.n}', timestamp=stamp(self.n), message=dict(content=content), **extra)
        with self.path.open('a') as f:
            f.write(json.dumps(entry, ensure_ascii=False) + ('' if partial else '\n'))

    def ask(self, text):
        self.add('user', text)

    def say(self, text, stop='end_turn'):
        self.add('assistant', [dict(type='text', text=text)])
        if stop:
            self.stop(stop)

    def stop(self, reason='end_turn'):
        self.add('assistant', [])
        lines = self.path.read_text().splitlines()
        entry = json.loads(lines[-1])
        entry['message']['stop_reason'] = reason
        self.path.write_text('\n'.join(lines[:-1] + [json.dumps(entry)]) + '\n')

    def think(self, text):
        self.add('assistant', [dict(type='thinking', thinking=text)])

    def call(self, ident, name, **params):
        self.add('assistant', [dict(type='tool_use', id=ident, name=name, input=params)])

    def result(self, ident, text, error=False, **extra):
        self.add('user', [dict(type='tool_result', tool_use_id=ident, content=text, is_error=error)], **extra)


class TraceCase(ItemsCase):
    def setUp(self):
        super().setUp()
        patcher = mock.patch.object(studio, 'CLAUDE_PROJECTS', self.base / 'claude-projects')
        patcher.start()
        self.addCleanup(patcher.stop)
        (studio.HOME / 'studio.json').write_text(json.dumps(dict(web=dict(token='webtoken-do-not-show'))))
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        old = server.Handler.token, server.Handler.port
        server.Handler.token, server.Handler.port = 't', self.port
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close(), thread.join(),
                                 setattr(server.Handler, 'token', old[0]), setattr(server.Handler, 'port', old[1])))
        self.addCleanup(open_window.close_all)

    def session(self, role, sid, **cols):
        cols = dict(role=role, name=role, state='running', claude_sid=sid, started_at=1, last_active=2, last_stop=0, **cols)
        cid = self.conn.execute(f'INSERT INTO cameras({",".join(cols)}) VALUES({",".join("?" * len(cols))})', list(cols.values())).lastrowid
        self.conn.commit()
        cam = studio.camera(self.conn, cid)
        return cam, Transcript(studio.transcript_file(self.conn, cam))

    def call(self, path, body=None, method=None):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=20)
        try:
            conn.request(method or ('POST' if body is not None else 'GET'), path,
                         body=json.dumps(body) if body is not None else None, headers={'X-Mashu-Token': 't'})
            res = conn.getresponse()
            return res.status, json.loads(res.read() or b'{}')
        finally:
            conn.close()

    def trace(self, channel='assistant', **q):
        code, data = self.call('/api/trace?channel=' + quote(channel) + ''.join(f'&{k}={quote(str(v))}' for k, v in q.items()))
        self.assertEqual(code, 200, data)
        return data


class TraceTest(TraceCase):
    def build(self):
        cam, t = self.session('assistant', 'aaaa')
        t.ask('<system-reminder>隐藏的提醒</system-reminder>[用户] 帮我看看首页')
        t.think('先读配置再改')
        t.call('b1', 'Bash', command='cat config.env', description='读配置')
        t.result('b1', '\n'.join(SECRETS) + '\nwebtoken-do-not-show\n' + 'x' * 9000 + '\n最后一行结论')
        t.call('e1', 'Edit', file_path='/p/app.js', old_string='a', new_string='b')
        t.result('e1', 'ok', toolUseResult=dict(structuredPatch=[dict(oldStart=1, oldLines=1, newStart=1, newLines=2,
                                                                     lines=['-const a = 1', '+const a = 2', '+const b = 3'])]))
        t.call('w1', 'Write', file_path='/p/new.md', content='一\n二\n')
        t.result('w1', 'created', toolUseResult=dict(type='create', structuredPatch=[]))
        t.call('e2', 'Edit', file_path='/p/bad.js', old_string='x', new_string='y')
        t.result('e2', '没找到要替换的内容', error=True)
        t.call('a1', 'Agent', description='查一下样式', subagent_type='Explore', prompt='找出样式文件')
        t.result('a1', '在 style.css', toolUseResult=dict(agentId='sub1'))
        sub = Transcript(t.path.with_suffix('') / 'subagents' / 'agent-sub1.jsonl')
        sub.add('user', '找出样式文件', isSidechain=True)
        sub.add('assistant', [dict(type='tool_use', id='g1', name='Grep', input=dict(pattern='color'))], isSidechain=True)
        sub.add('user', [dict(type='tool_result', tool_use_id='g1', content='style.css:3')], isSidechain=True)
        t.say('看完了，首页没问题。')
        return cam, t

    def test_one_turn_has_thinking_tools_files_and_subtask_all_redacted(self):
        cam, t = self.build()
        mid = studio.post(self.conn, 'assistant', 'assistant', 'reply', '看完了，首页没问题。', camera=cam)
        self.conn.execute('UPDATE messages SET ts=? WHERE id=?', (stamp(t.n + 1), mid))
        self.conn.commit()
        page = self.trace()
        [turn] = page['turns']
        self.assertEqual((turn['state'], turn['reply_id'], turn['tools'], turn['input']['source']), ('done', mid, 5, 'owner'))
        self.assertEqual(turn['input']['text'], '帮我看看首页')
        self.assertEqual([b['type'] for b in turn['blocks']], ['thinking', 'tool', 'tool', 'tool', 'tool', 'subtask', 'text'])
        bash, edit, write, bad, sub = turn['blocks'][1:6]
        self.assertEqual((bash['state'], bash['title'], bash['input'], bash['duration_ms']), ('ok', '读配置', 'cat config.env', 1000))
        self.assertTrue(bash['output_truncated'])
        self.assertIn('最后一行结论', bash['output'])
        self.assertLess(len(bash['output']), 2200)
        self.assertEqual([(f['path'], f['action'], f['added'], f['removed']) for f in turn['files']],
                         [('/p/app.js', 'edit', 2, 1), ('/p/new.md', 'create', 2, 0)])
        self.assertEqual((bad['state'], bad['files']), ('error', []))
        self.assertEqual((sub['agent'], sub['title'], sub['steps_available']), ('Explore', '查一下样式', True))
        self.assertEqual(self.trace(reply=mid)['turns'][0]['id'], turn['id'])

        def full(block, part):
            code, data = self.call(f'/api/trace/block?channel=assistant&turn={turn["id"]}&id={quote(block["id"])}&part={part}')
            self.assertEqual(code, 200, data)
            return data

        output = full(bash, 'output')
        self.assertIsNone(output['next'])
        self.assertIn('x' * 9000, output['text'])
        self.assertIn('+const b = 3', full(edit, 'diff')['text'])
        self.assertEqual([(b['name'], b['output']) for b in full(sub, 'steps')['blocks']], [('Grep', 'style.css:3')])
        everything = json.dumps([page, output, full(bash, 'input')], ensure_ascii=False)
        for leak in LEAKS + ['webtoken-do-not-show', '隐藏的提醒']:
            self.assertNotIn(leak, everything)
        self.assertEqual(self.call(f'/api/trace/block?channel=assistant&turn={turn["id"]}&id=nope&part=output')[0], 404)

    def test_redaction_keeps_ordinary_text(self):
        for text in ('maintenance_daily_tokens: 200000', 'token = get_token()', 'password_field = $PASSWORD', 'tokens_out=900',
                     '提交 3f2a9c1d8e7b6a5f4c3d2e1f0a9b8c7d6e5f4a3b', '把 token 用量看一下'):
            self.assertEqual(chat_trace.redact(text), text)
        for text, leak in zip(SECRETS, LEAKS):
            self.assertNotIn(leak, chat_trace.redact(text))
        self.assertNotIn('MIIEow', chat_trace.redact('-----BEGIN PRIVATE KEY-----\nMIIEowIBAAKC'))      # 只露一半也不给

    def test_running_interrupted_and_paging_back(self):
        cam, t = self.session('assistant', 'bbbb')
        for i in range(1, 8):
            t.ask(f'[用户] 第 {i} 件')
            t.say(f'做完 {i}')
        t.ask('[用户] 第 8 件')
        t.call('r1', 'Bash', command='sleep 9')
        self.conn.execute('UPDATE cameras SET last_active=?, last_stop=0 WHERE id=?', (4_000_000_000, cam['id']))
        self.conn.commit()
        page = self.trace(limit=3)
        self.assertEqual([x['input']['text'] for x in page['turns']], ['第 6 件', '第 7 件', '第 8 件'])
        self.assertEqual((page['turns'][-1]['state'], page['turns'][-1]['blocks'][0]['state']), ('running', 'running'))
        older = self.trace(limit=3, before=page['before'])
        self.assertEqual([x['input']['text'] for x in older['turns']], ['第 3 件', '第 4 件', '第 5 件'])
        oldest = self.trace(limit=3, before=older['before'])
        self.assertEqual(([x['input']['text'] for x in oldest['turns']], oldest['before']), (['第 1 件', '第 2 件'], None))
        self.conn.execute('UPDATE cameras SET state="ended" WHERE id=?', (cam['id'],))
        self.conn.commit()
        last = self.trace(limit=1)['turns'][0]
        self.assertEqual((last['state'], last['blocks'][0]['state']), ('interrupted', 'interrupted'))

    def test_resume_from_cursor_neither_loses_nor_repeats(self):
        _, t = self.session('assistant', 'cccc')
        t.ask('[用户] 开始')
        t.call('c1', 'Bash', command='ls')
        seen = {}

        def merge(data):
            for b in data['blocks']:
                seen[b['id']] = b
            return data['cursor']

        first = self.trace()
        for b in first['turns'][0]['blocks']:
            seen[b['id']] = b
        cursor = first['cursor']
        self.assertEqual(self.trace(after=cursor)['blocks'], [])
        t.result('c1', 'README.md')
        t.add('assistant', [dict(type='text', text='半行')], partial=True)
        delta = self.trace(after=cursor)
        self.assertEqual([(b['id'], b['state']) for b in delta['blocks']], [('c1', 'ok')])      # 半行不读
        cursor = merge(delta)
        with t.path.open('a') as f:
            f.write('\n')
        for i in range(5):
            t.call(f'd{i}', 'Read', file_path=f'/p/{i}.md')
            t.result(f'd{i}', 'ok')
        with chat_trace._LOGS_LOCK:
            chat_trace._LOGS.clear()                 # 服务重启：缓存全丢，游标照样接得上
        got = []
        while True:
            delta = chat_trace.changes(studio, self.conn, 'assistant', cursor, limit=2)
            got += [b['id'] for b in delta['blocks']]
            cursor = merge(delta)
            if not delta['more']:
                break
        self.assertEqual(len(got), len(set(got)), got)
        whole = self.trace()['turns'][0]['blocks']
        self.assertEqual({b['id']: b['state'] if 'state' in b else b['text'] for b in whole},
                         {i: b['state'] if 'state' in b else b['text'] for i, b in seen.items()})
        self.assertEqual(self.call('/api/trace?channel=assistant&after=nonsense')[0], 400)


class Sse:
    def __init__(self, port, path, headers=()):
        self.conn = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
        self.conn.request('GET', path, headers=dict(headers))
        self.res = self.conn.getresponse()
        self.last_id = ''

    def next(self, *names):
        """下一个指定名字的事件。"""
        name, data = 'message', []
        while True:
            line = self.res.fp.readline().decode()
            if not line:
                raise AssertionError('连接断了')
            line = line.rstrip('\n')
            if line.startswith('id: '):
                ident = line[4:]
            elif line.startswith('event: '):
                name = line[7:]
            elif line.startswith('data: '):
                data.append(line[6:])
            elif not line and data:
                if name in names:
                    if name in ('trace', 'watch'):
                        self.last_id = ident
                    return name, json.loads('\n'.join(data))
                name, data = 'message', []

    def close(self):
        self.res.close()
        self.conn.close()


class StreamTest(TraceCase):
    def test_two_windows_on_one_connection_close_one_and_reconnect(self):
        bot = bots.add(self.conn, '商店', 'demo', purpose='维护页面')
        _, mashu = self.session('assistant', 'dddd')
        _, shop = self.session('bot', 'eeee', bot=bot['id'])
        other = f'bot:{bot["id"]}'
        for t, text in ((mashu, '甲'), (shop, '乙')):
            t.ask(f'[用户] {text}')
            t.say(f'{text}的旧回复')
        cursor = self.trace()['cursor']
        sse = Sse(self.port, f'/api/events?token=t&watch={quote(f"assistant|{cursor}")}')
        stream = sse.next('hello')[1]['stream']
        self.assertEqual(sse.next('watch')[1]['channels'], {'assistant': cursor})
        code, out = self.call('/api/events/watch', dict(stream=stream, add=[dict(channel=other)]))     # 又开一个窗口：从现在开始
        self.assertEqual((code, out['watching']), (200, ['assistant', other]))
        channels = sse.next('watch')[1]['channels']
        self.assertEqual(channels[other], self.trace(other)['cursor'])
        mashu.say('甲一')
        shop.say('乙一')
        got = {}
        while set(got) != {'assistant', other} or any(not v for v in got.values()):
            data = sse.next('trace')[1]
            got.setdefault(data['channel'], []).extend(b['text'] for b in data['blocks'])
        self.assertEqual(got, {'assistant': ['甲一'], other: ['乙一']})
        self.call('/api/events/watch', dict(stream=stream, remove=[other]))                            # 关掉一个窗口
        self.assertEqual(list(sse.next('watch')[1]['channels']), ['assistant'])
        shop.say('乙二')
        mashu.say('甲二')
        seen = []
        while '甲二' not in seen:
            data = sse.next('trace')[1]
            self.assertEqual(data['channel'], 'assistant')
            seen += [b['text'] for b in data['blocks']]
        resume = sse.last_id
        sse.close()
        mashu.say('断线时写的')
        again = Sse(self.port, '/api/events?token=t', [('Last-Event-ID', resume)])
        again.next('hello')
        self.assertEqual(list(again.next('watch')[1]['channels']), ['assistant'])
        data = again.next('trace')[1]
        self.assertEqual([b['text'] for b in data['blocks']], ['断线时写的'])                          # 不丢不重
        again.close()
        self.assertEqual(self.call('/api/events/watch', dict(stream='gone', add=[]))[0], 404)

    def test_old_clients_and_bad_requests(self):
        sse = Sse(self.port, '/api/events?token=t')
        self.assertIn('msg', sse.next('message')[1])
        sse.close()
        self.assertEqual(Sse(self.port, '/api/events?token=wrong').res.status, 403)
        self.assertEqual(Sse(self.port, '/api/events?token=t&watch=assistant%7Cbad').res.status, 400)
        watch = chat_trace.Watch('x')
        for i in range(chat_trace.MAX_WATCH):
            watch.add(f'bot:{i}')
        with self.assertRaises(ValueError):
            watch.add('bot:more')


class Page(BaseHTTPRequestHandler):
    def do_GET(self):
        self.send_response(200)
        if self.path == '/deny':
            self.send_header('X-Frame-Options', 'DENY')
        self.send_header('Content-Length', '2')
        self.end_headers()
        self.wfile.write(b'ok')

    def log_message(self, *args):
        pass


class OpenTest(TraceCase):
    def open(self, target, **extra):
        return self.call('/api/open', dict(target=target, **extra))

    def get(self, url, headers=(), method='GET', raw_path=None):
        u = urlsplit(url)
        conn = http.client.HTTPConnection(u.hostname, u.port, timeout=10)
        try:
            conn.request(method, raw_path or u.path, headers=dict(headers))
            res = conn.getresponse()
            return res.status, res.headers, res.read()
        finally:
            conn.close()

    def test_only_local_or_owner_confirmed_addresses(self):
        httpd = ThreadingHTTPServer(('127.0.0.1', 0), Page)
        threading.Thread(target=httpd.serve_forever, daemon=True).start()
        self.addCleanup(httpd.server_close)
        self.addCleanup(httpd.shutdown)
        port = httpd.server_address[1]
        code, out = self.open(str(port))
        self.assertEqual((code, out['kind'], out['url'], out['reachable'], out['embeddable']),
                         (200, 'local', f'http://127.0.0.1:{port}/', True, True))
        self.assertNotIn('allow-top-navigation', out['sandbox'])
        self.assertFalse(self.open(f'localhost:{port}/deny')[1]['embeddable'])
        self.assertFalse(self.open('http://127.0.0.1:9/')[1]['reachable'])
        for bad in (str(self.port), f'http://localhost:{self.port}/', 'http://2130706433:8770/', 'http://[::1]:18794/',
                    'http://0.0.0.0:9443/', 'javascript:alert(1)', 'data:text/html,hi', 'ftp://example.com/', 'http://a:b@localhost:5/',
                    'http://localhost:99999/', 'relative/file.html', ''):
            code, out = self.open(bad)
            self.assertEqual(code, 400, (bad, out))
        for external in ('https://example.com/a', 'http://192.168.1.20:8000/', 'http://127.0.0.1.nip.io:8770/'):
            code, out = self.open(external)
            self.assertEqual((code, out['ok'], out['need_confirm']), (200, False, True), external)
        self.assertTrue(self.open('https://example.com/a', confirm=True)[1]['ok'])
        self.assertTrue(self.open('https://example.com/b')[1]['ok'])                      # 同一来源确认过就记住
        self.assertFalse(self.open('https://other.example.com/', confirm='yes')[1]['ok'])
        with mock.patch.object(studio, 'agent_depth', lambda pid=None: 1), \
                mock.patch.object(server.Handler, 'peer_pid', lambda self: 12345):      # 同进程自连时查不到对端进程号
            self.assertEqual(self.open('https://evil.example.com/', confirm=True)[0], 403)

    def test_local_files_only_inside_the_opened_folder(self):
        site = self.repo / 'site'
        site.mkdir()
        (site / 'index.html').write_text('<script src="app.js"></script>')
        (site / 'app.js').write_text('0123456789')
        (site / '.env').write_text('KEY=1')
        (site / 'server.key').write_text('k')
        (self.repo / 'outside.txt').write_text('不给')
        (site / 'link').symlink_to('/etc/hosts')
        (site / 'up').symlink_to(self.repo / 'outside.txt')
        code, out = self.open(str(site))
        self.assertEqual((code, out['kind']), (200, 'page'), out)
        url = out['url']
        base = url.rsplit('/', 1)[0]
        status, headers, body = self.get(url)
        self.assertEqual((status, headers['Content-Type'].split(';')[0]), (200, 'text/html'))
        self.assertIn(f'http://127.0.0.1:{self.port}', headers['Content-Security-Policy'])
        self.assertNotEqual(urlsplit(url).port, self.port)                                  # 不同端口 = 不同来源
        status, headers, body = self.get(base + '/app.js', [('Range', 'bytes=2-5')])
        self.assertEqual((status, headers['Content-Range'], body), (206, 'bytes 2-5/10', b'2345'))
        self.assertEqual(self.get(base + '/app.js', [('Range', 'bytes=50-')])[0], 416)
        self.assertEqual(self.get(base + '/app.js', method='HEAD')[2], b'')
        self.assertIsNone(self.get(base + '/app.js', [('Origin', 'https://evil.example')])[1]['Access-Control-Allow-Origin'])
        mine = f'http://localhost:{self.port}'
        self.assertEqual(self.get(base + '/app.js', [('Origin', mine)])[1]['Access-Control-Allow-Origin'], mine)
        path = urlsplit(base).path
        for bad in ('/.env', '/server.key', '/link', '/up', '/../outside.txt', '/%2e%2e/outside.txt', '/..%2foutside.txt', '/%2fetc%2fhosts'):
            self.assertEqual(self.get(base, raw_path=path + bad)[0], 404, bad)
        self.assertEqual(self.get(url, raw_path='/' + '0' * 32 + '/index.html')[0], 404)    # 票据不对
        self.assertEqual(self.get(url, [('Host', 'evil.example')])[0], 404)                 # 换 Host（DNS 重绑定）
        for denied in ('/etc/hosts', str(studio.HOME / 'studio.json'), str(site / '.env'), str(site / 'server.key'),
                       str(site / 'link')):
            self.assertEqual(self.open(denied)[0], 400, denied)

    def test_file_in_a_broad_folder_is_served_alone(self):
        folder = Path(tempfile.gettempdir())
        made = []
        for name in ('mashu-open-a.html', 'mashu-open-b.txt'):
            with tempfile.NamedTemporaryFile(dir=folder, suffix=name, delete=False) as f:
                f.write(b'x')
                made.append(Path(f.name).resolve())
            self.addCleanup(made[-1].unlink)
        url = self.open(str(made[0]))[1]['url']
        self.assertEqual(self.get(url)[0], 200)
        self.assertEqual(self.get(url.rsplit('/', 1)[0] + '/' + made[1].name)[0], 404)

    def test_blob_video_seeks_and_is_not_size_limited(self):
        video = self.repo / 'clip.mp4'
        video.write_bytes(bytes(range(256)) * 4)
        with mock.patch.object(server, 'MAX_UPLOAD', 16):
            status, headers, body = self.get(f'http://127.0.0.1:{self.port}/', [('X-Mashu-Token', 't'), ('Range', 'bytes=256-259')],
                                             raw_path=f'/api/blob?path={quote(str(video))}')
        self.assertEqual((status, headers['Content-Range'], body), (206, 'bytes 256-259/1024', b'\x00\x01\x02\x03'))


if __name__ == '__main__':
    unittest.main()
