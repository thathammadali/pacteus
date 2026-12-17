"""Tests for Chat -> Command Proposal pipeline, schema rejection, and offline fallback."""
from __future__ import annotations

from typing import Any

import pytest

from app.agent.providers.base import ProviderHealth, ProviderResponse, ProviderUnavailableError
from app.agent.runtime import orchestrator
from app.finance import service as finance_svc
from app.tasks import service as tasks_svc


class FakeProvider:
    def __init__(self, responses: dict[str, Any] | None = None, offline: bool = False) -> None:
        self.responses = responses or {}
        self.offline = offline
        self.text_prompts: list[tuple[str, str]] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=not self.offline, provider="fake", model="fake-model")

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
        if self.offline:
            raise ProviderUnavailableError("LM Studio offline")
        return ProviderResponse(content=self.responses[capability], model="fake-model", latency_ms=5.0)

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        if self.offline:
            raise ProviderUnavailableError("LM Studio offline")
        self.text_prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content="Acknowledged.", model="fake-model", latency_ms=5.0)


@pytest.mark.asyncio
async def test_chat_extracts_proposals_and_persists_only_after_approval(db_session) -> None:
    fake = FakeProvider(
        responses={
            "intent_routing": {
                "intents": ["task_or_commitment", "transaction"],
                "needs_clarification": False,
            },
            "commitment_extraction": {
                "items": [
                    {
                        "kind": "commitment",
                        "description": "Send slides to Ali",
                        "due_phrase": "tomorrow evening",
                        "counterparty": "Ali",
                        "needs_clarification": False,
                    }
                ]
            },
            "finance_extraction": {
                "transactions": [
                    {
                        "operation": "record",
                        "type": "income",
                        "amount_text": "15,000",
                        "currency": "PKR",
                        "category": "freelance",
                        "date_phrase": "today",
                        "needs_clarification": False,
                    }
                ]
            },
        }
    )

    turn = await orchestrator.handle_chat_message(
        db_session,
        content="I earned 15,000 PKR from freelancing today and I'll send the slides to Ali tomorrow evening",
        provider=fake,
    )
    assert turn["llm_offline"] is False
    assert len(turn["proposals"]) == 2
    assert all(p.status == "pending_approval" for p in turn["proposals"])

    # Nothing persisted to domain tables until approved
    assert len(tasks_svc.list_tasks(db_session)) == 0
    assert len(finance_svc.list_transactions(db_session)) == 0

    for p in turn["proposals"]:
        orchestrator.approve_proposal(db_session, p.id)

    tasks = tasks_svc.list_tasks(db_session)
    txs = finance_svc.list_transactions(db_session)
    assert len(tasks) == 1
    assert tasks[0].title == "Send slides to Ali"
    assert tasks[0].counterparty == "Ali"
    assert tasks[0].due_at is not None

    assert len(txs) == 1
    assert txs[0].amount_minor == 1_500_000
    assert txs[0].currency == "PKR"


@pytest.mark.asyncio
async def test_invalid_llm_schema_is_rejected_without_corrupting_db(db_session) -> None:
    bad_provider = FakeProvider(
        responses={
            "intent_routing": {"intents": ["not_a_valid_intent"], "needs_clarification": False},
        }
    )
    turn = await orchestrator.handle_chat_message(
        db_session,
        content="Test bad output",
        provider=bad_provider,
    )
    assert len(turn["proposals"]) == 0
    assert "trouble structuring" in turn["assistant_message"].content.lower()


@pytest.mark.asyncio
async def test_graceful_degradation_when_llm_offline(db_session) -> None:
    offline_provider = FakeProvider(offline=True)
    turn = await orchestrator.handle_chat_message(
        db_session,
        content="Hello offline mode",
        provider=offline_provider,
    )
    assert turn["llm_offline"] is True
    assert "unreachable" in turn["assistant_message"].content.lower()


