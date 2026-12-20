"""`Rule > X` must only be offered to the model (and used as its example) when the message is about that rule."""
from __future__ import annotations

import pytest

from app.agent.runtime import orchestrator
from app.chat import service as chat_svc
from app.config import settings
from app.identity import service as identity_svc
from app.infrastructure.models import ConstitutionRule
from test_ongoing_extraction_and_refs import _MultiItemStubProvider


async def _prompt_for(db_session, monkeypatch, message: str) -> str:
    monkeypatch.setattr(settings, "semantic_pipeline_mode", "v2")
    identity_svc.get_or_create_profile(db_session)
    identity_svc.update_agent_preferences(db_session, {"include_references": True}, actor="test")
    if not db_session.query(ConstitutionRule).filter_by(title="No Music").first():
        db_session.add(
            ConstitutionRule(
                title="No Music", description="No music while working", rule_type="explicit_prohibition",
                scope={}, active=True, user_approved=True,
            )
        )
    conv, _ = chat_svc.ensure_daily_conversation(db_session)
    provider = _MultiItemStubProvider(router_groups=["SELF"], extraction_candidates=[])
    await orchestrator.handle_chat_message(db_session, content=message, conversation_id=conv.id, provider=provider)
    return provider.text_prompts[-1][0] if provider.text_prompts else ""


@pytest.mark.asyncio
async def test_unrelated_rule_is_not_listed_or_used_as_the_example(db_session, monkeypatch) -> None:
    prompt = await _prompt_for(db_session, monkeypatch, "I want to work on self-improvement and plan my week around my projects")
    assert "Rule > No Music" not in prompt


@pytest.mark.asyncio
async def test_rule_is_listed_when_the_message_mentions_its_words(db_session, monkeypatch) -> None:
    prompt = await _prompt_for(db_session, monkeypatch, "Is it ok to put some music on while I code?")
    assert "`Rule > No Music`" in prompt
    assert "for example `Rule > No Music`" not in prompt  # a rule is never the prompt's example


@pytest.mark.asyncio
async def test_rule_is_listed_when_the_user_asks_about_rules(db_session, monkeypatch) -> None:
    prompt = await _prompt_for(db_session, monkeypatch, "What are my rules right now?")
    assert "`Rule > No Music`" in prompt
