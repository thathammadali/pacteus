"""Chat and voice turns run by the agent (app.agent.core.loop) instead of the fixed extraction pipeline.

Same inputs, outputs and events as the old `handle_chat_message`, so every client keeps working: the user message and the
reply are stored, progress steps stream over `chat.progress`, records the assistant created come back as proposals
(status `auto_executed`, with Undo) or approval cards, and the companion bubble is updated.
"""
from __future__ import annotations

import time
from typing import Any

from sqlalchemy.orm import Session

from app.agent.core import context as agent_context
from app.agent.core import loop as agent_loop
from app.agent.core import memory_pass
from app.agent.core import settings as agent_settings
from app.agent.core.tools import AgentCtx
from app.agent.providers.base import ModelProvider, ProviderUnavailableError
from app.agent.providers.factory import get_default_provider
from app.chat import service as chat_svc
from app.config import settings
from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import dispatcher
from app.identity import service as identity_svc
from app.infrastructure.db import utc_now
from app.infrastructure.models import Intervention, Message
from app.infrastructure.sse import sse_broker


async def handle_turn(
    db: Session,
    *,
    content: str,
    conversation_id: str | None = None,
    kind: str | None = None,
    title: str | None = None,
    provider: ModelProvider | None = None,
    channel: str = "text",
) -> dict[str, Any]:
    from app.agent.runtime.orchestrator import (
        _WORKSPACE_GUIDANCE,
        _detect_and_apply_agent_preferences,
        _format_work_summary,
        get_or_create_conversation,
    )

    conv = get_or_create_conversation(db, conversation_id, kind=kind, title=title)
    if chat_svc.is_daily_conversation_locked(db, conv, now_utc=utc_now()):
        today_str = chat_svc.get_local_date_str(db, now_utc=utc_now())
        raise chat_svc.DailyChatLockedError(
            f"Daily Chat for {conv.daily_date or 'a previous day'} is closed because that day has ended. Continue in today's Daily Chat ({today_str})."
        )
    is_protected = bool(conv.is_protected or conv.kind in chat_svc.PROTECTED_KINDS)
    if conv.title in {"Pacteus Chat", chat_svc.kind_label(conv.kind)} and not is_protected and content.strip():
        conv.title = content.strip()[:48]
    user_msg = Message(conversation_id=conv.id, role="user", message_type="user", content=content,
                       metadata_json={"conversation_kind": conv.kind, "channel": channel})
    db.add(user_msg)
    conv.updated_at = utc_now()
    db.flush()
    if conv.kind == chat_svc.DAILY_KIND:
        for giv in db.query(Intervention).filter(Intervention.category == "daily_greeting",
                                                 Intervention.lifecycle_state.in_(["active", "updated", "pending"])).all():
            giv.lifecycle_state, giv.resolution_reason, giv.resolved_at = "resolved", "user_response", utc_now()
        db.flush()
    dispatcher.emit(db, DomainEventEnvelope(event_type="conversation.message_received", source="user", subject_id=user_msg.id,
                                            payload={"conversation_id": conv.id, "conversation_kind": conv.kind}))

    profile = identity_svc.get_or_create_profile(db)
    tz_name = profile.timezone or settings.default_timezone
    cfg = agent_settings.load(db)
    llm = provider or get_default_provider()
    pref_notes = _detect_and_apply_agent_preferences(db, content)
    prefs = identity_svc.get_agent_preferences(profile)

    # --- progress, in the shape the chat already renders -----------------------------------------------------------
    t0 = time.perf_counter()
    steps: list[dict[str, Any]] = []
    starts: dict[str, float] = {}

    def publish(status: str, label: str | None) -> None:
        sse_broker.publish("chat.progress", {"conversation_id": conv.id, "status": status, "current_label": label, "is_thinking": False,
                                             "elapsed_seconds": round(time.perf_counter() - t0, 1), "steps": list(steps)})

    def on_step(event: str, label: str, detail: str | None) -> None:
        if event == "start":
            sid = f"s{len(steps)}"
            starts[label] = time.perf_counter()
            steps.append({"id": sid, "label": label, "status": "running", "thinking": False, "duration_seconds": None, "detail": None})
            publish("running", label)
            return
        for st in reversed(steps):
            if st["label"] == label and st["status"] == "running":
                st["status"] = "done"
                st["duration_seconds"] = round(time.perf_counter() - starts.pop(label, time.perf_counter()), 2)
                if detail:
                    if st["label"].startswith(("Saving", "Using", "Checking")):
                        st["label"], st["detail"] = detail, None  # the result says it better ("Task added: …")
                    else:
                        st["detail"] = detail
                break
        publish("running", None)

    ctx = AgentCtx(db=db, tz_name=tz_name, surface="chat", conversation_id=conv.id, message_id=user_msg.id, autonomy=cfg["autonomy"])
    history = agent_context.conversation_lines(db, conv.id, user_msg.id, ctx.tz)
    know = agent_context.build(ctx, content, about=cfg.get("about"))
    llm_offline, offline_reason = False, ""
    result = agent_loop.LoopResult()
    reply, reasoning = "", None
    try:
        result = await agent_loop.run(ctx, llm, message=content, context_text=know, history=history, max_steps=cfg["max_steps"], on_step=on_step)
        on_step("start", "Writing the reply", None)
        workspace = _WORKSPACE_GUIDANCE.get(conv.kind, "") if isinstance(_WORKSPACE_GUIDANCE, dict) else ""
        rules = prefs.get("custom_rules") or []
        extra = "\n".join(x for x in (workspace, ("The user's standing instructions: " + "; ".join(rules)) if rules else "") if x)
        reply, reasoning = await agent_loop.write_reply(llm, system_extra=extra, context_text=know, history=history, message=content,
                                                        result=result, changed=ctx.changed + pref_notes, length=prefs.get("response_length", "balanced"),
                                                        voice=channel == "voice")
        on_step("done", "Writing the reply", None)
    except ProviderUnavailableError as exc:
        llm_offline, offline_reason = True, str(exc)[:300]
    for st in steps:
        if st["status"] == "running":
            st["status"] = "done"
    if llm_offline:
        reply = ("The AI model is not reachable right now, so I saved your message but could not act on it. "
                 + (offline_reason + " " if offline_reason.startswith("The AI model server said") else "") + "Check Settings > AI model.")
    elif not reply:
        reply = "I could not work that out. Could you say it another way?"

    total = max(0.1, round(time.perf_counter() - t0, 1))
    trace = {"summary": _format_work_summary(total, bool(reasoning)), "used_reasoning": bool(reasoning), "elapsed_seconds": total,
             "steps": steps, "reasoning_text": (reasoning or "")[:6000] or None}
    agent_meta = {
        "engine": "agent",
        "thoughts": result.thoughts,
        "actions": [{"tool": s["tool"], "label": s["label"], "ok": s["ok"], "proposal_id": s.get("proposal_id"), "undoable": s.get("undoable", False), "kind": s.get("kind")}
                    for s in result.steps if s.get("label")],
        "tools_used": sorted({s["args"].get("server", "") + "/" + str(s["args"].get("tool", "")) for s in result.steps if s["tool"] == "use_tool"}),
        "sources": _sources(result.steps),
    }
    assistant_msg = Message(conversation_id=conv.id, role="assistant", message_type="assistant", content=reply,
                            metadata_json={"conversation_kind": conv.kind, "turn_mode": "OFFLINE" if llm_offline else "AGENT", "llm_offline": llm_offline,
                                           "work_trace": trace, "agent": agent_meta, "channel": channel})
    db.add(assistant_msg)
    conv.updated_at = utc_now()
    db.flush()
    _sync_companion(db, conv, assistant_msg, reply)
    publish("done", None)
    sse_broker.publish("chat.turn_completed", {"conversation_id": conv.id, "conversation_kind": conv.kind, "message_id": assistant_msg.id})
    if not llm_offline:
        memory_pass.schedule(conversation_id=conv.id, message_id=user_msg.id, assistant_message_id=assistant_msg.id, user_text=content,
                             reply=reply, saved=list(ctx.changed), tz_name=tz_name, provider=llm)
    return {"conversation_id": conv.id, "user_message": user_msg, "assistant_message": assistant_msg, "proposals": ctx.proposals, "llm_offline": llm_offline}


