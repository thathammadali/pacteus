"""Durable scheduled job registry with timezone awareness and missed-job catch-up policy (TRD §16)."""
from __future__ import annotations

from datetime import datetime, timedelta
from typing import Any

from sqlalchemy.orm import Session

from app.config import settings as app_cfg
from app.infrastructure.db import ensure_utc, utc_now
from app.infrastructure.models import ScheduledJob
from app.interventions import service as intervention_svc
from app.jobs import workflow_runtime as wf_rt

DEFAULT_JOBS = [
    ("daily_greeting", "daily_greeting", 24 * 60, "expire", 180),
    ("deadline_monitor", "deadline_monitor", 30, "summarize", 90),
    ("proactive_checkin", "proactive_checkin", 60, "summarize", 180),
    ("task_progress_monitor", "task_progress_monitor", 5, "expire", 30),
    ("weekly_review", "weekly_review", 7 * 24 * 60, "run_once", 24 * 60),
]


def seed_default_jobs(db: Session) -> list[ScheduledJob]:
    existing = {j.job_key: j for j in db.query(ScheduledJob).all()}
    now = utc_now()
    for job_key, job_type, interval_m, policy, stale_m in DEFAULT_JOBS:
        if job_key not in existing:
            job = ScheduledJob(
                job_key=job_key,
                job_type=job_type,
                interval_minutes=interval_m,
                timezone=app_cfg.default_timezone,
                catch_up_policy=policy,
                stale_after_minutes=stale_m,
                next_run_at=now + timedelta(minutes=interval_m),
            )
            db.add(job)
    db.flush()
    return db.query(ScheduledJob).order_by(ScheduledJob.job_key).all()


def run_due_jobs(db: Session, *, now_utc: datetime | None = None) -> list[dict[str, Any]]:
    """
    Evaluate due scheduled jobs honoring explicit catch-up policies:
    - expire: drop stale missed runs without spamming notifications
    - summarize: collapse multiple missed runs into a single summary entry
    - run_once: execute once and reschedule from now
    """
    now = now_utc or utc_now()
    seed_default_jobs(db)
    jobs = db.query(ScheduledJob).filter(ScheduledJob.enabled.is_(True)).all()
    results: list[dict[str, Any]] = []

    for job in jobs:
        next_at = ensure_utc(job.next_run_at) or now
        if next_at > now:
            continue

        overdue_minutes = (now - next_at).total_seconds() / 60.0
        interval = max(1, job.interval_minutes)
        missed_count = max(1, int(overdue_minutes // interval) + 1)

        if overdue_minutes > job.stale_after_minutes:
            if job.catch_up_policy == "expire":
                job.last_status = "expired_stale"
                job.last_run_at = now
                job.next_run_at = now + timedelta(minutes=interval)
                db.flush()
                results.append({"job_key": job.job_key, "action": "expired_stale", "missed_count": missed_count})
                continue

            if job.catch_up_policy == "summarize":
                job.missed_runs_summarized += missed_count
                job.last_status = "summarized_missed"
                job.last_run_at = now
                job.next_run_at = now + timedelta(minutes=interval)
                intervention_svc.create_intervention(
                    db,
                    category="scheduler_summary",
                    level=1,
                    urgency="low",
                    message=f"While offline, {missed_count} '{job.job_key}' check(s) were collapsed into this single summary.",
                    explanation="Catch-up policy summarized stale notifications instead of replaying all missed alerts",
                    cooldown_key=f"missed_summary:{job.job_key}",
                    source_context={
                        "reason": "missed_scheduled_jobs",
                        "job_key": job.job_key,
                        "missed_count": missed_count,
                    },
                )
                db.flush()
                results.append({"job_key": job.job_key, "action": "summarized", "missed_count": missed_count})
                continue

        # Normal run or run_once catch-up
        wf = wf_rt.start_workflow(
            db,
            workflow_type=job.job_type,
            workflow_id=f"job:{job.job_key}:{now.strftime('%Y%m%d%H%M')}",
        )
        job.last_run_at = now
        job.last_status = wf.status
        job.next_run_at = now + timedelta(minutes=interval)
        db.flush()
        results.append({"job_key": job.job_key, "action": "executed", "workflow_id": wf.workflow_id, "status": wf.status})

    return results


def list_jobs(db: Session) -> list[ScheduledJob]:
    seed_default_jobs(db)
    return db.query(ScheduledJob).order_by(ScheduledJob.job_key).all()
