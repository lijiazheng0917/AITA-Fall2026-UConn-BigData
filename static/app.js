'use strict';
/* Student page: sign in (student or TA/instructor), chat with the AI TA, lectures, Python practice, feedback. */

const state = {
  me: null,
  conversationId: null,
  streaming: false,
  practiceStarted: false,
  lecturesStarted: false,
  assignmentsStarted: false,
  quizStarted: false,
};

// ------------------------------------------------------------------ sign in

function setRole(role) {
  const staff = role === 'staff';
  $('#role-student').classList.toggle('active', !staff);
  $('#role-staff').classList.toggle('active', staff);
  $('#student-form').classList.toggle('hidden', staff);
  $('#staff-form').classList.toggle('hidden', !staff);
  $('#login-error').classList.add('hidden');
  (staff ? $('#login-password') : $('#login-no')).focus();
}

function showLoginError(message) {
  const box = $('#login-error');
  box.textContent = message;
  box.classList.remove('hidden');
}

async function submitLogin(ev, path, body) {
  ev.preventDefault();
  const button = ev.target.querySelector('button[type=submit]');
  button.disabled = true;
  try {
    state.me = await api(path, { method: 'POST', body });
    if (state.me.role === 'staff') {
      location.href = '/admin';
      return;
    }
    showApp();
  } catch (err) {
    showLoginError(err.message);
  } finally {
    button.disabled = false;
  }
}

/** Student sign-in: ID + password; the first time, the student chooses their password (typed twice). */
function setFirstTime(on) {
  $('#login-confirm-row').classList.toggle('hidden', !on);
  $('#login-confirm').required = on;
  $('#login-first').classList.toggle('hidden', !on);
  $('#login-first-hint').classList.toggle('hidden', on);
  $('#login-student-password').autocomplete = on ? 'new-password' : 'current-password';
  $('#student-submit').textContent = on ? 'Create password and sign in' : 'Sign in';
  if (!on) $('#login-confirm').value = '';
}

async function submitStudentLogin(ev) {
  ev.preventDefault();
  const button = $('#student-submit');
  const studentNo = $('#login-no').value;
  const password = $('#login-student-password').value;
  const firstTime = !$('#login-confirm-row').classList.contains('hidden');
  $('#login-error').classList.add('hidden');
  button.disabled = true;
  try {
    if (firstTime) {
      if (password !== $('#login-confirm').value) throw new Error('The two passwords don\'t match. Please type them again.');
      state.me = await api('/api/password/setup', { method: 'POST', body: { student_no: studentNo, password } });
      showApp();
      return;
    }
    const r = await api('/api/login', { method: 'POST', body: { student_no: studentNo, password } });
    if (r.needs_password) {
      setFirstTime(true);
      $('#login-first').textContent = 'Welcome! This is your first time signing in, so the password you typed will become '
        + 'your password. Type it again below to confirm (at least 8 characters).';
      $('#login-confirm').focus();
      return;
    }
    state.me = r;
    showApp();
  } catch (err) {
    showLoginError(err.message);
  } finally {
    button.disabled = false;
  }
}

function showLogin(config) {
  $('#app-view').classList.add('hidden');
  $('#login-view').classList.remove('hidden');
  // The course, with the school and term above it and what the site is below: "UConn · Fall 2026",
  // "Big Data Analytics", "AI Learning System" (all set in the admin page's Settings)
  $('#login-term').textContent = config.course_term || '';
  $('#login-term').classList.toggle('hidden', !config.course_term);
  $('#login-course').textContent = config.course_name || '';
  $('#login-site').textContent = config.site_name || '';
  document.title = [config.course_name, config.site_name].filter(Boolean).join(' · ');
  $('#login-no-label').textContent = config.id_label || 'Student ID';
  document.querySelectorAll('.id-label').forEach((n) => { n.textContent = config.id_label || 'Student ID'; });
  const params = new URLSearchParams(location.search);
  setRole(params.get('role') === 'staff' ? 'staff' : 'student');
}

// ------------------------------------------------------------------ app shell

/** The tabs sit in the middle of the bar, between the course and the student's name. When the name (or the budget)
    leaves no room for that, the tabs get a row of their own below, as on a smaller screen. */
