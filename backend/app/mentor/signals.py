"""What a mentor would notice, worked out from the records without a model.

Each `Signal` is one thing worth raising: an empty slate for too long, a task that keeps slipping, a core nobody has worked
on, all effort going to one core while the rest are untouched, a goal gone quiet, a decision whose outcome was never written
down, or real progress worth naming. The engine (engine.py) picks which ones to raise, how firmly, and has the model write it.
"""
from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import CoreAssessment, CoreDefinition, DecisionRecord, Goal, Intervention, Task

OPEN = ("open", "in_progress", "renegotiated")


@dataclass
class Signal:
    key: str  # stable id: the same situation keeps the same key, so repeats escalate instead of piling up
    kind: str
    priority: float  # 0..100
    facts: str  # what the model is told, plain
    ask: str  # what a mentor wants to find out
    record: dict[str, Any] = field(default_factory=dict)  # {"type": "task", "id": …} for the chat link
    praise: bool = False


@dataclass
class Snapshot:
    now: datetime
    open_tasks: int = 0
    overdue: int = 0
    done_7d: int = 0
    done_30d: int = 0
    created_7d: int = 0
    last_done_days: int | None = None
    last_created_days: int | None = None
    cores: list[dict[str, Any]] = field(default_factory=list)
    stale_goals: list[str] = field(default_factory=list)
    open_followups: list[str] = field(default_factory=list)

    def describe(self) -> str:
        lines = [
            f"Open tasks: {self.open_tasks} ({self.overdue} overdue). Done in the last 7 days: {self.done_7d}; last 30 days: {self.done_30d}. Created in 7 days: {self.created_7d}.",
        ]
        if self.last_done_days is not None:
            lines.append(f"Last task finished {self.last_done_days} day(s) ago.")
        if self.cores:
            lines.append("Cores: " + "; ".join(
                f"{c['slug']} {c['score']:+.0f}" + (f" ({c['trend']:+.0f}/14d)" if c["trend"] else "") + (f", quiet {c['quiet_days']}d" if c["quiet_days"] is not None and c["quiet_days"] >= 7 else "")
                for c in self.cores))
        if self.stale_goals:
            lines.append("Goals gone quiet: " + "; ".join(self.stale_goals))
        if self.open_followups:
            lines.append("Unanswered follow-ups: " + "; ".join(self.open_followups))
        return "\n".join(lines)


def _days(now: datetime, dt: datetime | None) -> int | None:
    d = ensure_utc(dt)
    return None if d is None else max(0, (now - d).days)


def snapshot(db: Session, *, now: datetime | None = None) -> Snapshot:
    now = now or utc_now()
    tasks = db.query(Task).all()
    open_t = [t for t in tasks if t.status in OPEN]
    done = [t for t in tasks if t.status == "completed"]
    s = Snapshot(now=now, open_tasks=len(open_t))
    s.overdue = sum(1 for t in open_t if t.due_at and ensure_utc(t.due_at) < now)
    done_at = [ensure_utc(t.completed_at or t.updated_at) for t in done]
    s.done_7d = sum(1 for d in done_at if d and d >= now - timedelta(days=7))
    s.done_30d = sum(1 for d in done_at if d and d >= now - timedelta(days=30))
    s.created_7d = sum(1 for t in tasks if ensure_utc(t.created_at) and ensure_utc(t.created_at) >= now - timedelta(days=7))
    if done_at:
        s.last_done_days = _days(now, max(d for d in done_at if d))
    if tasks:
        s.last_created_days = _days(now, max(ensure_utc(t.created_at) for t in tasks))
    for c in db.query(CoreDefinition).all():
        rows = (db.query(CoreAssessment).filter(CoreAssessment.core_slug == c.slug).order_by(CoreAssessment.assessed_at.desc()).limit(40).all())
        latest = rows[0] if rows else None
        old = next((r for r in rows if ensure_utc(r.assessed_at) <= now - timedelta(days=14)), None)
        real = [r for r in rows if (r.event_source or "") not in ("legacy_backfill", "legacy_unscored", "onboarding")]
        s.cores.append({
            "slug": c.slug, "name": c.name, "score": float(latest.score) if latest else 0.0,
            "trend": (float(latest.score) - float(old.score)) if (latest and old) else 0.0,
            "quiet_days": _days(now, real[0].assessed_at) if real else None,
            "events_14d": sum(1 for r in real if ensure_utc(r.assessed_at) >= now - timedelta(days=14)),
        })
    for g in db.query(Goal).filter(Goal.status == "active").all():
        q = _days(now, g.updated_at) or 0
        if q >= 10:
            s.stale_goals.append(f"{g.title} ({q}d, {g.progress_percent}%)")
    for iv in (db.query(Intervention).filter(Intervention.category == "mentor", Intervention.lifecycle_state.in_(["active", "updated", "pending"]))
               .order_by(Intervention.created_at.desc()).limit(5)):
        s.open_followups.append(iv.message[:100])
    return s


