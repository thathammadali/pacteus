"""Real-world multi-turn dummy chat & dynamic few-shot retrieval regression tests."""
from __future__ import annotations

from typing import Any

import pytest

from app.agent.prompts.loader import load_prompt_artifact
from app.agent.prompts.retriever import select_relevant_demos
from app.agent.providers.base import ProviderHealth, ProviderResponse
from app.agent.runtime import orchestrator
from app.ongoing import service as ongoing_svc
from app.relationships import service as rel_svc
from app.tasks import service as tasks_svc


class DummyChatProvider:
    def __init__(self, turns: list[dict[str, Any]]) -> None:
        self.turns = turns
        self.idx = -1
        self.calls: list[tuple[str, list[dict[str, Any]] | None]] = []

    def next_turn(self) -> None:
        self.idx += 1

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="dummy", model="dummy-8b")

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
        self.calls.append((capability, demos))
        turn_cfg = self.turns[self.idx]
        resp = turn_cfg[capability]
        if callable(resp):
            resp = resp(user_payload)
        return ProviderResponse(content=resp, model="dummy-8b", latency_ms=2.0)

    async def complete_text(
        self,
        *,
        system_prompt: str,
        user_prompt: str,
        temperature: float = 0.2,
        timeout: float | None = None,
    ) -> ProviderResponse:
        return ProviderResponse(content="Got it — updated your Hackathon context and task.", model="dummy-8b", latency_ms=2.0)


def test_dynamic_few_shot_retriever_picks_relevant_contrastive_demos() -> None:
    art = load_prompt_artifact("commitment_extraction")
    assert len(art.demo_bank) >= 15

    # Matrix move query should pull move_quadrant demos into top-4
    q_matrix = {
        "input": {"message": "Move it from Eliminate to urgent in the eisenhower matrix"},
        "context": {"open_tasks": [{"ref": "T1", "title": "Plan CreateX Hackathon"}]},
    }
    picked_matrix = select_relevant_demos(art, q_matrix, top_k=4)
    assert len(picked_matrix) == 4
    assert any(
        any(it.get("kind") == "move_quadrant" for it in d["output"].get("items", []))
        for d in picked_matrix
    )

    # Contrastive negative teammate remark should pull empty-items negative demos
    q_neg = {
        "input": {"message": "I reckon my friends Anas and Huzaifa will be able to assist me"},
        "context": {"open_tasks": [{"ref": "T1", "title": "Plan CreateX"}]},
    }
    picked_neg = select_relevant_demos(art, q_neg, top_k=4)
    assert any(d["output"].get("items") == [] for d in picked_neg)


