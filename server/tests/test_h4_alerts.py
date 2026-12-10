"""H4: alert router — transitions, cooldown, channels that can die."""
from datetime import UTC, datetime, timedelta

from app.alerts import AlertRouter, build_alert
from app.models import HeartbeatIn, RunReportIn
from app.store import Store

T0 = datetime(2026, 12, 10, 12, 0, 0, tzinfo=UTC)


class FakeClock:
    def __init__(self) -> None:
        self.now = T0

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


class FakeChannel:
    def __init__(self, fail: bool = False) -> None:
        self.name = "fake"
        self.fail = fail
        self.sent = []

    def send(self, alert) -> None:
        if self.fail:
            raise OSError("channel is dead")
        self.sent.append(alert)


def _setup(tmp_path, channels, cooldown_s=600.0):
    clock = FakeClock()
    store = Store(str(tmp_path / "j.db"), now_fn=clock)
    router = AlertRouter(store, channels, cooldown_s=cooldown_s,
                         base_url="http://dash.example", now_fn=clock)
    store.alert_hook = router.handle
    store.heartbeat(HeartbeatIn(
        host_id="h4", hostname="h4.prod", agent_version="0.1", sent_at=T0))
    return store, router, clock


def _run(exit_code: int, started: datetime, name: str = "backup",
         log_tail: list | None = None, host_events: list | None = None) -> RunReportIn:
    return RunReportIn(
        host_id="h4", job_name=name, command="/bin/backup", schedule="0 2 * * *",
        source="cron", started_at=started, finished_at=started + timedelta(seconds=9),
        exit_code=exit_code, log_tail=log_tail or [], host_events=host_events or [],
    )


OOM_EVENT = [{"ts": "2026-12-10T02:03:41+00:00", "source": "journal",
              "line": "Out of memory: Killed process 4121 (pg_dump) anon-rss:4194304kB"}]


def _kinds(channel: FakeChannel) -> list[str]:
    return [a.kind for a in channel.sent]


def test_failing_job_alerts_once_and_recovers(tmp_path):
    ch = FakeChannel()
    store, router, clock = _setup(tmp_path, [ch])

    store.report_run(_run(0, T0))                       # baseline ok
    router.drain()
    assert ch.sent == []

    store.report_run(_run(137, clock.now + timedelta(minutes=1),
                         host_events=OOM_EVENT))  # ok -> failing
    router.drain()
    assert _kinds(ch) == ["failed"]
    # Failed-run alert leads with the diagnosis summary, not the exit code.
    assert ch.sent[0].text.startswith("backup failed: killed by OOM at")
    assert "RSS 4.3 GB" in ch.sent[0].text
    assert ch.sent[0].text.endswith("on h4")
    assert ch.sent[0].link == "http://dash.example/#/jobs/h4%3Abackup"

    store.report_run(_run(1, clock.now + timedelta(minutes=6)))  # still failing
    router.drain()
    assert _kinds(ch) == ["failed"]  # no re-alert without a transition

    store.report_run(_run(0, clock.now + timedelta(minutes=10)))  # recovery
    router.drain()
    assert _kinds(ch) == ["failed", "recovered"]


def test_flapping_job_suppressed_by_cooldown(tmp_path):
    ch = FakeChannel()
    store, router, clock = _setup(tmp_path, [ch], cooldown_s=600)

    store.report_run(_run(0, T0))
    store.report_run(_run(1, T0 + timedelta(minutes=1)))   # failed
    store.report_run(_run(0, T0 + timedelta(minutes=2)))   # recovered
    store.report_run(_run(1, T0 + timedelta(minutes=3)))   # failed again (flap)
    router.drain()
    assert _kinds(ch).count("failed") == 1
    assert _kinds(ch).count("recovered") == 1

    # After the cooldown elapses, the next transition alerts again.
    clock.advance(601)
    store.report_run(_run(0, clock.now))
    store.report_run(_run(1, clock.now + timedelta(minutes=1)))
    router.drain()
    assert _kinds(ch).count("failed") == 2


