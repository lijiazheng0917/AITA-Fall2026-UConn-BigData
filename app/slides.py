"""Lecture slides: render PDF pages to images, and have the model write study notes for each slide.

Everything is cached by the PDF's content hash in DATA_DIR/slides/<hash>/:
  1.jpg, 2.jpg, ...   rendered pages
  pages.json          {"pages": N}
  notes.json          {"version": V, "pages": {"1": "...", ...}, "questions": {"1": "...", ...},
                       "cost_usd": X, "models": {...}}
so re-uploading the same file never re-renders or re-pays for notes. "questions" holds one example question
per slide (made from its notes), shown in the "Ask about this slide" box.
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Callable

from . import config, llm

log = logging.getLogger("aita.slides")

SLIDE_WIDTH = 1280
NOTES_VERSION = 1
NOTES_CONCURRENCY = 6

NOTES_SYSTEM = (
    "You write concise, accurate study notes for university lecture slides. "
    "Work only from what the slide shows; if something on the slide is unclear, say so instead of guessing."
)

NOTES_PROMPT = """This is slide {page} of {pages} from the lecture "{deck}" in the course "{course}".

Text extracted from this slide (may be incomplete, since diagrams aren't captured):
---
{text}
---
Previous slide's text, for context: {prev}
Next slide's text, for context: {next}

Write study notes for a student going through the slides on their own, in Markdown:
**What the slide shows** — the key points, including what any diagram, chart, table, code or equation on it shows.
**Explanation** — the idea explained clearly for someone seeing it for the first time, with intuition or a small worked example where it helps.
**Takeaway** — one sentence.

If the slide is only a title, agenda or section divider, just say what the section is about in one or two sentences.
Ignore repeated headers and footers (course name, lecturer, page numbers). Write math in LaTeX ($...$). Keep it under 220 words."""


QUESTION_SYSTEM = "You suggest questions that students might ask their TA about a lecture slide."

QUESTION_PROMPT = """Study notes on slide {page} of {pages} of the lecture "{deck}":
---
{notes}
---
Write one question that a student studying this slide might ask their TA. Ask about the idea the slide teaches, \
not its layout, headers or formatting; for a title, agenda or section slide, ask what that part of the lecture \
covers. Make it natural, specific to this slide, at most 14 words, and plain text (no Markdown or LaTeX). \
Reply with the question only."""


def file_hash(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()[:20]


def deck_dir(digest: str) -> Path:
    return config.SLIDES_DIR / digest


def valid_digest(digest: str) -> bool:
    return len(digest) == 20 and all(c in "0123456789abcdef" for c in digest)


def render_deck(path: Path, digest: str) -> int:
    """Render every page to <hash>/<n>.jpg (once). Returns the page count."""
    import pypdfium2 as pdfium   # imported lazily: only needed when there are PDFs

    d = deck_dir(digest)
    marker = d / "pages.json"
    if marker.is_file():
        return int(json.loads(marker.read_text())["pages"])
    d.mkdir(parents=True, exist_ok=True)
    pdf = pdfium.PdfDocument(str(path))
    try:
        count = len(pdf)
        for i in range(count):
            page = pdf[i]
            width, _ = page.get_size()
            image = page.render(scale=SLIDE_WIDTH / max(width, 1)).to_pil().convert("RGB")
            tmp = d / f"{i + 1}.tmp.jpg"
            image.save(tmp, "JPEG", quality=82, optimize=True, progressive=True)
            os.replace(tmp, d / f"{i + 1}.jpg")
            page.close()
    finally:
        pdf.close()
    marker.write_text(json.dumps({"pages": count}))
    return count


THUMB_WIDTH = 320   # sharp at the ~150 px the slide list shows them, on a high-density screen too


def thumbnail(digest: str, page: int) -> Path | None:
    """A small copy of a slide's picture for the list of slides, made from it the first time it's asked for
    (about a seventh of the size). None if there's no such slide."""
    from PIL import Image

    d = deck_dir(digest)
    thumb = d / f"{page}.thumb.jpg"
    if thumb.is_file():
        return thumb
    full = d / f"{page}.jpg"
    if not full.is_file():
        return None
    with Image.open(full) as image:
        image.thumbnail((THUMB_WIDTH, THUMB_WIDTH * 4))
        with tempfile.NamedTemporaryFile(dir=d, suffix=".tmp", delete=False) as tmp:   # two requests may race
            image.convert("RGB").save(tmp, "JPEG", quality=72, optimize=True)
    os.replace(tmp.name, thumb)
    return thumb


def load_notes(digest: str) -> dict:
    try:
        data = json.loads((deck_dir(digest) / "notes.json").read_text(encoding="utf-8"))
        if data.get("version") == NOTES_VERSION:
            return data
    except (FileNotFoundError, ValueError):
        pass
    return {"version": NOTES_VERSION, "pages": {}, "questions": {}, "cost_usd": 0.0, "models": {}}


def _save_notes(digest: str, data: dict) -> None:
    path = deck_dir(digest) / "notes.json"
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, path)


