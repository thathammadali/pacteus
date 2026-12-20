"""Finance, Memory, History, Focus, Trajectory & Predictions routes."""
from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.api.schemas import (
    DecisionIn,
    FocusSessionOut,
    FocusStartIn,
    FocusUpdateIn,
    HallRecordIn,
    MemoryIn,
    MemoryOut,
    MoralEventIn,
    TransactionIn,
    TransactionOut,
)
from app.cores import service as cores_svc
from app.finance import service as finance_svc
from app.goals import service as goals_svc
from app.goals import trajectory as trajectory_svc
from app.history import service as history_svc
from app.infrastructure.db import get_db
from app.infrastructure.sse import sse_broker
from app.memory import service as memory_svc
from app.tasks import service as tasks_svc

router = APIRouter(prefix="/api/v1", tags=["life_history"])


# --- Finance ---
@router.get("/finance/transactions", response_model=list[TransactionOut])
def list_transactions(include_superseded: bool = False, db: Session = Depends(get_db)) -> list[TransactionOut]:
    return finance_svc.list_transactions(db, include_superseded=include_superseded)


@router.post("/finance/transactions", response_model=TransactionOut)
def create_transaction(body: TransactionIn, db: Session = Depends(get_db)) -> TransactionOut:
    tx = finance_svc.record_transaction(db, **body.model_dump())
    db.commit()
    db.refresh(tx)
    return tx


@router.get("/finance/weekly-review")
def get_weekly_review(days: int = 7, db: Session = Depends(get_db)) -> dict:
    review = finance_svc.get_weekly_review(db, days=days)
    review["transactions"] = [TransactionOut.model_validate(t) for t in review["transactions"]]
    return review


# --- Memory ---
@router.get("/memory/search")
def search_memory(
    q: str = "",
    category: str | None = None,
    scope: str | None = None,
    db: Session = Depends(get_db),
) -> list[dict]:
    return memory_svc.search_memories(db, query=q, category=category, scope=scope)


@router.get("/memory", response_model=list[MemoryOut])
def list_memory(
    status: str | None = None,
    category: str | None = None,
    scope: str | None = None,
    db: Session = Depends(get_db),
) -> list[MemoryOut]:
    return memory_svc.list_memories(db, status=status, category=category, scope=scope)


@router.post("/memory", response_model=MemoryOut)
def add_memory(body: MemoryIn, db: Session = Depends(get_db)) -> MemoryOut:
    mem, _created = memory_svc.add_memory(db, **body.model_dump())
    db.commit()
    db.refresh(mem)
    return mem


@router.post("/memory/{memory_id}/resolve", response_model=MemoryOut)
def resolve_memory(memory_id: str, decision: str, db: Session = Depends(get_db)) -> MemoryOut:
    try:
        mem = memory_svc.resolve_memory_conflict(db, memory_id, decision)
        db.commit()
        db.refresh(mem)
        return mem
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --- Past / History ---
@router.get("/history/activity")
def get_activity_history(limit: int = 100, db: Session = Depends(get_db)) -> list[dict]:
    rows = history_svc.list_activity(db, limit=limit)
    return [
        {
            "id": r.id,
            "source": r.source,
            "application": r.application,
            "window_title": r.window_title,
            "content_label": r.content_label,
            "duration_seconds": r.duration_seconds,
            "interpretation_label": r.interpretation_label,
            "provenance": r.provenance,
            "observed_at": r.observed_at,
        }
        for r in rows
    ]


@router.get("/history/moral")
def get_moral_history(db: Session = Depends(get_db)) -> list[dict]:
    return [
        {
            "id": m.id,
            "title": m.title,
            "description": m.description,
            "provenance": m.provenance,
            "reflection": m.reflection,
            "occurred_at": m.occurred_at,
        }
        for m in history_svc.list_moral_events(db)
    ]


@router.post("/history/moral")
def add_moral_event(body: MoralEventIn, db: Session = Depends(get_db)) -> dict:
    ev = history_svc.create_moral_event(db, **body.model_dump())
    db.commit()
    return {"id": ev.id, "title": ev.title, "occurred_at": ev.occurred_at}


class DecisionOutcomeIn(BaseModel):
    actual_outcome: str = Field(..., min_length=1)
    lessons_learned: str | None = None
    outcome_polarity: str = Field(default="mixed")  # positive | negative | mixed


@router.get("/history/decisions")
def get_decisions(db: Session = Depends(get_db)) -> list[dict]:
    return [
        {
            "id": d.id,
            "title": d.title,
            "context": d.context,
            "alternatives": d.alternatives,
            "reasoning": d.reasoning,
            "expected_outcome": d.expected_outcome,
            "actual_outcome": d.actual_outcome,
            "outcome_polarity": d.outcome_polarity,
            "lessons_learned": d.lessons_learned,
            "wisdom_delta": d.wisdom_delta,
            "outcome_recorded_at": d.outcome_recorded_at,
            "decided_at": d.decided_at,
        }
        for d in history_svc.list_decisions(db)
    ]


