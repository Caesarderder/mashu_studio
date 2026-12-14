// 只在 CSP sandbox 和 iframe sandbox 双重约束下运行。内层 srcdoc 继承本页的 CSP。
function sandboxDocument() {
  return '<!doctype html><meta charset="utf-8"><script>' + sandboxDocument.toString() +
    '\n' + runSandbox.toString() + '\nrunSandbox()<\/script>';
}

function runSandbox() {
  // 以下连同完整的适配逻辑全部运行在 opaque origin，不能接触凭证或网关 DOM。
  if (self.origin !== 'null' || parent === self) return;
  window.addEventListener('message', async function init(e) {
    if (e.source !== parent || !e.ports[0]) return;
    window.removeEventListener('message', init);
    const port = e.ports[0], pending = new Map(), nativeFetch = window.fetch.bind(window);
    let serial = 0;
    const local = 'https://127.0.0.1';
    const page = window.__previewURL = new URL(e.data.entry, local);
    const resolve = (path, base = page) => new URL(path, base);
    history.replaceState = history.pushState = (_, __, href) => {
      if (href != null && resolve(href).origin === local) page.href = resolve(href).href;
    };
    Object.defineProperty(document, 'baseURI', {get: () => page.href});
    function request(path, method, range) {
      return new Promise(resolve => {
        const id = ++serial;
        pending.set(id, resolve);
        port.postMessage({id, path, method, range});
      });
    }
    port.onmessage = ({data}) => {
      const cb = pending.get(data.id);
      if (cb) { pending.delete(data.id); cb(data); }
    };
    window.fetch = async (input, init = {}) => {
      const u = resolve(input instanceof Request ? input.url : input);
      if (/^(blob|data):$/.test(u.protocol)) return nativeFetch(input, init);
      const method = init.method || input.method || 'GET';
      if (u.origin !== local || !['GET','HEAD'].includes(method)) throw TypeError('试玩仅支持本机资源');
      const range = new Headers(init.headers || input.headers).get('range') || '';
      const r = await request(u.pathname + u.search, method, range);
      const headers = new Headers();
      if (r.type) headers.set('Content-Type', r.type);
      if (r.range) headers.set('Content-Range', r.range);
      const res = new Response([204,205,304].includes(r.status) || method === 'HEAD' ? null : r.bytes,
        {headers, status:r.status});
      Object.defineProperty(res, 'url', {value:u.href});
      return res;
    };
    async function text(url) {
      const r = await fetch(url);
      if (!r.ok) throw Error('资源加载失败 (' + r.status + ') ' + url);
      return r.text();
    }
    const cache = new Map();
    function objectURL(path, base) {
      if (/^(blob:|data:|#|$)/.test(path)) return Promise.resolve(path);
      const url = resolve(path, base).href;
      if (!cache.has(url)) cache.set(url, fetch(url).then(r => r.blob()).then(URL.createObjectURL));
      return cache.get(url);
    }
    // 只传字符串键值对。同一标签内重新打开同一登记可以继续，不暴露主站存储。
    const saved = new Map();
    try {
      for (const [k, v] of JSON.parse(e.data.save)) {
        if (typeof k === 'string' && typeof v === 'string') saved.set(k, v);
      }
    } catch (_) {}
    function sync() { port.postMessage({save:JSON.stringify([...saved])}); }
    for (const k of ['localStorage','sessionStorage']) {
      const map = k === 'localStorage' ? saved : new Map();
      const changed = () => { if (map === saved) sync(); };
      Object.defineProperty(window, k, {value:{
        get length(){ return map.size; }, key:i => [...map.keys()][i] ?? null,
        getItem:k => map.get(String(k)) ?? null,
        setItem(k,v) { map.set(String(k), String(v)); changed(); },
        removeItem(k) { map.delete(String(k)); changed(); },
        clear() { map.clear(); changed(); }
      }});
    }
    const loading = new WeakMap();
    for (const proto of [HTMLImageElement.prototype, HTMLMediaElement.prototype, HTMLSourceElement.prototype]) {
      const desc = Object.getOwnPropertyDescriptor(proto, 'src');
      const latest = new WeakMap();
      Object.defineProperty(proto, 'src', {...desc, set(value) {
        latest.set(this, value);
        if (/^(blob:|data:|$)/.test(value)) return desc.set.call(this, value);
        loading.set(this, objectURL(value).then(url => { if (latest.get(this) === value) desc.set.call(this, url); })
          .catch(() => this.dispatchEvent(new Event('error'))));
      }});
    }
    const Audio = window.Audio;
    window.Audio = function(src) { const audio = new Audio(); if (src) audio.src = src; return audio; };
    window.Audio.prototype = Audio.prototype;
    const play = HTMLMediaElement.prototype.play;
    HTMLMediaElement.prototype.play = async function() {
      await loading.get(this);
      return play.call(this);
    };
    const Font = window.FontFace, add = document.fonts.add.bind(document.fonts), faces = new WeakMap();
    window.FontFace = function(name, source, options) {
      if (typeof source !== 'string' || !source.startsWith('url(')) return new Font(name, source, options);
      const face = {async load() {
        const actual = await new Font(name, await css(source, page), options).load();
        faces.set(face, actual);
        return actual;
      }};
      return face;
    };
    window.FontFace.prototype = Font.prototype;
    document.fonts.add = face => add(faces.get(face) || face);
    // Builda 内层同样只能拿到当前试玩的只读通道。
    function child(frame, src) {
      const url = resolve(src);
      if (url.origin !== local) return;
      const pair = new MessageChannel();
      pair.port1.onmessage = async ({data}) => {
        if (typeof data.save === 'string') {
          try {
            const rows = new Map(JSON.parse(data.save));
            saved.clear();
            for (const [k,v] of rows) saved.set(k,v);
            sync();
          } catch (_) {}
          return;
        }
        const result = await request(data.path, data.method, data.range);
        pair.port1.postMessage({...result, id:data.id}, result.bytes ? [result.bytes] : []);
      };
      frame.sandbox = 'allow-scripts';
      frame.onload = () => {
        frame.onload = null;
        frame.contentWindow.postMessage({entry:url.pathname + url.search, save:JSON.stringify([...saved])}, '*', [pair.port2]);
      };
      frame.srcdoc = sandboxDocument();
    }
    Object.defineProperty(HTMLIFrameElement.prototype, 'src', {set(value) { child(this, value); }});
    async function css(code, base) {
      const matches = [...code.matchAll(/url\(\s*['"]?([^'")]+)['"]?\s*\)/gi)];
      const urls = await Promise.all(matches.map(m => objectURL(m[1], base)));
      let i = 0;
      return code.replace(/url\(\s*['"]?([^'")]+)['"]?\s*\)/gi, () => 'url("' + urls[i++] + '")');
    }
    // srcdoc 无法设置 location.search，构建产物的相对地址按原始入口解析。
    function adapt(code) {
      // Pixi 的独立图像解码 worker 没有资源通道。使用它自带的主线程解码分支。
      return code.replace(/\bpreferWorkers:\s*(?:!0|true)\b/g, 'preferWorkers:false')
        .replace(/\b(?:(?:window|globalThis)\.)?location\.(search|href|hash|pathname)\b/g,
          'globalThis.__previewURL.$1');
    }
    // 预取静态和字面量动态依赖。import map 允许构建后的模块之间存在循环引用。
    const imports = Object.create(null);
    // 依赖已在下方收集完，避免 Vite 再向虚拟地址预加载。
    const appendLink = document.head.appendChild.bind(document.head);
    document.head.appendChild = node => node.rel === 'modulepreload' ? node : appendLink(node);
    async function module(url, source) {
      if (url in imports) return;
      imports[url] = '';
      const deps = [];
      const code = adapt(source ?? await text(url)).replace(/\bimport\.meta\.url\b/g, JSON.stringify(url))
        .replace(/(\b(?:from|import)\s*(?:\(\s*)?)(["'])(\.{0,2}\/[^"']+)\2/g,
          (_, prefix, quote, path) => {
            const dep = resolve(path, url).href;
            deps.push(dep);
            return prefix + JSON.stringify(dep);
          });
      imports[url] = URL.createObjectURL(new Blob([code], {type:'text/javascript'}));
      await Promise.all(deps.map(dep => module(dep)));
    }
    try {
      const doc = new DOMParser().parseFromString(await text(page), 'text/html');
      const scripts = [...doc.querySelectorAll('script')], modules = [];
      await Promise.all([...doc.querySelectorAll('link[rel=stylesheet],style')].map(async el => {
        const url = el.tagName === 'LINK' ? resolve(el.getAttribute('href')) : null;
        const style = doc.createElement('style');
        style.textContent = await css(url ? await text(url) : el.textContent, url || page);
        el.replaceWith(style);
      }));
      doc.querySelectorAll('link,base,meta[http-equiv]').forEach(el => el.remove());
      for (const el of scripts) el.remove();
      for (const el of doc.querySelectorAll('[src]')) {
        el.setAttribute('data-local-src', el.getAttribute('src'));
        el.removeAttribute('src');
      }
      document.head.append(...Array.from(doc.head.childNodes));
      document.body.replaceWith(doc.body);
      for (const el of document.querySelectorAll('[data-local-src]')) el.src = el.dataset.localSrc;
      for (const el of scripts) {
        const url = el.hasAttribute('src') ? resolve(el.getAttribute('src')).href : null;
        if (el.type === 'module') {
          const key = url || page.href + '#inline-' + modules.length;
          modules.push(key);
          await module(key, url ? undefined : el.textContent);
        } else if (!el.type || /javascript/.test(el.type)) {
          const script = document.createElement('script');
          script.textContent = adapt(url ? await text(url) : el.textContent);
          document.body.append(script);
        }
      }
      if (modules.length) {
        const map = document.createElement('script');
        map.type = 'importmap'; map.textContent = JSON.stringify({imports});
        document.head.append(map);
        for (const url of modules) await import(url);
      }
      document.dispatchEvent(new Event('DOMContentLoaded'));
      window.dispatchEvent(new Event('load'));
      port.postMessage({ready:true});
    } catch (err) {
      console.error(err);
      document.body.textContent = '试玩加载失败，请确认服务已启动并使用已构建的网页。';
      port.postMessage({ready:false});
    }
  });
}
runSandbox();
