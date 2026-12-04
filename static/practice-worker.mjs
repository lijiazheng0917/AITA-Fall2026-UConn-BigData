// Runs students' Python code with Pyodide (CPython compiled to WebAssembly), off the main thread.
// Messages in:  {type:'init', base} | {type:'run', id, code, filename} | {type:'file', name, data}
// Messages out: {type:'ready', version} | {type:'fatal', text} | {type:'status', id, text}
//               {type:'stream', id, name, text} | {type:'result', id, value, error, figures} | {type:'file-saved', name}

let pyodide = null;
let runner = null;
let currentId = null;
let initPromise = null;
let chain = Promise.resolve();

const SETUP = String.raw`
import base64, builtins, io, os, sys, traceback, warnings
os.environ.setdefault("MPLBACKEND", "Agg")
warnings.filterwarnings("ignore", message=".*non-interactive.*")
warnings.filterwarnings("ignore", message=".*FigureCanvasAgg.*")
from pyodide.code import eval_code_async

def _aita_no_input(prompt=""):
    raise RuntimeError("input() is not supported in the practice area. Assign the value in your code instead.")

builtins.input = _aita_no_input
_aita_ns = {"__name__": "__main__"}

def _aita_display(value):
    if value is None:
        return None
    html = None
    if hasattr(value, "_repr_html_"):
        try:
            html = value._repr_html_()
        except Exception:
            html = None
    if isinstance(html, str) and html:
        return {"kind": "html", "data": html[:300000]}
    try:
        text = repr(value)
    except Exception as exc:
        text = f"<cannot display: {exc}>"
    return {"kind": "text", "data": text[:100000]}

def _aita_figures():
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return []
    images = []
    for num in plt.get_fignums():
        fig = plt.figure(num)
        buf = io.BytesIO()
        try:
            with warnings.catch_warnings():   # matplotlib-internal warnings aren't the student's concern
                warnings.simplefilter("ignore")
                fig.savefig(buf, format="png", bbox_inches="tight", dpi=100)
            images.append(base64.b64encode(buf.getvalue()).decode("ascii"))
        except Exception as exc:
            print(f"[could not save figure] {exc}", file=sys.stderr)
    plt.close("all")
    return images

def _aita_format_error(exc, filename):
    if isinstance(exc, SyntaxError):
        return "".join(traceback.format_exception_only(type(exc), exc))
    frames = traceback.extract_tb(exc.__traceback__)
    for i, frame in enumerate(frames):
        if frame.filename == filename:
            frames = frames[i:]
            break
    lines = ["Traceback (most recent call last):\n"]
    lines += traceback.format_list(frames)
    lines += traceback.format_exception_only(type(exc), exc)
    return "".join(lines)

async def _aita_run(code, filename):
    result = {"value": None, "error": None, "figures": []}
    try:
        value = await eval_code_async(code, _aita_ns, filename=filename)
        result["value"] = _aita_display(value)
    except BaseException as exc:
        result["error"] = _aita_format_error(exc, filename)
    finally:
        sys.stdout.flush()
        sys.stderr.flush()
    result["figures"] = _aita_figures()
    return result
`;

function post(msg) {
  self.postMessage(msg);
}

function writer(name) {
  const decoder = new TextDecoder();
  return {
    isatty: false,
    write(buffer) {
      const text = decoder.decode(buffer, { stream: true });
      if (text) post({ type: 'stream', id: currentId, name, text });
      return buffer.length;
    },
  };
}

function friendlyLoadMessage(message) {
  const m = /^Loading (.+)$/.exec(message);
  if (m) return `Loading ${m[1]}…`;
  const done = /^Loaded (.+)$/.exec(message);
  if (done) return `Loaded ${done[1]}`;
  return message;
}

async function init(base) {
  const { loadPyodide } = await import(base + 'pyodide.mjs');
  pyodide = await loadPyodide({ indexURL: base });
  pyodide.setStdout(writer('stdout'));
  pyodide.setStderr(writer('stderr'));
  pyodide.setStdin({ error: true });
  await pyodide.runPythonAsync(SETUP);
  runner = pyodide.globals.get('_aita_run');
  post({ type: 'ready', version: pyodide.version });
}

async function run(msg) {
  currentId = msg.id;
  try {
    try {
      await pyodide.loadPackagesFromImports(msg.code, {
        messageCallback: (text) => post({ type: 'status', id: msg.id, text: friendlyLoadMessage(text) }),
        errorCallback: (text) => post({ type: 'status', id: msg.id, text }),
      });
    } catch (err) {
      post({ type: 'stream', id: msg.id, name: 'stderr', text: `Failed to load a library: ${err}\n` });
    }
    let result;
    try {
      const proxy = await runner(msg.code, msg.filename);
      result = proxy.toJs({ dict_converter: Object.fromEntries });
      proxy.destroy();
    } catch (err) {
      result = { value: null, error: String(err), figures: [] };
    }
    post({ type: 'result', id: msg.id, ...result });
  } finally {
    currentId = null;
  }
}

function saveFile(msg) {
  const name = String(msg.name).replace(/[\\/]/g, '_');
  pyodide.FS.writeFile(name, new Uint8Array(msg.data));
  post({ type: 'file-saved', name });
}

self.onmessage = (event) => {
  const msg = event.data;
  if (msg.type === 'init') {
    initPromise = init(msg.base).catch((err) => {
      post({ type: 'fatal', text: String(err && err.message ? err.message : err) });
      throw err;
    });
    return;
  }
  // Everything else runs in order, after Python has loaded.
  chain = chain.then(async () => {
    await initPromise;
    if (msg.type === 'run') await run(msg);
    else if (msg.type === 'file') saveFile(msg);
  }).catch(() => { /* reported via 'fatal' or per-run errors */ });
};
