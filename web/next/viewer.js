// 放大看：图片和图表共用。滚轮 / 双指缩放、拖动、双击切换大小、左右键翻页、Esc 关闭
import { html, useEffect, useLayoutEffect, useRef, useState } from './vendor/preact-htm.js';
import { set } from './store.js';
import { Icon } from './ui.js';

const clamp = (n, a, b) => Math.min(b, Math.max(a, n));
export function Viewer({ items, index }) {
  const [at, setAt] = useState(index);
  const [zoom, setZoom] = useState(1);
  const [bad, setBad] = useState(false);
  const dlg = useRef(); const stage = useRef(); const body = useRef();
  const t = useRef({ x: 0, y: 0, k: 1 }); const pts = useRef(new Map()); const drag = useRef(null);
  const it = items[at];

  const paint = () => { const { x, y, k } = t.current; if (body.current) body.current.style.transform = `translate(${x}px,${y}px) scale(${k})`; setZoom(k); };
  const reset = () => { t.current = { x: 0, y: 0, k: 1 }; paint(); };
  const zoomAt = (k2, cx, cy) => {
    const r = stage.current.getBoundingClientRect(); const s = t.current; const k = clamp(k2, 1, 8);
    const px = (cx ?? r.left + r.width / 2) - r.left - r.width / 2; const py = (cy ?? r.top + r.height / 2) - r.top - r.height / 2;
    t.current = k === 1 ? { x: 0, y: 0, k } : { k, x: px - ((px - s.x) / s.k) * k, y: py - ((py - s.y) / s.k) * k };
    paint();
  };
  const move = (d) => { if (items.length > 1) { setAt((n) => (n + d + items.length) % items.length); setBad(false); } };
  const close = () => set({ viewer: null });

  useEffect(() => { const back = document.activeElement; dlg.current.showModal(); return () => back?.focus?.(); }, []);
  useLayoutEffect(reset, [at]);
  useEffect(() => {
    const el = stage.current;
    const wheel = (e) => { e.preventDefault(); zoomAt(t.current.k * Math.exp(-e.deltaY * (e.ctrlKey ? 0.012 : 0.0022)), e.clientX, e.clientY); };
    el.addEventListener('wheel', wheel, { passive: false });
    return () => el.removeEventListener('wheel', wheel);
  }, []);

  const spread = () => { const [a, b] = [...pts.current.values()]; return { d: Math.hypot(a.x - b.x, a.y - b.y), x: (a.x + b.x) / 2, y: (a.y + b.y) / 2 }; };
  const down = (e) => {
    stage.current.setPointerCapture(e.pointerId); pts.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    drag.current = pts.current.size === 2 ? { pinch: spread().d, k: t.current.k } : { x: e.clientX, y: e.clientY, ox: t.current.x, oy: t.current.y, moved: 0 };
  };
  const drift = (e) => {
    if (!pts.current.has(e.pointerId)) return;
    pts.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    const g = drag.current; if (!g) return;
    if (g.pinch && pts.current.size === 2) { const s = spread(); zoomAt(g.k * (s.d / g.pinch), s.x, s.y); return; }
    if (g.pinch) return;
    const dx = e.clientX - g.x; const dy = e.clientY - g.y; g.moved = Math.max(g.moved, Math.hypot(dx, dy)); g.dx = dx;
    if (t.current.k > 1) { t.current.x = g.ox + dx; t.current.y = g.oy + dy; paint(); }
  };
  const up = (e) => {
    pts.current.delete(e.pointerId); const g = drag.current; drag.current = null;
    if (!g || g.pinch) return;
    if (t.current.k === 1 && Math.abs(g.dx || 0) > 60) move(g.dx < 0 ? 1 : -1);
    else if (g.moved < 6 && e.target === stage.current) close();
  };
  const key = (e) => {
    const f = { ArrowLeft: () => move(-1), ArrowRight: () => move(1), '+': () => zoomAt(t.current.k * 1.4), '=': () => zoomAt(t.current.k * 1.4), '-': () => zoomAt(t.current.k / 1.4), 0: reset }[e.key];
    if (f) { e.preventDefault(); f(); }
    e.stopPropagation();
  };
  return html`<dialog class="viewer" ref=${dlg} onClose=${close} onKeyDown=${key} aria-label="放大查看">
    <div class="v-stage" ref=${stage} data-zoomed=${zoom > 1} onPointerDown=${down} onPointerMove=${drift} onPointerUp=${up} onPointerCancel=${up}
      onDblClick=${(e) => (t.current.k > 1 ? reset() : zoomAt(2.5, e.clientX, e.clientY))}>
      <div class="v-body" ref=${body}>
        ${it.svg ? html`<div class="v-svg" dangerouslySetInnerHTML=${{ __html: it.svg }}></div>`
          : bad ? html`<p class="v-bad">图没取到：${it.alt}</p>`
          : html`<img key=${it.src} src=${it.src} alt=${it.alt || ''} draggable="false" onError=${() => setBad(true)}/>`}
      </div>
    </div>
    <div class="v-top"><span class="v-count">${items.length > 1 ? `${at + 1} / ${items.length}` : ''}</span>
      <span class="v-tools">
        <button type="button" onClick=${() => zoomAt(t.current.k / 1.4)} disabled=${zoom <= 1} aria-label="缩小">${Icon.minus(20)}</button>
        <button type="button" class="v-pct" onClick=${reset} aria-label="恢复适应窗口">${Math.round(zoom * 100)}%</button>
        <button type="button" onClick=${() => zoomAt(t.current.k * 1.4)} disabled=${zoom >= 8} aria-label="放大">${Icon.plus(20)}</button>
        <button type="button" onClick=${() => dlg.current.close()} aria-label="关闭">${Icon.close(20)}</button>
      </span></div>
    ${items.length > 1 && html`<button type="button" class="v-nav" data-d="prev" onClick=${() => move(-1)} aria-label="上一张">${Icon.back(24)}</button>
      <button type="button" class="v-nav" data-d="next" onClick=${() => move(1)} aria-label="下一张">${Icon.next(24)}</button>`}
    ${it.caption && html`<p class="v-cap">${it.caption}</p>`}
  </dialog>`;
}
