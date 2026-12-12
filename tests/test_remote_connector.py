"""#39 远程网关端到端：网关 + 设备 connector + 假麻薯。多设备不串台、POST/大文件、SSE 实时与取消、离线与重连、
本机麻薯不可用、重新注册顶掉旧连接、bin/mashu-remote 注册 / 安装 / 状态 / 卸载。"""
import asyncio
import hashlib
import json
import os
import plistlib
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import BASE, ROOT, FakeMashu, GatewayEnv, start_connector  # noqa: E402

from gateway import wsproto  # noqa: E402


class E2ETest(unittest.TestCase):
    def setUp(self):
        self.env = GatewayEnv()
        self.m1, self.m2 = FakeMashu('studio'), FakeMashu('laptop')
        self.d1, code1 = self.env.add_device('studio')
        self.d2, code2 = self.env.add_device('laptop')
        self.k1, self.k2 = self.env.register(code1), self.env.register(code2)
        self.c1, self.lt1, _ = start_connector(self.env, self.k1, self.m1)
        self.c2, self.lt2, _ = start_connector(self.env, self.k2, self.m2)
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d1['id']) and self.env.online(self.d2['id'])))
        self.admin = self.env.login_admin()
        for n in ('studio', 'laptop'):
            self.assertEqual(self.env.open_device(self.admin, n)[0], 302)

    def tearDown(self):
        for c, lt in ((self.c1, self.lt1), (self.c2, self.lt2)):
            try:
                lt.run(c.stop(), 5)
            except Exception:
                pass
            lt.stop()
        self.env.stop()
        self.m1.stop()
        self.m2.stop()

    def test_device_list_shows_online(self):
        devs = self.admin.req(BASE, 'GET', '/api/devices')[1]['devices']
        self.assertEqual({d['name']: d['online'] for d in devs}, {'studio': True, 'laptop': True})
        self.assertTrue(all(d['connector'].startswith('mashu-connector/') for d in devs))

    def test_no_crosstalk_under_concurrency(self):
        errors = []

        def hit(name, n):
            for _ in range(n):
                st, js, _, _ = self.admin.req(f'{name}.{BASE}', 'GET', '/api/state')
                if st != 200 or js['device'] != name:
                    errors.append((name, st, js))
        ts = [threading.Thread(target=hit, args=(n, 15)) for n in ('studio', 'laptop') for _ in range(3)]
        for t in ts:
            t.start()
        for t in ts:
            t.join(30)
        self.assertEqual(errors, [])

    def test_upstream_sees_local_host_and_no_gateway_cookie(self):
        """经隧道的普通 GET：本机麻薯看到的 Host 是本机地址、拿不到网关 cookie；首页 HTML 原样透传。
        #59：原 test_index_html_passthrough 同一条转发路径、同一种输入（GET），并入这里省一次网关 + 双 connector 搭建。"""
        st, js, _, _ = self.admin.req(f'studio.{BASE}', 'GET', '/api/state')
        self.assertEqual((st, js['device'], js['cookie']), (200, 'studio', None))
        method, path, headers = self.m1.requests[-1]
        self.assertEqual(headers['Host'], f'127.0.0.1:{self.m1.port}')
        st, _, data, r = self.admin.req(f'studio.{BASE}', 'GET', '/')
        self.assertEqual(st, 200)
        self.assertIn(b'mashu studio', data)

    def test_post_and_large_bodies(self):
        payload = os.urandom(3 * 1024 * 1024)
        st, js, _, _ = self.admin.req(f'studio.{BASE}', 'POST', '/api/upload', payload,
                                      headers={'Content-Type': 'application/octet-stream'})
        self.assertEqual(st, 200)
        self.assertEqual((js['len'], js['sha']), (len(payload), hashlib.sha256(payload).hexdigest()))
        st, _, data, r = self.admin.req(f'laptop.{BASE}', 'GET', '/big')
        self.assertEqual((st, len(data)), (200, 1024 * 1024))
        self.assertEqual(data, bytes(range(256)) * 4096)

    def test_sse_streams_live_and_cancels_upstream(self):
        r, conn = self.admin.req(f'studio.{BASE}', 'GET', '/api/events?token=x', raw=True)
        self.assertEqual(r.status, 200)
        self.assertEqual(r.getheader('Content-Type'), 'text/event-stream')
        t0 = time.time()
        events = []
        while len(events) < 5:
            line = r.fp.readline()
            if line.startswith(b'data: '):
                events.append(json.loads(line[6:]))
        self.assertLess(time.time() - t0, 3, '事件应当逐条实时到达，而不是攒到结束')
        self.assertEqual([e['n'] for e in events], [0, 1, 2, 3, 4])
        self.assertEqual({e['device'] for e in events}, {'studio'})
        self.assertEqual(self.m1.sse_open, 1)
        conn.sock.shutdown(socket.SHUT_RDWR)
        conn.close()
        self.assertTrue(self.env.wait(lambda: self.m1.sse_open == 0, 5), '浏览器断开后本机 SSE 连接应关闭')
        # 隧道还能继续用
        self.assertEqual(self.admin.req(f'studio.{BASE}', 'GET', '/api/state')[0], 200)

    def test_offline_and_auto_reconnect(self):
        # 网关侧直接掐断隧道（模拟网络中断），connector 应自动重连
        tunnel = self.env.lt.call(self.env.gw.hub.get, self.d1['id'])
        self.env.lt.call(tunnel.ws.writer.transport.abort)
        t0 = time.time()
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d1['id']) and
                                      self.env.lt.call(self.env.gw.hub.get, self.d1['id']) is not tunnel, 10))
        self.assertLess(time.time() - t0, 10)
        self.assertEqual(self.admin.req(f'studio.{BASE}', 'GET', '/api/state')[1]['device'], 'studio')
        # 停掉 connector：网关显示离线、子域名返回 503；另一台不受影响
        self.lt1.run(self.c1.stop(), 5)
        self.assertTrue(self.env.wait(lambda: not self.env.online(self.d1['id']), 5))
        st, js, _, _ = self.admin.req(f'studio.{BASE}', 'GET', '/api/state')
        self.assertEqual((st, js.get('offline')), (503, True))
        st, _, data, _ = self.admin.req(f'studio.{BASE}', 'GET', '/')
        self.assertEqual(st, 503)
        self.assertIn('设备离线', data.decode())
        devs = {d['name']: d['online'] for d in self.admin.req(BASE, 'GET', '/api/devices')[1]['devices']}
        self.assertEqual(devs, {'studio': False, 'laptop': True})
        self.assertEqual(self.admin.req(f'laptop.{BASE}', 'GET', '/api/state')[1]['device'], 'laptop')
        # 恢复
        self.c1, self.lt1, _ = start_connector(self.env, self.k1, self.m1, lt=self.lt1)
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d1['id']), 10))
        self.assertEqual(self.admin.req(f'studio.{BASE}', 'GET', '/api/state')[1]['device'], 'studio')

    def test_local_mashu_down_returns_502(self):
        self.m2.stop()
        st, _, data, _ = self.admin.req(f'laptop.{BASE}', 'GET', '/api/state')
        self.assertEqual(st, 502)
        self.assertIn('本机麻薯不可用', data.decode())

    def test_reregister_replaces_old_key(self):
        code = self.env.lt.call(self.env.store.new_device_code, self.d1['id'])
        fails = lambda: self.env.lt.call(self.env.store.q, "SELECT id FROM audit WHERE action='device_connect_fail'")  # noqa: E731
        n = len(fails())
        new_key = self.env.register(code)
        self.assertTrue(self.env.wait(lambda: not self.env.online(self.d1['id']), 5), '旧连接被顶掉')
        # 等旧 connector 拿旧密钥重连被拒一次（#59：原来固定 sleep 1.5 秒，不保证真的重试过）
        self.assertTrue(self.env.wait(lambda: len(fails()) > n, 10), '旧 connector 没有重连')
        self.assertFalse(self.env.online(self.d1['id']), '旧密钥不能再连上')
        self.lt1.run(self.c1.stop(), 5)
        self.c1, self.lt1, _ = start_connector(self.env, new_key, self.m1, lt=self.lt1)
        self.assertTrue(self.env.wait(lambda: self.env.online(self.d1['id']), 10))

    def test_read_only_guest_through_tunnel(self):
        st, js, _, _ = self.admin.req(BASE, 'POST', '/api/my/guest-links',
                                      {'devices': [self.d2['id']], 'perm': 'read', 'ttl_hours': 1, 'max_uses': 1})
        token = js['url'].rsplit('/', 1)[1]
        g = self.env.client()
        g.req(BASE, 'POST', '/auth/guest/redeem', {'token': token, 'username': 'viewer', 'password': 'viewer-password'})
        self.assertEqual(self.env.open_device(g, 'laptop')[0], 302)
        self.assertEqual(g.req(f'laptop.{BASE}', 'GET', '/api/state')[1]['device'], 'laptop')
        n = len(self.m2.requests)
        self.assertEqual(g.req(f'laptop.{BASE}', 'POST', '/api/send', {'text': 'hi'})[0], 403)
        self.assertEqual(len(self.m2.requests), n, '只读访客的写请求不应到达设备')
        self.assertEqual(self.env.open_device(g, 'studio')[0], 403)


