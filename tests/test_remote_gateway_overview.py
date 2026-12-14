"""#45 网关多设备统一界面：/api/overview 摘要（多设备、离线恢复、访客只见授权设备、不泄露令牌、缓存与超时）、
/app 页面与设备页可被主站嵌入的安全头、iframe 里登录过期的提示。"""
import gzip
import json
import os
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import BASE, GatewayEnv, start_connector  # noqa: E402

from gateway import app as gwapp  # noqa: E402
from gateway import config as gwconfig  # noqa: E402

MAIN = f'http://{BASE}'


def sample_state(tag):
    return {
        'assistant': {'state': 'idle', 'alive': True, 'busy': False},
        'assistant_detail': f'{tag} 主脑空闲',
        'inbox': [
            {'id': 1, 'kind': 'ask', 'film_id': 'proj', 'seq_key': '2-b', 'gate': None, 'text': 'SECRET-CARD-TEXT'},
            {'id': 2, 'kind': 'approve', 'film_id': 'proj', 'seq_key': '3-c', 'gate': 'prod', 'text': 'x'},
            {'id': 3, 'kind': 'ask', 'film_id': None, 'seq_key': None, 'text': 'main'},
        ],
        'films': [{
            'id': 'proj', 'title': f'{tag} 项目', 'path': '/Users/someone/secret/path', 'detail': '空闲',
            'producer': {'alive': True, 'busy': True}, 'reports': 0, 'waits': [],
            'sequences': [
                {'key': '1-a', 'num': 1, 'title': '执行中的功能', 'status': 'shooting', 'set_dir': '/x', 'handoff': {'k': 'v'}},
                {'key': '2-b', 'num': 2, 'title': '待回复', 'status': 'blocked'},
                {'key': '3-c', 'num': 3, 'title': '待审批', 'status': 'idle'},
                {'key': '4-d', 'num': 4, 'title': '老功能', 'status': 'archived'},
                {'key': '5-e', 'num': 5, 'title': '已完成', 'status': 'done'},
            ]}],
        'cli_accounts': [{'email': 'someone@example.com', 'token': 'ACCOUNT-SECRET'}],
    }


