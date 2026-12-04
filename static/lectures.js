'use strict';
/* "Lectures": go through the lecture slides page by page, with AI notes and questions about the current slide. */

const Lectures = (() => {
  let decks = [];
  let current = null;           // the open deck
  let page = 1;
  let notes = {};               // page number (string) -> markdown
  let questions = {};           // page number (string) -> an example question about that slide
  let conversationId = null;    // one conversation per open deck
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
    conversationId = null;
    $('#slide-chat').replaceChildren(el('div', { class: 'muted small' },
      'Questions here are about the slide you are looking at. Answers use your usual chat, and appear under "Ask" too.'));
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
    page = Math.min(Math.max(1, n), current.pages);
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

  async function ask(text) {
    if (busy || !current || !text.trim()) return;
    busy = true;
    $('#slide-ask-btn').disabled = true;
    const box = $('#slide-chat');
    if (box.querySelector('.muted')) box.replaceChildren();
    box.append(el('div', { class: 'slide-tag' }, `About slide ${page}`));
    const result = await askInto(box, {
      message: text, conversation_id: conversationId, focus: { source: current.path, page },
    }, {
      scroller: box,
      onSettled: () => { busy = false; $('#slide-ask-btn').disabled = false; },
    });
    if (result.conversationId) conversationId = result.conversationId;
    onQuota(result.quota);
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
