'use strict';
/* Shared helpers for the student page and the admin page. */

async function api(path, { method = 'GET', body, form } = {}) {
  const opts = { method, headers: {}, credentials: 'same-origin' };
  if (form) {
    opts.body = form;
  } else if (body !== undefined) {
    opts.headers['Content-Type'] = 'application/json';
    opts.body = JSON.stringify(body);
  }
  const resp = await fetch(path, opts);
  const text = await resp.text();
  let data = null;
  if (text) {
    try { data = JSON.parse(text); } catch { data = text; }
  }
  if (!resp.ok) {
    const err = new Error(errorMessage(data, resp.status));
    err.status = resp.status;
    err.data = data;
    throw err;
  }
  return data;
}

function errorMessage(data, status) {
  if (data && typeof data === 'object') {
    if (typeof data.detail === 'string') return data.detail;
    if (Array.isArray(data.detail)) return 'Some input is invalid. Please check and try again.';
  }
  if (status === 413) return 'The file is too large.';
  if (status >= 500) return `Server error (${status}). Please try again later.`;
  return `Request failed (${status}).`;
}

function $(selector, root = document) { return root.querySelector(selector); }

/** el('div', {class: 'x', onclick: fn}, 'text', childNode) — strings become text nodes (never HTML). */
function el(tag, attrs = {}, ...children) {
  const node = document.createElement(tag);
  for (const [key, value] of Object.entries(attrs || {})) {
    if (value === undefined || value === null || value === false) continue;
    if (key === 'class') node.className = value;
    else if (key === 'dataset') Object.assign(node.dataset, value);
    else if (key.startsWith('on') && typeof value === 'function') node.addEventListener(key.slice(2), value);
    else if (value === true) node.setAttribute(key, '');
    else node.setAttribute(key, String(value));
  }
  for (const child of children.flat()) {
    if (child === undefined || child === null || child === false) continue;
    node.append(child instanceof Node ? child : document.createTextNode(String(child)));
  }
  return node;
}

function escapeHtml(text) {
  return String(text).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
}

let toastTimer = null;
function toast(message, isError = false) {
  let box = $('#toast');
  if (!box) {
    box = el('div', { id: 'toast', class: 'toast hidden' });
    document.body.append(box);
  }
  box.textContent = message;
  box.className = 'toast' + (isError ? ' error' : '');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => box.classList.add('hidden'), isError ? 5000 : 2500);
}

/** SQLite stores UTC as "YYYY-MM-DD HH:MM:SS". */
function parseUtc(text) {
  if (!text) return null;
  return new Date(String(text).replace(' ', 'T') + 'Z');
}

function formatTime(text) {
  const d = typeof text === 'number' ? new Date(text * 1000) : parseUtc(text);
  if (!d || isNaN(d)) return '';
  return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}

function money(value, digits = 2) {
  const v = Number(value) || 0;
  if (v > 0 && v < 0.01 && digits === 2) return '<$0.01';
  return '$' + v.toFixed(digits);
}

function formatSize(bytes) {
  if (bytes < 1024) return bytes + ' B';
  if (bytes < 1024 * 1024) return (bytes / 1024).toFixed(0) + ' KB';
  return (bytes / 1024 / 1024).toFixed(1) + ' MB';
}

/* ---------------------------------------------------------- Markdown + math (sanitized) */

if (window.DOMPurify) {
  DOMPurify.addHook('afterSanitizeAttributes', (node) => {
    if (node.tagName === 'A') {
      node.setAttribute('target', '_blank');
      node.setAttribute('rel', 'noopener noreferrer');
    }
  });
}

function katexHtml(tex, display) {
  try {
    return katex.renderToString(tex, { displayMode: display, throwOnError: false });
  } catch {
    return escapeHtml(tex);
  }
}

function protectMath(text, keep) {
  return text
    .replace(/\$\$([\s\S]+?)\$\$/g, (_, tex) => keep(katexHtml(tex, true)))
    .replace(/\\\[([\s\S]+?)\\\]/g, (_, tex) => keep(katexHtml(tex, true)))
    .replace(/\\\(([\s\S]+?)\\\)/g, (_, tex) => keep(katexHtml(tex, false)))
    .replace(/(^|[^\\$])\$(?!\s)([^\n$]+?)(?<!\s)\$(?!\d)/g, (_, pre, tex) => pre + keep(katexHtml(tex, false)));
}

