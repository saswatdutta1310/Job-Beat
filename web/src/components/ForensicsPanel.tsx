import { useEffect, useState } from "react";
import type { DiagnosisKind, Evidence, Run } from "../api/client";
import {
  formatAbsoluteTime,
  formatClockTime,
  formatDuration,
  formatRelativeTime,
} from "../utils/format";
import {
  AlertOctagonIcon,
  CheckCircleIcon,
  ClockAlertIcon,
  CopyIcon,
  TerminalIcon,
} from "./Icons";
import { StatusBadge } from "./StatusBadge";
import "./ForensicsPanel.css";

interface ForensicsPanelProps {
  run: Run;
  nowMs: number;
}

const KIND_LABELS: Record<DiagnosisKind, string> = {
  oom: "OOM killed",
  disk_full: "Disk full",
  permission_denied: "Permission denied",
  dns_failure: "DNS failure",
  missing_binary: "Missing binary",
  unknown: "Failure",
};

const SIGNAL_PHRASES = [
  "killed",
  "out of memory",
  "oom",
  "no space left",
  "permission denied",
  "command not found",
  "not found",
  "connection refused",
  "name or service not known",
  "temporary failure in name resolution",
];

function doesLogLineMatchEvidence(logLine: string, evidence: Evidence[]): boolean {
  if (evidence.length === 0) {
    return false;
  }
  const lineNorm = logLine.trim().toLowerCase();
  if (!lineNorm) {
    return false;
  }

  for (const ev of evidence) {
    const evNorm = ev.line.trim().toLowerCase();
    if (!evNorm) {
      continue;
    }
    if (evNorm === lineNorm) {
      return true;
    }
    if (lineNorm.length >= 4 && evNorm.includes(lineNorm)) {
      return true;
    }
    if (evNorm.length >= 4 && lineNorm.includes(evNorm)) {
      return true;
    }
    for (const phrase of SIGNAL_PHRASES) {
      if (lineNorm.includes(phrase) && evNorm.includes(phrase)) {
        return true;
      }
    }
  }
  return false;
}

async function copyText(text: string): Promise<boolean> {
  if (navigator.clipboard && window.isSecureContext) {
    try {
      await navigator.clipboard.writeText(text);
      return true;
    } catch {
      // Fall through to legacy textarea fallback.
    }
  }

  try {
    const el = document.createElement("textarea");
    el.value = text;
    el.setAttribute("readonly", "");
    el.style.position = "fixed";
    el.style.opacity = "0";
    document.body.appendChild(el);
    el.select();
    const ok = document.execCommand("copy");
    document.body.removeChild(el);
    return ok;
  } catch {
    return false;
  }
}

