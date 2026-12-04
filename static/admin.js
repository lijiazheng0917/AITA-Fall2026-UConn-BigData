'use strict';
/* TA / instructor admin page. */

const TAB_RENDERERS = {};
let currentTab = 'overview';
let pollTimer = null;
let importNotes = [];
const convState = { offset: 0, studentId: null, studentName: null };

function content() { return $('#admin-content'); }

function panel(title, ...children) {
  return el('section', { class: 'card panel' }, title ? el('h2', {}, title) : null, ...children);
}

async function call(path, options) {
  try {
    return await api(path, options);
  } catch (err) {
    if (err.status === 401) location.href = '/?role=staff';
    throw err;
  }
}

async function showTab(name) {
  currentTab = name;
  clearTimeout(pollTimer);
  document.querySelectorAll('#admin-tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === name));
  history.replaceState(null, '', '#' + name);
  content().replaceChildren(el('div', { class: 'muted' }, 'Loading…'));
  try {
    await TAB_RENDERERS[name]();
  } catch (err) {
    if (err.status !== 401) content().replaceChildren(panel('Something went wrong', el('p', { class: 'error' }, err.message)));
  }
}

// ================================================================== overview

TAB_RENDERERS.overview = async function renderOverview() {
  const d = await call('/api/admin/overview');
  const warnings = [];
  if (!d.api_key_configured) warnings.push('OPENROUTER_API_KEY is not set, so the chat runs in demo mode and students only see sample answers.');
  if (!d.students) warnings.push('No roster yet, so students can\'t sign in. Import one under "Students & budgets".');
  if (!d.index.chunks && !d.index.building) warnings.push('No course materials yet, so the AI has nothing to cite. Upload them under "Materials".');
  for (const w of d.index.warnings || []) warnings.push(w);

  const stats = [
    ['Students', d.students],
    ['Students who used it', d.active_students],
    ['Student questions', d.questions],
    ['Student spending', money(d.student_cost_usd, 4)],
    ['Staff testing spending', money(d.staff_cost_usd, 4)],
    ['Slide notes (one-time)', money(d.notes_cost_usd, 4)],
    ['Sum of all budgets', money(d.total_budget_usd)],
    ['Feedback received', d.feedback],
  ];
  const key = d.openrouter_key;
  const keyLines = [];
  if (key && !key.error) {
    keyLines.push(`This key has used ${money(key.usage, 4)} in total.`);
    if (key.limit !== null && key.limit !== undefined) {
      keyLines.push(`Key spending limit: ${money(key.limit)}, ${money(key.limit_remaining)} left.`);
    } else {
      keyLines.push('This key has no spending limit. Setting one on the OpenRouter website is a good last line of defense.');
    }
  } else if (key && key.error) {
    keyLines.push(`Couldn't read the OpenRouter key info: ${key.error}`);
  }

  content().replaceChildren(
    panel('Overview',
      warnings.length ? el('ul', { class: 'warn' }, warnings.map((w) => el('li', {}, w))) : null,
      el('div', { class: 'stat-grid', style: 'margin-top:12px' }, stats.map(([label, value]) =>
        el('div', { class: 'card stat' }, el('div', { class: 'label' }, label), el('div', { class: 'value' }, String(value)))))),
    panel('AI service',
      el('p', {}, `Current model: ${d.model}`),
      ...keyLines.map((t) => el('p', { class: 'muted' }, t)),
      el('p', { class: 'muted small' }, '"Sum of all budgets" is the most students can spend in total. Staff testing doesn\'t use any student\'s budget, but it does count toward the real OpenRouter bill.')),
  );
};

// ================================================================== students

function downloadTemplate() {
  const csv = 'Name,Student ID,Budget\nJane Doe,1234567,2\nJohn Smith,7654321,\n';
  const a = el('a', { href: URL.createObjectURL(new Blob([csv], { type: 'text/csv' })), download: 'roster-template.csv' });
  document.body.append(a);
  a.click();
  a.remove();
}

TAB_RENDERERS.students = async function renderStudents() {
  const data = await call('/api/admin/students');
  const defaultBudget = data.default_budget_usd;
  const idLabel = data.id_label || 'Student ID';

  // --- import
  const fileInput = el('input', { type: 'file', accept: '.csv,.xlsx,.xlsm,.txt' });
  const importBtn = el('button', { type: 'button', class: 'primary' }, 'Import roster');
  importBtn.addEventListener('click', async () => {
    if (!fileInput.files.length) return toast('Choose a roster file first', true);
    const form = new FormData();
    form.append('file', fileInput.files[0]);
    importBtn.disabled = true;
    try {
      const r = await call('/api/admin/students/import', { method: 'POST', form });
      importNotes = [`Import finished: ${r.added} added, ${r.updated} updated.`, ...r.messages];
      await TAB_RENDERERS.students();
    } catch (err) {
      toast(err.message, true);
    } finally {
      importBtn.disabled = false;
    }
  });
  const importPanel = panel('Import roster',
    el('p', { class: 'muted small' },
      `Excel (.xlsx) or CSV with a name column (or First Name + Last Name) and an ID column ("${idLabel}", "Student ID" or "NetID"); Canvas gradebook exports work too. `
      + `The ID is what students type in the "${idLabel}" box to sign in. `
      + `An optional "Budget" column (USD) sets individual budgets; everyone else gets the default of ${money(defaultBudget)} (change it in Settings). `
      + `Importing again updates students by ID and never deletes anyone.`),
    el('div', { class: 'form-row' }, fileInput, importBtn, el('button', { type: 'button', class: 'ghost', onclick: downloadTemplate }, 'Download template')),
    importNotes.length ? el('ul', { class: 'warn', style: 'margin-top:10px' }, importNotes.map((n) => el('li', {}, n))) : null);

  // --- bulk budget
  const amount = el('input', { type: 'number', min: '0', step: '0.5', placeholder: 'Amount (USD)', style: 'width:150px' });
  const bulk = async (mode) => {
    const v = parseFloat(amount.value);
    if (isNaN(v) || (mode === 'set' && v < 0)) return toast('Enter a valid amount', true);
    const text = mode === 'set' ? `Set every student's budget to ${money(v)}?` : `Add ${money(v)} to every student's budget?`;
    if (!confirm(text)) return;
    try {
      const r = await call('/api/admin/students/bulk-budget', { method: 'POST', body: { mode, amount: v } });
      toast(`Updated ${r.updated} students`);
      await TAB_RENDERERS.students();
    } catch (err) { toast(err.message, true); }
  };
  const bulkPanel = panel('Adjust budgets for everyone',
    el('p', { class: 'muted small' }, 'A budget is the most each student can spend, in USD; each question deducts its actual cost. Whether students see their remaining budget is set under Settings (off by default). Python practice is free.'),
    el('div', { class: 'form-row' }, amount,
      el('button', { type: 'button', onclick: () => bulk('set') }, 'Set everyone to this amount'),
      el('button', { type: 'button', onclick: () => bulk('add') }, 'Add this amount to everyone')));

  // --- add one
  const nameIn = el('input', { placeholder: 'Name' });
  const noIn = el('input', { placeholder: idLabel });
  const budgetIn = el('input', { type: 'number', min: '0', step: '0.5', placeholder: `Blank = default ${money(defaultBudget)}` });
  const addBtn = el('button', { type: 'button', class: 'primary' }, 'Add');
  addBtn.addEventListener('click', async () => {
    const budget = budgetIn.value === '' ? null : parseFloat(budgetIn.value);
    try {
      await call('/api/admin/students', { method: 'POST', body: { name: nameIn.value, student_no: noIn.value, budget_usd: budget } });
      toast(`Added ${nameIn.value}`);
      await TAB_RENDERERS.students();
    } catch (err) { toast(err.message, true); }
  });
  const addPanel = panel('Add one student', el('div', { class: 'form-row' },
    el('label', {}, 'Name', nameIn), el('label', {}, idLabel, noIn), el('label', {}, 'Budget (USD)', budgetIn), addBtn));

  // --- table
  const search = el('input', { placeholder: 'Filter by name or ID', style: 'max-width:260px' });
  const tbody = el('tbody');
  const patch = async (s, body, message) => {
    try {
      await call(`/api/admin/students/${s.id}`, { method: 'PATCH', body });
      toast(message);
      await TAB_RENDERERS.students();
    } catch (err) { toast(err.message, true); }
  };
  for (const s of data.students) {
    const budgetInput = el('input', { class: 'budget', type: 'number', min: '0', step: '0.5', value: s.budget_usd });
    budgetInput.addEventListener('change', () => {
      const v = parseFloat(budgetInput.value);
      if (isNaN(v) || v < 0) return toast('The budget must be a number of at least 0', true);
      patch(s, { budget_usd: v }, `Set ${s.name}'s budget to ${money(v)}`);
    });
    tbody.append(el('tr', { dataset: { search: `${s.name} ${s.student_no}`.toLowerCase() } },
      el('td', {}, s.name),
      el('td', {}, s.student_no),
      el('td', {}, String(s.questions)),
      el('td', {}, money(s.spent_usd, 4)),
      el('td', {}, budgetInput, ' ', s.custom_budget ? null : el('span', { class: 'badge', title: 'Uses the default budget' }, 'default')),
      el('td', {}, money(s.remaining_usd)),
      el('td', {}, s.last_active ? formatTime(s.last_active) : '—'),
      el('td', {}, s.disabled ? el('span', { class: 'badge red' }, 'Disabled') : el('span', { class: 'badge blue' }, 'Active')),
      el('td', {},
        el('button', { type: 'button', class: 'small ghost', onclick: () => {
          convState.studentId = s.id; convState.studentName = s.name; convState.offset = 0; showTab('conversations');
        } }, 'Chats'),
        el('button', { type: 'button', class: 'small ghost', onclick: () => patch(s, { disabled: !s.disabled }, s.disabled ? `Enabled ${s.name}` : `Disabled ${s.name}`) }, s.disabled ? 'Enable' : 'Disable'),
        el('button', { type: 'button', class: 'small ghost', onclick: () => {
          if (confirm(`Reset ${s.name}'s spending to $0?`)) patch(s, { reset_spent: true }, `Reset ${s.name}'s spending`);
        } }, 'Reset spending'),
        el('button', { type: 'button', class: 'small ghost danger', onclick: async () => {
          if (!confirm(`Remove ${s.name} (${s.student_no}) from the roster? Their conversations are kept but no longer show a name.`)) return;
          try { await call(`/api/admin/students/${s.id}`, { method: 'DELETE' }); toast(`Removed ${s.name}`); await TAB_RENDERERS.students(); }
          catch (err) { toast(err.message, true); }
        } }, 'Remove'))));
  }
  search.addEventListener('input', () => {
    const q = search.value.trim().toLowerCase();
    for (const row of tbody.children) row.classList.toggle('hidden', q && !row.dataset.search.includes(q));
  });
  const tablePanel = panel(`Roster (${data.students.length})`,
    search,
    data.students.length
      ? el('div', { class: 'table-wrap', style: 'margin-top:10px' }, el('table', { class: 'data' },
        el('thead', {}, el('tr', {}, ['Name', idLabel, 'Questions', 'Spent', 'Budget (USD)', 'Left', 'Last active', 'Status', ''].map((h) => el('th', {}, h)))),
        tbody))
      : el('p', { class: 'muted' }, 'The roster is empty. Import one so students can sign in.'));

  content().replaceChildren(importPanel, bulkPanel, addPanel, tablePanel);
};

// ================================================================== materials

TAB_RENDERERS.materials = async function renderMaterials() {
  const data = await call('/api/admin/materials');
  const idx = data.index;

  const input = el('input', { type: 'file', multiple: true, accept: '.pdf,.ipynb,.md,.txt,.zip' });
  const uploadBtn = el('button', { type: 'button', class: 'primary' }, 'Upload');
  uploadBtn.addEventListener('click', async () => {
    if (!input.files.length) return toast('Choose files first', true);
    const form = new FormData();
    for (const f of input.files) form.append('files', f);
    uploadBtn.disabled = true;
    uploadBtn.textContent = 'Uploading…';
    try {
      const r = await call('/api/admin/materials', { method: 'POST', form });
      if (r.rejected.length) toast(r.rejected.join('; '), true);
      else toast(`Uploaded ${r.saved.length} file(s); indexing now`);
      await TAB_RENDERERS.materials();
    } catch (err) {
      toast(err.message, true);
      uploadBtn.disabled = false;
      uploadBtn.textContent = 'Upload';
    }
  });

  let statusText;
  if (idx.building || idx.state === 'building') statusText = `Indexing: ${idx.message || ''}`;
  else if (idx.state === 'error') statusText = idx.message;
  else statusText = `Index ready: ${idx.chunks} excerpts, ${idx.semantic ? `keyword + semantic search (${idx.embedding_model})` : 'keyword search'}${idx.built_at ? `, updated ${formatTime(idx.built_at)}` : ''}.`;

  const rows = data.files.map((f) => el('tr', {},
    el('td', {}, f.name),
    el('td', {}, formatSize(f.size)),
    el('td', {}, f.chunks === null || f.chunks === undefined ? '—' : String(f.chunks)),
    el('td', {}, f.pages ? `${f.pages} slide${f.pages === 1 ? '' : 's'}, ${f.notes || 0} with AI notes` : ''),
    el('td', { class: 'small' }, f.warning ? el('span', { class: 'error' }, f.warning) : ''),
    el('td', {}, el('button', { type: 'button', class: 'small ghost danger', onclick: async () => {
      if (!confirm(`Delete "${f.name}"?`)) return;
      try { await call(`/api/admin/materials/${encodeURIComponent(f.name)}`, { method: 'DELETE' }); toast('Deleted; updating the index'); await TAB_RENDERERS.materials(); }
      catch (err) { toast(err.message, true); }
    } }, 'Delete'))));

  content().replaceChildren(
    panel('Upload course materials',
      el('p', { class: 'muted small' }, 'PDF, Jupyter notebooks (.ipynb), Markdown and plain text, up to 100 MB each, or a .zip of them (folders such as "Week-01" are kept and used to group lectures and notebooks). A file with the same path replaces the old version. PDFs become page-by-page slides under "Lectures", with AI notes on each slide; notebooks appear in "Python practice".'),
      el('ul', { class: 'warn' }, el('li', {}, 'Don\'t upload homework solutions, unreleased exams or grading rubrics: anything the AI can see, a determined student may be able to get out of it.')),
      el('div', { class: 'form-row', style: 'margin-top:10px' }, input, uploadBtn)),
    panel('Uploaded materials',
      el('p', { class: idx.state === 'error' ? 'error' : 'muted' }, statusText),
      (idx.warnings || []).length ? el('ul', { class: 'warn' }, idx.warnings.map((w) => el('li', {}, w))) : null,
      rows.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'data' },
          el('thead', {}, el('tr', {}, ['File', 'Size', 'Excerpts', 'Lecture viewer', 'Warnings', ''].map((h) => el('th', {}, h)))),
          el('tbody', {}, rows)))
        : el('p', { class: 'muted' }, 'No materials yet.'),
      el('div', { style: 'margin-top:10px' }, el('button', { type: 'button', class: 'ghost', onclick: async () => {
        try { await call('/api/admin/reindex', { method: 'POST' }); toast('Rebuilding the index'); await TAB_RENDERERS.materials(); }
        catch (err) { toast(err.message, true); }
      } }, 'Rebuild index'))),
  );
  if (idx.building || idx.state === 'building') {
    pollTimer = setTimeout(() => { if (currentTab === 'materials') TAB_RENDERERS.materials().catch(() => {}); }, 1500);
  }
};

