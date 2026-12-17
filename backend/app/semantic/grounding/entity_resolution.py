"""Scoped entity context loading and auditable reference resolution."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
import re
from typing import Any

from sqlalchemy.orm import Session

from app.application.time_context import format_relative_datetime
from app.infrastructure.db import utc_now
from app.infrastructure.models import CommandProposal, Message, OngoingItem, Opportunity, Organization, Person, Reminder, Task
from app.semantic.registry.models import RoutingGroup


@dataclass
class EntityContext:
    """Minimal, routing-scoped entity context passed to Stage 2 extraction & validation."""

    open_tasks: list[dict[str, Any]] = field(default_factory=list)
    scheduled_reminders: list[dict[str, Any]] = field(default_factory=list)
    pending_proposals: list[dict[str, Any]] = field(default_factory=list)
    active_goals: list[dict[str, Any]] = field(default_factory=list)
    active_ongoing: list[dict[str, Any]] = field(default_factory=list)
    known_people: list[dict[str, Any]] = field(default_factory=list)
    known_organizations: list[dict[str, Any]] = field(default_factory=list)
    recent_decisions: list[dict[str, Any]] = field(default_factory=list)
    recent_opportunities: list[dict[str, Any]] = field(default_factory=list)
    recent_transactions: list[dict[str, Any]] = field(default_factory=list)
    active_rules: list[dict[str, Any]] = field(default_factory=list)
    existing_memories: list[dict[str, Any]] = field(default_factory=list)
    core_scores: dict[str, float] = field(default_factory=dict)
    profile_summary: dict[str, Any] = field(default_factory=dict)
    active_focus_label: str | None = None
    ref_map: dict[str, tuple[str, str]] = field(default_factory=dict)  # alias -> ("task"|"proposal", id)
    grounded_corpus: str = ""

    def to_prompt_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {}
        for key in (
            "open_tasks",
            "scheduled_reminders",
            "pending_proposals",
            "active_goals",
            "active_ongoing",
            "known_people",
            "known_organizations",
            "recent_decisions",
            "recent_opportunities",
            "recent_transactions",
            "active_rules",
            "existing_memories",
            "core_scores",
            "profile_summary",
        ):
            val = getattr(self, key)
            if val:
                out[key] = val
        if self.active_focus_label:
            out["active_focus_label"] = self.active_focus_label
        return out


def build_extraction_entity_context(
    db: Session,
    *,
    conv_id: str,
    user_msg_id: str | None,
    groups: set[RoutingGroup],
    user_message: str,
    include_memory: bool = False,
    now: datetime | None = None,
    tz_name: str = "Asia/Karachi",
) -> EntityContext:
    """Load ONLY the entity references needed for the selected routing groups (never dump the whole DB)."""
    from app.constitution import service as constitution_svc
    from app.cores import service as cores_svc
    from app.finance import service as finance_svc
    from app.goals import service as goals_svc
    from app.history import service as history_svc
    from app.identity import service as identity_svc
    from app.memory import service as memory_svc
    from app.ongoing import service as ongoing_svc
    from app.relationships import service as rel_svc
    from app.reminders import service as reminders_svc
    from app.tasks import service as tasks_svc

    ctx = EntityContext()
    now_utc = now or utc_now()

    # Recent user messages in conversation provide permitted reference grounding (pronouns/follow-ups)
    q_msgs = db.query(Message).filter(Message.conversation_id == conv_id, Message.role == "user")
    if user_msg_id:
        q_msgs = q_msgs.filter(Message.id != user_msg_id)
    recent_user_msgs = q_msgs.order_by(Message.created_at.desc()).limit(6).all()
    corpus_parts: list[str] = [user_message]
    corpus_parts.extend(m.content for m in recent_user_msgs)

    # Open pending proposals in current conversation (for in-place live updates & withdrawals)
    q_props = db.query(CommandProposal).filter(
        CommandProposal.conversation_id == conv_id,
        CommandProposal.status.in_(["pending_approval", "needs_clarification"]),
    )
    if user_msg_id:
        q_props = q_props.filter(CommandProposal.message_id != user_msg_id)
    pending_rows = q_props.order_by(CommandProposal.created_at.desc()).limit(12).all()
    for idx, pr in enumerate(pending_rows, 1):
        alias = f"P{idx}"
        ctx.ref_map[alias] = ("proposal", pr.id)
        pa = pr.arguments_json or {}
        label = str(pa.get("title") or pa.get("name") or pa.get("statement") or pa.get("summary") or pr.command_type)
        ctx.pending_proposals.append(
            {
                "ref": alias,
                "proposal_id": pr.id,
                "command_type": pr.command_type,
                "label": label,
                "due_phrase": pa.get("due_phrase"),
                "counterparty": pa.get("counterparty"),
            }
        )
        corpus_parts.append(label)

    if RoutingGroup.PRESENT in groups:
        open_tasks = [
            t for t in tasks_svc.list_tasks(db) if t.status in {"open", "in_progress", "renegotiated"}
        ][:12]
        for idx, t in enumerate(open_tasks, 1):
            alias = f"T{idx}"
            ctx.ref_map[alias] = ("task", t.id)
            ctx.open_tasks.append(
                {
                    "ref": alias,
                    "id": t.id,
                    "title": t.title,
                    "kind": t.kind,
                    "quadrant": tasks_svc.classify_quadrant(t),
                    "due_at": t.due_at.isoformat() if t.due_at else None,
                    "due_local": format_relative_datetime(t.due_at, now_utc, tz_name) if t.due_at else None,
                    "counterparty": t.counterparty,
                }
            )
            corpus_parts.append(t.title)
        ongoing = ongoing_svc.list_ongoing_items(db, active_only=True)[:12]
        ctx.active_ongoing = [{"id": o.id, "name": o.name, "category": o.category} for o in ongoing]
        corpus_parts.extend(o.name for o in ongoing)
        rems = reminders_svc.list_reminders(db, status="scheduled")[:12]
        for idx, r in enumerate(rems, 1):
            alias = f"R{idx}"
            ctx.ref_map[alias] = ("reminder", r.id)
            ctx.scheduled_reminders.append(
                {
                    "ref": alias,
                    "id": r.id,
                    "title": r.title,
                    "remind_at": r.remind_at.isoformat() if r.remind_at else None,
                    "remind_local": format_relative_datetime(r.remind_at, now_utc, tz_name, past_label="PASSED") if r.remind_at else None,
                    "urgency": r.urgency,
                }
            )
            corpus_parts.append(r.title)
        active_fs = history_svc.get_active_focus_session(db)
        if active_fs:
            ctx.active_focus_label = active_fs.label
            corpus_parts.append(active_fs.label)

    if RoutingGroup.FUTURE in groups:
        goals = [g for g in goals_svc.list_goals(db) if g.status in {"active", "paused"}][:15]
        ctx.active_goals = [
            {
                "id": g.id,
                "title": g.title,
                "status": g.status,
                "milestones": [m.title for m in g.milestones[:6]],
            }
            for g in goals
        ]
        corpus_parts.extend(g.title for g in goals)

    if RoutingGroup.RELATIONSHIPS in groups or RoutingGroup.PRESENT in groups:
        ppl = rel_svc.list_people_with_commitments(db)[:20]
        orgs = rel_svc.list_organizations_with_commitments(db)[:20]
        ctx.known_people = [{"name": p["name"], "role_or_relation": p.get("role_or_relation")} for p in ppl]
        ctx.known_organizations = [{"name": o["name"], "role": o.get("role")} for o in orgs]
        corpus_parts.extend(p["name"] for p in ppl)
        corpus_parts.extend(o["name"] for o in orgs)

    if RoutingGroup.PAST in groups:
        decs = history_svc.list_decisions(db)[:10]
        ctx.recent_decisions = [{"id": d.id, "title": d.title, "has_outcome": bool(d.actual_outcome)} for d in decs]
        corpus_parts.extend(d.title for d in decs)

    if RoutingGroup.OPPORTUNITIES in groups:
        opps = ongoing_svc.list_opportunities(db)[:10]
        ctx.recent_opportunities = [{"id": o.id, "title": o.title, "decision": o.user_decision} for o in opps]
        corpus_parts.extend(o.title for o in opps)

    if RoutingGroup.FINANCE in groups:
        txs = finance_svc.list_transactions(db)[:5]
        ctx.recent_transactions = [
            {"id": t.id, "type": t.tx_type, "amount": t.amount_minor // 100, "currency": t.currency, "description": t.description[:60]}
            for t in txs
        ]

    if RoutingGroup.CORES in groups:
        for item in cores_svc.list_cores_with_latest(db):
            la = item["latest_assessment"]
            ctx.core_scores[item["definition"].slug] = round(float(la.score), 2) if la is not None else 0.0

    if RoutingGroup.RULES in groups:
        rules = constitution_svc.list_rules(db, active_only=True)[:10]
        ctx.active_rules = [{"id": r.id, "title": r.title, "rule_type": r.rule_type} for r in rules]

    if RoutingGroup.SELF in groups or RoutingGroup.AGENT in groups:
        prof = identity_svc.get_or_create_profile(db)
        ctx.profile_summary = {
            "name": prof.name,
            "occupation": prof.occupation,
            "education": prof.education,
        }

    if include_memory:
        mems = memory_svc.list_memories(db, status="active")[:15]
        ctx.existing_memories = [{"id": m.id, "category": m.category, "statement": m.statement} for m in mems]

    ctx.grounded_corpus = "\n".join(p for p in corpus_parts if p)
    return ctx


def resolve_entity_reference(
    entity_ctx: EntityContext,
    *,
    target_ref: str | None = None,
    name_or_title: str | None = None,
    entity_kind: str = "task",
) -> tuple[str | None, str]:
    """
    Resolve an alias (T1, P1), UUID, or title/name cleanly against `entity_ctx`.
    Returns (resolved_id_or_none, resolution_source).
    """
    ref = (target_ref or "").strip()
    if ref and ref in entity_ctx.ref_map:
        kind, rec_id = entity_ctx.ref_map[ref]
        if kind == "proposal" and entity_kind in {"task", "commitment", "reminder"}:
            # Prefer a pending task/commitment or reminder proposal matching entity_kind
            allowed_prefixes = ("reminders.",) if entity_kind == "reminder" else ("tasks.", "commitments.")
            matched_p = next(
                (p for p in entity_ctx.pending_proposals if (p.get("proposal_id") or p.get("id")) == rec_id),
                None,
            )
            if matched_p and not str(matched_p.get("command_type") or "").startswith(allowed_prefixes):
                kind_props = [
                    p for p in entity_ctx.pending_proposals
                    if str(p.get("command_type") or "").startswith(allowed_prefixes)
                ]
                if len(kind_props) == 1:
                    pid = kind_props[0].get("proposal_id") or kind_props[0].get("id")
                    if pid:
                        return pid, f"alias:{kind_props[0]['ref']}->proposal"
        return rec_id, f"alias:{ref}->{kind}"

    needle = (name_or_title or ref).strip().lower()
    if not needle:
        return None, "unresolved"

    if entity_kind in {"task", "commitment"}:
        for t in entity_ctx.open_tasks:
            if t["id"] == ref or needle in str(t["title"]).lower():
                return t["id"], "open_task_match"
        for p in entity_ctx.pending_proposals:
            if p["proposal_id"] == ref or needle in str(p["label"]).lower():
                return p["proposal_id"], "pending_proposal_match"
    elif entity_kind == "reminder":
        for r in entity_ctx.scheduled_reminders:
            if r["id"] == ref or needle in str(r["title"]).lower() or str(r["title"]).lower() in needle:
                return r["id"], "scheduled_reminder_match"
        for p in entity_ctx.pending_proposals:
            if str(p.get("command_type") or "").startswith("reminders.") and (
                p["proposal_id"] == ref or needle in str(p["label"]).lower() or str(p["label"]).lower() in needle
            ):
                return p["proposal_id"], "pending_proposal_match"
    elif entity_kind == "goal":
        for g in entity_ctx.active_goals:
            if g["id"] == ref or needle in str(g["title"]).lower() or str(g["title"]).lower() in needle:
                return g["id"], "active_goal_match"
    elif entity_kind == "ongoing":
        for o in entity_ctx.active_ongoing:
            if o["id"] == ref or needle in str(o["name"]).lower() or str(o["name"]).lower() in needle:
                return o["id"], "active_ongoing_match"
    elif entity_kind == "decision":
        for d in entity_ctx.recent_decisions:
            if d["id"] == ref or needle in str(d["title"]).lower() or str(d["title"]).lower() in needle:
                return d["id"], "recent_decision_match"
    elif entity_kind == "opportunity":
        for op in entity_ctx.recent_opportunities:
            if op["id"] == ref or needle in str(op["title"]).lower() or str(op["title"]).lower() in needle:
                return op["id"], "recent_opportunity_match"

    # Normalized token overlap fallback within open tasks or scheduled reminders
    toks = {w for w in re.findall(r"[a-z0-9]+", needle) if len(w) >= 3}
    if toks and entity_kind in {"task", "commitment"}:
        for t in entity_ctx.open_tasks:
            t_toks = {w for w in re.findall(r"[a-z0-9]+", str(t["title"]).lower()) if len(w) >= 3}
            if toks & t_toks:
                return t["id"], "task_token_match"
    elif toks and entity_kind == "reminder":
        for r in entity_ctx.scheduled_reminders:
            r_toks = {w for w in re.findall(r"[a-z0-9]+", str(r["title"]).lower()) if len(w) >= 3}
            if toks & r_toks:
                return r["id"], "reminder_token_match"

    return None, "unresolved"
