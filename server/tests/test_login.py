"""Task 1: dashboard login — locked/open modes, wrong password, rate limiting."""
import logging

import pytest
from fastapi.testclient import TestClient

from app.auth import login_limiter, make_session, verify_session
from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _open_mode(monkeypatch):
    """Default: server runs open. Individual tests set the password."""
    monkeypatch.delenv("JOBBEAT_ADMIN_PASSWORD", raising=False)


def _lock(monkeypatch, pw="s3cret"):
    monkeypatch.setenv("JOBBEAT_ADMIN_PASSWORD", pw)


def test_open_mode_allows_reads(monkeypatch, caplog):
    resp = client.get("/api/v1/fleet")
    assert resp.status_code == 200
    assert client.get("/healthz").json()["auth"] == "open"
    # loud startup warning for unauthenticated mode
    with TestClient(app) as c, caplog.at_level(logging.WARNING, logger="jobbeat"):
        c.get("/healthz")
    assert any("UNAUTHENTICATED" in r.message for r in caplog.records)


def test_locked_mode_blocks_reads_without_session(monkeypatch):
    _lock(monkeypatch)
    assert client.get("/api/v1/fleet").status_code == 401
    assert client.get("/api/v1/jobs/db-01:backup-db").status_code == 401
    assert client.get("/api/v1/jobs/db-01:backup-db/runs").status_code == 401
    # healthz, metrics and the SPA stay open; ingest auth is separate
    health = client.get("/healthz").json()
    assert health["status"] == "ok" and health["auth"] == "locked"
    assert client.get("/metrics").status_code == 200
    from app.main import _dist
    assert client.get("/").status_code == (200 if _dist.is_dir() else 404)
    hb = {"host_id": "login-host", "hostname": "l", "agent_version": "0",
          "sent_at": "2026-12-12T00:00:00+00:00"}
    assert client.post("/ingest/v1/heartbeat", json=hb).status_code == 204


def test_login_success_sets_cookie_and_unlocks(monkeypatch):
    _lock(monkeypatch)
    resp = client.post("/api/v1/login", json={"password": "s3cret"})
    assert resp.status_code == 204
    set_cookie = resp.headers["set-cookie"]
    assert "httponly" in set_cookie.lower()
    assert "samesite=lax" in set_cookie.lower()
    assert "jobbeat_session=" in set_cookie
    # the TestClient carries the cookie jar from now on
    assert client.get("/api/v1/fleet").status_code == 200
    assert client.post("/api/v1/logout").status_code == 204
    assert client.get("/api/v1/fleet").status_code == 401


def test_login_wrong_password(monkeypatch):
    _lock(monkeypatch)
    resp = client.post("/api/v1/login", json={"password": "nope"})
    assert resp.status_code == 401
    assert "jobbeat_session" not in resp.cookies
    assert client.get("/api/v1/fleet").status_code == 401


def test_login_when_open_returns_400(monkeypatch):
    resp = client.post("/api/v1/login", json={"password": "anything"})
    assert resp.status_code == 400


def test_tampered_session_rejected(monkeypatch):
    _lock(monkeypatch)
    token = make_session("s3cret")
    assert verify_session(token, "s3cret")
    bad = token[:-4] + "beef" if not token.endswith("beef") else token[:-4] + "feed"
    assert not verify_session(bad, "s3cret")
    assert not verify_session("9999999999.deadbeef", "s3cret")
    assert client.get(
        "/api/v1/fleet", cookies={"jobbeat_session": bad}).status_code == 401


def test_expired_session_rejected(monkeypatch):
    from datetime import UTC, datetime, timedelta
    _lock(monkeypatch)
    past = datetime.now(UTC) - timedelta(hours=13)
    expired = make_session("s3cret", now=past)
    assert not verify_session(expired, "s3cret")
    assert client.get(
        "/api/v1/fleet", cookies={"jobbeat_session": expired}).status_code == 401


def test_bearer_session_header_accepted(monkeypatch):
    """Scripts can send the signed token as a Bearer header."""
    _lock(monkeypatch)
    token = make_session("s3cret")
    assert client.get("/api/v1/fleet",
                     headers={"Authorization": f"Bearer {token}"}).status_code == 200


def test_rate_limit_after_failures(monkeypatch):
    _lock(monkeypatch)
    hdr = {"x-forwarded-for": "10.9.9.9"}
    for _ in range(5):
        assert client.post("/api/v1/login", json={"password": "bad"},
                           headers=hdr).status_code == 401
    # 6th attempt is rejected even with the RIGHT password
    resp = client.post("/api/v1/login", json={"password": "s3cret"}, headers=hdr)
    assert resp.status_code == 429
    assert client.get("/api/v1/fleet", headers=hdr).status_code == 401
    # a different IP is unaffected
    ok = client.post("/api/v1/login", json={"password": "s3cret"},
                     headers={"x-forwarded-for": "10.1.1.1"})
    assert ok.status_code == 204
    # success clears the failing IP's history via a fresh window
    login_limiter.clear("10.9.9.9")
    assert client.post("/api/v1/login", json={"password": "s3cret"},
                       headers=hdr).status_code == 204
