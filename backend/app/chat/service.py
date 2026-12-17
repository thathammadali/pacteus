"""Dedicated chat channel service: Daily Chat singleton, workspace kinds, and cross-chat provenance."""
from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.application.time_context import resolve_user_tz
from app.config import settings as app_cfg
from app.identity import service as identity_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import CommandProposal, Conversation, Message
from app.infrastructure.telemetry import get_or_create_settings

DAILY_KIND = "daily"
ONBOARDING_KIND = "onboarding"
SPECIALIZED_KINDS: tuple[str, ...] = ("planning", "learning", "working", "reflection", "custom")
PROACTIVE_WORKSPACE_KINDS: frozenset[str] = frozenset({"planning", "learning", "working", "reflection"})
PROTECTED_KINDS: frozenset[str] = frozenset({DAILY_KIND, ONBOARDING_KIND})

KIND_LABELS: dict[str, str] = {
    "daily": "Daily Chat",
    "onboarding": "Onboarding & Setup",
    "planning": "Planning Chat",
    "learning": "Learning Chat",
    "working": "Working Chat",
    "reflection": "Reflection Chat",
    "custom": "Custom Chat",
    "general": "Custom Chat",
}


class DailyChatSingletonError(ValueError):
    """Raised when attempting to create an additional Daily Chat or protected system thread."""


class DailyChatLockedError(PermissionError):
    """Raised when attempting to send a message to a closed past-day Daily Chat."""


def normalize_create_kind(raw_kind: str | None) -> str:
    """Validate and normalize a user-requested conversation kind."""
    if raw_kind is None:
        return "custom"
    cleaned = raw_kind.strip().lower()
    if not cleaned or cleaned == "general":
        return "custom"
    if cleaned in {"daily", "daily_chat"}:
        raise DailyChatSingletonError(
            "Daily Chat is a single persistent conversation per user and cannot be created again."
        )
    if cleaned == "onboarding":
        raise DailyChatSingletonError("Onboarding & Setup is a protected singleton conversation.")
    if cleaned not in SPECIALIZED_KINDS:
        allowed = ", ".join(SPECIALIZED_KINDS)
        raise ValueError(f"Unsupported conversation kind '{raw_kind}'. Allowed types: {allowed}.")
    return cleaned


def kind_label(kind: str | None) -> str:
    """Return the human-readable label for a conversation kind."""
    return KIND_LABELS.get((kind or "custom").strip().lower(), "Custom Chat")


def get_local_date_str(db: Session, *, now_utc: datetime | None = None) -> str:
    """Return current local calendar date string (YYYY-MM-DD) using profile timezone."""
    now = ensure_utc(now_utc) or utc_now()
    profile = identity_svc.get_or_create_profile(db)
    _, tz = resolve_user_tz(profile.timezone or app_cfg.default_timezone)
    return now.astimezone(tz).date().isoformat()


def is_daily_conversation_locked(
    db: Session,
    conv: Conversation | None,
    *,
    now_utc: datetime | None = None,
    today_str: str | None = None,
) -> bool:
    """Return True if `conv` is a past-day Daily Chat whose calendar day has ended."""
    if conv is None or conv.kind != DAILY_KIND:
        return False
    today = today_str or get_local_date_str(db, now_utc=now_utc)
    conv_date = conv.daily_date
    if not conv_date:
        created = ensure_utc(conv.created_at)
        if created is None:
            return False
        profile = identity_svc.get_or_create_profile(db)
        _, tz = resolve_user_tz(profile.timezone or app_cfg.default_timezone)
        conv_date = created.astimezone(tz).date().isoformat()
    return conv_date < today


