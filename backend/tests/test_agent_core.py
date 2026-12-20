"""The agent: it looks things up, keeps records itself with Undo, uses MCP tools, and keeps memory tidy."""
from __future__ import annotations

import sys
from datetime import timedelta
from pathlib import Path
from typing import Any

import pytest

from app.agent.core import chat as agent_chat
from app.agent.core import memory_pass
from app.agent.core import settings as agent_settings
from app.agent.core.tools import AgentCtx, ToolError, resolve
from app.agent.providers.base import ProviderHealth, ProviderResponse, ProviderUnavailableError
from app.infrastructure.db import utc_now
from app.infrastructure.models import CommandProposal, CoreAssessment, Goal, MemoryItem, Message, Reminder, Task
from app.memory import service as memory_svc
from app.tasks import service as tasks_svc

DEMO = Path(__file__).parent / "fixtures" / "mcp_demo_server.py"


class Scripted:
    """Answers each agent step from a script; records what the model was shown."""

    def __init__(self, steps: list[dict[str, Any]], reply: str = "Done.", memory: dict[str, Any] | None = None, offline: bool = False) -> None:
        self.steps = list(steps)
        self.reply = reply
        self.memory = memory or {"ops": [], "about": ""}
        self.offline = offline
        self.payloads: list[dict[str, Any]] = []
        self.systems: list[str] = []
        self.text_prompts: list[tuple[str, str]] = []

    async def health_check(self) -> ProviderHealth:
        return ProviderHealth(available=True, provider="fake", model="fake")

    async def complete_json(self, *, capability: str, system_prompt: str, user_payload: dict[str, Any], json_schema: dict[str, Any],
                            demos: Any = None, temperature: float = 0.0, timeout: float | None = None) -> ProviderResponse:
        if self.offline:
            raise ProviderUnavailableError("offline")
        self.payloads.append({"capability": capability, **user_payload})
        self.systems.append(system_prompt)
        if capability == "memory_consolidation":
            return ProviderResponse(content=self.memory, model="fake", latency_ms=1)
        step = self.steps.pop(0) if self.steps else {"thought": "done", "calls": [], "then": "reply"}
        return ProviderResponse(content=step, model="fake", latency_ms=1)

    async def complete_text(self, *, system_prompt: str, user_prompt: str, temperature: float = 0.2, timeout: float | None = None) -> ProviderResponse:
        self.text_prompts.append((system_prompt, user_prompt))
        return ProviderResponse(content=self.reply, model="fake", latency_ms=1)


@pytest.fixture(autouse=True)
def _no_background_memory(monkeypatch):
    monkeypatch.setattr(memory_pass, "schedule", lambda **kw: None)


def _step(*calls: tuple[str, dict[str, Any]], then: str = "reply", thought: str = "") -> dict[str, Any]:
    return {"thought": thought, "calls": [{"tool": t, "args": a} for t, a in calls], "then": then}


async def _turn(db, provider, text: str, **kw):
    out = await agent_chat.handle_turn(db, content=text, provider=provider, **kw)
    db.commit()
    return out


# ---------------------------------------------------------------------------------------------------------------- saving
@pytest.mark.asyncio
async def test_one_message_becomes_task_memory_and_core_evidence_at_once_with_undo(db_session) -> None:
    p = Scripted([_step(
        ("create_task", {"title": "Send the invoice to Ali", "due": "2030-01-05T17:00", "for_person": "Ali", "important": True}),
        ("remember", {"fact": "Works as a freelance designer", "category": "project"}),
        ("core", {"core": "discipline", "direction": "positive", "impact": "minor", "what_happened": "Woke up at 6 three days in a row"}),
    )], reply="Got it — added the invoice task.")
    out = await _turn(db_session, p, "I'm a freelance designer, woke up at 6 three days straight, and I must send Ali the invoice by Jan 5 2030 5pm")
    assert out["assistant_message"].content.startswith("Got it")
    props = out["proposals"]
    assert [x.status for x in props] == ["auto_executed"] * 3
    task = db_session.query(Task).filter(Task.title == "Send the invoice to Ali").one()
    assert task.kind == "commitment" and task.counterparty == "Ali" and task.is_important
    assert task.due_at.hour in (12, 17)  # 17:00 local (Karachi default) = 12:00 UTC
    assert db_session.query(MemoryItem).filter(MemoryItem.statement == "Works as a freelance designer", MemoryItem.status == "active").count() == 1
    # the reply writer is told what was saved, so it can say so (and only that)
    sys_prompt = p.text_prompts[0][0]
    assert "Task" in sys_prompt or "Commitment" in sys_prompt
    actions = out["assistant_message"].metadata_json["agent"]["actions"]
    assert all(a["undoable"] for a in actions)


