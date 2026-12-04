"""Turn course materials (PDF, Jupyter notebooks, Markdown/text) into text chunks."""
from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from pypdf import PdfReader

MAX_CHUNK_CHARS = 1800
OVERLAP_CHARS = 200
MIN_PAGE_CHARS = 15
MAX_OUTPUT_CHARS = 600


@dataclass
class Chunk:
    source: str              # material path, e.g. "Week-08/DL-CNN.pdf"
    location: str            # human-readable position, e.g. "page 12" or "cells 5–9 (Data cleaning)"
    text: str
    page: int | None = None  # PDF page number (1-based), for "ask about this slide"


@dataclass
class FileResult:
    name: str
    chunks: list[Chunk]
    warning: str | None = None


def clean(text: str) -> str:
    text = text.replace("\x00", "").replace("\r\n", "\n").replace("\r", "\n")
    text = re.sub(r"[ \t 　]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


_SEPARATORS = ("\n\n", "\n", "。", ". ", "；", "; ", "，", ", ", " ")


def split_text(text: str, max_chars: int = MAX_CHUNK_CHARS, overlap: int = OVERLAP_CHARS) -> list[str]:
    """Split long text into overlapping pieces, cutting at paragraph/sentence boundaries when possible."""
    text = text.strip()
    if len(text) <= max_chars:
        return [text] if text else []
    pieces: list[str] = []
    start = 0
    while start < len(text):
        end = min(len(text), start + max_chars)
        if end < len(text):
            window = text[start:end]
            for sep in _SEPARATORS:
                cut = window.rfind(sep)
                if cut >= int(max_chars * 0.6):
                    end = start + cut + len(sep)
                    break
        piece = text[start:end].strip()
        if piece:
            pieces.append(piece)
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return pieces


def first_heading(markdown: str) -> tuple[int, str] | None:
    m = re.search(r"(?m)^(#{1,6})\s+(.+?)\s*#*\s*$", markdown)
    if not m:
        return None
    title = re.sub(r"[*_`]", "", m.group(2)).strip()
    return len(m.group(1)), title[:80]


# ---------------------------------------------------------------- PDF

def pdf_page_texts(path: Path) -> dict[int, str]:
    """Extracted text per page (1-based). Empty dict if the PDF can't be read."""
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            reader.decrypt("")
        pages = list(reader.pages)
    except Exception:
        return {}
    out = {}
    for number, page in enumerate(pages, start=1):
        try:
            out[number] = clean(page.extract_text() or "")
        except Exception:
            out[number] = ""
    return out


def extract_pdf(path: Path, name: str | None = None, notes: dict[int, str] | None = None) -> FileResult:
    """One chunk per page (split if long). `notes` (AI slide notes by page) are appended to each page."""
    name = name or path.name
    try:
        reader = PdfReader(str(path))
        if reader.is_encrypted:
            try:
                reader.decrypt("")
            except Exception:
                return FileResult(name, [], "The PDF is password-protected and can't be read")
        pages = list(reader.pages)
    except Exception as exc:
        return FileResult(name, [], f"Can't open this PDF: {exc}")

    notes = notes or {}
    chunks: list[Chunk] = []
    empty_pages = 0
    for number, page in enumerate(pages, start=1):
        try:
            text = clean(page.extract_text() or "")
        except Exception:
            text = ""
        note = (notes.get(number) or "").strip()
        if len(text) < MIN_PAGE_CHARS:
            empty_pages += 1
            if not note:
                continue
        body = text
        if note:
            body = f"{text}\n\n[AI notes on this slide]\n{note}".strip()
        parts = split_text(body)
        for k, part in enumerate(parts, start=1):
            location = f"page {number}" if len(parts) == 1 else f"page {number} ({k}/{len(parts)})"
            chunks.append(Chunk(name, location, part, page=number))

    warning = None
    if pages and not chunks:
        warning = "No text could be extracted (probably a scanned or image-only PDF), so the AI can't see it"
    elif pages and empty_pages > len(pages) / 2 and not notes:
        warning = f"{empty_pages} of {len(pages)} pages have no text (probably images); the AI can't see those pages"
    return FileResult(name, chunks, warning)


# ---------------------------------------------------------------- Jupyter notebooks

def _join(value: Any) -> str:
    if isinstance(value, list):
        return "".join(str(v) for v in value)
    return str(value or "")


def _cell_outputs(cell: dict[str, Any]) -> str:
    texts: list[str] = []
    for out in cell.get("outputs") or []:
        kind = out.get("output_type")
        if kind == "stream":
            texts.append(_join(out.get("text")))
        elif kind in ("execute_result", "display_data"):
            data = out.get("data") or {}
            if "text/plain" in data:
                texts.append(_join(data["text/plain"]))
        elif kind == "error":
            texts.append(f"{out.get('ename', 'Error')}: {out.get('evalue', '')}")
    joined = "\n".join(t for t in texts if t.strip()).strip()
    if len(joined) > MAX_OUTPUT_CHARS:
        joined = joined[:MAX_OUTPUT_CHARS] + "\n… (output truncated)"
    return joined


def notebook_cells(nb: dict[str, Any]) -> list[dict[str, Any]]:
    cells = nb.get("cells")
    if cells is None:  # nbformat 3
        cells = [c for ws in nb.get("worksheets", []) for c in ws.get("cells", [])]
    return [c for c in cells if isinstance(c, dict)]


def notebook_language(nb: dict[str, Any]) -> str:
    meta = nb.get("metadata") or {}
    return ((meta.get("kernelspec") or {}).get("language")
            or (meta.get("language_info") or {}).get("name")
            or "python")


def notebook_title(nb: dict[str, Any], fallback: str) -> str:
    for cell in notebook_cells(nb):
        if cell.get("cell_type") == "markdown":
            heading = first_heading(_join(cell.get("source")))
            if heading:
                return heading[1]
    return fallback


def extract_ipynb(path: Path, name: str | None = None) -> FileResult:
    name = name or path.name
    try:
        nb = json.loads(path.read_text(encoding="utf-8"))
    except Exception as exc:
        return FileResult(name, [], f"Can't read this notebook: {exc}")
    lang = notebook_language(nb)
    chunks: list[Chunk] = []
    buf: list[str] = []
    buf_len = 0
    first = last = 0
    section: str | None = None
    chunk_title: str | None = None

    def flush() -> None:
        nonlocal buf, buf_len
        if not buf:
            return
        location = f"cell {first}" if first == last else f"cells {first}–{last}"
        if chunk_title:
            location += f" ({chunk_title})"
        for k, part in enumerate(split_text("\n\n".join(buf))):
            chunks.append(Chunk(name, location if k == 0 else f"{location} (cont. {k})", part))
        buf, buf_len = [], 0

    for idx, cell in enumerate(notebook_cells(nb), start=1):
        kind = cell.get("cell_type")
        source = _join(cell.get("source")).strip()
        if not source:
            continue
        if kind == "markdown":
            heading = first_heading(source)
            if heading:
                level, title = heading
                if buf and (buf_len > 400 or level <= 2):
                    flush()
                section = title[:40]
            piece = source
        elif kind == "code":
            piece = f"```{lang}\n{source}\n```"
            output = _cell_outputs(cell)
            if output:
                piece += f"\nOutput:\n```\n{output}\n```"
        else:
            piece = source
        if buf and buf_len + len(piece) > MAX_CHUNK_CHARS:
            flush()
        if not buf:
            first, chunk_title = idx, section
        last = idx
        buf.append(piece)
        buf_len += len(piece)
    flush()
    return FileResult(name, chunks, None if chunks else "The notebook is empty")


# ---------------------------------------------------------------- Markdown / plain text

def extract_text_file(path: Path, name: str | None = None) -> FileResult:
    name = name or path.name
    raw = path.read_bytes()
    try:
        text = raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = raw.decode("gb18030", errors="replace")
    text = clean(text)
    if not text:
        return FileResult(name, [], "The file is empty")
    chunks: list[Chunk] = []
    for section in re.split(r"(?m)^(?=#{1,3}\s)", text):
        section = section.strip()
        if not section:
            continue
        heading = first_heading(section)
        location = f"section “{heading[1]}”" if heading else "text"
        for k, part in enumerate(split_text(section)):
            chunks.append(Chunk(name, location if k == 0 else f"{location} (cont. {k})", part))
    return FileResult(name, chunks)


def extract_file(path: Path, name: str | None = None) -> FileResult:
    suffix = path.suffix.lower()
    if suffix == ".pdf":
        return extract_pdf(path, name)
    if suffix == ".ipynb":
        return extract_ipynb(path, name)
    if suffix in (".md", ".txt"):
        return extract_text_file(path, name)
    return FileResult(name or path.name, [], "Unsupported file type")