class FakeMashuState:
    """像真麻薯一样：首页里带网页令牌，/api/state 要 X-Mashu-Token，按 Accept-Encoding 回 gzip。"""

    def __init__(self, tag, token='tok-' + 'a' * 28):
        self.tag = tag
        self.token = token
        self.state = sample_state(tag)
        self.delay = 0
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype='application/json', gz=False):
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                if gz:
                    body = gzip.compress(body)
                    self.send_header('Content-Encoding', 'gzip')
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                outer.requests.append(('GET', self.path, dict(self.headers)))
                if self.headers.get('Host') != f'127.0.0.1:{outer.port}':
                    return self._send(403, b'{}')
                if self.path == '/':
                    return self._send(200, f'<html><script>window.MASHU_TOKEN = "{outer.token}";</script>{outer.tag}</html>'
                                      .encode(), 'text/html')
                if self.path == '/api/state':
                    if self.headers.get('X-Mashu-Token') != outer.token:
                        return self._send(403, b'{"error":"forbidden"}')
                    if outer.delay:
                        time.sleep(outer.delay)
                    return self._send(200, json.dumps(outer.state, ensure_ascii=False).encode(),
                                      gz='gzip' in (self.headers.get('Accept-Encoding') or ''))
                return self._send(404, b'{}')

            def do_POST(self):
                outer.requests.append(('POST', self.path, dict(self.headers)))
                return self._send(200, b'{}')

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def state_hits(self):
        return len([r for r in self.requests if r[1] == '/api/state'])

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class OverviewTest(unittest.TestCase):
    def setUp(self):
        self.env = GatewayEnv()
        self.m1, self.m2 = FakeMashuState('工作室'), FakeMashuState('家里', token='tok-' + 'b' * 28)
        self.d1, code1 = self.env.add_device('studio')
        self.d2, code2 = self.env.add_device('laptop')
        self.k1, self.k2 = self.env.register(code1), self.env.register(code2)
        self.conns = [start_connector(self.env, self.k1, self.m1), start_connector(self.env, self.k2, self.m2)]
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d1['id']) and self.env.online(self.d2['id'])))
        self.admin = self.env.login_admin()

    def tearDown(self):
        for c, lt, _ in self.conns:
            try:
                lt.run(c.stop(), 5)
            except Exception:
                pass
            lt.stop()
        self.env.stop()
        self.m1.stop()
        self.m2.stop()

    def overview(self, c=None):
        st, js, raw, _ = (c or self.admin).req(BASE, 'GET', '/api/overview')
        self.assertEqual(st, 200, js)
        return {d['name']: d for d in js['devices']}, raw

    def expire_cache(self):
        self.env.lt.call(self.env.gw._ov_cache.clear)

    # AC1 / AC2：两台设备都在，项目与会话状态点和设备网页同一套键
    def test_two_devices_with_projects_and_session_states(self):
        devs, _ = self.overview()
        self.assertEqual(set(devs), {'studio', 'laptop'})
        for name, tag in (('studio', '工作室'), ('laptop', '家里')):
            d = devs[name]
            self.assertTrue(d['online'])
            self.assertEqual(d['status'], 'ok')
            self.assertEqual(d['perm'], 'control')
            self.assertTrue(d['mine'])
            self.assertEqual(d['pending'], 3)
            self.assertEqual(d['assistant'], {'state': 'answer', 'pending': 1, 'detail': f'{tag} 主脑空闲', 'detail_since': None})
            p = d['projects'][0]
            self.assertEqual((p['id'], p['title'], p['pending'], p['archived']), ('proj', f'{tag} 项目', 2, 1))
            self.assertEqual(p['state'], 'approve', '项目下有闸门卡 → 待审批')
            got = [(s['key'], s['state'], s['pending']) for s in p['sessions']]
            # 排序：需要我 → 执行中 → 已完成；已归档不出现
            self.assertEqual(got, [('3-c', 'approve', 1), ('2-b', 'answer', 1), ('1-a', 'busy', 0), ('5-e', 'done', 0)])

    # 只读：只发 GET；令牌从首页取一次，之后复用
    def test_only_get_and_token_cached(self):
        self.overview()
        self.expire_cache()
        self.overview()
        for m in (self.m1, self.m2):
            self.assertTrue(all(r[0] == 'GET' for r in m.requests))
            self.assertEqual(len([r for r in m.requests if r[1] == '/']), 1, '令牌只取一次')
            self.assertEqual(m.state_hits(), 2)
            self.assertTrue(all(r[2].get('X-Mashu-Gateway') == '1' for r in m.requests))

    def test_token_rotation_refetches_once(self):
        self.overview()
        self.m1.token = 'tok-' + 'c' * 28
        self.expire_cache()
        devs, _ = self.overview()
        self.assertEqual(devs['studio']['status'], 'ok')
        self.assertEqual(len([r for r in self.m1.requests if r[1] == '/']), 2)

    # 缓存：5 秒内同一台设备不重复打；并发请求合并
    def test_cache_and_concurrent_merge(self):
        self.m1.delay = 0.4
        out = []
        ts = [threading.Thread(target=lambda: out.append(self.overview()[0]['studio']['status'])) for _ in range(4)]
        for t in ts:
            t.start()
        for t in ts:
            t.join()
        self.assertEqual(out, ['ok'] * 4)
        self.overview()
        self.assertEqual(self.m1.state_hits(), 1)
        self.env.lt.call(self.env.gw._ov_cache.update,
                         {k: (v[0] - gwapp.OVERVIEW_TTL - 1, v[1]) for k, v in self.env.gw._ov_cache.items()})
        self.overview()
        self.assertEqual(self.m1.state_hits(), 2, '缓存过期后再取')

    # 单台设备超时只标这一台，不拖住整体
    def test_slow_device_times_out_alone(self):
        self.m1.delay = 3
        with mock.patch.object(gwapp, 'OVERVIEW_TIMEOUT', 0.8):
            t0 = time.time()
            devs, _ = self.overview()
            self.assertLess(time.time() - t0, 2.5)
        self.assertEqual(devs['studio']['status'], 'error')
        self.assertTrue(devs['studio']['online'])
        self.assertNotIn('projects', devs['studio'])
        self.assertEqual(devs['laptop']['status'], 'ok')

    # 取过一次之后偶尔超时：照用上一次的状态；超过保留时间才报错
    def test_timeout_keeps_last_good_state(self):
        self.overview()
        self.expire_cache()
        self.m1.delay = 3
        with mock.patch.object(gwapp, 'OVERVIEW_TIMEOUT', 0.3):
            d = self.overview()[0]['studio']
            self.assertEqual((d['status'], d['pending']), ('ok', 3))
            with mock.patch.object(gwapp, 'OVERVIEW_STALE', 0):
                self.assertEqual(self.overview()[0]['studio']['status'], 'error')

    # 页面只等一小会儿，但取数不取消：慢设备的结果下一次刷新就能看到
    def test_slow_fetch_finishes_in_background(self):
        self.m1.delay = 1
        with mock.patch.object(gwapp, 'OVERVIEW_TIMEOUT', 0.3):
            self.assertEqual(self.overview()[0]['studio']['status'], 'error')
            self.assertTrue(self.env.wait(lambda: self.d1['id'] in self.env.gw._ov_good, 5))
        self.assertEqual(self.overview()[0]['studio']['status'], 'ok')
        self.assertEqual(self.m1.state_hits(), 1)

    def test_gzip_bomb_capped(self):
        with mock.patch.object(gwapp, 'OVERVIEW_MAX_BYTES', 64 * 1024):
            self.m1.state = {'pad': 'x' * (1024 * 1024)}
            devs, _ = self.overview()
        self.assertEqual(devs['studio']['status'], 'error')
        self.assertEqual(devs['laptop']['status'], 'ok')

    # AC4：一台离线置灰、另一台不受影响；恢复后变回在线
    def test_offline_then_recover(self):
        self.overview()
        c, lt, _ = self.conns[0]
        lt.run(c.stop(), 5)
        self.assertTrue(self.env.wait(lambda: not self.env.online(self.d1['id']), 5))
        devs, _ = self.overview()
        self.assertEqual((devs['studio']['status'], devs['studio']['online']), ('offline', False))
        self.assertNotIn('projects', devs['studio'])
        self.assertEqual(devs['laptop']['status'], 'ok')
        self.conns[0] = start_connector(self.env, self.k1, self.m1, lt=lt)
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d1['id']), 10))
        devs, _ = self.overview()
        self.assertEqual(devs['studio']['status'], 'ok', '恢复后立即取数，不受旧缓存影响')

    # AC6 / AC5：访客只看到被授权的设备，权限照实标；未授权的设备打不开
    def test_guest_sees_only_granted_devices(self):
        g = self.env.client()
        st, js, _, _ = g.req(BASE, 'POST', '/auth/register', {'username': 'viewer', 'password': 'viewer-password-1'})
        self.assertEqual(st, 200, js)
        self.assertEqual(self.overview(g)[0], {})
        uid = self.env.lt.call(self.env.store.user_by_name, 'viewer')['id']
        self.env.lt.call(self.env.store.set_grant, uid, self.d2['id'], 'read')
        devs, _ = self.overview(g)
        self.assertEqual(set(devs), {'laptop'})
        self.assertEqual((devs['laptop']['perm'], devs['laptop']['mine'], devs['laptop']['status']), ('read', False, 'ok'))
        self.assertEqual(g.req(BASE, 'POST', '/api/devices/studio/open', {})[0], 403)
        self.assertEqual(self.env.open_device(g, 'laptop')[0], 302)
        self.assertEqual(g.req(f'laptop.{BASE}', 'POST', '/api/send', {'text': 'hi'})[0], 403, '只读在右侧不能操作')

    # AC7：未登录 401；不带令牌、密钥、账号、卡片原文、本机路径
    def test_unauth_and_no_secrets(self):
        self.assertEqual(self.env.client().req(BASE, 'GET', '/api/overview')[0], 401)
        _, raw = self.overview()
        text = raw.decode()
        for bad in (self.m1.token, self.m2.token, self.k1, self.k2, 'key_hash', 'SECRET-CARD-TEXT', 'ACCOUNT-SECRET',
                    'someone@example.com', '/Users/someone', 'set_dir', 'handoff', 'cli_accounts'):
            self.assertNotIn(bad, text)


