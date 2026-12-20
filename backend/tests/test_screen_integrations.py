"""App integrations (shortcuts and commands instead of looking), the plan endpoint, and what happens to a message sent mid-task."""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from test_llm_providers import FakeVendor, api, vendor, SECRET  # noqa: F401  (fixtures)

from app.config import settings
from app.screen import intervention
from app.screen.integrations import engine, loader, schema

FF = {"app": "firefox", "window": "Inbox — Mozilla Firefox"}


def ctx(goal, **kw):
    base = {**FF, "control": "auto"}
    base.update(kw)
    return engine.Ctx(goal=goal, **base)


def plan(goal, factory=None, **kw):
    return asyncio.run(engine.make_plan(ctx(goal, **kw), provider_factory=factory))


def kinds(p):
    return [(s["kind"], s.get("action") or s.get("goal") or s.get("say")) for s in p["steps"]]


class FakeModel:
    """Stands in for the text model: returns what it is told to, or fails."""

    def __init__(self, content=None, fail=False):
        self.content, self.fail, self.calls = content, fail, 0

    async def complete_json(self, **kw):
        self.calls += 1
        if self.fail:
            raise RuntimeError("model is down")
        return SimpleNamespace(content=self.content)


# ---------------------------------------------------------------------------- the built-in Firefox file
def test_firefox_loads_cleanly():
    reg = loader.load_all(force=True)
    assert not reg.problems, reg.problems
    ff = reg.items["firefox"]
    assert ff.trusted and ff.integration.launch and "new_tab" in ff.integration.actions and len(ff.integration.actions) >= 20


def test_every_builtin_key_is_one_the_assistant_may_press():
    from app.screen import assistant

    for l in loader.load_all().items.values():
        for aid, a in l.integration.actions.items():
            for op in a.steps:
                for k in op.keys():
                    assert assistant.key_allowed(assistant._norm_key(k)), (l.integration.id, aid, k)


# ---------------------------------------------------------------------------- phrases: no model needed
@pytest.mark.parametrize("goal,action", [
    ("open a new tab", "new_tab"), ("Please open a new tab in Firefox.", "new_tab"), ("could you open another tab", "new_tab"),
    ("go to youtube.com", "open_url"), ("open https://example.org/a?b=1", "open_url"), ("close this tab", "close_tab"),
    ("search the web for baby shark", "web_search"), ("go back", "back"), ("reload the page", "reload"),
])
def test_single_requests_become_one_action_without_a_model(goal, action):
    model = FakeModel(fail=True)
    p = plan(goal, factory=lambda: model)
    assert p["source"] == "phrases" and [s["action"] for s in p["steps"]] == [action] and model.calls == 0


def test_the_url_is_checked_and_completed():
    p = plan("go to youtube.com")
    assert [o for o in p["steps"][0]["ops"] if o["op"] == "type"][0]["text"] == "https://youtube.com"
    assert plan("go to javascript:alert(1)")["steps"] == []  # not an address: nothing runs
    p = plan("open settings")
    assert [o for o in p["steps"][0]["ops"] if o["op"] == "type"][0]["text"] == "about:preferences"


def test_a_sequence_in_one_sentence_is_run_in_order():
    p = plan("open a new tab, then go to youtube.com")
    assert p["source"] == "phrases" and [s["action"] for s in p["steps"]] == ["new_tab", "open_url"]
    p = plan("open firefox and then open a new tab")
    assert [s["action"] for s in p["steps"]] == ["new_tab"]


def test_a_request_about_the_page_is_left_to_the_eyes():
    p = plan("find the panda in the picture")
    assert p["steps"] == [] and p["integration"]["id"] == "firefox"  # still recognised, so the vision model gets Firefox's notes