/** Markdown → sanitized HTML; LaTeX rendered with KaTeX, code blocks left alone. */
function renderMarkdown(source) {
  const stash = [];
  const keep = (html) => { stash.push(html); return `MATHPH${stash.length - 1}XEND`; };
  // Odd indexes are code (fenced blocks, possibly unclosed while streaming, and inline code).
  const parts = String(source || '').split(/(```[\s\S]*?(?:```|$)|`[^`\n]*`)/g);
  for (let i = 0; i < parts.length; i += 2) parts[i] = protectMath(parts[i], keep);
  const html = DOMPurify.sanitize(marked.parse(parts.join(''), { gfm: true, breaks: true }));
  return html.replace(/MATHPH(\d+)XEND/g, (_, i) => stash[Number(i)] ?? '');
}

/* "Try it" on a Python code block in an answer puts the code in Python practice: the student page says how (app.js). */
let codeRunner = null;
function setCodeRunner(fn) { codeRunner = fn; }
const PYTHON_BLOCK = /\blanguage-(?:python3?|py|ipython)\b/;

/** Syntax highlighting and copy buttons for code blocks (call once a message is complete). `tryIt`: an AI answer,
    whose Python blocks also get "Try it". */
function enhanceCode(container, { tryIt = false } = {}) {
  container.querySelectorAll('pre > code').forEach((code) => {
    const python = PYTHON_BLOCK.test(code.className);   // as written (```python), before highlighting adds classes
    if (window.hljs && !code.classList.contains('hljs')) {
      try { hljs.highlightElement(code); } catch { /* unknown language */ }
    }
    const pre = code.parentElement;
    if (pre.querySelector('.code-actions')) return;
    const actions = el('div', { class: 'code-actions' });
    if (tryIt && python && codeRunner) {
      actions.append(el('button', {
        class: 'try-btn small', type: 'button', title: 'Put this code in a new cell in Python practice, to run it yourself',
        onclick: (ev) => { ev.stopPropagation(); codeRunner(code.innerText, ev.currentTarget); },
      }, 'Try it'));
    }
    actions.append(el('button', {
      class: 'copy-btn small ghost', type: 'button',
      onclick: async (ev) => {
        ev.stopPropagation();
        try {
          await navigator.clipboard.writeText(code.innerText);
          toast('Copied');
        } catch {
          toast('Copy failed; please select and copy manually', true);
        }
      },
    }, 'Copy'));
    pre.append(actions);
  });
}

const CITE_RE = /\[(\d+(?:\s*[,，、]\s*\d+)*)\]/g;

/** Turn "[2]" / "[1, 3]" in text (outside code and math) into clickable citation marks. */
function linkCitations(container, sources, onClick) {
  const byN = new Map(sources.map((s) => [s.n, s]));
  const valid = new Set(byN.keys());
  const used = new Set();
  const walker = document.createTreeWalker(container, NodeFilter.SHOW_TEXT, {
    acceptNode(node) {
      if (node.parentElement.closest('code, pre, .katex')) return NodeFilter.FILTER_REJECT;
      CITE_RE.lastIndex = 0;
      return CITE_RE.test(node.nodeValue) ? NodeFilter.FILTER_ACCEPT : NodeFilter.FILTER_SKIP;
    },
  });
  const nodes = [];
  while (walker.nextNode()) nodes.push(walker.currentNode);
  for (const node of nodes) {
    const text = node.nodeValue;
    const frag = document.createDocumentFragment();
    let last = 0;
    CITE_RE.lastIndex = 0;
    let m;
    while ((m = CITE_RE.exec(text))) {
      const nums = m[1].split(/\s*[,，、]\s*/).map(Number);
      if (!nums.every((n) => valid.has(n))) continue;
      frag.append(text.slice(last, m.index));
      for (const n of nums) {
        used.add(n);
        const s = byN.get(n);
        const title = s.link?.type === 'slide' ? `${sourceLabel(s)} (click to see the slide)`
          : s.link && linkOpener ? `${sourceLabel(s)} (opens in ${PLACE[s.link.type]})` : sourceLabel(s);
        frag.append(el('sup', { class: 'cite', title, onclick: (ev) => onClick(n, ev) }, `[${n}]`));
      }
      last = m.index + m[0].length;
    }
    frag.append(text.slice(last));
    node.replaceWith(frag);
  }
  return used;
}

/* A source with a place on the site (`link`) opens there when it's clicked: a lecture slide in Lectures, cells of a
   course notebook or of the student's own notebook in Python practice, their homework, its feedback or an exam
   question in Assignments. The student page says how (app.js). Without that (the admin page), a slide opens its
   picture in a new tab and anything else shows its excerpt. */
let linkOpener = null;
function setLinkOpener(fn) { linkOpener = fn; }
const PLACE = { slide: 'Lectures', notebook: 'Python practice', practice: 'Python practice', assignment: 'Assignments' };

/** A short description of a source, e.g. "DL CNN, slide 9" or "Homework 3 — your submission, hw3-1.ipynb, cell 2". */
function sourceLabel(s) {
  const link = s.link || {};
  if (link.type === 'slide') return `${link.title}, slide ${link.page}`;
  if (link.type === 'notebook') return `${link.title}, ${s.location}`;
  return `${s.source}, ${s.location}`;
}

const citeNums = (ns) => ns.map((n) => `[${n}]`).join(' ');