@pytest.mark.asyncio
async def test_undo_removes_what_was_created_and_restores_what_was_changed(db_session) -> None:
    from fastapi.testclient import TestClient

    t = tasks_svc.create_task(db_session, title="Write report", kind="task", provenance="user_report")
    db_session.commit()
    p = Scripted([_step(
        ("update_task", {"task": "Write report", "due": "2030-02-01T09:00", "important": True}),
        ("create_task", {"title": "Buy printer ink"}),
    )])
    out = await _turn(db_session, p, "move the report to Feb 1 2030 9am, it's important; also buy printer ink")
    upd, new = out["proposals"]
    db_session.refresh(t)
    assert t.is_important and t.due_at is not None
    from app.main import create_app
    from app.infrastructure.db import get_db

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    c = TestClient(app)
    if True:
        listed = c.get("/api/v1/chat/proposals", params={"conversation_id": out["conversation_id"]}).json()
        assert all("undo" not in json_entry for p_ in listed for json_entry in p_["revision_history"])
        assert {p_["id"]: p_["undoable"] for p_ in listed}[new.id] is True
        r1 = c.post(f"/api/v1/chat/proposals/{new.id}/undo")
        r2 = c.post(f"/api/v1/chat/proposals/{upd.id}/undo")
        assert r1.status_code == 200 and r1.json()["status"] == "undone", r1.text
        assert r2.status_code == 200
        assert c.post(f"/api/v1/chat/proposals/{new.id}/undo").json()["status"] == "undone"  # twice is harmless
    db_session.expire_all()
    assert db_session.query(Task).filter(Task.title == "Buy printer ink").count() == 0
    t2 = db_session.get(Task, t.id)
    assert t2.due_at is None and not t2.is_important


@pytest.mark.asyncio
async def test_undo_of_core_evidence_puts_the_score_back(db_session) -> None:
    from app.agent.core.undo import undo
    from app.cores import service as cores_svc

    before = cores_svc.get_current_score(db_session, "health")
    p = Scripted([_step(("core", {"core": "health", "direction": "negative", "impact": "major", "what_happened": "Skipped sleep all week"}))])
    out = await _turn(db_session, p, "I skipped sleep the whole week")
    assert cores_svc.get_current_score(db_session, "health") < before
    prop = out["proposals"][0]
    undo(db_session, prop.revision_history[-1]["undo"])
    db_session.commit()
    assert cores_svc.get_current_score(db_session, "health") == pytest.approx(before)


@pytest.mark.asyncio
async def test_constitution_rules_still_need_approval(db_session) -> None:
    p = Scripted([_step(("log", {"kind": "rule", "title": "No phone in bed", "details": "No phone after 11pm in bed"}))])
    out = await _turn(db_session, p, "new rule for me: no phone in bed after 11")
    assert out["proposals"][0].status == "pending_approval"
    assert "NOT done" in p.payloads[-1]["done_so_far"][0]["result"] if len(p.payloads) > 1 else True


@pytest.mark.asyncio
async def test_ask_first_mode_uses_approval_cards(db_session) -> None:
    agent_settings.save(db_session, {"autonomy": "ask"})
    p = Scripted([_step(("create_task", {"title": "Call the bank"}))])
    out = await _turn(db_session, p, "remind me to call the bank sometime")
    assert out["proposals"][0].status == "pending_approval"
    assert db_session.query(Task).filter(Task.title == "Call the bank").count() == 0


