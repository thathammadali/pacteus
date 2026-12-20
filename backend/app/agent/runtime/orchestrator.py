"""Two-step Chat -> Command Proposal Runtime Orchestrator (TRD §7.1, §7.2)."""
from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import case
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.agent.prompts.loader import load_prompt_artifact
from app.agent.prompts.retriever import select_relevant_demos
from app.agent.providers.base import ModelProvider, ProviderUnavailableError, StructuredOutputError
from app.agent.providers.factory import get_default_provider
from app.agent.providers.openai_compat import OpenAICompatibleProvider
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider
from app.agent.runtime.action_registry import (
    ACTION_REGISTRY,
    ALLOWED_COMMAND_TYPES,
    build_clarification_questions,
    deduplicate_turn_proposals,
    find_missing_slots,
)
from app.agent.runtime.turn_planner import (
    build_turn_plan,
    detect_unsubstantiated_core_claim,
)
from app.agent.runtime.validator import get_output_schema, validate_capability_output
from app.application.parsers.date_resolver import resolve_date_phrase
from app.application.parsers.money_parser import parse_money
from app.application.time_context import (
    compute_time_question_facts,
    format_local_clock,
    format_message_timestamp,
    format_relative_datetime,
    format_time_until_midnight,
)
from app.chat import service as chat_svc
from app.config import settings
from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.finance import service as finance_svc
from app.goals import service as goals_svc
from app.history import service as history_svc
from app.identity import service as identity_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import (
    CommandProposal,
    ConstitutionRule,
    ConstitutionRuleVersion,
    Conversation,
    CoreAssessmentEvidence,
    DecisionRecord,
    EvidenceRecord,
    FinancialGoal,
    FinancialTransaction,
    FocusSession,
    Goal,
    GoalDependency,
    HallRecord,
    MemoryItem,
    Message,
    Milestone,
    MoralEvent,
    OngoingItem,
    Opportunity,
    Organization,
    Person,
    PersonalityDescription,
    Relationship,
    Reminder,
    Task,
)
from app.infrastructure.sse import sse_broker
from app.infrastructure.telemetry import get_or_create_settings, record_telemetry
from app.integrations.os.app_controller import (
    TRUSTED_APP_REGISTRY,
    TrustedAppEntry,
    list_managed_apps,
    request_graceful_close,
    resolve_managed_app,
    resolve_trusted_app,
)
from app.interventions import service as intervention_svc
from app.interventions.pipeline import is_in_quiet_hours
from app.memory import knowledge_index, service as memory_svc
from app.ongoing import service as ongoing_svc
from app.permissions import service as permissions_svc
from app.planning import service as planning_svc
from app.relationships import service as rel_svc
from app.reminders import service as reminders_svc
from app.tasks import service as tasks_svc

logger = logging.getLogger(__name__)
# ALLOWED_COMMAND_TYPES is exported from action_registry (all 4-section commands).


def get_or_create_conversation(
    db: Session,
    conversation_id: str | None = None,
    *,
    kind: str | None = None,
    title: str | None = None,
) -> Conversation:
    if conversation_id:
        conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
        if conv is not None:
            return conv

    if kind is not None:
        cleaned_kind = kind.strip().lower()
        if cleaned_kind in {"daily", "daily_chat"}:
            return chat_svc.get_daily_conversation(db)
        normalized = chat_svc.normalize_create_kind(cleaned_kind)
        default_title = title.strip() if title and title.strip() else chat_svc.kind_label(normalized)
        conv = Conversation(title=default_title, kind=normalized)
        db.add(conv)
        db.flush()
        return conv

    conv = Conversation(title=title.strip() if title and title.strip() else "Pacteus Chat", kind="custom")
    db.add(conv)
    db.flush()
    return conv


def list_conversations(db: Session) -> list[Conversation]:
    non_empty_ids = db.query(Message.conversation_id).distinct()
    kind_rank = case(
        (Conversation.kind == chat_svc.DAILY_KIND, 0),
        (Conversation.kind == chat_svc.ONBOARDING_KIND, 1),
        else_=2,
    )
    return (
        db.query(Conversation)
        .filter(
            (Conversation.id.in_(non_empty_ids))
            | (Conversation.is_protected.is_(True))
            | (Conversation.kind.in_([chat_svc.DAILY_KIND, chat_svc.ONBOARDING_KIND]))
        )
        .order_by(kind_rank.asc(), Conversation.daily_date.desc().nullslast(), Conversation.updated_at.desc())
        .all()
    )


_CMD_TO_DOMAIN_BUCKET: dict[str, str] = {
    "tasks.create": "tasks",
    "tasks.update": "tasks",
    "tasks.move_quadrant": "tasks",
    "commitments.create": "tasks",
    "reminders.create": "reminders",
    "reminders.update": "reminders",
    "finance.record_transaction": "transactions",
    "finance.create_goal": "financial_goals",
    "memory.add": "memories",
    "personality.add": "personality_notes",
    "goals.create": "goals",
    "goals.update": "goals",
    "goals.update_status": "goals",
    "constitution.propose_rule": "rules",
    "cores.record_evidence": "core_evidence",
    "history.log_activity": "activities",
    "history.add_moral_event": "moral_events",
    "history.add_decision": "decisions",
    "history.record_decision_outcome": "decisions",
    "history.add_hall_record": "hall_records",
    "opportunities.create": "opportunities",
    "opportunities.decide": "opportunities",
    "focus.start": "focus_sessions",
    "ongoing.upsert": "ongoing_items",
    "ongoing.conclude": "ongoing_items",
    "relationships.upsert_person": "people",
    "relationships.upsert_organization": "organizations",
}

_BUCKET_MODELS: dict[str, Any] = {
    "memories": MemoryItem,
    "personality_notes": PersonalityDescription,
    "tasks": Task,
    "reminders": Reminder,
    "transactions": FinancialTransaction,
    "financial_goals": FinancialGoal,
    "goals": Goal,
    "rules": ConstitutionRule,
    "core_evidence": EvidenceRecord,
    "moral_events": MoralEvent,
    "decisions": DecisionRecord,
    "hall_records": HallRecord,
    "opportunities": Opportunity,
    "focus_sessions": FocusSession,
    "ongoing_items": OngoingItem,
    "people": Person,
    "organizations": Organization,
}


def _collect_linked_record_ids(db: Session, conversation_id: str) -> dict[str, set[str]]:
    buckets: dict[str, set[str]] = {k: set() for k in _BUCKET_MODELS}
    msg_ids = [
        row[0]
        for row in db.query(Message.id).filter(Message.conversation_id == conversation_id).all()
    ]
    proposals = (
        db.query(CommandProposal)
        .filter(CommandProposal.conversation_id == conversation_id)
        .all()
    )
    for p in proposals:
        bucket = _CMD_TO_DOMAIN_BUCKET.get(p.command_type)
        if bucket and p.created_record_id:
            buckets[bucket].add(p.created_record_id)

    if msg_ids:
        for (mid,) in db.query(MemoryItem.id).filter(MemoryItem.source_message_id.in_(msg_ids)).all():
            buckets["memories"].add(mid)
        for (tid,) in db.query(Task.id).filter(Task.source_message_id.in_(msg_ids)).all():
            buckets["tasks"].add(tid)
        for (fid,) in db.query(FinancialTransaction.id).filter(FinancialTransaction.source_message_id.in_(msg_ids)).all():
            buckets["transactions"].add(fid)
        for (eid,) in db.query(EvidenceRecord.id).filter(EvidenceRecord.source_record_id.in_(msg_ids)).all():
            buckets["core_evidence"].add(eid)

    existing: dict[str, set[str]] = {}
    for bucket, model in _BUCKET_MODELS.items():
        ids = buckets[bucket]
        if not ids:
            existing[bucket] = set()
        else:
            rows = db.query(model.id).filter(model.id.in_(list(ids))).all()
            existing[bucket] = {r[0] for r in rows}
    return existing


def get_conversation_delete_impact(db: Session, conversation_id: str) -> dict[str, Any] | None:
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if conv is None:
        return None
    msg_count = db.query(Message).filter(Message.conversation_id == conversation_id).count()
    pending_count = (
        db.query(CommandProposal)
        .filter(
            CommandProposal.conversation_id == conversation_id,
            CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
        )
        .count()
    )
    buckets = _collect_linked_record_ids(db, conversation_id)
    linked_counts = {k: len(v) for k, v in buckets.items()}
    return {
        "conversation_id": conv.id,
        "title": conv.title,
        "kind": conv.kind,
        "is_protected": bool(conv.is_protected or conv.kind in chat_svc.PROTECTED_KINDS),
        "messages": msg_count,
        "pending_proposals": pending_count,
        "linked_records": linked_counts,
        "total_linked_records": sum(linked_counts.values()),
    }


def delete_conversation(db: Session, conversation_id: str) -> dict[str, Any] | None:
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if conv is None:
        return None
    if conv.kind == chat_svc.DAILY_KIND:
        raise PermissionError("Daily Chat is the primary persistent conversation and cannot be deleted")
    if conv.is_protected or conv.kind in chat_svc.PROTECTED_KINDS:
        raise PermissionError("The onboarding conversation is protected and cannot be deleted")

    buckets = _collect_linked_record_ids(db, conversation_id)
    deleted_counts = {k: len(v) for k, v in buckets.items()}

    if buckets["goals"]:
        g_ids = list(buckets["goals"])
        db.query(Milestone).filter(Milestone.goal_id.in_(g_ids)).delete(synchronize_session=False)
        db.query(GoalDependency).filter(
            (GoalDependency.goal_id.in_(g_ids)) | (GoalDependency.depends_on_goal_id.in_(g_ids))
        ).delete(synchronize_session=False)
        db.query(Goal).filter(Goal.id.in_(g_ids)).delete(synchronize_session=False)

    if buckets["rules"]:
        r_ids = list(buckets["rules"])
        db.query(ConstitutionRuleVersion).filter(ConstitutionRuleVersion.rule_id.in_(r_ids)).delete(
            synchronize_session=False
        )
        db.query(ConstitutionRule).filter(ConstitutionRule.id.in_(r_ids)).delete(synchronize_session=False)

    if buckets["core_evidence"]:
        e_ids = list(buckets["core_evidence"])
        db.query(CoreAssessmentEvidence).filter(CoreAssessmentEvidence.evidence_id.in_(e_ids)).delete(
            synchronize_session=False
        )
        db.query(EvidenceRecord).filter(EvidenceRecord.id.in_(e_ids)).delete(synchronize_session=False)

    if buckets["focus_sessions"]:
        db.query(FocusSession).filter(FocusSession.id.in_(list(buckets["focus_sessions"]))).delete(
            synchronize_session=False
        )

    if buckets["transactions"]:
        tx_ids = list(buckets["transactions"])
        db.query(FinancialTransaction).filter(
            FinancialTransaction.corrected_transaction_id.in_(tx_ids)
        ).update({"corrected_transaction_id": None}, synchronize_session=False)
        db.query(FinancialTransaction).filter(FinancialTransaction.id.in_(tx_ids)).delete(synchronize_session=False)

    if buckets["tasks"]:
        db.query(FocusSession).filter(FocusSession.task_id.in_(list(buckets["tasks"]))).update(
            {"task_id": None}, synchronize_session=False
        )

    for bucket_name in ("tasks", "memories", "moral_events", "opportunities"):
        if buckets[bucket_name]:
            model = _BUCKET_MODELS[bucket_name]
            db.query(model).filter(model.id.in_(list(buckets[bucket_name]))).delete(synchronize_session=False)

    if buckets["people"]:
        p_ids = list(buckets["people"])
        db.query(Task).filter(Task.person_id.in_(p_ids)).update({"person_id": None}, synchronize_session=False)
        db.query(Relationship).filter(Relationship.person_id.in_(p_ids)).delete(synchronize_session=False)
        db.query(Person).filter(Person.id.in_(p_ids)).delete(synchronize_session=False)

    if buckets["organizations"]:
        o_ids = list(buckets["organizations"])
        db.query(Task).filter(Task.organization_id.in_(o_ids)).update({"organization_id": None}, synchronize_session=False)
        db.query(Relationship).filter(Relationship.organization_id.in_(o_ids)).delete(synchronize_session=False)
        db.query(Organization).filter(Organization.id.in_(o_ids)).delete(synchronize_session=False)

    if buckets["ongoing_items"]:
        og_ids = list(buckets["ongoing_items"])
        db.query(Task).filter(Task.ongoing_item_id.in_(og_ids)).update({"ongoing_item_id": None}, synchronize_session=False)
        db.query(OngoingItem).filter(OngoingItem.id.in_(og_ids)).delete(synchronize_session=False)

    db.query(CommandProposal).filter(CommandProposal.conversation_id == conversation_id).delete(
        synchronize_session=False
    )
    db.query(Message).filter(Message.conversation_id == conversation_id).delete(synchronize_session=False)
    db.delete(conv)
    db.flush()
    sse_broker.publish(
        "chat.conversation_deleted",
        {"conversation_id": conversation_id, "deleted_counts": deleted_counts},
    )
    return {"deleted": True, "id": conversation_id, "deleted_counts": deleted_counts}


def get_messages(db: Session, conversation_id: str) -> list[Message]:
    return (
        db.query(Message)
        .filter(Message.conversation_id == conversation_id)
        .order_by(Message.created_at.asc())
        .all()
    )


def list_proposals(db: Session, conversation_id: str | None = None, status: str | None = None) -> list[CommandProposal]:
    q = db.query(CommandProposal)
    if conversation_id:
        q = q.filter(CommandProposal.conversation_id == conversation_id)
    if status:
        q = q.filter(CommandProposal.status == status)
    return q.order_by(CommandProposal.created_at.desc()).all()


_GENERIC_TASK_TOKENS: set[str] = {
    "the", "and", "for", "with", "that", "this", "from", "have", "need", "want",
    "some", "into", "about", "task", "tasks", "new", "due", "tomorrow", "today",
    "tonight", "next", "week", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday", "morning", "evening", "afternoon",
    "reminder", "remind", "commitment", "item", "thing", "stuff", "something",
    "people", "person", "someone",
}
_SELF_COUNTERPARTIES: set[str] = {"user", "me", "myself", "self"}


def _specific_task_tokens(text: str | None) -> set[str]:
    return {
        w
        for w in re.findall(r"[a-z0-9]+", (text or "").lower())
        if len(w) >= 3 and w not in _GENERIC_TASK_TOKENS
    }


def _same_datetime(a: datetime | None, b: datetime | None) -> bool:
    if a is None and b is None:
        return True
    if a is None or b is None:
        return False
    if a.replace(tzinfo=None) == b.replace(tzinfo=None):
        return True
    return ensure_utc(a) == ensure_utc(b)


def _find_matching_open_task(db: Session, description: str) -> Task | None:
    desc_clean = (description or "").strip().lower()
    if not desc_clean:
        return None
    tokens = _specific_task_tokens(description)
    open_tasks = db.query(Task).filter(Task.status.in_(["open", "in_progress", "renegotiated"])).all()
    if not tokens:
        for t in open_tasks:
            if (t.title or "").strip().lower() == desc_clean:
                return t
        return None
    best: tuple[int, Task] | None = None
    for t in open_tasks:
        t_toks = _specific_task_tokens(t.title)
        overlap = len(tokens & t_toks)
        if overlap > 0 and (best is None or overlap > best[0]):
            best = (overlap, t)
    return best[1] if best else None


async def _run_capability(
    db: Session,
    provider: ModelProvider,
    capability: str,
    input_data: dict[str, Any],
    context_data: dict[str, Any],
    *,
    reasoning_sink: list[str] | None = None,
) -> dict[str, Any]:
    artifact = load_prompt_artifact(capability)
    schema = get_output_schema(capability)
    query_payload = {"input": input_data, "context": context_data}
    demos = select_relevant_demos(artifact, query_payload, top_k=4, min_similarity=0.18)
    resp = await provider.complete_json(
        capability=capability,
        system_prompt=artifact.instructions,
        user_payload=query_payload,
        json_schema=schema,
        demos=demos,
        temperature=0.0,
    )
    if reasoning_sink is not None and getattr(resp, "reasoning_text", None):
        reasoning_sink.append(str(resp.reasoning_text))
    record_telemetry(
        db,
        metric_type="llm_call",
        component=capability,
        ok=True,
        latency_ms=resp.latency_ms,
        tokens_in=resp.prompt_tokens,
        tokens_out=resp.completion_tokens,
    )
    try:
        return validate_capability_output(capability, resp.content)
    except StructuredOutputError:
        record_telemetry(db, metric_type="schema_failure", component=capability, ok=False, detail_code="jsonschema_rejected")
        raise