def test_late_and_host_alerts(tmp_path):
    ch = FakeChannel()
    store, router, clock = _setup(tmp_path, [ch])
    store.report_run(RunReportIn(
        host_id="h4", job_name="minutely", command="true", schedule="* * * * *",
        source="cron", started_at=T0, finished_at=T0 + timedelta(seconds=2),
        exit_code=0, log_tail=[],
    ))

    # Keep the host alive while the 12:01 slot (+60s grace) is missed.
    clock.advance(60 + 60 + 1)
    store.heartbeat(HeartbeatIn(
        host_id="h4", hostname="h4.prod", agent_version="0.1", sent_at=clock.now))
    store.check_deadman()
    router.drain()
    assert _kinds(ch) == ["late"]

    # Host goes silent: heartbeat expires -> host_offline (job already late,
    # and offline hosts' jobs are never re-judged).
    clock.advance(61)
    store.check_deadman()
    router.drain()
    assert _kinds(ch) == ["late", "host_offline"]
    assert ch.sent[1].subject == "host:h4"

    # Heartbeat returns: host recovered.
    store.heartbeat(HeartbeatIn(
        host_id="h4", hostname="h4.prod", agent_version="0.1", sent_at=clock.now))
    store.check_deadman()
    router.drain()
    assert _kinds(ch) == ["late", "host_offline", "recovered"]

    # The late job recovers when its run finally arrives.
    store.report_run(_run(0, clock.now, name="minutely"))
    router.drain()
    assert _kinds(ch) == ["late", "host_offline", "recovered", "recovered"]


def test_alert_state_survives_restart(tmp_path):
    ch = FakeChannel()
    store, router, clock = _setup(tmp_path, [ch])
    store.report_run(_run(0, T0))
    store.report_run(_run(1, T0 + timedelta(minutes=1)))
    router.drain()
    assert _kinds(ch).count("failed") == 1

    # "Restart": a fresh Store on the same file sees the alert_log cooldown.
    store2 = Store(store.path, now_fn=clock)
    assert store2.alert_recently("job:h4:backup", "failed", 600) is True
    # No transition replay: the job is already failing, another failed run
    # is not a transition and emits nothing.
    router2 = AlertRouter(store2, [ch], cooldown_s=600,
                         base_url="http://dash.example", now_fn=clock)
    store2.alert_hook = router2.handle
    store2.report_run(_run(1, clock.now + timedelta(minutes=2)))
    router2.drain()
    assert _kinds(ch).count("failed") == 1


def test_dead_channel_never_blocks_ingest(tmp_path):
    dead = FakeChannel(fail=True)
    store, router, clock = _setup(tmp_path, [dead])

    t = clock.now
    run, created = store.report_run(_run(137, t))  # must return normally & fast
    assert created is True and run.exit_code == 137
    assert not router.queue.empty()  # alert is queued even though channel is dead
    router.drain()  # attempts delivery: fails, swallowed
    assert dead.sent == []
    # ingest keeps working after the dead-channel drain
    _run2, created2 = store.report_run(_run(0, t + timedelta(minutes=1)))
    assert created2 is True


def test_build_alert_link_and_fields():
    alert = build_alert(
        {"kind": "late", "job_id": "h4:backup", "host_id": "h4", "job_name": "backup",
         "next_expected_at": "2026-12-10T02:00:00+00:00"},
        base_url="http://dash.example", now=T0,
    )
    assert alert.subject == "job:h4:backup"
    assert alert.link == "http://dash.example/#/jobs/h4%3Abackup"
    assert "backup" in alert.text and "02:00" in alert.text
    host_alert = build_alert(
        {"kind": "host_offline", "host_id": "db-01", "hostname": "db-01.prod",
         "silent_s": 900},
        base_url="http://dash.example", now=T0,
    )
    assert host_alert.subject == "host:db-01"
    assert host_alert.link == "http://dash.example/#/"
    assert "offline" in host_alert.text
