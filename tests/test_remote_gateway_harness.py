"""远程网关测试用的公共夹具：假麻薯、后台事件循环线程、带 cookie 的 HTTP 客户端。（本文件不含用例）"""
import asyncio
import http.client
import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from gateway import config as gwconfig  # noqa: E402
from gateway import security as sec  # noqa: E402
from gateway.app import Gateway  # noqa: E402
from gateway.httpd import Server  # noqa: E402
from gateway.store import Store  # noqa: E402

BASE = 'mashu.test'
ADMIN_PW = 'admin-password-123'


class Clock:
    def __init__(self):
        self.t = time.time()

    def __call__(self):
        return self.t

    def advance(self, s):
        self.t += s


class LoopThread:
    """后台线程里跑一个事件循环；call() 把函数丢进循环线程同步执行（sqlite 连接只在一个线程里用）。"""

    def __init__(self):
        self.loop = asyncio.new_event_loop()
        self.thread = threading.Thread(target=self.loop.run_forever, daemon=True)
        self.thread.start()

    def run(self, coro, timeout=30):
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def call(self, fn, *a, **kw):
        async def _c():
            return fn(*a, **kw)
        return self.run(_c())

    def stop(self):
        async def _cancel_all():
            for t in asyncio.all_tasks():
                if t is not asyncio.current_task():
                    t.cancel()
        try:
            self.run(_cancel_all(), 5)
        except Exception:
            pass
        self.loop.call_soon_threadsafe(self.loop.stop)
        self.thread.join(5)
        if not self.thread.is_alive():
            self.loop.close()


class FakeMashu:
    """假麻薯网页服务：和真服务一样只认 Host: 127.0.0.1:<port>。"""

    def __init__(self, name):
        self.name = name
        self.sse_open = 0
        self.requests = []
        outer = self

        class H(BaseHTTPRequestHandler):
            protocol_version = 'HTTP/1.1'

            def log_message(self, *a):
                pass

            def _send(self, code, body, ctype='application/json'):
                self.send_response(code)
                self.send_header('Content-Type', ctype)
                self.send_header('Content-Length', str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _host_ok(self):
                return self.headers.get('Host') == f'127.0.0.1:{outer.port}'

            def do_GET(self):
                outer.requests.append(('GET', self.path, dict(self.headers)))
                if not self._host_ok():
                    return self._send(403, b'{"error":"host"}')
                if self.path == '/':
                    return self._send(200, f'<html>mashu {outer.name} TOKEN</html>'.encode(), 'text/html')
                if self.path.startswith('/api/state'):
                    return self._send(200, json.dumps({'device': outer.name, 'cookie': self.headers.get('Cookie')}).encode())
                if self.path == '/big':
                    return self._send(200, bytes(range(256)) * 4096, 'application/octet-stream')
                if self.path.startswith('/api/events'):
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Connection', 'keep-alive')
                    self.end_headers()
                    outer.sse_open += 1
                    try:
                        for i in range(1000):
                            self.wfile.write(f'data: {{"n": {i}, "device": "{outer.name}"}}\n\n'.encode())
                            self.wfile.flush()
                            time.sleep(0.1)
                    except (BrokenPipeError, ConnectionResetError):
                        pass
                    finally:
                        outer.sse_open -= 1
                    self.close_connection = True
                    return
                return self._send(404, b'{}')

            def do_POST(self):
                n = int(self.headers.get('Content-Length') or 0)
                body = self.rfile.read(n)
                outer.requests.append(('POST', self.path, dict(self.headers)))
                if not self._host_ok():
                    return self._send(403, b'{"error":"host"}')
                return self._send(200, json.dumps({'device': outer.name, 'path': self.path, 'len': len(body),
                                                   'sha': __import__('hashlib').sha256(body).hexdigest()}).encode())

        self.httpd = ThreadingHTTPServer(('127.0.0.1', 0), H)
        self.httpd.daemon_threads = True
        self.port = self.httpd.server_address[1]
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)
        self.thread.start()

    def stop(self):
        self.httpd.shutdown()
        self.httpd.server_close()


