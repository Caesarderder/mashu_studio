// 页面唯一的取数入口。第一步只有演示后台；第二步在这里换成带令牌的 fetch，接口形状不变。
import { demoServer } from './demo/client.js';

const params = new URLSearchParams(location.search);
export const DEMO = { mode: ['normal', 'empty', 'stress'].includes(params.get('demo')) ? params.get('demo') : 'normal', sim: params.get('sim') || '' };
const server = demoServer(DEMO.mode, { sim: DEMO.sim, delay: Number(params.get('delay') || 260) });
if (params.has('debug')) window.__demo = server;

export class ApiError extends Error {
  constructor(status, body) { super(body?.error || '出错了'); this.status = status; this.body = body; }
}

async function call(method, path, body) {
  let res;
  try { res = await server.request(method, path, body); }
  catch { throw new ApiError(0, { error: '没连上 Mashu 工作台' }); }
  if (res.status >= 400) throw new ApiError(res.status, res.data);
  return res.data;
}
export const get = (path) => call('GET', path);
export const post = (path, body) => call('POST', path, body);

// 防重复：同一件事、同一版本、同一个动作只有一个 key。
// 连点时直接返回还没回来的那次请求；断网后重试沿用原来的 key，后台不会做两遍。
const inflight = new Map();
const keys = new Map();
export function act(item, action, extra = {}) {
  const slot = [item.id, item.version, action, item.ask?.id || '', extra.option || '', extra.status || '', extra.before ?? ''].join('|');
  if (inflight.has(slot)) return inflight.get(slot);
  if (!keys.has(slot)) keys.set(slot, newKey());
  const p = post(`/api/items/${encodeURIComponent(item.id)}/action`, { action, version: item.version, key: keys.get(slot), ...extra })
    .then((r) => { keys.delete(slot); return r; })
    .finally(() => inflight.delete(slot));
  inflight.set(slot, p);
  return p;
}
export const newKey = () => crypto.randomUUID?.() || `${Date.now()}-${Math.random().toString(16).slice(2)}`;
