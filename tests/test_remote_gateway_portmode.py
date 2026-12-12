"""#39 远程网关「端口模式」：没有域名时用公网 IP，主站一个端口、每台设备一个端口。
浏览器的 cookie 不按端口隔离，所以这里的客户端按主机名共用 cookie，验证多台设备同时打开互不顶掉、网关 cookie 不转给设备。"""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import ADMIN_PW, BASE, Client, FakeMashu, GatewayEnv, LoopThread  # noqa: E402

from gateway import config as gwconfig  # noqa: E402
from gateway.store import Store, StoreError  # noqa: E402

MAIN_PORT, DEV_BASE = 9443, 9444
MAIN = f'{BASE}:{MAIN_PORT}'


class SharedJarClient(Client):
    """和浏览器一样：同一主机名不同端口共用 cookie。"""

    def req(self, host, method, path, body=None, headers=None, origin=True, raw=False):
        hostname = host.rsplit(':', 1)[0]
        jar = self.jar
        self.jar = _Alias(jar, hostname)
        try:
            return super().req(host, method, path, body, headers, origin, raw)
        finally:
            self.jar = jar


class _Alias(dict):
    def __init__(self, real, key):
        super().__init__()
        self.real, self.key = real, key

    def get(self, _host, default=None):
        return self.real.get(self.key, default)

    def setdefault(self, _host, default=None):
        return self.real.setdefault(self.key, default)


def dev_host(d):
    return f'{BASE}:{DEV_BASE + d["slot"]}'


class ConfigTest(unittest.TestCase):
    def test_port_mode_needs_ports(self):
        with self.assertRaises(ValueError):
            gwconfig.load(None, route_by='port', base_domain='1.2.3.4')
        cfg = gwconfig.load(None, route_by='port', base_domain='1.2.3.4', public_port=9443, device_port_base=9444)
        self.assertEqual(cfg.main_origin, 'https://1.2.3.4:9443')
        self.assertEqual(cfg.device_origin({'name': 'a', 'slot': 2}), 'https://1.2.3.4:9446')
        self.assertIsNone(cfg.slot_of_port(9443))
        self.assertEqual(cfg.slot_of_port('9444'), 0)
        self.assertIsNone(cfg.slot_of_port(9444 + 16))
        host = gwconfig.load(None)
        self.assertEqual(host.device_origin('studio'), 'https://studio.mashu.geekcaesar.com')

    def test_slots_reuse_and_limit(self):
        s = Store(':memory:')
        u = s.create_user('owner', 'x', 'admin')
        a = s.create_device('a', owner_id=u['id'], max_slots=2)
        b = s.create_device('b', owner_id=u['id'], max_slots=2)
        self.assertEqual((a['slot'], b['slot']), (0, 1))
        with self.assertRaises(StoreError):
            s.create_device('c', owner_id=u['id'], max_slots=2)
        s.delete_device(a['id'])
        self.assertEqual(s.create_device('c', owner_id=u['id'], max_slots=2)['slot'], 0)


