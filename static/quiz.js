'use strict';
/* "Quiz me": practice quizzes the AI writes from the course's slides and notebooks, one question at a time.
   On the left: what to practice (the final review, or a week) and the student's past quizzes. In the middle: a new
   quiz (concepts or code, 5 or 10 questions), its questions, then a summary of what to review. Code questions run
   here in the browser, in a Python of the quiz's own (Pyodide in a Web Worker, as in Python practice), so the
   student's notebooks are never touched. */

const Quiz = (() => {
  const SIZES = [5, 10];
  const KIND_LABEL = { concepts: 'Concepts', code: 'Code' };
  const TYPE_LABEL = { choice: 'Multiple choice', short: 'Short answer', output: 'What does this print?', write: 'Complete the code' };
  const MARK = { correct: '✅', partial: '⚠️', incorrect: '❌' };
  const VERDICT = { correct: 'Right', partial: 'Partly right', incorrect: 'Not quite' };
  const LETTERS = 'ABCDE';

  let scopes = [];            // [{ id, title, detail, full, concepts, code }]
  let quizzes = [];           // the student's past quizzes
  let scopeId = 'all';
  let kind = 'concepts';
  let size = 5;
  let quiz = null;            // the open quiz, as the server sends it
  let current = 0;            // the question shown: an index into quiz.questions
  let busy = false;           // writing a quiz, checking its code, or checking an answer
  let onQuota = () => {};
  let loaded = null;          // the first load of the lists
  let fitList = () => {};
  const drafts = new Map();   // question id -> what the student wrote but hasn't sent
  let editor = null;          // the code editor of a "complete the code" task

  const main = () => $('#quiz-main');
  const scope = () => scopes.find((s) => s.id === scopeId) || scopes[0];
  const points = (x) => (Number.isInteger(x) ? String(x) : x.toFixed(1));

  // ---------------------------------------------------------------- Python for code questions

  const py = (() => {
    let worker = null;
    let ready = null;
    let seq = 0;
    const pending = new Map();         // run id -> { stdout, resolve }

    function stop(message) {
      if (worker) worker.terminate();
      worker = null;
      ready = null;
      for (const [, p] of pending) p.resolve({ output: p.stdout, error: message });
      pending.clear();
    }

    function start() {
      if (ready) return ready;
      worker = new Worker('/static/practice-worker.mjs', { type: 'module' });
      ready = new Promise((resolve, reject) => {
        worker.onmessage = (ev) => {
          const msg = ev.data;
          if (msg.type === 'ready') { resolve(); return; }
          if (msg.type === 'fatal') { reject(new Error(msg.text)); stop(msg.text); return; }
          const p = pending.get(msg.id);
          if (!p) return;
          if (msg.type === 'stream' && msg.name === 'stdout') p.stdout += msg.text;
          else if (msg.type === 'result') {
            pending.delete(msg.id);
            // a last line that's an expression shows its value, as in a notebook
            const value = msg.value && msg.value.kind === 'text' ? `${msg.value.data}\n` : '';
            p.resolve({ output: p.stdout + value, error: msg.error || null });
          }
        };
        worker.onerror = (ev) => {
          const text = `Python crashed: ${ev.message || 'unknown error'}`;
          reject(new Error(text));
          stop(text);
        };
      });
      ready.catch(() => {});
      worker.postMessage({ type: 'init', base: `/pyodide/${Practice.pyodideVersion}/` });
      return ready;
    }

    /** Run code in a namespace of its own: { output (what it printed), error (the traceback, or null) }. */
    async function run(code, timeoutMs = 90000) {
      await start();
      const id = ++seq;
      return new Promise((resolve) => {
        const timer = setTimeout(() => stop('It took too long to run, so it was stopped.'), timeoutMs);
        pending.set(id, { stdout: '', resolve: (r) => { clearTimeout(timer); resolve(r); } });
        worker.postMessage({ type: 'run', id, code, filename: '<quiz>', fresh: true });
      });
    }

    return { start, run };
  })();

  // ---------------------------------------------------------------- the lists on the left

  async function loadLists() {
    const [s, q] = await Promise.all([api('/api/quiz/scopes'), api('/api/quizzes')]);
    scopes = s;
    quizzes = q;
    if (!scopes.some((x) => x.id === scopeId)) scopeId = 'all';
    renderList();
  }

  async function refreshQuizzes() {
    try { quizzes = await api('/api/quizzes'); } catch { /* keep the old list */ }
    renderList();
  }

  function progressText(x) {
    if (x.state === 'done') return `${points(x.points)}/${x.total} right`;
    return x.answered ? `${x.answered}/${x.total} answered` : 'Not started';
  }

  function renderList() {
    const list = $('#quiz-list');
    const topics = scopes.map((s) => el('button', {
      type: 'button', class: 'deck-item' + (!quiz && s.id === scopeId ? ' active' : ''), title: s.full || s.detail,
      onclick: () => choose(s.id),
    }, s.title, el('span', { class: 'meta' }, s.detail)));
    const past = quizzes.map((x) => el('button', {
      type: 'button', class: 'deck-item' + (quiz && quiz.id === x.id ? ' active' : ''), onclick: () => openQuiz(x.id),
    }, `${x.scope_title} · ${KIND_LABEL[x.kind]}${x.redo_of ? ' (redo)' : ''}`,
    el('span', { class: 'meta' }, `${progressText(x)} · ${formatTime(x.created_at)}`)));
    list.replaceChildren(
      el('div', { class: 'deck-group' }, 'Practice'),
      ...(topics.length ? topics : [el('div', { class: 'muted small nb-empty-list' }, 'No course materials yet.')]),
      el('div', { class: 'deck-group' }, 'Your quizzes'),
      ...(past.length ? past : [el('div', { class: 'muted small nb-empty-list' }, 'None yet.')]));
  }

  // ---------------------------------------------------------------- a new quiz

  function renderStart() {
    quiz = null;
    editor = null;
    renderList();
    const s = scope();
    if (!s || (!s.concepts && !s.code)) {
      main().replaceChildren(el('div', { class: 'quiz-inner' }, el('div', { class: 'quiz-head' },
        el('div', { class: 'quiz-eyebrow' }, 'Quiz me'), el('h2', {}, s ? s.title : 'Quiz me')),
        el('p', { class: 'muted' }, 'There are no lecture slides or course notebooks to quiz you on yet.')));
      return;
    }
    if (!s[kind]) kind = s.concepts ? 'concepts' : 'code';
    const kinds = [
      { id: 'concepts', icon: '📘', title: 'Concepts', text: 'Multiple choice and short answers on the ideas in the slides and notebooks.' },
      { id: 'code', icon: '💻', title: 'Code', text: '"What does this print?" and "complete the code", run right here in your browser.' },
    ];
    const cards = el('div', { class: 'quiz-kinds', role: 'group', 'aria-label': 'Kind of quiz' }, kinds.map((k) => el('button', {
      type: 'button', class: 'quiz-kind' + (kind === k.id ? ' active' : ''), disabled: !s[k.id], 'aria-pressed': String(kind === k.id),
      onclick: () => { kind = k.id; renderStart(); },
    },
    el('span', { class: 'quiz-kind-icon', 'aria-hidden': 'true' }, k.icon),
    el('span', { class: 'quiz-kind-title' }, k.title),
    el('span', { class: 'quiz-kind-text' }, s[k.id] ? k.text
      : k.id === 'code' ? 'This topic has no code that runs in the browser (it needs PyTorch, say).' : 'Nothing to quiz on here yet.'))));
    const sizes = el('div', { class: 'segmented quiz-sizes', role: 'group', 'aria-label': 'Number of questions' },
      SIZES.map((n) => el('button', { type: 'button', class: size === n ? 'active' : '', 'aria-pressed': String(size === n), onclick: () => { size = n; renderStart(); } }, `${n} questions`)));
    main().replaceChildren(el('div', { class: 'quiz-inner' },
      el('div', { class: 'quiz-head' }, el('div', { class: 'quiz-eyebrow' }, 'Quiz me'), el('h2', {}, s.title),
        s.full ? el('div', { class: 'muted small' }, s.full) : null),
      cards, sizes,
      el('div', { class: 'quiz-go' }, el('button', { type: 'button', class: 'primary', id: 'quiz-start', onclick: startQuiz }, 'Start the quiz')),
      el('p', { class: 'muted small' }, 'The AI writes new questions every time, from the course materials. Multiple choice and code are checked '
        + 'right away; short answers are graded by the AI. Answer in any order, and see what to review at the end.')));
  }

  function renderBusy(title, detail) {
    main().replaceChildren(el('div', { class: 'quiz-inner' }, el('div', { class: 'card quiz-busy' },
      el('div', { class: 'typing' }, el('span'), el('span'), el('span')),
      el('div', { class: 'quiz-busy-title' }, title),
      el('div', { class: 'muted small quiz-busy-detail' }, detail))));
  }

  async function startQuiz() {
    if (busy) return;
    busy = true;
    renderBusy(kind === 'code' ? 'Writing your code questions…' : 'Writing your questions…', 'This takes about 10 to 30 seconds.');
    if (kind === 'code') py.start();                // Python loads while the questions are written
    try {
      const q = await api('/api/quizzes', { method: 'POST', body: { kind, scope: scopeId, size } });
      onQuota(q.quota);
      busy = false;
      await show(q);
    } catch (err) {
      busy = false;
      renderStart();
      toast(err.message, true);
    }
  }

  // ---------------------------------------------------------------- checking a code quiz before it's shown

  async function checkCode() {
    const qs = quiz.questions;
    const status = (i) => renderBusy('Checking that the code runs…',
      `${i} of ${qs.length} checked. The first time, Python takes a moment to load (about 10 MB).`);
    status(0);
    try {
      await py.start();
    } catch (err) {
      return { error: `Python couldn't start in your browser (${err.message}). Try a concepts quiz, or reload the page.` };
    }
    const results = [];
    for (const [i, q] of qs.entries()) {
      if (q.type === 'output') {
        const r = await py.run(q.code);
        results.push({ position: q.position, output: r.output, error: r.error });
      } else {
        const good = await py.run(`${q.solution}\n\n${q.tests}`);
        const bad = await py.run(`${q.starter}\n\n${q.tests}`);
        results.push({ position: q.position, solution_ok: !good.error, starter_fails: !!bad.error });
      }
      status(i + 1);
    }
    return api(`/api/quizzes/${quiz.id}/checked`, { method: 'POST', body: { results } });
  }

  // ---------------------------------------------------------------- showing a quiz

  function firstOpen(from = 0) {
    const qs = quiz.questions;
    for (let k = 0; k < qs.length; k++) {
      const i = (from + k) % qs.length;
      if (!qs[i].answered) return i;
    }
    return -1;
  }

  async function show(q) {
    quiz = q;
    drafts.clear();
    if (quiz.state === 'checking') {
      busy = true;
      try {
        const checked = await checkCode();
        if (checked.error && !checked.id) throw new Error(checked.error);
        quiz = checked;
      } catch (err) {
        busy = false;
        renderStart();
        toast(err.message, true);
        refreshQuizzes();
        return;
      }
      busy = false;
    }
    refreshQuizzes();
    if (quiz.error || !quiz.questions.length) {
      const message = quiz.error || 'This quiz has no questions.';
      renderStart();
      toast(message, true);
      return;
    }
    const open = firstOpen();
    if (open < 0) renderSummary();
    else go(open);
  }

  async function openQuiz(id) {
    if (busy) return;
    try {
      await show(await api(`/api/quizzes/${id}`));
    } catch (err) {
      toast(err.message, true);
    }
  }

  function go(i) {
    current = i;
    renderQuestion();
    main().scrollTop = 0;
    $('#quiz-view').scrollTop = 0;               // on a phone the whole page scrolls instead
  }

  function dots() {
    return el('div', { class: 'quiz-dots', role: 'list', 'aria-label': 'Questions' }, quiz.questions.map((q, i) => el('button', {
      type: 'button', role: 'listitem', class: `quiz-dot ${q.verdict || ''}` + (i === current ? ' current' : ''),
      title: `Question ${i + 1}${q.verdict ? `: ${VERDICT[q.verdict].toLowerCase()}` : ''}`, 'aria-label': `Question ${i + 1}`,
      onclick: () => go(i),
    }, String(i + 1))));
  }

  function md(text, cls = '') {
    const box = el('div', { class: `md ${cls}`.trim() });
    box.innerHTML = renderMarkdown(text || '');
    enhanceCode(box);
    return box;
  }

  function mdInline(text) {
    const span = el('span', { class: 'md quiz-option-text' });
    span.innerHTML = renderMarkdown(text || '').trim().replace(/^<p>([\s\S]*)<\/p>$/, '$1');
    return span;
  }

  function codeBlock(code) {
    const c = el('code', { class: 'language-python' }, code);
    if (window.hljs) { try { hljs.highlightElement(c); } catch { /* ignore */ } }
    return el('pre', { class: 'nb-code quiz-code' }, c);
  }

  function renderQuestion() {
    editor = null;
    const q = quiz.questions[current];
    const card = el('div', { class: 'card quiz-card' },
      el('div', { class: 'quiz-qno' }, `Question ${current + 1} of ${quiz.questions.length}`, el('span', { class: 'quiz-type' }, TYPE_LABEL[q.type])),
      ...questionBody(q));
    if (q.answered) card.append(reveal(q), questionChat(q));
    const later = firstOpen(current + 1);
    const nav = el('div', { class: 'quiz-nav' },
      current > 0 ? el('button', { type: 'button', class: 'ghost', onclick: () => go(current - 1) }, '← Previous') : el('span'),
      q.answered
        ? el('button', { type: 'button', class: 'primary', id: 'quiz-next', onclick: () => (later < 0 ? renderSummary() : go(later)) },
          later < 0 ? 'See your results →' : 'Next question →')
        : later >= 0 && later !== current ? el('button', { type: 'button', class: 'ghost', onclick: () => go(later) }, 'Skip for now →') : el('span'));
    main().replaceChildren(el('div', { class: 'quiz-inner' },
      el('div', { class: 'quiz-top' },
        el('div', { class: 'quiz-where' }, `${quiz.scope_title} · ${KIND_LABEL[quiz.kind]}${quiz.redo_of ? ' · redo' : ''}`), dots()),
      card, nav));
    if (editor) editor.refresh();
    renderList();
  }

  /** What the student sees before answering (and, answered, how they answered). */
  function questionBody(q) {
    if (q.type === 'choice') {
      return [md(q.question, 'quiz-question'), el('div', { class: 'quiz-options' }, q.options.map((text, i) => {
        const b = el('button', {
          type: 'button', class: 'quiz-option', disabled: q.answered, onclick: () => submit(q, { answer: String(i) }),
        }, el('span', { class: 'quiz-letter' }, LETTERS[i]), mdInline(text));
        if (q.answered && i === q.correct) b.classList.add('right');
        else if (q.answered && String(i) === q.answer) b.classList.add('wrong');
        return b;
      }))];
    }
    if (q.type === 'short') {
      if (q.answered) return [md(q.question, 'quiz-question'), el('div', { class: 'quiz-mine' }, el('div', { class: 'quiz-label' }, 'Your answer'), el('div', { class: 'quiz-mine-text' }, q.answer))];
      const box = textBox(q, 'Your answer, in a sentence or two', 4);
      const send = el('button', { type: 'button', class: 'primary', onclick: () => submit(q, { answer: box.value }, 'Grading…') }, 'Submit');
      box.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && (ev.metaKey || ev.ctrlKey)) send.click(); });
      return [md(q.question, 'quiz-question'), box, el('div', { class: 'quiz-row' }, send, el('span', { class: 'muted small' }, 'The AI grades it (Ctrl/⌘ + Enter to submit).'))];
    }
    if (q.type === 'output') {
      const parts = [el('div', { class: 'quiz-question' }, 'What does this code print?'), codeBlock(q.code)];
      if (q.answered) return parts;
      const box = textBox(q, 'What it prints, line by line', 3, true);
      const check = el('button', { type: 'button', class: 'primary', onclick: () => submit(q, { answer: box.value }) }, 'Check');
      box.addEventListener('keydown', (ev) => { if (ev.key === 'Enter' && (ev.metaKey || ev.ctrlKey)) check.click(); });
      return [...parts, el('label', { class: 'quiz-label' }, 'Your prediction', box),
        el('div', { class: 'quiz-row' }, check, el('span', { class: 'muted small' }, 'Spacing doesn\'t matter.'))];
    }
    return writeBody(q);
  }

  function textBox(q, placeholder, rows, code = false) {
    const box = el('textarea', { class: code ? 'quiz-answer mono' : 'quiz-answer', rows, placeholder, spellcheck: code ? 'false' : 'true', maxlength: 3000 });
    box.value = drafts.get(q.id) || '';
    box.addEventListener('input', () => drafts.set(q.id, box.value));
    return box;
  }

  function writeBody(q) {
    const host = el('div', { class: 'code-box quiz-editor' });
    editor = CodeMirror(host, {
      value: q.answered ? (q.answer || '') : (drafts.get(q.id) ?? q.starter), mode: 'python', lineNumbers: true,
      indentUnit: 4, tabSize: 4, viewportMargin: Infinity, matchBrackets: true, autoCloseBrackets: true, readOnly: q.answered,
      extraKeys: {
        Tab: (cm) => (cm.somethingSelected() ? cm.indentSelection('add') : cm.replaceSelection('    ', 'end')),
        'Shift-Tab': (cm) => cm.indentSelection('subtract'),
        'Shift-Enter': () => run.click(),
        'Cmd-/': 'toggleComment',
        'Ctrl-/': 'toggleComment',
      },
    });
    const cm = editor;
    cm.on('change', () => drafts.set(q.id, cm.getValue()));
    const result = el('div', { class: 'quiz-run' });
    const run = el('button', { type: 'button', class: 'primary', onclick: () => runChecks(q, cm, result, run) }, 'Run checks');
    const parts = [md(q.task, 'quiz-question'), host,
      el('div', { class: 'quiz-label' }, 'Your code has to pass these checks'), codeBlock(q.tests)];
    if (q.answered) return parts;
    return [...parts, el('div', { class: 'quiz-row' }, run,
      el('button', { type: 'button', class: 'ghost', onclick: () => { cm.setValue(q.starter); drafts.delete(q.id); } }, 'Start over'),
      el('button', { type: 'button', class: 'ghost', onclick: () => {
        if (confirm('See the solution? This question will count as missed.')) submit(q, { answer: cm.getValue(), passed: false, output: '' });
      } }, 'Show the solution'),
      el('span', { class: 'muted small' }, 'Shift + Enter runs the checks.')), result];
  }

  async function runChecks(q, cm, result, button) {
    if (busy) return;
    busy = true;
    button.disabled = true;
    result.replaceChildren(el('div', { class: 'muted small' }, 'Running your code and the checks… (the first time, Python takes a moment to load)'));
    const code = cm.getValue();
    try {
      const r = await py.run(`${code}\n\n${q.tests}`, 60000);
      if (!r.error) {
        busy = false;
        await submit(q, { answer: code, passed: true, output: r.output });
        return;
      }
      result.replaceChildren(el('div', { class: 'quiz-run-fail' }, '❌ Not yet: a check failed or the code has an error. Fix it and run the checks again.'),
        r.output ? el('pre', { class: 'out-text' }, r.output) : null, el('pre', { class: 'out-error' }, r.error));
    } catch (err) {
      result.replaceChildren(el('pre', { class: 'out-error' }, `Python couldn't run: ${err.message}`));
    } finally {
      busy = false;
      button.disabled = false;
    }
  }

  async function submit(q, body, waiting = null) {
    if (busy) return;
    busy = true;
    const card = main().querySelector('.quiz-card');
    card?.querySelectorAll('button, textarea').forEach((b) => { b.disabled = true; });
    if (waiting) card?.append(el('div', { class: 'muted small quiz-waiting' }, waiting));
    try {
      const updated = await api(`/api/quizzes/${quiz.id}/questions/${q.position}/answer`, { method: 'POST', body });
      onQuota(updated.quota);
      quiz = updated;
      drafts.delete(q.id);
      busy = false;
      go(current);
      refreshQuizzes();
    } catch (err) {
      busy = false;
      toast(err.message, true);
      if (err.status === 409) { openQuiz(quiz.id); return; }     // answered meanwhile (in another tab)
      renderQuestion();
    }
  }

  /** After a question is answered: right or not, why, where it comes from, and what to do next. */
  function reveal(q) {
    const box = el('div', { class: `quiz-reveal ${q.verdict}` }, el('div', { class: 'quiz-verdict' }, `${MARK[q.verdict]} ${VERDICT[q.verdict]}`));
    if (q.type === 'short') {
      if (q.feedback) box.append(md(q.feedback));
      box.append(el('div', { class: 'quiz-label' }, 'A full answer'), md(q.model_answer));
    } else if (q.type === 'output') {
      box.append(el('div', { class: 'quiz-compare' },
        el('div', {}, el('div', { class: 'quiz-label' }, 'Your prediction'), el('pre', { class: 'out-text' }, q.answer || '')),
        el('div', {}, el('div', { class: 'quiz-label' }, 'What it prints'), el('pre', { class: 'out-text' }, q.run_output || ''))));
    } else if (q.type === 'write') {
      if (q.verdict === 'correct') box.append(el('div', {}, 'Your code passes all the checks.'));
      box.append(el('details', { class: 'quiz-solution', open: q.verdict !== 'correct' },
        el('summary', {}, 'A model solution'), codeBlock(q.solution)));
    }
    if (q.explanation) box.append(md(q.explanation, 'quiz-explanation'));
    const sources = renderSources(q.sources || [], new Set((q.sources || []).map((s) => s.n)));
    if (sources) {
      sources.querySelector('.sources-title').textContent = 'Where this comes from';
      box.append(sources);
    }
    const code = q.type === 'output' ? q.code                    // a task: what passed (or the model solution), with its checks
      : q.type === 'write' ? `${q.verdict === 'correct' ? q.answer : q.solution}\n\n${q.tests}` : null;
    if (code && codeRunner) {
      box.append(el('button', { type: 'button', class: 'small quiz-practice', onclick: (ev) => codeRunner(code, ev.currentTarget) }, 'Open in Python practice'));
    }
    box.append(ratingBar({ id: q.id, rating: q.rating }, { url: `/api/quiz-questions/${q.id}/rating`, reasons: [] }));
    return box;
  }

  // A student can leave this question while its reply is streaming.
  const pendingChats = new Map();

  function questionChat(q) {
    const log = el('div', { class: 'quiz-chat-log', role: 'log', 'aria-label': 'Question discussion' });
    const input = el('textarea', { rows: 2, placeholder: 'Ask about your answer or the feedback…',
      'aria-label': 'Follow-up question' });
    const send = el('button', { class: 'primary', type: 'submit' }, 'Send');
    const form = el('form', { class: 'slide-chat-form', onsubmit: (ev) => {
      ev.preventDefault();
      ask(input.value.trim());
    } }, input, send);
    input.addEventListener('keydown', (ev) => {
      if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
        ev.preventDefault();
        form.requestSubmit();
      }
    });
    const prompts = [
      [q.verdict === 'correct' ? 'Why is this right?' : 'What did I miss?',
        q.verdict === 'correct' ? 'Why is my answer correct?' : 'What did I miss in my answer?'],
      ['Explain more simply', 'Can you explain the feedback in simpler terms?'],
      ['Give me a similar question', 'Give me a similar practice question. Let me try before showing the answer.'],
    ];
    const shortcuts = el('div', { class: 'quiz-actions' }, prompts.map(([label, message]) =>
      el('button', { type: 'button', class: 'small', onclick: () => ask(message) }, label)));
    const panel = el('details', { class: 'quiz-chat' },
      el('summary', {}, 'Ask AI about this question'), log, shortcuts, form,
      el('div', { class: 'muted small' }, 'Saved in Ask. Follow-ups and extra practice won’t change your score.'));
    let ready = false;
    let initialized = false;
    function enable(value) {
      ready = value;
      send.disabled = !value;
      shortcuts.querySelectorAll('button').forEach((b) => { b.disabled = !value; });
    }
    async function ask(message) {
      if (!ready || !message) return;
      enable(false);
      const draft = input.value;
      if (message === draft.trim()) input.value = '';
      const request = askInto(log, { message, quiz_question_id: q.id }, { scroller: log });
      pendingChats.set(q.id, request);
      log.classList.add('streaming');
      panel.scrollIntoView({ block: 'nearest' });
      try {
        const result = await request;
        onQuota(result.quota);
        if (!result.ok && !input.value) input.value = draft;
      } finally {
        log.classList.remove('streaming');
        pendingChats.delete(q.id);
        enable(true);
      }
    }
    enable(false);
    panel.addEventListener('toggle', async () => {
      if (!panel.open || initialized) return;
      initialized = true;
      log.textContent = 'Loading discussion…';
      try {
        await pendingChats.get(q.id);
        const history = await api(`/api/quiz-questions/${q.id}/chat`);
        log.replaceChildren();
        for (const m of history.messages) {
          if (m.role === 'user') addUserMessage(log, m.content);
          else finishAssistant(addAssistantMessage(log), m.content, m.sources, m.status, null, m);
        }
        log.scrollTop = log.scrollHeight;
        if (panel.open) panel.scrollIntoView({ block: 'nearest' });
        enable(true);
      } catch (err) {
        log.textContent = err.message + ' Close and reopen to retry.';
        initialized = false;
      }
    });
    return panel;
  }

  // ---------------------------------------------------------------- the end of a quiz

  function renderSummary() {
    editor = null;
    const missed = quiz.questions.filter((q) => q.verdict && q.verdict !== 'correct');
    const open = quiz.questions.filter((q) => !q.answered).length;
    const message = open ? `${open} question${open === 1 ? '' : 's'} still to answer.`
      : !missed.length ? 'All right. Well done! 🎉'
        : `Have another look at what ${missed.length === 1 ? 'this question is' : 'these questions are'} about, then try ${missed.length === 1 ? 'it' : 'them'} again.`;
    const rows = quiz.questions.map((q, i) => el('button', { type: 'button', class: 'quiz-sum-row', onclick: () => go(i) },
      el('span', { class: 'quiz-sum-mark', 'aria-label': q.verdict ? VERDICT[q.verdict] : 'Not answered' }, q.verdict ? MARK[q.verdict] : '·'),
      el('span', { class: 'quiz-sum-no' }, `${i + 1}.`), summaryNode(q)));
    const review = reviewSources(missed);
    const buttons = el('div', { class: 'quiz-row' },
      missed.length ? el('button', { type: 'button', class: 'primary', onclick: redo }, `Redo the ${missed.length === 1 ? 'one' : missed.length} you missed`) : null,
      el('button', { type: 'button', class: missed.length ? '' : 'primary', onclick: () => { scopeId = quiz.scope; kind = quiz.kind; startQuiz(); } }, `New ${KIND_LABEL[quiz.kind].toLowerCase()} quiz on ${quiz.scope_title}`),
      el('button', { type: 'button', class: 'ghost', onclick: () => { scopeId = quiz.scope; renderStart(); } }, 'Choose another quiz'));
    main().replaceChildren(el('div', { class: 'quiz-inner' },
      el('div', { class: 'quiz-top' }, el('div', { class: 'quiz-where' }, `${quiz.scope_title} · ${KIND_LABEL[quiz.kind]}${quiz.redo_of ? ' · redo' : ''}`), dots()),
      el('div', { class: 'card quiz-card quiz-summary' },
        el('div', { class: 'quiz-score' }, `${points(quiz.points)} / ${quiz.total}`),
        el('div', { class: 'quiz-score-label' }, open ? 'so far' : 'right'),
        el('p', {}, message),
        el('div', { class: 'quiz-sum-list' }, rows),
        review ? el('div', { class: 'quiz-review' }, el('h3', {}, 'What to review'), review) : null,
        buttons)));
    renderList();
  }

  /** A question in the list at the end: its first paragraph, formatted (formulas and all), cut at two lines by CSS;
      for "what does this print?", the code's first line that isn't an import. */
  function summaryNode(q) {
    const span = el('span', { class: 'quiz-sum-text md' });
    if (q.question || q.task) {
      span.innerHTML = renderMarkdown(q.question || q.task).trim().replace(/^<p>([\s\S]*?)<\/p>[\s\S]*$/, '$1');
    } else {
      const line = (q.code || '').split('\n').find((l) => l.trim() && !/^\s*(import|from)\s/.test(l)) || '';
      span.append('What does this print? ', el('code', {}, line.trim()));
    }
    return span;
  }

  /** The slides and notebook cells behind the missed questions, each once. */
  function reviewSources(missed) {
    const seen = new Set();
    const sources = [];
    for (const q of missed) {
      for (const s of q.sources || []) {
        const key = s.link ? JSON.stringify(s.link) : `${s.source}|${s.location}`;
        if (seen.has(key)) continue;
        seen.add(key);
        sources.push({ ...s, n: sources.length + 1 });
      }
    }
    if (!sources.length) return null;
    const box = renderSources(sources, new Set(sources.map((s) => s.n)));
    box?.querySelector('.sources-title')?.remove();
    return box;
  }

  async function redo() {
    if (busy) return;
    busy = true;
    try {
      const q = await api(`/api/quizzes/${quiz.id}/redo`, { method: 'POST' });
      busy = false;
      await show(q);
    } catch (err) {
      busy = false;
      toast(err.message, true);
    }
  }

  // ---------------------------------------------------------------- outside

  /** Show the start of a quiz on a topic (`id`: a folder of the course materials, or 'all'). */
  async function choose(id) {
    if (busy) return;
    await loaded;
    scopeId = scopes.some((s) => s.id === id) ? id : 'all';
    renderStart();
  }

  function start({ onQuota: quota = () => {}, scope: first = null } = {}) {
    onQuota = quota;
    fitList = resizableList($('#quiz-view'), 'aita-list-w:quiz', 420);
    renderBusy('Loading…', '');
    loaded = loadLists().then(() => {
      if (first) scopeId = first;
      renderStart();
      fitList();
    }).catch((err) => {
      main().replaceChildren(el('div', { class: 'quiz-inner' }, el('p', { class: 'error' }, err.message)));
    });
    return loaded;
  }

  /** "Week-08" -> "Week 8", as the topics on the left are named. */
  function topicName(folder) {
    if (!folder) return 'this';
    const last = folder.split('/').pop();
    const m = /^week[\s_-]*0*(\d+)$/i.exec(last);
    return m ? `Week ${m[1]}` : last.replace(/[-_]+/g, ' ');
  }

  return { start, choose, topicName };
})();
