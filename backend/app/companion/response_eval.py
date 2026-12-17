"""Evaluates user responses against active interventions and deferred conversation obligations."""
from __future__ import annotations

import re
from typing import Any

from sqlalchemy.orm import Session

from app.agent.providers.base import ModelProvider, ProviderUnavailableError, StructuredOutputError
from app.companion import deferred as deferred_mgr
from app.infrastructure.db import utc_now
from app.infrastructure.models import DeferredObligation, Intervention
from app.interventions import service as intervention_svc

_RESPONSE_EVAL_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "addresses_active_intervention": {"type": "boolean"},
        "intervention_resolved": {"type": "boolean"},
        "needs_clarification": {"type": "boolean"},
        "answered_deferred_indices": {"type": "array", "items": {"type": "integer"}},
        "reason": {"type": "string"},
    },
    "required": [
        "addresses_active_intervention",
        "intervention_resolved",
        "needs_clarification",
        "answered_deferred_indices",
        "reason",
    ],
    "additionalProperties": False,
}

_DIRECT_RESOLUTION_PHRASES: tuple[str, ...] = (
    "closed",
    "i closed",
    "shut it",
    "switched back",
    "back on track",
    "back to work",
    "sorry",
    "my bad",
    "stopped",
    "on a break",
    "taking a break",
    "5m break",
    "5 minute break",
    "listening for focus",
    "ambient",
    "background music",
    "instrumental",
    "it's allowed",
    "exception",
    "justified",
    "completed",
    "finished",
    "done",
    "got it",
    "okay",
    "understood",
)

_STOPWORDS: frozenset[str] = frozenset(
    {"the", "and", "for", "with", "that", "this", "what", "when", "why", "are", "you", "your", "using", "been", "staying", "within"}
)


_SOFT_NON_BLOCKING_CATEGORIES: frozenset[str] = frozenset(
    {"health_recovery", "goal_priority", "opportunity", "planning_suggestion", "scheduler_summary"}
)


def _tokens(text: str) -> set[str]:
    return {w for w in re.findall(r"[a-z0-9]{3,}", (text or "").lower()) if w not in _STOPWORDS}


def _deterministic_addresses_intervention(iv: Intervention, user_text: str) -> tuple[bool, bool, bool]:
    """
    Return `(addressed, resolved, needs_clarification)` deterministically when clear,
    or `(False, False, False)` when ambiguous / unrelated.
    """
    low = (user_text or "").strip().lower()
    if not low:
        return False, False, True

    ctx = iv.source_context if isinstance(iv.source_context, dict) else {}
    app_name = str(ctx.get("application") or "").strip().lower()
    rule_title = str(ctx.get("rule_title") or "").strip().lower()
    cat = (iv.category or "").lower()

    iv_tokens = _tokens(f"{iv.message} {app_name} {rule_title}")
    user_tokens = _tokens(low)

    # Check if user explicitly mentions the subject of the intervention (app/rule/topic)
    mentions_subject = bool(
        (app_name and app_name.split("_")[0] in low)
        or (rule_title and any(w in low for w in rule_title.split() if len(w) >= 4))
        or bool(iv_tokens & user_tokens)
    )

    if cat == "task_progress":
        progress_signals = ("%", "percent", "halfway", "done", "finished", "almost", "started", "stuck", "progress", "working on", "step")
        if any(p in low for p in progress_signals) or mentions_subject:
            # Progress check is addressed cleanly
            return True, True, False
        return False, False, False

    if cat in {"constitution", "constitution_uncertain", "behavioral_drift", "behavioral_observation"}:
        # e.g. Replying "I'm working on my assignment" to "Why are you using Spotify?"
        # does NOT mention Spotify / music / closing / break -> must NOT resolve the intervention!
        if mentions_subject or any(p in low for p in _DIRECT_RESOLUTION_PHRASES):
            if low in {"yes", "no", "ok", "okay"} and cat == "constitution_uncertain":
                return True, True, False
            # If user only asked a clarifying question back ("which rule?"), it's addressed but NOT resolved
            if "?" in low and not any(p in low for p in _DIRECT_RESOLUTION_PHRASES):
                return True, False, True
            return True, True, False
        return False, False, False

    # General intervention (e.g. deadline, goal_priority)
    if mentions_subject or any(p in low for p in _DIRECT_RESOLUTION_PHRASES):
        if "?" in low and not any(p in low for p in _DIRECT_RESOLUTION_PHRASES):
            return True, False, True
        return True, True, False
    return False, False, False


