"""FastAPI app: the student site (/) and the TA/instructor admin page (/admin)."""
from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import sqlite3
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, AsyncIterator, Literal

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import FileResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import config, db, llm, prompts, roster, security
from . import settings as settings_mod
from .ingest import notebook_cells
from .search import index_manager, material_files

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("aita")

mimetypes.add_type("application/zip", ".whl")
mimetypes.add_type("text/javascript", ".mjs")
mimetypes.add_type("application/wasm", ".wasm")

PYODIDE_DIR = config.STATIC_DIR / "pyodide"
NO_CACHE = {"Cache-Control": "no-cache"}

CSP = (
    "default-src 'self'; "
    "script-src 'self' 'wasm-unsafe-eval' 'unsafe-eval'; "
    "style-src 'self' 'unsafe-inline'; "
    "img-src 'self' data: blob:; "
    "font-src 'self' data:; "
    "connect-src 'self'; "
    "worker-src 'self' blob:; "
    "object-src 'none'; base-uri 'self'; frame-ancestors 'none'; form-action 'self'"
)
SECURITY_HEADERS = [
    (b"x-content-type-options", b"nosniff"),
    (b"referrer-policy", b"same-origin"),
    (b"x-frame-options", b"DENY"),
    (b"content-security-policy", CSP.encode()),
]


