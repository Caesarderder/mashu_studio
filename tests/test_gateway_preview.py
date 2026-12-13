"""#74 真签名隧道 + 独立的本机 HTTP 服务，所有账号、密钥、登记仅在临时目录。"""
import asyncio
import io
import json
import os
import re
import socket
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_remote_gateway_harness import GatewayEnv
from connector import cli, mailbox
from connector.client import Connector
from gateway import config
from gateway.httpd import Response, Server, json_response

ENTRY = '/builda-dev-shell.html?gameId=local-game&v=2'


class Local:
    def __init__(self):
        self.requests = []
        self.chat = ''
        self.closed = asyncio.Event()

    def body_limit(self, req):
        return 0

    async def handle(self, req):
        self.requests.append(req)
        if self.chat:
            if req.path == '/api/state':
                return json_response({'projects': []})
            return Response(200, self.chat, ctype='text/html; charset=utf-8')
        if req.path == '/redirect':
            return Response(302, headers=[('Location', 'http://127.0.0.1:8770/')])
        if req.path == '/stream':
            async def data():
                try:
                    yield b'x'
                    await asyncio.Event().wait()
                finally:
                    self.closed.set()
            return Response(200, data())
        if req.path == '/big':
            return Response(200, bytes(range(256)) * 4096, ctype='image/png')
        if req.h.get('range') == 'bytes=1-2':
            return Response(206, b'bc', [('Content-Range', 'bytes 1-2/4')], 'audio/mpeg')
        return Response(200, req.target, [('Set-Cookie', '__Host-mg_s=fake'), ('X-Accel-Redirect', '/'),
                                         ('Access-Control-Allow-Origin', '*')], 'text/html')


class Fixture(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.tmp.cleanup)
        env = cls.env = GatewayEnv(route_by='port', public_port=9443, device_port_base=9444,
                                   public_scheme='https', cookie_secure=True, base_domain='127.0.0.1',
                                   preview_enabled=True)
        cls.addClassCleanup(env.stop)
        cls.call = env.lt.call
        cls.main = '127.0.0.1:9443'
        cls.local, cls.device = Local(), Local()
        cls.upstream = env.lt.run(Server(cls.local, port=0).start())
        cls.management = env.lt.run(Server(cls.device, port=0).start())
        for server in (cls.upstream, cls.management):
            cls.addClassCleanup(env.lt.run, server.close())
        cls.setup_browser()
        cls.connectors = {}
        cls.administrator = cls.login(env.admin_id)
        cls.add_device('alpha')

    @classmethod
    def setup_browser(cls):
        pass

    @classmethod
    def login(cls, uid):
        client = cls.env.client()
        client.jar[cls.main] = {'__Host-mg_s': cls.call(cls.env.store.create_session, uid, 86400)}
        return client

    @classmethod
    def add_device(cls, name):
        env = cls.env
        dev, code = env.add_device(name)
        home = Path(cls.tmp.name) / name
        pub = mailbox.public_hex(mailbox.load_or_create_key(home))
        _, key = cls.call(env.store.redeem_device_code, code, pub)
        async def start():
            c = Connector(f'http://127.0.0.1:{env.port}', key, target=f'127.0.0.1:{cls.management.port}',
                          host_header=cls.main, log=lambda _: None, mail_home=home, device=name,
                          gateway_origin=env.cfg.main_origin, ingest_cmd=[])
            ready = asyncio.Event()
            ctrl = c._ctrl
            def on_ctrl(ws, m):
                ctrl(ws, m)
                if m.get('op') == 'hello':
                    ready.set()
            c._ctrl = on_ctrl
            task = asyncio.create_task(c.connect_once())
            await asyncio.wait_for(ready.wait(), 5)
            return c, task
        c, task = env.lt.run(start())
        cls.connectors[name] = c
        async def close():
            await c.stop()
            await asyncio.gather(task, return_exceptions=True)
        cls.addClassCleanup(env.lt.run, close())
        return dev

    def register(self, name='alpha', port=None, **kw):
        return self.connectors[name].previews.change('register', name='测试', entry=ENTRY,
                                                     project='demo', session='1', port=port or self.upstream.port, **kw)

    def post(self, path, body, client=None, **headers):
        headers.setdefault('Origin', self.env.cfg.main_origin)
        return (client or self.administrator).req(self.main, 'POST', path, body, headers)

    def issue(self, pid, name='alpha', mode='iframe', **kw):
        return self.post(f'/api/devices/{name}/preview', {'id': pid, 'mode': mode}, **kw)

    def exchange(self, ticket, mode='iframe', **kw):
        return self.post('/__preview/start', urlencode({'ticket': ticket}).encode(),
                         **{'Sec-Fetch-Dest': mode, 'Sec-Fetch-Mode': 'navigate'}, **kw)

    def launch(self, pid, name='alpha', mode='iframe'):
        status, js, _, _ = self.issue(pid, name, mode)
        self.assertEqual(status, 200, js)
        status, _, body, r = self.exchange(js['ticket'], mode)
        self.assertEqual(status, 200)
        self.assertNotIn(js['ticket'].encode(), body)
        self.assertIn("frame-ancestors " + ("'self'" if mode == 'iframe' else "'none'"), r.getheader('Content-Security-Policy'))
        return re.search(rb"const session = '([\w-]+)'", body)[1].decode()

    def read(self, token, path=ENTRY, method='GET', **kw):
        return self.post('/__preview/read', {'path': path, 'method': method},
                         **{'X-Preview-Session': token}, **kw)