class FrameEmbedTest(unittest.TestCase):
    """统一界面用 iframe 嵌设备页：主站 /app 只许嵌设备页、自己不许被嵌；设备页只许主站嵌。"""

    def setUp(self):
        self.env = GatewayEnv()
        self.m = FakeMashuState('工作室')
        self.d, code = self.env.add_device('studio')
        self.conn = start_connector(self.env, self.env.register(code), self.m)
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d['id'])))
        self.admin = self.env.login_admin()

    def tearDown(self):
        c, lt, _ = self.conn
        try:
            lt.run(c.stop(), 5)
        except Exception:
            pass
        lt.stop()
        self.env.stop()
        self.m.stop()

    def test_app_page_csp(self):
        st, _, data, r = self.env.client().req(BASE, 'GET', '/app')
        self.assertEqual(st, 200)
        self.assertIn('统一界面', data.decode())
        csp = r.getheader('Content-Security-Policy')
        self.assertIn(f'frame-src http://*.{BASE};', csp)
        self.assertIn("frame-ancestors 'none'", csp)
        self.assertEqual(r.getheader('X-Frame-Options'), 'DENY')
        # 原卡片页不变：仍不许嵌、不许嵌别人
        _, _, _, r = self.env.client().req(BASE, 'GET', '/')
        self.assertNotIn('frame-src', r.getheader('Content-Security-Policy'))

    def test_device_pages_frameable_only_by_main(self):
        c = self.admin
        st, js, _, _ = c.req(BASE, 'POST', '/api/devices/studio/open', {})
        path = js['url'].split(f'studio.{BASE}', 1)[1]
        st, _, body, r = c.req(f'studio.{BASE}', 'GET', path)
        self.assertEqual(st, 200)
        self.assertIsNone(r.getheader('X-Frame-Options'))
        self.assertIn(f"frame-ancestors 'self' {MAIN};", r.getheader('Content-Security-Policy'))
        self.assertEqual(r.getheader('Referrer-Policy'), 'no-referrer')
        self.assertIn(b'location.hash', body, '进入页把 #/chat/… 深链带到设备首页')
        sc = r.getheader('Set-Cookie')
        self.assertIn('SameSite=Strict', sc)
        # 经隧道转发的设备响应
        st, _, _, r = c.req(f'studio.{BASE}', 'GET', '/')
        self.assertEqual(st, 200)
        self.assertEqual(r.getheader('Content-Security-Policy'), f"frame-ancestors 'self' {MAIN}")
        self.assertIsNone(r.getheader('X-Frame-Options'))

    def test_expired_session_inside_iframe_shows_notice(self):
        anon = self.env.client()
        st, _, data, r = anon.req(f'studio.{BASE}', 'GET', '/', headers={'Sec-Fetch-Dest': 'iframe'})
        self.assertEqual(st, 401)
        self.assertIn('登录已过期', data.decode())
        self.assertIn('target="_top"', data.decode())
        self.assertIn(f"frame-ancestors 'self' {MAIN}", r.getheader('Content-Security-Policy'))
        # 顶层访问照旧跳主站登录
        st, _, _, r = anon.req(f'studio.{BASE}', 'GET', '/')
        self.assertEqual((st, r.getheader('Location')), (302, f'{MAIN}/?open=studio'))

    def test_port_mode_frame_src(self):
        cfg = gwconfig.load(None, base_domain='1.2.3.4', public_scheme='https', route_by='port', public_port=9443,
                            device_port_base=9444, db_path=':memory:')
        gw = gwapp.Gateway(cfg)
        self.assertEqual(gw.frame_src(), 'https://1.2.3.4:*')
        self.assertEqual(gw.device_frame_headers(), [('Content-Security-Policy', "frame-ancestors 'self' https://1.2.3.4:9443")])


