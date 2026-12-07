import os
import sys
import tempfile
from pathlib import Path

# Configure before the app is imported: a throwaway data dir, no real API key, a known staff password.
os.environ["DATA_DIR"] = tempfile.mkdtemp(prefix="aita-test-")
os.environ["OPENROUTER_API_KEY"] = ""
os.environ["ADMIN_PASSWORD"] = "test-staff-pass"
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

STAFF_PASSWORD = "test-staff-pass"


@pytest.fixture
def client(tmp_path, monkeypatch):
    from app import config, llm, main, search, security

    monkeypatch.setattr(config, "DATA_DIR", tmp_path)
    monkeypatch.setattr(config, "MATERIALS_DIR", tmp_path / "materials")
    monkeypatch.setattr(config, "INDEX_DIR", tmp_path / "index")
    monkeypatch.setattr(config, "DB_PATH", tmp_path / "app.db")
    monkeypatch.setattr(config, "OPENROUTER_API_KEY", "")
    monkeypatch.setattr(config, "ADMIN_PASSWORD", STAFF_PASSWORD)
    search.index_manager.__init__()
    main.ACTIVE.clear()
    main.QUIZ_BUSY.clear()
    for limiter in (security.student_login_limiter, security.staff_login_limiter, security.feedback_limiter,
                    security.password_limiter):
        limiter._hits.clear()
    llm._models_cache.update(at=0.0, data=[])
    with TestClient(main.app) as c:
        yield c


def staff_login(c: TestClient) -> None:
    r = c.post("/api/staff/login", json={"password": STAFF_PASSWORD})
    assert r.status_code == 200, r.text
