"""Tests for qwen3.5-4b reasoning support, Wayland/X11 ActivityWatch watcher, ongoing duration tracking & Screenpipe enrichment."""
from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, TextPart
from pydantic_ai.models.function import AgentInfo, FunctionModel

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider
from app.config import settings
from app.infrastructure.db import utc_now
from app.infrastructure.models import ActivityObservation, DomainEvent
from app.infrastructure.telemetry import get_or_create_settings
from app.integrations.activitywatch.adapter import ActivityWatchAdapter
from app.integrations.activitywatch.watcher import ActivityWatchWatcher
from app.integrations.base import NormalizedActivityEvent
from app.integrations.collector_manager import CollectorManager
from app.interventions.pipeline import process_activity_event
from app.permissions import service as permissions_svc


@pytest.mark.asyncio
async def test_reasoning_model_strips_think_blocks_and_uses_large_token_budget() -> None:
    captured_settings: list[dict] = []

    def responder(messages, info: AgentInfo):
        captured_settings.append(dict(info.model_settings or {}))
        return ModelResponse(
            parts=[
                TextPart(
                    "<think>\nLet me analyze what the user wants step by step.\n</think>\n"
                    "Clean answer without leaked reasoning."
                )
            ]
        )

    assert settings.llm_model == "qwen3.5-4b"
    assert settings.llm_reasoning_mode == "hybrid"
    assert settings.llm_top_k == 20
    assert settings.llm_presence_penalty == 1.5
    assert settings.llm_max_tokens_json >= 1024
    assert settings.llm_max_tokens_text >= 1024

    provider = PydanticAIProvider(pydantic_model=FunctionModel(responder), model_name="qwen3.5-4b")
    resp = await provider.complete_text(system_prompt="Be concise.", user_prompt="Hello")
    assert resp.content == "Clean answer without leaked reasoning."
    assert "<think>" not in resp.content
    assert captured_settings[0].get("max_tokens", 0) >= 1024

    resp_reason = await provider.complete_text(system_prompt="Plan carefully.", user_prompt="What next?", reasoning=True)
    assert resp_reason.content == "Clean answer without leaked reasoning."
    assert captured_settings[1].get("max_tokens", 0) >= 4096

    # Verify live OpenAI/LM Studio Unsloth hybrid settings without custom_model override
    live_provider = PydanticAIProvider(model_name="qwen3.5-4b")
    from app.agent.providers.openai_compat import should_use_thinking

    fast_json_ms = live_provider._build_model_settings(use_thinking=should_use_thinking("intent_routing"), is_json=True)
    assert fast_json_ms["extra_body"] == {"top_k": 20, "reasoning_effort": "none"}
    assert fast_json_ms["temperature"] == 0.0
    assert fast_json_ms["top_p"] == 1.0
    assert fast_json_ms["presence_penalty"] == 0.0

    fast_text_ms = live_provider._build_model_settings(use_thinking=False, is_json=False)
    assert fast_text_ms["extra_body"] == {"top_k": 20, "reasoning_effort": "none"}
    assert fast_text_ms["temperature"] == 0.7
    assert fast_text_ms["top_p"] == 0.8
    assert fast_text_ms["presence_penalty"] == 1.5

    think_ms = live_provider._build_model_settings(use_thinking=should_use_thinking(None, explicit_reasoning=True), is_json=False)
    assert think_ms["extra_body"] == {"top_k": 20, "reasoning_effort": "low"}
    assert think_ms["temperature"] == 1.0
    assert think_ms["top_p"] == 0.95
    assert think_ms["max_tokens"] == 4096