def _sources(steps: list[dict[str, Any]]) -> list[dict[str, str]]:
    seen: set[str] = set()
    out: list[dict[str, str]] = []
    for st in steps:
        for src in st.get("sources") or []:
            url = str(src.get("url") or "")
            if url and url not in seen:
                seen.add(url)
                out.append({"title": str(src.get("title") or url)[:120], "url": url})
    return out[:8]


def _sync_companion(db: Session, conv: Any, assistant_msg: Message, reply: str) -> None:
    if conv.kind != chat_svc.DAILY_KIND:
        return
    from app.companion import state_manager as comp_mgr

    iv = (db.query(Intervention).filter(Intervention.lifecycle_state.in_(["active", "updated"]), Intervention.category != "daily_greeting")
          .order_by(Intervention.is_critical.desc(), Intervention.priority_score.desc()).first())
    if iv is not None:
        txt, is_sum = comp_mgr.summarize_for_bubble(iv.message, is_intervention=True)
        comp_mgr.sync_companion_state(db, conversation_id=conv.id, message=assistant_msg, display_text=txt, is_summary_in_chat=is_sum,
                                      requires_response=True, response_prompt="Reply to Pacteus...", active_intervention=iv)
    else:
        txt, is_sum = comp_mgr.summarize_for_bubble(reply, is_intervention=False)
        req = comp_mgr.text_invites_response(reply)
        comp_mgr.sync_companion_state(db, conversation_id=conv.id, message=assistant_msg, display_text=txt, is_summary_in_chat=is_sum,
                                      requires_response=req, response_prompt="Reply to Pacteus..." if req else None)
