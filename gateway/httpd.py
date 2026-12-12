"""最小 asyncio HTTP/1.1 服务端：网关只跑在 Caddy 后面（127.0.0.1），所以只实现网关需要的部分。

- 请求体：Content-Length 或 chunked，按路由给的上限读完再交给处理函数（超限 413）。
- 响应体：bytes（带 Content-Length），或异步迭代器（流式；没给 Content-Length 就用 chunked，SSE 走这条）。
- 流式响应期间客户端断开，会 aclose() 迭代器，让上游（设备）及时收到取消。
- WebSocket 升级：处理函数返回 UPGRADED，表示连接已被接管。
- 关闭（close）：Python 3.12 起 asyncio 的 wait_closed() 要等所有连接结束，空闲长连接、设备隧道、SSE 不断就一直等
  （systemd 90 秒后强杀）。所以 close() 自己记着每条连接：先停止接新连接、立刻断空闲连接、调 on_close（关隧道），
  在途请求给 grace 秒收尾，到点全部强断。
"""
import asyncio
import json
from urllib.parse import parse_qs, urlsplit

HEADER_LIMIT = 64 * 1024
IDLE_TIMEOUT = 75
DRAIN_LIMIT = 256 * 1024 * 1024
UPGRADED = object()

REASONS = {200: 'OK', 204: 'No Content', 301: 'Moved Permanently', 302: 'Found', 303: 'See Other', 304: 'Not Modified',
           400: 'Bad Request', 401: 'Unauthorized', 403: 'Forbidden', 404: 'Not Found', 405: 'Method Not Allowed',
           409: 'Conflict', 413: 'Payload Too Large', 429: 'Too Many Requests', 431: 'Request Header Fields Too Large',
           500: 'Internal Server Error', 502: 'Bad Gateway', 503: 'Service Unavailable', 504: 'Gateway Timeout',
           101: 'Switching Protocols'}


class HTTPError(Exception):
    def __init__(self, status, msg=''):
        super().__init__(msg or REASONS.get(status, ''))
        self.status = status


class Request:
    def __init__(self, method, target, version, headers, peer):
        self.method = method
        self.target = target
        self.version = version
        self.headers = headers                     # [(name, value)] 原样顺序
        self.h = {}
        for k, v in headers:
            lk = k.lower()
            self.h[lk] = f'{self.h[lk]}, {v}' if lk in self.h and lk != 'cookie' else (
                f'{self.h[lk]}; {v}' if lk in self.h else v)
        parts = urlsplit(target)
        self.path = parts.path or '/'
        self.query_string = parts.query
        self.query = {k: v[0] for k, v in parse_qs(parts.query).items()}
        self.peer = peer
        self.client_ip = peer
        self.body = b''
        self.reader = None
        self.writer = None

    @property
    def host(self):
        return (self.h.get('host') or '').strip().lower()

    @property
    def hostname(self):
        h = self.host
        if h.startswith('['):
            return h.split(']')[0] + ']'
        return h.rsplit(':', 1)[0] if ':' in h else h

    def cookies(self):
        out = {}
        for part in (self.h.get('cookie') or '').split(';'):
            if '=' in part:
                k, v = part.split('=', 1)
                out.setdefault(k.strip(), v.strip())
        return out

    def json(self):
        if not self.body:
            return {}
        try:
            data = json.loads(self.body)
        except ValueError:
            raise HTTPError(400, 'JSON 格式不对')
        if not isinstance(data, dict):
            raise HTTPError(400, 'JSON 需要是对象')
        return data


class Response:
    def __init__(self, status=200, body=b'', headers=None, ctype=None):
        self.status = status
        self.headers = list(headers or [])
        if ctype:
            self.headers.append(('Content-Type', ctype))
        self.body = body.encode() if isinstance(body, str) else body

    def header(self, name):
        for k, v in self.headers:
            if k.lower() == name.lower():
                return v
        return None


def json_response(data, status=200, headers=None):
    return Response(status, json.dumps(data, ensure_ascii=False).encode(), headers,
                    ctype='application/json; charset=utf-8')


def html_response(text, status=200, headers=None):
    return Response(status, text, headers, ctype='text/html; charset=utf-8')


def redirect(location, status=302, headers=None):
    return Response(status, b'', [('Location', location)] + list(headers or []))