class PageScriptTest(unittest.TestCase):
    def test_bound_elements_exist_on_their_page(self):
        """脚本里直接绑事件的 #id 必须在同一页面里（防止把统一界面的按钮绑到卡片页上，整页卡在「加载中」）。"""
        import re
        from gateway import portal
        for page, script in ((portal.PAGE, portal.SCRIPT), (portal.APP_PAGE, portal.APP_SCRIPT)):
            for el in re.findall(r"\$\('#([\w-]+)'\)\.onclick", script):
                self.assertIn(f'id="{el}"', page, el)


class SummarizeTest(unittest.TestCase):
    def test_whitelist_and_defaults(self):
        out = gwapp.summarize_state({'films': [{'id': 'p', 'sequences': [{'key': 'k', 'status': 'weird'}],
                                                'producer': None, 'reports': 2}]})
        self.assertEqual(out['projects'][0]['state'], 'relay')
        self.assertEqual(out['projects'][0]['sessions'][0]['state'], 'unknown')
        self.assertEqual(out['assistant']['state'], 'rest')
        self.assertEqual(gwapp.summarize_state(None)['projects'], [])
        self.assertEqual(set(out['projects'][0]), {'id', 'title', 'state', 'pending', 'detail', 'detail_since', 'sessions', 'archived'})


if __name__ == '__main__':
    unittest.main()
