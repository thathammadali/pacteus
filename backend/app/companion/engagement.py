"""Task Engagement Engine & Dynamic Intervention Modes (Rapid / Balanced / Smooth)."""
from __future__ import annotations

import math
import re
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.companion import state_manager as comp_mgr
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import Intervention, Message, Task, TaskEngagement
from app.infrastructure.telemetry import get_or_create_settings
from app.interventions import service as intervention_svc
from app.tasks import service as tasks_svc

MODE_CONFIG: dict[str, dict[str, float]] = {
    "rapid": {"first_ratio": 0.25, "next_ratio": 0.20, "min_m": 3.0, "max_m": 45.0},
    "balanced": {"first_ratio": 0.42, "next_ratio": 0.37, "min_m": 5.0, "max_m": 75.0},
    "smooth": {"first_ratio": 0.67, "next_ratio": 0.63, "min_m": 8.0, "max_m": 120.0},
}


def _calc_raw_minutes(
    *,
    estimated_minutes: int,
    elapsed_minutes: float,
    reported_progress_pct: int,
    mode: str,
    deadline_hours_left: float | None,
    check_count: int,
    is_distracted: bool,
    is_paused: bool,
) -> float:
    cfg = MODE_CONFIG.get(mode, MODE_CONFIG["balanced"])
    est = max(5.0, min(360.0, float(estimated_minutes or 60)))
    # Sub-linear duration curve: 60m -> 60.0, 10m -> 15.6, 180m -> 136.8
    scaled_est = ((est / 60.0) ** 0.75) * 60.0
    ratio = cfg["first_ratio"] if check_count <= 0 else cfg["next_ratio"]
    mins = scaled_est * ratio

    expected_pct = min(100.0, (max(0.0, elapsed_minutes) / max(1.0, est)) * 100.0)
    if reported_progress_pct < expected_pct - 15:
        mins *= 0.85
    elif reported_progress_pct > expected_pct + 15:
        mins *= 1.12

    if deadline_hours_left is not None and deadline_hours_left <= 4.0:
        mins *= 0.75
    if is_distracted:
        mins *= 0.70
    if is_paused:
        mins *= 1.30

    return max(cfg["min_m"], min(cfg["max_m"], mins))


def calculate_next_check_interval_minutes(
    *,
    estimated_minutes: int = 60,
    elapsed_minutes: float = 0.0,
    reported_progress_pct: int = 0,
    mode: str = "balanced",
    deadline_hours_left: float | None = None,
    check_count: int = 0,
    is_distracted: bool = False,
    is_paused: bool = False,
) -> int:
    """
    Calculate context-aware routine check interval while strictly preserving:
    rapid < balanced < smooth for identical task inputs.
    """
    norm_mode = (mode or "balanced").strip().lower()
    if norm_mode not in MODE_CONFIG:
        norm_mode = "balanced"

    rapid_val = max(2, int(round(_calc_raw_minutes(
        estimated_minutes=estimated_minutes,
        elapsed_minutes=elapsed_minutes,
        reported_progress_pct=reported_progress_pct,
        mode="rapid",
        deadline_hours_left=deadline_hours_left,
        check_count=check_count,
        is_distracted=is_distracted,
        is_paused=is_paused,
    ))))
    balanced_raw = int(round(_calc_raw_minutes(
        estimated_minutes=estimated_minutes,
        elapsed_minutes=elapsed_minutes,
        reported_progress_pct=reported_progress_pct,
        mode="balanced",
        deadline_hours_left=deadline_hours_left,
        check_count=check_count,
        is_distracted=is_distracted,
        is_paused=is_paused,
    )))
    balanced_val = max(rapid_val + 1, balanced_raw)
    smooth_raw = int(round(_calc_raw_minutes(
        estimated_minutes=estimated_minutes,
        elapsed_minutes=elapsed_minutes,
        reported_progress_pct=reported_progress_pct,
        mode="smooth",
        deadline_hours_left=deadline_hours_left,
        check_count=check_count,
        is_distracted=is_distracted,
        is_paused=is_paused,
    )))
    smooth_val = max(balanced_val + 1, smooth_raw)

    if norm_mode == "rapid":
        return rapid_val
    if norm_mode == "smooth":
        return smooth_val
    return balanced_val


