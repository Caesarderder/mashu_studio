#!/usr/bin/env python3
"""麻薯电脑秘书网页服务（控制台）+ 调度器线程。

  python3 mashu/server.py [--port 8770]
只监听 127.0.0.1。接口要求请求头 X-Mashu-Token（首页加载时注入），并校验 Host，
防止其他网页借浏览器向 bypass 模式的会话注入指令（04-D18）。
"""
import argparse
import contextlib
import gzip
import html
import json
import mimetypes
import os
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
import re
import secrets
import subprocess
import shutil
import socket
import sys
import tempfile
import threading
import time
import traceback
from urllib.parse import parse_qs, unquote, urlparse

sys.path.insert(0, str(Path(__file__).resolve().parent))
import chat_trace  # noqa: E402
import config_file as cfgfile  # noqa: E402
import studio  # noqa: E402
import mail  # noqa: E402
import open_window  # noqa: E402
import codex_reset  # noqa: E402
import reset_presence  # noqa: E402
import reset_remote  # noqa: E402
import reset_service  # noqa: E402
from items import api as item_api, bots as item_bots, memory as item_memory, service as item_service, store as item_store, types as item_types  # noqa: E402

WEB = studio.CODE / 'web'
STARTED = time.time()     # 服务启动时间：mashu/*.py 比它新，说明代码改过、要重启才生效


def code_stale():
    return any(p.stat().st_mtime > STARTED for p in (studio.CODE / 'mashu').rglob('*.py'))


def restart_later():
    """网页上的「重启服务」按钮：先回应页面，1 秒后在独立进程组里跑 start.sh restart（会关掉本进程所在的 office 窗口再重开）。"""
    studio.schedule_server_restart()


DASH_CACHE = {}           # 项目 id → (时间, 工作流面板数据)
LAST_STATE = {}           # 上一份 /api/state 结果：全局锁被长时间占用时先回它（data / at）
STATE_LOCK_WAIT = 0.25    # 已有快照就尽快回页面，浏览器会在后台补取新状态
FIRST_STATE_READY = threading.Event()  # 冷启动首条 /api/state 完成信号：调度器等它或超时再跑首拍（#648）
SCHEDULER_BOOT_WAIT = 5.0              # 没人请求 /api/state 时调度器最多等这么久就开始首拍
SCHEDULER_AFTER_STATE_WAIT = 1.0       # 首条 /api/state 完成后留短暂窗口给紧接着的缓存后检查，再跑首拍
LOCK_STATE = {'holder': None, 'acquired_at': None}     # #97：当前持有 Handler.lock 的入口与时间戳
FIRST_TICK = {'start': None, 'end': None, 'secs': None}  # #97：进程启动后首拍 studio.tick() 起止时间
MSG_COLS = 'id, ts, sender, camera_id, camera_name, channel, film_id, seq_key, target, kind, text, report_id, images'
CHANNEL_PAGE_DEFAULT, CHANNEL_PAGE_MAX = 200, 500
RESET_READ_SLOTS = threading.BoundedSemaphore(2)
RESET_ACTION_SLOTS = threading.BoundedSemaphore(2)
_RESET_SERVICE = None
_RESET_SERVICE_LOCK = threading.Lock()


def reset_account_context(account_id, *, allow_uncertain=False):
    a = studio.pool().get(account_id) or {}
    if (a.get('platform') != 'codex' or a.get('kind') == 'api' or a.get('disabled')
            or not isinstance(a.get('account_ref'), str) or not a.get('account_ref')
            or not isinstance(a.get('email'), str) or not a.get('email')):
        return None
    marker = studio._reset_barrier(a['account_ref'])
    if marker and marker['uncertain'] and not allow_uncertain:
        return None
    home = studio.codex_acct_home(a)
    info = studio.acct.codex_auth_info(home / 'auth.json')
    if (not info.get('logged_in') or info.get('account_id') != a['account_ref']
            or not isinstance(info.get('email'), str) or info['email'].casefold() != a['email'].casefold()):
        return None
    return {'id': a['id'], 'account_ref': a['account_ref'], 'email': a['email'],
            'home': str(home), 'device': socket.gethostname()}


def reset_service_instance():
    global _RESET_SERVICE
    with _RESET_SERVICE_LOCK:
        if _RESET_SERVICE is None:
            def read(home):
                return codex_reset.read_snapshot(home, executable=studio.cfg('codex') or 'codex')

            def consume(home, account_ref, email, credit_id, key, **kw):
                return codex_reset.consume_verified(home, account_ref, email, credit_id, key,
                                                     executable=studio.cfg('codex') or 'codex', **kw)

            def finished(account, outcome):
                snapshot = read(account['home']) if outcome != 'unknown' else None
                if snapshot and not codex_reset.public_snapshot(*snapshot, account['account_ref'], account['email']):
                    snapshot = None
                studio.reset_quota_barrier(account, outcome, snapshot)

            _RESET_SERVICE = reset_service.ResetService(studio.HOME / 'studio.db', reset_account_context, read,
                                                         reset_presence.verify, consume, on_start=studio.reset_quota_barrier,
                                                         on_result=finished,
                                                         recovery_account=lambda aid: reset_account_context(aid, allow_uncertain=True))
        return _RESET_SERVICE


def reset_reminder(account_id, selected_ref, client):
    if not isinstance(selected_ref, str) or not re.fullmatch(r'[0-9a-f]{64}', selected_ref):
        return None
    account = reset_account_context(account_id, allow_uncertain=True)
    if not account:
        return None
    snapshot = codex_reset.read_snapshot(account['home'], executable=studio.cfg('codex') or 'codex')
    if not snapshot or not codex_reset.public_snapshot(*snapshot, account['account_ref'], account['email']):
        return None
    rows = (snapshot[1].get('rateLimitResetCredits') or {}).get('credits')
    if not isinstance(rows, list):
        return None
    matches = [c for c in rows if isinstance(c, dict) and codex_reset.credit_ref(account['account_ref'], c.get('id')) == selected_ref]
    if len(matches) != 1:
        return None
    credit = matches[0]
    expiry = credit.get('expiresAt')
    if credit.get('status') != 'available' or type(expiry) not in (int, float) or not 0 < expiry - time.time() <= 72 * 3600:
        return False
    current = reset_account_context(account_id, allow_uncertain=True)
    if not current or any(current.get(k) != account.get(k) for k in ('account_ref', 'email', 'home')):
        return None
    return client.reminder(account['account_ref'], credit['id'], expiry)


def channel_messages_page(conn, channel, before='', limit=''):
    """某个频道 id < before 的最近 limit 条（按 id 升序）。more 表示这个频道还有更早的。
    首屏只带全局最近 3000 条，被别的频道挤出去的老频道靠这里补拉。"""
    n = min(max(int(limit), 1), CHANNEL_PAGE_MAX) if str(limit).strip() else CHANNEL_PAGE_DEFAULT
    cap = int(before) if str(before).strip() else 2**62
    data = studio.rows(conn, f'SELECT {MSG_COLS} FROM messages WHERE channel=? AND id<? ORDER BY id DESC LIMIT ?',
                       channel, cap, n + 1)
    more = len(data) > n
    return {'messages': data[:n][::-1], 'more': more}


def web_version():
    return str(max(p.stat().st_mtime_ns for p in WEB.rglob('*') if p.is_file()))


def bot_memory_api(conn, data, write=False, peer_pid=None):
    """#61 网页 bot 设置弹窗的「人格」「记忆」：GET 列文件 / 读文件，POST 写文件。
    只认本项目存在的 bot、只认它目录下的 soul.md、memory.md、memory/*.md；写只给网页上的用户本人（请求方进程上有 agent CLI 就拒）。
    返回 (状态码, 数据)：冲突 409，文件不存在 404，其余错误抛 ValueError（400）。"""
    if write and peer_pid and studio.agent_depth(peer_pid) > 0:
        raise PermissionError('人格和记忆只能用户本人在网页上改：这个请求来自 agent 会话（agent 请用 caesar-docs 改文件并在复盘里说明）')
    f = studio.require_film(conn, data.get('film'))
    ref = str(data.get('bot') or '').strip()
    b = studio.find_bot(conn, f['id'], ref) if ref else None
    if not b:
        raise ValueError(f'项目 {f["id"]} 里没有 bot {ref or "（没写）"}')
    moved = item_bots.of_legacy(conn, f['id'], b['id'])       # 迁成工作区 bot 的：以家目录为准，接口格式不变
    root = item_bots.brain_root(conn, f['id'], b['id']) if moved else f['path']
    p = studio.brainmem.paths(root, b['id'])
    if not moved and not (p['soul'].is_file() and p['memory'].is_file()):
        studio.ensure_brain(f, b)        # 新 bot 还没初始化：先按模板生成
    name = str(data.get('file') or '').strip()
    try:
        if write:
            if moved:
                item_memory.capture(conn, moved['id'])
            res = studio.brainmem.write_file(root, b['id'], name, data.get('text'), base_version=data.get('base'),
                                             create=bool(data.get('create')))
            if moved:
                item_memory.capture(conn, moved['id'], actor='owner', source='owner')
            studio.audit(conn, 'executive', 'bot-memory-edit', f['id'], None, f'用户在网页改了 bot「{b["name"]}」的 {name}')
            return 200, res
        if not name:
            items = studio.brainmem.memory_items(p['memory'].read_text(errors='replace')) if p['memory'].is_file() else []
            return 200, dict(bot=b['id'], dir=str(p['dir']), files=studio.brainmem.list_files(root, b['id']),
                             items=len([x for x in items if '（还没有' not in x]), cap=studio.brainmem.INDEX_CAP)
        return 200, studio.brainmem.read_file(root, b['id'], name)
    except studio.brainmem.Conflict as exc:
        return 409, {'error': str(exc), 'conflict': True}
    except FileNotFoundError as exc:
        return 404, {'error': str(exc)}


@contextlib.contextmanager
def _hold_lock(owner):
    """持有 Handler.lock 时登记持有者，便于 /api/state 与 release-health 诊断撞锁（#97）。"""
    Handler.lock.acquire()
    LOCK_STATE['holder'] = owner
    LOCK_STATE['acquired_at'] = time.time()
    try:
        yield
    finally:
        LOCK_STATE['holder'] = None
        LOCK_STATE['acquired_at'] = None
        Handler.lock.release()


def load_token():
    studio.HOME.mkdir(parents=True, exist_ok=True)
    studio.ensure_migrated()
    return cfgfile.ensure_web_token(studio.HOME / 'studio.json')


# ---------- 终端画面：ANSI → HTML ----------

BASE16 = ['#1d1f21', '#cc6666', '#b5bd68', '#f0c674', '#81a2be', '#b294bb', '#8abeb7', '#c5c8c6',
          '#666666', '#ff7b72', '#d7e88a', '#ffe08a', '#9ecbff', '#d2a8ff', '#a5e4dc', '#ffffff']