async def evaluate_turn_obligations(
    db: Session,
    *,
    conversation_id: str,
    user_text: str,
    user_message_id: str | None = None,
    provider: ModelProvider | None = None,
) -> dict[str, Any]:
    """
    Evaluate whether a Daily Chat user message addresses:
    1) the active unresolved blocking Intervention (if any), and
    2) any deferred conversation obligations awaiting response.
    Soft non-blocking nudges (such as hourly health check-ins) auto-resolve cleanly without nagging.
    """
    # Auto-resolve soft/non-blocking active nudges when the user engages in Daily Chat
    soft_active_ivs = (
        db.query(Intervention)
        .filter(
            Intervention.lifecycle_state.in_(["active", "updated"]),
            Intervention.category != "daily_greeting",
            (Intervention.requires_response.is_(False))
            | (Intervention.category.in_(tuple(_SOFT_NON_BLOCKING_CATEGORIES))),
        )
        .all()
    )
    for siv in soft_active_ivs:
        intervention_svc.resolve_intervention(
            db,
            siv.id,
            reason="user_response",
            actor="user",
            note="Acknowledged in conversation",
        )

    active_iv = (
        db.query(Intervention)
        .filter(
            Intervention.lifecycle_state.in_(["active", "updated"]),
            Intervention.requires_response.is_(True),
            Intervention.category.notin_(("daily_greeting",) + tuple(_SOFT_NON_BLOCKING_CATEGORIES)),
        )
        .order_by(Intervention.is_critical.desc(), Intervention.priority_score.desc(), Intervention.created_at.desc())
        .first()
    )
    awaiting_deferred = deferred_mgr.list_awaiting_deferred(db, conversation_id)

    resolved_iv: Intervention | None = None
    unresolved_iv: Intervention | None = active_iv
    needs_clarification = False
    llm_deferred_ids: list[str] = []

    if active_iv is not None:
        addressed, should_resolve, clarify = _deterministic_addresses_intervention(active_iv, user_text)
        # Optional structured LLM refinement ONLY when deterministic check didn't cleanly resolve
        # and a real provider is explicitly supplied
        if not should_resolve and provider is not None:
            try:
                sys_prompt = (
                    "Evaluate whether the user's message genuinely addresses and resolves the active intervention, "
                    "and list the 0-based indices of any deferred questions answered by the message. "
                    "Do NOT mark an off-topic statement (e.g. talking about an assignment when asked why Spotify is open) as addressing the intervention."
                )
                payload = {
                    "active_intervention": {
                        "category": active_iv.category,
                        "message": active_iv.message,
                        "context": active_iv.source_context,
                    },
                    "deferred_questions": [
                        {"index": idx, "question": ob.question_text}
                        for idx, ob in enumerate(awaiting_deferred)
                    ],
                    "user_message": user_text,
                }
                resp = await provider.complete_json(
                    capability="response_evaluation",
                    system_prompt=sys_prompt,
                    user_payload=payload,
                    json_schema=_RESPONSE_EVAL_SCHEMA,
                    temperature=0.0,
                )
                if isinstance(resp.content, dict) and "addresses_active_intervention" in resp.content:
                    addressed = bool(resp.content.get("addresses_active_intervention"))
                    should_resolve = bool(resp.content.get("intervention_resolved")) and addressed
                    clarify = bool(resp.content.get("needs_clarification"))
                    for raw_idx in resp.content.get("answered_deferred_indices") or []:
                        if isinstance(raw_idx, int) and 0 <= raw_idx < len(awaiting_deferred):
                            llm_deferred_ids.append(awaiting_deferred[raw_idx].id)
            except (ProviderUnavailableError, StructuredOutputError, Exception):
                pass

        # Backend validation guardrail: never let off-topic message resolve a distraction/constitution check
        det_addressed, _, _ = _deterministic_addresses_intervention(active_iv, user_text)
        if active_iv.category in {"constitution", "constitution_uncertain", "behavioral_drift", "behavioral_observation"} and not det_addressed:
            should_resolve = False
            addressed = False

        needs_clarification = clarify
        if addressed and should_resolve and not needs_clarification:
            resolved_iv = intervention_svc.resolve_intervention(
                db,
                active_iv.id,
                reason="user_response",
                actor="user",
                note=user_text[:120],
            )
            unresolved_iv = (
                db.query(Intervention)
                .filter(Intervention.lifecycle_state.in_(["active", "updated"]))
                .order_by(Intervention.is_critical.desc(), Intervention.priority_score.desc())
                .first()
            )
    elif awaiting_deferred and provider is not None:
        try:
            sys_prompt = "Return the 0-based indices of any deferred questions answered (directly or indirectly) by the user's message."
            payload = {
                "active_intervention": None,
                "deferred_questions": [{"index": idx, "question": ob.question_text} for idx, ob in enumerate(awaiting_deferred)],
                "user_message": user_text,
            }
            resp = await provider.complete_json(
                capability="response_evaluation",
                system_prompt=sys_prompt,
                user_payload=payload,
                json_schema=_RESPONSE_EVAL_SCHEMA,
                temperature=0.0,
            )
            if isinstance(resp.content, dict):
                for raw_idx in resp.content.get("answered_deferred_indices") or []:
                    if isinstance(raw_idx, int) and 0 <= raw_idx < len(awaiting_deferred):
                        llm_deferred_ids.append(awaiting_deferred[raw_idx].id)
        except (ProviderUnavailableError, StructuredOutputError, Exception):
            pass

    answered_deferred = deferred_mgr.evaluate_deferred_answers(
        db,
        conversation_id=conversation_id,
        user_text=user_text,
        user_message_id=user_message_id,
        llm_answered_ids=llm_deferred_ids,
    )
    resumed_deferred = deferred_mgr.resume_next_deferred_if_clear(db, conversation_id)

    directives: list[str] = []
    if unresolved_iv is not None and resolved_iv is None and active_iv is not None:
        directives.append(
            f"[Active intervention still unresolved ({unresolved_iv.category}): '{unresolved_iv.message}'. "
            "Acknowledge what the user said briefly, then keep focus on resolving this active intervention without assuming it was answered.]"
        )
    elif resumed_deferred is not None:
        directives.append(
            f"[Blocking interventions are cleared. Naturally resume this unanswered earlier question once: '{resumed_deferred.question_text}'. "
            "Do NOT ask any already-answered questions.]"
        )
        # Mark as surfaced once so Pacteus doesn't nag repeatedly while keeping status awaiting_response
        resumed_deferred.deferred_reason = "resumed"
        resumed_deferred.updated_at = utc_now()
        db.flush()

    return {
        "resolved_intervention": resolved_iv,
        "unresolved_intervention": unresolved_iv,
        "needs_clarification": needs_clarification,
        "answered_deferred": answered_deferred,
        "resumed_deferred": resumed_deferred,
        "directive": "\n".join(directives),
    }
