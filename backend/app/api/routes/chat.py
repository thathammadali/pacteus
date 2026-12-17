"""Chat & Command Proposal routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agent.runtime import orchestrator
from app.api.schemas import ChatMessageIn, ChatTurnOut, ConversationCreateIn, ConversationOut, MessageOut, ProposalOut
from app.chat import service as chat_svc
from app.infrastructure.db import get_db
from app.infrastructure.models import Conversation
from app.onboarding import service as onboarding_svc

router = APIRouter(prefix="/api/v1/chat", tags=["chat"])


def _to_conversation_out(
    db: Session,
    conv: Conversation,
    *,
    today_str: str | None = None,
) -> ConversationOut:
    out = ConversationOut.model_validate(conv)
    out.is_locked = chat_svc.is_daily_conversation_locked(db, conv, today_str=today_str)
    return out


@router.get("/daily", response_model=ConversationOut)
def get_daily_chat(deliver_greeting: bool = True, db: Session = Depends(get_db)) -> ConversationOut:
    conv, _created = chat_svc.ensure_daily_conversation(db)
    if deliver_greeting:
        chat_svc.ensure_daily_greeting_if_due(db)
    db.commit()
    db.refresh(conv)
    return _to_conversation_out(db, conv)


@router.get("/daily/history", response_model=list[ConversationOut])
def list_previous_daily_chats(db: Session = Depends(get_db)) -> list[ConversationOut]:
    chat_svc.ensure_daily_conversation(db)
    rows = chat_svc.list_previous_daily_conversations(db)
    today_str = chat_svc.get_local_date_str(db)
    db.commit()
    return [_to_conversation_out(db, row, today_str=today_str) for row in rows]


@router.get("/conversations", response_model=list[ConversationOut])
def list_conversations(db: Session = Depends(get_db)) -> list[ConversationOut]:
    chat_svc.ensure_daily_conversation(db)
    chat_svc.ensure_daily_greeting_if_due(db)
    onboarding_svc.ensure_onboarding_conversation(db)
    today_str = chat_svc.get_local_date_str(db)
    db.commit()
    return [_to_conversation_out(db, row, today_str=today_str) for row in orchestrator.list_conversations(db)]


@router.post("/conversations", response_model=ConversationOut)
def create_conversation(
    body: ConversationCreateIn | None = Body(default=None),
    db: Session = Depends(get_db),
) -> ConversationOut:
    req_kind = body.kind if body is not None else "custom"
    req_title = body.title if body is not None else None
    try:
        normalized = chat_svc.normalize_create_kind(req_kind)
    except chat_svc.DailyChatSingletonError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    conv = orchestrator.get_or_create_conversation(db, None, kind=normalized, title=req_title)
    db.commit()
    db.refresh(conv)
    return _to_conversation_out(db, conv)


@router.get("/conversations/{conversation_id}/messages", response_model=list[MessageOut])
def get_messages(conversation_id: str, db: Session = Depends(get_db)) -> list[MessageOut]:
    conv = db.query(Conversation).filter(Conversation.id == conversation_id).first()
    if conv is not None and conv.kind == chat_svc.DAILY_KIND:
        today_str = chat_svc.get_local_date_str(db)
        if conv.daily_date == today_str and chat_svc.ensure_daily_greeting_if_due(db) is not None:
            db.commit()
    return orchestrator.get_messages(db, conversation_id)


@router.get("/conversations/{conversation_id}/delete-impact")
def get_conversation_delete_impact(conversation_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    impact = orchestrator.get_conversation_delete_impact(db, conversation_id)
    if impact is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return impact


@router.delete("/conversations/{conversation_id}")
def delete_conversation(conversation_id: str, db: Session = Depends(get_db)) -> dict[str, Any]:
    try:
        result = orchestrator.delete_conversation(db, conversation_id)
    except PermissionError as exc:
        raise HTTPException(status_code=403, detail=str(exc))
    if result is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    db.commit()
    return result


@router.post("/messages", response_model=ChatTurnOut)
async def send_message(body: ChatMessageIn, db: Session = Depends(get_db)) -> ChatTurnOut:
    try:
        result = await orchestrator.handle_chat_message(
            db,
            content=body.content,
            conversation_id=body.conversation_id,
            kind=body.kind,
            title=body.title,
        )
    except chat_svc.DailyChatLockedError as exc:
        raise HTTPException(status_code=423, detail=str(exc))
    except chat_svc.DailyChatSingletonError as exc:
        raise HTTPException(status_code=409, detail=str(exc))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))
    db.commit()
    return ChatTurnOut(**result)


@router.get("/proposals", response_model=list[ProposalOut])
def list_proposals(
    conversation_id: str | None = None,
    status: str | None = None,
    db: Session = Depends(get_db),
) -> list[ProposalOut]:
    return orchestrator.list_proposals(db, conversation_id=conversation_id, status=status)


@router.post("/proposals/{proposal_id}/approve", response_model=ProposalOut)
def approve_proposal(proposal_id: str, db: Session = Depends(get_db)) -> ProposalOut:
    try:
        prop = orchestrator.approve_proposal(db, proposal_id)
        db.commit()
        db.refresh(prop)
        return prop
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


@router.post("/proposals/{proposal_id}/reject", response_model=ProposalOut)
def reject_proposal(proposal_id: str, db: Session = Depends(get_db)) -> ProposalOut:
    try:
        prop = orchestrator.reject_proposal(db, proposal_id)
        db.commit()
        db.refresh(prop)
        return prop
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
