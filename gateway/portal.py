"""主站页面（单页，内联 CSS/JS，不依赖外部资源）与提示页。手机优先布局。"""
import html
import json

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
.dev[hidden]{display:none}
.dev .nm{font-weight:600;font-size:16px}.dev .host{color:var(--mute);font-size:12px;word-break:break-all}
.dot{display:inline-block;width:8px;height:8px;border-radius:50%;margin-right:6px;background:#bbb}.dot.on{background:var(--ok)}
.tag{display:inline-block;font-size:12px;padding:1px 8px;border-radius:10px;background:#eef2f0;color:var(--acc);margin-right:4px}
.tag.mute{background:#f1f1f1;color:var(--mute)}.tag.bad{background:#fdecea;color:var(--bad)}
.err{color:var(--bad);font-size:13px;min-height:18px;margin-top:8px}.ok{color:var(--ok)}
.mute{color:var(--mute);font-size:13px}.mono{font-family:ui-monospace,Menlo,monospace;font-size:13px;word-break:break-all}
.secret{background:#f4f4f2;border:1px dashed var(--line);border-radius:8px;padding:10px;margin:8px 0}
table{width:100%;border-collapse:collapse;font-size:13px}td,th{padding:6px 4px;border-bottom:1px solid var(--line);text-align:left;vertical-align:top}
.list .item{border-bottom:1px solid var(--line);padding:10px 0}.list .item:last-child{border-bottom:0}
.manage-dialog{width:min(540px,calc(100% - 24px));max-height:calc(100dvh - 24px);padding:0;border:1px solid var(--line);
border-radius:12px;color:var(--ink);background:var(--card)}
.manage-dialog::backdrop{background:#1f23286b}.manage-dialog form{display:flex;flex-direction:column;max-height:calc(100dvh - 28px)}
.manage-dialog .dialog-body{overflow:auto;padding:16px}.manage-dialog .dialog-actions{padding:12px 16px;border-top:1px solid var(--line);justify-content:flex-end}
.manage-dialog button{min-height:44px}.changes{margin:4px 0 12px}.changes dt{font-weight:600}.changes dd{margin:0 0 8px;overflow-wrap:anywhere}
.audit-detail{min-width:150px}.audit-detail details{margin-top:5px}.audit-detail summary{cursor:pointer;color:var(--acc)}
.device-search{max-width:340px;margin:0 0 12px}
@media (max-width:600px){main{padding:10px}.narrow{margin:16px auto}.hide-sm{display:none}}
"""

SCRIPT = r"""
const $ = (s, el=document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const fmt = t => t ? new Date(t*1000).toLocaleString() : '—';
const ago = t => { if(!t) return '从未'; const s = Date.now()/1000 - t; if (s < 90) return '刚刚';
  if (s < 3600) return Math.round(s/60)+' 分钟前'; if (s < 86400) return Math.round(s/3600)+' 小时前'; return Math.round(s/86400)+' 天前'; };
const PERM = {read:'只读', control:'可控制'}, ROLE = {superadmin:'超级管理员', admin:'管理员', member:'开发者', guest:'访客'};
const isSuper = () => ME?.role === 'superadmin';
const ACT = {login:'登录', register:'自助注册', register_fail:'注册失败', register_locked:'注册被限流', login_fail:'登录失败', login_totp_fail:'验证码错误', login_locked:'登录被锁定', login_inactive:'停用账号登录',
  logout:'退出', logout_all:'全部退出', password_change:'改密码', totp_enable:'开启二次验证', totp_disable:'关闭二次验证',
  guest_redeem:'访客注册', open_denied:'打开设备被拒', user_create:'建账号', user_update:'改账号', user_delete:'删账号', user_kick:'踢下线',
  device_create:'加设备', device_update:'改设备', device_code:'生成设备码', device_delete:'删设备', device_register:'设备注册',
  device_register_fail:'设备注册失败', device_connect_fail:'设备密钥无效', device_online:'设备上线', device_offline:'设备离线',
  device_enter:'进入设备', grant_set:'授权', grant_delete:'收回授权', guest_link_create:'建访客链接', guest_link_revoke:'撤销访客链接',
  proxy:'远程操作', proxy_denied:'越权访问', proxy_blocked:'拦截危险操作',
  superadmin_open:'超管打开设备', superadmin_action:'超管操作', superadmin_bind:'绑定超级管理员',
  superadmin_revoke:'撤销超级管理员', superadmin_proof:'部署身份核对', share_set:'分享设备', share_delete:'撤销分享'};
let ME = null, TAB = 'devices', DEVS = [], timer = null, PORTS = false, requestedDevice = '';

async function api(path, body, method, phase) {
  const opt = {method: method || (body === undefined ? 'GET' : 'POST'), headers: {}, credentials: 'same-origin'};
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  if (phase) opt.headers['X-Mashu-Confirmation'] = phase;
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

function detailHtml(value, key) {
  if (key === '到期时间') return esc(fmt(value));
  if (Array.isArray(value)) return value.length
    ? value.map(v => detailHtml(v)).join(['状态','角色','显示名','分享权限'].includes(key) ? ' → ' : '、') : '无';
  if (value && typeof value === 'object') return '<dl class="changes">' + Object.entries(value)
    .map(([k, v]) => `<dt>${esc(k)}</dt><dd>${detailHtml(v, k)}</dd>`).join('') + '</dl>';
  return esc(value);
}

let confirmingChange = false;
async function adminApi(path, body, method='POST') {
  if (!isSuper()) return api(path, body, method);
  if (confirmingChange) return null;
  confirmingChange = true;
  try { return await confirmChange(path, body || {}, method); }
  finally { confirmingChange = false; }
}
async function confirmChange(path, changes, method) {
  const prep = await api(path, changes, method, 'prepare');
  return new Promise(resolve => {
    const d = document.createElement('dialog');
    d.className = 'manage-dialog';
    d.setAttribute('aria-labelledby', 'change-title');
    d.innerHTML = `<form><div class="dialog-body">
      <h2 id="change-title">${esc(prep.action)}</h2><p>操作者 ${esc(prep.actor)}</p>${detailHtml(prep.detail)}
      <label>本人密码<input type="password" autocomplete="current-password" name="password" required></label>
      ${prep.need_totp ? '<label>二次验证码<input name="totp" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" required></label>' : ''}
      <p class="mute">请核对后在 2 分钟内确认。</p><div class="err" role="alert" hidden></div></div>
      <div class="row dialog-actions"><button type="button" data-cancel autofocus>取消</button><button class="pri" type="submit">验证并执行</button></div></form>`;
    document.body.append(d);
    d.showModal();
    const form = $('form', d), cancel = $('[data-cancel]', d), submit = $('button[type=submit]', d), err = $('.err', d);
    let sent = false;
    const close = () => { d.close(); d.remove(); };
    cancel.onclick = async () => {
      submit.disabled = cancel.disabled = true;
      await api(path, {confirmation:prep.confirmation}, method, 'cancel').catch(() => {});
      close();
      resolve(null);
    };
    d.oncancel = ev => { ev.preventDefault(); if (!cancel.disabled) cancel.click(); };
    form.onsubmit = async ev => {
      ev.preventDefault();
      if (sent || submit.disabled) return;
      const credentials = Object.fromEntries(new FormData(form));
      sent = true;
      submit.disabled = cancel.disabled = true;
      try {
        const result = await api(path, {...credentials, changes, confirmation:prep.confirmation}, method, 'apply');
        close(); resolve(result);
      } catch (error) {
        form.reset();
        err.hidden = false;
        err.textContent = error.message;
        err.scrollIntoView({block:'nearest'});
        cancel.disabled = false;
        cancel.textContent = '关闭';
        cancel.onclick = () => { close(); resolve(null); };
        cancel.focus();
      }
    };
  });
}

const confirmLegacy = (btn, fn) => isSuper() ? fn() : confirmBtn(btn, fn);

function deviceSearch(input, list, devices) {
  input.oninput = () => {
    const query = input.value.trim().toLowerCase();
    const rows = list.children;
    let matches = 0;
    devices.forEach((d, i) => {
      const has = [d.name, d.label, d.owner].some(s => String(s || '').toLowerCase().includes(query));
      rows[i].hidden = !has;
      if (has) matches++;
    });
    const empty = input.parentElement.querySelector('[data-no-match]');
    if (empty) empty.hidden = matches > 0;
  };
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
  const r = await adminApi('/auth/totp/setup', {});
  if (!r) return;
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
  if (ME.role !== 'guest') tabs.push(['mydev',isSuper()?'设备管理':'我的设备'], ['links','访客链接']);
  if (ME.role === 'admin' || isSuper()) tabs.push(['users','账号'], ['audit','审计']);
  tabs.push(['me','个人设置']);
  view(`<div class="tabs"><button onclick="location.href='/app'">← 统一界面</button>${tabs.map(([k,n])=>`<button data-tab="${k}" class="${TAB===k?'on':''}">${n}</button>`).join('')}</div>
  <div id="pane"></div>`);
  document.querySelectorAll('[data-tab]').forEach(b => b.onclick = () => { requestedDevice = ''; TAB = b.dataset.tab; shell(); });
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
    <div><span class="tag ${d.disabled?'bad':d.online?'':'mute'}">${d.disabled?'已停用':d.online?'在线':'离线 · '+ago(d.last_seen)}</span>
    <span class="tag mute">${d.mine?'主人权限':d.access_source==='superadmin'?'超级管理员权限':PERM[d.perm]||'无访问权限'}</span>
    ${isSuper() || !d.mine?`<span class="mute">主人 ${esc(d.owner || '未知')}</span>`:''}</div>
    <div class="row" style="margin-top:6px">${d.disabled?'':`<button class="pri sm" data-open="${esc(d.name)}">打开</button>`}
    ${isSuper()?`<a href="/?tab=mydev&device=${encodeURIComponent(d.name)}">管理</a>`:''}</div></div>`;
}

async function devicesPane() {
  const p = $('#pane');
  const r = await api('/api/devices'); DEVS = r.devices;
  if (!p.isConnected) return;
  const mine = DEVS.filter(d => d.mine), shared = DEVS.filter(d => !d.mine);
  if (!DEVS.length) { p.innerHTML = `<div class="card"><p class="mute">还没有可访问的设备。${ME.role!=='guest'?'到「我的设备」里绑定一台开着麻薯的电脑，或者请别人把设备分享给你。':'你现在是访客，请把用户名（'+esc(ME.username)+'）告诉设备的主人，请TA在「我的设备」里把麻薯分享给你。'}</p></div>`; return; }
  const search = $('#device-search', p)?.value || '';
  p.innerHTML = isSuper() ? `<div><label for="device-search">搜索设备</label><input id="device-search" class="device-search" placeholder="设备名或主人">
    <p class="mute" data-no-match hidden>没有匹配的设备</p><div class="devs">${DEVS.map(devCard).join('')}</div></div>` :
    (mine.length ? `<h3>我的设备</h3><div class="devs">${mine.map(devCard).join('')}</div>` : '') +
    (shared.length ? `<h3>分享给我的</h3><div class="devs">${shared.map(devCard).join('')}</div>` : '') +
    `<p class="mute">每台设备在独立的${PORTS?'端口':'子域名'}里打开，可以同时开多台互不干扰。</p>`;
  if (isSuper()) {
    const input = $('#device-search', p);
    input.value = search;
    deviceSearch(input, $('.devs', p), DEVS);
    input.oninput();
  }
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
  <div class="card list"><h2>${isSuper()?'全部设备':'我的设备'}</h2>
    ${isSuper()?'<div><label for="managed-search">搜索设备</label><input id="managed-search" class="device-search" placeholder="设备名或主人"><p class="mute" data-no-match hidden>没有匹配的设备</p></div>':''}
    <div data-managed-list>${d.devices.map(x => `<div class="item" data-did="${x.id}">
    <div class="row">${status(x)}${isSuper()?`<span class="tag mute">主人 ${esc(x.owner || '未知')}</span>
      <span class="tag mute">${x.mine?'主人权限':'超级管理员权限'}</span>`:''}</div>
    <div class="mute" style="margin:6px 0">分享给：${x.shares.map(s => `<span class="tag">${esc(s.username)} · ${PERM[s.perm]}
      ${s.guest_link_id ? s.revoked ? ' · 链接已撤销' : ' · 到期 ' + fmt(s.expires) : ''}${s.disabled?' · 已停用':''}
      <a href="#" data-unshare="${s.user_id}" title="撤销分享" aria-label="撤销 ${esc(s.username)} 的分享">×</a></span>`).join('') || '还没分享给任何人'}</div>
    <div class="row"><input class="grow" data-suser placeholder="对方用户名" autocapitalize="off">
      <select data-sperm style="width:auto"><option value="read">只读</option><option value="control">可控制</option></select>
      <button class="sm pri" data-act="share">分享</button></div>
    <div class="row" style="margin-top:6px"><input class="grow" data-label value="${esc(x.label)}" placeholder="麻薯名字（留空显示设备名）" maxlength="60">
      <button class="sm" data-act="rename">保存名字</button></div>
    <div class="row" style="margin-top:6px"><button class="sm" data-act="code">${x.registered?'更换绑定命令':'生成绑定命令'}</button>
    ${isSuper()?'<button class="sm bad" data-act="unlink">解绑</button>':''}
    <button class="sm" data-act="toggle">${x.disabled?'启用':'停用'}</button><button class="sm bad" data-act="del">删除</button></div>
    ${isSuper()?`<details style="margin-top:8px"><summary>转移主人</summary>
      <label>新主人账号<input data-new-owner autocapitalize="off"></label>
      <label class="row"><input type="checkbox" data-keep-shares>保留其他账号的正式分享</label>
      <button class="sm bad" data-act="transfer">核对转移影响</button></details>`:''}
    <div data-code></div></div>`).join('')}</div>${d.devices.length?'':'<p class="mute">还没有绑定设备</p>'}</div>
  ${ME.role==='admin' && d.others.length ? `<div class="card list"><h2>其他人的设备（管理员）</h2>
    <p class="mute">管理员只能停用或删除，不能访问或替主人分享。</p>${d.others.map(x => `<div class="item" data-did="${x.id}" data-other>
    <div class="row">${status(x)}<span class="tag mute">主人 ${esc(x.owner)}</span></div>
    <div class="row" style="margin-top:6px"><button class="sm" data-act="toggle">${x.disabled?'启用':'停用'}</button>
    <button class="sm bad" data-act="del">删除</button></div></div>`).join('')}</div>` : ''}`;
  const showCode = (el, r) => el.innerHTML = `<div class="secret"><div class="mute">1 小时内有效、只能用一次。在那台电脑的麻薯目录里执行：</div>
    <div class="mono">${esc(r.command)}</div></div>`;
  if (isSuper()) {
    const input = $('#managed-search', p);
    deviceSearch(input, $('[data-managed-list]', p), d.devices);
    input.value = requestedDevice;
    input.oninput();
  }
  $('#df').onsubmit = async ev => { ev.preventDefault();
    try { const r = await adminApi('/api/my/devices', Object.fromEntries(new FormData(ev.target))); if (r) { await myDevicesPane(); showCode($('#dcode'), r); } }
    catch (e) { $('#derr').textContent = e.message; } };
  p.querySelectorAll('[data-did]').forEach(item => {
    const id = item.dataset.did;
    item.querySelectorAll('[data-unshare]').forEach(a => a.onclick = async ev => { ev.preventDefault();
      try { if (await adminApi(`/api/my/devices/${id}/shares/delete`, {user_id: +a.dataset.unshare})) await myDevicesPane(); }
      catch (e) { alertBox(e.message); } });
    item.querySelectorAll('[data-act]').forEach(b => b.onclick = async () => {
      try {
        const path = `/api/my/devices/${id}`;
        const change = async (suffix, body, method) => { if (await adminApi(path + suffix, body, method)) await myDevicesPane(); };
        if (b.dataset.act === 'share') return await change('/shares', {username: $('[data-suser]', item).value.trim(), perm: $('[data-sperm]', item).value});
        if (b.dataset.act === 'rename') return await change('', {label: $('[data-label]', item).value.trim()});
        if (b.dataset.act === 'code') { const r = await adminApi(path + '/code', {}); if (r) showCode($('[data-code]', item), r); return; }
        if (b.dataset.act === 'toggle') return await change('', {disabled: b.textContent === '停用'});
        if (b.dataset.act === 'unlink') return await change('/unlink', {});
        if (b.dataset.act === 'transfer') return await change('/transfer', {
          username: $('[data-new-owner]', item).value.trim(), keep_shares: $('[data-keep-shares]', item).checked});
        if (b.dataset.act === 'del') return confirmLegacy(b, () => change('', undefined, 'DELETE').catch(e => alertBox(e.message)));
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
    设备访问权限由设备主人分配，唯一超级管理员可以管理全部设备。</p></div>
  <div class="card list">${u.users.map(x => `<div class="item" data-uid="${x.id}">
    <div class="row"><b>${esc(x.username)}</b>${x.id!==ME.id && x.role!=='superadmin' && !x.guest_link_id?`<select data-role aria-label="${esc(x.username)} 的角色" style="width:auto;padding:3px 8px">${['guest','member','admin'].map(r=>`<option value="${r}" ${r===x.role?'selected':''}>${ROLE[r]}</option>`).join('')}</select>`:`<span class="tag">${x.guest_link_id?'限时访客':ROLE[x.role]}</span>`}
    ${x.totp_enabled?'<span class="tag">TOTP</span>':''}${x.active?'':'<span class="tag bad">'+(x.disabled?'已停用':'已失效')+'</span>'}
    <span class="mute">${x.sessions} 个登录${x.note?' · '+esc(x.note):''}</span></div>
    <div class="mute" style="margin:4px 0">${x.owned.length?'拥有：'+x.owned.map(n=>`<span class="tag">${esc(n)}</span>`).join(''):''}
      ${x.grants.length?' 可访问：'+x.grants.map(g=>`<span class="tag mute">${esc(g.device)} · ${PERM[g.perm]}</span>`).join(''):''}
      ${!x.owned.length && !x.grants.length ? '没有设备' : ''}</div>
    <div class="row">${x.id!==ME.id && x.role!=='superadmin'?`<button class="sm" data-act="kick">撤销会话</button>
      <button class="sm" data-act="toggle">${x.disabled?'启用':'停用'}</button>
      ${isSuper()?'<button class="sm" data-act="note">编辑备注</button>':''}
      <button class="sm" data-act="pw">重置密码</button>${x.totp_enabled?'<button class="sm" data-act="rtotp">重置 TOTP</button>':''}
      <button class="sm bad" data-act="del" title="名下设备会一起删除">删除</button>`:
      `<span class="mute">${x.role==='superadmin'?'账号受保护':'你自己'}</span>`}</div></div>`).join('')}</div>`;
  $('#uf').onsubmit = async ev => { ev.preventDefault();
    try { if (await adminApi('/api/admin/users', Object.fromEntries(new FormData(ev.target)))) shell(); } catch (e) { $('#uerr').textContent = e.message; } };
  document.querySelectorAll('[data-uid]').forEach(item => {
    const uid = item.dataset.uid;
    const rs = $('[data-role]', item);
    if (rs) rs.onchange = async () => { try { if (await adminApi(`/api/admin/users/${uid}`, {role: rs.value})) alertBox('身份已改，对方需要重新登录'); shell(); }
      catch (e) { alertBox(e.message); shell(); } };
    item.querySelectorAll('[data-act]').forEach(b => b.onclick = async () => {
      const path = `/api/admin/users/${uid}`;
      const act = b.dataset.act, run = async (body, method, suffix='') => {
        try { if (await adminApi(path + suffix, body, method)) shell(); } catch (e) { alertBox(e.message); } };
      if (act === 'kick') return run({}, 'POST', '/kick');
      if (act === 'toggle') return run({disabled: b.textContent === '停用'});
      if (act === 'rtotp') return confirmLegacy(b, () => run({reset_totp: true}));
      if (act === 'del') return confirmLegacy(b, () => run(undefined, 'DELETE'));
      if (act === 'note') { const row = b.parentElement; if ($('[data-note]', row)) return;
        const account = u.users.find(x => x.id === +uid);
        row.insertAdjacentHTML('beforeend', `<input data-note class="grow" aria-label="备注" value="${esc(account.note)}" maxlength="200">
          <button class="sm pri" data-note-save>保存备注</button>`);
        $('[data-note-save]', row).onclick = () => run({note: $('[data-note]', row).value}); }
      if (act === 'pw') { const row = b.parentElement; if ($('[data-npw]', row)) return;
        row.insertAdjacentHTML('beforeend', `<input data-npw type="password" placeholder="新密码" class="grow" autocomplete="new-password"><button class="sm pri" data-pwok>保存</button>`);
        $('[data-pwok]', row).onclick = () => run({password: $('[data-npw]', row).value}); }
    });
  });
}

async function linksPane() {
  const p = $('#pane');
  const [l, d] = await Promise.all([api('/api/my/guest-links'), api('/api/my/devices')]);
  if (!p.isConnected) return;
  $('#pane').innerHTML = `<div class="card"><h2>生成访客链接</h2>
    <p class="mute">访客打开链接后可创建限时账号，到期或撤销后失效。</p><form id="lf2">
    <label>可访问的设备${isSuper()?'':'（你自己的设备）'}</label><div class="row">${d.devices.map(x => `<label class="row" style="margin:0;color:inherit">
      <input type="checkbox" name="dev" value="${x.id}"> ${esc(x.name)}${isSuper()?' · '+esc(x.owner):''}</label>`).join('') || '<span class="mute">请先绑定设备</span>'}</div>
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
    try { const r = await adminApi('/api/my/guest-links', b); if (!r) return; await linksPane();
      $('#lurl').innerHTML = `<div class="secret"><div class="mute">链接只显示这一次，复制发给访客：</div><div class="mono">${esc(r.url)}</div></div>`;
    } catch (e) { $('#lerr2').textContent = e.message; } };
  document.querySelectorAll('[data-revoke]').forEach(b => b.onclick = () => confirmLegacy(b, async () => {
    try { if (await adminApi(`/api/my/guest-links/${b.dataset.revoke}/revoke`, {})) shell(); } catch (e) { alertBox(e.message); } }));
}

async function auditPane(before) {
  const p = $('#pane');
  const r = await api('/api/admin/audit?limit=200' + (before ? '&before=' + before : ''));
  if (!p.isConnected) return;
  const auditRow = a => {
    let action = ACT[a.action] || a.action;
    let detail = esc([a.detail, a.status && a.status !== 200 ? a.status : ''].filter(Boolean).join(' · '));
    if (a.action === 'superadmin_action') {
      const {动作, 结果, 原因, ...fields} = JSON.parse(a.detail);
      action = 动作;
      const tone = 结果 === '拒绝' ? 'bad' : 结果 === '取消' ? 'mute' : '';
      detail = `<span class="tag ${tone}">${esc(结果)}</span>${原因?`<span>${esc(原因)}</span>`:''}
        <details><summary>查看变更</summary>${detailHtml(fields)}</details>`;
    }
    return `<tr><td>${fmt(a.ts)}</td><td>${esc(action)}</td><td>${esc(a.user)}</td>
      <td class="hide-sm">${esc(a.ip)}</td><td>${esc(a.device)}</td><td class="audit-detail">${detail}</td></tr>`;
  };
  $('#pane').innerHTML = `<div class="card" style="overflow-x:auto"><table><tr><th>时间</th><th>动作</th><th>用户</th>
    <th class="hide-sm">IP</th><th>设备</th><th>详情</th></tr>${r.audit.map(auditRow).join('')}</table>
    <div class="row" style="margin-top:12px">${before?'<button data-audit-newest>最新记录</button>':''}
    ${r.before?'<button data-audit-older>更早记录</button>':''}</div></div>`;
  if ($('[data-audit-newest]', p)) $('[data-audit-newest]', p).onclick = () => auditPane().catch(e => alertBox(e.message));
  if ($('[data-audit-older]', p)) $('[data-audit-older]', p).onclick = () => auditPane(r.before).catch(e => alertBox(e.message));
}

async function mePane() {
  $('#pane').innerHTML = `<div class="card"><h2>修改密码</h2><form id="pf">
    ${isSuper()?'':'<label>原密码</label><input name="old" type="password" autocomplete="current-password" required>'}
    <label>新密码</label><input name="new" type="password" autocomplete="new-password" required>
    <div class="err" id="perr"></div><button class="pri">保存</button></form></div>
  ${ME.role === 'guest' ? '' : `<div class="card"><h2>二次验证</h2>${ME.totp_enabled ? `<p class="ok">已开启</p>${!ME.totp_required?`<div class="row">
    <input class="grow" id="dpw" type="password" placeholder="输入密码关闭"><button class="sm bad" id="tdis">关闭</button></div>`:'<p class="mute">你的身份必须开启二次验证，不能关闭。</p>'}`
    : `<p class="mute">${ME.totp_required?'你的身份必须开启二次验证。':'可选。'}开启后登录要多输一次验证器 App 里的 6 位数字。</p>${totpBlock('ts')}`}</div>`}
  <div class="card"><h2>登录设备</h2><p class="mute">退出所有地方的登录（包括已经打开的设备页面）。</p><button class="bad" id="lall">全部退出</button></div>
  ${ME.role==='admin'? `<details class="card"><summary>核对部署账号</summary><form id="proof">
    <p class="mute">由本人操作，仅在和部署负责人核对时生成。核对码 5 分钟有效，请勿发到群聊或文档。</p>
    <label>本人密码<input type="password" name="password" autocomplete="current-password" required></label>
    ${ME.totp_enabled?'<label>二次验证码<input name="totp" inputmode="numeric" autocomplete="one-time-code" pattern="[0-9]{6}" required></label>':''}
    <button type="submit" style="margin-top:10px">生成核对码</button><div class="err" role="alert"></div><div data-proof></div>
  </form></details>`:''}`;
  $('#pf').onsubmit = async ev => { ev.preventDefault();
    try { if (await adminApi('/auth/password', Object.fromEntries(new FormData(ev.target)))) { ev.target.reset(); alertBox('密码已修改，其他登录已退出'); } }
    catch (e) { $('#perr').textContent = e.message; } };
  if ($('#ts button')) $('#ts button').onclick = () => totpSetup($('#ts'), boot).catch(e => alertBox(e.message));
  if ($('#tdis')) $('#tdis').onclick = async () => { try { await api('/auth/totp/disable', {password: $('#dpw').value}); boot(); } catch (e) { alertBox(e.message); } };
  $('#lall').onclick = b => confirmBtn(b.target, async () => { await api('/auth/logout-all', {}); loginView(); });
  if ($('#proof')) $('#proof').onsubmit = async ev => {
    ev.preventDefault();
    const f = ev.currentTarget, result = $('[data-proof]', f), err = $('.err', f);
    result.textContent = err.textContent = '';
    const credentials = Object.fromEntries(new FormData(f));
    f.reset();
    try {
      const r = await api('/api/superadmin/deployment-proof', credentials);
      result.innerHTML = `<div class="secret"><div>登录账号 ${esc(r.username)}</div><div class="mono">账号标识 ${esc(r.identity)}</div>
        <div class="mono">部署核对码 ${esc(r.proof)}</div></div>`;
    } catch (e) { err.textContent = e.message; }
  };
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
    const query = new URLSearchParams(location.search);      // 设备页右上角账号入口：/?tab=me
    const tabq = query.get('tab');
    if (tabq && ['devices','mydev','links','users','audit','me'].includes(tabq)) {
      TAB = tabq;
      requestedDevice = tabq === 'mydev' ? query.get('device') || '' : '';
      history.replaceState(null, '', '/');
    }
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


# 统一界面打开设备时 iframe 地址是 /__gw/enter?t=…&embed=1#/chat/<频道>：hash 不发给服务器，这里原样带到 /，深链到对应位置。
# embed=1 且确实在框架里（设备页只许主站嵌，见 device_frame_headers）时，把主站 origin 记进本标签页的 sessionStorage：
# 设备麻薯页据此进入内嵌模式（隐藏自己的侧栏）、只向这个 origin 发切会话通知（#47）。新标签直接打开不带 embed，照常显示侧栏。
# shell=1：请新版设备页显示自己的完整侧栏，最上面留一行给网关画「设备 + 账号」；shell=2（别人的设备）：显示完整侧栏但不留那一行，网关保留自己的顶栏。
# soft=1：只是打开设备，没指定去哪，新版设备页回到上次的样子。老版设备页不认这几项，照旧隐藏侧栏、按 hash 打开。
ENTER_TEMPLATE = """<!doctype html><html lang="zh-CN"><head><meta charset="utf-8"><title>进入设备…</title></head>
<body style="font:15px -apple-system,sans-serif;color:#6b7280;padding:40px;text-align:center">正在进入…
<script>try { const t = localStorage.getItem('mashu.theme') || 'auto'; if (t === 'dark' || (t === 'auto' && matchMedia('(prefers-color-scheme: dark)').matches)) document.documentElement.style.background = '#1a1917'; } catch (e) {}
try { const q = location.search, o = {origin: __MAIN_ORIGIN__}, sh = /[?&]shell=([12])(&|$)/.exec(q);
  if (sh) { o.shell = Number(sh[1]); if (/[?&]soft=1(&|$)/.test(q)) o.soft = 1; }
  if (/[?&]embed=1(&|$)/.test(q) && window.top !== window.self) sessionStorage.setItem('mashu.gwEmbed', JSON.stringify(o)); else sessionStorage.removeItem('mashu.gwEmbed'); } catch (e) {}
if (/^#\\/[\\w%./-]*$/.test(location.hash)) location.replace('/' + location.hash); else location.replace('/')</script><noscript><a href="/">继续</a></noscript></body></html>"""


def enter_page(main_origin):
    return ENTER_TEMPLATE.replace('__MAIN_ORIGIN__', json.dumps(main_origin).replace('<', '\\u003c'))


ENTER_PAGE = enter_page('')


# ---------- 统一界面 /app：左侧 麻薯置顶 / Bots（下挂 worker）/ 工作区 三段 + 搜索、设备筛选、状态胶囊（#48），右侧 iframe 嵌设备麻薯（#45、#47） ----------
APP_STYLE = """
html,body{height:100%}body{display:flex;flex-direction:column;overflow:hidden}
header .menu{display:none}
/* 顶栏一行 36px（#71）：麻薯远程 + 面包屑 | 发布胶囊、↻、⧉、头像菜单；和设备页对话头之间只有一条细线 */
header.gw-top{--accent:#d4733f;--accent-soft:rgba(212,115,63,.12);--blue:#4a80b8;--red:#cf4b3a;--hov:rgba(36,34,28,.06);
height:36px;flex:none;padding:0 8px 0 14px;gap:6px;z-index:6}
header.gw-top>b{font-size:14px;flex:none;margin-right:4px}
.crumbs{display:flex;align-items:center;gap:1px;min-width:0;flex:0 1 auto;font-size:13px;color:var(--mute);white-space:nowrap;overflow:hidden}
.crumbs .cb{min-width:0;flex:0 1 auto;overflow:hidden;text-overflow:ellipsis;padding:2px 5px;border-radius:6px;color:var(--mute);text-decoration:none}
.crumbs a.cb{flex:0 2 auto}.crumbs a.cb:hover{background:var(--hov);color:var(--ink)}
.crumbs .cb.last{color:var(--ink);font-weight:600}
.crumbs .cb-sep{font-style:normal;color:#bdb8ad;flex:none}
.ib{flex:none;width:28px;height:28px;padding:0;display:inline-flex;align-items:center;justify-content:center;border:0;border-radius:7px;background:none;color:var(--mute)}
.ib:hover{background:var(--hov);color:var(--ink)}
.acct{position:relative;flex:none}
.av-btn{display:inline-flex;align-items:center;gap:2px;height:28px;padding:0 4px 0 2px;border:0;border-radius:999px;background:none;color:var(--mute)}
.av-btn:hover,.av-btn[aria-expanded=true]{background:var(--hov)}
.av-c{flex:none;width:24px;height:24px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;background:var(--acc);color:#fff;font-weight:700;font-size:12px}
.rel-cap{display:inline-flex;flex:none;align-items:center;gap:5px;height:24px;padding:0 9px;margin-right:2px;border-radius:999px;border:1px solid var(--line);
background:var(--card);font-size:12px;font-weight:600;white-space:nowrap;cursor:pointer}
.rel-cap .rel-dot{width:7px;height:7px;border-radius:50%;background:currentColor}
.rel-cap.pend{color:var(--accent);border-color:color-mix(in srgb,var(--accent) 40%,var(--line));background:var(--accent-soft)}
.rel-cap.busy{color:var(--blue);border-color:color-mix(in srgb,var(--blue) 40%,var(--line));background:color-mix(in srgb,var(--blue) 9%,var(--card))}
.rel-cap.busy .rel-dot{animation:relblink 1.2s ease-in-out infinite}@keyframes relblink{50%{opacity:.3}}
.rel-cap.bad{color:var(--red);border-color:color-mix(in srgb,var(--red) 40%,var(--line));background:color-mix(in srgb,var(--red) 8%,var(--card))}
.menu-pop{position:absolute;top:calc(100% + 6px);right:0;z-index:20;min-width:236px;padding:6px;background:var(--card);border:1px solid var(--line);
border-radius:11px;box-shadow:0 8px 28px rgba(0,0,0,.13);font-size:13px;color:var(--ink)}
.menu-pop[hidden]{display:none}
.am-who{display:flex;align-items:center;gap:9px;padding:6px 8px 7px}.am-who b{display:block;font-size:13.5px}.am-who small{color:var(--mute);font-size:11.5px}
.am-who .av-c{width:28px;height:28px;font-size:13px}
.am-hr{height:1px;background:var(--line);margin:4px 2px}
.am-sec{padding:5px 9px 3px;font-size:11px;color:var(--mute)}
.am-i{display:flex;align-items:center;gap:10px;width:100%;padding:6px 9px;border:0;border-radius:7px;background:none;font-size:13px;color:var(--ink);text-align:left;text-decoration:none;cursor:pointer}
.am-i:hover,.am-v:hover{background:#f3f1ec}.am-k{margin-left:auto;color:var(--mute);font-size:11.5px;white-space:nowrap}
.am-views{display:flex;flex-wrap:wrap;gap:4px;padding:2px 6px 6px}
.am-v{display:inline-flex;align-items:center;gap:4px;height:26px;padding:0 9px;border:1px solid var(--line);border-radius:7px;background:var(--card);font-size:12.5px;cursor:pointer}
.am-v.on{border-color:var(--ink);background:var(--ink);color:#fff}
.am-v b{min-width:16px;height:16px;padding:0 4px;border-radius:8px;background:#d4733f;color:#fff;font-size:10.5px;line-height:16px;text-align:center}
.am-note{padding:6px 9px;color:var(--mute);font-size:12px;max-width:236px}
.am-sm{display:none}
.gw-rel{position:fixed;top:40px;right:12px;width:min(340px,calc(100vw - 16px));padding:12px 14px}
.gw-rel .rp-hd{font-weight:650;margin-bottom:8px}
.gw-rel .rp-dl{display:grid;grid-template-columns:auto 1fr;gap:4px 10px;margin:0;font-size:12.5px}
.gw-rel{max-height:min(75vh,620px);overflow-y:auto}
.gw-rel .rp-attempt{margin-top:10px;border-top:1px solid var(--line);padding-top:8px}
.gw-rel .rp-attempt summary{cursor:pointer;overflow-wrap:anywhere;font-weight:600}
.gw-rel .rp-attempt dl{margin-top:6px}
.gw-rel dt{color:var(--mute);white-space:nowrap}.gw-rel dd{margin:0;min-width:0;overflow-wrap:anywhere}
.gw-rel .rp-note{margin:8px 0;color:var(--mute);font-size:11.5px}.gw-rel .rp-acts{display:flex;justify-content:flex-end}
.shell{flex:1;display:flex;min-height:0}
#stage{flex:1;position:relative;min-width:0;background:var(--bg);display:grid;overflow:hidden}
#stage iframe{position:absolute;inset:0;width:100%;height:100%;border:0;background:#fff}
#play{grid-area:2/2;z-index:1;min-width:0;min-height:0;overflow:hidden;background:#fff;display:flex;flex-direction:column}
#play[hidden],#play iframe[hidden]{display:none}
#play .tools{border-bottom:1px solid var(--line);display:flex;align-items:center;padding:4px 8px;gap:4px}
#play strong{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;flex:1;font-size:13px;color:var(--mute)}
#play button{flex:none;padding:4px 6px;min-height:28px;border:0;border-radius:6px;white-space:nowrap}
#play button:hover{background:#f3f1ec}
#play iframe{position:static;flex:1;min-height:0}
#play:fullscreen{width:100%;height:100%}
/* 顶栏菜单打开时，点空白先关菜单，避免误点到下方的游戏。 */
body:has(#acctMenu:not([hidden]),#relpop:not([hidden]),#shellmenu:not([hidden])) #stage:has(#play) iframe{pointer-events:none}
#play [role=status]{margin:auto;text-align:center;padding:12px;font-size:14px}
#stage .note{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;padding:24px;text-align:center}
#stage .note .card{max-width:420px}
/* 左侧栏：配色、状态胶囊、mashu-box、seq-row、st-detail 照麻薯网页侧栏（web/style.css）精简一份；结构是 麻薯 / Bots / 工作区 三段（#48） */
#tree{--side:#f5f2ec;--card:#fff;--card-2:#f4f1eb;--line:#ece7df;--line-strong:#ddd6ca;--text:#27241f;--text-2:#55504a;--muted:#8a857c;
--faint:#b2aca0;--accent:#d4733f;--accent-soft:rgba(212,115,63,.12);--green:#3e9a5e;--amber:#d1962a;--red:#cf4b3a;--blue:#4a80b8;
--purple:#8a6fb0;--hover:rgba(36,34,28,.045);--shadow-card:0 1px 2px rgba(36,34,28,.06),0 1px 1px rgba(36,34,28,.03);
width:320px;flex:0 0 320px;display:flex;flex-direction:column;min-height:0;background:var(--side);border-right:1px solid var(--line);
color:var(--text);font-size:13.5px}
#tree button{font:inherit}
/* 筛选区（#73）：一行搜索 + 设备下拉，一行状态筛选（横向可滚，不截字）；列表滚动时下沿出一道阴影，看得出内容在它下面 */
.gs-top{position:relative;z-index:2;flex:none;padding:10px 0 0;border-bottom:1px solid var(--line);transition:box-shadow .15s}
.gs-top.sh{box-shadow:0 4px 10px -6px rgba(36,34,28,.22)}
.side-tools{display:flex;gap:6px;padding:0 10px 7px}
.side-tools input{flex:1;min-width:0;width:auto;height:30px;background:var(--card);border:1px solid var(--line);border-radius:8px;padding:0 10px;font-size:13px;outline:none}
.side-tools input:focus{border-color:var(--accent);box-shadow:0 0 0 3px var(--accent-soft)}
.dev-pick{flex:0 1 auto;min-width:0;max-width:118px;width:auto;height:30px;padding:0 4px 0 8px;font-size:12.5px;color:var(--text-2);background:var(--card);
border:1px solid var(--line);border-radius:8px;cursor:pointer;text-overflow:ellipsis}
.dev-pick:hover{border-color:var(--line-strong)}.dev-pick.on{color:var(--text);font-weight:600;border-color:var(--line-strong)}
.status-board{position:relative;display:flex;flex:none;gap:0;padding:0 4px 8px 6px;overflow-x:auto;scrollbar-width:none;
-webkit-mask-image:linear-gradient(90deg,#000 calc(100% - 18px),transparent);mask-image:linear-gradient(90deg,#000 calc(100% - 18px),transparent)}
.status-board::-webkit-scrollbar{display:none}
.status-board.end{-webkit-mask-image:none;mask-image:none}
.fcap{display:inline-flex;flex:none;align-items:center;gap:2px;height:24px;padding:0 5px;border-radius:999px;border:1px solid transparent;
background:none;font-size:11.5px;color:var(--text-2);white-space:nowrap;cursor:pointer}
.fcap b{font-weight:500;color:var(--faint);font-variant-numeric:tabular-nums}.fcap:hover{background:var(--hover)}
.fcap.on{background:var(--text);border-color:var(--text);color:var(--card)}.fcap.on b{color:rgba(255,255,255,.7)}
.fcap.f-need:not(.zero):not(.on){color:var(--accent);border-color:color-mix(in srgb,var(--accent) 35%,var(--line))}
.fcap.f-need:not(.zero):not(.on) b{color:var(--accent);font-weight:700}
#list{flex:1;overflow-y:auto;padding:4px 6px 16px}
/* 执行状态统一配色（与麻薯网页一致） */
.st-approve,.st-followup{--c:var(--amber)}.st-answer,.st-busy{--c:var(--accent)}.st-relay,.st-close_pending{--c:var(--purple)}
.st-queued{--c:var(--muted)}.st-idle,.st-done{--c:var(--green)}.st-blocked,.st-stuck,.st-apierr{--c:var(--red)}
.st-off,.st-rest,.st-archived{--c:var(--faint)}.st-waiting{--c:var(--blue)}.st-peer{--c:#0d9488}.st-wait{--c:#8c93a0}
.sdot{flex:none;display:inline-block;width:7px;height:7px;border-radius:50%;background:var(--c,#c7c7c7)}
.sdot.st-busy{animation:pulse 1.6s ease-in-out infinite}.sdot.st-stuck,.sdot.st-apierr{animation:pulse 1.2s ease-in-out infinite}
@keyframes pulse{50%{box-shadow:0 0 0 4px color-mix(in srgb,var(--accent) 22%,transparent)}}
.pill{flex:none;display:inline-flex;align-items:center;height:18px;padding:0 6px;border-radius:5px;font-size:11px;font-weight:500;
color:var(--c);background:color-mix(in srgb,var(--c) 13%,transparent);white-space:nowrap}
.pill.st-busy{background:var(--accent);color:#fff;font-weight:600}.pill.st-off,.pill.st-rest{color:var(--muted)}
.pill.st-approve{color:color-mix(in srgb,var(--amber) 78%,var(--text))}
.seq-row .pill .sdot{width:5px;height:5px;margin-right:4px}
.seq-row .pill.st-busy .sdot{--c:#fff}
:is(.bot-head,.seq-row) .sdot:is(.st-busy,.st-followup,.st-blocked,.st-approve),
.wk.has-run::after{animation:sidebar-signal var(--signal-period,1.8s) ease-out infinite}
:is(.bot-head,.seq-row) .sdot.st-blocked{--signal-period:3.4s}
:is(.bot-head,.seq-row) .sdot.st-approve{--signal-period:2.5s}
@keyframes sidebar-signal{
  0%{box-shadow:0 0 0 0 color-mix(in srgb,var(--c) 53%,transparent)}
  68%,100%{box-shadow:0 0 0 4px transparent}
}
.badge{display:inline-block;flex:none;min-width:18px;height:18px;padding:0 5px;border-radius:9px;background:var(--accent);color:#fff;
font-size:11px;line-height:18px;text-align:center;font-weight:600}
#tree [hidden]{display:none!important}
/* 三段：麻薯置顶 / Bots / 工作区 */
.sec-h{display:flex;align-items:center;gap:6px;padding:12px 8px 5px;color:var(--muted);font-size:11.5px;font-weight:650;letter-spacing:.6px;user-select:none}
.sec-h b{font-weight:500;color:var(--faint);font-variant-numeric:tabular-nums}
.sec-h.fold{cursor:pointer;border-radius:7px;margin-top:6px;border-top:1px solid var(--line);border-radius:0;padding-top:12px}
.sec-h.fold:hover{color:var(--text-2)}
.car{color:var(--faint);font-size:10px;width:12px;flex:none;text-align:center;transition:transform .15s}.car.open{transform:rotate(90deg)}
.tag{flex:none;margin:0;font-size:11px;line-height:17px;padding:0 6px;border-radius:4px;background:var(--card-2);color:var(--muted);white-space:nowrap}
.dv-sub{padding:2px 8px 6px 24px;color:var(--muted);font-size:12px}
/* 麻薯卡（#73）：一行半——头像 + 麻薯 + 设备下拉 + 状态 + 占比；第二行只在有待处理、离线、出错时出现 */
.mashu-top{margin:4px 0 2px!important;padding:2px!important}
.mashu-top .main-row{padding:6px 8px!important;gap:8px;min-height:40px}
.mashu-top .av{width:28px;height:28px;font-size:14px;border-radius:50%}
.mashu-top .t-line .t{font-size:14px;flex:0 0 auto}
.mashu-top .row.off{cursor:default}.mashu-top .row.off:hover{background:none}
.mashu-pick{flex:0 1 auto;min-width:0;max-width:120px;width:auto;padding:1px 4px;font-size:11.5px;color:var(--muted);
background:var(--card-2);border:1px solid var(--line);border-radius:6px;cursor:pointer}
.mashu-pick:hover{border-color:var(--line-strong);color:var(--text-2)}
/* 设备组标题（#63）：设备名 + bot 数，可折叠、可拖 */
.dev-grp{margin:0 0 4px}
.dev-grp-h{display:flex;align-items:center;gap:6px;padding:7px 6px 4px;border-radius:8px;cursor:pointer;user-select:none;font-size:12px;font-weight:600;color:var(--muted)}
.dev-grp-h:hover{background:var(--hover);color:var(--text-2)}
.dev-grp-h .gh-t{min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dev-grp-h .gh-off{flex:none;font-size:11px;font-weight:500;color:var(--faint)}
.dev-grp-h b{margin-left:auto;font-weight:500;color:var(--faint);font-size:11.5px;font-variant-numeric:tabular-nums}
.dev-grp.off .gh-t{color:var(--muted)}
.dev-grp.dragging,.bot-card.dragging,[data-dkind=pin].dragging,.seq-row.dragging{opacity:.45}
.dev-grp.drop-before,.bot-card.drop-before,[data-dkind=pin].drop-before,.seq-row.drop-before{box-shadow:0 -2px 0 0 var(--accent)}
.dev-grp.drop-after,.bot-card.drop-after,[data-dkind=pin].drop-after,.seq-row.drop-after{box-shadow:0 2px 0 0 var(--accent)}
.bot-head[draggable=true],.dev-grp-h[draggable=true],.main-row[draggable=true],.seq-row[draggable=true]{cursor:grab}
/* bot 行（#73）：不再是带边框的卡片。第 1 行 头像 + 名字 +（跨设备时）设备名灰字 + 默认 + 状态点和文字 + ⋯；
   第 2 行 灰色小字（工作区 · worker 数 · 占比）；只有待回复、阻塞、出错才加第 3 行原因（↳ 橙 / 红）。点击区域不小于 36px */
.bot-card{margin:0;padding:0;border-radius:8px}
.bot-head{position:relative;display:flex;flex-direction:column;justify-content:center;gap:1px;min-height:36px;padding:5px 6px 5px 4px;border-radius:8px;cursor:pointer}
.bot-head:hover{background:var(--hover)}
.bot-head.active{background:var(--accent-soft);box-shadow:inset 3px 0 0 var(--accent)}
.bh-top{display:flex;align-items:center;gap:5px;min-width:0;height:22px}
.bh-top .caret{width:14px;flex:none;color:var(--faint);font-size:9px;text-align:center;transition:transform .15s;padding:3px 0;border-radius:4px}
.bh-top .caret.open{transform:rotate(90deg)}.bh-top .caret:hover{color:var(--text);background:var(--hover)}
.bav{position:relative;flex:none;width:22px;height:22px;border-radius:6px;display:inline-flex;align-items:center;justify-content:center;
background:color-mix(in srgb,var(--c,var(--accent)) 15%,var(--card));color:color-mix(in srgb,var(--c,var(--accent)) 80%,var(--text));font-weight:700;font-size:12px}
.bh-top .bt{flex:0 1 auto;min-width:2.5em;font-size:13.5px;font-weight:600;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dev-tag{flex:1 1 0;min-width:0;font-size:11px;color:var(--faint);overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.dev-tag.tight{visibility:hidden}          /* 挤得只剩一两个字时不显示（设备名仍在悬停提示里） */
.bst{flex:none;display:inline-flex;align-items:center;gap:4px;margin-left:auto;padding-left:2px;font-size:11.5px;color:var(--muted);white-space:nowrap}
.bst.em{color:var(--text-2)}.bst.need{color:var(--accent);font-weight:600}.bst.bad{color:var(--red);font-weight:600}
.bst .badge{min-width:16px;height:16px;line-height:16px;font-size:10.5px;padding:0 4px}
.bh-sub{display:flex;align-items:center;min-width:0;padding-left:48px;font-size:11.5px;line-height:16px;color:var(--muted);white-space:nowrap}
.bh-sub>*{flex:none}.bh-sub>*+*::before{content:'·';margin:0 5px;color:var(--faint)}
.bh-sub .bd{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis}
.wk.has-run{color:var(--accent)}
.wk.has-run::after{--c:var(--accent);content:'';display:inline-block;width:5px;height:5px;margin-left:6px;vertical-align:2px;border-radius:50%;background:var(--c)}
.bh-sub .ctx,.bh-sub .ctx.mid,.bh-sub .ctx.hi,.st-line .ctx{padding:0;background:none;font-size:11px}
.bh-sub .tag{padding:0;background:none;color:var(--muted);font-size:11.5px}
.bh-detail{display:flex;align-items:center;gap:6px;min-width:0;padding-left:48px;font-size:11.5px;line-height:16px;color:var(--accent)}
.bh-detail.bad{color:var(--red)}
.bh-detail .st-dt{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.bh-detail .st-dt::before,.st-detail .st-dt::before{content:'↳ ';color:var(--faint)}
/* 「⋯」（#73）：置顶 / 取消置顶 / 隐藏 / 在新标签打开都收在这里。按钮在行内占固定宽度，平时透明、悬停才显出来（触屏常显），所以不会压在任何文字上 */
.bot-more{flex:none;width:22px;height:22px;margin-right:-2px;padding:0;display:inline-flex;align-items:center;justify-content:center;border:0;border-radius:6px;
background:none;color:var(--muted);font-size:15px;font-weight:700;line-height:1;cursor:pointer;opacity:0;transition:opacity .12s}
.bot-head:hover .bot-more,.main-row:hover .bot-more,.pin-gone:hover .bot-more,.bot-more:focus-visible,.bot-more.on,#tree.kbd .kcur .bot-more{opacity:1}
.bot-more:hover,.bot-more.on{background:color-mix(in srgb,var(--text) 9%,transparent);color:var(--text)}
@media (hover:none){.bot-more{opacity:1;width:28px;height:28px;margin:-3px -4px -3px 0}}
.bot-menu{position:fixed;top:0;left:0;right:auto;min-width:148px;z-index:30}
.bot-menu .am-i{padding:6px 10px}
/* 键盘导航（#73）：↑↓ 选行、Enter 打开、→ / ← 展开 / 收起 worker；只在用过键盘后显示光标框 */
#tree.kbd .kcur{outline:2px solid color-mix(in srgb,var(--accent) 60%,transparent);outline-offset:-2px}
/* worker 行：缩进，左边一条细竖线 */
.bot-card>.seq-row,.bot-card>.side-done{margin-left:15px;border-left:1px solid var(--line)}
.bot-card.open{margin-bottom:4px}
.off-dev{opacity:.85}.off-dev .t{font-weight:600;font-size:13px}
/* 工作区段 */
.ws{margin:0 2px 2px}
.ws-row{display:flex;align-items:flex-start;gap:6px;padding:6px 8px 6px 6px;border-radius:9px;cursor:pointer;min-width:0}
.ws-row:hover{background:var(--hover)}.ws-row .meta{flex:1;min-width:0}.ws-row>.car{margin-top:3px}
.ws-row .wt{flex:1 1 auto;min-width:0;font-weight:600;font-size:13px;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ws-sub{display:flex;align-items:center;gap:6px;margin-top:2px;min-width:0;font-size:11.5px;color:var(--muted)}
.ws-sub .wd{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.ws-sub .wn{flex:none;margin-left:auto;font-size:11px;color:var(--faint);white-space:nowrap}
.add-bot{flex:none;font-size:11px;line-height:17px;padding:0 6px;border:1px dashed var(--line-strong);border-radius:6px;color:var(--muted);
cursor:pointer;white-space:nowrap}
.add-bot:hover{border-color:var(--accent);color:var(--accent);border-style:solid}
/* 置顶段（#70）：行同 Bots 段，跨设备时名字后带设备名灰字；离线变灰、失效是一行灰字 */
.bot-card.pin-off{opacity:.6}.bot-card.pin-off .bot-head{cursor:pointer}
.pin-all{padding:2px 8px 6px 26px;color:var(--faint)}
.pin-gone{display:flex;align-items:center;gap:6px;min-height:32px;padding:4px 6px 4px 46px;border-radius:8px;color:var(--faint);font-size:12.5px;min-width:0}
.pin-gone:hover{background:var(--hover)}
.pin-gone .pg-t{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;text-decoration:line-through}
.pin-gone .pg-st{flex:none;margin-left:auto;font-size:11px}
.hid-sec .hid-need{margin-left:6px;padding:0 6px;border-radius:8px;background:var(--accent-soft);color:var(--accent);font-weight:600;letter-spacing:0}
.hid-dev{padding:6px 8px 2px}.bot-card.is-hid{opacity:.88}
.bot-tag{flex:none;font-size:10.5px;line-height:15px;padding:0 5px;border-radius:5px;background:var(--accent-soft);color:var(--accent);font-weight:500}
.ws-b{padding:0 0 4px 20px}
.ws-b .row{padding:5px 8px}.ws-b .row .t{font-size:12.5px;font-weight:600;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.row{display:flex;align-items:center;gap:8px;padding:6px 8px;border-radius:8px;cursor:pointer;min-width:0;position:relative}
.row:hover{background:var(--hover)}.row .meta{flex:1;min-width:0}
.row.active{background:var(--accent-soft);box-shadow:inset 3px 0 0 var(--accent)}
/* 麻薯卡是一张浅卡；Bots 段里「主脑 · 设备名」和 bot 行同一个样子（#73） */
.mashu-box{margin:0;padding:0;border-radius:8px}
.mashu-box.mashu-top{border:1px solid var(--line);background:var(--card);border-radius:10px;box-shadow:var(--shadow-card)}
.mashu-top .row.active{background:var(--accent-soft);box-shadow:none}
.main-row{padding:7px 8px;gap:10px}.main-row .t{font-weight:650;font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.mashu-box:not(.mashu-top) .main-row{flex-direction:column;align-items:stretch;justify-content:center;gap:1px;min-height:36px;padding:5px 6px 5px 4px}
.mashu-box:not(.mashu-top) .main-row .t{flex:0 1 auto;min-width:2.5em;font-weight:600}
.mashu-box:not(.mashu-top) .av{width:22px;height:22px;font-size:11.5px}
.av{flex:none;width:30px;height:30px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;
background:color-mix(in srgb,var(--accent) 16%,var(--card));color:var(--accent);font-weight:700;font-size:14px}
.st-line{display:flex;align-items:center;gap:6px;font-size:12px;color:var(--muted);margin-top:2px;min-width:0}
.st-line .st-t,.st-dt{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
.st-age{flex:none;font-size:11px;color:var(--faint);font-variant-numeric:tabular-nums;white-space:nowrap}
.row.seq-row{margin:0;min-height:32px;padding:6px 6px 6px 30px;border-radius:0 8px 8px 0;align-items:center;gap:8px}
.seq-row .t-line .t{font-size:13px;font-weight:500}
.seq-row .st-detail{margin-top:1px}
.seq-num{position:absolute;left:0;top:9px;width:28px;text-align:center;color:var(--faint);font-size:11px;font-weight:600;line-height:14px;
font-variant-numeric:tabular-nums}
.seq-row.active .seq-num{color:var(--muted)}
.t-line{display:flex;align-items:center;gap:6px;min-width:0}
.t-line .t{flex:1;min-width:0;font-weight:600;font-size:13.5px;white-space:nowrap;overflow:hidden;text-overflow:ellipsis}
.st-detail{display:flex;align-items:center;gap:6px;margin-top:2px;font-size:11.5px;line-height:1.35;color:var(--muted);min-width:0}
.st-detail.dim{color:var(--faint)}
.st-detail.em,.st-line.em .st-t{color:var(--text-2)}.st-detail.bad,.st-line.bad .st-t{color:var(--red)}
.seq-row .st-detail.em{color:var(--accent)}
.where{flex:none;max-width:55%;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-size:11px;color:var(--text-2);
background:var(--card-2);border-radius:4px;padding:0 5px}
.side-done>summary{list-style:none;cursor:pointer;color:var(--faint);font-size:11.5px;padding:5px 8px 5px 30px}
.side-done>summary::-webkit-details-marker{display:none}.side-done>summary:hover{color:var(--muted)}
.side-done .car{display:inline-block;margin-right:5px}
.side-done[open] .car{transform:rotate(90deg)}
.empty{padding:16px;color:var(--muted);font-size:13px}
.foot{padding:12px 8px;font-size:12px;color:var(--muted)}
.ctx{flex:none;font-size:10.5px;line-height:16px;padding:0 5px;border-radius:5px;color:var(--muted);background:var(--card-2);font-variant-numeric:tabular-nums;white-space:nowrap}
.ctx.mid{color:color-mix(in srgb,var(--amber) 78%,var(--text));background:color-mix(in srgb,var(--amber) 14%,transparent)}
.ctx.hi{color:var(--red);background:color-mix(in srgb,var(--red) 12%,transparent);font-weight:600}
/* 左下角 CLI 轮换条与详情浮层 */
.gs-quota{position:relative;z-index:1;flex:none;border-top:1px solid var(--line);background:var(--side);font-size:12px;color:var(--text-2)}
.gs-quota .gq-fold{display:flex;align-items:center;gap:8px;width:100%;min-height:32px;padding:0 12px;border:0;background:none;
  color:inherit;text-align:left;cursor:pointer;font-size:12px}
.gq-fold:hover,.gq-fold[aria-expanded="true"]{background:var(--hover)}
.gq-fold:focus-visible{outline-offset:-2px}
.gq-frames{flex:1;min-width:0;display:grid}
.gq-frame{grid-area:1/1;display:flex;align-items:center;gap:7px;white-space:nowrap;opacity:0;visibility:hidden;
  transition:opacity .2s,visibility 0s linear .2s}
.gq-frames[data-cli="claude"] [data-cli="claude"],.gq-frames[data-cli="codex"] [data-cli="codex"]{
  opacity:1;visibility:visible;transition-delay:0s}
.gq-cli{display:inline-flex;align-items:center;gap:5px;color:var(--text);font-weight:650}
.gq-cli .sdot{background:#c7c7c7;animation:none}
.gq-cli .sdot.st-busy{background:var(--green)}
.gq-sep{color:var(--faint)}.gq-count,.gq-p{font-variant-numeric:tabular-nums}
.gq-tight{flex:1;min-width:0;display:flex;align-items:center;gap:6px}
.gq-tight .gq-b{flex:1}
.gq-ar{flex:none;width:14px;height:14px;color:var(--muted);transform:rotate(-90deg);transition:transform .15s}
.gq-fold[aria-expanded="true"] .gq-ar{transform:rotate(180deg)}
.gq-panel{position:absolute;bottom:calc(100% + 6px);left:8px;right:8px;max-height:min(60vh,380px);overflow:auto;
  padding:12px;background:var(--card);border:1px solid var(--line-strong);border-radius:12px;box-shadow:0 8px 28px #27241f24}
.gq-h{display:flex;align-items:center;gap:6px;font-weight:650;color:var(--text)}
.gq-h select{flex:1;min-width:0;font:inherit;color:inherit;background:var(--card-2);border:1px solid var(--line-strong);border-radius:6px;padding:4px}
.gq-old{margin:3px 0;color:var(--muted);font-size:11px}
.gq-c{margin-top:8px}.gq-n{font-weight:650;color:var(--text)}
.gq-r{display:grid;grid-template-columns:20px 1fr 36px 44px;gap:0 6px;align-items:center;margin-top:3px}
.gq-l,.gq-rs{color:var(--muted);font-size:11px}.gq-r .gq-p,.gq-rs{text-align:right}
.gq-b{height:5px;border-radius:3px;background:var(--card-2);border:1px solid var(--line);overflow:hidden}
.gq-b i{display:block;height:100%;background:var(--green);border-radius:3px}
.gq-tight.mid .gq-b i,.gq-r.mid .gq-b i{background:var(--amber)}
.gq-tight.hi .gq-b i,.gq-r.hi .gq-b i{background:var(--red)}
.gq-tight.hi .gq-p,.gq-r.hi .gq-p{color:var(--red);font-weight:700}
.gq-e{color:var(--muted)}
.reset-dialog{border:1px solid var(--line);border-radius:12px;background:var(--card);color:var(--ink);padding:20px;max-width:min(480px,90vw)}
.reset-dialog::backdrop{background:rgba(0,0,0,.45)}
.reset-dialog label{display:block;margin:12px 0}.reset-dialog input,.reset-dialog select{display:block;width:100%;margin-top:5px}
.reset-dialog .reset-actions{display:flex;justify-content:flex-end;gap:8px;margin-top:16px}
.gq-devs{width:100%;border-collapse:collapse;margin-top:10px;border-top:1px solid var(--line);text-align:left}
.gq-devs th,.gq-devs td{padding:4px 0 0;font-weight:400;overflow-wrap:anywhere}
.gq-devs th:not(:first-child),.gq-devs td{text-align:right;padding-left:8px;font-variant-numeric:tabular-nums}
@media (prefers-reduced-motion:reduce){
  #list .sdot,#list .wk.has-run::after{animation:none}
  .gq-frames{grid-template-columns:repeat(2,minmax(0,1fr));gap:8px}
  .gq-frames .gq-frame{grid-area:auto;display:grid;grid-template-columns:auto 1fr;gap:1px 4px;line-height:1.15;
    padding:3px 0;font-size:11px;opacity:1;visibility:visible;transition:none}
  .gq-frame + .gq-frame{border-left:1px solid var(--line);padding-left:8px}
  .gq-frame .gq-sep{display:none}.gq-tight{grid-column:1/-1}.gq-ar{transition:none}
}
.dot.err{background:#d97706}
#scrim{display:none}
/* 新版设备（shell）：设备页自己就是完整的工作台，网关让出整个窗口，只在它侧栏最上面留的那一行画设备和账号。
   原来的跨设备列表收成一个抽屉（菜单里「所有设备的 bot」）；别人的设备保留网关顶栏，不把控制权交给对方的页面 */
body.shell header.gw-top{display:none}body.shell.theirs header.gw-top{display:flex}
body.shell #tree{position:fixed;top:0;bottom:0;left:0;z-index:12;width:min(340px,88vw);visibility:hidden;transform:translateX(-102%);transition:transform .2s,visibility 0s linear .2s;box-shadow:8px 0 32px rgba(20,18,14,.22)}
body.shell.drawer #tree{transform:none;visibility:visible;transition:transform .2s}
body.shell.drawer #scrim{display:block;position:fixed;inset:0;background:rgba(20,18,14,.4);z-index:11}
body.shell header .menu{display:inline-block}
#stage iframe{background:var(--bg)}
#dock{position:absolute;z-index:3;padding:8px 10px 0;opacity:1;transition:opacity .12s}
#dock[hidden]{display:none}
#dockbtn{display:flex;align-items:center;gap:8px;width:100%;height:36px;padding:0 5px 0 11px;border:1px solid var(--line);border-radius:10px;background:var(--card);color:var(--ink);font-size:13px;text-align:left}
#dockbtn:hover,#dockbtn[aria-expanded=true]{border-color:color-mix(in srgb,var(--ink) 26%,var(--line))}
#dockbtn .dk-n{flex:0 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap;font-weight:600}
#dockbtn .dk-car{flex:none;color:var(--mute);margin-left:-3px}
#dockbtn .av-c,.sm-r .av-c{margin-left:auto}
.dk-o{flex:none;padding:0 6px;height:18px;border-radius:9px;background:var(--gold);color:#fff;font-size:11px;line-height:18px;font-weight:600;white-space:nowrap}
.dk-dot{flex:none;width:8px;height:8px;border-radius:50%;background:#3e9a5e}.dk-dot.off{background:#b2aca0}.dk-dot.bad{background:#cf4b3a}
#shellmenu{position:fixed;right:auto;overflow-y:auto;z-index:20;border-radius:12px}
#shellmenu .am-i{min-height:36px}#shellmenu .am-i.on{background:color-mix(in srgb,#d4733f 11%,transparent)}
#shellmenu .sm-t{flex:1 1 auto;min-width:0;overflow:hidden;text-overflow:ellipsis;white-space:nowrap}
#shellmenu .sm-t small{margin-left:6px;color:var(--mute);font-size:11.5px}
#shellmenu .am-k{flex:none}
#stage .opening{position:absolute;inset:0;display:flex;align-items:center;justify-content:center;color:var(--mute);font-size:13.5px}
:root{--gold:#d1962a}
html[data-theme=dark]{color-scheme:dark;--bg:#1f1e1b;--card:#282723;--ink:#ece9e1;--mute:#9c988c;--line:#37352f;--gold:#b98322}
html[data-theme=dark] #tree{--side:#1c1b18;--card:#282723;--card-2:#2f2d29;--line:#37352f;--line-strong:#48453e;--text:#ece9e1;--text-2:#c9c5ba;--muted:#9c988c;--faint:#6f6b61;
--accent:#e2834f;--accent-soft:rgba(226,131,79,.16);--green:#5cb57b;--amber:#e0a940;--red:#e06a5a;--blue:#6b9fd4;--purple:#a68cd0;--hover:rgba(255,255,255,.05)}
html[data-theme=dark] :is(.am-i,.am-v):hover{background:rgba(255,255,255,.06)}
html[data-theme=dark] :is(#tree input,#tree select,button.sm){background:var(--card);color:inherit}
html[data-theme=dark] .fcap.on b{color:rgba(0,0,0,.6)}html[data-theme=dark] :is(#list a,.foot a){color:#7fb7a5}
html[data-theme=dark] header.gw-top{--hov:rgba(255,255,255,.07)}
@media (max-width:760px){#shellmenu .am-i{min-height:44px}}
@media (max-width:760px){
  header .menu{display:inline-block}
  #tree{position:fixed;top:36px;bottom:0;left:0;z-index:5;width:86vw;max-width:340px;transform:translateX(-102%);transition:transform .2s;
    box-shadow:2px 0 16px #0002}
  body.drawer #tree{transform:none}
  body.drawer #scrim{display:block;position:fixed;inset:0;background:#0004;z-index:4}
  header.gw-top{padding:0 6px;gap:4px}header.gw-top>b,header .hide-sm{display:none}
  header .menu{flex:none;padding:3px 8px}.am-sm{display:block}
  .crumbs{flex:1 1 auto}.crumbs .cb:not(.last),.crumbs .cb-sep{display:none}
}
"""

APP_SCRIPT = r"""
const $ = (s, el=document) => el.querySelector(s);
const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
const ago = t => { if(!t) return '从未'; const s = Date.now()/1000 - t; if (s < 90) return '刚刚';
  if (s < 3600) return Math.round(s/60)+' 分钟前'; if (s < 86400) return Math.round(s/3600)+' 小时前'; return Math.round(s/86400)+' 天前'; };
const PERM = {read:'只读', control:'可控制'}, ROLE = {superadmin:'超级管理员', admin:'管理员', member:'开发者', guest:'访客'};
// 状态键、文案、筛选分组、排序与麻薯网页 web/app.js 的 ST / ST_TIP / FILTERS / ST_RANK 保持一致（tests/test_gateway_sidebar.py 比对，防漂移）
const ST = {
  approve: '待审批', answer: '待回复', relay: '待回复', busy: '执行中', queued: '排队中', waiting: '等后台', peer: '等会话',
  followup: '收尾后追加中', close_pending: '等结单审核',
  idle: '空闲', blocked: '阻塞', wait: '等待', done: '已完成', archived: '已归档', off: '空闲', rest: '空闲',
  stuck: '可能卡住', apierr: 'API 报错', terminal: '等终端确认',
};
const ST_TIP = { blocked: '要你动手才能推进（回卡、外部操作、给指令或授权）', wait: '等别人推进（主脑 / 子脑 / 别的功能 / 外部服务），不需要你动手', relay: '在等子脑回复', queued: '排队等空位', waiting: '等待后台任务完成', peer: '发了点对点消息，在等对方会话回复', off: '还没启动', rest: '会话在休息，有事会自动叫醒',
  followup: '功能已完成或归档，但仍有会话在运行或被唤起追加修改', close_pending: '已提交结单请求或刚被打回，等结单审核（不自动归档）',
  stuck: '忙碌中但很久没有任何进展，可能卡住了', apierr: '调用接口报错，麻薯会自动让它继续',
  terminal: '执行者停在终端的选择框里（如「是否允许」），点网页卡片上的选项即可替它按下' };
const FILTERS = [['all', '全部', null], ['need', '需要我', ['approve', 'answer', 'blocked', 'terminal']], ['busy', '执行中', ['busy', 'followup', 'relay', 'queued', 'waiting', 'peer', 'wait', 'close_pending']],
  ['idle', '空闲', ['idle', 'off', 'rest']], ['done', '已完成', ['done']]];
const ST_RANK = { approve: 0, answer: 0, blocked: 1, terminal: 1, relay: 2, busy: 2, followup: 2, close_pending: 3, queued: 3, waiting: 3, peer: 3, wait: 3, done: 4, idle: 5, off: 6, rest: 6, archived: 7 };
const MAIN = 'assistant';
const store = (k, v) => { try { localStorage.setItem(k, JSON.stringify(v)); } catch (e) {} };
const load = (k, d) => { try { const v = JSON.parse(localStorage.getItem(k)); return v ?? d; } catch (e) { return d; } };
let ME = null, DEVS = [], SEL = load('mg_sel', null), timer = null, FILTER = load('mg_filter', null), Q = '';
if (!FILTERS.some(f => f[0] === FILTER) || FILTER === 'all') FILTER = null;
const FRAMES = {};          // 设备名 → iframe：每台设备一个，切换只显隐，不重复登录、不串台
const OPEN_PJ = new Set(load('mg_tree_pj_open', []));        // 展开了 worker 的 bot：设备名|bot 频道（#63：默认全部收起，只有点三角或跳到某个 worker 才展开）
const GRP_CLOSED = new Set();                                 // 折叠的设备组（按网关用户名分键存，boot 里读）
let ORDER = {devices: [], bots: {}}, DRAG = null;             // 侧栏排序（#63）：设备顺序 + 每台设备内 bot 频道顺序，按账号存在网关
let WORKER_ORDER = {};
let HIDDEN = {}, HID_OPEN = false;                            // #65：被隐藏的 bot {设备名: [bot 频道…]}（按账号存在网关，和排序分开存分开写）；「已隐藏」栏是否展开
let PINNED = [], PIN_LAST = {};                               // #70：置顶的 bot [{dev, ch}…]（有序，按账号存在网关）；置顶 bot 最后一次在线时的名字（设备离线 / bot 没了时照样画得出来，存本浏览器）
const OPEN_DONE = new Set();                                  // 展开了「其他状态」折叠的 bot
// #48：设备筛选、麻薯用哪台设备、工作区段折叠。按网关用户名分键存，同一浏览器换账号不串（boot 里拿到用户后再读）
let DEVF = null, MASHU = null, WS_OPEN = false, WS_ITEMS = new Set();
const ukey = k => k + ':' + (ME ? ME.username : '');
const saveSets = () => { store('mg_tree_pj_open', [...OPEN_PJ]); store(ukey('mg_ws_items'), [...WS_ITEMS]); store(ukey('mg_grp_closed'), [...GRP_CLOSED]); };
function loadUserPrefs() {
  DEVF = load(ukey('mg_devf'), null); MASHU = load(ukey('mg_mashu'), null);
  WS_OPEN = !!load(ukey('mg_ws_open'), false); WS_ITEMS = new Set(load(ukey('mg_ws_items'), []));
  GRP_CLOSED.clear(); load(ukey('mg_grp_closed'), []).forEach(x => GRP_CLOSED.add(x));
  ORDER = cleanOrder(load(ukey('mg_order'), null));
  WORKER_ORDER = cleanHidden(load(ukey('mg_worker_order'), null));
  HIDDEN = cleanHidden(load(ukey('mg_hidden'), null)); HID_OPEN = !!load(ukey('mg_hid_open'), false);
  PINNED = cleanPinned(load(ukey('mg_pinned'), null));
  const so = load(ukey('mg_shell'), null); SHELL_OK = so && typeof so === 'object' && !Array.isArray(so) ? so : {};
  const pl = load(ukey('mg_pin_last'), {}); PIN_LAST = pl && typeof pl === 'object' && !Array.isArray(pl) ? pl : {};
}
// 侧栏顺序：{devices: [设备名…], bots: {设备名: [bot 频道…]}}；坏数据一律当没排过
function cleanOrder(o) {
  const arr = v => Array.isArray(v) ? v.filter(x => typeof x === 'string' && x) : [];
  const bots = {};
  if (o && typeof o.bots === 'object' && o.bots) for (const [k, v] of Object.entries(o.bots)) bots[k] = arr(v);
  return {devices: arr(o && o.devices), bots};
}
function cleanHidden(o) {
  const out = {};
  const h = o && typeof o === 'object' && !Array.isArray(o) ? o : {};
  for (const [k, v] of Object.entries(h)) { const a = Array.isArray(v) ? [...new Set(v.filter(x => typeof x === 'string' && x))] : []; if (a.length) out[k] = a; }
  return out;
}
const isHidden = (d, ch) => !!(HIDDEN[d.name] && HIDDEN[d.name].includes(ch));
// 置顶（#70）：[{dev: 设备名, ch: bot 频道}…]，顺序就是置顶段的顺序；坏项丢掉、重复的留第一个、最多 PIN_MAX 个（网关同样限制）
const PIN_MAX = 50;
const pinKey = (dev, ch) => dev + '\n' + ch;
function cleanPinned(v) {
  const out = [], seen = new Set();
  for (const x of Array.isArray(v) ? v : []) {
    if (!x || typeof x.dev !== 'string' || !x.dev || typeof x.ch !== 'string' || !x.ch) continue;
    const k = pinKey(x.dev, x.ch);
    if (!seen.has(k)) { seen.add(k); out.push({dev: x.dev, ch: x.ch}); }
  }
  return out.slice(0, PIN_MAX);
}
const pinsFromKeys = keys => keys.map(k => { const i = k.indexOf('\n'); return {dev: k.slice(0, i), ch: k.slice(i + 1)}; });
const isPinned = (d, ch) => PINNED.some(x => x.dev === d.name && x.ch === ch);
async function loadOrder() {
  try { const r = await api('/api/my/sidebar-order'); ORDER = cleanOrder(r); store(ukey('mg_order'), ORDER);
    if (r && r.workers) { WORKER_ORDER = cleanHidden(r.workers); store(ukey('mg_worker_order'), WORKER_ORDER); }
    if (r && typeof r.hidden === 'object') { HIDDEN = cleanHidden(r.hidden); store(ukey('mg_hidden'), HIDDEN); }
    if (r && Array.isArray(r.pinned)) { PINNED = cleanPinned(r.pinned); store(ukey('mg_pinned'), PINNED); } } catch (e) { /* 老网关没有这个接口：用本浏览器记的 */ }
}
const workerOrderKey = (dev, ch, tier) => pinKey(pinKey(dev, ch), tier);
let workerSaving = Promise.resolve();
function saveWorkerOrder(dev, ch, tier, order) {
  const key = workerOrderKey(dev, ch, tier);
  delete WORKER_ORDER[key];
  WORKER_ORDER[key] = order;
  const keys = Object.keys(WORKER_ORDER);
  if (keys.length > 200) delete WORKER_ORDER[keys[0]];
  store(ukey('mg_worker_order'), WORKER_ORDER);
  workerSaving = workerSaving.then(() => api('/api/my/sidebar-order', {worker_order: {dev, ch, tier, order}}))
    .catch(e => toast('worker 顺序保存失败：' + e.message));
  return workerSaving;
}
let orderSaving = null;
function saveOrder() {
  store(ukey('mg_order'), ORDER);
  clearTimeout(orderSaving);
  orderSaving = setTimeout(() => api('/api/my/sidebar-order', {devices: ORDER.devices, bots: ORDER.bots}).catch(e => toast('顺序没存到网关，只在这个浏览器里生效：' + e.message)), 300);
}

// 隐藏和置顶互斥（#70）：两个字段在同一个请求里一起写，不会出现一个写成了另一个没写
let hiddenSaving = null;
function saveHidden() {
  store(ukey('mg_hidden'), HIDDEN); store(ukey('mg_pinned'), PINNED);
  clearTimeout(hiddenSaving);
  hiddenSaving = setTimeout(() => api('/api/my/sidebar-order', {hidden: HIDDEN, pinned: PINNED}).catch(e => toast('隐藏 / 置顶没存到网关，只在这个浏览器里生效：' + e.message)), 300);
}
const unpin = (dev, ch) => { PINNED = PINNED.filter(x => !(x.dev === dev && x.ch === ch)); };
function toggleHidden(dev, ch) {
  const a = HIDDEN[dev] || [], i = a.indexOf(ch);
  if (i < 0) { HIDDEN[dev] = [...a, ch]; unpin(dev, ch); } else a.splice(i, 1);
  if (!(HIDDEN[dev] || []).length) delete HIDDEN[dev];
  saveHidden(); $('#list')._html = null; renderTree();
}
// 钉住加在置顶段末尾，并从隐藏里拿出来；取消置顶后回到 Bots 段（ORDER 没动，所以回到原来的位置）
function togglePin(dev, ch) {
  if (PINNED.some(x => x.dev === dev && x.ch === ch)) unpin(dev, ch);
  else {
    if (PINNED.length >= PIN_MAX) return toast(`最多置顶 ${PIN_MAX} 个 bot`);
    PINNED.push({dev, ch});
    const a = HIDDEN[dev];
    if (a && a.includes(ch)) { a.splice(a.indexOf(ch), 1); if (!a.length) delete HIDDEN[dev]; }
  }
  saveHidden(); $('#list')._html = null; renderTree();
}
let pinSaving = null;
function savePins() {          // 拖拽换序只写 pinned
  store(ukey('mg_pinned'), PINNED);
  clearTimeout(pinSaving);
  pinSaving = setTimeout(() => api('/api/my/sidebar-order', {pinned: PINNED}).catch(e => toast('置顶顺序没存到网关，只在这个浏览器里生效：' + e.message)), 300);
}

function inFilter(k, f = FILTER) { const x = FILTERS.find(y => y[0] === f); return !x || !x[2] || x[2].includes(k); }
// 时长与状态说明：照麻薯侧栏 compactSideDetail（网关没有实时推送，只走非实时分支）
function ageMinutes(since) { return since ? Math.max(0, Math.floor((Date.now() / 1000 - since) / 60)) : 0; }
function ageCompact(mins) {
  if (!mins || mins < 1) return '';
  if (mins < 60) return `${mins}分`;
  const h = Math.floor(mins / 60), r = mins % 60;
  return h >= 24 ? `${Math.floor(h / 24)}天` : (r ? `${h}h${r}m` : `${h}h`);
}
function compactDetail(rawDetail, since, k) {
  const age = ['busy', 'followup', 'peer', 'waiting', 'queued', 'stuck', 'apierr', 'approve', 'answer', 'relay', 'idle'].includes(k) ? ageCompact(ageMinutes(since)) : '';
  const full = String(rawDetail || '').trim();
  let text = full;
  if (!text) return { text: '', age, full: ST[k] || '' };
  text = text.replace(/\s*在等它回复/g, ' 等回复');
  if (k === 'blocked') text = text.replace(/^阻塞[：:]\s*/, '');
  else if (k === 'wait') text = text.replace(/^等待[：:]\s*/, '');
  else if (k === 'queued') text = text.replace(/^排队[：:]\s*/, '').replace(/已满\s*/, '满 ').replace(/^本项目已有\s*/, '本项目 ');
  else if (k === 'waiting') text = text.replace(/^后台[：:]\s*/, '');
  else if (k === 'followup') text = text.replace(/^收尾后追加中(?:\s*[·・]\s*)?/, '');
  else if (k === 'close_pending') text = text.replace(/^等结单审核(?:\s*[·・]\s*)?/, '');
  else if (k === 'done') text = text.replace(/^已完成(?:\s*[·・]\s*)?/, '');
  else if (k === 'idle') text = text.replace(/^空闲(?:\s*\d+\s*分钟)?(?:\s*[·・]\s*)?/, '');
  else if (k === 'relay') text = text.replace(/^等子脑回复\s*/, '等子脑 ');
  else if (k === 'approve') text = text.replace(/^等用户批准开工\s*/, '批准开工 ').replace(/^等用户确认\s*/, '确认 ').replace(/^等用户审批\s*/, '审批 ');
  else if (k === 'answer') text = text.replace(/^等用户回复\s*/, '等你回 ');
  else if (k === 'off' || k === 'rest') { if (text === '未开始' || text === '空闲') text = ''; }
  text = text.replace(/^待处理上报\s*/, '待处理 ');
  if (text === ST[k]) text = '';
  return { text, age: text.includes('分钟') || text.includes('已超时') ? '' : age, full };
}
function detailTone(k) {
  if (k === 'blocked' || k === 'stuck' || k === 'apierr') return 'bad';
  if (k === 'busy' || k === 'followup' || k === 'approve' || k === 'answer') return 'em';
  return '';
}
const pill = (k, signal = false) => `<span class="pill st-${esc(k)}"${ST_TIP[k] ? ` title="${esc(ST_TIP[k])}"` : ''}>${signal ? sdot(k) : ''}${esc(k === 'unknown' ? '状态未知' : ST[k] || k)}</span>`;
const sdot = k => `<span class="sdot st-${esc(k)}" aria-hidden="true"></span>`;
const badge = n => n ? `<span class="badge" title="${n} 件待处理">${n}</span>` : '';
const devName = d => d.label || d.name;
const live = d => d.status === 'ok';

// 搜索：bot（项目）、工作区、设备名、worker 标题、编号（#12 精确匹配编号）
function matcher(q) {
  q = String(q || '').trim().toLowerCase();
  if (!q) return null;
  const num = /^#(\d+)$/.exec(q);
  return {q, num: num ? Number(num[1]) : null};
}
const hitText = (m, ...xs) => !m || (m.num == null && xs.join(' ').toLowerCase().includes(m.q));
const hitSeq = (m, p, s) => !m || (m.num != null ? s.num === m.num : hitText(m, p.title, p.id, s.title, s.key, s.num != null ? '#' + s.num : ''));
const hitDev = (m, d) => !!(m && m.num == null && hitText(m, d.label, d.name, d.owner));

// 设备筛选（#48）：选了一台设备，Bots 段和工作区段都只剩这台的；选过的设备没了就当「全部」
const devF = () => (DEVF && DEVS.some(d => d.name === DEVF) ? DEVF : null);
const inScope = d => !devF() || d.name === devF();
// 麻薯置顶：自己设备里选定的那台（没选过 / 选的没了：第一台在线的自己设备）上的主脑。第 2 期换成账号级麻薯，界面不变
function mashuDev() {
  const own = DEVS.filter(d => d.mine);
  return own.find(d => d.name === MASHU) || own.find(live) || own[0] || null;
}

// 顶部状态胶囊：设备筛选范围内所有在线设备的 worker 合计（与各设备麻薯网页一样只数未归档的会话）
function counts() {
  const keys = DEVS.filter(d => live(d) && inScope(d)).flatMap(d => (d.projects || []).flatMap(p => (p.sessions || []).map(s => s.state)));
  return FILTERS.map(([id, label]) => [id, label, keys.filter(k => inFilter(k, id)).length]);
}
function boardHtml(cs) {
  return cs.map(([id, label, n]) => { const on = (FILTER || 'all') === id;
    return `<button class="fcap f-${id} ${on ? 'on' : ''} ${n ? '' : 'zero'}" data-sfilter="${id}" aria-pressed="${on}" title="只看「${label}」的 worker">${label}<b>${n}</b></button>`; }).join('');
}
// 设备离线时的说明；#50 的跨设备邮箱：queued（没取走的消息条数）大于 0 才显示，缺省 / 非数字按 0
const queuedOf = d => { const n = Number(d && d.queued); return Number.isFinite(n) && n > 0 ? Math.floor(n) : 0; };
const offlineText = d => d.disabled ? '已停用' : `离线${queuedOf(d) ? ` · ${queuedOf(d)} 条消息在排队` : ''} · 最后在线 ${ago(d.last_seen)}`;
const devOptLabel = d => devName(d) + (d.disabled ? '（已停用）' : d.status === 'offline' ? '（离线）' : '');
const accessLabel = d => d.mine ? '主人权限' : d.access_source === 'superadmin' ? '超级管理员权限' : '分享来的 · ' + (PERM[d.perm] || '');
// 设备筛选（#73）：搜索框右边的下拉，「全部设备」+ 各设备，选项前带在线点；离线的写明离线和排队消息数
function devBoardHtml() {
  if (DEVS.length < 2) return '';
  const cur = devF();
  return `<option value=""${cur ? '' : ' selected'}>全部设备</option>` + DEVS.map(d => { const off = d.status === 'offline';
    return `<option value="${esc(d.name)}"${cur === d.name ? ' selected' : ''} title="${esc([d.owner, accessLabel(d), off ? offlineText(d) : '在线'].filter(Boolean).join(' · '))}">${off ? '○' : '●'} ${esc(devOptLabel(d))}</option>`; }).join('');
}

// 新版设备的独立 bot 和 worker 自带频道（bot:<id>、worker:<n>）；原来的项目照旧用 <项目>/<编号>
const seqCh = (p, s) => s.channel || p.id + '/' + s.key;
const isHubCh = ch => /^(bot|worker):/.test(ch || '');
function hubAt(d, ch) {
  for (const p of (d && d.projects) || []) {
    const s = (p.sessions || []).find(x => x.channel === ch);
    const b = (p.bots || []).find(x => s ? x.id === s.bot : x.channel === String(ch).split('~')[0]);
    if (s || b) return {p, b, s};
  }
  return null;
}
const isSel = (d, ch) => !!(SEL && SEL.dev === d.name && SEL.ch === ch);
const shareTag = d => d.mine ? '' : `<span class="tag" title="${d.access_source === 'superadmin' ? '主人' : '来自'} ${esc(d.owner)}">${esc(accessLabel(d))}</span>`;
// worker 卡：两行，第一行编号 + 标题 + 状态，第二行状态说明 + 已持续时长（照 #47）
// 会话上下文占比（#66）：小号百分比，>=60% 变黄、>=75% 变红（75% 会被要求交接）；会话没在跑（ctx 为空）不显示
function ctxChip(v) {
  if (typeof v !== 'number' || !isFinite(v)) return '';
  const n = Math.max(0, Math.min(100, Math.round(v)));
  return `<span class="ctx ${n >= 75 ? 'hi' : n >= 60 ? 'mid' : ''}" title="上下文已用 ${n}%">${n}%</span>`;
}
// 状态（点 + 文字 + 待处理数）与原因行（#73）：原因只在待回复、阻塞、出错时出现，平时的「上次：…」只放在悬停提示里
const WHY = ['approve', 'answer', 'relay', 'blocked', 'terminal', 'stuck', 'apierr'], BAD = ['blocked', 'stuck', 'apierr'];
const stTone = k => BAD.includes(k) ? 'bad' : WHY.includes(k) ? 'need' : ['busy', 'followup'].includes(k) ? 'em' : '';
const stHtml = (k, n, label) => `<span class="bst ${stTone(k)}"${ST_TIP[k] ? ` title="${esc(ST_TIP[k])}"` : ''}>${sdot(k)}${esc(label || ST[k] || k)}${badge(n)}</span>`;
function whyHtml(k, det, cls) {
  if (!(WHY.includes(k) || k === 'close_pending' || !Object.hasOwn(ST, k)) || !det.text) return '';
  return `<div class="${cls} ${BAD.includes(k) ? 'bad' : 'em'}" title="${esc(det.full)}"><span class="st-dt">${esc(det.text)}</span>${det.age ? `<span class="st-age">${esc(det.age)}</span>` : ''}</div>`;
}
// worker 行：编号 + 标题 + 状态胶囊（上下文占比只在执行中显示）；阻塞、待回复时下面多一行原因
function seqHtml(d, p, s, tier = '') {
  const ch = seqCh(p, s), k = s.state, det = compactDetail(s.detail, s.detail_since, k);
  const tip = `${devName(d)} · ${p.title} ${s.num != null ? '#' + s.num + ' ' : ''}${s.title || s.key}${det.full ? '\n' + det.full : ''}`;
  const drag = tier ? ` draggable="true" data-dkind="worker" data-tier="${tier}"` : '';
  return `<div class="row seq-row ${isSel(d, ch) ? 'active' : ''}" data-dev="${esc(d.name)}" data-ch="${esc(ch)}" title="${esc(tip + (tier ? ' · 拖动调整本组顺序' : ''))}"${drag}>
    ${s.num != null ? `<span class="seq-num">${esc(s.num)}</span>` : ''}
    <div class="meta"><div class="t-line"><span class="t">${esc(s.title || s.key)}</span>${RUN.includes(k) ? ctxChip(s.ctx) : ''}${pill(k, WORKER_SIGNALS.includes(k))}${badge(s.pending)}</div>
    ${whyHtml(k, det, 'st-detail')}</div></div>`;
}
// 「⋯」菜单（#73）：置顶 / 取消置顶 / 隐藏 / 在新标签打开都收在行尾这个按钮里；acts 是这一行能做的事
const ACTS = {pin: ['置顶', '置顶到侧栏上方（跨设备、跨工作区，只影响你的侧栏）'], unpin: ['取消置顶', '取消置顶，回到 Bots 里原来的位置'],
  remove: ['从置顶移除', '这个 bot 已经不在了（被删除，或设备被移除），从置顶里移除'], hide: ['隐藏', '隐藏这一行（只影响你的侧栏；有待处理的事照常提醒）'],
  show: ['取消隐藏', '取消隐藏，回到 Bots 里原来的位置'], newtab: ['在新标签打开', '在新标签页打开这个对话']};
let MORE = null;                 // 打开着的 ⋯ 菜单属于哪一行 {dev, ch}
function moreBtn(dev, ch, acts) {
  const on = !!(MORE && MORE.dev === dev && MORE.ch === ch);
  return `<button type="button" class="bot-more${on ? ' on' : ''}" data-bmore="${acts.join(' ')}" data-bdev="${esc(dev)}" data-bch2="${esc(ch)}" aria-haspopup="menu" aria-expanded="${on}" aria-label="更多操作" title="${esc(acts.map(a => ACTS[a][0]).join(' · '))}">⋯</button>`;
}
function moreMenuHtml(acts, dev, ch) {
  return acts.filter(a => ACTS[a]).map(a => `<button type="button" class="am-i" role="menuitem" data-bact="${a}" data-bdev="${esc(dev)}" data-bch2="${esc(ch)}" title="${esc(ACTS[a][1])}">${ACTS[a][0]}</button>`).join('');
}
// 主脑行（Bots 段组尾的「主脑 · 设备名」）：和 bot 行一个样子；pin：画在置顶段（可拖，⋯ 里只有取消置顶）
function mainHtml(d, showTag, pin) {
  const hid = isHidden(d, MAIN);
  const a = d.assistant || {state: 'rest', pending: 0}, det = compactDetail(a.detail, a.detail_since, a.state);
  const err = d.status === 'error' ? `取不到状态：${d.error || ''}（仍可打开）` : '';
  const sub = [shareTag(d), ctxChip(a.ctx)].filter(Boolean);
  return `<div class="mashu-box"${pin ? ` data-dkind="pin" data-dev="${esc(d.name)}" data-bch="${MAIN}"` : ''}><div class="row main-row ${isSel(d, MAIN) ? 'active' : ''}"${pin && !showTag ? ' draggable="true"' : ''} data-dev="${esc(d.name)}" data-ch="${MAIN}" title="${esc(devName(d) + ' 的主脑' + (det.full ? '\n' + det.full : ''))}">
    <div class="bh-top"><span class="caret"></span><span class="av">${esc(Array.from(devName(d))[0] || '麻')}</span><span class="t">主脑 · ${esc(devName(d))}</span>${hid && showTag ? '<span class="bot-tag hid-tag">已隐藏</span>' : ''}${stHtml(err ? 'apierr' : a.state, a.pending, err ? '出错' : '')}${moreBtn(d.name, MAIN, pin ? ['unpin', 'newtab'] : ['pin', hid ? 'show' : 'hide', 'newtab'])}</div>
    ${sub.length ? `<div class="bh-sub">${sub.join('')}</div>` : ''}${err ? `<div class="bh-detail bad"><span class="st-dt">${esc(err)}</span></div>` : whyHtml(a.state, det, 'bh-detail')}</div></div>`;
}
// 麻薯卡（#73 压成一行半）：头像 +「麻薯」+ 设备下拉（只列自己的设备）+ 状态 + 占比；第二行只在待处理、离线、出错时出现。界面不写「主脑」
function mashuHtml() {
  const own = DEVS.filter(d => d.mine), d = mashuDev();
  if (!d) {
    const why = ME && ME.role === 'guest' ? '访客没有自己的麻薯，下面是分享给你的 bots' : '还没有自己的设备，到「管理」绑定一台开着麻薯的电脑';
    return `<div class="mashu-box mashu-top"><div class="row main-row off"><span class="av">麻</span>
      <div class="meta"><div class="t-line"><span class="t">麻薯</span></div><div class="st-line"><span class="st-t">${esc(why)}</span></div></div></div></div>`;
  }
  const a = d.assistant || {state: 'rest', pending: 0}, det = compactDetail(a.detail, a.detail_since, a.state);
  let k = a.state, text = det.text || ST[k] || '', age = det.age, tone = detailTone(k), label = '';
  if (d.status === 'offline') { k = 'off'; label = '离线'; text = `${devName(d)} ${offlineText(d)}`; age = ''; tone = ''; }
  else if (d.status === 'error') { k = 'apierr'; label = '出错'; text = `取不到状态：${d.error || ''}`; age = ''; tone = 'bad'; }
  const n = d.status === 'ok' ? a.pending : 0, line2 = d.status !== 'ok' || n > 0 || WHY.includes(k);
  const pick = own.length > 1 ? `<select class="mashu-pick" data-mashu-pick aria-label="麻薯用哪台设备" title="麻薯用哪台设备上的主脑（只在这个浏览器记住）">${own.map(x =>
    `<option value="${esc(x.name)}" ${x.name === d.name ? 'selected' : ''}>${esc(devOptLabel(x))}</option>`).join('')}</select>`
    : `<span class="mashu-pick" style="cursor:default" title="麻薯所在的设备">${esc(devName(d))}</span>`;
  return `<div class="mashu-box mashu-top"><div class="row main-row ${isSel(d, MAIN) ? 'active' : ''}" data-dev="${esc(d.name)}" data-ch="${MAIN}" data-mashu="1" title="${esc('麻薯（' + devName(d) + '）' + (det.full ? '\n' + det.full : ''))}">
    <span class="av">麻</span>
    <div class="meta"><div class="t-line"><span class="t">麻薯</span>${pick}${stHtml(k, n, label)}${ctxChip(a.ctx)}</div>
    ${line2 && text ? `<div class="st-line ${tone}"><span class="st-t">${esc(text)}</span>${age ? `<span class="st-age">${esc(age)}</span>` : ''}</div>` : ''}</div></div></div>`;
}

const RUN = ['busy', 'followup', 'relay', 'queued', 'waiting', 'peer'];
const NEED = FILTERS.find(f => f[0] === 'need')[2];
// bot 排序：有「需要我」的（bot 自己或它的 worker）在前，然后是有 worker 在跑的，最后是空闲的
function botRank(b, sessions) {
  const ks = [b.state, ...(sessions || []).map(s => s.state)];
  return ks.some(k => NEED.includes(k)) ? 0 : ks.some(k => RUN.includes(k)) ? 1 : 2;
}
// 工作区的 bot 列表（#58）：设备摘要里的 bots；老版本设备没有这个字段时当成一个默认 bot（频道就是项目 id）
function projBots(p) {
  if (p.bots && p.bots.length) return p.bots;
  return [{id: 'main', name: p.title, is_default: true, channel: p.id, state: p.state, pending: p.pending, ctx: p.ctx, detail: p.detail, detail_since: p.detail_since}];
}
const manyBots = p => !!p.hub || projBots(p).length > 1;            // 独立 bot 的工作区总是写 bot 自己的名字
const defBotOf = p => { const bs = projBots(p); return bs.find(b => b.is_default) || bs[0]; };
// 一个 bot 名下的 worker：只有一个 bot 时就是全部
function botSessions(p, b) {
  const bs = projBots(p);
  if (bs.length < 2) return p.sessions || [];
  const dflt = defBotOf(p).id;
  return (p.sessions || []).filter(s => (s.bot || dflt) === b.id);
}
// 选中的频道属于哪个 bot 的折叠键（设备名|bot 频道）
function pjKey(d, ch) {
  if (isHubCh(ch)) { const h = hubAt(d, ch); return d.name + '|' + (h && h.b ? h.b.channel : ch); }
  const [pid0, key] = String(ch || '').split(/\/(.*)/s);
  const p = (d.projects || []).find(x => x.id === pid0.split('@')[0]);
  if (!p) return d.name + '|' + pid0;
  if (key) { const s = (p.sessions || []).find(x => x.key === key); const bs = projBots(p); const b = bs.find(x => x.id === ((s && s.bot) || defBotOf(p).id)) || defBotOf(p); return d.name + '|' + b.channel; }
  return d.name + '|' + pid0;
}
const WORKER_RUNNING = ['busy', 'followup'];
const WORKER_SIGNALS = [...WORKER_RUNNING, 'blocked', 'approve'];
const WORKER_OTHER = ['wait', 'queued', 'waiting', 'peer', 'idle', 'off', 'rest', 'done'];
const WORKER_IDLE = FILTERS.find(f => f[0] === 'idle')[2];
function workerGroups(d, p, seqs) {
  const attention = [], running = [], candidates = [];
  for (const s of seqs) {
    if (s.pending > 0) attention.push(s);
    else if (WORKER_RUNNING.includes(s.state)) running.push(s);
    else if (WORKER_OTHER.includes(s.state)) candidates.push(s);
    else attention.push(s);
  }
  const now = Date.now() / 1000;
  const recent = candidates.filter(s => WORKER_IDLE.includes(s.state) && Number.isFinite(s.last_activity)
    && s.last_activity > 0 && s.last_activity <= now && s.last_activity >= now - 30 * 60)
    .sort((a, b) => b.last_activity - a.last_activity).slice(0, 3);
  const remainder = candidates.filter(s => !recent.includes(s));
  const selected = remainder.find(s => isSel(d, seqCh(p, s)));
  return {attention, running, recent, selected, other: remainder.filter(s => s !== selected)};
}
function workerRows(d, p, b, tier, seqs) {
  const order = WORKER_ORDER[workerOrderKey(d.name, b.channel, tier)];
  if (order) {
    const rank = new Map(order.map((ch, i) => [ch, i]));
    const position = s => rank.get(seqCh(p, s)) ?? order.length;
    seqs.sort((a, c) => position(a) - position(c));
  }
  return seqs.map(s => seqHtml(d, p, s, seqs.length > 1 ? tier : '')).join('');
}
// bot 行（#73）：第 1 行 头像 + 名字 +（showDev 时）设备名灰字 + 默认 + 状态 + ⋯；第 2 行 工作区（和名字不同才写）· N worker · 占比；
// 待回复、阻塞、出错时第 3 行写原因。展开是它的 worker
// kind：bot = Bots 段（可拖）、hbot =「已隐藏」栏（不可拖）、pin = 置顶段（可拖，⋯ 里是「取消置顶」）
function botHtml(d, p, b, seqs, showing, kind = 'bot', showDev = false) {
  const multi = manyBots(p);
  const all = botSessions(p, b), pk = d.name + '|' + b.channel, k = b.state, det = compactDetail(b.detail, b.detail_since, k);
  const open = seqs.length > 0 && (showing || OPEN_PJ.has(pk));
  const nRun = all.filter(s => RUN.includes(s.state)).length;
  const hasRun = all.some(s => WORKER_RUNNING.includes(s.state));
  const inBot = !!(SEL && SEL.dev === d.name && (multi
    ? (SEL.ch === b.channel || all.some(s => SEL.ch === seqCh(p, s)))
    : (SEL.ch === p.id || SEL.ch.startsWith(p.id + '/'))));
  const caret = seqs.length && !showing ? `<span class="caret ${open ? 'open' : ''}" data-pj="${esc(pk)}" title="${open ? '收起' : '展开'} worker">▶</span>` : '<span class="caret"></span>';
  const label = multi ? b.name : p.title, pin = kind === 'pin', hid = !pin && isHidden(d, b.channel);
  const sub = [multi && p.title !== label ? `<span class="bd">${esc(p.title)}</span>` : '', shareTag(d),
    all.length ? `<span class="wk${hasRun ? ' has-run' : ''}">${all.length} worker${nRun ? ` · ${nRun} 在跑` : ''}</span>` : '', ctxChip(b.ctx)].filter(Boolean);
  let h = `<div class="bot-card ${inBot ? 'cur' : ''} ${open ? 'open' : ''}${hid ? ' is-hid' : ''}" data-dkind="${kind}" data-dev="${esc(d.name)}" data-bch="${esc(b.channel)}">
    <div class="bot-head ${isSel(d, b.channel) ? 'active' : ''}"${showing || kind === 'hbot' ? '' : ' draggable="true"'} data-dev="${esc(d.name)}" data-ch="${esc(b.channel)}" title="${esc(`${label}${multi ? ' · ' + p.title : ''} · ${devName(d)} 的 bot${multi ? '' : '（子脑）'}${det.full ? '\n' + det.full : ''}`)}">
    <div class="bh-top">${caret}<span class="bav st-${esc(k)}">${esc(Array.from(label || p.id)[0] || 'b')}</span><span class="bt">${esc(label)}</span>${showDev ? `<span class="dev-tag">${esc(devName(d))}</span>` : ''}${multi && b.is_default ? '<span class="bot-tag">默认</span>' : ''}${hid && showing ? '<span class="bot-tag hid-tag">已隐藏</span>' : ''}${stHtml(k, b.pending)}${moreBtn(d.name, b.channel, pin ? ['unpin', 'newtab'] : ['pin', hid ? 'show' : 'hide', 'newtab'])}</div>
    ${sub.length ? `<div class="bh-sub">${sub.join('')}</div>` : ''}${whyHtml(k, det, 'bh-detail')}</div>`;
  if (open) {
    if (showing) h += seqs.map(s => seqHtml(d, p, s)).join('');
    else {
      const {attention, running, recent, selected, other} = workerGroups(d, p, seqs);
      h += workerRows(d, p, b, 'attention', attention) + workerRows(d, p, b, 'running', running) + workerRows(d, p, b, 'recent', recent);
      if (selected) h += seqHtml(d, p, selected);
      if (other.length) h += `<details class="side-done" data-done="${esc(pk)}"${OPEN_DONE.has(pk) ? ' open' : ''}><summary><span class="car" aria-hidden="true">▶</span>其他状态（${other.length}）</summary>${workerRows(d, p, b, 'other', other)}</details>`;
    }
  }
  return h + '</div>';
}

// Bots 段（#63）：按设备分组。组 = 一台设备：组标题（设备名 + bot 数 + 状态点，可折叠、可拖）+ 组内这台设备的 bot（可拖）+ 主脑（非麻薯那台，排组尾）。
// 默认顺序：在线在前、有待处理的在前；用户拖过之后按用户存在网关的顺序（新 bot / 新设备排末尾）
// 一个 bot 在当前状态筛选 / 搜索下的命中（Bots 段和置顶段共用）：mine = 它名下全部 worker，seqs = 命中的 worker（按状态排），selfHit = bot 自己命中
// 状态胶囊作用在 worker 上；「需要我」也算 bot 自己的待处理（bot 等你回）
function botMatch(d, p, b, mm) {
  const mine = botSessions(p, b);
  const seqs = mine.filter(s => isSel(d, seqCh(p, s)) || (inFilter(s.state) && hitSeq(mm, p, s)))
    .sort((x, y) => (ST_RANK[x.state] ?? 9) - (ST_RANK[y.state] ?? 9));
  const selfHit = (!FILTER || (FILTER === 'need' && inFilter(b.state))) && (!mm || (mm.num == null && hitText(mm, p.title, p.id, b.name)));
  return {mine, seqs, selfHit};
}
function orderIdx(list, key) { const i = list.indexOf(key); return i < 0 ? 1e9 : i; }
function devGroupHtml(g, showing) {
  const d = g.d, off = d.status === 'offline', closed = !showing && GRP_CLOSED.has(d.name);
  const dot = sdot(off ? 'off' : d.status === 'error' ? 'apierr' : 'idle');
  const sub = off ? `<span class="gh-off" title="${esc(offlineText(d))}">离线</span>` : '';
  let h = `<div class="dev-grp ${off ? 'off' : ''}" data-dkind="grp" data-gdev="${esc(d.name)}">
    <div class="dev-grp-h" ${showing ? '' : `draggable="true" data-gtoggle="${esc(d.name)}" role="button" aria-expanded="${!closed}"`} title="${esc(devName(d) + (off ? ' · ' + offlineText(d) : '') + (showing ? '' : '\n点击折叠 / 展开，拖动调整顺序'))}">
    ${showing ? '' : `<span class="car ${closed ? '' : 'open'}">▶</span>`}${dot}<span class="gh-t">${esc(devName(d))}</span>${shareTag(d)}${sub}${g.total > g.items.length ? `<b title="显示 ${g.items.length} 个，另有 ${g.total - g.items.length} 个已隐藏">${g.items.length}/${g.total}</b>` : `<b>${g.items.length}</b>`}</div>`;
  if (!closed) h += (!showing && g.pinned && !g.total ? '<div class="dv-sub pin-all">已全部置顶</div>' : '')
    + g.items.map(x => botHtml(x.d, x.p, x.b, x.seqs, showing)).join('') + g.rows.join('');
  return h + '</div>';
}
function botsHtml(m) {
  const showing = !!(m || FILTER), md = mashuDev(), groups = [], hidItems = [];
  DEVS.filter(inScope).forEach((d, di) => {
    const devHit = hitDev(m, d), mm = devHit ? null : m;
    const g = {d, di, items: [], rows: [], rank: 2, total: 0, pinned: 0};
    if (d.status === 'offline') {
      if (FILTER || (m && !devHit)) return;
      g.rows.push(`<div class="row off-dev ${isSel(d, MAIN) ? 'active' : ''}" data-dev="${esc(d.name)}" data-ch="${MAIN}" title="${esc(d.url || '')}">
        <div class="meta"><div class="st-detail dim"><span class="st-dt">${esc(offlineText(d))}</span></div></div></div>`);
      groups.push(g);
      return;
    }
    if (d !== md && !isPinned(d, MAIN)) {         // 麻薯那台的主脑已经在最上面；其他设备的主脑列在组尾，保证还能点进去（钉进置顶段的只在置顶段出现）
      const a = d.assistant || {state: 'rest'};
      const byState = !FILTER || (FILTER === 'need' && inFilter(a.state));
      if (!showing && isHidden(d, MAIN)) hidItems.push({d, main: true});          // 被藏的主脑也进「已隐藏」栏
      else if (!showing || (byState && (!mm || hitText(mm, '主脑', '麻薯')))) g.rows.push(mainHtml(d, showing));
    }
    for (const p of d.projects || []) {
      for (const b of projBots(p)) {
        if (isPinned(d, b.channel)) { g.pinned++; continue; }      // #70：置顶的 bot 只在置顶段出现
        const {mine, seqs, selfHit} = botMatch(d, p, b, mm);
        if (showing && !seqs.length && !selfHit) continue;
        g.total++;
        // 搜索 / 筛选时被藏的 bot 照常列出（卡上标「已隐藏」），「需要我」里也不会漏；平时收进底部「已隐藏」栏
        if (!showing && isHidden(d, b.channel)) { hidItems.push({d, p, b, mine}); continue; }
        g.items.push({d, p, b, seqs, rank: botRank(b, mine)});
      }
    }
    const ub = ORDER.bots[d.name] || [];          // 组内：用户排过的在前（按用户顺序），新 bot 在末尾（按默认 rank）
    g.items.forEach((x, i) => x.i = i);
    g.items.sort((x, y) => orderIdx(ub, x.b.channel) - orderIdx(ub, y.b.channel) || x.rank - y.rank || x.i - y.i);
    g.rank = g.items.reduce((r, x) => Math.min(r, x.rank), 2);
    if (showing && !g.items.length && !g.rows.length) return;
    groups.push(g);
  });
  // 组间：在线在前；用户排过的按用户顺序，没排过的在后按默认（待处理在前）
  groups.sort((x, y) => (x.d.status === 'offline') - (y.d.status === 'offline')
    || orderIdx(ORDER.devices, x.d.name) - orderIdx(ORDER.devices, y.d.name) || x.rank - y.rank || x.di - y.di);
  const n = groups.reduce((c, g) => c + g.items.length, 0);
  let body = groups.map(g => devGroupHtml(g, showing)).join('');
  if (!body) body = `<div class="empty">${showing ? '没有符合条件的 bot 或 worker' : (devF() ? '这台设备还没有项目' : '还没有 bot：在设备的麻薯里建项目后，这里会出现它的子脑')}</div>`;
  const offN = DEVS.filter(d => inScope(d) && d.status === 'offline').length;
  if (FILTER && offN) body += `<div class="dv-sub" style="padding-left:8px">另有 ${offN} 台设备离线，未计入</div>`;
  return `<div class="sec-h">Bots<b>${n}</b></div>` + body + hiddenSecHtml(hidItems);
}

// 置顶段（#70）：麻薯卡和 Bots 段之间，任意设备、任意工作区的 bot 按 PINNED 的顺序排，可拖拽换序、可展开 worker。
// 设备筛选不管这一段（它就是用来跨设备盯的）；状态筛选 / 搜索和 Bots 段同一套规则。没有置顶的 bot 时整段不画
function findPin(x) {
  const d = DEVS.find(y => y.name === x.dev);
  if (!d) return {};
  if (x.ch === MAIN) return {d, main: true};
  for (const p of d.projects || []) for (const b of projBots(p)) if (b.channel === x.ch) return {d, p, b};
  return {d};
}
const pinLabel = f => f.main ? '主脑 · ' + devName(f.d) : (manyBots(f.p) ? f.b.name : f.p.title);
// 设备在线时记下置顶 bot 的名字和工作区，离线 / 失效时照样显示（只存本浏览器）
function rememberPins() {
  const next = {};
  for (const x of PINNED) {
    const k = pinKey(x.dev, x.ch), f = findPin(x);
    next[k] = f.d && f.d.status === 'ok' && (f.main || f.b) ? {name: pinLabel(f), proj: f.main || !manyBots(f.p) ? '' : f.p.title, dname: devName(f.d)} : PIN_LAST[k];
    if (!next[k]) delete next[k];
  }
  if (JSON.stringify(next) !== JSON.stringify(PIN_LAST)) { PIN_LAST = next; store(ukey('mg_pin_last'), PIN_LAST); }
}
// 设备离线 / 取不到状态：灰行，留最后一次的名字，标「离线」，点开和 Bots 段的离线设备一样；bot 已经没了（删了或设备被移除）：一行灰字「已失效」，⋯ 里「从置顶移除」
function pinStaleHtml(x, d, showDev) {
  const last = PIN_LAST[pinKey(x.dev, x.ch)] || {}, name = last.name || x.ch, dn = d ? devName(d) : (last.dname || x.dev);
  const attrs = `data-dkind="pin" data-dev="${esc(x.dev)}" data-bch="${esc(x.ch)}"`, dtag = showDev ? `<span class="dev-tag">${esc(dn)}</span>` : '';
  if (d && d.status !== 'ok') {
    const why = d.status === 'offline' ? offlineText(d) : `取不到状态：${d.error || ''}`;
    return `<div class="bot-card pin-off" ${attrs}><div class="bot-head ${isSel(d, x.ch) ? 'active' : ''}" draggable="true" data-dev="${esc(x.dev)}" data-ch="${esc(x.ch)}" title="${esc(name + ' · ' + dn + '\n' + why)}">
    <div class="bh-top"><span class="caret"></span><span class="bav st-off">${esc(Array.from(name)[0] || 'b')}</span><span class="bt">${esc(name)}</span>${dtag}${stHtml('off', 0, d.status === 'offline' ? '离线' : '出错')}${moreBtn(x.dev, x.ch, ['unpin'])}</div>
    ${last.proj ? `<div class="bh-sub"><span class="bd">${esc(last.proj)}</span></div>` : ''}</div></div>`;
  }
  return `<div class="pin-gone" ${attrs} title="${esc(name + ' · ' + dn + '：这个 bot 已经不在了（被删除，或设备被移除）')}"><span class="pg-t">${esc(name)}</span>${dtag}<span class="pg-st">已失效</span>${moreBtn(x.dev, x.ch, ['remove'])}</div>`;
}
// 置顶段的设备名（#73）：选了某台设备时只给别的设备的行写；「全部设备」时置顶的 bot 跨了设备才写
function pinShowDev(dev) {
  const f = devF();
  return f ? dev !== f : new Set(PINNED.map(x => x.dev)).size > 1;
}
function pinnedHtml(m) {
  if (!PINNED.length) return '';
  const showing = !!(m || FILTER), md = mashuDev(), out = [];
  for (const x of PINNED) {
    const f = findPin(x), d = f.d;
    if (f.main && d === md) continue;                     // 麻薯那台的主脑本来就在最上面
    if (!d || d.status !== 'ok' || !(f.main || f.b)) { if (!showing) out.push(pinStaleHtml(x, d, pinShowDev(x.dev))); continue; }
    const mm = hitDev(m, d) ? null : m;
    if (f.main) {
      const a = d.assistant || {state: 'rest'};
      if (showing && !((!FILTER || (FILTER === 'need' && inFilter(a.state))) && (!mm || hitText(mm, '主脑', '麻薯')))) continue;
      out.push(mainHtml(d, showing, true));
      continue;
    }
    const r = botMatch(d, f.p, f.b, mm);
    if (showing && !r.seqs.length && !r.selfHit) continue;
    out.push(botHtml(d, f.p, f.b, r.seqs, showing, 'pin', pinShowDev(x.dev)));
  }
  if (!out.length) return '';
  return `<div class="sec-h pin-sec" data-pin-sec>置顶<b>${out.length}</b></div>` + out.join('');
}

// 「已隐藏」栏（#65）：Bots 段最底部，默认收起；标题带待处理件数（bot 自己等你回 + 它的 worker 里「需要我」的），展开后按设备列出，每张卡有「显示」
function hiddenSecHtml(items) {
  if (!items.length) return '';
  const need = items.reduce((c, x) => c + (x.main ? (NEED.includes((x.d.assistant || {}).state) ? 1 : 0)
    : x.mine.filter(s => NEED.includes(s.state)).length + (NEED.includes(x.b.state) ? 1 : 0)), 0);
  const open = HID_OPEN;
  let h = `<div class="sec-h fold hid-sec" data-hid-sec role="button" aria-expanded="${open}"><span class="car ${open ? 'open' : ''}">▶</span>已隐藏（${items.length}）${need ? `<span class="hid-need" title="被隐藏的 bot 里有待你处理的事">${need} 件待处理</span>` : ''}</div>`;
  if (!open) return h;
  const byDev = new Map();
  items.forEach(x => { if (!byDev.has(x.d.name)) byDev.set(x.d.name, []); byDev.get(x.d.name).push(x); });
  for (const [, xs] of byDev) {
    h += `<div class="dv-sub hid-dev">${esc(devName(xs[0].d))}</div>`;
    h += xs.map(x => x.main ? mainHtml(x.d, false) : botHtml(x.d, x.p, x.b, x.mine.slice().sort((a, c) => (ST_RANK[a.state] ?? 9) - (ST_RANK[c.state] ?? 9)), false, 'hbot')).join('');
  }
  return h;
}

// 工作区段：每台设备上的项目（分享来的标记权限），默认整段折叠；展开是它的 bots，「+ 添加 bot」跳到那台设备的麻薯网页添加框
const ADD_BOT_TIP = '在这台设备的麻薯里添加 bot（新建和删除 bot 只有你本人能在麻薯网页上做）';
function wsHtml(m) {
  const rows = [], offs = [];
  for (const d of DEVS.filter(inScope)) {
    const devHit = hitDev(m, d);
    if (d.status === 'offline') {
      if (!m || devHit) offs.push(`<div class="dv-sub" style="padding-left:24px">${esc(devName(d))} 离线，看不到它的工作区</div>`);
      continue;
    }
    for (const p of d.projects || []) {
      if (m && !devHit && !(m.num == null && hitText(m, p.title, p.id))) continue;
      const wk = d.name + '|' + p.id, open = WS_ITEMS.has(wk), pbs = projBots(p), multi = manyBots(p);
      const addTip = d.perm === 'read' ? '只读设备：不能添加 bot' : ADD_BOT_TIP;
      rows.push(`<div class="ws"><div class="ws-row" data-ws="${esc(wk)}" title="${esc(p.title + ' · ' + devName(d))}"><span class="car ${open ? 'open' : ''}">▶</span>
        <div class="meta"><div class="t-line"><span class="wt">${esc(p.title)}</span>${p.hub ? '' : `<span class="add-bot" data-addbot="${esc(wk)}" title="${esc(addTip)}">+ 添加 bot</span>`}</div>
        <div class="ws-sub"><span class="wd">${esc(devName(d))}</span>${shareTag(d)}<span class="wn">${pbs.length} bot</span></div></div></div>
        ${open ? `<div class="ws-b">${pbs.map(b => `<div class="row ${isSel(d, b.channel) ? 'active' : ''}" data-dev="${esc(d.name)}" data-ch="${esc(b.channel)}" title="打开 bot${multi ? '' : '（子脑）'}">
          ${sdot(b.state)}<div class="meta"><span class="t">${esc(multi ? b.name : p.title + ' · ' + devName(d))}</span></div>${multi && b.is_default ? '<span class="bot-tag">默认</span>' : ''}${badge(b.pending)}${pill(b.state)}</div>`).join('')}</div>` : ''}</div>`);
    }
  }
  const n = rows.length, open = WS_OPEN || !!(m && n);
  rows.push(...offs);
  return `<div class="sec-h fold" data-ws-sec role="button" aria-expanded="${open}"><span class="car ${open ? 'open' : ''}">▶</span>工作区<b>${n}</b></div>`
    + (open ? (rows.join('') || `<div class="dv-sub">${m ? '没有符合条件的工作区' : '还没有工作区'}</div>`) : '');
}

function listHtml() {
  if (!DEVS.length) {
    return mashuHtml() + `<div class="empty">还没有可访问的设备。${ME && ME.role !== 'guest' ? '到 <a href="/?tab=mydev">我的设备</a> 绑定一台开着麻薯的电脑，或请别人把设备分享给你。'
      : '你现在是访客，请把用户名告诉设备主人，请 TA 把麻薯分享给你。'}</div>`;
  }
  const m = matcher(Q);
  return mashuHtml() + pinnedHtml(m) + botsHtml(m) + wsHtml(m)
    + `<div class="foot">每 10 秒刷新状态。<a href="/?tab=mydev">管理设备、分享和访客链接</a></div>`;
}

let BOOTING = false;          // 第一次只知道设备在不在线：先把设备打开，列表等摘要齐了再画
function renderTree() {
  if (DRAG || BOOTING) return;          // 拖动中不重画（重画会打断拖动），dragend 补一次
  const cs = counts();
  const b = $('#board'), h = boardHtml(cs);
  if (b._html !== h) { b.innerHTML = h; b._html = h; }
  fitBoard(b);
  const ds = $('#dsel'), dopts = devBoardHtml();
  if (ds._html !== dopts) { ds.innerHTML = dopts; ds._html = dopts; }
  ds.value = devF() || ''; ds.hidden = !dopts; ds.classList.toggle('on', !!devF());
  const l = $('#list'), lh = listHtml();
  if (l._html !== lh) { l.innerHTML = lh; l._html = lh; paintKbd(false); fitDevTags(); }
  renderFoot();
}
// 名字后的设备名只拿剩下的宽度（名字优先）；剩下不到 3 个字宽就整个不显示，免得出现「工…」
function fitDevTags() {
  for (const e of document.querySelectorAll('#list .dev-tag')) e.classList.toggle('tight', e.scrollWidth > e.clientWidth + 1 && e.clientWidth < 34);
}
// 状态筛选一行放不下时横向滚动：换了选中项就把它滚进来；右边还有没露出来的项时末端渐隐
function fitBoard(b) {
  const on = b.querySelector('.on'), f = FILTER || 'all';
  if (on && b._on !== f) {
    b._on = f;
    if (on.offsetLeft < b.scrollLeft || on.offsetLeft + on.offsetWidth > b.scrollLeft + b.clientWidth) b.scrollLeft = Math.max(0, on.offsetLeft - 10);
  }
  b.classList.toggle('end', b.scrollLeft + b.clientWidth >= b.scrollWidth - 2);
}

// ⋯ 菜单：一个共用的浮层，贴着按钮弹出（放不下就往上翻），点别处、Esc、列表滚动都会关
function openMore(btn) {
  const dev = btn.dataset.bdev, ch = btn.dataset.bch2;
  if (MORE && MORE.dev === dev && MORE.ch === ch) return closeMore();
  const m = $('#botmenu'), r = btn.getBoundingClientRect();
  m.innerHTML = moreMenuHtml(btn.dataset.bmore.split(' '), dev, ch); m.hidden = false;
  const w = m.offsetWidth, h = m.offsetHeight;
  m.style.left = Math.max(8, Math.min(innerWidth - w - 8, r.right - w)) + 'px';
  m.style.top = (r.bottom + 4 + h > innerHeight - 8 ? Math.max(8, r.top - 4 - h) : r.bottom + 4) + 'px';
  MORE = {dev, ch}; $('#list')._html = null; renderTree();
  const first = m.querySelector('button'); if (first) first.focus({preventScroll: true});
}
function closeMore() {
  const m = $('#botmenu'); if (m) m.hidden = true;
  if (MORE) { MORE = null; $('#list')._html = null; renderTree(); }
}
function doAct(a, dev, ch) {
  closeMore();
  if (a === 'pin' || a === 'unpin' || a === 'remove') return togglePin(dev, ch);
  if (a === 'hide' || a === 'show') return toggleHidden(dev, ch);
  if (a === 'newtab') return openNewTab(dev, ch);
}

// 键盘导航（#73）：焦点不在输入框里时，↑↓ 在看得见的行之间移动，Enter 打开，→ 展开 worker（已展开就进第一个 worker），← 收起（在 worker 上就回到它的 bot）
let KCUR = null;                 // 键盘光标所在行的 id（设备 \n 频道 \n 画面上第几次出现：工作区段会重复列出 bot）
// 纯函数：rows = 画面上看得见的行 [{id, pj（bot 行的折叠键）, open, parent（worker 行所属 bot 的折叠键）}]；返回要做的事或 null
function kbdAction(rows, cur, key) {
  const i = rows.findIndex(r => r.id === cur);
  if (key === 'ArrowDown' || key === 'ArrowUp') {
    if (!rows.length) return null;
    const step = key === 'ArrowDown' ? 1 : -1;
    return {go: rows[i < 0 ? (step > 0 ? 0 : rows.length - 1) : Math.max(0, Math.min(rows.length - 1, i + step))].id};
  }
  if (i < 0) return null;
  const r = rows[i], next = rows[i + 1];
  if (key === 'Enter') return {open: r.id};
  if (key === 'ArrowRight') return !r.pj ? null : !r.open ? {expand: r.pj} : next && next.parent === r.pj ? {go: next.id} : null;
  if (key === 'ArrowLeft') {
    if (r.pj && r.open) return {collapse: r.pj};
    const up = r.parent ? rows.slice(0, i).reverse().find(x => x.pj === r.parent) : null;
    return up ? {go: up.id} : null;
  }
  return null;
}
function kbdRows() {
  const seen = {};
  return [...document.querySelectorAll('#list [data-ch]')].filter(el => el.getClientRects().length).map(el => {
    const k = el.dataset.dev + '\n' + el.dataset.ch, n = seen[k] = (seen[k] || 0) + 1;
    const car = el.querySelector('.caret[data-pj]'), card = el.classList.contains('seq-row') ? el.closest('.bot-card') : null;
    const own = card && card.querySelector('.bot-head .caret[data-pj]');
    return {el, id: k + '\n' + n, pj: car ? car.dataset.pj : '', open: !!(car && car.classList.contains('open')), parent: own ? own.dataset.pj : ''};
  });
}
function paintKbd(scroll) {
  document.querySelectorAll('#list .kcur').forEach(e => e.classList.remove('kcur'));
  const r = KCUR && kbdRows().find(x => x.id === KCUR);
  if (!r) return;
  r.el.classList.add('kcur');
  if (scroll) r.el.scrollIntoView({block: 'nearest'});
}
function onTreeKey(ev) {
  if (ev.altKey || ev.ctrlKey || ev.metaKey || ev.shiftKey || ev.isComposing) return;
  if (!['ArrowUp', 'ArrowDown', 'ArrowLeft', 'ArrowRight', 'Enter'].includes(ev.key)) return;
  const a = document.activeElement, menu = a && a.closest ? a.closest('#botmenu') : null;
  if (menu) {                    // ⋯ 菜单里：↑↓ 在菜单项之间走，Enter 交给按钮自己
    if (ev.key !== 'ArrowDown' && ev.key !== 'ArrowUp') return;
    ev.preventDefault();
    const bs = [...menu.querySelectorAll('button')], i = bs.indexOf(a);
    return bs[(i + (ev.key === 'ArrowDown' ? 1 : bs.length - 1)) % bs.length].focus();
  }
  if (a && a !== document.body && (a.matches('input, textarea, select, iframe, [contenteditable], [contenteditable] *') || (ev.key === 'Enter' && a.matches('button, a, summary')))) return;
  if (!$('#acctMenu').hidden || !$('#relpop').hidden) return;
  if ((document.body.classList.contains('shell') || matchMedia('(max-width:760px)').matches) && !document.body.classList.contains('drawer')) return;
  const rows = kbdRows();
  if (!rows.some(r => r.id === KCUR)) KCUR = (rows.find(r => r.el.classList.contains('active')) || {}).id || null;
  const act = kbdAction(rows, KCUR, ev.key);
  if (!act) return;
  ev.preventDefault();
  $('#tree').classList.add('kbd');
  if (act.go) { KCUR = act.go; return paintKbd(true); }
  if (act.open) { const r = rows.find(x => x.id === act.open); return select(r.el.dataset.dev, r.el.dataset.ch, true); }
  if (act.expand) OPEN_PJ.add(act.expand); else OPEN_PJ.delete(act.collapse);
  saveSets(); renderTree();
}

const FOOT_CLIS = [['claude', 'Claude'], ['codex', 'Codex']];
let QUOTA_FOLD = !!load('mg_quota_fold', true);
let quotaChoice = '', footCli = 'claude', footPinned = '', footTimer = null, footMotion;
const ownRunningDevices = () => DEVS.filter(d => d.mine && live(d));
const cliCount = (d, cli) => d.running_by_cli?.[cli] ?? 0;

// 点开浮层可单独选额度设备，默认跟随原有的对话 / 设备选择。
function quotaDev() {
  return DEVS.find(x => x.name === quotaChoice) || (SEL && DEVS.find(x => x.name === SEL.dev))
    || DEVS.find(x => x.name === devF()) || mashuDev() || DEVS.find(live) || DEVS[0] || null;
}
function cliQuotas(d, cli, now, keepExpired = false) {
  const items = Array.isArray(d.quota?.items) ? d.quota.items : [];
  return items.filter(it => it.cli === cli).map(it => ({
    label: it.label,
    resetCredits: it.reset_credits,
    resetBlocked: it.reset_blocked,
    account: it.account,
    windows: [['5h', it.h5], ['周', it.wk]].flatMap(([label, w]) => {
      if (!w || !Number.isFinite(w.used) || (!keepExpired && w.resets_at && w.resets_at <= now)) return [];
      return [{ label, used: w.used, resetsAt: w.resets_at }];
    }),
  }));
}

function footFrames(d, per, now) {
  return FOOT_CLIS.map(([cli, label]) => {
    const count = per.reduce((n, x) => n + cliCount(x, cli), 0);
    const tight = cliQuotas(d, cli, now).flatMap(it => it.windows)
      .reduce((max, w) => !max || w.used > max.used ? w : max, null);
    return { cli, label, count, tight };
  });
}
const quotaTone = used => used >= 95 ? 'hi' : used >= 80 ? 'mid' : '';
const quotaBar = used => `<span class="gq-b" aria-hidden="true"><i style="width:${used}%"></i></span>`;

function resetShort(ts, now) {
  const m = Math.ceil((ts - now) / 60);
  return m <= 0 ? '' : m < 60 ? `${m}分` : m < 1440 ? `${Math.round(m / 60)}h` : `${Math.round(m / 1440)}天`;
}
function resetIn(ts, now) {
  const m = Math.ceil((ts - now) / 60);
  if (m <= 0) return '';
  if (m < 60) return `${m} 分钟后重置`;
  if (m < 1440) return `${Math.floor(m / 60)} 小时${m % 60 ? ` ${m % 60} 分` : ''}后重置`;
  const h = Math.floor((m % 1440) / 60);
  return `${Math.floor(m / 1440)} 天${h ? ` ${h} 小时` : ''}后重置`;
}
function quotaRow(w, now) {
  const rs = w.resetsAt ? [resetIn(w.resetsAt, now) || '已到重置时间',
    new Date(w.resetsAt * 1000).toLocaleString('zh-CN')].join(' · ') : '';
  return `<div class="gq-r ${quotaTone(w.used)}"><span class="gq-l">${w.label}</span>${quotaBar(w.used)}
    <span class="gq-p">${w.used}%</span><span class="gq-rs" title="${esc(rs)}">${rs ? esc(resetShort(w.resetsAt, now) || '已到期') : '—'}</span></div>`;
}
const gatewayResetReminderAttempts = new Map();
function maybeGatewayResetReminders(device, item, now) {
  if (!device.mine || !live(device) || !item.account) return;
  for (const credit of item.resetCredits?.credits || []) {
    if (!credit.ref || !credit.expires_at || credit.expires_at <= now || credit.expires_at - now > 72 * 3600) continue;
    const key = `${device.name}:${item.account}:${credit.ref}`, ms = Date.now();
    if ((gatewayResetReminderAttempts.get(key) || 0) > ms) continue;
    gatewayResetReminderAttempts.set(key, ms + 300000);
    api(`/api/devices/${encodeURIComponent(device.name)}/reset-remind`, {account:item.account, ref:credit.ref}).then(result => {
      gatewayResetReminderAttempts.set(key, Infinity);
      if (result.remind) toast('Codex 重置券将在 72 小时内到期');
    }).catch(() => {});
  }
}
function quotaHtml(d, per, now) {
  const stale = !live(d);
  const seen = stale ? d.quota_seen_at : d.quota?.at;
  const old = stale ? (seen ? `最后数据 · ${ago(seen)}` : '暂时取不到额度')
    : (seen && now - seen > 900 ? `${ago(seen)}更新` : '');
  const cards = FOOT_CLIS.map(([cli, label]) => {
    const items = cliQuotas(d, cli, now, stale).filter(it => it.windows.length || it.resetCredits);
    items.forEach(it => maybeGatewayResetReminders(d, it, now));
    if (!items.length) return `<div class="gq-c"><div class="gq-n">${label}</div><div class="gq-e">暂无额度</div></div>`;
    return items.map(it => `<div class="gq-c"><div class="gq-n">${esc(it.label)}</div>${it.windows.map(w => quotaRow(w, now)).join('')}${it.resetCredits?.available_count > 0 && it.windows.some(w => w.used >= 90) ? '<div class="gq-e">额度较低，可选择重置券</div>' : ''}${gatewayResetCredits(it.resetCredits, now)}${it.resetBlocked ? '<div class="gq-e">上次兑换结果待核对，暂不可再次兑换</div>' : ''}${d.mine && live(d) && !it.resetBlocked && it.account && it.resetCredits?.available_count > 0 ? `<button class="sm" data-reset-device="${esc(d.name)}" data-reset-account="${esc(it.account)}">立即重置</button>` : ''}</div>`).join('');
  }).join('');
  const running = per.length ? `<table class="gq-devs"><thead><tr><th scope="col">在跑设备</th>
    <th scope="col">Claude</th><th scope="col">Codex</th></tr></thead><tbody>${per.map(x =>
    `<tr><th scope="row">${esc(devName(x))}</th><td>${cliCount(x, 'claude')}</td><td>${cliCount(x, 'codex')}</td></tr>`).join('')}</tbody></table>`
    : '<div class="gq-devs gq-e">没有在线的自有设备</div>';
  return (old ? `<div class="gq-old">${esc(old)}</div>` : '') + cards + running;
}

async function openGatewayReset(device, account) {
  try {
    const data = await api(`/api/devices/${encodeURIComponent(device)}/reset-candidates?account=${encodeURIComponent(account)}`);
    const d = data.details, dev = DEVS.find(x => x.name === device);
    const credits = (d?.reset_credits?.credits || []).filter(c => c.challenge)
      .sort((a, b) => (a.expires_at ?? Infinity) - (b.expires_at ?? Infinity));
    if (!dev?.mine || !credits.length) return toast(d?.reset_blocked ? '上次兑换结果待核对，暂不可再次兑换' : d?.remote_available === false ? '设备的安全协调服务不可用，暂不能兑换' : '没有可验证的重置券');
    const fmt = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'shortOffset'});
    const expiry = c => c.expires_at == null ? '无到期时间' : fmt.format(new Date(c.expires_at * 1000));
    const pct = x => x == null ? '未知' : `${x}%`;
    const dialog = document.createElement('dialog');
    dialog.className = 'reset-dialog';
    dialog.innerHTML = `<form><h2>使用 Codex 重置券</h2>
      <p>设备：${esc(devName(dev))}<br>账号：${esc(d.email)}<br>范围：Codex 额度重置<br>当前用量：主要 ${esc(pct(d.usage.primary))}，次要 ${esc(pct(d.usage.secondary))}</p>
      <label>重置券<select name="credit">${credits.map((c, i) => `<option value="${i}">${esc(expiry(c))}</option>`).join('')}</select></label>
      <p>使用后不可撤销。验证网关账号即确认使用所选券。</p>
      <label>网关账号密码<input name="password" type="password" autocomplete="current-password" required></label>
      ${ME?.totp_enabled ? '<label>二次验证码<input name="totp" inputmode="numeric" autocomplete="one-time-code" required></label>' : ''}
      <div class="reset-actions"><button type="button" data-cancel>取消</button><button type="submit">验证并重置</button></div></form>`;
    document.body.appendChild(dialog);
    let busy = false;
    dialog.addEventListener('close', () => dialog.remove(), {once:true});
    dialog.addEventListener('cancel', e => { if (busy) e.preventDefault(); });
    $('[data-cancel]', dialog).onclick = () => { if (!busy) dialog.close(); };
    $('form', dialog).onsubmit = async e => {
      e.preventDefault();
      if (busy) return;
      const form = e.currentTarget, credit = credits[Number(form.elements.credit.value)];
      if (!credit) return;
      busy = true;
      form.querySelectorAll('button,input,select').forEach(x => x.disabled = true);
      try {
        const request = {challenge:credit.challenge, password:form.elements.password.value, totp:form.elements.totp?.value || ''};
        form.elements.password.value = '';
        if (form.elements.totp) form.elements.totp.value = '';
        try { sessionStorage.setItem('mashu.gateway.reset.pending', JSON.stringify({device, challenge:credit.challenge, user:ME.id})); } catch (_) {}
        let result;
        try { result = await api(`/api/devices/${encodeURIComponent(device)}/reset-authorize`, request); }
        finally { request.password = ''; request.totp = ''; }
        const messages = {reset:'重置完成', alreadyRedeemed:'这次重置已完成', nothingToReset:'当前没有可重置的额度', noCredit:'没有可用重置券', notDispatched:'账号、券或用量已变化，未执行兑换', unknown:'结果未确认，请勿重复尝试'};
        if (result.outcome !== 'unknown') { try { sessionStorage.removeItem('mashu.gateway.reset.pending'); } catch (_) {} }
        dialog.close(); toast(messages[result.outcome] || '结果未确认，请勿重复尝试');
        refresh();
      } catch (err) {
        let message = err.status === 403 ? err.message : '结果未确认，请勿重复尝试';
        if (err.status === 403) { try { sessionStorage.removeItem('mashu.gateway.reset.pending'); } catch (_) {} }
        if (err.status !== 403) {
          try {
            const checked = await api(`/api/devices/${encodeURIComponent(device)}/reset-status`, {challenge:credit.challenge});
            const messages = {reset:'重置完成', alreadyRedeemed:'这次重置已完成', nothingToReset:'当前没有可重置的额度', noCredit:'没有可用重置券', notDispatched:'账号、券或用量已变化，未执行兑换'};
            if (checked.status?.outcome && messages[checked.status.outcome]) { message = messages[checked.status.outcome]; sessionStorage.removeItem('mashu.gateway.reset.pending'); }
          } catch (_) {}
        }
        dialog.close(); toast(message);
      }
    };
    dialog.showModal();
  } catch (err) { toast(err.message); }
}

async function checkGatewayReset() {
  let saved; try { saved = JSON.parse(sessionStorage.getItem('mashu.gateway.reset.pending') || 'null'); } catch (_) {}
  if (!saved || saved.user !== ME?.id || !saved.device || !saved.challenge) return;
  try {
    const checked = await api(`/api/devices/${encodeURIComponent(saved.device)}/reset-status`, {challenge:saved.challenge});
    const messages = {reset:'上次重置已完成', alreadyRedeemed:'上次重置已完成', nothingToReset:'上次没有可重置的额度', noCredit:'上次没有可用重置券', notDispatched:'上次信息已变化，未执行兑换'};
    if (messages[checked.status?.outcome]) { sessionStorage.removeItem('mashu.gateway.reset.pending'); toast(messages[checked.status.outcome]); }
    else toast('上次兑换结果待核对，请勿重复尝试');
  } catch (_) { toast('上次兑换结果待核对，请勿重复尝试'); }
}

function gatewayResetCredits(c, now) {
  if (!c) return '';
  const fmt = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'shortOffset'});
  const when = ts => fmt.format(new Date(ts * 1000));
  const rows = (Array.isArray(c.credits) ? c.credits : []).map(x => {
    const expiry = !x.expiry_known ? '期限未知' : x.expires_at == null ? '无到期时间' : when(x.expires_at);
    const soon = x.expires_at > now && x.expires_at - now <= 72 * 3600;
    return `<div class="gq-e">${x.type === 'codexRateLimits' ? 'Codex 额度重置券' : '未知类型'} · ${esc(expiry)}${soon ? ' · 即将到期' : ''}</div>`;
  }).join('');
  return `<div class="gq-e">重置券：${esc(String(c.available_count))} 次${c.at ? ` · 更新于 ${esc(when(c.at))}` : ''}</div>${rows}${c.credits === null ? '<div class="gq-e">券详情暂不可用</div>' : ''}`;
}

function scheduleFoot() {
  clearTimeout(footTimer);
  footTimer = null;
  const bar = $('#quota');
  if (bar.hidden || !QUOTA_FOLD || footPinned || footMotion.matches || document.hidden ||
      bar.matches(':hover') || $('[data-qfold]').matches(':focus-visible')) return;
  footTimer = setTimeout(() => {
    footCli = footCli === 'claude' ? 'codex' : 'claude';
    $('.gq-frames').dataset.cli = footCli;
    scheduleFoot();
  }, 6000);
}
function renderFoot() {
  if (!footMotion) return;
  const bar = $('#quota'), d = quotaDev();
  bar.hidden = !d;
  if (!d) return scheduleFoot();
  const now = Date.now() / 1000, per = ownRunningDevices();
  const frames = footFrames(d, per, now);
  const pin = frames.reduce((max, f) => f.tight?.used >= 95 && (!max || f.tight.used > max.tight.used) ? f : max, null);
  const wasPinned = footPinned;
  footPinned = pin?.cli || '';
  if (footPinned) footCli = footPinned;
  const row = $('.gq-frames', bar);
  row.dataset.cli = footCli;
  const html = frames.map(({ cli, label, count, tight }) => `<span class="gq-frame" data-cli="${cli}">
    <span class="gq-cli">${sdot(count ? 'busy' : 'idle')}${label}</span><span class="gq-sep" aria-hidden="true">·</span>
    <span class="gq-count">${count} 个在跑</span><span class="gq-sep" aria-hidden="true">·</span>
    ${tight ? `<span class="gq-tight ${quotaTone(tight.used)}"><span class="gq-p">${tight.label} ${tight.used}%</span>${quotaBar(tight.used)}</span>` :
      '<span class="gq-tight gq-e">暂无额度</span>'}</span>`).join('');
  if (row._html !== html) { row.innerHTML = html; row._html = html; }
  $('[data-qfold]', bar).setAttribute('aria-expanded', !QUOTA_FOLD);
  $('#quota-panel').hidden = QUOTA_FOLD;
  if (!QUOTA_FOLD) {
    const pick = $('#quota-device');
    const options = DEVS.map(x => `<option value="${esc(x.name)}">${esc(devOptLabel(x))}</option>`).join('');
    if (pick._html !== options) { pick.innerHTML = options; pick._html = options; }
    pick.value = d.name;
    const body = $('#quota-body'), detail = quotaHtml(d, per, now);
    if (body._html !== detail) { body.innerHTML = detail; body._html = detail; }
  }
  if (wasPinned !== footPinned || footTimer === null) scheduleFoot();
}
function foldQuota() {
  QUOTA_FOLD = !QUOTA_FOLD;
  store('mg_quota_fold', QUOTA_FOLD);
  renderFoot();
  scheduleFoot();
}
function initFoot() {
  const bar = $('#quota'), toggle = $('[data-qfold]', bar);
  footMotion = matchMedia('(prefers-reduced-motion: reduce)');
  toggle.addEventListener('click', foldQuota);
  $('#quota-device').addEventListener('change', ev => { quotaChoice = ev.target.value; renderFoot(); });
  $('#quota-body').addEventListener('click', ev => {
    const button = ev.target.closest('[data-reset-device]');
    if (button) openGatewayReset(button.dataset.resetDevice, button.dataset.resetAccount);
  });
  bar.addEventListener('pointerenter', scheduleFoot);
  bar.addEventListener('pointerleave', scheduleFoot);
  toggle.addEventListener('focus', scheduleFoot);
  toggle.addEventListener('blur', scheduleFoot);
  bar.addEventListener('keydown', ev => {
    if (ev.key === 'Escape' && !QUOTA_FOLD) { foldQuota(); toggle.focus(); }
  });
  footMotion.addEventListener('change', scheduleFoot);
  document.addEventListener('visibilitychange', scheduleFoot);
}

// ---------- 顶栏（#71）：「麻薯远程」+ 面包屑（设备 › 项目 › 会话，可点回上级）、发布状态胶囊、↻、⧉、头像菜单 ----------
// 设备页内嵌时自己的顶栏整条隐藏：它的页签、发布摘要、终端命令、布局状态经同一条 postMessage 通道报上来（mashu:head），
// 这里画进胶囊和头像菜单；点菜单回 {type:'mashu:cmd', cmd} 给那台设备的 iframe，执行仍在设备页里（发布 / 重启接口不变）。
let HEAD = {};            // 设备名 → 内嵌页最近一次报的顶栏摘要
const REL_CLS = ['pend', 'busy', 'bad', 'recent'];
const clip = (x, n) => typeof x === 'string' ? x.slice(0, n) : '';
function cleanHead(h) {
  if (!h || typeof h !== 'object') return null;
  const views = (Array.isArray(h.views) ? h.views : []).slice(0, 12)
    .filter(v => v && typeof v.v === 'string' && /^[a-z]{1,20}$/.test(v.v))
    .map(v => ({v: v.v, label: clip(v.label, 20) || v.v, on: v.on === true, n: Math.max(0, Math.min(999, parseInt(v.n, 10) || 0))}));
  const r = h.rel && typeof h.rel === 'object' ? h.rel : {};
  const rel = {cls: REL_CLS.includes(r.cls) ? r.cls : '', text: clip(r.text, 30), busy: r.busy === true, btnText: clip(r.btnText, 20) || '重启服务',
    btnTitle: clip(r.btnTitle, 400), lines: (Array.isArray(r.lines) ? r.lines : []).slice(0, 10)
      .filter(l => Array.isArray(l) && typeof l[0] === 'string' && typeof l[1] === 'string').map(l => [l[0].slice(0, 12), l[1].slice(0, 240)]),
    progress: (Array.isArray(r.progress) ? r.progress : []).slice(0, 12).filter(p => p && typeof p.title === 'string')
      .map(p => ({title: clip(p.title, 100), rows: (Array.isArray(p.rows) ? p.rows : []).slice(0, 10)
        .filter(l => Array.isArray(l) && typeof l[0] === 'string' && typeof l[1] === 'string')
        .map(l => [clip(l[0], 12), clip(l[1], 260)])}))};
  return {views, rel, ...(h.previewTabs === true ? {previewTabs:true} : {}), ...(h.workbench === true ? {workbench:true} : {}),
    tmux: /^tmux attach -t [\w.:-]{1,60}$/.test(h.tmux || '') ? h.tmux : '', split: h.split === true};
}
// 只认某台已打开设备自己的 iframe、且 origin 是那台设备的地址；返回 {dev, head} 或 null
function headFromMessage(ev) {
  const m = ev && ev.data;
  if (!m || typeof m !== 'object' || m.type !== 'mashu:head') return null;
  const name = Object.keys(FRAMES).find(n => FRAMES[n] && FRAMES[n].contentWindow === ev.source);
  const d = name && DEVS.find(x => x.name === name);
  if (!d || !ev.origin || ev.origin !== originOf(d.url)) return null;
  const head = cleanHead(m.head);
  return head ? {dev: name, head} : null;
}
function frameCmd(cmd, v, focus = true) {
  const f = SEL && FRAMES[SEL.dev], d = SEL && DEVS.find(x => x.name === SEL.dev);
  if (!f || !d || !f.contentWindow) return toast('设备页还没打开');
  try { f.contentWindow.postMessage({type: 'mashu:cmd', cmd, v}, originOf(d.url)); if (focus) f.focus(); } catch (e) { toast('设备页没响应，点 ↻ 重新进入'); }
}
function frameTell(name, cmd) {      // 不抢焦点地给某台设备的页面发一条命令
  const f = FRAMES[name], d = DEVS.find(x => x.name === name);
  try { f.contentWindow.postMessage({type: 'mashu:cmd', cmd}, originOf(d.url)); } catch (e) { /* 页面没开着 */ }
}
function curHead() { return (SEL && HEAD[SEL.dev]) || null; }
// 面包屑：设备 › 项目（bot）› 会话；末级是当前位置不可点，上级点了回到那一层
function curCrumbs() {
  if (!SEL) return [];
  const d = DEVS.find(x => x.name === SEL.dev); if (!d) return [];
  const out = [{t: devName(d), dev: d.name, ch: MAIN}];
  if (!SEL.ch || SEL.ch === MAIN) { out.push({t: d === mashuDev() ? '麻薯' : '主脑'}); return out; }
  if (isHubCh(SEL.ch)) {
    const h = hubAt(d, SEL.ch); if (!h) { out.push({t: 'bot'}); return out; }
    if (h.b) out.push({t: h.b.name, dev: d.name, ch: h.b.channel});
    if (h.s) out.push({t: h.s.title});
    return out;
  }
  const [pid0, key] = SEL.ch.split(/\/(.*)/s);
  const [pid, bid] = pid0.split('@');
  const p = (d.projects || []).find(x => x.id === pid);
  if (!p) { out.push({t: SEL.ch}); return out; }
  const b = bid && projBots(p).length > 1 ? projBots(p).find(x => x.id === bid) : null;
  out.push({t: b ? `${p.title} · ${b.name}` : p.title, dev: d.name, ch: pid0});
  if (key) { const s = (p.sessions || []).find(x => x.key === key); out.push({t: s ? `${s.num != null ? '#' + s.num + ' ' : ''}${s.title || s.key}` : key}); }
  return out;
}
function crumbsHtml() {
  const cs = curCrumbs();
  return cs.map((c, i) => i < cs.length - 1 && c.ch
    ? `<a href="#" class="cb" data-cdev="${esc(c.dev)}" data-cch="${esc(c.ch)}" title="回到 ${esc(c.t)}">${esc(c.t)}</a>`
    : `<span class="cb${i === cs.length - 1 ? ' last' : ''}">${esc(c.t)}</span>`).join('<i class="cb-sep" aria-hidden="true">›</i>');
}
function relCapHtml(h) {
  const r = h && h.rel;
  if (!r || !r.cls) return '';
  const pop = $('#relpop');
  return `<button class="rel-cap ${r.cls}" id="relbtn" aria-haspopup="dialog" aria-expanded="${!!pop && !pop.hidden}" title="${esc(r.lines.map(l => l[0] + '：' + l[1]).join('\n'))}"><i class="rel-dot"></i><span>${esc(r.text)}</span></button>`;
}
function relPopHtml(h) {
  const r = (h && h.rel) || {lines: [], busy: false, btnText: '重启服务', btnTitle: ''};
  return `<div class="rp-hd">版本与发布 · ${esc((SEL && devName(DEVS.find(x => x.name === SEL.dev) || {name: SEL.dev})) || '')}</div>
    <dl class="rp-dl">${r.lines.map(l => `<dt>${esc(l[0])}</dt><dd>${esc(l[1])}</dd>`).join('') || '<dt>线上</dt><dd>设备页还没报上来</dd>'}</dl>
    ${(r.progress || []).map((item, i) => `<details class="rp-attempt" ${i === 0 ? 'open' : ''}><summary>${esc(item.title)}</summary><dl class="rp-dl">${item.rows.map(([label, value]) => `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join('')}</dl></details>`).join('')}
    <p class="rp-note">换版本由主脑执行 mashu-dev release；「重启服务」只重启不换版本。</p>
    <div class="rp-acts"><button class="sm" data-gcmd="restart" ${r.busy || !h ? 'disabled' : ''} title="${esc(r.btnTitle)}">${esc(r.btnText)}</button></div>`;
}
function acctMenuHtml() {
  const h = curHead();
  const it = (attrs, label, k) => `<button class="am-i" role="menuitem" ${attrs}><span>${label}</span>${k ? `<span class="am-k">${k}</span>` : ''}</button>`;
  return `<div class="am-who"><span class="av-c">${esc(avChar())}</span><span><b>${esc(ME ? ME.username : '')}</b><small>${esc(ME ? ROLE[ME.role] || ME.role : '')}</small></span></div>
    <div class="am-hr"></div>
    <div class="am-sm">${it('data-gact="reload"', '刷新当前设备', '↻')}${it('data-gact="newtab"', '新标签打开', '⧉')}<div class="am-hr"></div></div>
    ${shellOn(curDev()) ? `${it('data-gact="tree"', '所有设备的 bot')}` : h ? `<div class="am-sec">页面</div><div class="am-views">${h.views.map(v => `<button class="am-v${v.on ? ' on' : ''}" role="menuitemradio" aria-checked="${v.on}" data-gview="${esc(v.v)}">${esc(v.label)}${v.n ? `<b>${v.n}</b>` : ''}</button>`).join('')}</div>
      ${it('data-gcmd="palette"', '命令面板', '⌘K')}${it('data-gcmd="layout"', '布局 / 分屏', h.split ? '已分屏' : '')}
      ${h.tmux ? it(`data-gterm="${esc(h.tmux)}" title="点击复制：${esc(h.tmux)}"`, '终端', '复制命令') : ''}
      ${it('data-gact="relpop"', '版本与重启', h.rel.cls ? esc(h.rel.text) : '')}`
      : `<div class="am-note">${SEL ? '设备页加载后，这里会出现页面切换、终端、⌘K、布局和版本' : '先在左侧选一台设备'}</div>`}
    <div class="am-hr"></div>
    <a class="am-i" role="menuitem" href="/?tab=mydev"><span>管理</span><span class="am-k">设备、分享、账号</span></a>
    ${ME?.role==='superadmin'?'<a class="am-i" role="menuitem" href="/?tab=devices"><span>全部设备</span></a>':''}
    ${it('id="logout"', '退出')}`;
}
// ---------- 新版设备：设备页显示自己的完整工作台，网关只画它侧栏最上面留的那一行 ----------
// 设备页每次报 {type:'mashu:dock', box, theme}：box 是那一行在它页面里的位置，看不见（侧栏收起、抽屉没开、被弹窗盖住）时是 null。
// 设备名、别的设备、账号都由这里画，不发给设备页。别人的设备不用这一行，保留网关自己的顶栏。
const SHELL_OLD = new Set();          // 这次打开确认不是新版的设备：别再按摘要当成新版
let SHELL = {}, SHELL_OK = {};       // 设备名 → 这次报的 {box, theme}；设备名 → 是不是新版（记在本浏览器，设备离线时也知道）
// 圆点：正开着、页面有回应的设备就是连得上，不看摘要这一次取没取到
const devDot = d => d.status === 'offline' ? 'off' : d.status === 'error' && !SHELL[d.name] ? 'bad' : '';
const devNeeds = d => Number.isFinite(d.needs) ? d.needs : d.pending || 0;
const curDev = () => (SEL && DEVS.find(x => x.name === SEL.dev)) || null;
const shellOn = d => !!(d && SHELL_OK[d.name]);
function markShell(name, on) {
  if (!!SHELL_OK[name] === on) return;
  if (on) SHELL_OK[name] = 1; else { delete SHELL_OK[name]; delete SHELL[name]; }
  store(ukey('mg_shell'), SHELL_OK); renderShell();
}
function dockFromMessage(ev) {
  const m = ev && ev.data;
  if (!m || typeof m !== 'object' || m.type !== 'mashu:dock') return null;
  const name = Object.keys(FRAMES).find(n => FRAMES[n] && FRAMES[n].contentWindow === ev.source);
  const d = name && DEVS.find(x => x.name === name);
  if (!d || !ev.origin || ev.origin !== originOf(d.url)) return null;
  let box = null;
  if (Array.isArray(m.box) && m.box.length === 4 && m.box.every(Number.isSafeInteger)) {
    const [x, y, w, h] = m.box;
    if (x >= 0 && y >= 0 && y <= 200 && w >= 120 && w <= 640 && h >= 36 && h <= 64) box = m.box;
  }
  return {dev: name, box, theme: m.theme === 'dark' ? 'dark' : 'light'};
}
function dockHtml(d) {
  const more = DEVS.filter(x => x !== d && x.mine && live(x)).reduce((n, x) => n + devNeeds(x), 0);
  return `<button type="button" id="dockbtn" aria-haspopup="menu" aria-expanded="${!$('#shellmenu').hidden}" aria-controls="shellmenu" title="切换设备、账号与更多"><i class="dk-dot ${devDot(d)}" aria-hidden="true"></i><span class="dk-n">${esc(devName(d))}</span>
    <svg class="dk-car" width="13" height="13" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg>${more ? `<span class="dk-o" title="别的设备上有 ${more} 件等你处理">别处 ${more} 件</span>` : ''}<span class="av-c">${esc(avChar())}</span></button>`;
}
function shellMenuHtml(d) {
  const it = (attrs, label, k) => `<button type="button" class="am-i" role="menuitem" ${attrs}><span class="sm-t">${label}</span>${k ? `<span class="am-k">${k}</span>` : ''}</button>`;
  const row = x => { const n = x.mine && live(x) ? devNeeds(x) : 0;
    const sub = x.status === 'offline' ? offlineText(x) : devDot(x) === 'bad' ? '取不到状态' : x.mine ? '' : `${x.owner || ''} · ${PERM[x.perm] || accessLabel(x)}`;
    return `<button type="button" class="am-i${x === d ? ' on' : ''}" role="menuitemradio" aria-checked="${x === d}" data-gdevice="${esc(x.name)}" title="${esc([devName(x), x.owner, accessLabel(x)].filter(Boolean).join(' · '))}"><i class="dk-dot ${devDot(x)}" aria-hidden="true"></i><span class="sm-t">${esc(devName(x))}${sub ? `<small>${esc(sub)}</small>` : ''}</span>${n ? `<span class="dk-o" title="${n} 件等你处理">${n}</span>` : ''}${x === d ? '<span class="am-k">✓</span>' : ''}</button>`; };
  const own = DEVS.filter(x => x.mine), rest = DEVS.filter(x => !x.mine);
  const pins = PINNED.map(x => ({x, f: findPin(x)})).filter(({f}) => f.d && live(f.d) && (f.main || f.b));
  return `${own.length ? `<div class="am-sec">我的设备</div>${own.map(row).join('')}` : ''}${rest.length ? `<div class="am-sec">别人的设备</div>${rest.map(row).join('')}` : ''}
    ${pins.length ? `<div class="am-sec">置顶</div>${pins.map(({x, f}) => { const b = f.main ? f.d.assistant || {state: 'rest'} : f.b; return `<button type="button" class="am-i" role="menuitem" data-cdev="${esc(x.dev)}" data-cch="${esc(x.ch)}">${sdot(b.state)}<span class="sm-t">${esc(pinLabel(f))}<small>${esc(devName(f.d))}</small></span>${b.pending ? `<span class="dk-o">${b.pending}</span>` : ''}</button>`; }).join('')}` : ''}
    ${DEVS.length > 1 ? it('data-gact="tree"', '所有设备的 bot') : ''}
    <div class="am-hr"></div>
    <div class="am-who"><span class="av-c">${esc(avChar())}</span><span><b>${esc(ME ? ME.username : '')}</b><small>${esc(ME ? ROLE[ME.role] || ME.role : '')}</small></span></div>
    ${it('data-gact="reload"', '重新打开这台设备')}${it('data-gact="newtab"', '在新标签打开')}
    <a class="am-i" role="menuitem" href="/?tab=mydev"><span class="sm-t">管理</span><span class="am-k">设备、分享、账号</span></a>
    ${ME?.role === 'superadmin' ? '<a class="am-i" role="menuitem" href="/?tab=devices"><span class="sm-t">全部设备</span></a>' : ''}
    ${it('id="logout"', '退出登录')}`;
}
function dockBox(d) {
  const f = FRAMES[d.name], s = SHELL[d.name];
  if (f && !f.hidden && d.status !== 'offline' && s) return s.box;
  return [0, 0, Math.min(296, $('#stage').clientWidth || 296), 46];                 // 设备页还没打开或离线：放在左上角，随时能换设备
}
function renderShell() {
  const root = document.body; if (!root || !root.classList || !$('#dock')) return;
  const d = curDev(), on = shellOn(d), dock = $('#dock');
  root.classList.toggle('shell', on);
  root.classList.toggle('theirs', on && !d.mine);
  const theme = on ? (SHELL[d.name] ? SHELL[d.name].theme : load('mg_theme', '')) : '';
  if (theme) { document.documentElement.dataset.theme = theme; store('mg_theme', theme); } else delete document.documentElement.dataset.theme;
  const box = on && d.mine ? dockBox(d) : null, m = $('#shellmenu');
  dock.hidden = !box;
  if (!box) { m.hidden = true; return; }
  Object.assign(dock.style, {left: box[0] + 'px', top: box[1] + 'px', width: box[2] + 'px', height: box[3] + 'px'});
  if (!m.hidden) {
    const h = shellMenuHtml(d); if (m._html !== h) m.innerHTML = m._html = h;
    const top = $('#stage').getBoundingClientRect().top + box[1] + box[3] + 2;
    Object.assign(m.style, {left: box[0] + 10 + 'px', top: top + 'px', width: Math.min(Math.max(box[2] - 20, 268), innerWidth - box[0] - 20) + 'px', maxHeight: innerHeight - top - 12 + 'px'});
  }
  const h = dockHtml(d); if (dock._html !== h) dock.innerHTML = dock._html = h;
}
function toggleShell() {
  const m = $('#shellmenu'), open = m.hidden;
  closePops();
  if (open) { m.hidden = false; renderShell(); }
}
// 换设备：回到那台设备上次的样子（新版设备页自己记得；老版按上次看的对话打开）
const LAST_CH = {};
function openDev(name) { closePops(); return select(name, LAST_CH[name] || MAIN); }
function openTree() { closePops(); document.body.classList.add('drawer'); $('#q').focus({preventScroll: true}); }
function avChar() { return ME && ME.username ? [...ME.username][0].toUpperCase() : '·'; }
function renderTop() {
  renderShell();
  const c = $('#cur'); if (!c) return;
  const ch = crumbsHtml(); if (c._html !== ch) { c.innerHTML = c._html = ch; c.title = curTitle(); }
  const rc = relCapHtml(curHead()), rb = $('#relcap'); if (rb._html !== rc) rb.innerHTML = rb._html = rc;
  const pop = $('#relpop'); if (!pop.hidden) { const h = relPopHtml(curHead()); if (pop._html !== h) pop.innerHTML = pop._html = h; }
  const m = $('#acctMenu'); if (!m.hidden) { const h = acctMenuHtml(); if (m._html !== h) m.innerHTML = m._html = h; }
}
function closePops() { $('#acctMenu').hidden = true; $('#relpop').hidden = true; $('#shellmenu').hidden = true; $('#acct').setAttribute('aria-expanded', 'false'); renderTop(); }
function toggleMenu() {
  const m = $('#acctMenu'), open = m.hidden;
  closePops();
  if (!open) return;
  m.innerHTML = m._html = acctMenuHtml(); m.hidden = false; $('#acct').setAttribute('aria-expanded', 'true');
}
function toggleRel() {
  const p = $('#relpop'), open = p.hidden;
  closePops();
  if (!open) return;
  p.innerHTML = p._html = relPopHtml(curHead()); p.hidden = false; renderTop();
}
function onTopClick(ev) {
  const t = ev.target instanceof Element ? ev.target : null; if (!t) return;
  const cb = t.closest('[data-cdev]');
  if (cb) { ev.preventDefault(); closePops(); return select(cb.dataset.cdev, cb.dataset.cch, true); }
  if (t.closest('#dockbtn')) return toggleShell();
  const gd = t.closest('[data-gdevice]');
  if (gd) return openDev(gd.dataset.gdevice);
  if (t.closest('#acct')) return toggleMenu();
  if (t.closest('#relbtn')) return toggleRel();
  const gv = t.closest('[data-gview]');
  if (gv) { closePops(); return frameCmd('view', gv.dataset.gview); }
  const gc = t.closest('[data-gcmd]');
  if (gc) { if (gc.disabled) return; closePops(); return frameCmd(gc.dataset.gcmd); }
  const gt = t.closest('[data-gterm]');
  if (gt) { closePops(); return navigator.clipboard ? navigator.clipboard.writeText(gt.dataset.gterm).then(() => toast('已复制：' + gt.dataset.gterm), () => toast(gt.dataset.gterm)) : toast(gt.dataset.gterm); }
  const ga = t.closest('[data-gact]');
  if (ga) { const a = ga.dataset.gact; if (a === 'relpop') { $('#acctMenu').hidden = true; return toggleRel(); } if (a === 'tree') return openTree(); closePops(); return $('#' + a).click(); }
  if (t.closest('#logout')) return logout();
  if (!t.closest('#acctMenu, #relpop, #shellmenu')) { if (!$('#acctMenu').hidden || !$('#relpop').hidden || !$('#shellmenu').hidden) closePops(); }
}
async function logout() { closePreview(); await api('/auth/logout', {}).catch(() => {}); location.replace('/'); }

function curTitle() {
  if (!SEL) return '';
  const d = DEVS.find(x => x.name === SEL.dev); if (!d) return '';
  if (!SEL.ch || SEL.ch === MAIN) return d === mashuDev() ? `麻薯 · ${devName(d)}` : `主脑 · ${devName(d)}`;
  if (isHubCh(SEL.ch)) { const h = hubAt(d, SEL.ch); return h ? [h.s && h.s.title, h.b && h.b.name, h.p.title, devName(d)].filter(Boolean).join(' · ') : devName(d); }
  const [pid0, key] = SEL.ch.split(/\/(.*)/s);
  const [pid, bid] = pid0.split('@');
  const p = (d.projects || []).find(x => x.id === pid);
  const s = p && key ? p.sessions.find(x => x.key === key) : null;
  if (!p) return `${devName(d)} · ${SEL.ch}`;
  if (!s && bid && projBots(p).length > 1) { const b = projBots(p).find(x => x.id === bid); if (b) return `${b.name} · ${p.title} · ${devName(d)}`; }
  return s ? `${s.num != null ? '#' + s.num + ' ' : ''}${s.title || s.key} · ${p.title} · ${devName(d)}` : `${p.title} · ${devName(d)}`;
}

// 选中同步（#47）：内嵌的设备麻薯页切会话时发 {type:'mashu:nav', ch}。只认当前显示的那台设备的 iframe、
// 且 origin 必须是这台设备自己的地址（子域名 / 端口），格式不对、来源不对一律忽略。返回新的频道或 null。
function originOf(url) { try { return new URL(url).origin; } catch (e) { return null; } }
function navFromMessage(ev) {
  const m = ev && ev.data;
  if (!m || typeof m !== 'object' || m.type !== 'mashu:nav' || typeof m.ch !== 'string' || !m.ch || m.ch.length > 400) return null;
  if (!SEL || !FRAMES[SEL.dev] || FRAMES[SEL.dev].contentWindow !== ev.source) return null;
  const d = DEVS.find(x => x.name === SEL.dev);
  if (!d || !ev.origin || ev.origin !== originOf(d.url)) return null;
  return m.ch === SEL.ch ? null : m.ch;
}
// 设备页负责原生工作台布局。主站只把自己的播放器放进对应网格，不跨源移动 iframe。
let preview = null, previewSeq = 0;
function previewOutcome(tab, status, message) {
  tab.loadState = {status, message};
  const done = tab.workbenchDone;
  delete tab.workbenchDone;
  done?.(status, message);
}
function closePreview() {
  if (!preview) return;
  const {seq, play} = preview;
  previewOutcome(preview, 'stale_page', '试玩页已关闭');
  preview = null;
  play.remove();
  $('#stage').style.removeProperty('grid-template');
  frameCmd('previewClose', seq);
}
function openPreview(dev, id, workbenchDone, grant) {
  if (preview?.dev === dev && preview.id === id) {
    frameCmd('previewOpen', preview.seq, !workbenchDone);
    if (workbenchDone) {
      preview.workbenchDone = workbenchDone;
      if (preview.loadState?.status === 'displayed') {
        if (!preview.play.hidden && preview.play.style.visibility !== 'hidden') {
          previewOutcome(preview, 'displayed', '已聚焦同一试玩页签');
        } else {
          preview.focusExisting = true;
        }
      } else if (preview.attempt && preview.loadState) {
        playPreview(preview, false, grant);
      }
    }
    return;
  }
  if (preview) {
    previewOutcome(preview, 'stale_page', '试玩页已被替换');
    preview.play.remove();
  }
  const play = document.createElement('section');
  play.id = 'play';
  play.hidden = true;
  play.innerHTML = '<div class="tools"><strong>本机试玩</strong><button class="sm refresh">刷新</button><button class="sm zoom">放大</button><button class="sm pop">新窗口 ↗</button><button class="sm back" aria-label="关闭试玩" title="关闭试玩">✕</button></div><div role="status">正在连接…</div>';
  const tab = preview = {dev, id, play, seq: ++previewSeq, attempt: 0, workbenchDone, grant};
  $('.back', play).onclick = closePreview;
  $('.refresh', play).onclick = () => playPreview(tab);
  $('.pop', play).onclick = () => playPreview(tab, true);
  const zoom = $('.zoom', play);
  zoom.onclick = async () => {
    if (document.fullscreenElement === play) return document.exitFullscreen();
    if (document.fullscreenEnabled) {
      try { await play.requestFullscreen(); return; } catch (_) {}
    }
    frameCmd('previewExpand', tab.seq);
  };
  play.onfullscreenchange = () => { zoom.textContent = document.fullscreenElement === play ? '还原' : '放大'; };
  $('#stage').append(play);
  frameCmd('previewOpen', tab.seq, !workbenchDone);
}
function placePreview(m) {
  const tab = preview;
  if (!tab || tab.seq !== m.seq || typeof m.blocked !== 'boolean') return;
  const {play} = tab, stage = $('#stage');
  if (m.box !== null) {
    if (!Array.isArray(m.box) || m.box.length !== 4 || ![...m.box].every(Number.isSafeInteger)) return;
    const [x, y, w, h] = m.box;
    if (x < 0 || y < 0 || w <= 0 || h <= 0 || x+w > stage.clientWidth+1 || y+h > stage.clientHeight+1) return;
    stage.style.gridTemplate = y+'px '+h+'px 1fr / '+x+'px '+w+'px 1fr';
  }
  // 菜单和拖动临时让出交互区域，不重新装载。真正切页、收起才挂起播放器。
  play.style.visibility = m.blocked ? 'hidden' : '';
  play.hidden = m.box === null;
  const frame = $('iframe', play);
  if (frame && frame.hidden !== play.hidden) {
    if (play.hidden && tab.loadState?.status === 'displayed') tab.loadState = null;
    frame.hidden = play.hidden;
    frame.contentWindow.setPaneHidden?.(play.hidden);
  }
  if (!play.hidden && !m.blocked && tab.focusExisting) {
    tab.focusExisting = false;
    previewOutcome(tab, 'displayed', '已聚焦同一试玩页签');
  }
  if (!play.hidden && !m.blocked && !tab.attempt) {
    const grant = tab.grant;
    delete tab.grant;
    playPreview(tab, false, grant);
  }
}
async function playPreview(tab, separate = false, grant) {
  const {dev, id, play} = tab;
  const w = separate ? window.open('', '_blank') : null;
  if (separate && !w) return toast('请允许打开新窗口');
  if (w) w.opener = null;
  const status = $('[role=status]', play);
  if (!w) {
    tab.attempt++;
    tab.loadState = null;
    $('iframe', play)?.remove();
    status.textContent = '正在连接…';
    status.hidden = false;
  }
  const attempt = tab.attempt;
  try {
    const r = grant || await api('/api/devices/' + encodeURIComponent(dev) + '/preview',
      {id, mode: separate ? 'document' : 'iframe'});
    if (preview !== tab || tab.attempt !== attempt) { w?.close(); return; }
    let doc;
    if (w) doc = w.document;
    else {
      $('strong', play).textContent = r.name;
      status.hidden = true;
      const frame = document.createElement('iframe');
      frame.title = '本机试玩';
      frame.allow = 'autoplay; fullscreen';
      frame.hidden = play.hidden;
      play.append(frame);
      doc = frame.contentDocument;
    }
    // 在新建的同源空白文档内提交，防止按窗口名寻址时把授权交给第三方。
    const form = doc.createElement('form'), field = doc.createElement('input');
    form.method = 'POST'; form.action = location.origin + '/__preview/start';
    field.type = 'hidden'; field.name = 'ticket'; field.value = r.ticket;
    form.append(field); doc.body.append(form); form.submit();
  } catch (err) {
    w?.close();
    if (preview !== tab || tab.attempt !== attempt) return;
    if (w) toast(err.message);
    else {
      status.hidden = false; status.textContent = err.message;
      previewOutcome(tab, [401,403].includes(err.status) ? 'unauthorized' : err.status === 410 ? 'expired' : 'load_failed', err.message);
    }
  }
}
async function workbenchPreview(ev, m, d, f) {
  if (!HEAD[d.name]?.workbench || !Number.isSafeInteger(m.action) || m.action < 1 ||
      typeof m.preview !== 'string' || !/^[a-f0-9]{32}$/.test(m.preview) ||
      !Number.isFinite(m.deadline) || m.deadline > Date.now()+15000) return;
  const done = (status, message) => ev.source.postMessage({type:'mashu:cmd', cmd:'workbenchResult',
    v:{id:m.action, status, message}}, ev.origin);
  const channel = SEL?.ch;
  const samePage = () => !document.hidden && SEL?.dev === d.name && FRAMES[d.name] === f && !f.hidden &&
    SEL?.ch === channel && DEVS.some(device => device.name === d.name && device.status !== 'offline') && Date.now() < m.deadline;
  if (!samePage()) return done('stale_page', '来源页已切换或动作已过期');
  const previous = preview;
  if (previous?.dev === d.name && previous.id === m.preview && !previous.loadState) {
    previous.workbenchDone = done;
    frameCmd('previewOpen', previous.seq, false);
    return;
  }
  let grant;
  try {
    grant = await api('/api/devices/' + encodeURIComponent(d.name) + '/preview', {id:m.preview, mode:'iframe'});
  } catch (err) {
    return done([401,403].includes(err.status) ? 'unauthorized' : err.status === 410 ? 'expired' : 'load_failed', err.message);
  }
  if (!samePage() || previous !== preview) return done('stale_page', '来源页已切换或动作已过期');
  if (previous && previous.id !== m.preview && !window.confirm('已有打开的试玩，替换可能丢失未保存的进度。要打开新试玩吗？')) {
    return done('needs_confirmation', '保留了当前试玩');
  }
  if (!samePage()) return done('stale_page', '来源页已切换或动作已过期');
  openPreview(d.name, m.preview, done, grant);
}
function onFrameMessage(ev) {
  const m = ev.data;
  if (m?.type === 'mashu:previewResult') {
    const tab = preview;
    const frame = tab && $('iframe', tab.play);
    if (frame?.contentWindow !== ev.source || ev.origin !== location.origin || !tab) return;
    if (m.status === 'suspended') tab.loadState = null;
    if (m.status === 'displayed' && !tab.play.hidden) previewOutcome(tab, 'displayed', '试玩页面已显示');
    if (['unauthorized','expired','load_failed'].includes(m.status)) previewOutcome(tab, m.status, m.message);
    return;
  }
  if (m?.type === 'mashu:preview' || m?.type === 'mashu:previewPane' || m?.type === 'mashu:workbenchPreview') {
    const d = SEL && DEVS.find(x => x.name === SEL.dev);
    const f = d && FRAMES[d.name];
    if (!f || f.hidden || d.status === 'offline' || f.contentWindow !== ev.source || originOf(d.url) !== ev.origin) return;
    if (m.type === 'mashu:workbenchPreview') return workbenchPreview(ev, m, d, f);
    if (m.type === 'mashu:previewPane') return placePreview(m);
    if (m.device !== d.name || typeof m.id !== 'string' || !/^[a-f0-9]{32}$/.test(m.id)) return;
    if (!HEAD[d.name]?.previewTabs) return toast('请更新设备端工作台后重新进入');
    return openPreview(d.name, m.id);
  }
  const dk = dockFromMessage(ev);
  if (dk) {
    const was = SHELL[dk.dev]; SHELL[dk.dev] = {box: dk.box, theme: dk.theme};
    clearTimeout(FRAMES[dk.dev]._wait);
    if (SEL && SEL.dev === dk.dev && was && was.box && !dk.box) $('#shellmenu').hidden = true;
    markShell(dk.dev, true);
    return renderShell();
  }
  const hd = headFromMessage(ev);
  if (hd) {
    HEAD[hd.dev] = hd.head;
    if (hd.head.workbench && hd.dev === SEL?.dev) frameCmd('workbenchReady', true, false);
    return renderTop();
  }
  const ch = navFromMessage(ev);
  if (!ch) return;
  const prev = SEL, d = DEVS.find(x => x.name === SEL.dev);
  SEL = {dev: SEL.dev, ch}; LAST_CH[SEL.dev] = ch; store('mg_sel', SEL);
  if (d) revealWorker(d, prev);
  renderTree(); renderTop();
}

function opening(text) {
  let n = $('#stage .opening'); if (!n) { n = document.createElement('div'); n.className = 'opening'; $('#stage').append(n); }
  n.textContent = text; n.hidden = !text; n.style.display = text ? '' : 'none';
}
function note(html) {
  let n = $('#stage .note'); if (!n) { n = document.createElement('div'); n.className = 'note'; $('#stage').append(n); }
  n.innerHTML = html; n.hidden = !html;
}

// 点 bot 卡只开对话、不动展开状态；换到某个 worker（链接 / 点对点 / 设备页里切过去）时，它所属的 bot 展开一次让选中项看得见
function revealWorker(d, prev) {
  if (!SEL || !/^worker:|\//.test(String(SEL.ch)) || (prev && prev.dev === SEL.dev && prev.ch === SEL.ch)) return;
  const k = pjKey(d, SEL.ch);
  if (!OPEN_PJ.has(k)) { OPEN_PJ.add(k); saveSets(); }
}
async function select(name, ch, fromClick, focus) {
  const d = DEVS.find(x => x.name === name); if (!d) return;
  if (preview && (preview.dev !== name || d.status === 'offline')) closePreview();
  const prev = SEL;
  SEL = {dev: name, ch: ch || MAIN}; LAST_CH[name] = SEL.ch; store('mg_sel', SEL);
  revealWorker(d, prev);
  if (prev && prev.dev !== name && SHELL[prev.dev] && FRAMES[prev.dev]) frameTell(prev.dev, 'drawerClose');
  document.body.classList.remove('drawer');
  renderTree(); renderTop();
  for (const [n, f] of Object.entries(FRAMES)) f.hidden = n !== name;
  if (d.disabled) {
    note(`<div class="card"><h2>${esc(devName(d))} 已停用</h2><p class="mute">主人 ${esc(d.owner || '未知')} · 请先启用设备。</p>
      <a href="/?tab=mydev&device=${encodeURIComponent(d.name)}">管理设备</a></div>`);
    if (FRAMES[name]) { reloadDevice(name); }
    return;
  }
  if (d.status === 'offline') {
    note(`<div class="card"><h2>${esc(devName(d))} 离线</h2><p class="mute">设备没有连上网关（最后在线 ${ago(d.last_seen)}）。
      设备恢复联网后左侧会自动变回在线，再点一次即可。其他设备不受影响。</p></div>`);
    if (FRAMES[name]) FRAMES[name].hidden = true;
    return;
  }
  if (d.mashu_orca) {
    if (!d.mine || d.perm !== 'control') {
      note('<div class="card"><h2>mashu_orca</h2><p>仅设备所有者可以打开。</p></div>');
      return;
    }
    note(`<div class="card"><h2>mashu_orca</h2><a href="/mashu_orca" target="_blank" rel="noopener">打开 mashu2 并确认配对</a></div>`);
    return;
  }
  note('');
  const hash = '#/chat/' + encodeURIComponent(SEL.ch) + (focus ? '/' + focus : '');
  let f = FRAMES[name];
  if (f && !fromClick && f.dataset.ready) return;
  // 跨源重设 src 即使只改片段也可能换文档。支持试玩页签的版本在已有工作台内切会话。
  if (HEAD[name]?.previewTabs && f?.dataset.ready) return frameCmd('channel', {ch: SEL.ch, focus: focus || null});
  if (f && f.dataset.ready) { f.src = d.url + '/' + hash; f.hidden = false; return; }   // 同一文档只改 hash：不刷新、不重新登录
  // iframe 先同步建好再去换票据：换票据期间再点这台设备只改选中项，不会重复建出第二个 iframe 盖在上面
  if (!f) { f = document.createElement('iframe'); f.title = devName(d);
    f.onload = () => { if (preview?.dev === name) closePreview();
      // 以为是新版、但页面开了一会儿还没报那一行在哪：设备被换回老版本了，退回原来的列表
      clearTimeout(f._wait); if (f.dataset.ready && !SHELL[name]) f._wait = setTimeout(() => { if (FRAMES[name] === f && !SHELL[name]) { SHELL_OLD.add(name); markShell(name, false); } }, 12000); };
    f.setAttribute('allow', 'clipboard-read; clipboard-write; fullscreen' + (d.mine ? '; autoplay; encrypted-media; picture-in-picture; gamepad' : ''));      // 自己设备里嵌的网页和视频窗口要用
    f.setAttribute('referrerpolicy', 'no-referrer'); FRAMES[name] = f; $('#stage').append(f); }
  if (f.dataset.opening) return;
  f.dataset.opening = '1';
  opening(`正在打开 ${devName(d)}…`);
  try {
    const r = await api(`/api/devices/${encodeURIComponent(name)}/open`, {});
    if (FRAMES[name] !== f) return;                                       // 期间被移除（权限收回 / 重新进入）
    const want = SEL && SEL.dev === name ? SEL.ch : (ch || MAIN);           // 按换票据期间最新的选中项深链
    f.src = r.url + (r.url.includes('?') ? '&' : '?') + 'embed=1&shell=' + (d.mine ? 1 : 2) + (fromClick ? '' : '&soft=1') + '#/chat/' + encodeURIComponent(want) + (focus ? '/' + focus : '');   // embed=1：设备页隐藏自己的侧栏（#47）
    f.dataset.ready = '1';
    f.hidden = !(SEL && SEL.dev === name);
  } catch (e) {
    if (FRAMES[name] === f) reloadDevice(name);
    if (e.status === 401) return location.replace('/');
    if (SEL && SEL.dev === name) note(`<div class="card"><h2>打不开 ${esc(devName(d))}</h2><p class="err">${esc(e.message)}</p></div>`);
  } finally { delete f.dataset.opening; opening(''); }
}

async function openNewTab(dev, ch) {
  const w = window.open('', '_blank');
  try { const r = await api(`/api/devices/${encodeURIComponent(dev)}/open`, {}); w.opener = null; w.location = r.url + '#/chat/' + encodeURIComponent(ch); }
  catch (e) { w.close(); toast(e.message); }
}
function reloadDevice(name) {
  if (preview?.dev === name) closePreview();
  const f = FRAMES[name]; if (f) { f.remove(); clearTimeout(f._wait); delete FRAMES[name]; } delete HEAD[name]; delete SHELL[name];
}

async function api(path, body) {
  const opt = {method: body === undefined ? 'GET' : 'POST', headers: {}, credentials: 'same-origin'};
  if (body !== undefined) { opt.headers['Content-Type'] = 'application/json'; opt.body = JSON.stringify(body); }
  const r = await fetch(path, opt);
  let data = {}; try { data = await r.json(); } catch (e) {}
  if (!r.ok) { const e = new Error(data.error || ('HTTP ' + r.status)); e.status = r.status; e.data = data; throw e; }
  return data;
}
function toast(msg) { const el = $('#toast'); el.textContent = msg; el.hidden = false; setTimeout(() => el.hidden = true, 4000); }

// 设备忙的时候偶尔取不到摘要：一分钟内沿用上一次的，不让整列忽然变红
function keepLast(before, now, ts) {
  return now.map(d => {
    if (d.status === 'ok') { if (!d.loading) d._at = ts; return d; }
    const old = d.status === 'error' && before.find(x => x.name === d.name && x.status === 'ok' && x._at && ts - x._at < 60000);
    return old ? {...old, url: d.url, perm: d.perm, mine: d.mine, label: d.label, owner: d.owner} : d;
  });
}
async function refresh(quick) {
  clearTimeout(timer);
  let again = false;
  try {
    const r = await api('/api/overview' + (quick === true ? '?quick=1' : ''));
    again = BOOTING = r.devices.some(d => d.loading);
    const prev = Object.fromEntries(DEVS.map(d => [d.name, d.status]));
    DEVS = keepLast(DEVS, r.devices, Date.now()); rememberPins();
    for (const d of DEVS) if (d.shell && !SHELL_OLD.has(d.name)) markShell(d.name, true);      // 反过来不靠摘要：记着是新版、实际不是的，打开后 12 秒自己退回
    for (const d of DEVS) {
      if (prev[d.name] === 'offline' && d.status !== 'offline' && FRAMES[d.name]) reloadDevice(d.name);   // 断线重连后重新进入
    }
    for (const n of Object.keys(FRAMES)) if (!DEVS.find(d => d.name === n)) reloadDevice(n);   // 权限被收回
    renderTree(); renderTop();
    if (SEL && DEVS.find(d => d.name === SEL.dev)) {
      const d = DEVS.find(x => x.name === SEL.dev);
      if (d.status === 'offline' || !FRAMES[SEL.dev] || (prev[SEL.dev] === 'offline')) select(SEL.dev, SEL.ch);
    }
  } catch (e) {
    if (e.status === 401) return location.replace('/');
    if (e.status === 403) return location.replace('/');      // 要先开二次验证：主站会引导
  }
  timer = setTimeout(refresh, again ? 50 : document.hidden ? 30000 : 10000);      // 标签页在后台时放慢
}

async function boot() {
  try { const r = await api('/auth/me'); ME = r.user; if (r.must_totp) return location.replace('/'); }
  catch (e) { return location.replace('/'); }
  $('#avc').textContent = avChar(); $('#acct').title = `${ME.username} · ${ROLE[ME.role] || ME.role}（账号与更多）`;
  loadUserPrefs();
  await Promise.all([loadOrder(), refresh(true)]);
  renderTree();
  checkGatewayReset();
  if (SEL && !DEVS.find(d => d.name === SEL.dev)) SEL = null;
  if (!SEL) { const d = mashuDev() || DEVS.find(x => x.status === 'ok') || DEVS[0]; if (d) SEL = {dev: d.name, ch: MAIN}; }   // 默认打开麻薯
  if (SEL) select(SEL.dev, SEL.ch);
  else note('<div class="card"><p class="mute">左侧选一个 bot 开始。</p></div>');
}

// 拖拽排序（#63、#84）：HTML5 拖放。worker 只在所属 bot 的同一层内排序。
const WORKER_DRAG_ROW = '.seq-row[data-dkind="worker"]';
function dragTarget(ev) {
  if (!DRAG) return null;
  const sel = DRAG.kind === 'worker' ? WORKER_DRAG_ROW : DRAG.kind === 'bot' ? '.bot-card[data-dkind="bot"]' : DRAG.kind === 'pin' ? '[data-dkind="pin"]' : '.dev-grp[data-dkind="grp"]';
  const t = ev.target instanceof Element ? ev.target.closest(sel) : null;
  if (!t || t === DRAG.el || (DRAG.kind === 'bot' && t.dataset.dev !== DRAG.dev)) return null;
  if (DRAG.kind === 'worker' && (t.closest('.bot-card') !== DRAG.card || t.dataset.tier !== DRAG.el.dataset.tier)) return null;
  const r = t.getBoundingClientRect();
  return {el: t, after: ev.clientY > r.top + r.height / 2};
}
function clearDrop() { document.querySelectorAll('.drop-before,.drop-after').forEach(e => e.classList.remove('drop-before', 'drop-after')); }
// 纯函数：cur = 画面上的顺序，把 dragged 挪到 target 前 / 后；画面上没有的旧条目 old 接在后面，不丢
function moveOrder(cur, dragged, target, after, old) {
  const out = cur.filter(x => x !== dragged), at = out.indexOf(target);
  if (at < 0 || !cur.includes(dragged)) return null;
  out.splice(at + (after ? 1 : 0), 0, dragged);
  return out.concat((old || []).filter(x => !out.includes(x)));
}
// 置顶段（#70）用「设备名\n频道」当键：不同设备可能有同名频道
const dragId = el => el.dataset.dkind === 'pin' ? pinKey(el.dataset.dev, el.dataset.bch) : el.dataset.dkind === 'bot' ? el.dataset.bch : el.dataset.gdev;
function dropOrder(kind, dev, dragged, target, after) {
  if (kind === 'pin') return moveOrder([...document.querySelectorAll('[data-dkind="pin"]')].map(dragId), dragged, target, after, PINNED.map(x => pinKey(x.dev, x.ch)));
  const sel = kind === 'bot' ? '.bot-card[data-dkind="bot"]' : '.dev-grp[data-dkind="grp"]';
  const att = kind === 'bot' ? 'bch' : 'gdev';
  const cur = [...document.querySelectorAll(sel)].filter(e => kind === 'grp' || e.dataset.dev === dev).map(e => e.dataset[att]);
  return moveOrder(cur, dragged, target, after, kind === 'bot' ? ORDER.bots[dev] : ORDER.devices);
}
function initDrag(tree) {
  tree.addEventListener('dragstart', ev => {
    const h = ev.target instanceof Element ? ev.target.closest('[draggable="true"]') : null;
    const el = h && h.closest('[data-dkind]');
    if (!el) return;
    const kind = el.dataset.dkind;
    const card = kind === 'worker' ? el.closest('.bot-card') : null;
    DRAG = {kind, el, card, dev: el.dataset.dev, id: card ? el.dataset.ch : dragId(el)};
    ev.dataTransfer.effectAllowed = 'move';
    try { ev.dataTransfer.setData('text/plain', DRAG.id); } catch (e) {}
    ev.stopPropagation();
    setTimeout(() => el.classList.add('dragging'), 0);
  });
  tree.addEventListener('dragover', ev => {
    const t = dragTarget(ev);
    clearDrop();
    if (!t) return;
    ev.preventDefault(); ev.dataTransfer.dropEffect = 'move';
    t.el.classList.add(t.after ? 'drop-after' : 'drop-before');
  });
  tree.addEventListener('drop', ev => {
    const t = dragTarget(ev);
    if (!t) return;
    ev.preventDefault();
    const kind = DRAG.kind, dev = DRAG.dev;
    if (kind === 'worker') {
      const {card, el, id} = DRAG, ch = card.dataset.bch, tier = el.dataset.tier;
      const cur = [...card.querySelectorAll(WORKER_DRAG_ROW)].filter(row => row.dataset.tier === tier).map(row => row.dataset.ch);
      const order = moveOrder(cur, id, t.el.dataset.ch, t.after, WORKER_ORDER[workerOrderKey(dev, ch, tier)]);
      if (order) saveWorkerOrder(dev, ch, tier, order.slice(0, 500));
      return;
    }
    const next = dropOrder(kind, dev, DRAG.id, dragId(t.el), t.after);
    if (!next) return;
    if (kind === 'pin') { PINNED = pinsFromKeys(next); return savePins(); }
    if (kind === 'bot') ORDER.bots[dev] = next; else ORDER.devices = next;
    saveOrder();
  });
  tree.addEventListener('dragend', () => {
    clearDrop(); document.querySelectorAll('.dragging').forEach(e => e.classList.remove('dragging'));
    DRAG = null;
    $('#list')._html = null; renderTree();            // 顺序变了（或拖动中有刷新）：重画一次
  });
}

function setFilter(f) { FILTER = !f || f === 'all' || FILTER === f ? null : f; store('mg_filter', FILTER); renderTree(); }
function setDevF(n) { DEVF = n || null; store(ukey('mg_devf'), DEVF); renderTree(); }
function setMashu(n) { MASHU = n; store(ukey('mg_mashu'), MASHU); select(n, MAIN, true); }

document.addEventListener('DOMContentLoaded', () => {
  initFoot();
  $('#list').addEventListener('toggle', ev => {
    const el = ev.target;
    if (!el.matches('.side-done')) return;
    if (el.open) OPEN_DONE.add(el.dataset.done); else OPEN_DONE.delete(el.dataset.done);
  }, true);
  $('#tree').addEventListener('click', ev => {
    $('#tree').classList.remove('kbd');
    const fb = ev.target.closest('[data-sfilter]');
    if (fb) return setFilter(fb.dataset.sfilter);
    const mb = ev.target.closest('[data-bmore]');
    if (mb) { ev.stopPropagation(); return openMore(mb); }
    if (ev.target.closest('[data-mashu-pick]')) return;               // 麻薯卡上的设备下拉：只换设备，不当成点卡片
    const ab = ev.target.closest('[data-addbot]');
    if (ab) {            // 「+ 添加 bot」：打开那台设备的麻薯网页，直接弹出添加框（新建 bot 只有用户本人在麻薯网页上做）
      ev.stopPropagation();
      const [dn, pid] = String(ab.dataset.addbot || '').split('|');
      const dv = DEVS.find(x => x.name === dn), pr = dv && (dv.projects || []).find(x => x.id === pid);
      if (!dv || !pr) return toast(ADD_BOT_TIP);
      if (dv.perm === 'read') return toast('这台设备是只读分享的，不能添加 bot');
      return select(dn, defBotOf(pr).channel, true, 'addbot');
    }
    if (ev.target.closest('[data-ws-sec]')) { WS_OPEN = !WS_OPEN; store(ukey('mg_ws_open'), WS_OPEN); return renderTree(); }
    if (ev.target.closest('[data-hid-sec]')) { HID_OPEN = !HID_OPEN; store(ukey('mg_hid_open'), HID_OPEN); return renderTree(); }
    const pj = ev.target.closest('[data-pj]');
    if (pj) { ev.stopPropagation(); const k = pj.dataset.pj; OPEN_PJ.has(k) ? OPEN_PJ.delete(k) : OPEN_PJ.add(k); saveSets(); renderTree(); return; }
    const gt = ev.target.closest('[data-gtoggle]');
    if (gt) { const k = gt.dataset.gtoggle; GRP_CLOSED.has(k) ? GRP_CLOSED.delete(k) : GRP_CLOSED.add(k); saveSets(); return renderTree(); }
    const it = ev.target.closest('[data-ch]');
    if (it) { const r = kbdRows().find(x => x.el === it); KCUR = r ? r.id : null; return select(it.dataset.dev, it.dataset.ch, true); }
    const w = ev.target.closest('[data-ws]');
    if (w) { const k = w.dataset.ws; WS_ITEMS.has(k) ? WS_ITEMS.delete(k) : WS_ITEMS.add(k); saveSets(); renderTree(); }
  });
  initDrag($('#tree'));
  $('#tree').addEventListener('change', ev => { const pk = ev.target.closest('[data-mashu-pick]'); if (pk) setMashu(pk.value); });
  $('#q').addEventListener('input', ev => { Q = ev.target.value; renderTree(); });
  $('#dsel').addEventListener('change', ev => setDevF(ev.target.value));
  $('#board').addEventListener('scroll', ev => fitBoard(ev.currentTarget), {passive: true});
  $('#list').addEventListener('scroll', ev => { $('#tree .gs-top').classList.toggle('sh', ev.currentTarget.scrollTop > 2); if (MORE) closeMore(); }, {passive: true});
  $('#botmenu').addEventListener('click', ev => { const b = ev.target.closest('[data-bact]'); if (b) doAct(b.dataset.bact, b.dataset.bdev, b.dataset.bch2); });
  document.addEventListener('click', ev => { if (MORE && !(ev.target instanceof Element && ev.target.closest('#botmenu, [data-bmore]'))) closeMore(); });
  window.addEventListener('resize', () => { if (MORE) closeMore(); fitDevTags(); renderShell(); });
  window.addEventListener('message', onFrameMessage);
  $('#menu').onclick = () => document.body.classList.toggle('drawer');
  $('#scrim').onclick = () => document.body.classList.remove('drawer');
  $('#newtab').onclick = () => { if (SEL) openNewTab(SEL.dev, SEL.ch); };
  $('#reload').onclick = () => { if (SEL) { reloadDevice(SEL.dev); select(SEL.dev, SEL.ch, true); } };
  document.addEventListener('click', onTopClick);
  document.addEventListener('keydown', ev => { if (ev.key === 'Escape') { closePops(); if (document.body.classList.contains('shell') && !MORE) document.body.classList.remove('drawer'); if (MORE) { const b = MORE; closeMore(); const el = document.querySelector(`#list [data-bmore][data-bdev="${CSS.escape(b.dev)}"][data-bch2="${CSS.escape(b.ch)}"]`); if (el) el.focus(); } return; } onTreeKey(ev); });
  window.addEventListener('blur', () => setTimeout(() => { if (document.activeElement && document.activeElement.tagName === 'IFRAME') closePops(); }, 0));
  document.addEventListener('visibilitychange', () => { if (!document.hidden) refresh(); });
  boot();
});

// 统一界面的使用埋点（#56）：只记「哪类操作发生了」，不带账号、搜索词、设备名，攒着每 30 秒或离开页面时发一次，发不出去就丢
document.addEventListener('DOMContentLoaded', () => {
  const q = [];
  const clean = t => String(t || '').replace(/[^A-Za-z0-9_:./-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60);
  const add = (type, name) => { name = clean(name); if (name && q.length < 100) q.push({ type, name }); };
  const flush = () => {
    if (!q.length) return;
    const events = q.splice(0, 20);
    try { fetch('/auth/ui-events', { method: 'POST', keepalive: true, headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ events }) }).catch(() => {}); } catch (e) {}
  };
  document.addEventListener('click', ev => {
    const el = ev.target instanceof Element ? ev.target.closest('[data-sfilter],[data-dfilter],[data-ch],[data-pj],[data-ws-sec],[data-addbot],header button,header a') : null;
    if (!el) return;
    const k = ['sfilter', 'dfilter', 'ch', 'pj', 'ws-sec', 'addbot'].find(x => el.hasAttribute('data-' + x));
    add('click', 'portal:' + (k ? (k === 'sfilter' ? k + '=' + clean(el.getAttribute('data-sfilter')) : k) : (el.id || el.tagName.toLowerCase())));
  }, true);
  window.addEventListener('error', ev => add('error', 'portal-js:' + String(ev.filename || '').split('/').pop().split('?')[0] + ':' + (ev.lineno || 0)));
  setInterval(flush, 30000);
  document.addEventListener('visibilitychange', () => { if (document.hidden) flush(); });
  window.addEventListener('pagehide', flush);
});
"""

APP_PAGE = f"""<!doctype html><html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1,viewport-fit=cover,interactive-widget=resizes-content">
<meta name="referrer" content="same-origin"><title>Mashu 工作台</title><style>{STYLE}{APP_STYLE}</style></head>
<body><header class="gw-top"><button class="sm menu" id="menu" title="麻薯、bots 与工作区">☰</button><b>麻薯远程</b><nav class="crumbs" id="cur" aria-label="当前位置"></nav>
<span class="sp"></span><span id="relcap"></span>
<button class="ib hide-sm" id="reload" title="刷新：重新进入当前设备（登录过期或页面卡住时用）" aria-label="刷新当前设备"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 12a9 9 0 1 1-2.64-6.36L21 8"/><path d="M21 3v5h-5"/></svg></button>
<button class="ib hide-sm" id="newtab" title="在新标签页打开当前设备" aria-label="新标签打开"><svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M14 4h6v6"/><path d="M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg></button>
<div class="acct"><button class="av-btn" id="acct" aria-haspopup="menu" aria-expanded="false" aria-controls="acctMenu" title="账号与更多"><span class="av-c" id="avc">·</span><svg width="12" height="12" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="m6 9 6 6 6-6"/></svg></button>
<div class="menu-pop" id="acctMenu" role="menu" hidden></div></div></header>
<div class="menu-pop gw-rel" id="relpop" role="dialog" aria-label="版本与发布" hidden></div>
<div class="menu-pop" id="shellmenu" role="menu" aria-label="设备与账号" hidden></div>
<div class="menu-pop bot-menu" id="botmenu" role="menu" aria-label="bot 操作" hidden></div>
<div class="shell"><nav id="tree" aria-label="麻薯、bots 与工作区"><div class="gs-top"><div class="side-tools">
<input id="q" type="search" placeholder="搜索 bot、#编号" title="搜索 bot、工作区、设备、worker 或 #编号" aria-label="搜索 bot、工作区、设备、worker 或编号" autocomplete="off">
<select id="dsel" class="dev-pick" aria-label="按设备筛选" title="只看某台设备的 bot 和工作区（置顶段不受影响）" hidden></select></div>
<div class="status-board" id="board" role="group" aria-label="worker 状态筛选"></div></div>
<div id="list"><div class="empty">加载中…</div></div>
<div class="gs-quota" id="quota" hidden>
<button type="button" class="gq-fold" data-qfold aria-controls="quota-panel" aria-expanded="false" title="在跑会话与 AI 额度详情">
<span class="gq-frames" data-cli="claude"></span>
<svg class="gq-ar" viewBox="0 0 12 12" aria-hidden="true"><path d="M3 4.5l3 3 3-3" fill="none" stroke="currentColor" stroke-width="1.6" stroke-linecap="round" stroke-linejoin="round"/></svg></button>
<section class="gq-panel" id="quota-panel" aria-label="在跑会话与 AI 额度详情" hidden>
<label class="gq-h" for="quota-device">AI 额度 · <select id="quota-device"></select></label><div id="quota-body"></div></section>
</div></nav><div id="scrim"></div><section id="stage"><div id="dock" hidden></div></section></div>
<div id="toast" hidden style="position:fixed;left:50%;bottom:24px;transform:translateX(-50%);background:#1f2328;color:#fff;
padding:10px 16px;border-radius:8px;font-size:14px;max-width:90vw;z-index:9"></div>
<script>{APP_SCRIPT}</script></body></html>"""
