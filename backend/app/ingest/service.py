"""Replays raw collector payloads through the existing ActivityWatch / Screenpipe adapters.

Desktop agents sit next to the collectors and only *forward* what those tools returned. All
normalisation, denied-app filtering, redaction, the screen-observation permission gate and cursor
bookkeeping stay in the Python adapters: we serve the raw payload to them through an in-process
`httpx.MockTransport` that imitates the collector's REST API.
"""
from __future__ import annotations

import asyncio
import json
from datetime import timedelta
from typing import Any

import httpx
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.infrastructure.db import ensure_utc, utc_now
from app.events.dispatcher import dispatcher
from app.events.contracts import DomainEventEnvelope, ProvenanceMeta
from app.infrastructure.models import ActivityObservation, CollectorCursor, PermissionGrant
from app.integrations.base import NormalizedActivityEvent
from app.infrastructure.sse import sse_broker
from app.infrastructure.telemetry import get_or_create_settings, record_telemetry
from app.integrations.activitywatch.adapter import ActivityWatchAdapter
from app.integrations.collector_manager import CollectorManager, collector_manager, prune_expired_observations
from app.integrations.screenpipe.adapter import ScreenpipeAdapter

# Events older than this are history being synced after an offline period, not live activity:
# they are stored with their real timestamps but never trigger interventions.
BACKFILL_AFTER = timedelta(minutes=20)
MAX_AW_EVENTS_PER_BUCKET = 1000
MAX_SP_ITEMS = 500

_ingest_lock = asyncio.Lock()


class ActivityWatchPayload(BaseModel):
    """What the agent read from the local ActivityWatch server."""

    buckets: dict[str, dict[str, Any]] = Field(default_factory=dict)
    events: dict[str, list[dict[str, Any]]] = Field(default_factory=dict)


class ScreenpipePayload(BaseModel):
    """The JSON body of Screenpipe's `GET /search` response."""

    data: list[dict[str, Any]] = Field(default_factory=list)


class RawIngestBatch(BaseModel):
    device_id: str = Field(default="desktop", max_length=120)
    batch_id: str | None = Field(default=None, max_length=120)
    activitywatch: ActivityWatchPayload | None = None
    screenpipe: ScreenpipePayload | None = None


def _aw_transport(payload: ActivityWatchPayload) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rstrip("/")
        if path == "/api/0/info":
            return httpx.Response(200, json={"hostname": "remote-agent", "version": "replay"})
        if path == "/api/0/buckets":
            return httpx.Response(200, json=payload.buckets)
        if path.startswith("/api/0/buckets/") and path.endswith("/events"):
            bucket_id = path[len("/api/0/buckets/") : -len("/events")]
            return httpx.Response(200, json=payload.events.get(bucket_id, [])[:MAX_AW_EVENTS_PER_BUCKET])
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.MockTransport(handler)


def _sp_transport(payload: ScreenpipePayload) -> httpx.MockTransport:
    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.rstrip("/")
        if path == "/health":
            return httpx.Response(200, json={"status": "healthy"})
        if path == "/search":
            return httpx.Response(200, json={"data": payload.data[:MAX_SP_ITEMS]})
        return httpx.Response(404, json={"detail": "not found"})

    return httpx.MockTransport(handler)


def record_backfill(db: Session, events: list[NormalizedActivityEvent]) -> int:
    """Persist historical events with their real timestamps; no interventions, no LLM. Idempotent."""
    stored = 0
    for ev in events:
        envelope = DomainEventEnvelope(
            event_id=ev.event_id,
            event_type=ev.event_type,
            occurred_at=ev.occurred_at or utc_now(),
            source=ev.source,
            payload={
                "application": ev.application,
                "window_title": ev.window_title,
                "content_label": ev.content_label,
                "duration_seconds": ev.duration_seconds,
                "is_afk": ev.is_afk,
                "backfill": True,
            },
            provenance=ProvenanceMeta(kind="observed", source_record_id=ev.source_record_id),
        )
        _row, created = dispatcher.emit(db, envelope)
        if not created:
            continue
        db.add(
            ActivityObservation(
                source=ev.source,
                application=ev.application,
                window_title=ev.window_title,
                content_label=ev.content_label,
                duration_seconds=ev.duration_seconds,
                interpretation_label=None,
                provenance="direct_observation",
                observed_at=ensure_utc(ev.occurred_at) or utc_now(),
            )
        )
        stored += 1
    db.flush()
    return stored


