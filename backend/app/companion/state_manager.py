"""Canonical Companion State Manager projecting Daily Chat & Mascot state to all UIs."""
from __future__ import annotations

import re
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.chat import service as chat_svc
from app.config import settings as app_cfg
from app.identity import service as identity_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import (
    CompanionState,
    Conversation,
    DeferredObligation,
    Intervention,
    Message,
    Task,
    TaskEngagement,
)
from app.infrastructure.sse import sse_broker
from app.infrastructure.telemetry import get_or_create_settings

VALID_MASCOT_STATES: frozenset[str] = frozenset(
    {
        "sleeping",
        "waking",
        "idle",
        "listening",
        "thinking",
        "curious",
        "patient",
        "concerned",
        "impatient",
        "happy",
        "angry",
        "celebrating",
        "working",
    }
)

ACTIVE_ENGAGEMENT_STATES: tuple[str, ...] = (
    "awaiting_selection",
    "awaiting_acceptance",
    "focused",
    "progress_check_due",
    "awaiting_progress_response",
    "paused",
)

_SENTINEL = object()
_LIST_ITEM_RE = re.compile(r"(?m)^\s*(?:[-*•]|\d+[.)])\s+")


def summarize_for_bubble(
    full_text: str,
    *,
    is_intervention: bool = False,
    concise_override: str | None = None,
) -> tuple[str, bool]:
    """
    Project a Daily Chat message into the persistent companion bubble.

    Returns `(display_text, is_summary_in_chat)`.
    Detailed multi-item lists or long explanations stay in Daily Chat and display
    `"Answered in the chat!"` (or a concise preview) in the minimized bubble.
    """
    clean_full = re.sub(r"\s+", " ", (full_text or "").strip())
    if concise_override and concise_override.strip():
        short = re.sub(r"\s+", " ", concise_override.strip())[:160]
        return short, len(clean_full) > len(short) + 25

    if not clean_full:
        return "I'm here whenever you need me.", False

    raw = (full_text or "").strip()
    has_list = len(_LIST_ITEM_RE.findall(raw)) >= 2
    has_multi_para = raw.count("\n\n") >= 1 and len(clean_full) > 150

    if not is_intervention and (has_list or has_multi_para or len(clean_full) > 165):
        return "Answered in the chat!", True

    if is_intervention and len(clean_full) > 165:
        first_sentence = re.split(r"(?<=[.!?])\s+", clean_full, maxsplit=1)[0]
        if 12 <= len(first_sentence) <= 160:
            return first_sentence, True
        return clean_full[:157].rstrip() + "…", True

    return clean_full, False


def text_invites_response(text: str | None) -> bool:
    """Return True when a Pacteus message asks the user a direct question."""
    if not text:
        return False
    return "?" in text.strip()[-260:]


def _is_sleeping_hour(db: Session, now: datetime) -> bool:
    st = get_or_create_settings(db)
    profile = identity_svc.get_or_create_profile(db)
    tz = ZoneInfo(profile.timezone or app_cfg.default_timezone)
    local_hour = now.astimezone(tz).hour
    q_start = st.quiet_hours_start
    q_end = st.quiet_hours_end
    if q_start is not None and q_end is not None:
        if q_start <= q_end and q_start <= local_hour < q_end:
            return True
        if q_start > q_end and (local_hour >= q_start or local_hour < q_end):
            return True
    return local_hour >= 23 or local_hour < 5