def ensure_daily_conversation(
    db: Session,
    *,
    local_date: str | None = None,
    now_utc: datetime | None = None,
) -> tuple[Conversation, bool]:
    """Return today's (or `local_date`'s) Daily Chat conversation, creating one per day safely."""
    target_date = local_date or get_local_date_str(db, now_utc=now_utc)
    expected_title = f"Daily Chat — {target_date}"

    conv = (
        db.query(Conversation)
        .filter(Conversation.kind == DAILY_KIND, Conversation.daily_date == target_date)
        .first()
    )
    if conv is None:
        # Claim any legacy row missing daily_date whose created date matches target_date
        legacy_null = (
            db.query(Conversation)
            .filter(Conversation.kind == DAILY_KIND, Conversation.daily_date.is_(None))
            .order_by(Conversation.created_at.asc())
            .first()
        )
        if legacy_null is not None:
            created = ensure_utc(legacy_null.created_at)
            profile = identity_svc.get_or_create_profile(db)
            tz_name = profile.timezone or app_cfg.default_timezone
            legacy_date = created.astimezone(ZoneInfo(tz_name)).date().isoformat() if created else target_date
            if legacy_date == target_date:
                legacy_null.daily_date = target_date
                legacy_null.title = expected_title
                legacy_null.is_protected = True
                db.flush()
                conv = legacy_null

    if conv is not None:
        changed = False
        if not conv.is_protected:
            conv.is_protected = True
            changed = True
        if conv.title != expected_title:
            conv.title = expected_title
            changed = True
        meta = dict(conv.metadata_json or {})
        if meta.get("daily_date") != target_date:
            meta["channel"] = "primary"
            meta["daily_date"] = target_date
            conv.metadata_json = meta
            changed = True
        if changed:
            db.flush()
        return conv, False

    try:
        with db.begin_nested():
            conv = Conversation(
                title=expected_title,
                kind=DAILY_KIND,
                daily_date=target_date,
                is_protected=True,
                metadata_json={"channel": "primary", "daily_date": target_date},
            )
            db.add(conv)
            db.flush()
        return conv, True
    except IntegrityError:
        conv = (
            db.query(Conversation)
            .filter(Conversation.kind == DAILY_KIND, Conversation.daily_date == target_date)
            .first()
        )
        if conv is None:
            raise
        return conv, False


def get_daily_conversation(
    db: Session,
    *,
    local_date: str | None = None,
    now_utc: datetime | None = None,
) -> Conversation:
    """Convenience helper returning the Daily Chat conversation for today (or `local_date`)."""
    conv, _ = ensure_daily_conversation(db, local_date=local_date, now_utc=now_utc)
    return conv


def list_previous_daily_conversations(
    db: Session,
    *,
    now_utc: datetime | None = None,
) -> list[Conversation]:
    """Return past Daily Chat conversations (excluding today), newest day first."""
    today_str = get_local_date_str(db, now_utc=now_utc)
    return (
        db.query(Conversation)
        .filter(
            Conversation.kind == DAILY_KIND,
            (Conversation.daily_date != today_str) | (Conversation.daily_date.is_(None)),
        )
        .order_by(Conversation.daily_date.desc().nullslast(), Conversation.created_at.desc())
        .all()
    )


def has_daily_greeting_for_date(
    db: Session,
    conversation_id: str,
    local_date: str,
    tz_name: str,
) -> bool:
    """Return True if Daily Chat already has a daily_greeting message for the given local calendar date."""
    tz = ZoneInfo(tz_name)
    recent_msgs = (
        db.query(Message)
        .filter(Message.conversation_id == conversation_id, Message.role == "assistant")
        .order_by(Message.created_at.desc())
        .limit(50)
        .all()
    )
    for m in recent_msgs:
        meta = m.metadata_json if isinstance(m.metadata_json, dict) else {}
        if meta.get("category") != "daily_greeting":
            continue
        src = meta.get("source_context") if isinstance(meta.get("source_context"), dict) else {}
        src_date = src.get("local_date")
        if src_date:
            if src_date == local_date:
                return True
            continue
        created = ensure_utc(m.created_at)
        if created is not None and created.astimezone(tz).date().isoformat() == local_date:
            return True
    return False


def ensure_daily_greeting_if_due(db: Session, *, now_utc: datetime | None = None) -> dict[str, Any] | None:
    """Deliver today's Daily Greeting into today's Daily Chat if none exists for the current local day."""
    now = now_utc or utc_now()
    profile = identity_svc.get_or_create_profile(db)
    tz_name = profile.timezone or app_cfg.default_timezone
    today_str = now.astimezone(ZoneInfo(tz_name)).date().isoformat()
    conv, _ = ensure_daily_conversation(db, local_date=today_str, now_utc=now)

    st = get_or_create_settings(db)
    if has_daily_greeting_for_date(db, conv.id, today_str, tz_name):
        if st.daily_greeting_last_date != today_str:
            st.daily_greeting_last_date = today_str
            db.flush()
        return None

    from app.interventions import service as intervention_svc
    from app.jobs import workflow_runtime as wf_rt

    greeting = wf_rt.generate_daily_greeting(db, now_utc=now)
    intervention_svc.create_intervention(
        db,
        category="daily_greeting",
        level=1,
        urgency="low",
        message=greeting["greeting"],
        explanation=f"Daily greeting for {greeting['local_date']}",
        cooldown_key=f"daily_greeting:{greeting['local_date']}",
        same_event=False,
        quiet_hours=False,
        source_context={
            "reason": "daily_greeting",
            "local_date": greeting["local_date"],
            "highlights": greeting.get("cross_chat_highlights", []),
        },
        max_chars=500,
    )
    return greeting


