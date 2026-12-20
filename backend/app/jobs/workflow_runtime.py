"""Durable workflow runtime with idempotent replay, restart recovery, and Temporal adapter boundary (TRD §3.4, §7.3)."""
from __future__ import annotations

from datetime import datetime, timedelta
import re
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy.orm import Session

from app.application.time_context import format_local_day_time, format_relative_datetime, resolve_user_tz
from app.balance import service as balance_svc
from app.chat import service as chat_svc
from app.config import settings as app_cfg
from app.finance import service as finance_svc
from app.identity import service as identity_svc
from app.infrastructure.db import ensure_utc, new_id, utc_now
from app.infrastructure.models import (
    CoreAssessment,
    CoreAssessmentEvidence,
    EvidenceRecord,
    Goal,
    Milestone,
    Opportunity,
    Task,
    WorkflowRecord,
)
from app.infrastructure.telemetry import get_or_create_settings, record_telemetry
from app.integrations.os.app_controller import request_graceful_close
from app.interventions import service as intervention_svc
from app.interventions.pipeline import is_in_quiet_hours
from app.permissions import service as permissions_svc
from app.reminders import service as reminders_svc


def _mark_key_done(wf: WorkflowRecord, key: str) -> bool:
    """Return True if key is newly recorded; False if already completed (idempotent guard)."""
    keys = list(wf.completed_idempotency_keys or [])
    if key in keys:
        return False
    keys.append(key)
    wf.completed_idempotency_keys = keys
    return True


_HEALTH_NUTRITION_RE = re.compile(
    r"\b(?:weight|eat|eating|food|meals?|snacks?|calories?|diet|nutrition|kg|hydration|water)\b",
    re.IGNORECASE,
)
_HEALTH_ACUTE_FATIGUE_RE = re.compile(
    r"\b(?:insomnia|exhausted|burnout|fever|sick|migraine)\b",
    re.IGNORECASE,
)
_HEALTH_FATIGUE_RE = re.compile(
    r"\b(?:fatigue|sleep|exhausted|burnout|strain|tired|sleepy)\b",
    re.IGNORECASE,
)


def _build_health_checkin_message(db: Session, latest_health: CoreAssessment) -> str:
    """Craft a calm, hourly, context-aware health nudge instead of alarmist fatigue copy."""
    active_goals = db.query(Goal).filter(Goal.status == "active").all()
    goal_blob = " ".join(f"{g.title} {g.description or ''}" for g in active_goals)
    blob = f"{latest_health.summary or ''} {goal_blob}"
    if _HEALTH_NUTRITION_RE.search(blob) and not _HEALTH_ACUTE_FATIGUE_RE.search(blob):
        return "Hourly health reminder: take a quick moment to grab a snack, have some food, or drink some water."
    if _HEALTH_FATIGUE_RE.search(blob):
        return "Hourly health check-in: take a short breather, hydrate, and pace your workload."
    return "Hourly health check-in: quick reminder to drink some water, grab a light snack if you haven't eaten recently, and stretch."