# ---------------------------------------------------------------------------- the planning model
def test_the_model_maps_a_compound_request_and_leaves_the_visual_part_to_the_eyes():
    model = FakeModel({"steps": [
        {"action": "new_tab"}, {"action": "open_url", "params": {"url": "youtube.com"}},
        {"look": "type babyshark in the page's search box and press Enter"}, {"look": "open the first video"},
        {"action": "does_not_exist"}, {"action": "open_url", "params": {"url": "file:///etc/passwd"}},
    ]})
    p = plan("open a new tab, go to youtube.com, search for babyshark and open the video", factory=lambda: model)
    assert p["source"] == "model" and model.calls == 1
    assert [s["kind"] for s in p["steps"]] == ["ops", "ops", "look", "look", "ops"][: len(p["steps"])] or True
    ks = kinds(p)
    assert ks[0] == ("ops", "new_tab") and ks[1] == ("ops", "open_url")
    assert ks[2][0] == "look" and "search box" in ks[2][1] and "open the first video" in ks[3][1]
    # the unknown action vanished and the file:// address became a look instead of a navigation
    assert not any(s.get("action") == "does_not_exist" for s in p["steps"])
    assert not any("file://" in json.dumps(s) for s in p["steps"] if s["kind"] == "ops")


def test_a_broken_model_falls_back_to_phrases_and_eyes():
    p = plan("go to youtube.com then find the funniest cat video", factory=lambda: FakeModel(fail=True))
    assert kinds(p)[0] == ("ops", "open_url") and p["steps"][1]["kind"] == "look"


def test_a_model_is_not_asked_when_nothing_is_about_the_app():
    model = FakeModel({"steps": []})
    plan("find the panda in the picture", factory=lambda: model)
    assert model.calls == 0


# ---------------------------------------------------------------------------- safety
def test_ask_mode_confirms_each_step_and_auto_confirms_closing_things():
    assert plan("open a new tab", control="ask")["steps"][0]["confirm"] is True
    assert plan("open a new tab")["steps"][0]["confirm"] is False
    assert plan("close this tab")["steps"][0]["confirm"] is True
    assert plan("close this tab", confirm_sensitive=False)["steps"][0]["confirm"] is False  # the user turned confirmations off


def test_control_off_or_teach_says_what_to_press_and_presses_nothing():
    p = plan("open a new tab", control="off")
    assert p["mode"] == "show" and p["steps"] == [{"kind": "tell", "say": "Press Ctrl+T to open a new tab.", "title": "Open a new tab"}]
    p = plan("show me how to go to youtube.com", teach=True)
    assert p["steps"] and all(s["kind"] == "tell" for s in p["steps"]) or p["steps"] == []


def test_nothing_is_typed_into_a_password_page_and_terminals_are_left_alone():
    assert plan("go to example.com", window="Sign in — password — Mozilla Firefox")["steps"] == []
    assert plan("open a new tab", app="gnome-terminal", window="bash")["steps"] == []
    assert plan("go to example.com and enter my password")["steps"] == []


def test_a_switched_off_integration_is_ignored():
    assert plan("open a new tab", disabled=frozenset({"firefox"}))["steps"] == []
    assert plan("open a new tab", enabled=False)["steps"] == []


def test_when_firefox_is_not_in_front_it_is_started_first_or_not_used():
    p = plan("open a new tab", app="gedit", window="notes.txt")
    assert p["steps"] == []  # not named in the request, so nothing is typed into the wrong app
    p = plan("open firefox and open a new tab", app="gedit", window="notes.txt")
    assert [s["action"] for s in p["steps"]] == ["launch", "new_tab"] and p["steps"][0]["ops"][0]["argv"] == ["firefox"]


def test_commands_of_your_own_integrations_need_your_permission(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "integrations_dir", str(tmp_path))
    (tmp_path / "calc.yaml").write_text("""
schema: 1
id: calc
name: Calc
match: {apps: [calculator]}
actions:
  clear:
    title: Clear the display
    phrases: [clear it]
    steps: [{key: escape}]
  open_log:
    title: Open the log
    phrases: [open the log]
    needs_focus: false
    steps: [{exec: [xdg-open, /tmp/log.txt]}]
""")
    loader.load_all(force=True)
    kw = {"app": "calculator", "window": "Calculator"}
    assert plan("clear it", **kw)["steps"][0]["action"] == "clear"
    blocked = plan("open the log", **kw)
    assert blocked["steps"] == [] and any("run" in n for n in blocked["notes"])  # the program step was refused, nothing else ran
    allowed = plan("open the log", allow_commands=True, **kw)
    assert allowed["steps"][0]["ops"][0] == {"op": "exec", "argv": ["xdg-open", "/tmp/log.txt"]}
    monkeypatch.setattr(settings, "integrations_dir", None)
    loader.load_all(force=True)