class PreviewTest(Fixture):
    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.beta = cls.add_device('beta')

    def test_owner_and_single_use(self):
        pid = self.register('beta')
        user = self.call(self.env.store.create_user, 'friend', 'dummy', 'member')
        friend = self.login(user['id'])
        self.call(self.env.store.set_grant, user['id'], self.beta['id'], 'control')
        self.assertEqual(self.issue(pid, 'beta', client=friend)[0], 403)
        self.assertEqual(self.issue(pid, 'beta', client=self.env.client())[0], 401)
        self.assertEqual(self.issue(pid, 'beta', Origin='null')[0], 403)
        self.assertEqual(self.issue(pid, 'alpha')[0], 410)
        ticket = self.issue(pid, 'beta')[1]['ticket']
        self.assertEqual(self.exchange(ticket, 'document')[0], 403)
        self.assertEqual(self.exchange(ticket, client=self.login(self.env.admin_id))[0], 403)
        self.assertEqual(self.exchange(ticket)[0], 200)
        self.assertEqual(self.exchange(ticket)[0], 410)
        token = self.launch(pid, 'beta', 'document')
        self.assertEqual(self.read(token, client=friend)[0], 403)
        self.assertEqual(self.read(token)[0], 200)

    def test_resource_boundary(self):
        token = self.launch(self.register())
        status, _, data, r = self.read(token, Authorization='fake', **{'X-Forwarded-For': 'fake'})
        self.assertEqual((status, data), (200, ENTRY.encode()))
        h = self.local.requests[-1].h
        self.assertEqual(h['host'], f'127.0.0.1:{self.upstream.port}')
        self.assertFalse(set(h) & {'cookie', 'authorization', 'origin', 'x-preview-session', 'x-forwarded-for'})
        self.assertEqual(r.getheader('Content-Type'), 'application/octet-stream')
        self.assertEqual(r.getheader('X-Preview-Type'), 'text/html')
        for k in ('Set-Cookie', 'X-Accel-Redirect', 'Access-Control-Allow-Origin'):
            self.assertIsNone(r.getheader(k))
        self.assertEqual(self.read(token, '/redirect')[0], 502)
        self.assertEqual(self.read(token, '/big')[2], bytes(range(256)) * 4096)
        status, _, data, r = self.read(token, '/sound', Range='bytes=1-2')
        self.assertEqual((status, data, r.getheader('Content-Range')), (206, b'bc', 'bytes 1-2/4'))
        for bad in ('http://example.org', '//host/', '/\\host', '/bad\r\nHost:x'):
            self.assertEqual(self.read(token, bad)[0], 400)
        self.assertEqual(self.read(token, method='POST')[0], 400)
        self.assertEqual(self.administrator.req(self.main, 'GET', '/__preview/read')[0], 405)
        # 连接器初次拉邮箱设备列表会读取管理页，试玩资源不能混进去。
        self.assertTrue(all(q.path in ('/', '/api/state') and q.h.get('x-mashu-gateway') == '1'
                            for q in self.device.requests))

    def test_rotation_revocation_and_stream(self):
        reg = self.connectors['alpha'].previews
        pid = self.register()
        token = self.launch(pid)
        reg.change('update', pid=pid, port=self.upstream.port)
        self.assertEqual(self.read(token)[0], 410)
        token = self.launch(pid)
        r, conn = self.administrator.req(self.main, 'POST', '/__preview/read', {'path':'/stream', 'method':'GET'},
                                         {'Origin': self.env.cfg.main_origin, 'X-Preview-Session': token}, raw=True)
        self.addCleanup(conn.close)
        self.assertEqual(r.read(1), b'x')
        reg.change('revoke', pid=pid)
        self.assertTrue(self.env.lt.run(self.local.closed.wait(), 3))
        self.assertEqual(self.read(token)[0], 410)
        self.assertEqual(self.issue(pid)[0], 410)

    def test_expiry_and_logout(self):
        pid = self.register(ttl=120)
        ticket = self.issue(pid)[1]['ticket']
        token = self.launch(pid)
        self.env.clock.advance(31)
        self.assertEqual(self.exchange(ticket)[0], 410)
        self.env.clock.advance(90)
        self.assertEqual(self.read(token)[0], 410)
        self.assertEqual(self.issue(pid)[0], 410)
        token = self.launch(self.register())
        self.post('/auth/logout', {})
        self.assertEqual(self.read(token)[0], 401)
        type(self).administrator = self.login(self.env.admin_id)

    def test_status_reports_fixed_remaining_lifetime(self):
        def status(token):
            return self.post('/__preview/read', {'op': 'status'}, **{'X-Preview-Session': token})[:2]

        pid = self.register(ttl=600)
        short, long = self.launch(pid), self.launch(self.register(), mode='document')
        expires = self.connectors['alpha'].previews.get(pid)['expires']
        before = self.env.clock()
        try:
            self.assertEqual(status(short)[1]['remaining_ms'], int((expires - before) * 1000))
            self.assertEqual(status(long)[1]['remaining_ms'], 1800000)
            self.env.clock.advance(100)
            self.assertEqual(status(long)[1]['remaining_ms'], 1700000)
            self.env.clock.advance(1700)
            self.assertEqual(status(long)[0], 410)
        finally:
            self.env.clock.t = before

    def test_registration_and_config(self):
        self.assertFalse(config.load().preview_enabled)
        with self.assertRaises(ValueError):
            config.load(preview_enabled=True)
        for port in [22, 8770, self.management.port, 9443, 65536]:
            with self.assertRaises(ValueError):
                self.register(port=port)

    def test_offline_stopped_and_legacy(self):
        with socket.socket() as unused:
            unused.bind(('127.0.0.1', 0))
            pid = self.register(port=unused.getsockname()[1])
            self.assertEqual(self.read(self.launch(pid))[0], 502)
        dev, _ = self.env.add_device('offline')
        self.assertEqual(self.issue(pid, dev['name'])[0], 503)
        tunnel = self.call(self.env.gw.hub.get, self.beta['id'])
        with patch.dict(tunnel.hello, caps=['mail1']):
            self.assertEqual(self.issue(pid, 'beta')[0], 403)

    def test_cli_and_audit(self):
        def run(*args):
            result = io.StringIO()
            with redirect_stdout(result):
                cli.main(['preview', *args, '--json'])
            return json.loads(result.getvalue())

        c = self.connectors['alpha']
        dev = dict(device='alpha', key=c.key, target=f'127.0.0.1:{self.management.port}')
        with patch.dict(os.environ, MASHU_REMOTE_HOME=str(c.mail_home)), patch.object(cli, 'load_device', return_value=dev):
            card = run('register', '--name', '静态页面', '--project', 'demo', '--session', 's1',
                       '--port', '5240', '--entry', ENTRY)
            pid = card['id']
            self.assertIn(f'mashu-preview:alpha/{pid}', card['markdown'])
            self.assertEqual(run('update', pid, '--port', str(self.upstream.port))['markdown'], card['markdown'])
            self.assertEqual(self.read(self.launch(pid))[0], 200)
            run('revoke', pid)
            self.assertIsNone(c.previews.get(pid))
            db = c.previews.db()
            self.addCleanup(db.close)
            actions = db.execute('SELECT action FROM preview_audit WHERE id=? ORDER BY rowid', (pid,))
            self.assertEqual([r[0] for r in actions], ['register', 'update', 'revoke'])
            self.assertEqual(self.call(self.env.store.one, 'SELECT detail FROM audit WHERE action=? ORDER BY id DESC',
                                       ('preview_start',))['detail'], pid + ' iframe')
