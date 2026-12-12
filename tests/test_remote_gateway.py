"""#39 远程网关：账号、TOTP、会话、限速、授权、访客链接、跳转票据、来源校验、拒绝路径（不起设备 connector）。"""
import asyncio
import os
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from test_remote_gateway_harness import ADMIN_PW, BASE, GatewayEnv, sec  # noqa: E402,F401

from gateway import mux, wsproto  # noqa: E402
from gateway.store import Store, StoreError  # noqa: E402

DEV = f'studio.{BASE}'


class PrimitiveTest(unittest.TestCase):
    def test_totp_rfc6238_vectors(self):
        secret = 'GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ'      # '12345678901234567890'
        self.assertEqual(sec.totp(secret, at=59, digits=8), '94287082')
        self.assertEqual(sec.totp(secret, at=1111111109, digits=8), '07081804')
        self.assertEqual(sec.totp(secret, at=2000000000, digits=8), '69279037')

    def test_totp_window_and_replay(self):
        s = sec.new_totp_secret()
        code = sec.totp(s, at=1000)
        c = sec.totp_verify(s, code, at=1000)
        self.assertIsNotNone(c)
        self.assertIsNone(sec.totp_verify(s, code, at=1000, last_counter=c))
        self.assertIsNotNone(sec.totp_verify(s, code, at=1000 + 30))   # 前后各一格
        self.assertIsNone(sec.totp_verify(s, code, at=1000 + 120))
        self.assertIsNone(sec.totp_verify(s, 'abc', at=1000))

    def test_password_hash(self):
        h = sec.hash_password('correct horse battery')
        self.assertTrue(h.startswith('scrypt$'))
        self.assertTrue(sec.verify_password('correct horse battery', h))
        self.assertFalse(sec.verify_password('correct horse batterx', h))
        self.assertFalse(sec.verify_password('x', 'garbage'))
        self.assertTrue(sec.password_problem(''))
        self.assertFalse(sec.password_problem('1234'))
        self.assertEqual(sec.password_problem('long-enough-pw'), '')

    def test_ws_frames_roundtrip(self):
        async def go():
            for mask in (False, True):
                for n in (0, 5, 125, 126, 65535, 70000):
                    payload = bytes(i % 251 for i in range(n))
                    r = asyncio.StreamReader()
                    r.feed_data(wsproto.encode_frame(wsproto.OP_BIN, payload, mask=mask))
                    fin, op, masked, data = await wsproto.read_frame(r)
                    self.assertEqual((fin, op, masked, data), (True, wsproto.OP_BIN, mask, payload))
        asyncio.run(go())

    def test_mux_pack(self):
        sid, kind, payload = mux.unpack(mux.pack(7, mux.REQ, {'a': 1}))
        self.assertEqual((sid, kind, payload), (7, mux.REQ, b'{"a": 1}'))

    def test_store_validation(self):
        st = Store(':memory:')
        with self.assertRaises(StoreError):
            st.create_device('Bad_Name')
        with self.assertRaises(StoreError):
            st.create_device('www')
        with self.assertRaises(StoreError):
            st.create_user('a', 'long-enough-pw')
        u = st.create_user('boss', 'long-enough-pw', 'admin')
        with self.assertRaises(StoreError):
            st.delete_user(u['id'])            # 最后一个管理员
        with self.assertRaises(StoreError):
            st.update_user(u['id'], disabled=True)


