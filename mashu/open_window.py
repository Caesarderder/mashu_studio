"""工作台窗口里打开网页和本地文件。

- 本机跑着的网页：浏览器直接嵌 localhost（和工作台不同端口 = 不同来源，读不到令牌；WebSocket 原样可用），这里只做放行检查。
- 外部网址：机主确认过一次才放行，记住来源。服务端从不代取外部内容。
- 本地文件（网页、HLS 这类要按目录取资源的）：每个目录单独起一个只读小服务（独立端口 = 独立来源，路径里带随机票据）。
"""
import collections
import http.client
import ipaddress
import json
import mimetypes
import re
import secrets
import socket
import ssl
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

# 这些本机端口是管理入口（麻薯、网关、将来顶替 Task Workbench 的端口），不在窗口里嵌
MANAGEMENT_PORTS = {8770, 8771, 8780, 18794, *range(9443, 9460)}
SANDBOX = ('allow-scripts allow-same-origin allow-forms allow-popups allow-popups-to-escape-sandbox '
           'allow-downloads allow-modals allow-pointer-lock')
ALLOW = 'autoplay; fullscreen; clipboard-write; gamepad; encrypted-media; picture-in-picture'
SECRET_NAMES = ('studio.json', 'studio.db', 'gateway.db', 'auth.json', '.credentials.json', 'credentials.json')
SECRET_SUFFIXES = ('.db', '.sqlite', '.sqlite3', '.db-wal', '.db-shm', '.pem', '.key', '.p12', '.pfx')
TYPES = {'.m3u8': 'application/vnd.apple.mpegurl', '.ts': 'video/mp2t', '.m4s': 'video/iso.segment', '.js': 'text/javascript',
         '.mjs': 'text/javascript', '.wasm': 'application/wasm', '.json': 'application/json', '.md': 'text/plain'}
MAX_ROOTS = 16


# ---------- 哪些文件能读 ----------

def private(state_home, p):
    """状态目录、密钥和隐藏文件，任何入口都不给。"""
    p, home = Path(p), Path(state_home).resolve()
    if home in p.parents or p == home:
        rest = p.relative_to(home).parts
        if not (rest and rest[0] in ('uploads', 'worktrees') and len(rest) > 1):
            return True
    name = p.name.lower()
    return (name in SECRET_NAMES or name.endswith(SECRET_SUFFIXES) or name.startswith(('.', 'id_rsa', 'id_ed25519'))
            or '.mashu-remote' in p.parts or '.ssh' in p.parts)


def _broad(state_home):
    """太宽的目录：打开里面一个文件时只给这一个文件，不把整个目录交出去。"""
    home = Path.home()
    dirs = [home, home / 'Desktop', home / 'Downloads', home / 'Pictures', home / 'Documents', Path(tempfile.gettempdir()),
            Path('/tmp'), Path(state_home) / 'uploads']
    out = {d.resolve() for d in dirs}
    return out | {d for d in (Path(state_home) / 'uploads').resolve().glob('*') if d.is_dir()}


# ---------- 本地文件服务 ----------

class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, root, only, state_home, ancestors):
        super().__init__(('127.0.0.1', 0), _Handler)
        self.root, self.only, self.state_home, self.ancestors = root, only, state_home, ancestors
        self.ticket = secrets.token_hex(16)

    def handle_error(self, request, client_address):
        pass                                        # 播放器拖进度会掐断连接，不算错误


