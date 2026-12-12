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
import logging
import os
import random
import sqlite3
import threading
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from pathlib import Path

from croniter import CroniterBadCronError, CroniterBadDateError, croniter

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

logger = logging.getLogger("jobbeat.store")

SCHEMA_VERSION = 3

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
    # v3: alert dedupe/audit log (H4)
    """
    CREATE TABLE alert_log (
        id INTEGER PRIMARY KEY AUTOINCREMENT,
        subject TEXT NOT NULL,
        kind TEXT NOT NULL,
        payload TEXT NOT NULL,
        created_at TEXT NOT NULL
    );
    CREATE INDEX ix_alert_log_subject ON alert_log (subject, kind, created_at DESC);
    """,
]

_DEFAULT_DB = Path("data") / "jobbeat.db"

# Host is offline when its last heartbeat is older than this.
OFFLINE_AFTER_S = 60.0
# Absolute floor for a job's grace window; the default is
# max(60s, 10% of the schedule interval). JOBBEAT_GRACE_S pins it flat.
MIN_GRACE_S = 60.0

# Retention (env-tunable, read per prune call so tests can monkeypatch):
# runs older than JOBBEAT_RETENTION_DAYS are deleted, and each job keeps at
# most JOBBEAT_MAX_RUNS_PER_JOB newest runs. The database must not grow
# without limit.
DEFAULT_RETENTION_DAYS = 30.0
DEFAULT_MAX_RUNS_PER_JOB = 500
# log_tail lines kept per run; excess lines are dropped, never the run.
MAX_LOG_TAIL_LINES = 200
_LOG_TAIL_MARKER = "[jobbeat: {dropped} log lines truncated by server]"


def _env_float(name: str, default: float) -> float:
    try:
        return float(os.environ[name])
    except (KeyError, ValueError):
        return default


def _env_int(name: str, default: int) -> int:
    try:
        return int(os.environ[name])
    except (KeyError, ValueError):
        return default


def _now() -> datetime:
    return datetime.now(UTC)


def _iso(dt: datetime | None) -> str | None:
    return dt.isoformat() if dt else None


