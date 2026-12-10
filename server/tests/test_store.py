"""H1: SQLite persistence behind the same Store interface."""
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.models import HeartbeatIn, JobStatus, RunReportIn, RunStatus
from app.store import SCHEMA_VERSION, Store, seed


def _hb() -> HeartbeatIn:
    return HeartbeatIn(
        host_id="h1", hostname="h1", agent_version="0.1", sent_at=datetime.now(UTC)
    )


def _report(exit_code: int = 0, started: datetime | None = None) -> RunReportIn:
    started = started or datetime.now(UTC)
    return RunReportIn(
        host_id="h1", job_name="backup", command="/bin/backup", schedule="0 2 * * *",
        source="cron", started_at=started, finished_at=started + timedelta(seconds=10),
        exit_code=exit_code, log_tail=[],
    )


def test_data_survives_restart(tmp_path):
    db = str(tmp_path / "jobbeat.db")
    s1 = Store(db)
    s1.heartbeat(_hb())
    s1.report_run(_report(exit_code=1, started=datetime.now(UTC) - timedelta(hours=1)))
    s1.report_run(_report())

    s2 = Store(db)  # "restart": brand-new process would open the same file
    fleet = s2.fleet()
    assert fleet.summary.hosts_total == 1
    assert fleet.summary.jobs_total == 1
    assert fleet.jobs[0].status == JobStatus.ok  # latest run succeeded
    detail = s2.job_detail("h1:backup")
    assert detail.runs[0].status == RunStatus.success
    assert detail.runs[1].status == RunStatus.failed
    assert detail.baseline_duration_s == 10.0


def test_baseline_persists_across_runs(tmp_path):
    s = Store(str(tmp_path / "j.db"))
    s.report_run(_report())                       # baseline = 10
    r = _report(exit_code=1)
    r = r.model_copy(update={"finished_at": r.started_at + timedelta(seconds=99)})
    s.report_run(r)                               # baseline must stay 10
    assert s.job_detail("h1:backup").baseline_duration_s == 10.0


def test_seed_idempotent_and_visible(tmp_path):
    db = str(tmp_path / "j.db")
    s = Store(db)
    seed(s)
    seed(s)  # seeding twice (e.g. dev restarts) must not duplicate rows
    fleet = s.fleet()
    assert fleet.summary.jobs_total == 5
    assert fleet.summary.jobs_failing == 1
    assert fleet.summary.hosts_offline == 1
    assert len(s.job_runs("db-01:backup-db", 50)) == 10


def test_job_runs_limit(tmp_path):
    s = Store(str(tmp_path / "j.db"))
    seed(s)
    assert len(s.job_runs("db-01:backup-db", 3)) == 3
    assert s.job_runs("nope", 5) is None


def test_report_run_dedupe(tmp_path):
    s = Store(str(tmp_path / "j.db"))
    started = datetime.now(UTC)
    run1, created1 = s.report_run(_report(started=started))
    run2, created2 = s.report_run(_report(started=started))  # retry: identical report
    assert created1 is True and created2 is False
    assert run1.id == run2.id
    assert len(s.job_detail("h1:backup").runs) == 1

    # A genuinely different run still gets its own row.
    _run3, created3 = s.report_run(
        _report(started=started + timedelta(minutes=5)))
    assert created3 is True
    assert len(s.job_detail("h1:backup").runs) == 2


def test_wal_and_schema_version(tmp_path):
    s = Store(str(tmp_path / "j.db"))
    mode = s._db.execute("PRAGMA journal_mode").fetchone()[0]
    assert mode == "wal"
    version = s._db.execute("SELECT version FROM schema_version").fetchone()[0]
    assert version == SCHEMA_VERSION


def test_v1_database_migrates_forward(tmp_path):
    db = str(tmp_path / "j.db")
    s = Store(db)
    with s._db:  # simulate a pre-H2 database
        s._db.execute("ALTER TABLE hosts DROP COLUMN clock_skew_s")
        s._db.execute("DROP TABLE alert_log")
        s._db.execute("UPDATE schema_version SET version = 1")
    del s

    s2 = Store(db)  # reopening applies migrations v2 and v3
    version = s2._db.execute("SELECT MAX(version) FROM schema_version").fetchone()[0]
    assert version == SCHEMA_VERSION
    cols = {r[1] for r in s2._db.execute("PRAGMA table_info(hosts)")}
    assert "clock_skew_s" in cols
    tables = {r[0] for r in s2._db.execute(
        "SELECT name FROM sqlite_master WHERE type='table'")}
    assert "alert_log" in tables


def test_default_path_is_data_dir_and_env_overrides(tmp_path, monkeypatch):
    monkeypatch.delenv("JOBBEAT_DB", raising=False)
    monkeypatch.chdir(tmp_path)
    s = Store()
    assert s.path == str(Path("data") / "jobbeat.db")
    assert (tmp_path / "data" / "jobbeat.db").exists()
    del s

    env_db = tmp_path / "env.db"
    monkeypatch.setenv("JOBBEAT_DB", str(env_db))
    s = Store()
    assert s.path == str(env_db)


def test_diagnosis_and_log_tail_roundtrip(tmp_path):
    db = str(tmp_path / "j.db")
    s1 = Store(db)
    r = _report(exit_code=1)
    r = r.model_copy(update={"log_tail": ["No space left on device"]})
    s1.report_run(r)

    s2 = Store(db)  # fresh store, same file: JSON columns must come back
    run = s2.job_detail("h1:backup").runs[0]
    assert run.diagnosis is not None
    assert run.diagnosis.kind.value == "disk_full"
    assert run.log_tail == ["No space left on device"]
