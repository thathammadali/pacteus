"""Goals, Roadmaps, Milestones (verified vs probable separation), and Trajectory."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.db import utc_now
from app.infrastructure.models import Goal, GoalDependency, Milestone, Task


def create_goal(
    db: Session,
    *,
    title: str,
    description: str | None = None,
    motivation: str | None = None,
    kind: str = "goal",
    target_date: datetime | None = None,
    target_phrase: str | None = None,
    milestones: list[str] | None = None,
    provenance: str = "user_report",
) -> Goal:
    goal = Goal(
        title=title,
        description=description,
        motivation=motivation,
        kind=kind,
        target_date=target_date,
        target_phrase=target_phrase,
        provenance=provenance,
    )
    db.add(goal)
    db.flush()
    for idx, m_title in enumerate(milestones or []):
        db.add(
            Milestone(
                goal_id=goal.id,
                title=m_title,
                verification_status="unverified",
                order_index=idx,
            )
        )
    db.flush()
    return goal


def list_goals(db: Session) -> list[Goal]:
    return db.query(Goal).order_by(Goal.created_at.desc()).all()


def update_goal(db: Session, goal_id: str, updates: dict[str, Any]) -> Goal:
    goal = get_goal(db, goal_id)
    prev_status = goal.status
    allowed = {"title", "description", "motivation", "kind", "status", "target_date", "target_phrase"}
    for k, v in updates.items():
        if k in allowed:
            if k == "status" and v not in {"active", "paused", "completed", "abandoned"}:
                raise ValueError(f"Invalid goal status '{v}'")
            if k == "kind" and v not in {"goal", "aspiration"}:
                raise ValueError(f"Invalid goal kind '{v}'")
            setattr(goal, k, v)
    db.flush()
    if prev_status != "completed" and goal.status == "completed":
        from app.cores import service as cores_svc

        cores_svc.record_verified_event_shift(
            db,
            event_kind="goal_completed",
            title=goal.title,
            record_id=goal.id,
        )
    return goal


def delete_goal(db: Session, goal_id: str) -> None:
    goal = get_goal(db, goal_id)
    db.query(Task).filter(Task.goal_id == goal_id).update({"goal_id": None}, synchronize_session=False)
    db.delete(goal)
    db.flush()


def list_goals_enriched(db: Session) -> list[dict[str, Any]]:
    goals = list_goals(db)
    out: list[dict[str, Any]] = []
    for g in goals:
        traj = get_goal_trajectory(db, g.id)
        out.append(
            {
                "id": g.id,
                "title": g.title,
                "description": g.description,
                "motivation": g.motivation,
                "kind": g.kind,
                "status": g.status,
                "target_date": g.target_date,
                "target_phrase": g.target_phrase,
                "progress_percent": g.progress_percent,
                "provenance": g.provenance,
                "created_at": g.created_at,
                "milestones": g.milestones,
                "direction": traj["direction"],
                "tasks_open": traj["tasks_open"],
                "tasks_completed": traj["tasks_completed"],
                "minutes_invested": traj["minutes_invested"],
            }
        )
    return out


def get_goal(db: Session, goal_id: str) -> Goal:
    goal = db.query(Goal).filter(Goal.id == goal_id).first()
    if goal is None:
        raise ValueError(f"Goal '{goal_id}' not found")
    return goal


def add_milestone(db: Session, goal_id: str, title: str, due_at: datetime | None = None) -> Milestone:
    goal = get_goal(db, goal_id)
    idx = len(goal.milestones)
    m = Milestone(goal_id=goal_id, title=title, due_at=due_at, order_index=idx, verification_status="unverified")
    db.add(m)
    db.flush()
    _recompute_goal_progress(db, goal)
    return m


def update_milestone_status(
    db: Session,
    milestone_id: str,
    verification_status: str,
    actor: str = "user",
) -> Milestone:
    """Enforce PRD §4.4: LLM/inferred updates cannot mark 'verified_complete' directly."""
    m = db.query(Milestone).filter(Milestone.id == milestone_id).first()
    if m is None:
        raise ValueError(f"Milestone '{milestone_id}' not found")

    if verification_status == "verified_complete" and actor != "user":
        verification_status = "probable_complete"

    if verification_status not in {"unverified", "probable_complete", "verified_complete"}:
        raise ValueError(f"Invalid verification_status '{verification_status}'")

    prev_verif = m.verification_status
    m.verification_status = verification_status
    m.completed_at = utc_now() if verification_status in {"probable_complete", "verified_complete"} else None
    db.flush()
    goal = get_goal(db, m.goal_id)
    _recompute_goal_progress(db, goal)
    if prev_verif != "verified_complete" and verification_status == "verified_complete":
        from app.cores import service as cores_svc

        cores_svc.record_verified_event_shift(
            db,
            event_kind="milestone_verified",
            title=f"{goal.title}: {m.title}",
            record_id=m.id,
        )
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="goal.milestone_updated",
            source=actor,
            subject_id=m.id,
            payload={"goal_id": m.goal_id, "verification_status": verification_status},
        ),
    )
    return m


def _recompute_goal_progress(db: Session, goal: Goal) -> None:
    db.refresh(goal)
    if not goal.milestones:
        return
    verified = sum(1 for m in goal.milestones if m.verification_status == "verified_complete")
    goal.progress_percent = round((verified / len(goal.milestones)) * 100)
    db.flush()


def add_dependency(db: Session, goal_id: str, depends_on_goal_id: str) -> GoalDependency:
    if goal_id == depends_on_goal_id:
        raise ValueError("A goal cannot depend on itself")
    get_goal(db, goal_id)
    get_goal(db, depends_on_goal_id)
    dep = GoalDependency(goal_id=goal_id, depends_on_goal_id=depends_on_goal_id)
    db.add(dep)
    db.flush()
    return dep


def get_goal_trajectory(db: Session, goal_id: str) -> dict[str, Any]:
    goal = get_goal(db, goal_id)
    tasks = db.query(Task).filter(Task.goal_id == goal_id).all()
    verified_milestones = sum(1 for m in goal.milestones if m.verification_status == "verified_complete")
    probable_milestones = sum(1 for m in goal.milestones if m.verification_status == "probable_complete")
    total_milestones = len(goal.milestones)
    completed_tasks = sum(1 for t in tasks if t.status == "completed")
    open_tasks = sum(1 for t in tasks if t.status in {"open", "in_progress"})
    minutes_invested = sum(t.actual_minutes or 0 for t in tasks)

    if goal.status == "completed" or (total_milestones > 0 and verified_milestones == total_milestones):
        direction = "on_track_completed"
    elif open_tasks == 0 and verified_milestones == 0 and total_milestones > 0:
        direction = "stagnant_needs_action"
    elif completed_tasks > 0 or verified_milestones > 0 or probable_milestones > 0:
        direction = "progressing"
    else:
        direction = "early_stage"

    return {
        "goal_id": goal.id,
        "title": goal.title,
        "status": goal.status,
        "direction": direction,
        "progress_percent": goal.progress_percent,
        "milestones_total": total_milestones,
        "milestones_verified": verified_milestones,
        "milestones_probable": probable_milestones,
        "tasks_completed": completed_tasks,
        "tasks_open": open_tasks,
        "minutes_invested": minutes_invested,
        "target_date": goal.target_date,
    }