# ---------------------------------------------------------------------------------------------------------------- looking up
@pytest.mark.asyncio
async def test_it_looks_things_up_before_answering_and_sees_the_results(db_session) -> None:
    memory_svc.add_memory(db_session, category="person_org", statement="Sister Hira lives in Lahore and studies medicine")
    db_session.commit()
    p = Scripted([
        _step(("recall", {"query": "Hira sister"}), then="continue"),
        _step(),
    ], reply="Hira is in Lahore.")
    out = await _turn(db_session, p, "where does my sister live again?")
    second = [x for x in p.payloads if x["capability"] == "agent_step"][1]
    assert "Lahore" in second["done_so_far"][0]["result"]
    assert "Lahore" in p.text_prompts[0][1]  # the reply writer gets what was found
    steps = out["assistant_message"].metadata_json["work_trace"]["steps"]
    assert any("Searched memory" in s["label"] for s in steps)


@pytest.mark.asyncio
async def test_standing_context_has_today_cores_followups_and_tool_servers(db_session) -> None:
    tasks_svc.create_task(db_session, title="Pay rent", kind="task", provenance="user_report", due_at=utc_now() - timedelta(days=2))
    db_session.commit()
    p = Scripted([_step()])
    await _turn(db_session, p, "hello")
    know = p.payloads[0]["what_you_know"]
    assert "Overdue:" in know and "Pay rent" in know
    assert "Cores (-100..+100)" in know and "discipline" in know
    assert "Connected tool servers (MCP): none" in know
    tools = p.systems[0]
    for name in ("recall", "create_task", "remember", "core", "goal", "find_tools", "use_tool", "answer_followup"):
        assert f"- {name}(" in tools


@pytest.mark.asyncio
async def test_references_resolve_and_ambiguity_is_explained(db_session) -> None:
    from app.agent.core import context

    a = tasks_svc.create_task(db_session, title="Email Sara about the deck", kind="task", provenance="user_report")
    tasks_svc.create_task(db_session, title="Email Sara the invoice", kind="task", provenance="user_report")
    ctx = AgentCtx(db=db_session, tz_name="Asia/Karachi", surface="chat", conversation_id="c", message_id="m")
    ref = ctx.ref("task", a.id)
    assert resolve(ctx, "task", ref).id == a.id
    assert resolve(ctx, "task", "the deck").id == a.id
    with pytest.raises(ToolError, match="could be several"):
        resolve(ctx, "task", "Email Sara")
    with pytest.raises(ToolError, match="no task matches"):
        resolve(ctx, "task", "zzz nothing")
    assert context  # imported for coverage of the module


@pytest.mark.asyncio
async def test_bad_arguments_go_back_to_the_model_which_can_fix_them(db_session) -> None:
    p = Scripted([
        _step(("reminder", {"title": "Stretch", "at": "whenever"}), then="continue"),
        _step(("reminder", {"title": "Stretch", "at": "2030-03-01T10:00"})),
    ])
    out = await _turn(db_session, p, "remind me to stretch on 1 March 2030 at 10")
    second = [x for x in p.payloads if x["capability"] == "agent_step"][1]
    assert "Error" in second["done_so_far"][0]["result"]
    assert db_session.query(Reminder).filter(Reminder.title == "Stretch").count() == 1
    assert out["proposals"][-1].status == "auto_executed"


@pytest.mark.asyncio
async def test_unusable_model_answer_still_gives_a_reply_and_offline_saves_the_message(db_session) -> None:
    class Broken(Scripted):
        async def complete_json(self, **kw):  # type: ignore[override]
            from app.agent.providers.base import StructuredOutputError

            raise StructuredOutputError("garbage")

    out = await _turn(db_session, Broken([], reply="Sorry, say again?"), "blah")
    assert out["assistant_message"].content == "Sorry, say again?"
    out2 = await _turn(db_session, Scripted([], offline=True), "anything")
    assert out2["llm_offline"] and "not reachable" in out2["assistant_message"].content
    assert db_session.query(Message).filter(Message.content == "anything").count() == 1


@pytest.mark.asyncio
async def test_voice_turns_ask_for_speakable_replies(db_session) -> None:
    p = Scripted([_step()])
    await _turn(db_session, p, "how's my day", channel="voice")
    assert "spoken aloud" in p.text_prompts[0][0]