def generate_daily_greeting(db: Session, now_utc: datetime | None = None) -> dict[str, Any]:
    """PRD §8.1: Identify local time, greet appropriately, retrieve commitments/deadlines/unfinished work/risks."""
    now = ensure_utc(now_utc) or utc_now()
    profile = identity_svc.get_or_create_profile(db)
    clean_tz, tz = resolve_user_tz(profile.timezone or app_cfg.default_timezone)
    local_dt = now.astimezone(tz)
    hour = local_dt.hour
    if 5 <= hour < 12:
        salutation = "Good morning"
    elif 12 <= hour < 17:
        salutation = "Good afternoon"
    elif 17 <= hour < 22:
        salutation = "Good evening"
    else:
        salutation = "Hello"

    today_date = local_dt.date()
    tomorrow_date = today_date + timedelta(days=1)

    open_tasks = (
        db.query(Task)
        .filter(Task.status.in_(["open", "in_progress", "renegotiated"]))
        .order_by(Task.due_at.asc().nulls_last())
        .all()
    )
    due_soon = []
    due_today = []
    due_tomorrow = []
    overdue = []
    for t in open_tasks:
        if t.due_at is not None:
            due = ensure_utc(t.due_at)
            assert due is not None
            due_local = due.astimezone(tz)
            entry = {
                "id": t.id,
                "title": t.title,
                "kind": t.kind,
                "due_at": due.isoformat(),
                "due_local": format_relative_datetime(due, now, clean_tz),
            }
            if due < now:
                overdue.append(entry)
            else:
                if due <= now + timedelta(hours=24):
                    due_soon.append(entry)
                if due_local.date() == today_date:
                    due_today.append(entry)
                elif due_local.date() == tomorrow_date:
                    due_tomorrow.append(entry)

    sched_rems = [
        r
        for r in reminders_svc.list_reminders(db, status="scheduled")
        if r.remind_at is not None
    ]
    today_rems = [
        r
        for r in sched_rems
        if (ensure_utc(r.remind_at) or now).astimezone(tz).date() == today_date
    ]
    rem_summaries = [
        {
            "id": r.id,
            "title": r.title,
            "remind_at": (ensure_utc(r.remind_at) or now).isoformat(),
            "local_time": format_local_day_time(r.remind_at, now, clean_tz),
        }
        for r in today_rems[:5]
    ]

    commitments = [
        {"id": t.id, "title": t.title, "counterparty": t.counterparty, "due_at": t.due_at.isoformat() if t.due_at else None}
        for t in open_tasks
        if t.kind == "commitment"
    ]
    risks: list[str] = []
    if overdue:
        risks.append(f"{len(overdue)} overdue item(s) need renegotiation or completion.")
    if len(due_soon) >= 4:
        risks.append(f"{len(due_soon)} deadlines fall within the next 24 hours; consider rebalancing.")

    cross_chat_items = chat_svc.build_cross_chat_context(db, limit_conversations=4)
    cross_chat_highlights: list[dict[str, Any]] = []
    for item in cross_chat_items:
        for sig in item.get("signals", [])[-1:]:
            cross_chat_highlights.append(
                {
                    "conversation_id": item["conversation_id"],
                    "kind": item["kind"],
                    "label": item["label"],
                    "title": item["title"],
                    "signal_type": sig.get("signal_type"),
                    "summary": sig.get("summary"),
                }
            )

    raw_name = (profile.name or "").strip()
    display_name = "" if raw_name in {"", "User", "Pacteus User"} else raw_name
    salutation_prefix = f"{salutation}, {display_name}." if display_name else f"{salutation}."

    if not open_tasks and not commitments and not due_soon and not overdue and not today_rems:
        greeting_text = f"{salutation_prefix} Your slate is clear for today — no open tasks or upcoming deadlines."
        if cross_chat_highlights:
            top_hl = cross_chat_highlights[0]
            greeting_text += f" From {top_hl['label']}: {str(top_hl.get('summary') or '')[:90]}."
        greeting_text += " What would you like to focus on today?"
    else:
        detail_parts: list[str] = []
        if overdue:
            top_od = ", ".join(f"`Task > {x['title']}`" for x in overdue[:2])
            detail_parts.append(f"{len(overdue)} overdue ({top_od})")
        if due_today:
            top_td = ", ".join(f"`Task > {x['title']}` ({x['due_local']})" for x in due_today[:2])
            detail_parts.append(f"{len(due_today)} due today ({top_td})")
        if due_tomorrow:
            top_tm = ", ".join(f"`Task > {x['title']}`" for x in due_tomorrow[:2])
            detail_parts.append(f"{len(due_tomorrow)} due tomorrow ({top_tm})")
        if today_rems:
            r0 = today_rems[0]
            r0_time = format_local_day_time(r0.remind_at, now, clean_tz)
            detail_parts.append(f"{len(today_rems)} reminder(s) today (next: `{r0.title}` {r0_time})")

        if detail_parts:
            greeting_text = f"{salutation_prefix} Schedule: " + "; ".join(detail_parts) + "."
        else:
            greeting_text = (
                f"{salutation_prefix} You have {len(open_tasks)} open task(s) and "
                f"{len(commitments)} active commitment(s)."
            )
        if cross_chat_highlights:
            top_hl = cross_chat_highlights[0]
            greeting_text += f" From {top_hl['label']}: {str(top_hl.get('summary') or '')[:80]}."
        greeting_text += " Would you like to review today's plan?"

    st = get_or_create_settings(db)
    today_str = local_dt.date().isoformat()
    is_first_today = st.daily_greeting_last_date != today_str
    st.daily_greeting_last_date = today_str
    db.flush()

    return {
        "local_time": local_dt.isoformat(),
        "local_date": today_str,
        "first_login_today": is_first_today,
        "greeting": greeting_text,
        "due_within_24h": due_soon,
        "due_today": due_today,
        "due_tomorrow": due_tomorrow,
        "overdue": overdue,
        "reminders_today": rem_summaries,
        "active_commitments": commitments[:10],
        "risks": risks,
        "cross_chat_highlights": cross_chat_highlights,
    }


