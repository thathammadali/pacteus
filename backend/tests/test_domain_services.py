"""Tests for core Phase 1 domain services."""
from __future__ import annotations

from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.finance import service as finance_svc
from app.goals import service as goals_svc
from app.history import service as history_svc
from app.memory import service as memory_svc
from app.ongoing import service as ongoing_svc
from app.tasks import service as tasks_svc


def test_shared_task_matrix_calendar_single_source_of_truth(db_session) -> None:
    task = tasks_svc.create_task(
        db_session,
        title="Prepare architecture deck",
        kind="commitment",
        counterparty="Ali",
        is_important=False,
    )
    tasks_svc.move_matrix_quadrant(db_session, task.id, "do_now")
    matrix = tasks_svc.get_matrix_view(db_session)
    assert any(t.id == task.id for t in matrix["do_now"])

    fetched = tasks_svc.get_task(db_session, task.id)
    assert fetched.is_important is True
    assert fetched.is_urgent_override is True


def test_constitution_assistant_cannot_auto_approve_and_versions_increment(db_session) -> None:
    rule = constitution_svc.create_rule(
        db_session,
        title="No YouTube Shorts",
        description="Avoid YouTube Shorts during study hours",
        rule_type="explicit_prohibition",
        scope={"applications": ["YouTube"], "content_patterns": ["shorts"]},
        user_approved=True,
        actor="assistant",
    )
    assert rule.user_approved is False
    assert rule.version == 1

    approved = constitution_svc.update_rule(db_session, rule.id, user_approved=True, change_reason="User approved", actor="user")
    assert approved.user_approved is True
    assert approved.version == 2
    assert len(constitution_svc.list_rule_versions(db_session, rule.id)) == 2


def test_goal_milestone_verification_blocks_assistant_verified_complete(db_session) -> None:
    goal = goals_svc.create_goal(db_session, title="Ship Pacteus v0.1", milestones=["Backend API", "Web UI"])
    m0 = goal.milestones[0]
    m_llm = goals_svc.update_milestone_status(db_session, m0.id, "verified_complete", actor="assistant")
    assert m_llm.verification_status == "probable_complete"

    m_user = goals_svc.update_milestone_status(db_session, m0.id, "verified_complete", actor="user")
    assert m_user.verification_status == "verified_complete"
    assert goals_svc.get_goal(db_session, goal.id).progress_percent == 50


def test_ongoing_conclude_moves_to_past_with_distinct_outcome(db_session) -> None:
    item = ongoing_svc.create_ongoing_item(db_session, name="ACM Workshop", category="organization")
    concluded = ongoing_svc.conclude_ongoing_item(db_session, item.id, outcome="completed", notes="Ran smoothly", record_to_hall=True)
    assert concluded.status == "completed"
    assert concluded.concluded_at is not None
    assert len(history_svc.list_hall_records(db_session, kind="fame")) == 1


def test_finance_integer_minor_units_and_weekly_review(db_session) -> None:
    t1 = finance_svc.record_transaction(db_session, tx_type="income", amount_minor=1500000, currency="PKR", category="freelance")
    finance_svc.record_transaction(db_session, tx_type="expense", amount_minor=200000, currency="PKR", category="groceries")
    # Correction supersedes prior record cleanly
    finance_svc.record_transaction(
        db_session,
        tx_type="income",
        amount_minor=1600000,
        currency="PKR",
        category="freelance",
        operation="correct",
        corrected_transaction_id=t1.id,
    )
    review = finance_svc.get_weekly_review(db_session)
    assert review["totals_by_currency"]["PKR"]["income_minor"] == 1600000
    assert review["totals_by_currency"]["PKR"]["expense_minor"] == 200000
    assert review["totals_by_currency"]["PKR"]["net_minor"] == 1400000


def test_memory_dedup_and_conflict_preservation(db_session) -> None:
    m1, created1 = memory_svc.add_memory(db_session, category="identity_preference", statement="Works best in the morning")
    m1_dup, created2 = memory_svc.add_memory(db_session, category="identity_preference", statement="Works best in the morning.")
    assert created1 is True
    assert created2 is False
    assert m1.id == m1_dup.id

    m_conflict, _ = memory_svc.add_memory(
        db_session,
        category="identity_preference",
        statement="Prefers late-night work blocks",
        action="ask",
        target_id=m1.id,
    )
    assert m_conflict.status == "conflict_pending"
    resolved = memory_svc.resolve_memory_conflict(db_session, m_conflict.id, "confirm_new")
    assert resolved.status == "active"
    db_session.refresh(m1)
    assert m1.status == "superseded"


def test_core_shared_evidence_snapshots(db_session) -> None:
    ev = cores_svc.create_evidence(
        db_session,
        evidence_type="commitment_fulfilled",
        source_type="user_report",
        summary="Delivered slides to society on time",
        user_confirmed=True,
    )
    a1 = cores_svc.record_assessment(
        db_session,
        core_slug="credibility",
        summary="Met society deadline",
        evidence_links=[(ev.id, "Fulfilled external promise on time")],
    )
    a2 = cores_svc.record_assessment(
        db_session,
        core_slug="relationships",
        summary="Reliable collaborator",
        evidence_links=[(ev.id, "Supported teammates consistently")],
    )
    assert a1.evidence_links[0].evidence_id == a2.evidence_links[0].evidence_id
