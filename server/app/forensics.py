"""Forensics v1: map failure signals to a plain-English Diagnosis.

Agent contract (used by H6): when a run fails, the agent snapshots
journal/dmesg/df for the forensic window [run.started_at - 30s,
run.finished_at + 30s] and sends the matching lines as
RunReportIn.host_events (ts, source, line).

Diagnosis precedence: oom > disk_full > permission_denied >
missing_binary (exit 127) > unknown.
"""
from __future__ import annotations

import re
from datetime import UTC, datetime

from .models import Diagnosis, DiagnosisKind, Evidence

_OOM_RE = re.compile(r"Out of memory: Killed process (\d+) \(([^)]+)\)")
_ANON_RSS_RE = re.compile(r"anon-rss:(\d+)kB")
_DISK_FULL = "no space left on device"
_PERM_RE = re.compile(r"permission denied", re.IGNORECASE)
_PATH_RE = re.compile(r"(/[^\s:'\"]+)")
_MISSING_RE = re.compile(r"(\S+): command not found")
# df: "<fs> <blocks> <used> <avail> <use%> <mounted>" with the disk at 100%
_DF_FULL_RE = re.compile(r"^\S+\s+\d+\s+\d+\s+\d+\s+100%\s+(\S+)\s*$")


def _fallback_ts(started_at: datetime | None) -> datetime:
    return started_at or datetime.now(UTC)


def _candidate_lines(
    host_events: list[Evidence], log_tail: list[str], fallback_ts: datetime,
) -> list[Evidence]:
    """All lines to scan, host events first (they carry real timestamps)."""
    lines = list(host_events)
    lines += [Evidence(ts=fallback_ts, source="job-log", line=raw) for raw in log_tail]
    return lines


def diagnose(
    exit_code: int,
    log_tail: list[str],
    host_events: list[Evidence] | None = None,
    job_name: str | None = None,
    started_at: datetime | None = None,
) -> Diagnosis | None:
    """Map a failed run to its most probable cause, with evidence lines."""
    if exit_code == 0:
        return None
    prefix = f"{job_name} failed: " if job_name else ""
    ts0 = _fallback_ts(started_at)
    lines = _candidate_lines(list(host_events or []), list(log_tail), ts0)

    # ---- OOM ----
    for ev in lines:
        m = _OOM_RE.search(ev.line)
        if m:
            _pid, name = m.groups()
            rss = _ANON_RSS_RE.search(ev.line)
            summary = f"{prefix}killed by OOM at {ev.ts:%H:%M:%S}"
            if rss:
                gb = int(rss.group(1)) * 1024 / 1e9
                summary += f", RSS {gb:.1f} GB"
            summary += f" (process {name})"
            return Diagnosis(
                kind=DiagnosisKind.oom, summary=summary,
                evidence=[Evidence(ts=ev.ts, source=ev.source, line=ev.line)],
            )

    # ---- disk full ----
    for ev in lines:
        if _DISK_FULL in ev.line.lower():
            df_lines = [e for e in (host_events or []) if e.source == "df"]
            mount = None
            for d in df_lines:
                dm = _DF_FULL_RE.match(d.line.strip())
                if dm:
                    mount = dm.group(1)
                    break
            summary = f"{prefix}disk full"
            if mount:
                summary += f": {mount} at 100%"
            evidence = [Evidence(ts=ev.ts, source=ev.source, line=ev.line)]
            evidence += [Evidence(ts=d.ts, source=d.source, line=d.line) for d in df_lines]
            return Diagnosis(kind=DiagnosisKind.disk_full, summary=summary, evidence=evidence)

    # ---- permission denied ----
    for ev in lines:
        if _PERM_RE.search(ev.line):
            path = _PATH_RE.search(ev.line)
            summary = f"{prefix}permission denied"
            if path:
                summary += f" on {path.group(1)}"
            return Diagnosis(
                kind=DiagnosisKind.permission_denied, summary=summary,
                evidence=[Evidence(ts=ev.ts, source=ev.source, line=ev.line)],
            )

    # ---- missing binary ----
    if exit_code == 127:
        for ev in lines:
            m = _MISSING_RE.search(ev.line)
            if m:
                return Diagnosis(
                    kind=DiagnosisKind.missing_binary,
                    summary=f"{prefix}command not found: {m.group(1)}",
                    evidence=[Evidence(ts=ev.ts, source=ev.source, line=ev.line)],
                )
        return Diagnosis(
            kind=DiagnosisKind.missing_binary,
            summary=f"{prefix}command not found (exit 127)",
            evidence=[],
        )

    # ---- unknown ----
    return Diagnosis(
        kind=DiagnosisKind.unknown,
        summary=f"{prefix}exited with status {exit_code}",
        evidence=[],
    )