class Client:
    """对某个 Host 发请求的小客户端，自己管 cookie（按 Host 隔离，和浏览器一样 host-only）。"""

    def __init__(self, port, jar=None):
        self.port = port
        self.jar = jar if jar is not None else {}

    def req(self, host, method, path, body=None, headers=None, origin=True, raw=False):
        conn = http.client.HTTPConnection('127.0.0.1', self.port, timeout=15)
        h = {'Host': host}
        cookies = self.jar.get(host, {})
        if cookies:
            h['Cookie'] = '; '.join(f'{k}={v}' for k, v in cookies.items())
        if body is not None and not isinstance(body, (bytes, bytearray)):
            body = json.dumps(body).encode()
            h['Content-Type'] = 'application/json'
        if origin and method not in ('GET', 'HEAD'):
            h['Origin'] = f'http://{host}'
        h.update(headers or {})
        conn.request(method, path, body=body, headers=h)
        r = conn.getresponse()
        for k, v in r.getheaders():
            if k.lower() == 'set-cookie':
                name, _, rest = v.partition('=')
                val = rest.split(';')[0]
                if 'Max-Age=0' in v:
                    self.jar.setdefault(host, {}).pop(name, None)
                else:
                    self.jar.setdefault(host, {})[name] = val
        if raw:
            return r, conn
        data = r.read()
        conn.close()
        try:
            js = json.loads(data)
        except ValueError:
            js = None
        return r.status, js, data, r


class GatewayEnv:
    """网关（内存库 + 假时钟）跑在后台循环里。"""

    def __init__(self, **cfg):
        self.clock = Clock()
        self.lt = LoopThread()
        opts = dict(base_domain=BASE, public_scheme='http', cookie_secure=False, db_path=':memory:', listen_port=0,
                    device_timeout=6, totp_required_roles=['admin'])   # 既有用例按旧默认；新默认（含开发者）见 TotpRequiredRolesTest
        opts.update(cfg)
        self.cfg = gwconfig.load(None, **opts)

        async def _start():
            self.gw = Gateway(self.cfg, store=Store(':memory:', clock=self.clock), clock=self.clock)
            self.srv = await Server(self.gw, '127.0.0.1', 0).start()
        self.lt.run(_start())
        self.port = self.srv.port
        self.store = self.gw.store
        self.admin_secret = sec.new_totp_secret()
        u = self.lt.call(self.store.create_user, 'admin', ADMIN_PW, 'admin')
        self.lt.call(self.store.totp_force, u['id'], self.admin_secret)
        self.admin_id = u['id']

    def client(self):
        return Client(self.port)

    def totp_now(self, secret=None, offset=0):
        return sec.totp(secret or self.admin_secret, at=self.clock() + offset)

    def login_admin(self, c=None):
        c = c or self.client()
        st, js, _, _ = c.req(BASE, 'POST', '/auth/login', {'username': 'admin', 'password': ADMIN_PW,
                                                            'totp': self.totp_now()})
        assert st == 200, js
        # 同一个码不能复用：把时钟推进一格，后续登录用新码
        self.clock.advance(31)
        return c

    def add_device(self, name, owner=None):
        d = self.lt.call(self.store.create_device, name, '', owner_id=owner or self.admin_id)
        code = self.lt.call(self.store.new_device_code, d['id'])
        return d, code

    def register(self, code):
        c = self.client()
        st, js, _, _ = c.req(BASE, 'POST', '/device/register', {'code': code}, origin=False)
        assert st == 200, js
        return js['key']

    def online(self, did):
        return self.lt.call(self.gw.hub.online, did)

    def wait(self, pred, timeout=10, step=0.05):
        end = time.time() + timeout
        while time.time() < end:
            if pred():
                return True
            time.sleep(step)
        return False

    def open_device(self, c, name):
        st, js, _, _ = c.req(BASE, 'POST', f'/api/devices/{name}/open', {})
        if st != 200:
            return st, js
        url = js['url']
        path = url.split(f'{name}.{BASE}', 1)[1]
        st2, js2, body, r = c.req(f'{name}.{BASE}', 'GET', path)
        if st2 == 200 and b"location.replace('/')" in body:
            st2 = 302          # 进入页 = 设 cookie 后同源跳转，按「跳转成功」算
        return st2, r

    def stop(self):
        try:
            self.lt.run(self.srv.close(), 5)
        except Exception:
            pass
        self.lt.stop()


def start_connector(env, key, mashu, lt=None, **kw):
    from connector.client import Connector
    lt = lt or LoopThread()
    # 网关按 Host 分流：测试里连 127.0.0.1:port，Host 头改成主站域名
    c = Connector(f'http://127.0.0.1:{env.port}', key, target=f'127.0.0.1:{mashu.port}', log=lambda *a: None,
                  host_header=BASE, **kw)
    fut = asyncio.run_coroutine_threadsafe(c.run_forever(), lt.loop)
    return c, lt, fut
