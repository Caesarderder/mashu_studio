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

    def test_isolated_assets_and_revoke(self):
        registry = self.connectors['alpha'].previews
        one, two = self.register(), self.register()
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
                    one=one, two=two)
        subprocess.run(['node', '-e', CHECK], input=json.dumps(data), text=True, timeout=50, check=True)


CHECK = r"""
const {chromium} = require('playwright'), assert = require('node:assert/strict');
const {origin, session, one, two} = JSON.parse(require('fs').readFileSync(0,'utf8'));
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
  } finally {await browser.close()}
})().catch(e=>{console.error(e.message.slice(0,300));process.exitCode=1});
"""
