// Markdown 阅读：不放行原始 HTML；链接只认 http(s)、站内和邮件；#1207 这样的编号变成能点开的 Task
import './vendor/markdown-it.min.js';
import { html } from './vendor/preact-htm.js';

const md = globalThis.markdownit({ html: false, linkify: false, breaks: true, typographer: false });
md.validateLink = (url) => /^(https?:|mailto:|#|\/(?!\/)|\.\/)/i.test(url.trim());
const link = md.renderer.rules.link_open || ((t, i, o, e, s) => s.renderToken(t, i, o));
md.renderer.rules.link_open = (tokens, i, o, e, s) => {
  if (/^https?:/i.test(tokens[i].attrGet('href') || '')) { tokens[i].attrSet('target', '_blank'); tokens[i].attrSet('rel', 'noopener noreferrer'); }
  return link(tokens, i, o, e, s);
};
md.renderer.rules.table_open = () => '<div class="table-wrap"><table>';
md.renderer.rules.table_close = () => '</table></div>';
md.inline.ruler.push('item_ref', (state, silent) => {
  const m = /^#(\d{1,7})(?![\w-])/.exec(state.src.slice(state.pos));
  if (!m || /[\w/]/.test(state.src[state.pos - 1] || '')) return false;
  if (!silent) {
    const open = state.push('link_open', 'a', 1); open.attrs = [['href', `#/tasks/${m[1]}`], ['class', 'ref']];
    state.push('text', '', 0).content = `#${m[1]}`;
    state.push('link_close', 'a', -1);
  }
  state.pos += m[0].length;
  return true;
});

export const Markdown = ({ text: src, class: cls = '' }) => html`<div class=${`md ${cls}`} dangerouslySetInnerHTML=${{ __html: md.render(String(src || '')) }}></div>`;
