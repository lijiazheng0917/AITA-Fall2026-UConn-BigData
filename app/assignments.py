"""Homework and exams.

Homework: the TA uploads the handout notebook(s), optionally a reference solution, and the students'
submissions (a HuskyCT / Blackboard "download assignment" zip, or single notebooks for one NetID).
The model writes feedback on each submission. Students who submitted see their own notebook and,
once released, the feedback; students who didn't submit see only the original handout.

Exams: the TA uploads the exam (.docx / .md / .txt); it is split into numbered questions and the model
writes an answer with an explanation for each, which the TA reviews before releasing.
"""
from __future__ import annotations

import asyncio
import functools
import io
import json
import logging
import re
import shutil
import zipfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from . import config, db, llm, search
from . import settings as settings_mod
from .ingest import _join, docx_blocks, notebook_cell_pieces, notebook_cells, notebook_model_text, split_questions

log = logging.getLogger("aita.assignments")

MAX_NOTEBOOK_BYTES = 50 * 1024 * 1024
MAX_NESTED_ZIP_BYTES = 30 * 1024 * 1024
GRADEBOOK_NAME = re.compile(
    r"_(?P<user>[A-Za-z0-9.\-]+)_attempt_(?P<ts>\d{4}-\d{2}-\d{2}-\d{2}-\d{2}-\d{2})(?:_(?P<orig>.+))?$")

FEEDBACK_SYSTEM = (
    "You are a teaching assistant for the course {course}. You write clear, specific and encouraging feedback "
    "on a student's homework. You never give or guess a numeric grade; official grades come from the course staff."
)

FEEDBACK_PROMPT = """Assignment: {title}{part_note}

=== The assignment handout ===
{handout}

=== Reference solution from the instructor (for your judgment only) ===
{solution}
{grading}
=== The student's submitted notebook ===
{submission}

---
Write feedback for the student in Markdown, addressing them as "you":

## Summary
Two or three sentences on the overall quality of the work.

## Section by section
For each graded section of the handout (keep its title and point value), start the line with ✅ (done correctly), ⚠️ (partly right) or ❌ (missing or wrong), then give one to three short bullets: what is right, what is wrong or missing and why, and how to fix it (the key idea or a hint).

## What to review
Two or three bullets naming the concepts or lecture topics to revisit.

Rules: judge from the student's code and its outputs; if an output shows an error, say so. Don't copy code from the reference solution. Don't give a score. Put every heading on a line of its own, with a blank line after it. Stay under 600 words.{grading_rules}"""

# When the staff's grades for the student are known, the feedback must agree with them.
GRADED_RULES = """

The course staff's grading above is final, and your feedback must agree with it:
- Mark a section ✅ if it received full credit, ⚠️ if it lost some points and ❌ if it received none. Where the handout's sections and the graded items don't line up one to one, a section gets ⚠️ or ❌ only if points were taken off for something in it.
- For every deduction in this notebook, explain what was wrong or missing (based on the grader's notes, pointing to the student's code) and how to fix it.
- Don't mark problems the grader didn't take points off for, and don't question the grade; you may mention such a problem briefly as a tip under a ✅ section.
- Don't state scores or how many points were lost, and don't quote the grading record: write as the student's TA explaining their work."""

# The feedback's specific points, attached to the code cells they're about (shown beside the code).
ANNOTATE_SYSTEM = (
    "You attach a teaching assistant's feedback to the exact places in a student's notebook that it is about. "
    "You never add criticism of your own."
)

ANNOTATE_PROMPT = """=== The student's notebook (every cell is labelled [cell N]; text cells say "text") ===
{notebook}

=== The feedback the student received ===
{feedback}

---
Turn the feedback's points about specific cells into margin comments shown beside those cells. For each point:
- "cell": the number N of the [cell N] where the problem is visible; for something missing, the cell where it
  should have been (an empty answer or text cell, the fill-in code cell, or the cell with the results to discuss);
- "mark": copy the verdict of the feedback section the point comes from: "❌" if that section is marked ❌,
  "⚠️" if it's marked ⚠️, and "💡" for everything else (points under a ✅ section, tips, suggestions, style).
  Never give ❌ or ⚠️ to a point from a section the feedback marked ✅;
- "text": one or two short sentences to the student ("you"), saying what's wrong and the key idea for fixing it.
Only use points the feedback makes; skip general remarks that don't belong to one cell. Every ❌ or ⚠️ section of
the feedback should get a comment. At most 8 comments.
Reply with JSON only, no prose: {{"comments": [{{"cell": 30, "mark": "❌", "text": "..."}}]}}"""

# The model occasionally leaves out the line break after a heading ("## SummaryStrong work on…"),
# which turns the whole paragraph into the heading. Put the break back.
RUN_ON_HEADING = re.compile(r"^(#{1,6}[ \t]*)(Summary|Section by section|What to review)(?=[A-Za-z0-9(\"\u201c'])",
                            re.M | re.I)


