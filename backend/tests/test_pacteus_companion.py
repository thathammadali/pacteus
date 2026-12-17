"""Tests for Pacteus Daily Chat & Persistent Companion (Phases 1–9)."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

from fastapi.testclient import TestClient

from app.agent.providers.base import ModelProvider, ProviderResponse
from app.chat import service as chat_svc
from app.companion import state_manager as comp_mgr
from app.infrastructure.models import Conversation, Intervention, Message, Task
from app.main import app


class _CompanionMockProvider(ModelProvider):
    def __init__(self, reply_text: str = "Got it! Let's focus on that.") -> None:
        self.reply_text = reply_text

    async def health(self):
        raise AssertionError("not used")

    async def complete_json(self, *, capability, system_prompt, user_payload, json_schema, demos=None, temperature=0.1):
        if capability == "intent_routing":
            return ProviderResponse(
                content={"intents": ["assistant_reply"], "needs_clarification": False},
                model="mock",
                latency_ms=1.0,
            )
        if capability == "semantic_router":
            return ProviderResponse(
                content={
                    "turn_kind": "conversation",
                    "routing_groups": [],
                    "pending_question_answered": False,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                },
                model="mock",
                latency_ms=1.0,
            )
        if capability == "semantic_extraction":
            return ProviderResponse(content={"candidates": [], "needs_clarification": False}, model="mock", latency_ms=1.0)
        return ProviderResponse(content={}, model="mock", latency_ms=1.0)

    async def complete_text(self, *, system_prompt, user_prompt, temperature=0.3):
        return ProviderResponse(content=self.reply_text, model="mock", latency_ms=1.0)


def test_phase1_canonical_daily_chat_and_companion_projection(db_session):
    """Phase 1: One Daily Chat per day, message_type projection, long reply -> 'Answered in the chat!'."""
    from app.agent.runtime import orchestrator

    # Initial restore + daily greeting
    greeting = chat_svc.ensure_daily_greeting_if_due(db_session)
    assert greeting is not None
    state = comp_mgr.get_or_restore_companion_state(db_session)
    payload = comp_mgr.serialize_companion_state(db_session, state)

    conv = chat_svc.get_daily_conversation(db_session)
    assert payload["conversation_id"] == conv.id
    assert payload["daily_date"] == conv.daily_date
    assert payload["current_message_id"] is not None
    assert payload["display_text"]

    # Check canonical message_type on daily greeting message
    msg = db_session.query(Message).filter(Message.id == payload["current_message_id"]).first()
    assert msg is not None
    assert msg.message_type == "intervention"

    # Second greeting check on same day produces no duplicate message
    assert chat_svc.ensure_daily_greeting_if_due(db_session) is None

    # Short conversational reply enters same Daily Chat & projects directly into companion bubble
    import asyncio

    short_provider = _CompanionMockProvider("Ready whenever you are. Want to pick a task?")
    turn1 = asyncio.run(
        orchestrator.handle_chat_message(
            db_session,
            content="Which ones?",
            conversation_id=conv.id,
            provider=short_provider,
        )
    )
    assert turn1["conversation_id"] == conv.id
    assert turn1["user_message"].message_type == "user"
    assert turn1["assistant_message"].message_type == "assistant"

    st_after_short = comp_mgr.get_or_restore_companion_state(db_session)
    assert st_after_short.current_message_id == turn1["assistant_message"].id
    assert st_after_short.display_text == "Ready whenever you are. Want to pick a task?"
    assert st_after_short.is_summary_in_chat is False
    assert st_after_short.requires_response is True

    # Detailed multi-item reply remains in Daily Chat & projects "Answered in the chat!"
    detailed_reply = (
        "Here are your 5 pending tasks for tomorrow:\n"
        "- 1. Prepare architecture diagram for the client review\n"
        "- 2. Finish database migration tests\n"
        "- 3. Review pull requests for authentication\n"
        "- 4. Draft weekly progress summary\n"
        "- 5. Confirm tomorrow's calendar slots"
    )
    long_provider = _CompanionMockProvider(detailed_reply)
    turn2 = asyncio.run(
        orchestrator.handle_chat_message(
            db_session,
            content="List all 5 tasks in detail",
            conversation_id=conv.id,
            provider=long_provider,
        )
    )
    st_after_long = comp_mgr.get_or_restore_companion_state(db_session)
    assert st_after_long.current_message_id == turn2["assistant_message"].id
    assert st_after_long.display_text == "Answered in the chat!"
    assert st_after_long.is_summary_in_chat is True

    # Still only ONE daily conversation for today
    assert db_session.query(Conversation).filter(Conversation.kind == "daily").count() == 1


def test_phases3_4_intervention_lifecycle_dedupe_queue_and_critical_preemption(db_session):
    """Phases 3-4: Dedupe update-in-place, single active slot, critical preemption, resolution & promotion."""
    from app.interventions import service as iv_svc

    conv = chat_svc.get_daily_conversation(db_session)

    # 1. Routine distraction event -> active intervention #1 (1 message in Daily Chat)
    iv1 = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="behavioral_drift:spotify",
        category="behavioral_drift",
        level=1,
        urgency="low",
        message="You opened Spotify for 5m. Still on break?",
        explanation="Drift check 5m",
        duration_seconds=300,
    )
    assert iv1.lifecycle_state == "active"
    assert iv1.version == 1
    assert db_session.query(Message).filter(Message.conversation_id == conv.id, Message.message_type == "intervention").count() == 1

    # 2. Repeated Spotify observation updates SAME intervention & SAME message in-place
    iv1_upd = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="behavioral_drift:spotify",
        category="behavioral_drift",
        level=2,
        urgency="medium",
        message="You have been on Spotify for 12m. Ready to switch back?",
        explanation="Drift check 12m",
        duration_seconds=720,
    )
    assert iv1_upd.id == iv1.id
    assert iv1_upd.version == 2
    assert len(iv1_upd.history_json) == 2
    assert db_session.query(Intervention).filter(Intervention.dedupe_key == "behavioral_drift:spotify").count() == 1
    assert db_session.query(Message).filter(Message.conversation_id == conv.id, Message.message_type == "intervention").count() == 1

    # 3. Lower-priority routine reminder goes into pending queue rather than displacing active slot
    iv_goal = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="goal_priority:g1",
        category="goal_priority",
        level=1,
        urgency="low",
        message="Check in on your weekly goal?",
        explanation="Stale goal",
    )
    assert iv_goal.lifecycle_state == "pending"

    # 4. Critical violation preempts routine active Spotify intervention cleanly
    iv_crit = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="constitution:rule1:youtube",
        category="constitution",
        level=3,
        urgency="high",
        is_critical=True,
        urgent_bypass=True,
        message="`No Shorts` Prohibited YouTube Shorts detected. Close YouTube now?",
        explanation="Critical violation",
    )
    db_session.refresh(iv1)
    assert iv_crit.lifecycle_state == "active"
    assert iv1.lifecycle_state == "pending"  # preserved in queue!

    # Critical Constitution violation cannot be dismissed directly
    import pytest

    with pytest.raises(PermissionError):
        iv_svc.dismiss_intervention(db_session, iv_crit.id)

    # 5. Resolving critical intervention via system_action automatically promotes next highest pending (iv1!)
    iv_svc.resolve_intervention(db_session, iv_crit.id, reason="system_action", actor="enforcement")
    db_session.refresh(iv_crit)
    db_session.refresh(iv1)
    assert iv_crit.lifecycle_state == "resolved"
    assert iv_crit.resolution_reason == "system_action"
    assert iv1.lifecycle_state == "active"

    # 6. Resolve iv1 -> iv_goal promotes next
    iv_svc.resolve_intervention(db_session, iv1.id, reason="user_response", actor="user")
    db_session.refresh(iv_goal)
    assert iv_goal.lifecycle_state == "active"

    # 7. Dismissing non-critical iv_goal resolves queue cleanly & clears CompanionState
    iv_svc.dismiss_intervention(db_session, iv_goal.id)
    st = comp_mgr.get_or_restore_companion_state(db_session)
    assert st.active_intervention_id is None
    assert st.requires_response is False


def test_phase5_deferred_questions_and_response_evaluation(db_session):
    """Phase 5: Deferred questions survive interruptions, resume when clear, never repeat if answered, and off-topic replies don't resolve interventions."""
    import asyncio
    from app.agent.runtime import orchestrator
    from app.companion import deferred as deferred_mgr
    from app.infrastructure.models import DeferredObligation
    from app.interventions import service as iv_svc

    conv = chat_svc.get_daily_conversation(db_session)

    # 1. Pacteus asks a question -> companion waiting for response
    q_prov = _CompanionMockProvider("Which database migration task did you want to tackle first?")
    asyncio.run(
        orchestrator.handle_chat_message(
            db_session,
            content="Good evening",
            conversation_id=conv.id,
            provider=q_prov,
        )
    )
    st_before = comp_mgr.get_or_restore_companion_state(db_session)
    assert st_before.requires_response is True

    # 2. High-priority Spotify intervention interrupts -> captures unanswered question in deferred_obligations!
    spotify_iv = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="behavioral_drift:spotify",
        category="behavioral_drift",
        level=2,
        urgency="medium",
        is_critical=True,
        urgent_bypass=True,
        message="Why are you using Spotify right now?",
        explanation="Focused work active",
        source_context={"application": "Spotify"},
    )
    awaiting = deferred_mgr.list_awaiting_deferred(db_session, conv.id)
    assert len(awaiting) == 1
    assert "database migration" in awaiting[0].question_text.lower()

    # 3. User sends off-topic reply "I'm working on my assignment" -> MUST NOT resolve Spotify intervention!
    offtopic_prov = _CompanionMockProvider("Good to hear about your assignment, though please confirm about Spotify.")
    asyncio.run(
        orchestrator.handle_chat_message(
            db_session,
            content="I'm working on my assignment",
            conversation_id=conv.id,
            provider=offtopic_prov,
        )
    )
    db_session.refresh(spotify_iv)
    assert spotify_iv.lifecycle_state in {"active", "updated"}

    # 4. User genuinely addresses Spotify -> resolves Spotify intervention AND resumes deferred question!
    addr_prov = _CompanionMockProvider("Got it. By the way, which database migration task did you want to tackle first?")
    asyncio.run(
        orchestrator.handle_chat_message(
            db_session,
            content="I closed Spotify now.",
            conversation_id=conv.id,
            provider=addr_prov,
        )
    )
    db_session.refresh(spotify_iv)
    assert spotify_iv.lifecycle_state == "resolved"
    assert spotify_iv.resolution_reason == "user_response"
    awaiting_after_resume = deferred_mgr.list_awaiting_deferred(db_session, conv.id)
    assert len(awaiting_after_resume) == 1
    assert awaiting_after_resume[0].deferred_reason == "resumed"
    # Second check should NOT nag again while reason == "resumed"
    assert deferred_mgr.resume_next_deferred_if_clear(db_session, conv.id) is None

    # 5. Now user indirectly answers the deferred question -> marked answered!
    final_prov = _CompanionMockProvider("Great, let's get started on the schema migration!")
    asyncio.run(
        orchestrator.handle_chat_message(
            db_session,
            content="Let's prioritize the database migration task first.",
            conversation_id=conv.id,
            provider=final_prov,
        )
    )
    assert deferred_mgr.list_awaiting_deferred(db_session, conv.id) == []
    answered_row = db_session.query(DeferredObligation).filter(DeferredObligation.id == awaiting[0].id).first()
    assert answered_row is not None and answered_row.status == "answered"

    # 6. Scenario B: Deferred question answered indirectly DURING interruption is not resumed afterwards
    q2 = deferred_mgr.defer_question(
        db_session,
        conversation_id=conv.id,
        question_text="Did you send the invoice email to Alex?",
        context_summary="Client billing follow-up",
    )
    iv2 = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="behavioral_drift:youtube",
        category="behavioral_drift",
        level=2,
        urgency="medium",
        message="You opened YouTube. Switch back?",
        source_context={"application": "YouTube"},
    )
    # During the interruption, user resolves YouTube AND mentions sending the invoice email to Alex
    asyncio.run(
        orchestrator.handle_chat_message(
            db_session,
            content="Closed YouTube, and yes I already finished and sent the invoice email to Alex.",
            conversation_id=conv.id,
            provider=_CompanionMockProvider("Thanks for confirming both!"),
        )
    )
    db_session.refresh(iv2)
    db_session.refresh(q2)
    assert iv2.lifecycle_state == "resolved"
    assert q2.status == "answered"
    assert deferred_mgr.resume_next_deferred_if_clear(db_session, conv.id) is None


