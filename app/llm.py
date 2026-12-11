"""OpenRouter client: streaming chat, embeddings, model list, API-key info."""
from __future__ import annotations

import asyncio
import base64
import json
import logging
import struct
import time
from dataclasses import dataclass
from typing import Any, AsyncIterator

import httpx

from . import config

log = logging.getLogger("aita.llm")

MAX_EMBED_CHARS = 8000
_MODELS_TTL = 3600.0
_models_cache: dict[str, Any] = {"at": 0.0, "data": []}
_embedding_models_cache: dict[str, Any] = {"at": 0.0, "data": []}


class LLMError(Exception):
    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


@dataclass
class StreamEvent:
    kind: str    # "id" | "delta" | "usage" | "finish"
    value: Any


def _headers() -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if config.OPENROUTER_API_KEY:
        headers["Authorization"] = f"Bearer {config.OPENROUTER_API_KEY}"
    return headers


def _error_text(err: Any) -> str:
    if isinstance(err, dict):
        return str(err.get("message") or err)
    return str(err)


def _error_message(body: bytes) -> str:
    try:
        data = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        return body.decode("utf-8", "replace")[:300]
    if isinstance(data, dict) and data.get("error"):
        return _error_text(data["error"])[:300]
    return str(data)[:300]


async def parse_sse_lines(lines: AsyncIterator[str]) -> AsyncIterator[StreamEvent]:
    """Turn OpenRouter chat-completion SSE lines into events. Raises LLMError on mid-stream errors."""
    seen_id = False
    async for line in lines:
        if not line or line.startswith(":"):
            continue  # blank separator or keep-alive comment (": OPENROUTER PROCESSING")
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if data == "[DONE]":
            break
        try:
            chunk = json.loads(data)
        except json.JSONDecodeError:
            log.warning("unparseable SSE data: %.200s", data)
            continue
        if not isinstance(chunk, dict):
            continue
        if not seen_id and chunk.get("id"):
            seen_id = True
            yield StreamEvent("id", chunk["id"])
        if chunk.get("usage"):
            yield StreamEvent("usage", chunk["usage"])
        if chunk.get("error"):
            err = chunk["error"]
            code = err.get("code") if isinstance(err, dict) else None
            raise LLMError(_error_text(err) or "upstream model error", code if isinstance(code, int) else None)
        for choice in chunk.get("choices") or []:
            delta = choice.get("delta") or {}
            content = delta.get("content")
            if content:
                yield StreamEvent("delta", content)
            if choice.get("finish_reason"):
                yield StreamEvent("finish", choice["finish_reason"])


