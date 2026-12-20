"""Activity collector manager: polls ActivityWatch & Screenpipe, coalesces bursts, enforces retention."""
from __future__ import annotations

import asyncio
from dataclasses import replace
from datetime import timedelta
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.agent.providers.base import ModelProvider
from app.agent.providers.factory import get_default_provider
from app.config import settings
from app.infrastructure.cache import cache_backend
from app.infrastructure.db import SessionLocal, ensure_utc, utc_now
from app.infrastructure.models import ActivityObservation, CollectorCursor, Task
from app.infrastructure.sse import sse_broker
from app.infrastructure.telemetry import get_or_create_settings, record_telemetry
from app.integrations.activitywatch.adapter import ActivityWatchAdapter
from app.integrations.base import CollectorHealth
from app.integrations.screenpipe.adapter import ScreenpipeAdapter
from app.interventions.pipeline import process_activity_event
from app.permissions import service as permissions_svc


def prune_expired_observations(db: Session, retention_days: int) -> int:
    if retention_days <= 0:
        return 0
    cutoff = utc_now() - timedelta(days=retention_days)
    deleted = (
        db.query(ActivityObservation)
        .filter(ActivityObservation.observed_at < cutoff)
        .delete(synchronize_session=False)
    )
    db.flush()
    return int(deleted)


