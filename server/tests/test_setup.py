"""Task 3: /api/v1/setup — the Add-a-host page's config source."""
import pytest
from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


@pytest.fixture(autouse=True)
def _defaults(monkeypatch):
    monkeypatch.delenv("JOBBEAT_ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("JOBBEAT_TOKEN", raising=False)


def test_setup_open_mode_hides_token(monkeypatch):
    monkeypatch.setenv("JOBBEAT_TOKEN", "ingest-secret")
    body = client.get("/api/v1/setup").json()
    assert body["token_configured"] is True
    assert body["token"] is None  # open dashboard: never reveal the token
    assert body["retention_days"] == 30.0
    assert body["max_runs_per_job"] == 500


def test_setup_locked_mode_reveals_token_to_admin(monkeypatch):
    monkeypatch.setenv("JOBBEAT_ADMIN_PASSWORD", "adminpw")
    monkeypatch.setenv("JOBBEAT_TOKEN", "ingest-secret")
    # not logged in
    assert client.get("/api/v1/setup").status_code == 401
    # logged in -> token visible so the copyable commands are complete
    client.post("/api/v1/login", json={"password": "adminpw"})
    body = client.get("/api/v1/setup").json()
    assert body["token"] == "ingest-secret"
    client.post("/api/v1/logout")


def test_setup_no_token_configured(monkeypatch):
    monkeypatch.setenv("JOBBEAT_ADMIN_PASSWORD", "adminpw")
    client.post("/api/v1/login", json={"password": "adminpw"})
    body = client.get("/api/v1/setup").json()
    assert body["token_configured"] is False
    assert body["token"] is None
    client.post("/api/v1/logout")


def test_healthz_now_is_a_real_timestamp():
    from datetime import datetime
    now = client.get("/healthz").json()["now"]
    parsed = datetime.fromisoformat(now)
    assert parsed.tzinfo is not None  # agent's doctor needs an absolute time