function fitTopbar() {
  const bar = $('#app-view .topbar');
  bar.classList.remove('stacked');
  const spills = (group) => {                     // a part sticks out of its side (the right side grows leftwards)
    const box = group.getBoundingClientRect();
    return [...group.children].some((c) => {
      const r = c.getBoundingClientRect();
      return r.width > 0 && getComputedStyle(c).position === 'static' && (r.left < box.left - 1 || r.right > box.right + 1);
    });
  };
  bar.classList.toggle('stacked', [...bar.querySelectorAll('.topbar-left, .topbar-right')].some(spills));
}

function renderQuota() {
  const me = state.me;
  const box = $('#quota');
  if (!me || me.unlimited || !me.budget_visible) {
    box.classList.add('hidden');
    return;
  }
  box.classList.remove('hidden');
  const budget = Number(me.budget_usd) || 0;
  const remaining = Number(me.remaining_usd) || 0;
  $('#quota-text').textContent = `Budget left: ${money(remaining)} of ${money(budget)}`;
  $('#quota-fill').style.width = budget > 0 ? `${Math.min(100, (remaining / budget) * 100)}%` : '0%';
  box.classList.toggle('empty', remaining <= 0);
  box.classList.toggle('low', remaining > 0 && budget > 0 && remaining / budget < 0.2);
  fitTopbar();
}

function applyQuota(quota) {
  if (quota && state.me) {
    Object.assign(state.me, quota);
    renderQuota();
  }
}

function userKey() {
  return state.me.student_no || 'staff';
}

function showStudentNotice() {
  const text = state.me.student_notice?.trim();
  if (!text) return;
  const key = `aita-notice-${state.me.course_term}-${userKey()}`;
  try {
    if (localStorage.getItem(key) === text) return;
  } catch { /* Storage may be disabled. The dialog still works. */ }
  const dialog = $('#student-notice');
  const [title, ...body] = text.split('\n');
  $('#notice-title').textContent = title;
  $('#notice-body').innerHTML = renderMarkdown(body.join('\n').trim());
  const dismiss = () => {
    try { localStorage.setItem(key, text); } catch { /* optional */ }
  };
  dialog.onsubmit = dismiss;
  dialog.oncancel = dismiss;
  dialog.showModal();
}

function showApp() {
  const me = state.me;
  $('#login-view').classList.add('hidden');
  $('#app-view').classList.remove('hidden');
  $('#course-title').textContent = me.course_name || '';
  $('#course-term').textContent = me.course_term || '';                // "UConn · Fall 2026" above the course name
  $('#course-term').classList.toggle('hidden', !me.course_term);
  document.title = [me.course_name, me.site_name || 'AI TA'].filter(Boolean).join(' · ');
  const student = me.role === 'student';
  $('#user-label').textContent = student ? me.name : 'Course staff (testing, no budget)';
  $('#user-avatar').textContent = student ? initials(me.name) : '';
  $('#user-avatar').classList.toggle('hidden', !student);
  $('#user-name').disabled = !student;
  $('#admin-link').classList.toggle('hidden', me.role !== 'staff');
  $('#feedback-btn').classList.toggle('hidden', me.role !== 'student');
  renderQuota();
  fitTopbar();
  loadConversations();
  showWelcome();
  const view = (location.hash || '').slice(1);
  if (['lectures', 'assignments', 'practice', 'quiz'].includes(view) || (view === 'profile' && student)) switchView(view);
  if (student) showStudentNotice();
}

