"""ActivityWatch REST API adapter (TRD §3, §12)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

import httpx
from dateutil import parser as dateutil_parser
from sqlalchemy.orm import Session

from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import CollectorCursor
from app.integrations.base import CollectorHealth, NormalizedActivityEvent
from app.integrations.screenpipe.adapter import detect_verified_content_label


def _is_denied_app(app: str, title: str | None, denied_apps: list[str]) -> bool:
    haystack = f"{app} {title or ''}".lower()
    return any(d.lower() in haystack for d in denied_apps if d)


class ActivityWatchAdapter:
    source = "activitywatch"

    def __init__(
        self,
        base_url: str = "http://localhost:5600",
        timeout_seconds: float = 4.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._transport = transport

    def _client(self) -> httpx.AsyncClient:
        return httpx.AsyncClient(timeout=self.timeout_seconds, transport=self._transport)

    async def health_check(self, enabled: bool = True, paused: bool = False) -> CollectorHealth:
        if not enabled:
            return CollectorHealth(self.source, False, False, "disabled", self.base_url)
        if paused:
            return CollectorHealth(self.source, True, False, "paused", self.base_url)
        try:
            async with self._client() as client:
                info_resp = await client.get(f"{self.base_url}/api/0/info")
                info_resp.raise_for_status()
                buckets_resp = await client.get(f"{self.base_url}/api/0/buckets/")
                buckets_resp.raise_for_status()
                buckets = list(buckets_resp.json().keys())
                return CollectorHealth(
                    source=self.source,
                    enabled=True,
                    connected=True,
                    status="ok",
                    endpoint=self.base_url,
                    buckets_or_streams=buckets,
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

    def _get_cursor(self, db: Session, bucket_id: str) -> CollectorCursor:
        cur = (
            db.query(CollectorCursor)
            .filter(CollectorCursor.source == self.source, CollectorCursor.bucket_id == bucket_id)
            .first()
        )
        if cur is None:
            cur = CollectorCursor(source=self.source, bucket_id=bucket_id, last_status="idle")
            db.add(cur)
            db.flush()
        return cur

    async def poll(
        self,
        db: Session,
        *,
        denied_apps: list[str] | None = None,
        lookback_minutes: int = 30,
    ) -> tuple[list[NormalizedActivityEvent], CollectorHealth]:
        denied = denied_apps or []
        now = utc_now()
        try:
            async with self._client() as client:
                buckets_resp = await client.get(f"{self.base_url}/api/0/buckets/")
                buckets_resp.raise_for_status()
                buckets_map: dict[str, Any] = buckets_resp.json()

                target_buckets = [
                    bid
                    for bid, meta in buckets_map.items()
                    if str(meta.get("type", "")) in {"currentwindow", "afkstatus", "web.tab.current"}
                    or bid.startswith("aw-watcher-window")
                    or bid.startswith("aw-watcher-afk")
                    or bid.startswith("aw-watcher-web")
                    or bid.startswith("aw-awatcher")
                ]

                normalized: list[NormalizedActivityEvent] = []
                total_ingested = 0

                for bid in target_buckets:
                    cur = self._get_cursor(db, bid)
                    base_start = ensure_utc(cur.last_event_timestamp) or (now - timedelta(minutes=lookback_minutes))
                    overlap_floor = now - timedelta(minutes=max(lookback_minutes, 30))
                    query_start = (
                        max(overlap_floor, base_start - timedelta(minutes=5))
                        if cur.last_event_timestamp is not None
                        else base_start
                    )
                    params = {"start": query_start.isoformat(), "limit": 200}
                    ev_resp = await client.get(f"{self.base_url}/api/0/buckets/{bid}/events", params=params)
                    ev_resp.raise_for_status()
                    raw_events: list[dict[str, Any]] = ev_resp.json()

                    # ActivityWatch returns newest first; process chronologically
                    raw_events.sort(key=lambda e: str(e.get("timestamp", "")))
                    latest_ts = base_start

                    for raw in raw_events:
                        ts_str = raw.get("timestamp")
                        occ = dateutil_parser.isoparse(ts_str) if ts_str else now
                        occ_utc = ensure_utc(occ) or now
                        if occ_utc > latest_ts:
                            latest_ts = occ_utc

                        data = raw.get("data") or {}
                        duration_sec = int(round(float(raw.get("duration") or 0)))
                        raw_id = str(raw.get("id") or f"{int(occ_utc.timestamp())}")
                        event_id = f"aw:{bid}:{raw_id}"

                        is_afk_bucket = "afk" in bid.lower() or "status" in data and "app" not in data
                        if is_afk_bucket:
                            afk_status = str(data.get("status", "not-afk"))
                            normalized.append(
                                NormalizedActivityEvent(
                                    event_id=event_id,
                                    event_type="activity.afk_changed",
                                    source=self.source,
                                    application="system_afk",
                                    window_title=afk_status,
                                    is_afk=(afk_status == "afk"),
                                    duration_seconds=duration_sec,
                                    occurred_at=occ_utc,
                                    source_record_id=raw_id,
                                    metadata={"bucket_id": bid, "afk_status": afk_status},
                                )
                            )
                        else:
                            app = str(data.get("app") or ("browser" if "url" in data else "unknown")).strip()
                            title = str(data.get("title") or "").strip() or None
                            browser_url = str(data.get("url") or "").strip() or None
                            if _is_denied_app(app, f"{title or ''} {browser_url or ''}".strip(), denied):
                                continue
                            # Only derive content_label from explicit URL (never guess from title alone)
                            content_label = (
                                detect_verified_content_label(app, title, None, browser_url)
                                if browser_url
                                else None
                            )
                            normalized.append(
                                NormalizedActivityEvent(
                                    event_id=event_id,
                                    event_type="activity.content_detected" if content_label else "activity.window_changed",
                                    source=self.source,
                                    application=app,
                                    window_title=title,
                                    content_label=content_label,
                                    duration_seconds=duration_sec,
                                    occurred_at=occ_utc,
                                    source_record_id=raw_id,
                                    metadata={"bucket_id": bid, "url": browser_url} if browser_url else {"bucket_id": bid},
                                )
                            )
                        total_ingested += 1

                    cur.last_event_timestamp = latest_ts
                    cur.events_ingested += len(raw_events)
                    cur.last_status = "ok"
                    cur.last_error = None
                    cur.last_poll_at = now
                    db.flush()

                health = CollectorHealth(
                    source=self.source,
                    enabled=True,
                    connected=True,
                    status="ok",
                    endpoint=self.base_url,
                    buckets_or_streams=target_buckets,
                    events_ingested=total_ingested,
                    last_poll_at=now,
                )
                return normalized, health

        except Exception as exc:
            cur = self._get_cursor(db, "_service")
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
