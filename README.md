# Jobbeat

> healthchecks tells you a job failed. Jobbeat tells you why.

## What it is

Jobbeat is a self-hosted monitoring control plane and host agent for scheduled jobs (cron and systemd timers). One static Rust binary (`jobbeat-agent`) runs per host, and one FastAPI + SQLite + React server (`server/` + `web/`) collects heartbeats, run reports, and failure evidence.

## The problem

Dead-man monitors tell you *that* a scheduled job did not check in or returned a non-zero exit code. When a nightly `pg_dump` or sync script fails at 02:00, you still have to SSH into the box, grep `journalctl`, check `dmesg` for the OOM killer, and run `df` to see if `/var/backups` hit 100%.

Jobbeat captures the exit code, the last 200 lines of stdout/stderr, and a `±30s` host forensics window (`journalctl`, `dmesg`, `df`) at the moment of failure, then attaches a plain-English diagnosis to the alert and dashboard:

> `backup failed: killed by OOM at 02:03:41, RSS 4.2 GB (process pg_dump)`

## Three pillars

1. **Failure forensics**: Maps exit codes, log tails, and host events (`journal`, `dmesg`, `df`) to concrete causes — OOM kills, disk full, permission denied, and missing binaries (`exit 127`) — with the exact evidence lines attached.
2. **Resilient, privacy-first host capture**: The Rust agent wraps job execution, spools reports to disk with exponential backoff if the control plane is unreachable, and is designed for agent-side log redaction before anything leaves the host.
3. **Self-monitoring mesh**: Agents send periodic heartbeats so the server catches offline hosts and missed dead-man windows (`late` / `missed`), with an eventual mesh where agents escalate if the control plane itself goes dark.

