"""#85 网关授权、确认及设备会话回归。只使用合成账号和内存数据库。"""
import asyncio
import contextlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from urllib.parse import urlsplit

from gateway import config, security as sec
from gateway.app import Gateway
from gateway.httpd import HTTPError, Request
from gateway.store import SCHEMA, Store, StoreError

PASSWORD = 'fake-only'
ADMIN = 'operator'
SECRET = 'JBSWY3DPEHPK3PXP'


class MigrationTest(unittest.TestCase):
    def test_legacy_upgrade_and_stable_identity(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / 'old.db'
            with contextlib.closing(sqlite3.connect(path, isolation_level=None)) as old:
                old.executescript(SCHEMA)
                old.execute("INSERT INTO users(id,username,pw_hash,role,created) VALUES(1,'admin','fake','admin',0)")
            first = Store(path, clock=lambda: 100)
            self.addCleanup(first.conn.close)
            self.assertIsNone(first.superadmin_id())
            user = first.user(1)
            token = first.create_session(1, 600)
            proof, identity = first.deployment_proof(user, sec.token_hash(token))
            second = Store(path, clock=lambda: 100)
            self.addCleanup(second.conn.close)
            self.assertEqual(second.bind_superadmin(identity, proof, 600), 'admin')
            self.assertTrue(first.is_superadmin(user))
            self.assertIsNone(first.session(token, 600))
            with self.assertRaises(StoreError):
                second.bind_superadmin(identity, proof, 600)
            with self.assertRaises(sqlite3.IntegrityError):
                first.x('DELETE FROM users WHERE id=1')
            second.revoke_superadmin(identity)
            other = first.create_user('second', PASSWORD, 'admin')
            proof, old_id = second.deployment_proof(other, sec.token_hash(second.create_session(other['id'], 600)))
            first.delete_user(other['id'])
            rebuilt = second.create_user('second', PASSWORD, 'admin')
            self.assertEqual(other['id'], rebuilt['id'])
            self.assertFalse(first.is_superadmin(rebuilt))
            with self.assertRaises(StoreError):
                first.bind_superadmin(old_id, proof, 600)


class FakeTunnel:
    def __init__(self):
        self.hello = {}
        self.closed = asyncio.Event()
        self.sent = []
        self.streaming = False

    async def request(self, method, target, headers, body):
        self.sent.append((method, target))
        if not self.streaming:
            return 200, [], b'{}'

        async def stream():
            yield b'first'
            yield b'data after revoke'

        return 200, [], stream()

    async def close(self):
        self.closed.set()


class SuperadminTest(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        cls.seed = Store(':memory:')
        cls.addClassCleanup(cls.seed.conn.close)
        cls.users = {name: cls.seed.create_user(name, PASSWORD, role)['id'] for name, role in (
            (ADMIN, 'admin'), ('ordinary', 'admin'), ('owner-a', 'member'), ('owner-b', 'member'),
            ('recipient', 'member'), ('visitor', 'guest'))}
        cls.a = cls.seed.create_device('alpha', '测试设备 A', cls.users['owner-a'])['id']
        cls.b = cls.seed.create_device('beta', '测试设备 B', cls.users['owner-b'])['id']
        cls.disabled = cls.seed.create_device('sleeping', '已停用设备', cls.users['owner-b'])['id']
        cls.seed.update_device(cls.disabled, disabled=True)

    async def asyncSetUp(self):
        self.now = 1_800_000_000
        clock = lambda: self.now
        self.db = Store(':memory:', clock=clock)
        self.addCleanup(self.db.conn.close)
        self.seed.conn.backup(self.db.conn)
        cfg = config.load(base_domain='gateway.test', totp_required_roles=['unused'])
        self.g = Gateway(cfg, store=self.db, clock=clock)
        self.db.totp_force(self.users[ADMIN], SECRET)
        response = await self.main('/auth/login', method='POST', data={'username': ADMIN, 'password': PASSWORD,
                                                                      'totp': self.code()})
        self.assertEqual(response.status, 200)
        self.now += 30
        original = response.header('set-cookie').split('=', 1)[1].split(';')[0]
        proof = await self.main('/api/superadmin/deployment-proof', original, 'POST',
                                {'password': PASSWORD, 'totp': self.code()})
        self.assertEqual(proof.status, 200)
        self.identity = self.data(proof)['identity']
        self.db.bind_superadmin(self.identity, self.data(proof)['proof'], self.g.idle)
        self.super = self.session(ADMIN)
        self.ordinary = self.session('ordinary')
        self.now += 30

    def code(self):
        return sec.totp(SECRET, at=self.now)

    def session(self, name):
        return self.db.create_session(self.users[name], 3600)

    @staticmethod
    def data(response):
        return json.loads(response.body)

    async def request(self, host, path, method, data, cookie, phase=None):
        headers = [('Host', host), ('Origin', 'https://' + host)]
        if cookie:
            headers.append(('Cookie', cookie))
        if phase:
            headers.append(('X-Mashu-Confirmation', phase))
        req = Request(method, path, 'HTTP/1.1', headers, '127.0.0.1')
        if data is not None:
            req.body = json.dumps(data).encode()
        return await self.g.handle(req)

    async def main(self, path, token=None, method='GET', data=None, phase=None):
        cookie = self.g.cookie_name('main') + '=' + token if token else None
        return await self.request(self.g.cfg.base_domain, path, method, data, cookie, phase)

    async def device(self, name, path, token=None, method='GET', data=None):
        d = self.db.device_by_name(name)
        cookie = self.g.cookie_name('device', d) + '=' + token if token else None
        return await self.request(name + '.' + self.g.cfg.base_domain, path, method, data, cookie)

    async def prepare(self, path, changes, method='POST', token=None):
        result = await self.main(path, token or self.super, method, changes, 'prepare')
        self.assertEqual(result.status, 200, result.body)
        return self.data(result)

    async def apply(self, path, changes, prep, method='POST', token=None, password=PASSWORD):
        return await self.main(path, token or self.super, method,
                               dict(changes=changes, confirmation=prep['confirmation'], password=password,
                                    totp=self.code()), 'apply')

    async def manage(self, path, changes, method='POST', expected=200):
        prep = await self.prepare(path, changes, method)
        result = await self.apply(path, changes, prep, method)
        self.assertEqual(result.status, expected, result.body)
        self.now += 30
        return self.data(result)

    async def ticket(self, name, token):
        response = await self.main('/api/devices/' + name + '/open', token, 'POST', {})
        self.assertEqual(response.status, 200, response.body)
        target = urlsplit(self.data(response)['url'])
        return target.path + '?' + target.query

    async def enter(self, name, token):
        response = await self.device(name, await self.ticket(name, token))
        self.assertEqual(response.status, 200)
        return response.header('set-cookie').split('=', 1)[1].split(';')[0]

    async def test_access_is_browser_only_and_protected(self):
        found = self.data(await self.main('/api/devices', self.super))['devices']
        self.assertEqual({d['name'] for d in found}, {'alpha', 'beta', 'sleeping'})
        self.assertTrue(all(d['access_source'] == 'superadmin' and not d['mine'] for d in found))
        self.assertFalse(self.db.grants(self.users[ADMIN]))
        self.assertIsNone(self.db.device_perm(self.db.user(self.users[ADMIN]), self.db.device(self.a), browser=False))
        self.assertEqual(self.data(await self.main('/auth/me', self.super))['user']['role'], 'superadmin')
        self.assertEqual((await self.main('/api/devices/alpha/open', self.ordinary, 'POST', {})).status, 403)
        self.assertEqual((await self.main('/api/devices/sleeping/open', self.super, 'POST', {})).status, 403)
        base = f'/api/admin/users/{self.users[ADMIN]}'
        for method, path, data in (
            ('POST', base, {'password': 'bad'}), ('POST', base, {'reset_totp': True}),
            ('DELETE', base, {}), ('POST', base + '/kick', {})):
            self.assertEqual((await self.main(path, self.ordinary, method, data)).status, 403)
        self.assertEqual((await self.main('/api/admin/users', self.ordinary, 'POST',
                          {'username': 'fake-super', 'role': 'superadmin', 'password': PASSWORD})).status, 400)
        self.assertEqual((await self.main(f'/api/my/devices/{self.a}/transfer', self.ordinary, 'POST',
                                         {'username': 'owner-b'})).status, 403)
        self.assertEqual((await self.main(f'/api/my/devices/{self.a}', self.ordinary, 'POST', {'disabled': True})).status, 200)
        await self.manage(f'/api/my/devices/{self.a}', {'disabled': False})
        tunnel = FakeTunnel()
        self.g.hub.tunnels[self.a] = tunnel
        dev_cookie = await self.enter('alpha', self.super)
        self.assertEqual((await self.device('alpha', '/api/send', dev_cookie, 'POST', {})).status, 200)
        self.assertEqual((await self.device('alpha', '/api/reset/details', dev_cookie)).status, 403)
        self.assertEqual((await self.device('alpha', '/api/reset/remote', dev_cookie, 'POST', {})).status, 403)
        self.g.cfg.preview_enabled = True
        self.assertEqual((await self.main('/api/devices/alpha/preview', self.super, 'POST', {})).status, 403)
        tunnel.streaming = True
        response = await self.device('alpha', '/api/events', dev_cookie)
        self.assertEqual(await anext(response.body), b'first')
        self.db.revoke_superadmin(self.identity)
        with self.assertRaises(HTTPError):
            await anext(response.body)
        await response.body.aclose()
        self.assertEqual((await self.main('/api/devices', self.super)).status, 401)

    async def test_confirm_cancel_expire_conflict_and_replay(self):
        route = f'/api/my/devices/{self.a}'
        changes = {'label': '已确认的名字'}
        self.assertEqual((await self.main(route, self.super, 'POST', changes)).status, 428)
        prep = await self.prepare(route, changes)
        self.assertEqual((await self.main(route, self.super, 'POST', {'confirmation': prep['confirmation']},
                                          'cancel')).status, 200)
        self.assertEqual((await self.apply(route, changes, prep)).status, 409)
        prep = await self.prepare(route, changes)
        self.now += 121
        self.assertEqual((await self.apply(route, changes, prep)).status, 409)
        prep = await self.prepare(route, changes)
        someone_else = self.session(ADMIN)
        self.assertEqual((await self.apply(route, changes, prep, token=someone_else)).status, 409)
        self.assertEqual((await self.apply(route, {'label': '替换参数'}, prep)).status, 409)
        prep = await self.prepare(route, changes)
        self.db.update_device(self.a, label='并发修改')
        self.db.update_device(self.a, label='测试设备 A')
        self.assertEqual((await self.apply(route, changes, prep)).status, 409)
        prep = await self.prepare(route, changes)
        self.assertEqual((await self.apply(route, changes, prep, password='incorrect')).status, 403)
        prep = await self.prepare(route, changes)
        answers = await asyncio.gather(self.apply(route, changes, prep), self.apply(route, changes, prep))
        self.assertEqual(sorted(r.status for r in answers), [200, 409])
        self.assertEqual(self.db.device(self.a)['label'], changes['label'])
        rows = json.dumps(self.db.audit_log(), ensure_ascii=False)
        for hidden in (PASSWORD, SECRET, self.code(), prep['confirmation'], 'incorrect'):
            self.assertNotIn(hidden, rows)
        self.assertIn('取消', rows)
        self.assertIn('对象或参数已变更', rows)

    async def test_shares_transfer_unlink_and_link_lifetime(self):
        route = f'/api/my/devices/{self.a}'
        alt = f'/api/my/devices/{self.b}'
        read = {'username': 'recipient', 'perm': 'read'}
        await self.manage(route + '/shares', {**read, 'perm': 'control'})
        receiver = self.session('recipient')
        existing = await self.enter('alpha', receiver)
        stale = await self.ticket('alpha', receiver)
        await self.manage(route + '/shares', read)
        self.assertEqual((await self.device('alpha', '/api/send', existing, 'POST', {})).status, 401)
        self.assertEqual((await self.device('alpha', stale)).status, 403)
        device = await self.enter('alpha', receiver)
        self.assertEqual((await self.device('alpha', '/api/send', device, 'POST', {})).status, 403)
        await self.manage(route + '/shares/delete', {'user_id': self.users['recipient']})
        self.assertIsNone(self.db.device_perm(self.db.user(self.users['recipient']), self.db.device(self.a)))
        await self.manage(route + '/shares', {'username': 'ordinary', 'perm': 'control'})
        await self.manage(route + '/shares', {'username': 'visitor', 'perm': 'read'})
        created = await self.manage('/api/my/guest-links', {'devices': [self.a], 'perm': 'read', 'ttl_hours': 1})
        link_id = created['link']['id']
        token = urlsplit(created['url']).path.split('/')[-1]
        guest = self.db.redeem_guest_link(token, 'temp-guest', PASSWORD)
        self.assertEqual(self.db.device_perm(guest, self.db.device(self.a)), 'read')
        await self.manage(alt + '/shares', {'username': 'temp-guest', 'perm': 'control'}, expected=400)
        await self.manage(alt + '/shares', {'username': 'temp-guest', 'perm': 'read'})
        self.assertEqual(self.db.device_perm(guest, self.db.device(self.b)), 'read')
        self.assertEqual((await self.main(f"/api/admin/users/{guest['id']}", self.ordinary, 'POST',
                                         {'role': 'member'})).status, 400)
        binding = self.db.new_device_code(self.a)
        _, old_key = self.db.redeem_device_code(binding)
        old_code = self.db.new_device_code(self.a)
        before = await self.ticket('alpha', self.session('owner-a'))
        old_tunnel = FakeTunnel()
        old_tunnel.device = self.db.device(self.a)
        old_tunnel.verified = True
        self.g.hub.tunnels[self.a] = old_tunnel
        await self.manage(route + '/transfer', {'username': 'owner-b', 'keep_shares': True})
        self.assertTrue(old_tunnel.closed.is_set())
        self.assertIsNone(self.g._current_tunnel_device(old_tunnel))
        self.assertEqual(self.db.device(self.a)['owner_id'], self.users['owner-b'])
        self.assertIsNone(self.db.device_by_key(old_key))
        with self.assertRaises(StoreError):
            self.db.redeem_device_code(old_code)
        self.assertEqual((await self.device('alpha', before)).status, 403)
        self.assertTrue(self.db.guest_link(link_id)['revoked'])
        self.assertIsNone(self.db.device_perm(guest, self.db.device(self.b)))
        self.assertEqual(self.db.device_perm(self.db.user(self.users['ordinary']), self.db.device(self.a)), 'control')
        await self.manage(route + '/transfer', {'username': 'owner-a'})
        self.assertFalse(self.db.shares(self.a))
        new_code = (await self.manage(route + '/code', {}))['code']
        _, new_key = self.db.redeem_device_code(new_code)
        await self.manage(route + '/unlink', {})
        self.assertEqual(self.db.device(self.a)['owner_id'], self.users['owner-a'])
        self.assertIsNone(self.db.device_by_key(new_key))
        await self.manage(route, {}, method='DELETE')
        self.assertIsNone(self.db.device(self.a))

    async def test_account_roles_credentials_and_sessions(self):
        new = (await self.manage('/api/admin/users',
                                 {'username': 'extra', 'password': 'fake-initial', 'role': 'member'}))['user']
        route = f"/api/admin/users/{new['id']}"
        session = self.db.create_session(new['id'], 300)
        await self.manage(route, {'role': 'admin', 'password': 'fake-changed', 'note': '维护人员'})
        self.assertIsNone(self.db.session(session, self.g.idle))
        row = self.db.user(new['id'])
        self.assertEqual((row['role'], row['note']), ('admin', '维护人员'))
        self.assertTrue(sec.verify_password('fake-changed', row['pw_hash']))
        session = self.db.create_session(new['id'], 300)
        await self.manage(route + '/kick', {})
        self.assertIsNone(self.db.session(session, self.g.idle))
        await self.manage(route, {'disabled': True})
        self.assertFalse(self.db.user_active(self.db.user(new['id'])))
        await self.manage(route, {'disabled': False})
        self.assertTrue(self.db.user_active(self.db.user(new['id'])))
        await self.manage(route, {}, method='DELETE')
        self.assertIsNone(self.db.user(new['id']))
        await self.manage('/auth/password', {'new': 'fake-own-password'})
        self.assertTrue(sec.verify_password('fake-own-password', self.db.user(self.users[ADMIN])['pw_hash']))
        audit = json.dumps(self.db.audit_log())
        self.assertNotIn('fake-initial', audit)
        self.assertNotIn('fake-changed', audit)
        self.assertNotIn('fake-own-password', audit)

    async def test_bound_account_needs_password_before_enrolling_totp(self):
        self.db.revoke_superadmin(self.identity)
        proof = await self.main('/api/superadmin/deployment-proof', self.ordinary, 'POST', {'password': PASSWORD})
        identity = self.data(proof)['identity']
        self.db.bind_superadmin(identity, self.data(proof)['proof'], self.g.idle)
        self.super = self.session('ordinary')
        route = '/auth/totp/setup'
        self.assertEqual((await self.main(route, self.super, 'POST', {})).status, 428)
        allowed = await self.manage(route, {})
        enabled = await self.main('/auth/totp/confirm', self.super, 'POST',
                                  {'code': sec.totp(allowed['secret'], at=self.now)})
        self.assertEqual(enabled.status, 200)
        self.assertTrue(self.db.user(self.users['ordinary'])['totp_enabled'])
        self.assertNotIn(allowed['secret'], json.dumps(self.db.audit_log()))
