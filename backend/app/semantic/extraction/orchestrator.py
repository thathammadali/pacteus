"""Two-stage semantic orchestration (Stage 1 Router -> Scoped Context -> Stage 2 Extraction)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import re
import time
from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers.base import ModelProvider
from app.infrastructure.models import CommandProposal, Reminder, Task
from app.semantic.extraction.service import ExtractionOutcome, run_specialized_extraction
from app.semantic.grounding.entity_resolution import EntityContext, build_extraction_entity_context
from app.semantic.registry.definitions import CAPABILITY_REGISTRY
from app.semantic.registry.models import RoutingGroup
from app.semantic.router.schemas import DomainRouterOutput
from app.semantic.router.service import route_message

_ONGOING_WORK_CUE_RE = re.compile(
    r"\b(?:ongoing\s+(?:work|items?|projects?|initiatives?)|final\s+year\s+project|fyp)\b",
    re.IGNORECASE,
)


def _routing_group_for_command_type(command_type: str) -> RoutingGroup | None:
    """Resolve the authoritative RoutingGroup for a backend `command_type` from CAPABILITY_REGISTRY."""
    for cap in CAPABILITY_REGISTRY.values():
        if cap.routing_group is None:
            continue
        for mapping in cap.action_mappings.values():
            if mapping.command_type == command_type:
                return cap.routing_group
    return None


@dataclass
class SemanticPipelineResult:
    router_output: DomainRouterOutput
    extraction_outcome: ExtractionOutcome | None
    entity_context: EntityContext | None
    routed_groups: list[str]
    decision: str  # PROPOSE | NO_ACTION | CLARIFY
    telemetry: dict[str, Any] = field(default_factory=dict)


def collect_open_aliases(
    db: Session,
    *,
    conv_id: str,
    user_msg_id: str | None = None,
) -> list[dict[str, Any]]:
    """Collect minimal T#/P# open references for Stage 1 disambiguation without full DB dumps."""
    aliases: list[dict[str, Any]] = []
    q_props = db.query(CommandProposal).filter(
        CommandProposal.conversation_id == conv_id,
        CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
    )
    if user_msg_id:
        q_props = q_props.filter(CommandProposal.message_id != user_msg_id)
    for idx, pr in enumerate(q_props.order_by(CommandProposal.created_at.desc()).limit(6).all(), 1):
        args = pr.arguments_json or {}
        label = args.get("title") or args.get("name") or args.get("summary") or args.get("statement") or pr.command_type
        aliases.append({"ref": f"P{idx}", "kind": pr.command_type, "label": str(label)[:100]})

    open_tasks = (
        db.query(Task)
        .filter(Task.status.in_(["open", "in_progress", "renegotiated"]))
        .order_by(Task.created_at.desc())
        .limit(6)
        .all()
    )
    for idx, t in enumerate(open_tasks, 1):
        aliases.append({"ref": f"T{idx}", "kind": f"task.{t.kind}", "label": str(t.title)[:100]})

    sched_rems = (
        db.query(Reminder)
        .filter(Reminder.status == "scheduled")
        .order_by(Reminder.remind_at.asc())
        .limit(6)
        .all()
    )
    for idx, r in enumerate(sched_rems, 1):
        aliases.append({"ref": f"R{idx}", "kind": "reminder", "label": str(r.title)[:100]})
    return aliases


