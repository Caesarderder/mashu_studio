// 聊天：电脑上常驻右侧，手机上是一整页。往上翻自动接着取更早的
import { html, useEffect, useLayoutEffect, useRef, useState } from './vendor/preact-htm.js';
import { get, post, newKey } from './api.js';
import { useStore, set, itemHref, loadHome } from './store.js';
import { Markdown } from './md.js';
import { Icon, Mochi, clock, dayLabel } from './ui.js';

const keep = (k, v) => { try { if (v) localStorage.setItem(k, v); else localStorage.removeItem(k); } catch { /* 存不了草稿也能聊 */ } };
const saved = (k) => { try { return localStorage.getItem(k) || ''; } catch { return ''; } };
const cache = {};      // 换页回来不重新取，也不丢位置

export function Messages({ list, names }) {
  let day = '';
  return list.map((m) => {
    const d = dayLabel(m.at); const head = d !== day; day = d; const a = m.activity;
    return html`${head && html`<p class="chat-day" key=${`d-${m.id}`}>${d}</p>`}
      <div class="msg" data-who=${m.who} key=${m.id}>
        ${names?.[m.who] && html`<b class="msg-who">${names[m.who]}</b>`}
        ${a && html`<p class="msg-act">${a.label}，用了 ${a.secs >= 60 ? `${Math.floor(a.secs / 60)} 分 ` : ''}${a.secs % 60} 秒</p>`}
        ${m.item && html`<a class="msg-item" href=${itemHref(m.item)}>#${m.item.num} ${m.item.title}</a>`}
        ${m.who === 'me' ? html`<p class="msg-text">${m.text}</p>` : html`<${Markdown} text=${m.text}/>`}
        <time>${clock(m.at)}</time></div>`;
  });
}

// bot 不传就是麻薯；back 是手机上返回哪里；extra 放在标题右边
export function Chat({ bot, sub, extra, back, onClose, autofocus }) {
  const { context, home } = useStore(); const id = bot?.id || home?.manager.id || 'mashu'; const slot = bot ? id : 'manager'; const DRAFT = `mashu.next.draft.${slot}`;
  const [msgs, setMsgs] = useState(cache[slot]?.msgs || null); const [more, setMore] = useState(cache[slot]?.more ?? true);
  const [text, setText] = useState(saved(DRAFT)); const [busy, setBusy] = useState(false); const [away, setAway] = useState(false); const [err, setErr] = useState('');
  const name = bot?.name || home?.manager.name || '麻薯';
  const box = useRef(); const input = useRef(); const loading = useRef(false); const anchor = useRef(null); const top = useRef(); const pending = useRef(null);
  const save = (m, mo = more) => { cache[slot] = { msgs: m, more: mo }; setMsgs(m); setMore(mo); };
  const bottom = () => { const b = box.current; if (b) b.scrollTop = b.scrollHeight; };

  const first = () => get(`/api/bots/${id}/messages`).then((d) => { save(d.messages, d.more); setErr(''); requestAnimationFrame(bottom); }).catch((e) => setErr(e.message));
  useEffect(() => { if (!msgs) first(); else bottom(); }, []);
  const older = async () => {
    if (loading.current || !more || !msgs?.length) return;
    loading.current = true;
    try {
      const d = await get(`/api/bots/${id}/messages?before=${msgs[0].id}`);
      anchor.current = box.current.scrollHeight - box.current.scrollTop;      // 接上更早的内容后，眼前这一行不跳
      save([...d.messages, ...msgs], d.more);
    } catch { /* 下次滚到顶再试 */ } finally { loading.current = false; }
  };
  const olderRef = useRef(older); olderRef.current = older;
  useLayoutEffect(() => { if (anchor.current != null) { box.current.scrollTop = box.current.scrollHeight - anchor.current; anchor.current = null; } }, [msgs]);
  useEffect(() => {
    if (!top.current) return undefined;
    const o = new IntersectionObserver(([e]) => { if (e.isIntersecting && box.current.scrollHeight > box.current.clientHeight + 40) olderRef.current(); }, { root: box.current, rootMargin: '240px 0px 0px' });
    o.observe(top.current); return () => o.disconnect();
  }, [!!msgs, more]);

  const grow = () => { const i = input.current; if (i) { i.style.height = 'auto'; i.style.height = `${Math.min(i.scrollHeight, 168)}px`; } };
  useLayoutEffect(grow, [text]);
  useEffect(() => { if (autofocus) input.current?.focus({ preventScroll: true }); }, [autofocus]);
  useEffect(() => { if (context?.draft) { setText(context.draft); keep(DRAFT, context.draft); set({ context: { ...context, draft: '' } }); requestAnimationFrame(() => input.current?.focus({ preventScroll: true })); } }, [context?.draft]);

  async function send() {
    const body = text.trim(); if (!body || busy) return;
    const about = context && { id: context.id, num: context.num, title: context.title };
    const key = pending.current?.body === body ? pending.current.key : newKey(); pending.current = { body, key };
    const mine = { id: `tmp-${key}`, who: 'me', text: body, at: new Date().toISOString(), item: about };
    const before = msgs || []; setBusy(true); setErr(''); save([...before, mine]); setText(''); keep(DRAFT, ''); requestAnimationFrame(bottom);
    try {
      const r = await post(`/api/bots/${id}/messages`, { text: body, key, item_id: about?.id });
      await new Promise((ok) => setTimeout(ok, 500));
      save([...before, r.message, r.reply]); pending.current = null; set({ context: null }); if (r.task) loadHome(); requestAnimationFrame(bottom);
    } catch { save(before); setText(body); keep(DRAFT, body); setErr('没发出去，内容还在输入框里。再发一次就行。'); }
    finally { setBusy(false); }
  }
  const onKey = (e) => { if (e.key === 'Enter' && !e.shiftKey && !e.isComposing && e.keyCode !== 229) { e.preventDefault(); send(); } };
  return html`<section class="chat" aria-label=${`跟${name}的对话`}>
    <header class="chat-head">${back && html`<a class="icon-btn chat-back" href=${back} aria-label="返回">${Icon.back(22)}</a>`}
      <${Mochi} name=${bot?.name} size=${30} thinking=${busy}/><div><b>${name}</b><span>${busy ? '在想…' : sub || '有事跟我说，其余我来安排'}</span></div>
      ${extra}${onClose && html`<button type="button" class="icon-btn" onClick=${onClose} aria-label="收起对话" title="收起（⌘\\）">${Icon.close(18)}</button>`}</header>
    <div class="chat-log" ref=${box} tabindex="0" role="log" aria-label="聊天记录" onScroll=${(e) => { const b = e.target; const a = b.scrollHeight - b.scrollTop - b.clientHeight > 260; if (a !== away) setAway(a); }}>
      <div class="chat-top" ref=${top}>${msgs && (more ? '正在取更早的…' : '已经是最早的一条')}</div>
      <${Messages} list=${msgs || []} names=${bot && { lead: '麻薯' }}/>
    </div>
    ${away && html`<button type="button" class="chat-down" onClick=${bottom} aria-label="回到最新">${Icon.down(18)}</button>`}
    <div class="composer">
      ${err && html`<p class="ask-err" role="alert">${err}${!msgs && html` <button type="button" class="linkish" onClick=${first}>再试一次</button>`}</p>`}
      ${context && html`<p class="ctx"><span>关于 #${context.num} ${context.title}</span><button type="button" onClick=${() => set({ context: null })} aria-label="不带这件 Task">${Icon.close(14)}</button></p>`}
      <div class="composer-box"><textarea ref=${input} id="say" rows="1" value=${text} onInput=${(e) => { setText(e.target.value); keep(DRAFT, e.target.value); }} onKeyDown=${onKey} placeholder=${`跟${name}说…`} aria-label=${`跟${name}说`}></textarea>
        <button type="button" class="send" onClick=${send} disabled=${!text.trim() || busy} aria-label="发送">${Icon.send(20)}</button></div>
    </div>
  </section>`;
}