def start_workflow(
    db: Session,
    *,
    workflow_type: str,
    workflow_id: str | None = None,
    record_refs: dict[str, Any] | None = None,
    state_data: dict[str, Any] | None = None,
    timeout_minutes: int | None = None,
) -> WorkflowRecord:
    wf_id = workflow_id or f"{workflow_type}:{new_id()}"
    existing = db.query(WorkflowRecord).filter(WorkflowRecord.workflow_id == wf_id).first()
    if existing is not None:
        return existing

    now = utc_now()
    wf = WorkflowRecord(
        workflow_id=wf_id,
        workflow_type=workflow_type,
        status="running",
        current_step="init",
        record_refs=record_refs or {},
        state_data=state_data or {},
        timeout_at=(now + timedelta(minutes=timeout_minutes)) if timeout_minutes else None,
    )
    db.add(wf)
    db.flush()
    advance_workflow(db, wf)
    return wf


def _deadline_already_told(db: Session, task_id: str, stage: str) -> bool:
    """A reminder for this task at this stage (approaching / overdue) exists already, answered or not, for the current due
    date: say nothing more. Moving the due date makes a fresh reminder possible."""
    from app.infrastructure.models import Intervention

    task = db.get(Task, task_id)
    due = ensure_utc(task.due_at).isoformat() if task is not None and task.due_at is not None else None
    rows = (db.query(Intervention).filter(Intervention.category == "deadline", Intervention.dedupe_key == f"deadline:{task_id}")
            .order_by(Intervention.created_at.desc()).limit(5).all())
    for iv in rows:
        sc = iv.source_context or {}
        if sc.get("stage") == stage and sc.get("due_at") == due:
            return True
    return False


def _retire_duplicate_deadline_cards(db: Session, task_id: str) -> None:
    """Older versions made a new card every half hour. Close those copies when the single card takes over."""
    from app.infrastructure.models import Intervention

    for iv in db.query(Intervention).filter(Intervention.category == "deadline", Intervention.dedupe_key.is_(None),
                                            Intervention.lifecycle_state.in_(["active", "updated", "pending"])).all():
        if (iv.source_context or {}).get("record_id") == task_id:
            iv.lifecycle_state, iv.resolution_reason, iv.resolved_at = "resolved", "superseded", utc_now()


def _mentor_on(db: Session) -> bool:
    from app.agent.core import settings as agent_settings

    if (app_cfg.chat_engine or "agent").lower() != "agent":
        return False  # the legacy pipeline keeps its legacy check-ins
    return bool(agent_settings.load(db)["mentor"].get("enabled", True))