class Store:
    """SQLite persistence. Thread-safe: routes run in FastAPI's threadpool."""

    def __init__(self, path: str | None = None,
                 now_fn: Callable[[], datetime] | None = None) -> None:
        self.path = path if path is not None else os.getenv("JOBBEAT_DB", str(_DEFAULT_DB))
        # Injectable clock so dead-man tests never sleep.
        self._now = now_fn or _now
        # Set by main.py to an AlertRouter.handle; store only reports
        # transitions, never delivers (a bad channel must not touch ingest).
        self.alert_hook: Callable[[dict], None] | None = None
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

    def metrics(self) -> dict:
        """Raw aggregates for the /metrics endpoint (Prometheus text format).

        Returns job counts by status, offline host count, run totals by status,
        and the latest run start time per job name (ISO string or None).
        """
        with self._lock:
            jobs = self._db.execute("SELECT name, status FROM jobs").fetchall()
            hosts_offline = self._db.execute(
                "SELECT COUNT(*) FROM hosts WHERE online = 0").fetchone()[0]
            runs_total = self._db.execute(
                "SELECT status, COUNT(*) FROM runs GROUP BY status").fetchall()
            last_runs = self._db.execute(
                """
                SELECT j.name, r.started_at FROM jobs j
                JOIN (
                    SELECT job_id, MAX(started_at) AS started_at
                    FROM runs GROUP BY job_id
                ) r ON r.job_id = j.id
                """
            ).fetchall()
        return {
            "jobs": {row["name"]: row["status"] for row in jobs},
            "hosts_offline": hosts_offline,
            "runs_total": {row[0]: row[1] for row in runs_total},
            "last_run": {row[0]: row[1] for row in last_runs},
        }

    def prune_runs(self, batch: int = 500, max_jobs_per_pass: int = 25) -> int:
        """Enforce retention: delete runs older than JOBBEAT_RETENTION_DAYS
        and keep at most JOBBEAT_MAX_RUNS_PER_JOB newest runs per job.

        Deletes in small batches (each batch is its own short transaction,
        lock held only for the batch) so reader/route threads are never
        blocked for long. Uses the injectable clock (now_fn) — no sleeping.
        Returns the number of runs deleted.
        """
        days = _env_float("JOBBEAT_RETENTION_DAYS", DEFAULT_RETENTION_DAYS)
        cap = max(1, _env_int("JOBBEAT_MAX_RUNS_PER_JOB", DEFAULT_MAX_RUNS_PER_JOB))
        cutoff = (self._now() - timedelta(days=days)).isoformat()
        deleted = 0

        # 1. Age-based pruning, batched.
        while True:
            with self._lock, self._db:
                cur = self._db.execute(
                    "DELETE FROM runs WHERE id IN ("
                    "  SELECT id FROM runs"
                    "  WHERE datetime(started_at) < datetime(?) LIMIT ?)",
                    (cutoff, batch),
                )
                n = cur.rowcount
            deleted += n
            if n < batch:
                break

        # 2. Per-job cap: find over-cap jobs a few at a time, trim each to
        # its newest `cap` runs. datetime() ordering tolerates mixed offsets.
        while True:
            with self._lock:
                over = self._db.execute(
                    "SELECT job_id FROM runs GROUP BY job_id"
                    " HAVING COUNT(*) > ? LIMIT ?",
                    (cap, max_jobs_per_pass),
                ).fetchall()
            if not over:
                break
            for row in over:
                with self._lock, self._db:
                    cur = self._db.execute(
                        "DELETE FROM runs WHERE job_id = ? AND id NOT IN ("
                        "  SELECT id FROM runs WHERE job_id = ?"
                        "  ORDER BY datetime(started_at) DESC, id DESC LIMIT ?)",
                        (row[0], row[0], cap),
                    )
                    deleted += cur.rowcount
        return deleted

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
        now = self._now()
        offset = (now - hb.sent_at).total_seconds()
        prev = self._host_by_id(hb.host_id)
        self._save_host(
            Host(
                id=hb.host_id, hostname=hb.hostname, agent_version=hb.agent_version,
                last_seen=now, online=True, clock_skew_s=offset,
            )
        )
        # A heartbeat after an offline period IS the host's recovery transition.
        if prev is not None and not prev.online:
            self._emit_alert(kind="recovered", host_id=hb.host_id, hostname=hb.hostname)

    @staticmethod
    def _cron_next(schedule: str, source: JobSource, after: datetime) -> datetime | None:
        """Next occurrence of `schedule` strictly after `after` (server clock).

        TODO(H5+): parse systemd OnCalendar strings; until then systemd jobs
        have no next_expected_at and dead-man detection skips them.
        """
        if source != JobSource.cron:
            return None
        try:
            return croniter(schedule, after).get_next(datetime)
        except (CroniterBadCronError, CroniterBadDateError, ValueError):
            return None

    def _grace_s(self, job: Job) -> float:
        pinned = os.getenv("JOBBEAT_GRACE_S")
        if pinned is not None:
            try:
                return max(1.0, float(pinned))
            except ValueError:
                pass
        nxt = job.next_expected_at
        if nxt is None:
            return MIN_GRACE_S
        following = self._cron_next(job.schedule, job.source, nxt)
        if following is None:
            return MIN_GRACE_S
        interval = (following - nxt).total_seconds()
        return max(MIN_GRACE_S, 0.1 * interval)

    def report_run(self, r: RunReportIn) -> tuple[Run, bool]:
        """Ingest one run. Returns (run, created); created=False on a duplicate."""
        job_id = f"{r.host_id}:{r.job_name}"
        run_id = r.run_id or hashlib.sha256(
            f"{r.host_id}:{r.job_name}:{r.started_at}".encode()
        ).hexdigest()[:12]
        if (existing := self._get_run(run_id)) is not None:
            return existing, False

        # Cap log_tail (never the run itself): keep the first lines and mark
        # the drop so forensics knows the tail was shortened server-side.
        log_tail = list(r.log_tail)
        if len(log_tail) > MAX_LOG_TAIL_LINES:
            dropped = len(log_tail) - MAX_LOG_TAIL_LINES
            log_tail = log_tail[:MAX_LOG_TAIL_LINES]
            log_tail.append(_LOG_TAIL_MARKER.format(dropped=dropped))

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
            exit_code=r.exit_code,
            diagnosis=diagnose(r.exit_code, log_tail, r.host_events,
                               r.job_name, started_at),
            log_tail=log_tail,
        )
        self._save_run(run)
        prev = self._get_job(job_id)
        prev_status = prev.status if prev else None
        self._save_job(
            Job(
                id=job_id, host_id=r.host_id, name=r.job_name, command=r.command,
                schedule=r.schedule, source=r.source,
                status=JobStatus.ok if ok else JobStatus.failing,
                last_run_at=finished_at, last_duration_s=duration,
                baseline_duration_s=prev.baseline_duration_s if prev else duration,
                next_expected_at=self._cron_next(r.schedule, r.source, finished_at),
            )
        )
        # Alert on transitions only; a flapping job is silenced by the
        # cooldown in AlertRouter (persisted in alert_log).
        if ok and prev_status in (JobStatus.failing, JobStatus.late):
            self._emit_alert(kind="recovered", job_id=job_id, host_id=r.host_id,
                            job_name=r.job_name)
        elif not ok and prev_status != JobStatus.failing:
            self._emit_alert(
                kind="failed", job_id=job_id, host_id=r.host_id, job_name=r.job_name,
                diagnosis_summary=run.diagnosis.summary if run.diagnosis else None,
                exit_code=r.exit_code,
            )
        return run, True

    # ---- alert dedupe (H4) -------------------------------------------------
    def alert_recently(self, subject: str, kind: str, window_s: float) -> bool:
        cutoff = (self._now() - timedelta(seconds=window_s)).isoformat()
        with self._lock:
            row = self._db.execute(
                "SELECT 1 FROM alert_log WHERE subject = ? AND kind = ? AND created_at >= ? "
                "LIMIT 1", (subject, kind, cutoff),
            ).fetchone()
        return row is not None

    def record_alert(self, subject: str, kind: str, payload: str) -> None:
        with self._lock, self._db:
            self._db.execute(
                "INSERT INTO alert_log (subject, kind, payload, created_at) "
                "VALUES (?, ?, ?, ?)",
                (subject, kind, payload, self._now().isoformat()),
            )

    def _emit_alert(self, **event: object) -> None:
        """Report a state transition to the alert hook (never raises)."""
        if self.alert_hook is None:
            return
        try:
            self.alert_hook(dict(event))  # type: ignore[arg-type]
        except Exception:  # alerting must never break ingest or the sweeper
            logger.exception("alert hook failed for %s", event.get("kind"))

    # ---- dead-man detection (H3) ------------------------------------------
    def check_deadman(self) -> int:
        """Mark overdue jobs late, record missed runs, expire silent hosts.

        Called by the background sweeper in main.py. Returns the number of
        missed runs recorded in this pass.
        """
        now = self._now()
        missed_recorded = 0

        # 1. Hosts: offline once their heartbeat is older than OFFLINE_AFTER_S.
        for host in self._all_hosts():
            online = (now - host.last_seen).total_seconds() <= OFFLINE_AFTER_S
            if online != host.online:
                self._save_host(host.model_copy(update={"online": online}))
                self._emit_alert(
                    kind="host_offline" if not online else "recovered",
                    host_id=host.id, hostname=host.hostname,
                    silent_s=round((now - host.last_seen).total_seconds()),
                )

        # 2. Jobs: past next_expected_at + grace while their host is reachable.
        for job in self._all_jobs():
            if job.next_expected_at is None:
                continue
            host = self._host_by_id(job.host_id)
            if host is None or not host.online:
                continue  # an offline host's jobs can't be judged late
            grace = timedelta(seconds=self._grace_s(job))
            prev_status = job.status
            late_alerted = False
            while job.next_expected_at is not None and job.next_expected_at + grace <= now:
                slot = job.next_expected_at
                missed_id = f"missed-{job.id}-{slot.isoformat()}"
                if self._get_run(missed_id) is None:
                    self._save_run(Run(
                        id=missed_id, job_id=job.id, status=RunStatus.missed,
                        started_at=slot, finished_at=None, duration_s=None,
                        exit_code=None, diagnosis=None, log_tail=[],
                    ))
                    missed_recorded += 1
                nxt = self._cron_next(job.schedule, job.source, slot)
                if nxt is None or nxt <= slot:
                    break
                job = job.model_copy(update={
                    "status": JobStatus.late, "next_expected_at": nxt,
                })
                self._save_job(job)
                if not late_alerted and prev_status != JobStatus.late:
                    self._emit_alert(kind="late", job_id=job.id, host_id=job.host_id,
                                     job_name=job.name,
                                     next_expected_at=slot.isoformat())
                    late_alerted = True
        return missed_recorded

    def _all_hosts(self) -> list[Host]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM hosts ORDER BY id").fetchall()
        return [_row_to_host(r) for r in rows]

    def _all_jobs(self) -> list[Job]:
        with self._lock:
            rows = self._db.execute("SELECT * FROM jobs ORDER BY id").fetchall()
        return [_row_to_job(r) for r in rows]

    def _host_by_id(self, host_id: str) -> Host | None:
        with self._lock:
            row = self._db.execute("SELECT * FROM hosts WHERE id = ?", (host_id,)).fetchone()
        return _row_to_host(row) if row else None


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
