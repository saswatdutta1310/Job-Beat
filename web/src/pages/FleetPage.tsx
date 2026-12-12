import { Fragment, useMemo, useState } from "react";
import { Link, useNavigate } from "react-router-dom";
import type { Host, Job, JobStatus } from "../api/client";
import { useFleet } from "../api/hooks";
import { EmptyFleetState } from "../components/EmptyFleetState";
import {
  AlertOctagonIcon,
  ClockAlertIcon,
  LayersIcon,
  SearchIcon,
  ServerIcon,
  XIcon,
} from "../components/Icons";
import {
  FreshnessIndicator,
  UnreachableBanner,
  useFailedSince,
} from "../components/QueryStatus";
import { FleetSkeleton } from "../components/Skeletons";
import { StatusBadge } from "../components/StatusBadge";
import { formatAbsoluteTime, formatDuration, formatRelativeTime } from "../utils/format";
import { useDocumentTitle } from "../utils/useDocumentTitle";
import { useNow } from "../utils/useNow";
import "./FleetPage.css";

type StatusFilter = "all" | JobStatus;

const STATUS_RANK: Record<JobStatus, number> = {
  failing: 0,
  late: 1,
  unknown: 2,
  ok: 3,
};

function compareJobs(a: Job, b: Job): number {
  const rankDiff = STATUS_RANK[a.status] - STATUS_RANK[b.status];
  if (rankDiff !== 0) {
    return rankDiff;
  }
  const nameDiff = a.name.localeCompare(b.name);
  if (nameDiff !== 0) {
    return nameDiff;
  }
  return a.host_id.localeCompare(b.host_id);
}

function compareHosts(a: Host, b: Host): number {
  if (a.online !== b.online) {
    return a.online ? 1 : -1;
  }
  return a.hostname.localeCompare(b.hostname);
}

function isDurationDrifting(job: Job): boolean {
  if (
    job.last_duration_s === null ||
    job.last_duration_s === undefined ||
    job.baseline_duration_s === null ||
    job.baseline_duration_s === undefined ||
    job.baseline_duration_s <= 0
  ) {
    return false;
  }
  return job.last_duration_s >= job.baseline_duration_s * 3 && job.last_duration_s >= 60;
}

