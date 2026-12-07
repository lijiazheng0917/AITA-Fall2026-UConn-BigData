// Runs students' Python code with Pyodide (CPython compiled to WebAssembly), off the main thread.
// Messages in:  {type:'init', base} | {type:'run', id, code, filename, fresh} | {type:'file', name, data}
//               (fresh: run in a namespace of its own, as Quiz me does, instead of the notebook's)
// Messages out: {type:'ready', version} | {type:'fatal', text} | {type:'status', id, text}
//               {type:'stream', id, name, text} | {type:'display', id, kind, data}
//               {type:'result', id, value, error, figures} | {type:'file-saved', name}

let pyodide = null;
let runner = null;
let transform = null;
let currentId = null;
let initPromise = null;
let chain = Promise.resolve();

// A minimal stand-in for IPython.display, so course notebooks that use it run in the browser.
const IPYTHON_DISPLAY = String.raw`
import base64 as _b64
import os as _os
from aita_runtime import display

__all__ = ["display", "Image", "HTML", "Markdown", "Math", "Latex", "clear_output"]


class HTML:
    def __init__(self, data=None, **kwargs):
        self.data = data or ""

    def _repr_html_(self):
        return self.data


class Markdown:
    def __init__(self, data=None, **kwargs):
        self.data = data or ""

    def _repr_markdown_(self):
        return self.data


class Math:
    def __init__(self, data=None, **kwargs):
        self.data = data or ""

    def _repr_markdown_(self):
        return "$$" + self.data.strip("$") + "$$"


Latex = Math


class Image:
    def __init__(self, data=None, url=None, filename=None, format=None, **kwargs):
        if isinstance(data, str) and data.startswith(("http://", "https://")):
            url, data = data, None
        elif isinstance(data, str) and filename is None:
            filename, data = data, None
        self.url, self.data, self.format = url, data, format
        if filename:
            with open(filename, "rb") as f:
                self.data = f.read()
            self.format = format or ("jpeg" if filename.lower().endswith((".jpg", ".jpeg")) else "png")

    def _aita_rich(self):
        if self.data:
            kind = "jpeg" if (self.format or "").lower() in ("jpeg", "jpg") else "png"
            return kind, _b64.b64encode(self.data).decode("ascii")
        if self.url:
            return "text", f"[image from {self.url}: loading images from the internet isn't available in the practice area]"
        return "text", "<Image>"


def clear_output(wait=False):
    pass
`;