@pytest.mark.asyncio
async def test_realworld_createx_no_noop_spam_deadline_followup_and_matrix_move(db_session) -> None:
    """
    Reproduce the exact user CreateX chat trace:
    1) 'I have a task due tomorrow' -> approved
    2) CreateX + CS Society + Anas/Huzaifa + Sir Imtiaz 1PM reminder
       - Verifies short alias T1 is provided, CS Society (President), Anas, Huzaifa, Sir Imtiaz, Ongoing CreateX created
       - Verifies speculative Anas/Huzaifa assistance does NOT become junk tasks
       - Verifies Sir Imtiaz 1:00 PM reminder IS extracted cleanly and NOT leaked to memory
    3) 'This task is due tomorrow btw'
       - Deterministic deadline followup updates task instead of creating 'This task is due tomorrow btw'
       - Strict diff check emits ZERO duplicate Save Organization / Person / Ongoing cards
    4) 'Move it from Eliminate to urgent in the eisenhower matrix'
       - Fast-path emits tasks.move_quadrant, sets is_urgent_override=True cleanly, never rewrites task title
    """
    provider = DummyChatProvider(
        [
            # Turn 1: vague task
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
            },
            # Turn 2: full CreateX context + 1 PM reminder (simulate model emitting T1 update + Sir Imtiaz reminder)
            {
                "intent_routing": {"intents": ["assistant_reply", "task_or_commitment"], "needs_clarification": False},
                "commitment_extraction": lambda payload: {
                    "items": [
                        {
                            "kind": "task_update",
                            "target_ref": payload["context"]["open_tasks"][0]["ref"],  # Expect "T1"
                            "description": "Plan CreateX Hackathon for CS Society",
                            "due_phrase": "tomorrow",
                            "counterparty": "CS Society",
                            "quadrant": None,
                            "is_important": False,  # Intentionally False so Turn 4 starts in Eliminate -> Urgent!
                            "needs_clarification": False,
                        },
                        {
                            "kind": "intention",
                            "target_ref": None,
                            "description": "Talk to Sir Imtiaz and others",
                            "due_phrase": "tomorrow at 1:00 PM",
                            "counterparty": "Sir Imtiaz",
                            "quadrant": None,
                            "is_important": False,
                            "needs_clarification": False,
                        },
                        # Speculative remark filtered by consideration/speculative guardrail if model ever emits one:
                        {
                            "kind": "consideration",
                            "target_ref": None,
                            "description": "Ask Anas for help",
                            "due_phrase": None,
                            "counterparty": "Anas",
                            "quadrant": None,
                            "is_important": False,
                            "needs_clarification": True,
                        },
                    ]
                },
                "context_sync": lambda payload: {
                    "organizations": [{"name": "CS Society", "org_type": "university_society", "role": "President"}],
                    "people": [
                        {
                            "name": "Anas",
                            "role_or_relation": "Friend; Vice-President",
                            "organization_name": "CS Society",
                            "relation_type": "friend",
                            "notes": "Friend and Vice-President of CS Society",
                        },
                        {
                            "name": "Huzaifa",
                            "role_or_relation": "Friend; General Secretary",
                            "organization_name": "CS Society",
                            "relation_type": "friend",
                            "notes": "Friend and General Secretary of CS Society",
                        },
                        {
                            "name": "Sir Imtiaz",
                            "role_or_relation": "Faculty / Advisor",
                            "organization_name": "CS Society",
                            "relation_type": "advisor",
                            "notes": "Discuss CreateX hackathon",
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
                    "task_updates": [],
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
                            "statement": "User needs to talk to Sir Imtiaz and others at 1:00 PM tomorrow.",
                            "basis": "user_stated",
                            "action": "add",
                            "target_id": None,
                        },
                    ]
                },
            },
            # Turn 3: 'This task is due tomorrow btw' -> handled by fast-path cleanly without creating a new task or duplicate sync!
            {"intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False}},
            # Turn 4: 'Move it from Eliminate to urgent in the eisenhower matrix' -> handled by fast-path!
            {"intent_routing": {"intents": ["task_or_commitment"], "needs_clarification": False}},
        ]
    )

    provider.next_turn()
    t1 = await orchestrator.handle_chat_message(db_session, content="I have a task due tomorrow", provider=provider)
    cid = t1["conversation_id"]
    p1 = [p for p in t1["proposals"] if p.command_type == "tasks.create"][0]
    orchestrator.approve_proposal(db_session, p1.id)
    db_session.commit()

    # Turn 2
    provider.next_turn()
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
    # Speculative "Ask Anas for help" consideration was suppressed; only Sir Imtiaz reminder created as new tasks.create
    for cp in t2["proposals"]:
        if cp.command_type in {"relationships.upsert_organization", "relationships.upsert_person", "ongoing.upsert"}:
            assert cp.status == "pending_approval"
            orchestrator.approve_proposal(db_session, cp.id)
    upd_props_t2 = [p for p in t2["proposals"] if p.command_type == "tasks.update"]
    assert len(upd_props_t2) == 1
    orchestrator.approve_proposal(db_session, upd_props_t2[0].id)
    new_task_props = [p for p in t2["proposals"] if p.command_type in {"tasks.create", "commitments.create"}]
    assert len(new_task_props) == 1
    assert "Imtiaz" in new_task_props[0].arguments_json["title"]
    orchestrator.approve_proposal(db_session, new_task_props[0].id)

    # Redundant Save Memory overlapping Save Organization (CS Society, President) is deduplicated cleanly
    mem_props = [p for p in t2["proposals"] if p.command_type == "memory.add"]
    assert mem_props == []
    db_session.commit()

    # Turn 3: pure deadline follow-up
    provider.next_turn()
    t3 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="This task is due tomorrow btw",
        provider=provider,
    )
    db_session.commit()
    assert not any(p.command_type == "tasks.create" for p in t3["proposals"])
    assert not any(
        p.command_type in {"relationships.upsert_organization", "relationships.upsert_person", "ongoing.upsert"}
        for p in t3["proposals"]
    )

    # Turn 4: move from Eliminate to urgent
    provider.next_turn()
    t4 = await orchestrator.handle_chat_message(
        db_session,
        conversation_id=cid,
        content="Move it from Eliminate to urgent in the eisenhower matrix",
        provider=provider,
    )
    db_session.commit()
    move_props = [p for p in t4["proposals"] if p.command_type == "tasks.move_quadrant"]
    assert len(move_props) == 1
    assert not any(p.command_type == "tasks.create" for p in t4["proposals"])
    orchestrator.approve_proposal(db_session, move_props[0].id)
    db_session.commit()

    matrix = tasks_svc.get_matrix_view(db_session)
    delegate_titles = [t.title for t in matrix["delegate"]]
    assert any("CreateX" in title for title in delegate_titles)
    assert all("Eisenhower" not in t.title for t in tasks_svc.list_tasks(db_session))
    assert any("CS Society" in o["name"] and o["role"] == "President" for o in rel_svc.list_organizations_with_commitments(db_session))
    assert {"Anas", "Huzaifa", "Sir Imtiaz"} <= {p["name"] for p in rel_svc.list_people_with_commitments(db_session)}
    assert any("CreateX" in o.name for o in ongoing_svc.list_ongoing_items(db_session))
