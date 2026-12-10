"""SQLite-backed store.

H1: persistence behind the same interface the routes already use, so routes
don't change. Seed mode (JOBBEAT_SEED=1) must keep working: it is how the
frontend develops without a running agent.

Each entity (host, job, run) is stored as a JSON document keyed by id, plus a
few denormalized columns (job_id, started_at on runs) for sorting/filtering.
"""
from __future__ import annotations

import os
import random
import sqlite3
import threading
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path

from .forensics import diagnose
from .models import (
    Diagnosis,
    DiagnosisKind,
    Evidence,
    Fleet,
    FleetSummary,
    HeartbeatIn,
    Host,
    Job,
    JobDetail,
    JobSource,
    JobStatus,
    Run,
    RunReportIn,
    RunStatus,
)

_SCHEMA = """
CREATE TABLE IF NOT EXISTS hosts (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    json TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS runs (
    id TEXT PRIMARY KEY,
    job_id TEXT NOT NULL,
    started_at TEXT NOT NULL,
    json TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_runs_job_started ON runs (job_id, started_at DESC);
"""

_DEFAULT_DB = Path(__file__).resolve().parents[2] / "jobbeat.db"


def _now() -> datetime:
    return datetime.now(UTC)


class Store:
    """SQLite persistence. Thread-safe: routes run in FastAPI's threadpool."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path if path is not None else os.getenv("JOBBEAT_DB", str(_DEFAULT_DB))
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock, self._db:
            self._db.executescript(_SCHEMA)

    # ---- internal helpers ------------------------------------------------
    def _save_host(self, host: Host) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO hosts (id, json) VALUES (?, ?) "
                "ON CONFLICT(id) DO UPDATE SET json = excluded.json",
                (host.id, host.model_dump_json()),
            )

    def _save_job(self, job: Job) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO jobs (id, json) VALUES (?, ?) "
                "ON CONFLICT(id) DO UPDATE SET json = excluded.json",
                (job.id, job.model_dump_json()),
            )

    def _save_run(self, run: Run) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT OR REPLACE INTO runs (id, job_id, started_at, json) VALUES (?, ?, ?, ?)",
                (run.id, run.job_id, run.started_at.isoformat(), run.model_dump_json()),
            )

    def _get_job(self, job_id: str) -> Job | None:
        row = self._db.execute("SELECT json FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return Job.model_validate_json(row["json"]) if row else None

    # ---- reads ----------------------------------------------------------
    def fleet(self) -> Fleet:
        hosts = [
            Host.model_validate_json(r["json"])
            for r in self._db.execute("SELECT json FROM hosts ORDER BY id")
        ]
        jobs = [
            Job.model_validate_json(r["json"])
            for r in self._db.execute("SELECT json FROM jobs ORDER BY id")
        ]
        summary = FleetSummary(
            hosts_total=len(hosts),
            hosts_offline=sum(not h.online for h in hosts),
            jobs_total=len(jobs),
            jobs_ok=sum(j.status == JobStatus.ok for j in jobs),
            jobs_failing=sum(j.status == JobStatus.failing for j in jobs),
            jobs_late=sum(j.status == JobStatus.late for j in jobs),
        )
        return Fleet(summary=summary, hosts=hosts, jobs=jobs)

    def job_detail(self, job_id: str) -> JobDetail | None:
        job = self._get_job(job_id)
        if not job:
            return None
        runs = self._job_runs(job_id, limit=10_000)
        return JobDetail(**job.model_dump(), runs=runs)

    def _job_runs(self, job_id: str, limit: int) -> list[Run]:
        rows = self._db.execute(
            "SELECT json FROM runs WHERE job_id = ? ORDER BY started_at DESC LIMIT ?",
            (job_id, limit),
        )
        return [Run.model_validate_json(r["json"]) for r in rows]

    def job_runs(self, job_id: str, limit: int) -> list[Run] | None:
        if self._get_job(job_id) is None:
            return None
        return self._job_runs(job_id, limit)

    # ---- writes (ingest) -----------------------------------------------
    def heartbeat(self, hb: HeartbeatIn) -> None:
        self._save_host(
            Host(
                id=hb.host_id,
                hostname=hb.hostname,
                agent_version=hb.agent_version,
                last_seen=_now(),
                online=True,
            )
        )

    def report_run(self, r: RunReportIn) -> Run:
        job_id = f"{r.host_id}:{r.job_name}"
        duration = (r.finished_at - r.started_at).total_seconds()
        ok = r.exit_code == 0
        run = Run(
            id=uuid.uuid4().hex[:12], job_id=job_id,
            status=RunStatus.success if ok else RunStatus.failed,
            started_at=r.started_at, finished_at=r.finished_at, duration_s=duration,
            exit_code=r.exit_code, diagnosis=diagnose(r.exit_code, r.log_tail),
            log_tail=r.log_tail,
        )
        self._save_run(run)
        prev = self._get_job(job_id)
        self._save_job(
            Job(
                id=job_id, host_id=r.host_id, name=r.job_name, command=r.command,
                schedule=r.schedule, source=r.source,
                status=JobStatus.ok if ok else JobStatus.failing,
                last_run_at=r.finished_at, last_duration_s=duration,
                baseline_duration_s=prev.baseline_duration_s if prev else duration,
            )
        )
        return run


def seed(store: Store) -> None:
    rnd = random.Random(7)
    now = _now()
    hosts = [
        ("web-01", "web-01.prod", 5, True),
        ("db-01", "db-01.prod", 12, True),
        ("old-box", "old-box.lab", 20 * 60, False),
    ]
    for hid, name, age_s, online in hosts:
        store._save_host(Host(id=hid, hostname=name, agent_version="0.1.0",
                              last_seen=now - timedelta(seconds=age_s), online=online))

    # (host, name, command, schedule, source, status, baseline_s, last_s)
    jobs = [
        ("db-01", "backup-db", "/usr/local/bin/pg-backup.sh", "0 2 * * *", JobSource.cron,
         JobStatus.failing, 120, 125),
        ("web-01", "sync-s3", "aws s3 sync /var/www s3://assets", "*/15 * * * *",
         JobSource.cron, JobStatus.ok, 20, 22),
        ("web-01", "nightly-report", "python3 /opt/report.py", "30 3 * * *", JobSource.systemd,
         JobStatus.late, 300, 310),
        ("db-01", "scraper", "/opt/scrape/run.sh", "0 * * * *", JobSource.cron,
         JobStatus.ok, 120, 2280),  # drift: 2 min baseline, 38 min last run
        ("old-box", "cert-renew", "certbot renew -q", "0 4 * * 1", JobSource.cron,
         JobStatus.ok, 15, 14),
    ]
    for host, name, cmd, sched, src, status, base, last in jobs:
        jid = f"{host}:{name}"
        last_run = now - timedelta(hours=rnd.randint(1, 20))
        store._save_job(
            Job(
                id=jid, host_id=host, name=name, command=cmd, schedule=sched, source=src,
                status=status, last_run_at=last_run, last_duration_s=last,
                baseline_duration_s=base,
                next_expected_at=now + timedelta(hours=rnd.randint(1, 12)),
            )
        )
        for i in range(10):
            started = last_run - timedelta(days=i)
            failed = status == JobStatus.failing and i == 0
            dur = last if i == 0 else base * rnd.uniform(0.9, 1.15)
            diag = None
            if failed:
                diag = Diagnosis(
                    kind=DiagnosisKind.oom,
                    summary="backup failed: killed by OOM at 02:03:41, RSS 4.2 GB",
                    evidence=[Evidence(ts=started, source="journal",
                                       line="Out of memory: Killed process 4121 (pg_dump)")],
                )
            store._save_run(Run(
                id=f"{jid}-{i}", job_id=jid,
                status=RunStatus.failed if failed else RunStatus.success,
                started_at=started, finished_at=started + timedelta(seconds=dur),
                duration_s=dur, exit_code=137 if failed else 0, diagnosis=diag,
                log_tail=["dumping table orders ...", "Killed"] if failed else [],
            ))

