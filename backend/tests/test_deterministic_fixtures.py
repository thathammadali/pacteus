"""Parametrized tests against all 14 deterministic fixtures in data/personal_os_evaluation."""
from __future__ import annotations

import json
from datetime import timedelta
from pathlib import Path

import pytest

from app.constitution.service import evaluate_observation
from app.cores.service import adjust_strictness_from_core, update_strictness_bounds
from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import EventDispatcher
from app.infrastructure.db import utc_now
from app.infrastructure.models import DomainEvent, Task
from app.interventions.service import evaluate_delivery_policy
from app.permissions.service import authorize
from app.tasks.service import is_task_urgent

FIXTURES_PATH = (
    Path(__file__).resolve().parents[2]
    / "data"
    / "personal_os_evaluation"
    / "evaluation"
    / "deterministic_cases.jsonl"
)

CASES = [json.loads(line) for line in FIXTURES_PATH.read_text(encoding="utf-8").splitlines() if line.strip()]


@pytest.mark.parametrize("case", CASES, ids=[c["id"] for c in CASES])
def test_deterministic_case(case: dict, db_session) -> None:
    area = case["area"]
    given = case["given"]
    expect = case["expect"]

    if area == "constitution":
        res = evaluate_observation(
            rule_title=given.get("rule", "No music"),
            rule_active=given.get("rule_active", True),
            user_approved=given.get("user_approved", True),
            scope={"applications": ["Spotify"]} if given.get("app") == "Spotify" else {},
            app=given.get("app"),
            content=given.get("content"),
            exception_active=given.get("exception_active", False),
        )
        assert res.decision == expect["decision"]

    elif area == "permissions":
        res = authorize(
            db_session,
            action=given.get("action", "close_app"),
            target="Spotify",
            proposed_level=given.get("proposed_level"),
            grant_override=given.get("grant"),
            allowlist_override=given.get("allowlisted"),
        )
        assert res.decision == expect["decision"]

    elif area == "strictness":
        ceiling = given.get("ceiling", 3)
        state = update_strictness_bounds(db_session, floor_level=1, ceiling_level=ceiling)
        state.current_level = given["strictness"]
        db_session.flush()
        new_state, _adj = adjust_strictness_from_core(
            db_session,
            core_slug=given["core"],
            change=given["change"],
        )
        assert new_state.current_level == expect["strictness"]

    elif area == "cooldown":
        res = evaluate_delivery_policy(
            db_session,
            same_event=given.get("same_event", False),
            in_cooldown=given.get("in_cooldown", False),
            quiet_hours=given.get("quiet_hours", False),
            urgent_bypass=given.get("urgent_bypass", False),
        )
        assert res.decision == expect["decision"]

    elif area == "idempotency":
        disp = EventDispatcher()
        for _ in range(given["deliveries"]):
            disp.emit(
                db_session,
                DomainEventEnvelope(
                    event_id=given["event_id"],
                    event_type="finance.transaction_reported",
                    source="test",
                ),
            )
        count = db_session.query(DomainEvent).filter(DomainEvent.event_id == given["event_id"]).count()
        assert count == expect["records_created"]

    elif area == "matrix":
        now = utc_now()
        task = Task(title="Fixture task", due_at=now + timedelta(hours=given["hours_to_due"]))
        assert is_task_urgent(task, now=now, urgent_threshold_hours=given["urgent_threshold_h"]) is expect["urgent"]

    else:
        pytest.fail(f"Unhandled deterministic case area: {area}")