def xterm256(n):
    if n < 16:
        return BASE16[n]
    if n < 232:
        n -= 16
        steps = [0, 95, 135, 175, 215, 255]
        return '#%02x%02x%02x' % (steps[n // 36], steps[(n // 6) % 6], steps[n % 6])
    v = 8 + (n - 232) * 10
    return '#%02x%02x%02x' % (v, v, v)


def ansi_html(text):
    out, style = [], {}
    pos = 0

    def span(chunk):
        if not chunk:
            return
        css = ';'.join(f'{k}:{v}' for k, v in style.items())
        out.append(f'<span style="{css}">{html.escape(chunk)}</span>' if css else html.escape(chunk))

    for m in re.finditer(r'\x1b\[([0-9;]*)m', text):
        span(text[pos:m.start()])
        pos = m.end()
        codes = [int(c) if c else 0 for c in m.group(1).split(';')] or [0]
        i = 0
        while i < len(codes):
            c = codes[i]
            if c == 0:
                style = {}
            elif c == 1:
                style['font-weight'] = '700'
            elif c == 2:
                style['opacity'] = '.65'
            elif c == 3:
                style['font-style'] = 'italic'
            elif c == 4:
                style['text-decoration'] = 'underline'
            elif c == 7:
                style['filter'] = 'invert(1)'
            elif c in (22, 23, 24, 27):
                style.pop({22: 'font-weight', 23: 'font-style', 24: 'text-decoration', 27: 'filter'}[c], None)
            elif 30 <= c <= 37 or 90 <= c <= 97:
                style['color'] = BASE16[c - 30 if c < 90 else c - 82]
            elif 40 <= c <= 47 or 100 <= c <= 107:
                style['background'] = BASE16[c - 40 if c < 100 else c - 92]
            elif c in (39, 49):
                style.pop('color' if c == 39 else 'background', None)
            elif c in (38, 48) and i + 1 < len(codes):
                key = 'color' if c == 38 else 'background'
                if codes[i + 1] == 5 and i + 2 < len(codes):
                    style[key] = xterm256(codes[i + 2])
                    i += 2
                elif codes[i + 1] == 2 and i + 4 < len(codes):
                    style[key] = '#%02x%02x%02x' % tuple(max(0, min(255, x)) for x in codes[i + 2:i + 5])
                    i += 4
            i += 1
    span(text[pos:])
    return re.sub(r'\x1b\[[0-9;?]*[A-Za-z]', '', ''.join(out))


# ---------- HTTP ----------

class Handler(BaseHTTPRequestHandler):
    token = ''
    port = 8770
    lock = threading.Lock()
    protocol_version = 'HTTP/1.1'

    def log_message(self, fmt, *args):
        pass

    def send_body(self, body, ctype, code=200, cache='no-store', *, compress=False, etag=None):
        # 资源未变时复用浏览器缓存，304 无需压缩和传输正文。
        if etag and etag in [tag.strip() for tag in self.headers.get('If-None-Match', '').split(',')]:
            self.send_response(304)
            self.send_header('Cache-Control', cache)
            self.send_header('ETag', etag)
            if compress:
                self.send_header('Vary', 'Accept-Encoding')
            self.end_headers()
            return
        encoding = ''
        if compress and len(body) >= 1024:
            weights = {}
            for item in self.headers.get('Accept-Encoding', '').lower().split(','):
                name, _, param = item.partition(';')
                weights[name.strip()] = param.partition('=')[2].strip() or '1'
            with contextlib.suppress(ValueError):
                if float(weights.get('gzip', weights.get('*', '0'))) > 0:
                    body = gzip.compress(body, compresslevel=3, mtime=0)
                    encoding = 'gzip'
        self.send_response(code)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', cache)
        if etag:
            self.send_header('ETag', etag)
        if compress:
            self.send_header('Vary', 'Accept-Encoding')
        if encoding:
            self.send_header('Content-Encoding', encoding)
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def send_json(self, data, code=200, *, compress=False):
        self.send_body(json.dumps(data, ensure_ascii=False).encode(), 'application/json; charset=utf-8', code, compress=compress)

    def _send_state(self, conn, data, started, trace):
        try:
            body = json.dumps(data, ensure_ascii=False).encode()
            trace.mark('json')
            return self.send_body(body, 'application/json; charset=utf-8', compress=True)
        finally:
            trace.mark('transport')
            seconds = time.monotonic() - started
            if seconds > studio.SLOW_STATE_SECONDS:
                with contextlib.suppress(Exception):
                    studio.record_state_timing(conn, seconds, 'api-http',
                                               features=len(data.get('films') or []), trace=trace)

    def host_ok(self):
        host = (self.headers.get('Host') or '').lower()
        return host in (f'127.0.0.1:{self.port}', f'localhost:{self.port}')

    def peer_pid(self):
        """发起这次请求的本机进程（按 127.0.0.1 连接的客户端端口查 lsof）；查不到返回 None（不拦，只在用户专属接口上用）。"""
        try:
            port = int(self.client_address[1])
            out = subprocess.run(['lsof', '-nP', f'-iTCP:{port}', '-sTCP:ESTABLISHED', '-Fpn'], capture_output=True, text=True, timeout=3).stdout
        except Exception:
            return None
        pid = None
        for line in out.splitlines():
            if line.startswith('p'):
                pid = int(line[1:]) if line[1:].isdigit() else None
            elif line.startswith('n') and pid and f':{port}->' in line and pid != os.getpid():
                return pid
        return None

    def api_ok(self, query=None):
        given = self.headers.get('X-Mashu-Token') or ((query or {}).get('token') or [''])[0]
        return self.host_ok() and secrets.compare_digest(given, self.token)

    def user_workbench_peer(self):
        """用户专属写入口验证浏览器连接或已登记的本机连接器。"""
        if self.headers.get('Sec-Fetch-Site') != 'same-origin':
            return False
        pid = self.peer_pid()
        if not pid or studio.agent_depth(pid):
            return False
        if self.headers.get('X-Mashu-Gateway') == '1':
            from selfiter_sources import connector_status
            return pid == (connector_status() or {}).get('pid')
        return self.headers.get('Origin') in (f'http://127.0.0.1:{self.port}', f'http://localhost:{self.port}')

    def workbench_principal(self, *, verify_peer=False):
        """页面所属登录会话。用户消息和审批验证本机连接来源。"""
        if self.headers.get('Sec-Fetch-Site') != 'same-origin' or (verify_peer and not self.user_workbench_peer()):
            return None
        if self.headers.get('X-Mashu-Gateway') == '1':
            scope = self.headers.get('X-Mashu-Workbench-Session') or ''
            if not re.fullmatch(r'[a-f0-9]{64}', scope):
                return None
            return f'gateway:{scope}'
        origin = self.headers.get('Origin') or ''
        if origin not in (f'http://127.0.0.1:{self.port}', f'http://localhost:{self.port}'):
            return None
        return 'local'

    def body(self):
        n = int(self.headers.get('Content-Length') or 0)
        return json.loads(self.rfile.read(n) or b'{}')

    def do_GET(self):
        try:
            return self._do_get()
        except ValueError as exc:
            return self.send_json({'error': str(exc)}, 400)
        except (BrokenPipeError, ConnectionResetError):
            return None
        except Exception as exc:
            traceback.print_exc()
            studio.log_event(studio.db(), 'error', level='error', where=f'GET {self.path.split("?")[0]}', err=f'{type(exc).__name__}: {exc}',
                             tb=traceback.format_exc()[-1500:])
            return self.send_json({'error': f'{type(exc).__name__}: {exc}'}, 500)

    def _do_get(self):
        if not self.host_ok():
            return self.send_error(403)
        url = urlparse(self.path)
        q = parse_qs(url.query)
        if url.path in ('/', '/index.html'):
            v = web_version()
            remote = self.headers.get('X-Mashu-Gateway') == '1'      # 只有经网关转进来的请求带（网关会剥掉客户端自带的）
            dev = unquote(self.headers.get('X-Mashu-Device-Name') or '')[:60] if remote else ''
            page = ((WEB / 'index.html').read_text().replace('__TOKEN__', self.token).replace('__V__', v)
                    .replace('__REMOTE__', '1' if remote else '').replace('__DEVICE__', html.escape(dev, quote=True)))
            return self.send_body(page.encode(), 'text/html; charset=utf-8')
        if url.path == '/static/device-avatar.png':
            try:
                with (studio.HOME / 'device-avatar.png').open('rb') as f:
                    stat = os.fstat(f.fileno())
                    etag = f'W/"avatar-{stat.st_mtime_ns:x}-{stat.st_size:x}"'
                    return self.send_body(f.read(), 'image/png', cache='private, no-cache', etag=etag)
            except FileNotFoundError:
                return self.send_body((WEB / 'mashu.jpg').read_bytes(), 'image/jpeg', cache='private, no-cache')
        if url.path.startswith('/static/'):
            f = (WEB / url.path[len('/static/'):]).resolve()
            if WEB.resolve() not in f.parents or not f.is_file():
                return self.send_error(404)
            stat = f.stat()
            etag = f'W/"{stat.st_mtime_ns:x}-{stat.st_size:x}"'
            version = q.get('v', [''])[0]
            cache = 'private, max-age=86400, immutable' if version and version == web_version() else 'private, no-cache'
            return self.send_body(f.read_bytes(), mimetypes.guess_type(f.name)[0] or 'application/octet-stream',
                                  cache=cache, compress=f.suffix in ('.js', '.css'), etag=etag)
        if not self.api_ok(q):
            return self.send_json({'error': 'forbidden'}, 403)
        if url.path == '/api/reset/capabilities':
            if self.headers.get('X-Mashu-Gateway') == '1':
                return self.send_json({'available': False})
            if not RESET_READ_SLOTS.acquire(blocking=False):
                return self.send_json({'available': False})
            try:
                client = reset_remote.registered_client()
                if client:
                    client.timeout = 3
                available = bool(client and client.available() and reset_presence.available())
            finally:
                RESET_READ_SLOTS.release()
            return self.send_json({'available': available})
        if url.path == '/api/reset/details':
            account = (q.get('account') or [''])[0]
            if not re.fullmatch(r'[A-Za-z0-9_-]{1,80}', account):
                return self.send_json({'error': '账号无效'}, 400)
            if not RESET_READ_SLOTS.acquire(blocking=False):
                return self.send_json({'error': '查询繁忙'}, 429)
            try:
                details = studio.codex_reset_details(account)
            finally:
                RESET_READ_SLOTS.release()
            if details:
                details['device'] = socket.gethostname()
                client = reset_remote.registered_client()
                if client:
                    client.timeout = 3
                details['remote_available'] = bool(client and client.available())
            return self.send_json({'details': details})
        if url.path == '/api/events':
            return self.events(q)
        if url.path in ('/api/trace', '/api/trace/block'):
            return self.trace_get(url.path, {k: v[0] for k, v in q.items()})
        if url.path == '/api/notes':
            return self.send_json(notes_list(q.get('q', [''])[0]))
        if url.path == '/api/notes/file':
            try:
                if_mtime = q.get('if_mtime', [None])[0]
                return self.send_json(notes_read_file(q.get('path', [''])[0], if_mtime=if_mtime))
            except FileNotFoundError as exc:
                return self.send_json({'error': str(exc)}, 404)
        if url.path == '/api/notes/asset':
            return self.notes_get_asset(q.get('path', [''])[0])
        conn = studio.db()
        if url.path in ('/api/home', '/api/items', '/api/workers', '/api/workspaces', '/api/tree', '/api/proposals', '/api/bots') \
                or url.path.startswith(('/api/items/', '/api/bots/', '/api/workers/')):
            return self.items_get(conn, url.path, {k: v[0] for k, v in q.items()})
        if url.path == '/api/bot-memory':      # #61 bot 的人格与记忆：读不占全局锁
            code, res = bot_memory_api(conn, {k: v[0] for k, v in q.items()})
            return self.send_json(res, code)
        if url.path == '/api/state':
            # 调度器一拍或别的写操作占着全局锁时最多等 STATE_LOCK_WAIT 秒，等不到就先回上一份状态（标 snapshot），
            # 页面不会因为锁被长时间占用而整页空白；冷启动还没有快照时照常等锁；同时记锁等待时长与持有者（#97）
            trace = studio._StateTrace()
            t_lock = time.monotonic()
            prev_holder = LOCK_STATE.get('holder')
            timeout = STATE_LOCK_WAIT if LAST_STATE else -1
            got = self.lock.acquire(timeout=timeout) if timeout >= 0 else self.lock.acquire()
            lock_wait = round(time.monotonic() - t_lock, 4)
            trace.mark('lock')
            if not got:
                holder_now = LOCK_STATE.get('holder') or prev_holder
                d = dict(LAST_STATE['data'])
                d['server'] = dict(started=STARTED, pid=os.getpid(), stale=code_stale(),
                                   snapshot_age=round(time.time() - LAST_STATE['at'], 1),
                                   lock_wait=lock_wait, lock_holder=holder_now,
                                   first_tick=dict(FIRST_TICK))
                trace.mark('snapshot')
                return self._send_state(conn, d, t_lock, trace)
            LOCK_STATE['holder'] = 'GET /api/state'
            LOCK_STATE['acquired_at'] = time.time()
            try:
                d = studio.timed_status_data(conn, source='api')
            finally:
                LOCK_STATE['holder'] = None
                LOCK_STATE['acquired_at'] = None
                self.lock.release()
            trace.mark('state_data')
            for r in d.get('inbox') or []:
                r['msg_type'] = studio.infer_msg_type(r)
                r['msg_type_label'] = studio.MSG_TYPE_LABEL.get(r['msg_type'], r['msg_type'])
                r['superseded_by'] = studio.report_superseded_by(conn, r)
                r['stale_reason'] = studio.evaluate_stale(conn, r)
            d['server'] = dict(started=STARTED, pid=os.getpid(), stale=code_stale(),
                               lock_wait=lock_wait,
                               lock_holder=(prev_holder if lock_wait > 0.005 else None),
                               first_tick=dict(FIRST_TICK))
            add_behaviors(d, conn)
            trace.mark('presentation')
            LAST_STATE.update(data=d, at=time.time())
            FIRST_STATE_READY.set()
            return self._send_state(conn, d, t_lock, trace)
        if url.path == '/api/messages':
            if 'ch' in q:
                return self.send_json(channel_messages_page(conn, q['ch'][0], q.get('before', [''])[0], q.get('limit', [''])[0]),
                                      compress=True)
            if 'tail' in q:
                data = studio.rows(conn, f'SELECT * FROM (SELECT {MSG_COLS} FROM messages ORDER BY id DESC LIMIT ?) ORDER BY id',
                                   min(int(q['tail'][0]), 3000))
            else:
                data = studio.rows(conn, f'SELECT {MSG_COLS} FROM messages WHERE id>? ORDER BY id LIMIT 1000',
                                   int(q.get('after', ['0'])[0]))
            payload = {'messages': data}
            if 'revised_after' in q:
                since = max(0.0, float(q['revised_after'][0]))
                through = time.time()
                revised = studio.rows(conn, f'SELECT {MSG_COLS}, revised_at FROM messages WHERE revised_at>0 '
                                      'AND revised_at>? AND revised_at<=? ORDER BY revised_at,id LIMIT 1000', since, through)
                payload.update(revised=revised, revised_through=revised[-1]['revised_at'] if len(revised) == 1000 else through)
            return self.send_json(payload, compress=True)
        if url.path == '/api/chat-process':
            offset = int(q.get('offset', ['0'])[0])
            keys = [key for key in ('reply', 'camera') if key in q]
            if len(keys) != 1 or not 0 <= offset <= 2**31 - studio.PROCESS_PAGE_SIZE - 1:
                raise ValueError('请指定一条回复或当前会话，以及有效的过程位置')
            key = keys[0]
            ref = int(q[key][0])
            if not 0 < ref <= 2**63 - 1:
                raise ValueError('回复或会话编号无效')
            data = (studio.chat_process_page(conn, reply_id=ref, offset=offset) if key == 'reply'
                    else studio.chat_process_page(conn, cam=studio.camera(conn, ref), offset=offset))
            return self.send_json(data, compress=True) if data is not None else self.send_json({'error': '没有这条回复'}, 404)
        if url.path == '/api/reports':
            ids = [int(x) for x in q.get('ids', [''])[0].split(',') if x.isdigit()]
            sql = 'SELECT * FROM reports' + (f' WHERE id IN ({",".join("?" * len(ids))})' if ids else ' WHERE status="open"')
            return self.send_json({'reports': [report_view(conn, r) for r in studio.rows(conn, sql, *ids)]}, compress=True)
        if url.path == '/api/mail':
            if 'box' not in q:
                return self.send_json({'boxes': mail.boxes(conn)})
            data = mail.mailbox(conn, q['box'][0])
            ids = sorted({x['report_id'] for x in data['inbox'] + data['outbox'] if x.get('report_id')})
            data['reports'] = [report_view(conn, r) for r in
                               (studio.rows(conn, f'SELECT * FROM reports WHERE id IN ({",".join("?" * len(ids))})', *ids) if ids else [])]
            return self.send_json(data)
        if url.path == '/api/screen':
            c = studio.camera(conn, int(q.get('camera', ['0'])[0]))
            if not c or not c['pane'] or c['pane'] not in studio.alive_panes():
                return self.send_json({'html': '', 'alive': False})
            return self.send_json({'html': ansi_html(studio.screen(c['pane'], ansi=True)), 'alive': True})
        if url.path == '/api/session':      # 「详细」模式：工具参数、子代理、待办、思考、状态栏
            c = studio.camera(conn, int(q.get('camera', ['0'])[0]))
            return self.send_json(studio.session_detail(conn, c) if c else {})
        if url.path == '/api/docs':
            f, s = studio.resolve_ref(conn, q.get('ref', [''])[0])
            if 'path' in q:
                return self.send_json({'path': q['path'][0], 'text': studio.read_seq_doc(f, s['key'], q['path'][0])})
            return self.send_json({'docs': studio.seq_docs(f, s['key'])})
        if url.path == '/api/feature-diff':     # #23 改动审阅：按需算，不进 /api/state
            f, s = studio.resolve_ref(conn, q.get('ref', [''])[0])
            return self.send_json(studio.feature_diff(f, s['key']))
        if url.path == '/api/schedules':        # #23 定时任务
            return self.send_json(studio.schedule_action(conn, {'action': 'list'}))
        if url.path == '/api/library':
            return self.send_json(library(conn))
        if url.path == '/api/file':
            root = library_root(conn, q.get('root', [''])[0])
            rel = q.get('path', [''])[0]
            p = (root / rel).resolve()
            if root.resolve() not in p.parents or not p.is_file():
                raise ValueError('没有这个文件')
            return self.send_json({'path': rel, 'text': p.read_text(errors='replace')[:400_000]})
        if url.path == '/api/decisions':
            return self.send_json({'decisions': studio.rows(conn, 'SELECT * FROM decisions ORDER BY id DESC LIMIT 300')})
        if url.path == '/api/budget':
            by_day = studio.rows(conn, 'SELECT day, SUM(tokens_in) tin, SUM(tokens_out) tout, SUM(cache_read) cr, '
                                       'SUM(cache_write) cw, SUM(cost) cost FROM usage GROUP BY day ORDER BY day DESC LIMIT 30')
            by_film = studio.rows(conn, 'SELECT IFNULL(film_id,"(麻薯)") film_id, role, SUM(tokens_in) tin, SUM(tokens_out) tout, '
                                        'SUM(cache_read) cr, SUM(cache_write) cw, SUM(cost) cost FROM usage WHERE day=? '
                                        'GROUP BY film_id, role ORDER BY film_id', q.get('day', [studio.today()])[0])
            cams = studio.rows(conn, 'SELECT id, role, name, film_id, seq_key, crew_role, state, tokens_in, tokens_out, cache_read, '
                                     'cache_write, cost, context_pct, model FROM cameras ORDER BY id DESC LIMIT 60')
            return self.send_json({'by_day': by_day, 'by_film': by_film, 'cameras': cams,
                                   'priced': bool(studio.cfg('prices'))})
        if url.path == '/api/candidates':
            return self.send_json({'candidates': studio.scan_candidates(conn)})
        if url.path == '/api/self-iterate':
            import selfiter
            return self.send_json(selfiter.api_data(conn, q.get('day', [''])[0]))
        if url.path == '/api/dashboard':      # 项目页「工作流」视图（#7）：几秒内重复请求直接用缓存
            import dashboard
            fid = q.get('film', [''])[0]
            hit = DASH_CACHE.get(fid)
            if not hit or time.time() - hit[0] > 4 or 'fresh' in q:
                hit = DASH_CACHE[fid] = (time.time(), dashboard.dashboard(conn, fid))
            return self.send_json(hit[1])
        if url.path == '/api/blob':
            return self.blob(conn, q.get('path', [''])[0])
        if url.path == '/api/audit':
            return self.send_json({'audit': studio.rows(conn, 'SELECT * FROM audit ORDER BY id DESC LIMIT 200')})
        self.send_error(404)

    def trace_get(self, path, q):
        """聊天「详细」模式：一页轮次 / 某条回复那一轮 / 游标之后的增量 / 某个区块的全文。"""
        conn = studio.db()
        channel = q.get('channel') or 'assistant'
        if path == '/api/trace/block':
            data = chat_trace.detail(studio, conn, channel, q.get('turn', ''), q.get('id', ''), q.get('part', 'output'),
                                     int(q.get('offset') or 0))
            return self.send_json(data, compress=True) if data is not None else self.send_json({'error': '没有这段内容'}, 404)
        if q.get('reply'):
            return self.send_json(chat_trace.by_reply(studio, conn, channel, int(q['reply'])), compress=True)
        if q.get('after'):
            return self.send_json(chat_trace.changes(studio, conn, channel, q['after']), compress=True)
        return self.send_json(chat_trace.page(studio, conn, channel, before=q.get('before', ''),
                                              limit=int(q.get('limit') or chat_trace.PAGE_TURNS)), compress=True)

    def events(self, q=None):
        """SSE：消息或状态有变化就推一条；正在写的回复单独推 live；断线时前端退回轮询。
        同一条连接还能订阅多个频道的过程（watch=频道|游标，可重复；中途用 POST /api/events/watch 增减）。
        断线重连时浏览器带回 Last-Event-ID（各频道已推到的游标），从那里接着推。"""
        watch = chat_trace.open_watch(secrets.token_hex(8))
        try:
            resume = None
            try:
                resume = json.loads((getattr(self, 'headers', None) or {}).get('Last-Event-ID') or 'null')
            except ValueError:
                pass
            wanted = resume.items() if isinstance(resume, dict) else \
                [(spec.partition('|')[0], spec.partition('|')[2]) for spec in (q or {}).get('watch', [])]
            for channel, cursor in wanted:
                watch.add(channel, cursor)
        except ValueError as exc:
            chat_trace.close_watch(watch.ident)
            return self.send_json({'error': str(exc)}, 400)
        self.send_response(200)
        self.send_header('Content-Type', 'text/event-stream; charset=utf-8')
        self.send_header('Cache-Control', 'no-store')
        self.send_header('Connection', 'keep-alive')
        self.end_headers()
        conn = studio.db()
        last = live_last = None
        beat = time.time()
        sent = {}                       # 已经发出去的订阅游标，作为事件 id
        try:
            self.wfile.write(f'event: hello\ndata: {json.dumps({"stream": watch.ident})}\n\n'.encode())
            while True:
                # 先通知网页读取已入库的消息，再解析正在进行的回复。
                mid = studio.one(conn, 'SELECT MAX(id) m FROM messages')['m'] or 0
                sig = studio.one(conn, 'SELECT (SELECT IFNULL(MAX(updated),0)+IFNULL(MAX(last_active),0)+IFNULL(MAX(last_stop),0) FROM cameras) a, '
                                       '(SELECT COUNT(*) FROM reports WHERE status="open") b, '
                                       '(SELECT IFNULL(MAX(id),0) FROM decisions) c, (SELECT COUNT(*) FROM decisions WHERE status="待追认") d')
                cur = (mid, tuple(sig.values()))
                if cur != last:
                    last = cur
                    self.wfile.write(f'data: {json.dumps({"msg": mid})}\n\n'.encode())
                    self.wfile.flush()
                elif time.time() - beat > 15:
                    self.wfile.write(b': ping\n\n')
                    self.wfile.flush()
                    beat = time.time()
                live = json.dumps(studio.live_replies(conn), ensure_ascii=False)
                if live != live_last:
                    live_last = live
                    self.wfile.write(f'event: live\ndata: {live}\n\n'.encode())
                    self.wfile.flush()
                for name, data in watch.poll(studio, conn):
                    if name == 'watch':
                        sent = dict(data['channels'])
                    else:
                        sent[data['channel']] = data['cursor']
                    self.wfile.write(f'id: {json.dumps(sent)}\nevent: {name}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n'.encode())
                    self.wfile.flush()
                time.sleep(0.8)
        except (BrokenPipeError, ConnectionResetError, OSError):
            return
        finally:
            chat_trace.close_watch(watch.ident)

    def open_window(self):
        """窗口里打开网页 / 本机文件前的放行检查。只给机主：agent 不能替机主「确认打开」。"""
        pid = self.peer_pid()
        if pid and studio.agent_depth(pid):
            return self.send_json({'error': '这个入口只给机主'}, 403)
        conn = studio.db()
        try:
            return self.send_json(open_window.open_target(self.body(), port=self.port, state_home=studio.HOME,
                                                          viewable=lambda p: viewable(conn, p)))
        except ValueError as exc:
            return self.send_json({'error': str(exc)}, 400)

    def events_watch(self):
        """开窗口订阅、关窗口退订：{stream, add:[{channel, cursor}], remove:[频道]}。"""
        data = self.body() or {}
        watch = chat_trace.get_watch(str(data.get('stream') or ''))
        if not watch:
            return self.send_json({'error': '连接已经断开，重连后再订阅'}, 404)
        try:
            for channel in data.get('remove') or []:
                watch.remove(str(channel))
            for item in data.get('add') or []:
                watch.add(item.get('channel'), str(item.get('cursor') or ''))
        except (ValueError, AttributeError, TypeError) as exc:
            return self.send_json({'error': str(exc)}, 400)
        return self.send_json({'ok': True, 'watching': sorted(watch.state())})

    def blob(self, conn, raw):
        """聊天里的图片 / 文件：只给上传目录、项目目录、麻薯代码目录、临时目录和桌面 / 下载 / 图片里的文件。"""
        p = Path(raw).expanduser().resolve()
        if not p.is_file() or not viewable(conn, p):
            return self.send_error(404)
        ctype = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
        media = ctype.startswith(('video/', 'audio/'))
        st = p.stat()
        if st.st_size > MAX_UPLOAD and not media:      # 视频和音频分段传，不整个读进内存，大小不限
            raise ValueError('文件太大')
        if ctype.startswith('text/') or p.suffix in ('.md', '.json', '.log', '.sh', '.py', '.ts', '.js', '.yaml', '.yml'):
            ctype = 'text/plain; charset=utf-8'
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'      # 同路径换了文件也能刷新（交付图常原地替换）
        if self.headers.get('If-None-Match') == etag:
            self.send_response(304)
            self.send_header('ETag', etag)
            self.end_headers()
            return
        # 断点续传：播放器拖进度条靠它，Safari 没有它根本不播。只认单段 bytes=a-b；文件换过就从头给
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
                self.end_headers()
                return
            self.send_response(206)
            self.send_header('Content-Range', f'bytes {start}-{end}/{st.st_size}')
        else:
            self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'private, no-cache')
        self.send_header('ETag', etag)
        self.send_header('Accept-Ranges', 'bytes')
        self.send_header('Content-Disposition', f"inline; filename*=UTF-8''{quote_name(p.name)}")
        self.send_header('X-Content-Type-Options', 'nosniff')
        if ctype in ('text/html', 'image/svg+xml'):
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; img-src data:")
        left = end - start + 1
        self.send_header('Content-Length', str(left))
        self.end_headers()
        with p.open('rb') as f:
            f.seek(start)
            while left > 0:
                chunk = f.read(min(1 << 18, left))
                if not chunk:
                    self.close_connection = True      # 传到一半文件被截短：断开，别让后面的响应错位
                    return
                self.wfile.write(chunk)
                left -= len(chunk)

    def upload(self):
        """聊天框粘贴 / 拖进来 / 📎 选的文件：原样存进 state/uploads/<日期>/，返回绝对路径，消息里带路径给 agent 用 Read 看。"""
        n = int(self.headers.get('Content-Length') or 0)
        if n > MAX_UPLOAD:
            return self.send_json({'error': f'文件太大（上限 {MAX_UPLOAD // 1_000_000}MB）'}, 400)
        name = unquote(self.headers.get('X-File-Name') or '') or 'file'
        safe = re.sub(r'[\\/:*?"<>|()\[\]\s\x00-\x1f]+', '_', Path(name).name).strip(' ._') or 'file'   # 消息里用 markdown 链接带路径
        if len(safe) > 80:
            stem, dot, ext = safe.rpartition('.')
            safe = (stem[:70] + dot + ext) if dot and len(ext) <= 8 else safe[:80]
        d = studio.HOME / 'uploads' / studio.today()
        clean = lambda x: re.sub(r'[\\/:*?"<>|()\[\]\s\x00-\x1f]+', '_', x).strip(' ._')   # noqa: E731
        group = clean(unquote(self.headers.get('X-Upload-Dir') or ''))
        if group:          # 拖进来的文件夹：存进 uploads/<日期>/<组>/，保留里面的目录结构
            segs = [clean(x) for x in unquote(self.headers.get('X-Rel-Path') or '').split('/')[:-1]]
            d = d.joinpath(group, *[x for x in segs if x])
        d.mkdir(parents=True, exist_ok=True)
        f = d / safe if group else d / f'{time.strftime("%H%M%S")}-{secrets.token_hex(2)}-{safe}'
        f.write_bytes(self.rfile.read(n))
        mime = self.headers.get('Content-Type') or mimetypes.guess_type(safe)[0] or ''
        return self.send_json({'path': str(f), 'name': name, 'size': n, 'mime': mime, 'dir': str(studio.HOME / 'uploads' / studio.today() / group) if group else '',
                               'image': mime.startswith('image/') or f.suffix.lower() in IMAGE_EXT})

    def do_PUT(self):
        url = urlparse(self.path)
        if not self.api_ok():
            return self.send_json({'error': 'forbidden'}, 403)
        if url.path == '/api/notes/file':
            return self._handle_notes_write(url)
        return self.send_error(404)

    def _handle_notes_write(self, url):
        try:
            q = parse_qs(url.query)
            data = self.body() or {}
            rel = q.get('path', [''])[0] or data.get('path') or ''
            content = data.get('content')
            if not isinstance(content, str):
                raise ValueError('缺少文件内容')
            res = notes_write_file(rel, content, expected_mtime=data.get('mtime'), force=bool(data.get('force')))
            return self.send_json(res)
        except NotesConflictError as exc:
            return self.send_json({'error': '文件已被外部修改', 'conflict': True, 'mtime': exc.mtime, 'content': exc.content}, 409)
        except FileNotFoundError as exc:
            return self.send_json({'error': str(exc)}, 404)
        except ValueError as exc:
            return self.send_json({'error': str(exc)}, 400)
        except OSError as exc:
            return self.send_json({'error': f'保存失败：{exc}'}, 500)

    def notes_get_asset(self, rel):
        try:
            p, _ = notes_resolve(rel)
        except (ValueError, FileNotFoundError):
            return self.send_error(404)
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXT:
            return self.send_error(404)
        if p.stat().st_size > MAX_UPLOAD:
            raise ValueError('文件太大')
        ctype = mimetypes.guess_type(p.name)[0] or 'application/octet-stream'
        st = p.stat()
        etag = f'"{st.st_mtime_ns:x}-{st.st_size:x}"'
        if self.headers.get('If-None-Match') == etag:
            self.send_response(304)
            self.send_header('ETag', etag)
            self.end_headers()
            return
        self.send_response(200)
        self.send_header('Content-Type', ctype)
        self.send_header('Cache-Control', 'private, no-cache')
        self.send_header('ETag', etag)
        self.send_header('Content-Disposition', f"inline; filename*=UTF-8''{quote_name(p.name)}")
        self.send_header('X-Content-Type-Options', 'nosniff')
        if ctype in ('text/html', 'image/svg+xml'):
            self.send_header('Content-Security-Policy', "default-src 'none'; style-src 'unsafe-inline'; img-src data:")
        body = p.read_bytes()
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def notes_upload_asset(self):
        n = int(self.headers.get('Content-Length') or 0)
        if n <= 0:
            return self.send_json({'error': '图片为空'}, 400)
        if n > MAX_UPLOAD:
            return self.send_json({'error': f'图片太大（上限 {MAX_UPLOAD // 1_000_000}MB）'}, 400)
        mime = (self.headers.get('Content-Type') or '').split(';', 1)[0].strip().lower()
        name = unquote(self.headers.get('X-File-Name') or '') or ''
        safe = re.sub(r'[\\/:*?"<>|()\[\]\s\x00-\x1f]+', '_', Path(name).name).strip(' ._') if name else ''
        ext = Path(safe).suffix.lower() if safe else ''
        if ext not in IMAGE_EXT:
            ext = MIME_IMAGE_EXT.get(mime, '')
            if not ext:
                return self.send_json({'error': '只支持常见图片格式（png/jpg/gif/webp/svg）'}, 400)
            safe = f'{safe or "paste"}{ext}'
        if len(safe) > 80:
            stem, dot, suf = safe.rpartition('.')
            safe = (stem[:70] + dot + suf) if dot and len(suf) <= 8 else safe[:80]
        assets = notes_root(create=True) / 'assets'
        assets.mkdir(parents=True, exist_ok=True)
        fname = f'{time.strftime("%Y%m%d-%H%M%S")}-{secrets.token_hex(2)}-{safe}'
        f = assets / fname
        f.write_bytes(self.rfile.read(n))
        rel = f'assets/{fname}'
        return self.send_json({'ok': True, 'path': rel, 'name': fname, 'size': n, 'markdown': f'![]({rel})'})

    def do_POST(self):
        url = urlparse(self.path)
        if not self.api_ok():
            return self.send_json({'error': 'forbidden'}, 403)
        if url.path in ('/api/reset/prepare', '/api/reset/confirm', '/api/reset/remote', '/api/reset/status', '/api/reset/recover', '/api/reset/remind'):
            remote = self.headers.get('X-Mashu-Gateway') == '1'
            if url.path != '/api/reset/remind' and (url.path == '/api/reset/remote') != remote:
                return self.send_json({'error': '此入口不可用于当前访问方式'}, 403)
            acquired = False
            try:
                size = int(self.headers.get('Content-Length') or 0)
                if size < 0 or size > 8192:
                    self.close_connection = True
                    return self.send_json({'error': '请求过大'}, 413)
                data = self.body() or {}
                if not isinstance(data, dict):
                    return self.send_json({'error': '请求无效'}, 400)
                service = reset_service_instance()
                if url.path == '/api/reset/status':
                    return self.send_json({'status': service.status(data.get('token'))})
                acquired = RESET_ACTION_SLOTS.acquire(blocking=False)
                if not acquired:
                    return self.send_json({'error': '兑换服务忙，请稍后查看结果'}, 429)
                client = reset_remote.registered_client()
                if not client:
                    return self.send_json({'error': '安全协调服务不可用，兑换已禁用'}, 503)
                if url.path == '/api/reset/remind':
                    result = reset_reminder(data.get('account'), data.get('ref'), client)
                    return self.send_json({'remind': result}, 200 if result is not None else 503)
                if url.path == '/api/reset/prepare':
                    prepared = service.prepare(data.get('account'), data.get('ref'))
                    return self.send_json({'confirmation': prepared}, 200 if prepared else 409)
                if url.path in ('/api/reset/confirm', '/api/reset/recover'):
                    service.coordinator = client
                    result = service.confirm(data.get('token')) if url.path == '/api/reset/confirm' else service.recover_local(data.get('token'))
                else:
                    owner_id = data.get('owner_id')
                    if type(owner_id) is not int or owner_id <= 0:
                        return self.send_json({'error': '授权无效'}, 403)
                    prepared = service.prepare(data.get('account'), data.get('ref'), actor=f'gateway:{owner_id}')
                    result = service.confirm_remote(prepared['token'], data.get('grant'), client) if prepared else None
                return self.send_json({'outcome': result} if result else {'error': '未能验证或执行，未确认扣券'}, 200 if result else 409)
            except Exception:
                # Never log grants, account credentials, or raw backend IDs.
                return self.send_json({'error': '兑换状态暂不可用，请勿重复尝试'}, 503)
            finally:
                if acquired:
                    RESET_ACTION_SLOTS.release()
        if url.path == '/api/bot-memory':      # #61 改 bot 的人格与记忆：只给网页上的用户本人，不占全局锁
            try:
                code, res = bot_memory_api(studio.db(), self.body() or {}, write=True, peer_pid=self.peer_pid())
                return self.send_json(res, code)
            except PermissionError as exc:
                return self.send_json({'error': str(exc)}, 403)
            except ValueError as exc:
                return self.send_json({'error': str(exc)}, 400)
            except OSError as exc:
                return self.send_json({'error': f'保存失败：{exc}'}, 500)
        if url.path == '/api/ui-events':       # #56 网页使用埋点：只收白名单操作类型，不占全局锁，不进 status_data
            return self._ui_events()
        if url.path == '/api/notes/file':
            return self._handle_notes_write(url)
        if url.path == '/api/notes/op':
            try:
                return self.send_json(notes_op(self.body() or {}))
            except FileNotFoundError as exc:
                return self.send_json({'error': str(exc)}, 404)
            except ValueError as exc:
                return self.send_json({'error': str(exc)}, 400)
            except OSError as exc:
                return self.send_json({'error': f'操作失败：{exc}'}, 500)
        if url.path == '/api/notes/asset':
            try:
                return self.notes_upload_asset()
            except OSError as exc:
                return self.send_json({'error': f'保存图片失败：{exc}'}, 500)
        if url.path == '/api/upload':
            try:
                return self.upload()
            except OSError as exc:
                return self.send_json({'error': f'保存失败：{exc}'}, 500)
        if url.path == '/api/device-avatar':
            try:
                # 浏览器将头像统一转成 256 像素的 PNG。只保存到本设备状态目录。
                n = int(self.headers.get('Content-Length') or 0)
                avatar = studio.HOME / 'device-avatar.png'
                if n == 0:
                    avatar.unlink(missing_ok=True)
                else:
                    if not 36 <= n <= 512 * 1024 or self.headers.get('Content-Type') != 'image/png':
                        self.close_connection = True
                        return self.send_json({'error': '请选择不超过 512 KB 的头像 PNG'}, 400)
                    data = self.rfile.read(n)
                    if (len(data) != n or data[:24] != b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x01\x00\x00\x00\x01\x00'
                            or not data.endswith(b'\x00\x00\x00\x00IEND\xaeB\x60\x82')):
                        return self.send_json({'error': '头像必须是 256 × 256 的 PNG'}, 400)
                    with tempfile.NamedTemporaryFile(dir=avatar.parent, prefix='.avatar-', delete=False) as temp:
                        tmp = Path(temp.name)
                        try:
                            temp.write(data)
                            temp.close()
                            os.replace(tmp, avatar)
                        finally:
                            tmp.unlink(missing_ok=True)
                return self.send_json({'version': str(time.time_ns())})
            except ValueError:
                self.close_connection = True
                return self.send_json({'error': '头像大小无效'}, 400)
            except OSError:
                return self.send_json({'error': '保存头像失败'}, 500)
        if url.path == '/api/accounts':     # 账号池（#4）：要联网（Google / OpenAI），不占全局锁；令牌只进不出
            try:
                data = self.body() or {}
                return self.send_json(studio.account_action(data.get('action') or 'list', data))
            except ValueError as exc:
                return self.send_json({'error': str(exc)}, 400)
            except Exception as exc:
                studio.log_event(studio.db(), 'error', level='error', where='POST /api/accounts',
                                 err=studio.acct.redact(f'{type(exc).__name__}: {exc}')[:500])
                return self.send_json({'error': studio.acct.redact(f'{type(exc).__name__}: {exc}')}, 500)
        if url.path in ('/api/config/export', '/api/config/import'):
            try:
                data = self.body() or {}
                with self.lock:
                    if url.path == '/api/config/export':
                        ws = bool(data.get('with_secrets'))
                        pw = data.get('passphrase') or ''
                        bundle = cfgfile.build_export_bundle(studio.HOME, with_secrets=ws, passphrase=pw or None)
                        fname = f'mashu-config-{"secrets" if ws else "public"}-{studio.today()}.json'
                        return self.send_json({'bundle': bundle, 'filename': fname, 'with_secrets': ws,
                                               'warning': cfgfile.RT_ROTATION_WARNING if ws else ''})
                    bundle = data.get('bundle')
                    if bundle is None:
                        raise ValueError('缺少要导入的配置内容')
                    pw = data.get('passphrase') or None
                    if data.get('dry_run') or not data.get('confirm'):
                        return self.send_json({'preview': cfgfile.preview_import(studio.HOME, bundle, passphrase=pw), 'applied': False})
                    res = cfgfile.apply_import(studio.HOME, bundle, passphrase=pw)
                    studio._cfg_cache['mtime'] = None
                    studio._ACCT_Q.clear()
                    studio._LIMITS_CACHE['at'] = 0
                    cnt = res['preview']['counts']
                    studio.audit(studio.db(), 'executive', 'config-import', None, None,
                                 f'导入主配置（新增 {cnt["add"]}，更新 {cnt["update"]}，跳过 {cnt["skip"]}）')
                    return self.send_json(res)
            except ValueError as exc:
                return self.send_json({'error': studio.acct.redact(str(exc))}, 400)
            except Exception as exc:
                studio.log_event(studio.db(), 'error', level='error', where=f'POST {url.path}',
                                 err=studio.acct.redact(f'{type(exc).__name__}: {exc}')[:500])
                return self.send_json({'error': studio.acct.redact(f'{type(exc).__name__}: {exc}')}, 500)
        if url.path == '/api/restart-server':   # 发布快照并重启服务：网页按钮（auto）不跑单测，换版本过语法和状态接口测速；不占全局锁
            try:
                data = self.body() or {}
                # 都走 studio.release_runtime（release_logged 失败时记事件；auto：网页按钮用，落后已提交代码就发布并重启，不落后只重启）
                release = studio.restart_auto if data.get('auto') else studio.release_logged
                if data.get('same') and not data.get('auto') and not data.get('dry_run'):
                    studio.pending_release_nudge(studio.db())     # #12：有未上线提交还没人请求发布，先补一张请求再判断待发布
                res = release(
                    studio.db(),
                    sha=(data.get('sha') or '').strip() or None,
                    rollback=bool(data.get('rollback')),
                    same=bool(data.get('same')),
                    dry_run=bool(data.get('dry_run')),
                    entry='web',
                    reason=(data.get('reason') or '').strip() or '网页按钮重启服务',
                    restart_fn=restart_later,
                    health_fn=studio.spawn_release_health,
                    force=bool(data.get('force')),     # 同版本 10 分钟内重复重启：确认框点「仍要重启」后带 force 放行（#110）
                )
                return self.send_json({'ok': True, **res})
            except (BrokenPipeError, ConnectionResetError):     # 页面等不及先断开了：发布照常，不再回写
                return None
            except studio.MashuError as exc:
                payload = {'ok': False, 'code': exc.code, 'error': exc.message, 'fix': exc.fix}
                if exc.data:
                    payload.update(exc.data)
                # 同版本重复重启：409 让网页弹确认框（列出在跑的会话），不是请求出错；有待发布内容：409 说明不执行（#12）
                return self.send_json(payload, 409 if exc.code in ('repeat_same_restart', 'pending_release') else 400)
            except (ValueError, RuntimeError) as exc:
                return self.send_json({'ok': False, 'code': 'release_failed', 'error': str(exc)}, 400)
            except Exception as exc:
                traceback.print_exc()
                studio.log_event(studio.db(), 'error', level='error', where='POST /api/restart-server',
                                 err=f'{type(exc).__name__}: {exc}', tb=traceback.format_exc()[-1500:])
                return self.send_json({'ok': False, 'code': 'error', 'error': f'{type(exc).__name__}: {exc}'}, 500)
        if url.path == '/api/events/watch':
            return self.events_watch()
        if url.path == '/api/open':
            return self.open_window()
        m = re.fullmatch(r'/api/items/([A-Za-z0-9_#]+)/action', url.path)
        if m:
            return self.items_write(lambda conn, data, trusted: item_service.action(conn, m.group(1), data, trusted=trusted))
        if url.path == '/api/items':
            return self.items_write(lambda conn, data, trusted: item_service.add_task(conn, data))
        if url.path == '/api/items/order':
            return self.items_write(lambda conn, data, trusted: item_service.reorder(conn, data))
        b = re.fullmatch(r'/api/bots/([A-Za-z0-9_-]+)/chats', url.path)
        if b:
            return self.items_write(lambda conn, data, trusted: item_service.add_chat(conn, b.group(1), data))
        b = re.fullmatch(r'/api/bots/([A-Za-z0-9_-]+)/profile', url.path)
        if b:
            return self.items_write(lambda conn, data, trusted: item_service.edit_profile(conn, b.group(1), data))
        if url.path == '/api/proposals':
            return self.items_write(lambda conn, data, trusted: item_service.decide_proposals(conn, data))
        b = re.fullmatch(r'/api/bots/([A-Za-z0-9_-]+)/messages', url.path)
        if b:
            return self.items_write(lambda conn, data, trusted: item_service.send_message(conn, b.group(1), data))
        u = re.fullmatch(r'/api/bots/([A-Za-z0-9_-]+)/changes/(\d+)/undo', url.path)
        if u:
            return self.items_write(lambda conn, data, trusted: item_service.undo_change(conn, u.group(1), u.group(2), data))
        p = re.fullmatch(r'/api/proposals/(\d+)', url.path)
        if p:
            return self.items_write(lambda conn, data, trusted: item_service.decide_proposal(conn, p.group(1), data))
        try:
            data = self.body()
            conn = studio.db()
            with _hold_lock(f'POST {url.path}'):
                result = self.route(conn, url.path, data)
            if result is None:
                return self.send_error(404)
            return self.send_json(result)
        except studio.MashuError as exc:
            self.send_json({'ok': False, 'code': exc.code, 'error': exc.message}, 403 if exc.code == 'permission_denied' else 400)
        except ValueError as exc:
            self.send_json({'error': str(exc)}, 400)
        except Exception as exc:  # 返回给页面，避免静默失败
            traceback.print_exc()
            studio.log_event(studio.db(), 'error', level='error', where=f'POST {self.path.split("?")[0]}', err=f'{type(exc).__name__}: {exc}',
                             tb=traceback.format_exc()[-1500:])
            self.send_json({'error': f'{type(exc).__name__}: {exc}'}, 500)

    # ---------- 事项（接口约定 v1，docs/references/items-api.md） ----------
    def _item_error(self, exc):
        code = 409 if exc.code in ('version_conflict', 'idempotency_conflict', 'already_closed') else \
            404 if exc.code == 'not_found' else 400
        return self.send_json(dict({'ok': False, 'code': exc.code, 'error': exc.message}, **exc.data), code)

    def items_get(self, conn, path, query):
        try:
            if path == '/api/home':
                return self.send_json(item_api.home(conn), compress=True)
            if path == '/api/items':
                return self.send_json(item_api.listing(conn, query), compress=True)
            if path == '/api/workers':
                return self.send_json(item_api.workers(conn, query), compress=True)
            if path.startswith('/api/workers/'):
                return self.send_json(item_api.worker(conn, path.split('/', 3)[3]), compress=True)
            if path == '/api/workspaces':
                return self.send_json(item_api.workspaces(conn), compress=True)
            if path == '/api/tree':
                return self.send_json(item_api.tree(conn), compress=True)
            if path == '/api/proposals':
                return self.send_json(item_api.proposal_list(conn))
            if path == '/api/bots':
                return self.send_json(item_api.bot_list(conn))
            b = re.fullmatch(r'/api/bots/([A-Za-z0-9_-]+)/(profile|messages|changes)', path)
            if b and b.group(2) == 'profile':
                return self.send_json(item_api.bot_profile(conn, b.group(1)), compress=True)
            if b and b.group(2) == 'changes':
                return self.send_json(item_api.changes(conn, b.group(1), query.get('cursor')), compress=True)
            if b:
                return self.send_json(item_api.messages(conn, b.group(1), before=query.get('before'), chat=query.get('chat', '')),
                                      compress=True)
            if path.startswith('/api/bots/'):
                return self.send_error(404)
            m = re.fullmatch(r'/api/items/([A-Za-z0-9_]+)(/events|/assets/(\d+))?', path)
            if not m:
                return self.send_error(404)
            if m.group(3):
                file, mime, _ = item_api.asset_file(conn, m.group(1), m.group(3))
                # 附件是 agent 写进来的内容：只让图片 / 视频 / 纯文本内联，其余一律下载，避免在控制台来源下执行脚本
                inline = mime.startswith(('image/', 'video/', 'audio/')) and mime != 'image/svg+xml'
                return self.send_body(file.read_bytes(), mime if inline else
                                      'text/plain; charset=utf-8' if mime.startswith('text/') else 'application/octet-stream',
                                      cache='private, max-age=3600')
            if m.group(2):
                return self.send_json(item_api.events_page(conn, m.group(1), query.get('cursor')))
            return self.send_json(item_api.detail(conn, m.group(1), mark_seen=True), compress=True)
        except item_store.ItemError as exc:
            return self._item_error(exc)

    def items_write(self, apply):
        try:
            data = self.body()
            pid = self.peer_pid()
            if pid and studio.agent_depth(pid):        # 这些写入代表机主本人；agent 走 mashu task
                return self.send_json({'ok': False, 'code': 'permission_denied', 'error': '这个入口只给机主，请用 mashu task'}, 403)
            conn = studio.db()
            trusted = bool(self.workbench_principal(verify_peer=True))
            with _hold_lock('POST /api/items'):
                return self.send_json(apply(conn, data, trusted))
        except item_store.ItemError as exc:
            return self._item_error(exc)
        except item_types.TypeError_ as exc:
            return self.send_json({'ok': False, 'code': 'invalid', 'error': str(exc)}, 400)
        except studio.MashuError as exc:
            return self.send_json({'ok': False, 'code': exc.code, 'error': exc.message},
                                  403 if exc.code == 'permission_denied' else 409 if exc.code == 'already_closed' else 400)
        except ValueError as exc:
            return self.send_json({'error': str(exc)}, 400)
        except Exception as exc:
            traceback.print_exc()
            studio.log_event(studio.db(), 'error', level='error', where='POST /api/items',
                             err=f'{type(exc).__name__}: {exc}', tb=traceback.format_exc()[-1500:])
            return self.send_json({'error': f'{type(exc).__name__}: {exc}'}, 500)

    def _ui_events(self):
        import selfiter_sources
        try:
            n = int(self.headers.get('Content-Length') or 0)
            if n > selfiter_sources.MAX_BODY:
                self.close_connection = True
                return self.send_json({'error': '埋点内容太大'}, 413)
            payload = json.loads(self.rfile.read(n) or b'{}')
            res = selfiter_sources.ingest_ui_events(studio.db(), payload, self.headers.get('User-Agent') or '')
            return self.send_json(res)
        except selfiter_sources.RateLimited as exc:
            return self.send_json({'error': str(exc)}, 429)
        except ValueError as exc:
            return self.send_json({'error': str(exc)}, 400)
        except Exception:
            return self.send_json({'error': '埋点写入失败'}, 500)     # 埋点出什么错都不能影响页面，也不往错误日志里灌

    def route(self, conn, path, data):
        if path == '/api/workbench':
            principal = self.workbench_principal()
            if not principal:
                studio.fail('permission_denied', '工作台来源验证失败')
            return studio.workbench_page_api(conn, principal, data)
        if path == '/api/send':
            text = (data.get('text') or '').strip()
            if not text:
                raise ValueError('内容为空')
            channel = data.get('channel') or 'assistant'
            if channel == 'assistant' or channel.startswith(('bot:', 'worker:')):
                target = channel
                if channel.startswith('bot:'):
                    bot_id, chat = item_bots.split_channel(channel)
                    if not item_bots.get(conn, bot_id) or not item_bots.has_chat(conn, bot_id, chat):
                        raise ValueError(f'没有这个聊天：{channel}')
            else:
                film_id, seq, bot_ref = studio.parse_channel(channel)
                f = studio.require_film(conn, film_id)
                if seq:
                    target = f'crew:{f["id"]}/{studio.find_seq(conn, f, seq)["key"]}'
                else:
                    bid = studio.channel_bot_id(conn, f['id'], bot_ref)
                    if not studio.find_bot(conn, f['id'], bid):
                        raise ValueError(f'项目 {f["id"]} 里没有 bot「{bid}」')
                    target = studio.bot_target(f['id'], bid)
            page = data.get('workbench_page')
            workbench = None
            if isinstance(page, str) and re.fullmatch(r'[a-f0-9]{32}', page):
                principal = self.workbench_principal(verify_peer=True)
                if principal:
                    workbench = (page, principal)
            if channel == 'assistant' or channel.startswith(('bot:', 'worker:')):
                mid = studio.post(conn, 'executive', channel, 'chat', text, target=target, workbench=workbench)
            else:
                mid = studio.user_chat(conn, channel, text, target, workbench=workbench)
            return {'id': mid, 'workbench': bool(workbench and studio.one(conn,
                    'SELECT 1 FROM workbench_pages WHERE id=? AND source=? AND principal=?', page, mid, principal))}
        if path == '/api/schedule':          # #23 定时任务：add / rm / enable / disable / run（网页 = 用户本人）
            return studio.schedule_action(conn, data)
        if path == '/api/self-iterate/overturn':      # #55 自迭代页的「推翻」：把主脑的决定退回待定、改走用户分流（网页 = 用户本人）
            import selfiter_loop
            ids = [int(i) for i in (data.get('ids') or [data.get('id')]) if str(i or '').isdigit()]
            done = selfiter_loop.overturn(conn, ids, '用户', (data.get('note') or '').strip())
            return {'ok': True, 'overturned': [i for i, _ in done]}
        if path == '/api/mute':        # 静默：不处理这件上报，维持现状
            r = studio.mute_report(conn, int(data['report_id']))
            return {'ok': True, 'status': r['status']}
        if path == '/api/answer':
            text = (data.get('text') or '').strip()
            answers = data.get('answers')          # 多问题请示：整套作答 {题号: 选项或其他文字}，一次提交
            if answers is None and not text:
                raise ValueError('批复内容为空')
            rid = int(data['report_id'])
            old = studio.report(conn, rid)
            trusted = old['kind'] == 'bot-action' and bool(self.workbench_principal(verify_peer=True))
            trusted_land = old['gate'] == 'land' and bool(self.workbench_principal(verify_peer=True))
            r = studio.answer_report(conn, rid, None, text,
                                     exec_cfg=data.get('exec') or None,
                                     note=data.get('note') or None, answers=answers,
                                     trusted_bot_action=trusted, trusted_land=trusted_land)
            if r['kind'] == 'bot-action':
                meta = studio.report_meta(r)
                return {'ok': True, 'status': r['status'], 'action_status': meta.get('bot_action_status'),
                        'action_message': meta.get('bot_action_message')}
            return {'ok': True, 'status': r['status']}
        if path == '/api/batch-kickoff':
            return studio.batch_approve_kickoff(conn, data.get('items') or [])
        if path == '/api/camera':
            return {'result': self.camera_action(conn, data)}
        if path == '/api/decision':
            d = studio.one(conn, 'SELECT * FROM decisions WHERE id=?', int(data['id']))
            if not d:
                raise ValueError('没有这条决策')
            status = data.get('status')
            if status not in ('已追认', '已推翻'):
                raise ValueError('状态只能是已追认 / 已推翻')
            note = (data.get('note') or '').strip()
            conn.execute('UPDATE decisions SET status=?, review_note=?, reviewed_at=? WHERE id=?',
                         (status, note, studio.now_iso(), d['id']))
            conn.commit()
            studio.audit(conn, 'executive', 'ratify' if status == '已追认' else 'overrule', d['film_id'], d['seq_key'],
                         f'决策 #{d["id"]}：{d["summary"]}')
            undo = json.loads(d.get('undo') or 'null')
            if status == '已推翻' and undo and undo.get('type') == 'playbook':
                pb = studio.restore_playbook(conn, undo['target'], undo['version'])
                studio.post(conn, 'executive', 'assistant', 'chat',
                            f'我推翻了工作流改版（决策记录 #{d["id"]}：{d["summary"]}），已自动回滚，现在是 v{pb["version"]}。'
                            + (f'原因：{note}。' if note else '') + '把这条记进复盘，别再这样改。', target='assistant')
            elif status == '已推翻' and undo and undo.get('type') == 'trust':
                studio.demote_trust(conn, undo['film'], undo['category'], note)
                studio.post(conn, 'executive', 'assistant', 'chat',
                            f'我推翻了决策记录 #{d["id"]}（{d["summary"]}）。「{undo["category"].split(":", 1)[1]}」这类审批收回由我来批。'
                            + (f'原因：{note}。' if note else '') + '请安排补救，并记进复盘。', target='assistant')
            elif status == '已推翻':
                studio.post(conn, 'executive', 'assistant', 'chat',
                            f'我推翻了决策记录 #{d["id"]}（{d["actor_name"]}：{d["summary"]}）' + (f'。原因：{note}' if note else '') +
                            '。请安排补救。', target='assistant')
            return {'ok': True}
        if path == '/api/greenlight':
            f, created = studio.greenlight(conn, data.get('path', ''), data.get('id') or None, data.get('title') or None)
            return {'film': f['id'], 'created': created, 'producer': f['producer_name']}
        if path == '/api/presets':
            return studio.preset_action(conn, data.get('action') or 'list', data)
        if path == '/api/pitch':
            ex_raw = data.get('exec')
            if isinstance(ex_raw, dict) and ex_raw:
                ex = studio.check_exec(ex_raw)
            else:
                aid = (data.get('cli_account') or '').strip()
                ex = studio.check_exec({'cli': 'codex', 'account': aid}) if aid else None
            receipt = {}
            f, key, cam = studio.pitch(conn, data['film'], data['slug'], data['brief'], data.get('title') or None,
                                          workflow=bool(data.get('workflow')), exec_cfg=ex, bot=data.get('bot') or None,
                                          receipt=receipt)
            return {'key': key, 'crew': cam['name'] if cam else None, **receipt}
        if path == '/api/bots':
            if (data.get('action') or 'list').strip() != 'list' and not self.user_workbench_peer():
                studio.fail('permission_denied', '请在已登录的工作台操作 bot，受管会话请使用 mashu bot')
            return studio.bots_api(conn, data)
        if path == '/api/worker-transfer':
            if not self.user_workbench_peer():
                studio.fail('permission_denied', '请在已登录的工作台移交任务，受管会话请使用 mashu worker transfer')
            return studio.worker_transfer_api(conn, data)
        if path == '/api/reveal':      # 聊天里的文件 / 文件夹：在访达里打开（文件选中显示，文件夹直接打开）
            import subprocess
            p = Path(str(data.get('path') or '')).expanduser().resolve()
            if not p.exists():
                raise ValueError('这个文件已经不在了')
            plain_dir = p.is_dir() and p.suffix.lower() not in ('.app', '.bundle', '.pkg', '.framework', '.plugin')
            subprocess.run(['open', str(p)] if plain_dir else ['open', '-R', str(p)], timeout=10, check=False)
            return {'ok': True}
        if path == '/api/priority':
            f, s = studio.resolve_ref(conn, data['ref'])
            conn.execute('UPDATE sequences SET priority=? WHERE film_id=? AND key=?', (int(data['value']), f['id'], s['key']))
            conn.commit()
            return {'ok': True}
        return None

    def camera_action(self, conn, data):
        action = data.get('action')
        if action == 'digest-now':
            studio.send_digest(conn)
            return '已让麻薯整理简报'
        if action == 'interrupt':
            return studio.interrupt(conn, studio.camera_of_channel(conn, data.get('channel') or 'assistant'))
        if action == 'handoff':
            return studio.request_handoff(conn, studio.camera_of_channel(conn, data.get('channel') or 'assistant'))
        if action == 'new-session':
            ch = data.get('channel') or 'assistant'
            ex = data.get('exec')
            if isinstance(ex, dict) and ex:
                pid = (ex.get('preset') or '').strip()
                cli = (ex.get('cli') or '').strip()
                if pid:
                    studio.set_pref(conn, ch, defer=True, preset=pid)
                else:
                    # 显式指定了自定义字段（或清除 preset 回到默认）
                    if ex.get('use_default'):
                        studio.set_pref(conn, ch, defer=True, preset='')
                    else:
                        kw = {}
                        if cli:
                            kw['provider'] = cli
                            mk = studio.MODEL_KEY.get(cli)
                            if mk and 'model' in ex:
                                kw[mk] = ex.get('model') or ''
                        if 'effort' in ex:
                            kw['effort'] = ex.get('effort') or ''
                        if 'speed' in ex:
                            kw['speed'] = ex.get('speed') or ''
                        if cli in studio.ACCT_KEY and 'account' in ex:
                            kw[studio.ACCT_KEY[cli]] = ex.get('account') or ''
                        if cli == 'claude' and 'code_mode' in ex:
                            kw['code'] = 'on' if ex.get('code_mode') else 'off'
                        if kw:
                            studio.set_pref(conn, ch, defer=True, **kw)
            elif any(k in data for k in ('preset', 'xacct', 'xmodel', 'provider', 'model', 'gmodel', 'omodel', 'effort', 'code')):
                studio.set_pref(conn, ch, defer=True, preset=data.get('preset'), provider=data.get('provider'),
                                model=data.get('model'), gmodel=data.get('gmodel'), xmodel=data.get('xmodel'),
                                omodel=data.get('omodel'), effort=data.get('effort'), xacct=data.get('xacct'),
                                code=data.get('code'))
            return studio.fresh_session(conn, ch)
        if action == 'defaults':
            return studio.set_defaults(conn, models=data.get('models'), efforts=data.get('efforts'), codes=data.get('codes'),
                                       clear=bool(data.get('clear')), providers=data.get('providers'), gmodels=data.get('gmodels'),
                                       xmodels=data.get('xmodels'), omodels=data.get('omodels'), role_presets=data.get('role_presets'))
        if action == 'gemini-models':
            return studio.refresh_gemini_models()
        if action == 'opencode-models':
            return studio.refresh_opencode_models()
        if action == 'pref':
            return studio.set_pref(conn, data.get('channel') or 'assistant', preset=data.get('preset'),
                                   model=data.get('model'), effort=data.get('effort'), speed=data.get('speed'),
                                   code=data.get('code'), provider=data.get('provider'), gmodel=data.get('gmodel'),
                                   xmodel=data.get('xmodel'), omodel=data.get('omodel'), xacct=data.get('xacct'), gacct=data.get('gacct'))
        if action == 'interrupt-all':
            busy = [c for c in studio.rows(conn, f'SELECT * FROM cameras WHERE state IN {studio.LIVE} AND last_active>last_stop')]
            for c in busy:
                studio.interrupt(conn, c)
            return f'打断了 {len(busy)} 个正在忙的会话' if busy else '现在没有会话在忙'
        if action == 'slash':
            cmd = (data.get('cmd') or '').strip()
            if cmd not in SLASH_PASSTHROUGH:
                raise ValueError('不支持的命令')
            c = studio.camera_of_channel(conn, data.get('channel') or 'assistant')
            if not c or c['pane'] not in studio.alive_panes():
                return '没有在运行的会话'
            if c['last_active'] > c['last_stop']:
                return f'「{c["name"]}」正在忙，先打断（Esc）或等它这一轮做完'
            studio.paste(c['pane'], cmd)
            conn.execute('UPDATE cameras SET state="running", last_active=? WHERE id=?', (time.time(), c['id']))
            conn.commit()
            studio.post(conn, 'system', studio.channel_of(c), 'handover', f'—— 你让「{c["name"]}」执行 {cmd} ——')
            return f'已让「{c["name"]}」执行 {cmd}'
        if action == 'restart-assistant':
            a = studio.active_assistant(conn)
            if a:
                studio.end_camera(conn, a['id'], 'restart', '用户在网页让麻薯交接')
            return '麻薯交接中'
        if action == 'archive-all-done':
            return studio.archive_all_done(conn, data['film'])
        if action in ('producer-call', 'producer-off'):
            f = studio.require_film(conn, data['film'])
            bot = studio.find_bot(conn, f['id'], data.get('bot'))
            if not bot:
                raise ValueError(f'项目 {f["id"]} 里没有 bot「{data.get("bot")}」')
            p = studio.active_producer(conn, f['id'], bot['id'])
            if action == 'producer-off':
                if p:
                    studio.end_camera(conn, p['id'], 'offduty', '用户在网页停止子脑')
                    studio.post(conn, 'system', studio.channel_of(p), 'handover', f'—— 负责人「{p["name"]}」被用户叫停止 ——')
                return '已停止'
            if p:
                return f'负责人「{p["name"]}」已运行中'
            studio.create_camera(conn, 'producer', f['id'], None,
                                 studio.producer_prompt(f, '[用户] 叫你启动，先看看本项目的状态总览，简短汇报现状。', bot), bot=bot['id'])
            return f'负责人「{bot["name"] if bot["id"] != studio.MAIN_BOT else f["producer_name"]}」启动中'
        f, s = studio.resolve_ref(conn, data['ref'])
        key = s['key']
        if action == 'action':
            studio.grant_kickoff(conn, f, key, '用户')       # 用户亲手启动 = 批准开工
            cam, created = studio.request_crew(conn, f, key, studio.continue_prompt(f, key))
            return f'「{cam["name"]}」{"排队" if cam["state"] == "queued" else "已在拍"}'
        if action == 'cut':
            cam = studio.active_crew(conn, f['id'], key)
            if not cam:
                return '没有在拍的执行者'
            studio.end_camera(conn, cam['id'], 'cut', '用户在网页停止')
            studio.notice(conn, f'{f["id"]}/{key}', f'用户停止「{cam["name"]}」')
            studio.audit(conn, 'executive', 'cut', f['id'], key, cam['name'])
            return f'已停止「{cam["name"]}」'
        if action == 'retake':
            row = studio.retake(conn, f, key, '用户')
            return f'新执行者「{row["name"]}」排队'
        fn = getattr(studio, 'web_seq_action', None)      # 归档 / 取消归档 / 已查看（studio.web_seq_action）
        r = fn(conn, f, key, action, data) if fn else None
        if r is not None:
            return r
        raise ValueError('未知动作')


DOC_EXT = ('.md', '.json', '.txt', '.sh')
MAX_UPLOAD = 50_000_000
IMAGE_EXT = ('.png', '.jpg', '.jpeg', '.gif', '.webp', '.svg', '.bmp', '.heic')
MIME_IMAGE_EXT = {
    'image/png': '.png', 'image/jpeg': '.jpg', 'image/jpg': '.jpg', 'image/gif': '.gif',
    'image/webp': '.webp', 'image/svg+xml': '.svg', 'image/bmp': '.bmp', 'image/heic': '.heic',
}
NOTE_EXT = ('.md', '.markdown', '.txt')
NOTES_DEFAULT_NAME = '待办.md'
NOTES_DEFAULT_TEXT = (
    '# 待办\n\n'
    '- [ ] 记下今天最重要的一件事\n'
    '- [ ] 按 `⌘E` 切换编辑 / 阅读模式，或点右上角「分栏」实时预览\n'
    '- [ ] 用 `[[双链]]` 链接另一篇笔记，或直接粘贴截图 `⌘V`\n\n'
    '## 说明\n\n'
    '笔记存放在麻薯工作区 `notes/` 目录（不同步到 Git），也可以直接用 Obsidian 打开同一个文件夹。\n'
)
SLASH_PASSTHROUGH = ('/compact',)     # 直接交给 Claude Code 的斜杠命令


class NotesConflictError(Exception):
    def __init__(self, mtime, content):
        super().__init__('文件已被外部修改')
        self.mtime = mtime
        self.content = content


def notes_root(create=False):
    root = studio.CONTENT / 'notes'
    if create and not root.exists():
        root.mkdir(parents=True, exist_ok=True)
        default_file = root / NOTES_DEFAULT_NAME
        if not default_file.exists():
            default_file.write_text(NOTES_DEFAULT_TEXT, encoding='utf-8')
    return root


def _notes_clean_rel(raw, *, allow_root=False, allow_hidden=False):
    if not isinstance(raw, str):
        raise ValueError('路径格式不正确')
    s = raw.strip().replace('\\', '/')
    if '\x00' in s or re.search(r'[\x00-\x1f]', s):
        raise ValueError('路径包含非法字符')
    if s.startswith('/') or s.startswith('~') or re.match(r'^[A-Za-z]:', s):
        raise ValueError('不允许使用绝对路径')
    s = s.strip('/')
    if not s:
        if allow_root:
            return ''
        raise ValueError('路径不能为空')
    parts = s.split('/')
    for part in parts:
        if not part or part in ('.', '..'):
            raise ValueError('路径不能包含 .. 或空段')
        if not allow_hidden and part.startswith('.'):
            raise ValueError('不允许访问隐藏路径')
    return '/'.join(parts)


def notes_resolve(rel, *, allow_root=False, allow_missing=False, allow_hidden=False):
    root = notes_root(create=False)
    root_res = root.resolve()
    norm = _notes_clean_rel(rel, allow_root=allow_root, allow_hidden=allow_hidden)
    cur = root
    if norm:
        for part in norm.split('/'):
            cur = cur / part
            if cur.is_symlink():
                target = cur.resolve()
                if target != root_res and root_res not in target.parents:
                    raise ValueError('路径超出笔记目录（软链接越界）')
    resolved = cur.resolve()
    if resolved != root_res and root_res not in resolved.parents:
        raise ValueError('路径超出笔记目录')
    if resolved == root_res and not allow_root:
        raise ValueError('不能操作笔记根目录')
    if not allow_missing and not resolved.exists():
        raise FileNotFoundError(f'文件不存在：{norm}')
    return resolved, norm


def _notes_safe_in_root(p, root_res):
    try:
        r = p.resolve()
    except OSError:
        return False
    return r == root_res or root_res in r.parents


def notes_list(query=''):
    root = notes_root(create=True)
    root_res = root.resolve()
    files = []

    def walk(d, rel_prefix=''):
        dirs, fitems = [], []
        try:
            entries = list(d.iterdir())
        except OSError:
            return []
        for p in entries:
            name = p.name
            if name.startswith('.'):
                continue
            if not _notes_safe_in_root(p, root_res):
                continue
            rel = f'{rel_prefix}/{name}' if rel_prefix else name
            if p.is_dir():
                children = walk(p, rel)
                if rel == 'assets' and not children:
                    continue
                dirs.append(dict(type='dir', name=name, path=rel, children=children))
            elif p.is_file() and p.suffix.lower() in NOTE_EXT:
                try:
                    st = p.stat()
                except OSError:
                    continue
                info = dict(type='file', name=name, stem=p.stem, path=rel, mtime=st.st_mtime, size=st.st_size)
                fitems.append(info)
                files.append(dict(path=rel, name=name, stem=p.stem, mtime=st.st_mtime, size=st.st_size))
        dirs.sort(key=lambda x: x['name'].lower())
        fitems.sort(key=lambda x: (0 if (not rel_prefix and x['name'] == NOTES_DEFAULT_NAME) else 1, x['name'].lower()))
        return dirs + fitems

    tree = walk(root)
    files.sort(key=lambda x: (0 if x['path'] == NOTES_DEFAULT_NAME else 1, x['path'].lower()))
    q = (query or '').strip()
    matches = None
    if q:
        ql = q.lower()
        matches = []
        for info in files:
            name_hit = ql in info['path'].lower()
            snippets = []
            try:
                p = root / info['path']
                if p.stat().st_size <= 2_000_000:
                    for idx, line in enumerate(p.read_text(encoding='utf-8', errors='replace').splitlines(), 1):
                        if ql in line.lower():
                            snippets.append(dict(line=idx, text=line.strip()[:160]))
                            if len(snippets) >= 4:
                                break
            except OSError:
                pass
            if name_hit or snippets:
                matches.append(dict(path=info['path'], name=info['name'], stem=info['stem'],
                                    mtime=info['mtime'], name_match=name_hit, snippets=snippets))
        matches.sort(key=lambda x: (0 if x['name_match'] else 1, -len(x['snippets']), x['path'].lower()))
    return dict(root=str(root_res), default=NOTES_DEFAULT_NAME, tree=tree, files=files, matches=matches)


def notes_read_file(rel, if_mtime=None):
    p, norm = notes_resolve(rel)
    if not p.is_file() or p.suffix.lower() not in NOTE_EXT:
        raise ValueError('只能读取 Markdown / 文本笔记')
    st = p.stat()
    if st.st_size > 5_000_000:
        raise ValueError('文件太大（超过 5MB）')
    if if_mtime is not None:
        try:
            if abs(st.st_mtime - float(if_mtime)) < 0.005:
                return dict(path=norm, unchanged=True, mtime=st.st_mtime, size=st.st_size)
        except (TypeError, ValueError):
            pass
    text = p.read_text(encoding='utf-8', errors='replace')
    return dict(path=norm, content=text, mtime=st.st_mtime, size=st.st_size)


def notes_write_file(rel, content, expected_mtime=None, force=False):
    notes_root(create=True)
    p, norm = notes_resolve(rel, allow_missing=True)
    if p.suffix.lower() not in NOTE_EXT:
        raise ValueError('笔记扩展名必须是 .md / .markdown / .txt')
    if p.exists():
        if not p.is_file():
            raise ValueError('目标是文件夹，无法写入')
        cur_mtime = p.stat().st_mtime
        if expected_mtime is not None and not force:
            try:
                if abs(cur_mtime - float(expected_mtime)) > 0.01:
                    raise NotesConflictError(cur_mtime, p.read_text(encoding='utf-8', errors='replace'))
            except (TypeError, ValueError):
                pass
    root_res = notes_root(create=True).resolve()
    p.parent.mkdir(parents=True, exist_ok=True)
    if not _notes_safe_in_root(p.parent, root_res):
        raise ValueError('父目录超出笔记目录')
    tmp = p.parent / f'.{p.name}.tmp-{secrets.token_hex(4)}'
    try:
        tmp.write_text(content, encoding='utf-8')
        os.replace(tmp, p)
    finally:
        if tmp.exists():
            try:
                tmp.unlink()
            except OSError:
                pass
    st = p.stat()
    return dict(ok=True, path=norm, mtime=st.st_mtime, size=st.st_size)


def notes_op(data):
    root = notes_root(create=True)
    root_res = root.resolve()
    op = (data.get('op') or '').strip()
    if op == 'create':
        raw = (data.get('path') or '').strip()
        if not raw:
            raise ValueError('请填写文件名')
        if not Path(raw).suffix:
            raw += '.md'
        p, norm = notes_resolve(raw, allow_missing=True)
        if p.suffix.lower() not in NOTE_EXT:
            raise ValueError('笔记文件名需以 .md 结尾')
        if p.exists():
            raise ValueError(f'笔记已存在：{norm}')
        p.parent.mkdir(parents=True, exist_ok=True)
        if not _notes_safe_in_root(p.parent, root_res):
            raise ValueError('父目录超出笔记目录')
        content = data.get('content')
        if not isinstance(content, str):
            content = f'# {p.stem}\n\n'
        p.write_text(content, encoding='utf-8')
        return dict(ok=True, path=norm, mtime=p.stat().st_mtime)
    if op == 'mkdir':
        p, norm = notes_resolve(data.get('path') or '', allow_missing=True)
        if p.exists():
            raise ValueError(f'已存在：{norm}')
        p.mkdir(parents=True, exist_ok=False)
        return dict(ok=True, path=norm)
    if op == 'rename':
        src, src_rel = notes_resolve(data.get('from') or '')
        to_raw = (data.get('to') or '').strip()
        if not to_raw:
            raise ValueError('请填写新名称')
        if src.is_file() and src.suffix.lower() in NOTE_EXT and not Path(to_raw).suffix:
            to_raw += src.suffix
        dst, dst_rel = notes_resolve(to_raw, allow_missing=True)
        if src.is_file() and dst.suffix.lower() not in NOTE_EXT:
            raise ValueError('笔记文件名需以 .md 结尾')
        if src == dst:
            return dict(ok=True, **{'from': src_rel, 'to': dst_rel})
        if src.is_dir() and src in dst.parents:
            raise ValueError('不能把文件夹移动到自己里面')
        if dst.exists():
            raise ValueError(f'目标已存在：{dst_rel}')
        dst.parent.mkdir(parents=True, exist_ok=True)
        if not _notes_safe_in_root(dst.parent, root_res):
            raise ValueError('目标目录超出笔记目录')
        src.rename(dst)
        return dict(ok=True, **{'from': src_rel, 'to': dst_rel})
    if op == 'delete':
        src, src_rel = notes_resolve(data.get('path') or '')
        trash = root / '.trash'
        trash.mkdir(parents=True, exist_ok=True)
        stamp = time.strftime('%Y%m%d-%H%M%S')
        flat = src_rel.replace('/', '__')
        dst = trash / f'{stamp}-{flat}'
        if dst.exists():
            dst = trash / f'{stamp}-{secrets.token_hex(2)}-{flat}'
        shutil.move(str(src), str(dst))
        return dict(ok=True, path=src_rel, trashed=str(dst.relative_to(root)))
    raise ValueError(f'不支持的操作：{op}')


def quote_name(name):
    from urllib.parse import quote
    return quote(name)


SECRET_DIRS = {'.ssh', '.git', '.gnupg', '.aws', '.docker', '.kube', '.config', '.password-store', '.env', '.secrets'}


def viewable(conn, p):
    home = Path.home()
    roots = [studio.HOME / 'uploads', studio.CONTENT, studio.CODE, Path(tempfile.gettempdir()), Path('/tmp'), Path('/private/tmp'),
             home / 'Desktop', home / 'Downloads', home / 'Pictures']
    roots += [Path(f['path']).expanduser() for f in studio.films(conn, include_archived=True) if f.get('path')]
    shots = home / '.gemini' / 'antigravity-cli' / 'brain'     # 其他 agent 的截图草稿：只给图片
    if p.suffix.lower() in ('.png', '.jpg', '.jpeg', '.gif', '.webp') and shots.exists() and shots.resolve() in p.parents:
        return True
    dots = [part for part in p.parts[:-1] if part.startswith('.') and part not in ('.mashu', '.claude-shots')]
    if dots and (studio.HOME / 'uploads').resolve() not in p.parents:
        media = (mimetypes.guess_type(p.name)[0] or '').startswith(('image/', 'video/'))
        if not media or any(d in SECRET_DIRS for d in dots):
            return False      # 点开头目录只给图片 / 视频（项目的 .cache、.local 截图），.ssh / .git 之类一律不给
    if p.name.startswith('.env') or p.suffix in ('.pem', '.key'):
        return False
    # 麻薯自己的运行状态目录（studio.json 里有网页令牌和各平台账号令牌、studio.db 等）不给看，
    # 只放行上传目录和功能工作区；否则远程只读用户经 /api/blob 就能拿走密钥（#41）
    state = studio.HOME.resolve()
    if (p == state or state in p.parents) and not any((state / d) in p.parents for d in ('uploads', 'worktrees')):
        return False
    return any(r.resolve() in p.parents for r in roots if r.exists())


def report_view(conn, r):
    """上报加上来源、路线、审批状态、文档、类型与过时分拣信息，给网页的卡片用。"""
    r['origin'] = ' · '.join(studio.report_origin(conn, r))
    r['route'] = json.loads(r['route'] or '[]')
    r['options'] = json.loads(r['options'] or '[]')
    r['meta'] = json.loads(r.get('meta') or '{}')
    r['meta'].pop('budget', None)       # token 预算已于 12-03 取消：旧开工卡上的预算字段不再透出
    r['required'] = studio.required_level(r)
    r['gate_label'] = studio.GATES.get(r['gate'] or '', r['gate'])
    r['msg_type'] = studio.infer_msg_type(r)
    r['msg_type_label'] = studio.MSG_TYPE_LABEL.get(r['msg_type'], r['msg_type'])
    r['superseded_by'] = studio.report_superseded_by(conn, r)
    r['stale_reason'] = studio.evaluate_stale(conn, r)
    ap = studio.one(conn, 'SELECT granted_at, expires_at, gate FROM approvals WHERE report_id=? ORDER BY id DESC LIMIT 1', r['id'])
    r['approval'] = ap
    f = studio.film(conn, r['film_id']) if r['film_id'] else None
    r['film_title'] = f['title'] if f else ''
    r['docs'] = studio.seq_docs(f, r['seq_key']) if f and r['seq_key'] else []
    if r['confirm_stage']:
        r['stage_label'] = studio.stage_text_of(studio.seq_state(f, r['seq_key']) if f and r['seq_key'] else None,
                                                r['confirm_stage'])
    return r


def library_root(conn, key):
    if key == 'memory':
        return studio.MEMORY
    if key == 'kmap':
        return studio.KMAP
    if key == 'playbooks':
        return studio.PLAYBOOKS
    if key == 'behaviors':
        return BEHAVIORS
    if key.startswith('film:'):
        return studio.film_docs(studio.require_film(conn, key.split(':', 1)[1]))
    if key.startswith('filmdocs:'):     # 项目自己的文档 / 知识地图：<工程>/docs/
        return Path(studio.require_film(conn, key.split(':', 1)[1])['path']) / 'docs'
    if key.startswith('filmpb:'):       # 项目专用工作流模板：<工程>/.mashu/playbooks/
        return studio.film_templates_dir(studio.require_film(conn, key.split(':', 1)[1]))
    if key.startswith('filmbh:'):       # 项目专用行为模板：<工程>/.mashu/playbooks/behaviors/
        return studio.film_templates_dir(studio.require_film(conn, key.split(':', 1)[1])) / 'behaviors'
    raise ValueError('未知资料目录')


def library(conn):
    """资料库目录树：麻薯的记忆、通用工作流模板、每部项目的 .mashu/（项目专用的工作流和行为模板单列在项目下）。"""
    def files(root, skip=('history',)):
        out = []
        if not root.is_dir():
            return out
        for p in sorted(root.rglob('*')):
            rel = p.relative_to(root)
            if p.is_file() and p.suffix in DOC_EXT and not (set(rel.parts) & set(skip)) and p.stat().st_size < 2_000_000:
                out.append(dict(path=str(rel), mtime=p.stat().st_mtime))
        return out
    # 按归属分区：麻薯自己的（mashu_studio 里）一块，每个项目一块（全在各自工程文件夹里），互不混放
    owners = [dict(key='mashu', title='麻薯', path=str(studio.CONTENT))]
    groups = [dict(key='memory', owner='mashu', title='记忆', files=files(studio.MEMORY)),
              dict(key='kmap', owner='mashu', title='知识地图（docs）', files=files(studio.KMAP, skip=('history', 'memory', 'reference'))),
              dict(key='playbooks', owner='mashu', title='通用工作流模板', files=files(studio.PLAYBOOKS, skip=('history', 'behaviors')))]
    scopes = behavior_scopes(conn)
    if scopes.get(''):
        groups.append(dict(key='behaviors', owner='mashu', title='通用行为模板', files=bh_files(scopes[''])))
    for f in studio.films(conn):
        studio.ensure_film_docs(f)
        o = f'film:{f["id"]}'
        owners.append(dict(key=o, title=f['title'], path=f['path'], film=f['id']))
        groups.append(dict(key=o, owner=o, title='项目资料（.mashu）', film=f['id'],
                           files=files(studio.film_docs(f), skip=('history', 'playbooks'))))
        pbs = [dict(path=p.name, mtime=p.stat().st_mtime) for p in sorted(studio.film_templates_dir(f).glob('*.json'))]
        if pbs:
            groups.append(dict(key=f'filmpb:{f["id"]}', owner=o, title='工作流模板', film=f['id'], files=pbs))
        if scopes.get(f['id']):
            groups.append(dict(key=f'filmbh:{f["id"]}', owner=o, title='行为模板', film=f['id'], files=bh_files(scopes[f['id']])))
        pdocs = Path(f['path']) / 'docs'
        if pdocs.resolve() != studio.KMAP.resolve():     # 麻薯电脑秘书的 docs 就是麻薯的知识地图，不重复列
            ds = [x for x in files(pdocs, skip=('history', 'node_modules')) if x['path'].endswith('.md')]
            if ds:
                groups.append(dict(key=f'filmdocs:{f["id"]}', owner=o, title='项目文档（docs）', film=f['id'], files=ds))
    return {'owners': owners, 'groups': groups, 'behaviors': scopes}


BEHAVIORS = studio.PLAYBOOKS / 'behaviors'     # 通用行为模板（目前没有；项目专用的在 <工程>/.mashu/playbooks/behaviors/）


def bh_files(idx):
    return [dict(path=f'{k}.md', title=v['title'], mtime=v['mtime']) for k, v in idx.items()]


def behavior_ids(v):
    """阶段的 behavior 字段：一个 id 或 id 列表。"""
    return [v] if isinstance(v, str) and v else [x for x in (v if isinstance(v, list) else []) if isinstance(x, str) and x]


def behavior_index(bdir, sources):
    """bdir 下的行为模板 → {id: {title, mtime, used: [{root, path, name, stage, stage_name}]}}。标题取 md 第一行 # 标题，
    去掉「行为模板：」和末尾的（id）；README 叫「对照表」。used 从 sources=[(资料库 root, path, 文件)] 的 stages[].behavior 反查。"""
    if not bdir.is_dir():
        return {}
    out = {}
    for p in sorted(bdir.glob('*.md'), key=lambda x: (x.stem != 'README', x.stem)):
        title = ''
        for line in p.read_text(errors='replace').splitlines():
            if line.startswith('# '):
                title = line[2:].strip()
                break
        title = re.sub(r'（[^（）]*）$|\([^()]*\)$', '', re.sub(r'^行为模板[：:]\s*', '', title)).strip()
        out[p.stem] = dict(title='对照表' if p.stem == 'README' else (title or p.stem), mtime=p.stat().st_mtime, used=[])
    for root, rel, pb in sources:
        try:
            data = json.loads(pb.read_text())
        except (OSError, ValueError):
            continue
        for i, st in enumerate(data.get('stages') or [], 1):
            for b in behavior_ids(st.get('behavior')):
                if b in out:
                    out[b]['used'].append(dict(root=root, path=rel, name=data.get('name') or pb.stem,
                                               stage=st.get('id') or i, stage_name=st.get('name', '')))
    return out


def behavior_scopes(conn):
    """行为模板按归属分：{'': 通用, 项目id: 该项目 .mashu/playbooks/behaviors/}；反查只看同一归属下的工作流。"""
    out = {'': behavior_index(BEHAVIORS, [('playbooks', p.name, p) for p in sorted(studio.PLAYBOOKS.glob('*.json'))])}
    for f in studio.films(conn):
        d = studio.film_templates_dir(f)
        out[f['id']] = behavior_index(d / 'behaviors', [(f'filmpb:{f["id"]}', p.name, p) for p in sorted(d.glob('*.json'))]
                                      + [(f'film:{f["id"]}', 'playbook.json', studio.film_docs(f) / 'playbook.json')])
    return {k: v for k, v in out.items() if v}


def add_behaviors(d, conn):
    """给 /api/state 补上行为模板：behaviors={归属('' 或项目id): {id: 标题}}，每个功能的 stage_defs[i].behavior=[id...]
    （功能状态文件不存 behavior，按它记的工作流 id 回工作流 JSON 里按阶段名对上；模板先找本项目的）。"""
    try:
        d['behaviors'] = {sc: {k: v['title'] for k, v in idx.items()} for sc, idx in behavior_scopes(conn).items()}
        cache = {}
        for f in d.get('films') or []:
            for s in f.get('sequences') or []:
                pid = (s.get('playbook') or {}).get('id') or ''
                ck = (f.get('id'), pid)
                if ck not in cache:
                    try:
                        cache[ck] = (studio.film_playbook(studio.film(conn, pid.split(':', 1)[1]))
                                     if pid.startswith('film:') else studio.load_template(pid, f)) if pid else {}
                    except (ValueError, OSError, TypeError, KeyError):
                        cache[ck] = {}
                st = cache[ck].get('stages') or []
                for i, sd in enumerate(s.get('stage_defs') or []):
                    m = st[i] if i < len(st) and st[i].get('name') == sd.get('name') else \
                        next((x for x in st if x.get('name') == sd.get('name')), {})
                    sd['behavior'] = behavior_ids(m.get('behavior'))
    except Exception:       # 行为模板只是展示，出错不影响状态接口
        traceback.print_exc()


def scheduler(interval, boot_wait=None, after_state_wait=None, stop=None):
    # #648：先等冷启动首条 /api/state 暖好 LAST_STATE（或超时）再跑首拍，避免重启刚起来时首拍占 Handler.lock 与冷启动撞锁
    # stop：测试用的停止信号。测试里起的调度线程必须能停，否则会在测试结束后拿真实 state 跑 tick（12-03 22:35 事故）。
    bw = SCHEDULER_BOOT_WAIT if boot_wait is None else float(boot_wait)
    aw = SCHEDULER_AFTER_STATE_WAIT if after_state_wait is None else float(after_state_wait)
    if bw > 0:
        if FIRST_STATE_READY.wait(timeout=bw) and aw > 0:
            time.sleep(aw)
    while not (stop and stop.is_set()):
        is_first = FIRST_TICK['start'] is None
        t_first = time.monotonic() if is_first else 0.0
        if is_first:
            FIRST_TICK['start'] = round(time.time(), 3)
        try:
            with _hold_lock('scheduler:first-tick' if is_first else 'scheduler:tick'):
                studio.tick(studio.db())
        except Exception:
            traceback.print_exc()
        finally:
            if is_first and FIRST_TICK['end'] is None:
                FIRST_TICK['end'] = round(time.time(), 3)
                FIRST_TICK['secs'] = round(time.monotonic() - t_first, 3)
        if stop is not None:
            if stop.wait(interval):
                break
        else:
            time.sleep(interval)


def main():
    p = argparse.ArgumentParser()
    p.add_argument('--port', type=int, default=None)
    p.add_argument('--interval', type=float, default=3.0)
    p.add_argument('--no-scheduler', action='store_true')
    args = p.parse_args()
    port = args.port or studio.cfg('port')
    Handler.token, Handler.port = load_token(), port
    studio.hooks_settings()
    studio.ensure_memory()
    if studio.is_official_install():      # git 钩子和主仓库共用：开发工作区和隔离服务不装
        try:
            studio.ensure_commit_trailer_hook()   # 麻薯会话里的提交自动带会话 trailer（#68）
        except Exception:
            pass
        try:
            import devpush
            if studio.is_git(studio.CONTENT):
                devpush.install_hook(studio.CONTENT)  # 推到 main 的只能是线上版本（#60 A / 自迭代 #128）
        except Exception:
            pass
    conn = studio.db()
    studio.ensure_agy_hooks(conn)
    for f in studio.films(conn):
        studio.ensure_film_docs(f)
    try:
        item_bots.sync_project_bots(conn)      # 项目下的 bot 登记成工作区 bot（只做一次，原文件不动）
    except Exception:
        traceback.print_exc()
    server = ThreadingHTTPServer(('127.0.0.1', port), Handler)
    server.daemon_threads = True
    threading.Thread(target=lambda: studio.prewarm_feature_commits(studio.db()), daemon=True, name='commits-prewarm').start()   # #53 #241：重启后第一次打开网页直接命中提交缓存
    if not args.no_scheduler:
        threading.Thread(target=scheduler, args=(args.interval,), daemon=True).start()
    print(f'Mashu 工作台：http://127.0.0.1:{port}/  （调度器{"关闭" if args.no_scheduler else "每 %.0fs 跑一轮" % args.interval}）', flush=True)
    server.serve_forever()


if __name__ == '__main__':
    main()
