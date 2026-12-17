"""Normalized activity source adapter contracts (TRD §12.1)."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime
from typing import Any


@dataclass(frozen=True)
class NormalizedActivityEvent:
    event_id: str
    event_type: str  # activity.application_opened | activity.window_changed | activity.content_detected | activity.afk_changed
    source: str  # activitywatch | screenpipe | manual
    application: str
    window_title: str | None = None
    content_label: str | None = None
    content_snippet: str | None = None
    is_afk: bool = False
    duration_seconds: int = 0
    occurred_at: datetime | None = None
    source_record_id: str | None = None
    metadata: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class CollectorHealth:
    source: str
    enabled: bool
    connected: bool
    status: str  # ok | offline | disabled | paused | permission_denied | error
    endpoint: str
    buckets_or_streams: list[str] = field(default_factory=list)
    events_ingested: int = 0
    last_poll_at: datetime | None = None
    error: str | None = None
