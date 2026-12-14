from __future__ import annotations

import asyncio
import hmac
import logging
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, FastAPI, HTTPException, Query, Request, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse, PlainTextResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from .alerts import AlertRouter, TelegramChannel, WebhookChannel
from .auth import (
    COOKIE_NAME,
    SESSION_TTL_S,
    admin_password,
    login_limiter,
    make_session,
    verify_session,
)
from .models import (
    AdminLoginIn,
    Fleet,
    HeartbeatIn,
    JobDetail,
    JobStatus,
    Run,
    RunReportIn,
    RunStatus,
)
from .store import (
    DEFAULT_MAX_RUNS_PER_JOB,
    DEFAULT_RETENTION_DAYS,
    Store,
    _env_float,
    _env_int,
    seed,
)

DEADMAN_TICK_S = 15  # dead-man sweep cadence
RETENTION_TICK_S = 300  # retention prune cadence (batched deletes inside)

logger = logging.getLogger("jobbeat")


def _build_channels() -> list:
    channels = []
    if os.getenv("JOBBEAT_WEBHOOK_URL"):
        channels.append(WebhookChannel(os.environ["JOBBEAT_WEBHOOK_URL"]))
    if os.getenv("JOBBEAT_TELEGRAM_TOKEN") and os.getenv("JOBBEAT_TELEGRAM_CHAT_ID"):
        channels.append(TelegramChannel(
            os.environ["JOBBEAT_TELEGRAM_TOKEN"],
            os.environ["JOBBEAT_TELEGRAM_CHAT_ID"],
        ))
    return channels


async def _deadman_loop() -> None:
    while True:
        try:
            store.check_deadman()
        except Exception:  # a bad tick must not kill the sweeper
            logger.exception("dead-man sweep failed")
        await asyncio.sleep(DEADMAN_TICK_S)


async def _retention_loop() -> None:
    """Prune old/over-capped runs every RETENTION_TICK_S (batched deletes)."""
    while True:
        try:
            deleted = store.prune_runs()
            if deleted:
                logger.info("retention pruned %d runs", deleted)
        except Exception:  # a bad prune must not kill retention
            logger.exception("retention prune failed")
        await asyncio.sleep(RETENTION_TICK_S)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    if os.getenv("JOBBEAT_TOKEN") is None:
        logger.warning(
            "JOBBEAT_TOKEN is not set: ingest endpoints accept unauthenticated "
            "writes. Set JOBBEAT_TOKEN (or configure mTLS) in production."
        )
    if admin_password() is None:
        logger.warning(
            "JOBBEAT_ADMIN_PASSWORD is not set: the dashboard and /api/v1 run "
            "in UNAUTHENTICATED mode (open to the network)."
        )
    task = asyncio.create_task(_deadman_loop())
    retention_task = asyncio.create_task(_retention_loop())
    alert_router.start()  # background delivery thread (retry/backoff inside)
    yield
    task.cancel()
    retention_task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    try:
        await retention_task
    except asyncio.CancelledError:
        pass
    alert_router.stop()


app = FastAPI(title="Jobbeat", version="0.1.0", lifespan=_lifespan)
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173"],  # Vite dev server
    allow_methods=["*"],
    allow_headers=["*"],
)

if os.getenv("JOBBEAT_SEED") == "1":
    # Seed mode is the frontend's dev fixture: keep it in memory so it can
    # never pollute a real database.
    store = Store(":memory:")
    seed(store)
else:
    store = Store()

# Alert transitions detected by the store are queued for background delivery;
# channel env config is optional (no env -> no channels, alerts only logged).
alert_router = AlertRouter(store, _build_channels())
store.alert_hook = alert_router.handle


def _prom_escape(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")


def _prom_ts(iso: str | None) -> float:
    if iso is None:
        return 0.0
    return datetime.fromisoformat(iso).timestamp()


@app.get("/metrics", response_class=PlainTextResponse)
def get_metrics() -> Response:
    m = store.metrics()
    lines: list[str] = []
    for status in (s.value for s in JobStatus):
        count = sum(1 for s in m["jobs"].values() if s == status)
        lines.append(f'jobbeat_jobs{{status="{status}"}} {count}')
    lines.append(f'jobbeat_hosts_offline {m["hosts_offline"]}')
    for status in (s.value for s in RunStatus):
        lines.append(f'jobbeat_runs_total{{status="{status}"}} {m["runs_total"].get(status, 0)}')
    for job, iso in sorted(m["last_run"].items()):
        lines.append(f'jobbeat_last_run_timestamp{{job="{_prom_escape(job)}"}} {_prom_ts(iso)}')
    lines.append("")
    return Response("\n".join(lines), media_type="text/plain; version=0.0.4; charset=utf-8")


# Ingest request bodies are capped: the agent sends at most ~200 log lines
# and ~100 evidence lines, so 1 MiB is far above any legitimate report while
# still bounding what a single POST can write to SQLite.
MAX_BODY_BYTES = 1_000_000


@app.middleware("http")
async def cap_body_size(request: Request, call_next):
    length = request.headers.get("content-length")
    if length is not None:
        try:
            if int(length) > MAX_BODY_BYTES:
                return JSONResponse({"detail": "request body too large"}, status_code=413)
        except ValueError:
            return JSONResponse({"detail": "invalid content-length"}, status_code=400)
    return await call_next(request)


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {
        "status": "ok",
        "auth": "locked" if admin_password() else "open",
        "now": datetime.now(UTC).isoformat(),
    }


# ---- dashboard session auth ----------------------------------------------

_session_bearer = HTTPBearer(auto_error=False)


def _require_session(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_session_bearer)],
    session: Annotated[str | None, Cookie(alias=COOKIE_NAME)] = None,
) -> None:
    """Gate /api/v1 reads when JOBBEAT_ADMIN_PASSWORD is set.

    Read per-request (not at import) so tests can toggle the mode with
    monkeypatch. Accepts the session cookie (browser) or the same signed
    token as a Bearer header (scripts).
    """
    password = admin_password()
    if password is None:
        return  # open mode
    token = creds.credentials if creds else session
    if not token or not verify_session(token, password):
        raise HTTPException(401, "login required")


