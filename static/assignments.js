'use strict';
/* "Assignments": homework (your submission + AI feedback, or the original handout) and exams (questions + answers). */

const Assignments = (() => {
  let list = [];
  let current = null;
  let conversationId = null;
  let busy = false;
  let onQuota = () => {};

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

  /** The "ask" box shared by feedback and exam questions. */
  function askBox(label, focusFor, options = null) {
    const log = el('div', { class: 'slide-chat assignment-chat' });
    const input = el('textarea', { rows: 2, maxlength: 6000, placeholder: 'Ask a question…' });
    const select = options ? el('select', { style: 'width:auto' }, options.map(([v, t]) => el('option', { value: v }, t))) : null;
    const button = el('button', { type: 'submit', class: 'primary' }, 'Ask');
    const form = el('form', { class: 'slide-chat-form' }, select, input, button);
    form.addEventListener('submit', async (ev) => {
      ev.preventDefault();
      const text = input.value.trim();
      if (!text || busy) return;
      busy = true;
      button.disabled = true;
      input.value = '';
      const result = await askInto(log, {
        message: text, conversation_id: conversationId, assignment: focusFor(select ? select.value : null),
      }, { scroller: log, onSettled: () => { busy = false; button.disabled = false; } });
      if (result.conversationId) conversationId = result.conversationId;
      onQuota(result.quota);
    });
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) { ev.preventDefault(); form.requestSubmit(); }
    });
    return el('section', { class: 'card panel' }, el('h3', {}, label), log, form);
  }

  function renderSubmission(a) {
    const box = main();
    const anyFeedback = a.parts.some((p) => p.feedback);
    for (const part of a.parts) {
      const title = a.parts.length > 1 ? part.part : a.title;
      const notebook = el('div', { class: 'nb' });
      renderCells(notebook, part.cells);
      const feedback = el('div', { class: 'md' });
      if (part.feedback) {
        feedback.innerHTML = renderMarkdown(part.feedback);
        enhanceCode(feedback);
      } else {
        feedback.append(el('p', { class: 'muted' }, 'AI feedback on your work will appear here once your TA releases it.'));
      }
      box.append(el('section', { class: 'card panel' },
        el('h2', {}, title),
        el('div', { class: 'muted small' }, `Your submission${part.original_name ? ` (${part.original_name})` : ''}`
          + (part.submitted_at ? `, submitted ${formatLocal(part.submitted_at)}` : '')),
        el('h3', {}, 'AI feedback'),
        el('div', { class: 'feedback-card' }, feedback),
        el('details', { class: 'nb-details' }, el('summary', {}, 'Show your submitted notebook'), notebook),
        el('div', { style: 'margin-top:10px' }, practiceButton(`${title} (your submission)`, part.cells, `submission:${part.part}`))));
    }
    if (anyFeedback) {
      const opts = a.parts.length > 1 ? a.parts.map((p) => [p.part, p.part]) : null;
      box.append(askBox('Ask about your feedback', (part) => ({ id: a.id, part: part || a.parts[0].part }), opts));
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
      const question = el('div', { class: 'md' });
      question.innerHTML = renderMarkdown(q.question);
      const answer = el('div', { class: 'md' });
      if (q.answer) {
        answer.innerHTML = renderMarkdown(q.answer);
        enhanceCode(answer);
      } else {
        answer.append(el('p', { class: 'muted' }, 'The answer will appear here once your TA releases it.'));
      }
      box.append(el('section', { class: 'card panel q-card' }, question, el('div', { class: 'feedback-card' }, answer)));
    }
    if (a.questions.some((q) => q.answer)) {
      box.append(askBox(`Ask about the ${a.title}`, (qno) => ({ id: a.id, qno: qno ? Number(qno) : null }),
        [['', 'Any question'], ...a.questions.map((q) => [String(q.qno), `Q${q.qno}`])]));
    }
  }

  async function open(id) {
    conversationId = null;
    main().replaceChildren(el('div', { class: 'muted' }, 'Loading…'));
    try {
      current = await api(`/api/assignments/${id}`);
    } catch (err) {
      main().replaceChildren(el('p', { class: 'error' }, err.message));
      return;
    }
    renderList();
    main().replaceChildren(el('h1', { class: 'assignment-title' }, current.title));
    const notice = previewNotice(current);
    if (notice) main().append(notice);
    if (current.mode === 'submission') renderSubmission(current);
    else if (current.mode === 'handout') renderHandout(current);
    else renderExam(current);
    main().scrollTop = 0;
  }

  async function start(options = {}) {
    onQuota = options.onQuota || onQuota;
    try {
      list = await api('/api/assignments');
    } catch (err) {
      toast(err.message, true);
      list = [];
    }
    renderList();
    if (list.length) open((list.find((a) => a.id === options.openId) || list[0]).id);
    else main().replaceChildren(el('p', { class: 'muted' }, 'Your TA hasn\'t posted any homework or exams here yet.'));
  }

  return { start, open };
})();