export function FleetPage() {
  const navigate = useNavigate();
  const {
    data,
    isLoading,
    isError,
    isFetching,
    error,
    dataUpdatedAt,
    refetch,
  } = useFleet();
  const nowMs = useNow(1_000);
  const failedSince = useFailedSince(isError, dataUpdatedAt);

  const [search, setSearch] = useState("");
  const [statusFilter, setStatusFilter] = useState<StatusFilter>("all");
  const [groupByHost, setGroupByHost] = useState(false);

  const hostMap = useMemo(() => {
    const map = new Map<string, Host>();
    if (data) {
      for (const h of data.hosts) {
        map.set(h.id, h);
      }
    }
    return map;
  }, [data]);

  const jobCountsByHost = useMemo(() => {
    const counts = new Map<string, number>();
    if (data) {
      for (const job of data.jobs) {
        counts.set(job.host_id, (counts.get(job.host_id) ?? 0) + 1);
      }
    }
    return counts;
  }, [data]);

  const sortedHosts = useMemo(() => {
    if (!data) {
      return [];
    }
    return [...data.hosts].sort(compareHosts);
  }, [data]);

  const statusCounts = useMemo(() => {
    const counts: Record<StatusFilter, number> = {
      all: 0,
      failing: 0,
      late: 0,
      ok: 0,
      unknown: 0,
    };
    if (!data) {
      return counts;
    }
    counts.all = data.jobs.length;
    for (const job of data.jobs) {
      counts[job.status] += 1;
    }
    return counts;
  }, [data]);

  const filteredJobs = useMemo(() => {
    if (!data) {
      return [];
    }
    const q = search.trim().toLowerCase();
    return data.jobs
      .filter((job) => {
        if (statusFilter !== "all" && job.status !== statusFilter) {
          return false;
        }
        if (!q) {
          return true;
        }
        const host = hostMap.get(job.host_id);
        const hostname = host?.hostname ?? "";
        return (
          job.name.toLowerCase().includes(q) ||
          job.host_id.toLowerCase().includes(q) ||
          hostname.toLowerCase().includes(q) ||
          job.command.toLowerCase().includes(q) ||
          job.schedule.toLowerCase().includes(q)
        );
      })
      .sort(compareJobs);
  }, [data, hostMap, search, statusFilter]);

  const groupedJobs = useMemo(() => {
    if (!groupByHost) {
      return [];
    }
    const groups = new Map<string, Job[]>();
    for (const job of filteredJobs) {
      const list = groups.get(job.host_id) ?? [];
      list.push(job);
      groups.set(job.host_id, list);
    }

    return Array.from(groups.entries())
      .map(([hostId, jobs]) => {
        const host = hostMap.get(hostId);
        const worstRank = Math.min(...jobs.map((j) => STATUS_RANK[j.status]));
        return {
          hostId,
          hostname: host?.hostname ?? hostId,
          online: host?.online ?? true,
          worstRank,
          jobs,
        };
      })
      .sort((a, b) => {
        if (a.worstRank !== b.worstRank) {
          return a.worstRank - b.worstRank;
        }
        if (a.online !== b.online) {
          return a.online ? 1 : -1;
        }
        return a.hostname.localeCompare(b.hostname);
      });
  }, [filteredJobs, groupByHost, hostMap]);

  function openJob(jobId: string) {
    if (window.getSelection()?.toString()) {
      return;
    }
    navigate(`/jobs/${encodeURIComponent(jobId)}`);
  }

  function toggleStatusTile(target: JobStatus) {
    setStatusFilter((prev) => (prev === target ? "all" : target));
  }

  function renderJobRow(job: Job) {
    const host = hostMap.get(job.host_id);
    const hostname = host?.hostname ?? job.host_id;
    const hostOffline = host ? !host.online : false;
    const drifting = isDurationDrifting(job);
    const jobHref = `/jobs/${encodeURIComponent(job.id)}`;

    return (
      <tr
        key={job.id}
        className="job-row"
        data-status={job.status}
        onClick={() => openJob(job.id)}
      >
        <td className="job-td-status" data-label="Status">
          <StatusBadge status={job.status} />
        </td>
        <td className="job-td-main" data-label="Job">
          <div className="job-cell-main">
            <Link
              to={jobHref}
              className="job-link"
              onClick={(e) => e.stopPropagation()}
            >
              <span>{job.name}</span>
            </Link>
            <span className="job-command" title={job.command}>
              {job.command}
            </span>
          </div>
        </td>
        <td className="job-td-host" data-label="Host">
          <span className="job-host-cell">
            <span>{hostname}</span>
            {hostOffline && <span className="host-offline-pill">Offline</span>}
          </span>
        </td>
        <td className="job-td-schedule" data-label="Schedule">
          <code className="schedule-code">{job.schedule}</code>
        </td>
        <td className="job-td-lastrun" data-label="Last run">
          {job.last_run_at ? (
            <time
              className="time-relative tabular"
              dateTime={job.last_run_at}
              title={formatAbsoluteTime(job.last_run_at)}
            >
              {formatRelativeTime(job.last_run_at, nowMs)}
            </time>
          ) : (
            <span style={{ color: "var(--text-dim)" }}>Never</span>
          )}
        </td>
        <td className="job-td-duration col-right" data-label="Duration">
          <span className="duration-value">
            {formatDuration(job.last_duration_s)}
          </span>
          {drifting && (
            <span
              className="duration-drift-hint"
              title={`Baseline: ${formatDuration(job.baseline_duration_s)}`}
            >
              base {formatDuration(job.baseline_duration_s)}
            </span>
          )}
        </td>
      </tr>
    );
  }

  const summary = data?.summary;
  const hostsOnline = summary ? summary.hosts_total - summary.hosts_offline : 0;

  const pageTitle = useMemo(() => {
    if (!summary) {
      return "Fleet";
    }
    const alerts: string[] = [];
    if (summary.jobs_failing > 0) {
      alerts.push(`${summary.jobs_failing} failing`);
    }
    if (summary.jobs_late > 0) {
      alerts.push(`${summary.jobs_late} late`);
    }
    return alerts.length > 0 ? `Fleet (${alerts.join(", ")})` : "Fleet";
  }, [summary]);
  useDocumentTitle(pageTitle);

  return (
    <section className="fleet-page" aria-labelledby="fleet-heading">
      <div className="fleet-header">
        <div>
          <h1 id="fleet-heading" className="fleet-title">
            Fleet overview
          </h1>
          <p className="fleet-subtitle">
            Scheduled jobs and agent heartbeats across monitored hosts.
          </p>
        </div>

        <FreshnessIndicator
          dataUpdatedAt={dataUpdatedAt}
          isError={isError}
          isFetching={isFetching}
          failedSince={failedSince}
          nowMs={nowMs}
        />
      </div>

      {isError && (
        <UnreachableBanner
          error={error}
          onRetry={() => void refetch()}
          isFetching={isFetching}
          hasStaleData={Boolean(data)}
        />
      )}

      {isLoading && !data && <FleetSkeleton />}

      {data && data.hosts.length === 0 && <EmptyFleetState />}

      {data && data.hosts.length > 0 && summary && (
        <>
          {/* Summary Tiles */}
          <section className="summary-grid" aria-label="Fleet summary">
            <button
              type="button"
              className="summary-tile"
              data-tone={summary.jobs_failing > 0 ? "failing" : "quiet"}
              data-active={statusFilter === "failing"}
              aria-pressed={statusFilter === "failing"}
              aria-label={`Filter failing jobs: ${summary.jobs_failing} failing`}
              onClick={() => toggleStatusTile("failing")}
            >
              <div className="summary-tile-top">
                <span>Failing</span>
                <AlertOctagonIcon />
              </div>
              <div className="summary-tile-value tabular">{summary.jobs_failing}</div>
              <div className="summary-tile-meta">
                {summary.jobs_failing > 0 ? "Requires forensics" : "All jobs passing"}
              </div>
            </button>

            <button
              type="button"
              className="summary-tile"
              data-tone={summary.jobs_late > 0 ? "late" : "quiet"}
              data-active={statusFilter === "late"}
              aria-pressed={statusFilter === "late"}
              aria-label={`Filter late jobs: ${summary.jobs_late} late`}
              onClick={() => toggleStatusTile("late")}
            >
              <div className="summary-tile-top">
                <span>Late</span>
                <ClockAlertIcon />
              </div>
              <div className="summary-tile-value tabular">{summary.jobs_late}</div>
              <div className="summary-tile-meta">
                {summary.jobs_late > 0 ? "Missed dead-man window" : "On schedule"}
              </div>
            </button>

            <div
              className="summary-tile"
              data-tone={summary.hosts_offline > 0 ? "failing" : "quiet"}
            >
              <div className="summary-tile-top">
                <span>Offline hosts</span>
                <ServerIcon />
              </div>
              <div className="summary-tile-value tabular">{summary.hosts_offline}</div>
              <div className="summary-tile-meta">
                {summary.hosts_offline > 0
                  ? `${summary.hosts_offline} of ${summary.hosts_total} unreachable`
                  : "All hosts online"}
              </div>
            </div>

            <div className="summary-tile" data-tone="quiet">
              <div className="summary-tile-top">
                <span>Hosts</span>
                <ServerIcon />
              </div>
              <div className="summary-tile-value tabular">{summary.hosts_total}</div>
              <div className="summary-tile-meta">{hostsOnline} online</div>
            </div>

            <button
              type="button"
              className="summary-tile"
              data-tone="quiet"
              data-active={statusFilter === "all"}
              aria-pressed={statusFilter === "all"}
              aria-label={`Show all jobs: ${summary.jobs_total} total, ${summary.jobs_ok} OK`}
              onClick={() => setStatusFilter("all")}
            >
              <div className="summary-tile-top">
                <span>Jobs</span>
                <LayersIcon />
              </div>
              <div className="summary-tile-value tabular">{summary.jobs_total}</div>
              <div className="summary-tile-meta">{summary.jobs_ok} OK</div>
            </button>
          </section>

          {/* Hosts List */}
          <section className="panel" aria-labelledby="hosts-heading">
            <div className="panel-header">
              <h2 id="hosts-heading" className="panel-title">
                Hosts (<span className="tabular">{sortedHosts.length}</span>)
              </h2>
              <span className="mono" style={{ fontSize: "0.75rem", color: "var(--text-dim)" }}>
                {hostsOnline} online · {summary.hosts_offline} offline
              </span>
            </div>
            <div className="hosts-grid">
              {sortedHosts.map((host) => {
                const count = jobCountsByHost.get(host.id) ?? 0;
                const highSkew =
                  host.clock_skew_s !== null &&
                  host.clock_skew_s !== undefined &&
                  Math.abs(host.clock_skew_s) > 300;
                return (
                  <div
                    key={host.id}
                    className="host-card"
                    data-online={host.online}
                  >
                    <div className="host-card-top">
                      <div className="host-name-wrap">
                        <ServerIcon />
                        <span className="host-name" title={host.hostname}>
                          {host.hostname}
                        </span>
                      </div>
                      <div style={{ display: "inline-flex", alignItems: "center", gap: "0.35rem" }}>
                        {highSkew && (
                          <span
                            className="host-skew-pill"
                            title={`Clock skew: ${Math.round(host.clock_skew_s!)}s`}
                          >
                            Skew {formatDuration(Math.abs(host.clock_skew_s!))}
                          </span>
                        )}
                        <StatusBadge
                          status={host.online ? "online" : "offline"}
                          srPrefix="Host status"
                        />
                      </div>
                    </div>
                    <div className="host-card-meta">
                      <span>
                        Last seen{" "}
                        <time
                          className="host-last-seen tabular"
                          dateTime={host.last_seen}
                          title={formatAbsoluteTime(host.last_seen)}
                        >
                          {formatRelativeTime(host.last_seen, nowMs)}
                        </time>
                      </span>
                      <span className="mono tabular">
                        {count} {count === 1 ? "job" : "jobs"} · v{host.agent_version}
                      </span>
                    </div>
                  </div>
                );
              })}
            </div>
          </section>

          {/* Jobs Table */}
          <section className="panel" aria-labelledby="jobs-heading">
            <h2 id="jobs-heading" className="sr-only">
              Scheduled jobs
            </h2>
            <div className="jobs-toolbar">
              <div className="search-box">
                <span className="search-icon">
                  <SearchIcon />
                </span>
                <input
                  type="search"
                  className="search-input"
                  value={search}
                  onChange={(e) => setSearch(e.target.value)}
                  placeholder="Search jobs, hosts, commands..."
                  aria-label="Search jobs"
                />
                {search && (
                  <button
                    type="button"
                    className="search-clear"
                    onClick={() => setSearch("")}
                    aria-label="Clear search"
                  >
                    <XIcon />
                  </button>
                )}
              </div>

              <div className="toolbar-controls">
                <div className="filter-pills" role="group" aria-label="Filter by job status">
                  {(
                    [
                      ["all", "All"],
                      ["failing", "Failing"],
                      ["late", "Late"],
                      ["ok", "OK"],
                      ["unknown", "Unknown"],
                    ] as const
                  ).map(([value, label]) => (
                    <button
                      key={value}
                      type="button"
                      className="filter-pill"
                      aria-pressed={statusFilter === value}
                      onClick={() => setStatusFilter(value)}
                    >
                      <span>{label}</span>
                      <span className="filter-count">{statusCounts[value]}</span>
                    </button>
                  ))}
                </div>

                <button
                  type="button"
                  className="toggle-btn"
                  aria-pressed={groupByHost}
                  onClick={() => setGroupByHost((prev) => !prev)}
                >
                  <LayersIcon />
                  <span>Group by host</span>
                </button>
              </div>
            </div>

            {filteredJobs.length === 0 ? (
              <div className="filtered-empty">
                <p>No jobs match the current filters.</p>
                <button
                  type="button"
                  className="btn-secondary"
                  onClick={() => {
                    setSearch("");
                    setStatusFilter("all");
                  }}
                >
                  Clear filters
                </button>
              </div>
            ) : (
              <div className="table-wrap">
                <table className="jobs-table">
                  <thead>
                    <tr>
                      <th scope="col">Status</th>
                      <th scope="col">Job</th>
                      <th scope="col">Host</th>
                      <th scope="col">Schedule</th>
                      <th scope="col">Last run</th>
                      <th scope="col" className="col-right">
                        Last duration
                      </th>
                    </tr>
                  </thead>
                  <tbody>
                    {groupByHost
                      ? groupedJobs.map((group) => (
                          <Fragment key={group.hostId}>
                            <tr className="host-group-row">
                              <td colSpan={6}>
                                <div className="host-group-header">
                                  <div className="host-group-title">
                                    <ServerIcon />
                                    <span>{group.hostname}</span>
                                    <StatusBadge
                                      status={group.online ? "online" : "offline"}
                                    />
                                  </div>
                                  <span
                                    className="mono tabular"
                                    style={{ fontSize: "0.75rem", color: "var(--text-dim)" }}
                                  >
                                    {group.jobs.length}{" "}
                                    {group.jobs.length === 1 ? "job" : "jobs"}
                                  </span>
                                </div>
                              </td>
                            </tr>
                            {group.jobs.map(renderJobRow)}
                          </Fragment>
                        ))
                      : filteredJobs.map(renderJobRow)}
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