def derive_mascot_state(
    db: Session,
    *,
    active_intervention: Intervention | None = None,
    active_engagement: TaskEngagement | None = None,
    requires_response: bool = False,
    event_hint: str | None = None,
    now_utc: datetime | None = None,
) -> str:
    """Deterministically resolve mascot expression strictly from backend conversation & system state."""
    now = now_utc or utc_now()

    # Serious rule violations always reflect concern/anger regardless of subtle hints
    if active_intervention is not None and active_intervention.lifecycle_state in {"active", "updated"}:
        cat = (active_intervention.category or "").lower()
        if cat == "constitution":
            return "angry" if (active_intervention.is_critical or active_intervention.level >= 3) else "concerned"
        if cat in {"constitution_uncertain", "behavioral_drift", "behavioral_observation", "enforcement_warning", "health_recovery"}:
            return "concerned"
        if cat == "task_progress":
            created = ensure_utc(active_intervention.updated_at or active_intervention.created_at) or now
            wait_mins = max(0.0, (now - created).total_seconds() / 60.0)
            if wait_mins >= 25.0:
                return "impatient"
            if wait_mins >= 10.0:
                return "concerned"
            return "patient"
        if cat == "daily_greeting":
            if event_hint == "waking":
                return "waking"
            return "curious" if requires_response else "happy"
        if requires_response:
            return "curious"

    if event_hint and event_hint in VALID_MASCOT_STATES:
        return event_hint

    if active_engagement is not None:
        if active_engagement.state == "completed":
            return "celebrating"
        if active_engagement.state in {"awaiting_selection", "awaiting_acceptance", "awaiting_progress_response"}:
            return "curious" if requires_response else "patient"
        if active_engagement.state == "focused":
            return "working"
        if active_engagement.state == "progress_check_due":
            return "patient"

    if requires_response:
        return "curious"

    if _is_sleeping_hour(db, now):
        return "sleeping"

    return "idle"


def _get_active_intervention(db: Session) -> Intervention | None:
    return (
        db.query(Intervention)
        .filter(Intervention.lifecycle_state.in_(["active", "updated"]))
        .order_by(Intervention.is_critical.desc(), Intervention.priority_score.desc(), Intervention.created_at.desc())
        .first()
    )


def _get_active_engagement(db: Session) -> TaskEngagement | None:
    return (
        db.query(TaskEngagement)
        .filter(TaskEngagement.state.in_(ACTIVE_ENGAGEMENT_STATES))
        .order_by(TaskEngagement.updated_at.desc())
        .first()
    )


def get_or_restore_companion_state(db: Session, *, now_utc: datetime | None = None) -> CompanionState:
    """
    Ensure the singleton CompanionState exists and accurately reflects persisted
    Daily Chat, active interventions, and active task engagement (restart-safe).
    """
    now = now_utc or utc_now()
    conv, _created = chat_svc.ensure_daily_conversation(db, now_utc=now)
    st_row = get_or_create_settings(db)
    mode = str(getattr(st_row, "intervention_mode", "balanced") or "balanced")

    row = db.query(CompanionState).order_by(CompanionState.updated_at.desc()).first()
    active_iv = _get_active_intervention(db)
    active_eng = _get_active_engagement(db)

    latest_daily_msg = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id, Message.role == "assistant")
        .order_by(Message.created_at.desc())
        .first()
    )
    latest_any_msg = (
        db.query(Message)
        .filter(Message.conversation_id == conv.id)
        .order_by(Message.created_at.desc())
        .first()
    )

    if row is None:
        row = CompanionState(
            conversation_id=conv.id,
            daily_date=conv.daily_date,
            intervention_mode=mode,
            mascot_state="sleeping" if _is_sleeping_hour(db, now) else "idle",
        )
        db.add(row)
        db.flush()

    changed = False
    if row.conversation_id != conv.id:
        row.conversation_id = conv.id
        row.daily_date = conv.daily_date
        changed = True
    if row.intervention_mode != mode:
        row.intervention_mode = mode
        changed = True

    desired_iv_id = active_iv.id if active_iv is not None else None
    if row.active_intervention_id != desired_iv_id:
        row.active_intervention_id = desired_iv_id
        changed = True

    desired_eng_id = active_eng.id if active_eng is not None else None
    if row.active_engagement_id != desired_eng_id:
        row.active_engagement_id = desired_eng_id
        changed = True

    # Reconcile bubble projection on restart or stale state
    iv_msg = (
        db.query(Message).filter(Message.id == active_iv.message_id).first()
        if active_iv is not None and active_iv.message_id
        else None
    )
    latest_is_newer_than_iv = bool(
        active_iv is not None
        and latest_daily_msg is not None
        and (iv_msg is None or (ensure_utc(latest_daily_msg.created_at) or now) > (ensure_utc(active_iv.updated_at) or now))
        and row.current_message_id == latest_daily_msg.id
    )
    if active_iv is not None and not latest_is_newer_than_iv:
        target_iv_msg = iv_msg or latest_daily_msg
        req_resp = bool(active_iv.requires_response)
        summary_txt, is_summary = summarize_for_bubble(active_iv.message, is_intervention=True)
        if not row.display_text or row.current_message_id != (target_iv_msg.id if target_iv_msg else row.current_message_id) or row.requires_response != req_resp:
            row.current_message_id = target_iv_msg.id if target_iv_msg else row.current_message_id
            row.display_text = summary_txt
            row.is_summary_in_chat = is_summary
            row.requires_response = req_resp
            row.response_prompt = "Reply to Pacteus..." if req_resp else None
            changed = True
    elif latest_daily_msg is not None:
        # If user already replied after the latest assistant message and no active intervention remains,
        # keep current bubble if it matches latest_daily_msg or update from latest_daily_msg.
        if row.current_message_id != latest_daily_msg.id:
            is_iv_msg = latest_daily_msg.message_type == "intervention" or (
                isinstance(latest_daily_msg.metadata_json, dict) and latest_daily_msg.metadata_json.get("kind") == "intervention"
            )
            summary_txt, is_summary = summarize_for_bubble(latest_daily_msg.content, is_intervention=is_iv_msg)
            user_already_replied = latest_any_msg is not None and latest_any_msg.id != latest_daily_msg.id and latest_any_msg.role == "user"
            req_resp = False if user_already_replied else text_invites_response(latest_daily_msg.content)
            row.current_message_id = latest_daily_msg.id
            row.display_text = summary_txt
            row.is_summary_in_chat = is_summary
            row.requires_response = req_resp
            row.response_prompt = "Reply to Pacteus..." if req_resp else None
            changed = True
        elif latest_any_msg is not None and latest_any_msg.role == "user" and row.requires_response:
            row.requires_response = False
            row.response_prompt = None
            changed = True
    elif not row.display_text:
        row.display_text = "Pacteus is ready whenever you want to plan or focus."
        row.requires_response = False
        row.is_summary_in_chat = False
        changed = True

    derived_mascot = derive_mascot_state(
        db,
        active_intervention=active_iv,
        active_engagement=active_eng,
        requires_response=bool(row.requires_response),
        now_utc=now,
    )
    if row.mascot_state != derived_mascot and row.mascot_state not in {"waking", "celebrating", "happy"}:
        row.mascot_state = derived_mascot
        changed = True

    if changed:
        db.flush()
    return row