class GatewayAuthTest(unittest.TestCase):
    def setUp(self):
        self.env = GatewayEnv()
        self.dev, self.code = self.env.add_device('studio')
        self.dev2, _ = self.env.add_device('laptop')

    def tearDown(self):
        self.env.stop()

    # --- 未登录 ---
    def test_unauthenticated_is_rejected_everywhere(self):
        c = self.env.client()
        self.assertEqual(c.req(BASE, 'GET', '/auth/me')[0], 401)
        self.assertEqual(c.req(BASE, 'GET', '/api/devices')[0], 401)
        self.assertEqual(c.req(BASE, 'GET', '/api/admin/users')[0], 401)
        st, js, _, _ = c.req(DEV, 'GET', '/api/state')
        self.assertEqual(st, 401)
        self.assertEqual(c.req(DEV, 'POST', '/api/send', {'x': 1})[0], 401)
        st, _, _, r = c.req(DEV, 'GET', '/')
        self.assertEqual(st, 302)
        self.assertEqual(r.getheader('Location'), f'http://{BASE}/?open=studio')
        self.assertEqual(c.req(f'nope.{BASE}', 'GET', '/api/state')[0], 404)
        self.assertEqual(c.req('evil.example', 'GET', '/')[0], 404)

    def test_portal_page_has_security_headers(self):
        st, _, data, r = self.env.client().req(BASE, 'GET', '/')
        self.assertEqual(st, 200)
        self.assertIn('麻薯远程', data.decode())
        self.assertIn("frame-ancestors 'none'", r.getheader('Content-Security-Policy'))
        self.assertEqual(r.getheader('X-Frame-Options'), 'DENY')

    # --- 登录 / TOTP / 限速 / 会话 ---
    def test_login_requires_totp_and_blocks_replay(self):
        c = self.env.client()
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW})
        self.assertEqual((st, js.get('need_totp')), (401, True))
        self.assertNotIn(BASE, c.jar)
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW, 'totp': '000000'})
        self.assertEqual(st, 401)
        code = self.env.totp_now()
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW, 'totp': code})
        self.assertEqual(st, 200, js)
        self.assertIn('mg_s', c.jar[BASE])
        self.assertEqual(c.req(BASE, 'GET', '/auth/me')[1]['user']['username'], 'admin')
        c2 = self.env.client()
        st, _, _, _ = c2.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW, 'totp': code})
        self.assertEqual(st, 401, '同一个验证码不能用两次')

    def test_cookie_flags(self):
        env = GatewayEnv(cookie_secure=True)
        try:
            c = env.client()
            _, _, _, r = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW,
                                                             'totp': env.totp_now()})
            sc = r.getheader('Set-Cookie')
            for flag in ('__Host-mg_s=', 'HttpOnly', 'Secure', 'SameSite=Strict', 'Path=/'):
                self.assertIn(flag, sc)
            self.assertNotIn('Domain=', sc)
        finally:
            env.stop()

    def test_login_rate_limit_and_unlock(self):
        c = self.env.client()
        for _ in range(5):
            st, _, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': 'wrong-password'})
            self.assertEqual(st, 401)
        st, js, _, r = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW,
                                                           'totp': self.env.totp_now()})
        self.assertEqual(st, 429)
        self.assertTrue(r.getheader('Retry-After'))
        self.env.clock.advance(16 * 60)
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW,
                                                           'totp': self.env.totp_now()})
        self.assertEqual(st, 200, js)

    def test_ip_rate_limit_across_usernames(self):
        c = self.env.client()
        for i in range(20):
            c.req(BASE, 'POST', '/auth/login', {'username': f'nobody{i}', 'password': 'wrong-password'})
        st, _, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW,
                                                          'totp': self.env.totp_now()})
        self.assertEqual(st, 429)

    def test_session_idle_expiry_and_logout(self):
        c = self.env.login_admin()
        self.assertEqual(c.req(BASE, 'GET', '/auth/me')[0], 200)
        old = dict(c.jar[BASE])
        self.assertEqual(c.req(BASE, 'POST', '/auth/logout', {})[0], 200)
        c.jar[BASE] = old                                    # 登出后拿旧 cookie 再来
        self.assertEqual(c.req(BASE, 'GET', '/auth/me')[0], 401)
        c = self.env.login_admin()
        self.env.clock.advance(12 * 3600 + 120)
        self.assertEqual(c.req(BASE, 'GET', '/auth/me')[0], 401)

    def test_session_absolute_expiry(self):
        c = self.env.login_admin()
        for _ in range(8):                                   # 一直有动静也到 7 天上限
            self.env.clock.advance(86400 - 100)
            c.req(BASE, 'GET', '/auth/me')
        self.assertEqual(c.req(BASE, 'GET', '/auth/me')[0], 401)

    def test_csrf_origin_check(self):
        c = self.env.login_admin()
        st, _, _, _ = c.req(BASE, 'POST', '/api/my/devices', {'name': 'x1'}, origin=False)
        self.assertEqual(st, 403)
        st, _, _, _ = c.req(BASE, 'POST', '/api/my/devices', {'name': 'x1'},
                            origin=False, headers={'Origin': f'http://studio.{BASE}'})
        self.assertEqual(st, 403)
        self.assertEqual(c.req(BASE, 'POST', '/api/my/devices', {'name': 'x1'})[0], 200)
        st, _, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW},
                            origin=False, headers={'Origin': 'https://evil.example'})
        self.assertEqual(st, 403)

    # --- 设备子域名：票据与 cookie 隔离 ---
    def test_ticket_single_use_and_device_bound(self):
        c = self.env.login_admin()
        st, js, _, _ = c.req(BASE, 'POST', '/api/devices/studio/open', {})
        self.assertEqual(st, 200)
        path = js['url'].split(DEV, 1)[1]
        self.assertTrue(js['url'].startswith(f'http://{DEV}/__gw/enter?t='))
        other = self.env.client()
        self.assertEqual(other.req(f'laptop.{BASE}', 'GET', path)[0], 403, '票据只能用在签发的设备上')
        st, _, _, r = c.req(DEV, 'GET', path)
        self.assertEqual(st, 403, '用错设备后票据已作废')
        st, js, _, _ = c.req(BASE, 'POST', '/api/devices/studio/open', {})
        path = js['url'].split(DEV, 1)[1]
        st, _, body, r = c.req(DEV, 'GET', path)
        self.assertEqual(st, 200)
        self.assertIn(b"location.replace('/')", body)   # 同源脚本跳转，不用 302（SameSite=Strict 重定向链问题）
        self.assertIn('mg_d', c.jar[DEV])
        self.assertEqual(c.req(DEV, 'GET', path)[0], 403, '票据只能用一次')
        # 设备离线：已登录访问返回 503，不是 401
        self.assertEqual(c.req(DEV, 'GET', '/api/state')[0], 503)

    def test_cookie_isolation_between_hosts(self):
        c = self.env.login_admin()
        self.assertEqual(self.env.open_device(c, 'studio')[0], 302)
        stolen = c.jar[DEV]['mg_d']
        x = self.env.client()
        x.jar[f'laptop.{BASE}'] = {'mg_d': stolen}
        self.assertEqual(x.req(f'laptop.{BASE}', 'GET', '/api/state')[0], 401, '设备 cookie 不能拿到别的设备用')
        x.jar[DEV] = {'mg_s': c.jar[BASE]['mg_s']}
        self.assertEqual(x.req(DEV, 'GET', '/api/state')[0], 401, '主站 cookie 不能直接进设备')
        x.jar[BASE] = {'mg_s': stolen}
        self.assertEqual(x.req(BASE, 'GET', '/auth/me')[0], 401, '设备 cookie 不能当主站会话')

    def test_same_account_two_browsers(self):
        a = self.env.login_admin()
        b = self.env.login_admin()                      # 同一账号第二个浏览器登录，不挤掉第一个
        for c in (a, b):
            self.assertEqual(c.req(BASE, 'GET', '/auth/me')[0], 200)
            self.assertEqual(self.env.open_device(c, 'studio')[0], 302)
            self.assertEqual(c.req(DEV, 'POST', '/api/send', {})[0], 503)   # 过了登录与授权，设备离线
        a.req(BASE, 'POST', '/auth/logout', {})         # 一端退出不影响另一端
        self.assertEqual(a.req(DEV, 'GET', '/api/state')[0], 401)
        self.assertEqual(b.req(BASE, 'GET', '/auth/me')[0], 200)
        self.assertEqual(b.req(DEV, 'POST', '/api/send', {})[0], 503)

    def test_logout_kills_device_sessions(self):
        c = self.env.login_admin()
        self.env.open_device(c, 'studio')
        self.assertEqual(c.req(DEV, 'GET', '/api/state')[0], 503)
        c.req(BASE, 'POST', '/auth/logout', {})
        self.assertEqual(c.req(DEV, 'GET', '/api/state')[0], 401)

    def test_device_post_requires_same_origin(self):
        c = self.env.login_admin()
        self.env.open_device(c, 'studio')
        self.assertEqual(c.req(DEV, 'POST', '/api/send', {}, origin=False)[0], 403)
        self.assertEqual(c.req(DEV, 'POST', '/api/send', {}, origin=False,
                               headers={'Origin': f'http://laptop.{BASE}'})[0], 403)
        self.assertEqual(c.req(DEV, 'POST', '/api/send', {})[0], 503)     # 过了校验，设备离线

    def test_denied_paths(self):
        c = self.env.login_admin()
        self.env.open_device(c, 'studio')
        self.assertEqual(c.req(DEV, 'POST', '/api/reveal', {'path': '/'})[0], 403)
        self.assertEqual(c.req(DEV, 'POST', '/api/config/export', {'with_secrets': True})[0], 403)
        self.assertEqual(c.req(DEV, 'POST', '/api/config/export', {'with_secrets': 1, 'passphrase': 'x'})[0], 403)
        self.assertEqual(c.req(DEV, 'POST', '/api/config/export', b'not json',
                               headers={'Content-Type': 'application/json'})[0], 403)
        self.assertEqual(c.req(DEV, 'POST', '/api/config/export', {'with_secrets': False})[0], 503)

    def test_body_limit(self):
        c = self.env.login_admin()
        self.env.open_device(c, 'studio')
        big = b'x' * (4 * 1024 * 1024 + 10)
        self.assertEqual(c.req(DEV, 'POST', '/api/send', big)[0], 413)
        self.assertEqual(c.req(DEV, 'POST', '/api/upload', big)[0], 503)   # 上传接口上限更大

    # --- 授权 ---
    def _member(self, name='bob', pw='member-password-1'):
        admin = self.env.login_admin()
        st, js, _, _ = admin.req(BASE, 'POST', '/api/admin/users', {'username': name, 'password': pw})
        self.assertEqual(st, 200, js)
        m = self.env.client()
        st, _, _, _ = m.req(BASE, 'POST', '/auth/login', {'username': name, 'password': pw})
        self.assertEqual(st, 200)
        return admin, m, js['user']['id']

    def test_member_grants_read_control_and_revoke(self):
        admin, m, uid = self._member()
        did = self.dev['id']
        self.assertEqual(m.req(BASE, 'GET', '/api/devices')[1]['devices'], [])
        self.assertEqual(m.req(BASE, 'POST', '/api/devices/studio/open', {})[0], 403)
        self.assertEqual(m.req(BASE, 'GET', '/api/admin/users')[0], 403)
        st, js, _, _ = admin.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'bob', 'perm': 'read'})
        self.assertEqual(st, 200, js)
        self.assertEqual([(x['username'], x['perm']) for x in js['shares']], [('bob', 'read')])
        devs = m.req(BASE, 'GET', '/api/devices')[1]['devices']
        self.assertEqual([(d['name'], d['perm'], d['online'], d['mine'], d['owner']) for d in devs],
                         [('studio', 'read', False, False, 'admin')])
        self.assertEqual(self.env.open_device(m, 'studio')[0], 302)
        self.assertEqual(self.env.open_device(m, 'laptop')[0], 403)
        self.assertEqual(m.req(DEV, 'GET', '/api/state')[0], 503)
        self.assertEqual(m.req(DEV, 'POST', '/api/send', {})[0], 403, '只读不能 POST')
        admin.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'bob', 'perm': 'control'})
        self.assertEqual(m.req(DEV, 'POST', '/api/send', {})[0], 503)
        admin.req(BASE, 'POST', f'/api/my/devices/{did}/shares/delete', {'user_id': uid})
        self.assertIn(m.req(DEV, 'GET', '/api/state')[0], (401, 403), '取消分享立即生效')
        self.assertEqual(admin.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'nobody', 'perm': 'read'})[0], 404)
        self.assertEqual(admin.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'admin', 'perm': 'read'})[0], 400)

    def test_owner_binds_and_shares_own_device(self):
        """每个账号绑定自己的设备，再分享给别的账号；管理员不能直接访问别人的设备。"""
        admin, bob, bob_id = self._member('bob', 'bob-password-1')
        admin.req(BASE, 'POST', '/api/admin/users', {'username': 'carol', 'password': 'carol-password'})
        carol = self.env.client()
        carol.req(BASE, 'POST', '/auth/login', {'username': 'carol', 'password': 'carol-password'})
        st, js, _, _ = bob.req(BASE, 'POST', '/api/my/devices', {'name': 'bobmac', 'label': 'Bob 的 Mac'})
        self.assertEqual(st, 200, js)
        did = js['device']['id']
        self.assertTrue(js['code'].startswith('mdc_'))
        mine = bob.req(BASE, 'GET', '/api/my/devices')[1]
        self.assertEqual([d['name'] for d in mine['devices']], ['bobmac'])
        self.assertEqual(mine['others'], [])
        devs = bob.req(BASE, 'GET', '/api/devices')[1]['devices']
        self.assertEqual([(d['name'], d['mine'], d['perm']) for d in devs], [('bobmac', True, 'control')])
        # 管理员看得到（可停用 / 删除），但没有访问权，也不能替主人分享
        self.assertNotIn('bobmac', [d['name'] for d in admin.req(BASE, 'GET', '/api/devices')[1]['devices']])
        self.assertIn('bobmac', [d['name'] for d in admin.req(BASE, 'GET', '/api/my/devices')[1]['others']])
        self.assertEqual(self.env.open_device(admin, 'bobmac')[0], 403)
        self.assertEqual(admin.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'carol'})[0], 403)
        self.assertEqual(admin.req(BASE, 'POST', f'/api/my/devices/{did}/code', {})[0], 403)
        # 别人的设备：普通成员连看都看不到操作入口
        self.assertEqual(carol.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'carol'})[0], 403)
        self.assertEqual(carol.req(BASE, 'DELETE', f'/api/my/devices/{did}')[0], 403)
        # bob 分享给 carol
        st, _, _, _ = bob.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'carol', 'perm': 'control'})
        self.assertEqual(st, 200)
        devs = carol.req(BASE, 'GET', '/api/devices')[1]['devices']
        self.assertEqual([(d['name'], d['mine'], d['owner'], d['perm']) for d in devs], [('bobmac', False, 'bob', 'control')])
        self.assertEqual(self.env.open_device(carol, 'bobmac')[0], 302)
        self.assertEqual(carol.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'admin'})[0], 403,
                         '被分享的人不能再转分享')
        # 访客链接只能选自己的设备
        self.assertEqual(carol.req(BASE, 'POST', '/api/my/guest-links', {'devices': [did]})[0], 403)
        st, js, _, _ = bob.req(BASE, 'POST', '/api/my/guest-links', {'devices': [did], 'ttl_hours': 1})
        self.assertEqual(st, 200)
        self.assertEqual(carol.req(BASE, 'POST', f"/api/my/guest-links/{js['link']['id']}/revoke", {})[0], 403)
        self.assertEqual(len(carol.req(BASE, 'GET', '/api/my/guest-links')[1]['links']), 0)
        self.assertEqual(len(admin.req(BASE, 'GET', '/api/my/guest-links')[1]['links']), 1, '管理员能看到全部链接')
        # 管理员可以停用别人的设备（共享的人立刻进不去）
        self.assertEqual(admin.req(BASE, 'POST', f'/api/my/devices/{did}', {'disabled': True})[0], 200)
        self.assertEqual(carol.req(f'bobmac.{BASE}', 'GET', '/api/state')[0], 403)
        self.assertEqual(admin.req(BASE, 'POST', f'/api/my/devices/{did}', {'label': 'x'})[0], 403, '改名只归主人')
        # 删掉主人账号：名下设备一起删
        admin.req(BASE, 'DELETE', f'/api/admin/users/{bob_id}')
        self.assertIsNone(self.env.lt.call(self.env.store.device, did))

    def test_disable_and_kick(self):
        admin, m, uid = self._member()
        self.assertEqual(m.req(BASE, 'GET', '/auth/me')[0], 200)
        admin.req(BASE, 'POST', f'/api/admin/users/{uid}/kick', {})
        self.assertEqual(m.req(BASE, 'GET', '/auth/me')[0], 401)
        admin.req(BASE, 'POST', f'/api/admin/users/{uid}', {'disabled': True})
        st, _, _, _ = m.req(BASE, 'POST', '/auth/login', {'username': 'bob', 'password': 'member-password-1'})
        self.assertEqual(st, 403)

    def test_new_admin_must_enable_totp(self):
        admin = self.env.login_admin()
        st, js, _, _ = admin.req(BASE, 'POST', '/api/admin/users',
                                 {'username': 'ops', 'password': 'ops-password-1', 'role': 'admin'})
        self.assertEqual(st, 200)
        c = self.env.client()
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'ops', 'password': 'ops-password-1'})
        self.assertEqual((st, js['must_totp']), (200, True))
        st, js, _, _ = c.req(BASE, 'GET', '/api/devices')
        self.assertEqual((st, js['must_totp']), (403, True))
        self.assertEqual(c.req(BASE, 'POST', '/api/devices/studio/open', {})[0], 403)
        st, js, _, _ = c.req(BASE, 'POST', '/auth/totp/setup', {})
        self.assertEqual(st, 200)
        self.assertTrue(js['uri'].startswith('otpauth://totp/'))
        self.assertEqual(c.req(BASE, 'POST', '/auth/totp/confirm', {'code': '000000'})[0], 400)
        st, _, _, _ = c.req(BASE, 'POST', '/auth/totp/confirm', {'code': sec.totp(js['secret'], at=self.env.clock())})
        self.assertEqual(st, 200)
        self.assertEqual(c.req(BASE, 'GET', '/api/devices')[0], 200)
        self.assertEqual(c.req(BASE, 'POST', '/auth/totp/disable', {'password': 'ops-password-1'})[0], 400)

    def test_change_password_kicks_other_sessions(self):
        admin, m, uid = self._member()
        m2 = self.env.client()
        m2.req(BASE, 'POST', '/auth/login', {'username': 'bob', 'password': 'member-password-1'})
        self.assertEqual(m.req(BASE, 'POST', '/auth/password', {'old': 'bad', 'new': 'member-password-2'})[0], 400)
        self.assertEqual(m.req(BASE, 'POST', '/auth/password', {'old': 'member-password-1', 'new': 'member-password-2'})[0], 200)
        self.assertEqual(m.req(BASE, 'GET', '/auth/me')[0], 200)
        self.assertEqual(m2.req(BASE, 'GET', '/auth/me')[0], 401)

    # --- 访客链接 ---
    def _link(self, admin, **kw):
        body = {'devices': [self.dev['id']], 'perm': 'read', 'ttl_hours': 2, 'max_uses': 1}
        body.update(kw)
        st, js, _, _ = admin.req(BASE, 'POST', '/api/my/guest-links', body)
        self.assertEqual(st, 200, js)
        return js['link']['id'], js['url'].rsplit('/', 1)[1]

    def test_guest_link_lifecycle(self):
        admin = self.env.login_admin()
        lid, token = self._link(admin)
        g = self.env.client()
        info = g.req(BASE, 'GET', f'/auth/guest/{token}')[1]
        self.assertEqual((info['usable'], info['devices'], info['perm']), (True, ['studio'], 'read'))
        st, js, _, _ = g.req(BASE, 'POST', '/auth/guest/redeem', {'token': token, 'username': 'guest1',
                                                                   'password': 'guest-password-1'})
        self.assertEqual(st, 200, js)
        devs = g.req(BASE, 'GET', '/api/devices')[1]['devices']
        self.assertEqual([d['name'] for d in devs], ['studio'])
        self.assertEqual(self.env.open_device(g, 'laptop')[0], 403)
        self.assertEqual(self.env.open_device(g, 'studio')[0], 302)
        self.assertEqual(g.req(DEV, 'POST', '/api/send', {})[0], 403)
        self.assertEqual(g.req(BASE, 'GET', '/api/admin/users')[0], 403)
        # 用完了
        g2 = self.env.client()
        st, _, _, _ = g2.req(BASE, 'POST', '/auth/guest/redeem', {'token': token, 'username': 'guest2',
                                                                   'password': 'guest-password-1'})
        self.assertEqual(st, 403)
        # 撤销：会话立即失效，也不能再登录
        admin.req(BASE, 'POST', f'/api/my/guest-links/{lid}/revoke', {})
        self.assertEqual(g.req(BASE, 'GET', '/auth/me')[0], 401)
        self.assertEqual(g.req(DEV, 'GET', '/api/state')[0], 401)
        st, _, _, _ = g.req(BASE, 'POST', '/auth/login', {'username': 'guest1', 'password': 'guest-password-1'})
        self.assertEqual(st, 403)

    def test_guest_link_expiry_and_control(self):
        admin = self.env.login_admin()
        lid, token = self._link(admin, perm='control', ttl_hours=1, max_uses=3)
        g = self.env.client()
        g.req(BASE, 'POST', '/auth/guest/redeem', {'token': token, 'username': 'g1', 'password': 'guest-password-1'})
        self.env.open_device(g, 'studio')
        self.assertEqual(g.req(DEV, 'POST', '/api/send', {})[0], 503, '可控制访客能 POST（设备离线）')
        self.env.clock.advance(3601)
        self.assertEqual(g.req(DEV, 'GET', '/api/state')[0], 401)
        self.assertEqual(g.req(BASE, 'GET', '/auth/me')[0], 401)
        st, _, _, _ = self.env.client().req(BASE, 'POST', '/auth/guest/redeem',
                                            {'token': token, 'username': 'g2', 'password': 'guest-password-1'})
        self.assertEqual(st, 403)
        self.assertEqual(self.env.client().req(BASE, 'GET', '/auth/guest/mgl_bogus')[0], 404)

    def test_guest_cannot_get_extra_grants(self):
        admin = self.env.login_admin()
        lid, token = self._link(admin)
        g = self.env.client()
        g.req(BASE, 'POST', '/auth/guest/redeem', {'token': token, 'username': 'g1', 'password': 'guest-password-1'})
        st, _, _, _ = admin.req(BASE, 'POST', f"/api/my/devices/{self.dev2['id']}/shares", {'username': 'g1', 'perm': 'control'})
        self.assertEqual(st, 400)
        self.assertEqual(g.req(BASE, 'POST', '/api/my/devices', {'name': 'guestmac'})[0], 403, '访客不能绑定设备')

    # --- 设备注册 / 接入 ---
    def test_device_register_once(self):
        c = self.env.client()
        self.assertEqual(c.req(BASE, 'POST', '/device/register', {'code': 'mdc_wrong'}, origin=False)[0], 400)
        st, js, _, _ = c.req(BASE, 'POST', '/device/register', {'code': self.code}, origin=False)
        self.assertEqual(st, 200)
        self.assertTrue(js['key'].startswith('mdk_'))
        self.assertEqual(js['url'], f'http://{DEV}')
        self.assertEqual(c.req(BASE, 'POST', '/device/register', {'code': self.code}, origin=False)[0], 400)
        stored = self.env.lt.call(self.env.store.device, self.dev['id'])
        self.assertNotIn(js['key'], str(stored))
        self.assertEqual(stored['key_hash'], sec.token_hash(js['key']))

    def test_device_code_expires(self):
        d, code = self.env.add_device('mini')
        self.env.clock.advance(3601)
        self.assertEqual(self.env.client().req(BASE, 'POST', '/device/register', {'code': code}, origin=False)[0], 400)

    def test_connect_rejects_bad_key(self):
        c = self.env.client()
        st, _, _, _ = c.req(BASE, 'GET', '/device/connect', headers={
            'Authorization': 'Bearer mdk_bogus', 'Upgrade': 'websocket', 'Connection': 'Upgrade',
            'Sec-WebSocket-Key': 'dGhlIHNhbXBsZSBub25jZQ==', 'Sec-WebSocket-Version': '13'})
        self.assertEqual(st, 401)

    def test_admin_device_api_and_tls_ask(self):
        admin = self.env.login_admin()
        st, js, _, _ = admin.req(BASE, 'POST', '/api/my/devices', {'name': 'mini', 'label': '客厅'})
        self.assertEqual(st, 200)
        self.assertIn(f'register {js["code"]} --gateway http://{BASE}', js['command'])
        self.assertEqual(admin.req(BASE, 'POST', '/api/my/devices', {'name': 'mini'})[0], 400)
        c = self.env.client()
        self.assertEqual(c.req(BASE, 'GET', f'/__gw/tls-ask?domain=mini.{BASE}')[0], 200)
        self.assertEqual(c.req(BASE, 'GET', f'/__gw/tls-ask?domain={BASE}')[0], 200)
        self.assertEqual(c.req(BASE, 'GET', f'/__gw/tls-ask?domain=ghost.{BASE}')[0], 404)
        self.assertEqual(c.req(BASE, 'GET', '/__gw/tls-ask?domain=a.b.example')[0], 404)
        st, js, _, _ = admin.req(BASE, 'GET', '/api/admin/audit')
        self.assertTrue(any(a['action'] == 'device_create' for a in js['audit']))