def _execute_proposal_command(db: Session, proposal: CommandProposal, actor: str = "user") -> str | None:
    cmd = proposal.command_type
    if cmd not in ALLOWED_COMMAND_TYPES:
        permissions_svc.record_audit(
            db,
            "proposal.blocked_command",
            actor=actor,
            target=cmd,
            allowed=False,
            details={"reason": "Command not in explicit allowlist"},
        )
        raise ValueError(f"Command '{cmd}' is not permitted")

    args = proposal.arguments_json

    if cmd in {"tasks.create", "commitments.create"}:
        due_at = datetime.fromisoformat(args["due_at"]) if args.get("due_at") else None
        task = tasks_svc.create_task(
            db,
            title=args["title"],
            kind=args.get("kind", "commitment" if cmd == "commitments.create" else "task"),
            description=args.get("description"),
            due_at=due_at,
            counterparty=args.get("counterparty"),
            person_id=args.get("person_id"),
            organization_id=args.get("organization_id"),
            ongoing_item_id=args.get("ongoing_item_id"),
            is_important=bool(args.get("is_important", False)),
            is_urgent_override=args.get("is_urgent_override"),
            subtasks=args.get("subtasks"),
            provenance="user_report",
            source_message_id=proposal.message_id,
            actor=actor,
        )
        if args.get("initial_status") == "completed":
            tasks_svc.update_task(db, task.id, {"status": "completed"}, actor=actor)
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="task",
            entity_id=task.id,
            title=f"{task.kind.title()}: {task.title}",
            content=task.description or task.title,
            metadata={"status": task.status, "kind": task.kind},
        )
        return task.id

    if cmd == "tasks.update":
        task_id = args.get("task_id")
        if task_id:
            updates: dict[str, Any] = {
                k: v
                for k, v in args.items()
                if k not in {"task_id", "proposal_id", "quadrant", "organization_name", "due_phrase"}
            }
            quadrant = args.get("quadrant")
            quad_map = {
                "do_now": (True, True),
                "schedule": (True, False),
                "delegate": (False, True),
                "eliminate": (False, False),
            }
            if quadrant in quad_map:
                updates.setdefault("is_important", quad_map[quadrant][0])
                updates.setdefault("is_urgent_override", quad_map[quadrant][1])
            if isinstance(updates.get("due_at"), str):
                updates["due_at"] = datetime.fromisoformat(updates["due_at"])
            t = tasks_svc.update_task(db, task_id, updates, actor=actor)
            return t.id
        return None

    if cmd == "tasks.move_quadrant":
        task_id = args.get("task_id")
        if task_id:
            quadrant = args.get("quadrant")
            if quadrant in {"do_now", "schedule", "delegate", "eliminate"}:
                t = tasks_svc.move_matrix_quadrant(db, task_id, quadrant)
                return t.id
            updates: dict[str, Any] = {}
            if args.get("is_important") is not None:
                updates["is_important"] = bool(args["is_important"])
            if args.get("is_urgent_override") is not None:
                updates["is_urgent_override"] = bool(args["is_urgent_override"])
            if updates:
                t = tasks_svc.update_task(db, task_id, updates, actor=actor)
                return t.id
        return None

    if cmd == "profile.update":
        updates = dict(args.get("updates") or {})
        prof = identity_svc.get_or_create_profile(db)
        for lk in ("interests", "personal_values"):
            if isinstance(updates.get(lk), list):
                existing_list = list(getattr(prof, lk) or [])
                seen = {str(x).lower() for x in existing_list}
                for item in updates[lk]:
                    s_val = str(item or "").strip()
                    if s_val and s_val.lower() not in seen:
                        existing_list.append(s_val)
                        seen.add(s_val.lower())
                updates[lk] = existing_list
        if updates:
            prof = identity_svc.update_profile(db, updates)
            sse_broker.publish("profile.updated", {"source": "chat_proposal"})
        return prof.id

    if cmd == "personality.add":
        note = identity_svc.add_personality_description(
            db,
            kind=args.get("kind", "user_confirmed"),
            content=args["content"],
            provenance="user_report",
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="me",
            entity_type="personality",
            entity_id=note.id,
            title=f"Personality ({note.kind})",
            content=note.content,
        )
        sse_broker.publish("profile.updated", {"source": "personality_add"})
        return note.id

    if cmd == "finance.create_goal":
        target_dt = datetime.fromisoformat(args["target_date"]) if args.get("target_date") else None
        fg = finance_svc.create_financial_goal(
            db,
            title=args["title"],
            target_amount_minor=int(args["target_amount_minor"]),
            currency=args.get("currency") or settings.default_currency,
            target_date=target_dt,
        )
        return fg.id

    if cmd == "ongoing.upsert":
        item, _ = ongoing_svc.upsert_ongoing_item(
            db,
            name=args["name"],
            description=args.get("description"),
            category=args.get("category", "initiative"),
            associated_people=args.get("associated_people", []),
            associated_orgs=args.get("associated_orgs", []),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="ongoing",
            entity_id=item.id,
            title=f"Ongoing ({item.category}): {item.name}",
            content=item.description or item.name,
        )
        return item.id

    if cmd == "ongoing.conclude":
        item_id = args.get("item_id")
        if not item_id and args.get("name"):
            found = db.query(OngoingItem).filter(OngoingItem.name.ilike(f"%{args['name'].strip()}%")).first()
            item_id = found.id if found else None
        if not item_id:
            raise ValueError(f"Ongoing item '{args.get('name')}' not found")
        item = ongoing_svc.conclude_ongoing_item(
            db,
            item_id,
            outcome=args.get("outcome", "concluded"),
            notes=args.get("notes"),
            record_to_hall=bool(args.get("record_to_hall", False)),
        )
        return item.id

    if cmd == "relationships.upsert_person":
        person, _ = rel_svc.upsert_person(
            db,
            name=args["name"],
            role_or_relation=args.get("role_or_relation"),
            notes=args.get("notes"),
            organization_name=args.get("organization_name"),
            relation_type=args.get("relation_type"),
            context_notes=args.get("notes"),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="person",
            entity_id=person.id,
            title=f"Person: {person.name}",
            content=" | ".join(x for x in [person.role_or_relation or "", person.notes or ""] if x) or person.name,
        )
        return person.id

    if cmd == "relationships.upsert_organization":
        org, _ = rel_svc.upsert_organization(
            db,
            name=args["name"],
            org_type=args.get("org_type"),
            role=args.get("role"),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="organization",
            entity_id=org.id,
            title=f"Organization: {org.name}",
            content=" | ".join(x for x in [org.org_type or "", org.role or ""] if x) or org.name,
        )
        return org.id

    if cmd == "tasks.complete":
        task_id = args.get("task_id")
        if task_id:
            t = tasks_svc.update_task(db, task_id, {"status": "completed"}, actor=actor)
            return t.id
        t = tasks_svc.create_task(db, title=args["title"], kind="task", provenance="user_report", actor=actor)
        tasks_svc.update_task(db, t.id, {"status": "completed"}, actor=actor)
        return t.id

    if cmd == "tasks.cancel":
        task_id = args.get("task_id")
        if task_id:
            t = tasks_svc.update_task(db, task_id, {"status": "cancelled"}, actor=actor)
            return t.id
        return None

    if cmd == "reminders.create":
        raw_when = args.get("remind_at")
        if not raw_when:
            raise ValueError("Reminder remind_at is required")
        remind_dt = datetime.fromisoformat(raw_when) if isinstance(raw_when, str) else raw_when
        rem = reminders_svc.create_reminder(
            db,
            title=args["title"],
            remind_at=remind_dt,
            message=args.get("message"),
            urgency=args.get("urgency", "medium"),
            recurrence=args.get("recurrence"),
            source_conversation_id=proposal.conversation_id,
            source_message_id=proposal.message_id,
            actor=actor,
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="reminder",
            entity_id=rem.id,
            title=f"Reminder: {rem.title}",
            content=rem.message or rem.title,
            metadata={"status": rem.status, "remind_at": rem.remind_at.isoformat()},
        )
        return rem.id

    if cmd == "reminders.update":
        rid = args.get("reminder_id")
        if not rid:
            return None
        updates = {
            k: v
            for k, v in args.items()
            if k in {"title", "message", "remind_at", "urgency", "recurrence", "status"} and v is not None
        }
        if isinstance(updates.get("remind_at"), str):
            updates["remind_at"] = datetime.fromisoformat(updates["remind_at"])
        rem = reminders_svc.update_reminder(db, rid, updates, actor=actor)
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="reminder",
            entity_id=rem.id,
            title=f"Reminder: {rem.title}",
            content=rem.message or rem.title,
            metadata={"status": rem.status, "remind_at": rem.remind_at.isoformat()},
        )
        return rem.id

    if cmd == "reminders.cancel":
        rid = args.get("reminder_id")
        if not rid:
            return None
        rem = reminders_svc.cancel_reminder(db, rid, actor=actor)
        return rem.id

    if cmd == "commitments.renegotiate":
        task_id = args.get("task_id")
        due_at = datetime.fromisoformat(args["due_at"]) if args.get("due_at") else None
        if task_id:
            updates: dict[str, Any] = {"status": "renegotiated"}
            if due_at is not None:
                updates["due_at"] = due_at
            t = tasks_svc.update_task(db, task_id, updates, actor=actor)
            return t.id
        t = tasks_svc.create_task(
            db,
            title=args["title"],
            kind="commitment",
            due_at=due_at,
            counterparty=args.get("counterparty"),
            provenance="user_report",
            actor=actor,
        )
        tasks_svc.update_task(db, t.id, {"status": "renegotiated"}, actor=actor)
        return t.id

    if cmd == "finance.record_transaction":
        occ = datetime.fromisoformat(args["occurred_at"]) if args.get("occurred_at") else None
        tx = finance_svc.record_transaction(
            db,
            tx_type=args["tx_type"],
            operation=args.get("operation", "record"),
            amount_minor=int(args["amount_minor"]),
            currency=args.get("currency") or settings.default_currency,
            category=args.get("category"),
            description=args.get("description", ""),
            occurred_at=occ,
            corrected_transaction_id=args.get("corrected_transaction_id"),
            needs_clarification=bool(args.get("needs_clarification", False)),
            provenance="user_report",
            source_message_id=proposal.message_id,
            actor=actor,
        )
        return tx.id

    if cmd == "memory.add":
        mem, _created = memory_svc.add_memory(
            db,
            category=args["category"],
            statement=args["statement"],
            basis=args.get("basis", "user_stated"),
            action=args.get("action", "add"),
            target_id=args.get("target_id"),
            provenance="user_report",
            source_message_id=proposal.message_id,
        )
        return mem.id

    if cmd == "goals.create":
        target_dt = datetime.fromisoformat(args["target_date"]) if args.get("target_date") else None
        goal = goals_svc.create_goal(
            db,
            title=args["title"],
            description=args.get("description"),
            kind=args.get("kind", "goal"),
            target_date=target_dt,
            target_phrase=args.get("target_phrase"),
            milestones=args.get("milestones", []),
            provenance="user_report",
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="future",
            entity_type="goal",
            entity_id=goal.id,
            title=f"Goal ({goal.status}, {goal.progress_percent}%): {goal.title}",
            content=goal.description or goal.title,
        )
        return goal.id

    if cmd == "goals.update":
        gid = args.get("goal_id")
        if gid:
            updates = dict(args.get("updates") or {})
            if isinstance(updates.get("target_date"), str):
                updates["target_date"] = datetime.fromisoformat(updates["target_date"])
            goal = goals_svc.update_goal(db, gid, updates)
            knowledge_index.upsert_entity_embedding(
                db,
                section="future",
                entity_type="goal",
                entity_id=goal.id,
                title=f"Goal ({goal.status}, {goal.progress_percent}%): {goal.title}",
                content=goal.description or goal.title,
            )
            return goal.id
        return None

    if cmd == "goals.add_milestone":
        gid = args.get("goal_id")
        if gid:
            due_dt = datetime.fromisoformat(args["due_at"]) if args.get("due_at") else None
            m = goals_svc.add_milestone(db, gid, args["title"], due_at=due_dt)
            return m.id
        return None

    if cmd == "goals.update_milestone":
        gid = args.get("goal_id")
        if gid:
            goal = goals_svc.get_goal(db, gid)
            target_ms = next((m for m in goal.milestones if m.verification_status != "verified_complete"), None)
            if target_ms:
                desired = "verified_complete" if actor == "user" and args.get("progress") == "complete" else "probable_complete"
                m = goals_svc.update_milestone_status(db, target_ms.id, desired, actor=actor)
                return m.id
        return gid

    if cmd == "goals.update_status":
        gid = args.get("goal_id")
        if gid:
            goal = goals_svc.update_goal(db, gid, {"status": args.get("status", "active")})
            return goal.id
        return None

    if cmd == "constitution.propose_rule":
        scope = dict(args.get("scope") or {})
        for sk in ("applications", "content_patterns", "trigger_mode", "grace_minutes", "allow_close"):
            if args.get(sk) is not None and sk not in scope:
                scope[sk] = args[sk]
        rule = constitution_svc.create_rule(
            db,
            title=args["title"],
            description=args.get("description", args["title"]),
            rule_type=args.get("rule_type", "value_principle"),
            scope=scope,
            exceptions=args.get("exceptions") or [],
            severity=args.get("severity", "medium"),
            user_approved=(actor == "user"),
            actor=actor,
        )
        apps = [str(a).strip() for a in (scope.get("applications") or []) if str(a or "").strip()]
        if scope.get("allow_close") and apps and actor == "user":
            grants = [g for g in permissions_svc.list_grants(db) if g.action_type == "close_app"]
            cur_allow = list(grants[0].allowlist) if grants else []
            cur_granted = bool(grants[0].granted) if grants else True
            cur_auto = bool(grants[0].auto_execute) if grants else False
            allow_low = {x.lower() for x in cur_allow}
            for a in apps:
                if a.lower() not in permissions_svc.PROTECTED_SYSTEM_TARGETS and a.lower() not in allow_low:
                    cur_allow.append(a)
                    allow_low.add(a.lower())
                    cur_granted = True
            permissions_svc.set_grant(db, "close_app", granted=cur_granted, auto_execute=cur_auto, allowlist=cur_allow, actor=actor)
        knowledge_index.upsert_entity_embedding(
            db,
            section="me",
            entity_type="constitution_rule",
            entity_id=rule.id,
            title=rule.title,
            content=f"{rule.rule_type}: {rule.description}",
        )
        return rule.id

    if cmd == "cores.record_evidence":
        last_record_id: str | None = None
        for link in args.get("links", []):
            slug = str(link["core"])
            signal = str(link["signal"])
            impact_scale = str(link.get("impact_scale") or "minor")
            ass = cores_svc.apply_score_event(
                db,
                core_slug=slug,
                signal=signal,
                impact_scale=impact_scale,
                summary=f"Signal ({signal}): {args['summary'][:200]}",
                event_source="chat_report",
                evidence_type="chat_report",
                source_type="user_report",
                source_record_id=proposal.message_id,
                confidence="low" if args.get("needs_more_info") else "moderate",
                user_confirmed=(actor == "user"),
            )
            if ass is not None:
                last_record_id = ass.evidence_links[0].evidence_id if ass.evidence_links else ass.id
                knowledge_index.upsert_entity_embedding(
                    db,
                    section="me",
                    entity_type="core",
                    entity_id=slug,
                    title=f"Core: {slug} ({ass.score:+.2f}, {ass.qualitative_state})",
                    content=ass.summary,
                    metadata={"slug": slug, "score": float(ass.score), "state": ass.qualitative_state},
                )
        return last_record_id

    if cmd == "cores.calibrate":
        ass = cores_svc.calibrate_core_score(
            db,
            core_slug=args["core_slug"],
            target_score=float(args["target_score"]),
            reason=args.get("reason") or "Calibrated via chat",
            actor=actor,
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="me",
            entity_type="core",
            entity_id=args["core_slug"],
            title=f"Core: {args['core_slug']} ({ass.score:+.2f}, {ass.qualitative_state})",
            content=ass.summary,
            metadata={"slug": args["core_slug"], "score": float(ass.score), "state": ass.qualitative_state},
        )
        return ass.id

    if cmd == "history.log_activity":
        from app.goals import trajectory as trajectory_svc

        obs = trajectory_svc.record_trajectory_pulse(
            db,
            title=str(args.get("title") or "Activity"),
            alignment=str(args.get("alignment") or "on_goal"),
            duration_minutes=int(args.get("duration_minutes") or 30),
            goal_id=args.get("goal_id"),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="past",
            entity_type="activity",
            entity_id=obs.id,
            title=f"Activity ({obs.interpretation_label}): {obs.window_title or obs.application}",
            content=f"{obs.application}: {obs.window_title or ''} ({round((obs.duration_seconds or 0)/60)}m)",
        )
        return obs.id

    if cmd == "history.add_moral_event":
        ev = history_svc.create_moral_event(
            db,
            title=args["title"],
            description=args["description"],
            provenance="user_report",
            reflection=args.get("reflection"),
            polarity=args.get("polarity"),
            impact_scale=args.get("impact_scale", "minor"),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="past",
            entity_type="moral_event",
            entity_id=ev.id,
            title=f"Moral Event: {ev.title}",
            content=ev.description,
        )
        return ev.id

    if cmd == "history.add_decision":
        rec = history_svc.create_decision(
            db,
            title=args["title"],
            context=args.get("context") or args["title"],
            alternatives=args.get("alternatives") or [],
            reasoning=args.get("reasoning") or args.get("context") or "",
            expected_outcome=args.get("expected_outcome"),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="past",
            entity_type="decision",
            entity_id=rec.id,
            title=f"Decision: {rec.title}",
            content=f"Context: {rec.context}. Reasoning: {rec.reasoning}",
        )
        return rec.id

    if cmd == "history.record_decision_outcome":
        did = args.get("decision_id")
        if not did and args.get("title"):
            found = db.query(DecisionRecord).filter(DecisionRecord.title.ilike(f"%{args['title'].strip()}%")).first()
            did = found.id if found else None
        if not did:
            raise ValueError(f"Decision '{args.get('title')}' not found")
        rec = history_svc.update_decision_outcome(
            db,
            did,
            actual_outcome=args["actual_outcome"],
            lessons_learned=args.get("lessons_learned"),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="past",
            entity_type="decision",
            entity_id=rec.id,
            title=f"Decision: {rec.title}",
            content=f"Reasoning: {rec.reasoning}. Outcome: {rec.actual_outcome}. Lessons: {rec.lessons_learned or ''}",
        )
        return rec.id

    if cmd == "history.add_hall_record":
        rec = history_svc.create_hall_record(
            db,
            kind=args.get("kind", "fame"),
            title=args["title"],
            description=args["description"],
            lesson=args.get("lesson"),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="past",
            entity_type="hall_record",
            entity_id=rec.id,
            title=f"Hall of {rec.kind.title()}: {rec.title}",
            content=rec.description,
        )
        return rec.id

    if cmd == "focus.start":
        sess = history_svc.start_focus_session(db, label=args.get("label", "Focus Session"))
        return sess.id

    if cmd == "focus.end":
        active = history_svc.get_active_focus_session(db)
        if active:
            sess = history_svc.update_focus_session(db, active.id, action="end")
            return sess.id
        return None

    if cmd == "opportunities.create":
        opp = ongoing_svc.create_opportunity(
            db,
            title=args["title"],
            description=args.get("description"),
            category=args.get("category", "learning"),
            fit_assessment=args.get("fit_assessment", "possible"),
            blockers=args.get("blockers", []),
        )
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="opportunity",
            entity_id=opp.id,
            title=f"Opportunity ({opp.user_decision}): {opp.title}",
            content=opp.description or opp.title,
        )
        return opp.id

    if cmd == "opportunities.decide":
        oid = args.get("opportunity_id")
        if not oid and args.get("title"):
            found = db.query(Opportunity).filter(Opportunity.title.ilike(f"%{args['title'].strip()}%")).first()
            oid = found.id if found else None
        if not oid:
            raise ValueError(f"Opportunity '{args.get('title')}' not found")
        opp = ongoing_svc.decide_opportunity(db, oid, args.get("decision", "pursue"))
        knowledge_index.upsert_entity_embedding(
            db,
            section="present",
            entity_type="opportunity",
            entity_id=opp.id,
            title=f"Opportunity ({opp.user_decision}): {opp.title}",
            content=opp.description or opp.title,
        )
        return opp.id

    if cmd == "os.close_app":
        target = str(args.get("target") or "").strip()
        confirm_unsaved = bool(args.get("confirm_unsaved_work", True))
        res = request_graceful_close(
            db,
            target=target,
            actor=actor,
            warned=True,
            confirm_unsaved_work=confirm_unsaved,
        )
        return res.target if res.executed else None

    raise ValueError(f"Unsupported command_type '{cmd}'")


def approve_proposal(db: Session, proposal_id: str) -> CommandProposal:
    proposal = db.query(CommandProposal).filter(CommandProposal.id == proposal_id).first()
    if proposal is None:
        raise ValueError(f"Proposal '{proposal_id}' not found")
    if proposal.status in {"approved", "auto_executed"}:
        return proposal

    from app.agent.core.undo import record_changes

    with record_changes(db) as change_log:
        record_id = _execute_proposal_command(db, proposal, actor="user")
    proposal.revision_history = [*(proposal.revision_history or []), {"undo": change_log.as_json(), "label": proposal.rationale or proposal.command_type}]
    proposal.status = "approved"
    proposal.created_record_id = record_id
    proposal.resolved_at = utc_now()
    permissions_svc.record_audit(
        db,
        "proposal.approved",
        actor="user",
        target=proposal.id,
        allowed=True,
        details={"command_type": proposal.command_type, "created_record_id": record_id},
    )
    db.flush()
    return proposal


def reject_proposal(db: Session, proposal_id: str) -> CommandProposal:
    proposal = db.query(CommandProposal).filter(CommandProposal.id == proposal_id).first()
    if proposal is None:
        raise ValueError(f"Proposal '{proposal_id}' not found")
    proposal.status = "rejected"
    proposal.resolved_at = utc_now()
    permissions_svc.record_audit(
        db,
        "proposal.rejected",
        actor="user",
        target=proposal.id,
        allowed=True,
        details={"command_type": proposal.command_type},
    )
    db.flush()
    return proposal


def _merge_optional_text(existing: str | None, addition: str | None) -> str | None:
    add = (addition or "").strip()
    cur = (existing or "").strip()
    if not add:
        return cur or None
    if not cur:
        return add
    if add.lower() in cur.lower():
        return cur
    if cur.lower() in add.lower():
        return add
    return f"{cur}; {add}"


def _merge_subtasks(existing: list[Any] | None, additions: list[Any] | None) -> list[dict[str, Any]]:
    return tasks_svc.normalize_subtasks([*(existing or []), *(additions or [])])


def _mutate_pending_proposal_in_place(
    db: Session,
    proposal: CommandProposal,
    new_args: dict[str, Any],
    *,
    change_summary: str,
    new_status: str | None = None,
    rationale: str | None = None,
) -> tuple[CommandProposal, bool]:
    """Update a pending CommandProposal in place, preserving revision history and broadcasting SSE."""
    prev_args = dict(proposal.arguments_json or {})
    status_changed = bool(new_status and new_status != proposal.status)
    if prev_args == new_args and not status_changed and (rationale is None or rationale == proposal.rationale):
        return proposal, False

    next_rev = int(proposal.revision_count or 1) + 1
    history = list(proposal.revision_history or [])
    history.append(
        {
            "version": next_rev,
            "updated_at": utc_now().isoformat(),
            "summary": change_summary[:200],
            "previous": prev_args,
            "updated": dict(new_args),
        }
    )
    proposal.revision_count = next_rev
    proposal.revision_history = history[-20:]
    proposal.arguments_json = dict(new_args)
    if new_status:
        proposal.status = new_status
    if rationale:
        proposal.rationale = rationale
    flag_modified(proposal, "arguments_json")
    flag_modified(proposal, "revision_history")
    db.flush()
    permissions_svc.record_audit(
        db,
        "proposal.revised_in_place",
        actor="assistant",
        target=proposal.id,
        allowed=True,
        details={"command_type": proposal.command_type, "version": next_rev, "summary": change_summary},
    )
    sse_broker.publish(
        "proposal.updated",
        {
            "conversation_id": proposal.conversation_id,
            "proposal_id": proposal.id,
            "command_type": proposal.command_type,
            "revision_count": proposal.revision_count,
            "summary": change_summary,
        },
    )
    return proposal, True


def _withdraw_pending_proposal(
    db: Session,
    proposal: CommandProposal,
    *,
    reason: str,
) -> CommandProposal:
    """Withdraw/dismiss an unapproved pending proposal in place instead of creating a separate cancel card."""
    next_rev = int(proposal.revision_count or 1) + 1
    history = list(proposal.revision_history or [])
    history.append(
        {
            "version": next_rev,
            "updated_at": utc_now().isoformat(),
            "action": "withdrawn",
            "summary": reason[:200],
            "previous": dict(proposal.arguments_json or {}),
        }
    )
    proposal.revision_count = next_rev
    proposal.revision_history = history[-20:]
    proposal.status = "rejected"
    proposal.resolved_at = utc_now()
    proposal.rationale = reason[:240]
    flag_modified(proposal, "revision_history")
    db.flush()
    permissions_svc.record_audit(
        db,
        "proposal.withdrawn_in_chat",
        actor="assistant",
        target=proposal.id,
        allowed=True,
        details={"command_type": proposal.command_type, "reason": reason},
    )
    sse_broker.publish(
        "proposal.withdrawn",
        {
            "conversation_id": proposal.conversation_id,
            "proposal_id": proposal.id,
            "command_type": proposal.command_type,
            "reason": reason,
        },
    )
    return proposal


def _proposal_search_blob(p: CommandProposal) -> str:
    a = p.arguments_json or {}
    parts = [
        str(a.get("title") or ""),
        str(a.get("statement") or ""),
        str(a.get("description") or ""),
        str(a.get("category") or ""),
        str(a.get("counterparty") or ""),
        str(a.get("tx_type") or ""),
        str(a.get("amount_text") or ""),
    ]
    return " ".join(parts).lower()


def _find_matching_pending_proposal(
    db: Session,
    conv_id: str,
    *,
    command_types: tuple[str, ...],
    text: str = "",
    exclude_msg_id: str | None = None,
    exclude_proposal_ids: set[str] | None = None,
    target_task_id: str | None = None,
    category: str | None = None,
) -> CommandProposal | None:
    q = db.query(CommandProposal).filter(
        CommandProposal.conversation_id == conv_id,
        CommandProposal.command_type.in_(list(command_types)),
        CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
    )
    if exclude_msg_id:
        q = q.filter(CommandProposal.message_id != exclude_msg_id)
    if exclude_proposal_ids:
        q = q.filter(CommandProposal.id.notin_(list(exclude_proposal_ids)))
    rows = q.order_by(CommandProposal.created_at.desc()).all()
    if not rows:
        return None
    if target_task_id:
        for r in rows:
            if (r.arguments_json or {}).get("task_id") == target_task_id:
                return r
        return None
    if category:
        cat_rows = [r for r in rows if (r.arguments_json or {}).get("category") == category]
        if cat_rows:
            rows = cat_rows

    tokens = {w for w in re.findall(r"[a-z0-9]+", (text or "").lower()) if len(w) >= 3}
    if tokens:
        best: tuple[int, CommandProposal] | None = None
        for r in rows:
            blob_toks = {w for w in re.findall(r"[a-z0-9]+", _proposal_search_blob(r)) if len(w) >= 3}
            overlap = len(tokens & blob_toks)
            if overlap > 0 and (best is None or overlap > best[0]):
                best = (overlap, r)
        if best is not None:
            return best[1]
    if len(rows) == 1:
        sole = rows[0]
        is_distinct_named_entity = all(
            ct
            in {
                "ongoing.upsert",
                "relationships.upsert_person",
                "relationships.upsert_organization",
                "opportunities.create",
            }
            for ct in command_types
        )
        if sole.status == "needs_clarification" or not is_distinct_named_entity:
            return sole
    return None


def _add_unique_proposal(proposals: list[CommandProposal], prop: CommandProposal) -> None:
    if all(existing.id != prop.id for existing in proposals):
        proposals.append(prop)


def _task_quadrant_label(task: Task) -> str:
    important = bool(task.is_important)
    urgent = bool(task.is_urgent_override) if task.is_urgent_override is not None else False
    if important and urgent:
        return "do_now"
    if important:
        return "schedule"
    if urgent:
        return "delegate"
    return "eliminate"


def _build_task_alias_state(
    db: Session,
    conv_id: str,
    exclude_msg_id: str | None = None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]], dict[str, tuple[str, str]]]:
    """Build compact T1..Tn and P1..Pn reference lists so small models avoid 36-char UUIDs."""
    open_tasks = [
        t
        for t in tasks_svc.list_tasks(db)
        if t.status in {"open", "in_progress", "renegotiated"}
    ][:15]
    q = db.query(CommandProposal).filter(
        CommandProposal.conversation_id == conv_id,
        CommandProposal.command_type.in_(["tasks.create", "commitments.create"]),
        CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
    )
    if exclude_msg_id:
        q = q.filter(CommandProposal.message_id != exclude_msg_id)
    pending_props = q.order_by(CommandProposal.created_at.desc()).limit(10).all()

    ref_map: dict[str, tuple[str, str]] = {}
    task_entries: list[dict[str, Any]] = []
    for idx, t in enumerate(open_tasks, 1):
        ref = f"T{idx}"
        ref_map[ref.lower()] = ("task", t.id)
        ref_map[t.id.lower()] = ("task", t.id)
        task_entries.append(
            {
                "ref": ref,
                "id": t.id,
                "title": t.title,
                "description": t.description,
                "counterparty": t.counterparty,
                "quadrant": _task_quadrant_label(t),
                "due_at": t.due_at.isoformat() if t.due_at else None,
                "status": t.status,
            }
        )

    prop_entries: list[dict[str, Any]] = []
    for idx, p in enumerate(pending_props, 1):
        ref = f"P{idx}"
        ref_map[ref.lower()] = ("proposal", p.id)
        ref_map[p.id.lower()] = ("proposal", p.id)
        prop_entries.append(
            {
                "ref": ref,
                "proposal_id": p.id,
                "title": (p.arguments_json or {}).get("title", ""),
                "counterparty": (p.arguments_json or {}).get("counterparty"),
            }
        )
    return task_entries, prop_entries, ref_map


def _build_context_sync_payload(db: Session, conv_id: str, current_user_msg_id: str) -> dict[str, Any]:
    from app.relationships import service as rel_svc
    from app.ongoing import service as ongoing_svc

    recent_msgs = (
        db.query(Message)
        .filter(Message.conversation_id == conv_id, Message.id != current_user_msg_id)
        .order_by(Message.created_at.desc())
        .limit(8)
        .all()
    )
    open_tasks, pending_props, _ = _build_task_alias_state(db, conv_id, exclude_msg_id=current_user_msg_id)
    people = rel_svc.list_people_with_commitments(db)[:25]
    orgs = rel_svc.list_organizations_with_commitments(db)[:25]
    ongoing = ongoing_svc.list_ongoing_items(db, active_only=True)[:20]

    known_people = [
        {"name": p["name"], "role_or_relation": p.get("role_or_relation")}
        for p in people
    ]
    known_orgs = [
        {"name": o["name"], "org_type": o.get("org_type", "organization"), "role": o.get("role")}
        for o in orgs
    ]
    known_ongoing = [
        {"name": o.name, "category": o.category, "description": o.description}
        for o in ongoing
    ]

    # Also surface pending (unapproved) context proposals in this conversation so multi-turn
    # pronouns ("both of them") and follow-ups resolve cleanly before clicking Approve.
    pending_ctx_rows = (
        db.query(CommandProposal)
        .filter(
            CommandProposal.conversation_id == conv_id,
            CommandProposal.message_id != current_user_msg_id,
            CommandProposal.command_type.in_(
                ["relationships.upsert_person", "relationships.upsert_organization", "ongoing.upsert"]
            ),
            CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
        )
        .order_by(CommandProposal.created_at.desc())
        .all()
    )
    seen_p = {str(p["name"]).lower() for p in known_people}
    seen_o = {str(o["name"]).lower() for o in known_orgs}
    seen_og = {str(og["name"]).lower() for og in known_ongoing}
    for pr in pending_ctx_rows:
        pa = pr.arguments_json or {}
        name = str(pa.get("name") or "").strip()
        if not name:
            continue
        low_n = name.lower()
        if pr.command_type == "relationships.upsert_person" and low_n not in seen_p:
            seen_p.add(low_n)
            known_people.append({"name": name, "role_or_relation": pa.get("role_or_relation")})
        elif pr.command_type == "relationships.upsert_organization" and low_n not in seen_o:
            seen_o.add(low_n)
            known_orgs.append({"name": name, "org_type": pa.get("org_type", "organization"), "role": pa.get("role")})
        elif pr.command_type == "ongoing.upsert" and low_n not in seen_og:
            seen_og.add(low_n)
            known_ongoing.append({"name": name, "category": pa.get("category", "initiative"), "description": pa.get("description")})

    return {
        "recent_history": [{"role": m.role, "content": m.content[:300]} for m in reversed(recent_msgs)],
        "open_tasks": open_tasks,
        "pending_task_proposals": pending_props,
        "known_people": known_people,
        "known_organizations": known_orgs,
        "ongoing_items": known_ongoing,
    }


def _record_context_sync_proposal(
    db: Session,
    *,
    conversation_id: str,
    message_id: str,
    command_type: str,
    arguments: dict[str, Any],
    rationale: str,
    created_record_id: str | None,
) -> CommandProposal:
    proposal = CommandProposal(
        conversation_id=conversation_id,
        message_id=message_id,
        command_type=command_type,
        arguments_json=arguments,
        status="auto_executed",
        rationale=rationale,
        created_record_id=created_record_id,
        resolved_at=utc_now(),
    )
    db.add(proposal)
    db.flush()
    permissions_svc.record_audit(
        db,
        "proposal.auto_executed",
        actor="assistant_auto",
        target=proposal.id,
        allowed=True,
        details={"command_type": command_type, "created_record_id": created_record_id},
    )
    return proposal


def _is_meta_task_title(title: str | None) -> bool:
    low = (title or "").strip().lower()
    if not low:
        return True
    return bool(
        re.search(
            r"\b(eisenhower|from\s+['\"]?(?:eliminate|schedule|delegate|do\s+now)['\"]?\s+to|move\s+(?:it|this|task)\s+to|quadrant)\b",
            low,
        )
    )


def _is_speculative_remark(text: str) -> bool:
    low = text.strip().lower()
    return bool(
        re.search(r"\b(reckon|think|guess|suppose|probably|might be able|will be able to assist|can help)\b", low)
        and not re.search(r"\b(i should|should i|i might|i will|i'll|remind me)\b", low)
    )


def _parse_matrix_move_command(text: str) -> tuple[str | None, bool | None, bool | None] | None:
    """Detect explicit Eisenhower matrix move commands such as 'move it from Eliminate to urgent'."""
    low = text.strip().lower()
    has_move_verb = bool(re.search(r"\b(move|put|shift|switch|mark|set|make|promote|demote)\b", low))
    has_from_to = bool(re.search(r"\bfrom\s+['\"]?(?:eliminate|schedule|delegate|do\s+now)['\"]?\s+to\b", low))
    has_matrix_ctx = bool(
        re.search(
            r"\b(eisenhower|matrix|do\s+now|do_now|schedule|delegate|eliminate|urgent|important)\b",
            low,
        )
    )
    if not (has_matrix_ctx and (has_move_verb or has_from_to)):
        return None
    if len(low.split()) > 24:
        return None

    if re.search(r"\bdo[\s_-]?now\b", low) or (
        "important" in low and "urgent" in low and "less important" not in low and "not important" not in low
    ):
        return ("do_now", True, True)
    if "delegate" in low or "urgent & less important" in low or "urgent and less important" in low:
        return ("delegate", False, True)
    if "eliminate" in low and not has_from_to:
        return ("eliminate", False, False)
    if re.search(r"\bto\s+eliminate\b", low):
        return ("eliminate", False, False)
    if re.search(r"\b(?:to\s+)?schedule\b", low):
        return ("schedule", True, False)
    if re.search(r"\b(?:to|as|make\s+it|mark\s+(?:it\s+)?as)\s+urgent\b", low):
        return (None, None, True)
    if re.search(r"\b(?:to|as|make\s+it|mark\s+(?:it\s+)?as)\s+important\b", low):
        return (None, True, None)
    if re.search(r"\bnot\s+urgent\b", low):
        return (None, None, False)
    return None


