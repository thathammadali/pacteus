"""Idempotent internal event dispatcher."""
from __future__ import annotations

from collections.abc import Callable
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.events.contracts import DomainEventEnvelope
from app.infrastructure.models import DomainEvent
from app.infrastructure.sse import sse_broker

SubscriberFn = Callable[[Session, DomainEventEnvelope], None]


class EventDispatcher:
    def __init__(self) -> None:
        self._subscribers: dict[str, list[SubscriberFn]] = {}

    def subscribe(self, event_type: str, fn: SubscriberFn) -> None:
        self._subscribers.setdefault(event_type, []).append(fn)

    def emit(self, db: Session, envelope: DomainEventEnvelope) -> tuple[DomainEvent, bool]:
        """Persist event idempotently. Returns (row, created). Duplicate event_id is a no-op."""
        existing = db.query(DomainEvent).filter(DomainEvent.event_id == envelope.event_id).first()
        if existing is not None:
            return existing, False

        row = DomainEvent(
            event_id=envelope.event_id,
            event_type=envelope.event_type,
            source=envelope.source,
            subject_id=envelope.subject_id,
            correlation_id=envelope.correlation_id,
            payload=envelope.payload,
            provenance=envelope.provenance.model_dump(),
            occurred_at=envelope.occurred_at,
            recorded_at=envelope.recorded_at,
        )
        try:
            with db.begin_nested():
                db.add(row)
                db.flush()
        except IntegrityError:
            existing = db.query(DomainEvent).filter(DomainEvent.event_id == envelope.event_id).first()
            if existing is not None:
                return existing, False
            raise

        for fn in self._subscribers.get(envelope.event_type, []):
            fn(db, envelope)
        for fn in self._subscribers.get("*", []):
            fn(db, envelope)

        sse_broker.publish(
            envelope.event_type,
            {
                "event_id": envelope.event_id,
                "subject_id": envelope.subject_id,
                "source": envelope.source,
                "payload": envelope.payload,
            },
        )
        return row, True

    def list_events(self, db: Session, limit: int = 50, event_type: str | None = None) -> list[DomainEvent]:
        q = db.query(DomainEvent)
        if event_type:
            q = q.filter(DomainEvent.event_type == event_type)
        return q.order_by(DomainEvent.recorded_at.desc()).limit(limit).all()


dispatcher = EventDispatcher()
