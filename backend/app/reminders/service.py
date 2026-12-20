"""Time-triggered Reminders service: persistence, snooze/dismiss lifecycle, and intervention firing."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import case
from sqlalchemy.orm import Session

from app.config import settings as app_cfg
from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.identity import service as identity_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import Intervention, Reminder
from app.infrastructure.sse import sse_broker
from app.integrations.os.notifications import send_native_notification
from app.interventions import service as intervention_svc
from app.permissions import service as permissions_svc

VALID_REMINDER_STATUSES: frozenset[str] = frozenset({"scheduled", "triggered", "dismissed", "cancelled"})
VALID_REMINDER_URGENCIES: frozenset[str] = frozenset({"low", "medium", "high"})


def _normalize_urgency(raw: str | None) -> str:
    val = (raw or "medium").strip().lower()
    return val if val in VALID_REMINDER_URGENCIES else "medium"


def _resolve_linked_intervention(db: Session, iv_id: str | None, *, reason: str, actor: str, note: str) -> None:
    if not iv_id:
        return
    iv = db.query(Intervention).filter(Intervention.id == iv_id).first()
    if iv is not None and iv.lifecycle_state in intervention_svc.UNRESOLVED_LIFECYCLE_STATES:
        intervention_svc.resolve_intervention(db, iv.id, reason=reason, actor=actor, note=note)


def create_reminder(
    db: Session,
    *,
    title: str,
    remind_at: datetime,
    message: str | None = None,
    urgency: str = "medium",
    recurrence: str | None = None,
    task_id: str | None = None,
    source_conversation_id: str | None = None,
    source_message_id: str | None = None,
    actor: str = "user",
) -> Reminder:
    """Create a scheduled time-triggered reminder."""
    clean_title = " ".join((title or "").split()).strip()[:240]
    if not clean_title:
        raise ValueError("Reminder title must not be empty")
    when = ensure_utc(remind_at)
    if when is None:
        raise ValueError("Reminder remind_at is required")

    clean_msg = (message or "").strip() or None
    urg = _normalize_urgency(urgency)

    rem = Reminder(
        title=clean_title,
        message=clean_msg,
        remind_at=when,
        status="scheduled",
        urgency=urg,
        recurrence=(recurrence or "").strip()[:32] or None,
        task_id=task_id,
        source_conversation_id=source_conversation_id,
        source_message_id=source_message_id,
    )
    db.add(rem)
    db.flush()

    permissions_svc.record_audit(
        db,
        "reminder.created",
        actor=actor,
        target=rem.id,
        allowed=True,
        details={"title": clean_title, "remind_at": when.isoformat(), "urgency": urg},
    )
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="reminder.created",
            source=actor,
            subject_id=rem.id,
            payload={"title": clean_title, "remind_at": when.isoformat(), "urgency": urg},
        ),
    )
    sse_broker.publish(
        "reminders.updated",
        {"action": "created", "id": rem.id, "status": rem.status, "remind_at": when.isoformat()},
    )
    return rem


def list_reminders(
    db: Session,
    *,
    status: str | None = None,
    include_past: bool = True,
) -> list[Reminder]:
    """List reminders ordered by scheduled upcoming first, then most recently updated."""
    q = db.query(Reminder)
    if status:
        q = q.filter(Reminder.status == status)
    elif not include_past:
        q = q.filter(Reminder.status == "scheduled")

    if status == "scheduled":
        return q.order_by(Reminder.remind_at.asc(), Reminder.created_at.asc()).all()

    sched_rank = case((Reminder.status == "scheduled", 0), else_=1)
    return (
        q.order_by(
            sched_rank.asc(),
            case((Reminder.status == "scheduled", Reminder.remind_at), else_=None).asc().nulls_last(),
            Reminder.updated_at.desc(),
        )
        .all()
    )


def get_reminder(db: Session, reminder_id: str) -> Reminder:
    rem = db.query(Reminder).filter(Reminder.id == reminder_id).first()
    if rem is None:
        raise ValueError(f"Reminder '{reminder_id}' not found")
    return rem


def update_reminder(
    db: Session,
    reminder_id: str,
    updates: dict[str, Any],
    *,
    actor: str = "user",
) -> Reminder:
    """Update reminder fields and re-arm if rescheduled into the future."""
    rem = get_reminder(db, reminder_id)
    now = utc_now()

    if "title" in updates and updates["title"] is not None:
        clean_title = " ".join(str(updates["title"]).split()).strip()[:240]
        if not clean_title:
            raise ValueError("Reminder title must not be empty")
        rem.title = clean_title
    if "message" in updates:
        raw_msg = updates["message"]
        rem.message = (str(raw_msg).strip() or None) if raw_msg is not None else None
    if "urgency" in updates and updates["urgency"] is not None:
        rem.urgency = _normalize_urgency(str(updates["urgency"]))
    if "recurrence" in updates:
        raw_rec = updates["recurrence"]
        rem.recurrence = (str(raw_rec).strip()[:32] or None) if raw_rec is not None else None

    explicit_status = updates.get("status")
    if "remind_at" in updates and updates["remind_at"] is not None:
        new_when = ensure_utc(updates["remind_at"])
        if new_when is not None:
            rem.remind_at = new_when
            if explicit_status is None and new_when > now and rem.status in {"triggered", "dismissed", "cancelled"}:
                rem.status = "scheduled"
                rem.triggered_at = None

    if explicit_status is not None:
        st = str(explicit_status).strip().lower()
        if st not in VALID_REMINDER_STATUSES:
            raise ValueError(f"Invalid reminder status '{st}'")
        rem.status = st
        if st == "scheduled":
            rem.triggered_at = None

    rem.updated_at = now
    db.flush()

    permissions_svc.record_audit(
        db,
        "reminder.updated",
        actor=actor,
        target=rem.id,
        allowed=True,
        details={"status": rem.status, "remind_at": rem.remind_at.isoformat()},
    )
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="reminder.updated",
            source=actor,
            subject_id=rem.id,
            payload={"status": rem.status, "remind_at": rem.remind_at.isoformat()},
        ),
    )
    sse_broker.publish(
        "reminders.updated",
        {"action": "updated", "id": rem.id, "status": rem.status, "remind_at": rem.remind_at.isoformat()},
    )
    return rem


def cancel_reminder(db: Session, reminder_id: str, *, actor: str = "user") -> Reminder:
    """Cancel a scheduled/triggered reminder and supersede any unresolved linked intervention."""
    rem = get_reminder(db, reminder_id)
    now = utc_now()
    rem.status = "cancelled"
    rem.updated_at = now
    db.flush()

    _resolve_linked_intervention(
        db,
        rem.triggered_intervention_id,
        reason="superseded",
        actor=actor,
        note=f"Reminder '{rem.title}' cancelled",
    )
    permissions_svc.record_audit(
        db,
        "reminder.cancelled",
        actor=actor,
        target=rem.id,
        allowed=True,
        details={"title": rem.title},
    )
    sse_broker.publish("reminders.updated", {"action": "cancelled", "id": rem.id, "status": rem.status})
    return rem


def dismiss_reminder(db: Session, reminder_id: str, *, actor: str = "user") -> Reminder:
    """Dismiss a reminder and mark any active linked intervention resolved."""
    rem = get_reminder(db, reminder_id)
    now = utc_now()
    rem.status = "dismissed"
    rem.updated_at = now
    db.flush()

    _resolve_linked_intervention(
        db,
        rem.triggered_intervention_id,
        reason="user_response",
        actor=actor,
        note=f"Reminder '{rem.title}' dismissed",
    )
    permissions_svc.record_audit(
        db,
        "reminder.dismissed",
        actor=actor,
        target=rem.id,
        allowed=True,
        details={"title": rem.title},
    )
    sse_broker.publish("reminders.updated", {"action": "dismissed", "id": rem.id, "status": rem.status})
    return rem


def snooze_reminder(db: Session, reminder_id: str, *, minutes: int = 15, actor: str = "user") -> Reminder:
    """Push a reminder forward by N minutes and re-arm it as scheduled."""
    rem = get_reminder(db, reminder_id)
    now = utc_now()
    snooze_mins = max(1, int(minutes))
    rem.remind_at = now + timedelta(minutes=snooze_mins)
    rem.status = "scheduled"
    rem.triggered_at = None
    rem.updated_at = now
    db.flush()

    _resolve_linked_intervention(
        db,
        rem.triggered_intervention_id,
        reason="superseded",
        actor=actor,
        note=f"Snoozed by {snooze_mins}m",
    )
    permissions_svc.record_audit(
        db,
        "reminder.snoozed",
        actor=actor,
        target=rem.id,
        allowed=True,
        details={"title": rem.title, "minutes": snooze_mins, "remind_at": rem.remind_at.isoformat()},
    )
    sse_broker.publish(
        "reminders.updated",
        {"action": "snoozed", "id": rem.id, "status": rem.status, "remind_at": rem.remind_at.isoformat()},
    )
    return rem


def _format_local_time(dt: datetime, tz_name: str) -> str:
    try:
        tz = ZoneInfo(tz_name)
    except Exception:
        tz = ZoneInfo("UTC")
    utc_dt = ensure_utc(dt) or utc_now()
    local_dt = utc_dt.astimezone(tz)
    return local_dt.strftime("%H:%M")


def fire_due_reminders(
    db: Session,
    *,
    now_utc: datetime | None = None,
    send_os_notifications: bool = True,
) -> list[dict[str, Any]]:
    """Evaluate all due scheduled reminders and deliver proactive Daily Chat / Pacteus interventions."""
    now = ensure_utc(now_utc) or utc_now()
    due = (
        db.query(Reminder)
        .filter(Reminder.status == "scheduled", Reminder.remind_at <= now)
        .order_by(Reminder.remind_at.asc())
        .all()
    )
    if not due:
        return []

    profile = identity_svc.get_or_create_profile(db)
    tz_name = profile.timezone or app_cfg.default_timezone
    fired: list[dict[str, Any]] = []

    for r in due:
        local_time_label = _format_local_time(r.remind_at, tz_name)
        msg_text = f"`Reminder` {r.title}"
        if r.message and r.message.strip().lower() != r.title.strip().lower():
            candidate = f"{msg_text} — {r.message.strip()}"
            if len(candidate) <= 235:
                msg_text = candidate
        if not msg_text.rstrip().endswith("?"):
            prompt_suffix = " Ready to switch gears?"
            if len(msg_text) + len(prompt_suffix) <= 260:
                msg_text += prompt_suffix
        msg_text = msg_text[:260]

        iv = intervention_svc.upsert_intervention(
            db,
            dedupe_key=f"reminder:{r.id}",
            category="user_reminder",
            level=3 if r.urgency == "high" else 2,
            urgency=r.urgency,
            message=msg_text,
            explanation=f"Scheduled reminder set for {local_time_label}",
            urgent_bypass=True,
            is_critical=(r.urgency == "high"),
            requires_response=True,
            source_context={
                "source_record_type": "reminder",
                "reminder_id": r.id,
                "title": r.title,
                "remind_at": r.remind_at.isoformat(),
                "source_conversation_id": r.source_conversation_id,
            },
        )
        r.status = "triggered"
        r.triggered_at = now
        r.triggered_intervention_id = iv.id
        r.updated_at = now
        db.flush()

        dispatcher.emit(
            db,
            DomainEventEnvelope(
                event_type="reminder.triggered",
                source="reminder_scheduler",
                subject_id=r.id,
                payload={"intervention_id": iv.id, "title": r.title, "remind_at": r.remind_at.isoformat()},
            ),
        )
        if send_os_notifications:
            try:
                send_native_notification(
                    title=f"Reminder: {r.title}",
                    body=r.message or f"Scheduled for {local_time_label}",
                    urgency=r.urgency,
                )
            except Exception:
                pass

        fired.append(
            {
                "reminder_id": r.id,
                "intervention_id": iv.id,
                "title": r.title,
                "remind_at": r.remind_at.isoformat(),
            }
        )

    sse_broker.publish("reminders.updated", {"action": "triggered", "count": len(fired), "items": fired})
    return fired
