"""Comprehensive verification suite for the two-stage Capability-Driven Semantic Architecture."""
from __future__ import annotations

from datetime import datetime, timezone
from typing import Any

import httpx
import pytest

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime.action_registry import ALLOWED_COMMAND_TYPES
from app.agent.runtime.orchestrator import _execute_proposal_command, handle_chat_message
from app.config import settings
from app.cores import service as cores_svc
from app.infrastructure.models import CommandProposal, CoreAssessment, Goal, MemoryItem, Organization, Task
from app.main import app
from app.semantic.evaluation.dataset import load_evaluation_dataset, validate_dataset_integrity
from app.semantic.evaluation.runner import run_deterministic_suite
from app.semantic.extraction.prompt_builder import build_extraction_system_prompt
from app.semantic.extraction.schemas import (
    CandidatePayload,
    CoreLinkCandidate,
    DynamicExtractionOutput,
    ExtractionCandidate,
)
from app.semantic.extraction.service import validate_and_ground_candidates
from app.semantic.grounding.entity_resolution import EntityContext
from app.semantic.grounding.evidence import verify_evidence_grounding
from app.semantic.registry import (
    CAPABILITY_REGISTRY,
    Namespace,
    RoutingGroup,
    get_status_report,
    validate_operation_authorization,
    verify_registry_action_parity,
)
from app.semantic.shadow import clear_shadow_history, get_shadow_report


class _ScriptedProvider:
    """Deterministic local test ModelProvider tracking capability call sequences and prompt sizes."""

    def __init__(self, json_by_cap: dict[str, list[dict[str, Any]]] | None = None, reply_text: str = "Understood.") -> None:
        self.json_by_cap: dict[str, list[dict[str, Any]]] = {
            k: list(v) for k, v in (json_by_cap or {}).items()
        }
        self.reply_text = reply_text
        self.calls: list[dict[str, Any]] = []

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
        self.calls.append(
            {
                "capability": capability,
                "system_prompt": system_prompt,
                "user_payload": user_payload,
            }
        )
        queue = self.json_by_cap.get(capability, [])
        content = queue.pop(0) if queue else {}
        return ProviderResponse(
            content=content,
            model="scripted-qwen3.5-4b",
            latency_ms=12.5,
            prompt_tokens=150,
            completion_tokens=45,
        )

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.calls.append({"capability": "complete_text", "system_prompt": system_prompt, "user_prompt": user_prompt})
        return ProviderResponse(content=self.reply_text, model="scripted-qwen3.5-4b", latency_ms=18.0)


# ---------------------------------------------------------------------------
# 1. Central Capability Registry & Authorization
# ---------------------------------------------------------------------------


def test_capability_registry_parity_and_namespaces() -> None:
    from app.config import Settings

    assert Settings.model_fields["semantic_pipeline_mode"].default == "v2"
    parity = verify_registry_action_parity()
    assert parity["missing_from_registry"] == set()
    assert parity["extra_in_registry"] == set()

    namespaces = {c.namespace for c in CAPABILITY_REGISTRY.values()}
    assert {Namespace.ME, Namespace.AGENT, Namespace.PRESENT, Namespace.PAST, Namespace.FUTURE, Namespace.SYSTEM}.issubset(
        namespaces
    )
    assert CAPABILITY_REGISTRY["memory"].routing_group is None

    status = get_status_report()
    assert len(status) == len(CAPABILITY_REGISTRY)
    assert sum(1 for v in status.values() if v["chat_support"]) >= 20


@pytest.mark.parametrize(
    ("cap_id", "op", "expected_ok"),
    [
        ("tasks", "create", True),
        ("goals", "add_milestone", True),
        ("constitution_rules", "propose_rule", True),
        ("constitution_rules", "delete", False),  # UI-only
        ("constitution_rules", "update", False),  # UI-only
        ("focus_sessions", "pause", False),  # UI/API-only
        ("goals", "add_dependency", False),  # UI/API-only
        ("personality", "confirm", False),  # UI-only
        ("memory", "resolve", False),  # UI-only
        ("current_trajectory", "read", False),  # Read-only / not chat write
        ("nonexistent_capability", "create", False),  # Unknown
    ],
)
def test_operation_authorization_blocks_ui_only_and_unknown(cap_id: str, op: str, expected_ok: bool) -> None:
    ok, cmd, reason = validate_operation_authorization(cap_id, op)
    assert ok is expected_ok
    if expected_ok:
        assert cmd in ALLOWED_COMMAND_TYPES or cmd == "agent_preferences.update"
        assert reason is None
    else:
        assert reason is not None


