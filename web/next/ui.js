// 各页共用的小元件：麻薯团子、一字印、状态、进度、图片、时间。
import { html, useState } from './vendor/preact-htm.js';
import { set } from './store.js';

const svg = (d, size = 22, w = 1.6) => html`<svg class="ic" width=${size} height=${size} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width=${w} stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${d}</svg>`;
export const Icon = {
  home: (s) => svg(html`<path d="M12 5.2c4.6 0 7.4 3.3 7.4 7.4H4.6c0-4.1 2.8-7.4 7.4-7.4z"/><path d="M3 16.4h18M6.5 19.4h11"/>`, s),
  items: (s) => svg(html`<rect x="4" y="4" width="6.5" height="6.5" rx="1.6"/><rect x="4" y="13.5" width="6.5" height="6.5" rx="1.6"/><path d="M14 7.2h6M14 16.8h6"/>`, s),
  spaces: (s) => svg(html`<rect x="4" y="5" width="16" height="5" rx="1.6"/><path d="M7.5 10v7.5M7.5 13.5H11M7.5 17.5H11"/><path d="M14 13.5h6M14 17.5h6"/>`, s),
  more: (s) => svg(html`<circle cx="5.5" cy="12" r=".9" fill="currentColor"/><circle cx="12" cy="12" r=".9" fill="currentColor"/><circle cx="18.5" cy="12" r=".9" fill="currentColor"/>`, s),
  send: (s) => svg(html`<path d="M12 19V5M5.5 11.5 12 5l6.5 6.5"/>`, s, 2),
  back: (s) => svg(html`<path d="M14.5 5.5 8 12l6.5 6.5"/>`, s),
  next: (s) => svg(html`<path d="M9.5 5.5 16 12l-6.5 6.5"/>`, s),
  close: (s) => svg(html`<path d="M18 6 6 18M6 6l12 12"/>`, s),
  search: (s) => svg(html`<circle cx="11" cy="11" r="6.5"/><path d="m20 20-4.2-4.2"/>`, s),
  filter: (s) => svg(html`<path d="M4 7h16M7 12h10M10 17h4"/>`, s),
  plus: (s) => svg(html`<path d="M12 5v14M5 12h14"/>`, s),
  minus: (s) => svg(html`<path d="M5 12h14"/>`, s),
  fit: (s) => svg(html`<path d="M4 9V5.5A1.5 1.5 0 0 1 5.5 4H9M15 4h3.5A1.5 1.5 0 0 1 20 5.5V9M20 15v3.5a1.5 1.5 0 0 1-1.5 1.5H15M9 20H5.5A1.5 1.5 0 0 1 4 18.5V15"/>`, s),
  star: (s) => svg(html`<path d="m12 4.5 2.3 4.7 5.2.8-3.8 3.6.9 5.2L12 16.3l-4.6 2.5.9-5.2L4.5 10l5.2-.8z"/>`, s),
  link: (s) => svg(html`<path d="M14 5h5v5M19 5l-8.5 8.5M10 6H6.5A1.5 1.5 0 0 0 5 7.5v10A1.5 1.5 0 0 0 6.5 19h10a1.5 1.5 0 0 0 1.5-1.5V14"/>`, s),
  grip: (s) => svg(html`<circle cx="9" cy="6" r="1.1" fill="currentColor"/><circle cx="15" cy="6" r="1.1" fill="currentColor"/><circle cx="9" cy="12" r="1.1" fill="currentColor"/><circle cx="15" cy="12" r="1.1" fill="currentColor"/><circle cx="9" cy="18" r="1.1" fill="currentColor"/><circle cx="15" cy="18" r="1.1" fill="currentColor"/>`, s, 1),
  hands: (s) => svg(html`<circle cx="12" cy="8" r="3.2"/><path d="M5.5 19c.6-3.4 3-5.2 6.5-5.2s5.9 1.8 6.5 5.2"/>`, s),
  down: (s) => svg(html`<path d="M12 5v14M18.5 12.5 12 19l-6.5-6.5"/>`, s),
};

// 麻薯是一只团子，只有它有脸；bot 是同样的团子，写着自己的头一个字；worker 没有形象
export function Mochi({ name = '', size = 28, thinking = false }) {
  const flavor = name ? ([...name].reduce((n, c) => n + c.codePointAt(0), 0) % 4) + 1 : 0;
  return html`<svg class=${`mochi${thinking ? ' is-thinking' : ''}`} data-flavor=${flavor} width=${size} height=${size} viewBox="0 0 32 32" aria-hidden="true">
    <path class="mochi-body" d="M16 5.6c7.4 0 12.2 5 12.2 11.3 0 6-4.6 9.3-12.2 9.3S3.8 22.9 3.8 16.9C3.8 10.6 8.6 5.6 16 5.6z"/>
    ${name ? html`<text x="16" y="16.8" text-anchor="middle" dominant-baseline="central">${[...name][0].toUpperCase()}</text>` : html`<g class="mochi-face"><circle cx="12.2" cy="16.8" r="1.35"/><circle cx="19.8" cy="16.8" r="1.35"/></g>`}</svg>`;
}

// 一字印：Task 类型的标记。字由后台给，新增类型不用改前端
export function Seal({ item, size = '' }) {
  const mark = [...(item.mark || item.type_label || 'T')][0];
  return html`<span class=${`seal ${size}`} data-hot=${item.status === 'needs_you'} data-quiet=${['done', 'canceled'].includes(item.status)} title=${item.type_label}>${mark}</span>`;
}

