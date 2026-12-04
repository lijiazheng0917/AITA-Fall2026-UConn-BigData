'use strict';
/* Student page: sign in (student or TA/instructor), chat with the AI TA, feedback, Python practice. */

const state = {
  me: null,
  conversationId: null,
  streaming: false,
  practiceStarted: false,
};

// ------------------------------------------------------------------ sign in

function setRole(role) {
  const staff = role === 'staff';
  $('#role-student').classList.toggle('active', !staff);
  $('#role-staff').classList.toggle('active', staff);
  $('#student-form').classList.toggle('hidden', staff);
  $('#staff-form').classList.toggle('hidden', !staff);
  $('#login-error').classList.add('hidden');
  (staff ? $('#login-password') : $('#login-name')).focus();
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

function showLogin(config) {
  $('#app-view').classList.add('hidden');
  $('#login-view').classList.remove('hidden');
  $('#login-course').textContent = config.course_name || '';
  $('#login-no-label').textContent = config.id_label || 'Student ID';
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

function showApp() {
  const me = state.me;
  $('#login-view').classList.add('hidden');
  $('#app-view').classList.remove('hidden');
  $('#course-title').textContent = me.course_name || '';
  document.title = `${me.course_name || ''} · AI TA`;
  $('#user-name').textContent = me.role === 'staff' ? 'Course staff (testing, no budget)' : me.name;
  $('#admin-link').classList.toggle('hidden', me.role !== 'staff');
  $('#feedback-btn').classList.toggle('hidden', me.role !== 'student');
  renderQuota();
  loadConversations();
  showWelcome();
}

function switchView(view) {
  document.querySelectorAll('.tabs button').forEach((b) => b.classList.toggle('active', b.dataset.view === view));
  $('#chat-view').classList.toggle('hidden', view !== 'chat');
  $('#practice-view').classList.toggle('hidden', view !== 'practice');
  $('#toggle-sidebar').classList.toggle('hidden', view !== 'chat');
  if (view === 'practice' && !state.practiceStarted) {
    state.practiceStarted = true;
    Practice.start({ storageKey: `aita-practice-${state.me.student_no || 'staff'}` });
  }
  if (view === 'chat') $('#chat-input').focus();
}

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
    el('div', { class: 'muted small', style: 'margin-top:8px' }, 'Click the [1], [2] marks in an answer to see the course material it comes from.')));
  document.querySelectorAll('.conv-item').forEach((b) => b.classList.remove('active'));
}

async function openConversation(id) {
  if (state.streaming) return;
  try {
    const conv = await api(`/api/conversations/${id}`);
    state.conversationId = conv.id;
    messagesBox().replaceChildren();
    for (const m of conv.messages) {
      if (m.role === 'user') addUserMessage(m.content);
      else finishAssistant(addAssistantMessage(), m.content, m.sources, m.status, null);
    }
    scrollToBottom(true);
    loadConversations();
    $('#sidebar').classList.remove('open');
  } catch (err) {
    toast(err.message, true);
  }
}

// ------------------------------------------------------------------ messages

function addUserMessage(text) {
  if (messagesBox().querySelector('.welcome')) messagesBox().replaceChildren();
  const node = el('div', { class: 'msg user' }, el('div', { class: 'bubble' }, text));
  messagesBox().append(node);
  return node;
}

function addAssistantMessage() {
  const body = el('div', { class: 'md' }, el('div', { class: 'typing' }, el('span'), el('span'), el('span')));
  const bubble = el('div', { class: 'bubble' }, body);
  messagesBox().append(el('div', { class: 'msg assistant' }, bubble));
  return body;
}

function finishAssistant(body, text, sources, status, error) {
  if (text) renderAnswer(body, text, sources);
  else body.replaceChildren();
  const bubble = body.parentElement;
  if (status === 'truncated') bubble.append(el('div', { class: 'note muted' }, '(The answer hit the length limit and was cut off.)'));
  if (error) bubble.append(el('div', { class: 'note error' }, error));
  else if (status === 'error' && !text) bubble.append(el('div', { class: 'note error' }, 'This answer failed.'));
}

function nearBottom() {
  const box = $('#messages');
  return box.scrollHeight - box.scrollTop - box.clientHeight < 120;
}

function scrollToBottom(force = false) {
  const box = $('#messages');
  if (force || nearBottom()) box.scrollTop = box.scrollHeight;
}

function autosize(textarea) {
  textarea.style.height = 'auto';
  textarea.style.height = Math.min(textarea.scrollHeight, 220) + 'px';
}

async function sendMessage(text) {
  if (state.streaming || !text.trim()) return;
  state.streaming = true;
  $('#send-btn').disabled = true;
  addUserMessage(text);
  const body = addAssistantMessage();
  scrollToBottom(true);

  let answer = '';
  let sources = [];
  let renderPending = false;
  const renderSoon = () => {
    if (renderPending) return;
    renderPending = true;
    requestAnimationFrame(() => {
      renderPending = false;
      const stick = nearBottom();
      body.innerHTML = renderMarkdown(answer);
      if (stick) scrollToBottom(true);
    });
  };

  try {
    const resp = await fetch('/api/chat', {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ message: text, conversation_id: state.conversationId }),
    });
    if (!resp.ok) {
      let data = null;
      try { data = await resp.json(); } catch { /* not JSON */ }
      if (resp.status === 401) return logoutToLogin();
      finishAssistant(body, '', [], 'error', errorMessage(data, resp.status));
      if (resp.status === 402) refreshMe();
      return;
    }
    const reader = resp.body.getReader();
    const decoder = new TextDecoder();
    let buffer = '';
    let finished = false;
    while (!finished) {
      const { value, done } = await reader.read();
      if (done) break;
      buffer += decoder.decode(value, { stream: true });
      let cut;
      while ((cut = buffer.indexOf('\n\n')) >= 0) {
        const block = buffer.slice(0, cut);
        buffer = buffer.slice(cut + 2);
        for (const line of block.split('\n')) {
          if (!line.startsWith('data: ')) continue;
          const ev = JSON.parse(line.slice(6));
          if (ev.type === 'meta') {
            sources = ev.sources || [];
            if (!state.conversationId) state.conversationId = ev.conversation_id;
          } else if (ev.type === 'delta') {
            answer += ev.text;
            renderSoon();
          } else if (ev.type === 'done') {
            finished = true;
            finishAssistant(body, answer, sources, ev.status, ev.error);
            if (ev.quota && state.me) {
              Object.assign(state.me, ev.quota);
              renderQuota();
            }
          }
        }
      }
    }
    if (!finished) finishAssistant(body, answer, sources, 'error', 'The connection dropped. Reload the page to see the full answer.');
    loadConversations();
  } catch (err) {
    finishAssistant(body, answer, sources, 'error', 'Network error. Please try again.');
  } finally {
    state.streaming = false;
    $('#send-btn').disabled = false;
    scrollToBottom();
  }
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
  $('#student-form').addEventListener('submit', (ev) => submitLogin(ev, '/api/login', {
    name: $('#login-name').value, student_no: $('#login-no').value,
  }));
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