async def stream_chat(
    model: str,
    messages: list[dict[str, str]],
    max_tokens: int,
    reasoning_effort: str | None = None,
) -> AsyncIterator[StreamEvent]:
    payload: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "stream": True,
        "max_tokens": max_tokens,
    }
    if reasoning_effort:
        payload["reasoning"] = {"effort": reasoning_effort}
    timeout = httpx.Timeout(connect=15.0, read=180.0, write=30.0, pool=15.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        async with client.stream(
            "POST", f"{config.OPENROUTER_BASE_URL}/chat/completions", json=payload, headers=_headers()
        ) as resp:
            if resp.status_code != 200:
                raise LLMError(_error_message(await resp.aread()), resp.status_code)
            async for event in parse_sse_lines(resp.aiter_lines()):
                yield event


async def complete(
    model: str,
    messages: list[dict[str, Any]],
    max_tokens: int,
    reasoning_effort: str | None = None,
) -> tuple[str, dict[str, Any] | None]:
    """A non-streaming chat completion. Returns (text, usage). reasoning_effort "off" asks the model not to reason
    first (its reasoning would count against max_tokens, and can use them all up)."""
    payload: dict[str, Any] = {"model": model, "messages": messages, "max_tokens": max_tokens}
    if reasoning_effort == "off":
        payload["reasoning"] = {"enabled": False}
    elif reasoning_effort:
        payload["reasoning"] = {"effort": reasoning_effort}
    timeout = httpx.Timeout(connect=15.0, read=180.0, write=60.0, pool=60.0)
    async with httpx.AsyncClient(timeout=timeout) as client:
        resp = await client.post(f"{config.OPENROUTER_BASE_URL}/chat/completions", json=payload, headers=_headers())
    if resp.status_code != 200:
        raise LLMError(_error_message(resp.content), resp.status_code)
    body = resp.json()
    if isinstance(body, dict) and body.get("error"):
        raise LLMError(_error_text(body["error"]))
    choice = (body.get("choices") or [{}])[0]
    content = (choice.get("message") or {}).get("content") or ""
    if isinstance(content, list):   # some providers return content parts
        content = "".join(part.get("text", "") for part in content if isinstance(part, dict))
    return str(content), body.get("usage")


async def complete_without_reasoning(model: str, messages: list[dict[str, Any]],
                                     max_tokens: int) -> tuple[str, dict[str, Any] | None]:
    """A completion with the model's reasoning switched off, for short, well-defined jobs (writing a quiz, placing
    comments beside code): a model that reasons by default counts its reasoning against max_tokens, can use them all
    up and return nothing, and the reasoning makes these jobs slower and dearer without making them better. A model
    that can't switch reasoning off is asked again without that."""
    try:
        return await complete(model, messages, max_tokens, reasoning_effort="off")
    except LLMError as exc:
        if exc.status != 400 or "reason" not in str(exc).lower():
            raise
        return await complete(model, messages, max_tokens)


def _decode_embedding(value: Any) -> list[float]:
    if isinstance(value, str):  # base64-encoded little-endian float32
        raw = base64.b64decode(value)
        return list(struct.unpack(f"<{len(raw) // 4}f", raw))
    return [float(x) for x in value]


async def embed(texts: list[str], model: str, batch_size: int = 32, concurrency: int = 4) -> list[list[float]]:
    if not texts:
        return []
    batches = [texts[i:i + batch_size] for i in range(0, len(texts), batch_size)]
    sem = asyncio.Semaphore(concurrency)
    timeout = httpx.Timeout(connect=15.0, read=120.0, write=60.0, pool=60.0)
    async with httpx.AsyncClient(timeout=timeout) as client:

        async def run(batch: list[str]) -> list[list[float]]:
            async with sem:
                resp = await client.post(
                    f"{config.OPENROUTER_BASE_URL}/embeddings",
                    json={"model": model, "input": [t[:MAX_EMBED_CHARS] for t in batch]},
                    headers=_headers(),
                )
            if resp.status_code != 200:
                raise LLMError(_error_message(resp.content), resp.status_code)
            body = resp.json()
            if isinstance(body, dict) and body.get("error"):
                raise LLMError(_error_text(body["error"]))
            data = sorted(body.get("data") or [], key=lambda d: d.get("index", 0))
            if len(data) != len(batch):
                raise LLMError(f"embedding response has the wrong length ({len(data)}/{len(batch)})")
            return [_decode_embedding(d["embedding"]) for d in data]

        results = await asyncio.gather(*(run(b) for b in batches))
    return [vec for batch in results for vec in batch]


async def _cached_list(url: str, cache: dict[str, Any], force: bool) -> list[dict[str, Any]]:
    if not force and cache["data"] and time.time() - cache["at"] < _MODELS_TTL:
        return cache["data"]
    async with httpx.AsyncClient(timeout=30.0) as client:
        resp = await client.get(url, headers=_headers())
    if resp.status_code != 200:
        raise LLMError(_error_message(resp.content), resp.status_code)
    data = resp.json().get("data") or []
    cache.update(at=time.time(), data=data)
    return data


async def list_models(force: bool = False) -> list[dict[str, Any]]:
    return await _cached_list(f"{config.OPENROUTER_BASE_URL}/models", _models_cache, force)


async def list_embedding_models(force: bool = False) -> list[dict[str, Any]]:
    return await _cached_list(f"{config.OPENROUTER_BASE_URL}/embeddings/models", _embedding_models_cache, force)


async def get_model_info(model_id: str) -> dict[str, Any] | None:
    try:
        models = await list_models()
    except Exception as exc:  # the model list is only an optimization; never block a chat on it
        log.warning("could not fetch model list: %s", exc)
        return None
    for m in models:
        if m.get("id") == model_id:
            return m
    return None


def _as_float(value: Any) -> float | None:
    try:
        return float(value) if value is not None else None
    except (TypeError, ValueError):
        return None


def cost_from_usage(usage: dict[str, Any] | None, model_info: dict[str, Any] | None) -> float:
    """USD cost of one request. OpenRouter reports it as usage.cost; estimate from prices otherwise."""
    if not usage:
        return 0.0
    cost = _as_float(usage.get("cost"))
    if cost is not None:
        return max(0.0, cost)
    pricing = (model_info or {}).get("pricing") or {}
    prompt_price = _as_float(pricing.get("prompt")) or 0.0
    completion_price = _as_float(pricing.get("completion")) or 0.0
    return (usage.get("prompt_tokens") or 0) * prompt_price + (usage.get("completion_tokens") or 0) * completion_price


async def key_info() -> dict[str, Any]:
    async with httpx.AsyncClient(timeout=15.0) as client:
        resp = await client.get(f"{config.OPENROUTER_BASE_URL}/key", headers=_headers())
    if resp.status_code != 200:
        return {"error": _error_message(resp.content), "status": resp.status_code}
    return resp.json().get("data") or {}
