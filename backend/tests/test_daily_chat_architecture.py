"""Tests for Daily Chat singleton, centralized interventions, and cross-chat contextual continuity."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.chat import service as chat_svc
from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.goals import service as goals_svc
from app.history import service as history_svc
from app.infrastructure.db import get_db, utc_now
from app.infrastructure.models import Conversation, Message
from app.integrations.base import NormalizedActivityEvent
from app.interventions import service as intervention_svc
from app.interventions.pipeline import process_activity_event
from app.jobs import workflow_runtime as wf_rt
from app.main import app
from app.onboarding import service as onboarding_svc
from app.ongoing import service as ongoing_svc
from app.tasks import service as tasks_svc


class ContinuityCaptureProvider:
    def __init__(self, intents: list[str] | None = None) -> None:
        self.intents = intents or ["general_chat"]
        self.text_prompts: list[tuple[str, str]] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="fake", model="fake-model")

    async def complete_json(self, *, capability: str, **_kwargs: Any) -> ProviderResponse:
        if capability == "intent_routing":
            return ProviderResponse(
                content={"intents": self.intents, "needs_clarification": False},
                model="fake-model",
                latency_ms=2.0,
            )
        if capability == "context_sync":
            return ProviderResponse(
                content={"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
                model="fake-model",
                latency_ms=2.0,
            )
        if capability == "memory_extraction":
            return ProviderResponse(content={"memories": []}, model="fake-model", latency_ms=2.0)
        if capability == "core_evidence_classification":
            return ProviderResponse(content={"links": [], "needs_more_info": False}, model="fake-model", latency_ms=2.0)
        if capability == "commitment_extraction":
            return ProviderResponse(content={"items": []}, model="fake-model", latency_ms=2.0)
        raise KeyError(capability)

    async def complete_text(self, *, system_prompt: str, user_prompt: str, **_kwargs: Any) -> ProviderResponse:
        self.text_prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content="Acknowledged.", model="fake-model", latency_ms=2.0)


def test_daily_chat_singleton_api_protection_and_db_constraint(db_session) -> None:
    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        # Repeated calls to GET /chat/daily return the exact same persistent Daily Chat
        d1 = client.get("/api/v1/chat/daily")
        d2 = client.get("/api/v1/chat/daily")
        assert d1.status_code == 200 and d2.status_code == 200
        daily_id = d1.json()["id"]
        assert d2.json()["id"] == daily_id
        assert d1.json()["kind"] == "daily"
        assert d1.json()["is_protected"] is True

        # Creating an additional Daily Chat or Onboarding Chat is rejected with 409
        for forbidden_kind in ("daily", "daily_chat", "onboarding"):
            r_bad = client.post("/api/v1/chat/conversations", json={"kind": forbidden_kind})
            assert r_bad.status_code == 409

        # Sending a message with kind="daily" rejects duplicating Daily Chat and uses the singleton
        assert client.delete(f"/api/v1/chat/conversations/{daily_id}").status_code == 403

        # Specialized workspace types can be created normally
        for sp_kind in ("planning", "learning", "working", "reflection", "custom"):
            r_ok = client.post("/api/v1/chat/conversations", json={"kind": sp_kind})
            assert r_ok.status_code == 200
            assert r_ok.json()["kind"] == sp_kind

        # DB partial unique index enforces at most one kind='daily' row per calendar date
        today_str = chat_svc.get_local_date_str(db_session)
        with pytest.raises(IntegrityError):
            db_session.add(
                Conversation(title="Duplicate Daily Same Day", kind="daily", daily_date=today_str, is_protected=True)
            )
            db_session.flush()
        db_session.rollback()

        # Floating window max-size settings persist & validate bounds cleanly
        st_get = client.get("/api/v1/settings")
        assert st_get.status_code == 200
        assert st_get.json()["floating_max_width"] == 560
        assert st_get.json()["floating_max_height"] == 760
        st_patch = client.patch("/api/v1/settings", json={"floating_max_width": 640, "floating_max_height": 820})
        assert st_patch.status_code == 200
        assert st_patch.json()["floating_max_width"] == 640
        assert st_patch.json()["floating_max_height"] == 820
    finally:
        app.dependency_overrides.pop(get_db, None)


def test_daily_greeting_once_per_day_and_forms_new_daily_chat_per_day(db_session) -> None:
    day1 = utc_now().replace(hour=9, minute=0, second=0, microsecond=0)
    daily_day1, created = chat_svc.ensure_daily_conversation(db_session, now_utc=day1)
    assert created is True

    g1 = chat_svc.ensure_daily_greeting_if_due(db_session, now_utc=day1)
    assert g1 is not None
    assert g1["first_login_today"] is True

    # Calling again the same local day does NOT duplicate the greeting
    g1_repeat = chat_svc.ensure_daily_greeting_if_due(db_session, now_utc=day1 + timedelta(hours=3))
    assert g1_repeat is None

    # Calling on the next local day creates a NEW Daily Chat for day 2 and posts its greeting there
    day2 = day1 + timedelta(days=1)
    g2 = chat_svc.ensure_daily_greeting_if_due(db_session, now_utc=day2)
    assert g2 is not None
    assert g2["first_login_today"] is True

    daily_day2, created2 = chat_svc.ensure_daily_conversation(db_session, now_utc=day2)
    assert created2 is False
    assert daily_day2.id != daily_day1.id
    assert daily_day2.daily_date != daily_day1.daily_date

    prev_days = chat_svc.list_previous_daily_conversations(db_session, now_utc=day2)
    assert [c.id for c in prev_days] == [daily_day1.id]

    msgs1 = orchestrator.get_messages(db_session, daily_day1.id)
    msgs2 = orchestrator.get_messages(db_session, daily_day2.id)
    assert len([m for m in msgs1 if (m.metadata_json or {}).get("category") == "daily_greeting"]) == 1
    assert len([m for m in msgs2 if (m.metadata_json or {}).get("category") == "daily_greeting"]) == 1
    assert db_session.query(Conversation).filter(Conversation.kind == "daily").count() == 2


def test_daily_greeting_initiated_even_if_settings_date_stale_and_via_chat_routes(db_session) -> None:
    from app.infrastructure.telemetry import get_or_create_settings

    # Simulate generate_daily_greeting having marked today's date without posting to Daily Chat
    greeting_preview = wf_rt.generate_daily_greeting(db_session)
    st = get_or_create_settings(db_session)
    assert st.daily_greeting_last_date == greeting_preview["local_date"]

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        # GET /chat/conversations must still initiate Daily Chat with today's greeting because none exists in Daily Chat
        convs_resp = client.get("/api/v1/chat/conversations")
        assert convs_resp.status_code == 200
        daily_conv = next(c for c in convs_resp.json() if c["kind"] == "daily")

        msgs_resp = client.get(f"/api/v1/chat/conversations/{daily_conv['id']}/messages")
        assert msgs_resp.status_code == 200
        greetings = [m for m in msgs_resp.json() if (m.get("metadata_json") or {}).get("category") == "daily_greeting"]
        assert len(greetings) == 1

        # Repeated calls to list conversations or fetch Daily Chat messages must NOT duplicate today's greeting
        assert client.get("/api/v1/chat/conversations").status_code == 200
        msgs_again = client.get(f"/api/v1/chat/conversations/{daily_conv['id']}/messages").json()
        greetings_again = [m for m in msgs_again if (m.get("metadata_json") or {}).get("category") == "daily_greeting"]
        assert len(greetings_again) == 1
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_all_interventions_centralized_in_daily_chat_never_specialized_chats(db_session) -> None:
    daily_conv, _ = chat_svc.ensure_daily_conversation(db_session)
    onb_conv = onboarding_svc.ensure_onboarding_conversation(db_session)

    # Create active specialized chats updated right now
    specialized: dict[str, Conversation] = {}
    for kind in ("planning", "learning", "working", "reflection", "custom"):
        c = orchestrator.get_or_create_conversation(db_session, kind=kind, title=f"My {kind.title()} Workspace")
        db_session.add(Message(conversation_id=c.id, role="user", content=f"Initial note in {kind}"))
        specialized[kind] = c
    db_session.flush()

    # 1. Constitution violation
    constitution_svc.create_rule(
        db_session,
        title="No Spotify during focus",
        description="Block Spotify",
        rule_type="explicit_prohibition",
        scope={"applications": ["Spotify"], "trigger_mode": "always"},
        severity="high",
        user_approved=True,
    )
    await process_activity_event(
        db_session,
        NormalizedActivityEvent("iv-const-1", "activity.window_changed", "activitywatch", "Spotify", "Music", duration_seconds=60),
        allow_llm=False,
    )

    # 2. Behavioral drift
    history_svc.start_focus_session(db_session, label="Deep Coding")
    await process_activity_event(
        db_session,
        NormalizedActivityEvent(
            "iv-drift-1",
            "activity.content_detected",
            "screenpipe",
            "Chrome",
            "YouTube Shorts",
            content_label="youtube_shorts",
            duration_seconds=600,
        ),
        allow_llm=False,
    )

    # 3. Deadline + Relationship + Goal + Health + Opportunity + Planning Suggestion
    now = utc_now()
    planning_msg = db_session.query(Message).filter(Message.conversation_id == specialized["planning"].id).first()
    tasks_svc.create_task(
        db_session,
        title="Send architecture brief to Sarah",
        kind="commitment",
        counterparty="Sarah",
        due_at=now + timedelta(hours=5),
        estimated_minutes=240,
        source_message_id=planning_msg.id if planning_msg else None,
    )
    goals_svc.create_goal(
        db_session,
        title="Finish Distributed Systems Prep",
        target_date=now + timedelta(hours=24),
        milestones=["Complete chapter 3"],
    )
    cores_svc.record_assessment(
        db_session,
        core_slug="health",
        summary="Sleep deficit this week",
        qualitative_state="needs_attention",
    )
    ongoing_svc.create_opportunity(
        db_session,
        title="Systems Fellowship",
        fit_assessment="strong",
        deadline_at=now + timedelta(hours=36),
    )

    wf_rt.start_workflow(db_session, workflow_type="deadline_monitor", workflow_id="test-dl-mon-1")
    wf_rt.start_workflow(db_session, workflow_type="proactive_checkin", workflow_id="test-proactive-1")

    # 4. System-generated notification
    intervention_svc.create_intervention(
        db_session,
        category="system_notification",
        level=2,
        urgency="medium",
        message="Backup verification requires your attention.",
        explanation="System notification check",
        cooldown_key="sys:backup_check",
    )

    # Verify EVERY intervention landed ONLY in Daily Chat
    daily_msgs = orchestrator.get_messages(db_session, daily_conv.id)
    daily_categories = {(m.metadata_json or {}).get("category") for m in daily_msgs if (m.metadata_json or {}).get("kind") == "intervention"}
    assert {
        "constitution",
        "behavioral_drift",
        "deadline",
        "goal_priority",
        "health_recovery",
        "relationship_reminder",
        "opportunity",
        "planning_suggestion",
        "system_notification",
    } <= daily_categories

    # Zero interventions in any specialized or onboarding conversation
    for kind, conv in [*specialized.items(), ("onboarding", onb_conv)]:
        msgs = orchestrator.get_messages(db_session, conv.id)
        iv_msgs = [m for m in msgs if (m.metadata_json or {}).get("kind") == "intervention"]
        assert iv_msgs == [], f"Unexpected intervention message found in {kind} chat"


@pytest.mark.asyncio
async def test_cross_chat_triggers_route_to_daily_chat_with_provenance_and_continuity(db_session) -> None:
    daily_conv, _ = chat_svc.ensure_daily_conversation(db_session)
    provider = ContinuityCaptureProvider(intents=["general_chat"])

    # 1. Working Chat blocker -> intervention in Daily Chat citing Working Chat
    work_turn = await orchestrator.handle_chat_message(
        db_session,
        kind="working",
        title="Backend OAuth Work",
        content="I am blocked on the OAuth refresh token bug and can't proceed right now.",
        provider=provider,
    )
    work_id = work_turn["conversation_id"]

    # 2. Planning Chat deadline -> intervention in Daily Chat citing Planning Chat
    plan_turn = await orchestrator.handle_chat_message(
        db_session,
        kind="planning",
        title="Sprint Planning",
        content="The release spec deadline is tomorrow at 5pm and it's urgent.",
        provider=provider,
    )
    plan_id = plan_turn["conversation_id"]

    # 3. Learning Chat difficulty -> intervention in Daily Chat citing Learning Chat
    learn_turn = await orchestrator.handle_chat_message(
        db_session,
        kind="learning",
        title="Rust Study",
        content="I'm really struggling and confused about Rust lifetimes in async traits.",
        provider=provider,
    )
    learn_id = learn_turn["conversation_id"]

    # 4. Reflection Chat burnout -> intervention in Daily Chat citing Reflection Chat
    refl_turn = await orchestrator.handle_chat_message(
        db_session,
        kind="reflection",
        title="Evening Reflection",
        content="I feel exhausted and burned out after pushing too hard all week.",
        provider=provider,
    )
    refl_id = refl_turn["conversation_id"]

    # Ensure ZERO interventions leaked into the 4 specialized chats
    for cid in (work_id, plan_id, learn_id, refl_id):
        c_msgs = orchestrator.get_messages(db_session, cid)
        assert [m for m in c_msgs if (m.metadata_json or {}).get("kind") == "intervention"] == []

    # Daily Chat must hold all 4 cross-chat interventions with intact source_context
    daily_ivs = [
        m
        for m in orchestrator.get_messages(db_session, daily_conv.id)
        if (m.metadata_json or {}).get("kind") == "intervention"
    ]
    sources_by_kind = {
        (m.metadata_json or {}).get("source_context", {}).get("source_conversation_kind"): m.metadata_json
        for m in daily_ivs
    }
    assert set(sources_by_kind.keys()) >= {"working", "planning", "learning", "reflection"}
    assert sources_by_kind["working"]["source_context"]["source_conversation_id"] == work_id
    assert sources_by_kind["planning"]["source_context"]["source_conversation_id"] == plan_id
    assert sources_by_kind["learning"]["source_context"]["source_conversation_id"] == learn_id
    assert sources_by_kind["reflection"]["source_context"]["source_conversation_id"] == refl_id

    # 5. Ask Daily Chat why it initiated those messages -> LLM prompt must carry cross-chat context & provenance
    await orchestrator.handle_chat_message(
        db_session,
        conversation_id=daily_conv.id,
        kind="daily",
        content="Why did you mention that blocker and deadline?",
        provider=provider,
    )
    sys_prompt, user_prompt = provider.text_prompts[-1]
    assert "Cross-workspace context (from other chats):" in sys_prompt
    assert "Working Chat ('Backend OAuth Work')" in sys_prompt
    assert "Planning Chat ('Sprint Planning')" in sys_prompt
    assert "Learning Chat ('Rust Study')" in sys_prompt
    assert "Reflection Chat ('Evening Reflection')" in sys_prompt
    assert "[intervention:" in user_prompt
    assert "from Working Chat" in user_prompt


@pytest.mark.asyncio
async def test_past_daily_chat_is_locked_and_rejects_new_messages(db_session) -> None:
    now = utc_now()
    yesterday = now - timedelta(days=1)

    past_daily, _ = chat_svc.ensure_daily_conversation(db_session, now_utc=yesterday)
    today_daily, _ = chat_svc.ensure_daily_conversation(db_session, now_utc=now)
    db_session.flush()

    assert chat_svc.is_daily_conversation_locked(db_session, past_daily, now_utc=now) is True
    assert chat_svc.is_daily_conversation_locked(db_session, today_daily, now_utc=now) is False

    before_count = len(orchestrator.get_messages(db_session, past_daily.id))
    with pytest.raises(chat_svc.DailyChatLockedError):
        await orchestrator.handle_chat_message(
            db_session,
            content="Should not enter closed day",
            conversation_id=past_daily.id,
        )
    assert len(orchestrator.get_messages(db_session, past_daily.id)) == before_count

    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)

        hist_res = client.get("/api/v1/chat/daily/history")
        assert hist_res.status_code == 200
        hist_by_id = {c["id"]: c for c in hist_res.json()}
        assert past_daily.id in hist_by_id
        assert hist_by_id[past_daily.id]["is_locked"] is True

        today_res = client.get("/api/v1/chat/daily")
        assert today_res.status_code == 200
        assert today_res.json()["id"] == today_daily.id
        assert today_res.json()["is_locked"] is False

        send_locked = client.post(
            "/api/v1/chat/messages",
            json={"conversation_id": past_daily.id, "content": "Trying to write to yesterday"},
        )
        assert send_locked.status_code == 423
        assert "closed" in send_locked.json()["detail"].lower()
    finally:
        app.dependency_overrides.clear()
