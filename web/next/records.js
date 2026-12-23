// 全部记录：按范围、状态、类型查所有 Task。五种卡片版式由后台的 layout 决定，前端不认具体类型
import { html, useEffect, useRef, useState } from './vendor/preact-htm.js';
import { get } from './api.js';
import { useStore, loadHome, go, itemHref, listHref, toast } from './store.js';
import { Icon, Owner, Pic, STATUS, Seal, StatusDot, Track, ago, lead } from './ui.js';

const LAYOUTS = ['media', 'track', 'report', 'choice', 'line'];
const layoutOf = (i) => {
  if (['done', 'canceled', 'planned'].includes(i.status)) return 'line';      // 没在动的，一律只占一行
  if (LAYOUTS.includes(i.layout)) return i.layout;
  return i.cover ? 'media' : i.progress ? 'track' : i.ask?.options?.length ? 'choice' : 'line';
};
const Title = ({ i }) => html`<span class="row-title" data-lead=${lead(i.title)} data-unseen=${i.unseen}>${i.title}</span>`;
const Now = ({ i }) => html`<span class="row-now">${i.headline}</span>`;

const BODY = {
  media: (i) => html`${i.cover && html`<${Pic} ...${i.cover} badge=${i.media_count > 1 ? `${i.media_count} 张` : ''}/>`}<span class="row-text"><${Title} i=${i}/><${Now} i=${i}/>${i.ask && html`<span class="row-ask">${i.ask.question}</span>`}</span>`,
  track: (i) => html`<span class="row-text"><${Title} i=${i}/><${Now} i=${i}/><${Track} item=${i}/></span>${i.cover && html`<${Pic} ...${i.cover}/>`}`,
  report: (i) => html`<span class="row-text"><${Title} i=${i}/><span class="row-quote">${i.headline}</span></span>`,
  choice: (i) => html`<span class="row-text"><${Title} i=${i}/><${Now} i=${i}/>${i.ask?.options && html`<span class="row-opts">${i.ask.options.map((o) => html`<span data-rec=${o.id === i.ask.recommended}>${o.label}</span>`)}</span>`}</span>`,
  line: (i) => html`<span class="row-text"><${Title} i=${i}/><${Now} i=${i}/></span>`,
};
export function Row({ item }) {
  const kind = layoutOf(item);
  return html`<a class="row" data-nav data-layout=${kind} data-status=${item.status} href=${itemHref(item)}>
    <${Seal} item=${item}/><span class="row-body">${BODY[kind](item)}</span>
    <span class="row-meta"><${Owner} item=${item}/><span>${ago(item.updated_at)}</span></span></a>`;
}

const SECTIONS = [['needs_you', 4], ['working', 4], ['waiting', 3], ['planned', 3], ['done', 12], ['canceled', 0]];
function Section({ status, first, total, cap, query, only }) {
  const [open, setOpen] = useState(only || cap > 0); const [items, setItems] = useState(first); const [shown, setShown] = useState(only ? 60 : cap || 12); const [next, setNext] = useState(undefined); const [busy, setBusy] = useState(false);
  if (!total) return null;
  const more = async () => {      // 先把手上的显示完，不够再向后台要下一页
    if (busy) return; const want = shown + 20; setShown(want); if (items.length >= Math.min(want, total) || next === null) return;
    setBusy(true); const q = new URLSearchParams(query); q.set('status', status); q.set('limit', '60'); if (next) q.set('cursor', next);
    try { const d = await get(`/api/items?${q}`); setItems(next ? [...items, ...d.items] : d.items); setNext(d.next_cursor); } catch { setShown(shown); toast('没取到，再点一次'); } finally { setBusy(false); }
  };
  const list = items.slice(0, shown);
  return html`<section class="group"><h2><button type="button" class="group-head" aria-expanded=${open} onClick=${() => setOpen(!open)}>
      <${StatusDot} status=${status}/><span>${STATUS[status]}</span><b class=${`count${status === 'needs_you' ? ' is-hot' : ''}`}>${total}</b><span class="twist">${Icon.next(14)}</span></button></h2>
    ${open && html`<div class="rows">${list.map((i) => html`<${Row} key=${i.id} item=${i}/>`)}
      ${list.length < total && html`<button type="button" class="more-row" data-nav disabled=${busy} onClick=${more}>${busy ? '正在取…' : total - list.length > 20 ? `再显示 20 件，还有 ${total - list.length} 件` : `再显示 ${total - list.length} 件`}</button>`}</div>`}
  </section>`;
}