@pytest.mark.asyncio
async def test_activitywatch_watcher_creates_buckets_and_sends_heartbeats() -> None:
    requests_seen: list[tuple[str, str, dict]] = []

    def aw_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        requests_seen.append((request.method, str(request.url.path), body))
        return httpx.Response(200, json={})

    watcher = ActivityWatchWatcher(
        base_url="http://localhost:5600",
        hostname="test-host",
        transport=httpx.MockTransport(aw_handler),
        window_detector=lambda: ("Code", "orchestrator.py — personal_os"),
        idle_detector=lambda: 2.5,
    )
    res = await watcher.poll_once()

    assert res["afk_sent"] is True
    assert res["window_sent"] is True
    assert res["is_afk"] is False
    assert res["app"] == "Code"

    paths = [p for _, p, _ in requests_seen]
    assert "/api/0/buckets/aw-watcher-window_test-host" in paths
    assert "/api/0/buckets/aw-watcher-afk_test-host" in paths
    assert "/api/0/buckets/aw-watcher-afk_test-host/heartbeat" in paths
    assert "/api/0/buckets/aw-watcher-window_test-host/heartbeat" in paths

    win_hb = next(b for _, p, b in requests_seen if p.endswith("aw-watcher-window_test-host/heartbeat"))
    assert win_hb["data"] == {"app": "Code", "title": "orchestrator.py — personal_os"}


@pytest.mark.asyncio
async def test_ongoing_activitywatch_event_updates_duration_and_triggers_intervention(db_session) -> None:
    class MockAgentProvider:
        async def health_check(self) -> ProviderHealth:
            return ProviderHealth(available=True, provider="mock", model="qwen3.5-4b")

        async def complete_json(self, *, capability: str, **_kwargs) -> ProviderResponse:
            if capability == "activity_interpretation":
                return ProviderResponse(content={"label": "possible_drift", "ask_user": False}, model="qwen3.5-4b", latency_ms=1.0)
            if capability == "intervention_assessment":
                return ProviderResponse(content={"level": 2, "urgency": "high"}, model="qwen3.5-4b", latency_ms=1.0)
            if capability == "intervention_message":
                return ProviderResponse(content={"message": "21m on Chrome (Reddit) — Plan CreateX due soon. Back to planning?"}, model="qwen3.5-4b", latency_ms=1.0)
            raise KeyError(capability)

    provider = MockAgentProvider()
    now = utc_now()

    from app.tasks import service as tasks_svc
    tasks_svc.create_task(db_session, title="Plan CreateX", due_at=now + timedelta(hours=12), is_important=True)

    # First tick: 15s (below 900s assessment threshold, creates 1 ActivityObservation)
    ev1 = NormalizedActivityEvent(
        event_id="aw:aw-watcher-window_test:42",
        event_type="activity.window_changed",
        source="activitywatch",
        application="Chrome",
        window_title="Reddit r/funny",
        content_label=None,
        duration_seconds=15,
        occurred_at=now,
        source_record_id="42",
    )
    r1 = await process_activity_event(db_session, ev1, allow_llm=True, provider=provider, urgent_tasks=["Plan CreateX"])
    assert r1["deduplicated"] is False
    assert r1["interventions"] == []
    assert db_session.query(ActivityObservation).count() == 1

    # Ongoing update on same ActivityWatch event id: 21 minutes (1260s >= 900s threshold)
    ev2 = NormalizedActivityEvent(
        event_id="aw:aw-watcher-window_test:42",
        event_type="activity.window_changed",
        source="activitywatch",
        application="Chrome",
        window_title="Reddit r/funny",
        content_label=None,
        duration_seconds=1260,
        occurred_at=now + timedelta(minutes=21),
        source_record_id="42",
    )
    r2 = await process_activity_event(
        db_session,
        ev2,
        allow_llm=True,
        provider=provider,
        stated_intent="Finish Plan CreateX",
        continuous_duration_seconds=1260,
        urgent_tasks=["Plan CreateX"],
    )
    assert db_session.query(ActivityObservation).count() == 1
    assert db_session.query(DomainEvent).filter(DomainEvent.event_id == "aw:aw-watcher-window_test:42").count() == 1
    obs = db_session.query(ActivityObservation).first()
    assert obs is not None and obs.duration_seconds == 1260
    assert len(r2["interventions"]) == 1


