"""Interventions, Permissions, Audits, Activity Ingestion, Export/Restore, and SSE stream."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import PlainTextResponse, StreamingResponse
from sqlalchemy.orm import Session

from app.api.schemas import (
    ActivityEventIn,
    InterventionFeedbackIn,
    InterventionOut,
    PermissionGrantIn,
    PermissionGrantOut,
)
from app.export import service as export_svc
from app.infrastructure.db import get_db, new_id
from app.infrastructure.sse import sse_broker
from app.infrastructure.telemetry import update_app_settings
from app.integrations.base import NormalizedActivityEvent
from app.interventions import service as intervention_svc
from app.interventions.pipeline import process_activity_event
from app.permissions import service as permissions_svc

router = APIRouter(prefix="/api/v1", tags=["runtime_export"])


# --- Interventions ---
@router.get("/interventions", response_model=list[InterventionOut])
def list_interventions(limit: int = 50, db: Session = Depends(get_db)) -> list[InterventionOut]:
    return intervention_svc.list_interventions(db, limit=limit)


@router.get("/interventions/queue")
def get_intervention_queue(db: Session = Depends(get_db)) -> dict[str, Any]:
    q = intervention_svc.list_intervention_queue(db)
    return {
        "active": InterventionOut.model_validate(q["active"]).model_dump() if q["active"] else None,
        "pending": [InterventionOut.model_validate(p).model_dump() for p in q["pending"]],
    }


@router.post("/interventions/{intervention_id}/resolve", response_model=InterventionOut)
def resolve_intervention_route(
    intervention_id: str,
    reason: str = "user_response",
    note: str | None = None,
    db: Session = Depends(get_db),
) -> InterventionOut:
    try:
        iv = intervention_svc.resolve_intervention(db, intervention_id, reason=reason, actor="user", note=note)
        db.commit()
        db.refresh(iv)
        return iv
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/interventions/{intervention_id}/dismiss", response_model=InterventionOut)
def dismiss_intervention_route(
    intervention_id: str,
    note: str | None = None,
    db: Session = Depends(get_db),
) -> InterventionOut:
    try:
        iv = intervention_svc.dismiss_intervention(db, intervention_id, actor="user", note=note)
        db.commit()
        db.refresh(iv)
        return iv
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/interventions/{intervention_id}/feedback")
def submit_feedback(
    intervention_id: str,
    body: InterventionFeedbackIn,
    db: Session = Depends(get_db),
) -> dict:
    try:
        fb = intervention_svc.record_feedback(
            db,
            intervention_id=intervention_id,
            response=body.response,
            note=body.note,
        )
        db.commit()
        return {"id": fb.id, "intervention_id": fb.intervention_id, "response": fb.response}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


# --- Permissions & Audits ---
@router.get("/permissions", response_model=list[PermissionGrantOut])
def list_permissions(db: Session = Depends(get_db)) -> list[PermissionGrantOut]:
    return permissions_svc.list_grants(db)


@router.post("/permissions", response_model=PermissionGrantOut)
def upsert_permission(body: PermissionGrantIn, db: Session = Depends(get_db)) -> PermissionGrantOut:
    grant = permissions_svc.set_grant(
        db,
        action_type=body.action_type,
        granted=body.granted,
        auto_execute=body.auto_execute,
        allowlist=body.allowlist,
        target_scope=body.target_scope,
    )
    if body.action_type == "observe_screen_context":
        update_app_settings(db, {"screenpipe_enabled": bool(body.granted)}, actor="user")
    db.commit()
    db.refresh(grant)
    return grant


@router.get("/permissions/audits")
def get_audits(limit: int = 100, db: Session = Depends(get_db)) -> list[dict]:
    return [
        {
            "id": a.id,
            "action": a.action,
            "actor": a.actor,
            "target": a.target,
            "allowed": a.allowed,
            "details": a.details,
            "created_at": a.created_at,
        }
        for a in permissions_svc.list_audits(db, limit=limit)
    ]


# --- Activity Event Ingestion (Full Continuous Alignment & Intervention Pipeline) ---
@router.post("/events/ingest")
async def ingest_activity_event(body: ActivityEventIn, db: Session = Depends(get_db)) -> dict:
    ev_id = body.event_id or new_id()
    normalized = NormalizedActivityEvent(
        event_id=ev_id,
        event_type="activity.application_opened",
        source=body.source,
        application=body.application,
        window_title=body.window_title,
        content_label=body.content_label,
        duration_seconds=body.duration_seconds,
    )
    res = await process_activity_event(
        db,
        normalized,
        exception_active=body.exception_active,
        allow_llm=False,
    )
    db.commit()
    return res


@router.get("/events/stream")
async def stream_events() -> StreamingResponse:
    return StreamingResponse(sse_broker.stream(), media_type="text/event-stream")


# --- Export & Restore ---
@router.get("/export/json")
def export_json(db: Session = Depends(get_db)) -> dict[str, Any]:
    data = export_svc.export_all_json(db)
    db.commit()
    return data


@router.get("/export/markdown", response_class=PlainTextResponse)
def export_markdown(db: Session = Depends(get_db)) -> str:
    return export_svc.export_markdown_summary(db)


@router.post("/export/restore")
def restore_json(payload: dict[str, Any], clear_existing: bool = True, db: Session = Depends(get_db)) -> dict:
    try:
        counts = export_svc.restore_from_json(db, payload, clear_existing=clear_existing)
        db.commit()
        return {"restored": True, "counts": counts}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