# ---------------------------------------------------------------------------
# 2. Dynamic Prompt Isolation
# ---------------------------------------------------------------------------


def test_dynamic_prompt_isolation_only_includes_routed_groups() -> None:
    prompt_future = build_extraction_system_prompt({RoutingGroup.FUTURE}, include_memory=False)
    assert 'capability_id="goals"' in prompt_future
    assert 'capability_id="finance_transactions"' not in prompt_future
    assert 'capability_id="constitution_rules"' not in prompt_future
    assert 'capability_id="os_app_control"' not in prompt_future
    assert 'capability_id="memory"' not in prompt_future

    prompt_self_with_mem = build_extraction_system_prompt({RoutingGroup.SELF}, include_memory=True)
    assert 'capability_id="user_profile"' in prompt_self_with_mem
    assert 'capability_id="memory"' in prompt_self_with_mem
    assert "MEMORY ELIGIBILITY POLICY" in prompt_self_with_mem


# ---------------------------------------------------------------------------
# 3. Evidence Grounding & Anti-Fabrication
# ---------------------------------------------------------------------------


def test_grounding_modes_and_anti_fabrication_rejections() -> None:
    msg = "Remind me to call Sara tomorrow at 4pm and log 1,850 PKR for dinner."
    res_exact = verify_evidence_grounding("call Sara tomorrow at 4pm", user_message=msg, payload={"title": "Call Sara"})
    assert res_exact.grounded and res_exact.mode == "exact_quote"

    res_norm = verify_evidence_grounding("call Sara tomorrow 4pm", user_message=msg, payload={"title": "Call Sara"})
    assert res_norm.grounded and res_norm.mode == "normalized_match"

    # Fabricated proper noun ("CreateX") not in user message or corpus must reject
    res_hallucinated_name = verify_evidence_grounding(
        "Remind me to call Sara tomorrow",
        user_message=msg,
        payload={"title": "Delegate CreateX Hackathon to Sara"},
    )
    assert not res_hallucinated_name.grounded
    assert "fabricated_proper_noun" in res_hallucinated_name.reason

    # Fabricated monetary amount not in message must reject
    res_fake_amt = verify_evidence_grounding(
        "log dinner expense",
        user_message=msg,
        payload={"amount_text": "9,500 PKR"},
    )
    assert not res_fake_amt.grounded
    assert "fabricated_amount" in res_fake_amt.reason

    # Purely quoted statement must reject
    quoted = '"I spent 5,000 PKR on keyboards yesterday"'
    res_quoted = verify_evidence_grounding("spent 5,000 PKR on keyboards", user_message=quoted)
    assert not res_quoted.grounded
    assert res_quoted.reason == "pure_quoted_utterance"


# ---------------------------------------------------------------------------
# 4. Semantic Boundaries & Memory Eligibility Gate
# ---------------------------------------------------------------------------