async def _read_head(reader):
    try:
        head = await reader.readuntil(b'\r\n\r\n')
    except asyncio.LimitOverrunError:
        raise HTTPError(431)
    lines = head.decode('latin-1').split('\r\n')
    try:
        method, target, version = lines[0].split(' ')
    except ValueError:
        raise HTTPError(400, 'bad request line')
    if not version.startswith('HTTP/1.'):
        raise HTTPError(400, 'bad version')
    headers = []
    for line in lines[1:]:
        if not line:
            continue
        if ':' not in line or line[0] in ' \t':
            raise HTTPError(400, 'bad header')
        k, v = line.split(':', 1)
        headers.append((k.strip(), v.strip()))
    return method.upper(), target, version, headers


async def _read_body(reader, req, limit):
    te = (req.h.get('transfer-encoding') or '').lower()
    if 'chunked' in te:
        buf = bytearray()
        while True:
            line = await reader.readuntil(b'\r\n')
            size = int(line.split(b';')[0].strip() or b'0', 16)
            if size == 0:
                while (await reader.readuntil(b'\r\n')) != b'\r\n':
                    pass
                break
            if len(buf) + size > limit:
                raise HTTPError(413)
            buf += await reader.readexactly(size)
            await reader.readexactly(2)
        return bytes(buf)
    try:
        n = int(req.h.get('content-length') or 0)
    except ValueError:
        raise HTTPError(400, 'bad content-length')
    if n < 0:
        raise HTTPError(400, 'bad content-length')
    if n > limit:
        # 先把多余的请求体读掉再回 413，客户端（浏览器 / Caddy）才能收到响应而不是连接被重置
        left = min(n, DRAIN_LIMIT)
        while left > 0:
            got = await reader.read(min(left, 1 << 16))
            if not got:
                break
            left -= len(got)
        raise HTTPError(413, f'请求体超过 {limit // (1024 * 1024)} MB 上限')
    return await reader.readexactly(n) if n else b''


def _status_line(status):
    return f'HTTP/1.1 {status} {REASONS.get(status, "Status")}\r\n'


async def _write_response(writer, reader, req, resp):
    """写响应。返回 True 表示连接还能复用。"""
    head_only = req is not None and req.method == 'HEAD'
    headers = [(k, v) for k, v in resp.headers if k.lower() not in ('content-length', 'transfer-encoding', 'connection')]
    streaming = not isinstance(resp.body, (bytes, bytearray))
    clen = resp.header('content-length') if streaming else None
    keep = req is not None and (req.h.get('connection') or '').lower() != 'close' and req.version == 'HTTP/1.1'
    no_body = resp.status in (204, 304) or 100 <= resp.status < 200
    if not streaming:
        if not no_body:
            headers.append(('Content-Length', str(len(resp.body))))
    elif clen is not None:
        headers.append(('Content-Length', clen))
    elif not no_body:
        headers.append(('Transfer-Encoding', 'chunked'))
    headers.append(('Connection', 'keep-alive' if keep else 'close'))
    out = _status_line(resp.status) + ''.join(f'{k}: {v}\r\n' for k, v in headers) + '\r\n'
    writer.write(out.encode('latin-1', 'replace'))
    if not streaming:
        if not head_only and not no_body:
            writer.write(resp.body)
        await writer.drain()
        return keep
    body = resp.body
    chunked = clen is None and not no_body
    # 流式期间盯着客户端：读到 EOF 说明浏览器（或 Caddy）断开，提前结束让上游取消
    eof = asyncio.ensure_future(reader.read(1)) if reader is not None else None
    try:
        ok = await _send_stream(writer, body, chunked, clen, head_only or no_body, eof)
    except Exception:
        ok = False
    finally:
        aclose = getattr(body, 'aclose', None)
        if aclose:
            try:
                await aclose()
            except Exception:
                pass
    # 必须等监视任务真正结束再返回：否则 _conn 马上读下一个请求头，会撞上 reader 上还挂着的等待者
    # （RuntimeError: readuntil() called while another coroutine is already waiting）
    watch_ok = await _stop_watch(eof)
    return keep and ok and watch_ok


async def _send_stream(writer, body, chunked, clen, skip_body, eof):
    """发送流式响应体。返回 True 表示完整发完、客户端仍在。"""
    sent = 0
    await writer.drain()
    if skip_body:
        return True
    it = body.__aiter__()
    while True:
        nxt = asyncio.ensure_future(it.__anext__())
        waits = {nxt} | ({eof} if eof else set())
        done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        if nxt not in done:
            nxt.cancel()
            try:
                await nxt
            except (asyncio.CancelledError, StopAsyncIteration, Exception):
                pass
            return False
        try:
            chunk = nxt.result()
        except StopAsyncIteration:
            break
        if not chunk:
            continue
        sent += len(chunk)
        writer.write(f'{len(chunk):X}\r\n'.encode() + chunk + b'\r\n' if chunked else chunk)
        await writer.drain()
    if chunked:
        writer.write(b'0\r\n\r\n')
        await writer.drain()
    elif clen is not None and sent != int(clen):
        return False
    return eof is None or not eof.done()


