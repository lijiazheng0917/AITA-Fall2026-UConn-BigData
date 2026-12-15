"""SQLite storage: students, sessions, conversations, messages, feedback, settings."""
from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from typing import Iterator

from . import config

SCHEMA = """
CREATE TABLE IF NOT EXISTS students (
    id          INTEGER PRIMARY KEY,
    student_no  TEXT NOT NULL UNIQUE,      -- normalized student ID
    name        TEXT NOT NULL,
    budget_usd  REAL,                      -- NULL means "use the default budget"
    spent_usd   REAL NOT NULL DEFAULT 0,
    disabled    INTEGER NOT NULL DEFAULT 0,
    password_hash    TEXT,                 -- NULL until the student chooses a password at first sign-in
    password_set_at  TEXT,
    preview     INTEGER NOT NULL DEFAULT 0,   -- a course staff test account: sees hidden and unreleased work
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS sessions (
    token       TEXT PRIMARY KEY,
    kind        TEXT NOT NULL CHECK (kind IN ('student', 'staff')),
    student_id  INTEGER REFERENCES students(id) ON DELETE CASCADE,
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    expires_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS conversations (
    id          INTEGER PRIMARY KEY,
    student_id  INTEGER REFERENCES students(id) ON DELETE SET NULL,
    is_staff    INTEGER NOT NULL DEFAULT 0,  -- 1 = a TA/instructor testing the bot
    title       TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_conversations_student ON conversations(student_id, updated_at);

CREATE TABLE IF NOT EXISTS messages (
    id                INTEGER PRIMARY KEY,
    conversation_id   INTEGER NOT NULL REFERENCES conversations(id) ON DELETE CASCADE,
    role              TEXT NOT NULL CHECK (role IN ('user', 'assistant')),
    content           TEXT NOT NULL,
    sources           TEXT,                -- JSON list of cited material snippets
    model             TEXT,
    prompt_tokens     INTEGER,
    completion_tokens INTEGER,
    cost_usd          REAL NOT NULL DEFAULT 0,
    status            TEXT NOT NULL DEFAULT 'ok',   -- ok | truncated | error
    created_at        TEXT NOT NULL DEFAULT (datetime('now')),
    rating            INTEGER,             -- the student's vote on an answer: 1 = thumbs up, -1 = thumbs down
    rating_reason     TEXT,                -- for a thumbs down: incorrect | no_materials | unclear | other
    rating_note       TEXT,
    rated_at          TEXT,
    rating_seen       INTEGER NOT NULL DEFAULT 0    -- course staff have looked at it
);
CREATE INDEX IF NOT EXISTS idx_messages_conversation ON messages(conversation_id, id);

CREATE TABLE IF NOT EXISTS feedback (
    id          INTEGER PRIMARY KEY,
    student_id  INTEGER REFERENCES students(id) ON DELETE SET NULL,
    anonymous   INTEGER NOT NULL DEFAULT 0,
    content     TEXT NOT NULL,
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS settings (
    key    TEXT PRIMARY KEY,
    value  TEXT NOT NULL
);

-- Homework and exams. Students see an assignment only when it's visible. For homework they see their
-- own submission (plus AI feedback once released), or only the original handout if they didn't submit.
-- For exams, everyone sees the questions, and the AI-written answers once released.
CREATE TABLE IF NOT EXISTS assignments (
    id          INTEGER PRIMARY KEY,
    title       TEXT NOT NULL,
    kind        TEXT NOT NULL CHECK (kind IN ('homework', 'exam')),
    visible     INTEGER NOT NULL DEFAULT 0,
    released    INTEGER NOT NULL DEFAULT 0,
    position    INTEGER NOT NULL DEFAULT 0,
    rubric      TEXT NOT NULL DEFAULT '',   -- the staff's grading rubric, for the AI (see grades)
    created_at  TEXT NOT NULL DEFAULT (datetime('now'))
);

CREATE TABLE IF NOT EXISTS assignment_files (
    id             INTEGER PRIMARY KEY,
    assignment_id  INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    role           TEXT NOT NULL CHECK (role IN ('handout', 'solution', 'data')),
    name           TEXT NOT NULL,
    stored         TEXT NOT NULL,           -- path relative to DATA_DIR/assignments
    UNIQUE (assignment_id, role, name)
);

CREATE TABLE IF NOT EXISTS submissions (
    id                 INTEGER PRIMARY KEY,
    assignment_id      INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    student_id         INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    part               TEXT NOT NULL DEFAULT '',     -- the handout this submission answers
    original_name      TEXT NOT NULL DEFAULT '',
    stored             TEXT NOT NULL,
    submitted_at       TEXT,
    feedback           TEXT,
    feedback_state     TEXT NOT NULL DEFAULT 'pending' CHECK (feedback_state IN ('pending', 'running', 'done', 'error')),
    feedback_error     TEXT,
    feedback_cost_usd  REAL NOT NULL DEFAULT 0,
    annotations        TEXT,          -- JSON [{"n", "mark", "text"}]: the feedback's points, placed beside the cells
                                      -- they're about (NULL until made from the current feedback)
    UNIQUE (assignment_id, student_id, part)
);

-- The course staff's own grading of each student (scores and notes, imported from their spreadsheet).
-- It goes to the model with the submission so the AI feedback agrees with the official grades;
-- students never see it.
CREATE TABLE IF NOT EXISTS grades (
    assignment_id  INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    student_id     INTEGER NOT NULL REFERENCES students(id) ON DELETE CASCADE,
    details        TEXT NOT NULL,
    PRIMARY KEY (assignment_id, student_id)
);

-- Notebooks in the Python practice area, saved for their owner (a student, or the course staff when
-- student_id is NULL): their own new notebooks, and their edited copies of course or assignment notebooks
-- ("source" says which, e.g. "course:Week-03/lecture-6.ipynb"; NULL for a notebook they created).
CREATE TABLE IF NOT EXISTS practice_notebooks (
    id          INTEGER PRIMARY KEY,
    student_id  INTEGER REFERENCES students(id) ON DELETE CASCADE,
    title       TEXT NOT NULL,
    source      TEXT,
    cells       TEXT NOT NULL,                -- JSON: [{"type": "code" | "markdown", "source": "..."}]
    data_files  TEXT NOT NULL DEFAULT '[]',   -- JSON: [{"name", "url"}] loaded into Python when it's opened
    created_at  TEXT NOT NULL DEFAULT (datetime('now')),
    updated_at  TEXT NOT NULL DEFAULT (datetime('now'))
);
CREATE INDEX IF NOT EXISTS idx_practice_owner ON practice_notebooks(student_id, updated_at);

CREATE TABLE IF NOT EXISTS exam_questions (
    id               INTEGER PRIMARY KEY,
    assignment_id    INTEGER NOT NULL REFERENCES assignments(id) ON DELETE CASCADE,
    qno              INTEGER NOT NULL,
    question         TEXT NOT NULL,
    answer           TEXT,
    answer_state     TEXT NOT NULL DEFAULT 'pending' CHECK (answer_state IN ('pending', 'running', 'done', 'error')),
    answer_error     TEXT,
    answer_cost_usd  REAL NOT NULL DEFAULT 0,
    UNIQUE (assignment_id, qno)
);

-- "Quiz me": practice quizzes the AI writes from the course materials for one student (or the course staff,
-- testing, when student_id is NULL), answered one question at a time (see quiz.py).
CREATE TABLE IF NOT EXISTS quizzes (
    id           INTEGER PRIMARY KEY,
    student_id   INTEGER REFERENCES students(id) ON DELETE CASCADE,
    is_staff     INTEGER NOT NULL DEFAULT 0,
    kind         TEXT NOT NULL CHECK (kind IN ('concepts', 'code')),
    scope        TEXT NOT NULL,                -- a folder of the course materials ("Week-08"), or "all"
    scope_title  TEXT NOT NULL DEFAULT '',     -- "Week 8", "Final review"
    size         INTEGER NOT NULL,             -- how many questions it's meant to have (5 or 10; a redo: its own)
    redo_of      INTEGER REFERENCES quizzes(id) ON DELETE SET NULL,   -- the quiz whose missed questions this redoes
    state        TEXT NOT NULL DEFAULT 'ready' CHECK (state IN ('checking', 'ready', 'done')),
    model        TEXT,
    cost_usd     REAL NOT NULL DEFAULT 0,      -- writing the questions and grading short answers
    created_at   TEXT NOT NULL DEFAULT (datetime('now')),
    finished_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_quizzes_owner ON quizzes(student_id, is_staff, id);

CREATE TABLE IF NOT EXISTS quiz_questions (
    id           INTEGER PRIMARY KEY,
    quiz_id      INTEGER NOT NULL REFERENCES quizzes(id) ON DELETE CASCADE,
    position     INTEGER NOT NULL,             -- order in the quiz
    type         TEXT NOT NULL CHECK (type IN ('choice', 'short', 'output', 'write')),
    data         TEXT NOT NULL,                -- JSON: the question as written, with its answer
    sources      TEXT NOT NULL DEFAULT '[]',   -- JSON: the course material excerpts it's about
    dropped      INTEGER NOT NULL DEFAULT 0,   -- 1: not used (its code didn't run as written, or a spare)
    answer       TEXT,                         -- the student's: an option's number, a short answer, a prediction, code
    verdict      TEXT CHECK (verdict IN ('correct', 'partial', 'incorrect')),
    feedback     TEXT,                         -- the AI's comment on a short answer
    run_output   TEXT,                         -- code questions: what the code really printed (run in the browser)
    answered_at  TEXT,
    cost_usd     REAL NOT NULL DEFAULT 0,      -- grading a short answer
    rating       INTEGER,                      -- the student's vote on the question: 1 = thumbs up, -1 = thumbs down
    rating_note  TEXT,
    rated_at     TEXT,
    rating_seen  INTEGER NOT NULL DEFAULT 0,   -- course staff have looked at it
    UNIQUE (quiz_id, position)
);

CREATE TABLE IF NOT EXISTS quiz_chats (
    question_id INTEGER PRIMARY KEY REFERENCES quiz_questions(id) ON DELETE CASCADE,
    conversation_id INTEGER NOT NULL UNIQUE REFERENCES conversations(id) ON DELETE CASCADE
);
"""