def tidy_markdown(text: str) -> str:
    """Repair a heading that ran into the text under it."""
    return RUN_ON_HEADING.sub(lambda m: f"{m.group(1)}{m.group(2)}\n\n", text).strip()


ANNOTATION_MARKS = {"❌": "❌", "✖": "❌", "✗": "❌", "⚠️": "⚠️", "⚠": "⚠️", "💡": "💡"}


def annotation_notebook_text(nb: dict[str, Any], limit: int = 60000) -> str:
    """The notebook for the comments step: like the feedback's view, but text cells are numbered too, so a
    point about something missing can sit beside the empty answer cell."""
    for budget in (1200, 400, 120):
        parts = [piece if piece.startswith("[cell ") else f"[cell {n}] (text)\n{piece}"
                 for n, piece in notebook_cell_pieces(nb, output_chars=budget)]
        text = "\n\n".join(parts)
        if len(text) <= limit:
            return text
    return text[:limit] + "\n… (notebook truncated)"


def commentable_cells(nb: dict[str, Any]) -> set[int]:
    """Cell numbers (1-based, as in [cell N]) that are shown to the student: code and text cells."""
    return {n for n, c in enumerate(notebook_cells(nb), start=1) if c.get("cell_type") in ("code", "markdown")}


def comment_list(text: str) -> list[Any] | None:
    """The "comments" list in the model's reply ([] when it says there's nothing to comment on), or None when the reply
    has none: it's empty, or not the JSON asked for."""
    start, end = text.find("{"), text.rfind("}")
    if start < 0 or end < start:
        return None
    try:
        data = json.loads(text[start:end + 1])
    except ValueError:
        return None
    items = data.get("comments") if isinstance(data, dict) else None
    return items if isinstance(items, list) else None


def parse_annotations(text: str, code_cells: set[int]) -> list[dict[str, Any]]:
    """The model's margin comments, kept only if they point at a real cell; at most 10."""
    out: list[dict[str, Any]] = []
    for item in comment_list(text) or []:
        if not isinstance(item, dict):
            continue
        try:
            n = int(item.get("cell"))
        except (TypeError, ValueError):
            continue
        mark = ANNOTATION_MARKS.get(str(item.get("mark", "")).strip())
        note = re.sub(r"\s+", " ", str(item.get("text", ""))).strip()
        if n in code_cells and mark and note:
            out.append({"n": n, "mark": mark, "text": note[:600]})
        if len(out) == 10:
            break
    return out


EXAM_SYSTEM = (
    "You are an expert teaching assistant for the course {course}. You write correct, concise model answers "
    "with explanations that students can learn from."
)

EXAM_PROMPT = """This is question {qno} of the {title}:

{question}

Write in Markdown:
**Answer:** the final answer (for questions about code, the exact output).
**Explanation:** a short, step-by-step explanation a student can follow.
If the question asks for a number of things ("list three ...", "write two ways ..."), give more correct ones than it asks for: the standard ones, usually five to eight, each in a few words. Say that any of them is a correct answer, since students may have chosen different ones.
Use code blocks and LaTeX ($...$) where they help. If the question is ambiguous, state your assumption. Stay under 350 words."""


def grading_text(rubric: str, details: str, part: str, parts: list[str]) -> tuple[str, str]:
    """The staff's grading for the feedback prompt, and the extra rules ('' and '' when there's none)."""
    rubric, details = (rubric or "").strip(), (details or "").strip()
    if not rubric and not details:
        return "", ""
    lines = ["", "=== The course staff's grading (never shown to the student) ==="]
    if rubric:
        lines += ["Grading rubric:", rubric, ""]
    if details:
        if len(parts) > 1 and part in parts:
            details = _rows_for_part(details, part, parts)
            numbers = _part_numbers(parts)
            which = f" (part {numbers[parts.index(part)]})" if numbers else ""
            lines.append(f"This homework has {len(parts)} parts ({', '.join(parts)}) and this notebook is {part}{which}. "
                         "The grades below may cover every part: write only about this part, and leave out graded items "
                         "and deductions that belong to the other parts.")
        lines += ["How the grader scored this student, with their notes:", details, ""]
    return "\n".join(lines) + "\n", GRADED_RULES if details else ""


def _part_numbers(parts: list[str]) -> list[str] | None:
    """Each part's number from its file name (hw3-2.ipynb -> "2"), if every part has a different one."""
    numbers = [str(int(found[-1])) if (found := re.findall(r"\d+", Path(name).stem)) else "" for name in parts]
    return numbers if all(numbers) and len(set(numbers)) == len(numbers) else None