class _Handler(BaseHTTPRequestHandler):
    protocol_version = 'HTTP/1.1'
    timeout = 120

    def log_message(self, *args):
        pass

    def _fail(self, code=404):
        self.send_response(code)
        self.send_header('Content-Length', '0')
        self.end_headers()

    def _file(self):
        s = self.server
        port = s.server_address[1]
        if (self.headers.get('Host') or '').lower() not in (f'127.0.0.1:{port}', f'localhost:{port}'):
            return None
        parts = unquote(urlsplit(self.path).path).split('/')[1:]
        if not parts or not secrets.compare_digest(parts[0].encode(), s.ticket.encode()):
            return None
        rel = [x for x in parts[1:] if x]
        if any(x.startswith('.') or '\\' in x or '\0' in x for x in rel):
            return None
        p = s.root.joinpath(*rel).resolve()
        if p.is_dir():
            p = (p / 'index.html').resolve()
        if (s.root not in p.parents) or (s.only and p != s.root / s.only) or not p.is_file() or private(s.state_home, p):
            return None
        return p

    def do_HEAD(self):
        self._serve(body=False)

    def do_GET(self):
        self._serve(body=True)

    def _serve(self, body):
        try:
            p = self._file()
            if not p:
                return self._fail()
            st = p.stat()
        except (OSError, ValueError):
            return self._fail()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        if self.headers.get('If-None-Match') == etag:
            self.send_response(304)
            self.send_header('ETag', etag)
            return self.end_headers()
        start, end, part = 0, st.st_size - 1, None
        if self.headers.get('Range') and self.headers.get('If-Range') in (None, etag):
            part = re.fullmatch(r'bytes=(\d*)-(\d*)', self.headers['Range'].strip())
        if part and any(part.groups()):
            lo, hi = part.groups()
            start = int(lo) if lo else max(0, st.st_size - int(hi))
            end = min(int(hi), end) if lo and hi else end
            if start > end:
                self.send_response(416)
                self.send_header('Content-Range', f'bytes */{st.st_size}')
                self.send_header('Content-Length', '0')
                return self.end_headers()
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {start}-{end}/{st.st_size}')
        else:
            self.send_response(200)
        ctype = TYPES.get(p.suffix.lower()) or mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
        if ctype.startswith('text/'):
            ctype += '; charset=utf-8'
        self.send_header('Content-Type', ctype)
        self.send_header('Content-Length', str(end - start + 1))
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('ETag', etag)
        self.send_header('Cache-Control', 'private, no-cache')
        self.send_header('X-Content-Type-Options', 'nosniff')
        self.send_header('Referrer-Policy', 'no-referrer')            # 路径里有票据，别随请求带出去
        self.send_header('Content-Security-Policy', 'frame-ancestors ' + ' '.join(self.server.ancestors))
        if self.headers.get('Origin') in self.server.ancestors:       # 工作台页面里的播放组件用脚本取分片
            self.send_header('Access-Control-Allow-Origin', self.headers['Origin'])
            self.send_header('Vary', 'Origin')
        self.end_headers()
        if not body:
            return
        left = end - start + 1
        try:
            with p.open('rb') as f:
                f.seek(start)
                while left > 0:
                    chunk = f.read(min(1 << 18, left))
                    if not chunk:
                        break
                    self.wfile.write(chunk)
                    left -= len(chunk)
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        if left:
            self.close_connection = True


_ROOTS = collections.OrderedDict()
_LOCK = threading.Lock()


def _serve_root(root, only, state_home, ancestors):
    with _LOCK:
        key = (str(root), only, tuple(ancestors))
        server = _ROOTS.pop(key, None)
        if not server:
            server = _Server(root, only, state_home, ancestors)
            threading.Thread(target=server.serve_forever, daemon=True, name='mashu-window-files').start()
        _ROOTS[key] = server
        while len(_ROOTS) > MAX_ROOTS:
            _, old = _ROOTS.popitem(last=False)
            threading.Thread(target=lambda s=old: (s.shutdown(), s.server_close()), daemon=True).start()
        return server


def close_all():
    with _LOCK:
        while _ROOTS:
            _, server = _ROOTS.popitem()
            server.shutdown()
            server.server_close()


# ---------- 打开 ----------

def _loopback(host):
    if host == 'localhost' or host.endswith('.localhost'):
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        pass
    try:                                                  # 2130706433、0x7f.1 这类写法浏览器也当本机
        return ipaddress.ip_address(socket.inet_aton(host)).is_loopback
    except OSError:
        return False


def _probe(url, ancestors):
    """本机页面通不通、让不让嵌。只看响应头，不跟跳转。"""
    u = urlsplit(url)
    conn = (http.client.HTTPSConnection(u.hostname, u.port, timeout=2, context=ssl._create_unverified_context())
            if u.scheme == 'https' else http.client.HTTPConnection(u.hostname, u.port or 80, timeout=2))
    try:
        conn.request('GET', (u.path or '/') + (f'?{u.query}' if u.query else ''), headers={'Accept': 'text/html,*/*'})
        headers = conn.getresponse().headers
    except (OSError, http.client.HTTPException):
        return dict(reachable=False, embeddable=True, reason='现在连不上，服务起来后点重新加载')
    finally:
        conn.close()
    csp = ' '.join(headers.get_all('Content-Security-Policy') or [])
    rule = re.search(r'frame-ancestors([^;,]*)', csp)
    if rule and not ({'*', *ancestors} & set(rule.group(1).split())):
        return dict(reachable=True, embeddable=False, reason='这个页面设置了只允许特定来源嵌入，只能在新标签打开')
    if not rule and (headers.get('X-Frame-Options') or '').strip().upper() in ('DENY', 'SAMEORIGIN'):
        return dict(reachable=True, embeddable=False, reason='这个页面不允许被嵌入，只能在新标签打开')
    return dict(reachable=True, embeddable=True, reason='')