/** The slides an answer cites, one per slide with all the citation numbers that point at it: [{ link, ns }]. */
function citedSlides(sources, used) {
  const out = new Map();
  for (const s of sources) {
    if (!used.has(s.n) || s.link?.type !== 'slide') continue;
    const key = `${s.link.deck}/${s.link.page}`;
    if (!out.has(key)) out.set(key, { link: s.link, ns: [] });
    out.get(key).ns.push(s.n);
  }
  return [...out.values()];
}

/** A cited slide as a card with its picture. Clicking it shows the slide large (see showSlides), so the student can
    look at it and stay in the conversation; from there they can go to it in Lectures. */
function slideCard(slides, i) {
  const { link, ns } = slides[i];
  return el('button', {
    type: 'button', class: 'slide-card', dataset: { ns: ns.join(' ') }, title: `See ${link.title}, slide ${link.page}`,
    onclick: (ev) => showSlides(slides, i, ev.currentTarget),
  },
  el('span', { class: 'slide-card-thumb' }, el('img', { src: slideUrl(link), alt: '', loading: 'lazy', decoding: 'async' })),
  el('span', { class: 'slide-card-text' },
    el('span', { class: 'slide-card-title' }, link.title),
    el('span', { class: 'slide-card-nums' }, citeNums(ns)),
    el('span', { class: 'slide-card-page' }, `Slide ${link.page}`),
    el('span', { class: 'slide-card-open' }, 'View')));
}

const slideUrl = (link) => `/api/slides/${link.deck}/${link.page}.jpg`;

/* ---- a cited slide shown large over the page: its picture, which deck and slide it is, ← → between the answer's
   cited slides, and (on the student page) a button to go to it in Lectures. Esc, ✕ or a click outside closes it. */
let lightbox = null;

function slideViewer() {
  if (lightbox) return lightbox;
  const lb = {
    img: el('img', { class: 'lightbox-img', alt: '' }),
    title: el('span', { class: 'lightbox-title' }),
    nums: el('span', { class: 'lightbox-nums' }),
    count: el('span', { class: 'lightbox-count' }),
    prev: el('button', { type: 'button', class: 'lightbox-nav prev', 'aria-label': 'Previous cited slide', title: 'Previous (←)' }, '‹'),
    next: el('button', { type: 'button', class: 'lightbox-nav next', 'aria-label': 'Next cited slide', title: 'Next (→)' }, '›'),
    close: el('button', { type: 'button', class: 'ghost small lightbox-close', 'aria-label': 'Close', title: 'Close (Esc)' }, '✕'),
    go: el('button', { type: 'button', class: 'primary lightbox-go' }),
    slides: [], index: 0, from: null,
  };
  lb.root = el('div', { class: 'lightbox hidden', role: 'dialog', 'aria-modal': 'true', 'aria-label': 'Slide' },
    el('div', { class: 'lightbox-panel' },
      el('div', { class: 'lightbox-head' }, lb.title, lb.nums, el('span', { class: 'spacer' }), lb.count, lb.close),
      el('div', { class: 'lightbox-stage' }, lb.prev, lb.img, lb.next),
      el('div', { class: 'lightbox-foot' }, el('span', { class: 'muted small' }, 'Esc or a click outside closes this'), lb.go)));
  lb.root.addEventListener('click', (ev) => { if (ev.target === lb.root) hideSlides(); });
  lb.close.addEventListener('click', hideSlides);
  lb.prev.addEventListener('click', () => showSlideAt(lb.index - 1));
  lb.next.addEventListener('click', () => showSlideAt(lb.index + 1));
  lb.go.addEventListener('click', () => {
    const { link } = lb.slides[lb.index];
    const from = lb.from;
    hideSlides();
    linkOpener(link, from);
  });
  lb.keydown = (ev) => {
    if (ev.key === 'Escape') hideSlides();
    else if (ev.key === 'ArrowLeft') showSlideAt(lb.index - 1);
    else if (ev.key === 'ArrowRight') showSlideAt(lb.index + 1);
    else return;
    ev.preventDefault();
    ev.stopImmediatePropagation();               // the page underneath (Lectures turns pages with ← →) mustn't react
  };
  document.body.append(lb.root);
  lightbox = lb;
  return lb;
}

/** Show the cited `slides` ([{ link, ns }]) large over the page, from slides[index]. `from`: what was clicked (focus
    goes back there on closing, and it tells "go to the slide" whether this is in the Lectures page's own chat). */
function showSlides(slides, index, from) {
  const lb = slideViewer();
  lb.slides = slides;
  lb.from = from;
  lb.go.classList.toggle('hidden', !linkOpener);
  lb.go.textContent = from?.closest?.('#lectures-view') ? 'Go to this slide →' : 'Open in Lectures →';
  if (lb.root.classList.contains('hidden')) {
    lb.root.classList.remove('hidden');
    window.addEventListener('keydown', lb.keydown, true);
  }
  showSlideAt(index);
  lb.close.focus();
}

