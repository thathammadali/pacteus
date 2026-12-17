"""Tests for live in-place pending proposal updates, draft withdrawals, and structured Task subtasks."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.infrastructure.db import get_db
from app.main import app
from app.tasks import service as tasks_svc


class ScriptedLiveProposalProvider:
    def __init__(self, turns: list[dict[str, Any]]) -> None:
        self.turns = turns
        self.idx = -1
        self.text_prompts: list[tuple[str, str]] = []

    def next_turn(self) -> None:
        self.idx += 1

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="fake", model="fake-model")

    async def complete_json(self, *, capability: str, user_payload: dict[str, Any], **_kwargs: Any) -> ProviderResponse:
        cfg = self.turns[self.idx]
        resp = cfg[capability]
        if callable(resp):
            resp = resp(user_payload)
        return ProviderResponse(content=resp, model="fake-model", latency_ms=2.0)

    async def complete_text(self, *, system_prompt: str, user_prompt: str, **_kwargs: Any) -> ProviderResponse:
        self.text_prompts.append((system_prompt, user_prompt))
        cfg = self.turns[self.idx]
        reply = cfg.get("reply", "Acknowledged.")
        if callable(reply):
            reply = reply(system_prompt, user_prompt)
        return ProviderResponse(content=reply, model="fake-model", latency_ms=2.0)


@pytest.mark.asyncio
async def test_cancelling_unapproved_pending_task_withdraws_it_without_orphan_cancel(db_session) -> None:
    provider = ScriptedLiveProposalProvider(
        [
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "intention",
                            "target_ref": None,
                            "description": "task due tomorrow",
                            "due_phrase": "tomorrow",
                            "counterparty": None,
                            "quadrant": None,
                            "is_important": False,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
                "reply": "Added a task due tomorrow for your approval. Can you share more details?",
            },
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "cancellation",
                            "target_ref": None,
                            "description": "task due tomorrow",
                            "due_phrase": None,
                            "counterparty": None,
                            "quadrant": None,
                            "is_important": False,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
                "reply": "Got it — I've withdrawn that pending task draft.",
            },
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(db_session, content="I have a task due tomorrow", provider=provider)
    cid = t1["conversation_id"]
    assert len(t1["proposals"]) == 1
    create_prop = t1["proposals"][0]
    assert create_prop.command_type == "tasks.create"
    assert create_prop.status == "pending_approval"

    # Turn 2: exact user phrase retracting the unapproved task
    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Task due tomorrow is cancelled because no tasks are currently due.",
        provider=provider,
    )

    all_props = orchestrator.list_proposals(db_session, conversation_id=cid)
    assert len(all_props) == 1
    assert all_props[0].id == create_prop.id
    assert all_props[0].status == "rejected"
    assert "withdrawn" in all_props[0].rationale.lower()
    assert not any(p.command_type == "tasks.cancel" for p in all_props)
    assert tasks_svc.list_tasks(db_session) == []


@pytest.mark.asyncio
async def test_live_task_proposal_updates_title_and_ai_subtasks_in_place(db_session) -> None:
    provider = ScriptedLiveProposalProvider(
        [
            # Turn 1: initial vague task
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "intention",
                            "target_ref": None,
                            "description": "Task due tomorrow",
                            "due_phrase": "tomorrow",
                            "counterparty": None,
                            "quadrant": None,
                            "is_important": False,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
                "reply": "Can you tell me more about it?",
            },
            # Turn 2: user clarifies topic -> updates pending proposal IN PLACE, zero Update cards
            {
                "intent_routing": {"intents": ["assistant_reply"], "needs_clarification": False},
                "context_sync": lambda payload: {
                    "organizations": [],
                    "people": [],
                    "ongoing_items": [],
                    "task_updates": [
                        {
                            "target_task_id": None,
                            "target_proposal_id": payload["context"]["pending_task_proposals"][0]["proposal_id"],
                            "title": "Task related to XYZ",
                            "description": "Work related to XYZ",
                            "counterparty": None,
                            "organization_name": None,
                            "due_phrase": None,
                        }
                    ],
                },
                "memory_extraction": {"memories": []},
                "reply": "Alright, what are the steps we need to do in it? Or do you want me to help with it?",
            },
            # Turn 3: user accepts help -> AI generates numbered steps -> merged into pending proposal subtasks
            {
                "intent_routing": {"intents": ["assistant_reply"], "needs_clarification": False},
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
                "memory_extraction": {"memories": []},
                "reply": (
                    "Here are concrete steps to tackle Task related to XYZ:\n"
                    "1. Gather XYZ requirements\n"
                    "2. Draft the core XYZ outline\n"
                    "3. Review and finalize before tomorrow"
                ),
            },
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(db_session, content="I have a task due tomorrow", provider=provider)
    cid = t1["conversation_id"]
    p1 = t1["proposals"][0]
    assert p1.revision_count == 1

    # Turn 2
    provider.next_turn()
    t2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Yes, it's related to XYZ",
        provider=provider,
    )
    all_props_t2 = orchestrator.list_proposals(db_session, conversation_id=cid)
    assert len(all_props_t2) == 1
    assert all_props_t2[0].id == p1.id
    assert all_props_t2[0].arguments_json["title"] == "Task related to XYZ"
    assert all_props_t2[0].revision_count == 2
    assert not any(p.command_type == "tasks.update" for p in all_props_t2)
    assert t2["assistant_message"].content.startswith("Alright, what are the steps")

    # Turn 3
    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Yeah, sure. Help me with it",
        provider=provider,
    )
    sys_prompt, _ = provider.text_prompts[-1]
    assert "breaking down their pending task 'Task related to XYZ'" in sys_prompt

    all_props_t3 = orchestrator.list_proposals(db_session, conversation_id=cid)
    assert len(all_props_t3) == 1
    assert all_props_t3[0].id == p1.id
    assert all_props_t3[0].revision_count == 3
    assert [s["title"] for s in all_props_t3[0].arguments_json["subtasks"]] == [
        "Gather XYZ requirements",
        "Draft the core XYZ outline",
        "Review and finalize before tomorrow",
    ]
    assert len(all_props_t3[0].revision_history) == 2
    assert tasks_svc.list_tasks(db_session) == []

    # Final explicit approval creates ONE Task with title, due_at, and structured subtasks
    orchestrator.approve_proposal(db_session, p1.id)
    db_session.commit()
    tasks = tasks_svc.list_tasks(db_session)
    assert len(tasks) == 1
    assert tasks[0].title == "Task related to XYZ"
    assert tasks[0].due_at is not None
    assert len(tasks[0].subtasks) == 3
    assert tasks[0].subtasks[0] == {"title": "Gather XYZ requirements", "done": False}

    # Toggle a subtask via PATCH /api/v1/tasks/{id}
    def _override_db():
        yield db_session

    app.dependency_overrides[get_db] = _override_db
    try:
        client = TestClient(app)
        updated_subs = [{**tasks[0].subtasks[0], "done": True}, *tasks[0].subtasks[1:]]
        patch_res = client.patch(f"/api/v1/tasks/{tasks[0].id}", json={"subtasks": updated_subs})
        assert patch_res.status_code == 200
        assert patch_res.json()["subtasks"][0]["done"] is True
    finally:
        app.dependency_overrides.pop(get_db, None)


@pytest.mark.asyncio
async def test_live_updates_across_finance_goals_memories_and_approved_task_edits(db_session) -> None:
    provider = ScriptedLiveProposalProvider(
        [
            # 1. Ambiguous expense -> needs_clarification
            {
                "intent_routing": {"intents": ["transaction"], "needs_clarification": True},
                "finance_extraction": {
                    "transactions": [
                        {
                            "operation": "record",
                            "type": "expense",
                            "amount_text": None,
                            "currency": "PKR",
                            "category": "food",
                            "date_phrase": "today",
                            "needs_clarification": True,
                        }
                    ]
                },
            },
            # 2. User clarifies amount -> updates SAME finance proposal in place
            {
                "intent_routing": {"intents": ["transaction"], "needs_clarification": False},
                "finance_extraction": {
                    "transactions": [
                        {
                            "operation": "record",
                            "type": "expense",
                            "amount_text": "1,250",
                            "currency": "PKR",
                            "category": "food",
                            "date_phrase": "today",
                            "needs_clarification": False,
                        }
                    ]
                },
            },
            # 3. Goal created
            {
                "intent_routing": {"intents": ["goal"], "needs_clarification": False},
                "goal_extraction": {
                    "items": [
                        {
                            "kind": "new_goal",
                            "title": "Master Houdini",
                            "target_phrase": "next month",
                            "milestones": ["Complete SOPs"],
                            "goal_id": None,
                            "progress": None,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
            # 4. Add milestone to pending goal -> updates SAME goals.create proposal in place
            {
                "intent_routing": {"intents": ["goal"], "needs_clarification": False},
                "goal_extraction": {
                    "items": [
                        {
                            "kind": "milestone_added",
                            "title": "Build VEX particle reel",
                            "target_phrase": None,
                            "milestones": [],
                            "goal_id": None,
                            "progress": None,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
            # 5. Memory created
            {
                "intent_routing": {"intents": ["memory_management"], "needs_clarification": False},
                "memory_extraction": {
                    "memories": [
                        {
                            "category": "identity_preference",
                            "statement": "User prefers morning work blocks",
                            "basis": "user_stated",
                            "action": "add",
                            "target_id": None,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
            # 6. Memory refined -> updates SAME memory.add proposal in place
            {
                "intent_routing": {"intents": ["memory_management"], "needs_clarification": False},
                "memory_extraction": {
                    "memories": [
                        {
                            "category": "identity_preference",
                            "statement": "User prefers deep work blocks from 8 AM to 11 AM",
                            "basis": "user_stated",
                            "action": "update",
                            "target_id": None,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(db_session, content="I bought dinner today", provider=provider)
    cid = t1["conversation_id"]
    fin_p = [p for p in t1["proposals"] if p.command_type == "finance.record_transaction"][0]
    assert fin_p.status == "needs_clarification"

    provider.next_turn()
    await orchestrator.handle_chat_message(db_session, conversation_id=cid, content="It was 1,250 PKR", provider=provider)
    fin_props = [p for p in orchestrator.list_proposals(db_session, conversation_id=cid) if p.command_type == "finance.record_transaction"]
    assert len(fin_props) == 1
    assert fin_props[0].id == fin_p.id
    assert fin_props[0].status == "pending_approval"
    assert fin_props[0].arguments_json["amount_minor"] == 125_000
    assert fin_props[0].revision_count == 2

    provider.next_turn()
    await orchestrator.handle_chat_message(db_session, conversation_id=cid, content="Goal: Master Houdini next month", provider=provider)
    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Also add milestone Build VEX particle reel to that goal",
        provider=provider,
    )
    goal_props = [p for p in orchestrator.list_proposals(db_session, conversation_id=cid) if p.command_type == "goals.create"]
    assert len(goal_props) == 1
    assert goal_props[0].revision_count == 2
    assert goal_props[0].arguments_json["milestones"] == ["Complete SOPs", "Build VEX particle reel"]

    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session, conversation_id=cid, content="Remember that I prefer morning work blocks", provider=provider
    )
    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session, conversation_id=cid, content="Actually change that memory to 8 AM to 11 AM deep work blocks", provider=provider
    )
    mem_props = [p for p in orchestrator.list_proposals(db_session, conversation_id=cid) if p.command_type == "memory.add"]
    assert len(mem_props) == 1
    assert mem_props[0].revision_count == 2
    assert "8 AM to 11 AM" in mem_props[0].arguments_json["statement"]


@pytest.mark.asyncio
async def test_pending_task_refinement_never_spawns_update_on_stale_open_task(db_session) -> None:
    from app.application.parsers.date_resolver import resolve_date_phrase
    from app.config import settings
    from app.infrastructure.db import utc_now

    # Pre-populate an older approved Task ("task due tomorrow") with due_at tomorrow 18:00,
    # mimicking SQLite naive datetime round-trip.
    due_resolved = resolve_date_phrase("tomorrow", utc_now(), settings.default_timezone)
    stale_task = tasks_svc.create_task(
        db_session,
        title="task due tomorrow",
        due_at=due_resolved.dt,
        is_important=True,
        is_urgent_override=False,
    )
    db_session.commit()

    provider = ScriptedLiveProposalProvider(
        [
            # Turn 1: "I have a new task due tomorrow" + mis-targeted context_sync -> T1
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "intention",
                            "description": "new task due tomorrow",
                            "due_phrase": "tomorrow",
                            "counterparty": None,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": lambda _p: {
                    "organizations": [],
                    "people": [],
                    "ongoing_items": [],
                    "task_updates": [
                        {
                            "target_task_id": stale_task.id,
                            "target_proposal_id": None,
                            "title": "task due tomorrow",
                            "description": None,
                            "counterparty": None,
                            "organization_name": None,
                            "due_phrase": "tomorrow",
                        }
                    ],
                },
            },
            # Turn 2: "Actually it is to delegate some tasks to some people"
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "intention",
                            "description": "delegate some tasks to some people",
                            "due_phrase": "tomorrow",
                            "counterparty": None,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
            # Turn 3: "They are Wing Heads in a society where I am President"
            # context_sync erroneously emits target_task_id=stale_task.id and counterparty="User"
            {
                "intent_routing": {"intents": ["task_or_commitment", "general_chat"], "needs_clarification": False},
                "commitment_extraction": {"items": []},
                "context_sync": lambda _p: {
                    "organizations": [{"name": "Wing Heads in a society", "org_type": "society", "role": "President"}],
                    "people": [],
                    "ongoing_items": [],
                    "task_updates": [
                        {
                            "target_task_id": stale_task.id,
                            "target_proposal_id": None,
                            "title": "delegate some tasks to Wing Heads in a society",
                            "description": "Delegating tasks to members of the 'Wing Heads' society where user is President",
                            "counterparty": "User",
                            "organization_name": "Wing Heads in a society",
                            "due_phrase": None,
                        }
                    ],
                },
                "memory_extraction": {"memories": []},
            },
        ]
    )

    # Turn 1
    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(db_session, content="I have a new task due tomorrow", provider=provider)
    cid = t1["conversation_id"]
    all_t1 = orchestrator.list_proposals(db_session, conversation_id=cid)
    create_props_t1 = [p for p in all_t1 if p.command_type == "tasks.create"]
    update_props_t1 = [p for p in all_t1 if p.command_type == "tasks.update"]
    assert len(create_props_t1) == 1
    assert len(update_props_t1) == 0
    draft_id = create_props_t1[0].id
    assert create_props_t1[0].revision_count == 1

    # Turn 2
    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session, conversation_id=cid, content="Actually it is to delegate some tasks to some people", provider=provider
    )
    all_t2 = orchestrator.list_proposals(db_session, conversation_id=cid)
    create_props_t2 = [p for p in all_t2 if p.command_type == "tasks.create"]
    update_props_t2 = [p for p in all_t2 if p.command_type == "tasks.update"]
    assert len(create_props_t2) == 1
    assert create_props_t2[0].id == draft_id
    assert create_props_t2[0].revision_count == 2
    assert create_props_t2[0].arguments_json["title"] == "delegate some tasks to some people"
    assert len(update_props_t2) == 0

    # Turn 3
    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session, conversation_id=cid, content="They are Wing Heads in a society where I am President", provider=provider
    )
    all_t3 = orchestrator.list_proposals(db_session, conversation_id=cid)
    create_props_t3 = [p for p in all_t3 if p.command_type == "tasks.create"]
    update_props_t3 = [p for p in all_t3 if p.command_type == "tasks.update"]
    assert len(update_props_t3) == 0
    assert len(create_props_t3) == 1
    assert create_props_t3[0].id == draft_id
    assert create_props_t3[0].revision_count == 3
    assert create_props_t3[0].arguments_json["title"] == "delegate some tasks to Wing Heads in a society"
    assert create_props_t3[0].arguments_json.get("counterparty") != "User"
    assert create_props_t3[0].arguments_json.get("organization_name") == "Wing Heads in a society"


@pytest.mark.asyncio
async def test_explicit_update_to_distinct_open_task_still_targets_open_task_when_unrelated_pending_exists(db_session) -> None:
    open_t = tasks_svc.create_task(db_session, title="Prepare CreateX pitch deck", is_important=True)
    db_session.commit()

    provider = ScriptedLiveProposalProvider(
        [
            # Turn 1: Create unrelated pending task draft ("Buy groceries")
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "intention",
                            "description": "Buy groceries",
                            "due_phrase": "tomorrow",
                            "counterparty": None,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
            # Turn 2: Explicitly update "Prepare CreateX pitch deck" -> must create tasks.update on T1 and leave P1 untouched
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "task_update",
                            "target_ref": open_t.id,
                            "description": "Prepare CreateX pitch deck",
                            "due_phrase": "Friday",
                            "counterparty": None,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(db_session, content="Remind me to buy groceries tomorrow", provider=provider)
    cid = t1["conversation_id"]

    provider.next_turn()
    await orchestrator.handle_chat_message(
        db_session, conversation_id=cid, content="Move the CreateX pitch deck deadline to Friday", provider=provider
    )
    all_props = orchestrator.list_proposals(db_session, conversation_id=cid)
    creates = [p for p in all_props if p.command_type == "tasks.create"]
    updates = [p for p in all_props if p.command_type == "tasks.update"]
    assert len(creates) == 1
    assert creates[0].arguments_json["title"] == "Buy groceries"
    assert len(updates) == 1
    assert updates[0].status == "pending_approval"
    assert updates[0].arguments_json["task_id"] == open_t.id
    assert updates[0].arguments_json["due_phrase"] == "Friday"


@pytest.mark.asyncio
async def test_grounding_guard_and_meta_feedback_prevent_false_positives(db_session) -> None:
    from app.identity import service as identity_svc
    from app.ongoing import service as ongoing_svc
    from app.relationships import service as rel_svc

    provider = ScriptedLiveProposalProvider(
        [
            # Turn 1: User describes CSS delegation; LLM hallucinates CreateX Hackathon in both extractors
            {
                "intent_routing": {"intents": ["task_or_commitment", "assistant_reply"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "commitment",
                            "description": "Delegate CreateX Hackathon tasks to Wing Heads",
                            "due_phrase": "tomorrow",
                            "counterparty": "Wing Heads",
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {
                    "organizations": [{"name": "CSS", "org_type": "society", "role": "President"}],
                    "people": [],
                    "ongoing_items": [{"name": "CreateX Hackathon", "category": "event", "description": "Hackathon", "associated_people": [], "associated_orgs": ["CSS"]}],
                    "task_updates": [
                        {
                            "target_task_id": None,
                            "target_proposal_id": None,
                            "title": "Delegate CreateX planning",
                            "description": None,
                            "counterparty": None,
                            "organization_name": "CSS",
                            "due_phrase": None,
                        }
                    ],
                },
                "memory_extraction": {"memories": []},
            },
            # Turn 2: User tells assistant never to assume & always ask for clarification -> zero core/context/memory extraction
            {
                "intent_routing": {"intents": ["reflection_request"], "needs_clarification": False},
                "core_evidence_classification": {
                    "links": [{"core": "credibility", "signal": "positive"}, {"core": "discipline", "signal": "positive"}],
                    "needs_more_info": False,
                },
                "memory_extraction": {
                    "memories": [{"category": "identity_preference", "statement": "User prefers clarity.", "basis": "user_stated", "action": "add", "target_id": None}]
                },
            },
            # Turn 3: Pure question ("What are my current roles?") -> no meta-question memory stored
            {
                "intent_routing": {"intents": ["history_question"], "needs_clarification": False},
                "memory_extraction": {
                    "memories": [{"category": "identity_preference", "statement": "User wants to know their current roles.", "basis": "user_hypothesis", "action": "ask", "target_id": None}]
                },
            },
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(
        db_session,
        content="I have to delegate a task due tomorrow to Wing Heads in Computer Science Society (CSS). I'm the President of CSS.",
        provider=provider,
    )
    cid = t1["conversation_id"]
    assert not any("createx" in o.name.lower() for o in ongoing_svc.list_ongoing_items(db_session))
    assert not any("createx" in (p.arguments_json.get("title") or "").lower() for p in orchestrator.list_proposals(db_session, conversation_id=cid))
    assert any(o["name"] == "CSS" for o in rel_svc.list_organizations_with_commitments(db_session))

    provider.next_turn()
    t2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Adjust. And never assume stuff on your own from now on. Always ask me for clarification.",
        provider=provider,
    )
    assert t2["proposals"] == []
    assert not any(
        p.command_type == "cores.record_evidence" for p in orchestrator.list_proposals(db_session, conversation_id=cid)
    )
    prefs = identity_svc.get_agent_preferences(identity_svc.get_or_create_profile(db_session))
    assert any("ask for clarification" in r.lower() for r in prefs.get("custom_rules", []))

    provider.next_turn()
    t3 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="What are my current roles?",
        provider=provider,
    )
    assert not any(p.command_type == "memory.add" for p in t3["proposals"])