def sync_companion_state(
    db: Session,
    *,
    conversation_id: str | None = None,
    message: Message | None = None,
    display_text: str | None = None,
    is_summary_in_chat: bool | None = None,
    requires_response: bool | None = None,
    response_prompt: str | None | object = _SENTINEL,
    active_intervention: Intervention | None | object = _SENTINEL,
    active_engagement: TaskEngagement | None | object = _SENTINEL,
    mascot_state: str | None = None,
    event_hint: str | None = None,
    intervention_mode: str | None = None,
    publish: bool = True,
) -> CompanionState:
    """Update the single canonical CompanionState row and optionally broadcast SSE update."""
    now = utc_now()
    row = get_or_restore_companion_state(db, now_utc=now)
    st_row = get_or_create_settings(db)

    if conversation_id:
        row.conversation_id = conversation_id
        conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
        if conv and conv.daily_date:
            row.daily_date = conv.daily_date

    if message is not None:
        row.current_message_id = message.id
        row.conversation_id = message.conversation_id

    if display_text is not None:
        row.display_text = display_text[:280]
    if is_summary_in_chat is not None:
        row.is_summary_in_chat = bool(is_summary_in_chat)
    if requires_response is not None:
        row.requires_response = bool(requires_response)
    if response_prompt is not _SENTINEL:
        row.response_prompt = str(response_prompt)[:240] if response_prompt else None
    elif not row.requires_response:
        row.response_prompt = None
    elif not row.response_prompt:
        row.response_prompt = "Reply to Pacteus..."

    iv_obj = _get_active_intervention(db) if active_intervention is _SENTINEL else active_intervention
    row.active_intervention_id = iv_obj.id if isinstance(iv_obj, Intervention) else None

    eng_obj = _get_active_engagement(db) if active_engagement is _SENTINEL else active_engagement
    row.active_engagement_id = eng_obj.id if isinstance(eng_obj, TaskEngagement) else None

    row.intervention_mode = (
        str(intervention_mode).strip().lower()
        if intervention_mode
        else str(getattr(st_row, "intervention_mode", "balanced") or "balanced")
    )

    if mascot_state and mascot_state in VALID_MASCOT_STATES:
        row.mascot_state = mascot_state
    else:
        row.mascot_state = derive_mascot_state(
            db,
            active_intervention=iv_obj if isinstance(iv_obj, Intervention) else None,
            active_engagement=eng_obj if isinstance(eng_obj, TaskEngagement) else None,
            requires_response=bool(row.requires_response),
            event_hint=event_hint,
            now_utc=now,
        )

    row.updated_at = now
    db.flush()

    if publish:
        sse_broker.publish("companion.state_updated", serialize_companion_state(db, row))
    return row


