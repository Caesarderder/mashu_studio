// 首页就是机主的 Task 列表：加一句话、先处理等你的、其余一行一件，按你排的顺序
import { html, useEffect, useRef, useState } from './vendor/preact-htm.js';
import { act, get, newKey, post } from './api.js';
import { useStore, loadHome, set, itemHref, useViewport, go, toast } from './store.js';
import { Ask, Stamped, askHint, talkAbout } from './ask.js';
import { useSort } from './sort.js';
import { Working } from './team.js';
import { Icon, Mochi, MiniTrack, Owner, Pic, Seal, StatusDot, lead, openViewer, today } from './ui.js';

const NEXT_AFTER = 1700;      // 盖章停留多久再换下一件

async function openGallery(item) {      // 列表里只有封面；点开时再取全部图
  try {
    const full = await get(`/api/items/${item.id}`);
    const all = full.blocks.filter((b) => b.kind === 'gallery').flatMap((b) => b.items);
    openViewer(all.length ? all : [item.cover]);
  } catch { openViewer([item.cover]); }
}

// ---- 加一件 ----
function Add({ onAdded }) {
  const [text, setText] = useState(''); const [busy, setBusy] = useState(false); const [err, setErr] = useState(''); const key = useRef({});
  const send = async (e) => {
    e.preventDefault(); const t = text.trim(); if (!t || busy) return;
    if (key.current.t !== t) key.current = { t, k: newKey() };
    setBusy(true); setErr('');
    try { const r = await post('/api/items', { text: t, key: key.current.k }); key.current = {}; setText(''); onAdded(r.item); await loadHome(); }
    catch (x) { setErr(x.status ? x.message : '没加上，网络断了一下。内容还在，再按一次回车就行。'); }
    finally { setBusy(false); }
  };
  return html`<form class="add" onSubmit=${send}><label>${Icon.plus(20)}<input id="add-task" value=${text} onInput=${(e) => setText(e.target.value)} placeholder="写一句话，加一件 Task" aria-label="加一件 Task" autocomplete="off" enterkeyhint="done" maxlength="200"/></label>
    ${text.trim() && html`<button type="submit" class="btn btn-ink" disabled=${busy}>${busy ? '正在加…' : '加进列表'}</button>`}${err && html`<p class="ask-err" role="alert">${err}</p>`}</form>`;
}

// ---- 等你处理：排最前，点开就能在这一行里拍板 ----
function Need({ item, open, result, onToggle, onDone, onNext }) {
  if (result) return html`<article class="need is-done"><${Stamped} result=${result}><p data-lead=${lead(item.title)}>${item.title}</p></${Stamped}><button type="button" class="btn btn-quiet" onClick=${onNext}>下一件</button></article>`;
  const cover = open && item.cover;
  return html`<article class="need" data-open=${open}>
    <h3><button type="button" class="need-head" data-nav aria-expanded=${open} onClick=${onToggle}>
      <${Seal} item=${item}/><span class="t-title" data-lead=${lead(item.title)}>${item.title}</span>${open ? html`<span class="t-owner"><${Owner} item=${item}/></span>` : html`<span class="t-now">${item.ask.question}</span><span class="need-kind">${askHint(item)}</span>`}
    </button></h3>
    ${open && html`<div class="need-body" data-cover=${!!cover}>
      ${cover && html`<${Pic} ...${item.cover} lazy=${false} badge=${item.media_count > 1 ? `共 ${item.media_count} 张` : ''} onOpen=${() => openGallery(item)}/>`}
      <div class="need-main"><p class="need-line">${item.headline}</p>
        <${Ask} key=${`${item.id}-${item.version}`} item=${item} onDone=${onDone}/></div>
      <a class="need-more" href=${itemHref(item)}>看详情</a>
    </div>`}
  </article>`;
}
// bot 不能自己往列表里加。它们的提议由麻薯合成一条，你点头才进来
function Proposals({ list, open, onToggle, onDone }) {
  const [on, setOn] = useState(list.map((p) => p.id)); const [busy, setBusy] = useState(false); const [err, setErr] = useState(''); const key = useRef(newKey());
  const send = async (accept) => {
    if (busy) return; setBusy(true); setErr('');
    try { await post('/api/proposals', { accept, reject: list.map((p) => p.id).filter((id) => !accept.includes(id)), key: key.current }); toast(accept.length ? `加了 ${accept.length} 件 Task` : '都没加'); await loadHome(); onDone(); }
    catch { setErr('没发出去，再点一次就行。'); setBusy(false); }
  };
  return html`<article class="need" data-open=${open}><h3><button type="button" class="need-head" data-nav aria-expanded=${open} onClick=${onToggle}>
      <${Seal} item=${{ mark: '议', type_label: '提议', status: 'needs_you' }}/><span class="t-title">麻薯提议加 ${list.length} 件 Task</span>${!open && html`<span class="t-now">你点头才会进列表</span><span class="need-kind">挑一挑</span>`}</button></h3>
    ${open && html`<div class="need-body"><fieldset class="props" disabled=${busy}><legend class="sr">要加哪几件</legend>${list.map((p) => html`<label class="prop"><input type="checkbox" checked=${on.includes(p.id)} onChange=${(e) => setOn(e.target.checked ? [...on, p.id] : on.filter((x) => x !== p.id))}/><span><b data-lead=${lead(p.title)}>${p.title}</b><span>${p.from}：${p.why}</span></span></label>`)}</fieldset>
      <div class="acts"><button type="button" class="btn btn-seal" disabled=${busy || !on.length} onClick=${() => send(on)}>${busy ? '正在提交…' : `加进列表（${on.length}）`}</button><button type="button" class="btn btn-quiet" disabled=${busy} onClick=${() => send([])}>都不加</button></div>${err && html`<p class="ask-err" role="alert">${err}</p>`}</div>`}</article>`;
}