async def _stop_watch(eof):
    """停掉客户端断开监视，等它结束。返回连接是否还能复用（没读到字节、也没读到 EOF）。"""
    if eof is None:
        return True
    if not eof.done():
        eof.cancel()
    try:
        await eof
    except asyncio.CancelledError:
        return True          # 监视任务被取消，没读走任何数据
    except Exception:
        return False         # 读时出错，连接不能再用
    return False             # 读到了字节或 EOF：不能再复用


class Server:
    """app 需要提供：async handle(req) -> Response | UPGRADED；body_limit(req) -> int；可选 client_ip(req)。"""

    def __init__(self, app, host='127.0.0.1', port=8780):
        self.app = app
        self.host = host
        self.port = port
        self.server = None
        self.closing = False
        self._conns = {}             # 处理任务 → {'writer', 'busy'}；busy=False 表示在等下一个请求头（空闲）

    async def start(self):
        self.server = await asyncio.start_server(self._conn, self.host, self.port, limit=HEADER_LIMIT)
        self.port = self.server.sockets[0].getsockname()[1]
        return self

    async def close(self, grace=3.0, on_close=None):
        """停服务：不再接新连接 → 断空闲连接 → on_close()（例如关掉所有设备隧道）→ 在途请求最多再等 grace 秒 → 强断剩下的。"""
        if not self.server:
            return
        self.closing = True
        self.server.close()
        for st in list(self._conns.values()):
            if not st['busy']:
                _abort(st['writer'])
        loop = asyncio.get_running_loop()
        deadline = loop.time() + grace          # 整个收尾共用一个截止时间：最坏 grace + 1.5 秒
        if on_close is not None:
            try:
                await asyncio.wait_for(on_close(), grace)
            except Exception:
                pass
        pending = list(self._conns)
        if pending:
            await asyncio.wait(pending, timeout=max(0.0, deadline - loop.time()))
        left = list(self._conns.items())
        for task, st in left:
            _abort(st['writer'])
            task.cancel()
        if left:
            await asyncio.wait([t for t, _ in left], timeout=1)
        try:
            await asyncio.wait_for(self.server.wait_closed(), 0.5)
        except (asyncio.TimeoutError, Exception):
            pass

    async def _conn(self, reader, writer):
        peer = (writer.get_extra_info('peername') or ('', 0))[0]
        task = asyncio.current_task()
        st = {'writer': writer, 'busy': False}
        self._conns[task] = st
        if self.closing:
            _abort(writer)
        try:
            while True:
                st['busy'] = False
                if self.closing:
                    return
                try:
                    method, target, version, headers = await asyncio.wait_for(_read_head(reader), IDLE_TIMEOUT)
                except (asyncio.TimeoutError, asyncio.IncompleteReadError, ConnectionError):
                    return
                except HTTPError as exc:
                    await _write_response(writer, None, None, Response(exc.status, str(exc), ctype='text/plain; charset=utf-8'))
                    return
                st['busy'] = True
                req = Request(method, target, version, headers, peer)
                req.reader, req.writer = reader, writer
                if hasattr(self.app, 'client_ip'):
                    req.client_ip = self.app.client_ip(req)
                try:
                    # 请求体一律按 Content-Length / chunked 读完（WebSocket 握手本来就没有请求体）。
                    # 以前带 Upgrade: websocket 的请求不读请求体，剩下的字节会被当成下一个请求解析：
                    # 那个「请求」来自反代（受信来源），X-Forwarded-For 任意填，能绕过按 IP 的限速。
                    req.body = await asyncio.wait_for(_read_body(reader, req, self.app.body_limit(req)), 300)
                    resp = await self.app.handle(req)
                except HTTPError as exc:
                    resp = json_response({'error': str(exc)}, exc.status)
                    resp.headers.append(('Connection', 'close'))
                    req.h['connection'] = 'close'
                except (asyncio.IncompleteReadError, asyncio.TimeoutError, ConnectionError):
                    return
                if resp is UPGRADED:
                    return
                if self.closing:
                    req.h['connection'] = 'close'       # 正在停服务：这个响应发完就断，不再复用
                keep = await _write_response(writer, reader, req, resp)
                if not keep:
                    return
        except asyncio.CancelledError:
            pass
        except Exception:
            import traceback
            traceback.print_exc()
        finally:
            self._conns.pop(task, None)
            try:
                writer.close()
            except Exception:
                pass


def _abort(writer):
    try:
        writer.transport.abort()
    except Exception:
        pass
