// 外壳：左侧（手机在底部）四个入口、中间页面、右侧麻薯。键盘操作也在这里
import { html, render, useEffect, useRef, useState } from './vendor/preact-htm.js';
import { DEMO } from './api.js';
import { applyTheme, go, loadHome, set, setTheme, themeSetting, useRoute, useStore, useViewport } from './store.js';
import { Icon, Mochi } from './ui.js';
import { Viewer } from './viewer.js';
import { Home } from './home.js';
import { Records } from './records.js';
import { Task } from './task.js';
import { Chat } from './chat.js';
import { Bot, ManagerLink, Spaces, Tree, Worker } from './team.js';

const NAV = [['home', '#/', 'Task', Icon.items], ['spaces', '#/spaces', '工作区', Icon.spaces], ['more', '#/more', '更多', Icon.more]];
const AREA = { tasks: 'home', all: 'home', bots: 'spaces', workers: 'spaces' };
const DEMOS = [['normal', '平常的一天'], ['empty', '没有等你的事'], ['stress', '压力：列表 15 件，记录 227 件']];
const demoHref = (m) => { const u = new URL(location.href); u.searchParams.set('demo', m); u.hash = '#/'; return u.href; };

function Side({ route, mobile }) {
  const { home } = useStore(); const hot = home ? home.needs_you.length + (home.proposals.length ? 1 : 0) : 0; const on = AREA[route.page] || route.page;
  const badge = hot > 0 && html`<b class="nav-n" aria-label=${`${hot} 件等你`}>${hot}</b>`;
  if (mobile) return html`<nav class="tabs" aria-label="主导航">${NAV.map(([id, href, name, ic]) => html`<a href=${href} aria-current=${on === id ? 'page' : undefined}>${ic(23)}<span>${name}</span>${id === 'home' && badge}</a>`)}</nav>`;
  return html`<nav class="side" aria-label="主导航"><p class="brand">Mashu 工作台</p>
    <a class="side-a" href="#/" data-nav aria-current=${on === 'home' ? 'page' : undefined}>${Icon.items(20)}<span>Task</span>${badge}</a>
    <${ManagerLink} here=${route.page === 'chat'}/>
    <h2 class="side-h"><a href="#/spaces" aria-current=${route.page === 'spaces' ? 'page' : undefined}>工作区</a></h2>
    <div class="side-tree"><${Tree} route=${route}/></div>
    <a class="side-a side-last" href="#/more" aria-current=${on === 'more' ? 'page' : undefined}>${Icon.more(20)}<span>更多</span><span class="demo-tag">演示数据</span></a></nav>`;
}

