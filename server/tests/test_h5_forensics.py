"""H5: forensics — realistic journal/dmesg/df fixtures per diagnosis kind."""
from datetime import UTC, datetime, timedelta

from app.forensics import diagnose
from app.models import DiagnosisKind, Evidence, RunReportIn
from app.store import Store

T0 = datetime(2026, 12, 10, 2, 3, 10, tzinfo=UTC)


def _ev(seconds: float, source: str, line: str) -> Evidence:
    return Evidence(ts=T0 + timedelta(seconds=seconds), source=source, line=line)


OOM_JOURNAL = (
    "Dec 10 02:03:41 db-01 kernel: Out of memory: Killed process 4121 (pg_dump) "
    "total-vm:8388608kB, anon-rss:4194304kB, file-rss:2048kB, shmem-rss:0kB, "
    "UID:102 pgtables:16400kB oom_score_adj:0"
)
OOM_DMESG = (
    "[38231.284551] Out of memory: Killed process 4121 (mysqld) "
    "total-vm:16875200kB, anon-rss:4194304kB"
)
DISK_JOURNAL = (
    "Dec 10 02:03:40 db-01 kernel: EXT4-fs (sda1): "
    "write failed: user block limit reached. No space left on device"
)
DF_HEADER = "Filesystem     1K-blocks      Used Available Use% Mounted on"
DF_FULL = "/dev/sda1      103210000 103210000         0 100% /"
PERM_LOG = "cp: cannot open '/etc/shadow' for reading: Permission denied"


def test_oom_from_journal_event():
    d = diagnose(137, ["dumping table orders ..."], [_ev(31, "journal", OOM_JOURNAL)],
                 job_name="backup", started_at=T0)
    assert d.kind == DiagnosisKind.oom
    # 4194304 kB = 4.29 GB -> "4.3 GB"; time from the event's own timestamp
    assert d.summary == "backup failed: killed by OOM at 02:03:41, RSS 4.3 GB (process pg_dump)"
    assert d.evidence[0].source == "journal"
    assert "Out of memory: Killed process 4121" in d.evidence[0].line
    assert d.evidence[0].ts == T0 + timedelta(seconds=31)


def test_oom_from_dmesg_without_rss():
    d = diagnose(137, [], [_ev(5, "dmesg",
                               "Out of memory: Killed process 4121 (mysqld)")],
                 job_name="backup", started_at=T0)
    assert d.kind == DiagnosisKind.oom
    assert d.summary == "backup failed: killed by OOM at 02:03:15 (process mysqld)"


def test_disk_full_with_df_evidence():
    events = [_ev(30, "journal", DISK_JOURNAL),
              _ev(29, "df", DF_HEADER),
              _ev(29, "df", DF_FULL)]
    d = diagnose(1, [], events, job_name="backup", started_at=T0)
    assert d.kind == DiagnosisKind.disk_full
    assert d.summary == "backup failed: disk full: / at 100%"
    sources = [e.source for e in d.evidence]
    assert sources[0] == "journal" and "df" in sources
    assert any("100%" in e.line for e in d.evidence)


def test_disk_full_from_log_tail_only():
    d = diagnose(1, ["tar: /var/backups/db.tar: Cannot write: No space left on device"],
                 job_name="backup", started_at=T0)
    assert d.kind == DiagnosisKind.disk_full
    assert d.summary == "backup failed: disk full"
    assert d.evidence[0].source == "job-log"  # fallback attribution for tail lines


def test_permission_denied_with_path():
    d = diagnose(1, [PERM_LOG], [], job_name="backup", started_at=T0)
    assert d.kind == DiagnosisKind.permission_denied
    assert d.summary == "backup failed: permission denied on /etc/shadow"


def test_missing_binary():
    d = diagnose(127, ["/bin/sh: 1: pg_bck: not found"],
                 [_ev(1, "journal", "Dec 10 02:03:11 db-01 CRON[4100]: "
                                   "(root) CMD (/usr/local/bin/pg_bck)")],
                 job_name="backup", started_at=T0)
    # log tail line "pg_bck: command not found" style is what we parse
    d2 = diagnose(127, ["bash: pg_bck: command not found"], job_name="backup")
    assert d2.kind == DiagnosisKind.missing_binary
    assert d2.summary == "backup failed: command not found: pg_bck"
    assert d.kind == DiagnosisKind.missing_binary  # exit 127 fallback
    assert "127" in d.summary


def test_unknown_and_success():
    assert diagnose(0, [], job_name="backup") is None
    d = diagnose(2, ["something odd happened"], job_name="backup", started_at=T0)
    assert d.kind == DiagnosisKind.unknown
    assert d.summary == "backup failed: exited with status 2"


def test_precedence_oom_beats_disk_full():
    events = [_ev(30, "dmesg", DISK_JOURNAL), _ev(31, "journal", OOM_JOURNAL)]
    d = diagnose(137, ["No space left on device"], events,
                 job_name="backup", started_at=T0)
    assert d.kind == DiagnosisKind.oom


def test_host_events_end_to_end_through_ingest(tmp_path):
    store = Store(str(tmp_path / "j.db"))
    report = RunReportIn(
        host_id="db-01", job_name="backup", command="/usr/local/bin/pg-backup.sh",
        schedule="0 2 * * *", source="cron",
        started_at=T0, finished_at=T0 + timedelta(seconds=95),
        exit_code=137, log_tail=["dumping table orders ...", "Killed"],
        host_events=[_ev(31, "journal", OOM_JOURNAL)],
    )
    run, created = store.report_run(report)
    assert created
    assert run.diagnosis.kind == DiagnosisKind.oom
    assert run.diagnosis.summary == (
        "backup failed: killed by OOM at 02:03:41, RSS 4.3 GB (process pg_dump)"
    )
    assert run.diagnosis.evidence[0].source == "journal"
