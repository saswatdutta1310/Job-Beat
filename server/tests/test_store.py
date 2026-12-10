"""H1: SQLite persistence behind the same Store interface."""
from datetime import UTC, datetime, timedelta

from app.models import HeartbeatIn, JobStatus, RunReportIn, RunStatus
from app.store import Store, seed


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
