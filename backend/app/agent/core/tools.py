"""The assistant's tools: what it can look up and what it can change, for chat, voice, the screen assistant and the mentor.

Every tool has a one-line description and a short argument list, because the whole catalog goes to a small local model each
step. Records are named with short per-turn references ("T2" for a task, "M5" for a memory) instead of 36-character ids, which a
small model copies badly; a title works too.

Changes go through the same command executor the approval cards use, so permissions, audit and search indexing stay in one
place. Each change is recorded so it can be undone (see `undo.py`). By default the assistant does things and shows Undo; the
user can switch to "ask first" in Settings. A constitution rule is always a proposal the user approves (PRD §5.2).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Awaitable, Callable
from zoneinfo import ZoneInfo

from dateutil import parser as dtparser
from sqlalchemy import or_
from sqlalchemy.orm import Session

from app.agent.core import mcp_tools
from app.agent.core.undo import record_changes
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import (
    CommandProposal,
    CoreAssessment,
    DecisionRecord,
    Goal,
    HallRecord,
    Intervention,
    MemoryItem,
    Message,
    MoralEvent,
    OngoingItem,
    Person,
    Reminder,
    Task,
)

Run = Callable[["AgentCtx", dict[str, Any]], Awaitable["ToolResult"]]

ALWAYS_ASK = {"constitution.propose_rule", "os.close_app"}
OPEN = ("open", "in_progress", "renegotiated")
KIND_PREFIX = {"task": "T", "reminder": "R", "goal": "G", "memory": "M", "ongoing": "O", "person": "P", "decision": "D",
               "followup": "F", "message": "C"}


@dataclass
class ToolResult:
    text: str
    ok: bool = True
    label: str | None = None  # what the person sees in the chat ("Saved a task: Call the bank")
    proposal_id: str | None = None
    undoable: bool = False
    data: dict[str, Any] = field(default_factory=dict)


@dataclass
class Tool:
    name: str
    summary: str
    args: dict[str, str]
    kind: str  # read | write | mcp | screen
    run: Run
    surfaces: frozenset[str] = frozenset({"chat", "screen", "mentor"})

    def line(self) -> str:
        a = ", ".join(f"{k}: {v}" for k, v in self.args.items())
        return f"- {self.name}({a}) — {self.summary}"


@dataclass
class AgentCtx:
    db: Session
    tz_name: str
    surface: str  # chat | screen | mentor
    conversation_id: str
    message_id: str
    autonomy: str = "undo"  # undo (do it, show Undo) | ask (approval cards, as Settings > Permissions say)
    now: datetime = field(default_factory=utc_now)
    refs: dict[str, tuple[str, str]] = field(default_factory=dict)
    _ids: dict[tuple[str, str], str] = field(default_factory=dict)
    proposals: list[CommandProposal] = field(default_factory=list)
    changed: list[str] = field(default_factory=list)  # labels of everything saved this turn (for the reply and the memory pass)
    confirmed_mcp: set[str] = field(default_factory=set)
    pending_mcp: list[dict[str, Any]] = field(default_factory=list)
    desktop: list[dict[str, Any]] = field(default_factory=list)  # screen assistant: steps for the desktop to carry out
    extras: dict[str, Any] = field(default_factory=dict)
    on_need_message: Callable[[], tuple[str, str]] | None = None  # make a chat message to attach records to, when there is none yet

    def need_message(self) -> None:
        if not self.message_id and self.on_need_message is not None:
            self.conversation_id, self.message_id = self.on_need_message()

    @property
    def tz(self) -> ZoneInfo:
        try:
            return ZoneInfo(self.tz_name)
        except Exception:  # noqa: BLE001
            return ZoneInfo("UTC")

    def ref(self, kind: str, rid: str) -> str:
        key = (kind, rid)
        if key not in self._ids:
            p = KIND_PREFIX.get(kind, "X")
            n = 1 + sum(1 for k in self.refs if k.startswith(p) and k[len(p):].isdigit())
            r = f"{p}{n}"
            self._ids[key] = r
            self.refs[r] = (kind, rid)
        return self._ids[key]

    def local(self, dt: datetime | None) -> str:
        if dt is None:
            return "no date"
        d = ensure_utc(dt).astimezone(self.tz)
        now = self.now.astimezone(self.tz)
        days = (d.date() - now.date()).days
        day = {0: "today", 1: "tomorrow", -1: "yesterday"}.get(days) or d.strftime("%a %d %b" + (" %Y" if d.year != now.year else ""))
        return f"{day} {d.strftime('%H:%M')}" if (d.hour, d.minute) != (0, 0) else day

    def when(self, raw: Any) -> datetime | None:
        """An ISO time from the model, or a plain date/time; naive values are the user's local time."""
        if raw in (None, "", "none", "null"):
            return None
        if isinstance(raw, datetime):
            dt = raw
        else:
            s = str(raw).strip()
            try:
                dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            except ValueError:
                try:
                    dt = dtparser.parse(s, default=self.now.astimezone(self.tz).replace(hour=0, minute=0, second=0, microsecond=0, tzinfo=None))
                except (ValueError, OverflowError) as exc:
                    raise ValueError(f"'{s}' is not a date or time I can read; use ISO like 2026-12-21T17:00") from exc
        if dt.tzinfo is None:
            dt = dt.replace(tzinfo=self.tz)
        return dt.astimezone(ZoneInfo("UTC"))


class ToolError(Exception):
    """A mistake the model can fix (unknown reference, bad date). The message goes back to it."""


# ------------------------------------------------------------------------------------------------ resolving references
_MODELS = {"task": Task, "reminder": Reminder, "goal": Goal, "memory": MemoryItem, "ongoing": OngoingItem, "person": Person,
           "decision": DecisionRecord, "followup": Intervention}
_TITLE = {"task": Task.title, "reminder": Reminder.title, "goal": Goal.title, "memory": MemoryItem.statement, "ongoing": OngoingItem.name,
          "person": Person.name, "decision": DecisionRecord.title, "followup": Intervention.message}


