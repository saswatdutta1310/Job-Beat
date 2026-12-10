"""Alert router (H4): transition detection -> dedupe -> channels.

Detection happens synchronously in the store (cheap DB check + queue put) so a
slow or dead channel can never block ingest. Delivery runs on a daemon thread
with retry/backoff; the queue is in-memory, dedupe state (alert_log) is in the
main SQLite DB so a restart neither re-alerts nor loses its cooldown.
"""
from __future__ import annotations

import json
import logging
import os
import queue
import threading
import urllib.parse
import urllib.request
from datetime import UTC, datetime
from typing import Protocol

from pydantic import BaseModel

from .store import Store

logger = logging.getLogger("jobbeat.alerts")

DEFAULT_COOLDOWN_S = 600.0  # dedupe window; a flapping job can't re-alert inside it
MAX_ATTEMPTS = 5
BACKOFF_BASE_S = 2.0
HTTP_TIMEOUT_S = 10.0


class Alert(BaseModel):
    kind: str          # failed | late | host_offline | recovered
    subject: str       # "job:<id>" or "host:<id>"
    text: str          # human message; failed-run alerts lead with the diagnosis
    link: str          # dashboard URL
    job_id: str | None = None
    host_id: str | None = None
    created_at: datetime


class Channel(Protocol):
    """Minimal channel interface so Slack & friends slot in later."""

    name: str

    def send(self, alert: Alert) -> None:
        """Deliver or raise; the router handles retries."""
        ...


def _post(url: str, data: bytes, content_type: str) -> None:
    req = urllib.request.Request(url, data=data, headers={"Content-Type": content_type})
    with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:
        if resp.status >= 300:
            raise OSError(f"{url} responded {resp.status}")


class WebhookChannel:
    """Generic JSON webhook (env JOBBEAT_WEBHOOK_URL)."""

    def __init__(self, url: str) -> None:
        self.name = "webhook"
        self.url = url

    def send(self, alert: Alert) -> None:
        _post(self.url, alert.model_dump_json().encode(), "application/json")


class TelegramChannel:
    """Telegram bot channel (env JOBBEAT_TELEGRAM_TOKEN + JOBBEAT_TELEGRAM_CHAT_ID)."""

    API = "https://api.telegram.org"

    def __init__(self, token: str, chat_id: str) -> None:
        self.name = "telegram"
        self.url = f"{self.API}/bot{token}/sendMessage"
        self.chat_id = chat_id

    def send(self, alert: Alert) -> None:
        body = urllib.parse.urlencode({
            "chat_id": self.chat_id,
            "text": f"{alert.text}\n{alert.link}",
        }).encode()
        _post(self.url, body, "application/x-www-form-urlencoded")


def build_alert(event: dict, base_url: str, now: datetime) -> Alert:
    kind = event["kind"]
    job_id = event.get("job_id")
    host_id = event.get("host_id")
    job_name = event.get("job_name") or (job_id.split(":", 1)[1] if job_id else None)
    hostname = event.get("hostname") or host_id
    subject = f"job:{job_id}" if job_id else f"host:{host_id}"

    if job_id:
        link = f"{base_url}/#/jobs/{urllib.parse.quote(job_id, safe='')}"
    else:
        link = f"{base_url}/#/"

    if kind == "failed":
        summary = event.get("diagnosis_summary")
        if summary:  # forensics summaries already embed the job name
            text = f"{summary} on {hostname}"
        else:
            text = f"{job_name} on {hostname} failed (exit {event.get('exit_code')})"
    elif kind == "late":
        text = (f"{job_name} on {hostname} is late: no run for its slot at "
                f"{event.get('next_expected_at')}")
    elif kind == "host_offline":
        text = f"host {hostname} is offline: no heartbeat for {event.get('silent_s', '?')}s"
    elif kind == "recovered":
        text = (f"{job_name} on {hostname} recovered" if job_id
                else f"host {hostname} is back online")
    else:
        text = f"unknown alert kind {kind}"
    return Alert(kind=kind, subject=subject, text=text, link=link,
                job_id=job_id, host_id=host_id, created_at=now)


class AlertRouter:
    """Dedupe + queue + background delivery."""

    def __init__(self, store: Store, channels: list[Channel],
                 cooldown_s: float | None = None,
                 base_url: str | None = None,
                 now_fn=None) -> None:
        self.store = store
        self.channels = channels
        self.cooldown_s = cooldown_s if cooldown_s is not None else float(
            os.getenv("JOBBEAT_ALERT_COOLDOWN_S", DEFAULT_COOLDOWN_S))
        self.base_url = (base_url or os.getenv("JOBBEAT_BASE_URL", "http://localhost:5173")
                         ).rstrip("/")
        self._now = now_fn or (lambda: datetime.now(UTC))
        self.queue: queue.Queue[Alert] = queue.Queue()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.sent: list[tuple[str, Alert]] = []  # test affordance

    # ---- detection side (sync, called by the store) ----------------------
    def handle(self, event: dict) -> None:
        kind = event["kind"]
        subject = f"job:{event['job_id']}" if event.get("job_id") else f"host:{event['host_id']}"
        if self.store.alert_recently(subject, kind, self.cooldown_s):
            return
        self.store.record_alert(subject, kind, json.dumps(event, default=str))
        self.queue.put(build_alert(event, self.base_url, self._now()))

    # ---- delivery side (background thread) ------------------------------
    def start(self) -> None:
        if self._thread is None:
            self._thread = threading.Thread(
                target=self._run, name="jobbeat-alerts", daemon=True)
            self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                alert = self.queue.get(timeout=1)
            except queue.Empty:
                continue
            for channel in self.channels:
                self._send_with_retry(channel, alert)

    def _send_with_retry(self, channel: Channel, alert: Alert) -> None:
        for attempt in range(MAX_ATTEMPTS):
            try:
                channel.send(alert)
                self.sent.append((channel.name, alert))
                return
            except Exception:  # noqa: BLE001 — channels are best-effort
                wait = min(BACKOFF_BASE_S ** attempt, 30)
                logger.warning("alert delivery via %s failed (attempt %d/%d)",
                              channel.name, attempt + 1, MAX_ATTEMPTS)
                if self._stop.wait(wait):
                    return
        logger.error("alert %s via %s dropped after %d attempts",
                     alert.subject, channel.name, MAX_ATTEMPTS)

    def drain(self) -> None:
        """Deliver everything currently queued (one attempt per channel); test hook."""
        while True:
            try:
                alert = self.queue.get_nowait()
            except queue.Empty:
                return
            for channel in self.channels:
                try:
                    channel.send(alert)
                    self.sent.append((channel.name, alert))
                except Exception:  # noqa: BLE001 — best-effort, like the real loop
                    logger.warning("alert delivery via %s failed", channel.name)