const SETUP = String.raw`
import base64, builtins, io, os, re, sys, time, timeit, traceback, types, warnings
os.environ.setdefault("MPLBACKEND", "Agg")
warnings.filterwarnings("ignore", message=".*non-interactive.*")
warnings.filterwarnings("ignore", message=".*FigureCanvasAgg.*")
from pyodide.code import eval_code_async
import aita_bridge

_aita_ns = {"__name__": "__main__"}


def _aita_no_input(prompt=""):
    raise RuntimeError("input() is not supported in the practice area. Assign the value in your code instead.")


builtins.input = _aita_no_input


# ---- rich display
def _aita_png(fig):
    buf = io.BytesIO()
    with warnings.catch_warnings():   # matplotlib-internal warnings aren't the student's concern
        warnings.simplefilter("ignore")
        fig.savefig(buf, format="png", bbox_inches="tight", dpi=100)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _aita_rich(value):
    if hasattr(value, "_aita_rich"):
        return value._aita_rich()
    figure_mod = sys.modules.get("matplotlib.figure")
    if figure_mod is not None and isinstance(value, figure_mod.Figure):
        data = _aita_png(value)
        sys.modules["matplotlib.pyplot"].close(value)
        return "png", data
    for method, kind in (("_repr_html_", "html"), ("_repr_markdown_", "markdown"), ("_repr_latex_", "markdown"), ("_repr_png_", "png")):
        if hasattr(value, method):
            try:
                out = getattr(value, method)()
            except Exception:
                out = None
            if out:
                if kind == "html" and isinstance(out, str) and "sk-text-repr-fallback" in out:
                    break   # scikit-learn's drawing of a model needs Jupyter's scripts: show its plain repr instead
                if kind == "png" and isinstance(out, bytes):
                    out = base64.b64encode(out).decode("ascii")
                return kind, out[:300000] if isinstance(out, str) else out
    try:
        text = repr(value)
    except Exception as exc:
        text = f"<cannot display: {exc}>"
    return "text", text[:100000]


def display(*objs, **kwargs):
    for obj in objs:
        kind, data = _aita_rich(obj)
        aita_bridge.display(kind, data)


builtins.display = display
_runtime = types.ModuleType("aita_runtime")
_runtime.display = display
sys.modules["aita_runtime"] = _runtime
os.makedirs("/aita_shims/IPython", exist_ok=True)
with open("/aita_shims/IPython/__init__.py", "w") as _f:
    _f.write("from IPython.display import display\n")
with open("/aita_shims/IPython/display.py", "w") as _f:
    _f.write(aita_bridge.ipython_display_source)
sys.path.insert(0, "/aita_shims")


# ---- IPython magics and shell commands
def _aita_fmt_seconds(sec):
    for unit, scale in (("s", 1), ("ms", 1e3), ("µs", 1e6), ("ns", 1e9)):
        if sec * scale >= 1:
            return f"{sec * scale:.3g} {unit}"
    return f"{sec * 1e9:.3g} ns"


def _aita_timeit(stmt):
    timer = timeit.Timer(stmt, globals=_aita_ns)
    number, _ = timer.autorange()
    runs = [timer.timeit(number) / number for _ in range(3)]
    print(f"{_aita_fmt_seconds(sum(runs) / len(runs))} per loop (mean of 3 runs, {number:,} loops each)")


def _aita_time(stmt):
    start = time.perf_counter()
    try:
        result = eval(compile(stmt, "<time>", "eval"), _aita_ns)
    except SyntaxError:
        exec(compile(stmt, "<time>", "exec"), _aita_ns)
        result = None
    print(f"Wall time: {_aita_fmt_seconds(time.perf_counter() - start)}")
    return result


_aita_ns.update(_aita_timeit=_aita_timeit, _aita_time=_aita_time)   # rewritten magics call these


_MAGIC = re.compile(r"^(\s*)(%{1,2}|!)(.*)$")
_IGNORED_MAGICS = {"matplotlib", "config", "load_ext", "reload_ext", "autoreload", "pylab", "precision"}


def _aita_note(text):
    return f"print({('[practice area] ' + text)!r})"


def _aita_transform(code):
    stripped = code.lstrip()
    if stripped.startswith("%%"):
        first, _, rest = stripped.partition("\n")
        name = (first[2:].split() or [""])[0]
        if name in ("timeit", "time"):
            return f"_aita_{name}({rest!r})"
        return _aita_note(f"The cell magic %%{name} isn't supported here, so the cell was skipped.")
    out = []
    for line in code.split("\n"):
        m = _MAGIC.match(line)
        if not m:
            out.append(line)
            continue
        indent, kind, rest = m.groups()
        if kind == "!":
            out.append(indent + _aita_note(f"Shell commands (!{rest.strip()}) aren't available in the browser; skipped."))
            continue
        parts = rest.strip().split(None, 1)
        name = parts[0] if parts else ""
        arg = parts[1] if len(parts) > 1 else ""
        if name in _IGNORED_MAGICS:
            out.append(indent + "pass")
        elif name in ("timeit", "time"):
            arg = re.sub(r"^(?:-\w+\s*\d*\s+)+", "", arg)
            out.append(f"{indent}_aita_{name}({arg!r})")
        elif name == "pip":
            out.append(indent + _aita_note("%pip isn't available here; the common libraries are already installed."))
        else:
            out.append(indent + _aita_note(f"The magic %{name} isn't supported here; skipped."))
    return "\n".join(out)


# ---- running a cell
def _aita_figures():
    plt = sys.modules.get("matplotlib.pyplot")
    if plt is None:
        return []
    images = []
    for num in plt.get_fignums():
        try:
            images.append(_aita_png(plt.figure(num)))
        except Exception as exc:
            print(f"[could not save figure] {exc}", file=sys.stderr)
    plt.close("all")
    return images


_PACKAGE_NAMES = {"torch": "PyTorch", "torchvision": "PyTorch", "torchaudio": "PyTorch", "tensorflow": "TensorFlow",
                  "keras": "Keras", "jax": "JAX", "pyspark": "PySpark"}


def _aita_hint(exc, text):
    if isinstance(exc, ModuleNotFoundError):
        name = (exc.name or "").split(".")[0]
        friendly = _PACKAGE_NAMES.get(name, f"The package '{name}'")
        return (f"\n[practice area] {friendly} isn't available in the browser. Read the code here, or download the "
                "notebook (.ipynb) and run it in Google Colab or on your own computer.")
    if re.search(r"urlopen|URLError|socket|fetch_openml|fetch_\w+|ConnectionError|HTTPError|Errno 50|Network", text):
        return ("\n[practice area] This code tries to download data from the internet, which the practice area can't do. "
                "Try a built-in dataset such as sklearn.datasets.load_digits(), or run this notebook in Google Colab.")
    return ""


def _aita_format_error(exc, filename):
    if isinstance(exc, SyntaxError):
        text = "".join(traceback.format_exception_only(type(exc), exc))
    else:
        frames = traceback.extract_tb(exc.__traceback__)
        for i, frame in enumerate(frames):
            if frame.filename == filename:
                frames = frames[i:]
                break
        lines = ["Traceback (most recent call last):\n"]
        lines += traceback.format_list(frames)
        lines += traceback.format_exception_only(type(exc), exc)
        text = "".join(lines)
    full = "".join(traceback.format_exception(type(exc), exc, exc.__traceback__))
    return text + _aita_hint(exc, full)


async def _aita_run(code, filename, fresh=False):
    result = {"value": None, "error": None, "figures": []}
    try:
        value = await eval_code_async(code, {"__name__": "__main__"} if fresh else _aita_ns, filename=filename)
        if value is not None:
            kind, data = _aita_rich(value)
            result["value"] = {"kind": kind, "data": data}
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
  pyodide.registerJsModule('aita_bridge', {
    display: (kind, data) => post({ type: 'display', id: currentId, kind, data }),
    ipython_display_source: IPYTHON_DISPLAY,
  });
  await pyodide.runPythonAsync(SETUP);
  runner = pyodide.globals.get('_aita_run');
  transform = pyodide.globals.get('_aita_transform');
  post({ type: 'ready', version: pyodide.version });
}

async function run(msg) {
  currentId = msg.id;
  try {
    let code = msg.code;
    try {
      code = transform(msg.code);          // IPython magics -> plain Python
    } catch { /* run the original code; any error will show */ }
    try {
      await pyodide.loadPackagesFromImports(code, {
        messageCallback: (text) => post({ type: 'status', id: msg.id, text: friendlyLoadMessage(text) }),
        errorCallback: (text) => post({ type: 'status', id: msg.id, text }),
      });
    } catch {
      /* a syntax error or a package we don't have: running the cell reports it properly */
    }
    let result;
    try {
      const proxy = await runner(code, msg.filename, !!msg.fresh);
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
