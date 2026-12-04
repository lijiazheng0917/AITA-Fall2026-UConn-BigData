'use strict';
/* "Lectures": go through the lecture slides page by page, with AI notes and questions about the current slide. */

const Lectures = (() => {
  let decks = [];
  let current = null;           // the open deck
  let page = 1;
  let notes = {};               // page number (string) -> markdown
  let questions = {};           // page number (string) -> an example question about that slide
  let conversationId = null;    // one conversation per slide: turning the page (or "New chat") starts a new one
  let chatEpoch = 0;            // bumped whenever the chat is cleared, so a late answer can't revive the old chat
  let busy = false;
  let storageKey = 'aita-lectures';
  let onQuota = () => {};
  let saved = {};

  function save() {
    try { localStorage.setItem(storageKey, JSON.stringify(saved)); } catch { /* storage full */ }
  }

  function imageUrl(n) {
    return `/api/slides/${current.hash}/${n}.jpg`;
  }

  // ---------------------------------------------------------------- deck list

  function renderList() {
    const list = $('#deck-list');
    list.replaceChildren();
    if (!decks.length) {
      list.append(el('div', { class: 'muted small', style: 'padding:8px' }, 'No lecture slides yet.'));
      return;
    }
    let folder = null;
    for (const d of decks) {
      if (d.folder !== folder) {
        folder = d.folder;
        if (folder) list.append(el('div', { class: 'deck-group' }, folder.replace(/[-_]+/g, ' ')));
      }
      list.append(el('button', {
        type: 'button', class: 'deck-item' + (current && current.hash === d.hash ? ' active' : ''),
        onclick: () => openDeck(d),
      }, d.title, el('span', { class: 'meta' }, `${d.pages} slide${d.pages === 1 ? '' : 's'}`)));
    }
  }

  // ---------------------------------------------------------------- viewing

  async function openDeck(deck, pageNum) {
    current = deck;
    renderList();
    $('#deck-title').textContent = deck.title;
    notes = {};
    questions = {};
    show(pageNum || saved[deck.hash] || 1);
    try {
      const data = await api(`/api/slides/${deck.hash}/notes`);
      notes = data.pages || {};
      questions = data.questions || {};
    } catch { notes = {}; questions = {}; }
    renderNotes();
    saved.last = deck.hash;
    save();
  }

  function renderNotes() {
    const example = questions[String(page)];
    $('#slide-chat-input').placeholder = example ? `e.g. ${example}` : '';
    const box = $('#slide-notes');
    const text = notes[String(page)];
    if (text) {
      box.innerHTML = renderMarkdown(text);
      enhanceCode(box);
    } else {
      box.replaceChildren(el('div', { class: 'muted small' },
        'No AI notes for this slide yet. You can still ask about it below.'));
    }
  }

  function show(n) {
    if (!current) return;
    const next = Math.min(Math.max(1, n), current.pages);
    const shown = $('#slide-img').dataset.shown;
    if (shown !== `${current.hash}/${next}`) resetChat();          // a different slide: a fresh chat
    $('#slide-img').dataset.shown = `${current.hash}/${next}`;
    page = next;
    const img = $('#slide-img');
    img.classList.add('loading');
    img.onload = () => img.classList.remove('loading');
    img.src = imageUrl(page);
    img.alt = `${current.title}, slide ${page}`;
    $('#slide-pos').textContent = `${page} / ${current.pages}`;
    $('#slide-prev').disabled = page <= 1;
    $('#slide-next').disabled = page >= current.pages;
    renderNotes();
    $('#slide-notes').scrollTop = 0;
    for (const m of [page + 1, page - 1]) {          // preload neighbours for snappy paging
      if (m >= 1 && m <= current.pages) new Image().src = imageUrl(m);
    }
    saved[current.hash] = page;
    save();
  }

  // ---------------------------------------------------------------- questions about the slide

  /** Empty the chat and start a new conversation (the old one stays under "Ask"). */
  function resetChat() {
    chatEpoch += 1;
    conversationId = null;
    const box = $('#slide-chat');
    box.replaceChildren(el('div', { class: 'muted small chat-intro' },
      'Ask anything about this slide. Each slide starts a new chat; your earlier chats are saved under "Ask".'));
    if (busy) {   // an answer for the previous chat is still being written; it finishes in the background
      box.append(el('div', { class: 'muted small chat-wait' },
        'Your previous answer is still being written (it will be saved under "Ask"). You can ask here in a moment.'));
    }
  }

  async function ask(text) {
    if (busy || !current || !text.trim()) return;
    const epoch = chatEpoch;
    busy = true;
    $('#slide-ask-btn').disabled = true;
    const box = $('#slide-chat');
    const first = !!box.querySelector('.chat-intro');
    if (first) box.replaceChildren(el('div', { class: 'slide-tag' }, `About slide ${page}`));
    const result = await askInto(box, {
      message: text, conversation_id: conversationId, focus: { source: current.path, page },
    }, {
      scroller: box,
      onSettled: () => {
        busy = false;
        $('#slide-ask-btn').disabled = false;
        box.querySelector('.chat-wait')?.remove();
      },
    });
    onQuota(result.quota);
    if (epoch === chatEpoch && result.conversationId) conversationId = result.conversationId;
  }

  // ---------------------------------------------------------------- resizing the side panel

  /** Drag `handle` to resize; `onMove(event)` applies the size, `onReset()` (double-click) restores the default. */
  function draggable(handle, axis, onMove, onReset) {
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
        save();
      };
      handle.addEventListener('pointermove', move);
      handle.addEventListener('pointerup', stop);
      handle.addEventListener('pointercancel', stop);
    });
    handle.addEventListener('dblclick', () => { onReset(); save(); });
  }

  /** Apply the saved panel width (px) and notes height (fraction), kept within what the window allows. */
  function applyLayout() {
    const view = $('#lectures-view');
    if (!view.clientWidth) return;          // hidden (another tab is open): measure when it's shown again
    const layout = saved.layout || {};
    if (layout.side) {
      const max = Math.max(300, view.clientWidth - 230 - 320);       // keep room for the deck list and the slide
      view.style.setProperty('--side-w', `${Math.min(Math.max(layout.side, 300), max)}px`);
    } else {
      view.style.removeProperty('--side-w');
    }
    if (layout.notes) $('#slide-side').style.setProperty('--notes-h', `${(layout.notes * 100).toFixed(1)}%`);
    else $('#slide-side').style.removeProperty('--notes-h');
  }

  function setupResizers() {
    const view = $('#lectures-view');
    const side = $('#slide-side');
    draggable($('#side-resizer'), 'col', (e) => {
      const box = view.getBoundingClientRect();
      const width = Math.min(Math.max(box.right - e.clientX, 300), Math.max(300, box.width - 230 - 320));
      saved.layout = { ...(saved.layout || {}), side: Math.round(width) };
      view.style.setProperty('--side-w', `${Math.round(width)}px`);
    }, () => { saved.layout = { ...(saved.layout || {}), side: null }; applyLayout(); });
    draggable($('#notes-resizer'), 'row', (e) => {
      const box = side.getBoundingClientRect();
      const height = Math.min(Math.max(e.clientY - box.top, 48), box.height - 190);   // the chat keeps room to type
      const fraction = Math.max(0, height) / box.height;
      saved.layout = { ...(saved.layout || {}), notes: fraction };
      side.style.setProperty('--notes-h', `${(fraction * 100).toFixed(1)}%`);
    }, () => { saved.layout = { ...(saved.layout || {}), notes: null }; applyLayout(); });
    window.addEventListener('resize', applyLayout);
    applyLayout();
  }

  // ---------------------------------------------------------------- public

  async function start(options = {}) {
    storageKey = options.storageKey || storageKey;
    onQuota = options.onQuota || onQuota;
    try { saved = JSON.parse(localStorage.getItem(storageKey) || '{}') || {}; } catch { saved = {}; }

    $('#slide-prev').addEventListener('click', () => show(page - 1));
    $('#slide-next').addEventListener('click', () => show(page + 1));
    document.addEventListener('keydown', (ev) => {
      if ($('#lectures-view').classList.contains('hidden')) return;
      if (ev.target.closest('textarea, input, select')) return;
      if (ev.key === 'ArrowRight' || ev.key === 'PageDown') { ev.preventDefault(); show(page + 1); }
      if (ev.key === 'ArrowLeft' || ev.key === 'PageUp') { ev.preventDefault(); show(page - 1); }
    });
    const input = $('#slide-chat-input');
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        $('#slide-chat-form').requestSubmit();
      }
    });
    $('#slide-chat-form').addEventListener('submit', (ev) => {
      ev.preventDefault();
      const text = input.value.trim();
      if (!text || busy) return;
      input.value = '';
      ask(text);
    });
    $('#slide-new-chat').addEventListener('click', () => { resetChat(); input.focus(); });
    setupResizers();

    try {
      decks = await api('/api/lectures');
    } catch (err) {
      toast(err.message, true);
      decks = [];
    }
    renderList();
    if (decks.length) {
      const last = decks.find((d) => d.hash === saved.last) || decks[0];
      openDeck(last);
    } else {
      $('#slide-pos').textContent = '';
      $('#slide-notes').replaceChildren(el('div', { class: 'muted small' }, 'The course staff hasn\'t uploaded any lecture slides yet.'));
    }
  }

  return { start };
})();
