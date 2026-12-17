"""Intervention Engine: lifecycle, consolidation, priority queue, delivery, and feedback loop."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.chat import service as chat_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import CompanionState, Conversation, CooldownEntry, Intervention, InterventionFeedback, Message
from app.infrastructure.sse import sse_broker

INTERVENTION_CATEGORY_LABELS: dict[str, str] = {
    "daily_greeting": "Daily Greeting",
    "constitution": "Constitution Violation",
    "constitution_uncertain": "Constitution Check",
    "enforcement_warning": "Enforcement Warning",
    "goal_priority": "Goal & Priority Reminder",
    "deadline": "Deadline & Commitment",
    "behavioral_drift": "Accountability Check-in",
    "behavioral_observation": "Behavioral Observation",
    "focus_followup": "Focus Follow-up",
    "task_progress": "Task Progress Check",
    "planning_suggestion": "Planning Suggestion",
    "health_recovery": "Health & Recovery",
    "relationship_reminder": "Relationship Reminder",
    "user_reminder": "Reminder",
    "opportunity": "Opportunity & Recommendation",
    "system_notification": "System Action Required",
    "scheduler_summary": "Scheduled Summary",
}

UNRESOLVED_LIFECYCLE_STATES: tuple[str, ...] = ("active", "updated", "pending")
RESOLUTION_REASONS: frozenset[str] = frozenset(
    {"user_response", "condition_satisfied", "system_action", "expired", "superseded"}
)

_CATEGORY_WEIGHTS: dict[str, float] = {
    "constitution": 120.0,
    "enforcement_warning": 115.0,
    "user_reminder": 100.0,
    "deadline": 95.0,
    "constitution_uncertain": 80.0,
    "behavioral_drift": 65.0,
    "behavioral_observation": 60.0,
    "task_progress": 55.0,
    "health_recovery": 50.0,
    "goal_priority": 40.0,
    "relationship_reminder": 35.0,
    "opportunity": 30.0,
    "daily_greeting": 20.0,
    "scheduler_summary": 15.0,
}

_URGENCY_WEIGHTS: dict[str, float] = {"high": 40.0, "medium": 20.0, "low": 5.0}


@dataclass(frozen=True)
class CooldownDecision:
    decision: str  # allow | suppress | queue
    reason: str


def compute_priority_score(
    *,
    category: str,
    urgency: str,
    level: int,
    is_critical: bool = False,
    deadline_hours_left: float | None = None,
    duration_seconds: int = 0,
) -> float:
    """Deterministically rank interventions using severity, category, deadline, and duration."""
    score = _CATEGORY_WEIGHTS.get((category or "general").lower(), 25.0)
    score += _URGENCY_WEIGHTS.get((urgency or "low").lower(), 5.0)
    score += float(max(0, level)) * 10.0
    if is_critical:
        score += 1000.0
    if deadline_hours_left is not None:
        if deadline_hours_left <= 2:
            score += 75.0
        elif deadline_hours_left <= 6:
            score += 45.0
        elif deadline_hours_left <= 24:
            score += 20.0
    if duration_seconds > 0:
        score += min(25.0, float(duration_seconds) / 60.0)
    return round(score, 2)


def evaluate_delivery_policy(
    db: Session | None = None,
    *,
    cooldown_key: str = "default",
    same_event: bool = False,
    in_cooldown: bool | None = None,
    quiet_hours: bool = False,
    urgent_bypass: bool = False,
    cooldown_minutes: int = 30,
) -> CooldownDecision:
    """Deterministic cooldown & quiet-hours policy matching det-011 and det-012."""
    now = utc_now()

    active_cooldown = in_cooldown
    if active_cooldown is None and db is not None:
        row = db.query(CooldownEntry).filter(CooldownEntry.cooldown_key == cooldown_key).first()
        expires = ensure_utc(row.expires_at) if row else None
        active_cooldown = bool(expires is not None and expires > now)

    if same_event and active_cooldown and not urgent_bypass:
        return CooldownDecision("suppress", "Same unchanged condition suppressed during active cooldown")

    if quiet_hours and not urgent_bypass:
        return CooldownDecision("queue", "Non-urgent intervention queued during quiet hours")

    if db is not None and cooldown_minutes > 0:
        row = db.query(CooldownEntry).filter(CooldownEntry.cooldown_key == cooldown_key).first()
        expires_at = now + timedelta(minutes=cooldown_minutes)
        if row is None:
            db.add(CooldownEntry(cooldown_key=cooldown_key, expires_at=expires_at))
        else:
            row.expires_at = expires_at
        db.flush()

    return CooldownDecision("allow", "Intervention allowed for immediate delivery")


def _category_label(category: str) -> str:
    return INTERVENTION_CATEGORY_LABELS.get(
        category,
        (category or "general").replace("_", " ").strip().title() or "Check-in",
    )


def _build_intervention_msg_meta(iv: Intervention) -> dict[str, Any]:
    return {
        "kind": "intervention",
        "intervention_id": iv.id,
        "category": iv.category,
        "category_label": _category_label(iv.category),
        "level": iv.level,
        "urgency": iv.urgency,
        "lifecycle_state": iv.lifecycle_state,
        "is_critical": bool(iv.is_critical),
        "version": int(iv.version or 1),
        "requires_response": bool(iv.requires_response),
        "resolution_reason": iv.resolution_reason,
        "resolved_at": iv.resolved_at.isoformat() if iv.resolved_at else None,
        "explanation": iv.explanation or "",
        "source_context": dict(iv.source_context or {}),
    }


def _find_intervention_message(db: Session, iv: Intervention) -> Message | None:
    if iv.message_id:
        msg = db.query(Message).filter(Message.id == iv.message_id).first()
        if msg is not None:
            return msg
    recent = (
        db.query(Message)
        .filter(Message.message_type == "intervention")
        .order_by(Message.created_at.desc())
        .limit(40)
        .all()
    )
    for m in recent:
        meta = m.metadata_json if isinstance(m.metadata_json, dict) else {}
        if meta.get("intervention_id") == iv.id:
            iv.message_id = m.id
            db.flush()
            return m
    return None


def sync_intervention_message_in_place(db: Session, iv: Intervention) -> Message | None:
    """Update existing Daily Chat message for an intervention without flooding duplicate chat messages."""
    msg = _find_intervention_message(db, iv)
    if msg is None:
        return None
    msg.content = iv.message
    msg.message_type = "intervention"
    msg.metadata_json = _build_intervention_msg_meta(iv)
    flag_modified(msg, "metadata_json")
    db.flush()
    return msg


def post_intervention_to_chat(
    db: Session,
    intervention: Intervention,
    *,
    start_new_conversation: bool = False,
    active_window_minutes: int = 30,
) -> tuple[Conversation, Message, bool]:
    """Route EVERY delivered Pacteus intervention exclusively into Daily Chat."""
    del start_new_conversation, active_window_minutes  # Interventions never spawn or target other threads
    existing_msg = _find_intervention_message(db, intervention)
    if existing_msg is not None:
        existing_msg.content = intervention.message
        existing_msg.message_type = "intervention"
        existing_msg.metadata_json = _build_intervention_msg_meta(intervention)
        flag_modified(existing_msg, "metadata_json")
        conv = db.query(Conversation).filter(Conversation.id == existing_msg.conversation_id).first()
        if conv is not None:
            conv.updated_at = utc_now()
        db.flush()
        return conv, existing_msg, False

    now = utc_now()
    src_date = (
        (intervention.source_context or {}).get("local_date")
        if isinstance(intervention.source_context, dict)
        else None
    )
    conv, is_new = chat_svc.ensure_daily_conversation(db, local_date=str(src_date) if src_date else None)
    msg = Message(
        conversation_id=conv.id,
        role="assistant",
        message_type="intervention",
        content=intervention.message,
        metadata_json=_build_intervention_msg_meta(intervention),
    )
    db.add(msg)
    conv.updated_at = now
    db.flush()
    intervention.message_id = msg.id
    db.flush()
    return conv, msg, is_new


def _append_history(iv: Intervention, *, event: str, note: str | None = None) -> None:
    hist = list(iv.history_json or [])
    hist.append(
        {
            "version": int(iv.version or 1),
            "event": event,
            "lifecycle_state": iv.lifecycle_state,
            "level": iv.level,
            "urgency": iv.urgency,
            "message": iv.message[:260],
            "note": note,
            "at": utc_now().isoformat(),
        }
    )
    iv.history_json = hist[-20:]
    flag_modified(iv, "history_json")


def _default_requires_response(category: str, message: str) -> bool:
    if category in {"daily_greeting", "constitution", "constitution_uncertain", "task_progress", "behavioral_drift", "user_reminder"}:
        return True
    return "?" in (message or "")[-220:]


def _get_current_active_intervention(db: Session, *, exclude_id: str | None = None) -> Intervention | None:
    q = db.query(Intervention).filter(Intervention.lifecycle_state.in_(["active", "updated"]))
    if exclude_id:
        q = q.filter(Intervention.id != exclude_id)
    return q.order_by(Intervention.is_critical.desc(), Intervention.priority_score.desc(), Intervention.created_at.desc()).first()


def _maybe_defer_interrupted_prompt(db: Session, conversation_id: str, preempted_iv: Intervention | None = None) -> None:
    """Preserve unanswered Pacteus question or preempted intervention prompt in deferred_obligations."""
    try:
        from app.companion import deferred as deferred_mgr
    except Exception:
        return

    if preempted_iv is not None and preempted_iv.requires_response and preempted_iv.message_id:
        deferred_mgr.defer_question(
            db,
            conversation_id=conversation_id,
            message_id=preempted_iv.message_id,
            question_text=preempted_iv.message,
            context_summary=f"Preempted intervention ({preempted_iv.category})",
            reason="preempted_by_critical_intervention",
            priority=int(min(90, max(30, (preempted_iv.priority_score or 50) / 2))),
        )
        return

    state_row = db.query(CompanionState).filter(CompanionState.conversation_id == conversation_id).first()
    if state_row and state_row.requires_response and state_row.current_message_id:
        msg = db.query(Message).filter(Message.id == state_row.current_message_id).first()
        if msg is not None and msg.message_type == "assistant" and "?" in (msg.content or ""):
            deferred_mgr.defer_question(
                db,
                conversation_id=conversation_id,
                message_id=msg.id,
                question_text=msg.content,
                context_summary="Conversation interrupted by active intervention",
                reason="interrupted_by_intervention",
                priority=60,
            )


def _activate_and_deliver(
    db: Session,
    item: Intervention,
    *,
    is_update: bool = False,
) -> tuple[Conversation, Message, bool]:
    conv, msg, is_new = post_intervention_to_chat(db, item)
    from app.companion import state_manager as comp_mgr

    summary_txt, is_summary = comp_mgr.summarize_for_bubble(item.message, is_intervention=True)
    comp_mgr.sync_companion_state(
        db,
        conversation_id=conv.id,
        message=msg,
        display_text=summary_txt,
        is_summary_in_chat=is_summary,
        requires_response=bool(item.requires_response),
        response_prompt="Reply to Pacteus..." if item.requires_response else None,
        active_intervention=item,
        event_hint="waking" if (item.category == "daily_greeting" and not is_update) else None,
    )
    event_name = "intervention.updated" if is_update else "intervention.delivered"
    sse_broker.publish(
        event_name,
        {
            "id": item.id,
            "level": item.level,
            "message": item.message,
            "category": item.category,
            "lifecycle_state": item.lifecycle_state,
            "version": int(item.version or 1),
            "is_critical": bool(item.is_critical),
            "requires_response": bool(item.requires_response),
            "explanation": item.explanation,
            "source_context": item.source_context,
            "conversation_id": conv.id,
            "conversation_kind": conv.kind,
            "message_id": msg.id,
            "is_new_conversation": is_new,
        },
    )
    return conv, msg, is_new


def promote_next_pending_intervention(db: Session) -> Intervention | None:
    """Activate the highest-priority pending intervention when no active intervention blocks Daily Chat."""
    if _get_current_active_intervention(db) is not None:
        return None
    next_iv = (
        db.query(Intervention)
        .filter(
            Intervention.lifecycle_state == "pending",
            Intervention.decision.in_(["notify", "queue"]),
        )
        .order_by(
            Intervention.is_critical.desc(),
            Intervention.priority_score.desc(),
            Intervention.created_at.asc(),
        )
        .first()
    )
    if next_iv is None:
        return None
    next_iv.lifecycle_state = "active"
    next_iv.decision = "notify"
    next_iv.updated_at = utc_now()
    _append_history(next_iv, event="promoted_from_queue")
    db.flush()
    _activate_and_deliver(db, next_iv, is_update=False)
    return next_iv


def resolve_intervention(
    db: Session,
    intervention_id: str,
    *,
    reason: str = "user_response",
    actor: str = "system",
    note: str | None = None,
) -> Intervention:
    """Resolve an intervention cleanly with explicit audit trail and promote any next pending item."""
    if reason not in RESOLUTION_REASONS:
        allowed = ", ".join(sorted(RESOLUTION_REASONS))
        raise ValueError(f"Unsupported resolution reason '{reason}'. Allowed: {allowed}")
    iv = db.query(Intervention).filter(Intervention.id == intervention_id).first()
    if iv is None:
        raise ValueError(f"Intervention '{intervention_id}' not found")

    now = utc_now()
    iv.lifecycle_state = "resolved"
    iv.resolution_reason = reason
    iv.resolved_at = now
    iv.requires_response = False
    iv.updated_at = now
    _append_history(iv, event=f"resolved:{reason}", note=f"by={actor}" + (f" ({note})" if note else ""))
    db.flush()
    sync_intervention_message_in_place(db, iv)

    sse_broker.publish(
        "intervention.resolved",
        {
            "id": iv.id,
            "category": iv.category,
            "lifecycle_state": iv.lifecycle_state,
            "resolution_reason": reason,
            "resolved_at": now.isoformat(),
            "conversation_id": chat_svc.ensure_daily_conversation(db)[0].id,
            "message_id": iv.message_id,
        },
    )

    promoted = promote_next_pending_intervention(db)
    if promoted is None:
        from app.companion import state_manager as comp_mgr

        # Refresh companion state so waiting response prompt disappears cleanly
        comp_mgr.sync_companion_state(
            db,
            active_intervention=None,
            requires_response=False,
            event_hint="happy" if reason in {"user_response", "condition_satisfied"} else None,
        )
    return iv


def dismiss_intervention(
    db: Session,
    intervention_id: str,
    *,
    actor: str = "user",
    note: str | None = None,
) -> Intervention:
    """Dismiss a non-critical intervention; policy blocks dismissing critical Constitution violations."""
    iv = db.query(Intervention).filter(Intervention.id == intervention_id).first()
    if iv is None:
        raise ValueError(f"Intervention '{intervention_id}' not found")
    if iv.is_critical and iv.category == "constitution":
        raise PermissionError("Critical Constitution violations cannot be dismissed directly; handle the rule violation.")

    now = utc_now()
    iv.lifecycle_state = "dismissed"
    iv.resolution_reason = "user_dismissed"
    iv.resolved_at = now
    iv.requires_response = False
    iv.updated_at = now
    _append_history(iv, event="dismissed", note=f"by={actor}" + (f" ({note})" if note else ""))
    db.flush()
    sync_intervention_message_in_place(db, iv)

    sse_broker.publish(
        "intervention.resolved",
        {
            "id": iv.id,
            "category": iv.category,
            "lifecycle_state": iv.lifecycle_state,
            "resolution_reason": "user_dismissed",
            "resolved_at": now.isoformat(),
            "conversation_id": chat_svc.ensure_daily_conversation(db)[0].id,
            "message_id": iv.message_id,
        },
    )

    promoted = promote_next_pending_intervention(db)
    if promoted is None:
        from app.companion import state_manager as comp_mgr

        comp_mgr.sync_companion_state(db, active_intervention=None, requires_response=False)
    return iv


def upsert_intervention(
    db: Session,
    *,
    dedupe_key: str | None = None,
    category: str,
    level: int,
    urgency: str,
    message: str,
    explanation: str = "",
    trigger_event_id: str | None = None,
    rule_id: str | None = None,
    cooldown_key: str | None = None,
    same_event: bool = False,
    quiet_hours: bool = False,
    urgent_bypass: bool = False,
    is_critical: bool | None = None,
    requires_response: bool | None = None,
    deadline_hours_left: float | None = None,
    duration_seconds: int = 0,
    source_context: dict[str, Any] | None = None,
    max_chars: int = 500,
    force_decision: str | None = None,
    cooldown_reason_override: str | None = None,
    cooldown_minutes: int = 30,
) -> Intervention:
    """
    Create or update-in-place a canonical intervention with deduplication, priority ranking,
    single-active presentation, and critical preemption.
    """
    now = utc_now()
    safe_level = max(0, min(3, level))
    critical = (
        bool(is_critical)
        if is_critical is not None
        else bool(
            urgent_bypass
            or (category == "constitution" and (urgency == "high" or safe_level >= 3))
            or (category == "deadline" and deadline_hours_left is not None and deadline_hours_left <= 2)
        )
    )
    score = compute_priority_score(
        category=category,
        urgency=urgency,
        level=safe_level,
        is_critical=critical,
        deadline_hours_left=deadline_hours_left,
        duration_seconds=duration_seconds,
    )
    clipped_msg = message[:max_chars]
    req_resp = _default_requires_response(category, clipped_msg) if requires_response is None else bool(requires_response)

    # Supersede older unresolved health_recovery nudges so soft hourly check-ins never pile up
    if category == "health_recovery":
        stale_health = (
            db.query(Intervention)
            .filter(
                Intervention.category == "health_recovery",
                Intervention.lifecycle_state.in_(UNRESOLVED_LIFECYCLE_STATES),
            )
            .all()
        )
        for sh in stale_health:
            if dedupe_key and sh.dedupe_key == dedupe_key:
                continue
            sh.lifecycle_state = "superseded"
            sh.resolution_reason = "superseded"
            sh.resolved_at = now
            sh.requires_response = False
            sh.updated_at = now
            sync_intervention_message_in_place(db, sh)
        db.flush()

    # A new day's daily_greeting supersedes any stale greeting from an earlier day
    if category == "daily_greeting":
        stale_greetings = (
            db.query(Intervention)
            .filter(
                Intervention.category == "daily_greeting",
                Intervention.lifecycle_state.in_(UNRESOLVED_LIFECYCLE_STATES),
            )
            .all()
        )
        for sg in stale_greetings:
            if cooldown_key and sg.cooldown_decision and sg.source_context and sg.source_context.get("local_date") == (source_context or {}).get("local_date"):
                continue
            sg.lifecycle_state = "superseded"
            sg.resolution_reason = "superseded"
            sg.resolved_at = now
            sg.requires_response = False
            sg.updated_at = now
            sync_intervention_message_in_place(db, sg)
        db.flush()

    # 1. Consolidate / update-in-place when an unresolved intervention shares the same dedupe_key
    if dedupe_key:
        existing = (
            db.query(Intervention)
            .filter(
                Intervention.dedupe_key == dedupe_key,
                Intervention.lifecycle_state.in_(UNRESOLVED_LIFECYCLE_STATES),
            )
            .order_by(Intervention.created_at.desc())
            .first()
        )
        if existing is not None:
            _append_history(existing, event="updated")
            existing.version = int(existing.version or 1) + 1
            existing.trigger_event_id = trigger_event_id or existing.trigger_event_id
            existing.level = max(int(existing.level or 0), safe_level)
            existing.urgency = urgency or existing.urgency
            existing.message = clipped_msg
            existing.explanation = explanation or existing.explanation
            existing.priority_score = max(float(existing.priority_score or 0.0), score)
            existing.is_critical = bool(existing.is_critical or critical)
            existing.requires_response = req_resp
            existing.source_context = {**dict(existing.source_context or {}), **dict(source_context or {})}
            flag_modified(existing, "source_context")
            existing.updated_at = now
            if force_decision:
                existing.decision = force_decision
            elif safe_level > 0:
                existing.decision = "notify"

            if existing.lifecycle_state in {"active", "updated"}:
                existing.lifecycle_state = "updated"
                db.flush()
                if existing.decision == "notify":
                    _activate_and_deliver(db, existing, is_update=True)
                else:
                    sync_intervention_message_in_place(db, existing)
                return existing

            # Existing was pending: check if escalated priority can now preempt active slot
            cur_active = _get_current_active_intervention(db, exclude_id=existing.id)
            if existing.decision == "notify" and (
                cur_active is None
                or (existing.is_critical and not cur_active.is_critical)
                or (existing.priority_score > (cur_active.priority_score or 0.0) + 5.0 and not cur_active.is_critical)
            ):
                if cur_active is not None:
                    cur_active.lifecycle_state = "pending"
                    cur_active.updated_at = now
                    sync_intervention_message_in_place(db, cur_active)
                    daily_conv, _ = chat_svc.ensure_daily_conversation(db)
                    _maybe_defer_interrupted_prompt(db, daily_conv.id, preempted_iv=cur_active)
                existing.lifecycle_state = "active"
                db.flush()
                _activate_and_deliver(db, existing, is_update=False)
                return existing

            db.flush()
            return existing

    # 2. Evaluate delivery policy for newly discovered intervention
    if force_decision is not None:
        final_decision = force_decision
        policy_reason = cooldown_reason_override or "Evaluated by pipeline policy"
    else:
        policy = evaluate_delivery_policy(
            db,
            cooldown_key=cooldown_key or f"{category}:{rule_id or dedupe_key or 'general'}",
            same_event=same_event,
            quiet_hours=quiet_hours,
            urgent_bypass=urgent_bypass or critical,
            cooldown_minutes=cooldown_minutes,
        )
        decision_map = {"allow": "notify" if safe_level > 0 else "record", "suppress": "suppress", "queue": "queue"}
        final_decision = decision_map[policy.decision]
        policy_reason = policy.reason

    item = Intervention(
        trigger_event_id=trigger_event_id,
        rule_id=rule_id,
        category=category,
        level=safe_level,
        urgency=urgency,
        decision=final_decision,
        message=clipped_msg,
        explanation=explanation,
        cooldown_decision=policy_reason,
        source_context=dict(source_context or {}),
        lifecycle_state="pending" if final_decision == "queue" else ("resolved" if final_decision in {"record", "suppress"} else "active"),
        dedupe_key=dedupe_key,
        priority_score=score,
        is_critical=critical,
        requires_response=req_resp if final_decision in {"notify", "queue"} else False,
        version=1,
        history_json=[
            {
                "version": 1,
                "event": "created",
                "lifecycle_state": "active" if final_decision == "notify" else "pending",
                "level": safe_level,
                "urgency": urgency,
                "message": clipped_msg[:260],
                "at": now.isoformat(),
            }
        ],
    )
    db.add(item)
    db.flush()

    if final_decision == "notify":
        cur_active = _get_current_active_intervention(db, exclude_id=item.id)
        if cur_active is not None:
            can_preempt = (critical and not cur_active.is_critical) or (
                score > (cur_active.priority_score or 0.0) + 5.0 and not cur_active.is_critical
            )
            if can_preempt:
                cur_active.lifecycle_state = "pending"
                cur_active.updated_at = now
                sync_intervention_message_in_place(db, cur_active)
                daily_conv, _ = chat_svc.ensure_daily_conversation(db)
                _maybe_defer_interrupted_prompt(db, daily_conv.id, preempted_iv=cur_active)
                item.lifecycle_state = "active"
                db.flush()
                _activate_and_deliver(db, item, is_update=False)
            else:
                # Hold in pending queue (only 1 active blocking intervention in CompanionState),
                # while recording the distinct notified event once in Daily Chat history.
                item.lifecycle_state = "pending"
                db.flush()
                conv, chat_msg, is_new = post_intervention_to_chat(db, item)
                sse_broker.publish(
                    "intervention.delivered",
                    {
                        "id": item.id,
                        "level": item.level,
                        "message": item.message,
                        "category": item.category,
                        "lifecycle_state": item.lifecycle_state,
                        "version": int(item.version or 1),
                        "is_critical": bool(item.is_critical),
                        "requires_response": bool(item.requires_response),
                        "explanation": item.explanation,
                        "source_context": item.source_context,
                        "conversation_id": conv.id,
                        "conversation_kind": conv.kind,
                        "message_id": chat_msg.id,
                        "is_new_conversation": is_new,
                    },
                )
                from app.companion import state_manager as comp_mgr

                comp_mgr.sync_companion_state(db)
        else:
            daily_conv, _ = chat_svc.ensure_daily_conversation(db)
            if req_resp:
                _maybe_defer_interrupted_prompt(db, daily_conv.id, preempted_iv=None)
            item.lifecycle_state = "active"
            db.flush()
            _activate_and_deliver(db, item, is_update=False)
    elif final_decision == "queue":
        from app.companion import state_manager as comp_mgr

        comp_mgr.sync_companion_state(db)

    return item


def create_intervention(
    db: Session,
    *,
    category: str,
    level: int,
    urgency: str,
    message: str,
    explanation: str = "",
    trigger_event_id: str | None = None,
    rule_id: str | None = None,
    cooldown_key: str | None = None,
    same_event: bool = False,
    quiet_hours: bool = False,
    urgent_bypass: bool = False,
    source_context: dict[str, Any] | None = None,
    max_chars: int = 500,
    dedupe_key: str | None = None,
    is_critical: bool | None = None,
    requires_response: bool | None = None,
    cooldown_minutes: int = 30,
) -> Intervention:
    """Backward-compatible wrapper delegating into unified lifecycle/priority manager."""
    return upsert_intervention(
        db,
        dedupe_key=dedupe_key,
        category=category,
        level=level,
        urgency=urgency,
        message=message,
        explanation=explanation,
        trigger_event_id=trigger_event_id,
        rule_id=rule_id,
        cooldown_key=cooldown_key,
        same_event=same_event,
        quiet_hours=quiet_hours,
        urgent_bypass=urgent_bypass,
        is_critical=is_critical,
        requires_response=requires_response,
        source_context=source_context,
        max_chars=max_chars,
        cooldown_minutes=cooldown_minutes,
    )


def list_interventions(db: Session, limit: int = 50) -> list[Intervention]:
    return db.query(Intervention).order_by(Intervention.created_at.desc()).limit(limit).all()


def list_intervention_queue(db: Session) -> dict[str, Any]:
    active = _get_current_active_intervention(db)
    pending = (
        db.query(Intervention)
        .filter(Intervention.lifecycle_state == "pending")
        .order_by(Intervention.is_critical.desc(), Intervention.priority_score.desc(), Intervention.created_at.asc())
        .all()
    )
    return {"active": active, "pending": pending}


def record_feedback(
    db: Session,
    *,
    intervention_id: str,
    response: str,
    note: str | None = None,
) -> InterventionFeedback:
    item = db.query(Intervention).filter(Intervention.id == intervention_id).first()
    if item is None:
        raise ValueError(f"Intervention '{intervention_id}' not found")
    fb = InterventionFeedback(
        intervention_id=intervention_id,
        response=response,
        note=note,
    )
    db.add(fb)
    db.flush()
    if response == "accepted" and item.lifecycle_state in UNRESOLVED_LIFECYCLE_STATES:
        resolve_intervention(db, item.id, reason="user_response", actor="user", note=note)
    elif response == "dismissed" and item.lifecycle_state in UNRESOLVED_LIFECYCLE_STATES:
        if not (item.is_critical and item.category == "constitution"):
            dismiss_intervention(db, item.id, actor="user", note=note)
    return fb
