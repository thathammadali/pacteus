"""Fixes: one deadline card per task, decision outcomes move Wisdom once, the screen planner prefers MCP, control per task."""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path

import pytest

from app.cores import service as cores_svc
from app.history import service as history_svc
from app.infrastructure.db import utc_now
from app.infrastructure.models import Intervention
from app.jobs import workflow_runtime
from app.tasks import service as tasks_svc

DEMO = Path(__file__).parent / "fixtures" / "mcp_demo_server.py"


def _run_deadline_monitor(db, now):
    import uuid

    wf = workflow_runtime.start_workflow(db, workflow_type="deadline_monitor", workflow_id=f"dl-{uuid.uuid4().hex[:8]}")
    workflow_runtime.advance_workflow(db, wf, now_utc=now)
    db.commit()


def test_deadline_reminder_is_one_card_updated_not_four(db_session) -> None:
    now = utc_now()
    t = tasks_svc.create_task(db_session, title="Cyber forensics project", kind="task", provenance="user_report", due_at=now + timedelta(hours=17))
    db_session.commit()
    for _ in range(4):  # the monitor runs every half hour; it used to add a card each time
        _run_deadline_monitor(db_session, None)
    cards = db_session.query(Intervention).filter(Intervention.category == "deadline").all()
    assert len(cards) == 1, [c.message for c in cards]
    # it becomes overdue: the same card is updated, not a second one
    t.due_at = utc_now() - timedelta(hours=1)
    db_session.commit()
    _run_deadline_monitor(db_session, None)
    _run_deadline_monitor(db_session, None)
    cards = db_session.query(Intervention).filter(Intervention.category == "deadline").all()
    assert len(cards) == 1 and cards[0].message.startswith("Overdue task") and cards[0].version == 2
    # moved to a new date: the same card says so again (once)
    t.due_at = utc_now() + timedelta(hours=10)
    db_session.commit()
    _run_deadline_monitor(db_session, None)
    _run_deadline_monitor(db_session, None)
    cards = db_session.query(Intervention).filter(Intervention.category == "deadline").all()
    assert len(cards) == 1 and cards[0].message.startswith("Deadline approaching") and cards[0].version == 3


def test_old_duplicate_deadline_cards_are_closed(db_session) -> None:
    from app.interventions import service as intervention_svc

    now = utc_now()
    t = tasks_svc.create_task(db_session, title="Old dupes", kind="task", provenance="user_report", due_at=now + timedelta(hours=10))
    for _ in range(3):
        intervention_svc.create_intervention(db_session, category="deadline", level=2, urgency="medium", message="Deadline approaching: old",
                                             source_context={"record_type": "task", "record_id": t.id}, cooldown_minutes=0)
    db_session.commit()
    _run_deadline_monitor(db_session, None)
    open_cards = [iv for iv in db_session.query(Intervention).filter(Intervention.category == "deadline").all()
                  if iv.lifecycle_state in ("active", "updated", "pending")]
    assert len(open_cards) == 1 and open_cards[0].dedupe_key == f"deadline:{t.id}"


def test_decision_outcome_moves_wisdom_once_and_edits_apply_only_the_difference(db_session) -> None:
    w0 = cores_svc.get_current_score(db_session, "wisdom")
    d = history_svc.create_decision(db_session, title="Switch to pgvector", context="", alternatives=[], reasoning="")
    history_svc.update_decision_outcome(db_session, d.id, actual_outcome="Works well", lessons_learned="Local is simpler", outcome_polarity="positive")
    w1 = cores_svc.get_current_score(db_session, "wisdom")
    assert 0 < w1 - w0 <= 1.0  # small
    # editing the wording 3 times: nothing more
    for txt in ("Works really well", "Works", "Works well."):
        history_svc.update_decision_outcome(db_session, d.id, actual_outcome=txt, lessons_learned="Local is simpler", outcome_polarity="positive")
    assert cores_svc.get_current_score(db_session, "wisdom") == pytest.approx(w1)
    # changing it to negative applies only the difference, and back again restores it
    history_svc.update_decision_outcome(db_session, d.id, actual_outcome="Broke later", lessons_learned="Local is simpler", outcome_polarity="negative")
    w2 = cores_svc.get_current_score(db_session, "wisdom")
    assert w2 < w1 and w2 - w0 == pytest.approx(-0.25, abs=0.05)
    history_svc.update_decision_outcome(db_session, d.id, actual_outcome="Fine after all", lessons_learned="Local is simpler", outcome_polarity="positive")
    assert cores_svc.get_current_score(db_session, "wisdom") == pytest.approx(w1, abs=0.05)