function Needs({ items: live, proposals }) {
  const { settled } = useStore();
  const [openId, setOpenId] = useState(null); const [result, setResult] = useState(null);
  const box = useRef(); const timer = useRef(); const refocus = useRef(false);
  let items = live;
  if (result) { items = live.filter((i) => i.id !== result.id); items = [...items.slice(0, result.at), result.item, ...items.slice(result.at)]; }      // 盖章期间，这一行留在原位
  const current = openId === null ? items[0]?.id || (proposals.length ? 'props' : '') : openId;
  const advance = async () => {
    clearTimeout(timer.current); refocus.current = box.current?.contains(document.activeElement) || document.activeElement === document.body;
    setResult(null); setOpenId(null);
  };
  useEffect(() => () => clearTimeout(timer.current), []);
  useEffect(() => { if (!result && refocus.current) { refocus.current = false; box.current?.querySelector('.need-head')?.focus({ preventScroll: true }); } }, [result]);
  const onDone = (item, at) => (fresh, res) => {
    if (!res) { loadHome(); return; }              // 版本冲突：换成最新内容再看
    setResult({ id: item.id, item, at, ...res }); setOpenId(item.id); set({ settled: [{ item: fresh, text: res.short }, ...settled].slice(0, 20) });
    loadHome(); timer.current = setTimeout(advance, NEXT_AFTER);
  };
  const n = live.length + (proposals.length ? 1 : 0); const last = settled[0]; const toggle = (id) => () => setOpenId(current === id ? '' : id);
  return html`<section class="needs" aria-labelledby="needs-h" ref=${box}>
    ${n > 0 || result ? html`<header class="sec"><h2 id="needs-h">等你处理</h2>${n > 0 && html`<b class="count is-hot">${n}</b>`}</header>
    <div class="queue">${items.map((i, at) => html`<${Need} key=${i.id} item=${i} open=${i.id === current} result=${result?.id === i.id ? result : null} onToggle=${toggle(i.id)} onDone=${onDone(i, at)} onNext=${advance}/>`)}
      ${proposals.length > 0 && html`<${Proposals} key="props" list=${proposals} open=${current === 'props'} onToggle=${toggle('props')} onDone=${() => setOpenId(null)}/>`}</div>`
    : html`<div class="calm"><${Mochi} size=${46}/><p id="needs-h"><b>没有等你的事</b><span>有要你定的，会排在这里。</span></p></div>`}
    ${last && !result && html`<p class="just">刚处理：<a href=${itemHref(last.item)}>${last.item.title}</a>，${last.text}<button type="button" class="linkish" onClick=${() => talkAbout(last.item, `刚才 #${last.item.num} 我点错了，应该是：`)}>点错了</button></p>`}
  </section>`;
}