async def write_notes(
    digest: str, deck: str, course: str, pages: int, page_texts: dict[int, str], model: str,
    progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[int, str], list[str]]:
    """Write notes for every page that doesn't have them yet. Returns (notes by page, errors)."""
    data = load_notes(digest)
    todo = [n for n in range(1, pages + 1) if str(n) not in data["pages"]]
    errors: list[str] = []
    done = pages - len(todo)
    if progress:
        progress(done, pages)
    sem = asyncio.Semaphore(NOTES_CONCURRENCY)
    lock = asyncio.Lock()

    async def one(n: int) -> None:
        nonlocal done
        image = base64.b64encode((deck_dir(digest) / f"{n}.jpg").read_bytes()).decode("ascii")
        prompt = NOTES_PROMPT.format(
            page=n, pages=pages, deck=deck, course=course,
            text=(page_texts.get(n) or "(none)")[:2000],
            prev=(page_texts.get(n - 1) or "(none)")[:500].replace("\n", " "),
            next=(page_texts.get(n + 1) or "(none)")[:500].replace("\n", " "),
        )
        messages = [
            {"role": "system", "content": NOTES_SYSTEM},
            {"role": "user", "content": [
                {"type": "text", "text": prompt},
                {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{image}"}},
            ]},
        ]
        async with sem:
            try:
                text, usage = await llm.complete(model, messages, max_tokens=1500, reasoning_effort="low")
            except Exception as exc:
                errors.append(f"page {n}: {exc}")
                return
        async with lock:
            if text.strip():
                data["pages"][str(n)] = text.strip()
                data["models"][str(n)] = model
            data["cost_usd"] = float(data.get("cost_usd", 0.0)) + llm.cost_from_usage(usage, None)
            done += 1
            if progress:
                progress(done, pages)
            if done % 10 == 0:
                _save_notes(digest, data)

    await asyncio.gather(*(one(n) for n in todo))
    _save_notes(digest, data)
    if errors:
        log.warning("slide notes for %s: %d page(s) failed, e.g. %s", deck, len(errors), errors[0])
    return {int(k): v for k, v in data["pages"].items()}, errors


def _clean_question(text: str) -> str:
    """The first line of the reply, without quotes, list markers or a "Question:" label."""
    line = next((l.strip() for l in text.splitlines() if l.strip()), "")
    line = re.sub(r"^(?:[-*>#]+|\d+[.)])\s*", "", line)
    line = re.sub(r"^\**(?:example question|question|q)\s*[:：]\**\s*", "", line, flags=re.I)
    line = re.sub(r"\\[()\[\]]|\$", "", line)                      # LaTeX delimiters
    line = re.sub(r"\\([\\`*_{}\[\]()#+\-.!<>|])", r"\1", line)     # Markdown escapes
    line = line.replace("**", "").strip().strip('"“”\'`').strip()
    return line[:160] if len(line) >= 8 else ""


async def write_questions(
    digest: str, deck: str, pages: int, model: str, progress: Callable[[int, int], None] | None = None,
) -> tuple[dict[int, str], list[str]]:
    """Write an example question for every slide that has notes but no question yet."""
    data = load_notes(digest)
    questions = data.setdefault("questions", {})
    todo = [n for n in range(1, pages + 1) if str(n) in data["pages"] and str(n) not in questions]
    errors: list[str] = []
    done = 0
    sem = asyncio.Semaphore(NOTES_CONCURRENCY)
    lock = asyncio.Lock()

    async def one(n: int) -> None:
        nonlocal done
        messages = [
            {"role": "system", "content": QUESTION_SYSTEM},
            {"role": "user", "content": QUESTION_PROMPT.format(page=n, pages=pages, deck=deck, notes=data["pages"][str(n)][:3000])},
        ]
        async with sem:
            try:
                text, usage = await llm.complete(model, messages, max_tokens=800, reasoning_effort="low")
            except Exception as exc:
                errors.append(f"page {n}: {exc}")
                return
        async with lock:
            question = _clean_question(text)
            if question:
                questions[str(n)] = question
            data["cost_usd"] = float(data.get("cost_usd", 0.0)) + llm.cost_from_usage(usage, None)
            done += 1
            if progress:
                progress(done, len(todo))

    if todo:
        await asyncio.gather(*(one(n) for n in todo))
        _save_notes(digest, data)
    if errors:
        log.warning("slide questions for %s: %d page(s) failed, e.g. %s", deck, len(errors), errors[0])
    return {int(k): v for k, v in questions.items()}, errors
