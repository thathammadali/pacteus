"""Multi-Goal Current Trajectory engine: computes aggregate + per-goal colored on-goal/dotted curves & Goal/Subgoal node graphs."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any

from sqlalchemy.orm import Session

from app.goals import service as goals_svc
from app.history import service as history_svc
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import ActivityObservation, FocusSession, Goal, Milestone, Task

# Curated dark-theme palette (zero yellow/gold)
GOAL_COLOR_PALETTE: tuple[str, ...] = (
    "#10b981",  # emerald
    "#38bdf8",  # sky
    "#a78bfa",  # violet
    "#2dd4bf",  # teal
    "#818cf8",  # indigo
    "#f472b6",  # pink
    "#22d3ee",  # cyan
    "#34d399",  # mint
)

_OFF_TRACK_LABELS = {
    "distraction",
    "off_track",
    "drift",
    "procrastination",
    "violation",
    "unaligned",
}

_ON_GOAL_LABELS = {
    "on_goal",
    "productive",
    "aligned",
    "deep_work",
    "goal_progress",
    "focused",
}


def assign_goal_colors(goals: list[Goal]) -> dict[str, str]:
    """Assign a deterministic distinct color to each goal (stable by creation order)."""
    ordered = sorted(goals, key=lambda g: (g.created_at or utc_now(), g.id))
    return {
        g.id: GOAL_COLOR_PALETTE[idx % len(GOAL_COLOR_PALETTE)]
        for idx, g in enumerate(ordered)
    }


def _classify_activity(obs: ActivityObservation) -> str:
    label = (obs.interpretation_label or "").strip().lower()
    if label in _OFF_TRACK_LABELS or any(k in label for k in ("distract", "off_track", "drift", "violat")):
        return "off_track"
    if label in _ON_GOAL_LABELS or any(k in label for k in ("on_goal", "product", "align", "focus", "goal")):
        return "on_goal"
    blob = f"{obs.application or ''} {obs.window_title or ''} {obs.content_label or ''}".lower()
    if any(k in blob for k in ("youtube", "instagram", "tiktok", "netflix", "reddit", "twitter", "gaming", "reels", "shorts")):
        return "off_track"
    return "on_goal"


def _matches_goal(obs: ActivityObservation, goal: Goal) -> bool:
    cl = (obs.content_label or "").strip()
    if cl == goal.id or cl == f"goal:{goal.id}":
        return True
    blob = f"{obs.application or ''} {obs.window_title or ''} {obs.content_label or ''}".lower()
    if goal.title.lower() in blob:
        return True
    words = [w for w in goal.title.lower().split() if len(w) >= 4]
    if words and sum(1 for w in words if w in blob) >= max(1, min(2, len(words))):
        return True
    for m in goal.milestones:
        if m.title.lower() in blob:
            return True
    return False


def _resolve_activity_goal(obs: ActivityObservation, all_goals: list[Goal]) -> Goal | None:
    cl = (obs.content_label or "").strip()
    for g in all_goals:
        if cl == g.id or cl == f"goal:{g.id}":
            return g
    for g in all_goals:
        if _matches_goal(obs, g):
            return g
    return None


def _compute_daily_series(
    *,
    days: int,
    start_date: Any,
    now: datetime,
    activities: list[ActivityObservation],
    focus_sessions: list[FocusSession],
    tasks: list[Task],
    milestones: list[tuple[Goal, Milestone]],
    all_goals: list[Goal],
    all_tasks: list[Task],
    goal_colors: dict[str, str],
    scope_goal: Goal | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    buckets: dict[str, dict[str, Any]] = {}
    for offset in range(days):
        d = start_date + timedelta(days=offset)
        ds = d.isoformat()
        buckets[ds] = {
            "date": ds,
            "label": d.strftime("%b %d"),
            "weekday": d.strftime("%a"),
            "on_goal_minutes": 0,
            "off_track_minutes": 0,
            "focus_minutes": 0,
            "tasks_completed": 0,
            "milestones_completed": 0,
            "events": [],
        }

    for obs in activities:
        dt = ensure_utc(obs.observed_at) or now
        ds = dt.date().isoformat()
        if ds not in buckets:
            continue
        alignment = _classify_activity(obs)
        mins = max(1, round((obs.duration_seconds or 0) / 60)) if (obs.duration_seconds or 0) > 0 else 15
        matched_g = scope_goal if (scope_goal and _matches_goal(obs, scope_goal)) else _resolve_activity_goal(obs, all_goals)
        if alignment == "on_goal":
            buckets[ds]["on_goal_minutes"] += mins
        else:
            buckets[ds]["off_track_minutes"] += mins
        buckets[ds]["events"].append(
            {
                "id": obs.id,
                "kind": "activity",
                "title": obs.window_title or obs.application or "Activity",
                "alignment": alignment,
                "minutes": mins,
                "source": obs.source,
                "goal_id": matched_g.id if matched_g else None,
                "goal_title": matched_g.title if matched_g else None,
                "goal_color": goal_colors.get(matched_g.id) if matched_g else None,
            }
        )

    for fs in focus_sessions:
        linked_task = next((t for t in all_tasks if t.id == fs.task_id), None) if fs.task_id else None
        if scope_goal is not None:
            if not linked_task or linked_task.goal_id != scope_goal.id:
                continue
        dt = ensure_utc(fs.started_at) or now
        ds = dt.date().isoformat()
        if ds not in buckets:
            continue
        mins = max(1, round((fs.elapsed_seconds or 0) / 60)) if (fs.elapsed_seconds or 0) > 0 else 20
        buckets[ds]["focus_minutes"] += mins
        buckets[ds]["on_goal_minutes"] += mins
        gid = linked_task.goal_id if linked_task else None
        g_obj = next((g for g in all_goals if g.id == gid), None) if gid else None
        buckets[ds]["events"].append(
            {
                "id": fs.id,
                "kind": "focus",
                "title": fs.label or "Focus Session",
                "alignment": "on_goal",
                "minutes": mins,
                "source": "focus_session",
                "goal_id": g_obj.id if g_obj else None,
                "goal_title": g_obj.title if g_obj else None,
                "goal_color": goal_colors.get(g_obj.id) if g_obj else None,
            }
        )

    for t in tasks:
        if t.status != "completed" or not t.completed_at:
            continue
        dt = ensure_utc(t.completed_at)
        if not dt:
            continue
        ds = dt.date().isoformat()
        if ds not in buckets:
            continue
        buckets[ds]["tasks_completed"] += 1
        g_obj = next((g for g in all_goals if g.id == t.goal_id), None) if t.goal_id else None
        buckets[ds]["events"].append(
            {
                "id": t.id,
                "kind": "task",
                "title": t.title,
                "alignment": "on_goal",
                "minutes": t.actual_minutes or 20,
                "source": "task",
                "goal_id": g_obj.id if g_obj else None,
                "goal_title": g_obj.title if g_obj else None,
                "goal_color": goal_colors.get(g_obj.id) if g_obj else None,
            }
        )

    for g, m in milestones:
        if m.verification_status not in {"verified_complete", "probable_complete"} or not m.completed_at:
            continue
        dt = ensure_utc(m.completed_at)
        if not dt:
            continue
        ds = dt.date().isoformat()
        if ds not in buckets:
            continue
        buckets[ds]["milestones_completed"] += 1
        buckets[ds]["events"].append(
            {
                "id": m.id,
                "kind": "subgoal",
                "title": f"{g.title}: {m.title}",
                "alignment": "on_goal",
                "minutes": 45,
                "source": "milestone",
                "goal_id": g.id,
                "goal_title": g.title,
                "goal_color": goal_colors.get(g.id),
            }
        )

    series: list[dict[str, Any]] = []
    score = 42.0
    total_on_goal_minutes = 0
    total_off_track_minutes = 0
    on_goal_days = 0
    active_days = 0

    for offset in range(days):
        ds = (start_date + timedelta(days=offset)).isoformat()
        b = buckets[ds]
        on_m = int(b["on_goal_minutes"])
        off_m = int(b["off_track_minutes"])
        t_comp = int(b["tasks_completed"])
        m_comp = int(b["milestones_completed"])

        total_on_goal_minutes += on_m
        total_off_track_minutes += off_m

        positive_signal = (on_m / 15.0) * 2.4 + (t_comp * 4.0) + (m_comp * 8.0)
        negative_signal = (off_m / 15.0) * 3.0

        if positive_signal > 0 or negative_signal > 0:
            active_days += 1

        if positive_signal > 0 and positive_signal >= negative_signal:
            status = "on_goal"
            delta = round(min(14.0, max(2.5, positive_signal - negative_signal * 0.5)), 1)
            on_goal_days += 1
            is_dotted = False
        elif negative_signal > positive_signal:
            status = "off_track"
            delta = round(-min(12.0, max(3.0, negative_signal - positive_signal * 0.4)), 1)
            is_dotted = True
        else:
            status = "idle"
            delta = -1.5 if score > 30 else 0.0
            is_dotted = True

        score = round(max(8.0, min(100.0, score + delta)), 1)
        series.append(
            {
                "date": ds,
                "label": b["label"],
                "weekday": b["weekday"],
                "score": score,
                "delta": delta,
                "status": status,
                "is_dotted": is_dotted,
                "on_goal_minutes": on_m,
                "off_track_minutes": off_m,
                "focus_minutes": int(b["focus_minutes"]),
                "tasks_completed": t_comp,
                "milestones_completed": m_comp,
                "events": b["events"][:10],
            }
        )

    streak = 0
    for idx in range(len(series) - 1, -1, -1):
        pt = series[idx]
        if pt["status"] == "on_goal":
            streak += 1
        elif idx == len(series) - 1 and pt["status"] == "idle":
            continue
        else:
            break

    alignment_rate_pct = round((on_goal_days / max(1, active_days)) * 100) if active_days > 0 else 0
    stats = {
        "current_score": series[-1]["score"] if series else 42.0,
        "momentum_streak_days": streak,
        "alignment_rate_pct": alignment_rate_pct,
        "total_on_goal_minutes": total_on_goal_minutes,
        "total_off_track_minutes": total_off_track_minutes,
    }
    return series, stats


def build_trajectory_payload(
    db: Session,
    *,
    days: int = 14,
    goal_id: str | None = None,
) -> dict[str, Any]:
    days = max(7, min(60, int(days)))
    now = utc_now()
    today_date = now.date()
    start_date = today_date - timedelta(days=days - 1)
    start_dt = datetime(start_date.year, start_date.month, start_date.day, tzinfo=timezone.utc)

    all_goals = goals_svc.list_goals(db)
    goal_colors = assign_goal_colors(all_goals)
    target_goal = next((g for g in all_goals if g.id == goal_id), None) if goal_id else None

    all_tasks = db.query(Task).all()
    open_tasks = [t for t in all_tasks if t.status in {"open", "in_progress"}]
    completed_tasks = [t for t in all_tasks if t.status == "completed"]

    activities = (
        db.query(ActivityObservation)
        .filter(ActivityObservation.observed_at >= start_dt)
        .order_by(ActivityObservation.observed_at.asc())
        .all()
    )
    focus_sessions = (
        db.query(FocusSession)
        .filter(FocusSession.started_at >= start_dt)
        .order_by(FocusSession.started_at.asc())
        .all()
    )

    all_milestones: list[tuple[Goal, Milestone]] = [(g, m) for g in all_goals for m in g.milestones]

    # 1. Aggregate series across all goals/activities
    aggregate_series, aggregate_stats = _compute_daily_series(
        days=days,
        start_date=start_date,
        now=now,
        activities=activities,
        focus_sessions=focus_sessions,
        tasks=all_tasks,
        milestones=all_milestones,
        all_goals=all_goals,
        all_tasks=all_tasks,
        goal_colors=goal_colors,
        scope_goal=None,
    )

    # 2. Per-goal individual colored trajectory series
    goal_series_map: dict[str, list[dict[str, Any]]] = {}
    goal_nodes: list[dict[str, Any]] = []
    total_subgoals = 0
    verified_subgoals = 0

    for g in all_goals:
        color = goal_colors[g.id]
        g_acts = [a for a in activities if _matches_goal(a, g)]
        g_tasks = [t for t in all_tasks if t.goal_id == g.id]
        g_ms = [(g, m) for m in g.milestones]

        g_series, g_stats = _compute_daily_series(
            days=days,
            start_date=start_date,
            now=now,
            activities=g_acts,
            focus_sessions=focus_sessions,
            tasks=g_tasks,
            milestones=g_ms,
            all_goals=all_goals,
            all_tasks=all_tasks,
            goal_colors=goal_colors,
            scope_goal=g,
        )
        goal_series_map[g.id] = g_series

        traj = goals_svc.get_goal_trajectory(db, g.id)
        sorted_ms = sorted(g.milestones, key=lambda m: (m.order_index, m.created_at))
        subgoals = [
            {
                "id": m.id,
                "title": m.title,
                "verification_status": m.verification_status,
                "order_index": m.order_index,
                "due_at": m.due_at.isoformat() if m.due_at else None,
                "completed_at": m.completed_at.isoformat() if m.completed_at else None,
            }
            for m in sorted_ms
        ]
        total_subgoals += len(subgoals)
        verified_subgoals += sum(1 for m in sorted_ms if m.verification_status == "verified_complete")

        goal_nodes.append(
            {
                "id": g.id,
                "title": g.title,
                "color": color,
                "description": g.description,
                "motivation": g.motivation,
                "kind": g.kind,
                "status": g.status,
                "target_phrase": g.target_phrase,
                "progress_percent": int(g.progress_percent or 0),
                "direction": traj["direction"],
                "current_score": g_stats["current_score"],
                "momentum_streak_days": g_stats["momentum_streak_days"],
                "alignment_score": g_stats["alignment_rate_pct"],
                "on_goal_minutes": g_stats["total_on_goal_minutes"],
                "off_track_minutes": g_stats["total_off_track_minutes"],
                "tasks_open": traj["tasks_open"],
                "tasks_completed": traj["tasks_completed"],
                "subgoals": subgoals,
            }
        )

    # Active display series & stats (individual if goal_id requested, else aggregate)
    if target_goal is not None and target_goal.id in goal_series_map:
        active_series = goal_series_map[target_goal.id]
        g_node = next((gn for gn in goal_nodes if gn["id"] == target_goal.id), None)
        active_stats = {
            "current_score": g_node["current_score"] if g_node else 42.0,
            "momentum_streak_days": g_node["momentum_streak_days"] if g_node else 0,
            "alignment_rate_pct": g_node["alignment_score"] if g_node else 0,
            "total_on_goal_minutes": g_node["on_goal_minutes"] if g_node else 0,
            "total_off_track_minutes": g_node["off_track_minutes"] if g_node else 0,
        }
    else:
        active_series = aggregate_series
        active_stats = aggregate_stats

    has_data = bool(all_goals or activities or focus_sessions or completed_tasks)
    streak = active_stats["momentum_streak_days"]
    align_pct = active_stats["alignment_rate_pct"]
    if not has_data:
        note = "No goals or activity logged yet. Add a goal or tell Pacteus in chat what you worked on."
    elif streak >= 3:
        note = f"Strong upward trajectory ({streak}-day on-goal streak)."
    elif align_pct >= 60:
        note = f"Generally on-goal ({align_pct}% alignment), with occasional dotted drift periods."
    else:
        note = "Trajectory shows dotted drift segments. Log aligned actions or chat your progress to climb."

    return {
        "days": days,
        "selected_goal_id": target_goal.id if target_goal else None,
        "series": active_series,
        "aggregate_series": aggregate_series,
        "goal_series": goal_series_map,
        "goals": goal_nodes,
        "summary": {
            **active_stats,
            "verified_subgoals": verified_subgoals,
            "total_subgoals": total_subgoals,
            "has_data": has_data,
        },
        "open_task_count": len(open_tasks),
        "completed_task_count": len(completed_tasks),
        "note": note,
    }


def record_trajectory_pulse(
    db: Session,
    *,
    title: str,
    alignment: str = "on_goal",
    duration_minutes: int = 30,
    goal_id: str | None = None,
) -> ActivityObservation:
    clean_align = "off_track" if alignment in {"off_track", "distraction", "drift"} else "on_goal"
    app_name = "Pacteus Goal Action" if clean_align == "on_goal" else "Distraction / Drift"
    content_label = goal_id
    if goal_id:
        goal = db.query(Goal).filter(Goal.id == goal_id).first()
        if goal:
            app_name = goal.title[:140]
            content_label = goal.id
    obs = history_svc.record_activity(
        db,
        source="manual",
        application=app_name,
        window_title=title.strip()[:250],
        content_label=content_label,
        duration_seconds=max(60, int(duration_minutes) * 60),
        interpretation_label=clean_align,
        provenance="user_report",
    )
    return obs