// ================================================================== feedback

TAB_RENDERERS.feedback = async function renderFeedback() {
  const items = await call('/api/admin/feedback');
  const list = items.map((f) => el('div', { class: 'feedback-item' },
    el('div', { class: 'meta' }, formatTime(f.created_at), ' · ',
      f.anonymous ? 'Anonymous' : (f.name ? `${f.name} (${f.student_no})` : 'Removed student')),
    el('div', { class: 'content' }, f.content)));
  content().replaceChildren(panel(`Student feedback (${items.length})`,
    list.length ? el('div', {}, list) : el('p', { class: 'muted' }, 'No feedback yet.')));
};

// ================================================================== conversations

function who(c) {
  if (c.is_staff) return 'Staff test';
  return c.name ? `${c.name} (${c.student_no})` : 'Removed student';
}

TAB_RENDERERS.conversations = async function renderConversations() {
  const q = new URLSearchParams({ limit: '50', offset: String(convState.offset) });
  if (convState.studentId) q.set('student_id', String(convState.studentId));
  const data = await call('/api/admin/conversations?' + q);
  const rows = data.items.map((c) => el('tr', { class: 'clickable', onclick: () => openConversation(c.id) },
    el('td', {}, formatTime(c.updated_at)),
    el('td', {}, who(c)),
    el('td', {}, c.title),
    el('td', {}, String(c.questions)),
    el('td', {}, money(c.cost_usd, 4))));
  const filter = convState.studentId
    ? el('p', {}, `Showing only ${convState.studentName}'s conversations `, el('button', { type: 'button', class: 'small', onclick: () => {
      convState.studentId = null; convState.studentName = null; convState.offset = 0; TAB_RENDERERS.conversations();
    } }, 'Show all'))
    : null;
  const pager = el('div', { class: 'form-row', style: 'margin-top:10px' },
    convState.offset > 0 ? el('button', { type: 'button', onclick: () => { convState.offset = Math.max(0, convState.offset - 50); TAB_RENDERERS.conversations(); } }, 'Previous') : null,
    data.has_more ? el('button', { type: 'button', onclick: () => { convState.offset += 50; TAB_RENDERERS.conversations(); } }, 'Next') : null);
  content().replaceChildren(panel('Conversations',
    el('p', { class: 'muted small' }, 'Click a row to read the whole conversation. The sign-in page tells students their questions are recorded.'),
    filter,
    rows.length
      ? el('div', { class: 'table-wrap' }, el('table', { class: 'data' },
        el('thead', {}, el('tr', {}, ['Updated', 'Asked by', 'Title', 'Questions', 'Cost'].map((h) => el('th', {}, h)))),
        el('tbody', {}, rows)))
      : el('p', { class: 'muted' }, 'No conversations yet.'),
    pager));
};