def detect(db: Session, *, now: datetime | None = None) -> tuple[Snapshot, list[Signal]]:
    now = now or utc_now()
    snap = snapshot(db, now=now)
    out: list[Signal] = []
    tasks = db.query(Task).all()
    open_t = [t for t in tasks if t.status in OPEN]

    # -- the slate -----------------------------------------------------------------------------------------------
    if not open_t and (snap.last_created_days is None or snap.last_created_days >= 3):
        quiet = snap.last_created_days
        out.append(Signal("slate:empty", "empty_slate", 55,
                          f"No open tasks at all, and nothing new added for {quiet if quiet is not None else 'a long time (never)'} days.",
                          "Why is the slate empty: rest on purpose, things not being written down, or drifting? What is actually on their plate?"))
    elif open_t and snap.done_7d == 0 and (snap.last_done_days is None or snap.last_done_days >= 5):
        oldest = max(_days(now, t.created_at) or 0 for t in open_t)
        if oldest >= 5:  # a list that is days old with nothing done, not a list made this morning
            since = f"for {snap.last_done_days} days" if snap.last_done_days is not None else "since they started using Pacteus"
            out.append(Signal("slate:stalled", "stalled", 60,
                              f"{len(open_t)} open task(s), the oldest {oldest} days old, and nothing finished {since}.",
                              "What is in the way of finishing anything? Is the list still real?"))

    # -- tasks that slip -----------------------------------------------------------------------------------------
    for t in open_t:
        due = ensure_utc(t.due_at)
        if due is not None and due < now - timedelta(hours=24):
            late = (now - due).days
            out.append(Signal(f"task:overdue:{t.id}", "overdue", min(95, 50 + 6 * late + (10 if t.is_important else 0) + (10 if t.counterparty else 0)),
                              f"Task '{t.title}' was due {late} day(s) ago and is still {t.status}." + (f" It was promised to {t.counterparty}." if t.counterparty else "")
                              + (" Marked important." if t.is_important else "") + (" It has been renegotiated before." if t.status == "renegotiated" else ""),
                              "Why is it late, and what now: do it, move it to a real date, hand it off, or drop it?",
                              {"type": "task", "id": t.id}))
        elif due is None:
            age = _days(now, t.created_at) or 0
            if age >= 14 and t.status != "in_progress":
                out.append(Signal(f"task:old:{t.id}", "lingering", 30 + min(25, age // 3),
                                  f"Task '{t.title}' has been open {age} days with no due date and no progress.",
                                  "Does this still matter? If so, when will it happen; if not, drop it.", {"type": "task", "id": t.id}))

    # -- cores -----------------------------------------------------------------------------------------------------
    events = Counter({c["slug"]: c["events_14d"] for c in snap.cores})
    total = sum(events.values())
    if total >= 4:
        top, n = events.most_common(1)[0]
        idle = [c["slug"] for c in snap.cores if c["events_14d"] == 0]
        if n / total >= 0.6 and len(idle) >= 3:
            out.append(Signal(f"cores:imbalance:{top}", "imbalance", 50,
                              f"In the last 14 days {n} of {total} core events were about {top}; {', '.join(idle)} had none.",
                              f"What changed that everything goes into {top}? Is the rest being neglected on purpose?"))
    neglected = [c for c in snap.cores if (c["quiet_days"] is not None and c["quiet_days"] >= 14) or (c["quiet_days"] is None and snap.done_30d + total > 0)]
    if len(neglected) >= 3:
        names = ", ".join(f"{c['name']} ({c['score']:+.0f})" for c in neglected)
        out.append(Signal("cores:neglected:many", "neglected_cores", 45,
                          f"{len(neglected)} cores have had no evidence for two weeks or more: {names}.",
                          "Which of these matters most right now, and why have they been left alone?"))
    else:
        for c in neglected:
            q = c["quiet_days"]
            out.append(Signal(f"core:neglected:{c['slug']}", "neglected_core", 35 + min(25, (q or 30) // 2),
                              f"Core '{c['name']}' ({c['score']:+.0f}) has had no evidence for {q if q is not None else 'ever (no evidence yet)'} days.",
                              f"Why has {c['name']} been left alone? One small thing that would count for it this week?"))
    for c in snap.cores:
        if c["trend"] <= -10:
            out.append(Signal(f"core:falling:{c['slug']}", "falling_core", 65,
                              f"Core '{c['name']}' fell {c['trend']:+.0f} in 14 days to {c['score']:+.0f}.",
                              "What happened, and what would turn it around?"))
        elif c["trend"] >= 10:
            out.append(Signal(f"core:rising:{c['slug']}", "rising_core", 25,
                              f"Core '{c['name']}' rose {c['trend']:+.0f} in 14 days to {c['score']:+.0f}.",
                              "Name what they did right, briefly.", praise=True))

    # -- goals -------------------------------------------------------------------------------------------------------
    for g in db.query(Goal).filter(Goal.status == "active").all():
        quiet = _days(now, g.updated_at) or 0
        target = ensure_utc(g.target_date)
        if target is not None and now < target <= now + timedelta(days=7) and (g.progress_percent or 0) < 60:
            out.append(Signal(f"goal:deadline:{g.id}", "goal_at_risk", 70,
                              f"Goal '{g.title}' is due in {(target - now).days} day(s) and is {g.progress_percent}% done.",
                              "Is it still reachable? What has to happen this week, or should the target move?", {"type": "goal", "id": g.id}))
        elif quiet >= 10:
            out.append(Signal(f"goal:stale:{g.id}", "stale_goal", 40 + min(20, quiet // 2),
                              f"Goal '{g.title}' ({g.progress_percent}%) has had no progress for {quiet} days.",
                              "Is this goal still alive? What is the next concrete step, or should it be paused?", {"type": "goal", "id": g.id}))

    # -- decisions without an outcome -----------------------------------------------------------------------------
    for d in db.query(DecisionRecord).filter(DecisionRecord.actual_outcome.is_(None)).all():
        age = _days(now, d.decided_at) or 0
        if 30 <= age <= 120:
            out.append(Signal(f"decision:outcome:{d.id}", "decision_review", 30,
                              f"Decision '{d.title}' was made {age} days ago; the outcome was never written down.",
                              "How did it turn out, and what would they do differently?", {"type": "decision", "id": d.id}))

    # -- progress worth naming -------------------------------------------------------------------------------------
    if snap.done_7d >= 5:
        out.append(Signal(f"praise:week:{now.date().isocalendar()[1]}", "momentum", 20,
                          f"{snap.done_7d} tasks finished in the last 7 days.", "Acknowledge it in one line; ask what made it work.", praise=True))

    out.sort(key=lambda s: -s.priority)
    return snap, out