// 标题以《「“（开头时，字形左半边是空的，看着像多缩进了一截；往回收半个字，和别的行对齐
export const lead = (s) => /^[《「『“‘（【]/.test(s || '');
export const STATUS = { needs_you: '等你', working: '在做', waiting: '等外部', planned: '先放着', done: '完成', canceled: '取消' };
export function StatusDot({ status, size = 15 }) {
  const c = { cx: 8, cy: 8, r: 5.8 };
  const g = {
    needs_you: html`<rect x="2.5" y="2.5" width="11" height="11" rx="2.8" fill="currentColor" stroke="none"/>`,
    working: html`<circle ...${c}/><path d="M8 4.7a3.3 3.3 0 0 1 0 6.6z" fill="currentColor" stroke="none"/>`,
    waiting: html`<circle ...${c}/><path d="M8 4.9V8l2 1.4"/>`,
    planned: html`<circle ...${c} stroke-dasharray="2.2 2.350"/>`,
    done: html`<circle ...${c}/><path d="m5.5 8.2 1.8 1.7 3.2-3.6"/>`,
    canceled: html`<circle ...${c}/><path d="M5.6 8h4.8"/>`,
  }[status];
  return html`<svg class="dot" data-s=${status} width=${size} height=${size} viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round" role="img" aria-label=${STATUS[status] || status}>${g}</svg>`;
}

// 走到哪一步：有步骤名就画步骤，没有就画一根条
export function Track({ item }) {
  const p = item.progress;
  if (!p || !p.total) return null;
  const hot = item.status === 'needs_you';
  if (!p.steps?.length) {
    return html`<div class="bar" data-hot=${hot} role="img" aria-label=${`${p.total} 项完成 ${p.done} 项`}>
      <span class="bar-line"><i style=${`width:${Math.round((p.done / p.total) * 100)}%`}></i></span><span class="bar-num">${p.done}/${p.total}</span>${p.label && html`<span class="bar-label">${p.label}</span>`}
    </div>`;
  }
  const at = Math.min(p.done, p.steps.length - 1);
  return html`<ol class="track" data-hot=${hot} style=${`--n:${p.steps.length}`} aria-label=${`第 ${at + 1} 步，共 ${p.steps.length} 步：${p.steps[at]}`}>
    ${p.steps.map((s, i) => html`<li data-s=${i < p.done ? 'done' : i === p.done ? 'now' : 'todo'}><i></i><span>${s}</span></li>`)}
  </ol>`;
}
// 一行里用的极简进度
export function MiniTrack({ item }) {
  const p = item.progress;
  if (!p?.total) return html`<span class="mini"></span>`;
  if (p.steps?.length) {
    return html`<span class="mini" role="img" aria-label=${`第 ${Math.min(p.done + 1, p.total)} 步，共 ${p.total} 步`}><span class="mini-text">${p.steps[Math.min(p.done, p.total - 1)]}</span><span class="mini-dots">${p.steps.map((_, i) => html`<i data-s=${i < p.done ? 'done' : i === p.done ? 'now' : 'todo'}></i>`)}</span></span>`;
  }
  return html`<span class="mini" role="img" aria-label=${`${p.total} 项完成 ${p.done} 项`}><span class="mini-text">${p.done}/${p.total}</span><span class="mini-bar"><i style=${`width:${(p.done / p.total) * 100}%`}></i></span></span>`;
}

export function Pic({ src, alt, w, h, onOpen, badge, lazy = true, class: cls = '' }) {
  const [bad, setBad] = useState(false);
  const body = bad ? html`<span class="pic-bad"><b>图没取到</b><span>${alt}</span></span>`
    : html`<img src=${src} alt=${alt || ''} width=${w} height=${h} loading=${lazy ? 'lazy' : 'eager'} decoding="async" onError=${() => setBad(true)}/>`;
  const extra = badge && html`<span class="pic-badge">${badge}</span>`;
  if (!onOpen || bad) return html`<span class=${`pic ${cls}`}>${body}${extra}</span>`;
  return html`<button type="button" class=${`pic ${cls}`} aria-label=${`放大：${alt || '图片'}`} onClick=${(e) => { e.preventDefault(); e.stopPropagation(); onOpen(); }}>${body}${extra}</button>`;
}
export const openViewer = (items, index = 0) => set({ viewer: { items, index } });

const pad = (n) => String(n).padStart(2, '0');
export const clock = (iso) => { const d = new Date(iso); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };
const dayDiff = (d) => Math.round((new Date().setHours(0, 0, 0, 0) - new Date(d).setHours(0, 0, 0, 0)) / 864e5);
export function ago(iso) {
  const d = new Date(iso); const min = Math.floor((Date.now() - d) / 60000);
  if (min < 1) return '刚刚';
  if (min < 60) return `${min} 分钟前`;
  if (min < 60 * 12) return `${Math.floor(min / 60)} 小时前`;
  const n = dayDiff(d);
  return n === 0 ? '今天' : n === 1 ? '昨天' : n === 2 ? '前天' : `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
}
export function dayLabel(iso) {
  const d = new Date(iso); const n = dayDiff(d);
  return n === 0 ? '今天' : n === 1 ? '昨天' : n === 2 ? '前天' : `${d.getMonth() + 1} 月 ${d.getDate()} 日`;
}
export const today = () => { const d = new Date(); return `${d.getMonth() + 1} 月 ${d.getDate()} 日　星期${'日一二三四五六'[d.getDay()]}`; };
// 谁在负责：「工作区 · bot」；两个名字一样时只写一次
export const Owner = ({ item }) => { const w = item.workspace?.title; const b = item.bot?.name; return html`<span class="owner" title=${w && w !== b ? `${w} · ${b}` : b}>${w && w !== b && html`<span class="owner-ws">${w} · </span>`}${b}</span>`; };
