"""Retrieval over course-material chunks: BM25 keyword search fused with optional embeddings.

Rebuilding the index also renders lecture PDFs to slide images and (optionally) has the model write
study notes for every slide; those notes are folded into each page's chunk so diagrams become searchable.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import re
import time
from collections import Counter, defaultdict
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

import numpy as np

from . import config, llm, slides
from . import settings as settings_mod
from .ingest import Chunk, extract_file, extract_pdf, pdf_page_texts

log = logging.getLogger("aita.search")

_TOKEN = re.compile(r"[A-Za-z0-9_]+|[㐀-䶿一-鿿豈-﫿]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
_HYPHENATED = re.compile(r"[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+")

# Words about the course materials themselves ("was k-means covered in the lecture slides or the ipynbs?"). In a
# keyword search they match whatever happens to mention slides or the exam and push down what the question is
# about, so they're left out of the query, unless the question has nothing else.
META_WORDS = {
    "lecture", "lectures", "slide", "slides", "notebook", "notebooks", "ipynb", "ipynbs", "material", "materials",
    "course", "class", "covered", "cover", "covers", "taught", "anywhere", "exam", "exams", "question", "questions",
}
STOPWORDS = {
    "a", "an", "the", "and", "or", "but", "if", "then", "else", "of", "to", "in", "on", "at", "by",
    "for", "with", "from", "as", "is", "are", "was", "were", "be", "been", "it", "its", "this", "that",
    "these", "those", "we", "you", "i", "he", "she", "they", "them", "our", "your", "my", "do", "does",
    "did", "can", "could", "will", "would", "should", "what", "which", "who", "how", "why", "when",
    "where", "not", "no", "so", "than", "too", "very", "about", "into", "there", "here", "also",
}


def tokenize(text: str) -> list[str]:
    """English words (plus snake_case / camelCase parts) and Chinese unigrams + bigrams."""
    tokens: list[str] = []
    for match in _TOKEN.finditer(text):
        word = match.group()
        if not word.isascii():  # a run of CJK characters
            tokens.extend(word)
            tokens.extend(word[i:i + 2] for i in range(len(word) - 1))
            continue
        low = word.lower()
        if low not in STOPWORDS and (len(low) > 1 or low.isdigit()):
            tokens.append(low)
        parts = [p.lower() for piece in word.split("_") for p in _CAMEL.findall(piece)]
        if len(parts) > 1:
            tokens.extend(p for p in parts if len(p) > 1 and p not in STOPWORDS)
    # A hyphenated term is also one word: "k-means" -> "kmeans", which is how code spells it (KMeans); otherwise
    # "k" would be dropped and only the common word "means" would be left to match.
    tokens.extend(m.group().replace("-", "").lower() for m in _HYPHENATED.finditer(text))
    return tokens


class BM25:
    def __init__(self, docs: list[list[str]], k1: float = 1.5, b: float = 0.75):
        self.k1, self.b = k1, b
        self.n = len(docs)
        self.doc_len = [len(d) for d in docs]
        self.avgdl = (sum(self.doc_len) / self.n) if self.n else 0.0
        self.postings: dict[str, list[tuple[int, int]]] = defaultdict(list)
        for i, doc in enumerate(docs):
            for term, tf in Counter(doc).items():
                self.postings[term].append((i, tf))
        self.idf = {
            term: math.log(1 + (self.n - len(p) + 0.5) / (len(p) + 0.5))
            for term, p in self.postings.items()
        }

    def scores(self, query_tokens: list[str]) -> dict[int, float]:
        scores: dict[int, float] = defaultdict(float)
        avgdl = self.avgdl or 1.0
        for term in set(query_tokens):
            postings = self.postings.get(term)
            if not postings:
                continue
            idf = self.idf[term]
            for i, tf in postings:
                denom = tf + self.k1 * (1 - self.b + self.b * self.doc_len[i] / avgdl)
                scores[i] += idf * tf * (self.k1 + 1) / denom
        return scores


@dataclass
class Hit:
    source: str
    location: str
    text: str
    score: float
    link: dict[str, Any] | None = None   # where the excerpt is on the site, so the page can open it there


class Index:
    def __init__(self, chunks: list[Chunk], embeddings: np.ndarray | None, embedding_model: str | None):
        self.chunks = chunks
        self.bm25 = BM25([tokenize(f"{c.source} {c.text}") for c in chunks])
        usable = embeddings is not None and len(embeddings) == len(chunks) and len(chunks) > 0
        self.embeddings = embeddings if usable else None
        self.embedding_model = embedding_model if usable else None

    def page_hits(self, source: str, page: int) -> list[Hit]:
        return [Hit(c.source, c.location, c.text, 1.0) for c in self.chunks if c.source == source and c.page == page]

    async def search(self, query: str, k: int, exclude: set[tuple[str, str]] = frozenset()) -> list[Hit]:
        if not self.chunks or not query.strip():
            return []
        rankings: list[list[int]] = []
        words = tokenize(query)
        bm = self.bm25.scores([w for w in words if w not in META_WORDS] or words)
        if bm:
            rankings.append(sorted(bm, key=bm.__getitem__, reverse=True)[:30])
        if self.embeddings is not None and self.embedding_model and config.OPENROUTER_API_KEY:
            try:
                vec = np.asarray((await llm.embed([query], self.embedding_model))[0], dtype=np.float32)
                vec /= float(np.linalg.norm(vec)) or 1.0
                sims = self.embeddings @ vec
                rankings.append([int(i) for i in np.argsort(-sims)[:30]])
            except Exception as exc:
                log.warning("query embedding failed, using keyword search only: %s", exc)
        fused: dict[int, float] = defaultdict(float)
        for ranking in rankings:   # reciprocal rank fusion
            for rank, idx in enumerate(ranking):
                if (self.chunks[idx].source, self.chunks[idx].location) not in exclude:
                    fused[idx] += 1.0 / (60 + rank)
        best = sorted(fused, key=fused.__getitem__, reverse=True)[:k]
        return [Hit(self.chunks[i].source, self.chunks[i].location, self.chunks[i].text, fused[i]) for i in best]


def best_matches(query: str, docs: list[tuple], k: int, min_score: float) -> list[Hit]:
    """Keyword (BM25) search over a few (source, location, text[, link]) documents, e.g. one student's own work.

    Scores are in units of "a word found in only one document", so they mean roughly how many distinctive
    words of the question a document contains, however many documents there are. Only documents scoring
    at least `min_score` count, so an unrelated question brings in nothing.
    """
    if not docs or k <= 0:
        return []
    bm25 = BM25([tokenize(f"{d[0]} {d[1]} {d[2]}") for d in docs])
    unit = math.log(1 + (len(docs) - 0.5) / 1.5)
    scores = {i: score / unit for i, score in bm25.scores(tokenize(query)).items()}
    best = sorted((i for i in scores if scores[i] >= min_score), key=scores.__getitem__, reverse=True)[:k]
    return [Hit(*docs[i][:3], scores[i], docs[i][3] if len(docs[i]) > 3 else None) for i in best]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def natural_key(text: str) -> list:
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", text)]


def material_files() -> list[tuple[str, Path]]:
    """(relative POSIX path, absolute path) for every course material, in natural order."""
    base = config.MATERIALS_DIR
    if not base.is_dir():
        return []
    out = []
    for p in base.rglob("*"):
        rel = p.relative_to(base)
        if not p.is_file() or p.suffix.lower() not in config.ALLOWED_MATERIAL_SUFFIXES:
            continue
        if any(part.startswith(".") or part == "__MACOSX" for part in rel.parts):
            continue
        out.append((rel.as_posix(), p))
    # Sort without extensions, so "DL-CNN.pdf" comes before "DL-CNN-2.pdf".
    return sorted(out, key=lambda item: natural_key(str(Path(item[0]).with_suffix(""))))


def deck_title(rel: str) -> str:
    stem = Path(rel).stem
    return re.sub(r"[-_]+", " ", stem).strip() or stem


async def image_capable(model: str) -> bool:
    info = await llm.get_model_info(model)
    if info is None:
        return True   # unknown: try, and let failures surface as warnings
    return "image" in ((info.get("architecture") or {}).get("input_modalities") or [])


class IndexManager:
    """Holds the live index, rebuilds it in the background, and persists it to DATA_DIR/index."""

    def __init__(self) -> None:
        self.index = Index([], None, None)
        self.meta: dict[str, Any] = {}
        self.status: dict[str, Any] = {"state": "idle", "message": ""}
        self._task: asyncio.Task | None = None
        self._pending = False

    # ---- persistence
    @property
    def _chunks_path(self) -> Path:
        return config.INDEX_DIR / "chunks.json"

    @property
    def _emb_path(self) -> Path:
        return config.INDEX_DIR / "embeddings.npy"

    def load(self) -> None:
        try:
            data = json.loads(self._chunks_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return
        except Exception as exc:
            log.warning("could not read saved index: %s", exc)
            return
        chunks = [Chunk(**c) for c in data.get("chunks", [])]
        embeddings = None
        if data.get("embedding_model") and self._emb_path.exists():
            try:
                embeddings = np.load(self._emb_path)
            except Exception as exc:
                log.warning("could not read saved embeddings: %s", exc)
        self.index = Index(chunks, embeddings, data.get("embedding_model"))
        self.meta = {k: v for k, v in data.items() if k != "chunks"}
        self.status = {"state": "ready", "message": ""}

    def _save(self, chunks: list[Chunk], embeddings: np.ndarray | None, meta: dict[str, Any]) -> None:
        config.INDEX_DIR.mkdir(parents=True, exist_ok=True)
        if embeddings is not None:
            tmp = self._emb_path.with_name("embeddings.tmp.npy")
            np.save(tmp, embeddings)
            os.replace(tmp, self._emb_path)
        elif self._emb_path.exists():
            self._emb_path.unlink()
        tmp_json = self._chunks_path.with_suffix(".tmp")
        tmp_json.write_text(
            json.dumps({**meta, "chunks": [asdict(c) for c in chunks]}, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(tmp_json, self._chunks_path)

    def needs_build(self) -> bool:
        files = material_files()
        if not files:
            return bool(self.index.chunks)          # materials were deleted while offline
        if not self._chunks_path.exists():
            return True
        built = self._chunks_path.stat().st_mtime
        indexed = {f["name"] for f in self.meta.get("files", [])}
        return any(p.stat().st_mtime > built for _, p in files) or indexed != {rel for rel, _ in files}

    # ---- rebuilding
    @property
    def building(self) -> bool:
        return self._task is not None and not self._task.done()

    def request_rebuild(self) -> None:
        """Start a rebuild, or schedule one more if a rebuild is already running."""
        if self.building:
            self._pending = True
            return
        self._task = asyncio.create_task(self._run())

    async def wait(self) -> None:
        while self.building:
            await asyncio.sleep(0.05)

    async def _run(self) -> None:
        while True:
            self._pending = False
            await self._rebuild_once()
            if not self._pending:
                return

    async def _process_pdf(self, rel: str, path: Path, s: settings_mod.Settings, warnings: list[str]):
        digest = await asyncio.to_thread(slides.file_hash, path)
        self.status["message"] = f"Rendering slides: {rel}…"
        try:
            pages = await asyncio.to_thread(slides.render_deck, path, digest)
        except Exception as exc:
            log.warning("could not render %s: %s", rel, exc)
            warnings.append(f"{rel}: couldn't render the slides ({exc}).")
            return await asyncio.to_thread(extract_pdf, path, rel), None
        notes: dict[int, str] = {}
        if s.slide_notes and config.OPENROUTER_API_KEY and await image_capable(s.model):
            texts = await asyncio.to_thread(pdf_page_texts, path)

            def progress(done: int, total: int) -> None:
                self.status["message"] = f"Writing slide notes: {rel} ({done}/{total})…"

            notes, errors = await slides.write_notes(
                digest, deck_title(rel), s.course_name, pages, texts, s.model, progress)
            if errors:
                warnings.append(f"{rel}: notes failed for {len(errors)} slide(s) (e.g. {errors[0][:120]}). "
                                "Rebuild the index to retry.")

            def q_progress(done: int, total: int) -> None:
                self.status["message"] = f"Suggesting questions: {rel} ({done}/{total})…"

            _, q_errors = await slides.write_questions(digest, deck_title(rel), pages, s.model, q_progress)
            if q_errors:
                warnings.append(f"{rel}: example questions failed for {len(q_errors)} slide(s). Rebuild the index to retry.")
        elif s.slide_notes and config.OPENROUTER_API_KEY:
            warnings.append(f"The model {s.model} can't read images, so no slide notes were written.")
        else:
            notes = {int(k): v for k, v in slides.load_notes(digest)["pages"].items()}
        result = await asyncio.to_thread(extract_pdf, path, rel, notes)
        deck = {"path": rel, "hash": digest, "pages": pages, "notes": len(notes),
                "title": deck_title(rel), "folder": str(Path(rel).parent) if "/" in rel else ""}
        return result, deck

    async def _rebuild_once(self) -> None:
        started = _now()
        self.status = {"state": "building", "message": "Reading course materials…", "started_at": started}
        try:
            s = settings_mod.load()
            results, decks, warnings = [], [], []
            for rel, path in material_files():
                if path.suffix.lower() == ".pdf":
                    result, deck = await self._process_pdf(rel, path, s, warnings)
                    if deck:
                        decks.append(deck)
                else:
                    self.status["message"] = f"Reading {rel}…"
                    result = await asyncio.to_thread(extract_file, path, rel)
                results.append(result)
            chunks = [c for r in results for c in r.chunks]
            embeddings = None
            embedding_model = None
            if chunks and s.embedding_model and config.OPENROUTER_API_KEY:
                self.status["message"] = f"Computing embeddings for {len(chunks)} excerpts…"
                try:
                    vectors = await llm.embed(
                        [f"{c.source} {c.location}\n{c.text}" for c in chunks], s.embedding_model
                    )
                    arr = np.asarray(vectors, dtype=np.float32)
                    norms = np.linalg.norm(arr, axis=1, keepdims=True)
                    norms[norms == 0] = 1.0
                    embeddings, embedding_model = arr / norms, s.embedding_model
                except Exception as exc:
                    log.warning("embedding failed: %s", exc)
                    warnings.append(f"Semantic search is off ({exc}); using keyword search only.")
            elif chunks and not config.OPENROUTER_API_KEY:
                warnings.append("No API key is configured yet; using keyword search only.")
            notes_cost = sum(slides.load_notes(d["hash"]).get("cost_usd", 0.0) for d in decks)
            meta = {
                "built_at": _now(),
                "embedding_model": embedding_model,
                "files": [{"name": r.name, "chunks": len(r.chunks), "warning": r.warning} for r in results],
                "decks": decks,
                "notes_cost_usd": notes_cost,
                "warnings": warnings,
            }
            await asyncio.to_thread(self._save, chunks, embeddings, meta)
            self.index = Index(chunks, embeddings, embedding_model)
            self.meta = meta
            self.status = {"state": "ready", "message": "", "started_at": started, "finished_at": _now()}
        except Exception as exc:
            log.exception("index rebuild failed")
            self.status = {"state": "error", "message": f"Indexing failed: {exc}", "started_at": started}

    # ---- queries
    async def search(self, query: str, k: int, exclude: set[tuple[str, str]] = frozenset()) -> list[Hit]:
        return await self.index.search(query, k, exclude)

    def deck(self, digest: str) -> dict[str, Any] | None:
        return next((d for d in self.meta.get("decks", []) if d["hash"] == digest), None)

    def public_status(self) -> dict[str, Any]:
        return {
            **self.status,
            "building": self.building,
            "chunks": len(self.index.chunks),
            "semantic": self.index.embeddings is not None,
            "embedding_model": self.index.embedding_model,
            "built_at": self.meta.get("built_at"),
            "files": self.meta.get("files", []),
            "decks": self.meta.get("decks", []),
            "notes_cost_usd": self.meta.get("notes_cost_usd", 0.0),
            "warnings": self.meta.get("warnings", []),
        }


index_manager = IndexManager()