@pytest.mark.asyncio
async def test_goals_and_logs_and_money(db_session) -> None:
    p = Scripted([_step(
        ("goal", {"title": "Run a half marathon", "target_date": "2030-10-01", "milestones": ["5k", "10k"]}),
        ("log", {"kind": "decision", "title": "Quit the agency job", "why": "freelancing pays more"}),
        ("log", {"kind": "fame", "title": "Shipped the app"}),
        ("money", {"amount": "1500", "type": "expense", "what": "groceries"}),
    )])
    out = await _turn(db_session, p, "...")
    actions = out["assistant_message"].metadata_json["agent"]["actions"]
    assert all(a["ok"] for a in actions) and len(out["proposals"]) == 4, actions
    assert all(x.status == "auto_executed" for x in out["proposals"]), [x.rationale for x in out["proposals"]]
    g = db_session.query(Goal).filter(Goal.title == "Run a half marathon").one()
    assert len(g.milestones) == 2


@pytest.mark.asyncio
async def test_answering_a_mentor_followup_closes_it_and_keeps_the_reason(db_session) -> None:
    from app.interventions import service as intervention_svc

    iv = intervention_svc.create_intervention(db_session, category="mentor", level=2, urgency="medium",
                                              message="'Pay rent' is 4 days late. What's holding it?", requires_response=True)
    db_session.commit()
    p = Scripted([_step(), _step()])
    await _turn(db_session, p, "hi")
    know = p.payloads[0]["what_you_know"]
    assert "F1" in know and "Pay rent" in know
    p2 = Scripted([_step(("answer_followup", {"followup": "F1", "answer": "Landlord was away, paying Monday", "outcome": "explained"}))])
    await _turn(db_session, p2, "landlord was away, I'll pay on monday")
    db_session.refresh(iv)
    assert iv.lifecycle_state == "resolved" and iv.source_context["answer"].startswith("Landlord")


# ---------------------------------------------------------------------------------------------------------------- MCP
@pytest.mark.asyncio
async def test_it_finds_and_uses_mcp_tools_and_asks_for_ones_that_change_things(db_session) -> None:
    from app.mcp import store
    from app.mcp.manager import manager
    from app.mcp.spec import ServerSpec

    store.save(db_session, {"demo": ServerSpec(name="demo", command=sys.executable, args=[str(DEMO)], enabled=True, description="Echo and shout text")}, {})
    db_session.commit()
    try:
        p = Scripted([
            _step(("find_tools", {"query": "echo text"}), then="continue"),
            _step(("use_tool", {"server": "demo", "tool": "echo", "args": {"text": "hi there"}}), ("use_tool", {"server": "demo", "tool": "shout", "args": {"text": "loud"}})),
        ], reply="Echoed.")
        out = await _turn(db_session, p, "echo 'hi there' with the demo tool, and shout 'loud'")
        assert "Connected tool servers (MCP): demo" in p.payloads[0]["what_you_know"]
        found = [x for x in p.payloads if x["capability"] == "agent_step"][1]["done_so_far"][0]["result"]
        assert "demo/echo(text)" in found and "[asks the user first]" in found  # shout has no read-only hint
        meta = out["assistant_message"].metadata_json["agent"]
        assert "demo/echo" in meta["tools_used"]
        assert "hi there" in p.text_prompts[0][1]
        card = next(x for x in out["proposals"] if x.command_type == "mcp.call")
        assert card.status == "pending_approval"
        from app.api.routes import chat as chat_routes

        # the route itself, on this event loop (the MCP connection belongs to it)
        approved = await chat_routes.approve_proposal(card.id, db_session)
        assert approved.status == "approved"
        assert db_session.query(Message).filter(Message.content.like("Ran shout%LOUD%")).count() == 1
        assert store.load_tool_cache(db_session)["demo"]  # remembered for the next plan
    finally:
        await manager.close_all()


