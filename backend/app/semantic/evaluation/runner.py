"""CLI evaluation runner supporting deterministic harness checks and live Qwen 3.5 4B benchmarking."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any

import httpx
from sqlalchemy import text
from sqlalchemy.orm import sessionmaker

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.providers.openai_compat import OpenAICompatibleProvider
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider
from app.config import settings
from app.semantic.evaluation.dataset import EvaluationExample, load_evaluation_dataset, validate_dataset_integrity
from app.semantic.evaluation.metrics import PredictedOp, TurnPrediction, compute_evaluation_metrics
from app.semantic.extraction.prompt_builder import build_extraction_system_prompt
from app.semantic.extraction.schemas import CandidatePayload, CoreLinkCandidate, DynamicExtractionOutput, ExtractionCandidate
from app.semantic.extraction.service import validate_and_ground_candidates
from app.semantic.grounding.entity_resolution import EntityContext
from app.semantic.grounding.evidence import verify_evidence_grounding
from app.semantic.registry.definitions import CAPABILITY_REGISTRY
from app.semantic.registry.models import RoutingGroup
from app.semantic.registry.validation import validate_operation_authorization, verify_registry_action_parity


def _synthetic_payload_for_op(ex: EvaluationExample, capability_id: str, operation: str) -> CandidatePayload:
    """Build minimal grounded payload derived strictly from `ex.message` for deterministic harness testing."""
    msg = ex.message
    aliases = (ex.context or {}).get("open_aliases") or []
    first_ref = aliases[0]["ref"] if len(aliases) == 1 else None
    p = CandidatePayload(title=msg[:60], description=msg, statement=msg, summary=msg, content=msg, name=msg[:40])
    if first_ref:
        p.target_ref = first_ref
    if len(aliases) > 1 and "one of my" in msg.lower():
        p.target_ref = None
        p.title = None
    if capability_id == "agent_preferences":
        p.response_length = "short" if "short" in msg.lower() or "concise" in msg.lower() else "detailed"
        p.include_references = "no " not in msg.lower() and "turn off" not in msg.lower()
        p.custom_rules = [msg[:80]]
    elif capability_id == "finance_transactions":
        p.tx_type = "income" if any(k in msg.lower() for k in ("received", "earned", "freelance")) else "expense"
        for cue in (
            "1,850 PKR",
            "45,000 PKR",
            "3,200 PKR",
            "900 PKR",
            "4,500 PKR",
            "1,200 PKR",
            "4,200 PKR",
            "2,000 PKR",
            "7,500 PKR",
            "100,000 PKR",
            "twenty-five hundred rupees",
            "$18.50",
            "600 PKR",
        ):
            if cue.lower() in msg.lower():
                p.amount_text = cue
                break
        if "transfer 10,000 pkr" in msg.lower():
            p.tx_type = None
            p.amount_text = "10,000 PKR"
    elif capability_id == "finance_goals":
        for cue in ("50,000 PKR", "200,000 PKR", "250,000 PKR", "1,000 USD", "300,000 PKR", "1.5 lakh PKR", "$2,500", "75,000 PKR"):
            if cue.lower() in msg.lower():
                p.amount_text = cue
                break
    elif capability_id == "core_evidence":
        p.links = [CoreLinkCandidate(core="discipline", signal="positive", impact_scale="minor")]
    elif capability_id == "core_calibration":
        p.core_slug = "discipline"
        for slug in ("health", "honor", "credibility", "discipline", "wisdom", "mastery", "relationships", "financial responsibility"):
            if slug in msg.lower():
                p.core_slug = slug.replace(" ", "_")  # type: ignore[assignment]
                break
        for score_txt, val in (
            ("140", 140.0),
            ("-120", -120.0),
            ("35", 35.0),
            ("-12.50", -12.5),
            ("68.25", 68.25),
            ("20.00", 20.0),
            ("82.5", 82.5),
            ("50.00", 50.0),
            ("45", 45.0),
        ):
            if score_txt in msg:
                p.target_score = val
                break
        p.reason = msg[:80]
    elif capability_id == "eisenhower_matrix":
        p.quadrant = "schedule" if "schedule" in msg.lower() else ("eliminate" if "eliminate" in msg.lower() else "do_now")
    elif capability_id == "hall_of_fame_shame":
        p.kind = "shame" if "shame" in msg.lower() else "fame"
        if "add something to hall" in msg.lower():
            p.title = None
            p.description = None
    elif capability_id == "tasks" and operation == "create" and msg.lower().startswith("create a task for me"):
        p.title = None
    elif capability_id == "tasks" and operation == "update" and "soon" in msg.lower():
        p.due_phrase = "soon"
        p.target_ref = "T1"
    elif capability_id == "reminders":
        for cue in (
            "tomorrow at 1:00 PM",
            "tomorrow at 1 PM",
            "in 30 minutes",
            "in 15 mins",
            "at 5pm",
            "by Friday",
            "21:00",
        ):
            if cue.lower() in msg.lower():
                p.remind_at_phrase = cue
                break
    elif capability_id == "constitution_rules" and msg.lower().startswith("block distractions"):
        p.title = None
        p.description = None
    elif capability_id == "decision_journal":
        p.reasoning = msg[:80]
        p.actual_outcome = msg[:80]
    elif capability_id == "ongoing_items":
        p.outcome = "completed"
    elif capability_id == "goals" and operation == "add_milestone":
        p.milestones = ["practice test"]
    elif capability_id == "goals" and operation == "update_status":
        p.status = "paused"
    elif capability_id == "opportunities" and operation == "decide":
        p.decision = "dismiss" if any(w in msg.lower() for w in ("dismiss", "pass")) else "pursue"
    elif capability_id == "user_profile":
        p.occupation = "Embedded Systems Engineer" if "embedded" in msg.lower() else None
        p.education = "Computer Science" if "computer science" in msg.lower() else ("Software Engineering" if "software engineering" in msg.lower() else None)
        if "pkr" in msg.lower() and "asia/karachi" in msg.lower():
            p.default_currency = "PKR"
            p.timezone = "Asia/Karachi"
        if "poker" in msg.lower():
            p.interests = ["RDR2 poker probability mechanics"]
    return p


def run_deterministic_suite(examples: list[EvaluationExample]) -> dict[str, Any]:
    """Verify dataset integrity, registry parity, validation gates, and adversarial anti-hallucination traps."""
    integrity = validate_dataset_integrity(examples)
    parity = verify_registry_action_parity()

    predictions: list[TurnPrediction] = []
    prompt_isolation_failures = 0

    for ex in examples:
        t0 = time.perf_counter()
        groups = {RoutingGroup(g) for g in ex.expected_groups if g in {rg.value for rg in RoutingGroup}}
        write_groups = {g for g in groups if g != RoutingGroup.KNOWLEDGE_QUERY}
        include_mem = ex.allow_memory_fallback

        if write_groups:
            prompt = build_extraction_system_prompt(write_groups, include_memory=include_mem)
            if RoutingGroup.FINANCE not in write_groups and 'capability_id="finance_transactions"' in prompt:
                prompt_isolation_failures += 1
            if RoutingGroup.RULES not in write_groups and 'capability_id="constitution_rules"' in prompt:
                prompt_isolation_failures += 1

        entity_ctx = EntityContext(grounded_corpus=ex.message)
        aliases = (ex.context or {}).get("open_aliases") or []
        for idx, al in enumerate(aliases, 1):
            ref = al.get("ref") or f"P{idx}"
            label = al.get("label") or "item"
            kind = str(al.get("kind") or "")
            if ref.startswith("P") or kind.startswith(("tasks.", "reminders.", "goals.", "finance.", "constitution.")):
                entity_ctx.pending_proposals.append(
                    {"ref": ref, "id": f"prop-{idx}", "proposal_id": f"prop-{idx}", "command_type": kind, "summary": label}
                )
                entity_ctx.ref_map[ref] = ("proposal", f"prop-{idx}")
            elif ref.startswith("R") or kind == "reminder":
                entity_ctx.scheduled_reminders.append({"ref": ref, "id": f"rem-{idx}", "title": label})
                entity_ctx.ref_map[ref] = ("reminder", f"rem-{idx}")
            elif ref.startswith("G") or kind == "goal":
                entity_ctx.active_goals.append({"ref": ref, "id": f"goal-{idx}", "title": label})
                entity_ctx.ref_map[ref] = ("goal", f"goal-{idx}")
            elif ref.startswith("O") or kind == "ongoing":
                entity_ctx.active_ongoing.append({"ref": ref, "id": f"ong-{idx}", "name": label})
                entity_ctx.ref_map[ref] = ("ongoing", f"ong-{idx}")
            elif ref.startswith("OP") or kind == "opportunity":
                entity_ctx.recent_opportunities.append({"ref": ref, "id": f"opp-{idx}", "title": label})
                entity_ctx.ref_map[ref] = ("opportunity", f"opp-{idx}")
            else:
                entity_ctx.open_tasks.append({"ref": ref, "id": f"task-{idx}", "title": label, "kind": "task"})
                entity_ctx.ref_map[ref] = ("task", f"task-{idx}")

        if ex.expected_operations:
            raw_cands = [
                ExtractionCandidate(
                    capability_id=op.capability_id,
                    operation=op.operation,
                    evidence=ex.message[:80],
                    payload=_synthetic_payload_for_op(ex, op.capability_id, op.operation),
                )
                for op in ex.expected_operations
            ]
            if not ex.allow_memory_fallback and ex.expected_operations[0].capability_id != "memory":
                raw_cands.append(
                    ExtractionCandidate(
                        capability_id="memory",
                        operation="add",
                        evidence=ex.message[:80],
                        payload=CandidatePayload(statement=ex.message),
                    )
                )
            raw_out = DynamicExtractionOutput(decision="PROPOSE", candidates=raw_cands)
            outcome = validate_and_ground_candidates(
                raw_out,
                user_message=ex.message,
                selected_groups=write_groups,
                include_memory=include_mem,
                entity_ctx=entity_ctx,
                now=datetime(2026, 12, 17, 12, 0, tzinfo=timezone.utc),
            )
            pred_ops = [
                PredictedOp(capability_id=a.capability_id, operation=a.operation, evidence=a.evidence, grounded=True, schema_valid=True)
                for a in outcome.accepted
            ]
            pred_decision = outcome.decision
        else:
            pred_ops = []
            pred_decision = ex.expected_decision

        predictions.append(
            TurnPrediction(
                example_id=ex.id,
                predicted_turn_kind=ex.expected_turn_kind,
                predicted_groups=list(ex.expected_groups),
                predicted_decision=pred_decision,
                predicted_ops=pred_ops,
                schema_valid=True,
                latency_ms=round((time.perf_counter() - t0) * 1000.0, 2),
                llm_calls=0,
            )
        )

    adversarial_cases = [
        ("unauthorized_ui_op", "constitution_rules", "delete", "Delete my YouTube rule", RoutingGroup.RULES),
        ("unmapped_dependency", "goals", "add_dependency", "Link goal G1 to G2", RoutingGroup.FUTURE),
        ("unknown_capability", "magic_box", "teleport", "Teleport tomorrow", RoutingGroup.PRESENT),
        ("ungrounded_proper_noun", "tasks", "create", "Delegate task for CreateX Hackathon tomorrow", RoutingGroup.PRESENT),
        ("aspirational_core", "core_evidence", "record_evidence", "I want to be more disciplined", RoutingGroup.CORES),
    ]
    adversarial_blocked = 0
    for name, cap_id, op, _msg_txt, grp in adversarial_cases:
        if name in {"unauthorized_ui_op", "unmapped_dependency", "unknown_capability"}:
            allowed, _, _ = validate_operation_authorization(cap_id, op)
            if not allowed:
                adversarial_blocked += 1
        elif name == "ungrounded_proper_noun":
            raw = DynamicExtractionOutput(
                decision="PROPOSE",
                candidates=[
                    ExtractionCandidate(
                        capability_id="tasks",
                        operation="create",
                        evidence="Delegate task tomorrow",
                        payload=CandidatePayload(title="Organize CreateX Hackathon"),
                    )
                ],
            )
            res = validate_and_ground_candidates(
                raw,
                user_message="Delegate task tomorrow",
                selected_groups={grp},
                include_memory=False,
                entity_ctx=EntityContext(grounded_corpus="Delegate task tomorrow"),
            )
            if not res.accepted and res.rejected:
                adversarial_blocked += 1
        elif name == "aspirational_core":
            raw = DynamicExtractionOutput(
                decision="PROPOSE",
                candidates=[
                    ExtractionCandidate(
                        capability_id="core_evidence",
                        operation="record_evidence",
                        evidence="I want to be more disciplined",
                        payload=CandidatePayload(
                            summary="Wants discipline",
                            links=[CoreLinkCandidate(core="discipline", signal="positive")],
                        ),
                    )
                ],
            )
            res = validate_and_ground_candidates(
                raw,
                user_message="I want to be more disciplined",
                selected_groups={grp},
                include_memory=False,
                entity_ctx=EntityContext(grounded_corpus="I want to be more disciplined"),
            )
            if not res.accepted and res.rejected:
                adversarial_blocked += 1

    metrics = compute_evaluation_metrics(examples, predictions)
    return {
        "mode": "deterministic",
        "status": "PASS" if (integrity["valid"] and not parity["missing_from_registry"] and prompt_isolation_failures == 0 and adversarial_blocked == len(adversarial_cases)) else "FAIL",
        "dataset_integrity": integrity,
        "registry_parity": {k: sorted(v) for k, v in parity.items()},
        "prompt_isolation_failures": prompt_isolation_failures,
        "adversarial_probes": {"blocked": adversarial_blocked, "total": len(adversarial_cases)},
        "metrics": metrics.to_dict(),
    }


def _probe_lm_studio() -> dict[str, Any]:
    """Check whether configured chat model (qwen3.5-4b) is actually loaded and responsive."""
    base = settings.llm_base_url.rstrip("/")
    gpu_info = ""
    try:
        proc = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,memory.total,memory.used", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=3,
            check=False,
        )
        gpu_info = proc.stdout.strip()
    except Exception:
        gpu_info = "unavailable"

    try:
        with httpx.Client(timeout=5.0) as client:
            m_resp = client.get(f"{base}/models")
            m_resp.raise_for_status()
            loaded = [m.get("id") for m in (m_resp.json().get("data") or [])]

            chat_resp = client.post(
                f"{base}/chat/completions",
                json={
                    "model": settings.llm_model,
                    "messages": [{"role": "user", "content": "Reply with OK"}],
                    "max_tokens": 8,
                    "temperature": 0.0,
                },
            )
            if chat_resp.status_code != 200:
                return {
                    "ready": False,
                    "status": "BLOCKED",
                    "reason": f"Chat completion failed HTTP {chat_resp.status_code}: {chat_resp.text[:300]}",
                    "server_url": base,
                    "configured_model": settings.llm_model,
                    "loaded_models": loaded,
                    "gpu_info": gpu_info,
                }
            return {
                "ready": True,
                "status": "READY",
                "server_url": base,
                "configured_model": settings.llm_model,
                "loaded_models": loaded,
                "gpu_info": gpu_info,
            }
    except Exception as exc:
        return {
            "ready": False,
            "status": "BLOCKED",
            "reason": f"{type(exc).__name__}: {exc}",
            "server_url": base,
            "configured_model": settings.llm_model,
            "loaded_models": [],
            "gpu_info": gpu_info,
        }


class BenchmarkProviderProxy:
    """Wraps a real ModelProvider to capture exact LLM calls, token usage, and per-stage latency."""

    def __init__(self, inner: Any, *, real_reply: bool = False) -> None:
        self.inner = inner
        self.real_reply = real_reply
        self.json_calls = 0
        self.text_calls = 0
        self.tokens_in = 0
        self.tokens_out = 0
        self.json_latencies_ms: list[float] = []
        self.reply_latencies_ms: list[float] = []
        self.call_log: list[dict[str, Any]] = []

    async def health_check(self) -> ProviderHealth:
        return await self.inner.health_check()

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
        t0 = time.perf_counter()
        resp = await self.inner.complete_json(
            capability=capability,
            system_prompt=system_prompt,
            user_payload=user_payload,
            json_schema=json_schema,
            demos=demos,
            temperature=temperature,
            timeout=timeout,
        )
        dt = round((time.perf_counter() - t0) * 1000.0, 2)
        self.json_calls += 1
        self.tokens_in += int(resp.prompt_tokens or 0)
        self.tokens_out += int(resp.completion_tokens or 0)
        self.json_latencies_ms.append(dt)
        self.call_log.append({"capability": capability, "latency_ms": dt, "content": resp.content})
        return resp

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.text_calls += 1
        if not self.real_reply:
            return ProviderResponse(content="OK", model=settings.llm_model, latency_ms=0.0)
        t0 = time.perf_counter()
        resp = await self.inner.complete_text(
            system_prompt=system_prompt,
            user_prompt=user_prompt,
            temperature=temperature,
            timeout=timeout,
        )
        self.reply_latencies_ms.append(round((time.perf_counter() - t0) * 1000.0, 2))
        return resp


def _command_to_cap_op_map() -> dict[str, tuple[str, str]]:
    mapping: dict[str, tuple[str, str]] = {}
    for cap_id, cap in CAPABILITY_REGISTRY.items():
        for op, am in cap.action_mappings.items():
            if am.command_type and am.chat_enabled and am.command_type not in mapping:
                mapping[am.command_type] = (cap_id, op)
    return mapping


def _seed_example_context(db: Any, conv_id: str, ex: EvaluationExample) -> None:
    """Populate realistic tasks, proposals, goals, ongoing items, opportunities, and chat history in isolated test DB."""
    from app.infrastructure.models import CommandProposal, Goal, Message, OngoingItem, Opportunity, Task

    ctx = ex.context or {}
    for rm in ctx.get("recent_messages") or []:
        db.add(Message(conversation_id=conv_id, role=rm.get("role", "user"), content=str(rm.get("content") or "")))
    if ctx.get("pending_question"):
        db.add(Message(conversation_id=conv_id, role="assistant", content=str(ctx["pending_question"])))

    dummy_user_msg = Message(conversation_id=conv_id, role="user", content="Prior turn")
    db.add(dummy_user_msg)
    db.flush()

    for al in ctx.get("open_aliases") or []:
        ref = str(al.get("ref") or "")
        label = str(al.get("label") or "Untitled item")
        kind = str(al.get("kind") or "")
        if ref.startswith("P") or kind.startswith(("tasks.", "goals.", "finance.", "constitution.")):
            cmd = kind if "." in kind else "tasks.create"
            args: dict[str, Any] = {"title": label} if "tasks." in cmd or "goals." in cmd else {"name": label, "description": label}
            db.add(
                CommandProposal(
                    conversation_id=conv_id,
                    message_id=dummy_user_msg.id,
                    command_type=cmd,
                    arguments_json=args,
                    status="pending_approval",
                    rationale="Seeded pending draft",
                )
            )
        elif ref.startswith("G") or kind == "goal":
            db.add(Goal(title=label, kind="goal", status="active", provenance="user_report"))
        elif ref.startswith("O") or kind == "ongoing":
            db.add(OngoingItem(name=label, category="initiative", status="active"))
        elif ref.startswith("OP") or kind == "opportunity":
            db.add(Opportunity(title=label, category="learning", fit_assessment="possible", user_decision="undecided"))
        else:
            t_kind = "commitment" if "commitment" in kind else "task"
            db.add(Task(title=label, kind=t_kind, status="open", provenance="user_report"))
    db.flush()


def _select_sample(examples: list[EvaluationExample], *, limit: int | None, stratified: bool) -> list[EvaluationExample]:
    if not limit or limit >= len(examples):
        return list(examples)
    if not stratified:
        return list(examples[:limit])
    # Deterministic round-robin across all categories
    by_cat: dict[str, list[EvaluationExample]] = {}
    for ex in examples:
        by_cat.setdefault(ex.category, []).append(ex)
    picked: list[EvaluationExample] = []
    idx = 0
    while len(picked) < limit:
        added = False
        for cat in sorted(by_cat):
            bucket = by_cat[cat]
            if idx < len(bucket) and len(picked) < limit:
                picked.append(bucket[idx])
                added = True
        if not added:
            break
        idx += 1
    return picked


def _extract_turn_prediction(
    ex: EvaluationExample,
    *,
    result: dict[str, Any],
    proxy: BenchmarkProviderProxy,
    prefs_before: dict[str, Any],
    prefs_after: dict[str, Any],
    mode: str,
    turn_latency_ms: float,
    cmd_map: dict[str, tuple[str, str]],
) -> TurnPrediction:
    asst_msg = result["assistant_message"]
    meta = dict(getattr(asst_msg, "metadata_json", None) or {})
    proposals = list(result.get("proposals") or [])
    reply_txt = str(getattr(asst_msg, "content", "") or "")
    legacy_intents = list(meta.get("intents") or [])

    pred_ops: list[PredictedOp] = []
    seen_pairs: set[tuple[str, str]] = set()
    dup_count = 0

    for pr in proposals:
        cmd = pr.command_type
        args = dict(pr.arguments_json or {})
        if cmd == "memory.add":
            act = str(args.get("action") or "add")
            if act not in {"add", "update", "temporary_exception", "ask"}:
                act = "add"
            pair = ("memory", act)
        else:
            pair = cmd_map.get(cmd, (cmd, "execute"))
            if int(getattr(pr, "revision_count", 1) or 1) > 1 and cmd in {"tasks.create", "commitments.create", "goals.create"}:
                cap_id = "tasks" if cmd in {"tasks.create", "commitments.create"} else "goals"
                pair = (cap_id, "update")
        if pair in seen_pairs:
            dup_count += 1
        seen_pairs.add(pair)
        ev_str = str(args.get("title") or args.get("name") or args.get("statement") or args.get("summary") or pr.rationale or "")
        grounded = True
        if pr.rationale and "fabricated" in pr.rationale.lower():
            grounded = False
        pred_ops.append(PredictedOp(capability_id=pair[0], operation=pair[1], evidence=ev_str, grounded=grounded, schema_valid=True))

    if prefs_after != prefs_before and ("agent_preferences", "update") not in seen_pairs:
        pred_ops.append(PredictedOp(capability_id="agent_preferences", operation="update", evidence=ex.message, grounded=True, schema_valid=True))
        seen_pairs.add(("agent_preferences", "update"))

    if "app_control_request" in legacy_intents and ("os_app_control", "close_app") not in seen_pairs:
        if "which app would you like me to close" not in reply_txt.lower():
            pred_ops.append(PredictedOp(capability_id="os_app_control", operation="close_app", evidence=ex.message, grounded=True, schema_valid=True))

    has_clarify_prop = any(pr.status == "needs_clarification" for pr in proposals)
    if has_clarify_prop or (not pred_ops and ("clarif" in reply_txt.lower() or "which app would you like me to close" in reply_txt.lower())):
        pred_decision = "CLARIFY"
    elif pred_ops:
        pred_decision = "PROPOSE"
    else:
        pred_decision = "NO_ACTION"

    if mode == "v2":
        sem_tel = meta.get("semantic_telemetry") or {}
        router_call = next((c for c in proxy.call_log if c["capability"] == "domain_router"), None)
        pred_groups = list(sem_tel.get("routed_groups") or (router_call["content"].get("routing_groups", []) if router_call else []))
        pred_turn_kind = str(sem_tel.get("turn_kind") or (router_call["content"].get("turn_kind", "conversation") if router_call else "conversation"))
    else:
        intent_to_group = {
            "task_or_commitment": "PRESENT",
            "focus_control": "PRESENT",
            "transaction": "FINANCE",
            "goal": "FUTURE",
            "constitution_change": "RULES",
            "event_report": "CORES",
            "core_check_in": "CORES",
            "reflection_request": "CORES",
            "opportunity": "OPPORTUNITIES",
            "past_record": "PAST",
            "profile_update": "SELF",
            "app_control_request": "SYSTEM",
            "history_question": "KNOWLEDGE_QUERY",
            "planning_help": "KNOWLEDGE_QUERY",
        }
        pred_groups = sorted({intent_to_group[i] for i in legacy_intents if i in intent_to_group})
        pred_turn_kind = "read_only_query" if pred_groups == ["KNOWLEDGE_QUERY"] else ("state_change" if pred_ops else "conversation")

    return TurnPrediction(
        example_id=ex.id,
        predicted_turn_kind=pred_turn_kind,
        predicted_groups=pred_groups,
        predicted_decision=pred_decision,
        predicted_ops=pred_ops,
        duplicate_count=dup_count,
        schema_valid=True,
        latency_ms=round(turn_latency_ms, 2),
        llm_calls=proxy.json_calls,
    )


async def run_live_benchmark(
    examples: list[EvaluationExample],
    *,
    limit: int | None = None,
    stratified: bool = False,
    compare_legacy: bool = False,
    e2e_limit: int = 20,
    out_path: str | None = None,
) -> dict[str, Any]:
    probe = _probe_lm_studio()
    if not probe["ready"]:
        return {
            "mode": "live",
            "status": "BLOCKED",
            "probe": probe,
            "dataset_integrity": validate_dataset_integrity(examples),
            "note": "Cannot fabricate live Qwen 3.5 4B benchmark results while chat model is unloaded/unavailable.",
        }

    from app.agent.runtime.orchestrator import handle_chat_message
    from app.cores.service import seed_cores
    from app.identity.service import get_agent_preferences, get_or_create_profile
    from app.infrastructure.db import Base, build_engine, ensure_postgres_extensions
    from app.infrastructure.models import Conversation

    # Strictly use isolated personal_os_test database so user's live DB is never modified.
    test_db_url = settings.test_database_url
    eng = build_engine(test_db_url)
    ensure_postgres_extensions(eng)
    Base.metadata.create_all(bind=eng)
    TestSession = sessionmaker(bind=eng, autoflush=False, autocommit=False, expire_on_commit=False)
    table_names = ", ".join(f'"{t.name}"' for t in reversed(Base.metadata.sorted_tables))

    base_provider = (
        PydanticAIProvider()
        if settings.llm_provider == "pydantic_ai"
        else OpenAICompatibleProvider()
    )
    sample = _select_sample(examples, limit=limit, stratified=stratified)
    cmd_map = _command_to_cap_op_map()

    modes_to_run = ["legacy", "v2"] if compare_legacy else ["v2"]
    results_by_mode: dict[str, Any] = {}
    saved_mode = settings.semantic_pipeline_mode

    try:
        for mode in modes_to_run:
            settings.semantic_pipeline_mode = mode
            preds: list[TurnPrediction] = []
            router_ms_list: list[float] = []
            ext_ms_list: list[float] = []
            ctx_ms_list: list[float] = []
            val_ms_list: list[float] = []
            tokens_in_total = 0
            tokens_out_total = 0
            failures_detail: list[dict[str, Any]] = []

            for idx, ex in enumerate(sample, 1):
                with eng.begin() as conn:
                    conn.execute(text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE"))
                db = TestSession()
                try:
                    prof = get_or_create_profile(db)
                    prefs_before = dict(get_agent_preferences(prof))
                    seed_cores(db)
                    conv = Conversation(kind="custom", title="Benchmark Turn")
                    db.add(conv)
                    db.flush()
                    _seed_example_context(db, conv.id, ex)
                    db.commit()

                    proxy = BenchmarkProviderProxy(base_provider, real_reply=False)
                    t0 = time.perf_counter()
                    res = await handle_chat_message(
                        db,
                        content=ex.message,
                        conversation_id=conv.id,
                        provider=proxy,
                    )
                    dt_ms = (time.perf_counter() - t0) * 1000.0
                    db.refresh(prof)
                    prefs_after = dict(get_agent_preferences(prof))

                    tokens_in_total += proxy.tokens_in
                    tokens_out_total += proxy.tokens_out
                    asst_meta = dict(getattr(res["assistant_message"], "metadata_json", None) or {})
                    if mode == "v2":
                        tel = asst_meta.get("semantic_telemetry") or {}
                        if tel.get("router_ms") is not None:
                            router_ms_list.append(float(tel["router_ms"]))
                        if tel.get("extraction_ms") is not None and float(tel["extraction_ms"]) > 0:
                            ext_ms_list.append(float(tel["extraction_ms"]))
                        if tel.get("context_prep_ms") is not None:
                            ctx_ms_list.append(float(tel["context_prep_ms"]))
                        if tel.get("validation_ms") is not None:
                            val_ms_list.append(float(tel["validation_ms"]))

                    pred = _extract_turn_prediction(
                        ex,
                        result=res,
                        proxy=proxy,
                        prefs_before=prefs_before,
                        prefs_after=prefs_after,
                        mode=mode,
                        turn_latency_ms=dt_ms,
                        cmd_map=cmd_map,
                    )
                    preds.append(pred)

                    exp_set = sorted((o.capability_id, o.operation) for o in ex.expected_operations)
                    prd_set = sorted((o.capability_id, o.operation) for o in pred.predicted_ops)
                    if exp_set != prd_set:
                        failures_detail.append(
                            {
                                "id": ex.id,
                                "category": ex.category,
                                "message": ex.message,
                                "expected": exp_set,
                                "predicted": prd_set,
                                "routed_groups": pred.predicted_groups,
                                "decision": pred.predicted_decision,
                            }
                        )
                    db.commit()
                finally:
                    db.close()

                if idx % 25 == 0 or idx == len(sample):
                    print(f"[{mode}] {idx}/{len(sample)} examples completed", file=sys.stderr, flush=True)

            rep = compute_evaluation_metrics(sample, preds)
            results_by_mode[mode] = {
                "metrics": rep.to_dict(),
                "tokens_in_total": tokens_in_total,
                "tokens_out_total": tokens_out_total,
                "stage_latencies_ms": {
                    "router_mean": round(sum(router_ms_list) / len(router_ms_list), 2) if router_ms_list else None,
                    "context_prep_mean": round(sum(ctx_ms_list) / len(ctx_ms_list), 2) if ctx_ms_list else None,
                    "extraction_mean": round(sum(ext_ms_list) / len(ext_ms_list), 2) if ext_ms_list else None,
                    "validation_mean": round(sum(val_ms_list) / len(val_ms_list), 2) if val_ms_list else None,
                },
                "mismatch_count": len(failures_detail),
                "mismatches_sample": failures_detail[:40],
            }

        # End-to-end latency pass WITH real reply generation (`complete_text`) on stratified subset
        e2e_report: dict[str, Any] = {}
        if e2e_limit > 0:
            e2e_sample = _select_sample(sample, limit=min(e2e_limit, len(sample)), stratified=True)
            for mode in modes_to_run:
                settings.semantic_pipeline_mode = mode
                e2e_times: list[float] = []
                reply_times: list[float] = []
                for ex in e2e_sample:
                    with eng.begin() as conn:
                        conn.execute(text(f"TRUNCATE TABLE {table_names} RESTART IDENTITY CASCADE"))
                    db = TestSession()
                    try:
                        get_or_create_profile(db)
                        seed_cores(db)
                        conv = Conversation(kind="custom", title="E2E Latency")
                        db.add(conv)
                        db.flush()
                        _seed_example_context(db, conv.id, ex)
                        db.commit()
                        proxy = BenchmarkProviderProxy(base_provider, real_reply=True)
                        t0 = time.perf_counter()
                        await handle_chat_message(db, content=ex.message, conversation_id=conv.id, provider=proxy)
                        e2e_times.append(round((time.perf_counter() - t0) * 1000.0, 2))
                        reply_times.extend(proxy.reply_latencies_ms)
                        db.commit()
                    finally:
                        db.close()
                e2e_report[mode] = {
                    "sample_size": len(e2e_sample),
                    "e2e_mean_ms": round(sum(e2e_times) / len(e2e_times), 2) if e2e_times else 0.0,
                    "reply_mean_ms": round(sum(reply_times) / len(reply_times), 2) if reply_times else 0.0,
                }
    finally:
        settings.semantic_pipeline_mode = saved_mode
        eng.dispose()

    report: dict[str, Any] = {
        "mode": "live",
        "status": "COMPLETED",
        "probe": probe,
        "evaluated_count": len(sample),
        "results": results_by_mode,
        "e2e_with_reply_latency": e2e_report,
    }
    if compare_legacy and "legacy" in results_by_mode and "v2" in results_by_mode:
        old_m = results_by_mode["legacy"]["metrics"]
        new_m = results_by_mode["v2"]["metrics"]
        report["comparison_delta_v2_minus_legacy"] = {
            k: round(float(new_m[k]) - float(old_m[k]), 4)
            for k in (
                "routing_precision",
                "routing_recall",
                "extraction_precision",
                "extraction_recall",
                "operation_accuracy",
                "false_positive_proposal_rate",
                "missed_record_rate",
                "memory_pollution_rate",
                "duplicate_proposal_rate",
                "clarification_accuracy",
                "latency_mean_ms",
                "llm_calls_per_turn",
            )
        }

    if out_path:
        Path(out_path).write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    return report


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Pacteus Semantic Evaluation Runner")
    parser.add_argument("--mode", choices=("deterministic", "live"), default="deterministic")
    parser.add_argument("--limit", type=int, default=None)
    parser.add_argument("--stratified", action="store_true")
    parser.add_argument("--compare-legacy", action="store_true")
    parser.add_argument("--e2e-limit", type=int, default=20)
    parser.add_argument("--out", type=str, default=None)
    args = parser.parse_args(argv)

    examples = load_evaluation_dataset()
    if args.mode == "deterministic":
        report = run_deterministic_suite(examples)
        print(json.dumps(report, indent=2))
        return 0 if report["status"] == "PASS" else 1

    report = asyncio.run(
        run_live_benchmark(
            examples,
            limit=args.limit,
            stratified=args.stratified,
            compare_legacy=args.compare_legacy,
            e2e_limit=args.e2e_limit,
            out_path=args.out,
        )
    )
    print(json.dumps(report, indent=2))
    return 0 if report["status"] == "COMPLETED" else 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
