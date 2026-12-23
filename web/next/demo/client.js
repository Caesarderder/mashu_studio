// 演示用的「后台」：在浏览器里按接口约定 v1 应答，路径、状态码、版本号和防重复键都和正式接口一致。
// 第二步接真实接口时，只换掉 api.js 里选用的这个文件，页面代码不动。
import { build, botChat, olderChat, workerChat, TYPES } from './data.js';

export const LIMIT = { page: 60, headline: 40 };
const ORDER = { needs_you: 0, working: 1, waiting: 2, planned: 3, done: 4, canceled: 5 };
const CARD = ['id', 'num', 'title', 'type', 'type_label', 'mark', 'layout', 'group', 'status', 'headline', 'ask', 'bot', 'workspace',
  'progress', 'cover', 'media_count', 'updated_at', 'unseen', 'version', 'workers_running'];
const card = (it) => Object.fromEntries(CARD.filter((k) => it[k] !== undefined).map((k) => [k, it[k]]));
const recent = (a, b) => (a.updated_at < b.updated_at ? 1 : -1);

export function demoServer(mode = 'normal', { delay = 260, sim = '' } = {}) {
  const db = { ...build(mode), side: {} };
  const done = new Map();      // key → 上次的应答：同一个 key 再来一次，只回结果不重做
  let simulate = sim;          // conflict / offline：各触发一次，用来看出错时的样子
  const log = [];
  const wait = () => new Promise((r) => setTimeout(r, delay));
  const find = (ref) => db.items.find((i) => i.id === ref || String(i.num) === String(ref));

  // 首页就是机主的 Task 列表：等他处理的排最前，其余按他排的顺序；做完的、先放着的收起来
  function home() {
    const pick = (f) => db.items.filter(f); const mine = (a, b) => a.order - b.order;
    return {
      manager: db.manager,
      needs_you: pick((i) => i.status === 'needs_you').sort(mine).map(card),
      tasks: pick((i) => ['working', 'waiting'].includes(i.status)).sort(mine).map(card),
      done_today: pick((i) => i.status === 'done' && new Date(i.updated_at) > db.now - 12 * 36e5).sort(recent).map(card),
      parked: pick((i) => i.status === 'planned').sort(mine).map(card),
      proposals: db.proposals, total: db.items.length,
      groups: db.groups.map((g) => ({ ...g, counts: counts(g.id) })),
      workers: { running: workers().filter((w) => w.state === 'working').length },
    };
  }
  const workers = () => db.items.flatMap((i) => i.workers.map((w) => ({ ...w, bot: i.bot, item: { id: i.id, num: i.num, title: i.title } }))).sort((a, b) => (a.started_at < b.started_at ? 1 : -1));
  const within = (gid) => [gid, ...db.groups.filter((g) => g.parent === gid).map((g) => g.id)];
  function counts(gid) {
    const ids = within(gid); const out = {};
    for (const i of db.items) if (ids.includes(i.group)) out[i.status] = (out[i.status] || 0) + 1;
    return out;
  }
  function list(q) {
    const ids = q.get('group') ? within(q.get('group')) : null;
    const word = (q.get('q') || '').trim().toLowerCase();
    let items = db.items.filter((i) => !ids || ids.includes(i.group));
    if (word) items = items.filter((i) => `${i.num} ${i.title} ${i.headline} ${i.type_label} ${i.workspace?.title || ''} ${i.bot.name}`.toLowerCase().includes(word.replace(/^#/, '')));
    const facets = { status: {}, type: [] };
    const seen = {};
    for (const i of items) {
      facets.status[i.status] = (facets.status[i.status] || 0) + 1;
      if (!seen[i.type]) facets.type.push(seen[i.type] = { type: i.type, label: i.type_label, mark: i.mark, count: 0 });
      seen[i.type].count++;
    }
    if (q.get('status')) items = items.filter((i) => i.status === q.get('status'));
    if (q.get('type')) items = items.filter((i) => i.type === q.get('type'));
    items.sort((a, b) => ORDER[a.status] - ORDER[b.status] || (a.status === 'needs_you' ? a.order - b.order : recent(a, b)));
    const from = Number(q.get('cursor') || 0); const size = Number(q.get('limit') || LIMIT.page);
    // 没选状态时，每种状态各给前几件，数量在 facets 里；要更多再按状态翻页
    if (!q.get('status')) { const n = {}; items = items.filter((i) => (n[i.status] = (n[i.status] || 0) + 1) <= 12); return { items: items.map(card), next_cursor: null, facets }; }
    return { items: items.slice(from, from + size).map(card), next_cursor: items.length > from + size ? String(from + size) : null, facets };
  }

  function act(ref, body) {
    const it = find(ref);
    if (!it) return [404, { error: '没有这件 Task' }];
    if (!body.key) return [400, { error: '缺少 key' }];
    if (done.has(body.key)) return [200, { ...done.get(body.key), duplicate: true }];
    if (simulate === 'conflict' && ['answer', 'accept', 'return'].includes(body.action)) {
      simulate = ''; it.version++; it.headline = '刚刚又更新了一版，请再看一眼';
    }
    if (body.version !== it.version) return [409, { error: '这件 Task 刚更新过', item: card(it) }];
    const say = (text) => it.events.unshift({ id: `e_${it.num}_${Date.now()}`, at: new Date().toISOString(), who: '你', text });
    const settle = (headline, status = 'working') => { it.status = status; it.headline = headline; it.ask = undefined; };
    if (body.action === 'answer') {
      const opt = it.ask?.options?.find((o) => o.id === body.option);
      if (!opt) return [400, { error: '这个选项不在里面' }];
      say(`选了「${opt.label}」${body.text ? `：${body.text}` : ''}`); settle(`你定了「${opt.label}」，正在照办`);
    } else if (body.action === 'accept') { say('验收通过'); settle('你验收通过了', 'done'); }
    else if (body.action === 'return') {
      if (!String(body.text || '').trim()) return [400, { error: '退回要写一句原因' }];
      say(`退回：${body.text}`); settle('你退回了，正在按你说的改');
    } else if (body.action === 'comment') say(body.text);
    else if (body.action === 'set_status') { it.status = body.status; if (body.status === 'working') it.headline = '拿回来了，麻薯在安排谁来做'; }
    else if (body.action === 'move') {      // 排到谁前面；before 为空就是排到最后
      const rest = db.items.filter((i) => i !== it && ['working', 'waiting'].includes(i.status)).sort((a, b) => a.order - b.order);
      const at = body.before ? rest.findIndex((i) => i.id === body.before) : rest.length; rest.splice(at < 0 ? rest.length : at, 0, it); rest.forEach((i, n) => { i.order = n; });
    }
    else return [400, { error: `不认识的动作 ${body.action}` }];
    if (body.action !== 'move') { it.version++; it.updated_at = new Date().toISOString(); }
    log.push({ item: it.num, action: body.action, key: body.key });
    const res = { ok: true, item: card(it) };
    done.set(body.key, res);
    return [200, res];
  }

  // 加 Task：机主写一句，麻薯补齐范围、负责的 bot 和完成标准
  function add(text) {
    const has = (...w) => w.some((x) => text.includes(x));
    const group = has('仙诀') ? 'xianjue' : has('三国') ? 'sanguo' : has('工单', 'Builda', 'builda', '网页', 'App') ? 'builda' : 'company';
    const type = has('调研', '查一下', '看看市场') ? 'research' : has('提醒', '记得') ? 'reminder' : group === 'builda' ? 'ticket' : group === 'company' ? 'research' : 'feature';
    const space = db.workspaces.find((w) => w.id === group); const t = TYPES[type]; const num = Math.max(...db.items.map((i) => i.num)) + 1;
    const own = group === 'company' ? space.bots[1] : space.bots[0];
    const it = { id: `it_${num}`, num, title: text.replace(/[。.!！]+$/, '').slice(0, 60), type, type_label: t.label, mark: t.mark, layout: t.layout, group, status: 'working', headline: `刚加上，${own.name}在看怎么做`,
      bot: { id: own.id, name: own.name }, workspace: { id: space.id, title: space.title }, updated_at: new Date().toISOString(), unseen: false, version: 1, order: Math.min(...db.items.map((i) => i.order)) - 1,
      done_means: '', blocks: [], workers: [], workers_running: 0, steps: [], events: [{ id: `e_${num}_0`, at: new Date().toISOString(), who: '你', text: '加了这件 Task' }] };
    db.items.push(it); return it;
  }
  const once = (key, run) => { if (!key) return [400, { error: '缺少 key' }]; if (!done.has(key)) done.set(key, run()); return [200, done.get(key)]; };
  const REPLY = ['好，我去问负责的 bot，有结果直接更新到对应的 Task 上。', '不急的话我放到今天下午，做完给你看成品。', '明白。处理完只告诉你结果。'];
  let said = 0;
  function chatSend(to, body) {
    return once(body.key, () => {
      const it = body.item_id && find(body.item_id); const now = new Date().toISOString();
      const mine = { id: Date.now(), who: 'me', text: body.text, at: now, item: it ? { num: it.num, title: it.title } : undefined };
      const wish = to === 'mashu' && !it && /(加一?[个件]|帮我|记一下|安排|做一?[个版])/.test(body.text) && !/[？?吗]$/.test(body.text.trim());
      const made = wish && add(body.text.replace(/^(帮我|麻薯[，,]?|记一下[：:，,]?)/, '').trim());
      const text = made ? `整理成 Task 放进列表了：#${made.num} ${made.title}。交给${made.bot.name}，有进展会更新在那一行。` : `${it ? `关于 #${it.num}：` : ''}${REPLY[said++ % REPLY.length]}`;
      const reply = { id: Date.now() + 1, who: 'bot', at: now, text: `${text}\n\n（演示回复，没有真的派活）` };
      (to === 'mashu' ? db.chat : db.side[to] ||= []).push(mine, reply);
      return { message: mine, reply, task: made ? card(made) : undefined };
    });
  }
  const propose = (body) => once(body.key, () => {
    const yes = db.proposals.filter((p) => body.accept.includes(p.id)).map((p) => card(add(p.title)));
    db.proposals = db.proposals.filter((p) => !body.accept.includes(p.id) && !body.reject.includes(p.id));
    return { ok: true, tasks: yes };
  });

  async function request(method, path, body) {
    const url = new URL(path, 'http://demo');
    await wait();
    if (simulate === 'offline' && method === 'POST') { simulate = ''; throw new TypeError('Failed to fetch'); }
    const seg = url.pathname.split('/').filter(Boolean).slice(1);
    const copy = (status, data) => ({ status, data: structuredClone(data) });
    if (method === 'GET') {
      if (seg[0] === 'home') return copy(200, home());
      if (seg[0] === 'items' && !seg[1]) return copy(200, list(url.searchParams));
      if (seg[0] === 'items') {
        const it = find(decodeURIComponent(seg[1]));
        if (!it) return copy(404, { error: '没有这件 Task' });
        it.unseen = false;
        return copy(200, { ...it, events: it.events.slice(0, 5), events_cursor: it.events.length > 5 ? '5' : null });
      }
      if (seg[0] === 'workspaces') {
        const all = workers();
        return copy(200, { manager: db.manager, workspaces: db.workspaces.map((w) => ({ ...w, bots: w.bots.map((b) => {
          const mine = all.filter((x) => x.bot.id === b.id); const running = mine.filter((x) => x.state === 'working').length;
          return { ...b, state: running ? 'working' : 'idle', workers: { running, quiet: mine.length - running }, needs_you: db.items.filter((i) => i.bot.id === b.id && i.status === 'needs_you').length };
        }) })) });
      }
      if (seg[0] === 'workers' && !seg[1]) return copy(200, { workers: workers().filter((w) => (!url.searchParams.get('state') || w.state === url.searchParams.get('state')) && (!url.searchParams.get('bot') || w.bot.id === url.searchParams.get('bot'))) });
      if (seg[0] === 'workers') {
        const w = workers().find((x) => x.id === seg[1]); if (!w) return copy(404, { error: '没有这个 worker' });
        return copy(200, { ...w, messages: workerChat(find(w.item.id), w) });
      }
      if (seg[0] === 'bots' && seg[2] === 'messages') {
        if (seg[1] !== 'mashu') {
          const own = db.workspaces.flatMap((w) => w.bots).find((b) => b.id === seg[1]); if (!own) return copy(404, { error: '没有这个 bot' });
          db.side[seg[1]] ||= botChat(own, db.items.filter((i) => i.bot.id === seg[1]), db.now);
          return copy(200, { messages: db.side[seg[1]], more: false });
        }
        const before = Number(url.searchParams.get('before') || 0);
        if (!before) return copy(200, { messages: db.chat, more: true });
        return copy(200, { messages: olderChat(before, db.now), more: before > 21 });
      }
    }
    if (method === 'POST') {
      if (seg[0] === 'items' && !seg[1]) return copy(...once(body.key, () => ({ item: card(add(String(body.text || '').trim())) })));
      if (seg[0] === 'proposals') return copy(...propose(body));
      if (seg[0] === 'items' && seg[2] === 'action') return copy(...act(decodeURIComponent(seg[1]), body));
      if (seg[0] === 'bots' && seg[2] === 'messages') return copy(...chatSend(seg[1], body));
    }
    return copy(404, { error: 'not found' });
  }
  return { request, log, types: TYPES };
}
