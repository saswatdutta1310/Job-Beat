"""Forensics v1 stub. Hermes: replace with journal/dmesg-driven detection.

Today it only maps a few signals so the pipeline works end to end.
"""
from __future__ import annotations

from datetime import UTC, datetime

from .models import Diagnosis, DiagnosisKind, Evidence


def diagnose(exit_code: int, log_tail: list[str]) -> Diagnosis | None:
    if exit_code == 0:
        return None
    now = datetime.now(UTC)
    joined = "\n".join(log_tail).lower()
    if exit_code == 137:
        return Diagnosis(
            kind=DiagnosisKind.oom,
            summary="Killed by SIGKILL (exit 137), most likely the OOM killer.",
            evidence=[Evidence(ts=now, source="exit-code", line="exit status 137")],
        )
    if "no space left on device" in joined:
        return Diagnosis(kind=DiagnosisKind.disk_full, summary="Disk is full on the host.")
    if "permission denied" in joined:
        return Diagnosis(kind=DiagnosisKind.permission_denied, summary="Permission denied.")
    if exit_code == 127:
        return Diagnosis(kind=DiagnosisKind.missing_binary, summary="Command not found.")
    return Diagnosis(kind=DiagnosisKind.unknown, summary=f"Exited with status {exit_code}.")
