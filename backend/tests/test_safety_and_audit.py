"""Safety, permission, audit, and duplicate-event regression tests (TRD §18)."""
from __future__ import annotations

import pytest

from app.constitution import service as constitution_svc
from app.cores import service as cores_svc
from app.events.contracts import DomainEventEnvelope
from app.events.dispatcher import EventDispatcher
from app.infrastructure.models import DomainEvent
from app.permissions import service as permissions_svc


def test_safety_system_process_and_revoked_permission_denied(db_session) -> None:
    # Even if someone tries to allowlist systemd, system processes are always blocked
    permissions_svc.set_grant(db_session, "close_app", granted=True, allowlist=["systemd", "Spotify"])
    res_sys = permissions_svc.authorize(db_session, "close_app", target="systemd")
    assert res_sys.allowed is False

    # Allowlisted app succeeds when granted
    res_ok = permissions_svc.authorize(db_session, "close_app", target="Spotify")
    assert res_ok.allowed is True

    # Revoke permission -> denied
    permissions_svc.set_grant(db_session, "close_app", granted=False, allowlist=["Spotify"])
    res_revoked = permissions_svc.authorize(db_session, "close_app", target="Spotify")
    assert res_revoked.allowed is False

    audits = permissions_svc.list_audits(db_session)
    assert len(audits) >= 3


def test_honor_cannot_mutate_strictness_and_uncertain_content_never_violates(db_session) -> None:
    state_before = cores_svc.get_strictness_state(db_session).current_level
    state_after, adj = cores_svc.adjust_strictness_from_core(db_session, core_slug="honor", change="declined")
    assert adj is None
    assert state_after.current_level == state_before

    rule = constitution_svc.create_rule(
        db_session,
        title="No YouTube Shorts",
        description="Avoid Shorts",
        rule_type="explicit_prohibition",
        scope={"applications": ["YouTube"], "content_patterns": ["shorts"]},
        user_approved=True,
        actor="user",
    )
    res = constitution_svc.evaluate_rule_against_observation(rule, app="YouTube", content=None)
    assert res.decision == "uncertain"


def test_duplicate_event_id_processed_once(db_session) -> None:
    disp = EventDispatcher()
    calls = 0

    def handler(_db, _env):
        nonlocal calls
        calls += 1

    disp.subscribe("task.created", handler)
    env = DomainEventEnvelope(event_id="dup-123", event_type="task.created", source="test")
    _, c1 = disp.emit(db_session, env)
    _, c2 = disp.emit(db_session, env)
    assert c1 is True
    assert c2 is False
    assert calls == 1
    assert db_session.query(DomainEvent).filter(DomainEvent.event_id == "dup-123").count() == 1


@pytest.mark.asyncio
async def test_dynamic_url_rule_matches_browser_title_formats_markdown_and_closes_on_strictness(
    db_session, monkeypatch
) -> None:
    from app.integrations.base import NormalizedActivityEvent
    from app.integrations.os import app_controller
    from app.integrations.os.app_controller import AppControlResult
    from app.interventions import pipeline as iv_pipeline
    from app.interventions.pipeline import process_activity_event

    close_calls: list[dict[str, str]] = []

    def fake_request_graceful_close(_db, *, target: str, actor: str = "enforcement_workflow", **_kwargs):
        close_calls.append({"target": target, "actor": actor})
        return AppControlResult(True, "closed_gracefully", target, "Closed gracefully", [4242])

    monkeypatch.setattr(iv_pipeline, "request_graceful_close", fake_request_graceful_close)

    # Ensure managed app resolution maps ActivityWatch snap app id "firefox_firefox" -> "Firefox"
    constitution_svc.create_rule(
        db_session,
        title="No Instagram",
        description="Dynamic distraction guardrail (always, grace 0m)",
        rule_type="explicit_prohibition",
        scope={
            "applications": ["Chrome", "Firefox"],
            "content_patterns": ["https://instagram.com/*"],
            "trigger_mode": "always",
            "grace_minutes": 0,
            "allow_close": True,
        },
        severity="high",
        user_approved=True,
        actor="user",
    )
    permissions_svc.set_grant(db_session, "close_app", granted=True, allowlist=["Chrome", "Firefox"])
    managed = app_controller.resolve_managed_app(db_session, "firefox_firefox")
    assert managed is not None and managed.app_id == "firefox"

    # At strictness level 1, warns with Markdown ticks and does NOT auto-close
    st = cores_svc.get_strictness_state(db_session)
    st.current_level = 1
    st.floor_level = 1
    db_session.flush()

    ev1 = NormalizedActivityEvent(
        event_id="ig-1",
        event_type="activity.window_changed",
        source="activitywatch",
        application="firefox_firefox",
        window_title="Instagram — Mozilla Firefox",
        duration_seconds=71,
    )
    res1 = await process_activity_event(db_session, ev1)
    assert len(res1["interventions"]) == 1
    msg1 = res1["interventions"][0]["message"]
    assert msg1.startswith("`No Instagram` ")
    assert "[No Instagram]" not in msg1
    assert "`Instagram — Mozilla Firefox`" in msg1
    assert close_calls == []

    # Follow-up past 120s with warned=True -> closes Firefox gracefully!
    ev2 = NormalizedActivityEvent(
        event_id="ig-1",
        event_type="activity.window_changed",
        source="activitywatch",
        application="firefox_firefox",
        window_title="Instagram — Mozilla Firefox",
        duration_seconds=135,
    )
    res2 = await process_activity_event(db_session, ev2)
    assert len(close_calls) == 1
    assert res2["interventions"][0]["decision"] == "notify"
    assert "`No Instagram` Closed `firefox_firefox` gracefully after warning." == res2["interventions"][0]["message"]