async function openConversation(id) {
  try {
    const c = await call(`/api/admin/conversations/${id}`);
    const msgs = c.messages.map((m) => {
      if (m.role === 'user') {
        return el('div', { class: 'log-msg user' }, el('div', { class: 'meta' }, `Student · ${formatTime(m.created_at)}`), m.content);
      }
      const body = el('div', { class: 'md' });
      const box = el('div', { class: 'log-msg' },
        el('div', { class: 'meta' }, `AI · ${formatTime(m.created_at)} · ${m.model || ''} · ${money(m.cost_usd, 4)}`
          + (m.prompt_tokens ? ` · ${m.prompt_tokens} in / ${m.completion_tokens} out tokens` : '')
          + (m.status !== 'ok' ? ` · ${m.status === 'truncated' ? 'cut off' : 'failed'}` : '')),
        body);
      if (m.content) renderAnswer(body, m.content, m.sources);
      else body.textContent = '(empty)';
      return box;
    });
    content().replaceChildren(panel(c.title || 'Conversation',
      el('p', {}, el('button', { type: 'button', class: 'small', onclick: () => TAB_RENDERERS.conversations() }, '← Back to the list'),
        ' ', who(c), ' · started ', formatTime(c.created_at)),
      ...msgs));
  } catch (err) {
    toast(err.message, true);
  }
}

