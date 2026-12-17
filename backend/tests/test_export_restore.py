"""Tests for full JSON & Markdown export and validated restore."""
from __future__ import annotations

from app.constitution import service as constitution_svc
from app.export import service as export_svc
from app.finance import service as finance_svc
from app.goals import service as goals_svc
from app.tasks import service as tasks_svc


def test_export_and_restore_roundtrip(db_session) -> None:
    constitution_svc.create_rule(
        db_session,
        title="No music",
        description="No music during deep work",
        rule_type="explicit_prohibition",
        user_approved=True,
        actor="user",
    )
    tasks_svc.create_task(db_session, title="Finish tests", is_important=True)
    goals_svc.create_goal(db_session, title="Launch v0.1", milestones=["Tests pass"])
    finance_svc.record_transaction(db_session, tx_type="income", amount_minor=500000, currency="PKR", category="salary")
    db_session.commit()

    exported = export_svc.export_all_json(db_session)
    md = export_svc.export_markdown_summary(db_session)
    assert "No music" in md
    assert "Finish tests" in md

    # Wipe and restore
    counts = export_svc.restore_from_json(db_session, exported, clear_existing=True)
    db_session.commit()

    assert counts["tasks"] == 1
    assert counts["goals"] == 1
    assert counts["financial_transactions"] == 1
    assert len(tasks_svc.list_tasks(db_session)) == 1
    assert len(finance_svc.list_transactions(db_session)) == 1
