# Jobbeat

> healthchecks tells you a job failed. Jobbeat tells you why.

Self-hosted monitoring for scheduled jobs (cron, systemd timers, later Docker/Kubernetes).
One agent per host, one control-plane server. Catches silent failures in under a minute and
attaches the **cause** to the alert: "backup failed: killed by OOM at 02:03:41, RSS 4.2 GB".

**Status:** scaffold. Nothing here is production-ready yet.

## Pillars
1. **Failure forensics**: OOM, disk-full, permission-denied, DNS, missing binary -> plain-English diagnosis.
2. **Privacy-first log capture**: redaction happens on the host, before anything is sent.
3. **Self-monitoring mesh**: agents watch the server; if the monitor goes quiet, they escalate.

## Quick start (dev, fake data)
```bash
pip install -e "server[dev]"
make dev-seed          # http://localhost:8000/docs , /api/v1/fleet
make test
```

## Layout
```
agent/   Rust agent (stub: crontab discovery)
server/  FastAPI control plane (ingest + dashboard API)
web/     React dashboard (frontend agent owns this)
docs/    architecture, API contract (openapi.json), per-agent briefs
```

Working split between the two coding agents: see `AGENTS.md`.

## v1 scope
Agent discovery + heartbeat + mTLS · server ingest + dead-man detection + webhook/Telegram ·
forensics v1 (OOM, disk-full, permission-denied) · dashboard (fleet, job detail, run history) ·
Compose + CI + MIT.

Roadmap: log tailing with redaction -> duration drift baselines -> Docker/K8s discovery ->
mesh escalation -> MCP server -> more alert channels -> Postgres.

License: MIT
