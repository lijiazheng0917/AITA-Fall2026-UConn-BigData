"""Runtime configuration from environment variables, plus an optional .env file."""
from __future__ import annotations

import os
from pathlib import Path

BASE_DIR = Path(__file__).resolve().parent.parent


def _load_dotenv(path: Path) -> None:
    """Read KEY=VALUE lines from .env. Variables already set in the environment win."""
    if not path.is_file():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key = key.strip()
        if key.startswith("export "):
            key = key[len("export "):].strip()
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        os.environ.setdefault(key, value)


_load_dotenv(BASE_DIR / ".env")

DATA_DIR = Path(os.environ.get("DATA_DIR") or (BASE_DIR / "data")).resolve()
MATERIALS_DIR = DATA_DIR / "materials"
INDEX_DIR = DATA_DIR / "index"
SLIDES_DIR = DATA_DIR / "slides"
ASSIGNMENTS_DIR = DATA_DIR / "assignments"
DB_PATH = DATA_DIR / "app.db"
STATIC_DIR = BASE_DIR / "static"

OPENROUTER_API_KEY = os.environ.get("OPENROUTER_API_KEY", "").strip()
OPENROUTER_BASE_URL = os.environ.get("OPENROUTER_BASE_URL", "https://openrouter.ai/api/v1").rstrip("/")
ADMIN_PASSWORD = os.environ.get("ADMIN_PASSWORD", "")

STUDENT_SESSION_DAYS = 30
ADMIN_SESSION_HOURS = 12
MAX_QUESTION_CHARS = 6000
HISTORY_MESSAGES = 6            # earlier messages in the conversation sent along as context
HISTORY_MESSAGE_CHARS = 2500    # each earlier message is cut to this length
RETRIEVAL_TOP_K = 10
MAX_UPLOAD_BYTES = 100 * 1024 * 1024
MAX_ZIP_TOTAL_BYTES = 500 * 1024 * 1024
ALLOWED_MATERIAL_SUFFIXES = {".pdf", ".ipynb", ".md", ".txt"}


def ensure_dirs() -> None:
    for d in (DATA_DIR, MATERIALS_DIR, INDEX_DIR, SLIDES_DIR, ASSIGNMENTS_DIR):
        d.mkdir(parents=True, exist_ok=True)
