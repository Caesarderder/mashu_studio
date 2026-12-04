"""设备侧 connector：主动外连网关的 WebSocket，把网关发来的请求转给本机麻薯网页服务（默认 127.0.0.1:8770），
响应（含 SSE 长连接）分块回传。断线后指数退避重连（上限 20 秒）。只用标准库。
"""
import asyncio
import json
import os
import random
import ssl
import time
from pathlib import Path
from urllib.parse import urlsplit

from gateway import mux
from gateway.wsproto import WSClosed, client_handshake

VERSION = 'mashu-connector/1'
MAX_BACKOFF = 20


def ssl_context(cafile=None):
    ctx = ssl.create_default_context(cafile=cafile)
    if not cafile and not ctx.get_ca_certs() and ctx.cert_store_stats().get('x509_ca', 0) == 0:
        # pyenv / python.org 的 Python 在 macOS 上常常没有系统根证书，退到系统自带的证书包
        for f in ('/etc/ssl/cert.pem', '/usr/local/etc/openssl/cert.pem', '/opt/homebrew/etc/openssl@3/cert.pem'):
            if os.path.exists(f):
                ctx.load_verify_locations(f)
                break
    return ctx


class _Stream:
    __slots__ = ('meta', 'body', 'task')

    def __init__(self, meta):
        self.meta = meta
        self.body = bytearray()
        self.task = None