@pytest.mark.asyncio
async def test_general_chat_and_preferences_reply_naturally_and_extract_memory(db_session) -> None:
    provider = FakeProvider(
        responses={
            "intent_routing": {"intents": ["general_chat"], "needs_clarification": True},
            "memory_extraction": {
                "memories": [
                    {
                        "category": "identity_preference",
                        "statement": "User likes 3D and tools like Blender and Houdini",
                        "basis": "user_stated",
                        "action": "add",
                        "target_id": None,
                    }
                ]
            },
        }
    )

    # 1. Greeting with general_chat + needs_clarification=True responds conversationally (not clarification spam)
    turn1 = await orchestrator.handle_chat_message(db_session, content="Hi", provider=provider)
    assert "could you clarify" not in turn1["assistant_message"].content.lower()
    assert turn1["assistant_message"].content == "Acknowledged."
    assert len(turn1["proposals"]) == 0

    # 2. Preference statement extracts a memory proposal AND gives a natural reply
    turn2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=turn1["conversation_id"],
        content="I like 3D and everything related to it like Blender, Houdini, etc.",
        provider=provider,
    )
    assert "could you clarify" not in turn2["assistant_message"].content.lower()
    assert len(turn2["proposals"]) == 1
    assert turn2["proposals"][0].command_type == "memory.add"
    assert "Blender" in turn2["proposals"][0].arguments_json["statement"]
    last_sys, _ = provider.text_prompts[-1]
    assert "follow-up question" in last_sys.lower()

    # 3. Approve memory, then check casual small-talk doesn't shoehorn unrelated 3D memory into system prompt
    orchestrator.approve_proposal(db_session, turn2["proposals"][0].id)
    await orchestrator.handle_chat_message(
        db_session,
        conversation_id=turn1["conversation_id"],
        content="So how are you doing?",
        provider=provider,
    )
    casual_sys, _ = provider.text_prompts[-1]
    assert "relevant user memory:" not in casual_sys.lower()


@pytest.mark.asyncio
async def test_empty_conversations_hidden_from_list_until_first_message(db_session) -> None:
    empty_conv = orchestrator.get_or_create_conversation(db_session, None)
    assert empty_conv.title == "Pacteus Chat"
    assert orchestrator.list_conversations(db_session) == []

    fake = FakeProvider(responses={"intent_routing": {"intents": ["general_chat"], "needs_clarification": False}})
    await orchestrator.handle_chat_message(db_session, conversation_id=empty_conv.id, content="First real message", provider=fake)
    convs = orchestrator.list_conversations(db_session)
    assert len(convs) == 1
    assert convs[0].id == empty_conv.id


@pytest.mark.asyncio
async def test_delete_conversation_impact_and_cascades_linked_domain_records(db_session) -> None:
    from fastapi.testclient import TestClient

    from app.infrastructure.db import get_db
    from app.main import create_app
    from app.memory import service as memory_svc

    fake = FakeProvider(
        responses={
            "intent_routing": {
                "intents": ["task_or_commitment", "transaction", "memory_management"],
                "needs_clarification": False,
            },
            "commitment_extraction": {
                "items": [
                    {
                        "kind": "commitment",
                        "description": "Send Blender reel to Sara",
                        "due_phrase": "tomorrow",
                        "counterparty": "Sara",
                        "needs_clarification": False,
                    }
                ]
            },
            "finance_extraction": {
                "transactions": [
                    {
                        "operation": "record",
                        "type": "expense",
                        "amount_text": "2000",
                        "currency": "PKR",
                        "category": "shopping",
                        "date_phrase": "today",
                        "needs_clarification": False,
                    }
                ]
            },
            "memory_extraction": {
                "memories": [
                    {
                        "category": "identity_preference",
                        "statement": "User prefers Blender for 3D work",
                        "basis": "user_stated",
                        "action": "add",
                        "target_id": None,
                    }
                ]
            },
        }
    )

    turn = await orchestrator.handle_chat_message(
        db_session,
        content="I prefer Blender for 3D, spent 2000 PKR today, and I'll send the Blender reel to Sara tomorrow.",
        provider=fake,
    )
    cid = turn["conversation_id"]
    for p in turn["proposals"]:
        orchestrator.approve_proposal(db_session, p.id)
    db_session.commit()

    assert len(memory_svc.list_memories(db_session)) == 1
    assert len(tasks_svc.list_tasks(db_session)) == 1
    assert len(finance_svc.list_transactions(db_session)) == 1

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    impact_res = client.get(f"/api/v1/chat/conversations/{cid}/delete-impact")
    assert impact_res.status_code == 200
    impact = impact_res.json()
    assert impact["messages"] == 2
    assert impact["linked_records"]["memories"] == 1
    assert impact["linked_records"]["tasks"] == 1
    assert impact["linked_records"]["transactions"] == 1
    assert impact["total_linked_records"] == 3

    del_res = client.delete(f"/api/v1/chat/conversations/{cid}")
    assert del_res.status_code == 200
    assert del_res.json()["deleted"] is True
    assert del_res.json()["deleted_counts"]["memories"] == 1
    assert del_res.json()["deleted_counts"]["tasks"] == 1
    assert del_res.json()["deleted_counts"]["transactions"] == 1

    assert orchestrator.list_conversations(db_session) == []
    assert orchestrator.get_messages(db_session, cid) == []
    assert orchestrator.list_proposals(db_session, conversation_id=cid) == []
    assert memory_svc.list_memories(db_session) == []
    assert tasks_svc.list_tasks(db_session) == []
    assert finance_svc.list_transactions(db_session) == []

    missing = client.delete(f"/api/v1/chat/conversations/{cid}")
    assert missing.status_code == 404