def get_active_engagement(db: Session) -> TaskEngagement | None:
    return (
        db.query(TaskEngagement)
        .filter(TaskEngagement.state.in_(comp_mgr.ACTIVE_ENGAGEMENT_STATES))
        .order_by(TaskEngagement.updated_at.desc())
        .first()
    )


def select_recommended_task(db: Session) -> Task | None:
    """Pick the highest-priority open/in-progress task from canonical Task records."""
    now = utc_now()
    candidates = (
        db.query(Task)
        .filter(Task.status.in_(["open", "in_progress", "renegotiated"]))
        .all()
    )
    if not candidates:
        return None

    def _score(t: Task) -> tuple[int, int, float]:
        in_prog = 1 if t.status == "in_progress" else 0
        urgent = 1 if tasks_svc.is_task_urgent(t, now=now) else 0
        important = 1 if t.is_important else 0
        due = ensure_utc(t.due_at)
        due_key = due.timestamp() if due is not None else math.inf
        return (-in_prog, -(urgent * 2 + important), due_key)

    candidates.sort(key=_score)
    return candidates[0]


def _deadline_hours_left(task: Task, now: datetime) -> float | None:
    due = ensure_utc(task.due_at)
    if due is None:
        return None
    return max(0.0, (due - now).total_seconds() / 3600.0)


def propose_task_for_acceptance(
    db: Session,
    *,
    task_id: str,
    conversation_id: str,
    now_utc: datetime | None = None,
) -> TaskEngagement:
    """Propose a recommended task and wait for user acceptance."""
    now = now_utc or utc_now()
    task = tasks_svc.get_task(db, task_id)
    st_row = get_or_create_settings(db)
    mode = str(getattr(st_row, "intervention_mode", "balanced") or "balanced")

    existing = (
        db.query(TaskEngagement)
        .filter(TaskEngagement.task_id == task.id, TaskEngagement.state == "awaiting_acceptance")
        .first()
    )
    if existing is None:
        existing = TaskEngagement(
            task_id=task.id,
            conversation_id=conversation_id,
            state="awaiting_acceptance",
            estimated_minutes=int(task.estimated_minutes or 60),
            intervention_mode=mode,
        )
        db.add(existing)
        db.flush()

    comp_mgr.sync_companion_state(
        db,
        conversation_id=conversation_id,
        display_text=f"Start with `{task.title}`? Ready when you are.",
        is_summary_in_chat=False,
        requires_response=True,
        response_prompt="Confirm to start this task...",
        active_engagement=existing,
        mascot_state="curious",
    )
    return existing


def accept_task_engagement(
    db: Session,
    *,
    task_id: str,
    conversation_id: str | None = None,
    mode: str | None = None,
    now_utc: datetime | None = None,
) -> TaskEngagement:
    """Accept a task as the single active primary focus and schedule its first context-aware check."""
    now = now_utc or utc_now()
    task = tasks_svc.get_task(db, task_id)
    st_row = get_or_create_settings(db)
    eff_mode = (mode or getattr(st_row, "intervention_mode", "balanced") or "balanced").strip().lower()
    if eff_mode not in MODE_CONFIG:
        eff_mode = "balanced"

    # Single-active-task invariant: reassign/pause any other active engagement
    others = (
        db.query(TaskEngagement)
        .filter(TaskEngagement.state.in_(comp_mgr.ACTIVE_ENGAGEMENT_STATES), TaskEngagement.task_id != task.id)
        .all()
    )
    for other in others:
        other.state = "reassigned"
        other.updated_at = now
        if other.active_intervention_id:
            try:
                intervention_svc.resolve_intervention(
                    db, other.active_intervention_id, reason="superseded", actor="task_engagement"
                )
            except Exception:
                pass

    if task.status != "in_progress":
        tasks_svc.update_task(db, task.id, {"status": "in_progress"}, actor="task_engagement")

    est_mins = int(task.estimated_minutes or 60)
    interval_m = calculate_next_check_interval_minutes(
        estimated_minutes=est_mins,
        elapsed_minutes=0.0,
        reported_progress_pct=0,
        mode=eff_mode,
        deadline_hours_left=_deadline_hours_left(task, now),
        check_count=0,
    )

    eng = (
        db.query(TaskEngagement)
        .filter(TaskEngagement.task_id == task.id, TaskEngagement.state.in_(comp_mgr.ACTIVE_ENGAGEMENT_STATES))
        .order_by(TaskEngagement.created_at.desc())
        .first()
    )
    if eng is None:
        eng = TaskEngagement(task_id=task.id)
        db.add(eng)

    eng.conversation_id = conversation_id or eng.conversation_id
    eng.state = "focused"
    eng.started_at = eng.started_at or now
    eng.estimated_minutes = est_mins
    eng.expected_progress_pct = 0
    eng.reported_progress_pct = int(eng.reported_progress_pct or 0)
    eng.last_check_at = now
    eng.next_check_at = now + timedelta(minutes=interval_m)
    eng.intervention_mode = eff_mode
    eng.updated_at = now
    db.flush()

    comp_mgr.sync_companion_state(
        db,
        conversation_id=eng.conversation_id,
        display_text="Alright! Get started. I'll check on you.",
        is_summary_in_chat=False,
        requires_response=False,
        response_prompt=None,
        active_engagement=eng,
        mascot_state="working",
    )
    return eng