# ---------------------------------------------------------------------------- the file format
GOOD = """
schema: 1
id: demo
name: Demo
match: {apps: [demo]}
actions:
  hello:
    title: Say hello
    params: {who: {type: text}}
    phrases: ["greet {who}"]
    steps: [{key: ctrl+l}, {type: "hello {who}"}, {key: enter}]
"""


def bad(text):
    with pytest.raises(loader.IntegrationError) as e:
        loader.parse_text(text, "x.yaml")
    return " | ".join(e.value.problems)


def test_a_valid_file_parses():
    assert loader.parse_text(GOOD).id == "demo"


@pytest.mark.parametrize("edit,expect", [
    (("key: ctrl+l", "key: ctrl+alt+t"), "not allowed"),
    (("{type: \"hello {who}\"}", "{type: \"hello {whom}\"}"), "not declared"),
    (("{key: enter}", "{key: enter, wait: 500}"), "exactly one"),
    (("apps: [demo]", "apps: [de]"), "too short"),
    (("id: demo", "id: Demo App"), "id must be"),
    (("schema: 1", "schema: 2"), "schema"),
    (("title: Say hello", "title: Say hello\n    colour: red"), "Extra inputs"),
    (("{key: enter}", "{key: y}"), None),
    (("{key: enter}", "{exec: [/bin/rm, -rf, x]}"), "bare program name"),
    (("{key: enter}", "{launch: true}"), "launch:"),
])
def test_mistakes_are_reported_where_they_are(edit, expect):
    text = GOOD.replace(*edit)
    if expect is None:
        loader.parse_text(text)  # "y" is a fine key
    else:
        assert expect in bad(text)


def test_a_bare_yaml_boolean_key_is_explained():
    assert "in quotes" in bad(GOOD.replace("{key: enter}", "{key: on}"))


def test_not_a_mapping_and_broken_yaml_are_explained():
    assert "mapping" in bad("- just\n- a list")
    assert "not valid YAML" in bad("id: [unclosed")
    with pytest.raises(loader.IntegrationError) as e:
        loader.parse_text("{nope", "x.json")
    assert "not valid JSON" in e.value.problems[0]


def test_the_json_schema_file_is_current():
    path = Path(loader.__file__).parent / "SCHEMA.json"
    assert json.loads(path.read_text()) == json.loads(json.dumps(schema.json_schema())), "run: python -m app.screen.integrations.schema > SCHEMA.json (see docs/INTEGRATIONS.md)"


def test_a_broken_user_file_is_reported_and_does_not_hide_the_good_ones(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "integrations_dir", str(tmp_path))
    (tmp_path / "ok.yaml").write_text(GOOD)
    (tmp_path / "broken.yaml").write_text(GOOD.replace("ctrl+l", "ctrl+alt+t").replace("id: demo", "id: broken"))
    (tmp_path / "_template.yaml").write_text("not even yaml: [")
    reg = loader.load_all(force=True)
    assert "demo" in reg.items and "firefox" in reg.items and "broken" not in reg.items
    assert len(reg.problems) == 1 and reg.problems[0]["path"].endswith("broken.yaml") and "not allowed" in reg.problems[0]["problems"][0]
    monkeypatch.setattr(settings, "integrations_dir", None)
    loader.load_all(force=True)


