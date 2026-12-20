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
    ['Answers rated 👍 / 👎', `${d.thumbs_up} / ${d.thumbs_down}` + (d.thumbs_down_new ? ` (${d.thumbs_down_new} new 👎)` : '')],
    ['Quizzes taken', String(d.quizzes) + (d.quiz_down_new ? ` (${d.quiz_down_new} new 👎)` : '')],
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
      + `Students sign in with their ${idLabel} and a password they choose the first time they sign in; you can reset a password in the table below. `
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
      el('td', {}, s.password_set
        ? el('span', { title: s.password_set_at ? `Set ${formatTime(s.password_set_at)}` : '' }, 'set')
        : el('span', { class: 'muted' }, 'not yet')),
      el('td', {}, s.disabled ? el('span', { class: 'badge red' }, 'Disabled') : el('span', { class: 'badge blue' }, 'Active'),
        s.preview ? el('span', { class: 'badge', style: 'margin-left:4px', title: 'Sees hidden homework and exams, and unreleased feedback, answers and scores' }, 'Test account') : null),
      el('td', {},
        el('button', { type: 'button', class: 'small ghost', onclick: () => {
          convState.studentId = s.id; convState.studentName = s.name; convState.offset = 0; showTab('conversations');
        } }, 'Chats'),
        el('button', { type: 'button', class: 'small ghost', title: 'A test account (for course staff) sees everything students will see after release, before it is released', onclick: () => {
          if (!s.preview && !confirm(`Make ${s.name} a test account? It will see hidden homework and exams, and unreleased feedback, answers and scores. Use this only for course staff's own accounts.`)) return;
          patch(s, { preview: !s.preview }, s.preview ? `${s.name} is a regular student again` : `${s.name} is now a test account`);
        } }, s.preview ? 'Make regular' : 'Make test account'),
        el('button', { type: 'button', class: 'small ghost', onclick: () => patch(s, { disabled: !s.disabled }, s.disabled ? `Enabled ${s.name}` : `Disabled ${s.name}`) }, s.disabled ? 'Enable' : 'Disable'),
        el('button', { type: 'button', class: 'small ghost', onclick: () => {
          if (confirm(`Reset ${s.name}'s spending to $0?`)) patch(s, { reset_spent: true }, `Reset ${s.name}'s spending`);
        } }, 'Reset spending'),
        s.password_set ? el('button', { type: 'button', class: 'small ghost', onclick: async () => {
          if (!confirm(`Reset ${s.name}'s password? They will be signed out and choose a new password the next time they sign in.`)) return;
          try { await call(`/api/admin/students/${s.id}/reset-password`, { method: 'POST' }); toast(`Reset ${s.name}'s password`); await TAB_RENDERERS.students(); }
          catch (err) { toast(err.message, true); }
        } }, 'Reset password') : null,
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
        el('thead', {}, el('tr', {}, ['Name', idLabel, 'Questions', 'Spent', 'Budget (USD)', 'Left', 'Last active', 'Password', 'Status', ''].map((h) => el('th', {}, h)))),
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

// ================================================================== assignments (homework & exams)

const asgState = { openId: null, importNotes: [], gradeNotes: [], viewing: null };

function asgProgress(x) {
  const c = x.counts;
  const left = c.pending + c.running;
  if (x.kind === 'homework') {
    return `${x.submitted_students}/${x.roster} submitted · feedback: ${c.done} written`
      + (left ? `, ${left} to go` : '') + (c.error ? `, ${c.error} failed` : '');
  }
  const total = c.done + left + c.error;
  return total ? `${c.done}/${total} answers written` + (c.error ? `, ${c.error} failed` : '') : 'no questions yet';
}

async function patchAssignment(id, body, message) {
  try {
    await call(`/api/admin/assignments/${id}`, { method: 'PATCH', body });
    if (message) toast(message);
    await TAB_RENDERERS.assignments();
  } catch (err) { toast(err.message, true); }
}

TAB_RENDERERS.assignments = async function renderAssignments() {
  const items = await call('/api/admin/assignments');
  const titleIn = el('input', { placeholder: 'e.g. Homework 1, or Midterm' });
  const kindIn = el('select', { style: 'width:auto' }, el('option', { value: 'homework' }, 'Homework'), el('option', { value: 'exam' }, 'Exam'));
  const createBtn = el('button', { type: 'button', class: 'primary', onclick: async () => {
    if (!titleIn.value.trim()) return toast('Give it a title', true);
    try {
      const r = await call('/api/admin/assignments', { method: 'POST', body: { title: titleIn.value, kind: kindIn.value } });
      asgState.openId = r.id;
      await TAB_RENDERERS.assignments();
    } catch (err) { toast(err.message, true); }
  } }, 'Create');

  const rows = items.map((x) => {
    const visible = el('input', { type: 'checkbox', checked: x.visible });
    visible.addEventListener('change', () => patchAssignment(x.id, { visible: visible.checked },
      visible.checked ? `${x.title} is now visible to students` : `${x.title} is hidden from students`));
    const released = el('input', { type: 'checkbox', checked: x.released });
    released.addEventListener('change', () => {
      const what = x.kind === 'homework' ? 'AI feedback to the students who submitted' : 'the answers to all students';
      if (released.checked && !confirm(`Release ${what}? Make sure you've reviewed it first.`)) { released.checked = false; return; }
      patchAssignment(x.id, { released: released.checked }, released.checked ? 'Released' : 'Hidden again');
    });
    return el('tr', {},
      el('td', {}, x.title),
      el('td', {}, x.kind === 'homework' ? 'Homework' : 'Exam'),
      el('td', {}, el('label', { class: 'checkbox' }, visible, 'visible')),
      el('td', {}, el('label', { class: 'checkbox' }, released, x.kind === 'homework' ? 'feedback released' : 'answers released')),
      el('td', { class: 'small' }, asgProgress(x), x.generating ? el('span', { class: 'badge blue', style: 'margin-left:6px' }, 'writing…') : null),
      el('td', {}, money(x.cost_usd, 4)),
      el('td', {}, el('button', { type: 'button', class: 'small', onclick: () => { asgState.openId = x.id; asgState.viewing = null; asgState.importNotes = []; asgState.gradeNotes = []; TAB_RENDERERS.assignments(); } }, 'Manage')));
  });

  const listPanel = panel('Homework & exams',
    el('p', { class: 'muted small' },
      'Homework: students who submitted see their own notebook and, once you release it, AI feedback on it, and can ask follow-up questions. '
      + 'Students who didn\'t submit see only the original handout, with no hints. '
      + 'Exams: the AI writes an answer for every question; students see the answers once you release them. '
      + 'Everything starts hidden. Review the AI\'s work before you release it.'),
    el('div', { class: 'form-row' }, el('label', {}, 'Title', titleIn), el('label', {}, 'Type', kindIn), createBtn),
    rows.length ? el('div', { class: 'table-wrap', style: 'margin-top:12px' }, el('table', { class: 'data' },
      el('thead', {}, el('tr', {}, ['Title', 'Type', 'Students', 'Release', 'Progress', 'AI cost', ''].map((h) => el('th', {}, h)))),
      el('tbody', {}, rows))) : el('p', { class: 'muted' }, 'Nothing yet.'));

  const panels = [listPanel];
  const open = items.find((x) => x.id === asgState.openId);
  if (open) panels.push(...(await assignmentDetail(open)));
  content().replaceChildren(...panels);
  if (items.some((x) => x.generating)) {
    pollTimer = setTimeout(() => { if (currentTab === 'assignments' && !asgState.viewing) TAB_RENDERERS.assignments().catch(() => {}); }, 3000);
  }
};

async function assignmentDetail(x) {
  const panels = [];
  // ---- files
  const roleIn = el('select', { style: 'width:auto' },
    x.kind === 'homework'
      ? [el('option', { value: 'handout' }, 'Original handout (.ipynb)'), el('option', { value: 'solution' }, 'Reference solution (.ipynb, never shown to students)'), el('option', { value: 'data' }, 'Data file used by the notebook')]
      : [el('option', { value: 'handout' }, 'Exam document (.docx, .md or .txt)')]);
  const fileIn = el('input', { type: 'file', multiple: true });
  const uploadBtn = el('button', { type: 'button', class: 'primary', onclick: async () => {
    if (!fileIn.files.length) return toast('Choose files first', true);
    const form = new FormData();
    form.append('role', roleIn.value);
    for (const f of fileIn.files) form.append('files', f);
    try {
      const r = await call(`/api/admin/assignments/${x.id}/files`, { method: 'POST', form });
      toast(r.questions !== null && r.questions !== undefined ? `Found ${r.questions} questions` : `Uploaded ${r.saved.length} file(s)`);
      await TAB_RENDERERS.assignments();
    } catch (err) { toast(err.message, true); }
  } }, 'Upload');
  const roleNames = { handout: x.kind === 'homework' ? 'Handout' : 'Exam', solution: 'Reference solution', data: 'Data file' };
  const fileRows = x.files.map((f) => el('li', {}, `${roleNames[f.role]}: ${f.name} `,
    el('button', { type: 'button', class: 'small ghost danger', onclick: async () => {
      if (!confirm(`Delete ${f.name}?`)) return;
      try { await call(`/api/admin/assignments/${x.id}/files/${f.id}`, { method: 'DELETE' }); await TAB_RENDERERS.assignments(); }
      catch (err) { toast(err.message, true); }
    } }, 'Delete')));
  const deleteBtn = el('button', { type: 'button', class: 'small ghost danger', onclick: async () => {
    if (!confirm(`Delete "${x.title}" with all its files, submissions and AI feedback?`)) return;
    try { await call(`/api/admin/assignments/${x.id}`, { method: 'DELETE' }); asgState.openId = null; await TAB_RENDERERS.assignments(); }
    catch (err) { toast(err.message, true); }
  } }, 'Delete this assignment');
  panels.push(panel(`${x.title}: files`,
    el('div', { class: 'form-row' }, roleIn, fileIn, uploadBtn),
    fileRows.length ? el('ul', {}, fileRows) : el('p', { class: 'muted' }, 'No files yet.'),
    el('div', { style: 'margin-top:8px' }, deleteBtn)));

  // ---- AI generation
  const left = x.counts.pending + x.counts.error;
  const gen = (redo) => async () => {
    if (redo && !confirm('Rewrite everything, including what you have edited?')) return;
    try {
      const r = await call(`/api/admin/assignments/${x.id}/generate?redo=${redo}`, { method: 'POST' });
      toast(r.already_running ? 'Already writing…' : 'Started; this page refreshes as it goes');
      await TAB_RENDERERS.assignments();
    } catch (err) { toast(err.message, true); }
  };
  const genRow = el('div', { class: 'form-row' },
    el('button', { type: 'button', class: 'primary', disabled: x.generating || !left, onclick: gen(false) },
      x.kind === 'homework' ? `Write AI feedback (${left} waiting)` : `Write AI answers (${left} waiting)`),
    el('button', { type: 'button', class: 'ghost', disabled: x.generating, onclick: gen(true) }, 'Rewrite all'),
    x.kind === 'homework' ? el('button', {
      type: 'button', class: 'ghost', disabled: x.generating,
      title: 'Make the comments shown beside the students\' code again from the current feedback (the feedback stays as it is)',
      onclick: async () => {
        try {
          const r = await call(`/api/admin/assignments/${x.id}/remake-comments`, { method: 'POST' });
          toast(r.already_running ? 'Already writing…' : 'Remaking the comments beside the code…');
          await TAB_RENDERERS.assignments();
        } catch (err) { toast(err.message, true); }
      },
    }, 'Remake code comments') : null,
    el('span', { class: 'muted small' }, x.generating ? 'Writing… (refreshing every few seconds)' : asgProgress(x)));

  if (x.kind === 'homework') {
    const subIn = el('input', { type: 'file', multiple: true, accept: '.zip,.ipynb' });
    const netIn = el('input', { placeholder: 'NetID (only for single notebooks)', style: 'max-width:240px' });
    const importBtn = el('button', { type: 'button', class: 'primary', onclick: async () => {
      if (!subIn.files.length) return toast('Choose the submissions zip or notebooks first', true);
      const form = new FormData();
      for (const f of subIn.files) form.append('files', f);
      form.append('netid', netIn.value);
      importBtn.disabled = true;
      try {
        const r = await call(`/api/admin/assignments/${x.id}/submissions`, { method: 'POST', form });
        asgState.importNotes = [`Imported ${r.imported} notebook(s) from ${r.students} student(s).`];
        if (r.unknown_netids.length) asgState.importNotes.push(`Not on the roster (skipped): ${r.unknown_netids.join(', ')}`);
        if (r.unreadable.length) asgState.importNotes.push(`Couldn't read: ${r.unreadable.join(', ')}`);
        if (r.skipped_files) asgState.importNotes.push(`Ignored ${r.skipped_files} file(s) that aren't notebooks.`);
        await TAB_RENDERERS.assignments();
      } catch (err) { toast(err.message, true); importBtn.disabled = false; }
    } }, 'Import');
    const data = await call(`/api/admin/assignments/${x.id}/submissions`);
    panels.push(gradesPanel(x, data));
    const stateBadge = (s) => el('span', { class: 'badge' + (s.feedback_state === 'error' ? ' red' : s.feedback_state === 'done' ? ' blue' : '') },
      { pending: 'waiting', running: 'writing…', done: 'written', error: 'failed' }[s.feedback_state]);
    const subRows = data.submissions.map((s) => el('tr', {},
      el('td', {}, s.name), el('td', {}, s.student_no), el('td', {}, s.part || '—'),
      el('td', {}, s.submitted_at ? formatLocal(s.submitted_at) : '—'),
      el('td', {}, s.graded ? 'imported' : el('span', { class: 'muted' }, '—')),
      el('td', {}, stateBadge(s), s.feedback_error ? el('div', { class: 'error small' }, s.feedback_error) : null),
      el('td', {},
        el('button', { type: 'button', class: 'small', onclick: () => viewSubmission(s.id) }, 'View / edit'),
        el('button', { type: 'button', class: 'small ghost danger', onclick: async () => {
          if (!confirm(`Remove ${s.name}'s submission (${s.part || 'notebook'})? They will see only the handout.`)) return;
          try { await call(`/api/admin/submissions/${s.id}`, { method: 'DELETE' }); await TAB_RENDERERS.assignments(); }
          catch (err) { toast(err.message, true); }
        } }, 'Remove'))));
    panels.push(panel(`${x.title}: submissions`,
      el('p', { class: 'muted small' }, 'Upload the zip from HuskyCT ("Download assignment"), or single notebooks together with the student\'s NetID. '
        + 'Each student\'s latest attempt is kept; for multi-part homework, each notebook is matched to its handout. '
        + 'Students\' work is sent to the AI model to write the feedback.'),
      el('div', { class: 'form-row' }, subIn, netIn, importBtn),
      asgState.importNotes.length ? el('ul', { class: 'warn', style: 'margin-top:10px' }, asgState.importNotes.map((n) => el('li', {}, n))) : null,
      el('div', { style: 'margin-top:12px' }, genRow),
      data.missing.length ? el('p', { class: 'small' }, el('strong', {}, `Not submitted (${data.missing.length}): `),
        data.missing.map((m) => `${m.name} (${m.student_no})`).join(', '), el('span', { class: 'muted' }, ' — they see only the handout.')) : null,
      subRows.length ? el('div', { class: 'table-wrap' }, el('table', { class: 'data' },
        el('thead', {}, el('tr', {}, ['Student', 'NetID', 'Part', 'Submitted', 'Your grade', 'AI feedback', ''].map((h) => el('th', {}, h)))),
        el('tbody', {}, subRows))) : el('p', { class: 'muted' }, 'No submissions imported yet.'),
      el('div', { id: 'submission-viewer' })));
  } else {
    const qs = await call(`/api/admin/assignments/${x.id}/questions`);
    const cards = qs.map((q) => {
      const question = el('div', { class: 'md' });
      question.innerHTML = renderMarkdown(q.question);
      const answer = el('textarea', { class: 'prompt', style: 'min-height:140px' });
      answer.value = q.answer || '';
      const save = el('button', { type: 'button', class: 'small primary', onclick: async () => {
        try { await call(`/api/admin/questions/${q.id}`, { method: 'PUT', body: { text: answer.value } }); toast(`Saved the answer to Q${q.qno}`); }
        catch (err) { toast(err.message, true); }
      } }, 'Save answer');
      const rewrite = el('button', { type: 'button', class: 'small', onclick: async () => {
        if (!confirm(`Have the AI write the answer to Q${q.qno} again? It replaces the current one, including your edits.`)) return;
        try {
          await call(`/api/admin/questions/${q.id}/rewrite`, { method: 'POST' });
          toast(`Rewriting the answer to Q${q.qno}…`);
          setTimeout(() => TAB_RENDERERS.assignments(), 1500);
        } catch (err) { toast(err.message, true); }
      } }, 'Rewrite with AI');
      return el('div', { class: 'log-msg' }, question,
        el('div', { class: 'small muted', style: 'margin:6px 0' }, `AI answer: ${q.answer_state}${q.answer_error ? ` (${q.answer_error})` : ''} — you can edit it below (Markdown).`),
        answer, el('div', { class: 'form-row', style: 'margin-top:6px' }, save, rewrite));
    });
    panels.push(panel(`${x.title}: questions and answers`, genRow,
      cards.length ? el('div', {}, cards) : el('p', { class: 'muted' }, 'Upload the exam document above; it is split into questions automatically.')));
    panels.push(await examScoresPanel(x));
  }
  return panels;
}

/** Optional: the TA's own grading spreadsheet, so the AI feedback agrees with the official grades. */
function gradesPanel(x, data) {
  const fileIn = el('input', { type: 'file', multiple: true, accept: '.csv,.tsv,.xlsx,.xlsm' });
  const importBtn = el('button', { type: 'button', class: 'primary', onclick: async () => {
    if (!fileIn.files.length) return toast('Choose your grades file first', true);
    const form = new FormData();
    for (const f of fileIn.files) form.append('files', f);
    importBtn.disabled = true;
    try {
      const r = await call(`/api/admin/assignments/${x.id}/grades`, { method: 'POST', form });
      asgState.gradeNotes = [`Imported grades for ${r.students} student(s)${r.rubric ? ' and a grading rubric' : ''}. `
        + 'Click "Rewrite all" below so the AI feedback follows them.'];
      if (r.unknown_netids.length) asgState.gradeNotes.push(`Not on the roster (skipped): ${r.unknown_netids.join(', ')}`);
      if (r.submitted_without_grades.length) asgState.gradeNotes.push(`Submitted but no grades found: ${r.submitted_without_grades.join(', ')}`);
      await TAB_RENDERERS.assignments();
    } catch (err) { toast(err.message, true); importBtn.disabled = false; }
  } }, 'Import grades');
  const rubric = el('textarea', { class: 'prompt', style: 'min-height:120px',
    placeholder: 'Optional: points per section and partial-credit rules, e.g. "Stratified split 10: random split instead of stratified -5".' });
  rubric.value = data.rubric || '';
  const saveRubric = el('button', { type: 'button', class: 'small primary', onclick: async () => {
    try { await call(`/api/admin/assignments/${x.id}/rubric`, { method: 'PUT', body: { text: rubric.value } }); toast('Rubric saved'); }
    catch (err) { toast(err.message, true); }
  } }, 'Save rubric');
  return panel(`${x.title}: your grades (optional)`,
    el('p', { class: 'muted small' }, 'Import the spreadsheet you graded with (CSV or Excel, any layout with a NetID column: '
      + 'a score and notes per student, or one row per graded item; every Excel sheet is read). '
      + 'The AI feedback then agrees with your grades: ✅ ⚠️ ❌ follow your deductions and it explains each one. '
      + 'Your grades and notes are sent to the AI model. Students never see your notes or the item scores, and the feedback doesn\'t mention scores; '
      + 'once you release the feedback, each student sees just their own total score on their page. '
      + 'Importing replaces the grades imported before for this homework.'),
    el('div', { class: 'form-row' }, fileIn, importBtn),
    asgState.gradeNotes.length ? el('ul', { class: 'warn', style: 'margin-top:10px' }, asgState.gradeNotes.map((n) => el('li', {}, n))) : null,
    el('p', { class: 'small' }, data.graded_students ? `Grades on file for ${data.graded_students} student(s); see and edit each one with "View / edit" below.` : 'No grades imported yet.'),
    el('h3', {}, 'Grading rubric (sent to the AI with every submission)'), rubric,
    el('div', { style: 'margin-top:6px' }, saveRubric));
}

/** Exams: the students' scores (optional). Each student sees their own score on their page once the answers are released. */
async function examScoresPanel(x) {
  const scores = await call(`/api/admin/assignments/${x.id}/grades`);
  const fileIn = el('input', { type: 'file', multiple: true, accept: '.csv,.tsv,.xlsx,.xlsm' });
  const importBtn = el('button', { type: 'button', class: 'primary', onclick: async () => {
    if (!fileIn.files.length) return toast('Choose your scores file first', true);
    const form = new FormData();
    for (const f of fileIn.files) form.append('files', f);
    importBtn.disabled = true;
    try {
      const r = await call(`/api/admin/assignments/${x.id}/grades`, { method: 'POST', form });
      asgState.gradeNotes = [`Imported scores for ${r.students} student(s).`];
      if (r.unknown_netids.length) asgState.gradeNotes.push(`Not on the roster (skipped): ${r.unknown_netids.join(', ')}`);
      await TAB_RENDERERS.assignments();
    } catch (err) { toast(err.message, true); importBtn.disabled = false; }
  } }, 'Import scores');
  const show = (sc) => (sc ? `${sc.score}${sc.out_of ? ` / ${sc.out_of}` : ''}` : el('span', { class: 'error' }, 'no score found'));
  return panel(`${x.title}: scores (optional)`,
    el('p', { class: 'muted small' }, 'Import the exam scores (CSV or Excel with a NetID column and a score column, e.g. "Score / 15"). '
      + 'Once you release the answers, each student sees only their own score on their page. Importing replaces the scores imported before.'),
    el('div', { class: 'form-row' }, fileIn, importBtn),
    asgState.gradeNotes.length ? el('ul', { class: 'warn', style: 'margin-top:10px' }, asgState.gradeNotes.map((n) => el('li', {}, n))) : null,
    scores.length
      ? el('div', { class: 'table-wrap', style: 'margin-top:10px' }, el('table', { class: 'data' },
        el('thead', {}, el('tr', {}, ['Student', 'NetID', 'Score'].map((h) => el('th', {}, h)))),
        el('tbody', {}, scores.map((g) => el('tr', {}, el('td', {}, g.name), el('td', {}, g.student_no), el('td', {}, show(g.score)))))))
      : el('p', { class: 'small' }, 'No scores imported yet.'));
}

async function viewSubmission(id) {
  const box = $('#submission-viewer');
  box.replaceChildren(el('div', { class: 'muted' }, 'Loading…'));
  try {
    const s = await call(`/api/admin/submissions/${id}`);
    asgState.viewing = id;
    clearTimeout(pollTimer);
    const feedback = el('textarea', { class: 'prompt', style: 'min-height:260px' });
    feedback.value = s.feedback || '';
    const preview = el('div', { class: 'md feedback-card' });
    const refresh = () => { preview.innerHTML = renderMarkdown(feedback.value || '_(empty)_'); };
    feedback.addEventListener('input', refresh);
    refresh();
    const notebook = el('div', { class: 'nb' });
    renderCells(notebook, s.cells);
    const grade = el('textarea', { class: 'prompt', style: 'min-height:90px', placeholder: 'No grades for this student. Optional: their score and what you took points off for.' });
    grade.value = s.grade || '';
    const saveGrade = el('button', { type: 'button', class: 'small primary', onclick: async () => {
      try { await call(`/api/admin/submissions/${id}/grade`, { method: 'PUT', body: { text: grade.value } }); toast('Grade saved; rewrite the feedback to apply it'); }
      catch (err) { toast(err.message, true); }
    } }, 'Save grade');
    box.replaceChildren(el('section', { class: 'card panel', style: 'margin-top:14px' },
      el('h2', {}, `${s.name} (${s.student_no})${s.part ? ` — ${s.part}` : ''}`),
      el('div', { class: 'muted small' }, `${s.original_name}${s.submitted_at ? `, submitted ${formatLocal(s.submitted_at)}` : ''} · AI feedback: ${s.feedback_state}`),
      el('h3', {}, 'Feedback (Markdown; edit freely)'), feedback,
      el('div', { class: 'form-row', style: 'margin:8px 0' },
        el('button', { type: 'button', class: 'primary', onclick: async () => {
          try { await call(`/api/admin/submissions/${id}/feedback`, { method: 'PUT', body: { text: feedback.value } }); toast('Feedback saved'); }
          catch (err) { toast(err.message, true); }
        } }, 'Save feedback'),
        el('button', { type: 'button', class: 'ghost', onclick: async () => {
          if (!confirm('Have the AI write this feedback again? It replaces the current text, including your edits.')) return;
          try {
            const r = await call(`/api/admin/submissions/${id}/rewrite`, { method: 'POST' });
            toast(r.started ? 'Rewriting; this takes about a minute' : 'Queued: click "Write AI feedback" when the current run finishes');
            asgState.viewing = null; box.replaceChildren(); await TAB_RENDERERS.assignments();
          } catch (err) { toast(err.message, true); }
        } }, 'Rewrite with AI'),
        el('button', { type: 'button', class: 'ghost', onclick: () => { asgState.viewing = null; box.replaceChildren(); TAB_RENDERERS.assignments(); } }, 'Close')),
      el('h3', {}, 'Preview'), preview,
      el('h3', {}, 'Comments beside the code (made from this feedback; shown next to the cells they\'re about)'),
      s.annotations === null
        ? el('p', { class: 'muted small' }, 'Not made yet: they\'re made automatically after the feedback is written or saved.')
        : s.annotations.length
          ? el('ul', { class: 'small' }, s.annotations.map((x) => el('li', {}, `Cell ${x.n}: ${x.mark} ${x.text}`)))
          : el('p', { class: 'muted small' }, 'None: the feedback has no points about specific cells.'),
      el('h3', {}, 'Your grade for this student (all parts; sent to the AI)'), grade,
      el('div', { class: 'muted small', style: 'margin-top:4px' }, s.score
        ? `Once the feedback is released, the student sees only their score on their page: ${s.score.score}${s.score.out_of ? ` / ${s.score.out_of}` : ''}. Your notes stay private.`
        : 'No overall score found in this text (e.g. "Score / 100: 93"), so the student won\'t see one. Your notes stay private.'),
      el('div', { style: 'margin-top:6px' }, saveGrade),
      el('h3', {}, 'Submitted notebook'), notebook));
    box.scrollIntoView({ behavior: 'smooth', block: 'start' });
  } catch (err) {
    box.replaceChildren(el('p', { class: 'error' }, err.message));
  }
}

// ================================================================== feedback

/** One answer a student marked 👎: who, their reason and note, the question, the answer and what it was given. */
function ratedAnswer(r, onSeen) {
  const answer = el('div', { class: 'md' });
  answer.innerHTML = renderMarkdown(r.answer || '');
  const seen = el('input', { type: 'checkbox', checked: r.seen });
  seen.addEventListener('change', async () => {
    try {
      await call(`/api/admin/ratings/${r.id}/seen`, { method: 'PUT', body: { seen: seen.checked } });
      r.seen = seen.checked;
      item.classList.toggle('seen', seen.checked);
      onSeen();
    }
    catch (err) { toast(err.message, true); seen.checked = !seen.checked; }
  });
  const item = el('div', { class: 'feedback-item rated-answer' + (r.seen ? ' seen' : '') },
    el('div', { class: 'meta' }, '👎 ', formatTime(r.rated_at), ' · ', r.is_staff ? 'Staff test' : (r.name ? `${r.name} (${r.student_no})` : 'Removed student'),
      r.reason ? ` · ${r.reason}` : ''),
    r.note ? el('div', { class: 'content' }, r.note) : null,
    el('div', { class: 'rated-question' }, el('span', { class: 'muted' }, 'Question: '), r.question),
    el('details', {}, el('summary', {}, 'The answer, and the excerpts it was given'), answer,
      el('ul', { class: 'muted small' }, r.sources.map((s) => el('li', {}, s)))),
    el('div', { class: 'form-row' },
      el('button', { type: 'button', class: 'small', onclick: async () => { await showTab('conversations'); await openConversation(r.conversation_id); } }, 'Open the conversation'),
      el('label', { class: 'checkbox' }, seen, ' Looked at')));
  return item;
}

TAB_RENDERERS.feedback = async function renderFeedback() {
  const [items, rated] = await Promise.all([call('/api/admin/feedback'), call('/api/admin/ratings')]);
  const list = items.map((f) => el('div', { class: 'feedback-item' },
    el('div', { class: 'meta' }, formatTime(f.created_at), ' · ',
      f.anonymous ? 'Anonymous' : (f.name ? `${f.name} (${f.student_no})` : 'Removed student')),
    el('div', { class: 'content' }, f.content)));
  const ratedPanel = panel('',
    el('p', { class: 'muted small' }, 'Students can mark any answer 👍 or 👎 and say what was wrong. Tick "Looked at" once you\'ve checked one.'),
    rated.length ? el('div', {}, rated.map((r) => ratedAnswer(r, count))) : el('p', { class: 'muted' }, 'None yet.'));
  const heading = el('h2');
  ratedPanel.prepend(heading);
  function count() {
    const fresh = rated.filter((r) => !r.seen).length;
    heading.textContent = `Answers marked 👎 (${rated.length}${fresh ? `, ${fresh} new` : ''})`;
  }
  count();
  content().replaceChildren(
    ratedPanel,
    panel(`Student feedback (${items.length})`,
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
      if (m.rating) {
        const why = [RATING_REASONS.find(([v]) => v === m.rating_reason)?.[1], m.rating_note].filter(Boolean).join(': ');
        box.append(el('div', { class: 'rating-badge' + (m.rating < 0 ? ' down' : '') }, m.rating > 0 ? '👍 Marked helpful' : '👎 Marked wrong or not helpful', why ? ` · ${why}` : ''));
      }
      return box;
    });
    content().replaceChildren(panel(c.title || 'Conversation',
      el('p', {}, el('button', { type: 'button', class: 'small', onclick: () => TAB_RENDERERS.conversations() }, '← Back to the list'),
        ' ', who(c), ' · started ', formatTime(c.created_at), ' ',
        el('button', {
          type: 'button', class: 'small danger', onclick: async () => {
            if (!confirm(`Delete this conversation and its ${c.messages.length} messages? This can't be undone.`)) return;
            try {
              await call(`/api/admin/conversations/${id}`, { method: 'DELETE' });
              toast('Deleted the conversation');
              await TAB_RENDERERS.conversations();
            } catch (err) { toast(err.message, true); }
          },
        }, 'Delete')),
      ...msgs));
  } catch (err) {
    toast(err.message, true);
  }
}