// ---- 其余：一行一件。右边那格按类型变样：成品给小图，工单给走到哪步，发版给进度，提醒什么都不放 ----
export function TaskLine({ item, grip, style, dragging, fresh }) {
  const pic = item.layout === 'media' || (item.cover && !item.progress);
  return html`<li class="task" data-id=${item.id} data-drag=${dragging} data-fresh=${fresh} style=${style}>
    ${grip && html`<button type="button" class="grip" aria-label=${`移动「${item.title}」，按上下方向键`} ...${grip}>${Icon.grip(16)}</button>`}
    <a class="task-a" data-nav data-status=${item.status} href=${itemHref(item)}><${Seal} item=${item}/><span class="t-title" data-lead=${lead(item.title)} data-unseen=${item.unseen}>${item.title}</span>
      <span class="t-now"><${StatusDot} status=${item.status} size=${14}/><span title=${item.headline}>${item.headline}</span></span>
      <span class="t-view">${pic ? html`<${Pic} ...${item.cover}/>` : html`<${MiniTrack} item=${item}/>`}</span>
      <span class="t-owner"><${Owner} item=${item}/></span>
      <span class="t-hands">${item.workers_running > 0 && html`<span role="img" aria-label=${`${item.workers_running} 个 worker 在做`} title=${`${item.workers_running} 个 worker 在做`}>${Icon.hands(15)}${item.workers_running}</span>`}</span></a></li>`;
}
function Rest({ tasks, groups, mobile, fresh }) {
  const saved = () => { try { return localStorage.getItem('mashu.next.by') === 'group'; } catch { return false; } };
  const [by, setBy] = useState(saved()); const [order, setOrder] = useState(null); const [sorting, setSorting] = useState(false); const [said, setSaid] = useState('');
  const list = order ? order.map((id) => tasks.find((t) => t.id === id)).filter(Boolean).concat(tasks.filter((t) => !order.includes(t.id))) : tasks;
  const ids = list.map((t) => t.id);
  const onMove = async (id, before, next) => {
    const t = tasks.find((x) => x.id === id); setOrder(next); setSaid(`${t.title}，移到第 ${next.indexOf(id) + 1} 位`);
    requestAnimationFrame(() => document.activeElement === document.body && document.querySelector(`[data-id="${id}"] .grip`)?.focus());
    try { await act(t, 'move', { before }); await loadHome(); } catch { toast('顺序没存上，再拖一次'); } finally { setOrder(null); }
  };
  const sort = useSort(ids, onMove);
  const pick = (g) => { setBy(g); setSorting(false); try { localStorage.setItem('mashu.next.by', g ? 'group' : 'mine'); } catch { /* 只在本页记住 */ } };
  const top = (id) => { const g = groups.find((x) => x.id === id); return g?.parent || id; };
  return html`<section class="rest" aria-labelledby="rest-h"><header class="sec"><h2 id="rest-h">在推进</h2><b class="count">${tasks.length}</b>
      ${mobile && !by && tasks.length > 1 && html`<button type="button" class="linkish sort-btn" aria-pressed=${sorting} onClick=${() => setSorting(!sorting)}>${sorting ? '排好了' : '排序'}</button>`}
      <div class="seg" role="group" aria-label="怎么排">${[[false, '我的顺序'], [true, '按范围']].map(([k, n]) => html`<button type="button" aria-pressed=${by === k} onClick=${() => pick(k)}>${n}</button>`)}</div></header>
    ${!tasks.length ? html`<p class="hint">列表是空的。在上面写一句话，或者直接跟麻薯说。</p>`
      : by ? groups.filter((g) => !g.parent).map((g) => { const mine = list.filter((t) => top(t.group) === g.id); return mine.length > 0 && html`<div class="by" key=${g.id}><h3>${g.title}</h3><ul class="tasks">${mine.map((t) => html`<${TaskLine} key=${t.id} item=${t} fresh=${fresh === t.id}/>`)}</ul></div>`; })
      : html`<ul class="tasks" ref=${sort.list} data-sorting=${sorting} data-dragging=${!!sort.dragging}>${list.map((t, i) => html`<${TaskLine} key=${t.id} item=${t} grip=${sort.grip(t.id)} style=${sort.shift(t.id, i)} dragging=${sort.dragging === t.id} fresh=${fresh === t.id}/>`)}</ul>`}
    <p class="sr" role="status">${said}</p></section>`;
}
const Fold = ({ name, list }) => (list.length ? html`<details class="fold"><summary data-nav><span class="twist">${Icon.next(14)}</span>${name} ${list.length} 件</summary><ul class="tasks">${list.map((t) => html`<${TaskLine} key=${t.id} item=${{ ...t, cover: undefined, progress: undefined, layout: 'line' }}/>`)}</ul></details>` : null);

export function Home() {
  const { home, homeError } = useStore(); const { mobile } = useViewport(); const [fresh, setFresh] = useState('');
  useEffect(() => { loadHome(); }, []);
  useEffect(() => { if (!fresh) return undefined; const t = setTimeout(() => setFresh(''), 2600); return () => clearTimeout(t); }, [fresh]);
  if (!home) return html`<div class="page home" aria-busy="true">${homeError && html`<div class="calm"><p><b>没连上 Mashu 工作台</b><span>${homeError}</span></p><button type="button" class="btn" onClick=${loadHome}>再试一次</button></div>`}</div>`;
  return html`<div class="page home">
    <header class="brief">${mobile && html`<button type="button" class="brief-face" onClick=${() => go('#/chat')} aria-label="跟麻薯说"><${Mochi} size=${34}/></button>`}
      <div><p class="date">${today()}</p><h1>${home.manager.brief?.text || (home.needs_you.length ? '有几件事等你定。' : '今天没有要你定的事。')}</h1></div></header>
    <${Add} onAdded=${(t) => { setFresh(t.id); toast(`加上了 #${t.num}，交给${t.bot.name}`); }}/>
    <${Needs} items=${home.needs_you} proposals=${home.proposals}/>
    <${Rest} tasks=${home.tasks} groups=${home.groups} mobile=${mobile} fresh=${fresh}/>
    <footer class="folds"><${Working} n=${home.workers.running}/><${Fold} name="今天做完" list=${home.done_today}/><${Fold} name="先放着" list=${home.parked}/><a class="all-link" data-nav href="#/all">全部记录 ${home.total} 件</a></footer>
  </div>`;
}
