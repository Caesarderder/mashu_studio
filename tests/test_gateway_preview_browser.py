"""可选的隔离浏览器验收。MASHU_PREVIEW_BROWSER=1，需要 openssl、node、playwright 和 Chrome。"""
import asyncio
import contextlib
import io
import json
import os
import ssl
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_preview import Fixture
from gateway.httpd import Response, html_response, json_response


@unittest.skipUnless(os.getenv('MASHU_PREVIEW_BROWSER') == '1', '按需运行真实浏览器验收')
class BrowserTest(Fixture):
    @classmethod
    def setup_browser(cls):
        tmp = Path(cls.tmp.name)
        subprocess.run(['openssl', 'req', '-x509', '-newkey', 'rsa:2048', '-nodes', '-keyout', str(tmp/'key'),
                        '-out', str(tmp/'cert'), '-subj', '/CN=127.0.0.1', '-days', '1'],
                       stderr=subprocess.PIPE, check=True)
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        ctx.load_cert_chain(tmp/'cert', tmp/'key')
        for key in ['public_port', 'device_port_base']:
            srv = cls.env.lt.run(asyncio.start_server(cls.env.srv._conn, '127.0.0.1', 0, ssl=ctx))
            cls.env.cfg[key] = srv.sockets[0].getsockname()[1]
            cls.addClassCleanup(cls.call, srv.close)
        cls.main = cls.env.cfg.main_origin.split('//')[1]

    def workbench(self, ids, title='本机试玩'):
        """真实设备工作台和聊天入口。状态和消息只读写本夹具，不启动麻薯服务。"""
        web = Path(__file__).resolve().parents[1] / 'web'
        page = (web / 'index.html').read_text().replace('__TOKEN__', 'testonly')
        assets = {'/static/app.js': ('app.js', 'text/javascript'),
                  '/static/style.css': ('style.css', 'text/css'),
                  '/static/device-avatar.png': ('mashu.jpg', 'image/jpeg')}
        messages = []

        def add(text, sender='assistant', channel='assistant'):
            messages.append(dict(id=len(messages)+1, sender=sender, channel=channel, target='assistant',
                                 kind='reply', ts='2026-12-13T10:15:00', text=text))
        add('请把本机网页发到这里，我想边玩边聊。', 'executive')
        for pid in ids:
            add(f'点击下方入口开始试玩。可以拖动页签调整位置。\n\n[{title}](mashu-preview:alpha/{pid})')

        async def handle(req):
            if req.path == '/':
                return html_response(page)
            if req.path in assets:
                name, mime = assets[req.path]
                return Response(200, (web / name).read_bytes(), ctype=mime)
            if req.path == '/api/state':
                return json_response(dict(films=[dict(id='demo', title='试玩项目', sequences=[], producer=dict(alive=True))],
                                          cameras=[], inbox=[], stages=dict(used=0, max=2), desks=dict(used=0, max=2),
                                          assistant=dict(alive=True, state='idle'), stage_names=[]))
            if req.path == '/api/messages':
                return json_response(dict(messages=messages[int(req.query.get('after', 0)):]))
            if req.path == '/api/send':
                add(req.json()['text'], 'executive', req.json()['channel'])
            if req.path == '/api/events':
                return Response(204)
            return json_response({})
        self.device.body_limit = lambda req: 8192
        self.device.handle = handle
        return messages

    def test_isolation_and_playback_lifecycle(self):
        registry = self.connectors['alpha'].previews
        one, two = self.register(), self.register()
        short = self.register(ttl=120)
        # 假网关时钟固定，两个打开方式都能从真实接口拿到同样的 4250ms 剩余时间。
        self.call(setattr, self.env.clock, 't', registry.get(short)['expires'] - 4.25)
        async def static(req):
            if req.path == '/slow':
                async def chunks():
                    yield b'x' * 16384
                    await asyncio.Event().wait()
                return Response(200, chunks(), ctype='application/octet-stream')
            if req.path == '/style.css':
                return Response(200, 'p {color:rgb(11, 22, 33)}', ctype='text/css')
            if req.path == '/image.svg':
                return Response(200, '<svg xmlns="http://www.w3.org/2000/svg" width="17" height="9"/>',
                                ctype='image/svg+xml')
            if req.path == '/main.js':
                return Response(200, 'document.querySelector("p").textContent = location.search;',
                                ctype='text/javascript')
            if req.path == '/end':
                registry.change('revoke', pid=two)
                return Response(200)
            return Response(200, '<link rel="stylesheet" href="style.css"><p></p><img src="/image.svg">'
                                 '<script src="/main.js"></script>', ctype='text/html')
        self.local.handle = static
        messages = self.workbench([one, two, short])
        self.env.add_device('offline')
        friend = self.call(self.env.store.create_user, 'friend', 'dummy', 'member')
        data = dict(origin=self.env.cfg.main_origin, session=self.administrator.jar[self.main]['__Host-mg_s'],
                    other=self.login(friend['id']).jar[self.main]['__Host-mg_s'], one=one, two=two, short=short)
        subprocess.run(['node', '-e', CHECK + LIFECYCLE], input=json.dumps(data), text=True, timeout=90, check=True)
        self.assertEqual(messages[-1]['sender'], 'executive')

    def test_agent_actions_target_only_the_source_workbench(self):
        sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'mashu'))
        import studio
        from unittest import mock

        self.workbench([])
        original = self.device.handle
        preview_id = self.register()
        unavailable_id = self.register()
        self.connectors['alpha'].previews.change('revoke', pid=unavailable_id)
        broken_id = self.connectors['alpha'].previews.change('register', name='故障页', project='demo', session='1',
                                                            port=self.upstream.port, entry='/broken')

        async def static(req):
            if req.path == '/broken':
                return Response(404, 'missing')
            return html_response('<h1>工作台试玩示例</h1><p>这是隔离的验收页面。</p>')

        self.local.handle = static
        actions = {
            '打开示例': ('preview', preview_id),
            '再次打开示例': ('preview', preview_id),
            '试玩移到底部': ('split', 'preview', '--slot', 'bottom'),
            '切换到试玩项目': ('channel', 'demo'),
            '打开过期试玩': ('preview', unavailable_id),
            '打开加载失败试玩': ('preview', broken_id),
        }
        commands = {}
        home = Path(self.tmp.name) / 'agent-device'
        home.mkdir()
        project = Path(self.tmp.name) / 'agent-project'
        project.mkdir()
        with mock.patch.object(studio, 'HOME', home), mock.patch.dict(studio.CONFIG_OVERRIDES, {'notify': False}):
            with contextlib.closing(studio.db()) as conn:
                studio.greenlight(conn, str(project), 'demo', '试玩项目')
                cid = conn.execute('INSERT INTO cameras(role,name,state) VALUES("assistant","麻薯","idle")').lastrowid
                conn.commit()
                cam = studio.camera(conn, cid)

            async def handle(req):
                if req.path not in ('/api/send', '/api/workbench'):
                    return await original(req)
                principal = req.h.get('x-mashu-workbench-session')
                if not principal:
                    return json_response({'error':'missing gateway session'}, 403)
                body = req.json()
                with contextlib.closing(studio.db()) as conn:
                    if req.path == '/api/send':
                        await original(req)
                        target = 'assistant' if body['channel'] == 'assistant' else 'producer:demo'
                        mid = studio.post(conn, 'executive', body['channel'], 'chat', body['text'], target=target,
                                          workbench=(body['workbench_page'], principal))
                        if body['text'] in actions:
                            commands[mid] = actions[body['text']]
                        return json_response({'id':mid, 'workbench':True})
                    reply = studio.workbench_page_api(conn, principal, body)
                    command = commands.get(body['source'])
                    if reply['status'] == 'online' and command and (body['preview'] or command[0] != 'preview'):
                        with mock.patch.object(studio, 'caller', return_value=dict(cam, role='producer', film_id='demo', bot='main')
                                               if command[1] in (unavailable_id, broken_id) else cam), contextlib.redirect_stdout(io.StringIO()):
                            studio.main(['workbench', *command, '--source', str(body['source']), '--json'])
                        del commands[body['source']]
                    return json_response(reply)

            self.device.handle = handle
            data = dict(origin=self.env.cfg.main_origin, session=self.administrator.jar[self.main]['__Host-mg_s'])
            subprocess.run(['node', '-e', AGENT_WORKBENCH], input=json.dumps(data), text=True, timeout=65, check=True)