class Connector:
    def __init__(self, gateway, key, target='127.0.0.1:8770', status_file=None, cafile=None, ping_every=20,
                 timeout=60, log=print, host_header=None):
        self.gateway = gateway.rstrip('/')
        self.key = key
        host, _, port = target.rpartition(':')
        self.target_host, self.target_port = host or '127.0.0.1', int(port or 8770)
        self.status_file = Path(status_file) if status_file else None
        self.cafile = cafile
        self.ping_every = ping_every
        self.timeout = timeout
        self.log = log
        self.host_header = host_header
        self.ws = None
        self.streams = {}
        self.stopping = False
        self.connected = asyncio.Event()
        self.state = {'connected': False, 'since': None, 'last_error': '', 'gateway': self.gateway,
                      'target': f'{self.target_host}:{self.target_port}', 'pid': os.getpid(), 'reconnects': 0}

    # ---------- 状态文件 ----------
    def _status(self, **kw):
        self.state.update(kw, updated=time.time())
        if self.status_file:
            try:
                tmp = self.status_file.with_suffix('.tmp')
                tmp.write_text(json.dumps(self.state, ensure_ascii=False))
                os.replace(tmp, self.status_file)
            except OSError:
                pass

    # ---------- 主循环 ----------
    async def run_forever(self):
        backoff = 1
        while not self.stopping:
            started = time.monotonic()
            try:
                await self.connect_once()
                err = '连接断开'
            except WSClosed as exc:
                err = str(exc)
            except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError, ValueError) as exc:
                err = f'{type(exc).__name__}: {exc}'
            if self.stopping:
                break
            if time.monotonic() - started > 30:
                backoff = 1       # 连上过一段时间，重新从 1 秒退避
            wait = min(MAX_BACKOFF, backoff) * (0.7 + 0.6 * random.random())
            self._status(connected=False, last_error=err, reconnects=self.state['reconnects'] + 1)
            self.log(f'[connector] 断开：{err}；{wait:.1f} 秒后重连')
            await asyncio.sleep(wait)
            backoff = min(MAX_BACKOFF, backoff * 2)

    async def stop(self):
        self.stopping = True
        if self.ws:
            await self.ws.close()
            try:
                self.ws.writer.transport.abort()
            except Exception:
                pass

    async def connect_once(self):
        u = urlsplit(self.gateway)
        tls = u.scheme in ('https', 'wss')
        host = u.hostname
        port = u.port or (443 if tls else 80)
        reader, writer = await asyncio.wait_for(
            asyncio.open_connection(host, port, ssl=ssl_context(self.cafile) if tls else None,
                                    server_hostname=host if tls else None, limit=1 << 20), 20)
        host_header = self.host_header or u.netloc.split('@')[-1]
        try:
            ws = await asyncio.wait_for(client_handshake(
                reader, writer, host_header, (u.path.rstrip('/') or '') + '/device/connect',
                {'Authorization': f'Bearer {self.key}', 'User-Agent': VERSION}), 20)
        except BaseException:
            writer.close()
            raise
        self.ws = ws
        await ws.send(mux.pack(0, mux.HELLO, {'version': mux.PROTOCOL_VERSION, 'connector': VERSION}))
        self._status(connected=True, since=time.time(), last_error='')
        self.connected.set()
        self.log(f'[connector] 已连上 {self.gateway}')
        pinger = asyncio.ensure_future(self._pinger(ws))
        try:
            while True:
                msg = await ws.recv()
                if isinstance(msg, str):
                    continue
                try:
                    sid, kind, payload = mux.unpack(msg)
                except ValueError:
                    continue
                self._dispatch(ws, sid, kind, payload)
        finally:
            pinger.cancel()
            self.connected.clear()
            for st in list(self.streams.values()):
                if st.task:
                    st.task.cancel()
            self.streams.clear()
            await ws.close()
            try:
                writer.transport.abort()
            except Exception:
                pass

    async def _pinger(self, ws):
        try:
            while True:
                await asyncio.sleep(self.ping_every)
                if time.monotonic() - ws.last_rx > self.timeout:
                    self.log('[connector] 网关超时无响应，重连')
                    ws.writer.transport.abort()
                    return
                await ws.ping()
        except (WSClosed, asyncio.CancelledError):
            pass

    def _dispatch(self, ws, sid, kind, payload):
        if kind == mux.REQ:
            try:
                self.streams[sid] = _Stream(json.loads(payload))
            except ValueError:
                pass
        elif kind == mux.REQ_BODY:
            st = self.streams.get(sid)
            if st is not None:
                st.body += payload
        elif kind == mux.REQ_END:
            st = self.streams.get(sid)
            if st is not None and st.task is None:
                st.task = asyncio.ensure_future(self._serve(ws, sid, st))
        elif kind == mux.CANCEL:
            st = self.streams.pop(sid, None)
            if st is not None and st.task:
                st.task.cancel()

    # ---------- 转发到本机 ----------
    async def _serve(self, ws, sid, st):
        sent_head = False
        writer = None
        try:
            meta = st.meta
            method = str(meta.get('method') or 'GET').upper()
            path = str(meta.get('path') or '/')
            if not path.startswith('/'):
                raise ValueError('bad path')
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(self.target_host, self.target_port, limit=1 << 20), 10)
            lines = [f'{method} {path} HTTP/1.1', f'Host: {self.target_host}:{self.target_port}', 'Connection: close']
            for k, v in meta.get('headers') or []:
                lk = str(k).lower()
                if lk in mux.HOP_BY_HOP or lk in ('host', 'content-length') or '\n' in str(v) or '\r' in str(v):
                    continue
                lines.append(f'{k}: {v}')
            if st.body or method in ('POST', 'PUT', 'PATCH'):
                lines.append(f'Content-Length: {len(st.body)}')
            writer.write(('\r\n'.join(lines) + '\r\n\r\n').encode('latin-1', 'replace') + bytes(st.body))
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 120)
            status_line, *hl = head.decode('latin-1').split('\r\n')
            status = int(status_line.split(' ')[1])
            headers = []
            for line in hl:
                if ':' in line:
                    k, v = line.split(':', 1)
                    headers.append((k.strip(), v.strip()))
            hmap = {k.lower(): v for k, v in headers}
            out = [[k, v] for k, v in headers if k.lower() not in mux.HOP_BY_HOP]
            await ws.send(mux.pack(sid, mux.RES, {'status': status, 'headers': out}))
            sent_head = True
            if method == 'HEAD' or status in (204, 304) or 100 <= status < 200:
                pass
            elif 'chunked' in (hmap.get('transfer-encoding') or '').lower():
                while True:
                    size = int((await reader.readuntil(b'\r\n')).split(b';')[0].strip() or b'0', 16)
                    if size == 0:
                        break
                    data = await reader.readexactly(size)
                    await reader.readexactly(2)
                    for c in mux.chunks(data):
                        await ws.send(mux.pack(sid, mux.RES_BODY, c))
            elif 'content-length' in hmap:
                left = int(hmap['content-length'])
                while left > 0:
                    data = await reader.read(min(left, mux.CHUNK))
                    if not data:
                        raise ConnectionError('本机响应提前结束')
                    left -= len(data)
                    await ws.send(mux.pack(sid, mux.RES_BODY, data))
            else:
                while True:          # 没有长度：读到连接关闭（SSE 走这里，逐块推）
                    data = await reader.read(mux.CHUNK)
                    if not data:
                        break
                    await ws.send(mux.pack(sid, mux.RES_BODY, data))
            await ws.send(mux.pack(sid, mux.RES_END))
        except asyncio.CancelledError:
            pass
        except WSClosed:
            pass
        except Exception as exc:
            try:
                if not sent_head:
                    msg = f'本机麻薯不可用：{type(exc).__name__}: {exc}'.encode()
                    await ws.send(mux.pack(sid, mux.RES, {'status': 502, 'headers': [['Content-Type', 'text/plain; charset=utf-8'],
                                                                                    ['Content-Length', str(len(msg))]]}))
                    await ws.send(mux.pack(sid, mux.RES_BODY, msg))
                    await ws.send(mux.pack(sid, mux.RES_END))
                else:
                    await ws.send(mux.pack(sid, mux.CANCEL, str(exc).encode()))
            except WSClosed:
                pass
        finally:
            self.streams.pop(sid, None)
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
