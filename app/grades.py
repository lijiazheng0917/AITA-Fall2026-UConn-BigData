"""The course staff's own grades, imported from their grading spreadsheet.

The AI's feedback has to agree with the official grades, so each student's scores and the grader's
notes (and the grading rubric) go into the feedback prompt. Students never see them directly.

Any layout works: CSV or Excel (every sheet), as long as some column holds the students' NetIDs.
Rows are grouped by student, so a sheet of item scores (many rows per student) works as well as one
row per student. Title lines above a table are kept as notes, and sheets without any NetIDs (a rubric,
scoring rules) become the assignment's grading rubric. Name columns are left out: the model doesn't
need them.
"""
from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass, field
from typing import Any

from .roster import name_tokens, normalize_no, read_tables

MAX_DETAILS = 12000     # characters of grading per student
MAX_RUBRIC = 20000


@dataclass
class GradesParse:
    details: dict[int, str] = field(default_factory=dict)    # student id -> that student's grading
    rubric: str = ""                                          # from sheets without NetIDs
    unknown: list[str] = field(default_factory=list)          # IDs that aren't on the roster
    messages: list[str] = field(default_factory=list)


def _text(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elif isinstance(value, dt.datetime):
        value = value.strftime("%Y-%m-%d %H:%M") if (value.hour or value.minute) else value.strftime("%Y-%m-%d")
    elif isinstance(value, dt.date):
        value = value.isoformat()
    return re.sub(r"\s+", " ", str(value)).strip()


def _is_name(cell: str, roster_name: str) -> bool:
    """A full name, or part of one, of this student ("Doe, Jane", "Jane", "Doe")."""
    tokens = set(name_tokens(cell))
    return bool(tokens) and tokens <= set(name_tokens(roster_name))


def _looks_like_id(cell: str) -> bool:
    return bool(cell) and len(cell) <= 32 and " " not in cell and bool(re.search(r"\d", cell))


def _cap(text: str, limit: int) -> str:
    return text if len(text) <= limit else text[:limit].rstrip() + "\n… (truncated)"


def parse_grades(files: list[tuple[str, bytes]], roster: dict[str, tuple[int, str]]) -> GradesParse:
    """Read grading spreadsheets. `roster` maps normalized NetID -> (student id, name)."""
    per_student: dict[int, list[str]] = {}
    rubric: list[str] = []
    unknown: set[str] = set()
    messages: list[str] = []
    for filename, data in files:
        try:
            tables = read_tables(filename, data)
        except Exception as exc:
            messages.append(f"{filename}: couldn't read it ({exc}).")
            continue
        for sheet, raw in tables:
            label = f"{filename} › {sheet}" if sheet and len(tables) > 1 else filename
            rows = [[_text(v) for v in row] for row in raw]
            rows = [r for r in rows if any(r)]
            if not rows:
                continue
            width = max(len(r) for r in rows)
            rows = [r + [""] * (width - len(r)) for r in rows]
            # The NetID column is the one holding the most roster IDs.
            hits = [sum(1 for r in rows if normalize_no(r[j]) in roster) for j in range(width)]
            id_col = max(range(width), key=lambda j: hits[j])
            if not hits[id_col]:
                rubric.append(label + "\n" + "\n".join(" | ".join(c for c in r if c) for r in rows))
                messages.append(f"{label}: no NetIDs, so it's used as the grading rubric.")
                continue
            first = next(i for i, r in enumerate(rows) if normalize_no(r[id_col]) in roster)
            header_at = next((i for i in range(first - 1, -1, -1) if sum(1 for c in rows[i] if c) >= 2), None)
            headers = rows[header_at] if header_at is not None else [""] * width
            notes = [" ".join(c for c in r if c) for r in rows[:first if header_at is None else header_at]]
            if notes:
                rubric.append(f"{label} (notes)\n" + "\n".join(notes))
            body = [(roster[normalize_no(r[id_col])], r) for r in rows[first:] if normalize_no(r[id_col]) in roster]
            skip = {id_col} | {
                j for j in range(width)
                if sum(1 for (_, name), r in body if r[j] and _is_name(r[j], name)) * 2 >= len(body)
            }
            grouped: dict[int, list[str]] = {}
            for (sid, _name), r in body:
                pairs = [f"{headers[j]}: {r[j]}" if headers[j] else r[j]
                         for j in range(width) if j not in skip and r[j]]
                grouped.setdefault(sid, []).append("- " + "; ".join(pairs))
            for r in rows[first:]:
                cell = r[id_col]
                if normalize_no(cell) not in roster and _looks_like_id(cell):
                    unknown.add(cell)
            for sid, lines in grouped.items():
                per_student.setdefault(sid, []).append(label + "\n" + "\n".join(lines))
            messages.append(f"{label}: grades for {len(grouped)} student(s).")
    return GradesParse(
        details={sid: _cap("\n\n".join(parts), MAX_DETAILS) for sid, parts in per_student.items()},
        rubric=_cap("\n\n".join(rubric), MAX_RUBRIC),
        unknown=sorted(unknown),
        messages=messages,
    )


_SCORE_KEY = re.compile(r"\b(?:score|total|grade|points)\b", re.I)
_OUT_OF = re.compile(r"(?:/|out of)\s*(\d+(?:\.\d+)?)", re.I)
_SCORE_TEXT = re.compile(r"\b(?:score|total|grade)\b\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:/|out of)\s*(\d+(?:\.\d+)?)", re.I)


def _number(text: str) -> float | None:
    try:
        return float(text.strip())
    except ValueError:
        return None


def score_of(details: str) -> dict[str, float | None] | None:
    """The overall score in a student's grading text, e.g. "Score / 100: 93" -> {"score": 93, "out_of": 100}.

    The first "<score/total/grade> ...: <number>" field wins (summary rows come before item rows); plain
    text such as "Score 18/20" works too. None when there's no score.
    """
    for line in (details or "").splitlines():
        for field_text in line.lstrip("- ").split("; "):
            key, sep, value = field_text.partition(": ")
            number = _number(value) if sep else None
            if number is not None and _SCORE_KEY.search(key):
                out_of = _OUT_OF.search(key)
                return {"score": number, "out_of": float(out_of.group(1)) if out_of else None}
    m = _SCORE_TEXT.search(details or "")
    if m:
        return {"score": float(m.group(1)), "out_of": float(m.group(2))}
    return None