def _rows_for_part(details: str, part: str, parts: list[str]) -> str:
    """Drop grade rows that name another part ("Part: 2"), so feedback on one notebook isn't about the other."""
    numbers = _part_numbers(parts) or [""] * len(parts)
    others = set()
    for name, number in zip(parts, numbers):
        if name != part:
            others |= {name.lower(), Path(name).stem.lower()} | ({number} if number else set())
    kept = [line for line in details.splitlines()
            if not ((m := re.search(r"(?:^- |; )Part: ([^;]+)", line)) and m.group(1).strip().lower() in others)]
    return "\n".join(kept)


def feedback_prompt(a: Any, part: str, student_nb: dict[str, Any], handout_text: dict[str, str],
                    solution_text: dict[str, str], rubric: str = "", details: str = "") -> str:
    grading, rules = grading_text(rubric, details, part, list(handout_text))
    return FEEDBACK_PROMPT.format(
        title=a["title"], part_note=f" ({part})" if part and len(handout_text) > 1 else "",
        handout=handout_text.get(part) or next(iter(handout_text.values()), "(not provided)"),
        solution=solution_text.get(part) or "(none provided; judge correctness yourself)",
        grading=grading,
        submission=notebook_model_text(student_nb, limit=60000),
        grading_rules=rules,
    )


def adir(aid: int) -> Path:
    return config.ASSIGNMENTS_DIR / str(aid)


def stored_path(rel: str) -> Path:
    base = config.ASSIGNMENTS_DIR.resolve()
    path = (base / rel).resolve()
    if not path.is_relative_to(base):
        raise ValueError("bad path")
    return path


def load_notebook(rel: str) -> dict[str, Any]:
    return json.loads(stored_path(rel).read_text(encoding="utf-8"))


def safe_name(name: str) -> str:
    name = Path(name or "").name
    name = re.sub(r'[\\/:*?"<>|\x00-\x1f]', "_", name).strip().lstrip(".")
    return name[:120] or "file"


def files(aid: int, role: str | None = None) -> list[Any]:
    with db.get_conn() as conn:
        if role:
            return conn.execute("SELECT * FROM assignment_files WHERE assignment_id = ? AND role = ? ORDER BY name",
                                (aid, role)).fetchall()
        return conn.execute("SELECT * FROM assignment_files WHERE assignment_id = ? ORDER BY role, name", (aid,)).fetchall()


# ---------------------------------------------------------------- matching notebooks to handout parts

def _signature(nb: dict[str, Any]) -> set[str]:
    sig = set()
    for cell in notebook_cells(nb):
        if cell.get("cell_type") == "markdown":
            text = re.sub(r"\s+", " ", _join(cell.get("source"))).strip().lower()
            if len(text) > 15:
                sig.add(text[:160])
    return sig


def _handout_signatures(aid: int) -> list[tuple[str, set[str]]]:
    out = []
    for row in files(aid, "handout"):
        if row["name"].lower().endswith(".ipynb"):
            try:
                out.append((row["name"], _signature(load_notebook(row["stored"]))))
            except Exception:
                out.append((row["name"], set()))
    return out


def classify(nb: dict[str, Any], filename: str, handouts: list[tuple[str, set[str]]]) -> str:
    """Which handout a notebook answers: shared markdown text first, then digits in the file name."""
    if not handouts:
        return ""
    if len(handouts) == 1:
        return handouts[0][0]
    sig = _signature(nb)
    scores = sorted(((len(hsig & sig), name) for name, hsig in handouts), reverse=True)
    if scores[0][0] > 0 and scores[0][0] > scores[1][0]:
        return scores[0][1]
    digits = re.sub(r"\D+", "", filename)
    for name, _ in handouts:
        key = re.sub(r"\D+", "", Path(name).stem)
        if key and key in digits:
            return name
    return scores[0][1]


# ---------------------------------------------------------------- importing submissions

@dataclass
class Candidate:
    user: str
    ts: str
    name: str
    data: bytes


def candidates_from_zip(path: Path) -> tuple[list[Candidate], int]:
    """Notebooks in a gradebook zip: 'Assignment 1_<netid>_attempt_<timestamp>_<file>.ipynb'.

    Students sometimes attach a zip (even without an extension) holding their notebooks; those are
    unpacked and credited to the same attempt.
    """
    found: list[Candidate] = []
    skipped = 0
    with zipfile.ZipFile(path) as zf:
        for info in zf.infolist():
            base = info.filename.rsplit("/", 1)[-1]
            if info.is_dir() or not base or base.startswith(".") or "__MACOSX" in info.filename:
                continue
            lower = base.lower()
            if lower.endswith(".ipynb"):
                if info.file_size > MAX_NOTEBOOK_BYTES:
                    skipped += 1
                    continue
                found.append(candidate(base, zf.read(info)))
                continue
            if lower.endswith(".txt"):
                continue
            inner = _nested_notebooks(zf, info, base)
            if inner:
                found += inner
            else:
                skipped += 1
    return found, skipped


