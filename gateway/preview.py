"""IP 网关试玩：只有可信播放器能读取字节。没有上游网页、脚本或资源的直链。"""
import asyncio
import math
import time
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs

from . import preview_policy as policy, security
from .httpd import HTTPError, Response, html_response, json_response
from .tunnel import TunnelError

PLAYER = Path(__file__).with_name('preview.html')
NO_STORE = [('Cache-Control', 'private, no-store'), ('X-Content-Type-Options', 'nosniff'),
            ('Referrer-Policy', 'no-referrer'), ('Cross-Origin-Resource-Policy', 'same-origin')]
DENY = NO_STORE + [('Content-Security-Policy', "default-src 'none'; sandbox; frame-ancestors 'none'")]
EXPIRED = '试玩链接已失效'
OFFLINE = '设备离线'


@dataclass(frozen=True)
class Grant:
    parent: str
    uid: int
    did: int
    tunnel: object
    pid: str
    revision: str
    mode: str
    expires: float


class Previews:
    def __init__(self, gateway):
        self.g = gateway
        self.tickets = {}
        self.sessions = {}

    def gc(self):
        for grants in (self.tickets, self.sessions):
            for key, (_, deadline) in list(grants.items()):
                if deadline <= self.g.clock():
                    del grants[key]

    def _issue(self, grants, grant, seconds):
        self.gc()
        if len(grants) >= 4096:
            raise HTTPError(429, '试玩请求过多，请稍后重试')
        token = security.new_token()
        grants[security.token_hash(token)] = grant, min(grant.expires, self.g.clock() + seconds)
        return token

    def _require(self, req):
        if not self.g.cfg.preview_enabled:
            raise HTTPError(404, '网关尚未启用试玩')
        if req.h.get('origin') != self.g.cfg.main_origin:
            raise HTTPError(403, '来源校验失败')
        return self.g.require(req)

    def _owner(self, user, device):
        if (not device or device['disabled'] or user['role'] == 'guest'
                or device['owner_id'] != user['id']):
            raise HTTPError(403, '只有设备所有者可以试玩')
        t = self.g.hub.get(device['id'])
        if not t:
            raise HTTPError(503, OFFLINE)
        if not t.verified or 'preview1' not in t.caps() or t.device['key_hash'] != device['key_hash']:
            raise HTTPError(403, '请检查设备连接器版本和签名')
        return t

    async def _lookup(self, t, pid, revision=None):
        try:
            info = await t.preview(pid)
        except TunnelError:
            raise HTTPError(503, OFFLINE)
        if (not isinstance(info, dict) or not policy.valid_target(info.get('entry'))
                or not isinstance(info.get('name'), str) or len(info['name']) > 120
                or not isinstance(info.get('revision'), str) or not policy.ID.fullmatch(info['revision'])
                or (revision and info['revision'] != revision)
                or type(info.get('expires')) not in (float, int) or not 0 < info['expires'] < math.inf
                or info['expires'] <= self.g.clock()):
            raise HTTPError(410, EXPIRED)
        return info

    async def open(self, req, name):
        s, u = self._require(req)
        dev = self.g.store.device_by_name(name)
        t = self._owner(u, dev)
        data = req.json()
        pid, mode = data.get('id'), data.get('mode')
        if not isinstance(pid, str) or not policy.ID.fullmatch(pid) or mode not in ('iframe', 'document'):
            raise HTTPError(400, '试玩参数无效')
        info = await self._lookup(t, pid)
        grant = Grant(s['id_hash'], u['id'], dev['id'], t, pid, info['revision'], mode,
                      min(s['expires'], info['expires']))
        ticket = self._issue(self.tickets, grant, 30)
        return json_response({'ticket': ticket, 'name': info['name']}, headers=NO_STORE)

    def _check(self, req, record):
        s, u = self._require(req)
        grant, deadline = record or (None, 0)
        if not grant or deadline <= self.g.clock():
            raise HTTPError(410, EXPIRED)
        if s['id_hash'] != grant.parent or u['id'] != grant.uid:
            raise HTTPError(403, EXPIRED)
        dev = self.g.store.device(grant.did)
        if self._owner(u, dev) is not grant.tunnel:
            raise HTTPError(410, EXPIRED)
        return grant

    async def start(self, req):
        try:
            return await self._start(req)
        except HTTPError as err:
            message = {401: '请重新登录网关', 403: '没有试玩权限', 503: OFFLINE}.get(err.status, EXPIRED)
            return Response(err.status, message + '，请从对话重新打开试玩。', NO_STORE, 'text/plain; charset=utf-8')

    async def _start(self, req):
        # 表单只向主站自身 POST。浏览器的请求目的必须匹配签发时的打开方式。
        ticket = parse_qs(req.body.decode('ascii', 'replace')).get('ticket', [''])[0]
        key = security.token_hash(ticket)
        grant = self._check(req, self.tickets.get(key))
        if req.h.get('sec-fetch-dest') != grant.mode or req.h.get('sec-fetch-mode') != 'navigate':
            raise HTTPError(403, '打开方式不匹配')
        record = self.tickets.pop(key)  # 首次 await 之前消费
        await self._lookup(grant.tunnel, grant.pid, grant.revision)
        self._check(req, record)
        token = self._issue(self.sessions, grant, 1800)
        self.g.store.audit('preview_start', user=grant.tunnel.account, device=grant.tunnel.device['name'],
                           ip=req.client_ip, detail=grant.pid + ' ' + grant.mode)
        ancestors = "'self'" if grant.mode == 'iframe' else "'none'"
        csp = (f"default-src 'none'; frame-src {self.g.cfg.main_origin}/__preview/sandbox; "
               "style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'self'; base-uri 'none'; "
               "form-action 'none'; frame-ancestors " + ancestors)
        scope = security.token_hash(f'{grant.parent}:{grant.did}:{grant.pid}')
        return html_response(PLAYER.read_text().replace('__SESSION__', token).replace('__SCOPE__', scope),
                             headers=NO_STORE + [('Content-Security-Policy', csp),
                                                ('Permissions-Policy', 'camera=(), microphone=(), geolocation=()')])

    async def sandbox(self, req):
        # 无数据、无授权的固定引导页。只有此不透明来源能做 Pixi 的动态着色器编译。
        if not self.g.cfg.preview_enabled or req.h.get('sec-fetch-dest') != 'iframe':
            raise HTTPError(404, '无法直接打开')
        csp = ("sandbox allow-scripts; default-src 'none'; frame-src about:; "
               "script-src 'unsafe-inline' blob: 'unsafe-eval'; style-src 'unsafe-inline'; "
               "connect-src blob: data:; img-src blob: data:; media-src blob: data:; font-src blob: data:; "
               "worker-src blob:; base-uri 'none'; form-action 'none'; frame-ancestors " + self.g.cfg.main_origin)
        bootstrap = PLAYER.with_name('preview_sandbox.js').read_text()
        return html_response('<!doctype html><meta charset="utf-8"><body><script>' + bootstrap + '</script>',
                             headers=NO_STORE + [('Content-Security-Policy', csp)])

    async def read(self, req):
        key = security.token_hash(req.h.get('x-preview-session'))
        def check():
            return self._check(req, self.sessions.get(key))

        grant = check()
        data = req.json()
        if data.get('op') == 'status':
            info = await self._lookup(grant.tunnel, grant.pid, grant.revision)
            check()
            # 以签发时固定的会话上限和当前登记的较早到期时间为准，心跳不续期。
            deadline = min(self.sessions[key][1], info['expires'])
            remaining = int((deadline - self.g.clock()) * 1000)
            if remaining <= 0:
                raise HTTPError(410, EXPIRED)
            return json_response({'entry': info['entry'], 'remaining_ms': remaining}, headers=DENY)
        path, method = data.get('path'), data.get('method')
        if not policy.valid_target(path) or method not in ('GET', 'HEAD'):
            raise HTTPError(400, '无效资源')
        headers = policy.allowed(req.headers, policy.REQUEST)
        try:
            status, rh, body = await grant.tunnel.preview(grant.pid, grant.revision, method, path, headers)
        except TunnelError:
            raise HTTPError(503 if grant.tunnel.closed.is_set() else 410,
                            OFFLINE if grant.tunnel.closed.is_set() else EXPIRED)
        try:
            check()
            if status == 410:
                raise HTTPError(410, EXPIRED)
            if not 200 <= status < 500 or (300 <= status < 400 and status != 304):
                raise HTTPError(502, '试玩服务已停止或响应无效')
            # 浏览器永远只收到不可执行的二进制数据，类型仅供沙箱构造 Blob 使用。
            out = DENY + [('Content-Type', 'application/octet-stream'), ('X-Preview-Resource', '1')]
            for k, v in policy.allowed(rh, policy.RESPONSE):
                if k.lower() == 'content-type':
                    out.append(('X-Preview-Type', v))
                elif k.lower() != 'content-length':
                    out.append((k, v))
            async def revalidate():
                await self._lookup(grant.tunnel, grant.pid, grant.revision)
            return Response(status, CheckedStream(body, check, revalidate), out)
        except BaseException:
            await body.aclose()
            raise


class CheckedStream:
    def __init__(self, body, check, revalidate=None):
        self.body, self.check = body, check
        self.revalidate = revalidate
        self.last = time.monotonic()

    def __aiter__(self):
        return self

    async def __anext__(self):
        # 静默的上游也要响应注销。设备另行监测登记版本、撤销和到期。
        pending = asyncio.ensure_future(self.body.__anext__())
        try:
            while not (await asyncio.wait([pending], timeout=0.5))[0]:
                self.check()
            data = pending.result()
            if self.revalidate and time.monotonic() - self.last >= 0.5:
                await self.revalidate()  # 包括上游已发完、慢浏览器仍在读取的部分
                self.last = time.monotonic()
            self.check()
            return data
        finally:
            if not pending.done():
                pending.cancel()

    async def aclose(self):
        await self.body.aclose()
