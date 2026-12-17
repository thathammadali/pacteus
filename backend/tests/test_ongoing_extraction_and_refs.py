"""Tests for multi-item Ongoing extraction, clarification group inheritance, long-context retention, and rule-ref gating."""
from __future__ import annotations

from typing import Any

import pytest

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.chat import service as chat_svc
from app.config import settings
from app.identity import service as identity_svc
from app.infrastructure.models import CommandProposal, ConstitutionRule, Message


class _MultiItemStubProvider:
    def __init__(self, *, router_groups: list[str], extraction_candidates: list[dict[str, Any]]) -> None:
        self.router_groups = router_groups
        self.extraction_candidates = extraction_candidates
        self.json_calls: list[dict[str, Any]] = []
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
        self.json_calls.append(
            {
                "capability": capability,
                "system_prompt": system_prompt,
                "user_payload": user_payload,
            }
        )
        if capability == "domain_router":
            return ProviderResponse(
                content={
                    "turn_kind": "state_change",
                    "routing_groups": list(self.router_groups),
                    "pending_question_answered": True,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                },
                model="stub",
                latency_ms=4.0,
            )
        if capability == "dynamic_extraction":
            return ProviderResponse(
                content={
                    "decision": "PROPOSE",
                    "clarification_question": None,
                    "candidates": list(self.extraction_candidates),
                },
                model="stub",
                latency_ms=5.0,
            )
        return ProviderResponse(content={}, model="stub")

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.text_prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content="Added those 4 ongoing projects for your review.", model="stub", latency_ms=5.0)


