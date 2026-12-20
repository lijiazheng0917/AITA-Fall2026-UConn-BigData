"""Course settings the TA edits in the admin page (stored in SQLite)."""
from __future__ import annotations

from dataclasses import dataclass

from . import db
from .prompts import DEFAULT_SYSTEM_PROMPT

REASONING_CHOICES = ("", "low", "medium", "high")   # "" = the model's own default

DEFAULTS: dict[str, str] = {
    "course_name": "My Course",
    "course_term": "",                  # a line above the course name on the sign-in page, e.g. "UConn · Fall 2026"
    "site_name": "AI TA",               # what the site is called on the sign-in page and in the browser tab
    "student_notice": "",
    "welcome_note": "",                 # a note on the Ask page under the example questions (Markdown), e.g. what the AI
                                        # can and can't see; empty: no note
    "id_label": "Student ID",
    "model": "deepseek/deepseek-v4.1-flash-1017",
    "reasoning_effort": "low",
    "embedding_model": "qwen/qwen3-embedding-8b",
    "default_budget_usd": "2",
    "show_budget": "0",                 # show students their remaining budget
    "slide_notes": "1",                 # have the model write study notes for each lecture slide
    "max_output_tokens": "2500",
    "system_prompt": DEFAULT_SYSTEM_PROMPT,
}


@dataclass
class Settings:
    course_name: str
    course_term: str
    site_name: str
    student_notice: str
    welcome_note: str
    id_label: str
    model: str
    reasoning_effort: str
    embedding_model: str
    default_budget_usd: float
    show_budget: bool
    slide_notes: bool
    max_output_tokens: int
    system_prompt: str


def _to_float(value: str, default: float) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return default


def _to_int(value: str, default: int) -> int:
    try:
        return int(float(value))
    except (TypeError, ValueError):
        return default


def load() -> Settings:
    raw = dict(DEFAULTS)
    with db.get_conn() as conn:
        for row in conn.execute("SELECT key, value FROM settings"):
            if row["key"] in raw:
                raw[row["key"]] = row["value"]
    effort = raw["reasoning_effort"].strip()
    return Settings(
        course_name=raw["course_name"].strip() or DEFAULTS["course_name"],
        course_term=raw["course_term"].strip()[:80],
        site_name=raw["site_name"].strip()[:60] or DEFAULTS["site_name"],
        student_notice=raw["student_notice"].strip()[:2000],
        welcome_note=raw["welcome_note"].strip()[:2000],
        id_label=raw["id_label"].strip()[:40] or DEFAULTS["id_label"],
        model=raw["model"].strip() or DEFAULTS["model"],
        reasoning_effort=effort if effort in REASONING_CHOICES else DEFAULTS["reasoning_effort"],
        embedding_model=raw["embedding_model"].strip(),
        default_budget_usd=max(0.0, _to_float(raw["default_budget_usd"], 2.0)),
        show_budget=raw["show_budget"].strip().lower() in ("1", "true", "yes", "on"),
        slide_notes=raw["slide_notes"].strip().lower() in ("1", "true", "yes", "on"),
        max_output_tokens=min(32000, max(256, _to_int(raw["max_output_tokens"], 2500))),
        system_prompt=raw["system_prompt"].strip() or DEFAULT_SYSTEM_PROMPT,
    )


def save(updates: dict[str, object]) -> None:
    with db.transaction() as conn:
        for key, value in updates.items():
            if key not in DEFAULTS or value is None:
                continue
            conn.execute(
                "INSERT INTO settings(key, value) VALUES (?, ?) "
                "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
                (key, str(value)),
            )
