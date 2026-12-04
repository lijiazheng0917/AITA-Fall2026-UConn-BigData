#!/usr/bin/env python3
"""Download Pyodide (Python in the browser) and the practice-area libraries into static/pyodide/<version>/.

The Docker build runs this automatically; run it by hand once for local development.
Every file is checked against the hash published by npm / Pyodide / PyPI before it is kept.
"""
from __future__ import annotations

import base64
import gzip
import hashlib
import io
import json
import shutil
import sys
import tarfile
import urllib.request
from pathlib import Path

PYODIDE_VERSION = "314.0.8"            # keep in sync with static/practice.js
PACKAGES = [                           # importable in the practice area (plus their dependencies)
    "numpy", "pandas", "matplotlib", "scipy", "scikit-learn", "sympy", "statsmodels", "networkx",
]
EXTRA_WHEELS = [                       # pure-Python wheels from PyPI that Pyodide does not ship
    {
        "name": "seaborn", "version": "0.13.2", "file_name": "seaborn-0.13.2-py3-none-any.whl",
        "url": "https://files.pythonhosted.org/packages/83/11/00d3c3dfc25ad54e731d91449895a79e4bf2384dc3ac01809010ba88f6d5/seaborn-0.13.2-py3-none-any.whl",
        "sha256": "636f8336facf092165e27924f223d3c62ca560b1f2bb5dff7ab7fad265361987",
        "imports": ["seaborn"], "depends": ["numpy", "pandas", "matplotlib"],
    },
]
CORE_FILES = ["pyodide.mjs", "pyodide.asm.mjs", "pyodide.asm.wasm", "python_stdlib.zip", "package.json"]
GZIP_FILES = ["pyodide.asm.wasm", "pyodide.asm.mjs", "pyodide.mjs", "pyodide-lock.json"]

ROOT = Path(__file__).resolve().parent.parent
DEST = ROOT / "static" / "pyodide" / PYODIDE_VERSION
NPM_META = f"https://registry.npmjs.org/pyodide/{PYODIDE_VERSION}"
CDN = f"https://cdn.jsdelivr.net/pyodide/v{PYODIDE_VERSION}/full/"


def fetch(url: str) -> bytes:
    req = urllib.request.Request(url, headers={"User-Agent": "aita-setup/1.0"})
    for attempt in range(3):
        try:
            with urllib.request.urlopen(req, timeout=120) as resp:
                return resp.read()
        except Exception as exc:  # retry transient network errors
            if attempt == 2:
                raise RuntimeError(f"download failed: {url}: {exc}") from exc
    raise AssertionError("unreachable")


def check_sha256(data: bytes, expected: str, what: str) -> None:
    actual = hashlib.sha256(data).hexdigest()
    if actual != expected:
        raise RuntimeError(f"hash mismatch for {what}: expected {expected}, got {actual}")


def config_fingerprint() -> str:
    blob = json.dumps({"v": PYODIDE_VERSION, "p": PACKAGES, "x": EXTRA_WHEELS, "c": CORE_FILES, "g": GZIP_FILES}, sort_keys=True)
    return hashlib.sha256(blob.encode()).hexdigest()


def closure(lock_packages: dict, wanted: list[str]) -> set[str]:
    by_name = {}
    for key, pkg in lock_packages.items():
        by_name[key.lower()] = key
        by_name[str(pkg.get("name", key)).lower()] = key
    seen: set[str] = set()
    stack = list(wanted)
    while stack:
        name = stack.pop().lower()
        key = by_name.get(name)
        if key is None:
            raise RuntimeError(f"package {name!r} is not in Pyodide {PYODIDE_VERSION}")
        if key in seen:
            continue
        seen.add(key)
        stack.extend(lock_packages[key].get("depends", []))
    return seen


def main() -> int:
    marker = DEST / ".complete"
    fingerprint = config_fingerprint()
    if marker.is_file() and marker.read_text().strip() == fingerprint:
        print(f"Pyodide {PYODIDE_VERSION} is already in {DEST}")
        return 0
    if DEST.exists():
        shutil.rmtree(DEST)
    DEST.mkdir(parents=True)

    # 1. Core runtime from the npm registry, verified against the registry's sha512 integrity.
    meta = json.loads(fetch(NPM_META))
    algo, _, digest = meta["dist"]["integrity"].partition("-")
    if algo != "sha512":
        raise RuntimeError(f"unexpected npm integrity format: {meta['dist']['integrity']}")
    tarball = fetch(meta["dist"]["tarball"])
    if base64.b64encode(hashlib.sha512(tarball).digest()).decode() != digest:
        raise RuntimeError("npm tarball integrity check failed")
    with tarfile.open(fileobj=io.BytesIO(tarball), mode="r:gz") as tar:
        lock = json.load(tar.extractfile("package/pyodide-lock.json"))
        for name in CORE_FILES:
            (DEST / name).write_bytes(tar.extractfile(f"package/{name}").read())
    print(f"core runtime: ok ({len(CORE_FILES)} files)")

    # 2. Library wheels from the Pyodide CDN, verified against the lock file's sha256.
    packages = lock["packages"]
    keep = closure(packages, PACKAGES)
    keep |= {k for k, p in packages.items() if p.get("package_type") == "cpython_module"}  # e.g. sqlite3
    for key in sorted(keep):
        pkg = packages[key]
        data = fetch(CDN + pkg["file_name"])
        check_sha256(data, pkg["sha256"], pkg["file_name"])
        (DEST / pkg["file_name"]).write_bytes(data)
        print(f"  {pkg['file_name']} ({len(data) / 1e6:.1f} MB)")

    # 3. Extra pure-Python wheels from PyPI, added to the lock file.
    trimmed = {k: packages[k] for k in sorted(keep)}
    for extra in EXTRA_WHEELS:
        data = fetch(extra["url"])
        check_sha256(data, extra["sha256"], extra["file_name"])
        (DEST / extra["file_name"]).write_bytes(data)
        trimmed[extra["name"]] = {
            "name": extra["name"], "version": extra["version"], "file_name": extra["file_name"],
            "install_dir": "site", "sha256": extra["sha256"], "package_type": "package",
            "imports": extra["imports"], "depends": extra["depends"], "unvendored_tests": False, "tool": {},
        }
        print(f"  {extra['file_name']} (from PyPI)")

    lock["packages"] = trimmed
    (DEST / "pyodide-lock.json").write_text(json.dumps(lock), encoding="utf-8")

    # 4. Pre-compressed copies (the server sends these when the browser accepts gzip).
    for name in GZIP_FILES:
        raw = (DEST / name).read_bytes()
        (DEST / f"{name}.gz").write_bytes(gzip.compress(raw, compresslevel=9, mtime=0))

    marker.write_text(fingerprint)
    total = sum(p.stat().st_size for p in DEST.iterdir() if p.is_file())
    print(f"done: {len(trimmed)} packages, {total / 1e6:.0f} MB in {DEST}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
