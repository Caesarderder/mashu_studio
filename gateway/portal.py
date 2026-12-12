"""主站页面（单页，内联 CSS/JS，不依赖外部资源）与提示页。手机优先布局。"""
import html

SECURITY_HEADERS = [
    ('Content-Security-Policy', "default-src 'self'; script-src 'self' 'unsafe-inline'; style-src 'self' 'unsafe-inline'; "
                                "img-src 'self' data:; connect-src 'self'; frame-ancestors 'none'; base-uri 'none'; "
                                "form-action 'self'"),
    ('X-Frame-Options', 'DENY'),
    ('X-Content-Type-Options', 'nosniff'),
    ('Referrer-Policy', 'same-origin'),
    ('Cache-Control', 'no-store'),
]


def framed_headers(main_origin, referrer=None):
    """设备子域名上网关自己出的页面（进入页、离线 / 无权限提示）：只允许主站统一界面嵌入，不再整体禁嵌。"""
    out = []
    for k, v in SECURITY_HEADERS:
        if k == 'X-Frame-Options':
            continue
        if k == 'Content-Security-Policy':
            v = v.replace("frame-ancestors 'none'", f"frame-ancestors 'self' {main_origin}")
        if k == 'Referrer-Policy' and referrer:
            v = referrer
        out.append((k, v))
    return out


def app_headers(frame_src):
    """统一界面 /app：自己仍不许被嵌；只许嵌本网关的设备页。"""
    return [(k, v.replace("connect-src 'self';", f"connect-src 'self'; frame-src {frame_src};"))
            if k == 'Content-Security-Policy' else (k, v) for k, v in SECURITY_HEADERS]

STYLE = """
:root{--bg:#f6f5f2;--card:#fff;--ink:#1f2328;--mute:#6b7280;--line:#e5e2dc;--acc:#2f6f5e;--bad:#b42318;--ok:#17803d}
*{box-sizing:border-box}body{margin:0;font:15px/1.5 -apple-system,BlinkMacSystemFont,"PingFang SC","Helvetica Neue",sans-serif;
background:var(--bg);color:var(--ink)}a{color:var(--acc)}
header{display:flex;align-items:center;gap:10px;padding:12px 16px;background:var(--card);border-bottom:1px solid var(--line);
position:sticky;top:0;z-index:2}header b{font-size:16px}header .sp{flex:1}header .who{color:var(--mute);font-size:13px}
main{max-width:960px;margin:0 auto;padding:16px}
.card{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:16px;margin-bottom:12px}
.narrow{max-width:380px;margin:40px auto}
h2{font-size:17px;margin:0 0 12px}h3{font-size:15px;margin:16px 0 8px}
label{display:block;font-size:13px;color:var(--mute);margin:10px 0 4px}
input,select{width:100%;padding:10px 12px;border:1px solid var(--line);border-radius:8px;font-size:15px;background:#fff}
input[type=checkbox]{width:auto}
button{padding:9px 14px;border-radius:8px;border:1px solid var(--line);background:#fff;font-size:14px;cursor:pointer}
button.pri{background:var(--acc);color:#fff;border-color:var(--acc)}button.bad{color:var(--bad)}
button.sm{padding:5px 10px;font-size:13px}button:disabled{opacity:.5}
.row{display:flex;gap:8px;flex-wrap:wrap;align-items:center}.row>*{flex:0 0 auto}.grow{flex:1 1 160px!important}
.tabs{display:flex;gap:6px;overflow-x:auto;margin-bottom:12px}.tabs button{white-space:nowrap}
.tabs button.on{background:var(--ink);color:#fff;border-color:var(--ink)}
.devs{display:grid;grid-template-columns:repeat(auto-fill,minmax(230px,1fr));gap:12px}
.dev{background:var(--card);border:1px solid var(--line);border-radius:12px;padding:14px;display:flex;flex-direction:column;gap:6px}
.dev .nm{font-weight:600;font-size:16px}.dev .host{color:var(--mute);font-size:12px;word-break:break-all}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:#bbb}.dot.on{background:var(--ok)}
.tag{display:inline-block;font-size:12px;padding:1px 8px;border-radius:10px;background:#eef2f0;color:var(--acc);margin-right:4px}
.tag.mute{background:#f1f1f1;color:var(--mute)}.tag.bad{background:#fdecea;color:var(--bad)}
.err{color:var(--bad);font-size:13px;min-height:18px;margin-top:8px}.ok{color:var(--ok)}
.mute{color:var(--mute);font-size:13px}.mono{font-family:ui-monospace,Menlo,monospace;font-size:13px;word-break:break-all}
.secret{background:#f4f4f2;border:1px dashed var(--line);border-radius:8px;padding:10px;margin:8px 0}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:6px 4px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.list .item{border-bottom:1px solid var(--line);padding:10px 0}.list .item:last-child{border-bottom:0}
@media (max-width:600px){main{padding:10px}.narrow{margin:16px auto}.hide-sm{display:none}}
"""