def _nested_notebooks(zf: zipfile.ZipFile, info: zipfile.ZipInfo, base: str) -> list[Candidate]:
    if info.file_size > MAX_NESTED_ZIP_BYTES:
        return []
    data = zf.read(info)
    if not zipfile.is_zipfile(io.BytesIO(data)):
        return []
    outer = candidate(base, b"")
    out = []
    with zipfile.ZipFile(io.BytesIO(data)) as inner:
        for item in inner.infolist():
            name = item.filename.rsplit("/", 1)[-1]
            if (name.lower().endswith(".ipynb") and not name.startswith(".") and "__MACOSX" not in item.filename
                    and item.file_size <= MAX_NOTEBOOK_BYTES):
                out.append(Candidate(outer.user, outer.ts, name, inner.read(item)))
    return out


def _work_done(nb: dict[str, Any]) -> tuple[int, int]:
    """(code cells with outputs, non-empty code cells): breaks ties between files of the same attempt."""
    code = [c for c in notebook_cells(nb) if c.get("cell_type") == "code"]
    return (sum(1 for c in code if c.get("outputs")), sum(1 for c in code if _join(c.get("source")).strip()))


def candidate(filename: str, data: bytes, netid: str | None = None) -> Candidate:
    m = GRADEBOOK_NAME.search(filename)
    if m:
        return Candidate((netid or m["user"]).lower(), m["ts"], m["orig"] or filename, data)
    user = netid or re.split(r"[_.\s-]", filename, maxsplit=1)[0]
    return Candidate(user.lower(), "", filename, data)


def import_submissions(aid: int, cands: list[Candidate]) -> dict[str, Any]:
    """Store the latest attempt per (student, part) and queue feedback. Unknown NetIDs are reported."""
    with db.get_conn() as conn:
        roster = {r["student_no"]: r["id"] for r in conn.execute("SELECT id, student_no FROM students")}
    handouts = _handout_signatures(aid)
    latest: dict[tuple[int, str], tuple[Candidate, dict]] = {}
    unknown, bad = set(), []
    for c in cands:
        sid = roster.get(c.user)
        if sid is None:
            unknown.add(c.user)
            continue
        try:
            nb = json.loads(c.data.decode("utf-8"))
            if not isinstance(nb, dict):
                raise ValueError
        except Exception:
            bad.append(c.name)
            continue
        key = (sid, classify(nb, c.name, handouts))
        if key not in latest:
            latest[key] = (c, nb)
            continue
        prev, prev_nb = latest[key]
        if c.ts > prev.ts or (c.ts == prev.ts and _work_done(nb) > _work_done(prev_nb)):
            latest[key] = (c, nb)
    imported = 0
    with db.transaction() as conn:
        for (sid, part), (c, _nb) in latest.items():
            rel = f"{aid}/submissions/{sid}/{safe_name(part or 'submission.ipynb')}"
            dest = stored_path(rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_bytes(c.data)
            submitted = None
            if c.ts:
                d, t = c.ts[:10], c.ts[11:].replace("-", ":")
                submitted = f"{d} {t}"
            conn.execute(
                """INSERT INTO submissions(assignment_id, student_id, part, original_name, stored, submitted_at)
                   VALUES (?, ?, ?, ?, ?, ?)
                   ON CONFLICT(assignment_id, student_id, part) DO UPDATE SET
                     original_name = excluded.original_name, stored = excluded.stored, submitted_at = excluded.submitted_at,
                     feedback = NULL, feedback_state = 'pending', feedback_error = NULL""",
                (aid, sid, part, c.name, rel, submitted),
            )
            imported += 1
    return {"imported": imported, "students": len({sid for sid, _ in latest}),
            "unknown_netids": sorted(unknown), "unreadable": bad}


# ---------------------------------------------------------------- a student's own work, for their questions

OWN_PIECE_CHARS = 1600


def own_work(student_id: int, preview: bool = False) -> list[tuple[str, str, str, dict[str, Any]]]:
    """(source, location, text, link) excerpts of a student's own homework, for retrieval when they ask questions.
    The link says where the excerpt is in Assignments (homework, part, and cell or feedback).

    Same rule as asking in Assignments: only homework that is visible and whose feedback has been released
    (so the AI never critiques work before the TA has reviewed the feedback), and only the student's own
    notebooks and feedback. Never grades, never anyone else's work.
    """
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.id, a.title, a.released, x.part, x.stored, x.feedback, x.feedback_state FROM submissions x "
            "JOIN assignments a ON a.id = x.assignment_id WHERE x.student_id = ? AND a.kind = 'homework' "
            + ("" if preview else "AND a.visible = 1 AND a.released = 1 ") + "ORDER BY a.position, a.id, x.part",
            (student_id,)).fetchall()
    out: list[tuple[str, str, str, dict[str, Any]]] = []
    for r in rows:
        link = {"type": "assignment", "id": r["id"], "title": r["title"], "part": r["part"]}
        part = r["part"] or "notebook"
        try:
            mtime = stored_path(r["stored"]).stat().st_mtime_ns
            pieces = _notebook_pieces(r["stored"], mtime)
        except Exception:
            pieces = ()
        out += [(f"{r['title']} — your submission", f"{part}, {where}", text, {**link, "cell": first})
                for where, text, first in pieces]
        if (r["released"] or preview) and r["feedback_state"] == "done" and r["feedback"]:
            out += [(f"{r['title']} — AI feedback on your work", part, text, {**link, "feedback": True})
                    for text in _feedback_pieces(r["feedback"])]
    return out


