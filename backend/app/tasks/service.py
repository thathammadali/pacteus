"""Unified Task, Commitment, Calendar, and Eisenhower Matrix domain service."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.config import settings
from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import Task


def is_task_urgent(
    task: Task,
    now: datetime | None = None,
    urgent_threshold_hours: int | None = None,
) -> bool:
    if task.is_urgent_override is not None:
        return bool(task.is_urgent_override)
    if task.due_at is None:
        return False
    ref = now or utc_now()
    due = ensure_utc(task.due_at)
    assert due is not None
    hours = (due - ref).total_seconds() / 3600.0
    threshold = urgent_threshold_hours if urgent_threshold_hours is not None else settings.urgent_threshold_hours
    return hours <= threshold


def classify_quadrant(
    task: Task,
    now: datetime | None = None,
    urgent_threshold_hours: int | None = None,
) -> str:
    urgent = is_task_urgent(task, now=now, urgent_threshold_hours=urgent_threshold_hours)
    important = bool(task.is_important)
    if urgent and important:
        return "do_now"
    if not urgent and important:
        return "schedule"
    if urgent and not important:
        return "delegate"
    return "eliminate"


def normalize_subtasks(raw: list[Any] | None) -> list[dict[str, Any]]:
    """Normalize string/dict/model subtask entries into deduplicated {title, done} dicts."""
    if not raw:
        return []
    out: list[dict[str, Any]] = []
    seen_idx: dict[str, int] = {}
    for item in raw:
        if isinstance(item, str):
            title = item.strip()
            done = False
        elif isinstance(item, dict):
            title = str(item.get("title") or "").strip()
            done = bool(item.get("done", False))
        elif hasattr(item, "title"):
            title = str(getattr(item, "title") or "").strip()
            done = bool(getattr(item, "done", False))
        else:
            continue
        if not title:
            continue
        key = title.lower()
        if key in seen_idx:
            if done:
                out[seen_idx[key]]["done"] = True
            continue
        seen_idx[key] = len(out)
        out.append({"title": title[:200], "done": done})
    return out


def create_task(
    db: Session,
    *,
    title: str,
    kind: str = "task",
    description: str | None = None,
    is_important: bool = False,
    is_urgent_override: bool | None = None,
    due_at: datetime | None = None,
    scheduled_start: datetime | None = None,
    scheduled_end: datetime | None = None,
    estimated_minutes: int | None = None,
    counterparty: str | None = None,
    person_id: str | None = None,
    organization_id: str | None = None,
    ongoing_item_id: str | None = None,
    goal_id: str | None = None,
    subtasks: list[Any] | None = None,
    provenance: str = "user_report",
    source_message_id: str | None = None,
    actor: str = "user",
) -> Task:
    if counterparty or description or title:
        from app.relationships import service as rel_svc

        resolved = rel_svc.resolve_commitment_links(
            db,
            counterparty=counterparty,
            text=f"{title} {description or ''}",
        )
        person_id = person_id or resolved["person_id"]
        organization_id = organization_id or resolved["organization_id"]
        ongoing_item_id = ongoing_item_id or resolved["ongoing_item_id"]

    task = Task(
        title=title,
        kind=kind,
        description=description,
        is_important=is_important,
        is_urgent_override=is_urgent_override,
        due_at=due_at,
        scheduled_start=scheduled_start,
        scheduled_end=scheduled_end,
        estimated_minutes=estimated_minutes,
        counterparty=counterparty,
        person_id=person_id,
        organization_id=organization_id,
        ongoing_item_id=ongoing_item_id,
        goal_id=goal_id,
        subtasks=normalize_subtasks(subtasks),
        provenance=provenance,
        source_message_id=source_message_id,
    )
    db.add(task)
    db.flush()

    ev_type = "commitment.created" if kind == "commitment" else "task.created"
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type=ev_type,
            source=actor,
            subject_id=task.id,
            payload={"title": title, "kind": kind, "counterparty": counterparty},
        ),
    )
    return task


def list_tasks(
    db: Session,
    *,
    kind: str | None = None,
    status: str | None = None,
    ongoing_item_id: str | None = None,
    goal_id: str | None = None,
) -> list[Task]:
    q = db.query(Task)
    if kind:
        q = q.filter(Task.kind == kind)
    if status:
        q = q.filter(Task.status == status)
    if ongoing_item_id:
        q = q.filter(Task.ongoing_item_id == ongoing_item_id)
    if goal_id:
        q = q.filter(Task.goal_id == goal_id)
    return q.order_by(Task.due_at.asc().nulls_last(), Task.created_at.desc()).all()


def get_task(db: Session, task_id: str) -> Task:
    task = db.query(Task).filter(Task.id == task_id).first()
    if task is None:
        raise ValueError(f"Task '{task_id}' not found")
    return task


def update_task(db: Session, task_id: str, updates: dict[str, Any], actor: str = "user") -> Task:
    task = get_task(db, task_id)
    prev_status = task.status
    allowed = {
        "title",
        "description",
        "kind",
        "status",
        "is_important",
        "is_urgent_override",
        "due_at",
        "scheduled_start",
        "scheduled_end",
        "estimated_minutes",
        "actual_minutes",
        "counterparty",
        "person_id",
        "organization_id",
        "ongoing_item_id",
        "goal_id",
        "subtasks",
    }
    for k, v in updates.items():
        if k in allowed:
            if k == "subtasks":
                setattr(task, k, normalize_subtasks(v))
                flag_modified(task, "subtasks")
            else:
                setattr(task, k, v)

    if any(k in updates for k in ("title", "description", "counterparty")) and (
        not task.person_id or not task.organization_id or not task.ongoing_item_id
    ):
        from app.relationships import service as rel_svc

        resolved = rel_svc.resolve_commitment_links(
            db,
            counterparty=task.counterparty,
            text=f"{task.title} {task.description or ''}",
        )
        if not task.person_id and resolved["person_id"]:
            task.person_id = resolved["person_id"]
        if not task.organization_id and resolved["organization_id"]:
            task.organization_id = resolved["organization_id"]
        if not task.ongoing_item_id and resolved["ongoing_item_id"]:
            task.ongoing_item_id = resolved["ongoing_item_id"]

    if task.status == "completed" and prev_status != "completed":
        task.completed_at = utc_now()
    elif task.status != "completed":
        task.completed_at = None

    db.flush()

    if task.status != prev_status:
        from app.cores import service as cores_svc

        if task.status == "completed":
            ev_type = "commitment.completed" if task.kind == "commitment" else "task.completed"
            due = ensure_utc(task.due_at)
            on_time = due is None or (ensure_utc(task.completed_at) or utc_now()) <= due
            cores_svc.record_verified_event_shift(
                db,
                event_kind="task_completed",
                title=task.title,
                record_id=task.id,
                important=bool(task.is_important),
                on_time=on_time,
                task_kind=task.kind,
                has_counterparty=bool(task.person_id or task.organization_id or task.counterparty),
            )
        elif task.status == "renegotiated" and task.kind == "commitment":
            ev_type = "commitment.renegotiated"
            cores_svc.record_verified_event_shift(
                db,
                event_kind="commitment_renegotiated",
                title=task.title,
                record_id=task.id,
            )
        elif task.status == "cancelled" and task.kind == "commitment":
            ev_type = "commitment.broken"
            cores_svc.record_verified_event_shift(
                db,
                event_kind="commitment_broken",
                title=task.title,
                record_id=task.id,
                has_counterparty=bool(task.person_id or task.organization_id or task.counterparty),
            )
        else:
            ev_type = "commitment.updated" if task.kind == "commitment" else "task.updated"
        dispatcher.emit(
            db,
            DomainEventEnvelope(
                event_type=ev_type,
                source=actor,
                subject_id=task.id,
                payload={"status": task.status, "title": task.title},
            ),
        )
    return task


def move_matrix_quadrant(db: Session, task_id: str, quadrant: str) -> Task:
    mapping = {
        "do_now": (True, True),
        "schedule": (True, False),
        "delegate": (False, True),
        "eliminate": (False, False),
    }
    if quadrant not in mapping:
        raise ValueError(f"Invalid quadrant '{quadrant}'")
    important, urgent = mapping[quadrant]
    return update_task(db, task_id, {"is_important": important, "is_urgent_override": urgent})


def get_matrix_view(db: Session) -> dict[str, list[Task]]:
    now = utc_now()
    active = (
        db.query(Task)
        .filter(Task.status.in_(["open", "in_progress", "renegotiated"]))
        .order_by(Task.due_at.asc().nulls_last(), Task.created_at.desc())
        .all()
    )
    quadrants: dict[str, list[Task]] = {"do_now": [], "schedule": [], "delegate": [], "eliminate": []}
    for t in active:
        quadrants[classify_quadrant(t, now=now)].append(t)
    return quadrants


def get_calendar_view(db: Session, start: datetime | None = None, end: datetime | None = None) -> list[Task]:
    now = utc_now()
    s = ensure_utc(start) or (now - timedelta(days=7))
    e = ensure_utc(end) or (now + timedelta(days=30))
    all_tasks = db.query(Task).filter(Task.status != "cancelled").all()
    results = []
    for t in all_tasks:
        sched_start = ensure_utc(t.scheduled_start)
        sched_end = ensure_utc(t.scheduled_end)
        if sched_start is not None:
            ev_end = sched_end if sched_end is not None and sched_end >= sched_start else sched_start
            if ev_end >= s and sched_start <= e:
                results.append(t)
        else:
            due = ensure_utc(t.due_at)
            if due is not None and s <= due <= e:
                results.append(t)
    results.sort(key=lambda t: ensure_utc(t.scheduled_start) or ensure_utc(t.due_at) or now)
    return results