def _origins_file(state_home):
    return Path(state_home) / 'window-origins.json'


def approved(state_home):
    try:
        data = json.loads(_origins_file(state_home).read_text())
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _open_url(target, *, confirm, port, state_home, ancestors):
    u = urlsplit(target)
    if u.scheme not in ('http', 'https') or not u.hostname:
        raise ValueError('只能打开 http / https 网址、本机端口号或本机文件路径')
    if u.username or u.password:
        raise ValueError('网址里不要带用户名和密码')
    try:
        number = u.port or (443 if u.scheme == 'https' else 80)
    except ValueError:
        raise ValueError('端口号无效')
    host = u.hostname.rstrip('.')
    if host == '0.0.0.0':
        host = '127.0.0.1'
    if _loopback(host):
        if number == port or number in MANAGEMENT_PORTS:
            raise ValueError(f'{number} 是工作台或网关自己的端口，不在窗口里打开')
        url = u._replace(netloc=(f'[{host}]' if ':' in host else host) + f':{number}').geturl()
        return dict(ok=True, kind='local', url=url, sandbox=SANDBOX, allow=ALLOW, **_probe(url, ancestors))
    origin = f'{u.scheme}://{u.netloc.lower()}'
    known = approved(state_home)
    if origin not in known:
        if confirm is not True:
            return dict(ok=False, need_confirm=True, kind='external', origin=origin, url=target,
                        reason=f'这是外部网址 {origin}，确认后才打开')
        known[origin] = int(time.time())
        _origins_file(state_home).write_text(json.dumps(known, ensure_ascii=False, indent=2) + '\n')
    return dict(ok=True, kind='external', url=target, sandbox=SANDBOX, allow=ALLOW, reachable=None, embeddable=True, reason='')


def _open_file(raw, *, state_home, ancestors, viewable):
    p = Path(unquote(urlsplit(raw).path) if raw.startswith('file://') else raw).expanduser()
    if not p.is_absolute():
        raise ValueError('本机文件要写完整路径')
    p = p.resolve()
    if p.is_dir():
        p = (p / 'index.html').resolve()
    if not p.is_file():
        raise ValueError('找不到这个文件')
    if private(state_home, p) or not viewable(p):
        raise ValueError('这个文件不在允许打开的目录里')
    only = p.name if p.parent in _broad(state_home) else ''
    server = _serve_root(p.parent, only, state_home, ancestors)
    suffix, mime = p.suffix.lower(), mimetypes.guess_type(p.name)[0] or ''
    kind = 'hls' if suffix == '.m3u8' else 'video' if mime.startswith(('video/', 'audio/')) else \
        'image' if mime.startswith('image/') else 'page'
    url = f'http://127.0.0.1:{server.server_address[1]}/{server.ticket}/{quote(p.name)}'
    return dict(ok=True, kind=kind, url=url, sandbox=SANDBOX, allow=ALLOW, reachable=True, embeddable=True, reason='')


def open_target(data, *, port, state_home, viewable):
    """data = {target: 网址 | 端口号 | 本机路径, confirm?: 机主确认打开外部网址}。"""
    target = str((data or {}).get('target') or '').strip()
    if not target or len(target) > 4096 or any(ord(c) < 32 for c in target):
        raise ValueError('地址无效')
    ancestors = [f'http://127.0.0.1:{port}', f'http://localhost:{port}']
    if target.isdigit():
        target = f'http://127.0.0.1:{target}/'
    if target.startswith(('/', '~', 'file://')):
        return _open_file(target, state_home=state_home, ancestors=ancestors, viewable=viewable)
    if '://' not in target:
        if re.match(r'(?i)^[a-z][a-z0-9+.-]*:(?!\d)', target):
            raise ValueError('只能打开 http / https 网址、本机端口号或本机文件路径')
        host = re.split(r'[/?#]', target, 1)[0].rsplit(':', 1)[0]
        if host != 'localhost' and not re.fullmatch(r'\[::1\]|([^\s./\\]+\.)+[^\s./\\]+', host):
            raise ValueError('看不出这是网址、端口号还是本机文件路径')
        target = ('http://' if re.match(r'^(localhost|127\.|\[::1\])', target) else 'https://') + target
    return _open_url(target, confirm=data.get('confirm'), port=port, state_home=state_home, ancestors=ancestors)