SCRIPT = r"""
const $ = (s, el=document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = t => t ? new Date(t*1000).toLocaleString() : '—';
const ago = t => { if(!t) return '从未'; const s = Date.now()/1000 - t; if (s < 90) return '刚刚';
  if (s < 3600) return Math.round(s/60)+' 分钟前'; if (s < 86400) return Math.round(s/3600)+' 小时前'; return Math.round(s/86400)+' 天前'; };
const PERM = {read:'只读', control:'可控制'}, ROLE = {admin:'管理员', member:'开发者', guest:'访客'};
const ACT = {login:'登录', register:'自助注册', register_fail:'注册失败', register_locked:'注册被限流', login_fail:'登录失败', login_totp_fail:'验证码错误', login_locked:'登录被锁定', login_inactive:'停用账号登录',
  logout:'退出', logout_all:'全部退出', password_change:'改密码', totp_enable:'开启二次验证', totp_disable:'关闭二次验证',
  guest_redeem:'访客注册', open_denied:'打开设备被拒', user_create:'建账号', user_update:'改账号', user_delete:'删账号', user_kick:'踢下线',
  device_create:'加设备', device_update:'改设备', device_code:'生成设备码', device_delete:'删设备', device_register:'设备注册',
  device_register_fail:'设备注册失败', device_connect_fail:'设备密钥无效', device_online:'设备上线', device_offline:'设备离线',
  device_enter:'进入设备', grant_set:'授权', grant_delete:'收回授权', guest_link_create:'建访客链接', guest_link_revoke:'撤销访客链接',
  proxy:'远程操作', proxy_denied:'越权访问', proxy_blocked:'拦截危险操作'};
let ME = null, TAB = 'devices', DEVS = [], timer = null, PORTS = false;

async function api(path, body, method) {
  const opt = {method: method || (body === undefined ? 'GET' : 'POST'), headers: {}, credentials: 'same-origin'};
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  let data = {}; try { data = await r.json(); } catch (e) {}
  if (!r.ok) { const e = new Error(data.error || ('HTTP ' + r.status)); e.status = r.status; e.data = data; throw e; }
  return data;
}
function view(html) { $('#app').innerHTML = html; }
function header() {
  $('#who').textContent = ME ? `${ME.username} · ${ROLE[ME.role]||ME.role}` : '';
  $('#logout').hidden = !ME;
}
function confirmBtn(btn, fn) {           // 两次点击确认，不弹系统对话框
  if (btn.dataset.armed) { fn(); return; }
  btn.dataset.armed = 1; const t = btn.textContent; btn.textContent = '再点一次确认';
  setTimeout(() => { delete btn.dataset.armed; btn.textContent = t; }, 3000);
}

// ---------- 登录 ----------
let CAN_REG = true;
function registerView() {
  ME = null; header();
  view(`<div class="card narrow"><h2>注册账号</h2>
  <p class="mute">输入用户名和密码即可注册。新账号是「访客」：看不到任何麻薯，等开发者或管理员给你分配访问权限。</p>
  <form id="rf"><label>用户名（2–64 位字母、数字和 _ . @ -）</label><input name="username" autocomplete="username" autocapitalize="off" required>
  <label>密码</label><input name="password" type="password" autocomplete="new-password" required>
  <label>再输一次密码</label><input name="password2" type="password" autocomplete="new-password" required>
  <div class="err" id="rerr"></div><button class="pri" style="width:100%">注册并进入</button></form>
  <p class="mute" style="margin-top:12px">已有账号？<a href="#" id="tologin">去登录</a></p></div>`);
  $('#tologin').onclick = ev => { ev.preventDefault(); loginView(); };
  $('#rf').onsubmit = async ev => {
    ev.preventDefault(); const b = Object.fromEntries(new FormData(ev.target));
    if (b.password !== b.password2) { $('#rerr').textContent = '两次输入的密码不一致'; return; }
    delete b.password2;
    try { await api('/auth/register', b); await boot(); } catch (e) { $('#rerr').textContent = e.message; }
  };
}
function loginView(msg) {
  ME = null; header();
  view(`<div class="card narrow"><h2>登录麻薯远程</h2>
  <form id="lf"><label>用户名</label><input name="username" autocomplete="username" autocapitalize="off" required>
  <label>密码</label><input name="password" type="password" autocomplete="current-password" required>
  <div id="totpBox" hidden><label>二次验证码（验证器 App 里的 6 位数字）</label>
  <input name="totp" inputmode="numeric" autocomplete="one-time-code" maxlength="8"></div>
  <div class="err" id="lerr">${esc(msg||'')}</div><button class="pri" style="width:100%">登录</button></form>
  ${CAN_REG ? '<p class="mute" style="margin-top:12px">没有账号？<a href="#" id="toreg">注册</a></p>' : ''}</div>`);
  if ($('#toreg')) $('#toreg').onclick = ev => { ev.preventDefault(); registerView(); };
  $('#lf').onsubmit = async ev => {
    ev.preventDefault(); const f = new FormData(ev.target); const b = Object.fromEntries(f);
    try { await api('/auth/login', b); await boot(); }
    catch (e) { if (e.data && e.data.need_totp) { $('#totpBox').hidden = false; $('input[name=totp]').focus(); }
      $('#lerr').textContent = e.message; }
  };
}

// ---------- 访客链接 ----------
async function guestView(token) {
  let info; try { info = await api('/auth/guest/' + encodeURIComponent(token)); }
  catch (e) { view(`<div class="card narrow"><h2>访客链接</h2><p class="err">${esc(e.message)}</p><a href="/">去登录</a></div>`); return; }
  if (!info.usable) { view(`<div class="card narrow"><h2>访客链接</h2><p class="err">这个链接已过期、已撤销或已用完。</p>
    <p class="mute">已经用这个链接建过账号的，可以 <a href="/">直接登录</a>。</p></div>`); return; }
  view(`<div class="card narrow"><h2>访客邀请</h2>
  <p class="mute">可访问：${info.devices.map(d=>`<span class="tag">${esc(d)}</span>`).join('')}<br>
  权限：${PERM[info.perm]} · 有效期到 ${fmt(info.expires)}</p>
  <form id="gf"><label>给自己起个用户名</label><input name="username" autocapitalize="off" required>
  <label>设置密码</label><input name="password" type="password" autocomplete="new-password" required>
  <div class="err" id="gerr"></div><button class="pri" style="width:100%">创建访客账号并进入</button></form></div>`);
  $('#gf').onsubmit = async ev => {
    ev.preventDefault(); const b = Object.fromEntries(new FormData(ev.target)); b.token = token;
    try { await api('/auth/guest/redeem', b); history.replaceState(null, '', '/'); await boot(); }
    catch (e) { $('#gerr').textContent = e.message; }
  };
}

// ---------- 强制开启 TOTP ----------
function totpBlock(id) {
  return `<div id="${id}"><button class="pri" data-act="totp-setup">生成二次验证密钥</button></div>`;
}
async function totpSetup(box, done) {
  const r = await api('/auth/totp/setup', {});
  const grouped = r.secret.replace(/(.{4})/g, '$1 ').trim();
  box.innerHTML = `<p class="mute">在验证器 App（Google Authenticator、1Password、微软验证器等）里选「手动输入密钥」，填下面这串：</p>
  <div class="secret mono">${esc(grouped)}</div><details><summary class="mute">otpauth 链接</summary>
  <div class="mono">${esc(r.uri)}</div></details><label>输入 App 里显示的 6 位验证码确认</label>
  <div class="row"><input class="grow" id="tc" inputmode="numeric" maxlength="8"><button class="pri" id="tcb">确认开启</button></div>
  <div class="err" id="terr"></div>`;
  $('#tcb').onclick = async () => { try { await api('/auth/totp/confirm', {code: $('#tc').value}); done(); }
    catch (e) { $('#terr').textContent = e.message; } };
}
function mustTotpView() {
  view(`<div class="card narrow"><h2>先开启二次验证</h2>
  <p class="mute">管理员和开发者账号必须开启二次验证（TOTP）后才能使用设备。</p>${totpBlock('mt')}</div>`);
  $('#mt button').onclick = () => totpSetup($('#mt'), boot).catch(e => alertBox(e.message));
}
function alertBox(msg) { const el = $('#toast'); el.textContent = msg; el.hidden = false; setTimeout(() => el.hidden = true, 4000); }

// ---------- 主界面 ----------
function shell() {
  const tabs = [['devices','设备']];
  if (ME.role !== 'guest') tabs.push(['mydev','我的设备'], ['links','访客链接']);
  if (ME.role === 'admin') tabs.push(['users','账号'], ['audit','审计']);
  tabs.push(['me','个人设置']);
  view(`<div class="tabs"><button onclick="location.href='/app'">← 统一界面</button>${tabs.map(([k,n])=>`<button data-tab="${k}" class="${TAB===k?'on':''}">${n}</button>`).join('')}</div>
  <div id="pane"></div>`);
  document.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { TAB = b.dataset.tab; shell(); });
  ({devices: devicesPane, mydev: myDevicesPane, users: usersPane, links: linksPane, audit: auditPane, me: mePane}[TAB] || devicesPane)()
    .catch(e => { if (e.status === 401) loginView('登录已过期，请重新登录'); else $('#pane').innerHTML = `<p class="err">${esc(e.message)}</p>`; });
}

async function openDevice(name, sameTab) {
  const w = sameTab ? null : window.open('', '_blank');
  try { const r = await api(`/api/devices/${encodeURIComponent(name)}/open`, {});
    if (w) { w.opener = null; w.location = r.url; } else location.href = r.url; }
  catch (e) { if (w) w.close(); alertBox(e.message); }
}

function devCard(d) {
  return `<div class="dev">
    <div class="nm"><span class="dot ${d.online?'on':''}"></span>${esc(d.label || d.name)}</div>
    <div class="host">${esc(d.url.replace(/^https?:\/\//,''))}</div>
    <div><span class="tag ${d.online?'':'mute'}">${d.online?'在线':'离线 · '+ago(d.last_seen)}</span><span class="tag mute">${d.mine?'我的':PERM[d.perm]}</span>
    ${d.mine?'':`<span class="mute">来自 ${esc(d.owner)}</span>`}</div>
    <div class="row" style="margin-top:6px"><button class="pri sm" data-open="${esc(d.name)}">打开</button></div></div>`;
}

async function devicesPane() {
  const p = $('#pane');
  const r = await api('/api/devices'); DEVS = r.devices;
  if (!p.isConnected) return;
  const mine = DEVS.filter(d => d.mine), shared = DEVS.filter(d => !d.mine);
  if (!DEVS.length) { p.innerHTML = `<div class="card"><p class="mute">还没有可访问的设备。${ME.role!=='guest'?'到「我的设备」里绑定一台开着麻薯的电脑，或者请别人把设备分享给你。':'你现在是访客，请把用户名（'+esc(ME.username)+'）告诉设备的主人，请TA在「我的设备」里把麻薯分享给你。'}</p></div>`; return; }
  p.innerHTML = (mine.length ? `<h3>我的设备</h3><div class="devs">${mine.map(devCard).join('')}</div>` : '') +
    (shared.length ? `<h3>分享给我的</h3><div class="devs">${shared.map(devCard).join('')}</div>` : '') +
    `<p class="mute">每台设备在独立的${PORTS?'端口':'子域名'}里打开，可以同时开多台互不干扰。</p>`;
  p.querySelectorAll('[data-open]').forEach(b => b.onclick = () => openDevice(b.dataset.open));
  clearTimeout(timer); timer = setTimeout(() => { if (TAB === 'devices' && ME) devicesPane().catch(()=>{}); }, 15000);
}

async function myDevicesPane() {
  const p = $('#pane');
  const d = await api('/api/my/devices');
  if (!p.isConnected) return;
  const status = x => `<span class="dot ${x.online?'on':''}"></span><b>${esc(x.label || x.name)}</b>${x.label?`<span class="mute">${esc(x.name)}</span>`:''}
    ${x.registered?'':'<span class="tag mute">未注册</span>'}${x.disabled?'<span class="tag bad">已停用</span>':''}
    <span class="mute">${x.online?'在线':'最后在线 '+ago(x.last_seen)}</span>`;
  p.innerHTML = `<div class="card"><h2>绑定一台设备</h2>
    <p class="mute">在要接入的电脑（开着麻薯）上执行生成的命令即可绑定到你的账号。${PORTS?'每台设备分到一个独立端口（地址在设备列表里），':`设备名会成为子域名（例如 studio → studio.${esc(location.hostname)}），`}设备名只能用小写字母、数字和 -。</p>
    <form id="df" class="row"><input class="grow" name="name" placeholder="设备名，如 studio" autocapitalize="off" required>
    <input class="grow" name="label" placeholder="麻薯名字（可选），如 工作室 Mac" maxlength="60"><button class="pri">生成绑定命令</button></form>
    <p class="mute">一台设备只对应一个麻薯，有自己的连接密钥；名字会显示在设备列表、分享和访客页里，没填就显示设备名。</p>
    <div class="err" id="derr"></div><div id="dcode"></div></div>
  <div class="card list"><h2>我的设备</h2>${d.devices.map(x => `<div class="item" data-did="${x.id}">
    <div class="row">${status(x)}</div>
    <div class="mute" style="margin:6px 0">分享给：${x.shares.map(s => `<span class="tag">${esc(s.username)} · ${PERM[s.perm]}
      <a href="#" data-unshare="${s.user_id}" title="取消分享">×</a></span>`).join('') || '还没分享给任何人'}</div>
    <div class="row"><input class="grow" data-suser placeholder="对方用户名" autocapitalize="off">
      <select data-sperm style="width:auto"><option value="read">只读</option><option value="control">可控制</option></select>
      <button class="sm pri" data-act="share">分享</button></div>
    <div class="row" style="margin-top:6px"><input class="grow" data-label value="${esc(x.label)}" placeholder="麻薯名字（留空显示设备名）" maxlength="60">
      <button class="sm" data-act="rename">保存名字</button></div>
    <div class="row" style="margin-top:6px"><button class="sm" data-act="code">重新绑定（新命令）</button>
    <button class="sm" data-act="toggle">${x.disabled?'启用':'停用'}</button><button class="sm bad" data-act="del">删除</button></div>
    <div data-code></div></div>`).join('') || '<p class="mute">还没有绑定设备</p>'}</div>
  ${ME.role==='admin' && d.others.length ? `<div class="card list"><h2>其他人的设备（管理员）</h2>
    <p class="mute">管理员只能停用或删除，不能访问或替主人分享。</p>${d.others.map(x => `<div class="item" data-did="${x.id}" data-other>
    <div class="row">${status(x)}<span class="tag mute">主人 ${esc(x.owner)}</span></div>
    <div class="row" style="margin-top:6px"><button class="sm" data-act="toggle">${x.disabled?'启用':'停用'}</button>
    <button class="sm bad" data-act="del">删除</button></div></div>`).join('')}</div>` : ''}`;
  const showCode = (el, r) => el.innerHTML = `<div class="secret"><div class="mute">1 小时内有效、只能用一次。在那台电脑的麻薯目录里执行：</div>
    <div class="mono">${esc(r.command)}</div></div>`;
  $('#df').onsubmit = async ev => { ev.preventDefault();
    try { const r = await api('/api/my/devices', Object.fromEntries(new FormData(ev.target))); await myDevicesPane(); showCode($('#dcode'), r); }
    catch (e) { $('#derr').textContent = e.message; } };
  p.querySelectorAll('[data-did]').forEach(item => {
    const id = item.dataset.did;
    item.querySelectorAll('[data-unshare]').forEach(a => a.onclick = async ev => { ev.preventDefault();
      await api(`/api/my/devices/${id}/shares/delete`, {user_id: +a.dataset.unshare}).catch(e => alertBox(e.message)); myDevicesPane(); });
    item.querySelectorAll('[data-act]').forEach(b => b.onclick = async () => {
      try {
        if (b.dataset.act === 'share') { await api(`/api/my/devices/${id}/shares`, {username: $('[data-suser]', item).value.trim(), perm: $('[data-sperm]', item).value}); return myDevicesPane(); }
        if (b.dataset.act === 'rename') { await api(`/api/my/devices/${id}`, {label: $('[data-label]', item).value.trim()}); alertBox('名字已保存'); return myDevicesPane(); }
        if (b.dataset.act === 'code') return showCode($('[data-code]', item), await api(`/api/my/devices/${id}/code`, {}));
        if (b.dataset.act === 'toggle') { await api(`/api/my/devices/${id}`, {disabled: b.textContent === '停用'}); return myDevicesPane(); }
        if (b.dataset.act === 'del') return confirmBtn(b, async () => { await api(`/api/my/devices/${id}`, undefined, 'DELETE').catch(e => alertBox(e.message)); myDevicesPane(); });
      } catch (e) { alertBox(e.message); }
    });
  });
}

async function usersPane() {
  const p = $('#pane');
  const u = await api('/api/admin/users');
  if (!p.isConnected) return;
  $('#pane').innerHTML = `<div class="card"><h2>新建账号</h2><form id="uf" class="row">
    <input class="grow" name="username" placeholder="用户名" autocapitalize="off" required>
    <input class="grow" name="password" type="password" placeholder="初始密码" autocomplete="new-password" required>
    <select name="role" style="width:auto"><option value="guest">访客</option><option value="member" selected>开发者</option><option value="admin">管理员</option></select>
    <button class="pri">创建</button></form><div class="err" id="uerr"></div>
    <p class="mute">身份只有管理员能改：访客（自助注册默认，只能看到被分配的设备）、开发者（能绑定自己的麻薯、分配给别人）、管理员。
    设备的访问权限由设备主人分配。</p></div>
  <div class="card list">${u.users.map(x => `<div class="item" data-uid="${x.id}">
    <div class="row"><b>${esc(x.username)}</b>${x.id!==ME.id?`<select data-role style="width:auto;padding:3px 8px">${['guest','member','admin'].map(r=>`<option value="${r}" ${r===x.role?'selected':''}>${ROLE[r]}</option>`).join('')}</select>`:`<span class="tag">${ROLE[x.role]}</span>`}
    ${x.totp_enabled?'<span class="tag">TOTP</span>':''}${x.active?'':'<span class="tag bad">'+(x.disabled?'已停用':'已失效')+'</span>'}
    <span class="mute">${x.sessions} 个登录${x.note?' · '+esc(x.note):''}</span></div>
    <div class="mute" style="margin:4px 0">${x.owned.length?'拥有：'+x.owned.map(n=>`<span class="tag">${esc(n)}</span>`).join(''):''}
      ${x.grants.length?' 可访问：'+x.grants.map(g=>`<span class="tag mute">${esc(g.device)} · ${PERM[g.perm]}</span>`).join(''):''}
      ${!x.owned.length && !x.grants.length ? '没有设备' : ''}</div>
    <div class="row">${x.id!==ME.id?`<button class="sm" data-act="kick">踢下线</button>
      <button class="sm" data-act="toggle">${x.disabled?'启用':'停用'}</button>
      <button class="sm" data-act="pw">重置密码</button>${x.totp_enabled?'<button class="sm" data-act="rtotp">重置 TOTP</button>':''}
      <button class="sm bad" data-act="del" title="名下设备会一起删除">删除</button>`:'<span class="mute">（你自己）</span>'}</div></div>`).join('')}</div>`;
  $('#uf').onsubmit = async ev => { ev.preventDefault();
    try { await api('/api/admin/users', Object.fromEntries(new FormData(ev.target))); shell(); } catch (e) { $('#uerr').textContent = e.message; } };
  document.querySelectorAll('[data-uid]').forEach(item => {
    const uid = item.dataset.uid;
    const rs = $('[data-role]', item);
    if (rs) rs.onchange = async () => { try { await api(`/api/admin/users/${uid}`, {role: rs.value}); alertBox('身份已改，对方需要重新登录'); shell(); }
      catch (e) { alertBox(e.message); shell(); } };
    item.querySelectorAll('[data-act]').forEach(b => b.onclick = async () => {
      const act = b.dataset.act, run = async fn => { try { await fn(); shell(); } catch (e) { alertBox(e.message); } };
      if (act === 'kick') return run(() => api(`/api/admin/users/${uid}/kick`, {}));
      if (act === 'toggle') return run(() => api(`/api/admin/users/${uid}`, {disabled: b.textContent === '停用'}));
      if (act === 'rtotp') return confirmBtn(b, () => run(() => api(`/api/admin/users/${uid}`, {reset_totp: true})));
      if (act === 'del') return confirmBtn(b, () => run(() => api(`/api/admin/users/${uid}`, undefined, 'DELETE')));
      if (act === 'pw') { const row = b.parentElement; if ($('[data-npw]', row)) return;
        row.insertAdjacentHTML('beforeend', `<input data-npw type="password" placeholder="新密码" class="grow" autocomplete="new-password"><button class="sm pri" data-pwok>保存</button>`);
        $('[data-pwok]', row).onclick = () => run(() => api(`/api/admin/users/${uid}`, {password: $('[data-npw]', row).value})); }
    });
  });
}

async function linksPane() {
  const p = $('#pane');
  const [l, d] = await Promise.all([api('/api/my/guest-links'), api('/api/my/devices')]);
  if (!p.isConnected) return;
  $('#pane').innerHTML = `<div class="card"><h2>生成访客链接</h2>
    <p class="mute">给没有账号的人临时访问你的设备：对方打开链接自己设个密码就能用，到期或撤销后立即失效。</p><form id="lf2">
    <label>可访问的设备（只能选你自己的）</label><div class="row">${d.devices.map(x => `<label class="row" style="margin:0;color:inherit">
      <input type="checkbox" name="dev" value="${x.id}"> ${esc(x.name)}</label>`).join('') || '<span class="mute">先在「我的设备」里绑定设备</span>'}</div>
    <div class="row"><div class="grow"><label>权限</label><select name="perm"><option value="read">只读</option><option value="control">可控制</option></select></div>
    <div class="grow"><label>有效期（小时）</label><input name="ttl_hours" type="number" value="24" min="1" max="2160"></div>
    <div class="grow"><label>可用次数（能建几个访客账号）</label><input name="max_uses" type="number" value="1" min="1" max="100"></div></div>
    <label>备注</label><input name="label" placeholder="给谁的">
    <div class="err" id="lerr2"></div><button class="pri">生成</button></form><div id="lurl"></div></div>
  <div class="card list">${l.links.map(x => `<div class="item"><div class="row"><b>#${x.id}</b><span class="mute">${esc(x.label)}</span>
    ${x.usable?'<span class="tag">可用</span>':`<span class="tag mute">${x.revoked?'已撤销':(x.expires*1000<Date.now()?'已过期':'已用完')}</span>`}
    <span class="tag mute">${PERM[x.perm]}</span>${x.creator!==ME.username?`<span class="mute">由 ${esc(x.creator)} 发出</span>`:''}</div>
    <div class="mute">设备：${x.device_names.map(esc).join('、')} · 已用 ${x.uses}/${x.max_uses} · 到期 ${fmt(x.expires)}
    ${x.guests.length?'<br>访客：'+x.guests.map(esc).join('、'):''}</div>
    ${x.revoked?'':`<button class="sm bad" data-revoke="${x.id}">撤销（访客立即失效）</button>`}</div>`).join('') || '<p class="mute">还没有访客链接</p>'}</div>`;
  $('#lf2').onsubmit = async ev => { ev.preventDefault(); const f = new FormData(ev.target);
    const b = {devices: f.getAll('dev').map(Number), perm: f.get('perm'), ttl_hours: +f.get('ttl_hours'), max_uses: +f.get('max_uses'), label: f.get('label')};
    try { const r = await api('/api/my/guest-links', b); await linksPane();
      $('#lurl').innerHTML = `<div class="secret"><div class="mute">链接只显示这一次，复制发给访客：</div><div class="mono">${esc(r.url)}</div></div>`;
    } catch (e) { $('#lerr2').textContent = e.message; } };
  document.querySelectorAll('[data-revoke]').forEach(b => b.onclick = () => confirmBtn(b, async () => {
    await api(`/api/my/guest-links/${b.dataset.revoke}/revoke`, {}).catch(e => alertBox(e.message)); shell(); }));
}

async function auditPane() {
  const p = $('#pane');
  const r = await api('/api/admin/audit?limit=200');
  if (!p.isConnected) return;
  $('#pane').innerHTML = `<div class="card" style="overflow-x:auto"><table><tr><th>时间</th><th>动作</th><th>用户</th>
    <th class="hide-sm">IP</th><th>设备</th><th>详情</th></tr>${r.audit.map(a => `<tr><td>${fmt(a.ts)}</td><td>${esc(ACT[a.action]||a.action)}</td>
    <td>${esc(a.user)}</td><td class="hide-sm">${esc(a.ip)}</td><td>${esc(a.device)}</td><td>${esc([a.detail, a.status && a.status !== 200 ? a.status : ''].filter(Boolean).join(' · '))}</td></tr>`).join('')}</table></div>`;
}

async function mePane() {
  $('#pane').innerHTML = `<div class="card"><h2>修改密码</h2><form id="pf">
    <label>原密码</label><input name="old" type="password" autocomplete="current-password" required>
    <label>新密码</label><input name="new" type="password" autocomplete="new-password" required>
    <div class="err" id="perr"></div><button class="pri">保存</button></form></div>
  ${ME.role === 'guest' ? '' : `<div class="card"><h2>二次验证</h2>${ME.totp_enabled ? `<p class="ok">已开启</p>${!ME.totp_required?`<div class="row">
    <input class="grow" id="dpw" type="password" placeholder="输入密码关闭"><button class="sm bad" id="tdis">关闭</button></div>`:'<p class="mute">你的身份必须开启二次验证，不能关闭。</p>'}`
    : `<p class="mute">${ME.totp_required?'你的身份必须开启二次验证。':'可选。'}开启后登录要多输一次验证器 App 里的 6 位数字。</p>${totpBlock('ts')}`}</div>`}
  <div class="card"><h2>登录设备</h2><p class="mute">退出所有地方的登录（包括已经打开的设备页面）。</p><button class="bad" id="lall">全部退出</button></div>`;
  $('#pf').onsubmit = async ev => { ev.preventDefault();
    try { await api('/auth/password', Object.fromEntries(new FormData(ev.target))); ev.target.reset(); alertBox('密码已修改，其他登录已退出'); }
    catch (e) { $('#perr').textContent = e.message; } };
  if ($('#ts button')) $('#ts button').onclick = () => totpSetup($('#ts'), boot).catch(e => alertBox(e.message));
  if ($('#tdis')) $('#tdis').onclick = async () => { try { await api('/auth/totp/disable', {password: $('#dpw').value}); boot(); } catch (e) { alertBox(e.message); } };
  $('#lall').onclick = b => confirmBtn(b.target, async () => { await api('/auth/logout-all', {}); loginView(); });
}

async function boot() {
  const m = location.pathname.match(/^\/guest\/([A-Za-z0-9_-]+)/);
  try { const r = await api('/auth/me'); ME = r.user; PORTS = r.route_by === 'port'; header();
    if (r.must_totp) return mustTotpView();
    const open = new URLSearchParams(location.search).get('open');
    if (open) { history.replaceState(null, '', '/');
      // 防循环：同一台设备 20 秒内被弹回来第二次，说明设备页的登录 cookie 没生效，停下来提示
      const k = 'mg_open_' + open, last = +sessionStorage.getItem(k) || 0;
      if (Date.now() - last > 20000) { sessionStorage.setItem(k, Date.now()); return openDevice(open, true); }
      sessionStorage.removeItem(k);
      alertBox('进入设备失败：浏览器没有保存设备页的登录状态（检查是否禁用了 cookie）'); }
    if (m) history.replaceState(null, '', '/');
    const tabq = new URLSearchParams(location.search).get('tab');      // 设备页右上角账号入口：/?tab=me
    if (tabq && ['devices','mydev','links','users','audit','me'].includes(tabq)) { TAB = tabq; history.replaceState(null, '', '/'); }
    else if (!m) return location.replace('/app');      // 登录后默认进统一界面；这里的卡片页作管理页（/?tab=…）
    shell();
  } catch (e) { if (e.data && e.data.allow_register === false) CAN_REG = false;
    if (m) return guestView(m[1]); loginView(); }
}
document.addEventListener('DOMContentLoaded', () => {
  $('#logout').onclick = async () => { await api('/auth/logout', {}).catch(()=>{}); loginView(); };
  boot();
});
"""