@pytest.mark.asyncio
async def test_multiturn_context_sync_updates_task_ongoing_and_relationships(db_session) -> None:
    from fastapi.testclient import TestClient

    from app.infrastructure.db import get_db
    from app.main import create_app
    from app.ongoing import service as ongoing_svc
    from app.relationships import service as rel_svc

    class ScriptedProvider(FakeProvider):
        def __init__(self, turns: list[dict[str, Any]]) -> None:
            super().__init__()
            self.turns = turns
            self.turn_idx = -1

        def next_turn(self) -> None:
            self.turn_idx += 1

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
            resp = self.turns[self.turn_idx][capability]
            if callable(resp):
                resp = resp(user_payload)
            return ProviderResponse(content=resp, model="fake-model", latency_ms=5.0)

    provider = ScriptedProvider(
        [
            # Turn 1: initial vague task
            {
                "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": {
                    "items": [
                        {
                            "kind": "intention",
                            "description": "Do an event for society",
                            "due_phrase": "tomorrow",
                            "counterparty": None,
                            "needs_clarification": False,
                        }
                    ]
                },
                "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
            # Turn 2: names CS Society + updates pending task proposal
            {
                "intent_routing": {"intents": ["assistant_reply"], "needs_clarification": False},
                "memory_extraction": {"memories": []},
                "context_sync": lambda payload: {
                    "organizations": [{"name": "CS Society", "org_type": "university_society", "role": None}],
                    "people": [],
                    "ongoing_items": [
                        {
                            "name": "CS Society",
                            "category": "society",
                            "description": "University CS Society event planning",
                            "associated_people": [],
                            "associated_orgs": ["CS Society"],
                        }
                    ],
                    "task_updates": [
                        {
                            "target_task_id": None,
                            "target_proposal_id": payload["context"]["pending_task_proposals"][0]["proposal_id"],
                            "title": "Do an event for CS Society",
                            "description": "For university CS Society",
                            "counterparty": "CS Society",
                            "organization_name": "CS Society",
                            "due_phrase": None,
                        }
                    ],
                },
            },
            # Turn 3: clarifies role-play theme -> updates open Task directly
            {
                "intent_routing": {"intents": ["assistant_reply"], "needs_clarification": False},
                "memory_extraction": {"memories": []},
                "context_sync": lambda payload: {
                    "organizations": [],
                    "people": [],
                    "ongoing_items": [
                        {
                            "name": "CS Society",
                            "category": "society",
                            "description": "Programming languages role-play and jokes event",
                            "associated_people": [],
                            "associated_orgs": ["CS Society"],
                        }
                    ],
                    "task_updates": [
                        {
                            "target_task_id": payload["context"]["open_tasks"][0]["id"],
                            "target_proposal_id": None,
                            "title": "Organize CS Society programming languages role-play event",
                            "description": "Role play around how programming languages work and jokes around them",
                            "counterparty": "CS Society",
                            "organization_name": "CS Society",
                            "due_phrase": None,
                        }
                    ],
                },
            },
            # Turn 4: user states role as President of CS Society
            {
                "intent_routing": {"intents": ["event_report"], "needs_clarification": False},
                "core_evidence_classification": {"links": [], "needs_more_info": False},
                "memory_extraction": {"memories": []},
                "context_sync": {
                    "organizations": [{"name": "CS Society", "org_type": "university_society", "role": "President"}],
                    "people": [],
                    "ongoing_items": [],
                    "task_updates": [],
                },
            },
            # Turn 5: Anas & Huzaifa roles
            {
                "intent_routing": {"intents": ["assistant_reply"], "needs_clarification": False},
                "memory_extraction": {"memories": []},
                "context_sync": {
                    "organizations": [],
                    "people": [
                        {
                            "name": "Anas",
                            "role_or_relation": "Vice-President",
                            "organization_name": "CS Society",
                            "relation_type": "vice-president",
                            "notes": "Vice-President of CS Society",
                        },
                        {
                            "name": "Huzaifa",
                            "role_or_relation": "General Secretary",
                            "organization_name": "CS Society",
                            "relation_type": "general_secretary",
                            "notes": "General Secretary of CS Society",
                        },
                    ],
                    "ongoing_items": [
                        {
                            "name": "CS Society",
                            "category": "society",
                            "description": None,
                            "associated_people": ["Anas", "Huzaifa"],
                            "associated_orgs": ["CS Society"],
                        }
                    ],
                    "task_updates": [],
                },
            },
            # Turn 6: pronoun resolution ("I am friends with both of them")
            {
                "intent_routing": {"intents": ["assistant_reply"], "needs_clarification": False},
                "memory_extraction": {"memories": []},
                "context_sync": lambda payload: {
                    "organizations": [],
                    "people": [
                        {
                            "name": "Anas",
                            "role_or_relation": "Friend",
                            "organization_name": "CS Society",
                            "relation_type": "friend",
                            "notes": "Friends with user",
                        },
                        {
                            "name": "Huzaifa",
                            "role_or_relation": "Friend",
                            "organization_name": "CS Society",
                            "relation_type": "friend",
                            "notes": "Friends with user",
                        },
                    ],
                    "ongoing_items": [],
                    "task_updates": [],
                }
                if len(payload["context"]["known_people"]) == 2
                else {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
            },
        ]
    )

    # Turn 1
    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(
        db_session,
        content="I have a task due tomorrow. It's for a society. We need to do an event.",
        provider=provider,
    )
    cid = t1["conversation_id"]
    pending_create = [p for p in t1["proposals"] if p.command_type == "tasks.create"]
    assert len(pending_create) == 1

    # Turn 2: updates pending proposal + proposes org & ongoing for approval
    provider.next_turn()
    t2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="It's for my society (CS Society) in the university",
        provider=provider,
    )
    db_session.refresh(pending_create[0])
    assert pending_create[0].arguments_json["title"] == "Do an event for CS Society"
    assert pending_create[0].arguments_json["counterparty"] == "CS Society"

    # Approve Turn 2 org & ongoing proposals first (universal confirmation gate)
    for ctx_p in t2["proposals"]:
        if ctx_p.command_type in {"relationships.upsert_organization", "ongoing.upsert"}:
            assert ctx_p.status == "pending_approval"
            orchestrator.approve_proposal(db_session, ctx_p.id)

    # Approve Turn 1/2 task proposal -> Task should auto-link to CS Society org + ongoing item even though kind="task"
    orchestrator.approve_proposal(db_session, pending_create[0].id)
    db_session.commit()
    tasks = tasks_svc.list_tasks(db_session)
    assert len(tasks) == 1
    assert tasks[0].organization_id is not None
    assert tasks[0].ongoing_item_id is not None

    # Turn 3: proposes enriching open Task title & description (requires approval by default)
    provider.next_turn()
    t3 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Yes, the event is about role play and stuff. Like how programming languages work and jokes around them",
        provider=provider,
    )
    upd_props = [p for p in t3["proposals"] if p.command_type == "tasks.update"]
    assert len(upd_props) == 1
    assert upd_props[0].status == "pending_approval"
    orchestrator.approve_proposal(db_session, upd_props[0].id)
    db_session.commit()
    tasks = tasks_svc.list_tasks(db_session)
    assert tasks[0].title == "Organize CS Society programming languages role-play event"
    assert "programming languages" in (tasks[0].description or "").lower()

    # Turn 4: President of CS Society
    provider.next_turn()
    t4 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Yeah something like that. Anyways, I'm the President of CS Society so i really need to make sure it goes properly.",
        provider=provider,
    )
    for cp in t4["proposals"]:
        if cp.command_type == "relationships.upsert_organization":
            orchestrator.approve_proposal(db_session, cp.id)
    orgs = rel_svc.list_organizations_with_commitments(db_session)
    assert len(orgs) == 1
    assert orgs[0]["name"] == "CS Society"
    assert orgs[0]["role"] == "President"
    assert orgs[0]["commitments_open"] == 1

    # Turn 5: Anas & Huzaifa
    provider.next_turn()
    t5 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Yes, there are the following people: Anas is the vice-president of CS society, Huzaifa is the general secretory",
        provider=provider,
    )
    assert any(p.command_type == "relationships.upsert_person" and p.status == "pending_approval" for p in t5["proposals"])

    # Turn 6: "I am friends with both of them" -> live-updates pending person proposals, approve to persist
    provider.next_turn()
    t6 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="I am friends with both of them",
        provider=provider,
    )
    for cp in [*t5["proposals"], *t6["proposals"]]:
        if cp.command_type in {"relationships.upsert_person", "ongoing.upsert"} and cp.status in {"pending_approval", "needs_clarification"}:
            orchestrator.approve_proposal(db_session, cp.id)

    people = {p["name"]: p for p in rel_svc.list_people_with_commitments(db_session)}
    assert set(people.keys()) == {"Anas", "Huzaifa"}
    assert "Vice-President" in (people["Anas"]["role_or_relation"] or "")
    assert "Friend" in (people["Anas"]["role_or_relation"] or "")
    assert people["Anas"]["relationships"][0]["organization_name"] == "CS Society"
    assert "General Secretary" in (people["Huzaifa"]["role_or_relation"] or "")
    assert "Friend" in (people["Huzaifa"]["role_or_relation"] or "")

    ongoing = ongoing_svc.list_ongoing_items(db_session)
    assert len(ongoing) == 1
    assert ongoing[0].name == "CS Society"
    assert set(ongoing[0].associated_people) == {"Anas", "Huzaifa"}

    # Verify delete-impact + FK-safe cascading delete cleans up tasks, people, orgs, ongoing items
    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    impact = client.get(f"/api/v1/chat/conversations/{cid}/delete-impact").json()
    assert impact["linked_records"]["tasks"] == 1
    assert impact["linked_records"]["people"] == 2
    assert impact["linked_records"]["organizations"] == 1
    assert impact["linked_records"]["ongoing_items"] == 1

    deleted = client.delete(f"/api/v1/chat/conversations/{cid}")
    assert deleted.status_code == 200
    assert rel_svc.list_people_with_commitments(db_session) == []
    assert rel_svc.list_organizations_with_commitments(db_session) == []
    assert ongoing_svc.list_ongoing_items(db_session) == []
    assert tasks_svc.list_tasks(db_session) == []


