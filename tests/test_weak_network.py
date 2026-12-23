"""静态文件和对话接口的弱网传输测试。"""
import gzip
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
sys.path.insert(0, str(ROOT / 'mashu'))
import server  # noqa: E402


class TestWeakNetworkHttp(unittest.TestCase):
    def setUp(self):
        self.httpd = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.port = self.httpd.server_address[1]
        handler = patch.multiple(server.Handler, port=self.port, token='fixture-token')
        handler.start()
        self.addCleanup(handler.stop)
        thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        thread.start()
        self.addCleanup(self.httpd.server_close)
        self.addCleanup(self.httpd.shutdown)

    def get(self, path, **headers):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=5)
        try:
            conn.request('GET', path, headers=headers)
            res = conn.getresponse()
            return res.status, dict(res.getheaders()), res.read()
        finally:
            conn.close()

    def test_versioned_chat_assets_can_be_reused_and_editor_is_lazy(self):
        _, headers, page = self.get('/')
        html = page.decode()
        app = re.search(r'src="(/static/app\.js\?v=[0-9]+)"', html)[1]
        self.assertIn('data-notes-editor="/static/vendor/cm6.js?v=', html)
        self.assertNotRegex(html, r'<script src="/static/vendor/cm6\.js')
        self.assertEqual(headers['Cache-Control'], 'no-store')

        status, headers, compressed = self.get(app, **{'Accept-Encoding': 'br, gzip'})
        self.assertEqual(status, 200)
        self.assertEqual(headers['Cache-Control'], 'private, max-age=86400, immutable')
        self.assertEqual(headers['Vary'], 'Accept-Encoding')
        self.assertEqual(headers['Content-Encoding'], 'gzip')
        self.assertEqual(gzip.decompress(compressed), (ROOT / 'web/app.js').read_bytes())

        status, checked, body = self.get(app, **{'If-None-Match': headers['ETag']})
        self.assertEqual((status, body), (304, b''))
        self.assertEqual(checked['ETag'], headers['ETag'])
        _, old, _ = self.get('/static/app.js?v=old')
        self.assertEqual(old['Cache-Control'], 'private, no-cache')

    def test_message_data_is_compressed_only_when_the_browser_accepts_it(self):
        data = [{'id': 420, 'text': '用于比较弱网传输的对话。' * 200}]
        with patch.object(server.studio, 'db'), patch.object(server.studio, 'rows', return_value=data):
            headers = {'X-Mashu-Token': 'fixture-token'}
            status, encoded, compressed = self.get('/api/messages?after=419', **headers, **{'Accept-Encoding': 'gzip'})
            self.assertEqual(status, 200)
            self.assertEqual(encoded['Content-Encoding'], 'gzip')
            self.assertEqual(encoded['Cache-Control'], 'no-store')
            self.assertEqual(json.loads(gzip.decompress(compressed)), {'messages': data})

            status, plain, body = self.get('/api/messages?after=419', **headers, **{'Accept-Encoding': '*;q=1, gzip;q=0'})
            self.assertEqual(status, 200)
            self.assertNotIn('Content-Encoding', plain)
            self.assertEqual(json.loads(body), {'messages': data})


class TestWeakNetworkReconnect(unittest.TestCase):
    @unittest.skipUnless(shutil.which('node'), '需要 node 执行浏览器重连逻辑')
    def test_reconnecting_stream_polls_once_and_recovers_immediately(self):
        source = (ROOT / 'web/app.js').read_text(encoding='utf-8')
        code = source[source.index('let pollTimer = null;'):source.index('const initial = readHash();')]
        harness = r"""
        const assert = require('node:assert/strict');
        const calls = [], intervals = new Map();
        let timer = 0;
        function refresh(force = true) { calls.push(force); }
        function setInterval(fn, delay) { intervals.set(++timer, { fn, delay }); return timer; }
        function clearInterval(id) { intervals.delete(id); }
        class EventSource {
          static CONNECTING = 0;
          static CLOSED = 2;
          readyState = EventSource.CONNECTING;
          addEventListener() {}
        }
        const listeners = {};
        const addEventListener = (name, fn) => { listeners[name] = fn; };
        const window = { EventSource, addEventListener };
        const document = { hidden: true, addEventListener };
        const navigator = { onLine: true };
        const TOKEN = 'fixture';
        const PANE = false, PANE_EMBED = false, pushPanes = () => {};
        """
        checks = r"""
        startEvents();
        eventStream.onopen();
        assert.deepEqual(calls, []);
        eventStream.onerror();
        eventStream.onerror();
        assert.deepEqual(calls, [false]);
        // 断线期间仍会触发常规定时器，但只能由兜底轮询请求。
        const regularPoll = [...intervals.values()].find(item => item.delay === 15000);
        regularPoll.fn();
        assert.deepEqual(calls, [false]);
        const fastPoll = [...intervals.values()].filter(item => item.delay === 5000);
        assert.equal(fastPoll.length, 1);
        navigator.onLine = false;
        fastPoll[0].fn();
        assert.equal(calls.length, 1);
        navigator.onLine = true;
        fastPoll[0].fn();
        eventStream.onopen();
        assert.deepEqual(calls, [false, false, true]);
        assert.deepEqual([...intervals.values()].map(item => item.delay), [15000]);
        regularPoll.fn();
        assert.deepEqual(calls, [false, false, true, false]);
        let closedStream = eventStream;
        closedStream.readyState = EventSource.CLOSED;
        closedStream.onerror();
        [...intervals.values()].find(item => item.delay === 5000).fn();
        assert.notEqual(eventStream, closedStream);
        eventStream.onopen();
        closedStream = eventStream;
        closedStream.readyState = EventSource.CLOSED;
        listeners.online();
        assert.notEqual(eventStream, closedStream);
        assert.equal(calls.at(-1), true);
        const before = calls.length;
        listeners.visibilitychange();
        assert.equal(calls.length, before);
        document.hidden = false;
        listeners.visibilitychange();
        assert.equal(calls.length, before + 1);
        assert.equal(calls.at(-1), false);
        """
        subprocess.run(['node', '-'], input=harness + code + checks, text=True, check=True)