def test_decisions_saved_by_the_old_version_are_corrected_on_the_next_save(db_session) -> None:
    d = history_svc.create_decision(db_session, title="Old decision", context="", alternatives=[], reasoning="")
    w0 = cores_svc.get_current_score(db_session, "wisdom")
    for _ in range(3):  # what the old code did on every edit: +moderate each time
        cores_svc.apply_score_event(db_session, core_slug="wisdom", signal="positive", impact_scale="moderate",
                                    summary="Positive decision outcome: Old decision", event_source="verified:decision_outcome_positive")
    db_session.flush()
    assert cores_svc.get_current_score(db_session, "wisdom") - w0 > 10
    history_svc.update_decision_outcome(db_session, d.id, actual_outcome="ok", lessons_learned=None, outcome_polarity="positive")
    assert cores_svc.get_current_score(db_session, "wisdom") - w0 == pytest.approx(0.75, abs=0.3)


def test_outcome_route_reports_the_change(db_session) -> None:
    from fastapi.testclient import TestClient

    from app.infrastructure.db import get_db
    from app.main import create_app

    d = history_svc.create_decision(db_session, title="Route decision", context="", alternatives=[], reasoning="")
    db_session.commit()
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    c = TestClient(app)
    r = c.patch(f"/api/v1/history/decisions/{d.id}/outcome", json={"actual_outcome": "good", "outcome_polarity": "positive"})
    assert r.status_code == 200 and 0 < r.json()["wisdom_delta"] <= 1.0
    r2 = c.patch(f"/api/v1/history/decisions/{d.id}/outcome", json={"actual_outcome": "good!", "outcome_polarity": "positive"})
    assert r2.json()["wisdom_delta"] is None


@pytest.mark.asyncio
async def test_mcp_health_check_says_linked_or_why_not(db_session) -> None:
    from app.api.routes import mcp as mcp_routes
    from app.mcp import store
    from app.mcp.manager import manager
    from app.mcp.spec import ServerSpec

    store.save(db_session, {
        "good": ServerSpec(name="good", command=sys.executable, args=[str(DEMO)], enabled=True),
        "broken": ServerSpec(name="broken", command=sys.executable, args=[str(DEMO), "--crash"], enabled=True),
        "off": ServerSpec(name="off", command=sys.executable, args=[str(DEMO)], enabled=False),
    }, {})
    db_session.commit()
    try:
        res = await mcp_routes.check_health(db_session)
        h = res["servers"]
        assert h["good"]["state"] == "linked" and h["good"]["tools"] >= 4
        assert h["broken"]["state"] == "failed" and h["broken"]["error"]
        assert h["off"]["state"] == "off"
        await manager.call(store.load(db_session)["servers"]["good"], "echo", {"text": "x"})
        listed = mcp_routes.list_servers(db_session)
        good = next(s for s in listed["servers"] if s["name"] == "good")
        assert good["health"]["last_used"]["tool"] == "echo" and good["health"]["last_used"]["ok"]
    finally:
        await manager.close_all()


def test_screen_plan_skips_shortcuts_when_a_tool_server_fits_and_control_can_be_granted_per_task(db_session, monkeypatch) -> None:
    from fastapi.testclient import TestClient

    from app.config import settings
    from app.infrastructure.db import get_db
    from app.main import create_app
    from app.mcp import store
    from app.mcp.spec import ServerSpec
    from app.screen import agent as screen_agent

    monkeypatch.setattr(settings, "chat_engine", "agent")
    store.save(db_session, {"firefox-devtools-mcp": ServerSpec(name="firefox-devtools-mcp", command=sys.executable, args=[str(DEMO)], enabled=True,
                                                               description="Control and debug Firefox")}, {})
    store.save_tool_cache(db_session, "firefox-devtools-mcp", [{"name": "navigate_page", "title": "Navigate", "description": "Navigate the page to a URL in Firefox", "schema": {}, "read_only": False}])
    db_session.commit()
    seen = {}

    async def fake_plan(db, **kw):
        seen.update(kw)
        return {"integration": None, "steps": [{"kind": "tell", "say": "done"}], "source": "agent", "notes": [], "mode": "do", "session": "s", "resume": False, "used": []}

    monkeypatch.setattr(screen_agent, "plan", fake_plan)
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    c = TestClient(app)
    r = c.post("/api/v1/screen/plan", json={"goal": "new tab", "app": "firefox", "window": "Mozilla Firefox", "control_for_task": "auto"})
    assert r.status_code == 200 and r.json()["source"] == "agent"  # not the "new tab" shortcut: the Firefox tool server fits
    assert seen["cfg"]["control"] == "auto"  # control is Off in settings, but the user said yes for this task