def evaluate_due_progress_checks(db: Session, *, now_utc: datetime | None = None) -> list[Intervention]:
    """Trigger context-aware task progress checks when due unless already answered recently."""
    now = now_utc or utc_now()
    due_engagements = (
        db.query(TaskEngagement)
        .filter(TaskEngagement.state == "focused", TaskEngagement.next_check_at.isnot(None))
        .all()
    )
    triggered: list[Intervention] = []
    st_row = get_or_create_settings(db)
    current_mode = str(getattr(st_row, "intervention_mode", "balanced") or "balanced")

    for eng in due_engagements:
        next_at = ensure_utc(eng.next_check_at)
        if next_at is None or next_at > now:
            continue

        task = db.query(Task).filter(Task.id == eng.task_id).first()
        if task is None or task.status in {"completed", "cancelled"}:
            eng.state = "completed" if (task and task.status == "completed") else "abandoned"
            eng.updated_at = now
            db.flush()
            continue

        started = ensure_utc(eng.started_at) or now
        elapsed_mins = max(0.0, (now - started).total_seconds() / 60.0)
        est = max(5, int(eng.estimated_minutes or 60))
        expected_pct = min(100, int(round((elapsed_mins / est) * 100)))
        eng.expected_progress_pct = expected_pct

        # Skip redundant check if user already messaged in Daily Chat in the last 3 minutes
        if eng.conversation_id:
            recent_user_msg = (
                db.query(Message)
                .filter(
                    Message.conversation_id == eng.conversation_id,
                    Message.role == "user",
                    Message.created_at >= now - timedelta(minutes=3),
                )
                .first()
            )
            if recent_user_msg is not None:
                mins = calculate_next_check_interval_minutes(
                    estimated_minutes=est,
                    elapsed_minutes=elapsed_mins,
                    reported_progress_pct=int(eng.reported_progress_pct or 0),
                    mode=current_mode,
                    deadline_hours_left=_deadline_hours_left(task, now),
                    check_count=int(eng.check_count or 0) + 1,
                )
                eng.last_check_at = now
                eng.next_check_at = now + timedelta(minutes=mins)
                eng.updated_at = now
                db.flush()
                continue

        eng.state = "awaiting_progress_response"
        eng.last_check_at = now
        eng.check_count = int(eng.check_count or 0) + 1
        eng.intervention_mode = current_mode
        eng.updated_at = now
        db.flush()

        iv = intervention_svc.upsert_intervention(
            db,
            dedupe_key=f"task_progress:{task.id}",
            category="task_progress",
            level=1,
            urgency="low",
            is_critical=False,
            requires_response=True,
            message=f"What's your progress on `{task.title}`?",
            explanation=f"Scheduled progress check (elapsed {int(elapsed_mins)}m / est {est}m, expected ~{expected_pct}%)",
            deadline_hours_left=_deadline_hours_left(task, now),
            force_decision="notify",
            source_context={
                "source_record_type": "task",
                "source_record_id": task.id,
                "engagement_id": eng.id,
                "reason": "task_progress_check",
            },
        )
        eng.active_intervention_id = iv.id
        db.flush()
        triggered.append(iv)

    return triggered


