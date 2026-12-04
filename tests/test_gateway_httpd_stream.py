"""网关 HTTP 层：流式响应结束后，同一条 keep-alive 连接上的下一个请求要能正常读到。

回归：流式响应期间 _write_response 起了一个 reader.read(1) 盯客户端断开；正常结束时它还没完成，
之前只 cancel() 不等待，下一轮 _read_head 就撞上 readuntil() 的并发等待报错，连接被掐断。

  python3 -m unittest discover -s tests -p "test_gateway_httpd_stream.py"
"""
import asyncio
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from gateway.httpd import Response, Server  # noqa: E402


class _App:
    def body_limit(self, req):
        return 1 << 20

    async def handle(self, req):
        if req.target == '/stream':
            async def gen():
                for _ in range(3):
                    yield b'x' * 10
                    await asyncio.sleep(0.01)
            return Response(200, gen(), ctype='text/plain; charset=utf-8')
        return Response(200, b'ok', ctype='text/plain; charset=utf-8')


async def _read_chunked_body(reader):
    data = b''
    while not data.endswith(b'0\r\n\r\n'):
        part = await asyncio.wait_for(reader.read(4096), 5)
        if not part:
            break
        data += part
    return data


async def _scenario(repeat):
    srv = await Server(_App(), '127.0.0.1', 0).start()
    try:
        reader, writer = await asyncio.open_connection('127.0.0.1', srv.port)
        for _ in range(repeat):
            # 第一次：流式响应（分块），读完整个响应体
            writer.write(b'GET /stream HTTP/1.1\r\nHost: t\r\n\r\n')
            await writer.drain()
            head = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            assert b'200 OK' in head and b'chunked' in head.lower(), head
            body = await _read_chunked_body(reader)
            assert body.endswith(b'0\r\n\r\n'), body[-20:]
            # 第二次：同一连接上的普通请求，必须还能拿到 200 和 ok
            writer.write(b'GET /ok HTTP/1.1\r\nHost: t\r\n\r\n')
            await writer.drain()
            head2 = await asyncio.wait_for(reader.readuntil(b'\r\n\r\n'), 5)
            assert b'200 OK' in head2, head2
            clen = int([l.split(b':', 1)[1] for l in head2.split(b'\r\n') if l.lower().startswith(b'content-length')][0])
            assert await asyncio.wait_for(reader.readexactly(clen), 5) == b'ok'
        writer.close()
    finally:
        await srv.close()


class StreamThenNextRequestTest(unittest.TestCase):
    def test_keepalive_after_stream_reads_next_request(self):
        for _ in range(5):          # 竞态，多跑几次
            asyncio.run(_scenario(repeat=1))

    def test_two_streams_on_one_connection(self):
        asyncio.run(_scenario(repeat=2))


class _FakeWriter:
    def __init__(self):
        self.buf = b''

    def write(self, data):
        self.buf += data

    async def drain(self):
        return None


class StreamWatcherTest(unittest.TestCase):
    """直接验证根因：流式响应返回 keep-alive 之前，reader 上不能还挂着监视任务的等待者。
    修复前 eof 只 cancel() 不等待，reader._waiter 仍指向它，下一次 readuntil 就会报 RuntimeError。"""

    def test_no_pending_reader_waiter_after_stream_keepalive(self):
        from gateway.httpd import Request, _write_response

        async def scenario():
            reader = asyncio.StreamReader()          # 没有数据、没有 EOF：监视任务会一直挂着
            req = Request('GET', '/s', 'HTTP/1.1', [('Host', 't')], '127.0.0.1')
            resp = Response(200, _gen(), ctype='text/plain; charset=utf-8')
            writer = _FakeWriter()
            keep = await _write_response(writer, reader, req, resp)
            self.assertTrue(keep)
            self.assertIsNone(reader._waiter, '监视任务结束后 reader 上不应残留等待者')
            # 紧接着读下一个请求头不能报 RuntimeError
            reader.feed_data(b'GET /next HTTP/1.1\r\n\r\n')
            head = await reader.readuntil(b'\r\n\r\n')
            self.assertIn(b'/next', head)

        asyncio.run(scenario())


async def _gen():
    for chunk in (b'a', b'b'):
        yield chunk
        await asyncio.sleep(0)


if __name__ == '__main__':
    unittest.main()
