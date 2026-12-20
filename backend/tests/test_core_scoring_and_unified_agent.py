"""Comprehensive tests for Core Scoring (-100..100), Clarify-First Anti-Assumption, 4-Section Agentic Actions, and pgvector Index."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.cores import service as cores_svc
from app.goals import service as goals_svc
from app.history import service as history_svc
from app.identity import service as identity_svc
from app.infrastructure.db import engine, ensure_postgres_schema_upgrades, utc_now
from app.infrastructure.models import KnowledgeEmbedding
from app.main import create_app
from app.memory import knowledge_index
from app.ongoing import service as ongoing_svc
from app.tasks import service as tasks_svc


class UnifiedScriptedProvider:
    def __init__(self, script: dict[str, Any] | list[dict[str, Any]]) -> None:
        self.script = script
        self.turn = -1
        self.text_prompts: list[tuple[str, str]] = []

    def next_turn(self) -> None:
        self.turn += 1

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="fake", model="fake-4b")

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
        cur = self.script[self.turn] if isinstance(self.script, list) else self.script
        val = cur.get(capability)
        if callable(val):
            val = val(user_payload)
        if val is None:
            defaults: dict[str, Any] = {
                "intent_routing": {"intents": ["general_chat"], "needs_clarification": False},
                "commitment_extraction": {"items": []},
                "finance_extraction": {"transactions": []},
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
                "memory_extraction": {"memories": []},
                "goal_extraction": {"items": []},
                "core_evidence_classification": {"links": [], "needs_more_info": False},
                "structured_record_extraction": {
                    "constitution_rules": [],
                    "opportunities": [],
                    "decisions": [],
                    "hall_records": [],
                    "moral_events": [],
                    "profile_updates": {"profile_fields": {}, "personality_notes": []},
                    "focus_actions": [],
                    "financial_goals": [],
                    "ongoing_conclusions": [],
                },
            }
            val = defaults[capability]
        return ProviderResponse(content=val, model="fake-4b", latency_ms=2.0)

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.text_prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content="Clarified response.", model="fake-4b", latency_ms=2.0)


def test_core_scoring_math_damping_bands_and_honor_strictness_invariant(db_session) -> None:
    # 1. Scale ordering: tiny < minor < moderate < major < transformative
    deltas = []
    for scale in ("tiny", "minor", "moderate", "major", "transformative"):
        pv = cores_svc.preview_score_event(db_session, core_slug="mastery", signal="positive", impact_scale=scale)
        deltas.append(pv["projected_delta"])
    assert deltas == sorted(deltas)
    assert len(set(deltas)) == 5

    # 2. Edge damping pushes toward ±100 slowly, recovery toward 0 stays undamped
    d_near_top, new_top = cores_svc.compute_damped_delta(80.0, 10.0)
    d_recover, new_rec = cores_svc.compute_damped_delta(80.0, -10.0)
    assert 0 < d_near_top < 10.0
    assert new_top == round(80.0 + d_near_top, 2)
    assert d_recover == -10.0
    assert new_rec == 70.0

    # 3. Hard clamping [-100.00, 100.00]
    assert cores_svc.clamp_score(145.6789) == 100.0
    assert cores_svc.clamp_score(-145.6789) == -100.0

    # 4. Band mapping
    assert cores_svc.score_to_qualitative_state(-15.0) == "needs_attention"
    assert cores_svc.score_to_qualitative_state(0.0) == "steady"
    assert cores_svc.score_to_qualitative_state(15.0) == "improving"

    # 5. Honor must NEVER change Discipline strictness, even on transformative negative drops
    st_before = cores_svc.get_strictness_state(db_session).current_level
    cores_svc.apply_score_event(
        db_session,
        core_slug="honor",
        signal="negative",
        impact_scale="transformative",
        summary="Serious dishonesty incident",
        event_source="test",
    )
    assert cores_svc.get_current_score(db_session, "honor") == -20.0
    assert cores_svc.get_strictness_state(db_session).current_level == st_before

    # 6. Discipline score DOES govern adaptive strictness within bounds
    cores_svc.apply_score_event(
        db_session,
        core_slug="discipline",
        signal="negative",
        impact_scale="transformative",
        summary="Sustained abandonment of rules",
        event_source="test",
    )
    assert cores_svc.get_current_score(db_session, "discipline") == -20.0
    assert cores_svc.get_strictness_state(db_session).current_level == 3

    # Calibration endpoint works cleanly
    cal = cores_svc.calibrate_core_score(db_session, core_slug="discipline", target_score=32.75, reason="Sustained recovery week")
    assert cal.score == 32.75
    assert cal.delta == 52.75
    assert cores_svc.get_strictness_state(db_session).current_level == 1


def test_verified_event_cascades_and_violation_cooldown(db_session) -> None:
    cores_svc.seed_cores(db_session)

    # Task + commitment completion
    t = tasks_svc.create_task(
        db_session,
        title="Deliver project specs",
        kind="commitment",
        is_important=True,
        due_at=utc_now() + timedelta(days=1),
        counterparty="Ali",
    )
    tasks_svc.update_task(db_session, t.id, {"status": "completed"})
    assert cores_svc.get_current_score(db_session, "discipline") == 1.75
    assert cores_svc.get_current_score(db_session, "credibility") == 1.75
    assert cores_svc.get_current_score(db_session, "relationships") == 0.50

    # Milestone verified + Goal completed
    g = goals_svc.create_goal(db_session, title="Ship Pacteus v2", milestones=["Design", "Build"])
    goals_svc.update_milestone_status(db_session, g.milestones[0].id, "verified_complete", actor="user")
    assert cores_svc.get_current_score(db_session, "mastery") == 4.50
    goals_svc.update_goal(db_session, g.id, {"status": "completed"})
    expected_mastery = round(4.50 + cores_svc.compute_damped_delta(4.50, 10.0)[0], 2)
    assert cores_svc.get_current_score(db_session, "mastery") == expected_mastery

    # Focus session 95 minutes -> moderate discipline boost
    fs = history_svc.start_focus_session(db_session, label="Deep Architecture")
    disc_before = cores_svc.get_current_score(db_session, "discipline")
    history_svc.update_focus_session(db_session, fs.id, action="end", elapsed_seconds=5700)
    assert cores_svc.get_current_score(db_session, "discipline") == round(disc_before + 4.50, 2)

    # Hall of Shame drops discipline by moderate (4.50), Decision outcome lifts wisdom a little, once
    disc_mid = cores_svc.get_current_score(db_session, "discipline")
    history_svc.create_hall_record(db_session, kind="shame", title="Skipped exam prep", description="Procrastinated all evening")
    assert cores_svc.get_current_score(db_session, "discipline") == round(disc_mid - 4.50, 2)

    dec = history_svc.create_decision(
        db_session, title="Use PG 18", context="DB migration", alternatives=["SQLite"], reasoning="Real pgvector support"
    )
    history_svc.update_decision_outcome(db_session, dec.id, actual_outcome="Fast & reliable", lessons_learned="Never compromise DB")
    # a recorded outcome moves Wisdom a little, once (mixed + a lesson = +0.5; see history_svc.WISDOM_FOR_OUTCOME)
    assert cores_svc.get_current_score(db_session, "wisdom") == 0.5

    # Constitution violation penalty has 30m cooldown so polling doesn't stack
    disc_v0 = cores_svc.get_current_score(db_session, "discipline")
    cores_svc.record_verified_event_shift(
        db_session, event_kind="constitution_violation", title="No Instagram", severity="high", rule_id="r-insta"
    )
    disc_v1 = cores_svc.get_current_score(db_session, "discipline")
    assert disc_v1 == round(disc_v0 - 1.75, 2)
    cores_svc.record_verified_event_shift(
        db_session, event_kind="constitution_violation", title="No Instagram", severity="high", rule_id="r-insta"
    )
    assert cores_svc.get_current_score(db_session, "discipline") == disc_v1


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "vague_msg",
    [
        "Well, all my core needs attention",
        "Honestly my discipline and health are slipping badly",
        "All of my cores feel neglected lately",
    ],
)
async def test_anti_assumption_clarify_first_across_vague_core_claims(db_session, vague_msg: str) -> None:
    # Seed stored needs_attention state + memory to prove CLARIFY_FIRST suppresses lecturing/leakage
    cores_svc.record_assessment(
        db_session,
        core_slug="health",
        summary="Recovering weight and vitamin D",
        score=-15.0,
        qualitative_state="needs_attention",
        event_source="persona_import",
        derive_state_from_score=False,
    )
    cores_svc.record_assessment(
        db_session,
        core_slug="financial_responsibility",
        summary="German language freelance goal pending",
        score=-15.0,
        qualitative_state="needs_attention",
        event_source="persona_import",
        derive_state_from_score=False,
    )
    identity_svc.update_agent_preferences(db_session, {"include_references": True}, actor="user")

    provider = UnifiedScriptedProvider(
        [
            {"intent_routing": {"intents": ["reflection_request"], "needs_clarification": False}},
            {
                "intent_routing": {"intents": ["assistant_reply", "event_report"], "needs_clarification": False},
                "core_evidence_classification": {
                    "links": [{"core": "discipline", "signal": "negative", "impact_scale": "moderate"}],
                    "needs_more_info": False,
                },
            },
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(db_session, content=vague_msg, provider=provider)
    assert t1["proposals"] == []
    assert t1["assistant_message"].metadata_json["turn_mode"] == "CLARIFY_FIRST"
    sys_prompt, _ = provider.text_prompts[-1]
    assert "TURN MODE: CLARIFY_FIRST" in sys_prompt
    assert "Recovering weight" not in sys_prompt
    assert "German language freelance" not in sys_prompt
    assert cores_svc.get_current_score(db_session, "health") == -15.0

    # Turn 2: user explains concrete reason -> exits CLARIFY_FIRST, proposes score preview, shifts upon approval
    provider.next_turn()
    t2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=t1["conversation_id"],
        content="Because I skipped studying all week and watched YouTube Shorts late every night",
        provider=provider,
    )
    ev_props = [p for p in t2["proposals"] if p.command_type == "cores.record_evidence"]
    assert len(ev_props) == 1
    assert ev_props[0].status == "pending_approval"
    previews = ev_props[0].arguments_json["score_previews"]
    assert previews[0]["core_slug"] == "discipline"
    assert previews[0]["projected_delta"] == -4.50

    orchestrator.approve_proposal(db_session, ev_props[0].id)
    assert cores_svc.get_current_score(db_session, "discipline") == -4.50


@pytest.mark.asyncio
async def test_universal_4_section_live_drafts_dedup_and_execution(db_session) -> None:
    provider = UnifiedScriptedProvider(
        [
            # Turn 1: Me (constitution URL rule + profile/personality + calibration) + dedup check against memory.add
            {
                "intent_routing": {"intents": ["constitution_change", "profile_update"], "needs_clarification": False},
                "structured_record_extraction": {
                    "constitution_rules": [
                        {
                            "title": "No Instagram on Firefox",
                            "description": "Close Firefox when Instagram is visited",
                            "rule_type": "explicit_prohibition",
                            "applications": ["Firefox"],
                            "content_patterns": ["https://instagram.com/*"],
                            "trigger_mode": "always",
                            "grace_minutes": 0,
                            "severity": "high",
                            "allow_close": True,
                            "exceptions": [],
                        }
                    ],
                    "opportunities": [],
                    "decisions": [],
                    "hall_records": [],
                    "moral_events": [],
                    "profile_updates": {
                        "profile_fields": {"occupation": "Systems Engineer"},
                        "personality_notes": ["Prefers deterministic architectures over heuristics"],
                    },
                    "focus_actions": [],
                    "financial_goals": [],
                    "ongoing_conclusions": [],
                },
                "memory_extraction": {
                    "memories": [
                        {
                            "category": "identity_preference",
                            "statement": "User prefers deterministic architectures over heuristics.",
                            "basis": "user_stated",
                            "action": "add",
                            "target_id": None,
                        }
                    ]
                },
            },
            # Turn 2: Past (Decision + Hall of Fame) & Present (Financial Goal)
            {
                "intent_routing": {"intents": ["past_record", "transaction"], "needs_clarification": False},
                "structured_record_extraction": {
                    "constitution_rules": [],
                    "opportunities": [],
                    "decisions": [
                        {
                            "action": "create",
                            "title": "Standardize all agents",
                            "context": "Old runtime assumed fields",
                            "alternatives": ["Keep ad-hoc"],
                            "reasoning": "Single action registry eliminates drift",
                            "expected_outcome": "Deterministic turns",
                            "actual_outcome": None,
                            "lessons_learned": None,
                        }
                    ],
                    "hall_records": [
                        {
                            "kind": "fame",
                            "title": "Migrated cleanly to PostgreSQL 18",
                            "description": "Completed full pgvector migration with zero data loss",
                            "lesson": "Never use cheap fallbacks",
                        }
                    ],
                    "moral_events": [],
                    "profile_updates": {"profile_fields": {}, "personality_notes": []},
                    "focus_actions": [],
                    "financial_goals": [
                        {
                            "title": "Emergency Fund",
                            "amount_text": "200,000",
                            "currency": "PKR",
                            "target_phrase": None,
                        }
                    ],
                    "ongoing_conclusions": [],
                },
            },
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(
        db_session,
        content="Block https://instagram.com/* on Firefox with auto-close, update my occupation to Systems Engineer, and note I prefer deterministic architectures",
        provider=provider,
    )
    cmds1 = {p.command_type for p in t1["proposals"]}
    assert {"constitution.propose_rule", "profile.update", "personality.add"} <= cmds1
    # Redundant memory.add duplicating personality.add should have been dropped cleanly
    assert "memory.add" not in cmds1
    for p in t1["proposals"]:
        assert p.status == "pending_approval"
        orchestrator.approve_proposal(db_session, p.id)

    prof = identity_svc.get_or_create_profile(db_session)
    assert prof.occupation == "Systems Engineer"
    assert any("deterministic" in d.content.lower() for d in identity_svc.list_personality_descriptions(db_session))

    provider.next_turn()
    t2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=t1["conversation_id"],
        content="Log decision Standardize all agents, add Hall of Fame Migrated cleanly to PostgreSQL 18, and financial goal Emergency Fund 200,000 PKR",
        provider=provider,
    )
    cmds2 = {p.command_type for p in t2["proposals"]}
    assert {"history.add_decision", "history.add_hall_record", "finance.create_goal"} <= cmds2
    for p in t2["proposals"]:
        orchestrator.approve_proposal(db_session, p.id)

    assert len(history_svc.list_decisions(db_session)) == 1
    assert len(history_svc.list_hall_records(db_session, kind="fame")) == 1
    # Hall of Fame approval cascaded credibility score automatically
    assert cores_svc.get_current_score(db_session, "credibility") == 4.50


def test_unified_4_section_pgvector_index_and_idempotent_backfill(db_session, monkeypatch) -> None:
    # Provide deterministic 768-dim embeddings so pgvector cosine_distance runs natively on PG18
    def fake_embed(text: str) -> list[float]:
        vec = [0.0] * 768
        low = text.lower()
        if "postgresql" in low or "database" in low or "migration" in low:
            vec[0] = 1.0
        elif "marathon" in low or "running" in low:
            vec[1] = 1.0
        else:
            vec[2] = 1.0
        return vec

    monkeypatch.setattr(knowledge_index, "embed_text", fake_embed)

    history_svc.create_decision(
        db_session,
        title="PostgreSQL 18 Migration",
        context="Upgraded storage engine",
        alternatives=["SQLite"],
        reasoning="Native pgvector cosine distance",
    )
    goals_svc.create_goal(db_session, title="Run half marathon", milestones=["10k run"])
    ongoing_svc.create_ongoing_item(db_session, name="Pacteus", category="project", description="Database reliability")

    synced_count = knowledge_index.sync_all_knowledge_embeddings(db_session, only_missing=True)
    assert synced_count >= 3
    assert db_session.query(KnowledgeEmbedding).count() >= 3

    hits = knowledge_index.search_knowledge(db_session, "database migration decisions", limit=5)
    assert any(h["entity_type"] == "decision" and "PostgreSQL" in h["title"] for h in hits)

    digest = knowledge_index.build_live_today_digest(db_session, tz_name="UTC")
    assert "Core Scores (-100..+100)" in digest["text"]
    assert len(digest["core_scoreboard"]) == 8

    # Backfill legacy_unscored assessments preserves summaries and populates scores idempotently
    legacy = cores_svc.record_assessment(
        db_session,
        core_slug="mastery",
        summary="Legacy CS record",
        qualitative_state="improving",
        event_source="legacy_unscored",
    )
    legacy.score = 0.0
    legacy.delta = 0.0
    db_session.flush()
    assert cores_svc.backfill_core_scores(db_session) == 1
    db_session.refresh(legacy)
    assert legacy.score == 20.0
    assert legacy.summary == "Legacy CS record"
    assert cores_svc.backfill_core_scores(db_session) == 0
    db_session.commit()

    # Idempotent DDL upgrade call succeeds cleanly once transaction locks are released
    ensure_postgres_schema_upgrades(engine)


def test_pydantic_ai_models_schema_parity() -> None:
    """Guard against drift between JSON schemas and PydanticAI NativeOutput grammars."""
    from typing import get_args
    from app.agent.providers.pydantic_ai_models import CAPABILITY_OUTPUT_MODELS, CoreEvidenceLink, IntentLabel
    from app.agent.runtime.validator import get_output_schema

    ir_schema = get_output_schema("intent_routing")
    schema_intents = set(ir_schema["properties"]["intents"]["items"]["enum"])
    model_intents = set(get_args(IntentLabel))
    assert schema_intents == model_intents

    ev_schema = get_output_schema("core_evidence_classification")
    schema_scales = set(ev_schema["properties"]["links"]["items"]["properties"]["impact_scale"]["enum"])
    model_scales = set(get_args(CoreEvidenceLink.model_fields["impact_scale"].annotation))
    assert schema_scales == model_scales

    assert "structured_record_extraction" in CAPABILITY_OUTPUT_MODELS


@pytest.mark.asyncio
async def test_goal_fallthrough_and_diet_update_scoping(db_session) -> None:
    # Seed an unrelated flagged core (discipline) to verify it does NOT leak into diet/health ref_block
    cores_svc.record_assessment(
        db_session,
        core_slug="discipline",
        summary="Flagged discipline backlog",
        score=-15.0,
        qualitative_state="needs_attention",
        event_source="persona_import",
        derive_state_from_score=False,
    )
    cores_svc.record_assessment(
        db_session,
        core_slug="health",
        summary="Baseline health",
        score=-15.0,
        qualitative_state="needs_attention",
        event_source="persona_import",
        derive_state_from_score=False,
    )
    identity_svc.update_agent_preferences(db_session, {"include_references": True}, actor="user")

    # Even if a misbehaving extractor emits progress="partial" or milestone_update with goal_id=None,
    # goals.create MUST NOT be created for a diet/health lifestyle update.
    provider = UnifiedScriptedProvider(
        [
            {
                "intent_routing": {"intents": ["event_report", "goal"], "needs_clarification": False},
                "goal_extraction": {
                    "items": [
                        {
                            "kind": "new_goal",
                            "title": "eating fruits",
                            "target_phrase": None,
                            "milestones": [],
                            "goal_id": None,
                            "progress": "partial",
                        },
                        {
                            "kind": "milestone_update",
                            "title": "avoiding fast food",
                            "target_phrase": None,
                            "milestones": [],
                            "goal_id": None,
                            "progress": "partial",
                        },
                    ]
                },
                "core_evidence_classification": {
                    "links": [{"core": "health", "signal": "positive", "impact_scale": "minor"}],
                    "needs_more_info": False,
                },
            }
        ]
    )

    provider.next_turn()
    res = await orchestrator.handle_chat_message(
        db_session,
        content="I've been eating more fruits, drinking fresh stuff and avoiding fast food recently",
        provider=provider,
    )
    cmds = [p.command_type for p in res["proposals"]]
    assert "goals.create" not in cmds
    assert "cores.record_evidence" in cmds

    core_prop = next(p for p in res["proposals"] if p.command_type == "cores.record_evidence")
    assert core_prop.arguments_json["links"][0]["core"] == "health"
    assert core_prop.arguments_json["links"][0]["signal"] == "positive"
    assert core_prop.arguments_json["score_previews"][0]["projected_delta"] > 0

    sys_prompt, _ = provider.text_prompts[-1]
    assert "`Core > Health`" in sys_prompt
    assert "`Core > Discipline`" not in sys_prompt