// ================================================================== settings

const EFFORT_LABELS = { '': 'Model default', low: 'Low (cheaper, fine for most questions)', medium: 'Medium', high: 'High (slower and more expensive)' };

TAB_RENDERERS.settings = async function renderSettings() {
  const s = await call('/api/admin/settings');
  const courseIn = el('input', { value: s.course_name });
  const idLabelIn = el('input', { value: s.id_label, placeholder: 'Student ID' });
  const modelIn = el('input', { value: s.model, list: 'model-options', spellcheck: 'false' });
  const modelHint = el('div', { class: 'muted small' });
  const effortIn = el('select', {}, s.reasoning_choices.map((c) => el('option', { value: c, selected: c === s.reasoning_effort }, EFFORT_LABELS[c] || c)));
  const embedIn = el('input', { value: s.embedding_model, list: 'embedding-options', spellcheck: 'false' });
  const budgetIn = el('input', { type: 'number', min: '0', step: '0.5', value: s.default_budget_usd });
  const showBudgetIn = el('input', { type: 'checkbox', checked: s.show_budget });
  const slideNotesIn = el('input', { type: 'checkbox', checked: s.slide_notes });
  const tokensIn = el('input', { type: 'number', min: '256', max: '32000', step: '256', value: s.max_output_tokens });
  const promptIn = el('textarea', { class: 'prompt' });
  promptIn.value = s.system_prompt;
  const modelList = el('datalist', { id: 'model-options' });
  const embedList = el('datalist', { id: 'embedding-options' });
  let models = [];

  const describe = (m) => (m.input_per_m === null ? '' : `$${m.input_per_m} in / $${m.output_per_m} out per million tokens`);
  const updateHint = () => {
    const m = models.find((x) => x.id === modelIn.value.trim());
    modelHint.textContent = m ? `${m.name || m.id}: ${describe(m)}${m.context_length ? `, ${m.context_length.toLocaleString('en-US')}-token context` : ''}` : '';
  };
  const loadLists = async () => {
    if (models.length) return;
    try {
      models = await call('/api/admin/models');
      modelList.replaceChildren(...models.map((m) => el('option', { value: m.id }, `${m.name || m.id} · ${describe(m)}`)));
      updateHint();
      const embeds = await call('/api/admin/embedding-models');
      embedList.replaceChildren(...embeds.map((m) => el('option', { value: m.id }, `${m.name || m.id} · $${m.input_per_m} per million tokens`)));
    } catch (err) {
      modelHint.textContent = err.message;
    }
  };
  modelIn.addEventListener('focus', loadLists);
  embedIn.addEventListener('focus', loadLists);
  modelIn.addEventListener('input', updateHint);
  loadLists();

  const saveBtn = el('button', { type: 'button', class: 'primary' }, 'Save settings');
  saveBtn.addEventListener('click', async () => {
    saveBtn.disabled = true;
    try {
      const r = await call('/api/admin/settings', { method: 'PUT', body: {
        course_name: courseIn.value, id_label: idLabelIn.value, model: modelIn.value, reasoning_effort: effortIn.value,
        embedding_model: embedIn.value, default_budget_usd: parseFloat(budgetIn.value), show_budget: showBudgetIn.checked, slide_notes: slideNotesIn.checked,
        max_output_tokens: parseInt(tokensIn.value, 10), system_prompt: promptIn.value,
      } });
      $('#course-title').textContent = r.course_name;
      if (r.warnings && r.warnings.length) toast(r.warnings.join(' '), true);
      else toast('Saved');
    } catch (err) {
      toast(err.message, true);
    } finally {
      saveBtn.disabled = false;
    }
  });

  content().replaceChildren(panel('Settings', el('div', { class: 'form-grid' },
    !s.api_key_configured ? el('ul', { class: 'warn' }, el('li', {}, 'OPENROUTER_API_KEY is not set (set it in your hosting platform\'s environment variables), so the chat is in demo mode.')) : null,
    el('label', {}, 'Course name', courseIn),
    el('label', {}, 'Name of the sign-in ID shown to students (for example "Student ID" or "NetID")', idLabelIn),
    el('label', {}, 'Model (an OpenRouter model ID; click the box to pick from the list)', modelIn, modelList), modelHint,
    el('label', {}, 'Reasoning effort (when the model supports it; higher is slower and costs more)', effortIn),
    el('label', {}, 'Embedding model for semantic search (leave empty for keyword search only; changing it rebuilds the index)', embedIn, embedList),
    el('div', { class: 'form-row' },
      el('label', {}, 'Default budget (USD, for students without their own)', budgetIn),
      el('label', {}, 'Maximum answer length (tokens)', tokensIn)),
    el('label', { class: 'checkbox' }, showBudgetIn, ' Show students their remaining budget (when off, budgets still apply but students never see amounts)'),
    el('label', { class: 'checkbox' }, slideNotesIn, ' Write AI study notes for every lecture slide (once per slide, using the chat model, which must accept images; well under $0.001 per slide)'),
    el('label', {}, 'System prompt (the AI TA\'s persona and rules; {course_name} is replaced with the course name)', promptIn),
    el('div', { class: 'form-row' },
      el('button', { type: 'button', class: 'ghost', onclick: () => {
        if (confirm('Restore the default prompt? (It takes effect when you save.)')) promptIn.value = s.default_system_prompt;
      } }, 'Restore default prompt'),
      saveBtn))));
};

// ================================================================== init

async function init() {
  try {
    const cfg = await api('/api/config');
    $('#course-title').textContent = cfg.course_name;
  } catch { /* ignore */ }
  document.querySelectorAll('#admin-tabs button').forEach((b) => b.addEventListener('click', () => {
    if (b.dataset.tab === 'conversations') { convState.studentId = null; convState.studentName = null; convState.offset = 0; }
    showTab(b.dataset.tab);
  }));
  $('#logout-btn').addEventListener('click', async () => {
    try { await api('/api/logout', { method: 'POST' }); } catch { /* ignore */ }
    location.href = '/';
  });
  const initial = location.hash.slice(1);
  showTab(TAB_RENDERERS[initial] ? initial : 'overview');
}

init();
