"""最小 WebSocket（RFC 6455）实现：网关和设备 connector 共用，只依赖标准库。

只支持我们自己需要的部分：二进制 / 文本消息、分片重组、ping/pong、close。
不支持扩展（permessage-deflate 等）。
"""
import asyncio
import base64
import hashlib
import os
import struct
import time

GUID = '258EAFA5-E914-47DA-95CA-C5AB0DC85B11'

OP_CONT, OP_TEXT, OP_BIN, OP_CLOSE, OP_PING, OP_PONG = 0x0, 0x1, 0x2, 0x8, 0x9, 0xA

MAX_MESSAGE = 16 * 1024 * 1024


class WSClosed(Exception):
    pass


def accept_key(key):
    return base64.b64encode(hashlib.sha1((key + GUID).encode()).digest()).decode()


def new_client_key():
    return base64.b64encode(os.urandom(16)).decode()


def _mask(data, key):
    if not data:
        return data
    n = len(data)
    k = (key * (n // 4 + 1))[:n]
    return (int.from_bytes(data, 'big') ^ int.from_bytes(k, 'big')).to_bytes(n, 'big')


def encode_frame(opcode, payload=b'', mask=False, fin=True):
    head = bytearray([(0x80 if fin else 0) | opcode])
    n = len(payload)
    mbit = 0x80 if mask else 0
    if n < 126:
        head.append(mbit | n)
    elif n < 65536:
        head.append(mbit | 126)
        head += struct.pack('!H', n)
    else:
        head.append(mbit | 127)
        head += struct.pack('!Q', n)
    if mask:
        key = os.urandom(4)
        return bytes(head) + key + _mask(payload, key)
    return bytes(head) + payload


async def read_frame(reader, max_size=MAX_MESSAGE):
    b0, b1 = await reader.readexactly(2)
    fin = bool(b0 & 0x80)
    if b0 & 0x70:
        raise WSClosed('reserved bits set')
    opcode = b0 & 0x0F
    masked = bool(b1 & 0x80)
    n = b1 & 0x7F
    if n == 126:
        n = struct.unpack('!H', await reader.readexactly(2))[0]
    elif n == 127:
        n = struct.unpack('!Q', await reader.readexactly(8))[0]
    if n > max_size:
        raise WSClosed('frame too large')
    key = await reader.readexactly(4) if masked else None
    data = await reader.readexactly(n) if n else b''
    if masked:
        data = _mask(data, key)
    return fin, opcode, masked, data


class WSConn:
    """一条已经握手完成的 WebSocket 连接。client=True 时发出的帧带掩码，收到的帧不得带掩码（服务端反之）。"""

    def __init__(self, reader, writer, client):
        self.reader = reader
        self.writer = writer
        self.client = client
        self._wlock = asyncio.Lock()
        self.closed = False
        self.last_rx = time.monotonic()

    async def _send(self, opcode, payload):
        if self.closed and opcode != OP_CLOSE:
            raise WSClosed('closed')
        data = encode_frame(opcode, payload, mask=self.client)
        async with self._wlock:
            try:
                self.writer.write(data)
                await self.writer.drain()
            except (ConnectionError, RuntimeError) as exc:
                self.closed = True
                raise WSClosed(str(exc))

    async def send(self, data):
        if isinstance(data, str):
            await self._send(OP_TEXT, data.encode())
        else:
            await self._send(OP_BIN, bytes(data))

    async def ping(self, payload=b''):
        await self._send(OP_PING, payload)

    async def recv(self):
        """返回下一条完整消息（bytes 或 str）。对端关闭或连接断开抛 WSClosed。"""
        buf = bytearray()
        first_op = None
        while True:
            try:
                fin, op, masked, data = await read_frame(self.reader)
            except (asyncio.IncompleteReadError, ConnectionError) as exc:
                self.closed = True
                raise WSClosed(str(exc) or 'eof')
            self.last_rx = time.monotonic()
            if masked == self.client:
                # 服务端收到的帧必须带掩码，客户端收到的必须不带
                await self.close(1002)
                raise WSClosed('mask mismatch')
            if op == OP_PING:
                await self._send(OP_PONG, data)
                continue
            if op == OP_PONG:
                continue
            if op == OP_CLOSE:
                if not self.closed:
                    try:
                        await self._send(OP_CLOSE, data[:2])
                    except WSClosed:
                        pass
                self.closed = True
                raise WSClosed('closed by peer')
            if op in (OP_TEXT, OP_BIN):
                if first_op is not None:
                    raise WSClosed('unexpected new message')
                first_op = op
            elif op == OP_CONT:
                if first_op is None:
                    raise WSClosed('unexpected continuation')
            else:
                raise WSClosed(f'bad opcode {op}')
            buf += data
            if len(buf) > MAX_MESSAGE:
                raise WSClosed('message too large')
            if fin:
                return buf.decode() if first_op == OP_TEXT else bytes(buf)

    async def close(self, code=1000):
        if self.closed:
            return
        try:
            await self._send(OP_CLOSE, struct.pack('!H', code))
        except WSClosed:
            pass
        self.closed = True
        try:
            self.writer.close()
        except Exception:
            pass


async def client_handshake(reader, writer, host, path, headers=None):
    """在已打开的连接上做客户端握手。失败抛 WSClosed（带状态码文本）。"""
    key = new_client_key()
    lines = [f'GET {path} HTTP/1.1', f'Host: {host}', 'Upgrade: websocket', 'Connection: Upgrade',
             f'Sec-WebSocket-Key: {key}', 'Sec-WebSocket-Version: 13']
    for k, v in (headers or {}).items():
        lines.append(f'{k}: {v}')
    writer.write(('\r\n'.join(lines) + '\r\n\r\n').encode())
    await writer.drain()
    head = await reader.readuntil(b'\r\n\r\n')
    status_line, *rest = head.decode('latin-1').split('\r\n')
    parts = status_line.split(' ', 2)
    if len(parts) < 2 or parts[1] != '101':
        raise WSClosed(f'handshake rejected: {status_line.strip()}')
    hdr = {}
    for line in rest:
        if ':' in line:
            k, v = line.split(':', 1)
            hdr[k.strip().lower()] = v.strip()
    if hdr.get('sec-websocket-accept') != accept_key(key):
        raise WSClosed('bad accept key')
    return WSConn(reader, writer, client=True)
