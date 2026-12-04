"""#41 远程网关独立安全审查：高危 / 中危修复的回归测试（报告见功能资料 docs/review.md）。

H1 拒绝路径（/api/reveal、带密钥导出）可用「;参数」等写法绕过
H2 远程只读用户经 /api/blob 读走设备上麻薯的 state/studio.json（网页令牌、账号令牌）
M1 登录失败锁定可被并发请求绕过
M2 带 Upgrade 头的请求不读请求体 → 剩余字节被当成反代发来的新请求（可伪造 X-Forwarded-For）
M3 设备响应能设置网关自己的 cookie（端口模式下顶掉主站会话 / 塞入别的会话）
M4 TOTP 防重放在并发登录下失效
"""
import os
import re
import socket
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock
from urllib.parse import quote, urlparse

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import ADMIN_PW, BASE, ROOT, GatewayEnv, sec  # noqa: E402

from gateway.app import policy_paths, sensitive_device_file  # noqa: E402

DEV = f'studio.{BASE}'


class PolicyPathTest(unittest.TestCase):
    VARIANTS = ['/api/reveal', '/api/reveal;x', '/api/reveal;', '/api/reveal;a=1;b', '//api/reveal', '/api//reveal',
                '/api/%72eveal', '/api/%2572eveal', '/API/Reveal', '/api/./reveal', '/api/x/../reveal', '/api/reveal/',
                '/api/reveal?x=1', '/api/reveal;x?y=1', '/api/reveal#f']

    def test_downstream_path_always_covered(self):
        # 设备上麻薯用 urlparse 取路径：它看到的路径一定在 policy_paths 里
        for t in self.VARIANTS:
            self.assertIn('/api/reveal', policy_paths(t), t)
            down = re.sub('/+', '/', urlparse(t).path.lower()).rstrip('/') or '/'
            if down.startswith('/api/'):
                self.assertIn(down, policy_paths(t), t)

    def test_sensitive_files(self):
        for p in ['/Users/a/mashu_studio/state/studio.json', 'state/studio.json', '../state/studio.db',
                  '/Users/a/mashu_studio/STATE/studio.json', '/x/state/uploads/../studio.json', '/x/state/accounts/a/auth.json',
                  '/x/state', '/x/state/uploads', '~/mashu/state/token', '/tmp/a/gateway.db', '/Users/a/Desktop/x.sqlite',
                  '/x\\state\\studio.json']:
            self.assertTrue(sensitive_device_file(p), p)
        for p in ['/x/state/uploads/2026-12-04/a.png', '/x/state/worktrees/mashu/41/docs/a.md', '/Users/a/Desktop/a.png',
                  '/Users/a/proj/README.md', 'relative/image.png']:
            self.assertFalse(sensitive_device_file(p), p)