async def run_semantic_pipeline(
    db: Session,
    provider: ModelProvider,
    *,
    conv_id: str,
    user_msg_id: str | None,
    user_message: str,
    recent_messages: list[dict[str, str]] | None = None,
    pending_assistant_question: str | None = None,
    tz_name: str = "Asia/Karachi",
    default_currency: str = "PKR",
    now: datetime | None = None,
    reasoning_sink: list[str] | None = None,
) -> SemanticPipelineResult:
    """
    Execute the two-stage semantic pipeline cleanly:
    1. Minimal alias collection -> Stage 1 Domain Router
    2. Short-circuit ordinary conversation / read-only turns (1 LLM call total)
    3. Load group-scoped EntityContext -> Stage 2 Dynamic Extraction (2 LLM calls total)
    """
    t_total0 = time.perf_counter()
    aliases = collect_open_aliases(db, conv_id=conv_id, user_msg_id=user_msg_id)

    router_out, router_meta = await route_message(
        db,
        provider,
        message=user_message,
        recent_messages=recent_messages,
        pending_assistant_question=pending_assistant_question,
        open_aliases=aliases,
        now=now,
        tz_name=tz_name,
        reasoning_sink=reasoning_sink,
    )

    write_groups: set[RoutingGroup] = set()
    for g in router_out.routing_groups:
        if g == RoutingGroup.KNOWLEDGE_QUERY.value:
            continue
        try:
            write_groups.add(RoutingGroup(g))
        except ValueError:
            continue

    # Inherit the routing group of open needs_clarification drafts when replying in non-query/control turns
    if router_out.turn_kind not in {"read_only_query", "control"}:
        q_clar = db.query(CommandProposal).filter(
            CommandProposal.conversation_id == conv_id,
            CommandProposal.status == "needs_clarification",
        )
        if user_msg_id:
            q_clar = q_clar.filter(CommandProposal.message_id != user_msg_id)
        for pr in q_clar.order_by(CommandProposal.created_at.desc()).limit(6).all():
            grp = _routing_group_for_command_type(pr.command_type)
            if grp is not None and grp != RoutingGroup.KNOWLEDGE_QUERY:
                write_groups.add(grp)

    if (
        router_out.turn_kind in {"state_change", "mixed"} or router_out.pending_question_answered
    ) and _ONGOING_WORK_CUE_RE.search(user_message or ""):
        write_groups.add(RoutingGroup.PRESENT)

    effective_routed_groups: list[str] = list(router_out.routing_groups)
    for grp in sorted(write_groups, key=lambda x: x.value):
        if grp.value not in effective_routed_groups:
            effective_routed_groups.append(grp.value)

    include_memory = bool(router_out.explicit_memory_request)

    # Fast return for ordinary conversation or pure read-only queries (0 Stage-2 LLM calls)
    if not write_groups and not include_memory:
        total_ms = round((time.perf_counter() - t_total0) * 1000.0, 2)
        telemetry = {
            **router_meta,
            "context_prep_ms": 0.0,
            "extraction_ms": 0.0,
            "validation_ms": 0.0,
            "total_semantic_ms": total_ms,
            "extraction_tokens_in": 0,
            "extraction_tokens_out": 0,
            "llm_calls": 1,
            "routed_groups": effective_routed_groups,
            "proposed_count": 0,
            "rejected_count": 0,
            "turn_kind": router_out.turn_kind,
        }
        return SemanticPipelineResult(
            router_output=router_out,
            extraction_outcome=None,
            entity_context=None,
            routed_groups=effective_routed_groups,
            decision="CLARIFY" if router_out.needs_clarification else "NO_ACTION",
            telemetry=telemetry,
        )

    t_ctx0 = time.perf_counter()
    entity_ctx = build_extraction_entity_context(
        db,
        conv_id=conv_id,
        user_msg_id=user_msg_id,
        groups=write_groups,
        user_message=user_message,
        include_memory=include_memory,
        now=now,
        tz_name=tz_name,
    )
    context_prep_ms = round((time.perf_counter() - t_ctx0) * 1000.0, 2)

    outcome = await run_specialized_extraction(
        db,
        provider,
        message=user_message,
        selected_groups=write_groups,
        include_memory=include_memory,
        entity_ctx=entity_ctx,
        recent_messages=recent_messages,
        pending_assistant_question=pending_assistant_question,
        now=now,
        tz_name=tz_name,
        default_currency=default_currency,
        reasoning_sink=reasoning_sink,
    )

    total_ms = round((time.perf_counter() - t_total0) * 1000.0, 2)
    telemetry = {
        **router_meta,
        "context_prep_ms": context_prep_ms,
        **outcome.telemetry,
        "total_semantic_ms": total_ms,
        "llm_calls": 2,
        "routed_groups": effective_routed_groups,
        "proposed_count": len(outcome.accepted),
        "rejected_count": len(outcome.rejected),
        "turn_kind": router_out.turn_kind,
    }
    return SemanticPipelineResult(
        router_output=router_out,
        extraction_outcome=outcome,
        entity_context=entity_ctx,
        routed_groups=effective_routed_groups,
        decision=outcome.decision,
        telemetry=telemetry,
    )
