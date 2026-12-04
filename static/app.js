'use strict';
/* Student page: sign in (student or TA/instructor), chat with the AI TA, lectures, Python practice, feedback. */

const state = {
  me: null,
  conversationId: null,
  streaming: false,
  practiceStarted: false,
  lecturesStarted: false,
  assignmentsStarted: false,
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

async function submitPasswordChange(ev) {
  ev.preventDefault();
  const error = $('#pw-error');
  error.classList.add('hidden');
  const next = $('#pw-new').value;
  if (next !== $('#pw-confirm').value) {
    error.textContent = 'The two new passwords don\'t match.';
    error.classList.remove('hidden');
    return;
  }
  try {
    await api('/api/password/change', { method: 'POST', body: { current_password: $('#pw-current').value, new_password: next } });
    $('#password-modal').classList.add('hidden');
    toast('Password changed');
  } catch (err) {
    if (err.status === 401) return logoutToLogin();
    error.textContent = err.message;
    error.classList.remove('hidden');
  }
}

function openPasswordChange() {
  $('#password-form').reset();
  $('#pw-error').classList.add('hidden');
  $('#password-modal').classList.remove('hidden');
  $('#pw-current').focus();
}

function showLogin(config) {
  $('#app-view').classList.add('hidden');
  $('#login-view').classList.remove('hidden');
  $('#login-course').textContent = config.course_name || '';
  $('#login-no-label').textContent = config.id_label || 'Student ID';
  document.querySelectorAll('.id-label').forEach((n) => { n.textContent = config.id_label || 'Student ID'; });
  const params = new URLSearchParams(location.search);
  setRole(params.get('role') === 'staff' ? 'staff' : 'student');
}

// ------------------------------------------------------------------ app shell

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

function showApp() {
  const me = state.me;
  $('#login-view').classList.add('hidden');
  $('#app-view').classList.remove('hidden');
  $('#course-title').textContent = me.course_name || '';
  document.title = `${me.course_name || ''} · AI TA`;
  $('#user-name').textContent = me.role === 'staff' ? 'Course staff (testing, no budget)' : me.name;
  $('#admin-link').classList.toggle('hidden', me.role !== 'staff');
  $('#feedback-btn').classList.toggle('hidden', me.role !== 'student');
  $('#password-btn').classList.toggle('hidden', me.role !== 'student');
  renderQuota();
  loadConversations();
  showWelcome();
  const view = (location.hash || '').slice(1);
  if (['lectures', 'assignments', 'practice'].includes(view)) switchView(view);
}

function switchView(view) {
  document.querySelectorAll('.tabs button').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  $('#chat-view').classList.toggle('hidden', view !== 'chat');
  $('#lectures-view').classList.toggle('hidden', view !== 'lectures');
  $('#assignments-view').classList.toggle('hidden', view !== 'assignments');
  $('#practice-view').classList.toggle('hidden', view !== 'practice');
  $('#toggle-sidebar').classList.toggle('hidden', view !== 'chat');
  history.replaceState(null, '', view === 'chat' ? location.pathname : `#${view}`);
  if (view === 'practice' && !state.practiceStarted) {
    state.practiceStarted = true;
    Practice.start({ storageKey: `aita-practice-${userKey()}` });
  }
  if (view === 'lectures' && !state.lecturesStarted) {
    state.lecturesStarted = true;
    Lectures.start({ storageKey: `aita-lectures-${userKey()}`, onQuota: applyQuota });
  }
  if (view === 'assignments' && !state.assignmentsStarted) {
    state.assignmentsStarted = true;
    Assignments.start({ onQuota: applyQuota });
  }
  if (view === 'chat') $('#chat-input').focus();
}

/** Called from the assignments view: load a handout or submission into the practice area. */
window.openInPractice = function openInPractice(notebook) {
  switchView('practice');
  Practice.openNotebookData(notebook);
};

/** Called from the practice area: put code + output into the chat box. */
window.askTutor = function askTutor(text) {
  switchView('chat');
  const input = $('#chat-input');
  input.value = text;
  autosize(input);
  input.focus();
  input.setSelectionRange(input.value.length, input.value.length);
  toast('Your code and output are in the message box. Add your question and send.');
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

function showWelcome() {
  state.conversationId = null;
  const course = state.me.course_name || 'this course';
  messagesBox().replaceChildren(el('div', { class: 'card welcome' },
    el('h2', {}, `Hi! I'm the AI TA for ${course}.`),
    el('div', {}, 'You can ask me about:'),
    el('ul', {},
      el('li', {}, 'a concept from class you didn\'t quite get'),
      el('li', {}, 'where you\'re stuck on an assignment (I\'ll give hints, not answers)'),
      el('li', {}, 'an error in your code you don\'t understand'),
      el('li', {}, 'reviewing a topic before an exam')),
    el('div', { class: 'muted small', style: 'margin-top:8px' },
      'Click the [1], [2] marks in an answer to see the course material it comes from. '
      + 'To go through the slides page by page, open "Lectures".')));
  document.querySelectorAll('.conv-item').forEach((b) => b.classList.remove('active'));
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
      else finishAssistant(addAssistantMessage(box), m.content, m.sources, m.status, null);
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

async function sendMessage(text) {
  if (state.streaming || !text.trim()) return;
  state.streaming = true;
  $('#send-btn').disabled = true;
  if (messagesBox().querySelector('.welcome')) messagesBox().replaceChildren();
  const result = await askInto(messagesBox(), { message: text, conversation_id: state.conversationId }, {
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
  $('#logout-btn').addEventListener('click', logout);
  $('#feedback-btn').addEventListener('click', openFeedback);
  $('#feedback-cancel').addEventListener('click', () => $('#feedback-modal').classList.add('hidden'));
  $('#feedback-modal').addEventListener('click', (ev) => { if (ev.target.id === 'feedback-modal') ev.target.classList.add('hidden'); });
  $('#feedback-form').addEventListener('submit', submitFeedback);
  $('#password-btn').addEventListener('click', openPasswordChange);
  $('#pw-cancel').addEventListener('click', () => $('#password-modal').classList.add('hidden'));
  $('#password-modal').addEventListener('click', (ev) => { if (ev.target.id === 'password-modal') ev.target.classList.add('hidden'); });
  $('#password-form').addEventListener('submit', submitPasswordChange);

  const input = $('#chat-input');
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
    sendMessage(text);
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
