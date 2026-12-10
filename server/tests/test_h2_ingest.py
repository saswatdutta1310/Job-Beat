"""H2: run dedupe, clock-skew normalization, dev bearer token."""
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def _run_payload(**over) -> dict:
    start = datetime.now(UTC)
    body = {
        "host_id": "h2host", "job_name": "dedupe", "command": "x", "schedule": "* * * * *",
        "source": "cron", "started_at": start.isoformat(),
        "finished_at": (start + timedelta(seconds=5)).isoformat(),
        "exit_code": 0, "log_tail": [],
    }
    body.update(over)
    return body


def test_duplicate_run_id_returns_existing() -> None:
    payload = _run_payload(job_name="dedupe-explicit", run_id="agent-run-42")
    first = client.post("/ingest/v1/runs", json=payload)
    second = client.post("/ingest/v1/runs", json=payload)
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"] == "agent-run-42"
    runs = client.get("/api/v1/jobs/h2host:dedupe-explicit/runs").json()
    assert len(runs) == 1


def test_derived_run_id_dedupes_when_omitted():
    payload = _run_payload(job_name="dedupe-derived")  # no run_id
    first = client.post("/ingest/v1/runs", json=payload)
    second = client.post("/ingest/v1/runs", json=payload)  # agent retry: identical body
    assert first.status_code == 201
    assert second.status_code == 200
    assert second.json()["id"] == first.json()["id"]
    assert len(client.get("/api/v1/jobs/h2host:dedupe-derived/runs").json()) == 1


def test_different_start_times_are_distinct_runs():
    a = client.post("/ingest/v1/runs", json=_run_payload(
        job_name="dedupe-two",
        started_at=datetime.now(UTC).isoformat(),
        finished_at=(datetime.now(UTC) + timedelta(seconds=1)).isoformat(),
    ))
    b = client.post("/ingest/v1/runs", json=_run_payload(
        job_name="dedupe-two",
        started_at=(datetime.now(UTC) + timedelta(minutes=10)).isoformat(),
        finished_at=(datetime.now(UTC) + timedelta(minutes=10, seconds=1)).isoformat(),
    ))
    assert a.json()["id"] != b.json()["id"]
    assert len(client.get("/api/v1/jobs/h2host:dedupe-two/runs").json()) == 2


def _heartbeat(host_id: str, sent_at: datetime) -> None:
    r = client.post("/ingest/v1/heartbeat", json={
        "host_id": host_id, "hostname": host_id, "agent_version": "0.1",
        "sent_at": sent_at.isoformat(),
    })
    assert r.status_code == 204


def test_clock_skew_recorded_and_timestamps_normalized():
    skew_s = 600.0  # agent clock 10 minutes behind the server
    sent_at = datetime.now(UTC) - timedelta(seconds=skew_s)
    _heartbeat("skew-host", sent_at)

    fleet = client.get("/api/v1/fleet").json()
    host = next(h for h in fleet["hosts"] if h["id"] == "skew-host")
    assert host["clock_skew_s"] is not None
    assert abs(host["clock_skew_s"] - skew_s) < 5  # flagged: |skew| > 300

    # Agent reports raw local timestamps; server must correct them by the offset.
    raw_start = datetime.now(UTC)
    body = _run_payload(
        host_id="skew-host", job_name="skewed", run_id="skew-run-1",
        started_at=raw_start.isoformat(),
        finished_at=(raw_start + timedelta(seconds=5)).isoformat(),
    )
    run = client.post("/ingest/v1/runs", json=body).json()
    got = datetime.fromisoformat(run["started_at"])
    assert abs((got - raw_start).total_seconds() - skew_s) < 5
    # Duration is skew-invariant.
    assert run["duration_s"] == 5.0


def test_no_heartbeat_means_zero_offset():
    raw_start = datetime.now(UTC)
    run = client.post("/ingest/v1/runs", json=_run_payload(
        job_name="noskew", host_id="never-heartbeat",
        started_at=raw_start.isoformat(),
        finished_at=(raw_start + timedelta(seconds=2)).isoformat(),
    )).json()
    assert datetime.fromisoformat(run["started_at"]) == raw_start


def _run(**over):
    return client.post("/ingest/v1/runs", json=_run_payload(**over))


def test_bearer_token_gate(monkeypatch):
    monkeypatch.setenv("JOBBEAT_TOKEN", "sekrit")

    assert _run(job_name="auth1").status_code == 401
    assert client.post(
        "/ingest/v1/runs", json=_run_payload(job_name="auth1"),
        headers={"Authorization": "Bearer wrong"},
    ).status_code == 401
    assert client.post(
        "/ingest/v1/heartbeat",
        json={"host_id": "a", "hostname": "a", "agent_version": "0.1",
              "sent_at": datetime.now(UTC).isoformat()},
    ).status_code == 401

    ok_run = client.post("/ingest/v1/runs", json=_run_payload(job_name="auth2"),
                         headers={"Authorization": "Bearer sekrit"})
    assert ok_run.status_code == 201
    assert client.post(
        "/ingest/v1/heartbeat",
        json={"host_id": "a", "hostname": "a", "agent_version": "0.1",
              "sent_at": datetime.now(UTC).isoformat()},
        headers={"Authorization": "Bearer sekrit"},
    ).status_code == 204

    # Dashboard endpoints stay open.
    assert client.get("/api/v1/fleet").status_code == 200


def test_no_token_means_open_ingest(monkeypatch):
    monkeypatch.delenv("JOBBEAT_TOKEN", raising=False)
    assert _run(job_name="open1").status_code == 201