class SelfRegisterTest(unittest.TestCase):
    """#40 自助注册、访客分配权限、麻薯命名。"""

    def setUp(self):
        self.env = GatewayEnv(register_max_per_ip=4)
        self.admin = self.env.login_admin()
        self.db = lambda fn, *a, **kw: self.env.lt.call(fn, *a, **kw)

    def tearDown(self):
        self.env.stop()

    def _register(self, name, pw='guest-password-1', c=None):
        c = c or self.env.client()
        return c, c.req(BASE, 'POST', '/auth/register', {'username': name, 'password': pw})

    def _member(self, name='bob', pw='member-password-1'):
        st, js, _, _ = self.admin.req(BASE, 'POST', '/api/admin/users', {'username': name, 'password': pw})
        self.assertEqual(st, 200, js)
        m = self.env.client()
        self.assertEqual(m.req(BASE, 'POST', '/auth/login', {'username': name, 'password': pw})[0], 200)
        return m, js['user']['id']

    def test_register_creates_guest_and_validates(self):  # AC1
        c, (st, js, _, _) = self._register('newbie')
        self.assertEqual(st, 200, js)
        self.assertEqual(js['user']['role'], 'guest')
        row = self.db(self.env.store.user_by_name, 'newbie')
        self.assertEqual((row['role'], row['guest_link_id']), ('guest', None))
        self.assertEqual(c.req(BASE, 'GET', '/auth/me')[1]['user']['username'], 'newbie', '注册后直接登录')
        for name, pw in (('NewBie', 'guest-password-1'), ('x', 'guest-password-1'), ('bad name!', 'guest-password-1'),
                         ('other', '')):
            st, js, _, _ = self._register(name, pw)[1]
            self.assertEqual(st, 400, (name, js))
            self.assertTrue(js['error'])
        self.assertEqual(self.env.client().req(BASE, 'POST', '/auth/register', {'username': 'o1', 'password': 'x-password-1'},
                                               origin=False)[0], 403, '必须同源')

    def test_guest_sees_nothing_and_cannot_manage(self):  # AC2 + AC4
        g, _ = self._register('newbie')
        self.assertEqual(g.req(BASE, 'GET', '/api/devices')[1]['devices'], [])
        d = self.db(self.env.store.create_device, 'studio', '工作室', owner_id=self.env.admin_id)
        self.assertEqual(self.env.open_device(g, 'studio')[0], 403)
        self.assertEqual(g.req(BASE, 'POST', '/api/my/devices', {'name': 'gmac'})[0], 403)
        self.assertEqual(g.req(BASE, 'POST', f"/api/my/devices/{d['id']}/shares", {'username': 'newbie'})[0], 403)
        self.assertEqual(g.req(BASE, 'POST', '/api/my/guest-links', {'devices': [d['id']]})[0], 403)
        self.assertEqual(g.req(BASE, 'GET', '/api/admin/users')[0], 403)
        self.assertEqual(g.req(BASE, 'POST', '/api/admin/users/1', {'role': 'admin'})[0], 403, '访客不能改身份')

    def test_owner_assigns_guest_permission(self):  # AC3 + AC6
        g, _ = self._register('newbie')
        bob, _ = self._member()
        st, js, _, _ = bob.req(BASE, 'POST', '/api/my/devices', {'name': 'bobmac', 'label': 'Bob 的 Mac'})
        did = js['device']['id']
        st, js, _, _ = bob.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'newbie', 'perm': 'read'})
        self.assertEqual(st, 200, js)
        self.assertEqual([(x['username'], x['perm']) for x in js['shares']], [('newbie', 'read')])
        devs = g.req(BASE, 'GET', '/api/devices')[1]['devices']
        self.assertEqual([(d['name'], d['label'], d['perm'], d['mine']) for d in devs],
                         [('bobmac', 'Bob 的 Mac', 'read', False)])
        self.assertEqual(self.env.open_device(g, 'bobmac')[0], 302)
        self.assertEqual(g.req(f'bobmac.{BASE}', 'POST', '/api/send', {})[0], 403, '只读不能控制')
        bob.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'newbie', 'perm': 'control'})
        self.assertEqual(self.env.open_device(g, 'bobmac')[0], 302)
        self.assertEqual(g.req(f'bobmac.{BASE}', 'POST', '/api/send', {})[0], 503, '可控制能 POST（设备离线）')
        bob.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'newbie', 'perm': 'read'})
        self.assertIn(g.req(f'bobmac.{BASE}', 'POST', '/api/send', {})[0], (401, 403), '改成只读即时生效')
        self.assertEqual(self.env.open_device(g, 'bobmac')[0], 302)
        self.assertEqual(g.req(f'bobmac.{BASE}', 'POST', '/api/send', {})[0], 403)
        # 管理员不能替别人分配；自己的设备可以
        self.assertEqual(self.admin.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'newbie'})[0], 403)
        own = self.db(self.env.store.create_device, 'adminmac', '', owner_id=self.env.admin_id)
        st, js, _, _ = self.admin.req(BASE, 'POST', f"/api/my/devices/{own['id']}/shares",
                                      {'username': 'newbie', 'perm': 'read'})
        self.assertEqual(st, 200, js)
        self.assertEqual(sorted(d['name'] for d in g.req(BASE, 'GET', '/api/devices')[1]['devices']),
                         ['adminmac', 'bobmac'])
        nid = self.db(self.env.store.user_by_name, 'newbie')['id']
        bob.req(BASE, 'POST', f'/api/my/devices/{did}/shares/delete', {'user_id': nid})
        self.assertEqual(self.env.open_device(g, 'bobmac')[0], 403, '收回后立即失效')
        self.assertEqual(bob.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'ghost'})[0], 404)

    def test_link_guest_still_not_directly_shareable(self):  # AC4
        d = self.db(self.env.store.create_device, 'studio', '', owner_id=self.env.admin_id)
        st, js, _, _ = self.admin.req(BASE, 'POST', '/api/my/guest-links', {'devices': [d['id']], 'ttl_hours': 1})
        token = js['url'].rsplit('/', 1)[1]
        g = self.env.client()
        self.assertEqual(g.req(BASE, 'POST', '/auth/guest/redeem',
                               {'token': token, 'username': 'lg', 'password': 'guest-password-1'})[0], 200)
        own = self.db(self.env.store.create_device, 'second', '', owner_id=self.env.admin_id)
        self.assertEqual(self.admin.req(BASE, 'POST', f"/api/my/devices/{own['id']}/shares", {'username': 'lg'})[0], 400)

    def test_register_rate_limit_does_not_block_login(self):  # AC5
        for i in range(4):
            self.assertEqual(self._register(f'user{i}')[1][0], 200)
        st, js, _, r = self._register('user4')[1]
        self.assertEqual(st, 429, js)
        self.assertIn('retry-after', {k.lower() for k, _ in r.getheaders()})
        self.assertIsNone(self.db(self.env.store.user_by_name, 'user4'))
        c = self.env.client()
        self.assertEqual(c.req(BASE, 'POST', '/auth/login', {'username': 'user0', 'password': 'guest-password-1'})[0], 200)
        self.assertIsNotNone(self.env.login_admin())
        self.env.clock.advance(3601)
        self.assertEqual(self._register('user4')[1][0], 200, '窗口过后恢复')

    def test_register_failures_are_limited_too(self):
        env = GatewayEnv(register_max_fail_per_ip=3)
        try:
            c = env.client()
            for _ in range(3):
                self.assertEqual(c.req(BASE, 'POST', '/auth/register', {'username': 'a', 'password': 'x-password-1'})[0], 400)
            self.assertEqual(c.req(BASE, 'POST', '/auth/register', {'username': 'fine', 'password': 'x-password-1'})[0], 429)
        finally:
            env.stop()

    def test_register_can_be_switched_off(self):
        env = GatewayEnv(allow_register=False)
        try:
            c = env.client()
            self.assertEqual(c.req(BASE, 'POST', '/auth/register', {'username': 'abc', 'password': 'x-password-1'})[0], 403)
            self.assertFalse(c.req(BASE, 'GET', '/auth/me')[1]['allow_register'])
        finally:
            env.stop()
        self.assertTrue(self.env.client().req(BASE, 'GET', '/auth/me')[1]['allow_register'])

    def test_only_admin_changes_roles(self):
        g, _ = self._register('newbie')
        bob, _ = self._member()
        uid = self.db(self.env.store.user_by_name, 'newbie')['id']
        self.assertEqual(bob.req(BASE, 'POST', f'/api/admin/users/{uid}', {'role': 'member'})[0], 403, '开发者不能改身份')
        self.assertEqual(g.req(BASE, 'POST', f'/api/admin/users/{uid}', {'role': 'admin'})[0], 403)
        st, js, _, _ = self.admin.req(BASE, 'POST', f'/api/admin/users/{uid}', {'role': 'member'})
        self.assertEqual(st, 200, js)
        self.assertEqual(g.req(BASE, 'GET', '/auth/me')[0], 401, '改身份后需要重新登录')
        g.req(BASE, 'POST', '/auth/login', {'username': 'newbie', 'password': 'guest-password-1'})
        self.assertEqual(g.req(BASE, 'POST', '/api/my/devices', {'name': 'newmac'})[0], 200, '升成开发者后能绑定设备')
        self.admin.req(BASE, 'POST', f'/api/admin/users/{uid}', {'role': 'guest'})
        g.req(BASE, 'POST', '/auth/login', {'username': 'newbie', 'password': 'guest-password-1'})
        self.assertEqual(g.req(BASE, 'GET', '/api/devices')[1]['devices'], [], '降成访客后名下设备不再自动可访问')

    def test_two_factor_not_required_for_guest(self):
        g, (st, js, _, _) = self._register('newbie')
        self.assertFalse(js['must_totp'])
        self.assertEqual(g.req(BASE, 'POST', '/auth/totp/setup', {})[0], 400, '访客不需要也不能开二次验证')
        bob, _ = self._member()
        self.assertEqual(bob.req(BASE, 'GET', '/api/my/devices')[0], 200, '本环境配置只要求管理员时，开发者不强制')
        self.assertTrue(self.env.gw.must_totp({'role': 'admin', 'totp_enabled': 0}))
        self.assertFalse(self.env.gw.must_totp({'role': 'guest', 'totp_enabled': 0}))
        env = GatewayEnv(totp_required_roles=['admin', 'member'])      # 配置里加上 member，开发者也必须开
        try:
            self.assertTrue(env.gw.must_totp({'role': 'member', 'totp_enabled': 0}))
            self.assertFalse(env.gw.must_totp({'role': 'guest', 'totp_enabled': 0}))
        finally:
            env.stop()

    def test_one_device_one_mashu_with_name(self):  # AC9
        bob, _ = self._member()
        st, js, _, _ = bob.req(BASE, 'POST', '/api/my/devices', {'name': 'bobmac', 'label': '工作室 Mac'})
        self.assertEqual((st, js['device']['label']), (200, '工作室 Mac'))
        did = js['device']['id']
        key1 = self.env.register(js['code'])
        code2 = bob.req(BASE, 'POST', f'/api/my/devices/{did}/code', {})[1]['code']
        key2 = self.env.register(code2)
        self.assertNotEqual(key1, key2)
        self.assertIsNone(self.db(self.env.store.device_by_key, key1), '重新绑定后旧密钥失效：一台设备只连一个麻薯')
        self.assertEqual(self.db(self.env.store.device_by_key, key2)['id'], did)
        self.assertEqual(bob.req(BASE, 'POST', f'/api/my/devices/{did}', {'label': '客厅麻薯'})[0], 200)
        self.assertEqual(bob.req(BASE, 'GET', '/api/devices')[1]['devices'][0]['label'], '客厅麻薯')
        g, _ = self._register('newbie')
        bob.req(BASE, 'POST', f'/api/my/devices/{did}/shares', {'username': 'newbie', 'perm': 'read'})
        self.assertEqual(g.req(BASE, 'GET', '/api/devices')[1]['devices'][0]['label'], '客厅麻薯')
        st, js, _, _ = bob.req(BASE, 'POST', '/api/my/guest-links', {'devices': [did], 'ttl_hours': 1})
        self.assertEqual(js['link']['device_names'], ['客厅麻薯'])
        token = js['url'].rsplit('/', 1)[1]
        self.assertEqual(self.env.client().req(BASE, 'GET', f'/auth/guest/{token}')[1]['devices'], ['客厅麻薯'])
        users = {u['username']: u for u in self.admin.req(BASE, 'GET', '/api/admin/users')[1]['users']}
        self.assertEqual(users['bob']['owned'], ['客厅麻薯'])
        self.assertEqual(users['newbie']['grants'][0]['device'], '客厅麻薯')
        d2 = bob.req(BASE, 'POST', '/api/my/devices', {'name': 'bare'})[1]['device']
        self.assertEqual(d2['label'], '', '没填名字：页面显示设备名')

    def test_portal_has_register_and_role_names(self):
        text = self.env.client().req(BASE, 'GET', '/')[2].decode()
        for needle in ('/auth/register', "member:'开发者'", "guest:'访客'", "admin:'管理员'", '麻薯名字'):
            self.assertIn(needle, text)

    def test_device_page_account_chip_endpoint(self):
        """设备页右上角的当前网关账号：网关在设备域名下回答 /__gw/me，网页里有入口。"""
        d = self.db(self.env.store.create_device, 'studio', '工作室', owner_id=self.env.admin_id)
        g, _ = self._register('newbie')
        self.assertEqual(g.req(f'studio.{BASE}', 'GET', '/__gw/me')[0], 302, '没进设备前没有身份：跳回主站登录')
        self.admin.req(BASE, 'POST', f"/api/my/devices/{d['id']}/shares", {'username': 'newbie', 'perm': 'read'})
        self.assertEqual(self.env.open_device(g, 'studio')[0], 302)
        st, js, _, _ = g.req(f'studio.{BASE}', 'GET', '/__gw/me')
        self.assertEqual((st, js['username'], js['role'], js['perm'], js['device']), (200, 'newbie', 'guest', 'read', '工作室'))
        self.assertEqual(js['main_origin'], f'http://{BASE}')
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        app_js = open(os.path.join(root, 'web', 'app.js'), encoding='utf-8').read()
        self.assertIn("fetch('/__gw/me'", app_js)
        self.assertIn('class="ghost-btn gw-user"', app_js)
        portal_text = self.env.client().req(BASE, 'GET', '/')[2].decode()
        self.assertIn("get('tab')", portal_text)