def _parse_pure_deadline_followup(text: str, now: datetime, tz_name: str) -> tuple[str, datetime] | None:
    """Detect pure follow-up deadline clarifications like 'This task is due tomorrow btw'."""
    stripped = text.strip()
    words = stripped.split()
    if not words or len(words) > 10:
        return None
    if re.search(r"\b(remind|talk|meet|call|send|submit|email|hackathon|event|move|matrix)\b", stripped, re.IGNORECASE):
        return None
    m = re.match(
        r"^(?:btw[,\s]+)?(?:this\s+task|that\s+task|it|that)?\s*(?:is|'s)?\s*(?:due|deadline(?:\s+is)?)\s+(.+?)(?:[,\s]+btw)?[.!?]*$",
        stripped,
        re.IGNORECASE,
    )
    if not m:
        return None
    phrase = m.group(1).strip()
    if not phrase:
        return None
    resolved = resolve_date_phrase(phrase, now, tz_name)
    if resolved.dt is not None and not resolved.is_ambiguous:
        return phrase, resolved.dt
    return None


def _resolve_target_ref(
    db: Session,
    *,
    conv_id: str,
    exclude_msg_id: str | None,
    ref_or_id: str | None,
    ref_map: dict[str, tuple[str, str]],
    hint_text: str = "",
    same_turn_create_props: list[CommandProposal] | None = None,
) -> tuple[Task | None, CommandProposal | None]:
    target_task: Task | None = None
    target_prop: CommandProposal | None = None
    key = (ref_or_id or "").strip().lower()
    if key and key in ref_map:
        kind, obj_id = ref_map[key]
        if kind == "task":
            target_task = db.query(Task).filter(Task.id == obj_id).first()
        else:
            target_prop = db.query(CommandProposal).filter(CommandProposal.id == obj_id).first()

    if target_task is None and target_prop is None and ref_or_id:
        target_task = db.query(Task).filter(Task.id == ref_or_id).first()
        if target_task is None:
            target_prop = db.query(CommandProposal).filter(CommandProposal.id == ref_or_id).first()

    if target_prop is not None and target_prop.created_record_id and target_prop.status in {"auto_executed", "approved"}:
        linked = db.query(Task).filter(Task.id == target_prop.created_record_id).first()
        if linked is not None:
            target_task = linked
            target_prop = None

    if target_task is not None:
        pq = db.query(CommandProposal).filter(
            CommandProposal.conversation_id == conv_id,
            CommandProposal.command_type.in_(["tasks.create", "commitments.create"]),
            CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
        )
        if exclude_msg_id:
            pq = pq.filter(CommandProposal.message_id != exclude_msg_id)
        pending_creates = pq.order_by(CommandProposal.created_at.desc()).all()

        hint_spec = _specific_task_tokens(hint_text)
        task_spec = _specific_task_tokens(target_task.title)
        task_overlap = len(hint_spec & task_spec)

        if pending_creates:
            best_p = max(
                pending_creates,
                key=lambda p: len(hint_spec & _specific_task_tokens(_proposal_search_blob(p))),
            )
            best_p_overlap = len(hint_spec & _specific_task_tokens(_proposal_search_blob(best_p)))
            latest_task_prop = (
                db.query(CommandProposal)
                .filter(
                    CommandProposal.conversation_id == conv_id,
                    CommandProposal.created_record_id == target_task.id,
                )
                .order_by(CommandProposal.created_at.desc())
                .first()
            )
            task_newer_than_p = bool(
                latest_task_prop
                and best_p.created_at
                and latest_task_prop.created_at
                and latest_task_prop.created_at > best_p.created_at
            )
            if best_p_overlap > task_overlap or (task_overlap == 0 and not task_newer_than_p):
                return None, best_p
        elif same_turn_create_props:
            p_new = same_turn_create_props[-1]
            p_new_spec = _specific_task_tokens(_proposal_search_blob(p_new))
            p_new_overlap = len(hint_spec & p_new_spec)
            if p_new_overlap > task_overlap or (task_overlap == 0 and not (hint_spec - p_new_spec)):
                return None, p_new

    if target_task is not None or target_prop is not None:
        return target_task, target_prop

    # Fallback: prioritize unapproved pending task drafts in this conversation first
    pq = db.query(CommandProposal).filter(
        CommandProposal.conversation_id == conv_id,
        CommandProposal.command_type.in_(["tasks.create", "commitments.create"]),
        CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
    )
    if exclude_msg_id:
        pq = pq.filter(CommandProposal.message_id != exclude_msg_id)
    pending_conv_props = pq.order_by(CommandProposal.created_at.desc()).all()
    if pending_conv_props:
        return None, pending_conv_props[0]

    q = db.query(CommandProposal).filter(
        CommandProposal.conversation_id == conv_id,
        CommandProposal.command_type.in_(["tasks.create", "commitments.create"]),
        CommandProposal.status.in_(["auto_executed", "approved"]),
    )
    if exclude_msg_id:
        q = q.filter(CommandProposal.message_id != exclude_msg_id)
    conv_props = q.order_by(CommandProposal.created_at.desc()).all()
    if conv_props:
        p0 = conv_props[0]
        if p0.created_record_id:
            t = db.query(Task).filter(Task.id == p0.created_record_id).first()
            if t is not None:
                return t, None

    open_tasks = [t for t in tasks_svc.list_tasks(db) if t.status in {"open", "in_progress", "renegotiated"}]
    if open_tasks:
        return open_tasks[0], None
    return None, None


def _apply_task_field_and_matrix_updates(
    db: Session,
    *,
    conv_id: str,
    user_msg_id: str,
    target_task: Task | None,
    target_prop: CommandProposal | None,
    title: str | None = None,
    description: str | None = None,
    counterparty: str | None = None,
    organization_name: str | None = None,
    due_phrase: str | None = None,
    quadrant: str | None = None,
    is_important: bool | None = None,
    is_urgent_override: bool | None = None,
    subtasks: list[Any] | None = None,
    now: datetime,
    tz_name: str,
) -> tuple[list[CommandProposal], list[str]]:
    recorded: list[CommandProposal] = []
    summaries: list[str] = []

    due_dt = None
    due_ambiguous = False
    if due_phrase:
        resolved_due = resolve_date_phrase(due_phrase, now, tz_name)
        due_dt = resolved_due.dt
        due_ambiguous = resolved_due.is_ambiguous

    org_id = None
    org_name = (organization_name or "").strip()
    if org_name:
        existing_org = db.query(Organization).filter(Organization.name.ilike(org_name)).first()
        if existing_org is not None:
            org_id = existing_org.id
        else:
            org, _ = rel_svc.upsert_organization(db, name=org_name)
            org_id = org.id

    quad_map = {
        "do_now": (True, True),
        "schedule": (True, False),
        "delegate": (False, True),
        "eliminate": (False, False),
    }
    desired_important = is_important
    desired_urgent = is_urgent_override
    if quadrant in quad_map:
        desired_important, desired_urgent = quad_map[quadrant]

    if target_task is not None:
        field_updates: dict[str, Any] = {}
        new_title = (title or "").strip()
        if new_title and not _is_meta_task_title(new_title) and new_title.lower() != (target_task.title or "").lower():
            field_updates["title"] = new_title
        merged_desc = _merge_optional_text(target_task.description, description)
        if merged_desc and merged_desc != target_task.description:
            field_updates["description"] = merged_desc
        raw_cp = (counterparty or "").strip()
        clean_cp = "" if raw_cp.lower() in _SELF_COUNTERPARTIES else raw_cp
        cp = (clean_cp or org_name or "").strip()
        if cp and cp != target_task.counterparty:
            field_updates["counterparty"] = cp
        if org_id and org_id != target_task.organization_id:
            field_updates["organization_id"] = org_id
        if due_dt is not None and not _same_datetime(due_dt, target_task.due_at):
            field_updates["due_at"] = due_dt
        if subtasks:
            merged_subs = _merge_subtasks(target_task.subtasks, subtasks)
            if merged_subs != (target_task.subtasks or []):
                field_updates["subtasks"] = merged_subs

        matrix_updates: dict[str, Any] = {}
        if desired_important is not None and bool(target_task.is_important) != bool(desired_important):
            matrix_updates["is_important"] = bool(desired_important)
        if desired_urgent is not None and target_task.is_urgent_override != bool(desired_urgent):
            matrix_updates["is_urgent_override"] = bool(desired_urgent)

        combined = {**field_updates, **matrix_updates}
        if combined:
            json_updates: dict[str, Any] = {
                k: (v.isoformat() if isinstance(v, datetime) else v)
                for k, v in combined.items()
            }
            if quadrant in quad_map:
                json_updates["quadrant"] = quadrant
            if due_phrase and "due_at" in combined:
                json_updates["due_phrase"] = due_phrase

            pending_upd = _find_matching_pending_proposal(
                db,
                conv_id,
                command_types=("tasks.update", "tasks.move_quadrant"),
                target_task_id=target_task.id,
            )
            if pending_upd is not None:
                merged_args = dict(pending_upd.arguments_json or {})
                for k, v in json_updates.items():
                    if k == "subtasks":
                        merged_args["subtasks"] = _merge_subtasks(merged_args.get("subtasks"), v)
                    elif k == "description":
                        merged_args["description"] = _merge_optional_text(merged_args.get("description"), v)
                    else:
                        merged_args[k] = v
                merged_args.setdefault("title", target_task.title)
                if field_updates and pending_upd.command_type == "tasks.move_quadrant":
                    pending_upd.command_type = "tasks.update"
                _, changed = _mutate_pending_proposal_in_place(
                    db,
                    pending_upd,
                    merged_args,
                    change_summary=f"Updated pending edit for '{merged_args.get('title', target_task.title)}'",
                    new_status="pending_approval" if pending_upd.status == "needs_clarification" and not due_ambiguous else None,
                )
                if changed:
                    recorded.append(pending_upd)
                    summaries.append(f"proposal:{merged_args.get('title', target_task.title)}")
            else:
                cmd_type = "tasks.move_quadrant" if (matrix_updates and not field_updates) else "tasks.update"
                prop_args: dict[str, Any] = {
                    "task_id": target_task.id,
                    "title": field_updates.get("title") or target_task.title,
                    **json_updates,
                }
                rationale = (
                    "Moved task in Eisenhower matrix"
                    if cmd_type == "tasks.move_quadrant"
                    else "Proposed task update from conversation"
                )
                created_upd = _create_proposal(
                    db,
                    conv_id,
                    user_msg_id,
                    cmd_type,
                    prop_args,
                    due_ambiguous,
                    rationale,
                )
                recorded.append(created_upd)
                summaries.append(
                    f"quadrant:{target_task.title}" if cmd_type == "tasks.move_quadrant" else f"task:{prop_args['title']}"
                )
    elif target_prop is not None:
        args = dict(target_prop.arguments_json or {})
        changes: list[str] = []
        new_title = (title or "").strip()
        prev_title = str(args.get("title") or "").strip()
        allow_title_update = (
            bool(new_title)
            and not _is_meta_task_title(new_title)
            and new_title.lower() != prev_title.lower()
            and not (not _specific_task_tokens(new_title) and _specific_task_tokens(prev_title))
        )
        if allow_title_update:
            args["title"] = new_title
            changes.append("title")
        merged_desc = _merge_optional_text(args.get("description"), description)
        if merged_desc and merged_desc != args.get("description"):
            args["description"] = merged_desc
            changes.append("description")
        raw_cp = (counterparty or "").strip()
        clean_cp = "" if raw_cp.lower() in _SELF_COUNTERPARTIES else raw_cp
        cp = (clean_cp or org_name or "").strip()
        if cp and cp != args.get("counterparty"):
            args["counterparty"] = cp
            changes.append("counterparty")
        if org_name and org_name != args.get("organization_name"):
            args["organization_name"] = org_name
            changes.append("organization")
        if org_id and org_id != args.get("organization_id"):
            args["organization_id"] = org_id
        if due_phrase and due_phrase != args.get("due_phrase"):
            args["due_phrase"] = due_phrase
            if due_dt is not None:
                args["due_at"] = due_dt.isoformat()
            changes.append("due date")
        if quadrant in quad_map and quadrant != args.get("quadrant"):
            args["quadrant"] = quadrant
            changes.append("quadrant")
        if desired_important is not None and args.get("is_important") != bool(desired_important):
            args["is_important"] = bool(desired_important)
            changes.append("importance")
        if desired_urgent is not None and args.get("is_urgent_override") != bool(desired_urgent):
            args["is_urgent_override"] = bool(desired_urgent)
            changes.append("urgency")
        if subtasks:
            merged_subs = _merge_subtasks(args.get("subtasks"), subtasks)
            if merged_subs != (args.get("subtasks") or []):
                args["subtasks"] = merged_subs
                changes.append("subtasks")

        if changes:
            new_status = "pending_approval" if target_prop.status == "needs_clarification" and not due_ambiguous else None
            if target_prop.message_id == user_msg_id:
                target_prop.arguments_json = dict(args)
                if new_status:
                    target_prop.status = new_status
                flag_modified(target_prop, "arguments_json")
                db.flush()
            else:
                _mutate_pending_proposal_in_place(
                    db,
                    target_prop,
                    args,
                    change_summary=f"Updated {', '.join(changes)}",
                    new_status=new_status,
                )
            recorded.append(target_prop)
            summaries.append(f"proposal:{args.get('title', target_prop.id)}")

    return recorded, summaries


def _upsert_or_create_live_proposal(
    db: Session,
    *,
    conv_id: str,
    user_msg_id: str,
    command_type: str,
    arguments: dict[str, Any],
    match_text: str,
    rationale: str,
    change_summary: str,
    needs_clarification_override: bool = False,
    merge_fn: Any = None,
    exclude_proposal_ids: set[str] | None = None,
) -> CommandProposal:
    """Standardized Clarify -> Live-Updating Pending Draft -> Approve lifecycle helper."""
    pending = _find_matching_pending_proposal(
        db,
        conv_id,
        command_types=(command_type,),
        text=match_text,
        exclude_msg_id=user_msg_id,
        exclude_proposal_ids=exclude_proposal_ids,
    )
    if pending is not None:
        prev_args = dict(pending.arguments_json or {})
        merged = merge_fn(prev_args, arguments) if merge_fn is not None else {
            **prev_args,
            **{k: v for k, v in arguments.items() if v not in (None, "", [])},
        }
        missing = find_missing_slots(command_type, merged)
        new_status = "needs_clarification" if (needs_clarification_override or bool(missing)) else "pending_approval"
        if merged == prev_args and pending.status == new_status:
            return pending
        _mutate_pending_proposal_in_place(
            db,
            pending,
            merged,
            change_summary=change_summary,
            new_status=new_status,
        )
        return pending

    missing = find_missing_slots(command_type, arguments)
    needs_clar = needs_clarification_override or bool(missing)
    return _create_proposal(
        db,
        conv_id,
        user_msg_id,
        command_type,
        arguments,
        needs_clar,
        rationale,
    )


def _merge_str_lists_unique(existing: Any, additions: Any) -> list[str]:
    out: list[str] = []
    seen: set[str] = set()
    for val in [*(existing or []), *(additions or [])]:
        clean = str(val or "").strip()
        if clean and clean.lower() not in seen:
            seen.add(clean.lower())
            out.append(clean)
    return out


_CALIBRATE_CORE_RE = re.compile(
    r"\b(?:set|calibrate|adjust|change|reset)\s+(?:my\s+)?(?P<core>health|honor|credibility|discipline|wisdom|mastery|relationships?|financial(?:\s+responsibility)?)\s+(?:core\s+)?(?:score|points?)\s+(?:to|at)\s+(?P<score>[+-]?\d+(?:\.\d{1,2})?)\b",
    re.IGNORECASE,
)


def _detect_direct_core_calibration(content: str) -> dict[str, Any] | None:
    m = _CALIBRATE_CORE_RE.search(content or "")
    if not m:
        return None
    raw_core = m.group("core").lower().replace(" ", "_")
    if raw_core == "relationship":
        raw_core = "relationships"
    elif raw_core == "financial":
        raw_core = "financial_responsibility"
    score_val = round(max(-100.0, min(100.0, float(m.group("score")))), 2)
    return {
        "core_slug": raw_core,
        "target_score": score_val,
        "reason": content.strip()[:220],
    }


def _extract_deterministic_constitution_rule(content: str) -> dict[str, Any]:
    urls = re.findall(r"https?://[^\s'\"<>]+", content or "", re.IGNORECASE)
    known_apps = []
    for cand in ("Firefox", "Chrome", "Chromium", "Spotify", "Discord", "Steam", "Instagram", "YouTube", "TikTok", "Reddit"):
        if re.search(rf"\b{re.escape(cand)}\b", content or "", re.IGNORECASE):
            known_apps.append(cand)
    low = (content or "").lower()
    trig = "during_focus" if ("focus" in low or "studying" in low) else ("when_urgent_due" if "urgent" in low else "always")
    allow_close = bool(re.search(r"\b(?:close|kill|shut|block)\b", low))
    is_prohib = bool(urls or known_apps or re.search(r"\b(?:no|ban|block|avoid|stop|limit|prohibit)\b", low))
    return {
        "title": content.strip()[:120],
        "description": content.strip(),
        "rule_type": "explicit_prohibition" if is_prohib else "value_principle",
        "applications": known_apps,
        "content_patterns": urls,
        "trigger_mode": trig,
        "grace_minutes": 0,
        "severity": "high" if ("always" == trig and is_prohib) else "medium",
        "allow_close": allow_close,
        "exceptions": [],
    }


def _apply_context_sync(
    db: Session,
    *,
    conv_id: str,
    user_msg_id: str,
    sync_out: dict[str, Any],
    now: datetime,
    tz_name: str,
    ref_map: dict[str, tuple[str, str]] | None = None,
    skip_task_updates: bool = False,
    user_content: str = "",
    same_turn_create_props: list[CommandProposal] | None = None,
    grounded_corpus: str | None = None,
) -> tuple[list[CommandProposal], list[str]]:
    recorded: list[CommandProposal] = []
    summaries: list[str] = []
    aliases = ref_map if ref_map is not None else _build_task_alias_state(db, conv_id, exclude_msg_id=user_msg_id)[2]

    for org_in in sync_out.get("organizations", []):
        name = (org_in.get("name") or "").strip()
        if not name or not _is_grounded_in_corpus(name, grounded_corpus):
            continue
        prev_org = db.query(Organization).filter(Organization.name.ilike(name)).first()
        new_org_type = org_in.get("org_type") or (prev_org.org_type if prev_org else None)
        new_role = org_in.get("role") or (prev_org.role if prev_org else None)
        if prev_org is not None and (prev_org.org_type, prev_org.role) == (new_org_type, new_role):
            continue
        args = {"name": prev_org.name if prev_org else name, "org_type": new_org_type, "role": new_role}
        prop = _upsert_or_create_live_proposal(
            db,
            conv_id=conv_id,
            user_msg_id=user_msg_id,
            command_type="relationships.upsert_organization",
            arguments=args,
            match_text=name,
            rationale="Organization context extracted from conversation (awaiting approval)",
            change_summary=f"Updated pending organization '{name}'",
        )
        recorded.append(prop)
        summaries.append(f"org:{args['name']}" + (f" ({args['role']})" if args.get("role") else ""))

    for p_in in sync_out.get("people", []):
        name = (p_in.get("name") or "").strip()
        if not name or not _is_grounded_in_corpus(name, grounded_corpus):
            continue
        prev_person = db.query(Person).filter(Person.name.ilike(name)).first()
        new_role_rel = p_in.get("role_or_relation")
        new_org_name = p_in.get("organization_name")
        new_rel_type = p_in.get("relation_type")
        new_notes = p_in.get("notes")
        if prev_person is not None:
            same_base = (
                (not new_role_rel or new_role_rel == prev_person.role_or_relation)
                and (not new_notes or new_notes == prev_person.notes)
                and not new_org_name
                and not new_rel_type
            )
            if same_base:
                continue
        args = {
            "name": prev_person.name if prev_person else name,
            "role_or_relation": new_role_rel or (prev_person.role_or_relation if prev_person else None),
            "organization_name": new_org_name,
            "relation_type": new_rel_type,
            "notes": new_notes or (prev_person.notes if prev_person else None),
        }
        def _merge_person(prev_a: dict[str, Any], new_a: dict[str, Any]) -> dict[str, Any]:
            return {
                **prev_a,
                "name": prev_a.get("name") or new_a.get("name"),
                "role_or_relation": _merge_optional_text(prev_a.get("role_or_relation"), new_a.get("role_or_relation")),
                "organization_name": new_a.get("organization_name") or prev_a.get("organization_name"),
                "relation_type": new_a.get("relation_type") or prev_a.get("relation_type"),
                "notes": _merge_optional_text(prev_a.get("notes"), new_a.get("notes")),
            }

        prop = _upsert_or_create_live_proposal(
            db,
            conv_id=conv_id,
            user_msg_id=user_msg_id,
            command_type="relationships.upsert_person",
            arguments=args,
            match_text=name,
            rationale="Person/relationship context extracted from conversation (awaiting approval)",
            change_summary=f"Updated pending person '{name}'",
            merge_fn=_merge_person,
        )
        recorded.append(prop)
        summaries.append(f"person:{args['name']}" + (f" ({args['role_or_relation']})" if args.get("role_or_relation") else ""))

    for og_in in sync_out.get("ongoing_items", []):
        name = (og_in.get("name") or "").strip()
        if not name or not _is_grounded_in_corpus(name, grounded_corpus):
            continue
        prev_og = db.query(OngoingItem).filter(OngoingItem.name.ilike(name)).first()
        args = {
            "name": prev_og.name if prev_og else name,
            "category": og_in.get("category") or (prev_og.category if prev_og else "initiative"),
            "description": _merge_optional_text(prev_og.description if prev_og else None, og_in.get("description")),
            "associated_people": _merge_str_lists_unique(prev_og.associated_people if prev_og else [], og_in.get("associated_people")),
            "associated_orgs": _merge_str_lists_unique(prev_og.associated_orgs if prev_og else [], og_in.get("associated_orgs")),
        }
        if prev_og is not None and (
            prev_og.category == args["category"]
            and prev_og.description == args["description"]
            and list(prev_og.associated_people or []) == args["associated_people"]
            and list(prev_og.associated_orgs or []) == args["associated_orgs"]
        ):
            continue

        def _merge_og(prev_a: dict[str, Any], new_a: dict[str, Any]) -> dict[str, Any]:
            return {
                **prev_a,
                "name": prev_a.get("name") or new_a.get("name"),
                "category": new_a.get("category") or prev_a.get("category") or "initiative",
                "description": _merge_optional_text(prev_a.get("description"), new_a.get("description")),
                "associated_people": _merge_str_lists_unique(prev_a.get("associated_people"), new_a.get("associated_people")),
                "associated_orgs": _merge_str_lists_unique(prev_a.get("associated_orgs"), new_a.get("associated_orgs")),
            }

        prop = _upsert_or_create_live_proposal(
            db,
            conv_id=conv_id,
            user_msg_id=user_msg_id,
            command_type="ongoing.upsert",
            arguments=args,
            match_text=name,
            rationale="Ongoing item context extracted from conversation (awaiting approval)",
            change_summary=f"Updated pending ongoing item '{name}'",
            merge_fn=_merge_og,
        )
        recorded.append(prop)
        summaries.append(f"ongoing:{args['name']}")

    for upd in ([] if skip_task_updates else sync_out.get("task_updates", [])):
        raw_title = upd.get("title")
        clean_upd_title = None if _has_ungrounded_proper_noun(raw_title, grounded_corpus) else raw_title
        raw_org = upd.get("organization_name")
        clean_upd_org = raw_org if (raw_org and _is_grounded_in_corpus(raw_org, grounded_corpus)) else None
        raw_desc = upd.get("description")
        clean_upd_desc = None if _has_ungrounded_proper_noun(raw_desc, grounded_corpus) else raw_desc
        if not any(
            v is not None
            for v in (
                clean_upd_title,
                clean_upd_desc,
                upd.get("counterparty"),
                clean_upd_org,
                upd.get("due_phrase"),
                upd.get("quadrant"),
                upd.get("is_important"),
                upd.get("is_urgent_override"),
                upd.get("subtasks"),
            )
        ):
            continue
        ref = upd.get("target_proposal_id") or upd.get("target_task_id")
        upd_self_hint = " ".join(
            str(x)
            for x in (clean_upd_title, clean_upd_desc, clean_upd_org)
            if x
        )
        upd_hint = upd_self_hint if (_specific_task_tokens(upd_self_hint) or same_turn_create_props) else user_content
        target_task, target_prop = _resolve_target_ref(
            db,
            conv_id=conv_id,
            exclude_msg_id=user_msg_id,
            ref_or_id=ref,
            ref_map=aliases,
            hint_text=upd_hint,
            same_turn_create_props=same_turn_create_props,
        )
        rec_upd, sum_upd = _apply_task_field_and_matrix_updates(
            db,
            conv_id=conv_id,
            user_msg_id=user_msg_id,
            target_task=target_task,
            target_prop=target_prop,
            title=clean_upd_title,
            description=clean_upd_desc,
            counterparty=upd.get("counterparty"),
            organization_name=clean_upd_org,
            due_phrase=upd.get("due_phrase"),
            quadrant=upd.get("quadrant"),
            is_important=upd.get("is_important"),
            is_urgent_override=upd.get("is_urgent_override"),
            subtasks=upd.get("subtasks"),
            now=now,
            tz_name=tz_name,
        )
        recorded.extend(rec_upd)
        summaries.extend(sum_upd)

    if recorded:
        sse_broker.publish("context.updated", {"conversation_id": conv_id, "updates": summaries})
    return recorded, summaries


