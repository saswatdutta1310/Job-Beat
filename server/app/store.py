"""SQLite-backed store.

H1: persistence behind the same interface the routes already use, so routes
don't change. Seed mode (JOBBEAT_SEED=1) must keep working: it is how the
frontend develops without a running agent (main.py points it at an in-memory
DB so a seed run can never pollute a real database).

Schema lives in _MIGRATIONS, applied in order and recorded in schema_version
so later parts can evolve the layout. WAL keeps readers off the writer's tail.
"""
from __future__ import annotations

import hashlib
import json
import os
import random
import sqlite3
import threading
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

SCHEMA_VERSION = 2

_MIGRATIONS: list[str] = [
    # v1
    """
    CREATE TABLE hosts (
        id TEXT PRIMARY KEY,
        hostname TEXT NOT NULL,
        agent_version TEXT NOT NULL,
        last_seen TEXT NOT NULL,
        online INTEGER NOT NULL
    );
    CREATE TABLE jobs (
        id TEXT PRIMARY KEY,
        host_id TEXT NOT NULL,
        name TEXT NOT NULL,
        command TEXT NOT NULL,
        schedule TEXT NOT NULL,
        source TEXT NOT NULL,
        status TEXT NOT NULL,
        last_run_at TEXT,
        next_expected_at TEXT,
        last_duration_s REAL,
        baseline_duration_s REAL
    );
    CREATE TABLE runs (
        id TEXT PRIMARY KEY,
        job_id TEXT NOT NULL,
        status TEXT NOT NULL,
        started_at TEXT NOT NULL,
        finished_at TEXT,
        duration_s REAL,
        exit_code INTEGER,
        diagnosis TEXT,
        log_tail TEXT
    );
    CREATE INDEX ix_runs_job_started ON runs (job_id, started_at DESC);
    """,
    # v2: clock-skew tracking on hosts (H2). runs.id is the run_id dedupe key.
    """
    ALTER TABLE hosts ADD COLUMN clock_skew_s REAL;
    """,
]

_DEFAULT_DB = Path("data") / "jobbeat.db"


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