function showSlideAt(i) {
  const lb = lightbox;
  const n = lb.slides.length;
  lb.index = Math.min(Math.max(i, 0), n - 1);
  const { link, ns } = lb.slides[lb.index];
  lb.img.src = slideUrl(link);
  lb.img.alt = `${link.title}, slide ${link.page}`;
  lb.title.textContent = `${link.title} · Slide ${link.page}`;
  lb.nums.textContent = citeNums(ns);
  lb.count.textContent = n > 1 ? `${lb.index + 1} / ${n}` : '';
  lb.prev.classList.toggle('hidden', n < 2);
  lb.next.classList.toggle('hidden', n < 2);
  lb.prev.disabled = lb.index === 0;
  lb.next.disabled = lb.index === n - 1;
}

function hideSlides() {
  const lb = lightbox;
  if (!lb || lb.root.classList.contains('hidden')) return;
  lb.root.classList.add('hidden');
  window.removeEventListener('keydown', lb.keydown, true);
  lb.from?.focus?.();
}

/** How a source is described: an icon, its name ("Computation on Arrays: Broadcasting", "Your submission"), which
    homework it belongs to if any, and where in it ("cells 19–22 (Broadcasting example 1)"). */
function describe(s) {
  const link = s.link || {};
  const icon = link.type === 'assignment' ? (link.feedback ? '💬' : '📝')
    : link.type === 'notebook' || link.type === 'practice' || /\.ipynb$|^Your notebook/i.test(s.source) ? '📓' : '📄';
  if (link.type === 'notebook') return { icon, name: link.title, of: '', where: s.location };
  if (link.type === 'assignment' && s.source.startsWith(`${link.title} — `)) {
    // "Homework 3 — your submission": what it is first (it's what matters in a narrow panel), then which homework
    const what = s.source.slice(link.title.length + 3);
    return { icon, name: what.charAt(0).toUpperCase() + what.slice(1), of: link.title, where: s.location };
  }
  return { icon, name: s.source, of: '', where: s.location };
}

/** The icon, name and "where in it" of a source shown as a row. */
function rowParts(s, ns) {
  const d = describe(s);
  return [
    el('span', { class: 'source-icon', 'aria-hidden': 'true' }, d.icon),
    el('span', { class: 'source-text' }, el('span', { class: 'source-name' }, d.name),
      el('span', { class: 'source-where' }, d.of ? `${d.of} · ${d.where}` : d.where)),
    el('span', { class: 'source-nums' }, citeNums(ns)),
  ];
}

/** A cited source that has a place on the site: a row that opens it there. */
function linkRow(s, ns) {
  const place = PLACE[s.link.type];
  return el('button', {
    type: 'button', class: 'source-row', dataset: { ns: ns.join(' ') }, title: `Open ${sourceLabel(s)} in ${place}`,
    onclick: (ev) => linkOpener(s.link, ev.currentTarget),
  }, ...rowParts(s, ns), el('span', { class: 'source-open' }, el('span', { class: 'source-place' }, place), ' →'));
}

/** Several places in the same source (sections of one notebook, say): its name once, then a chip for each place. */
function linkGroup(items) {
  const first = items[0].s;
  const d = describe(first);
  const place = PLACE[first.link.type];
  return el('div', { class: 'source-group' },
    el('div', { class: 'source-group-head' },
      el('span', { class: 'source-icon', 'aria-hidden': 'true' }, d.icon),
      el('span', { class: 'source-name' }, d.of ? `${d.name} · ${d.of}` : d.name),
      el('span', { class: 'source-open' }, el('span', { class: 'source-place' }, `opens in ${place}`))),
    el('div', { class: 'source-chips' }, items.map(({ s, ns }) => el('button', {
      type: 'button', class: 'source-chip', dataset: { ns: ns.join(' ') }, title: `Open ${sourceLabel(s)} in ${place}`,
      onclick: (ev) => linkOpener(s.link, ev.currentTarget),
    }, el('span', { class: 'source-nums' }, citeNums(ns)), ' ', describe(s).where))));
}

/** A cited source with nowhere to open it (e.g. a course Markdown file): a row that shows its excerpt, formatted. */
function excerptRow(s, ns) {
  const body = el('div', { class: 'source-excerpt md' });
  body.innerHTML = renderMarkdown(s.snippet || '');
  enhanceCode(body);
  return el('details', { class: 'source', dataset: { ns: ns.join(' ') } },
    el('summary', { class: 'source-row' }, ...rowParts(s, ns), el('span', { class: 'source-open source-toggle' })),
    body);
}

/** The "Sources" list under an answer (only sources the answer actually cited). Lecture slides are cards with the
    slide's picture; other sources are rows that open their place on the site, or show their excerpt. A place cited
    through several excerpts (a slide in two pieces, say) is shown once with all its numbers, and several places in
    one source (sections of a notebook) are shown under its name. */
