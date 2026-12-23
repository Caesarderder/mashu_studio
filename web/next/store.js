// 很小的全局状态：首页数据、地址、主题、麻薯栏开合、提示。页面之间只靠它通气。
import { useState, useEffect } from './vendor/preact-htm.js';
import { get } from './api.js';

const state = { home: null, homeError: '', settled: [], toast: '', context: null, viewer: null, team: null, teamError: '' };
const subs = new Set();
export function set(patch) { Object.assign(state, patch); subs.forEach((f) => f()); }
export const peek = () => state;
export function useStore() {
  const [, bump] = useState(0);
  useEffect(() => { const f = () => bump((n) => n + 1); subs.add(f); return () => subs.delete(f); }, []);
  return state;
}

export async function loadHome() {
  try { set({ home: await get('/api/home'), homeError: '' }); }
  catch (e) { set({ homeError: e.message }); }
}

let toastTimer;
export function toast(text) { clearTimeout(toastTimer); set({ toast: text }); toastTimer = setTimeout(() => set({ toast: '' }), 3200); }

// ---- 地址 ----
export function parseRoute(hash = location.hash) {
  const [path, query = ''] = hash.replace(/^#/, '').split('?');
  const seg = path.split('/').filter(Boolean).map(decodeURIComponent);
  return { page: seg[0] || 'home', id: seg[1] || '', q: new URLSearchParams(query) };
}
export function useRoute() {
  const [route, setRoute] = useState(parseRoute());
  useEffect(() => { const f = () => setRoute(parseRoute()); addEventListener('hashchange', f); return () => removeEventListener('hashchange', f); }, []);
  return route;
}
export const go = (hash) => { location.hash = hash; };
export const itemHref = (it) => `#/tasks/${it.num}`;
export function listHref(q) { const s = new URLSearchParams([...q].filter(([, v]) => v)).toString(); return `#/all${s ? `?${s}` : ''}`; }

// ---- 屏幕 ----
const read = () => ({ mobile: innerWidth < 760, wide: innerWidth >= 1200, h: innerHeight });
export function useViewport() {
  const [v, setV] = useState(read());
  useEffect(() => {
    const f = () => setV((o) => { const n = read(); return n.mobile === o.mobile && n.wide === o.wide && n.h === o.h ? o : n; });
    addEventListener('resize', f); return () => removeEventListener('resize', f);
  }, []);
  return v;
}

// ---- 主题：和旧网页共用同一个设置 ----
export const themeSetting = () => { try { return localStorage.getItem('mashu.theme') || 'auto'; } catch { return 'auto'; } };
export function applyTheme(t = themeSetting()) {
  const dark = t === 'dark' || (t === 'auto' && matchMedia('(prefers-color-scheme: dark)').matches);
  document.documentElement.dataset.theme = dark ? 'dark' : 'light';
  dispatchEvent(new Event('themechange'));
}
export function setTheme(t) { try { localStorage.setItem('mashu.theme', t); } catch { /* 隐私模式存不了，只在本页生效 */ } applyTheme(t); set({}); }
matchMedia('(prefers-color-scheme: dark)').addEventListener('change', () => applyTheme());
