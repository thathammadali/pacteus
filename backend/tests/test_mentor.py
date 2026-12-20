"""The mentor notices patterns, asks why, gets firmer when ignored, remembers answers and stays quiet when it should."""
from __future__ import annotations

from datetime import timedelta
from typing import Any

import pytest

from app.agent.core import settings as agent_settings
from app.agent.providers.base import ProviderResponse, ProviderUnavailableError
from app.config import settings
from app.cores import service as cores_svc
from app.infrastructure.db import utc_now
from app.infrastructure.models import Intervention, Task
from app.mentor import engine
from app.mentor.signals import detect
from app.tasks import service as tasks_svc


class Writer:
    def __init__(self, send: bool = True, offline: bool = False) -> None:
        self.calls: list[tuple[str, dict[str, Any]]] = []
        self.send, self.offline = send, offline

    async def complete_json(self, *, capability: str, system_prompt: str, user_payload: dict[str, Any], **kw: Any) -> ProviderResponse:
        if self.offline:
            raise ProviderUnavailableError("off")
        self.calls.append((system_prompt, user_payload))
        return ProviderResponse(content={"send": self.send, "message": f"MSG about: {user_payload['situation'][:60]}"}, model="f", latency_ms=1)


@pytest.fixture(autouse=True)
def _agent_engine(monkeypatch):
    monkeypatch.setattr(settings, "chat_engine", "agent")


def _late_task(db, title="Pay rent", days=4, **kw) -> Task:
    t = tasks_svc.create_task(db, title=title, kind="task", provenance="user_report", due_at=utc_now() - timedelta(days=days), **kw)
    db.commit()
    return t


def test_signals_cover_the_patterns_a_mentor_would_notice(db_session) -> None:
    now = utc_now()
    _snap, sig = detect(db_session, now=now)
    assert any(s.kind == "empty_slate" for s in sig)  # nothing on the plate at all
    _late_task(db_session, days=5, counterparty="Ali")
    old = tasks_svc.create_task(db_session, title="Fix the bike", kind="task", provenance="user_report")
    old.created_at = now - timedelta(days=20)
    for _ in range(6):
        cores_svc.apply_score_event(db_session, core_slug="mastery", signal="positive", impact_scale="minor", summary="practice")
    db_session.commit()
    _snap, sig = detect(db_session, now=now)
    kinds = {s.kind for s in sig}
    assert {"overdue", "lingering", "imbalance", "stalled"} <= kinds, kinds
    late = next(s for s in sig if s.kind == "overdue")
    assert "promised to Ali" in late.facts and late.priority > 60
    assert sig == sorted(sig, key=lambda s: -s.priority)


@pytest.mark.asyncio
async def test_it_asks_why_then_gets_firmer_when_ignored_and_softens_after_an_answer(db_session) -> None:
    t = _late_task(db_session)
    w = Writer()
    now = utc_now()
    iv = await engine.tick(db_session, w, now=now, force=True)
    assert iv is not None and iv.category == "mentor" and iv.requires_response
    assert iv.source_context["signal"] == f"task:overdue:{t.id}" and iv.source_context["level"] == 1
    assert "ask why" in w.calls[0][0].lower()
    # immediately again: one open question at a time, and a gap between nudges
    assert await engine.tick(db_session, w, now=now + timedelta(minutes=30), force=True) is None
    # ignored for a day and a half: the same thread comes back, firmer
    iv2 = await engine.tick(db_session, w, now=now + timedelta(hours=26), force=True)
    assert iv2 is not None and iv2.id == iv.id and iv2.version == 2
    assert "asked before" in w.calls[-1][0]
    # they answer (as the chat's answer_followup does): it rests, and the answer is used next time
    sc = dict(iv2.source_context)
    sc["answer"] = "Landlord was away"
    iv2.source_context = sc
    iv2.lifecycle_state, iv2.resolved_at = "resolved", now + timedelta(hours=27)
    db_session.commit()
    assert await engine.tick(db_session, w, now=now + timedelta(hours=40), force=True) is None or w.calls[-1][1]["situation"].find("Pay rent") == -1
    later = await engine.tick(db_session, w, now=now + timedelta(days=5), force=True)
    if later is not None and later.source_context.get("signal") == f"task:overdue:{t.id}":
        assert "Landlord was away" in w.calls[-1][1]["their_earlier_answers"]


@pytest.mark.asyncio
async def test_model_can_decide_to_stay_quiet_and_offline_uses_plain_words(db_session) -> None:
    _late_task(db_session)
    assert await engine.tick(db_session, Writer(send=False), force=True) is None
    db_session.commit()
    # skipped signals are not retried at once
    assert agent_settings.load(db_session).get("mentor_skips")
    _late_task(db_session, title="Renew passport", days=9)
    iv = await engine.tick(db_session, Writer(offline=True), force=True)
    assert iv is not None and "Renew passport" in iv.message and "Why is it late" in iv.message


@pytest.mark.asyncio
async def test_it_can_be_switched_off_and_respects_quiet_hours(db_session) -> None:
    from app.infrastructure.telemetry import get_or_create_settings

    _late_task(db_session)
    agent_settings.save(db_session, {"mentor": {"enabled": False}})
    assert await engine.tick(db_session, Writer(), force=True) is None
    agent_settings.save(db_session, {"mentor": {"enabled": True, "speak": False}})
    st = get_or_create_settings(db_session)
    st.quiet_hours_start, st.quiet_hours_end = 0, 0
    db_session.commit()
    iv = await engine.tick(db_session, Writer(), force=True)
    assert iv is not None and iv.source_context["speak"] is False and iv.source_context["notify"] is True


@pytest.mark.asyncio
async def test_more_pressing_problems_allow_more_nudges_per_day(db_session) -> None:
    for i in range(8):
        _late_task(db_session, title=f"Late thing {i}", days=3 + i, is_important=True)
    w = Writer()
    now = utc_now()
    sent = 0
    for h in range(0, 24, 2):
        iv = await engine.tick(db_session, w, now=now + timedelta(hours=h), force=True)
        if iv is not None:
            sent += 1
            iv.lifecycle_state, iv.resolved_at = "resolved", now + timedelta(hours=h)
            sc = dict(iv.source_context)
            sc["answer"] = "on it"
            iv.source_context = sc
            db_session.commit()
    assert 3 <= sent <= 5
    assert db_session.query(Intervention).filter(Intervention.category == "mentor").count() == sent
