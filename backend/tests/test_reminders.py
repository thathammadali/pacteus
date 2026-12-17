"""End-to-end tests for first-class Reminders, semantic extraction, intervention firing, and API routes."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import httpx
import pytest

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime.action_registry import ALLOWED_COMMAND_TYPES
from app.agent.runtime.orchestrator import approve_proposal, handle_chat_message
from app.application.parsers.date_resolver import resolve_date_phrase
from app.companion import state_manager as comp_mgr
from app.config import settings
from app.infrastructure.db import get_db
from app.infrastructure.models import Intervention, Reminder
from app.main import app
from app.reminders import service as reminders_svc
from app.semantic.extraction.schemas import (
    CandidatePayload,
    DynamicExtractionOutput,
    ExtractionCandidate,
)
from app.semantic.extraction.service import validate_and_ground_candidates
from app.semantic.grounding.entity_resolution import EntityContext
from app.semantic.registry import CAPABILITY_REGISTRY, RoutingGroup, verify_registry_action_parity


class _ReminderScriptedProvider:
    def __init__(self, json_by_cap: dict[str, list[dict[str, Any]]], reply_text: str = "Reminder prepared.") -> None:
        self.json_by_cap = {k: list(v) for k, v in json_by_cap.items()}
        self.reply_text = reply_text

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="scripted", model="test-qwen3.5-4b")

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
        queue = self.json_by_cap.get(capability, [])
        content = queue.pop(0) if queue else {}
        return ProviderResponse(content=content, model="scripted", latency_ms=5.0, prompt_tokens=100, completion_tokens=30)

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        return ProviderResponse(content=self.reply_text, model="scripted", latency_ms=8.0)


def test_date_resolver_supports_reminder_time_and_minute_phrases() -> None:
    tz = ZoneInfo("Asia/Karachi")
    ref = datetime(2026, 12, 17, 20, 27, tzinfo=tz)

    r_until = resolve_date_phrase("until 21:00", ref, tz_name="Asia/Karachi")
    assert not r_until.is_ambiguous and r_until.dt is not None
    assert r_until.dt.hour == 21 and r_until.dt.minute == 0
    assert r_until.dt.date() == ref.date()

    r_30m = resolve_date_phrase("in 30 minutes", ref, tz_name="Asia/Karachi")
    assert not r_30m.is_ambiguous and r_30m.dt is not None
    assert int((r_30m.dt - ref).total_seconds()) == 1800

    r_15m = resolve_date_phrase("in 15 mins", ref, tz_name="Asia/Karachi")
    assert not r_15m.is_ambiguous and r_15m.dt is not None
    assert int((r_15m.dt - ref).total_seconds()) == 900

    r_half = resolve_date_phrase("in half an hour", ref, tz_name="Asia/Karachi")
    assert not r_half.is_ambiguous and r_half.dt is not None
    assert int((r_half.dt - ref).total_seconds()) == 1800

    r_tmrw = resolve_date_phrase("tomorrow at 1:00 PM", ref, tz_name="Asia/Karachi")
    assert not r_tmrw.is_ambiguous and r_tmrw.dt is not None
    assert r_tmrw.dt.hour == 13 and r_tmrw.dt.day == 18


def test_reminder_registry_parity_and_semantic_validation() -> None:
    parity = verify_registry_action_parity()
    assert parity["missing_from_registry"] == set()
    assert parity["extra_in_registry"] == set()
    assert "reminders" in CAPABILITY_REGISTRY
    assert {"reminders.create", "reminders.update", "reminders.cancel"} <= ALLOWED_COMMAND_TYPES

    msg = "I'm going to play chess with my friend until 21:00 to relax a little. Please remind me at that time."
    now = datetime(2026, 12, 17, 15, 27, tzinfo=timezone.utc)
    raw = DynamicExtractionOutput(
        decision="PROPOSE",
        candidates=[
            ExtractionCandidate(
                capability_id="reminders",
                operation="create",
                evidence="play chess with my friend until 21:00",
                payload=CandidatePayload(
                    title="Wrap up chess with friend",
                    remind_at_phrase="21:00",
                    description="Check back in after relaxing",
                ),
            ),
            # Duplicate task emitted by a noisy model should be dropped in favor of reminder
            ExtractionCandidate(
                capability_id="tasks",
                operation="create",
                evidence="play chess with my friend until 21:00",
                payload=CandidatePayload(
                    title="Chess with friend",
                    due_phrase="21:00",
                ),
            ),
        ],
    )
    outcome = validate_and_ground_candidates(
        raw,
        user_message=msg,
        selected_groups={RoutingGroup.PRESENT},
        include_memory=False,
        entity_ctx=EntityContext(),
        now=now,
        tz_name="Asia/Karachi",
    )
    assert outcome.decision == "PROPOSE"
    assert [c.command_type for c in outcome.accepted] == ["reminders.create"]
    assert outcome.accepted[0].command_args["remind_at"] is not None
    assert any(r["reason"] == "reminder_preferred_over_duplicate_task" for r in outcome.rejected)

    # Reminder missing time -> CLARIFY
    missing_raw = DynamicExtractionOutput(
        decision="PROPOSE",
        candidates=[
            ExtractionCandidate(
                capability_id="reminders",
                operation="create",
                evidence="Remind me to check on my deployment.",
                payload=CandidatePayload(title="Check on my deployment"),
            )
        ],
    )
    missing_outcome = validate_and_ground_candidates(
        missing_raw,
        user_message="Remind me to check on my deployment.",
        selected_groups={RoutingGroup.PRESENT},
        include_memory=False,
        entity_ctx=EntityContext(),
        now=now,
        tz_name="Asia/Karachi",
    )
    assert missing_outcome.decision == "CLARIFY"
    assert "remind_at" in missing_outcome.accepted[0].missing_fields


@pytest.mark.asyncio
async def test_chat_to_reminder_approval_and_intervention_firing(db_session, monkeypatch) -> None:
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")
    msg = "I'm going to play chess with my friend until 21:00 to relax a little. Please remind me at that time."
    provider = _ReminderScriptedProvider(
        {
            "domain_router": [
                {
                    "turn_kind": "state_change",
                    "routing_groups": ["PRESENT"],
                    "pending_question_answered": False,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                }
            ],
            "dynamic_extraction": [
                {
                    "decision": "PROPOSE",
                    "clarification_question": None,
                    "candidates": [
                        {
                            "capability_id": "reminders",
                            "operation": "create",
                            "evidence": "play chess with my friend until 21:00",
                            "disposition": "PROPOSE",
                            "clarification_question": None,
                            "payload": {
                                "title": "Wrap up chess with friend",
                                "remind_at_phrase": "21:00",
                                "description": "Transition back to focus after relaxing",
                            },
                        }
                    ],
                }
            ],
        },
        reply_text="I've drafted a reminder for 21:00 so I can check in when chess wraps up.",
    )

    turn = await handle_chat_message(db_session, content=msg, provider=provider)
    db_session.commit()

    rem_props = [p for p in turn["proposals"] if p.command_type == "reminders.create"]
    assert len(rem_props) == 1
    assert rem_props[0].status == "pending_approval"
    assert not any(p.command_type == "tasks.create" for p in turn["proposals"])

    approved = approve_proposal(db_session, rem_props[0].id)
    db_session.commit()
    assert approved.created_record_id is not None

    rem = db_session.query(Reminder).filter(Reminder.id == approved.created_record_id).first()
    assert rem is not None
    assert rem.status == "scheduled"
    assert rem.title == "Wrap up chess with friend"

    # Fire when due -> creates user_reminder Intervention in Daily Chat & updates CompanionState
    fired = reminders_svc.fire_due_reminders(
        db_session,
        now_utc=rem.remind_at + timedelta(seconds=5),
        send_os_notifications=False,
    )
    db_session.commit()
    assert len(fired) == 1

    db_session.refresh(rem)
    assert rem.status == "triggered"
    assert rem.triggered_intervention_id is not None

    iv = db_session.query(Intervention).filter(Intervention.id == rem.triggered_intervention_id).first()
    assert iv is not None
    assert iv.category == "user_reminder"
    assert iv.message.startswith("`Reminder` Wrap up chess with friend")

    comp = comp_mgr.get_or_restore_companion_state(db_session)
    assert comp.active_intervention_id == iv.id
    assert "Reminder" in comp.display_text

    # Second tick must be idempotent
    fired_again = reminders_svc.fire_due_reminders(
        db_session,
        now_utc=rem.remind_at + timedelta(seconds=20),
        send_os_notifications=False,
    )
    assert fired_again == []


@pytest.mark.asyncio
async def test_reminders_rest_api_lifecycle(db_session) -> None:
    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as ac:
            target_dt = (datetime.now(timezone.utc) + timedelta(minutes=25)).isoformat()
            create_resp = await ac.post(
                "/api/v1/reminders",
                json={
                    "title": "Wrap up chess game",
                    "remind_at": target_dt,
                    "urgency": "high",
                    "message": "Time to switch gears",
                },
            )
            assert create_resp.status_code == 200, create_resp.text
            created = create_resp.json()
            rid = created["id"]
            assert created["status"] == "scheduled"
            assert created["urgency"] == "high"

            list_resp = await ac.get("/api/v1/reminders")
            assert list_resp.status_code == 200
            assert any(r["id"] == rid for r in list_resp.json())

            # Backdate via PATCH into the past and fire-due
            past_dt = (datetime.now(timezone.utc) - timedelta(minutes=2)).isoformat()
            patch_resp = await ac.patch(f"/api/v1/reminders/{rid}", json={"remind_at": past_dt})
            assert patch_resp.status_code == 200

            fire_resp = await ac.post("/api/v1/reminders/fire-due")
            assert fire_resp.status_code == 200
            assert fire_resp.json()["count"] >= 1

            # Snooze re-arms to scheduled and resolves old intervention
            snooze_resp = await ac.post(f"/api/v1/reminders/{rid}/snooze", json={"minutes": 15})
            assert snooze_resp.status_code == 200
            assert snooze_resp.json()["status"] == "scheduled"

            # Cancel
            del_resp = await ac.delete(f"/api/v1/reminders/{rid}")
            assert del_resp.status_code == 200
            assert del_resp.json()["status"] == "cancelled"
    finally:
        app.dependency_overrides.clear()
