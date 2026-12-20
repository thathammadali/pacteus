"""What the assistant knows before it uses any tool: a short, always-present picture of the user and their day.

Kept small on purpose (a local model reads it every step): the running "about you" summary, the few saved memories that match
the message, what is overdue or due today, the next reminders, active goals, the core scores, unanswered mentor follow-ups and
which tool servers are on. Everything else is one `recall` away, and the model decides when it needs that.
"""
from __future__ import annotations

from datetime import timedelta
from typing import Any

from app.agent.core import mcp_tools
from app.agent.core.tools import OPEN, AgentCtx, cores_report
from app.infrastructure.db import ensure_utc
from app.infrastructure.models import Goal, Intervention, Reminder, Task


def about_block(ctx: AgentCtx, about: str | None) -> str:
    from app.identity import service as identity_svc

    p = identity_svc.get_or_create_profile(ctx.db)
    bits = []
    if p.name and p.name != "Pacteus User":
        bits.append(f"Name: {p.name}")
    if p.occupation:
        bits.append(f"Work: {p.occupation}")
    if p.age:
        bits.append(f"Age: {p.age}")
    head = " · ".join(bits)
    body = (about or "").strip()
    if not body:
        extra = []
        if p.background:
            extra.append(p.background[:300])
        if p.interests:
            extra.append("Interests: " + ", ".join(map(str, p.interests[:8])))
        if p.personal_values:
            extra.append("Values: " + ", ".join(map(str, p.personal_values[:6])))
        body = " ".join(extra)
    return "\n".join(x for x in (head, body) if x)


def build(ctx: AgentCtx, message: str, *, about: str | None, memories: int = 6) -> str:
    from app.memory import service as memory_svc

    db, now = ctx.db, ctx.now
    local = now.astimezone(ctx.tz)
    out: list[str] = [f"Now: {local.strftime('%A %d %B %Y, %H:%M')} ({ctx.tz_name}, UTC{local.strftime('%z')[:3]}:{local.strftime('%z')[3:]})"]
    ab = about_block(ctx, about)
    if ab:
        out.append("About the user:\n" + ab)

    if message.strip():
        try:
            mems = memory_svc.search_memories(db, message, limit=memories)
        except Exception:  # noqa: BLE001
            mems = []
        if mems:
            out.append("Saved memories that may matter here:\n" + "\n".join(f"{ctx.ref('memory', m['id'])} {m['statement']}" for m in mems))

    tasks = db.query(Task).filter(Task.status.in_(OPEN)).order_by(Task.due_at.asc().nulls_last()).limit(200).all()
    end_today = local.replace(hour=23, minute=59, second=59)
    overdue = [t for t in tasks if t.due_at and ensure_utc(t.due_at) < now]
    today = [t for t in tasks if t.due_at and now <= ensure_utc(t.due_at) <= end_today]
    soon = [t for t in tasks if t.due_at and end_today < ensure_utc(t.due_at) <= now + timedelta(days=3)]
    day: list[str] = [f"{len(tasks)} open tasks."]
    if overdue:
        day.append("Overdue: " + "; ".join(f"{ctx.ref('task', t.id)} {t.title} (due {ctx.local(t.due_at)})" for t in overdue[:5]) + (f" (+{len(overdue) - 5})" if len(overdue) > 5 else ""))
    if today:
        day.append("Due today: " + "; ".join(f"{ctx.ref('task', t.id)} {t.title} ({ctx.local(t.due_at)})" for t in today[:6]))
    if soon:
        day.append("Next 3 days: " + "; ".join(f"{ctx.ref('task', t.id)} {t.title} ({ctx.local(t.due_at)})" for t in soon[:5]))
    rems = db.query(Reminder).filter(Reminder.status == "scheduled").order_by(Reminder.remind_at.asc()).limit(3).all()
    if rems:
        day.append("Reminders: " + "; ".join(f"{ctx.ref('reminder', r.id)} {r.title} ({ctx.local(r.remind_at)})" for r in rems))
    goals = db.query(Goal).filter(Goal.status == "active").order_by(Goal.updated_at.desc()).limit(5).all()
    if goals:
        day.append("Active goals: " + "; ".join(f"{ctx.ref('goal', g.id)} {g.title} ({g.progress_percent}%)" for g in goals))
    from app.infrastructure.models import OngoingItem

    projects = db.query(OngoingItem).filter(OngoingItem.status == "active").order_by(OngoingItem.updated_at.desc()).limit(8).all()
    if projects:
        day.append("Projects (Ongoing): " + "; ".join(f"{ctx.ref('ongoing', o.id)} {o.name}" for o in projects))
    out.append("Today:\n" + "\n".join(day))
    out.append("Cores (-100..+100): " + "; ".join(cores_report(ctx)))

    ivs = (db.query(Intervention).filter(Intervention.lifecycle_state.in_(["active", "updated"]), Intervention.requires_response.is_(True))
           .order_by(Intervention.created_at.desc()).limit(3).all())
    if ivs:
        out.append("Your follow-ups waiting for an answer (if the user's message answers one, call answer_followup):\n"
                   + "\n".join(f"{ctx.ref('followup', iv.id)} ({iv.category}, {ctx.local(iv.created_at)}) {iv.message[:180]}" for iv in ivs))
    servers = mcp_tools.server_lines(db)
    out.append("Connected tool servers (MCP): " + ("; ".join(servers) if servers else "none") + ". Use find_tools to see what they can do.")
    return "\n\n".join(out)


def conversation_lines(db: Any, conversation_id: str, exclude_id: str, tz: Any, limit: int = 8) -> list[str]:
    from app.infrastructure.models import Message

    rows = (db.query(Message).filter(Message.conversation_id == conversation_id, Message.id != exclude_id)
            .order_by(Message.created_at.desc()).limit(limit).all())
    out = []
    for m in reversed(rows):
        meta = m.metadata_json if isinstance(m.metadata_json, dict) else {}
        who = "you (follow-up)" if meta.get("kind") == "intervention" else ("you" if m.role == "assistant" else "user")
        out.append(f"[{ensure_utc(m.created_at).astimezone(tz).strftime('%a %H:%M')}] {who}: {m.content[:600]}")
    return out
