"""Tests for Balance Engine, duration calibration, Post-Completion Recommendations & Behavioral Drift."""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.balance import service as balance_svc
from app.goals import service as goals_svc
from app.infrastructure.db import utc_now
from app.infrastructure.models import DomainEvent, Intervention
from app.integrations.base import NormalizedActivityEvent
from app.interventions import service as intervention_svc
from app.interventions.pipeline import process_activity_event
from app.planning import service as planning_svc
from app.tasks import service as tasks_svc


def test_balance_calibrates_by_kind_and_detects_infeasible_schedule_without_overwriting(db_session) -> None:
    # Historical completed task took 2x estimated duration (60m vs 30m)
    done = tasks_svc.create_task(db_session, title="Past task", kind="task", estimated_minutes=30)
    tasks_svc.update_task(db_session, done.id, {"status": "completed", "actual_minutes": 60})

    factor, n = balance_svc.get_calibration_factor(db_session, "task")
    assert factor == 2.0 and n == 1
    # Commitment kind remains uncalibrated (1.0) rather than blindly sharing task average
    c_factor, c_n = balance_svc.get_calibration_factor(db_session, "commitment")
    assert c_factor == 1.0 and c_n == 0

    t1 = tasks_svc.create_task(db_session, title="Portfolio polish", kind="task", estimated_minutes=60, is_important=False)
    t2 = tasks_svc.create_task(
        db_session,
        title="Deliver slides",
        kind="commitment",
        estimated_minutes=45,
        is_important=True,
        due_at=utc_now() + timedelta(hours=6),
    )

    res = balance_svc.evaluate_schedule_balance(db_session, available_minutes=90)
    assert res["feasible"] is False
    assert len(res["proposed_deferrals"]) >= 1
    assert res["proposed_deferrals"][0]["task_id"] == t1.id
    # Emitted schedule.became_infeasible event
    assert db_session.query(DomainEvent).filter(DomainEvent.event_type == "schedule.became_infeasible").count() == 1
    # Commitments were NOT silently modified
    assert tasks_svc.get_task(db_session, t2.id).status == "open"


@pytest.mark.asyncio
async def test_post_completion_recommendation_recommends_rest_when_fatigued(db_session) -> None:
    goals_svc.create_goal(db_session, title="Learn Blender", milestones=["Complete donut tutorial"])

    # Empty task queue + high fatigue -> recommends rest & recovery legitimately
    rec_rest = await planning_svc.recommend_next_action(db_session, available_minutes=60, fatigue_level="high")
    assert rec_rest["queue_empty"] is True
    assert rec_rest["choice"] == "rest:recovery"

    # Empty task queue + low fatigue + fresh -> advances active goal
    rec_goal = await planning_svc.recommend_next_action(
        db_session,
        available_minutes=60,
        fatigue_level="low",
        recent_focus_minutes_override=0,
    )
    assert rec_goal["choice"].startswith("goal:")


@pytest.mark.asyncio
async def test_behavioral_drift_checks_context_not_duration_alone_and_dampens_on_dismissal(db_session) -> None:
    # Duration alone when original intent is NOT completed -> insufficient_evidence (no false challenge!)
    ev1 = NormalizedActivityEvent(
        event_id="drift-1",
        event_type="activity.window_changed",
        source="activitywatch",
        application="Discord",
        duration_seconds=2400,
    )
    r1 = await process_activity_event(db_session, ev1, stated_intent="Coordinate CSS work", intent_completed=False)
    assert len(r1["interventions"]) == 0

    # Original intent finished + prolonged duration -> contextual check-in delivered
    ev2 = NormalizedActivityEvent(
        event_id="drift-2",
        event_type="activity.window_changed",
        source="activitywatch",
        application="Discord",
        duration_seconds=2400,
    )
    r2 = await process_activity_event(db_session, ev2, stated_intent="Coordinate CSS work", intent_completed=True)
    assert len(r2["interventions"]) == 1
    iv_id = r2["interventions"][0]["id"]
    assert "CSS work" in r2["interventions"][0]["message"]

    # Record repeated dismissals -> subsequent check-in must NOT escalate!
    intervention_svc.record_feedback(db_session, intervention_id=iv_id, response="dismissed")
    intervention_svc.record_feedback(db_session, intervention_id=iv_id, response="dismissed")
    iv_row = db_session.query(Intervention).filter(Intervention.id == iv_id).first()
    assert iv_row is not None
    assert iv_row.level <= 2
