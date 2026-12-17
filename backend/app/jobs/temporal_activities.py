"""Idempotent Temporal Activities invoking canonical Pacteus domain services (TRD §3.4, §7.3)."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from temporalio import activity

from app.chat import service as chat_svc
from app.config import settings as app_cfg
from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.finance import service as finance_svc
from app.identity import service as identity_svc
from app.infrastructure.db import SessionLocal
from app.infrastructure.models import Task
from app.integrations.os.app_controller import request_graceful_close
from app.interventions import service as intervention_svc
from app.jobs import workflow_runtime as wf_rt


def _claim_idempotency(db: Any, idempotency_key: str, event_type: str, payload: dict[str, Any]) -> bool:
    """Return True if this idempotency_key has not been executed before; False on replay/retry."""
    _row, created = dispatcher.emit(
        db,
        DomainEventEnvelope(
            event_id=f"temporal:{idempotency_key}",
            event_type=event_type,
            source="temporal_activity",
            payload=payload,
        ),
    )
    return created


@dataclass
class EnforcementWarningInput:
    idempotency_key: str
    target: str
    grace_seconds: int


@dataclass
class AuthorizedCloseInput:
    idempotency_key: str
    target: str
    dry_run: bool = True


@dataclass
class FocusFollowupInput:
    idempotency_key: str
    session_id: str
    label: str


@dataclass
class DeliverInterventionInput:
    idempotency_key: str
    category: str
    level: int
    urgency: str
    message: str


@activity.defn
def run_daily_greeting_activity(idempotency_key: str) -> dict[str, Any]:
    with SessionLocal() as db:
        if not _claim_idempotency(db, idempotency_key, "temporal.daily_greeting", {}):
            return {"deduplicated": True}
        daily_conv = chat_svc.get_daily_conversation(db)
        tz_name = identity_svc.get_or_create_profile(db).timezone or app_cfg.default_timezone
        greeting = wf_rt.generate_daily_greeting(db)
        if not chat_svc.has_daily_greeting_for_date(db, daily_conv.id, greeting["local_date"], tz_name):
            intervention_svc.create_intervention(
                db,
                category="daily_greeting",
                level=1,
                urgency="low",
                message=greeting["greeting"],
                explanation="Temporal daily greeting workflow",
                cooldown_key=f"daily_greeting:{greeting['local_date']}",
                source_context={
                    "reason": "daily_greeting",
                    "local_date": greeting["local_date"],
                    "highlights": greeting.get("cross_chat_highlights", []),
                },
                max_chars=500,
            )
        db.commit()
        return {"deduplicated": False, "greeting": greeting["greeting"], "local_date": greeting["local_date"]}


@activity.defn
def run_deadline_monitor_activity(idempotency_key: str) -> dict[str, Any]:
    with SessionLocal() as db:
        if not _claim_idempotency(db, idempotency_key, "temporal.deadline_monitor", {}):
            return {"deduplicated": True, "reminded": []}
        wf = wf_rt.start_workflow(db, workflow_type="deadline_monitor", workflow_id=f"tmon:{idempotency_key}")
        db.commit()
        return {"deduplicated": False, "reminded": wf.state_data.get("reminded_task_ids", [])}


@activity.defn
def run_weekly_review_activity(idempotency_key: str) -> dict[str, Any]:
    with SessionLocal() as db:
        if not _claim_idempotency(db, idempotency_key, "temporal.weekly_review", {}):
            return {"deduplicated": True}
        fin = finance_svc.get_weekly_review(db, days=7)
        completed = db.query(Task).filter(Task.status == "completed").count()
        db.commit()
        return {
            "deduplicated": False,
            "finance_totals": fin["totals_by_currency"],
            "completed_tasks": completed,
        }


@activity.defn
def send_enforcement_warning_activity(inp: EnforcementWarningInput) -> dict[str, Any]:
    with SessionLocal() as db:
        if not _claim_idempotency(db, inp.idempotency_key, "temporal.enforcement_warning", {"target": inp.target}):
            return {"deduplicated": True, "warned": True}
        iv = intervention_svc.create_intervention(
            db,
            category="enforcement_warning",
            level=3,
            urgency="high",
            message=f"Warning: '{inp.target}' violates your Constitution. Closing gracefully in {inp.grace_seconds}s unless cancelled.",
            explanation="Temporal enforcement grace period started",
            cooldown_key=f"enforce_warn:{inp.target.lower()}",
            urgent_bypass=True,
            source_context={
                "reason": "enforcement_warning",
                "application": inp.target,
                "grace_seconds": inp.grace_seconds,
            },
        )
        db.commit()
        return {"deduplicated": False, "warned": True, "intervention_id": iv.id}


@activity.defn
def execute_authorized_close_activity(inp: AuthorizedCloseInput) -> dict[str, Any]:
    """Re-checks current permissions and emergency override immediately before execution (TRD §3.4)."""
    with SessionLocal() as db:
        if not _claim_idempotency(db, inp.idempotency_key, "temporal.enforcement_execute", {"target": inp.target}):
            return {"deduplicated": True, "executed": False, "decision": "deduplicated"}
        res = request_graceful_close(
            db,
            target=inp.target,
            actor="temporal_enforcement_workflow",
            warned=True,
            dry_run=inp.dry_run,
        )
        db.commit()
        return {
            "deduplicated": False,
            "executed": res.executed,
            "decision": res.decision,
            "reason": res.reason,
        }


@activity.defn
def record_focus_followup_activity(inp: FocusFollowupInput) -> dict[str, Any]:
    with SessionLocal() as db:
        if not _claim_idempotency(db, inp.idempotency_key, "temporal.focus_followup", {"session_id": inp.session_id}):
            return {"deduplicated": True}
        iv = intervention_svc.create_intervention(
            db,
            category="focus_followup",
            level=1,
            urgency="low",
            message=f"Focus block '{inp.label}' completed. Want to take a short recovery break or log progress?",
            explanation="Temporal focus-session follow-up timer fired",
            cooldown_key=f"focus_followup:{inp.session_id}",
            source_context={
                "reason": "focus_followup",
                "source_record_type": "focus_session",
                "source_record_id": inp.session_id,
                "label": inp.label,
            },
        )
        db.commit()
        return {"deduplicated": False, "intervention_id": iv.id}


@activity.defn
def deliver_intervention_activity(inp: DeliverInterventionInput) -> dict[str, Any]:
    with SessionLocal() as db:
        if not _claim_idempotency(db, inp.idempotency_key, "temporal.deliver_intervention", {"category": inp.category}):
            return {"deduplicated": True}
        iv = intervention_svc.create_intervention(
            db,
            category=inp.category,
            level=inp.level,
            urgency=inp.urgency,
            message=inp.message,
            explanation="Temporal durable intervention workflow",
            cooldown_key=f"temporal_iv:{inp.idempotency_key}",
            source_context={"reason": f"temporal_{inp.category}"},
        )
        db.commit()
        return {"deduplicated": False, "intervention_id": iv.id}


ALL_TEMPORAL_ACTIVITIES = [
    run_daily_greeting_activity,
    run_deadline_monitor_activity,
    run_weekly_review_activity,
    send_enforcement_warning_activity,
    execute_authorized_close_activity,
    record_focus_followup_activity,
    deliver_intervention_activity,
]
