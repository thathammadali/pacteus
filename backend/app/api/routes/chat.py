"""Chat & Command Proposal routes."""
from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Body, Depends, HTTPException
from sqlalchemy.orm import Session

from app.agent.runtime import orchestrator
from app.api.schemas import ChatMessageIn, ChatTurnOut, ConversationCreateIn, ConversationOut, MessageOut, ProposalOut
from app.chat import service as chat_svc
from app.infrastructure.db import get_db
from app.infrastructure.db import utc_now
from app.infrastructure.models import CommandProposal, Conversation, Message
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
            channel=body.channel,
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
async def approve_proposal(proposal_id: str, db: Session = Depends(get_db)) -> ProposalOut:
    prop0 = db.get(CommandProposal, proposal_id)
    if prop0 is not None and prop0.command_type == "mcp.call" and prop0.status == "pending_approval":
        return await _approve_mcp_call(db, prop0)
    try:
        prop = orchestrator.approve_proposal(db, proposal_id)
        db.commit()
        db.refresh(prop)
        return prop
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))


async def _approve_mcp_call(db: Session, prop: CommandProposal) -> CommandProposal:
    """The user said yes to a tool the assistant wanted to use: run it now and put the result in the chat."""
    from app.agent.core import mcp_tools
    from app.infrastructure.sse import sse_broker

    a = prop.arguments_json or {}
    res = await mcp_tools.call(db, str(a.get("server")), str(a.get("tool")), a.get("args") or {}, confirmed=True)
    prop.status = "approved" if res["status"] == "ok" else "rejected"
    prop.resolved_at = utc_now()
    text = res["text"] if len(res["text"]) < 1500 else res["text"][:1500] + " …"
    msg = Message(conversation_id=prop.conversation_id, role="assistant", message_type="assistant",
                  content=(f"Ran {a.get('tool')} ({a.get('server')}):\n\n{text}" if res["status"] == "ok" else f"{a.get('tool')} did not run: {text}"),
                  metadata_json={"agent": {"engine": "agent", "tools_used": [f"{a.get('server')}/{a.get('tool')}"]}})
    db.add(msg)
    db.commit()
    db.refresh(prop)
    sse_broker.publish("chat.turn_completed", {"conversation_id": prop.conversation_id, "message_id": msg.id})
    return prop


@router.post("/proposals/{proposal_id}/undo", response_model=ProposalOut)
def undo_proposal(proposal_id: str, db: Session = Depends(get_db)) -> ProposalOut:
    """Reverse something the assistant saved (or an approved card): what it created goes, what it changed is put back."""
    from app.agent.core.undo import undo
    from app.infrastructure.sse import sse_broker
    from app.permissions.service import record_audit

    prop = db.get(CommandProposal, proposal_id)
    if prop is None:
        raise HTTPException(status_code=404, detail="Not found")
    if prop.status == "undone":
        return prop
    entry = next((e for e in reversed(prop.revision_history or []) if isinstance(e, dict) and "undo" in e), None)
    if prop.status not in ("auto_executed", "approved") or entry is None:
        raise HTTPException(status_code=409, detail="This one cannot be undone")
    counts = undo(db, entry["undo"])
    prop.status = "undone"
    prop.resolved_at = utc_now()
    record_audit(db, "proposal.undone", actor="user", target=prop.id, allowed=True, details={"command_type": prop.command_type, **counts})
    db.commit()
    db.refresh(prop)
    sse_broker.publish("proposal.updated", {"id": prop.id, "status": "undone", "conversation_id": prop.conversation_id})
    return prop


@router.post("/proposals/{proposal_id}/reject", response_model=ProposalOut)
def reject_proposal(proposal_id: str, db: Session = Depends(get_db)) -> ProposalOut:
    try:
        prop = orchestrator.reject_proposal(db, proposal_id)
        db.commit()
        db.refresh(prop)
        return prop
    except ValueError as exc:
        raise HTTPException(status_code=404, detail=str(exc))