# A question that names a homework ("hw2", "homework 2", "assignment 2") searches only that homework.
NAMED_HOMEWORK = re.compile(r"\b(?:hw|homework|assignment)\s*#?\s*(\d+)", re.I)
# A question about the student's own work ("my code", "lost points", "what did I do wrong") takes any match;
# other questions bring in the student's work only on a strong keyword match.
ABOUT_OWN_WORK = re.compile(
    r"\b(?:my|mine)\b[^.?!]*\b(?:code|work|homework|hw|assignment|submission|notebook|answer|solution|feedback|"
    r"grade|score|mistake|error|output|result|model)s?\b|\blos[te]\b[^.?!]*\bpoints?\b|\bdid i\b|\bdeduct", re.I)
OWN_WORK_SPECIFIC = 1.1     # about one distinctive word matched: enough for questions about their own work
OWN_WORK_MIN_SCORE = 1.8    # about two: needed for other questions


# A question about how the student did on an exam ("what did I get wrong on the midterm?") also gets their score.
EXAM_WORD = re.compile(r"\b(?:exam|midterm|test)s?\b", re.I)
HOW_THEY_DID = re.compile(r"\b(?:wrong|los[te]|scored?|scores|grades?|points?|mistakes?|missed|did i|my result)\b", re.I)

# A question that names an exam, or asks for past exam papers, gets the exam's whole list of questions: asked "do you
# have the midterm paper?", the AI would otherwise find no question that matches and say there's no midterm. The
# final isn't on the site, so a question about it brings in the other exams' questions only if it names one.
TITLE_FILLER = {"exam", "exams", "examination", "test", "tests", "paper", "papers", "the", "a", "an", "of", "and", "for"}
PAST_PAPERS = re.compile(r"\b(?:(?:past|previous|old|practice|sample)\s+(?:exams?|papers?|tests?)|exam\s+papers?)\b"
                         r"|试卷|考卷|期中", re.I)
FINAL_EXAM = re.compile(r"\bfinals?\b|期末", re.I)
_WORD = re.compile(r"[a-z]+|\d+")


def _one_typo(a: str, b: str) -> bool:
    """Whether two words are the same, or one typo apart: a letter wrong, missing, extra, or two letters swapped."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        return len(diff) == 1 or (len(diff) == 2 and diff[1] == diff[0] + 1
                                   and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]])
    short, long = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(short) and short[i] == long[i]:
        i += 1
    return short[i:] == long[i + 1:]


def names_exam(query: str, title: str) -> bool:
    """Whether a question names this exam: it has every word of the title that isn't just "exam" or the like, with
    one typo allowed in words of five letters or more. "misterm", "mid-term", "mid term" and "midterms" all name
    the Midterm; "midterm" alone doesn't name "Midterm 2"."""
    keys = [w for w in _WORD.findall(title.lower()) if w not in TITLE_FILLER]
    words = _WORD.findall(query.lower())
    if not keys:
        return False
    if all(k.isdigit() for k in keys):        # "Exam 1": only the whole title will do, not any "1"
        whole = " ".join(_WORD.findall(title.lower()))
        return whole in " ".join(words) or whole.replace(" ", "") in words
    seen = set(words) | {a + b for a, b in zip(words, words[1:])}
    seen |= {w[:-1] for w in seen if len(w) > 3 and w.endswith("s")}
    return all(k in seen if k.isdigit() or len(k) < 5 else any(_one_typo(k, w) for w in seen) for k in keys)


def _exam_overview(title: str, questions: list[tuple[int, str]]) -> str:
    lines = [f"{title}: an exam that is over. Students can open it in Assignments, where every question has the course "
             f"staff's model answer. Its {len(questions)} question{'s' if len(questions) != 1 else ''}:"]
    for qno, text in questions:
        text = text.strip()
        if not re.match(r"Q\s*\d+", text, re.I):
            text = f"Q{qno}: {text}"
        lines.append(text if len(text) <= 600 else text[:599].rstrip() + "…")
    overview = "\n\n".join(lines)
    return overview if len(overview) <= 8000 else overview[:8000].rstrip() + "\n… (the rest are in Assignments)"