function renderSources(sources, used) {
  const cited = sources.filter((s) => used.has(s.n));
  if (!cited.length) return null;
  const places = new Map();
  for (const s of cited) {
    const opens = !!s.link && (!!linkOpener || s.link.type === 'slide');
    const key = opens ? JSON.stringify(s.link) : `n${s.n}`;
    if (!places.has(key)) places.set(key, { s, ns: [], opens });
    places.get(key).ns.push(s.n);
  }
  const box = el('div', { class: 'sources' }, el('div', { class: 'sources-title' }, 'Sources'));
  const slides = citedSlides(sources, used);
  if (slides.length) box.append(el('div', { class: 'slide-cards' }, slides.map((_, i) => slideCard(slides, i))));
  const bySource = new Map();          // places that open, grouped by the source they're in (in order of citation)
  for (const p of [...places.values()].filter((x) => x.s.link?.type !== 'slide')) {
    const d = describe(p.s);
    const key = p.opens ? `${p.s.link.type}|${p.s.link.path || p.s.link.id || p.s.link.title}|${d.name}` : `n${p.s.n}`;
    if (!bySource.has(key)) bySource.set(key, []);
    bySource.get(key).push(p);
  }
  for (const items of bySource.values()) {
    const p = items[0];
    if (!p.opens) box.append(excerptRow(p.s, p.ns));
    else box.append(items.length > 1 ? linkGroup(items) : linkRow(p.s, p.ns));
  }
  return box;
}

/** Full rendering of a finished assistant answer into `body`. */
function renderAnswer(body, text, sources) {
  body.innerHTML = renderMarkdown(text);
  enhanceCode(body, { tryIt: true });
  const box = body.parentElement;
  box.querySelector('.sources')?.remove();
  const used = linkCitations(body, sources || [], (n, ev) => {
    const link = (sources || []).find((s) => s.n === n)?.link;
    if (link?.type === 'slide') {                   // see the slide first; going to Lectures is a button there
      const slides = citedSlides(sources, used);
      showSlides(slides, slides.findIndex((x) => x.ns.includes(n)), ev.currentTarget);
      return;
    }
    if (link && linkOpener) { linkOpener(link, ev.currentTarget); return; }
    const item = box.querySelector(`.sources [data-ns~="${n}"]`);
    if (!item) return;
    if (item.tagName === 'DETAILS') item.open = true;
    item.classList.add('flash');
    item.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    setTimeout(() => item.classList.remove('flash'), 1200);
  });
  const list = renderSources(sources || [], used);
  if (list) body.after(list);
}

/* ---------------------------------------------------------- chat helpers (student page) */

/** POST /api/chat and stream the answer: onMeta(sources, conversationId), onDelta(text), onDone(doneEvent). */
async function streamChat(payload, { onMeta = () => {}, onDelta = () => {}, onDone = () => {} } = {}) {
  const resp = await fetch('/api/chat', {
    method: 'POST', credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(payload),
  });
  if (!resp.ok) {
    let data = null;
    try { data = await resp.json(); } catch { /* not JSON */ }
    const err = new Error(errorMessage(data, resp.status));
    err.status = resp.status;
    throw err;
  }
  const reader = resp.body.getReader();
  const decoder = new TextDecoder();
  let buffer = '';
  for (;;) {
    const { value, done } = await reader.read();
    if (done) return false;            // stream ended without a "done" event
    buffer += decoder.decode(value, { stream: true });
    let cut;
    while ((cut = buffer.indexOf('\n\n')) >= 0) {
      const block = buffer.slice(0, cut);
      buffer = buffer.slice(cut + 2);
      for (const line of block.split('\n')) {
        if (!line.startsWith('data: ')) continue;
        const ev = JSON.parse(line.slice(6));
        if (ev.type === 'meta') onMeta(ev.sources || [], ev.conversation_id);
        else if (ev.type === 'delta') onDelta(ev.text);
        else if (ev.type === 'done') { onDone(ev); return true; }
      }
    }
  }
}

function addUserMessage(container, text, attached = []) {
  const files = attached.length
    ? el('div', { class: 'msg-files' }, attached.map((a) => el('span', { class: 'chip' }, `${a.kind === 'image' ? '🖼' : '📄'} ${a.name}`)))
    : null;
  const node = el('div', { class: 'msg user' }, el('div', { class: 'bubble' }, text, files));
  container.append(node);
  return node;
}

/* ---------------------------------------------------------- attachments on a question */

const ATTACH_MAX = 4;
const ATTACH_IMAGE_PX = 1400;          // images are scaled down in the browser before they're sent
const ATTACH_FILE_TYPES = '.ipynb,.pdf,.docx,.py,.txt,.md,.csv,.tsv,.json,.r,.sql,.html,.js,.ts,.java,.c,.cpp,.h,.sh,.yaml,.yml,.log,.tex';

function readAsDataUrl(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(new Error(`Couldn't read ${file.name}`));
    reader.readAsDataURL(file);
  });
}

