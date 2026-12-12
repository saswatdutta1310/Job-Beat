import { useMemo, useState } from "react";
import { Link, useParams } from "react-router-dom";
import type { DiagnosisKind, Run } from "../api/client";
import { ApiError } from "../api/client";
import { useFleet, useJob } from "../api/hooks";
import { DurationSparkline } from "../components/DurationSparkline";
import { ForensicsPanel } from "../components/ForensicsPanel";
import {
  AlertOctagonIcon,
  ArrowLeftIcon,
  ClockAlertIcon,
  ServerIcon,
} from "../components/Icons";
import {
  FreshnessIndicator,
  UnreachableBanner,
  useFailedSince,
} from "../components/QueryStatus";
import { JobDetailSkeleton } from "../components/Skeletons";
import { StatusBadge } from "../components/StatusBadge";
import {
  formatAbsoluteTime,
  formatDuration,
  formatRelativeTime,
} from "../utils/format";
import { useDocumentTitle } from "../utils/useDocumentTitle";
import { useNow } from "../utils/useNow";
import "./JobDetailPage.css";

const STATUS_TITLE_LABELS: Record<string, string> = {
  ok: "OK",
  failing: "Failing",
  late: "Late",
  unknown: "Unknown",
};

const DIAGNOSIS_LABELS: Record<DiagnosisKind, string> = {
  oom: "OOM",
  disk_full: "Disk full",
  permission_denied: "Permission",
  dns_failure: "DNS",
  missing_binary: "Missing bin",
  unknown: "Diagnosis",
};

function formatRatio(ratio: number): string {
  if (Math.abs(ratio - Math.round(ratio)) < 0.05) {
    return `${Math.round(ratio)}×`;
  }
  return `${ratio.toFixed(1)}×`;
}