def exam_hits(query: str, student_id: int | None, preview: bool = False) -> list[search.Hit]:
    """Exams that are over, with their model answers, as they relate to the question (often not at all): an exam's
    whole list of questions when the question names it or asks for past papers, and the questions that match it.

    Only exams whose answers are released and that students can see (a test account sees the rest too):
    students already see these in Assignments. For a question about the student's own exam, also their score,
    which is only a total: nothing records which questions lost points.
    """
    shown = "" if preview else " AND a.visible = 1 AND a.released = 1"
    with db.get_conn() as conn:
        rows = conn.execute(
            "SELECT a.id, a.title, q.qno, q.question, q.answer FROM exam_questions q JOIN assignments a ON a.id = q.assignment_id "
            "WHERE a.kind = 'exam' AND q.answer_state = 'done' AND q.answer IS NOT NULL" + shown +
            " ORDER BY a.position, a.id, q.qno").fetchall()
        scores = conn.execute(
            "SELECT a.id, a.title, g.details FROM grades g JOIN assignments a ON a.id = g.assignment_id "
            "WHERE a.kind = 'exam' AND g.student_id = ?" + shown, (student_id,)).fetchall() if student_id else []
    exams: dict[int, tuple[str, list[tuple[int, str]]]] = {}
    for r in rows:
        exams.setdefault(r["id"], (r["title"], []))[1].append((r["qno"], r["question"]))
    named = [aid for aid, (title, _) in exams.items() if names_exam(query, title)]
    if not named and PAST_PAPERS.search(query) and not FINAL_EXAM.search(query):
        named = list(exams)
    hits = []
    for aid in named:
        title, questions = exams[aid]
        count = f"{len(questions)} question{'s' if len(questions) != 1 else ''}"
        hits.append(search.Hit(f"{title} — all questions", count, _exam_overview(title, questions), 0.0,
                               {"type": "assignment", "id": aid, "title": title}))
    docs = [(f"{r['title']} — Q{r['qno']}", "question and model answer", f"{r['question']}\n\nModel answer:\n{r['answer']}",
             {"type": "assignment", "id": r["id"], "title": r["title"], "qno": r["qno"]}) for r in rows]
    hits += search.best_matches(query, docs, 2, OWN_WORK_MIN_SCORE)
    about_exam = EXAM_WORD.search(query) or any(names_exam(query, r["title"]) for r in scores)
    if scores and about_exam and HOW_THEY_DID.search(query):
        from .grades import score_of
        for r in scores:
            got = score_of(r["details"])
            if got and got.get("score") is not None:
                total = f" / {got['out_of']:g}" if got.get("out_of") else ""
                text = (f"The student's {r['title']} score: {got['score']:g}{total}. Only the total is recorded: there is no "
                        f"record of which questions lost points (the course staff have that). The questions and model "
                        f"answers are in Assignments.")
                hits.insert(0, search.Hit(f"{r['title']} — your score", "total", text, 0.0,
                                          {"type": "assignment", "id": r["id"], "title": r["title"]}))
    return hits


def own_work_hits(student_id: int, query: str, preview: bool = False) -> list[search.Hit]:
    """Excerpts of the student's own homework that relate to their question (often none)."""
    docs = own_work(student_id, preview)
    if not docs:
        return []
    is_feedback = lambda d: d[0].endswith("AI feedback on your work")   # noqa: E731
    named = {str(int(n)) for n in NAMED_HOMEWORK.findall(query)}
    if named:
        chosen = [d for d in docs if named & {str(int(n)) for n in re.findall(r"\d+", d[0].split(" — ")[0])}]
        if chosen:   # that homework's feedback (it lists what was wrong), plus code that matches the question
            feedback = [search.Hit(*d[:3], 0.0, d[3]) for d in chosen if is_feedback(d)][:6]
            work = [d for d in chosen if not is_feedback(d)]
            return feedback + search.best_matches(query, work, 2, OWN_WORK_SPECIFIC)
    if ABOUT_OWN_WORK.search(query):
        hits = search.best_matches(query, docs, 3, OWN_WORK_SPECIFIC)
        if hits:
            return hits
        firsts: dict[tuple[str, str], tuple[str, str, str, dict[str, Any]]] = {}
        for d in docs:   # nothing specific: the start (summary) of each homework's feedback
            if is_feedback(d):
                firsts.setdefault((d[0], d[1]), d)
        return [search.Hit(*d[:3], 0.0, d[3]) for d in list(firsts.values())[:4]]
    return search.best_matches(query, docs, 2, OWN_WORK_MIN_SCORE)