/** An image as base64, scaled down so it's cheap to send (and to have the model read). */
async function imageData(file) {
  const url = await readAsDataUrl(file);
  const img = new Image();
  await new Promise((resolve, reject) => {
    img.onload = resolve;
    img.onerror = () => reject(new Error(`Couldn't read ${file.name}`));
    img.src = url;
  });
  const scale = Math.min(1, ATTACH_IMAGE_PX / Math.max(img.naturalWidth, img.naturalHeight));
  if (scale === 1 && file.size <= 1.5 * 1024 * 1024) return url.split(',')[1];
  const canvas = el('canvas', { width: Math.round(img.naturalWidth * scale), height: Math.round(img.naturalHeight * scale) });
  canvas.getContext('2d').drawImage(img, 0, 0, canvas.width, canvas.height);
  return canvas.toDataURL('image/jpeg', 0.85).split(',')[1];
}

/** The paperclip, the chips under a question box, pasting and dropping. `form` is the <form> around the box. */
function attachmentBox(form, textarea) {
  let items = [];                      // { name, kind, data }
  const strip = el('div', { class: 'attach-strip hidden' });
  const input = el('input', { type: 'file', class: 'hidden', multiple: true, accept: `image/*,${ATTACH_FILE_TYPES}` });
  const button = el('button', {
    type: 'button', class: 'attach-btn', title: 'Attach an image or a file (you can also paste or drop one)',
    'aria-label': 'Attach an image or a file', onclick: () => input.click(),
  }, '📎');

  function render() {
    strip.replaceChildren(...items.map((a, i) => el('span', { class: 'chip' },
      `${a.kind === 'image' ? '🖼' : '📄'} ${a.name}`,
      el('button', { type: 'button', class: 'chip-x', title: 'Remove', 'aria-label': `Remove ${a.name}`, onclick: () => { items.splice(i, 1); render(); } }, '×'))));
    strip.classList.toggle('hidden', !items.length);
  }

  async function add(files) {
    for (const file of files) {
      if (items.length >= ATTACH_MAX) { toast(`You can attach at most ${ATTACH_MAX} files`, true); break; }
      const image = file.type.startsWith('image/');
      if (file.size > (image ? 25 : 10) * 1024 * 1024) { toast(`${file.name} is too large`, true); continue; }
      try {
        const data = image ? await imageData(file) : (await readAsDataUrl(file)).split(',')[1];
        items.push({ name: file.name || (image ? 'image.png' : 'file'), kind: image ? 'image' : 'file', data });
      } catch (err) { toast(err.message, true); }
    }
    render();
  }

  input.addEventListener('change', () => { add([...input.files]); input.value = ''; });
  textarea.addEventListener('paste', (ev) => {
    const files = [...(ev.clipboardData ? ev.clipboardData.files : [])];
    if (files.length) { ev.preventDefault(); add(files); }
  });
  for (const type of ['dragover', 'dragleave', 'drop']) {
    form.addEventListener(type, (ev) => {
      if (![...(ev.dataTransfer ? ev.dataTransfer.types : [])].includes('Files')) return;
      ev.preventDefault();
      form.classList.toggle('dropping', type === 'dragover');
      if (type === 'drop') add([...ev.dataTransfer.files]);
    });
  }
  form.prepend(strip, input);
  return { button, strip, take: () => { const out = items; items = []; render(); return out; }, count: () => items.length };
}

/** Adds an assistant bubble showing a typing indicator; returns the body element to render into. */
function addAssistantMessage(container) {
  const body = el('div', { class: 'md' }, el('div', { class: 'typing' }, el('span'), el('span'), el('span')));
  container.append(el('div', { class: 'msg assistant' }, el('div', { class: 'bubble' }, body)));
  return body;
}

/** `saved`: the answer as stored ({ id, rating, rating_reason, rating_note }), so the student can vote on it. */
function finishAssistant(body, text, sources, status, error, saved = null) {
  if (text) renderAnswer(body, text, sources);
  else body.replaceChildren();
  const bubble = body.parentElement;
  if (status === 'truncated') bubble.append(el('div', { class: 'note muted' }, '(The answer hit the length limit and was cut off.)'));
  if (error) bubble.append(el('div', { class: 'note error' }, error));
  else if (status === 'error' && !text) bubble.append(el('div', { class: 'note error' }, 'This answer failed.'));
  if (saved && saved.id && text && status !== 'error') bubble.append(ratingBar(saved));
}

const RATING_REASONS = [['incorrect', 'Incorrect'], ['no_materials', "Didn't use the course materials"], ['unclear', 'Unclear'], ['other', 'Other']];

/** 👍 / 👎 under an answer: one vote, which the student can change or take back (by clicking it again). A 👎 counts
    at once, and then asks, optionally, what was wrong; course staff see the thumbs-down answers on the admin page.
    Quiz me uses it for its questions, with its own `url` and no list of `reasons`. */