@router.get("/history/decisions/analytics")
def get_decision_analytics(db: Session = Depends(get_db)) -> dict:
    decisions = history_svc.list_decisions(db)
    positive = sum(1 for d in decisions if d.outcome_polarity == "positive")
    negative = sum(1 for d in decisions if d.outcome_polarity == "negative")
    mixed = sum(1 for d in decisions if d.outcome_polarity == "mixed" or (d.actual_outcome and not d.outcome_polarity))
    pending = sum(1 for d in decisions if not d.actual_outcome)
    recorded = positive + negative + mixed
    positive_rate_pct = round((positive / recorded) * 100) if recorded > 0 else 0
    lessons_count = sum(1 for d in decisions if d.lessons_learned and d.lessons_learned.strip())

    # Live Wisdom Core score & recent wisdom impact points
    wisdom_score = 0.0
    for c in cores_svc.list_cores_with_latest(db):
        if c["definition"].slug == "wisdom" and c["latest_assessment"] is not None:
            wisdom_score = round(float(c["latest_assessment"].score), 2)
            break

    # Chronological impact sparkline of recorded decisions
    recorded_rows = sorted(
        [d for d in decisions if d.actual_outcome],
        key=lambda d: d.outcome_recorded_at or d.decided_at,
    )
    running = 0.0
    impact_series = []
    for d in recorded_rows[-12:]:
        delta = float(d.wisdom_delta or 0.0)
        running = round(running + delta, 2)
        impact_series.append(
            {
                "id": d.id,
                "title": d.title,
                "polarity": d.outcome_polarity or "mixed",
                "delta": delta,
                "cumulative": running,
                "date": (d.outcome_recorded_at or d.decided_at).strftime("%b %d"),
            }
        )

    return {
        "total": len(decisions),
        "positive": positive,
        "negative": negative,
        "mixed": mixed,
        "pending": pending,
        "positive_rate_pct": positive_rate_pct,
        "lessons_count": lessons_count,
        "wisdom_score": wisdom_score,
        "impact_series": impact_series,
    }


@router.post("/history/decisions")
def add_decision(body: DecisionIn, db: Session = Depends(get_db)) -> dict:
    rec = history_svc.create_decision(db, **body.model_dump())
    db.commit()
    sse_broker.publish("state.changed", {"entity": "decision", "id": rec.id})
    return {"id": rec.id, "title": rec.title, "decided_at": rec.decided_at}


@router.patch("/history/decisions/{decision_id}/outcome")
def update_decision_outcome(
    decision_id: str,
    actual_outcome: str | None = Query(default=None),
    lessons_learned: str | None = Query(default=None),
    outcome_polarity: str | None = Query(default=None),
    body: DecisionOutcomeIn | None = None,
    db: Session = Depends(get_db),
) -> dict:
    ao = body.actual_outcome if body is not None else actual_outcome
    ll = body.lessons_learned if body is not None else lessons_learned
    pol = body.outcome_polarity if body is not None else outcome_polarity
    if not ao or not ao.strip():
        raise HTTPException(status_code=422, detail="actual_outcome is required")
    try:
        rec = history_svc.update_decision_outcome(
            db,
            decision_id,
            actual_outcome=ao,
            lessons_learned=ll,
            outcome_polarity=pol,
        )
        db.commit()
        sse_broker.publish("state.changed", {"entity": "decision", "id": rec.id, "polarity": rec.outcome_polarity})
        wisdom_score = 0.0
        for c in cores_svc.list_cores_with_latest(db):
            if c["definition"].slug == "wisdom" and c["latest_assessment"] is not None:
                wisdom_score = round(float(c["latest_assessment"].score), 2)
                break
        return {
            "id": rec.id,
            "actual_outcome": rec.actual_outcome,
            "outcome_polarity": rec.outcome_polarity,
            "lessons_learned": rec.lessons_learned,
            "wisdom_delta": round(float(getattr(rec, "_wisdom_change", 0.0)), 2) or None,  # what this save changed
            "wisdom_total": rec.wisdom_delta,  # what this decision has given in all
            "wisdom_score": wisdom_score,
        }
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/history/hall")
def get_hall(kind: str | None = None, db: Session = Depends(get_db)) -> list[dict]:
    return [
        {
            "id": h.id,
            "kind": h.kind,
            "title": h.title,
            "description": h.description,
            "lesson": h.lesson,
            "occurred_at": h.occurred_at,
        }
        for h in history_svc.list_hall_records(db, kind=kind)
    ]


@router.post("/history/hall")
def add_hall_record(body: HallRecordIn, db: Session = Depends(get_db)) -> dict:
    try:
        rec = history_svc.create_hall_record(db, **body.model_dump())
        db.commit()
        return {"id": rec.id, "kind": rec.kind, "title": rec.title}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/history/cores")