class ProxyPolicyTest(unittest.TestCase):
    """设备离线时：被拦 = 403，放行 = 503（过了全部校验、只是设备不在线）。"""

    def setUp(self):
        self.env = GatewayEnv()
        self.dev, _ = self.env.add_device('studio')
        self.c = self.env.login_admin()
        self.env.open_device(self.c, 'studio')

    def tearDown(self):
        self.env.stop()

    def test_h1_deny_paths_bypass(self):
        for t in PolicyPathTest.VARIANTS:
            self.assertEqual(self.c.req(DEV, 'POST', t, {'path': '/'})[0], 403, t)
        for t in ['/api/config/export;x', '/api/config/export;', '//api/config/export', '/api/config/%65xport']:
            self.assertEqual(self.c.req(DEV, 'POST', t, {'with_secrets': True})[0], 403, t)
        self.assertEqual(self.c.req(DEV, 'POST', '/api/config/export;x', {'with_secrets': False})[0], 503)
        self.assertEqual(self.c.req(DEV, 'POST', '/api/send', {})[0], 503)

    def test_h2_blob_state_files_blocked(self):
        def blob(path, prefix='/api/blob'):
            return self.c.req(DEV, 'GET', f'{prefix}?path={quote(path)}')[0]
        for p in ['/Users/a/mashu_studio/state/studio.json', 'state/studio.json', '/Users/a/mashu_studio/state/studio.db',
                  '/x/state/uploads/../studio.json', '/x/STATE/studio.json']:
            self.assertEqual(blob(p), 403, p)
        self.assertEqual(blob('/Users/a/mashu_studio/state/studio.json', '/api/blob;x'), 403)
        self.assertEqual(self.c.req(DEV, 'GET', '/api/blob?path=/tmp/a.png&path=/x/state/studio.json')[0], 403)
        self.assertEqual(blob('/x/state/uploads/2026-12-04/a.png'), 503)
        self.assertEqual(blob('/Users/a/Desktop/a.png'), 503)

    def test_h2_readonly_user_blocked_too(self):
        u = self.env.lt.call(self.env.store.create_user, 'viewer', 'viewer-pw', 'member')
        self.env.lt.call(self.env.store.set_grant, u['id'], self.dev['id'], 'read')
        c = self.env.client()
        self.assertEqual(c.req(BASE, 'POST', '/auth/login', {'username': 'viewer', 'password': 'viewer-pw'})[0], 200)
        self.env.open_device(c, 'studio')
        self.assertEqual(c.req(DEV, 'GET', '/api/blob?path=' + quote('/x/state/studio.json'))[0], 403)
        self.assertEqual(c.req(DEV, 'GET', '/api/state')[0], 503)
        self.assertEqual(c.req(DEV, 'POST', '/api/send', {})[0], 403)     # 只读不能写


class ResponseCookieTest(unittest.TestCase):
    def _gw(self, **cfg):
        env = GatewayEnv(**cfg)
        self.addCleanup(env.stop)
        return env.gw

    def test_m3_device_cannot_set_gateway_cookies(self):
        for cfg in ({}, {'cookie_secure': True}, {'route_by': 'port', 'public_port': 9443, 'device_port_base': 9444,
                                                   'cookie_secure': True}):
            gw = self._gw(**cfg)
            rh = [('Content-Type', 'text/html'), ('Set-Cookie', '__Host-mg_s=evil; Path=/; Secure'),
                  ('Set-Cookie', 'mg_s=evil; Path=/'), ('set-cookie', '__Host-mg_d7=evil; Path=/; Secure'),
                  ('Set-Cookie', 'mg_d=evil'), ('Set-Cookie', 'theme=dark; Path=/'), ('Connection', 'close'),
                  ('X-Bad', 'a\r\nSet-Cookie: mg_s=evil'), ('X-Ok', '1')]
            out = gw._response_headers(rh)
            self.assertEqual(out, [('Content-Type', 'text/html'), ('Set-Cookie', 'theme=dark; Path=/'), ('X-Ok', '1')], cfg)


def _parallel(n, fn):
    out, ths = [None] * n, []
    gate = threading.Barrier(n)

    def run(i):
        gate.wait()
        out[i] = fn(i)
    for i in range(n):
        ths.append(threading.Thread(target=run, args=(i,)))
        ths[-1].start()
    for t in ths:
        t.join(30)
    return out