*(See the [Feature status](#feature-status) table below for what is implemented in v1 versus planned.)*

## Screenshots

Captured from the built-in seed dataset (`JOBBEAT_SEED=1`).

### Fleet overview

![Jobbeat fleet overview](docs/img/fleet.png)

### Failing job detail

![Jobbeat failing job detail](docs/img/failing-job.png)

### Failure forensics panel

![Jobbeat failure forensics panel](docs/img/forensics.png)

## Architecture

```mermaid
flowchart LR
  subgraph Host["Monitored Host (Linux)"]
    Cron["cron / systemd timers"] -->|"wrapped by"| Agent["jobbeat-agent (Rust)"]
    Journal["journalctl / dmesg / df"] -->|"±30s window on failure"| Agent
    Spool["On-disk spool (retry + backoff)"] <--> Agent
  end

  subgraph ControlPlane["Control Plane (1 server)"]
    Ingest["FastAPI Ingest (/ingest/v1/*)"] --> Store["SQLite WAL + Retention"]
    Store --> Deadman["Dead-man & Forensics Engine"]
    Deadman --> Alerts["Alert Router (Webhook, Telegram)"]
    Store --> API["Dashboard API (/api/v1/*)"]
    API --> Web["React UI (served at /)"]
    Store --> Metrics["Prometheus (/metrics)"]
  end

  Agent -->|"HTTPS / Bearer token (or mTLS)"| Ingest
```

## Quickstart (seed data)

These exact commands build the web UI and run the control plane with `JOBBEAT_SEED=1` so you can reproduce the screenshots locally without setting up a host agent:

```bash
git clone https://github.com/saswatdutta1310/Job-Beat.git
cd Job-Beat

# 1. Install the server and dev dependencies
python3 -m venv .venv
.venv/bin/pip install -e "server[dev]"

# 2. Build the React dashboard (served statically by FastAPI at /)
npm --prefix web ci
npm --prefix web run build

# 3. Start the server with seeded fleet data on http://127.0.0.1:8000
cd server && JOBBEAT_SEED=1 ../.venv/bin/uvicorn app.main:app --port 8000
```

Open `http://127.0.0.1:8000/#/` for the Fleet view, and click **backup-db** (`http://127.0.0.1:8000/#/jobs/db-01:backup-db`) for the failing job detail and Forensics panel.

### Running tests

```bash
.venv/bin/pytest server
.venv/bin/ruff check server
cargo test --manifest-path agent/Cargo.toml
npm --prefix web run typecheck && npm --prefix web run lint && npm --prefix web run build
```

## Feature status

| Feature | Status | Notes |
|---|---|---|
| Cron & systemd timer discovery | Done in v1 | Discovers user crontabs, `/etc/crontab`, `/etc/cron.d/*`, and systemd timers |
| Job `run` wrapper & log tail | Done in v1 | Captures exit code (including `128 + signal`), duration, and last 200 lines |
| Forensics v1 | Done in v1 | Diagnoses `oom`, `disk_full`, `permission_denied`, `missing_binary`, and `unknown` from `journal`/`dmesg`/`df` + log tail |
| On-disk spool & retry | Done in v1 | Persists run reports across server downtime with exponential backoff |
| Agent `doctor` command | Done in v1 | Checks server reachability, clock skew against `/healthz`, ingest auth, and spool backlog |
| Dead-man detection | Done in v1 | Marks jobs `late`/`missed` and hosts `offline` when heartbeats stop |
| Alert router | Done in v1 | Transition-based alerts with cooldown for Webhook and Telegram |
| Dashboard & session auth | Done in v1 | Fleet, Job Detail, Forensics, Add-a-host setup, optional `JOBBEAT_ADMIN_PASSWORD` login |
| Prometheus `/metrics` & retention | Done in v1 | Exposes `/metrics`; prunes old runs by `JOBBEAT_RETENTION_DAYS` and `JOBBEAT_MAX_RUNS_PER_JOB` |
| mTLS | Partial | Agent client-cert config (`JOBBEAT_CLIENT_CERT`/`KEY`/`CA`) and `make dev-mtls` TLS termination exist; app-level CN identity verification is **planned** (v1 uses Bearer `JOBBEAT_TOKEN`) |
| Drift alerts | Partial | Server computes median `baseline_duration_s` and the UI flags duration drift; alerting on drift is **planned** |
| Agent-side log redaction | Planned | `RunReportIn.log_tail` expects redacted lines; secret scrubbing filter in the Rust agent is **planned** |
| Docker / Kubernetes discovery | Planned | Only host cron and systemd timers are discovered in v1 |
| Self-monitoring mesh | Planned | Agents send heartbeats to the server in v1; peer escalation when the server goes quiet is **planned** |
| MCP server | Planned | Not yet implemented |
| Postgres | Planned | v1 uses SQLite in WAL mode |

## Honest comparison with healthchecks

[Healthchecks](https://healthchecks.io/) is a mature, battle-tested dead-man switch. Choosing between them comes down to whether you want zero-agent pings or host-level failure context:

| | Healthchecks | Jobbeat |
|---|---|---|
| **Setup model** | Zero-agent: append `curl` to your cron command | Host agent: install `jobbeat-agent` per Linux host |
| **What it tells you** | Job missed its schedule, started/finished, or exited non-zero | Same, plus host `journal`/`dmesg`/`df` forensics and plain-English root cause |
| **Discovery** | Manual check creation (or API provisioning) | Auto-discovers host crontabs and systemd timers |
| **Downtime resilience** | Missed pings during network outages cannot be replayed | Agent spools run reports on disk and flushes when the server returns |
| **Maturity & channels** | Hosted SaaS + mature self-hosted app with 20+ integrations | Early v1 self-hosted release (Webhook + Telegram) |

If a simple `curl` ping is all you need and you want dozens of notification integrations out of the box, Healthchecks is the better tool. If you run scheduled jobs on Linux hosts and want automatic discovery plus OOM/disk/permission diagnosis attached to every failure, that is what Jobbeat is built for.

## License

[MIT](LICENSE)
