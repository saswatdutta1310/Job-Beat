# Architecture

```
hosts (n)                      server (1 container)          you
┌──────────────┐  mTLS       ┌───────────────────┐
│ jobbeat-agent │────────────▶│ ingest API        │──▶ SQLite (-> Postgres later)
│ (Rust)        │  heartbeats │ dead-man timers   │──▶ alert router (webhook, Telegram, ...)
│ discovers     │  exit codes │ baseline engine   │──▶ dashboard (React, served as static)
│ cron/systemd  │  log tails  │ forensics engine  │──▶ Prometheus /metrics (later)
└──────────────┘             └───────────────────┘
```

- `agent/`: Rust, single static binary. Discovery, run observation, local log redaction, heartbeat.
- `server/`: FastAPI. `/ingest/v1/*` (agent -> server), `/api/v1/*` (dashboard), `/healthz`.
- `web/`: React + TS dashboard, built to `web/dist`, served by FastAPI at `/`.
- Contract: `server/app/models.py` -> `docs/openapi.json` -> generated TS types.

Differentiators: failure forensics (cause attached to the alert), privacy-first log capture,
self-monitoring mesh. See README for the pitch; v1 scope is items 1-5 of the spec.