class LoginRaceTest(unittest.TestCase):
    def setUp(self):
        self.env = GatewayEnv()

    def tearDown(self):
        self.env.stop()

    def test_m1_parallel_wrong_passwords_respect_lockout(self):
        limit = int(self.env.cfg.login_max_user_failures)
        res = _parallel(25, lambda i: self.env.client().req(BASE, 'POST', '/auth/login',
                                                            {'username': 'admin', 'password': f'wrong-{i}'})[0])
        self.assertLessEqual(res.count(401), limit, res)
        self.assertEqual(res.count(401) + res.count(429), 25, res)
        # 锁定后正确密码也进不来，直到窗口过去
        ok = {'username': 'admin', 'password': ADMIN_PW, 'totp': self.env.totp_now()}
        self.assertEqual(self.env.client().req(BASE, 'POST', '/auth/login', ok)[0], 429)

    def test_m1_correct_login_does_not_leave_failures(self):
        for _ in range(int(self.env.cfg.login_max_user_failures) + 2):
            self.env.login_admin()
        st = self.env.lt.call(self.env.store.failures, 'u:admin', 3600)
        self.assertEqual(st['n'], 0)
        # 只给密码、等着输验证码，不算失败
        for _ in range(8):
            self.assertEqual(self.env.client().req(BASE, 'POST', '/auth/login',
                                                   {'username': 'admin', 'password': ADMIN_PW})[0], 401)
        self.assertEqual(self.env.lt.call(self.env.store.failures, 'u:admin', 3600)['n'], 0)
        self.env.login_admin()

    def test_m4_same_totp_code_parallel_only_once(self):
        body = {'username': 'admin', 'password': ADMIN_PW, 'totp': self.env.totp_now()}
        res = _parallel(6, lambda i: self.env.client().req(BASE, 'POST', '/auth/login', body)[0])
        self.assertEqual(res.count(200), 1, res)


class UpgradeBodyTest(unittest.TestCase):
    def setUp(self):
        self.env = GatewayEnv()

    def tearDown(self):
        self.env.stop()

    def test_m2_upgrade_request_body_is_consumed(self):
        # 外层带 Upgrade 头、请求体是一整个「注册」请求：请求体必须被当成请求体读掉，不能被当成第二个请求执行
        body =(f'POST /auth/register HTTP/1.1\r\nHost: {BASE}\r\nOrigin: http://{BASE}\r\n'
                'X-Forwarded-For: 6.6.6.6\r\nContent-Type: application/json\r\n')
        payload = '{"username": "smuggled", "password": "pw-123"}'
        inner = body + f'Content-Length: {len(payload)}\r\nConnection: close\r\n\r\n' + payload
        outer = (f'POST /auth/logout HTTP/1.1\r\nHost: {BASE}\r\nOrigin: http://{BASE}\r\nUpgrade: websocket\r\n'
                 f'Connection: Upgrade\r\nContent-Type: text/plain\r\nContent-Length: {len(inner)}\r\n\r\n') + inner
        s = socket.create_connection(('127.0.0.1', self.env.port), timeout=3)
        s.sendall(outer.encode())
        s.settimeout(1.5)
        got = b''
        try:
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                got += chunk
        except socket.timeout:
            pass
        s.close()
        self.assertEqual(got.count(b'HTTP/1.1 '), 1, got[:500])
        self.assertIsNone(self.env.lt.call(self.env.store.user_by_name, 'smuggled'))


class ViewableStateTest(unittest.TestCase):
    """本机麻薯侧：/api/blob 的可见范围不含麻薯自己的 state/（上传与工作区除外）。"""

    def setUp(self):
        sys.path.insert(0, str(ROOT / 'mashu'))
        import server
        self.server = server
        self.tmp = Path(tempfile.mkdtemp(prefix='gw41-')).resolve()
        self.state = self.tmp / 'state'
        patches = [mock.patch.object(server.studio, 'films', return_value=[{'path': str(self.tmp)}]),
                   mock.patch.object(server.studio, 'HOME', self.state),
                   mock.patch('pathlib.Path.home', return_value=self.tmp / 'home')]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)

    def _file(self, rel):
        p = self.tmp / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_bytes(b'x')
        return p.resolve()

    def test_h2_state_dir_not_viewable(self):
        for rel in ['state/studio.json', 'state/studio.db', 'state/accounts/a/auth.json', 'state/logs/x.log']:
            self.assertFalse(self.server.viewable(None, self._file(rel)), rel)
        for rel in ['state/uploads/2026-12-04/a.png', 'state/worktrees/mashu/41/docs/a.md', 'proj/README.md']:
            self.assertTrue(self.server.viewable(None, self._file(rel)), rel)


if __name__ == '__main__':
    unittest.main()
