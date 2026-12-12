"""H7: /metrics in Prometheus text format."""
import re

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)

LINE_RE = re.compile(r"^([a-z_]+)(?:\{([^}]*)\})?\s+([0-9.]+)$")


def _parse(text: str) -> dict[str, float]:
    out = {}
    for line in text.strip().splitlines():
        m = LINE_RE.match(line)
        assert m, f"unparseable line: {line!r}"
        out[m.group(1) + "{" + (m.group(2) or "") + "}"] = float(m.group(3))
    return out


def test_metrics_content_type_and_parse():
    resp = client.get("/metrics")
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("text/plain")
    samples = _parse(resp.text)
    assert "jobbeat_hosts_offline{}" in samples


def test_metrics_seed_values():
    samples = _parse(client.get("/metrics").text)
    fleet = client.get("/api/v1/fleet").json()["summary"]
    assert samples['jobbeat_jobs{status="failing"}'] == fleet["jobs_failing"]
    assert samples["jobbeat_hosts_offline{}"] == fleet["hosts_offline"]
    assert samples['jobbeat_jobs{status="ok"}'] == fleet["jobs_ok"]


def test_metrics_all_statuses_present():
    text = client.get("/metrics").text
    for status in ("ok", "failing", "late", "unknown"):
        assert f'jobbeat_jobs{{status="{status}"}}' in text
    for status in ("success", "failed", "running", "missed"):
        assert f'jobbeat_runs_total{{status="{status}"}}' in text


def test_metrics_tracks_reported_runs():
    # unique per-module ids so shared app state can't collide with other modules
    hb = {
        "host_id": "metrics-h7-host",
        "hostname": "h7",
        "agent_version": "0.0.0",
        "sent_at": "2026-12-12T00:00:00+00:00",
        "jobs": [{
            "job_id": "metrics-h7-host:tick",
            "name": "tick",
            "command": "true",
            "schedule": "* * * * *",
            "source": "cron",
        }],
    }
    assert client.post("/ingest/v1/heartbeat", json=hb).status_code == 204
    run = {
        "host_id": "metrics-h7-host",
        "job_name": "tick",
        "command": "true",
        "schedule": "* * * * *",
        "source": "cron",
        "started_at": "2026-12-12T00:00:01+00:00",
        "finished_at": "2026-12-12T00:00:02+00:00",
        "exit_code": 0,
        "run_id": "h7-run-1",
    }
    assert client.post("/ingest/v1/runs", json=run).status_code == 201
    samples = _parse(client.get("/metrics").text)
    assert samples['jobbeat_runs_total{status="success"}'] >= 1
    ts = samples['jobbeat_last_run_timestamp{job="tick"}']
    assert ts > 1_700_000_000  # a real epoch seconds value
