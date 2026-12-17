"""Screenpipe REST API adapter with explicit permission gate, redaction & conservative content detection."""
from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
from dateutil import parser as dateutil_parser
from sqlalchemy.orm import Session

from app.config import settings
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import CollectorCursor
from app.integrations.base import CollectorHealth, NormalizedActivityEvent
from app.permissions import service as permissions_svc

SENSITIVE_PATTERNS = [
    re.compile(r"\b\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{4}\b"),  # card-like digits
    re.compile(r"(?i)(password|passwd|secret|api[_-]?key|bearer\s+[a-z0-9._-]+)\s*[:=]?\s*\S+"),
    re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Z|a-z]{2,}\b"),
]


def redact_sensitive_text(text: str | None, max_len: int = 240) -> str | None:
    if not text:
        return None
    cleaned = text
    for pat in SENSITIVE_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    cleaned = " ".join(cleaned.split())
    return cleaned[:max_len]


def detect_verified_content_label(app: str, window_title: str | None, ocr_text: str | None, browser_url: str | None) -> str | None:
    """
    Conservative content detector (PRD §5.3, TRD §12.2):
    Only emit a content label when explicit evidence confirms it.
    Never guess 'youtube_shorts' merely because YouTube is open.
    """
    url_l = (browser_url or "").lower()
    ocr_l = (ocr_text or "").lower()
    title_l = (window_title or "").lower()

    if "youtube.com/shorts" in url_l or "youtu.be/shorts" in url_l or "/shorts/" in ocr_l:
        return "youtube_shorts"
    if "youtube" in title_l and ("#shorts" in ocr_l or "youtube.com/shorts" in ocr_l):
        return "youtube_shorts"
    if "spotify" in app.lower():
        return "music"
    return None


_CACHED_SCREENPIPE_TOKEN: str | None = None


def _resolve_screenpipe_api_key(explicit_key: str | None = None, *, force_refresh: bool = False) -> str | None:
    """Resolve the local Screenpipe Bearer token from explicit config, env, or `screenpipe auth token`."""
    global _CACHED_SCREENPIPE_TOKEN
    for candidate in (explicit_key, os.environ.get("SCREENPIPE_API_KEY"), settings.screenpipe_api_key):
        if candidate and candidate.strip():
            return candidate.strip()

    if not force_refresh and _CACHED_SCREENPIPE_TOKEN:
        return _CACHED_SCREENPIPE_TOKEN

    bin_path = shutil.which("screenpipe") or str(Path.home() / ".local" / "bin" / "screenpipe")
    if not Path(bin_path).exists():
        return None
    try:
        proc = subprocess.run([bin_path, "auth", "token"], capture_output=True, text=True, timeout=3)
        if proc.returncode == 0 and proc.stdout:
            lines = [ln.strip() for ln in proc.stdout.splitlines() if ln.strip()]
            if lines:
                _CACHED_SCREENPIPE_TOKEN = lines[-1]
                return _CACHED_SCREENPIPE_TOKEN
    except Exception:
        return None
    return None