function switchView(view) {
  document.querySelectorAll('.tabs button').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  $('#chat-view').classList.toggle('hidden', view !== 'chat');
  $('#lectures-view').classList.toggle('hidden', view !== 'lectures');
  $('#assignments-view').classList.toggle('hidden', view !== 'assignments');
  $('#practice-view').classList.toggle('hidden', view !== 'practice');
  $('#quiz-view').classList.toggle('hidden', view !== 'quiz');
  $('#profile-view').classList.toggle('hidden', view !== 'profile');
  $('#toggle-sidebar').classList.toggle('hidden', view !== 'chat');
  history.replaceState(null, '', view === 'chat' ? location.pathname : `#${view}`);
  if (view === 'practice' && !state.practiceStarted) {
    state.practiceStarted = true;
    Practice.start({ storageKey: `aita-practice-${userKey()}`, onQuota: applyQuota });
  }
  if (view === 'lectures' && !state.lecturesStarted) {
    state.lecturesStarted = true;
    Lectures.start({ storageKey: `aita-lectures-${userKey()}`, onQuota: applyQuota });
  }
  if (view === 'assignments' && !state.assignmentsStarted) {
    state.assignmentsStarted = true;
    Assignments.start({ onQuota: applyQuota, openId: state.openAssignment });
  }
  if (view === 'quiz' && !state.quizStarted) {
    state.quizStarted = true;
    Quiz.start({ onQuota: applyQuota, scope: state.quizScope });
  }
  if (view === 'profile') Profile.show();
  if (view === 'chat') $('#chat-input').focus();
}

/** "JD" for "Jane Doe" (and "Doe, Jane"). */
function initials(name) {
  const words = String(name || '').replace(',', ' ').trim().split(/\s+/).filter(Boolean);
  if (String(name).includes(',') && words.length > 1) words.push(words.shift());
  return ((words[0] || '?')[0] + (words.length > 1 ? words[words.length - 1][0] : '')).toUpperCase();
}

/** Called from the student's page: show one homework in the Assignments tab. */
window.openAssignment = function openAssignment(id) {
  if (state.assignmentsStarted) {
    switchView('assignments');
    Assignments.open(id);
  } else {
    state.openAssignment = id;
    switchView('assignments');
  }
};

/** "Quiz me on Week 8" in Lectures: a quiz on that week's slides and notebooks. */
window.quizMe = function quizMe(scope) {
  if (state.quizStarted) {
    switchView('quiz');
    Quiz.choose(scope);
  } else {
    state.quizScope = scope;
    switchView('quiz');
  }
};

/** Called from the assignments view: load a handout or submission into the practice area. */
window.openInPractice = function openInPractice(notebook) {
  switchView('practice');
  Practice.openNotebookData(notebook);
};

// ------------------------------------------------------------------ conversations

async function loadConversations() {
  const list = $('#conv-list');
  try {
    const items = await api('/api/conversations');
    list.replaceChildren(...items.map((c) => el('button', {
      type: 'button', class: 'conv-item' + (c.id === state.conversationId ? ' active' : ''),
      onclick: () => openConversation(c.id),
    }, c.title || '(untitled)', el('span', { class: 'time' }, formatTime(c.updated_at)))));
    if (!items.length) list.replaceChildren(el('div', { class: 'muted small' }, 'No conversations yet'));
  } catch (err) {
    if (err.status === 401) return logoutToLogin();
    list.replaceChildren(el('div', { class: 'error small' }, err.message));
  }
}

function messagesBox() { return $('#messages-inner'); }

/** Example questions for the welcome card, using the student's own homework and the latest lecture when known. */
function exampleQuestions() {
  const ex = state.examples || {};
  const hw = ex.homework || 'my homework';
  return [
    `Why did I lose points on ${hw}?`,
    ex.deck ? `I don't understand the "${ex.deck}" lecture. Can you explain the main ideas?`
      : 'I don\'t understand this week\'s lecture. Can you explain the main ideas?',
    'Can you help me review for the exam? What should I know about overfitting?',
  ];
}

function examplesList() {
  return el('ul', { class: 'examples' }, exampleQuestions().map((q) => el('li', {},
    el('button', { type: 'button', class: 'example-q', title: 'Put this question in the box below', onclick: () => {
      const input = $('#chat-input');
      input.value = q;
      autosize(input);
      input.focus();
      input.setSelectionRange(input.value.length, input.value.length);
    } }, q))));
}

