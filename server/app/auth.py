"""Dashboard session auth (v1: single shared admin password).

When JOBBEAT_ADMIN_PASSWORD is set, every /api/v1 read requires a session
cookie issued by POST /api/v1/login. The cookie carries a signed expiry
(HMAC-SHA256, key derived from the password) so sessions need no server-side
state and die on restart if the password changes. Login attempts are
rate-limited per client IP.
"""
from __future__ import annotations

import hashlib
import hmac
import os
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime, timedelta

COOKIE_NAME = "jobbeat_session"
SESSION_TTL_S = 12 * 3600
# After this many failed logins inside the window, further attempts (even
# with the right password) are rejected until the window slides past them.
LOGIN_MAX_FAILURES = 5
LOGIN_WINDOW_S = 60.0


def admin_password() -> str | None:
    """Configured admin password, read per-request (tests toggle it)."""
    pw = os.getenv("JOBBEAT_ADMIN_PASSWORD")
    return pw if pw else None


def _secret(password: str) -> bytes:
    """Session-signing key derived from the admin password (stable, no extra env)."""
    return hashlib.sha256(f"jobbeat-session-v1:{password}".encode()).digest()


def make_session(password: str, now: datetime | None = None) -> str:
    """Signed '<epoch>.<hmac>' token for a session that expires in SESSION_TTL_S."""
    now = now or datetime.now(UTC)
    exp = int((now + timedelta(seconds=SESSION_TTL_S)).timestamp())
    payload = str(exp).encode()
    sig = hmac.new(_secret(password), payload, hashlib.sha256).hexdigest()
    return f"{exp}.{sig}"


def verify_session(token: str, password: str, now: datetime | None = None) -> bool:
    """True iff the token's signature matches and it has not expired."""
    exp_str, _, sig = token.partition(".")
    if not exp_str.isdigit() or not sig:
        return False
    expected = hmac.new(_secret(password), exp_str.encode(), hashlib.sha256).hexdigest()
    if not hmac.compare_digest(sig, expected):
        return False
    now = now or datetime.now(UTC)
    return int(exp_str) > int(now.timestamp())


class LoginRateLimiter:
    """Failed-login tracker per client IP. Thread-safe, in memory."""

    def __init__(self, max_failures: int = LOGIN_MAX_FAILURES,
                 window_s: float = LOGIN_WINDOW_S) -> None:
        self._max = max_failures
        self._window = window_s
        self._failures: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def client_key(self, forwarded_for: str | None, client_host: str | None) -> str:
        # X-Forwarded-For wins when behind a proxy; tests use it to vary IPs.
        return (forwarded_for or client_host or "?").split(",")[0].strip()

    def is_limited(self, key: str, now: float | None = None) -> bool:
        now = time.time() if now is None else now
        with self._lock:
            self._prune(key, now)
            return len(self._failures[key]) >= self._max

    def register_failure(self, key: str, now: float | None = None) -> None:
        now = time.time() if now is None else now
        with self._lock:
            self._prune(key, now)
            self._failures[key].append(now)

    def clear(self, key: str) -> None:
        with self._lock:
            self._failures.pop(key, None)

    def _prune(self, key: str, now: float) -> None:
        q = self._failures[key]
        while q and now - q[0] > self._window:
            q.popleft()
        if not q:
            self._failures.pop(key, None)


login_limiter = LoginRateLimiter()
