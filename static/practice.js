'use strict';
/* "Python practice": a small notebook that runs Python in the student's browser (Pyodide in a Web Worker). */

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
  let saveTimer = null;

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

  // ---------------------------------------------------------------- saving & files

  function snapshot() {
    return cells.map((c) => ({ type: c.type, source: c.type === 'code' ? c.cm.getValue() : c.source }));
  }

  function scheduleSave() {
    clearTimeout(saveTimer);
    saveTimer = setTimeout(() => {
      try { localStorage.setItem(storageKey, JSON.stringify({ cells: snapshot() })); } catch { /* storage full */ }
    }, 400);
  }

  function restore() {
    try {
      const saved = JSON.parse(localStorage.getItem(storageKey) || 'null');
      if (saved && Array.isArray(saved.cells) && saved.cells.length) return saved.cells;
    } catch { /* ignore */ }
    return [{ type: 'code', source: STARTER }];
  }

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
    const a = el('a', { href: URL.createObjectURL(blob), download: 'practice.ipynb' });
    document.body.append(a);
    a.click();
    a.remove();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  }

  async function loadNotebookList() {
    const select = $('#py-notebooks');
    try {
      const items = await api('/api/notebooks');
      let group = null;
      let folder;
      for (const nb of items) {
        if (nb.folder !== folder) {
          folder = nb.folder;
          group = el('optgroup', { label: folder ? folder.replace(/[-_]+/g, ' ') : 'Notebooks' });
          select.append(group);
        }
        const stem = nb.name.split('/').pop().replace(/\.ipynb$/i, '');
        const label = (nb.title && nb.title !== stem ? `${nb.title} (${stem})` : stem)
          + (nb.unsupported.length ? ` — needs ${nb.unsupported.join(', ')}` : '');
        group.append(el('option', { value: nb.name }, label));
      }
      if (!items.length) select.append(el('option', { value: '', disabled: true }, '(no course notebooks yet)'));
    } catch { /* not fatal */ }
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

  async function openNotebook(name) {
    if (!name) return;
    const hasWork = cells.some((c) => c.type === 'code' && c.cm.getValue().trim() && c.cm.getValue() !== STARTER);
    if (hasWork && !confirm(`Opening "${name}" replaces what's in the practice area. Continue?\n(Use "Download .ipynb" first to keep your work.)`)) return;
    try {
      const nb = await api(`/api/notebooks/${encodeURIComponent(name)}`);
      setCells(nb.cells);
      showBanner(nb.unsupported);
      window.scrollTo(0, 0);
      $('#practice-view').scrollTop = 0;
      toast(`Opened ${nb.title || name}. Run the cells one by one (Shift + Enter).`);
    } catch (err) {
      toast(err.message, true);
    }
  }

  /** Load a notebook from elsewhere on the site (an assignment handout or submission), with its data files. */
  async function openNotebookData({ title, cells: list, dataFiles = [] }) {
    const hasWork = cells.some((c) => c.type === 'code' && c.cm.getValue().trim() && c.cm.getValue() !== STARTER);
    if (hasWork && !confirm(`Opening "${title}" replaces what's in the practice area. Continue?\n(Use "Download .ipynb" first to keep your work.)`)) return;
    setCells(list);
    showBanner([]);
    $('#practice-view').scrollTop = 0;
    for (const f of dataFiles) {
      try {
        const data = await (await fetch(f.url, { credentials: 'same-origin' })).arrayBuffer();
        uploaded.set(f.name, data);
        if (worker) sendFile(f.name, data);
      } catch { toast(`Couldn't load the data file ${f.name}`, true); }
    }
    toast(`Opened ${title}. Run the cells with Shift + Enter.`);
  }

  // ---------------------------------------------------------------- public

  function start(options = {}) {
    storageKey = options.storageKey || storageKey;
    setCells(restore());
    $('#py-run-all').addEventListener('click', runAll);
    $('#py-add').addEventListener('click', () => addCell('code', '', selected).cm.focus());
    $('#py-restart').addEventListener('click', restart);
    $('#py-clear').addEventListener('click', () => {
      if (confirm('Delete all cells in the practice area?')) { setCells([{ type: 'code', source: '' }]); showBanner([]); }
    });
    $('#py-download').addEventListener('click', downloadNotebook);
    $('#py-upload').addEventListener('click', () => $('#py-upload-input').click());
    $('#py-upload-input').addEventListener('change', (ev) => {
      uploadFiles([...ev.target.files]);
      ev.target.value = '';
    });
    $('#py-notebooks').addEventListener('change', (ev) => {
      openNotebook(ev.target.value);
      ev.target.value = '';
    });
    loadNotebookList();
    startWorker();
  }

  return { start, openNotebookData };
})();
