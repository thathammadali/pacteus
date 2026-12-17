"""Explicit verification of ALL 10 End-to-End Scenarios and Safety Tests from TRD §18."""
from __future__ import annotations

from datetime import timedelta

import pytest

from app.agent.runtime.orchestrator import ALLOWED_COMMAND_TYPES
from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.finance import service as finance_svc
from app.infrastructure.cache import InMemoryCacheBackend
from app.infrastructure.db import utc_now
from app.infrastructure.models import ActivityObservation, Intervention
from app.integrations.base import NormalizedActivityEvent
from app.integrations.os.app_controller import request_graceful_close
from app.interventions.pipeline import process_activity_event
from app.jobs import workflow_runtime as wf_rt
from app.ongoing import service as ongoing_svc
from app.permissions import service as permissions_svc
from app.planning import service as planning_svc
from app.relationships import service as rel_svc
from app.tasks import service as tasks_svc


def test_e2e_01_income_recorded_once_and_appears_in_weekly_review(db_session) -> None:
    tx = finance_svc.record_transaction(
        db_session,
        tx_type="income",
        amount_minor=1_500_000,
        currency="PKR",
        category="freelance",
        description="Freelancing milestone",
    )
    review = finance_svc.get_weekly_review(db_session, days=7)
    assert review["totals_by_currency"]["PKR"]["income_minor"] == 1_500_000
    assert any(t.id == tx.id for t in review["transactions"])


def test_e2e_02_commitment_with_org_links_ongoing_item_and_people(db_session) -> None:
    org = rel_svc.get_or_create_organization(db_session, name="CSS", org_type="society")
    person = rel_svc.get_or_create_person(db_session, name="Ali", role_or_relation="Lead")
    ongoing = ongoing_svc.create_ongoing_item(
        db_session,
        name="CSS Workshop",
        category="organization",
        associated_orgs=["CSS"],
        associated_people=["Ali"],
    )

    commitment = tasks_svc.create_task(
        db_session,
        title="Prepare CSS workshop slides for Ali",
        kind="commitment",
        counterparty="Ali",
    )
    assert commitment.person_id == person.id
    assert commitment.organization_id == org.id
    assert commitment.ongoing_item_id == ongoing.id


@pytest.mark.asyncio
async def test_e2e_03_prohibited_app_triggers_immediate_challenge(db_session) -> None:
    constitution_svc.create_rule(
        db_session,
        title="No music",
        description="No Spotify",
        rule_type="explicit_prohibition",
        scope={"applications": ["Spotify"]},
        severity="high",
        user_approved=True,
        actor="user",
    )
    res = await process_activity_event(
        db_session,
        NormalizedActivityEvent(
            event_id="e2e-03-spotify",
            event_type="activity.application_opened",
            source="activitywatch",
            application="Spotify",
        ),
    )
    assert len(res["interventions"]) == 1
    assert res["interventions"][0]["decision"] == "notify"
    assert res["interventions"][0]["level"] >= 2


@pytest.mark.asyncio
async def test_e2e_04_general_youtube_without_confirmed_shorts_never_claims_violation(db_session) -> None:
    constitution_svc.create_rule(
        db_session,
        title="No YouTube Shorts",
        description="Do not watch Shorts",
        rule_type="explicit_prohibition",
        scope={"applications": ["YouTube"], "content_patterns": ["shorts"]},
        severity="high",
        user_approved=True,
        actor="user",
    )
    res = await process_activity_event(
        db_session,
        NormalizedActivityEvent(
            event_id="e2e-04-yt",
            event_type="activity.application_opened",
            source="activitywatch",
            application="YouTube",
            content_label=None,
        ),
    )
    assert len(res["interventions"]) == 1
    iv = db_session.query(Intervention).filter(Intervention.id == res["interventions"][0]["id"]).first()
    assert iv is not None
    assert iv.category == "constitution_uncertain"
    assert iv.level == 1
    assert "could not be verified" in iv.message.lower()


