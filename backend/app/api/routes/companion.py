"""Companion projection, intervention lifecycle, deferred obligations, and task engagement routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from app.chat import service as chat_svc
from app.companion import deferred as deferred_mgr
from app.companion import engagement as engagement_mgr
from app.companion import state_manager as comp_mgr
from app.infrastructure.db import get_db

router = APIRouter(prefix="/api/v1/companion", tags=["companion"])


class AcceptTaskIn(BaseModel):
    task_id: str
    conversation_id: str | None = None
    mode: str | None = None


class ProgressUpdateIn(BaseModel):
    engagement_id: str
    progress_pct: int | None = Field(default=None, ge=0, le=100)
    note: str = ""


class EngagementIdIn(BaseModel):
    engagement_id: str


@router.get("/state")
def get_companion_state(db: Session = Depends(get_db)) -> dict[str, Any]:
    """Return canonical CompanionState synced with today's Daily Chat."""
    state = comp_mgr.get_or_restore_companion_state(db)
    chat_svc.ensure_daily_greeting_if_due(db)
    state = comp_mgr.get_or_restore_companion_state(db)
    payload = comp_mgr.serialize_companion_state(db, state)
    db.commit()
    return payload


@router.get("/deferred")
def list_deferred_questions(db: Session = Depends(get_db)) -> list[dict[str, Any]]:
    conv = chat_svc.get_daily_conversation(db)
    rows = deferred_mgr.list_awaiting_deferred(db, conv.id)
    db.commit()
    return [
        {
            "id": r.id,
            "conversation_id": r.conversation_id,
            "message_id": r.message_id,
            "question_text": r.question_text,
            "context_summary": r.context_summary,
            "status": r.status,
            "priority": r.priority,
            "deferred_reason": r.deferred_reason,
            "created_at": r.created_at.isoformat(),
        }
        for r in rows
    ]


@router.get("/engagement")
def get_active_task_engagement(db: Session = Depends(get_db)) -> dict[str, Any]:
    eng = engagement_mgr.get_active_engagement(db)
    return {"active_engagement": engagement_mgr.serialize_engagement(db, eng)}


@router.post("/engagement/recommend")
def recommend_task_engagement(db: Session = Depends(get_db)) -> dict[str, Any]:
    conv = chat_svc.get_daily_conversation(db)
    rec = engagement_mgr.select_recommended_task(db)
    if rec is None:
        return {"recommended": None}
    eng = engagement_mgr.propose_task_for_acceptance(db, task_id=rec.id, conversation_id=conv.id)
    db.commit()
    return {"recommended": engagement_mgr.serialize_engagement(db, eng)}


@router.post("/engagement/accept")
def accept_task_engagement_route(body: AcceptTaskIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        conv_id = body.conversation_id or chat_svc.get_daily_conversation(db).id
        eng = engagement_mgr.accept_task_engagement(db, task_id=body.task_id, conversation_id=conv_id, mode=body.mode)
        db.commit()
        return {"active_engagement": engagement_mgr.serialize_engagement(db, eng)}
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/engagement/progress")
def report_task_progress_route(body: ProgressUpdateIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        eng = engagement_mgr.record_task_progress(db, body.engagement_id, progress_pct=body.progress_pct, note=body.note)
        db.commit()
        return {"active_engagement": engagement_mgr.serialize_engagement(db, eng)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/engagement/complete")
def complete_task_engagement_route(body: EngagementIdIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        eng = engagement_mgr.complete_active_task(db, body.engagement_id)
        db.commit()
        return {"active_engagement": engagement_mgr.serialize_engagement(db, eng)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/engagement/pause")
def pause_task_engagement_route(body: EngagementIdIn, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        eng = engagement_mgr.pause_active_task(db, body.engagement_id)
        db.commit()
        return {"active_engagement": engagement_mgr.serialize_engagement(db, eng)}
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))