function ratingBar(saved, { url = `/api/messages/${saved.id}/rating`, reasons: reasonList = RATING_REASONS } = {}) {
  let rating = saved.rating || 0;
  const up = el('button', { type: 'button', class: 'rate-btn', title: 'Helpful', 'aria-label': 'Helpful' }, '👍');
  const down = el('button', { type: 'button', class: 'rate-btn', title: 'Wrong or not helpful', 'aria-label': 'Wrong or not helpful' }, '👎');
  const thanks = el('span', { class: 'rating-thanks' });
  const note = el('textarea', { rows: 2, maxlength: 1000, placeholder: 'What was wrong? (optional)' });
  const reasons = reasonList.length ? el('div', { class: 'rating-reasons' }, reasonList.map(([value, label]) => el('label', { class: 'rating-reason' },
    el('input', { type: 'radio', name: `why-${url}`, value, checked: saved.rating_reason === value }), label))) : null;
  note.value = saved.rating_note || '';
  const form = el('div', { class: 'rating-form hidden' }, reasons, note,
    el('div', { class: 'rating-form-actions' },
      el('button', { type: 'button', class: 'small primary', onclick: () => vote(-1, true) }, 'Send'),
      el('button', { type: 'button', class: 'small ghost', onclick: () => form.classList.add('hidden') }, 'Close')));
  const show = () => {
    up.classList.toggle('on', rating === 1);
    down.classList.toggle('on', rating === -1);
    up.setAttribute('aria-pressed', String(rating === 1));
    down.setAttribute('aria-pressed', String(rating === -1));
  };
  async function vote(value, withNote = false) {
    const reason = withNote ? form.querySelector('input[type=radio]:checked')?.value : undefined;
    try {
      const r = await api(url, { method: 'PUT', body: {
        rating: value, reason: reason || null, note: withNote ? note.value : null,
      } });
      rating = r.rating || 0;
      show();
      if (rating === -1 && !withNote) {
        form.classList.remove('hidden');
        thanks.textContent = '';
      } else {
        form.classList.add('hidden');
        thanks.textContent = rating === 1 ? 'Thanks!' : rating === -1 ? 'Thanks, the course staff will take a look.' : '';
      }
    } catch (err) {
      toast(err.message, true);
    }
  }
  up.addEventListener('click', () => vote(rating === 1 ? 0 : 1));
  down.addEventListener('click', () => vote(rating === -1 ? 0 : -1));
  show();
  return el('div', { class: 'rating' }, el('div', { class: 'rating-row' }, up, down, thanks), form);
}

/** Stream one question into `container`; returns { ok, conversationId, quota }. */
async function askInto(container, payload, { scroller = null, onSettled = () => {} } = {}) {
  addUserMessage(container, payload.message, payload.attachments || []);
  const body = addAssistantMessage(container);
  const nearBottom = () => !scroller || scroller.scrollHeight - scroller.scrollTop - scroller.clientHeight < 120;
  const toBottom = () => { if (scroller) scroller.scrollTop = scroller.scrollHeight; };
  toBottom();
  let answer = '';
  let sources = [];
  let conversationId = payload.conversation_id || null;
  let quota = null;
  let pending = false;
  let settled = false;      // the final answer (with clickable citations) is on the page: no more partial redraws
  const finish = (status, error, id = null) => {
    settled = true;
    finishAssistant(body, answer, sources, status, error, id ? { id } : null);
  };
  try {
    const finished = await streamChat(payload, {
      onMeta: (s, id) => { sources = s; conversationId = conversationId || id; },
      onDelta: (text) => {
        answer += text;
        if (pending) return;
        pending = true;
        requestAnimationFrame(() => {
          pending = false;
          if (settled) return;  // the answer finished before this frame: don't overwrite it
          const stick = nearBottom();
          body.innerHTML = renderMarkdown(answer);
          if (stick) toBottom();
        });
      },
      onDone: (ev) => { quota = ev.quota; finish(ev.status, ev.error, ev.message_id); },
    });
    if (!finished) finish('error', 'The connection dropped. Reload the page to see the full answer.');
    return { ok: finished, conversationId, quota };
  } catch (err) {
    finish('error', err.status ? err.message : 'Network error. Please try again.');
    return { ok: false, conversationId, quota, status: err.status };
  } finally {
    if (nearBottom()) toBottom();
    onSettled();
  }
}

/** Drag `handle` to resize something: `onMove(event)` applies the size while dragging, `onDone()` runs when
    the drag ends (to save it), and double-clicking calls `onReset()` then `onDone()`. axis: 'col' | 'row'. */
function dragHandle(handle, axis, onMove, onDone, onReset) {
  handle.addEventListener('pointerdown', (ev) => {
    if (ev.button !== 0) return;
    ev.preventDefault();
    handle.setPointerCapture(ev.pointerId);
    handle.classList.add('dragging');
    document.body.classList.add(`resizing-${axis}`);
    const move = (e) => onMove(e);
    const stop = () => {
      handle.classList.remove('dragging');
      document.body.classList.remove(`resizing-${axis}`);
      handle.removeEventListener('pointermove', move);
      handle.removeEventListener('pointerup', stop);
      handle.removeEventListener('pointercancel', stop);
      onDone();
    };
    handle.addEventListener('pointermove', move);
    handle.addEventListener('pointerup', stop);
    handle.addEventListener('pointercancel', stop);
  });
  handle.addEventListener('dblclick', () => { onReset(); onDone(); });
}