def serialize_companion_state(db: Session, row: CompanionState) -> dict[str, Any]:
    """Return full API/SSE payload for Main Chat and Minimized Companion."""
    active_iv = (
        db.query(Intervention).filter(Intervention.id == row.active_intervention_id).first()
        if row.active_intervention_id
        else None
    )
    active_eng = (
        db.query(TaskEngagement).filter(TaskEngagement.id == row.active_engagement_id).first()
        if row.active_engagement_id
        else None
    )
    task_title: str | None = None
    task_status: str | None = None
    if active_eng is not None:
        task_row = db.query(Task).filter(Task.id == active_eng.task_id).first()
        if task_row is not None:
            task_title = task_row.title
            task_status = task_row.status

    pending_iv_count = (
        db.query(Intervention)
        .filter(Intervention.lifecycle_state == "pending")
        .count()
    )
    deferred_count = (
        db.query(DeferredObligation)
        .filter(
            DeferredObligation.conversation_id == row.conversation_id,
            DeferredObligation.status == "awaiting_response",
        )
        .count()
        if row.conversation_id
        else 0
    )

    return {
        "conversation_id": row.conversation_id,
        "daily_date": row.daily_date,
        "current_message_id": row.current_message_id,
        "display_text": row.display_text,
        "is_summary_in_chat": bool(row.is_summary_in_chat),
        "requires_response": bool(row.requires_response),
        "response_prompt": row.response_prompt,
        "mascot_state": row.mascot_state,
        "intervention_mode": row.intervention_mode,
        "pending_interventions_count": int(pending_iv_count),
        "deferred_count": int(deferred_count),
        "active_intervention": (
            {
                "id": active_iv.id,
                "category": active_iv.category,
                "level": active_iv.level,
                "urgency": active_iv.urgency,
                "lifecycle_state": active_iv.lifecycle_state,
                "is_critical": bool(active_iv.is_critical),
                "requires_response": bool(active_iv.requires_response),
                "version": int(active_iv.version or 1),
                "message": active_iv.message,
                "message_id": active_iv.message_id,
                "resolution_reason": active_iv.resolution_reason,
                "source_context": dict(active_iv.source_context or {}),
                "updated_at": active_iv.updated_at.isoformat() if active_iv.updated_at else None,
            }
            if active_iv is not None
            else None
        ),
        "active_engagement": (
            {
                "id": active_eng.id,
                "task_id": active_eng.task_id,
                "task_title": task_title,
                "task_status": task_status,
                "state": active_eng.state,
                "estimated_minutes": int(active_eng.estimated_minutes or 60),
                "expected_progress_pct": int(active_eng.expected_progress_pct or 0),
                "reported_progress_pct": int(active_eng.reported_progress_pct or 0),
                "reported_progress_note": active_eng.reported_progress_note,
                "check_count": int(active_eng.check_count or 0),
                "intervention_mode": active_eng.intervention_mode,
                "started_at": active_eng.started_at.isoformat() if active_eng.started_at else None,
                "last_check_at": active_eng.last_check_at.isoformat() if active_eng.last_check_at else None,
                "next_check_at": active_eng.next_check_at.isoformat() if active_eng.next_check_at else None,
            }
            if active_eng is not None
            else None
        ),
        "updated_at": row.updated_at.isoformat() if row.updated_at else None,
    }
