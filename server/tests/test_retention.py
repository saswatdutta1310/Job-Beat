"""Task 2: retention and growth limits (injectable clock, no sleeps)."""
import time
from datetime import UTC, datetime, timedelta

from app.models import RunReportIn
from app.store import (
    DEFAULT_MAX_RUNS_PER_JOB,
    MAX_LOG_TAIL_LINES,
    Store,
    seed,
)


class Clock:
    """Drivable fake clock: tests advance it instead of sleeping."""

    def __init__(self, start: datetime | None = None) -> None:
        self.now = start or datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now

    def advance(self, **kwargs) -> None:
        self.now = self.now + timedelta(**kwargs)


def _store(tmp_path, clock):
    return Store(str(tmp_path / "retention.db"), now_fn=clock)


def _report(i: int, job: str = "cleanup", days_ago: float = 0.0, **kw) -> RunReportIn:
    started = datetime(2026, 12, 12, tzinfo=UTC) - timedelta(days=days_ago) \
        + timedelta(seconds=i)
    return RunReportIn(
        host_id="ret-host", job_name=job, command="true", schedule="* * * * *",
        source="cron", started_at=started,
        finished_at=started + timedelta(seconds=5), exit_code=0, **kw,
    )


def _count(store: Store) -> int:
    with store._lock:
        return store._db.execute("SELECT COUNT(*) FROM runs").fetchone()[0]


def test_old_runs_pruned_10k(tmp_path):
    clock = Clock()
    store = _store(tmp_path, clock)
    # heartbeat registers the host so reports get a clock offset of 0
    from app.models import HeartbeatIn
    store.heartbeat(HeartbeatIn(
        host_id="ret-host", hostname="r", agent_version="0",
        sent_at=clock.now,
    ))
    # 10,000 runs from 40 days ago + a handful from today
    for i in range(10_000):
        store.report_run(_report(i, days_ago=40.0, run_id=f"old-{i}"))
    for i in range(5):
        store.report_run(_report(i, days_ago=0.0, run_id=f"new-{i}"))
    assert _count(store) == 10_005

    # reads stay responsive with the full table in place
    t0 = time.perf_counter()
    fleet = store.fleet()
    assert time.perf_counter() - t0 < 2.0
    assert fleet.summary.jobs_total == 1

    t0 = time.perf_counter()
    deleted = store.prune_runs(batch=500)
    elapsed = time.perf_counter() - t0
    assert deleted == 10_000
    assert _count(store) == 5
    # batched deletes over 10k rows finish fast; readers were never locked
    # for more than one 500-row batch at a time
    assert elapsed < 10.0

    # API-equivalent reads still work and stay quick after pruning
    t0 = time.perf_counter()
    runs = store.job_runs("ret-host:cleanup", 500)
    assert time.perf_counter() - t0 < 2.0
    assert len(runs) == 5
    assert all(r.id.startswith("new-") for r in runs)


def test_retention_days_env_override(tmp_path, monkeypatch):
    clock = Clock()
    store = _store(tmp_path, clock)
    monkeypatch.setenv("JOBBEAT_RETENTION_DAYS", "1")
    store.report_run(_report(0, days_ago=2.0, run_id="two-days"))
    store.report_run(_report(0, days_ago=0.5, run_id="half-day"))
    assert store.prune_runs() == 1
    assert _count(store) == 1
    with store._lock:
        assert store._db.execute("SELECT id FROM runs").fetchone()[0] == "half-day"


def test_per_job_cap(tmp_path, monkeypatch):
    clock = Clock()
    store = _store(tmp_path, clock)
    monkeypatch.setenv("JOBBEAT_MAX_RUNS_PER_JOB", "50")
    # 80 recent runs on one job: newest 50 must survive
    for i in range(80):
        store.report_run(_report(i, days_ago=float(80 - i) / 24, run_id=f"c-{i}"))
    deleted = store.prune_runs()
    assert deleted == 30
    assert _count(store) == 50
    with store._lock:
        kept = {r[0] for r in store._db.execute("SELECT id FROM runs")}
    assert "c-79" in kept and "c-30" in kept and "c-29" not in kept


def test_defaults(tmp_path, monkeypatch):
    monkeypatch.delenv("JOBBEAT_RETENTION_DAYS", raising=False)
    monkeypatch.delenv("JOBBEAT_MAX_RUNS_PER_JOB", raising=False)
    from app.store import DEFAULT_RETENTION_DAYS
    assert DEFAULT_RETENTION_DAYS == 30.0
    assert DEFAULT_MAX_RUNS_PER_JOB == 500


def test_log_tail_truncated_not_rejected(tmp_path):
    clock = Clock()
    store = _store(tmp_path, clock)
    long_tail = [f"line {i}" for i in range(MAX_LOG_TAIL_LINES + 137)]
    run, created = store.report_run(_report(0, run_id="long", log_tail=long_tail))
    assert created  # the run is NEVER rejected
    assert len(run.log_tail) == MAX_LOG_TAIL_LINES + 1
    assert run.log_tail[-1] == "[jobbeat: 137 log lines truncated by server]"
    assert run.log_tail[0] == "line 0"


def test_clock_injection_drives_cutoff(tmp_path):
    clock = Clock()
    store = _store(tmp_path, clock)
    store.report_run(_report(0, days_ago=10.0, run_id="stale"))
    # 10 days old: inside the default 30-day window -> kept
    assert store.prune_runs() == 0
    # advance the clock 25 days: now 35 days old -> pruned, no sleep needed
    clock.advance(days=25)
    assert store.prune_runs() == 1
    assert _count(store) == 0


def test_seed_mode_untouched_by_default_prune():
    # a seeded in-memory store prunes nothing: all seed runs are recent
    store = Store(":memory:")
    seed(store)
    before = _count(store)
    assert store.prune_runs() == 0
    assert _count(store) == before