// ================================================================== quizzes

const quizState = { offset: 0, studentId: null, studentName: null };
const QTYPE = { choice: 'Multiple choice', short: 'Short answer', output: 'What does this print?', write: 'Complete the code' };
const QVERDICT = { correct: '✅ Right', partial: '⚠️ Partly right', incorrect: '❌ Not quite' };

function mdBox(text) {
  const box = el('div', { class: 'md' });
  box.innerHTML = renderMarkdown(text || '');
  enhanceCode(box);
  return box;
}

function pyBlock(code) {
  const c = el('code', { class: 'language-python' }, code || '');
  if (window.hljs) { try { hljs.highlightElement(c); } catch { /* ignore */ } }
  return el('pre', { class: 'nb-code' }, c);
}

function quizScore(x) {
  const pts = Number.isInteger(x.points) ? x.points : x.points.toFixed(1);
  return x.state === 'done' ? `${pts} / ${x.total}` : `${pts} / ${x.total} (${x.answered} answered)`;
}

/** One question of a quiz, as course staff see it: the question, the right answer, the student's, how it was graded. */
function quizQuestionView(q, n) {
  const status = q.verdict ? QVERDICT[q.verdict] : 'Not answered yet';
  const parts = [el('div', { class: 'meta' }, `Question ${n} · ${QTYPE[q.type]} · ${status}`, q.rating ? (q.rating > 0 ? ' · 👍' : ' · 👎') : '')];
  if (q.type === 'choice') {
    parts.push(mdBox(q.question), el('ol', { class: 'quiz-admin-options', type: 'A' }, q.options.map((o, i) => el('li', {
      class: (i === q.correct ? 'right' : '') + (String(i) === q.answer ? ' chosen' : ''),
    }, o, i === q.correct ? el('span', { class: 'muted small' }, '  ✓ right answer') : null,
    String(i) === q.answer && i !== q.correct ? el('span', { class: 'muted small' }, '  ← the student\'s answer') : null))));
  } else if (q.type === 'short') {
    parts.push(mdBox(q.question));
    if (q.answer) parts.push(el('div', { class: 'log-msg user' }, el('div', { class: 'meta' }, 'The student\'s answer'), q.answer));
    if (q.feedback) parts.push(el('div', {}, el('span', { class: 'muted' }, 'The AI\'s grading: '), q.feedback));
    parts.push(el('div', { class: 'muted small' }, 'Model answer: ', q.model_answer));
  } else if (q.type === 'output') {
    parts.push(pyBlock(q.code), el('div', { class: 'quiz-compare' },
      el('div', {}, el('div', { class: 'quiz-label' }, 'The student\'s prediction'), el('pre', { class: 'out-text' }, q.answer || '—')),
      el('div', {}, el('div', { class: 'quiz-label' }, 'What it prints'), el('pre', { class: 'out-text' }, q.run_output || ''))));
  } else {
    parts.push(mdBox(q.task), el('div', { class: 'quiz-label' }, 'The checks'), pyBlock(q.tests));
    if (q.answer) parts.push(el('div', { class: 'quiz-label' }, 'The student\'s code'), pyBlock(q.answer));
    parts.push(el('details', {}, el('summary', {}, 'Model solution'), pyBlock(q.solution)));
  }
  if (q.explanation) parts.push(el('details', {}, el('summary', {}, 'Explanation'), mdBox(q.explanation)));
  if (q.rating_note) parts.push(el('div', { class: 'rating-badge down' }, `👎 ${q.rating_note}`));
  const sources = renderSources(q.sources || [], new Set((q.sources || []).map((s) => s.n)));
  if (sources) parts.push(sources);
  return el('div', { class: 'feedback-item quiz-admin-q' }, ...parts);
}

