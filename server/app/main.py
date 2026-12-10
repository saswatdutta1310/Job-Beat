from __future__ import annotations

import os
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles

from .models import Fleet, HeartbeatIn, JobDetail, Run, RunReportIn
from .store import Store, seed

app = FastAPI(title="Jobbeat", version="0.1.0")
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


@app.get("/healthz")
def healthz() -> dict[str, str]:
    return {"status": "ok"}


# ---- dashboard API (frontend reads these) -------------------------------

@app.get("/api/v1/fleet", response_model=Fleet)
def get_fleet() -> Fleet:
    return store.fleet()


@app.get("/api/v1/jobs/{job_id}", response_model=JobDetail)
def get_job(job_id: str) -> JobDetail:
    detail = store.job_detail(job_id)
    if detail is None:
        raise HTTPException(404, "job not found")
    return detail


@app.get("/api/v1/jobs/{job_id}/runs", response_model=list[Run])
def get_runs(job_id: str, limit: int = Query(50, ge=1, le=500)) -> list[Run]:
    runs = store.job_runs(job_id, limit)
    if runs is None:
        raise HTTPException(404, "job not found")
    return runs


# ---- ingest API (agent writes these) ------------------------------------
# TODO(Hermes): mTLS client-cert auth; dev mode is unauthenticated.

@app.post("/ingest/v1/heartbeat", status_code=204)
def heartbeat(hb: HeartbeatIn) -> None:
    store.heartbeat(hb)


@app.post("/ingest/v1/runs", response_model=Run, status_code=201)
def report_run(report: RunReportIn) -> Run:
    return store.report_run(report)


# Serve the built dashboard if present (must be mounted last).
_dist = Path(__file__).resolve().parents[2] / "web" / "dist"
if _dist.is_dir():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="web")