export function JobDetailPage() {
  const { id } = useParams<{ id: string }>();
  const jobId = id ? decodeURIComponent(id) : undefined;
  const {
    data,
    isLoading,
    isError,
    isFetching,
    error,
    dataUpdatedAt,
    refetch,
  } = useJob(jobId);
  const { data: fleet } = useFleet();
  const nowMs = useNow(1_000);

  const [userSelectedRunId, setUserSelectedRunId] = useState<string | null>(null);
  const isNotFound = isError && error instanceof ApiError && error.status === 404;
  const failedSince = useFailedSince(isError && !isNotFound, dataUpdatedAt);

  const hostInfo = useMemo(() => {
    if (!data || !fleet) {
      return undefined;
    }
    return fleet.hosts.find((h) => h.id === data.host_id);
  }, [data, fleet]);

  const runs = useMemo(() => data?.runs ?? [], [data?.runs]);

  const selectedRun: Run | undefined = useMemo(() => {
    if (runs.length === 0) {
      return undefined;
    }
    if (userSelectedRunId) {
      const match = runs.find((r) => r.id === userSelectedRunId);
      if (match) {
        return match;
      }
    }
    return (
      runs.find((r) => r.diagnosis !== null && r.diagnosis !== undefined) ??
      runs.find((r) => r.status === "failed") ??
      runs[0]
    );
  }, [runs, userSelectedRunId]);

  const hasBaseline =
    data?.last_duration_s !== null &&
    data?.last_duration_s !== undefined &&
    data?.baseline_duration_s !== null &&
    data?.baseline_duration_s !== undefined &&
    data.baseline_duration_s > 0;

  const driftRatio = hasBaseline
    ? data!.last_duration_s! / data!.baseline_duration_s!
    : null;
  const isDrift = driftRatio !== null && driftRatio > 3;

  const pageTitle = data
    ? `${data.name} (${STATUS_TITLE_LABELS[data.status] ?? data.status})`
    : isNotFound
      ? "Job not found"
      : "Job detail";
  useDocumentTitle(pageTitle);

  return (
    <section className="job-detail-page" aria-labelledby="job-heading">
      <div className="job-topbar-row">
        <Link to="/" className="breadcrumb" style={{ marginBottom: 0 }}>
          <ArrowLeftIcon />
          <span>Back to fleet</span>
        </Link>

        {!isNotFound && (
          <FreshnessIndicator
            dataUpdatedAt={dataUpdatedAt}
            isError={isError}
            isFetching={isFetching}
            failedSince={failedSince}
            nowMs={nowMs}
          />
        )}
      </div>

      {isError && !isNotFound && (
        <UnreachableBanner
          error={error}
          onRetry={() => void refetch()}
          isFetching={isFetching}
          hasStaleData={Boolean(data)}
        />
      )}

      {isLoading && !data && <JobDetailSkeleton />}

      {isNotFound && (
        <div className="panel panel-body not-found-panel" role="status">
          <h1 id="job-heading" style={{ fontSize: "1.25rem", fontWeight: 650 }}>
            Job not found
          </h1>
          <p style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
            No scheduled job matching{" "}
            <code className="meta-code">{jobId}</code> exists in the current fleet.
            It may have been removed or the agent has not reported it yet.
          </p>
          <div>
            <Link to="/" className="btn-primary">
              <ArrowLeftIcon />
              <span>Return to fleet</span>
            </Link>
          </div>
        </div>
      )}

      {data && (
        <>
          {/* Header Panel */}
          <div className="panel panel-body job-header-panel">
            <div className="job-header-top">
              <div className="job-title-group">
                <div className="job-title-row">
                  <StatusBadge status={data.status} />
                  <h1 id="job-heading" className="job-title">
                    {data.name}
                  </h1>
                  <span className="job-source-pill">{data.source}</span>
                </div>

                <div className="job-host-meta">
                  <ServerIcon />
                  <span className="mono">{hostInfo?.hostname ?? data.host_id}</span>
                  {hostInfo && !hostInfo.online && (
                    <StatusBadge status="offline" label="Host offline" />
                  )}
                </div>
              </div>
            </div>

            <div className="job-meta-grid">
              <div className="meta-item">
                <span className="meta-label">Command</span>
                <code className="meta-code" title={data.command}>
                  {data.command}
                </code>
              </div>

              <div className="meta-item">
                <span className="meta-label">Schedule</span>
                <code className="meta-code">{data.schedule}</code>
              </div>

              <div className="meta-item">
                <span className="meta-label">Last run</span>
                <span className="meta-value tabular">
                  {data.last_run_at ? (
                    <time
                      className="time-relative"
                      dateTime={data.last_run_at}
                      title={formatAbsoluteTime(data.last_run_at)}
                    >
                      {formatRelativeTime(data.last_run_at, nowMs)}
                    </time>
                  ) : (
                    <span style={{ color: "var(--text-dim)" }}>Never</span>
                  )}
                </span>
              </div>

              <div className="meta-item">
                <span className="meta-label">Next expected run</span>
                <span className="meta-value tabular">
                  {data.next_expected_at ? (
                    <time
                      className="time-relative"
                      dateTime={data.next_expected_at}
                      title={formatAbsoluteTime(data.next_expected_at)}
                    >
                      {formatRelativeTime(data.next_expected_at, nowMs)}
                    </time>
                  ) : (
                    <span style={{ color: "var(--text-dim)" }}>Not scheduled</span>
                  )}
                </span>
              </div>
            </div>
          </div>

          {/* Hero Forensics first when the selected run failed or has a diagnosis */}
          {selectedRun &&
            (selectedRun.status === "failed" || Boolean(selectedRun.diagnosis)) && (
              <ForensicsPanel run={selectedRun} nowMs={nowMs} />
            )}

          {/* Duration & Drift Panel */}
          <section className="panel" aria-labelledby="duration-heading">
            <div className="panel-header">
              <h2 id="duration-heading" className="panel-title">
                Duration &amp; baseline
              </h2>
              {isDrift && driftRatio !== null && (
                <span className="status-badge" data-status="late">
                  <ClockAlertIcon />
                  <span>{formatRatio(driftRatio)} drift</span>
                </span>
              )}
            </div>
            <div className="panel-body duration-panel-body">
              <div className="duration-metrics">
                <div className="duration-pair">
                  <div className="duration-stat" data-drift={isDrift}>
                    <span className="duration-stat-label">Last duration</span>
                    <span className="duration-stat-val">
                      {formatDuration(data.last_duration_s)}
                    </span>
                  </div>
                  <div className="duration-stat">
                    <span className="duration-stat-label">Baseline (median)</span>
                    <span className="duration-stat-val">
                      {formatDuration(data.baseline_duration_s)}
                    </span>
                  </div>
                </div>

                {isDrift && driftRatio !== null ? (
                  <div className="drift-alert" role="status">
                    <ClockAlertIcon style={{ flexShrink: 0, marginTop: "2px" }} />
                    <span>
                      Duration drift: {formatDuration(data.last_duration_s)} vs{" "}
                      {formatDuration(data.baseline_duration_s)} baseline (
                      {formatRatio(driftRatio)} slower)
                    </span>
                  </div>
                ) : hasBaseline ? (
                  <p className="drift-ok">
                    Running within expected baseline range (
                    {formatRatio(driftRatio!)} of median).
                  </p>
                ) : (
                  <p className="drift-ok">
                    Baseline will stabilize once more completed runs are recorded.
                  </p>
                )}
              </div>

              <DurationSparkline
                runs={runs}
                baselineSeconds={data.baseline_duration_s}
                selectedRunId={selectedRun?.id}
                onSelectRun={(runId) => setUserSelectedRunId(runId)}
              />
            </div>
          </section>

          {/* Calm Selected Run Panel when healthy/non-diagnosed */}
          {selectedRun &&
            selectedRun.status !== "failed" &&
            !selectedRun.diagnosis && (
              <ForensicsPanel run={selectedRun} nowMs={nowMs} />
            )}

          {/* Run History Table */}
          <section className="panel" aria-labelledby="runs-heading">
            <div className="panel-header">
              <h2 id="runs-heading" className="panel-title">
                Run history (<span className="tabular">{runs.length}</span>)
              </h2>
              <span className="mono" style={{ fontSize: "0.75rem", color: "var(--text-dim)" }}>
                Click a run to inspect
              </span>
            </div>

            {runs.length === 0 ? (
              <div className="panel-body" style={{ color: "var(--text-muted)", fontSize: "0.875rem" }}>
                No runs recorded for this job yet.
              </div>
            ) : (
              <div className="table-wrap">
                <table className="runs-table">
                  <thead>
                    <tr>
                      <th scope="col">Status</th>
                      <th scope="col">Started</th>
                      <th scope="col">Duration</th>
                      <th scope="col">Exit code</th>
                      <th scope="col">Diagnosis</th>
                    </tr>
                  </thead>
                  <tbody>
                    {runs.map((run) => {
                      const isSelected = selectedRun?.id === run.id;
                      const runDrifting =
                        run.duration_s !== null &&
                        run.duration_s !== undefined &&
                        data.baseline_duration_s !== null &&
                        data.baseline_duration_s !== undefined &&
                        data.baseline_duration_s > 0 &&
                        run.duration_s > data.baseline_duration_s * 3;
                      return (
                        <tr
                          key={run.id}
                          className="run-row"
                          data-status={run.status}
                          aria-selected={isSelected}
                          onClick={() => setUserSelectedRunId(run.id)}
                        >
                          <td className="run-td-status" data-label="Status">
                            <button
                              type="button"
                              className="run-select-btn"
                              aria-pressed={isSelected}
                              aria-label={`Inspect ${run.status} run from ${formatAbsoluteTime(run.started_at)} (${formatDuration(run.duration_s)})`}
                              onClick={(e) => {
                                e.stopPropagation();
                                setUserSelectedRunId(run.id);
                              }}
                            >
                              <StatusBadge status={run.status} />
                            </button>
                          </td>
                          <td className="run-td-started" data-label="Started">
                            <time
                              className="time-relative tabular"
                              dateTime={run.started_at}
                              title={formatAbsoluteTime(run.started_at)}
                            >
                              {formatRelativeTime(run.started_at, nowMs)}
                            </time>
                          </td>
                          <td className="run-td-duration" data-label="Duration">
                            <span className="duration-value">
                              {formatDuration(run.duration_s)}
                            </span>
                            {runDrifting && (
                              <span className="duration-drift-hint">
                                {formatRatio(run.duration_s! / data.baseline_duration_s!)}
                              </span>
                            )}
                          </td>
                          <td className="run-td-exit" data-label="Exit">
                            <code
                              className="exit-code"
                              data-nonzero={
                                run.exit_code !== null &&
                                run.exit_code !== undefined &&
                                run.exit_code !== 0
                              }
                            >
                              {run.exit_code ?? "—"}
                            </code>
                          </td>
                          <td className="run-td-diagnosis" data-label="Diagnosis">
                            {run.diagnosis ? (
                              <div className="run-diagnosis-cell">
                                <span className="diagnosis-marker">
                                  <AlertOctagonIcon />
                                  <span>{DIAGNOSIS_LABELS[run.diagnosis.kind]}</span>
                                </span>
                                <span className="diagnosis-summary-snippet">
                                  {run.diagnosis.summary}
                                </span>
                              </div>
                            ) : (
                              <span style={{ color: "var(--text-dim)" }}>—</span>
                            )}
                          </td>
                        </tr>
                      );
                    })}
                  </tbody>
                </table>
              </div>
            )}
          </section>
        </>
      )}
    </section>
  );
}
