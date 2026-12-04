"""Login sessions (random cookie tokens stored in SQLite) and a failed-login limiter."""
from __future__ import annotations

import hmac
import secrets
import time
from collections import defaultdict, deque
from datetime import datetime, timedelta, timezone

from fastapi import Request, Response

from . import config, db

STUDENT_COOKIE = "aita_session"
STAFF_COOKIE = "aita_staff"


def _fmt(dt: datetime) -> str:
    return dt.strftime("%Y-%m-%d %H:%M:%S")


def _now() -> datetime:
    return datetime.now(timezone.utc)


def create_session(kind: str, student_id: int | None, lifetime: timedelta) -> str:
    token = secrets.token_urlsafe(32)
    with db.get_conn() as conn:
        conn.execute("DELETE FROM sessions WHERE expires_at < ?", (_fmt(_now()),))
        conn.execute(
            "INSERT INTO sessions(token, kind, student_id, expires_at) VALUES (?, ?, ?, ?)",
            (token, kind, student_id, _fmt(_now() + lifetime)),
        )
    return token


def lookup_session(token: str | None, kind: str):
    if not token:
        return None
    with db.get_conn() as conn:
        return conn.execute(
            "SELECT * FROM sessions WHERE token = ? AND kind = ? AND expires_at > ?",
            (token, kind, _fmt(_now())),
        ).fetchone()


def delete_session(token: str | None) -> None:
    if token:
        with db.get_conn() as conn:
            conn.execute("DELETE FROM sessions WHERE token = ?", (token,))


def set_cookie(response: Response, request: Request, name: str, token: str, max_age: int) -> None:
    response.set_cookie(
        name, token, max_age=max_age, httponly=True, samesite="lax",
        secure=request.url.scheme == "https", path="/",
    )


def clear_cookie(response: Response, name: str) -> None:
    response.delete_cookie(name, path="/")


def check_staff_password(password: str) -> bool:
    if not config.ADMIN_PASSWORD:
        return False
    return hmac.compare_digest(password.encode("utf-8"), config.ADMIN_PASSWORD.encode("utf-8"))


class FailureLimiter:
    """Blocks a key (an IP address) after too many failed attempts within a time window.

    Only failures count, so a whole class logging in from one campus IP is not blocked.
    """

    def __init__(self, max_failures: int, window_seconds: int):
        self.max_failures = max_failures
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def _trim(self, key: str) -> deque[float]:
        q = self._hits[key]
        now = time.monotonic()
        while q and now - q[0] > self.window:
            q.popleft()
        return q

    def blocked(self, key: str) -> bool:
        return len(self._trim(key)) >= self.max_failures

    def record_failure(self, key: str) -> None:
        self._trim(key).append(time.monotonic())


student_login_limiter = FailureLimiter(30, 600)
staff_login_limiter = FailureLimiter(10, 600)


class RateLimiter:
    """At most `limit` events per key within a sliding window."""

    def __init__(self, limit: int, window_seconds: int):
        self.limit = limit
        self.window = window_seconds
        self._hits: dict[str, deque[float]] = defaultdict(deque)

    def allow(self, key: str) -> bool:
        q = self._hits[key]
        now = time.monotonic()
        while q and now - q[0] > self.window:
            q.popleft()
        if len(q) >= self.limit:
            return False
        q.append(now)
        return True


feedback_limiter = RateLimiter(10, 3600)


def client_ip(request: Request) -> str:
    return request.client.host if request.client else "unknown"