/** Where students miss most: the slide or notebook section the missed questions came from. */
function missedPlace(p) {
  const s = p.source;
  const link = s.link || {};
  const name = link.type === 'slide' ? `${link.title}, slide ${link.page}` : link.type === 'notebook' ? `${link.title}, ${s.location}` : `${s.source}, ${s.location}`;
  return el('tr', {},
    el('td', {}, name),
    el('td', {}, `${p.missed} of ${p.asked}`),
    el('td', {}, link.type === 'slide'
      ? el('button', { type: 'button', class: 'small', onclick: (ev) => showSlides([{ link, ns: [] }], 0, ev.currentTarget) }, 'See the slide')
      : null));
}

TAB_RENDERERS.quizzes = async function renderQuizzes() {
  const q = new URLSearchParams({ limit: '50', offset: String(quizState.offset) });
  if (quizState.studentId) q.set('student_id', String(quizState.studentId));
  const [summary, list] = await Promise.all([call('/api/admin/quiz-summary'), call('/api/admin/quizzes?' + q)]);
  const topics = summary.topics.map((t) => el('tr', {},
    el('td', {}, t.title), el('td', {}, `${t.quizzes} (${t.concepts} concepts, ${t.code} code)`), el('td', {}, String(t.students)),
    el('td', {}, t.average === null ? '—' : `${Math.round(t.average * 100)}%`)));
  const rated = summary.rated.map((r) => {
    const seen = el('input', { type: 'checkbox', checked: r.seen });
    const item = el('div', { class: 'rated-answer' + (r.seen ? ' seen' : '') },
      el('div', { class: 'meta' }, '👎 ', formatTime(r.rated_at), ' · ', r.is_staff ? 'Staff test' : (r.name ? `${r.name} (${r.student_no})` : 'Removed student'),
        ` · ${r.scope_title} · ${QTYPE[r.type]}`),
      r.note ? el('div', { class: 'content' }, r.note) : null,
      quizQuestionView(r, r.position),
      el('div', { class: 'form-row' },
        el('button', { type: 'button', class: 'small', onclick: () => openQuizDetail(r.quiz_id) }, 'Open the quiz'),
        el('label', { class: 'checkbox' }, seen, ' Looked at')));
    seen.addEventListener('change', async () => {
      try {
        await call(`/api/admin/quiz-ratings/${r.id}/seen`, { method: 'PUT', body: { seen: seen.checked } });
        r.seen = seen.checked;
        item.classList.toggle('seen', seen.checked);
        count();
      } catch (err) { toast(err.message, true); seen.checked = !seen.checked; }
    });
    return item;
  });
  const ratedHeading = el('h2');
  function count() {
    const fresh = summary.rated.filter((r) => !r.seen).length;
    ratedHeading.textContent = `Questions marked 👎 (${summary.rated.length}${fresh ? `, ${fresh} new` : ''})`;
  }
  count();
  const rows = list.items.map((x) => el('tr', { class: 'clickable', onclick: () => openQuizDetail(x.id) },
    el('td', {}, formatTime(x.created_at)), el('td', {}, who(x)), el('td', {}, x.scope_title + (x.redo_of ? ' (redo)' : '')),
    el('td', {}, x.kind === 'code' ? 'Code' : 'Concepts'), el('td', {}, x.total ? quizScore(x) : 'nothing to ask'),
    el('td', {}, money(x.cost_usd, 4))));
  const filter = quizState.studentId
    ? el('p', {}, `Showing only ${quizState.studentName}'s quizzes `, el('button', { type: 'button', class: 'small', onclick: () => {
      quizState.studentId = null; quizState.studentName = null; quizState.offset = 0; TAB_RENDERERS.quizzes();
    } }, 'Show all'))
    : null;
  const pager = el('div', { class: 'form-row', style: 'margin-top:10px' },
    quizState.offset > 0 ? el('button', { type: 'button', onclick: () => { quizState.offset = Math.max(0, quizState.offset - 50); TAB_RENDERERS.quizzes(); } }, 'Previous') : null,
    list.has_more ? el('button', { type: 'button', onclick: () => { quizState.offset += 50; TAB_RENDERERS.quizzes(); } }, 'Next') : null);
  content().replaceChildren(
    panel('Quizzes by topic',
      el('p', { class: 'muted small' }, 'Students\' "Quiz me" quizzes (not staff tests). The average counts a partly right short answer as half.'),
      topics.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'data' },
          el('thead', {}, el('tr', {}, ['Topic', 'Quizzes', 'Students', 'Average'].map((h) => el('th', {}, h)))), el('tbody', {}, topics)))
        : el('p', { class: 'muted' }, 'No quizzes yet.')),
    panel('Where students miss most',
      el('p', { class: 'muted small' }, 'The slide or notebook section each missed question was written from: worth going over in class or office hours.'),
      summary.missed.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'data' },
          el('thead', {}, el('tr', {}, ['From', 'Missed', ''].map((h) => el('th', {}, h)))), el('tbody', {}, summary.missed.map(missedPlace))))
        : el('p', { class: 'muted' }, 'Nothing missed yet.')),
    (() => {
      const p = panel('', el('p', { class: 'muted small' }, 'Students can mark a quiz question 👎 and say what\'s wrong with it. Tick "Looked at" once you\'ve checked one.'),
        rated.length ? el('div', {}, rated) : el('p', { class: 'muted' }, 'None yet.'));
      p.prepend(ratedHeading);
      return p;
    })(),
    panel('All quizzes', el('p', { class: 'muted small' }, 'Click a row to see every question and the student\'s answers.'), filter,
      rows.length
        ? el('div', { class: 'table-wrap' }, el('table', { class: 'data' },
          el('thead', {}, el('tr', {}, ['Started', 'Student', 'Topic', 'Kind', 'Score', 'Cost'].map((h) => el('th', {}, h)))), el('tbody', {}, rows)))
        : el('p', { class: 'muted' }, 'No quizzes yet.'),
      pager));
};