def _split_backfill(events: list[NormalizedActivityEvent]) -> tuple[list[NormalizedActivityEvent], list[NormalizedActivityEvent]]:
    cutoff = utc_now() - BACKFILL_AFTER
    live: list[NormalizedActivityEvent] = []
    old: list[NormalizedActivityEvent] = []
    for ev in events:
        ts = ensure_utc(ev.occurred_at)
        (old if ts is not None and ts < cutoff else live).append(ev)
    return live, old


def get_cursors(db: Session) -> dict[str, Any]:
    """Where the server has got to per source, so an agent can resume with only what is newer."""
    rows = db.query(CollectorCursor).all()
    aw: dict[str, str | None] = {}
    sp: str | None = None
    for r in rows:
        ts = ensure_utc(r.last_event_timestamp)
        iso = ts.isoformat() if ts else None
        if r.source == "activitywatch" and not r.bucket_id.startswith("_"):
            aw[r.bucket_id] = iso
        elif r.source == "screenpipe" and r.bucket_id == "ocr_stream":
            sp = iso
    st = get_or_create_settings(db)
    # Read-only peek (no audit row): lets agents skip screen capture the server would refuse anyway.
    grant = db.query(PermissionGrant).filter(PermissionGrant.action_type == "observe_screen_context").first()
    return {
        "activitywatch": aw,
        "screenpipe": sp,
        "screenpipe_permitted": bool(grant and grant.granted),
        "denied_apps": list(st.denied_apps or []),
        "monitoring_paused": bool(st.monitoring_paused),
        "activitywatch_enabled": bool(st.activitywatch_enabled),
        "screenpipe_enabled": bool(st.screenpipe_enabled),
        "server_time": utc_now().isoformat(),
    }


async def ingest_raw(
    db: Session,
    batch: RawIngestBatch,
    *,
    manager: CollectorManager | None = None,
) -> dict[str, Any]:
    mgr = manager or collector_manager
    async with _ingest_lock:
        st = get_or_create_settings(db)
        if st.monitoring_paused:
            return {"paused": True, "ingested": 0, "interventions": 0, "sources": {}, "cursors": get_cursors(db)}

        ingested = 0
        interventions = 0
        backfilled = 0
        report: dict[str, Any] = {}
        urgent = mgr._get_urgent_task_titles(db)

        if batch.activitywatch is not None and st.activitywatch_enabled:
            adapter = ActivityWatchAdapter(base_url="http://aw.invalid", transport=_aw_transport(batch.activitywatch))
            events, health = await adapter.poll(db, denied_apps=st.denied_apps)
            report["activitywatch"] = mgr._health_dict(health)
            record_telemetry(
                db, metric_type="collector_ingest", component="activitywatch", ok=health.connected, detail_code=health.status
            )
            db.commit()
            live, old = _split_backfill(events)
            backfilled += record_backfill(db, old)
            db.commit()
            n, i = await mgr.process_aw_events(
                db, live, coalesce=False, send_os_notifications=False, urgent_tasks=urgent
            )
            ingested += n
            interventions += i

        if batch.screenpipe is not None and st.screenpipe_enabled:
            adapter_sp = ScreenpipeAdapter(base_url="http://sp.invalid", transport=_sp_transport(batch.screenpipe))
            events, health = await adapter_sp.poll(db, enabled=True, denied_apps=st.denied_apps)
            report["screenpipe"] = mgr._health_dict(health)
            record_telemetry(
                db, metric_type="collector_ingest", component="screenpipe", ok=health.connected, detail_code=health.status
            )
            db.commit()
            live_sp, old_sp = _split_backfill(events)
            backfilled += record_backfill(db, old_sp)
            db.commit()
            n, i = await mgr.process_sp_events(db, live_sp, send_os_notifications=False, urgent_tasks=urgent)
            ingested += n
            interventions += i

        if ingested > 0 or backfilled > 0:
            sse_broker.publish(
                "activity.recorded",
                {
                    "ingested": ingested + backfilled,
                    "interventions": interventions,
                    "device_id": batch.device_id,
                },
            )
        prune_expired_observations(db, st.retention_days)
        db.commit()
        return {
            "paused": False,
            "ingested": ingested + backfilled,
            "live": ingested,
            "backfilled": backfilled,
            "interventions": interventions,
            "batch_id": batch.batch_id,
            "sources": report,
            "cursors": get_cursors(db),
        }


def encode(obj: Any) -> str:
    return json.dumps(obj, default=str)