@pytest.mark.asyncio
async def test_createx_multiturn_updates_open_task_creates_reminder_and_filters_memories(db_session) -> None:
    from app.ongoing import service as ongoing_svc
    from app.relationships import service as rel_svc

    class CreateXProvider(FakeProvider):
        def __init__(self) -> None:
            super().__init__()
            self.turn_idx = 0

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
            if self.turn_idx == 1:
                responses = {
                    "intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False},
                    "commitment_extraction": {
                        "items": [
                            {
                                "kind": "commitment",
                                "description": "task due tomorrow",
                                "due_phrase": "tomorrow",
                                "counterparty": None,
                                "needs_clarification": False,
                            }
                        ]
                    },
                    "context_sync": {"organizations": [], "people": [], "ongoing_items": [], "task_updates": []},
                }
            else:
                open_tasks = user_payload.get("context", {}).get("open_tasks", [])
                target_task_id = open_tasks[0]["id"] if open_tasks else None
                responses = {
                    # Intentionally omit task_or_commitment and mis-tag planning_help to test guardrails
                    "intent_routing": {"intents": ["general_chat", "planning_help"], "needs_clarification": False},
                    "commitment_extraction": {
                        "items": [
                            {
                                "kind": "intention",
                                "description": "Talk to Sir Imtiaz and others",
                                "due_phrase": "tomorrow at 1:00 PM",
                                "counterparty": "Sir Imtiaz",
                                "needs_clarification": False,
                            }
                        ]
                    },
                    "context_sync": {
                        "organizations": [{"name": "CS Society", "org_type": "university_society", "role": "President"}],
                        "people": [
                            {
                                "name": "Anas",
                                "role_or_relation": "Friend; Vice-President",
                                "organization_name": "CS Society",
                                "relation_type": "friend",
                                "notes": "Assisting with CreateX hackathon",
                            },
                            {
                                "name": "Huzaifa",
                                "role_or_relation": "Friend; General Secretary",
                                "organization_name": "CS Society",
                                "relation_type": "friend",
                                "notes": "Assisting with CreateX hackathon",
                            },
                            {
                                "name": "Sir Imtiaz",
                                "role_or_relation": "Faculty / Advisor",
                                "organization_name": "CS Society",
                                "relation_type": "advisor",
                                "notes": "To talk with regarding CreateX hackathon",
                            },
                        ],
                        "ongoing_items": [
                            {
                                "name": "CreateX Hackathon",
                                "category": "event",
                                "description": "Recurring semester hackathon run by CS Society",
                                "associated_people": ["Anas", "Huzaifa"],
                                "associated_orgs": ["CS Society"],
                            }
                        ],
                        "task_updates": [
                            {
                                "target_task_id": target_task_id,
                                "target_proposal_id": None,
                                "title": "Plan CreateX Hackathon for CS Society",
                                "description": "Planning the recurring semester CreateX hackathon for university CS Society",
                                "counterparty": "CS Society",
                                "organization_name": "CS Society",
                                "due_phrase": None,
                            }
                        ],
                    },
                    "memory_extraction": {
                        "memories": [
                            {
                                "category": "project",
                                "statement": "User is the President of CS society.",
                                "basis": "user_stated",
                                "action": "add",
                                "target_id": None,
                            },
                            {
                                "category": "project",
                                "statement": "User is planning the CreateX hackathon.",
                                "basis": "user_stated",
                                "action": "add",
                                "target_id": None,
                            },
                            {
                                "category": "project",
                                "statement": "User needs to talk to Sir Imtiaz and others at 1:00 PM tomorrow.",
                                "basis": "user_stated",
                                "action": "add",
                                "target_id": None,
                            },
                            {
                                "category": "person_org",
                                "statement": "Anas is the Vice-President of CS Society.",
                                "basis": "user_stated",
                                "action": "add",
                                "target_id": None,
                            },
                        ]
                    },
                }
            return ProviderResponse(content=responses[capability], model="fake-model", latency_ms=5.0)

    provider = CreateXProvider()

    # Turn 1 + immediate approval of vague task
    provider.turn_idx = 1
    t1 = await orchestrator.handle_chat_message(db_session, content="I have a task due tomorrow", provider=provider)
    cid = t1["conversation_id"]
    first_task_prop = [p for p in t1["proposals"] if p.command_type in {"tasks.create", "commitments.create"}][0]
    orchestrator.approve_proposal(db_session, first_task_prop.id)
    db_session.commit()

    # Turn 2: full CreateX explanation + 1:00 PM reminder
    provider.turn_idx = 2
    t2 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content=(
            "Well, it's regarding the society in university that I am the President of. "
            "It's called CS society. And tomorrow's task is about planning an upcoming hackathon called CreateX. "
            "We run this hackathon every semester. I reckon that my friends Anas (who also happens to be the "
            "Vice-President of CS Society) and Huzaifa (who also happens to be the General Secretory of the society) "
            "will be able to assist me in this. So, I need a reminder tomorrow at 1:00 PM to go talk to Sir Imtiaz and others."
        ),
        provider=provider,
    )
    db_session.commit()

    # Reply must come from complete_text, not robotic planning_help hijack
    assert t2["assistant_message"].content == "Acknowledged."

    # Context proposals (org/ongoing/people) are approval-gated before task update resolves links
    for cp in t2["proposals"]:
        if cp.command_type in {"relationships.upsert_organization", "relationships.upsert_person", "ongoing.upsert"}:
            assert cp.status == "pending_approval"
            orchestrator.approve_proposal(db_session, cp.id)

    # Open task update was proposed -> approve it so Task is enriched rather than remaining "task due tomorrow"
    t2_upd = [p for p in t2["proposals"] if p.command_type == "tasks.update"]
    assert len(t2_upd) == 1
    assert t2_upd[0].status == "pending_approval"
    orchestrator.approve_proposal(db_session, t2_upd[0].id)
    db_session.commit()

    tasks = tasks_svc.list_tasks(db_session)
    assert len(tasks) == 1
    assert tasks[0].title == "Plan CreateX Hackathon for CS Society"
    assert "CreateX hackathon" in (tasks[0].description or "")
    assert tasks[0].organization_id is not None
    assert tasks[0].ongoing_item_id is not None

    # Reminder to talk to Sir Imtiaz was extracted as a task proposal (despite router omitting task_or_commitment)
    reminder_props = [
        p
        for p in t2["proposals"]
        if p.command_type in {"tasks.create", "commitments.create"} and "Imtiaz" in str(p.arguments_json.get("title", ""))
    ]
    assert len(reminder_props) == 1

    # Redundant CS Society & CreateX memories overlapping Org/Ongoing proposals are deduplicated;
    # ephemeral reminder & duplicate person_org memories are also filtered out cleanly.
    mem_props = [p for p in t2["proposals"] if p.command_type == "memory.add"]
    assert mem_props == []

    # Organizations, People (incl. Friend + Officer role + Sir Imtiaz), Ongoing item persisted
    orgs = rel_svc.list_organizations_with_commitments(db_session)
    assert len(orgs) == 1 and orgs[0]["role"] == "President"
    people = {p["name"]: p for p in rel_svc.list_people_with_commitments(db_session)}
    assert {"Anas", "Huzaifa", "Sir Imtiaz"} <= set(people.keys())
    assert "Friend" in (people["Anas"]["role_or_relation"] or "")
    ongoing = ongoing_svc.list_ongoing_items(db_session)
    assert len(ongoing) == 1 and ongoing[0].name == "CreateX Hackathon"


