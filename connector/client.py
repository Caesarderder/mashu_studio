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

from gateway import mux, preview_policy as policy
from gateway.wsproto import WSClosed, client_handshake

from . import mailbox
from .preview import Registry

VERSION = 'mashu-connector/1'
MAX_BACKOFF = 20
REPO = Path(__file__).resolve().parent.parent
MAIL_HELLO_WAIT = 5.0       # 连上后这么久没收到网关的邮箱 hello：当作老网关，不支持跨设备消息
MAIL_POLL = 0.5             # 看 outbox 有没有新消息的间隔
MAIL_FALLBACK = 180.0       # 兜底拉取 / 刷新可发设备的间隔（防 wake 丢了）
MAIL_REQ_TIMEOUT = 15.0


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
                 timeout=60, log=print, host_header=None, mail_home=None, ingest_cmd=None, mail_fallback=MAIL_FALLBACK,
                 device=None, gateway_origin=None):
        self.gateway = gateway.rstrip('/')
        # #50 签名前核对挑战用：本机注册的设备名、注册时网关自报的地址（老注册信息没有就首次见到时记住）
        self.device_name = device
        self.gateway_origin = gateway_origin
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
        # #50 设备签名与邮箱：mail_home 是 ~/.mashu-remote（放私钥、outbox / inbox）；不给就和老版本一样只做网页转发
        self.mail_home = Path(mail_home) if mail_home else None
        self.previews = Registry(self.mail_home, key, self.target_port) if self.mail_home else None
        self.seed = mailbox.load_or_create_key(self.mail_home) if self.mail_home else None
        self.mail = mailbox.MailStore(self.mail_home) if self.mail_home else None
        self.ingest_cmd = ingest_cmd if ingest_cmd is not None else (
            [str(REPO / 'bin' / 'mashu'), 'mail-ingest'] if self.mail_home else None)
        self.mail_fallback = mail_fallback
        self.gw_mail = False
        self.mail_info = {}
        self._rid = 0
        self._waiters = {}
        self._kick = None
        self._pull_due = True
        self._refresh_due = True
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
        self.gw_mail = False
        self._kick = asyncio.Event()
        self._pull_due = True
        self._refresh_due = True
        caps = ['mail1', 'sig1', 'preview1'] if self.seed else []
        await ws.send(mux.pack(0, mux.HELLO, {'version': mux.PROTOCOL_VERSION, 'connector': VERSION, 'caps': caps}))
        self._status(connected=True, since=time.time(), last_error='', mail=False)
        self.connected.set()
        self.log(f'[connector] 已连上 {self.gateway}')
        pinger = asyncio.ensure_future(self._pinger(ws))
        mailer = asyncio.ensure_future(self._mail_loop(ws)) if self.mail else None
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
            if mailer:
                mailer.cancel()
            for fut in list(self._waiters.values()):
                if not fut.done():
                    fut.set_exception(ConnectionError('隧道断开'))
            self._waiters.clear()
            self.gw_mail = False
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
        if kind == mux.PREVIEW and self.previews and sid and sid not in self.streams:
            try:
                meta = json.loads(payload)
            except ValueError:
                return
            if isinstance(meta, dict):
                st = self.streams[sid] = _Stream(meta)
                st.task = asyncio.create_task(self._serve(ws, sid, st, preview=True))
        elif kind == mux.REQ:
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
        elif kind == mux.CTRL and sid == 0:
            try:
                msg = json.loads(payload or b'{}')
            except ValueError:
                return
            if isinstance(msg, dict):
                self._ctrl(ws, msg)

    # ---------- #50 设备签名与邮箱 ----------
    def _ctrl(self, ws, m):
        op = m.get('op')
        if op == 'challenge':
            if self.seed:
                device = self.device_name or (mailbox.device_info(self.mail_home) or {}).get('device')
                why = mailbox.check_challenge(m, device, [self.gateway, self.gateway_origin],
                                              pin_file=self.mail_home / 'gateway_pin.json' if not self.gateway_origin else None)
                if why:
                    self.log(f'[connector] 不签这次挑战：{why}')
                    self._status(last_error=f'不签网关挑战：{why}')
                    return
                reply = {'op': 'auth', 'alg': 'ed25519', 'pub': mailbox.public_hex(self.seed),
                         'sig': mailbox.sign_challenge(self.seed, m)}
                asyncio.ensure_future(self._send_ctrl(ws, reply))
        elif op == 'hello':
            if 'mail1' in (m.get('caps') or []) and self.mail:
                self.gw_mail = True
                self.mail_info = {'account': m.get('account', ''), 'device': m.get('device', '')}
                self._status(mail=True, account=self.mail_info['account'], device=self.mail_info['device'])
                self._pull_due = True
                self._refresh_due = True
                if self._kick:
                    self._kick.set()
        elif op == 'wake':
            self._pull_due = True
            if self._kick:
                self._kick.set()
        elif isinstance(op, str) and op.endswith('.r'):
            fut = self._waiters.pop(m.get('rid'), None)
            if fut and not fut.done():
                fut.set_result(m)

    async def _send_ctrl(self, ws, msg):
        try:
            await ws.send(mux.pack(0, mux.CTRL, msg))
        except WSClosed:
            pass

    async def _req(self, ws, op, **kw):
        self._rid += 1
        rid = self._rid
        fut = asyncio.get_running_loop().create_future()
        self._waiters[rid] = fut
        try:
            await ws.send(mux.pack(0, mux.CTRL, dict(kw, op=op, rid=rid)))
            return await asyncio.wait_for(fut, MAIL_REQ_TIMEOUT)
        finally:
            self._waiters.pop(rid, None)

    async def _mail_loop(self, ws):
        try:
            end = time.monotonic() + MAIL_HELLO_WAIT
            while not self.gw_mail and time.monotonic() < end:
                await asyncio.sleep(0.05)
            if not self.gw_mail:
                self._status(mail=False, mail_note='网关还没升级（不支持跨设备消息）或本设备签名没通过')
                self.log('[connector] 网关没有开邮箱：跨设备消息暂不可用')
                return
            self._status(mail_note='')
            last_round = 0.0
            while True:
                now = time.monotonic()
                if now - last_round >= self.mail_fallback:
                    last_round = now
                    self._pull_due = True
                    self._refresh_due = True
                refresh_flag = self.mail_home / 'devices.refresh'
                if refresh_flag.exists():
                    self._refresh_due = True
                    try:
                        refresh_flag.unlink()
                    except OSError:
                        pass
                if self.mail.has_pending():
                    await self._flush(ws)
                if self._pull_due:
                    self._pull_due = False
                    await self._pull(ws)
                if self._refresh_due:
                    self._refresh_due = False
                    await self._refresh_devices(ws)
                if self.mail.unlanded_count():
                    await self._ingest()
                self._kick.clear()
                try:
                    await asyncio.wait_for(self._kick.wait(), MAIL_POLL)
                except asyncio.TimeoutError:
                    pass
        except asyncio.CancelledError:
            pass
        except (WSClosed, ConnectionError, asyncio.TimeoutError) as exc:
            self.log(f'[connector] 邮箱循环中断：{type(exc).__name__}: {exc}')
        except Exception as exc:       # 本地库出错之类：记日志，不拖垮网页转发
            self.log(f'[connector] 邮箱循环出错：{type(exc).__name__}: {exc}')

    async def _flush(self, ws):
        for row in self.mail.pending():
            msg = {k: row[k] for k in ('msg_id', 'type', 'body', 'reply_to')}
            msg.update(to=row['to_addr'], from_addr=row['from_addr'])
            try:
                res = await self._req(ws, 'put', msg=msg)
            except asyncio.TimeoutError:
                self.mail.mark_attempt(row['msg_id'], '网关没有回执，稍后重发')
                return
            if res.get('ok'):
                self.mail.mark_sent(row['msg_id'])
            elif res.get('retry'):
                self.mail.mark_attempt(row['msg_id'], res.get('error') or '')
                return
            else:
                self.mail.mark_failed(row['msg_id'], res.get('error') or '网关拒收')
                self.log(f'[connector] 消息 {row["msg_id"]} 被网关拒收：{res.get("error")}')

    async def _pull(self, ws):
        for _ in range(20):
            res = await self._req(ws, 'pull')
            items = res.get('items') or [] if res.get('ok') else []
            if not items:
                return
            self.mail.store_items(items)          # 先落本地（按 msg_id 去重），再 ack：中途崩了下次还能拉到
            await self._req(ws, 'ack', seqs=[it['seq'] for it in items if isinstance(it.get('seq'), int)])
            if len(items) < 50 and not res.get('more'):    # more：网关按总字节分批，还没取完
                return

    async def _refresh_devices(self, ws):
        res = await self._req(ws, 'devices')
        if res.get('ok'):
            mailbox.write_devices_cache({k: res.get(k) for k in ('account', 'device', 'devices')}, self.mail_home)

    async def _ingest(self):
        """把 inbox 里还没落地的消息交给本机麻薯（mashu mail-ingest）；失败留着下轮再试。"""
        if not self.ingest_cmd:
            return
        try:
            env = dict(os.environ, MASHU_REMOTE_HOME=str(self.mail_home))
            p = await asyncio.create_subprocess_exec(*self.ingest_cmd, env=env, stdout=asyncio.subprocess.PIPE,
                                                     stderr=asyncio.subprocess.STDOUT)
            out, _ = await asyncio.wait_for(p.communicate(), 120)
            if p.returncode != 0:
                self.log(f'[connector] 投递到本机麻薯失败（{p.returncode}）：{out.decode(errors="replace")[-300:]}')
                await asyncio.sleep(5)
        except (OSError, asyncio.TimeoutError) as exc:
            self.log(f'[connector] 投递到本机麻薯失败：{exc}')
            await asyncio.sleep(5)

    # ---------- 转发到本机 ----------
    async def _watch_preview(self, row, task):
        while True:
            await asyncio.sleep(min(0.5, max(0, row['expires'] - time.time())))
            if self.previews.get(row['id']) != row:
                task.cancel()
                return

    async def _serve(self, ws, sid, st, preview=False):
        sent_head = False
        writer = None
        guard = None
        try:
            meta = st.meta
            method = str(meta.get('method') or 'GET').upper()
            path = str(meta.get('path') or '/')
            host, port = self.target_host, self.target_port
            incoming = meta.get('headers') or []
            if preview:
                row = self.previews.get(meta.get('id'))
                if method == 'LOOKUP':
                    info = {k: row[k] for k in ('revision', 'entry', 'name', 'expires')} if row else None
                    await ws.send(mux.pack(sid, mux.RES, {'info': info}))
                    return
                if (not row or row['revision'] != meta.get('revision') or meta.get('method') not in ('GET', 'HEAD')
                        or not policy.valid_target(meta.get('path'))):
                    await ws.send(mux.pack(sid, mux.RES, {'status': 410}))
                    await ws.send(mux.pack(sid, mux.RES_END))
                    return
                host, port = '127.0.0.1', row['port']
                incoming = policy.allowed(incoming, policy.REQUEST)
                guard = asyncio.create_task(self._watch_preview(row, asyncio.current_task()))
            if not path.startswith('/'):
                raise ValueError('bad path')
            reader, writer = await asyncio.wait_for(
                asyncio.open_connection(host, port, limit=1 << 20), 10)
            if preview and self.previews.get(row['id']) != row:
                raise asyncio.CancelledError
            lines = [f'{method} {path} HTTP/1.1', f'Host: {host}:{port}', 'Connection: close']
            for k, v in incoming:
                lk = str(k).lower()
                if lk in mux.HOP_BY_HOP or lk in ('host', 'content-length') or '\n' in str(v) or '\r' in str(v):
                    continue
                lines.append(f'{k}: {v}')
            if preview:
                st.body.clear()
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
            if preview:
                if not 200 <= status < 600 or (300 <= status < 400 and status != 304):
                    raise ValueError('不允许试玩重定向')
                out = policy.allowed(out, policy.RESPONSE)
                if 'transfer-encoding' in hmap:
                    out = [(k, v) for k, v in out if k.lower() != 'content-length']
            await ws.send(mux.pack(sid, mux.RES, {'status': status, 'headers': out}))
            sent_head = True
            if method == 'HEAD' or status in (204, 304) or 100 <= status < 200:
                pass
            elif 'chunked' in (hmap.get('transfer-encoding') or '').lower():
                while True:
                    size = int((await reader.readuntil(b'\r\n')).split(b';')[0].strip() or b'0', 16)
                    if size == 0:
                        break
                    if size < 0:
                        raise ValueError('bad chunk')
                    while size:
                        data = await reader.readexactly(min(size, mux.CHUNK))
                        size -= len(data)
                        await ws.send(mux.pack(sid, mux.RES_BODY, data))
                    await reader.readexactly(2)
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
            if preview and self.streams.get(sid) is st:
                try:
                    await ws.send(mux.pack(sid, mux.CANCEL))
                except WSClosed:
                    pass
        except WSClosed:
            pass
        except Exception as exc:
            try:
                if preview:
                    if not sent_head:
                        await ws.send(mux.pack(sid, mux.RES, {'status': 502}))
                    await ws.send(mux.pack(sid, mux.CANCEL if sent_head else mux.RES_END))
                elif not sent_head:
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
            if guard:
                guard.cancel()
            self.streams.pop(sid, None)
            if writer is not None:
                try:
                    writer.close()
                except Exception:
                    pass