def test_phases6_7_task_engagement_and_intervention_modes(db_session):
    """Phases 6-7: Short vs long tasks, Rapid < Balanced < Smooth, partial progress, completion, critical override."""
    from app.companion import engagement as eng_mgr
    from app.infrastructure.models import TaskEngagement
    from app.infrastructure.telemetry import update_app_settings
    from app.interventions import service as iv_svc
    from app.tasks import service as tasks_svc

    conv = chat_svc.get_daily_conversation(db_session)

    # 1. Interval scaling: short task (10m) vs long task (180m) and Rapid < Balanced < Smooth
    for est in (10, 60, 180):
        r = eng_mgr.calculate_next_check_interval_minutes(estimated_minutes=est, mode="rapid")
        b = eng_mgr.calculate_next_check_interval_minutes(estimated_minutes=est, mode="balanced")
        s = eng_mgr.calculate_next_check_interval_minutes(estimated_minutes=est, mode="smooth")
        assert r < b < s

    short_b = eng_mgr.calculate_next_check_interval_minutes(estimated_minutes=10, mode="balanced")
    long_b = eng_mgr.calculate_next_check_interval_minutes(estimated_minutes=180, mode="balanced")
    assert short_b < long_b

    # 2. Propose & accept canonical task -> sets single active focus & updates Task.status
    t1 = tasks_svc.create_task(db_session, title="Build telemetry exporter", estimated_minutes=45, is_important=True)
    t2 = tasks_svc.create_task(db_session, title="Clean up inbox", estimated_minutes=15)

    proposed = eng_mgr.propose_task_for_acceptance(db_session, task_id=t1.id, conversation_id=conv.id)
    assert proposed.state == "awaiting_acceptance"

    eng = eng_mgr.accept_task_engagement(db_session, task_id=t1.id, conversation_id=conv.id, mode="balanced")
    db_session.refresh(t1)
    assert t1.status == "in_progress"
    assert eng.state == "focused"
    assert eng.next_check_at is not None

    st_working = comp_mgr.get_or_restore_companion_state(db_session)
    assert st_working.mascot_state == "working"
    assert st_working.display_text == "Alright! Get started. I'll check on you."
    assert st_working.requires_response is False

    # Accepting another task reassigns prior engagement so only 1 primary focus exists
    eng2 = eng_mgr.accept_task_engagement(db_session, task_id=t2.id, conversation_id=conv.id, mode="rapid")
    db_session.refresh(eng)
    assert eng.state == "reassigned"
    assert eng2.state == "focused"

    # Switch back to t1 for progress check & completion flow
    eng = eng_mgr.accept_task_engagement(db_session, task_id=t1.id, conversation_id=conv.id, mode="balanced")

    # 3. Trigger due progress check -> creates task_progress intervention
    eng.next_check_at = datetime.now(timezone.utc) - timedelta(minutes=1)
    db_session.flush()
    triggered = eng_mgr.evaluate_due_progress_checks(db_session)
    assert len(triggered) == 1
    assert triggered[0].category == "task_progress"
    db_session.refresh(eng)
    assert eng.state == "awaiting_progress_response"

    # 4. Partial progress updates engagement, resolves check, recalculates next_check_at
    prev_check = eng.next_check_at
    eng_mgr.record_task_progress(db_session, eng.id, progress_pct=55, note="Exporter halfway done")
    db_session.refresh(eng)
    db_session.refresh(triggered[0])
    assert eng.state == "focused"
    assert eng.reported_progress_pct == 55
    assert eng.next_check_at is not None and eng.next_check_at > prev_check
    assert triggered[0].lifecycle_state == "resolved"

    # 5. Critical event is NEVER delayed when Smooth mode + quiet hours are enabled
    update_app_settings(db_session, {"intervention_mode": "smooth", "quiet_hours_start": 0, "quiet_hours_end": 23})
    crit = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="constitution:smooth_override:youtube",
        category="constitution",
        level=3,
        urgency="high",
        is_critical=True,
        urgent_bypass=True,
        quiet_hours=True,
        message="`No Shorts` Prohibited app detected immediately.",
        explanation="Critical override test",
    )
    assert crit.decision == "notify"
    assert crit.lifecycle_state == "active"
    iv_svc.resolve_intervention(db_session, crit.id, reason="system_action", actor="test")

    # 6. Complete task updates canonical Task & clears active engagement
    eng_mgr.complete_active_task(db_session, eng.id)
    db_session.refresh(t1)
    db_session.refresh(eng)
    assert t1.status == "completed"
    assert eng.state == "completed"
    st_celeb = db_session.query(comp_mgr.CompanionState).first()
    assert st_celeb is not None and st_celeb.mascot_state == "celebrating"