async function openQuizDetail(id) {
  try {
    const x = await call(`/api/admin/quizzes/${id}`);
    if (currentTab !== 'quizzes') {
      currentTab = 'quizzes';
      document.querySelectorAll('#admin-tabs button').forEach((b) => b.classList.toggle('active', b.dataset.tab === 'quizzes'));
      history.replaceState(null, '', '#quizzes');
    }
    content().replaceChildren(panel(`${x.scope_title} · ${x.kind === 'code' ? 'Code' : 'Concepts'} quiz${x.redo_of ? ' (redo)' : ''}`,
      el('p', {}, el('button', { type: 'button', class: 'small', onclick: () => TAB_RENDERERS.quizzes() }, '← Back to the list'),
        ' ', who(x), ' · started ', formatTime(x.created_at), ` · ${x.total ? quizScore(x) : 'nothing to ask'} · ${money(x.cost_usd, 4)} `,
        el('button', { type: 'button', class: 'small danger', onclick: async () => {
          if (!confirm('Delete this quiz and its answers? This can\'t be undone.')) return;
          try {
            await call(`/api/admin/quizzes/${id}`, { method: 'DELETE' });
            toast('Deleted the quiz');
            await TAB_RENDERERS.quizzes();
          } catch (err) { toast(err.message, true); }
        } }, 'Delete')),
      ...x.questions.map((q, i) => quizQuestionView(q, i + 1))));
  } catch (err) {
    toast(err.message, true);
  }
}

