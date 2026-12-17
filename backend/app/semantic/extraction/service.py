"""Stage 2 Dynamic Extraction service, deterministic grounding, and command normalization."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
import re
import time
from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers.base import ModelProvider
from app.agent.runtime.action_registry import find_missing_slots
from app.agent.runtime.validator import get_output_schema, validate_capability_output
from app.application.parsers.date_resolver import resolve_date_phrase
from app.application.parsers.money_parser import parse_money
from app.application.time_context import format_local_clock
from app.infrastructure.db import utc_now
from app.infrastructure.telemetry import record_telemetry
from app.semantic.extraction.prompt_builder import build_extraction_system_prompt
from app.semantic.extraction.schemas import CandidatePayload, DynamicExtractionOutput, ExtractionCandidate
from app.semantic.grounding.entity_resolution import EntityContext, resolve_entity_reference
from app.semantic.grounding.evidence import verify_evidence_grounding
from app.semantic.registry.definitions import get_capabilities_for_groups, get_capability
from app.semantic.registry.models import ApprovalPolicy, RoutingGroup
from app.semantic.registry.validation import validate_operation_authorization


_WORD_RE = re.compile(r"[a-z0-9]+")
_ASPIRATIONAL_ONLY_RE = re.compile(
    r"^\s*(?:i\s+(?:want|would\s+like|hope|plan|need|aim)\s+to\s+(?:be|become|improve|work\s+on|boost|fix)|"
    r"i\s+am\s+(?:an?\s+)?(?:undisciplined|lazy|unhealthy|bad\s+at))",
    re.IGNORECASE,
)


@dataclass
class ValidatedCandidate:
    capability_id: str
    operation: str
    command_type: str
    evidence: str
    grounding_mode: str
    command_args: dict[str, Any]
    missing_fields: list[str]
    needs_clarification: bool
    clarification_question: str | None
    approval_policy: str
    resolved_entity_id: str | None = None
    disposition: str = "PROPOSE"


@dataclass
class ExtractionOutcome:
    decision: str  # PROPOSE | NO_ACTION | CLARIFY
    clarification_question: str | None
    accepted: list[ValidatedCandidate] = field(default_factory=list)
    rejected: list[dict[str, str]] = field(default_factory=list)
    raw_candidate_count: int = 0
    telemetry: dict[str, Any] = field(default_factory=dict)


def _content_tokens(text: str | None) -> set[str]:
    return {w for w in _WORD_RE.findall((text or "").lower()) if len(w) >= 3}


def _resolve_date_iso(
    phrase: str | None,
    *,
    now: datetime,
    tz_name: str,
) -> str | None:
    if not phrase or not phrase.strip():
        return None
    resolved = resolve_date_phrase(phrase.strip(), now, tz_name=tz_name)
    if resolved.dt is not None and not resolved.is_ambiguous:
        return resolved.dt.isoformat()
    return None


def _build_command_args(
    *,
    capability_id: str,
    operation: str,
    command_type: str,
    payload: CandidatePayload,
    entity_ctx: EntityContext,
    now: datetime,
    tz_name: str,
    default_currency: str,
) -> tuple[dict[str, Any], str | None, bool, list[str]]:
    """
    Deterministically map typed `CandidatePayload` into the exact `command_args`
    required by `_execute_proposal_command`, resolving entities/dates/money.
    Returns (command_args, resolved_entity_id, has_resolved_alias, extra_missing_slots).
    """
    args: dict[str, Any] = {}
    resolved_id: str | None = None
    has_alias = False
    extra_missing: list[str] = []

    p = payload

    if command_type == "profile.update":
        updates: dict[str, Any] = {}
        if p.user_name:
            updates["name"] = p.user_name.strip()
        if p.age is not None:
            updates["age"] = p.age
        if p.education:
            updates["education"] = p.education.strip()
        if p.occupation:
            updates["occupation"] = p.occupation.strip()
        if p.background:
            updates["background"] = p.background.strip()
        if p.interests:
            updates["interests"] = [x.strip() for x in p.interests if x.strip()]
        if p.personal_values:
            updates["personal_values"] = [x.strip() for x in p.personal_values if x.strip()]
        if p.timezone:
            updates["timezone"] = p.timezone.strip()
        if p.default_currency:
            updates["default_currency"] = p.default_currency.strip().upper()
        args["updates"] = updates
        return args, None, False, []

    if command_type == "agent_preferences.update":
        if p.response_length:
            args["response_length"] = p.response_length
        if p.tone:
            args["tone"] = p.tone.strip()
        if p.include_references is not None:
            args["include_references"] = p.include_references
        if p.custom_rules:
            args["custom_rules"] = [r.strip() for r in p.custom_rules if r.strip()]
        elif p.description and not args:
            args["custom_rules"] = [p.description.strip()]
        return args, None, False, []

    if command_type == "personality.add":
        args = {
            "kind": p.kind or "user_confirmed",
            "content": (p.content or p.statement or p.description or p.title or "").strip(),
        }
        return args, None, False, []

    if command_type == "memory.add":
        stmt = (p.statement or p.content or p.description or p.title or "").strip()
        op_map = {
            "add": "add",
            "update": "update",
            "temporary_exception": "temporary_exception",
            "ask": "ask",
        }
        args = {
            "category": p.category or "identity_fact",
            "statement": stmt,
            "basis": p.memory_basis or "user_stated",
            "action": op_map.get(operation, "add"),
        }
        if p.target_ref:
            rid, rkind = resolve_entity_reference(
                entity_ctx, target_ref=p.target_ref, name_or_title=stmt, entity_kind="memory"
            )
            if rid:
                args["target_id"] = rid
                resolved_id = rid
                has_alias = rkind.startswith("alias")
        return args, resolved_id, has_alias, []

    if command_type == "constitution.propose_rule":
        args = {
            "title": (p.title or "").strip(),
            "description": (p.description or p.title or "").strip(),
            "rule_type": p.rule_type or "value_principle",
            "applications": [a.strip() for a in p.applications if a.strip()],
            "content_patterns": [c.strip() for c in p.content_patterns if c.strip()],
            "trigger_mode": p.trigger_mode or "always",
            "grace_minutes": p.grace_minutes or 0,
            "severity": p.severity or "medium",
            "allow_close": bool(p.allow_close) if p.allow_close is not None else False,
            "exceptions": [e.strip() for e in p.exceptions if e.strip()],
        }
        return args, None, False, []

    if command_type == "cores.record_evidence":
        args = {
            "summary": (p.summary or p.description or "").strip(),
            "links": [
                {"core": lk.core, "signal": lk.signal, "impact_scale": lk.impact_scale}
                for lk in p.links
            ],
            "needs_more_info": False,
        }
        return args, None, False, []

    if command_type == "cores.calibrate":
        args = {
            "core_slug": p.core_slug or "",
            "target_score": p.target_score,
            "reason": (p.reason or p.summary or "Calibrated via chat").strip(),
        }
        return args, None, False, []

    if command_type == "relationships.upsert_person":
        args = {
            "name": (p.name or "").strip(),
            "role_or_relation": p.role_or_relation or p.role,
            "organization_name": p.organization_name,
            "notes": p.description or p.summary,
        }
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=args["name"], entity_kind="person"
        )
        return args, rid, rkind.startswith("alias"), []

    if command_type == "relationships.upsert_organization":
        args = {
            "name": (p.name or "").strip(),
            "org_type": p.org_type or "organization",
            "role": p.role,
        }
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=args["name"], entity_kind="organization"
        )
        return args, rid, rkind.startswith("alias"), []

    if command_type == "finance.record_transaction":
        cur = (p.currency or default_currency or "PKR").strip().upper()
        parsed_money = parse_money(p.amount_text, default_currency=cur) if p.amount_text else None
        amt_minor = parsed_money.amount_minor if parsed_money is not None else 0
        if parsed_money and parsed_money.currency:
            cur = parsed_money.currency
        args = {
            "tx_type": p.tx_type or "unclear",
            "amount_minor": amt_minor,
            "amount_text": p.amount_text or "",
            "currency": cur,
            "category": p.category or "general",
            "description": (p.description or p.title or "").strip(),
        }
        if amt_minor <= 0:
            extra_missing.append("amount_minor")
        return args, None, False, extra_missing

    if command_type == "finance.create_goal":
        cur = (p.currency or default_currency or "PKR").strip().upper()
        parsed_money = parse_money(p.amount_text, default_currency=cur) if p.amount_text else None
        amt_minor = parsed_money.amount_minor if parsed_money is not None else 0
        if parsed_money and parsed_money.currency:
            cur = parsed_money.currency
        target_iso = _resolve_date_iso(p.target_phrase or p.due_phrase, now=now, tz_name=tz_name)
        args = {
            "title": (p.title or "").strip(),
            "target_amount_minor": amt_minor,
            "amount_text": p.amount_text or "",
            "currency": cur,
            "target_date": target_iso,
        }
        if amt_minor <= 0:
            extra_missing.append("target_amount_minor")
        return args, None, False, extra_missing

    if command_type in {"tasks.create", "commitments.create"}:
        due_iso = _resolve_date_iso(p.due_phrase, now=now, tz_name=tz_name)
        args = {
            "title": (p.title or "").strip(),
            "kind": "commitment" if command_type == "commitments.create" else "task",
            "description": p.description,
            "due_at": due_iso,
            "due_phrase": p.due_phrase,
            "counterparty": p.counterparty,
            "organization_name": p.organization_name,
            "is_important": bool(p.is_important) if p.is_important is not None else False,
            "is_urgent_override": p.is_urgent_override,
            "subtasks": [s.strip() for s in p.subtasks if s.strip()] if p.subtasks else None,
        }
        if p.quadrant:
            quad_map = {
                "do_now": (True, True),
                "schedule": (True, False),
                "delegate": (False, True),
                "eliminate": (False, False),
            }
            imp, urg = quad_map[p.quadrant]
            args["is_important"] = imp
            args["is_urgent_override"] = urg
        return args, None, False, []

    if command_type == "reminders.create":
        phrase = (p.remind_at_phrase or p.due_phrase or "").strip() or None
        remind_iso = _resolve_date_iso(phrase, now=now, tz_name=tz_name)
        msg_note = (p.description or p.content or p.summary or "").strip() or None
        args = {
            "title": (p.title or "").strip(),
            "message": msg_note,
            "remind_at": remind_iso,
            "remind_at_phrase": phrase,
            "urgency": p.severity or "medium",
        }
        if not remind_iso:
            extra_missing.append("remind_at")
        return args, None, False, extra_missing

    if command_type in {"reminders.update", "reminders.cancel"}:
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=p.title, entity_kind="reminder"
        )
        has_alias = rkind.startswith("alias")
        is_proposal = rkind.endswith("->proposal") or rkind == "pending_proposal_match"
        args = {}
        if is_proposal and rid:
            args["proposal_id"] = rid
            args["reminder_id"] = rid
        elif rid:
            args["reminder_id"] = rid
        if p.title:
            args["title"] = p.title.strip()
        msg_note = (p.description or p.content or p.summary or "").strip()
        if msg_note:
            args["message"] = msg_note
        if p.severity:
            args["urgency"] = p.severity
        phrase = (p.remind_at_phrase or p.due_phrase or "").strip()
        if phrase:
            args["remind_at_phrase"] = phrase
            remind_iso = _resolve_date_iso(phrase, now=now, tz_name=tz_name)
            if remind_iso:
                args["remind_at"] = remind_iso
            else:
                extra_missing.append("remind_at")
        return args, rid, has_alias, extra_missing

    if command_type in {"tasks.update", "tasks.cancel", "tasks.complete", "tasks.move_quadrant"}:
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=p.title, entity_kind="task"
        )
        has_alias = rkind.startswith("alias")
        is_proposal = rkind.endswith("->proposal") or rkind == "pending_proposal_match"
        args = {}
        if is_proposal and rid:
            args["proposal_id"] = rid
            args["task_id"] = rid
        elif rid:
            args["task_id"] = rid
        if p.title:
            args["title"] = p.title.strip()
        if p.description:
            args["description"] = p.description.strip()
        if p.counterparty:
            args["counterparty"] = p.counterparty.strip()
        if p.organization_name:
            args["organization_name"] = p.organization_name.strip()
        if p.subtasks:
            args["subtasks"] = [s.strip() for s in p.subtasks if s.strip()]
        if p.due_phrase:
            args["due_phrase"] = p.due_phrase
            due_iso = _resolve_date_iso(p.due_phrase, now=now, tz_name=tz_name)
            if due_iso:
                args["due_at"] = due_iso
            else:
                extra_missing.append("due_at")
        if p.quadrant:
            args["quadrant"] = p.quadrant
        if p.is_important is not None:
            args["is_important"] = p.is_important
        if p.is_urgent_override is not None:
            args["is_urgent_override"] = p.is_urgent_override
        if command_type == "tasks.complete" and "title" not in args and rid:
            for t in entity_ctx.open_tasks:
                if t["id"] == rid:
                    args["title"] = t["title"]
                    break
        return args, rid, has_alias, extra_missing

    if command_type == "commitments.renegotiate":
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=p.title, entity_kind="task"
        )
        args = {"title": (p.title or "").strip()}
        if rid:
            args["task_id"] = rid
        if p.counterparty:
            args["counterparty"] = p.counterparty.strip()
        due_iso = _resolve_date_iso(p.due_phrase, now=now, tz_name=tz_name)
        if due_iso:
            args["due_at"] = due_iso
        return args, rid, rkind.startswith("alias"), []

    if command_type == "focus.start":
        return {"label": (p.label or p.title or "").strip()}, None, False, []

    if command_type == "focus.end":
        return {}, None, False, []

    if command_type == "ongoing.upsert":
        args = {
            "name": (p.name or p.title or "").strip(),
            "category": p.category or "initiative",
            "description": p.description,
            "associated_people": [x.strip() for x in p.associated_people if x.strip()],
            "associated_orgs": [x.strip() for x in p.associated_orgs if x.strip()],
        }
        return args, None, False, []

    if command_type == "ongoing.conclude":
        name = (p.name or p.title or "").strip()
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=name, entity_kind="ongoing"
        )
        args = {
            "name": name,
            "outcome": p.outcome or "concluded",
            "notes": p.description or p.summary,
            "record_to_hall": bool(p.record_to_hall) if p.record_to_hall is not None else False,
        }
        if rid:
            args["item_id"] = rid
        return args, rid, rkind.startswith("alias"), []

    if command_type == "opportunities.create":
        args = {
            "title": (p.title or p.name or "").strip(),
            "description": p.description,
            "category": p.category or "learning",
            "fit_assessment": p.fit_assessment or "possible",
            "blockers": [b.strip() for b in p.blockers if b.strip()],
        }
        return args, None, False, []

    if command_type == "opportunities.decide":
        title = (p.title or p.name or "").strip()
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=title, entity_kind="opportunity"
        )
        args = {"title": title, "decision": p.decision or "pursue"}
        if rid:
            args["opportunity_id"] = rid
        return args, rid, rkind.startswith("alias"), []

    if command_type == "history.add_moral_event":
        args = {
            "title": (p.title or "").strip(),
            "description": (p.description or p.summary or p.title or "").strip(),
            "polarity": p.polarity or "unclear",
            "impact_scale": p.impact_scale or "minor",
            "reflection": p.reflection,
        }
        return args, None, False, []

    if command_type == "history.add_decision":
        args = {
            "title": (p.title or "").strip(),
            "context": (p.context or p.description or p.title or "").strip(),
            "alternatives": [a.strip() for a in p.alternatives if a.strip()],
            "reasoning": (p.reasoning or p.description or "").strip(),
            "expected_outcome": p.expected_outcome,
        }
        return args, None, False, []

    if command_type == "history.record_decision_outcome":
        title = (p.title or "").strip()
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=title, entity_kind="decision"
        )
        args = {
            "title": title,
            "actual_outcome": (p.actual_outcome or p.description or "").strip(),
            "lessons_learned": p.lessons_learned or p.lesson,
        }
        if rid:
            args["decision_id"] = rid
        return args, rid, rkind.startswith("alias"), []

    if command_type == "history.add_hall_record":
        args = {
            "kind": p.kind if p.kind in ("fame", "shame") else "fame",
            "title": (p.title or "").strip(),
            "description": (p.description or p.summary or p.title or "").strip(),
            "lesson": p.lesson,
        }
        return args, None, False, []

    if command_type == "goals.create":
        target_iso = _resolve_date_iso(p.target_phrase or p.due_phrase, now=now, tz_name=tz_name)
        args = {
            "title": (p.title or "").strip(),
            "description": p.description,
            "kind": p.kind if p.kind in ("goal", "aspiration", "learning_track") else "goal",
            "target_date": target_iso,
            "target_phrase": p.target_phrase or p.due_phrase,
            "milestones": [m.strip() for m in p.milestones if m.strip()],
        }
        return args, None, False, []

    if command_type in {"goals.update", "goals.add_milestone", "goals.update_milestone", "goals.update_status"}:
        rid, rkind = resolve_entity_reference(
            entity_ctx, target_ref=p.target_ref, name_or_title=p.title, entity_kind="goal"
        )
        has_alias = rkind.startswith("alias")
        args = {}
        if rid:
            args["goal_id"] = rid
        if command_type == "goals.update":
            updates: dict[str, Any] = {}
            if p.title:
                updates["title"] = p.title.strip()
            if p.description:
                updates["description"] = p.description.strip()
            if p.target_phrase or p.due_phrase:
                updates["target_phrase"] = p.target_phrase or p.due_phrase
                iso = _resolve_date_iso(p.target_phrase or p.due_phrase, now=now, tz_name=tz_name)
                if iso:
                    updates["target_date"] = iso
            args["updates"] = updates
        elif command_type in {"goals.add_milestone", "goals.update_milestone"}:
            args["title"] = (p.milestones[0] if p.milestones else p.title or "").strip()
            due_iso = _resolve_date_iso(p.due_phrase, now=now, tz_name=tz_name)
            if due_iso:
                args["due_at"] = due_iso
            if command_type == "goals.update_milestone":
                args["progress"] = "complete" if (p.status or "").lower() in ("complete", "completed", "done") else "probable"
        elif command_type == "goals.update_status":
            args["status"] = p.status or "active"
        return args, rid, has_alias, []

    if command_type == "os.close_app":
        return {"target": (p.target or p.name or p.title or "").strip(), "confirm_unsaved_work": True}, None, False, []

    return {}, None, False, []


def validate_and_ground_candidates(
    raw_output: DynamicExtractionOutput,
    *,
    user_message: str,
    selected_groups: set[RoutingGroup],
    include_memory: bool,
    entity_ctx: EntityContext,
    now: datetime | None = None,
    tz_name: str = "Asia/Karachi",
    default_currency: str = "PKR",
) -> ExtractionOutcome:
    """
    Independently validate every LLM extraction candidate against:
    1. Allowed capabilities for routed groups
    2. CAPABILITY_REGISTRY operation authorization
    3. Evidence grounding & anti-fabrication checks
    4. Semantic boundary & Memory eligibility policies
    5. Exact slot completeness
    """
    ref_now = now or datetime.now(timezone.utc)
    allowed_caps = {
        c.capability_id
        for c in get_capabilities_for_groups(selected_groups, include_memory=include_memory, write_only=True)
    }

    accepted: list[ValidatedCandidate] = []
    rejected: list[dict[str, str]] = []

    def _normalize_cap_id(raw_id: str, op: str) -> str:
        cid = re.sub(r"\s*\[[A-Za-z_]+\]$", "", (raw_id or "").strip())
        if "." in cid and cid.endswith(f".{op}"):
            cid = cid[: -(len(op) + 1)]
        return cid

    def _process_one(cand: ExtractionCandidate) -> None:
        # 1. Registry + routing scope authorization
        cap_id = _normalize_cap_id(cand.capability_id, cand.operation)
        if cap_id not in allowed_caps:
            rejected.append({
                "capability_id": cand.capability_id,
                "operation": cand.operation,
                "reason": "capability_outside_routed_groups",
            })
            return

        allowed, cmd_type, reject_reason = validate_operation_authorization(cap_id, cand.operation)
        if not allowed or not cmd_type:
            rejected.append({
                "capability_id": cap_id,
                "operation": cand.operation,
                "reason": reject_reason or "unauthorized_operation",
            })
            return

        # 2. Semantic boundary guards
        ev_low = cand.evidence.lower()
        if cmd_type == "cores.record_evidence":
            if _ASPIRATIONAL_ONLY_RE.match(cand.evidence.strip()) or not cand.payload.links:
                rejected.append({
                    "capability_id": cap_id,
                    "operation": cand.operation,
                    "reason": "aspirational_or_ungrounded_core_claim",
                })
                return

        if cmd_type == "constitution.propose_rule":
            assistant_only_cues = ("recommend", "suggest", "reply", "respond", "your responses", "tell me about")
            if any(k in ev_low for k in assistant_only_cues) and not cand.payload.applications and not cand.payload.allow_close:
                rejected.append({
                    "capability_id": cap_id,
                    "operation": cand.operation,
                    "reason": "assistant_instruction_not_constitution",
                })
                return

        # 3. Build deterministic command args + entity resolution
        cmd_args, resolved_id, has_alias, extra_missing = _build_command_args(
            capability_id=cap_id,
            operation=cand.operation,
            command_type=cmd_type,
            payload=cand.payload,
            entity_ctx=entity_ctx,
            now=ref_now,
            tz_name=tz_name,
            default_currency=default_currency,
        )

        # 4. Evidence grounding & anti-fabrication
        grounding_payload = cand.payload.model_dump(exclude_none=True)
        grounding_res = verify_evidence_grounding(
            cand.evidence,
            user_message=user_message,
            allowed_context=entity_ctx.grounded_corpus,
            payload=grounding_payload,
            has_resolved_alias=has_alias,
        )
        if not grounding_res.grounded:
            rejected.append({
                "capability_id": cap_id,
                "operation": cand.operation,
                "reason": grounding_res.reason,
            })
            return

        # 5. Missing slot check (reusing canonical ACTION_REGISTRY slot check for proposal commands)
        missing = list(extra_missing)
        if cmd_type != "agent_preferences.update":
            for slot in find_missing_slots(cmd_type, cmd_args):
                if slot not in missing:
                    missing.append(slot)
        for mf in cand.payload.missing_fields:
            if mf and mf not in missing:
                missing.append(mf)

        # Validate target_score explicit bounds
        if cmd_type == "cores.calibrate" and "target_score" not in missing:
            ts = cmd_args.get("target_score")
            if not isinstance(ts, (int, float)) or ts < -100.0 or ts > 100.0:
                missing.append("target_score")

        cap_def = get_capability(cap_id)
        approval_pol = (
            cap_def.approval_policy.value
            if cap_def is not None
            else ApprovalPolicy.REQUIRED.value
        )
        needs_clarify = bool(missing) or cand.disposition == "CLARIFY"
        clarify_q = cand.clarification_question
        if needs_clarify and not clarify_q and missing:
            clarify_q = f"Could you clarify the missing details ({', '.join(missing)})?"

        accepted.append(
            ValidatedCandidate(
                capability_id=cap_id,
                operation=cand.operation,
                command_type=cmd_type,
                evidence=cand.evidence.strip(),
                grounding_mode=grounding_res.mode,
                command_args=cmd_args,
                missing_fields=missing,
                needs_clarification=needs_clarify,
                clarification_question=clarify_q,
                approval_policy=approval_pol,
                resolved_entity_id=resolved_id,
                disposition="CLARIFY" if needs_clarify else "PROPOSE",
            )
        )

    # Process non-memory candidates FIRST so memory eligibility can deduplicate against structured entities
    non_memory = [c for c in raw_output.candidates if c.capability_id != "memory"]
    memory_cands = [c for c in raw_output.candidates if c.capability_id == "memory"]

    for c in non_memory:
        _process_one(c)

    # Prefer higher-specificity commitment or reminder over duplicate task on overlapping content
    preferred_tokens = [
        (
            "commitment_preferred_over_duplicate_task"
            if a.command_type == "commitments.create"
            else "reminder_preferred_over_duplicate_task",
            _content_tokens(" ".join(str(a.command_args.get(k) or "") for k in ("title", "description", "message", "counterparty"))),
        )
        for a in accepted
        if a.command_type in {"commitments.create", "reminders.create"}
    ]
    if preferred_tokens:
        filtered_acc: list[ValidatedCandidate] = []
        for a in accepted:
            if a.command_type == "tasks.create":
                t_toks = _content_tokens(" ".join(str(a.command_args.get(k) or "") for k in ("title", "description")))
                matched_reason = next(
                    (
                        reason
                        for reason, pt in preferred_tokens
                        if t_toks and (len(t_toks & pt) / max(1, len(t_toks)) >= 0.45 or t_toks.issubset(pt))
                    ),
                    None,
                )
                if matched_reason:
                    rejected.append({
                        "capability_id": a.capability_id,
                        "operation": a.operation,
                        "reason": matched_reason,
                    })
                    continue
            filtered_acc.append(a)
        accepted = filtered_acc

    structured_tokens: list[set[str]] = []
    for a in accepted:
        blob = " ".join(
            str(a.command_args.get(k) or "")
            for k in ("title", "name", "description", "content", "statement", "summary")
        )
        if a.command_type == "profile.update":
            blob += " " + " ".join(str(v) for v in (a.command_args.get("updates") or {}).values())
        toks = _content_tokens(blob)
        if toks:
            structured_tokens.append(toks)

    for mc in memory_cands:
        stmt_toks = _content_tokens(mc.payload.statement or mc.payload.content or mc.evidence)
        overlaps_structured = any(
            stmt_toks and (len(stmt_toks & st) / max(1, len(stmt_toks)) >= 0.45 or st.issubset(stmt_toks))
            for st in structured_tokens
        )
        if overlaps_structured:
            rejected.append({
                "capability_id": "memory",
                "operation": mc.operation,
                "reason": "structured_entity_preferred_over_memory",
            })
            continue
        _process_one(mc)

    decision = raw_output.decision
    if not accepted:
        decision = "CLARIFY" if raw_output.decision == "CLARIFY" and raw_output.clarification_question else "NO_ACTION"
    elif any(a.needs_clarification for a in accepted) and not any(not a.needs_clarification for a in accepted):
        decision = "CLARIFY"
    else:
        decision = "PROPOSE"

    return ExtractionOutcome(
        decision=decision,
        clarification_question=raw_output.clarification_question
        or next((a.clarification_question for a in accepted if a.clarification_question), None),
        accepted=accepted,
        rejected=rejected,
        raw_candidate_count=len(raw_output.candidates),
    )


async def run_specialized_extraction(
    db: Session,
    provider: ModelProvider,
    *,
    message: str,
    selected_groups: set[RoutingGroup],
    include_memory: bool,
    entity_ctx: EntityContext,
    recent_messages: list[dict[str, str]] | None = None,
    pending_assistant_question: str | None = None,
    now: datetime | None = None,
    tz_name: str = "Asia/Karachi",
    default_currency: str = "PKR",
    reasoning_sink: list[str] | None = None,
) -> ExtractionOutcome:
    """Invoke Stage 2 Dynamic Extraction once using only capabilities for `selected_groups`."""
    t0 = time.perf_counter()
    system_prompt = build_extraction_system_prompt(selected_groups, include_memory=include_memory)
    schema = get_output_schema("dynamic_extraction")
    payload = {
        "input": {"message": message},
        "context": {
            "current_local_time": format_local_clock(now or utc_now(), tz_name),
            "pending_assistant_question": pending_assistant_question,
            "recent_messages": (recent_messages or [])[-4:],
            "routed_groups": sorted(g.value for g in selected_groups),
            "entities": entity_ctx.to_prompt_dict(),
        },
    }
    resp = await provider.complete_json(
        capability="dynamic_extraction",
        system_prompt=system_prompt,
        user_payload=payload,
        json_schema=schema,
        demos=[],
        temperature=0.0,
    )
    if reasoning_sink is not None and getattr(resp, "reasoning_text", None):
        reasoning_sink.append(str(resp.reasoning_text))

    validated = validate_capability_output("dynamic_extraction", resp.content)
    raw_out = DynamicExtractionOutput.model_validate(validated)
    llm_ms = round((time.perf_counter() - t0) * 1000.0, 2)

    t_val0 = time.perf_counter()
    outcome = validate_and_ground_candidates(
        raw_out,
        user_message=message,
        selected_groups=selected_groups,
        include_memory=include_memory,
        entity_ctx=entity_ctx,
        now=now,
        tz_name=tz_name,
        default_currency=default_currency,
    )
    val_ms = round((time.perf_counter() - t_val0) * 1000.0, 2)

    record_telemetry(
        db,
        metric_type="llm_call",
        component="dynamic_extraction",
        ok=True,
        latency_ms=llm_ms,
        tokens_in=resp.prompt_tokens,
        tokens_out=resp.completion_tokens,
        detail_code=f"{outcome.decision}:acc={len(outcome.accepted)}:rej={len(outcome.rejected)}",
    )
    outcome.telemetry = {
        "extraction_ms": llm_ms,
        "validation_ms": val_ms,
        "extraction_tokens_in": resp.prompt_tokens or 0,
        "extraction_tokens_out": resp.completion_tokens or 0,
    }
    return outcome