AGENT_WORKBENCH = r"""
const {webkit}=require('playwright'), assert=require('node:assert/strict');
const {origin,session}=JSON.parse(require('fs').readFileSync(0,'utf8'));
(async () => {
  const browser=await webkit.launch({executablePath:process.env.MASHU_TEST_WEBKIT || undefined});
  try {
    const context=await browser.newContext({ignoreHTTPSErrors:true, viewport:{width:1380,height:900}});
    await context.addCookies([{url:origin,name:'__Host-mg_s',value:session,secure:true,httpOnly:true,sameSite:'Strict'}]);
    const a=await context.newPage(), b=await context.newPage();
    for (const p of [a,b]) {
      p.setDefaultTimeout(10000);
      await p.goto(origin+'/app');
      await p.waitForFunction(()=>HEAD.alpha?.workbench);
    }
    const device=p=>p.frameLocator('#stage > iframe');
    for (const p of [a,b]) await device(p).locator('#tabsBar [data-view=chat]').click();
    async function send(p,text) {
      await p.bringToFront();
      await device(p).locator('#input').fill(text);
      await device(p).locator('#sendBtn').click();
    }
    async function operate(text,status='displayed') {
      const ack=a.waitForRequest(r=>r.url().endsWith('/api/workbench') && r.postDataJSON()?.op==='ack');
      await send(a,text);
      const actual=(await ack).postDataJSON();
      assert.equal(actual.result,status,JSON.stringify(actual));
    }
    await send(b,'第二个工作台保持原样');
    await operate('打开示例');
    const sample=a.frameLocator('#play iframe').frameLocator('iframe').getByRole('heading',{name:'工作台试玩示例'});
    await sample.waitFor();
    const first=await a.evaluate(()=>preview.seq);
    assert.equal(await b.locator('#play').count(),0);
    await operate('再次打开示例');
    assert.equal(await a.evaluate(()=>preview.seq),first);
    await operate('试玩移到底部');
    await device(a).locator('#dockBottom [data-dock-tab=preview]').waitFor();
    await operate('切换到试玩项目');
    await a.waitForFunction(()=>SEL.ch==='demo');
    assert.equal(await b.evaluate(()=>SEL.ch),'assistant');
    assert.equal(await b.locator('#play').count(),0);
    if (process.env.MASHU_75_SCREENSHOT) await a.screenshot({path:process.env.MASHU_75_SCREENSHOT});
    await operate('打开过期试玩','expired');
    a.once('dialog',dialog=>dialog.accept());
    await operate('打开加载失败试玩','load_failed');
    console.log('PASS 来源页展示、同页聚焦、底部分屏、切会话、另一页保持原样、过期与加载失败回执');
  } finally { await browser.close(); }
})().catch(e=>{console.error(e.stack);process.exitCode=1});
"""