_WITHDRAW_GENERIC_RE = re.compile(
    r"\b(never\s*mind|nevermind|forget\s+(?:it|that)|cancel\s+(?:that|it)|drop\s+(?:that|it)|"
    r"don't\s+save\s+(?:that|it)|do\s+not\s+save\s+(?:that|it)|scratch\s+that|skip\s+that|discard\s+that|nvm)\b",
    re.IGNORECASE,
)
_WITHDRAW_TASK_RE = re.compile(
    r"\b(no\s+tasks?\s+(?:are\s+|is\s+)?(?:currently\s+)?due|nothing\s+(?:is\s+)?due|"
    r"(?:cancel|delete|remove|drop|scrap)\s+(?:the\s+|that\s+|this\s+)?(?:pending\s+)?task|"
    r"don't\s+(?:create|add|save)\s+(?:the\s+|that\s+|this\s+)?task|"
    r"task\s+.{0,40}\b(?:is\s+)?cancell?ed)\b",
    re.IGNORECASE,
)
_WITHDRAW_DOMAIN_HINTS: tuple[tuple[str, tuple[str, ...]], ...] = (
    (r"\b(reminder|reminders)\b", ("reminders.create", "reminders.update", "reminders.cancel")),
    (r"\b(task|tasks|commitment|commitments)\b", ("tasks.create", "commitments.create", "tasks.update", "tasks.move_quadrant")),
    (r"\b(expense|income|transaction|money|spent|paid|earned)\b", ("finance.record_transaction",)),
    (r"\b(goal|milestone|aspiration)\b", ("goals.create", "goals.update_status", "goals.update_milestone")),
    (r"\b(memory|memories|remember)\b", ("memory.add",)),
    (r"\b(rule|constitution)\b", ("constitution.propose_rule",)),
    (r"\b(opportunity|opportunities)\b", ("opportunities.create",)),
)
_CORRECTION_CUE_RE = re.compile(
    r"\b(actually|instead|sorry|i\s+meant|meant\s+to|change\s+(?:it|that)|make\s+it|update\s+(?:it|that)|rather|not\s+\d)\b",
    re.IGNORECASE,
)
_SUBTASK_HELP_PROMPT_RE = re.compile(
    r"\b(steps?|subtasks?|break\s*(?:it\s*)?down|help\s+(?:you\s+)?with\s+it|checklist|plan\s+it)\b",
    re.IGNORECASE,
)
_AFFIRMATIVE_HELP_RE = re.compile(
    r"^(?:yes|yeah|yep|yup|sure|ok|okay|please|go\s+ahead|sounds\s+good|do\s+that|help\s+me(?:\s+with\s+it)?|"
    r"break\s+it\s+down|suggest\s+steps|add\s+(?:the\s+)?steps|list\s+(?:the\s+)?steps)\b",
    re.IGNORECASE,
)


def _maybe_withdraw_pending_from_message(
    db: Session,
    *,
    conv_id: str,
    exclude_msg_id: str,
    content: str,
) -> list[str]:
    """Withdraw pending proposals in place if the user explicitly cancels/retracts them."""
    pending = (
        db.query(CommandProposal)
        .filter(
            CommandProposal.conversation_id == conv_id,
            CommandProposal.message_id != exclude_msg_id,
            CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
        )
        .order_by(CommandProposal.created_at.desc())
        .all()
    )
    if not pending:
        return []

    is_task_retract = bool(_WITHDRAW_TASK_RE.search(content))
    is_generic_retract = bool(_WITHDRAW_GENERIC_RE.search(content))
    if not (is_task_retract or is_generic_retract):
        return []

    matched_props: list[CommandProposal] = []
    if is_task_retract:
        task_cands = [
            p
            for p in pending
            if p.command_type in {"tasks.create", "commitments.create", "tasks.update", "tasks.move_quadrant"}
        ]
        if task_cands:
            best = _find_matching_pending_proposal(
                db,
                conv_id,
                command_types=("tasks.create", "commitments.create", "tasks.update", "tasks.move_quadrant"),
                text=content,
                exclude_msg_id=exclude_msg_id,
            )
            matched_props = [best] if best is not None else [task_cands[0]]
    else:
        for pat, cmd_types in _WITHDRAW_DOMAIN_HINTS:
            if re.search(pat, content, re.IGNORECASE):
                cand = _find_matching_pending_proposal(
                    db,
                    conv_id,
                    command_types=cmd_types,
                    text=content,
                    exclude_msg_id=exclude_msg_id,
                )
                if cand is not None:
                    matched_props.append(cand)
        if not matched_props:
            matched_props = [pending[0]]

    withdrawn_notes: list[str] = []
    for p in matched_props:
        _withdraw_pending_proposal(db, p, reason=f"Withdrawn in chat: {content.strip()[:120]}")
        label = str((p.arguments_json or {}).get("title") or (p.arguments_json or {}).get("statement") or p.command_type)
        withdrawn_notes.append(f"withdrew:{label}")
    return withdrawn_notes


def _extract_steps_from_text(text: str) -> list[str]:
    """Extract numbered or bulleted actionable steps from user text or assistant breakdown."""
    if not text:
        return []
    steps: list[str] = []
    for raw_line in text.splitlines():
        line = raw_line.strip()
        m = re.match(r"^(?:\d{1,2}[.)]\s+|[-*•]\s+|\[[ xX]?\]\s+)(.+)$", line)
        if not m:
            continue
        step = re.sub(r"\*\*(.+?)\*\*", r"\1", m.group(1)).strip().rstrip(";")
        if 3 <= len(step) <= 180:
            steps.append(step)
    if not steps:
        m_inline = re.search(r"\b(?:steps?|subtasks?)\s*:\s*(.+)$", text, re.IGNORECASE)
        if m_inline:
            for part in re.split(r"[;,]", m_inline.group(1)):
                s = part.strip().strip(".")
                if 3 <= len(s) <= 140:
                    steps.append(s)
    return steps[:8]


def _detect_subtask_help_request(
    content: str,
    prev_text: str | None,
    pending_task_props: list[CommandProposal],
) -> CommandProposal | None:
    """Return the pending task proposal if the user is asking/accepting help to break it into steps."""
    if not pending_task_props:
        return None
    low = content.strip().lower()
    explicit_req = bool(
        re.search(
            r"\b(help\s+me\s+(?:with\s+it|break\s+it\s+down|plan\s+it)|"
            r"break\s+(?:it|this|that)\s+down|add\s+subtasks?|create\s+subtasks?|suggest\s+steps)\b",
            low,
        )
    )
    prev_asked_steps = bool(prev_text and _SUBTASK_HELP_PROMPT_RE.search(prev_text))
    accepted_offer = bool(
        prev_asked_steps
        and (_AFFIRMATIVE_HELP_RE.search(low) or re.search(r"\b(help\s+me|break\s+it\s+down|steps?)\b", low))
    )
    if explicit_req or accepted_offer:
        return pending_task_props[0]
    return None


def _format_pending_drafts_context(db: Session, conv_id: str) -> str:
    pending = (
        db.query(CommandProposal)
        .filter(
            CommandProposal.conversation_id == conv_id,
            CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
        )
        .order_by(CommandProposal.created_at.desc())
        .limit(8)
        .all()
    )
    if not pending:
        return ""
    lines: list[str] = []
    for p in pending:
        a = p.arguments_json or {}
        label = a.get("title") or a.get("statement") or a.get("name") or a.get("description") or p.command_type
        extras: list[str] = [f"v{int(p.revision_count or 1)}"]
        if a.get("due_phrase"):
            extras.append(f"due: {a['due_phrase']}")
        if a.get("counterparty"):
            extras.append(f"with: {a['counterparty']}")
        subs = a.get("subtasks") or []
        if subs:
            extras.append(f"subtasks ({len(subs)}): " + "; ".join(str(s.get("title") or s) for s in subs[:5]))
        lines.append(f"- [{p.command_type}] {label} ({', '.join(extras)})")
    return "\nCurrent pending approval drafts in this chat:\n" + "\n".join(lines)


def _has_explicit_reminder_or_action_request(text: str) -> bool:
    return bool(
        re.search(
            r"\b(remind me|need a reminder|set a reminder|reminder\s+(?:for|to|at|tomorrow|today|on))\b",
            text,
            re.IGNORECASE,
        )
    )


def _is_planning_question(text: str) -> bool:
    if "?" in text:
        return True
    return bool(
        re.search(
            r"\b(what should i|what next|what do i do|help me plan|how should i|prioritize|suggest what|schedule my)\b",
            text,
            re.IGNORECASE,
        )
    )


def _should_skip_memory_candidate(
    mem: dict[str, Any],
    sync_out: dict[str, Any],
    task_proposals: list[CommandProposal],
) -> bool:
    """Filter out ephemeral one-off reminders/tasks and redundant person_org copies already synced."""
    cat = str(mem.get("category") or "")
    stmt = str(mem.get("statement") or "").strip()
    stmt_low = stmt.lower()
    if not stmt:
        return True

    # Skip meta-question/meta-chatter statements that aren't durable facts
    if re.match(r"^(?:the\s+)?user\s+(?:wants?\s+to\s+know|asked|is\s+asking|wondered|inquired)\b", stmt_low):
        return True

    # Never store one-off scheduled reminders/appointments/errands as durable memory
    if cat not in {"reflection", "behavior_note"}:
        has_ephemeral_cue = bool(
            re.search(
                r"\b(needs?\s+(?:to|a\s+reminder)|has\s+(?:to|a\s+task)|must|will\s+(?:talk|meet|call|go|send|submit)|reminder|remind|due\s+tomorrow|tomorrow\s+at|today\s+at)\b",
                stmt_low,
            )
        )
        has_time_or_action = bool(
            re.search(
                r"\b(talk|meet|call|go|send|submit|finish|reminder|task|tomorrow|today|\d{1,2}:\d{2}|\d{1,2}\s*(?:am|pm))\b",
                stmt_low,
            )
        )
        if has_ephemeral_cue and has_time_or_action:
            return True

    # Skip memory entries that duplicate an extracted task/reminder proposal in the same turn
    stmt_words = {w for w in re.findall(r"[a-z0-9]+", stmt_low) if len(w) >= 3 and w not in {"user", "will", "needs", "need"}}
    for tp in task_proposals:
        title = str((tp.arguments_json or {}).get("title") or "").lower()
        title_words = {w for w in re.findall(r"[a-z0-9]+", title) if len(w) >= 3}
        if title_words and len(stmt_words & title_words) >= max(2, int(len(title_words) * 0.6)):
            return True

    # Skip person_org memories that simply restate a person/org pair already saved by context_sync
    if cat == "person_org":
        for p in sync_out.get("people", []) or []:
            pname = str(p.get("name") or "").strip().lower()
            if not pname or pname not in stmt_low:
                continue
            org_name = str(p.get("organization_name") or "").strip().lower()
            role_tokens = [tok for tok in re.findall(r"[a-z0-9]+", str(p.get("role_or_relation") or "").lower()) if len(tok) >= 3]
            if (org_name and org_name in stmt_low) or any(tok in stmt_low for tok in role_tokens) or len(stmt_low.split()) <= 10:
                return True

    return False


_META_FEEDBACK_RE = re.compile(
    r"\b(?:never\s+assume|don'?t\s+assume|do\s+not\s+assume|stop\s+assuming|"
    r"always\s+ask\s+(?:me\s+)?for\s+clarification|when\s+did\s+i\s+say|"
    r"i\s+(?:never|didn'?t)\s+say|you\s+(?:assumed|hallucinated|invented|made\s+that\s+up))\b",
    re.IGNORECASE,
)


def _is_assistant_meta_feedback(text: str) -> bool:
    t = (text or "").strip()
    if not t:
        return False
    if _META_FEEDBACK_RE.search(t):
        return True
    low = t.lower()
    if low.startswith(("adjust", "stop guessing", "stop making")) and len(t.split()) <= 16:
        return True
    return False


_GROUNDING_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "club", "society",
    "university", "college", "company", "team", "task", "tasks", "event",
    "hackathon", "project", "projects", "item", "items", "user", "org",
    "organization", "wing", "heads", "president", "vice", "secretary",
    "advisor", "friend", "monday", "tuesday", "wednesday", "thursday",
    "friday", "saturday", "sunday", "january", "february", "march", "april",
    "may", "june", "july", "august", "september", "october", "november",
    "december", "tomorrow", "today", "tonight", "next", "week", "month",
    "morning", "evening", "afternoon", "schedule", "delegate", "eliminate",
    "important", "urgent", "plan", "planning", "prepare", "review", "update",
    "remind", "reminder", "remember", "complete", "finish", "share", "details",
}


def _build_grounded_corpus(db: Session, conv_id: str, current_content: str) -> str:
    parts: list[str] = [current_content or ""]
    msgs = (
        db.query(Message)
        .filter(Message.conversation_id == conv_id, Message.role == "user")
        .order_by(Message.created_at.desc())
        .limit(8)
        .all()
    )
    parts.extend(m.content or "" for m in msgs)
    for t in db.query(Task).filter(Task.status.in_(["open", "in_progress", "renegotiated"])).limit(20).all():
        parts.append(t.title or "")
    for o in db.query(Organization).limit(25).all():
        parts.append(o.name or "")
    for p in db.query(Person).limit(25).all():
        parts.append(p.name or "")
    for og in db.query(OngoingItem).limit(20).all():
        parts.append(og.name or "")
    return " \n ".join(parts)


def _is_grounded_in_corpus(name: str, corpus: str | None) -> bool:
    if not corpus or not name:
        return True
    corpus_low = corpus.lower()
    raw_low = name.strip().lower()
    if raw_low in corpus_low:
        return True
    toks = [w for w in re.findall(r"[a-z0-9]+", raw_low) if len(w) >= 2 and w not in _GROUNDING_STOPWORDS]
    if not toks:
        return raw_low in corpus_low
    return any(re.search(rf"\b{re.escape(tok)}\b", corpus_low) is not None for tok in toks)


def _has_ungrounded_proper_noun(text: str | None, corpus: str | None) -> bool:
    if not text or not corpus:
        return False
    corpus_low = corpus.lower()
    for sent in re.split(r"[.!?]+", text):
        tokens = re.findall(r"\b[A-Za-z][A-Za-z0-9']*\b", sent.strip())
        for tok in tokens:
            clean = tok.split("'")[0]
            low = clean.lower()
            if len(clean) < 3 or low in _GROUNDING_STOPWORDS or clean in _SKIP_CAPS:
                continue
            has_internal_cap = any(c.isupper() for c in clean[1:])
            is_title_case = clean[0].isupper() and any(c.islower() for c in clean[1:])
            if (has_internal_cap or is_title_case) and low not in corpus_low:
                # Ignore sentence-initial plain dictionary verbs/nouns unless internal CamelCase like CreateX
                if tok == tokens[0] and not has_internal_cap:
                    continue
                return True
    return False


_SKIP_CAPS = {"I", "OK", "AM", "PM", "AI", "OS", "TV", "PC"}
_ENTITY_CUE_RE = re.compile(
    r"\b(?:societ(?:y|ies)|clubs?|teams?|universit(?:y|ies)|colleges?|compan(?:y|ies)|labs?|"
    r"friends?|colleagues?|brothers?|sisters?|mom|dad|advisors?|mentors?|"
    r"president|secretar(?:y|ies)|secretory|vice|treasurer|lead|sir\s+\w+|dr\.?\s+\w+|"
    r"hackathons?|projects?|events?|courses?|assignments?|tasks?|due|tomorrow|deadlines?|meetings?|"
    r"both of them|all of them)\b",
    re.IGNORECASE,
)


def _has_entity_or_context_cues(text: str) -> bool:
    if _ENTITY_CUE_RE.search(text):
        return True
    for sent in re.split(r"[.!?]+", text):
        tokens = re.findall(r"\b[A-Za-z0-9']+\b", sent.strip())
        for tok in tokens[1:]:
            clean = tok.split("'")[0]
            if len(clean) >= 2 and clean[0].isupper() and clean not in _SKIP_CAPS and any(c.islower() for c in clean[1:]):
                return True
    return False


def _format_work_summary(elapsed_seconds: float, used_reasoning: bool) -> str:
    prefix = "Thought" if used_reasoning else "Worked"
    if elapsed_seconds < 1.0:
        return f"{prefix} for <1s"
    if elapsed_seconds < 60.0:
        secs = max(1, round(elapsed_seconds))
        return f"{prefix} for {secs} second" if secs == 1 else f"{prefix} for {secs} seconds"
    mins, rem = divmod(round(elapsed_seconds), 60)
    return f"{prefix} for {mins}m {rem}s"


_CLOSE_APP_VERB_RE = re.compile(
    r"\b(?:close|quit|exit|kill|terminate|shut\s+down|stop)\b",
    re.IGNORECASE,
)
_NON_APP_CLOSE_NOUN_RE = re.compile(
    r"\b(?:task|tasks|commitment|commitments|focus|timer|session|chat|conversation|goal|goals|tab|rule|reminder)\b",
    re.IGNORECASE,
)
_APP_PRONOUN_RE = re.compile(
    r"\b(?:it|that|this|that\s+app|this\s+app|the\s+app)\b",
    re.IGNORECASE,
)


_HEALTH_SIGNAL_RE = re.compile(
    r"\b(?:sick|ill|illness|unwell|fever|pain|ache|headache|migraine|nausea|cough|cold|flu|"
    r"healthy|healthier|health|fitness|fit|workout|worked\s+out|exercis\w*|sleep|slept|insomnia|"
    r"tired|exhausted|fatigued|recovering|recovery|injured|injury|"
    r"diet|nutrition|fruits?|vegetables?|fast\s+food|junk\s+food|fresh\s+(?:juice|food|stuff)|hydrat\w*|gym|cardio|jogging|running|"
    r"feet\s+tall|cm\s+tall|\d+\s*(?:kg|lbs?|pounds))\b",
    re.IGNORECASE,
)
_HEALTH_NEG_RE = re.compile(
    r"\b(?:sick|ill|illness|unwell|fever|pain|ache|headache|migraine|nausea|cough|cold|flu|"
    r"insomnia|exhausted|fatigued|injured|injury|struggling|terrible|awful|binged\s+(?:junk|fast)\s+food)\b",
    re.IGNORECASE,
)
_HEALTH_POS_RE = re.compile(
    r"\b(?:fairly\s+healthy|feel\s+healthy|feeling\s+(?:good|great|healthy|better|well|energetic)|"
    r"worked\s+out|exercised|good\s+sleep|slept\s+well|recovering\s+well|"
    r"eating\s+(?:more|better|clean|healthier|fruits?|vegetables?)|avoiding\s+(?:fast|junk)\s+food|"
    r"drinking\s+(?:more\s+water|fresh\s+(?:juice|stuff|water)))\b",
    re.IGNORECASE,
)


def _has_health_or_core_status_signal(text: str) -> bool:
    return bool(text and _HEALTH_SIGNAL_RE.search(text))


def _infer_deterministic_health_links(text: str) -> list[dict[str, str]]:
    if not _has_health_or_core_status_signal(text):
        return []
    # Negative outweighs positive if someone says "I used to feel healthy but now I feel sick"
    if _HEALTH_NEG_RE.search(text):
        return [{"core": "health", "signal": "negative"}]
    if _HEALTH_POS_RE.search(text):
        return [{"core": "health", "signal": "positive"}]
    return [{"core": "health", "signal": "unclear"}]


def _detect_and_apply_agent_preferences(db: Session, content: str) -> list[str]:
    text = (content or "").strip()
    if not text:
        return []
    low = text.lower()
    patch: dict[str, Any] = {}
    notes: list[str] = []

    _RESP_NOUN = r"(?:responses?|replies|answers?|explanations?|messages?|outputs?|coaching|length)"
    if (
        re.search(rf"\b(?:prefer|keep|want|give|make|be|stick)\b.{{0,24}}\b(?:short|brief|concise|terse)\b.{{0,20}}{_RESP_NOUN}", low)
        or re.search(rf"\b(?:short|brief|concise|terse)\s+{_RESP_NOUN}\b", low)
        or re.search(rf"{_RESP_NOUN}\b.{{0,20}}\b(?:short|brief|concise|terse)\b", low)
    ):
        patch["response_length"] = "short"
        notes.append("Agent preference: short responses")
    elif (
        re.search(rf"\b(?:prefer|want|give|make)\b.{{0,24}}\b(?:detailed|thorough|comprehensive|long)\b.{{0,20}}{_RESP_NOUN}", low)
        or re.search(rf"\b(?:detailed|thorough|comprehensive|long)\s+{_RESP_NOUN}\b", low)
        or re.search(rf"{_RESP_NOUN}\b.{{0,20}}\b(?:detailed|thorough|comprehensive|long)\b", low)
    ):
        patch["response_length"] = "detailed"
        notes.append("Agent preference: detailed responses")
    elif re.search(r"\b(?:balanced)\s+(?:responses?|replies|answers?)\b", low):
        patch["response_length"] = "balanced"
        notes.append("Agent preference: balanced responses")

    if re.search(r"\b(?:no|stop|without|don'?t)\b.{0,20}\b(?:references?|citations?|sources?)\b", low):
        patch["include_references"] = False
        notes.append("Agent preference: references disabled")
    elif re.search(
        r"\b(?:prefer|include|show|use|give|with|always|cite)\b.{0,24}\b(?:references?|citations?|sources?)\b",
        low,
    ):
        patch["include_references"] = True
        notes.append("Agent preference: include proper references")

    if re.search(r"\b(?:never|don'?t|do\s+not|stop)\s+assum", low) or re.search(
        r"\balways\s+ask\b.{0,24}\bclarif", low
    ):
        existing_prefs = identity_svc.get_agent_preferences(identity_svc.get_or_create_profile(db))
        custom_rules = list(existing_prefs.get("custom_rules", []))
        clarify_rule = "Never assume unstated details; always ask for clarification when unclear."
        if clarify_rule not in custom_rules:
            custom_rules.append(clarify_rule)
            patch["custom_rules"] = custom_rules
            notes.append("Agent preference: always ask for clarification instead of assuming")

    if patch:
        identity_svc.update_agent_preferences(db, patch, actor="user_chat")
        sse_broker.publish("profile.updated", {"preferences": patch})
    return notes


def _match_trusted_app_in_text(text: str, db: Session | None = None) -> TrustedAppEntry | None:
    if not text:
        return None
    entries = list_managed_apps(db) if db is not None else list(TRUSTED_APP_REGISTRY.values())
    for entry in entries:
        candidates = (entry.display_name, entry.app_id)
        for cand in candidates:
            if re.search(rf"\b{re.escape(cand)}\b", text, re.IGNORECASE):
                return entry
    return None


def _detect_app_close_request(
    content: str,
    recent_messages: list[Message],
    db: Session | None = None,
) -> tuple[bool, TrustedAppEntry | None, str | None]:
    """
    Detect explicit user commands to close an application in chat.
    Resolves either a named trusted/distraction app in `content`, an anaphoric pronoun ('Close it')
    referring to a recently discussed/intervened app, or an untrusted target name.
    """
    text = (content or "").strip()
    if not text or not _CLOSE_APP_VERB_RE.search(text):
        return False, None, None

    direct_match = _match_trusted_app_in_text(text, db=db)
    if direct_match is not None:
        return True, direct_match, direct_match.display_name

    # If user says "close task" / "stop focus" / "close chat", do not hijack as OS app control.
    if _NON_APP_CLOSE_NOUN_RE.search(text):
        return False, None, None

    if _APP_PRONOUN_RE.search(text):
        for msg in recent_messages:
            hist_match = _match_trusted_app_in_text(msg.content, db=db)
            if hist_match is not None:
                return True, hist_match, hist_match.display_name

    # Extract explicit target noun after the close verb (e.g., "close chrome", "kill systemd")
    m = re.search(
        r"\b(?:close|quit|exit|kill|terminate|shut\s+down|stop)\s+(?:the\s+|app\s+)?([A-Za-z0-9._-]+)",
        text,
        re.IGNORECASE,
    )
    if m:
        raw_target = m.group(1).strip().strip(".,!?\"'")
        if raw_target.lower() in {"it", "that", "this", "app", "application", "program", "software"}:
            for msg in recent_messages:
                hist_match = _match_trusted_app_in_text(msg.content, db=db)
                if hist_match is not None:
                    return True, hist_match, hist_match.display_name
            return True, None, None
        resolved = resolve_managed_app(db, raw_target) if db is not None else resolve_trusted_app(raw_target)
        if resolved is not None:
            return True, resolved, resolved.display_name
        return True, None, raw_target

    return False, None, None


_WORKSPACE_GUIDANCE: dict[str, str] = {
    "planning": (
        "Workspace: Planning Chat (dedicated to scheduling, deadlines, roadmaps, and trade-offs). "
        "Keep this workspace focused on planning; proactive reminders or alerts are handled separately in Daily Chat."
    ),
    "learning": (
        "Workspace: Learning Chat (dedicated to study, skill mastery, concepts, and practice). "
        "Keep this workspace focused on learning; proactive reminders or alerts are handled separately in Daily Chat."
    ),
    "working": (
        "Workspace: Working Chat (dedicated to active task execution, debugging, and shipping work). "
        "Keep this workspace focused on work execution; proactive reminders or alerts are handled separately in Daily Chat."
    ),
    "reflection": (
        "Workspace: Reflection Chat (dedicated to personal reflection, lessons learned, health, and journaling). "
        "Keep this workspace focused on reflection; proactive check-ins are handled separately in Daily Chat."
    ),
    "custom": (
        "Workspace: Custom Chat (focused topic workspace). "
        "Keep this workspace focused on the user's topic; proactive alerts are delivered in Daily Chat."
    ),
}

_WORKING_BLOCKER_RE = re.compile(
    r"\b(blocked|blocker|stuck|can't\s+proceed|cannot\s+proceed|hit\s+a\s+wall|waiting\s+on)\b",
    re.IGNORECASE,
)
_PLANNING_DEADLINE_RE = re.compile(
    r"\b(deadline|due\s+(?:today|tomorrow|tonight|soon|in\s+\d+\s*(?:hour|hr|day)s?)|urgent)\b",
    re.IGNORECASE,
)
_LEARNING_DIFFICULTY_RE = re.compile(
    r"\b(struggling|confused|don't\s+understand|do\s+not\s+understand|stuck\s+on|hard\s+time|can't\s+grasp|difficult)\b",
    re.IGNORECASE,
)
_LEARNING_PROGRESS_RE = re.compile(
    r"\b(finished|completed|mastered|breakthrough|understood|got\s+it|nailed)\b",
    re.IGNORECASE,
)
_REFLECTION_HEALTH_RE = re.compile(
    r"\b(burnout|burned\s+out|burnt\s+out|exhausted|overwhelmed|tired|fatigue|sick|insomnia|no\s+sleep|drained)\b",
    re.IGNORECASE,
)
_REFLECTION_ACCOUNTABILITY_RE = re.compile(
    r"\b(regret|procrastinat\w*|wasted|missed|failed|slipping|behind|disappointed|avoiding)\b",
    re.IGNORECASE,
)