def advance_workflow(db: Session, wf: WorkflowRecord, *, now_utc: datetime | None = None) -> WorkflowRecord:
    """Execute next durable workflow step idempotently; safe to replay after crash/restart."""
    now = now_utc or utc_now()
    if wf.status in {"completed", "cancelled", "compensated", "failed"}:
        return wf

    if wf.timeout_at is not None and (ensure_utc(wf.timeout_at) or now) <= now:
        wf.status = "cancelled"
        wf.last_error = "Workflow timed out waiting for signal or timer"
        db.flush()
        return wf

    try:
        if wf.workflow_type == "daily_greeting":
            step_key = f"daily_greeting:{wf.workflow_id}"
            if _mark_key_done(wf, step_key):
                daily_conv = chat_svc.get_daily_conversation(db)
                tz_name = identity_svc.get_or_create_profile(db).timezone or app_cfg.default_timezone
                greeting = generate_daily_greeting(db, now_utc=now)
                wf.state_data = {**wf.state_data, "result": greeting}
                already_posted = chat_svc.has_daily_greeting_for_date(
                    db, daily_conv.id, greeting["local_date"], tz_name
                )
                if (not already_posted) or bool(wf.state_data.get("force_deliver")):
                    intervention_svc.create_intervention(
                        db,
                        category="daily_greeting",
                        level=1,
                        urgency="low",
                        message=greeting["greeting"],
                        explanation=f"Daily greeting for {greeting['local_date']}",
                        cooldown_key=f"daily_greeting:{greeting['local_date']}",
                        source_context={
                            "reason": "daily_greeting",
                            "local_date": greeting["local_date"],
                            "highlights": greeting.get("cross_chat_highlights", []),
                        },
                        max_chars=500,
                    )
            wf.current_step = "done"
            wf.status = "completed"

        elif wf.workflow_type == "deadline_monitor":
            profile = identity_svc.get_or_create_profile(db)
            clean_tz, tz = resolve_user_tz(profile.timezone or app_cfg.default_timezone)
            now_aware = ensure_utc(now) or utc_now()
            local_date = now_aware.astimezone(tz).date().isoformat()
            open_tasks = db.query(Task).filter(Task.status.in_(["open", "in_progress", "renegotiated"])).all()
            reminded = []
            for t in open_tasks:
                if t.due_at is None:
                    continue
                due = ensure_utc(t.due_at)
                assert due is not None
                hours_left = (due - now_aware).total_seconds() / 3600.0
                if 0 <= hours_left <= 24:
                    if _deadline_already_told(db, t.id, "approaching"):
                        continue
                    rel_due = format_relative_datetime(due, now_aware, clean_tz)
                    src_ctx = chat_svc.resolve_source_context_from_message(
                        db, t.source_message_id, record_type="task", record_id=t.id, reason=f"Deadline {rel_due}",
                    )
                    src_note = f" (from {src_ctx['source_conversation_label']})" if src_ctx.get("source_conversation_label") else ""
                    cp_note = f" with {t.counterparty}" if t.counterparty else ""
                    # one reminder per task and stage, updated in place: no new card every half hour
                    _retire_duplicate_deadline_cards(db, t.id)
                    intervention_svc.upsert_intervention(
                        db,
                        dedupe_key=f"deadline:{t.id}",
                        category="deadline",
                        level=2,
                        urgency="medium" if hours_left > 6 else "high",
                        message=f"Deadline approaching: `Task > {t.title}`{cp_note} is due {rel_due}{src_note}.",
                        explanation=f"Deadline {rel_due}",
                        cooldown_key=f"deadline:{t.id}:{local_date}",
                        urgent_bypass=(hours_left <= 4),
                        deadline_hours_left=hours_left,
                        source_context={**src_ctx, "stage": "approaching", "due_at": due.isoformat()},
                    )
                    reminded.append(t.id)
                elif -24 <= hours_left < 0:
                    if _deadline_already_told(db, t.id, "overdue"):
                        continue
                    rel_due = format_relative_datetime(due, now_aware, clean_tz, past_label="OVERDUE")
                    src_ctx = chat_svc.resolve_source_context_from_message(
                        db, t.source_message_id, record_type="task", record_id=t.id, reason=f"Task {rel_due}",
                    )
                    src_note = f" (from {src_ctx['source_conversation_label']})" if src_ctx.get("source_conversation_label") else ""
                    cp_note = f" with {t.counterparty}" if t.counterparty else ""
                    # the same card as the "approaching" one, now saying it is overdue
                    _retire_duplicate_deadline_cards(db, t.id)
                    intervention_svc.upsert_intervention(
                        db,
                        dedupe_key=f"deadline:{t.id}",
                        category="deadline",
                        level=2,
                        urgency="high",
                        message=f"Overdue task: `Task > {t.title}`{cp_note} — {rel_due}{src_note}. Complete or reschedule it?",
                        explanation=f"Overdue {rel_due}",
                        cooldown_key=f"deadline_overdue:{t.id}:{local_date}",
                        urgent_bypass=True,
                        source_context={**src_ctx, "stage": "overdue", "due_at": due.isoformat()},
                    )
                    reminded.append(t.id)
            wf.state_data = {**wf.state_data, "reminded_task_ids": reminded}
            wf.current_step = "done"
            wf.status = "completed"

        elif wf.workflow_type == "proactive_checkin" and _mentor_on(db):
            # The mentor (app/mentor) replaces these fixed-text check-ins with follow-ups written from the situation.
            wf.current_step = "done"
            wf.status = "completed"

        elif wf.workflow_type == "proactive_checkin":
            st = get_or_create_settings(db)
            profile = identity_svc.get_or_create_profile(db)
            tz_name = profile.timezone or app_cfg.default_timezone
            quiet_active = is_in_quiet_hours(now, st.quiet_hours_start, st.quiet_hours_end, tz_name)
            delivered_categories: list[str] = []

            # 1. Goal & priority reminders
            active_goals = db.query(Goal).filter(Goal.status == "active").all()
            for g in active_goals:
                target_dt = ensure_utc(g.target_date)
                is_due_soon = target_dt is not None and 0 <= (target_dt - now).total_seconds() <= 72 * 3600
                stale_days = (now - (ensure_utc(g.updated_at) or now)).days
                has_open_ms = (
                    db.query(Milestone)
                    .filter(Milestone.goal_id == g.id, Milestone.verification_status != "verified_complete")
                    .first()
                    is not None
                )
                if is_due_soon or (stale_days >= 7 and has_open_ms):
                    key = f"goal_priority:{g.id}:{now.date().isoformat()}"
                    if _mark_key_done(wf, key):
                        src_ctx = chat_svc.resolve_source_context_from_message(
                            db,
                            None,
                            record_type="goal",
                            record_id=g.id,
                            reason="Goal target approaching" if is_due_soon else "Active goal needs milestone check-in",
                        )
                        msg_txt = (
                            f"Goal reminder: '{g.title}' target date is approaching — ready to review your next milestone?"
                            if is_due_soon
                            else f"Priority check-in: '{g.title}' hasn't had progress logged in {stale_days}d. Want to pick a next step?"
                        )
                        intervention_svc.create_intervention(
                            db,
                            category="goal_priority",
                            level=1,
                            urgency="medium" if is_due_soon else "low",
                            message=msg_txt,
                            explanation=src_ctx.get("reason", "Goal priority check-in"),
                            cooldown_key=f"goal_priority:{g.id}",
                            same_event=True,
                            quiet_hours=quiet_active,
                            source_context=src_ctx,
                        )
                        delivered_categories.append("goal_priority")
                        break

            # 2. Health & recovery reminders (calm hourly nudge, non-blocking)
            clean_tz, tz = resolve_user_tz(tz_name)
            local_date = (ensure_utc(now) or utc_now()).astimezone(tz).date().isoformat()
            latest_health = (
                db.query(CoreAssessment)
                .filter(CoreAssessment.core_slug == "health")
                .order_by(CoreAssessment.assessed_at.desc())
                .first()
            )
            if latest_health is not None and latest_health.qualitative_state == "needs_attention":
                assessed_at = ensure_utc(latest_health.assessed_at) or now
                if (now - assessed_at).days <= 7:
                    key = f"health_recovery:{latest_health.id}:{local_date}"
                    if _mark_key_done(wf, key):
                        ev_link = (
                            db.query(CoreAssessmentEvidence)
                            .filter(CoreAssessmentEvidence.assessment_id == latest_health.id)
                            .first()
                        )
                        ev_rec = (
                            db.query(EvidenceRecord).filter(EvidenceRecord.id == ev_link.evidence_id).first()
                            if ev_link is not None
                            else None
                        )
                        src_ctx = chat_svc.resolve_source_context_from_message(
                            db,
                            ev_rec.source_record_id if ev_rec else None,
                            record_type="core_assessment",
                            record_id=latest_health.id,
                            reason="Hourly Health Core check-in",
                        )
                        health_msg = _build_health_checkin_message(db, latest_health)
                        intervention_svc.create_intervention(
                            db,
                            category="health_recovery",
                            level=1,
                            urgency="low",
                            message=health_msg,
                            explanation="Hourly gentle health & nourishment reminder",
                            cooldown_key="health_recovery:checkin",
                            cooldown_minutes=55,
                            requires_response=False,
                            same_event=True,
                            quiet_hours=quiet_active,
                            source_context=src_ctx,
                        )
                        delivered_categories.append("health_recovery")

            # 3. Relationship-related reminders (people commitments)
            open_commitments = (
                db.query(Task)
                .filter(Task.kind == "commitment", Task.status.in_(["open", "in_progress", "renegotiated"]))
                .all()
            )
            for c in open_commitments:
                if not (c.counterparty or c.person_id) or c.due_at is None:
                    continue
                due = ensure_utc(c.due_at)
                assert due is not None
                hours_left = (due - now).total_seconds() / 3600.0
                if hours_left <= 24:
                    key = f"relationship_reminder:{c.id}:{now.date().isoformat()}"
                    if _mark_key_done(wf, key):
                        src_ctx = chat_svc.resolve_source_context_from_message(
                            db,
                            c.source_message_id,
                            record_type="commitment",
                            record_id=c.id,
                            reason="People commitment due or overdue",
                        )
                        who = c.counterparty or "your contact"
                        timing = "overdue" if hours_left < 0 else f"due in {max(1, round(hours_left))}h"
                        intervention_svc.create_intervention(
                            db,
                            category="relationship_reminder",
                            level=2,
                            urgency="high" if hours_left <= 4 else "medium",
                            message=f"Relationship commitment with {who}: '{c.title}' is {timing}. Deliver or proactively renegotiate.",
                            explanation="Commitment involving another person needs timely follow-through",
                            cooldown_key=f"relationship:{c.id}",
                            same_event=True,
                            quiet_hours=quiet_active,
                            urgent_bypass=(hours_left < 0),
                            source_context=src_ctx,
                        )
                        delivered_categories.append("relationship_reminder")
                        break

            # 4. Opportunities & recommendations
            opps = db.query(Opportunity).filter(Opportunity.user_decision == "undecided").all()
            for opp in opps:
                dl = ensure_utc(opp.deadline_at)
                due_soon = dl is not None and 0 <= (dl - now).total_seconds() <= 72 * 3600
                if due_soon or opp.fit_assessment == "strong":
                    key = f"opportunity:{opp.id}:{now.date().isoformat()}"
                    if _mark_key_done(wf, key):
                        src_ctx = chat_svc.resolve_source_context_from_message(
                            db,
                            None,
                            record_type="opportunity",
                            record_id=opp.id,
                            reason="Strong-fit or time-sensitive undecided opportunity",
                        )
                        intervention_svc.create_intervention(
                            db,
                            category="opportunity",
                            level=1,
                            urgency="medium" if due_soon else "low",
                            message=f"Opportunity check-in: '{opp.title}' ({opp.fit_assessment} fit) is still undecided. Pursue or dismiss?",
                            explanation=src_ctx.get("reason", "Undecided opportunity"),
                            cooldown_key=f"opportunity:{opp.id}",
                            same_event=True,
                            quiet_hours=quiet_active,
                            source_context=src_ctx,
                        )
                        delivered_categories.append("opportunity")
                        break

            # 5. Planning suggestions when schedule is overloaded
            balance = balance_svc.evaluate_schedule_balance(db, available_minutes=180)
            if not balance.get("feasible", True) and balance.get("total_required_minutes", 0) > 0:
                key = f"planning_suggestion:{now.date().isoformat()}"
                if _mark_key_done(wf, key):
                    intervention_svc.create_intervention(
                        db,
                        category="planning_suggestion",
                        level=1,
                        urgency="low",
                        message=f"Planning suggestion: {balance.get('summary', 'Current tasks exceed available capacity. Want to rebalance?')}",
                        explanation="Schedule balance check detected overload",
                        cooldown_key=f"planning_balance:{now.date().isoformat()}",
                        same_event=True,
                        quiet_hours=quiet_active,
                        source_context={"reason": "schedule_overload", "summary": balance.get("summary")},
                    )
                    delivered_categories.append("planning_suggestion")

            wf.state_data = {**wf.state_data, "delivered_categories": delivered_categories}
            wf.current_step = "done"
            wf.status = "completed"

        elif wf.workflow_type == "enforcement_sequence":
            # Step 1: Warning + grace period -> wait for timer/signal -> Step 2: Re-check auth & execute
            target = str(wf.record_refs.get("target") or wf.state_data.get("target") or "")
            grace_seconds = int(wf.state_data.get("grace_seconds", 60))
            dry_run = bool(wf.state_data.get("dry_run", True))

            if wf.current_step == "init":
                warn_key = f"warn:{wf.workflow_id}"
                if _mark_key_done(wf, warn_key):
                    intervention_svc.create_intervention(
                        db,
                        category="enforcement_warning",
                        level=3,
                        urgency="high",
                        message=f"Warning: '{target}' violates your Constitution. Closing gracefully in {grace_seconds}s unless overridden.",
                        explanation="Enforcement grace period started",
                        cooldown_key=f"enforce_warn:{target.lower()}",
                        urgent_bypass=True,
                        source_context={
                            "reason": "enforcement_warning",
                            "application": target,
                            "grace_seconds": grace_seconds,
                        },
                    )
                wf.current_step = "grace_period"
                wf.status = "waiting_timer"
                wf.next_run_at = now + timedelta(seconds=grace_seconds)
                wf.pending_approval = {
                    "kind": "enforcement_grace",
                    "target": target,
                    "actions": ["cancel", "execute_now"],
                }

            elif wf.current_step == "grace_period":
                due_at = ensure_utc(wf.next_run_at) if wf.next_run_at else now
                if due_at is not None and due_at > now:
                    return wf  # Still inside grace period

                exec_key = f"execute_close:{wf.workflow_id}"
                if _mark_key_done(wf, exec_key):
                    res = request_graceful_close(
                        db,
                        target=target,
                        actor="enforcement_sequence",
                        warned=True,
                        dry_run=dry_run,
                    )
                    wf.state_data = {
                        **wf.state_data,
                        "execution_result": {
                            "executed": res.executed,
                            "decision": res.decision,
                            "reason": res.reason,
                        },
                    }
                    wf.pending_approval = None
                    wf.current_step = "done"
                    wf.status = "completed" if res.executed else "cancelled"

        elif wf.workflow_type == "task_progress_monitor":
            from app.companion import engagement as engagement_mgr

            step_key = f"task_progress:{wf.workflow_id}"
            if _mark_key_done(wf, step_key):
                triggered = engagement_mgr.evaluate_due_progress_checks(db, now_utc=now)
                wf.state_data = {**wf.state_data, "triggered_ids": [t.id for t in triggered]}
            wf.current_step = "done"
            wf.status = "completed"

        elif wf.workflow_type == "weekly_review":
            key = f"weekly_review:{now.isocalendar().year}-W{now.isocalendar().week}"
            if _mark_key_done(wf, key):
                fin = finance_svc.get_weekly_review(db, days=7)
                completed = db.query(Task).filter(Task.status == "completed").count()
                wf.state_data = {
                    **wf.state_data,
                    "finance_totals": fin["totals_by_currency"],
                    "completed_tasks_total": completed,
                }
            wf.current_step = "done"
            wf.status = "completed"

        else:
            # Generic 2-step durable workflow (useful for human-in-the-loop approval or restart recovery)
            if wf.current_step == "init":
                step1_key = f"step1:{wf.workflow_id}"
                if _mark_key_done(wf, step1_key):
                    wf.state_data = {**wf.state_data, "step1_runs": int(wf.state_data.get("step1_runs", 0)) + 1}
                wf.current_step = "await_resume"
                wf.status = "waiting_timer"
                wf.next_run_at = now
            elif wf.current_step == "await_resume":
                step2_key = f"step2:{wf.workflow_id}"
                if _mark_key_done(wf, step2_key):
                    wf.state_data = {**wf.state_data, "step2_runs": int(wf.state_data.get("step2_runs", 0)) + 1}
                wf.current_step = "done"
                wf.status = "completed"

        db.flush()
        return wf

    except Exception as exc:
        wf.retry_count += 1
        wf.last_error = str(exc)
        record_telemetry(db, metric_type="workflow_retry", component=wf.workflow_type, ok=False, detail_code=type(exc).__name__)
        if wf.retry_count >= wf.max_retries:
            wf.status = "failed"
        else:
            wf.next_run_at = now + timedelta(seconds=30 * wf.retry_count)
        db.flush()
        return wf