def record_task_progress(
    db: Session,
    engagement_id: str,
    *,
    progress_pct: int | None = None,
    note: str = "",
    now_utc: datetime | None = None,
) -> TaskEngagement:
    """Update task progress and recalculate the next check schedule dynamically."""
    now = now_utc or utc_now()
    eng = db.query(TaskEngagement).filter(TaskEngagement.id == engagement_id).first()
    if eng is None:
        raise ValueError(f"TaskEngagement '{engagement_id}' not found")

    task = tasks_svc.get_task(db, eng.task_id)
    st_row = get_or_create_settings(db)
    mode = str(getattr(st_row, "intervention_mode", eng.intervention_mode or "balanced") or "balanced")

    if progress_pct is not None:
        eng.reported_progress_pct = max(0, min(100, int(progress_pct)))
    elif note:
        eng.reported_progress_pct = min(95, max(int(eng.reported_progress_pct or 0), int(eng.reported_progress_pct or 0) + 15))
    if note:
        eng.reported_progress_note = note[:400]

    started = ensure_utc(eng.started_at) or now
    elapsed_mins = max(0.0, (now - started).total_seconds() / 60.0)
    est = max(5, int(eng.estimated_minutes or 60))
    eng.expected_progress_pct = min(100, int(round((elapsed_mins / est) * 100)))

    next_mins = calculate_next_check_interval_minutes(
        estimated_minutes=est,
        elapsed_minutes=elapsed_mins,
        reported_progress_pct=int(eng.reported_progress_pct or 0),
        mode=mode,
        deadline_hours_left=_deadline_hours_left(task, now),
        check_count=max(1, int(eng.check_count or 1)),
    )
    eng.state = "focused"
    eng.last_check_at = now
    eng.next_check_at = now + timedelta(minutes=next_mins)
    eng.intervention_mode = mode
    eng.updated_at = now
    db.flush()

    if eng.active_intervention_id:
        iv = db.query(Intervention).filter(Intervention.id == eng.active_intervention_id).first()
        if iv is not None and iv.lifecycle_state in intervention_svc.UNRESOLVED_LIFECYCLE_STATES:
            intervention_svc.resolve_intervention(db, iv.id, reason="user_response", actor="user", note=note[:120] or None)
        eng.active_intervention_id = None
        db.flush()

    comp_mgr.sync_companion_state(
        db,
        conversation_id=eng.conversation_id,
        active_engagement=eng,
        requires_response=False,
        event_hint="happy",
    )
    return eng


def complete_active_task(
    db: Session,
    engagement_id: str,
    *,
    now_utc: datetime | None = None,
) -> TaskEngagement:
    """Complete the active task in canonical Task storage and resolve its progress intervention."""
    now = now_utc or utc_now()
    eng = db.query(TaskEngagement).filter(TaskEngagement.id == engagement_id).first()
    if eng is None:
        raise ValueError(f"TaskEngagement '{engagement_id}' not found")

    task = tasks_svc.update_task(db, eng.task_id, {"status": "completed"}, actor="task_engagement")
    eng.state = "completed"
    eng.reported_progress_pct = 100
    eng.next_check_at = None
    eng.updated_at = now
    db.flush()

    if eng.active_intervention_id:
        iv = db.query(Intervention).filter(Intervention.id == eng.active_intervention_id).first()
        if iv is not None and iv.lifecycle_state in intervention_svc.UNRESOLVED_LIFECYCLE_STATES:
            intervention_svc.resolve_intervention(db, iv.id, reason="condition_satisfied", actor="task_engagement")
        eng.active_intervention_id = None
        db.flush()

    comp_mgr.sync_companion_state(
        db,
        conversation_id=eng.conversation_id,
        display_text=f"Completed `{task.title}`! Ready to pick what's next?",
        is_summary_in_chat=False,
        requires_response=True,
        response_prompt="Pick next task or take a break...",
        active_engagement=None,
        mascot_state="celebrating",
    )
    return eng


def pause_active_task(db: Session, engagement_id: str) -> TaskEngagement:
    eng = db.query(TaskEngagement).filter(TaskEngagement.id == engagement_id).first()
    if eng is None:
        raise ValueError(f"TaskEngagement '{engagement_id}' not found")
    eng.state = "paused"
    eng.updated_at = utc_now()
    db.flush()
    comp_mgr.sync_companion_state(db, conversation_id=eng.conversation_id, active_engagement=eng)
    return eng