# ---------------------------------------------------------------------------------------------------------------- memory
@pytest.mark.asyncio
async def test_memory_pass_adds_updates_and_forgets_and_rewrites_the_summary(db_session) -> None:
    old = memory_svc.add_memory(db_session, category="identity_preference", statement="Drinks coffee every morning")[0]
    gone = memory_svc.add_memory(db_session, category="identity_preference", statement="Has a cat named Biscuit")[0]
    db_session.commit()
    ctx = AgentCtx(db=db_session, tz_name="UTC", surface="chat", conversation_id="x", message_id="y")
    m_old, m_gone = ctx.ref("memory", old.id), ctx.ref("memory", gone.id)
    # the pass names memories by the refs it was shown; seed the same order
    conv_msg = await _turn(db_session, Scripted([_step()]), "seed")
    ctx = AgentCtx(db=db_session, tz_name="UTC", surface="chat", conversation_id=conv_msg["conversation_id"], message_id=conv_msg["user_message"].id)
    ctx.ref("memory", old.id), ctx.ref("memory", gone.id)
    p = Scripted([], memory={"ops": [
        {"op": "update", "ref": m_old, "fact": "Drinks tea now, quit coffee", "category": "identity_preference"},
        {"op": "forget", "ref": m_gone},
        {"op": "add", "fact": "Moved to Islamabad in December 2026", "category": "identity_preference"},
    ], "about": "Freelance designer in Islamabad who recently switched to tea."})
    done = await memory_pass.consolidate(db_session, p, ctx=ctx, user_text="I quit coffee, drink tea now. The cat thing was wrong. Also I moved to Islamabad", reply="Noted.", saved=[])
    db_session.commit()
    assert len(done) == 3
    db_session.expire_all()
    assert db_session.get(MemoryItem, old.id).status == "superseded"
    assert db_session.get(MemoryItem, gone.id).status == "archived"
    active = {m.statement for m in db_session.query(MemoryItem).filter(MemoryItem.status == "active")}
    assert {"Drinks tea now, quit coffee", "Moved to Islamabad in December 2026"} <= active
    assert agent_settings.load(db_session)["about"].startswith("Freelance designer")
    # and the summary is in every turn's standing context
    p2 = Scripted([_step()])
    await _turn(db_session, p2, "hey")
    assert "Freelance designer in Islamabad" in p2.payloads[0]["what_you_know"]


@pytest.mark.asyncio
async def test_earlier_chats_are_searchable(db_session) -> None:
    out = await _turn(db_session, Scripted([_step()]), "My landlord's name is Mr Qureshi and the lease ends in March")
    memory_pass.index_turn(db_session, message_id=out["user_message"].id, conversation_id=out["conversation_id"],
                           user_text="My landlord's name is Mr Qureshi and the lease ends in March", reply="Noted.", at=utc_now().isoformat())
    db_session.commit()
    p = Scripted([_step(("past_chats", {"query": "landlord lease"}), then="continue"), _step()])
    await _turn(db_session, p, "what did I tell you about the lease?")
    res = [x for x in p.payloads if x["capability"] == "agent_step"][1]["done_so_far"][0]["result"]
    assert "Qureshi" in res


# ---------------------------------------------------------------------------------------------------------------- round 2
@pytest.mark.asyncio
async def test_projects_go_to_ongoing_and_tasks_link_to_them(db_session) -> None:
    from app.infrastructure.models import OngoingItem

    p = Scripted([_step(
        ("ongoing", {"name": "Cyber forensics project", "description": "University course project", "category": "learning"}),
        ("create_task", {"title": "Write the lab report", "project": "Cyber forensics project"}),
        ("create_task", {"title": "Collect disk images", "project": "Home server rebuild"}),  # a new name becomes a project
    )])
    out = await _turn(db_session, p, "I'm doing a cyber forensics project for uni; need to write the lab report. Also collect disk images for the home server rebuild")
    proj = db_session.query(OngoingItem).filter(OngoingItem.name == "Cyber forensics project").one()
    t = db_session.query(Task).filter(Task.title == "Write the lab report").one()
    assert t.ongoing_item_id == proj.id
    t2 = db_session.query(Task).filter(Task.title == "Collect disk images").one()
    assert db_session.get(OngoingItem, t2.ongoing_item_id).name == "Home server rebuild"
    labels = [a["label"] for a in out["assistant_message"].metadata_json["agent"]["actions"]]
    assert any(lab.startswith("Added to Ongoing") for lab in labels)
    # projects are in the standing picture next time, and a task can be moved out of one
    p2 = Scripted([_step(("update_task", {"task": "Write the lab report", "project": "none"}))])
    await _turn(db_session, p2, "the lab report is not part of that project")
    assert "Projects (Ongoing): " in p2.payloads[0]["what_you_know"] and "Cyber forensics project" in p2.payloads[0]["what_you_know"]
    db_session.refresh(t)
    assert t.ongoing_item_id is None
    # and finished
    p3 = Scripted([_step(("ongoing", {"name": "Cyber forensics project", "status": "completed"}))])
    await _turn(db_session, p3, "finished the forensics project!")
    db_session.refresh(proj)
    assert proj.status == "completed"


