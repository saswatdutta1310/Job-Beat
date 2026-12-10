import os
from datetime import UTC, datetime, timedelta

os.environ["JOBBEAT_SEED"] = "1"

from fastapi.testclient import TestClient

from app.main import app

client = TestClient(app)


def test_healthz():
    assert client.get("/healthz").json() == {"status": "ok"}


def test_fleet_seeded():
    body = client.get("/api/v1/fleet").json()
    assert body["summary"]["jobs_failing"] == 1
    assert body["summary"]["hosts_offline"] == 1


def test_job_detail_has_diagnosis():
    body = client.get("/api/v1/jobs/db-01:backup-db").json()
    assert body["runs"][0]["diagnosis"]["kind"] == "oom"


def test_job_404():
    assert client.get("/api/v1/jobs/nope").status_code == 404


def test_ingest_failed_run_gets_diagnosis():
    start = datetime.now(UTC)
    r = client.post("/ingest/v1/runs", json={
        "host_id": "h1", "job_name": "x", "command": "x", "schedule": "* * * * *",
        "source": "cron", "started_at": start.isoformat(),
        "finished_at": (start + timedelta(seconds=3)).isoformat(),
        "exit_code": 137, "log_tail": [],
        "host_events": [{
            "ts": (start + timedelta(seconds=2)).isoformat(), "source": "journal",
            "line": "Out of memory: Killed process 4121 (pg_dump) "
                    "anon-rss:4194304kB",
        }],
    })
    assert r.status_code == 201
    assert r.json()["diagnosis"]["kind"] == "oom"
    assert r.json()["diagnosis"]["summary"].startswith("x failed: killed by OOM")