class CollectorManager:
    def __init__(
        self,
        *,
        aw_transport: httpx.AsyncBaseTransport | None = None,
        sp_transport: httpx.AsyncBaseTransport | None = None,
        provider: ModelProvider | None = None,
    ) -> None:
        self._aw_transport = aw_transport
        self._sp_transport = sp_transport
        self._provider = provider
        self._task: asyncio.Task[None] | None = None
        self._stop_event = asyncio.Event()

    def _compute_continuous_duration(self, db: Session, app: str, current_dur: int) -> int:
        """Sum contiguous non-AFK time in the same application across the last 45 minutes."""
        cutoff = utc_now() - timedelta(minutes=45)
        recent = (
            db.query(ActivityObservation)
            .filter(ActivityObservation.observed_at >= cutoff)
            .order_by(ActivityObservation.observed_at.desc())
            .limit(20)
            .all()
        )
        total = max(0, current_dur)
        target_low = app.strip().lower()
        for obs in recent:
            obs_app = (obs.application or "").strip().lower()
            if obs_app == "system_afk":
                if (obs.window_title or "").strip().lower() == "afk":
                    break
                continue
            if obs_app != target_low:
                break
            total += max(0, int(obs.duration_seconds or 0))
        return total

    @staticmethod
    def _get_urgent_task_titles(db: Session) -> list[str]:
        now = utc_now()
        soon_cutoff = now + timedelta(hours=48)
        rows = (
            db.query(Task)
            .filter(Task.status.in_(["open", "in_progress", "renegotiated"]))
            .order_by(Task.due_at.asc().nulls_last())
            .limit(20)
            .all()
        )
        urgent: list[str] = []
        for t in rows:
            due = ensure_utc(t.due_at)
            if t.is_important or t.is_urgent_override or (due is not None and due <= soon_cutoff):
                urgent.append(t.title)
        return urgent[:5]

    def _build_aw(self, url: str) -> ActivityWatchAdapter:
        return ActivityWatchAdapter(base_url=url, transport=self._aw_transport)

    def _build_sp(self, url: str) -> ScreenpipeAdapter:
        return ScreenpipeAdapter(base_url=url, transport=self._sp_transport)

    def _uses_remote_agents(self) -> bool:
        """True when collectors are not polled from this process (agents push to /api/v1/ingest/*)."""
        return (
            not settings.enable_local_collectors and self._aw_transport is None and self._sp_transport is None
        )

    def _remote_status(self, db: Session, st: Any) -> dict[str, Any]:
        """Collector health derived from what remote agents last delivered."""
        now = utc_now()
        fresh_after = now - timedelta(minutes=10)
        rows = db.query(CollectorCursor).all()

        def summarize(source: str, enabled: bool, endpoint: str) -> dict[str, Any]:
            mine = [r for r in rows if r.source == source and not r.bucket_id.startswith("_")]
            polls = [ensure_utc(r.last_poll_at) for r in mine if r.last_poll_at]
            last = max(polls) if polls else None
            total = sum(int(r.events_ingested or 0) for r in mine)
            errors = [r.last_error for r in mine if r.last_error]
            if not enabled:
                status, connected = "disabled", False
            elif st.monitoring_paused:
                status, connected = "paused", False
            elif last is None:
                status, connected = "no_agent", False
            elif last < fresh_after:
                status, connected = "stale", False
            else:
                status, connected = ("permission_denied" if mine and mine[0].last_status == "permission_denied" else "ok"), True
            return {
                "source": source,
                "enabled": enabled,
                "connected": connected and status == "ok",
                "status": status,
                "endpoint": endpoint,
                "buckets_or_streams": [r.bucket_id for r in mine],
                "events_ingested": total,
                "last_poll_at": last.isoformat() if last else None,
                "error": errors[0] if errors else None,
            }

        aw = summarize("activitywatch", bool(st.activitywatch_enabled), "desktop agent")
        sp = summarize("screenpipe", bool(st.screenpipe_enabled), "desktop agent")
        screen_grant = permissions_svc.authorize(db, "observe_screen_context", actor="status_check").allowed
        return {
            "monitoring_paused": st.monitoring_paused,
            "screen_observation_active": bool(sp["connected"] and screen_grant),
            "denied_apps": st.denied_apps,
            "retention_days": st.retention_days,
            "mode": "remote_agents",
            "sources": {"activitywatch": aw, "screenpipe": sp},
        }

    async def get_status(self, db: Session) -> dict[str, Any]:
        st = get_or_create_settings(db)
        if self._uses_remote_agents():
            return self._remote_status(db, st)
        aw = self._build_aw(st.activitywatch_url)
        sp = self._build_sp(st.screenpipe_url)

        aw_health = await aw.health_check(enabled=st.activitywatch_enabled, paused=st.monitoring_paused)
        sp_health = await sp.health_check(db, enabled=st.screenpipe_enabled, paused=st.monitoring_paused)

        screen_grant = permissions_svc.authorize(db, "observe_screen_context", actor="status_check").allowed
        screen_observation_active = bool(
            st.screenpipe_enabled
            and not st.monitoring_paused
            and screen_grant
            and sp_health.connected
        )
        return {
            "monitoring_paused": st.monitoring_paused,
            "screen_observation_active": screen_observation_active,
            "denied_apps": st.denied_apps,
            "retention_days": st.retention_days,
            "sources": {
                "activitywatch": self._health_dict(aw_health),
                "screenpipe": self._health_dict(sp_health),
            },
        }

    @staticmethod
    def _health_dict(h: CollectorHealth) -> dict[str, Any]:
        return {
            "source": h.source,
            "enabled": h.enabled,
            "connected": h.connected,
            "status": h.status,
            "endpoint": h.endpoint,
            "buckets_or_streams": h.buckets_or_streams,
            "events_ingested": h.events_ingested,
            "last_poll_at": h.last_poll_at.isoformat() if h.last_poll_at else None,
            "error": h.error,
        }

    def _should_coalesce(self, source: str, app: str, content_label: str | None) -> bool:
        """Debounce rapid identical window ticks via cache backend (TRD §3.5, §5.2)."""
        if content_label is not None:
            return False  # Never drop explicit content detections
        key = f"coalesce:{source}:{app.lower()}"
        if cache_backend.get(key) is not None:
            return True
        cache_backend.set(key, "1", ttl_seconds=5)
        return False

    async def process_aw_events(
        self,
        db: Session,
        events: list[NormalizedActivityEvent],
        *,
        coalesce: bool = True,
        send_os_notifications: bool = True,
        urgent_tasks: list[str] | None = None,
    ) -> tuple[int, int]:
        """Run normalized ActivityWatch events through the pipeline. Returns (ingested, interventions)."""
        ingested = 0
        interventions = 0
        urgent = urgent_tasks if urgent_tasks is not None else self._get_urgent_task_titles(db)
        llm_provider = self._provider or get_default_provider()
        for ev in events:
            if coalesce and ev.duration_seconds < 60 and self._should_coalesce(ev.source, ev.application, ev.content_label):
                continue
            cont_dur = (
                0
                if ev.is_afk or ev.application == "system_afk"
                else self._compute_continuous_duration(db, ev.application, ev.duration_seconds)
            )
            res = await process_activity_event(
                db,
                ev,
                allow_llm=True,
                provider=llm_provider,
                continuous_duration_seconds=cont_dur,
                urgent_tasks=urgent,
                content_snippet=ev.content_snippet,
                send_os_notification=send_os_notifications,
            )
            db.commit()
            if not res["deduplicated"]:
                ingested += 1
                interventions += len(res["interventions"])
        return ingested, interventions

    async def process_sp_events(
        self,
        db: Session,
        events: list[NormalizedActivityEvent],
        *,
        send_os_notifications: bool = True,
        urgent_tasks: list[str] | None = None,
    ) -> tuple[int, int]:
        """Run normalized Screenpipe events through the pipeline. Returns (ingested, interventions)."""
        ingested = 0
        interventions = 0
        urgent = urgent_tasks if urgent_tasks is not None else self._get_urgent_task_titles(db)
        llm_provider = self._provider or get_default_provider()
        for ev in events:
            if ev.application.lower() == "unknown":
                cutoff = utc_now() - timedelta(minutes=2)
                recent_aw = (
                    db.query(ActivityObservation)
                    .filter(
                        ActivityObservation.source == "activitywatch",
                        ActivityObservation.application != "system_afk",
                        ActivityObservation.observed_at >= cutoff,
                    )
                    .order_by(ActivityObservation.observed_at.desc())
                    .first()
                )
                if recent_aw is not None and recent_aw.application:
                    ev = replace(
                        ev,
                        application=recent_aw.application,
                        window_title=ev.window_title or recent_aw.window_title,
                    )
            cont_dur = self._compute_continuous_duration(db, ev.application, ev.duration_seconds)
            res = await process_activity_event(
                db,
                ev,
                allow_llm=True,
                provider=llm_provider,
                continuous_duration_seconds=cont_dur,
                urgent_tasks=urgent,
                content_snippet=ev.content_snippet,
                send_os_notification=send_os_notifications,
            )
            db.commit()
            if not res["deduplicated"]:
                ingested += 1
                interventions += len(res["interventions"])
        return ingested, interventions

    async def poll_once(
        self,
        db: Session,
        *,
        coalesce: bool = True,
        send_os_notifications: bool = True,
    ) -> dict[str, Any]:
        st = get_or_create_settings(db)
        if st.monitoring_paused:
            return {"paused": True, "ingested": 0, "interventions": 0, "sources": {}}

        ingested = 0
        interventions = 0
        sources_report: dict[str, Any] = {}
        urgent_tasks = self._get_urgent_task_titles(db)

        if st.activitywatch_enabled:
            aw = self._build_aw(st.activitywatch_url)
            events, aw_health = await aw.poll(db, denied_apps=st.denied_apps)
            sources_report["activitywatch"] = self._health_dict(aw_health)
            record_telemetry(
                db,
                metric_type="collector_poll",
                component="activitywatch",
                ok=aw_health.connected,
                detail_code=aw_health.status,
            )
            # Commit cursor/telemetry updates before event processing so SQLite write locks
            # are never held across multi-second LLM calls.
            db.commit()
            n, i = await self.process_aw_events(
                db, events, coalesce=coalesce, send_os_notifications=send_os_notifications, urgent_tasks=urgent_tasks
            )
            ingested += n
            interventions += i

        if st.screenpipe_enabled:
            sp = self._build_sp(st.screenpipe_url)
            events, sp_health = await sp.poll(db, enabled=True, denied_apps=st.denied_apps)
            sources_report["screenpipe"] = self._health_dict(sp_health)
            record_telemetry(
                db,
                metric_type="collector_poll",
                component="screenpipe",
                ok=sp_health.connected,
                detail_code=sp_health.status,
            )
            db.commit()
            n, i = await self.process_sp_events(
                db, events, send_os_notifications=send_os_notifications, urgent_tasks=urgent_tasks
            )
            ingested += n
            interventions += i

        if ingested > 0:
            sse_broker.publish("activity.recorded", {"ingested": ingested, "interventions": interventions})

        pruned = prune_expired_observations(db, st.retention_days)
        return {
            "paused": False,
            "ingested": ingested,
            "interventions": interventions,
            "pruned_observations": pruned,
            "sources": sources_report,
        }

    async def _loop(self, interval_seconds: int) -> None:
        from app.chat import service as chat_svc
        from app.companion import engagement as engagement_mgr
        from app.jobs import scheduler as job_scheduler
        from app.reminders import service as reminders_svc

        tick = 0
        while not self._stop_event.is_set():
            try:
                with SessionLocal() as db:
                    if settings.enable_local_collectors:
                        await self.poll_once(db, coalesce=True, send_os_notifications=True)
                    reminders_svc.fire_due_reminders(db, send_os_notifications=True)
                    engagement_mgr.evaluate_due_progress_checks(db)
                    if tick % 4 == 0:
                        chat_svc.ensure_daily_greeting_if_due(db)
                        job_scheduler.run_due_jobs(db)
                    db.commit()
                if tick % 20 == 0:  # about every 5 minutes; the mentor itself decides whether to say anything
                    from app.mentor import engine as mentor_engine

                    with SessionLocal() as db:
                        await mentor_engine.tick(db)
                        db.commit()
            except Exception:
                pass
            tick += 1
            try:
                await asyncio.wait_for(self._stop_event.wait(), timeout=interval_seconds)
            except asyncio.TimeoutError:
                continue

    def start(self, interval_seconds: int = 15) -> None:
        if self._task is None or self._task.done():
            self._stop_event.clear()
            self._task = asyncio.create_task(self._loop(interval_seconds))

    async def stop(self) -> None:
        self._stop_event.set()
        if self._task is not None and not self._task.done():
            self._task.cancel()
            try:
                await self._task
            except asyncio.CancelledError:
                pass


collector_manager = CollectorManager()