/** Once: which homework the student submitted, and the latest lecture, to make the examples concrete. */
async function loadExampleTopics() {
  if (state.examples) return;
  state.examples = {};
  try {
    const [assignments, decks] = await Promise.all([api('/api/assignments'), api('/api/lectures')]);
    const homework = assignments.filter((a) => a.kind === 'homework' && a.submitted);
    if (homework.length) state.examples.homework = homework[homework.length - 1].title;
    if (decks.length) state.examples.deck = decks[decks.length - 1].title;
  } catch { /* the general examples are fine */ }
  const list = document.querySelector('.welcome .examples');
  if (list) list.replaceWith(examplesList());
}

/** The course staff's note under the examples (Settings), e.g. what the AI can and can't see; none if it's empty. */
function welcomeNote() {
  const text = (state.me.welcome_note || '').trim();
  if (!text) return null;
  const box = el('div', { class: 'welcome-note md' });
  box.innerHTML = renderMarkdown(text);
  return box;
}

function showWelcome() {
  state.conversationId = null;
  const course = state.me.course_name || 'this course';
  messagesBox().replaceChildren(el('div', { class: 'card welcome' },
    el('h2', {}, `Hi! I'm the AI TA for ${course}.`),
    el('div', {}, 'You can ask me about your homework, the lectures, your code, or anything else in the course. For example:'),
    examplesList(),
    welcomeNote(),
    el('div', { class: 'muted small', style: 'margin-top:8px' },
      'Click an example to start with it. Click the [1], [2] marks in an answer to see the course material it comes from. '
      + 'To go through the slides page by page, open "Lectures". To test yourself before the exam, try "Quiz me".')));
  document.querySelectorAll('.conv-item').forEach((b) => b.classList.remove('active'));
  loadExampleTopics();
}

async function openConversation(id) {
  if (state.streaming) return;
  try {
    const conv = await api(`/api/conversations/${id}`);
    state.conversationId = conv.id;
    const box = messagesBox();
    box.replaceChildren();
    for (const m of conv.messages) {
      if (m.role === 'user') addUserMessage(box, m.content);
      else finishAssistant(addAssistantMessage(box), m.content, m.sources, m.status, null, m);
    }
    $('#messages').scrollTop = $('#messages').scrollHeight;
    loadConversations();
    $('#sidebar').classList.remove('open');
  } catch (err) {
    toast(err.message, true);
  }
}

function autosize(textarea) {
  textarea.style.height = 'auto';
  textarea.style.height = Math.min(textarea.scrollHeight, 220) + 'px';
}

async function sendMessage(text, attached = []) {
  if (state.streaming || !text.trim()) return;
  state.streaming = true;
  $('#send-btn').disabled = true;
  if (messagesBox().querySelector('.welcome')) messagesBox().replaceChildren();
  const result = await askInto(messagesBox(), { message: text, conversation_id: state.conversationId, attachments: attached }, {
    scroller: $('#messages'),
    onSettled: () => { state.streaming = false; $('#send-btn').disabled = false; },
  });
  if (result.status === 401) return logoutToLogin();
  if (result.status === 402) refreshMe();
  if (result.conversationId) state.conversationId = result.conversationId;
  applyQuota(result.quota);
  loadConversations();
}

async function refreshMe() {
  try {
    const me = await api('/api/me');
    if (!me.role) return logoutToLogin();
    state.me = me;
    renderQuota();
  } catch { /* ignore */ }
}

// ------------------------------------------------------------------ feedback & sign out

function openFeedback() {
  $('#feedback-text').value = '';
  $('#feedback-anon').checked = false;
  $('#feedback-modal').classList.remove('hidden');
  $('#feedback-text').focus();
}

async function submitFeedback(ev) {
  ev.preventDefault();
  const content = $('#feedback-text').value.trim();
  if (!content) return;
  try {
    await api('/api/feedback', { method: 'POST', body: { content, anonymous: $('#feedback-anon').checked } });
    $('#feedback-modal').classList.add('hidden');
    toast('Thanks for your feedback! The course staff will read it.');
  } catch (err) {
    toast(err.message, true);
  }
}

function logoutToLogin() {
  location.href = '/';
}

async function logout() {
  if (state.practiceStarted) await Practice.flush();   // a notebook change from the last second is saved first
  try { await api('/api/logout', { method: 'POST' }); } catch { /* ignore */ }
  logoutToLogin();
}

// ------------------------------------------------------------------ wiring

