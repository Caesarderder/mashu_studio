// Task 内容区块。kind 只有约定里的 8 种；遇到不认识的就按文字显示，不报错
import { html, useEffect, useRef, useState } from './vendor/preact-htm.js';
import { Markdown } from './md.js';
import { Icon, Pic, openViewer } from './ui.js';
import { Ask } from './ask.js';

let mermaidReady;
function loadMermaid() {      // 3.5 MB，只有页面里真有图才加载
  mermaidReady ||= new Promise((ok, no) => {
    const s = document.createElement('script'); s.src = new URL('./vendor/mermaid.min.js', import.meta.url).href;
    s.onload = () => ok(globalThis.mermaid); s.onerror = () => { mermaidReady = null; no(new Error('图表组件没加载出来')); };
    document.head.append(s);
  });
  return mermaidReady;
}
let seq = 0; let queue = Promise.resolve();
function draw(source) {       // mermaid 的主题是全局的，排队画，避免两张图互相串色
  return queue = queue.catch(() => {}).then(async () => {
    const m = await loadMermaid(); const css = getComputedStyle(document.documentElement); const v = (n) => css.getPropertyValue(n).trim();
    const dark = document.documentElement.dataset.theme === 'dark';
    const tint = dark ? ['#2f2b33', '#33302a', '#2a322d', '#2b2f38', '#352b2f'] : ['#f1eff3', '#f5f1e6', '#eaf0ea', '#e9edf3', '#f4eaec'];
    const scale = {}; for (let i = 0; i < 12; i++) { scale[`cScale${i}`] = tint[i % 5]; scale[`cScaleLabel${i}`] = v('--ink'); scale[`cScaleInv${i}`] = v('--line-2'); }
    m.initialize({ startOnLoad: false, securityLevel: 'strict', theme: 'base', fontFamily: css.getPropertyValue('--font').trim(), flowchart: { curve: 'basis', padding: 14, htmlLabels: false }, mindmap: { padding: 14 },
      themeVariables: { darkMode: dark, background: v('--paper'), primaryColor: v('--rice'), primaryBorderColor: v('--ink-3'), primaryTextColor: v('--ink'), secondaryColor: v('--rice'), tertiaryColor: v('--paper'), lineColor: v('--ink-3'), textColor: v('--ink'), edgeLabelBackground: v('--paper'), fontSize: '15px', git0: v('--ink'), gitBranchLabel0: v('--paper'), ...scale } });
    return (await m.render(`mm${++seq}`, source)).svg;
  });
}
export function Diagram({ source, title }) {
  const [svg, setSvg] = useState(''); const [err, setErr] = useState('');
  useEffect(() => {
    let live = true;
    const run = () => draw(source).then((s) => live && (setSvg(s), setErr(''))).catch((e) => live && setErr(e.message || '画不出来'));
    run(); addEventListener('themechange', run);
    return () => { live = false; removeEventListener('themechange', run); };
  }, [source]);
  if (err) return html`<div class="diagram-bad"><p>这张图画不出来，先看原文：</p><pre>${source}</pre></div>`;
  if (!svg) return html`<div class="diagram is-loading" aria-busy="true">正在画图…</div>`;
  return html`<button type="button" class="diagram" onClick=${() => openViewer([{ svg, caption: title }])} aria-label=${`放大：${title || '图'}`}>
    <span dangerouslySetInnerHTML=${{ __html: svg }}></span><span class="diagram-hint">${Icon.fit(15)} 放大</span></button>`;
}

function Gallery({ items }) {
  const [at, setAt] = useState(0); const it = items[at] || items[0]; const strip = useRef();
  if (!it) return null;
  return html`<div class="gallery">
    <${Pic} key=${it.src} ...${it} lazy=${false} class=${`pic-main${it.h > it.w ? ' is-tall' : ''}`} onOpen=${() => openViewer(items, at)}/>
    <p class="gallery-cap">${it.caption || it.alt}</p>
    ${items.length > 1 && html`<div class="strip" ref=${strip} role="group" aria-label="选一张看">
      ${items.map((x, i) => html`<button type="button" aria-pressed=${i === at} aria-label=${`第 ${i + 1} 张：${x.caption || x.alt}`} onClick=${() => setAt(i)}><${Pic} src=${x.src} alt=${x.alt} w=${x.w} h=${x.h}/></button>`)}
    </div>`}
  </div>`;
}
const safeHref = (u) => (/^(https?:|#|\/(?!\/)|\.\/)/i.test(String(u || '').trim()) ? u : undefined);
const num = (s) => /^[-+約约~\d]/.test(String(s)) && /\d/.test(String(s)) && String(s).length < 10;

const KIND = {
  text: (b) => html`<${Markdown} text=${b.text}/>`,
  facts: (b) => html`<dl class="facts">${b.items.map((f) => html`<div><dt>${f.label}</dt><dd>${f.value}</dd></div>`)}</dl>`,
  checklist: (b) => html`<ul class="checks">${b.items.map((c) => html`<li data-done=${!!c.done}><span class="check" role="img" aria-label=${c.done ? '已完成' : '未完成'}>${c.done && html`<svg viewBox="0 0 16 16" width="12" height="12" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round"><path d="m3.5 8.5 3 3 6-7"/></svg>`}</span><span>${c.text}</span></li>`)}</ul>`,
  gallery: (b) => html`<${Gallery} items=${b.items}/>`,
  link: (b) => html`<a class="link-card" href=${safeHref(b.href)} target="_blank" rel="noopener noreferrer"><span><b>${b.text || b.href}</b>${b.note && html`<span>${b.note}</span>`}</span>${Icon.link(18)}</a>`,
  table: (b) => html`<div class="table-wrap md"><table><thead><tr>${b.columns.map((c, i) => html`<th data-num=${b.rows.every((r) => num(r[i]))}>${c}</th>`)}</tr></thead>
    <tbody>${b.rows.map((r) => html`<tr>${r.map((c, i) => html`<td data-num=${b.rows.every((x) => num(x[i]))}>${c}</td>`)}</tr>`)}</tbody></table></div>`,
  diagram: (b) => html`<${Diagram} source=${b.source} title=${b.title}/>`,
  question: (b, item, onDone) => (b.ask && b.ask.id !== item.ask?.id ? html`<${Ask} item=${{ ...item, ask: b.ask }} onDone=${onDone}/>` : null),
};
export function Block({ block, item, onDone }) {
  const body = KIND[block.kind] ? KIND[block.kind](block, item, onDone) : html`<${Markdown} text=${block.text || ''}/>`;
  if (!body) return null;
  return html`<section class="block" data-kind=${block.kind}>${block.title && html`<h2>${block.title}</h2>`}${body}</section>`;
}
