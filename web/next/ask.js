// 拍板和验收：首页列表和 Task 详情用同一个。一次只问一个决定；防重复提交在 api.act 里
import { html, useEffect, useRef, useState } from './vendor/preact-htm.js';
import { act } from './api.js';
import { set, go, toast } from './store.js';

const short = (s, n = 14) => ([...s].length > n ? `${[...s].slice(0, n).join('')}…` : s);
export const askKind = (item) => item.ask?.kind || (item.ask?.options?.length ? 'choose' : 'accept');
export const askHint = (item) => (askKind(item) === 'accept' ? '验收' : `${item.ask.options.length} 选 1`);

export function talkAbout(item, draft = '') {
  set({ context: { id: item.id, num: item.num, title: item.title, draft } });
  if (innerWidth < 760) go('#/chat'); else dispatchEvent(new CustomEvent('mashu:open', { detail: { focus: true } }));
}

export function Ask({ item, onDone, big = false }) {
  const ask = item.ask; const kind = askKind(item);
  const [pick, setPick] = useState(ask.recommended || ask.options?.[0]?.id || '');
  const [busy, setBusy] = useState(''); const [err, setErr] = useState('');
  const [returning, setReturning] = useState(false); const [why, setWhy] = useState('');
  const box = useRef(); const alive = useRef(true);
  useEffect(() => () => { alive.current = false; }, []);
  useEffect(() => { if (returning) box.current?.focus(); }, [returning]);

  async function send(action, extra, result) {
    if (busy) return;                               // 按钮还没重画时的连点，也只发一次
    setBusy(action); setErr('');
    try {
      const r = await act(item, action, extra);
      onDone?.(r.item, result);
    } catch (e) {
      if (!alive.current) return;
      if (e.status === 409) { onDone?.(e.body.item, null); toast('这件 Task 刚更新过，请再看一眼'); return; }
      setErr(e.status ? e.message : '没发出去，网络断了一下。再点一次就行，不会重复提交。');
    } finally { if (alive.current) setBusy(''); }
  }
  const chosen = ask.options?.find((o) => o.id === pick);
  const name = `ask-${ask.id}${big ? '-big' : ''}`;
  return html`<form class=${`ask${big ? ' ask-big' : ''}`} aria-busy=${!!busy} onSubmit=${(e) => e.preventDefault()}>
    <p class="ask-q">${ask.question}${ask.merged > 1 && html`<span class="ask-merged">${ask.merged} 条合并</span>`}</p>
    ${kind === 'choose' ? html`
      <fieldset class="opts" disabled=${!!busy}><legend class="sr">${ask.question}</legend>
        ${ask.options.map((o) => html`<label class="opt" data-on=${o.id === pick}>
          <input type="radio" name=${name} value=${o.id} checked=${o.id === pick} onChange=${() => setPick(o.id)}/>
          <span class="opt-label">${o.label}</span>${o.id === ask.recommended && html`<span class="opt-rec">推荐</span>`}<span class="opt-note">${o.note}</span></label>`)}
      </fieldset>
      ${ask.why && html`<p class="ask-why">${ask.why}</p>`}
      <div class="acts">
        <button type="button" class="btn btn-seal" disabled=${!!busy || !chosen} onClick=${() => send('answer', { option: pick }, { mark: '准', text: `已定：${chosen.label}`, short: chosen.label })}>${busy ? '正在提交…' : `就定「${short(chosen?.label || '')}」`}</button>
        <button type="button" class="btn btn-quiet" disabled=${!!busy} onClick=${() => talkAbout(item)}>先聊聊</button>
      </div>`
    : returning ? html`
      <label class="why"><span>哪里要改？</span><textarea ref=${box} rows="2" value=${why} onInput=${(e) => setWhy(e.target.value)} placeholder="例如：第 3 幕人物太靠边" disabled=${!!busy}></textarea></label>
      <div class="acts">
        <button type="button" class="btn btn-seal" disabled=${!!busy || !why.trim()} onClick=${() => send('return', { text: why.trim() }, { mark: '退', text: '已退回，会按你说的改', short: '退回修改' })}>${busy ? '正在提交…' : '退回修改'}</button>
        <button type="button" class="btn btn-quiet" disabled=${!!busy} onClick=${() => setReturning(false)}>取消</button>
      </div>`
    : html`<div class="acts">
        <button type="button" class="btn btn-seal" disabled=${!!busy} onClick=${() => send('accept', {}, { mark: '收', text: '验收通过', short: '验收通过' })}>${busy ? '正在提交…' : '验收通过'}</button>
        <button type="button" class="btn" disabled=${!!busy} onClick=${() => setReturning(true)}>退回修改</button>
      </div>`}
    ${err && html`<p class="ask-err" role="alert">${err}</p>`}
  </form>`;
}

// 盖章：做完的反馈
export function Stamped({ result, children }) {
  return html`<div class="stamped" role="status"><span class="stamp" aria-hidden="true">${result.mark}</span><div><b>${result.text}</b>${children}</div></div>`;
}
