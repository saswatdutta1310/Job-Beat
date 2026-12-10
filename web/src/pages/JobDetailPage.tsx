import { Link, useParams } from "react-router-dom";
import { useJob } from "../api/hooks";
import { ArrowLeftIcon } from "../components/Icons";
import { StatusBadge } from "../components/StatusBadge";

export function JobDetailPage() {
  const { id } = useParams<{ id: string }>();
  const jobId = id ? decodeURIComponent(id) : undefined;
  const { data, isLoading, isError, error } = useJob(jobId);

  return (
    <section aria-labelledby="job-heading">
      <Link to="/" className="breadcrumb">
        <ArrowLeftIcon />
        <span>Back to fleet</span>
      </Link>

      {isLoading && (
        <div className="panel panel-body" style={{ color: "var(--text-muted)" }}>
          Loading job <span className="mono">{jobId}</span>...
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
          Error loading job: {error instanceof Error ? error.message : String(error)}
        </div>
      )}

      {data && (
        <div style={{ display: "grid", gap: "1rem" }}>
          <div className="panel panel-body" style={{ display: "grid", gap: "0.75rem" }}>
            <div style={{ display: "flex", alignItems: "center", gap: "0.75rem", flexWrap: "wrap" }}>
              <StatusBadge status={data.status} />
              <h1 id="job-heading" style={{ fontSize: "1.375rem", fontWeight: 650 }}>
                {data.name}
              </h1>
              <span className="mono" style={{ fontSize: "0.8125rem", color: "var(--text-muted)" }}>
                {data.host_id} · {data.source}
              </span>
            </div>

            <div style={{ display: "flex", flexWrap: "wrap", gap: "1rem", fontSize: "0.8125rem" }}>
              <div>
                <span style={{ color: "var(--text-dim)" }}>Command: </span>
                <code className="mono">{data.command}</code>
              </div>
              <div>
                <span style={{ color: "var(--text-dim)" }}>Schedule: </span>
                <code className="mono">{data.schedule}</code>
              </div>
            </div>
          </div>

          <div className="panel">
            <div className="panel-header">
              <h2 className="panel-title">
                Runs (<span className="tabular">{data.runs?.length ?? 0}</span>)
              </h2>
            </div>
            <div className="panel-body">
              <pre className="code-block">{JSON.stringify(data, null, 2)}</pre>
            </div>
          </div>
        </div>
      )}
    </section>
  );
}
