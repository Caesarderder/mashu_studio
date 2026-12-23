"""网页样板要的接口：聊天、改动历史与撤回、worker 对话、工作区、排序、先放着。经 HTTP 走一遍。"""
import json
import threading
import unittest
import urllib.error
import urllib.request
from http.server import ThreadingHTTPServer

from items_base import api, bots, service, store, studio
from test_items_workers import WorkersCase

import server  # noqa: E402


class WebApiTest(WorkersCase):
    def setUp(self):
        super().setUp()
        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.httpd.daemon_threads = True
        old = server.Handler.token, server.Handler.port
        server.Handler.token, server.Handler.port = 't', self.httpd.server_address[1]
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(lambda: (self.httpd.shutdown(), self.httpd.server_close(), thread.join(),
                                 setattr(server.Handler, 'token', old[0]), setattr(server.Handler, 'port', old[1])))

    def call(self, path, body=None):
        req = urllib.request.Request(f'http://127.0.0.1:{self.httpd.server_address[1]}{path}',
                                     data=json.dumps(body).encode() if body is not None else None, headers={'X-Mashu-Token': 't'})
        try:
            with urllib.request.urlopen(req, timeout=20) as res:
                return res.status, json.loads(res.read())
        except urllib.error.HTTPError as exc:
            return exc.code, json.loads(exc.read() or b'{}')

    def test_chat_changes_and_undo(self):
        bot = self.bot['id']
        code, sent = self.call(f'/api/bots/{bot}/messages', dict(text='以后回答短一点', key='m1'))
        self.assertEqual((code, sent['message']['who']), (200, 'me'))
        self.assertEqual(self.call(f'/api/bots/{bot}/messages', dict(text='以后回答短一点', key='m1'))[1], sent)
        self.tick(2)
        [cam] = self.cams('bot')
        self.ok('hub', 'memory', 'add', '机主要回答短一点', session=cam)
        self.stop_turn(cam, '记下了：以后回答短一点')
        code, page = self.call(f'/api/bots/{bot}/messages')
        self.assertEqual([m['who'] for m in page['messages']], ['me', 'bot'])
        [change] = page['messages'][1]['changes']
        self.assertEqual((change['file'], change['by'], change['undone_at']), ('memory', 'bot', None))
        self.assertIn('回答短一点', change['after'])
        code, out = self.call(f'/api/bots/{bot}/changes/{change["id"]}/undo', dict(key='u1'))
        self.assertEqual(code, 200)
        self.assertNotIn('回答短一点', (bots.home(bot) / 'memory.md').read_text())
        self.assertTrue(next(c for c in out['changes'] if c['id'] == change['id'])['undone_at'])
        code, profile = self.call(f'/api/bots/{bot}/profile')
        soul = next(f for f in profile['files'] if f['name'] == 'soul.md')
        ok = self.call(f'/api/bots/{bot}/profile', dict(action='save', file='soul.md', version=soul['version'],
                                                       text=soul['text'] + '\n多一句\n', key='s1'))
        self.assertEqual(ok[0], 200)
        conflict = self.call(f'/api/bots/{bot}/profile', dict(action='save', file='soul.md', version=soul['version'],
                                                             text='盖掉', key='s2'))
        self.assertEqual(conflict[0], 409)

    def test_workers_workspaces_order_and_hold(self):
        item, boss, worker = self.dispatched()
        code, tree = self.call('/api/workspaces')
        mine = next(b for w in tree['workspaces'] for b in w['bots'] if b['id'] == self.bot['id'])
        self.assertEqual((mine['state'], mine['workers']), ('working', dict(running=1, quiet=0)))
        code, found = self.call(f'/api/workers?bot={self.bot["id"]}&state=working')
        [row] = found['workers']
        code, one = self.call(f'/api/workers/{row["id"]}')
        self.assertEqual(one['messages'][0]['who'], 'lead')
        self.assertEqual(self.call('/api/workers/w999')[0], 404)

        code, a = self.call('/api/items', dict(text='先做这个。', key='a1'))
        code, b = self.call('/api/items', dict(text='再做那个', key='a2'))
        self.assertEqual(a['item']['title'], '先做这个')
        order = [t['num'] for t in self.call('/api/home')[1]['tasks']]
        self.assertEqual(order, [item['num'], a['item']['num'], b['item']['num']])
        fresh = self.call(f'/api/items/{b["item"]["id"]}')[1]
        code, moved = self.call(f'/api/items/{b["item"]["id"]}/action',
                                dict(action='move', before=item['id'], version=fresh['version'], key='mv'))
        self.assertEqual((code, moved['item']['version']), (200, fresh['version']))        # 只改顺序
        self.assertEqual([t['num'] for t in self.call('/api/home')[1]['tasks']][0], b['item']['num'])

        live = self.call(f'/api/items/{item["id"]}')[1]
        code, out = self.call(f'/api/items/{item["id"]}/action',
                              dict(action='set_status', status='planned', version=live['version'], key='h1'))
        self.assertEqual((out['item']['status'], out['item']['held'], out['item']['workers_running']), ('planned', True, 0))
        home = self.call('/api/home')[1]
        self.assertEqual([t['id'] for t in home['parked']], [item['id']])
        code, back = self.call(f'/api/items/{item["id"]}/action',
                               dict(action='set_status', status='working', version=out['item']['version'], key='h2'))
        self.assertFalse(back['item']['held'])


if __name__ == '__main__':
    unittest.main()