async function init() {
  $('#role-student').addEventListener('click', () => setRole('student'));
  $('#role-staff').addEventListener('click', () => setRole('staff'));
  $('#student-form').addEventListener('submit', submitStudentLogin);
  $('#login-no').addEventListener('input', () => setFirstTime(false));      // a different ID: start over
  $('#staff-form').addEventListener('submit', (ev) => submitLogin(ev, '/api/staff/login', {
    password: $('#login-password').value,
  }));

  document.querySelectorAll('.tabs button').forEach((b) => b.addEventListener('click', () => switchView(b.dataset.view)));
  $('#new-chat').addEventListener('click', () => {
    if (state.streaming) return;
    showWelcome();
    $('#sidebar').classList.remove('open');
    $('#chat-input').focus();
  });
  $('#toggle-sidebar').addEventListener('click', () => $('#sidebar').classList.toggle('open'));
  resizableList($('#chat-view'), 'aita-list-w:chat', 420);
  // "Try it" on a Python code block in an answer: the code goes into Python practice, below the selected cell
  setCodeRunner((code, from) => {
    if (!from?.closest('#practice-view')) switchView('practice');
    Practice.insertCode(code);
  });
  // A cited source opens where it is: a slide in Lectures, notebook cells in Python practice, homework, feedback or
  // an exam question in Assignments. Following one from a page's own chat panel keeps that chat.
  setLinkOpener((link, from) => {
    const inside = (view) => !!from?.closest(`#${view}-view`);
    if (link.type === 'slide') {
      if (!inside('lectures')) switchView('lectures');
      Lectures.openSlide(link.deck, link.page, { keepChat: inside('lectures') });
    } else if (link.type === 'notebook' || link.type === 'practice') {
      if (!inside('practice')) switchView('practice');
      Practice.reveal(link, { keepChat: inside('practice') });
    } else if (link.type === 'assignment') {
      if (!inside('assignments')) {
        state.openAssignment = link.id;           // opened first if Assignments hasn't been opened yet
        switchView('assignments');
      }
      Assignments.reveal(link);
    }
  });
  // A panel that opens over the page on a small screen starts below the top bar, however many rows it wraps to
  const topbar = $('#app-view .topbar');
  new ResizeObserver(() => {
    fitTopbar();
    document.documentElement.style.setProperty('--topbar-h', `${topbar.offsetHeight}px`);
  }).observe(topbar);
  $('#logout-btn').addEventListener('click', logout);
  $('#feedback-btn').addEventListener('click', openFeedback);
  $('#feedback-cancel').addEventListener('click', () => $('#feedback-modal').classList.add('hidden'));
  $('#feedback-modal').addEventListener('click', (ev) => { if (ev.target.id === 'feedback-modal') ev.target.classList.add('hidden'); });
  $('#feedback-form').addEventListener('submit', submitFeedback);
  $('#user-name').addEventListener('click', () => switchView('profile'));

  const input = $('#chat-input');
  const attach = attachmentBox($('#chat-form'), input);
  $('#chat-form').insertBefore(attach.button, input);
  input.addEventListener('input', () => autosize(input));
  input.addEventListener('keydown', (ev) => {
    if (ev.key === 'Enter' && !ev.shiftKey && !ev.isComposing) {
      ev.preventDefault();
      $('#chat-form').requestSubmit();
    }
  });
  $('#chat-form').addEventListener('submit', (ev) => {
    ev.preventDefault();
    const text = input.value.trim();
    if (!text || state.streaming) return;
    input.value = '';
    autosize(input);
    sendMessage(text, attach.take());
  });

  let config = { course_name: '' };
  try { config = await api('/api/config'); } catch { /* keep defaults */ }
  try {
    state.me = await api('/api/me');
    if (state.me.role) showApp();
    else showLogin(config);
  } catch (err) {
    if (err.status === 401 || err.status === 403) {
      showLogin(config);
      if (err.status === 403) showLoginError(err.message);
    } else {
      document.body.replaceChildren(el('p', { class: 'error', style: 'padding:24px' }, `The page failed to load: ${err.message}`));
    }
  }
}

init();