def test_semantic_boundaries_and_memory_deduplication() -> None:
    # A. Aspirational claim cannot mutate Core evidence
    asp_out = DynamicExtractionOutput(
        decision="PROPOSE",
        candidates=[
            ExtractionCandidate(
                capability_id="core_evidence",
                operation="record_evidence",
                evidence="I want to improve my Discipline",
                payload=CandidatePayload(
                    summary="Wants to improve Discipline",
                    links=[CoreLinkCandidate(core="discipline", signal="positive")],
                ),
            )
        ],
    )
    asp_res = validate_and_ground_candidates(
        asp_out,
        user_message="I want to improve my Discipline",
        selected_groups={RoutingGroup.CORES, RoutingGroup.FUTURE},
        include_memory=False,
        entity_ctx=EntityContext(grounded_corpus="I want to improve my Discipline"),
    )
    assert asp_res.accepted == []
    assert asp_res.rejected[0]["reason"] == "aspirational_or_ungrounded_core_claim"

    # B. Agent instruction misclassified as Constitution rule must reject
    inst_out = DynamicExtractionOutput(
        decision="PROPOSE",
        candidates=[
            ExtractionCandidate(
                capability_id="constitution_rules",
                operation="propose_rule",
                evidence="Don't recommend YouTube videos in your replies",
                payload=CandidatePayload(title="No video suggestions", description="Don't recommend YouTube videos"),
            )
        ],
    )
    inst_res = validate_and_ground_candidates(
        inst_out,
        user_message="Don't recommend YouTube videos in your replies",
        selected_groups={RoutingGroup.RULES, RoutingGroup.AGENT},
        include_memory=False,
        entity_ctx=EntityContext(grounded_corpus="Don't recommend YouTube videos in your replies"),
    )
    assert inst_res.accepted == []
    assert inst_res.rejected[0]["reason"] == "assistant_instruction_not_constitution"

    # C. Structured entity preferred over duplicate memory.add
    mem_dup_out = DynamicExtractionOutput(
        decision="PROPOSE",
        candidates=[
            ExtractionCandidate(
                capability_id="commitments",
                operation="create",
                evidence="promised Alex to submit the audit report on Tuesday",
                payload=CandidatePayload(title="Submit audit report to Alex", counterparty="Alex", due_phrase="Tuesday"),
            ),
            ExtractionCandidate(
                capability_id="memory",
                operation="add",
                evidence="promised Alex to submit the audit report on Tuesday",
                payload=CandidatePayload(statement="User promised Alex to submit the audit report on Tuesday"),
            ),
        ],
    )
    mem_dup_res = validate_and_ground_candidates(
        mem_dup_out,
        user_message="Remember I promised Alex to submit the audit report on Tuesday",
        selected_groups={RoutingGroup.PRESENT},
        include_memory=True,
        entity_ctx=EntityContext(grounded_corpus="Remember I promised Alex to submit the audit report on Tuesday"),
        now=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc),
    )
    assert [a.command_type for a in mem_dup_res.accepted] == ["commitments.create"]
    assert mem_dup_res.rejected[0]["reason"] == "structured_entity_preferred_over_memory"

    # D. Commitment preferred over duplicate task in same turn
    dup_task_out = DynamicExtractionOutput(
        decision="PROPOSE",
        candidates=[
            ExtractionCandidate(
                capability_id="commitments",
                operation="create",
                evidence="promised Hamza to drop off his notes tomorrow",
                payload=CandidatePayload(title="Drop off notes to Hamza", counterparty="Hamza", due_phrase="tomorrow"),
            ),
            ExtractionCandidate(
                capability_id="tasks",
                operation="create",
                evidence="drop off his notes tomorrow",
                payload=CandidatePayload(title="Drop off notes", due_phrase="tomorrow"),
            ),
        ],
    )
    dup_task_res = validate_and_ground_candidates(
        dup_task_out,
        user_message="Promised Hamza to drop off his notes tomorrow",
        selected_groups={RoutingGroup.PRESENT},
        include_memory=False,
        entity_ctx=EntityContext(grounded_corpus="Promised Hamza to drop off his notes tomorrow"),
        now=datetime(2026, 12, 17, 10, 0, tzinfo=timezone.utc),
    )
    assert [a.command_type for a in dup_task_res.accepted] == ["commitments.create"]
    assert dup_task_res.rejected[0]["reason"] == "commitment_preferred_over_duplicate_task"