@pytest.mark.asyncio
async def test_screenpipe_skips_blank_frames_and_enriches_from_activitywatch(db_session) -> None:
    st = get_or_create_settings(db_session)
    st.screenpipe_enabled = True
    st.activitywatch_enabled = True
    permissions_svc.set_grant(db_session, "observe_screen_context", granted=True)
    db_session.flush()

    now_iso = datetime.now(timezone.utc).isoformat()

    def aw_handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/api/0/buckets/":
            return httpx.Response(200, json={"aw-watcher-window_host": {"type": "currentwindow"}})
        return httpx.Response(
            200,
            json=[
                {
                    "id": 9,
                    "timestamp": now_iso,
                    "duration": 20.0,
                    "data": {"app": "Code", "title": "docker-compose.yml"},
                }
            ],
        )

    def sp_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "data": [
                    {
                        "content": {
                            "frame_id": "blank1",
                            "app_name": "",
                            "window_name": "",
                            "text": "",
                            "timestamp": now_iso,
                        }
                    },
                    {
                        "content": {
                            "frame_id": "ocr2",
                            "app_name": "",
                            "window_name": "",
                            "text": "services: backend build: ./backend",
                            "timestamp": now_iso,
                        }
                    },
                ]
            },
        )

    mgr = CollectorManager(
        aw_transport=httpx.MockTransport(aw_handler),
        sp_transport=httpx.MockTransport(sp_handler),
    )
    res = await mgr.poll_once(db_session, coalesce=False, send_os_notifications=False)
    assert res["ingested"] == 2
    rows = db_session.query(ActivityObservation).order_by(ActivityObservation.id.asc()).all()
    assert len(rows) == 2
    sp_row = next(r for r in rows if r.source == "screenpipe")
    assert sp_row.application == "Code"
    assert sp_row.window_title == "docker-compose.yml"


@pytest.mark.asyncio
async def test_chat_turn_persists_work_trace_and_emits_progress(db_session, monkeypatch) -> None:
    from app.agent.runtime import orchestrator
    from app.infrastructure.sse import sse_broker

    published: list[tuple[str, dict]] = []
    monkeypatch.setattr(sse_broker, "publish", lambda et, data=None: published.append((et, dict(data or {}))))

    class MockWorkProvider:
        def __init__(self, *, with_reasoning: bool) -> None:
            self.with_reasoning = with_reasoning

        async def health_check(self) -> ProviderHealth:
            return ProviderHealth(available=True, provider="mock", model="qwen3.5-4b")

        async def complete_json(self, *, capability: str, **_kwargs) -> ProviderResponse:
            if capability == "intent_routing":
                return ProviderResponse(
                    content={"intents": ["general_chat"], "needs_clarification": False},
                    model="qwen3.5-4b",
                    latency_ms=5.0,
                    reasoning_text="Routed as casual greeting" if self.with_reasoning else None,
                )
            raise KeyError(capability)

        async def complete_text(self, **_kwargs) -> ProviderResponse:
            return ProviderResponse(
                content="Doing great! How is your project going?",
                model="qwen3.5-4b",
                latency_ms=8.0,
                reasoning_text="Kept reply warm and concise." if self.with_reasoning else None,
            )

    # 1. Fast non-thinking turn -> "Worked for ..."
    r_fast = await orchestrator.handle_chat_message(
        db_session,
        content="Hi there!",
        provider=MockWorkProvider(with_reasoning=False),
    )
    wt_fast = r_fast["assistant_message"].metadata_json["work_trace"]
    assert wt_fast["used_reasoning"] is False
    assert wt_fast["summary"].startswith("Worked for ")
    assert wt_fast["reasoning_text"] is None
    assert len(wt_fast["steps"]) >= 2
    assert any(et == "chat.progress" and d.get("status") == "running" for et, d in published)
    assert any(et == "chat.progress" and d.get("status") == "done" for et, d in published)

    # 2. Thinking turn -> "Thought for ..." + persisted reasoning_text
    published.clear()
    r_think = await orchestrator.handle_chat_message(
        db_session,
        content="Hello again!",
        conversation_id=r_fast["conversation_id"],
        provider=MockWorkProvider(with_reasoning=True),
    )
    wt_think = r_think["assistant_message"].metadata_json["work_trace"]
    assert wt_think["used_reasoning"] is True
    assert wt_think["summary"].startswith("Thought for ")
    assert "Kept reply warm and concise." in (wt_think["reasoning_text"] or "")
    assert len(wt_think["steps"]) >= 2