@pytest.mark.asyncio
async def test_clarification_answer_with_four_numbered_ongoing_items_creates_four_distinct_proposals(
    db_session,
    monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")

    profile = identity_svc.get_or_create_profile(db_session)
    identity_svc.update_agent_preferences(db_session, {"include_references": True}, actor="test")
    db_session.add(
        ConstitutionRule(
            title="No music (Spotify)",
            description="No Spotify playback",
            rule_type="explicit_prohibition",
            scope={"applications": ["spotify"]},
            active=True,
            user_approved=True,
        )
    )
    conv, _ = chat_svc.ensure_daily_conversation(db_session)

    # Seed the prior clarification prompt + empty needs_clarification ongoing.upsert proposal
    clar_msg = Message(
        conversation_id=conv.id,
        role="assistant",
        content="1 item(s) need clarification before saving. What is the name of the ongoing project or initiative?",
    )
    db_session.add(clar_msg)
    db_session.flush()

    seed_prop = CommandProposal(
        conversation_id=conv.id,
        message_id=clar_msg.id,
        command_type="ongoing.upsert",
        arguments_json={"name": "", "category": "initiative", "description": None},
        status="needs_clarification",
        rationale="Needs project name",
    )
    db_session.add(seed_prop)
    db_session.flush()

    user_text = (
        "1. Autonomous Server Management and Deployment Platform: Our Final Year Project (with Huzaifa and Anas) "
        "in university as well as our product in Atarion Solutions.\n"
        "2. DNF Trading: A 3D visualizer focused on dental instruments. Working on it as the 3D artist.\n"
        "3. KT Smart Sports Hub (KTSSH): Another project of Atarion Solutions for a client.\n"
        "4. TTMS: Timetable Management System. Atarion Solutions is making it for UMT voluntarily."
    )

    cands = [
        {
            "capability_id": "ongoing_items",
            "operation": "upsert",
            "evidence": "Autonomous Server Management and Deployment Platform",
            "disposition": "PROPOSE",
            "clarification_question": None,
            "payload": {
                "name": "Autonomous Server Management and Deployment Platform",
                "category": "project",
                "description": "Final Year Project and Atarion Solutions product",
                "associated_people": ["Huzaifa", "Anas"],
                "associated_orgs": ["Atarion Solutions"],
            },
        },
        {
            "capability_id": "ongoing_items",
            "operation": "upsert",
            "evidence": "DNF Trading",
            "disposition": "PROPOSE",
            "clarification_question": None,
            "payload": {
                "name": "DNF Trading",
                "category": "project",
                "description": "3D visualizer focused on dental instruments",
                "associated_orgs": ["Atarion Solutions"],
            },
        },
        {
            "capability_id": "ongoing_items",
            "operation": "upsert",
            "evidence": "KT Smart Sports Hub (KTSSH)",
            "disposition": "PROPOSE",
            "clarification_question": None,
            "payload": {
                "name": "KT Smart Sports Hub (KTSSH)",
                "category": "project",
                "description": "Client project at Atarion Solutions",
                "associated_orgs": ["Atarion Solutions"],
            },
        },
        {
            "capability_id": "ongoing_items",
            "operation": "upsert",
            "evidence": "TTMS: Timetable Management System",
            "disposition": "PROPOSE",
            "clarification_question": None,
            "payload": {
                "name": "TTMS",
                "category": "project",
                "description": "Timetable Management System made voluntarily for UMT",
                "associated_orgs": ["Atarion Solutions", "UMT"],
            },
        },
    ]

    # Router erroneously omits PRESENT (only returns SELF) — backend must inherit PRESENT from open clarification!
    provider = _MultiItemStubProvider(router_groups=["SELF"], extraction_candidates=cands)
    out = await orchestrator.handle_chat_message(
        db_session,
        content=user_text,
        conversation_id=conv.id,
        provider=provider,
    )

    proposals = [p for p in out["proposals"] if p.command_type == "ongoing.upsert"]
    assert len(proposals) == 4
    assert all(p.status == "pending_approval" for p in proposals)
    names = {p.arguments_json["name"] for p in proposals}
    assert names == {
        "Autonomous Server Management and Deployment Platform",
        "DNF Trading",
        "KT Smart Sports Hub (KTSSH)",
        "TTMS",
    }
    # Zero rejected candidates in semantic telemetry
    asst_meta = out["assistant_message"].metadata_json
    assert asst_meta["semantic_telemetry"]["proposed_count"] == 4
    assert asst_meta["semantic_telemetry"]["rejected_count"] == 0
    assert "PRESENT" in asst_meta["semantic_telemetry"]["routed_groups"]

    # Unrelated active Constitution rule must NOT be injected into ref_ctx_lines
    sys_prompt, _ = provider.text_prompts[-1]
    assert "`Rule > No music (Spotify)`" not in sys_prompt
    assert "Mention ONLY these exact queued cards" in sys_prompt


@pytest.mark.asyncio
async def test_followup_references_long_prior_message_without_240_char_truncation(
    db_session,
    monkeypatch,
) -> None:
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")
    conv, _ = chat_svc.ensure_daily_conversation(db_session)

    long_bio = (
        "The organizations I'm connected with:\n"
        "- University of Management and Technology (UMT): I study Bachelors of Computer Science here. Student.\n"
        "- Knowledge Unit of Systems and Technology (KUST): This is basically the department inside UMT that I belong to. "
        "It includes these programs: CS, IT, AI, and SE.\n"
        "- Computer Science Society (CSS): The official society of KUST. I'm its President.\n"
        "- Atarion Solutions: A software startup since 2025. We work on AI, Web Dev, App Dev, 3D, etc. I'm CTO in it.\n\n"
        "Primary People:\n"
        "Anas: CEO of Atarion Solutions and Vice President of CS Society.\n"
        "Huzaifa: CFO of Atarion Solutions and General Secretory of CS Society.\n"
        "Anas and Huzaifa both are students in the same class as me.\n\n"
        "Ongoing Work:\n"
        "Autonomous Server Management and Deployment Platform: Our Final Year Project (with Huzaifa and Anas).\n"
        "DNF Trading: A 3D visualizer focused on dental instruments.\n"
        "KT Smart Sports Hub (KTSSH): Another project of Atarion Solutions for a client.\n"
        "TTMS: Timetable Management System. Atarion Solutions is making it for UMT voluntarily."
    )
    assert len(long_bio) > 900
    db_session.add(Message(conversation_id=conv.id, role="user", content=long_bio))
    db_session.flush()

    provider = _MultiItemStubProvider(
        router_groups=["PRESENT"],
        extraction_candidates=[
            {
                "capability_id": "ongoing_items",
                "operation": "upsert",
                "evidence": "DNF Trading",
                "disposition": "PROPOSE",
                "clarification_question": None,
                "payload": {"name": "DNF Trading", "category": "project"},
            }
        ],
    )
    await orchestrator.handle_chat_message(
        db_session,
        content="Also add the 'Ongoing Work' to ongoing please",
        conversation_id=conv.id,
        provider=provider,
    )

    router_call = next(c for c in provider.json_calls if c["capability"] == "domain_router")
    ext_call = next(c for c in provider.json_calls if c["capability"] == "dynamic_extraction")

    router_recent = router_call["user_payload"]["context"]["recent_messages"][0]["content"]
    ext_recent = ext_call["user_payload"]["context"]["recent_messages"][0]["content"]

    assert len(router_recent) <= 500
    assert "Autonomous Server Management and Deployment Platform" in ext_recent
    assert "DNF Trading" in ext_recent
    assert "KT Smart Sports Hub (KTSSH)" in ext_recent
    assert "TTMS: Timetable Management System" in ext_recent
