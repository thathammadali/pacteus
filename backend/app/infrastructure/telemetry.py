"""Privacy-preserving structured runtime telemetry & user app settings service (TRD §17)."""
from __future__ import annotations

from collections import Counter
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings as app_cfg
from app.infrastructure.models import AppSettings, RuntimeTelemetry
from app.permissions.service import record_audit


def get_or_create_settings(db: Session) -> AppSettings:
    row = db.query(AppSettings).first()
    if row is None:
        row = AppSettings(
            activitywatch_url=app_cfg.activitywatch_url,
            screenpipe_url=app_cfg.screenpipe_url,
        )
        db.add(row)
        db.flush()
    return row


def update_app_settings(db: Session, updates: dict[str, Any], actor: str = "user") -> AppSettings:
    row = get_or_create_settings(db)
    allowed = {
        "monitoring_paused",
        "emergency_override",
        "quiet_hours_start",
        "quiet_hours_end",
        "activitywatch_enabled",
        "activitywatch_url",
        "screenpipe_enabled",
        "screenpipe_url",
        "denied_apps",
        "retention_days",
        "daily_greeting_last_date",
        "floating_max_width",
        "floating_max_height",
        "intervention_mode",
    }
    changed: dict[str, Any] = {}
    for k, v in updates.items():
        if k in allowed:
            if k == "intervention_mode" and v is not None:
                norm = str(v).strip().lower()
                if norm not in {"rapid", "balanced", "smooth"}:
                    raise ValueError(f"Unsupported intervention_mode '{v}'. Must be rapid, balanced, or smooth.")
                v = norm
            setattr(row, k, v)
            changed[k] = v
    db.flush()
    record_audit(
        db,
        "settings.updated",
        actor=actor,
        target="app_settings",
        allowed=True,
        details=changed,
    )
    return row


def record_telemetry(
    db: Session,
    *,
    metric_type: str,
    component: str,
    ok: bool = True,
    latency_ms: float | None = None,
    tokens_in: int | None = None,
    tokens_out: int | None = None,
    detail_code: str | None = None,
) -> RuntimeTelemetry:
    """Record minimized operational telemetry; NEVER log raw user conversation text."""
    row = RuntimeTelemetry(
        metric_type=metric_type,
        component=component,
        ok=ok,
        latency_ms=latency_ms,
        tokens_in=tokens_in,
        tokens_out=tokens_out,
        detail_code=(detail_code or "")[:120] or None,
    )
    db.add(row)
    db.flush()
    return row


def summarize_telemetry(db: Session, limit: int = 200) -> dict[str, Any]:
    rows = db.query(RuntimeTelemetry).order_by(RuntimeTelemetry.created_at.desc()).limit(limit).all()
    counts = Counter((r.metric_type, r.ok) for r in rows)
    llm_latencies = [r.latency_ms for r in rows if r.metric_type == "llm_call" and r.latency_ms is not None]
    total_tokens_in = sum(r.tokens_in or 0 for r in rows if r.metric_type == "llm_call")
    total_tokens_out = sum(r.tokens_out or 0 for r in rows if r.metric_type == "llm_call")
    return {
        "sample_size": len(rows),
        "llm_calls": counts[("llm_call", True)] + counts[("llm_call", False)],
        "llm_errors": counts[("llm_call", False)],
        "llm_avg_latency_ms": round(sum(llm_latencies) / len(llm_latencies), 2) if llm_latencies else None,
        "llm_tokens_in": total_tokens_in,
        "llm_tokens_out": total_tokens_out,
        "schema_validation_failures": counts[("schema_failure", False)],
        "event_processing_failures": counts[("event_error", False)],
        "workflow_retries": counts[("workflow_retry", True)] + counts[("workflow_retry", False)],
        "permission_denials": counts[("permission_denial", False)],
        "intervention_suppressions": counts[("intervention_suppressed", True)],
    }