/** Briefly highlight what the page just brought into view, e.g. the cell a citation points at. */
function flashTarget(node) {
  node.classList.remove('flash-target');
  void node.offsetWidth;                           // restart the highlight if it's still running
  node.classList.add('flash-target');
  setTimeout(() => node.classList.remove('flash-target'), 1800);
}

/** Widths of a grid's columns in px ([] if it isn't laid out as a grid at this window size). */
function gridColumns(view) {
  const cols = getComputedStyle(view).gridTemplateColumns;
  if (!cols || cols === 'none') return [];
  return cols.split(' ').map(parseFloat).filter((n) => !Number.isNaN(n));
}

const LIST_MIN = 160;
const LIST_MAX = 480;

/** Let a page's list on the left (conversations, slides, assignments, notebooks) be dragged wider or narrower by
    its right edge, like the AI panels on the right. The page's grid sizes that column with `--list-w`; the width
    is kept in localStorage under `key`, and the middle column always keeps at least `mainMin` px. Returns a
    function that fits the list to the page again: call it when another column changes, like an AI panel opening. */
function resizableList(view, key, mainMin) {
  const handle = el('div', {
    class: 'col-resizer list-resizer', role: 'separator', 'aria-orientation': 'vertical',
    title: 'Drag to make this list wider or narrower (double-click to reset)',
  });
  view.append(handle);
  let wanted = 0;                                  // 0: the width the stylesheet gives it
  try { wanted = Number(localStorage.getItem(key)) || 0; } catch { /* ignore */ }
  const fit = (width) => {
    const others = gridColumns(view).slice(2).reduce((sum, w) => sum + w, 0);   // an AI panel on the right
    const max = Math.max(LIST_MIN, Math.min(LIST_MAX, view.clientWidth - mainMin - others));
    return Math.round(Math.min(Math.max(width, LIST_MIN), max));
  };
  const apply = () => {
    if (!view.clientWidth) return;                 // hidden: the observer below fits it when it's shown
    if (wanted) view.style.setProperty('--list-w', `${fit(wanted)}px`);
    else view.style.removeProperty('--list-w');
  };
  dragHandle(handle, 'col', (e) => {
    wanted = fit(e.clientX - view.getBoundingClientRect().left);
    view.style.setProperty('--list-w', `${wanted}px`);
  }, () => {
    try { if (wanted) localStorage.setItem(key, String(wanted)); else localStorage.removeItem(key); } catch { /* ignore */ }
  }, () => { wanted = 0; apply(); });
  new ResizeObserver(apply).observe(view);         // the window changed size, or the page was shown
  apply();
  return apply;
}

/* ---------------------------------------------------------- notebooks, read-only */

/** One notebook output: kind is text | stderr | error | html | markdown | png | jpeg. */
function outputNode(kind, data) {
  if (kind === 'html') {
    const box = el('div', { class: 'out-html md' });
    box.innerHTML = DOMPurify.sanitize(data);
    return box;
  }
  if (kind === 'markdown') {
    const box = el('div', { class: 'md' });
    box.innerHTML = renderMarkdown(data);
    return box;
  }
  if (kind === 'png' || kind === 'jpeg') {
    return el('img', { class: 'out-img', alt: 'figure', src: `data:image/${kind};base64,${data}` });
  }
  if (kind === 'error') return el('pre', { class: 'out-error' }, data);
  return el('pre', { class: kind === 'stderr' ? 'out-text out-stderr' : 'out-text' }, data);
}

/** A read-only markdown cell. */
function markdownCellNode(c) {
  const md = el('div', { class: 'md nb-md' });
  md.innerHTML = renderMarkdown(c.source);
  return md;
}

/** A read-only code cell: the highlighted code, then its outputs. */
function codeCellNode(c) {
  const block = el('div', { class: 'nb-cell' });
  if (c.source.trim()) {
    const code = el('code', { class: 'language-python' }, c.source);
    if (window.hljs) { try { hljs.highlightElement(code); } catch { /* ignore */ } }
    block.append(el('pre', { class: 'nb-code' }, code));
  } else {
    block.append(el('div', { class: 'nb-empty' }, 'Empty code cell'));
  }
  if ((c.outputs || []).length) {
    const outs = el('div', { class: 'nb-outputs' });
    for (const o of c.outputs) outs.append(outputNode(o.kind, o.data));
    block.append(outs);
  }
  return block;
}

/** Render notebook cells [{type, source, outputs}] without editors. */
function renderCells(container, cells) {
  container.replaceChildren(...(cells || []).map((c) => (c.type === 'markdown' ? markdownCellNode(c) : codeCellNode(c))));
}

/** Timestamps already in local time (e.g. HuskyCT submission times): show as-is, no timezone shift. */
function formatLocal(text) {
  const d = text ? new Date(String(text).replace(' ', 'T')) : null;
  if (!d || isNaN(d)) return '';
  return d.toLocaleString('en-US', { month: 'short', day: 'numeric', hour: 'numeric', minute: '2-digit' });
}