class Store:
    """SQLite persistence. Thread-safe: routes run in FastAPI's threadpool."""

    def __init__(self, path: str | None = None) -> None:
        self.path = path if path is not None else os.getenv("JOBBEAT_DB", str(_DEFAULT_DB))
        if self.path != ":memory:":
            Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._db = sqlite3.connect(self.path, check_same_thread=False)
        self._db.row_factory = sqlite3.Row
        with self._lock:
            self._db.execute("PRAGMA journal_mode=WAL")
            self._db.execute("PRAGMA foreign_keys=ON")
            self._migrate()

    def _migrate(self) -> None:
        self._db.execute("CREATE TABLE IF NOT EXISTS schema_version (version INTEGER NOT NULL)")
        row = self._db.execute("SELECT MAX(version) FROM schema_version").fetchone()
        current = (row[0] if row else 0) or 0  # MAX is NULL on a fresh table
        for version in range(current, SCHEMA_VERSION):
            with self._db:
                self._db.executescript(_MIGRATIONS[version])
                # single row: replace any earlier version marker
                self._db.execute("DELETE FROM schema_version")
                self._db.execute(
                    "INSERT INTO schema_version (version) VALUES (?)", (version + 1,)
                )

    # ---- internal helpers ------------------------------------------------
    def _save_host(self, host: Host) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO hosts (id, hostname, agent_version, last_seen, online, "
                "clock_skew_s) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET hostname=excluded.hostname, "
                "agent_version=excluded.agent_version, last_seen=excluded.last_seen, "
                "online=excluded.online, clock_skew_s=excluded.clock_skew_s",
                (host.id, host.hostname, host.agent_version,
                 host.last_seen.isoformat(), int(host.online), host.clock_skew_s),
            )

    def _save_job(self, job: Job) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO jobs (id, host_id, name, command, schedule, source, status, "
                "last_run_at, next_expected_at, last_duration_s, baseline_duration_s) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET host_id=excluded.host_id, "
                "name=excluded.name, command=excluded.command, schedule=excluded.schedule, "
                "source=excluded.source, status=excluded.status, "
                "last_run_at=excluded.last_run_at, next_expected_at=excluded.next_expected_at, "
                "last_duration_s=excluded.last_duration_s, "
                "baseline_duration_s=excluded.baseline_duration_s",
                (job.id, job.host_id, job.name, job.command, job.schedule, job.source.value,
                 job.status.value, _iso(job.last_run_at), _iso(job.next_expected_at),
                 job.last_duration_s, job.baseline_duration_s),
            )

    def _save_run(self, run: Run) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO runs (id, job_id, status, started_at, finished_at, duration_s, "
                "exit_code, diagnosis, log_tail) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET job_id=excluded.job_id, "
                "status=excluded.status, started_at=excluded.started_at, "
                "finished_at=excluded.finished_at, duration_s=excluded.duration_s, "
                "exit_code=excluded.exit_code, diagnosis=excluded.diagnosis, "
                "log_tail=excluded.log_tail",
                (run.id, run.job_id, run.status.value, run.started_at.isoformat(),
                 _iso(run.finished_at), run.duration_s, run.exit_code,
                 run.diagnosis.model_dump_json() if run.diagnosis else None,
                 json.dumps(run.log_tail) if run.log_tail else None),
            )

    def _get_job(self, job_id: str) -> Job | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return _row_to_job(row) if row else None

    def _get_run(self, run_id: str) -> Run | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM runs WHERE id = ?", (run_id,)).fetchone()
        return _row_to_run(row) if row else None

    def _host_skew_s(self, host_id: str) -> float:
        """Clock offset (server - agent) from the host's last heartbeat."""
        with self._lock:
            row = self._db.execute(
                "SELECT clock_skew_s FROM hosts WHERE id = ?", (host_id,)
            ).fetchone()
        return row["clock_skew_s"] if row and row["clock_skew_s"] is not None else 0.0

    # ---- reads ----------------------------------------------------------
    def fleet(self) -> Fleet:
        with self._lock:
            host_rows = self._db.execute("SELECT * FROM hosts ORDER BY id").fetchall()
            job_rows = self._db.execute("SELECT * FROM jobs ORDER BY id").fetchall()
        hosts = [_row_to_host(r) for r in host_rows]
        jobs = [_row_to_job(r) for r in job_rows]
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
        with self._lock:
            rows = self._db.execute(
                "SELECT * FROM runs WHERE job_id = ? ORDER BY started_at DESC LIMIT ?",
                (job_id, limit),
            ).fetchall()
        return [_row_to_run(r) for r in rows]

    def job_runs(self, job_id: str, limit: int) -> list[Run] | None:
        if self._get_job(job_id) is None:
            return None
        return self._job_runs(job_id, limit)

    # ---- writes (ingest) -----------------------------------------------
    def heartbeat(self, hb: HeartbeatIn) -> None:
        # offset > 0 means the agent clock is behind the server.
        offset = (_now() - hb.sent_at).total_seconds()
        self._save_host(
            Host(
                id=hb.host_id, hostname=hb.hostname, agent_version=hb.agent_version,
                last_seen=_now(), online=True, clock_skew_s=offset,
            )
        )

    def report_run(self, r: RunReportIn) -> tuple[Run, bool]:
        """Ingest one run. Returns (run, created); created=False on a duplicate."""
        job_id = f"{r.host_id}:{r.job_name}"
        run_id = r.run_id or hashlib.sha256(
            f"{r.host_id}:{r.job_name}:{r.started_at}".encode()
        ).hexdigest()[:12]
        if (existing := self._get_run(run_id)) is not None:
            return existing, False

        # Normalize agent timestamps with the host's measured clock offset.
        offset = timedelta(seconds=self._host_skew_s(r.host_id))
        started_at = r.started_at + offset
        finished_at = r.finished_at + offset
        duration = (r.finished_at - r.started_at).total_seconds()
        ok = r.exit_code == 0
        run = Run(
            id=run_id, job_id=job_id,
            status=RunStatus.success if ok else RunStatus.failed,
            started_at=started_at, finished_at=finished_at, duration_s=duration,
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
                last_run_at=finished_at, last_duration_s=duration,
                baseline_duration_s=prev.baseline_duration_s if prev else duration,
            )
        )
        return run, True


# ---- row mappers -----------------------------------------------------------

def _row_to_host(r: sqlite3.Row) -> Host:
    return Host(id=r["id"], hostname=r["hostname"], agent_version=r["agent_version"],
                last_seen=datetime.fromisoformat(r["last_seen"]), online=bool(r["online"]),
                clock_skew_s=r["clock_skew_s"])


def _row_to_job(r: sqlite3.Row) -> Job:
    return Job(
        id=r["id"], host_id=r["host_id"], name=r["name"], command=r["command"],
        schedule=r["schedule"], source=JobSource(r["source"]), status=JobStatus(r["status"]),
        last_run_at=datetime.fromisoformat(r["last_run_at"]) if r["last_run_at"] else None,
        next_expected_at=(
            datetime.fromisoformat(r["next_expected_at"]) if r["next_expected_at"] else None
        ),
        last_duration_s=r["last_duration_s"], baseline_duration_s=r["baseline_duration_s"],
    )


def _row_to_run(r: sqlite3.Row) -> Run:
    return Run(
        id=r["id"], job_id=r["job_id"], status=RunStatus(r["status"]),
        started_at=datetime.fromisoformat(r["started_at"]),
        finished_at=datetime.fromisoformat(r["finished_at"]) if r["finished_at"] else None,
        duration_s=r["duration_s"], exit_code=r["exit_code"],
        diagnosis=Diagnosis.model_validate_json(r["diagnosis"]) if r["diagnosis"] else None,
        log_tail=json.loads(r["log_tail"]) if r["log_tail"] else [],
    )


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
