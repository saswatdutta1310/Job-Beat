# Brief: Hermes (backend + agent)

Read `AGENTS.md` and the spec context in `README.md` first.

## Goal
Turn the stubbed server and agent into the real v1 (spec items 1-3, 5).
You own the contract: the frontend is building against `docs/openapi.json` right now,
so keep existing endpoints/fields stable and additive.

## Order of work
1. **Persistence**: replace the in-memory `Store` with SQLite (stdlib `sqlite3` or SQLAlchemy)
   behind the same methods. `JOBBEAT_SEED=1` must keep working (seed into the DB or memory).
   Path comes from `JOBBEAT_DB`.
2. **Dead-man detection**: background task computes `next_expected_at` from `schedule`
   (cron parsing; systemd OnCalendar later), flips jobs to `late` when overdue + grace,
   marks hosts `online=false` when heartbeats stop. Add `RunStatus.missed` runs.
3. **Alert router**: webhook + Telegram. Dedup (one alert per state change, not per tick).
   Alert text uses `Diagnosis.summary`, e.g. "backup failed: killed by OOM at 02:03:41".
4. **Forensics v1** (`forensics.py`): OOM, disk-full, permission-denied from the journal
   (agent collects, server maps). Keep evidence lines in `Diagnosis.evidence`.
5. **Agent (Rust)**: crontab + systemd timer discovery, wrap/observe runs, heartbeat,
   exit code + duration, report to `/ingest/v1/*`. Then mTLS (rustls) and server-side cert auth.
6. Baseline engine: median duration per job -> `baseline_duration_s`; drift alert when
   last >> baseline. (The seed data already contains a 2 min -> 38 min drift job.)

## Rules
- Every endpoint change: update `models.py`, run `make openapi`, commit `docs/openapi.json`.
- Tests with every feature (`pytest server`, `cargo test`).
- Ingest must be at-least-once safe: idempotent on a run id the agent supplies (add `run_id`
  to `RunReportIn` additively when you get there) and tolerant of clock skew.
- Don't touch `web/`. If the UI needs something, it will be in `docs/CONTRACT_REQUESTS.md`.

## Definition of done (v1 backend)
Agent on a real host discovers a cron job -> job appears in `/api/v1/fleet` -> kill the job
with the OOM killer or `exit 137` -> run shows `diagnosis.kind == "oom"` -> webhook fires once.