@functools.lru_cache(maxsize=256)
def _notebook_pieces(stored: str, mtime_ns: int) -> tuple[tuple[str, str, int], ...]:
    """A submitted notebook in pieces of a few consecutive cells: ("cells 4–9", text, 4)."""
    out: list[tuple[str, str, int]] = []
    cells: list[tuple[int, str]] = []

    def flush() -> None:
        first, last = cells[0][0], cells[-1][0]
        out.append((f"cell {first}" if first == last else f"cells {first}–{last}", "\n\n".join(t for _, t in cells), first))
        cells.clear()

    for idx, text in notebook_cell_pieces(load_notebook(stored), output_chars=500):
        text = text if len(text) <= 2500 else text[:2500] + "\n…"
        if cells and sum(len(t) for _, t in cells) + len(text) > OWN_PIECE_CHARS:
            flush()
        cells.append((idx, text))
    if cells:
        flush()
    return tuple(out)


def _feedback_pieces(feedback: str) -> list[str]:
    out, current = [], ""
    for para in (p.strip() for p in re.split(r"\n\s*\n", feedback)):
        if not para:
            continue
        if current and len(current) + len(para) > OWN_PIECE_CHARS:
            out.append(current)
            current = ""
        current = f"{current}\n\n{para}" if current else para
    if current:
        out.append(current)
    return out


def set_exam_questions(aid: int, path: Path) -> int:
    """Split an exam document into questions (replacing any previous ones)."""
    if path.suffix.lower() == ".docx":
        blocks = docx_blocks(path)
    else:
        text = path.read_text(encoding="utf-8", errors="replace")
        blocks = [b.strip() for b in re.split(r"\n\s*\n", text) if b.strip()]
    questions = split_questions(blocks)
    with db.transaction() as conn:
        conn.execute("DELETE FROM exam_questions WHERE assignment_id = ?", (aid,))
        for qno, text in questions:
            conn.execute("INSERT OR REPLACE INTO exam_questions(assignment_id, qno, question) VALUES (?, ?, ?)",
                         (aid, qno, text))
    return len(questions)


# ---------------------------------------------------------------- the model's work

def _texts_by_part(aid: int, role: str, handouts: list[tuple[str, set[str]]]) -> dict[str, str]:
    out: dict[str, str] = {}
    for row in files(aid, role):
        if not row["name"].lower().endswith(".ipynb"):
            continue
        try:
            nb = load_notebook(row["stored"])
        except Exception:
            continue
        part = row["name"] if role == "handout" else classify(nb, row["name"], handouts)
        out[part] = notebook_model_text(nb, limit=40000)
    return out


