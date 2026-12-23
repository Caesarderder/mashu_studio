"""Task 页（web/app.js）：防重复提交、旧布局升级后的显示，以及隔离预览服务守住接口约定和隔离边界。"""
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parent.parent
APP = ROOT / 'web' / 'app.js'


def cut(src, start, end):
    a = src.index(start)
    return src[a:src.index(end, a)]


@unittest.skipUnless(shutil.which('node'), '没有 node')
class TestTaskSubmitOnce(unittest.TestCase):
    """用 app.js 里真实的 taskAct：连点、断网重试、换版本，各发几次、用什么键。"""

    def test_double_click_retry_and_new_version(self):
        src = APP.read_text(encoding='utf-8')
        body = cut(src, 'const taskPick = {}', '\nconst taskLead') + cut(src, 'function taskAct(', 'async function taskSubmit(')
        script = body + """
let sent = [], fail = false;
const api = (path, d) => { sent.push(d.key); return new Promise((ok, no) => setTimeout(() => fail ? no(new Error('断网')) : ok({ ok: true }), 5)); };
const it = { id: 'it_1', version: 1, ask: { id: 'a1' } }; const out = {};
(async () => {
  await Promise.all([taskAct(it, 'accept'), taskAct(it, 'accept'), taskAct(it, 'accept')]); out.clicks = sent.length;
  sent = []; fail = true; await taskAct(it, 'accept').catch(() => {}); fail = false; await taskAct(it, 'accept'); out.retry = [sent.length, sent[0] === sent[1]];
  sent = []; await taskAct(it, 'accept'); await taskAct({ ...it, version: 2 }, 'accept'); out.next = sent[0] !== sent[1];
  sent = []; await Promise.all([taskAct(it, 'answer', { option: 'a' }), taskAct(it, 'answer', { option: 'b' })]); out.options = new Set(sent).size;
  process.stdout.write(JSON.stringify(out));
})();
"""
        run = subprocess.run(['node', '-e', script], capture_output=True, text=True, timeout=20)
        self.assertEqual(run.returncode, 0, run.stderr[-800:])
        self.assertEqual(json.loads(run.stdout), {'clicks': 1, 'retry': [2, True], 'next': True, 'options': 2})


class TestPreviewServer(unittest.TestCase):
    """tests/web_preview.py 单独起一个进程：给机主看样子用，不能碰全局配置。"""

    @classmethod
    def setUpClass(cls):
        with socket.socket() as s:
            s.bind(('127.0.0.1', 0))
            cls.port = s.getsockname()[1]
        cls.home = tempfile.TemporaryDirectory(prefix='mashu-pv-home-')      # 冒充用户目录：预览结束后里面必须还是空的
        env = dict({k: v for k, v in os.environ.items() if not k.startswith('MASHU_')}, HOME=cls.home.name)
        cls.proc = subprocess.Popen([sys.executable, str(ROOT / 'tests' / 'web_preview.py'), '--port', str(cls.port), '--data', 'stress'],
                                    env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        cls.line = cls.proc.stdout.readline()
        page = ''
        for _ in range(100):
            try:
                page = urllib.request.urlopen(f'http://127.0.0.1:{cls.port}/', timeout=10).read().decode()
                break
            except OSError:
                time.sleep(0.1)
        cls.page = page
        cls.token = page.split('MASHU_TOKEN = "')[1].split('"')[0]

    @classmethod
    def tearDownClass(cls):
        cls.proc.terminate()
        cls.proc.wait(timeout=20)
        cls.proc.stdout.close()
        cls.home.cleanup()

    def call(self, path, body=None, token=None):
        req = urllib.request.Request(f'http://127.0.0.1:{self.port}{path}', data=json.dumps(body).encode() if body is not None else None,
                                     headers={'X-Mashu-Token': self.token if token is None else token})
        try:
            with urllib.request.urlopen(req, timeout=20) as r:
                return r.status, json.loads(r.read())
        except urllib.error.HTTPError as e:
            return e.code, json.loads(e.read() or b'{}')

    def test_contract_and_isolation(self):
        self.assertNotIn(self.token, self.line)                         # 打印出来给人点的地址里没有令牌
        self.assertEqual(self.call('/api/home', token='x')[0], 403)
        home = self.call('/api/home')[1]
        self.assertEqual([len(home['needs_you']), home['needs_you_more'], len(home['tasks'])], [5, 1, 9])      # 列表 15 件，等机主的最多直接给 5 件
        self.assertGreaterEqual(home['total'], 200)
        cards = home['needs_you'] + home['tasks'] + home['parked'] + home['done_today']
        self.assertTrue(all(len(c['headline']) <= 40 and c['version'] and c['bot'] for c in cards))
        self.assertTrue(all(c['ask']['question'] for c in home['needs_you']))
        # 任务的 bot 和 worker 都能在真实的状态接口里找到对应的对话
        films = self.call('/api/state')[1]['films']
        channels = {b['channel'] for f in films for b in f['bots']} | {f'{f["id"]}/{s["key"]}' for f in films for s in f['sequences']} | {'assistant'}
        for c in cards:
            d = self.call(f'/api/items/{c["num"]}')[1]
            self.assertLessEqual({d['bot']['channel']} | {w['channel'] for s in d['steps'] for w in s['workers']}, channels, c['num'])
        seen, cur = 0, ''
        while cur is not None:
            page = self.call(f'/api/items?status=needs_you,working,waiting,planned,done,canceled&limit=100&cursor={cur}')[1]
            seen, cur = seen + len(page['items']), page['next_cursor']
        self.assertEqual([seen, seen], [home['total'], sum(page['facets']['status'].values())])
        # 同一个键只做一遍；旧版本被拒绝
        it = home['needs_you'][0]
        act = lambda key: self.call(f'/api/items/{it["id"]}/action', dict(action='accept', version=it['version'], key=key))      # noqa: E731
        self.assertEqual([act('k1')[0], act('k1')[1].get('duplicate'), act('k2')[0]], [200, True, 409])
        self.assertEqual(os.listdir(self.home.name), [])                # 用户目录一个文件都没多


if __name__ == '__main__':
    unittest.main()
