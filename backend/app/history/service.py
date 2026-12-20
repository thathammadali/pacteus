"""History, Activity, Moral History, Decision Journal, Hall of Fame & Shame, and Focus Sessions."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import (
    ActivityObservation,
    DecisionRecord,
    FocusSession,
    HallRecord,
    MoralEvent,
)


def record_activity(
    db: Session,
    *,
    source: str,
    application: str,
    window_title: str | None = None,
    content_label: str | None = None,
    duration_seconds: int = 0,
    interpretation_label: str | None = None,
    provenance: str = "direct_observation",
) -> ActivityObservation:
    obs = ActivityObservation(
        source=source,
        application=application,
        window_title=window_title,
        content_label=content_label,
        duration_seconds=duration_seconds,
        interpretation_label=interpretation_label,
        provenance=provenance,
    )
    db.add(obs)
    db.flush()
    return obs


def list_activity(db: Session, limit: int = 100) -> list[ActivityObservation]:
    return db.query(ActivityObservation).order_by(ActivityObservation.observed_at.desc()).limit(limit).all()


def create_moral_event(
    db: Session,
    *,
    title: str,
    description: str,
    provenance: str = "user_report",
    reflection: str | None = None,
    polarity: str | None = None,
    impact_scale: str = "minor",
) -> MoralEvent:
    ev = MoralEvent(title=title, description=description, provenance=provenance, reflection=reflection)
    db.add(ev)
    db.flush()
    if polarity in {"positive", "negative"}:
        from app.cores import service as cores_svc

        cores_svc.record_verified_event_shift(
            db,
            event_kind="moral_event",
            title=title,
            record_id=ev.id,
            polarity=polarity,
            impact_scale=impact_scale,
        )
    return ev


def list_moral_events(db: Session) -> list[MoralEvent]:
    return db.query(MoralEvent).order_by(MoralEvent.occurred_at.desc()).all()


def create_decision(
    db: Session,
    *,
    title: str,
    context: str,
    alternatives: list[str],
    reasoning: str,
    expected_outcome: str | None = None,
) -> DecisionRecord:
    rec = DecisionRecord(
        title=title,
        context=context,
        alternatives=alternatives,
        reasoning=reasoning,
        expected_outcome=expected_outcome,
    )
    db.add(rec)
    db.flush()
    return rec


def update_decision_outcome(
    db: Session,
    decision_id: str,
    *,
    actual_outcome: str,
    lessons_learned: str | None = None,
    outcome_polarity: str | None = None,
) -> DecisionRecord:
    rec = db.query(DecisionRecord).filter(DecisionRecord.id == decision_id).first()
    if rec is None:
        raise ValueError(f"Decision '{decision_id}' not found")
    clean_pol = (outcome_polarity or "").strip().lower() or "mixed"
    if clean_pol not in {"positive", "negative", "mixed"}:
        clean_pol = "mixed"
    rec.actual_outcome = actual_outcome.strip()
    rec.lessons_learned = lessons_learned.strip() if lessons_learned and lessons_learned.strip() else None
    rec.outcome_polarity = clean_pol
    rec.outcome_recorded_at = utc_now()
    db.flush()

    from app.cores import service as cores_svc

    applied = cores_svc.record_verified_event_shift(
        db,
        event_kind="decision_outcome",
        title=rec.title,
        record_id=rec.id,
        polarity=clean_pol,
        impact_scale="with_lessons" if rec.lessons_learned else "no_lessons",
    )
    if applied:
        rec.wisdom_delta = round(float(applied[0].delta), 2)
    db.flush()
    return rec


def list_decisions(db: Session) -> list[DecisionRecord]:
    return db.query(DecisionRecord).order_by(DecisionRecord.decided_at.desc()).all()


def create_hall_record(
    db: Session,
    *,
    kind: str,
    title: str,
    description: str,
    lesson: str | None = None,
) -> HallRecord:
    if kind not in {"fame", "shame"}:
        raise ValueError("kind must be 'fame' or 'shame'")
    rec = HallRecord(kind=kind, title=title, description=description, lesson=lesson)
    db.add(rec)
    db.flush()
    from app.cores import service as cores_svc

    cores_svc.record_verified_event_shift(
        db,
        event_kind="hall_record",
        title=title,
        record_id=rec.id,
        hall_kind=kind,
    )
    return rec


def list_hall_records(db: Session, kind: str | None = None) -> list[HallRecord]:
    q = db.query(HallRecord)
    if kind:
        q = q.filter(HallRecord.kind == kind)
    return q.order_by(HallRecord.occurred_at.desc()).all()


# ---------------------------------------------------------------------------
# Focus Sessions
# ---------------------------------------------------------------------------


def start_focus_session(db: Session, *, label: str = "Focus Session", task_id: str | None = None) -> FocusSession:
    active = db.query(FocusSession).filter(FocusSession.status.in_(["active", "paused"])).first()
    if active is not None:
        return active
    session = FocusSession(label=label, task_id=task_id, status="active")
    db.add(session)
    db.flush()
    dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_type="focus.session_started",
            source="user",
            subject_id=session.id,
            payload={"label": label, "task_id": task_id},
        ),
    )
    return session


def get_active_focus_session(db: Session) -> FocusSession | None:
    return db.query(FocusSession).filter(FocusSession.status.in_(["active", "paused"])).first()


def update_focus_session(
    db: Session,
    session_id: str,
    *,
    action: str,  # pause | resume | end
    elapsed_seconds: int | None = None,
    interruption_note: str | None = None,
) -> FocusSession:
    session = db.query(FocusSession).filter(FocusSession.id == session_id).first()
    if session is None:
        raise ValueError(f"Focus session '{session_id}' not found")

    if elapsed_seconds is not None:
        session.elapsed_seconds = max(session.elapsed_seconds, elapsed_seconds)

    if interruption_note:
        session.interruption_notes = [*session.interruption_notes, interruption_note]

    if action == "pause" and session.status == "active":
        session.status = "paused"
        session.pause_count += 1
    elif action == "resume" and session.status == "paused":
        session.status = "active"
    elif action == "end":
        was_ended = session.status == "ended"
        session.status = "ended"
        session.ended_at = utc_now()
        if elapsed_seconds is None:
            started = ensure_utc(session.started_at) or utc_now()
            session.elapsed_seconds = max(session.elapsed_seconds, int((utc_now() - started).total_seconds()))
        if not was_ended and session.elapsed_seconds >= 900:
            from app.cores import service as cores_svc

            cores_svc.record_verified_event_shift(
                db,
                event_kind="focus_completed",
                title=session.label,
                record_id=session.id,
                elapsed_seconds=session.elapsed_seconds,
            )
        dispatcher.emit(
            db,
            DomainEventEnvelope(
                event_type="focus.session_ended",
                source="user",
                subject_id=session.id,
                payload={"elapsed_seconds": session.elapsed_seconds, "pause_count": session.pause_count},
            ),
        )
    db.flush()
    return session


def list_focus_sessions(db: Session, limit: int = 30) -> list[FocusSession]:
    return db.query(FocusSession).order_by(FocusSession.started_at.desc()).limit(limit).all()