class HeartbeatTest(unittest.TestCase):
    def test_silent_device_marked_offline(self):
        """设备网络断了但没发 FIN（半开连接）：网关按心跳超时判离线。"""
        env = GatewayEnv(device_timeout=0.6)          # #59：心跳超时缩短（原 1.5 秒），判定逻辑不变
        try:
            d, code = env.add_device('studio')
            key = env.register(code)
            s = socket.create_connection(('127.0.0.1', env.port))
            s.sendall((f'GET /device/connect HTTP/1.1\r\nHost: {BASE}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n'
                       f'Sec-WebSocket-Key: dGhlIHNhbXBsZSBub25jZQ==\r\nSec-WebSocket-Version: 13\r\n'
                       f'Authorization: Bearer {key}\r\n\r\n').encode())
            self.assertIn(b'101', s.recv(1024))
            self.assertTrue(env.wait(lambda: env.online(d['id']), 3))
            t0 = time.time()
            self.assertTrue(env.wait(lambda: not env.online(d['id']), 6))   # 不回 pong
            self.assertLess(time.time() - t0, 5)
            s.close()
        finally:
            env.stop()


class CliTest(unittest.TestCase):
    def setUp(self):
        # 主站域名用 127.0.0.1：bin/mashu-remote 直接连 http://127.0.0.1:port
        self.env = GatewayEnv(base_domain='127.0.0.1')
        self.tmp = tempfile.TemporaryDirectory()
        t = Path(self.tmp.name)
        self.envvars = dict(os.environ, MASHU_REMOTE_HOME=str(t / 'home'), MASHU_REMOTE_LAUNCH_AGENTS=str(t / 'agents'),
                            MASHU_REMOTE_LAUNCHCTL='/usr/bin/true')
        self.t = t

    def tearDown(self):
        self.env.stop()
        self.tmp.cleanup()

    def run_cli(self, *args, check=True):
        r = subprocess.run([sys.executable, str(ROOT / 'bin' / 'mashu-remote'), *args], env=self.envvars,
                           capture_output=True, text=True, timeout=30)
        if check:
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r

    def test_register_install_status_uninstall(self):
        d, code = self.env.add_device('studio')
        gw = f'http://127.0.0.1:{self.env.port}'
        bad = self.run_cli('register', 'mdc_wrong', '--gateway', gw, check=False)
        self.assertNotEqual(bad.returncode, 0)
        self.assertIn('注册失败', bad.stderr)
        self.run_cli('register', code, '--gateway', gw, '--json')
        f = self.t / 'home' / 'device.json'
        self.assertEqual(oct(f.stat().st_mode & 0o777), '0o600')
        self.assertEqual(oct((self.t / 'home').stat().st_mode & 0o777), '0o700')
        dev = json.loads(f.read_text())
        self.assertEqual((dev['device'], dev['target']), ('studio', '127.0.0.1:8770'))
        self.assertTrue(dev['key'].startswith('mdk_'))
        dry = self.run_cli('install', '--dry-run')
        self.assertIn('com.mashu.remote-connector', dry.stdout)
        self.assertFalse((self.t / 'agents').exists())
        self.run_cli('install')
        p = self.t / 'agents' / 'com.mashu.remote-connector.plist'
        pl = plistlib.loads(p.read_bytes())
        self.assertEqual(pl['ProgramArguments'][1:], [str(ROOT / 'bin' / 'mashu-remote'), 'run'])
        self.assertTrue(pl['KeepAlive'] and pl['RunAtLoad'])
        self.assertEqual(pl['EnvironmentVariables']['MASHU_REMOTE_HOME'], str(self.t / 'home'))
        self.assertNotIn(dev['key'], p.read_text())
        st = json.loads(self.run_cli('status', '--json').stdout)
        self.assertEqual((st['registered'], st['device'], st['installed']), (True, 'studio', True))
        self.run_cli('uninstall', '--forget')
        self.assertFalse(p.exists())
        self.assertFalse(f.exists())
        st = json.loads(self.run_cli('status', '--json').stdout)
        self.assertEqual((st['registered'], st['installed']), (False, False))

    def test_run_connects_and_writes_status(self):
        m = FakeMashu('cli')
        d, code = self.env.add_device('cli')
        gw = f'http://127.0.0.1:{self.env.port}'
        self.run_cli('register', code, '--gateway', gw, '--target', f'127.0.0.1:{m.port}')
        proc = subprocess.Popen([sys.executable, str(ROOT / 'bin' / 'mashu-remote'), 'run'], env=self.envvars,
                                stdout=subprocess.PIPE, stderr=subprocess.STDOUT)
        try:
            ok = self.env.wait(lambda: self.env.online(d['id']), 10)
            if not ok:
                proc.terminate()
                self.fail(proc.communicate(timeout=10)[0].decode())
            sf = self.t / 'home' / 'status.json'
            self.assertTrue(self.env.wait(lambda: sf.exists() and json.loads(sf.read_text()).get('connected'), 5))
        finally:
            proc.terminate()
            proc.communicate(timeout=10)
            m.stop()
        self.assertTrue(self.env.wait(lambda: not self.env.online(d['id']), 5))


if __name__ == '__main__':
    unittest.main()
