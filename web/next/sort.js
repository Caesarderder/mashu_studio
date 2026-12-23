// 拖动排序：鼠标、触屏、键盘都能用。只在抓手上起作用，不影响点开和滚动
import { useRef, useState } from './vendor/preact-htm.js';

export function useSort(ids, onMove) {
  const [drag, setDrag] = useState(null);      // {id, dy, to}
  const g = useRef(null);
  const list = useRef();
  const rows = () => [...list.current.children].filter((el) => el.dataset.id);
  const start = (id) => (e) => {
    if (e.button) return; e.preventDefault(); e.currentTarget.setPointerCapture(e.pointerId);
    const els = rows(); const i = els.findIndex((el) => el.dataset.id === id);
    g.current = { id, i, y: e.clientY, tops: els.map((el) => el.offsetTop), h: els[i].offsetHeight }; setDrag({ id, dy: 0, to: i, from: i, h: els[i].offsetHeight });
  };
  const move = (e) => {
    const s = g.current; if (!s) return; const dy = e.clientY - s.y; const mid = s.tops[s.i] + dy + s.h / 2;
    let to = s.tops.findIndex((t, n) => mid < t + (n === s.i ? s.h : rows()[n].offsetHeight)); if (to < 0) to = s.tops.length - 1;
    setDrag({ id: s.id, dy, to, from: s.i, h: s.h });
  };
  const end = () => { const s = g.current; g.current = null; if (!s) return; const d = drag; setDrag(null); if (d && d.to !== s.i) place(s.id, d.to); };
  const place = (id, to) => { const rest = ids.filter((x) => x !== id); const at = Math.max(0, Math.min(rest.length, to)); const next = [...rest]; next.splice(at, 0, id); onMove(id, rest[at] || null, next); };
  const key = (id) => (e) => {
    const d = { ArrowUp: -1, ArrowDown: 1 }[e.key]; if (!d) return; e.preventDefault(); e.stopPropagation(); const i = ids.indexOf(id); const to = i + d; if (to >= 0 && to < ids.length) place(id, to);
  };
  const shift = (id, i) => { if (!drag) return ''; if (id === drag.id) return `transform:translateY(${drag.dy}px);z-index:2`; if (i > drag.from && i <= drag.to) return `transform:translateY(${-drag.h}px)`; if (i < drag.from && i >= drag.to) return `transform:translateY(${drag.h}px)`; return ''; };
  return { list, dragging: drag?.id, shift, grip: (id) => ({ onPointerDown: start(id), onPointerMove: move, onPointerUp: end, onPointerCancel: end, onKeyDown: key(id) }) };
}
