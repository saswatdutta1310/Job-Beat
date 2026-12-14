import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { useSetup } from "../api/hooks";
import { CheckCircleIcon, CopyIcon } from "../components/Icons";
import { UnreachableBanner } from "../components/QueryStatus";
import { copyText } from "../utils/clipboard";
import { useDocumentTitle } from "../utils/useDocumentTitle";
import "./AddHostPage.css";

function defaultServerUrl(): string {
  if (typeof window !== "undefined" && window.location?.origin) {
    return window.location.origin;
  }
  return "http://localhost:8000";
}

function CommandBlock({ label, command }: { label: string; command: string }) {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) {
      return;
    }
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  async function handleCopy() {
    const ok = await copyText(command);
    if (ok) {
      setCopied(true);
    }
  }

  return (
    <div className="cmd-card">
      <div className="cmd-card-header">
        <span className="cmd-card-label">{label}</span>
        <button
          type="button"
          className="copy-btn"
          data-copied={copied}
          onClick={handleCopy}
          aria-label={`Copy ${label}`}
        >
          {copied ? <CheckCircleIcon /> : <CopyIcon />}
          <span>{copied ? "Copied" : "Copy"}</span>
        </button>
      </div>
      <pre className="cmd-card-code">{command}</pre>
    </div>
  );
}

function escapeTomlString(value: string): string {
  return value.replace(/\\/g, "\\\\").replace(/"/g, '\\"');
}

export function AddHostPage() {
  useDocumentTitle("Add a host");
  const { data: setup, isPending, isFetching, error, refetch } = useSetup();
  const [serverUrl, setServerUrl] = useState(defaultServerUrl);

  const cleanUrl = (serverUrl.trim() || defaultServerUrl()).replace(/\/+$/, "");

  const tokenValue = setup?.token ?? (setup?.token_configured ? "<your-JOBBEAT_TOKEN>" : null);
  const tomlLines = [`server_url = "${escapeTomlString(cleanUrl)}"`];
  if (tokenValue !== null) {
    tomlLines.push(`token = "${escapeTomlString(tokenValue)}"`);
  }

  const configCommand = [
    "mkdir -p ~/.config/jobbeat && cat > ~/.config/jobbeat/agent.toml <<'EOF'",
    ...tomlLines,
    "EOF",
    ...(tokenValue !== null ? ["chmod 600 ~/.config/jobbeat/agent.toml"] : []),
  ].join("\n");

  const buildCommand = [
    "cargo build --release --manifest-path agent/Cargo.toml",
    "sudo install -m 0755 agent/target/release/jobbeat-agent /usr/local/bin/jobbeat-agent",
  ].join("\n");

  const doctorCommand = "jobbeat-agent doctor";
  const daemonCommand = "jobbeat-agent daemon";
  const wrapTestCommand =
    "jobbeat-agent run --name hello-job --schedule '* * * * *' -- echo 'hello from jobbeat'";
  const discoverCommand = "jobbeat-agent";

  return (
    <div className="add-host-page">
      <header className="add-host-header">
        <div>
          <h1 className="add-host-title">Add a host</h1>
          <p className="add-host-subtitle">
            Connect a Linux host to this Jobbeat server using the Rust agent.
          </p>
        </div>
        <Link to="/" className="nav-link" style={{ borderColor: "var(--border)" }}>
          Back to fleet
        </Link>
      </header>

      {isPending && (
        <div className="panel panel-body" aria-live="polite">
          Loading server setup...
        </div>
      )}
      {Boolean(error) && (
        <UnreachableBanner
          error={error}
          onRetry={() => void refetch()}
          isFetching={isFetching}
          hasStaleData={Boolean(setup)}
        />
      )}

      {setup && (
        <>
          <section className="panel add-host-config" aria-label="Agent configuration">
            <div className="add-host-field">
              <label htmlFor="server-url-input" className="add-host-label">
                Server URL (reachable from the host)
              </label>
              <input
                id="server-url-input"
                type="url"
                className="add-host-input"
                value={serverUrl}
                onChange={(e) => setServerUrl(e.target.value)}
                placeholder="http://localhost:8000"
              />
              <p className="add-host-hint">
                Defaults to this browser&apos;s origin. Change it if remote hosts reach this server at a different hostname or IP.
              </p>
            </div>

            {setup.token_configured && !setup.token && (
              <p className="add-host-notice" role="status">
                Ingest token is configured on the server (<code className="mono">JOBBEAT_TOKEN</code>), but hidden because dashboard login is disabled. Set <code className="mono">JOBBEAT_ADMIN_PASSWORD</code> to reveal it here, or replace <code className="mono">&lt;your-JOBBEAT_TOKEN&gt;</code> below.
              </p>
            )}

            {!setup.token_configured && (
              <p className="add-host-notice" role="status">
                Ingest authentication is open (<code className="mono">JOBBEAT_TOKEN</code> is not set on the server).
              </p>
            )}
          </section>

          <div className="add-host-steps">
            <section className="panel add-host-step">
              <div className="step-heading">
                <span className="step-num">1</span>
                <h2 className="step-title">Build or copy jobbeat-agent onto the host</h2>
              </div>
              <p className="step-desc">
                Build the release binary from this repository (or copy the static <code className="mono">jobbeat-agent</code> binary from CI artifacts onto <code className="mono">PATH</code>).
              </p>
              <CommandBlock label="Build from source" command={buildCommand} />
            </section>

            <section className="panel add-host-step">
              <div className="step-heading">
                <span className="step-num">2</span>
                <h2 className="step-title">Write agent config</h2>
              </div>
              <p className="step-desc">
                Save the server URL{tokenValue !== null ? " and ingest token" : ""} to <code className="mono">~/.config/jobbeat/agent.toml</code> (or <code className="mono">/etc/jobbeat/agent.toml</code> for system-wide cron).
              </p>
              <CommandBlock label="~/.config/jobbeat/agent.toml" command={configCommand} />
            </section>

            <section className="panel add-host-step">
              <div className="step-heading">
                <span className="step-num">3</span>
                <h2 className="step-title">Run doctor checks</h2>
              </div>
              <p className="step-desc">
                Verify server connectivity, clock skew, ingest token validity, and cron/systemd discovery before starting the daemon.
              </p>
              <CommandBlock label="Sanity check" command={doctorCommand} />
            </section>

            <section className="panel add-host-step">
              <div className="step-heading">
                <span className="step-num">4</span>
                <h2 className="step-title">Start the daemon and wrap a job</h2>
              </div>
              <p className="step-desc">
                Keep <code className="mono">jobbeat-agent daemon</code> running to send heartbeats and deliver spooled job reports. Then wrap a cron command with <code className="mono">jobbeat-agent run</code>.
              </p>
              <CommandBlock label="Start heartbeat & spool daemon" command={daemonCommand} />
              <CommandBlock label="Discover existing cron jobs & suggested wrappers" command={discoverCommand} />
              <CommandBlock label="Test a wrapped job right now" command={wrapTestCommand} />
            </section>
          </div>

          <p className="add-host-footnote">
            Server retention: {setup.retention_days} days, up to {setup.max_runs_per_job} runs per job.
          </p>
        </>
      )}
    </div>
  );
}