PAGE = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="same-origin"><title>麻薯远程</title><style>{STYLE}</style></head>
<body><header><b>麻薯远程</b><span class="sp"></span><span class="who" id="who"></span>
<button class="sm" id="logout" hidden>退出</button></header>
<main id="app"><p class="mute">加载中…</p></main>
<div id="toast" hidden style="position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#1f2328;color:#fff;
padding:10px 16px;border-radius:8px;font-size:14px;max-width:90vw"></div>
<script>{SCRIPT}</script></body></html>"""


def message_page(title, text, main_origin):
    return f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1"><title>{html.escape(title)} · 麻薯远程</title>
<style>{STYLE}</style></head><body><header><b>麻薯远程</b></header><main><div class="card narrow">
<h2>{html.escape(title)}</h2><p>{html.escape(text)}</p><p><a href="{html.escape(main_origin if main_origin.endswith('/app') else main_origin + '/')}" target="_top">回到主站</a></p></div></main></body></html>"""


# 统一界面打开设备时 iframe 地址是 /__gw/enter?t=…#/chat/<频道>：hash 不发给服务器，这里原样带到 /，深链到对应位置
ENTER_PAGE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>进入设备…</title></head>
<body style="font:15px -apple-system,sans-serif;color:#6b7280;padding:40px;text-align:center">正在进入…
<script>if (/^#\\/[\\w%./-]*$/.test(location.hash)) location.replace('/' + location.hash); else location.replace('/')</script><noscript><a href="/">继续</a></noscript></body></html>"""


# ---------- 统一界面 /app：左侧设备树（各设备的项目 / 会话状态点），右侧 iframe 嵌设备麻薯 ----------
APP_STYLE = """
html,body{height:100%}body{display:flex;flex-direction:column;overflow:hidden}
header .menu{display:none}header .cur{color:var(--mute);font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;min-width:0}
.shell{flex:1;display:flex;min-height:0}
#tree{width:300px;flex:0 0 300px;overflow-y:auto;background:var(--card);border-right:1px solid var(--line);padding:8px 0 24px}
#stage{flex:1;position:relative;min-width:0;background:var(--bg)}
#stage iframe{position:absolute;inset:0;width:100%;height:100%;border:0;background:#fff}
#stage .note{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;padding:24px;text-align:center}
#stage .note .card{max-width:420px}
.dv{border-bottom:1px solid var(--line)}.dv:last-child{border-bottom:0}
.dv-h{display:flex;align-items:center;gap:6px;padding:10px 12px;cursor:pointer;user-select:none}
.dv-h:hover,.it:hover{background:#f3f2ee}.dv-h .nm{font-weight:600;flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dv-h .car{color:var(--mute);font-size:11px;width:12px;transition:transform .15s}.dv.open .dv-h .car{transform:rotate(90deg)}
.dv.off .dv-h .nm,.dv.off .it{color:#9ca3af}.dv-b{display:none;padding:0 0 8px}.dv.open .dv-b{display:block}
.dv-sub{padding:0 12px 4px 30px;color:var(--mute);font-size:12px}
.it{display:flex;align-items:center;gap:6px;padding:5px 12px 5px 30px;cursor:pointer;font-size:14px;min-width:0}
.it .t{flex:1;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}.it.pj{font-weight:600;margin-top:4px}
.it.ss{padding-left:46px;font-size:13px}.it .n{color:var(--mute);font-size:12px}
.it.on,.dv-h.on{background:#e6efeb}.it.on .t{color:var(--acc)}
.badge{display:inline-block;min-width:18px;padding:0 5px;border-radius:9px;background:#d97706;color:#fff;font-size:11px;
line-height:18px;text-align:center;font-weight:600}
.sd{flex:0 0 8px;width:8px;height:8px;border-radius:50%;background:#c7c7c7}
.st-approve,.st-answer{background:#d97706}.st-blocked,.st-stuck,.st-apierr{background:var(--bad)}
.st-busy,.st-followup{background:var(--ok);box-shadow:0 0 0 3px #17803d22}
.st-relay,.st-queued,.st-waiting,.st-peer,.st-wait,.st-close_pending{background:#2563eb}.st-done{background:#7c3aed}
.dot.err{background:#d97706}
.empty{padding:16px;color:var(--mute);font-size:13px}
.foot{padding:12px;font-size:12px;color:var(--mute)}
#scrim{display:none}
@media (max-width:760px){
  header .menu{display:inline-block}
  #tree{position:fixed;top:0;bottom:0;left:0;z-index:5;width:86vw;max-width:340px;transform:translateX(-102%);transition:transform .2s;
    box-shadow:2px 0 16px #0002;padding-top:12px}
  body.drawer #tree{transform:none}
  body.drawer #scrim{display:block;position:fixed;inset:0;background:#0004;z-index:4}
  header{padding:8px 10px;gap:6px}header>b,header .who{display:none}
  header button,header a{white-space:nowrap;flex:0 0 auto}header .cur{flex:1 1 auto}header .sp{display:none}
}
"""

APP_SCRIPT = r"""
const $ = (s, el=document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ago = t => { if(!t) return '从未'; const s = Date.now()/1000 - t; if (s < 90) return '刚刚';
  if (s < 3600) return Math.round(s/60)+' 分钟前'; if (s < 86400) return Math.round(s/3600)+' 小时前'; return Math.round(s/86400)+' 天前'; };
const PERM = {read:'只读', control:'可控制'}, ROLE = {admin:'管理员', member:'开发者', guest:'访客'};
const ST = {approve:'待审批', answer:'待回复', relay:'待回复', busy:'执行中', queued:'排队中', waiting:'等后台', peer:'等会话',
  followup:'收尾后追加中', close_pending:'等结单审核', idle:'空闲', blocked:'阻塞', wait:'等待', done:'已完成', off:'空闲', rest:'空闲',
  stuck:'可能卡住', apierr:'API 报错'};
const MAIN = 'assistant';
let ME = null, DEVS = [], SEL = null, timer = null;
const FRAMES = {};          // 设备名 → iframe：每台设备一个，切换只显隐，不重复登录、不串台
const OPEN = new Set(JSON.parse(localStorage.getItem('mg_tree_open') || '[]'));
const CLOSED_PJ = new Set(JSON.parse(localStorage.getItem('mg_tree_pj_closed') || '[]'));
try { SEL = JSON.parse(localStorage.getItem('mg_sel') || 'null'); } catch (e) {}

async function api(path, body) {
  const opt = {method: body === undefined ? 'GET' : 'POST', headers: {}, credentials: 'same-origin'};
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  let data = {}; try { data = await r.json(); } catch (e) {}
  if (!r.ok) { const e = new Error(data.error || ('HTTP ' + r.status)); e.status = r.status; e.data = data; throw e; }
  return data;
}
function toast(msg) { const el = $('#toast'); el.textContent = msg; el.hidden = false; setTimeout(() => el.hidden = true, 4000); }
const sd = k => `<span class="sd st-${esc(k)}" title="${esc(ST[k] || k)}"></span>`;
const badge = n => n ? `<span class="badge" title="${n} 件待处理">${n}</span>` : '';
const saveSets = () => { localStorage.setItem('mg_tree_open', JSON.stringify([...OPEN]));
  localStorage.setItem('mg_tree_pj_closed', JSON.stringify([...CLOSED_PJ])); };

function devHtml(d) {
  const open = OPEN.has(d.name), on = d.status !== 'offline';
  const tag = d.mine ? '' : `<span class="tag mute" title="来自 ${esc(d.owner)}">${PERM[d.perm] || ''}</span>`;
  const isSel = SEL && SEL.dev === d.name;
  let body = '';
  if (d.status === 'offline') body = `<div class="it ${isSel ? 'on' : ''}" data-dev="${esc(d.name)}" data-ch="${MAIN}"><span class="sd"></span>
    <span class="t">离线 · 最后在线 ${ago(d.last_seen)}</span></div>`;
  else if (d.status === 'error') body = `<div class="dv-sub">在线，但取不到状态：${esc(d.error || '')}（右侧仍可打开）</div>`;
  if (on) {
    const a = d.assistant || {state: 'rest', pending: 0};
    body += `<div class="it ${isSel && SEL.ch === MAIN ? 'on' : ''}" data-dev="${esc(d.name)}" data-ch="${MAIN}" title="${esc(a.detail || '')}">
      ${sd(a.state)}<span class="t">主脑</span>${badge(a.pending)}</div>`;
    for (const p of d.projects || []) {
      const pk = d.name + '|' + p.id, pjOpen = !CLOSED_PJ.has(pk);
      body += `<div class="it pj ${isSel && SEL.ch === p.id ? 'on' : ''}" data-dev="${esc(d.name)}" data-ch="${esc(p.id)}" title="${esc(p.detail || '')}">
        ${sd(p.state)}<span class="t">${esc(p.title)}</span>${badge(p.pending)}
        ${p.sessions.length ? `<span class="n" data-pj="${esc(pk)}" title="展开 / 收起会话">${pjOpen ? '▾' : '▸ ' + p.sessions.length}</span>` : ''}</div>`;
      if (pjOpen) for (const s of p.sessions) {
        const ch = p.id + '/' + s.key;
        body += `<div class="it ss ${isSel && SEL.ch === ch ? 'on' : ''}" data-dev="${esc(d.name)}" data-ch="${esc(ch)}" title="${esc((ST[s.state] || '') + (s.detail ? ' · ' + s.detail : ''))}">
          ${sd(s.state)}<span class="t">${s.num != null ? `<span class="n">#${s.num}</span> ` : ''}${esc(s.title || s.key)}</span>${badge(s.pending)}</div>`;
      }
    }
    if (d.status === 'ok' && !(d.projects || []).length) body += '<div class="dv-sub">还没有项目</div>';
  }
  return `<div class="dv ${open ? 'open' : ''} ${on ? '' : 'off'}" data-name="${esc(d.name)}">
    <div class="dv-h ${isSel && !SEL.ch ? 'on' : ''}" data-head="${esc(d.name)}"><span class="car">▶</span>
      <span class="dot ${d.status === 'ok' ? 'on' : (d.status === 'error' ? 'err' : '')}"></span>
      <span class="nm" title="${esc(d.url)}">${esc(d.label || d.name)}</span>${tag}${badge(d.pending)}</div>
    <div class="dv-b">${body}</div></div>`;
}

function renderTree() {
  const t = $('#tree');
  if (!DEVS.length) {
    t.innerHTML = `<div class="empty">还没有可访问的设备。${ME && ME.role !== 'guest' ? '到 <a href="/?tab=mydev">我的设备</a> 绑定一台开着麻薯的电脑，或请别人把设备分享给你。'
      : '你现在是访客，请把用户名告诉设备主人，请 TA 把麻薯分享给你。'}</div>`; return;
  }
  const mine = DEVS.filter(d => d.mine), shared = DEVS.filter(d => !d.mine);
  t.innerHTML = (shared.length && mine.length ? '<div class="dv-sub" style="padding-top:6px">我的设备</div>' : '') + mine.map(devHtml).join('')
    + (shared.length ? '<div class="dv-sub" style="padding-top:10px">分享给我的</div>' + shared.map(devHtml).join('') : '')
    + `<div class="foot">每 10 秒刷新状态。<a href="/?tab=mydev">管理设备、分享和访客链接</a></div>`;
}

function curTitle() {
  if (!SEL) return '';
  const d = DEVS.find(x => x.name === SEL.dev); if (!d) return '';
  let what = '主脑';
  if (SEL.ch && SEL.ch !== MAIN) {
    const [pid, key] = SEL.ch.split(/\/(.*)/s);
    const p = (d.projects || []).find(x => x.id === pid);
    const s = p && key ? p.sessions.find(x => x.key === key) : null;
    what = s ? `${s.num != null ? '#' + s.num + ' ' : ''}${s.title || s.key}` : (p ? p.title : SEL.ch);
  }
  return `${d.label || d.name} · ${what}`;
}

function note(html) {
  let n = $('#stage .note'); if (!n) { n = document.createElement('div'); n.className = 'note'; $('#stage').append(n); }
  n.innerHTML = html; n.hidden = !html;
}

async function select(devName, ch, fromClick) {
  const d = DEVS.find(x => x.name === devName); if (!d) return;
  SEL = {dev: devName, ch: ch || MAIN}; localStorage.setItem('mg_sel', JSON.stringify(SEL));
  OPEN.add(devName); saveSets();
  document.body.classList.remove('drawer');
  renderTree(); $('#cur').textContent = curTitle();
  for (const [n, f] of Object.entries(FRAMES)) f.hidden = n !== devName;
  if (d.status === 'offline') {
    note(`<div class="card"><h2>${esc(d.label || d.name)} 离线</h2><p class="mute">设备没有连上网关（最后在线 ${ago(d.last_seen)}）。
      设备恢复联网后左侧会自动变回在线，再点一次即可。其他设备不受影响。</p></div>`);
    if (FRAMES[devName]) FRAMES[devName].hidden = true;
    return;
  }
  note('');
  const hash = '#/chat/' + encodeURIComponent(SEL.ch);
  let f = FRAMES[devName];
  if (f && !fromClick && f.dataset.ready) return;
  if (f && f.dataset.ready) { f.src = d.url + '/' + hash; f.hidden = false; return; }   // 同一文档只改 hash：不刷新、不重新登录
  try {
    const r = await api(`/api/devices/${encodeURIComponent(devName)}/open`, {});
    if (!f) { f = document.createElement('iframe'); f.title = d.label || d.name;
      f.setAttribute('allow', 'clipboard-read; clipboard-write; fullscreen');
      f.setAttribute('referrerpolicy', 'no-referrer'); FRAMES[devName] = f; $('#stage').append(f); }
    f.src = r.url + hash; f.dataset.ready = '1';
    f.hidden = !(SEL && SEL.dev === devName);
  } catch (e) {
    if (e.status === 401) return location.replace('/');
    note(`<div class="card"><h2>打不开 ${esc(d.label || d.name)}</h2><p class="err">${esc(e.message)}</p></div>`);
  }
}

function reloadDevice(name) { const f = FRAMES[name]; if (f) { f.remove(); delete FRAMES[name]; } }

async function refresh() {
  clearTimeout(timer);
  try {
    const r = await api('/api/overview');
    const prev = Object.fromEntries(DEVS.map(d => [d.name, d.status]));
    DEVS = r.devices;
    for (const d of DEVS) {
      if (prev[d.name] === 'offline' && d.status !== 'offline' && FRAMES[d.name]) reloadDevice(d.name);   // 断线重连后重新进入
    }
    for (const n of Object.keys(FRAMES)) if (!DEVS.find(d => d.name === n)) reloadDevice(n);   // 权限被收回
    renderTree(); $('#cur').textContent = curTitle();
    if (SEL && DEVS.find(d => d.name === SEL.dev)) {
      const d = DEVS.find(x => x.name === SEL.dev);
      if (d.status === 'offline' || !FRAMES[SEL.dev] || (prev[SEL.dev] === 'offline')) select(SEL.dev, SEL.ch);
    }
  } catch (e) {
    if (e.status === 401) return location.replace('/');
    if (e.status === 403) return location.replace('/');      // 要先开二次验证：主站会引导
  }
  timer = setTimeout(refresh, document.hidden ? 30000 : 10000);      // 标签页在后台时放慢
}

async function boot() {
  try { const r = await api('/auth/me'); ME = r.user; if (r.must_totp) return location.replace('/'); }
  catch (e) { return location.replace('/'); }
  $('#who').textContent = `${ME.username} · ${ROLE[ME.role] || ME.role}`;
  await refresh();
  if (SEL && !DEVS.find(d => d.name === SEL.dev)) SEL = null;
  if (!SEL) { const d = DEVS.find(x => x.status === 'ok') || DEVS[0]; if (d) { OPEN.add(d.name); SEL = {dev: d.name, ch: MAIN}; } }
  if (SEL) select(SEL.dev, SEL.ch);
  else note('<div class="card"><p class="mute">左侧选一台设备开始。</p></div>');
}

document.addEventListener('DOMContentLoaded', () => {
  $('#tree').addEventListener('click', ev => {
    const pj = ev.target.closest('[data-pj]');
    if (pj) { ev.stopPropagation(); const k = pj.dataset.pj; CLOSED_PJ.has(k) ? CLOSED_PJ.delete(k) : CLOSED_PJ.add(k); saveSets(); renderTree(); return; }
    const it = ev.target.closest('[data-ch]');
    if (it) return select(it.dataset.dev, it.dataset.ch, true);
    const h = ev.target.closest('[data-head]');
    if (h) { const n = h.dataset.head; OPEN.has(n) ? OPEN.delete(n) : OPEN.add(n); saveSets(); renderTree(); }
  });
  $('#menu').onclick = () => document.body.classList.toggle('drawer');
  $('#scrim').onclick = () => document.body.classList.remove('drawer');
  $('#newtab').onclick = async () => { if (!SEL) return;
    const w = window.open('', '_blank');
    try { const r = await api(`/api/devices/${encodeURIComponent(SEL.dev)}/open`, {}); w.opener = null; w.location = r.url + '#/chat/' + encodeURIComponent(SEL.ch); }
    catch (e) { w.close(); toast(e.message); } };
  $('#reload').onclick = () => { if (SEL) { reloadDevice(SEL.dev); select(SEL.dev, SEL.ch, true); } };
  $('#logout').onclick = async () => { await api('/auth/logout', {}).catch(() => {}); location.replace('/'); };
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  boot();
});
"""

APP_PAGE = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover">
<meta name="referrer" content="same-origin"><title>麻薯远程 · 统一界面</title><style>{STYLE}{APP_STYLE}</style></head>
<body><header><button class="sm menu" id="menu" title="设备列表">☰ 设备</button><b>麻薯远程</b><span class="cur" id="cur"></span>
<span class="sp"></span><span class="who" id="who"></span><button class="sm" id="reload" title="重新进入当前设备（登录过期或页面卡住时用）">↻</button><button class="sm hide-sm" id="newtab" title="在新标签页打开当前设备">新标签打开</button>
<a class="sm" href="/?tab=mydev" style="font-size:13px">管理</a><button class="sm" id="logout">退出</button></header>
<div class="shell"><nav id="tree"><div class="empty">加载中…</div></nav><div id="scrim"></div><section id="stage"></section></div>
<div id="toast" hidden style="position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#1f2328;color:#fff;
padding:10px 16px;border-radius:8px;font-size:14px;max-width:90vw;z-index:9"></div>
<script>{APP_SCRIPT}</script></body></html>"""