export function ForensicsPanel({ run, nowMs }: ForensicsPanelProps) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    setCopied(false);
  }, [run.id]);

  useEffect(() => {
    if (!copied) {
      return;
    }
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  const evidence = run.diagnosis?.evidence ?? [];
  const logTail = run.log_tail ?? [];
  const isFailureOrDiagnosed = run.status === "failed" || Boolean(run.diagnosis);

  async function handleCopyLog() {
    if (logTail.length === 0) {
      return;
    }
    const ok = await copyText(logTail.join("\n"));
    if (ok) {
      setCopied(true);
    }
  }

  const logSection = (
    <div className="forensics-section">
      <div className="forensics-section-header">
        <div className="forensics-section-title">
          <TerminalIcon />
          <span>Log tail</span>
          <span className="forensics-count-pill">{logTail.length}</span>
        </div>

        <div className="log-viewer-actions">
          <span className="log-redacted-note">redacted agent-side</span>
          <button
            type="button"
            className="copy-btn"
            data-copied={copied}
            onClick={handleCopyLog}
            aria-label="Copy log tail"
          >
            {copied ? <CheckCircleIcon /> : <CopyIcon />}
            <span>{copied ? "Copied" : "Copy"}</span>
          </button>
        </div>
      </div>

      <div className="log-viewer" role="region" aria-label="Redacted log tail output">
        <div className="log-lines">
          {logTail.map((line, index) => {
            const matched = doesLogLineMatchEvidence(line, evidence);
            return (
              <div
                key={`${run.id}-line-${index}`}
                className="log-line"
                data-match={matched}
              >
                <span className="log-line-num" aria-hidden="true">
                  {index + 1}
                </span>
                <span className="log-line-text">
                  {line || " "}
                  {matched && <span className="log-match-tag">evidence</span>}
                </span>
              </div>
            );
          })}
        </div>
      </div>
    </div>
  );

  /* Calm, simple view for healthy / non-diagnosed runs */
  if (!isFailureOrDiagnosed) {
    const isMissed = run.status === "missed";
    const calmMessage =
      run.status === "success"
        ? "Run completed cleanly with no errors."
        : isMissed
          ? "Scheduled run missed its dead-man window."
          : "Run is currently executing.";

    return (
      <section
        className="forensics-card"
        data-variant={isMissed ? "missed" : "calm"}
        aria-label="Run inspection"
      >
        <div className="calm-run-header">
          <div className="calm-run-main">
            <StatusBadge status={run.status} />
            <span className="calm-run-summary">{calmMessage}</span>
          </div>

          <div className="calm-run-meta tabular">
            <time
              dateTime={run.started_at}
              title={formatAbsoluteTime(run.started_at)}
              className="time-relative"
            >
              {formatRelativeTime(run.started_at, nowMs)}
            </time>
            <span>duration {formatDuration(run.duration_s)}</span>
            {run.exit_code !== null && run.exit_code !== undefined && (
              <span>exit {run.exit_code}</span>
            )}
            <span style={{ color: "var(--text-dim)" }}>{run.id}</span>
          </div>
        </div>

        {logTail.length > 0 && logSection}
      </section>
    );
  }

  /* Hero Failure Forensics View */
  const diagnosis = run.diagnosis;
  const headline = diagnosis
    ? diagnosis.summary
    : `Run failed with exit code ${run.exit_code ?? "unknown"}`;

  return (
    <section
      className="forensics-card"
      data-variant="alert"
      aria-label="Failure forensics"
    >
      <div className="forensics-hero">
        <div className="forensics-hero-top">
          <div className="forensics-kind-group">
            {diagnosis ? (
              <span className="diagnosis-kind-badge">
                <AlertOctagonIcon />
                <span>{KIND_LABELS[diagnosis.kind]}</span>
              </span>
            ) : (
              <StatusBadge status={run.status} />
            )}
          </div>

          <div className="forensics-timing tabular">
            <span>
              Started{" "}
              <time
                dateTime={run.started_at}
                title={formatAbsoluteTime(run.started_at)}
                className="time-relative"
              >
                {formatRelativeTime(run.started_at, nowMs)}
              </time>
            </span>
            {run.duration_s !== null && run.duration_s !== undefined && (
              <>
                <span aria-hidden="true">·</span>
                <span>Duration {formatDuration(run.duration_s)}</span>
              </>
            )}
          </div>
        </div>

        <h2 className="forensics-headline">{headline}</h2>

        <div className="forensics-submeta tabular">
          {run.exit_code !== null && run.exit_code !== undefined && (
            <span className="forensics-exit-pill">exit code {run.exit_code}</span>
          )}
          <span>run {run.id}</span>
          <span className="forensics-submeta-dot" aria-hidden="true">
            ·
          </span>
          <span>{formatAbsoluteTime(run.started_at)}</span>
        </div>
      </div>

      {/* Evidence Lines */}
      <div className="forensics-section">
        <div className="forensics-section-header">
          <div className="forensics-section-title">
            <ClockAlertIcon />
            <span>Evidence</span>
            <span className="forensics-count-pill">{evidence.length}</span>
          </div>
        </div>

        {evidence.length > 0 ? (
          <ul className="evidence-list">
            {evidence.map((ev, index) => (
              <li key={`${run.id}-ev-${index}`} className="evidence-item">
                <time
                  className="evidence-ts"
                  dateTime={ev.ts}
                  title={formatAbsoluteTime(ev.ts)}
                >
                  {formatClockTime(ev.ts)}
                </time>
                <span className="evidence-source">{ev.source}</span>
                <code className="evidence-line">{ev.line}</code>
              </li>
            ))}
          </ul>
        ) : (
          <p style={{ color: "var(--text-muted)", fontSize: "0.8125rem" }}>
            No kernel or journal evidence lines were attached to this failure.
          </p>
        )}
      </div>

      {/* Log Tail Viewer */}
      {logTail.length > 0 ? (
        logSection
      ) : (
        <div className="forensics-section">
          <div className="forensics-section-header">
            <div className="forensics-section-title">
              <TerminalIcon />
              <span>Log tail</span>
              <span className="forensics-count-pill">0</span>
            </div>
          </div>
          <p style={{ color: "var(--text-muted)", fontSize: "0.8125rem" }}>
            No log output was captured for this run.
          </p>
        </div>
      )}
    </section>
  );
}
