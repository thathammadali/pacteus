"""Declarative 4-Section Action Registry, Slot Validation, Clarifications, and Cross-Proposal Deduplication."""
from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from sqlalchemy.orm import Session

from app.infrastructure.models import CommandProposal

_WORD_RE = re.compile(r"[a-z0-9]+")
_DEDUP_STOPWORDS = {
    "the", "and", "for", "with", "that", "this", "from", "into", "about", "user",
    "has", "have", "are", "was", "were", "will", "should", "due", "tomorrow",
    "some", "their", "them", "they", "been", "being", "is", "in", "on", "at", "to", "of", "a", "an",
}


@dataclass(frozen=True)
class ActionSpec:
    command_type: str
    section: str  # me | present | past | future
    label: str
    autonomy: str = "approval_required"  # approval_required | instant_if_permitted
    required_slots: tuple[str, ...] = ()
    slot_questions: dict[str, str] = field(default_factory=dict)
    live_update_key: str | None = None
    dedup_rank: int = 50


ACTION_REGISTRY: dict[str, ActionSpec] = {
    # --- ME ---
    "profile.update": ActionSpec(
        command_type="profile.update",
        section="me",
        label="Update Profile",
        required_slots=("updates",),
        slot_questions={"updates": "Which profile details (occupation, education, background, interests, or values) should I update?"},
        live_update_key="profile",
        dedup_rank=85,
    ),
    "personality.add": ActionSpec(
        command_type="personality.add",
        section="me",
        label="Save Personality Note",
        required_slots=("content",),
        slot_questions={"content": "What personality trait or working style note would you like me to save?"},
        live_update_key="content",
        dedup_rank=80,
    ),
    "constitution.propose_rule": ActionSpec(
        command_type="constitution.propose_rule",
        section="me",
        label="Propose Constitution Rule",
        required_slots=("title", "description"),
        slot_questions={
            "title": "What should this personal constitution rule be called?",
            "description": "What exact behavior, app, or URL should this rule allow or prohibit?",
        },
        live_update_key="title",
        dedup_rank=90,
    ),
    "memory.add": ActionSpec(
        command_type="memory.add",
        section="me",
        label="Save Memory",
        required_slots=("statement",),
        slot_questions={"statement": "What durable fact or preference would you like me to remember?"},
        live_update_key="statement",
        dedup_rank=20,
    ),
    "cores.record_evidence": ActionSpec(
        command_type="cores.record_evidence",
        section="me",
        label="Adjust Core Score & Evidence",
        required_slots=("links", "summary"),
        slot_questions={
            "links": "Which Personal Core(s) were affected, and was it positive or negative?",
            "summary": "What specific event or action happened so I can scale the Core score accurately?",
        },
        live_update_key="summary",
        dedup_rank=75,
    ),
    "cores.calibrate": ActionSpec(
        command_type="cores.calibrate",
        section="me",
        label="Calibrate Core Score",
        required_slots=("core_slug", "target_score", "reason"),
        slot_questions={
            "core_slug": "Which of the 8 Personal Cores would you like to calibrate?",
            "target_score": "What score between -100.00 and +100.00 should we set it to?",
            "reason": "Why are we calibrating this Core score?",
        },
        live_update_key="core_slug",
        dedup_rank=85,
    ),
    # --- PRESENT ---
    "tasks.create": ActionSpec(
        command_type="tasks.create",
        section="present",
        label="Create Task",
        required_slots=("title",),
        slot_questions={"title": "What is the specific task you want to track?"},
        live_update_key="title",
        dedup_rank=90,
    ),
    "tasks.update": ActionSpec(
        command_type="tasks.update",
        section="present",
        label="Update Task Details",
        required_slots=("task_id",),
        slot_questions={"task_id": "Which task would you like to update?"},
        live_update_key="task_id",
        dedup_rank=90,
    ),
    "tasks.move_quadrant": ActionSpec(
        command_type="tasks.move_quadrant",
        section="present",
        label="Move Matrix Quadrant",
        required_slots=("task_id", "quadrant"),
        slot_questions={
            "task_id": "Which task should be moved in the Eisenhower Matrix?",
            "quadrant": "Which quadrant should it move to (Do Now, Schedule, Delegate, or Eliminate)?",
        },
        live_update_key="task_id",
        dedup_rank=90,
    ),
    "tasks.complete": ActionSpec(
        command_type="tasks.complete",
        section="present",
        label="Complete Task",
        required_slots=("title",),
        slot_questions={"title": "Which task did you complete?"},
        dedup_rank=90,
    ),
    "tasks.cancel": ActionSpec(
        command_type="tasks.cancel",
        section="present",
        label="Cancel Task",
        required_slots=("task_id",),
        slot_questions={"task_id": "Which task should be cancelled?"},
        dedup_rank=90,
    ),
    "reminders.create": ActionSpec(
        command_type="reminders.create",
        section="present",
        label="Set Reminder",
        required_slots=("title", "remind_at"),
        slot_questions={
            "title": "What would you like me to remind you about?",
            "remind_at": "At what exact date or time should I remind you?",
        },
        live_update_key="title",
        dedup_rank=92,
    ),
    "reminders.update": ActionSpec(
        command_type="reminders.update",
        section="present",
        label="Update Reminder",
        required_slots=("reminder_id",),
        slot_questions={"reminder_id": "Which reminder would you like to update?"},
        live_update_key="reminder_id",
        dedup_rank=92,
    ),
    "reminders.cancel": ActionSpec(
        command_type="reminders.cancel",
        section="present",
        label="Cancel Reminder",
        required_slots=("reminder_id",),
        slot_questions={"reminder_id": "Which reminder should be cancelled?"},
        dedup_rank=92,
    ),
    "commitments.create": ActionSpec(
        command_type="commitments.create",
        section="present",
        label="Log Commitment",
        required_slots=("title",),
        slot_questions={"title": "What exact commitment or promise did you make?"},
        live_update_key="title",
        dedup_rank=90,
    ),
    "commitments.renegotiate": ActionSpec(
        command_type="commitments.renegotiate",
        section="present",
        label="Renegotiate Commitment",
        required_slots=("title",),
        slot_questions={"title": "Which commitment are you renegotiating, and what is the new timeline?"},
        dedup_rank=90,
    ),
    "finance.record_transaction": ActionSpec(
        command_type="finance.record_transaction",
        section="present",
        label="Record Transaction",
        required_slots=("tx_type", "amount_minor"),
        slot_questions={
            "tx_type": "Was that income or an expense?",
            "amount_minor": "What was the exact amount and currency?",
        },
        live_update_key="tx_type",
        dedup_rank=95,
    ),
    "finance.create_goal": ActionSpec(
        command_type="finance.create_goal",
        section="present",
        label="Create Financial Goal",
        required_slots=("title", "target_amount_minor"),
        slot_questions={
            "title": "What is this financial goal for?",
            "target_amount_minor": "What target amount and currency are you aiming for?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    "focus.start": ActionSpec(
        command_type="focus.start",
        section="present",
        label="Start Focus Session",
        required_slots=("label",),
        slot_questions={"label": "What task or topic are you focusing on in this session?"},
        live_update_key="label",
        dedup_rank=85,
    ),
    "focus.end": ActionSpec(
        command_type="focus.end",
        section="present",
        label="End Focus Session",
        required_slots=(),
        dedup_rank=85,
    ),
    "ongoing.upsert": ActionSpec(
        command_type="ongoing.upsert",
        section="present",
        label="Save Ongoing Item",
        required_slots=("name",),
        slot_questions={"name": "What is the name of the ongoing project or initiative?"},
        live_update_key="name",
        dedup_rank=80,
    ),
    "ongoing.conclude": ActionSpec(
        command_type="ongoing.conclude",
        section="present",
        label="Conclude Ongoing Item",
        required_slots=("name", "outcome"),
        slot_questions={
            "name": "Which ongoing project or initiative is concluding?",
            "outcome": "Was it completed, cancelled, abandoned, or concluded?",
        },
        live_update_key="name",
        dedup_rank=85,
    ),
    "opportunities.create": ActionSpec(
        command_type="opportunities.create",
        section="present",
        label="Save Opportunity",
        required_slots=("title",),
        slot_questions={"title": "What is the opportunity, role, or listing you're evaluating?"},
        live_update_key="title",
        dedup_rank=85,
    ),
    "opportunities.decide": ActionSpec(
        command_type="opportunities.decide",
        section="present",
        label="Decide Opportunity",
        required_slots=("title", "decision"),
        slot_questions={
            "title": "Which opportunity are you deciding on?",
            "decision": "Are you choosing to pursue or dismiss this opportunity?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    "relationships.upsert_person": ActionSpec(
        command_type="relationships.upsert_person",
        section="present",
        label="Save Person & Relationship",
        required_slots=("name",),
        slot_questions={"name": "Who is this person and how do they relate to you?"},
        live_update_key="name",
        dedup_rank=80,
    ),
    "relationships.upsert_organization": ActionSpec(
        command_type="relationships.upsert_organization",
        section="present",
        label="Save Organization",
        required_slots=("name",),
        slot_questions={"name": "What is the organization's name and your role there?"},
        live_update_key="name",
        dedup_rank=80,
    ),
    "os.close_app": ActionSpec(
        command_type="os.close_app",
        section="present",
        label="Close Application",
        autonomy="instant_if_permitted",
        required_slots=("target",),
        slot_questions={"target": "Which application should I close?"},
        dedup_rank=100,
    ),
    # --- PAST ---
    "history.log_activity": ActionSpec(
        command_type="history.log_activity",
        section="past",
        label="Log Activity History",
        required_slots=("title",),
        slot_questions={
            "title": "What activity or goal action should I log to your Activity History?",
        },
        live_update_key="title",
        dedup_rank=82,
    ),
    "history.add_moral_event": ActionSpec(
        command_type="history.add_moral_event",
        section="past",
        label="Record Moral Event",
        required_slots=("title", "description"),
        slot_questions={
            "title": "How would you summarize this moral situation?",
            "description": "What actually happened in this situation?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    "history.add_decision": ActionSpec(
        command_type="history.add_decision",
        section="past",
        label="Log Decision Record",
        required_slots=("title", "reasoning"),
        slot_questions={
            "title": "What decision did you make?",
            "reasoning": "What context and reasoning led you to that decision?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    "history.record_decision_outcome": ActionSpec(
        command_type="history.record_decision_outcome",
        section="past",
        label="Record Decision Outcome",
        required_slots=("title", "actual_outcome"),
        slot_questions={
            "title": "Which past decision is this outcome for?",
            "actual_outcome": "What was the actual outcome and what did you learn?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    "history.add_hall_record": ActionSpec(
        command_type="history.add_hall_record",
        section="past",
        label="Add Hall of Fame / Shame Record",
        required_slots=("kind", "title", "description"),
        slot_questions={
            "kind": "Should this be logged under Hall of Fame or Hall of Shame?",
            "title": "What should this Hall entry be titled?",
            "description": "What happened and what lesson should be preserved?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    # --- FUTURE ---
    "goals.create": ActionSpec(
        command_type="goals.create",
        section="future",
        label="Create Goal",
        required_slots=("title",),
        slot_questions={"title": "What long-term goal or outcome are you aiming for?"},
        live_update_key="title",
        dedup_rank=90,
    ),
    "goals.update": ActionSpec(
        command_type="goals.update",
        section="future",
        label="Update Goal Details",
        required_slots=("goal_id",),
        slot_questions={"goal_id": "Which goal would you like to update?"},
        live_update_key="goal_id",
        dedup_rank=90,
    ),
    "goals.add_milestone": ActionSpec(
        command_type="goals.add_milestone",
        section="future",
        label="Add Goal Milestone",
        required_slots=("goal_id", "title"),
        slot_questions={
            "goal_id": "Which goal does this milestone belong to?",
            "title": "What is the concrete milestone title?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    "goals.update_milestone": ActionSpec(
        command_type="goals.update_milestone",
        section="future",
        label="Update Milestone",
        required_slots=("goal_id", "title"),
        slot_questions={
            "goal_id": "Which goal is that milestone part of?",
            "title": "Which milestone are you updating, and did you complete it?",
        },
        live_update_key="title",
        dedup_rank=85,
    ),
    "goals.update_status": ActionSpec(
        command_type="goals.update_status",
        section="future",
        label="Update Goal Status",
        required_slots=("goal_id", "status"),
        slot_questions={
            "goal_id": "Which goal's status should change?",
            "status": "Should the goal be marked active, paused, completed, or abandoned?",
        },
        live_update_key="goal_id",
        dedup_rank=85,
    ),
}

ALLOWED_COMMAND_TYPES: frozenset[str] = frozenset(ACTION_REGISTRY.keys())


def find_missing_slots(command_type: str, args: dict[str, Any] | None) -> list[str]:
    spec = ACTION_REGISTRY.get(command_type)
    if spec is None:
        return []
    data = args or {}
    missing: list[str] = []
    for slot in spec.required_slots:
        val = data.get(slot)
        if slot == "amount_minor" or slot == "target_amount_minor":
            if not isinstance(val, int) or val <= 0:
                missing.append(slot)
        elif slot == "target_score":
            if not isinstance(val, (int, float)) or isinstance(val, bool) or val < -100.0 or val > 100.0:
                missing.append(slot)
        elif slot == "tx_type":
            if not val or str(val) == "unclear":
                missing.append(slot)
        elif slot == "links":
            if not isinstance(val, list) or len(val) == 0:
                missing.append(slot)
        elif slot == "updates":
            if not isinstance(val, dict) or len(val) == 0:
                missing.append(slot)
        elif not val or (isinstance(val, str) and not val.strip()):
            missing.append(slot)
    return missing


def build_clarification_questions(proposals: list[CommandProposal]) -> list[str]:
    questions: list[str] = []
    for prop in proposals:
        if prop.status != "needs_clarification":
            continue
        spec = ACTION_REGISTRY.get(prop.command_type)
        if spec is None:
            continue
        missing = find_missing_slots(prop.command_type, prop.arguments_json)
        if missing:
            q = spec.slot_questions.get(missing[0])
            if q and q not in questions:
                questions.append(q)
        elif spec.slot_questions:
            first_q = next(iter(spec.slot_questions.values()))
            if first_q not in questions:
                questions.append(first_q)
    return questions[:2]


def _content_tokens(text: str | None) -> set[str]:
    return {w for w in _WORD_RE.findall((text or "").lower()) if len(w) >= 3 and w not in _DEDUP_STOPWORDS}


def deduplicate_turn_proposals(db: Session, proposals: list[CommandProposal]) -> list[CommandProposal]:
    """
    Prevent one turn from spawning a high-specificity domain proposal (Org/Person/Ongoing/Profile/Task/Goal)
    AND a redundant `memory.add` restating the same fact.
    """
    if len(proposals) <= 1:
        return proposals

    specific_blobs: list[set[str]] = []
    for p in proposals:
        spec = ACTION_REGISTRY.get(p.command_type)
        if spec is not None and spec.dedup_rank >= 75 and p.command_type != "memory.add":
            a = p.arguments_json or {}
            blob = " ".join(
                str(a.get(k) or "")
                for k in ("name", "title", "role", "role_or_relation", "organization_name", "description", "content", "summary")
            )
            toks = _content_tokens(blob)
            if toks:
                specific_blobs.append(toks)

    if not specific_blobs:
        return proposals

    kept: list[CommandProposal] = []
    for p in proposals:
        if p.command_type == "memory.add" and p.status in {"pending_approval", "needs_clarification"}:
            stmt_toks = _content_tokens((p.arguments_json or {}).get("statement"))
            if stmt_toks:
                is_redundant = any(
                    len(stmt_toks & sp) / max(1, len(stmt_toks)) >= 0.50
                    or (len(sp) >= 2 and sp.issubset(stmt_toks))
                    for sp in specific_blobs
                )
                if is_redundant:
                    db.delete(p)
                    db.flush()
                    continue
        kept.append(p)
    return kept
