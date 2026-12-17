"""Tests for ActivityWatch web/window collection, Screenpipe permission sync, and agentic interventions."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.history import service as history_svc
from app.infrastructure.cache import InMemoryCacheBackend
from app.infrastructure.db import get_db, utc_now
from app.infrastructure.models import ActivityObservation, Intervention
from app.infrastructure.telemetry import get_or_create_settings
from app.integrations.base import NormalizedActivityEvent
from app.integrations.collector_manager import CollectorManager
from app.interventions.pipeline import process_activity_event
from app.main import create_app
from app.tasks import service as tasks_svc


class AgenticScreenProvider:
    def __init__(self, *, label: str = "possible_drift", level: int = 2, message: str = "You've been on YouTube Shorts for 25m while CreateX Hackathon is due tomorrow. Ready to switch back?") -> None:
        self.label = label
        self.level = level
        self.message = message
        self.calls: list[str] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="agentic", model="agentic-8b")

    async def complete_json(
        self,
        *,
        capability: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        json_schema: dict[str, Any],
        demos: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.calls.append(capability)
        if capability == "activity_interpretation":
            return ProviderResponse(
                content={"label": self.label, "ask_user": self.label == "possible_drift"},
                model="agentic-8b",
                latency_ms=2.0,
            )
        if capability == "intervention_assessment":
            return ProviderResponse(
                content={"level": self.level, "urgency": "high" if self.level >= 2 else "low"},
                model="agentic-8b",
                latency_ms=2.0,
            )
        if capability == "intervention_message":
            return ProviderResponse(
                content={"message": self.message},
                model="agentic-8b",
                latency_ms=2.0,
            )
        raise KeyError(capability)


def test_observe_screen_context_permission_syncs_screenpipe_enabled(db_session) -> None:
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    res_on = client.post(
        "/api/v1/permissions",
        json={"action_type": "observe_screen_context", "granted": True, "auto_execute": False, "allowlist": []},
    )
    assert res_on.status_code == 200
    assert get_or_create_settings(db_session).screenpipe_enabled is True

    res_off = client.post(
        "/api/v1/permissions",
        json={"action_type": "observe_screen_context", "granted": False, "auto_execute": False, "allowlist": []},
    )
    assert res_off.status_code == 200
    assert get_or_create_settings(db_session).screenpipe_enabled is False


@pytest.mark.asyncio
async def test_activitywatch_web_bucket_and_cumulative_duration(db_session) -> None:
    now = utc_now()
    # Seed 20 minutes of contiguous prior Chrome observations inside last 45m
    for idx in range(2):
        obs = ActivityObservation(
            source="activitywatch",
            application="Chrome",
            window_title="Reddit - r/memes",
            duration_seconds=600,
            observed_at=now - timedelta(minutes=15 - idx * 5),
        )
        db_session.add(obs)
    db_session.flush()

    def aw_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/0/buckets/":
            return httpx.Response(
                200,
                json={"aw-watcher-web-chrome": {"type": "web.tab.current"}},
            )
        if "aw-watcher-web-chrome/events" in request.url.path:
            return httpx.Response(
                200,
                json=[
                    {
                        "id": 999,
                        "timestamp": now.isoformat(),
                        "duration": 300.0,
                        "data": {
                            "app": "Chrome",
                            "title": "Funny clip - YouTube",
                            "url": "https://www.youtube.com/shorts/abc123",
                        },
                    }
                ],
            )
        return httpx.Response(404)

    tasks_svc.create_task(db_session, title="Plan CreateX Hackathon", is_important=True)
    prov = AgenticScreenProvider(label="possible_drift", level=2)
    mgr = CollectorManager(aw_transport=httpx.MockTransport(aw_handler), provider=prov)

    assert mgr._compute_continuous_duration(db_session, "Chrome", 300) == 1500
    res = await mgr.poll_once(db_session, coalesce=False, send_os_notifications=False)
    assert res["ingested"] == 1
    assert res["interventions"] == 1
    assert prov.calls == ["activity_interpretation", "intervention_assessment", "intervention_message"]


@pytest.mark.asyncio
async def test_agentic_intervention_skips_on_task_and_delivers_on_focus_drift(db_session, monkeypatch) -> None:
    monkeypatch.setattr("app.interventions.service.evaluate_delivery_policy", __import__("app.interventions.service", fromlist=["evaluate_delivery_policy"]).evaluate_delivery_policy)
    cache = InMemoryCacheBackend()
    monkeypatch.setattr("app.integrations.collector_manager.cache_backend", cache)

    tasks_svc.create_task(db_session, title="Finish Pacteus", is_important=True)
    history_svc.start_focus_session(db_session, label="Backend Focus")

    # On-task coding even with long duration must produce ZERO notifications
    on_task_prov = AgenticScreenProvider(label="on_task", level=0)
    r_ok = await process_activity_event(
        db_session,
        NormalizedActivityEvent("ag-1", "activity.window_changed", "activitywatch", "Code", "orchestrator.py", duration_seconds=2400),
        allow_llm=True,
        provider=on_task_prov,
    )
    assert r_ok["interventions"] == []

    # Verified Shorts OCR during active focus triggers 3-stage agentic intervention into active chat
    drift_prov = AgenticScreenProvider(label="possible_drift", level=2)
    r_drift = await process_activity_event(
        db_session,
        NormalizedActivityEvent(
            "ag-2",
            "activity.content_detected",
            "screenpipe",
            "Chrome",
            "YouTube Shorts",
            content_label="youtube_shorts",
            content_snippet="youtube.com/shorts/demo123",
            duration_seconds=600,
        ),
        allow_llm=True,
        provider=drift_prov,
    )
    assert len(r_drift["interventions"]) == 1
    assert r_drift["interventions"][0]["decision"] == "notify"
    assert "YouTube Shorts" in r_drift["interventions"][0]["message"]
    assert db_session.query(Intervention).count() == 1