def test_standardized_memory_types_and_scope_filtering(db_session) -> None:
    from fastapi.testclient import TestClient

    from app.infrastructure.db import get_db
    from app.main import create_app
    from app.memory import service as memory_svc

    memory_svc.add_memory(db_session, category="identity_preference", statement="User prefers dark mode UI.")
    memory_svc.add_memory(db_session, category="project", statement="User leads CreateX Hackathon for CS Society.")
    memory_svc.add_memory(db_session, category="behavior_note", statement="User focuses best before noon.")
    memory_svc.add_memory(db_session, category="reflection", statement="User learned to delegate earlier.")
    memory_svc.add_memory(db_session, category="person_org", statement="Sir Imtiaz advises CS Society.")
    memory_svc.add_memory(db_session, category="event_decision", statement="CS Society postponed general body meeting.")
    db_session.commit()

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    client = TestClient(app)

    all_mems = client.get("/api/v1/memory").json()
    assert len(all_mems) == 6
    by_cat = {m["category"]: m for m in all_mems}
    assert by_cat["identity_preference"]["memory_type_label"] == "Identity & Preferences"
    assert by_cat["identity_preference"]["memory_scope"] == "self"
    assert by_cat["project"]["memory_scope"] == "self"
    assert by_cat["person_org"]["memory_type_label"] == "People & Organizations"
    assert by_cat["person_org"]["memory_scope"] == "other"

    self_mems = client.get("/api/v1/memory?scope=self").json()
    assert len(self_mems) == 4
    assert all(m["memory_scope"] == "self" for m in self_mems)

    other_mems = client.get("/api/v1/memory?scope=other").json()
    assert len(other_mems) == 2
    assert all(m["memory_scope"] == "other" for m in other_mems)

    proj_mems = client.get("/api/v1/memory?category=project").json()
    assert len(proj_mems) == 1 and proj_mems[0]["category"] == "project"

    search_self = client.get("/api/v1/memory/search?q=CS+Society&scope=self").json()
    assert len(search_self) == 1
    assert search_self[0]["category"] == "project"
    assert search_self[0]["memory_type_label"] == "Projects & Roles"
    assert search_self[0]["memory_scope"] == "self"


