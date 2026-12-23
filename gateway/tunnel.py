"""网关侧的设备隧道：每台在线设备一条 WebSocket，上面多路复用 HTTP 请求与 SSE 流。"""
import asyncio
import json
import time

from . import mux
from .wsproto import WSClosed


class TunnelError(Exception):
    pass


class Tunnel:
    def __init__(self, ws, device, timeout=60, ping_every=20, on_ctrl=None):
        self.ws = ws
        self.on_ctrl = on_ctrl       # 0 号流 CTRL 帧（#50 邮箱）：on_ctrl(tunnel, dict)，由网关异步处理
        self.device = device
        self.timeout = timeout
        self.ping_every = ping_every
        self.streams = {}
        self._next = 1
        self.hello = {}
        self.connected_at = time.time()
        self.last_rx = time.monotonic()
        self.closed = asyncio.Event()

    def _sid(self):
        for _ in range(1 << 16):
            sid = self._next
            self._next = self._next + 1 if self._next < 0xFFFFFFFF else 1
            if sid and sid not in self.streams:
                return sid
        raise TunnelError('too many streams')

    async def run(self):
        """读循环 + 心跳；返回即表示隧道已断。"""
        pinger = asyncio.ensure_future(self._pinger())
        try:
            while True:
                msg = await self.ws.recv()
                self.last_rx = time.monotonic()
                if isinstance(msg, str):
                    continue
                try:
                    sid, kind, payload = mux.unpack(msg)
                except ValueError:
                    continue
                if kind == mux.HELLO:
                    try:
                        self.hello = json.loads(payload or b'{}')
                    except ValueError:
                        pass
                    continue
                if kind == mux.CTRL and sid == 0:
                    self._ctrl(payload)
                    continue
                q = self.streams.get(sid)
                if q is not None:
                    if q.full():
                        # 慢浏览器不能挤满整条设备隧道。只丢弃超限的试玩流。
                        while not q.empty():
                            q.get_nowait()
                        q.put_nowait((mux.CANCEL, b'preview backlog'))
                        await self._cancel(sid)
                        continue
                    if kind == mux.CANCEL and q.maxsize:
                        while not q.empty():
                            q.get_nowait()
                    q.put_nowait((kind, payload))
        except WSClosed:
            pass
        finally:
            pinger.cancel()
            await self.ws.close()
            for q in list(self.streams.values()):
                if q.maxsize:
                    while not q.empty():
                        q.get_nowait()
                q.put_nowait((mux.CANCEL, b'tunnel closed'))
            self.closed.set()

    def _ctrl(self, payload):
        if not self.on_ctrl:
            return
        try:
            msg = json.loads(payload or b'{}')
        except ValueError:
            return
        if isinstance(msg, dict):
            self.on_ctrl(self, msg)

    def caps(self):
        caps = self.hello.get('caps') if isinstance(self.hello, dict) else None
        return set(caps) if isinstance(caps, list) else set()

    async def send_ctrl(self, msg):
        """发一帧连接级控制消息；隧道已断返回 False。"""
        if self.closed.is_set():
            return False
        try:
            await self.ws.send(mux.pack(0, mux.CTRL, msg))
            return True
        except WSClosed:
            return False

    async def _pinger(self):
        try:
            while True:
                await asyncio.sleep(min(self.ping_every, self.timeout / 3))
                if time.monotonic() - self.ws.last_rx > self.timeout:
                    await self.ws.close(1001)
                    # 读循环卡在 readexactly 上：关掉写端让它尽快醒来
                    try:
                        self.ws.writer.transport.abort()
                    except Exception:
                        pass
                    return
                await self.ws.ping()
        except (WSClosed, asyncio.CancelledError):
            pass

    async def close(self):
        await self.ws.close(1000)
        try:
            self.ws.writer.transport.abort()
        except Exception:
            pass

    async def request(self, method, target, headers, body, header_timeout=120):
        """发出一个请求，返回 (status, headers, 响应体异步迭代器)。"""
        meta = {'method': method, 'path': target, 'headers': headers}
        return await self._exchange(mux.REQ, meta, body, header_timeout)

    async def preview(self, pid, revision='', method='lookup', path='/', headers=()):
        if not getattr(self, 'verified', False) or 'preview1' not in self.caps():
            raise TunnelError('设备未启用试玩')
        meta = dict(id=pid, revision=revision, method=method, path=path, headers=headers)
        return await self._exchange(mux.PREVIEW, meta, b'', 15)

    async def _exchange(self, frame, request, body, header_timeout):
        if self.closed.is_set():
            raise TunnelError('设备离线')
        sid = self._sid()
        q = asyncio.Queue(maxsize=128 if frame in (mux.PREVIEW, mux.ORCA_HTTP, mux.ORCA_PAIR) else 0)
        self.streams[sid] = q
        try:
            await self.ws.send(mux.pack(sid, frame, request))
            if frame == mux.REQ:
                for c in mux.chunks(body):
                    await self.ws.send(mux.pack(sid, mux.REQ_BODY, c))
                await self.ws.send(mux.pack(sid, mux.REQ_END))
            try:
                kind, payload = await asyncio.wait_for(q.get(), header_timeout)
            except asyncio.TimeoutError:
                await self._cancel(sid)
                raise TunnelError('设备响应超时')
            if kind != mux.RES:
                self.streams.pop(sid, None)
                raise TunnelError((payload or b'').decode('utf-8', 'replace') or '设备取消了请求')
            meta = json.loads(payload)
            if frame == mux.PREVIEW and request['method'] == 'lookup':
                self.streams.pop(sid, None)
                return meta.get('info')
        except asyncio.CancelledError:
            await self._cancel(sid)
            raise
        except WSClosed:
            self.streams.pop(sid, None)
            raise TunnelError('设备连接断开')
        except BaseException:
            self.streams.pop(sid, None)
            raise
        return int(meta.get('status', 502)), [tuple(h) for h in meta.get('headers', [])], _Body(self, sid, q)

    async def _cancel(self, sid):
        self.streams.pop(sid, None)
        try:
            await self.ws.send(mux.pack(sid, mux.CANCEL))
        except WSClosed:
            pass


