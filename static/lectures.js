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
  let loaded = false;           // the deck list has arrived
  let pending = null;           // a slide asked for before that: { hash, page }
  let chatAt = null;            // the slide the chat's latest "About slide N" tag is about ("hash/page")

  function save() {
    try { localStorage.setItem(storageKey, JSON.stringify(saved)); } catch { /* storage full */ }
  }

  function imageUrl(n) {
    return `/api/slides/${current.hash}/${n}.jpg`;
  }

  // ---------------------------------------------------------------- the list of slides, like PowerPoint's

  function renderThumbs() {
    $('#slide-thumbs').replaceChildren(...Array.from({ length: current.pages }, (_, i) => el('button', {
      type: 'button', class: 'slide-thumb', dataset: { page: i + 1 }, title: `Slide ${i + 1}`, 'aria-label': `Slide ${i + 1}`,
      onclick: () => show(i + 1),
    }, el('span', { class: 'slide-thumb-no' }, String(i + 1)),
    el('img', { src: `/api/slides/${current.hash}/thumbs/${i + 1}.jpg`, alt: '', loading: 'lazy', decoding: 'async' }))));
  }

  /** Highlight the slide on screen in the list, and scroll the list (only the list) to keep it in view. */
  function markThumb() {
    const box = $('#slide-thumbs');
    const thumb = box.querySelector(`.slide-thumb[data-page="${page}"]`);
    box.querySelectorAll('.slide-thumb.active').forEach((t) => t.classList.remove('active'));
    if (!thumb) return;
    thumb.classList.add('active');
    if (box.contains(document.activeElement)) thumb.focus({ preventScroll: true });   // keyboard focus follows the page
    if (getComputedStyle(box).flexDirection === 'row') {          // a phone: the list is a row
      const left = thumb.offsetLeft, right = left + thumb.offsetWidth;
      if (left < box.scrollLeft) box.scrollLeft = left - 8;
      else if (right > box.scrollLeft + box.clientWidth) box.scrollLeft = right - box.clientWidth + 8;
    } else {
      const top = thumb.offsetTop, bottom = top + thumb.offsetHeight;
      if (top < box.scrollTop) box.scrollTop = top - 8;
      else if (bottom > box.scrollTop + box.clientHeight) box.scrollTop = bottom - box.clientHeight + 8;
    }
  }

  function setThumbsShown(shown) {
    $('#lectures-view').classList.toggle('no-thumbs', !shown);
    $('#slide-thumbs-toggle').setAttribute('aria-pressed', String(shown));
    if (shown) markThumb();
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

  async function openDeck(deck, pageNum, options = {}) {
    current = deck;
    renderList();
    $('#deck-title').textContent = deck.title;
    const quiz = $('#slide-quiz');                // a quiz on this deck's week (its folder of the materials)
    quiz.textContent = `Quiz me on ${Quiz.topicName(deck.folder)}`;
    quiz.onclick = () => window.quizMe(deck.folder || '.');
    quiz.classList.remove('hidden');
    notes = {};
    questions = {};
    renderThumbs();
    show(pageNum || saved[deck.hash] || 1, options);
    let data = {};
    try { data = await api(`/api/slides/${deck.hash}/notes`); } catch { /* no notes */ }
    if (current !== deck) return;                 // another deck was opened meanwhile
    notes = data.pages || {};
    questions = data.questions || {};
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

  /** Show page n. `keepChat`: following a citation in this panel's chat, so the answer stays put. */
  function show(n, { keepChat = false } = {}) {
    if (!current) return;
    const next = Math.min(Math.max(1, n), current.pages);
    const shown = $('#slide-img').dataset.shown;
    if (shown !== `${current.hash}/${next}` && !keepChat) resetChat();   // a different slide: a fresh chat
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
    markThumb();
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
    chatAt = null;
    const box = $('#slide-chat');
    box.replaceChildren(el('div', { class: 'muted small chat-intro' },
      'Ask anything about this slide. Each slide starts a new chat; your earlier chats are saved under "Ask".'));
    if (busy) {   // an answer for the previous chat is still being written; it finishes in the background
      box.append(el('div', { class: 'muted small chat-wait' },
        'Your previous answer is still being written (it will be saved under "Ask"). You can ask here in a moment.'));
    }
  }

  async function ask(text, attached = []) {
    if (busy || !current || !text.trim()) return;
    const epoch = chatEpoch;
    busy = true;
    $('#slide-ask-btn').disabled = true;
    const box = $('#slide-chat');
    const here = `${current.hash}/${page}`;
    if (box.querySelector('.chat-intro')) box.replaceChildren(el('div', { class: 'slide-tag' }, `About slide ${page}`));
    else if (chatAt && chatAt !== here) {         // the chat moved to another slide by following a citation
      const otherDeck = chatAt.split('/')[0] !== current.hash;
      box.append(el('div', { class: 'slide-tag' }, otherDeck ? `About ${current.title}, slide ${page}` : `About slide ${page}`));
    }
    chatAt = here;
    const result = await askInto(box, {
      message: text, conversation_id: conversationId, focus: { source: current.path, page }, attachments: attached,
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

  // ---------------------------------------------------------------- resizing the deck list and the side panel

  function draggable(handle, axis, onMove, onReset) {
    dragHandle(handle, axis, onMove, save, onReset);
  }

  /** Apply the saved panel width (px) and notes height (fraction), kept within what the window allows. */
  function applyLayout() {
    const view = $('#lectures-view');
    if (!view.clientWidth) return;          // hidden (another tab is open): measure when it's shown again
    const layout = saved.layout || {};
    if (layout.side) {
      const max = Math.max(300, view.clientWidth - $('#deck-list').offsetWidth - 320);   // keep room for the deck list and the slide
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
    resizableList(view, 'aita-list-w:lectures', 320);
    draggable($('#side-resizer'), 'col', (e) => {
      const box = view.getBoundingClientRect();
      const width = Math.min(Math.max(box.right - e.clientX, 300), Math.max(300, box.width - $('#deck-list').offsetWidth - 320));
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

    setThumbsShown(saved.layout?.thumbs !== false);
    $('#slide-thumbs-toggle').addEventListener('click', () => {
      const shown = $('#lectures-view').classList.contains('no-thumbs');
      saved.layout = { ...(saved.layout || {}), thumbs: shown };
      save();
      setThumbsShown(shown);
    });
    $('#slide-prev').addEventListener('click', () => show(page - 1));
    $('#slide-next').addEventListener('click', () => show(page + 1));
    document.addEventListener('keydown', (ev) => {
      if ($('#lectures-view').classList.contains('hidden')) return;
      if (ev.target.closest('textarea, input, select')) return;
      if (ev.key === 'ArrowRight' || ev.key === 'PageDown') { ev.preventDefault(); show(page + 1); }
      if (ev.key === 'ArrowLeft' || ev.key === 'PageUp') { ev.preventDefault(); show(page - 1); }
    });
    const input = $('#slide-chat-input');
    const attach = attachmentBox($('#slide-chat-form'), input);
    $('#slide-chat-form').insertBefore(attach.button, input);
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
      ask(text, attach.take());
    });
    $('#slide-new-chat').addEventListener('click', () => { resetChat(); input.focus(); });
    setupResizers();

    try {
      decks = await api('/api/lectures');
    } catch (err) {
      toast(err.message, true);
      decks = [];
    }
    loaded = true;
    renderList();
    const wanted = pending && decks.find((d) => d.hash === pending.hash);
    if (pending && !wanted) toast('That lecture is no longer in the course materials.', true);
    if (wanted) openDeck(wanted, pending.page);
    else if (decks.length) openDeck(decks.find((d) => d.hash === saved.last) || decks[0]);
    pending = null;
    if (!decks.length) {
      $('#slide-pos').textContent = '';
      $('#slide-notes').replaceChildren(el('div', { class: 'muted small' }, 'The course staff hasn\'t uploaded any lecture slides yet.'));
    }
  }

  /** Open slide `pageNum` of the deck with this hash: from a cited source, here or on another page.
      `keepChat` when the citation is in this panel's own chat. */
  function openSlide(hash, pageNum, { keepChat = false } = {}) {
    if (!loaded) { pending = { hash, page: pageNum }; return; }      // start() opens it once the list is here
    const deck = decks.find((d) => d.hash === hash);
    if (!deck) { toast('That lecture is no longer in the course materials.', true); return; }
    if (current && current.hash === hash) show(pageNum, { keepChat });
    else openDeck(deck, pageNum, { keepChat });
    flashTarget($('#slide-img').closest('.slide-stage'));
  }

  return { start, openSlide };
})();
