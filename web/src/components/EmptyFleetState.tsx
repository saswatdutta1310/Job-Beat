import { useEffect, useState } from "react";
import { copyText } from "../utils/clipboard";
import { CheckCircleIcon, CopyIcon, ServerIcon } from "./Icons";
import "./EmptyFleetState.css";

const INSTALL_SNIPPET = `# Placeholder command — final agent packaging and flags are still in progress
docker run -d --name jobbeat-agent --restart unless-stopped \\
  -e JOBBEAT_SERVER=http://localhost:8000 \\
  -v /var/spool/cron:/var/spool/cron:ro \\
  ghcr.io/jobbeat/jobbeat-agent:latest`;

export function EmptyFleetState() {
  const [copied, setCopied] = useState(false);

  useEffect(() => {
    if (!copied) {
      return;
    }
    const timer = window.setTimeout(() => setCopied(false), 2000);
    return () => window.clearTimeout(timer);
  }, [copied]);

  async function handleCopy() {
    const ok = await copyText(INSTALL_SNIPPET);
    if (ok) {
      setCopied(true);
    }
  }

  return (
    <div className="panel empty-fleet">
      <div className="empty-fleet-header">
        <span className="empty-fleet-icon">
          <ServerIcon />
        </span>
        <div>
          <h2 className="empty-fleet-title">No agents connected yet</h2>
          <p className="empty-fleet-desc">
            Jobbeat monitors cron jobs and systemd timers from lightweight host agents.
            Start an agent on any host to populate your fleet automatically.
          </p>
        </div>
      </div>

      <div className="snippet-card">
        <div className="snippet-header">
          <div className="snippet-label-wrap">
            <span className="snippet-label">Install agent</span>
            <span className="placeholder-tag">Placeholder</span>
          </div>

          <button
            type="button"
            className="copy-btn"
            data-copied={copied}
            onClick={handleCopy}
            aria-label="Copy install command"
          >
            {copied ? <CheckCircleIcon /> : <CopyIcon />}
            <span>{copied ? "Copied" : "Copy"}</span>
          </button>
        </div>

        <pre className="snippet-code">{INSTALL_SNIPPET}</pre>
      </div>

      <p className="empty-fleet-footnote">
        Note: This install snippet is a placeholder while the Rust agent CLI is finalized.
        For local UI testing without an agent, run <code className="mono">make dev-seed</code>.
      </p>
    </div>
  );
}