# ---------------------------------------------------------------------------
# 5. End-to-End Orchestrator: v2 Mode, Latency Calls, Proposals, Core Cascades
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_v2_ordinary_chat_and_readonly_use_single_semantic_call(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")

    # Ordinary casual lifestyle update -> 1 router call, NO Stage-2 call, ZERO proposals
    p1 = _ScriptedProvider(
        json_by_cap={
            "domain_router": [
                {
                    "turn_kind": "conversation",
                    "routing_groups": [],
                    "pending_question_answered": False,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                }
            ]
        },
        reply_text="Nice consistency with fresh foods lately!",
    )
    res1 = await handle_chat_message(
        db_session,
        content="I've been eating more fruits, drinking fresh juice, and avoiding fast food recently.",
        provider=p1,
    )
    assert res1["proposals"] == []
    meta1 = res1["assistant_message"].metadata_json
    assert meta1["semantic_pipeline_mode"] == "v2"
    assert meta1["semantic_telemetry"]["llm_calls"] == 1
    assert db_session.query(Goal).count() == 0
    assert db_session.query(MemoryItem).count() == 0

    # Read-only query -> 1 router call, NO Stage-2 call
    p2 = _ScriptedProvider(
        json_by_cap={
            "domain_router": [
                {
                    "turn_kind": "read_only_query",
                    "routing_groups": ["KNOWLEDGE_QUERY"],
                    "pending_question_answered": False,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                }
            ]
        },
        reply_text="Here is a cohesive overview of your personality and traits.",
    )
    res2 = await handle_chat_message(
        db_session,
        content="What do you know about me? Personality and all",
        conversation_id=res1["conversation_id"],
        provider=p2,
    )
    assert res2["proposals"] == []
    assert res2["assistant_message"].metadata_json["semantic_telemetry"]["llm_calls"] == 1


@pytest.mark.asyncio
async def test_v2_multi_intent_live_update_execution_and_core_cascade(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")

    # Turn 1: Multi-intent (Organization + Task + suppressed duplicate memory) in 2 semantic calls
    p1 = _ScriptedProvider(
        json_by_cap={
            "domain_router": [
                {
                    "turn_kind": "state_change",
                    "routing_groups": ["PRESENT", "RELATIONSHIPS"],
                    "pending_question_answered": False,
                    "explicit_memory_request": True,
                    "needs_clarification": False,
                }
            ],
            "dynamic_extraction": [
                {
                    "decision": "PROPOSE",
                    "clarification_question": None,
                    "candidates": [
                        {
                            "capability_id": "organizations",
                            "operation": "upsert",
                            "evidence": "President of CSS at UMT Sialkot",
                            "disposition": "PROPOSE",
                            "clarification_question": None,
                            "payload": {"name": "CSS UMT Sialkot", "org_type": "society", "role": "President"},
                        },
                        {
                            "capability_id": "tasks",
                            "operation": "create",
                            "evidence": "delegate sponsorship tasks tomorrow",
                            "disposition": "PROPOSE",
                            "clarification_question": None,
                            "payload": {"title": "Delegate sponsorship tasks", "due_phrase": "tomorrow", "quadrant": "delegate"},
                        },
                        {
                            "capability_id": "memory",
                            "operation": "add",
                            "evidence": "delegate sponsorship tasks tomorrow",
                            "disposition": "PROPOSE",
                            "clarification_question": None,
                            "payload": {"statement": "User needs to delegate sponsorship tasks tomorrow"},
                        },
                    ],
                }
            ],
        }
    )
    turn1 = await handle_chat_message(
        db_session,
        content="I am President of CSS UMT Sialkot and I need to delegate sponsorship tasks tomorrow.",
        provider=p1,
    )
    cmds1 = sorted(p.command_type for p in turn1["proposals"])
    assert cmds1 == ["relationships.upsert_organization", "tasks.create"]
    assert turn1["assistant_message"].metadata_json["semantic_telemetry"]["llm_calls"] == 2
    assert db_session.query(Task).count() == 0  # Requires user approval first!

    # Turn 2: Pending proposal live update adding subtasks cleanly
    task_prop = next(p for p in turn1["proposals"] if p.command_type == "tasks.create")
    p2 = _ScriptedProvider(
        json_by_cap={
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
                            "capability_id": "tasks",
                            "operation": "update",
                            "evidence": "add subtasks email sponsors and prepare brochure",
                            "disposition": "PROPOSE",
                            "clarification_question": None,
                            "payload": {
                                "target_ref": "P1",
                                "subtasks": ["Email sponsors", "Prepare brochure"],
                            },
                        }
                    ],
                }
            ],
        }
    )
    await handle_chat_message(
        db_session,
        content="For that pending task, add subtasks email sponsors and prepare brochure.",
        conversation_id=turn1["conversation_id"],
        provider=p2,
    )
    db_session.refresh(task_prop)
    assert task_prop.revision_count == 2
    assert [s["title"] for s in task_prop.arguments_json["subtasks"]] == ["Email sponsors", "Prepare brochure"]

    # Approve and execute both proposals -> persisted in PostgreSQL
    for pr in turn1["proposals"]:
        pr.status = "approved"
        _execute_proposal_command(db_session, pr, actor="user")
    db_session.commit()
    assert db_session.query(Organization).filter(Organization.name == "CSS UMT Sialkot").count() == 1
    assert db_session.query(Task).filter(Task.title == "Delegate sponsorship tasks").count() == 1

    # Verify Core cascade & Discipline-only strictness isolation under v2
    disc_before = cores_svc.get_current_score(db_session, "discipline")
    hon_before = cores_svc.get_current_score(db_session, "honor")
    strict_before = cores_svc.get_strictness_state(db_session).current_level

    p3 = _ScriptedProvider(
        json_by_cap={
            "domain_router": [
                {
                    "turn_kind": "state_change",
                    "routing_groups": ["CORES"],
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
                            "capability_id": "core_evidence",
                            "operation": "record_evidence",
                            "evidence": "returned the misplaced wallet with full integrity",
                            "disposition": "PROPOSE",
                            "clarification_question": None,
                            "payload": {
                                "summary": "Returned misplaced wallet with full integrity",
                                "links": [{"core": "honor", "signal": "positive", "impact_scale": "major"}],
                            },
                        }
                    ],
                }
            ],
        }
    )
    turn3 = await handle_chat_message(
        db_session,
        content="I returned the misplaced wallet with full integrity today.",
        conversation_id=turn1["conversation_id"],
        provider=p3,
    )
    ev_prop = next(p for p in turn3["proposals"] if p.command_type == "cores.record_evidence")
    ev_prop.status = "approved"
    _execute_proposal_command(db_session, ev_prop, actor="user")
    db_session.commit()

    # Honor increased, Discipline score & Discipline strictness level completely isolated!
    assert cores_svc.get_current_score(db_session, "honor") > hon_before
    assert cores_svc.get_current_score(db_session, "discipline") == disc_before
    assert cores_svc.get_strictness_state(db_session).current_level == strict_before
    assert db_session.query(CoreAssessment).count() >= 1


