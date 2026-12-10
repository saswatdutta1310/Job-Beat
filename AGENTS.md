# Working agreement (read first, both agents)

Two agents build Jobbeat in parallel. This file is how they avoid colliding.

| Agent  | Role     | Owns (may edit)                          | Must NOT edit              |
|--------|----------|------------------------------------------|----------------------------|
| Hermes | Backend  | `server/`, `agent/`, `docs/openapi.json` | `web/`                     |
| AGY    | Frontend | `web/`, `server/Dockerfile` (node stage) | `server/app/`, `agent/`    |

## The contract
- `server/app/models.py` is the single source of truth for the API.
- After any API change, Hermes runs `make openapi` and commits `docs/openapi.json`.
- AGY generates TS types from it: `npx openapi-typescript ../docs/openapi.json -o src/api/schema.d.ts`.
- If AGY needs a field/endpoint that doesn't exist: write it in `docs/CONTRACT_REQUESTS.md`
  (what the screen needs, proposed shape). Hermes handles it. Never edit `models.py` from the frontend side.
- Breaking changes to existing fields: avoid; if unavoidable, note in the commit message.

## Dev loop
- Frontend never needs an agent or real data: `make dev-seed` serves a fake fleet
  (failing OOM job, late job, drift job, offline host) on :8000.
- Vite dev server on :5173 proxies `/api` to :8000 (CORS is also enabled for it).

## Git
- Small commits, one concern each. Hermes works on `backend/*` branches, AGY on `frontend/*`.
- Nothing is pushed to a remote until the human says so.