CHECK = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const {origin, session, other, one, two, short} = JSON.parse(require('fs').readFileSync(0,'utf8'));
(async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  try {
    const context = await browser.newContext({ignoreHTTPSErrors:true});
    await context.addCookies([{url:origin, name:'__Host-mg_s', value:session, secure:true,
                               httpOnly:true, sameSite:'Strict'}]);
    const p = await context.newPage();
    p.setDefaultTimeout(6500);
    const errors = [];
    p.on('pageerror',e=>errors.push(e.name));
    await p.addInitScript(() => {
      if (top !== self && location.pathname === '/' && !localStorage.getItem('mashu.layout.v1')) {
        localStorage.setItem('mashu.layout.v1', JSON.stringify({main:['accounts','chat','selfiter'],
          right:['notes'], rightCollapsed:true, bottom:['wall'], bottomCollapsed:true}));
      }
    });
    await p.goto(origin + '/app');
    await p.waitForFunction(() => SEL?.dev === 'alpha' && document.body.classList.contains('shell'));      // 新版设备页：在网关里就是完整的工作台
    await p.frameLocator('#stage > iframe').locator('#tabsBar [data-view=chat]').click();
    for (const id of [one,two]) {
      await p.frameLocator('#stage > iframe').locator('[data-preview="'+id+'"]').click();
      const player = p.frameLocator('#play iframe');
      const game = player.frameLocator('iframe');
      const img = game.locator('img');
      await img.waitFor();
      await img.evaluate(i => i.decode());
      assert.equal(await img.evaluate(i=>i.naturalWidth),17);
      const result = await game.locator('p').evaluate(async el => {
        const denied = fn => {try {fn(); return false} catch(e) {return e.name==='SecurityError'}};
        const empty = localStorage.getItem('progress') === null;
        localStorage.setItem('progress','1');
        const writeBlocked = await fetch('/api/devices',{method:'POST'}).then(()=>false,()=>true);
        return [el.textContent,getComputedStyle(el).color,self.origin,empty,denied(()=>parent.document),
                denied(()=>top.document),denied(()=>document.cookie),denied(()=>navigator.serviceWorker),writeBlocked];
      });
      assert.deepEqual(result,['?gameId=local-game&v=2','rgb(11, 22, 33)','null',true,true,true,true,true,true]);
      if(id===one) {
        await checkWorkbench(p,player,img);
        // HTTP/1.1：响应头已到，正文仍占连接时，下一轮验权必须能完成。
        let headers = 0;
        const slow = p.waitForResponse(r=>{
          if (!r.url().endsWith('/__preview/read') || !r.request().postDataJSON().path?.startsWith('/slow?')) return false;
          return ++headers === 4;
        });
        await img.evaluate(() => {
          for (let i=0; i<12; i++) fetch('/slow?i='+i).then(r=>r.arrayBuffer()).catch(()=>{});
        });
        const status = r => r.url().endsWith('/__preview/read') &&
          r.request().postDataJSON().op === 'status' && r.ok();
        await slow;
        const result = await Promise.race([
          p.waitForResponse(status,{timeout:9500}).then(()=> 'heartbeat'),
          player.getByText('连接超时', {exact:false}).waitFor({timeout:9500}).then(()=> '连接超时'),
        ]);
        assert.equal(result,'heartbeat');
        assert.equal(await img.count(),1);
        console.log('PASS heartbeat with slow streaming downloads');
      }
      if(id===two) {
        await img.evaluate(async()=>{await fetch('/end')});
        await player.locator('iframe').waitFor({state:'detached'});
      }
      await p.click('#play .back');
    }
    assert.equal((await p.request.get(origin+'/__preview/sandbox')).status(),404);
    assert.equal((await p.request.get(origin+'/__preview/read')).status(),405);
    console.log('PASS static HTML, CSS, script, image, query, isolated storage, opaque origin, revoke, direct access');
    await checkTimers(context, p);
    await p.evaluate(()=>sessionStorage.setItem('realClock','1'));
    await p.evaluate(id=>openPreview('alpha',id), one);
    const player = p.frameLocator('#play iframe');
    await player.frameLocator('iframe').locator('img').waitFor();
    await context.addCookies([{url:origin, name:'__Host-mg_s', value:other, secure:true,
                               httpOnly:true, sameSite:'Strict'}]);
    const denied = p.waitForResponse(r=>r.url().endsWith('/__preview/read') && r.status()===403);
    await p.clock.fastForward(3000);
    await denied;
    await player.locator('iframe').waitFor({state:'detached'});
    console.log('PASS account switch removes sandbox');
    assert.deepEqual(errors, []);
  } finally {await browser.close()}
})().catch(e=>{console.error(e.stack.slice(0,480));process.exitCode=1});
"""


# 只在可信查看页模拟断网和标签切换。初次验权、剩余时间、静态资源均走真实签名隧道。
LIFECYCLE = r"""
async function checkWorkbench(p, player, img) {
  const d = s => p.frameLocator('#stage > iframe').locator(s);
  const state = () => d('body').evaluate(() => layout);
  const card = d('[data-preview="'+one+'"]');
  const l = await state();
  assert.deepEqual(l.main,['task','accounts','chat','selfiter']);
  assert.deepEqual(l.right,['notes','preview']);
  assert.deepEqual(l.bottom,['wall']);
  assert(l.bottomCollapsed && !l.rightCollapsed);
  await d('#tabsBar').waitFor();
  await d('#input').fill('分屏发送');
  await d('#sendBtn').click();
  await d('#messages .me').filter({hasText:'分屏发送'}).waitFor();
  await img.evaluate(i => i.dataset.mark='same');
  await card.click();
  await d('#slate [data-go="demo"]').first().click();
  await d('#messages .md-preview').first().waitFor({state:'hidden'});
  await d('#assistantItem [data-go="assistant"]').first().click();
  await card.waitFor();
  assert.equal(await img.getAttribute('data-mark'),'same');
  await p.setViewportSize({width:1360,height:720});
  await p.waitForFunction(()=>Math.abs(document.querySelector('#play').getBoundingClientRect().right-innerWidth)<2);
  await p.locator('#play .zoom').click();
  await p.waitForFunction(()=>document.fullscreenElement?.id==='play');
  await p.locator('#play .zoom').click();
  await p.waitForFunction(()=>!document.fullscreenElement);
  await d('[data-layout-menu]').first().click();
  await d('[data-lp-dock=preview][data-lp-slot=bottom]').click();
  await d('#dockBottom [data-dock-tab=preview]').waitFor();
  assert.deepEqual((await state()).bottom,['wall','preview']);
  assert.equal(await img.getAttribute('data-mark'),'same');
  assert(await p.evaluate(() => {
    const frame = FRAMES[SEL.dev], origin = new URL(DEVS.find(d=>d.name===SEL.dev).url).origin;
    const data = {type:'mashu:previewPane',seq:preview.seq,box:null,blocked:false};
    const before = $('#stage').style.gridTemplate;
    onFrameMessage({data,source:window,origin});
    onFrameMessage({data,source:frame.contentWindow,origin:'null'});
    onFrameMessage({data:{...data,seq:0},source:frame.contentWindow,origin});
    onFrameMessage({data:{...data,box:[0,0,90000,120]},source:frame.contentWindow,origin});
    return !preview.play.hidden && before===$('#stage').style.gridTemplate;
  }));
  await d('#dockBottomHead [data-dock-collapse]').click();
  await player.locator('iframe').waitFor({state:'detached'});
  await p.evaluate(()=>frameCmd('view','preview'));
  await img.waitFor();
  assert.equal(await img.evaluate(()=>localStorage.getItem('progress')),'1');
  await d('[data-undock-focus=preview]').click();
  await d('#tabsBar [data-view=preview].active').waitFor();
  await d('#tabsBar [data-view=chat]').click();
  await player.locator('iframe').waitFor({state:'detached'});
  await card.click();
  await img.waitFor();
  const refreshed = p.waitForResponse(r=>r.url().endsWith('/__preview/start') && r.status()===200);
  await p.locator('#play .refresh').click();
  await refreshed;
  await img.waitFor();
  await p.locator('#play .back').click();
  await d('#view-preview').waitFor({state:'detached'});
  assert.equal((await state()).mainActive,'chat');
  await card.click();
  await d('#tabsBar [data-view=preview].active').waitFor();
  await img.waitFor();
  assert.equal(await img.evaluate(()=>localStorage.getItem('progress')),'1');
  assert(!JSON.stringify(await state()).includes(one));
  await p.evaluate(()=>select('offline','assistant',true));
  assert.equal(await p.locator('#play').count(),0);
  await p.evaluate(()=>select('alpha','assistant',true));
  await card.click();
  await img.waitFor();
  await d('[data-layout-menu]').first().click();
  await d('[data-lp-dock=preview][data-lp-slot=right]').click();
  await d('#dockRight [data-dock-tab=preview]').waitFor();
  await p.setViewportSize({width:390,height:844});
  await d('#mainViews #view-preview.show').waitFor();
  await img.waitFor();
  await p.setViewportSize({width:1280,height:720});
  await d('#dockRight [data-dock-tab=preview]').waitFor();
  await d('#dockBottom [data-dock-tab=wall]').waitFor({state:'attached'});
  console.log('PASS workbench, send, layout migration, session, menu, lifecycle, device switch, narrow');
}