// ================================================================== settings

const EFFORT_LABELS = { '': 'Model default', low: 'Low (cheaper, fine for most questions)', medium: 'Medium', high: 'High (slower and more expensive)' };

TAB_RENDERERS.settings = async function renderSettings() {
  const s = await call('/api/admin/settings');
  const courseIn = el('input', { value: s.course_name });
  const termIn = el('input', { value: s.course_term, placeholder: 'UConn · Fall 2026' });
  const siteIn = el('input', { value: s.site_name, placeholder: 'AI TA' });
  const noteIn = el('textarea', { class: 'prompt', style: 'min-height:110px', maxlength: 2000,
    placeholder: '**What I know**\nI answer from a database of this course\'s materials. ...' });
  noteIn.value = s.welcome_note;
  const noticeIn = el('textarea', { rows: 5, maxlength: 2000 });
  noticeIn.value = s.student_notice || '';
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
        course_name: courseIn.value, course_term: termIn.value, site_name: siteIn.value, welcome_note: noteIn.value,
        student_notice: noticeIn.value,
        id_label: idLabelIn.value, model: modelIn.value, reasoning_effort: effortIn.value,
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
    el('div', { class: 'form-row' },
      el('label', {}, 'Line above the course name on the sign-in page, e.g. school and term (leave empty for none)', termIn),
      el('label', {}, 'Name of the site, shown on the sign-in page and in the browser tab', siteIn)),
    el('label', {}, 'Note on the Ask page, under the example questions, e.g. what the AI can and can\'t see (Markdown: **bold**; leave empty for none)', noteIn),
    el('label', {}, 'Student popup after sign-in (first line is the title, then Markdown). Shown once per browser and student when changed. The AI can also use this notice. Clear to disable.', noticeIn),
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
    document.title = `Admin · ${cfg.site_name || 'AI TA'}`;
  } catch { /* ignore */ }
  document.querySelectorAll('#admin-tabs button').forEach((b) => b.addEventListener('click', () => {
    if (b.dataset.tab === 'conversations') { convState.studentId = null; convState.studentName = null; convState.offset = 0; }
    if (b.dataset.tab === 'quizzes') { quizState.studentId = null; quizState.studentName = null; quizState.offset = 0; }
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
