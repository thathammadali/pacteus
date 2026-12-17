"""Deferred Conversation Manager: tracks unanswered Pacteus questions across interruptions."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.infrastructure.db import utc_now
from app.infrastructure.models import DeferredObligation, Intervention

_STOPWORDS: frozenset[str] = frozenset(
    {
        "the", "and", "for", "with", "that", "this", "what", "when", "where", "which", "would",
        "could", "should", "have", "your", "about", "from", "into", "will", "just", "want",
        "still", "were", "you", "are", "how", "why", "did", "does", "done", "yet", "now", "today",
    }
)


def _content_tokens(text: str) -> set[str]:
    words = re.findall(r"[a-z0-9]{3,}", (text or "").lower())
    return {w for w in words if w not in _STOPWORDS}


def defer_question(
    db: Session,
    *,
    conversation_id: str,
    question_text: str,
    message_id: str | None = None,
    context_summary: str = "",
    reason: str = "interrupted_by_intervention",
    priority: int = 50,
) -> DeferredObligation:
    """Persist an unanswered Pacteus question separately from the intervention queue."""
    cleaned = " ".join((question_text or "").split()).strip()
    if not cleaned:
        raise ValueError("Cannot defer an empty question")

    existing = (
        db.query(DeferredObligation)
        .filter(
            DeferredObligation.conversation_id == conversation_id,
            DeferredObligation.status == "awaiting_response",
        )
        .all()
    )
    norm_new = cleaned.lower()
    for row in existing:
        if (message_id and row.message_id == message_id) or row.question_text.strip().lower() == norm_new:
            row.priority = max(int(row.priority or 0), int(priority))
            row.updated_at = utc_now()
            db.flush()
            return row

    ob = DeferredObligation(
        conversation_id=conversation_id,
        message_id=message_id,
        question_text=cleaned,
        context_summary=context_summary[:400],
        status="awaiting_response",
        priority=priority,
        deferred_reason=reason[:120],
    )
    db.add(ob)
    db.flush()
    return ob


def list_awaiting_deferred(db: Session, conversation_id: str) -> list[DeferredObligation]:
    return (
        db.query(DeferredObligation)
        .filter(
            DeferredObligation.conversation_id == conversation_id,
            DeferredObligation.status == "awaiting_response",
        )
        .order_by(DeferredObligation.priority.desc(), DeferredObligation.created_at.asc())
        .all()
    )


def mark_deferred_answered(
    db: Session,
    obligation_id: str,
    *,
    user_message_id: str | None = None,
) -> DeferredObligation:
    ob = db.query(DeferredObligation).filter(DeferredObligation.id == obligation_id).first()
    if ob is None:
        raise ValueError(f"DeferredObligation '{obligation_id}' not found")
    ob.status = "answered"
    ob.answered_by_message_id = user_message_id
    ob.updated_at = utc_now()
    db.flush()
    return ob


def cancel_deferred(db: Session, obligation_id: str) -> DeferredObligation:
    ob = db.query(DeferredObligation).filter(DeferredObligation.id == obligation_id).first()
    if ob is None:
        raise ValueError(f"DeferredObligation '{obligation_id}' not found")
    ob.status = "cancelled"
    ob.updated_at = utc_now()
    db.flush()
    return ob


def evaluate_deferred_answers(
    db: Session,
    *,
    conversation_id: str,
    user_text: str,
    user_message_id: str | None = None,
    llm_answered_ids: list[str] | None = None,
) -> list[DeferredObligation]:
    """Resolve any deferred obligations directly or indirectly answered by user_text."""
    awaiting = list_awaiting_deferred(db, conversation_id)
    if not awaiting:
        return []

    llm_set = set(llm_answered_ids or [])
    user_tokens = _content_tokens(user_text)
    user_low = (user_text or "").strip().lower()
    explicit_completion_markers = ("finished", "completed", "already did", "done with", "started", "working on", "chose", "picked", "prioritize")

    resolved: list[DeferredObligation] = []
    for ob in awaiting:
        matched = ob.id in llm_set
        if not matched:
            q_tokens = _content_tokens(ob.question_text + " " + (ob.context_summary or ""))
            overlap = q_tokens & user_tokens
            # Indirect answer: significant topical overlap (e.g. "I finished my thesis draft" for
            # "How is your thesis draft going?") or 2+ matching topic tokens
            if len(overlap) >= 2:
                matched = True
            elif len(overlap) == 1 and any(m in user_low for m in explicit_completion_markers):
                matched = True
        if matched:
            mark_deferred_answered(db, ob.id, user_message_id=user_message_id)
            resolved.append(ob)
    return resolved


def resume_next_deferred_if_clear(db: Session, conversation_id: str) -> DeferredObligation | None:
    """Return highest-priority awaiting deferred question not yet resumed once no blocking interventions remain."""
    blocking = (
        db.query(Intervention)
        .filter(Intervention.lifecycle_state.in_(["active", "updated", "pending"]))
        .first()
    )
    if blocking is not None:
        return None
    for ob in list_awaiting_deferred(db, conversation_id):
        if ob.deferred_reason != "resumed":
            return ob
    return None
