# Brief: AGY (frontend)

Read `AGENTS.md` first.

## Goal
Build the dashboard (spec item 4): **fleet view, job detail, run history**. The point of the
product is the diagnosis, so the failing-job experience is the hero of the UI.

## Stack (decided)
React + TypeScript + Vite, in `web/`. Keep deps lean (router, a small fetch/query layer,
no heavy UI kit needed). Production build is static files in `web/dist`, which FastAPI
already serves at `/` when the folder exists.

## Start here
1. `make dev-seed` in the repo root (fake fleet on :8000).
2. `cd web && npm create vite@latest . -- --template react-ts`, add a Vite proxy for `/api` -> `http://localhost:8000`.
3. Generate API types: `npx openapi-typescript ../docs/openapi.json -o src/api/schema.d.ts`.
   Re-run whenever `docs/openapi.json` changes. Never hand-write API types.

## Screens
1. **Fleet** (`/`): summary tiles from `Fleet.summary`; jobs table with status badge, host,
   schedule, last run, duration vs baseline; offline hosts visibly flagged. Failing and late
   jobs sort to the top. Poll every ~15s.
2. **Job detail** (`/jobs/:id`): header (status, command, schedule, next expected), duration
   sparkline across runs with the baseline line, run history list.
3. **Run detail** (panel or `/jobs/:id/runs/:runId`): for failed runs show the `Diagnosis`
   summary prominently, then `evidence` lines, then `log_tail` (already redacted; render as
   monospace, never as HTML).
4. **Drift**: flag a job when `last_duration_s` is far above `baseline_duration_s`
   (seed job `db-01:scraper` is the test case: 2 min baseline, 38 min last run).
5. States: loading, empty fleet ("no agents connected yet" + how to install), API error.

## Rules
- Only edit `web/` (plus the node build stage in `server/Dockerfile`; remember the Docker
  build context is the repo root).
- Need a new field/endpoint? Add an entry to `docs/CONTRACT_REQUESTS.md`; don't edit the server.
- Dark mode is expected (this is for sysadmins). Keyboard-accessible tables.
- Add `npm run build` success to CI (workflow already waits for `web/package.json`).

## Definition of done
`docker compose up` serves the dashboard at :8000; with seed data all three screens work and
the OOM diagnosis on `db-01:backup-db` is the first thing a visitor sees.