if __name__ == '__main__':
    unittest.main()


class TotpRequiredRolesTest(unittest.TestCase):
    """用户 #1662：开发者和管理员必须开二次验证，访客不用（默认配置）。"""

    def setUp(self):
        self.env = GatewayEnv(totp_required_roles=['admin', 'member'])   # 与 gateway/config.py 默认一致
        self.admin = self.env.login_admin()

    def tearDown(self):
        self.env.stop()

    def test_default_config_requires_admin_and_member(self):
        from gateway import config as gwconfig
        self.assertEqual(gwconfig.DEFAULTS['totp_required_roles'], ['admin', 'member'])

    def _mk(self, name, role):
        pw = f'{name}-password-1'
        st, js, _, _ = self.admin.req(BASE, 'POST', '/api/admin/users', {'username': name, 'password': pw, 'role': role})
        self.assertEqual(st, 200, js)
        c = self.env.client()
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': name, 'password': pw})
        self.assertEqual(st, 200, js)
        return c, js

    def test_member_and_admin_must_bind_totp_after_login(self):
        for role in ('member', 'admin'):
            c, js = self._mk(f'u{role}', role)
            self.assertTrue(js['must_totp'], role)
            self.assertEqual(c.req(BASE, 'GET', '/api/my/devices')[0], 403, role)
            st, js, _, _ = c.req(BASE, 'POST', '/auth/totp/setup', {})
            self.assertEqual(st, 200, js)
            st, _, _, _ = c.req(BASE, 'POST', '/auth/totp/confirm', {'code': sec.totp(js['secret'], at=self.env.clock())})
            self.assertEqual(st, 200)
            self.assertEqual(c.req(BASE, 'GET', '/api/my/devices')[0], 200, f'{role} 绑定后可用')
            self.assertEqual(c.req(BASE, 'POST', '/auth/totp/disable', {'password': f'u{role}-password-1'})[0], 400,
                             f'{role} 不能再关闭')
            self.assertTrue(c.req(BASE, 'GET', '/auth/me')[1]['user']['totp_required'])

    def test_guest_not_required(self):
        c = self.env.client()
        st, js, _, _ = c.req(BASE, 'POST', '/auth/register', {'username': 'newbie', 'password': 'guest-password-1'})
        self.assertEqual(st, 200, js)
        self.assertFalse(js['must_totp'])
        self.assertEqual(c.req(BASE, 'GET', '/api/devices')[0], 200)
        self.assertFalse(c.req(BASE, 'GET', '/auth/me')[1]['user']['totp_required'])
        self.assertEqual(c.req(BASE, 'POST', '/auth/totp/setup', {})[0], 400)

    def test_upgrade_guest_to_member_requires_totp_on_next_login(self):
        c = self.env.client()
        c.req(BASE, 'POST', '/auth/register', {'username': 'newbie', 'password': 'guest-password-1'})
        uid = self.env.lt.call(self.env.store.user_by_name, 'newbie')['id']
        self.assertEqual(self.admin.req(BASE, 'POST', f'/api/admin/users/{uid}', {'role': 'member'})[0], 200)
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'newbie', 'password': 'guest-password-1'})
        self.assertEqual((st, js['must_totp']), (200, True))
        self.assertEqual(c.req(BASE, 'POST', '/api/my/devices', {'name': 'newmac'})[0], 403)