def resolve(ctx: AgentCtx, kind: str, value: Any) -> Any:
    """A reference ("T2"), an id, or a title -> the record. Raises ToolError with what was found instead."""
    if value in (None, ""):
        raise ToolError(f"say which {kind}")
    v = str(value).strip()
    if v.upper() in ctx.refs:
        k, rid = ctx.refs[v.upper()]
        if k != kind:
            raise ToolError(f"{v} is a {k}, not a {kind}")
        obj = ctx.db.get(_MODELS[kind], rid)
        if obj is not None:
            return obj
    if re.fullmatch(r"[0-9a-f-]{36}", v):
        obj = ctx.db.get(_MODELS[kind], v)
        if obj is not None:
            return obj
    col = _TITLE[kind]
    rows = ctx.db.query(_MODELS[kind]).filter(col.ilike(f"%{v[:80]}%")).limit(5).all()
    if not rows:
        words = [w for w in re.findall(r"[a-z0-9]{3,}", v.lower())][:4]
        if words:
            rows = ctx.db.query(_MODELS[kind]).filter(or_(*[col.ilike(f"%{w}%") for w in words])).limit(5).all()
    if kind == "task":
        rows.sort(key=lambda t: t.status not in OPEN)
    if len(rows) == 1 or (rows and str(_title_of(kind, rows[0])).lower() == v.lower()):
        return rows[0]
    if rows and kind == "task" and sum(1 for r in rows if r.status in OPEN) == 1:
        return next(r for r in rows if r.status in OPEN)
    if not rows:
        raise ToolError(f"no {kind} matches '{v}'. Look it up first")
    opts = "; ".join(f"{ctx.ref(kind, r.id)} {_title_of(kind, r)}" for r in rows)
    raise ToolError(f"'{v}' could be several: {opts}. Use the reference")


def _title_of(kind: str, obj: Any) -> str:
    return str(getattr(obj, {"memory": "statement", "ongoing": "name", "person": "name", "followup": "message"}.get(kind, "title")))[:90]


# ------------------------------------------------------------------------------------------------ doing (with undo)
def run_command(ctx: AgentCtx, command_type: str, args: dict[str, Any], label: str, rationale: str = "") -> ToolResult:
    """Run one of the existing commands as the assistant: at once with Undo, or as an approval card."""
    from app.agent.runtime.orchestrator import _execute_proposal_command
    from app.permissions import service as permissions_svc

    db = ctx.db
    ctx.need_message()
    prop = CommandProposal(conversation_id=ctx.conversation_id, message_id=ctx.message_id, command_type=command_type,
                           arguments_json=args, status="pending_approval", rationale=rationale or label)
    db.add(prop)
    db.flush()
    ctx.proposals.append(prop)
    ask = command_type in ALWAYS_ASK or (ctx.autonomy == "ask" and not permissions_svc.can_auto_execute(db, command_type))
    if ask:
        ctx.changed.append(f"proposed (waiting for approval): {label}")
        return ToolResult(f"Shown to the user as a card to approve: {label}. It is NOT done until they approve.",
                          label=f"Asked you to approve: {label}", proposal_id=prop.id)
    try:
        with db.begin_nested():
            with record_changes(db) as log:
                record_id = _execute_proposal_command(db, prop, actor="assistant_auto")
    except Exception as exc:  # noqa: BLE001 - the model gets the reason and can fix the arguments
        prop.status = "rejected"
        prop.rationale = f"failed: {exc}"[:500]
        db.flush()
        ctx.proposals.remove(prop)
        raise ToolError(f"could not {label.lower()}: {exc}") from exc
    prop.status = "auto_executed"
    prop.created_record_id = record_id
    prop.resolved_at = utc_now()
    prop.revision_history = [*(prop.revision_history or []), {"undo": log.as_json(), "label": label}]
    permissions_svc.record_audit(db, "proposal.auto_executed", actor="assistant_auto", target=prop.id, allowed=True,
                                 details={"command_type": command_type, "created_record_id": record_id, "surface": ctx.surface})
    db.flush()
    ctx.changed.append(label)
    return ToolResult(f"Done: {label}.", label=label, proposal_id=prop.id, undoable=True, data={"record_id": record_id})


def record_direct(ctx: AgentCtx, command_type: str, label: str, fn: Callable[[], Any]) -> ToolResult:
    """For changes that have no command of their own (forgetting a memory, answering a follow-up): same Undo record."""
    db = ctx.db
    ctx.need_message()
    prop = CommandProposal(conversation_id=ctx.conversation_id, message_id=ctx.message_id, command_type=command_type,
                           arguments_json={"label": label}, status="auto_executed", rationale=label, resolved_at=utc_now())
    db.add(prop)
    db.flush()
    with db.begin_nested():
        with record_changes(db) as log:
            fn()
    prop.revision_history = [{"undo": log.as_json(), "label": label}]
    db.flush()
    ctx.proposals.append(prop)
    ctx.changed.append(label)
    return ToolResult(f"Done: {label}.", label=label, proposal_id=prop.id, undoable=True)


# ------------------------------------------------------------------------------------------------ reading
def _task_line(ctx: AgentCtx, t: Task) -> str:
    due = ensure_utc(t.due_at)
    late = due is not None and due < ctx.now and t.status in OPEN
    bits = [f"{ctx.ref('task', t.id)} {t.title}", t.status]
    if due is not None:
        bits.append(("OVERDUE since " if late else "due ") + ctx.local(due))
    if t.is_important:
        bits.append("important")
    if t.kind != "task":
        bits.append(t.kind)
    if t.counterparty:
        bits.append(f"for {t.counterparty}")
    subs = t.subtasks or []
    if subs:
        done = sum(1 for s in subs if isinstance(s, dict) and s.get("done"))
        bits.append(f"{done}/{len(subs)} steps")
    age = (ctx.now - (ensure_utc(t.created_at) or ctx.now)).days
    if t.status in OPEN and age >= 3:
        bits.append(f"open {age}d")
    return " · ".join(bits)