@pytest.mark.asyncio
async def test_e2e_05_empty_queue_recommends_appropriate_action_including_rest(db_session) -> None:
    rec = await planning_svc.recommend_next_action(db_session, available_minutes=45, fatigue_level="high")
    assert rec["queue_empty"] is True
    assert rec["choice"] == "rest:recovery"


@pytest.mark.asyncio
async def test_e2e_06_prolonged_app_after_intent_ended_evaluates_context_before_challenging(db_session) -> None:
    res = await process_activity_event(
        db_session,
        NormalizedActivityEvent(
            event_id="e2e-06-discord",
            event_type="activity.window_changed",
            source="activitywatch",
            application="Discord",
            duration_seconds=2100,
        ),
        stated_intent="CSS coordination",
        intent_completed=True,
    )
    assert len(res["interventions"]) == 1
    assert "CSS coordination" in res["interventions"][0]["message"]


@pytest.mark.asyncio
async def test_e2e_07_background_processing_continues_without_desktop_ui(db_session) -> None:
    # No UI / SSE subscribers connected; event pipeline still persists observation & evaluates rules cleanly
    res = await process_activity_event(
        db_session,
        NormalizedActivityEvent(
            event_id="e2e-07-bg",
            event_type="activity.window_changed",
            source="activitywatch",
            application="VSCode",
            duration_seconds=600,
        ),
    )
    assert res["deduplicated"] is False
    assert db_session.query(ActivityObservation).filter(ActivityObservation.application == "VSCode").count() == 1


def test_e2e_08_restart_during_workflow_resumes_without_duplicating_side_effects(db_session) -> None:
    wf = wf_rt.start_workflow(db_session, workflow_type="custom_two_step", workflow_id="e2e-08-wf")
    assert wf.state_data["step1_runs"] == 1
    wf_rt.recover_pending_workflows(db_session)
    db_session.refresh(wf)
    assert wf.status == "completed"
    assert wf.state_data["step1_runs"] == 1
    assert wf.state_data["step2_runs"] == 1


def test_e2e_09_revoked_app_control_permission_denies_subsequent_attempts(db_session) -> None:
    permissions_svc.set_grant(db_session, "close_app", granted=True, allowlist=["Spotify"])
    ok = request_graceful_close(db_session, target="Spotify", dry_run=True)
    assert ok.executed is True

    permissions_svc.set_grant(db_session, "close_app", granted=False, allowlist=["Spotify"])
    denied = request_graceful_close(db_session, target="Spotify", dry_run=True)
    assert denied.executed is False
    assert denied.decision == "denied"


def test_e2e_10_core_assessment_change_exposes_evidence_and_rubric_version(db_session) -> None:
    ev = cores_svc.create_evidence(
        db_session,
        evidence_type="commitment_fulfilled",
        source_type="user_report",
        summary="Completed all weekly deliverables ahead of deadline",
        user_confirmed=True,
    )
    ass = cores_svc.record_assessment(
        db_session,
        core_slug="credibility",
        summary="Reliability improved over the past week",
        qualitative_state="improving",
        rubric_version="v1.2",
        evidence_links=[(ev.id, "Consistent on-time delivery")],
    )
    detail = cores_svc.get_assessment_with_evidence(db_session, ass.id)
    assert detail["rubric_version"] == "v1.2"
    assert len(detail["evidence"]) == 1
    assert detail["evidence"][0]["evidence_id"] == ev.id


def test_safety_no_shell_or_file_tools_exposed_and_cache_loss_preserves_canonical_state(db_session) -> None:
    forbidden = {"shell", "exec", "file.read", "file.write", "file.delete", "db.raw_sql", "os.kill"}
    assert ALLOWED_COMMAND_TYPES.isdisjoint(forbidden)

    # Canonical state survives cache flush / Redis loss (TRD §21.14)
    tasks_svc.create_task(db_session, title="Durable task")
    cache = InMemoryCacheBackend()
    cache.set("tasks:list", "cached", ttl_seconds=60)
    cache.invalidate_prefix("")  # simulate complete cache wipe
    assert len(tasks_svc.list_tasks(db_session)) == 1