class GatewayStopTest(unittest.TestCase):
    """#46 网关收到 SIGTERM 要及时退出：Python 3.12 起 asyncio 的 wait_closed() 会等所有连接结束，
    空闲长连接、设备隧道、SSE 不断就一直等，线上 systemd 等满 90 秒才强杀。"""

    def _spawn(self):
        import json
        import socket
        import subprocess
        import tempfile
        from test_remote_gateway_harness import ROOT
        d = tempfile.mkdtemp(prefix='gw46-')
        s = socket.socket()
        s.bind(('127.0.0.1', 0))
        port = s.getsockname()[1]
        s.close()
        cfg = os.path.join(d, 'gw.json')
        with open(cfg, 'w') as f:
            json.dump({'base_domain': BASE, 'public_scheme': 'http', 'cookie_secure': False,
                       'db_path': os.path.join(d, 'gw.db'), 'listen_port': port}, f)
        env = dict(os.environ, PYTHONPATH=str(ROOT), MASHU_GW_PASSWORD=ADMIN_PW)
        gw = [sys.executable, '-m', 'gateway', '--config', cfg]
        out = subprocess.run(gw + ['init-admin', 'admin', '--password-env'], env=env, check=True,
                             capture_output=True, text=True).stdout
        secret = out.split('手动输入密钥」：')[1].split('\n')[1].replace(' ', '')
        out = subprocess.run(gw + ['device-add', 'studio'], env=env, check=True, capture_output=True, text=True).stdout
        code = out.split('register ')[1].split()[0]
        p = subprocess.Popen(gw + ['serve'], env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        self.addCleanup(lambda: (p.poll() is None and p.kill(), p.wait(), p.stdout.close()))
        self.assertIn('监听', p.stdout.readline())
        return p, port, secret, code

    def _term(self, p):
        import signal
        import subprocess
        import time
        t0 = time.time()
        p.send_signal(signal.SIGTERM)
        try:
            rc = p.wait(15)
        except subprocess.TimeoutExpired:
            rc = None
        return rc, time.time() - t0

    def test_sigterm_without_connections_exits_at_once(self):
        p, _, _, _ = self._spawn()
        rc, took = self._term(p)
        self.assertEqual(rc, 0)
        self.assertLess(took, 2)

    def test_sigterm_with_tunnel_sse_and_idle_connection_exits_within_5s(self):
        import http.client
        from test_remote_gateway_harness import Client, FakeMashu, start_connector

        p, port, secret, code = self._spawn()

        class _Env:                                  # start_connector 只用到 port
            pass
        env = _Env()
        env.port = port
        c = Client(port)
        st, js, _, _ = c.req(BASE, 'POST', '/device/register', {'code': code}, origin=False)
        self.assertEqual(st, 200, js)
        mashu = FakeMashu('studio')
        self.addCleanup(mashu.stop)
        conn, lt, _ = start_connector(env, js['key'], mashu)
        self.addCleanup(lt.stop)
        self.addCleanup(lambda: lt.run(conn.stop(), 5))
        self.assertTrue(lt.run(asyncio.wait_for(conn.connected.wait(), 10)) is True)
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW,
                                                           'totp': sec.totp(secret)})
        self.assertEqual(st, 200, js)
        st, js, _, _ = c.req(BASE, 'POST', '/api/devices/studio/open', {})
        self.assertEqual(st, 200, js)
        c.req(DEV, 'GET', js['url'].split(DEV, 1)[1])
        # 挂一条 SSE（经设备隧道）+ 一条空闲 keep-alive 连接
        r, sse = c.req(DEV, 'GET', '/api/events', raw=True)
        self.assertEqual(r.status, 200)
        self.assertIn(b'data:', r.read1(200))
        idle = http.client.HTTPConnection('127.0.0.1', port, timeout=15)
        idle.request('GET', '/', headers={'Host': BASE})
        idle.getresponse().read()
        rc, took = self._term(p)
        sse.close()
        idle.close()
        self.assertEqual(rc, 0, f'网关没有在 15 秒内退出（{took:.1f}s）')
        self.assertLess(took, 5)

    def test_close_lets_inflight_request_finish_and_caps_slow_ones(self):
        import time
        from test_remote_gateway_harness import LoopThread
        from gateway.httpd import Server, json_response

        class App:
            async def handle(self, req):
                await asyncio.sleep(float(req.query.get('s', '0')))
                return json_response({'ok': True})

            def body_limit(self, req):
                return 1024

        lt = LoopThread()
        self.addCleanup(lt.stop)
        async def scenario(delay):
            srv = await Server(App(), '127.0.0.1', 0).start()
            reader, writer = await asyncio.open_connection('127.0.0.1', srv.port)
            writer.write(f'GET /?s={delay} HTTP/1.1\r\nHost: x\r\n\r\n'.encode())
            await writer.drain()
            await asyncio.sleep(0.1)
            t0 = time.monotonic()
            closer = asyncio.ensure_future(srv.close(grace=1.5))
            data = await asyncio.wait_for(reader.read(), 10)
            await closer
            writer.close()
            return data, time.monotonic() - t0

        # 在途的普通请求（0.5 秒）在收尾时间内正常回完，并告诉客户端不再复用连接
        data, took = lt.run(scenario(0.5))
        self.assertIn(b'200 OK', data)
        self.assertIn(b'Connection: close', data)
        self.assertLess(took, 1.5)
        # 卡住的请求（60 秒）到收尾时间就被强断，close 最多 grace + 1.5 秒
        data, took = lt.run(scenario(60), timeout=15)
        self.assertNotIn(b'200 OK', data)
        self.assertLess(took, 3.5)

    def test_connector_reconnects_after_restart(self):
        from test_remote_gateway_harness import FakeMashu, start_connector
        from gateway.httpd import Server
        env = GatewayEnv()
        self.addCleanup(env.stop)
        mashu = FakeMashu('studio')
        self.addCleanup(mashu.stop)
        d, code = env.add_device('studio')
        key = env.register(code)
        conn, lt, _ = start_connector(env, key, mashu)
        self.addCleanup(lt.stop)
        self.addCleanup(lambda: lt.run(conn.stop(), 5))
        self.assertTrue(env.wait(lambda: env.online(d['id'])))
        env.lt.run(env.srv.close(grace=1, on_close=env.gw.hub.close_all), 5)
        self.assertFalse(env.online(d['id']))
        env.srv = env.lt.run(Server(env.gw, '127.0.0.1', env.port).start())   # 同端口起新进程的等价物
        self.assertTrue(env.wait(lambda: env.online(d['id']), 60))