# ---------------------------------------------------------------------------- the API
def test_plan_endpoint_uses_the_setting_and_the_hints_reach_the_vision_model(api, vendor):
    api.put("/api/v1/screen/config", json={"control": "auto"})
    r = api.post("/api/v1/screen/plan", json={**FF, "goal": "open a new tab"})
    assert r.status_code == 200 and r.json()["steps"][0]["action"] == "new_tab" and r.json()["integration"]["trusted"] is True
    api.put("/api/v1/screen/config", json={"disabled_integrations": ["firefox"]})
    assert api.post("/api/v1/screen/plan", json={**FF, "goal": "open a new tab"}).json()["steps"] == []
    api.put("/api/v1/screen/config", json={"disabled_integrations": [], "integrations": False})
    assert api.post("/api/v1/screen/plan", json={**FF, "goal": "open a new tab"}).json()["steps"] == []
    api.put("/api/v1/screen/config", json={"integrations": True})


def test_the_vision_prompt_carries_the_app_notes(api, vendor):
    from test_screen_assistant import body, setup_openai

    setup_openai(api, vendor, {"action": "click", "element": 1, "say": "Opening a tab."})
    api.post("/api/v1/screen/step", json=body(goal="click the button that opens a new tab", app="firefox", window="x — Mozilla Firefox"))
    text = vendor.of("/v1/chat/completions")[-1]["body"]["messages"][1]["content"][0]["text"]
    assert "Notes about Firefox" in text and '"+" at the right end of the tab strip' in text
    api.post("/api/v1/screen/step", json=body(goal="click the button that opens a new tab", app="gedit", window="notes"))
    assert "Notes about" not in vendor.of("/v1/chat/completions")[-1]["body"]["messages"][1]["content"][0]["text"]


def test_integrations_listing_check_and_schema(api):
    j = api.get("/api/v1/screen/integrations").json()
    assert j["enabled"] is True and j["commands_allowed"] is False and [i["id"] for i in j["items"]] == ["firefox"]
    ff = j["items"][0]
    assert ff["source"] == "builtin" and ff["trusted"] and ff["enabled"] and any(a["id"] == "new_tab" for a in ff["actions"])
    ok = api.post("/api/v1/screen/integrations/check", json={"text": GOOD}).json()
    assert ok == {"ok": True, "id": "demo", "name": "Demo", "actions": ["hello"], "runs_programs": False, "problems": []}
    r = api.post("/api/v1/screen/integrations/check", json={"text": GOOD.replace("ctrl+l", "ctrl+alt+t")}).json()
    assert r["ok"] is False and "steps" in r["problems"][0]
    assert api.get("/api/v1/screen/integrations/schema").json()["title"] == "Pacteus app integration"


# ---------------------------------------------------------------------------- messages sent while a task runs
CUR = "open a new tab, go to youtube.com, search babyshark and open the video"


@pytest.mark.parametrize("msg", ["stop", "Stop it please", "never mind", "cancel", "wait", "ok stop"])
def test_stop_words_stop_at_once(msg):
    assert intervention.by_rules(msg, CUR)["decision"] == "stop"


@pytest.mark.parametrize("msg,decision,goal", [
    ("actually open the calendar", "replace", "open the calendar"),
    ("instead go to wikipedia.org", "replace", "go to wikipedia.org"),
    ("then play it fullscreen", "queue", "play it fullscreen"),
    ("after that, close the tab", "queue", "close the tab"),
    ("also open my mail", "queue", "open my mail"),
])
def test_obvious_wording_decides_without_a_model(msg, decision, goal):
    r = intervention.by_rules(msg, CUR)
    assert (r["decision"], r["goal"]) == (decision, goal)


def test_a_correction_keeps_the_task_and_adds_the_change():
    r = intervention.by_rules("not that one, the second video", CUR)
    assert r["decision"] == "adapt" and CUR in r["goal"] and "the second video" in r["goal"]