class _Body:
    """响应体迭代器；提前 aclose() 时通知设备取消（浏览器关掉 SSE 页面时用）。"""

    def __init__(self, tunnel, sid, q):
        self.tunnel = tunnel
        self.sid = sid
        self.q = q
        self.done = False

    def __aiter__(self):
        return self

    async def __anext__(self):
        if self.done:
            raise StopAsyncIteration
        kind, payload = await self.q.get()
        if kind == mux.RES_BODY:
            return payload
        self.done = True
        self.tunnel.streams.pop(self.sid, None)
        if kind == mux.RES_END:
            raise StopAsyncIteration
        raise TunnelError('设备中断了响应')

    async def aclose(self):
        if not self.done:
            self.done = True
            await self.tunnel._cancel(self.sid)


class Hub:
    """device_id → 当前隧道。同一设备重连时顶掉旧连接。"""

    def __init__(self):
        self.tunnels = {}

    def get(self, did):
        t = self.tunnels.get(did)
        return t if t and not t.closed.is_set() else None

    def online(self, did):
        return self.get(did) is not None

    async def attach(self, did, tunnel):
        old = self.tunnels.get(did)
        self.tunnels[did] = tunnel
        if old and old is not tunnel:
            await old.close()

    def detach(self, did, tunnel):
        if self.tunnels.get(did) is tunnel:
            del self.tunnels[did]

    async def drop(self, did):
        t = self.tunnels.pop(did, None)
        if t:
            await t.close()

    async def close_all(self, timeout=2.0):
        """停服务时用：断开所有设备隧道（设备 connector 会自动重连到新进程）。"""
        tunnels = list(self.tunnels.values())
        self.tunnels.clear()
        if not tunnels:
            return
        try:
            await asyncio.wait_for(asyncio.gather(*(t.close() for t in tunnels), return_exceptions=True), timeout)
        except asyncio.TimeoutError:
            pass
        for t in tunnels:             # 关闭帧没发出去（对端不读）也要断：直接掐掉传输层
            try:
                t.ws.writer.transport.abort()
            except Exception:
                pass
