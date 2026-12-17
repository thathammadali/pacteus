"""Tasks, Commitments, Matrix, Calendar, Goals, Ongoing, and Opportunities routes."""
from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy.orm import Session

from app.api.schemas import (
    GoalIn,
    GoalOut,
    GoalUpdateIn,
    MatrixMoveIn,
    MilestoneCreateIn,
    MilestoneOut,
    MilestoneStatusIn,
    OngoingConcludeIn,
    OngoingItemIn,
    OngoingItemOut,
    OpportunityIn,
    OpportunityOut,
    ReminderIn,
    ReminderOut,
    ReminderSnoozeIn,
    ReminderUpdateIn,
    TaskIn,
    TaskOut,
    TaskUpdateIn,
)
from app.goals import service as goals_svc
from app.infrastructure.db import get_db
from app.ongoing import service as ongoing_svc
from app.reminders import service as reminders_svc
from app.tasks import service as tasks_svc

router = APIRouter(prefix="/api/v1", tags=["planning"])


# --- Tasks & Commitments ---
@router.get("/tasks", response_model=list[TaskOut])
def list_tasks(kind: str | None = None, status: str | None = None, db: Session = Depends(get_db)) -> list[TaskOut]:
    return tasks_svc.list_tasks(db, kind=kind, status=status)


@router.post("/tasks", response_model=TaskOut)
def create_task(body: TaskIn, db: Session = Depends(get_db)) -> TaskOut:
    t = tasks_svc.create_task(db, **body.model_dump())
    db.commit()
    db.refresh(t)
    return t


@router.patch("/tasks/{task_id}", response_model=TaskOut)
def update_task(task_id: str, body: TaskUpdateIn, db: Session = Depends(get_db)) -> TaskOut:
    try:
        t = tasks_svc.update_task(db, task_id, body.model_dump(exclude_unset=True))
        db.commit()
        db.refresh(t)
        return t
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.get("/commitments", response_model=list[TaskOut])
def list_commitments(status: str | None = None, db: Session = Depends(get_db)) -> list[TaskOut]:
    return tasks_svc.list_tasks(db, kind="commitment", status=status)


@router.post("/commitments", response_model=TaskOut)
def create_commitment(body: TaskIn, db: Session = Depends(get_db)) -> TaskOut:
    data = body.model_dump()
    data["kind"] = "commitment"
    t = tasks_svc.create_task(db, **data)
    db.commit()
    db.refresh(t)
    return t


# --- Calendar & Eisenhower Matrix (Views over shared Task records) ---
@router.get("/calendar", response_model=list[TaskOut])
def get_calendar(
    start: datetime | None = None,
    end: datetime | None = None,
    db: Session = Depends(get_db),
) -> list[TaskOut]:
    return tasks_svc.get_calendar_view(db, start=start, end=end)


@router.get("/matrix")
def get_matrix(db: Session = Depends(get_db)) -> dict[str, list[TaskOut]]:
    quads = tasks_svc.get_matrix_view(db)
    return {k: [TaskOut.model_validate(t) for t in v] for k, v in quads.items()}


@router.post("/matrix/{task_id}/move", response_model=TaskOut)
def move_matrix_item(task_id: str, body: MatrixMoveIn, db: Session = Depends(get_db)) -> TaskOut:
    try:
        t = tasks_svc.move_matrix_quadrant(db, task_id, body.quadrant)
        db.commit()
        db.refresh(t)
        return t
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --- Goals & Roadmaps ---
@router.get("/goals", response_model=list[GoalOut])
def list_goals(db: Session = Depends(get_db)) -> list[GoalOut]:
    return [GoalOut(**item) for item in goals_svc.list_goals_enriched(db)]


@router.post("/goals", response_model=GoalOut)
def create_goal(body: GoalIn, db: Session = Depends(get_db)) -> GoalOut:
    g = goals_svc.create_goal(db, **body.model_dump())
    db.commit()
    db.refresh(g)
    return g


@router.patch("/goals/{goal_id}", response_model=GoalOut)
def update_goal(goal_id: str, body: GoalUpdateIn, db: Session = Depends(get_db)) -> GoalOut:
    try:
        g = goals_svc.update_goal(db, goal_id, body.model_dump(exclude_unset=True))
        db.commit()
        db.refresh(g)
        return g
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.delete("/goals/{goal_id}")
def delete_goal(goal_id: str, db: Session = Depends(get_db)) -> dict:
    try:
        goals_svc.delete_goal(db, goal_id)
        db.commit()
        return {"deleted": True, "id": goal_id}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/goals/{goal_id}/milestones", response_model=MilestoneOut)