function More() {
  const [t, setT] = useState(themeSetting());
  const old = (v) => new URL(v, location.origin).href;
  return html`<div class="page more"><h1>更多</h1>
    <section class="block"><h2>外观</h2><div class="chips" role="group" aria-label="外观">${[['auto', '跟随系统'], ['light', '浅色'], ['dark', '深色']].map(([k, n]) => html`<button type="button" class="chip" aria-pressed=${t === k} onClick=${() => { setT(k); setTheme(k); }}>${n}</button>`)}</div></section>
    <section class="block"><h2>演示数据</h2><p class="plain">现在看到的 Task 都是编的，点了不会真的派活。刷新后恢复原样。</p><div class="chips">${DEMOS.map(([k, n]) => html`<a class="chip" aria-current=${DEMO.mode === k ? 'true' : undefined} href=${demoHref(k)}>${n}</a>`)}</div></section>
    <section class="block"><h2>旧网页</h2><p class="plain">会话监控、模型池、笔记和自迭代还在旧网页里，照常能用。</p><a class="btn" href=${old('/')}>打开旧网页</a></section>
    <section class="block"><h2>键盘</h2><dl class="facts keys">${[['j　k', '上一件、下一件'], ['Enter', '展开或打开'], ['n', '加一件 Task'], ['/', '在全部记录里搜'], ['m', '跟麻薯说'], ['Esc', '返回']].map(([k, v]) => html`<div><dt><kbd>${k}</kbd></dt><dd>${v}</dd></div>`)}</dl></section></div>`;
}
const dockKey = 'mashu.next.dock';
const dockSaved = () => { try { return JSON.parse(localStorage.getItem(dockKey)) || {}; } catch { return {}; } };
function App() {
  const route = useRoute(); const v = useViewport(); const { viewer, toast } = useStore();
  const [dock, setDockState] = useState(dockSaved()); const [focusChat, setFocusChat] = useState(0);
  const main = useRef(); const scroll = useRef({}); const lastHash = useRef(location.hash);
  const page = route.page; const talking = ['chat', 'bots'].includes(page); const zone = page === 'home' ? 'home' : 'rest';
  const open = !v.mobile && !talking && (dock[zone] ?? (zone === 'home' && innerWidth >= 1000));
  const setDock = (on) => setDockState((d) => { const n = { ...d, [zone]: on }; try { localStorage.setItem(dockKey, JSON.stringify(n)); } catch { /* 只在本页记住 */ } return n; });
  const openChat = () => { if (v.mobile) go('#/chat'); else setDock(true); setFocusChat((n) => n + 1); };

  useEffect(() => { loadHome(); }, []);
  useEffect(() => { const f = () => openChat(); addEventListener('mashu:open', f); return () => removeEventListener('mashu:open', f); });
  useEffect(() => {      // 换页：记住各页滚到哪，返回列表时回到原处
    const el = main.current; const key = location.hash; lastHash.current = key; if (page === 'home' || page === 'all') set({ from: page === 'home' ? '#/' : key });
    requestAnimationFrame(() => { el.scrollTop = route.id ? 0 : scroll.current[key] || 0; });
    document.title = `${{ tasks: `#${route.id}`, all: '全部记录', workers: 'Worker', bots: '工作区', spaces: '工作区', more: '更多', chat: '麻薯' }[page] || 'Task'} · Mashu 工作台`;
  }, [page, route.id, route.q.toString()]);
  useEffect(() => {
    const f = (e) => {
      if (e.isComposing || document.querySelector('dialog[open]')) return;
      if ((e.metaKey || e.ctrlKey) && e.key === '\\') { e.preventDefault(); setDock(!open); return; }
      const typing = e.target.closest?.('input:not([type=radio]),textarea,select,[contenteditable]');
      if (e.key === 'Escape') { if (typing) { e.target.blur(); return; } if (route.id) { if (history.length > 1) history.back(); else go('#/'); } else if (page === 'chat' || page === 'all') go('#/'); return; }
      if (typing || e.metaKey || e.ctrlKey || e.altKey) return;
      if (e.key === 'j' || e.key === 'k') {
        const pane = document.activeElement.closest?.('.side') || main.current; const all = [...pane.querySelectorAll('[data-nav]')]; if (!all.length) return;
        const i = all.indexOf(document.activeElement.closest?.('[data-nav]')); const n = all[i < 0 ? 0 : Math.min(all.length - 1, Math.max(0, i + (e.key === 'j' ? 1 : -1)))];
        n.focus(); n.scrollIntoView({ block: 'nearest' }); e.preventDefault();
      } else if (e.key === '/') { e.preventDefault(); const s = document.getElementById('item-search'); if (s) s.focus(); else { go('#/all'); setTimeout(() => document.getElementById('item-search')?.focus(), 80); } }
      else if (e.key === 'n') { e.preventDefault(); if (page !== 'home') go('#/'); setTimeout(() => document.getElementById('add-task')?.focus(), page === 'home' ? 0 : 80); }
      else if (e.key === 'm') { e.preventDefault(); openChat(); }
    };
    addEventListener('keydown', f); return () => removeEventListener('keydown', f);
  });

  const view = page === 'tasks' ? html`<${Task} key=${route.id} id=${route.id}/>` : page === 'all' ? html`<${Records} route=${route}/>`
    : page === 'workers' ? html`<${Worker} key=${route.id} id=${route.id}/>` : page === 'bots' ? html`<${Bot} key=${route.id} id=${route.id}/>` : page === 'spaces' ? html`<${Spaces} route=${route}/>` : page === 'more' ? html`<${More}/>` : page === 'chat' ? html`<${Chat} back=${v.mobile ? '#/' : ''} autofocus=${focusChat}/>` : html`<${Home}/>`;
  const bare = v.mobile && (page === 'chat' || !!route.id);
  return html`<div class="app" data-page=${page}  data-dock=${open} data-bare=${bare}>
    <a class="skip" href="#main" onClick=${(e) => { e.preventDefault(); main.current.focus(); }}>跳到内容</a>
    ${!v.mobile && html`<${Side} route=${route}/>`}
    <main id="main" class="main" ref=${main} tabindex="-1" onScroll=${(e) => { if (e.target === main.current) scroll.current[lastHash.current] = e.target.scrollTop; }}>${view}</main>
    ${open && html`<aside class="dock"><${Chat} onClose=${() => setDock(false)} autofocus=${focusChat}/></aside>`}
    ${!open && !v.mobile && !talking && html`<button type="button" class="talk-fab" onClick=${openChat}><${Mochi} size=${26}/>跟麻薯说</button>`}
    ${v.mobile && !bare && html`<${Side} route=${route} mobile/>`}
    ${v.mobile && page === 'home' && html`<div class="say-bar"><button type="button" class="talk" onClick=${openChat}><${Mochi} size=${24}/>跟麻薯说…</button></div>`}
    <div class="toast" role="status" aria-live="polite" data-on=${!!toast}>${toast}</div>
    ${viewer && html`<${Viewer} ...${viewer}/>`}
  </div>`;
}
applyTheme();
render(html`<${App}/>`, document.getElementById('app'));
