"""API schemas. THIS FILE IS THE CONTRACT.

Owner: Hermes (backend). Any change here must be followed by
`make openapi` so docs/openapi.json stays in sync; the frontend generates
its TypeScript types from that file.
"""
from __future__ import annotations

from datetime import datetime
from enum import Enum

from pydantic import BaseModel, Field


class JobStatus(str, Enum):
    ok = "ok"
    failing = "failing"   # last run exited non-zero
    late = "late"         # dead-man timer fired: expected run never arrived
    unknown = "unknown"   # discovered, no run seen yet


class JobSource(str, Enum):
    cron = "cron"
    systemd = "systemd"


class RunStatus(str, Enum):
    success = "success"
    failed = "failed"
    running = "running"
    missed = "missed"


class DiagnosisKind(str, Enum):
    oom = "oom"
    disk_full = "disk_full"
    permission_denied = "permission_denied"
    dns_failure = "dns_failure"
    missing_binary = "missing_binary"
    unknown = "unknown"


class Evidence(BaseModel):
    ts: datetime
    source: str = Field(description="e.g. 'journal', 'dmesg', 'job-log'")
    line: str


class Diagnosis(BaseModel):
    kind: DiagnosisKind
    summary: str = Field(description="Plain-English cause, shown in alerts and the UI")
    evidence: list[Evidence] = []


class Host(BaseModel):
    id: str
    hostname: str
    agent_version: str
    last_seen: datetime
    online: bool
    clock_skew_s: float | None = Field(
        default=None,
        description="server_now - agent_sent_at at last heartbeat; |skew| > 300 means the "
                    "host clock is untrustworthy",
    )


class Job(BaseModel):
    id: str
    host_id: str
    name: str
    command: str
    schedule: str = Field(description="cron expression or systemd OnCalendar string")
    source: JobSource
    status: JobStatus
    last_run_at: datetime | None = None
    next_expected_at: datetime | None = None
    last_duration_s: float | None = None
    baseline_duration_s: float | None = Field(
        default=None, description="Median duration; UI flags drift when last >> baseline"
    )


class Run(BaseModel):
    id: str
    job_id: str
    status: RunStatus
    started_at: datetime
    finished_at: datetime | None = None
    duration_s: float | None = None
    exit_code: int | None = None
    diagnosis: Diagnosis | None = None
    log_tail: list[str] = Field(default=[], description="Already redacted agent-side")


class JobDetail(Job):
    runs: list[Run] = []


class FleetSummary(BaseModel):
    hosts_total: int
    hosts_offline: int
    jobs_total: int
    jobs_ok: int
    jobs_failing: int
    jobs_late: int


class Fleet(BaseModel):
    summary: FleetSummary
    hosts: list[Host]
    jobs: list[Job]


# ---- agent -> server (ingest) -------------------------------------------

class AdminLoginIn(BaseModel):
    """Dashboard login: the single admin password (JOBBEAT_ADMIN_PASSWORD)."""

    password: str = Field(description="Admin password configured on the server")


class HeartbeatIn(BaseModel):
    host_id: str
    hostname: str
    agent_version: str
    sent_at: datetime


class RunReportIn(BaseModel):
    host_id: str
    job_name: str
    command: str
    schedule: str
    source: JobSource
    started_at: datetime
    finished_at: datetime
    exit_code: int
    log_tail: list[str] = []
    run_id: str | None = Field(
        default=None,
        description="Agent-generated run ID; dedupe key on the server. If omitted, the "
                    "server derives a deterministic ID from host_id + job_name + started_at.",
    )
    host_events: list[Evidence] = Field(
        default=[],
        description="Host log lines around a failure (journal/dmesg/df). Agent contract: "
                    "collect events in the forensic window [started_at - 30s, "
                    "finished_at + 30s] and send only lines inside it.",
    )