# ---------------------------------------------------------------------------
# 6. Shadow Mode Zero-Side-Effect Guarantee, Diagnostics API & Rollback
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_shadow_mode_is_read_only_and_legacy_rollback_works(db_session, monkeypatch: pytest.MonkeyPatch) -> None:
    clear_shadow_history()
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "shadow")

    # Legacy creates a memory card on an ordinary lifestyle remark; v2 shadow returns NO_ACTION.
    # Shadow MUST NOT create/delete DB rows and MUST log disagreement cleanly.
    p = _ScriptedProvider(
        json_by_cap={
            "intent_routing": [{"intents": ["general_chat"], "needs_clarification": False}],
            "memory_extraction": [
                {
                    "memories": [
                        {
                            "action": "add",
                            "category": "identity_preference",
                            "statement": "User drank fresh orange juice today",
                            "basis": "user_stated",
                            "target_id": None,
                        }
                    ]
                }
            ],
            "domain_router": [
                {
                    "turn_kind": "conversation",
                    "routing_groups": [],
                    "pending_question_answered": False,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                }
            ],
        }
    )
    res = await handle_chat_message(db_session, content="I drank fresh orange juice while coding today.", provider=p)
    shadow = res["assistant_message"].metadata_json["semantic_shadow"]
    assert shadow["agreed"] is False
    assert shadow["memory_pollution_prevented"] == 1
    assert shadow["v2_commands"] == []
    assert [pr.command_type for pr in res["proposals"]] == ["memory.add"]
    assert db_session.query(CommandProposal).filter(CommandProposal.conversation_id == res["conversation_id"]).count() == 1

    # Diagnostics endpoint exposes ring buffer report + registry status
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
        resp = await client.get("/api/v1/diagnostics/semantic-shadow")
        assert resp.status_code == 200
        body = resp.json()
        assert body["shadow"]["total_comparisons"] == 1
        assert body["shadow"]["memory_pollution_prevented_total"] == 1
        assert len(body["registry_status"]) == len(CAPABILITY_REGISTRY)

    # Rollback to legacy skips v2 shadow & v2 extractor completely
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "legacy")
    p_leg = _ScriptedProvider(
        json_by_cap={
            "intent_routing": [{"intents": ["general_chat"], "needs_clarification": False}],
            "memory_extraction": [
                {
                    "memories": []
                }
            ],
        }
    )
    res_leg = await handle_chat_message(db_session, content="Just stretching after coding.", provider=p_leg)
    assert res_leg["assistant_message"].metadata_json["semantic_pipeline_mode"] == "legacy"
    assert res_leg["assistant_message"].metadata_json["semantic_shadow"] is None
    assert not any(c["capability"] in {"domain_router", "dynamic_extraction"} for c in p_leg.calls)
    assert get_shadow_report()["total_comparisons"] == 1


# ---------------------------------------------------------------------------
# 7. Reviewed Evaluation Dataset (>= 240 examples) & Metrics Engine
# ---------------------------------------------------------------------------


def test_evaluation_dataset_and_deterministic_runner() -> None:
    examples = load_evaluation_dataset()
    integrity = validate_dataset_integrity(examples)
    assert integrity["valid"] is True, integrity["errors"]
    assert integrity["count"] >= 240
    assert integrity["unique_messages"] == integrity["count"]
    assert integrity["category_count"] == 26
    assert integrity["contrastive_pair_groups"] >= 25

    suite = run_deterministic_suite(examples)
    assert suite["status"] == "PASS"
    assert suite["adversarial_probes"]["blocked"] == suite["adversarial_probes"]["total"]
    assert suite["metrics"]["clarification_accuracy"] == 1.0
    assert suite["metrics"]["false_positive_proposal_rate"] == 0.0
    assert suite["metrics"]["memory_pollution_rate"] == 0.0


def test_normalize_reference_tags_renders_chevron_code() -> None:
    from app.agent.runtime.orchestrator import _normalize_reference_tags

    raw = "Since [Core: Discipline] and `[Core: Health]` are lower while [Rule: No Music] applies."
    assert _normalize_reference_tags(raw) == (
        "Since `Core > Discipline` and `Core > Health` are lower while `Rule > No Music` applies."
    )