// 范围：一排标签，下级紧跟在上级后面。名单和层级都来自后台
function Groups({ groups, now, q }) {
  const link = (g) => { const n = new URLSearchParams(q); if (g) n.set('group', g); else n.delete('group'); return listHref(n); };
  const one = (g, child) => html`<a class="grp" data-child=${!!child} aria-current=${now === g.id ? 'page' : undefined} href=${link(g.id)}>${g.title}${g.counts?.needs_you ? html`<b class="count is-hot">${g.counts.needs_you}</b>` : null}</a>`;
  const bar = useRef();
  useEffect(() => { bar.current?.querySelector('[aria-current]')?.scrollIntoView({ block: 'nearest', inline: 'center' }); }, [now, groups.length]);
  return html`<nav class="groups" aria-label="范围" ref=${bar}>${one({ id: '', title: '全部' })}
    ${groups.filter((g) => !g.parent).map((g) => { const kids = groups.filter((k) => k.parent === g.id); return kids.length ? html`<span class="grp-set">${one(g)}${kids.map((k) => one(k, true))}</span>` : one(g); })}</nav>`;
}

export function Records({ route }) {
  const { home } = useStore();
  const q = route.q; const now = q.get('group') || '';
  const [data, setData] = useState(null); const [err, setErr] = useState('');
  const [word, setWord] = useState(q.get('q') || ''); const [panel, setPanel] = useState(!!(q.get('type') || q.get('status')));
  const typing = useRef();
  const key = q.toString();
  const load = () => get(`/api/items?${key}`).then((d) => { setData({ ...d, key }); setErr(''); }).catch((e) => setErr(e.message));
  useEffect(() => { if (!home) loadHome(); }, []);
  useEffect(() => { load(); setWord(q.get('q') || ''); }, [key]);
  useEffect(() => () => clearTimeout(typing.current), []);
  const patch = (p) => { const n = new URLSearchParams(q); for (const k in p) if (p[k]) n.set(k, p[k]); else n.delete(k); go(listHref(n)); };
  const search = (v) => { setWord(v); clearTimeout(typing.current); typing.current = setTimeout(() => patch({ q: v.trim() }), 220); };
  const groups = home?.groups || [];
  const active = ['type', 'status'].filter((k) => q.get(k)).length;
  const narrowed = active || q.get('q');
  const facet = data?.facets || { status: {}, type: [] };
  return html`<div class="page list">
      <h1>全部记录${home && html`<span class="h-n">${home.total} 件</span>`}</h1>
      <${Groups} groups=${groups} now=${now} q=${q}/>
      <div class="tools"><label class="search">${Icon.search(18)}<input id="item-search" type="search" value=${word} onInput=${(e) => search(e.target.value)} placeholder="搜标题、编号、bot" aria-label="搜索 Task" autocomplete="off"/></label>
        <button type="button" class="btn btn-quiet" aria-expanded=${panel} aria-label="筛选" onClick=${() => setPanel(!panel)}>${Icon.filter(18)}<span>筛选${active ? ` ${active}` : ''}</span></button></div>
      ${panel && html`<div class="panel">
        <div class="chips" role="group" aria-label="状态">${Object.keys(STATUS).filter((s) => facet.status[s] || q.get('status') === s).map((s) => html`<button type="button" class="chip" aria-pressed=${q.get('status') === s} onClick=${() => patch({ status: q.get('status') === s ? '' : s })}><${StatusDot} status=${s} size=${14}/>${STATUS[s]}<span class="chip-n">${facet.status[s] || 0}</span></button>`)}</div>
        <div class="chips" role="group" aria-label="类型">${facet.type.map((t) => html`<button type="button" class="chip" aria-pressed=${q.get('type') === t.type} onClick=${() => patch({ type: q.get('type') === t.type ? '' : t.type })}><${Seal} item=${{ mark: t.mark, type_label: t.label }} size="seal-s"/>${t.label}<span class="chip-n">${t.count}</span></button>`)}</div>
      </div>`}
      ${err ? html`<div class="calm"><p><b>没取到记录</b><span>${err}</span></p><button type="button" class="btn" onClick=${load}>再试一次</button></div>`
        : !data ? null
        : !data.items.length ? html`<div class="calm"><p><b>没有找到</b><span>${narrowed ? '换个词，或者去掉筛选。' : '这个范围里还没有 Task。'}</span></p>${narrowed && html`<button type="button" class="btn" onClick=${() => { setWord(''); go(listHref(new URLSearchParams(now ? { group: now } : {}))); }}>去掉筛选</button>`}</div>`
        : SECTIONS.map(([k, cap]) => html`<${Section} key=${`${k}|${data.key}`} status=${k} first=${data.items.filter((i) => i.status === k)} total=${q.get('status') && q.get('status') !== k ? 0 : facet.status[k] || 0} cap=${q.get('q') ? 12 : cap} query=${data.key} only=${q.get('status') === k}/>`)}
  </div>`;
}
