'use strict';
/* "Assignments": homework (the student's own notebook, with the AI feedback and its points shown beside the
   code, or only the original handout if they didn't submit) and exams (questions + answers). An AI assistant
   on the right answers questions about the selected cell or question. */

const Assignments = (() => {
  let list = [];
  let current = null;
  let focus = null;                 // what the next question is about: { part, cell, label } or { qno, label }
  let conversationId = null;
  let busy = false;
  let epoch = 0;
  let onQuota = () => {};
  let fitList = () => {};          // fits the assignment list to the page again (see resizableList)
  let ready = Promise.resolve();   // the list has loaded and the first assignment is open
  let opening = 0;                 // the latest open(), so an earlier one that finishes late is ignored
  // Where things are drawn, for citations to point at: part -> { section, feedback, cells: n -> row }, qno -> card
  let places = { parts: new Map(), questions: new Map() };

  const NOTE_KIND = { '❌': ['err', 'Needs fixing'], '⚠️': ['warn', 'Partly right'], '💡': ['tip', 'Tip'] };

  function main() { return $('#assignment-main'); }

  function badge(a) {
    const hidden = a.visible === false ? ' · hidden from students' : '';   // only test accounts see hidden items
    if (a.kind === 'exam') return el('span', { class: 'meta' }, (a.released ? 'Exam · answers available' : 'Exam') + hidden);
    return el('span', { class: 'meta' }, (a.submitted ? 'Submitted' : 'Not submitted') + hidden);
  }

  /** On a course staff test account: say what students can't see yet. */
  function previewNotice(a) {
    if (!a.preview || (a.visible && a.released)) return null;
    const what = !a.visible ? 'This is hidden from students'
      : `Students can't see the ${a.kind === 'exam' ? 'answers' : 'AI feedback'} yet`;
    return el('div', { class: 'card panel notice-panel' },
      `Test account: ${what}. You're seeing it the way a student will once you make it visible and release it.`);
  }

  function renderList() {
    const box = $('#assignment-list');
    box.replaceChildren();
    if (!list.length) {
      box.append(el('div', { class: 'muted small', style: 'padding:8px' }, 'Nothing here yet.'));
      return;
    }
    for (const a of list) {
      box.append(el('button', {
        type: 'button', class: 'deck-item' + (current && current.id === a.id ? ' active' : ''),
        onclick: () => open(a.id),
      }, a.title, badge(a)));
    }
  }

  /** Opens the notebook in Python practice; the student's changes are kept there (one copy per `key`). */
  function practiceButton(title, cells, key) {
    return el('button', {
      type: 'button', class: 'small',
      onclick: () => window.openInPractice({
        title, cells, dataFiles: current.data_files || [], source: `assignment:${current.id}:${key}`,
      }),
    }, 'Open in Python practice');
  }

  // ---------------------------------------------------------------- homework: notebook + comments beside the code

  function noteNode(note) {
    const [cls, label] = NOTE_KIND[note.mark] || NOTE_KIND['💡'];
    const text = el('div', { class: 'anno-text md' });
    text.innerHTML = renderMarkdown(note.text);
    return el('div', { class: `anno-note ${cls}` }, el('div', { class: 'anno-head' }, `${note.mark} ${label}`), text);
  }

  function firstLine(source) {
    return (source.split('\n').find((line) => line.trim()) || '(empty cell)').trim();
  }

  /** The submitted notebook; a cell the feedback talks about gets the point in a box on its right. */
  function annotatedNotebook(part) {
    const notes = new Map();
    for (const note of part.annotations || []) {
      if (!notes.has(note.n)) notes.set(note.n, []);
      notes.get(note.n).push(note);
    }
    const box = el('div', { class: 'anno-notebook' + (notes.size ? ' with-margin' : '') });
    for (const c of part.cells) {
      const mine = notes.get(c.n) || [];
      if (c.type === 'markdown' && !mine.length) {
        const row = el('div', { class: 'anno-row' }, markdownCellNode(c));
        places.parts.get(part.part)?.cells.set(c.n, row);
        box.append(row);
        continue;
      }
      // Code cells, and text cells the feedback talks about (e.g. an answer that was left empty).
      const row = el('div', {
        class: 'anno-row code-row' + (mine.length ? ' has-note' : '') + (mine.length && mine.every((x) => x.mark === '💡') ? ' only-tips' : ''),
        dataset: { cell: c.n, part: part.part }, title: 'Click to ask the AI about this cell',
      }, c.type === 'markdown' ? markdownCellNode(c) : codeCellNode(c));
      if (mine.length) row.append(el('div', { class: 'anno-notes' }, mine.map(noteNode)));
      places.parts.get(part.part)?.cells.set(c.n, row);
      row.addEventListener('click', () => {
        if (window.getSelection && String(window.getSelection())) return;      // selecting text to copy, not clicking
        setFocus({ part: part.part, cell: c.n, label: `cell ${c.n}`, code: firstLine(c.source) }, row);
      });
      box.append(row);
    }
    return box;
  }

  function renderSubmission(a) {
    const box = main();
    for (const part of a.parts) {
      const title = a.parts.length > 1 ? part.part : a.title;
      const feedback = el('div', { class: 'md' });
      if (part.feedback) {
        feedback.innerHTML = renderMarkdown(part.feedback);
        enhanceCode(feedback);
      } else {
        feedback.append(el('p', { class: 'muted' }, 'AI feedback on your work will appear here once your TA releases it.'));
      }
      const notesCount = (part.annotations || []).length;
      const feedbackCard = el('div', { class: 'feedback-card' }, feedback);
      const place = { feedback: feedbackCard, cells: new Map() };
      places.parts.set(part.part, place);
      place.section = el('section', { class: 'card panel' },
        el('div', { class: 'part-head' },
          el('h2', {}, title),
          el('span', { class: 'muted small' }, `Your submission${part.original_name ? ` (${part.original_name})` : ''}`),
          el('span', { class: 'spacer' }),
          practiceButton(`${title} (your submission)`, part.cells, `submission:${part.part}`)),
        el('h3', {}, 'AI feedback'),
        feedbackCard,
        el('h3', {}, 'Your notebook'),
        notesCount ? el('p', { class: 'muted small', style: 'margin:0' },
          `The boxes beside the code point out where the feedback applies. Click any cell to ask the AI about it.`) : null,
        annotatedNotebook(part));
      box.append(place.section);
    }
  }

  function renderHandout(a) {
    const box = main();
    box.append(el('div', { class: 'card panel notice-panel' },
      a.staff ? 'Course staff view: this is the original handout. Students who submitted see their own work and feedback instead.'
        : 'You haven\'t submitted this assignment, so only the original assignment is shown here.'));
    for (const h of a.handouts) {
      const notebook = el('div', { class: 'nb' });
      renderCells(notebook, h.cells);
      box.append(el('section', { class: 'card panel' },
        el('h2', {}, a.handouts.length > 1 ? h.name : a.title),
        el('div', { style: 'margin-bottom:10px' }, practiceButton(`${a.title}: ${h.name}`, h.cells, `handout:${h.name}`)),
        notebook));
    }
    if (!a.handouts.length) box.append(el('p', { class: 'muted' }, 'The handout hasn\'t been uploaded.'));
  }

  function renderExam(a) {
    const box = main();
    if (!a.questions.length) box.append(el('p', { class: 'muted' }, 'The questions haven\'t been uploaded.'));
    for (const q of a.questions) {
      const question = el('div', { class: 'md exam-question' });
      question.innerHTML = renderMarkdown(q.question);
      // Older exam handouts store the paper download as a paragraph in Q1.
      if (q === a.questions[0]) {
        for (const link of question.querySelectorAll(':scope > p > a:only-child')) {
          const paragraph = link.parentElement;
          if (paragraph.textContent.trim() !== link.textContent.trim() ||
              !/^download\b.*\bpdf\b/i.test(link.textContent.trim())) continue;
          paragraph.className = 'exam-download';
          box.append(paragraph);
        }
      }
      const answer = el('div', { class: 'md' });
      if (q.answer) {
        answer.innerHTML = renderMarkdown(q.answer);
        enhanceCode(answer);
      } else {
        answer.append(el('p', { class: 'muted' }, 'The answer will appear here once your TA releases it.'));
      }
      const card = el('section', { class: 'card panel q-card', title: 'Click to ask the AI about this question' },
        question, el('div', { class: 'feedback-card' }, answer));
      places.questions.set(q.qno, card);
      card.addEventListener('click', () => {
        if (window.getSelection && String(window.getSelection())) return;
        setFocus({ qno: q.qno, label: `Q${q.qno}` }, card);
      });
      box.append(card);
    }
  }

  // ---------------------------------------------------------------- the AI assistant on the right

  /** Only where the student may ask: their released feedback, released exam answers (or course staff). */
  function canAsk(a) {
    if (a.mode === 'submission') return a.parts.some((p) => p.feedback);
    if (a.mode === 'exam') return a.questions.some((q) => q.answer);
    return false;
  }

  function resetChat() {
    epoch += 1;
    conversationId = null;
    const box = $('#asg-chat');
    box.replaceChildren(el('div', { class: 'muted small chat-intro' }, current && current.mode === 'exam'
      ? 'Click a question to ask about it, or ask about the exam in general. Earlier chats are saved under "Ask".'
      : 'Click a cell of your notebook to ask about it (for example, why a box says it needs fixing), or ask about '
        + 'the feedback in general. Earlier chats are saved under "Ask".'));
    if (busy) {
      box.append(el('div', { class: 'muted small chat-wait' },
        'Your previous answer is still being written (it will be saved under "Ask"). You can ask here in a moment.'));
    }
  }

  function showContext() {
    const box = $('#asg-context');
    if (!focus) {
      box.replaceChildren('About ', el('strong', {}, current.title),
        current.mode === 'exam' ? ' (click a question to ask about it)' : ' (click a cell to ask about it)');
      return;
    }
    box.replaceChildren('About ', el('strong', {}, focus.label));
    if (focus.code) box.append(': ', el('code', {}, focus.code.slice(0, 80)));
  }

  function setFocus(next, node) {
    document.querySelectorAll('#assignment-main .selected').forEach((n) => n.classList.remove('selected'));
    focus = next;
    if (node) node.classList.add('selected');
    showContext();
  }

  async function ask(text, attached = []) {
    if (busy || !text.trim() || !current) return;
    const mine = epoch;
    busy = true;
    $('#asg-ask').disabled = true;
    const box = $('#asg-chat');
    if (box.querySelector('.chat-intro')) box.replaceChildren();
    const about = { id: current.id };
    if (focus && focus.qno) about.qno = focus.qno;
    if (focus && focus.cell) { about.part = focus.part; about.cell = focus.cell; }
    if (!about.part && current.mode === 'submission') about.part = current.parts[0].part;
    box.append(el('div', { class: 'slide-tag' }, focus ? `About ${focus.label}` : `About ${current.title}`));
    const result = await askInto(box, { message: text, conversation_id: conversationId, assignment: about, attachments: attached }, {
      scroller: box,
      onSettled: () => {
        busy = false;
        $('#asg-ask').disabled = false;
        box.querySelector('.chat-wait')?.remove();
      },
    });
    if (result.status === 401) { location.href = '/'; return; }
    onQuota(result.quota);
    if (mine === epoch && result.conversationId) conversationId = result.conversationId;
  }

  function setupAssistant() {
    const input = $('#asg-input');
    const attach = attachmentBox($('#asg-form'), input);
    $('#asg-form').insertBefore(attach.button, input);
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); $('#asg-form').requestSubmit(); }
    });
    $('#asg-form').addEventListener('submit', (ev) => {
      ev.preventDefault();
      const text = input.value.trim();
      if (!text || busy) return;
      input.value = '';
      ask(text, attach.take());
    });
    $('#asg-new-chat').addEventListener('click', () => { resetChat(); input.focus(); });
    const view = $('#assignments-view');
    const clampWidth = (w) => Math.min(Math.max(w, 300), Math.max(300, view.clientWidth - $('#assignment-list').offsetWidth - 480));
    let width = 0;
    try {
      const w = Number(localStorage.getItem('aita-asg-ai-w'));
      if (w) view.style.setProperty('--asg-ai-w', `${clampWidth(w)}px`);
    } catch { /* ignore */ }
    dragHandle($('#asg-ai-resizer'), 'col', (e) => {
      width = Math.round(clampWidth(view.getBoundingClientRect().right - e.clientX));
      view.style.setProperty('--asg-ai-w', `${width}px`);
    }, () => {
      try { if (width) localStorage.setItem('aita-asg-ai-w', String(width)); else localStorage.removeItem('aita-asg-ai-w'); } catch { /* ignore */ }
    }, () => { width = 0; view.style.removeProperty('--asg-ai-w'); });
  }

  // ---------------------------------------------------------------- opening an assignment

  async function open(id) {
    const mine = ++opening;
    main().replaceChildren(el('div', { class: 'muted' }, 'Loading…'));
    let data;
    try {
      data = await api(`/api/assignments/${id}`);
    } catch (err) {
      if (mine === opening) main().replaceChildren(el('p', { class: 'error' }, err.message));
      return;
    }
    if (mine !== opening) return;                 // another assignment was opened meanwhile
    current = data;
    focus = null;
    places = { parts: new Map(), questions: new Map() };
    renderList();
    main().replaceChildren(el('h1', { class: 'assignment-title' }, current.title));
    const notice = previewNotice(current);
    if (notice) main().append(notice);
    if (current.mode === 'submission') renderSubmission(current);
    else if (current.mode === 'handout') renderHandout(current);
    else renderExam(current);
    main().scrollTop = 0;
    const askable = canAsk(current);
    $('#assignments-view').classList.toggle('no-ai', !askable);
    fitList();
    $('#asg-ai-title').textContent = current.mode === 'exam' ? `Ask about the ${current.title}` : 'Ask about your homework';
    resetChat();
    showContext();
  }

  async function start(options = {}) {
    onQuota = options.onQuota || onQuota;
    fitList = resizableList($('#assignments-view'), 'aita-list-w:assignments', 480);
    setupAssistant();
    ready = (async () => {
      try {
        list = await api('/api/assignments');
      } catch (err) {
        toast(err.message, true);
        list = [];
      }
      renderList();
      if (list.length) await open((list.find((a) => a.id === options.openId) || list[0]).id);
      else main().replaceChildren(el('p', { class: 'muted' }, 'Your TA hasn\'t posted any homework or exams here yet.'));
    })();
    return ready;
  }

  /** Show what a citation points at ({ id, part, cell | feedback | qno }): the assignment, and in it the cell of the
      student's notebook, the feedback, or the exam question. */
  async function reveal(link) {
    await ready;
    if (!current || current.id !== link.id) await open(link.id);
    if (!current || current.id !== link.id) return;            // couldn't open it (shown on the page)
    let node = null;
    if (link.qno != null) node = places.questions.get(link.qno);
    else {
      const part = places.parts.get(link.part) || places.parts.values().next().value;
      if (part) node = (link.cell && part.cells.get(link.cell)) || (link.feedback && part.feedback) || part.section;
    }
    if (!node) return;
    node.scrollIntoView({ block: link.cell || link.qno != null ? 'center' : 'start', behavior: 'smooth' });
    flashTarget(node);
  }

  return { start, open, reveal };
})();
