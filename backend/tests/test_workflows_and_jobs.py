"""Tests for durable workflows, restart recovery, enforcement grace-period revocation & job catch-up."""
from __future__ import annotations

from datetime import timedelta

from app.infrastructure.db import utc_now
from app.infrastructure.models import Intervention, ScheduledJob
from app.jobs import scheduler as job_scheduler
from app.jobs import workflow_runtime as wf_rt
from app.permissions import service as permissions_svc
from app.tasks import service as tasks_svc


def test_workflow_restart_recovery_does_not_duplicate_side_effects(db_session) -> None:
    # Step 1 executes on start, pauses in waiting_timer
    wf = wf_rt.start_workflow(db_session, workflow_type="custom_two_step", workflow_id="wf-restart-1")
    assert wf.status == "waiting_timer"
    assert wf.state_data["step1_runs"] == 1

    # Simulate process restart calling recover_pending_workflows twice
    wf_rt.recover_pending_workflows(db_session)
    wf_rt.recover_pending_workflows(db_session)
    db_session.refresh(wf)

    assert wf.status == "completed"
    assert wf.state_data["step1_runs"] == 1
    assert wf.state_data["step2_runs"] == 1


def test_enforcement_sequence_aborts_if_permission_revoked_during_grace_period(db_session) -> None:
    permissions_svc.set_grant(db_session, "close_app", granted=True, allowlist=["Spotify"])
    wf = wf_rt.start_workflow(
        db_session,
        workflow_type="enforcement_sequence",
        workflow_id="enf-spotify-1",
        record_refs={"target": "Spotify"},
        state_data={"grace_seconds": 30, "dry_run": True},
    )
    assert wf.status == "waiting_timer"
    assert wf.current_step == "grace_period"

    # User revokes close_app during the grace period
    permissions_svc.set_grant(db_session, "close_app", granted=False, allowlist=["Spotify"])

    # Advance past grace period -> fresh auth re-check MUST deny execution
    wf_rt.recover_pending_workflows(db_session, now_utc=utc_now() + timedelta(seconds=60))
    db_session.refresh(wf)
    assert wf.status == "cancelled"
    assert wf.state_data["execution_result"]["executed"] is False
    assert wf.state_data["execution_result"]["decision"] == "denied"


def test_scheduled_job_catch_up_policies_expire_and_summarize_without_flooding(db_session) -> None:
    job_scheduler.seed_default_jobs(db_session)
    now = utc_now()

    # Simulate 10 hours of machine downtime
    daily = db_session.query(ScheduledJob).filter(ScheduledJob.job_key == "daily_greeting").first()
    deadline = db_session.query(ScheduledJob).filter(ScheduledJob.job_key == "deadline_monitor").first()
    assert daily is not None and deadline is not None
    daily.next_run_at = now - timedelta(hours=10)
    deadline.next_run_at = now - timedelta(hours=10)
    db_session.flush()

    res = job_scheduler.run_due_jobs(db_session, now_utc=now)
    by_key = {r["job_key"]: r for r in res}
    assert by_key["daily_greeting"]["action"] == "expired_stale"
    assert by_key["deadline_monitor"]["action"] == "summarized"
    assert by_key["deadline_monitor"]["missed_count"] >= 20

    # Only ONE summary intervention created instead of 20+ notifications!
    summaries = db_session.query(Intervention).filter(Intervention.category == "scheduler_summary").all()
    assert len(summaries) == 1


def test_daily_greeting_surfaces_commitments_and_overdue_risks(db_session) -> None:
    tasks_svc.create_task(
        db_session,
        title="Submit report to prof",
        kind="commitment",
        counterparty="Dr. Ahmed",
        due_at=utc_now() - timedelta(hours=2),
    )
    g = wf_rt.generate_daily_greeting(db_session)
    assert g["first_login_today"] is True
    assert len(g["overdue"]) == 1
    assert len(g["risks"]) >= 1