class Jobs:
    """Background generation of feedback (homework) and answers (exams), one task per assignment."""

    def __init__(self) -> None:
        self.tasks: dict[int, asyncio.Task] = {}

    def running(self, aid: int) -> bool:
        task = self.tasks.get(aid)
        return task is not None and not task.done()

    def start(self, aid: int, redo: bool = False) -> bool:
        if self.running(aid):
            return False
        self.tasks[aid] = asyncio.create_task(self._run(aid, redo))
        return True

    async def _run(self, aid: int, redo: bool) -> None:
        try:
            with db.get_conn() as conn:
                a = conn.execute("SELECT * FROM assignments WHERE id = ?", (aid,)).fetchone()
            if a is None:
                return
            if a["kind"] == "homework":
                await self._feedback(a, redo)
            else:
                await self._answers(a, redo)
        except Exception:
            log.exception("generation for assignment %s failed", aid)

    async def _feedback(self, a: Any, redo: bool) -> None:
        s = settings_mod.load()
        handouts = _handout_signatures(a["id"])
        handout_text = _texts_by_part(a["id"], "handout", handouts)
        solution_text = _texts_by_part(a["id"], "solution", handouts)
        states = ("pending", "error", "done") if redo else ("pending", "error")
        with db.get_conn() as conn:
            # Feedback to write, plus finished feedback whose comments beside the code aren't made yet.
            rows = conn.execute(
                f"SELECT * FROM submissions WHERE assignment_id = ? AND (feedback_state IN ({','.join('?' * len(states))}) "
                "OR (feedback_state = 'done' AND annotations IS NULL AND feedback IS NOT NULL AND feedback != ''))",
                (a["id"], *states)).fetchall()
            grades = {r["student_id"]: r["details"] for r in conn.execute(
                "SELECT student_id, details FROM grades WHERE assignment_id = ?", (a["id"],))}
        sem = asyncio.Semaphore(4)

        async def one(row: Any) -> None:
            async with sem:
                feedback = row["feedback"]
                if row["feedback_state"] in states:
                    self._set(row["id"], "submissions", feedback_state="running")
                    try:
                        prompt = feedback_prompt(a, row["part"], load_notebook(row["stored"]), handout_text, solution_text,
                                                 a["rubric"], grades.get(row["student_id"], ""))
                        messages = [{"role": "system", "content": FEEDBACK_SYSTEM.format(course=s.course_name)},
                                    {"role": "user", "content": prompt}]
                        text, usage = await llm.complete(s.model, messages, max_tokens=6000, reasoning_effort="medium")
                        if not text.strip():
                            raise RuntimeError("the model returned an empty answer")
                        feedback = tidy_markdown(text)
                        self._set(row["id"], "submissions", feedback=feedback, feedback_state="done", feedback_error=None,
                                  feedback_cost_usd=llm.cost_from_usage(usage, None), annotations=None)
                    except Exception as exc:
                        log.warning("feedback for submission %s failed: %s", row["id"], exc)
                        self._set(row["id"], "submissions", feedback_state="error", feedback_error=str(exc)[:300])
                        return
                await self._annotate(row, feedback, s.model)

        await asyncio.gather(*(one(r) for r in rows))

    async def _annotate(self, row: Any, feedback: str, model: str) -> None:
        """Place the feedback's points beside the cells they're about (the "margin comments"). It's a short placing
        job, so the model doesn't reason first: its reasoning could use up the reply and leave nothing. A reply without
        the comments asked for is asked for once more; if it's still without them, the comments are left unmade (not
        saved as "none"), so the next "Write AI feedback" tries again."""
        cost = 0.0
        try:
            nb = load_notebook(row["stored"])
            messages = [{"role": "system", "content": ANNOTATE_SYSTEM},
                        {"role": "user", "content": ANNOTATE_PROMPT.format(
                            notebook=annotation_notebook_text(nb), feedback=feedback)}]
            text = ""
            for _ in range(2):
                text, usage = await llm.complete_without_reasoning(model, messages, max_tokens=3000)
                cost += llm.cost_from_usage(usage, None)
                if comment_list(text) is not None:
                    break
            else:
                raise RuntimeError(f"no comments in the model's reply ({len(text)} characters)")
            notes = parse_annotations(text, commentable_cells(nb))
            if not re.search(r"❌|⚠", feedback):         # nothing in the feedback lost points: only tips, never "needs fixing"
                notes = [{**x, "mark": "💡"} for x in notes]
            with db.get_conn() as conn:
                conn.execute("UPDATE submissions SET annotations = ?, feedback_cost_usd = feedback_cost_usd + ? "
                             "WHERE id = ? AND feedback = ?",           # unless the feedback changed meanwhile
                             (json.dumps(notes, ensure_ascii=False), cost, row["id"], feedback))
        except Exception as exc:
            log.warning("comments for submission %s failed: %s", row["id"], exc)
            if cost:                                   # what the replies cost still counts
                with db.get_conn() as conn:
                    conn.execute("UPDATE submissions SET feedback_cost_usd = feedback_cost_usd + ? WHERE id = ?",
                                 (cost, row["id"]))

    async def _answers(self, a: Any, redo: bool) -> None:
        s = settings_mod.load()
        states = ("pending", "error", "done") if redo else ("pending", "error")
        with db.get_conn() as conn:
            rows = conn.execute(
                f"SELECT * FROM exam_questions WHERE assignment_id = ? AND answer_state IN ({','.join('?' * len(states))})",
                (a["id"], *states)).fetchall()
        sem = asyncio.Semaphore(4)

        async def one(row: Any) -> None:
            async with sem:
                self._set(row["id"], "exam_questions", answer_state="running")
                try:
                    messages = [
                        {"role": "system", "content": EXAM_SYSTEM.format(course=s.course_name)},
                        {"role": "user", "content": EXAM_PROMPT.format(qno=row["qno"], title=a["title"], question=row["question"])},
                    ]
                    text, usage = await llm.complete(s.model, messages, max_tokens=4000, reasoning_effort="medium")
                    if not text.strip():
                        raise RuntimeError("the model returned an empty answer")
                    self._set(row["id"], "exam_questions", answer=tidy_markdown(text), answer_state="done", answer_error=None,
                              answer_cost_usd=llm.cost_from_usage(usage, None))
                except Exception as exc:
                    log.warning("answer for question %s failed: %s", row["id"], exc)
                    self._set(row["id"], "exam_questions", answer_state="error", answer_error=str(exc)[:300])

        await asyncio.gather(*(one(r) for r in rows))

    @staticmethod
    def _set(row_id: int, table: str, **values: Any) -> None:
        cols = ", ".join(f"{k} = ?" for k in values)
        with db.get_conn() as conn:
            conn.execute(f"UPDATE {table} SET {cols} WHERE id = ?", (*values.values(), row_id))


jobs = Jobs()


def reset_interrupted() -> None:
    """Work that was running when the server stopped goes back to the queue."""
    with db.get_conn() as conn:
        conn.execute("UPDATE submissions SET feedback_state = 'pending' WHERE feedback_state = 'running'")
        conn.execute("UPDATE exam_questions SET answer_state = 'pending' WHERE answer_state = 'running'")


def delete_files_of(aid: int) -> None:
    shutil.rmtree(adir(aid), ignore_errors=True)