def _evaluate_specialized_chat_proactive_followups(
    db: Session,
    *,
    conv: Conversation,
    user_msg: Message,
    content: str,
    proposals: list[CommandProposal],
    routed_intents: list[str],
    now: datetime,
    tz_name: str,
) -> None:
    """Detect cross-chat triggers in specialized workspaces and route interventions ONLY to Daily Chat."""
    if conv.kind not in chat_svc.PROACTIVE_WORKSPACE_KINDS:
        return
    app_settings = get_or_create_settings(db)
    if app_settings.monitoring_paused:
        return

    quiet_active = is_in_quiet_hours(now, app_settings.quiet_hours_start, app_settings.quiet_hours_end, tz_name)
    label = chat_svc.kind_label(conv.kind)
    base_source_ctx: dict[str, Any] = {
        "source_conversation_id": conv.id,
        "source_conversation_kind": conv.kind,
        "source_conversation_label": label,
        "source_conversation_title": conv.title,
        "source_message_id": user_msg.id,
        "source_excerpt": content[:180],
    }

    if conv.kind == "working":
        if _WORKING_BLOCKER_RE.search(content):
            chat_svc.record_continuity_signal(
                db, conv, signal_type="blocker", summary=content[:200], message_id=user_msg.id
            )
            intervention_svc.create_intervention(
                db,
                category="behavioral_observation",
                level=1,
                urgency="medium",
                message=(
                    f"From {label} ('{conv.title}'): you ran into a blocker ('{content[:90]}'). "
                    "Want to unpack it or adjust today's plan?"
                ),
                explanation=f"Blocker reported in {label} ('{conv.title}')",
                cooldown_key=f"cross_chat:{conv.id}:blocker",
                same_event=True,
                quiet_hours=quiet_active,
                source_context={**base_source_ctx, "reason": "Blocker reported in Working Chat"},
            )
        return

    if conv.kind == "planning":
        near_title: str | None = None
        for p in proposals:
            if p.command_type in {"tasks.create", "commitments.create"}:
                due_raw = (p.arguments_json or {}).get("due_at")
                if isinstance(due_raw, str):
                    try:
                        due_dt = ensure_utc(datetime.fromisoformat(due_raw))
                    except ValueError:
                        due_dt = None
                    if due_dt is not None and due_dt <= now + timedelta(hours=48):
                        near_title = str((p.arguments_json or {}).get("title") or content[:90])
                        break
        if near_title is None and _PLANNING_DEADLINE_RE.search(content):
            near_title = content.strip()[:90]
        if near_title:
            chat_svc.record_continuity_signal(
                db,
                conv,
                signal_type="deadline",
                summary=f"Deadline established: {near_title[:160]}",
                message_id=user_msg.id,
            )
            slug = re.sub(r"[^a-z0-9]+", "_", near_title.lower())[:32]
            intervention_svc.create_intervention(
                db,
                category="deadline",
                level=1,
                urgency="medium",
                message=(
                    f"From {label} ('{conv.title}'): '{near_title[:90]}' has a near-term deadline. "
                    "I'll track it here in Daily Chat."
                ),
                explanation=f"Near-term deadline established in {label} ('{conv.title}')",
                cooldown_key=f"cross_chat:{conv.id}:deadline:{slug}",
                same_event=True,
                quiet_hours=quiet_active,
                source_context={**base_source_ctx, "reason": "Near-term deadline established in Planning Chat"},
            )
        return

    if conv.kind == "learning":
        if _LEARNING_DIFFICULTY_RE.search(content):
            chat_svc.record_continuity_signal(
                db, conv, signal_type="learning_difficulty", summary=content[:200], message_id=user_msg.id
            )
            intervention_svc.create_intervention(
                db,
                category="goal_priority",
                level=1,
                urgency="low",
                message=(
                    f"From {label} ('{conv.title}'): you noted a difficulty ('{content[:90]}'). "
                    "Want to schedule a focused review block or break it down?"
                ),
                explanation=f"Learning difficulty identified in {label} ('{conv.title}')",
                cooldown_key=f"cross_chat:{conv.id}:learning_difficulty",
                same_event=True,
                quiet_hours=quiet_active,
                source_context={**base_source_ctx, "reason": "Learning difficulty identified in Learning Chat"},
            )
        elif _LEARNING_PROGRESS_RE.search(content):
            chat_svc.record_continuity_signal(
                db, conv, signal_type="learning_progress", summary=content[:200], message_id=user_msg.id
            )
        return

    if conv.kind == "reflection":
        if _REFLECTION_HEALTH_RE.search(content):
            chat_svc.record_continuity_signal(
                db, conv, signal_type="health_reflection", summary=content[:200], message_id=user_msg.id
            )
            intervention_svc.create_intervention(
                db,
                category="health_recovery",
                level=1,
                urgency="medium",
                message=(
                    f"From {label} ('{conv.title}'): you reflected on strain or fatigue. "
                    "Should we lighten today's commitments and protect recovery?"
                ),
                explanation=f"Recovery strain shared in {label} ('{conv.title}')",
                cooldown_key=f"cross_chat:{conv.id}:health_reflection",
                same_event=True,
                quiet_hours=quiet_active,
                source_context={**base_source_ctx, "reason": "Recovery strain shared in Reflection Chat"},
            )
        elif _REFLECTION_ACCOUNTABILITY_RE.search(content) or (
            any(i in routed_intents for i in ("reflection_request", "event_report")) and len(content.split()) >= 5
        ):
            chat_svc.record_continuity_signal(
                db, conv, signal_type="reflection_followup", summary=content[:200], message_id=user_msg.id
            )
            intervention_svc.create_intervention(
                db,
                category="behavioral_observation",
                level=1,
                urgency="low",
                message=(
                    f"From {label} ('{conv.title}'): following up on your reflection ('{content[:90]}'). "
                    "Want to turn this into a concrete next adjustment?"
                ),
                explanation=f"Reflection follow-up from {label} ('{conv.title}')",
                cooldown_key=f"cross_chat:{conv.id}:reflection_followup",
                same_event=True,
                quiet_hours=quiet_active,
                source_context={**base_source_ctx, "reason": "Reflection follow-up from Reflection Chat"},
            )


def _v2_groups_to_legacy_intents(
    routed_groups: list[str],
    accepted_commands: list[str],
    *,
    explicit_memory_request: bool,
    turn_kind: str,
    content: str,
) -> list[str]:
    """Map Stage 1+2 routing groups & extracted commands into canonical TurnPlanner intents."""
    intents: list[str] = []
    groups_set = set(routed_groups)

    def _add(label: str) -> None:
        if label not in intents:
            intents.append(label)

    if "SYSTEM" in groups_set or "os.close_app" in accepted_commands:
        _add("app_control_request")
    if "KNOWLEDGE_QUERY" in groups_set or turn_kind == "read_only_query":
        if _is_planning_question(content):
            _add("planning_help")
        else:
            _add("history_question")
    if "PRESENT" in groups_set or any(
        c.startswith(("tasks.", "reminders.", "commitments.", "ongoing.", "focus.")) for c in accepted_commands
    ):
        _add("task_or_commitment")
    if "FUTURE" in groups_set or any(c.startswith("goals.") for c in accepted_commands):
        _add("goal")
    if "FINANCE" in groups_set or any(c.startswith("finance.") for c in accepted_commands):
        _add("transaction")
    if "CORES" in groups_set or any(c.startswith("cores.") for c in accepted_commands):
        _add("event_report")
    if "RULES" in groups_set or "constitution.propose_rule" in accepted_commands:
        _add("constitution_change")
    if "OPPORTUNITIES" in groups_set or any(c.startswith("opportunities.") for c in accepted_commands):
        _add("opportunity")
    if "PAST" in groups_set or any(c.startswith("history.") for c in accepted_commands):
        _add("past_record")
    if "SELF" in groups_set or "RELATIONSHIPS" in groups_set or any(
        c in {"profile.update", "personality.add", "relationships.upsert_person", "relationships.upsert_organization"}
        for c in accepted_commands
    ):
        _add("profile_update")
    if explicit_memory_request or "memory.add" in accepted_commands:
        _add("memory_management")
    if not intents:
        _add("general_chat")
    return intents


def _materialize_v2_candidates(
    db: Session,
    *,
    conv_id: str,
    user_msg_id: str,
    content: str,
    accepted: list[Any],
    proposals: list[CommandProposal],
    context_sync_summaries: list[str],
    handled_task_fastpath: bool,
    direct_calibration: dict[str, Any] | None,
    skip_core_evidence: bool,
    now: datetime,
    tz_name: str,
) -> bool:
    """
    Materialize ValidatedCandidate items from Stage 2 extraction into the canonical
    CommandProposal registry, preserving live updates, clarifications, and approval rules.
    Returns True if any explicit app_control (`os.close_app`) candidate was present.
    """
    saw_app_control = False
    touched_proposal_ids: set[str] = set()
    for cand in accepted:
        cmd = cand.command_type
        args = dict(cand.command_args)
        if cmd == "os.close_app":
            saw_app_control = True
            continue
        if cmd == "agent_preferences.update":
            patch = dict(args)
            if "custom_rules" in patch:
                existing_prefs = identity_svc.get_agent_preferences(identity_svc.get_or_create_profile(db))
                patch["custom_rules"] = _merge_str_lists_unique(existing_prefs.get("custom_rules"), patch["custom_rules"])
            if patch:
                identity_svc.update_agent_preferences(db, patch, actor="user_chat")
                sse_broker.publish("profile.updated", {"preferences": patch})
                context_sync_summaries.append("Updated agent communication preferences")
            continue
        if cmd in {"tasks.move_quadrant", "tasks.update"} and handled_task_fastpath:
            continue
        if cmd == "cores.calibrate" and direct_calibration is not None:
            continue
        if cmd == "cores.record_evidence" and skip_core_evidence:
            continue

        if cmd in {"reminders.update", "reminders.cancel"} and args.get("proposal_id"):
            target_prop = db.query(CommandProposal).filter(CommandProposal.id == args["proposal_id"]).first()
            if target_prop is not None and target_prop.status in {"pending_approval", "needs_clarification"}:
                if cmd == "reminders.cancel":
                    _withdraw_pending_proposal(db, target_prop, reason=f"Withdrawn in chat: {content.strip()[:120]}")
                    context_sync_summaries.append(f"Withdrew pending reminder '{(target_prop.arguments_json or {}).get('title') or ''}'")
                    continue
                merged_args = {
                    **dict(target_prop.arguments_json or {}),
                    **{k: v for k, v in args.items() if k not in {"proposal_id", "reminder_id"} and v not in (None, "", [])},
                }
                missing_r = find_missing_slots(target_prop.command_type, merged_args)
                new_status = "needs_clarification" if missing_r else "pending_approval"
                _mutate_pending_proposal_in_place(
                    db,
                    target_prop,
                    merged_args,
                    change_summary="Updated pending Set Reminder",
                    new_status=new_status,
                )
                _add_unique_proposal(proposals, target_prop)
                context_sync_summaries.append("Updated pending reminder")
                continue

        if cmd in {"tasks.update", "tasks.move_quadrant"}:
            target_task = db.query(Task).filter(Task.id == args["task_id"]).first() if args.get("task_id") else None
            target_prop = db.query(CommandProposal).filter(CommandProposal.id == args["proposal_id"]).first() if args.get("proposal_id") else None
            fast_props, fast_sums = _apply_task_field_and_matrix_updates(
                db,
                conv_id=conv_id,
                user_msg_id=user_msg_id,
                target_task=target_task,
                target_prop=target_prop,
                title=args.get("title"),
                description=args.get("description"),
                counterparty=args.get("counterparty"),
                organization_name=args.get("organization_name"),
                due_phrase=args.get("due_phrase"),
                quadrant=args.get("quadrant"),
                is_important=args.get("is_important"),
                is_urgent_override=args.get("is_urgent_override"),
                subtasks=args.get("subtasks"),
                now=now,
                tz_name=tz_name,
            )
            for fp in fast_props:
                _add_unique_proposal(proposals, fp)
            context_sync_summaries.extend(fast_sums)
            continue

        spec = ACTION_REGISTRY.get(cmd)
        rationale = f"Semantic v2 ({cand.grounding_mode}): {cand.evidence[:110]}"
        if spec is not None and spec.live_update_key:
            match_val = str(
                args.get(spec.live_update_key)
                or args.get("title")
                or args.get("name")
                or args.get("statement")
                or args.get("summary")
                or content
            )
            prop = _upsert_or_create_live_proposal(
                db,
                conv_id=conv_id,
                user_msg_id=user_msg_id,
                command_type=cmd,
                arguments=args,
                match_text=match_val,
                rationale=rationale,
                change_summary=f"Updated pending {spec.label}",
                needs_clarification_override=cand.needs_clarification,
                exclude_proposal_ids=touched_proposal_ids,
            )
        else:
            prop = _create_proposal(
                db,
                conv_id,
                user_msg_id,
                cmd,
                args,
                cand.needs_clarification,
                rationale,
            )
        touched_proposal_ids.add(prop.id)
        _add_unique_proposal(proposals, prop)
    return saw_app_control


_REF_TAG_RE = re.compile(
    r"`?\[\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*:\s*([^\]\n]+?)\s*\]`?",
    re.IGNORECASE,
)
_DOUBLE_BACKTICK_TAG_RE = re.compile(
    r"``\s*`\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*([^`\n]+?)\s*`\s*``",
    re.IGNORECASE,
)
_CHEVRON_TAG_RE = re.compile(
    r"`+\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*([^`\n]+?)\s*`+",
    re.IGNORECASE,
)


_CORE_BOARD_CUE_RE = re.compile(
    r"\b(?:cores?|scores?|points?|health|honor|credibility|discipline|wisdom|mastery|relationships?|"
    r"financial(?:\s+responsibility)?|habits?|progress|review|fatigue|sleep|diet|food|snack|eat(?:ing)?)\b",
    re.IGNORECASE,
)


def _normalize_reference_tags(text: str) -> str:
    """Normalize `[Core: Discipline]` and malformed backtick chevron tags into clean `` `Core > Discipline` ``."""

    def _repl(match: re.Match[str]) -> str:
        kind = match.group(1).strip().title()
        label = " ".join(match.group(2).split())
        return f"`{kind} > {label}`"

    out = _REF_TAG_RE.sub(_repl, text or "")
    out = _DOUBLE_BACKTICK_TAG_RE.sub(_repl, out)
    out = _CHEVRON_TAG_RE.sub(_repl, out)
    return out


_ANY_CHEVRON_TAG_RE = re.compile(
    r"`\s*(Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*([^`\n]+?)\s*`",
    re.IGNORECASE,
)
_TRAILING_TAG_RE = re.compile(
    r"(?<=[.?!])\s*`\s*(?:Core|Rule|Memory|Task|Reminder|Goal|Person|Organization|Opportunity|Decision)\s*>\s*[^`\n]+?\s*`\s*$",
    re.IGNORECASE,
)


def _prune_reference_tags(text: str, ref_lines: list[str]) -> str:
    """Keep only reference tags that point at something really offered to the model this turn.

    Small models copy the prompt's example tags (e.g. a rule the user never made) and tack tags onto the end of a reply.
    A tag that was not in `ref_lines` is replaced by its plain label (mid-sentence) or dropped (at the end); a stray tag after
    the final sentence is dropped too."""
    allowed = {(m.group(1).lower(), " ".join(m.group(2).split()).lower()) for line in ref_lines for m in [_ANY_CHEVRON_TAG_RE.match(line)] if m}

    def _repl(m: re.Match[str]) -> str:
        key = (m.group(1).lower(), " ".join(m.group(2).split()).lower())
        if key in allowed:
            return m.group(0)
        tail = m.string[m.end():].strip()
        head = m.string[: m.start()].rstrip()
        if not tail or (head and head[-1] in ".?!:;"):
            return ""  # a dangling tag, not part of a sentence
        return m.group(2).strip()

    out = _ANY_CHEVRON_TAG_RE.sub(_repl, text or "")
    out = _TRAILING_TAG_RE.sub("", out)
    return re.sub(r"[ \t]+(\n|$)", r"\1", out).strip()


