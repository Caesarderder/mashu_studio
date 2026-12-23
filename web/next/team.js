// 麻薯 → 工作区 bot → worker。左侧栏、手机的「工作区」页、首页的名单都用这里
import { html, useEffect, useState } from './vendor/preact-htm.js';
import { get } from './api.js';
import { itemHref, set, useStore } from './store.js';
import { talkAbout } from './ask.js';
import { Chat, Messages } from './chat.js';
import { Icon, Mochi, StatusDot, ago, lead } from './ui.js';

const STATE = { working: '在做', done: '做完了', failed: '出错了', waiting: '在等' };
const dot = (s) => ({ working: 'working', done: 'done', failed: 'canceled' }[s] || 'waiting');
export async function loadTeam() { try { set({ team: (await get('/api/workspaces')).workspaces, teamError: '' }); } catch (e) { set({ teamError: e.message }); } }

// 树里的一个 bot：名字和状态一行；展开才取 worker，没动静的只留一个数量
function BotNode({ bot, route }) {
  const here = route.page === 'bots' && route.id === bot.id;
  const [open, setOpen] = useState(false); const [list, setList] = useState(null); const [quiet, setQuiet] = useState(false); const [err, setErr] = useState(false);
  const n = bot.workers.running; const q = bot.workers.quiet;
  const load = () => { setErr(false); get(`/api/workers?bot=${bot.id}`).then((d) => setList(d.workers)).catch(() => setErr(true)); };
  useEffect(() => { if (open) load(); }, [open, n, q]);
  const line = (w) => html`<li key=${w.id}><a class="t-worker" data-nav href=${`#/workers/${w.id}`} aria-current=${route.page === 'workers' && route.id === w.id ? 'page' : undefined}><${StatusDot} status=${dot(w.state)} size=${13}/><span>${w.name}</span></a></li>`;
  return html`<li><div class="t-bot" data-here=${here}><a data-nav href=${`#/bots/${bot.id}`} aria-current=${here ? 'page' : undefined}><${Mochi} name=${bot.name} size=${24}/><span>${bot.name}</span>${bot.needs_you > 0 && html`<b class="count is-hot" aria-label=${`${bot.needs_you} 件等你`}>${bot.needs_you}</b>`}</a>
      ${n + q > 0 && html`<button type="button" class="t-more" aria-expanded=${open} aria-label=${`${bot.name} 的 worker：${n} 个在做，${q} 个没动静`} onClick=${() => setOpen(!open)}>${n > 0 && html`<span>${n}</span>`}<span class="twist">${Icon.next(13)}</span></button>`}</div>
    ${open && err && html`<button type="button" class="t-quiet" onClick=${load}>没取到，再试一次</button>`}
    ${open && list && html`<ul class="t-workers">${list.filter((w) => w.state === 'working').map(line)}
      ${q > 0 && html`<li><button type="button" class="t-quiet" aria-expanded=${quiet} onClick=${() => setQuiet(!quiet)}>${q} 个没动静<span class="twist">${Icon.next(12)}</span></button></li>`}
      ${quiet && list.filter((w) => w.state !== 'working').map(line)}</ul>`}</li>`;
}
// 工作区只有一个同名 bot 时并成一行；多于一个就先写工作区名
export function Tree({ route }) {
  const { team, teamError } = useStore();
  useEffect(() => { if (!team) loadTeam(); }, []);
  if (!team) return teamError ? html`<button type="button" class="t-quiet" onClick=${loadTeam}>没取到工作区，再试一次</button>` : null;
  return html`<ul class="tree">${team.map((w) => (w.bots.length === 1 && w.bots[0].name === w.title ? html`<${BotNode} key=${w.id} bot=${w.bots[0]} route=${route}/>`
    : html`<li key=${w.id}><p class="t-space">${w.title}</p><ul class="t-bots">${w.bots.map((b) => html`<${BotNode} key=${b.id} bot=${b} route=${route}/>`)}</ul></li>`))}</ul>`;
}
export const ManagerLink = ({ here }) => html`<a class="side-a" href="#/chat" data-nav aria-current=${here ? 'page' : undefined}><${Mochi} size=${26}/><span>麻薯</span></a>`;
export const Spaces = ({ route }) => html`<div class="page spaces"><h1>工作区</h1><p class="plain">麻薯把 Task 交给 bot，bot 派 worker 去做。点名字就能看对话。</p><div class="spaces-tree"><${ManagerLink}/><${Tree} route=${route}/></div></div>`;

// 首页那一行：平时只有数量，点开才取名单，按 bot 分组
export function Working({ n }) {
  const [list, setList] = useState(null); const [err, setErr] = useState('');
  const load = (e) => { if (e.target.open && !list) get('/api/workers?state=working').then((d) => { setList(d.workers); setErr(''); }).catch((x) => setErr(x.message)); };
  if (!n) return html`<p class="working-none">现在没有 worker 在干活。</p>`;
  const by = new Map(); for (const w of list || []) by.set(w.bot.id, [...(by.get(w.bot.id) || []), w]);
  return html`<details class="working" onToggle=${load}><summary data-nav><span class="twist">${Icon.next(14)}</span>${n} 个 worker 在干活</summary>
    ${err && html`<p class="hint">${err}</p>`}
    ${[...by.values()].map((ws) => html`<section class="wk-group" key=${ws[0].bot.id}><h3><${Mochi} name=${ws[0].bot.name} size=${20}/>${ws[0].bot.name}</h3><ul class="wks">${ws.map((w) => html`<li key=${w.id}><a class="wk wk-home" data-nav href=${`#/workers/${w.id}`}><b>${w.name}</b><span class="wk-item" data-lead=${lead(w.item.title)}>${w.item.title}</span><span class="wk-note">${w.note || STATE[w.state]}</span></a></li>`)}</ul></section>`)}</details>`;
}

export function Bot({ id }) {
  const { team } = useStore(); const [tab, setTab] = useState('chat');
  useEffect(() => { if (!team) loadTeam(); }, []);
  const space = team?.find((w) => w.bots.some((b) => b.id === id)); const bot = space?.bots.find((b) => b.id === id);
  if (!team) return html`<div class="page" aria-busy="true"></div>`;
  if (!bot) return html`<div class="page"><div class="calm"><p><b>没有这个 bot</b><span>可能已经改名或删除。</span></p><a class="btn" href="#/spaces">看工作区</a></div></div>`;
  const tabs = html`<div class="seg" role="group" aria-label="看什么">${[['chat', '对话'], ['soul', 'Soul 和记忆']].map(([k, n]) => html`<button type="button" aria-pressed=${tab === k} onClick=${() => setTab(k)}>${n}</button>`)}</div>`;
  if (tab === 'soul') return html`<div class="chat"><header class="chat-head"><${Mochi} name=${bot.name} size=${30}/><div><b>${bot.name}</b><span>${space.title}</span></div>${tabs}</header><div class="page"><div class="calm"><p><b>这一页放在第二步做</b><span>可以看和改它的 Soul、记忆和技能，也能看到最近一次自动整理改了什么，一键撤回。</span></p></div></div></div>`;
  return html`<${Chat} key=${id} bot=${bot} sub=${space.title === bot.name ? '工作区 bot' : `${space.title} · 工作区 bot`} extra=${tabs} back="#/spaces"/>`;
}

export function Worker({ id }) {
  const [w, setW] = useState(null); const [err, setErr] = useState('');
  useEffect(() => { get(`/api/workers/${id}`).then(setW).catch((e) => setErr(e.message)); }, [id]);
  if (err) return html`<div class="page doc"><div class="calm"><p><b>打不开这个 worker</b><span>${err}</span></p><a class="btn" href="#/spaces">看工作区</a></div></div>`;
  if (!w) return html`<div class="page doc" aria-busy="true"></div>`;
  return html`<article class="page doc"><nav class="crumb" aria-label="位置"><a class="crumb-back" href=${itemHref(w.item)} aria-label="回到这件 Task">${Icon.back(20)}</a><a href=${`#/bots/${w.bot.id}`}>${w.bot.name}</a><span>/</span><a href=${itemHref(w.item)}>${w.item.title}</a></nav>
    <header class="doc-head"><h1>${w.name}</h1><p class="doc-meta"><span><${StatusDot} status=${dot(w.state)}/> ${STATE[w.state] || '在等'}</span><span>${ago(w.started_at)}开始</span></p></header>
    <div class="wk-log"><${Messages} list=${w.messages} names=${{ lead: w.bot.name, worker: w.name }}/></div>
    <div class="follow"><span>想改什么，跟麻薯说就行</span><button type="button" class="btn" onClick=${() => talkAbout(w.item)}>跟麻薯说</button></div></article>`;
}
