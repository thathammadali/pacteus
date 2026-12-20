"""Tests for temporal awareness across LLM stages/proactive jobs and clean inline tag normalization."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.application.time_context import (
    compute_time_question_facts,
    format_local_clock,
    format_local_day_time,
    format_message_timestamp,
    format_relative_datetime,
    format_time_until_midnight,
)
from app.chat import service as chat_svc
from app.config import settings
from app.identity import service as identity_svc
from app.infrastructure.models import Intervention, Message, Reminder
from app.jobs import workflow_runtime as wf_rt
from app.memory import knowledge_index
from app.reminders import service as reminders_svc
from app.tasks import service as tasks_svc


class _RecordingProvider:
    def __init__(self, reply_text: str = "Got it. Let's focus on today's priorities. `Core > Health`") -> None:
        self.reply_text = reply_text
        self.json_calls: list[dict[str, Any]] = []
        self.text_prompts: list[tuple[str, str]] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="recording", model="test-qwen3.5-4b")

    async def complete_json(
        self,
        *,
        capability: str,
        system_prompt: str,
        user_payload: dict[str, Any],
        json_schema: dict[str, Any],
        demos: list[dict[str, Any]] | None = None,
        temperature: float = 0.0,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.json_calls.append(
            {
                "capability": capability,
                "system_prompt": system_prompt,
                "user_payload": user_payload,
            }
        )
        if capability == "domain_router":
            return ProviderResponse(
                content={
                    "turn_kind": "conversation",
                    "routing_groups": [],
                    "pending_question_answered": False,
                    "explicit_memory_request": False,
                    "needs_clarification": False,
                },
                model="recording",
                latency_ms=4.0,
                prompt_tokens=80,
                completion_tokens=20,
            )
        return ProviderResponse(
            content={"intents": ["general_chat"], "needs_clarification": False},
            model="recording",
            latency_ms=4.0,
            prompt_tokens=80,
            completion_tokens=20,
        )

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        self.text_prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content=self.reply_text, model="recording", latency_ms=5.0)


def test_time_context_formatting_in_karachi_timezone() -> None:
    tz = ZoneInfo("Asia/Karachi")
    # 2026-12-17 22:53 Asia/Karachi (UTC+5) == 17:53 UTC
    now = datetime(2026, 12, 17, 22, 53, tzinfo=tz).astimezone(timezone.utc)

    clock = format_local_clock(now, "Asia/Karachi")
    assert clock == "Thursday, 2026-12-17 22:53 Asia/Karachi (night)"

    just_now_ts = format_message_timestamp(now - timedelta(seconds=20), now, "Asia/Karachi")
    assert just_now_ts == "[22:52 · just now]"

    mins_ago_ts = format_message_timestamp(now - timedelta(minutes=14), now, "Asia/Karachi")
    assert mins_ago_ts == "[22:39 · 14m ago]"

    hours_ago_ts = format_message_timestamp(now - timedelta(hours=2, minutes=3), now, "Asia/Karachi")
    assert hours_ago_ts == "[20:50 · 2h 3m ago]"

    yesterday_ts = format_message_timestamp(
        datetime(2026, 12, 16, 21, 15, tzinfo=tz).astimezone(timezone.utc), now, "Asia/Karachi"
    )
    assert yesterday_ts == "[Yesterday 21:15]"

    rem_2130 = datetime(2026, 12, 17, 21, 30, tzinfo=tz).astimezone(timezone.utc)
    assert format_relative_datetime(rem_2130, now, "Asia/Karachi", past_label="ALREADY PASSED") == (
        "ALREADY PASSED 1h 23m ago (today at 21:30)"
    )

    overdue_task = datetime(2026, 12, 17, 20, 0, tzinfo=tz).astimezone(timezone.utc)
    assert format_relative_datetime(overdue_task, now, "Asia/Karachi", past_label="OVERDUE") == (
        "OVERDUE by 2h 53m (today at 20:00)"
    )

    tomorrow_10 = datetime(2026, 12, 18, 10, 0, tzinfo=tz).astimezone(timezone.utc)
    assert format_local_day_time(tomorrow_10, now, "Asia/Karachi") == "tomorrow at 10:00"
    assert format_relative_datetime(tomorrow_10, now, "Asia/Karachi") == "tomorrow at 10:00 (in 11h 7m)"


def test_normalize_reference_tags_cleans_spaces_and_double_backticks() -> None:
    assert (
        orchestrator._normalize_reference_tags("Check ` Core > Health ` and `` `Rule > No Music` `` now.")
        == "Check `Core > Health` and `Rule > No Music` now."
    )
    assert (
        orchestrator._normalize_reference_tags("Mentioned `[core: discipline]` alongside ` Memory >   Sleep  Schedule `.")
        == "Mentioned `Core > discipline` alongside `Memory > Sleep Schedule`."
    )
    # Normal inline code must remain untouched
    assert (
        orchestrator._normalize_reference_tags("Run `git status` or compare `a > b` locally.")
        == "Run `git status` or compare `a > b` locally."
    )


@pytest.mark.asyncio
async def test_handle_chat_message_injects_time_timestamps_passed_reminders_and_tomorrow_tasks(
    db_session,
    monkeypatch,
) -> None:
    tz = ZoneInfo("Asia/Karachi")
    now_local = datetime(2026, 12, 17, 22, 53, tzinfo=tz)
    now_utc = now_local.astimezone(timezone.utc)

    profile = identity_svc.get_or_create_profile(db_session)
    profile.timezone = "Asia/Karachi"
    db_session.flush()

    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")
    monkeypatch.setattr(orchestrator, "utc_now", lambda: now_utc)
    monkeypatch.setattr("app.semantic.router.service.utc_now", lambda: now_utc)
    monkeypatch.setattr("app.semantic.extraction.service.utc_now", lambda: now_utc)

    conv, _ = chat_svc.ensure_daily_conversation(db_session, now_utc=now_utc)

    # Seed an earlier message from 20:50 local time mentioning 21:30
    earlier_ts = datetime(2026, 12, 17, 20, 50, tzinfo=tz).astimezone(timezone.utc)
    msg_old = Message(
        conversation_id=conv.id,
        role="user",
        content="Spending time with family until 21:30, remind me then.",
        created_at=earlier_ts,
    )
    db_session.add(msg_old)
    db_session.flush()

    # Seed a triggered/passed 21:30 reminder
    rem_passed = Reminder(
        title="Resume focus after family time",
        remind_at=datetime(2026, 12, 17, 21, 30, tzinfo=tz).astimezone(timezone.utc),
        triggered_at=datetime(2026, 12, 17, 21, 30, tzinfo=tz).astimezone(timezone.utc),
        status="triggered",
        urgency="medium",
    )
    db_session.add(rem_passed)
    db_session.flush()

    # Seed an open task due tomorrow at 10:00
    tasks_svc.create_task(
        db_session,
        title="Send CSS slides to Wing Heads",
        due_at=datetime(2026, 12, 18, 10, 0, tzinfo=tz).astimezone(timezone.utc),
    )

    provider = _RecordingProvider(reply_text="Welcome back — 21:30 already passed. Focus on ` Core > Health ` tomorrow.")
    out = await orchestrator.handle_chat_message(
        db_session,
        content="Alright, what should I look at now?",
        conversation_id=conv.id,
        provider=provider,
    )

    # No reference list was offered this turn, so the model's tag is reduced to its plain label (never a dangling or invented tag);
    # tag spacing normalisation itself is covered by test_normalize_reference_tags above.
    assert out["assistant_message"].content == "Welcome back — 21:30 already passed. Focus on Health tomorrow."

    assert provider.text_prompts, "Expected reply composition complete_text call"
    sys_prompt, user_prompt = provider.text_prompts[-1]

    # System prompt carries exact local clock, temporal rules, passed reminder, and tomorrow's task
    assert "Current Local Time: Thursday, 2026-12-17 22:53 Asia/Karachi (night)" in sys_prompt
    assert "NEVER refer to any time earlier than Current Local Time" in sys_prompt
    assert "Recently Triggered / Already Passed Reminders (DO NOT treat as upcoming):" in sys_prompt
    assert "Resume focus after family time (ALREADY PASSED 1h 23m ago (today at 21:30)" in sys_prompt
    assert "Upcoming & Overdue Tasks (next 48h):" in sys_prompt
    assert "Send CSS slides to Wing Heads" in sys_prompt
    assert "tomorrow at 10:00 (in 11h 7m)" in sys_prompt

    # Conversation history prompt includes local message timestamps
    assert "[20:50 · 2h 3m ago] user: Spending time with family until 21:30" in user_prompt
    assert "[22:53 · just now] user: Alright, what should I look at now?" in user_prompt

    # Stage 1 Router received current_local_time and timestamped recent_messages
    router_calls = [c for c in provider.json_calls if c["capability"] == "domain_router"]
    assert len(router_calls) == 1
    r_ctx = router_calls[0]["user_payload"]["context"]
    assert r_ctx["current_local_time"] == "Thursday, 2026-12-17 22:53 Asia/Karachi (night)"
    assert r_ctx["recent_messages"][0]["at"] == "[20:50 · 2h 3m ago]"


def test_live_digest_and_deadline_monitor_handle_tomorrow_and_overdue_tasks(db_session) -> None:
    tz = ZoneInfo("Asia/Karachi")
    now_local = datetime(2026, 12, 17, 22, 53, tzinfo=tz)
    now_utc = now_local.astimezone(timezone.utc)

    profile = identity_svc.get_or_create_profile(db_session)
    profile.timezone = "Asia/Karachi"
    db_session.flush()

    tasks_svc.create_task(
        db_session,
        title="Prepare tomorrow sprint notes",
        due_at=datetime(2026, 12, 18, 9, 30, tzinfo=tz).astimezone(timezone.utc),
    )
    tasks_svc.create_task(
        db_session,
        title="Submit lab form",
        due_at=datetime(2026, 12, 17, 20, 0, tzinfo=tz).astimezone(timezone.utc),
    )
    reminders_svc.create_reminder(
        db_session,
        title="Morning standup check",
        remind_at=datetime(2026, 12, 18, 9, 0, tzinfo=tz).astimezone(timezone.utc),
    )

    digest = knowledge_index.build_live_today_digest(db_session, tz_name="Asia/Karachi", now=now_utc)
    assert "Current Local Time: Thursday, 2026-12-17 22:53 Asia/Karachi (night)" in digest["text"]
    assert "Prepare tomorrow sprint notes (tomorrow at 09:30" in digest["text"]
    assert "Submit lab form (OVERDUE by 2h 53m" in digest["text"]
    assert "Morning standup check (tomorrow at 09:00" in digest["text"]

    wf2 = wf_rt.WorkflowRecord(
        workflow_id="wf-time-awareness-exact",
        workflow_type="deadline_monitor",
        status="running",
        current_step="init",
        record_refs={},
        state_data={},
    )
    db_session.add(wf2)
    db_session.flush()
    wf_rt.advance_workflow(db_session, wf2, now_utc=now_utc)

    ivs = db_session.query(Intervention).filter(Intervention.category == "deadline").all()
    msgs = [iv.message for iv in ivs]
    assert any("tomorrow at 09:30" in m and "`Task > Prepare tomorrow sprint notes`" in m for m in msgs)
    assert any("OVERDUE by 2h 53m (today at 20:00)" in m and "`Task > Submit lab form`" in m for m in msgs)
    assert "Time Left Today: 1h 7m until midnight (Friday, 2026-12-18 00:00)" in digest["text"]


def test_precomputed_time_left_and_clock_deltas() -> None:
    tz = ZoneInfo("Asia/Karachi")
    now_2315 = datetime(2026, 12, 17, 23, 15, 42, tzinfo=tz).astimezone(timezone.utc)
    now_2253 = datetime(2026, 12, 17, 22, 53, 10, tzinfo=tz).astimezone(timezone.utc)

    assert format_time_until_midnight(now_2315, "Asia/Karachi") == "45m until midnight (Friday, 2026-12-18 00:00)"
    assert format_time_until_midnight(now_2253, "Asia/Karachi") == "1h 7m until midnight (Friday, 2026-12-18 00:00)"

    q_next_day = compute_time_question_facts(
        "Alright so what time is it now? How much time we got till next day?",
        now_2315,
        "Asia/Karachi",
    )
    assert any("45m until midnight (Friday, 2026-12-18 00:00)" in item for item in q_next_day)

    q_until = compute_time_question_facts("How long until 02:30?", now_2315, "Asia/Karachi")
    assert q_until == ["Exact time until 02:30 (tomorrow at 02:30): 3h 15m"]

    q_since = compute_time_question_facts("How long since 21:30?", now_2315, "Asia/Karachi")
    assert q_since == ["Exact time elapsed since 21:30 (today at 21:30): 1h 45m"]


@pytest.mark.asyncio
async def test_handle_chat_message_injects_time_left_today_and_precomputed_question_facts(
    db_session,
    monkeypatch,
) -> None:
    tz = ZoneInfo("Asia/Karachi")
    now_utc = datetime(2026, 12, 17, 23, 15, tzinfo=tz).astimezone(timezone.utc)

    profile = identity_svc.get_or_create_profile(db_session)
    profile.timezone = "Asia/Karachi"
    db_session.flush()

    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")
    monkeypatch.setattr(orchestrator, "utc_now", lambda: now_utc)
    monkeypatch.setattr("app.semantic.router.service.utc_now", lambda: now_utc)
    monkeypatch.setattr("app.semantic.extraction.service.utc_now", lambda: now_utc)

    conv, _ = chat_svc.ensure_daily_conversation(db_session, now_utc=now_utc)
    provider = _RecordingProvider(reply_text="It is 23:15; there are 45 minutes left until tomorrow.")

    await orchestrator.handle_chat_message(
        db_session,
        content="Alright so what time is it now? How much time we got till next day?",
        conversation_id=conv.id,
        provider=provider,
    )

    sys_prompt, _ = provider.text_prompts[-1]
    assert "Current Local Time: Thursday, 2026-12-17 23:15 Asia/Karachi (night)" in sys_prompt
    assert "Time Left Today: 45m until midnight (Friday, 2026-12-18 00:00)" in sys_prompt
    assert "Pre-Calculated Time Facts (use verbatim — NEVER do mental clock math):" in sys_prompt
    assert "Exact time remaining until tomorrow / midnight: 45m until midnight" in sys_prompt
    assert "NEVER do mental clock arithmetic yourself" in sys_prompt
