import { Link } from "react-router-dom";
import { ServerIcon } from "./Icons";
import "./EmptyFleetState.css";

export function EmptyFleetState() {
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
            Connect a host and wrap your first job to populate the fleet.
          </p>
        </div>
      </div>

      <div>
        <Link
          to="/add-host"
          className="nav-link"
          style={{ display: "inline-flex", borderColor: "var(--accent-border)", background: "var(--accent-bg)", color: "var(--accent)" }}
        >
          Add a host
        </Link>
      </div>

      <p className="empty-fleet-footnote">
        For local UI testing without an agent, run <code className="mono">make dev-seed</code>.
      </p>
    </div>
  );
}
