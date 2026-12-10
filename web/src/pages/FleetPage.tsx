import { Link } from "react-router-dom";
import { useFleet } from "../api/hooks";
import { StatusBadge } from "../components/StatusBadge";

export function FleetPage() {
  const { data, isLoading, isError, error } = useFleet();

  return (
    <section aria-labelledby="fleet-heading">
      <div style={{ marginBottom: "1.25rem" }}>
        <h1 id="fleet-heading" style={{ fontSize: "1.375rem", fontWeight: 650 }}>
          Fleet overview
        </h1>
        <p style={{ color: "var(--text-muted)", fontSize: "0.875rem", marginTop: "0.25rem" }}>
          Monitored hosts and scheduled jobs across your fleet.
        </p>
      </div>

      {isLoading && (
        <div className="panel panel-body" style={{ color: "var(--text-muted)" }}>
          Loading fleet...
        </div>
      )}

      {isError && (
        <div
          role="alert"
          className="panel panel-body"
          style={{
            borderColor: "var(--status-failing-border)",
            background: "var(--status-failing-bg)",
            color: "var(--status-failing)",
          }}
        >
          Error loading fleet: {error instanceof Error ? error.message : String(error)}
        </div>
      )}

      {data && (
        <div style={{ display: "grid", gap: "1rem" }}>
          <div className="panel">
            <div className="panel-header">
              <h2 className="panel-title">
                Jobs (<span className="tabular">{data.jobs.length}</span>)
              </h2>
              <span className="mono" style={{ fontSize: "0.75rem", color: "var(--text-muted)" }}>
                {data.summary.hosts_total} hosts · {data.summary.jobs_failing} failing ·{" "}
                {data.summary.jobs_late} late
              </span>
            </div>
            <div className="panel-body" style={{ display: "grid", gap: "0.5rem" }}>
              {data.jobs.map((job) => (
                <Link
                  key={job.id}
                  to={`/jobs/${encodeURIComponent(job.id)}`}
                  style={{
                    display: "flex",
                    alignItems: "center",
                    justifyContent: "space-between",
                    gap: "1rem",
                    padding: "0.65rem 0.75rem",
                    borderRadius: "var(--radius-sm)",
                    border: "1px solid var(--border)",
                    background: "var(--surface-raised)",
                    textDecoration: "none",
                  }}
                >
                  <div style={{ display: "flex", alignItems: "center", gap: "0.75rem", minWidth: 0 }}>
                    <StatusBadge status={job.status} />
                    <span style={{ fontWeight: 600 }}>{job.name}</span>
                    <span className="mono" style={{ fontSize: "0.8125rem", color: "var(--text-muted)" }}>
                      {job.host_id}
                    </span>
                  </div>
                  <span className="mono" style={{ fontSize: "0.75rem", color: "var(--text-dim)" }}>
                    {job.schedule}
                  </span>
                </Link>
              ))}
            </div>
          </div>

          <details className="panel">
            <summary
              className="panel-header"
              style={{ cursor: "pointer", fontSize: "0.8125rem", color: "var(--text-muted)" }}
            >
              Raw fleet payload
            </summary>
            <div className="panel-body">
              <pre className="code-block">{JSON.stringify(data, null, 2)}</pre>
            </div>
          </details>
        </div>
      )}
    </section>
  );
}