def create_goal_milestone(goal_id: str, body: MilestoneCreateIn, db: Session = Depends(get_db)) -> MilestoneOut:
    try:
        m = goals_svc.add_milestone(db, goal_id, body.title, due_at=body.due_at)
        db.commit()
        db.refresh(m)
        return m
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/goals/milestones/{milestone_id}/status")
def update_milestone_status(milestone_id: str, body: MilestoneStatusIn, db: Session = Depends(get_db)) -> dict:
    try:
        m = goals_svc.update_milestone_status(db, milestone_id, body.verification_status, actor=body.actor)
        db.commit()
        return {"id": m.id, "verification_status": m.verification_status}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/goals/{goal_id}/trajectory")
def get_goal_trajectory(goal_id: str, db: Session = Depends(get_db)) -> dict:
    try:
        return goals_svc.get_goal_trajectory(db, goal_id)
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# --- Ongoing & Opportunities ---
@router.get("/ongoing", response_model=list[OngoingItemOut])
def list_ongoing(active_only: bool = False, db: Session = Depends(get_db)) -> list[OngoingItemOut]:
    return ongoing_svc.list_ongoing_items(db, active_only=active_only)


@router.post("/ongoing", response_model=OngoingItemOut)
def create_ongoing(body: OngoingItemIn, db: Session = Depends(get_db)) -> OngoingItemOut:
    item = ongoing_svc.create_ongoing_item(db, **body.model_dump())
    db.commit()
    db.refresh(item)
    return item


@router.post("/ongoing/{item_id}/conclude", response_model=OngoingItemOut)
def conclude_ongoing(item_id: str, body: OngoingConcludeIn, db: Session = Depends(get_db)) -> OngoingItemOut:
    try:
        item = ongoing_svc.conclude_ongoing_item(
            db,
            item_id,
            outcome=body.outcome,
            notes=body.notes,
            record_to_hall=body.record_to_hall,
        )
        db.commit()
        db.refresh(item)
        return item
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.get("/opportunities", response_model=list[OpportunityOut])
def list_opportunities(db: Session = Depends(get_db)) -> list[OpportunityOut]:
    return ongoing_svc.list_opportunities(db)


@router.post("/opportunities", response_model=OpportunityOut)
def create_opportunity(body: OpportunityIn, db: Session = Depends(get_db)) -> OpportunityOut:
    opp = ongoing_svc.create_opportunity(db, **body.model_dump())
    db.commit()
    db.refresh(opp)
    return opp


@router.post("/opportunities/{opp_id}/decide", response_model=OpportunityOut)
def decide_opportunity(opp_id: str, decision: str, db: Session = Depends(get_db)) -> OpportunityOut:
    try:
        opp = ongoing_svc.decide_opportunity(db, opp_id, decision)
        db.commit()
        db.refresh(opp)
        return opp
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


# --- Reminders ---
@router.get("/reminders", response_model=list[ReminderOut])
def list_reminders(status: str | None = None, db: Session = Depends(get_db)) -> list[ReminderOut]:
    return reminders_svc.list_reminders(db, status=status)


@router.post("/reminders", response_model=ReminderOut)
def create_reminder(body: ReminderIn, db: Session = Depends(get_db)) -> ReminderOut:
    try:
        rem = reminders_svc.create_reminder(db, **body.model_dump())
        db.commit()
        db.refresh(rem)
        return rem
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.patch("/reminders/{reminder_id}", response_model=ReminderOut)
def update_reminder(reminder_id: str, body: ReminderUpdateIn, db: Session = Depends(get_db)) -> ReminderOut:
    try:
        rem = reminders_svc.update_reminder(db, reminder_id, body.model_dump(exclude_unset=True))
        db.commit()
        db.refresh(rem)
        return rem
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/reminders/{reminder_id}/snooze", response_model=ReminderOut)
def snooze_reminder(
    reminder_id: str,
    body: ReminderSnoozeIn | None = None,
    db: Session = Depends(get_db),
) -> ReminderOut:
    try:
        mins = body.minutes if body is not None else 15
        rem = reminders_svc.snooze_reminder(db, reminder_id, minutes=mins)
        db.commit()
        db.refresh(rem)
        return rem
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/reminders/{reminder_id}/dismiss", response_model=ReminderOut)
def dismiss_reminder(reminder_id: str, db: Session = Depends(get_db)) -> ReminderOut:
    try:
        rem = reminders_svc.dismiss_reminder(db, reminder_id)
        db.commit()
        db.refresh(rem)
        return rem
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.delete("/reminders/{reminder_id}", response_model=ReminderOut)
def cancel_reminder(reminder_id: str, db: Session = Depends(get_db)) -> ReminderOut:
    try:
        rem = reminders_svc.cancel_reminder(db, reminder_id)
        db.commit()
        db.refresh(rem)
        return rem
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/reminders/fire-due")
def fire_due_reminders(db: Session = Depends(get_db)) -> dict:
    fired = reminders_svc.fire_due_reminders(db, send_os_notifications=True)
    db.commit()
    return {"fired": fired, "count": len(fired)}
