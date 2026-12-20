"""After each reply: keep memory the way ChatGPT does, without making the user wait.

1. The turn is indexed, so later questions can find what was said ("what did I tell you about the move?").
2. A short model pass reads the exchange and the closest saved memories and decides what to add, correct or forget, so memory
   stays a clean set of current facts instead of a pile of duplicates. Each change is shown in the chat with Undo.
3. The running "About you" summary (always in the assistant's context) is rewritten when something important changed.
"""
from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.agent.core import settings as agent_settings
from app.agent.core.tools import AgentCtx, ToolError, run_command
from app.agent.providers.pydantic_ai_models import MemoryConsolidationOutput
from app.infrastructure.db import utc_now

log = logging.getLogger(__name__)

SYSTEM = """You maintain the long-term memory of a personal assistant, like ChatGPT's saved memories.
Read the exchange and the related saved memories. Return JSON {"ops": [...], "about": "..."}.
ops (usually none, at most a few):
- {"op": "add", "fact": "...", "category": "..."} for a NEW lasting fact the user stated about themselves or their life: preferences, situation, people, work, health, routines, plans, beliefs, lessons. Write it as a short third-person sentence ("Prefers tea over coffee").
- {"op": "update", "ref": "M3", "fact": "..."} when the user corrected or changed a saved memory.
- {"op": "forget", "ref": "M3"} when the user said it is wrong or asked to forget it.
Do NOT save: small talk, questions, one-off moods, things the assistant said, tasks/reminders/goals (they are stored elsewhere), or anything already in the saved memories or in "Saved this turn".
categories: identity_preference, project, behavior_note, reflection, person_org, event_decision.
about: if something important about who the user is or what their life looks like changed, rewrite the "About the user" summary (max 120 words, plain third person, only stable facts). Otherwise "".
"""


def index_turn(db: Any, *, message_id: str, conversation_id: str, user_text: str, reply: str, at: str) -> None:
    from app.memory import knowledge_index

    content = f"User: {user_text[:700]}\nPacteus: {reply[:500]}"
    try:
        knowledge_index.upsert_entity_embedding(db, section="past", entity_type="chat_turn", entity_id=message_id,
                                                title=user_text[:80], content=content, metadata={"at": at, "conversation_id": conversation_id})
    except Exception:  # noqa: BLE001 - search falls back to keywords
        log.debug("chat turn not indexed", exc_info=True)


async def consolidate(db: Any, provider: Any, *, ctx: AgentCtx, user_text: str, reply: str, saved: list[str]) -> list[str]:
    from app.memory import service as memory_svc

    cfg = agent_settings.load(db)
    try:
        related = memory_svc.search_memories(db, user_text, limit=8)
    except Exception:  # noqa: BLE001
        related = []
    payload = {
        "about_the_user_now": cfg.get("about") or "",
        "saved_memories": [f"{ctx.ref('memory', m['id'])} {m['statement']}" for m in related],
        "saved_this_turn": saved,
        "user": user_text[:2000],
        "assistant": reply[:1200],
    }
    resp = await provider.complete_json(capability="memory_consolidation", system_prompt=SYSTEM, user_payload=payload,
                                        json_schema=MemoryConsolidationOutput.model_json_schema(), demos=None, temperature=0.0)
    out = MemoryConsolidationOutput.model_validate(resp.content)
    done: list[str] = []
    from app.agent.core.tools import t_forget, t_remember

    for op in out.ops[:5]:
        try:
            if op.op == "add" and op.fact.strip():
                r = await t_remember(ctx, {"fact": op.fact, "category": op.category})
            elif op.op == "update" and op.fact.strip() and op.ref:
                r = await t_remember(ctx, {"fact": op.fact, "category": op.category, "replaces": op.ref})
            elif op.op == "forget" and op.ref:
                r = await t_forget(ctx, {"memory": op.ref})
            else:
                continue
            if r.label:
                done.append(r.label)
        except ToolError as exc:
            log.info("memory op skipped: %s", exc)
    if out.about.strip() and out.about.strip() != (cfg.get("about") or "").strip():
        agent_settings.save(db, {"about": out.about.strip()[:1500], "about_updated_at": utc_now().isoformat()})
    return done


def schedule(*, conversation_id: str, message_id: str, assistant_message_id: str, user_text: str, reply: str, saved: list[str],
             tz_name: str, provider: Any) -> None:
    """Run the memory pass in the background with its own database session."""

    async def _go() -> None:
        from app.infrastructure.db import SessionLocal
        from app.infrastructure.sse import sse_broker

        try:
            with SessionLocal() as db:
                cfg = agent_settings.load(db)
                index_turn(db, message_id=message_id, conversation_id=conversation_id, user_text=user_text, reply=reply, at=utc_now().isoformat())
                done: list[str] = []
                if cfg.get("memory", True) and len(user_text.split()) >= 4:
                    ctx = AgentCtx(db=db, tz_name=tz_name, surface="chat", conversation_id=conversation_id, message_id=message_id, autonomy=cfg["autonomy"])
                    done = await consolidate(db, provider, ctx=ctx, user_text=user_text, reply=reply, saved=saved)
                    if done:
                        _attach_to_reply(db, assistant_message_id, done)
                db.commit()
                if done:
                    sse_broker.publish("chat.memory_updated", {"conversation_id": conversation_id, "message_id": assistant_message_id, "changes": done})
        except Exception:  # noqa: BLE001 - memory is best effort; the reply was already given
            log.warning("memory pass failed", exc_info=True)

    try:
        asyncio.get_running_loop().create_task(_go())
    except RuntimeError:
        pass


def _attach_to_reply(db: Any, assistant_message_id: str, done: list[str]) -> None:
    from app.infrastructure.models import Message

    m = db.get(Message, assistant_message_id)
    if m is None:
        return
    meta = dict(m.metadata_json or {})
    agent = dict(meta.get("agent") or {})
    agent["memory_updates"] = [*agent.get("memory_updates", []), *done]
    meta["agent"] = agent
    m.metadata_json = meta