class SecurityHeadersMiddleware:
    """Pure ASGI middleware (keeps streaming responses streaming)."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        path = scope.get("path", "")
        # The app's own JS/CSS: always revalidate (cheap 304s), so a page refresh picks up a new deploy.
        revalidate = path.startswith("/static/") and not path.startswith("/static/vendor/")

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers", []))
                present = {k.lower() for k, _ in headers}
                headers.extend((k, v) for k, v in SECURITY_HEADERS if k not in present)
                if revalidate and b"cache-control" not in present:
                    headers.append((b"cache-control", b"no-cache"))
                message["headers"] = headers
            await send(message)

        await self.app(scope, receive, send_with_headers)


@asynccontextmanager
async def lifespan(app: FastAPI):
    db.init_db()
    index_manager.load()
    if index_manager.needs_build():
        index_manager.request_rebuild()
    if not config.ADMIN_PASSWORD:
        log.warning("ADMIN_PASSWORD is not set: the TA/instructor login is disabled")
    if not config.OPENROUTER_API_KEY:
        log.warning("OPENROUTER_API_KEY is not set: answers run in demo mode")
    yield


app = FastAPI(title="AI TA", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
app.add_middleware(SecurityHeadersMiddleware)


# ======================================================================= helpers

@dataclass
class Actor:
    kind: Literal["student", "staff"]
    student: sqlite3.Row | None = None

    @property
    def lock_key(self) -> str:
        return "staff" if self.student is None else f"s{self.student['id']}"


def _load_student(student_id: int) -> sqlite3.Row | None:
    with db.get_conn() as conn:
        return conn.execute("SELECT * FROM students WHERE id = ?", (student_id,)).fetchone()


def current_actor(request: Request) -> Actor:
    sess = security.lookup_session(request.cookies.get(security.STUDENT_COOKIE), "student")
    if sess:
        student = _load_student(sess["student_id"])
        if not student:
            raise HTTPException(401, "Your account no longer exists. Please sign in again.")
        if student["disabled"]:
            raise HTTPException(403, "Your account has been disabled by the course staff. Please contact your TA.")
        return Actor("student", student)
    if security.lookup_session(request.cookies.get(security.STAFF_COOKIE), "staff"):
        return Actor("staff")
    raise HTTPException(401, "Please sign in first.")


def require_staff(request: Request) -> None:
    if not config.ADMIN_PASSWORD:
        raise HTTPException(503, "Staff sign-in is not enabled yet: set ADMIN_PASSWORD first.")
    if not security.lookup_session(request.cookies.get(security.STAFF_COOKIE), "staff"):
        raise HTTPException(401, "Please sign in as course staff first.")


def student_quota(student: sqlite3.Row, s: settings_mod.Settings) -> dict[str, float]:
    budget = student["budget_usd"] if student["budget_usd"] is not None else s.default_budget_usd
    spent = student["spent_usd"] or 0.0
    return {
        "budget_usd": round(budget, 6),
        "spent_usd": round(spent, 6),
        "remaining_usd": round(max(0.0, budget - spent), 6),
    }


def me_payload(actor: Actor) -> dict[str, Any]:
    s = settings_mod.load()
    if actor.kind == "staff":
        return {"role": "staff", "name": "Course staff", "course_name": s.course_name, "unlimited": True}
    st = actor.student
    payload = {
        "role": "student", "name": st["name"], "student_no": st["student_no"],
        "course_name": s.course_name, "unlimited": False, "budget_visible": s.show_budget,
    }
    if s.show_budget:   # otherwise amounts never leave the server
        payload.update(student_quota(st, s))
    return payload


def _material_path(name: str) -> Path:
    base = config.MATERIALS_DIR.resolve()
    target = (base / name).resolve()
    if target.parent != base or not target.is_file():
        raise HTTPException(404, "File not found.")
    return target


def safe_filename(name: str | None) -> str:
    name = Path(name or "").name
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip().lstrip(".")
    return name[:150]


def _title(question: str) -> str:
    line = re.sub(r"\s+", " ", question).strip()
    return line[:30] + ("…" if len(line) > 30 else "")


# ======================================================================= pages

@app.get("/", include_in_schema=False)
async def index_page():
    return FileResponse(config.STATIC_DIR / "index.html", headers=NO_CACHE)


@app.get("/admin", include_in_schema=False)
async def admin_page(request: Request):
    if not security.lookup_session(request.cookies.get(security.STAFF_COOKIE), "staff"):
        return RedirectResponse("/?role=staff", status_code=303)
    return FileResponse(config.STATIC_DIR / "admin.html", headers=NO_CACHE)


@app.get("/pyodide/{path:path}", include_in_schema=False)
async def pyodide_file(path: str, request: Request):
    """Self-hosted Pyodide (Python in the browser), with pre-compressed .gz files when available."""
    base = PYODIDE_DIR.resolve()
    target = (base / path).resolve()
    if not target.is_relative_to(base) or not target.is_file():
        raise HTTPException(404)
    headers = {"Cache-Control": "public, max-age=2592000"}
    media_type = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
    gz = target.with_name(target.name + ".gz")
    if gz.is_file() and "gzip" in request.headers.get("accept-encoding", ""):
        headers.update({"Content-Encoding": "gzip", "Vary": "Accept-Encoding"})
        return FileResponse(gz, media_type=media_type, headers=headers)
    return FileResponse(target, media_type=media_type, headers=headers)


# ======================================================================= login

class StudentLoginIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    student_no: str = Field(min_length=1, max_length=100)


class StaffLoginIn(BaseModel):
    password: str = Field(min_length=1, max_length=500)


@app.get("/api/config")
async def public_config():
    s = settings_mod.load()
    return {"course_name": s.course_name, "id_label": s.id_label, "staff_login_enabled": bool(config.ADMIN_PASSWORD)}


@app.post("/api/login")
async def student_login(body: StudentLoginIn, request: Request, response: Response):
    ip = security.client_ip(request)
    if security.student_login_limiter.blocked(ip):
        raise HTTPException(429, "Too many failed attempts. Please try again in 10 minutes.")
    student_no = roster.normalize_no(body.student_no)
    with db.get_conn() as conn:
        student = conn.execute("SELECT * FROM students WHERE student_no = ?", (student_no,)).fetchone()
    if not student or not roster.names_match(student["name"], body.name):
        security.student_login_limiter.record_failure(ip)
        label = settings_mod.load().id_label
        raise HTTPException(401, f"Name or {label} doesn't match. Please check them; if they are correct, you may not be on the roster yet, so contact your TA.")
    if student["disabled"]:
        raise HTTPException(403, "Your account has been disabled by the course staff. Please contact your TA.")
    token = security.create_session("student", student["id"], timedelta(days=config.STUDENT_SESSION_DAYS))
    security.set_cookie(response, request, security.STUDENT_COOKIE, token, config.STUDENT_SESSION_DAYS * 86400)
    security.clear_cookie(response, security.STAFF_COOKIE)
    return me_payload(Actor("student", student))


@app.post("/api/staff/login")
async def staff_login(body: StaffLoginIn, request: Request, response: Response):
    if not config.ADMIN_PASSWORD:
        raise HTTPException(503, "Staff sign-in is not enabled yet: set ADMIN_PASSWORD first.")
    ip = security.client_ip(request)
    if security.staff_login_limiter.blocked(ip):
        raise HTTPException(429, "Too many failed attempts. Please try again in 10 minutes.")
    if not security.check_staff_password(body.password):
        security.staff_login_limiter.record_failure(ip)
        raise HTTPException(401, "Wrong password.")
    token = security.create_session("staff", None, timedelta(hours=config.ADMIN_SESSION_HOURS))
    security.set_cookie(response, request, security.STAFF_COOKIE, token, config.ADMIN_SESSION_HOURS * 3600)
    security.clear_cookie(response, security.STUDENT_COOKIE)
    return me_payload(Actor("staff"))


@app.post("/api/logout")
async def logout(request: Request, response: Response):
    for name in (security.STUDENT_COOKIE, security.STAFF_COOKIE):
        security.delete_session(request.cookies.get(name))
        security.clear_cookie(response, name)
    return {"ok": True}


@app.get("/api/me")
async def me(request: Request):
    try:
        return me_payload(current_actor(request))
    except HTTPException as exc:
        if exc.status_code == 401:
            return {"role": None}   # logged out: a normal state, not an error
        raise


# ======================================================================= conversations & chat

def _conversation_filter(actor: Actor) -> tuple[str, tuple]:
    if actor.kind == "staff":
        return "is_staff = 1", ()
    return "student_id = ? AND is_staff = 0", (actor.student["id"],)


@app.get("/api/conversations")
async def list_conversations(request: Request):
    actor = current_actor(request)
    where, args = _conversation_filter(actor)
    with db.get_conn() as conn:
        rows = conn.execute(
            f"SELECT id, title, updated_at FROM conversations WHERE {where} "
            "ORDER BY updated_at DESC, id DESC LIMIT 100", args,
        ).fetchall()
    return [dict(r) for r in rows]


def _messages_payload(conn: sqlite3.Connection, conv_id: int, admin: bool = False) -> list[dict[str, Any]]:
    rows = conn.execute(
        "SELECT * FROM messages WHERE conversation_id = ? ORDER BY id", (conv_id,)
    ).fetchall()
    out = []
    for r in rows:
        item = {
            "role": r["role"], "content": r["content"], "status": r["status"],
            "sources": json.loads(r["sources"]) if r["sources"] else [], "created_at": r["created_at"],
        }
        if admin:
            item.update(cost_usd=r["cost_usd"], model=r["model"],
                        prompt_tokens=r["prompt_tokens"], completion_tokens=r["completion_tokens"])
        out.append(item)
    return out


@app.get("/api/conversations/{conv_id}")
async def get_conversation(conv_id: int, request: Request):
    actor = current_actor(request)
    where, args = _conversation_filter(actor)
    with db.get_conn() as conn:
        conv = conn.execute(
            f"SELECT id, title FROM conversations WHERE id = ? AND {where}", (conv_id, *args)
        ).fetchone()
        if not conv:
            raise HTTPException(404, "Conversation not found.")
        return {"id": conv["id"], "title": conv["title"], "messages": _messages_payload(conn, conv_id)}


class ChatIn(BaseModel):
    conversation_id: int | None = None
    message: str = Field(min_length=1, max_length=config.MAX_QUESTION_CHARS)


ACTIVE: set[str] = set()                   # actors with an answer in progress
BACKGROUND_TASKS: set[asyncio.Task] = set()


def _friendly_llm_error(exc: llm.LLMError) -> str:
    if exc.status == 401:
        return "The AI service API key is invalid. Please let your TA know."
    if exc.status == 402:
        return "The AI service account is out of credits. Please let your TA know."
    if exc.status == 429:
        return "The AI service is busy right now. Please try again in a moment."
    if exc.status in (400, 404):
        return f"The AI service is misconfigured ({str(exc)[:120]}). Please let your TA know."
    return "The AI service had a temporary problem. Please try again later."


async def _mock_answer(sources: list[dict[str, Any]]) -> AsyncIterator[str]:
    text = "(Demo mode: no OpenRouter API key is configured yet, so this is a sample answer and costs nothing.)\n\n"
    if sources:
        text += "These parts of the course materials look relevant:\n\n"
        text += "\n".join(f"- {s['source']}, {s['location']} [{s['n']}]" for s in sources[:3])
    else:
        text += "I couldn't find anything relevant in the course materials."
    text += "\n\nOnce an API key is configured, real answers will appear here."
    for i in range(0, len(text), 8):
        yield text[i:i + 8]
        await asyncio.sleep(0.01)


async def _generate(
    actor: Actor, conv_id: int, messages: list[dict[str, str]], sources: list[dict[str, Any]],
    s: settings_mod.Settings, queue: asyncio.Queue,
) -> None:
    parts: list[str] = []
    usage: dict[str, Any] | None = None
    finish: str | None = None
    error: str | None = None
    model_info: dict[str, Any] | None = None
    try:
        await queue.put({"type": "meta", "conversation_id": conv_id, "sources": sources})
        if not config.OPENROUTER_API_KEY:
            async for piece in _mock_answer(sources):
                parts.append(piece)
                await queue.put({"type": "delta", "text": piece})
            finish = "stop"
        else:
            model_info = await llm.get_model_info(s.model)
            supported = (model_info or {}).get("supported_parameters") or []
            effort = s.reasoning_effort if s.reasoning_effort and "reasoning" in supported else None
            async for event in llm.stream_chat(s.model, messages, s.max_output_tokens, effort):
                if event.kind == "delta":
                    parts.append(event.value)
                    await queue.put({"type": "delta", "text": event.value})
                elif event.kind == "usage":
                    usage = event.value
                elif event.kind == "finish":
                    finish = event.value
    except llm.LLMError as exc:
        log.warning("LLM error (status %s): %s", exc.status, exc)
        error = _friendly_llm_error(exc)
    except Exception:
        log.exception("answer generation failed")
        error = "Something went wrong on the server. Please try again later."
    finally:
        content = "".join(parts).strip()
        if finish == "length":
            status = "truncated"
            if not content and not error:
                error = "The answer hit the length limit before any text was produced. Try asking a smaller question."
        else:
            status = "ok"
        if error:
            status = "error"
        cost = llm.cost_from_usage(usage, model_info)
        quota = None
        try:
            with db.transaction() as conn:
                conn.execute(
                    "INSERT INTO messages(conversation_id, role, content, sources, model, prompt_tokens, "
                    "completion_tokens, cost_usd, status) VALUES (?, 'assistant', ?, ?, ?, ?, ?, ?, ?)",
                    (conv_id, content, json.dumps(sources, ensure_ascii=False), s.model,
                     (usage or {}).get("prompt_tokens"), (usage or {}).get("completion_tokens"), cost, status),
                )
                conn.execute("UPDATE conversations SET updated_at = datetime('now') WHERE id = ?", (conv_id,))
                if actor.student is not None and cost > 0:
                    conn.execute("UPDATE students SET spent_usd = spent_usd + ? WHERE id = ?",
                                 (cost, actor.student["id"]))
            current = settings_mod.load()
            if actor.student is not None and current.show_budget:
                refreshed = _load_student(actor.student["id"])
                if refreshed:
                    quota = student_quota(refreshed, current)
        except Exception:
            log.exception("could not record the answer")
        ACTIVE.discard(actor.lock_key)
        await queue.put({"type": "done", "status": status, "error": error, "quota": quota})
        await queue.put(None)


async def _sse(queue: asyncio.Queue) -> AsyncIterator[str]:
    while True:
        try:
            item = await asyncio.wait_for(queue.get(), timeout=15)
        except asyncio.TimeoutError:
            yield ": keep-alive\n\n"
            continue
        if item is None:
            return
        yield "data: " + json.dumps(item, ensure_ascii=False) + "\n\n"


@app.post("/api/chat")
async def chat(body: ChatIn, request: Request):
    actor = current_actor(request)
    s = settings_mod.load()
    question = body.message.strip()
    if not question:
        raise HTTPException(400, "The question is empty.")
    if actor.student is not None and student_quota(actor.student, s)["remaining_usd"] <= 0:
        raise HTTPException(402, "You've reached your usage limit. Please contact your TA if you need more.")
    if actor.lock_key in ACTIVE:
        raise HTTPException(429, "Your previous question is still being answered. Please wait.")
    ACTIVE.add(actor.lock_key)
    try:
        where, args = _conversation_filter(actor)
        with db.get_conn() as conn:
            if body.conversation_id is not None:
                conv = conn.execute(
                    f"SELECT id FROM conversations WHERE id = ? AND {where}", (body.conversation_id, *args)
                ).fetchone()
                if not conv:
                    raise HTTPException(404, "Conversation not found.")
                conv_id = conv["id"]
                history = conn.execute(
                    "SELECT role, content FROM messages WHERE conversation_id = ? AND status != 'error' "
                    "AND content != '' ORDER BY id DESC LIMIT ?", (conv_id, config.HISTORY_MESSAGES),
                ).fetchall()[::-1]
            else:
                conv_id = conn.execute(
                    "INSERT INTO conversations(student_id, is_staff, title) VALUES (?, ?, ?)",
                    (actor.student["id"] if actor.student is not None else None,
                     1 if actor.kind == "staff" else 0, _title(question)),
                ).lastrowid
                history = []
            conn.execute(
                "INSERT INTO messages(conversation_id, role, content) VALUES (?, 'user', ?)", (conv_id, question)
            )
        while history and history[0]["role"] != "user":
            history = history[1:]
        previous_questions = [h["content"] for h in history if h["role"] == "user"]
        query = question
        if len(question) < 40 and previous_questions:
            query = previous_questions[-1][-500:] + "\n" + question   # short follow-up: keep the topic
        hits = await index_manager.search(query, config.RETRIEVAL_TOP_K)
        messages = [{"role": "system", "content": prompts.system_prompt(s.system_prompt, s.course_name)}]
        for h in history:
            messages.append({"role": h["role"], "content": h["content"][: config.HISTORY_MESSAGE_CHARS]})
        messages.append({"role": "user", "content": prompts.user_turn(prompts.format_context(hits), question)})
        sources = [
            {"n": i, "source": h.source, "location": h.location, "snippet": h.text[:800]}
            for i, h in enumerate(hits, start=1)
        ]
    except BaseException:
        ACTIVE.discard(actor.lock_key)
        raise
    queue: asyncio.Queue = asyncio.Queue()
    task = asyncio.create_task(_generate(actor, conv_id, messages, sources, s, queue))
    BACKGROUND_TASKS.add(task)
    task.add_done_callback(BACKGROUND_TASKS.discard)
    return StreamingResponse(
        _sse(queue), media_type="text/event-stream",
        headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"},
    )


# ======================================================================= feedback & notebooks

class FeedbackIn(BaseModel):
    content: str = Field(min_length=1, max_length=5000)
    anonymous: bool = False


@app.post("/api/feedback")
async def submit_feedback(body: FeedbackIn, request: Request):
    actor = current_actor(request)
    if actor.student is None:
        raise HTTPException(400, "Staff accounts don't submit feedback.")
    content = body.content.strip()
    if not content:
        raise HTTPException(400, "Feedback is empty.")
    if not security.feedback_limiter.allow(actor.lock_key):
        raise HTTPException(429, "You are sending feedback too often. Please try again later.")
    with db.get_conn() as conn:
        conn.execute(
            "INSERT INTO feedback(student_id, anonymous, content) VALUES (?, ?, ?)",
            (None if body.anonymous else actor.student["id"], 1 if body.anonymous else 0, content),
        )
    return {"ok": True}


@app.get("/api/notebooks")
async def list_notebooks(request: Request):
    current_actor(request)
    return [{"name": p.name} for p in material_files() if p.suffix.lower() == ".ipynb"]


@app.get("/api/notebooks/{name}")
async def get_notebook(name: str, request: Request):
    current_actor(request)
    path = _material_path(name)
    if path.suffix.lower() != ".ipynb":
        raise HTTPException(404, "Not a notebook file.")
    try:
        nb = json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        raise HTTPException(400, "This notebook file can't be read.")
    cells = []
    for cell in notebook_cells(nb):
        kind = cell.get("cell_type")
        if kind not in ("markdown", "code"):
            continue
        source = cell.get("source", "")
        source = "".join(source) if isinstance(source, list) else str(source)
        cells.append({"type": kind, "source": source})
    return {"name": path.name, "cells": cells}


# ======================================================================= admin: overview & students

@app.get("/api/admin/overview")
async def admin_overview(request: Request):
    require_staff(request)
    s = settings_mod.load()
    with db.get_conn() as conn:
        one = lambda sql, *a: conn.execute(sql, a).fetchone()[0]  # noqa: E731
        data = {
            "students": one("SELECT COUNT(*) FROM students"),
            "active_students": one(
                "SELECT COUNT(DISTINCT student_id) FROM conversations WHERE is_staff = 0 AND student_id IS NOT NULL"),
            "questions": one(
                "SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id "
                "WHERE m.role = 'user' AND c.is_staff = 0"),
            "student_cost_usd": one(
                "SELECT COALESCE(SUM(m.cost_usd), 0) FROM messages m JOIN conversations c "
                "ON c.id = m.conversation_id WHERE c.is_staff = 0"),
            "staff_cost_usd": one(
                "SELECT COALESCE(SUM(m.cost_usd), 0) FROM messages m JOIN conversations c "
                "ON c.id = m.conversation_id WHERE c.is_staff = 1"),
            "total_budget_usd": one(
                "SELECT COALESCE(SUM(COALESCE(budget_usd, ?)), 0) FROM students WHERE disabled = 0",
                s.default_budget_usd),
            "feedback": one("SELECT COUNT(*) FROM feedback"),
        }
    key = None
    if config.OPENROUTER_API_KEY:
        try:
            key = await llm.key_info()
        except Exception as exc:
            key = {"error": str(exc)}
    return {
        **data,
        "api_key_configured": bool(config.OPENROUTER_API_KEY),
        "model": s.model,
        "default_budget_usd": s.default_budget_usd,
        "openrouter_key": key,
        "index": index_manager.public_status(),
    }


@app.get("/api/admin/students")
async def admin_students(request: Request):
    require_staff(request)
    s = settings_mod.load()
    with db.get_conn() as conn:
        rows = conn.execute(
            """
            SELECT s.*,
              (SELECT COUNT(*) FROM messages m JOIN conversations c ON c.id = m.conversation_id
                 WHERE c.student_id = s.id AND c.is_staff = 0 AND m.role = 'user') AS questions,
              (SELECT MAX(c.updated_at) FROM conversations c WHERE c.student_id = s.id) AS last_active
            FROM students s ORDER BY s.student_no
            """
        ).fetchall()
    students = []
    for r in rows:
        students.append({
            "id": r["id"], "name": r["name"], "student_no": r["student_no"],
            "custom_budget": r["budget_usd"] is not None, "disabled": bool(r["disabled"]),
            "questions": r["questions"], "last_active": r["last_active"], **student_quota(r, s),
        })
    return {"default_budget_usd": s.default_budget_usd, "id_label": s.id_label, "students": students}


@app.post("/api/admin/students/import")
async def admin_import_students(request: Request, file: UploadFile = File(...)):
    require_staff(request)
    data = await file.read()
    if len(data) > 5 * 1024 * 1024:
        raise HTTPException(400, "The roster file is too large (over 5 MB).")
    try:
        parsed = roster.parse_roster(file.filename or "", data)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    except Exception as exc:
        raise HTTPException(400, f"Couldn't read this file: {exc}")
    added = updated = 0
    with db.transaction() as conn:
        for r in parsed.rows:
            existing = conn.execute("SELECT id FROM students WHERE student_no = ?", (r.student_no,)).fetchone()
            if existing:
                if r.budget is not None:
                    conn.execute("UPDATE students SET name = ?, budget_usd = ? WHERE id = ?",
                                 (r.name, r.budget, existing["id"]))
                else:
                    conn.execute("UPDATE students SET name = ? WHERE id = ?", (r.name, existing["id"]))
                updated += 1
            else:
                conn.execute("INSERT INTO students(student_no, name, budget_usd) VALUES (?, ?, ?)",
                             (r.student_no, r.name, r.budget))
                added += 1
    return {"added": added, "updated": updated, "messages": parsed.messages}


class StudentIn(BaseModel):
    name: str = Field(min_length=1, max_length=100)
    student_no: str = Field(min_length=1, max_length=100)
    budget_usd: float | None = Field(default=None, ge=0)


@app.post("/api/admin/students")
async def admin_add_student(body: StudentIn, request: Request):
    require_staff(request)
    name, no = roster.normalize_name(body.name), roster.normalize_no(body.student_no)
    if not name or not no:
        raise HTTPException(400, "Both name and ID are required.")
    with db.get_conn() as conn:
        if conn.execute("SELECT 1 FROM students WHERE student_no = ?", (no,)).fetchone():
            raise HTTPException(409, f"ID {no} is already on the roster.")
        conn.execute("INSERT INTO students(student_no, name, budget_usd) VALUES (?, ?, ?)",
                     (no, name, body.budget_usd))
    return {"ok": True}


class StudentPatch(BaseModel):
    name: str | None = Field(default=None, max_length=100)
    budget_usd: float | None = Field(default=None, ge=0)
    use_default_budget: bool = False
    disabled: bool | None = None
    reset_spent: bool = False


@app.patch("/api/admin/students/{student_id}")
async def admin_update_student(student_id: int, body: StudentPatch, request: Request):
    require_staff(request)
    sets: list[str] = []
    args: list[Any] = []
    if body.name is not None:
        name = roster.normalize_name(body.name)
        if not name:
            raise HTTPException(400, "Name can't be empty.")
        sets.append("name = ?")
        args.append(name)
    if body.use_default_budget:
        sets.append("budget_usd = NULL")
    elif body.budget_usd is not None:
        sets.append("budget_usd = ?")
        args.append(body.budget_usd)
    if body.disabled is not None:
        sets.append("disabled = ?")
        args.append(1 if body.disabled else 0)
    if body.reset_spent:
        sets.append("spent_usd = 0")
    if sets:
        with db.get_conn() as conn:
            cur = conn.execute(f"UPDATE students SET {', '.join(sets)} WHERE id = ?", (*args, student_id))
            if cur.rowcount == 0:
                raise HTTPException(404, "Student not found.")
            if body.disabled:
                conn.execute("DELETE FROM sessions WHERE student_id = ?", (student_id,))
    return {"ok": True}


@app.delete("/api/admin/students/{student_id}")
async def admin_delete_student(student_id: int, request: Request):
    require_staff(request)
    with db.get_conn() as conn:
        cur = conn.execute("DELETE FROM students WHERE id = ?", (student_id,))
    if cur.rowcount == 0:
        raise HTTPException(404, "Student not found.")
    return {"ok": True}


class BulkBudgetIn(BaseModel):
    mode: Literal["set", "add"]
    amount: float


@app.post("/api/admin/students/bulk-budget")
async def admin_bulk_budget(body: BulkBudgetIn, request: Request):
    require_staff(request)
    s = settings_mod.load()
    with db.get_conn() as conn:
        if body.mode == "set":
            if body.amount < 0:
                raise HTTPException(400, "The budget can't be negative.")
            cur = conn.execute("UPDATE students SET budget_usd = ?", (body.amount,))
        else:
            cur = conn.execute(
                "UPDATE students SET budget_usd = MAX(0, COALESCE(budget_usd, ?) + ?)",
                (s.default_budget_usd, body.amount),
            )
    return {"ok": True, "updated": cur.rowcount}


# ======================================================================= admin: feedback & logs

@app.get("/api/admin/feedback")
async def admin_feedback(request: Request):
    require_staff(request)
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT f.id, f.content, f.anonymous, f.created_at, s.name, s.student_no "
            "FROM feedback f LEFT JOIN students s ON s.id = f.student_id ORDER BY f.id DESC LIMIT 500"
        ).fetchall()
    return [dict(r) for r in rows]


@app.get("/api/admin/conversations")
async def admin_conversations(request: Request, limit: int = 50, offset: int = 0, student_id: int | None = None):
    require_staff(request)
    limit = max(1, min(limit, 200))
    where, args = "", []
    if student_id is not None:
        where, args = "WHERE c.student_id = ?", [student_id]
    with db.get_conn() as conn:
        rows = conn.execute(
            f"""
            SELECT c.id, c.title, c.is_staff, c.created_at, c.updated_at, s.name, s.student_no,
              (SELECT COUNT(*) FROM messages m WHERE m.conversation_id = c.id AND m.role = 'user') AS questions,
              (SELECT COALESCE(SUM(m.cost_usd), 0) FROM messages m WHERE m.conversation_id = c.id) AS cost_usd
            FROM conversations c LEFT JOIN students s ON s.id = c.student_id
            {where} ORDER BY c.updated_at DESC, c.id DESC LIMIT ? OFFSET ?
            """,
            (*args, limit + 1, max(0, offset)),
        ).fetchall()
    items = [dict(r) for r in rows[:limit]]
    return {"items": items, "has_more": len(rows) > limit}


@app.get("/api/admin/conversations/{conv_id}")
async def admin_conversation(conv_id: int, request: Request):
    require_staff(request)
    with db.get_conn() as conn:
        conv = conn.execute(
            "SELECT c.id, c.title, c.is_staff, c.created_at, s.name, s.student_no FROM conversations c "
            "LEFT JOIN students s ON s.id = c.student_id WHERE c.id = ?", (conv_id,),
        ).fetchone()
        if not conv:
            raise HTTPException(404, "Conversation not found.")
        return {**dict(conv), "messages": _messages_payload(conn, conv_id, admin=True)}


# ======================================================================= admin: materials

@app.get("/api/admin/materials")
async def admin_materials(request: Request):
    require_staff(request)
    status = index_manager.public_status()
    indexed = {f["name"]: f for f in status.get("files", [])}
    files = []
    for p in material_files():
        info = indexed.get(p.name, {})
        st = p.stat()
        files.append({"name": p.name, "size": st.st_size, "modified": st.st_mtime,
                      "chunks": info.get("chunks"), "warning": info.get("warning")})
    return {"files": files, "index": status}


@app.post("/api/admin/materials")
async def admin_upload_materials(request: Request, files: list[UploadFile] = File(...)):
    require_staff(request)
    config.MATERIALS_DIR.mkdir(parents=True, exist_ok=True)
    saved, rejected = [], []
    for upload in files:
        name = safe_filename(upload.filename)
        if not name or Path(name).suffix.lower() not in config.ALLOWED_MATERIAL_SUFFIXES:
            rejected.append(f"{upload.filename}: only PDF, ipynb, md and txt files are supported")
            continue
        dest = config.MATERIALS_DIR / name
        tmp = dest.with_name(dest.name + ".uploading")
        size = 0
        too_big = False
        with tmp.open("wb") as out:
            while chunk := await upload.read(1 << 20):
                size += len(chunk)
                if size > config.MAX_UPLOAD_BYTES:
                    too_big = True
                    break
                out.write(chunk)
        if too_big:
            tmp.unlink(missing_ok=True)
            rejected.append(f"{upload.filename}: larger than 100 MB")
            continue
        os.replace(tmp, dest)
        saved.append(name)
    if saved:
        index_manager.request_rebuild()
    return {"saved": saved, "rejected": rejected}


@app.delete("/api/admin/materials/{name}")
async def admin_delete_material(name: str, request: Request):
    require_staff(request)
    _material_path(name).unlink()
    index_manager.request_rebuild()
    return {"ok": True}


@app.post("/api/admin/reindex")
async def admin_reindex(request: Request):
    require_staff(request)
    index_manager.request_rebuild()
    return {"ok": True}


# ======================================================================= admin: settings

class SettingsIn(BaseModel):
    course_name: str | None = Field(default=None, max_length=100)
    id_label: str | None = Field(default=None, max_length=40)
    model: str | None = Field(default=None, max_length=200)
    reasoning_effort: str | None = None
    embedding_model: str | None = Field(default=None, max_length=200)
    default_budget_usd: float | None = Field(default=None, ge=0, le=10000)
    show_budget: bool | None = None
    max_output_tokens: int | None = Field(default=None, ge=256, le=32000)
    system_prompt: str | None = Field(default=None, max_length=20000)


def _settings_payload() -> dict[str, Any]:
    return {
        **asdict(settings_mod.load()),
        "default_system_prompt": prompts.DEFAULT_SYSTEM_PROMPT,
        "reasoning_choices": list(settings_mod.REASONING_CHOICES),
        "api_key_configured": bool(config.OPENROUTER_API_KEY),
    }


@app.get("/api/admin/settings")
async def admin_get_settings(request: Request):
    require_staff(request)
    return _settings_payload()


@app.put("/api/admin/settings")
async def admin_put_settings(body: SettingsIn, request: Request):
    require_staff(request)
    before = settings_mod.load()
    updates = body.model_dump(exclude_none=True)
    if "reasoning_effort" in updates and updates["reasoning_effort"] not in settings_mod.REASONING_CHOICES:
        raise HTTPException(400, "Invalid reasoning effort.")
    for key in ("course_name", "id_label", "model", "embedding_model", "system_prompt"):
        if key in updates:
            updates[key] = str(updates[key]).strip()
    if updates.get("model") == "":
        raise HTTPException(400, "The model can't be empty.")
    settings_mod.save(updates)
    warnings: list[str] = []
    if config.OPENROUTER_API_KEY and updates.get("model"):
        try:
            ids = {m.get("id") for m in await llm.list_models()}
            if updates["model"] not in ids:
                warnings.append(f"OpenRouter has no model called \"{updates['model']}\". Please check the spelling.")
        except Exception:
            pass
    after = settings_mod.load()
    if after.embedding_model != before.embedding_model:
        index_manager.request_rebuild()
    return {**_settings_payload(), "warnings": warnings}


@app.get("/api/admin/models")
async def admin_models(request: Request):
    require_staff(request)
    return await _model_options(llm.list_models)


@app.get("/api/admin/embedding-models")
async def admin_embedding_models(request: Request):
    require_staff(request)
    return await _model_options(llm.list_embedding_models)


async def _model_options(fetch) -> list[dict[str, Any]]:
    try:
        models = await fetch()
    except Exception as exc:
        raise HTTPException(502, f"Couldn't fetch the OpenRouter model list: {exc}")

    def per_million(value: Any) -> float | None:
        try:
            return round(float(value) * 1e6, 4)
        except (TypeError, ValueError):
            return None

    out = []
    for m in models:
        pricing = m.get("pricing") or {}
        out.append({
            "id": m.get("id"), "name": m.get("name"), "context_length": m.get("context_length"),
            "input_per_m": per_million(pricing.get("prompt")),
            "output_per_m": per_million(pricing.get("completion")),
        })
    return sorted((o for o in out if o["id"]), key=lambda o: o["id"])


# Static assets last, so the routes above take precedence.
app.mount("/static", StaticFiles(directory=config.STATIC_DIR), name="static")
