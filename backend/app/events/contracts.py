"""Typed domain event contracts matching TRD §5.1."""
from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from app.infrastructure.db import new_id, utc_now


class ProvenanceMeta(BaseModel):
    kind: str = "user_report"  # user_report | observed | imported_record | assistant_inference
    source_record_id: str | None = None


class DomainEventEnvelope(BaseModel):
    event_id: str = Field(default_factory=new_id)
    event_type: str
    occurred_at: datetime = Field(default_factory=utc_now)
    recorded_at: datetime = Field(default_factory=utc_now)
    source: str = "application"
    subject_id: str | None = None
    correlation_id: str | None = Field(default_factory=new_id)
    payload: dict[str, Any] = Field(default_factory=dict)
    provenance: ProvenanceMeta = Field(default_factory=ProvenanceMeta)