def resolve_source_context_from_message(
    db: Session,
    message_id: str | None,
    *,
    record_type: str | None = None,
    record_id: str | None = None,
    reason: str | None = None,
) -> dict[str, Any]:
    """Build structured provenance linking a domain record or message back to its originating chat."""
    resolved_msg_id = message_id
    conv_id: str | None = None

    if not resolved_msg_id and record_id:
        prop = (
            db.query(CommandProposal)
            .filter(CommandProposal.created_record_id == record_id)
            .order_by(CommandProposal.created_at.desc())
            .first()
        )
        if prop is not None:
            resolved_msg_id = prop.message_id
            conv_id = prop.conversation_id

    msg: Message | None = None
    if resolved_msg_id:
        msg = db.query(Message).filter(Message.id == resolved_msg_id).first()
        if msg is not None:
            conv_id = msg.conversation_id

    conv: Conversation | None = None
    if conv_id:
        conv = db.query(Conversation).filter(Conversation.id == conv_id).first()

    ctx: dict[str, Any] = {}
    if conv is not None:
        ctx["source_conversation_id"] = conv.id
        ctx["source_conversation_kind"] = conv.kind
        ctx["source_conversation_label"] = kind_label(conv.kind)
        ctx["source_conversation_title"] = conv.title
    if msg is not None:
        ctx["source_message_id"] = msg.id
        ctx["source_excerpt"] = msg.content[:180]
    elif resolved_msg_id:
        ctx["source_message_id"] = resolved_msg_id
    if record_type:
        ctx["source_record_type"] = record_type
    if record_id:
        ctx["source_record_id"] = record_id
    if reason:
        ctx["reason"] = reason
    return ctx


def record_continuity_signal(
    db: Session,
    conv: Conversation,
    *,
    signal_type: str,
    summary: str,
    message_id: str | None = None,
) -> None:
    """Persist a concise continuity signal on a specialized chat for Daily Chat awareness."""
    meta = dict(conv.metadata_json or {})
    signals = list(meta.get("continuity_signals", []))
    signals.append(
        {
            "signal_type": signal_type,
            "summary": summary[:220],
            "message_id": message_id,
            "recorded_at": utc_now().isoformat(),
        }
    )
    meta["continuity_signals"] = signals[-10:]
    conv.metadata_json = meta
    db.flush()


def build_cross_chat_context(
    db: Session,
    *,
    exclude_conversation_id: str | None = None,
    limit_conversations: int = 6,
) -> list[dict[str, Any]]:
    """Return bounded recent user activity & continuity signals from specialized conversations."""
    non_empty_ids = db.query(Message.conversation_id).distinct()
    q = db.query(Conversation).filter(
        Conversation.id.in_(non_empty_ids),
        Conversation.kind.notin_([DAILY_KIND, ONBOARDING_KIND]),
    )
    if exclude_conversation_id:
        q = q.filter(Conversation.id != exclude_conversation_id)
    convs = q.order_by(Conversation.updated_at.desc()).limit(limit_conversations).all()

    items: list[dict[str, Any]] = []
    for c in convs:
        recent_user_msgs = (
            db.query(Message)
            .filter(Message.conversation_id == c.id, Message.role == "user")
            .order_by(Message.created_at.desc())
            .limit(2)
            .all()
        )
        meta = c.metadata_json if isinstance(c.metadata_json, dict) else {}
        signals = list(meta.get("continuity_signals", []))[-3:]
        if not recent_user_msgs and not signals:
            continue
        items.append(
            {
                "conversation_id": c.id,
                "kind": c.kind,
                "label": kind_label(c.kind),
                "title": c.title,
                "updated_at": c.updated_at.isoformat() if c.updated_at else None,
                "recent_user_messages": [m.content[:200] for m in reversed(recent_user_msgs)],
                "signals": signals,
            }
        )
    return items
