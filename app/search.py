"""Retrieval over course-material chunks: BM25 keyword search fused with optional embeddings."""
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

from . import config, llm
from . import settings as settings_mod
from .ingest import Chunk, extract_file

log = logging.getLogger("aita.search")

_TOKEN = re.compile(r"[A-Za-z0-9_]+|[㐀-䶿一-鿿豈-﫿]+")
_CAMEL = re.compile(r"[A-Z]+(?=[A-Z][a-z])|[A-Z]?[a-z]+|[A-Z]+|[0-9]+")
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


class Index:
    def __init__(self, chunks: list[Chunk], embeddings: np.ndarray | None, embedding_model: str | None):
        self.chunks = chunks
        self.bm25 = BM25([tokenize(f"{c.source} {c.text}") for c in chunks])
        usable = embeddings is not None and len(embeddings) == len(chunks) and len(chunks) > 0
        self.embeddings = embeddings if usable else None
        self.embedding_model = embedding_model if usable else None

    async def search(self, query: str, k: int) -> list[Hit]:
        if not self.chunks or not query.strip():
            return []
        rankings: list[list[int]] = []
        bm = self.bm25.scores(tokenize(query))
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
                fused[idx] += 1.0 / (60 + rank)
        best = sorted(fused, key=fused.__getitem__, reverse=True)[:k]
        return [Hit(self.chunks[i].source, self.chunks[i].location, self.chunks[i].text, fused[i]) for i in best]


def _now() -> str:
    return time.strftime("%Y-%m-%d %H:%M:%S", time.gmtime())


def material_files() -> list[Path]:
    if not config.MATERIALS_DIR.is_dir():
        return []
    return sorted(
        (p for p in config.MATERIALS_DIR.iterdir()
         if p.is_file() and p.suffix.lower() in config.ALLOWED_MATERIAL_SUFFIXES),
        key=lambda p: p.name.lower(),
    )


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
        return any(p.stat().st_mtime > built for p in files) or indexed != {p.name for p in files}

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

    async def _rebuild_once(self) -> None:
        started = _now()
        self.status = {"state": "building", "message": "Reading course materials…", "started_at": started}
        try:
            results = []
            for path in material_files():
                self.status["message"] = f"Reading {path.name}…"
                results.append(await asyncio.to_thread(extract_file, path))
            chunks = [c for r in results for c in r.chunks]
            warnings: list[str] = []
            embeddings = None
            embedding_model = None
            s = settings_mod.load()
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
            meta = {
                "built_at": _now(),
                "embedding_model": embedding_model,
                "files": [{"name": r.name, "chunks": len(r.chunks), "warning": r.warning} for r in results],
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
    async def search(self, query: str, k: int) -> list[Hit]:
        return await self.index.search(query, k)

    def public_status(self) -> dict[str, Any]:
        return {
            **self.status,
            "building": self.building,
            "chunks": len(self.index.chunks),
            "semantic": self.index.embeddings is not None,
            "embedding_model": self.index.embedding_model,
            "built_at": self.meta.get("built_at"),
            "files": self.meta.get("files", []),
            "warnings": self.meta.get("warnings", []),
        }


index_manager = IndexManager()