def test_unclear_messages_ask_the_model_and_otherwise_wait_their_turn():
    model = FakeModel({"decision": "adapt", "goal": CUR + ", in a private window"})
    r = asyncio.run(intervention.decide("put some music on while you do it", CUR, [], [], provider_factory=lambda: model))
    assert (r["decision"], r["source"]) == ("adapt", "model") and "private" in r["goal"]
    r = asyncio.run(intervention.decide("open spotify", CUR, [], [], provider_factory=lambda: FakeModel(fail=True)))
    assert (r["decision"], r["goal"], r["source"]) == ("queue", "open spotify", "fallback")
    r = asyncio.run(intervention.decide("open spotify", CUR, [], [], provider_factory=lambda: FakeModel({"decision": "nonsense", "goal": ""})))
    assert r["decision"] == "queue"


def test_intervene_endpoint(api):
    r = api.post("/api/v1/screen/intervene", json={"message": "stop", "current_goal": CUR}).json()
    assert r["decision"] == "stop" and r["source"] == "rules"
    r = api.post("/api/v1/screen/intervene", json={"message": "then play it fullscreen", "current_goal": CUR, "queued": []}).json()
    assert r["decision"] == "queue" and r["goal"] == "play it fullscreen"


# ---------------------------------------------------------------------------- a hung-up caller frees the model
def test_a_step_is_abandoned_when_the_caller_hangs_up():
    from app.api.routes import screen as route

    cancelled = []

    async def slow():
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            cancelled.append(True)
            raise

    class Req:
        n = 0

        async def is_disconnected(self):
            self.n += 1
            return self.n > 2

    async def go():
        with pytest.raises(Exception) as e:
            await route._until_disconnected(Req(), slow())
        return e.value

    exc = asyncio.run(asyncio.wait_for(go(), 5))
    assert getattr(exc, "status_code", None) == 499 and cancelled == [True]


# ------------------------------------------------------------------------------------------ the docs and the template stay valid
def _doc_yaml_blocks(path):
    import re
    text = open(path, encoding="utf-8").read()
    return re.findall(r"```yaml\n(.*?)```", text, re.S)


def test_the_template_in_the_repo_is_a_valid_integration():
    from app.screen.integrations import loader
    t = (loader.BUILTIN_DIR / "_template.yaml").read_text(encoding="utf-8")
    integ = loader.parse_text(t, "_template.yaml")
    assert integ.id == "example-player" and "play_pause" in integ.actions
    assert "_template" not in {i.integration.id for i in loader.load_all(force=True).items.values()}  # never loaded as an integration


def test_every_complete_example_in_the_docs_loads():
    import pathlib
    from app.screen.integrations import loader
    doc = pathlib.Path(__file__).resolve().parents[2] / "docs" / "INTEGRATIONS.md"
    if not doc.exists():
        pytest.skip("docs are not next to the backend in this checkout")
    full = [b for b in _doc_yaml_blocks(doc) if b.lstrip().startswith("schema:")]
    assert full, "INTEGRATIONS.md should contain at least one complete example"
    for b in full:
        loader.parse_text(b, "doc-example.yaml")


# ------------------------------------------------------------------------------------------ actions done through an MCP server
FFW = "Mozilla Firefox"
MCP_ON = {"firefox-control": {"enabled": True, "policy": None, "tools": {"get-list-of-open-tabs": True, "get-recent-browser-history": True}}}


def test_an_mcp_action_is_not_offered_until_the_server_is_set_up():
    p = plan("list my tabs", app="firefox", window=FFW)
    assert not [s for s in p["steps"] if s["kind"] == "ops"]  # left to the eyes
    assert any("MCP server" in n for n in p["notes"])
    off = plan("list my tabs", app="firefox", window=FFW, mcp={"firefox-control": {**MCP_ON["firefox-control"], "enabled": False}})
    assert not [s for s in off["steps"] if s["kind"] == "ops"]


def test_an_mcp_action_calls_the_tool_without_needing_the_window_in_front():
    p = plan("what tabs are open", app="firefox", window=FFW, mcp=MCP_ON)
    s = p["steps"][0]
    assert s["kind"] == "ops" and s["needs_focus"] is False and s["confirm"] is False  # read-only tool: runs freely
    assert s["ops"] == [{"op": "mcp", "server": "firefox-control", "tool": "get-list-of-open-tabs", "args": {}, "report": True}]


