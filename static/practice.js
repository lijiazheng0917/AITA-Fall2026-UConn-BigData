'use strict';
/* "Python practice": notebooks that run Python in the student's browser (Pyodide in a Web Worker).
   The list on the left has the student's own notebooks and the course notebooks. Everything they change is
   saved for them on the server: their own notebooks, and their own copy of any course or assignment notebook. */

const Practice = (() => {
  const PYODIDE_VERSION = '314.0.8';   // keep in sync with scripts/fetch_pyodide.py
  const STARTER = '# Write Python here and press Shift + Enter to run it\nimport numpy as np\n\nx = np.arange(5)\nx ** 2';

  let worker = null;
  let ready = false;
  let storageKey = 'aita-practice';
  let cells = [];
  let selected = null;
  let nextCellId = 1;
  let runSeq = 0;
  let execCount = 0;
  let generation = 0;               // bumped on restart, so a running "Run all" stops
  const pending = new Map();        // run id -> { cell, resolve }
  const uploaded = new Map();       // file name -> ArrayBuffer (re-sent after a restart)

  // The open notebook and the lists on the left.
  let doc = null;                   // { id (null until saved), title, source, dataFiles, unsupported }
  let mine = [];                    // saved notebooks: [{ id, title, source, updated_at }]
  let course = [];                  // course notebooks: [{ name, title, folder, unsupported }]
  let filling = false;              // while a notebook's cells are put on the page (that isn't an edit)
  let dirty = false;
  let saveTimer = null;
  let saving = null;
  let startup = null;
  let explicitOpen = false;         // something asked to open a notebook while the list was still loading

  // ---------------------------------------------------------------- worker

  function setStatus(text, kind = '') {
    $('#py-status').textContent = text;
    $('#py-dot').className = 'dot ' + kind;
  }

  function startWorker() {
    ready = false;
    worker = new Worker('/static/practice-worker.mjs', { type: 'module' });
    worker.onmessage = (ev) => onMessage(ev.data);
    worker.onerror = (ev) => {
      setStatus('Python crashed: ' + (ev.message || 'unknown error') + '. Click "Restart Python".', 'error');
      failPending('Python crashed. Click "Restart Python" and run the cell again.');
    };
    setStatus('Starting Python (about 10 MB the first time, faster after that)…', 'busy');
    worker.postMessage({ type: 'init', base: `/pyodide/${PYODIDE_VERSION}/` });
    for (const [name, data] of uploaded) sendFile(name, data);
  }

  function restart() {
    generation += 1;
    if (worker) worker.terminate();
    failPending('Stopped: Python was restarted, so variables from earlier cells need to be run again.');
    execCount = 0;
    for (const cell of cells) if (cell.type === 'code') cell.gutter.textContent = '[ ]';
    startWorker();
  }

  function failPending(message) {
    for (const [, p] of pending) {
      p.cell.statusEl.textContent = 'Interrupted';
      p.cell.gutter.textContent = '[ ]';
      appendOutput(p.cell, el('pre', { class: 'out-error' }, message));
      p.resolve(false);
    }
    pending.clear();
    updateRunButtons();
  }

  function onMessage(msg) {
    if (msg.type === 'ready') {
      ready = true;
      setStatus('Python is ready', 'ready');
      return;
    }
    if (msg.type === 'fatal') {
      setStatus('Python failed to load: ' + msg.text, 'error');
      failPending('Python failed to load. Check your connection and click "Restart Python".');
      return;
    }
    if (msg.type === 'file-saved') {
      toast(`Uploaded ${msg.name}. Read it with open('${msg.name}') or pd.read_csv('${msg.name}').`);
      return;
    }
    const p = pending.get(msg.id);
    if (!p) return;
    const cell = p.cell;
    if (msg.type === 'status') {
      cell.statusEl.textContent = msg.text;
    } else if (msg.type === 'stream') {
      appendStream(cell, msg.name, msg.text);
    } else if (msg.type === 'display') {
      appendOutput(cell, richNode(msg.kind, msg.data));
    } else if (msg.type === 'result') {
      pending.delete(msg.id);
      execCount += 1;
      cell.gutter.textContent = `[${execCount}]`;
      if (msg.value) appendOutput(cell, richNode(msg.value.kind, msg.value.data));
      for (const png of msg.figures || []) {
        appendOutput(cell, el('img', { class: 'out-img', alt: 'figure', src: `data:image/png;base64,${png}` }));
      }
      if (msg.error) appendOutput(cell, el('pre', { class: 'out-error' }, msg.error));
      cell.lastError = msg.error || '';
      cell.statusEl.textContent = msg.error ? 'Error' : 'Done';
      if (!pending.size) setStatus('Python is ready', 'ready');
      updateRunButtons();
      p.resolve(!msg.error);
    }
  }

  // ---------------------------------------------------------------- outputs

  function appendOutput(cell, node) {
    cell.outputs.append(node);
  }

  function richNode(kind, data) {
    return outputNode(kind, data);   // shared with the read-only notebook views
  }

  function appendStream(cell, name, text) {
    const last = cell.outputs.lastElementChild;
    const cls = name === 'stderr' ? 'out-text out-stderr' : 'out-text';
    if (last && last.tagName === 'PRE' && last.className === cls && last.dataset.stream === '1') {
      last.textContent += text;
    } else {
      appendOutput(cell, el('pre', { class: cls, dataset: { stream: '1' } }, text));
    }
  }

  function clearOutputs(cell) {
    cell.outputs.replaceChildren();
    cell.lastError = '';
  }

  function outputText(cell) {
    return [...cell.outputs.querySelectorAll('pre')].map((p) => p.textContent).join('\n').trim();
  }

  // ---------------------------------------------------------------- running

  function updateRunButtons() {
    for (const cell of cells) {
      if (cell.type !== 'code') continue;
      const running = [...pending.values()].some((p) => p.cell === cell);
      cell.runBtn.textContent = running ? '■ Stop' : '▶ Run';
      cell.runBtn.title = running ? 'Stop (restarts Python; earlier cells must be run again)' : 'Run (Shift + Enter)';
    }
  }

  function runCell(cell) {
    if (cell.type !== 'code') return Promise.resolve(true);
    if (!worker) startWorker();
    const code = cell.cm.getValue();
    clearOutputs(cell);
    cell.gutter.textContent = '[*]';
    cell.statusEl.textContent = ready ? 'Running…' : 'Waiting for Python to start…';
    if (ready) setStatus('Running…', 'busy');
    const result = new Promise((resolve) => {
      const id = 'r' + (++runSeq);
      pending.set(id, { cell, resolve });
      worker.postMessage({ type: 'run', id, code, filename: `cell${cell.id}.py` });
    });
    updateRunButtons();
    return result;
  }

  async function runAll() {
    // Keeps going after errors: lecture notebooks often raise errors on purpose to make a point.
    const gen = generation;
    let errors = 0;
    for (const cell of cells) {
      if (cell.type !== 'code') continue;
      const ok = await runCell(cell);
      if (generation !== gen) return;          // Python was restarted or stopped
      if (!ok) errors += 1;
    }
    if (errors) toast(`Done. ${errors} cell${errors === 1 ? '' : 's'} raised an error; scroll up to see why (some notebooks show errors on purpose).`);
  }

  function runAndAdvance(cell) {
    runCell(cell);
    const idx = cells.indexOf(cell);
    const next = cells.slice(idx + 1).find((c) => c.type === 'code');
    if (next) {
      selectCell(next);
      next.cm.focus();
    } else {
      addCell('code', '', cell).cm.focus();
    }
  }

  // ---------------------------------------------------------------- cells

  function selectCell(cell) {
    if (selected) selected.node.classList.remove('selected');
    selected = cell;
    cell.node.classList.add('selected');
  }

  function askTutorAbout(cell) {
    const code = cell.cm.getValue().trim();
    let out = outputText(cell);
    if (out.length > 1500) out = out.slice(0, 1500) + '\n… (truncated)';
    let text = `I ran this code in the practice area:\n\`\`\`python\n${code}\n\`\`\`\n`;
    if (out) text += `${cell.lastError ? 'It failed with' : 'Output'}:\n\`\`\`\n${out}\n\`\`\`\n`;
    text += 'My question: ';
    window.askTutor(text);
  }

  function makeCodeCell(source, savedOutputs = []) {
    const cell = { id: nextCellId++, type: 'code', lastError: '' };
    cell.gutter = el('div', { class: 'cell-gutter' }, '[ ]');
    const editorHost = el('div');
    cell.outputs = el('div', { class: 'outputs' });
    cell.statusEl = el('span', { class: 'status' });
    cell.runBtn = el('button', { type: 'button', class: 'small primary', onclick: () => {
      const running = [...pending.values()].some((p) => p.cell === cell);
      if (running) restart(); else runCell(cell);
    } }, '▶ Run');
    const actions = el('div', { class: 'cell-actions' },
      cell.runBtn,
      el('button', { type: 'button', class: 'small', onclick: () => askTutorAbout(cell), title: 'Copy the code and output into the chat' }, 'Ask the AI TA'),
      el('button', { type: 'button', class: 'small ghost', onclick: () => addCell('code', '', cell).cm.focus() }, '+ Insert below'),
      el('button', { type: 'button', class: 'small ghost danger', onclick: () => removeCell(cell) }, 'Delete'),
      cell.statusEl);
    cell.node = el('div', { class: 'cell' }, cell.gutter, el('div', { class: 'cell-box' }, editorHost, actions, cell.outputs));
    cell.node.addEventListener('mousedown', () => selectCell(cell));
    cell.cm = CodeMirror(editorHost, {
      value: source, mode: 'python', lineNumbers: true, indentUnit: 4, tabSize: 4,
      viewportMargin: Infinity, matchBrackets: true, autoCloseBrackets: true,
      extraKeys: {
        'Shift-Enter': () => runAndAdvance(cell),
        'Ctrl-Enter': () => runCell(cell),
        'Cmd-Enter': () => runCell(cell),
        Tab: (cm) => (cm.somethingSelected() ? cm.indentSelection('add') : cm.replaceSelection('    ', 'end')),
        'Shift-Tab': (cm) => cm.indentSelection('subtract'),
        'Cmd-/': 'toggleComment',
        'Ctrl-/': 'toggleComment',
      },
    });
    cell.cm.on('change', scheduleSave);
    cell.cm.on('focus', () => selectCell(cell));
    if (savedOutputs.length) {
      const saved = el('div', { class: 'saved-output' }, el('div', { class: 'saved-label' }, 'Output saved in the course notebook (run the cell to get your own)'));
      for (const o of savedOutputs) saved.append(richNode(o.kind, o.data));
      cell.outputs.append(saved);
    }
    return cell;
  }

  function makeMarkdownCell(source) {
    const cell = { id: nextCellId++, type: 'markdown', source };
    const body = el('div', { class: 'md md-cell' });
    body.innerHTML = renderMarkdown(source);
    const actions = el('div', { class: 'cell-actions' },
      el('span', { class: 'status' }, 'Text'),
      el('button', { type: 'button', class: 'small ghost danger', onclick: () => removeCell(cell) }, 'Delete'));
    cell.node = el('div', { class: 'cell' }, el('div', { class: 'cell-gutter' }), el('div', { class: 'cell-box' }, body, actions));
    cell.node.addEventListener('mousedown', () => selectCell(cell));
    return cell;
  }

  function addCell(type, source, after = null, savedOutputs = []) {
    const cell = type === 'markdown' ? makeMarkdownCell(source) : makeCodeCell(source, savedOutputs);
    if (after && cells.includes(after)) {
      cells.splice(cells.indexOf(after) + 1, 0, cell);
      after.node.after(cell.node);
    } else {
      cells.push(cell);
      $('#cells').append(cell.node);
    }
    if (cell.cm) cell.cm.refresh();
    selectCell(cell);
    scheduleSave();
    return cell;
  }

  function removeCell(cell) {
    const idx = cells.indexOf(cell);
    if (idx < 0) return;
    cells.splice(idx, 1);
    cell.node.remove();
    if (!cells.length) addCell('code', '');
    scheduleSave();
  }

  function setCells(list) {
    cells = [];
    selected = null;
    $('#cells').replaceChildren();
    for (const c of list) addCell(c.type === 'markdown' ? 'markdown' : 'code', c.source || '', null, c.outputs || []);
    if (!cells.length) addCell('code', '');
  }

  function snapshot() {
    return cells.map((c) => ({ type: c.type, source: c.type === 'code' ? c.cm.getValue() : c.source }));
  }

  // ---------------------------------------------------------------- saving (to the server, for this person)

  function note(text) {
    $('#nb-save').textContent = text;
  }

  function scheduleSave() {
    if (filling || !doc) return;
    dirty = true;
    note('Saving…');
    clearTimeout(saveTimer);
    saveTimer = setTimeout(save, 800);
  }

  async function save() {
    clearTimeout(saveTimer);
    while (saving) await saving;                 // one save at a time
    if (!doc || !dirty) return;
    const target = doc;
    const body = { title: target.title, cells: snapshot() };
    dirty = false;
    saving = (async () => {
      try {
        if (target.id) {
          await api(`/api/practice/notebooks/${target.id}`, { method: 'PUT', body });
        } else {
          const made = await api('/api/practice/notebooks', {
            method: 'POST', body: { ...body, source: target.source, data_files: target.dataFiles },
          });
          target.id = made.id;
          if (!made.created) await api(`/api/practice/notebooks/${made.id}`, { method: 'PUT', body });
          await refreshMine();
          if (doc === target) showDocControls();
          renderList();
        }
        if (doc === target) note('Saved');
      } catch (err) {
        if (err.status === 401) { logoutToLogin(); return; }
        if (doc === target) {
          dirty = true;
          note('Not saved yet; trying again…');
          saveTimer = setTimeout(save, 5000);
        }
      }
    })();
    try { await saving; } finally { saving = null; }
  }

  async function refreshMine() {
    try { mine = await api('/api/practice/notebooks'); } catch { /* keep the old list */ }
  }

  // ---------------------------------------------------------------- the list on the left

  function stem(name) {
    return name.split('/').pop().replace(/\.ipynb$/i, '');
  }

  function courseLabel(nb) {
    return nb.title && nb.title !== stem(nb.name) ? nb.title : stem(nb.name);
  }

  function isCourseCopy(n) {
    return (n.source || '').startsWith('course:');
  }

  function listItem(label, meta, active, onclick) {
    return el('button', { type: 'button', class: 'deck-item' + (active ? ' active' : ''), onclick },
      label, meta ? el('span', { class: 'meta' }, meta) : null);
  }

  function renderList() {
    const box = $('#nb-list');
    box.replaceChildren(el('div', { class: 'nb-section' }, el('span', {}, 'My notebooks'),
      el('button', { type: 'button', class: 'small', id: 'nb-new', onclick: newNotebook }, '+ New')));
    const own = mine.filter((n) => !isCourseCopy(n));
    const scratch = doc && !doc.id && !doc.source;
    if (scratch) box.append(listItem(doc.title, 'saved once you change something', true, null));
    if (!own.length && !scratch) {
      box.append(el('div', { class: 'muted small nb-empty-list' }, 'Click "+ New" to start a notebook of your own.'));
    }
    for (const n of own) {
      const meta = n.source ? 'from an assignment' : `saved ${formatTime(n.updated_at)}`;
      box.append(listItem(n.title, meta, !!doc && doc.id === n.id, () => switchTo(() => openSaved(n.id))));
    }
    box.append(el('div', { class: 'nb-section' }, el('span', {}, 'Course notebooks')));
    if (!course.length) box.append(el('div', { class: 'muted small nb-empty-list' }, 'None yet.'));
    let folder;
    for (const nb of course) {
      if (nb.folder !== folder) {
        folder = nb.folder;
        if (folder) box.append(el('div', { class: 'deck-group' }, folder.split('/').pop().replace(/[-_]+/g, ' ')));
      }
      const edited = mine.some((n) => n.source === `course:${nb.name}`);
      const meta = [edited ? 'edited' : '', nb.unsupported.length ? `needs ${nb.unsupported.join(', ')}` : ''].filter(Boolean).join(' · ');
      box.append(listItem(courseLabel(nb), meta, !!doc && doc.source === `course:${nb.name}`,
        () => switchTo(() => openCourse(nb.name))));
    }
  }

  async function loadCourseList() {
    try { course = await api('/api/notebooks'); } catch { course = []; }
  }

  // ---------------------------------------------------------------- opening notebooks

  function remember() {
    if (!doc) return;
    const last = doc.source && isCourseCopy(doc) ? { course: doc.source.slice(7) } : doc.id ? { id: doc.id } : null;
    try { localStorage.setItem(`${storageKey}:last`, JSON.stringify(last)); } catch { /* storage full */ }
  }

  function showDocControls() {
    const title = $('#nb-title');
    title.value = doc.title;
    title.readOnly = !!doc.source;                  // copies keep the original's name
    const copyOfCourse = !!doc.id && isCourseCopy(doc);
    $('#nb-revert').classList.toggle('hidden', !copyOfCourse);
    $('#nb-delete').classList.toggle('hidden', !doc.id || isCourseCopy(doc));
  }

  /** Put a notebook on the page. `d`: { id, title, source, dataFiles, unsupported }. */
  function showDoc(d, list) {
    doc = d;
    filling = true;
    try { setCells(list); } finally { filling = false; }
    dirty = false;
    showDocControls();
    showBanner(d.unsupported || []);
    if (d.id) note('Saved');
    else if (isCourseCopy(d)) note('Your changes are saved as your own copy');
    else if (d.source) note('Your changes are saved under My notebooks');
    else note('');
    $('#practice-main').scrollTop = 0;
  }

  /** Save what's open, then open something else in a fresh Python (like a new Jupyter kernel). */
  async function switchTo(open) {
    await save();
    if (dirty && !confirm('Your latest changes couldn\'t be saved (check your connection). Open the other notebook anyway?')) return;
    if (execCount > 0 || pending.size) restart();
    try {
      await open();
    } catch (err) {
      if (err.status === 401) { logoutToLogin(); return; }
      toast(err.message, true);
    }
    renderList();
    remember();
  }

  async function openSaved(id) {
    const n = await api(`/api/practice/notebooks/${id}`);
    const original = isCourseCopy(n) ? course.find((c) => `course:${c.name}` === n.source) : null;
    showDoc({ id: n.id, title: n.title, source: n.source, dataFiles: n.data_files || [],
      unsupported: original ? original.unsupported : [] }, n.cells);
    await loadDataFiles(n.data_files || []);
  }

  async function openCourse(name) {
    const copy = mine.find((n) => n.source === `course:${name}`);
    if (copy) return openSaved(copy.id);
    const nb = await api(`/api/notebooks/${encodeURIComponent(name)}`);
    showDoc({ id: null, title: courseLabel({ name, title: nb.title }), source: `course:${name}`, dataFiles: [],
      unsupported: nb.unsupported || [] }, nb.cells);
  }

  function untitledName() {
    const taken = new Set(mine.map((n) => n.title));
    if (!taken.has('Untitled')) return 'Untitled';
    for (let i = 2; ; i += 1) if (!taken.has(`Untitled ${i}`)) return `Untitled ${i}`;
  }

  async function newNotebook() {
    await switchTo(async () => {
      const title = untitledName();
      const start = [{ type: 'code', source: '' }];
      const made = await api('/api/practice/notebooks', { method: 'POST', body: { title, cells: start } });
      await refreshMine();
      showDoc({ id: made.id, title, source: null, dataFiles: [], unsupported: [] }, start);
    });
    $('#nb-title').focus();
    $('#nb-title').select();
  }

  async function rename() {
    if (!doc || doc.source) return;
    const title = $('#nb-title').value.trim() || 'Untitled';
    $('#nb-title').value = title;
    if (title === doc.title) return;
    doc.title = title;
    if (!doc.id) { renderList(); return; }       // saved with this name on the first change
    try {
      await api(`/api/practice/notebooks/${doc.id}`, { method: 'PUT', body: { title } });
      await refreshMine();
      renderList();
    } catch (err) { toast(err.message, true); }
  }

  async function deleteNotebook() {
    if (!doc || !doc.id) return;
    if (!confirm(`Delete "${doc.title}"? This can't be undone.`)) return;
    try {
      await api(`/api/practice/notebooks/${doc.id}`, { method: 'DELETE' });
    } catch (err) { toast(err.message, true); return; }
    dirty = false;
    await refreshMine();
    const next = mine.find((n) => !isCourseCopy(n));
    doc = null;
    if (next) await switchTo(() => openSaved(next.id));
    else { showDoc({ id: null, title: 'Untitled', source: null, dataFiles: [], unsupported: [] }, [{ type: 'code', source: STARTER }]); renderList(); remember(); }
  }

  async function revertToOriginal() {
    if (!doc || !doc.id || !isCourseCopy(doc)) return;
    if (!confirm('Discard your changes to this notebook and go back to the course\'s original?')) return;
    const name = doc.source.slice(7);
    try {
      await api(`/api/practice/notebooks/${doc.id}`, { method: 'DELETE' });
    } catch (err) { toast(err.message, true); return; }
    dirty = false;
    await refreshMine();
    await switchTo(() => openCourse(name));
  }

  // ---------------------------------------------------------------- files

  function sendFile(name, data) {
    worker.postMessage({ type: 'file', name, data: data.slice(0) });
  }

  async function uploadFiles(fileList) {
    if (!worker) startWorker();
    for (const file of fileList) {
      if (file.size > 50 * 1024 * 1024) {
        toast(`${file.name} is larger than 50 MB`, true);
        continue;
      }
      const data = await file.arrayBuffer();
      uploaded.set(file.name, data);
      sendFile(file.name, data);
    }
  }

  async function loadDataFiles(files) {
    for (const f of files) {
      try {
        const data = await (await fetch(f.url, { credentials: 'same-origin' })).arrayBuffer();
        uploaded.set(f.name, data);
        if (worker) sendFile(f.name, data);
      } catch { toast(`Couldn't load the data file ${f.name}`, true); }
    }
  }

  function downloadNotebook() {
    const lines = (s) => s.split(/(?<=\n)/);
    const nb = {
      nbformat: 4, nbformat_minor: 4,
      metadata: { kernelspec: { name: 'python3', display_name: 'Python 3', language: 'python' }, language_info: { name: 'python' } },
      cells: snapshot().map((c) => c.type === 'code'
        ? { cell_type: 'code', metadata: {}, execution_count: null, outputs: [], source: lines(c.source) }
        : { cell_type: 'markdown', metadata: {}, source: lines(c.source) }),
    };
    const blob = new Blob([JSON.stringify(nb, null, 1)], { type: 'application/x-ipynb+json' });
    const name = `${((doc && doc.title) || 'practice').replace(/[\\/:*?"<>|]+/g, '_')}.ipynb`;
    const a = el('a', { href: URL.createObjectURL(blob), download: name });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  function showBanner(unsupported) {
    const banner = $('#py-banner');
    if (!unsupported || !unsupported.length) {
      banner.classList.add('hidden');
      return;
    }
    banner.textContent = `This notebook uses ${unsupported.join(', ')}, which can't run in the browser. `
      + 'You can read the code and the saved outputs here, or click "Download .ipynb" and run it in Google Colab or on your own computer.';
    banner.classList.remove('hidden');
  }

  // ---------------------------------------------------------------- the old single practice area

  /** Before notebooks were saved on the server, the practice area kept one notebook in this browser. */
  async function moveOldWorkspace() {
    let old = null;
    try { old = JSON.parse(localStorage.getItem(storageKey) || 'null'); } catch { /* ignore */ }
    const list = old && Array.isArray(old.cells) ? old.cells : [];
    const real = list.some((c) => c.type !== 'markdown' && String(c.source || '').trim() && c.source !== STARTER);
    if (!real) { localStorage.removeItem(storageKey); return; }
    try {
      await api('/api/practice/notebooks', { method: 'POST', body: {
        title: 'My practice',
        cells: list.map((c) => ({ type: c.type === 'markdown' ? 'markdown' : 'code', source: String(c.source || '') })),
      } });
      localStorage.removeItem(storageKey);
      await refreshMine();
    } catch { /* try again next time */ }
  }

  async function openFirst() {
    if (explicitOpen) return;
    let last = null;
    try { last = JSON.parse(localStorage.getItem(`${storageKey}:last`) || 'null'); } catch { /* ignore */ }
    try {
      if (last && last.id && mine.some((n) => n.id === last.id)) return await switchTo(() => openSaved(last.id));
      if (last && last.course && course.some((c) => c.name === last.course)) return await switchTo(() => openCourse(last.course));
      const recent = mine.find((n) => !isCourseCopy(n));
      if (recent) return await switchTo(() => openSaved(recent.id));
    } catch { /* fall back to a new notebook */ }
    showDoc({ id: null, title: 'Untitled', source: null, dataFiles: [], unsupported: [] }, [{ type: 'code', source: STARTER }]);
    renderList();
  }

  // ---------------------------------------------------------------- public

  function start(options = {}) {
    storageKey = options.storageKey || storageKey;
    $('#py-run-all').addEventListener('click', runAll);
    $('#py-add').addEventListener('click', () => addCell('code', '', selected).cm.focus());
    $('#py-restart').addEventListener('click', restart);
    $('#py-clear').addEventListener('click', () => {
      if (confirm('Delete all cells in this notebook?')) { setCells([{ type: 'code', source: '' }]); showBanner([]); }
    });
    $('#py-download').addEventListener('click', downloadNotebook);
    $('#py-upload').addEventListener('click', () => $('#py-upload-input').click());
    $('#py-upload-input').addEventListener('change', (ev) => {
      uploadFiles([...ev.target.files]);
      ev.target.value = '';
    });
    const title = $('#nb-title');
    title.addEventListener('change', rename);
    title.addEventListener('keydown', (ev) => { if (ev.key === 'Enter') { ev.preventDefault(); title.blur(); } });
    $('#nb-delete').addEventListener('click', deleteNotebook);
    $('#nb-revert').addEventListener('click', revertToOriginal);
    window.addEventListener('beforeunload', (ev) => {
      if (!dirty) return;
      save();                     // asks before leaving with a change that isn't saved yet
      ev.preventDefault();
      ev.returnValue = '';
    });
    startWorker();
    startup = (async () => {
      $('#nb-list').replaceChildren(el('div', { class: 'muted small', style: 'padding:8px' }, 'Loading…'));
      await Promise.all([refreshMine(), loadCourseList()]);
      await moveOldWorkspace();
      await openFirst();
    })();
    return startup;
  }

  /** Open a notebook from elsewhere on the site (an assignment handout or submission), with its data files. */
  async function openNotebookData({ title, cells: list, dataFiles = [], source = null }) {
    explicitOpen = true;
    await startup;
    await switchTo(async () => {
      const copy = source && mine.find((n) => n.source === source);
      if (copy) {
        await openSaved(copy.id);
        toast(`Opened your saved copy of ${title}.`);
        return;
      }
      showDoc({ id: null, title, source, dataFiles: dataFiles.map((f) => ({ name: f.name, url: f.url })), unsupported: [] }, list);
      await loadDataFiles(dataFiles);
      toast(`Opened ${title}. Run the cells with Shift + Enter.`);
    });
  }

  return { start, openNotebookData };
})();
