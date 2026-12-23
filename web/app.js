'use strict';
const TOKEN = window.MASHU_TOKEN;
let AVATAR = '/static/device-avatar.png';
const MAIN = 'assistant';
const $ = (s) => document.querySelector(s);
const NOTES_EDITOR_SRC = document.currentScript?.dataset.notesEditor;
const MERMAID_SRC = document.currentScript?.dataset.mermaid;
const HLS_SRC = document.currentScript?.dataset.hls;
const PANE = new URLSearchParams(location.search).get('pane') === '1';      // 只有聊天的小窗口：嵌在工作台里，或单独弹出来
if (PANE) document.documentElement.classList.add('is-pane');

let messages = [];
let lastId = 0;
let messagesSynced = false;
let state = { films: [], cameras: [], inbox: [], stages: { used: 0, max: 0 }, desks: { used: 0, max: 0 }, stage_names: [] };
const reports = {};
let live = {};   // 频道 → 正在进行的回复（SSE live 推送）
let current = load('mashu.channel', MAIN);
let view = load('mashu.view', 'task');
if (['board', 'decisions', 'library', 'budget', 'mail'].includes(view)) view = 'chat';   // 这几页顶部不显示了：上次停在那里就回聊天
let seen = loadJSON('mashu.seen', {});
let collapsed = loadJSON('mashu.collapsed', { _cands: true });
let query = '';
let candidates = null;
let decisionFilter = '待追认';
let focusEl = null;
const expanded = new Set();   // 直接展开处理的卡片
const docsCache = {};

function load(k, d) { try { return localStorage.getItem(k) ?? d; } catch { return d; } }
function loadJSON(k, d) { try { return JSON.parse(localStorage.getItem(k)) || d; } catch { return d; } }
// 几个窗口共用一份存储：小窗口不改主页面的布局和当前会话；草稿和已读按会话合并，不互相盖掉
const PANE_KEEP = ['mashu.view', 'mashu.channel', 'mashu.layout.v1', 'mashu.wins', 'mashu.collapsed'];
function save(k, v) {
  if (PANE && PANE_KEEP.includes(k)) return;
  if (k === 'mashu.drafts') { const all = loadJSON(k, {}); if (v[current]) all[current] = v[current]; else delete all[current]; v = all; }
  if (k === 'mashu.seen') { const all = loadJSON(k, {}); for (const ch in v) all[ch] = Math.max(all[ch] || 0, v[ch]); v = all; }
  store(k, v);
}
function store(k, v) { try { localStorage.setItem(k, typeof v === 'string' ? v : JSON.stringify(v)); } catch { /* 隐私模式 */ } }

// ---------- 手机端：左侧会话抽屉（≤760px，#42） ----------
const MOBILE_MQ = window.matchMedia ? window.matchMedia('(max-width: 760px)') : { matches: false };
const isMobile = () => MOBILE_MQ.matches && document.body.dataset.chatDisplay !== 'landscape';
const isRotatedWorkspace = () => document.body.dataset.chatDisplay === 'landscape' && matchMedia('(orientation: portrait)').matches;
function openDrawer() {
  if (!isMobile()) return;
  $('#sideScroll').scrollTop = 0;
  document.body.classList.add('drawer-open');
  $('#mMenu').setAttribute('aria-expanded', 'true');
  $('.drawer-close').focus({ preventScroll: true });
}
function closeDrawer() {
  if (!document.body.classList.contains('drawer-open')) return;
  document.body.classList.remove('drawer-open');
  $('#mMenu').setAttribute('aria-expanded', 'false');
  if (isMobile() && $('#side').contains(document.activeElement)) $('#mMenu').focus({ preventScroll: true });
}
function toggleDrawer() { document.body.classList.contains('drawer-open') ? closeDrawer() : openDrawer(); }

// ---------- 术语 ----------
const GATE = { prod: '生产发布 / 受保护分支', irreversible: '不可逆操作', preview: '测试环境', 'release-plan': '发布计划', budget: '追加用量' };
function roleName(r) { return r || ''; }
function statusName(s) { return (s.status === 'closed' && s.status_label) || ST[SEQ_ST[s.status]] || s.status_label || ''; }

// ---------- api ----------
async function api(path, body, timeoutMs = 0) {
  // timeoutMs：GET 轮询用，服务卡住时按时放弃，下一轮再取；不让一个挂住的请求堵死后面所有刷新
  const ctl = timeoutMs ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), timeoutMs) : null;
  try {
    const res = await fetch(path, {
      method: body ? 'POST' : 'GET',
      cache: 'no-store',
      headers: { 'X-Mashu-Token': TOKEN, 'Content-Type': 'application/json' },
      body: body ? JSON.stringify(body) : undefined,
      signal: ctl ? ctl.signal : undefined,
    });
    if (res.ok) return await res.json();
    const data = await res.json().catch(() => ({}));
    throw Object.assign(new Error(data.error || res.statusText), { status: res.status });
  } catch (e) {
    if (e.name === 'AbortError') throw new Error(`请求超时（${Math.round(timeoutMs / 1000)} 秒）`);
    throw e;
  } finally { clearTimeout(timer); }
}

// ---------- 使用埋点（#56 自迭代覆盖面）：只记操作类型，不记输入框内容、聊天文字 ----------
// 记什么：面板切换（view）、按钮的动作名（click）、前端报错（error）、超过 2 秒的 /api/*（slow）、同一处短时间连点（repeat）、
// 搜索框到点开结果的秒数（search）。攒着，每 30 秒或页面隐藏时批量发到 /api/ui-events；发不出去就丢，不重试、不影响页面。
const uiTrack = (() => {
  const q = [];
  const SKIP_DATA = new Set(['go', 'focus', 'path', 'ref', 'text', 'cam', 'id', 'film', 'ch', 'doc', 'sess', 'label', 'dkey', 'reveal', 'copy', 'process-ref', 'kick-note', 'reject-input', 'reply-input']);
  let burst = { name: '', n: 0, t: 0, sent: false, ev: null }, searchAt = 0, lastInput = 0;
  const clean = (t) => String(t || '').replace(/[^A-Za-z0-9_:./-]+/g, '-').replace(/^-+|-+$/g, '').slice(0, 60);
  const page = () => { try { return clean(view).slice(0, 24).toLowerCase(); } catch { return ''; } };
  const remote = () => { try { return !!REMOTE; } catch { return false; } };
  function add(type, name, value = 0) {
    name = type === 'error' ? String(name || '').slice(0, 200) : clean(name);
    if (!name || q.length >= 200) return;
    q.push({ type, name, value: Math.round(value) || 0, page: page(), remote: remote() });
  }
  function flush() {
    if (!q.length || typeof TOKEN === 'undefined') return;
    const events = q.splice(0, 50);
    try {
      fetch('/api/ui-events', { method: 'POST', keepalive: true, headers: { 'X-Mashu-Token': TOKEN, 'Content-Type': 'application/json' },
        body: JSON.stringify({ events }) }).catch(() => {});
    } catch { /* 埋点不影响页面 */ }
  }
  function clickName(el) {
    if (el.id) return `id:${el.id}`;
    for (const a of el.attributes) {
      if (!a.name.startsWith('data-')) continue;
      const k = a.name.slice(5);
      if (k === 'go') return `go:${a.value === MAIN ? 'main' : a.value.includes('/') ? 'feature' : 'project'}`;
      return SKIP_DATA.has(k) || !/^[a-z][a-z0-9-]{0,23}$/.test(a.value) ? `data:${k}` : `data:${k}:${a.value}`;
    }
    const cls = [...el.classList].find((c) => /^[a-z][a-z0-9-]{0,30}$/.test(c));
    return cls ? `${el.tagName.toLowerCase()}.${cls}` : el.tagName.toLowerCase();
  }
  document.addEventListener('click', (ev) => {
    const el = ev.target instanceof Element ? ev.target.closest('button, a, [role="button"], summary, [data-go], [data-ch], [data-cam]') : null;
    if (!el) return;
    const name = clickName(el);
    const now = Date.now();
    if (burst.name === name && now - burst.t < 2000) {
      burst.n += 1; burst.t = now;
      if (burst.n === 3 && !burst.sent) { burst.sent = true; add('repeat', name, 3); burst.ev = q[q.length - 1]; }
      else if (burst.ev) burst.ev.value = burst.n;
    } else burst = { name, n: 1, t: now, sent: false, ev: null };
    add('click', name);
    if (searchAt && el.closest('#sideScroll') && el.closest('[data-go]')) { add('search', 'sidebar', (now - searchAt) / 1000); searchAt = 0; }
  }, true);
  document.addEventListener('input', (ev) => {
    if (ev.target && ev.target.id === 'search') {                     // 只记「开始找」的时刻，不记输入了什么
      const now = Date.now();
      if (!searchAt || now - lastInput > 60000) searchAt = now;
      lastInput = now;
    }
  }, true);
  window.addEventListener('error', (ev) => {
    const file = String(ev.filename || '').split('/').pop().split('?')[0];
    add('error', `${ev.message || 'error'} @ ${file}:${ev.lineno || 0}`, 1);
  });
  window.addEventListener('unhandledrejection', (ev) => add('error', `unhandledrejection: ${(ev.reason && ev.reason.message) || ev.reason || ''}`, 1));
  const rawFetch = window.fetch.bind(window);
  window.fetch = (input, init) => {
    const t0 = performance.now();
    const p = rawFetch(input, init);
    try {
      const u = new URL(typeof input === 'string' ? input : input.url, location.href);
      if (u.pathname.startsWith('/api/') && !['/api/ui-events', '/api/events'].includes(u.pathname)) {
        p.then(() => { const ms = performance.now() - t0; if (ms >= 2000) add('slow', u.pathname, ms); }, () => {});
      }
    } catch { /* 地址解析失败就不记 */ }
    return p;
  };
  setInterval(flush, 30000);
  document.addEventListener('visibilitychange', () => { if (document.hidden) flush(); });
  window.addEventListener('pagehide', flush);
  return (type, name, value) => add(type, name, value);
})();

function toast(text, action = null, label = '去处理') {
  let el = $('.toast');
  if (!el) { el = document.createElement('div'); el.className = 'toast'; document.body.appendChild(el); }
  el.innerHTML = `<span>${esc(text)}</span>${action ? `<button>${esc(label)}</button>` : ''}`;
  el.classList.toggle('action', !!action);
  if (action) el.querySelector('button').onclick = () => { el.classList.remove('show'); action(); };
  el.classList.add('show');
  clearTimeout(el._t); el._t = setTimeout(() => el.classList.remove('show'), action ? 6000 : 2800);
}

// ---------- 图标：统一的线条 SVG（Lucide 风格，1.75 描边，currentColor），界面里不用表情 ----------
const ICONS = {
  folder: '<path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
  chat: '<path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z"/>',
  mail: '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
  board: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18M15 3v18"/>',
  monitor: '<rect x="2" y="3" width="20" height="14" rx="2"/><path d="M8 21h8M12 17v4"/>',
  fullscreen: '<path d="M9 3H3v6m12-6h6v6m0 6v6h-6m-6 0H3v-6"/>',
  landscape: '<rect x="2" y="6" width="20" height="12" rx="2"/><path d="M18 11v2"/>',
  notebook: '<path d="M2 6h4M2 10h4M2 14h4M2 18h4"/><rect x="4" y="2" width="16" height="20" rx="2"/><path d="M16 2v20"/>',
  library: '<path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/>',
  wallet: '<path d="M19 7V4a1 1 0 0 0-1-1H5a2 2 0 0 0 0 4h15a1 1 0 0 1 1 1v4h-3a2 2 0 0 0 0 4h3a1 1 0 0 0 1-1v-2a1 1 0 0 0-1-1"/><path d="M3 5v14a2 2 0 0 0 2 2h15a1 1 0 0 0 1-1v-4"/>',
  refresh: '<path d="M3 12a9 9 0 0 1 9-9 9.75 9.75 0 0 1 6.74 2.74L21 8"/><path d="M21 3v5h-5"/><path d="M21 12a9 9 0 0 1-9 9 9.75 9.75 0 0 1-6.74-2.74L3 16"/><path d="M8 16H3v5"/>',
  contrast: '<circle cx="12" cy="12" r="9"/><path d="M12 3a9 9 0 0 1 0 18z" fill="currentColor"/>',
  sun: '<circle cx="12" cy="12" r="4"/><path d="M12 2v2M12 20v2M4.93 4.93l1.41 1.41M17.66 17.66l1.41 1.41M2 12h2M20 12h2M6.34 17.66l-1.41 1.41M19.07 4.93l-1.41 1.41"/>',
  moon: '<path d="M12 3a6 6 0 0 0 9 9 9 9 0 1 1-9-9z"/>',
  plus: '<path d="M12 5v14M5 12h14"/>',
  x: '<path d="M18 6 6 18M6 6l12 12"/>',
  check: '<path d="M20 6 9 17l-5-5"/>',
  'chev-r': '<path d="m9 18 6-6-6-6"/>',
  'chev-l': '<path d="m15 18-6-6 6-6"/>',
  'chev-d': '<path d="m6 9 6 6 6-6"/>',
  'arrow-r': '<path d="M5 12h14M12 5l7 7-7 7"/>',
  'arrow-ur': '<path d="M7 17 17 7M7 7h10v10"/>',
  'arrow-d': '<path d="M12 5v14M19 12l-7 7-7-7"/>',
  swap: '<path d="M8 3 4 7l4 4"/><path d="M4 7h16"/><path d="m16 21 4-4-4-4"/><path d="M20 17H4"/>',
  sparkle: '<path d="M12 3l1.9 5.8L20 10.5l-6.1 1.7L12 18l-1.9-5.8L4 10.5l6.1-1.7z"/>',
  bell: '<path d="M6 8a6 6 0 0 1 12 0c0 7 3 9 3 9H3s3-2 3-9"/><path d="M10.3 21a1.94 1.94 0 0 0 3.4 0"/>',
  panel: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M15 3v18"/>',
  clip: '<path d="m21.44 11.05-9.19 9.19a6 6 0 0 1-8.49-8.49l8.57-8.57A4 4 0 1 1 18 8.84l-8.59 8.57a2 2 0 0 1-2.83-2.83l8.49-8.48"/>',
  image: '<rect x="3" y="3" width="18" height="18" rx="2"/><circle cx="9" cy="9" r="2"/><path d="m21 15-3.09-3.09a2 2 0 0 0-2.82 0L6 21"/>',
  file: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v4a2 2 0 0 0 2 2h4"/>',
  doc: '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v4a2 2 0 0 0 2 2h4M16 13H8M16 17H8M10 9H8"/>',
  undo: '<path d="M9 14 4 9l5-5"/><path d="M4 9h10.5a5.5 5.5 0 0 1 0 11H11"/>',
  archive: '<rect x="2" y="3" width="20" height="5" rx="1"/><path d="M4 8v11a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8M10 12h4"/>',
  film: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M7 3v18M17 3v18M3 7.5h4M3 12h18M3 16.5h4M17 7.5h4M17 16.5h4"/>',
  gear: '<path d="M12.22 2h-.44a2 2 0 0 0-2 2v.18a2 2 0 0 1-1 1.73l-.43.25a2 2 0 0 1-2 0l-.15-.08a2 2 0 0 0-2.73.73l-.22.38a2 2 0 0 0 .73 2.73l.15.1a2 2 0 0 1 1 1.72v.51a2 2 0 0 1-1 1.74l-.15.09a2 2 0 0 0-.73 2.73l.22.38a2 2 0 0 0 2.73.73l.15-.08a2 2 0 0 1 2 0l.43.25a2 2 0 0 1 1 1.73V20a2 2 0 0 0 2 2h.44a2 2 0 0 0 2-2v-.18a2 2 0 0 1 1-1.73l.43-.25a2 2 0 0 1 2 0l.15.08a2 2 0 0 0 2.73-.73l.22-.39a2 2 0 0 0-.73-2.73l-.15-.08a2 2 0 0 1-1-1.74v-.5a2 2 0 0 1 1-1.74l.15-.09a2 2 0 0 0 .73-2.73l-.22-.38a2 2 0 0 0-2.73-.73l-.15.08a2 2 0 0 1-2 0l-.43-.25a2 2 0 0 1-1-1.73V4a2 2 0 0 0-2-2z"/><circle cx="12" cy="12" r="3"/>',
  pen: '<path d="M12 20h9"/><path d="M16.38 3.62a1 1 0 0 1 3 3L7.37 18.64a2 2 0 0 1-.86.5l-2.87.84a.5.5 0 0 1-.62-.62l.84-2.87a2 2 0 0 1 .5-.86z"/>',
  hand: '<path d="M18 11V6a2 2 0 0 0-4 0v5M14 10V4a2 2 0 0 0-4 0v6M10 10.5V6a2 2 0 0 0-4 0v8"/><path d="M18 8a2 2 0 1 1 4 0v6a8 8 0 0 1-8 8h-2c-2.8 0-4.5-.86-5.99-2.34l-3.6-3.6a2 2 0 0 1 2.83-2.82L7 15"/>',
  ask: '<path d="M7.9 20A9 9 0 1 0 4 16.1L2 22z"/><path d="M9.09 9a3 3 0 0 1 5.83 1c0 2-3 3-3 3M12 17h.01"/>',
  star: '<path d="M12 2l3.09 6.26L22 9.27l-5 4.87 1.18 6.88L12 17.77l-6.18 3.25L7 14.14 2 9.27l6.91-1.01z"/>',
  alert: '<path d="m21.73 18-8-14a2 2 0 0 0-3.48 0l-8 14A2 2 0 0 0 4 21h16a2 2 0 0 0 1.73-3"/><path d="M12 9v4M12 17h.01"/>',
  clipboard: '<rect x="8" y="2" width="8" height="4" rx="1"/><path d="M16 4h2a2 2 0 0 1 2 2v14a2 2 0 0 1-2 2H6a2 2 0 0 1-2-2V6a2 2 0 0 1 2-2h2M12 11h4M12 16h4M8 11h.01M8 16h.01"/>',
  clock: '<circle cx="12" cy="12" r="9"/><path d="M12 7v5l3 2"/>',
  inbox: '<path d="M22 12h-6l-2 3h-4l-2-3H2"/><path d="M5.45 5.11 2 12v6a2 2 0 0 0 2 2h16a2 2 0 0 0 2-2v-6l-3.45-6.89A2 2 0 0 0 16.76 4H7.24a2 2 0 0 0-1.79 1.11z"/>',
  flag: '<path d="M4 15s1-1 4-1 5 2 8 2 4-1 4-1V3s-1 1-4 1-5-2-8-2-4 1-4 1zM4 22v-7"/>',
  'check-c': '<circle cx="12" cy="12" r="9"/><path d="m9 12 2 2 4-4"/>',
  'x-c': '<circle cx="12" cy="12" r="9"/><path d="m15 9-6 6M9 9l6 6"/>',
  brain: '<path d="M12 5a3 3 0 1 0-5.997.125 4 4 0 0 0-2.526 5.77 4 4 0 0 0 .556 6.588A4 4 0 1 0 12 18Z"/><path d="M12 5a3 3 0 1 1 5.997.125 4 4 0 0 1 2.526 5.77 4 4 0 0 1-.556 6.588A4 4 0 1 1 12 18Z"/><path d="M12 5v13"/>',
  edit: '<path d="M11 4H4a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h14a2 2 0 0 0 2-2v-7"/><path d="M18.5 2.5a2.12 2.12 0 0 1 3 3L12 15l-4 1 1-4z"/>',
  play: '<path d="M6 4l14 8-14 8z"/>',
  stop: '<rect x="6" y="6" width="12" height="12" rx="2"/>',
  restart: '<path d="M3 12a9 9 0 1 0 9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/><path d="M3 3v5h5"/>',
  book: '<path d="M2 3h6a4 4 0 0 1 4 4v14a3 3 0 0 0-3-3H2zM22 3h-6a4 4 0 0 0-4 4v14a3 3 0 0 1 3-3h7z"/>',
  ruler: '<path d="M21.3 15.3a2.4 2.4 0 0 1 0 3.4l-2.6 2.6a2.4 2.4 0 0 1-3.4 0L2.7 8.7a2.41 2.41 0 0 1 0-3.4l2.6-2.6a2.41 2.41 0 0 1 3.4 0z"/><path d="m14.5 12.5 2-2M11.5 9.5l2-2M8.5 6.5l2-2M17.5 15.5l2-2"/>',
  flask: '<path d="M10 2v7.53a2 2 0 0 1-.21.9L4.72 20.55A1 1 0 0 0 5.62 22h12.76a1 1 0 0 0 .9-1.45l-5.07-10.12a2 2 0 0 1-.21-.9V2M8.5 2h7M7 16h10"/>',
  flame: '<path d="M8.5 14.5A2.5 2.5 0 0 0 11 12c0-1.38-.5-2-1-3-1.07-2.14-.22-4.05 2-6 .5 2.5 2 4.9 4 6.5 2 1.6 3 3.5 3 5.5a7 7 0 1 1-14 0c0-1.15.43-2.29 1-3a2.5 2.5 0 0 0 2.5 2.5z"/>',
  ban: '<circle cx="12" cy="12" r="9"/><path d="m5.7 5.7 12.6 12.6"/>',
  dot: '<circle cx="12" cy="12" r="4" fill="currentColor" stroke="none"/>',
  circle: '<circle cx="12" cy="12" r="8"/>',
  search: '<circle cx="11" cy="11" r="7"/><path d="m21 21-4.3-4.3"/>',
  terminal: '<path d="m4 17 6-6-6-6M12 19h8"/>',
  news: '<path d="M4 22h16a2 2 0 0 0 2-2V4a2 2 0 0 0-2-2H8a2 2 0 0 0-2 2v16a2 2 0 0 1-2 2Zm0 0a2 2 0 0 1-2-2v-9c0-1.1.9-2 2-2h2M18 14h-8M15 18h-5M10 6h8v4h-8z"/>',
  wrench: '<path d="M14.7 6.3a1 1 0 0 0 0 1.4l1.6 1.6a1 1 0 0 0 1.4 0l3.77-3.77a6 6 0 0 1-7.94 7.94l-6.91 6.91a2.12 2.12 0 0 1-3-3l6.91-6.91a6 6 0 0 1 7.94-7.94l-3.76 3.76z"/>',
  send: '<path d="M14.54 21.69a.5.5 0 0 0 .94-.03l6.5-19a.5.5 0 0 0-.64-.64l-19 6.5a.5.5 0 0 0-.03.94l7.93 3.18a2 2 0 0 1 1.11 1.11z"/><path d="m21.85 2.15-10.94 10.94"/>',
  copy: '<rect x="8" y="8" width="14" height="14" rx="2"/><path d="M4 16c-1.1 0-2-.9-2-2V4c0-1.1.9-2 2-2h10c1.1 0 2 .9 2 2"/>',
  hash: '<path d="M4 9h16M4 15h16M10 3 8 21M16 3l-2 18"/>',
  loader: '<path d="M21 12a9 9 0 1 1-6.22-8.56"/>',
  user: '<circle cx="12" cy="8" r="4"/><path d="M4 21a8 8 0 0 1 16 0"/>',
  pause: '<rect x="6" y="4" width="4" height="16" rx="1"/><rect x="14" y="4" width="4" height="16" rx="1"/>',
  upload: '<path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4M17 8l-5-5-5 5M12 3v12"/>',
  notes: '<path d="M14 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V8z"/><path d="M14 2v6h6M16 13H8M16 17H8M10 9H8"/>',
  'file-plus': '<path d="M15 2H6a2 2 0 0 0-2 2v16a2 2 0 0 0 2 2h12a2 2 0 0 0 2-2V7z"/><path d="M14 2v4a2 2 0 0 0 2 2h4M9 15h6M12 12v6"/>',
  'folder-plus': '<path d="M12 10v6M9 13h6"/><path d="M20 20a2 2 0 0 0 2-2V8a2 2 0 0 0-2-2h-7.9a2 2 0 0 1-1.69-.9L9.6 3.9A2 2 0 0 0 7.93 3H4a2 2 0 0 0-2 2v13a2 2 0 0 0 2 2Z"/>',
  'folder-open': '<path d="m6 14 1.5-2.9A2 2 0 0 1 9.24 10H20a2 2 0 0 1 1.94 2.5l-1.54 6a2 2 0 0 1-1.95 1.5H4a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h3.9a2 2 0 0 1 1.69.9l.81 1.2a2 2 0 0 0 1.67.9H18a2 2 0 0 1 2 2v2"/>',
  trash: '<path d="M3 6h18M19 6v14a2 2 0 0 1-2 2H7a2 2 0 0 1-2-2V6M8 6V4a2 2 0 0 1 2-2h4a2 2 0 0 1 2 2v2"/>',
  eye: '<path d="M2 12s3-7 10-7 10 7 10 7-3 7-10 7-10-7-10-7Z"/><circle cx="12" cy="12" r="3"/>',
  columns: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M12 3v18"/>',
  'panel-left': '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M9 3v18"/>',
  'panel-bottom': '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M3 15h18"/>',
  layout: '<rect x="3" y="3" width="18" height="18" rx="2"/><path d="M14 3v18M3 15h11"/>',
  grip: '<circle cx="9" cy="6" r="1.15" fill="currentColor" stroke="none"/><circle cx="15" cy="6" r="1.15" fill="currentColor" stroke="none"/><circle cx="9" cy="12" r="1.15" fill="currentColor" stroke="none"/><circle cx="15" cy="12" r="1.15" fill="currentColor" stroke="none"/><circle cx="9" cy="18" r="1.15" fill="currentColor" stroke="none"/><circle cx="15" cy="18" r="1.15" fill="currentColor" stroke="none"/>',
  undock: '<path d="M15 3h6v6"/><path d="M10 14 21 3"/><path d="M18 13v6a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2V8a2 2 0 0 1 2-2h6"/>',
};
function icon(name, size = 16, cls = '') {
  return `<svg class="ic${cls ? ' ' + cls : ''}" width="${size}" height="${size}" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.75" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${ICONS[name] || ICONS.circle}</svg>`;
}

// ---------- 渲染工具 ----------
function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}
// 聊天里的图片 / 文件：消息里带本机绝对路径（`![说明](/abs/x.png)`、`📎 [名](/abs/x.pdf)`、`[名](file:///abs/x.md#L10-L20)`），经 /api/blob 显示
const IMG_RX = /\.(png|jpe?g|gif|webp|svg|bmp)$/i;
function blobUrl(p) {
  if (/^\/api\//.test(p)) return `${p}${p.includes('?') ? '&' : '?'}token=${encodeURIComponent(TOKEN)}`;      // 接口给的附件地址，不带令牌
  return /^https?:/i.test(p) ? p : `/api/blob?token=${encodeURIComponent(TOKEN)}&path=${encodeURIComponent(p)}`;
}
// 经远程网关（设备子域名）访问时没有「本机访达」：打开文件 = 在浏览器里打开 / 下载，数据经网关传输（#39）
const REMOTE = typeof location !== 'undefined' && !/^(127\.0\.0\.1|localhost|\[::1\])$/.test(location.hostname);
// 经网关远程访问时（首页由服务端按网关头填 meta）：左上角资料卡和标签页标题显示这台设备的麻薯名字；本机仍是「麻薯」
let MASHU_NAME = (() => {
  const m = (n) => (typeof document === 'undefined' ? '' : document.querySelector(`meta[name="${n}"]`)?.content || '');
  return m('mashu-remote') === '1' && m('mashu-device').trim() ? m('mashu-device').trim() : '';
})();
// 被网关统一界面 /app 嵌入（#47）：网关进入页（/__gw/enter?…&embed=1 且确在框架里）把主站 origin 记进本标签页的 sessionStorage。
// 内嵌时隐藏自己的侧栏（网关左侧已有跨设备侧栏），切会话时只向这个 origin 发 {type:'mashu:nav', ch}；新标签直接打开照常显示侧栏。
const GW_EMBED = (() => {
  try {
    if (typeof window === 'undefined' || window.top === window.self || (typeof PANE !== 'undefined' && PANE)) return '';      // 工作台里的小窗口归主页面管，不直接跟网关说话
    const v = JSON.parse(sessionStorage.getItem('mashu.gwEmbed') || 'null');
    return v && typeof v.origin === 'string' && /^https?:\/\/[^/?#\s]+$/.test(v.origin) ? v.origin : '';
  } catch (e) { return ''; }
})();
// 新网关（进入页写了 shell）让本页显示完整的工作台：侧栏、标签、窗口都是自己的，只在侧栏最上面空出一行给网关画「设备 + 账号」。
// shell:2 是打开别人分享的设备，网关留着自己的顶栏，不用空那一行。老网关不写 shell，照旧隐藏侧栏；老版本的设备页不认 shell，网关等不到 mashu:dock 就退回自己的列表。
const GW_INFO = (() => { try { return GW_EMBED ? JSON.parse(sessionStorage.getItem('mashu.gwEmbed')) : {}; } catch (e) { return {}; } })();
const GW_SHELL = GW_INFO.shell === 1 || GW_INFO.shell === 2;
if (GW_EMBED) document.documentElement.classList.add(GW_SHELL ? 'gw-shell' : 'embedded');
if (GW_INFO.shell === 1) document.documentElement.classList.add('gw-slot');
if (GW_SHELL) MASHU_NAME = '';      // 设备名已经写在网关那一行，这里和本机打开一样叫麻薯
if (GW_SHELL && GW_INFO.soft === 1) {      // 网关只是打开这台设备，没有指定去哪：回到这台设备上次的样子；之后刷新照常认地址
  try { sessionStorage.setItem('mashu.gwEmbed', JSON.stringify({ ...GW_INFO, soft: 0 })); } catch (e) { /* 隐私模式 */ }
  history.replaceState(null, '', location.pathname + location.search);
}
let gwNavSent = '';
function gwNavNotify() {
  if (!GW_EMBED || typeof current !== 'string' || current === gwNavSent) return;
  gwNavSent = current;
  try { window.parent.postMessage({ type: 'mashu:nav', ch: current }, GW_EMBED); } catch (e) { /* 外壳已离开 */ }
}
// 网关头部减重（#71）：内嵌时自己的顶栏（页签 / 发布状态 / 重启 / 终端 / ⌘K / 布局）整条隐藏，由网关顶栏承接。
// 同一条 postMessage 通道：这边把「页签、发布摘要、终端命令、布局是否分屏」发给网关（mashu:head，内容不变不重发），
// 网关点菜单回 {type:'mashu:cmd', cmd}；只认父窗口且 origin 是记下的主站，命令走白名单。
let gwHeadSent = '';
function gwHeadNotify(force) {
  if (!GW_EMBED) return;
  const views = [...new Set(allSlots(layout).flatMap((x) => slotTabs(layout, x)))].filter((v) => VIEW_META[v] || wins[v])
    .map((v) => ({ v, label: viewMeta(v).label, on: isViewVisible(v),
      n: v === 'chat' ? (state.inbox || []).length : v === 'selfiter' ? Number(state.self_iterate_pending || 0) : 0 }));
  const head = { views, previewTabs: true, workbench: true, rel: releaseSummary(), tmux: `tmux attach -t ${state.tmux || 'mashu-studio'}`, split: !!(layout.right.length || layout.bottom.length) };
  const key = JSON.stringify(head);
  if (!force && key === gwHeadSent) return;
  gwHeadSent = key;
  try { window.parent.postMessage({ type: 'mashu:head', head }, GW_EMBED); } catch (e) { /* 外壳已离开 */ }
}
function gwCmd(ev) {
  const m = ev && ev.data;
  if (!GW_EMBED || ev.origin !== GW_EMBED || ev.source !== window.parent || !m || m.type !== 'mashu:cmd') return;
  if (m.cmd === 'view' && typeof m.v === 'string' && Object.hasOwn(VIEW_META, m.v)) return setView(m.v);
  if (m.cmd === 'previewOpen' && Number.isSafeInteger(m.v) && m.v > 0) return openPreviewTab(m.v);
  if (m.cmd === 'workbenchReady') { workbenchGateway = m.v === true; return; }
  if (m.cmd === 'workbenchResult' && workbenchPreview?.id === m.v?.id) return workbenchPreview.resolve(m.v);
  if (m.cmd === 'previewClose' && previewTab && previewTab.seq === m.v) return removePreviewTab();
  if (m.cmd === 'previewExpand' && previewTab && previewTab.seq === m.v) return undockView('preview', true);
  if (m.cmd === 'channel' && typeof m.v?.ch === 'string' && m.v.ch && m.v.ch.length <= 400 &&
      (m.v.focus === null || m.v.focus === 'addbot')) return go(m.v.ch, m.v.focus);
  if (m.cmd === 'palette') return openPalette();
  if (m.cmd === 'layout') return openLayoutPop();
  if (m.cmd === 'restart') return restartServer({ same: true });
  if (m.cmd === 'head') return gwHeadNotify(true);
  if (m.cmd === 'dock') return gwDockNotify(true);
  if (m.cmd === 'drawerClose') return closeDrawer();
}
if (GW_EMBED) window.addEventListener('message', gwCmd);
// 只报空出来那一行在哪、看不看得见、深浅色；设备名和账号由网关自己画，本页拿不到
let gwDockSent = '';
function gwDockNotify(force) {
  if (!GW_SHELL) return;
  const el = $('#gwDock'), r = el.getBoundingClientRect(), side = $('#side').getBoundingClientRect();
  const whole = r.width > 0 && r.height > 0 && r.left >= 0 && side.right >= r.right - 1;
  const seen = whole && [.1, .5, .9].every((k) => el.contains(document.elementFromPoint(r.left + r.width * k, r.top + r.height / 2)));      // 被弹窗、遮罩盖住时也算看不见
  const m = { type: 'mashu:dock', box: seen ? [r.left, r.top, r.width, r.height].map(Math.round) : null, theme: document.documentElement.dataset.theme === 'dark' ? 'dark' : 'light' };
  const key = JSON.stringify(m);
  if (!force && key === gwDockSent) return;
  gwDockSent = key;
  try { window.parent.postMessage(m, GW_EMBED); } catch (e) { /* 外壳已离开 */ }
}
function gwDockWatch() {
  const near = () => requestAnimationFrame(() => gwDockNotify());
  const size = new ResizeObserver(near); size.observe($('#side')); size.observe($('#gwDock'));
  const seen = new MutationObserver(near);
  seen.observe(document.body, { attributes: true, childList: true });
  seen.observe(document.documentElement, { attributes: true, attributeFilter: ['data-theme', 'class'] });
  for (const el of [$('#modal'), $('#palette')]) if (el) seen.observe(el, { attributes: true, attributeFilter: ['hidden'] });
  $('#side').addEventListener('transitionend', near);
  window.addEventListener('resize', near);
  // 停靠栏有滑入动画，动到一半报的位置不作数；动完再核对一次试玩画面的位置
  for (const k of ['transitionend', 'animationend']) document.addEventListener(k, () => syncPreviewTab(), true);
  setInterval(() => { if (!document.hidden) { gwDockNotify(); syncPreviewTab(); } }, 800);
  gwDockNotify(true);
}
let GW_ME;          // 经远程网关访问时的当前网关账号（/__gw/me，由网关回答；本机访问为 undefined）
let gwMeRequest;
function loadGwMe() {
  if (!REMOTE || GW_ME !== undefined) return gwMeRequest;
  GW_ME = null;
  const ctl = new AbortController();
  const timer = setTimeout(() => ctl.abort(), 4000);
  gwMeRequest = fetch('/__gw/me', { credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal: ctl.signal })
    .then((res) => res.ok ? res.json() : null).then((j) => {
      if (j && j.username) { GW_ME = j; renderSide(); }
    }).catch(() => {}).finally(() => clearTimeout(timer));
  return gwMeRequest;
}
const GW_ROLE = { admin: '管理员', member: '开发者', guest: '访客' };
const REVEAL_LABEL = REMOTE ? '下载 / 打开' : '在访达中显示';
function revealFile(p) {
  if (!REMOTE) return api('/api/reveal', { path: p }).catch((e) => toast(e.message));
  if (/\/$/.test(p)) return toast('远程访问不能打开整个文件夹，请点开里面的具体文件');
  window.open(blobUrl(p), '_blank', 'noopener');
}
function unesc(s) { return String(s).replace(/&lt;/g, '<').replace(/&gt;/g, '>').replace(/&quot;/g, '"').replace(/&#39;/g, "'").replace(/&amp;/g, '&'); }
function baseName(p) { return String(p).replace(/\/+$/, '').split('/').pop(); }
function fileIcon(name) {
  const k = IMG_RX.test(name) ? 'image'
    : /\.(md|markdown|pdf|txt)$/i.test(name) ? 'doc'
    : /\.(zip|tar|gz|tgz|7z|rar)$/i.test(name) ? 'archive'
    : /\.(mp4|mov|webm|mkv)$/i.test(name) ? 'film'
    : /\.(js|ts|tsx|jsx|mjs|cjs|py|json|css|scss|html|xml|yaml|yml|toml|sh|bash|zsh|go|rs|java|kt|swift|dart|c|cc|cpp|h|hpp|sql)$/i.test(name) ? 'file'
    : 'clip';
  return icon(k, 13);
}
function imgHtml(p, alt) {
  return `<a class="img-wrap" data-img="${esc(p)}" data-name="${esc(alt || baseName(p))}" title="${esc(p)}"><img class="md-img" loading="lazy" src="${esc(blobUrl(p))}" alt="${esc(alt || baseName(p))}"></a>`;
}
function resolveRelPath(baseDir, rel) {
  const abs = String(baseDir || '').startsWith('/');
  const segs = String(baseDir || '').split('/').filter(Boolean);
  for (const part of String(rel || '').split('/')) {
    if (!part || part === '.') continue;
    if (part === '..') segs.pop();
    else segs.push(part);
  }
  return (abs ? '/' : '') + segs.join('/');
}
function parseLocalTarget(raw) {
  let s = String(raw || '').trim();
  if (s.startsWith('<') && s.endsWith('>')) s = s.slice(1, -1).trim();
  let isFileUrl = false;
  if (/^file:\/\//i.test(s)) {
    isFileUrl = true;
    s = s.replace(/^file:\/\/(?:localhost)?/i, '');
  }
  let hash = '';
  const hi = s.lastIndexOf('#');
  if (hi > 0) {
    const before = s.slice(0, hi);
    const after = s.slice(hi);
    const isLineHash = /^#L\d+(?:-L?\d+)?$/i.test(after);
    const lastSeg = before.split('/').pop() || '';
    const hasExtBefore = /\.[a-z0-9]{1,10}$/i.test(lastSeg);
    const hasDelimAfter = /[/)）]/.test(after);
    const looksLikeExtAfter = /\.[a-z][a-z0-9]{0,7}$/i.test(after);
    if (isLineHash || (!hasDelimAfter && (hasExtBefore || (isFileUrl && !looksLikeExtAfter)))) {
      hash = after;
      s = before;
    }
  }
  if (isFileUrl) {
    try { s = decodeURIComponent(s); } catch { /* 非法转义时保留原样 */ }
  }
  if (!/^(\/|~\/)/.test(s)) return null;
  return { path: s, hash };
}
function mdLinkTarget(rawSpec) {
  let s = String(rawSpec || '').trim();
  let title = '';
  if (s.startsWith('<')) {
    const end = s.indexOf('>');
    if (end > 0) {
      const url = s.slice(1, end).trim();
      const rest = s.slice(end + 1).trim();
      const tm = rest.match(/^(?:"([^"]*)"|'([^']*)')$/);
      if (tm) title = tm[1] ?? tm[2] ?? '';
      else if (rest) return null;
      return { url, title };
    }
  }
  const tm = s.match(/^(\S+)\s+(?:"([^"]*)"|'([^']*)')$/);
  if (tm) return { url: tm[1], title: tm[2] ?? tm[3] ?? '' };
  if (/^file:\/\//i.test(s)) return { url: s, title: '' };
  if (/\s/.test(s)) return null;
  return { url: s, title: '' };
}
function fileChip(p, name, opts = {}) {
  const label = opts.labelHtml || esc(name || baseName(p) || p);
  const full = p + (opts.hash || '');
  if (/\/$/.test(name || '') || (p.length > 1 && /\/$/.test(p))) {
    return `<span class="md-file" data-reveal="${esc(p)}" title="在访达中打开：${esc(full)}"><span class="md-file-ic">${icon('folder', 13)}</span><span class="md-file-t">${label}</span></span>`;   // 拖进来的文件夹或目录链接
  }
  if (IMG_RX.test(p)) return imgHtml(p, name);
  const tip = `${/\.(md|markdown)$/i.test(p) ? '点击在网页里查看' : REMOTE ? '点击在浏览器打开 / 下载' : '点击在访达中显示'}${REMOTE ? '' : '，⌘ 点击在浏览器打开'}：${full}`;
  return `<a class="md-file" data-reveal="${esc(p)}" href="${esc(blobUrl(p))}" target="_blank" rel="noopener" title="${esc(opts.title ? `${opts.title} · ${tip}` : tip)}"><span class="md-file-ic">${fileIcon(p)}</span><span class="md-file-t">${label}</span></a>`;
}
// 正文里没写成 markdown 的图片路径（“截图在 /tmp/x.png”）也在气泡下面直接显示
function bareImages(text) {
  const linked = new Set();
  for (const m of String(text).matchAll(/\]\(([^)\n]+)\)/g)) {
    linked.add(m[1]);
    const spec = mdLinkTarget(m[1]);
    const loc = spec && parseLocalTarget(spec.url);
    if (loc) linked.add(loc.path);
  }
  const out = [];
  for (const m of String(text).matchAll(/(?:^|[\s`'"(（：:，,])((?:~\/|\/(?!\/))[^\s`'"()（）<>，。；;]*\.(?:png|jpe?g|gif|webp))(?=$|[\s`'"()（）<>，。；;:：,]|\.(?:\s|$))/gim)) {
    if (!linked.has(m[1]) && !out.includes(m[1])) out.push(m[1]);
  }
  return out.slice(0, 8);
}
function galleryHtml(text) {
  const list = bareImages(text);
  return list.length ? `<div class="att-gallery">${list.map((p) => imgHtml(p)).join('')}</div>` : '';
}
function mdLines(p, headingOffset = 0) {
  let h = esc(String(p ?? '').replace(/\x00/g, ''));
  const stash = [];
  const codeRaw = {};
  const put = (html) => { const i = stash.length; stash.push(html); return `\x00M${i}\x00`; };
  const toPlain = (s) => unesc(s.replace(/\x00M(\d+)\x00/g, (_, i) => codeRaw[i] ?? ''));
  const fmtLabel = (s) => s.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');

  // 1. 先保护行内代码，避免代码里的 `[a](b)` 被当成链接，同时支持 `[`code`](url)` 的链接文字
  h = h.replace(/`([^`\n]+)`/g, (m, c) => {
    const idx = stash.length;
    codeRaw[idx] = unesc(c);
    return put(`<code>${c}</code>`);
  });

  // 2. Markdown 图片（本机路径与 file:// 渲染为图片，外网图片降级为链接不留多余感叹号）
  const linkSpec = '(?:&lt;(?:(?!&gt;)[^\\n])+&gt;(?:\\s+(?:&quot;(?:(?!&quot;)[^\\n])*&quot;|&#39;(?:(?!&#39;)[^\\n])*&#39;))?|(?:[^()\\n]|\\([^()\\n]*\\))+)';
  h = h.replace(new RegExp(`!\\[((?:[^\\[\\]\\n]|\\[[^\\[\\]\\n]*\\])*)\\]\\((${linkSpec})\\)`, 'g'), (m, alt, rawSpec) => {
    const spec = mdLinkTarget(unesc(rawSpec));
    if (!spec) return m;
    const loc = parseLocalTarget(spec.url);
    if (loc) return put(imgHtml(loc.path, toPlain(alt)));
    if (/^https?:\/\/\S+$/i.test(spec.url)) {
      const labelHtml = fmtLabel(alt) || esc(spec.url);
      return put(`<a class="md-a" href="${esc(spec.url)}" target="_blank" rel="noopener"${spec.title ? ` title="${esc(spec.title)}"` : ''}>${labelHtml}</a>`);
    }
    return m;
  });

  // 3. Markdown 超链接（本机文件 / file:// / http(s) / mailto / 相对 md|json）
  h = h.replace(new RegExp(`(?:📎\\s*)?\\[((?:[^\\[\\]\\n]|\\[[^\\[\\]\\n]*\\])+)\\]\\((${linkSpec})\\)`, 'g'), (m, label, rawSpec) => {
    const spec = mdLinkTarget(unesc(rawSpec));
    if (!spec) return m;
    const labelHtml = fmtLabel(label);
    const plain = toPlain(label);
    const preview = spec.url.match(/^mashu-preview:([a-z0-9-]{1,32})\/([a-f0-9]{32})$/);
    if (preview) return put(`<button type="button" class="md-preview" data-preview="${preview[2]}" data-device="${preview[1]}"><span>${esc(plain)}</span><b>▶ 打开试玩</b></button>`);
    const loc = parseLocalTarget(spec.url);
    if (loc) return put(fileChip(loc.path, plain, { labelHtml, hash: loc.hash, title: spec.title }));
    if (/^https?:\/\/\S+$/i.test(spec.url)) {
      return put(`<a class="md-a" href="${esc(spec.url)}" target="_blank" rel="noopener"${spec.title ? ` title="${esc(spec.title)}"` : ''}>${labelHtml}</a>`);
    }
    if (/^mailto:[^\s]+$/i.test(spec.url)) {
      return put(`<a class="md-a" href="${esc(spec.url)}"${spec.title ? ` title="${esc(spec.title)}"` : ''}>${labelHtml}</a>`);
    }
    const rm = spec.url.match(/^([^:\s#]+\.(?:md|markdown|json))(#[^\s]*)?$/i);
    if (rm) {
      return put(`<a class="md-link" data-md-link="${esc(rm[1])}" title="${esc(spec.title || spec.url)}">${labelHtml}</a>`);
    }
    return m;
  });

  // 4. CommonMark 尖括号自动链接：<https://...> / <file:///...>
  h = h.replace(/&lt;(https?:\/\/(?:(?!&gt;|&lt;)[^\s])+)&gt;/gi, (m, u) => {
    const url = unesc(u);
    return put(`<a class="md-a" href="${esc(url)}" target="_blank" rel="noopener">${esc(url)}</a>`);
  });
  h = h.replace(/&lt;(file:\/\/(?:(?!&gt;|&lt;)[^\s])+)&gt;/gi, (m, u) => {
    const loc = parseLocalTarget(unesc(u));
    return loc ? put(fileChip(loc.path, baseName(loc.path) || loc.path, { hash: loc.hash })) : m;
  });

  // 5. 其余行内与行级格式（受 stash 保护，不会误伤代码与链接属性）
  h = h.replace(/\*\*([^*\n]+)\*\*/g, '<b>$1</b>');
  h = h.replace(/^(#{1,6})[ \t]+(.+)$/gm, (_, marks, title) => {
    const tag = headingOffset ? `h${Math.min(6, marks.length + headingOffset)}` : 'b';
    return `<${tag}>${title}</${tag}>`;
  });
  h = h.replace(/^([ \t]*)[-*]\s+/gm, (m, sp) => `${'&nbsp;'.repeat(sp.length * 2)}• `);
  h = h.replace(/^&gt;\s?(.*)$/gm, '<span class="quote">$1</span>');
  h = h.replace(/\n/g, '<br>');

  // 6. 还原占位符（展开链接内的行内代码）
  for (let pass = 0; pass < 3 && h.includes('\x00M'); pass++) {
    h = h.replace(/\x00M(\d+)\x00/g, (_, i) => stash[Number(i)] ?? '');
  }
  return h;
}
const MD_ROW = /^\s*\|.*\|\s*$/;
const MD_SEP = /^\s*\|?\s*:?-{3,}:?\s*(\|\s*:?-{3,}:?\s*)*\|?\s*$/;
function mdCells(line) { return line.trim().replace(/^\||\|$/g, '').split('|').map((c) => mdLines(c.trim())); }
function mdTable(lines) {
  const [head, , ...body] = lines;
  return `<div class="md-table"><table><thead><tr>${mdCells(head).map((c) => `<th>${c}</th>`).join('')}</tr></thead>
    <tbody>${body.map((r) => `<tr>${mdCells(r).map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`;
}
function md(text, headingOffset = 0) {
  const parts = String(text ?? '').split(/```[\w-]*\n?/);
  return parts.map((p, i) => {
    if (i % 2) return `<div class="code-wrap"><button class="code-copy" data-copycode title="复制代码">${icon('copy', 12)}复制</button><pre><code>${esc(p.replace(/\n$/, ''))}</code></pre></div>`;
    // 表格：表头行 + 分隔行 + 若干数据行，其余照常
    const lines = p.split('\n');
    const out = [];
    let buf = [];
    for (let j = 0; j < lines.length; j++) {
      if (MD_ROW.test(lines[j]) && MD_SEP.test(lines[j + 1] || '')) {
        let k = j + 2;
        while (k < lines.length && MD_ROW.test(lines[k])) k++;
        if (buf.length) out.push(mdLines(buf.join('\n').replace(/\n+$/, ''), headingOffset));
        out.push(mdTable(lines.slice(j, k)));
        buf = [];
        j = k - 1;
        if (lines[k] === '') j = k;      // 表格后的空行不再多出一个换行
      } else buf.push(lines[j]);
    }
    if (buf.length) out.push(mdLines(buf.join('\n'), headingOffset));
    return out.join('');
  }).join('');
}
function hue(name) { let h = 0; for (const c of String(name)) h = (h * 31 + c.charCodeAt(0)) % 360; return h; }
function letterAv(name, cls = 'av', light = '') {
  const l = light ? `<span class="light ${light}"></span>` : '';
  if (!name) return `<div class="${cls} sys-av">${icon('gear', 15)}${l}</div>`;
  return `<div class="${cls}" style="background:hsl(${hue(name)} 42% 58%)" title="${esc(name)}">${esc([...name][0])}${l}</div>`;
}
function mashuAv(cls = 'av', light = '') {
  return `<div class="${cls}"><img src="${AVATAR}" alt="麻薯">${light ? `<span class="light ${light}"></span>` : ''}</div>`;
}
function deviceAvatar() {
  return !REMOTE || GW_ME?.perm === 'control'
    ? `<button type="button" class="av device-avatar" data-device-avatar title="更换设备头像" aria-label="更换设备头像"><img src="${AVATAR}" alt=""></button>`
    : mashuAv();
}
async function saveDeviceAvatar(form, file) {
  const inputs = form.querySelectorAll('input, button');
  inputs.forEach((input) => { input.disabled = true; });
  try {
    let body;
    if (file) {
      if (!/^image\/(?:jpeg|png|webp|gif)$/.test(file.type) || file.size > 12 * 1024 * 1024) {
        throw new Error('请选择 12 MB 以内的 JPG、PNG、WebP 或 GIF 图片');
      }
      // 裁成正方形并缩到 256 像素，使用统一格式上传。
      const url = URL.createObjectURL(file);
      try {
        const img = new Image();
        img.src = url;
        await img.decode();
        const size = Math.min(img.naturalWidth, img.naturalHeight);
        const canvas = document.createElement('canvas');
        canvas.width = canvas.height = 256;
        canvas.getContext('2d').drawImage(img, (img.naturalWidth - size) / 2, (img.naturalHeight - size) / 2, size, size, 0, 0, 256, 256);
        body = await new Promise((resolve) => canvas.toBlob(resolve, 'image/png'));
        if (!body) throw new Error('头像图片转换失败');
      } finally { URL.revokeObjectURL(url); }
    }
    const response = await fetch('/api/device-avatar', {
      method: 'POST', headers: { 'X-Mashu-Token': TOKEN, 'Content-Type': 'image/png' }, body,
    });
    const result = await response.json();
    if (!response.ok) throw new Error(result.error || '保存头像失败');
    AVATAR = `/static/device-avatar.png?v=${encodeURIComponent(result.version)}`;
    if (form.isConnected) closeModal();
    renderAll(false);
    toast(file ? '设备头像已更新' : '已恢复默认头像');
  } catch (e) { toast(e.message); }
  finally {
    form.querySelector('input[type="file"]').value = '';
    inputs.forEach((input) => { input.disabled = false; });
  }
}
function camLight(c) {
  if (!c) return '';
  if (c.state === 'queued') return 'queued';
  if (!c.alive) return '';
  return c.busy ? 'shooting' : 'idle';
}
function camText(c, offText = '未运行') {
  if (!c) return offText;
  if (c.state === 'queued') return '排队';
  if (!c.alive) return '已退出';
  return c.busy ? '忙碌' : '空闲';
}
function strip(stages, big = false, defs = null) {
  if ((stages || []).length <= 1) return '';   // 直接做：没有阶段
  const cls = (s) => ({ 已完成: 'done', 跳过: 'skip', 进行中: 'doing', 待确认: 'wait' }[s] || '');
  return `<span class="strip${big ? ' big' : ''}">${(stages || []).map((s, i) =>
    `<i class="${cls(s)}" title="${esc(stageName(i + 1, defs))}：${esc(s || '未开始')}"></i>`).join('')}</span>`;
}
function stageName(id, defs = null) {
  const s = (defs || state.stage_names || [])[id - 1];
  if (!s) return `阶段 ${id}`;
  return s.name;
}
function timeText(ts) { return ts ? ts.slice(5, 16).replace('T', ' ') : ''; }
function filmOf(id) { const fid = String(id || '').split('@')[0]; return state.films.find((f) => f.id === fid); }
// ---------- bot（#58）：频道 <项目> 是默认的老频道，<项目>@<bot id> 是别的 bot 的对话 ----------
function chFilmOf(ch) { return String(ch || '').split('/')[0].split('@')[0]; }
function chBotId(ch) { return String(ch || '').split('/')[0].split('@')[1] || null; }
function botsOf(f) {
  if (f.bots && f.bots.length) return f.bots;     // 老服务没有 bots 字段时，当成只有一个默认 bot
  return [{ id: 'main', name: `${f.title} 默认 bot`, is_default: true, channel: f.id, producer: f.producer, detail: f.detail,
    detail_since: f.detail_since, waits: f.waits, seqs: (f.sequences || []).map((s) => s.key), reports: f.reports, scope_dirs: [], scope_text: '', purpose: '' }];
}
function defBot(f) { const bs = botsOf(f); return bs.find((b) => b.is_default) || bs[0]; }
// 频道对应的 bot：<项目> 是 main（main 被删了就是默认 bot）；<项目>@id 是 id
function botOfCh(f, ch) {
  const bs = botsOf(f), id = chBotId(ch), hub = isHubCh(ch) && bs.find((b) => b.channel === ch.split('~')[0]);
  if (hub) return hub;
  return (id ? bs.find((b) => b.id === id) : (bs.find((b) => b.channel === f.id) || defBot(f))) || defBot(f);
}
// 一张卡出现在哪个对话里：项目里的卡落在所属 bot 的对话（没建过新 bot 就是项目频道）
function reportCh(r) {
  if (!r.film_id) return MAIN;
  const f = filmOf(r.film_id);
  if (!f) return r.film_id;
  const bs = botsOf(f), bid = r.bot || defBot(f).id;
  return (bs.find((b) => b.id === bid) || defBot(f)).channel;
}
function botOfSeq(f, s) { return (s && s.bot) || defBot(f).id; }
// #64 worker 转交：流转显示「QA → PM」（只在转过的 worker 上出现），悬停看完整记录
function xferTrail(s) { const t = (s && s.transfers) || []; return t.length ? `${t[0].from_name} → ${t.map((x) => x.to_name).join(' → ')}` : ''; }
function xferTitle(s) { return ((s && s.transfers) || []).map((t) => `${(t.ts || '').slice(5, 16).replace('T', ' ')} ${t.by}：${t.from_name} → ${t.to_name}${t.note ? `（${t.note}）` : ''}`).join('\n'); }
// 侧栏窄：只显示「⇆ 现在归谁」放在第二行，完整「A → B」留给头部和悬停
function xferTag(s, compact) { const tr = xferTrail(s); if (!tr) return ''; const t = s.transfers; return `<span class="xfer-tag" title="${esc(xferTitle(s))}">${icon('swap', 11)}${esc(compact ? t[t.length - 1].to_name : tr)}</span>`; }
function inboxOfBot(f, b) { const d = defBot(f).id; return inboxOf(f.id).filter((r) => (r.bot || d) === b.id); }
function brainStateBot(f, b) {
  const need = needOf(inboxOfBot(f, b));
  if (need) return need;
  if (b.reports) return 'relay';
  const cs = camState(b.producer);
  if (cs === 'idle' && b.waits && b.waits.length) return 'peer';
  return cs;
}
// 独立 bot（bot:<id>）和它的 worker（worker:<n>）不属于任何项目：按工作区并进同一份列表，侧栏、窗口、头部都不用分两套
let team = null, teamTried = false, teamOffUntil = 0;
const isHubCh = (ch) => /^(bot|worker):/.test(ch || '');
const seqCh = (f, s) => s.channel || `${f.id}/${s.key}`;
function attachTeam() {
  if (!team) return;
  const films = (state.films || []).filter((f) => !f.hub).map((f) => ({ ...f, bots: (f.bots || []).filter((b) => !b.hub), sequences: f.sequences.filter((x) => !x.hub) }));
  for (const w of team.spaces) {
    const own = (w.bots || []).map((b) => ({ ...b, channel: b.channel || b.chats?.[0]?.channel || `bot:${b.id}` })).filter((b) => isHubCh(b.channel));
    if (!own.length) continue;
    let f = films.find((x) => x.id === w.id);
    if (!f) { f = { id: w.id, title: w.title, path: '', hub: true, bots: [], sequences: [] }; films.push(f); }
    for (const b of own) {
      const run = b.workers?.running || 0;
      f.bots.push({ id: b.id, name: b.name, hub: true, channel: b.channel, needs: b.needs_you || 0, scope_dirs: [], scope_text: '', purpose: b.purpose || '', producer: { alive: true, busy: b.state === 'working' }, detail: run ? `${run} 个 worker 在做` : '' });
      for (const x of team.workers) if (x.bot?.id === b.id && isHubCh(x.channel)) f.sequences.push({ key: x.id, num: null, title: x.name || x.item?.title || x.id, hub: true, bot: b.id, channel: x.channel, status: { working: 'shooting', waiting: 'waiting', failed: 'stuck', done: 'done' }[x.state] || 'idle', detail: x.note || x.item?.title || '', detail_since: Date.parse(x.started_at) / 1000 || null, seen: true, stages: [], stage_defs: [] });
    }
  }
  state.films = films;
}
async function refreshTeam() {
  if (Date.now() < teamOffUntil) return;
  try {
    const [a, b] = await Promise.all([api('/api/workspaces', undefined, 12000), api('/api/workers', undefined, 12000)]);
    const next = { spaces: a.workspaces || [], workers: b.workers || [] }, sig = JSON.stringify(next);
    if (team?.sig === sig) return;
    team = { ...next, sig }; attachTeam(); renderAll(false); pushPanes('pane:state');
  } catch (e) { if (e.status === 404) teamOffUntil = Date.now() + 60000; }      // 后台还没有这组接口：只显示原来的项目
  finally { if (!teamTried) { teamTried = true; if (!PANE) renderSide(); } }
}
function seqOf(ch) {
  if (isHubCh(ch)) {
    for (const f of state.films) { const x = f.sequences.find((y) => y.channel === ch); if (x) return [f, x]; if (botsOf(f).some((b) => b.channel === ch.split('~')[0])) return [f, null]; }      // bot:<id>~<聊天> 是同一个 bot 另开的聊天
    return [undefined, null];
  }
  const [fid, key] = ch.split('/');
  const f = filmOf(fid);
  return f && key ? [f, f.sequences.find((s) => s.key === key)] : [f, null];
}
function seqLabel(f, s) { return `${f.title} #${s.num ?? s.key}`; }
function pct(x) { return x == null ? '未知' : `${Math.round(x * 100)}%`; }
function num(n) { return n == null ? '—' : Number(n).toLocaleString(); }
const KIND = { ask: '请示', confirm: '申请进入下一阶段', gate: '申请审批', tell: '通报', report: '汇报', 'stage-done': '阶段完成', 'sequence-done': '功能完成', 'bot-action': 'bot 管理' };
const MSG_TYPE = { ask: '请示', approve: '审批', fyi: '通报', done: '完成', blocked: '阻塞', handoff: '交接' };
const NOTIFY = ['tell', 'report', 'stage-done', 'sequence-done'];
const LEVEL = { producer: '子脑', assistant: '主脑', executive: '用户', crew: '执行者', 'self-iterate': '自迭代', external: '外部' };

// ---------- 频道 ----------
// 主脑、子脑之间的往来和例行通报只进邮箱，不出现在用户和麻薯的对话里（功能频道是执行者的工作记录，照常显示）
const MAIL_ONLY = ['event', 'digest', 'memo', 'forward', 'report'];
function inChat(m) {
  if (m.channel.includes('/')) return true;
  return !MAIL_ONLY.includes(m.kind) && !(m.kind === 'notice' && m.text.startsWith('（记入简报）'));
}
function channelMessages(ch) { return messages.filter((m) => m.channel === ch && inChat(m)); }
// 首屏只拉全局最近 3000 条，被别的频道挤出去的老频道靠 /api/messages?ch= 按频道补拉。补拉来的老消息打 _old 标：不算未读、不进缓存。
const TAIL_SIZE = 3000;
const CHAN_PAGE = 200;
let tailFull = true;      // 首屏 tail 是否装满：没装满说明库里所有消息都已在本地，不用补拉
let chanPage = {};        // 频道 → { loading, tried, more, failed }
function chanLoading(ch) { return !messagesSynced || (tailFull && !!chanPage[ch]?.loading) || (tailFull && !chanPage[ch]?.tried && !chanPage[ch]?.failed && messages.filter((m) => m.channel === ch).length < CHAN_PAGE); }
function ensureBackfill(ch) {
  if (!messagesSynced || !tailFull || !ch) return;
  const st = chanPage[ch] || (chanPage[ch] = {});
  if (st.tried || st.loading || st.failed) return;
  if (messages.reduce((n, m) => n + (m.channel === ch), 0) >= CHAN_PAGE) { st.tried = true; return; }   // 本地已够一页
  loadEarlier(ch);
}
async function loadEarlier(ch) {
  const st = chanPage[ch] || (chanPage[ch] = {});
  if (st.loading) return;
  st.loading = true; st.failed = false;
  renderLoadEarlier();
  const own = messages.find((m) => m.channel === ch);
  try {
    const data = await api(`/api/messages?ch=${encodeURIComponent(ch)}${own ? `&before=${own.id}` : ''}&limit=${CHAN_PAGE}`, undefined, 25000);
    const have = new Set(messages.map((m) => m.id));
    const fresh = data.messages.filter((m) => !have.has(m.id));
    for (const m of fresh) m._old = true;
    st.more = data.more; st.tried = true;
    if (fresh.length) {
      const box = $('#messages');
      const wasEmpty = ch === current && !channelMessages(ch).length;
      const prevH = box.scrollHeight, prevTop = box.scrollTop;
      messages = messages.concat(fresh).sort((a, b) => a.id - b.id);
      if (ch === current) {
        renderMessages(wasEmpty);
        if (!wasEmpty) box.scrollTop = prevTop + (box.scrollHeight - prevH);   // 往上补老消息，视线停在原来那条
        refreshReports();
      }
    }
  } catch (error) { st.failed = true; console.error(error); }
  finally { st.loading = false; if (ch === current) { renderMessages(false); } }
}
function renderLoadEarlier() {
  const bar = $('#loadEarlier');
  if (!bar) return;
  const st = chanPage[current] || {};
  // 不再常驻「加载更早」按钮：滚到顶自动补拉，这里只在加载中 / 失败时露一行
  const show = messagesSynced && tailFull && channelMessages(current).length > 0 && !!(st.loading || st.failed);
  bar.hidden = !show;
  if (!show) return;
  bar.innerHTML = st.loading ? '<span>加载中…</span>' : '<button type="button" class="btn small" data-load-earlier>加载失败，点此重试</button>';
}
function autoLoadEarlier() {
  const box = $('#messages'), st = chanPage[current] || {};
  if (box.scrollTop > 240 || st.loading || st.failed || st.more === false) return;
  if (!messagesSynced || !tailFull || !channelMessages(current).length) return;
  loadEarlier(current);
}
function unreadList(ch) {
  return messages.filter((m) => m.channel === ch && !m._old && m.id > (seen[m.channel] || 0) && m.sender !== 'executive' && inChat(m) &&
    !['notice', 'forward', 'report'].includes(m.kind));
}
// 红点：点了跳到这几个频道里最早的一条未读
function unreadBadge(chs) {
  const us = chs.flatMap(unreadList);
  if (!us.length) return '';
  const m = us.reduce((x, y) => (y.id < x.id ? y : x));
  return `<span class="badge unread-b" data-go="${esc(m.channel)}" data-focus="m-${m.id}" title="未读，点击跳到第一条">${us.length}</span>`;
}
function markSeen() {
  const list = channelMessages(current);
  if (list.length) seen[current] = list[list.length - 1].id;
  save('mashu.seen', seen);
}
// ---------- 工作台可拖拽布局状态机 ----------
const CORE_VIEWS = ['task', 'chat', 'notes', 'wall', 'accounts', 'selfiter'];
const AUX_VIEWS = ['board', 'decisions', 'budget', 'library', 'schedules'];
const VIEW_META = {
  preview: { ic: 'play', label: '试玩' },
  task: { ic: 'clipboard', label: 'Task' },
  taskd: { ic: 'doc', label: 'Task 详情' },
  chat: { ic: 'chat', label: '聊天' },
  notes: { ic: 'notes', label: '笔记' },
  wall: { ic: 'monitor', label: '会话监控' },
  accounts: { ic: 'wallet', label: '模型池' },
  selfiter: { ic: 'refresh', label: '自迭代' },
  board: { ic: 'board', label: '看板', aux: true },
  decisions: { ic: 'notebook', label: '决策记录', aux: true },
  budget: { ic: 'wallet', label: '用量', aux: true },
  library: { ic: 'library', label: '资料库', aux: true },
  schedules: { ic: 'clock', label: '定时任务', aux: true },
};
const LAYOUT_DEFAULTS = {
  main: ['task', 'chat', 'notes', 'wall', 'accounts', 'selfiter'],
  mainActive: 'task',
  right: [],
  rightActive: null,
  rightCollapsed: false,
  rightWidth: 460,
  bottom: [],
  bottomActive: null,
  bottomCollapsed: false,
  bottomHeight: 300,
  sideWidth: 296,
  sideCollapsed: false,
  lastRightView: 'notes',
  lastBottomView: 'wall',
};

// 布局：顶部标签（main）+ 右侧栏 + 底部栏，再加上能随便切的格子（t1、t2…）。
// 主区可以往上下左右一直切下去，tree 记着怎么切：'main' / 't1' / { d: 'row'|'col', k: [节点…], s: [占比…] }；带 rect 的格子是浮动窗口，不在 tree 里。
const isTile = (s) => /^t\d+$/.test(s);
const isSlot = (l, s) => ['main', 'right', 'bottom'].includes(s) || !!l.tiles?.[s];
const slotTabs = (l, s) => (isTile(s) ? l.tiles?.[s]?.tabs || [] : l[s] || []);
const slotActive = (l, s) => (isTile(s) ? l.tiles?.[s]?.active : l[`${s}Active`]);
function setSlotActive(l, s, v) {
  if (isTile(s)) l.tiles[s].active = v; else l[`${s}Active`] = v;
  if (s === 'right') { l.rightCollapsed = false; l.lastRightView = v; }
  if (s === 'bottom') { l.bottomCollapsed = false; l.lastBottomView = v; }
}
const allSlots = (l) => ['main', 'right', 'bottom', ...Object.keys(l.tiles || {})];

function clampNum(val, min, max, fallback) {
  const n = Number(val);
  if (!Number.isFinite(n)) return fallback;
  return Math.max(min, Math.min(max, Math.round(n)));
}
function cleanRect(r) {
  return { x: clampNum(r.x, -4000, 8000, 80), y: clampNum(r.y, 0, 8000, 60), w: clampNum(r.w, 260, 4000, 560), h: clampNum(r.h, 160, 4000, 420), z: clampNum(r.z, 0, 100000, 1) };
}
// 只留还在的格子，每个只出现一次；同方向的嵌套压平，只剩一个孩子就收掉这一层
function cleanTree(node, live) {
  if (typeof node === 'string') return live.delete(node) ? node : null;
  if (!node || !Array.isArray(node.k)) return null;
  const d = node.d === 'col' ? 'col' : 'row', k = [], s = [];
  node.k.forEach((c, i) => {
    const n = cleanTree(c, live), z = Math.max(0.05, Number(node.s?.[i]) || 1 / node.k.length);
    if (!n) return;
    if (typeof n !== 'string' && n.d === d) n.k.forEach((x, j) => { k.push(x); s.push(z * n.s[j]); });
    else { k.push(n); s.push(z); }
  });
  if (k.length < 2) return k[0] || null;
  const sum = s.reduce((a, b) => a + b, 0);
  return { d, k, s: s.map((x) => Math.round((x / sum) * 1e4) / 1e4) };
}

function normalizeLayout(raw) {
  const src = raw && typeof raw === 'object' ? raw : {};
  const seenSet = new Set();
  const pick = (arr) => {
    const out = [];
    if (Array.isArray(arr)) {
      for (const v of arr) {
        if (CORE_VIEWS.includes(v) && !seenSet.has(v)) { seenSet.add(v); out.push(v); }
      }
    }
    return out;
  };
  const main = pick(src.main);
  const right = pick(src.right);
  const bottom = pick(src.bottom);
  const tiles = {};
  for (const [id, t] of Object.entries(src.tiles || {})) {
    const tabs = isTile(id) ? pick(t?.tabs) : [];
    if (tabs.length) tiles[id] = { tabs, active: tabs.includes(t.active) ? t.active : tabs[0], ...(t.rect ? { rect: cleanRect(t.rect) } : {}) };
  }
  for (const v of CORE_VIEWS) {
    if (!seenSet.has(v)) { seenSet.add(v); v === 'task' ? main.unshift(v) : main.push(v); }   // 旧布局里没有 Task：补在第一个
  }
  if (!main.length) {
    if (right.length) main.push(right.shift());
    else if (bottom.length) main.push(bottom.shift());
    else for (const id of Object.keys(tiles)) if (!main.length) { main.push(tiles[id].tabs.shift()); if (!tiles[id].tabs.length) delete tiles[id]; else tiles[id].active = tiles[id].tabs[0]; }
    if (!main.length) main.push('chat');
  }
  const rawMainAct = src.mainActive === 'mail' ? 'chat' : src.mainActive;
  const mainActive = (main.includes(rawMainAct) || AUX_VIEWS.includes(rawMainAct)) ? rawMainAct : main[0];
  const rightActive = right.length ? (right.includes(src.rightActive) ? src.rightActive : right[0]) : null;
  const bottomActive = bottom.length ? (bottom.includes(src.bottomActive) ? src.bottomActive : bottom[0]) : null;
  const lastRightView = CORE_VIEWS.includes(src.lastRightView) ? src.lastRightView : 'notes';
  const lastBottomView = CORE_VIEWS.includes(src.lastBottomView) ? src.lastBottomView : 'wall';
  const live = new Set(['main', ...Object.keys(tiles).filter((id) => !tiles[id].rect)]);
  let tree = cleanTree(src.tree || 'main', live);
  for (const id of [...live]) tree = tree ? cleanTree({ d: 'row', k: [tree, id], s: [0.6, 0.4] }, new Set([...treeLeaves(tree), id])) : id;     // 树里漏掉的格子补在右边
  return {
    main,
    mainActive,
    right,
    rightActive,
    rightCollapsed: right.length ? !!src.rightCollapsed : false,
    rightWidth: clampNum(src.rightWidth, 260, 1200, LAYOUT_DEFAULTS.rightWidth),
    bottom,
    bottomActive,
    bottomCollapsed: bottom.length ? !!src.bottomCollapsed : false,
    bottomHeight: clampNum(src.bottomHeight, 160, 800, LAYOUT_DEFAULTS.bottomHeight),
    sideWidth: clampNum(src.sideWidth, 200, 480, LAYOUT_DEFAULTS.sideWidth),
    sideCollapsed: !!src.sideCollapsed,
    lastRightView,
    lastBottomView,
    tiles,
    tree,
  };
}
function treeLeaves(n) { return typeof n === 'string' ? [n] : (n?.k || []).flatMap(treeLeaves); }
// 每一格占主区的哪一块（0–1），以及可以拖的分隔线
function treeRects(node, box = { x: 0, y: 0, w: 1, h: 1 }, path = [], out = { rects: {}, grips: [] }) {
  if (typeof node === 'string') { out.rects[node] = box; return out; }
  let at = 0;
  node.k.forEach((c, i) => {
    const z = node.s[i], b = node.d === 'row' ? { x: box.x + box.w * at, y: box.y, w: box.w * z, h: box.h } : { x: box.x, y: box.y + box.h * at, w: box.w, h: box.h * z };
    if (i) out.grips.push({ path, i, d: node.d, ...(node.d === 'row' ? { x: b.x, y: box.y, len: box.h, span: box.w } : { x: box.x, y: b.y, len: box.w, span: box.h }) });
    treeRects(c, b, [...path, i], out);
    at += z;
  });
  return out;
}
function treeResize(l, path, i, delta) {        // 拖分隔线：前一格加多少，后一格就减多少
  const next = normalizeLayout(l), n = path.reduce((x, j) => x?.k?.[j], next.tree);
  if (!n?.s) return next;
  const a = n.s[i - 1], b = n.s[i], t = Math.max(0.08 - a, Math.min(b - 0.08, delta));
  n.s[i - 1] = a + t; n.s[i] = b - t;
  return normalizeLayout(next);
}

function layoutVisibleViews(l) {
  const set = new Set();
  if (l.mainActive) set.add(l.mainActive);
  if (l.right.length && !l.rightCollapsed && l.rightActive) set.add(l.rightActive);
  if (l.bottom.length && !l.bottomCollapsed && l.bottomActive) set.add(l.bottomActive);
  for (const t of Object.values(l.tiles || {})) set.add(t.active);
  return set;
}

function layoutSlotOf(l, v) {
  if (l.right.includes(v)) return 'right';
  if (l.bottom.includes(v)) return 'bottom';
  return Object.keys(l.tiles || {}).find((id) => l.tiles[id].tabs.includes(v)) || 'main';
}

function layoutActivate(l, rawView) {
  const v = rawView === 'mail' ? 'chat' : rawView;
  const next = normalizeLayout(l);
  if (AUX_VIEWS.includes(v)) {
    next.mainActive = v;
    return next;
  }
  if (!CORE_VIEWS.includes(v)) return next;
  setSlotActive(next, layoutSlotOf(next, v), v);
  return normalizeLayout(next);
}

// 把 v 从它现在的地方拿出来。主区只剩它一个时，从 want（或别处）换一个标签回主区，主区不会空；没得换就不动
function takeOut(l, v, want) {
  const from = layoutSlotOf(l, v), arr = slotTabs(l, from), i = arr.indexOf(v);
  if (from === 'main' && arr.length <= 1) {
    const donor = [want, 'right', 'bottom', ...Object.keys(l.tiles)].find((s) => s && s !== 'main' && slotTabs(l, s).length);
    if (!donor) return false;
    const back = slotActive(l, donor) || slotTabs(l, donor)[0], list = slotTabs(l, donor), j = list.indexOf(back);
    list.splice(j, 1);
    if (list.length) setSlotActive(l, donor, list[Math.min(j, list.length - 1)]);
    l.main = [back];
    l.mainActive = back;
    return true;
  }
  arr.splice(i, 1);
  if (slotActive(l, from) === v) {
    const near = arr[Math.min(i, arr.length - 1)] || null;
    if (isTile(from)) l.tiles[from].active = near; else l[`${from}Active`] = near;
  }
  return true;
}

function layoutDock(l, v, targetSlot, insertIdx = null) {
  const next = normalizeLayout(l);
  if (!CORE_VIEWS.includes(v) || !isSlot(next, targetSlot)) return next;
  const dest = () => slotTabs(next, targetSlot);

  // 同槽位重排
  if (layoutSlotOf(next, v) === targetSlot) {
    const arr = dest(), oldIdx = arr.indexOf(v);
    if (insertIdx != null && oldIdx >= 0) {
      arr.splice(oldIdx, 1);
      arr.splice(Math.max(0, Math.min(arr.length, insertIdx > oldIdx ? insertIdx - 1 : insertIdx)), 0, v);
    }
    setSlotActive(next, targetSlot, v);
    return normalizeLayout(next);
  }
  if (!takeOut(next, v, targetSlot)) return next;
  if (insertIdx != null && Number.isFinite(insertIdx)) dest().splice(Math.max(0, Math.min(dest().length, insertIdx)), 0, v);
  else dest().push(v);
  setSlotActive(next, targetSlot, v);
  return normalizeLayout(next);
}

function newTile(l) { let n = 1; while (l.tiles[`t${n}`]) n++; return `t${n}`; }
// 把 v 放到 ref 这一格的左 / 右 / 上 / 下，切出一个新格子。右侧栏、底部栏也能切：先把它们变成普通格子
function layoutSplit(l, v, ref, side) {
  let next = normalizeLayout(l);
  if (!CORE_VIEWS.includes(v) || !isSlot(next, ref)) return next;
  if (layoutSlotOf(next, v) === ref && slotTabs(next, ref).length === 1) return next;      // 这一格只有它自己，没得切
  let at = ref;
  if (ref === 'right' || ref === 'bottom') {
    at = newTile(next);
    next.tiles[at] = { tabs: next[ref], active: next[`${ref}Active`] };
    next.tree = { d: ref === 'right' ? 'row' : 'col', k: [next.tree, at], s: [0.62, 0.38] };
    next[ref] = []; next[`${ref}Active`] = null;
  }
  if (next.tiles[at]?.rect) return layoutDock(next, v, at);      // 浮动窗口里不再切，直接加进去当标签
  if (!takeOut(next, v, at)) return normalizeLayout(l);
  const id = newTile(next), first = side === 'left' || side === 'top', d = side === 'left' || side === 'right' ? 'row' : 'col';
  next.tiles[id] = { tabs: [v], active: v };
  const put = (n) => (n === at ? { d, k: first ? [id, at] : [at, id], s: [0.5, 0.5] } : typeof n === 'string' ? n : { ...n, k: n.k.map(put) });
  next.tree = put(next.tree);
  return normalizeLayout(next);
}
function layoutFloat(l, v, rect) {
  const next = normalizeLayout(l), from = layoutSlotOf(next, v);
  if (!CORE_VIEWS.includes(v)) return next;
  const z = 1 + Math.max(0, ...Object.values(next.tiles).map((t) => t.rect?.z || 0));
  if (next.tiles[from]?.rect && next.tiles[from].tabs.length === 1) { next.tiles[from].rect = cleanRect({ ...next.tiles[from].rect, ...rect, z }); return next; }
  if (!takeOut(next, v)) return normalizeLayout(l);
  next.tiles[newTile(next)] = { tabs: [v], active: v, rect: cleanRect({ ...rect, z }) };
  return normalizeLayout(next);
}
function layoutRemove(l, v) {       // 关窗口：拿走之后调用方再把它从 CORE_VIEWS 去掉
  const next = normalizeLayout(l);
  if (!takeOut(next, v)) next.main = next.main.filter((x) => x !== v);
  return next;
}

function layoutUndock(l, v, activateInMain = false) {
  if (!CORE_VIEWS.includes(v)) return normalizeLayout(l);
  const next = normalizeLayout(l);
  if (layoutSlotOf(next, v) === 'main') {
    if (activateInMain) next.mainActive = v;
    return next;
  }
  const prevMainActive = next.mainActive;
  takeOut(next, v);
  // 按原始默认顺序附近插回顶部 main，体验最自然
  const defIdx = CORE_VIEWS.indexOf(v);
  let ins = next.main.findIndex((x) => CORE_VIEWS.indexOf(x) > defIdx);
  if (ins < 0) ins = next.main.length;
  next.main.splice(ins, 0, v);
  next.mainActive = activateInMain ? v : prevMainActive;
  return normalizeLayout(next);
}

function layoutSwap(l, slot) {
  const next = normalizeLayout(l);
  if (slot === 'main' || !isSlot(next, slot)) return next;
  const arr = slotTabs(next, slot), dv = slotActive(next, slot);
  if (!arr.length || !dv) return next;
  const mv = CORE_VIEWS.includes(next.mainActive) ? next.mainActive : next.main[0];
  const mi = next.main.indexOf(mv);
  const di = arr.indexOf(dv);
  if (mi < 0 || di < 0) return next;
  next.main[mi] = dv;
  arr[di] = mv;
  next.mainActive = dv;
  setSlotActive(next, slot, mv);
  return normalizeLayout(next);
}

function layoutToggleDock(l, slot = 'right') {
  const next = normalizeLayout(l);
  if (slot !== 'right' && slot !== 'bottom') return next;
  const arr = next[slot];
  if (arr.length) {
    if (slot === 'right') next.rightCollapsed = !next.rightCollapsed;
    else next.bottomCollapsed = !next.bottomCollapsed;
    return normalizeLayout(next);
  }
  // 槽位为空时：自动把偏好的视图（右侧默认笔记，底部默认会话监控）停靠进去
  const pref = slot === 'right' ? next.lastRightView : next.lastBottomView;
  const candidates = [pref, slot === 'right' ? 'notes' : 'wall', ...CORE_VIEWS];
  const pick = candidates.find((v) => next.main.includes(v) && v !== next.mainActive && next.main.length > 1)
    || candidates.find((v) => next.main.includes(v) && next.main.length > 1);
  if (!pick) return next;
  return layoutDock(next, pick, slot);
}

function layoutReset() {
  return normalizeLayout(LAYOUT_DEFAULTS);
}
// ---------- 工作台可拖拽布局状态机结束 ----------

let wins = PANE ? {} : Object.fromEntries(Object.entries(loadJSON('mashu.wins', {})).filter(([id, w]) => /^w\d+$/.test(id) && ['agent', 'web', 'media'].includes(w?.type)));
for (const id of Object.keys(wins)) CORE_VIEWS.push(id);
let layout = normalizeLayout(loadJSON('mashu.layout.v1', null));
if (PANE) layout = layoutActivate(layoutReset(), 'chat');
if (!PANE && !load('mashu.layout.v1', '') && CORE_VIEWS.includes(view)) {
  layout = layoutActivate(layout, view);
}
function saveLayout() {
  if (MOBILE_MQ.matches) return;
  save('mashu.layout.v1', layout);
  if (previewTab) {
    const slot = slotOfView('preview');
    save('mashu.preview.layout', { slot, index: slotTabs(layout, slot).indexOf('preview') });
  }
}
function visibleViews() { return layoutVisibleViews(layout); }
function isViewVisible(v) { return visibleViews().has(v); }
function slotOfView(v) { return layoutSlotOf(layout, v); }

// 只有主站接受聊天入口后才临时注册视图。设备只管理页签和空内容格，不接触播放器文档。
let previewTab = null;
function openPreviewTab(seq) {
  if (document.body.dataset.chatDisplay) toggleChatDisplay(document.body.dataset.chatDisplay);
  if (!previewTab) {
    const pref = loadJSON('mashu.preview.layout', {});
    const fallback = slotOfView('chat') === 'right' ? 'main' : 'right';
    const slot = MOBILE_MQ.matches ? 'main' : ['main', 'right', 'bottom'].includes(pref.slot) ? pref.slot : fallback;
    const node = document.createElement('section');
    node.id = 'view-preview';
    node.className = 'view';
    $('#mainViews').append(node);
    document.documentElement.classList.add('has-preview');
    CORE_VIEWS.push('preview');
    const index = pref.slot === slot && Number.isSafeInteger(pref.index) ? Math.max(0, pref.index) : layout[slot].length;
    layout[slot].splice(index, 0, 'preview');
    const resize = new ResizeObserver(syncPreviewTab);
    resize.observe(node);
    resize.observe($('#wsStage')); // 固定宽度的右栏在窗口变宽时只移动，不改变自身大小
    const changes = new MutationObserver(syncPreviewTab);
    changes.observe(document.body, { attributes: true, childList: true });
    for (const el of [$('#modal'), $('#palette')]) changes.observe(el, { attributes: true, attributeFilter: ['hidden'] });
    previewTab = { node, resize, changes, previous: { ...layout } };
  }
  previewTab.seq = seq;
  previewTab.last = '';
  setView('preview');
}
function removePreviewTab() {
  if (!previewTab) return;
  previewTab.resize.disconnect();
  previewTab.changes.disconnect();
  previewTab.node.remove();
  const slot = slotOfView('preview'), key = slot + 'Active';
  if (isTile(slot)) layout = layoutRemove(layout, 'preview');
  const previous = previewTab.previous[key];
  if (!isTile(slot) && layout[key] === 'preview' && layout[slot].includes(previous)) {
    layout[key] = previous;
    if (slot !== 'main') layout[slot + 'Collapsed'] = previewTab.previous[slot + 'Collapsed'];
  }
  previewTab = null;
  document.documentElement.classList.remove('has-preview');
  CORE_VIEWS.splice(CORE_VIEWS.indexOf('preview'), 1);
  applyLayout();
}
function syncPreviewTab() {
  if (!previewTab) return;
  const { node, seq } = previewTab;
  const r = node.getBoundingClientRect();
  const visible = isViewVisible('preview') && !document.body.dataset.chatDisplay;
  if (visible && (!r.width || !r.height)) return; // 宽窄切换或展开时等到新容器有尺寸
  const blocked = !!$('#layoutPop, #modal:not([hidden]), #palette:not([hidden]), body.is-tab-dragging');
  const box = visible ? [r.x, r.y, r.width, r.height].map(Math.round) : null;
  const key = JSON.stringify([box, blocked]);
  if (key === previewTab.last) return;
  previewTab.last = key;
  window.parent.postMessage({ type: 'mashu:previewPane', seq, box, blocked }, GW_EMBED);
}

function pulsePane(slot) {
  const el = slot === 'right' ? $('#dockRight') : (slot === 'bottom' ? $('#dockBottom') : $('#mainViews'));
  if (!el) return;
  el.classList.remove('pane-pulse');
  void el.offsetWidth;
  el.classList.add('pane-pulse');
}

function ensureViewVisible(v, noHash) {
  if (isViewVisible(v)) return;
  const slot = slotOfView(v);
  layout = layoutActivate(layout, v);
  applyLayout({ noHash, pulseSlot: slot !== 'main' ? slot : null });
}

function remeasureNotes() {
  const wrap = $('.notes-wrap');
  if (!wrap) return;
  const w = wrap.clientWidth;
  if (w > 0 && w <= 720) wrap.classList.remove('tree-collapsed');
  if (w > 720) wrap.classList.remove('tree-drawer-open');
  if (notesState?.editor?.view?.requestMeasure) {
    requestAnimationFrame(() => notesState.editor?.view?.requestMeasure());
  }
}

function clampLayoutForViewport() {
  const stage = $('#wsStage');
  const sideW = layout.sideCollapsed ? 0 : layout.sideWidth;
  const availW = stage ? stage.clientWidth : Math.max(600, window.innerWidth - sideW);
  const availH = stage ? stage.clientHeight : Math.max(400, window.innerHeight - 52);
  const maxRW = Math.max(280, Math.min(availW - 280, Math.floor(availW * 0.72)));
  const maxBH = Math.max(180, Math.min(availH - 200, Math.floor(availH * 0.65)));
  const rw = Math.max(260, Math.min(layout.rightWidth, maxRW));
  const bh = Math.max(160, Math.min(layout.bottomHeight, maxBH));
  const sw = Math.max(200, Math.min(layout.sideWidth, Math.min(460, Math.floor(document.body.clientWidth * 0.36))));
  document.documentElement.style.setProperty('--sw', `${sw}px`);
  document.documentElement.style.setProperty('--dock-rw', `${rw}px`);
  document.documentElement.style.setProperty('--dock-bh', `${bh}px`);
}

let prevVisibleSet = new Set();
function applyLayout({ noHash = false, enterSlot = null, pulseSlot = null } = {}) {
  if (PANE) { view = 'chat'; document.body.dataset.page = view; $('#view-chat').classList.add('show'); return; }
  // 窄屏 CSS 隐藏两处停靠栏。暂时按槽位顺序并入主区，不覆盖桌面偏好。
  if (MOBILE_MQ.matches) {
    layout.main.push(...layout.right, ...layout.bottom, ...Object.values(layout.tiles || {}).flatMap((t) => t.tabs));
    Object.assign(layout, { right: [], bottom: [], tiles: {}, tree: 'main' });
  }
  layout = normalizeLayout(layout);
  for (const id of Object.keys(wins)) winNode(id);
  if (previewTab && layout.mainActive !== 'preview') previewTab.previous.mainActive = layout.mainActive;
  saveLayout();
  const prevVis = prevVisibleSet;
  const nextVis = layoutVisibleViews(layout);
  prevVisibleSet = nextVis;

  const prevView = view;
  view = layout.mainActive;
  if (!nextVis.has('chat') && document.body.dataset.chatDisplay === 'fullscreen') toggleChatDisplay('fullscreen');
  save('mashu.view', view);
  document.body.dataset.page = view;
  if (!noHash && prevView !== view) pushHash();

  // 应用左右/底栏状态 class 和尺寸变量
  const hasRight = layout.right.length > 0;
  const hasBottom = layout.bottom.length > 0;
  document.body.classList.toggle('side-off', layout.sideCollapsed);
  const sideToggle = $('#sideToggle');
  const sideLabel = layout.sideCollapsed ? '展开侧栏' : '收起侧栏';
  sideToggle.setAttribute('aria-expanded', !layout.sideCollapsed);
  sideToggle.setAttribute('aria-label', sideLabel);
  sideToggle.title = `${sideLabel}（⌘B）`;
  document.body.classList.toggle('dock-right-on', hasRight);
  document.body.classList.toggle('dock-right-collapsed', hasRight && layout.rightCollapsed);
  document.body.classList.toggle('dock-bottom-on', hasBottom);
  document.body.classList.toggle('dock-bottom-collapsed', hasBottom && layout.bottomCollapsed);

  const rightDock = $('#dockRight'), rightGrip = $('#rightGrip');
  const bottomDock = $('#dockBottom'), bottomGrip = $('#bottomGrip');
  if (rightDock) rightDock.hidden = !hasRight;
  if (rightGrip) rightGrip.hidden = !hasRight;
  if (bottomDock) bottomDock.hidden = !hasBottom;
  if (bottomGrip) bottomGrip.hidden = !hasBottom;
  clampLayoutForViewport();

  // 将真实 .view DOM 节点归位到对应容器（仅父节点不同时 appendChild，完整保留滚动条/编辑器/输入框状态）
  const mainBox = $('#mainViews');
  const rightBox = $('#dockRightBody');
  const bottomBox = $('#dockBottomBody');
  const place = (v, box) => {
    const el = $(`#view-${v}`);
    if (el && box && el.parentElement !== box) box.appendChild(el);
  };
  for (const v of layout.main) place(v, mainBox);
  for (const v of AUX_VIEWS) place(v, mainBox);
  place('mail', mainBox);
  renderTiles();
  for (const [id, t] of Object.entries(layout.tiles)) for (const v of t.tabs) place(v, $(`.ws-tile[data-tile="${id}"] .dock-body`));
  for (const v of layout.right) place(v, rightBox);
  for (const v of layout.bottom) place(v, bottomBox);

  document.querySelectorAll('.view').forEach((s) => {
    const v = s.id.replace(/^view-/, '');
    s.classList.toggle('show', nextVis.has(v));
  });

  if (enterSlot) {
    const el = enterSlot === 'right' ? rightDock : (enterSlot === 'bottom' ? bottomDock : null);
    if (el) { el.classList.remove('dock-enter'); void el.offsetWidth; el.classList.add('dock-enter'); }
  }
  if (pulseSlot) pulsePane(pulseSlot);

  renderTabs();
  if (previewTab) $('#tabsBar .active')?.scrollIntoView({ block: 'nearest', inline: 'nearest' });
  if (typeof applyProjMode === 'function' && $('#wfDash')) applyProjMode();

  // 视图生命周期：进入可见时加载，离开可见时清理
  if (prevVis.has('notes') && !nextVis.has('notes') && typeof leaveNotesView === 'function') leaveNotesView();
  if (nextVis.has('task') && !prevVis.has('task')) { renderTasks(); refreshTasks(); }
  if (nextVis.has('taskd') && !prevVis.has('taskd')) renderTaskDetail();
  if (nextVis.has('notes') && !prevVis.has('notes') && typeof renderNotes === 'function') renderNotes();
  else if (nextVis.has('notes')) remeasureNotes();
  if (nextVis.has('board') && !prevVis.has('board') && typeof renderBoard === 'function') renderBoard();
  if (nextVis.has('wall') && !prevVis.has('wall')) { renderWall(); refreshScreens(); }
  if (!nextVis.has('wall') && prevVis.has('wall')) refreshScreens();
  if (nextVis.has('accounts') && !prevVis.has('accounts') && typeof renderAccounts === 'function') renderAccounts();
  if (nextVis.has('decisions') && !prevVis.has('decisions') && typeof renderDecisions === 'function') renderDecisions();
  if (nextVis.has('budget') && !prevVis.has('budget') && typeof renderBudget === 'function') renderBudget();
  if (nextVis.has('library') && !prevVis.has('library') && typeof renderLibrary === 'function') renderLibrary();
  if (nextVis.has('selfiter') && !prevVis.has('selfiter') && typeof renderSelfIter === 'function') renderSelfIter();
  if (nextVis.has('schedules') && !prevVis.has('schedules') && typeof renderSchedules === 'function') renderSchedules();
  if (nextVis.has('chat') && !prevVis.has('chat')) {
    if (typeof syncToBottom === 'function') requestAnimationFrame(syncToBottom);
  }
  if ($('#layoutPop')) $('#layoutPop').innerHTML = layoutPopHtml();
  syncPreviewTab();
  followWins();
}

function openAddBotWhenReady(fid, tries = 0) {           // 网关侧栏「+ 添加 bot」深链进来：数据到了就弹添加框
  if (filmOf(fid)) return addBotModal(chFilmOf(fid));
  if (tries < 20) setTimeout(() => openAddBotWhenReady(fid, tries + 1), 500);
}
function go(ch, focus, fromHash) {
  if (PANE_EMBED && ch !== current && !fromHash) return toParent('pane:open', { ch, focus });      // 小窗口只看自己这一个，别的在主区打开
  if (focus === 'addbot') { focus = null; setTimeout(() => openAddBotWhenReady(ch), 50); }
  if (ch !== current) { $('#input').value = drafts[ch] || ''; autosize(); closeSlash(); }
  if (!focus && !fromHash) { const u = unreadList(ch)[0]; if (u) focus = `m-${u.id}`; }   // 有未读就停在第一条未读
  const switched = ch !== current;
  current = ch; focusEl = focus || null;
  save('mashu.channel', current);
  if (switched) { detailData = null; setTimeout(pollDetail, 0); }
  if (focus && /^raised-/.test(focus)) {
    const rid = Number(focus.split('-')[1]);
    if (reports[rid] && reports[rid].status === 'open' && reports[rid].holder !== 'executive') expanded.add(rid);
  }
  delete docsCache[current];
  ensureViewVisible('chat', true);
  renderAll(!focus);
  refreshReports();
  if (!fromHash) pushHash();
  gwNavNotify();
  if (focus) flashTo(focus);
  else if (!isMobile()) $('#input').focus();   // 手机上切会话不自动弹键盘
}
function flashTo(id, tries = 0) {
  const el = document.getElementById(id);
  if (!el) { if (tries < 10) setTimeout(() => flashTo(id, tries + 1), 150); return; }
  el.scrollIntoView({ block: 'center' });
  el.classList.remove('flash'); void el.offsetWidth; el.classList.add('flash');
  const input = el.querySelector('input');
  if (input) input.focus({ preventScroll: true });
}
function hashOf() {
  if (['task', 'taskd'].includes(view)) return `#/task/${encodeURIComponent(current)}${taskDetailNum ? '/T' + taskDetailNum : ''}`;
  return `#/${view}/${encodeURIComponent(current)}${focusEl ? '/' + focusEl : ''}`;
}
function pushHash() { if (location.hash !== hashOf()) history[PANE ? 'replaceState' : 'pushState'](null, '', hashOf()); }
function readHash() {
  const m = location.hash.match(/^#\/(\w+)\/([^/]+)(?:\/(.+))?$/);
  return m ? { view: m[1], channel: decodeURIComponent(m[2]), focus: m[3] || null } : null;
}
window.addEventListener('popstate', () => {
  const h = readHash();
  if (!h) return;
  if (h.view === 'task') { current = h.channel; return taskFromHash(h.focus); }
  if (h.view !== 'chat') { current = h.channel; setView(h.view, true); renderAll(); gwNavNotify(); return; }
  go(h.channel, h.focus, true);
});
function nextPending(afterId) {
  const list = state.inbox || [];
  if (!list.length && taskNeeds()) return setView('task');
  if (!list.length) return toast('没有待您处理的事了');
  const i = list.findIndex((r) => r.id > (afterId || 0));
  const r = list[i >= 0 ? i : 0];
  go(reportCh(r), `card-${r.id}`);
}
function setView(v, noHash) {
  if (v === 'mail') v = 'chat';
  if (previewTab) closeLayoutPop();
  uiTrack('view', v);
  const slot = slotOfView(v);
  layout = layoutActivate(layout, v);
  applyLayout({ noHash, pulseSlot: slot !== 'main' ? slot : null });
}

// ---------- 标签页角标与停靠栏头部 ----------
function viewBadgeHtml(v) {
  if (v === 'task') return taskNeeds() ? ` <span class="badge gold">${taskNeeds()}</span>` : '';
  if (v === 'chat') {
    const n = (state.inbox || []).length;
    return n ? ` <span class="badge gold">${n}</span>` : '';
  }
  if (v === 'decisions') {
    const d = state.decisions_pending || 0;
    return d ? ` <span class="badge dim">${d}</span>` : '';
  }
  if (v === 'selfiter') {
    const p = state.self_iterate_pending || 0;
    return p ? ` <span class="badge gold">${p}</span>` : '';
  }
  return '';
}

function renderDockHeader(slot) {
  const head = $(`.dock-head[data-dock-head="${slot}"]`);
  if (!head) return;
  const list = slotTabs(layout, slot);
  const active = slotActive(layout, slot);
  const tabsHtml = list.map((v) => {
    const m = viewMeta(v);
    return `<button class="dock-tab${v === active ? ' active' : ''}" data-dock-tab="${esc(v)}" data-slot="${slot}" draggable="false" title="${esc(m.label)}（拖动可以换到任意位置）">${icon('grip', 11, 'drag-grip')}${m.dot ? sdot(m.dot) : icon(m.ic, 14)}<span>${esc(m.label)}</span>${viewBadgeHtml(v)}<span class="dt-x" ${wins[v] ? `data-win-close="${esc(v)}" title="关闭窗口"` : v === 'taskd' ? 'data-task-close title="关闭详情"' : `data-undock="${esc(v)}" title="放回顶部标签栏"`}>×</span></button>`;
  }).join('');
  const otherSlot = slot === 'right' ? 'bottom' : 'right';
  const otherLabel = slot === 'right' ? '移到底部' : '移到右侧';
  const otherIc = slot === 'right' ? 'panel-bottom' : 'panel';
  const tile = isTile(slot), float = !!layout.tiles[slot]?.rect;
  const add = `<button class="dock-act" data-win-add="${slot}" title="在这里开一个窗口">${icon('plus', 13)}</button>${wins[active] ? `<button class="dock-act" data-win-pop="${esc(active)}" title="弹出成单独的浏览器窗口">${icon('arrow-ur', 13)}</button>` : ''}`;
  const actsHtml = tile ? `<div class="dock-acts">${add}
    <button class="dock-act" data-win-float="${slot}" title="${float ? '放回格子里' : '变成浮动窗口'}">${icon(float ? 'layout' : 'columns', 13)}</button>
    <button class="dock-act" data-undock-focus="${esc(active || '')}" title="放到主区全屏看">${icon('fullscreen', 13)}</button></div>` : `<div class="dock-acts">${add}
    <button class="dock-act" data-dock-swap="${slot}" title="与主区互换位置">${icon('swap', 13)}</button>
    <button class="dock-act" data-dock-move="${esc(active || '')}" data-to-slot="${otherSlot}" title="${otherLabel}">${icon(otherIc, 13)}</button>
    <button class="dock-act" data-undock-focus="${esc(active || '')}" title="回到主区全屏查看">${icon('undock', 13)}</button>
    <button class="dock-act" data-dock-collapse="${slot}" title="${slot === 'right' ? '收起右侧栏（⌘\\）' : '收起底部栏'}">${icon(slot === 'right' ? 'chev-r' : 'chev-d', 14)}</button>
  </div>`;
  const full = `<div class="dock-tabs" data-dock-tabs="${slot}">${tabsHtml}</div>${actsHtml}`;
  if (head._html !== full) { head.innerHTML = full; head._html = full; }
}

function renderTabs() {
  const bar = $('#tabsBar');
  if (bar) {
    // 保留或重建 #tabsBar 按钮顺序，尽量复用节点以保持动画流畅
    const existing = {};
    bar.querySelectorAll('button[data-view]').forEach((b) => { existing[b.dataset.view] = b; });
    const want = layout.main;
    const curOrder = [...bar.querySelectorAll('button[data-view]')].map((b) => b.dataset.view);
    const orderChanged = curOrder.length !== want.length || curOrder.some((v, i) => v !== want[i]);
    if (orderChanged) {
      for (const b of Object.values(existing)) {
        if (!want.includes(b.dataset.view)) b.remove();
      }
      for (const v of want) {
        let b = existing[v];
        if (!b) {
          b = document.createElement('button');
          b.dataset.view = v;
        }
        bar.appendChild(b);
      }
    }
    for (const v of want) {
      const b = bar.querySelector(`button[data-view="${v}"]`);
      if (!b) continue;
      const m = viewMeta(v);
      b.draggable = false;
      b.classList.toggle('active', layout.mainActive === v);
      b.title = `${m.label}（可拖动排序，或拖到任意位置分屏）`;
      const h = `${icon('grip', 11, 'drag-grip')}${m.dot ? sdot(m.dot) : icon(m.ic, 16)}<span>${esc(m.label)}</span>${viewBadgeHtml(v)}${wins[v] ? `<span class="dt-x" data-win-close="${esc(v)}" title="关闭窗口">×</span>` : ''}`;
      if (b._html !== h) { b.innerHTML = h; b._html = h; }
    }
  }
  $('#mMenuDot').hidden = !(state.inbox || []).length && !taskNeeds();
  for (const x of allSlots(layout)) if (x !== 'main') renderDockHeader(x);
  const lb = $('[data-layout-menu]');
  if (lb) lb.classList.toggle('active', layout.right.length > 0 || layout.bottom.length > 0 || Object.keys(layout.tiles).length > 0);
  gwHeadNotify();
  requestAnimationFrame(moveTabInd);
}
function moveTabInd() {
  const bar = $('#tabsBar');
  if (!bar) return;
  let ind = bar.querySelector('.tab-ind');
  if (!ind) { ind = document.createElement('i'); ind.className = 'tab-ind'; bar.prepend(ind); }
  const b = bar.querySelector('button.active');
  if (!b) { ind.style.opacity = 0; return; }
  ind.style.opacity = 1;
  ind.style.left = `${b.offsetLeft}px`;
  ind.style.width = `${b.offsetWidth}px`;
  // 手机：标签栏横向滑动，当前标签自动滚到可见位置
  if (isMobile() && bar.scrollWidth > bar.clientWidth && b._seenActive !== layout.mainActive + bar.clientWidth) {
    b._seenActive = layout.mainActive + bar.clientWidth;
    bar.scrollTo({ left: Math.max(0, b.offsetLeft - (bar.clientWidth - b.offsetWidth) / 2), behavior: 'smooth' });
  }
}

// ---------- Task：机主的 Task 列表和详情 ----------
// 列表里每件一行；等你处理的排最前，在这一行里就能拍板或验收。外观全部用现有的卡片、胶囊、选项和折叠。
let taskHome = null, taskErr = '', taskOffUntil = 0;     // taskOffUntil：后台还没有这组接口时，一分钟内不再问
let taskOpen = null;                                     // 展开哪一件：null = 默认第一件，'' = 都收起
let taskSettled = null, taskTimer = null;                // 刚处理完、还停在原位的那一件
let taskOrder = null, taskSorting = false, taskBy = load('mashu.task.by', 'mine');
let taskDetailNum = 0, taskDetail = null, taskDetailErr = '', taskShot = 0;
let taskRec = { q: '', items: null, next: null, total: 0 }, taskProps = null, taskFresh = '';
const taskPick = {}, taskWhy = {}, taskFail = {}, taskBusy = new Set(), taskFlight = new Map(), taskKeys = new Map();
const taskKey = () => (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`);
const taskLead = (s) => (/^[《「『“（【]/.test(s || '') ? ' tk-lead' : '');     // 《 开头的标题往回收半个字，和别的行左边对齐
const taskAgo = (t) => ago(typeof t === 'number' ? t : Date.parse(t) / 1000);
const taskBotCh = (b) => (!b || b.id === 'mashu' ? MAIN : b.channel || state.films.flatMap(botsOf).find((x) => x.id === b.id || x.name === b.name)?.channel || `bot:${b.id}`);
const taskAskKind = (it) => it.ask?.kind || (it.ask?.options?.length ? 'choose' : 'accept');
const taskOwner = (it) => { const w = it.workspace?.title, b = it.bot?.name || ''; return w && w !== b ? `${w} · ${b}` : b; };
let taskAllNeeds = false;
function taskNeeds() { return taskHome ? taskHome.needs_you.length + (taskHome.needs_you_more || 0) + (taskHome.proposals?.length ? 1 : 0) : 0; }
function taskById(id) { return [...(taskHome?.needs_you || []), ...(taskHome?.tasks || []), taskDetail].find((x) => x && x.id === id); }

async function refreshTasks(force) {
  if (!force && Date.now() < taskOffUntil) return;
  try {
    const h = await api('/api/home', undefined, 12000);
    if (!Array.isArray(h?.needs_you)) throw Object.assign(new Error('后台还没有接上 Task。'), { status: 404 });      // 回了个空壳也当没有，别让整页停在半路
    for (const k of ['tasks', 'parked', 'done_today', 'proposals']) h[k] = Array.isArray(h[k]) ? h[k] : [];
    if (taskAllNeeds && h.needs_you_more) { const all = await api('/api/items?status=needs_you&limit=100', undefined, 12000), have = new Set(h.needs_you.map((x) => x.id)); h.needs_you.push(...all.items.filter((x) => !have.has(x.id))); h.needs_you_more = 0; }
    taskHome = h; taskErr = '';
  }
  catch (e) { if (e.status === 404) taskOffUntil = Date.now() + 60000; taskErr = e.status === 404 ? '后台还没有接上 Task。' : e.message; }
  renderTasks(); renderTabs();
}
// 同一件、同一版本、同一个动作只有一个防重复键：连点直接返回还没回来的那次；断网重试沿用原键，后台不会做两遍
function taskAct(it, action, extra = {}) {
  const slot = [it.id, it.version, action, it.ask?.id || '', extra.option || '', extra.status || '', extra.before ?? ''].join('|');
  if (taskFlight.has(slot)) return taskFlight.get(slot);
  if (!taskKeys.has(slot)) taskKeys.set(slot, taskKey());
  const p = api(`/api/items/${encodeURIComponent(it.id)}/action`, { action, version: it.version, key: taskKeys.get(slot), ...extra })
    .then((r) => { taskKeys.delete(slot); return r; }).finally(() => taskFlight.delete(slot));
  taskFlight.set(slot, p);
  return p;
}
async function taskSubmit(id, action) {
  const it = taskById(id);
  if (!it || !it.ask || taskBusy.has(id)) return;
  const option = taskPick[id] || it.ask.recommended || it.ask.options?.[0]?.id, why = (taskWhy[id] || '').trim();
  if ((action === 'return' || action === 'answer' && !it.ask.options?.length) && !why) return;
  taskBusy.add(id); delete taskFail[id]; paintTask();
  try {
    await taskAct(it, action, action === 'answer' ? (it.ask.options?.length ? { option } : { text: why }) : action === 'return' ? { text: why } : {});
    const label = it.ask.options?.find((o) => o.id === option)?.label;
    delete taskWhy[id]; delete taskPick[id];
    const at = (taskHome?.needs_you || []).findIndex((x) => x.id === id);
    if (at >= 0) {
      taskSettled = { id, at, item: it, text: action === 'answer' ? `已定：${label || why}` : action === 'accept' ? '验收通过' : '已退回，会按你说的改' };
      taskOpen = id; clearTimeout(taskTimer); taskTimer = setTimeout(taskAdvance, 1700);
    }
  } catch (e) {
    if (e.status === 409) toast('这件 Task 刚更新过，请再看一眼');
    else taskFail[id] = e.status ? e.message : '没发出去，网络断了一下。再点一次就行，不会重复提交。';
  } finally { taskBusy.delete(id); }
  await Promise.all([refreshTasks(true), taskDetail?.id === id ? loadTaskDetail() : null]);
}
function taskAdvance() {
  clearTimeout(taskTimer);
  const inList = $('#tkList')?.contains(document.activeElement);
  taskSettled = null; taskOpen = null; renderTasks();
  if (inList || document.activeElement === document.body) $('#tkList .tk-line')?.focus({ preventScroll: true });
}

// ---- 一行一件：类型、标题、一句进展、走到哪、谁负责、几个 worker 在跑、状态 ----
function taskTag(it) { return `<span class="tag ${{ media: 'k-gate', choice: 'k-ask', track: 'k-confirm', report: 'k-note' }[it.layout] || ''}">${esc(it.type_label || 'Task')}</span>`; }
function taskPill(it) {
  if (it.status === 'needs_you') return !it.ask ? '<span class="pill st-answer">等你看</span>' : taskAskKind(it) === 'accept' ? '<span class="pill st-approve">待验收</span>' : '<span class="pill st-answer">待拍板</span>';
  if (it.status === 'planned') return '<span class="pill st-off">先放着</span>';
  if (it.status === 'canceled') return '<span class="pill st-off">已取消</span>';
  return pill({ working: 'busy', waiting: 'wait', done: 'done' }[it.status] || 'idle');
}
function taskViewHtml(it) {                 // 这一格按类型变样：成品给小图，工单和功能给走到哪步，发版给进度，提醒什么都不放
  const p = it.progress;
  if (it.layout === 'media' && it.cover?.src) return `<img class="tk-thumb" loading="lazy" src="${esc(blobUrl(it.cover.src))}" alt="${esc(it.cover.alt || '')}">`;
  if (p?.steps?.length) return `<span class="tk-stage">${esc(p.steps[Math.min(p.done, p.steps.length - 1)])}</span><span class="segbar">${p.steps.map((s, i) => `<i class="${i < p.done ? 'done' : i === p.done ? 'doing' : ''}" title="${esc(s)}"></i>`).join('')}</span>`;
  if (p?.total) return `<span class="tk-stage">${p.done}/${p.total}</span><span class="vd-bar"><i style="width:${Math.round((p.done / p.total) * 100)}%"></i></span>`;
  return '';
}
function taskRowHtml(it, { grip = false, quiet = false } = {}) {
  const run = it.workers_running || 0;
  return `<div class="tk-row${taskFresh === it.id ? ' flash' : ''}" data-tk="${esc(it.id)}">${grip ? `<button type="button" class="tk-grip" data-tk-grip="${esc(it.id)}" aria-label="移动「${esc(it.title)}」，按上下方向键" title="拖动排序">${icon('grip', 14)}</button>` : ''}
    <button type="button" class="tk-line${taskDetailNum === it.num ? ' active' : ''}" data-task="${it.num}" title="${esc(it.title)}">
      ${taskTag(it)}<span class="tk-t${taskLead(it.title)}${it.unseen ? ' new' : ''}">${esc(it.title)}</span>
      <span class="tk-now" title="${esc(it.headline)}">${run && !quiet ? '<span class="dots"><i></i><i></i><i></i></span>' : ''}<span>${esc(it.headline)}</span></span>
      <span class="tk-v">${quiet ? '' : taskViewHtml(it)}</span><span class="tk-by" title="${esc(taskOwner(it))}">${esc(it.bot?.name || '')}</span>
      <span class="tk-n">${run && !quiet ? `${run} 在跑` : ''}</span>${taskPill(it)}</button></div>`;
}
function taskAskHtml(it) {
  if (!it.ask) return `<p class="hint">${esc(it.headline || '')}</p>`;
  const ask = it.ask, busy = taskBusy.has(it.id), off = busy ? 'disabled' : '', fail = taskFail[it.id];
  const q = `<div class="q-title">${esc(ask.question)}${ask.merged > 1 ? ` <span class="tag">${ask.merged} 条合并</span>` : ''}</div>`;
  let body = '';
  if (taskAskKind(it) === 'choose' && !ask.options?.length) {
    body = `<div class="acts reject"><input data-tk-why="${esc(it.id)}" value="${esc(taskWhy[it.id] || '')}" placeholder="写你的回答" ${off}><button type="button" class="btn primary" data-tk-do="answer" data-id="${esc(it.id)}" ${busy || !(taskWhy[it.id] || '').trim() ? 'disabled' : ''}>${busy ? '正在提交…' : '回答'}</button></div>`;
  } else if (taskAskKind(it) === 'choose') {
    const on = taskPick[it.id] || ask.recommended || ask.options[0].id, label = ask.options.find((o) => o.id === on)?.label || '';
    body = `<div class="q-opts" role="radiogroup" aria-label="${esc(ask.question)}">${ask.options.map((o) => `<button type="button" role="radio" aria-checked="${o.id === on}" class="q-opt${o.id === on ? ' on' : ''}${o.id === ask.recommended ? ' rec' : ''}" data-tk-pick="${esc(it.id)}" data-opt="${esc(o.id)}" ${off}>
        <span class="q-opt-t">${o.id === ask.recommended ? icon('star', 12) : ''}${esc(o.label)}</span>${o.note ? `<span class="q-opt-d">${esc(o.note)}</span>` : ''}</button>`).join('')}</div>
      ${ask.why ? `<div class="rec-line">${icon('star', 13)}推荐理由：${esc(ask.why)}</div>` : ''}
      <div class="acts"><button type="button" class="btn primary" data-tk-do="answer" data-id="${esc(it.id)}" ${off}>${busy ? '正在提交…' : `就定「${esc(firstLine(label, 14))}」`}</button><button type="button" class="btn" data-tk-talk="${it.num}" ${off}>先聊聊</button></div>`;
  } else if (taskWhy[it.id] !== undefined) {
    body = `<div class="acts reject"><input data-tk-why="${esc(it.id)}" value="${esc(taskWhy[it.id])}" placeholder="哪里要改？例如：第 3 幕人物太靠边" ${off}>
      <button type="button" class="btn primary" data-tk-do="return" data-id="${esc(it.id)}" ${busy || !taskWhy[it.id].trim() ? 'disabled' : ''}>${busy ? '正在提交…' : '退回修改'}</button><button type="button" class="btn" data-tk-unwhy="${esc(it.id)}" ${off}>取消</button></div>`;
  } else {
    body = `<div class="acts"><button type="button" class="btn primary" data-tk-do="accept" data-id="${esc(it.id)}" ${off}>${busy ? '正在提交…' : `${icon('check', 14)}验收通过`}</button><button type="button" class="btn" data-tk-return="${esc(it.id)}" ${off}>退回修改</button></div>`;
  }
  return `<div class="tk-ask" aria-busy="${busy}">${q}${body}${fail ? `<div class="done-line bad" role="alert">${esc(fail)}</div>` : ''}</div>`;
}
function taskNeedHtml(it, open) {
  if (taskSettled?.id === it.id) return `<div class="tk-row settled"><div class="done-line ok" role="status">${icon('check-c', 16)}<b>${esc(taskSettled.text)}</b><span class="tk-t${taskLead(it.title)}">${esc(it.title)}</span></div><button type="button" class="btn small" data-tk-next>下一件</button></div>`;
  const cover = it.cover?.src;
  return `<div class="tk-row need${open ? ' open' : ''}" data-tk="${esc(it.id)}"><button type="button" class="tk-line" data-tk-open="${esc(it.id)}" aria-expanded="${open}">
      ${taskTag(it)}<span class="tk-t${taskLead(it.title)} new">${esc(it.title)}</span><span class="tk-now"><span>${esc(open || !it.ask ? it.headline : it.ask.question)}</span></span><span class="tk-by" title="${esc(taskOwner(it))}">${esc(it.bot?.name || '')}</span>${taskPill(it)}</button>
    ${open ? `<div class="tk-body${cover ? ' has-pic' : ''}">${cover ? `<div class="tk-cover" data-tk-cover="${it.num}">${imgHtml(cover, it.cover.alt)}${it.media_count > 1 ? `<span class="tag">共 ${it.media_count} 张</span>` : ''}</div>` : ''}
      <div class="tk-main">${taskAskHtml(it)}</div><a class="card-go" data-task="${it.num}">详情${icon('arrow-r', 13)}</a></div>` : ''}</div>`;
}
// bot 不能自己往列表里加。它们的提议由麻薯合成一条，你点头才进来
function taskPropsHtml(list, open) {
  const on = taskProps || list.map((p) => p.id), busy = taskBusy.has('props');
  return `<div class="tk-row need${open ? ' open' : ''}"><button type="button" class="tk-line" data-tk-open="props" aria-expanded="${open}"><span class="tag">提议</span><span class="tk-t new">麻薯提议加 ${list.length} 件 Task</span><span class="tk-now"><span>你点头才会进列表</span></span><span class="tk-by">麻薯</span><span class="pill st-answer">待挑选</span></button>
    ${open ? `<div class="tk-body"><div class="tk-main">${list.map((p) => `<label class="tk-prop"><input type="checkbox" data-tk-prop="${esc(p.id)}" ${on.includes(p.id) ? 'checked' : ''} ${busy ? 'disabled' : ''}><span><b>${esc(p.title)}</b><small>${esc(p.from)}：${esc(p.why)}</small></span></label>`).join('')}
      <div class="acts"><button type="button" class="btn primary" data-tk-props="yes" ${busy || !on.length ? 'disabled' : ''}>${busy ? '正在提交…' : `加进列表（${on.length}）`}</button><button type="button" class="btn" data-tk-props="no" ${busy ? 'disabled' : ''}>都不加</button></div></div></div>` : ''}</div>`;
}
function taskFold(key, name, body) { return `<details class="chat-fold page-fold" data-dkey="${key}" ${detailsOpen(key)}><summary>${icon('chev-r', 14)}${name}</summary>${body}</details>`; }
function taskRecHtml() {
  const r = taskRec;
  return `<div class="side-tools tk-find"><input type="search" data-tk-find value="${esc(r.q)}" placeholder="搜标题、编号或 bot" aria-label="搜全部记录" autocomplete="off"></div>
    ${!r.items ? '<p class="hint">正在取…</p>' : r.items.length ? `<div class="tk-box">${r.items.map((it) => taskRowHtml(it, { quiet: true })).join('')}</div>${r.next ? `<button type="button" class="btn small" data-tk-more>再显示 60 件，还有 ${r.total - r.items.length} 件</button>` : ''}` : '<p class="hint">没有找到。换个词试试。</p>'}`;
}
function taskListHtml() {
  const h = taskHome;
  if (!h) return `<div class="empty">${taskErr ? `${esc(taskErr)}<br><button type="button" class="btn" data-tk-retry>再试一次</button>` : '正在取 Task…'}</div>`;
  const props = h.proposals || [];
  let needs = h.needs_you;
  if (taskSettled) { needs = needs.filter((x) => x.id !== taskSettled.id); needs = [...needs.slice(0, taskSettled.at), taskSettled.item, ...needs.slice(taskSettled.at)]; }     // 处理完先停在原位给反馈
  const cur = taskOpen === null ? needs[0]?.id || (props.length ? 'props' : '') : taskOpen, n = taskNeeds();
  const tasks = taskOrder ? taskOrder.map((id) => h.tasks.find((t) => t.id === id)).filter(Boolean) : h.tasks;
  const top = (id) => h.groups.find((g) => g.id === id)?.parent || id;
  const rest = !tasks.length ? '<p class="hint">列表是空的。在上面写一句话，或者直接跟麻薯说。</p>'
    : taskBy === 'group' ? h.groups.filter((g) => !g.parent).map((g) => { const mine = tasks.filter((t) => top(t.group) === g.id); return mine.length ? `<div class="group-title">${esc(g.title)}</div><div class="tk-box">${mine.map((t) => taskRowHtml(t)).join('')}</div>` : ''; }).join('')
    : `<div class="tk-box${taskSorting ? ' sorting' : ''}" id="tkSort">${tasks.map((t) => taskRowHtml(t, { grip: true })).join('')}</div>`;
  const working = state.films.flatMap((f) => botsOf(f).map((b) => [b, f.sequences.filter((s) => botOfSeq(f, s) === b.id && ['busy', 'waiting', 'peer', 'queued'].includes(SEQ_ST[s.status])).map((s) => `<button type="button" class="tk-line wk" data-go="${esc(seqCh(f, s))}">${sdot(SEQ_ST[s.status])}<span class="tk-t">${esc(s.title)}</span><span class="tk-now"><span>${esc(s.detail || '')}</span></span></button>`)])).filter(([, l]) => l.length);
  const run = working.reduce((x, [, l]) => x + l.length, 0);
  return `${n || taskSettled ? `<h3>等你处理${n ? ` <span class="badge gold">${n}</span>` : ''}</h3><div class="tk-box hot">${needs.map((it) => taskNeedHtml(it, it.id === cur)).join('')}${props.length ? taskPropsHtml(props, cur === 'props') : ''}${h.needs_you_more ? `<div class="tk-row"><button type="button" class="tk-line more" data-tk-needs>还有 ${h.needs_you_more} 件，点开全看</button></div>` : ''}</div>`
      : `<div class="tk-clear">${icon('check-c', 16)}没有等你的事。有要你定的，会排在这里。</div>`}
    <div class="tk-h"><h3>在推进 <span class="fc">${tasks.length}</span></h3>${taskBy !== 'group' && tasks.length > 1 ? `<button type="button" class="btn small tk-sort" data-tk-sorting aria-pressed="${taskSorting}">${taskSorting ? '排好了' : '排序'}</button>` : ''}
      <div class="seg" role="group" aria-label="怎么排">${[['mine', '我的顺序'], ['group', '按范围']].map(([k, t]) => `<button type="button" class="${taskBy === k ? 'active' : ''}" data-tk-by="${k}" aria-pressed="${taskBy === k}">${t}</button>`).join('')}</div></div>${rest}
    ${run ? taskFold('tk-run', `${run} 个 worker 在干活`, working.map(([b, l]) => `<div class="group-title">${esc(b.name)}</div><div class="tk-box">${l.join('')}</div>`).join('')) : ''}
    ${h.done_today.length ? taskFold('tk-done', `今天做完 ${h.done_today.length} 件`, `<div class="tk-box">${h.done_today.map((t) => taskRowHtml(t, { quiet: true })).join('')}</div>`) : ''}
    ${h.parked.length ? taskFold('tk-parked', `先放着 ${h.parked.length} 件`, `<div class="tk-box">${h.parked.map((t) => taskRowHtml(t, { quiet: true })).join('')}</div>`) : ''}
    ${taskFold('tk-all', `全部记录 ${h.total} 件`, taskRecHtml())}`;
}
let taskComposing = false;     // 正在用输入法打字时不重画，免得打断
function taskPaint(el, html) {
  if (el._html === html || (taskComposing && el.contains(document.activeElement))) return;
  const a = document.activeElement, keep = el.contains(a) && a.matches('input:not([type=checkbox])') ? [Object.keys(a.dataset)[0], a.selectionStart] : null, hold = el.contains(a) && !keep ? Object.entries(a.dataset).slice(0, 3) : null;
  el.innerHTML = html; el._html = html;
  const attr = (k) => `data-${k.replace(/[A-Z]/g, (c) => `-${c.toLowerCase()}`)}`;
  if (keep) { const i = el.querySelector(`[${attr(keep[0])}]`); if (i) { i.focus({ preventScroll: true }); i.setSelectionRange(keep[1], keep[1]); } }
  else if (hold?.length) el.querySelector(hold.map(([k, v]) => `[${attr(k)}="${CSS.escape(v)}"]`).join(''))?.focus({ preventScroll: true });
}
function renderTasks() {
  const box = $('#view-task');
  if (!isViewVisible('task')) return;
  if (!$('#tkList')) box.innerHTML = `<div class="tk"><div class="tk-brief" id="tkBrief" data-go="${MAIN}" title="跟麻薯聊"></div>
    <form class="tk-add" id="tkAdd"><input id="tkInput" placeholder="写一句话，加一件 Task…" aria-label="加一件 Task" maxlength="200" autocomplete="off" enterkeyhint="done"><button type="submit" class="btn primary">${icon('plus', 14)}加进列表</button></form><div id="tkList"></div></div>`;
  const brief = taskHome?.manager?.brief?.text;
  taskPaint($('#tkBrief'), brief ? `${deviceAvatar()}<span>${esc(brief)}</span>` : '');
  $('#tkBrief').hidden = !brief;
  if (!taskDrag) taskPaint($('#tkList'), taskListHtml());
}
function paintTask() { renderTasks(); renderTaskDetail(); }

// ---- 详情：优先放右侧停靠栏；手机上整页打开 ----
function openTaskDetail(num, silent) {
  const slot = isMobile() ? 'main' : 'right';
  if (!$('#view-taskd')) { const el = document.createElement('section'); el.id = 'view-taskd'; el.className = 'view scroll'; $('#mainViews').append(el); }
  if (!CORE_VIEWS.includes('taskd')) { CORE_VIEWS.push('taskd'); layout[slot].push('taskd'); }
  if (taskDetailNum !== num) { taskDetailNum = num; taskDetail = null; taskDetailErr = ''; taskShot = 0; }
  layout = layoutDock(layout, 'taskd', isMobile() ? 'main' : slotOfView('taskd') === 'main' && !isMobile() ? 'right' : slotOfView('taskd'));
  if (!silent) { applyLayout({ noHash: true }); pushHash(); }
  renderTasks(); loadTaskDetail();
}
function closeTaskDetail(silent) {
  if (!taskDetailNum) return;
  taskDetailNum = 0; taskDetail = null;
  const full = layout.mainActive === 'taskd';
  layout = layoutRemove(layout, 'taskd');
  CORE_VIEWS.splice(CORE_VIEWS.indexOf('taskd'), 1);
  if (full) layout.mainActive = 'task';
  $('#view-taskd')?.remove();
  applyLayout({ noHash: true });
  if (!silent) pushHash();
  renderTasks();
}
function taskFromHash(focus) {
  const num = /^T\d+$/.test(focus || '') ? Number(focus.slice(1)) : 0;
  if (num) { if (!isMobile()) layout = layoutActivate(layout, 'task'); openTaskDetail(num, true); applyLayout({ noHash: true }); } else { closeTaskDetail(true); setView('task', true); }
}
async function loadTaskDetail() {
  const num = taskDetailNum;
  try { const d = await api(`/api/items/${num}`, undefined, 12000); if (num !== taskDetailNum) return; taskDetail = d; taskDetailErr = ''; }
  catch (e) { if (num !== taskDetailNum) return; taskDetailErr = e.status === 404 ? `没有 #${num} 这件 Task，可能已经合并到别的 Task。` : e.message; }
  renderTaskDetail();
}
const TASK_BLOCK = {
  text: (b) => `<div class="md-body">${md(b.text)}</div>`,
  facts: (b) => b.items.map((f) => `<div class="kv tk-kv"><span class="k">${esc(f.label)}</span><span class="v">${esc(f.value)}</span></div>`).join(''),
  checklist: (b) => b.items.map((c) => `<div class="ac-row ${c.done ? 'ok' : 'no'}">${icon(c.done ? 'check' : 'circle', 13)}${esc(c.text)}</div>`).join(''),
  link: (b) => `<a class="btn tk-link" href="${/^(https?:|\/)/i.test(b.href || '') ? esc(b.href) : '#'}" target="_blank" rel="noopener">${icon('arrow-ur', 14)}<span>${esc(b.text || b.href)}</span></a>${b.note ? `<div class="hint-inline">${esc(b.note)}</div>` : ''}`,
  table: (b) => `<div class="tk-table"><table><thead><tr>${b.columns.map((c) => `<th>${esc(c)}</th>`).join('')}</tr></thead><tbody>${b.rows.map((r) => `<tr>${r.map((c) => `<td>${esc(c)}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`,
  diagram: (b) => `<button type="button" class="tk-mm" data-mm="${esc(b.source)}" data-title="${esc(b.title || '')}" title="点开放大">${mmCache[mmKey(b.source)] || '<span class="hint-inline">正在画图…</span>'}</button>`,
  gallery: (b) => {
    const list = b.items, at = Math.min(taskShot, list.length - 1), it = list[at];
    return it ? `<div data-gallery="${esc(JSON.stringify(list.map((x) => [x.src, x.caption || x.alt || ''])))}"><div class="tk-shot">${imgHtml(it.src, it.alt)}</div><div class="hint-inline">${esc(it.caption || it.alt || '')}</div></div>
      ${list.length > 1 ? `<div class="img-strip tk-strip">${list.map((x, i) => `<button type="button" class="${i === at ? 'on' : ''}" data-tk-shot="${i}" aria-label="第 ${i + 1} 张：${esc(x.caption || x.alt || '')}"><img loading="lazy" src="${esc(blobUrl(x.src))}" alt=""></button>`).join('')}</div>` : ''}` : '';
  },
};
function renderTaskDetail() {
  const box = $('#view-taskd');
  if (!box || !isViewVisible('taskd')) return;
  const back = isMobile() ? `<button type="button" class="btn small tk-back" data-task-close>${icon('chev-l', 13)}Task 列表</button>` : '';
  const d = taskDetail;
  if (!d) return taskPaint(box, `<div class="tkd">${back}<div class="empty">${taskDetailErr ? `${esc(taskDetailErr)}<br><button type="button" class="btn" data-tk-reload>再试一次</button>` : '正在取…'}</div></div>`);
  const step = (s) => `<div class="tk-step ${s.state}">${s.state === 'done' ? icon('check-c', 15) : s.state === 'now' ? (d.status === 'needs_you' ? icon('hand', 15) : icon('loader', 15)) : icon('circle', 15)}<span class="tk-step-t">${esc(s.title)}</span>
    <span class="tk-step-w">${(s.workers || []).map((w) => `<button type="button" data-go="${esc(w.channel || (d.workers || []).find((x) => x.id === w.id)?.channel || taskBotCh(d.bot))}" title="打开「${esc(w.name)}」的对话">${w.name === s.title ? '' : `<b>${esc(w.name)}</b>`}<span>${esc(w.note || '')}</span>${icon('chev-r', 12)}</button>`).join('')}</span></div>`;
  const shelf = ['working', 'waiting', 'planned'].includes(d.status);
  taskPaint(box, `<div class="tkd">${back}
    <div class="card-main"><div class="ch">${taskTag(d)}${taskPill(d)}<span class="rid">#${d.num}</span><span>${esc(taskOwner(d))}</span><span class="time">${esc(taskAgo(d.updated_at))}</span></div>
      <h2 class="${taskLead(d.title).trim()}">${esc(d.title)}</h2><p class="tkd-now">${esc(d.headline)}</p></div>
    ${d.ask ? `<div class="tk-box hot tkd-ask">${taskAskHtml(d)}</div>` : ''}
    ${(d.blocks || []).map((b) => (b.kind === 'question' ? '' : `<section>${b.title ? `<h3>${esc(b.title)}</h3>` : ''}${(TASK_BLOCK[b.kind] || TASK_BLOCK.text)(b)}</section>`)).join('')}
    ${d.done_means ? `<section><h3>怎样算做完</h3><p class="tkd-p">${esc(d.done_means)}</p></section>` : ''}
    <section><h3>步骤和谁在推进</h3><div class="row tkd-bot" data-go="${esc(taskBotCh(d.bot))}" title="打开对话">${d.workspace ? letterAv(d.bot.name, 'av sm') : mashuAv('av sm')}<span class="rt"><b>${esc(d.bot.name)}</b> 负责${d.workers_running ? `，${d.workers_running} 个 worker 在跑` : ''}</span><span class="card-go">对话${icon('arrow-r', 13)}</span></div>
      ${(d.steps || []).map(step).join('')}</section>
    ${(d.events || []).length ? taskFold(`tkd-ev:${d.num}`, `过程 <span class="fold-count">最近 ${d.events.length} 条</span>`, `<ol class="process-events">${d.events.map((e) => `<li><span class="hint-inline">${esc(taskAgo(e.at))} · ${esc(e.who)}</span><div>${esc(e.text)}</div></li>`).join('')}</ol>`) : ''}
    <div class="acts tkd-foot"><button type="button" class="btn" data-tk-talk="${d.num}">${icon('chat', 14)}跟麻薯说这件</button>${shelf ? `<button type="button" class="btn" data-tk-shelf>${d.status === 'planned' ? '拿回列表' : '先放着'}</button>` : ''}</div></div>`);
  drawDiagrams(box);
}
async function taskCover(im) {      // 列表里只有封面，点开时再取这件的全部图
  let list = [];
  try { list = (await api(`/api/items/${im.closest('[data-tk-cover]').dataset.tkCover}`)).blocks.filter((b) => b.kind === 'gallery').flatMap((b) => b.items).map((x) => [x.src, x.caption || x.alt || '']); } catch { /* 取不到就只看封面 */ }
  lightbox(im.dataset.img, list.some((x) => x[0] === im.dataset.img) ? JSON.stringify(list) : '');
}
function taskTalk(num, draft) {
  const it = [...(taskHome?.needs_you || []), ...(taskHome?.tasks || []), taskDetail].find((x) => x && x.num === num);
  drafts[MAIN] = draft || drafts[MAIN] || `关于 #${num}${it ? ` ${it.title}` : ''}：`;
  go(MAIN); $('#input').value = drafts[MAIN]; autosize(); $('#input').focus();
}
// ---- 流程图和思维导图：本地组件，页面里真有图时才加载 ----
const mmCache = {}; let mmReady = null, mmQueue = Promise.resolve(), mmSeq = 0;
const mmKey = (src) => `${document.documentElement.dataset.theme}|${src}`;
function loadMermaid() {
  mmReady ||= new Promise((ok, no) => {
    const s = document.createElement('script'); s.src = MERMAID_SRC; s.onload = () => ok(window.mermaid);
    s.onerror = () => { mmReady = null; no(new Error('图表组件没加载出来')); }; document.head.append(s);
  });
  return mmReady;
}
function drawDiagrams(box) {
  for (const el of box.querySelectorAll('.tk-mm')) {
    const src = el.dataset.mm, key = mmKey(src);
    if (mmCache[key]) continue;
    mmQueue = mmQueue.catch(() => {}).then(async () => {
      const m = await loadMermaid(), css = getComputedStyle(document.documentElement), v = (n) => css.getPropertyValue(n).trim(), tone = {};
      for (let i = 0; i < 12; i++) Object.assign(tone, { [`cScale${i}`]: v('--card-2'), [`cScaleLabel${i}`]: v('--text'), [`cScaleInv${i}`]: v('--line-strong') });
      m.initialize({ startOnLoad: false, securityLevel: 'strict', theme: 'base', fontFamily: v('--sans'), flowchart: { curve: 'basis', padding: 14, htmlLabels: false },
        themeVariables: { darkMode: document.documentElement.dataset.theme === 'dark', background: v('--card'), primaryColor: v('--card-2'), primaryBorderColor: v('--line-strong'), primaryTextColor: v('--text'), secondaryColor: v('--card-2'), tertiaryColor: v('--card'), lineColor: v('--muted'), textColor: v('--text'), edgeLabelBackground: v('--card'), git0: v('--accent'), gitBranchLabel0: '#fff', fontSize: '14px', ...tone } });
      mmCache[key] = (await m.render(`mm${++mmSeq}`, src)).svg;
    }).catch((e) => { mmCache[key] = `<pre>${esc(src)}</pre><span class="hint-inline">这张图画不出来：${esc(firstLine(e.message, 60))}</span>`; }).then(() => renderTaskDetail());
  }
}

// ---- 操作 ----
async function taskAdd(ev) {
  ev.preventDefault();
  const inp = $('#tkInput'), text = inp.value.trim(), btn = ev.target.querySelector('button');
  if (!text || btn.disabled) return;
  if (taskAdd.text !== text) Object.assign(taskAdd, { text, key: taskKey() });
  btn.disabled = true;
  try { const r = await api('/api/items', { text, key: taskAdd.key }); taskAdd.text = ''; inp.value = ''; taskFresh = r.item.id; toast(`加上了 #${r.item.num}，交给${r.item.bot?.name || '麻薯'}`); await refreshTasks(true); setTimeout(() => { taskFresh = ''; }, 3200); }
  catch (e) { toast(e.status ? e.message : '没加上，网络断了一下。内容还在，再按一次回车就行'); }
  finally { btn.disabled = false; }
}
async function taskPropose(yes) {
  const list = taskHome.proposals, on = yes ? taskProps || list.map((p) => p.id) : [];
  if (taskBusy.has('props')) return;
  taskBusy.add('props'); taskPropose.key ||= taskKey(); renderTasks();
  try { await api('/api/proposals', { accept: on, reject: list.map((p) => p.id).filter((id) => !on.includes(id)), key: taskPropose.key }); taskPropose.key = ''; taskProps = null; taskOpen = null; toast(on.length ? `加了 ${on.length} 件 Task` : '都没加'); }
  catch (e) { toast(e.status ? e.message : '没发出去，再点一次就行'); }
  finally { taskBusy.delete('props'); refreshTasks(true); }
}
async function taskShelf() {
  const d = taskDetail, back = d.status === 'planned';
  try { await taskAct(d, 'set_status', { status: back ? 'working' : 'planned' }); toast(back ? '拿回列表了' : '先放着，收到列表底部了'); }
  catch (e) { toast(e.status === 409 ? '刚更新过，再点一次' : '没成功，再点一次'); }
  await Promise.all([refreshTasks(true), loadTaskDetail()]);
}
async function taskMove(id, to) {
  const ids = (taskOrder || taskHome.tasks.map((t) => t.id)), it = taskHome.tasks.find((t) => t.id === id), rest = ids.filter((x) => x !== id), at = Math.max(0, Math.min(rest.length, to));
  taskOrder = [...rest.slice(0, at), id, ...rest.slice(at)]; renderTasks();
  try { await taskAct(it, 'move', { before: rest[at] || null }); await refreshTasks(true); } catch { toast('顺序没存上，再拖一次'); } finally { taskOrder = null; renderTasks(); }
}
async function taskRecords(more) {
  const q = taskRec.q, cur = more ? taskRec.next : '';
  try { const d = await api(`/api/items?status=needs_you,working,waiting,planned,done,canceled&limit=60&q=${encodeURIComponent(q)}${cur ? `&cursor=${encodeURIComponent(cur)}` : ''}`, undefined, 12000); if (q !== taskRec.q) return; taskRec = { q, items: more ? [...taskRec.items, ...d.items] : d.items, next: d.next_cursor, total: Object.values(d.facets?.status || {}).reduce((x, y) => x + y, 0) || d.items.length }; renderTasks(); }
  catch (e) { toast(e.message); }
}
let taskDrag = null;      // 拖动排序：只在抓手上起作用，鼠标和触屏都能用
document.addEventListener('pointerdown', (ev) => {
  const g = ev.target.closest?.('[data-tk-grip]'); if (!g || ev.button) return;
  ev.preventDefault(); g.setPointerCapture(ev.pointerId);
  const rows = [...$('#tkSort').children], from = rows.findIndex((r) => r.dataset.tk === g.dataset.tkGrip);
  taskDrag = { rows, from, to: from, y: ev.clientY, h: rows[from].offsetHeight, tops: rows.map((r) => r.offsetTop) };
  rows[from].classList.add('dragging');
});
document.addEventListener('pointermove', (ev) => {
  const d = taskDrag; if (!d) return;
  const dy = ev.clientY - d.y, mid = d.tops[d.from] + dy + d.h / 2;
  d.to = Math.max(0, d.tops.filter((t, i) => mid > t + d.rows[i].offsetHeight * (i < d.from ? 1 : 0)).length - 1);
  d.rows.forEach((r, i) => { r.style.transform = i === d.from ? `translateY(${dy}px)` : i > d.from && i <= d.to ? `translateY(${-d.h}px)` : i < d.from && i >= d.to ? `translateY(${d.h}px)` : ''; });
});
for (const type of ['pointerup', 'pointercancel']) document.addEventListener(type, () => {
  const d = taskDrag; if (!d) return; taskDrag = null;
  d.rows.forEach((r) => { r.style.transform = ''; r.classList.remove('dragging'); });
  if (type === 'pointerup' && d.to !== d.from) taskMove(d.rows[d.from].dataset.tk, d.to); else renderTasks();
});
document.addEventListener('submit', (ev) => { if (ev.target.id === 'tkAdd') taskAdd(ev); });
document.addEventListener('compositionstart', (ev) => { taskComposing = !!ev.target.closest?.('#view-task, #view-taskd'); });
document.addEventListener('compositionend', () => { taskComposing = false; });
document.addEventListener('input', (ev) => {
  const d = ev.target.dataset || {};
  if (d.tkWhy) { taskWhy[d.tkWhy] = ev.target.value; const b = ev.target.parentElement.querySelector('[data-tk-do]'); if (b) b.disabled = !ev.target.value.trim(); }
  if (d.tkFind !== undefined) { taskRec.q = ev.target.value.trim(); clearTimeout(taskRecords.t); taskRecords.t = setTimeout(() => taskRecords(), 250); }
  if (d.tkProp) { const on = new Set(taskProps || taskHome.proposals.map((p) => p.id)); ev.target.checked ? on.add(d.tkProp) : on.delete(d.tkProp); taskProps = [...on]; renderTasks(); }
});
document.addEventListener('toggle', (ev) => { if (ev.target.dataset?.dkey === 'tk-all' && ev.target.open && !taskRec.items) taskRecords(); }, true);
document.addEventListener('keydown', (ev) => {
  const g = ev.target.closest?.('[data-tk-grip]'), step = { ArrowUp: -1, ArrowDown: 1 }[ev.key];
  if (g && step) { ev.preventDefault(); const ids = taskOrder || taskHome.tasks.map((t) => t.id), i = ids.indexOf(g.dataset.tkGrip); if (ids[i + step]) taskMove(g.dataset.tkGrip, i + step); return; }
  const o = ev.target.closest?.('[data-tk-pick]'), move = { ArrowUp: -1, ArrowLeft: -1, ArrowDown: 1, ArrowRight: 1 }[ev.key];
  if (o && move) { ev.preventDefault(); const all = [...o.parentElement.children], n = all[(all.indexOf(o) + move + all.length) % all.length]; taskPick[n.dataset.tkPick] = n.dataset.opt; n.focus(); paintTask(); }
  if (ev.key === 'Enter' && ev.target.dataset?.tkWhy && !ev.isComposing) ev.target.parentElement.querySelector('[data-tk-do]')?.click();
  if (ev.key === 'Escape' && taskDetailNum && $('#modal').hidden && $('#palette').hidden && ev.target.closest?.('#view-task, #view-taskd')) closeTaskDetail();
});
document.addEventListener('click', (ev) => {
  const t = ev.target.closest('[data-task],[data-task-close],[data-tk-open],[data-tk-pick],[data-tk-do],[data-tk-return],[data-tk-unwhy],[data-tk-next],[data-tk-by],[data-tk-sorting],[data-tk-props],[data-tk-talk],[data-tk-shelf],[data-tk-shot],[data-tk-more],[data-tk-retry],[data-tk-reload],[data-tk-needs],[data-mm]');
  if (!t) return;
  const d = t.dataset;
  if (d.task) return openTaskDetail(Number(d.task));
  if ('taskClose' in d) return closeTaskDetail();
  if (d.tkOpen) { const cur = t.getAttribute('aria-expanded') === 'true'; taskOpen = cur ? '' : d.tkOpen; return renderTasks(); }
  if (d.tkPick) { taskPick[d.tkPick] = d.opt; return paintTask(); }
  if (d.tkDo) return taskSubmit(d.id, d.tkDo);
  if (d.tkReturn) { const scope = t.closest('.view'); taskWhy[d.tkReturn] = ''; paintTask(); return scope.querySelector(`[data-tk-why="${CSS.escape(d.tkReturn)}"]`)?.focus(); }
  if (d.tkUnwhy) { delete taskWhy[d.tkUnwhy]; return paintTask(); }
  if ('tkNext' in d) return taskAdvance();
  if (d.tkBy) { taskBy = d.tkBy; taskSorting = false; save('mashu.task.by', taskBy); return renderTasks(); }
  if ('tkSorting' in d) { taskSorting = !taskSorting; return renderTasks(); }
  if (d.tkProps) return taskPropose(d.tkProps === 'yes');
  if (d.tkTalk) return taskTalk(Number(d.tkTalk));
  if ('tkShelf' in d) return taskShelf();
  if (d.tkShot) { taskShot = Number(d.tkShot); return renderTaskDetail(); }
  if ('tkMore' in d) return taskRecords(true);
  if ('tkRetry' in d) return refreshTasks(true);
  if ('tkNeeds' in d) { taskAllNeeds = true; return refreshTasks(true); }
  if ('tkReload' in d) return loadTaskDetail();
  if (d.mm) return lightboxSvg(mmCache[mmKey(d.mm)], d.title);
});

// ---------- 自由窗口：agent 对话、网页、视频 / 直播流，想开几个开几个 ----------
// 窗口本身是一个普通视图（w1、w2…），能进标签栏、停靠栏、任意格子或浮动；里面的内嵌页面统一放在 #winLayer，
// 按位置跟着格子走，不在页面里搬动，所以拖来拖去不会重新加载，游戏和视频不断。
const WIN_TYPES = { agent: { ic: 'chat', label: 'agent 对话' }, web: { ic: 'arrow-ur', label: '网页' }, media: { ic: 'film', label: '视频 / 直播' } };
function saveWins() { save('mashu.wins', wins); }
function chanName(ch) {
  if (ch === MAIN) return MASHU_NAME || '麻薯';
  const [f, s] = seqOf(ch);
  return !f ? ch : s ? s.title : botOfCh(f, ch).name;
}
function chanState(ch) {
  if (ch === MAIN) return needOf(inboxOf(null)) || camState(state.assistant, 'off');
  const [f, s] = seqOf(ch);
  return !f ? 'off' : s ? seqStateKey(f, s) : brainStateBot(f, botOfCh(f, ch));
}
function viewMeta(v) {
  const w = wins[v];
  if (!w) return VIEW_META[v] || { ic: 'circle', label: v };
  if (w.type === 'agent') return { ic: 'chat', label: chanName(w.ch), dot: chanState(w.ch) };
  return { ic: WIN_TYPES[w.type]?.ic || 'circle', label: w.title || winShort(w.url) || WIN_TYPES[w.type]?.label };
}
function winShort(u) { if (/^[~/]/.test(u || '')) return baseName(u); try { const x = new URL(u, location.href); return x.protocol.startsWith('http') ? x.host + (x.pathname.length > 1 ? x.pathname.replace(/\/$/, '') : '') : baseName(u); } catch { return baseName(u || ''); } }
// 只认 http(s)；光写端口号就当本机，没写协议的本机地址用 http，其余用 https
function winUrl(raw) {
  let u = String(raw || '').trim();
  if (/^\d{2,5}(\/|$)/.test(u)) u = `127.0.0.1:${u}`;
  if (u && !/^[a-z][a-z0-9+.-]*:/i.test(u.replace(/^(localhost|[\d.]+):\d/i, ''))) u = `${/^(localhost|127\.|10\.|192\.168\.|\[::1\])/i.test(u) ? 'http' : 'https'}://${u}`;
  else if (/^(localhost|[\d.]+):\d/i.test(u)) u = `http://${u}`;
  try { const x = new URL(u); return /^https?:$/.test(x.protocol) ? x.href : ''; } catch { return ''; }
}
function winNode(id) {        // 占位：决定窗口在哪一格、多大；真正的内容在 #winLayer
  if ($(`#view-${id}`)) return;
  const el = document.createElement('section');
  el.id = `view-${id}`; el.className = 'view win-slot';
  $('#mainViews').append(el);
  winWatch.observe(el);
}
function openWin(spec, place) {
  const same = Object.keys(wins).find((id) => wins[id].type === spec.type && (spec.type === 'agent' ? wins[id].ch === spec.ch : spec.url && wins[id].url === spec.url));
  if (same) { if (place) placeWin(same, place); else setView(same); pulsePane(slotOfView(same)); return same; }
  let n = 1; while (wins[`w${n}`] || CORE_VIEWS.includes(`w${n}`)) n++;
  const id = `w${n}`;
  wins[id] = spec; saveWins(); CORE_VIEWS.push(id); winNode(id);
  placeWin(id, place || autoPlace());
  uiTrack('click', `win-open-${spec.type}`);
  return id;
}
function closeWin(id) {
  if (!wins[id]) return;
  layout = layoutRemove(layout, id);
  CORE_VIEWS.splice(CORE_VIEWS.indexOf(id), 1);
  delete wins[id]; saveWins();
  winWatch.unobserve($(`#view-${id}`)); $(`#view-${id}`).remove(); $(`#winLayer [data-win="${id}"]`)?.remove();
  applyLayout();
}
// 没说放哪时自动排：挑最大的一格沿长边对半切，切不动了就叠成标签
function autoPlace() {
  if (MOBILE_MQ.matches) return { slot: 'main' };
  const box = $('#tileStage').getBoundingClientRect(), rects = treeRects(layout.tree).rects;
  const [ref, r] = Object.entries(rects).map(([k, x]) => [k, { w: x.w * box.width, h: x.h * box.height }]).sort((a, b) => b[1].w * b[1].h - a[1].w * a[1].h)[0];
  if (r.w >= r.h * 0.9 && r.w >= 640) return { ref, side: 'right' };
  if (r.h >= 480) return { ref, side: 'bottom' };
  return { slot: ref };
}
function placeWin(v, place) {
  const before = slotOfView(v);
  if (place.float) layout = layoutFloat(layout, v, place.float);
  else if (place.side) layout = layoutSplit(layout, v, place.ref, place.side);
  else layout = layoutDock(layout, v, place.slot, place.idx ?? null);
  applyLayout({ pulseSlot: before === slotOfView(v) ? null : slotOfView(v) });
  setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 220);
}
function winBody(id, w) {
  const el = document.createElement('div');
  el.className = `win-frame t-${w.type}`; el.dataset.win = id;
  if (w.type === 'agent') el.innerHTML = `<div class="win-tip"><span class="dots"><i></i><i></i><i></i></span><span>正在打开 ${esc(chanName(w.ch))}…</span></div><iframe data-pane onload="this.previousElementSibling?.remove()" title="${esc(chanName(w.ch))}" src="${esc(`${location.pathname}?pane=1#/chat/${encodeURIComponent(w.ch)}`)}"></iframe>`;
  else el.innerHTML = `<form class="win-bar" data-win-form="${id}"><button type="button" class="icon-btn" data-win-reload="${id}" title="重新加载" aria-label="重新加载">${icon('refresh', 14)}</button>
      <input name="url" value="${esc(w.url || '')}" placeholder="${w.type === 'web' ? '网址，或本机端口号，例如 5173' : '视频文件路径、网址，或 .m3u8 直播地址'}" aria-label="地址" autocomplete="off" spellcheck="false">
      <a class="icon-btn" target="_blank" rel="noopener" title="在新标签打开" aria-label="在新标签打开">${icon('undock', 14)}</a></form><div class="win-main"></div>`;
  return el;
}
function winLoad(id) {        // 网页 / 视频的内容；换地址或点重新加载时重建
  const w = wins[id], el = $(`#winLayer [data-win="${id}"]`), box = el?.querySelector('.win-main');
  if (!box) return;
  el._hls?.destroy(); el._hls = null;
  const src = w.type === 'web' ? w.url : /^(https?:|\/api\/)/.test(w.url || '') ? w.url : w.url ? blobUrl(w.url) : '';
  const link = el.querySelector('a.icon-btn'); link.hidden = !src; if (src) link.href = src;
  if (!src) { box.innerHTML = `<div class="win-tip">${icon(WIN_TYPES[w.type].ic, 26)}<b>${w.type === 'web' ? '打开一个网页' : '播放视频或直播流'}</b><span>${w.type === 'web' ? '在上面填网址。本机正在跑的页面只写端口号就行。' : '在上面填本机视频的完整路径，或者网址。支持 mp4、webm、mp3、HLS（.m3u8）和摄像头图片流（MJPEG）。'}</span></div>`; return; }
  const local = /^https?:\/\/(localhost|127\.|\[::1\])/i.test(src);
  if (REMOTE && local) { box.innerHTML = `<div class="win-tip">${icon('alert', 26)}<b>这是那台电脑本机的页面</b><span>你现在是远程打开的，浏览器连不到 ${esc(winShort(src))}。请在那台电脑上打开；静态页面和小游戏也可以让麻薯登记成「试玩」，对话里会出现能直接点开的链接。</span></div>`; return; }
  if (location.protocol === 'https:' && /^http:/i.test(src)) { box.innerHTML = `<div class="win-tip">${icon('alert', 26)}<b>这个地址没有加密，嵌不进来</b><span>你现在用的是 https 网关，浏览器不允许在里面打开 http 的${w.type === 'web' ? '网页' : '视频'}。换成 https 地址，或者在新标签里看。</span><a class="btn" href="${esc(src)}" target="_blank" rel="noopener noreferrer">在新标签打开</a></div>`; return; }
  if (w.type === 'web') {
    box.innerHTML = `<iframe title="${esc(winShort(src))}" src="${esc(src)}" allow="autoplay; fullscreen; clipboard-read; clipboard-write; gamepad; encrypted-media; picture-in-picture" referrerpolicy="no-referrer-when-downgrade"></iframe><div class="win-note">一直空白的话，是这个网站不允许嵌入，点右上角在新标签打开。</div>`;
    const fr = box.querySelector('iframe'), note = box.querySelector('.win-note'); fr.addEventListener('load', () => setTimeout(() => note.classList.add('out'), 4000), { once: true });
    return;
  }
  const kind = /\.m3u8(\?|#|$)/i.test(src) ? 'hls' : /(\.mjpe?g(\?|#|$)|mjpe?g|action=stream|\/video_feed)/i.test(src) ? 'img' : 'video';
  const fail = (why) => { box.innerHTML = `<div class="win-tip">${icon('alert', 26)}<b>播不出来</b><span>${esc(why)}</span><button type="button" class="btn" data-win-reload="${id}">再试一次</button></div>`; };
  if (kind === 'img') { box.innerHTML = `<img src="${esc(src)}" alt="直播画面">`; box.firstChild.onerror = () => fail('没连上这个图片流。'); return; }
  box.innerHTML = '<video controls playsinline></video>';
  const v = box.firstChild; v.autoplay = true; v.muted = kind === 'hls';
  v.addEventListener('error', () => { if (!el._hls) fail(v.error?.code === 4 ? '浏览器不认识这个格式，或者找不到文件。路径要写完整。' : '读到一半断了。'); });
  if (kind !== 'hls' || v.canPlayType('application/vnd.apple.mpegurl')) { v.src = src; return; }
  loadScript(HLS_SRC).then(() => {
    if (!v.isConnected) return;
    const h = el._hls = new window.Hls({ enableWorker: true, lowLatencyMode: true }); h.loadSource(src); h.attachMedia(v);
    h.on(window.Hls.Events.ERROR, (_, d) => { if (!d.fatal) return; if (d.type === 'mediaError') return h.recoverMediaError(); h.destroy(); el._hls = null; fail('直播流断了，或者地址不对。'); });
  }).catch(() => fail('播放组件没加载出来。'));
}
function loadScript(src) {
  const all = loadScript.all || (loadScript.all = {});
  return all[src] ||= new Promise((ok, no) => { const s = document.createElement('script'); s.src = src; s.onload = ok; s.onerror = () => { delete all[src]; no(new Error('没加载出来')); }; document.head.append(s); });
}
let winRaf = 0;
const winWatch = new ResizeObserver(() => syncWins());
function syncWins() {         // 让内容层贴住各自的占位；看不见的只藏起来，不卸载
  const layer = $('#winLayer'), base = $('#wsStage').getBoundingClientRect();
  for (const id of Object.keys(wins)) {
    let el = layer.querySelector(`[data-win="${id}"]`);
    const slot = $(`#view-${id}`), r = slot?.getBoundingClientRect(), on = !!r && isViewVisible(id) && r.width > 0 && r.height > 0 && !document.body.dataset.chatDisplay;
    if (!el) { if (!on) continue; el = winBody(id, wins[id]); layer.append(el); winLoad(id); }      // 第一次看见才加载
    el.classList.toggle('on', on);
    if (!on) continue;
    const z = layout.tiles[slotOfView(id)]?.rect?.z;
    Object.assign(el.style, { left: `${r.left - base.left}px`, top: `${r.top - base.top}px`, width: `${r.width}px`, height: `${r.height}px`, zIndex: z ? 100 + z * 2 + 1 : 3 });
  }
}
function followWins(ms = 320) {       // 停靠栏展开、收起有过渡动画，跟到它停下
  const end = performance.now() + ms;
  cancelAnimationFrame(winRaf);
  const step = () => { syncWins(); if (performance.now() < end) winRaf = requestAnimationFrame(step); };
  step();
}
function renderTiles() {
  const stage = $('#tileStage'), { rects, grips } = treeRects(layout.tree), pct = (n) => `${n * 100}%`;
  const put = (el, r) => Object.assign(el.style, { left: pct(r.x), top: pct(r.y), width: pct(r.w), height: pct(r.h) });
  put($('#mainViews'), rects.main || { x: 0, y: 0, w: 1, h: 1 });
  $('#mainViews').classList.toggle('edge-l', (rects.main?.x || 0) > 0); $('#mainViews').classList.toggle('edge-t', (rects.main?.y || 0) > 0);
  for (const el of [...document.querySelectorAll('.ws-tile')]) if (!layout.tiles[el.dataset.tile]) el.remove();
  for (const el of [...document.querySelectorAll('.fl-box')]) if (!layout.tiles[el.dataset.for]?.rect) el.remove();
  for (const [id, t] of Object.entries(layout.tiles)) {
    let el = $(`.ws-tile[data-tile="${id}"]`);
    if (!el) {
      el = document.createElement('section'); el.className = 'ws-tile'; el.dataset.tile = id;
      el.innerHTML = `<header class="dock-head" data-dock-head="${id}"></header><div class="ws-pane dock-body" data-slot="${id}"></div>`;
    }
    const host = t.rect ? $('#wsStage') : stage;
    if (el.parentElement !== host) host.append(el);
    el.classList.toggle('float', !!t.rect);
    if (t.rect) {
      const s = $('#wsStage'), w = Math.min(t.rect.w, s.clientWidth), h = Math.min(t.rect.h, s.clientHeight);      // 窗口变小时拉回可见范围，不改记住的位置
      Object.assign(el.style, { left: `${Math.max(48 - w, Math.min(t.rect.x, s.clientWidth - 64))}px`, top: `${Math.max(0, Math.min(t.rect.y, s.clientHeight - 38))}px`, width: `${w}px`, height: `${h}px`, zIndex: 100 + t.rect.z * 2 });
      let box = $(`.fl-box[data-for="${id}"]`);
      if (!box) { box = document.createElement('div'); box.className = 'fl-box'; box.dataset.for = id; box.innerHTML = ['n', 's', 'e', 'w', 'ne', 'nw', 'se', 'sw'].map((d) => `<i class="fl-rs" data-rs="${d}"></i>`).join(''); host.append(box); }
      box.style.cssText = el.style.cssText; box.style.zIndex = 100 + t.rect.z * 2 + 1;
    } else {
      el.style.zIndex = '';
      put(el, rects[id]); el.classList.toggle('edge-l', rects[id].x > 0); el.classList.toggle('edge-t', rects[id].y > 0);
    }
    renderDockHeader(id);
  }
  stage.querySelectorAll('.tile-grip').forEach((x) => x.remove());
  for (const g of grips) {
    const el = document.createElement('div'); el.className = `tile-grip ${g.d}`; el.title = '拖动调整大小，双击平分';
    Object.assign(el.style, g.d === 'row' ? { left: pct(g.x), top: pct(g.y), height: pct(g.len) } : { left: pct(g.x), top: pct(g.y), width: pct(g.len) });
    el._g = g; stage.append(el);
  }
}
function moveTiles() {      // 只改大小时的轻量重排：不碰标签和内容
  const { rects, grips } = treeRects(layout.tree), pct = (n) => `${n * 100}%`, put = (el, r) => Object.assign(el.style, { left: pct(r.x), top: pct(r.y), width: pct(r.w), height: pct(r.h) });
  put($('#mainViews'), rects.main);
  for (const id in rects) if (id !== 'main') put($(`.ws-tile[data-tile="${id}"]`), rects[id]);
  [...document.querySelectorAll('.tile-grip')].forEach((el, i) => { const g = grips[i]; if (g) { el._g = g; Object.assign(el.style, g.d === 'row' ? { left: pct(g.x), top: pct(g.y), height: pct(g.len) } : { left: pct(g.x), top: pct(g.y), width: pct(g.len) }); } });
  syncWins();
}
// 拖分隔线、挪浮动窗口、改浮动窗口大小
(() => {
  let g = null;
  const raise = (id) => { const t = layout.tiles[id]; if (!t?.rect) return; const top = Math.max(...Object.values(layout.tiles).map((x) => x.rect?.z || 0)); if (t.rect.z < top || !top) { t.rect.z = top + 1; applyLayout({ noHash: true }); } };
  document.addEventListener('pointerdown', (ev) => {
    if (ev.button || MOBILE_MQ.matches) return;
    const grip = ev.target.closest?.('.tile-grip'), rs = ev.target.dataset?.rs, fl = rs ? $(`.ws-tile[data-tile="${ev.target.parentElement.dataset.for}"]`) : ev.target.closest?.('.ws-tile.float');
    if (grip) { const b = $('#tileStage').getBoundingClientRect(); g = { grip: grip._g, from: layout, x: ev.clientX, y: ev.clientY, w: b.width, h: b.height, cls: grip._g.d === 'row' ? 'dragging-col' : 'dragging-row' }; }
    else if (fl) {
      const id = fl.dataset.tile; raise(id);
      if (!rs && (!ev.target.closest('.dock-head') || ev.target.closest('.dock-tab, button'))) return;
      g = { id, rs: rs || '', x: ev.clientX, y: ev.clientY, r: { ...layout.tiles[id].rect, w: fl.offsetWidth, h: fl.offsetHeight, x: fl.offsetLeft, y: fl.offsetTop }, cls: 'dragging-win' };
    } else return;
    ev.preventDefault(); ev.stopImmediatePropagation();
    document.body.classList.add('dragging-split', g.cls);
  }, true);
  document.addEventListener('pointermove', (ev) => {
    if (!g) return;
    const dx = ev.clientX - g.x, dy = ev.clientY - g.y;
    if (g.grip) { layout = treeResize(g.from, g.grip.path, g.grip.i, (g.grip.d === 'row' ? dx / g.w / g.grip.span : dy / g.h / g.grip.span)); return moveTiles(); }
    const r = { ...g.r }, s = $('#wsStage');
    if (!g.rs) { r.x = Math.max(48 - r.w, Math.min(s.clientWidth - 64, g.r.x + dx)); r.y = Math.max(0, Math.min(s.clientHeight - 38, g.r.y + dy)); }
    if (g.rs.includes('e')) r.w = Math.max(260, g.r.w + dx);
    if (g.rs.includes('s')) r.h = Math.max(160, g.r.h + dy);
    if (g.rs.includes('w')) { r.w = Math.max(260, g.r.w - dx); r.x = g.r.x + g.r.w - r.w; }
    if (g.rs.includes('n')) { r.h = Math.max(160, Math.min(g.r.h + g.r.y, g.r.h - dy)); r.y = g.r.y + g.r.h - r.h; }
    layout.tiles[g.id].rect = cleanRect(r);
    for (const x of [$(`.ws-tile[data-tile="${g.id}"]`), $(`.fl-box[data-for="${g.id}"]`)]) Object.assign(x.style, { left: `${r.x}px`, top: `${r.y}px`, width: `${r.w}px`, height: `${r.h}px` });
    syncWins();
  });
  for (const t of ['pointerup', 'pointercancel']) document.addEventListener(t, () => { if (!g) return; document.body.classList.remove('dragging-split', g.cls); g = null; applyLayout({ noHash: true }); remeasureNotes(); syncToBottom(); });
  document.addEventListener('dblclick', (ev) => { const gr = ev.target.closest?.('.tile-grip'); if (!gr) return; const n = gr._g.path.reduce((x, j) => x.k[j], layout.tree); n.s = n.s.map(() => 1 / n.s.length); applyLayout({ noHash: true }); });
  // 点进内嵌页面时，它所在的浮动窗口也要浮到最上面
  window.addEventListener('blur', () => setTimeout(() => { const id = document.activeElement?.closest?.('.win-frame')?.dataset.win; if (id && wins[id]) raise(slotOfView(id)); }, 0));
})();
// ---- 排布方案：几个现成的，加上自己存的 ----
const PRESETS = [[1, '单窗'], [2, '左右'], [3, '一大两小'], [4, '四宫格']];
function applyPreset(n) {      // 把主区和已经开着的窗口按方案重排；窗口不够就留到以后
  const open = Object.keys(wins), spare = open.slice(0, n - 1), l = normalizeLayout({ ...layout, tiles: {}, tree: 'main', right: [], bottom: [], main: [...layout.main, ...layout.right, ...layout.bottom, ...Object.values(layout.tiles).flatMap((t) => t.tabs)] });
  layout = l;
  if (n === 2 && spare[0]) layout = layoutSplit(layout, spare[0], 'main', 'right');
  if (n >= 3) { if (spare[0]) layout = layoutSplit(layout, spare[0], 'main', 'right'); if (spare[1]) layout = layoutSplit(layout, spare[1], slotOfWin(spare[0]), 'bottom'); if (n === 4 && spare[2]) layout = layoutSplit(layout, spare[2], 'main', 'bottom'); }
  if (n === 1 || wins[layout.mainActive]) layout.mainActive = layout.main.find((v) => !wins[v]) || layout.mainActive;
  applyLayout(); followWins();
  if (n > 1 && open.length < n - 1) toast(`再开 ${n - 1 - open.length} 个窗口就能排满。点标签栏右边的 ＋`);
}
const slotOfWin = (v) => layoutSlotOf(layout, v);
function saveMyLayout(name) {
  const all = loadJSON('mashu.layouts', []).filter((x) => x.name !== name);
  save('mashu.layouts', [...all, { name, layout, wins }].slice(-12)); toast(`存好了：${name}`);
}
function useMyLayout(name) {
  const it = loadJSON('mashu.layouts', []).find((x) => x.name === name); if (it) putLayout(it);
}
function putLayout(it) {
  for (const id of Object.keys(wins)) if (JSON.stringify(wins[id]) !== JSON.stringify(it.wins[id])) { CORE_VIEWS.splice(CORE_VIEWS.indexOf(id), 1); $(`#view-${id}`)?.remove(); $(`#winLayer [data-win="${id}"]`)?.remove(); }      // 一样的窗口留着，不重新加载
  wins = structuredClone(it.wins); saveWins();
  for (const id of Object.keys(wins)) { if (!CORE_VIEWS.includes(id)) CORE_VIEWS.push(id); winNode(id); }
  layout = normalizeLayout(it.layout); applyLayout(); followWins();
}
// ---- 开窗口的小面板 ----
let winPopSlot = null;
function winPopHtml(q = '') {
  const hit = (s) => !q || s.toLowerCase().includes(q.toLowerCase()), row = (ch, name, sub) => `<button type="button" class="lp-row win-pick" data-win-agent="${esc(ch)}"><span class="lp-name">${sdot(chanState(ch))}<span>${esc(name)}</span></span><span class="lp-sub">${esc(sub)}</span></button>`;
  const rows = [hit('麻薯 主脑') ? row(MAIN, MASHU_NAME || '麻薯', '总管') : ''];
  for (const f of state.films) for (const b of botsOf(f)) {
    if (hit(`${f.title} ${b.name}`)) rows.push(row(b.channel, b.name, f.title === b.name ? 'bot' : `${f.title} · bot`));
    for (const s of f.sequences) if (botOfSeq(f, s) === b.id && s.status !== 'archived' && hit(`${s.title} ${b.name}`) && (q || ['busy', 'waiting', 'peer', 'queued', 'followup'].includes(SEQ_ST[s.status]))) rows.push(row(seqCh(f, s), s.title, `${b.name} 的 worker`));
  }
  return rows.join('') || '<div class="lp-sub">没有找到</div>';
}
function closeWinPop() { $('#winPop')?.remove(); }
function openWinPop(btn, slot) {
  if ($('#winPop')) return closeWinPop();
  closeLayoutPop(); winPopSlot = slot || null;
  const r = btn.getBoundingClientRect(), pop = document.createElement('div');
  pop.id = 'winPop'; pop.className = 'layout-pop win-pop';
  pop.innerHTML = `<div class="lp-hd"><b>开一个窗口</b><span class="lp-sub">也可以把左侧的 bot、worker 直接拖进来</span></div>
    <form class="win-new" data-win-new="web"><input name="url" placeholder="网页：网址，或本机端口号" autocomplete="off" spellcheck="false"><button class="btn small">打开</button></form>
    <form class="win-new" data-win-new="media"><input name="url" placeholder="视频 / 直播：文件路径、网址或 .m3u8" autocomplete="off" spellcheck="false"><button class="btn small">播放</button></form>
    <div class="lp-list"><input class="win-find" placeholder="找 agent…" autocomplete="off" aria-label="找 agent"><div id="winPick">${winPopHtml()}</div></div>`;
  document.body.append(pop);
  pop.style.right = 'auto'; pop.style.left = `${Math.max(8, Math.min(r.left, innerWidth - pop.offsetWidth - 8))}px`; pop.style.top = `${Math.min(r.bottom + 6, innerHeight - 120)}px`;
  pop.querySelector('.win-find').focus();
}
const winPlace = () => (winPopSlot && isSlot(layout, winPopSlot) && winPopSlot !== 'main' ? { slot: winPopSlot } : null);
document.addEventListener('input', (ev) => { if (ev.target.classList?.contains('win-find')) $('#winPick').innerHTML = winPopHtml(ev.target.value.trim()); });
document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape') closeWinPop();
  if (ev.target.classList?.contains('win-find') && ev.key === 'Enter' && !ev.isComposing) $('#winPick .win-pick')?.click();
});
document.addEventListener('submit', (ev) => {
  const nw = ev.target.dataset?.winNew, id = ev.target.dataset?.winForm; if (!nw && !id) return;
  ev.preventDefault();
  const type = nw || wins[id].type, raw = ev.target.elements.url.value.trim(), url = type === 'web' ? winUrl(raw) : /^[~/]/.test(raw) ? raw : winUrl(raw);
  if (raw && !url) return toast(type === 'web' ? '这个网址不对，只支持 http 和 https' : '写完整的文件路径，或者 http 网址');
  if (nw) { closeWinPop(); return void openWin({ type, url }, winPlace()); }
  wins[id].url = url; saveWins(); ev.target.elements.url.value = url; winLoad(id); applyLayout({ noHash: true });
});
document.addEventListener('click', (ev) => {
  const t = ev.target.closest('[data-win-add],[data-win-agent],[data-win-reload],[data-win-close],[data-win-pop],[data-win-float],[data-preset],[data-lay-save],[data-lay-use],[data-lay-del]');
  if (!t) { if ($('#winPop') && !ev.target.closest('#winPop')) closeWinPop(); return; }
  const d = t.dataset; ev.stopPropagation();      // 小面板会重画，别让后面的「点到外面就关」误判
  if (d.winAdd) { return openWinPop(t, d.winAdd); }
  if (d.winAgent) { closeWinPop(); return openWin({ type: 'agent', ch: d.winAgent }, winPlace()); }
  if (d.winReload) return winLoad(d.winReload);
  if (d.winClose) return closeWin(d.winClose);
  if (d.winPop) { const w = wins[d.winPop], url = w.type === 'agent' ? `${location.pathname}?pane=1#/chat/${encodeURIComponent(w.ch)}` : $(`#winLayer [data-win="${d.winPop}"] a.icon-btn`)?.href; if (url && window.open(url, '_blank', 'popup,width=560,height=760')) closeWin(d.winPop); return; }
  if (d.winFloat) { const id = d.winFloat, t2 = layout.tiles[id]; if (t2?.rect) placeWin(t2.active, autoPlace()); else { const s = $('#wsStage').getBoundingClientRect(), n = Object.values(layout.tiles).filter((x) => x.rect).length; placeWin(slotActive(layout, id), { float: { x: s.width / 2 - 280 + n * 28, y: 70 + n * 28, w: Math.min(560, s.width - 40), h: Math.min(460, s.height - 90) } }); } return; }
  if (d.preset) { closeLayoutPop(); return applyPreset(Number(d.preset)); }
  if (d.laySave !== undefined) { const n = $('#layName').value.trim(); if (!n) return $('#layName').focus(); saveMyLayout(n); $('#layoutPop').innerHTML = layoutPopHtml(); return; }
  if (d.layUse) { closeLayoutPop(); return useMyLayout(d.layUse); }
  if (d.layDel) { save('mashu.layouts', loadJSON('mashu.layouts', []).filter((x) => x.name !== d.layDel)); $('#layoutPop').innerHTML = layoutPopHtml(); }
}, true);

// ---- agent 窗口：同一个网页的「只有聊天」模式。实时推送、项目状态和已有消息由主页面转给它，不各自再连一份 ----
const PANE_EMBED = PANE && (() => { try { return window.parent !== window && window.parent.location.origin === location.origin; } catch { return false; } })();
const paneAsks = new Map(); let paneSeq = 0;
const toParent = (type, data) => window.parent.postMessage({ type, data }, location.origin);
function pushPanes(type, data) { for (const f of document.querySelectorAll('.win-frame iframe[data-pane]')) f.contentWindow?.postMessage({ type, data }, location.origin); }
function askParent(kind) {       // 主页面没答就退回自己去取
  return new Promise((ok, no) => { const id = ++paneSeq, t = setTimeout(() => { paneAsks.delete(id); no(new Error('主页面没有应答')); }, 4000); paneAsks.set(id, (d) => { clearTimeout(t); ok(d); }); toParent('pane:ask', { id, kind, ch: current }); });
}
window.addEventListener('message', (ev) => {
  const m = ev.data; if (ev.origin !== location.origin || typeof m?.type !== 'string' || !m.type.startsWith('pane:')) return;
  if (PANE_EMBED && ev.source === window.parent) {
    if (m.type === 'pane:msg') return onServerMsg(m.data);
    if (m.type === 'pane:live') return onServerLive(m.data);
    if (m.type === 'pane:state') return refreshState(true);
    if (m.type === 'pane:ans') { paneAsks.get(m.data.id)?.(m.data.data); paneAsks.delete(m.data.id); }
    return;
  }
  const fr = [...document.querySelectorAll('.win-frame iframe[data-pane]')].find((f) => f.contentWindow === ev.source); if (!fr) return;
  const d = m.data || {}, reply = (data) => ev.source.postMessage({ type: 'pane:ans', data: { id: d.id, data } }, location.origin);
  if (m.type === 'pane:ask' && d.kind === 'state') return stateLoaded ? reply(state) : void refreshState(true)?.then(() => reply(state));
  if (m.type === 'pane:ask' && d.kind === 'messages') { const go1 = () => reply({ messages: messages.filter((x) => x.channel === d.ch), last_id: lastId, revised_through: messageRevision, full: tailFull }); return messagesSynced ? go1() : void Promise.resolve(refreshMessages(false)).then(go1); }
  if (m.type === 'pane:open') { ensureViewVisible('chat', true); return go(d.ch, d.focus); }
  if (m.type === 'pane:lightbox') return lightbox(d.p, d.gallery);
  if (m.type === 'pane:preview') return GW_EMBED ? window.parent.postMessage({ type: 'mashu:preview', id: d.id, device: d.device }, GW_EMBED) : toast('请登录网关，从统一界面的设备对话里打开试玩');
  if (m.type === 'pane:focus') { const id = fr.closest('.win-frame').dataset.win, t = layout.tiles[slotOfView(id)], top = Math.max(0, ...Object.values(layout.tiles).map((x) => x.rect?.z || 0)); if (t?.rect && t.rect.z < top) { t.rect.z = top + 1; applyLayout({ noHash: true }); } closeWinPop(); closeLayoutPop(); return; }
  if (m.type === 'pane:key') document.dispatchEvent(new KeyboardEvent('keydown', { ...d, bubbles: true, cancelable: true }));
});
if (PANE_EMBED) {
  document.addEventListener('pointerdown', () => toParent('pane:focus'), true);
  document.addEventListener('keydown', (ev) => {      // 布局和跳转的快捷键交给主页面；输入框自己的留在这里
    const k = ev.key.toLowerCase(); if (!((ev.metaKey || ev.ctrlKey) && ['k', 'j', 'b', '\\'].includes(k)) && !(ev.altKey && /^Digit\d$/.test(ev.code))) return;
    ev.preventDefault(); ev.stopImmediatePropagation(); toParent('pane:key', { key: ev.key, code: ev.code, metaKey: ev.metaKey, ctrlKey: ev.ctrlKey, altKey: ev.altKey });
  }, true);
}
window.addEventListener('storage', (ev) => {       // 别的窗口里读过的消息、写的草稿、换的主题，这里跟着变
  if (ev.key === 'mashu.seen') { seen = loadJSON('mashu.seen', {}); if (!PANE) { renderSide(); renderTabs(); } }
  if (ev.key === 'mashu.drafts') { const mine = drafts[current]; drafts = loadJSON('mashu.drafts', {}); if (document.activeElement === $('#input')) { if (mine) drafts[current] = mine; } else { $('#input').value = drafts[current] || ''; autosize(); } }
  if (ev.key === 'mashu.chat.mode') { const was = chatFull(), all = loadJSON('mashu.chat.mode', {}); chatModes = { ...all, [current]: all[current] || (was ? 'full' : 'brief') }; if (was !== chatFull()) { $('#messages')._html = ''; renderHead(); renderMessages(false); } }
  if (ev.key === 'mashu.theme') { themePref = load('mashu.theme', 'auto'); applyTheme(); renderTaskDetail(); }
});

// ---------- 左侧：状态 ----------
// 统一的执行状态（侧栏只用直白说法，一眼能看懂）
// 会话状态：空闲 / 执行中 / 阻塞（要你动手）/ 等待（等别人推进）/ 待回复 / 待审批 / 等待后台任务 / 已完成（待查看带小点）/ 已归档（手点归档）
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
const SEQ_ST = { stuck: 'stuck', apierr: 'apierr', terminal: 'terminal', sign: 'answer', asking: 'relay', queued: 'queued', shooting: 'busy', waiting: 'waiting', peer: 'peer',
  followup: 'followup', close_pending: 'close_pending', idle: 'idle', blocked: 'blocked', wait: 'wait',
  done: 'done', closed: 'done', archived: 'archived', stopped: 'off' };
// 左侧筛选胶囊：每类对应哪些状态（已归档只在「全部」底下的折叠组里）
const FILTERS = [['all', '全部', null], ['need', '需要我', ['approve', 'answer', 'blocked', 'terminal']], ['busy', '执行中', ['busy', 'followup', 'relay', 'queued', 'waiting', 'peer', 'wait', 'close_pending']],
  ['idle', '空闲', ['idle', 'off', 'rest']], ['done', '已完成', ['done']]];
let sideFilter = null;   // 只看某类
function inFilter(k, f = sideFilter) { const x = FILTERS.find((y) => y[0] === f); return !x || !x[2] || x[2].includes(k); }
// 侧栏功能排序：需要我 → 执行中 → 等后台 / 等会话回复 → 已完成 → 空闲（已归档另收进折叠组）
const ST_RANK = { approve: 0, answer: 0, blocked: 1, terminal: 1, relay: 2, busy: 2, followup: 2, close_pending: 3, queued: 3, waiting: 3, peer: 3, wait: 3, done: 4, idle: 5, off: 6, rest: 6, archived: 7 };
const unseenDone = (s) => s.seen === false && SEQ_ST[s.status] === 'done';   // 老服务没有 seen 字段时不显示小点
function needOf(list) {
  if (!list.length) return null;
  return list.some((r) => r.gate || r.kind === 'confirm') ? 'approve' : 'answer';
}
function camState(c, offKey = 'rest') {
  if (!c) return offKey;
  if (c.state === 'queued') return 'queued';
  if (!c.alive) return offKey;
  if (c.health === 'stuck' || c.health === 'apierr') return c.health;
  return c.busy ? 'busy' : (c.bg ? 'waiting' : 'idle');
}
function inboxOf(fid, key) {
  return (state.inbox || []).filter((r) => (fid === null ? !r.film_id : r.film_id === fid) && (key === undefined || r.seq_key === key));
}
function brainState(f) {
  const need = needOf(inboxOf(f.id));
  if (need) return need;
  if (f.reports) return 'relay';
  const cs = camState(f.producer);
  if (cs === 'idle' && f.waits && f.waits.length) return 'peer';
  return cs;
}
function seqStateKey(f, s) { return needOf(inboxOf(f.id, s.key)) || SEQ_ST[s.status] || 'off'; }
function pill(k) { return `<span class="pill st-${k}"${ST_TIP[k] ? ` title="${ST_TIP[k]}"` : ''}>${ST[k]}</span>`; }
function sdot(k) { return `<span class="sdot st-${k}"></span>`; }
function ctxLvl(p) { return p >= 0.75 ? 'hi' : p >= 0.6 ? 'mid' : ''; }
// 会话的上下文占用（75% 会被要求交接）：侧栏每个在运行的会话都显示
function ctxChip(c) {
  if (!c || !c.alive || c.context_pct == null) return '';
  const p = c.context_pct;
  return `<span class="ctx ${ctxLvl(p)}" title="上下文 ${pct(p)}${c.model ? ` · ${esc(c.model)}` : ''}${c.effort ? ` · 思考 ${esc(c.effort)}` : ''}">${Math.round(p * 100)}%</span>`;
}
// 正在干活的会话现在在做什么（SSE live 推送）
function toolName(t) { return String(t || '').split('__').pop(); }
function liveText(ch) {
  const l = live[ch];
  if (!l) return '';
  if (l.waiting) return '等待接收';
  if (l.health) return `⚠️ ${l.health_note || (l.health === 'stuck' ? '可能卡住' : 'API 报错')}`;
  const base = l.tool ? `正在用 ${toolName(l.tool)}` : (l.text ? '正在写回复' : (l.tools_total ? `思考中 · 已执行 ${l.tools_total} 步` : '思考中'));
  return l.stalled_min >= STALL_HINT_MIN ? `${base} · ${l.stalled_min} 分钟没动静` : base;
}
// 卡住 / API 报错时，侧栏圆点和状态显示真实原因，而不是一直「执行中」
const STALL_HINT_MIN = 3;       // 屏幕和记录这么多分钟没变化就在状态里提示（15 分钟才算「可能卡住」并提醒）
function liveKey(ch) { const l = live[ch]; return l && l.health ? l.health : 'busy'; }
function liveBusy(ch) { const l = live[ch]; return !!(l && !l.waiting); }
function ageMinutes(since) { return since ? Math.max(0, Math.floor((Date.now() / 1000 - since) / 60)) : 0; }
function ageCompact(mins) {
  if (!mins || mins < 1) return '';
  if (mins < 60) return `${mins}分`;
  const h = Math.floor(mins / 60), r = mins % 60;
  return h >= 24 ? `${Math.floor(h / 24)}天` : (r ? `${h}h${r}m` : `${h}h`);
}
function insertDetailDur(detail, dur) {
  if (!detail || !dur || detail.includes('分钟') || detail.includes('已超时')) return detail;
  for (const mk of [' · 在等 ', ' · 等 ', ' 在等它回复']) {
    const idx = detail.indexOf(mk);
    if (idx > 0) {
      const cut = mk === ' 在等它回复' ? detail.lastIndexOf(' · ', idx) : idx;
      if (cut > 0) return `${detail.slice(0, cut)} · ${dur}${detail.slice(cut)}`;
    }
  }
  return `${detail} · ${dur}`;
}
function waitSuffixes(waits, waitedBy, k, short = false) {
  const parts = [];
  if (k !== 'peer' && waits && waits.length) {
    const liveW = waits.filter((w) => !w.timed_out);
    const src = liveW.length ? liveW : waits;
    const lbls = [...new Set(src.map((w) => (w.num != null ? `#${w.num}` : w.to)))].join('、');
    parts.push(liveW.length ? `等 ${lbls}` : `等 ${lbls} 超时`);
  }
  if (waitedBy && waitedBy.length) {
    const activeB = waitedBy.filter((w) => !w.timed_out);
    if (activeB.length) {
      const lbls = [...new Set(activeB.map((w) => w.from))].join('、');
      parts.push(short ? `${lbls} 等回复` : `${lbls} 在等它回复`);
    }
  }
  return parts.join(' · ');
}
function formatStatusDetail(rawDetail, since, k, ch, waits, waitedBy) {
  const mins = ageMinutes(since);
  if (ch && liveBusy(ch) && !['approve', 'answer'].includes(k)) {
    const lt = liveText(ch);
    let out = mins >= 1 && !lt.includes('分钟') ? `${lt} · 已跑 ${mins} 分钟` : lt;
    const suf = waitSuffixes(waits, waitedBy, 'busy');
    if (suf) out = `${out} · ${suf}`;
    return out;
  }
  let det = rawDetail || '';
  if (!det) return ST[k] || '';
  if (mins >= 1 && !det.includes('分钟') && !det.includes('已超时')) {
    if (k === 'idle' && det.startsWith('空闲')) det = det.replace(/^空闲/, `空闲 ${mins} 分钟`);
    else if (k === 'busy') det = insertDetailDur(det, `已跑 ${mins} 分钟`);
    else if (['peer', 'waiting', 'queued', 'stuck', 'apierr', 'approve', 'answer', 'relay'].includes(k)) {
      det = insertDetailDur(det, `${mins} 分钟`);
    }
  }
  return det;
}
// 左栏极简详情：去掉与状态胶囊重复的前缀，把时长拆到行尾右对齐，悬停仍看完整原文
function compactSideDetail(rawDetail, since, k, ch, waits, waitedBy) {
  const mins = ageMinutes(since);
  const full = formatStatusDetail(rawDetail, since, k, ch, waits, waitedBy);
  const age = ['busy', 'followup', 'peer', 'waiting', 'queued', 'stuck', 'apierr', 'approve', 'answer', 'relay', 'idle'].includes(k) ? ageCompact(mins) : '';
  if (ch && liveBusy(ch) && !['approve', 'answer'].includes(k)) {
    let text = liveText(ch);
    const suf = waitSuffixes(waits, waitedBy, 'busy', true);
    if (suf) text = `${text} · ${suf}`;
    return { text, age: text.includes('分钟') ? '' : ageCompact(mins), full };
  }
  let text = String(rawDetail || '').trim();
  if (!text) return { text: '', age, full };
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
function detailTone(k, isLive) {
  if (k === 'blocked' || k === 'stuck' || k === 'apierr') return 'bad';
  if (isLive || k === 'busy' || k === 'followup' || k === 'approve' || k === 'answer') return 'em';
  return '';
}
function workingLine() { return `<div class="working">工作中 <span class="dots"><i></i><i></i><i></i></span></div>`; }
// 分段进度条：只有分阶段的工作流功能才有，直接做的不画
function segBar(s) {
  const st = s.stages || [];
  if (st.length <= 1) return '';
  const cls = (x) => ({ 已完成: 'done', 跳过: 'skip', 进行中: 'doing', 待确认: 'wait' }[x] || '');
  return `<span class="segbar">${st.map((x, i) => `<i class="${cls(x)}" title="${esc(stageName(i + 1, s.stage_defs))}：${esc(x || '未开始')}"></i>`).join('')}</span>`;
}
function resetAt(v) {
  if (v == null || v === '') return null;
  if (typeof v === 'number') return v > 1e12 ? v : v * 1000;
  if (/^\d+$/.test(v)) return Number(v) * (v.length > 12 ? 1 : 1000);
  const t = Date.parse(v);
  return Number.isNaN(t) ? null : t;
}
function resetText(v) {
  const t = resetAt(v);
  if (!t) return '';
  const m = Math.max(0, Math.round((t - Date.now()) / 60000));
  if (m < 60) return `${m} 分钟后重置`;
  if (m < 24 * 60) return `${Math.floor(m / 60)} 小时 ${m % 60} 分后重置`;
  const d = new Date(t);
  return `${'日一二三四五六'[d.getDay()] ? '周' + '日一二三四五六'[d.getDay()] : ''} ${d.toTimeString().slice(0, 5)} 重置`;
}
function resetShort(v) {
  const t = resetAt(v);
  if (!t) return '';
  const m = Math.max(0, Math.round((t - Date.now()) / 60000));
  if (m < 60) return `${m}分`;
  if (m < 24 * 60) return `${Math.floor(m / 60)}小时${m % 60}分`;
  return `${Math.floor(m / 1440)}天${Math.floor((m % 1440) / 60)}小时`;
}
function resetCompact(v) {
  const t = resetAt(v);
  if (!t) return '';
  const m = Math.max(0, Math.round((t - Date.now()) / 60000));
  if (m < 60) return `${m}分`;
  if (m < 24 * 60) {
    const h = Math.floor(m / 60);
    const r = m % 60;
    return r ? `${h}h${r}分` : `${h}h`;
  }
  const d = Math.floor(m / 1440);
  const h = Math.floor((m % 1440) / 60);
  return h ? `${d}天${h}h` : `${d}天`;
}
function quotaStaleTag(at) {
  if (!at) return '';
  const age = Math.round((Date.now() / 1000 - at) / 60);
  if (age < 15) return '';
  const s = age >= 60 ? `${Math.floor(age / 60)}h前` : `${age}分前`;
  return `<i class="q-rst" title="${age} 分钟前的数据">·${s}</i>`;
}
// 账号池：左下角显示默认号（Gemini 是本机当前号）的数字，悬停列出所有号
function geminiQuotaReal(q) {
  return Boolean(q && q.source !== 'api_placeholder' && q.remaining != null);
}
function geminiPrimaryWindows(q) {
  const groups = (q && q.groups) || [];
  let g = groups.find((x) => /gemini/i.test(x.label || x.name || '')) || groups[0];
  let h5 = null, wk = null;
  if (g && Array.isArray(g.buckets)) {
    h5 = g.buckets.find((b) => b.window === '5h') || null;
    wk = g.buckets.find((b) => b.window === 'weekly') || null;
  }
  if (!h5 && !wk && Array.isArray(q && q.models)) {
    const gm = q.models.filter((m) => /gemini/i.test(m.group || m.name || ''));
    const list = gm.length ? gm : q.models;
    h5 = list.find((m) => m.window === '5h' || /5\s*小时/.test(m.name || '')) || null;
    wk = list.find((m) => m.window === 'weekly' || /每周/.test(m.name || '')) || null;
  }
  return { h5, wk };
}
function geminiAgeLabel(at, force = false) {
  if (!at) return '';
  const age = Math.round((Date.now() / 1000 - at) / 60);
  if (!force && age < 15) return '';
  const mins = Math.max(1, age);
  if (force) return mins >= 60 ? `${Math.floor(mins / 60)} 小时前` : `${mins} 分钟前`;
  return mins >= 60 ? `${Math.floor(mins / 60)}h前` : `${mins}分前`;
}
function geminiQuotaTip(q, err = '') {
  const lines = ((q && q.models) || []).map((m) => {
    const r = Math.round(m.remaining * 100), u = 100 - r;
    return `${m.name} 已用 ${u}%（剩 ${r}%）${m.reset ? `，${resetText(m.reset)}` : ''}`;
  });
  if (q && q.at) {
    const mins = Math.max(0, Math.round((Date.now() / 1000 - q.at) / 60));
    if (mins >= 1) lines.push(`更新于 ${mins} 分钟前`);
  }
  if (err) lines.push(err);
  return lines.join('\n');
}
function acctTip(data) {
  const list = (data && data.accounts) || [];
  if (!list.length) return '';
  return list.map((a) => {
    const q = a.quota || {};
    let v = '';
    if (q.billing === 'usage') v = '按量';
    else if (q.source === 'api_placeholder') v = '额度未知';
    else if (q.remaining != null) {
      const w = geminiPrimaryWindows(q);
      v = (w.h5 || w.wk)
        ? [w.h5 ? `5 小时剩 ${Math.round(w.h5.remaining * 100)}%` : '', w.wk ? `周剩 ${Math.round(w.wk.remaining * 100)}%` : ''].filter(Boolean).join(' · ')
        : `剩 ${Math.round(q.remaining * 100)}%`;
    } else {
      v = [q.five_hour && q.five_hour.used_percentage != null ? `5h ${Math.round(q.five_hour.used_percentage)}%` : '',
        q.seven_day && q.seven_day.used_percentage != null ? `周 ${Math.round(q.seven_day.used_percentage)}%` : ''].filter(Boolean).join(' ') || '额度未知';
    }
    return `${a.id === data.account ? '▶ ' : '   '}${acctName(a)}：${v}${a.disabled ? '（禁用）' : a.status !== 'ok' ? `（${a.status_cn}）` : ''}`;
  }).join('\n');
}
function acctBadge(data) {
  const list = (data && data.accounts) || [];
  return list.length > 1 ? `<i class="q-n" title="${esc(acctTip(data))}">${list.length}号</i>` : '';
}
// ---------- 左下角可视化用量面板（#18：紧凑卡 + 进度条 + 浮层详情，高度 ≤220px 自动折叠）----------
let quotaPopProv = null;
function quotaRemTone(remPct) {
  if (remPct == null) return '';
  if (remPct < 15) return 'hi';
  if (remPct <= 30) return 'mid';
  return 'ok';
}
function quotaAgeShort(at) {
  if (!at) return '';
  const mins = Math.max(0, Math.round((Date.now() / 1000 - at) / 60));
  if (mins < 1) return '刚刚';
  if (mins < 60) return `${mins}分前`;
  if (mins < 1440) return `${Math.floor(mins / 60)}h前`;
  return `${Math.floor(mins / 1440)}天前`;
}
function quotaAgeLong(at) {
  if (!at) return '';
  const mins = Math.max(0, Math.round((Date.now() / 1000 - at) / 60));
  if (mins < 1) return '刚刚';
  if (mins < 60) return `${mins} 分钟前`;
  if (mins < 1440) return `${Math.floor(mins / 60)} 小时前`;
  return `${Math.floor(mins / 1440)} 天前`;
}
function slotsForProv(prov) {
  const by = (state.stages && state.stages.by_account) || [];
  let used = 0;
  const perAcct = {};
  for (const x of by) {
    const k = String(x.key || '');
    if (k === prov || k.startsWith(`${prov}:`)) {
      const n = Number(x.used || 0);
      used += n;
      const aid = k.includes(':') ? k.split(':')[1] : '';
      if (aid) perAcct[aid] = n;
    }
  }
  return { used, perAcct };
}
function slotCellsHtml(used, tip = '') {
  const n = Math.max(0, Number(used || 0));
  return `<span class="qf-slots${n > 0 ? ' running' : ''}" title="${esc(tip || `当前 ${n} 个执行者在跑`)}">${n > 0 ? '<i class="qf-run-dot"></i>' : ''}<span class="qf-sc">${n} 在跑</span></span>`;
}
function nearestResetTs(...vals) {
  let best = null;
  const now = Date.now();
  for (const v of vals) {
    if (!v) continue;
    const t = typeof v === 'number' ? (v > 1e12 ? v : v * 1000) : Date.parse(v);
    if (!Number.isFinite(t) || t <= 86400000) continue;
    if (best == null || Math.abs(t - now) < Math.abs(best - now)) best = t;
  }
  return best ? best / 1000 : null;
}
function qfNearestResetHtml(...vals) {
  const ts = nearestResetTs(...vals);
  if (!ts) return '';
  return `<i class="qf-rt" title="最近重置：${esc(resetText(ts))}">${esc(resetCompact(ts))}</i>`;
}
function qfBarPct(lbl, usedRaw, resetTs, titlePrefix) {
  if (usedRaw == null) return `<span class="qf-w dim"><i class="qf-wl">${lbl}</i><span class="qf-na">-</span></span>`;
  const used = Math.max(0, Math.min(100, Math.round(Number(usedRaw))));
  const rem = 100 - used;
  const cls = quotaRemTone(rem);
  const tip = `${titlePrefix} ${lbl === '5h' ? '5 小时' : '每周'}已用 ${used}%（剩 ${rem}%）${resetTs ? `，${resetText(resetTs)}` : ''}`;
  return `<span class="qf-w ${cls}" title="${esc(tip)}"><i class="qf-wl">${lbl}</i><i class="qf-bar"><i style="width:${used}%"></i></i><b>${used}%</b></span>`;
}
function qfBarUsed(lbl, w, titlePrefix) {
  return qfBarPct(lbl, w && w.used_percentage != null ? w.used_percentage : null, w && w.resets_at, titlePrefix);
}
function qfBarGemini(lbl, b, titlePrefix) {
  const used = b && b.remaining != null ? (1 - Number(b.remaining)) * 100 : null;
  return qfBarPct(lbl, used, b && b.reset, titlePrefix);
}
function qfBarCost(lbl, amount, refMax, tip) {
  const v = Number(amount || 0);
  const pct = v > 0 ? Math.max(6, Math.min(100, Math.round((v / Math.max(refMax, v)) * 100))) : 0;
  return `<span class="qf-w cost" title="${esc(tip)}"><i class="qf-wl">${lbl}</i><i class="qf-bar"><i style="width:${pct}%"></i></i><b>$${v.toFixed(2)}</b></span>`;
}
function shortAcctLabel(a) {
  const s = (a.label || a.email || a.id || '').replace(/@.*$/, '');
  return s.length > 7 ? `${s.slice(0, 6)}…` : s;
}
function shortGroupLabel(g) {
  const s = g.label || g.name || '';
  if (/gemini/i.test(s)) return 'Gem';
  if (/claude|gpt/i.test(s)) return 'C/G';
  return s.length > 5 ? s.slice(0, 5) : s;
}
function qfCard(prov, name, slots, ageTxt, ageTip, bodyHtml, miniHtml, cardTip, extraHead = '', dim = false) {
  return `<div class="qf-card${dim ? ' q-dim' : ''}" data-quota-pop="${prov}" title="${esc(cardTip)}" role="button" tabindex="0">
    <div class="qf-h">
      <span class="qf-name">${esc(name)}${extraHead}</span>
      ${slots}
      ${ageTxt ? `<span class="qf-age" title="${esc(ageTip || `更新于 ${ageTxt}`)}">${esc(ageTxt)}</span>` : ''}
    </div>
    <div class="qf-b">${bodyHtml}</div>
    <div class="qf-mini">${miniHtml}</div>
  </div>`;
}
function renderClaudeCard(data) {
  const sl = slotsForProv('claude');
  const slots = slotCellsHtml(sl.used, `Claude 当前 ${sl.used} 个执行者在跑`);
  if (!data || data.installed === false) {
    const msg = data && data.installed === false ? '未安装' : '等会话的状态栏报上来';
    return qfCard('claude', 'Claude', slots, '', '', `<div class="qf-empty">${msg}</div>`, `<span class="qf-empty">${msg}</span>`, `Claude：${msg}`, '', data && data.installed === false);
  }
  const f5 = data.five_hour, fw = data.seven_day;
  const has = (f5 && f5.used_percentage != null) || (fw && fw.used_percentage != null);
  if (!has) {
    return qfCard('claude', 'Claude', slots, '', '', '<div class="qf-empty">等会话的状态栏报上来</div>', '<span class="qf-empty">等状态栏</span>', 'Claude：等受管会话的状态栏报上来（点开看详情）');
  }
  const p5 = f5 && f5.used_percentage != null ? Math.round(Number(f5.used_percentage)) : null;
  const pw = fw && fw.used_percentage != null ? Math.round(Number(fw.used_percentage)) : null;
  const worstUsed = Math.max(p5 ?? 0, pw ?? 0);
  const age = quotaAgeShort(data.at);
  const tip = [
    p5 != null ? `5 小时：已用 ${p5}%（剩 ${100 - p5}%）${f5.resets_at ? `，${resetText(f5.resets_at)}` : ''}` : '',
    pw != null ? `每周：已用 ${pw}%（剩 ${100 - pw}%）${fw.resets_at ? `，${resetText(fw.resets_at)}` : ''}` : '',
    data.at ? `更新于 ${quotaAgeLong(data.at)}` : '',
    '点击查看完整详情',
  ].filter(Boolean).join('\n');
  const body = `<div class="qf-row">${qfBarUsed('5h', f5, 'Claude')}${qfBarUsed('周', fw, 'Claude')}${qfNearestResetHtml(f5 && f5.resets_at, fw && fw.resets_at)}</div>`;
  const mini = `<span class="qf-w ${quotaRemTone(100 - worstUsed)}"><i class="qf-bar"><i style="width:${worstUsed}%"></i></i><b>${p5 != null ? `5h ${p5}%` : ''}${p5 != null && pw != null ? ' · ' : ''}${pw != null ? `周 ${pw}%` : ''}</b></span>`;
  return qfCard('claude', 'Claude', slots, age, data.at ? `更新于 ${quotaAgeLong(data.at)}` : '', body, mini, tip);
}
// 窗口已过重置时间：旧百分比作废，按「等会话报上来」显示
function codexLiveWin(w) {
  if (!w || !w.resets_at) return w;
  const t = Number(w.resets_at) > 1e12 ? Number(w.resets_at) : Number(w.resets_at) * 1000;
  return t < Date.now() ? null : w;
}
function renderCodexCard(data) {
  const sl = slotsForProv('codex');
  const cxAccts = cliAccts('codex');
  const accList = cxAccts.length ? cxAccts : ((data && data.accounts) || []);
  const multi = accList.length > 1;
  const slTip = multi && Object.keys(sl.perAcct).length
    ? `Codex 当前共 ${sl.used} 个执行者在跑：` + accList.map((a) => `${acctName(a)} ${sl.perAcct[a.id] || 0} 个`).join('，')
    : `Codex 当前 ${sl.used} 个执行者在跑`;
  const slots = slotCellsHtml(sl.used, slTip);
  const badge = multi ? `<i class="q-n">${accList.length}号</i>` : '';
  if (data && data.installed === false) {
    return qfCard('codex', 'Codex', slots, '', '', '<div class="qf-empty">未安装</div>', '<span class="qf-empty">未安装</span>', 'Codex 未安装', '', true);
  }
  const liveAccts = accList.filter((a) => !a.disabled && (a.kind === 'api' || a.status === 'ok'));
  const latestAt = liveAccts.reduce((m, a) => Math.max(m, (a.quota && a.quota.at) || 0), (data && data.at) || 0) || null;
  const age = quotaAgeShort(latestAt);
  if (accList.length) {
    let worstUsed = null;
    const rows = accList.map((a) => {
      const q = a.quota || {};
      const name = shortAcctLabel(a);
      const aRun = sl.perAcct[a.id] || 0;
      const lbl = multi ? `<span class="qf-tag" title="${esc(acctName(a))}${aRun ? `（${aRun} 个在跑）` : ''}">${esc(name)}</span>` : '';
      // 禁用 / 未登录的号不显示旧百分比（那是停用前的数，会误以为还在用）
      if (a.disabled) return `<div class="qf-row">${lbl}<span class="qf-empty">已禁用</span></div>`;
      if (a.kind !== 'api' && a.status && a.status !== 'ok') return `<div class="qf-row">${lbl}<span class="qf-empty">${esc(a.status_cn || a.status)}</span></div>`;
      if (a.kind === 'api' || q.billing === 'usage') {
        return `<div class="qf-row">${lbl}<span class="qf-empty">按量计费</span></div>`;
      }
      const f5 = codexLiveWin(q.five_hour), fw = codexLiveWin(q.seven_day);
      const has = (f5 && f5.used_percentage != null) || (fw && fw.used_percentage != null);
      if (!has) return `<div class="qf-row">${lbl}<span class="qf-empty">等会话报上来</span></div>`;
      const u = Math.max(f5?.used_percentage ?? 0, fw?.used_percentage ?? 0);
      worstUsed = worstUsed == null ? u : Math.max(worstUsed, u);
      return `<div class="qf-row">${lbl}${qfBarUsed('5h', f5, acctName(a))}${qfBarUsed('周', fw, acctName(a))}${qfNearestResetHtml(f5 && f5.resets_at, fw && fw.resets_at)}</div>`;
    });
    const tip = `${acctTip({ account: data && data.account, accounts: accList })}${latestAt ? `\n更新于 ${quotaAgeLong(latestAt)}` : ''}\n点击查看全部账号详情`;
    const none = !liveAccts.length;
    const mini = worstUsed != null
      ? `<span class="qf-w ${quotaRemTone(100 - worstUsed)}"><i class="qf-bar"><i style="width:${Math.round(worstUsed)}%"></i></i><b>最高 ${Math.round(worstUsed)}%</b></span>`
      : `<span class="qf-empty">${none ? '没有可用的号' : '等会话报上来'}</span>`;
    return qfCard('codex', 'Codex', slots, none ? '' : age, latestAt ? `更新于 ${quotaAgeLong(latestAt)}` : '', rows.join(''), mini, tip, badge, none);
  }
  const f5 = data && data.five_hour, fw = data && data.seven_day;
  const has = (f5 && f5.used_percentage != null) || (fw && fw.used_percentage != null);
  if (!has) {
    return qfCard('codex', 'Codex', slots, '', '', '<div class="qf-empty">等会话报上来</div>', '<span class="qf-empty">等会话报上来</span>', 'Codex：等会话报上额度（点开看详情）');
  }
  const worstUsed = Math.max(f5?.used_percentage ?? 0, fw?.used_percentage ?? 0);
  const body = `<div class="qf-row">${qfBarUsed('5h', f5, 'Codex')}${qfBarUsed('周', fw, 'Codex')}${qfNearestResetHtml(f5 && f5.resets_at, fw && fw.resets_at)}</div>`;
  const mini = `<span class="qf-w ${quotaRemTone(100 - worstUsed)}"><i class="qf-bar"><i style="width:${Math.round(worstUsed)}%"></i></i><b>${Math.round(worstUsed)}%</b></span>`;
  return qfCard('codex', 'Codex', slots, age, latestAt ? `更新于 ${quotaAgeLong(latestAt)}` : '', body, mini, `Codex：点击查看详情`);
}
function renderGeminiCard(data) {
  const sl = slotsForProv('gemini');
  const slots = slotCellsHtml(sl.used, `Gemini 当前 ${sl.used} 个执行者在跑`);
  if (!data || data.installed === false) {
    return qfCard('gemini', 'Gemini', slots, '', '', '<div class="qf-empty">未安装</div>', '<span class="qf-empty">未安装</span>', 'Gemini (agy) 未安装', '', true);
  }
  const gmAcct = cliAccts('gemini')[0];
  const err = data.error || (gmAcct && gmAcct.error) || '';
  if (!data.available || !geminiQuotaReal(data)) {
    const lastAt = data.at || (gmAcct && gmAcct.last_check) || null;
    const ageStr = lastAt ? quotaAgeLong(lastAt) : '';
    const reason = data.reason || err || (data.source === 'api_placeholder' ? '旧数据是占位值，不是真实额度' : '麻薯不再查 Gemini 额度，没有上次记下的数据');
    const txt = `额度未知${ageStr ? ` · ${ageStr}` : ''}`;
    return qfCard('gemini', 'Gemini', slots, '', '', `<div class="qf-empty">${esc(txt)}</div>`, `<span class="qf-empty">${esc(txt)}</span>`, `Gemini：${reason}\n点击查看详情`);
  }
  const age = quotaAgeShort(data.at);
  const ageTxt = err && age ? `${age} ⓘ` : age;
  const ageTip = err ? `${err}（保留 ${quotaAgeLong(data.at)} 的数据）` : (data.at ? `更新于 ${quotaAgeLong(data.at)}` : '');
  const groups = (data.groups || []).filter((g) => Array.isArray(g.buckets) && g.buckets.length);
  const rows = [];
  if (groups.length) {
    for (const g of groups) {
      const h5 = g.buckets.find((b) => b.window === '5h') || null;
      const wk = g.buckets.find((b) => b.window === 'weekly') || null;
      const gLabel = g.label || g.name || 'Gemini';
      rows.push(`<div class="qf-row"><span class="qf-tag" title="${esc(g.description || gLabel)}">${esc(shortGroupLabel(g))}</span>${qfBarGemini('5h', h5, gLabel)}${qfBarGemini('周', wk, gLabel)}${qfNearestResetHtml(h5 && h5.reset, wk && wk.reset)}</div>`);
    }
  } else {
    const w = geminiPrimaryWindows(data);
    rows.push(`<div class="qf-row">${qfBarGemini('5h', w.h5, 'Gemini')}${qfBarGemini('周', w.wk, 'Gemini')}${qfNearestResetHtml(w.h5 && w.h5.reset, w.wk && w.wk.reset)}</div>`);
  }
  const minRem = Math.max(0, Math.min(100, Math.round(Number(data.remaining) * 100)));
  const maxUsed = 100 - minRem;
  const wMain = geminiPrimaryWindows(data);
  const miniTxt = (wMain.h5 || wMain.wk)
    ? [wMain.h5 ? `5h ${100 - Math.round(wMain.h5.remaining * 100)}%` : '', wMain.wk ? `周 ${100 - Math.round(wMain.wk.remaining * 100)}%` : ''].filter(Boolean).join(' · ')
    : `已用 ${maxUsed}%`;
  const mini = `<span class="qf-w ${quotaRemTone(minRem)}"><i class="qf-bar"><i style="width:${maxUsed}%"></i></i><b>${miniTxt}</b></span>`;
  const tip = `${geminiQuotaTip(data, err)}\n点击查看各模型组完整额度`;
  return qfCard('gemini', 'Gemini', slots, ageTxt, ageTip, rows.join(''), mini, tip);
}
function renderOpenCodeCard(data) {
  const sl = slotsForProv('opencode');
  const slots = slotCellsHtml(sl.used, `OpenCode 当前 ${sl.used} 个执行者在跑`);
  if (!data || data.installed === false) {
    return qfCard('opencode', 'OpenCode', slots, '', '', '<div class="qf-empty">未安装</div>', '<span class="qf-empty">未安装</span>', 'OpenCode 未安装', '', true);
  }
  if (data.today == null && data.week == null) {
    return qfCard('opencode', 'OpenCode', slots, '', '', '<div class="qf-empty">暂无花费数据</div>', '<span class="qf-empty">暂无花费</span>', 'OpenCode：等待花费数据（点开看详情）');
  }
  const today = Number(data.today || 0), week = Number(data.week || 0);
  const age = quotaAgeShort(data.at);
  const refDay = Math.max(week, 5), refWeek = Math.max(week, 20);
  const body = `<div class="qf-row">${qfBarCost('今日', today, refDay, `OpenCode 今日花费 $${today.toFixed(2)}`)}${qfBarCost('本周', week, refWeek, `OpenCode 本周花费 $${week.toFixed(2)}`)}</div>`;
  const mini = `<span class="qf-w cost"><b>今日 $${today.toFixed(2)} · 周 $${week.toFixed(2)}</b></span>`;
  const tip = `OpenCode 按量计费\n今日花费：$${today.toFixed(2)}\n本周花费：$${week.toFixed(2)}${data.at ? `\n更新于 ${quotaAgeLong(data.at)}` : ''}\n点击查看详情`;
  return qfCard('opencode', 'OpenCode', slots, age, data.at ? `更新于 ${quotaAgeLong(data.at)}` : '', body, mini, tip);
}
function todayUsageSummary() {
  if (state.today_usage && state.today_usage.tokens != null) return state.today_usage;
  let tokens = 0, cost = 0, hasCost = false;
  for (const f of (state.films || [])) {
    if (f.budget) {
      tokens += Number(f.budget.today_tokens || 0);
      if (f.budget.today_cost != null) { cost += Number(f.budget.today_cost || 0); hasCost = true; }
    }
  }
  return { tokens, cost: hasCost && cost > 0 ? cost : null };
}
function providerHasUsage(prov) {
  const limits = state.limits || {};
  const quota = limits[prov] || (prov === 'claude' ? limits : {});
  // 左下角只展示可核对的用量。额度为 0% 是有效记录，缺字段才表示未知。
  if (prov === 'gemini') return quota.available && geminiQuotaReal(quota);
  if (prov === 'opencode') return Number(quota.today) > 0 || Number(quota.week) > 0;
  if (prov === 'codex') {
    const configured = cliAccts('codex');
    const accounts = configured.length ? configured : (quota.accounts || []);
    const samples = accounts.length ? accounts.filter((a) => !a.disabled && (!a.status || a.status === 'ok') && a.kind !== 'api' && a.quota?.billing !== 'usage').map((a) => a.quota || {}) : [quota];
    return samples.some((q) => codexLiveWin(q.five_hour)?.used_percentage != null || codexLiveWin(q.seven_day)?.used_percentage != null);
  }
  return quota.five_hour?.used_percentage != null || quota.seven_day?.used_percentage != null;
}
function providerInUse(prov) {
  return slotsForProv(prov).used > 0 || (state.cameras || []).some((c) => c.alive && c.provider === prov);
}
function sideFootHtml() {
  const L = state.limits || {};
  const claude = L.claude || (L.five_hour || L.seven_day ? L : null);
  const cards = [
    providerInUse('claude') || providerHasUsage('claude') ? renderClaudeCard(claude) : '',
    providerInUse('codex') || providerHasUsage('codex') ? renderCodexCard(L.codex) : '',
    providerInUse('gemini') || providerHasUsage('gemini') ? renderGeminiCard(L.gemini) : '',
    providerInUse('opencode') || providerHasUsage('opencode') ? renderOpenCodeCard(L.opencode) : '',
  ].join('');
  const tu = todayUsageSummary();
  const tokHtml = `今日 <b>${esc(fmtTok(tu.tokens || 0))}</b>${tu.cost ? ` · <b>$${Number(tu.cost).toFixed(2)}</b>` : ''}`;
  const tokTip = `今日 token 总数：${(tu.tokens || 0).toLocaleString()}${tu.cost ? `\n今日费用：$${Number(tu.cost).toFixed(4)}` : ''}`;
  const st = state.stages || { used: 0, by_account: [] };
  const byAcct = st.by_account || [];
  const execTip = '当前在跑执行者（不限并发）' + (byAcct.length ? '\n' + byAcct.map((x) => `${x.label}：${x.used} 个在跑`).join('\n') : '');
  const desks = state.desks || { used: 0, max: 3 };
  const reads = state.reads && state.reads.used ? ` · 只读 ${state.reads.used}/${state.reads.max}` : '';
  return `${cards ? `<div class="qf-wrap">${cards}</div>` : ''}
    <div class="qf-sum">
      <span class="qf-st" title="${esc(tokTip)}">${tokHtml}</span>
      <span class="qf-st" title="${esc(execTip)}">在跑 <b>${st.used || 0}</b></span>
      <span class="qf-st" title="同时在岗的子脑${reads ? `；${reads.slice(3)}` : ''}">子脑 <b>${desks.used}/${desks.max}</b></span>
    </div>`;
}
const resetReminderAttempts = new Map();
let resetModalBusy = false;
function maybeLocalResetReminders(account, credits) {
  if (REMOTE) return;
  const now = Date.now();
  for (const credit of credits) {
    if (!credit.ref || !credit.expires_at || credit.expires_at * 1000 <= now || credit.expires_at * 1000 - now > 72 * 3600000) continue;
    const key = `${account}:${credit.ref}`;
    if ((resetReminderAttempts.get(key) || 0) > now) continue;
    resetReminderAttempts.set(key, now + 300000);
    api('/api/reset/remind', {account, ref:credit.ref}).then(result => {
      resetReminderAttempts.set(key, Infinity);
      if (result.remind) toast('Codex 重置券将在 72 小时内到期');
    }).catch(() => {});
  }
}

function resetCreditsHtml(c, account, blocked) {
  if (!c) return blocked ? '<div class="hint">上次兑换结果待核对，暂不可再次兑换</div>' : '<div class="hint">重置券：暂不可用或正在查询</div>';
  const credits = Array.isArray(c.credits) ? c.credits : [];
  maybeLocalResetReminders(account, credits);
  const fmt = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'shortOffset'});
  const rows = credits.map(x => {
    const expiry = !x.expiry_known ? '期限未知' : x.expires_at == null ? '无到期时间' : fmt.format(new Date(x.expires_at * 1000));
    const soon = x.expires_at > Date.now() / 1000 && x.expires_at - Date.now() / 1000 <= 72 * 3600;
    return `<div class="hint">${x.type === 'codexRateLimits' ? 'Codex 额度重置券' : '未知类型'} · ${esc(expiry)}${soon ? ' · 即将到期' : ''}</div>`;
  }).join('');
  const button = !REMOTE && !blocked && c.available_count > 0 && credits.some(x => x.ref && x.type === 'codexRateLimits' && x.expiry_known)
    ? `<button class="btn small" data-reset-account="${esc(account)}">立即重置</button>` : '';
  return `<div class="reset-credit-info"><div class="hint">重置券：${esc(String(c.available_count))} 次 · 更新于 ${esc(fmt.format(new Date(c.at * 1000)))}</div>${rows}${c.credits === null ? '<div class="hint">券详情暂不可用</div>' : ''}${blocked ? '<div class="hint">上次兑换结果待核对，暂不可再次兑换</div>' : ''}${button}</div>`;
}

async function openLocalReset(account) {
  try {
    const [result, capability] = await Promise.all([api('/api/reset/details?account=' + encodeURIComponent(account)), api('/api/reset/capabilities')]);
    const d = result.details, now = Date.now() / 1000;
    const credits = (d?.reset_credits?.credits || []).filter(x => x.ref && x.type === 'codexRateLimits' && x.expiry_known && (x.expires_at == null || x.expires_at > now))
      .sort((a, b) => (a.expires_at ?? Infinity) - (b.expires_at ?? Infinity));
    if (!d || !credits.length) return toast('没有可验证的重置券');
    const fmt = new Intl.DateTimeFormat('zh-CN', {year:'numeric', month:'numeric', day:'numeric', hour:'2-digit', minute:'2-digit', timeZoneName:'shortOffset'});
    const expiry = c => c.expires_at == null ? '无到期时间' : fmt.format(new Date(c.expires_at * 1000));
    const pct = x => x == null ? '未知' : `${x}%`;
    openModal(`<h2>使用 Codex 重置券</h2><div class="form">
      <p>设备：${esc(d.device)}<br>账号：${esc(d.email)}<br>范围：Codex 额度重置<br>当前用量：主要 ${esc(pct(d.usage.primary))}，次要 ${esc(pct(d.usage.secondary))}</p>
      <label>重置券<select id="resetCredit">${credits.map((c, i) => `<option value="${i}">${esc(expiry(c))}</option>`).join('')}</select></label>
      <p>使用后不可撤销。接下来通过本机系统生物识别验证，即确认使用所选券。</p>
      ${capability.available ? '' : '<p class="hint">系统验证或安全协调服务不可用，暂不能兑换。</p>'}
      <div class="api-actions"><button class="btn" data-close>取消</button><button class="btn primary" id="resetVerify" ${capability.available ? '' : 'disabled'}>验证并重置</button></div></div>`);
    $('#resetVerify').onclick = async ev => {
      const button = ev.currentTarget, selected = credits[Number($('#resetCredit').value)];
      button.disabled = true;
      resetModalBusy = true;
      const cancel = $('[data-close]', $('#modalBox'));
      if (cancel) cancel.disabled = true;
      try {
        const prepared = (await api('/api/reset/prepare', {account, ref:selected.ref})).confirmation;
        if (!prepared || prepared.account !== d.email || prepared.device !== d.device || prepared.expires_at !== selected.expires_at ||
            JSON.stringify(prepared.usage) !== JSON.stringify(d.usage)) throw new Error('账号、券或用量已变化，请重新查看');
        try { sessionStorage.setItem('mashu.reset.pending', prepared.token); } catch (_) {}
        const r = await api('/api/reset/confirm', {token:prepared.token});
        const messages = {reset:'重置完成', alreadyRedeemed:'这次重置已完成', nothingToReset:'当前没有可重置的额度', noCredit:'没有可用重置券', notDispatched:'账号、券或用量已变化，未执行兑换', unknown:'结果未确认，请勿重复尝试'};
        if (r.outcome !== 'unknown') { try { sessionStorage.removeItem('mashu.reset.pending'); } catch (_) {} }
        resetModalBusy = false;
        closeModal(); toast(messages[r.outcome] || '结果未确认，请勿重复尝试');
      } catch (e) { resetModalBusy = false; if (!await checkLocalReset(e.status === 409)) toast(e.message); button.disabled = false; if (cancel) cancel.disabled = false; }
    };
  } catch (e) { toast(e.message); }
}

async function checkLocalReset(definitiveFailure = false) {
  if (REMOTE) return false;
  let token; try { token = sessionStorage.getItem('mashu.reset.pending'); } catch (_) {}
  if (!token) return false;
  try {
    const status = (await api('/api/reset/status', {token})).status;
    const messages = {reset:'上次重置已完成', alreadyRedeemed:'上次重置已完成', nothingToReset:'上次没有可重置的额度', noCredit:'上次没有可用重置券', notDispatched:'上次信息已变化，未执行兑换'};
    if (messages[status?.outcome]) {
      sessionStorage.removeItem('mashu.reset.pending'); toast(messages[status.outcome]);
    } else if (definitiveFailure && status?.state === 'prepared') {
      sessionStorage.removeItem('mashu.reset.pending');
      toast('验证未通过，未执行兑换');
    } else if (status?.recoverable) {
      toast('上次兑换结果待核对，可继续同一次操作', async () => {
        try {
          const result = await api('/api/reset/recover', {token});
          if (result.outcome && result.outcome !== 'unknown') {
            sessionStorage.removeItem('mashu.reset.pending');
            const text = {reset:'重置完成', alreadyRedeemed:'重置已完成', nothingToReset:'当前没有可重置的额度', noCredit:'没有可用重置券'};
            toast(text[result.outcome] || '已核对');
          } else toast('结果仍未确认，请勿重复尝试');
        } catch (_) { toast('结果仍未确认，请勿重复尝试'); }
      }, '核对并重试');
    } else toast('上次兑换结果待核对，请勿重复尝试');
  } catch (_) { toast('上次兑换结果待核对，请勿重复尝试'); }
  return true;
}

function quotaPopHtml(prov) {
  const L = state.limits || {}, V = state.vendors || {};
  const rst = (w) => (w && w.resets_at ? resetText(w.resets_at) : '');
  const sl = slotsForProv(prov);
  const slots = slotCellsHtml(sl.used, `${PROV_CN[prov] || prov} 当前 ${sl.used} 个执行者在跑`);
  let title = PROV_CN[prov] || prov, body = '', at = null;
  if (prov === 'claude') {
    const cl = L.claude || (L.five_hour || L.seven_day ? L : {}) || {};
    const ce = V.claude || {};
    at = cl.at;
    body = `<div class="qpop-sub">${esc(ce.email || '本机 Claude 登录')}${ce.org_type ? ` · ${esc(ce.org_type.replace(/^claude_/, ''))}` : ''}</div>`
      + quotaBars([
        ['5 小时', cl.five_hour ? cl.five_hour.used_percentage : null, cl.five_hour ? rst(cl.five_hour) : '等会话的状态栏报上来'],
        ['本周', cl.seven_day ? cl.seven_day.used_percentage : null, cl.seven_day ? rst(cl.seven_day) : '等会话的状态栏报上来'],
      ]);
  } else if (prov === 'codex') {
    const cx = cliAccts('codex');
    const list = cx.length ? cx : ((L.codex && L.codex.accounts) || []);
    at = list.reduce((m, a) => Math.max(m, (a.quota && a.quota.at) || 0), (L.codex && L.codex.at) || 0) || null;
    if (list.length) {
      body = list.map((a) => {
        const q = a.quota || {};
        const run = sl.perAcct[a.id] || 0;
        const head = `<div class="qpop-sub"><b>${esc(acctName(a))}</b> <span class="ac-id">${esc(a.id)}</span>${a.plan ? ` <i class="ac-plan">${esc(a.plan)}</i>` : ''} · <span class="ac-st acs-${esc(a.disabled ? 'off' : a.status || '')}">${esc(a.disabled ? '已禁用' : a.status_cn || a.status || '')}</span> · ${run} 个在跑</div>`;
        if (a.kind === 'api' || q.billing === 'usage') return head + `<div class="hint">按量计费${a.base_url ? ` · ${esc(a.base_url)}` : ''}</div>`;
        return head + quotaBars([
          ['5 小时', q.five_hour ? q.five_hour.used_percentage : null, q.five_hour ? rst(q.five_hour) : '等会话报上来'],
          ['本周', q.seven_day ? q.seven_day.used_percentage : null, q.seven_day ? rst(q.seven_day) : '等会话报上来'],
        ]) + (a.reset_credits?.available_count > 0 && [q.five_hour, q.seven_day].some(w => w && w.used_percentage >= 90)
          ? '<div class="hint">额度较低，可选择重置券</div>' : '') + resetCreditsHtml(a.reset_credits, a.id, a.reset_blocked);
      }).join('');
    } else {
      const c = L.codex || {};
      body = quotaBars([
        ['5 小时', c.five_hour ? c.five_hour.used_percentage : null, c.five_hour ? rst(c.five_hour) : '等会话报上来'],
        ['本周', c.seven_day ? c.seven_day.used_percentage : null, c.seven_day ? rst(c.seven_day) : '等会话报上来'],
      ]);
    }
  } else if (prov === 'gemini') {
    title = 'Gemini（agy）';
    const gm = cliAccts('gemini')[0];
    const gq = (gm && gm.quota) || L.gemini || {};
    const err = (gm && gm.error) || (L.gemini && L.gemini.error) || '';
    at = gq.at;
    const head = `<div class="qpop-sub">${esc(gm ? acctName(gm) : '本机 agy 登录')}${gm && gm.status_cn ? ` · ${esc(gm.status_cn)}` : ''}${err ? ` · <span class="qpop-err">${esc(err)}</span>` : ''}</div>`;
    if (geminiQuotaReal(gq)) {
      const groups = (gq.groups || []).filter((g) => Array.isArray(g.buckets) && g.buckets.length);
      if (groups.length) {
        body = head + groups.map((g) => {
          const rows = g.buckets.map((b) => ({ name: `${g.label || g.name} · ${b.window_label || b.window}`, remaining: b.remaining, reset: b.reset }));
          return `<div class="qpop-grp"><div class="qpop-gh">${esc(g.label || g.name)}${g.description ? ` <span class="hint-inline">${esc(g.description)}</span>` : ''}</div>${geminiQuotaBars(rows)}</div>`;
        }).join('');
      } else {
        body = head + geminiQuotaBars(gq.models || []);
      }
    } else {
      body = head + `<div class="hint">额度未知（麻薯不再查 Gemini 额度${err ? `：${esc(err)}` : ''}）</div>`;
    }
  } else if (prov === 'opencode') {
    const oc = L.opencode || {};
    at = oc.at;
    body = oc.today != null || oc.week != null
      ? `<div class="vd-q"><div class="vd-qr"><span>今日花费</span><b class="vd-unk">$${Number(oc.today || 0).toFixed(2)}</b></div><div class="vd-qr"><span>本周花费</span><b class="vd-unk">$${Number(oc.week || 0).toFixed(2)}</b></div></div>`
      : `<div class="hint">${oc.installed === false ? '未安装 OpenCode' : '暂无花费数据'}</div>`;
  }
  return `<div class="qpop-hd"><b>${esc(title)}</b>${slots}${at ? `<span class="qf-age">更新于 ${esc(quotaAgeLong(at))}</span>` : ''}<button class="qpop-x" data-qpop-close title="关闭">×</button></div>
    <div class="qpop-body">${body}</div>
    <div class="qpop-ft"><button class="btn small primary" data-qpop-go="${esc(prov)}">去模型池 →</button></div>`;
}
function closeQuotaPop() {
  quotaPopProv = null;
  const el = $('#quotaPop');
  if (el) el.remove();
}
function openQuotaPop(prov) {
  if (quotaPopProv === prov && $('#quotaPop')) return closeQuotaPop();
  quotaPopProv = prov;
  let el = $('#quotaPop');
  if (!el) {
    el = document.createElement('div');
    el.id = 'quotaPop';
    el.className = 'qpop';
    document.body.appendChild(el);
  }
  el.innerHTML = quotaPopHtml(prov);
}
document.addEventListener('click', (ev) => {
  const reset = ev.target.closest('[data-reset-account]');
  if (reset) { ev.stopPropagation(); closeQuotaPop(); openLocalReset(reset.dataset.resetAccount); return; }
  const close = ev.target.closest('[data-qpop-close]');
  if (close) return closeQuotaPop();
  const goBtn = ev.target.closest('[data-qpop-go]');
  if (goBtn) {
    const prov = goBtn.dataset.qpopGo;
    closeQuotaPop();
    acctSection = 'providers';
    if (isMobile()) openDrawerView('accounts');
    else setView('accounts');
    renderAccounts();
    const card = document.getElementById(`vd-${prov}`);
    const group = card?.closest('details');
    if (group) { openDetails.add(group.dataset.dkey); group.open = true; }
    if (card) flashTo(card.id);
    return;
  }
  const card = ev.target.closest('[data-quota-pop]');
  if (card) { ev.stopPropagation(); openQuotaPop(card.dataset.quotaPop); return; }
  if (quotaPopProv && !ev.target.closest('#quotaPop')) closeQuotaPop();
});
document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && quotaPopProv) closeQuotaPop(); });

// ---------- 按账号分组（#8）：项目有 .mashu/accounts.json 时，侧栏、项目页功能列表、工作流面板按账号分组 / 筛选；没有就完全照旧 ----------
let acctSel = loadJSON('mashu.acct', {});          // 项目 id → 工作流面板选中的账号 id（缺省 = 全部）
const ACCT_C = ['var(--blue)', 'var(--purple)', 'var(--green)', 'var(--amber)', 'var(--red)'];
function acctsOf(f) { const a = f && f.accounts; return a && (a.accounts || []).length ? a : null; }
function acctOfSeq(f, s) { return s.account || (acctsOf(f) || {}).default || ''; }
function acctDot(f, id) { const i = acctsOf(f).accounts.findIndex((a) => a.id === id); return `<i class="acct-dot" style="--ac:${i < 0 ? 'var(--faint)' : ACCT_C[i % ACCT_C.length]}"></i>`; }
function curAcct(f) { const a = acctsOf(f); const v = a && acctSel[f.id]; return v && a.accounts.some((x) => x.id === v) ? v : ''; }
function acctGroups(f, list, sOf = (x) => x) { return acctsOf(f).accounts.map((a) => [a, list.filter((x) => acctOfSeq(f, sOf(x)) === a.id)]); }

function renderStatusBoard() {
  const keys = state.films.flatMap((f) => f.sequences.filter((s) => s.status !== 'archived').map((s) => seqStateKey(f, s)));
  const counts = FILTERS.map(([id, label]) => [id, label, keys.filter((k) => inFilter(k, id)).length]);
  const html = counts.map(([id, label, n]) => {
    const on = (sideFilter || 'all') === id;
    return `<button class="fcap f-${id} ${on ? 'on' : ''} ${n ? '' : 'zero'}" data-sfilter="${id}" aria-pressed="${on}" title="只看「${label}」的功能">${label}<b>${n}</b></button>`;
  }).join('');
  const el = $('#statusBoard');
  if (el._html !== html) { el.innerHTML = html; el._html = html; }
  const select = $('#drawerFilter');
  const options = counts.map(([id, label, n]) => `<option value="${id}">${label} ${n}</option>`).join('');
  if (select._html !== options) { select.innerHTML = options; select._html = options; }
  select.value = sideFilter || 'all';
}

function renderSide() {
  renderStatusBoard();
  const a = state.assistant;
  const q = query.trim().toLowerCase();
  const hit = (...xs) => !q || xs.join(' ').toLowerCase().includes(q);
  const pass = (k) => inFilter(k);
  const showingMatches = Boolean(q || sideFilter);
  const mobile = isMobile();
  const identity = $('#drawerIdentity');
  const identityHtml = `${deviceAvatar()}<b>${esc(MASHU_NAME || '麻薯')}</b>`;
  if (identity._html !== identityHtml) { identity.innerHTML = identityHtml; identity._html = identityHtml; }
  // 1. 主脑入口
  const aState = needOf(inboxOf(null)) || camState(a, 'off');
  const aLive = liveBusy(MAIN);
  const aDet = compactSideDetail(a?.detail || state.assistant_detail || '', a?.detail_since ?? state.assistant_detail_since, aState, MAIN);
  const aTone = detailTone(aState, aLive);
  const boxHtml = `<div class="mashu-box">
    <div class="row main-row ${current === MAIN ? 'active' : ''}" data-go="${MAIN}" title="麻薯主脑：主对话">
      ${deviceAvatar()}
      <div class="meta"><div class="t">${esc(MASHU_NAME || '麻薯')}</div>
        <div class="s st-line ${aTone}" title="${esc(aDet.full)}">${sdot(aLive ? liveKey(MAIN) : aState)}<span class="st-t">${esc(aDet.text || ST[aState] || '')}</span>${aDet.age ? `<span class="st-age">${esc(aDet.age)}</span>` : ''}${ctxChip(a)}</div></div>
      ${unreadBadge([MAIN])}</div>
    <button class="ghost-btn" data-theme-toggle title="切换主题"></button>
  </div>`;
  if ($('#assistantItem')._html !== boxHtml) { $('#assistantItem').innerHTML = boxHtml; $('#assistantItem')._html = boxHtml; applyTheme(); }

  const html = [];
  // 2. 项目与功能：已读结果收起，未读、当前会话和筛选结果保留在列表
  const archAll = [];
  const blocked = [];
  for (const f of state.films) {
    const archived = f.sequences.filter((s) => s.status === 'archived');
    const all = f.sequences.filter((s) => s.status !== 'archived').map((s) => {
      const k = seqStateKey(f, s);
      if (mobile && k === 'blocked') blocked.push(seqCh(f, s));
      return [s, liveBusy(seqCh(f, s)) && ST_RANK[k] > 2 ? 'busy' : k, k];
    });
    const matches = (s) => hit(f.title, f.id, s.title, s.key, s.crew?.name || s.last?.name || '');
    const seqs = all.filter(([s, , k]) => pass(k) && matches(s))
      .sort((x, y) => (ST_RANK[x[1]] ?? 9) - (ST_RANK[y[1]] ?? 9));
    // 先收集归档，项目被折叠或被搜索隐藏时仍可命中。
    const seqRow = ([s, , k]) => {
      const ch = seqCh(f, s);
      const c = s.crew;
      const who = (c || s.last)?.name || '';
      const busy = k === 'busy' || (k !== 'archived' && !inFilter(k, 'need') && liveBusy(ch));
      const fresh = k === 'done' && unseenDone(s);
      const sDet = compactSideDetail(s.detail || '', s.detail_since, k, ch, s.waits, s.waited_by);
      const sTone = detailTone(k, busy);
      const fallback = who ? `「${who}」` : (s.num != null ? `#${s.num}` : '');
      const subTxt = sDet.text || (mobile ? '' : fallback);
      const rowTip = `${f.title} #${s.num ?? ''} ${s.title}${who ? ` · 「${who}」` : ''}${sDet.full ? `\n${sDet.full}` : ''}${s.transfers?.length ? `\n流转：${xferTitle(s)}` : ''}`;
      const act = s.hub ? '' : k !== 'archived' ? `<button class="row-act" data-cam="archive" data-ref="${esc(ch)}" aria-label="归档" title="归档：收进「已归档」（在跑的执行者会先停掉）">${icon('archive', 13)}</button>`
        : `<button class="row-act" data-cam="unarchive" data-ref="${esc(ch)}" aria-label="取消归档" title="取消归档">${icon('undo', 13)}</button>`;
      html.push(`<div class="row seq-row ${s.num != null ? 'has-num' : ''} ${current === ch ? 'active' : ''} ${busy ? 'is-busy' : ''} ${fresh ? 'fresh' : ''}" data-go="${esc(ch)}" title="${esc(rowTip)}">
        ${fresh ? '<span class="fresh-dot" title="已完成，还没看结果"></span>' : ''}
        ${s.num != null ? `<span class="seq-num">${esc(s.num)}</span>` : ''}
        <div class="meta"><div class="t-line"><span class="t">${esc(s.title)}</span>${busy && !['busy', 'stuck', 'apierr'].includes(k) ? pill(liveKey(ch)) : pill(k)}${k === 'archived' ? '' : unreadBadge([ch])}${act}</div>
          <div class="st-detail ${sDet.text ? sTone : 'dim'}" title="${esc(sDet.full || fallback)}">${busy ? '<span class="dots"><i></i><i></i><i></i></span>' : ''}${xferTag(s, true)}${subTxt ? `<span class="st-dt">${esc(subTxt)}</span>` : ''}${segBar(s)}${ctxChip(c)}${sDet.age ? `<span class="st-age">${esc(sDet.age)}</span>` : ''}</div></div></div>`);
    };
    if (archived.length && !sideFilter) {
      const rows = archived.filter(matches).sort((x, y) => (y.archived_at || 0) - (x.archived_at || 0));
      archAll.push([f, archived.length, rows, seqRow]);
    }
    const bots = botsOf(f), multi = true, dBot = defBot(f);     // 三层固定：工作区是卡片标题，bot 各占一行，worker 挂在自己的 bot 下面
    const bk = multi ? brainStateBot(f, dBot) : brainState(f);
    if (showingMatches && !seqs.length && !(pass(bk) && hit(f.title, f.id)) && !(multi && bots.some((b) => hit(b.name)))) continue;
    const nRun = all.filter(([, k]) => ['busy', 'followup', 'relay', 'queued', 'waiting', 'peer'].includes(k)).length;
    const nLive = all.length;
    const subChs = all.map(([s]) => seqCh(f, s));
    const botChs = bots.map((b) => b.channel);
    const fLive = liveBusy(dBot.channel) && !inFilter(bk, 'need');
    const fDet = compactSideDetail(dBot.detail || f.detail || dBot.producer?.detail || '', dBot.detail_since ?? f.detail_since ?? dBot.producer?.detail_since, bk, dBot.channel, dBot.waits);
    const fTone = detailTone(bk, fLive);
    const inFilm = chFilmOf(current) === f.id;
    const defaultClosed = mobile && !inFilm && !fLive && inFilter(bk, 'idle') &&
      all.every(([s, k]) => (inFilter(k, 'idle') || (k === 'done' && !unseenDone(s))) && !unreadList(seqCh(f, s)).length) &&
      !botChs.some((c) => unreadList(c).length);
    const closed = collapsed[f.id] ?? defaultClosed;
    const open = !closed || showingMatches;
    html.push(`<div class="film-card ${inFilm ? 'cur' : ''} ${open && (nLive || acctsOf(f) || multi) ? 'open' : ''} ${multi ? 'multi-bot' : ''}">`);   // 一个项目一张卡：bot（子脑）+ 它名下的功能会话
    html.push(`<div class="film-head ${!multi && current === dBot.channel ? 'active' : ''}" data-go="${esc(dBot.channel)}" title="麻薯在 ${esc(f.title)} 的${multi ? ' bot' : '子脑'} · ${esc(f.path)}">
      <div class="fh-top">
        <button class="caret ${open ? 'open' : ''}" data-toggle="${esc(f.id)}" data-default-closed="${defaultClosed}" aria-expanded="${open}" aria-label="${open ? '收起' : '展开'}功能" ${showingMatches ? 'disabled' : ''}>${icon('chev-r', 12)}</button>
        ${multi ? '' : sdot(fLive ? liveKey(dBot.channel) : bk)}<span class="ft">${esc(f.title)}</span>
        <span class="fc">${bots.length > 1 ? `${bots.length} 个 bot` : ''}${nRun ? `${bots.length > 1 ? ' · ' : ''}${nRun} 在跑` : ''}</span>
        ${multi ? '' : `${unreadBadge(open ? [dBot.channel] : [dBot.channel, ...subChs])}${ctxChip(dBot.producer)}${fLive && !['busy', 'stuck', 'apierr'].includes(bk) ? pill(liveKey(dBot.channel)) : pill(bk)}`}
        ${f.hub ? '' : `<button class="mini-btn" data-addbot="${esc(f.id)}" aria-label="添加 bot" title="添加 bot：给这个项目再加一个长期负责某一块的 bot">${icon('plus', 13)}<span class="mb-t">bot</span></button>
        <button class="mini-btn" data-pitch="${esc(f.id)}" aria-label="新功能" title="新功能">${icon('plus', 13)}</button>`}
      </div>
      ${!multi && fDet.text ? `<div class="fh-detail ${fTone}" title="${esc(fDet.full)}"><span class="st-dt">${esc(fDet.text)}</span>${fDet.age ? `<span class="st-age">${esc(fDet.age)}</span>` : ''}</div>` : ''}</div>`);
    if (!open) { html.push('</div>'); continue; }
    // 一组功能（一个 bot 名下的，或没建过新 bot 时项目的全部）：进行中的 + 已读完成的折叠
    const seqBlock = (rowsAll, rowsShown, foldKey) => {
      const nDone = rowsAll.filter(([s, , k]) => k === 'done' && !s.blocker && (!s.check_review || s.check_review.status !== 'pending')).length;
      const completed = new Set(showingMatches ? [] : rowsShown.filter(([s, displayState, k]) => {
        const ch = seqCh(f, s);
        return ['done', 'idle', 'off', 'rest'].includes(displayState) && ch !== current && !unseenDone(s) && !unreadList(ch).length;
      }));
      const active = rowsShown.filter((row) => !completed.has(row));
      if (acctsOf(f)) {
        for (const [a, items] of acctGroups(f, active, (x) => x[0])) {
          if (!items.length) continue;
          const ak = `acct:${f.id}:${a.id}`;
          const aOpen = !collapsed[ak] || showingMatches;
          html.push(`<div class="acct-head"${showingMatches ? '' : ` data-toggle="${esc(ak)}"`} title="${esc(a.account ? `账号「${a.account}」` : a.name)}">
            <span class="caret ${aOpen ? 'open' : ''}">${icon('chev-r', 11)}</span>${acctDot(f, a.id)}<span>${esc(a.name)}</span><b>${items.length}</b></div>`);
          if (aOpen) items.forEach(seqRow);
        }
      } else active.forEach(seqRow);
      if (completed.size || nDone) {
        const key = `side-done:${foldKey}`;
        html.push(`<details class="chat-fold side-done" data-dkey="${esc(key)}" ${detailsOpen(key)}><summary>${icon('chev-r', 11)}${completed.size ? `没动静（${completed.size}）` : '归档已完成'}</summary>`);
        if (acctsOf(f)) {
          for (const [a, items] of acctGroups(f, [...completed], (x) => x[0])) {
            if (!items.length) continue;
            html.push(`<div class="arch-film">${acctDot(f, a.id)} ${esc(a.name)}</div>`);
            items.forEach(seqRow);
          }
        } else completed.forEach(seqRow);
        if (nDone) html.push(`<div class="film-bulk"><button class="bulk-arch-btn" data-cam="archive-all-done" data-film="${esc(f.id)}" title="一键归档本项目全部已完成的功能">${icon('archive', 12)}<span>归档全部已完成（${nDone}）</span></button></div>`);
        html.push('</details>');
      }
    };
    if (!multi) {
      seqBlock(all, seqs, f.id);
      if (!f.sequences.length) html.push(`<div class="cand seq-empty"><span>还没有功能</span><button data-pitch="${esc(f.id)}">${icon('plus', 12)}新功能</button></div>`);
    } else {
      for (const b of bots) {          // bot 层级：先是 bot，再是它名下的 worker
        const bs = brainStateBot(f, b);
        const bLive = liveBusy(b.channel) && !inFilter(bs, 'need');
        const bDet = compactSideDetail(b.detail || b.producer?.detail || '', b.detail_since ?? b.producer?.detail_since, bs, b.channel, b.waits);
        const mine = (list) => list.filter((row) => botOfSeq(f, row[0]) === b.id);
        const bAll = mine(all), bShown = mine(seqs);
        const bShow = !showingMatches || hit(b.name) || bShown.length;
        if (!bShow) continue;
        const bNrun = bAll.filter(([, k]) => ['busy', 'followup', 'relay', 'queued', 'waiting', 'peer'].includes(k)).length;
        html.push(`<div class="bot-row ${current === b.channel ? 'active' : ''}" data-go="${esc(b.channel)}" title="${esc(`${b.name}${b.is_default ? '（默认 bot）' : ''}${b.scope_text ? `\n负责：${b.scope_text}` : ''}${b.purpose ? `\n用途：${b.purpose}` : ''}`)}">
          <div class="br-top">${sdot(bLive ? liveKey(b.channel) : bs)}<span class="bn">${esc(b.name)}</span>${b.is_default && bots.length > 1 ? '<span class="bot-tag">默认</span>' : ''}
          <span class="fc">${bNrun ? `${bNrun} 在跑` : ''}</span>
          ${b.needs ? `<span class="badge gold" title="${b.needs} 件等你">${b.needs}</span>` : ''}${unreadBadge([b.channel])}${ctxChip(b.producer)}${bLive && !['busy', 'stuck', 'apierr'].includes(bs) ? pill(liveKey(b.channel)) : pill(bs)}</div>
          ${bDet.text ? `<div class="fh-detail ${detailTone(bs, bLive)}" title="${esc(bDet.full)}"><span class="st-dt">${esc(bDet.text)}</span>${bDet.age ? `<span class="st-age">${esc(bDet.age)}</span>` : ''}</div>` : ''}</div>`);
        seqBlock(bAll, bShown, `${f.id}@${b.id}`);
      }
    }
    html.push('</div>');
  }
  // 3. 项目之外的历史与登记入口
  const nArch = archAll.reduce((n, [, total]) => n + total, 0);
  const archivedMatches = archAll.filter(([, , rows]) => rows.length);
  if (!state.films.length && !teamTried) html.push('<div class="cand"><span>正在取工作区…</span></div>');
  else if (!state.films.length) html.push('<div class="cand"><span>还没有项目。点上面的 ＋ 登记，或在主对话里让麻薯登记。</span></div>');
  else if (showingMatches && !html.length && !archivedMatches.length) html.push('<div class="cand"><span>没有符合条件的项目或功能</span></div>');
  if (archivedMatches.length) {
    const aOpen = !!collapsed['archOpen:_all'] || !!q;
    html.push(`<button class="group-title arch-title" data-toggle="archOpen:_all" aria-expanded="${aOpen}" ${q ? 'disabled' : ''}><span>${icon('archive', 11)}已归档（${nArch}）</span><span class="caret ${aOpen ? 'open' : ''}">${icon('chev-r', 12)}</span></button>`);
    if (aOpen) {
      html.push('<div class="arch-all">');
      for (const [f, , rows, row] of archivedMatches) {
        html.push(`<div class="arch-film">${esc(f.title)}</div>`);
        rows.forEach((s) => row([s, 'archived', 'archived']));
      }
      html.push('</div>');
    }
  }
  const candsClosed = collapsed._cands ?? true;
  html.push(`<button class="group-title" data-toggle="_cands" data-default-closed="true" aria-expanded="${!candsClosed}"><span>未登记的文件夹${candidates ? `（${candidates.length}）` : ''}</span><span class="caret ${candsClosed ? '' : 'open'}">${icon('chev-r', 12)}</span></button>`);
  if (!candsClosed) {
    if (!candidates) { html.push('<div class="cand"><span>扫描中…</span></div>'); loadCandidates(); } else {
      for (const c of candidates.slice(0, 80)) {
        html.push(`<div class="cand"><span title="${esc(c.path)}">${esc(c.name)}${c.git ? '' : ' <small>(非 git)</small>'}</span>
          <button data-greenlight="${esc(c.path)}">登记</button></div>`);
      }
      if (!candidates.length) html.push('<div class="cand"><span>没有未登记的文件夹</span></div>');
    }
  }
  const setH = (sel, h) => { const e = $(sel); if (e._html !== h) { e.innerHTML = h; e._html = h; } };
  // 4. 手机快捷入口：按会话合并待办，优先定位审批卡。
  if (mobile) {
    const pending = new Map(blocked.map((ch) => [ch, []]));
    for (const r of state.inbox || []) {
      const { ch } = pendingCardTarget(r);
      if (!pending.has(ch)) pending.set(ch, []);
      pending.get(ch).push(r);
    }
    const links = [...new Set([current, ...pending.keys(), MAIN])].flatMap((ch) => {
      const [f, s] = seqOf(ch);
      if (ch !== MAIN && (!f || (ch.includes('/') && !s))) return [];
      const list = pending.get(ch) || [];
      const need = needOf(list) || (pending.has(ch) ? 'blocked' : null);
      const r = need === 'approve' ? list.find((r) => r.gate || r.kind === 'confirm') : list[0];
      let k = need || (s ? seqStateKey(f, s) : f ? brainState(f) : aState);
      if (k !== 'archived' && !inFilter(k, 'need') && liveBusy(ch)) k = liveKey(ch);
      const title = s ? s.title : f ? f.title : MASHU_NAME || '麻薯';
      const subtitle = s ? f.title : f ? '项目对话' : '主脑';
      const fresh = s && unseenDone(s);
      const unread = unreadList(ch).length;
      return [{ ch, need, html: `<button class="drawer-session ${ch === current ? 'active' : ''}" data-go="${esc(ch)}"${r ? ` data-focus="${esc(pendingCardTarget(r).focus)}"` : ''}>
        <span class="drawer-session-label"><strong>${esc(title)}</strong><small>${esc(subtitle)}</small></span>
        ${fresh && k === 'done' ? '<span class="pill st-done">完成待查看</span>' : pill(k)}${unread ? `<span class="badge" aria-label="${unread} 条未读">${unread}</span>` : ''}${icon('chev-r', 13)}</button>` }];
    });
    const currentLink = links.find((item) => item.ch === current);
    const needLinks = links.filter((item) => item.need && item.ch !== current)
      .sort((x, y) => ST_RANK[x.need] - ST_RANK[y.need]);
    const mainLink = links.find((item) => item.ch === MAIN && item.ch !== current && !item.need);
    setH('#drawerSessionTitle', currentLink ? '当前会话' : needLinks.length ? '需要我' : '会话');
    setH('#drawerSessions',
      (currentLink?.html || '') +
      (needLinks.length ? (currentLink ? '<h2>需要我</h2>' : '') + needLinks.map((item) => item.html).join('') : '') +
      (mainLink?.html || ''));
  }
  setH('#slate', html.join(''));
  setH('#sideFoot', sideFootHtml());
  const sf = $('#sideFoot');
  if (sf) {
    sf.classList.remove('qf-compact');
    if (sf.scrollHeight > 220) sf.classList.add('qf-compact');
  }
  if (quotaPopProv && $('#quotaPop')) $('#quotaPop').innerHTML = quotaPopHtml(quotaPopProv);
  const tr = $('#tabsRight');
  const tmuxCmd = `tmux attach -t ${state.tmux || 'mashu-studio'}`;
  const rel = releaseSummary();
  loadGwMe();
  const gwKey = GW_ME ? `${GW_ME.username}|${GW_ME.role}|${GW_ME.perm}` : '';
  const relKey = JSON.stringify(rel);
  const trKey = `${tmuxCmd}|${relKey}|${gwKey}`;
  if (tr._cmd !== trKey) {
    tr._cmd = trKey;
    tr.innerHTML = `${GW_ME ? `<a class="ghost-btn gw-user" href="${esc(GW_ME.main_origin)}/?tab=me" target="_blank" rel="noopener" title="${esc(`当前网关账号：${GW_ME.username}（${GW_ROLE[GW_ME.role] || GW_ME.role}）· 对「${GW_ME.device}」${GW_ME.perm === 'control' ? '可控制' : '只读'}\n点击进入网关账号管理（改密码、设备、分享、账号）`)}"><span class="gw-user-name">${esc(GW_ME.username)}</span><span class="gw-user-role">${esc(GW_ROLE[GW_ME.role] || GW_ME.role)}</span></a>` : ''}${relCapHtml(rel)}
      <button class="ghost-btn restart-btn ${rel.stale ? 'stale' : ''}${rel.busy ? ' busy' : ''}" data-restart ${rel.busy ? 'disabled' : ''} title="${esc(rel.btnTitle)}">${icon('restart', 14)}<span>${esc(rel.btnText)}</span></button>
      <span class="tmux" data-copy="${esc(tmuxCmd)}" title="点击复制：${esc(tmuxCmd)}">${icon('terminal', 13)}<span class="tmux-text">${esc(tmuxCmd)}</span></span>
      <button class="ghost-btn" data-palette title="跳转 / 命令（⌘K）"><span class="kbd">⌘K</span></button>
      <button class="ghost-btn layout-btn${layout.right.length || layout.bottom.length ? ' active' : ''}" data-layout-menu title="网页布局 / 分屏（也可直接拖动顶部标签到右侧或底部；⌘\\ 开关右侧栏）">${icon('layout', 16)}</button>`;
  }
  const pop = $('#relPop');
  if (pop) { const h = relPopHtml(rel); if (pop._html !== h) { pop.innerHTML = h; pop._html = h; } }
  gwHeadNotify();
  const modalSame = $('#restartSameBtn');
  if (modalSame) modalSame.disabled = rel.busy;
  const modalRel = $('[data-release]');
  if (modalRel) modalRel.disabled = rel.busy;
}
// 发布状态压成一个小胶囊（#71）：只在「有待发布 / 发布或重启进行中 / 上次失败或回滚」时出现，三段长文字收进点开的详情弹层
// （线上版本、待发提交、发布请求、进行中、上次结果、重启按钮）。纯数据，本机网页画在标签栏右侧，嵌在网关里时交给网关顶栏画（gwHeadNotify）。
function releaseSummary() {
  const rt = state.runtime || null;
  const shortSha = rt && rt.sha ? String(rt.sha).slice(0, 7) : '';
  const headSha = rt && rt.head ? String(rt.head).slice(0, 7) : shortSha;
  const ahead = Number((rt && rt.ahead) || 0);
  const stale = !!state.server?.stale;       // 只看服务进程比快照旧；有新提交不算（按钮只重启不换版本，用户 #402）
  const inProg = (rt && rt.in_progress) || null;
  const busy = restartBusy || !!inProg;
  const unreleased = !!shortSha && headSha !== shortSha;    // main HEAD 不是线上快照：有未上线提交（#110）
  const requested = !!(rt && rt.release_requested);          // 这个 HEAD 已经替主脑排过发布请求
  const pend = (rt && rt.pending_release) || null;            // #12：有未上线提交或未结的发布请求
  const res = runtimeResultView(rt, busy);
  const commits = Number((pend && pend.commits) || ahead || 0);
  const waiting = !!(pend || unreleased);
  // 按钮只重启、不换版本（用户 #402）：发布新版本由主脑 mashu-dev release 做；重启或发布进行中禁点（#91）
  const btnText = busy
    ? ((inProg && (inProg.kind === 'release' || inProg.kind === 'checking')) ? (inProg.kind === 'checking' ? '检查中…' : '发布中…') : '重启中…')
    : (stale ? '有更新，仅重启' : '重启服务');
  const btnTitle = busy
    ? ((inProg && inProg.label) ? `${inProg.label}，请稍候…` : '重启或发布正在进行中，请稍候…')
    : `只重启，不换版本（各会话不受影响）；换版本请等主脑发布${shortSha ? `；线上 ${shortSha}` : ''}${stale ? '；当前进程比线上快照旧，重启后生效' : ''}${unreleased ? `；main 有未上线提交 ${headSha}` : ''}`;
  let cls = '', text = '';
  if (busy) { cls = 'busy'; text = btnText; }
  else if (waiting) { cls = 'pend'; text = `待发布 ${commits || 1}`; }
  else if (res && res.cls === 'bad') { cls = 'bad'; text = (rt.last_result || {}).status === 'rollback' ? '已回滚' : '发布失败'; }
  const lines = [];                       // [标签, 内容]：详情弹层逐行显示
  if (shortSha) lines.push(['线上', `${shortSha}${rt.released_at ? ` · ${rt.released_at}` : ''}${rt.released_by ? ` · ${rt.released_by}` : ''}`]);
  if (waiting && (commits || unreleased)) lines.push(['待发', `${pend && pend.head ? String(pend.head).slice(0, 7) : headSha}（${commits || 1} 个提交）`]);
  if (pend && pend.request_id) lines.push(['请求', `已请主脑发布 · 请求 #${pend.request_id}${pend.request_sha ? `（${String(pend.request_sha).slice(0, 7)}）` : ''}`]);
  else if (waiting) lines.push(['请求', requested ? '已请主脑发布' : '还没人请求发布：由主脑 mashu-dev release 上线']);
  if (inProg) lines.push(['进行中', inProg.label || btnText]);
  if (res && !busy) lines.push(['上次', res.text]);           // 进行中时 runtimeResultView 报的就是进行中那件事，不重复
  if (rt && rt.quarantined_head) lines.push(['注意', '仓库最新提交上次自检失败已隔离，需修复后提交新版本']);
  if (rt && rt.dirty) lines.push(['工作区', '有未提交改动（不影响线上快照）']);
  const progress = (rt?.release_progress || []).map(releaseProgressView);
  if (!cls && progress.length) {
    cls = progress.some(p => p.problem) ? 'bad' : 'recent';
    text = '发布进度';
  }
  return { cls, text, lines, busy, stale, btnText, btnTitle, progress };
}
function releaseProgressView(item) {
  const names = { lock: '重任务排队', load: '负载', queue: '测试排队', suite: '全量单测', checks: '其他检查',
    probe: '状态测速', device: '设备', gateway: '网关', push: '推送', total: '本次操作' };
  const states = { waiting: '等待中', running: '进行中', verifying: '自检中', completed: '已完成',
    unverified: '未验证', not_applicable: '不适用', over_budget: '通过，耗时较长', failed: '失败',
    deferred: '已推迟', cancelled: '已中断', rollback: '已回滚' };
  const events = item.events || {};
  const rows = Object.entries(names).flatMap(([key, title]) => {
    const event = events[key];
    if (!event) return [];
    const duration = Number.isFinite(event.seconds) ? ` · ${event.seconds.toFixed(1)} 秒` : '';
    return [[title, `${states[event.status] || '未验证'}${duration}${event.reason ? ` · ${event.reason}` : ''}`]];
  });
  return { title: `${item.feature} · ${String(item.sha || '').slice(0, 7)}`, rows,
    problem: Object.values(events).some(e => ['failed', 'rollback', 'cancelled'].includes(e.status)) };
}
function relCapHtml(rel) {
  if (!rel.cls) return '';
  return `<button type="button" class="rel-cap ${esc(rel.cls)}" data-relpop aria-haspopup="dialog" aria-expanded="${!!$('#relPop')}" title="${esc(rel.lines.map((l) => `${l[0]}：${l[1]}`).join('\n'))}"><i class="rel-dot"></i><span>${esc(rel.text)}</span></button>`;
}
function relPopHtml(rel) {
  return `<div class="rp-hd">版本与发布</div><dl class="rp-dl">${rel.lines.map((l) => `<dt>${esc(l[0])}</dt><dd>${esc(l[1])}</dd>`).join('') || '<dt>线上</dt><dd>未知</dd>'}</dl>
    ${rel.progress.map((item, i) => `<details class="rp-attempt" ${i === 0 ? 'open' : ''}><summary>${esc(item.title)}</summary><dl class="rp-dl">${item.rows.map(([label, value]) => `<dt>${esc(label)}</dt><dd>${esc(value)}</dd>`).join('')}</dl></details>`).join('')}
    <p class="rp-note">换版本由主脑执行 mashu-dev release；「重启服务」只重启不换版本。</p>
    <div class="rp-acts"><button class="btn restart-btn${rel.busy ? ' busy' : ''}" data-restart ${rel.busy ? 'disabled' : ''} title="${esc(rel.btnTitle)}">${icon('restart', 14)}<span>${esc(rel.btnText)}</span></button></div>`;
}
function toggleRelPop(anchor) {
  const old = $('#relPop');
  if (old) { old.remove(); $('[data-relpop]')?.setAttribute('aria-expanded', 'false'); return; }
  const pop = document.createElement('div');
  pop.id = 'relPop';
  pop.className = 'rel-pop';
  pop.setAttribute('role', 'dialog');
  pop.innerHTML = pop._html = relPopHtml(releaseSummary());
  const r = anchor.getBoundingClientRect();
  pop.style.top = `${Math.round(r.bottom + 6)}px`;
  pop.style.right = `${Math.max(8, Math.round(window.innerWidth - r.right))}px`;
  document.body.appendChild(pop);
  anchor.setAttribute('aria-expanded', 'true');
}
function runtimeResultView(rt, busy) {
  if (busy) {
    const ip = rt && rt.in_progress;
    const label = (ip && ip.label) || '重启进行中';
    return { cls: 'checking', text: `${label}…`, title: `${label}，期间重启与发布按钮禁用` };
  }
  const lr = rt && rt.last_result;
  if (!lr || !lr.status) return null;
  const sha7 = lr.sha ? String(lr.sha).slice(0, 7) : '';
  const back7 = lr.rollback_to ? String(lr.rollback_to).slice(0, 7) : '';
  const at = lr.at ? `\n时间：${lr.at}` : '';
  if (lr.status === 'rollback') {
    const why = String(lr.reason || '上线自检未通过').split('\n')[0];
    const shortWhy = why.length > 24 ? `${why.slice(0, 24)}…` : why;
    return {
      cls: 'bad',
      text: `上次已回滚：${shortWhy}`,
      title: `${sha7 || '新版本'} 已回滚${back7 ? `，线上仍是 ${back7}` : ''}\n原因：${why}${at}`,
    };
  }
  if (lr.status === 'failed') {
    const why = String(lr.reason || '检查未通过').split('\n')[0];
    const shortWhy = why.length > 24 ? `${why.slice(0, 24)}…` : why;
    return {
      cls: 'bad',
      text: `上次发布失败：${shortWhy}`,
      title: `发布 ${sha7 || ''} 未通过\n原因：${why}${at}`,
    };
  }
  if (lr.status === 'checking') {
    return { cls: 'checking', text: '检查中…', title: `正在验证 ${sha7 || '新版本'} 上线状态（检查中）${at}` };
  }
  if (lr.status === 'ok') {
    const isRestart = lr.kind === 'restart';
    const sum = lr.summary ? `\n详情：${lr.summary}` : '';
    const rb = rt && rt.last_rollback;
    const rbNote = (isRestart && rt && rt.quarantined_head && rb && rb.reason)
      ? `\n注意：仓库最新提交 ${(rb.sha || '').slice(0, 7)} 上次已回滚（${rb.reason}）` : '';
    return {
      cls: 'ok',
      text: isRestart ? '上次重启成功' : '上次发布成功',
      title: `${isRestart ? '同版本重启成功（未换版本）' : '发布成功'}${sha7 ? `（${sha7}）` : ''}${sum}${rbNote}${at}`,
    };
  }
  return null;
}
async function loadCandidates() {
  if (loadCandidates.busy) return;
  loadCandidates.busy = true;
  try { candidates = (await api('/api/candidates')).candidates; } catch (e) { candidates = []; toast(e.message); }
  loadCandidates.busy = false;
  renderSide();
}

// ---------- 频道头 ----------
// 会话控制：预设 / CLI / 模型 / 思考 / 账号 / Code Mode（按对话记住，空闲时在原窗格 --resume 重开生效）+ 交接 / 新会话
// 功能批准开工时定的执行配置（state.json 的 exec）：执行者对话的「默认」先看它，再看角色默认预设
function featExec(ch) {
  if (!ch || ch === MAIN || !ch.includes('/')) return null;
  const s = seqOf(ch)[1];
  return (s && s.exec) || null;
}
function presetsList() { return state.presets || []; }
function presetById(id) { return id ? presetsList().find((x) => x.id === id) || null : null; }
function rolePresetId(role) { return (state.role_presets || {})[role] || ''; }
function rolePreset(role) { return presetById(rolePresetId(role)); }
function roleDefaultExec(role) {
  const pr = rolePreset(role);
  if (pr) {
    return { cli: pr.cli || 'claude', model: pr.model || '', effort: pr.effort || '', speed: pr.speed || '',
      account: pr.cli === 'codex' ? (pr.account || '') : '', code: pr.cli === 'claude' ? !!pr.code_mode : false,
      preset: pr.id, preset_name: pr.name };
  }
  const d = state.pref_defaults || {};
  const cli = (d.providers || {})[role] || 'claude';
  const pl = platOf(cli);
  return { cli, model: (d[pl.default_key] || {})[role] || '', effort: (d.efforts || {})[role] || '',
    account: '', code: cli === 'claude' && (d.codes || {})[role] === 'on', preset: '', preset_name: '' };
}
function execSame(a, b) {
  const ac = a.cli || 'claude', bc = b.cli || 'claude';
  return ac === bc && (a.model || '') === (b.model || '') && (a.effort || '') === (b.effort || '')
    && (a.speed || '') === (b.speed || '')
    && (ac === 'codex' ? (a.account || '') : '') === (bc === 'codex' ? (b.account || '') : '')
    && (ac === 'claude' ? !!a.code : false) === (bc === 'claude' ? !!b.code : false);
}
function baseExecOf(ch, role) {
  let cur = roleDefaultExec(role);
  const ex = featExec(ch);
  if (ex) {
    const epr = presetById(ex.preset);
    if (epr) {
      cur = { cli: epr.cli || 'claude', model: epr.model || '', effort: epr.effort || '', speed: epr.speed || '',
        account: epr.cli === 'codex' ? (epr.account || '') : '', code: epr.cli === 'claude' ? !!epr.code_mode : false,
        preset: epr.id, preset_name: epr.name };
    }
    if (ex.cli && ex.cli !== cur.cli) {
      cur = { cli: ex.cli, model: '', effort: cur.effort, account: '', code: false, preset: '', preset_name: '' };
    }
    if (ex.model) { cur.model = ex.model; if (!epr || cur.model !== (epr.model || '')) { cur.preset = ''; cur.preset_name = ''; } }
    if (ex.effort) { cur.effort = ex.effort; if (!epr || cur.effort !== (epr.effort || '')) { cur.preset = ''; cur.preset_name = ''; } }
    if (ex.speed) cur.speed = ex.speed;
    if (cur.cli === 'codex' && ex.account) { cur.account = ex.account; if (!epr || cur.account !== (epr.account || '')) { cur.preset = ''; cur.preset_name = ''; } }
    if (cur.cli === 'claude' && 'code_mode' in ex) { cur.code = !!ex.code_mode; if (!epr || cur.code !== !!epr.code_mode) { cur.preset = ''; cur.preset_name = ''; } }
  }
  const p = (state.prefs || {})[ch] || {};
  const cpr = presetById(p.preset);
  if (cpr) {
    cur = { cli: cpr.cli || 'claude', model: cpr.model || '', effort: cpr.effort || '', speed: cpr.speed || '',
      account: cpr.cli === 'codex' ? (cpr.account || '') : '', code: cpr.cli === 'claude' ? !!cpr.code_mode : false,
      preset: cpr.id, preset_name: cpr.name };
  }
  return cur;
}
function effectiveExec(ch, role) {
  const base = baseExecOf(ch, role);
  const p = (state.prefs || {})[ch] || {};
  let cli = base.cli, model = base.model, effort = base.effort, account = base.account, code = base.code;
  let preset = base.preset, preset_name = base.preset_name;
  if (p.provider && p.provider !== cli) {
    cli = p.provider; model = ''; account = ''; code = false; preset = ''; preset_name = '';
  }
  const mk = platOf(cli).model_key;
  if (mk in p) model = p[mk] || '';
  if ('effort' in p) effort = p.effort || '';
  if (cli === 'codex' && 'xacct' in p) account = p.xacct || '';
  if (cli === 'claude' && (p.code === 'on' || p.code === 'off')) code = p.code === 'on';
  const cur = { cli, model, effort, speed: p.speed || (cli === base.cli ? base.speed : '') || '', account: cli === 'codex' ? account : '', code: cli === 'claude' ? code : false };
  const customized = !execSame(cur, base);
  return { ...cur, preset, preset_name, base, customized };
}
function presetSelectOpts(selectedId, defaultPreset, isCustom) {
  const defLabel = defaultPreset ? `默认：${defaultPreset.name}` : '默认：Claude 默认';
  return `<option value="" ${!isCustom && !selectedId ? 'selected' : ''}>${esc(defLabel)}</option>`
    + (isCustom ? '<option value="__custom__" selected disabled>自定义</option>' : '')
    + presetsList().map((x) => `<option value="${esc(x.id)}" ${!isCustom && selectedId === x.id ? 'selected' : ''}>${esc(x.name)}</option>`).join('');
}
const PROV_CN = { claude: 'Claude', gemini: 'Gemini', codex: 'Codex', opencode: 'OpenCode' };
const ACCT_PREF = { codex: 'xacct' };      // 对话偏好里指定模型池号的键（Gemini 只留单号，不能指定：#157）
// 平台表（后端 platforms_view）：能不能选、不能选的原因、模型列表、对话偏好里的模型键
function plats() {
  return state.platforms || [
    { id: 'claude', label: 'Claude', ok: true, model_key: 'model', default_key: 'models', models: state.model_choices || [] },
    { id: 'gemini', label: 'Gemini', ok: true, model_key: 'gmodel', default_key: 'gmodels', models: state.gemini_model_choices || [] }];
}
function platOf(id) { return plats().find((x) => x.id === id) || plats()[0]; }
function modelsFor(prov, aid) {
  const a = cliAccts(prov).find((x) => x.id === aid) || cliAccts(prov).find((x) => !aid && x.default);
  return (a && a.kind === 'api' && a.models && a.models.length) ? a.models : (platOf(prov).models || []);
}
function provOpts(cur, withDefault) {
  return plats().map((x) => `<option value="${x.id}" ${x.id === cur ? 'selected' : ''} ${x.ok || x.id === cur ? '' : 'disabled'} title="${esc(x.ok ? (x.version ? `${x.label} ${x.version}` : x.label) : x.reason)}">${esc(x.label)}${x.ok ? '' : '（不可用）'}</option>`).join('');
}
function chRole(ch) { return ch === MAIN ? 'assistant' : (seqOf(ch)[1] ? 'crew' : 'producer'); }
// 这个对话下次新会话用哪家
function chProvider(ch) { return effectiveExec(ch, chRole(ch)).cli; }
function shortModel(x) { return String(x || '').replace(/^claude-/, '').replace(/-(\d+)-(\d+)(?:-\d{8})?$/, ' $1.$2').replace(/^\w/, (c) => c.toUpperCase()); }
// 头部下面的常驻模型条（#66）：CLI / 模型 / 思考 / 速度等直接在条上改（change 事件走同一个 data-pref 接口），右边是上下文占比
function ctxMeterHtml(cam) {
  const live = cam && cam.alive && cam.context_pct != null;
  if (!live) return `<span class="mb-ctx" title="上下文：会话没在运行，没有数据"><span class="mb-v">—</span></span>`;
  const p = cam.context_pct, lvl = ctxLvl(p);
  return `<span class="mb-ctx ${lvl}" title="上下文已用 ${esc(pct(p))}（到 75% 会要求交接）${cam.model ? ` · ${esc(cam.model)}` : ''}">`
    + `<span class="mb-meter"><i class="${lvl}" style="width:${Math.min(100, Math.round(p * 100))}%"></i></span><span class="mb-v">${Math.round(p * 100)}%</span></span>`;
}
// 模型条压成一个胶囊「预设名·思考档」（#71），点开是完整的 CLI / 模型 / 思考 / 速度 / 账号 / Code 选择；没用预设（自定义）时显示模型名
let modelPopCh = '';
function modelCapLabel(ch, role, cam) {
  const p = (state.prefs || {})[ch] || {};
  const eff = effectiveExec(ch, role);
  const ex = featExec(ch);
  const prov = eff.cli;
  const showCustom = eff.customized || (!p.preset && ex && !ex.preset && !execSame(eff, roleDefaultExec(role)));
  const nowModel = cam && (cam.provider || 'claude') === prov ? cam.model : '';
  const model = eff.model || nowModel;
  const name = (eff.preset_name && !showCustom ? eff.preset_name : (prov === 'claude' ? shortModel(model) : model)) || PROV_CN[prov] || prov || '默认';
  const effort = eff.effort || (cam && cam.effort) || '';
  return effort && !String(name).toLowerCase().endsWith(String(effort).toLowerCase()) ? `${name}·${effort}` : name;
}
function modelBarHtml(ch, role, cam) {
  const open = modelPopCh === ch;
  const label = modelCapLabel(ch, role, cam);
  return `<div class="mb-in"><button type="button" class="mb-cap${open ? ' open' : ''}" data-mbcap aria-haspopup="dialog" aria-expanded="${open}" title="模型与思考：${esc(label)}（点开换 CLI / 模型 / 思考 / 速度 / 账号 / Code）"><span class="mb-cap-t">${esc(label)}</span>${icon('chev-d', 12)}</button>`
    + `${open ? `<div class="mb-pop" role="dialog" aria-label="模型设置">${sessModelPill(ch, role, cam)}</div>` : ''}${ctxMeterHtml(cam)}</div>`;
}
function sessModelPill(ch, role, cam) {
  const p = (state.prefs || {})[ch] || {};
  const eff = effectiveExec(ch, role);
  const opts = (list, cur, now, none) => `<option value="">${now ? esc(now) : none}</option>`
    + (cur && !list.includes(cur) ? `<option value="${esc(cur)}" selected>${esc(cur)}</option>` : '')
    + list.map((x) => `<option value="${esc(x)}" ${x === cur ? 'selected' : ''}>${esc(x)}</option>`).join('');
  const prov = eff.cli, pl = platOf(prov), camProv = cam && cam.alive ? cam.provider || 'claude' : '';
  const nowModel = cam && (cam.provider || 'claude') === prov ? cam.model : '';
  const ex = featExec(ch);
  const defPr = (ex && presetById(ex.preset)) || rolePreset(role);
  const showCustom = eff.customized || (!p.preset && ex && !ex.preset && !execSame(eff, roleDefaultExec(role)));
  const full = `${eff.preset_name && !showCustom ? `预设：${eff.preset_name} · ` : ''}${PROV_CN[prov] || prov} · ${eff.model || nowModel || '默认模型'} · 思考 ${eff.effort || (cam && cam.effort) || '默认'}${['codex', 'claude'].includes(prov) ? ` · 速度 ${{fast: '快速', standard: '标准'}[eff.speed] || 'CLI 默认'}` : ''}`;
  return `<div class="sess-pill" title="${esc(full)}">
      <label class="sel preset" title="模型池预设：选了自动填好其余几格；单独改任意一格后显示「自定义」">
        <select data-pref="preset" data-ch="${esc(ch)}">${presetSelectOpts(p.preset || '', defPr, showCustom)}</select></label>
      <span class="sp-sep">·</span>
      <label class="sel prov" title="用哪家 CLI（Claude / Gemini / Codex / OpenCode）。只对新会话（点「新会话」或交接后）生效，恢复会话沿用原来那家；灰掉的是现在不能用的（悬停看原因）${camProv ? `；现在的会话：${PROV_CN[camProv] || camProv}` : ''}">
        <select data-pref="provider" data-ch="${esc(ch)}">${provOpts(prov)}</select></label>
      ${camProv && camProv !== prov ? `<span class="sp-pend" title="现在的会话还是 ${PROV_CN[camProv]}，点「新会话」或交接后换成 ${PROV_CN[prov]}">待新会话</span>` : ''}
      <span class="sp-sep">·</span>
      <label class="sel" title="${esc(full)}
${esc(pl.label)} 模型${nowModel ? `（现在：${esc(nowModel)}）` : ''}。第一项 = CLI 默认。切换时会话在原窗格重开，对话不丢${prov === 'opencode' && !(pl.models || []).length ? '。还没有 OpenCode 模型列表：到「模型池」点刷新' : ''}">
        <select data-pref="${esc(pl.model_key)}" data-ch="${esc(ch)}">${opts(modelsFor(prov, eff.account), eff.model, prov === 'claude' ? shortModel(nowModel) : nowModel, '默认模型')}</select></label>
      <span class="sp-sep">·</span>
      <label class="sel eff" title="思考程度${cam && cam.effort ? `（现在：${esc(cam.effort)}）` : ''}。Codex / OpenCode 会换成这个模型支持的最接近一档。切换时会话在原窗格重开，对话不丢">
        <select data-pref="effort" data-ch="${esc(ch)}">${opts(state.effort_choices || [], eff.effort, cam && cam.effort, '默认思考')}</select></label>
      ${['codex', 'claude'].includes(prov) ? `<span class="sp-sep">·</span><label class="sel" title="响应速度由 CLI 和账号决定，切换后恢复会话"><select data-pref="speed" data-ch="${esc(ch)}"><option value="" ${!p.speed ? 'selected' : ''}>速度：跟随预设（${{fast: '快速', standard: '标准'}[prov === eff.base.cli ? eff.base.speed : ''] || 'CLI 默认'}）</option><option value="standard" ${p.speed === 'standard' ? 'selected' : ''}>速度：标准</option><option value="fast" ${p.speed === 'fast' ? 'selected' : ''}>速度：快速</option></select></label>` : ''}
      ${ACCT_PREF[prov] && cliAccts(prov).length ? `<span class="sp-sep">·</span>
      <label class="sel acct" title="用模型池里哪个号：第一项 = 自动（状态正常、额度剩得最多的）。只对新会话（新会话 / 交接）生效，会话中途不换号${cam && cam.alive && cam.account ? `；现在的会话用的是 ${esc(acctName(cliAccts().find((a) => a.id === cam.account)) || cam.account)}` : ''}">
        <select data-pref="${ACCT_PREF[prov]}" data-ch="${esc(ch)}">${acctOpts(prov, eff.account || '')}</select></label>` : ''}
      ${prov !== 'claude' ? '' : `<span class="sp-sep">·</span>
      <label class="sel" title="Claude Code 实验性 Code Mode（用 JavaScript 一次跑多个工具）。开了以后 Chrome 浏览器、computer use 用不了；只对新会话（新会话 / 交接）生效，恢复会话沿用原模式">
        <select data-pref="code" data-ch="${esc(ch)}">
          <option value="off" ${!eff.code ? 'selected' : ''}>Code 关</option><option value="on" ${eff.code ? 'selected' : ''}>Code 开</option></select></label>`}
    </div>`;
}
function sessCtl(ch, role, cam, buttons) {
  return `<div class="sess-ctl">
    <button class="btn ${detailOn ? 'on' : ''}" data-detail aria-pressed="${detailOn}" title="切换会话诊断：模型状态、工具参数、后台任务和待办">${icon('terminal', 15)}<span class="bt">会话诊断</span></button>
    ${buttons ? `<button class="btn" data-sess="handoff" title="交接：让它整理交接文档（handoff.md），然后在原窗格换新会话接着做" ${cam && cam.alive ? '' : 'disabled'}>${icon('swap', 15)}<span class="bt">交接</span></button>
      <button class="btn" data-sess="new-session" title="新会话：选择预设并新开一个会话，不带上一段对话、不读交接">${icon('sparkle', 15)}<span class="bt">新会话</span></button>` : ''}</div>`;
}
// 头部只留名字 + 一个状态小圆点：颜色表示在跑 / 待回复 / 空闲，悬停是原来状态行的文字
function headDot(ch, k, detail = '') {
  const isLive = liveBusy(ch);
  const full = detail || (isLive ? liveText(ch) : ST[k]);
  return `<span class="head-dot ${detailTone(k, isLive)}" role="img" title="${esc(full)}" aria-label="${esc(full)}">${sdot(isLive ? liveKey(ch) : k)}</span>`;
}
// 头部下面的常驻模型条：每次重画 renderHead 时一起刷新；正在选模型 / 思考程度时不重画，免得下拉框被关掉
// worker 头部不再单独占一行：阶段、工作流、执行者、归哪个 bot 都收进状态点的悬停提示
function headExtra(f, s, c, det) {
  const bots = botsOf(f);
  return [det,
    s.stages.length > 1 && s.stage ? `阶段 ${s.stage.id} ${stageName(s.stage.id, s.stage_defs)} · ${s.stage.status}` : '',
    s.stages.length > 1 && s.playbook && s.playbook.name ? `工作流 ${s.playbook.name} v${s.playbook.version}` : '',
    c ? `${roleName(c.crew_role)}「${c.name}」` : '',
    bots.length > 1 ? `归 ${(bots.find((x) => x.id === botOfSeq(f, s)) || defBot(f)).name}` : ''].filter(Boolean).join('\n');
}
function setModelBar(html) {
  const bar = $('#modelBar');
  if (!bar) return;
  const focused = document.activeElement;
  if (bar._html === html || (bar.contains(focused) && focused.tagName === 'SELECT' && focused.dataset.ch === current)) return;
  bar.innerHTML = html;
  bar._html = html;
  bar.hidden = !html;
}
function renderProjectBoard(project) {
  let board = $('#projectBoard');
  if (!project) { board?.remove(); return; }
  if (!board) {
    board = document.createElement('details');
    board.id = 'projectBoard';
    ($('#modelBar') || $('#chatHead')).after(board);
  }
  if (board.dataset.film !== project.id) board.open = false;
  board.dataset.film = project.id;
  const entries = project.board || [];
  const html = `<summary title="最近 ${entries.length} 条进展，点开看">协作板 <small>${entries.length}</small></summary><ul>${entries.length ? entries.slice().reverse().map(item =>
    `<li><b>${esc(item.author)}</b><time>${esc(item.ts.slice(5, 16).replace('T', ' '))}</time><p>${esc(item.text)}</p></li>`).join('') : '<li>暂无进展</li>'}</ul>`;
  if (board._html !== html) { board.innerHTML = html; board._html = html; }
}

function renderHead() { const bar = renderHeadInner(); setModelBar(`${bar || ''}${chatModeBtn()}`); }
function renderHeadInner() {
  renderProjectBoard(isFilmCh(current) ? filmOf(current) : null);
  const real = $('#chatHead');
  if (real.dataset.channel !== current) {
    real.dataset.channel = current;
    real.classList.remove('more-open');
  }
  const display = document.body.dataset.chatDisplay;
  const displayButtons = [
    ['fullscreen', '全屏聊天'],
    ['landscape', '横屏聊天'],
  ].map(([mode, label]) => `<button type="button" class="ghost-btn" data-chat-display="${mode}" aria-pressed="${display === mode}" aria-label="${label}" title="${display === mode ? '退出' : ''}${label}">${icon(mode, 15)}</button>`).join('');
  // 内容没变不重画；正在选模型 / 思考程度时也不重画，免得下拉框被关掉
  const el = { set innerHTML(h) {
    const focused = document.activeElement;
    const expanded = real.classList.contains('more-open');
    const label = expanded ? '收起会话设置' : '展开会话设置';
    const viewActs = `<div class="chat-display-actions">${displayButtons}<button type="button" class="ghost-btn layout-btn" data-layout-menu aria-label="网页布局 / 分屏" title="网页布局 / 分屏（⌘\\ 开关右侧栏）">${icon('layout', 15)}</button></div>`;
    if (h.includes('<div class="head-acts" id="headActions">')) h = h.replace('<div class="head-acts" id="headActions">', `<div class="head-acts" id="headActions">${viewActs}`);
    else h += `<div class="head-acts" id="headActions">${viewActs}</div>`;
    h += `<button type="button" class="head-more" data-head-more title="${label}" aria-label="${label}" aria-controls="headActions" aria-expanded="${expanded}">${icon('chev-d', 14)}</button>`;
    if (real._html === h || (real.contains(focused) && focused.tagName === 'SELECT' && focused.dataset.ch === current)) return;
    real.innerHTML = h;
    real._html = h;
    if (focused?.hasAttribute('data-head-more')) real.querySelector('[data-head-more]')?.focus({ preventScroll: true });
  } };
  const input = $('#input');
  if (current === MAIN) {
    const a = state.assistant;
    const ak = needOf(inboxOf(null)) || camState(a, 'off');
    const aDet = formatStatusDetail(a?.detail || state.assistant_detail || '', a?.detail_since ?? state.assistant_detail_since, ak, MAIN);
    el.innerHTML = `${mashuAv('av')}
      <div class="meta"><div class="t"><span class="ht">麻薯 · 主脑</span>${headDot(MAIN, ak, aDet)}</div></div>
      <div class="head-acts" id="headActions">${sessCtl(MAIN, 'assistant', a, true)}</div>`;
    input.placeholder = '和麻薯说点什么…';
    return modelBarHtml(MAIN, 'assistant', a);
  }
  const [f, s] = seqOf(current);
  if (isHubCh(current)) {
    const name = f ? chanName(current) : current.startsWith('worker:') ? '已经结束的 worker' : current, k = f ? chanState(current) : 'done', worker = current.startsWith('worker:');
    el.innerHTML = `${worker ? letterAv(name) : mashuAv('av')}<div class="meta"><div class="t"><span class="ht" title="${esc(f ? `${f.title} · ${name}` : name)}">${esc(name)}</span>${headDot(current, k, s?.detail || '')}</div></div>`;
    input.placeholder = `给 ${name} 发消息…`;
    return '';
  }
  if (!f) { el.innerHTML = '<div class="meta"><div class="t">频道不存在</div></div>'; return ''; }
  if (!s) {
    if (chBotId(current) && !botsOf(f).some((x) => x.id === chBotId(current))) {
      el.innerHTML = `<div class="meta"><div class="t"><a class="crumb" data-go="${MAIN}">麻薯</a><span class="crumb-sep">${icon('chev-r', 14)}</span>${esc(f.title)}</div><div class="s">这个 bot 已经被删除了，点左边的 bot 或项目回到对话。</div></div>`;
      return '';
    }
    const b = botOfCh(f, current), multi = botsOf(f).length > 1;
    const p = b.producer;
    const bk = brainStateBot(f, b);
    const fDet = formatStatusDetail(b.detail || p?.detail || '', b.detail_since ?? p?.detail_since, bk, b.channel, b.waits);
    el.innerHTML = `${mashuAv('av')}
      <div class="meta"><div class="t"><span class="ht" title="${esc(`${f.title} · ${b.name}`)}${b.scope_text || f.path ? `\n${esc(b.scope_text || f.path)}` : ''}">${esc(b.name || f.title)}</span>${headDot(b.channel, bk, fDet)}</div></div>
      <div class="head-acts" id="headActions">
      <div class="seg proj-mode" role="tablist"><button class="${projMode[f.id] === 'wf' ? '' : 'active'}" data-projmode="chat">${icon('chat', 14)}对话</button><button class="${projMode[f.id] === 'wf' ? 'active' : ''}" data-projmode="wf">${icon('board', 14)}工作流</button></div>
      ${sessCtl(b.channel, 'producer', p, true)}
      ${p ? `<button class="btn" data-cam="producer-off" data-film="${esc(f.id)}" data-bot="${esc(b.id)}" title="关掉${multi ? ' bot ' : '子脑'}会话，有事会自动叫醒">${icon('moon', 15)}<span class="bt">休息</span></button>` :
        `<button class="btn" data-cam="producer-call" data-film="${esc(f.id)}" data-bot="${esc(b.id)}" title="叫醒${multi ? ' bot' : '子脑'}">${icon('sun', 15)}<span class="bt">叫醒</span></button>`}
      <button class="btn" data-botedit="${esc(f.id)}" data-bot="${esc(b.id)}" title="改名、改负责范围和用途，或删除这个 bot">${icon('gear', 15)}<span class="bt">bot 设置</span></button>
      <button class="btn primary" data-pitch="${esc(f.id)}" data-bot="${esc(b.id)}" title="给这个${multi ? ' bot ' : '项目'}开新功能">${icon('plus', 15)}<span class="bt">新功能</span></button></div>`;
    input.placeholder = multi ? `给 ${b.name} 发消息…` : '给子脑发消息…';
    return modelBarHtml(b.channel, 'producer', p);
  }
  const c = s.crew;
  const ref = seqCh(f, s);
  const who = (c || s.last)?.name || '';
  const k = seqStateKey(f, s);
  const sDet = formatStatusDetail(s.detail || '', s.detail_since, k, ref, s.waits, s.waited_by);
  el.innerHTML = `<div class="av seq-av" style="background:hsl(${hue(s.key)} 42% 58%)">${esc(who ? [...who][0] : String(s.num ?? '·'))}</div>
    <div class="meta"><div class="t"><span class="ht" title="${esc(seqLabel(f, s))}">#${esc(s.num ?? s.key)} ${esc(s.title)}</span>${headDot(ref, k, headExtra(f, s, c, sDet))}${xferTag(s)}</div></div>
    <div class="head-acts" id="headActions">
    ${s.stages.length > 1 && s.stage ? `<div class="head-info">${segBar(s)}${behaviorLinks(((s.stage_defs || [])[s.stage.id - 1] || {}).behavior, f.id)}</div>` : ''}
    ${sessCtl(ref, 'crew', c, false)}
    ${botsOf(f).length > 1 && k !== 'archived' ? `<button class="btn" data-wxfer="${esc(ref)}" title="把这个 worker 转给本项目的另一个 bot：同一个会话接着干，之后通报和请示发给新 bot">${icon('swap', 14)}<span class="bt">转交给…</span></button>` : ''}
    ${k === 'archived' ? `<button class="btn" data-cam="unarchive" data-ref="${esc(ref)}" title="移回左栏列表">${icon('undo', 14)}<span class="bt">取消归档</span></button>` : `<button class="btn" data-cam="archive" data-ref="${esc(ref)}" title="收进「已归档」（在跑的执行者会先停掉）">${icon('archive', 14)}<span class="bt">归档</span></button>`}
    <button class="btn" data-cam="retake" data-ref="${esc(ref)}" title="换一个新执行者重来">${icon('restart', 14)}<span class="bt">重启</span></button></div>`;
  input.placeholder = '给执行者发消息…';
  return modelBarHtml(ref, 'crew', c);
}

// ---------- 聊天的简洁 / 详细 ----------
// 简洁：气泡加一行「思考过程」。详细：回复占满宽度，每一轮的思考和工具按顺序收成一行，点开就看；正在跑的那一轮实时展开，能就地停。
let chatModes = loadJSON('mashu.chat.mode', {});
const chatFull = (ch = current) => (chatModes[ch] || chatModes['*']) === 'full';
function setChatMode(mode) {
  chatModes = { ...loadJSON('mashu.chat.mode', {}), [current]: mode, '*': mode }; store('mashu.chat.mode', chatModes);
  $('#messages')._html = ''; $('#messages').innerHTML = ''; renderHead(); renderMessages(true); renderDetail();
}
const chatModeBtn = () => `<div class="seg chat-mode" role="group" aria-label="聊天显示">${[['brief', '简洁', '气泡和结论'], ['full', '详细', '完整过程：思考、工具、进展']].map(([k, t, tip]) => `<button type="button" class="${(k === 'full') === chatFull() ? 'active' : ''}" data-chat-mode="${k}" aria-pressed="${(k === 'full') === chatFull()}" title="${tip}">${t}</button>`).join('')}</div>`;
const procStats = new Map();      // 某一轮用了多久、几次工具；看到哪条才取哪条
function procSum(ref) {
  const x = procStats.get(ref); if (!x) return '看过程';
  if (x.none) return '';
  return [x.sec ? `处理了 ${x.sec < 60 ? `${Math.round(x.sec)} 秒` : `${Math.floor(x.sec / 60)} 分 ${Math.round(x.sec % 60)} 秒`}` : '', x.tools ? `调用了 ${x.tools} 次工具` : ''].filter(Boolean).join('，') || '看过程';
}
const procQueue = []; let procBusy = false;
const procSeen = new IntersectionObserver((list) => {
  for (const e of list) if (e.isIntersecting) { procSeen.unobserve(e.target); const ref = e.target.dataset.processRef; if (!procStats.has(ref) && !procQueue.some((x) => x.dataset.processRef === ref)) procQueue.push(e.target); }
  procPump();
}, { rootMargin: '200px' });
async function procPump() {
  if (procBusy) return; procBusy = true;
  while (procQueue.length) { const el = procQueue.shift(); if (el.isConnected) await loadChatProcess(el); }
  procBusy = false;
}
function procPaint(ref) { const el = $('#messages').querySelector(`[data-process-ref="${ref}"]`), b = el?.querySelector('.mf-sum'); if (!b) return; const t = procSum(ref); if (b.textContent !== t) b.textContent = t; el.classList.toggle('none', !t); }
function fullMsgHtml(m, name, role, body, tail) {
  const ref = m.kind === 'reply' && m.camera_id ? `reply=${m.id}` : '', key = `fproc:${m.id}`, sum = ref ? procSum(ref) : '';
  const head = `${avOf(m).replace('class="av', 'class="av sm')}<b>${esc(name)}</b>${role ? `<span class="role">${esc(role)}</span>` : ''}`;
  return `<div class="msg full ${m.sender}"><div class="body">${ref ? `<details class="mf-proc${sum ? '' : ' none'}" data-dkey="${key}" data-process-ref="${ref}" ${detailsOpen(key)}><summary>${head}<span class="mf-sum">${esc(sum)}</span>${icon('chev-r', 13)}</summary><div class="process-content"></div></details>` : `<div class="mf-head">${head}</div>`}
    <div class="mf-body">${body}</div>${tail}<div class="mf-foot"><span class="ts">${timeText(m.ts)}</span>${copyBtn(m)}<button class="msg-copy" data-quotemsg="${m.id}" title="引用到输入框">${icon('chat', 12)}引用</button></div></div></div>`;
}
function liveFullHtml(l) {
  const m = { sender: isHubCh(current) ? current.split(':')[0] : l.role, film_id: l.film_id, camera_name: l.name, channel: current }, name = l.role === 'crew' ? l.name || '执行者' : whoOf(m)[0], key = `flive:${current}`;
  if (!openDetails.has(`${key}:off`)) openDetails.add(key);      // 正在跑的过程默认展开；手动收起过就尊重
  const tool = l.tool ? l.tool.split(' · ') : [], doing = l.waiting ? '等待接收' : tool.length ? `${toolName(tool[0])}${tool[1] ? `　${tool.slice(1).join(' · ')}` : ''}` : l.progress_text || '思考中';
  return `<div class="msg full ${l.role} live" id="liveMsg"><div class="body">${healthBanner(l)}
    <details class="mf-proc" data-dkey="${key}" ${l.camera_id ? `data-process-ref="camera=${l.camera_id}"` : ''} ${detailsOpen(key)}><summary>${avOf(m).replace('class="av', 'class="av sm')}<b>${esc(name)}</b><span class="mf-sum">过程</span>${icon('chev-r', 13)}</summary>
      <div class="process-content"></div>${l.camera_id ? '' : liveThinkingHtml(l)}</details>
    ${l.text ? `<div class="mf-body">${md(l.text)}</div>` : ''}${imgStripHtml(l.images, 'lv-imgs')}${livePendingHtml(l)}
    <div class="mf-now"><span class="dots"><i></i><i></i><i></i></span><span class="mf-doing" title="${esc(doing)}">${esc(doing)}</span>${l.turn_start ? `<span class="mf-clock" data-since="${l.turn_start}">${fmtDur(Math.max(0, Date.now() / 1000 - l.turn_start))}</span>` : ''}${l.waiting ? '' : `<button type="button" class="btn small" data-mf-stop>${icon('stop', 11)}停止</button><button class="term-link" type="button" data-screen>看终端</button>`}</div></div></div>`;
}
setInterval(() => document.querySelectorAll('.mf-clock').forEach((x) => { x.textContent = fmtDur(Math.max(0, Date.now() / 1000 - x.dataset.since)); }), 1000);
// 右边一列小横线，一条是你说过的一句话：悬停看内容，点一下跳过去
function renderRail() {
  const box = $('#messages'), rail = $('#chatRail'), mine = chatFull() ? [...box.querySelectorAll('.msg.me')] : [], on = mine.length > 2 && box.scrollHeight > box.clientHeight * 1.6;
  rail.hidden = !on; if (!on) { rail.innerHTML = ''; return; }
  const step = Math.max(1, Math.ceil(mine.length / 40)), pick = mine.filter((_, i) => i % step === 0 || i === mine.length - 1);
  rail.innerHTML = pick.map((x) => `<button type="button" data-rail="${esc(x.id)}" aria-label="跳到：${esc(firstLine(x.querySelector('.bubble').textContent, 30))}"><i></i><span>${esc(firstLine(x.querySelector('.bubble').textContent, 60))}</span></button>`).join('');
}
document.addEventListener('click', (ev) => {
  const t = ev.target.closest('[data-chat-mode],[data-mf-stop],[data-quotemsg],[data-rail],[data-mf-more],.msg.full .lv-tool'); if (!t) return;
  const d = t.dataset;
  if (d.chatMode) { if ((d.chatMode === 'full') !== chatFull()) setChatMode(d.chatMode); return; }
  if ('mfStop' in d) return $('#stopBtn').click();
  if (d.rail) { const el = document.getElementById(d.rail); el?.scrollIntoView({ block: 'center' }); return el?.classList.add('flash'); }
  if (d.mfMore) { expanded.has(d.mfMore) ? expanded.delete(d.mfMore) : expanded.add(d.mfMore); return renderMessages(); }
  if (d.quotemsg) { const m = messages.find((x) => x.id === Number(d.quotemsg)); if (!m) return; const i = $('#input'); i.value = `${firstLine(m.text, 200).replace(/^/gm, '> ')}\n\n${i.value}`; setDraft(i.value); autosize(); i.focus(); return i.setSelectionRange(i.value.length, i.value.length); }
  if (!window.getSelection()?.toString()) t.classList.toggle('open');       // 工具那一行：点开看完整内容
});
document.addEventListener('toggle', (ev) => { const k = ev.target.dataset?.dkey; if (k?.startsWith('flive:')) ev.target.open ? openDetails.delete(`${k}:off`) : openDetails.add(`${k}:off`); }, true);

// ---------- 消息 ----------
function whoOf(m) {
  if (m.sender === 'executive') return ['我', ''];
  if (m.sender === 'assistant') return ['麻薯', '主脑'];
  if (m.sender === 'producer') {
    const f = filmOf(m.film_id);
    const multi = f && botsOf(f).length > 1, b = multi ? botOfCh(f, m.channel) : null;
    return ['麻薯', `${f ? f.title : m.film_id} ${b ? b.name : '子脑'}`];
  }
  if (m.sender === 'bot' && /^worker:/.test(m.channel || current)) { const [f, x] = seqOf(m.channel || current), b = x && botsOf(f).find((y) => y.id === x.bot); return [b?.name || 'bot', 'bot']; }      // worker 的对话里，bot 是派工的那个
  if (m.sender === 'bot' || m.sender === 'worker') { const ch = m.channel || current; return [seqOf(ch)[0] ? chanName(ch) : m.camera_name || ch, m.sender === 'worker' ? 'worker' : '']; }
  if (m.sender === 'crew') {
    const c = state.cameras.find((x) => x.id === m.camera_id);
    return [`「${m.camera_name || ''}」`, roleName(c?.crew_role) || '执行者'];
  }
  return ['调度器', '系统'];
}
function avOf(m) {
  if (['assistant', 'producer', 'bot'].includes(m.sender)) return mashuAv();
  if (m.sender === 'system') return letterAv('');
  return letterAv(m.camera_name || m.sender);
}
function cardAv(r) {
  if (r.source_role === 'assistant') return mashuAv('av sm');
  if (!r.source_name) return letterAv('', 'av sm');
  return letterAv(r.source_name, 'av sm');
}
function clock(t) { return t ? new Date(t * 1000).toTimeString().slice(0, 5) : ''; }
function waited(r) {
  const min = Math.max(0, Math.round((Date.now() / 1000 - (r.holder_since || r.created_at)) / 60));
  return min < 1 ? '刚刚' : `已等 ${min} 分钟`;
}
function holderName(r) {
  if (r.holder === 'producer') return '麻薯';
  return LEVEL[r.holder] || r.holder;
}
function closedLine(r) {
  if (r.status === 'superseded' || r.superseded_by) {
    const why = r.superseded_by ? `已被 #${r.superseded_by} 取代` : (r.stale_reason || '已被取代');
    return `<div class="done-line muted">${icon('swap', 13)}${esc(why)}${r.closed_at ? ` · ${clock(r.closed_at)}` : ''}</div>`;
  }
  if (r.status === 'muted') return `<div class="done-line muted">${icon('moon', 13)}已静默，不处理${r.stale_reason ? `（${esc(r.stale_reason)}）` : ''} · ${clock(r.closed_at)}</div>`;
  if (r.status === 'closed' && !NOTIFY.includes(r.kind)) {
    const by = LEVEL[r.answered_by] || r.answered_by || '';
    return `<div class="done-line muted">${icon('check', 13)}${by ? esc(by) : ''}已结案 · ${clock(r.closed_at)}${r.answer ? `：${esc(r.answer)}` : ''}</div>`;
  }
  if (NOTIFY.includes(r.kind)) return `<div class="done-line muted">${icon('check', 13)}已送达主对话</div>`;
  if (r.kind === 'bot-action' && r.meta?.bot_action_message) {
    const status = r.meta.bot_action_status === 'executed' ? 'ok' : 'bad';
    return `<div class="done-line ${status}">${icon(status === 'ok' ? 'check' : 'x', 13)}${esc(r.meta.bot_action_message)} · ${clock(r.closed_at)}</div>`;
  }
  const by = LEVEL[r.answered_by] || r.answered_by;
  const ok = (r.options || [])[0] === r.answer;
  if (r.gate) {
    if (ok) return `<div class="done-line ok">${icon('pen', 13)}${r.answered_by === 'executive' ? '您' : esc(by)}已审批 · ${clock(r.closed_at)}${r.approval ? ` · 有效至 ${clock(r.approval.expires_at)}` : ''}${r.approval && r.approval.payload ? ` · 绑定 @${esc(r.approval.payload.slice(0, 8))}` : ''}</div>`;
    return `<div class="done-line bad">${icon('x', 13)}${esc(by)}驳回 · ${esc(r.answer)}</div>`;
  }
  if (r.kind === 'confirm') {
    return ok ? `<div class="done-line ok">${icon('check', 13)}${esc(by)}批准进入 ${esc(r.stage_label || '')} · ${clock(r.closed_at)}</div>`
      : `<div class="done-line bad">${icon('x', 13)}${esc(by)}没有批准 · ${esc(r.answer)}</div>`;
  }
  return `<div class="done-line ok">${icon('check', 13)}${esc(by)}批复 · ${clock(r.closed_at)}：${esc(r.answer)}</div>`;
}
// 开工审批卡：第一格选预设，后面是 CLI / 模型 / 思考 / 账号 / Code Mode；选预设自动填好，改一格变「自定义」
function kickModelOpts(prov, cur, aid) {
  const list = modelsFor(prov, aid);
  return '<option value="">默认模型</option>' + (cur && !list.includes(cur) ? `<option value="${esc(cur)}" selected>${esc(cur)}</option>` : '')
    + list.map((x) => `<option value="${esc(x)}" ${x === cur ? 'selected' : ''}>${esc(x)}</option>`).join('');
}
const kickSel = {};       // 卡片上改过但还没批的执行配置：重画消息时保留；没改过的卡批准时不带执行配置，后端按卡上 meta.exec 原样开工（#69）
const kickNoteSel = {};   // 开工卡上写了还没批的备注（给执行者的话）：rid -> 文字；重画消息时保留（12-03）
const batchKickChecked = {}; // 批量开工勾选项：rid -> boolean
const KICK_NOTE_MAX = 500;
function kickNoteHtml(r, compact = false) {
  const v = kickNoteSel[r.id] ?? '';
  return `<div class="kick-note ${compact ? 'compact' : ''}" data-kick-note-box="${r.id}" title="批准时随开工一起交给执行者，执行者按它做（可空，最多 ${KICK_NOTE_MAX} 字）">
    ${compact ? '' : `<span class="ke-l">${icon('pen', 13)}备注（给执行者）</span>`}
    <textarea data-kick-note="${r.id}" rows="${compact ? 1 : 2}" maxlength="${KICK_NOTE_MAX}" placeholder="有话要跟执行者说就写在这里，可空">${esc(v)}</textarea>
  </div>`;
}
function kickNoteOf(rid, el) {
  const box = (el && el.querySelector(`[data-kick-note="${rid}"]`)) || document.querySelector(`[data-kick-note="${rid}"]`);
  const v = box ? box.value : (kickNoteSel[rid] ?? '');
  return v.trim();
}
function execMatchesPreset(ex, pr) {
  if (!pr) return false;
  return execSame({ cli: ex.cli || 'claude', model: ex.model || '', effort: ex.effort || '',
    speed: ex.speed || '', account: ex.account || '', code: !!ex.code_mode }, { cli: pr.cli || 'claude', model: pr.model || '',
    effort: pr.effort || '', speed: pr.speed || '', account: pr.account || '', code: !!pr.code_mode });
}
// 卡片元数据：优先取已加载的完整卡，再取传进来的（收件箱里的 meta 是 JSON 字符串，要解析；#69 批量区曾因此显示成角色默认）
function kickMetaOf(r) {
  for (const x of [reports[r.id], r]) {
    let m = x && x.meta;
    if (typeof m === 'string') { try { m = JSON.parse(m); } catch { m = null; } }
    if (m && typeof m === 'object') return m;
  }
  return null;
}
// 卡上写的执行配置补齐成完整一份：缺的字段（旧卡没有 speed 等）按卡上写的预设补，不因少一格就判成「自定义」（#69）
function kickExecNorm(raw) {
  const pr = raw.preset ? presetById(raw.preset) : null;
  const pick = (k, d) => (raw[k] !== undefined && raw[k] !== null ? raw[k] : (pr && pr[k] !== undefined && pr[k] !== null ? pr[k] : d));
  return { preset: raw.preset || '', cli: pick('cli', 'claude') || 'claude', model: pick('model', '') || '', effort: pick('effort', '') || '',
    speed: pick('speed', '') || '', account: pick('account', '') || '', code_mode: !!pick('code_mode', false) };
}
function kickExecHtml(r) {
  const defPr = rolePreset('crew');
  const defEx = roleDefaultExec('crew');
  const raw = kickSel[r.id] || (kickMetaOf(r) || {}).exec || { preset: defPr ? defPr.id : '', cli: defEx.cli, model: defEx.model, effort: defEx.effort, speed: defEx.speed, account: defEx.account, code_mode: defEx.code };
  const ex = kickExecNorm(raw);
  const matchedPr = ex.preset ? presetById(ex.preset) : null;
  const isDefault = !ex.preset && execSame({ ...ex, code: ex.code_mode }, defEx);
  const isCustom = !isDefault && !(matchedPr && execMatchesPreset(ex, matchedPr));
  const selPresetId = isDefault ? '' : (matchedPr && !isCustom ? matchedPr.id : '');
  return `<div class="kick-exec" data-kick="${r.id}" title="批准后执行者按这里的配置启动；第一格选预设，改任意一格后显示自定义">
    <span class="ke-l">${icon('terminal', 13)}执行者</span>
    <select data-kick-preset="${r.id}" title="模型池预设">${presetSelectOpts(selPresetId, defPr, isCustom)}</select>
    <select data-kick-cli="${r.id}">${provOpts(ex.cli)}</select>
    <select data-kick-model="${r.id}">${kickModelOpts(ex.cli, ex.model, ex.account)}</select>
    <select data-kick-effort="${r.id}"><option value="">默认思考</option>${(state.effort_choices || []).map((x) => `<option value="${esc(x)}" ${x === ex.effort ? 'selected' : ''}>思考 ${esc(x)}</option>`).join('')}</select>
    <select data-kick-speed="${r.id}" ${['codex', 'claude'].includes(ex.cli) ? '' : 'hidden'}><option value="" ${!ex.speed ? 'selected' : ''}>速度默认</option><option value="standard" ${ex.speed === 'standard' ? 'selected' : ''}>速度标准</option><option value="fast" ${ex.speed === 'fast' ? 'selected' : ''}>速度快速</option></select>
    <select data-kick-acct="${r.id}" title="模型池里的号（自动 = 开工时挑额度剩得最多的）" ${ACCT_PREF[ex.cli] && cliAccts(ex.cli).length ? '' : 'hidden'}>${acctOpts(ex.cli, ex.account)}</select>
    <select data-kick-code="${r.id}" title="Claude Code 实验性 Code Mode" ${ex.cli === 'claude' ? '' : 'hidden'}><option value="off" ${!ex.code_mode ? 'selected' : ''}>Code 关</option><option value="on" ${ex.code_mode ? 'selected' : ''}>Code 开</option></select>
  </div>`;
}
// 批准时带上的执行配置：只有用户在这张卡上改过才带（取改动时记下的那份）；没改过返回 null，后端按卡上 meta.exec 原样开工。
// 不再在批准那一刻回读下拉框：同一张卡在批量区和卡片里各有一份，下拉框的显示状态也可能和卡上不一致（#69）
function kickExecOf(rid) {
  return kickSel[rid] ? { ...kickSel[rid] } : null;
}
function kickExecFromBox(box) {
  const prEl = box.querySelector('[data-kick-preset]');
  const cli = box.querySelector('[data-kick-cli]').value;
  const ac = box.querySelector('[data-kick-acct]');
  const cd = box.querySelector('[data-kick-code]');
  const pval = prEl ? prEl.value : '';
  const defPr = rolePreset('crew');
  const out = { cli, model: box.querySelector('[data-kick-model]').value, effort: box.querySelector('[data-kick-effort]').value,
    speed: box.querySelector('[data-kick-speed]').hidden ? '' : box.querySelector('[data-kick-speed]').value,
    account: ac && !ac.hidden ? ac.value : '' };
  if (cli === 'claude' && cd && !cd.hidden && cd.value === 'on') out.code_mode = true;
  if (pval && pval !== '__custom__') out.preset = pval;
  else if (pval === '' && defPr && execMatchesPreset(out, defPr)) out.preset = defPr.id;
  return out;
}
document.addEventListener('change', (ev) => {
  const s = ev.target.closest('select[data-kick-preset],select[data-kick-cli],select[data-kick-model],select[data-kick-effort],select[data-kick-speed],select[data-kick-acct],select[data-kick-code]');
  if (!s) return;
  const box = s.closest('[data-kick]');
  const prEl = box.querySelector('[data-kick-preset]');
  const cliEl = box.querySelector('[data-kick-cli]');
  const mEl = box.querySelector('[data-kick-model]');
  const eEl = box.querySelector('[data-kick-effort]');
  const sEl = box.querySelector('[data-kick-speed]');
  const aEl = box.querySelector('[data-kick-acct]');
  const cEl = box.querySelector('[data-kick-code]');
  if (s.dataset.kickPreset !== undefined) {
    const pr = s.value ? presetById(s.value) : null;
    const target = pr ? { cli: pr.cli || 'claude', model: pr.model || '', effort: pr.effort || '', speed: pr.speed || '', account: pr.account || '', code: !!pr.code_mode } : roleDefaultExec('crew');
    if (cliEl) cliEl.value = target.cli;
    if (aEl) { aEl.innerHTML = acctOpts(target.cli, target.account); aEl.hidden = !(ACCT_PREF[target.cli] && cliAccts(target.cli).length); }
    if (mEl) mEl.innerHTML = kickModelOpts(target.cli, target.model, target.account);
    if (eEl) eEl.value = target.effort;
    if (sEl) { sEl.value = target.speed || ''; sEl.hidden = !['codex', 'claude'].includes(target.cli); }
    if (cEl) { cEl.value = target.code ? 'on' : 'off'; cEl.hidden = target.cli !== 'claude'; }
    // 移除临时「自定义」项
    prEl?.querySelector('option[value="__custom__"]')?.remove();
  } else {
    if (s.dataset.kickCli) {
      if (sEl) { sEl.value = ''; sEl.hidden = !['codex', 'claude'].includes(s.value); }
      if (mEl) mEl.innerHTML = kickModelOpts(s.value, '');
      if (aEl) { aEl.innerHTML = acctOpts(s.value, ''); aEl.hidden = !(ACCT_PREF[s.value] && cliAccts(s.value).length); }
      if (cEl) { cEl.value = 'off'; cEl.hidden = s.value !== 'claude'; }
    }
    if (s.dataset.kickAcct) {
      const prov = cliEl.value;
      if (mEl) mEl.innerHTML = kickModelOpts(prov, modelsFor(prov, s.value).includes(mEl.value) ? mEl.value : '', s.value);
    }
    // 任意一格改了，预设格切到「自定义」
    if (prEl) {
      let opt = prEl.querySelector('option[value="__custom__"]');
      if (!opt) {
        opt = document.createElement('option');
        opt.value = '__custom__'; opt.textContent = '自定义'; opt.disabled = true;
        prEl.insertBefore(opt, prEl.children[1] || null);
      }
      prEl.value = '__custom__';
    }
  }
  const rid = box.dataset.kick;
  kickSel[rid] = kickExecFromBox(box);
  // 同一张卡在批量区和卡片里各有一份：另一份按改后的配置重画，两处显示一致
  document.querySelectorAll(`[data-kick="${rid}"]`).forEach((other) => { if (other !== box) other.outerHTML = kickExecHtml({ id: Number(rid) }); });
});
document.addEventListener('input', (ev) => {
  const ta = ev.target.closest('textarea[data-kick-note]');
  if (!ta) return;
  const rid = ta.dataset.kickNote;
  kickNoteSel[rid] = ta.value;
  // 同一张卡在批量区和卡片区各有一处备注框：同步内容
  document.querySelectorAll(`[data-kick-note="${rid}"]`).forEach((other) => {
    if (other !== ta && other.value !== ta.value) other.value = ta.value;
  });
});
function muteBtn(r) { return `<button class="btn ghost mute" data-mute="${r.id}" title="静默：不处理这件事、不叫醒任何人，维持现状">${icon('moon', 13)}静默</button>`; }
async function muteReport(rid) {
  try { await api('/api/mute', { report_id: Number(rid) }); expanded.delete(Number(rid)); await refresh(); if (view === 'mail') await loadMail(); toast(`#${rid} 已静默`); }
  catch (e) { toast(e.message); }
}
function cardActions(r) {
  const opts = r.options || [];
  const m = r.meta || {};
  if (r.kind === 'bot-action' && opts.length === 2) {
    return `<div class="acts"><button class="btn primary" data-answer="${r.id}" data-text="${esc(opts[0])}">${esc(opts[0])}</button>
      <button class="btn" data-answer="${r.id}" data-text="${esc(opts[1])}">${esc(opts[1])}</button></div>`;
  }
  if (m.external && m.web_only) {   // 外部卡片要在外部网页完成（例如带 2FA 的发布批准）：只给链接
    return `<div class="acts">${m.url ? `<a class="btn primary" href="${esc(m.url)}" target="_blank" rel="noopener">${icon('arrow-r', 14)}去${esc(m.source || '外部')}网页处理</a>` : ''}
      ${muteBtn(r)}<span class="hint-inline">这件只能在${esc(m.source || '外部')}网页完成，麻薯不代答</span></div>`;
  }
  if ((m.questions || []).length) return questionsHtml(r);   // 多问题请示（#37）：每题点选，全部选好一次提交
  const twoWay = (r.gate || r.kind === 'confirm') && opts.length >= 2;
  if (twoWay) {
    const yes = `${icon(r.gate ? 'pen' : 'check', 14)}${esc(opts[0])}`;
    if (r.gate === 'irreversible') {
      return `<div class="acts danger-zone"><input data-confirm-input="${r.id}" placeholder="不可逆：输入项目 id「${esc(r.film_id || '')}」确认">
        <button class="btn danger" data-answer="${r.id}" data-text="${esc(opts[0])}" data-need="${esc(r.film_id || '')}">${yes}</button>
        <button class="btn" data-reject="${r.id}" data-label="${esc(opts[1])}">${esc(opts[1])}…</button></div>
        <div class="acts reject" id="rej-${r.id}" hidden><input data-reject-input="${r.id}" placeholder="理由（可选，会转给提出的人）">
        <button class="btn danger" data-reject-go="${r.id}" data-label="${esc(opts[1])}">确认${esc(opts[1])}</button></div>`;
    }
    const config = `kick-config:${r.id}`;
    return `${r.gate === 'kickoff' ? `<details class="chat-fold kick-config" data-dkey="${config}" ${detailsOpen(config)}>
      <summary>${icon('chev-r', 14)}执行配置</summary>${kickExecHtml(r)}</details>${kickNoteHtml(r)}` : ''}<div class="acts">
      <button class="btn primary" data-answer="${r.id}" data-text="${esc(opts[0])}">${yes}</button>
      <button class="btn danger" data-reject="${r.id}" data-label="${esc(opts[1])}">${esc(opts[1])}…</button>
      ${muteBtn(r)}<span class="hint-inline">${r.gate ? `审批后 ${esc(String(state.approval_ttl_hours || 2))} 小时内有效` : ''}</span></div>
      <div class="acts reject" id="rej-${r.id}" hidden>
        <input data-reject-input="${r.id}" placeholder="理由（可选，会转给提出的人）">
        <button class="btn danger" data-reject-go="${r.id}" data-label="${esc(opts[1])}">确认${esc(opts[1])}</button></div>`;
  }
  const btns = opts.map((o) => `<button class="btn opt ${m.recommend === o ? 'rec' : ''}" data-answer="${r.id}" data-text="${esc(o)}">${m.recommend === o ? icon('star', 13) : ''}${esc(o)}</button>`).join('');
  return `<div class="acts">${btns}<input placeholder="${btns ? '或者直接写几句…' : '写下您的回复…'}" data-reply-input="${r.id}">
    <button class="btn primary" data-reply="${r.id}">回复</button>${muteBtn(r)}</div>`;
}
// 多问题请示（#37，像 Claude 的提问）：每题一块，选项可点、「其他」可写字；全部选好后「提交」一次发出。
// 作答先记在 qPicks（按上报编号），消息重画时不丢；提交成功后清掉。
const qPicks = {};
function qPickOf(rid) { return qPicks[rid] || (qPicks[rid] = {}); }
// #36 安全复核第四轮：终端确认卡的正文是终端原文（含命令），不能走 Markdown——链接、代码块会把命令藏起来
function cardBody(r) { return parsed(r.meta, {}).terminal_prompt ? `<pre class="term-raw">${esc(r.text)}</pre>` : md(r.text); }
function qsOf(rid) { return (reports[rid]?.meta || {}).questions || []; }
function qMissing(rid) {
  const pk = qPickOf(rid);
  return qsOf(rid).map((_, i) => i).filter((i) => !pk[i]?.a).map((i) => i + 1);
}
function questionsHtml(r) {
  const qs = (r.meta || {}).questions || [];
  const pk = qPickOf(r.id);
  const miss = qMissing(r.id);
  const blocks = qs.map((q, i) => {
    const sel = pk[i] || {};
    const opts = (q.options || []).map((o) => {
      const on = sel.a === o.label && !sel.other;
      const rec = q.recommend === o.label;
      return `<button type="button" class="q-opt${on ? ' on' : ''}${rec ? ' rec' : ''}" data-q-pick="${r.id}" data-q="${i}" data-label="${esc(o.label)}">
        <span class="q-opt-t">${rec ? icon('star', 12) : ''}${esc(o.label)}</span>${o.description ? `<span class="q-opt-d">${esc(o.description)}</span>` : ''}</button>`;
    }).join('');
    return `<div class="q-block${sel.a ? ' done' : ''}">
      <div class="q-head">${q.header ? `<span class="q-chip">${esc(q.header)}</span>` : ''}<span class="q-no">${i + 1} / ${qs.length}</span></div>
      <div class="q-title">${esc(q.question)}</div>
      <div class="q-opts">${opts}</div>
      <input class="q-other" data-q-other="${r.id}" data-q="${i}" placeholder="其他：自己写…" value="${sel.other ? esc(sel.a) : ''}"></div>`;
  }).join('');
  const left = miss.length ? `还差第 ${miss.join('、')} 题` : `${qs.length} 题已全部选好`;
  return `<div class="q-wrap" data-q-card="${r.id}">${blocks}
    <div class="q-submit"><span class="q-left">${esc(left)}</span>${muteBtn(r)}
      <button class="btn primary" data-q-submit="${r.id}" ${miss.length ? 'disabled' : ''}>提交 ${qs.length} 题</button></div></div>`;
}
function paintQuestions(rid) {
  const wrap = document.querySelector(`[data-q-card="${rid}"]`);
  if (wrap && reports[rid]) wrap.outerHTML = questionsHtml(reports[rid]);
}
// 在「其他」里打字：不重画（保住输入焦点），只同步选项高亮与提交按钮
function syncQuestions(rid) {
  const wrap = document.querySelector(`[data-q-card="${rid}"]`);
  if (!wrap) return;
  const miss = qMissing(rid);
  const pk = qPickOf(rid);
  wrap.querySelectorAll('.q-block').forEach((b, i) => b.classList.toggle('done', !!pk[i]?.a));
  const btn = wrap.querySelector('[data-q-submit]');
  if (btn) btn.disabled = miss.length > 0;
  const left = wrap.querySelector('.q-left');
  if (left) left.textContent = miss.length ? `还差第 ${miss.join('、')} 题` : `${qsOf(rid).length} 题已全部选好`;
}
document.addEventListener('input', (ev) => {
  const t = ev.target;
  if (!t?.dataset || t.dataset.qOther === undefined) return;
  const rid = t.dataset.qOther;
  const i = Number(t.dataset.q);
  const v = t.value.trim();
  const pk = qPickOf(rid);
  if (v) pk[i] = { a: v, other: true }; else delete pk[i];
  t.closest('.q-block')?.querySelectorAll('.q-opt.on').forEach((b) => b.classList.remove('on'));
  syncQuestions(rid);
});
async function answerQuestions(rid, el = null) {
  const qs = qsOf(rid);
  const miss = qMissing(rid);
  if (miss.length) return toast(`还差第 ${miss[0]} 题`);
  const pk = qPickOf(rid);
  const answers = {};
  qs.forEach((_, i) => { answers[i + 1] = pk[i].a; });
  const card = el || document.getElementById(`card-${rid}`) || document.getElementById(`raised-${rid}`);
  card?.classList.add('busy');
  card?.querySelectorAll('button,input').forEach((x) => { x.disabled = true; });
  try {
    await api('/api/answer', { report_id: Number(rid), answers });
    delete qPicks[rid];
    expanded.delete(Number(rid));
    await refresh();
    if (view === 'mail') await loadMail();
    const left = (state.inbox || []).length;
    toast(`#${rid} 已回复（${qs.length} 题）${left ? `，还有 ${left} 件待处理` : '，待办清空'}`);
  } catch (e) {
    card?.classList.remove('busy');
    card?.querySelectorAll('button,input').forEach((x) => { x.disabled = false; });
    toast(e.message);
  }
}
// 卡片 / 折叠块的展开状态：重画消息时保留
const openDetails = new Set();
document.addEventListener('toggle', (ev) => {
  const k = ev.target.dataset?.dkey;
  if (k && ev.target.isConnected) { if (ev.target.open) openDetails.add(k); else openDetails.delete(k); }
  if (ev.target.open && ev.target.isConnected && ev.target.dataset?.processRef) loadChatProcess(ev.target);
}, true);
document.addEventListener('click', (ev) => {
  const fold = ev.target.closest('.chat-fold > summary')?.parentElement;
  if (!fold) return;
  // 原生 toggle 事件可能晚于下一次刷新，先记住这次点击的展开状态。
  if (fold.open) openDetails.delete(fold.dataset.dkey);
  else openDetails.add(fold.dataset.dkey);
  if (fold.matches('.live-process, .sess-detail')) setTimeout(pollDetail, 0);
});
function detailsOpen(k) { return openDetails.has(k) ? 'open' : ''; }
function goLink(attrs, label = '查看') { return `<a class="card-go" ${attrs}>${label}${icon('arrow-r', 13)}</a>`; }
function renderCard(m) {
  const r = reports[m.report_id];
  const primary = m.kind === 'card';
  const domId = primary ? `card-${m.report_id}` : `raised-${m.report_id}`;
  if (!r) return `<div class="card" id="${domId}"><div class="card-main"><div class="ct muted">#${m.report_id} 加载中…</div></div></div>`;
  const notify = NOTIFY.includes(r.kind);
  const open = r.status === 'open';
  const superseded = r.status === 'superseded' || !!r.superseded_by;
  const staleLabel = superseded ? (r.superseded_by ? `已被 #${r.superseded_by} 取代` : (r.stale_reason || '已被取代')) : (r.stale_reason ? `已过时：${r.stale_reason}` : '');
  const isStale = superseded || (open && !!r.stale_reason);
  const mtType = r.msg_type || (r.gate || r.kind === 'confirm' ? 'approve' : (notify ? 'fyi' : 'ask'));
  const mtLabel = r.msg_type_label || MSG_TYPE[mtType] || mtType;
  const mine = open && !notify && !isStale && r.holder === 'executive';
  const canAct = open && !notify && (mine || expanded.has(r.id) || (r.holder === 'executive' && isStale));
  const seqCh = r.film_id ? (r.seq_key ? `${r.film_id}/${r.seq_key}` : r.film_id) : '';
  const cardMsg = messages.find((x) => x.kind === 'card' && x.report_id === r.id);
  const kindCls = r.gate ? 'gate' : (r.kind === 'confirm' ? 'confirm' : (notify ? 'note' : 'ask'));
  let link = '';
  if (primary && r.seq_key) link = goLink(`data-go="${esc(seqCh)}" data-focus="raised-${r.id}" title="去这个功能"`);
  else if (!primary && cardMsg) link = goLink(`data-go="${esc(cardMsg.channel)}" data-focus="card-${r.id}" title="${cardMsg.channel === MAIN ? '主对话' : '子脑对话'}里的卡片"`);
  const stTag = superseded
    ? `<span class="tag k-stale">${esc(staleLabel)}</span>`
    : (r.stale_reason && open ? `<span class="tag k-stale">已过时</span>` : (notify ? '<span class="tag k-note">通知</span>' : (open ? '' : '<span class="tag k-done">已回复</span>')));
  const typeTag = `<span class="tag mt-${esc(mtType)}">${esc(mtLabel)}</span>`;
  const kindText = KIND[r.kind] || r.kind;
  const kindTag = kindText !== mtLabel && r.gate !== 'kickoff' ? `<span class="tag k-${kindCls}">${esc(kindText)}</span>` : '';
  const head = `<div class="ch">${stTag}${typeTag}${kindTag}
      <span class="origin">${esc(r.origin)}</span><span class="rid">#${r.id}</span><span class="time">${timeText(m.ts)}</span></div>`;
  // 通知类（阶段完成、通报……）：一行标题，正文折叠
  if (notify) {
    const title = r.summary || firstLine(r.text, 80);
    const more = String(r.text || '').trim() !== String(title).trim();
    return `<div class="card compact ${kindCls} ${open ? '' : 'closed'}" id="${domId}">${cardAv(r)}
      <div class="card-main">${head}<div class="ct-title">${esc(title)}</div>
        ${more ? `<details class="ct-more" data-dkey="c${r.id}" ${detailsOpen(`c${r.id}`)}><summary>展开全文</summary><div class="ct">${cardBody(r)}</div></details>` : ''}</div>${link}</div>`;
  }
  const chips = [];
  if (r.gate && r.gate !== 'kickoff') chips.push(`<span class="chip warn">${icon('pen', 12)}${esc(GATE[r.gate] || r.gate_label || r.gate)}</span>`);
  if (r.kind === 'confirm' && r.stage_label) chips.push(`<span class="chip">${icon('arrow-r', 12)}申请进入 ${esc(r.stage_label)}</span>`);
  if (r.seq_key && primary) chips.push(`<button class="chip link" data-go="${esc(seqCh)}">${icon('clipboard', 12)}功能状态</button>`);
  for (const d of r.docs || []) chips.push(`<button class="chip link" data-doc="${esc(seqCh)}" data-path="${esc(d.path)}">${icon('doc', 12)}${esc(d.label)}</button>`);
  const mt = r.meta || {};
  if (mt.external) chips.push(mt.url ? `<a class="chip link" href="${esc(mt.url)}" target="_blank" rel="noopener">${icon('arrow-ur', 12)}${esc(mt.source || '外部')} ${esc(mt.ref || '')}</a>`
    : `<span class="chip">${esc(mt.source || '外部')} ${esc(mt.ref || '')}</span>`);
  if (mt.reversible === false) chips.push('<span class="chip bad">不可逆</span>');
  if (mt.impact) chips.push(`<span class="chip">影响：${esc(mt.impact)}</span>`);
  for (const a of mt.anomalies || []) chips.push(`<span class="chip bad">${icon('alert', 12)}${esc(a)}</span>`);
  if (mt.head && !mt.external) chips.push(`<span class="chip mono" title="审批绑定这个提交，代码变了要重新审批">@ ${esc(mt.head.slice(0, 8))}</span>`);
  if (mt.diff && !mt.external) chips.push(`<span class="chip mono">${mt.diff.commits} 提交 · ${mt.diff.files} 文件 · +${mt.diff.insertions} −${mt.diff.deletions}</span>`);
  const acBox = mt.ac ? `<details class="ac-box" data-dkey="ac${r.id}" ${detailsOpen(`ac${r.id}`)}><summary>验收标准 ${mt.ac.passed}/${mt.ac.total} 通过</summary>${mt.ac.items.map((i) =>
    `<div class="ac-row ${i.passes ? 'ok' : 'no'}">${icon(i.passes ? 'check' : 'x', 12)}<b>${esc(i.id)}</b> ${esc(i.text)}</div>`).join('')}</details>` : '';
  const recLine = mt.recommend ? `<div class="rec-line">${icon('star', 13)}推荐：<b>${esc(mt.recommend)}</b>${mt.why ? ` —— ${esc(mt.why)}` : ''}${mt.recommend_by ? `<span class="k">（${esc(mt.recommend_by)}）</span>` : ''}</div>` : '';
  const route = (r.route || []).filter((x) => x.action === 'pass').map((x) =>
    `<div class="op"><b>${esc(x.who)}</b>${x.auto ? '<span class="tag">超时上交</span>' : ''}<span>${esc(x.note || '（无意见）')}</span></div>`).join('');
  let foot = '';
  if (canAct) foot = cardActions(r);
  else if (open && !notify) foot = `<div class="done-line wait">${icon('clock', 13)}在${esc(holderName(r))}手上 · ${waited(r)}
      <button class="btn small" data-expand="${r.id}">直接批复</button></div>`;
  else if (!open) foot = closedLine(r);
  if (r.gate === 'kickoff' && !isStale) {
    // 1. 读已有结构，兼容旧卡把标题、配置、需求和方案拼在一起的格式。
    const raw = String(r.text || '').trim();
    const marker = /\n[ \t]*方案[（(]docs\/plan\.md[）)][：:][ \t]*\r?\n/.exec(raw);
    const preface = marker ? raw.slice(0, marker.index).trim() : raw;
    const plan = marker ? raw.slice(marker.index + marker[0].length).trim() : '';
    const title = mt.kickoff_title || r.summary || firstLine(preface, 100);
    const description = preface.match(/(?:^|\n)需求[：:]\s*([\s\S]*)/)?.[1]?.trim() || '';
    const planSummary = plan.match(/^#{1,6}[ \t]+摘要[ \t]*\r?\n+([\s\S]*?)(?=\n[ \t]*\n|\n#{1,6}[ \t]|$)/m)?.[1]?.trim();
    const prefaceText = preface.split(/\r?\n/).filter((line) => line.trim() && !/^(?:申请开工|执行者[：:]|选择理由[：:]|工作区[：:]|token 预算[：:])/.test(line)).join('\n');
    const summary = (planSummary || mt.kickoff_brief || description || prefaceText || mt.why || mt.impact || '')
      .replace(/\s+/g, ' ').trim();
    const preview = summary.length > 160 ? `${summary.slice(0, 160)}…` : summary;
    const planKey = `kick-plan:${r.id}`;
    const rawKey = `kick-original:${r.id}`;

    // 2. 把摘要和批准操作留在正面，方案按原 Markdown 层次呈现。
    const hasRequirement = /^#{1,6}[ \t]+需求[ \t]*$/m.test(plan);
    return `<div class="card kickoff-card ${kindCls} ${mine ? 'need' : ''} ${open ? '' : 'closed'}" id="${domId}">${cardAv(r)}
      <div class="card-main">${head}<div class="ct-title">${esc(title)}</div>
      ${preview && preview !== title ? `<div class="kick-summary">${md(preview)}</div>` : ''}
      ${mt.preset_name || mt.preset_why ? `<div class="kick-preset">${[mt.preset_name && `预设：${esc(mt.preset_name)}`, mt.preset_why && `理由：${esc(mt.preset_why)}`].filter(Boolean).join(' · ')}</div>` : ''}
      <details class="chat-fold kick-plan" data-dkey="${planKey}" ${detailsOpen(planKey)}>
        <summary>${icon('chev-r', 14)}查看方案</summary>
        <div class="ct kick-plan-body">${!hasRequirement && description ? md(`## 需求\n\n${description}`, 1) : ''}${plan ? md(plan, 1) : (!description ? md(preface, 1) : '')}</div>
        ${chips.length ? `<div class="chips">${chips.join('')}</div>` : ''}${acBox}
        <details class="chat-fold" data-dkey="${rawKey}" ${detailsOpen(rawKey)}>
          <summary>${icon('chev-r', 14)}申请原文</summary><div class="ct kick-plan-body">${md(raw)}</div></details>
      </details>
      ${recLine}${route ? `<div class="route"><div class="route-h">各级意见</div>${route}</div>` : ''}${foot}
      ${open && canAct && mt.if_no_reply ? `<div class="hint-inline">不回复：${esc(mt.if_no_reply)}</div>` : ''}${link}</div></div>`;
  }
  if (isStale) {
    const sumTitle = r.summary || firstLine(r.text, 70);
    const metaHead = `<div class="ch"><span class="origin">${esc(r.origin)}</span><span class="time">${timeText(m.ts)}</span></div>`;
    return `<div class="card stale ${kindCls} ${open ? '' : 'closed'}" id="${domId}">${cardAv(r)}
      <div class="card-main">
        <details class="card-stale-fold" data-dkey="st${r.id}" ${detailsOpen(`st${r.id}`)}>
          <summary>${typeTag}<span class="rid">#${r.id}</span><span class="stale-sum">${esc(sumTitle)}</span>${staleLabel ? `<span class="stale-why">${esc(staleLabel)}</span>` : ''}</summary>
          <div class="stale-body">${metaHead}<div class="ct">${cardBody(r)}</div>
          ${chips.length ? `<div class="chips">${chips.join('')}</div>` : ''}
          ${acBox}${recLine}${route ? `<div class="route"><div class="route-h">各级意见</div>${route}</div>` : ''}${foot}</div>
        </details>
      </div>${link}</div>`;
  }
  return `<div class="card ${kindCls} ${mine ? 'need' : ''} ${open ? '' : 'closed'}" id="${domId}">${cardAv(r)}
    <div class="card-main">${head}
    <div class="ct">${cardBody(r)}</div>
    ${chips.length ? `<div class="chips">${chips.join('')}</div>` : ''}
    ${acBox}${recLine}${route ? `<div class="route"><div class="route-h">各级意见</div>${route}</div>` : ''}${foot}
    ${open && canAct && mt.if_no_reply ? `<div class="hint-inline" style="margin-top:6px">不回复：${esc(mt.if_no_reply)}</div>` : ''}</div>${link}</div>`;
}
function whoLine(name, role, ts, extra = '') {
  return `<div class="who"><b>${esc(name)}</b>${role ? `<span class="sep">·</span><span class="role">${esc(role)}</span>` : ''}${ts ? `<span class="sep">·</span><span class="ts">${timeText(ts)}</span>` : ''}${extra}</div>`;
}
function renderReportMsg(m) {
  const r = reports[m.report_id];
  const to = m.target === 'assistant' ? '麻薯 · 主脑' : '麻薯';
  const st = !r ? '' : (r.status !== 'open' ? `<span class="tag">已结案</span>` : `<span class="tag k-ask">在${esc(LEVEL[r.holder])}手上</span>`);
  return `<div class="msg small">${letterAv('', 'av sm')}<div class="body">
    ${whoLine('调度器', '', m.ts, `<span class="tag">上报 #${m.report_id} → ${to}</span>${st}`)}
    <details class="bubble" data-dkey="r${m.id}" ${detailsOpen(`r${m.id}`)}><summary>${esc((r && r.summary) || m.text.split('\n')[1] || '')}</summary>${md(m.text)}</details></div></div>`;
}
function renderMsg(m) {
  switch (m.kind) {
    case 'notice': return `<div class="notice"><span>${md(m.text)}</span></div>`;
    case 'handover': return `<div class="handover">${esc(m.text)}</div>`;
    case 'event': return renderEvent(m);
    case 'card': case 'raised': return renderCard(m);
    case 'brief': return `<div class="card brief"><div class="card-main"><div class="ch"><span class="tag gold">需求</span></div><div class="ct">${md(m.text)}</div></div></div>`;
    case 'report': return renderReportMsg(m);
    case 'digest': return `<div class="msg small">${letterAv('', 'av sm')}<div class="body">${whoLine('调度器', '', m.ts, '<span class="tag gold">简报数据 → 主脑</span>')}
      <details class="bubble" data-dkey="d${m.id}" ${detailsOpen(`d${m.id}`)}><summary>麻薯据此整理简报（点开看原始数据）</summary>${md(m.text)}</details></div></div>`;
    default: break;
  }
  if (m.sender === 'executive') {
    const to = m.target === MAIN || m.target.startsWith('producer:') || isHubCh(m.channel) || isHubCh(m.target) ? '' : `→ 执行者`;
    return `<div class="msg me"><div class="body"><div class="who">${copyBtn(m)}${to ? `<span class="tag">${to}</span>` : ''}<b>我</b><span class="sep">·</span><span class="ts">${timeText(m.ts)}</span></div>
      <div class="bubble${chatFull() && m.text.length > 700 && !expanded.has(`me${m.id}`) ? ' clip' : ''}">${md(m.text)}</div>${chatFull() && m.text.length > 700 ? `<button class="term-link" type="button" data-mf-more="me${m.id}">${expanded.has(`me${m.id}`) ? '收起' : '展开全文'}</button>` : ''}${galleryHtml(m.text)}</div></div>`;
  }
  const [name, role] = whoOf(m);
  const tag = { memo: '主脑指示', note: '条子', answer: '批复', forward: '转呈主脑' }[m.kind];
  let text = m.text;
  let quick = '';
  // 选项行不一定在最后（比如联网搜索后会在末尾附 Sources），取最后一个选项行，按钮放在气泡下面
  const qm = ['assistant', 'producer', 'bot'].includes(m.sender) && m.kind === 'reply'
    ? [...text.matchAll(/^[ \t]*(?:选项|快捷回复)[:：][ \t]*(.*\S.*)$/gm)].pop() : null;
  if (qm) {
    text = (text.slice(0, qm.index).replace(/\s+$/, '') + '\n\n' + text.slice(qm.index + qm[0].length).replace(/^\s+/, '')).trim();
    const live = messagesSynced && !messages.some((x) => x.id > m.id && x.channel === m.channel && x.sender === 'executive');
    const opts = qm[1].split(/\s*[|｜]\s*/).filter(Boolean).slice(0, 6);
    quick = `<div class="quick">${opts.map((o) => `<button class="btn opt" ${live ? '' : 'disabled'} data-quick="${esc(o)}">${esc(o)}</button>`).join('')}</div>`;
  }
  // 回复用「详情」标题标出可折叠的部分，普通正文和代码块按原样显示。
  const reply = text.trim();
  const split = m.kind === 'reply' && ['assistant', 'producer', 'crew', 'bot', 'worker'].includes(m.sender)
    ? [...reply.matchAll(/\x60{3}[\s\S]*?(?:\x60{3}|$)|(?:^|\n)#{2,6}[ \t]+(详情|详细说明)[ \t]*(?=\r?\n|$)/g)].find((match) => match[1]) : null;
  const lead = split ? reply.slice(0, split.index).trim() : '';
  const rest = split ? reply.slice(split.index + split[0].length).trim() : '';
  let body;
  if (lead && rest) {
    const key = `reply:${m.id}`;
    body = `<div class="reply-lead">${mdCardRefs(lead, m.sender)}</div>
      <details class="chat-fold reply-fold" data-dkey="${key}" ${detailsOpen(key)}>
      <summary>${icon('chev-r', 14)}<span class="fold-closed">查看详情</span><span class="fold-open">收起详情</span></summary>
      <div class="reply-detail">${mdCardRefs(rest, m.sender)}</div></details>`;
  } else body = mdCardRefs(text, m.sender);
  const process = m.kind === 'reply' && m.camera_id ? `<details class="chat-fold reply-process" data-dkey="process:${m.id}"
      data-process-ref="reply=${m.id}" ${detailsOpen(`process:${m.id}`)}>
      <summary>${icon('chev-r', 14)}思考过程</summary><div class="process-content" aria-live="polite"></div></details>` : '';
  if (chatFull()) return fullMsgHtml(m, name, role, mdCardRefs(text, m.sender), `${galleryHtml(text)}${imgStripHtml(imagesOf(m).filter((p) => !text.includes(p)), 'msg-imgs')}${quick}`);
  return `<div class="msg ${m.kind === 'forward' ? 'small' : ''} ${m.sender}">${avOf(m)}<div class="body">
    ${whoLine(name, role, m.ts, `${tag ? `<span class="tag gold">${tag}</span>` : ''}${copyBtn(m)}`)}
    <div class="bubble">${body}${process}</div>${galleryHtml(text)}${imgStripHtml(imagesOf(m).filter((p) => !text.includes(p)), 'msg-imgs')}${quick}</div></div>`;
}
function copyBtn(m) { return `<button class="msg-copy" data-copymsg="${m.id}" title="复制这条">${icon('copy', 12)}复制</button>`; }
function renderEvent(m) {
  const i = m.text.indexOf('|');
  const type = i > 0 ? m.text.slice(0, i) : 'info';
  const text = i > 0 ? m.text.slice(i + 1) : m.text;
  const f = filmOf(m.film_id);
  const s = f && m.seq_key ? f.sequences.find((x) => x.key === m.seq_key) : null;
  const ch = f ? (s ? seqCh(f, s) : f.id) : '';
  const [ic, label] = { stage: ['check-c', '阶段完成'], done: ['flag', '已完成'], warn: ['alert', '注意'] }[type] || ['bell', '动态'];
  return `<div class="card compact event ev-${esc(type)}"><div class="av ev-av">${icon(ic, 17)}</div>
    <div class="card-main"><div class="ch"><span class="tag k-ev">${label}</span><span class="origin">${f ? `${esc(f.title)}${s ? ` #${esc(s.num ?? '')} ${esc(s.title)}` : ''}` : ''}</span><span class="time">${timeText(m.ts)}</span></div>
      <div class="ct-title">${esc(text)}</div></div>${ch ? goLink(`data-go="${esc(ch)}"`) : ''}</div>`;
}
// 阻塞型用户卡等满 6 小时的聚合提示（调度器 stale_blocking_banner）：可收起；收起后同一批卡不再弹，有新卡再出现
function renderStaleBanner() {
  const bar = $('#pendingBar');
  let el = $('#staleBanner');
  const list = state.stale_blocking_banner || [];
  const sig = list.map((x) => x.report_id).join(',');
  let hid = '';
  try { hid = localStorage.getItem('mashu.staleBanner') || ''; } catch { /* 忽略 */ }
  if (!bar || !list.length || hid === sig) { if (el) el.remove(); return; }
  if (!el) { el = document.createElement('div'); el.id = 'staleBanner'; el.className = 'stale-banner'; bar.parentNode.insertBefore(el, bar); }
  el.dataset.sig = sig;
  el.innerHTML = `<span class="sb-title">${icon('clock', 15)}${list.length} 个功能卡在等你超 6 小时</span>
    <div class="sb-list">${list.slice(0, 4).map((x) => `<button class="sb-item" data-go="${esc(x.seq_key ? `${x.film}/${x.seq_key}` : (x.film || MAIN))}" data-focus="${x.seq_key ? 'raised' : 'card'}-${x.report_id}" title="${esc(x.summary)}">
      <span class="sb-feat">${esc(x.feature || x.film || '')}</span>${esc(x.summary)}<span class="sb-age">已等 ${x.age_hours} 小时${x.crew_stopped ? ' · 执行者已停' : ''}</span></button>`).join('')}${list.length > 4 ? `<span class="sb-more">…还有 ${list.length - 4} 件</span>` : ''}</div>
    <button class="btn small ghost" data-stale-dismiss title="收起（有新的卡等满 6 小时才会再出现）">收起</button>`;
}
// ---------- 待你处理卡片：待办条与卡号链接（纯函数，测试见 tests/test_web_pending_bar.py）----------
// 卡落到哪个对话、定位哪个元素：功能的序列卡在序列对话里（raised-N），其余在功能 / 主对话（card-N）
// 被并入头卡的卡（merged_into）：头卡还在待处理里就跳到头卡；头卡已结时调度器会让它单独出卡，跳它自己（cysj #2800）
function pendingCardTarget(r, cards) {
  const all = cards || (typeof state !== 'undefined' && state && state.inbox ? new Map(state.inbox.map((x) => [Number(x.id), x])) : null);
  const head = r.merged_into && all ? all.get(Number(r.merged_into)) : null;
  if (head && head.id !== r.id && !head.merged_into) return pendingCardTarget(head, all);
  if (r.film_id && r.seq_key) return { ch: `${r.film_id}/${r.seq_key}`, focus: `raised-${r.id}` };
  return { ch: typeof reportCh === 'function' ? reportCh(r) : (r.film_id || MAIN), focus: `card-${r.id}` };      // 纯函数区域：测试里没有 bot 辅助函数时退回项目频道
}
function pendingCardMap(list) { return new Map((list || []).map((r) => [Number(r.id), r])); }
// 子脑 / 主脑消息 HTML 里的 #NNNN：只有待你处理的卡才变成可点链接；代码、已有链接、按钮里的原样保留
function linkCardRefs(html, cards) {
  if (!cards || !cards.size) return html;
  let depth = 0;
  return String(html).split(/(<[^>]+>)/).map((tok) => {
    if (tok.startsWith('<')) {
      const m = tok.match(/^<\s*(\/?)\s*(code|pre|a|button)\b/i);
      if (m) depth = Math.max(0, depth + (m[1] ? -1 : 1));
      return tok;
    }
    if (depth) return tok;
    return tok.replace(/(^|[^\w&#])#(\d{2,6})(?!\d)/g, (all, pre, num) => {
      const r = cards.get(Number(num));
      if (!r) return all;
      const t = pendingCardTarget(r, cards);
      return `${pre}<a class="card-ref" data-go="${esc(t.ch)}" data-focus="${esc(t.focus)}" title="待你处理：${esc(r.summary || '')}">#${num}</a>`;
    });
  }).join('');
}
// 子脑 / 主脑的正文渲染：卡号可点；其他发言人照旧
function mdCardRefs(text, sender) {
  const h = md(text);
  return sender === 'assistant' || sender === 'producer' ? linkCardRefs(h, pendingCardMap(state.inbox)) : h;
}
// ---------- 待你处理卡片结束 ----------
function renderPendingBar() {
  renderStaleBanner();
  const bar = $('#pendingBar');
  let list = state.inbox || [];
  if (current !== MAIN) list = list.filter((r) => current === r.film_id || current === `${r.film_id}/${r.seq_key}`);
  if (!list.length) { bar.hidden = true; renderBatchKickoff(); return; }
  bar.hidden = false;
  bar.innerHTML = `<span class="pb-title">${icon('inbox', 15)}待您处理 <b>${list.length}</b> 件</span>
    <div class="pb-list">${list.slice(0, 5).map((r) => {
      const t = pendingCardTarget(r);
      return `<button class="pb-item ${r.gate ? 'gate' : ''}" data-go="${esc(t.ch)}" data-focus="${esc(t.focus)}" title="#${r.id} ${esc(r.summary || '')}">${current === MAIN && r.film_id ? `<span class="pb-film">${esc((filmOf(r.film_id) || {}).title || r.film_id)}</span>` : ''}
      <span class="pb-id">#${r.id}</span><span class="tag k-${r.gate ? 'gate' : (r.kind === 'confirm' ? 'confirm' : 'ask')}">${esc(KIND[r.kind] || r.kind)}</span>${esc(r.summary || '')}</button>`;
    }).join('')}</div>
    <button class="btn small" data-next="0">逐件处理${icon('arrow-d', 13)}</button>`;
  renderBatchKickoff();
}
// 全选时按钮写「全部批准」：一次点击全开工；取消勾选后变成「批准所选」（#54）
function bkLabel(n, total) { return n === total && total > 0 ? `全部批准（${n}）` : `批准所选（${n}）`; }
function renderBatchKickoff() {
  const box = $('#batchKickoff');
  if (!box) return;
  if (current.includes('/')) { box.hidden = true; box._sig = ''; return; }
  const kicks = (state.inbox || []).filter((r) => r.gate === 'kickoff' && r.status === 'open' && !r.stale_reason && r.film_id);
  const byBotChannel = new Map();
  for (const r of kicks) {
    const ch = reportCh(r);
    if (current !== MAIN && ch !== current) continue;
    if (!byBotChannel.has(ch)) byBotChannel.set(ch, []);
    byBotChannel.get(ch).push(r);
  }
  const groups = [...byBotChannel.entries()].filter(([, arr]) => arr.length >= 2);
  if (!groups.length) { box.hidden = true; box._sig = ''; return; }
  box.hidden = false;
  const sig = JSON.stringify([current, groups.map(([ch, arr]) => [ch, arr.map((r) => {
    const meta = kickMetaOf(r);
    return [r.id, meta?.kickoff_brief, meta?.exec];
  })])]);
  if (box._sig && box.contains(document.activeElement) && document.activeElement.matches('textarea,select')) return;
  if (box._sig === sig) {
    // 只更新选中计数
    groups.forEach(([ch, arr]) => {
      const btn = box.querySelector(`[data-bk-approve="${ch}"]`);
      const n = arr.filter((r) => batchKickChecked[r.id] !== false).length;
      if (btn) { btn.textContent = bkLabel(n, arr.length); btn.disabled = n === 0; }
    });
    return;
  }
  box._sig = sig;
  const html = groups.map(([ch, arr]) => {
    const fid = arr[0].film_id;
    const f = filmOf(fid);
    const bot = f ? botOfCh(f, ch) : null;
    const label = [f?.title || fid, ch !== fid ? bot?.name : null].filter(Boolean).join(' · ');
    arr.forEach((r) => { if (!(r.id in batchKickChecked)) batchKickChecked[r.id] = true; });
    const nChecked = arr.filter((r) => batchKickChecked[r.id] !== false).length;
    const rowsHtml = arr.map((r) => {
      const checked = batchKickChecked[r.id] !== false;
      const s = f && r.seq_key ? (f.sequences || []).find((x) => x.key === r.seq_key) : null;
      const title = s ? `#${s.num ?? ''} ${s.title}` : (r.summary || `#${r.id}`);
      const goCh = r.seq_key ? `${fid}/${r.seq_key}` : fid;
      const brief = kickMetaOf(r)?.kickoff_brief;
      return `<div class="bk-row" data-bk-row="${r.id}" data-bk-film="${esc(ch)}">
        <label class="bk-chk"><input type="checkbox" data-bk-check="${r.id}" data-bk-film="${esc(ch)}" aria-label="${esc(title)}" ${checked ? 'checked' : ''}></label>
        <div class="bk-title"><a class="bk-link" data-go="${esc(goCh)}" title="${esc(r.summary || '')}">${esc(title)}</a><span class="bk-rid">#${r.id}</span></div>
        <div class="bk-exec">${kickExecHtml(r)}</div>
        ${brief ? `<div class="bk-brief">${esc(brief)}</div>` : ''}
        <div class="bk-note">${kickNoteHtml(r, true)}</div>
      </div>`;
    }).join('');
    return `<div class="bk-group" data-bk-group="${esc(ch)}">
      <div class="bk-head">
        <div class="bk-ht">
          <label class="bk-all"><input type="checkbox" data-bk-all="${esc(ch)}" ${nChecked === arr.length ? 'checked' : ''}><span>全选</span></label>
          <b>${current === MAIN ? `${esc(label)} · ` : ''}待批开工（${arr.length} 张）</b>
          <span class="bk-sub">可逐行调整执行配置、写备注给执行者，逐张记审计</span>
        </div>
        <button class="btn primary small" data-bk-approve="${esc(ch)}" ${nChecked === 0 ? 'disabled' : ''}>${bkLabel(nChecked, arr.length)}</button>
      </div>
      <div class="bk-rows">${rowsHtml}</div>
    </div>`;
  }).join('');
  box.innerHTML = html;
}
async function batchApproveKickoff(fid, btn) {
  const group = document.querySelector(`[data-bk-group="${fid}"]`);
  if (!group) return;
  const rows = [...group.querySelectorAll('.bk-row')].filter((row) => row.querySelector('[data-bk-check]')?.checked);
  if (!rows.length) return toast('请先勾选要批准的开工卡');
  const items = rows.map((row) => {
    const rid = Number(row.dataset.bkRow);
    return { report_id: rid, exec: kickExecOf(rid), note: kickNoteOf(rid, row) };
  });
  if (btn) btn.disabled = true;
  try {
    const res = await api('/api/batch-kickoff', { items });
    items.forEach((it) => { delete batchKickChecked[it.report_id]; delete kickSel[it.report_id]; delete kickNoteSel[it.report_id]; });
    const box = $('#batchKickoff');
    if (box) box._sig = '';
    await refresh();
    const okN = (res.approved || []).length;
    const failN = (res.failed || []).length;
    toast(failN ? `已批准 ${okN} 张，${failN} 张失败：${res.failed[0]?.error || ''}` : `已批量批准 ${okN} 张开工卡`);
  } catch (e) {
    toast(e.message);
    if (btn) btn.disabled = false;
  }
}
// 正在卡片里打字（含输入法拼字）时不重画，停手后再补画；补画时按 data 属性找回同一个输入框，恢复焦点、光标和原始内容（12-13 用户：输入中经常被打断、失焦）
let typingAt = 0, imeOn = false;
document.addEventListener('input', (ev) => { if (ev.target?.matches?.('input,textarea')) typingAt = Date.now(); }, true);
document.addEventListener('compositionstart', () => { imeOn = true; }, true);
document.addEventListener('compositionend', () => { imeOn = false; typingAt = Date.now(); }, true);
const FOCUS_KEYS = ['replyInput', 'rejectInput', 'confirmInput', 'qOther', 'kickNote'];
function busyTyping(box) {
  const a = document.activeElement;
  return !!(a && box.contains(a) && a.matches('input,textarea') && (imeOn || Date.now() - typingAt < 4000));
}
function focusSnap(box) {
  const a = document.activeElement;
  if (!a || !box.contains(a) || !a.dataset) return null;
  const k = FOCUS_KEYS.find((x) => a.dataset[x] !== undefined);
  if (!k) return null;
  const attr = 'data-' + k.replace(/[A-Z]/g, (m) => '-' + m.toLowerCase());
  let sel = `[${attr}="${CSS.escape(a.dataset[k])}"]`;
  if (k === 'qOther') sel += `[data-q="${CSS.escape(a.dataset.q || '')}"]`;
  return { sel, value: a.value, s: a.selectionStart, e: a.selectionEnd };
}
function focusRestore(box, snap) {
  if (!snap) return;
  const i = box.querySelector(snap.sel);
  if (!i) return;
  if (i.value !== snap.value) i.value = snap.value;
  i.focus({ preventScroll: true });
  try { i.setSelectionRange(snap.s, snap.e); } catch (_) { /* 有些输入类型不支持选区 */ }
}
function renderMessages(stick) {
  const box = $('#messages');
  const nearBottom = box.scrollHeight - box.scrollTop - box.clientHeight < 140;
  const list = channelMessages(current);
  setTimeout(() => ensureBackfill(current), 0);
  renderLoadEarlier();
  if (!list.length) {
    box.innerHTML = current === MAIN
      ? '<div class="empty">这里是主对话，麻薯在这里管项目。<br>麻薯主导所有项目；各项目的阶段完成、会话异常、需要你帮忙的事都会出现在这里。<br>跟麻薯说说您想做什么，比如“把 ~/workspace/xxx 登记成项目，加一个导出功能”。</div>'
      : `<div class="empty">${chanLoading(current) ? '加载中…' : '还没有消息'}</div>`;
    box._html = '';
  } else {
    const html = list.map(renderMsg).join('');
    if (html === box._html && !stick) return renderLive();   // 没变化就不动 DOM，免得打断输入
    if (busyTyping(box)) return renderLive();                // 正在打字：这轮先不重画，下一轮刷新再补
    // 保留卡片里正在写的内容、展开的理由框和焦点
    const keep = {};
    box.querySelectorAll('[data-reply-input],[data-reject-input]').forEach((i) => { if (i.value) keep[i.outerHTML.match(/data-(reply|reject)-input="\d+"/)[0]] = i.value; });
    const opened = [...box.querySelectorAll('.acts.reject:not([hidden])')].map((x) => x.id);
    const act = document.activeElement;
    const actKey = act && box.contains(act) ? (act.outerHTML.match(/data-(reply|reject)-input="\d+"/) || [])[0] : null;
    const caret = actKey ? act.selectionStart : 0;
    const snap = focusSnap(box);
    const top = box.scrollTop;
    const prevMax = box._ch === current ? box._max || 0 : Infinity;
    box.innerHTML = html;
    box._html = html;
    list.forEach((m, i) => { if (box.children[i] && !box.children[i].id) box.children[i].id = `m-${m.id}`; });   // 红点跳转定位用
    list.forEach((m, i) => { if (m.id > prevMax) box.children[i]?.classList.add('enter'); });
    box._ch = current; box._max = list[list.length - 1].id;
    for (const [k, v] of Object.entries(keep)) { const i = box.querySelector(`[${k}]`); if (i) i.value = v; }
    for (const id of opened) { const x = document.getElementById(id); if (x) x.hidden = false; }
    if (actKey) { const i = box.querySelector(`[${actKey}]`); if (i) { i.focus({ preventScroll: true }); i.setSelectionRange(caret, caret); } }
    focusRestore(box, snap);
    if (!(stick || nearBottom)) box.scrollTop = top;
  }
  renderLive();
  if (stick || nearBottom) box.scrollTop = box.scrollHeight;
  if (chatFull()) box.querySelectorAll('.mf-proc[data-process-ref^="reply="]').forEach((x) => { if (!procStats.has(x.dataset.processRef)) procSeen.observe(x); });
  renderRail();
}

// 这一轮用过的工具：live 只推当前工具，网页自己记下切换过的，画成列表（前一个算做完）
const liveTools = {};   // 频道 → [{name, done}]
function trackLive() {
  for (const ch of Object.keys(liveTools)) if (!liveBusy(ch)) delete liveTools[ch];
  for (const key of openDetails) {
    if (!key.startsWith('live:')) continue;
    const ch = key.slice(5);
    if (!live[ch] && !camOfChannel(ch)) openDetails.delete(key);
  }
  for (const [ch, l] of Object.entries(live)) {
    if (l.waiting) continue;
    const list = liveTools[ch] || (liveTools[ch] = []);
    const last = list[list.length - 1];
    const t = toolName(l.tool);
    if (t && (!last || last.done || last.name !== t)) { if (last) last.done = true; list.push({ name: t, done: false }); }
    else if (!t && last && !last.done) last.done = true;
  }
}
function msgTsSec(m) {
  if (!m || m.ts == null) return 0;
  if (typeof m.ts === 'number') return m.ts > 1e12 ? m.ts / 1000 : m.ts;
  const t = Date.parse(String(m.ts));
  return Number.isFinite(t) ? t / 1000 : 0;
}
function liveGotText(l) {
  if (!l) return '';
  if (l.turn_trigger) return firstLine(l.turn_trigger, 80);
  const all = channelMessages(current);
  let cut = -1;
  for (let i = all.length - 1; i >= 0; i -= 1) {
    if (all[i].kind === 'handover') { cut = i; break; }
  }
  const slice = cut >= 0 ? all.slice(cut + 1) : all;
  const turnStart = Number(l.turn_start) || 0;
  const nowSec = Date.now() / 1000;
  for (let i = slice.length - 1; i >= 0; i -= 1) {
    const x = slice[i];
    if (x.sender !== 'executive') continue;
    const ts = msgTsSec(x);
    if (turnStart > 0) {
      if (ts >= turnStart - 15) return firstLine(x.text, 80);
      break;
    }
    if (cut >= 0 && (l.waiting || (ts > 0 && nowSec - ts <= 900))) {
      return firstLine(x.text, 80);
    }
    break;
  }
  return '';
}
function livePendingHtml(l) {
  const list = Array.isArray(l?.pending_inputs) ? l.pending_inputs.filter((x) => x && x.text) : [];
  if (!list.length) return '';
  const last = list[list.length - 1];
  const wait = Number(last.wait_sec) || 0;
  const countTag = list.length > 1 ? `（${list.length} 条）` : '';
  const waitTag = wait >= 20 ? ` · 已等 ${fmtDur(wait)}` : '';
  return `<div class="lv-pending">${icon('loader', 13, 'spin')}<div class="lv-pending-body"><b>待下步读入${countTag}：</b><span class="lv-pending-msg">${esc(firstLine(last.text, 80))}</span><span class="lv-pending-hint">约几秒内看到${waitTag}，若在跑长命令且急需中断可点 Esc</span></div></div>`;
}
function liveThinkingHtml(l) {
  const tp = String(l?.thinking_preview || '').trim();
  if (!tp) return '';
  if (!l.text) {
    return `<div class="lv-think"><span class="lv-think-tag">当前思路</span><span class="lv-think-body">${esc(tp)}</span></div>`;
  }
  return `<div class="lv-think sub"><span class="lv-think-tag">思路</span><span class="lv-think-body">${esc(tp)}</span></div>`;
}
// 这一轮 AI 读过的图（消息的 images 字段，或实时气泡的 images）：一排小缩略图，横向滑动，点开放大（复用 imgHtml 的 data-img）
function imagesOf(m) {
  const v = m?.images;
  if (Array.isArray(v)) return v;
  if (typeof v !== 'string' || !v) return [];
  try { const a = JSON.parse(v); return Array.isArray(a) ? a : []; } catch { return []; }
}
function imgStripHtml(list, cls = '') {
  const ps = (Array.isArray(list) ? list : []).filter((p) => typeof p === 'string' && p);
  if (!ps.length) return '';
  return `<div class="img-strip ${cls}" title="这一轮看过 ${ps.length} 张图（左右滑动，点开放大）">${ps.map((p) => imgHtml(p)).join('')}</div>`;
}
function liveHtml(l) {
  if (!l) return '';
  if (chatFull()) return liveFullHtml(l);
  const key = `live:${current}`;
  const m = { sender: isHubCh(current) ? current.split(':')[0] : l.role, film_id: l.film_id, camera_name: l.name, channel: current };
  const [name] = l.role === 'crew' ? [`「${l.name || ''}」`] : whoOf(m);
  const got = liveGotText(l);
  const hasServerTools = Array.isArray(l.tools) && l.tools.length > 0;
  const shown = hasServerTools
    ? l.tools.slice(-8).map((t) => ({ name: toolName(t.name), detail: t.detail || '', state: t.state || 'done' }))
    : (liveTools[current] || []).slice(-8).map((t) => ({ name: t.name, detail: '', state: t.done ? 'done' : 'doing' }));
  const totalTools = hasServerTools ? Math.max(l.tools_total || 0, shown.length) : (liveTools[current] || []).length;
  const lvIcon = (s) => s === 'doing' ? icon('loader', 14, 'spin') : (s === 'error' ? icon('x', 14) : icon('check', 14));
  const lvSt = (s) => s === 'doing' ? '进行中' : (s === 'error' ? '出错' : '已完成');
  // 气泡里只显示最新一条进度，完整的过程文字留在折叠区。
  const progress = l.waiting ? '等待接收' : l.progress_text
    || (l.tool ? '正在用 ' + toolName(l.tool.split(' · ', 1)[0]) : '正在处理');
  return `<div class="msg ${l.role} live" id="liveMsg">${avOf(m)}<div class="body">
    <div class="who"><b>${esc(name)}</b></div>
    <div class="bubble live-card">
      ${healthBanner(l)}
      <div class="lv-title"><span>${esc(progress)}</span><span class="dots" aria-hidden="true"><i></i><i></i><i></i></span></div>
      ${livePendingHtml(l)}
      ${!l.waiting || got || camOfChannel(current) ? `<details class="chat-fold live-process" data-dkey="${esc(key)}" ${l.camera_id ? `data-process-ref="camera=${l.camera_id}"` : ''} ${detailsOpen(key)}>
        <summary>${icon('chev-r', 14)}思考过程${totalTools ? `<span class="fold-count">${totalTools} 次工具调用</span>` : ''}</summary>
        ${got || !l.waiting ? `<div class="lv-process-head">${got ? `<span class="lv-got" title="${esc(got)}">收到：${esc(got)}</span>` : ''}${l.waiting ? '' : '<button class="term-link" type="button" data-screen>看终端</button>'}</div>` : ''}
        ${imgStripHtml(l.images, 'lv-imgs')}
        ${l.camera_id ? '<div class="process-content"></div>' : `${liveThinkingHtml(l)}
        ${l.text ? `<div class="lv-text">${md(l.text)}</div>` : ''}
        ${shown.length ? `<div class="lv-tools">${totalTools > shown.length ? `<div class="lv-more">前面还用过 ${totalTools - shown.length} 次工具</div>` : ''}${shown.map((t) =>
          `<div class="lv-tool ${t.state}">${lvIcon(t.state)}<b>${esc(t.name)}</b>${t.detail ? `<code>${esc(t.detail)}</code>` : ''}<span>${lvSt(t.state)}</span></div>`).join('')}</div>` : ''}`}
        <dl class="lv-metrics" hidden></dl>
      </details>` : ''}
    </div></div></div>`;
}
function healthBanner(l) {
  if (l.waiting) return '';
  const since = l.health_at ? `，从 ${new Date(l.health_at * 1000).toLocaleTimeString('zh-CN', { hour: '2-digit', minute: '2-digit' })} 开始` : '';
  if (l.health === 'apierr') return `<div class="lv-health bad">${icon('x', 14)}<div><b>${esc(l.health_note || 'API 报错')}</b>
    <span>网络或接口可能不稳定${since}。麻薯会自动重试（最多 3 次）。可展开「思考过程」看终端，或打断后再发「继续」。</span></div></div>`;
  if (l.health === 'stuck') return `<div class="lv-health bad">${icon('x', 14)}<div><b>${esc(l.health_note || '可能卡住了')}</b>
    <span>屏幕和对话记录都没有变化${since}。可展开「思考过程」看终端，或打断后再发「继续」。</span></div></div>`;
  if (l.stalled_min >= STALL_HINT_MIN) return `<div class="lv-health warn">${icon('loader', 14, 'spin')}<div><b>已经 ${l.stalled_min} 分钟没有新动静</b>
    <span>可能在跑长命令，也可能在等接口；到 15 分钟还没动静会标「可能卡住」并提醒你。</span></div></div>`;
  return '';
}
function renderLive() {
  renderComposer();
  const box = $('#messages');
  const cam = camOfChannel(current);
  const progress = live[current];
  const key = `live:${current}`;
  // 空闲时折叠留在消息末尾，接续这一会话的统计。
  const html = progress ? liveHtml(progress) : cam ?
    `<details class="chat-fold live-process idle-process" id="liveMsg" data-dkey="${esc(key)}" ${detailsOpen(key)}>
      <summary>${icon('chev-r', 14)}会话统计</summary><dl class="lv-metrics" hidden></dl>
    </details>` : '';
  const el = box.querySelector('#liveMsg');
  const changed = (el ? el._html : '') !== html;
  const nearBottom = changed && box.scrollHeight - box.scrollTop - box.clientHeight < 140;
  if (changed) {
    const focused = el?.querySelector('summary') === document.activeElement;
    const keepX = [...(el?.querySelectorAll('.img-strip') || [])].map((s) => s.scrollLeft);
    el?.remove();
    if (html) {
      if (progress) box.querySelector('.empty')?.remove();
      box.insertAdjacentHTML('beforeend', html);
      box.lastElementChild._html = html;
      box.lastElementChild.querySelectorAll('.img-strip').forEach((s, i) => { s.scrollLeft = keepX[i] || 0; });
      if (focused) box.lastElementChild.querySelector('summary')?.focus({ preventScroll: true });
    }
    renderDetail();
  }
  renderThinkingStats();
  if (nearBottom) box.scrollTop = box.scrollHeight;
}

// ---------- 展开时按页读取本轮公开过程 ----------
const processPages = new Map();
let processTimer = null;
async function loadChatProcess(fold, offset) {
  const ref = fold.dataset.processRef;
  const content = fold.querySelector('.process-content');
  const currentPage = processPages.get(ref);
  const liveTurn = ref.startsWith('camera=');
  const turnStart = liveTurn ? live[current]?.turn_start : null;
  if (offset == null) offset = currentPage && currentPage.turnStart === turnStart ? currentPage.offset : 0;

  // 1. 消息区重画时立即恢复这一页，随后按需刷新进行中或晚到的记录。
  if (currentPage?.turnStart === turnStart && currentPage.html && !content.innerHTML) content.innerHTML = currentPage.html;
  if (currentPage?.request && currentPage.offset === offset && currentPage.turnStart === turnStart) return;
  if (!liveTurn && currentPage?.offset === offset && currentPage.html && currentPage.done) return;
  const page = { offset, turnStart, request: true };
  processPages.set(ref, page);
  if (!content.innerHTML) content.textContent = '正在读取过程…';
  let html;
  try {
    const data = await api(`/api/chat-process?${ref}&offset=${offset}`, undefined, 10000);
    const stats = data.stats;
    page.status = data.status;
    if (!liveTurn) { procStats.set(ref, stats ? { sec: stats.duration, tools: stats.tools } : { none: !data.events.length }); procPaint(ref); }
    page.done = !data.retrying;
    page.next = data.next;
    const metrics = stats && !liveTurn ? [
      ['本轮耗时', fmtDur(stats.duration)], ['本轮输出', stats.turn_out > 0 ? `${fmtTok(stats.turn_out)} tokens` : ''],
      ['工具调用', String(stats.tools)],
    ].filter(([, value]) => value).map(([label, value]) => `<div><dt>${label}</dt><dd>${esc(value)}</dd></div>`).join('') : '';
    const hint = {
      pending: '正在等平台写完本轮记录。', waiting: '正在等平台写入本轮记录。',
      missing: '这条回复的过程记录不可用。', partial: '这里只显示平台目前可提供的记录。',
    }[data.status] || (stats && !stats.has_summary ? '本轮没有可展示的思考摘要。' : '');

    // 2. 渲染同一套事件与分页。保留文字换行，工具摘要由服务端过滤。
    const events = data.events.map((e) => {
      if (e.kind === 'tool') {
        const status = { doing: '进行中', done: '已完成', error: '出错', interrupted: '已中断' }[e.state];
        return `<li class="lv-tool ${esc(e.state)}">${icon(e.state === 'doing' ? 'loader' : e.state === 'done' ? 'check' : 'x', 14, e.state === 'doing' ? 'spin' : '')}<b>${esc(toolName(e.name))}</b>${e.detail ? `<code>${esc(e.detail)}</code>` : ''}<span>${esc(status || '')}${e.duration == null ? '' : ` · ${fmtDur(e.duration)}`}</span></li>`;
      }
      const label = e.kind === 'summary' ? '思考摘要' : '公开进展';
      return `<li class="process-text">${e.continued ? '' : `<b>${label}</b>`}<div>${esc(e.text)}</div></li>`;
    }).join('');
    const hasPages = offset > 0 || data.next != null;
    html = `${hint ? `<p class="process-hint">${hint}</p>` : ''}
      ${events ? `<ol class="process-events">${events}</ol>` : ''}${hasPages ? `<nav class="process-pages" aria-label="过程分页">
        <button class="btn small" data-process-page="prev" ${offset ? '' : 'disabled'}>上一页</button>
        <button class="btn small" data-process-page="next" ${data.next == null ? 'disabled' : ''}>下一页</button></nav>` : ''}
      ${metrics ? `<dl class="lv-metrics">${metrics}</dl>` : ''}`;
    if (data.next != null) page.size = data.next - offset;
    else page.size = currentPage?.size;
  } catch {
    html = '<p class="process-hint">读取过程失败。<button class="btn small" data-process-page="retry">重试</button></p>';
  }
  if (processPages.get(ref) !== page) return;
  page.html = html;
  page.request = false;
  const visible = $('#messages').querySelector(`[data-process-ref="${ref}"] .process-content`);
  if (visible && visible.innerHTML !== html) {
    const box = $('#messages'), stick = liveTurn && box.scrollHeight - box.scrollTop - box.clientHeight < 160;      // 正看着最下面时，过程变长就跟着往下
    visible.innerHTML = html;
    if (stick) box.scrollTop = box.scrollHeight;
  }
  if (liveTurn || !page.done && page.status) {
    if (processTimer == null) processTimer = setTimeout(() => {
      processTimer = null;
      if (document.hidden) return;
      $('#messages').querySelectorAll('details[data-process-ref][open]').forEach((item) => loadChatProcess(item));
    }, 2500);
  }
}
document.addEventListener('click', (ev) => {
  const button = ev.target.closest('[data-process-page]');
  if (!button) return;
  const fold = button.closest('[data-process-ref]');
  const page = processPages.get(fold.dataset.processRef);
  if (!page) return;
  const action = button.dataset.processPage;
  const offset = action === 'prev' ? Math.max(0, page.offset - page.size) : action === 'next' ? page.next : page.offset;
  loadChatProcess(fold, offset);
});

// ---------- 思考过程与会话诊断共用会话详情，展开后才取 ----------
let detailOn = load('mashu.detail', '0') === '1';
let detailData = null, detailFor = null, detailTimer = null, detailRequest = null;
document.addEventListener('visibilitychange', () => {
  if (document.hidden) return;
  pollDetail();
  $('#messages')?.querySelectorAll('details[data-process-ref][open]').forEach((fold) => loadChatProcess(fold));
});
async function pollDetail() {
  clearTimeout(detailTimer);
  const cam = camOfChannel(current);
  if (document.hidden || !cam?.alive || !$('#messages')?.querySelector('.live-process[open], .sess-detail[open]')) return;
  renderThinkingStats();
  if (detailRequest) return;
  const id = cam.id;
  detailRequest = api(`/api/session?camera=${id}`, undefined, 6000);
  try {
    const d = await detailRequest;
    if (camOfChannel(current)?.id === id) {
      detailData = d;
      detailFor = id;
      renderThinkingStats();
      renderDetail();
    }
  } catch { /* 保留已显示的统计，下轮再更新 */ }
  finally {
    detailRequest = null;
    detailTimer = setTimeout(pollDetail, camOfChannel(current)?.id !== id ? 0 : liveBusy(current) ? 2000 : 8000);
  }
}
function fmtTok(n) { n = +n || 0; return n >= 1e6 ? `${(n / 1e6).toFixed(1)}M` : n >= 1000 ? `${(n / 1000).toFixed(1)}k` : String(n); }
function fmtDur(sec) {
  sec = Math.max(0, Math.round(sec || 0));
  return sec < 60 ? `${sec}s` : sec < 3600 ? `${Math.floor(sec / 60)}m ${sec % 60}s` : `${Math.floor(sec / 3600)}h ${Math.floor(sec % 3600 / 60)}m`;
}
function renderThinkingStats() {
  const el = $('#liveMsg')?.querySelector('.lv-metrics');
  if (!el) return;
  const cam = camOfChannel(current);
  const d = cam?.id === detailFor ? detailData : null;
  const cw = d?.status?.context_window || {};
  const cost = d?.status?.cost || {};
  const l = live[current];
  const now = Date.now() / 1000;
  // 区分本轮输出和会话累计量。空闲时用结束时间，避免把闲置时间算进耗时。
  const active = l && !l.waiting;
  const turnStart = active ? l.turn_start : !l && !cam?.busy ? d?.turn_start : null;
  const end = active ? now : cam?.last_stop;
  const turnDuration = turnStart && end >= turnStart ? end - turnStart : null;
  const turnOut = turnDuration != null && d?.turn_start >= turnStart - 5 ? d.turn_out : null;
  const sessionDuration = cost.total_duration_ms != null ? cost.total_duration_ms / 1000 : cam?.started_at ?
    Math.max(cam.started_at, cam.last_active || 0, cam.last_stop || 0, active ? now : 0) - cam.started_at : null;
  const context = cw.used_percentage ?? (cam?.context_pct == null ? null : cam.context_pct * 100);
  const windowSize = cw.context_window_size || cam?.context_window_size;
  const ctx = [context == null ? '' : `${Math.round(context)}%`, windowSize ? `窗口 ${fmtTok(windowSize)}` : ''].filter(Boolean).join(' · ');
  const metrics = [
    [active ? '本轮耗时' : '上一轮耗时', turnDuration == null ? '' : fmtDur(turnDuration)],
    [active ? '本轮输出' : '上一轮输出', turnOut > 0 ? `${fmtTok(turnOut)} tokens` : ''],
    ['上下文', ctx],
    ['累计 token', cam?.tokens == null ? '' : fmtTok(cam.tokens), cam?.tokens?.toLocaleString('zh-CN')],
    ['会话耗时', sessionDuration == null ? '' : fmtDur(sessionDuration)],
    ['API 耗时', cost.total_api_duration_ms == null ? '' : fmtDur(cost.total_api_duration_ms / 1000)],
  ];
  const html = metrics.filter(([, value]) => value).map(([label, value, title]) =>
    `<div><dt>${label}</dt><dd${title ? ` title="${esc(title)}"` : ''}>${esc(value)}</dd></div>`).join('');
  if (el._html !== html) { el.innerHTML = html; el._html = html; }
  el.hidden = !html;
}
function resetIn(ts) { if (!ts) return ''; const s = ts - Date.now() / 1000; return s > 0 ? `${fmtDur(s).replace(/ \d+s$/, '')}后重置` : ''; }
function detailHtml(d) {
  const st = d.status || {}, now = Date.now() / 1000;
  const m = st.model || {}, ws = st.workspace || {}, cost = st.cost || {};
  const L = d.limits || st.rate_limits || {};
  const cwd = (ws.current_dir || st.cwd || '').replace(/^\/Users\/[^/]+/, '~');
  const chip = (k, v, t = '') => v === '' || v == null ? '' : `<span class="sd-chip" ${t ? `title="${esc(t)}"` : ''}><i>${esc(k)}</i>${esc(v)}</span>`;
  const lim = (k, x) => x && x.used_percentage != null ? chip(k, `${Math.round(x.used_percentage)}%`, resetIn(x.resets_at)) : '';
  const gmWin = d.provider === 'gemini' && geminiQuotaReal(L) ? geminiPrimaryWindows(L) : null;
  const limChips = d.provider === 'gemini'
    ? [geminiQuotaReal(L)
        ? chip('额度',
            (gmWin && (gmWin.h5 || gmWin.wk))
              ? [gmWin.h5 ? `5 小时剩 ${Math.round(gmWin.h5.remaining * 100)}%` : '', gmWin.wk ? `周剩 ${Math.round(gmWin.wk.remaining * 100)}%` : ''].filter(Boolean).join(' · ')
              : `剩 ${Math.round(L.remaining * 100)}%`,
            geminiQuotaTip(L, L.error) || [L.low_model ? `最低 ${L.low_model}` : '', L.reset ? resetText(L.reset) : ''].filter(Boolean).join(' · '))
        : L.source === 'api_placeholder' ? chip('额度', '额度未知', '麻薯不再查 Gemini 额度，没有上次记下的数据') : '']
    : (d.provider === 'opencode'
      ? [L.today != null ? chip('今日花费', `$${(+L.today).toFixed(2)}`, L.week != null ? `本周 $${(+L.week).toFixed(2)}` : '') : '',
        L.week != null ? chip('本周花费', `$${(+L.week).toFixed(2)}`) : '']
      : L.billing === 'usage' ? [chip('额度', '按量')] : [lim('5h', L.five_hour), lim('7d', L.seven_day)]);
  const stat = [
    chip('模型', m.display_name || m.id || ''), chip('思考', (st.effort || {}).level || ''), d.code_mode ? chip('Code Mode', '开') : '',
    chip('目录', cwd, ws.project_dir || ''),
    cost.total_cost_usd != null ? chip('花费', `$${(+cost.total_cost_usd).toFixed(2)}`) : '',
    cost.total_lines_added != null ? chip('改动', `+${cost.total_lines_added} / -${cost.total_lines_removed || 0} 行`) : '',
    ...limChips,
    chip('输出风格', (st.output_style || {}).name && st.output_style.name !== 'default' ? st.output_style.name : ''),
    chip('版本', st.version || ''),
  ].join('');
  const stIcon = (s) => s === 'doing' || s === 'running' ? icon('loader', 13, 'spin') : s === 'error' || s === 'failed' || s === 'killed' ? icon('x', 13) : icon('check', 13);
  const tools = (d.tools || []).slice(-10);      // 只显示最近 10 次
  const toolsHtml = tools.length ? `<div class="sd-sec"><div class="sd-h">工具 · 这一轮 ${d.tools_total} 次${d.tools_total > tools.length ? `（显示最近 ${tools.length}）` : ''}</div>
    ${tools.map((t) => `<div class="sd-row ${t.state}">${stIcon(t.state)}<b>${esc(toolName(t.name))}</b><code>${esc(t.detail || '')}</code><span class="sd-t">${t.start ? fmtDur((t.end || now) - t.start) : ''}</span></div>`).join('')}</div>` : '';
  const ag = d.agents || [];
  const agHtml = ag.length ? `<div class="sd-sec"><div class="sd-h">子代理 · ${ag.filter((a) => a.state === 'running').length} 个在跑</div>
    ${ag.map((a) => `<div class="sd-agent ${a.state === 'running' ? 'doing' : a.state}">${stIcon(a.state === 'running' ? 'running' : a.state)}
      <b>${esc(a.type || a.tool)}</b><span class="sd-desc">${esc(a.desc || '')}</span>
      <span class="sd-t">${a.start ? fmtDur((a.end || now) - a.start) : ''}${a.tokens ? ` · ${fmtTok(a.tokens)} tokens` : ''}${a.bg ? ' · 后台' : ''}</span>
      ${a.state === 'running' && a.tool ? `<div class="sd-sub">↳ ${esc(a.tool)}</div>` : ''}</div>`).join('')}</div>` : '';
  const sh = d.shells || [];
  const shHtml = sh.length ? `<div class="sd-sec"><div class="sd-h">后台命令</div>
    ${sh.map((a) => `<div class="sd-row ${a.state === 'running' ? 'doing' : a.state}">${stIcon(a.state === 'running' ? 'running' : a.state)}<b>${esc(a.tool)}</b><code>${esc(a.desc || '')}</code><span class="sd-t">${a.start ? fmtDur((a.end || now) - a.start) : ''}</span></div>`).join('')}</div>` : '';
  const td = d.todos || [];
  const tdHtml = td.length ? `<div class="sd-sec"><div class="sd-h">待办</div>
    ${td.map((x) => `<div class="sd-todo ${esc(x.state)}">${x.state === 'completed' ? '☑' : x.state === 'in_progress' ? '◐' : '☐'} ${esc(x.text)}</div>`).join('')}</div>` : '';
  const th = d.thinking ? `<details class="sd-sec sd-think"><summary class="sd-h">思考片段</summary><div class="sd-think-t">${esc(d.thinking)}</div></details>` : '';
  const key = `diagnostics:${current}`;
  return `<details class="sess-detail chat-fold" id="sessDetail" data-dkey="${esc(key)}" ${detailsOpen(key)}>
    <summary>${icon('chev-r', 14)}会话诊断</summary>
    <div class="sd-content"><div class="sd-stat">${stat || '<span class="sd-chip">暂无诊断数据</span>'}</div>${agHtml}${shHtml}${tdHtml}${toolsHtml}${th}</div></details>`;
}
function renderDetail() {
  const box = $('#messages');
  if (!box) return;
  let el = box.querySelector('#sessDetail');
  const cam = camOfChannel(current);
  const html = detailOn && cam?.alive ? detailHtml(cam.id === detailFor && detailData ? detailData : {}) : '';
  if (!html) { el?.remove(); return; }
  const open = el?.querySelector('details')?.open;
  if (!el || el._html !== html) {
    el?.remove();
    box.insertAdjacentHTML('beforeend', html);
    el = box.lastElementChild; el._html = html;
    if (open) el.querySelector('details')?.setAttribute('open', '');
  } else if (el !== box.lastElementChild) box.appendChild(el);
}


// ---------- 右侧：麻薯需要你 + 主脑/子脑的收件 · 发件 ----------
// 需要你的事分三类：要你审批/确认（闸门、进入下一阶段）、要你帮忙（登录、密钥、付款、线下……）、在问你（其余请示）。
const HELP_RX = /登录|登陆|账号|帐号|密钥|密码|令牌|token|api[ _-]?key|付款|支付|充值|购买|订阅|线下|手动|扫码|验证码|二维码|实名|签字|login|password|payment/i;
function needCat(r) {
  if (r.gate || r.kind === 'confirm') return 'approve';
  if (parsed(r.meta, {}).human) return 'help';
  return HELP_RX.test(`${r.summary || ''}\n${r.text || ''}`) ? 'help' : 'ask';
}
const NEED_CATS = [
  ['approve', '要你审批 / 确认', 'pen'],
  ['help', '要你帮忙', 'hand'],
  ['ask', '在问你', 'ask'],
];
function parsed(v, d) { if (typeof v !== 'string') return v || d; try { return JSON.parse(v) || d; } catch { return d; } }
function needRow(r, showWhere) {
  const opts = parsed(r.options, []);
  const m = parsed(r.meta, {});
  const go = `data-go="${esc(reportCh(r))}" data-focus="card-${r.id}"`;
  let acts = '';
  if (m.terminal_prompt) {
    // #36 安全复核第五轮：终端确认卡在列表里不给选项按钮，必须点进卡片看到完整命令再选
  } else if ((r.gate || r.kind === 'confirm') && opts.length >= 2 && r.gate !== 'irreversible') {
    acts = `<button class="btn small primary" data-answer="${r.id}" data-text="${esc(opts[0])}">${icon('check', 13)}${esc(opts[0])}</button>`;
  } else if (!r.gate && r.kind !== 'confirm' && opts.length && opts.length <= 4) {
    acts = opts.map((o) => `<button class="btn small ${m.recommend === o ? 'rec' : ''}" data-answer="${r.id}" data-text="${esc(o)}">${m.recommend === o ? icon('star', 12) : ''}${esc(o)}</button>`).join('');
  }
  const mtType = r.msg_type || (r.gate || r.kind === 'confirm' ? 'approve' : 'ask');
  const mtChip = `<span class="tag mt-${esc(mtType)}">${esc(r.msg_type_label || MSG_TYPE[mtType] || mtType)}</span>`;
  const chip = r.gate ? `<span class="tag k-gate">${esc(GATE[r.gate] || r.gate)}</span>` : (r.kind === 'confirm' ? '<span class="tag k-confirm">进下一阶段</span>' : '');
  const staleChip = r.stale_reason ? `<span class="tag k-stale" title="${esc(r.stale_reason)}">已过时</span>` : '';
  const qn = (m.questions || []).length;             // 多问题请示：左栏只说有几题，作答在卡片里点（#37）
  return `<div class="need-item${r.stale_reason ? ' is-stale' : ''}${renderPanel.seen && !renderPanel.seen.has(r.id) ? ' enter' : ''}">
    <div class="need-main" ${go}><div class="need-subj">${staleChip}${mtChip}${chip}${esc(r.summary || r.text)}</div>
      <div class="need-o">#${r.id}${showWhere ? ` · ${esc(r.origin || '')}` : ''}${qn ? ` · ${qn} 个问题` : ''} · ${esc(waited(r))}${r.stale_reason ? ` · ${esc(r.stale_reason)}` : ''}</div></div>
    <div class="need-acts">${acts}<button class="btn small" ${go}>${r.gate === 'irreversible' ? '去审批' : (acts || qn ? '详情' : '去回复')}${icon('arrow-ur', 12)}</button></div></div>`;
}
function needsHtml(list, showWhere) {
  if (!list.length) return `<h3>麻薯需要你</h3><div class="need-all-clear">${icon('check-c', 16)}没有等你的事，麻薯在自己推进</div>`;
  const fresh = list.filter((r) => !r.stale_reason && !r.superseded_by && r.status !== 'superseded');
  const stale = list.filter((r) => r.stale_reason || r.superseded_by || r.status === 'superseded');
  const groups = {};
  for (const r of fresh) (groups[needCat(r)] = groups[needCat(r)] || []).push(r);
  const counts = NEED_CATS.filter(([k]) => groups[k]).map(([k, t]) => `<span class="need-count c-${k}">${t} <b>${groups[k].length}</b></span>`).join('');
  const staleBox = stale.length ? `<details class="need-stale-fold" data-dkey="need-stale" ${detailsOpen('need-stale')}><summary>已过时 / 被取代 ${stale.length} 件（默认折叠）</summary>${stale.map((r) => needRow(r, showWhere)).join('')}</details>` : '';
  if (!fresh.length) return `<h3>麻薯需要你</h3><div class="need-all-clear">${icon('check-c', 16)}没有活跃待处理事项</div>${staleBox}`;
  return `<h3>麻薯需要你 <span class="h3-sub">${fresh.length} 件</span></h3><div class="need-counts">${counts}</div>
    ${NEED_CATS.filter(([k]) => groups[k]).map(([k, t, ic]) => `<div class="need-group c-${k}"><div class="need-h">${icon(ic, 13)}${t}</div>
      ${groups[k].map((r) => needRow(r, showWhere)).join('')}</div>`).join('')}
    ${fresh.length > 1 ? `<button class="btn small" data-next="0">逐件处理${icon('arrow-d', 13)}</button>` : ''}${staleBox}`;
}

// 主脑 / 子脑本次会话的往来（右侧小列表）：只列当前会话开机以来收到、发出的，按时间倒序，不看历史（历史去「邮箱」）
const panelMail = { box: null, data: null, at: 0, busy: false };
async function loadPanelMail(box) {
  if (panelMail.busy) return;
  panelMail.busy = true;
  try {
    const d = await api(`/api/mail?box=${encodeURIComponent(box)}`);
    for (const r of d.reports || []) reports[r.id] = r;
    Object.assign(panelMail, { box, data: d, at: Date.now() });
  } catch (e) { console.error(e); panelMail.at = Date.now(); }
  panelMail.busy = false;
  renderPanel();
}
function panelMailRow(x) {
  const r = x.report_id ? reports[x.report_id] : null;
  let st = '';
  if (x.pending) st = '<span class="pm-st pend"><i class="pdot"></i>待处理</span>';
  else if (r && r.status === 'open') st = r.holder === 'digest' ? '<span class="pm-st">进简报</span>' : `<span class="pm-st open">在${esc(holderName(r))}手上</span>`;
  else if (r && r.status !== 'open') st = '<span class="pm-st">已结</span>';
  const who = x.dir === 'in' ? `← ${x.frm === '调度器' ? '系统' : x.frm}` : `→ ${x.to}`;
  return `<div class="pm-row ${x.pending ? 'pending' : ''}" data-pmail="${esc(x.key)}" data-pdir="${x.dir}" data-prid="${x.report_id || ''}" data-pfilm="${esc(x.film_id || '')}" data-pseq="${esc(x.seq_key || '')}" data-pchan="${esc(x.channel || '')}" title="${esc(x.subject)}${x.where ? ' · ' + esc(x.where) : ''}">
    <div class="pm-l1"><span class="pm-dir ${x.dir}">${x.dir === 'in' ? '收' : '发'}</span><span class="tag">${esc(x.kind_label)}</span>
      <span class="pm-meta">${esc(who)}</span>${st}<span class="time">${timeText(x.ts).slice(6)}</span></div>
    <div class="pm-subj">${esc(x.subject)}</div></div>`;
}
function brainMailHtml(box, cam) {
  const who = box === 'assistant' ? '主脑' : '子脑';
  const since = cam && cam.alive ? cam.started_at || 0 : 0;
  if (!since) return `<h3>${who}本次会话往来</h3><div class="kv"><span class="k">${who}没在运行</span></div>`;
  const fresh = panelMail.box === box && Date.now() - panelMail.at < 3000;
  if (!fresh && !panelMail.busy) setTimeout(() => loadPanelMail(box), 0);
  const d = panelMail.box === box ? panelMail.data : null;
  if (!d) return `<h3>${who}本次会话往来</h3><div class="kv"><span class="k">加载中…</span></div>`;
  const cur = (x) => x.ts && new Date(x.ts).getTime() / 1000 >= since - 5;
  const list = [...d.inbox.filter(cur).map((x) => ({ ...x, dir: 'in' })), ...d.outbox.filter(cur).map((x) => ({ ...x, dir: 'out' }))]
    .sort((x, y) => (y.ts || '').localeCompare(x.ts || ''));
  const nIn = list.filter((x) => x.dir === 'in').length;
  return `<h3>${who}本次会话往来 <span class="h3-sub">收 ${nIn} · 发 ${list.length - nIn} · ${new Date(since * 1000).toTimeString().slice(0, 5)} 起</span></h3>
    <div class="pm-list">${list.map(panelMailRow).join('') || '<div class="kv"><span class="k">这次会话还没有收发</span></div>'}</div>`;
}

// ---------- 右侧面板（#25 已移除旧右侧信息侧边栏，改由可拖拽分屏停靠栏替代） ----------
function renderPanel() {
  renderPanel.seen = new Set((state.inbox || []).map((r) => r.id));
}
function panelInto(p) {
  if (current === MAIN) {
    const live = state.films.reduce((n, f) => n + f.sequences.filter((s) => s.crew?.alive).length, 0);
    p.innerHTML = `${needsHtml(state.inbox || [], true)}${brainMailHtml('assistant', state.assistant)}
      <h3>麻薯的记忆</h3><div class="chips">
        ${['index.md', '用户.md', '方针.md', '在办.md', '复盘.md', '守则.md'].map((x) => `<button class="chip link" data-open-lib="memory" data-path="${x}">${icon('brain', 12)}${x === 'index.md' ? '索引' : x.replace('.md', '')}</button>`).join('')}</div>
      <h3>决策记录</h3><div class="kv">主脑和子脑先斩后奏的决定：<b>${state.decisions_pending || 0}</b> 条待追认
      <div style="margin-top:6px"><button class="btn" data-view-go="decisions">去看看</button></div></div>
      <h3>定时任务</h3><div class="kv">到点给主脑 / 子脑 / 执行者发一段话，可以先跑一条检查命令，没新情况就不唤醒。
      <div style="margin-top:6px"><button class="btn" data-view-go="schedules">${icon('clock', 12)}管理定时任务</button></div></div>
      <h3>简报</h3><div class="kv">每天 9:00、18:00 麻薯会发简报；阶段完成这类例行通报都汇进去，不单独打扰您。
        <div style="margin-top:6px"><button class="btn" data-cam="digest-now">现在就要一份</button></div></div>
      <h3>今天</h3>
      <div class="kv"><span class="k">项目</span><div class="v">${state.films.length} 个项目，${state.films.reduce((n, f) => n + f.sequences.length, 0)} 个功能</div></div>
      <div class="kv"><span class="k">在跑执行者</span><div class="v">${live} 个执行者在运行（不限并发）</div></div>`;
    return;
  }
  const [f, s] = seqOf(current);
  if (!f) { p.innerHTML = ''; return; }
  if (!s) {
    const b = f.budget || {};
    const fk = `film:${f.id}`;
    const pb = botOfCh(f, current), pMulti = botsOf(f).length > 1;
    p.innerHTML = `${needsHtml(pMulti ? inboxOfBot(f, pb) : inboxOf(f.id), false)}${brainMailHtml(`producer:${pb.channel}`, pb.producer)}
      ${pMulti ? `<h3>bot：${esc(pb.name)}${pb.is_default ? '（默认）' : ''}</h3><div class="kv"><span class="k">负责范围</span><div class="v">${esc([...(pb.scope_dirs || []), pb.scope_text].filter(Boolean).join('；') || '还没写')}</div></div>
      <div class="kv"><span class="k">用途</span><div class="v">${esc(pb.purpose || '还没写')}</div></div>
      <div class="kv"><span class="k">地址</span><div class="v path">bot:${esc(pb.id)}</div></div>` : ''}
      <h3>资料库</h3><div class="chips">
        <button class="chip link" data-open-lib="${esc(fk)}" data-path="README.md">${icon('book', 12)}项目说明</button>
        <button class="chip link" data-open-lib="${esc(fk)}" data-path="playbook.json">${icon('refresh', 12)}工作流 v${esc(f.playbook.version)}</button>
        <button class="chip link" data-open-lib="${esc(fk)}" data-path="rules.md">${icon('ruler', 12)}项目规则</button>
        <button class="chip link" data-open-lib="${esc(fk)}" data-path="producer-notes.md">${icon('notebook', 12)}项目笔记</button>
        <button class="chip link" data-open-lib="${esc(fk)}" data-path="check.sh">${icon('flask', 12)}检查脚本</button>
        <button class="chip link" data-open-lib="${esc(fk)}" data-path="hotspots.txt">${icon('flame', 12)}热点文件</button></div>
      <div class="kv"><span class="k">工作流</span><div class="v">${esc(f.playbook.name)}：${esc((f.playbook.stages || []).join(' → '))}</div></div>
      ${f.check_configured ? '' : `<div class="kv warn-box">${icon('alert', 13)}还没配置自动检查脚本，完成阶段时没有机器把关。<button class="chip link" data-open-lib="film:${esc(f.id)}" data-path="check.sh">看 check.sh</button></div>`}
      ${(f.trust || []).length ? `<div class="kv"><span class="k">放权</span>${f.trust.map((t) => `<div>${esc(t.category.split(':')[1] || t.category)}：${t.delegated ? '已交给麻薯' : `连续原样批准 ${t.streak} 次`}</div>`).join('')}</div>` : ''}
      <h3>项目</h3>
      <div class="kv"><span class="k">工程文件夹</span><div class="v path">${esc(f.path)}</div></div>
      <div class="kv"><span class="k">${pMulti ? esc(pb.name) : '子脑'}</span><div class="v">${camText(pb.producer, '休息中')}${pb.producer ? ` · 上下文 ${pct(pb.producer.context_pct)}` : ''}</div></div>
      <div class="kv"><span class="k">今日 token</span><div class="v">${num(b.today_tokens)}${b.today_cost != null ? ` · $${b.today_cost.toFixed(2)}` : ''}</div></div>
      <div class="kv"><span class="k">并发限制</span><div class="v">不限（项目和各 CLI 账号均不设并行上限）</div></div>
      <h3>功能</h3>${(acctsOf(f) ? acctGroups(f, f.sequences) : [[null, f.sequences]]).map(([a, list]) => (a ? `<div class="acct-sub">${acctDot(f, a.id)}${esc(a.name)}<b>${list.length}</b></div>` : '')
        + list.map((x) => `<div class="inbox-item" data-go="${esc(f.id)}/${esc(x.key)}">
        <div class="o">#${esc(x.num)} · ${esc(statusName(x))}</div>${strip(x.stages)} ${esc(x.title)}</div>`).join('')).join('') || '<div class="kv"><span class="k">还没有</span></div>'}
      <div style="margin-top:10px"><button class="btn primary" data-pitch="${esc(f.id)}">＋ 新功能</button></div>`;
    return;
  }
  const h = s.handoff || {};
  const c = s.crew || s.last;
  const ctx = c?.context_pct;
  const ENTRY = { producer: '子脑批', assistant: '主脑批', executive: '麻薯批' };
  const stages = (s.stages || []).map((st, i) => {
    const d = (s.stage_defs || [])[i] || {};
    return `<div class="kv" style="margin:3px 0"><span class="dot ${({ 进行中: 'shooting', 待确认: 'sign', 已完成: 'on' })[st] || ''}"></span>${i + 1}. ${esc(stageName(i + 1, s.stage_defs))}
      <span class="k">· ${esc(roleName(d.role))} · ${esc(st || '未开始')}</span>${d.entry ? ` <span class="tag">${ENTRY[d.entry]}</span>` : ''}${s.stage && s.stage.id === i + 1 ? behaviorLinks(d.behavior, f.id) : ''}</div>`;
  }).join('');
  const kv = (k, v) => (v ? `<div class="kv"><span class="k">${k}</span><div class="v">${md(v)}</div></div>` : '');
  p.innerHTML = `<h3>功能状态 <span class="h3-sub">${esc((s.playbook || {}).name || '')} v${esc((s.playbook || {}).version || '')}</span></h3>${stages}
    ${s.blocker ? kv(s.status === 'wait' || s.blocker_kind === 'wait' ? `${icon('clock', 12)}等待` : `${icon('ban', 12)}阻塞`, s.blocker) : ''}
    ${kv('开工备注', s.kickoff_note)}${kv('做到', h.progress)}${kv('下一步', h.next)}${kv('待确认', h.confirm)}${kv('事实', h.context)}${kv('注意', h.risk)}
    ${s.reports.length ? `<h3>未结上报单</h3>${s.reports.map((r) => `<div class="inbox-item" data-go="${esc(current)}" data-focus="raised-${r.id}"><div class="o">#${r.id} · ${esc(KIND[r.kind] || r.kind)} · 在${LEVEL[r.holder]}手上</div>${esc(r.summary)}</div>`).join('')}` : ''}
    <h3>执行者</h3>
    ${c ? `<div class="kv">${esc(roleName(c.crew_role))}「${esc(c.name)}」· ${s.crew ? camText(c) : '已结束'}</div>
      <div class="kv"><span class="k">上下文 ${pct(ctx)}</span><div class="meter"><i class="${ctx > 0.75 ? 'bad' : ctx > 0.6 ? 'warn' : ''}" style="width:${Math.min(100, (ctx || 0) * 100)}%"></i></div></div>
      <div class="kv"><span class="k">token</span><div class="v">${num(c.tokens)}</div></div>` : '<div class="kv"><span class="k">还没有执行者</span></div>'}
    <h3>验收标准 <span class="h3-sub">${(s.ac || []).filter((i) => i.passes).length}/${(s.ac || []).length}</span></h3>
    ${(s.ac || []).map((i) => `<div class="ac-row ${i.passes ? 'ok' : 'no'}" title="${esc(i.evidence || '')}">${icon(i.passes ? 'check' : 'x', 12)}<b>${esc(i.id)}</b> ${esc(i.text)}</div>`).join('') || '<div class="kv"><span class="k">方案阶段写</span></div>'}
    <h3>改动范围</h3><div class="kv">${(s.claims || []).map((g) => `<code>${esc(g)}</code>`).join(' ') || '<span class="k">还没声明</span>'}
      ${(s.claims_extra || []).length ? `<div class="k" style="margin-top:4px">范围外写过：${s.claims_extra.map((g) => `<code>${esc(g)}</code>`).join(' ')}</div>` : ''}</div>
    ${(s.commits || []).length ? `<div class="kv"><span class="k">提交</span><div class="v">${s.commits.map((x) => `<code>${esc(x)}</code>`).join(' ')}</div></div>` : ''}
    ${(s.checks || []).map((ck) => `<div class="kv"><span class="k">阶段 ${ck.stage} 自动检查</span> ${ck.unconfigured ? '<span class="ck">未配置</span>' : (ck.ok ? `<span class="ck ok">${icon('check-c', 13)}通过</span>` : `<span class="ck bad">${icon('x-c', 13)}失败</span>${ck.waived_by ? ` <span class="k">（${esc(ck.waived_by)}放行：${esc(ck.waived_reason || '')}）</span>` : ''}`)}</div>`).join('')}
    ${s.check_review && s.check_review.status === 'pending' ? `<div class="kv"><span class="ck bad">⚠ 自动检查失败，待子脑复核</span></div>` : ''}
    ${s.check_review && s.check_review.status === 'approved' ? `<div class="kv"><span class="k">检查放行</span><div class="v">${esc(s.check_review.by || '子脑')}：${esc(s.check_review.reason || '')}</div></div>` : ''}
    <h3>资料</h3>${docsHtml(current)}
    <h3>改动</h3><div class="kv"><button class="btn" data-diff="${esc(current)}">${icon('doc', 12)}查看改动 · 按行批注</button>${((diffNotes[current] || []).filter((x) => !x.sent).length) ? ` <span class="k">${(diffNotes[current] || []).filter((x) => !x.sent).length} 条批注还没发</span>` : ''}</div>
    <h3>工作目录</h3><div class="kv"><span class="k">${s.worktree ? `独立 worktree · 分支 ${esc(s.worktree.branch)}${s.worktree.landed_at ? ' · 已合回' : ''}` : '与本项目其他功能共用'}</span><div class="v path">${esc(s.set_dir)}</div></div>
    <div class="kv"><span class="k">排队优先级 ${s.priority}</span><div><button class="btn" data-prio="${esc(current)}" data-v="${s.priority + 1}">提前</button>
      <button class="btn" data-prio="${esc(current)}" data-v="${s.priority - 1}">靠后</button></div></div>
    ${s.summary ? `<h3>需求</h3><div class="kv">${md(s.summary)}</div>` : ''}`;
}

function docsHtml(ref) {
  if (!(ref in docsCache)) {
    docsCache[ref] = null;
    api(`/api/docs?ref=${encodeURIComponent(ref)}`).then((d) => { docsCache[ref] = d.docs; if (current === ref) renderPanel(); })
      .catch(() => { docsCache[ref] = []; });
    return '<div class="kv"><span class="k">加载中…</span></div>';
  }
  const list = docsCache[ref];
  if (!list) return '<div class="kv"><span class="k">加载中…</span></div>';
  if (!list.length) return '<div class="kv"><span class="k">还没有文档（方案阶段写好后会出现在这里）</span></div>';
  return `<div class="chips">${list.map((d) => `<button class="chip link" data-doc="${esc(ref)}" data-path="${esc(d.path)}">${icon('doc', 12)}${esc(d.label)}</button>`).join('')}</div>`;
}

// ---------- 看板 ----------
function renderBoard() {
  const el = $('#view-board');
  const lanes = [];
  for (const f of state.films) {
    const groups = {};
    for (const s of f.sequences) {
      const k = (s.stage_defs || []).map((d) => d.name).join('|');
      (groups[k] = groups[k] || { defs: s.stage_defs, pb: s.playbook, seqs: [] }).seqs.push(s);
    }
    if (!f.sequences.length) groups._ = { defs: [{ name: '直接做', plain: '' }], pb: null, seqs: [] };
    for (const g of Object.values(groups)) {
      const n = g.defs.length;
      const head = (n <= 1 ? '<div class="col-h">进行中<small>直接做，不分阶段</small></div>'
        : g.defs.map((d, i) => `<div class="col-h">${i + 1}. ${esc(stageName(i + 1, g.defs))}<small>${esc(d.plain || '')}${d.role ? ' · ' + esc(roleName(d.role)) : ''}</small></div>`).join(''))
        + `<div class="col-h">${icon('check-c', 14)}已完成<small></small></div>`;
      const cells = [...Array(n + 1).keys()].map((c) => {
        const items = g.seqs.filter((s) => (s.stage ? s.stage.id === c + 1 : c === n));
        return `<div class="cell">${items.map((s) => `<div class="bcard" data-go="${esc(f.id)}/${esc(s.key)}">
          <div class="bt">${esc(s.num)} · ${esc(s.title)}</div>
          <div class="bs"><span class="dot ${s.status}"></span>${esc(statusName(s))}${s.crew ? ` · ${esc(s.crew.name)}` : ''}${s.reports.length ? ` · ${icon('inbox', 12)}` : ''}</div></div>`).join('')}</div>`;
      }).join('');
      lanes.push(`<div class="lane"><div class="lane-h">${sdot(brainState(f))}${esc(f.title)}${n > 1 ? `<span class="tag gold">工作流 ${esc((g.pb || {}).name || '')} v${esc((g.pb || {}).version || '')}</span>` : ''}</div>
        <div class="board" style="grid-template-columns:repeat(${n + 1}, minmax(130px, 1fr))">${head}${cells}</div></div>`);
    }
  }
  el.innerHTML = `<h2>看板</h2><p class="hint">每条泳道是一个项目的功能。默认直接做，只分进行中 / 已完成；按专门工作流分阶段的功能，列是工作流的各阶段。点卡片进入功能对话。</p>
    <div style="overflow-x:auto">${lanes.join('') || '<div class="empty">还没有项目</div>'}</div>`;
}

// ---------- 项目页「工作流」视图（#7）：每个工作流一个标签，阶段流水线看板 + 工作流自己配置的专属字段 ----------
let projMode = loadJSON('mashu.projmode', {});     // 项目 id → 'wf'（工作流）/ 缺省（对话）
let wfTab = loadJSON('mashu.wftab', {});           // 项目 id → 选中的工作流 id
const wfArch = new Set();                          // 展开了「已归档」的工作流
const dash = {};                                   // 项目 id → { data, at, sig, busy }
function isFilmCh(ch) { return ch !== MAIN && !ch.includes('/') && !!filmOf(ch); }      // 含 <项目>@<bot>
function wfOn() { return isViewVisible('chat') && isFilmCh(current) && projMode[filmOf(current).id] === 'wf'; }
function setProjMode(fid, mode) {
  if (mode === 'wf') projMode[fid] = 'wf'; else delete projMode[fid];
  save('mashu.projmode', projMode);
  renderHead(); applyProjMode(true);
}
function dashSig(f) { return f.sequences.map((s) => `${s.key}:${s.status}:${s.stage ? s.stage.id : '-'}:${s.updated}`).join('|'); }
async function loadDash(fid, force) {
  const f = filmOf(fid); const d = dash[fid] || (dash[fid] = {});
  if (!f || d.busy) return;
  const sig = dashSig(f);
  if (!force && d.data && d.sig === sig && Date.now() - d.at < 60000) return;
  if (!force && d.data && Date.now() - d.at < 3000) return;
  d.busy = true;
  try { d.data = await api(`/api/dashboard?film=${encodeURIComponent(fid)}${force ? '&fresh=1' : ''}`); d.sig = sig; d.at = Date.now(); d.err = ''; }
  catch (e) { d.err = e.message || String(e); d.at = Date.now(); }
  finally { d.busy = false; }
  if (wfOn() && filmOf(current).id === fid) renderDash();
}
function applyProjMode(force) {
  const on = wfOn();
  $('#view-chat').classList.toggle('wf-mode', on);
  $('#wfDash').hidden = !on;
  if (!on) return;
  renderDash();
  loadDash(filmOf(current).id, force);
}
function ago(ts) {
  if (!ts) return '';
  const m = Math.max(0, (Date.now() / 1000 - ts) / 60);
  return m < 60 ? `${Math.max(1, Math.round(m))} 分钟` : m < 60 * 24 ? `${Math.round(m / 60)} 小时` : `${Math.round(m / 1440)} 天`;
}
function dayText(ts) { const d = new Date(ts * 1000); return `${d.getMonth() + 1}-${String(d.getDate()).padStart(2, '0')}`; }
function weekStart() { const d = new Date(); d.setHours(0, 0, 0, 0); d.setDate(d.getDate() - ((d.getDay() + 6) % 7)); return d.getTime() / 1000; }
function wfField(x) {
  const v = x.value;
  if (x.type === 'image' || v == null || v === '' || (Array.isArray(v) && !v.length)) return '';
  const lab = `<span class="wf-l">${esc(x.label)}</span>`;
  if (x.type === 'count') {
    const tot = Number(x.total) || 0;
    const bar = tot ? `<i class="wf-bar"><b style="width:${Math.min(100, Math.round(v / tot * 100))}%"></b></i>` : '';
    return `<div class="wf-f">${lab}<span class="wf-v num">${esc(v)}${tot ? `<small>/${esc(tot)}</small>` : ''}${x.unit ? ` <small>${esc(x.unit)}</small>` : ''}</span>${bar}</div>`;
  }
  if (x.type === 'link') {
    const href = x.href || (x.file ? blobUrl(x.file) : '');
    if (!href) return '';
    const name = x.href ? x.value.replace(/^https?:\/\/(www\.)?/, '') : baseName(x.value);
    return `<div class="wf-f">${lab}<a class="wf-link" ${x.href ? '' : `data-reveal="${esc(x.file || x.value)}"`} href="${esc(href)}" target="_blank" rel="noopener" title="${esc(x.value)}">${icon(x.href ? 'arrow-ur' : fileIconName(x.value), 12)}<span>${esc(name)}</span></a></div>`;
  }
  if (x.type === 'metrics') {
    const items = (x.items || []).filter((i) => i.value != null);
    return `<div class="wf-f">${lab}<span class="wf-metrics">${items.map((i) => `<span><b>${esc(num(i.value))}</b>${esc(i.label)}</span>`).join('')}</span></div>`;
  }
  if (x.as === 'badge') return `<div class="wf-f">${lab}<span class="wf-badge ${esc(x.tone || '')}">${esc(v)}</span></div>`;
  return `<div class="wf-f">${lab}<span class="wf-v" title="${esc(v)}">${esc(v)}</span></div>`;
}
function fileIconName(p) { return IMG_RX.test(p) ? 'image' : /\.(mp4|mov|webm)$/i.test(p) ? 'film' : /\.zip$/i.test(p) ? 'archive' : 'doc'; }
function wfCard(f, s, fd, w, compact) {
  const k = seqStateKey(f, s);
  const need = needOf(inboxOf(f.id, s.key));
  const done = SEQ_ST[s.status] === 'done' || !!(fd && fd.done_at);
  const fields = (fd && fd.fields) || [];
  const cover = fields.find((x) => x.type === 'image' && x.value);
  const title = fields.find((x) => x.as === 'title' && x.value);
  const rest = fields.filter((x) => x !== cover && x !== title);
  const who = (s.crew || s.last || {}).name || '';
  const when = fd ? (done ? (fd.done_at ? `完成于 ${dayText(fd.done_at)}` : '') : (fd.since ? `这一步 ${ago(fd.since)}` : '')) : '';
  const ac = (s.ac || []).length ? `<span class="wf-ac" title="验收标准通过数">${icon('check-c', 12)}${s.ac.filter((a) => a.passes).length}/${s.ac.length}</span>` : '';
  const entryWait = fd && !done && w.stages[fd.col - 1] && (s.stages[fd.col - 1] || '未开始') === '未开始' && w.stages[fd.col - 1].entry;
  return `<div class="wcard${need ? ' need' : ''}${k === 'blocked' ? ' blocked' : ''}${k === 'wait' ? ' wait' : ''}${compact ? ' compact' : ''}" data-go="${esc(f.id)}/${esc(s.key)}" title="打开 #${esc(s.num)} 的功能对话">
    ${cover && !compact ? `<div class="wc-cover"><img loading="lazy" src="${esc(blobUrl(cover.value))}" alt="${esc(cover.name || '')}"></div>` : ''}
    <div class="wc-body">
      <div class="wc-top"><span class="wc-num">#${esc(s.num ?? s.key)}</span><span class="wc-t">${esc(s.title)}</span>${need ? `<span class="wc-need">${icon('hand', 12)}等你</span>` : ''}</div>
      ${title ? `<div class="wc-title" title="${esc(title.value)}">${esc(title.value)}</div>` : ''}
      <div class="wc-meta">${sdot(k)}<span>${esc(entryWait && !need ? '等确认进入' : (ST[k] || statusName(s)))}</span>${who ? `<span>· ${esc(who)}</span>` : ''}${when ? `<span class="wc-when">${icon('clock', 11)}${esc(when)}</span>` : ''}${ac}</div>
      ${s.blocker && !done ? (s.blocker_kind === 'wait' ? `<div class="wc-block wait">${icon('clock', 12)}<span>${esc(s.blocker)}</span></div>` : `<div class="wc-block">${icon('alert', 12)}<span>${esc(s.blocker)}</span></div>`) : ''}
      ${!compact && rest.length ? `<div class="wc-fields">${rest.map(wfField).join('')}</div>` : ''}
    </div></div>`;
}
function renderDash() {
  const el = $('#wfDash');
  const f = filmOf(current);
  if (!f) return;
  const d = dash[f.id] || {};
  const put = (h) => { if (el._html !== h) { const top = el.scrollTop; el.innerHTML = h; el._html = h; el.scrollTop = top; } };
  if (!d.data) return put(`<div class="wf-loading">${d.err ? `工作流面板没加载出来：${esc(d.err)}<br><small>服务端还没有 /api/dashboard 的话，点右上角「重启服务」。</small>` : '正在读工作流…'}</div>`);
  const ws = d.data.workflows || [];
  if (!ws.length) return put('<div class="wf-loading">这个项目还没有工作流</div>');
  const seqs = Object.fromEntries(f.sequences.map((s) => [s.key, s]));
  const feats = d.data.features || {};
  const A = acctsOf(f);        // 按账号分组（#8）：选了账号就只看这个账号的功能和工作流
  const acct = curAcct(f);
  const accOf = (s) => (feats[s.key] || {}).account || acctOfSeq(f, s);
  const wfIn = (w) => {        // 工作流按 accounts.json 的 workflows 映射过滤；没写映射的：项目默认工作流，或用过它的功能里有这个账号的
    if (!acct) return true;
    const m = (A.workflows || {})[w.id];
    return Array.isArray(m) ? m.includes(acct) : !!w.default || w.features.some((k) => seqs[k] && accOf(seqs[k]) === acct);
  };
  const live = (w) => w.features.map((key) => seqs[key]).filter((s) => s && (!acct || accOf(s) === acct));
  const vis = ws.filter(wfIn);
  const sel = vis.find((w) => w.id === wfTab[f.id]) || vis[0] || ws[0];
  const acctBar = A ? `<div class="acct-bar"><span class="acct-l">账号</span>${[{ id: '', name: '全部' }, ...A.accounts].map((a) => {
    const list = f.sequences.filter((s) => s.status !== 'archived' && (!a.id || accOf(s) === a.id));
    const waiting = list.filter((s) => needOf(inboxOf(f.id, s.key))).length;
    const active = list.filter((s) => SEQ_ST[s.status] !== 'done').length;
    return `<button class="acct-b${a.id === acct ? ' on' : ''}" data-acct="${esc(a.id)}" title="${esc(a.id ? (a.account ? `账号「${a.account}」` : a.name) : '所有账号，看板按账号分段')}">${a.id ? acctDot(f, a.id) : ''}<span>${esc(a.name)}</span>${waiting ? `<span class="badge gold" title="等你处理">${waiting}</span>` : active ? `<span class="wf-cnt" title="进行中">${active}</span>` : ''}</button>`;
  }).join('')}</div>` : '';
  const tabs = vis.map((w) => {
    const list = live(w).filter((s) => s.status !== 'archived');
    const waiting = list.filter((s) => needOf(inboxOf(f.id, s.key))).length;
    const active = list.filter((s) => SEQ_ST[s.status] !== 'done').length;
    return `<button class="wf-tab${w === sel ? ' active' : ''}" data-wf-tab="${esc(w.id)}" title="${esc(w.summary || '')}">
      <span>${esc(w.name)}</span>${waiting ? `<span class="badge gold" title="等你处理">${waiting}</span>` : active ? `<span class="wf-cnt" title="进行中">${active}</span>` : ''}</button>`;
  }).join('');
  const all = live(sel);
  const shown = all.filter((s) => s.status !== 'archived');
  const arch = all.filter((s) => s.status === 'archived');
  const doneNow = (s) => SEQ_ST[s.status] === 'done';
  const wk = weekStart();
  const kpi = [
    ['进行中', shown.filter((s) => !doneNow(s)).length, 'busy'],
    ['等你处理', shown.filter((s) => needOf(inboxOf(f.id, s.key))).length, 'approve'],
    ['阻塞', shown.filter((s) => !doneNow(s) && (s.status === 'blocked' || (s.blocker && s.blocker_kind !== 'wait'))).length, 'blocked'],   // 只数要你动手的
    ['本周完成', all.filter((s) => doneNow(s) || s.status === 'archived').filter((s) => ((feats[s.key] || {}).done_at || 0) >= wk).length, 'idle'],
  ];
  const kpis = kpi.map(([t, n, c]) => `<div class="wf-kpi st-${c}${n ? '' : ' zero'}"><b>${n}</b><span>${t}</span></div>`).join('')
    + ((acct && sel.overview_by ? sel.overview_by[acct] : sel.overview) || []).map((o) => `<div class="wf-kpi extra${o.value ? '' : ' zero'}" title="${esc(o.hint || '')}"><b>${o.value == null ? '—' : esc(num(o.value))}${o.unit && o.value != null ? `<small>${esc(o.unit)}</small>` : ''}</b><span>${esc(o.label)}</span></div>`).join('');
  const n = sel.stages.length;
  const direct = n <= 1;
  const cols = [...sel.stages.map((st, i) => ({
    name: direct ? '进行中' : st.name, idx: direct ? '' : String(i + 1), role: direct ? '' : st.role, entry: st.entry, hint: st.hint || (direct ? '' : st.plain), col: i + 1,
  })), { name: '已完成', idx: '', role: '', entry: null, hint: sel.done_hint || '', col: n + 1, done: true }];
  const ENTRY = { executive: '要你确认才进', assistant: '主脑确认才进', producer: '子脑确认才进' };
  const widths = [];
  const board = cols.map((c) => {
    const items = shown.filter((s) => ((feats[s.key] || {}).col || (doneNow(s) ? n + 1 : (s.stage ? s.stage.id : 1))) === c.col)
      .sort((a, b) => (needOf(inboxOf(f.id, b.key)) ? 1 : 0) - (needOf(inboxOf(f.id, a.key)) ? 1 : 0) || ((feats[b.key] || {}).since || 0) - ((feats[a.key] || {}).since || 0));
    widths.push(items.length ? 'minmax(190px, 1fr)' : 'minmax(104px, .5fr)');     // 空列窄一点，整条流水线尽量一屏看完
    return `<section class="wf-col${c.done ? ' done' : ''}${items.length ? '' : ' vacant'}">
      <header class="wf-ch">
        <div class="wf-cn">${c.idx ? `<span class="wf-idx">${c.idx}</span>` : c.done ? icon('check-c', 14) : ''}<b>${esc(c.name)}</b><span class="wf-cc">${items.length}</span></div>
        <div class="wf-tags">${c.role ? `<span class="wf-role">${esc(c.role)}</span>` : ''}${c.entry && ENTRY[c.entry] ? `<span class="wf-gate${c.entry === 'executive' ? ' you' : ''}">${icon('hand', 11)}${ENTRY[c.entry]}</span>` : ''}</div>
        ${c.hint ? `<div class="wf-hint" title="这一步看什么">${esc(c.hint)}</div>` : ''}
      </header>
      <div class="wf-cards">${(A && !acct ? acctGroups(f, items, (s) => ({ account: accOf(s) })).filter(([, xs]) => xs.length)
    .map(([a, xs]) => `<div class="wf-acct">${acctDot(f, a.id)}<span>${esc(a.name)}</span><b>${xs.length}</b></div>${xs.map((s) => wfCard(f, s, feats[s.key], sel)).join('')}`).join('')
    : items.map((s) => wfCard(f, s, feats[s.key], sel)).join('')) || '<div class="wf-empty">—</div>'}</div></section>`;
  }).join('');
  const src = { project: '项目专用', mashu: '麻薯通用', feature: '功能自带' }[sel.source] || '';
  put(`${acctBar}<div class="wf-tabs">${tabs}<button class="wf-refresh" data-wf-refresh title="重新读取">${icon('refresh', 14)}</button></div>
    <div class="wf-head"><div class="wf-ht"><b>${esc(sel.name)}</b>${sel.version ? `<span class="tag">v${esc(sel.version)}</span>` : ''}${src ? `<span class="tag">${src}</span>` : ''}${sel.default ? '<span class="tag gold">项目默认</span>' : ''}</div>
      ${sel.summary ? `<div class="wf-sum">${esc(sel.summary)}</div>` : ''}
      ${sel.config_error ? `<div class="wf-err">${icon('alert', 13)}面板配置有误，专属字段先不显示：${esc(sel.config_error)}</div>` : ''}</div>
    <div class="wf-kpis">${kpis}</div>
    <div class="wf-board" style="grid-template-columns:${widths.join(' ')}">${board}</div>
    ${arch.length ? `<div class="wf-arch"><button class="wf-arch-h" data-wf-arch="${esc(sel.id)}">${icon(wfArch.has(sel.id) ? 'chev-d' : 'chev-r', 14)}已归档 ${arch.length}</button>
      ${wfArch.has(sel.id) ? `<div class="wf-arch-list">${arch.map((s) => wfCard(f, s, feats[s.key], sel, true)).join('')}</div>` : ''}</div>` : ''}
    ${all.length ? '' : acct ? `<div class="wf-none">「${esc(A.accounts.find((a) => a.id === acct).name)}」在这个工作流还没有功能。开功能时用 <code>--account ${esc(acct)}</code>，卡片就会出现在这里。</div>` : `<div class="wf-none">这个工作流还没有功能。${sel.default ? '在对话里让子脑开功能，' : `开功能时用 <code>--playbook ${esc(sel.id)}</code>，`}卡片就会出现在这里。</div>`}`);
}
$('#chatHead').addEventListener('click', (ev) => {
  const t = ev.target.closest('[data-projmode]');
  if (!t || !isFilmCh(current)) return;
  ev.stopPropagation();
  setProjMode(filmOf(current).id, t.dataset.projmode);
});
$('#wfDash').addEventListener('click', (ev) => {
  if (ev.target.closest('a.wf-link')) { if (!ev.target.closest('[data-reveal]')) ev.stopPropagation(); return; }     // 打开文件 / 链接，不进功能对话（本机文件交给全局的「在访达中显示」）
  const t = ev.target.closest('[data-wf-tab],[data-wf-arch],[data-wf-refresh],[data-acct]');
  if (!t) return;
  ev.stopPropagation();
  if ('acct' in t.dataset) { if (t.dataset.acct) acctSel[current] = t.dataset.acct; else delete acctSel[current]; save('mashu.acct', acctSel); return renderDash(); }
  if (t.dataset.wfTab) { wfTab[current] = t.dataset.wfTab; save('mashu.wftab', wfTab); return renderDash(); }
  if (t.dataset.wfArch) { wfArch.has(t.dataset.wfArch) ? wfArch.delete(t.dataset.wfArch) : wfArch.add(t.dataset.wfArch); return renderDash(); }
  if ('wfRefresh' in t.dataset) return loadDash(current, true);
});

// ---------- 邮箱 ----------
// 信箱：我 / 主脑 / 各子脑。收件 = 发给它的上报、指示、转呈、动态；发件 = 它发出的、批复和转呈过的。待处理的可以直接在这里批复。
let mailBox = load('mashu.mailbox', 'executive');
let mailTab = load('mashu.mailtab', 'in');
let mailPendingOnly = false;
let mailBoxes = [];
let mailData = null;
const mailOpen = new Set();
function mailPending() { return mailBoxes.reduce((n, b) => n + (b.pending || 0), 0); }
async function loadMail() {
  if (loadMail.busy) { loadMail.again = true; return; }
  loadMail.busy = true;
  try {
    const [idx, d] = await Promise.all([api('/api/mail'), view === 'mail' ? api(`/api/mail?box=${encodeURIComponent(mailBox)}`) : null]);
    mailBoxes = idx.boxes;
    if (d) {
      for (const r of d.reports) reports[r.id] = r;
      mailData = d;
    }
  } catch (e) { console.error(e); }
  loadMail.busy = false;
  if (loadMail.again) { loadMail.again = false; return loadMail(); }
  renderTabs();
  if (view === 'mail') drawMail();
}
function renderMail() { if (mailData && mailData.box === mailBox) drawMail(); loadMail(); }
function mailRow(x) {
  const r = x.report_id ? reports[x.report_id] : null;
  const isOpen = mailOpen.has(x.key);
  const st = x.pending ? '<span class="pill st-answer">待处理</span>'
    : (r && r.status === 'open' ? `<span class="pill st-relay">在${esc(holderName(r))}手上</span>` : '');
  let body = '';
  if (isOpen) {
    if (r) {
      if (r.status === 'open') expanded.add(r.id);       // 邮箱里打开就能直接批复
      body = renderCard({ kind: 'card', report_id: r.id, ts: x.ts });
    } else {
      body = `<div class="card note"><div class="ct">${md(x.text || '')}</div>
        ${x.channel ? `<div class="chips"><button class="chip link" data-go="${esc(x.channel)}">去对话${icon('arrow-ur', 12)}</button></div>` : ''}</div>`;
    }
  }
  return `<div class="mail-item ${x.pending ? 'pending' : ''} ${isOpen ? 'open' : ''}">
    <div class="mail-row" data-mail="${esc(x.key)}">
      <span class="tag ${x.type === 'report' ? 'gold' : ''}">${esc(x.kind_label)}</span>
      <span class="mail-who">${esc(mailTab === 'in' ? x.frm : '→ ' + x.to)}</span>
      <span class="mail-subj">${esc(x.subject)}<span class="mail-where">${esc(x.where || '')}</span></span>
      ${st}<span class="time">${timeText(x.ts)}</span></div>
    ${body ? `<div class="mail-body">${body}</div>` : ''}</div>`;
}
function drawMail() {
  const el = $('#view-mail');
  const d = mailData && mailData.box === mailBox ? mailData : null;
  let list = d ? (mailTab === 'in' ? d.inbox : d.outbox) : [];
  if (mailPendingOnly) list = list.filter((x) => x.pending);
  const nIn = d ? d.inbox.filter((x) => x.pending).length : 0;
  const html = `<div class="mail">
    <div class="mail-boxes">${mailBoxes.map((b) => `<button class="mail-box ${b.id === mailBox ? 'active' : ''}" data-mbox="${esc(b.id)}">
      ${b.id === 'executive' ? '<span class="av sm me-av">我</span>' : (b.id === 'assistant' ? mashuAv('av sm') : mashuAv('av sm'))}
      <span class="mb-t">${esc(b.label)}<small>${esc(b.sub)}</small></span>${b.pending ? `<span class="badge gold">${b.pending}</span>` : ''}</button>`).join('')}</div>
    <div class="mail-main">
      <div class="mail-head"><b>${esc(d ? d.label : '')}</b>
        <div class="seg"><button class="${mailTab === 'in' ? 'active' : ''}" data-mtab="in">收件${nIn ? ` · ${nIn} 待处理` : ''}</button><button class="${mailTab === 'out' ? 'active' : ''}" data-mtab="out">发件</button></div>
        <label class="hint mail-only"><input type="checkbox" data-mpend ${mailPendingOnly ? 'checked' : ''}> 只看待处理</label></div>
      <div class="mail-list">${!d ? '<div class="empty">加载中…</div>' : (list.map(mailRow).join('') || `<div class="empty">${mailPendingOnly ? '没有待处理的' : '空的'}</div>`)}</div>
    </div></div>`;
  if (html === el._html) return;
  if (busyTyping(el)) return;   // 正在打字：下一轮再画
  const snap = focusSnap(el);
  // 保留正在写的批复和焦点
  const keep = {};
  el.querySelectorAll('[data-reply-input],[data-reject-input],[data-confirm-input]').forEach((i) => { if (i.value) keep[i.outerHTML.match(/data-(reply|reject|confirm)-input="\d+"/)[0]] = i.value; });
  const opened = [...el.querySelectorAll('.acts.reject:not([hidden])')].map((x) => x.id);
  const act = document.activeElement;
  const actKey = act && el.contains(act) ? (act.outerHTML.match(/data-(reply|reject|confirm)-input="\d+"/) || [])[0] : null;
  const list0 = el.querySelector('.mail-list');
  const top = list0 ? list0.scrollTop : 0;
  el.innerHTML = html;
  el._html = html;
  for (const [k, v] of Object.entries(keep)) { const i = el.querySelector(`[${k}]`); if (i) i.value = v; }
  for (const id of opened) { const x = el.querySelector(`#${id}`); if (x) x.hidden = false; }
  if (actKey) el.querySelector(`[${actKey}]`)?.focus({ preventScroll: true });
  focusRestore(el, snap);
  const list1 = el.querySelector('.mail-list');
  if (list1) list1.scrollTop = top;
}

// ---------- 右栏往来定位回聊天（邮箱 tab 已移除） ----------
function jumpFromPanelMail(t) {
  const rid = Number(t.dataset.prid || 0);
  if (rid) {
    expanded.add(rid);
    const cardMsg = messages.find((m) => m.report_id === rid && m.kind === 'card')
      || messages.find((m) => m.report_id === rid && m.kind === 'raised')
      || messages.find((m) => m.report_id === rid);
    if (cardMsg) {
      return go(cardMsg.channel, `${cardMsg.kind === 'raised' ? 'raised' : 'card'}-${rid}`);
    }
    const r = reports[rid];
    const film = (r && r.film_id) || t.dataset.pfilm || '';
    const seq = (r && r.seq_key) || t.dataset.pseq || '';
    const ch = (r && r.holder === 'executive') ? (film || MAIN) : (film ? (seq ? `${film}/${seq}` : film) : MAIN);
    return go(ch, `card-${rid}`);
  }
  const key = t.dataset.pmail || '';
  const all = panelMail.data ? [...(panelMail.data.inbox || []), ...(panelMail.data.outbox || [])] : [];
  const item = all.find((x) => x.key === key);
  if (key.startsWith('m')) {
    const mid = Number(key.slice(1));
    const msg = messages.find((m) => m.id === mid);
    if (msg && inChat(msg)) return go(msg.channel, `m-${msg.id}`);
  }
  if (item) {
    const ch = item.channel || (item.film_id ? (item.seq_key ? `${item.film_id}/${item.seq_key}` : item.film_id) : MAIN);
    openModal(`<div class="md-viewer">
      <div class="lb-bar"><span class="path">${esc(item.kind_label || '消息')} · ${esc(item.frm || '')} → ${esc(item.to || '')} · ${esc(timeText(item.ts))}</span>
        ${ch ? `<button class="btn" data-go="${esc(ch)}" data-close>去对话</button>` : ''}
        <button class="btn" data-close>关闭</button></div>
      <div class="md-viewer-body">${md(item.text || item.subject || '')}</div></div>`);
    return;
  }
  const ch = t.dataset.pchan || (t.dataset.pfilm ? (t.dataset.pseq ? `${t.dataset.pfilm}/${t.dataset.pseq}` : t.dataset.pfilm) : MAIN);
  go(ch);
}

// ---------- 笔记（Obsidian 风格 Markdown 编辑器） ----------
const notesState = {
  mounted: false,
  root: '',
  defaultFile: '待办.md',
  tree: [],
  files: [],
  treeSig: '',
  query: '',
  matches: null,
  active: load('mashu.notes.file', ''),
  content: '',
  mtime: null,
  dirty: false,
  saving: false,
  saveAgain: false,
  conflict: null,
  mode: load('mashu.notes.mode', 'edit'),
  closedDirs: new Set(loadJSON('mashu.notes.closed', [])),
  editor: null,
  saveTimer: null,
  previewTimer: null,
  searchTimer: null,
  pollTimer: null,
  polling: false,
  syncScrollLock: false,
};
if (!['edit', 'split', 'read'].includes(notesState.mode)) notesState.mode = 'edit';

function noteAssetUrl(rel) {
  return `/api/notes/asset?token=${encodeURIComponent(TOKEN)}&path=${encodeURIComponent(rel)}`;
}
function noteDirOf(path) {
  const i = String(path || '').lastIndexOf('/');
  return i >= 0 ? path.slice(0, i + 1) : '';
}
function noteRelImg(assetPath, notePath) {
  const depth = String(notePath || '').split('/').length - 1;
  return depth > 0 ? `${'../'.repeat(depth)}${assetPath}` : assetPath;
}
function resolveNoteRelPath(curPath, rel) {
  const clean = String(rel || '').trim().replace(/\\/g, '/').replace(/^\/+/, '');
  if (!clean) return '';
  if (clean.startsWith('assets/')) return clean;
  const dir = noteDirOf(curPath);
  return resolveRelPath(dir, clean).replace(/^\/+/, '');
}
function resolveWikilink(target, curPath = notesState.active) {
  const raw = String(target || '').split('#')[0].trim().replace(/\\/g, '/');
  if (!raw) return null;
  const low = raw.toLowerCase();
  const withMd = /\.(md|markdown|txt)$/i.test(raw) ? low : `${low}.md`;
  const files = notesState.files || [];
  let hit = files.find((f) => f.path.toLowerCase() === low || f.path.toLowerCase() === withMd);
  if (hit) return hit.path;
  const curDir = noteDirOf(curPath).toLowerCase();
  if (curDir) {
    hit = files.find((f) => f.path.toLowerCase() === `${curDir}${withMd}` || f.path.toLowerCase() === `${curDir}${low}`);
    if (hit) return hit.path;
  }
  const stemKey = low.replace(/\.(md|markdown|txt)$/i, '');
  hit = files.find((f) => f.stem.toLowerCase() === stemKey);
  return hit ? hit.path : null;
}

function noteInlineMd(rawLine, curPath) {
  let s = String(rawLine ?? '');
  const slots = [];
  const hold = (html) => { const idx = slots.length; slots.push(html); return `\x01N${idx}\x01`; };

  // 1. 保护行内代码，不误解析里面的 [[双链]] 与图片
  const codeHold = [];
  s = s.replace(/`([^`\n]+)`/g, (m) => { const i = codeHold.length; codeHold.push(m); return `\x02C${i}\x02`; });

  // 2. Obsidian 图片嵌入 ![[assets/a.png]] 或 ![[a.png]]
  s = s.replace(/!\[\[([^\[\]\n|]+)(?:\|([^\[\]\n]*))?\]\]/g, (m, tgt, alt) => {
    const clean = tgt.trim();
    if (IMG_RX.test(clean)) {
      const rel = clean.includes('/') ? resolveNoteRelPath(curPath, clean) : `assets/${clean}`;
      const u = noteAssetUrl(rel);
      return hold(`<span class="img-wrap"><img class="md-img" src="${esc(u)}" data-note-img="${esc(rel)}" alt="${esc(alt || baseName(rel))}" loading="lazy"><span class="img-miss">${esc(clean)}</span></span>`);
    }
    return m;
  });

  // 3. 相对路径图片 ![alt](assets/x.png) 或 ![alt](../assets/x.png)
  s = s.replace(/!\[([^\]]*)\]\((?!\/|~\/|[a-z]+:)([^)\n]+)\)/gi, (m, alt, rawSpec) => {
    const spec = mdLinkTarget(rawSpec);
    if (!spec) return m;
    let url = spec.url;
    try { url = decodeURIComponent(url); } catch { /* 保留原样 */ }
    const rel = resolveNoteRelPath(curPath, url);
    if (!rel) return m;
    const u = noteAssetUrl(rel);
    return hold(`<span class="img-wrap"><img class="md-img" src="${esc(u)}" data-note-img="${esc(rel)}" alt="${esc(alt || baseName(rel))}" loading="lazy"><span class="img-miss">${esc(url)}</span></span>`);
  });

  // 4. [[双链]] 与 [[双链|显示名]]
  s = s.replace(/\[\[([^\[\]\n|]+)(?:\|([^\[\]\n]+))?\]\]/g, (m, tgt, alias) => {
    const clean = tgt.trim();
    const label = (alias || clean.split('#')[0]).trim();
    const found = resolveWikilink(clean, curPath);
    const cls = found ? 'note-wikilink' : 'note-wikilink missing';
    const tip = found ? `打开：${found}` : `点击新建笔记：${clean}`;
    return hold(`<a class="${cls}" data-wikilink="${esc(clean)}" title="${esc(tip)}">${esc(label)}</a>`);
  });

  // 还原行内代码再交给现有 mdLines() 渲染（复用 app.js 的链接/粗体/行内代码/XSS 逻辑）
  s = s.replace(/\x02C(\d+)\x02/g, (_, i) => codeHold[Number(i)] ?? '');
  let html = mdLines(s);

  // 补充斜体与删除线（跳过 HTML 标签和 <code>...</code>）
  const tagsStash = [];
  html = html.replace(/<code>[\s\S]*?<\/code>|<[^>]+>/g, (m) => { const i = tagsStash.length; tagsStash.push(m); return `\x03T${i}\x03`; });
  html = html.replace(/~~([^~\n]+)~~/g, '<del>$1</del>');
  html = html.replace(/(^|[^*])\*([^*\n]+)\*(?!\*)/g, '$1<em>$2</em>');
  html = html.replace(/\x03T(\d+)\x03/g, (_, i) => tagsStash[Number(i)] ?? '');

  // 还原笔记专用占位符
  html = html.replace(/\x01N(\d+)\x01/g, (_, i) => slots[Number(i)] ?? '');
  return html;
}

function renderNoteMd(text, curPath = notesState.active) {
  const lines = String(text ?? '').split('\n');
  const out = [];
  let i = 0;
  let inFence = false;
  let fenceLang = '';
  let fenceBuf = [];

  while (i < lines.length) {
    const line = lines[i];
    const fm = line.match(/^```([\w-]*)\s*$/);
    if (fm) {
      if (!inFence) {
        inFence = true;
        fenceLang = fm[1] || '';
        fenceBuf = [];
      } else {
        inFence = false;
        out.push(md(`\`\`\`${fenceLang}\n${fenceBuf.join('\n')}\n\`\`\``));
        fenceBuf = [];
      }
      i++;
      continue;
    }
    if (inFence) {
      fenceBuf.push(line);
      i++;
      continue;
    }

    // 表格块：复用现有 mdTable
    if (MD_ROW.test(line) && MD_SEP.test(lines[i + 1] || '')) {
      let k = i + 2;
      while (k < lines.length && MD_ROW.test(lines[k])) k++;
      const [head, , ...body] = lines.slice(i, k);
      const cells = (ln) => ln.trim().replace(/^\||\|$/g, '').split('|').map((c) => noteInlineMd(c.trim(), curPath));
      out.push(`<div class="md-table"><table><thead><tr>${cells(head).map((c) => `<th>${c}</th>`).join('')}</tr></thead><tbody>${body.map((r) => `<tr>${cells(r).map((c) => `<td>${c}</td>`).join('')}</tr>`).join('')}</tbody></table></div>`);
      i = k;
      continue;
    }

    // 分割线
    if (/^\s*(?:---+|___+|\*\*\*+)\s*$/.test(line)) {
      out.push('<hr class="note-hr">');
      i++;
      continue;
    }

    // 标题
    const hm = line.match(/^(#{1,6})\s+(.+)$/);
    if (hm) {
      const lvl = hm[1].length;
      out.push(`<h${lvl} class="note-h note-h${lvl}">${noteInlineMd(hm[2], curPath)}</h${lvl}>`);
      i++;
      continue;
    }

    // 待办项（精确绑定行号，支持点击勾选写回文件）
    const tm = line.match(/^([ \t]*)[-*+][ \t]+\[([ xX])\][ \t]+(.*)$/);
    if (tm) {
      const indent = Math.min(4, Math.floor(tm[1].replace(/\t/g, '  ').length / 2));
      const checked = tm[2].toLowerCase() === 'x';
      out.push(`<div class="note-todo-row" style="--indent:${indent}"><label class="note-todo ${checked ? 'done' : ''}"><input type="checkbox" data-note-todo="${i}" ${checked ? 'checked' : ''}><span class="note-todo-t">${noteInlineMd(tm[3], curPath)}</span></label></div>`);
      i++;
      continue;
    }

    // 引用块
    const qm = line.match(/^>\s?(.*)$/);
    if (qm) {
      const qLines = [];
      while (i < lines.length && /^>\s?/.test(lines[i])) {
        qLines.push(noteInlineMd(lines[i].replace(/^>\s?/, ''), curPath));
        i++;
      }
      out.push(`<blockquote class="note-quote">${qLines.join('<br>')}</blockquote>`);
      continue;
    }

    // 空行
    if (!line.trim()) {
      out.push('<div class="note-gap"></div>');
      i++;
      continue;
    }

    // 无序列表
    const ulm = line.match(/^([ \t]*)[-*+][ \t]+(.*)$/);
    if (ulm) {
      const indent = Math.min(4, Math.floor(ulm[1].replace(/\t/g, '  ').length / 2));
      out.push(`<div class="note-li" style="--indent:${indent}"><span class="note-bullet">•</span><span>${noteInlineMd(ulm[2], curPath)}</span></div>`);
      i++;
      continue;
    }

    // 有序列表
    const olm = line.match(/^([ \t]*)(\d+\.)[ \t]+(.*)$/);
    if (olm) {
      const indent = Math.min(4, Math.floor(olm[1].replace(/\t/g, '  ').length / 2));
      out.push(`<div class="note-li" style="--indent:${indent}"><span class="note-num">${esc(olm[2])}</span><span>${noteInlineMd(olm[3], curPath)}</span></div>`);
      i++;
      continue;
    }

    out.push(`<p class="note-p">${noteInlineMd(line, curPath)}</p>`);
    i++;
  }
  if (inFence && fenceBuf.length) {
    out.push(md(`\`\`\`${fenceLang}\n${fenceBuf.join('\n')}\n\`\`\``));
  }
  return out.join('') || '<div class="empty">空白笔记，按 ⌘E 开始编辑</div>';
}

function noteTodoStats(text) {
  let total = 0, done = 0, inFence = false;
  for (const line of String(text || '').split('\n')) {
    if (/^```/.test(line)) { inFence = !inFence; continue; }
    if (inFence) continue;
    const m = line.match(/^[ \t]*[-*+][ \t]+\[([ xX])\][ \t]+/);
    if (m) { total++; if (m[1].toLowerCase() === 'x') done++; }
  }
  return { total, done };
}

function mountNotesView() {
  if (notesState.mounted) return;
  const root = $('#view-notes');
  if (!root) return;
  root.innerHTML = `<div class="notes-wrap">
    <div class="notes-backdrop" data-note-act="close-tree"></div>
    <aside class="notes-side">
      <div class="notes-side-head">
        <span class="notes-side-title">${icon('notes', 15)}<b>笔记</b></span>
        <div class="notes-side-acts">
          <button class="ghost-btn" data-note-act="new-file" title="新建笔记">${icon('file-plus', 15)}</button>
          <button class="ghost-btn" data-note-act="new-dir" title="新建文件夹">${icon('folder-plus', 15)}</button>
          <button class="ghost-btn" data-note-act="refresh" title="刷新目录">${icon('refresh', 14)}</button>
          <button class="ghost-btn notes-drawer-close" data-note-act="close-tree" title="收起目录">${icon('x', 14)}</button>
        </div>
      </div>
      <div class="notes-search-box">
        <span class="notes-search-ic">${icon('search', 13)}</span>
        <input id="notesSearch" type="search" placeholder="搜索文件名或全文…" autocomplete="off">
      </div>
      <div class="notes-tree" id="notesTree"><div class="empty">加载中…</div></div>
    </aside>
    <div class="notes-main">
      <div class="notes-bar">
        <button class="ghost-btn notes-tree-toggle" data-note-act="toggle-tree" title="展开 / 收起笔记目录">${icon('panel-left', 15)}</button>
        <div class="notes-crumb" id="notesCrumb" title="点击重命名"></div>
        <span class="notes-todo-stat" id="notesTodoStat" hidden></span>
        <span class="notes-status" id="notesStatus"></span>
        <div class="notes-bar-right">
          <div class="seg notes-mode-seg" title="切换模式（⌘E 切换编辑 / 阅读）">
            <button data-note-mode="edit" title="编辑">${icon('edit', 13)}编辑</button>
            <button data-note-mode="read" title="阅读">${icon('eye', 13)}阅读</button>
          </div>
          <details class="notes-more">
            <summary class="ghost-btn" aria-label="更多笔记操作" title="更多笔记操作">${icon('chev-d', 15)}</summary>
            <div class="notes-more-menu">
              <button data-note-mode="split">${icon('columns', 14)}分栏</button>
              <button data-note-act="insert-img" title="也可直接 ⌘V 粘贴或拖入">${icon('image', 14)}插入图片</button>
              <button data-note-act="reveal">${icon('folder', 14)}在访达中打开</button>
            </div>
          </details>
          <input type="file" id="notesImgInput" accept="image/*" hidden>
        </div>
      </div>
      <div class="notes-conflict" id="notesConflict" hidden>
        <span>${icon('alert', 14)}此文件在外部被修改过，请选择处理方式：</span>
        <button class="btn small primary" data-note-act="conflict-load">加载外部版本</button>
        <button class="btn small" data-note-act="conflict-force">用当前内容覆盖</button>
      </div>
      <div class="notes-body" id="notesBody" data-mode="${esc(notesState.mode)}">
        <div class="notes-editor-pane" id="notesEditorPane"></div>
        <div class="notes-preview-pane" id="notesPreviewPane"><article class="notes-preview" id="notesPreview"></article></div>
      </div>
    </div>
  </div>`;

  const editorHost = $('#notesEditorPane');
  if (window.MashuCM6 && typeof window.MashuCM6.createEditor === 'function') {
    notesState.editor = window.MashuCM6.createEditor(editorHost, {
      doc: '',
      placeholder: '开始写点什么… 支持 Markdown、- [ ] 待办、[[双链]]、⌘V 粘贴图片',
      onChange: (text) => {
        notesState.content = text;
        notesState.dirty = true;
        updateNotesStatus('编辑中…');
        updateNotesTodoStat();
        scheduleNoteSave();
        if (notesState.mode === 'split') {
          clearTimeout(notesState.previewTimer);
          notesState.previewTimer = setTimeout(drawNotePreview, 120);
        }
      },
      onSave: () => saveNoteNow(),
      onToggleMode: () => toggleNotesMode(),
      onPasteImage: (file) => uploadNoteImage(file),
      onWikilinkClick: (target) => openWikilink(target),
      getWikilinkCandidates: () => (notesState.files || []).map((f) => ({
        label: f.stem,
        insert: f.path.includes('/') ? f.path.replace(/\.md$/i, '') : f.stem,
        detail: f.path.includes('/') ? f.path : '',
      })),
      onScroll: (ratio) => {
        if (notesState.mode !== 'split' || notesState.syncScrollLock) return;
        const pane = $('#notesPreviewPane');
        if (!pane) return;
        const max = pane.scrollHeight - pane.clientHeight;
        if (max > 0) {
          notesState.syncScrollLock = true;
          pane.scrollTop = ratio * max;
          setTimeout(() => { notesState.syncScrollLock = false; }, 60);
        }
      },
    });
  } else {
    // 兜底：若 vendor 脚本加载失败，仍退化为普通 textarea 不白屏
    editorHost.innerHTML = '<textarea class="notes-fallback" id="notesFallback"></textarea>';
    const ta = $('#notesFallback');
    notesState.editor = {
      getValue: () => ta.value,
      setValue: (v) => { ta.value = v || ''; },
      insertText: (str) => {
        const s = ta.selectionStart || 0, e = ta.selectionEnd || 0;
        ta.value = ta.value.slice(0, s) + str + ta.value.slice(e);
        ta.selectionStart = ta.selectionEnd = s + str.length;
        ta.dispatchEvent(new Event('input'));
      },
      focus: () => ta.focus(),
      scrollToRatio: () => {},
    };
    ta.addEventListener('input', () => {
      notesState.content = ta.value;
      notesState.dirty = true;
      updateNotesStatus('编辑中…');
      scheduleNoteSave();
      if (notesState.mode === 'split') drawNotePreview();
    });
  }

  // 搜索框监听
  const sInput = $('#notesSearch');
  sInput.addEventListener('input', () => {
    notesState.query = sInput.value;
    clearTimeout(notesState.searchTimer);
    notesState.searchTimer = setTimeout(() => loadNotesTree({ query: notesState.query }), 220);
  });

  // 图片文件选择
  $('#notesImgInput').addEventListener('change', (ev) => {
    const f = ev.target.files?.[0];
    ev.target.value = '';
    if (f) uploadNoteImage(f);
  });

  // 预览区点击事件（待办勾选、[[双链]]、相对 md 链接、图片放大）
  $('#notesPreviewPane').addEventListener('click', (ev) => {
    const cb = ev.target.closest('input[data-note-todo]');
    if (cb) {
      toggleNoteTodo(Number(cb.dataset.noteTodo), cb.checked);
      return;
    }
    const wl = ev.target.closest('[data-wikilink]');
    if (wl) {
      ev.preventDefault();
      openWikilink(wl.dataset.wikilink);
      return;
    }
    const ml = ev.target.closest('[data-md-link]');
    if (ml) {
      ev.preventDefault();
      ev.stopPropagation();
      const target = resolveNoteRelPath(notesState.active, ml.dataset.mdLink);
      if (target) openNote(target);
      return;
    }
    const im = ev.target.closest('img[data-note-img]');
    if (im) {
      ev.preventDefault();
      const rel = im.dataset.noteImg;
      const u = noteAssetUrl(rel);
      openModal(`<div class="lightbox"><header class="lb-head"><button type="button" class="btn lb-close" data-close>${icon('x', 16)}关闭</button></header>
        <img src="${esc(u)}" alt="${esc(rel)}">
        <div class="lb-bar"><span class="path">${esc(rel)}</span>
          <a class="btn" href="${esc(u)}" target="_blank" rel="noopener">新标签打开</a></div></div>`);
      $('#modalBox').classList.add('wide');
    }
  });

  // 笔记视图内部按钮与树点击委托
  root.addEventListener('click', (ev) => {
    const more = root.querySelector('.notes-more');
    if (!ev.target.closest('.notes-more > summary')) more.open = false;
    const modeBtn = ev.target.closest('[data-note-mode]');
    if (modeBtn) return setNotesMode(modeBtn.dataset.noteMode);

    const actBtn = ev.target.closest('[data-note-act]');
    if (actBtn) {
      ev.stopPropagation();
      const act = actBtn.dataset.noteAct;
      const target = actBtn.dataset.noteTarget || '';
      if (act === 'toggle-tree') {
        const wrap = root.querySelector('.notes-wrap');
        if (wrap) {
          if (wrap.clientWidth <= 720) wrap.classList.toggle('tree-drawer-open');
          else wrap.classList.toggle('tree-collapsed');
          remeasureNotes();
        }
        return;
      }
      if (act === 'close-tree') {
        root.querySelector('.notes-wrap')?.classList.remove('tree-drawer-open');
        return;
      }
      if (act === 'new-file') return openNoteModal('create', target);
      if (act === 'new-dir') return openNoteModal('mkdir', target);
      if (act === 'rename') return openNoteModal('rename', target || notesState.active);
      if (act === 'delete') return deleteNoteTarget(target || notesState.active);
      if (act === 'refresh') return loadNotesTree({ query: notesState.query }).then(() => toast('已刷新笔记目录'));
      if (act === 'insert-img') return $('#notesImgInput')?.click();
      if (act === 'reveal') {
        const p = notesState.active && notesState.root ? `${notesState.root}/${notesState.active}` : notesState.root;
        if (p) revealFile(p);
        return;
      }
      if (act === 'conflict-load' && notesState.conflict) {
        notesState.content = notesState.conflict.content;
        notesState.mtime = notesState.conflict.mtime;
        notesState.dirty = false;
        notesState.conflict = null;
        notesState.editor?.setValue(notesState.content, { preserveSelection: true });
        drawNotePreview();
        updateNotesConflictBar();
        updateNotesTodoStat();
        updateNotesStatus('已加载外部版本');
        return;
      }
      if (act === 'conflict-force') {
        notesState.conflict = null;
        updateNotesConflictBar();
        return saveNoteNow({ force: true });
      }
      return;
    }

    const dirRow = ev.target.closest('[data-note-dir]');
    if (dirRow) {
      const p = dirRow.dataset.noteDir;
      if (notesState.closedDirs.has(p)) notesState.closedDirs.delete(p);
      else notesState.closedDirs.add(p);
      save('mashu.notes.closed', [...notesState.closedDirs]);
      drawNotesTree();
      return;
    }

    const fileRow = ev.target.closest('[data-note-open]');
    if (fileRow) {
      root.querySelector('.notes-wrap')?.classList.remove('tree-drawer-open');
      openNote(fileRow.dataset.noteOpen);
      return;
    }

    if (ev.target.closest('#notesCrumb') && notesState.active) {
      openNoteModal('rename', notesState.active);
    }
  });

  // 预览区拖入图片也能上传插入
  $('#notesBody').addEventListener('dragover', (ev) => {
    if ([...(ev.dataTransfer?.items || [])].some((x) => x.kind === 'file')) {
      ev.preventDefault();
      $('#notesBody').classList.add('drag-over');
    }
  });
  $('#notesBody').addEventListener('dragleave', (ev) => {
    if (!ev.currentTarget.contains(ev.relatedTarget)) $('#notesBody').classList.remove('drag-over');
  });
  $('#notesBody').addEventListener('drop', (ev) => {
    $('#notesBody').classList.remove('drag-over');
    // CodeMirror 编辑区自己已处理 drop，这里处理阅读/空白区拖入
    if (ev.target.closest('.cm-editor')) return;
    const imgs = [...(ev.dataTransfer?.files || [])].filter((f) => (f.type || '').startsWith('image/') || IMG_RX.test(f.name));
    if (imgs.length) {
      ev.preventDefault();
      imgs.forEach((f) => uploadNoteImage(f));
    }
  });

  notesState.mounted = true;
  applyNotesModeUi();
}

function applyNotesModeUi() {
  const body = $('#notesBody');
  if (body) body.dataset.mode = notesState.mode;
  document.querySelectorAll('[data-note-mode]').forEach((b) => {
    const active = b.dataset.noteMode === notesState.mode;
    b.classList.toggle('active', active);
    b.setAttribute('aria-pressed', String(active));
  });
  const more = $('#view-notes .notes-more > summary');
  if (more) more.classList.toggle('active', notesState.mode === 'split');
  if (notesState.mode !== 'edit') drawNotePreview();
  if (notesState.mode !== 'read') setTimeout(() => notesState.editor?.focus(), 20);
}
function setNotesMode(mode) {
  if (!['edit', 'split', 'read'].includes(mode)) return;
  notesState.mode = mode;
  save('mashu.notes.mode', mode);
  applyNotesModeUi();
}
function toggleNotesMode() {
  setNotesMode(notesState.mode === 'read' ? 'edit' : 'read');
}

function updateNotesStatus(text, cls = '') {
  const el = $('#notesStatus');
  if (!el) return;
  el.textContent = text || '';
  el.className = `notes-status${cls ? ' ' + cls : ''}`;
}
function updateNotesTodoStat() {
  const el = $('#notesTodoStat');
  if (!el) return;
  const { total, done } = noteTodoStats(notesState.content);
  if (!total) { el.hidden = true; return; }
  el.hidden = false;
  el.textContent = `待办 ${done}/${total}`;
  el.classList.toggle('all-done', done === total);
}
function updateNotesCrumb() {
  const el = $('#notesCrumb');
  if (!el) return;
  if (!notesState.active) { el.innerHTML = '<span class="muted">未选择笔记</span>'; return; }
  const parts = notesState.active.split('/');
  const last = parts.pop();
  const dirHtml = parts.map((p) => `<span class="nc-dir">${esc(p)}</span><span class="nc-sep">/</span>`).join('');
  el.innerHTML = `${dirHtml}<span class="nc-name">${esc(last.replace(/\.md$/i, ''))}</span><span class="nc-ext">${esc(last.match(/\.[^.]+$/)?.[0] || '')}</span>`;
}
function updateNotesConflictBar() {
  const el = $('#notesConflict');
  if (el) el.hidden = !notesState.conflict;
}
function drawNotePreview() {
  const el = $('#notesPreview');
  if (!el) return;
  el.innerHTML = renderNoteMd(notesState.content, notesState.active);
}

function highlightMatch(text, q) {
  if (!q) return esc(text);
  const safe = esc(text);
  const rx = new RegExp(`(${q.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'ig');
  return safe.replace(rx, '<mark>$1</mark>');
}

function renderTreeNodes(nodes, depth = 0) {
  return (nodes || []).map((n) => {
    if (n.type === 'dir') {
      const open = !notesState.closedDirs.has(n.path);
      return `<div class="nt-dir-wrap">
        <div class="nt-row nt-dir" data-note-dir="${esc(n.path)}" style="--d:${depth}">
          <span class="nt-caret ${open ? 'open' : ''}">${icon('chev-r', 12)}</span>
          <span class="nt-ic">${icon(open ? 'folder-open' : 'folder', 14)}</span>
          <span class="nt-label">${esc(n.name)}</span>
          <span class="nt-acts">
            <button class="nt-btn" data-note-act="new-file" data-note-target="${esc(n.path)}" title="在此新建笔记">${icon('plus', 12)}</button>
            <button class="nt-btn" data-note-act="rename" data-note-target="${esc(n.path)}" title="重命名">${icon('pen', 11)}</button>
            <button class="nt-btn danger" data-note-act="delete" data-note-target="${esc(n.path)}" title="移入回收站">${icon('trash', 11)}</button>
          </span>
        </div>
        ${open ? `<div class="nt-children">${renderTreeNodes(n.children, depth + 1)}</div>` : ''}
      </div>`;
    }
    const active = notesState.active === n.path;
    const display = n.name.replace(/\.md$/i, '');
    return `<div class="nt-row nt-file ${active ? 'active' : ''}" data-note-open="${esc(n.path)}" style="--d:${depth}" title="${esc(n.path)}">
      <span class="nt-ic">${icon('doc', 14)}</span>
      <span class="nt-label">${esc(display)}</span>
      <span class="nt-acts">
        <button class="nt-btn" data-note-act="rename" data-note-target="${esc(n.path)}" title="重命名">${icon('pen', 11)}</button>
        <button class="nt-btn danger" data-note-act="delete" data-note-target="${esc(n.path)}" title="移入回收站">${icon('trash', 11)}</button>
      </span>
    </div>`;
  }).join('');
}

function drawNotesTree() {
  const el = $('#notesTree');
  if (!el) return;
  const q = notesState.query.trim();
  if (q && Array.isArray(notesState.matches)) {
    if (!notesState.matches.length) {
      el.innerHTML = `<div class="empty">没有匹配「${esc(q)}」的笔记</div>`;
      return;
    }
    el.innerHTML = `<div class="nt-search-list">${notesState.matches.map((m) => `
      <div class="nt-hit ${notesState.active === m.path ? 'active' : ''}" data-note-open="${esc(m.path)}">
        <div class="nt-hit-t">${icon('doc', 13)}<span>${highlightMatch(m.path.replace(/\.md$/i, ''), q)}</span></div>
        ${(m.snippets || []).map((s) => `<div class="nt-hit-s"><span class="nt-hit-ln">${s.line}</span>${highlightMatch(s.text, q)}</div>`).join('')}
      </div>`).join('')}</div>`;
    return;
  }
  const html = renderTreeNodes(notesState.tree, 0);
  el.innerHTML = html || `<div class="empty">还没有笔记<br><button class="btn small" style="margin-top:8px" data-note-act="new-file">新建第一篇笔记</button></div>`;
}

async function loadNotesTree({ query = '', silent = false } = {}) {
  try {
    const qs = query.trim() ? `?q=${encodeURIComponent(query.trim())}` : '';
    const d = await api(`/api/notes${qs}`);
    notesState.root = d.root || '';
    notesState.defaultFile = d.default || '待办.md';
    notesState.tree = d.tree || [];
    notesState.files = d.files || [];
    notesState.matches = d.matches ?? null;
    const sig = JSON.stringify([d.tree, d.matches, notesState.active]);
    if (!silent || sig !== notesState.treeSig) {
      notesState.treeSig = sig;
      drawNotesTree();
    }
    return d;
  } catch (e) {
    if (!silent) toast(`读取笔记目录失败：${e.message}`);
    return null;
  }
}

async function openNote(path, { preserveSelection = false } = {}) {
  if (!path) return;
  if (notesState.dirty && notesState.active && notesState.active !== path) {
    await saveNoteNow();
  }
  try {
    const d = await api(`/api/notes/file?path=${encodeURIComponent(path)}`);
    notesState.active = d.path;
    notesState.content = d.content ?? '';
    notesState.mtime = d.mtime;
    notesState.dirty = false;
    notesState.conflict = null;
    save('mashu.notes.file', d.path);
    notesState.editor?.setValue(notesState.content, { preserveSelection });
    updateNotesCrumb();
    updateNotesTodoStat();
    updateNotesConflictBar();
    updateNotesStatus('已保存');
    drawNotePreview();
    drawNotesTree();
  } catch (e) {
    toast(`打不开笔记：${e.message}`);
  }
}

function scheduleNoteSave() {
  clearTimeout(notesState.saveTimer);
  notesState.saveTimer = setTimeout(() => saveNoteNow(), 1000);
}

async function saveNoteNow({ force = false } = {}) {
  clearTimeout(notesState.saveTimer);
  if (!notesState.active) return;
  if (!notesState.dirty && !force) return;
  if (notesState.saving) { notesState.saveAgain = true; return; }
  notesState.saving = true;
  const path = notesState.active;
  const content = notesState.editor ? notesState.editor.getValue() : notesState.content;
  notesState.content = content;
  updateNotesStatus('保存中…');
  try {
    const res = await fetch(`/api/notes/file?path=${encodeURIComponent(path)}`, {
      method: 'PUT',
      headers: { 'X-Mashu-Token': TOKEN, 'Content-Type': 'application/json' },
      body: JSON.stringify({ content, mtime: notesState.mtime, force }),
    });
    const data = await res.json().catch(() => ({}));
    if (res.status === 409 && data.conflict) {
      notesState.conflict = { mtime: data.mtime, content: data.content };
      updateNotesConflictBar();
      updateNotesStatus('外部已修改', 'warn');
    } else if (!res.ok) {
      throw new Error(data.error || res.statusText);
    } else {
      notesState.mtime = data.mtime;
      notesState.conflict = null;
      updateNotesConflictBar();
      const curNow = notesState.editor ? notesState.editor.getValue() : notesState.content;
      if (curNow === content) {
        notesState.dirty = false;
        updateNotesStatus('已保存');
      } else {
        notesState.dirty = true;
        scheduleNoteSave();
      }
    }
  } catch (e) {
    updateNotesStatus('保存失败', 'err');
    toast(`保存失败：${e.message}`);
  } finally {
    notesState.saving = false;
    if (notesState.saveAgain) {
      notesState.saveAgain = false;
      saveNoteNow();
    }
  }
}

function toggleNoteTodo(lineIdx, checked) {
  const lines = String(notesState.content || '').split('\n');
  if (lineIdx < 0 || lineIdx >= lines.length) return;
  const nextLine = lines[lineIdx].replace(/^([ \t]*[-*+][ \t]+\[)[ xX](\])/, `$1${checked ? 'x' : ' '}$2`);
  if (nextLine === lines[lineIdx]) return;
  lines[lineIdx] = nextLine;
  const next = lines.join('\n');
  notesState.content = next;
  notesState.dirty = true;
  notesState.editor?.setValue(next, { preserveSelection: true });
  drawNotePreview();
  updateNotesTodoStat();
  saveNoteNow();
}

async function openWikilink(target) {
  const clean = String(target || '').split('#')[0].trim();
  if (!clean) return;
  const hit = resolveWikilink(clean, notesState.active);
  if (hit) return openNote(hit);
  // 像 Obsidian 一样：双链目标不存在时自动新建并打开
  const rel = clean.includes('/') ? clean : `${noteDirOf(notesState.active)}${clean}`;
  const path = /\.(md|markdown|txt)$/i.test(rel) ? rel : `${rel}.md`;
  try {
    const res = await api('/api/notes/op', { op: 'create', path, content: `# ${clean.split('/').pop()}\n\n` });
    await loadNotesTree({ query: notesState.query });
    await openNote(res.path);
    toast(`已创建笔记：${res.path}`);
  } catch (e) {
    toast(e.message);
  }
}

async function uploadNoteImage(file) {
  if (!notesState.active) return toast('请先打开一篇笔记');
  updateNotesStatus('上传图片中…');
  try {
    const res = await fetch('/api/notes/asset', {
      method: 'POST',
      headers: {
        'X-Mashu-Token': TOKEN,
        'Content-Type': file.type || 'application/octet-stream',
        'X-File-Name': encodeURIComponent(file.name || 'paste.png'),
      },
      body: file,
    });
    const data = await res.json().catch(() => ({}));
    if (!res.ok) throw new Error(data.error || res.statusText);
    const rel = noteRelImg(data.path, notesState.active);
    const snippet = `![](${rel})\n`;
    if (notesState.mode === 'read') {
      notesState.content = `${notesState.content.replace(/\n*$/, '')}\n\n${snippet}`;
      notesState.dirty = true;
      notesState.editor?.setValue(notesState.content, { preserveSelection: true });
    } else {
      notesState.editor?.insertText(snippet);
      notesState.content = notesState.editor ? notesState.editor.getValue() : notesState.content;
      notesState.dirty = true;
    }
    drawNotePreview();
    await saveNoteNow();
    toast('已插入图片');
  } catch (e) {
    updateNotesStatus('上传失败', 'err');
    toast(`图片上传失败：${e.message}`);
  }
}

function openNoteModal(op, target = '') {
  const isRename = op === 'rename';
  const isDir = op === 'mkdir';
  const title = isRename ? '重命名 / 移动' : (isDir ? '新建文件夹' : '新建笔记');
  const prefix = !isRename && target ? `${target.replace(/\/+$/, '')}/` : '';
  const initialVal = isRename ? target : prefix;
  const placeholder = isDir ? '例如：项目/想法' : '例如：周报.md（可带子目录，如 日记/2026-11-30）';
  openModal(`<div class="note-modal">
    <h3>${esc(title)}</h3>
    <input id="noteOpInput" type="text" value="${esc(initialVal)}" placeholder="${esc(placeholder)}" autocomplete="off">
    <div class="note-modal-acts">
      <button class="btn" data-close>取消</button>
      <button class="btn primary" id="noteOpConfirm">确定</button>
    </div>
  </div>`);
  const inp = $('#noteOpInput');
  setTimeout(() => {
    inp?.focus();
    if (isRename && inp) {
      const slash = initialVal.lastIndexOf('/');
      const dot = initialVal.lastIndexOf('.');
      inp.setSelectionRange(slash + 1, dot > slash ? dot : initialVal.length);
    } else if (inp) {
      inp.setSelectionRange(initialVal.length, initialVal.length);
    }
  }, 20);
  const submit = async () => {
    const val = (inp?.value || '').trim();
    if (!val) return toast('请输入名称');
    try {
      if (isRename) {
        if (notesState.dirty && notesState.active === target) await saveNoteNow();
        const res = await api('/api/notes/op', { op: 'rename', from: target, to: val });
        closeModal();
        if (notesState.active === target) {
          notesState.active = res.to;
          save('mashu.notes.file', res.to);
          updateNotesCrumb();
        } else if (notesState.active && notesState.active.startsWith(`${target}/`)) {
          notesState.active = `${res.to}${notesState.active.slice(target.length)}`;
          save('mashu.notes.file', notesState.active);
          updateNotesCrumb();
        }
        await loadNotesTree({ query: notesState.query });
        toast(`已改名为：${res.to}`);
      } else if (isDir) {
        const res = await api('/api/notes/op', { op: 'mkdir', path: val });
        closeModal();
        notesState.closedDirs.delete(res.path);
        await loadNotesTree({ query: notesState.query });
        toast(`已新建文件夹：${res.path}`);
      } else {
        const res = await api('/api/notes/op', { op: 'create', path: val });
        closeModal();
        await loadNotesTree({ query: notesState.query });
        await openNote(res.path);
        setNotesMode(notesState.mode === 'read' ? 'edit' : notesState.mode);
        toast(`已新建：${res.path}`);
      }
    } catch (e) {
      toast(e.message);
    }
  };
  $('#noteOpConfirm').onclick = submit;
  inp?.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); submit(); }
    if (ev.key === 'Escape') { ev.preventDefault(); closeModal(); }
  });
}

function deleteNoteTarget(path) {
  if (!path) return;
  openModal(`<div class="note-modal">
    <h3>移入回收站</h3>
    <p class="note-modal-desc">确定将 <code>${esc(path)}</code> 移到 <code>notes/.trash/</code> 吗？（不会永久删除）</p>
    <div class="note-modal-acts">
      <button class="btn" data-close>取消</button>
      <button class="btn danger" id="noteDelConfirm">移入回收站</button>
    </div>
  </div>`);
  $('#noteDelConfirm').onclick = async () => {
    closeModal();
    try {
      await api('/api/notes/op', { op: 'delete', path });
      const removedActive = notesState.active === path || notesState.active.startsWith(`${path}/`);
      if (removedActive) {
        clearTimeout(notesState.saveTimer);
        notesState.dirty = false;
        notesState.active = '';
        notesState.content = '';
        notesState.mtime = null;
      }
      const d = await loadNotesTree({ query: notesState.query });
      if (removedActive) {
        const next = (d?.files || []).find((f) => f.path === notesState.defaultFile)?.path || d?.files?.[0]?.path || '';
        if (next) await openNote(next);
        else {
          notesState.editor?.setValue('');
          updateNotesCrumb();
          updateNotesTodoStat();
          drawNotePreview();
        }
      }
      toast(`已移入回收站：${path}`);
    } catch (e) {
      toast(e.message);
    }
  };
}

async function pollNotesExternal() {
  if (!isViewVisible('notes') || document.hidden || notesState.polling) return;
  notesState.polling = true;
  try {
    if (notesState.active && !notesState.saving) {
      try {
        const url = `/api/notes/file?path=${encodeURIComponent(notesState.active)}${notesState.mtime != null ? `&if_mtime=${encodeURIComponent(notesState.mtime)}` : ''}`;
        const d = await api(url, undefined, 8000);
        if (!d.unchanged && typeof d.content === 'string') {
          if (!notesState.dirty) {
            notesState.content = d.content;
            notesState.mtime = d.mtime;
            notesState.conflict = null;
            notesState.editor?.setValue(d.content, { preserveSelection: true });
            drawNotePreview();
            updateNotesTodoStat();
            updateNotesConflictBar();
            updateNotesStatus('已同步外部修改');
          } else if (!notesState.conflict || notesState.conflict.mtime !== d.mtime) {
            notesState.conflict = { mtime: d.mtime, content: d.content };
            updateNotesConflictBar();
            updateNotesStatus('外部已修改', 'warn');
          }
        }
      } catch { /* 文件可能刚在外部被删除或改名，交给目录刷新处理 */ }
    }
    await loadNotesTree({ query: notesState.query, silent: true });
  } finally {
    notesState.polling = false;
  }
}

function startNotesPoll() {
  clearInterval(notesState.pollTimer);
  notesState.pollTimer = setInterval(pollNotesExternal, 2000);
}
function leaveNotesView() {
  clearInterval(notesState.pollTimer);
  notesState.pollTimer = null;
  if (notesState.dirty) saveNoteNow();
}

let notesEditorLoad;
async function renderNotes() {
  // 笔记第一次可见时才下载编辑器，弱网超时就用已有的纯文本编辑框。
  if (!notesState.mounted && NOTES_EDITOR_SRC && !window.MashuCM6) {
    notesEditorLoad ||= new Promise((resolve) => {
      const script = document.createElement('script');
      script.src = NOTES_EDITOR_SRC;
      const timer = setTimeout(resolve, 2500);
      script.onload = script.onerror = () => { clearTimeout(timer); resolve(); };
      document.head.appendChild(script);
    });
    await notesEditorLoad;
    if (!isViewVisible('notes')) return;
  }
  mountNotesView();
  applyNotesModeUi();
  const d = await loadNotesTree({ query: notesState.query });
  const files = d?.files || notesState.files || [];
  const exists = files.some((f) => f.path === notesState.active);
  if (!exists) {
    const pick = files.find((f) => f.path === notesState.defaultFile)?.path || files[0]?.path || '';
    if (pick) await openNote(pick);
    else { updateNotesCrumb(); drawNotePreview(); }
  } else if (notesState.mtime == null) {
    await openNote(notesState.active);
  } else {
    drawNotePreview();
  }
  startNotesPoll();
}

// ---------- 会话监控 ----------
let wallTimer = null;
let wallScreenRequest = 0;
let zoomCam = null;
const ROLE_CN = { assistant: '主脑', producer: '子脑', crew: '执行者' };
document.addEventListener('click', async (ev) => {
  const b = ev.target.closest('[data-gmrefresh],[data-ocrefresh]');
  if (!b) return;
  b.disabled = true;
  try {
    const d = await api('/api/camera', { action: b.dataset.ocrefresh !== undefined ? 'opencode-models' : 'gemini-models' });
    toast(d.result);
    await refresh();
    if (isViewVisible('accounts')) renderAccounts();
  } catch (e) { toast(e.message); } finally { b.disabled = false; }
});
// ---------- 模型池（#4 + #14）：预设管理、角色默认 + 各家账号与额度 ----------
let acctSection = 'presets';
let acctJob = loadJSON('mashu.acctjob', null);
       // 正在进行的网页登录：{ id, platform }
function cliAccts(prov) { return (state.cli_accounts || []).filter((a) => !prov || a.platform === prov); }
function acctName(a) { return a ? (a.label || a.email || a.id) + (a.kind === 'api' ? ' · API' : '') : ''; }
function acctQuota(a) {
  const q = a.quota || {};
  if (a.kind === 'api') return '<span>按量</span>';
  if (a.platform === 'gemini') {
    if (!geminiQuotaReal(q)) return '<span class="q-dim">额度未知</span>';
    const w = geminiPrimaryWindows(q);
    const stale = geminiAgeLabel(q.at, Boolean(a.error));
    const tip = geminiQuotaTip(q, a.error);
    if (w.h5 || w.wk) {
      const parts = [];
      if (w.h5) {
        const r = Math.round(w.h5.remaining * 100), u = 100 - r, cls = u > 85 ? 'hi' : u >= 70 ? 'mid' : '';
        parts.push(`<span class="q-item ${cls}" title="5 小时已用 ${u}%（剩 ${r}%）${w.h5.reset ? `，${resetText(w.h5.reset)}` : ''}">5h <b>${u}%</b></span>`);
      }
      if (w.wk) {
        const r = Math.round(w.wk.remaining * 100), u = 100 - r, cls = u > 85 ? 'hi' : u >= 70 ? 'mid' : '';
        parts.push(`<span class="q-item ${cls}" title="每周已用 ${u}%（剩 ${r}%）${w.wk.reset ? `，${resetText(w.wk.reset)}` : ''}">周 <b>${u}%</b></span>`);
      }
      return `<span class="q-gm-inline" title="${esc(tip)}">${parts.join('<span class="q-sep">·</span>')}${stale ? `<i class="q-rst">（${esc(stale)}）</i>` : ''}</span>`;
    }
    const r = Math.round(q.remaining * 100), u = 100 - r, cls = u > 85 ? 'hi' : u >= 70 ? 'mid' : '';
    return `<span class="q-item ${cls}" title="${esc(tip)}">已用 <b>${u}%</b>${q.low_model ? ` · ${esc(q.low_model)}` : ''}${stale ? `<i class="q-rst">（${esc(stale)}）</i>` : ''}</span>`;
  }
  const it = (label, w) => {
    if (!w || w.used_percentage == null) return '';
    const p = Math.round(Number(w.used_percentage)), cls = p >= 90 ? 'hi' : p >= 70 ? 'mid' : '';
    return `<span class="q-item ${cls}" title="已用 ${p}%${w.resets_at ? `，${resetText(w.resets_at)}` : ''}">${label} <b>${p}%</b></span>`;
  };
  const h = it('5h', q.five_hour) + it('周', q.seven_day);
  return h || '<span class="q-dim" title="用这个号跑过 Codex 会话后才有">等会话报上来</span>';
}
function acctRow(a) {
  const st = a.disabled ? 'off' : a.status;
  const tags = [a.default ? '<span class="ac-tag def">默认</span>' : '', a.active ? '<span class="ac-tag act" title="本机 agy 现在登录的是这个号（钥匙串）">本机当前</span>' : '',
    a.source === 'local' ? '<span class="ac-tag" title="本机自己的登录：Codex 和 ~/.codex 共用，不复制">本机</span>' : ''].join('');
  const btn = (act, label, title, cls = '') => `<button class="btn small ${cls}" data-acct-act="${act}" data-acct="${esc(a.id)}" title="${esc(title)}">${label}</button>`;
  return `<div class="ac-row ${a.disabled ? 'dim' : ''}">
    <span class="ac-id">${esc(a.id)}</span>
    <span class="ac-name" title="${esc(a.base_url || a.email || '')}">${esc(acctName(a))}${a.plan ? ` <i class="ac-plan">${esc(a.plan)}</i>` : ''}${tags}</span>
    <span class="ac-st acs-${esc(st || '')}" title="${esc(a.error || '')}">${esc(a.disabled ? '已禁用' : a.status_cn || a.status || '')}${a.error ? ' ⓘ' : ''}</span>
    <span class="ac-q">${acctQuota(a)}</span>
    <span class="ac-t" title="最近续期 / 体检">${a.last_refresh ? `续期 ${ago(a.last_refresh)}前` : ''}${a.last_check ? ` · 体检 ${ago(a.last_check)}前` : ''}</span>
    <span class="ac-acts">
      ${a.default || a.platform === 'gemini' ? '' : btn('default', '设为默认', '没指定号、额度又差不多时优先用它；左下角显示默认号的额度')}
      ${btn('check', '体检', a.platform === 'gemini' ? '不再主动查询：麻薯不起 agy、不续期、不查额度，只保留上次记下的值' : '读登录状态；池里的号超过 7 天没续期会用 RT 续一次')}
      ${a.platform === 'codex' && a.source !== 'local' && a.kind !== 'api' ? btn('relogin', '重新登录', '在这个号目录里重新跑 codex login（设备码）') : ''}
      ${a.platform === 'gemini' ? '' : btn(a.disabled ? 'enable' : 'disable', a.disabled ? '启用' : '禁用', a.disabled ? '重新参与自动选号' : '自动选号不再选它（指定了也会改为自动）')}
      ${btn('remove', '删除', a.source === 'local' && a.platform === 'codex' ? '只取消登记，不动 ~/.codex 里你自己的登录' : '删掉这个号的登录文件和记录', 'danger')}
    </span></div>`;
}
function acctJobHtml() {
  if (!acctJob || !acctJob.data) return '';
  const j = acctJob.data;
  const done = j.state === 'done', bad = j.state === 'failed' || j.state === 'cancelled';
  return `<div class="ac-job ${done ? 'ok' : bad ? 'bad' : ''}">
    <b>${j.platform === 'codex' ? 'Codex' : 'Gemini'} 登录</b>
    ${done ? `<span>${icon('check', 13)}已加好：${esc(j.result || '')}</span>` : bad ? `<span>${icon('x', 13)}${esc(j.error || '没完成')}</span>`
      : j.url ? `<span>在浏览器打开 <a href="${esc(j.url)}" target="_blank" rel="noopener">${esc(j.url.length > 60 ? j.url.slice(0, 60) + '…' : j.url)}</a>${j.code ? `，输入一次性码 <code class="ac-code">${esc(j.code)}</code>（15 分钟内有效）` : ''}，用要加的账号登录；完成后这里会自动变成「已加好」</span>`
      : '<span>正在准备登录链接…</span>'}
    ${done || bad ? '<button class="btn small" data-acct-jobclose>知道了</button>' : '<button class="btn small" data-acct-jobcancel>取消</button>'}
    ${j.output && !done && !j.url ? `<pre class="ac-out">${esc(j.output.slice(-600))}</pre>` : ''}</div>`;
}
function vendCard(id, title, sub, body, acts = '') {
  const key = `acct-platform:${id}`;
  return `<section class="vd-card" id="vd-${id}"><div class="vd-h"><b>${title}</b></div>
    ${body}${acts ? `<div class="ac-adds">${acts}</div>` : ''}
    <details class="chat-fold item-fold" data-dkey="${key}" ${detailsOpen(key)}>
      <summary>${icon('chev-r', 12)}平台说明</summary><div class="hint">${sub}</div>
    </details></section>`;
}
function quotaBars(rows) {
  return `<div class="vd-q">${rows.map(([label, pctUsed, tip]) => {
    if (pctUsed == null) return `<div class="vd-qr"><span>${esc(label)}</span><span class="q-dim vd-unk">${esc(tip || '未知')}</span></div>`;
    const p = Math.max(0, Math.min(100, Math.round(pctUsed))), cls = p > 85 ? 'hi' : p >= 70 ? 'mid' : '';
    return `<div class="vd-qr" title="${esc(tip || '')}"><span>${esc(label)}</span><i class="vd-bar ${cls}"><i style="width:${p}%"></i></i><b class="${cls}">已用 ${p}%</b><span class="q-dim">${esc(tip || '')}</span></div>`;
  }).join('')}</div>`;
}
function geminiQuotaBars(models) {
  return `<div class="vd-q">${models.map((m) => {
    if (m.remaining == null) return `<div class="vd-qr"><span>${esc(m.name)}</span><span class="q-dim vd-unk">额度未知</span></div>`;
    const r = Math.max(0, Math.min(100, Math.round(m.remaining * 100))), u = 100 - r;
    const cls = u > 85 ? 'hi' : u >= 70 ? 'mid' : '';
    const rst = m.reset ? resetText(m.reset) : '';
    const note = rst ? `剩 ${r}% · ${rst}` : `剩 ${r}%`;
    return `<div class="vd-qr" title="${esc(`${m.name}：已用 ${u}%（剩 ${r}%）${rst ? `，${rst}` : ''}`)}"><span>${esc(m.name)}</span><i class="vd-bar ${cls}"><i style="width:${u}%"></i></i><b class="${cls}">已用 ${u}%</b><span class="q-dim">${esc(note)}</span></div>`;
  }).join('')}</div>`;
}
function presetsSectionHtml() {
  const ps = presetsList();
  const rp = state.role_presets || {};
  const byId = Object.fromEntries(ps.map((p) => [p.id, p]));
  const rolesOf = (pid) => Object.keys(ROLE_CN).filter((r) => rp[r] === pid).map((r) => ROLE_CN[r]);
  const rows = ps.map((pr, idx) => {
    const rs = rolesOf(pr.id);
    const fb = pr.fallback ? byId[pr.fallback] : null;
    const pl = platOf(pr.cli);
    const account = pr.cli === 'codex' && pr.account ? cliAccts('codex').find((x) => x.id === pr.account) : null;
    const speed = { fast: '快速', standard: '标准' }[pr.speed] || 'CLI 默认';
    // 名称、配置和账号靠左对齐，手机上把操作放在独立的一行。
    return `<div class="pr-row">
      <div class="pr-main">
        <div class="pr-name">
          <b>${esc(pr.name)}</b>
          ${rs.length ? `<span class="pr-roles">默认 · ${esc(rs.join('、'))}</span>` : ''}
          ${!pl.ok ? `<span class="ac-tag bad" title="${esc(pl.reason || '')}">CLI 不可用</span>` : ''}
        </div>
        <dl class="pr-meta">
          <div class="pr-model"><dt>模型</dt><dd>${esc(PROV_CN[pr.cli] || pr.cli)} · ${esc(pr.model || 'CLI 默认')}</dd></div>
          <div><dt>思考</dt><dd>${esc(pr.effort || '默认')}</dd></div>
          ${['codex', 'claude'].includes(pr.cli) ? `<div><dt>速度</dt><dd>${esc(speed)}</dd></div>` : ''}
          ${pr.cli === 'claude' && pr.code_mode ? '<div><dt>Code</dt><dd>开启</dd></div>' : ''}
          ${pr.cli === 'codex' ? `<div class="pr-account"><dt>账号</dt><dd>${esc(acctName(account) || pr.account || '自动')}</dd></div>` : ''}
          ${fb ? `<div class="pr-account"><dt>备选</dt><dd>${esc(fb.name)}</dd></div>` : ''}
          ${pr.use ? `<div class="pr-use"><dt>适用场景</dt><dd>${esc(pr.use)}</dd></div>` : ''}
        </dl>
      </div>
      <div class="pr-controls">
        <div class="pr-ord">
          <button class="btn small ghost" data-preset-move="up" data-preset-id="${esc(pr.id)}" ${idx === 0 ? 'disabled' : ''} aria-label="上移${esc(pr.name)}" title="上移">↑</button>
          <button class="btn small ghost" data-preset-move="down" data-preset-id="${esc(pr.id)}" ${idx === ps.length - 1 ? 'disabled' : ''} aria-label="下移${esc(pr.name)}" title="下移">↓</button>
        </div>
        <div class="pr-acts">
          <button class="btn small" data-preset-edit="${esc(pr.id)}">编辑</button>
          <button class="btn small danger" data-preset-del="${esc(pr.id)}">删除</button>
        </div>
      </div>
    </div>`;
  }).join('');
  return `<section class="vd-card pr-card" id="vd-presets" aria-label="模型预设">
    <div class="pr-list">${rows || '<div class="hint">还没有预设：点右上角「新建预设」创建一个</div>'}</div>
  </section>`;
}
function roleDefaultsSectionHtml() {
  const ps = presetsList();
  const rp = state.role_presets || {};
  const nOver = Object.keys(state.prefs || {}).filter((k) => Object.keys(state.prefs[k] || {}).length).length;
  const pctLim = state.preset_fallback_pct ?? 95;
  const roleSel = (role) => `<label class="rp-item"><span>${ROLE_CN[role]}</span><select data-role-preset="${role}">
    <option value="">（CLI 默认）</option>
    ${ps.map((p) => `<option value="${esc(p.id)}" ${rp[role] === p.id ? 'selected' : ''}>${esc(p.name)}（${esc(PROV_CN[p.cli] || p.cli)}${p.model ? ` · ${esc(p.model)}` : ''}）</option>`).join('')}
  </select></label>`;
  return `<details class="chat-fold page-fold" id="vd-roles" data-dkey="acct-roles" ${detailsOpen('acct-roles')}>
    <summary>${icon('chev-r', 13)}角色默认设置</summary>
    <div class="vd-card">
    <div class="hint">各角色默认使用的预设。对话里单独改过的优先。开新会话时 CLI 不可用、号异常或额度 ≥ ${esc(String(pctLim))}% 时自动切换备选预设。</div>
    <div class="rp-grid">${Object.keys(ROLE_CN).map(roleSel).join('')}</div>
    <div class="df-acts">
      <label><input type="checkbox" id="dfClear"> 同时清除各对话单独设置${nOver ? `（现有 ${nOver} 个）` : ''}</label>
      <button class="btn primary" data-rolesave>${icon('check', 14)}保存并切换</button>
      <span class="hint-inline">空闲会话会在原窗格重开（对话不丢），忙的这一轮做完再切</span>
    </div>
    </div>
  </details>`;
}
function openPresetModal(editId = null) {
  const ps = presetsList();
  const cur = editId ? presetById(editId) : null;
  const pr = cur || { id: '', name: '', cli: 'claude', model: '', effort: '', account: '', code_mode: false, fallback: '' };
  const fbOpts = `<option value="">无备选</option>` + ps.filter((x) => x.id !== pr.id).map((x) => `<option value="${esc(x.id)}" ${x.id === pr.fallback ? 'selected' : ''}>${esc(x.name)}（${esc(PROV_CN[x.cli] || x.cli)}${x.model ? ` · ${esc(x.model)}` : ''}）</option>`).join('');
  openModal(`<h2>${cur ? '编辑预设' : '新建预设'}</h2><div class="form api-form acct-dialog">
    <label>预设名称<input id="prName" value="${esc(pr.name)}" placeholder="例如 Claude Opus · high 或 Codex 主力" autocomplete="off">${cur ? `<span class="hint">编号 <code>${esc(cur.id)}</code></span>` : ''}</label>
    <label>适用场景<textarea id="prUse" rows="2">\n${esc(pr.use || '')}</textarea><span class="hint">可选，最多 200 字</span></label>
    <label>CLI<select id="prCli">${provOpts(pr.cli)}</select></label>
    <label>模型<select id="prModel">${kickModelOpts(pr.cli, pr.model, pr.account)}</select></label>
    <label>思考程度<select id="prEffort"><option value="">默认</option>${(state.effort_choices || []).map((x) => `<option value="${esc(x)}" ${x === pr.effort ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select></label>
    <label id="prSpeedWrap" ${['codex', 'claude'].includes(pr.cli) ? '' : 'hidden'}>响应速度<select id="prSpeed"><option value="" ${!pr.speed ? 'selected' : ''}>CLI 默认</option><option value="standard" ${pr.speed === 'standard' ? 'selected' : ''}>标准</option><option value="fast" ${pr.speed === 'fast' ? 'selected' : ''}>快速</option></select><span class="hint">实际可用性由 CLI、模型和账号决定。</span></label>
    <label id="prAcctWrap" ${ACCT_PREF[pr.cli] && cliAccts(pr.cli).length ? '' : 'hidden'}>账号<select id="prAcct">${acctOpts(pr.cli, pr.account)}</select></label>
    <label id="prCodeWrap" ${pr.cli === 'claude' ? '' : 'hidden'}>Code Mode<select id="prCode"><option value="off" ${!pr.code_mode ? 'selected' : ''}>关闭</option><option value="on" ${pr.code_mode ? 'selected' : ''}>开启（开了用不了 Chrome 浏览器）</option></select></label>
    <label>备选预设<select id="prFallback">${fbOpts}</select></label>
    <p class="hint">CLI 不可用、指定号异常、或已知额度已用 ≥ ${esc(String(state.preset_fallback_pct ?? 95))}% 时，开新会话自动换备选（最多 3 跳，不改对话偏好）。</p>
    <div class="api-actions"><button class="btn" data-close>取消</button><button class="btn primary" id="prSave">保存</button></div>
  </div>`);
  $('#modalBox').classList.add('api-dialog');
  const syncCli = () => {
    const cli = $('#prCli').value;
    const hasAcct = !!(ACCT_PREF[cli] && cliAccts(cli).length);
    $('#prAcctWrap').hidden = !hasAcct;
    if (hasAcct) $('#prAcct').innerHTML = acctOpts(cli, '');
    $('#prModel').innerHTML = kickModelOpts(cli, '', hasAcct ? $('#prAcct').value : '');
    $('#prCodeWrap').hidden = cli !== 'claude';
    $('#prSpeedWrap').hidden = !['codex', 'claude'].includes(cli);
    if (cli !== 'claude') $('#prCode').value = 'off';
  };
  $('#prCli').onchange = syncCli;
  $('#prAcct').onchange = () => {
    const cli = $('#prCli').value, aid = $('#prAcct').value, m = $('#prModel');
    m.innerHTML = kickModelOpts(cli, modelsFor(cli, aid).includes(m.value) ? m.value : '', aid);
  };
  $('#prSave').onclick = async () => {
    const btn = $('#prSave'); btn.disabled = true;
    const cli = $('#prCli').value;
    try {
      const d = await api('/api/presets', {
        action: 'save',
        id: pr.id || '',
        name: $('#prName').value.trim(),
        use: $('#prUse').value,
        cli,
        model: $('#prModel').value,
        effort: $('#prEffort').value,
        speed: $('#prSpeedWrap').hidden ? '' : $('#prSpeed').value,
        account: !$('#prAcctWrap').hidden ? $('#prAcct').value : '',
        code_mode: cli === 'claude' && $('#prCode').value === 'on',
        fallback: $('#prFallback').value,
      });
      closeModal();
      if (d.result) toast(d.result);
      await acctRefresh();
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };
  $('#prName').focus();
}
function acctPageHtml() {
  const showingProviders = acctSection === 'providers';
  const header = `<div class="page-title"><h2>模型池</h2></div>
    <div class="acct-bar">
      <div class="seg acct-sections" role="group" aria-label="模型池分区">
        <button data-acct-section="presets" class="${showingProviders ? '' : 'active'}" aria-pressed="${!showingProviders}">预设</button>
        <button data-acct-section="providers" class="${showingProviders ? 'active' : ''}" aria-pressed="${showingProviders}">平台与账号</button>
      </div>
      ${showingProviders ? `<button class="btn small" data-acct-checkall title="马上给所有号体检一次（续期 + 查额度）">${icon('refresh', 13)}全部体检</button>`
        : `<button class="btn small primary" data-preset-new>${icon('plus', 13)}新建预设</button>`}
    </div><div id="acctJob">${acctJobHtml()}</div>`;
  if (!showingProviders) return `<div id="acctPage">${header}${presetsSectionHtml()}${roleDefaultsSectionHtml()}
    <details class="chat-fold page-fold" data-dkey="acct-preset-help" ${detailsOpen('acct-preset-help')}>
      <summary>${icon('chev-r', 13)}预设怎么用</summary>
      <p class="hint">把 CLI、模型、思考、账号和 Code Mode 存成预设，可在对话设置、新会话、新功能和开工卡里选用。指定备选预设后，新会话遇到 CLI、账号或额度问题时会自动尝试备选。</p>
    </details></div>`;

  // 1. 沿用各平台的账号入口和额度数据
  const L = state.limits || {}, V = state.vendors || {}, cl = L.claude || {}, oc = L.opencode || {};
  const ce = V.claude || {};
  const rst = (w) => (w && w.resets_at ? resetText(w.resets_at) : '');
  const claude = vendCard('claude', 'Claude', '用本机 claude 的登录（Claude 订阅）；麻薯不管 Claude 账号，要换号在终端里运行 claude 再 /login',
    `<div class="ac-row one"><span class="ac-id">本机</span><span class="ac-name">${esc(ce.email || '（没读到登录信息）')}${ce.org_type ? ` <i class="ac-plan">${esc(ce.org_type.replace(/^claude_/, ''))}</i>` : ''}</span>
      <span class="ac-st acs-ok">${ce.email ? '已登录' : ''}</span></div>
     ${quotaBars([['5 小时', cl.five_hour ? cl.five_hour.used_percentage : null, cl.five_hour ? rst(cl.five_hour) : '等受管会话的状态栏报上来'],
                  ['本周', cl.seven_day ? cl.seven_day.used_percentage : null, cl.seven_day ? rst(cl.seven_day) : '等受管会话的状态栏报上来']])}`);
  const cx = cliAccts('codex');
  const codex = vendCard('codex', 'Codex', '每个号一个独立的 CODEX_HOME，几个执行者可以同时用不同的号；本机号和 ~/.codex 共用登录（不复制，避免 RT 轮换掉登录）',
    (cx.length ? cx.map(acctRow).join('') : '<div class="hint">还没有 Codex 号：先「登记本机登录」，再加别的号</div>')
    + cx.filter((a) => a.quota && a.kind !== 'api').map((a) => (cx.length > 1 ? `<div class="vd-sub">${esc(acctName(a))}</div>` : '') + quotaBars([
      ['5 小时', a.quota.five_hour ? a.quota.five_hour.used_percentage : null, rst(a.quota.five_hour)],
      ['本周', a.quota.seven_day ? a.quota.seven_day.used_percentage : null, rst(a.quota.seven_day)]])).join(''),
    `<button class="btn small primary" data-acct-add="codex-api">${icon('plus', 13)}加 API 号</button>
     <button class="btn small primary" data-acct-add="codex-device" title="打开 OpenAI 的设备登录页，输入一次性码（码在点了以后才生成，15 分钟有效）">${icon('plus', 13)}加号（设备码）</button>
     <button class="btn small" data-acct-add="codex-browser" title="在本机浏览器里打开 OpenAI 登录页（codex login）">${icon('plus', 13)}加号（本机浏览器）</button>
     <button class="btn small" data-acct-add="codex-local" title="把 ~/.codex 里你自己的登录登记成默认号（只登记，不复制）">登记本机登录</button>`);
  const gm = cliAccts('gemini'), g = gm[0], gq = (g && g.quota) || {};
  const gmReal = geminiQuotaReal(gq);
  const gmAge = gmReal ? geminiAgeLabel(gq.at, Boolean(g && g.error)) : '';
  const gmBody = !g ? '<div class="hint">还没登记：点「登记 / 同步本机 agy 登录」</div>'
    : acctRow(g) + (gmReal && (gq.models || []).length
      ? `<details class="vd-models" data-dkey="acct-gemini-quota" ${detailsOpen('acct-gemini-quota')}><summary>各组剩余额度（${gq.models.length} 个窗口，最低的是 ${esc(gq.low_model || '')}${gmAge ? ` · ${esc(gmAge)}` : ''}）</summary>${geminiQuotaBars(gq.models)}</details>`
      : `<div class="hint">额度未知${g.error ? `（${esc(g.error)}）` : '（麻薯不再查 Gemini 额度，没有上次记下的数据）'}</div>`);
  const gemini = vendCard('gemini', 'Gemini（agy）', '只管本机 agy 当前登录的这一个号。麻薯已停用对 agy 的一切调用：不起 agy、不续期、不切号、不直连 Google，额度只显示上次手动登记时记下的值，不会自动刷新。要换号就自己在终端运行 agy 重新登录；麻薯不会替它切号',
    gmBody,
    `<button class="btn small" data-acct-add="gemini-local" title="把本机 agy 现在的登录（钥匙串）登记进来；已经登记过的会换成现在这个号">登记 / 同步本机 agy 登录</button>`);
  const opencode = vendCard('opencode', 'OpenCode', '按量付费，没有账号额度；提供方和密钥在 OpenCode 自己的配置里',
    oc.today != null || oc.week != null ? `<div class="vd-q"><div class="vd-qr"><span>今日花费</span><b class="vd-unk">$${Number(oc.today || 0).toFixed(2)}</b></div><div class="vd-qr"><span>本周花费</span><b class="vd-unk">$${Number(oc.week || 0).toFixed(2)}</b></div></div>`
      : `<div class="hint">${V.opencode && V.opencode.installed === false ? '没装 OpenCode' : '还没有花费数据'}</div>`);
  // 2. 未登记且无用量的平台放在可展开区，保留首次登记入口
  const cards = [
    [claude, Boolean(ce.email) || providerHasUsage('claude') || providerInUse('claude')],
    [codex, cx.length > 0 || providerHasUsage('codex') || providerInUse('codex')],
    [gemini, gm.length > 0 || providerHasUsage('gemini') || providerInUse('gemini')],
    [opencode, providerHasUsage('opencode') || providerInUse('opencode')],
  ];
  const used = cards.filter(([, visible]) => visible);
  const others = cards.filter(([, visible]) => !visible);
  const rules = `<ul class="vd-rules"><li><b>预设与备选</b>：优先级为「对话单改字段 &gt; 对话选的预设 &gt; 功能开工配置 &gt; 角色默认预设 &gt; CLI 默认」。开新会话时若 CLI 不可用、指定号异常或已知额度 ≥ ${esc(String(state.preset_fallback_pct ?? 95))}%，自动按备选链切换（最多 3 跳，不改对话偏好，恢复会话不换）。</li>
      <li><b>Codex 选号</b>：预设/对话指定的号 &gt; 自动（状态正常、没禁用、额度剩得最多；一样多时默认号优先）。API 号仅手动选择或设为默认时使用。只在新会话开工时选，会话中途不换号。</li>
      <li><b>体检</b>：Gemini 不再体检（不起 agy、不续期、不查额度，额度保留上次的值）；Codex 后台每 30 分钟一次读登录状态，麻薯自己持有的号超过 7 天没续期就续一次（本机号让 Codex 自己续）。</li>
      <li><b>凭据</b>：统一存在 <code>state/studio.json</code>（0600）与各号运行时目录里，页面和日志里不显示。</li></ul>`;
  // 3. 体检保持可直接操作，说明和刷新模型列表按需展开
  return `<div id="acctPage">${header}
    ${used.length ? `<div class="vd-grid">${used.map(([card]) => card).join('')}</div>` : '<div class="empty">还没有已配置或有用量的平台，可展开「其他平台」登记。</div>'}
    ${others.length ? `<details class="chat-fold page-fold" data-dkey="acct-other" ${detailsOpen('acct-other')}>
      <summary>${icon('chev-r', 13)}其他平台<span class="fold-count">${others.length}</span></summary>
      <div class="vd-grid">${others.map(([card]) => card).join('')}</div>
    </details>` : ''}
    <details class="chat-fold page-fold" data-dkey="acct-models" ${detailsOpen('acct-models')}>
      <summary>${icon('chev-r', 13)}模型列表刷新</summary>
      <div class="rp-refresh hint">
        <span><button class="btn small" data-gmrefresh>${icon('swap', 13)}刷新 Gemini 模型列表</button>（${state.gemini_models_cached ? '已缓存 agy models' : '内置兜底列表'}）</span>
        <span><button class="btn small" data-ocrefresh>${icon('swap', 13)}刷新 OpenCode 模型列表</button>（${(platOf('opencode').models || []).length} 个）</span>
      </div>
    </details>
    <details class="chat-fold page-fold" data-dkey="acct-rules" ${detailsOpen('acct-rules')}>
      <summary>${icon('chev-r', 13)}预设、选号与体检说明</summary>${rules}
    </details></div>`;
}
let acctPageLast = '';
function renderAccounts() {
  const el = $('#view-accounts');
  if (!el) return;
  acctPageLast = acctPageHtml();
  el.innerHTML = acctPageLast;
}
async function acctApi(body) {
  const d = await api('/api/accounts', body);
  if (d.result) toast(d.result);
  return d;
}
async function acctRefresh() {
  await refresh();
  if (isViewVisible('accounts')) renderAccounts();
}
async function acctPoll() {
  if (!acctJob) return;
  try {
    const d = await api('/api/accounts', { action: 'job', job: acctJob.id });
    acctJob.data = d.job;
  } catch (e) { acctJob.data = { platform: acctJob.platform, state: 'failed', error: e.message }; }
  localStorage.setItem('mashu.acctjob', JSON.stringify({ id: acctJob.id, platform: acctJob.platform }));
  const box = $('#acctJob');
  if (box) box.innerHTML = acctJobHtml();
  if (['done', 'failed', 'cancelled'].includes(acctJob.data.state)) { localStorage.removeItem('mashu.acctjob'); if (acctJob.data.state === 'done') acctRefresh(); return; }
  setTimeout(acctPoll, 2000);
}
if (acctJob) setTimeout(acctPoll, 1500);
async function acctStartJob(body, platform) {
  const d = await acctApi(body);
  acctJob = { id: d.job, platform, data: { platform, state: 'starting' } };
  const box = $('#acctJob');
  if (box) box.innerHTML = acctJobHtml();
  setTimeout(acctPoll, 800);
}
document.addEventListener('click', async (ev) => {
  const section = ev.target.closest('[data-acct-section]');
  if (section) {
    if (acctSection !== section.dataset.acctSection) {
      acctSection = section.dataset.acctSection;
      renderAccounts();
      $(`[data-acct-section="${acctSection}"]`).focus({ preventScroll: true });
    }
    return;
  }
  const pn = ev.target.closest('[data-preset-new]');
  if (pn) return openPresetModal(null);
  const pe = ev.target.closest('[data-preset-edit]');
  if (pe) return openPresetModal(pe.dataset.presetEdit);
  const pm = ev.target.closest('[data-preset-move]');
  if (pm) {
    pm.disabled = true;
    try { const d = await api('/api/presets', { action: 'move', id: pm.dataset.presetId, direction: pm.dataset.presetMove }); if (d.result) toast(d.result); await acctRefresh(); }
    catch (e) { toast(e.message); } finally { pm.disabled = false; }
    return;
  }
  const pd = ev.target.closest('[data-preset-del]');
  if (pd) {
    const pid = pd.dataset.presetDel, pr = presetById(pid);
    if (!pr) return;
    const refs = [];
    for (const r of Object.keys(ROLE_CN)) if ((state.role_presets || {})[r] === pid) refs.push(`${ROLE_CN[r]}默认`);
    for (const x of presetsList()) if (x.fallback === pid) refs.push(`预设「${x.name}」的备选`);
    const msg = refs.length ? `确定删除预设「${pr.name}」？\n\n以下引用会一并解除：${refs.join('、')}` : `确定删除预设「${pr.name}」？`;
    if (!window.confirm(msg)) return;
    pd.disabled = true;
    try { const d = await api('/api/presets', { action: 'delete', id: pid }); if (d.result) toast(d.result); await acctRefresh(); }
    catch (e) { toast(e.message); } finally { pd.disabled = false; }
    return;
  }
  const rs = ev.target.closest('[data-rolesave]');
  if (rs) {
    const role_presets = {};
    document.querySelectorAll('select[data-role-preset]').forEach((x) => { role_presets[x.dataset.rolePreset] = x.value; });
    rs.disabled = true;
    try {
      const d = await api('/api/presets', { action: 'set-roles', role_presets, clear: !!$('#dfClear')?.checked });
      if (d.result) toast(d.result);
      await acctRefresh();
    } catch (e) { toast(e.message); } finally { rs.disabled = false; }
    return;
  }
});
document.addEventListener('click', async (ev) => {
  const add = ev.target.closest('[data-acct-add]'), act = ev.target.closest('[data-acct-act]');
  const jc = ev.target.closest('[data-acct-jobcancel]'), jx = ev.target.closest('[data-acct-jobclose]'), ca = ev.target.closest('[data-acct-checkall]');
  if (!add && !act && !jc && !jx && !ca) return;
  const b = add || act || jc || jx || ca;
  if (jx) { acctJob = null; localStorage.removeItem('mashu.acctjob'); $('#acctJob').innerHTML = ''; return; }
  b.disabled = true;
  try {
    if (jc) { await acctApi({ action: 'cancel', job: acctJob && acctJob.id }); return; }
    if (ca) { b.textContent = '体检中…'; await acctApi({ action: 'check-all' }); await acctRefresh(); return; }
    if (add) {
      const k = add.dataset.acctAdd;
      if (k === 'codex-api') {
        openModal(`<h2>加 Codex API 号</h2><div class="form api-form acct-dialog"><label>名称<input id="apiName" autocomplete="off"></label><label>请求地址<input id="apiBase" placeholder="https://example.com/v1" autocomplete="off"></label><label>API key<input id="apiKey" type="password" autocomplete="off"></label><p class="hint">保存前会检查模型列表；使用此号按量计费。</p><div class="api-actions"><button class="btn" data-close>取消</button><button class="btn primary" id="apiSave">测试并保存</button></div></div>`);
        $('#modalBox').classList.add('api-dialog');
        $('#apiSave').onclick = async () => {
          const button = $('#apiSave'); button.disabled = true;
          try { await acctApi({ action: 'add-codex-api', name: $('#apiName').value, base_url: $('#apiBase').value, api_key: $('#apiKey').value }); closeModal(); await acctRefresh(); }
          catch (e) { toast(e.message); } finally { button.disabled = false; }
        };
        return;
      }
      if (k === 'codex-local' || k === 'gemini-local') { await acctApi({ action: 'import-local', platform: k.split('-')[0] }); await acctRefresh(); return; }
      if (k === 'codex-device' || k === 'codex-browser') return await acctStartJob({ action: 'add-codex', device: k === 'codex-device' }, 'codex');
    }
    if (act) {
      const a = act.dataset.acctAct, id = act.dataset.acct;
      if (a === 'remove' && !b.dataset.sure) { b.dataset.sure = '1'; b.textContent = '再点一次确认删除'; return; }
      if (a === 'relogin') return await acctStartJob({ action: 'relogin', id }, cliAccts().find((x) => x.id === id)?.platform || 'codex');
      if (a === 'check') b.textContent = '体检中…';
      await acctApi({ action: a, id });
      await acctRefresh();
    }
  } catch (e) { toast(e.message); } finally { b.disabled = false; }
});
// 对话 ⚙ / 开工卡里的「账号」下拉：只在这个平台的池里有号时出现
function acctOpts(prov, cur) {
  const list = cliAccts(prov);
  return `<option value="">自动选号</option>` + list.map((a) => `<option value="${esc(a.id)}" ${a.id === cur ? 'selected' : ''} ${a.disabled || a.status !== 'ok' ? 'disabled' : ''}>${esc(acctName(a))}${a.disabled ? '（已禁用）' : a.status !== 'ok' ? `（${esc(a.status_cn)}）` : ''}</option>`).join('');
}
function renderWall() {
  const el = $('#view-wall');
  const cams = state.cameras.filter((c) => c.state !== 'queued');
  // 1. 首屏显示会话状态和上下文，点会话可查看单个终端
  if (!$('#wallSessions')) el.innerHTML = `<div class="page-title"><h2>会话监控</h2></div>
    <div id="wallSessions" class="wall-sessions"></div>
    <details class="chat-fold page-fold" id="wallTerminals" data-dkey="wall-terminals" ${detailsOpen('wall-terminals')}>
      <summary>${icon('chev-r', 13)}实时终端</summary>
      <div class="wall" id="wallScreens"></div>
    </details>
    <details class="chat-fold page-fold" data-dkey="wall-config" ${detailsOpen('wall-config')}>
      <summary>${icon('chev-r', 13)}接管与配置</summary>
      <p class="hint">在终端运行 <code>tmux attach -t ${esc(state.tmux || 'mashu-studio')}</code>。麻薯在 <code>desk</code> 窗口，每个项目在对应的 <code>film-&lt;id&gt;</code> 窗口。Ctrl-b w 选窗口，Ctrl-b z 放大窗格，Ctrl-b d 退出接管。</p>
      <div class="cfg-acts">
        <button class="btn small" data-cfg-export title="导出 state/studio.json（可选是否带密钥）">${icon('arrow-d', 13)}导出配置</button>
        <button class="btn small" data-cfg-import title="导入配置包（先显示差异，确认后备份并写入）">${icon('upload', 13)}导入配置</button>
        <button class="btn small" data-view-go="accounts">${icon('gear', 13)}前往模型池</button>
      </div>
    </details>`;
  const list = $('#wallSessions');
  const status = cams.map((c) => `<button type="button" class="wall-session" data-zoom="${c.id}" title="查看终端">
    ${c.role === 'assistant' ? mashuAv('av sm', camLight(c)) : letterAv(c.name, 'av sm', camLight(c))}
    <span class="wall-session-name"><b>${esc(c.title)}</b><small>${esc([ROLE_CN[c.role], PROV_CN[c.provider] || c.provider].filter(Boolean).join(' · '))}</small></span>
    ${pill(camState(c))}<span class="wall-context" title="上下文用量">${pct(c.context_pct)}</span>${icon('arrow-ur', 13)}
  </button>`).join('') || '<div class="empty">没有在运行的会话</div>';
  if (list._html !== status) { list.innerHTML = status; list._html = status; }

  // 2. 终端列表仅在会话变化时重画，避免状态更新清空终端
  const screens = $('#wallScreens');
  const tiles = cams.map((c) => `<div class="tile"><button type="button" class="th" data-zoom="${c.id}">
    <span class="meta">${esc(c.title)}</span>${icon('arrow-ur', 13)}</button>
    <pre class="screen" id="scr-${c.id}"></pre></div>`).join('') || '<div class="empty">没有在运行的会话</div>';
  if (screens._html === tiles) return false;
  screens.innerHTML = tiles;
  screens._html = tiles;
  return true;
}
document.addEventListener('toggle', (ev) => {
  if (ev.target.id === 'wallTerminals') refreshScreens();
}, true);

function openExportModal() {
  openModal(`<h2>导出主配置</h2>
    <p class="hint">将 <code>state/studio.json</code> 里的设置、角色默认、账号清单、provider 与网页口令打包导出。</p>
    <div class="form cfg-form">
      <label class="cfg-chk"><input type="checkbox" id="cfgExpSecrets">
        <span><b>带密钥导出（口令加密）</b><small>包含账号凭据、API key、网页口令与本机 CLI 登录；不勾选则密钥一律替换成「已省略」，可直接发给同事。</small></span>
      </label>
      <div id="cfgExpSecretBox" hidden class="cfg-sec-box">
        <input type="password" id="cfgExpPass1" placeholder="设置加密口令（不进日志）" autocomplete="new-password">
        <input type="password" id="cfgExpPass2" placeholder="再输入一次确认口令" autocomplete="new-password">
        <div class="cfg-warn">${icon('alert', 14)}<span>Codex / Gemini 的 refresh_token 会轮换，导入新电脑后旧电脑上这些号要停用，否则两边会互相顶掉登录；导入新电脑后账号默认标为「已禁用」。</span></div>
      </div>
      <div class="cfg-m-acts"><button class="btn" data-close>取消</button><button class="btn primary" id="cfgExpGo">${icon('arrow-d', 14)}导出并下载</button></div>
    </div>`);
  const chk = $('#cfgExpSecrets'), box = $('#cfgExpSecretBox');
  chk.onchange = () => { box.hidden = !chk.checked; };
  $('#cfgExpGo').onclick = async () => {
    const ws = chk.checked, p1 = $('#cfgExpPass1').value, p2 = $('#cfgExpPass2').value;
    if (ws) {
      if (!p1) return toast('请输入加密口令');
      if (p1 !== p2) return toast('两次输入的口令不一致');
    }
    const btn = $('#cfgExpGo');
    btn.disabled = true;
    try {
      const d = await api('/api/config/export', { with_secrets: ws, passphrase: ws ? p1 : '' });
      const blob = new Blob([JSON.stringify(d.bundle, null, 2) + '\n'], { type: 'application/json' });
      const a = document.createElement('a');
      a.href = URL.createObjectURL(blob);
      a.download = d.filename || 'mashu-config.json';
      a.click();
      setTimeout(() => URL.revokeObjectURL(a.href), 1000);
      closeModal();
      toast(ws ? '已加密导出（导入新电脑后记得停用旧电脑上的同号）' : '已导出配置（密钥已省略）');
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };
}

function openImportModal() {
  openModal(`<h2>导入主配置</h2>
    <p class="hint">先选择配置包并预览差异，确认后再备份当前 <code>state/studio.json</code> 并写入。「已省略」的项不会覆盖本机已有值。</p>
    <div class="form cfg-form">
      <input type="file" id="cfgImpFile" accept=".json,application/json">
      <div id="cfgImpFileInfo" class="hint" hidden></div>
      <div id="cfgImpPassBox" hidden><input type="password" id="cfgImpPass" placeholder="输入解密口令" autocomplete="current-password"></div>
      <div id="cfgImpPreview" class="cfg-diff" hidden></div>
      <div class="cfg-m-acts">
        <button class="btn" data-close>取消</button>
        <button class="btn" id="cfgImpCheck" disabled>预览差异</button>
        <button class="btn primary" id="cfgImpApply" hidden>${icon('check', 14)}确认导入</button>
      </div>
    </div>`);
  $('#modalBox').classList.add('wide');
  let parsed = null;
  const resetPreview = () => { $('#cfgImpPreview').hidden = true; $('#cfgImpPreview').innerHTML = ''; $('#cfgImpApply').hidden = true; };
  $('#cfgImpPass').oninput = resetPreview;
  $('#cfgImpFile').onchange = async (ev) => {
    resetPreview();
    const f = ev.target.files && ev.target.files[0];
    if (!f) { parsed = null; $('#cfgImpCheck').disabled = true; $('#cfgImpFileInfo').hidden = true; return; }
    try {
      parsed = JSON.parse(await f.text());
    } catch {
      parsed = null;
      $('#cfgImpCheck').disabled = true;
      return toast('不是合法的 JSON 文件');
    }
    const enc = !!(parsed && parsed.encrypted);
    $('#cfgImpFileInfo').hidden = false;
    $('#cfgImpFileInfo').textContent = `${f.name} · ${enc ? '加密配置包（需口令解密）' : '明文配置包'}`;
    $('#cfgImpPassBox').hidden = !enc;
    $('#cfgImpCheck').disabled = false;
  };
  $('#cfgImpCheck').onclick = async () => {
    if (!parsed) return;
    const pw = parsed.encrypted ? $('#cfgImpPass').value : '';
    if (parsed.encrypted && !pw) return toast('请输入解密口令');
    const btn = $('#cfgImpCheck');
    btn.disabled = true;
    try {
      const d = await api('/api/config/import', { bundle: parsed, passphrase: pw, dry_run: true });
      const p = d.preview || {}, ch = p.changes || [], c = p.counts || {};
      const badge = { add: ['新增', 'ok'], update: ['覆盖', 'warn'], skip: ['跳过', 'dim'], write: ['本机CLI', 'warn'] };
      const rows = ch.map((x) => {
        const [lbl, cls] = badge[x.action] || [x.action, ''];
        return `<div class="cfg-diff-row"><span class="tag ${cls}">${esc(lbl)}</span><span class="cfg-diff-sec">${esc(x.section)}</span><span>${esc(x.summary)}</span></div>`;
      }).join('') || '<div class="hint">和当前配置一致，没有需要改动的内容。</div>';
      const warns = (p.warnings || []).map((w) => `<div class="cfg-warn">${icon('alert', 14)}<span>${esc(w)}</span></div>`).join('');
      $('#cfgImpPreview').innerHTML = `<div class="cfg-diff-sum">差异汇总：新增 ${c.add || 0} · 覆盖 ${c.update || 0} · 跳过 ${c.skip || 0}${c.write ? ` · 本机CLI ${c.write}` : ''}</div><div class="cfg-diff-list">${rows}</div>${warns}`;
      $('#cfgImpPreview').hidden = false;
      $('#cfgImpApply').hidden = false;
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };
  $('#cfgImpApply').onclick = async () => {
    if (!parsed) return;
    const pw = parsed.encrypted ? $('#cfgImpPass').value : '';
    const btn = $('#cfgImpApply');
    btn.disabled = true;
    try {
      const res = await api('/api/config/import', { bundle: parsed, passphrase: pw, confirm: true });
      const c = (res.preview && res.preview.counts) || {};
      closeModal();
      toast(`已导入主配置（新增 ${c.add || 0}，覆盖 ${c.update || 0}，写入前已备份）`);
      await refresh();
      renderWall();
    } catch (e) { toast(e.message); } finally { btn.disabled = false; }
  };
}
document.addEventListener('click', (ev) => {
  if (ev.target.closest('[data-cfg-export]')) return openExportModal();
  if (ev.target.closest('[data-cfg-import]')) return openImportModal();
});
async function refreshScreens() {
  clearTimeout(wallTimer);
  const request = ++wallScreenRequest;
  const zoomId = zoomCam;
  if (!zoomId && (!isViewVisible('wall') || !$('#wallTerminals')?.open)) return;
  const ids = zoomId ? [zoomId] : state.cameras.filter((c) => c.state !== 'queued').map((c) => c.id);
  if (!ids.length) return;
  await Promise.all(ids.map(async (id) => {
    try {
      const d = await api(`/api/screen?camera=${id}`);
      if (request !== wallScreenRequest) return;
      const el = document.getElementById(zoomId ? 'zoomScreen' : `scr-${id}`);
      if (el) { el.innerHTML = d.alive ? d.html : '<span style="color:#777">（会话已关闭）</span>'; if (!zoomId) el.scrollTop = el.scrollHeight; }
    } catch { /* 忽略 */ }
  }));
  if (request === wallScreenRequest) wallTimer = setTimeout(refreshScreens, 2000);
}
function zoom(id) {
  const c = state.cameras.find((x) => x.id === Number(id));
  if (!c) return;
  zoomCam = c.id;
  openModal(`<div style="display:flex;align-items:center;gap:10px;margin-bottom:10px"><b style="flex:1">${esc(c.title)}</b>
    <code>tmux attach -t ${esc(state.tmux)}</code><button class="btn" data-close>关闭</button></div><pre class="screen" id="zoomScreen"></pre>`);
  refreshScreens();
}

// ---------- 决策记录 ----------
async function renderDecisions() {
  const el = $('#view-decisions');
  let list = [];
  try { list = (await api('/api/decisions')).decisions; } catch (e) { toast(e.message); }
  const shown = decisionFilter === '全部' ? list : list.filter((d) => d.status === decisionFilter);
  el.innerHTML = `<h2>决策记录</h2>
    <div class="seg">${['待追认', '已执行', '已推翻', '已追认', '全部'].map((x) => `<button class="${x === decisionFilter ? 'active' : ''}" data-dfilter="${x}">${x}</button>`).join('')}</div>
    ${shown.map((d) => {
      const f = filmOf(d.film_id);
      return `<div class="dec"><div class="dh"><span class="tag ${d.status === '待追认' ? 'gold' : ''}">${esc(d.status)}</span>
        <b>${d.actor === 'assistant' ? '麻薯 · 主脑' : (d.actor === 'producer' ? '麻薯 · 子脑' : esc(d.actor_name))}</b>
        <span>${f ? esc(f.title) : ''}${d.seq_key ? ` #${esc(d.seq_key.split('-')[0])}` : ''}</span><span style="margin-left:auto">${timeText(d.ts)}</span></div>
        <div class="dt">${md(d.summary)}</div>${d.why ? `<div class="hint" style="margin:0">理由：${esc(d.why)}</div>` : ''}
        ${d.review_note ? `<div class="hint" style="margin:4px 0 0">我：${esc(d.review_note)}</div>` : ''}
        ${['待追认', '已执行'].includes(d.status) ? `<div class="acts" style="display:flex;gap:8px;margin-top:8px">
          ${d.status === '待追认' ? `<button class="btn primary" data-decide="${d.id}" data-status="已追认">追认</button>` : ''}
          <input class="dnote" data-dnote="${d.id}" placeholder="推翻的原因（可选）">
          <button class="btn danger" data-decide="${d.id}" data-status="已推翻">推翻</button></div>` : ''}</div>`;
    }).join('') || '<div class="empty">没有记录</div>'}
    <details class="chat-fold page-fold" data-dkey="dec-help" ${detailsOpen('dec-help')}>
      <summary>${icon('chev-r', 13)}决策记录说明</summary>
      <p class="hint">主脑和子脑的日常决定直接记为「已执行」，需要您拍板的记为「待追认」。点「推翻」会请麻薯安排补救，历史操作需另行回退。</p>
    </details>`;
}

// ---------- 资料库 ----------
let libSel = loadJSON('mashu.lib', null);
let libOpen = loadJSON('mashu.libOpen', {});     // 资料库各分区（麻薯 / 各项目）展开状态
let libData = null;
const ENTRY_LABEL = { producer: '子脑批准', assistant: '主脑批准', executive: '麻薯批准' };
function fileLabel(path) {
  const map = { 'README.md': '项目说明', 'playbook.json': '工作流', 'rules.md': '项目规则', 'producer-notes.md': '项目笔记',
    'check.sh': '检查脚本', 'hotspots.txt': '热点文件' };
  const parts = path.split('/');
  if ((parts[0] === 'features' || parts[0] === 'scenes') && parts.length > 2) {
    const docs = { 'state.json': '功能状态', 'sequence.json': '功能状态', 'acceptance.json': '验收标准', 'requirement.md': '需求',
      'design.md': '设计', 'review.md': '审查记录', 'release.md': '发布计划' };
    return `#${parts[1].split('-')[0]} · ${docs[parts[parts.length - 1]] || parts.slice(2).join('/')}`;
  }
  return map[path] || path.replace(/\.(md|json)$/, '');
}
// 行为模板按归属分：'' = 麻薯通用（playbooks/behaviors/），项目 id = 该项目 .mashu/playbooks/behaviors/
function libScope(root) { return /^(film|filmpb|filmbh):/.test(root || '') ? root.split(':')[1] : ''; }
function bhRoot(scope) { return scope ? `filmbh:${scope}` : 'behaviors'; }
function behaviorName(id, scope = '') {
  const b = libData && libData.behaviors && (libData.behaviors[scope] || {})[id];
  return (b ? b.title : ((state.behaviors || {})[scope] || {})[id]) || id;
}
function behaviorLinks(v, scope = '') {      // 阶段的 behavior 字段（一个 id 或列表）→ 跳到资料库里该项目「行为模板」的链接
  const ids = (typeof v === 'string' ? [v] : (Array.isArray(v) ? v : [])).filter(Boolean);
  return ids.map((id) => `<button class="chip link bh-link" data-open-lib="${esc(bhRoot(scope))}" data-path="${esc(id)}.md" title="行为模板 ${esc(id)}">${icon('book', 12)}${esc(behaviorName(id, scope))}</button>`).join('');
}
function renderPlaybook(pb, scope = '') {
  const stages = (pb.stages || []).map((d) => `<div class="pb-stage">
      <div class="pb-n">${d.id}</div>
      <div class="pb-body"><div class="pb-t">${esc(d.name)} <span class="k">${esc(d.plain || '')}</span>
        <span class="tag">${esc(roleName(d.role))}</span>${d.check ? '<span class="tag k-note">自动检查</span>' : ''}${d.require_ac ? '<span class="tag k-note">验收全过</span>' : ''}${d.writes === false ? '<span class="tag">只读</span>' : ''}${d.entry ? `<span class="tag k-${d.entry === 'executive' ? 'gate' : 'confirm'}">进入需${ENTRY_LABEL[d.entry]}</span>` : ''}</div>
        ${behaviorLinks(d.behavior, scope) ? `<div class="pb-do pb-bh"><b>行为模板</b>${behaviorLinks(d.behavior, scope)}</div>` : ''}
        <div class="pb-do"><b>做什么</b>${md(d.do || '')}</div><div class="pb-do"><b>退出条件</b>${md(d.exit || '')}</div></div></div>`).join('');
  const log = (pb.changelog || []).slice().reverse().map((c) => `<div class="op"><b>v${esc(c.version)}</b><span>${esc(c.ts || '')} · ${esc(c.by || '')}：${esc(c.note || '')}</span></div>`).join('');
  return `<div class="pb-head"><h2>${esc(pb.name || pb.id)} <span class="tag gold">v${esc(pb.version)}</span></h2>
      ${pb.summary ? `<p class="hint">${esc(pb.summary)}</p>` : ''}${pb.based_on ? `<p class="hint">基于模板「${esc(pb.based_on)}」</p>` : ''}</div>
    <div class="pb-flow">${(pb.stages || []).map((d) => `<span>${esc(d.name)}</span>`).join('<i>→</i>')}</div>
    ${stages}${log ? `<h3>变更记录</h3><div class="route">${log}</div>` : ''}`;
}
async function renderLibrary() {
  const el = $('#view-library');
  try { libData = await api('/api/library'); } catch (e) { return toast(e.message); }
  if (!libSel) libSel = { root: 'memory', path: 'index.md' };
  const label = (g, f) => (g.key === 'playbooks' || g.key.startsWith('filmpb:') ? f.path.replace('.json', '')
    : (g.key === 'memory' || g.key.startsWith('filmdocs:') ? f.path.replace(/\.md$/, '') : (f.title || fileLabel(f.path))));
  const group = (g) => `<div class="lib-group"><div class="lib-gt">${esc(g.title)}</div>
    ${g.files.map((f) => `<button class="lib-item ${libSel.root === g.key && libSel.path === f.path ? 'active' : ''}" data-lib-root="${esc(g.key)}" data-lib-path="${esc(f.path)}" title="${esc(f.path)}">
      ${esc(label(g, f))}</button>`).join('') || '<div class="hint">（空）</div>'}</div>`;
  // 按归属分区：麻薯一块、每个项目一块（各自文件夹里的东西），可折叠；当前打开的文件所在分区总是展开
  const cur = (libData.groups.find((g) => g.key === libSel.root) || {}).owner;
  const owners = libData.owners || [{ key: '', title: '资料' }];
  const nav = owners.map((o) => {
    const gs = libData.groups.filter((g) => (g.owner || '') === o.key);
    const open = libOpen[o.key] ?? (o.key === 'mashu' || o.key === cur);
    return `<div class="lib-owner ${open ? 'open' : ''}"><button class="lib-ot" data-lib-owner="${esc(o.key)}" title="${esc(o.path || '')}">
      <span class="caret ${open ? 'open' : ''}">${icon('chev-r', 11)}</span><b>${esc(o.title)}</b><span class="k">${gs.reduce((n, g) => n + g.files.length, 0)}</span></button>
      <div class="lib-ob">${o.path ? `<div class="lib-op">${esc(o.path.replace(/^\/Users\/[^/]+/, '~'))}</div>` : ''}${gs.map(group).join('')}</div></div>`;
  }).join('');
  el.innerHTML = `<div class="lib"><nav class="lib-nav">${nav}</nav><article class="lib-view" id="libView"><div class="hint">加载中…</div></article></div>`;
  showLibFile();
}
async function showLibFile() {
  const v = $('#libView');
  if (!v || !libSel) return;
  try {
    const d = await api(`/api/file?root=${encodeURIComponent(libSel.root)}&path=${encodeURIComponent(libSel.path)}`);
    let body;
    if (d.path.endsWith('.json')) {
      let obj = null;
      try { obj = JSON.parse(d.text); } catch { /* 原样显示 */ }
      body = obj && obj.stages ? renderPlaybook(obj, libScope(libSel.root)) : `<pre><code>${esc(d.text)}</code></pre>`;
    } else body = `<div class="doc-body plain">${md(d.text)}</div>`;
    const grp = libData.groups.find((g) => g.key === libSel.root) || {};
    const where = [((libData.owners || []).find((o) => o.key === grp.owner) || {}).title, grp.title].filter(Boolean).join(' · ');
    const bh = (libSel.root === 'behaviors' || libSel.root.startsWith('filmbh:')) && d.path !== 'README.md'
      ? ((libData.behaviors || {})[libScope(libSel.root)] || {})[d.path.replace(/\.md$/, '')] : null;
    const used = bh ? `<div class="bh-used"><b>被这些工作流阶段使用</b>${bh.used.map((u) => `<button class="chip link" data-open-lib="${esc(u.root)}" data-path="${esc(u.path)}">${icon('refresh', 12)}${esc(u.name)} · ${esc(u.stage)}. ${esc(u.stage_name)}</button>`).join('') || '<span class="k">还没有工作流阶段引用</span>'}</div>` : '';
    v.innerHTML = `<div class="hint path">${esc(where)} / ${esc(d.path)}</div>${used}${body}
      <p class="hint" style="margin-top:14px">资料由主脑、子脑和执行者维护。想改什么，在主对话里告诉麻薯。</p>`;
  } catch (e) { v.innerHTML = `<div class="hint">${esc(e.message)}</div>`; }
}
function openLib(root, path) { libSel = { root, path }; save('mashu.lib', libSel); setView('library'); }

// ---------- 用量 ----------
async function renderBudget() {
  const el = $('#view-budget');
  let d;
  try { d = await api('/api/budget'); } catch (e) { toast(e.message); return; }
  const cost = (x) => (x == null ? '未知' : `$${Number(x).toFixed(2)}`);
  const titleOf = (id) => (filmOf(id) ? filmOf(id).title : id);
  el.innerHTML = `<h2>用量</h2>
    ${d.priced ? '' : '<p class="hint">配置模型单价（prices）后可显示预估费用。</p>'}
    <h3>今天 · 按项目</h3>
    <div class="si-table-wrap"><table><tr><th>项目</th><th>角色</th><th class="num">输入</th><th class="num">输出</th><th class="num">缓存读</th><th class="num">缓存写</th><th class="num">费用</th></tr>
    ${d.by_film.map((r) => `<tr><td>${esc(titleOf(r.film_id))}</td><td>${esc(LEVEL[r.role] || r.role)}</td><td class="num">${num(r.tin)}</td><td class="num">${num(r.tout)}</td><td class="num">${num(r.cr)}</td><td class="num">${num(r.cw)}</td><td class="num">${cost(r.cost)}</td></tr>`).join('') || '<tr><td colspan="7" class="hint">今天还没有用量</td></tr>'}</table></div>
    <h3>按天</h3>
    <div class="si-table-wrap"><table><tr><th>日期</th><th class="num">输入</th><th class="num">输出</th><th class="num">缓存读</th><th class="num">缓存写</th><th class="num">费用</th></tr>
    ${d.by_day.map((r) => `<tr><td>${esc(r.day)}</td><td class="num">${num(r.tin)}</td><td class="num">${num(r.tout)}</td><td class="num">${num(r.cr)}</td><td class="num">${num(r.cw)}</td><td class="num">${cost(r.cost)}</td></tr>`).join('')}</table></div>
    <details class="chat-fold page-fold" data-dkey="budget-sessions" ${detailsOpen('budget-sessions')}>
    <summary>${icon('chev-r', 13)}会话用量（最近 60 个）</summary>
    <div class="si-table-wrap"><table><tr><th>会话名</th><th>身份</th><th>项目 / 功能</th><th>状态</th><th class="num">上下文</th><th class="num">累计 token</th><th class="num">费用</th></tr>
    ${d.cameras.map((c) => `<tr><td>${esc(c.name)}</td><td>${esc(roleName(c.crew_role) || LEVEL[c.role])}</td><td>${esc(c.film_id ? titleOf(c.film_id) : '—')} ${esc(c.seq_key || '')}</td><td>${esc(c.state)}</td>
      <td class="num">${pct(c.context_pct)}</td><td class="num">${num((c.tokens_in || 0) + (c.tokens_out || 0) + (c.cache_read || 0) + (c.cache_write || 0))}</td><td class="num">${cost(c.cost)}</td></tr>`).join('')}</table></div>
    </details>
    <details class="chat-fold page-fold" data-dkey="budget-help" ${detailsOpen('budget-help')}>
      <summary>${icon('chev-r', 13)}用量统计说明</summary>
      <p class="hint">Token 来自每轮结束时读取的会话记录。模型单价在 <code>state/studio.json</code> 的 <code>prices</code> 中配置。</p>
    </details>`;
}

// ---------- 自迭代 ----------
let siDay = '';
let siStage = '';    // #55 闭环看板：按阶段 / 范围筛选
let siScope = '';
const SI_STAGES = ['待定', '待挂号', '待落实', '待守护', '已落实', '验效中', '生效', '复发', '未见效', '看不出', '已关闭'];
const SI_STAGE_HINT = { 待定: '等主脑或用户决定', 待挂号: '采纳了但没挂功能号 / 提交号', 待落实: '功能没做完 / 没合回 / 没上线', 待守护: '上线了但没有守护（测试 / hook / 检查脚本）',
  已落实: '上线且有守护，等验效', 验效中: '验效在算', 生效: '问题下降了', 复发: '问题回来了，已并回原条目', 未见效: '没降下来', 看不出: '样本不足', 已关闭: '不采纳 / 过时' };
// 闭环看板：所有待定 + 近 30 天的条目按阶段分栏，可按范围筛选；主脑一周内决定的条目带「推翻」
function siBoardHtml(d) {
  const board = d.board || [];
  if (!board.length) return '';
  const counts = d.stage_counts || {};
  const weekAgo = Date.now() - 7 * 86400 * 1000;
  const scopes = d.scopes || [];
  const shown = board.filter((x) => (!siScope || (x.scope || '麻薯') === siScope) && (siStage ? x.stage === siStage : x.stage !== '已关闭'));
  const cols = SI_STAGES.filter((st) => shown.some((x) => x.stage === st));
  const card = (x) => {
    const brainMade = ['采纳', '不采纳', '已覆盖', '过时'].includes(x.status) && x.decided_by && !String(x.decided_by).startsWith('用户') && Date.parse(x.decided_at || '') > weekAgo;
    const link = x.feature || (x.commit_sha ? x.commit_sha.slice(0, 8) : '');
    return `<div class="si-card"><div class="dh"><b>#${x.id}</b>${x.recur_count ? `<span class="tag gold">复发 ×${x.recur_count}</span>` : ''}
        <span class="tag">${esc(x.scope || '麻薯')}</span>${x.route ? `<span class="tag ${x.route === '用户' ? 'gold' : ''}">${esc(x.route)}</span>` : ''}${x.priority ? `<span class="tag">${esc(x.priority)}</span>` : ''}</div>
      <div class="dt">${esc((x.title || '').replace(/^复发 ×\d+ /, ''))}</div>
      ${link || x.guard || x.guard_note ? `<div class="hint" style="margin:2px 0">${link ? `挂号 ${esc(link)}` : ''}${x.guard ? ` · 守护 ${esc(x.guard)}${x.guard_state ? `（${esc(x.guard_state)}）` : ''}` : (x.guard_note ? ' · 人工确认' : '')}</div>` : ''}
      ${x.review ? `<div class="hint" style="margin:2px 0">复核：${esc(x.review)}</div>` : ''}
      ${x.decided_by ? `<div class="hint" style="margin:2px 0">${esc(x.decided_by)}：${esc(x.status)}${x.note ? ` · ${esc(x.note).slice(0, 60)}` : ''}</div>` : ''}
      ${brainMade ? `<button class="btn" data-overturn="${x.id}">推翻</button>` : ''}</div>`;
  };
  const wk = d.weekly || {};
  const wkLine = wk.card ? `上一张周卡 #${wk.card.id}（${wk.card.status === 'open' ? '等你回答' : '已回答'}）· ` : '';
  const led = d.ledger || {};
  const rg = d.regress || {};
  const lastRg = (rg.last && rg.last.results) || [];
  return `<h3>闭环看板<span class="fold-count">${board.filter((x) => x.stage !== '已关闭').length}</span></h3>
    <div class="si-chips" role="group" aria-label="按阶段筛选">${['', ...SI_STAGES].map((st) => `<button class="chip ${siStage === st ? 'active' : ''}" data-sistage="${esc(st)}" title="${esc(SI_STAGE_HINT[st] || '除「已关闭」外全部')}">${st || '全部'}${st && counts[st] ? ` ${counts[st]}` : ''}</button>`).join('')}</div>
    ${scopes.length > 1 ? `<div class="si-chips" role="group" aria-label="按范围筛选">${['', ...scopes].map((sc) => `<button class="chip ${siScope === sc ? 'active' : ''}" data-siscope="${esc(sc)}">${sc || '全部范围'}</button>`).join('')}</div>` : ''}
    <div class="hint">${wkLine}${wk.next ? `下一张周卡 ${esc(wk.next)}（每周一张多题卡，主脑处理的列在末尾）` : ''}</div>
    ${cols.length ? `<div class="si-board">${cols.map((st) => `<div class="si-col"><div class="si-col-h"><b>${st}</b><span class="k">${shown.filter((x) => x.stage === st).length}</span></div>
        <div class="hint">${esc(SI_STAGE_HINT[st] || '')}</div>${shown.filter((x) => x.stage === st).slice(0, 30).map(card).join('')}</div>`).join('')}</div>` : '<div class="hint">这个筛选下没有条目</div>'}
    <details class="chat-fold page-fold" data-dkey="si-ledger" ${detailsOpen('si-ledger')}>
      <summary>${icon('chev-r', 13)}规则台账与回归场景</summary>
      <div class="hint">规则 ${led.total || 0} 条：${(led.by_category || []).map((c) => `${esc(c.category)} ${c.n}（可测 ${c.m || 0}，有守护 ${c.g || 0}）`).join(' · ') || '无'}
        ${led.caps && led.caps.rules_items ? ` · 守则上限 ${led.caps.rules_items.count}/${led.caps.rules_items.limit}${led.caps.rules_items.over ? '（超了：新规则要先删一条）' : ''}` : ''}</div>
      ${(led.stale || []).length ? `<div class="si-row"><span>久没触发</span><div>${(led.stale || []).slice(0, 8).map((r) => `<div>${esc(r.file)}：${esc((r.text || '').slice(0, 80))}</div>`).join('')}</div></div>` : ''}
      <div class="hint">回归场景 ${((rg.scenes) || []).length} 个（每个连跑 3 次都要通过）：${(rg.scenes || []).map((sc) => { const r = lastRg.find((y) => y.id === sc.id); return `${esc(sc.id)} ${r ? (r.ok ? '通过' : '<b>失败</b>') : '未跑'}`; }).join(' · ') || '无'}</div>
    </details>`;
}
// ---------- #23 定时任务（借鉴 Orca automations）----------
let schDelArm = '';
function schTargets() {
  const out = [['boss', '主脑']];
  for (const f of state.films || []) {
    const bs = botsOf(f);
    if (bs.length > 1) for (const b of bs) out.push([b.is_default ? f.id : `${f.id}@${b.id}`, `${f.title} · ${b.name}`]);
    else out.push([f.id, `${f.title} · 子脑`]);
    for (const s of f.sequences || []) if (!s.done) out.push([seqCh(f, s), `${f.title} #${s.num} ${s.title || ''} · 执行者`]);
  }
  return out;
}
function schToLabel(to) { const t = schTargets().find(([v]) => v === to); return t ? t[1] : to; }
async function renderSchedules() {
  const el = $('#view-schedules');
  let d;
  try { d = await api('/api/schedules'); } catch (e) { toast(e.message); return; }
  const ST = { sent: ['已投递', 'si-ok'], skipped_precheck: ['检查没过，跳过', ''], missed: ['错过', 'gold'], error: ['出错', 'gold'] };
  const when = (x) => x.replace(/^weekdays /, '工作日 ').replace(/^daily /, '每天 ').replace(/^weekly /, '每周 ').replace(/^hourly$/, '每小时整点');
  const card = (x) => `<div class="dec sch ${x.enabled ? '' : 'off'}"><div class="dh">
      <span class="tag ${x.enabled ? 'si-ok' : ''}">${x.enabled ? '启用中' : '停用'}</span><b>${esc(x.name)}</b><code>${esc(x.id)}</code>
      <span class="tag">${icon('clock', 11)}${esc(when(x.when))}</span><span>→ ${esc(schToLabel(x.to))}</span>
      ${x.next ? `<span class="k">下次 ${esc(x.next.replace('T', ' '))}</span>` : ''}
      ${x.last_status ? `<span class="tag ${(ST[x.last_status] || [])[1] || ''}">上次：${esc((ST[x.last_status] || [x.last_status])[0])}</span>` : ''}
      ${x.running ? '<span class="tag gold">检查中…</span>' : ''}
      <span class="si-target"><button class="btn" data-sch-act="${x.enabled ? 'disable' : 'enable'}" data-id="${esc(x.id)}">${x.enabled ? '停用' : '启用'}</button>
        <button class="btn" data-sch-act="run" data-id="${esc(x.id)}">立即运行</button>
        <button class="btn${schDelArm === x.id ? ' danger' : ''}" data-sch-act="rm" data-id="${esc(x.id)}">${schDelArm === x.id ? '再点一次删除' : '删除'}</button></span></div>
      <div class="dt">${md(x.prompt)}</div>
      ${x.precheck ? `<div class="si-row"><span>先检查</span><div><code>${esc(x.precheck)}</code> <span class="k">退出码 0 才投递；在${x.to === 'boss' ? '麻薯数据目录' : '项目目录'}里跑，60 秒超时</span></div></div>` : ''}
      ${(x.history || []).length ? `<details class="sch-hist"><summary>最近 ${x.history.length} 次</summary>${x.history.map((h) => `<div class="hint">${esc((h.at || '').slice(0, 16).replace('T', ' '))} · ${esc((ST[h.status] || [h.status])[0])}${h.slot ? ` · 计划 ${esc(h.slot.replace('T', ' '))}` : ''}${h.detail ? ` · ${esc(h.detail)}` : ''}</div>`).join('')}</details>` : ''}
    </div>`;
  el.innerHTML = `<h2>定时任务</h2>
    ${(d.schedules || []).map(card).join('') || '<div class="kv"><span class="k">还没有定时任务</span></div>'}
    <details class="chat-fold page-fold" data-dkey="schedule-new" ${detailsOpen('schedule-new')}>
    <summary>${icon('chev-r', 13)}新建定时任务</summary>
    <div class="sch-form">
      <label>编号<input id="schId" placeholder="小写字母数字和 -，如 morning-triage"></label>
      <label>名称<input id="schName" placeholder="工作日早上分拣"></label>
      <label>时间<input id="schWhen" placeholder="weekdays 09:00">
        <span class="chips">${['hourly', 'daily 09:00', 'weekdays 09:00', 'weekly mon 10:00', '*/30 9-18 * * 1-5'].map((w) => `<button class="chip" data-sch-when="${esc(w)}">${esc(w)}</button>`).join('')}</span></label>
      <label>发给<select id="schTo">${schTargets().map(([v, t]) => `<option value="${esc(v)}">${esc(t)}</option>`).join('')}</select></label>
      <label class="wide">要说的话<textarea id="schPrompt" rows="3" placeholder="看一遍收件箱，把过时的卡片结掉，有要用户拍板的汇总成一条"></textarea></label>
      <label class="wide">先检查（可选）<input id="schPre" placeholder="git log --since=1.day --oneline | grep -q ."></label>
      <label>宽限分钟<input id="schGrace" type="number" min="1" max="1440" value="30"></label>
      <label class="chk"><input id="schOn" type="checkbox"> 建好就启用</label>
      <div class="wide"><button class="btn primary" id="schAdd">新建定时任务</button></div>
    </div></details>
    <details class="chat-fold page-fold" data-dkey="schedule-help" ${detailsOpen('schedule-help')}>
      <summary>${icon('chev-r', 13)}投递与补跑规则</summary>
      <p class="hint">到点把消息投给指定会话，并自动启动未运行的会话。设置检查命令后，退出码为 0 才投递。新建默认停用。服务恢复后在宽限时间内补跑，超时记为「错过」。命令行：<code>mashu schedule</code>。</p>
    </details>`;
}
document.addEventListener('click', async (ev) => {
  const w = ev.target.closest('[data-sch-when]');
  if (w) { $('#schWhen').value = w.dataset.schWhen; return; }
  const b = ev.target.closest('[data-sch-act],#schAdd');
  if (!b) return;
  let body;
  if (b.id === 'schAdd') {
    body = { action: 'add', id: $('#schId').value.trim(), name: $('#schName').value.trim(), when: $('#schWhen').value.trim(), to: $('#schTo').value,
      prompt: $('#schPrompt').value.trim(), precheck: $('#schPre').value.trim(), grace_minutes: Number($('#schGrace').value) || 30, enabled: $('#schOn').checked };
  } else {
    const act = b.dataset.schAct;
    if (act === 'rm' && schDelArm !== b.dataset.id) { schDelArm = b.dataset.id; renderSchedules(); return; }
    schDelArm = '';
    body = { action: act, id: b.dataset.id };
  }
  b.disabled = true;
  try { const r = await api('/api/schedule', body); toast(r.result || '好了'); renderSchedules(); } catch (e) { toast(e.message); b.disabled = false; }
});
async function renderSelfIter() {
  const el = $('#view-selfiter');
  let d;
  try { d = await api('/api/self-iterate' + (siDay ? `?day=${encodeURIComponent(siDay)}` : '')); } catch (e) { toast(e.message); return; }
  const ST_CLS = { 待定: 'gold', 采纳: 'si-ok', 不采纳: '', 已覆盖: 'si-ok', 过时: '' };
  const RUN = { ok: '完成', failed: '失败', skipped: '没活动，跳过', running: '进行中' };
  // 1. 建议先展示标题和改法，依据及验证记录按需展开
  const item = (x) => {
    const detailKey = `si-item:${x.id}`;
    return `<div class="dec"><div class="dh"><span class="tag ${ST_CLS[x.status] || ''}">${esc(x.status)}</span>
      <b>#${x.id}</b>${x.section === 'suggestion' ? `<span class="tag">${esc(x.area)}</span>` : ''}${x.priority ? `<span class="tag">优先级 ${esc(x.priority)}</span>` : ''}${x.source && x.source !== '日报' ? `<span class="tag gold">${esc(x.source)}</span>` : ''}
      <span class="si-target">${esc(x.target || '')}</span></div>
      <div class="dt"><b>${esc(x.title)}</b></div>
      ${x.change ? `<div class="si-row"><span>改法</span><div>${md(x.change)}</div></div>` : ''}
      ${x.evidence || x.signal_text || x.note || x.decided_by ? `<details class="chat-fold item-fold" data-dkey="${esc(detailKey)}" ${detailsOpen(detailKey)}>
        <summary>${icon('chev-r', 12)}依据与记录</summary>
        ${x.evidence ? `<div class="si-row"><span>依据</span><div>${md(x.evidence)}</div></div>` : ''}
        ${x.signal_text ? `<div class="si-row"><span>生效信号</span><div><code>${esc(x.signal_text)}</code></div></div>` : ''}
        ${x.note || x.decided_by ? `<div class="hint" style="margin:4px 0 0">${esc(x.decided_by || '')}${x.note ? `：${esc(x.note)}` : ''}</div>` : ''}
      </details>` : ''}</div>`;
  };
  const items = d.items || [];
  const sugg = items.filter((x) => x.section === 'suggestion');
  const keep = items.filter((x) => x.section !== 'suggestion');
  const rep = d.report || {};
  const EFF_CLS = { 生效: 'si-ok', 复发: 'gold', 未见效: 'gold', 查询出错: 'gold' };
  const effs = rep.effects || [];
  const effHtml = effs.length ? `<h3>自动验效（${effs.length}）</h3>${effs.map((e) => `<div class="dec"><div class="dh"><span class="tag ${EFF_CLS[e.verdict] || ''}">${esc(e.verdict)}</span>
      <b>#${e.id}</b><span class="tag">${esc(e.status)}</span><span class="si-target">${esc(e.signal || '')}</span></div><div class="dt">${esc(e.title)}</div>
      ${e.daily_text ? `<div class="hint" style="margin:4px 0 0">落实前 ${e.before_days} 天 ${e.before} 次（${e.rate_before}/天）→ 之后 ${e.after_days} 天 ${e.after} 次（${e.rate_after}/天）；每日 ${esc(e.daily_text)}</div>` : ''}
      ${[e.exposure_text, e.category_text, e.note, e.suggestion, e.reason, e.error].filter(Boolean).map((line) =>
        `<div class="hint" style="margin:4px 0 0">${esc(line)}</div>`).join('')}</div>`).join('')}` : '';
  const incHtml = (d.incidents || []).map((i) => `<h3>事故小复盘 #${i.run_id}：${esc((i.incident || {}).title || '')}</h3>
      <div class="dec"><div class="dt">${md(i.summary || '（无总结）')}</div>${(i.incident || {}).detail ? `<div class="hint" style="margin:4px 0 0">${esc(i.incident.detail)}</div>` : ''}</div>
      ${i.items.map(item).join('') || '<div class="hint">没有建议</div>'}`).join('');
  // 2. 首屏保留日期、总结与建议，其余内容按用途展开
  const runs = d.runs || [];
  const sessions = rep.sessions || [];
  const followups = rep.followups || [];
  el.innerHTML = `<div class="page-title"><h2>自迭代</h2></div>
    ${siBoardHtml(d)}
    ${d.days.length ? `<div class="seg si-days" role="group" aria-label="报告日期">${d.days.map((x) => `<button class="${x.day === d.day ? 'active' : ''}" aria-pressed="${x.day === d.day}" data-siday="${esc(x.day)}">${esc(x.day.slice(5))}</button>`).join('')}</div>` : ''}
    ${d.run_id ? `<h3>总结</h3><div class="dec"><div class="dt">${md(rep.summary || '（无）')}</div></div>
      <h3>改进建议（${sugg.length}）</h3>${sugg.map(item).join('') || '<div class="hint">没有建议</div>'}
      ${keep.length ? `<details class="chat-fold page-fold" data-dkey="si-keep" ${detailsOpen('si-keep')}>
        <summary>${icon('chev-r', 13)}可沉淀项<span class="fold-count">${keep.length}</span></summary>${keep.map(item).join('')}
      </details>` : ''}
      ${effs.length || followups.length ? `<details class="chat-fold page-fold" data-dkey="si-effects" ${detailsOpen('si-effects')}>
        <summary>${icon('chev-r', 13)}已采纳改动与验效</summary>${effHtml}
        ${followups.map((x) => `<div class="dec"><div class="dh"><span class="tag ${x.status === '生效' ? 'si-ok' : 'gold'}">${esc(x.status)}</span><b>${esc(x.item)}</b></div>${x.evidence ? `<div class="dt">${md(x.evidence)}</div>` : ''}</div>`).join('')}
      </details>` : ''}
      ${sessions.length ? `<details class="chat-fold page-fold" data-dkey="si-sessions" ${detailsOpen('si-sessions')}>
        <summary>${icon('chev-r', 13)}会话复盘<span class="fold-count">${sessions.length}</span></summary>
        <div class="si-table-wrap"><table><tr><th>会话</th><th>角色</th><th>项目</th><th>目的</th><th>链路</th><th>效果</th><th>说明</th></tr>
        ${sessions.map((s) => `<tr><td>${esc(s.session)}</td><td>${esc(s.role)}</td><td>${esc(s.project)}</td><td>${esc(s.purpose)}</td><td>${esc(s.chain)}</td><td>${esc(s.effect)}</td><td>${esc(s.comment)}</td></tr>`).join('')}</table></div>
      </details>` : ''}` : `<div class="empty">${runs.length ? '这一天还没有可展示的报告' : '还没有自迭代报告'}</div>`}
    ${rep.docs_governance ? `<details class="chat-fold page-fold" data-dkey="si-docs" ${detailsOpen('si-docs')}>
      <summary>${icon('chev-r', 13)}文档使用与校验</summary><div class="dec"><div class="dt">${md(rep.docs_governance)}</div></div>
    </details>` : ''}
    ${runs.length ? `<details class="chat-fold page-fold" data-dkey="si-runs" ${detailsOpen('si-runs')}>
      <summary>${icon('chev-r', 13)}运行记录<span class="fold-count">${runs.length}</span></summary>
      ${runs.map((r) => `<div class="hint si-run">运行 #${r.id} · ${({ tick: '定时', incident: '事故复盘' })[r.trigger] || '手动'} · ${esc(r.model || '')} · <b>${esc(RUN[r.status] || r.status)}</b>
      ${r.tokens_in != null ? ` · 输入 ${num(r.tokens_in)} / 输出 ${num(r.tokens_out)}` : ''}${r.cost != null ? ` · $${Number(r.cost).toFixed(4)}` : ''}
      ${r.error ? ` · ${esc(r.error)}` : ''}</div>`).join('')}
    </details>` : ''}
    ${incHtml ? `<details class="chat-fold page-fold" data-dkey="si-incidents" ${detailsOpen('si-incidents')}>
      <summary>${icon('chev-r', 13)}事故复盘<span class="fold-count">${d.incidents.length}</span></summary>${incHtml}
    </details>` : ''}
    <details class="chat-fold page-fold" data-dkey="si-help" ${detailsOpen('si-help')}>
      <summary>${icon('chev-r', 13)}报告与批复说明</summary>
      <p class="hint">每天凌晨复盘最近 24 小时。低风险的建议（route=主脑）由主脑通过 <code>mashu self-iterate adopt / reject / cover / outdated &lt;编号&gt;</code> 处理，采纳必须挂功能号或提交号（<code>--feature "#N"</code> / <code>--commit</code>）并给 <code>--signal</code>；方向类（route=用户）每周一张多题卡给你定。上线并有守护后才开始验效，复发并回原条目。主脑一周内处理的条目带「推翻」按钮。</p>
    </details>`;

  el.querySelectorAll('[data-siday]').forEach((b) => { b.onclick = () => { siDay = b.dataset.siday; renderSelfIter(); }; });
  el.querySelectorAll('[data-sistage]').forEach((b) => { b.onclick = () => { siStage = b.dataset.sistage; renderSelfIter(); }; });
  el.querySelectorAll('[data-siscope]').forEach((b) => { b.onclick = () => { siScope = b.dataset.siscope; renderSelfIter(); }; });
  el.querySelectorAll('[data-overturn]').forEach((b) => {
    b.onclick = async () => {
      b.disabled = true;
      try { await api('/api/self-iterate/overturn', { ids: [Number(b.dataset.overturn)] }); toast(`#${b.dataset.overturn} 已推翻，回到待定，进下一张周卡`); renderSelfIter(); } catch (e) { toast(e.message); b.disabled = false; }
    };
  });
}

// ---------- 弹窗 ----------
function openModal(html) { if (resetModalBusy) return; $('#modalBox').innerHTML = html; $('#modal').hidden = false; }
function closeModal() { if (resetModalBusy) return; $('#modal').hidden = true; zoomCam = null; $('#modalBox').innerHTML = ''; $('#modalBox').classList.remove('wide', 'api-dialog', 'bm-wide'); if (isViewVisible('wall')) refreshScreens(); }
function greenlightModal() {
  openModal(`<h2>登记项目：把一个工程文件夹交给麻薯电脑秘书</h2>
    <div class="form"><input id="glPath" placeholder="工程文件夹路径，例如 ~/workspace/my-app"><input id="glTitle" placeholder="项目名（可选，默认用文件夹名）">
    <div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn" data-close>取消</button><button class="btn primary" id="glGo">登记</button></div></div>
    <p class="hint" style="margin-top:14px">登记后麻薯会为它开一个子脑和对应的对话；执行者直接在这个文件夹里开发，不建分支。</p>`);
  $('#glPath').focus();
}
// 通用预设+执行配置选择器（用于新功能弹窗、新会话弹框）：第一格选预设，选了自动填好其余几格，改一格变「自定义」
function execPickerHtml(prefix, initEx, defPr) {
  const ex = { preset: initEx.preset || '', cli: initEx.cli || 'claude', model: initEx.model || '',
    effort: initEx.effort || '', speed: initEx.speed || '', account: initEx.account || '', code_mode: !!initEx.code_mode };
  const defEx = defPr ? { cli: defPr.cli || 'claude', model: defPr.model || '', effort: defPr.effort || '',
    speed: defPr.speed || '', account: defPr.account || '', code: !!defPr.code_mode } : { cli: 'claude', model: '', effort: '', account: '', code: false };
  const matchedPr = ex.preset ? presetById(ex.preset) : null;
  const isDefault = !ex.preset && execSame({ ...ex, code: ex.code_mode }, defEx);
  const isCustom = !isDefault && !(matchedPr && execMatchesPreset(ex, matchedPr));
  const selPid = isDefault ? '' : (matchedPr && !isCustom ? matchedPr.id : '');
  const hasAcct = !!(ACCT_PREF[ex.cli] && cliAccts(ex.cli).length);
  return `<div class="exec-picker" id="${prefix}Picker">
    <label>预设<select id="${prefix}Preset">${presetSelectOpts(selPid, defPr, isCustom)}</select></label>
    <div class="ep-grid">
      <label>CLI<select id="${prefix}Cli">${provOpts(ex.cli)}</select></label>
      <label>模型<select id="${prefix}Model">${kickModelOpts(ex.cli, ex.model, ex.account)}</select></label>
      <label>思考<select id="${prefix}Effort"><option value="">默认思考</option>${(state.effort_choices || []).map((x) => `<option value="${esc(x)}" ${x === ex.effort ? 'selected' : ''}>${esc(x)}</option>`).join('')}</select></label>
      <label id="${prefix}SpeedWrap" ${['codex', 'claude'].includes(ex.cli) ? '' : 'hidden'}>响应速度<select id="${prefix}Speed"><option value="" ${!ex.speed ? 'selected' : ''}>CLI 默认</option><option value="standard" ${ex.speed === 'standard' ? 'selected' : ''}>标准</option><option value="fast" ${ex.speed === 'fast' ? 'selected' : ''}>快速</option></select></label>
      <label id="${prefix}AcctWrap" ${hasAcct ? '' : 'hidden'}>账号<select id="${prefix}Acct">${acctOpts(ex.cli, ex.account)}</select></label>
      <label id="${prefix}CodeWrap" ${ex.cli === 'claude' ? '' : 'hidden'}>Code Mode<select id="${prefix}Code"><option value="off" ${!ex.code_mode ? 'selected' : ''}>关</option><option value="on" ${ex.code_mode ? 'selected' : ''}>开</option></select></label>
    </div>
  </div>`;
}
function wireExecPicker(prefix, defPr) {
  const prEl = $(`#${prefix}Preset`), cliEl = $(`#${prefix}Cli`), mEl = $(`#${prefix}Model`);
  const eEl = $(`#${prefix}Effort`), aEl = $(`#${prefix}Acct`), aWrap = $(`#${prefix}AcctWrap`);
  const cEl = $(`#${prefix}Code`), cWrap = $(`#${prefix}CodeWrap`);
  const sEl = $(`#${prefix}Speed`), sWrap = $(`#${prefix}SpeedWrap`);
  const markCustom = () => {
    let opt = prEl.querySelector('option[value="__custom__"]');
    if (!opt) {
      opt = document.createElement('option');
      opt.value = '__custom__'; opt.textContent = '自定义'; opt.disabled = true;
      prEl.insertBefore(opt, prEl.children[1] || null);
    }
    prEl.value = '__custom__';
  };
  prEl.onchange = () => {
    const pr = prEl.value ? presetById(prEl.value) : defPr;
    const t = pr ? { cli: pr.cli || 'claude', model: pr.model || '', effort: pr.effort || '', speed: pr.speed || '', account: pr.account || '', code: !!pr.code_mode }
      : { cli: 'claude', model: '', effort: '', account: '', code: false };
    cliEl.value = t.cli;
    const hasAcct = !!(ACCT_PREF[t.cli] && cliAccts(t.cli).length);
    aWrap.hidden = !hasAcct;
    if (hasAcct) aEl.innerHTML = acctOpts(t.cli, t.account);
    else { aEl.innerHTML = '<option value="">自动选号</option>'; aEl.value = ''; }
    mEl.innerHTML = kickModelOpts(t.cli, t.model, hasAcct ? t.account : '');
    eEl.value = t.effort;
    sWrap.hidden = !['codex', 'claude'].includes(t.cli);
    sEl.value = t.speed || '';
    cWrap.hidden = t.cli !== 'claude';
    cEl.value = t.code ? 'on' : 'off';
    prEl.querySelector('option[value="__custom__"]')?.remove();
  };
  cliEl.onchange = () => {
    const cli = cliEl.value;
    const hasAcct = !!(ACCT_PREF[cli] && cliAccts(cli).length);
    aWrap.hidden = !hasAcct;
    if (hasAcct) aEl.innerHTML = acctOpts(cli, '');
    else { aEl.innerHTML = '<option value="">自动选号</option>'; aEl.value = ''; }
    mEl.innerHTML = kickModelOpts(cli, '', '');
    cWrap.hidden = cli !== 'claude';
    cEl.value = 'off';
    sWrap.hidden = !['codex', 'claude'].includes(cli);
    sEl.value = '';
    markCustom();
  };
  aEl.onchange = () => {
    const cli = cliEl.value;
    mEl.innerHTML = kickModelOpts(cli, modelsFor(cli, aEl.value).includes(mEl.value) ? mEl.value : '', aEl.value);
    markCustom();
  };
  mEl.onchange = markCustom;
  eEl.onchange = markCustom;
  sEl.onchange = markCustom;
  cEl.onchange = markCustom;
}
function readExecPicker(prefix, defPr) {
  const prEl = $(`#${prefix}Preset`), cli = $(`#${prefix}Cli`).value;
  const aWrap = $(`#${prefix}AcctWrap`), cWrap = $(`#${prefix}CodeWrap`);
  const pval = prEl.value;
  const out = {
    cli,
    model: $(`#${prefix}Model`).value,
    effort: $(`#${prefix}Effort`).value,
    speed: !$(`#${prefix}SpeedWrap`).hidden ? $(`#${prefix}Speed`).value : '',
    account: !aWrap.hidden ? $(`#${prefix}Acct`).value : '',
  };
  if (cli === 'claude' && !cWrap.hidden && $(`#${prefix}Code`).value === 'on') out.code_mode = true;
  if (pval && pval !== '__custom__') out.preset = pval;
  else if (pval === '') {
    out.use_default = true;
    if (defPr && execMatchesPreset(out, defPr)) out.preset = defPr.id;
  }
  return out;
}
// ---------- bot（#58）：添加 / 设置 / 删除。新建和删除只有网页上的用户本人能做 ----------
function botFormHtml(b) {
  return `<label class="bot-field"><span>名字</span><input id="botName" placeholder="例如 网站 bot、游戏引擎 bot" value="${esc(b?.name || '')}"></label>
    <label class="bot-field"><span>负责什么</span><textarea id="botScope" placeholder="这个 bot 长期管哪一块（模块、业务、范围说明）">${esc(b?.scope_text || '')}</textarea></label>
    <label class="bot-field"><span>一句话用途</span><input id="botPurpose" placeholder="例如 维护官网前后端" value="${esc(b?.purpose || '')}"></label>`;
}
function botFormData() {
  return { name: $('#botName').value.trim(), scope_text: $('#botScope').value.trim(), purpose: $('#botPurpose').value.trim() };      // 负责目录那格去掉了（用户 12-12）：字段和 --dirs 保留，网页不再填 / 不改
}
function addBotModal(fid) {
  const f = filmOf(fid);
  if (!f) return;
  openModal(`<h2>${esc(f.title)} · 添加 bot</h2><div class="form">${botFormHtml(null)}
    <div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn" data-close>取消</button><button class="btn primary" id="botAddGo" data-film="${esc(fid)}">添加</button></div></div>
    <p class="hint" style="margin-top:14px">bot 是你在这个项目里自己建的长期角色（比如「自迭代 bot」「网站 bot」）：有自己的名字、负责范围、人格和记忆，日常主要和它聊天；它再把具体的活派给执行者（worker）。新建和删除只有你本人能做，麻薯里的 agent 只能提议。</p>`);
  $('#botName').focus();
}
function botEditModal(fid, botId) {
  const f = filmOf(fid), b = f && botsOf(f).find((x) => x.id === botId);
  if (!b) return;
  BM.fid = fid; BM.bot = b.id; BM.tab = 'info'; BM.cur = null; BM.dirty = false;
  openModal(`<h2>${esc(f.title)} · ${esc(b.name)}${b.is_default ? '（默认 bot）' : ''}</h2>
    <div class="bm-tabs" role="tablist"><button class="bm-tab on" data-bm="tab" data-tab="info">基本信息</button><button class="bm-tab" data-bm="tab" data-tab="soul">人格</button><button class="bm-tab" data-bm="tab" data-tab="memory">记忆</button></div>
    <div class="bm-pane" id="bmPane" hidden></div>
    <div id="bmInfo"><div class="form" data-film="${esc(fid)}" data-bot="${esc(b.id)}">${botFormHtml(b)}
    <div style="display:flex;gap:8px;justify-content:space-between;flex-wrap:wrap">
      <span style="display:flex;gap:8px"><button class="btn" id="botDelAsk" data-film="${esc(fid)}" data-bot="${esc(b.id)}">删除</button>${b.is_default ? '' : `<button class="btn" id="botSetDefault" data-film="${esc(fid)}" data-bot="${esc(b.id)}" title="没有指定 bot 的消息和新功能默认归默认 bot">设为默认</button>`}</span>
      <span style="display:flex;gap:8px"><button class="btn" data-close>取消</button><button class="btn primary" id="botSave" data-film="${esc(fid)}" data-bot="${esc(b.id)}">保存</button></span></div></div>
    <p class="hint" style="margin-top:14px">地址：<code>bot:${esc(b.id)}</code>（别的 bot 和执行者之间用 <code>mashu send</code> 联系）。改名不影响它的对话和记忆。</p></div>`);
}
// ---------- bot 的人格与记忆（#61）：设置弹窗里查看、编辑 soul.md、memory.md、memory/*.md；打开后文件被 agent 改过就拒绝保存 ----------
const BM = { fid: '', bot: '', tab: 'info', cur: null, dirty: false, files: [], preview: false };
const bmGet = (file) => api('/api/bot-memory?' + new URLSearchParams({ film: BM.fid, bot: BM.bot, ...(file ? { file } : {}) }));
function bmWhen(ts) { const d = new Date(ts * 1000); return `${dayText(ts)} ${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')}（${ago(ts)}前）`; }
function bmLeaveOk() {
  if (!BM.dirty) return true;
  if (BM.warned) { BM.warned = false; BM.dirty = false; return true; }
  BM.warned = true; toast('有没保存的改动：先点「保存」，或再点一次放弃改动');
  return false;
}
function bmEditorHtml(d) {
  const label = d.name === 'soul.md' ? '人格' : d.name === 'memory.md' ? '记忆索引' : d.name.replace(/^memory\//, '');
  return `<div class="bm-head"><div class="bm-title"><b>${esc(label)}</b>${d.items != null ? `<span class="bm-count ${d.items > d.cap ? 'over' : ''}">${d.items}/${d.cap} 条</span>` : ''}
      <span class="bm-path" title="${esc(d.path)}">${esc(d.rel || d.path)} · 改于 ${esc(bmWhen(d.mtime))}</span></div>
    <span class="bm-btns"><button class="btn" data-bm="preview">${BM.preview ? '编辑' : '预览'}</button><button class="btn" data-bm="reload" title="从磁盘重新读取（丢掉没保存的改动）">刷新</button><button class="btn primary" data-bm="save">保存</button></span></div>
    <div class="bm-msg" id="bmMsg" hidden></div>
    ${BM.preview ? `<div class="bm-preview md">${md(String(d.text).replace(/^---\n[\s\S]*?\n---\n/, ''))}</div>` : `<textarea class="bm-text" id="bmText" spellcheck="false">${esc(d.text)}</textarea>`}`;
}
function bmMsg(text, kind = '') { const m = $('#bmMsg'); if (!m) return; m.hidden = !text; m.className = `bm-msg ${kind}`; m.innerHTML = text; }
function bmWire() { const ta = $('#bmText'); if (ta) ta.oninput = () => { BM.dirty = true; BM.cur.text = ta.value; }; }
function bmFileList() {
  return `<div class="bm-files">${BM.files.map((x) => `<button class="bm-file ${BM.cur?.name === x.name ? 'on' : ''}" data-bm="open" data-file="${esc(x.name)}" title="${esc(x.path)}">${x.name === 'memory.md' ? `记忆索引 <span class="bm-count ${BM.items > BM.cap ? 'over' : ''}">${BM.items}/${BM.cap}</span>` : esc(x.name.replace(/^memory\//, ''))}</button>`).join('')}
    <div class="bm-new"><input id="bmNewName" placeholder="新主题，例如 发布踩坑" maxlength="60"><button class="btn" data-bm="create">新建</button></div>
    <p class="hint">主题文件放细节，索引里只留一句和链接。文件名只能用小写字母、数字、-、_、汉字。</p></div>`;
}
async function bmShow(file) {
  const pane = $('#bmPane');
  if (!pane) return;
  try {
    if (BM.tab === 'memory') {
      const l = await bmGet('');
      BM.files = l.files.filter((x) => x.name !== 'soul.md'); BM.items = l.items; BM.cap = l.cap;
    }
    const tab = BM.tab, d = await bmGet(file);
    if (!$('#bmPane') || tab !== BM.tab) return;        // 读的时候切了页或关了弹窗
    BM.cur = d; BM.dirty = false; BM.warned = false;
    pane.innerHTML = BM.tab === 'memory' ? `<div class="bm-split">${bmFileList()}<div class="bm-edit">${bmEditorHtml(BM.cur)}</div></div>` : `<div class="bm-edit">${bmEditorHtml(BM.cur)}</div>`;
    bmWire();
  } catch (e) { pane.innerHTML = `<p class="hint">读不出来：${esc(e.message)}</p>`; }
}
function bmRerender() {
  const box = $('#bmPane .bm-edit');
  if (box) { box.innerHTML = bmEditorHtml(BM.cur); bmWire(); }
}
const BM_ACTIONS = {
  tab(t) {
    if (t.dataset.tab === BM.tab || !bmLeaveOk()) return;
    BM.tab = t.dataset.tab; BM.preview = false;
    document.querySelectorAll('.bm-tab').forEach((x) => x.classList.toggle('on', x.dataset.tab === BM.tab));
    $('#bmInfo').hidden = BM.tab !== 'info';
    $('#bmPane').hidden = BM.tab === 'info';
    $('#modalBox').classList.toggle('bm-wide', BM.tab !== 'info');
    if (BM.tab !== 'info') { $('#bmPane').innerHTML = '<p class="hint">读取中…</p>'; bmShow(BM.tab === 'soul' ? 'soul.md' : 'memory.md'); }
  },
  open(t) { if (t.dataset.file !== BM.cur?.name && bmLeaveOk()) { BM.preview = false; bmShow(t.dataset.file); } },
  preview() { BM.preview = !BM.preview; bmRerender(); },
  reload() { if (bmLeaveOk()) bmShow(BM.cur.name); },
  async save() {
    if (!BM.cur) return;
    try {
      const d = await api('/api/bot-memory', { film: BM.fid, bot: BM.bot, file: BM.cur.name, text: BM.cur.text, base: BM.cur.version });
      BM.cur = d; BM.dirty = false; BM.warned = false;
      if (d.items != null) BM.items = d.items;
      if (BM.tab === 'memory') { const l = await bmGet(''); BM.files = l.files.filter((x) => x.name !== 'soul.md'); $('#bmPane .bm-files').outerHTML = bmFileList(); }
      bmRerender();
      bmMsg(d.warnings?.length ? `已保存。提醒：${d.warnings.map(esc).join('；')}` : '已保存', d.warnings?.length ? 'warn' : 'ok');
    } catch (e) { bmMsg(esc(e.message) + (e.status === 409 ? '（你的改动还在编辑框里：先复制出来，点「刷新」读最新的再改）' : ''), 'err'); }
  },
  async create() {
    const raw = ($('#bmNewName')?.value || '').trim().toLowerCase().replace(/\.md$/, '').replace(/\s+/g, '-');
    if (!raw) return toast('先写主题名');
    if (!/^[a-z0-9_\-\u4e00-\u9fa5]+$/.test(raw)) return toast('主题名只能用小写字母、数字、-、_、汉字');
    if (!bmLeaveOk()) return;
    try { const d = await api('/api/bot-memory', { film: BM.fid, bot: BM.bot, file: `memory/${raw}.md`, text: '', create: true }); toast(`已新建 ${raw}.md`); bmShow(d.name); } catch (e) { toast(e.message); }
  },
};
function botDelModal(fid, botId) {
  const f = filmOf(fid), bs = botsOf(f), b = bs.find((x) => x.id === botId);
  const others = bs.filter((x) => x.id !== b.id);
  const nFeat = (b.seqs || []).length;
  if (!others.length) {
    openModal(`<h2>不能删除「${esc(b.name)}」</h2><p class="hint">这是项目里最后一个 bot，一个项目至少要留一个。先「添加 bot」建一个新的，再来删这个。</p>
      <div style="display:flex;gap:8px;justify-content:flex-end;margin-top:12px"><button class="btn" data-close>知道了</button></div>`);
    return;
  }
  const opt = (x, sel) => `<option value="${esc(x.id)}" ${sel ? 'selected' : ''}>${esc(x.name)}</option>`;
  const toDef = b.is_default ? others[0] : (bs.find((x) => x.is_default) || others[0]);
  openModal(`<h2>确认删除「${esc(b.name)}」？</h2><div class="form">
    <p class="hint" style="margin:0">删除后它的会话会收工；对话记录和人格记忆文件留在磁盘上，不会被删。它名下的 ${nFeat} 个功能（含执行者的上报）要转给别的 bot：</p>
    <label>转给<select id="botDelTo">${others.map((x) => opt(x, x.id === toDef.id)).join('')}</select></label>
    ${b.is_default ? `<p class="hint" style="margin:0">它是默认 bot，删掉后「没指定 bot」的消息和新功能归下面这个新的默认 bot：</p>
    <label>新的默认 bot<select id="botDelDefault">${others.map((x) => opt(x, x.id === toDef.id)).join('')}</select></label>` : ''}
    <div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn" data-close>取消</button><button class="btn danger" id="botDelGo" data-film="${esc(fid)}" data-bot="${esc(b.id)}">确认删除</button></div></div>`);
}
const BOT_ACTIONS = {
  async botAddGo(t) {
    try { const d = await api('/api/bots', { action: 'add', film: t.dataset.film, ...botFormData() }); closeModal(); toast(`已添加 bot「${d.bot.name}」`); await refresh(); go(d.bot.channel); } catch (e) { toast(e.message); }
  },
  async botSave(t) {
    try { const d = await api('/api/bots', { action: 'edit', film: t.dataset.film, bot: t.dataset.bot, ...botFormData() }); closeModal(); toast('已保存'); await refresh(); go(d.bot.channel); } catch (e) { toast(e.message); }
  },
  async botSetDefault(t) {
    try { await api('/api/bots', { action: 'set-default', film: t.dataset.film, bot: t.dataset.bot }); closeModal(); toast('已设为默认 bot'); await refresh(); } catch (e) { toast(e.message); }
  },
  botDelAsk(t) { botDelModal(t.dataset.film, t.dataset.bot); },
  async botDelGo(t) {
    try {
      const to = $('#botDelTo').value, nd = $('#botDelDefault')?.value || '';
      const d = await api('/api/bots', { action: 'remove', film: t.dataset.film, bot: t.dataset.bot, to, new_default: nd });
      closeModal(); toast(`已删除，${d.moved_features} 个功能转给了「${d.to}」`);
      const was = chBotId(current) === t.dataset.bot;
      await refresh();
      const f = filmOf(t.dataset.film);
      if (was) go(f ? defBot(f).channel : MAIN);
    } catch (e) { toast(e.message); }
  },
};
function xferModal(ref) {
  const [f, s] = seqOf(ref);
  if (!f || !s) return;
  const cur = botOfSeq(f, s), others = botsOf(f).filter((b) => b.id !== cur);
  const curName = (botsOf(f).find((b) => b.id === cur) || defBot(f)).name;
  if (!others.length) { toast('项目里没有别的 bot 可转'); return; }
  openModal(`<h2>转交 #${esc(s.num ?? s.key)} ${esc(s.title)}</h2><div class="form">
    <p class="hint" style="margin:0">现在归「${esc(curName)}」。转交后还是同一个 worker、同一个会话接着干，不会被打断；它的通报、请示、send up 之后都发给新 bot，没回的请示也一起转过去。</p>
    <label>转给<select id="wxTo">${others.map((b) => `<option value="${esc(b.id)}">${esc(b.name)}</option>`).join('')}</select></label>
    <input id="wxNote" placeholder="交接说明（一行，例如：问题已确认，请排期）" maxlength="200">
    <div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn" data-close>取消</button><button class="btn primary" id="wxGo" data-film="${esc(f.id)}" data-seq="${esc(s.key)}">确认转交</button></div></div>`);
}
async function xferGo(t) {
  try {
    const d = await api('/api/worker-transfer', { film: t.dataset.film, seq: t.dataset.seq, to: $('#wxTo').value, note: $('#wxNote').value.trim() });
    closeModal(); toast(`已转给「${d.to_name}」`); await refresh();
  } catch (e) { toast(e.message); }
}
function pitchModal(fid, botId) {
  const f = filmOf(fid);
  const defPr = rolePreset('crew'), defEx = roleDefaultExec('crew');
  openModal(`<h2>${esc(f.title)} · 新功能</h2><div class="form">
    <input id="ptSlug" placeholder="英文短名，例如 export-csv"><input id="ptTitle" placeholder="中文标题（可选）">
    <textarea id="ptBrief" placeholder="需求：要做什么、为什么、已知信息"></textarea>
    ${execPickerHtml('pt', { ...defEx, preset: '', code_mode: defEx.code }, defPr)}
    ${(f.playbook.stages || []).length > 1 ? `<label class="hint" style="display:flex;gap:6px;align-items:center;margin:0"><input type="checkbox" id="ptFlow" style="width:auto">按项目工作流「${esc(f.playbook.name)}」分阶段：${esc(f.playbook.stages.join(' → '))}</label>` : ''}
    <div style="display:flex;gap:8px;justify-content:flex-end"><button class="btn" data-close>取消</button><button class="btn primary" id="ptGo" data-film="${esc(fid)}" data-bot="${esc(botId || '')}">创建</button></div></div>
    <p class="hint" style="margin-top:14px">默认直接做：一个执行者从头做到尾，不分阶段。一般更推荐直接跟麻薯说，她会交给这个项目的子脑安排。</p>`);
  wireExecPicker('pt', defPr);
  $('#ptSlug').focus();
}

// ---------- 动作 ----------
const workbenchPage = Array.from(crypto.getRandomValues(new Uint8Array(16)), x => x.toString(16).padStart(2, '0')).join('');
let workbenchSource, workbenchChannel, workbenchUntil, workbenchTimer, workbenchPreview;
let workbenchGateway = false;
let workbenchInView = !GW_EMBED;
if (GW_EMBED) new IntersectionObserver(([entry]) => { workbenchInView = entry.isIntersecting; }).observe(document.documentElement);
function workbenchVisible() {
  return !document.hidden && workbenchInView && document.documentElement.clientWidth > 0 && current === workbenchChannel;
}
async function workbenchAction(action, deadline) {
  const valid = () => workbenchVisible() && performance.now() < deadline;
  const result = (status, message) => ({status, message});
  if (!valid()) return result('stale_page', '来源页已离开或动作已过期');
  if ($('#modal:not([hidden]), #palette:not([hidden]), body.is-tab-dragging')) {
    return result('needs_confirmation', '请先处理此页打开的对话框或拖动操作');
  }
  if (action.action === 'channel') {
    const ch = action.args.channel;
    const f = filmOf(chFilmOf(ch));
    if (ch !== 'assistant' && (!f || (ch.includes('/') ? !seqOf(ch) : !botOfCh(f, ch)))) {
      return result('unavailable', '来源页看不到目标会话');
    }
    go(ch);
    workbenchChannel = ch;
    return result('displayed', '已切换会话');
  }
  if (action.action === 'split') {
    const {view: tab, slot} = action.args;
    if (!CORE_VIEWS.includes(tab) || MOBILE_MQ.matches) return result('unavailable', '此页或窗口尺寸无法分屏');
    if (layout[slot + 'Active'] === 'notes' && tab !== 'notes' && notesState.dirty) {
      if (!window.confirm('此分屏中的笔记有未保存的修改。要切换页签吗？')) {
        return result('needs_confirmation', '保留了正在编辑的笔记');
      }
    }
    if (!valid()) return result('stale_page', '来源页已离开或动作已过期');
    dockViewTo(tab, slot);
    return slotOfView(tab) === slot && isViewVisible(tab) ? result('displayed', '已显示分屏') :
      result('unavailable', '当前布局无法移动这个页签');
  }
  if (action.action === 'preview' && GW_EMBED && workbenchGateway) {
    if (notesState.dirty && isViewVisible('notes') && !window.confirm('有未保存的笔记修改。要打开试玩吗？')) {
      return result('needs_confirmation', '保留了正在编辑的笔记');
    }
    if (!valid()) return result('stale_page', '来源页已离开或动作已过期');
    return new Promise(resolve => {
      const timer = setTimeout(() => {
        workbenchPreview = null;
        resolve(result('load_failed', '试玩加载超时'));
      }, 12000);
      workbenchPreview = {id: action.id, resolve: value => {
        clearTimeout(timer);
        workbenchPreview = null;
        resolve(value);
      }};
      window.parent.postMessage({type:'mashu:workbenchPreview', action:action.id, preview:action.args.preview,
        deadline: Date.now() + Math.max(0, deadline - performance.now())}, GW_EMBED);
    });
  }
  return result('unavailable', '当前工作台不支持此操作');
}
async function pollWorkbench() {
  const source = workbenchSource;
  const started = performance.now();
  try {
    const tabs = CORE_VIEWS.map(view => ({view, slot: slotOfView(view), visible: isViewVisible(view)}));
    const r = await api('/api/workbench', {op:'poll', page:workbenchPage, source, visible:workbenchVisible(),
      preview:workbenchGateway && !!GW_EMBED, tabs}, 3500);
    if (source !== workbenchSource) return;
    if (r.status === 'source_changed') { workbenchUntil = 0; return; }
    const action = r.action;
    if (action) {
      let outcome;
      try { outcome = await workbenchAction(action, started + action.remaining_ms); }
      catch (e) { outcome = {status:'load_failed', message:e.message}; }
      await api('/api/workbench', {op:'ack', page:workbenchPage, source, id:action.id,
        result:outcome.status, message:outcome.message}, 3500);
    }
  } catch (_) {
    // 页面失联时动作按有效期结束。恢复连接后只接收仍有效的动作。
  } finally {
    if (source === workbenchSource && Date.now() < workbenchUntil) workbenchTimer = setTimeout(pollWorkbench, 2500);
  }
}
async function sendWorkbenchMessage(text) {
  const ch = current;
  const response = await api('/api/send', {channel:ch, text, workbench_page:workbenchPage});
  if (response.workbench) {
    clearTimeout(workbenchTimer);
    workbenchSource = response.id;
    workbenchChannel = ch;
    workbenchUntil = Date.now() + 600000;
    pollWorkbench();
  }
}

async function send() {
  const box = $('#input');
  const text = box.value.trim();
  const cmd = SLASH.find((x) => x.c === text.split(/\s/)[0] && (!x.when || x.when()));
  if (cmd && !attach.length) { box.value = ''; autosize(); setDraft(''); closeSlash(); return cmd.run(text.split(/\s+/)[1] || ''); }
  if (!text && !attach.length) return;
  if (attach.some((a) => a.status === 'up')) { toast('等附件传完…'); await Promise.all(attach.map((a) => a.job)); }
  const files = attach.filter((a) => a.status === 'ok')
    .map((a) => { const n = a.name.replace(/[[\]()]/g, '_'); return a.folder ? `📎 [${n}/](${a.path})` : a.image ? `![${n}](${a.path})` : `📎 [${n}](${a.path})`; }).join('\n');
  const full = [text, files].filter(Boolean).join('\n\n');
  if (!full) return;
  const sent = attach;
  attach = []; renderTray();
  box.value = ''; autosize(); setDraft(''); closeSlash();
  try { await sendWorkbenchMessage(full); await refresh(); } catch (e) { box.value = text; attach = sent; renderTray(); toast(e.message); }
}
async function sendText(text) {
  try { await sendWorkbenchMessage(text); await refresh(); } catch (e) { toast(e.message); }
}
async function answer(rid, text, el = null) {
  if (!text) return toast('先写点什么');
  const rr0 = reports[rid] || {};
  const opts0 = rr0.options || [];
  // 发布类批准点「拒绝」要再确认：误点后只能重新发起，发布流程可能要再走一次验证码（自迭代 11-27 #42）
  if (opts0.includes(text) && text !== opts0[0] && /拒绝|驳回|不批准|不同意|打回/.test(text)
      && (rr0.gate || /发布|上线|部署|release|deploy/i.test(`${rr0.summary || ''}`))
      && !window.confirm(`确定选「${text}」？\n\n${rr0.summary || ''}\n\n选了之后只能让对方重新发起。`)) return;
  // 文字回复以逗号、冒号等结尾，多半是没写完就按了发送（自迭代 11-27 #37，#1143/req/4 只发出半句）
  if (!opts0.includes(text) && /[，、：；（,:;(]\s*$/.test(text)
      && !window.confirm(`这条回复好像没写完（结尾是「${text.trim().slice(-6)}」），仍然发送？`)) return;
  const card = el || document.getElementById(`card-${rid}`) || document.getElementById(`raised-${rid}`);
  card?.classList.add('busy');
  card?.querySelectorAll('button,input').forEach((x) => { x.disabled = true; });
  try {
    const rr = reports[rid];
    const isKickYes = rr && rr.gate === 'kickoff' && (rr.options || [])[0] === text;
    const exec = isKickYes ? kickExecOf(rid) : null;
    const note = isKickYes ? kickNoteOf(rid, card) : '';
    const result = await api('/api/answer', { report_id: Number(rid), text, ...(exec ? { exec } : {}), ...(note ? { note } : {}) });
    delete kickNoteSel[rid];
    delete kickSel[rid];
    expanded.delete(Number(rid));
    await refresh();
    if (view === 'mail') await loadMail();
    const left = (state.inbox || []).length;
    toast(result.action_message ? `#${rid} ${result.action_message}` :
      `#${rid} 已${(reports[rid]?.options || [])[0] === text && reports[rid]?.gate ? '审批' : '回复'}${left ? `，还有 ${left} 件待处理` : '，待办清空'}`);
  } catch (e) {
    card?.classList.remove('busy');
    card?.querySelectorAll('button,input').forEach((x) => { x.disabled = false; });
    toast(e.message);
  }
}
async function openDoc(ref, path) {
  let list = [];
  try { list = (await api(`/api/docs?ref=${encodeURIComponent(ref)}`)).docs; } catch (e) { return toast(e.message); }
  const show = async (p) => {
    let text = '';
    try { text = (await api(`/api/docs?ref=${encodeURIComponent(ref)}&path=${encodeURIComponent(p)}`)).text; } catch (e) { text = e.message; }
    const [f, s] = seqOf(ref);
    const docDir = f && f.path && s ? resolveRelPath(`${f.path.replace(/\/+$/, '')}/.mashu/features/${s.key}/`, p).replace(/[^/]*$/, '') : '';
    openModal(`<div class="doc-head"><b>${f && s ? esc(seqLabel(f, s)) : ''}</b>
        <div class="doc-tabs">${list.map((d) => `<button class="${d.path === p ? 'active' : ''}" data-doc="${esc(ref)}" data-path="${esc(d.path)}">${esc(d.label)}</button>`).join('')}</div>
        <button class="btn" data-close>关闭</button></div>
      <div class="doc-body"${docDir ? ` data-md-dir="${esc(docDir)}"` : ''}>${md(text)}</div><div class="hint path">${esc(p)}</div>`);
  };
  show(path || (list[0] && list[0].path) || '');
}
// ---------- #23 改动审阅（借鉴 Orca Annotate AI Diff）：看功能的 diff，按行批注，攒一批发回执行者 ----------
let diffNotes = loadJSON('mashu.diffnotes', {});   // {ref: [{id, sec, file, ln, side, code, text, sha, sent}]}
let diffRef = '';
let diffData = null;
function parseDiff(text) {
  const files = [];
  let cur = null; let hunk = null; let o = 0; let n = 0;
  for (const raw of (text || '').split('\n')) {
    if (raw.startsWith('diff --git ')) {
      const m = raw.match(/ b\/(.*)$/);
      cur = { name: m ? m[1] : raw.slice(11), hunks: [], bin: false, add: 0, del: 0 }; files.push(cur); hunk = null; continue;
    }
    if (!cur) continue;
    if (!hunk && raw.startsWith('+++ ')) { const p = raw.slice(4); if (p !== '/dev/null') cur.name = p.replace(/^b\//, ''); continue; }
    if (!hunk && (raw.startsWith('--- ') || raw.startsWith('index ') || /^(new|deleted) file mode|^similarity|^rename /.test(raw))) continue;
    if (raw.startsWith('Binary files')) { cur.bin = true; continue; }
    const h = raw.match(/^@@ -(\d+)(?:,\d+)? \+(\d+)(?:,\d+)? @@(.*)$/);
    if (h) { o = +h[1]; n = +h[2]; hunk = { head: raw, lines: [] }; cur.hunks.push(hunk); continue; }
    if (!hunk || raw === '' || raw[0] === '\\') continue;
    if (raw[0] === '+') { hunk.lines.push({ t: 'add', o: '', n: n++, s: raw.slice(1) }); cur.add++; }
    else if (raw[0] === '-') { hunk.lines.push({ t: 'del', o: o++, n: '', s: raw.slice(1) }); cur.del++; }
    else hunk.lines.push({ t: 'ctx', o: o++, n: n++, s: raw.slice(1) });
  }
  return files;
}
const lnKey = (l) => (l.n !== '' ? `n${l.n}` : `o${l.o}`);
function saveDiffNotes() { save('mashu.diffnotes', diffNotes); }
function renderDiff() {
  const box = $('#modalBox');
  const keep = box && !$('#modal').hidden ? box.scrollTop : 0;
  const d = diffData;
  const [f, s] = seqOf(diffRef);
  const notes = diffNotes[diffRef] || [];
  const pending = notes.filter((x) => !x.sent).length;
  const MAXL = 3000;
  const secs = (d.sections || []).map((sec, si) => {
    const files = parseDiff(sec.diff).map((fl) => {
      let count = 0;
      const rows = fl.hunks.map((hk) => `<tr class="dh"><td colspan="3">${esc(hk.head)}</td></tr>` + hk.lines.map((l) => {
        if (++count > MAXL) return '';
        const k = lnKey(l);
        const mine = notes.filter((x) => x.sec === si && x.file === fl.name && x.ln === k);
        return `<tr class="dl dl-${l.t}" data-dline data-sec="${si}" data-file="${esc(fl.name)}" data-ln="${k}" data-side="${l.t}"><td class="ln">${l.o}</td><td class="ln">${l.n}</td><td class="code">${esc(l.s) || ' '}</td></tr>`
          + mine.map((x) => `<tr class="dnote-row"><td colspan="3"><div class="dnote${x.sent ? ' sent' : ''}">${icon('notebook', 12)}<span>${esc(x.text)}</span>${x.sent ? '<span class="tag">已发送</span>' : ''}<button class="btn" data-diff-del="${esc(x.id)}">删除</button></div></td></tr>`).join('');
      }).join('')).join('');
      return `<details class="diff-file" open><summary><code>${esc(fl.name)}</code><span class="diff-stat"><b class="a">+${fl.add}</b> <b class="d">−${fl.del}</b></span></summary>
        ${fl.bin ? '<div class="k">二进制文件，不显示内容</div>' : `<table class="diff-tb">${rows}</table>`}${count > MAXL ? `<div class="k">这个文件太长，只显示前 ${MAXL} 行</div>` : ''}</details>`;
    }).join('');
    return `<div class="diff-sec"><div class="diff-sec-h">${icon('file', 12)}${esc(sec.title)}${sec.repo ? ` <span class="k">${esc(sec.repo)}</span>` : ''}</div>${files || '<div class="k">没有文本改动</div>'}</div>`;
  }).join('');
  const empty = !(d.sections || []).length;
  openModal(`<div class="doc-head"><b>${f && s ? esc(seqLabel(f, s)) : ''} · 改动</b>
      <span class="k">${d.mode === 'worktree' ? `独立 worktree · 分支 ${esc(d.branch)}` : `带功能标签的提交 ${(d.sections || []).length} 个`}</span>
      <span style="flex:1"></span>
      <button class="btn primary" data-diff-send ${pending ? '' : 'disabled'}>发给执行者${pending ? `（${pending} 条批注）` : ''}</button>
      ${notes.some((x) => x.sent) ? '<button class="btn" data-diff-clear>清除已发送</button>' : ''}
      <button class="btn" data-diff-reload>刷新</button><button class="btn" data-close>关闭</button></div>
    <div class="hint">点任意一行写批注，攒好后一次发给执行者（一批发过去，比一条条发更不容易来回改）。批注存在这个浏览器里。</div>
    ${(d.untracked || []).length ? `<div class="kv warn-box">${icon('alert', 13)}还没 git add 的新文件：${d.untracked.map((x) => `<code>${esc(x)}</code>`).join(' ')}</div>` : ''}
    ${d.truncated ? `<div class="kv warn-box">${icon('alert', 13)}改动太大，只显示了前一部分</div>` : ''}
    <div class="diff-body">${empty ? '<div class="kv"><span class="k">还没有改动：执行者还没提交带功能标签的提交（没开 worktree 的功能只认已提交的改动）</span></div>' : secs}</div>`);
  if (keep) $('#modalBox').scrollTop = keep;
}
async function openDiff(ref) {
  diffRef = ref;
  try { diffData = await api(`/api/feature-diff?ref=${encodeURIComponent(ref)}`); } catch (e) { return toast(e.message); }
  renderDiff();
}
function diffMessage(notes) {
  const multi = diffData && diffData.mode === 'commits';
  const side = { add: '新增行', del: '删除的行', ctx: '' };
  return `【代码批注】我在网页上看了你的改动，下面 ${notes.length} 条意见请一起处理，改完提交后逐条回一句怎么改的：\n`
    + notes.map((x, i) => `${i + 1}. \`${x.file}:${x.ln.slice(1)}\`${x.side === 'del' ? '（原文件行号）' : ''}${multi && x.sha ? `（提交 ${x.sha.slice(0, 8)}）` : ''}`
      + `${side[x.side] ? ` ${side[x.side]}` : ''}：\`${x.code.trim().slice(0, 120)}\`\n   ${x.text.replace(/\n/g, '\n   ')}`).join('\n');
}
document.addEventListener('click', async (ev) => {
  const open = ev.target.closest('[data-diff]');
  if (open) { openDiff(open.dataset.diff); return; }
  if (!diffData || $('#modal').hidden || !ev.target.closest('#modalBox')) return;
  const row = ev.target.closest('tr[data-dline]');
  if (row) {
    if (row.nextElementSibling && row.nextElementSibling.classList.contains('dnote-edit')) return;
    document.querySelectorAll('#modalBox tr.dnote-edit').forEach((x) => x.remove());
    const tr = document.createElement('tr');
    tr.className = 'dnote-edit';
    tr.innerHTML = `<td colspan="3"><textarea rows="3" placeholder="对这一行的意见（⌘Enter 保存，Esc 取消）"></textarea>
      <div class="dnote-acts"><button class="btn primary" data-diff-save>保存批注</button><button class="btn" data-diff-cancel>取消</button></div></td>`;
    tr.dataset.sec = row.dataset.sec; tr.dataset.file = row.dataset.file; tr.dataset.ln = row.dataset.ln; tr.dataset.side = row.dataset.side;
    tr.dataset.code = row.querySelector('.code').textContent;
    row.after(tr);
    tr.querySelector('textarea').focus();
    return;
  }
  if (ev.target.closest('[data-diff-cancel]')) { ev.target.closest('tr.dnote-edit').remove(); return; }
  if (ev.target.closest('[data-diff-save]')) {
    const tr = ev.target.closest('tr.dnote-edit');
    const text = tr.querySelector('textarea').value.trim();
    if (!text) return toast('批注是空的');
    const sec = +tr.dataset.sec;
    (diffNotes[diffRef] = diffNotes[diffRef] || []).push({ id: `${Date.now()}-${Math.random().toString(36).slice(2, 6)}`, sec, file: tr.dataset.file,
      ln: tr.dataset.ln, side: tr.dataset.side, code: tr.dataset.code, text, sha: ((diffData.sections || [])[sec] || {}).sha || '', sent: false });
    saveDiffNotes(); renderDiff(); return;
  }
  const del = ev.target.closest('[data-diff-del]');
  if (del) { diffNotes[diffRef] = (diffNotes[diffRef] || []).filter((x) => x.id !== del.dataset.diffDel); saveDiffNotes(); renderDiff(); return; }
  if (ev.target.closest('[data-diff-clear]')) { diffNotes[diffRef] = (diffNotes[diffRef] || []).filter((x) => !x.sent); saveDiffNotes(); renderDiff(); return; }
  if (ev.target.closest('[data-diff-reload]')) { openDiff(diffRef); return; }
  const send = ev.target.closest('[data-diff-send]');
  if (send) {
    const notes = (diffNotes[diffRef] || []).filter((x) => !x.sent);
    if (!notes.length) return;
    send.disabled = true;
    try {
      await api('/api/send', { channel: diffRef, text: diffMessage(notes) });
      notes.forEach((x) => { x.sent = true; });
      saveDiffNotes(); renderDiff();
      toast(`已把 ${notes.length} 条批注发给执行者`);
      if (typeof refresh === 'function') refresh();
    } catch (e) { send.disabled = false; toast(e.message); }
  }
});
document.addEventListener('keydown', (ev) => {
  const ta = ev.target.closest && ev.target.closest('tr.dnote-edit textarea');
  if (!ta) return;
  if (ev.key === 'Enter' && (ev.metaKey || ev.ctrlKey)) { ev.preventDefault(); ta.closest('tr').querySelector('[data-diff-save]').click(); }
  if (ev.key === 'Escape') { ev.preventDefault(); ev.stopPropagation(); ta.closest('tr').remove(); }
}, true);
async function camAction(btn) {
  btn.disabled = true;
  try {
    const d = await api('/api/camera', { action: btn.dataset.cam, ref: btn.dataset.ref, film: btn.dataset.film, bot: btn.dataset.bot });
    toast(d.result); await refresh();
  } catch (e) { toast(e.message); } finally { btn.disabled = false; }
}
function autosize() {
  const input = $('#input');
  input.style.height = '';
  if (input.value) input.style.height = `${input.scrollHeight + input.offsetHeight - input.clientHeight}px`;
}

// ---------- 聊天框：附件（粘贴 / 拖进来 / 附件按钮）、打断、斜杠命令、草稿 ----------
let attach = [];   // {id, name, size, mime, image, path, url, status: up|ok|err, job}
let attachSeq = 0;
let drafts = loadJSON('mashu.drafts', {});
function setDraft(v) { if (v) drafts[current] = v; else delete drafts[current]; save('mashu.drafts', drafts); }
function fmtSize(n) { return n < 1024 ? `${n}B` : n < 1048576 ? `${(n / 1024).toFixed(0)}KB` : `${(n / 1048576).toFixed(1)}MB`; }
function chWho(ch) {
  if (ch === MAIN) return '麻薯 · 主脑';
  const [f, s] = seqOf(ch);
  if (!f) return ch;
  if (s) return `${seqLabel(f, s)} 的执行者`;
  return botsOf(f).length > 1 ? botOfCh(f, ch).name : `${f.title} 的子脑`;
}
function renderTray() {
  const t = $('#attachTray');
  t.hidden = !attach.length;
  t.innerHTML = attach.map((a) => `<div class="att st-${a.status}" title="${esc(a.path || a.name)}">
    ${a.image && a.url ? `<img src="${esc(a.url)}" alt="">` : `<span class="att-ic">${a.folder ? icon('folder', 15) : fileIcon(a.name)}</span>`}
    <span class="att-t"><span class="att-n">${esc(a.name)}${a.folder ? '/' : ''}</span><span class="att-s">${a.status === 'up' ? (a.folder ? `上传中 ${a.done}/${a.count}…` : '上传中…') : a.status === 'err' ? '上传失败' : a.folder ? `${a.count} 个文件 · ${fmtSize(a.size)}` : fmtSize(a.size)}</span></span>
    <button class="att-x" data-unattach="${a.id}" title="移除">${icon('x', 14)}</button></div>`).join('');
}
function addFiles(files) {
  for (const file of files) {
    if (file.size > 50e6) { toast(`${file.name} 太大（上限 50MB）`); continue; }
    const image = (file.type || '').startsWith('image/');
    let name = file.name || 'file';
    if (/^image\.(png|jpe?g|gif|webp)$/i.test(name) || !file.name) name = `截图-${new Date().toTimeString().slice(0, 8).replace(/:/g, '')}.${(file.type.split('/')[1] || 'png').replace('jpeg', 'jpg')}`;
    const a = { id: ++attachSeq, name, size: file.size, mime: file.type, image, status: 'up', url: image ? URL.createObjectURL(file) : '' };
    attach.push(a);
    a.job = fetch('/api/upload', {
      method: 'POST', body: file,
      headers: { 'X-Mashu-Token': TOKEN, 'X-File-Name': encodeURIComponent(name), 'Content-Type': file.type || 'application/octet-stream' },
    }).then(async (r) => {
      const d = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(d.error || r.statusText);
      Object.assign(a, { path: d.path, image: d.image, status: 'ok' });
    }).catch((e) => { a.status = 'err'; toast(`${a.name} 上传失败：${e.message}`); }).finally(renderTray);
  }
  renderTray();
  ensureViewVisible('chat');
  $('#input').focus();
}
function busyHere() { const l = live[current]; return !!(l && !l.waiting); }
function renderComposer() {
  const b = busyHere();
  $('#stopBtn').hidden = !b;
  $('.composer').classList.toggle('busy', b);
}
async function interruptNow() {
  if (!busyHere()) return toast('现在没有在忙的');
  try { const d = await api('/api/camera', { action: 'interrupt', channel: current }); toast(`${d.result}，可以直接说下一句`); await refresh(); $('#input').focus(); } catch (e) { toast(e.message); }
}
async function camApi(body) {
  try { const d = await api('/api/camera', body); toast(d.result); await refresh(); } catch (e) { toast(e.message); }
}
function camOfChannel(ch) {
  if (ch === MAIN) return state.assistant;
  if (isHubCh(ch)) return null;      // 独立 bot 的会话细节后台另管，不走原来的会话诊断
  const [f, s] = seqOf(ch);
  return s ? s.crew : (f ? botOfCh(f, ch).producer : null);
}
// 斜杠命令：输入框打 / 弹出，↑↓ 选，Enter / Tab 执行
const SLASH = [
  { c: '/stop', d: '打断它这一轮（同 Esc），会话不关', run: interruptNow },
  { c: '/attach', d: '添加图片 / 文件（也可以直接粘贴、拖文件或文件夹进来）', run: () => $('#fileInput').click() },
  { c: '/screen', d: '看它的终端画面', run: () => { const c = camOfChannel(current); return c && c.alive ? zoom(c.id) : toast('这个对话现在没有运行中的会话'); } },
  { c: '/handoff', d: '让它整理交接文档，然后在原窗格换新会话接着做', run: () => camApi({ action: 'handoff', channel: current }) },
  { c: '/new', d: '直接新开一个会话（不带上一段对话）', run: () => camApi({ action: 'new-session', channel: current }) },
  { c: '/provider', d: '切换平台：/provider codex（claude / gemini / codex / opencode / default），新会话生效', run: (x) => setPref('provider', x) },
  { c: '/model', d: '切换模型：/model opus（按这个对话的平台：Claude 是 fable / opus / sonnet / haiku，Codex / OpenCode 用它们的模型名；default）', run: (x) => setPref('model', x) },
  { c: '/effort', d: '切换思考程度：/effort high（low / medium / high / xhigh / max / default）', run: (x) => setPref('effort', x) },
  { c: '/compact', d: '压缩它的上下文（Claude Code 的 /compact，要它空闲时）', run: () => camApi({ action: 'slash', cmd: '/compact', channel: current }) },
  { c: '/feature', d: '给这个项目开一个新功能', when: () => current !== MAIN, run: () => pitchModal(current.split('/')[0]) },
  { c: '/stopall', d: '打断所有正在忙的会话', run: () => camApi({ action: 'interrupt-all' }) },
  { c: '/digest', d: '现在要一份简报', run: () => camApi({ action: 'digest-now' }) },
];
const slash = { items: [], sel: 0 };
function drawSlash() {
  const v = $('#input').value;
  const menu = $('#slashMenu');
  if (!/^\/\S*$/.test(v)) return closeSlash();
  const prev = slash.items[slash.sel]?.c;
  slash.items = SLASH.filter((x) => (!x.when || x.when()) && x.c.startsWith(v.toLowerCase()));
  if (!slash.items.length) return closeSlash();
  slash.sel = Math.max(0, slash.items.findIndex((x) => x.c === prev));
  menu.hidden = false;
  menu.innerHTML = slash.items.map((x, i) => `<div class="sl-item ${i === slash.sel ? 'sel' : ''}" data-slash="${i}"><b>${esc(x.c)}</b><span>${esc(x.d)}</span></div>`).join('')
    + `<div class="sl-foot">对 <b>${esc(chWho(current))}</b> · ↑↓ 选 · Enter 执行 · Esc 关</div>`;
}
function closeSlash() { const m = $('#slashMenu'); if (m) { m.hidden = true; slash.items = []; } }
function runSlash(i) {
  const x = slash.items[i];
  closeSlash();
  if (!x) return;
  if (x.c === '/model' || x.c === '/effort' || x.c === '/provider') { $('#input').value = x.c + ' '; autosize(); return; }   // 这两个要带参数
  $('#input').value = ''; autosize(); setDraft('');
  x.run('');
}
async function setPref(kind, v) {
  const pl = platOf(chProvider(current));
  if (kind === 'model') kind = pl.model_key;
  const list = { [pl.model_key]: pl.models, effort: state.effort_choices, provider: state.provider_choices }[kind] || [];
  if (!v) return toast(`用法：/${kind} ${list[0] || ''}（可选：${list.join(' / ')} / default）`);
  return camApi({ action: 'pref', channel: current, [kind]: v === 'default' ? '' : v });
}
async function sessAction(btn) {
  const kind = btn.dataset.sess;
  if (kind === 'new-session') {
    const ch = current, role = chRole(ch);
    const eff = effectiveExec(ch, role), defPr = rolePreset(role);
    const p = (state.prefs || {})[ch] || {};
    const initEx = { preset: eff.customized ? '' : (p.preset || ''), cli: eff.cli, model: eff.model, effort: eff.effort, speed: eff.speed, account: eff.account, code_mode: eff.code };
    openModal(`<h2>新会话</h2><div class="form api-form"><p>新会话不会带上当前对话上下文。</p>${execPickerHtml('ns', initEx, defPr)}<div class="api-actions"><button class="btn" data-close>取消</button><button class="btn primary" id="newSessionGo">开始新会话</button></div></div>`);
    $('#modalBox').classList.add('api-dialog');
    wireExecPicker('ns', defPr);
    $('#newSessionGo').onclick = async () => {
      const button = $('#newSessionGo'); button.disabled = true;
      try {
        const d = await api('/api/camera', { action: 'new-session', channel: ch, exec: readExecPicker('ns', defPr) });
        closeModal();
        if (d.result) toast(d.result);
        await refresh();
      } catch (e) { toast(e.message); button.disabled = false; }
    };
    return;
  }
  btn.disabled = true;
  await camApi({ action: kind, channel: current });
  btn.disabled = false;
}
// 拖文件进窗口：拖到笔记里交给笔记插图；拖到其余区域切到聊天并提示发给谁，松手就加进附件
let dragDepth = 0;
function hasFiles(ev) { return [...(ev.dataTransfer?.types || [])].includes('Files'); }
document.addEventListener('dragenter', (ev) => {
  if (!hasFiles(ev)) return;
  if (ev.target?.closest?.('#view-notes')) return;
  ev.preventDefault();
  if (dragDepth++ === 0) {
    ensureViewVisible('chat');
    $('#dropWho').textContent = chWho(current);
    $('#dropZone').hidden = false;
  }
});
document.addEventListener('dragover', (ev) => {
  if (!hasFiles(ev)) return;
  if (ev.target?.closest?.('#view-notes')) return;
  ev.preventDefault(); ev.dataTransfer.dropEffect = 'copy';
});
document.addEventListener('dragleave', (ev) => {
  if (!hasFiles(ev)) return;
  if (ev.target?.closest?.('#view-notes')) return;
  if (--dragDepth <= 0) { dragDepth = 0; $('#dropZone').hidden = true; }
});
document.addEventListener('drop', (ev) => {
  if (!hasFiles(ev)) return;
  if (ev.target?.closest?.('#view-notes')) { dragDepth = 0; $('#dropZone').hidden = true; return; }
  ev.preventDefault();            // 别让浏览器直接打开文件
  dragDepth = 0; $('#dropZone').hidden = true;
  const entries = [...(ev.dataTransfer.items || [])].map((it) => it.webkitGetAsEntry?.()).filter(Boolean);
  const dirs = entries.filter((e) => e.isDirectory);
  // 文件夹不复制：浏览器拿不到它的本机路径，只能提示用户用访达的「拷贝为路径名」
  if (dirs.length) toast(`${dirs.map((e) => e.name).join('、')} 是文件夹，没有传。请在访达里选中它，按 ⌥⌘C 拷贝为路径名，粘贴到消息里`);
  if (!dirs.length) return addFiles([...ev.dataTransfer.files]);
  addFiles(entries.filter((e) => e.isFile).map((e) => ev.dataTransfer.files[entries.indexOf(e)]).filter(Boolean));
});
// 大图里滚轮 / 双指缩放、拖动、双击切换大小；list 是同一组图时左右翻页
function lbZoom() {
  const st = $('.lb-stage'), el = st?.firstElementChild, pts = new Map(); let x = 0, y = 0, k = 1, g = null;
  if (!st) return;
  const paint = () => { el.style.transform = k === 1 ? '' : `translate(${x}px,${y}px) scale(${k})`; st.classList.toggle('zoomed', k > 1); };
  const at = (n, cx, cy) => { const r = st.getBoundingClientRect(), px = cx - r.left - r.width / 2, py = cy - r.top - r.height / 2, to = Math.max(1, Math.min(8, n)); x = to === 1 ? 0 : px - ((px - x) / k) * to; y = to === 1 ? 0 : py - ((py - y) / k) * to; k = to; paint(); };
  const two = () => { const [a, b] = [...pts.values()]; return [Math.hypot(a.x - b.x, a.y - b.y), (a.x + b.x) / 2, (a.y + b.y) / 2]; };
  st.addEventListener('wheel', (ev) => { ev.preventDefault(); at(k * Math.exp(-ev.deltaY * (ev.ctrlKey ? 0.012 : 0.0022)), ev.clientX, ev.clientY); }, { passive: false });
  st.addEventListener('dblclick', (ev) => at(k > 1 ? 1 : 2.5, ev.clientX, ev.clientY));
  st.addEventListener('pointerdown', (ev) => { ev.preventDefault(); st.setPointerCapture(ev.pointerId); pts.set(ev.pointerId, { x: ev.clientX, y: ev.clientY }); g = pts.size === 2 ? { d: two()[0], k } : { x: ev.clientX - x, y: ev.clientY - y }; });
  st.addEventListener('pointermove', (ev) => { if (!pts.has(ev.pointerId)) return; pts.set(ev.pointerId, { x: ev.clientX, y: ev.clientY }); if (g.d && pts.size === 2) { const [d, cx, cy] = two(); at(g.k * (d / g.d), cx, cy); } else if (!g.d && k > 1) { x = ev.clientX - g.x; y = ev.clientY - g.y; paint(); } });
  for (const t of ['pointerup', 'pointercancel']) st.addEventListener(t, (ev) => { pts.delete(ev.pointerId); if (!pts.size) g = null; });
}
function lightboxSvg(svg, title) {
  if (!svg || !svg.startsWith('<svg')) return;
  openModal(`<div class="lightbox"><header class="lb-head"><b>${esc(title || '')}</b><button type="button" class="btn lb-close" data-close>${icon('x', 16)}关闭</button></header><div class="lb-stage"><div class="lb-svg">${svg}</div></div></div>`);
  $('#modalBox').classList.add('wide'); lbZoom();
}
function lightbox(p, gallery) {
  if (PANE_EMBED) return toParent('pane:lightbox', { p, gallery });      // 小窗口里的图，到主页面放大看
  const list = gallery ? JSON.parse(gallery) : [], at = list.findIndex((x) => x[0] === p), many = at >= 0 && list.length > 1;
  const nav = (d, ic, name) => `<button type="button" class="btn lb-close" data-lb="${(at + d + list.length) % list.length}" aria-label="${name}">${icon(ic, 16)}</button>`;
  openModal(`<div class="lightbox"${many ? ` data-list="${esc(gallery)}"` : ''}><header class="lb-head">${many ? `<b>${at + 1} / ${list.length}　${esc(list[at][1])}</b>${nav(-1, 'chev-l', '上一张')}${nav(1, 'chev-r', '下一张')}` : ''}<button type="button" class="btn lb-close" data-close>${icon('x', 16)}关闭</button></header>
    <div class="lb-stage"><img src="${esc(blobUrl(p))}" alt="${esc(baseName(p))}"></div>
    <div class="lb-bar"><span class="path">${/^\/api\//.test(p) ? '' : esc(p)}</span>
      ${/^(\/api\/|https?:)/.test(p) ? '' : `<button class="btn" data-copy="${esc(p)}">复制路径</button>
      <button class="btn" data-reveal="${esc(p)}">${REVEAL_LABEL}</button>`}
      <a class="btn" href="${esc(blobUrl(p))}" target="_blank" rel="noopener">新标签打开</a></div></div>`);
  $('#modalBox').classList.add('wide'); lbZoom();
}
function lbGo(i) { const list = $('.lightbox')?.dataset.list; if (list) lightbox(JSON.parse(list)[i][0], list); }
document.addEventListener('keydown', (ev) => {
  const nav = { ArrowLeft: 0, ArrowRight: 1 }[ev.key], b = nav === undefined ? null : document.querySelectorAll('.lightbox [data-lb]')[nav];
  if (b && !$('#modal').hidden) { ev.preventDefault(); lbGo(Number(b.dataset.lb)); }
});
// 聊天里的 .md 附件：点开直接在网页里排版显示，图片（绝对路径或相对 md 所在目录）经 /api/blob 显示
async function mdViewer(p) {
  let text;
  try {
    const r = await fetch(blobUrl(p));
    if (!r.ok) throw new Error(`打不开：${baseName(p)}`);
    text = await r.text();
  } catch (e) { return toast(e.message); }
  const dir = p.replace(/[^/]*$/, '');
  text = text.replace(/!\[([^\]]*)\]\((?!\/|~\/|[a-z]+:)([^)\s]+)\)/gi, (m, alt, rel) => `![${alt}](${resolveRelPath(dir, rel)})`);
  openModal(`<div class="md-viewer"><div class="lb-bar"><span class="path">${esc(p)}</span>
      <button class="btn" data-copy="${esc(p)}">复制路径</button>
      <button class="btn" data-reveal="${esc(p)}">${REVEAL_LABEL}</button>
      <button class="btn" data-close>关闭</button></div>
    <div class="md-viewer-body" data-md-dir="${esc(dir)}">${md(text)}</div></div>`);
  $('#modalBox').classList.remove('wide');
}
document.addEventListener('error', (ev) => {
  const img = ev.target;
  if (!img.classList?.contains('md-img')) return;
  const wrap = img.closest('.img-wrap');
  if (!wrap) return;
  const raw = wrap.dataset.img;
  // 旧版把文件 URL 只去前缀就存进缩略图列表。原路径读取失败后，按 URL 路径解码一次。
  if (wrap.closest('.img-strip') && !img.dataset.pathRetried && /%[\da-f]{2}/i.test(raw)) {
    let path = raw;
    try { path = decodeURI(raw); } catch { /* 非法转义沿用原错误提示 */ }
    if (path !== raw) {
      img.dataset.pathRetried = '1';
      wrap.dataset.img = path;
      wrap.title = path;
      if (wrap.dataset.name === baseName(raw)) wrap.dataset.name = img.alt = baseName(path);
      img.src = blobUrl(path);
      return;
    }
  }
  wrap.classList.add('broken');
}, true);

document.addEventListener('click', async (ev) => {
  if (ev.target.closest('summary')) return;
  const preview = ev.target.closest('[data-preview]');
  if (preview) {
    if (PANE_EMBED) return toParent('pane:preview', { id: preview.dataset.preview, device: preview.dataset.device });
    if (!GW_EMBED) return toast('请登录网关，从统一界面的设备对话里打开试玩');
    if (document.body.dataset.chatDisplay) await toggleChatDisplay(document.body.dataset.chatDisplay);
    window.parent.postMessage({type:'mashu:preview', id:preview.dataset.preview, device:preview.dataset.device}, GW_EMBED);
    return;
  }
  const lo = ev.target.closest('[data-lib-owner]');
  if (lo) {
    const box = lo.parentElement;
    libOpen[lo.dataset.libOwner] = box.classList.toggle('open');
    lo.querySelector('.caret')?.classList.toggle('open', box.classList.contains('open'));
    save('mashu.libOpen', libOpen);
    return;
  }
  const lib = ev.target.closest('[data-lib-root]');
  if (lib) { libSel = { root: lib.dataset.libRoot, path: lib.dataset.libPath }; save('mashu.lib', libSel);
    document.querySelectorAll('.lib-item').forEach((x) => x.classList.toggle('active', x === lib)); return showLibFile(); }
  const ml = ev.target.closest('[data-md-link]');
  if (ml) {
    const viewer = ml.closest('[data-md-dir]');
    if (viewer && viewer.dataset.mdDir) {
      ev.preventDefault();
      const target = resolveRelPath(viewer.dataset.mdDir, ml.dataset.mdLink);
      if (/\.(md|markdown)$/i.test(target)) return mdViewer(target);
      return revealFile(target);
    }
    if (view === 'library' && libSel) {
      const dir = libSel.path.includes('/') ? libSel.path.replace(/[^/]+$/, '') : '';
      libSel = { root: libSel.root, path: resolveRelPath(dir, ml.dataset.mdLink) }; save('mashu.lib', libSel);
      return renderLibrary();
    }
    const [f] = seqOf(current);
    if (f && f.path) {
      ev.preventDefault();
      const target = resolveRelPath(`${f.path.replace(/\/+$/, '')}/`, ml.dataset.mdLink);
      if (/\.(md|markdown)$/i.test(target)) return mdViewer(target);
      return revealFile(target);
    }
  }
  const ol = ev.target.closest('[data-open-lib]');
  if (ol) return openLib(ol.dataset.openLib, ol.dataset.path);
  const t = ev.target.closest('[data-device-avatar],[data-bk-approve],[data-pmail],[data-mail],[data-mbox],[data-mtab],[data-quick],[data-go],[data-toggle],[data-cam],[data-answer],[data-reply],[data-q-pick],[data-q-submit],[data-reject],[data-reject-go],[data-expand],[data-doc],[data-next],[data-pitch],[data-addbot],[data-botedit],[data-wxfer],[data-greenlight],[data-zoom],[data-close],[data-decide],[data-dfilter],[data-sfilter],[data-prio],[data-view-go],#glGo,#ptGo,#greenlightBtn,#botAddGo,#botSave,#botSetDefault,#botDelAsk,#botDelGo,#wxGo,[data-bm]');
  if (!t) { if (ev.target.id === 'modal') closeModal(); return; }
  if ('deviceAvatar' in t.dataset) {
    openModal(`<h2>设备头像</h2><div class="form" id="deviceAvatarForm">
      ${mashuAv()}
      <label>选择图片<input type="file" accept="image/jpeg,image/png,image/webp,image/gif"></label>
      <div class="api-actions"><button type="button" class="btn" id="deviceAvatarReset">恢复默认</button></div>
    </div>`);
    const form = $('#deviceAvatarForm');
    form.querySelector('input').onchange = (e) => { if (e.target.files[0]) saveDeviceAvatar(form, e.target.files[0]); };
    $('#deviceAvatarReset').onclick = () => saveDeviceAvatar(form);
    return;
  }
  if (t.dataset.bkApprove) return batchApproveKickoff(t.dataset.bkApprove, t);
  if (t.dataset.toggle) {
    ev.stopPropagation();
    collapsed[t.dataset.toggle] = !(collapsed[t.dataset.toggle] ?? (t.dataset.defaultClosed === 'true'));
    save('mashu.collapsed', collapsed);
    renderSide();
    return;
  }
  if (t.dataset.sfilter) { const v = t.dataset.sfilter === 'all' ? null : t.dataset.sfilter; sideFilter = sideFilter === v ? null : v; renderSide(); return; }
  if (t.dataset.pmbox || t.dataset.pmail) {
    return jumpFromPanelMail(t);
  }
  if (t.dataset.mail) { mailOpen.has(t.dataset.mail) ? mailOpen.delete(t.dataset.mail) : mailOpen.add(t.dataset.mail); return drawMail(); }
  if (t.dataset.mbox) { mailBox = t.dataset.mbox; save('mashu.mailbox', mailBox); mailOpen.clear(); mailData = null; drawMail(); return loadMail(); }
  if (t.dataset.mtab) { mailTab = t.dataset.mtab; save('mashu.mailtab', mailTab); return drawMail(); }
  if (t.dataset.go) {
    if (isMobile() && ev.target.closest('#side [data-go]')) {
      closeDrawer();
      if (slotOfView('chat') !== 'main') undockView('chat', true);
    }
    ensureViewVisible('chat', true);      // 地址由 go 记一次：按返回直接回到刚才那页
    return go(t.dataset.go, t.dataset.focus);
  }
  if (t.dataset.doc) return openDoc(t.dataset.doc, t.dataset.path);
  if (t.dataset.quick) {
    t.disabled = true;
    try { await api('/api/send', { channel: current, text: t.dataset.quick }); await refresh(); } catch (e) { toast(e.message); }
    return;
  }
  if (t.dataset.next !== undefined) return nextPending(Number(t.dataset.next) || 0);
  if (t.dataset.expand && view === 'mail') { expanded.add(Number(t.dataset.expand)); return drawMail(); }
  if (t.dataset.expand) { expanded.add(Number(t.dataset.expand)); renderMessages(); return flashTo(document.getElementById(`raised-${t.dataset.expand}`) ? `raised-${t.dataset.expand}` : `card-${t.dataset.expand}`); }
  if (t.dataset.reject) {
    const box = (t.closest('.card') || document).querySelector(`#rej-${t.dataset.reject}`);
    box.hidden = !box.hidden;
    if (!box.hidden) box.querySelector('input').focus();
    return;
  }
  if (t.dataset.rejectGo) {
    const why = (t.closest('.card') || document).querySelector(`[data-reject-input="${t.dataset.rejectGo}"]`).value.trim();
    return answer(t.dataset.rejectGo, why ? `${t.dataset.label}：${why}` : t.dataset.label, t.closest('.card'));
  }
  if (t.dataset.cam) return camAction(t);
  if (t.dataset.qPick) {                       // 多问题请示：点一个选项（只记本地，提交时才发）
    qPickOf(t.dataset.qPick)[Number(t.dataset.q)] = { a: t.dataset.label, other: false };
    return paintQuestions(t.dataset.qPick);
  }
  if (t.dataset.qSubmit) return answerQuestions(t.dataset.qSubmit, t.closest('.card'));
  if (t.dataset.answer) {
    if (t.dataset.need !== undefined) {
      const v = (t.closest('.card') || document).querySelector(`[data-confirm-input="${t.dataset.answer}"]`)?.value.trim();
      if (v !== t.dataset.need) return toast(`不可逆操作：先输入项目 id「${t.dataset.need}」`);
    }
    return answer(t.dataset.answer, t.dataset.text, t.closest('.card'));
  }
  if (t.dataset.reply) { const i = (t.closest('.card') || document).querySelector(`[data-reply-input="${t.dataset.reply}"]`); return answer(t.dataset.reply, i.value.trim(), t.closest('.card')); }
  if (t.dataset.pitch) return pitchModal(t.dataset.pitch, t.dataset.bot);
  if (t.dataset.wxfer) return xferModal(t.dataset.wxfer);
  if (t.id === 'wxGo') return xferGo(t);
  if (t.dataset.addbot) return addBotModal(t.dataset.addbot);
  if (t.dataset.botedit) return botEditModal(t.dataset.botedit, t.dataset.bot);
  if (t.dataset.bm) return BM_ACTIONS[t.dataset.bm]?.(t);
  if (t.id && t.id.startsWith('bot') && BOT_ACTIONS[t.id]) return BOT_ACTIONS[t.id](t);
  if (t.dataset.zoom) return zoom(t.dataset.zoom);
  if ('close' in t.dataset) return closeModal();
  if (t.dataset.viewGo) return setView(t.dataset.viewGo);
  if (t.dataset.dfilter) { decisionFilter = t.dataset.dfilter; return renderDecisions(); }
  if (t.dataset.prio) { try { await api('/api/priority', { ref: t.dataset.prio, value: Number(t.dataset.v) }); await refresh(); } catch (e) { toast(e.message); } return; }
  if (t.dataset.decide) {
    const note = document.querySelector(`[data-dnote="${t.dataset.decide}"]`)?.value || '';
    try { await api('/api/decision', { id: Number(t.dataset.decide), status: t.dataset.status, note }); toast(t.dataset.status); renderDecisions(); refresh(); } catch (e) { toast(e.message); }
    return;
  }
  if (t.dataset.greenlight) {
    try { const d = await api('/api/greenlight', { path: t.dataset.greenlight }); toast('已登记，麻薯接手了'); candidates = null; await refresh(); go(d.film); } catch (e) { toast(e.message); }
    return;
  }
  if (t.id === 'greenlightBtn') return greenlightModal();
  if (t.id === 'glGo') {
    try { const d = await api('/api/greenlight', { path: $('#glPath').value.trim(), title: $('#glTitle').value.trim() }); closeModal(); candidates = null; toast('已登记，麻薯接手了'); await refresh(); go(d.film); } catch (e) { toast(e.message); }
    return;
  }
  if (t.id === 'ptGo') {
    try {
      const ex = readExecPicker('pt', rolePreset('crew'));
      const d = await api('/api/pitch', { film: t.dataset.film, slug: $('#ptSlug').value.trim(), title: $('#ptTitle').value.trim(), brief: $('#ptBrief').value.trim(), workflow: !!$('#ptFlow')?.checked, exec: ex, bot: t.dataset.bot || undefined });
      closeModal();
      toast(d.reused ? (d.crew ? `已复用原功能，接手人「${d.crew}」` : '已复用原功能') : `方案执行者「${d.crew}」排队中`);
      await refresh(); go(`${t.dataset.film}/${d.key}`);
    } catch (e) { toast(e.message); }
  }
});
document.addEventListener('keydown', (ev) => {
  if (ev.key === 'Escape' && !$('#modal').hidden) closeModal();
  if (ev.target.dataset?.replyInput && ev.key === 'Enter' && !ev.isComposing) answer(ev.target.dataset.replyInput, ev.target.value.trim(), ev.target.closest('.card'));
  if (ev.target.dataset?.rejectInput && ev.key === 'Enter' && !ev.isComposing) (ev.target.closest('.card') || document).querySelector(`[data-reject-go="${ev.target.dataset.rejectInput}"]`).click();
});
document.addEventListener('change', (ev) => {
  if (ev.target.dataset?.bkAll) {
    const fid = ev.target.dataset.bkAll;
    const on = ev.target.checked;
    const grp = document.querySelector(`[data-bk-group="${fid}"]`);
    grp?.querySelectorAll('[data-bk-check]').forEach((cb) => { cb.checked = on; batchKickChecked[cb.dataset.bkCheck] = on; });
    const n = grp ? grp.querySelectorAll('[data-bk-check]:checked').length : 0;
    const btn = grp?.querySelector(`[data-bk-approve="${fid}"]`);
    if (btn) { btn.textContent = bkLabel(n, grp.querySelectorAll('[data-bk-check]').length); btn.disabled = n === 0; }
    return;
  }
  if (ev.target.dataset?.bkCheck) {
    const rid = ev.target.dataset.bkCheck;
    const fid = ev.target.dataset.bkFilm;
    batchKickChecked[rid] = ev.target.checked;
    const grp = document.querySelector(`[data-bk-group="${fid}"]`);
    if (grp) {
      const allCbs = [...grp.querySelectorAll('[data-bk-check]')];
      const n = allCbs.filter((cb) => cb.checked).length;
      const allCb = grp.querySelector(`[data-bk-all="${fid}"]`);
      if (allCb) allCb.checked = n === allCbs.length;
      const btn = grp.querySelector(`[data-bk-approve="${fid}"]`);
      if (btn) { btn.textContent = bkLabel(n, allCbs.length); btn.disabled = n === 0; }
    }
    return;
  }
  if (ev.target.dataset && 'mpend' in ev.target.dataset) { mailPendingOnly = ev.target.checked; drawMail(); }
  if (ev.target.dataset?.pref) {
    const t = ev.target;
    if (t.dataset.pref === 'preset' && t.value === '__custom__') return;
    t.blur();
    camApi({ action: 'pref', channel: t.dataset.ch, [t.dataset.pref]: t.value });
  }
});
$('#input').addEventListener('keydown', (ev) => {
  if (ev.isComposing) return;
  if (!$('#slashMenu').hidden && slash.items.length) {
    if (ev.key === 'ArrowDown' || ev.key === 'ArrowUp') { ev.preventDefault(); slash.sel = (slash.sel + (ev.key === 'ArrowDown' ? 1 : -1) + slash.items.length) % slash.items.length; return drawSlash(); }
    if (ev.key === 'Tab' || (ev.key === 'Enter' && !ev.shiftKey)) { ev.preventDefault(); return runSlash(slash.sel); }
    if (ev.key === 'Escape') { ev.preventDefault(); return closeSlash(); }
  }
  if (ev.key === 'Enter' && !ev.shiftKey) { ev.preventDefault(); return send(); }
  if (ev.key === 'Escape' && busyHere()) { ev.preventDefault(); return interruptNow(); }
  if (ev.key === 'ArrowUp' && !ev.target.value) {     // 空输入框按 ↑：拿回我在这个对话说的上一句
    const mine = channelMessages(current).filter((m) => m.sender === 'executive');
    if (mine.length) { ev.preventDefault(); ev.target.value = mine[mine.length - 1].text; autosize(); setDraft(ev.target.value); }
  }
});
$('#input').addEventListener('input', () => { autosize(); setDraft($('#input').value); drawSlash(); });
$('#input').addEventListener('paste', (ev) => {
  const files = [...(ev.clipboardData?.files || [])];
  if (!files.length) return;
  ev.preventDefault();
  addFiles(files);
});
$('#attachBtn').addEventListener('click', () => $('#fileInput').click());
$('#imageBtn').addEventListener('click', () => { const i = $('#fileInput'); i.accept = 'image/*'; i.click(); i.accept = ''; });
$('#fileInput').addEventListener('change', (ev) => { addFiles([...ev.target.files]); ev.target.value = ''; });
$('#stopBtn').addEventListener('click', interruptNow);
$('#sendBtn').addEventListener('click', send);
// 消息列表离底部远时，右下角出现「跳到最新」箭头，点一下直接到底（不做滚动动画）
function syncToBottom() {
  const box = $('#messages'), btn = $('#toBottom');
  const far = box.offsetParent && box.scrollHeight - box.scrollTop - box.clientHeight > 300;
  btn.hidden = !far;
  if (far) btn.style.bottom = `${box.offsetParent.clientHeight - (box.offsetTop + box.clientHeight) + 14}px`;
}
$('#messages').addEventListener('scroll', syncToBottom, { passive: true });
document.addEventListener('click', (ev) => { const b = $('#projectBoard'); if (b?.open && !b.contains(ev.target)) b.open = false; });
$('#messages').addEventListener('scroll', autoLoadEarlier, { passive: true });
$('#loadEarlier').addEventListener('click', (ev) => { if (ev.target.closest('[data-load-earlier]')) loadEarlier(current); });
window.addEventListener('resize', syncToBottom);
new MutationObserver(syncToBottom).observe($('#messages'), { childList: true });
$('#toBottom').addEventListener('click', () => { const box = $('#messages'); box.scrollTop = box.scrollHeight; syncToBottom(); });
$('#search').addEventListener('input', (ev) => { query = ev.target.value; renderSide(); });
$('#drawerFilter').addEventListener('change', (ev) => {
  sideFilter = ev.target.value === 'all' ? null : ev.target.value;
  renderSide();
});
$('#drawerQuota').addEventListener('click', (ev) => {
  const button = ev.currentTarget;
  button.setAttribute('aria-expanded', button.getAttribute('aria-expanded') === 'false');
});


// ---------- 主题、命令面板、快捷键 ----------
let themePref = load('mashu.theme', 'auto');
const darkMQ = window.matchMedia ? window.matchMedia('(prefers-color-scheme: dark)') : null;
function applyTheme() {
  const dark = themePref === 'dark' || (themePref === 'auto' && darkMQ && darkMQ.matches);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  const b = $('#assistantItem [data-theme-toggle]');
  if (b) { b.innerHTML = icon({ auto: 'contrast', light: 'sun', dark: 'moon' }[themePref], 16); b.title = `主题：${{ auto: '跟随系统', light: '浅色', dark: '深色' }[themePref]}（点击切换）`; }
}
darkMQ?.addEventListener?.('change', () => { applyTheme(); renderTaskDetail(); });
function cycleTheme() { themePref = { auto: 'light', light: 'dark', dark: 'auto' }[themePref]; save('mashu.theme', themePref); applyTheme(); renderTaskDetail(); toast(`主题：${{ auto: '跟随系统', light: '浅色', dark: '深色' }[themePref]}`); }
let restartBusy = false;
function confirmRepeatRestart(data, opts) {
  // 同版本 10 分钟内重复重启（#110）：服务端 409。重启不换版本、不会带走在跑的会话，确认框把它们列出来。
  const shortSha = data.sha ? String(data.sha).slice(0, 7) : '未知';
  const mins = Math.max(1, Number(data.minutes_ago || 1));
  const sessions = Array.isArray(data.sessions) ? data.sessions : [];
  const names = sessions.slice(0, 12).map(s => `${s.name || '未命名'}（${s.ref || s.role || ''}）`);
  const more = sessions.length > names.length ? `…等 ${sessions.length} 个` : '';
  openModal(`<h2>确认再次重启服务</h2>
    <p style="margin:6px 0 0;color:var(--text-2)">${esc(String(mins))} 分钟前刚重启过，版本仍是 <code>${esc(shortSha)}</code>，这次重启不会带上新代码。</p>
    <p class="restart-kept" style="margin-top:8px">${sessions.length
      ? `在跑的会话 ${sessions.length} 个（${esc(names.join('、'))}${esc(more)}）：只重启网页服务与调度器，它们不会退出或换手。`
      : '当前没有在跑的会话，重启不影响任何会话。'}</p>
    <p class="hint" style="margin-top:6px">要更新代码请等主脑发布，这里不换版本。</p>
    <div class="api-actions" style="margin-top:14px">
      <button class="btn" data-close>取消</button>
      <button class="btn primary" id="confirmRepeatRestartBtn">仍要重启（不换版本）</button>
    </div>`);
  const okBtn = $('#confirmRepeatRestartBtn');
  if (okBtn) okBtn.onclick = () => { closeModal(); restartServer({ ...opts, force: true }); };
}
function confirmPendingRestart(data, opts) {
  // #12：有未上线提交或未结的发布请求：重启只重启当前版本、不带新代码，服务端 409 说明、不执行。
  // 这是说明不是失败框；「仍要重启」是小字链接，带 force 再请求（只重启，不换版本）。
  const text = data.error || '现在不用点重启：重启只重启当前版本，不带新代码。';
  openModal(`<h2>现在不用点重启</h2>
    <p style="margin:6px 0 0;color:var(--text-2)">${esc(text)}</p>
    <p class="hint" style="margin-top:8px">发布后会在这里报版本号；要更新代码，请等主脑执行 mashu-dev release。</p>
    <div class="api-actions" style="margin-top:14px">
      <button class="btn primary" data-close>知道了</button>
    </div>
    <p class="hint" style="margin-top:10px"><a href="#" id="pendingForceRestartBtn">服务卡住了，仍要重启（只重启当前版本）</a></p>`);
  const fb = $('#pendingForceRestartBtn');
  if (fb) fb.onclick = (ev) => { ev.preventDefault(); closeModal(); restartServer({ ...opts, force: true }); };
}
function showReleaseFailure(data, fallbackMsg) {
  const msg = (data && data.error) || fallbackMsg || '发布或重启失败';
  const detail = (data && data.check_output) || '';
  const fix = (data && data.fix) || '';
  const busy = restartBusy || !!(state.runtime && state.runtime.in_progress);
  toast(`重启发布失败：${msg.split('\n')[0]}`);
  openModal(`<h2>发布 / 重启失败</h2>
    <p style="margin:6px 0 0;color:var(--text-2)">${esc(msg.split('\n')[0])}</p>
    ${(data && data.failures && data.failures.length) ? `<p style="margin:6px 0 0">失败项：${esc(data.failures.join('；'))}</p>` : ''}
    ${(data && data.log_path) ? `<p class="hint" style="margin-top:4px">完整输出：${esc(data.log_path)}</p>` : ''}
    ${detail ? `<pre class="release-err">${esc(detail)}</pre>` : (msg.includes('\n') ? `<pre class="release-err">${esc(msg)}</pre>` : '')}
    ${fix ? `<p class="hint" style="margin-top:8px">建议：${esc(fix)}</p>` : ''}
    <div class="api-actions" style="margin-top:12px">
      <button class="btn" data-close>关闭</button>
      <button class="btn" id="restartSameBtn" ${busy ? 'disabled' : ''}>仅重启（不换版本）</button>
    </div>`);
  $('#modalBox').classList.add('wide');
  const sb = $('#restartSameBtn');
  if (sb) sb.onclick = () => { closeModal(); restartServer({ same: true }); };
}
async function restartServer(opts = {}) {
  const rt = state.runtime || null;
  if (restartBusy || (rt && rt.in_progress)) {
    toast('重启或发布正在进行中，请稍候');
    return;
  }
  restartBusy = true;
  renderSide();
  toast('正在重启网页服务…');
  const oldStart = state.server?.started;
  let res, data = {};
  try {
    const payload = { ...(opts || {}) };
    res = await fetch('/api/restart-server', {
      method: 'POST',
      headers: { 'X-Mashu-Token': TOKEN, 'Content-Type': 'application/json' },
      body: JSON.stringify(payload),
    });
    data = await res.json().catch(() => ({}));
  } catch (e) {
    restartBusy = false;
    renderSide();
    return showReleaseFailure(null, e.message);
  }
  if (res.status === 409 && data.code === 'repeat_same_restart') {
    restartBusy = false;
    renderSide();
    return confirmRepeatRestart(data, opts || {});
  }
  if (res.status === 409 && data.code === 'pending_release') {    // #12：有待发布内容，不是失败：说明为什么不执行
    restartBusy = false;
    renderSide();
    return confirmPendingRestart(data, opts || {});
  }
  if (!res.ok) {
    restartBusy = false;
    renderSide();
    return showReleaseFailure(data, res.statusText);
  }
  const shortSha = data.sha ? String(data.sha).slice(0, 7) : '';
  toast(data.quarantined ? `${data.note || '最新提交已隔离'}正在重启网页服务…` : data.mode === 'same' ? '正在重启网页服务，马上自动刷新…' : `已切到最新代码${shortSha ? `（${shortSha}）` : ''}，正在重启网页服务…`);
  const t0 = Date.now();
  const poll = async () => {      // 新进程（启动时间变了）能取到状态就刷新；刷新前旧页面一直保留数据，不会出现空白
    try {
      const s = await api('/api/state', undefined, 8000);
      if (s.server && (oldStart ? s.server.started !== oldStart : Date.now() - t0 > 2500)) return location.reload();
    } catch (e) {}
    if (Date.now() - t0 < 60000) setTimeout(poll, 400);
    else { restartBusy = false; renderSide(); toast('重启超时，请手动刷新页面'); }
  };
  setTimeout(poll, 600);
}
// ---------- 工作台布局控制、三向分割条拖拽与 Tab 自由停靠拖拽 ----------
function toggleSide(force) {
  layout.sideCollapsed = force ?? !layout.sideCollapsed;
  applyLayout();
  setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 220);
}

function toggleDock(slot = 'right') {
  const wasEmpty = layout[slot].length === 0;
  layout = layoutToggleDock(layout, slot);
  applyLayout({ enterSlot: wasEmpty && layout[slot].length ? slot : null });
  setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 220);
}

function dockViewTo(v, slot, insertIdx = null) {
  const prevSlot = slotOfView(v);
  const wasEmpty = slot !== 'main' && layout[slot].length === 0;
  const returnTo = v === 'preview' && layout.mainActive === v && previewTab?.previous.mainActive;
  layout = layoutDock(layout, v, slot, insertIdx);
  if (slot !== 'main' && layout.main.includes(returnTo)) layout.mainActive = returnTo;
  applyLayout({
    enterSlot: wasEmpty && slot !== 'main' ? slot : null,
    pulseSlot: prevSlot !== slot ? slot : null,
  });
  setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 220);
}

function undockView(v, activateInMain = false) {
  layout = layoutUndock(layout, v, activateInMain);
  applyLayout();
  setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 220);
}

function swapDockWithMain(slot) {
  layout = layoutSwap(layout, slot);
  applyLayout({ pulseSlot: slot });
  setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 220);
}

function resetWorkspaceLayout() {
  const before = { layout: structuredClone(layout), wins: structuredClone(wins) };
  for (const id of Object.keys(wins)) closeWin(id);
  layout = layoutReset();
  applyLayout();
  toast('已恢复默认布局', () => putLayout(before), '撤销');
  setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 220);
}

// 兼容外部或历史调用
function togglePanel(force) {
  if (typeof force === 'boolean') {
    if (force && layout.right.length) { layout.rightCollapsed = true; applyLayout(); }
    else if (!force) {
      if (layout.right.length) { layout.rightCollapsed = false; applyLayout(); }
      else toggleDock('right');
    }
    return;
  }
  toggleDock('right');
}

// 1) 左侧栏、右侧停靠栏、底部停靠栏三向分割条拖拽
function wireSplitGrip(el, opts) {
  if (!el) return;
  let drag = null;
  let raf = 0;
  const scheduleSync = () => {
    if (raf) return;
    raf = requestAnimationFrame(() => {
      raf = 0;
      moveTabInd();
      remeasureNotes();
      syncToBottom();
    });
  };
  el.addEventListener('dblclick', (ev) => {
    if (ev.target.closest('.sg-btn')) return;
    opts.onReset();
    applyLayout();
    scheduleSync();
  });
  el.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0 || ev.target.closest('.sg-btn') || isRotatedWorkspace()) return;
    ev.preventDefault();
    drag = { x: ev.clientX, y: ev.clientY, moved: false, startSize: opts.getSize() };
    el.setPointerCapture(ev.pointerId);
  });
  el.addEventListener('pointermove', (ev) => {
    if (!drag) return;
    const dist = opts.axis === 'x' ? Math.abs(ev.clientX - drag.x) : Math.abs(ev.clientY - drag.y);
    if (!drag.moved && dist < 4) return;
    if (!drag.moved) {
      drag.moved = true;
      document.body.classList.add('dragging-split', opts.axis === 'x' ? 'dragging-col' : 'dragging-row');
      opts.onStart?.();
    }
    const raw = opts.calc(ev, drag);
    el.classList.toggle('will-collapse', raw < opts.collapseThreshold);
    opts.applyPreview(raw);
    scheduleSync();
  });
  const finish = (ev) => {
    if (!drag) return;
    const d = drag; drag = null;
    el.classList.remove('will-collapse');
    document.body.classList.remove('dragging-split', 'dragging-col', 'dragging-row');
    if (!d.moved) return;
    const raw = opts.calc(ev, d);
    opts.onEnd(raw);
    applyLayout();
    setTimeout(() => { moveTabInd(); remeasureNotes(); syncToBottom(); }, 240);
  };
  el.addEventListener('pointerup', finish);
  el.addEventListener('pointercancel', finish);
}

wireSplitGrip($('#sideGrip'), {
  axis: 'x',
  collapseThreshold: 148,
  getSize: () => (layout.sideCollapsed ? 0 : layout.sideWidth),
  onStart: () => { if (layout.sideCollapsed) { layout.sideCollapsed = false; document.body.classList.remove('side-off'); } },
  calc: (ev) => ev.clientX,
  applyPreview: (w) => {
    const clamped = Math.max(120, Math.min(460, w));
    document.documentElement.style.setProperty('--sw', `${clamped}px`);
  },
  onEnd: (w) => {
    if (w < 148) { layout.sideCollapsed = true; }
    else { layout.sideCollapsed = false; layout.sideWidth = clampNum(w, 200, 460, 296); }
  },
  onReset: () => { layout.sideCollapsed = false; layout.sideWidth = LAYOUT_DEFAULTS.sideWidth; },
});

wireSplitGrip($('#rightGrip'), {
  axis: 'x',
  collapseThreshold: 180,
  getSize: () => (layout.rightCollapsed ? 0 : layout.rightWidth),
  onStart: () => { if (layout.rightCollapsed) { layout.rightCollapsed = false; document.body.classList.remove('dock-right-collapsed'); } },
  calc: (ev) => {
    const stage = $('#wsStage');
    const r = stage ? stage.getBoundingClientRect().right : window.innerWidth;
    return r - ev.clientX;
  },
  applyPreview: (w) => {
    const stage = $('#wsStage');
    const avail = stage ? stage.clientWidth : window.innerWidth;
    const maxW = Math.max(280, Math.min(avail - 260, Math.floor(avail * 0.74)));
    document.documentElement.style.setProperty('--dock-rw', `${Math.max(140, Math.min(maxW, w))}px`);
  },
  onEnd: (w) => {
    const stage = $('#wsStage');
    const avail = stage ? stage.clientWidth : window.innerWidth;
    const maxW = Math.max(280, Math.min(avail - 260, Math.floor(avail * 0.74)));
    if (w < 180) { layout.rightCollapsed = true; }
    else { layout.rightCollapsed = false; layout.rightWidth = clampNum(w, 260, maxW, 460); }
  },
  onReset: () => {
    const stage = $('#wsStage');
    const half = stage ? Math.round(stage.clientWidth * 0.45) : 480;
    layout.rightCollapsed = false;
    layout.rightWidth = clampNum(half, 360, 680, 480);
  },
});

wireSplitGrip($('#bottomGrip'), {
  axis: 'y',
  collapseThreshold: 110,
  getSize: () => (layout.bottomCollapsed ? 0 : layout.bottomHeight),
  onStart: () => { if (layout.bottomCollapsed) { layout.bottomCollapsed = false; document.body.classList.remove('dock-bottom-collapsed'); } },
  calc: (ev) => {
    const col = $('#wsCol');
    const b = col ? col.getBoundingClientRect().bottom : window.innerHeight;
    return b - ev.clientY;
  },
  applyPreview: (h) => {
    const col = $('#wsCol');
    const avail = col ? col.clientHeight : window.innerHeight;
    const maxH = Math.max(180, Math.min(avail - 180, Math.floor(avail * 0.68)));
    document.documentElement.style.setProperty('--dock-bh', `${Math.max(90, Math.min(maxH, h))}px`);
  },
  onEnd: (h) => {
    const col = $('#wsCol');
    const avail = col ? col.clientHeight : window.innerHeight;
    const maxH = Math.max(180, Math.min(avail - 180, Math.floor(avail * 0.68)));
    if (h < 110) { layout.bottomCollapsed = true; }
    else { layout.bottomCollapsed = false; layout.bottomHeight = clampNum(h, 160, maxH, 300); }
  },
  onReset: () => { layout.bottomCollapsed = false; layout.bottomHeight = LAYOUT_DEFAULTS.bottomHeight; },
});

// 2) 拖标签和开窗口：排序、并进任意一格、往任意一格的上下左右切、变成浮动窗口；左侧的麻薯 / bot / worker 也能直接拖进来开窗
let suppressTabClick = false;
(() => {
  let d = null;
  let ghost = null;
  let insertLine = null;

  function hideInsertLine() { if (insertLine) insertLine.style.display = 'none'; }
  function calcBarInsert(container, sel, clientX) {
    const btns = [...container.querySelectorAll(sel)];
    const cRect = container.getBoundingClientRect();
    let idx = btns.length;
    let lineX = btns.length ? btns[btns.length - 1].getBoundingClientRect().right + 1 : cRect.left + 8;
    for (let i = 0; i < btns.length; i++) {
      const r = btns[i].getBoundingClientRect();
      if (clientX < r.left + r.width / 2) { idx = i; lineX = r.left - 1; break; }
    }
    if (!insertLine) { insertLine = document.createElement('div'); insertLine.className = 'tab-insert-line'; document.body.appendChild(insertLine); }
    Object.assign(insertLine.style, { display: 'block', left: `${Math.round(lineX)}px`, top: `${Math.round(cRect.top + 5)}px`, height: `${Math.max(20, Math.round(cRect.height - 10))}px` });
    return idx;
  }

  const inside = (r, x, y, p = 0) => x >= r.left - p && x <= r.right + p && y >= r.top - p && y <= r.bottom + p;
  // 指针现在在哪一格：浮动窗口在最上面，先看它们
  function panes() {
    const out = Object.entries(layout.tiles).filter(([, t]) => t.rect).sort((a, b) => b[1].rect.z - a[1].rect.z).map(([id]) => id);
    if (layout.right.length && !layout.rightCollapsed) out.push('right');
    if (layout.bottom.length && !layout.bottomCollapsed) out.push('bottom');
    return [...out, ...treeLeaves(layout.tree)];
  }
  const paneEl = (s) => (s === 'main' ? $('#mainViews') : s === 'right' ? $('#dockRight') : s === 'bottom' ? $('#dockBottom') : $(`.ws-tile[data-tile="${s}"]`));
  const nameOf = (s) => ({ main: '主区', right: '右侧栏', bottom: '底部栏' }[s] || viewMeta(slotActive(layout, s)).label);

  function hitTest(ev) {
    const x = ev.clientX, y = ev.clientY, bar = $('#tabsBar').getBoundingClientRect();
    // 1. 各个标签栏：插到哪个位置
    if (y >= bar.top - 12 && y <= bar.bottom + 14 && x >= bar.left - 16 && x <= $('#tabs').getBoundingClientRect().right) return { kind: 'bar', slot: 'main', idx: calcBarInsert($('#tabsBar'), 'button[data-view]', x), label: d.from === 'main' ? '调整标签顺序' : '放进顶部标签栏' };
    const stage = $('#wsStage').getBoundingClientRect();
    const chip = $('#dropFloat').getBoundingClientRect();
    if (chip.width && inside(chip, x, y, 6) || ev.altKey && inside(stage, x, y)) { hideInsertLine(); return { kind: 'float', label: '变成浮动窗口', x: x - stage.left, y: y - stage.top }; }
    const slot = panes().find((s) => { const r = paneEl(s)?.getBoundingClientRect(); return r && r.width && inside(r, x, y); });
    const head = slot && slot !== 'main' ? paneEl(slot).querySelector('.dock-head') : null, hr = head?.getBoundingClientRect();
    if (hr && inside(hr, x, y, 2)) return { kind: 'bar', slot, idx: calcBarInsert(head, '.dock-tab', x), label: `加进「${nameOf(slot)}」` };
    hideInsertLine();
    if (!slot) return null;
    // 2. 一格里面：靠边切开，中间并进去当标签
    const r = paneEl(slot).getBoundingClientRect(), fx = (x - r.left) / r.width, fy = (y - r.top) / r.height, alone = d.from === slot && slotTabs(layout, slot).length === 1, float = !!layout.tiles[slot]?.rect;
    const side = float || alone ? '' : [['left', fx], ['right', 1 - fx], ['top', fy], ['bottom', 1 - fy]].filter(([, v]) => v < 0.27).sort((a, b) => a[1] - b[1])[0]?.[0] || '';
    if (!side) return d.from === slot ? { kind: 'stay', slot, label: '还放在这里' } : { kind: 'zone', slot, label: slot === 'main' ? '放进主区，当一个标签' : `和「${nameOf(slot)}」放一起` };
    // 只有主区一格时，往右、往下还是用原来的停靠栏（能用快捷键收起）
    const dock = slot === 'main' && layout.tree === 'main' && !d.make && { right: 'right', bottom: 'bottom' }[side];
    if (dock && !layout[dock].length) return { kind: 'zone', slot: dock, at: slot, side, label: side === 'right' ? '停靠到右侧栏' : '停靠到底部栏' };
    return { kind: 'split', slot, side, label: `在${{ left: '左边', right: '右边', top: '上面', bottom: '下面' }[side]}切出一格` };
  }

  function updateOverlay(hit) {
    const ov = $('#dropOverlay'), box = $('#dropBox'), base = $('#wsStage').getBoundingClientRect();
    ov.hidden = false;
    $('#dropFloat').classList.toggle('on', hit?.kind === 'float');
    const show = hit && ['zone', 'split', 'stay'].includes(hit.kind);
    box.classList.toggle('active', !!show && hit.kind !== 'stay'); box.classList.toggle('subtle', !!show && hit.kind === 'stay');
    if (!show) return;
    const r = paneEl(hit.at || hit.slot).getBoundingClientRect(), half = { left: [0, 0, 0.5, 1], right: [0.5, 0, 0.5, 1], top: [0, 0, 1, 0.5], bottom: [0, 0.5, 1, 0.5] }[hit.side] || [0, 0, 1, 1];
    Object.assign(box.style, { left: `${r.left - base.left + r.width * half[0] + 6}px`, top: `${r.top - base.top + r.height * half[1] + 6}px`, width: `${r.width * half[2] - 12}px`, height: `${r.height * half[3] - 12}px` });
    box.querySelector('.dz-badge').innerHTML = `${icon({ left: 'panel-left', right: 'panel', bottom: 'panel-bottom' }[hit.side] || 'layout', 16)}<span>${esc(hit.label)}</span>`;
  }

  function beginDrag(ev) {
    d.active = true;
    document.body.classList.add('is-tab-dragging');
    d.sourceEl?.classList.add('is-drag-source');
    const m = d.view ? viewMeta(d.view) : { ic: 'chat', label: chanName(d.make.ch) };
    ghost = document.createElement('div');
    ghost.className = 'drag-ghost';
    ghost.innerHTML = `${icon(m.ic, 15)}<b>${esc(m.label)}</b><span class="dg-hint">拖到想放的地方</span>`;
    document.body.appendChild(ghost);
    moveGhost(ev);
    updateOverlay(null);
  }
  function moveGhost(ev) { if (ghost) ghost.style.transform = `translate3d(${Math.round(ev.clientX + 12)}px, ${Math.round(ev.clientY + 12)}px, 0)`; }
  function cleanup() {
    document.body.classList.remove('is-tab-dragging');
    d?.sourceEl?.classList.remove('is-drag-source');
    if (ghost) { ghost.remove(); ghost = null; }
    hideInsertLine();
    $('#dropOverlay').hidden = true;
    d = null;
  }

  document.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    if (isMobile()) return;   // 手机上标签不拖拽，横向滑动
    if (isRotatedWorkspace()) return;   // 页面旋转时拖拽坐标仍由竖屏视口提供
    if (ev.target.closest('.dt-x, .dock-act, .tab-add')) return;
    const mainTab = ev.target.closest('#tabsBar button[data-view]');
    const dockTab = ev.target.closest('.dock-tab[data-dock-tab]');
    const dockHead = !dockTab && ev.target.closest('.dock-head[data-dock-head]');
    const row = ev.target.closest('#side .main-row[data-go], #side .bot-row[data-go], #side .seq-row[data-go]');
    let v = null, from = null, sourceEl = null, make = null;
    if (mainTab && CORE_VIEWS.includes(mainTab.dataset.view)) { v = mainTab.dataset.view; from = 'main'; sourceEl = mainTab; }
    else if (dockTab && CORE_VIEWS.includes(dockTab.dataset.dockTab)) { v = dockTab.dataset.dockTab; from = dockTab.dataset.slot; sourceEl = dockTab; }
    else if (dockHead) { from = dockHead.dataset.dockHead; v = slotActive(layout, from); sourceEl = dockHead.querySelector(`.dock-tab[data-dock-tab="${v}"]`) || dockHead; }
    else if (row && !ev.target.closest('button')) { make = { type: 'agent', ch: row.dataset.go }; sourceEl = row; }
    if (!make && (!v || !CORE_VIEWS.includes(v))) return;
    d = { view: v, make, from, sourceEl, x0: ev.clientX, y0: ev.clientY, active: false, hit: null };
    if (previewTab) sourceEl.setPointerCapture(ev.pointerId);
  });

  document.addEventListener('pointermove', (ev) => {
    if (!d) return;
    if (!d.active) {
      if (Math.hypot(ev.clientX - d.x0, ev.clientY - d.y0) < 6) return;
      beginDrag(ev);
    }
    ev.preventDefault();
    moveGhost(ev);
    const hit = hitTest(ev);
    d.hit = hit;
    ghost.querySelector('.dg-hint').textContent = hit ? hit.label : '松手取消';
    updateOverlay(hit);
  });

  document.addEventListener('pointerup', () => {
    if (!d) return;
    const cur = d;
    if (!cur.active) { d = null; return; }
    suppressTabClick = true;
    setTimeout(() => { suppressTabClick = false; }, 0);
    const hit = cur.hit;
    cleanup();
    if (!hit || hit.kind === 'stay') return;
    const place = hit.kind === 'float' ? { float: { x: hit.x - 120, y: Math.max(0, hit.y - 18), w: 560, h: 440 } } : hit.kind === 'split' ? { ref: hit.slot, side: hit.side } : { slot: hit.slot, idx: hit.kind === 'bar' ? hit.idx : null };
    if (cur.make) return void openWin(cur.make, place);
    if (place.slot === 'right' || place.slot === 'bottom') return dockViewTo(cur.view, place.slot, place.idx);
    placeWin(cur.view, place);
  });
  document.addEventListener('pointercancel', () => { if (d) cleanup(); });
  document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape' && d?.active) cleanup(); });
  document.addEventListener('click', (ev) => { if (suppressTabClick && ev.target.closest('#side')) { ev.preventDefault(); ev.stopImmediatePropagation(); } }, true);      // 从侧栏拖出来之后，不再当成点击
})();

// 3) 右上角布局快捷浮层（一键在右侧 / 底部打开任意标签页，或恢复默认布局）
function layoutPopHtml() {
  const row = (v) => {
    const m = viewMeta(v);
    const sl = slotOfView(v);
    const badge = sl === 'right' ? '<span class="lp-tag on">右侧</span>' : (sl === 'bottom' ? '<span class="lp-tag on">底部</span>' : isTile(sl) ? `<span class="lp-tag on">${layout.tiles[sl].rect ? '浮动' : '格子'}</span>` : '<span class="lp-tag">主区</span>');
    return `<div class="lp-row">
      <span class="lp-name">${icon(m.ic, 14)}<span>${esc(m.label)}</span>${badge}</span>
      <span class="lp-btns">
        <button class="lp-btn${sl === 'right' ? ' active' : ''}" data-lp-dock="${esc(v)}" data-lp-slot="right" title="${sl === 'right' ? '移回顶部主标签栏' : '停靠到右侧栏'}">${icon('panel', 13)}右侧</button>
        <button class="lp-btn${sl === 'bottom' ? ' active' : ''}" data-lp-dock="${esc(v)}" data-lp-slot="bottom" title="${sl === 'bottom' ? '移回顶部主标签栏' : '停靠到底部栏'}">${icon('panel-bottom', 13)}底部</button>
      </span>
    </div>`;
  };
  const hasDock = layout.right.length > 0 || layout.bottom.length > 0 || Object.keys(layout.tiles).length > 0;
  const mine = loadJSON('mashu.layouts', []);
  return `<div class="lp-hd"><b>工作台布局</b><span class="lp-sub">标签、bot 都能直接拖着摆</span></div>
    <div class="lp-pre">${PRESETS.map(([n, t]) => `<button class="lp-btn" data-preset="${n}"><i class="lay l${n}"><b></b><b></b><b></b><b></b></i>${t}</button>`).join('')}</div>
    <div class="lp-mine">${mine.map((x) => `<span class="lp-chip"><button data-lay-use="${esc(x.name)}" title="用这个布局">${esc(x.name)}</button><button data-lay-del="${esc(x.name)}" title="删掉这个布局" aria-label="删掉 ${esc(x.name)}">×</button></span>`).join('')}<input id="layName" maxlength="12" placeholder="给现在的布局起个名"><button class="lp-btn" data-lay-save>存下来</button></div>
    <div class="lp-list">${CORE_VIEWS.map(row).join('')}</div>
    <div class="lp-foot">
      <button class="lp-act" data-side-toggle>${icon('panel-left', 13)}${layout.sideCollapsed ? '展开左侧栏' : '收起左侧栏'}<span class="kbd">⌘B</span></button>
      ${layout.right.length ? `<button class="lp-act" data-dock-swap="right">${icon('swap', 13)}互换主区与右侧</button>` : ''}
      ${hasDock || layout.sideCollapsed || Object.keys(wins).length ? `<button class="lp-act" data-layout-reset>${icon('refresh', 13)}恢复默认布局</button>` : ''}
    </div>`;
}
function closeLayoutPop() { $('#layoutPop')?.remove(); }
function openLayoutPop() {
  if ($('#layoutPop')) return closeLayoutPop();
  if (GW_EMBED && MOBILE_MQ.matches) return toast('窄屏使用主区页签，加宽窗口后可分屏');
  const pop = document.createElement('div');
  pop.id = 'layoutPop';
  pop.className = 'layout-pop';
  pop.innerHTML = layoutPopHtml();
  document.body.appendChild(pop);
}

function openDrawerView(v) {
  closeDrawer();
  return slotOfView(v) !== 'main' ? undockView(v, true) : setView(v);
}

let chatDisplayChanging = false;
let chatOrientationLocked = false;
function applyChatDisplay(mode) {
  if (mode) document.body.dataset.chatDisplay = mode;
  else delete document.body.dataset.chatDisplay;
  if (mode === 'landscape') {
    closeDrawer();
    $('#chatHead').classList.remove('more-open');
  }
  clampLayoutForViewport();
  renderSide();
  renderHead();
  moveTabInd();
}
async function toggleChatDisplay(mode) {
  if (chatDisplayChanging) return;
  chatDisplayChanging = true;
  const page = document.body;
  const next = page.dataset.chatDisplay === mode ? '' : mode;
  try {
    // 1. 全屏只展示聊天，横屏保留整个桌面工作台。
    if (chatOrientationLocked && next !== 'landscape') {
      screen.orientation.unlock();
      chatOrientationLocked = false;
    }
    applyChatDisplay(next);

    // 2. 在浏览器允许时进入原生全屏，并为横屏模式锁定方向。
    const root = document.documentElement;
    if (!next) {
      if (document.fullscreenElement === root) await document.exitFullscreen().catch(() => {});
      return;
    }
    if (document.fullscreenEnabled && !document.fullscreenElement) {
      await root.requestFullscreen().catch(() => {});
    }
    if (next === 'landscape' && document.fullscreenElement === root && screen.orientation?.lock) {
      chatOrientationLocked = await screen.orientation.lock('landscape').then(() => true, () => false);
    }
  } finally {
    chatDisplayChanging = false;
  }
}
document.addEventListener('fullscreenchange', () => {
  if (document.fullscreenElement || !document.body.dataset.chatDisplay) return;
  chatOrientationLocked = false;
  applyChatDisplay('');
});

// 顶部 Tab 栏与停靠栏点击委托
document.addEventListener('click', (ev) => {
  const tabBtn = ev.target.closest('#tabsBar button[data-view]');
  if (tabBtn) { if (!suppressTabClick) setView(tabBtn.dataset.view); return; }
  if (ev.target.closest('[data-drawer-open]')) return toggleDrawer();
  if (ev.target.closest('[data-drawer-close]')) return closeDrawer();
  const drawerView = ev.target.closest('button[data-drawer-view]');
  if (drawerView) return openDrawerView(drawerView.dataset.drawerView);
  const mbCap = ev.target.closest('[data-mbcap]');
  if (mbCap) { modelPopCh = modelPopCh === current ? '' : current; return renderHead(); }
  if (modelPopCh && !ev.target.closest('.mb-pop')) { modelPopCh = ''; renderHead(); }
  const headMore = ev.target.closest('[data-head-more]');
  // ⌄ 下拉（#71）：点别处、或点了里面的全屏 / 横屏 / 布局，就收起
  if (!headMore && (!ev.target.closest('#headActions') || ev.target.closest('#headActions .chat-display-actions button')) && $('#chatHead')?.classList.contains('more-open')) {
    $('#chatHead').classList.remove('more-open');            // ⌄ 下拉（#71）：点别处收起
    $('[data-head-more]')?.setAttribute('aria-expanded', 'false');
  }
  const displayBtn = ev.target.closest('button[data-chat-display]');
  if (displayBtn) return toggleChatDisplay(displayBtn.dataset.chatDisplay);
  if (headMore) {
    const expanded = $('#chatHead').classList.toggle('more-open');
    headMore.setAttribute('aria-expanded', expanded);
    const label = expanded ? '收起会话设置' : '展开会话设置';
    headMore.setAttribute('aria-label', label);
    headMore.title = label;
    return;
  }
  const undockBtn = ev.target.closest('[data-undock]');
  if (undockBtn) { ev.stopPropagation(); return undockView(undockBtn.dataset.undock, false); }
  const undockFocus = ev.target.closest('[data-undock-focus]');
  if (undockFocus && undockFocus.dataset.undockFocus) { ev.stopPropagation(); return undockView(undockFocus.dataset.undockFocus, true); }
  const dockTab = ev.target.closest('.dock-tab[data-dock-tab]');
  if (dockTab) return setView(dockTab.dataset.dockTab);
  const swapBtn = ev.target.closest('[data-dock-swap]');
  if (swapBtn) { ev.stopPropagation(); return swapDockWithMain(swapBtn.dataset.dockSwap); }
  const moveBtn = ev.target.closest('[data-dock-move]');
  if (moveBtn && moveBtn.dataset.dockMove) { ev.stopPropagation(); return dockViewTo(moveBtn.dataset.dockMove, moveBtn.dataset.toSlot); }
  const colBtn = ev.target.closest('[data-dock-collapse]');
  if (colBtn) { ev.stopPropagation(); return toggleDock(colBtn.dataset.dockCollapse); }
  const sideBtn = ev.target.closest('[data-side-toggle]');
  if (sideBtn) { ev.stopPropagation(); return toggleSide(); }
  const lm = ev.target.closest('[data-layout-menu]');
  if (lm) { ev.stopPropagation(); return openLayoutPop(); }
  const lpd = ev.target.closest('[data-lp-dock]');
  if (lpd) {
    ev.stopPropagation();
    if (previewTab) closeLayoutPop();
    const v = lpd.dataset.lpDock, sl = lpd.dataset.lpSlot;
    if (slotOfView(v) === sl) undockView(v, false);
    else dockViewTo(v, sl);
    return;
  }
  if (ev.target.closest('[data-layout-reset]')) { ev.stopPropagation(); closeLayoutPop(); return resetWorkspaceLayout(); }
  if ($('#layoutPop') && !ev.target.closest('#layoutPop')) closeLayoutPop();
});

// 顶部只留用户常看的几页（2026-11-30：邮箱 tab 换成笔记）；隐藏页的视图代码和后端接口仍保留
const VIEWS = [['chat', 'chat', '聊天'], ['notes', 'notes', '笔记'], ['wall', 'monitor', '会话监控'], ['accounts', 'wallet', '模型池'], ['selfiter', 'refresh', '自迭代']];
let pal = { items: [], sel: 0 };
function paletteItems() {
  const out = [];
  const inbox = state.inbox || [];
  for (const r of inbox) {
    const cat = { approve: '要你审批', help: '要你帮忙', ask: '在问你' }[needCat(r)];
    out.push({ sec: '等你处理', ic: { approve: 'pen', help: 'hand', ask: 'ask' }[needCat(r)], t: r.summary || r.text, s: `${cat} · #${r.id}`, run: () => go(reportCh(r), `card-${r.id}`) });
  }
  out.push({ sec: '对话', ic: 'user', t: '麻薯 · 主脑', s: '主对话', run: () => go(MAIN) });
  for (const f of state.films) {
    for (const b of botsOf(f)) out.push({ sec: '对话', ic: 'brain', t: botsOf(f).length > 1 ? `${f.title} · ${b.name}` : `${f.title} · 子脑`, s: f.id, run: () => go(b.channel) });
    for (const x of f.sequences) out.push({ sec: '功能', ic: 'hash', t: `${f.title} #${x.num} ${x.title}`, s: statusName(x), run: () => go(seqCh(f, x)) });
  }
  out.push({ sec: '页面', ic: 'clipboard', t: 'Task', s: '⌥0', run: () => setView('task') });
  VIEWS.forEach(([v, ic, t], i) => out.push({ sec: '页面', ic, t, s: `⌥${i + 1}`, run: () => setView(v) }));
  out.push({ sec: '页面', ic: 'clock', t: '定时任务', s: '', run: () => setView('schedules') });
  out.push({ sec: '布局', ic: 'panel', t: '右侧分屏打开笔记（或收起右侧栏）', s: '⌘\\', run: () => (slotOfView('notes') === 'right' ? toggleDock('right') : dockViewTo('notes', 'right')) });
  out.push({ sec: '布局', ic: 'monitor', t: '右侧分屏打开会话监控', s: '', run: () => dockViewTo('wall', 'right') });
  out.push({ sec: '布局', ic: 'panel-bottom', t: '底部分屏打开会话监控', s: '', run: () => dockViewTo('wall', 'bottom') });
  out.push({ sec: '布局', ic: 'panel-left', t: '收起 / 展开左侧栏', s: '⌘B', run: () => toggleSide() });
  out.push({ sec: '布局', ic: 'refresh', t: '恢复默认网页布局', s: '', run: () => resetWorkspaceLayout() });
  for (const f of state.films) if (!f.hub) out.push({ sec: '操作', ic: 'plus', t: `给 ${f.title} 开新功能`, s: '', run: () => pitchModal(f.id) });
  out.push({ sec: '操作', ic: 'plus', t: '登记一个项目', s: '', run: () => greenlightModal() });
  if (inbox.length) out.push({ sec: '操作', ic: 'arrow-d', t: '逐件处理等你的事', s: '⌘J', run: () => nextPending(0) });
  out.push({ sec: '操作', ic: 'contrast', t: '切换主题（跟随系统 / 浅色 / 深色）', s: '', run: cycleTheme });
  if (window.Notification && Notification.permission === 'default') out.push({ sec: '操作', ic: 'bell', t: '开启桌面提醒（有事等你时通知）', s: '', run: () => Notification.requestPermission().then((p) => toast(p === 'granted' ? '已开启桌面提醒' : '没有开启桌面提醒')) });
  if (Object.values(live).some((l) => !l.waiting)) out.push({ sec: '操作', ic: 'stop', t: '打断所有正在忙的会话', s: '/stopall', run: () => camApi({ action: 'interrupt-all' }) });
  out.push({ sec: '操作', ic: 'news', t: '现在要一份简报', s: '', run: () => api('/api/camera', { action: 'digest-now' }).then((d) => toast(d.result)).catch((e) => toast(e.message)) });
  return out;
}
function openPalette() {
  const el = $('#palette');
  el.hidden = false;
  const inp = el.querySelector('.pal-in');
  inp.value = ''; drawPalette(); inp.focus();
}
function closePalette() { $('#palette').hidden = true; }
function drawPalette() {
  const q = $('#palette .pal-in').value.trim().toLowerCase();
  const words = q.split(/\s+/).filter(Boolean);
  pal.items = paletteItems().filter((x) => words.every((w) => `${x.t} ${x.s} ${x.sec}`.toLowerCase().includes(w))).slice(0, 60);
  pal.sel = Math.min(pal.sel, Math.max(0, pal.items.length - 1));
  if (!q) pal.sel = 0;
  let sec = '';
  $('#palette .pal-list').innerHTML = pal.items.map((x, i) => {
    const h = x.sec !== sec ? `<div class="pal-sec">${esc((sec = x.sec))}</div>` : '';
    return `${h}<div class="pal-item ${i === pal.sel ? 'sel' : ''}" data-pal="${i}"><span class="pi-ic">${icon(x.ic, 16)}</span><span class="pi-t">${esc(x.t)}</span><span class="pi-s">${esc(x.s)}</span></div>`;
  }).join('') || '<div class="pal-sec">没有匹配的</div>';
  $('#palette .pal-item.sel')?.scrollIntoView({ block: 'nearest' });
}
function runPalette(i) { const x = pal.items[i]; closePalette(); if (x) x.run(); }
$('#palette').addEventListener('input', () => { pal.sel = 0; drawPalette(); });
$('#palette').addEventListener('mousemove', (ev) => {
  const it = ev.target.closest('[data-pal]');
  if (it && Number(it.dataset.pal) !== pal.sel) { pal.sel = Number(it.dataset.pal); drawPalette(); }
});
$('#palette').addEventListener('click', (ev) => {
  const it = ev.target.closest('[data-pal]');
  if (it) return runPalette(Number(it.dataset.pal));
  if (ev.target.id === 'palette') closePalette();
});
$('#palette').addEventListener('keydown', (ev) => {
  if (ev.key === 'ArrowDown') { ev.preventDefault(); pal.sel = Math.min(pal.items.length - 1, pal.sel + 1); drawPalette(); }
  else if (ev.key === 'ArrowUp') { ev.preventDefault(); pal.sel = Math.max(0, pal.sel - 1); drawPalette(); }
  else if (ev.key === 'Enter' && !ev.isComposing) { ev.preventDefault(); runPalette(pal.sel); }
  else if (ev.key === 'Escape') { ev.preventDefault(); closePalette(); }
});
document.addEventListener('keydown', (ev) => {
  const typing = /^(INPUT|TEXTAREA|SELECT)$/.test(ev.target.tagName) || ev.target.isContentEditable;
  const mod = ev.metaKey || ev.ctrlKey;
  if (ev.key === 'Escape' && $('#layoutPop')) closeLayoutPop();
  if (mod && ev.key.toLowerCase() === 'k') { ev.preventDefault(); return $('#palette').hidden ? openPalette() : closePalette(); }
  const inNotes = isViewVisible('notes') && (ev.target.closest?.('#view-notes') || layout.mainActive === 'notes');
  if (mod && ev.key.toLowerCase() === 'e' && inNotes) { ev.preventDefault(); return toggleNotesMode(); }
  if (mod && ev.key.toLowerCase() === 's' && inNotes) { ev.preventDefault(); return saveNoteNow(); }
  if (mod && ev.key === '\\') { ev.preventDefault(); return toggleDock('right'); }
  if (mod && ev.key.toLowerCase() === 'b' && !ev.target.closest?.('.cm-editor')) { ev.preventDefault(); return toggleSide(); }
  if (mod && ev.key.toLowerCase() === 'j') { ev.preventDefault(); return nextPending(focusEl && /^card-/.test(focusEl) ? Number(focusEl.split('-')[1]) : 0); }
  if (ev.altKey && ev.code === 'Digit0') { ev.preventDefault(); return setView('task'); }
  if (ev.altKey && /^Digit[1-8]$/.test(ev.code) && VIEWS[Number(ev.code.slice(5)) - 1]) { ev.preventDefault(); return setView(VIEWS[Number(ev.code.slice(5)) - 1][0]); }
  if (!typing && !mod && ev.key === '/') { ev.preventDefault(); ensureViewVisible('chat'); return $('#input').focus(); }
});
document.addEventListener('click', (ev) => {
  if (ev.target.closest('[data-theme-toggle]')) return cycleTheme();
  const rc = ev.target.closest('[data-relpop]');
  if (rc) return toggleRelPop(rc);
  if ($('#relPop') && !ev.target.closest('#relPop')) toggleRelPop();
  if (ev.target.closest('[data-restart]')) return restartServer({ same: true });     // 只重启不换版本（用户 #402）；restart_auto 留给 CLI / 测试
  if (ev.target.closest('[data-panel-toggle]')) return toggleDock('right');
  if (ev.target.closest('[data-stale-dismiss]')) { try { localStorage.setItem('mashu.staleBanner', $('#staleBanner')?.dataset.sig || ''); } catch { /* 忽略 */ } return $('#staleBanner')?.remove(); }
  if (ev.target.closest('[data-palette]')) return openPalette();
  const cp = ev.target.closest('[data-copy]');
  if (cp) navigator.clipboard?.writeText(cp.dataset.copy).then(() => toast('已复制'), () => {});
  const cc = ev.target.closest('[data-copycode]');
  if (cc) { const code = cc.parentElement.querySelector('pre code'); if (code) navigator.clipboard?.writeText(code.textContent).then(() => toast('已复制'), () => {}); return; }
  const cm = ev.target.closest('[data-copymsg]');
  if (cm) { const m = messages.find((x) => x.id === Number(cm.dataset.copymsg)); if (m) navigator.clipboard?.writeText(m.text).then(() => toast('已复制'), () => {}); }
  if (ev.target.closest('[data-screen]')) { const c = camOfChannel(current); return c && c.alive ? zoom(c.id) : toast('这个对话现在没有运行中的会话'); }
  const mu = ev.target.closest('[data-mute]');
  if (mu) return muteReport(mu.dataset.mute);
  if (ev.target.closest('[data-detail]')) {
    const key = `diagnostics:${current}`;
    detailOn = !$('#sessDetail')?.open;
    if (detailOn) openDetails.add(key);
    else openDetails.delete(key);
    save('mashu.detail', detailOn ? '1' : '0');
    renderHead(); renderDetail();
    if (detailOn) $('#sessDetail')?.scrollIntoView({ block: 'nearest' });
    return pollDetail();
  }
  const ss = ev.target.closest('[data-sess]');
  if (ss) return sessAction(ss);
  const ua = ev.target.closest('[data-unattach]');
  if (ua) { attach = attach.filter((a) => a.id !== Number(ua.dataset.unattach)); return renderTray(); }
  const rv = ev.target.closest('[data-reveal]');
  if (rv && /\.(md|markdown)$/i.test(rv.dataset.reveal) && !rv.closest('.lb-bar') && !(ev.metaKey || ev.ctrlKey)) {
    ev.preventDefault(); ev.stopPropagation();
    return mdViewer(rv.dataset.reveal);
  }
  if (rv && !(ev.metaKey || ev.ctrlKey)) {     // 本机文件：在访达里打开所在文件夹；⌘ 点击照旧在浏览器打开
    if (REMOTE && rv.tagName === 'A' && rv.href) return;      // 远程：链接本身就是 /api/blob，交给浏览器打开 / 下载
    ev.preventDefault(); ev.stopPropagation();
    if (REMOTE && rv.classList.contains('md-file')) return toast('远程访问不能打开整个文件夹，请点开里面的具体文件');
    return revealFile(rv.dataset.reveal);
  }
  const im = ev.target.closest('[data-img]');
  const lb = ev.target.closest('[data-lb]');
  if (lb) return lbGo(Number(lb.dataset.lb));
  if (im && !im.classList.contains('broken')) return im.closest('[data-tk-cover]') ? taskCover(im) : lightbox(im.dataset.img, im.closest('[data-gallery]')?.dataset.gallery);
  const sl = ev.target.closest('[data-slash]');
  if (sl) return runSlash(Number(sl.dataset.slash));
});
window.addEventListener('resize', () => { clampLayoutForViewport(); moveTabInd(); remeasureNotes(); });
$('#tabsBar')?.addEventListener('scroll', () => moveTabInd());
// 手机抽屉：Esc / 变宽 / 向左滑 关闭
document.addEventListener('keydown', (ev) => { if (ev.key === 'Escape') closeDrawer(); });
if (MOBILE_MQ.addEventListener) MOBILE_MQ.addEventListener('change', (e) => {
  if (!e.matches) closeDrawer();
  if (!PANE) {
    const active = isViewVisible('preview') ? 'preview' : layout.mainActive;
    if (!e.matches) layout = normalizeLayout(loadJSON('mashu.layout.v1', null));
    layout = layoutActivate(layout, active);
    if (e.matches) layout.mainActive = active;
    applyLayout();
  }
  renderSide();
});
(() => {
  let x0 = null, y0 = 0;
  const side = $('#side');
  side?.addEventListener('touchstart', (ev) => { const t = ev.touches[0]; x0 = t.clientX; y0 = t.clientY; }, { passive: true });
  side?.addEventListener('touchend', (ev) => {
    if (x0 === null) return;
    const t = ev.changedTouches[0];
    if (t.clientX - x0 < -70 && Math.abs(t.clientY - y0) < 50) closeDrawer();
    x0 = null;
  }, { passive: true });
})();
applyTheme();


// ---------- 动态：右上角弹出通知（铃铛和下拉历史已删） ----------
let feedReady = false;
function chLabel(ch) {
  if (!ch || ch === MAIN) return '主对话';
  const [f, x] = seqOf(ch);
  if (!f) return ch;
  return x ? `${f.title} #${x.num ?? ''} ${x.title}` : `${f.title}`;
}
function firstLine(t, n = 90) {
  const l = String(t || '').split('\n').map((x) => x.replace(/^[#>*\-\s]+/, '').trim()).find(Boolean) || '';
  return l.length > n ? l.slice(0, n) + '…' : l;
}
function feedItem(m) {
  const ch = m.channel;
  if (m.kind === 'event') {
    const i = m.text.indexOf('|');
    const type = i > 0 ? m.text.slice(0, i) : 'info';
    const f = filmOf(m.film_id);
    const x = f && m.seq_key ? f.sequences.find((y) => y.key === m.seq_key) : null;
    const where = f ? (x ? `${f.title} #${x.num ?? ''} ${x.title}` : f.title) : '全局';
    return { id: m.id, ic: { stage: 'check-c', done: 'flag', warn: 'alert' }[type] || 'bell', cls: type, t: where, d: m.text.slice(i + 1),
      ch: f ? (x ? seqCh(f, x) : f.id) : MAIN, ts: m.ts };
  }
  if (m.kind === 'card') {
    const r = reports[m.report_id];
    return { id: m.id, ic: 'pen', cls: 'need', t: `需要你 · ${chLabel(ch)}`, d: (r && r.summary) || firstLine(m.text), ch, focus: `card-${m.report_id}`, ts: m.ts };
  }
  if (m.kind === 'raised') return { id: m.id, ic: 'mail', cls: 'raised', t: `${m.camera_name ? `「${m.camera_name}」` : ''}提出 · ${chLabel(ch)}`, d: firstLine(m.text), ch, focus: `raised-${m.report_id}`, ts: m.ts };
  if (m.kind === 'answer') return { id: m.id, ic: 'check', cls: 'answer', t: `批复 · ${chLabel(ch)}`, d: firstLine(m.text.replace(/^\[[^\]]*\]\s*/, '')), ch, ts: m.ts };
  if (m.kind === 'handover' && /交接|阶段 \d/.test(m.text)) return { id: m.id, ic: 'swap', cls: 'handover', t: chLabel(ch), d: m.text.replace(/—/g, '').trim(), ch, ts: m.ts };
  if (m.kind === 'reply' && m.sender !== 'executive' && m.sender !== 'system') {
    const [name, role] = whoOf(m);
    return { id: m.id, ic: m.sender === 'crew' ? 'wrench' : 'chat', cls: 'reply', t: `${name}${role ? ' · ' + role : ''}`, d: firstLine(m.text), ch, ts: m.ts };
  }
  return null;
}
function notifyPop(x) {
  let stack = $('#notifStack');
  if (!stack) { stack = document.createElement('div'); stack.id = 'notifStack'; stack.className = 'notif-stack'; document.body.appendChild(stack); }
  const el = document.createElement('div');
  el.className = `notif c-${x.cls}`;
  el.innerHTML = `<span class="fr-ic">${icon(x.ic, 15)}</span><div class="fr-b"><div class="fr-t"><span>${esc(x.t)}</span></div><div class="fr-d">${esc(x.d)}</div></div><button class="nx" title="关闭">${icon('x', 13)}</button>`;
  el.onclick = (ev) => { el.remove(); if (!ev.target.closest('.nx')) go(x.ch, x.focus); };
  stack.prepend(el);
  while (stack.children.length > 4) stack.lastElementChild.remove();
  setTimeout(() => { el.classList.add('out'); setTimeout(() => el.remove(), 300); }, x.cls === 'need' || x.cls === 'warn' ? 12000 : 6000);
}
function feedOnNew(newMsgs) {
  if (!feedReady) { feedReady = true; return; }   // 首次加载的旧消息不弹
  for (const m of newMsgs) {
    const x = feedItem(m);
    if (!x) continue;
    if (isViewVisible('chat') && x.ch === current && !document.hidden) continue;   // 正在看的对话不重复提醒
    notifyPop(x);
  }
}

// ---------- 同步 ----------
// 打开已完成的功能 = 看过结果：去掉左栏的小点
function markDoneSeen() {
  if (!isViewVisible('chat') || document.hidden) return;
  const [f, s] = seqOf(current);
  const fail = markDoneSeen.fail || (markDoneSeen.fail = {});
  if (!f || !s || !unseenDone(s) || markDoneSeen.busy === current || Date.now() - (fail[current] || 0) < 60000) return;
  const ch = current;
  markDoneSeen.busy = ch;
  s.seen = true;
  api('/api/camera', { action: 'seen', ref: ch }).catch(() => { s.seen = false; fail[ch] = Date.now(); }).finally(() => { markDoneSeen.busy = null; });
}
// 有要用户审批 / 处理 / 回复的事时，浏览器标签页图标右上角加红点
function setFaviconDot(on) {
  const st = setFaviconDot;
  if (st.on === on && st.avatar === AVATAR) return;
  if (st.avatar !== AVATAR) { st.avatar = AVATAR; st.img = null; }
  st.on = on;
  const link = document.querySelector('link[rel="icon"]');
  if (!link) return;
  if (!on) { link.href = AVATAR; return; }
  const draw = () => {
    if (!st.on) return;
    try {
      const c = document.createElement('canvas');
      c.width = c.height = 64;
      const g = c.getContext('2d');
      g.drawImage(st.img, 0, 0, 64, 64);
      g.beginPath(); g.arc(46, 18, 16, 0, Math.PI * 2);
      g.fillStyle = '#ff3b30'; g.fill();
      g.lineWidth = 4; g.strokeStyle = '#fff'; g.stroke();
      link.href = c.toDataURL('image/png');
    } catch { /* 画不了就只靠标题里的数字 */ }
  };
  if (st.img && st.img.complete) return draw();
  if (!st.img) { st.img = new Image(); st.img.src = AVATAR; }
  st.img.addEventListener('load', draw, { once: true });
}
function renderAll(stick) {
  if (stateLoaded) markDoneSeen();
  if (messagesSynced) markSeen();   // 缓存仅供先浏览，等消息同步后再记已读
  if (PANE) { renderHead(); renderPendingBar(); renderMessages(stick); return void (document.title = `${chanName(current)} · Mashu 工作台`); }
  renderSide(); renderHead(); applyProjMode(); renderPendingBar(); renderMessages(stick); renderPanel(); renderTabs();
  const n = state.inbox.length + taskNeeds();
  document.title = (n ? `(${n}) ` : '') + (MASHU_NAME || 'Mashu 工作台');
  setFaviconDot(n > 0);
  if (!stateLoaded) return;
  const ids = new Set(state.inbox.map((r) => r.id));
  if (renderAll.ids) {
    const fresh = state.inbox.filter((r) => !renderAll.ids.has(r.id));
    if (fresh.length) {
      const r = fresh[fresh.length - 1];
      const cat = { approve: '要你审批', help: '要你帮忙', ask: '在问你' }[needCat(r)];
      toast(`${cat}：${r.summary || ''}`, () => go(reportCh(r), `card-${r.id}`));
      if (window.Notification && Notification.permission === 'granted' && document.hidden) {
        try { new Notification(`麻薯 · ${cat}`, { body: r.summary || '', icon: AVATAR }); } catch { /* 忽略 */ }
      }
    }
  }
  renderAll.ids = ids;
}
// ---------- 弱网缓存与同步 ----------
const CHAT_CACHE_KEY = 'mashu.chat-snapshot.v1';
const CHAT_CACHE_MAX = 900000;
let stateLoaded = false;
let cacheOwner = '';
let cacheTimer;
let stateRequest, messagesRequest, reportsRequest;
let lastStateStart = 0;
const syncNotice = { state: '', messages: '' };
function loadBanner(text) {
  let el = $('#loadBanner');
  if (!text) { if (el) el.remove(); return; }
  if (!el) { el = document.createElement('div'); el.id = 'loadBanner'; el.className = 'load-banner'; el.setAttribute('role', 'status'); document.body.appendChild(el); }
  if (el.textContent !== text) el.textContent = text;
}
function syncStatus(part, notice) {
  syncNotice[part] = notice;
  loadBanner(syncNotice.messages || syncNotice.state);
}
function restoreChatCache(owner, cache) {
  cacheOwner = owner;
  if (!cache) return;
  if (cache.owner !== owner || Date.now() - cache.savedAt > 12 * 3600 * 1000) {
    try { sessionStorage.removeItem(CHAT_CACHE_KEY); } catch { /* 隐私模式 */ }
    return;
  }
  if (!stateLoaded && cache.state) state = { ...state, ...cache.state };
  if (!messagesSynced && !messagesRequest && cache.messages?.length) {
    messages = cache.messages;
    lastId = cache.complete ? messages[messages.length - 1].id : 0;
  }
  if (!stateLoaded) syncStatus('state', '正在更新，先显示上次内容…');
  if (!messagesSynced) syncStatus('messages', '正在更新，先显示上次内容…');
  renderAll(true);
}
function saveChatCache() {
  if (!cacheOwner || cacheTimer) return;
  cacheTimer = setTimeout(() => {
    cacheTimer = null;
    if (!cacheOwner) return;
    const { films, cameras, assistant, stages, desks, reads, stage_names } = state;
    const base = messages.filter((m) => !m._old);   // 补拉来的老消息不进缓存
    const snapshot = { owner: cacheOwner, savedAt: Date.now(), state: { films, cameras, assistant, stages, desks, reads, stage_names },
      messages: base, complete: messagesSynced || !!lastId };
    try {
      let data = JSON.stringify(snapshot);
      if (data.length > CHAT_CACHE_MAX) data = JSON.stringify({ ...snapshot, messages: base.slice(-120), complete: false });
      if (data.length <= CHAT_CACHE_MAX) sessionStorage.setItem(CHAT_CACHE_KEY, data);
    } catch { /* 浏览器限制存储时仍照常联网 */ }
  }, 200);
}
function syncFailed(part, error) {
  if (error.status === 401 || error.status === 403) {
    cacheOwner = '';
    try { sessionStorage.removeItem(CHAT_CACHE_KEY); } catch { /* 隐私模式 */ }
    syncStatus(part, '登录已失效，请重新打开麻薯。');
  } else {
    syncStatus(part, messages.length || stateLoaded ? '连接不稳定，正在更新…' : '正在重连麻薯…');
  }
}
let stateRefreshTimer = null;
let stateRefreshPending = false;
function refreshState(force) {
  if (stateRequest) {
    if (force) return stateRequest.then(() => refreshState(true));
    stateRefreshPending = true;
    return stateRequest;
  }
  // 五秒内的连续推送合成一次尾部刷新，最后一次状态变更不能被丢掉。
  const wait = 5000 - (Date.now() - lastStateStart);
  if (!force && wait > 0) {
    if (stateRefreshTimer === null) stateRefreshTimer = setTimeout(() => {
      stateRefreshTimer = null;
      refreshState(false);
    }, wait);
    return;
  }
  clearTimeout(stateRefreshTimer);
  stateRefreshTimer = null;
  lastStateStart = Date.now();
  const slow = setTimeout(() => { if (!stateLoaded) syncStatus('state', '正在同步项目状态…'); }, 2500);
  stateRequest = (PANE_EMBED ? askParent('state').catch(() => api('/api/state', undefined, 12000)) : api('/api/state', undefined, 12000)).then((s) => {
    const snapshotAge = s.server?.snapshot_age;
    if (snapshotAge != null) {
      stateRefreshPending = true;
      syncStatus('state', !stateLoaded || snapshotAge >= 10 ? '正在同步项目状态…' : '');
      if (stateLoaded) return;
    } else {
      syncStatus('state', '');
    }
    stateLoaded = true;
    state = s;
    if (!PANE_EMBED) { attachTeam(); refreshTeam(); }      // 小窗口拿到的已经是并好的
    // SSE 已提供更新的实时内容，较慢的状态响应只补项目数据。
    if (!livePushed) { live = s.live || {}; trackLive(); }
    if (isViewVisible('wall') && renderWall() && $('#wallTerminals').open) refreshScreens();
    if (isViewVisible('accounts')) {
      const ap = $('#view-accounts'), h = acctPageHtml();
      if (ap && h !== acctPageLast && !ap.contains(document.activeElement) && !ap.querySelector('#vd-roles[open]')) { ap.innerHTML = h; acctPageLast = h; }
    }
    renderAll(false);
    pushPanes('pane:state');
    refreshTasks();
    if (isViewVisible('board')) renderBoard();
    saveChatCache();
  }).catch((error) => syncFailed('state', error)).finally(() => {
    clearTimeout(slow);
    stateRequest = null;
    if (stateRefreshPending) {
      stateRefreshPending = false;
      refreshState(false);
    }
  });
  return stateRequest;
}
let messageRevision = 0;
function refreshMessages(force) {
  if (messagesRequest) return force ? messagesRequest.then(() => refreshMessages(true)) : messagesRequest;
  const slow = setTimeout(() => syncStatus('messages', '对话更新较慢…'), 2500);
  messagesRequest = (async () => {
    try {
      // 新消息按编号追加，原有通报可按修改时间更新。
      let count, after;
      do {
        after = lastId;
        const paging = after ? `after=${after}` : 'tail=3000';
        const own = PANE_EMBED && !after ? await askParent('messages').catch(() => null) : null;
        const data = own || await api(`/api/messages?${paging}&revised_after=${messageRevision}`, undefined, 25000);
        count = data.messages.length;
        const first = !messagesSynced;
        messagesSynced = true;
        syncStatus('messages', '');
        if (!after || count || data.revised?.length) {
          const stick = first && !messages.length;
          if (!after) { tailFull = own ? own.full : data.messages.length >= TAIL_SIZE; chanPage = {}; }
          messages = after ? messages.concat(data.messages) : data.messages;
          if (data.revised?.length) {
            const changes = new Map(data.revised.map((m) => [m.id, m]));
            messages = messages.map((m) => changes.has(m.id) ? { ...m, ...changes.get(m.id) } : m);
            data.revised.forEach((m) => { if (m.report_id) delete reports[m.report_id]; });
          }
          lastId = Math.max(messages[messages.length - 1]?.id || 0, own?.last_id || 0);
          renderAll(stick);
          feedOnNew(data.messages);
          saveChatCache();
          if (first && focusEl) flashTo(focusEl);
        } else if (first) {
          renderAll(false);
          feedOnNew([]);
        }
        messageRevision = data.revised_through ?? messageRevision;
        refreshReports();
      } while (after && count === 1000);
    } catch (error) { syncFailed('messages', error); }
    finally {
      clearTimeout(slow);
      messagesRequest = null;
    }
  })();
  return messagesRequest;
}
async function refreshReports() {
  if (reportsRequest || !messagesSynced) return;
  const ch = current;
  const ids = [...new Set(channelMessages(ch).filter((m) => m.report_id && ['card', 'raised', 'report'].includes(m.kind)
    && (!reports[m.report_id] || reports[m.report_id].status === 'open')).map((m) => m.report_id))];
  if (!ids.length) return;
  reportsRequest = true;
  try {
    for (let i = 0; i < ids.length && current === ch; i += 80) {
      const result = await api(`/api/reports?ids=${ids.slice(i, i + 80).join(',')}`, undefined, 15000);
      for (const r of result.reports) reports[r.id] = r;
      if (current === ch) renderMessages();
    }
  } catch (error) { console.error(error); }
  finally {
    reportsRequest = false;
    if (current !== ch) refreshReports();
  }
}
function refresh(force = true) { return Promise.all([refreshState(force), refreshMessages(force)]); }
let pollTimer = null;
let eventStream = null;
let livePushed = false;
async function onServerMsg(data) {
  let mid;
  try { mid = JSON.parse(data).msg; } catch { return; }
  // 消息先走增量请求。若碰上一个已发出的旧请求，结束后按消息编号补齐。
  if (mid > lastId) {
    const pending = messagesRequest;
    if (pending) await pending;
    if (mid > lastId) refreshMessages(false);
  }
  refreshState(false);
}
function onServerLive(data) {
  try { live = JSON.parse(data); } catch { return; }
  livePushed = true;
  trackLive(); renderLive(); if (!PANE) renderSide(); renderHead();
}
function startEvents() {
  if (!window.EventSource) return poll();
  if (PANE_EMBED) return;          // 小窗口听主页面转来的推送，不占浏览器的连接数
  const es = eventStream = new EventSource(`/api/events?token=${encodeURIComponent(TOKEN)}`);
  es.onmessage = (ev) => { onServerMsg(ev.data); pushPanes('pane:msg', ev.data); };
  es.addEventListener('live', (ev) => { onServerLive(ev.data); pushPanes('pane:live', ev.data); });
  // 推送正在重连时也开始轮询。连通后立即补齐状态与消息，再交回推送。
  es.onerror = () => { livePushed = false; poll(); };
  es.onopen = () => {
    if (pollTimer === null) return;
    clearInterval(pollTimer);
    pollTimer = null;
    refresh();
  };
}
function poll() {
  if (pollTimer !== null) return;
  refresh(false);
  pollTimer = setInterval(() => {
    if (!navigator.onLine) return;
    refresh(false);
    reconnectEvents();
  }, 5000);
}
function reconnectEvents() {
  if (eventStream && eventStream.readyState === EventSource.CLOSED) startEvents();
}
// 断线期间由五秒轮询负责，连通后补取 SSE 未推送的状态变化。
setInterval(() => {
  if (pollTimer === null) refresh(false);
}, 15000);
window.addEventListener('online', () => {
  reconnectEvents();
  refresh();
});
document.addEventListener('visibilitychange', () => {
  if (!document.hidden) refresh(false);
});
const initial = readHash();
if (!initial) layout = layoutActivate(layout, 'task');
if (initial) {
  current = initial.channel;
  focusEl = initial.view === 'task' ? null : initial.focus;
  layout = layoutActivate(layout, initial.view);
  if (GW_EMBED && MOBILE_MQ.matches && CORE_VIEWS.includes(initial.view)) layout.mainActive = initial.view;
}
if (focusEl === 'addbot') { focusEl = null; setTimeout(() => openAddBotWhenReady(current), 300); }
let chatCache;
try { chatCache = JSON.parse(sessionStorage.getItem(CHAT_CACHE_KEY)); } catch { /* 隐私模式或缓存损坏 */ }
if (initial?.view === 'task' && /^T\d+$/.test(initial.focus || '')) openTaskDetail(Number(initial.focus.slice(1)), true);
applyLayout({ noHash: true });
history.replaceState(null, '', hashOf());
gwNavNotify();
if (GW_SHELL) gwDockWatch();
$('#input').value = drafts[current] || ''; autosize();
if (!REMOTE) restoreChatCache('local', chatCache);
const gatewayIdentity = REMOTE ? loadGwMe().then(() => {
  if (!GW_ME) return;
  restoreChatCache(JSON.stringify([GW_ME.username, GW_ME.device, GW_ME.role, GW_ME.perm]), chatCache);
  if (messagesSynced || stateLoaded) saveChatCache();
}) : null;
refreshState(false).then(pollDetail);
if (!REMOTE) checkLocalReset();
(chatCache && gatewayIdentity ? gatewayIdentity : Promise.resolve()).then(() => {
  refreshMessages(false);
  startEvents();
});