def get_core_history(core_slug: str | None = None, db: Session = Depends(get_db)) -> list[dict]:
    return [
        {
            "id": a.id,
            "core_slug": a.core_slug,
            "rubric_version": a.rubric_version,
            "qualitative_state": a.qualitative_state,
            "score": round(float(a.score), 2),
            "previous_score": round(float(a.previous_score), 2),
            "delta": round(float(a.delta), 2),
            "impact_scale": a.impact_scale,
            "event_source": a.event_source,
            "summary": a.summary,
            "confidence": a.confidence,
            "uncertainty_note": a.uncertainty_note,
            "assessed_at": a.assessed_at,
        }
        for a in cores_svc.get_core_history(db, core_slug=core_slug)
    ]


# --- Focus Sessions ---
@router.get("/focus/active", response_model=FocusSessionOut | None)
def get_active_focus(db: Session = Depends(get_db)) -> FocusSessionOut | None:
    return history_svc.get_active_focus_session(db)


@router.get("/focus", response_model=list[FocusSessionOut])
def list_focus(db: Session = Depends(get_db)) -> list[FocusSessionOut]:
    return history_svc.list_focus_sessions(db)


@router.post("/focus/start", response_model=FocusSessionOut)
def start_focus(body: FocusStartIn, db: Session = Depends(get_db)) -> FocusSessionOut:
    sess = history_svc.start_focus_session(db, label=body.label, task_id=body.task_id)
    db.commit()
    db.refresh(sess)
    return sess


@router.post("/focus/{session_id}/update", response_model=FocusSessionOut)
def update_focus(session_id: str, body: FocusUpdateIn, db: Session = Depends(get_db)) -> FocusSessionOut:
    try:
        sess = history_svc.update_focus_session(
            db,
            session_id,
            action=body.action,
            elapsed_seconds=body.elapsed_seconds,
            interruption_note=body.interruption_note,
        )
        db.commit()
        db.refresh(sess)
        return sess
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# --- Future: Trajectory & Cautious Scenario Predictions ---
class TrajectoryPulseIn(BaseModel):
    title: str = Field(..., min_length=1, max_length=250)
    alignment: str = Field(default="on_goal")  # on_goal | off_track
    duration_minutes: int = Field(default=30, ge=1, le=720)
    goal_id: str | None = None


@router.get("/future/trajectory")
def get_overall_trajectory(
    days: int = Query(default=14, ge=7, le=60),
    goal_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
) -> dict:
    return trajectory_svc.build_trajectory_payload(db, days=days, goal_id=goal_id)


@router.post("/future/trajectory/pulse")
def log_trajectory_pulse(body: TrajectoryPulseIn, db: Session = Depends(get_db)) -> dict:
    obs = trajectory_svc.record_trajectory_pulse(
        db,
        title=body.title,
        alignment=body.alignment,
        duration_minutes=body.duration_minutes,
        goal_id=body.goal_id,
    )
    db.commit()
    db.refresh(obs)
    sse_broker.publish("state.changed", {"entity": "activity", "id": obs.id, "alignment": obs.interpretation_label})
    return {
        "id": obs.id,
        "application": obs.application,
        "window_title": obs.window_title,
        "alignment": obs.interpretation_label,
        "duration_seconds": obs.duration_seconds,
        "observed_at": obs.observed_at.isoformat(),
    }


@router.get("/future/predictions")
def get_scenario_predictions(db: Session = Depends(get_db)) -> dict:
    goals = goals_svc.list_goals(db)
    open_tasks = tasks_svc.list_tasks(db, status="open")
    completed_tasks = tasks_svc.list_tasks(db, status="completed")
    total = len(open_tasks) + len(completed_tasks)
    completion_ratio = (len(completed_tasks) / total) if total > 0 else None

    scenarios = [
        {
            "scenario": "Continue current pace",
            "assumptions": [
                f"{len(open_tasks)} open tasks/commitments currently queued",
                f"{len(goals)} tracked goals",
            ],
            "outlook": (
                "Steady completion if focus sessions remain consistent."
                if (completion_ratio is None or completion_ratio >= 0.5)
                else "Backlog growth risk if open tasks continue outpacing completions."
            ),
            "confidence": "low" if total < 5 else "moderate",
            "uncertainty": "Projections are tentative scenarios, not guaranteed forecasts.",
        },
        {
            "scenario": "Increase consistency (+2 focus blocks/week)",
            "assumptions": ["No new major commitments added this week", "Daily rest protected"],
            "outlook": "Higher likelihood of clearing urgent tasks ahead of deadlines.",
            "confidence": "moderate",
            "uncertainty": "Assumes estimates match actual task duration.",
        },
    ]
    return {"scenarios": scenarios}