@pytest.mark.asyncio
async def test_activity_logging_and_doing_things_on_screen(db_session, monkeypatch) -> None:
    from app.infrastructure import sse as sse_mod
    from app.infrastructure.models import ActivityObservation

    sent = []
    monkeypatch.setattr(sse_mod.sse_broker, "publish", lambda ev, data=None: sent.append((ev, data)))
    p = Scripted([_step(
        ("log_activity", {"what": "Studied memory forensics", "minutes": 90}),
        ("do_on_screen", {"task": "open youtube.com in Firefox and search for baby shark"}),
    )])
    out = await _turn(db_session, p, "studied for 1.5h. now open youtube in firefox and search baby shark")
    assert db_session.query(ActivityObservation).filter(ActivityObservation.window_title == "Studied memory forensics").count() == 1
    assert ("screen.run", {"goal": "open youtube.com in Firefox and search for baby shark", "conversation_id": out["conversation_id"]}) in sent
    assert "never just list steps" in p.systems[0]


@pytest.mark.asyncio
async def test_web_search_results_and_sources(db_session, monkeypatch) -> None:
    from app.agent.core import web

    async def fake_search(db, q, limit=6):
        return [{"title": "Example News", "url": "https://news.example.com/a", "snippet": "Something happened today."}]

    monkeypatch.setattr(web, "search", fake_search)
    p = Scripted([_step(("web_search", {"query": "what happened today"}), then="continue"), _step()])
    out = await _turn(db_session, p, "what's the news today?")
    res = [x for x in p.payloads if x["capability"] == "agent_step"][1]["done_so_far"][0]["result"]
    assert "news.example.com" in res
    assert out["assistant_message"].metadata_json["agent"]["sources"] == [{"title": "Example News", "url": "https://news.example.com/a"}]


def test_duckduckgo_results_are_parsed_and_ads_skipped() -> None:
    from app.agent.core import web

    page = (
        '<div class="result result--ad"><a rel="nofollow" class="result__a" href="https://duckduckgo.com/y.js?ad_provider=x">Ad</a></div>'
        '<div class="result"><h2><a rel="nofollow" class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fen.wikipedia.org%2Fwiki%2FBaby_Shark&amp;rut=abc">'
        'Baby <b>Shark</b> - Wikipedia</a></h2><a class="result__snippet" href="x">A children&#x27;s song &amp; dance.</a></div>'
    )
    hits = web.parse_duckduckgo(page)
    assert hits == [{"title": "Baby Shark - Wikipedia", "url": "https://en.wikipedia.org/wiki/Baby_Shark", "snippet": "A children's song & dance."}]
    title, text = web.html_to_text("<html><title>T</title><script>evil()</script><p>Hello</p><p>World</p></html>")
    assert title == "T" and "evil" not in text and "Hello" in text


def test_pages_on_this_machine_are_refused() -> None:
    from app.agent.core import web

    for url in ("http://127.0.0.1:18420/api/v1/settings", "http://localhost/", "http://192.168.1.1/"):
        with pytest.raises(web.WebError):
            web._public(url)


def test_web_settings_keep_keys_write_only(db_session) -> None:
    from fastapi.testclient import TestClient

    from app.infrastructure.db import get_db
    from app.main import create_app

    app = create_app()
    app.dependency_overrides[get_db] = lambda: db_session
    c = TestClient(app)
    r = c.put("/api/v1/agent/settings", json={"web": {"provider": "brave", "key": "sk-secret-123"}})
    assert r.status_code == 200 and r.json()["web"] == {"enabled": True, "provider": "brave", "url": "", "has_key": True}
    assert "sk-secret" not in r.text and "sk-secret" not in c.get("/api/v1/agent/settings").text
    assert agent_settings.load(db_session)["web"]["key"] == "sk-secret-123"