class PortModeE2ETest(unittest.TestCase):
    def setUp(self):
        from connector.client import Connector
        self.env = GatewayEnv(route_by='port', public_port=MAIN_PORT, device_port_base=DEV_BASE, device_port_max=4)
        self.mashus, self.conns, self.devs = [], [], []
        for name in ('studio', 'laptop'):
            m = FakeMashu(name)
            d, code = self.env.add_device(name)
            st, js, _, _ = self.client().req(MAIN, 'POST', '/device/register', {'code': code}, origin=False)
            self.assertEqual(st, 200, js)
            self.assertEqual(js['url'], f'http://{BASE}:{DEV_BASE + d["slot"]}')
            lt = LoopThread()
            c = Connector(f'http://127.0.0.1:{self.env.port}', js['key'], target=f'127.0.0.1:{m.port}',
                          log=lambda *a: None, host_header=MAIN)
            asyncio.run_coroutine_threadsafe(c.run_forever(), lt.loop)
            self.mashus.append(m)
            self.conns.append((c, lt))
            self.devs.append(d)
        self.assertTrue(self.env.wait(lambda: all(self.env.online(d['id']) for d in self.devs)))

    def tearDown(self):
        for c, lt in self.conns:
            try:
                lt.run(c.stop(), 5)
            except Exception:
                pass
            lt.stop()
        self.env.stop()
        for m in self.mashus:
            m.stop()

    def client(self):
        return SharedJarClient(self.env.port)

    def login(self):
        c = self.client()
        st, js, _, _ = c.req(MAIN, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW,
                                                            'totp': self.env.totp_now()})
        self.assertEqual(st, 200, js)
        self.env.clock.advance(31)
        return c

    def open(self, c, d):
        st, js, _, _ = c.req(MAIN, 'POST', f'/api/devices/{d["name"]}/open', {})
        self.assertEqual(st, 200, js)
        prefix = f'http://{dev_host(d)}'
        self.assertTrue(js['url'].startswith(prefix + '/__gw/enter'), js['url'])
        st, _, body, _ = c.req(dev_host(d), 'GET', js['url'][len(prefix):])
        self.assertEqual(st, 200)
        self.assertIn(b"location.replace('/')", body)

    def test_two_devices_open_at_once_without_crosstalk_or_cookie_leak(self):
        c = self.login()
        for d in self.devs:
            self.open(c, d)
        names = sorted(c.jar[BASE])
        self.assertEqual(names, sorted(['mg_s'] + [f'mg_d{d["id"]}' for d in self.devs]))
        for _ in range(3):
            for d in self.devs:
                st, js, _, _ = c.req(dev_host(d), 'GET', '/api/state')
                self.assertEqual((st, js['device']), (200, d['name']))
                self.assertIsNone(js['cookie'], '网关 cookie 不能转给设备')
        st, js, _, _ = c.req(dev_host(self.devs[0]), 'POST', '/api/send', {'x': 1})
        self.assertEqual((st, js['device']), (200, 'studio'))

    def test_unknown_port_and_wrong_host_and_cross_origin(self):
        c = self.login()
        self.open(c, self.devs[0])
        self.assertEqual(c.req(f'{BASE}:{DEV_BASE + 3}', 'GET', '/api/state')[0], 404)    # 槽位空着
        self.assertEqual(c.req(f'{BASE}:8000', 'GET', '/')[0], 404)                      # 不在范围
        self.assertEqual(c.req(f'evil.example:{MAIN_PORT}', 'GET', '/')[0], 404)
        # 设备 cookie 只认自己那台：拿 studio 的会话去 laptop 的端口 → 未登录
        st, _, _, _ = c.req(dev_host(self.devs[1]), 'GET', '/api/state')
        self.assertEqual(st, 401)
        # 别的端口（别的设备）发起的写请求：来源校验失败
        st, _, _, _ = c.req(dev_host(self.devs[0]), 'POST', '/api/send', {'x': 1},
                            headers={'Origin': f'http://{dev_host(self.devs[1])}'})
        self.assertEqual(st, 403)
        st, _, _, _ = c.req(MAIN, 'POST', '/auth/logout-all', {}, headers={'Origin': f'http://{dev_host(self.devs[0])}'})
        self.assertEqual(st, 403)

    def test_trusted_proxy_port_header_wins(self):
        c = self.login()
        self.open(c, self.devs[0])
        # nginx 把真实监听端口写进 X-Forwarded-Port；Host 头里的端口是客户端给的，不作数
        st, js, _, _ = c.req(MAIN, 'GET', '/api/state', headers={'X-Forwarded-Port': str(DEV_BASE)})
        self.assertEqual((st, js['device']), (200, 'studio'))
        st, js, _, _ = c.req(MAIN, 'GET', '/auth/me')
        self.assertEqual(js['route_by'], 'port')


if __name__ == '__main__':
    unittest.main()
