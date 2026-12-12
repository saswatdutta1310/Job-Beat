"""H8 audit: ingest auth hardening (constant-time compare, startup warning)."""
import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials
from fastapi.testclient import TestClient

from app.main import _require_token, app

client = TestClient(app)


def test_require_token_rejects_wrong_token(monkeypatch):
    monkeypatch.setenv("JOBBEAT_TOKEN", "tok")
    with pytest.raises(HTTPException) as exc:
        _require_token(
            HTTPAuthorizationCredentials(scheme="Bearer", credentials="nope")
        )
    assert exc.value.status_code == 401


def test_require_token_rejects_missing_creds(monkeypatch):
    monkeypatch.setenv("JOBBEAT_TOKEN", "tok")
    with pytest.raises(HTTPException) as exc:
        _require_token(None)
    assert exc.value.status_code == 401


def test_require_token_accepts_matching(monkeypatch):
    monkeypatch.setenv("JOBBEAT_TOKEN", "tok")
    _require_token(HTTPAuthorizationCredentials(scheme="Bearer", credentials="tok"))


def test_unset_token_warns_at_startup(monkeypatch, caplog):
    """No JOBBEAT_TOKEN -> a loud warning at server startup."""
    import logging

    monkeypatch.delenv("JOBBEAT_TOKEN", raising=False)
    with TestClient(app) as c, caplog.at_level(logging.WARNING, logger="jobbeat"):
        assert c.get("/healthz").status_code == 200
    assert any("JOBBEAT_TOKEN" in r.message for r in caplog.records)