def _client_key(request: Request) -> str:
    return login_limiter.client_key(
        request.headers.get("x-forwarded-for"),
        request.client.host if request.client else None,
    )


@app.post("/api/v1/login", status_code=204)
def login(body: AdminLoginIn, request: Request, response: Response) -> None:
    password = admin_password()
    if password is None:
        raise HTTPException(400, "admin password not configured; server is open")
    key = _client_key(request)
    if login_limiter.is_limited(key):
        raise HTTPException(429, "too many login attempts; wait and retry")
    if not hmac.compare_digest(body.password, password):
        login_limiter.register_failure(key)
        raise HTTPException(401, "wrong password")
    login_limiter.clear(key)
    response.set_cookie(
        COOKIE_NAME, make_session(password),
        max_age=SESSION_TTL_S, httponly=True, samesite="lax", path="/",
    )


@app.post("/api/v1/logout", status_code=204)
def logout(response: Response) -> None:
    response.delete_cookie(COOKIE_NAME, path="/")


class SetupInfo(BaseModel):
    """What the 'Add a host' page needs to print real agent commands."""

    token_configured: bool = Field(
        description="True when the server gates ingest with JOBBEAT_TOKEN")
    token: str | None = Field(
        default=None,
        description="The ingest token, revealed only to a logged-in admin "
                    "(always None when the dashboard is in open mode)")
    retention_days: float = Field(
        default=30.0, description="JOBBEAT_RETENTION_DAYS, for the docs blurb")
    max_runs_per_job: int = Field(
        default=500, description="JOBBEAT_MAX_RUNS_PER_JOB, for the docs blurb")


@app.get("/api/v1/setup", response_model=SetupInfo,
         dependencies=[Depends(_require_session)])
def get_setup() -> SetupInfo:
    token = os.getenv("JOBBEAT_TOKEN")
    return SetupInfo(
        token_configured=token is not None,
        # Only reveal the token when the dashboard is locked: in open mode
        # there is no login gating this endpoint, so the token stays hidden.
        token=token if (token is not None and admin_password() is not None) else None,
        retention_days=_env_float("JOBBEAT_RETENTION_DAYS", DEFAULT_RETENTION_DAYS),
        max_runs_per_job=_env_int("JOBBEAT_MAX_RUNS_PER_JOB", DEFAULT_MAX_RUNS_PER_JOB),
    )


# ---- dashboard API (frontend reads these) -------------------------------

@app.get("/api/v1/fleet", response_model=Fleet,
         dependencies=[Depends(_require_session)])
def get_fleet() -> Fleet:
    return store.fleet()


@app.get("/api/v1/jobs/{job_id}", response_model=JobDetail,
         dependencies=[Depends(_require_session)])
def get_job(job_id: str) -> JobDetail:
    detail = store.job_detail(job_id)
    if detail is None:
        raise HTTPException(404, "job not found")
    return detail


@app.get("/api/v1/jobs/{job_id}/runs", response_model=list[Run],
         dependencies=[Depends(_require_session)])
def get_runs(job_id: str, limit: int = Query(50, ge=1, le=500)) -> list[Run]:
    runs = store.job_runs(job_id, limit)
    if runs is None:
        raise HTTPException(404, "job not found")
    return runs


# ---- ingest API (agent writes these) ------------------------------------
# TODO(Hermes): mTLS client-cert auth; dev bearer token is the interim measure.

_bearer = HTTPBearer(auto_error=False)


def _require_token(
    creds: Annotated[HTTPAuthorizationCredentials | None, Depends(_bearer)],
) -> None:
    """When JOBBEAT_TOKEN is set, ingest requires 'Authorization: Bearer <token>'.

    Read per-request (not at import) so tests can toggle it with monkeypatch.
    """
    token = os.getenv("JOBBEAT_TOKEN")
    if token is not None and (creds is None
                              or not hmac.compare_digest(creds.credentials, token)):
        raise HTTPException(401, "missing or invalid bearer token")


@app.post("/ingest/v1/heartbeat", status_code=204, dependencies=[Depends(_require_token)])
def heartbeat(hb: HeartbeatIn) -> None:
    store.heartbeat(hb)


@app.post("/ingest/v1/runs", response_model=Run, dependencies=[Depends(_require_token)])
def report_run(report: RunReportIn, response: Response) -> Run:
    run, created = store.report_run(report)
    response.status_code = 201 if created else 200  # duplicate retries are idempotent
    return run


# Serve the built dashboard if present (must be mounted last).
_dist = Path(__file__).resolve().parents[2] / "web" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