async function checkTimers(context, p) {
  await context.addInitScript(() => {
    if (location.pathname !== '/__preview/start' || sessionStorage.getItem('realClock')) return;
    const native = window.fetch;
    const mark = key => document.documentElement.setAttribute('data-' + key, '1');
    let calls = 0;
    window.fetch = async (url, init) => {
      const data = JSON.parse(init.body);
      if (data.path === '/pending') {
        mark('pending');
        init.signal.addEventListener('abort', () => mark('cancelled'));
        return new Promise(() => {});
      }
      if (data.op !== 'status' || ++calls === 1) return native(url, init);
      if (calls === 2) {
        mark('polling');
        init.signal.addEventListener('abort', () => mark('aborted'));
        // 分别挂在响应头和 JSON 读取阶段。即使 abort 后旧请求仍返回成功也不能重挂。
        if (window.hangHeaders) return new Promise(resolve => {
          window.late = () => resolve(Response.json({entry:'/',remaining_ms:1800000}));
        });
        return {ok:true, json:() => new Promise(resolve => {
          window.late = () => resolve({entry:'/',remaining_ms:1800000});
        })};
      }
      mark('checking');
      return new Promise(resolve => {
        window.deny = () => resolve(new Response('', {status:410}));
      });
    };
    window.setHidden = hidden => {
      Object.defineProperty(document,'hidden',{configurable:true,value:hidden});
      document.dispatchEvent(new Event('visibilitychange'));
    };
  });
  const now = Date.now();
  await p.clock.install({time:new Date(now)});
  await p.clock.pauseAt(new Date(now+1000));
  for (const popup of [false,true]) {
    for (const scenario of ['timeout','expiry','resume']) {
      const id = scenario === 'expiry' ? short : one;
      const opened = popup && context.waitForEvent('page');
      await p.evaluate(id => openPreview('alpha',id), id);
      if (popup) await p.locator('#play .pop').click();
      const host = popup ? await opened : p;
      host.setDefaultTimeout(5000);
      const player = popup ? host : host.frameLocator('#play iframe');
      const game = player.frameLocator('iframe');
      const image = game.locator('img');
      await image.waitFor();
      await image.evaluate(() => { fetch('/pending'); });
      const root = player.locator('html');
      const marked = key => player.locator('html[data-'+key+']').waitFor({state:'attached'});
      const mounted = async expected => assert.equal(await player.locator('iframe').count(), expected);
      await marked('pending');
      await root.evaluate((_, stall) => window.hangHeaders = stall, scenario === 'timeout');
      await host.clock.fastForward(3000);
      await marked('polling');
      await mounted(1);
      if (scenario === 'resume') {
        await root.evaluate(() => setHidden(true));
        await mounted(0);
        await root.evaluate(() => setHidden(false));
        await marked('checking');
        await mounted(0);
        await root.evaluate(() => late());
        await mounted(0);
        await root.evaluate(() => deny());
      } else {
        const left = scenario === 'expiry' ? 1250 : 5000;
        await host.clock.fastForward(left-5);
        await mounted(1);
        await host.clock.fastForward(10);
      }
      await mounted(0);
      await marked('cancelled');
      await marked('aborted');
      await root.evaluate(() => { late(); setHidden(true); setHidden(false); });
      await host.clock.fastForward(10000);
      await mounted(0);
      assert.equal(await root.getAttribute('data-checking'),scenario==='resume' ? '1' : null);
      console.log('PASS', popup ? 'window' : 'iframe', scenario, 'detached, aborted, no stale restart');
      if (popup) await host.close();
      await p.evaluate(() => closePreview());
    }
  }
}
"""