def signal_workflow(
    db: Session,
    workflow_id: str,
    *,
    signal_name: str,
    payload: dict[str, Any] | None = None,
) -> WorkflowRecord:
    wf = db.query(WorkflowRecord).filter(WorkflowRecord.workflow_id == workflow_id).first()
    if wf is None:
        raise ValueError(f"Workflow '{workflow_id}' not found")

    if signal_name == "cancel":
        wf.status = "cancelled"
        wf.pending_approval = None
        wf.last_error = "Cancelled by user signal"
        permissions_svc.record_audit(db, "workflow.cancelled", actor="user", target=workflow_id, allowed=True)
        db.flush()
        return wf

    if signal_name in {"approve", "execute_now"}:
        wf.state_data = {**wf.state_data, "signal_payload": payload or {}}
        wf.next_run_at = utc_now()
        wf.status = "running"
        db.flush()
        return advance_workflow(db, wf)

    wf.state_data = {**wf.state_data, f"signal_{signal_name}": payload or {}}
    db.flush()
    return advance_workflow(db, wf)


def recover_pending_workflows(db: Session, now_utc: datetime | None = None) -> list[WorkflowRecord]:
    """Recover and resume pending workflows after process/machine restart without duplicating side effects."""
    now = now_utc or utc_now()
    pending = (
        db.query(WorkflowRecord)
        .filter(WorkflowRecord.status.in_(["running", "waiting_timer", "waiting_signal"]))
        .all()
    )
    resumed: list[WorkflowRecord] = []
    for wf in pending:
        if wf.status == "waiting_timer":
            next_at = ensure_utc(wf.next_run_at)
            if next_at is not None and next_at > now:
                continue
        if wf.status == "waiting_signal":
            t_out = ensure_utc(wf.timeout_at)
            if t_out is None or t_out > now:
                continue
        advance_workflow(db, wf, now_utc=now)
        resumed.append(wf)
    return resumed


def list_workflows(db: Session, limit: int = 50) -> list[WorkflowRecord]:
    return db.query(WorkflowRecord).order_by(WorkflowRecord.updated_at.desc()).limit(limit).all()
