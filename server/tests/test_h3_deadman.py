"""H3: dead-man detection — late jobs, missed runs, offline hosts."""
from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient

from app.main import app
from app.models import HeartbeatIn, JobSource, JobStatus, RunReportIn, RunStatus
from app.store import Store

T0 = datetime(2026, 12, 10, 12, 7, 30, tzinfo=UTC)
SLOT1 = datetime(2026, 12, 10, 12, 15, tzinfo=UTC)   # first */15 slot after T0
SLOT2 = datetime(2026, 12, 10, 12, 30, tzinfo=UTC)
SLOT3 = datetime(2026, 12, 10, 12, 45, tzinfo=UTC)
TO_SLOT1 = (SLOT1 - T0).total_seconds()  # 450s


class FakeClock:
    def __init__(self, start: datetime) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def _make_store(tmp_path) -> tuple[Store, FakeClock]:
    clock = FakeClock(T0)
    store = Store(str(tmp_path / "j.db"), now_fn=clock)
    store.heartbeat(HeartbeatIn(
        host_id="h3", hostname="h3", agent_version="0.1", sent_at=T0,
    ))
    return store, clock


def _hb(store: Store, clock: FakeClock) -> None:
    """Keep the host online: agents heartbeat well inside the 60s window."""
    store.heartbeat(HeartbeatIn(
        host_id="h3", hostname="h3", agent_version="0.1", sent_at=clock.now,
    ))


def _report(store: Store, started: datetime, schedule: str = "*/15 * * * *",
            source: JobSource = JobSource.cron, exit_code: int = 0) -> None:
    store.report_run(RunReportIn(
        host_id="h3", job_name="ping", command="true", schedule=schedule, source=source,
        started_at=started, finished_at=started + timedelta(seconds=3),
        exit_code=exit_code, log_tail=[],
    ))


def _missed(job) -> list:
    return sorted(r.started_at for r in job.runs if r.status == RunStatus.missed)


def test_skipped_slot_turns_late_with_one_missed_run(tmp_path):
    store, clock = _make_store(tmp_path)
    _report(store, T0)  # next_expected = 12:15, grace = max(60, 10% * 900) = 90s

    clock.advance(TO_SLOT1 + 90 + 1)  # slot + grace passed, nothing arrived
    _hb(store, clock)
    assert store.check_deadman() == 1
    job = store.job_detail("h3:ping")
    assert job.status == JobStatus.late
    assert _missed(job) == [SLOT1]

    # Later sweeps must not duplicate the missed run.
    clock.advance(10)
    assert store.check_deadman() == 0
    assert _missed(store.job_detail("h3:ping")) == [SLOT1]


def test_each_missed_slot_recorded_separately(tmp_path):
    store, clock = _make_store(tmp_path)
    _report(store, T0)

    clock.advance(TO_SLOT1 + 15 * 60 + 90)  # both 12:15 and 12:30 slots missed
    _hb(store, clock)
    assert store.check_deadman() == 2
    job = store.job_detail("h3:ping")
    assert _missed(job) == [SLOT1, SLOT2]
    assert job.next_expected_at == SLOT3


def test_arriving_run_recovers_job(tmp_path):
    store, clock = _make_store(tmp_path)
    _report(store, T0)
    clock.advance(TO_SLOT1 + 90 + 1)
    _hb(store, clock)
    store.check_deadman()
    assert store.job_detail("h3:ping").status == JobStatus.late

    # The late run finally arrives (and succeeds): job returns to ok.
    _report(store, clock.now, exit_code=0)
    job = store.job_detail("h3:ping")
    assert job.status == JobStatus.ok
    assert job.next_expected_at == SLOT2

    # A failing run returns it to failing, never back to late-without-data.
    _report(store, clock.now + timedelta(seconds=60), exit_code=1)
    assert store.job_detail("h3:ping").status == JobStatus.failing


def test_offline_host_jobs_not_marked_late(tmp_path):
    store, clock = _make_store(tmp_path)
    _report(store, T0)

    clock.advance(60 + 1)                 # heartbeat stale -> host offline
    clock.advance(TO_SLOT1 + 90 - 61)     # ...and the slot is now overdue
    assert store.check_deadman() == 0
    host = next(h for h in store.fleet().hosts if h.id == "h3")
    assert host.online is False
    job = store.job_detail("h3:ping")
    assert job.status == JobStatus.ok
    assert _missed(job) == []


def test_systemd_jobs_have_no_next_expected(tmp_path):
    store, clock = _make_store(tmp_path)
    _report(store, T0, schedule="daily", source=JobSource.systemd)
    job = store.job_detail("h3:ping")
    assert job.next_expected_at is None  # TODO(H5+): OnCalendar parsing
    clock.advance(3600)
    assert store.check_deadman() == 0
    assert store.job_detail("h3:ping").status != JobStatus.late


def test_pinned_grace_env(tmp_path, monkeypatch):
    monkeypatch.setenv("JOBBEAT_GRACE_S", "1")
    store, clock = _make_store(tmp_path)
    _report(store, T0)
    clock.advance(TO_SLOT1 + 2)  # only 2s past the slot
    _hb(store, clock)
    assert store.check_deadman() == 1  # pinned grace 1s -> already late


def test_default_grace_waits_out_small_delays(tmp_path, monkeypatch):
    monkeypatch.delenv("JOBBEAT_GRACE_S", raising=False)
    store, clock = _make_store(tmp_path)
    _report(store, T0)
    clock.advance(TO_SLOT1 + 2)  # 2s past the slot: inside the 90s grace
    _hb(store, clock)
    assert store.check_deadman() == 0
    clock.advance(88)             # now 90s past the slot
    _hb(store, clock)
    assert store.check_deadman() == 1


def test_lifespan_starts_sweeper_without_breaking_app():
    with TestClient(app) as client:  # enters lifespan: deadman loop runs
        assert client.get("/healthz").json() == {"status": "ok"}
