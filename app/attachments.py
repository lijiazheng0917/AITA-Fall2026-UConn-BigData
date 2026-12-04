"""Images and files a student attaches to a question.

Images go to the model as they are (the browser has already scaled them down). Files are turned into text:
notebooks (code, markdown and outputs), PDFs, Word documents and plain-text files such as .py or .csv.
Nothing is stored: the conversation keeps only the file names.
"""
from __future__ import annotations

import base64
import binascii
import io
import json
from dataclasses import dataclass, field
from pathlib import PurePosixPath
from typing import Any

from pypdf import PdfReader

from .ingest import clean, docx_blocks, notebook_model_text

MAX_ATTACHMENTS = 4
MAX_IMAGE_BYTES = 5 * 1024 * 1024
MAX_FILE_BYTES = 10 * 1024 * 1024
MAX_TOTAL_BYTES = 16 * 1024 * 1024
MAX_FILE_CHARS = 20000
MAX_PDF_PAGES = 40
TEXT_SUFFIXES = {".py", ".txt", ".md", ".csv", ".tsv", ".json", ".r", ".sql", ".html", ".js", ".ts", ".java",
                 ".c", ".cpp", ".h", ".sh", ".yaml", ".yml", ".log", ".tex"}
IMAGE_TYPES = ((b"\x89PNG\r\n\x1a\n", "image/png"), (b"\xff\xd8\xff", "image/jpeg"), (b"GIF87a", "image/gif"),
               (b"GIF89a", "image/gif"))


class AttachmentError(ValueError):
    """Shown to the student as is."""


@dataclass
class Prepared:
    images: list[str] = field(default_factory=list)              # data: URLs for the model
    texts: list[tuple[str, str]] = field(default_factory=list)   # (file name, its text)
    names: list[str] = field(default_factory=list)


def _image_type(data: bytes) -> str | None:
    for magic, mime in IMAGE_TYPES:
        if data.startswith(magic):
            return mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _cap(text: str) -> str:
    text = text.strip()
    return text if len(text) <= MAX_FILE_CHARS else text[:MAX_FILE_CHARS].rstrip() + "\n… (the rest of the file was cut)"


def file_text(name: str, data: bytes) -> str:
    """The readable text of an attached file; AttachmentError if the type isn't supported or can't be read."""
    suffix = PurePosixPath(name.lower()).suffix
    try:
        if suffix == ".ipynb":
            return _cap(notebook_model_text(json.loads(data.decode("utf-8")), limit=MAX_FILE_CHARS))
        if suffix == ".pdf":
            reader = PdfReader(io.BytesIO(data))
            if reader.is_encrypted:
                reader.decrypt("")
            pages = [clean(page.extract_text() or "") for page in reader.pages[:MAX_PDF_PAGES]]
            if not any(p.strip() for p in pages):
                raise AttachmentError(f"{name} has no text I can read (it may be scanned). Attach a screenshot instead.")
            return _cap("\n\n".join(f"[page {n}]\n{text}" for n, text in enumerate(pages, start=1)))
        if suffix == ".docx":
            return _cap("\n\n".join(docx_blocks(io.BytesIO(data))))
        if suffix in TEXT_SUFFIXES or not suffix:
            return _cap(data.decode("utf-8", errors="replace"))
    except AttachmentError:
        raise
    except Exception:
        raise AttachmentError(f"Couldn't read {name}.")
    raise AttachmentError(f"{name}: files like this can't be read here. Attach an image, a notebook (.ipynb), "
                          "a PDF, a Word file, or a text or code file.")


def prepare(items: list[Any]) -> Prepared:
    """Check the attachments (objects with name, kind and base64 data) and turn them into model input."""
    if len(items) > MAX_ATTACHMENTS:
        raise AttachmentError(f"Attach at most {MAX_ATTACHMENTS} files at a time.")
    out = Prepared()
    total = 0
    for item in items:
        try:
            data = base64.b64decode(item.data, validate=True)
        except (binascii.Error, ValueError):
            raise AttachmentError(f"Couldn't read {item.name}.")
        total += len(data)
        if total > MAX_TOTAL_BYTES:
            raise AttachmentError("These attachments are too large together; attach fewer or smaller files.")
        if item.kind == "image":
            mime = _image_type(data)
            if mime is None:
                raise AttachmentError(f"{item.name} isn't an image I can read (use PNG, JPEG, GIF or WebP).")
            if len(data) > MAX_IMAGE_BYTES:
                raise AttachmentError(f"{item.name} is larger than 5 MB.")
            out.images.append(f"data:{mime};base64,{item.data}")
        else:
            if len(data) > MAX_FILE_BYTES:
                raise AttachmentError(f"{item.name} is larger than 10 MB.")
            out.texts.append((item.name, file_text(item.name, data)))
        out.names.append(item.name)
    return out
