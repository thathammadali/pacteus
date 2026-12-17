"""Planning & Balance Engine: capacity, duration calibration, trade-off recalculation (PRD §9, TRD §11)."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import Task
from app.tasks.service import classify_quadrant


def get_calibration_factor(db: Session, task_kind: str) -> tuple[float, int]:
    """
    Compute context-specific duration calibration factor (actual / estimated) per task kind.
    Avoids applying a single global average across unrelated task types (TRD §11.3).
    """
    completed = (
        db.query(Task)
        .filter(
            Task.kind == task_kind,
            Task.status == "completed",
            Task.estimated_minutes.is_not(None),
            Task.actual_minutes.is_not(None),
        )
        .all()
    )
    ratios = [
        t.actual_minutes / t.estimated_minutes
        for t in completed
        if t.estimated_minutes and t.estimated_minutes > 0 and t.actual_minutes and t.actual_minutes > 0
    ]
    if not ratios:
        return 1.0, 0
    avg = sum(ratios) / len(ratios)
    # Clamp extreme outliers while preserving genuine underestimation signals
    return round(max(0.5, min(2.5, avg)), 2), len(ratios)


def evaluate_schedule_balance(
    db: Session,
    *,
    available_minutes: int,
    extra_minutes_on_task_id: str | None = None,
    extra_minutes: int = 0,
    break_ratio: float = 0.15,
) -> dict[str, Any]:
    """
    Assess whether active commitments/tasks fit available_minutes (including recovery breaks).
    Never silently overwrites commitments — returns proposed schedule trade-offs for user confirmation.
    """
    now = utc_now()
    open_tasks = (
        db.query(Task)
        .filter(Task.status.in_(["open", "in_progress", "renegotiated"]))
        .all()
    )

    # Order by urgency/importance: do_now -> delegate -> schedule -> eliminate, then earliest due_at
    priority_rank = {"do_now": 0, "schedule": 1, "delegate": 2, "eliminate": 3}
    items = []
    for t in open_tasks:
        quad = classify_quadrant(t, now=now)
        factor, sample_n = get_calibration_factor(db, t.kind)
        base_est = t.estimated_minutes or 30
        if extra_minutes_on_task_id and t.id == extra_minutes_on_task_id:
            base_est += max(0, extra_minutes)
        calibrated = round(base_est * factor)
        due_utc = ensure_utc(t.due_at)
        items.append(
            {
                "task_id": t.id,
                "title": t.title,
                "kind": t.kind,
                "quadrant": quad,
                "priority_rank": priority_rank[quad],
                "due_at": due_utc.isoformat() if due_utc else None,
                "estimated_minutes": base_est,
                "calibration_factor": factor,
                "calibration_samples": sample_n,
                "calibrated_minutes": calibrated,
            }
        )

    items.sort(key=lambda x: (x["priority_rank"], x["due_at"] or "9999-12-31"))

    work_minutes = sum(i["calibrated_minutes"] for i in items)
    recovery_minutes = round(work_minutes * break_ratio)
    total_required = work_minutes + recovery_minutes
    feasible = total_required <= available_minutes
    deficit = max(0, total_required - available_minutes)

    proposed_deferrals: list[dict[str, Any]] = []
    if not feasible:
        # Propose moving lowest-priority non-do_now items first until schedule fits
        reclaimed = 0
        for cand in reversed(items):
            if reclaimed >= deficit:
                break
            if cand["quadrant"] == "do_now" and cand["kind"] == "commitment":
                continue
            proposed_deferrals.append(
                {
                    "task_id": cand["task_id"],
                    "title": cand["title"],
                    "quadrant": cand["quadrant"],
                    "suggested_action": "defer_to_tomorrow",
                    "minutes_freed": cand["calibrated_minutes"],
                    "suggested_due_at": (now + timedelta(days=1)).isoformat(),
                }
            )
            reclaimed += cand["calibrated_minutes"]

        dispatcher.emit(
            db,
            DomainEventEnvelope(
                event_type="schedule.became_infeasible",
                source="balance_engine",
                payload={
                    "available_minutes": available_minutes,
                    "total_required_minutes": total_required,
                    "deficit_minutes": deficit,
                    "proposed_deferrals": len(proposed_deferrals),
                },
            ),
        )

    if feasible:
        summary = (
            f"Schedule is feasible: {work_minutes}m calibrated work + {recovery_minutes}m recovery "
            f"fits within {available_minutes}m available ({available_minutes - total_required}m buffer)."
        )
    else:
        defer_names = ", ".join(d["title"] for d in proposed_deferrals[:3])
        summary = (
            f"Schedule is overloaded by {deficit}m ({total_required}m needed vs {available_minutes}m available). "
            + (f"Recommendation: consider deferring {defer_names} to tomorrow." if defer_names else "Consider renegotiating a commitment.")
        )

    return {
        "feasible": feasible,
        "available_minutes": available_minutes,
        "work_minutes": work_minutes,
        "recovery_minutes": recovery_minutes,
        "total_required_minutes": total_required,
        "deficit_minutes": deficit,
        "summary": summary,
        "items": items,
        "proposed_deferrals": proposed_deferrals,
        "note": "No commitments were modified automatically; confirm any schedule changes explicitly.",
    }
