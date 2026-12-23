"""#42 远程访问显示麻薯名字：网关转发头、剥伪造、首页替换、中文名字、前端读 meta。"""
import http.client
import re
import sys
import threading
import unittest
from pathlib import Path
from urllib.parse import quote

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / 'mashu'))
sys.path.insert(0, str(ROOT / 'tests'))
sys.path.insert(0, str(ROOT))

import server  # noqa: E402
from test_remote_gateway_harness import BASE, FakeMashu, GatewayEnv, start_connector  # noqa: E402


class IndexPageTest(unittest.TestCase):
    def setUp(self):
        self.srv = server.ThreadingHTTPServer(('127.0.0.1', 0), server.Handler)
        self.port = self.srv.server_address[1]
        self.old = (server.Handler.token, server.Handler.port)
        server.Handler.token, server.Handler.port = 'tok-remote-name', self.port
        threading.Thread(target=self.srv.serve_forever, daemon=True).start()

    def tearDown(self):
        self.srv.shutdown()
        self.srv.server_close()
        server.Handler.token, server.Handler.port = self.old

    def page(self, headers=None):
        c = http.client.HTTPConnection('127.0.0.1', self.port, timeout=10)
        c.request('GET', '/', headers={'Host': f'127.0.0.1:{self.port}', **(headers or {})})
        r = c.getresponse()
        body = r.read().decode()
        c.close()
        self.assertEqual(r.status, 200)
        return body

    @staticmethod
    def metas(html):
        return (re.search(r'<meta name="mashu-remote" content="([^"]*)"', html).group(1),
                re.search(r'<meta name="mashu-device" content="([^"]*)"', html).group(1))

    def test_local_access_has_empty_metas(self):
        html = self.page()
        self.assertEqual(self.metas(html), ('', ''))
        self.assertNotIn('__REMOTE__', html)
        self.assertNotIn('__DEVICE__', html)

    def test_gateway_headers_fill_metas_and_chinese_name_decodes(self):
        html = self.page({'X-Mashu-Gateway': '1', 'X-Mashu-Device-Name': quote('小麻薯 的 Mac', safe='')})
        self.assertEqual(self.metas(html), ('1', '小麻薯 的 Mac'))

    def test_name_is_html_escaped(self):
        html = self.page({'X-Mashu-Gateway': '1', 'X-Mashu-Device-Name': quote('"><script>alert(1)</script>', safe='')})
        self.assertNotIn('<script>alert(1)', html)
        self.assertIn('&quot;&gt;&lt;script&gt;', html)

    def test_name_without_gateway_flag_is_ignored(self):
        html = self.page({'X-Mashu-Device-Name': quote('冒充', safe='')})
        self.assertEqual(self.metas(html), ('', ''))

    def test_frontend_reads_meta_for_card_and_title(self):
        js = (ROOT / 'web' / 'app.js').read_text()
        self.assertIn("meta[name=\"${n}\"]", js)
        self.assertIn("esc(MASHU_NAME || '麻薯')", js)
        self.assertIn("(MASHU_NAME || 'Mashu 工作台')", js)


class GatewayForwardTest(unittest.TestCase):
    def setUp(self):
        self.env = GatewayEnv()
        self.m = FakeMashu('studio')
        self.dev, code = self.env.add_device('studio')
        key = self.env.register(code)
        self.conn, self.lt, _ = start_connector(self.env, key, self.m)
        self.assertTrue(self.env.wait(lambda: self.env.online(self.dev['id'])))
        self.admin = self.env.login_admin()
        self.assertEqual(self.env.open_device(self.admin, 'studio')[0], 302)

    def tearDown(self):
        try:
            self.lt.run(self.conn.stop(), 5)
        except Exception:
            pass
        self.lt.stop()
        self.env.stop()
        self.m.stop()

    def last_headers(self):
        return {k.lower(): v for k, v in self.m.requests[-1][2].items()}

    def get(self, headers=None):
        st, *_ = self.admin.req(f'studio.{BASE}', 'GET', '/api/state', headers=headers)
        self.assertEqual(st, 200)
        return self.last_headers()

    def test_gateway_adds_flag_and_falls_back_to_device_name(self):
        h = self.get()
        self.assertEqual(h['x-mashu-gateway'], '1')
        self.assertEqual(h['x-mashu-device-name'], 'studio')

    def test_label_wins_and_chinese_is_percent_encoded(self):
        self.env.lt.call(self.env.store.update_device, self.dev['id'], label='客厅的麻薯')
        h = self.get()
        self.assertEqual(h['x-mashu-device-name'], quote('客厅的麻薯', safe=''))
        h['x-mashu-device-name'].encode('ascii')

    def test_client_forged_headers_are_stripped(self):
        h = self.get({'X-Mashu-Gateway': '0', 'X-Mashu-Device-Name': 'forged', 'x-mashu-gateway': 'evil'})
        self.assertEqual(h['x-mashu-gateway'], '1')
        self.assertEqual(h['x-mashu-device-name'], 'studio')

    def test_label_with_newline_cannot_inject_header(self):
        self.env.lt.call(self.env.store.update_device, self.dev['id'], label='a\r\nX-Evil: 1')
        h = self.get()
        self.assertNotIn('x-evil', h)
        self.assertNotIn('\n', h['x-mashu-device-name'])


if __name__ == '__main__':
    unittest.main()