def connect() -> sqlite3.Connection:
    # isolation_level=None: autocommit; multi-statement writes use transaction().
    conn = sqlite3.connect(config.DB_PATH, timeout=30, isolation_level=None)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA busy_timeout = 30000")
    return conn


@contextmanager
def get_conn() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        yield conn
    finally:
        conn.close()


@contextmanager
def transaction() -> Iterator[sqlite3.Connection]:
    conn = connect()
    try:
        conn.execute("BEGIN IMMEDIATE")
        try:
            yield conn
        except BaseException:
            conn.execute("ROLLBACK")
            raise
        conn.execute("COMMIT")
    finally:
        conn.close()


def init_db() -> None:
    config.ensure_dirs()
    with get_conn() as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.executescript(SCHEMA)
        _migrate(conn)


def _migrate(conn: sqlite3.Connection) -> None:
    """Columns added after a table was first created (CREATE TABLE IF NOT EXISTS won't add them)."""
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(assignments)")}
    if "rubric" not in columns:
        conn.execute("ALTER TABLE assignments ADD COLUMN rubric TEXT NOT NULL DEFAULT ''")
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(students)")}
    if "password_hash" not in columns:
        conn.execute("ALTER TABLE students ADD COLUMN password_hash TEXT")
        conn.execute("ALTER TABLE students ADD COLUMN password_set_at TEXT")
        # Sign-in now needs a password: end the sessions started without one.
        conn.execute("DELETE FROM sessions WHERE kind = 'student'")
    if "preview" not in columns:
        conn.execute("ALTER TABLE students ADD COLUMN preview INTEGER NOT NULL DEFAULT 0")
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(submissions)")}
    if "annotations" not in columns:
        conn.execute("ALTER TABLE submissions ADD COLUMN annotations TEXT")
    columns = {r["name"] for r in conn.execute("PRAGMA table_info(messages)")}
    if "rating" not in columns:
        conn.execute("ALTER TABLE messages ADD COLUMN rating INTEGER")
        conn.execute("ALTER TABLE messages ADD COLUMN rating_reason TEXT")
        conn.execute("ALTER TABLE messages ADD COLUMN rating_note TEXT")
        conn.execute("ALTER TABLE messages ADD COLUMN rated_at TEXT")
        conn.execute("ALTER TABLE messages ADD COLUMN rating_seen INTEGER NOT NULL DEFAULT 0")