class ScreenpipeAdapter:
    source = "screenpipe"

    def __init__(
        self,
        base_url: str = "http://localhost:3030",
        timeout_seconds: float = 4.0,
        transport: httpx.AsyncBaseTransport | None = None,
        api_key: str | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._transport = transport
        self._api_key = api_key

    def _auth_headers(self, *, force_refresh: bool = False) -> dict[str, str]:
        if self._transport is not None and not self._api_key:
            return {}
        token = _resolve_screenpipe_api_key(self._api_key, force_refresh=force_refresh)
        return {"Authorization": f"Bearer {token}"} if token else {}

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.timeout_seconds, transport=self._transport)

    def _get_cursor(self, db: Session) -> CollectorCursor:
        cur = (
            db.query(CollectorCursor)
            .filter(CollectorCursor.source == self.source, CollectorCursor.bucket_id == "ocr_stream")
            .first()
        )
        if cur is None:
            cur = CollectorCursor(source=self.source, bucket_id="ocr_stream", last_status="idle")
            db.add(cur)
            db.flush()
        return cur

    async def health_check(
        self,
        db: Session,
        *,
        enabled: bool = False,
        paused: bool = False,
    ) -> CollectorHealth:
        if not enabled:
            return CollectorHealth(self.source, False, False, "disabled", self.base_url)
        if paused:
            return CollectorHealth(self.source, True, False, "paused", self.base_url)

        auth = permissions_svc.authorize(db, "observe_screen_context", actor="screenpipe_adapter")
        if not auth.allowed:
            return CollectorHealth(
                self.source,
                enabled=True,
                connected=False,
                status="permission_denied",
                endpoint=self.base_url,
                error=auth.reason,
            )

        try:
            async with self._client() as client:
                resp = await client.get(f"{self.base_url}/health")
                resp.raise_for_status()
                return CollectorHealth(
                    source=self.source,
                    enabled=True,
                    connected=True,
                    status="ok",
                    endpoint=self.base_url,
                    buckets_or_streams=["ocr_stream"],
                )
        except Exception as exc:
            return CollectorHealth(
                source=self.source,
                enabled=True,
                connected=False,
                status="offline",
                endpoint=self.base_url,
                error=str(exc),
            )

    async def poll(
        self,
        db: Session,
        *,
        enabled: bool,
        denied_apps: list[str] | None = None,
        lookback_minutes: int = 15,
    ) -> tuple[list[NormalizedActivityEvent], CollectorHealth]:
        now = utc_now()
        cur = self._get_cursor(db)

        if not enabled:
            cur.last_status = "disabled"
            db.flush()
            return [], CollectorHealth(self.source, False, False, "disabled", self.base_url)

        # Mandatory explicit permission check before collecting screen OCR
        auth = permissions_svc.authorize(db, "observe_screen_context", actor="screenpipe_adapter")
        if not auth.allowed:
            cur.last_status = "permission_denied"
            cur.last_error = auth.reason
            cur.last_poll_at = now
            db.flush()
            return [], CollectorHealth(
                self.source,
                enabled=True,
                connected=False,
                status="permission_denied",
                endpoint=self.base_url,
                last_poll_at=now,
                error=auth.reason,
            )

        denied = denied_apps or []
        start_dt = ensure_utc(cur.last_event_timestamp) or (now - timedelta(minutes=lookback_minutes))

        try:
            async with self._client() as client:
                params = {
                    "content_type": "ocr",
                    "start_time": start_dt.isoformat(),
                    "limit": 50,
                }
                resp = await client.get(f"{self.base_url}/search", params=params, headers=self._auth_headers())
                if resp.status_code in {401, 403} and self._transport is None:
                    resp = await client.get(
                        f"{self.base_url}/search",
                        params=params,
                        headers=self._auth_headers(force_refresh=True),
                    )
                resp.raise_for_status()
                payload = resp.json()
                items: list[dict[str, Any]] = payload.get("data", []) if isinstance(payload, dict) else []

                normalized: list[NormalizedActivityEvent] = []
                latest_ts = start_dt

                for item in items:
                    content = item.get("content") or item
                    app = str(content.get("app_name") or content.get("app") or "unknown").strip()
                    window_title = str(content.get("window_name") or content.get("window_title") or "").strip() or None
                    browser_url = content.get("browser_url") or content.get("url")
                    raw_text = content.get("text") or ""

                    haystack = f"{app} {window_title or ''} {browser_url or ''}".lower()
                    if any(d.lower() in haystack for d in denied if d):
                        continue

                    ts_str = content.get("timestamp")
                    occ = ensure_utc(dateutil_parser.isoparse(ts_str)) if ts_str else now
                    assert occ is not None
                    if occ > latest_ts:
                        latest_ts = occ

                    frame_id = content.get("frame_id") or hashlib.sha256(
                        f"{app}:{window_title}:{occ.isoformat()}:{raw_text[:64]}".encode("utf-8")
                    ).hexdigest()[:16]
                    event_id = f"sp:ocr:{frame_id}"

                    content_label = detect_verified_content_label(app, window_title, raw_text, browser_url)
                    redacted = redact_sensitive_text(raw_text)
                    if app.lower() == "unknown" and not window_title and not redacted:
                        continue

                    normalized.append(
                        NormalizedActivityEvent(
                            event_id=event_id,
                            event_type="activity.content_detected" if content_label else "activity.window_changed",
                            source=self.source,
                            application=app,
                            window_title=window_title,
                            content_label=content_label,
                            content_snippet=redacted,
                            duration_seconds=0,
                            occurred_at=occ,
                            source_record_id=str(frame_id),
                            metadata={"has_url": bool(browser_url)},
                        )
                    )

                cur.last_event_timestamp = latest_ts
                cur.events_ingested += len(normalized)
                cur.last_status = "ok"
                cur.last_error = None
                cur.last_poll_at = now
                db.flush()

                return normalized, CollectorHealth(
                    source=self.source,
                    enabled=True,
                    connected=True,
                    status="ok",
                    endpoint=self.base_url,
                    buckets_or_streams=["ocr_stream"],
                    events_ingested=len(normalized),
                    last_poll_at=now,
                )

        except Exception as exc:
            cur.last_status = "offline"
            cur.last_error = str(exc)
            cur.last_poll_at = now
            db.flush()
            return [], CollectorHealth(
                source=self.source,
                enabled=True,
                connected=False,
                status="offline",
                endpoint=self.base_url,
                last_poll_at=now,
                error=str(exc),
            )