def serialize_engagement(db: Session, eng: TaskEngagement | None) -> dict[str, Any] | None:
    if eng is None:
        return None
    task = db.query(Task).filter(Task.id == eng.task_id).first()
    return {
        "id": eng.id,
        "task_id": eng.task_id,
        "task_title": task.title if task else None,
        "task_status": task.status if task else None,
        "state": eng.state,
        "estimated_minutes": int(eng.estimated_minutes or 60),
        "expected_progress_pct": int(eng.expected_progress_pct or 0),
        "reported_progress_pct": int(eng.reported_progress_pct or 0),
        "reported_progress_note": eng.reported_progress_note,
        "check_count": int(eng.check_count or 0),
        "intervention_mode": eng.intervention_mode,
        "started_at": eng.started_at.isoformat() if eng.started_at else None,
        "last_check_at": eng.last_check_at.isoformat() if eng.last_check_at else None,
        "next_check_at": eng.next_check_at.isoformat() if eng.next_check_at else None,
    }


def handle_daily_chat_engagement_signals(
    db: Session,
    *,
    conversation_id: str,
    user_text: str,
    now_utc: datetime | None = None,
) -> str:
    """
    Interpret clear Daily Chat task-engagement transitions without inventing tasks:
    - Accepting a proposed task in awaiting_acceptance
    - Reporting progress / completion on the active focused task
    Returns an optional directive string for the reply generator.
    """
    now = now_utc or utc_now()
    low = (user_text or "").strip().lower()
    if not low:
        return ""

    eng = get_active_engagement(db)
    if eng is None:
        # Check if user explicitly asks what task to start/do first
        if any(p in low for p in ("do first", "start with", "work on first", "which one should i do", "recommend a task")):
            rec = select_recommended_task(db)
            if rec is not None:
                propose_task_for_acceptance(db, task_id=rec.id, conversation_id=conversation_id, now_utc=now)
                return f"[Task recommendation active: '{rec.title}' (est {rec.estimated_minutes or 60}m). Recommend this task concisely and ask if they want to start it now.]"
        return ""

    task = db.query(Task).filter(Task.id == eng.task_id).first()
    task_title = task.title if task else "your task"

    if eng.state == "awaiting_acceptance":
        accept_phrases = ("yes", "yeah", "yep", "sure", "ok", "okay", "start", "let's do", "lets do", "go ahead", "sounds good", "i accept", "begin")
        if any(p == low or p in low for p in accept_phrases):
            accept_task_engagement(db, task_id=eng.task_id, conversation_id=conversation_id, now_utc=now)
            return f"[The user accepted working on '{task_title}'. Reply crisply confirming they are now focused on it and you'll check in later.]"
        return ""

    if eng.state in {"focused", "awaiting_progress_response"}:
        # Check explicit completion confirmation on active task
        complete_phrases = ("completed the task", "finished the task", "task is done", "finished it", "completed it", "i'm done", "im done", "all done")
        title_words = {w for w in re.findall(r"[a-z0-9]{4,}", task_title.lower())}
        mentions_task_done = any(p in low for p in complete_phrases) or (
            any(w in low for w in ("finished", "completed", "done with")) and bool(title_words & set(re.findall(r"[a-z0-9]{4,}", low)))
        )
        if mentions_task_done:
            complete_active_task(db, eng.id, now_utc=now)
            return f"[Task '{task_title}' is now marked completed. Celebrate briefly and offer to pick the next step.]"

        pct_match = re.search(r"(\d{1,3})\s*(?:%|percent)", low)
        progress_phrases = ("halfway", "progress", "working on", "almost done", "on step", "so far", "going well", "still working")
        if pct_match or (eng.state == "awaiting_progress_response" and any(p in low for p in progress_phrases)):
            pct = int(pct_match.group(1)) if pct_match else (50 if "halfway" in low else (85 if "almost" in low else None))
            record_task_progress(db, eng.id, progress_pct=pct, note=user_text, now_utc=now)
            return f"[Recorded progress update for '{task_title}' ({eng.reported_progress_pct}%). Encourage them concisely and let them know the next check is scheduled.]"

    return ""
