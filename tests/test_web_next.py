"""Mashu 工作台新网页（web/next/）：静态文件怎么提供、不请求外网、演示数据守住接口约定。"""
import http.client
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys
import threading
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
NEXT = ROOT / 'web' / 'next'
sys.path.insert(0, str(ROOT / 'mashu'))
import server  # noqa: E402

CONTRACT_JS = """
import { build } from './demo/data.js';
import { demoServer } from './demo/client.js';
const out = { modes: {} };
for (const mode of ['normal', 'empty', 'stress']) {
  const d = build(mode); const s = demoServer(mode, { delay: 0 }); const home = (await s.request('GET', '/api/home')).data;
  out.modes[mode] = {
    items: d.items.map((i) => ({ num: i.num, headline: [...i.headline].length, status: i.status, bot: !!i.bot?.id, type: i.type, kinds: i.blocks.map((b) => b.kind),
      ask: i.ask && { q: !!i.ask.question, rec: i.ask.kind === 'accept' || i.ask.options.some((o) => o.id === i.ask.recommended) } })),
    needs: home.needs_you.length, tasks: home.tasks.length, total: home.total, order: home.needs_you.every((i) => i.status === 'needs_you'),
  };
}
const s = demoServer('normal', { delay: 0 }); const it = (await s.request('GET', '/api/home')).data.needs_you[0]; const url = `/api/items/${it.id}/action`;
const a = await s.request('POST', url, { action: 'accept', version: it.version, key: 'k1' });
const b = await s.request('POST', url, { action: 'accept', version: it.version, key: 'k1' });
const c = await s.request('POST', url, { action: 'accept', version: it.version, key: 'k2' });
out.act = { first: a.status, again: b.status, duplicate: b.data.duplicate, stale: c.status, latest: c.data.item.version > it.version, done: s.log.length };
console.log(JSON.stringify(out));
"""


class TestNextStatic(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        cls.port = cls.httpd.server_address[1]
        cls.handler = patch.multiple(server.Handler, port=cls.port, token='fixture-token')
        cls.handler.start()
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.handler.stop()

    def get(self, path, **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request('GET', path, headers=headers)
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def test_page_assets_and_boundaries(self):
        status, headers, page = self.get('/next/')
        self.assertEqual((status, headers['Content-Type'].split(';')[0]), (200, 'text/html'))
        self.assertNotIn(b'fixture-token', page)
        self.assertEqual(self.get('/next')[1].get('Location'), '/next/')
        status, headers, _ = self.get('/next/app.js')
        self.assertEqual((status, 'javascript' in headers['Content-Type']), (200, True))
        self.assertEqual(self.get('/next/app.js', **{'If-None-Match': headers['ETag']})[0], 304)
        # 只能读 web/next/ 里面的文件；编码过的上级目录也不行，旧网页照常
        for path in ('/next/../app.js', '/next/%2e%2e/app.js', '/next/%2e%2e/%2e%2e/mashu/server.py', '/next/none.js', '/next/vendor'):
            self.assertEqual(self.get(path)[0], 404, path)
        self.assertEqual(self.get('/')[0], 200)
        self.assertEqual(self.get('/next/', Host='evil.example')[0], 403)

    def test_nothing_loads_from_the_internet(self):
        load = re.compile(r'''(?:src|href)=["']https?://|import\s*\(?["']https?://|url\(["']?https?://|from\s+["']https?://|fetch\(["']https?://''')
        for f in [p for p in NEXT.rglob('*') if p.suffix in ('.js', '.css', '.html') and 'vendor' not in p.parts]:
            self.assertIsNone(load.search(f.read_text(encoding='utf-8')), f.name)
        self.assertIn("default-src 'self'", (NEXT / 'index.html').read_text(encoding='utf-8'))


@unittest.skipUnless(shutil.which('node'), '没有 node')
class TestDemoContract(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        run = subprocess.run(['node', '--input-type=module', '-e', CONTRACT_JS], cwd=NEXT, capture_output=True, text=True, timeout=30)
        if run.returncode:
            raise AssertionError(run.stderr[-1500:])
        cls.out = json.loads(run.stdout)

    def test_data_follows_the_contract(self):
        kinds = {'text', 'facts', 'checklist', 'gallery', 'link', 'table', 'diagram', 'question'}
        for mode, d in self.out['modes'].items():
            nums = [i['num'] for i in d['items']]
            self.assertEqual(len(nums), len(set(nums)), mode)
            for i in d['items']:
                self.assertLessEqual(i['headline'], 40, i['num'])
                self.assertTrue(i['bot'], i['num'])
                self.assertLessEqual(set(i['kinds']), kinds, i['num'])
                self.assertEqual(i['status'] == 'needs_you', bool(i.get('ask')), i['num'])
                if i.get('ask'):
                    self.assertTrue(i['ask']['q'] and i['ask']['rec'], i['num'])
        m = self.out['modes']
        self.assertEqual(m['empty']['needs'], 0)
        self.assertEqual(m['stress']['needs'] + m['stress']['tasks'], 15)
        self.assertGreaterEqual(m['stress']['total'], 200)
        self.assertGreaterEqual(len({i['type'] for i in m['normal']['items']}), 5)
        self.assertTrue(all(x['order'] for x in m.values()))

    def test_same_key_runs_once_and_old_version_is_refused(self):
        self.assertEqual(self.out['act'], {'first': 200, 'again': 200, 'duplicate': True, 'stale': 409, 'latest': True, 'done': 1})


if __name__ == '__main__':
    unittest.main()