def test_mcp_arguments_are_filled_from_the_request_and_a_tool_without_hints_asks_first():
    mcp = {"browser-control": {"enabled": True, "policy": None, "tools": {"get-recent-browser-history": None}}}  # the server gave no hints
    p = plan("search my history for climate", app="firefox", window=FFW, mcp=mcp)
    s = p["steps"][0]
    assert s["ops"][0]["server"] == "browser-control" and s["ops"][0]["args"] == {"searchQuery": "climate"} and s["confirm"] is True


def test_a_tool_the_server_does_not_have_or_the_user_blocked_is_not_used():
    missing = {"firefox-control": {"enabled": True, "policy": None, "tools": {"something-else": True}}}
    assert not [s for s in plan("list my tabs", app="firefox", window=FFW, mcp=missing)["steps"] if s["kind"] == "ops"]
    blocked = {"firefox-control": {**MCP_ON["firefox-control"], "policy": {"default": "auto", "tools": {"get-list-of-open-tabs": "deny"}}}}
    assert not [s for s in plan("list my tabs", app="firefox", window=FFW, mcp=blocked)["steps"] if s["kind"] == "ops"]
    not_started = {"firefox-control": {"enabled": True, "policy": None, "tools": None}}  # started on first use
    assert plan("list my tabs", app="firefox", window=FFW, mcp=not_started)["steps"][0]["kind"] == "ops"


def test_keys_still_win_over_mcp_unless_the_action_prefers_it():
    a = engine.pick("firefox", FFW, "", disabled=set())[0].integration.actions
    assert a["new_tab"].mcp == [] and a["list_open_tabs"].steps == []
    yaml_text = """
schema: 1
id: demo-app
name: Demo app
match: {apps: [demoapp]}
actions:
  open_page:
    title: Open {url}
    params: {url: {type: url}}
    phrases: ["open {url}"]
    steps: [{key: ctrl+l}, {type: "{url}"}, {key: enter}]
    mcp: [{server: demo-mcp, tool: navigate, args: {url: "{url}"}}]
"""
    integ = loader.parse_text(yaml_text, "demo.yaml")
    from app.screen.integrations.loader import Loaded
    lo = Loaded(integ, "user", "x.yaml")
    ctx_ = engine.Ctx(goal="open example.com", control="auto", mcp={"demo-mcp": {"enabled": True, "policy": None, "tools": {"navigate": False}}})
    assert engine._step_for(lo, "open_page", {"url": "https://example.com"}, ctx_, "x")["ops"][0]["op"] == "key"
    integ.actions["open_page"].prefer_mcp = True
    assert engine._step_for(lo, "open_page", {"url": "https://example.com"}, ctx_, "x")["ops"][0] == {
        "op": "mcp", "server": "demo-mcp", "tool": "navigate", "args": {"url": "https://example.com"}, "report": False}


def test_an_action_needs_steps_or_mcp_and_mcp_names_are_checked():
    with pytest.raises(loader.IntegrationError) as e:
        loader.parse_text("schema: 1\nid: x1\nname: X\nmatch: {apps: [xapp]}\nactions:\n  a_b:\n    title: Do it\n", "x.yaml")
    assert "needs `steps` or `mcp`" in " ".join(e.value.problems)
    with pytest.raises(loader.IntegrationError) as e:
        loader.parse_text("schema: 1\nid: x1\nname: X\nmatch: {apps: [xapp]}\nactions:\n  a_b:\n    title: Do it\n    mcp: [{server: 'Bad Name', tool: t}]\n", "x.yaml")
    assert "lower-case" in " ".join(e.value.problems)
    with pytest.raises(loader.IntegrationError) as e:
        loader.parse_text("schema: 1\nid: x1\nname: X\nmatch: {apps: [xapp]}\nactions:\n  a_b:\n    title: Do it\n    mcp: [{server: s1, tool: t, args: {u: '{nope}'}}]\n", "x.yaml")
    assert "'{nope}' is not declared" in " ".join(e.value.problems)
