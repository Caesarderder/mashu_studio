"""可选的隔离浏览器验收。MASHU_PREVIEW_BROWSER=1，需要 openssl、node、playwright 和 Chrome。"""
import asyncio
import json
import os
import ssl
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from test_gateway_preview import Fixture
from gateway.httpd import Response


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
        cls.device.chat = '<script>window.MASHU_TOKEN="testonly"</script>'

    def test_isolation_and_playback_lifecycle(self):
        registry = self.connectors['alpha'].previews
        one, two = self.register(), self.register()
        short = self.register(ttl=120)
        # 假网关时钟固定，两个打开方式都能从真实接口拿到同样的 4250ms 剩余时间。
        self.call(setattr, self.env.clock, 't', registry.get(short)['expires'] - 4.25)
        async def static(req):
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
        data = dict(origin=self.env.cfg.main_origin, session=self.administrator.jar[self.main]['__Host-mg_s'],
                    one=one, two=two, short=short)
        subprocess.run(['node', '-e', CHECK + LIFECYCLE], input=json.dumps(data), text=True, timeout=60, check=True)


CHECK = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const {origin, session, one, two, short} = JSON.parse(require('fs').readFileSync(0,'utf8'));
(async () => {
  const browser = await chromium.launch({channel:'chrome', headless:true});
  try {
    const context = await browser.newContext({ignoreHTTPSErrors:true});
    await context.addCookies([{url:origin, name:'__Host-mg_s', value:session, secure:true,
                               httpOnly:true, sameSite:'Strict'}]);
    const p = await context.newPage();
    p.setDefaultTimeout(9000);
    await p.goto(origin + '/app');
    await p.waitForFunction(() => SEL?.dev === 'alpha');
    for (const id of [one,two]) {
      await p.evaluate(id => playPreview('alpha',id), id);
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
  } finally {await browser.close()}
})().catch(e=>{console.error(e.message.slice(0,300));process.exitCode=1});
"""


# 只在可信查看页模拟断网和标签切换。初次验权、剩余时间、静态资源均走真实签名隧道。
LIFECYCLE = r"""
async function checkTimers(context, p) {
  await context.addInitScript(() => {
    if (location.pathname !== '/__preview/start') return;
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
      await p.evaluate(({id,popup}) => playPreview('alpha',id,popup), {id,popup});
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
      if (popup) await host.close(); else await p.evaluate(() => closePreview());
    }
  }
}
"""
