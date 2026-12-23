// 一件 Task：先结论和要你做什么，再成品，然后是步骤和谁在推进，过程折叠在最后
import { html, useEffect, useRef, useState } from './vendor/preact-htm.js';
import { get, act } from './api.js';
import { peek, useStore, loadHome, toast, useViewport } from './store.js';
import { Ask, Stamped, talkAbout, askKind } from './ask.js';
import { Block } from './blocks.js';
import { Icon, Mochi, Owner, STATUS, Seal, StatusDot, Track, ago, clock, dayLabel, lead } from './ui.js';

export function Task({ id }) {
  const { home } = useStore(); const { mobile } = useViewport();
  const [it, setIt] = useState(null); const [err, setErr] = useState(null); const [result, setResult] = useState(null);
  const [askSeen, setAskSeen] = useState(true); const askBox = useRef(); const busy = useRef(false);
  const load = () => get(`/api/items/${id}`).then((d) => { setIt(d); setErr(null); }).catch(setErr);
  useEffect(() => { setIt(null); setResult(null); setErr(null); load(); if (!home) loadHome(); }, [id]);
  useEffect(() => {      // 往下翻看成品时，按钮跟到底部，不用再滚回去
    if (!askBox.current) return undefined;
    const o = new IntersectionObserver(([e]) => setAskSeen(e.isIntersecting), { threshold: 0.35 });
    o.observe(askBox.current); return () => o.disconnect();
  }, [it?.id, !!it?.ask, !!result]);
  if (err) return html`<div class="page doc"><div class="calm"><p><b>${err.status === 404 ? '没有这件 Task' : '没取到这件 Task'}</b><span>${err.status === 404 ? `编号 #${id} 不存在，可能已经合并到别的 Task。` : err.message}</span></p><a class="btn" href="#/">回到列表</a></div></div>`;
  if (!it) return html`<div class="page doc" aria-busy="true"></div>`;
  const onDone = (fresh, res) => { if (res) setResult(res); load(); loadHome(); };
  const shelve = async () => {
    if (busy.current) return; busy.current = true; const back = it.status === 'planned';
    try { await act(it, 'set_status', { status: back ? 'working' : 'planned' }); toast(back ? '拿回列表了' : '先放着，收到列表底部了'); await load(); loadHome(); }
    catch (e) { toast(e.status === 409 ? '刚更新过，再点一次' : '没成功，再点一次'); if (e.status === 409) load(); }
    finally { busy.current = false; }
  };
  const process = it.events.length;
  const toAsk = () => askBox.current?.scrollIntoView({ behavior: matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth', block: 'center' });
  const from = peek().from || '#/';
  return html`<article class="page doc">
    <nav class="crumb" aria-label="位置"><a class="crumb-back" href=${from} aria-label="返回">${Icon.back(20)}</a><a href=${from}>${from === '#/' ? 'Task' : '全部记录'}</a>
      ${['working', 'waiting', 'planned'].includes(it.status) && html`<button type="button" class="btn btn-quiet shelve" onClick=${shelve}>${it.status === 'planned' ? '拿回列表' : '先放着'}</button>`}</nav>
    <header class="doc-head"><h1 data-lead=${lead(it.title)}>${it.title}</h1>
      <p class="doc-meta"><${Seal} item=${it} size="seal-s"/><span>${it.type_label} #${it.num}</span><span><${StatusDot} status=${it.status}/> ${STATUS[it.status]}</span><a href=${it.workspace ? `#/bots/${it.bot.id}` : '#/'}><${Owner} item=${it}/></a><span>${ago(it.updated_at)}</span></p></header>
    <p class="doc-now">${it.headline}</p>
    ${it.progress && !it.progress.steps && html`<${Track} item=${it}/>`}
    ${result ? html`<div class="callout"><${Stamped} result=${result}><p>麻薯去办了，有结果会更新在这里。</p></${Stamped}></div>`
      : it.ask && html`<div class="callout" ref=${askBox}><${Ask} key=${it.version} item=${it} onDone=${onDone} big/></div>`}
    ${it.blocks.map((b, i) => html`<${Block} key=${i} block=${b} item=${it} onDone=${onDone}/>`)}
    ${it.done_means && html`<section class="block"><h2>怎样算做完</h2><p class="plain">${it.done_means}</p></section>`}
    <section class="block"><h2>步骤和谁在推进</h2>
      <a class="lead" href=${it.workspace ? `#/bots/${it.bot.id}` : '#/chat'}><${Mochi} name=${it.workspace && it.bot.name} size=${26}/><span><b>${it.bot.name}</b>负责${it.workers_running > 0 ? `，${it.workers_running} 个 worker 在做` : ''}</span><span class="lead-go">打开对话</span></a>
      ${it.steps.length > 0 && html`<ol class="steps">${it.steps.map((st) => html`<li data-s=${st.state} data-me=${st.state === 'now' && it.status === 'needs_you'}><span class="step-dot" role="img" aria-label=${{ done: '做完了', now: '正在这一步', todo: '还没开始' }[st.state]}></span><span class="step-t">${st.title}</span>${st.workers?.length > 0 && html`<span class="step-who">${st.workers.map((w) => html`<a href=${`#/workers/${w.id}`} aria-label=${`看 ${w.name} 的对话`}>${w.name !== st.title && html`<b>${w.name}</b>`}<span>${w.note}</span></a>`)}</span>`}</li>`)}</ol>`}
    </section>
    ${process > 0 && html`<details class="process"><summary><span class="twist">${Icon.next(14)}</span>过程<span class="process-n">最近 ${process} 条</span></summary>
      <ol class="events">${it.events.map((e) => html`<li><time>${dayLabel(e.at)} ${clock(e.at)}</time><b>${e.who}</b><span>${e.text}</span></li>`)}</ol>
    </details>`}
    ${it.ask && !result && !askSeen ? html`<div class="follow">${askKind(it) === 'accept' ? html`<${Ask} key=${it.version} item=${it} onDone=${onDone}/>` : html`<span>${it.ask.question}</span><button type="button" class="btn btn-seal" onClick=${toAsk}>去选</button>`}</div>`
      : mobile && html`<div class="follow is-talk"><button type="button" class="talk" onClick=${() => talkAbout(it)}><${Mochi} size=${24}/>就这件 Task 跟麻薯说…</button></div>`}
  </article>`;
}
