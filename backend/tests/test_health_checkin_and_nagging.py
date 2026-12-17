"""Tests for non-blocking hourly health nudges, cooldowns, and suppression of unsolicited core nagging."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.chat import service as chat_svc
from app.companion import response_eval
from app.config import settings
from app.identity import service as identity_svc
from app.infrastructure.models import CooldownEntry, CoreAssessment, Intervention
from app.interventions import service as intervention_svc
from app.jobs import workflow_runtime as wf_rt


class _StubProvider:
    def __init__(self, reply_text: str = "It is 00:10.") -> None:
        self.reply_text = reply_text
        self.text_prompts: list[tuple[str, str]] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="stub", model="test-qwen3.5-4b")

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
        if capability == "domain_router":
            return ProviderResponse(
                content={
                    "turn_kind": "conversation",
                    "routing_groups": [],
                    "pending_question_answered": False,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                },
                model="stub",
                latency_ms=4.0,
            )
        return ProviderResponse(content={"intents": ["general_chat"], "needs_clarification": False}, model="stub")

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.text_prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content=self.reply_text, model="stub", latency_ms=5.0)


@pytest.mark.asyncio
async def test_health_recovery_is_non_blocking_hourly_and_context_aware(
    db_session,
    monkeypatch,
) -> None:
    tz = ZoneInfo("Asia/Karachi")
    now_utc = datetime(2026, 12, 18, 0, 10, tzinfo=tz).astimezone(timezone.utc)

    profile = identity_svc.get_or_create_profile(db_session)
    profile.timezone = "Asia/Karachi"
    db_session.flush()

    db_session.add(
        CoreAssessment(
            core_slug="health",
            score=-15.0,
            delta=0.0,
            qualitative_state="needs_attention",
            summary="Weight is 65 kg at 6 feet; needs consistent meals, snacks, and nutrition.",
            rubric_version="v1.0",
            assessed_at=now_utc - timedelta(hours=2),
        )
    )
    db_session.flush()

    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")
    monkeypatch.setattr(orchestrator, "utc_now", lambda: now_utc)
    monkeypatch.setattr(intervention_svc, "utc_now", lambda: now_utc)

    # 1. First hourly proactive_checkin emits calm, non-blocking nourishment reminder with ~55m cooldown
    wf1 = wf_rt.WorkflowRecord(
        workflow_id="wf-health-1",
        workflow_type="proactive_checkin",
        status="running",
        current_step="init",
        record_refs={},
        state_data={},
    )
    db_session.add(wf1)
    db_session.flush()
    wf_rt.advance_workflow(db_session, wf1, now_utc=now_utc)

    health_ivs = db_session.query(Intervention).filter(Intervention.category == "health_recovery").all()
    assert len(health_ivs) == 1
    iv1 = health_ivs[0]
    assert iv1.decision == "notify"
    assert iv1.requires_response is False
    assert iv1.lifecycle_state == "active"
    assert "snack" in iv1.message.lower() or "food" in iv1.message.lower()
    assert "strain or fatigue" not in iv1.message.lower()

    cd = db_session.query(CooldownEntry).filter(CooldownEntry.cooldown_key == "health_recovery:checkin").first()
    assert cd is not None
    expires_utc = cd.expires_at.replace(tzinfo=timezone.utc) if cd.expires_at.tzinfo is None else cd.expires_at
    assert round((expires_utc - now_utc).total_seconds() / 60) == 55

    # 2. Second proactive_checkin 10 minutes later must be suppressed by the 55-minute cooldown
    t_10m = now_utc + timedelta(minutes=10)
    monkeypatch.setattr(intervention_svc, "utc_now", lambda: t_10m)
    wf2 = wf_rt.WorkflowRecord(
        workflow_id="wf-health-2",
        workflow_type="proactive_checkin",
        status="running",
        current_step="init",
        record_refs={},
        state_data={},
    )
    db_session.add(wf2)
    db_session.flush()
    wf_rt.advance_workflow(db_session, wf2, now_utc=t_10m)

    all_health_ivs = (
        db_session.query(Intervention)
        .filter(Intervention.category == "health_recovery")
        .order_by(Intervention.created_at.asc())
        .all()
    )
    assert any(iv.decision == "suppress" for iv in all_health_ivs)
    assert len([iv for iv in all_health_ivs if iv.decision == "notify"]) == 1

    # Re-create an active soft health nudge so we can verify unrelated chat auto-resolves it
    monkeypatch.setattr(intervention_svc, "utc_now", lambda: now_utc)
    soft_iv = intervention_svc.create_intervention(
        db_session,
        category="health_recovery",
        level=1,
        urgency="low",
        message="Hourly health reminder: grab a light snack or drink some water.",
        cooldown_key="health_recovery:test_active",
        cooldown_minutes=55,
        requires_response=False,
    )
    assert soft_iv.lifecycle_state == "active"

    conv, _ = chat_svc.ensure_daily_conversation(db_session, now_utc=now_utc)
    provider = _StubProvider()
    await orchestrator.handle_chat_message(
        db_session,
        content="What time is it right now?",
        conversation_id=conv.id,
        provider=provider,
    )

    db_session.refresh(soft_iv)
    assert soft_iv.lifecycle_state == "resolved"
    sys_prompt, _ = provider.text_prompts[-1]
    assert "[Active intervention still unresolved" not in sys_prompt
    assert "Core scores (-100..+100):" not in sys_prompt
    assert "Do NOT bring up health warnings, fatigue, or Core score concerns unprompted" in sys_prompt


@pytest.mark.asyncio
async def test_constitution_intervention_still_blocks_unrelated_chat(db_session) -> None:
    conv, _ = chat_svc.ensure_daily_conversation(db_session)
    const_iv = intervention_svc.create_intervention(
        db_session,
        category="constitution",
        level=3,
        urgency="high",
        message="`No music (Spotify)` Spotify was opened and violates your rule.",
        cooldown_key="constitution:test_block",
        requires_response=True,
        is_critical=True,
        source_context={"application": "spotify", "rule_title": "No music (Spotify)"},
    )
    assert const_iv.lifecycle_state == "active"

    eval_out = await response_eval.evaluate_turn_obligations(
        db_session,
        conversation_id=conv.id,
        user_text="I am working on my assignment today.",
    )
    db_session.refresh(const_iv)
    assert const_iv.lifecycle_state == "active"
    assert eval_out["resolved_intervention"] is None
    assert "[Active intervention still unresolved (constitution):" in eval_out["directive"]