async def handle_chat_message(
    db: Session,
    *,
    content: str,
    conversation_id: str | None = None,
    kind: str | None = None,
    title: str | None = None,
    provider: ModelProvider | None = None,
    channel: str = "text",
) -> dict[str, Any]:
    """
    Process a user message across all Pacteus intents:
    1. Persist user message & emit domain event.
    2. Route intents with small-LLM capability.
    3. Run scoped extractors & deterministic parsers.
    4. Create validated CommandProposals (auto-execute only when explicitly granted & unambiguous).
    5. Retrieve structured/memory context for history & planning queries.
    6. Degrade gracefully if LLM endpoint is unavailable.

    With `chat_engine = agent` (the default) the turn is handled by the agent loop instead (app/agent/core/chat.py);
    this pipeline remains as `chat_engine = legacy`.
    """
    if (settings.chat_engine or "agent").strip().lower() == "agent":
        from app.agent.core.chat import handle_turn

        return await handle_turn(db, content=content, conversation_id=conversation_id, kind=kind, title=title, provider=provider, channel=channel)
    conv = get_or_create_conversation(db, conversation_id, kind=kind, title=title)
    now_lock_check = utc_now()
    if chat_svc.is_daily_conversation_locked(db, conv, now_utc=now_lock_check):
        today_str = chat_svc.get_local_date_str(db, now_utc=now_lock_check)
        raise chat_svc.DailyChatLockedError(
            f"Daily Chat for {conv.daily_date or 'a previous day'} is closed because that day has ended. "
            f"Continue in today's Daily Chat ({today_str})."
        )
    is_protected_conv = bool(conv.is_protected or conv.kind in chat_svc.PROTECTED_KINDS)
    default_titles = {"Pacteus Chat", chat_svc.kind_label(conv.kind)}
    if conv.title in default_titles and not is_protected_conv and content.strip():
        conv.title = content.strip()[:48]
    user_msg = Message(
        conversation_id=conv.id,
        role="user",
        message_type="user",
        content=content,
        metadata_json={"conversation_kind": conv.kind},
    )
    db.add(user_msg)
    conv.updated_at = utc_now()
    db.flush()
    if conv.kind == chat_svc.DAILY_KIND:
        from app.infrastructure.models import Intervention

        greeting_ivs = (
            db.query(Intervention)
            .filter(
                Intervention.category == "daily_greeting",
                Intervention.lifecycle_state.in_(["active", "updated", "pending"]),
            )
            .all()
        )
        for giv in greeting_ivs:
            giv.lifecycle_state = "resolved"
            giv.resolution_reason = "user_response"
            giv.resolved_at = utc_now()
        db.flush()

    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="conversation.message_received",
            source="user",
            subject_id=user_msg.id,
            payload={"conversation_id": conv.id, "conversation_kind": conv.kind},
        ),
    )

    profile = identity_svc.get_or_create_profile(db)
    tz_name = profile.timezone or settings.default_timezone
    default_currency = profile.default_currency or settings.default_currency
    now = utc_now()
    llm = provider or get_default_provider()

    companion_eval: dict[str, Any] = {"directive": "", "unresolved_intervention": None}
    engagement_directive = ""
    if conv.kind == chat_svc.DAILY_KIND:
        from app.companion import engagement as engagement_mgr
        from app.companion import response_eval

        companion_eval = await response_eval.evaluate_turn_obligations(
            db,
            conversation_id=conv.id,
            user_text=content,
            user_message_id=user_msg.id,
            provider=llm,
        )
        engagement_directive = engagement_mgr.handle_daily_chat_engagement_signals(
            db,
            conversation_id=conv.id,
            user_text=content,
            now_utc=now,
        )
        if engagement_directive:
            companion_eval["directive"] = (
                (companion_eval.get("directive") or "") + "\n" + engagement_directive
            ).strip()

    recent_conv_msgs = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id, Message.id != user_msg.id)
        .order_by(Message.created_at.desc())
        .limit(6)
        .all()
    )
    prev_assistant = next((m for m in recent_conv_msgs if m.role == "assistant"), None)
    prev_text = prev_assistant.content if prev_assistant else None
    is_explicit_close, close_entry, raw_close_target = _detect_app_close_request(content, recent_conv_msgs, db=db)
    is_pure_app_control = False
    pref_notes = _detect_and_apply_agent_preferences(db, content)
    is_meta_feedback = _is_assistant_meta_feedback(content)
    is_self_query = memory_svc.is_self_knowledge_query(content)
    unsub_claim = detect_unsubstantiated_core_claim(content, prev_text)
    direct_calibration = _detect_direct_core_calibration(content)
    grounded_corpus = _build_grounded_corpus(db, conv.id, content)

    from app.agent.providers.openai_compat import should_use_thinking

    turn_t0 = time.perf_counter()
    work_steps: list[dict[str, Any]] = []
    reasoning_chunks: list[str] = []
    step_starts: dict[str, float] = {}

    def _publish_progress(status: str, label: str | None = None, *, thinking: bool = False) -> None:
        sse_broker.publish(
            "chat.progress",
            {
                "conversation_id": conv.id,
                "status": status,
                "current_label": label,
                "is_thinking": thinking,
                "elapsed_seconds": round(time.perf_counter() - turn_t0, 1),
                "steps": list(work_steps),
            },
        )

    def start_step(step_id: str, label: str, *, thinking: bool = False) -> None:
        step_starts[step_id] = time.perf_counter()
        work_steps.append(
            {
                "id": step_id,
                "label": label,
                "status": "running",
                "thinking": thinking,
                "duration_seconds": None,
                "detail": None,
            }
        )
        _publish_progress("running", label, thinking=thinking)

    def finish_step(step_id: str, *, detail: str | None = None) -> None:
        t_start = step_starts.pop(step_id, time.perf_counter())
        dur = max(0.0, round(time.perf_counter() - t_start, 2))
        for st in reversed(work_steps):
            if st["id"] == step_id:
                st["status"] = "done"
                st["duration_seconds"] = dur
                if detail:
                    st["detail"] = detail
                break
        _publish_progress("running", None, thinking=False)

    def _finalize_running_steps() -> None:
        for st in work_steps:
            if st["status"] == "running":
                t_start = step_starts.pop(st["id"], turn_t0)
                st["status"] = "done"
                st["duration_seconds"] = max(0.0, round(time.perf_counter() - t_start, 2))

    proposals: list[CommandProposal] = []
    clarifications: list[str] = []
    extra_replies: list[str] = []
    context_sync_summaries: list[str] = list(pref_notes)
    routed_intents: list[str] = []
    routing_needs_clarification = False
    llm_offline = False
    llm_offline_reason = ""
    semantic_mode = (settings.semantic_pipeline_mode or "shadow").strip().lower()
    if semantic_mode not in {"legacy", "shadow", "v2"}:
        semantic_mode = "shadow"
    semantic_v2_handled = False
    semantic_telemetry: dict[str, Any] = {"pipeline_mode": semantic_mode}
    semantic_shadow_summary: dict[str, Any] | None = None

    try:
        fast_pure_close = (
            is_explicit_close
            and (close_entry is not None or raw_close_target is not None)
            and len(content.split()) <= 12
            and not _has_explicit_reminder_or_action_request(content)
            and not re.search(r"\b(spent|paid|rupees|dollars|goal|habit|constitution|rule)\b", content, re.I)
        )
        if fast_pure_close:
            routed_intents = ["app_control_request"]
            routing_needs_clarification = False
            is_pure_app_control = True
        elif semantic_mode == "v2":
            semantic_v2_handled = True
        else:
            start_step("intent_routing", "Understanding your message")
            routing = await _run_capability(
                db,
                llm,
                "intent_routing",
                {"message": content},
                {"pending_assistant_question": prev_text},
                reasoning_sink=reasoning_chunks,
            )
            routed_intents = list(routing.get("intents", []))
            routing_needs_clarification = bool(routing.get("needs_clarification"))
            if _has_explicit_reminder_or_action_request(content) and "task_or_commitment" not in routed_intents:
                routed_intents.append("task_or_commitment")
            if is_explicit_close:
                if "app_control_request" not in routed_intents:
                    routed_intents.append("app_control_request")
                # Pure close commands like "Close it" or "Please close spotify. It is trapping me" shouldn't create tasks/memories
                if len(content.split()) <= 12:
                    routed_intents = [
                        i
                        for i in routed_intents
                        if i not in {"task_or_commitment", "memory_management", "general_chat", "assistant_reply", "needs_clarification"}
                    ]
                    if "app_control_request" not in routed_intents:
                        routed_intents.append("app_control_request")
                    routing_needs_clarification = False
            is_pure_app_control = "app_control_request" in routed_intents and not any(
                i in routed_intents
                for i in (
                    "task_or_commitment",
                    "transaction",
                    "goal",
                    "event_report",
                    "constitution_change",
                    "planning_help",
                    "history_question",
                    "opportunity",
                    "reflection_request",
                    "memory_management",
                )
            )
            finish_step("intent_routing", detail=", ".join(routed_intents) or None)

        open_task_entries, pending_prop_entries, task_ref_map = _build_task_alias_state(
            db, conv.id, exclude_msg_id=user_msg.id
        )
        recent_turn_msgs = (
            db.query(Message)
            .filter(Message.conversation_id == conv.id, Message.id != user_msg.id)
            .order_by(Message.created_at.desc())
            .limit(4)
            .all()
        )
        recent_hist_ctx = [
            {
                "role": m.role,
                "at": format_message_timestamp(m.created_at, now, tz_name),
                "content": m.content[:1600],
            }
            for m in reversed(recent_turn_msgs)
        ]

        withdrawn_notes = (
            []
            if is_pure_app_control
            else _maybe_withdraw_pending_from_message(
                db, conv_id=conv.id, exclude_msg_id=user_msg.id, content=content
            )
        )
        handled_withdrawal = bool(withdrawn_notes)
        if withdrawn_notes:
            context_sync_summaries.extend(withdrawn_notes)
            extra_replies.append(
                "Withdrew the pending proposal (" + ", ".join(n.split(":", 1)[1] for n in withdrawn_notes) + ")."
            )
            open_task_entries, pending_prop_entries, task_ref_map = _build_task_alias_state(
                db, conv.id, exclude_msg_id=user_msg.id
            )

        matrix_move = _parse_matrix_move_command(content)
        deadline_followup = _parse_pure_deadline_followup(content, now, tz_name)
        handled_task_fastpath = handled_withdrawal

        if not handled_withdrawal and matrix_move is not None and (open_task_entries or pending_prop_entries) and not _has_explicit_reminder_or_action_request(content):
            start_step("task_fastpath", "Updating task & matrix")
            quad, imp, urg = matrix_move
            target_task, target_prop = None, None
            from_m = re.search(r"\bfrom\s+['\"]?(eliminate|schedule|delegate|do\s+now)['\"]?", content.lower())
            if from_m and open_task_entries:
                from_q = from_m.group(1).replace(" ", "_")
                matching_q = [e for e in open_task_entries if e["quadrant"] == from_q]
                if matching_q:
                    # Prefer task matching previous turn discussion if multiple are in that quadrant
                    hist_blob = " ".join(m["content"].lower() for m in recent_hist_ctx[-2:])
                    best_e = max(
                        matching_q,
                        key=lambda e: sum(
                            1 for w in re.findall(r"[a-z0-9]+", str(e["title"]).lower())
                            if len(w) >= 4 and w in hist_blob
                        ),
                    )
                    target_task = db.query(Task).filter(Task.id == best_e["id"]).first()
            if target_task is None:
                target_task, target_prop = _resolve_target_ref(
                    db, conv_id=conv.id, exclude_msg_id=user_msg.id, ref_or_id=None, ref_map=task_ref_map
                )
            fast_props, fast_sums = _apply_task_field_and_matrix_updates(
                db,
                conv_id=conv.id,
                user_msg_id=user_msg.id,
                target_task=target_task,
                target_prop=target_prop,
                quadrant=quad,
                is_important=imp,
                is_urgent_override=urg,
                now=now,
                tz_name=tz_name,
            )
            if fast_props:
                for fp in fast_props:
                    _add_unique_proposal(proposals, fp)
                context_sync_summaries.extend(fast_sums)
            if target_task is not None or target_prop is not None:
                handled_task_fastpath = True
            finish_step("task_fastpath", detail=f"{len(fast_props)} update(s)" if fast_props else "Already in target quadrant")

        elif not handled_withdrawal and deadline_followup is not None and (open_task_entries or pending_prop_entries):
            start_step("task_fastpath", "Updating task deadline")
            phrase_str, _due_dt = deadline_followup
            target_task, target_prop = _resolve_target_ref(
                db, conv_id=conv.id, exclude_msg_id=user_msg.id, ref_or_id=None, ref_map=task_ref_map
            )
            fast_props, fast_sums = _apply_task_field_and_matrix_updates(
                db,
                conv_id=conv.id,
                user_msg_id=user_msg.id,
                target_task=target_task,
                target_prop=target_prop,
                due_phrase=phrase_str,
                now=now,
                tz_name=tz_name,
            )
            if fast_props:
                for fp in fast_props:
                    _add_unique_proposal(proposals, fp)
                context_sync_summaries.extend(fast_sums)
            if target_task is not None or target_prop is not None:
                handled_task_fastpath = True
            finish_step("task_fastpath", detail=f"{len(fast_props)} update(s)" if fast_props else "Deadline already matches")

        task_proposals_this_turn: list[CommandProposal] = []
        if semantic_v2_handled and not fast_pure_close:
            if is_meta_feedback:
                routed_intents = ["general_chat"]
                routing_needs_clarification = False
            else:
                from app.semantic.extraction.orchestrator import run_semantic_pipeline

                start_step("semantic_v2", "Understanding & validating intent")
                sem_res = await run_semantic_pipeline(
                    db,
                    llm,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    user_message=content,
                    recent_messages=recent_hist_ctx,
                    pending_assistant_question=prev_text,
                    tz_name=tz_name,
                    default_currency=default_currency,
                    now=now,
                    reasoning_sink=reasoning_chunks,
                )
                semantic_telemetry.update(sem_res.telemetry)
                accepted_cands = sem_res.extraction_outcome.accepted if sem_res.extraction_outcome else []
                v2_skip_core_evidence = (
                    is_meta_feedback
                    or unsub_claim[0]
                    or (direct_calibration is not None)
                    or (content.strip().endswith("?") and not _has_health_or_core_status_signal(content))
                )
                saw_app_ctrl = _materialize_v2_candidates(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    content=content,
                    accepted=accepted_cands,
                    proposals=proposals,
                    context_sync_summaries=context_sync_summaries,
                    handled_task_fastpath=handled_task_fastpath,
                    direct_calibration=direct_calibration,
                    skip_core_evidence=v2_skip_core_evidence,
                    now=now,
                    tz_name=tz_name,
                )
                routed_intents = _v2_groups_to_legacy_intents(
                    sem_res.routed_groups,
                    [a.command_type for a in accepted_cands],
                    explicit_memory_request=sem_res.router_output.explicit_memory_request,
                    turn_kind=sem_res.router_output.turn_kind,
                    content=content,
                )
                if (is_explicit_close or saw_app_ctrl) and "app_control_request" not in routed_intents:
                    routed_intents.append("app_control_request")
                is_pure_app_control = "app_control_request" in routed_intents and not any(
                    a.command_type != "os.close_app" for a in accepted_cands
                ) and "KNOWLEDGE_QUERY" not in sem_res.routed_groups
                routing_needs_clarification = bool(
                    sem_res.router_output.needs_clarification or sem_res.decision == "CLARIFY"
                )
                if sem_res.decision == "CLARIFY" and sem_res.extraction_outcome and sem_res.extraction_outcome.clarification_question and not proposals:
                    clarifications.append(sem_res.extraction_outcome.clarification_question)
                finish_step("semantic_v2", detail=", ".join(sem_res.routed_groups) or sem_res.decision)

        # AI Smart Hybrid Activity & Trajectory Auto-Detector:
        # Automatically detects on-goal progress, drift/distractions, and subgoal completions from natural chat
        # (English, Urdu, Roman Urdu), auto-logs to Activity History (updating Trajectory live!), and marks
        # completed subgoals as probable_complete with a 1-click verification proposal.
        if not is_meta_feedback:
            try:
                from app.goals.chat_activity_detector import auto_detect_and_apply_chat_activity

                auto_act = await auto_detect_and_apply_chat_activity(db, llm, content)
                if auto_act is not None and auto_act.subgoal_marked_probable and auto_act.subgoal_id:
                    _add_unique_proposal(
                        proposals,
                        _upsert_or_create_live_proposal(
                            db,
                            conv_id=conv.id,
                            user_msg_id=user_msg.id,
                            command_type="goals.update_milestone",
                            arguments={
                                "milestone_id": auto_act.subgoal_id,
                                "title": auto_act.subgoal_title or "Subgoal",
                                "verification_status": "verified_complete",
                            },
                            rationale=(
                                f"I auto-logged '{auto_act.title}' ({auto_act.duration_minutes}m) to your Activity History & Trajectory "
                                f"and marked subgoal '{auto_act.subgoal_title}' as In Progress (probable complete). Approve to verify it 100% complete?"
                            ),
                            evidence=content[:180],
                        ),
                    )
            except Exception as _act_exc:
                logger.debug("Chat activity auto-detector skipped: %s", _act_exc)

        if not semantic_v2_handled and "task_or_commitment" in routed_intents and not handled_task_fastpath and not is_meta_feedback:
            commit_ctx: dict[str, Any] = {}
            if prev_text:
                commit_ctx["previous_assistant_message"] = prev_text
            if open_task_entries:
                commit_ctx["open_tasks"] = open_task_entries
            if pending_prop_entries:
                commit_ctx["pending_proposals"] = pending_prop_entries
            if recent_hist_ctx:
                commit_ctx["recent_history"] = recent_hist_ctx
            start_step("commitment_extraction", "Extracting tasks & commitments")
            ext = await _run_capability(
                db,
                llm,
                "commitment_extraction",
                {"message": content},
                commit_ctx,
                reasoning_sink=reasoning_chunks,
            )
            finish_step("commitment_extraction", detail=f"{len(ext.get('items', []))} item(s)" if ext.get("items") else None)
            for item in ext.get("items", []):
                due_phrase = item.get("due_phrase")
                resolved = resolve_date_phrase(due_phrase, now, tz_name) if due_phrase else None
                kind = item["kind"]

                if kind in {"task_update", "move_quadrant"}:
                    ref_or_id = item.get("target_ref")
                    hint_for_item = f"{item.get('description') or ''} {content}"
                    matched_pending = (
                        _find_matching_pending_proposal(
                            db,
                            conv.id,
                            command_types=("tasks.create", "commitments.create"),
                            text=hint_for_item,
                            exclude_msg_id=user_msg.id,
                        )
                        if not ref_or_id
                        else None
                    )
                    if matched_pending is not None:
                        target_task, target_prop = None, matched_pending
                    else:
                        matched_by_title = (
                            _find_matching_open_task(db, item["description"])
                            if not ref_or_id and item.get("description")
                            else None
                        )
                        if matched_by_title is not None:
                            target_task, target_prop = matched_by_title, None
                        else:
                            target_task, target_prop = _resolve_target_ref(
                                db,
                                conv_id=conv.id,
                                exclude_msg_id=user_msg.id,
                                ref_or_id=ref_or_id,
                                ref_map=task_ref_map,
                                hint_text=hint_for_item,
                            )
                    upd_title = None if (kind == "move_quadrant" or _has_ungrounded_proper_noun(item.get("description"), grounded_corpus)) else item.get("description")
                    upd_props, upd_sums = _apply_task_field_and_matrix_updates(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        target_task=target_task,
                        target_prop=target_prop,
                        title=upd_title,
                        counterparty=item.get("counterparty"),
                        due_phrase=due_phrase,
                        quadrant=item.get("quadrant"),
                        is_important=item.get("is_important"),
                        now=now,
                        tz_name=tz_name,
                    )
                    for up in upd_props:
                        _add_unique_proposal(proposals, up)
                    context_sync_summaries.extend(upd_sums)
                    continue

                if kind == "consideration" and _is_speculative_remark(content):
                    continue
                if _is_meta_task_title(item.get("description")):
                    continue
                if kind in {"commitment", "intention", "consideration"} and _has_ungrounded_proper_noun(
                    item.get("description"), grounded_corpus
                ):
                    continue

                needs_clar = (
                    bool(item.get("needs_clarification"))
                    or kind == "consideration"
                    or (due_phrase is not None and resolved is not None and resolved.is_ambiguous)
                )

                if kind in {"completion_report", "renegotiation", "cancellation"}:
                    matched_task: Task | None = None
                    matched_prop: CommandProposal | None = None
                    if item.get("target_ref"):
                        matched_task, matched_prop = _resolve_target_ref(
                            db,
                            conv_id=conv.id,
                            exclude_msg_id=user_msg.id,
                            ref_or_id=item.get("target_ref"),
                            ref_map=task_ref_map,
                        )
                    if matched_task is None and matched_prop is None:
                        matched_prop = _find_matching_pending_proposal(
                            db,
                            conv.id,
                            command_types=("tasks.create", "commitments.create", "tasks.update", "tasks.move_quadrant"),
                            text=item["description"],
                            exclude_msg_id=user_msg.id,
                        )
                        if matched_prop is None:
                            matched_task = _find_matching_open_task(db, item["description"])

                    if matched_prop is not None and matched_prop.status in {"pending_approval", "needs_clarification"}:
                        if kind == "cancellation":
                            _withdraw_pending_proposal(
                                db,
                                matched_prop,
                                reason=f"Withdrawn in chat: {item['description'][:120]}",
                            )
                            title_lbl = str((matched_prop.arguments_json or {}).get("title") or "task")
                            context_sync_summaries.append(f"withdrew:{title_lbl}")
                            extra_replies.append(f"Withdrew the pending '{title_lbl}' proposal.")
                        elif kind == "renegotiation":
                            upd_props, upd_sums = _apply_task_field_and_matrix_updates(
                                db,
                                conv_id=conv.id,
                                user_msg_id=user_msg.id,
                                target_task=None,
                                target_prop=matched_prop,
                                title=item.get("description"),
                                counterparty=item.get("counterparty"),
                                due_phrase=due_phrase,
                                now=now,
                                tz_name=tz_name,
                            )
                            for up in upd_props:
                                _add_unique_proposal(proposals, up)
                            context_sync_summaries.extend(upd_sums)
                        else:  # completion_report on pending draft
                            args_upd = dict(matched_prop.arguments_json or {})
                            args_upd["initial_status"] = "completed"
                            _mutate_pending_proposal_in_place(
                                db,
                                matched_prop,
                                args_upd,
                                change_summary="Marked pending task as already completed",
                            )
                            _add_unique_proposal(proposals, matched_prop)
                            context_sync_summaries.append(f"proposal:{args_upd.get('title', matched_prop.id)}")
                        continue

                    if kind == "cancellation" and matched_task is None:
                        extra_replies.append("No matching open or pending task was found to cancel.")
                        continue

                    if kind == "completion_report":
                        cmd_type = "tasks.complete"
                    elif kind == "renegotiation":
                        cmd_type = "commitments.renegotiate"
                    else:
                        cmd_type = "tasks.cancel"

                    args = {
                        "task_id": matched_task.id if matched_task else None,
                        "kind": "commitment" if kind == "renegotiation" else "task",
                        "extraction_kind": kind,
                        "title": matched_task.title if matched_task is not None else item["description"],
                        "due_phrase": due_phrase,
                        "due_at": resolved.dt.isoformat() if resolved and resolved.dt else None,
                        "counterparty": item.get("counterparty"),
                        "is_important": bool(item.get("is_important")) or (kind == "renegotiation"),
                    }
                    if matched_task is not None:
                        existing_pending_op = _find_matching_pending_proposal(
                            db,
                            conv.id,
                            command_types=(cmd_type,),
                            target_task_id=matched_task.id,
                        )
                        if existing_pending_op is not None:
                            _mutate_pending_proposal_in_place(
                                db,
                                existing_pending_op,
                                args,
                                change_summary=f"Updated pending {cmd_type}",
                            )
                            _add_unique_proposal(proposals, existing_pending_op)
                            continue
                    created_prop = _create_proposal(db, conv.id, user_msg.id, cmd_type, args, needs_clar, f"Extracted ({kind}) from chat")
                    _add_unique_proposal(proposals, created_prop)
                    task_proposals_this_turn.append(created_prop)
                    continue

                # For commitment/intention/consideration: check if this refines an existing pending task draft
                if pending_prop_entries and not _has_explicit_reminder_or_action_request(content):
                    low_c = content.strip().lower()
                    refinement_cue = bool(
                        re.match(r"^(?:yes|yeah|yep|it'?s|that'?s|this\s+is|related\s+to|actually|about|for)\b", low_c)
                        or (prev_text and "?" in prev_text)
                    )
                    if refinement_cue:
                        existing_pending_task = _find_matching_pending_proposal(
                            db,
                            conv.id,
                            command_types=("tasks.create", "commitments.create"),
                            text=f"{item['description']} {content}",
                            exclude_msg_id=user_msg.id,
                        )
                        if existing_pending_task is not None:
                            upd_props, upd_sums = _apply_task_field_and_matrix_updates(
                                db,
                                conv_id=conv.id,
                                user_msg_id=user_msg.id,
                                target_task=None,
                                target_prop=existing_pending_task,
                                title=item.get("description"),
                                counterparty=item.get("counterparty"),
                                due_phrase=due_phrase,
                                is_important=item.get("is_important"),
                                now=now,
                                tz_name=tz_name,
                            )
                            for up in upd_props:
                                _add_unique_proposal(proposals, up)
                            context_sync_summaries.extend(upd_sums)
                            continue

                cmd_type = "commitments.create" if kind == "commitment" else "tasks.create"
                args = {
                    "task_id": None,
                    "kind": "commitment" if kind == "commitment" else "task",
                    "extraction_kind": kind,
                    "title": item["description"],
                    "due_phrase": due_phrase,
                    "due_at": resolved.dt.isoformat() if resolved and resolved.dt else None,
                    "counterparty": item.get("counterparty"),
                    "is_important": bool(item.get("is_important")) or (kind == "commitment"),
                }
                created_prop = _create_proposal(db, conv.id, user_msg.id, cmd_type, args, needs_clar, f"Extracted ({kind}) from chat")
                _add_unique_proposal(proposals, created_prop)
                task_proposals_this_turn.append(created_prop)

        if not semantic_v2_handled and "transaction" in routed_intents and not handled_withdrawal:
            recent_txs = finance_svc.list_transactions(db)[:5]
            ctx_txs = [
                {
                    "id": t.id,
                    "type": t.tx_type,
                    "amount": t.amount_minor // 100,
                    "category": t.category or "other",
                }
                for t in recent_txs
            ]
            start_step("finance_extraction", "Parsing transaction details")
            ext = await _run_capability(
                db,
                llm,
                "finance_extraction",
                {"message": content},
                {"recent_transactions": ctx_txs},
                reasoning_sink=reasoning_chunks,
            )
            finish_step("finance_extraction", detail=f"{len(ext.get('transactions', []))} item(s)" if ext.get("transactions") else None)
            for tx in ext.get("transactions", []):
                parsed_money = parse_money(tx.get("amount_text"), default_currency=tx.get("currency") or default_currency)
                date_phrase = tx.get("date_phrase")
                resolved_date = resolve_date_phrase(date_phrase, now, tz_name) if date_phrase else None
                pending_fin = _find_matching_pending_proposal(
                    db,
                    conv.id,
                    command_types=("finance.record_transaction",),
                    text=content,
                    exclude_msg_id=user_msg.id,
                )
                is_fin_refinement = pending_fin is not None and (
                    tx.get("operation") == "correct"
                    or pending_fin.status == "needs_clarification"
                    or bool(_CORRECTION_CUE_RE.search(content))
                )
                if is_fin_refinement and pending_fin is not None:
                    prev_fin = dict(pending_fin.arguments_json or {})
                    new_tx_type = tx.get("type") if tx.get("type") not in {None, "unclear"} else prev_fin.get("tx_type", "unclear")
                    new_amount_text = tx.get("amount_text") or prev_fin.get("amount_text")
                    new_amount_minor = parsed_money.amount_minor if parsed_money else prev_fin.get("amount_minor", 0)
                    new_currency = tx.get("currency") or (parsed_money.currency if parsed_money else None) or prev_fin.get("currency") or default_currency
                    new_category = tx.get("category") or prev_fin.get("category")
                    new_needs_clar = bool(tx.get("needs_clarification")) or new_amount_minor <= 0 or new_tx_type == "unclear"
                    merged_fin = {
                        **prev_fin,
                        "operation": "record",
                        "tx_type": new_tx_type,
                        "amount_text": new_amount_text,
                        "amount_minor": new_amount_minor,
                        "currency": new_currency,
                        "category": new_category,
                        "description": _merge_optional_text(prev_fin.get("description"), content[:120]) or content[:200],
                        "date_phrase": date_phrase or prev_fin.get("date_phrase"),
                        "occurred_at": resolved_date.dt.isoformat() if resolved_date and resolved_date.dt else prev_fin.get("occurred_at", now.isoformat()),
                        "needs_clarification": new_needs_clar,
                    }
                    _mutate_pending_proposal_in_place(
                        db,
                        pending_fin,
                        merged_fin,
                        change_summary="Updated pending transaction details",
                        new_status="needs_clarification" if new_needs_clar else "pending_approval",
                    )
                    _add_unique_proposal(proposals, pending_fin)
                    continue

                corrected_id = recent_txs[0].id if tx.get("operation") == "correct" and recent_txs else None
                needs_clar = (
                    bool(tx.get("needs_clarification"))
                    or parsed_money is None
                    or tx.get("type") == "unclear"
                    or (tx.get("operation") == "correct" and corrected_id is None)
                )
                args = {
                    "operation": tx.get("operation", "record"),
                    "tx_type": tx.get("type", "unclear"),
                    "amount_text": tx.get("amount_text"),
                    "amount_minor": parsed_money.amount_minor if parsed_money else 0,
                    "currency": tx.get("currency") or (parsed_money.currency if parsed_money else None) or default_currency,
                    "category": tx.get("category"),
                    "description": content[:200],
                    "date_phrase": date_phrase,
                    "occurred_at": resolved_date.dt.isoformat() if resolved_date and resolved_date.dt else now.isoformat(),
                    "corrected_transaction_id": corrected_id,
                    "needs_clarification": needs_clar,
                }
                _add_unique_proposal(
                    proposals,
                    _create_proposal(db, conv.id, user_msg.id, "finance.record_transaction", args, needs_clar, "Financial report detected"),
                )

        sync_out: dict[str, Any] = {}
        words = content.strip().split()
        low_clean = content.strip().lower().rstrip("!.?")
        sync_worthy_intent = any(
            i in routed_intents
            for i in ("task_or_commitment", "assistant_reply", "event_report", "goal", "memory_management")
        )
        has_context_target = (
            _has_entity_or_context_cues(content)
            or bool(open_task_entries)
            or bool(pending_prop_entries)
            or "task_or_commitment" in routed_intents
            or "assistant_reply" in routed_intents
        )
        should_sync_context = (
            not handled_task_fastpath
            and not is_pure_app_control
            and not is_meta_feedback
            and has_context_target
            and not (content.strip().endswith("?") and not _has_entity_or_context_cues(content))
            and (
                (
                    sync_worthy_intent
                    and (
                        len(words) >= 3
                        or (
                            prev_text is not None
                            and len(words) >= 1
                            and low_clean
                            not in {"hi", "hello", "hey", "ok", "okay", "yes", "no", "nope", "yep", "thanks", "thank you", "sure", "cool"}
                        )
                    )
                )
                or _has_entity_or_context_cues(content)
            )
        )
        if not semantic_v2_handled and should_sync_context and not handled_task_fastpath:
            start_step("context_sync", "Syncing people, organizations & ongoing context")
            try:
                sync_ctx = _build_context_sync_payload(db, conv.id, user_msg.id)
                sync_out = await _run_capability(
                    db,
                    llm,
                    "context_sync",
                    {"message": content},
                    sync_ctx,
                    reasoning_sink=reasoning_chunks,
                )
                sync_props, sync_sums = _apply_context_sync(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    sync_out=sync_out,
                    now=now,
                    tz_name=tz_name,
                    ref_map=task_ref_map,
                    skip_task_updates=handled_task_fastpath,
                    user_content=content,
                    same_turn_create_props=[
                        p for p in task_proposals_this_turn if p.command_type in {"tasks.create", "commitments.create"}
                    ],
                    grounded_corpus=grounded_corpus,
                )
                for sp in sync_props:
                    _add_unique_proposal(proposals, sp)
                context_sync_summaries.extend(sync_sums)
                finish_step("context_sync", detail=", ".join(sync_sums[:3]) if sync_sums else None)
            except (StructuredOutputError, KeyError, FileNotFoundError) as exc:
                finish_step("context_sync")
                logger.debug("context_sync skipped for turn: %s", exc)
        elif handled_task_fastpath:
            sse_broker.publish("context.updated", {"conversation_id": conv.id, "updates": context_sync_summaries})

        is_pure_question = content.strip().endswith("?") and not re.search(
            r"\b(?:i\s+am|i'm|my\s+|i\s+prefer|i\s+work|i\s+study|i\s+live|remember)\b",
            content,
            re.IGNORECASE,
        )
        should_extract_memory = (
            not handled_task_fastpath
            and not is_pure_app_control
            and not is_meta_feedback
            and not is_pure_question
            and not unsub_claim[0]
            and direct_calibration is None
            and (
                "memory_management" in routed_intents
                or (
                    any(i in routed_intents for i in ("general_chat", "event_report", "reflection_request", "assistant_reply"))
                    and len(content.strip().split()) >= 4
                )
            )
        )
        if not semantic_v2_handled and should_extract_memory:
            existing_mems = [
                {"id": m.id, "statement": m.statement}
                for m in db.query(MemoryItem).filter(MemoryItem.status == "active").limit(20).all()
            ]
            for d_note in identity_svc.list_personality_descriptions(db)[:6]:
                existing_mems.append({"id": f"personality:{d_note.id}", "statement": d_note.content})
            for p_cand in proposals:
                pa = p_cand.arguments_json or {}
                p_stmt = pa.get("title") or pa.get("name") or pa.get("statement") or ""
                if p_stmt:
                    existing_mems.append({"id": f"pending:{p_cand.id}", "statement": str(p_stmt)})
            start_step("memory_extraction", "Checking personal memory")
            try:
                ext = await _run_capability(
                    db,
                    llm,
                    "memory_extraction",
                    {"message": content},
                    {"existing_memories": existing_mems},
                    reasoning_sink=reasoning_chunks,
                )
            except (StructuredOutputError, KeyError):
                ext = {"memories": []}
            finish_step("memory_extraction", detail=f"{len(ext.get('memories', []))} item(s)" if ext.get("memories") else None)
            for mem in ext.get("memories", []):
                if _should_skip_memory_candidate(mem, sync_out, task_proposals_this_turn):
                    continue
                pending_mem = _find_matching_pending_proposal(
                    db,
                    conv.id,
                    command_types=("memory.add",),
                    text=f"{mem['statement']} {content}",
                    exclude_msg_id=user_msg.id,
                    category=mem["category"],
                )
                is_mem_refinement = pending_mem is not None and (
                    mem.get("action") == "update"
                    or bool(_CORRECTION_CUE_RE.search(content))
                    or (prev_text and "?" in prev_text)
                )
                if is_mem_refinement and pending_mem is not None:
                    prev_m = dict(pending_mem.arguments_json or {})
                    new_m = {
                        **prev_m,
                        "category": mem["category"],
                        "statement": mem["statement"],
                        "basis": mem["basis"],
                        "action": "add" if mem.get("action") == "update" else mem["action"],
                        "target_id": mem.get("target_id") or prev_m.get("target_id"),
                    }
                    _mutate_pending_proposal_in_place(
                        db,
                        pending_mem,
                        new_m,
                        change_summary="Refined pending memory statement",
                        new_status="needs_clarification" if mem.get("action") == "ask" else "pending_approval",
                    )
                    _add_unique_proposal(proposals, pending_mem)
                    continue

                needs_clar = mem.get("action") == "ask"
                args = {
                    "category": mem["category"],
                    "statement": mem["statement"],
                    "basis": mem["basis"],
                    "action": mem["action"],
                    "target_id": mem.get("target_id"),
                }
                _add_unique_proposal(
                    proposals,
                    _create_proposal(db, conv.id, user_msg.id, "memory.add", args, needs_clar, "Durable personal context extracted"),
                )

        if not semantic_v2_handled and "goal" in routed_intents and not handled_withdrawal:
            active_goals = [
                {"id": g.id, "title": g.title}
                for g in db.query(Goal).filter(Goal.status == "active").limit(20).all()
            ]
            start_step("goal_extraction", "Extracting goals & milestones")
            ext = await _run_capability(
                db,
                llm,
                "goal_extraction",
                {"message": content},
                {"active_goals": active_goals},
                reasoning_sink=reasoning_chunks,
            )
            finish_step("goal_extraction", detail=f"{len(ext.get('items', []))} item(s)" if ext.get("items") else None)
            for g in ext.get("items", []):
                target_phrase = g.get("target_phrase")
                resolved_target = resolve_date_phrase(target_phrase, now, tz_name) if target_phrase else None
                g_kind = g["kind"]
                pending_goal = (
                    None
                    if g.get("goal_id")
                    else _find_matching_pending_proposal(
                        db,
                        conv.id,
                        command_types=("goals.create",),
                        text=f"{g['title']} {content}",
                        exclude_msg_id=user_msg.id,
                    )
                )
                if pending_goal is not None:
                    if g_kind == "goal_abandoned":
                        _withdraw_pending_proposal(
                            db,
                            pending_goal,
                            reason=f"Withdrawn in chat: {g['title'][:120]}",
                        )
                        extra_replies.append(f"Withdrew the pending '{pending_goal.arguments_json.get('title', 'goal')}' proposal.")
                        continue
                    prev_g = dict(pending_goal.arguments_json or {})
                    existing_ms = list(prev_g.get("milestones") or [])
                    new_ms = list(g.get("milestones") or [])
                    if g_kind == "milestone_added" and g.get("title") and g["title"] not in new_ms and g["title"].lower() != str(prev_g.get("title") or "").lower():
                        new_ms.append(g["title"])
                    merged_ms = list(dict.fromkeys([*existing_ms, *new_ms]))
                    merged_g = {
                        **prev_g,
                        "kind": "aspiration" if g_kind == "aspiration" else prev_g.get("kind", "goal"),
                        "title": g["title"] if g_kind in {"new_goal", "aspiration", "goal_change"} and g.get("title") else prev_g.get("title", g["title"]),
                        "target_phrase": target_phrase or prev_g.get("target_phrase"),
                        "target_date": (
                            resolved_target.dt.isoformat()
                            if resolved_target and resolved_target.dt
                            else prev_g.get("target_date")
                        ),
                        "milestones": merged_ms,
                    }
                    _mutate_pending_proposal_in_place(
                        db,
                        pending_goal,
                        merged_g,
                        change_summary="Updated pending goal & milestones",
                    )
                    _add_unique_proposal(proposals, pending_goal)
                    continue

                if g_kind == "milestone_update" and g.get("goal_id"):
                    _add_unique_proposal(
                        proposals,
                        _create_proposal(
                            db,
                            conv.id,
                            user_msg.id,
                            "goals.update_milestone",
                            {"goal_id": g["goal_id"], "title": g["title"], "progress": g.get("progress")},
                            g.get("progress") is None,
                            "Goal milestone progress claim (requires verification)",
                        ),
                    )
                elif g_kind == "goal_change" and g.get("goal_id"):
                    updates_g: dict[str, Any] = {}
                    if g.get("title"):
                        updates_g["title"] = g["title"]
                    if target_phrase:
                        updates_g["target_phrase"] = target_phrase
                    if resolved_target and resolved_target.dt:
                        updates_g["target_date"] = resolved_target.dt.isoformat()
                    _add_unique_proposal(
                        proposals,
                        _upsert_or_create_live_proposal(
                            db,
                            conv_id=conv.id,
                            user_msg_id=user_msg.id,
                            command_type="goals.update",
                            arguments={"goal_id": g["goal_id"], "title": g["title"], "updates": updates_g},
                            match_text=g["title"],
                            rationale="Goal detail update extracted from chat",
                            change_summary="Updated pending goal change",
                        ),
                    )
                elif g_kind in {"goal_paused", "goal_abandoned", "goal_completed"} and g.get("goal_id"):
                    status_map = {"goal_paused": "paused", "goal_abandoned": "abandoned", "goal_completed": "completed"}
                    _add_unique_proposal(
                        proposals,
                        _create_proposal(
                            db,
                            conv.id,
                            user_msg.id,
                            "goals.update_status",
                            {"goal_id": g["goal_id"], "title": g["title"], "status": status_map[g_kind]},
                            False,
                            f"Goal lifecycle update ({status_map[g_kind]})",
                        ),
                    )
                elif g_kind in {"new_goal", "aspiration"} and g.get("progress") is None:
                    args = {
                        "kind": "aspiration" if g_kind == "aspiration" else "goal",
                        "title": g["title"],
                        "target_phrase": target_phrase,
                        "target_date": resolved_target.dt.isoformat() if resolved_target and resolved_target.dt else None,
                        "milestones": g.get("milestones", []),
                        "goal_id": g.get("goal_id"),
                        "progress": g.get("progress"),
                    }
                    _add_unique_proposal(
                        proposals,
                        _create_proposal(db, conv.id, user_msg.id, "goals.create", args, False, "Goal/roadmap signal extracted"),
                    )

        if direct_calibration is not None and not is_meta_feedback:
            c_slug = direct_calibration["core_slug"]
            cur_sc = cores_svc.get_current_score(db, c_slug)
            tgt_sc = float(direct_calibration["target_score"])
            cal_args = {
                "core_slug": c_slug,
                "current_score": cur_sc,
                "target_score": tgt_sc,
                "projected_delta": round(tgt_sc - cur_sc, 2),
                "reason": direct_calibration["reason"],
            }
            _add_unique_proposal(
                proposals,
                _upsert_or_create_live_proposal(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    command_type="cores.calibrate",
                    arguments=cal_args,
                    match_text=c_slug,
                    rationale="Direct Core score calibration requires user approval",
                    change_summary=f"Updated pending calibration for {c_slug}",
                ),
            )

        has_health_cue = _has_health_or_core_status_signal(content)
        skip_core_evidence = (
            is_meta_feedback
            or unsub_claim[0]
            or (direct_calibration is not None)
            or (content.strip().endswith("?") and not has_health_cue)
        )
        if not semantic_v2_handled and not skip_core_evidence and (
            "event_report" in routed_intents
            or "reflection_request" in routed_intents
            or "core_check_in" in routed_intents
            or has_health_cue
        ):
            start_step("core_evidence", "Evaluating core evidence & score impact")
            try:
                ev_ext = await _run_capability(
                    db,
                    llm,
                    "core_evidence_classification",
                    {"event": content},
                    {},
                    reasoning_sink=reasoning_chunks,
                )
            except (KeyError, StructuredOutputError):
                if not has_health_cue:
                    raise
                ev_ext = {"links": [], "needs_more_info": False}
            links = [
                {
                    "core": str(l["core"]),
                    "signal": str(l["signal"]),
                    "impact_scale": str(l.get("impact_scale") or "minor"),
                }
                for l in ev_ext.get("links", [])
            ]
            needs_more_info = bool(ev_ext.get("needs_more_info"))
            if has_health_cue and not any(l.get("core") == "health" for l in links):
                det_links = _infer_deterministic_health_links(content)
                for dl in det_links:
                    links.append({**dl, "impact_scale": "minor"})
                needs_more_info = False
            finish_step("core_evidence", detail=f"{len(links)} link(s)" if links else None)
            if links:
                score_previews = [
                    cores_svc.preview_score_event(
                        db,
                        core_slug=l["core"],
                        signal=l["signal"],
                        impact_scale=l["impact_scale"],
                    )
                    for l in links
                ]
                core_args = {
                    "summary": content[:220],
                    "links": links,
                    "score_previews": score_previews,
                    "needs_more_info": needs_more_info,
                }
                _add_unique_proposal(
                    proposals,
                    _upsert_or_create_live_proposal(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        command_type="cores.record_evidence",
                        arguments=core_args,
                        match_text=content,
                        rationale="Core score shift & evidence from user report (awaiting approval)",
                        change_summary="Updated pending Core evidence & projected score shift",
                        needs_clarification_override=needs_more_info,
                    ),
                )
                if any(l["core"] == "honor" for l in links) and "past_record" not in routed_intents:
                    honor_link = next(l for l in links if l["core"] == "honor")
                    _add_unique_proposal(
                        proposals,
                        _upsert_or_create_live_proposal(
                            db,
                            conv_id=conv.id,
                            user_msg_id=user_msg.id,
                            command_type="history.add_moral_event",
                            arguments={
                                "title": content[:80],
                                "description": content,
                                "polarity": honor_link["signal"],
                                "impact_scale": honor_link["impact_scale"],
                            },
                            match_text=content,
                            rationale="Morally significant user report detected (awaiting approval)",
                            change_summary="Updated pending moral event record",
                        ),
                    )

        # Unified structured record extraction across Me, Present, and Past
        has_structured_cue = any(
            i in routed_intents
            for i in ("constitution_change", "opportunity", "past_record", "profile_update", "focus_control")
        ) or bool(
            re.search(
                r"\b(?:hall\s+of\s+(?:fame|shame)|decision\s+journal|log\s+(?:decision|this\s+decision)|outcome\s+of|lessons?\s+learned|conclude|financial\s+goal|savings?\s+goal)\b",
                content,
                re.IGNORECASE,
            )
        )
        struct_out: dict[str, Any] = {}
        if not semantic_v2_handled and has_structured_cue and not handled_withdrawal and not is_pure_app_control and not is_meta_feedback and not unsub_claim[0]:
            start_step("structured_record_extraction", "Extracting structured records")
            try:
                struct_ctx = {
                    "active_goals": [{"id": g.id, "title": g.title} for g in goals_svc.list_goals(db)[:10]],
                    "active_ongoing": [{"id": o.id, "name": o.name} for o in ongoing_svc.list_ongoing_items(db, active_only=True)[:10]],
                    "recent_decisions": [{"id": d.id, "title": d.title} for d in history_svc.list_decisions(db)[:8]],
                    "recent_opportunities": [{"id": op.id, "title": op.title} for op in ongoing_svc.list_opportunities(db)[:8]],
                }
                struct_out = await _run_capability(
                    db,
                    llm,
                    "structured_record_extraction",
                    {"message": content},
                    struct_ctx,
                    reasoning_sink=reasoning_chunks,
                )
            except (StructuredOutputError, KeyError, FileNotFoundError) as exc:
                logger.debug("structured_record_extraction fallback: %s", exc)
                struct_out = {}
            finish_step("structured_record_extraction")

        # 1) Constitution rules (structured scope/URLs/apps)
        ext_rules = list(struct_out.get("constitution_rules") or [])
        if not semantic_v2_handled and "constitution_change" in routed_intents and not ext_rules and not handled_withdrawal:
            ext_rules = [_extract_deterministic_constitution_rule(content)]
        for r_in in ext_rules:
            r_args = {
                "title": (r_in.get("title") or content[:120]).strip(),
                "description": (r_in.get("description") or content).strip(),
                "rule_type": r_in.get("rule_type") or "value_principle",
                "applications": r_in.get("applications") or [],
                "content_patterns": r_in.get("content_patterns") or [],
                "trigger_mode": r_in.get("trigger_mode") or "always",
                "grace_minutes": int(r_in.get("grace_minutes") or 0),
                "severity": r_in.get("severity") or "medium",
                "allow_close": bool(r_in.get("allow_close", False)),
                "exceptions": r_in.get("exceptions") or [],
            }
            _add_unique_proposal(
                proposals,
                _upsert_or_create_live_proposal(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    command_type="constitution.propose_rule",
                    arguments=r_args,
                    match_text=r_args["title"] or content,
                    rationale="Personal Constitution rule change requires explicit user approval",
                    change_summary="Updated pending constitution rule details",
                ),
            )

        # 2) Focus sessions
        ext_focus = list(struct_out.get("focus_actions") or [])
        if not semantic_v2_handled and "focus_control" in routed_intents and not ext_focus:
            lower = content.lower()
            ext_focus = [{"action": "end" if any(w in lower for w in ("stop", "end", "finish")) else "start", "label": content[:80]}]
        for fa in ext_focus:
            cmd_focus = "focus.end" if fa.get("action") == "end" else "focus.start"
            _add_unique_proposal(
                proposals,
                _upsert_or_create_live_proposal(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    command_type=cmd_focus,
                    arguments={"label": fa.get("label") or content[:80]},
                    match_text=fa.get("label") or content,
                    rationale="Focus session control (awaiting approval)",
                    change_summary="Updated pending focus session request",
                ),
            )

        # 3) Opportunities (create / decide)
        ext_opps = list(struct_out.get("opportunities") or [])
        if not semantic_v2_handled and "opportunity" in routed_intents and not ext_opps and not handled_withdrawal:
            ext_opps = [{"action": "create", "title": content[:120], "description": content, "fit_assessment": "possible", "blockers": []}]
        for opp_in in ext_opps:
            if opp_in.get("action") == "decide" and opp_in.get("decision") in {"pursue", "dismiss", "undecided"}:
                matched_opp = db.query(Opportunity).filter(Opportunity.title.ilike(f"%{opp_in['title'].strip()}%")).first()
                _add_unique_proposal(
                    proposals,
                    _upsert_or_create_live_proposal(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        command_type="opportunities.decide",
                        arguments={
                            "opportunity_id": matched_opp.id if matched_opp else None,
                            "title": opp_in["title"],
                            "decision": opp_in["decision"],
                        },
                        match_text=opp_in["title"],
                        rationale="Opportunity decision requires approval",
                        change_summary="Updated pending opportunity decision",
                    ),
                )
            else:
                _add_unique_proposal(
                    proposals,
                    _upsert_or_create_live_proposal(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        command_type="opportunities.create",
                        arguments={
                            "title": opp_in["title"][:120],
                            "description": opp_in.get("description") or content,
                            "category": opp_in.get("category") or "learning",
                            "fit_assessment": opp_in.get("fit_assessment") or "possible",
                            "blockers": opp_in.get("blockers") or [],
                        },
                        match_text=opp_in["title"] or content,
                        rationale="Opportunity captured (remains undecided until you choose)",
                        change_summary="Updated pending opportunity details",
                    ),
                )

        # 4) Past: Decision Journal, Outcomes, Hall of Fame & Shame, Moral Events
        for dec_in in struct_out.get("decisions") or []:
            if dec_in.get("action") == "record_outcome":
                matched_dec = db.query(DecisionRecord).filter(DecisionRecord.title.ilike(f"%{dec_in['title'].strip()}%")).first()
                _add_unique_proposal(
                    proposals,
                    _upsert_or_create_live_proposal(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        command_type="history.record_decision_outcome",
                        arguments={
                            "decision_id": matched_dec.id if matched_dec else None,
                            "title": matched_dec.title if matched_dec else dec_in["title"],
                            "actual_outcome": dec_in.get("actual_outcome") or "",
                            "lessons_learned": dec_in.get("lessons_learned") or "",
                        },
                        match_text=dec_in["title"],
                        rationale="Decision outcome update (awaiting approval)",
                        change_summary="Updated pending decision outcome",
                    ),
                )
            else:
                _add_unique_proposal(
                    proposals,
                    _upsert_or_create_live_proposal(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        command_type="history.add_decision",
                        arguments={
                            "title": dec_in["title"][:200],
                            "context": dec_in.get("context") or content[:240],
                            "alternatives": dec_in.get("alternatives") or [],
                            "reasoning": dec_in.get("reasoning") or "",
                            "expected_outcome": dec_in.get("expected_outcome"),
                        },
                        match_text=dec_in["title"],
                        rationale="Decision journal entry extracted (awaiting approval)",
                        change_summary="Updated pending decision record",
                    ),
                )

        for hr_in in struct_out.get("hall_records") or []:
            _add_unique_proposal(
                proposals,
                _upsert_or_create_live_proposal(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    command_type="history.add_hall_record",
                    arguments={
                        "kind": hr_in["kind"],
                        "title": hr_in["title"][:200],
                        "description": hr_in.get("description") or content,
                        "lesson": hr_in.get("lesson"),
                    },
                    match_text=hr_in["title"],
                    rationale=f"Hall of {hr_in['kind'].title()} record (awaiting approval)",
                    change_summary="Updated pending Hall record",
                ),
            )

        for me_in in struct_out.get("moral_events") or []:
            _add_unique_proposal(
                proposals,
                _upsert_or_create_live_proposal(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    command_type="history.add_moral_event",
                    arguments={
                        "title": me_in["title"][:200],
                        "description": me_in.get("description") or content,
                        "polarity": me_in.get("polarity") or "unclear",
                        "impact_scale": me_in.get("impact_scale") or "minor",
                        "reflection": me_in.get("reflection"),
                    },
                    match_text=me_in["title"],
                    rationale="Moral event record (awaiting approval)",
                    change_summary="Updated pending moral event record",
                ),
            )

        # 5) Me: Profile updates & Personality notes
        prof_upd = struct_out.get("profile_updates") or {}
        if isinstance(prof_upd, dict):
            raw_fields = prof_upd.get("profile_fields") or {}
            clean_fields = {k: v for k, v in raw_fields.items() if v not in (None, "", [])}
            if clean_fields:
                _add_unique_proposal(
                    proposals,
                    _upsert_or_create_live_proposal(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        command_type="profile.update",
                        arguments={"updates": clean_fields},
                        match_text="profile",
                        rationale="Profile update extracted from conversation (awaiting approval)",
                        change_summary="Updated pending profile changes",
                    ),
                )
            for pn in prof_upd.get("personality_notes") or []:
                clean_pn = str(pn or "").strip()
                if clean_pn:
                    _add_unique_proposal(
                        proposals,
                        _upsert_or_create_live_proposal(
                            db,
                            conv_id=conv.id,
                            user_msg_id=user_msg.id,
                            command_type="personality.add",
                            arguments={"kind": "user_confirmed", "content": clean_pn},
                            match_text=clean_pn,
                            rationale="Personality note extracted from conversation (awaiting approval)",
                            change_summary="Updated pending personality note",
                        ),
                    )

        # 6) Present: Financial goals & Ongoing conclusions
        for fg_in in struct_out.get("financial_goals") or []:
            parsed_fg = parse_money(fg_in.get("amount_text"), default_currency=fg_in.get("currency") or default_currency)
            t_phrase = fg_in.get("target_phrase")
            res_fg_dt = resolve_date_phrase(t_phrase, now, tz_name) if t_phrase else None
            _add_unique_proposal(
                proposals,
                _upsert_or_create_live_proposal(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    command_type="finance.create_goal",
                    arguments={
                        "title": fg_in["title"][:200],
                        "target_amount_minor": parsed_fg.amount_minor if parsed_fg else 0,
                        "currency": fg_in.get("currency") or (parsed_fg.currency if parsed_fg else default_currency),
                        "target_phrase": t_phrase,
                        "target_date": res_fg_dt.dt.isoformat() if res_fg_dt and res_fg_dt.dt else None,
                    },
                    match_text=fg_in["title"],
                    rationale="Financial goal extracted from conversation (awaiting approval)",
                    change_summary="Updated pending financial goal",
                ),
            )

        for oc_in in struct_out.get("ongoing_conclusions") or []:
            matched_og = db.query(OngoingItem).filter(OngoingItem.name.ilike(f"%{oc_in['name'].strip()}%")).first()
            _add_unique_proposal(
                proposals,
                _upsert_or_create_live_proposal(
                    db,
                    conv_id=conv.id,
                    user_msg_id=user_msg.id,
                    command_type="ongoing.conclude",
                    arguments={
                        "item_id": matched_og.id if matched_og else None,
                        "name": matched_og.name if matched_og else oc_in["name"],
                        "outcome": oc_in.get("outcome") or "concluded",
                        "notes": oc_in.get("notes"),
                        "record_to_hall": bool(oc_in.get("record_to_hall", False)),
                    },
                    match_text=oc_in["name"],
                    rationale="Ongoing item conclusion requires approval",
                    change_summary="Updated pending ongoing conclusion",
                ),
            )

        # Deduplicate redundant Memory cards when higher-specificity domain proposals were extracted
        proposals = deduplicate_turn_proposals(db, proposals)
        if semantic_v2_handled:
            for cq in build_clarification_questions(proposals):
                if cq not in clarifications:
                    clarifications.append(cq)

        if semantic_mode == "shadow" and not fast_pure_close and not is_meta_feedback:
            from app.semantic.shadow import run_shadow_evaluation

            semantic_shadow_summary = await run_shadow_evaluation(
                db,
                llm,
                conv_id=conv.id,
                user_msg_id=user_msg.id,
                user_message=content,
                recent_messages=recent_hist_ctx,
                pending_assistant_question=prev_text,
                legacy_intents=routed_intents,
                legacy_proposals=proposals,
                tz_name=tz_name,
                default_currency=default_currency,
            )
            if isinstance(semantic_shadow_summary.get("telemetry"), dict):
                semantic_telemetry.update(semantic_shadow_summary["telemetry"])

        if "app_control_request" in routed_intents:
            if not is_explicit_close:
                # Re-check in case LLM routed app_control_request without matching the regex above
                resolved_hist = _match_trusted_app_in_text(content, db=db)
                if resolved_hist is not None:
                    close_entry, raw_close_target = resolved_hist, resolved_hist.display_name
                elif _APP_PRONOUN_RE.search(content):
                    for m in recent_conv_msgs:
                        hist_hit = _match_trusted_app_in_text(m.content, db=db)
                        if hist_hit is not None:
                            close_entry, raw_close_target = hist_hit, hist_hit.display_name
                            break

            start_step(
                "app_control",
                f"Closing {close_entry.display_name}" if close_entry else "Checking app control permissions",
            )
            if close_entry is not None:
                ctrl_res = request_graceful_close(
                    db,
                    target=close_entry.app_id,
                    actor="user_chat",
                    warned=True,
                    confirm_unsaved_work=False,
                )
                if ctrl_res.executed:
                    prop = CommandProposal(
                        conversation_id=conv.id,
                        message_id=user_msg.id,
                        command_type="os.close_app",
                        arguments_json={
                            "target": close_entry.display_name,
                            "app_id": close_entry.app_id,
                            "pids_signaled": ctrl_res.pids_signaled,
                        },
                        status="auto_executed",
                        created_record_id=close_entry.app_id,
                        rationale=f"Closed {close_entry.display_name} gracefully ({len(ctrl_res.pids_signaled)} process(es))",
                        resolved_at=utc_now(),
                    )
                    db.add(prop)
                    db.flush()
                    proposals.append(prop)
                    extra_replies.append(f"Closed {close_entry.display_name} gracefully.")
                    finish_step("app_control", detail=f"Closed {close_entry.display_name}")
                elif ctrl_res.decision == "not_running":
                    extra_replies.append(f"{close_entry.display_name} does not appear to be running right now.")
                    finish_step("app_control", detail="Not running")
                elif ctrl_res.decision == "unsaved_work_safeguard":
                    proposals.append(
                        _create_proposal(
                            db,
                            conv.id,
                            user_msg.id,
                            "os.close_app",
                            {
                                "target": close_entry.display_name,
                                "app_id": close_entry.app_id,
                                "confirm_unsaved_work": True,
                            },
                            False,
                            f"{close_entry.display_name} may have unsaved work — approve to close gracefully",
                        )
                    )
                    extra_replies.append(
                        f"{close_entry.display_name} may have unsaved work. Approve the action card to close it gracefully."
                    )
                    finish_step("app_control", detail="Unsaved-work confirmation required")
                elif ctrl_res.decision == "blocked_emergency_override":
                    extra_replies.append("Emergency override is enabled in Settings, so I left it open.")
                    finish_step("app_control", detail="Emergency override active")
                else:
                    extra_replies.append(
                        f"I don't have permission to close {close_entry.display_name} yet ({ctrl_res.reason}). "
                        f"Enable 'close_app' and allowlist {close_entry.display_name} in Settings -> Permissions."
                    )
                    finish_step("app_control", detail="Permission required")
            elif raw_close_target:
                request_graceful_close(db, target=raw_close_target, actor="user_chat", warned=True)
                trusted_names = ", ".join(e.display_name for e in TRUSTED_APP_REGISTRY.values())
                extra_replies.append(
                    f"I can't close '{raw_close_target}' because it isn't in the trusted app allowlist ({trusted_names})."
                )
                finish_step("app_control", detail="Untrusted target")
            else:
                trusted_names = ", ".join(e.display_name for e in TRUSTED_APP_REGISTRY.values())
                extra_replies.append(
                    f"Which app would you like me to close? Currently supported allowlisted apps: {trusted_names}."
                )
                finish_step("app_control", detail="Clarification needed")

        if "planning_help" in routed_intents and _is_planning_question(content):
            plan_thinking = should_use_thinking("next_action_recommendation")
            start_step("planning_help", "Evaluating options & priorities", thinking=plan_thinking)
            rec = await planning_svc.recommend_next_action(db, available_minutes=60, provider=llm)
            extra_replies.append(f"Suggested next step ({rec['reason_code']}): {rec['recommended']['title']}.")
            finish_step("planning_help", detail=rec["recommended"]["title"])

        if "history_question" in routed_intents:
            start_step("history_question", "Searching personal memory & profile")
            if is_self_query:
                finish_step("history_question", detail="Loaded full personal profile & personality")
            else:
                hits = memory_svc.search_memories(db, content, limit=5)
                ctx_info = memory_svc.build_chat_context_bundle(
                    db, query=content, include_full_self=False, tz_name=tz_name
                )
                finish_step("history_question", detail=f"{len(hits)} memory hit(s)")
                fact_parts: list[str] = []
                if ctx_info["topic_entities"]:
                    fact_parts.extend(ctx_info["topic_entities"])
                if hits:
                    fact_parts.extend(h["statement"] for h in hits)
                if fact_parts:
                    extra_replies.append("Relevant stored context: " + "; ".join(fact_parts[:6]))
                else:
                    extra_replies.append("No directly matching stored memories or records were found for that question.")

        if (
            routing_needs_clarification
            and not proposals
            and any(
                i in {"task_or_commitment", "transaction", "goal", "constitution_change", "focus_control", "opportunity"}
                for i in routed_intents
            )
        ):
            clarifications.append("Could you clarify what specific action or detail you'd like me to capture?")

    except ProviderUnavailableError as exc:
        _finalize_running_steps()
        record_telemetry(db, metric_type="llm_call", component="orchestrator", ok=False, detail_code="provider_unavailable")
        llm_offline = True
        llm_offline_reason = str(exc)[:300]
    except StructuredOutputError as exc:
        _finalize_running_steps()
        logger.warning("Structured output validation rejected LLM response: %s", exc)
        clarifications.append("I had trouble structuring that reliably; could you rephrase or add it directly in the dashboard?")

    turn_plan = build_turn_plan(
        content=content,
        routed_intents=routed_intents,
        proposals=proposals,
        is_self_query=is_self_query,
        is_pure_app_control=is_pure_app_control,
        unsubstantiated_core_claim=unsub_claim,
    )

    if llm_offline:
        reply_text = (
            "The AI model server is currently unreachable or refused the request, so I saved your message without AI extraction. "
            + (f"{llm_offline_reason} " if llm_offline_reason.startswith("The AI model server said") else "")
            + "Check Settings > AI model. All manual views (Tasks, Matrix, Calendar, Finance, Constitution, and Goals) remain fully available."
        )
    else:
        parts: list[str] = []
        if proposals:
            pending = [p for p in proposals if p.status == "pending_approval"]
            clar_list = [p for p in proposals if p.status == "needs_clarification"]
            auto_list = [p for p in proposals if p.status == "auto_executed"]
            if auto_list:
                parts.append(f"Recorded {len(auto_list)} item(s) automatically under your permissions.")
            if pending:
                parts.append(f"Proposed {len(pending)} structured action(s) below for your approval.")
            if clar_list:
                parts.append(f"{len(clar_list)} item(s) need clarification before saving.")
        parts.extend(extra_replies)
        parts.extend(clarifications)

        if clarifications or (is_pure_app_control and extra_replies):
            reply_text = " ".join(extra_replies if (is_pure_app_control and extra_replies) else parts)
        else:
            try:
                history_lines: list[str] = []
                for m in reversed(recent_conv_msgs):
                    ts_prefix = format_message_timestamp(m.created_at, now, tz_name)
                    meta = m.metadata_json if isinstance(m.metadata_json, dict) else {}
                    if meta.get("kind") == "intervention":
                        src = meta.get("source_context") if isinstance(meta.get("source_context"), dict) else {}
                        src_parts: list[str] = []
                        if src.get("source_conversation_label"):
                            src_title = (
                                f" '{src['source_conversation_title']}'"
                                if src.get("source_conversation_title")
                                else ""
                            )
                            src_parts.append(f"from {src['source_conversation_label']}{src_title}")
                        if meta.get("explanation"):
                            src_parts.append(f"reason: {meta['explanation']}")
                        elif src.get("reason"):
                            src_parts.append(f"reason: {src['reason']}")
                        tag = (
                            f" [intervention: {meta.get('category', 'general')}"
                            + (f" | {' | '.join(src_parts)}" if src_parts else "")
                            + "]"
                        )
                        history_lines.append(f"{ts_prefix} {m.role}{tag}: {m.content}")
                    else:
                        history_lines.append(f"{ts_prefix} {m.role}: {m.content}")

                ctx_bundle = memory_svc.build_chat_context_bundle(
                    db,
                    query=content,
                    include_full_self=is_self_query,
                    turn_mode=turn_plan.mode,
                    tz_name=tz_name,
                    include_live_digest=turn_plan.include_live_digest,
                )
                mem_hits = (
                    ctx_bundle["topic_memories"]
                    if not turn_plan.suppress_unsolicited_alerts
                    and (is_self_query or len(content.strip().split()) >= 4)
                    and "app_control_request" not in routed_intents
                    else []
                )
                mem_ctx = " ".join(f"- {m['statement']}" for m in mem_hits)
                topic_ent_txt = (
                    "\nMatching personal records:\n" + "\n".join(f"- {e}" for e in ctx_bundle["topic_entities"])
                    if ctx_bundle["topic_entities"]
                    else ""
                )
                identity_ctx_txt = (
                    f"\nUser Identity & Context:\n{ctx_bundle['identity_block']}"
                    if ctx_bundle["identity_block"]
                    else ""
                )
                touched_core_slugs: set[str] = set()
                for pr in proposals:
                    pa = pr.arguments_json or {}
                    if pr.command_type == "cores.record_evidence":
                        for l in pa.get("links") or []:
                            if l.get("core"):
                                touched_core_slugs.add(str(l["core"]).lower())
                    elif pr.command_type == "cores.calibrate" and pa.get("core_slug"):
                        touched_core_slugs.add(str(pa["core_slug"]).lower())

                should_show_core_board = bool(
                    turn_plan.mode in {"SELF_OVERVIEW", "PLANNING"}
                    or touched_core_slugs
                    or _CORE_BOARD_CUE_RE.search(content or "")
                )
                core_board_txt = (
                    f"\n{ctx_bundle['core_scoreboard_line']}"
                    if ctx_bundle.get("core_scoreboard_line")
                    and should_show_core_board
                    and not turn_plan.suppress_unsolicited_alerts
                    else ""
                )
                live_digest_txt = (
                    f"\nLive Today Snapshot:\n{ctx_bundle['live_digest']}"
                    if ctx_bundle.get("live_digest")
                    else ""
                )
                full_self_txt = (
                    f"\n{ctx_bundle['full_self_block']}"
                    if ctx_bundle["full_self_block"]
                    else ""
                )
                action_note = ""
                pending_props = [p for p in proposals if p.status in {"pending_approval", "needs_clarification"}]
                if pending_props:
                    action_note = (
                        " Queued proposals for approval: "
                        + "; ".join(
                            f"{p.command_type} ({p.arguments_json.get('title') or p.arguments_json.get('statement') or p.arguments_json.get('name') or p.arguments_json.get('amount_text') or ''})"
                            for p in pending_props
                        )
                        + ". Mention ONLY these exact queued cards — never claim you added or updated items not listed here."
                    )
                if context_sync_summaries:
                    action_note += " Saved/updated context: " + ", ".join(context_sync_summaries)
                extra_note = f"\nFactual system context to include naturally: {' '.join(extra_replies)}" if extra_replies else ""
                if companion_eval.get("directive"):
                    extra_note += f"\n{companion_eval['directive']}"
                agent_prefs = identity_svc.get_agent_preferences(profile)
                length_pref = agent_prefs.get("response_length", "balanced")
                include_refs = bool(agent_prefs.get("include_references", False))
                raw_custom_rules = agent_prefs.get("custom_rules", [])
                dedup_custom_rules: list[str] = []
                seen_cr: set[str] = set()
                for cr in raw_custom_rules:
                    cr_clean = str(cr or "").strip()
                    if cr_clean and cr_clean.lower() not in seen_cr:
                        seen_cr.add(cr_clean.lower())
                        dedup_custom_rules.append(cr_clean)
                custom_pref_rules = dedup_custom_rules[:10]

                if is_self_query:
                    length_rule = (
                        "The user is asking for an overview of themselves and their personality. "
                        "Give a clear, cohesive, natural ChatGPT-style synthesis in 2–4 short paragraphs or bullet themes covering their background, personality/working style, core strengths/growth areas, and main goals/values. Do not rattle off random isolated trivia."
                    )
                else:
                    length_rule = (
                        "CRITICAL PREFERENCE: User prefers SHORT responses — reply in 1-2 crisp sentences maximum, zero filler."
                        if length_pref == "short"
                        else (
                            "User prefers DETAILED responses — provide structured, thorough reasoning when helpful."
                            if length_pref == "detailed"
                            else "Keep replies concise (1-3 sentences)."
                        )
                    )

                low_content_ref = content.lower()
                ref_ctx_lines: list[str] = []
                scheduled_reminders_list = reminders_svc.list_reminders(db, status="scheduled")[:8]
                recent_past_cutoff = now - timedelta(hours=8)
                recent_passed_reminders = [
                    r
                    for r in reminders_svc.list_reminders(db, include_past=True)[:20]
                    if r.status in {"triggered", "dismissed"}
                    and (
                        (ensure_utc(r.triggered_at) or ensure_utc(r.remind_at)) is not None
                        and (ensure_utc(r.triggered_at) or ensure_utc(r.remind_at)) >= recent_past_cutoff  # type: ignore[operator]
                    )
                ][:6]
                rem_sections: list[str] = []
                if scheduled_reminders_list:
                    rem_sections.append(
                        "Scheduled Reminders:\n"
                        + "\n".join(
                            f"- {r.title} ({format_relative_datetime(r.remind_at, now, tz_name, past_label='DUE/PASSED')}, urgency={r.urgency})"
                            for r in scheduled_reminders_list
                        )
                    )
                if recent_passed_reminders:
                    rem_sections.append(
                        "Recently Triggered / Already Passed Reminders (DO NOT treat as upcoming):\n"
                        + "\n".join(
                            f"- {r.title} ({format_relative_datetime(r.remind_at, now, tz_name, past_label='ALREADY PASSED')}, status={r.status})"
                            for r in recent_passed_reminders
                        )
                    )
                reminders_block = ("\n" + "\n".join(rem_sections)) if rem_sections else ""

                horizon_48h = now + timedelta(hours=48)
                open_due_tasks = [
                    t
                    for t in tasks_svc.list_tasks(db)
                    if t.status in {"open", "in_progress", "renegotiated"}
                    and (ensure_utc(t.due_at) is not None)
                    and (ensure_utc(t.due_at) <= horizon_48h)  # type: ignore[operator]
                ]
                open_due_tasks.sort(key=lambda t: ensure_utc(t.due_at) or now)
                schedule_block = ""
                if open_due_tasks:
                    sched_lines: list[str] = []
                    for dt_task in open_due_tasks[:8]:
                        dt_due = ensure_utc(dt_task.due_at)
                        tag_status = "OVERDUE" if (dt_due is not None and dt_due < now) else "UPCOMING"
                        sched_lines.append(
                            f"- [{tag_status}] {dt_task.title} — {format_relative_datetime(dt_task.due_at, now, tz_name, past_label='OVERDUE')}"
                        )
                    schedule_block = "\nUpcoming & Overdue Tasks (next 48h):\n" + "\n".join(sched_lines)

                if include_refs and not turn_plan.suppress_unsolicited_alerts:
                    for mh in mem_hits:
                        ref_ctx_lines.append(f"`Memory > {mh['memory_type_label']}` {mh['statement']}")
                    for t_entry in open_task_entries[:4]:
                        due_note = (
                            f", {format_relative_datetime(datetime.fromisoformat(t_entry['due_at']), now, tz_name)}"
                            if t_entry.get("due_at")
                            else ""
                        )
                        ref_ctx_lines.append(
                            f"`Task > {t_entry['ref']}` {t_entry['title']} (quadrant: {t_entry['quadrant']}{due_note})"
                        )
                    for r in scheduled_reminders_list[:4]:
                        ref_ctx_lines.append(
                            f"`Reminder > {r.title}` {format_relative_datetime(r.remind_at, now, tz_name, past_label='DUE/PASSED')}"
                        )
                    for c_item in cores_svc.list_cores_with_latest(db):
                        la = c_item["latest_assessment"]
                        if la is None:
                            continue
                        slug_low = c_item["definition"].slug.lower()
                        name_low = c_item["definition"].name.lower()
                        core_relevant = (
                            turn_plan.mode in {"SELF_OVERVIEW", "PLANNING"}
                            or slug_low in touched_core_slugs
                            or name_low in low_content_ref
                            or slug_low in low_content_ref
                        )
                        if core_relevant:
                            ref_ctx_lines.append(
                                f"`Core > {c_item['definition'].name}` score={float(la.score):+.2f} state={la.qualitative_state} — {la.summary[:120]}"
                            )
                    # Rules are offered as references only when the message is about rules, or mentions this rule's own
                    # words. Being in a planning/overview turn is NOT enough: a small model will otherwise sprinkle an
                    # unrelated `Rule > ...` tag into every reply.
                    rule_cue = bool(
                        "constitution_change" in routed_intents
                        or re.search(
                            r"\b(?:rules?|constitution|ban|banned|prohibit|prohibited|guardrail|strictness|enforce|enforcement)\b",
                            content or "",
                            re.IGNORECASE,
                        )
                    )
                    rule_lines = 0
                    for rule in constitution_svc.list_rules(db, active_only=True):
                        if rule_lines >= 5:
                            break
                        scope_apps = " ".join(str(a) for a in ((rule.scope or {}).get("applications") or []))
                        rule_tokens = {
                            w
                            for w in re.findall(r"[a-z0-9]+", f"{rule.title} {scope_apps}".lower())
                            if len(w) >= 4
                        }
                        if rule_cue or any(re.search(rf"\b{re.escape(rt)}\b", low_content_ref) for rt in rule_tokens):
                            ref_ctx_lines.append(f"`Rule > {rule.title}` {rule.rule_type}")
                            rule_lines += 1

                # The example in the prompt is copied by small models, so never use a rule (or anything not clearly tied to
                # the message) as the example: prefer a memory, task, reminder or core, else give no example at all.
                example_tag = next(
                    (
                        m.group(0)
                        for line in ref_ctx_lines
                        if not line.startswith("`Rule >")
                        for m in [_ANY_CHEVRON_TAG_RE.match(line)]
                        if m
                    ),
                    "",
                )
                ref_rule = (
                    "\nCRITICAL PREFERENCE: User wants PROPER REFERENCES. When grounding a specific fact, weave an inline code chevron tag "
                    "naturally into the sentence, copied EXACTLY from the 'Available Pacteus references' list"
                    + (f" (for example {example_tag})" if example_tag else "")
                    + ". Never invent a tag, never cite a rule, core or memory that is not in that list, and when nothing in the list applies write no tag at all. "
                    "Add a tag only when the sentence states a fact that comes from that exact item; greetings, small talk, encouragement and general "
                    "advice get NO tags, and never repeat the same tag to fill space. "
                    "STRICT TAG RULES: use a SINGLE backtick on each side with NO spaces inside backticks; "
                    "NEVER tack a stray standalone tag onto the end of a sentence; NEVER use square brackets like [Core: X] or raw UUIDs."
                    if include_refs and not turn_plan.suppress_unsolicited_alerts
                    else ""
                )
                custom_rule_txt = (
                    "\nUser communication preferences: " + "; ".join(custom_pref_rules)
                    if custom_pref_rules
                    else ""
                )
                ref_block = (
                    "\nAvailable Pacteus references:\n" + "\n".join(ref_ctx_lines)
                    if include_refs and not turn_plan.suppress_unsolicited_alerts and ref_ctx_lines
                    else ""
                )

                channel_block = ""
                if conv.kind == chat_svc.DAILY_KIND:
                    channel_block = (
                        "\nChannel: Daily Chat (the single persistent central communication channel of Pacteus). "
                        "You have visibility across the user's specialized workspaces (Planning, Learning, Working, Reflection, Custom). "
                        "When referencing updates or explaining why you initiated an intervention, cite the originating workspace and reason clearly."
                    )
                    cross_items = chat_svc.build_cross_chat_context(db, exclude_conversation_id=conv.id)
                    if cross_items:
                        cross_lines: list[str] = []
                        for ci in cross_items:
                            parts_ci = []
                            if ci.get("signals"):
                                parts_ci.append(
                                    "signals: " + "; ".join(str(s.get("summary") or "") for s in ci["signals"])
                                )
                            if ci.get("recent_user_messages"):
                                parts_ci.append(
                                    "recent: " + " / ".join(ci["recent_user_messages"])
                                )
                            cross_lines.append(f"- {ci['label']} ('{ci['title']}'): " + " | ".join(parts_ci))
                        channel_block += "\nCross-workspace context (from other chats):\n" + "\n".join(cross_lines)
                elif conv.kind in _WORKSPACE_GUIDANCE:
                    channel_block = f"\n{_WORKSPACE_GUIDANCE[conv.kind]}"

                pending_drafts_block = _format_pending_drafts_context(db, conv.id)
                pending_task_props = (
                    db.query(CommandProposal)
                    .filter(
                        CommandProposal.conversation_id == conv.id,
                        CommandProposal.command_type.in_(["tasks.create", "commitments.create", "tasks.update"]),
                        CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
                    )
                    .order_by(CommandProposal.created_at.desc())
                    .all()
                )
                subtask_target_prop = _detect_subtask_help_request(content, prev_text, pending_task_props)
                user_explicit_steps = _extract_steps_from_text(content)
                if user_explicit_steps and pending_task_props:
                    target_step_prop = subtask_target_prop or pending_task_props[0]
                    step_props, step_sums = _apply_task_field_and_matrix_updates(
                        db,
                        conv_id=conv.id,
                        user_msg_id=user_msg.id,
                        target_task=None,
                        target_prop=target_step_prop,
                        subtasks=user_explicit_steps,
                        now=now,
                        tz_name=tz_name,
                    )
                    for sp in step_props:
                        _add_unique_proposal(proposals, sp)
                    context_sync_summaries.extend(step_sums)
                    pending_drafts_block = _format_pending_drafts_context(db, conv.id)

                subtask_help_rule = ""
                if subtask_target_prop is not None:
                    t_title = str((subtask_target_prop.arguments_json or {}).get("title") or "the task")
                    subtask_help_rule = (
                        f"\nThe user wants help breaking down their pending task '{t_title}' into actionable subtasks. "
                        "Provide 3-5 concrete, concise numbered steps (1. ..., 2. ..., 3. ...) so they are added to the pending task card."
                    )

                time_q_facts = compute_time_question_facts(content, now, tz_name)
                time_q_block = (
                    "\nPre-Calculated Time Facts (use verbatim — NEVER do mental clock math):\n"
                    + "\n".join(f"- {f}" for f in time_q_facts)
                    if time_q_facts
                    else ""
                )
                time_grounding_block = (
                    f"\nCurrent Local Time: {format_local_clock(now, tz_name)}\n"
                    f"Time Left Today: {format_time_until_midnight(now, tz_name)}"
                    + time_q_block
                    + "\nTemporal Grounding Rules:\n"
                    "- NEVER do mental clock arithmetic yourself — ALWAYS use the exact pre-calculated durations provided above (such as Time Left Today, Pre-Calculated Time Facts, and task/reminder countdowns).\n"
                    "- Every prior message in the conversation carries a local timestamp like `[HH:MM · 2h ago]`; read timestamps carefully to know how much time has elapsed since earlier messages.\n"
                    "- NEVER refer to any time earlier than Current Local Time, or any item marked `ALREADY PASSED` / `TRIGGERED`, as still upcoming or future.\n"
                    "- Distinguish clearly between overdue items, items due later today, and items due tomorrow (refer to tomorrow's items as tomorrow, not today)."
                )
                sys_prompt = (
                    "You are Pacteus, a grounded, thoughtful personal companion. "
                    "Speak naturally like a sharp human assistant (similar to ChatGPT): weave the user's known profile, personality, and context seamlessly into conversation instead of reading back isolated database entries or trivia. "
                    "Decide thoughtfully whether to ask a follow-up question or make a recommendation: "
                    "when the user shares an interest, hobby, or open-ended thought without asking for recommendations, "
                    "respond warmly and ask one specific follow-up question to understand what they enjoy or are working on "
                    "instead of jumping straight into tutorials or tool recommendations. "
                    "Only suggest resources or recommendations when the user explicitly asks for them or presents a concrete problem. "
                    "Only bring up topic-specific memories when directly relevant to their current message. "
                    "Do NOT bring up health warnings, fatigue, or Core score concerns unprompted when the user is talking about an unrelated topic; scheduled hourly health reminders are handled separately. "
                    "Never assume or invent task topics, event names, people, or deadlines that the user did not explicitly state; "
                    "when details are missing or ambiguous, ask one brief clarifying question. "
                    f"Never invent tasks, facts, or transactions. {length_rule}"
                    + time_grounding_block
                    + turn_plan.directive_prompt
                    + channel_block
                    + identity_ctx_txt
                    + core_board_txt
                    + live_digest_txt
                    + schedule_block
                    + reminders_block
                    + full_self_txt
                    + topic_ent_txt
                    + pending_drafts_block
                    + subtask_help_rule
                    + ref_rule
                    + custom_rule_txt
                    + (f"\nTopic-relevant memories:\n{mem_ctx}" if mem_ctx else "")
                    + ref_block
                    + (f"\n{action_note}" if action_note else "")
                    + extra_note
                )
                now_msg_ts = format_message_timestamp(now, now, tz_name)
                prompt_text = (
                    "\n".join(history_lines + [f"{now_msg_ts} user: {content}"])
                    if history_lines
                    else f"{now_msg_ts} user: {content}"
                )
                needs_deep_reasoning = (
                    ("planning_help" in routed_intents and _is_planning_question(content))
                    or ("opportunity" in routed_intents)
                )
                compose_thinking = needs_deep_reasoning or (settings.llm_reasoning_mode or "hybrid").strip().lower() == "thinking"
                start_step(
                    "compose_reply",
                    "Thinking through response" if compose_thinking else "Drafting response",
                    thinking=compose_thinking,
                )
                if isinstance(llm, (PydanticAIProvider, OpenAICompatibleProvider)):
                    text_resp = await llm.complete_text(
                        system_prompt=sys_prompt,
                        user_prompt=prompt_text,
                        reasoning=needs_deep_reasoning,
                    )
                else:
                    text_resp = await llm.complete_text(
                        system_prompt=sys_prompt,
                        user_prompt=prompt_text,
                    )
                if getattr(text_resp, "reasoning_text", None):
                    reasoning_chunks.append(str(text_resp.reasoning_text))
                reply_text = _prune_reference_tags(_normalize_reference_tags(str(text_resp.content)), ref_ctx_lines)
                finish_step("compose_reply")

                if subtask_target_prop is not None:
                    ai_steps = _extract_steps_from_text(reply_text)
                    if ai_steps:
                        step_props, step_sums = _apply_task_field_and_matrix_updates(
                            db,
                            conv_id=conv.id,
                            user_msg_id=user_msg.id,
                            target_task=None,
                            target_prop=subtask_target_prop,
                            subtasks=ai_steps,
                            now=now,
                            tz_name=tz_name,
                        )
                        for sp in step_props:
                            _add_unique_proposal(proposals, sp)
                        context_sync_summaries.extend(step_sums)
            except ProviderUnavailableError:
                _finalize_running_steps()
                reply_text = " ".join(parts) if parts else "Your message was saved. The local model endpoint is currently offline."

    _finalize_running_steps()
    total_seconds = max(0.1, round(time.perf_counter() - turn_t0, 1))
    used_reasoning = bool(reasoning_chunks)
    work_trace = {
        "summary": _format_work_summary(total_seconds, used_reasoning),
        "used_reasoning": used_reasoning,
        "elapsed_seconds": total_seconds,
        "steps": work_steps,
        "reasoning_text": "\n\n---\n\n".join(reasoning_chunks)[:6000] if reasoning_chunks else None,
    }

    assistant_msg = Message(
        conversation_id=conv.id,
        role="assistant",
        message_type="assistant",
        content=reply_text,
        metadata_json={
            "conversation_kind": conv.kind,
            "intents": routed_intents,
            "turn_mode": "OFFLINE" if llm_offline else turn_plan.mode,
            "llm_offline": llm_offline,
            "semantic_pipeline_mode": semantic_mode,
            "semantic_telemetry": semantic_telemetry,
            "semantic_shadow": semantic_shadow_summary,
            "work_trace": work_trace,
        },
    )
    db.add(assistant_msg)
    conv.updated_at = utc_now()
    db.flush()
    if conv.kind == chat_svc.DAILY_KIND:
        from app.companion import state_manager as comp_mgr
        from app.infrastructure.models import Intervention

        unresolved_iv = (
            db.query(Intervention)
            .filter(
                Intervention.lifecycle_state.in_(["active", "updated"]),
                Intervention.category != "daily_greeting",
            )
            .order_by(Intervention.is_critical.desc(), Intervention.priority_score.desc())
            .first()
        )
        if unresolved_iv is not None:
            iv_summary, iv_is_summary = comp_mgr.summarize_for_bubble(unresolved_iv.message, is_intervention=True)
            comp_mgr.sync_companion_state(
                db,
                conversation_id=conv.id,
                message=assistant_msg,
                display_text=iv_summary,
                is_summary_in_chat=iv_is_summary,
                requires_response=True,
                response_prompt="Reply to Pacteus...",
                active_intervention=unresolved_iv,
            )
        else:
            display_txt, is_summary = comp_mgr.summarize_for_bubble(reply_text, is_intervention=False)
            req_resp = comp_mgr.text_invites_response(reply_text)
            comp_mgr.sync_companion_state(
                db,
                conversation_id=conv.id,
                message=assistant_msg,
                display_text=display_txt,
                is_summary_in_chat=is_summary,
                requires_response=req_resp,
                response_prompt="Reply to Pacteus..." if req_resp else None,
            )
    _evaluate_specialized_chat_proactive_followups(
        db,
        conv=conv,
        user_msg=user_msg,
        content=content,
        proposals=proposals,
        routed_intents=routed_intents,
        now=now,
        tz_name=tz_name,
    )
    _publish_progress("done", None, thinking=False)
    sse_broker.publish(
        "chat.turn_completed",
        {"conversation_id": conv.id, "conversation_kind": conv.kind, "message_id": assistant_msg.id},
    )

    return {
        "conversation_id": conv.id,
        "user_message": user_msg,
        "assistant_message": assistant_msg,
        "proposals": proposals,
        "llm_offline": llm_offline,
    }


def _create_proposal(
    db: Session,
    conversation_id: str,
    message_id: str,
    command_type: str,
    arguments: dict[str, Any],
    needs_clarification: bool,
    rationale: str,
) -> CommandProposal:
    status = "needs_clarification" if needs_clarification else "pending_approval"
    proposal = CommandProposal(
        conversation_id=conversation_id,
        message_id=message_id,
        command_type=command_type,
        arguments_json=arguments,
        status=status,
        rationale=rationale,
    )
    db.add(proposal)
    db.flush()

    # Constitution changes can NEVER auto-execute (PRD §5.2)
    if (
        not needs_clarification
        and command_type != "constitution.propose_rule"
        and permissions_svc.can_auto_execute(db, command_type)
    ):
        record_id = _execute_proposal_command(db, proposal, actor="assistant_auto")
        proposal.status = "auto_executed"
        proposal.created_record_id = record_id
        proposal.resolved_at = utc_now()
        permissions_svc.record_audit(
            db,
            "proposal.auto_executed",
            actor="assistant_auto",
            target=proposal.id,
            allowed=True,
            details={"command_type": command_type, "created_record_id": record_id},
        )
        db.flush()

    return proposal
