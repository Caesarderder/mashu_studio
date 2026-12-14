"""#63 网关侧栏顺序按账号存网关：只能读写自己的、要登录、坏数据 400、两个账号互不串、换一个客户端（浏览器）同账号一致。"""
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import BASE, GatewayEnv  # noqa: E402

URL = '/api/my/sidebar-order'


class SidebarOrderApiTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.env = GatewayEnv()
        cls.admin = cls.env.login_admin()

    @classmethod
    def tearDownClass(cls):
        cls.env.stop()

    def test_roundtrip_and_other_browser(self):
        body = {'devices': ['home', 'studio', 'home'], 'bots': {'studio': ['idlep', 'mashu'], 'home': []}}
        st, js, _, _ = self.admin.req(BASE, 'POST', URL, body)
        self.assertEqual(st, 200, js)
        other = self.env.login_admin(self.env.client())          # 换一个浏览器登录同账号
        worker = {'dev': 'studio', 'ch': 'mashu', 'tier': 'other', 'order': ['mashu/b', 'mashu/a', 'mashu/b']}
        self.assertEqual(self.admin.req(BASE, 'POST', URL, {'worker_order': worker})[0], 200)
        running = dict(worker, tier='running', order=['mashu/c', 'mashu/d'])
        self.assertEqual(other.req(BASE, 'POST', URL, {'worker_order': running})[0], 200)
        self.assertEqual(other.req(BASE, 'POST', URL, {'worker_order': dict(running, tier='bad')})[0], 400)
        st, js, _, _ = other.req(BASE, 'GET', URL)
        self.assertEqual(js, {
            'devices': ['home', 'studio'], 'bots': {'studio': ['idlep', 'mashu'], 'home': []}, 'hidden': {}, 'pinned': [],
            'workers': {'studio\nmashu\nother': ['mashu/b', 'mashu/a'], 'studio\nmashu\nrunning': ['mashu/c', 'mashu/d']},
        })

    def test_auth_and_isolation(self):
        self.assertEqual(self.env.client().req(BASE, 'GET', URL)[0], 401)
        self.assertEqual(self.env.client().req(BASE, 'POST', URL, {'devices': ['x']})[0], 401)
        self.admin.req(BASE, 'POST', URL, {'devices': ['mine']})
        worker = {'dev': 'studio', 'ch': 'mashu', 'tier': 'running', 'order': ['mashu/c', 'mashu/d']}
        self.assertEqual(self.admin.req(BASE, 'POST', URL, {'worker_order': worker})[0], 200)
        g = self.env.client()
        st, js, _, _ = g.req(BASE, 'POST', '/auth/register', {'username': 'viewer', 'password': 'viewer-password-1'})
        self.assertEqual(st, 200, js)
        self.assertEqual(g.req(BASE, 'GET', URL)[1], {'devices': [], 'bots': {}, 'hidden': {}, 'pinned': [], 'workers': {}})
        self.assertEqual(g.req(BASE, 'POST', URL, {'devices': ['theirs']})[0], 200)
        self.assertEqual(self.admin.req(BASE, 'GET', URL)[1]['devices'], ['mine'])         # 也写不到别人的
        self.assertEqual(g.req(BASE, 'POST', URL, {'devices': ['a']}, origin=False)[0], 403)   # 来源校验

    def test_bad_input_rejected_and_old_data_kept(self):
        self.admin.req(BASE, 'POST', URL, {'devices': ['keep']})
        for bad in ({'devices': 'x'}, {'devices': [1]}, {'devices': ['']}, {'devices': ['x' * 65]},
                    {'bots': [1]}, {'bots': {'d': 'x'}}, {'bots': {'d': [None]}}, {'bots': {'': ['a']}}):
            self.assertEqual(self.admin.req(BASE, 'POST', URL, bad)[0], 400, bad)
        self.assertEqual(self.admin.req(BASE, 'GET', URL)[1]['devices'], ['keep'])


if __name__ == '__main__':
    unittest.main()