def test_phases8_9_mascot_states_restart_recovery_and_event_races(db_session):
    """Phases 8-9: Mascot escalation curves, restart persistence, duplicate & burst observation safety."""
    import asyncio
    from app.companion import deferred as deferred_mgr
    from app.companion import engagement as eng_mgr
    from app.constitution import service as constitution_svc
    from app.integrations.base import NormalizedActivityEvent
    from app.interventions import pipeline as iv_pipeline
    from app.interventions import service as iv_svc
    from app.tasks import service as tasks_svc

    conv = chat_svc.get_daily_conversation(db_session)

    # 1. Mascot escalation for unanswered task_progress check: patient -> concerned -> impatient
    prog_iv = Intervention(
        category="task_progress",
        level=1,
        urgency="low",
        decision="notify",
        message="What's your progress?",
        lifecycle_state="active",
        requires_response=True,
        created_at=datetime.now(timezone.utc) - timedelta(minutes=2),
        updated_at=datetime.now(timezone.utc) - timedelta(minutes=2),
    )
    assert comp_mgr.derive_mascot_state(db_session, active_intervention=prog_iv, requires_response=True) == "patient"
    prog_iv.updated_at = datetime.now(timezone.utc) - timedelta(minutes=12)
    assert comp_mgr.derive_mascot_state(db_session, active_intervention=prog_iv, requires_response=True) == "concerned"
    prog_iv.updated_at = datetime.now(timezone.utc) - timedelta(minutes=30)
    assert comp_mgr.derive_mascot_state(db_session, active_intervention=prog_iv, requires_response=True) == "impatient"

    # Serious Constitution violation -> angry
    crit_iv = Intervention(
        category="constitution",
        level=3,
        urgency="high",
        is_critical=True,
        decision="notify",
        message="Violation",
        lifecycle_state="active",
    )
    assert comp_mgr.derive_mascot_state(db_session, active_intervention=crit_iv, requires_response=True) == "angry"

    # 2. Restart persistence: active intervention + deferred question + active task survive startup restore cleanly
    task = tasks_svc.create_task(db_session, title="Finish architecture notes", estimated_minutes=30)
    eng = eng_mgr.accept_task_engagement(db_session, task_id=task.id, conversation_id=conv.id)
    deferred_q = deferred_mgr.defer_question(
        db_session,
        conversation_id=conv.id,
        question_text="Should we block 3pm for review?",
    )
    active_iv = iv_svc.upsert_intervention(
        db_session,
        dedupe_key="restart_test:rule",
        category="constitution",
        level=3,
        urgency="high",
        is_critical=True,
        urgent_bypass=True,
        message="`No Shorts` Active rule check",
    )

    # Simulate startup restore twice
    restored = comp_mgr.get_or_restore_companion_state(db_session)
    assert restored.active_intervention_id == active_iv.id
    assert restored.active_engagement_id == eng.id
    assert restored.requires_response is True
    assert deferred_mgr.list_awaiting_deferred(db_session, conv.id)[0].id == deferred_q.id

    # Clean up active_iv so burst observation test starts with clear queue
    iv_svc.resolve_intervention(db_session, active_iv.id, reason="condition_satisfied", actor="test")

    # 3. Duplicate / out-of-order / bursty observation events create NO duplicate messages & 1 active intervention max
    constitution_svc.create_rule(
        db_session,
        title="No Reels",
        description="Block Instagram",
        rule_type="explicit_prohibition",
        scope={"applications": ["Firefox"], "content_patterns": ["https://instagram.com/*"], "trigger_mode": "always"},
        severity="high",
        user_approved=True,
        actor="user",
    )
    msg_before = db_session.query(Message).filter(Message.conversation_id == conv.id, Message.message_type == "intervention").count()

    async def _burst():
        ev_a = NormalizedActivityEvent(
            event_id="burst-1",
            event_type="activity.window_changed",
            source="activitywatch",
            application="firefox_firefox",
            window_title="Instagram — Mozilla Firefox",
            duration_seconds=80,
        )
        ev_dup = NormalizedActivityEvent(
            event_id="burst-1",
            event_type="activity.window_changed",
            source="activitywatch",
            application="firefox_firefox",
            window_title="Instagram — Mozilla Firefox",
            duration_seconds=190,
        )
        ev_drift = NormalizedActivityEvent(
            event_id="burst-2",
            event_type="activity.window_changed",
            source="activitywatch",
            application="spotify",
            window_title="Spotify",
            duration_seconds=1600,
        )
        await iv_pipeline.process_activity_event(db_session, ev_a)
        await iv_pipeline.process_activity_event(db_session, ev_dup)
        await iv_pipeline.process_activity_event(db_session, ev_drift, intent_completed=True)

    asyncio.run(_burst())

    active_count = db_session.query(Intervention).filter(Intervention.lifecycle_state.in_(["active", "updated"])).count()
    assert active_count == 1
    msg_after = db_session.query(Message).filter(Message.conversation_id == conv.id, Message.message_type == "intervention").count()
    # Critical Firefox rule posted 1 message; duplicate burst-1 updated in-place (not 2 Firefox messages!);
    # distinct Spotify drift queued in pending without taking over active slot
    firefox_msgs = [
        m
        for m in db_session.query(Message).filter(Message.conversation_id == conv.id, Message.message_type == "intervention").all()
        if "No Reels" in (m.content or "")
    ]
    assert len(firefox_msgs) == 1
    assert msg_after - msg_before <= 2