async def t_recall(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.memory import knowledge_index
    from app.memory import service as memory_svc

    q = str(a.get("query") or "").strip()
    if not q:
        raise ToolError("give a query")
    db = ctx.db
    lines: list[str] = []
    mems = memory_svc.search_memories(db, q, limit=8)
    for m in mems:
        lines.append(f"{ctx.ref('memory', m['id'])} [memory · {m['memory_type_label']}] {m['statement']}")
    try:
        hits = knowledge_index.search_knowledge(db, q, limit=8)
    except Exception:  # noqa: BLE001 - search without vectors still has memories and chats
        hits = []
    for h in hits:
        if h.get("entity_type") == "memory":
            continue
        kind = h.get("entity_type")
        ref = ctx.ref(kind, h["entity_id"]) if kind in KIND_PREFIX and kind != "message" else ""
        lines.append(f"{ref} [{kind}] {h.get('title')}: {str(h.get('content') or '')[:160]}".strip())
    for c in past_chats(ctx, q, limit=4):
        lines.append(c)
    if not lines:
        return ToolResult(f"Nothing stored matches '{q}'.", label=f"Searched memory for “{q[:40]}”: nothing")
    return ToolResult("\n".join(lines[:18]), label=f"Searched memory for “{q[:40]}”: {len(lines)} found")


def past_chats(ctx: AgentCtx, q: str, limit: int = 4, days: int | None = None) -> list[str]:
    """Earlier conversation turns that mention the query (ChatGPT-style chat history reference)."""
    from app.memory import knowledge_index

    out: list[str] = []
    seen: set[str] = set()
    try:
        for h in knowledge_index.search_knowledge(ctx.db, q, entity_types=["chat_turn"], limit=limit):
            seen.add(h["entity_id"])
            when = (h.get("metadata") or {}).get("at", "")
            out.append(f"[earlier chat {when[:10]}] {str(h.get('content') or '')[:260]}")
    except Exception:  # noqa: BLE001
        pass
    if len(out) < limit:
        words = [w for w in re.findall(r"[a-zA-Z0-9]{4,}", q)][:4]
        if words:
            qry = ctx.db.query(Message).filter(Message.role == "user", Message.id != ctx.message_id,
                                               or_(*[Message.content.ilike(f"%{w}%") for w in words]))
            if days:
                qry = qry.filter(Message.created_at >= ctx.now - timedelta(days=days))
            for m in qry.order_by(Message.created_at.desc()).limit(limit * 2):
                if m.id in seen:
                    continue
                out.append(f"[earlier chat {ensure_utc(m.created_at).astimezone(ctx.tz).date().isoformat()}] you said: {m.content[:220]}")
                if len(out) >= limit:
                    break
    return out


async def t_past_chats(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    q = str(a.get("query") or "").strip()
    days = int(a["days"]) if str(a.get("days") or "").isdigit() else None
    rows = past_chats(ctx, q, limit=8, days=days)
    return ToolResult("\n".join(rows) or "No earlier chat mentions that.", label=f"Looked through earlier chats for “{q[:40]}”")


async def t_tasks(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.tasks import service as tasks_svc

    which = str(a.get("which") or "open").lower()
    q = str(a.get("query") or "").lower().strip()
    rows = tasks_svc.list_tasks(ctx.db)
    end_today = ctx.now.astimezone(ctx.tz).replace(hour=23, minute=59, second=59)
    if which in ("open", "all_open"):
        rows = [t for t in rows if t.status in OPEN]
    elif which == "overdue":
        rows = [t for t in rows if t.status in OPEN and t.due_at and ensure_utc(t.due_at) < ctx.now]
    elif which == "today":
        rows = [t for t in rows if t.status in OPEN and t.due_at and ensure_utc(t.due_at) <= end_today]
    elif which == "week":
        rows = [t for t in rows if t.status in OPEN and t.due_at and ensure_utc(t.due_at) <= ctx.now + timedelta(days=7)]
    elif which in ("done", "completed"):
        rows = [t for t in rows if t.status == "completed"]
        rows.sort(key=lambda t: ensure_utc(t.completed_at or t.updated_at) or ctx.now, reverse=True)
    if q:
        rows = [t for t in rows if q in (t.title or "").lower() or q in (t.description or "").lower()]
    lines = [_task_line(ctx, t) for t in rows[:25]]
    more = f"\n(+{len(rows) - 25} more)" if len(rows) > 25 else ""
    return ToolResult(("\n".join(lines) + more) if lines else f"No {which} tasks.", label=f"Checked {which} tasks ({len(rows)})")


async def t_reminders(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.reminders import service as reminders_svc

    rows = reminders_svc.list_reminders(ctx.db, status="scheduled")[:20]
    lines = [f"{ctx.ref('reminder', r.id)} {r.title} · {ctx.local(r.remind_at)}" + (f" · repeats {r.recurrence}" if r.recurrence else "") for r in rows]
    return ToolResult("\n".join(lines) or "No upcoming reminders.", label=f"Checked reminders ({len(rows)})")


async def t_goals(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.goals import service as goals_svc

    rows = [g for g in goals_svc.list_goals(ctx.db) if a.get("include_done") or g.status == "active"]
    lines = []
    for g in rows[:15]:
        ms = sorted(g.milestones or [], key=lambda m: m.order_index)
        open_ms = [m.title for m in ms if m.verification_status != "verified_complete"][:3]
        stale = (ctx.now - (ensure_utc(g.updated_at) or ctx.now)).days
        lines.append(f"{ctx.ref('goal', g.id)} {g.title} · {g.progress_percent}% · target {ctx.local(g.target_date) if g.target_date else (g.target_phrase or 'none')}"
                     + (f" · next: {', '.join(open_ms)}" if open_ms else "") + (f" · untouched {stale}d" if stale >= 5 else ""))
    return ToolResult("\n".join(lines) or "No active goals.", label=f"Checked goals ({len(rows)})")


def cores_report(ctx: AgentCtx) -> list[str]:
    from app.cores import service as cores_svc

    out = []
    week_ago = ctx.now - timedelta(days=14)
    for c in cores_svc.list_cores_with_latest(ctx.db):
        d = c["definition"]
        la = c["latest_assessment"]
        score = float(la.score) if la else 0.0
        past = (ctx.db.query(CoreAssessment).filter(CoreAssessment.core_slug == d.slug, CoreAssessment.assessed_at <= week_ago)
                .order_by(CoreAssessment.assessed_at.desc()).first())
        trend = score - float(past.score) if past else 0.0
        last = (ensure_utc(la.assessed_at) if la else None)
        quiet = (ctx.now - last).days if last else None
        out.append(f"{d.slug} ({d.name}) {score:+.1f}" + (f", {trend:+.1f} in 14d" if past else "")
                   + (f", last evidence {quiet}d ago" if quiet is not None else ", no evidence yet"))
    return out


async def t_cores(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    return ToolResult("Cores, -100..+100:\n" + "\n".join(cores_report(ctx)), label="Checked your cores")


async def t_overview(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.mentor.signals import snapshot

    snap = snapshot(ctx.db, now=ctx.now)
    return ToolResult(snap.describe(), label="Looked at how things are going")


async def t_ongoing_list(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    rows = ctx.db.query(OngoingItem).filter(OngoingItem.status == "active").order_by(OngoingItem.updated_at.desc()).limit(20).all()
    return ToolResult("\n".join(f"{ctx.ref('ongoing', o.id)} {o.name} ({o.category})" + (f": {o.description[:100]}" if o.description else "") for o in rows)
                      or "Nothing ongoing.", label="Checked ongoing projects")


async def t_people(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    q = str(a.get("query") or "").strip()
    qry = ctx.db.query(Person)
    if q:
        qry = qry.filter(or_(Person.name.ilike(f"%{q}%"), Person.role_or_relation.ilike(f"%{q}%"), Person.notes.ilike(f"%{q}%")))
    rows = qry.order_by(Person.created_at.desc()).limit(20).all()
    return ToolResult("\n".join(f"{ctx.ref('person', p.id)} {p.name}" + (f" · {p.role_or_relation}" if p.role_or_relation else "") + (f" · {p.notes[:100]}" if p.notes else "")
                                for p in rows) or "No matching people.", label="Checked people")


async def t_history(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    kind = str(a.get("kind") or "decisions").lower()
    db = ctx.db
    if kind.startswith("decision"):
        rows = db.query(DecisionRecord).order_by(DecisionRecord.decided_at.desc()).limit(12).all()
        lines = [f"{ctx.ref('decision', d.id)} {d.title} ({ctx.local(d.decided_at)})" + (f" · outcome: {d.actual_outcome[:80]}" if d.actual_outcome else " · outcome not recorded") for d in rows]
    elif kind.startswith("moral"):
        rows = db.query(MoralEvent).order_by(MoralEvent.occurred_at.desc()).limit(12).all()
        lines = [f"{m.title} ({ctx.local(m.occurred_at)})" for m in rows]
    elif kind.startswith("hall"):
        rows = db.query(HallRecord).order_by(HallRecord.occurred_at.desc()).limit(12).all()
        lines = [f"[{h.kind}] {h.title} ({ctx.local(h.occurred_at)})" + (f" · lesson: {h.lesson[:80]}" if h.lesson else "") for h in rows]
    else:
        from app.history import service as history_svc

        hours = 24
        rows = [o for o in history_svc.list_activity(db, limit=400) if ensure_utc(o.observed_at) >= ctx.now - timedelta(hours=hours)]
        by_app: dict[str, float] = {}
        for o in rows:
            by_app[o.application or "?"] = by_app.get(o.application or "?", 0) + (o.duration_seconds or 0)
        lines = [f"{app}: {int(sec // 60)} min" for app, sec in sorted(by_app.items(), key=lambda x: -x[1])[:12]]
        kind = "activity (last 24h)"
    return ToolResult("\n".join(lines) or f"No {kind} recorded.", label=f"Checked {kind}")


async def t_find_tools(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    q = str(a.get("query") or "").strip()
    tools = await mcp_tools.catalog(ctx.db)
    if not tools:
        return ToolResult("No tool servers (MCP) are switched on. Settings > MCP tools.", label="Checked connected tools: none")
    best = mcp_tools.rank(tools, q, limit=10) or tools[:10]
    return ToolResult("Tools (call with use_tool):\n" + "\n".join(t.line() for t in best)
                      + "\nFor the exact arguments of one tool, call find_tools with its name.", label=f"Checked connected tools for “{q[:40]}”")


async def t_use_tool(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    server, tool = str(a.get("server") or ""), str(a.get("tool") or "")
    if "/" in tool and not server:
        server, tool = tool.split("/", 1)
    args = a.get("args") if isinstance(a.get("args"), dict) else {}
    key = f"{server}/{tool}"
    res = await mcp_tools.call(ctx.db, server, tool, args, confirmed=key in ctx.confirmed_mcp)
    if res["status"] == "needs_confirmation" and ctx.surface == "screen":
        # on the desktop the user is asked right there, then the desktop makes the call
        ctx.desktop.append({"kind": "ops", "action": "mcp", "title": f"Use {tool}", "say": f"Using {tool} ({server}).", "needs_focus": False,
                            "confirm": True, "expect": {}, "tip": f"{tool} ({server})",
                            "ops": [{"op": "mcp", "server": server, "tool": tool, "args": args, "report": True}]})
        return ToolResult(f"{tool} needs the user's OK; they are asked on the desktop. Its result comes back next step.", label=f"Asking to use {server} · {tool}",
                          data={"desktop": True})
    if res["status"] == "needs_confirmation":
        ctx.pending_mcp.append({"server": server, "tool": tool, "args": args})
        ctx.need_message()
        prop = CommandProposal(conversation_id=ctx.conversation_id, message_id=ctx.message_id, command_type="mcp.call",
                               arguments_json={"server": server, "tool": tool, "args": args}, status="pending_approval",
                               rationale=f"Use {tool} ({server})")
        ctx.db.add(prop)
        ctx.db.flush()
        ctx.proposals.append(prop)
        return ToolResult(f"{tool} needs the user's OK; a card was shown. It has NOT run.", label=f"Asked to use {server} · {tool}", proposal_id=prop.id)
    text = res["text"]
    if len(text) > 3500:
        text = text[:3500] + f"\n[… {len(text) - 3500} more characters]"
    ok = res["status"] == "ok"
    return ToolResult(text if ok else f"Failed: {text}", ok=ok, label=f"Used {server} · {tool}" + ("" if ok else " (failed)"))


# ------------------------------------------------------------------------------------------------ writing
def _str(a: dict[str, Any], k: str, n: int = 300) -> str | None:
    v = a.get(k)
    if v in (None, "", "null"):
        return None
    return str(v).strip()[:n]


def _bool(v: Any) -> bool | None:
    if v is None or v == "":
        return None
    if isinstance(v, bool):
        return v
    return str(v).lower() in ("true", "yes", "1", "y")


def _iso(ctx: AgentCtx, raw: Any) -> str | None:
    dt = ctx.when(raw)
    return dt.isoformat() if dt else None


async def t_remember(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.memory.service import MEMORY_CATEGORY_META

    statement = _str(a, "fact", 500) or _str(a, "statement", 500)
    if not statement:
        raise ToolError("give the fact to remember")
    cat = str(a.get("category") or "identity_preference")
    if cat not in MEMORY_CATEGORY_META:
        cat = "identity_preference"
    norm = " ".join(statement.lower().split()).strip(".")
    for ex in ctx.db.query(MemoryItem).filter(MemoryItem.status == "active").all():
        if " ".join(ex.statement.lower().split()).strip(".") == norm:
            return ToolResult(f"Already remembered ({ctx.ref('memory', ex.id)}).")
    args: dict[str, Any] = {"category": cat, "statement": statement, "basis": "user_stated", "action": "add"}
    if a.get("replaces"):
        old = resolve(ctx, "memory", a["replaces"])
        args.update(action="update", target_id=old.id)
    return run_command(ctx, "memory.add", args, f"Memory {'updated' if a.get('replaces') else 'saved'}: {statement[:80]}")


async def t_forget(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.memory import knowledge_index

    m = resolve(ctx, "memory", a.get("memory"))

    def _do() -> None:
        m.status = "archived"
        m.valid_until = utc_now()
        knowledge_index.delete_entity_embedding(ctx.db, entity_type="memory", entity_id=m.id)

    return record_direct(ctx, "memory.forget", f"Forgot: {m.statement[:80]}", _do)


async def t_create_task(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    title = _str(a, "title", 200)
    if not title:
        raise ToolError("give a title")
    same = ctx.db.query(Task).filter(Task.status.in_(OPEN), Task.title.ilike(title)).first()
    if same is not None:
        return ToolResult(f"That task already exists: {_task_line(ctx, same)}. Use update_task to change it.")
    kind = "commitment" if (a.get("for_person") or str(a.get("kind")) == "commitment") else "task"
    args: dict[str, Any] = {"title": title, "kind": kind, "description": _str(a, "notes", 1000), "due_at": _iso(ctx, a.get("due")),
                            "is_important": bool(_bool(a.get("important"))), "counterparty": _str(a, "for_person", 120)}
    if _bool(a.get("urgent")) is not None:
        args["is_urgent_override"] = _bool(a.get("urgent"))
    steps = a.get("steps")
    if isinstance(steps, list) and steps:
        args["subtasks"] = [str(s)[:200] for s in steps[:20]]
    if a.get("goal"):
        g = resolve(ctx, "goal", a["goal"])
        args["goal_id"] = g.id
    project = _project(ctx, a.get("project"))
    if str(a.get("status") or "") in ("done", "completed"):
        args["initial_status"] = "completed"
    res = run_command(ctx, "commitments.create" if kind == "commitment" else "tasks.create", args,
                      f"{'Commitment' if kind == 'commitment' else 'Task'} added: {title}" + (f" (due {ctx.local(ctx.when(a.get('due')))})" if a.get("due") else ""))
    if res.data.get("record_id"):
        res.text += f" Reference: {ctx.ref('task', res.data['record_id'])}."
        t = ctx.db.get(Task, res.data["record_id"])
        if t is not None:
            if args.get("goal_id") and not t.goal_id:
                t.goal_id = args["goal_id"]
            if project is not None:
                t.ongoing_item_id = project.id
                res.text += f" Part of project {project.name}."
                if res.label:
                    res.label += f" · {project.name}"
    return res


async def t_update_task(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    t = resolve(ctx, "task", a.get("task"))
    status = str(a.get("status") or "").lower()
    if status in ("done", "completed", "complete"):
        return run_command(ctx, "tasks.complete", {"task_id": t.id, "title": t.title}, f"Marked done: {t.title}")
    if status in ("cancelled", "canceled", "dropped", "cancel"):
        return run_command(ctx, "tasks.cancel", {"task_id": t.id}, f"Dropped: {t.title}")
    updates: dict[str, Any] = {"task_id": t.id}
    if a.get("due") not in (None, ""):
        updates["due_at"] = _iso(ctx, a["due"])
    for src, dst in (("title", "title"), ("notes", "description")):
        if _str(a, src):
            updates[dst] = _str(a, src, 1000)
    for src, dst in (("important", "is_important"), ("urgent", "is_urgent_override")):
        if _bool(a.get(src)) is not None:
            updates[dst] = _bool(a.get(src))
    if status in ("in_progress", "started", "open"):
        updates["status"] = "in_progress" if status != "open" else "open"
    if a.get("project") not in (None, ""):
        if str(a["project"]).lower() in ("none", "no", "-"):
            updates["ongoing_item_id"] = None
        else:
            updates["ongoing_item_id"] = _project(ctx, a["project"]).id  # type: ignore[union-attr]
    steps = a.get("add_steps")
    if isinstance(steps, list) and steps:
        existing = list(t.subtasks or [])
        updates["subtasks"] = existing + [str(s)[:200] for s in steps[:20]]
    if len(updates) == 1:
        raise ToolError("nothing to change")
    if "due_at" in updates and t.due_at is not None and t.kind == "commitment":
        return run_command(ctx, "commitments.renegotiate", {"task_id": t.id, "due_at": updates["due_at"]}, f"Moved: {t.title} to {ctx.local(ctx.when(a['due']))}")
    what = ", ".join(k.replace("_at", "").replace("is_", "").replace("_override", "") for k in updates if k != "task_id")
    return run_command(ctx, "tasks.update", updates, f"Updated {t.title} ({what})")


def _project(ctx: AgentCtx, value: Any) -> OngoingItem | None:
    """A project (Ongoing item) by reference or name. A name that does not exist yet becomes a new project."""
    if value in (None, ""):
        return None
    try:
        return resolve(ctx, "ongoing", value)
    except ToolError as exc:
        if "could be several" in str(exc):
            raise
    from app.ongoing import service as ongoing_svc

    item, _ = ongoing_svc.upsert_ongoing_item(ctx.db, name=str(value).strip()[:200], category="project")
    ctx.changed.append(f"Project added to Ongoing: {item.name}")
    return item


async def t_ongoing(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    """Projects and ongoing efforts: add one, update it, or close it."""
    name = _str(a, "name", 200) or _str(a, "project", 200)
    if not name:
        raise ToolError("give the project's name (or its O ref)")
    status = str(a.get("status") or "active").lower()
    try:
        existing = resolve(ctx, "ongoing", name)
    except ToolError:
        existing = None
    if status in ("completed", "done", "finished", "abandoned", "dropped", "concluded", "cancelled"):
        if existing is None:
            raise ToolError(f"no project matches '{name}'")
        outcome = {"done": "completed", "finished": "completed", "dropped": "abandoned"}.get(status, status)
        return run_command(ctx, "ongoing.conclude", {"item_id": existing.id, "name": existing.name, "outcome": outcome, "notes": _str(a, "notes", 800)},
                           f"Project {outcome}: {existing.name}")
    args = {"name": existing.name if existing is not None else name, "description": _str(a, "description", 1000),
            "category": str(a.get("category") or (existing.category if existing is not None else "project")),
            "associated_people": [str(x)[:80] for x in a.get("people", [])] if isinstance(a.get("people"), list) else []}
    res = run_command(ctx, "ongoing.upsert", args, f"{'Project updated' if existing is not None else 'Added to Ongoing'}: {args['name']}")
    rid = res.data.get("record_id")
    if rid:
        res.text += f" Reference: {ctx.ref('ongoing', rid)}."
        if a.get("goal"):
            item = ctx.db.get(OngoingItem, rid)
            if item is not None:
                item.goal_id = resolve(ctx, "goal", a["goal"]).id
    return res


async def t_log_activity(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    """Time the user spent on something (worked on a goal, or drifted), for the trajectory."""
    what = _str(a, "what", 240)
    if not what:
        raise ToolError("say what they did")
    try:
        minutes = max(5, min(600, int(float(a.get("minutes") or 30))))
    except (TypeError, ValueError):
        minutes = 30
    off = bool(_bool(a.get("off_track")))
    args: dict[str, Any] = {"title": what, "alignment": "off_track" if off else "on_goal", "duration_minutes": minutes}
    if a.get("goal"):
        args["goal_id"] = resolve(ctx, "goal", a["goal"]).id
    return run_command(ctx, "history.log_activity", args, f"{'Drift' if off else 'Activity'} logged: {what[:60]} ({minutes} min)")


async def t_web_search(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.agent.core import web

    q = _str(a, "query", 300)
    if not q:
        raise ToolError("give a query")
    try:
        hits = await web.search(ctx.db, q)
    except web.WebError as exc:
        return ToolResult(f"Web search failed: {exc}", ok=False, label="Web search failed")
    if not hits:
        return ToolResult(f"No results for '{q}'.", label=f"Searched the web: “{q[:40]}” (nothing)")
    lines = [f"[{i + 1}] {h['title']} — {h['url']}\n    {h['snippet'][:300]}" for i, h in enumerate(hits)]
    return ToolResult("\n".join(lines) + "\nCite sources by their URL. read_page gives a page's text.", label=f"Searched the web: “{q[:40]}”",
                      data={"sources": [{"title": h["title"], "url": h["url"]} for h in hits]})


async def t_read_page(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.agent.core import web

    url = _str(a, "url", 1000)
    if not url or not url.startswith(("http://", "https://")):
        raise ToolError("give a full http(s) URL from the search results")
    try:
        title, text = await web.read_page(ctx.db, url)
    except web.WebError as exc:
        return ToolResult(f"Could not read it: {exc}", ok=False, label="Could not read a page")
    return ToolResult(f"{title}\n{text}", label=f"Read: {title[:60] or url[:60]}", data={"sources": [{"title": title, "url": url}]})


async def t_reminder(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    if a.get("cancel"):
        r = resolve(ctx, "reminder", a["cancel"])
        return run_command(ctx, "reminders.cancel", {"reminder_id": r.id}, f"Reminder cancelled: {r.title}")
    title = _str(a, "title", 200)
    when = ctx.when(a.get("at"))
    if not title or when is None:
        raise ToolError("give title and at (a time)")
    if when < ctx.now - timedelta(minutes=1):
        raise ToolError(f"{ctx.local(when)} is in the past")
    args = {"title": title, "remind_at": when.isoformat(), "message": _str(a, "message", 500), "urgency": str(a.get("urgency") or "medium"),
            "recurrence": _str(a, "repeat", 40)}
    return run_command(ctx, "reminders.create", args, f"Reminder set: {title} ({ctx.local(when)})")


async def t_goal(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    if a.get("goal"):
        g = resolve(ctx, "goal", a["goal"])
        if a.get("add_milestone"):
            return run_command(ctx, "goals.add_milestone", {"goal_id": g.id, "title": str(a["add_milestone"])[:200], "due_at": _iso(ctx, a.get("due"))},
                               f"Milestone added to {g.title}: {str(a['add_milestone'])[:60]}")
        if a.get("milestone_done"):
            return run_command(ctx, "goals.update_milestone", {"goal_id": g.id, "progress": "complete"}, f"Next milestone of {g.title} marked done")
        st = str(a.get("status") or "").lower()
        if st in ("active", "paused", "completed", "abandoned"):
            return run_command(ctx, "goals.update_status", {"goal_id": g.id, "status": st}, f"Goal {g.title} is now {st}")
        updates: dict[str, Any] = {}
        if a.get("target_date"):
            updates["target_date"] = _iso(ctx, a["target_date"])
        if _str(a, "description"):
            updates["description"] = _str(a, "description", 1000)
        if _str(a, "title"):
            updates["title"] = _str(a, "title", 200)
        if not updates:
            raise ToolError("nothing to change")
        return run_command(ctx, "goals.update", {"goal_id": g.id, "updates": updates}, f"Goal updated: {g.title}")
    title = _str(a, "title", 200)
    if not title:
        raise ToolError("give title (new goal) or goal (existing one)")
    ms = a.get("milestones") if isinstance(a.get("milestones"), list) else []
    args = {"title": title, "description": _str(a, "description", 1000), "kind": "goal", "target_date": _iso(ctx, a.get("target_date")),
            "target_phrase": _str(a, "target_phrase", 80),
            "milestones": [str(m.get("title") if isinstance(m, dict) else m)[:200] for m in ms[:12] if m]}
    return run_command(ctx, "goals.create", args, f"Goal added: {title}")


CORE_SLUGS = ("health", "honor", "credibility", "discipline", "wisdom", "mastery", "relationships", "financial_responsibility")
IMPACTS = ("tiny", "minor", "moderate", "major", "transformative")


async def t_core(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    core = str(a.get("core") or "").lower().replace(" ", "_")
    if core == "finance":
        core = "financial_responsibility"
    if core not in CORE_SLUGS:
        raise ToolError(f"core must be one of {', '.join(CORE_SLUGS)}")
    summary = _str(a, "what_happened", 300)
    if not summary:
        raise ToolError("say what_happened (the evidence)")
    if a.get("set_score") not in (None, ""):
        target = max(-100.0, min(100.0, float(a["set_score"])))
        return run_command(ctx, "cores.calibrate", {"core_slug": core, "target_score": target, "reason": summary}, f"{core} set to {target:+.0f}: {summary[:60]}")
    sig = str(a.get("direction") or "").lower()
    sig = {"up": "positive", "+": "positive", "good": "positive", "down": "negative", "-": "negative", "bad": "negative"}.get(sig, sig)
    if sig not in ("positive", "negative"):
        raise ToolError("direction must be positive or negative")
    impact = str(a.get("impact") or "minor").lower()
    if impact not in IMPACTS:
        impact = "minor"
    return run_command(ctx, "cores.record_evidence", {"links": [{"core": core, "signal": sig, "impact_scale": impact}], "summary": summary},
                       f"{core.replace('_', ' ').title()} {'+' if sig == 'positive' else '−'} ({impact}): {summary[:70]}")


async def t_log(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    kind = str(a.get("kind") or "").lower()
    title = _str(a, "title", 200)
    if not title:
        raise ToolError("give a title")
    details = _str(a, "details", 1500)
    if kind == "decision":
        return run_command(ctx, "history.add_decision", {"title": title, "context": details, "reasoning": _str(a, "why", 800),
                                                          "alternatives": a.get("alternatives") if isinstance(a.get("alternatives"), list) else [],
                                                          "expected_outcome": _str(a, "expected", 500)}, f"Decision logged: {title}")
    if kind == "decision_outcome":
        d = resolve(ctx, "decision", a.get("decision") or title)
        return run_command(ctx, "history.record_decision_outcome", {"decision_id": d.id, "title": d.title, "actual_outcome": details or title,
                                                                    "lessons_learned": _str(a, "lesson", 500),
                                                                    "outcome_polarity": str(a.get("polarity") or "mixed")}, f"Outcome recorded: {d.title}")
    if kind in ("moral", "moral_event"):
        return run_command(ctx, "history.add_moral_event", {"title": title, "description": details or title, "reflection": _str(a, "lesson", 500),
                                                             "polarity": str(a.get("polarity") or "neutral"), "impact_scale": str(a.get("impact") or "minor")},
                           f"Moral event logged: {title}")
    if kind in ("fame", "shame", "hall_of_fame", "hall_of_shame"):
        hk = "fame" if "fame" in kind else "shame"
        return run_command(ctx, "history.add_hall_record", {"kind": hk, "title": title, "description": details or title, "lesson": _str(a, "lesson", 500)},
                           f"Hall of {hk.title()}: {title}")
    if kind in ("opportunity",):
        return run_command(ctx, "opportunities.create", {"title": title, "description": details, "category": str(a.get("category") or "general")},
                           f"Opportunity noted: {title}")
    if kind in ("ongoing", "project"):
        if _bool(a.get("concluded")):
            return run_command(ctx, "ongoing.conclude", {"name": title, "outcome": str(a.get("outcome") or "concluded"), "notes": details},
                               f"Concluded: {title}")
        return run_command(ctx, "ongoing.upsert", {"name": title, "description": details, "category": str(a.get("category") or "initiative")},
                           f"Ongoing: {title}")
    if kind in ("person",):
        return run_command(ctx, "relationships.upsert_person", {"name": title, "role_or_relation": _str(a, "relation", 120), "notes": details},
                           f"Person noted: {title}")
    if kind in ("organization", "org"):
        return run_command(ctx, "relationships.upsert_organization", {"name": title, "org_type": _str(a, "category", 60), "role": _str(a, "relation", 120)},
                           f"Organization noted: {title}")
    if kind in ("personality", "trait"):
        return run_command(ctx, "personality.add", {"kind": "user_confirmed", "content": details or title}, f"Personality note: {title[:60]}")
    if kind in ("rule", "constitution"):
        return run_command(ctx, "constitution.propose_rule", {"title": title, "description": details or title, "rule_type": str(a.get("rule_type") or "commitment"),
                                                              "severity": str(a.get("severity") or "medium")}, f"Constitution rule: {title}")
    raise ToolError("kind must be decision, decision_outcome, moral, fame, shame, opportunity, ongoing, person, organization, personality or rule")


async def t_money(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    from app.application.parsers.money_parser import parse_money
    from app.identity import service as identity_svc

    cur = identity_svc.get_or_create_profile(ctx.db).default_currency
    raw = f"{a.get('amount', '')} {a.get('currency') or ''}".strip()
    pm = parse_money(raw, default_currency=cur)
    if pm is None:
        raise ToolError(f"cannot read the amount '{raw}'")
    tx = str(a.get("type") or "expense").lower()
    tx = tx if tx in ("expense", "income", "transfer", "saving") else "expense"
    desc = _str(a, "what", 300) or ""
    return run_command(ctx, "finance.record_transaction", {"tx_type": tx, "operation": "record", "amount_minor": pm.amount_minor, "currency": pm.currency,
                                                           "category": _str(a, "category", 60), "description": desc, "occurred_at": _iso(ctx, a.get("when"))},
                       f"{tx.title()} recorded: {pm.amount_minor / 100:,.2f} {pm.currency} {desc[:50]}")


async def t_profile(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    allowed = {"name", "occupation", "education", "background", "age", "timezone"}
    updates = {k: v for k, v in a.items() if k in allowed and v not in (None, "")}
    for k in ("interests", "personal_values"):
        if isinstance(a.get(k), list):
            updates[k] = [str(x)[:80] for x in a[k][:20]]
    if not updates:
        raise ToolError(f"give one of {', '.join(sorted(allowed | {'interests', 'personal_values'}))}")
    return run_command(ctx, "profile.update", {"updates": updates}, "Profile updated: " + ", ".join(updates))


async def t_followup(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    """The user answered a mentor follow-up: close it, keep the reason."""
    from app.interventions import service as intervention_svc

    iv = resolve(ctx, "followup", a.get("followup"))
    answer = _str(a, "answer", 400) or "answered in chat"
    outcome = str(a.get("outcome") or "answered").lower()

    def _do() -> None:
        intervention_svc.resolve_intervention(ctx.db, iv.id, reason="user_response", actor="assistant", note=f"{outcome}: {answer}")
        src = dict(iv.source_context or {})
        src["answer"] = answer
        src["outcome"] = outcome
        iv.source_context = src

    res = record_direct(ctx, "followup.resolve", f"Follow-up answered: {answer[:70]}", _do)
    return res


async def t_preference(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    """How the user wants the assistant to behave (ChatGPT's custom instructions)."""
    from app.identity import service as identity_svc

    prof = identity_svc.get_or_create_profile(ctx.db)
    cur = identity_svc.get_agent_preferences(prof)
    patch: dict[str, Any] = {}
    if str(a.get("reply_length") or "") in ("short", "balanced", "detailed"):
        patch["response_length"] = a["reply_length"]
    rule = _str(a, "rule", 240)
    if rule:
        patch["custom_rules"] = [*cur.get("custom_rules", []), rule][-10:]
    drop = _str(a, "remove_rule", 240)
    if drop:
        patch["custom_rules"] = [r for r in patch.get("custom_rules", cur.get("custom_rules", [])) if drop.lower() not in r.lower()]
    if not patch:
        raise ToolError("give reply_length, rule or remove_rule")
    return record_direct(ctx, "agent_preferences.update", "How I reply: " + (rule or drop or str(patch.get("response_length"))),
                         lambda: identity_svc.update_agent_preferences(ctx.db, patch, actor="assistant"))


async def t_do_on_screen(ctx: AgentCtx, a: dict[str, Any]) -> ToolResult:
    """Hand a task to the screen assistant: the same Pacteus, acting on the desktop."""
    from app.infrastructure.sse import sse_broker

    goal = _str(a, "task", 600)
    if not goal:
        raise ToolError("say the task, complete (\"open youtube.com in Firefox and search for baby shark\")")
    sse_broker.publish("screen.run", {"goal": goal, "conversation_id": ctx.conversation_id})
    ctx.extras["screen_task"] = goal
    return ToolResult("Sent to the desktop app (it acts if the app is running with the screen assistant on, and shows its progress there). "
                      "Tell the user briefly that you are on it; do not list steps.",
                      label=f"Doing it on your screen: {goal[:70]}")


# ------------------------------------------------------------------------------------------------ the catalog
def catalog(surface: str) -> list[Tool]:
    W, R = "write", "read"
    tools = [
        Tool("recall", "search everything remembered: memories, tasks, goals, people, cores, decisions and earlier chats", {"query": "words"}, R, t_recall),
        Tool("past_chats", "what was said in earlier conversations", {"query": "words", "days?": "only the last N days"}, R, t_past_chats),
        Tool("tasks", "list tasks", {"which": "open|overdue|today|week|done", "query?": "words in the title"}, R, t_tasks),
        Tool("reminders", "upcoming reminders", {}, R, t_reminders),
        Tool("goals", "goals with progress, target dates and next milestones", {"include_done?": "true"}, R, t_goals),
        Tool("cores", "the 8 core scores (-100..+100), 14-day trend, days since last evidence", {}, R, t_cores),
        Tool("overview", "how things are going: completion rate, overdue, neglected cores, stale goals, open follow-ups", {}, R, t_overview),
        Tool("projects", "active projects and ongoing efforts (Ongoing)", {}, R, t_ongoing_list),
        Tool("people", "people the user knows", {"query?": "name or relation"}, R, t_people),
        Tool("history", "past records", {"kind": "decisions|moral|hall|activity"}, R, t_history),
        Tool("web_search", "search the internet, only for current or outside facts you cannot answer from the records or your own knowledge", {"query": "words"}, R, t_web_search),
        Tool("read_page", "read a web page's text (from web_search results)", {"url": "full URL"}, R, t_read_page),
        Tool("find_tools", "search the connected tool servers (MCP) for a tool that can do something; also shows a tool's arguments", {"query": "what you want to do or a tool name"}, R, t_find_tools),
        Tool("use_tool", "call a tool of a connected tool server (MCP)", {"server": "name", "tool": "name", "args": "object"}, "mcp", t_use_tool),
        Tool("remember", "save a lasting fact about the user (preference, situation, relationship, plan, lesson). One fact per call", {"fact": "short sentence", "category?": "identity_preference|project|behavior_note|reflection|person_org|event_decision", "replaces?": "memory ref it corrects"}, W, t_remember),
        Tool("forget", "remove a memory that is wrong or that the user wants gone", {"memory": "ref"}, W, t_forget),
        Tool("create_task", "add a task or commitment", {"title": "short", "due?": "ISO time", "important?": "true/false", "urgent?": "true/false", "notes?": "text", "steps?": "list", "for_person?": "name if promised to someone", "goal?": "goal ref", "project?": "O ref or project name (new names become projects)", "status?": "done if already done"}, W, t_create_task),
        Tool("update_task", "change, finish, drop or reschedule a task", {"task": "ref or title", "status?": "done|dropped|in_progress", "due?": "ISO time", "title?": "", "notes?": "", "important?": "", "urgent?": "", "add_steps?": "list", "project?": "O ref, name, or none"}, W, t_update_task),
        Tool("ongoing", "add, update or close a project or ongoing effort (a course, a job hunt, a client, a renovation…)", {"name": "project name or O ref", "description?": "", "category?": "project|initiative|learning|work|personal", "status?": "active|completed|abandoned", "goal?": "goal ref", "people?": "list"}, W, t_ongoing),
        Tool("log_activity", "record time spent on something (worked on a goal, studied, practised) or drifting (reels, gaming)", {"what": "what they did", "minutes?": "number", "goal?": "goal ref", "off_track?": "true if it was a distraction"}, W, t_log_activity),
        Tool("reminder", "set a reminder, or cancel one", {"title": "short", "at": "ISO time", "message?": "", "repeat?": "daily|weekly|weekdays", "cancel?": "reminder ref to cancel instead"}, W, t_reminder),
        Tool("goal", "create a goal, or change one (status, target, milestone)", {"title?": "for a new goal", "goal?": "ref of an existing goal", "target_date?": "ISO", "description?": "", "milestones?": "list", "add_milestone?": "title", "milestone_done?": "true", "status?": "active|paused|completed|abandoned"}, W, t_goal),
        Tool("core", "record evidence that moves a core score, or set a score the user states", {"core": "|".join(CORE_SLUGS), "direction": "positive|negative", "impact?": "|".join(IMPACTS), "what_happened": "the evidence", "set_score?": "-100..100 only if the user gives a number"}, W, t_core),
        Tool("log", "record into the user's life records", {"kind": "decision|decision_outcome|moral|fame|shame|opportunity|person|organization|personality|rule", "title": "short", "details?": "", "why?": "", "lesson?": "", "relation?": "for a person", "decision?": "ref for an outcome", "polarity?": "positive|negative|mixed (outcome)"}, W, t_log),
        Tool("money", "record an expense or income", {"amount": "number", "currency?": "", "type": "expense|income", "what": "description", "category?": "", "when?": "ISO"}, W, t_money),
        Tool("profile", "update who the user is", {"name?": "", "occupation?": "", "education?": "", "background?": "", "interests?": "list", "personal_values?": "list"}, W, t_profile),
        Tool("do_on_screen", "do something in an app on the user's computer (open a site, search, click, type, use an app): the desktop assistant carries it out", {"task": "the complete task in one sentence"}, "screen", t_do_on_screen, frozenset({"chat", "mentor"})),
        Tool("preference", "how the user wants you to behave from now on", {"reply_length?": "short|balanced|detailed", "rule?": "an instruction to keep", "remove_rule?": "words of a rule to drop"}, W, t_preference),
        Tool("answer_followup", "the user answered a mentor follow-up (F ref): close it and keep their reason", {"followup": "F ref", "answer": "their reason or update in short", "outcome": "done|moved|dropped|explained|snoozed"}, W, t_followup),
    ]
    return [t for t in tools if surface in t.surfaces]
