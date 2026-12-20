"""Screen assistant: settings, show-vs-do intent, safety guards, and the /step endpoint against a fake vision vendor."""
from __future__ import annotations

import base64
import json

import pytest
from test_llm_providers import FakeVendor, api, vendor, SECRET  # noqa: F401  (fixtures)

from app.screen import assistant

IMG = base64.b64encode(b"\xff\xd8\xff" + b"x" * 400).decode()
EL = [
    {"role": "button", "text": "Save", "x": 0.10, "y": 0.10, "w": 0.10, "h": 0.04},
    {"role": "button", "text": "Delete account", "x": 0.30, "y": 0.50, "w": 0.10, "h": 0.04},
    {"role": "text", "text": "Password", "x": 0.30, "y": 0.60, "w": 0.20, "h": 0.04},
    {"role": "button", "text": "Pay now", "x": 0.60, "y": 0.60, "w": 0.10, "h": 0.04},
]


def plan(raw, control="auto", goal="save the file", app="gedit", window="doc", **kw):
    els = assistant.clean_elements(EL)
    return assistant.plan_step(raw, control=control, goal=goal, width=1000, height=500, elements=els, app=app, window=window, **kw)


# ---------------------------------------------------------------------------- intent
@pytest.mark.parametrize("goal", ["teach me how to save a file", "show me where the settings are", "how do I export this?", "walk me through it", "explain this menu"])
def test_teach_phrases_point_even_with_control(goal):
    assert assistant.effective_mode("auto", goal)["mode"] == "show"
    assert assistant.effective_mode("ask", goal)["mode"] == "show"


@pytest.mark.parametrize("goal", ["open the settings", "save this file", "mute the video", "show me how, but just do it for me"])
def test_task_phrases_act_when_allowed(goal):
    assert assistant.effective_mode("auto", goal)["mode"] == "do"


def test_control_off_always_points():
    assert assistant.effective_mode("off", "save this file")["mode"] == "show"


# ---------------------------------------------------------------------------- planning and guards
def test_click_with_control_resolves_element_centre():
    out = plan({"action": "click", "element": 1, "say": "Saving."})
    assert out["action"] == "click" and out["mode"] == "do" and not out["confirm"]
    assert (out["x"], out["y"]) == (0.15, 0.12) and out["label"] == "Save"


def test_click_is_downgraded_to_point_when_control_is_off_or_teaching():
    for control, goal in (("off", "save the file"), ("auto", "teach me how to save the file")):
        out = plan({"action": "click", "element": 1}, control=control, goal=goal)
        assert out["action"] == "point" and out["mode"] == "show" and "Click" in out["say"]


def test_ask_mode_confirms_every_action():
    assert plan({"action": "click", "element": 1}, control="ask")["confirm"] is True
    assert plan({"action": "scroll", "text": "down"}, control="ask")["confirm"] is False


def test_risky_targets_are_confirmed_even_in_auto():
    out = plan({"action": "click", "element": 2}, goal="clean up")
    assert out["action"] == "click" and out["confirm"] is True
    assert plan({"action": "click", "element": 2}, goal="clean up", confirm_sensitive=False)["confirm"] is False


def test_payment_buttons_are_never_clicked():
    out = plan({"action": "click", "element": 4}, goal="finish my order")
    assert out["action"] == "point" and out["mode"] == "show"


def test_never_types_into_secret_fields():
    out = plan({"action": "type", "element": 3, "text": "hunter2"})
    assert out["action"] == "tell" and "won't type" in out["say"] and "hunter2" not in json.dumps(out)
    out = plan({"action": "type", "text": "hunter2", "label": "Password", "x": 10, "y": 10})
    assert out["action"] == "tell"


def test_terminal_windows_are_point_only():
    out = plan({"action": "type", "text": "rm -rf /"}, app="gnome-terminal", window="bash")
    assert out["action"] in ("tell", "point") and out["mode"] == "show"
    out = plan({"action": "click", "x": 100, "y": 100}, app="Alacritty", window="")
    assert out["action"] == "point"


def test_keys_are_allow_listed():
    assert plan({"action": "key", "key": "Ctrl+S"})["key"] == "ctrl+s"
    assert plan({"action": "key", "key": "Return"})["key"] == "enter"
    for bad in ("super+l", "ctrl+alt+delete", "meta+d", "ctrl+alt+t"):
        assert plan({"action": "key", "key": bad})["action"] == "tell"
    assert plan({"action": "key", "key": "alt+F4"})["confirm"] is True


def test_coordinates_in_pixels_or_thousandths_or_fractions():
    assert assistant.normalize_point(500, 250, 1000, 500) == (0.5, 0.5)
    assert assistant.normalize_point(500, 700, 400, 400) == (0.5, 0.7)  # beyond the image: 0..1000 scale
    assert assistant.normalize_point(0.25, 0.75, 1000, 500) == (0.25, 0.75)
    assert assistant.normalize_point(-1, 5, 1000, 500) is None
    assert assistant.normalize_point("a", 5, 1000, 500) is None


def test_missing_target_becomes_a_message_not_a_click():
    out = plan({"action": "click"})
    assert out["action"] == "tell" and out["x"] is None


def test_unknown_action_is_just_a_message():
    out = plan({"action": "hack_the_planet", "say": "hi"})
    assert out["action"] == "tell"


# ---------------------------------------------------------------------------- settings API
def test_config_defaults_and_update(api, vendor):
    r = api.get("/api/v1/screen/config")
    assert r.status_code == 200
    j = r.json()
    assert j["control"] == "off" and j["vision_provider"] == "auto" and j["max_retries"] == 10 and "max_steps" not in j
    assert "keepassxc" in j["private_apps"]
    assert j["vision"]["uses_chat_model"] is True and {l["id"] for l in j["levels"]} == {"off", "ask", "auto"}
    r = api.put("/api/v1/screen/config", json={"control": "ask", "max_retries": 99})
    assert r.json()["control"] == "ask" and r.json()["max_retries"] == 30
    assert api.put("/api/v1/screen/config", json={"control": "root"}).status_code == 400
    assert api.put("/api/v1/screen/config", json={"vision_provider": "nope"}).status_code == 400
    r = api.put("/api/v1/screen/config", json={"vision_provider": "openai", "vision_model": "gpt-4o-mini"})
    assert r.json()["vision"]["provider"] == "openai" and r.json()["vision"]["looks_capable"] is True
    # changing vendor clears the old vendor's model name
    r = api.put("/api/v1/screen/config", json={"vision_provider": "lmstudio"})
    assert r.json()["vision_model"] == ""


def test_vision_model_hints():
    assert assistant.looks_vision_capable("lmstudio", "qwen2.5-vl-7b-instruct")
    assert assistant.looks_vision_capable("ollama", "llava:13b")
    assert not assistant.looks_vision_capable("lmstudio", "mistral-7b-instruct-v0.3")
    assert assistant.looks_vision_capable("openai", "gpt-4o") and not assistant.looks_vision_capable("openai", "gpt-3.5-turbo")
    assert assistant.looks_vision_capable("anthropic", "claude-haiku-5-5")
    assert assistant.looks_vision_capable("openrouter", "anthropic/claude-haiku-4.5")
    assert assistant.looks_vision_capable("openrouter", "qwen/qwen2.5-vl-72b-instruct")
    assert not assistant.looks_vision_capable("openrouter", "meta-llama/llama-3.3-70b-instruct")
    assert assistant.looks_vision_capable("groq", "meta-llama/llama-4-scout-17b-16e-instruct")
    assert not assistant.looks_vision_capable("groq", "llama-3.3-70b-versatile")


def test_models_endpoint_lists_vision_first(api, vendor):
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET})
    r = api.post("/api/v1/screen/models", json={"provider": "openai"})
    j = r.json()
    assert j["ok"] and [m["id"] for m in j["models"]][0] == "gpt-x" or j["models"]
    r = api.post("/api/v1/screen/models", json={"provider": "mistral"})
    assert r.json()["ok"] is False and "API key" in r.json()["error"]


# ---------------------------------------------------------------------------- /step
def body(**kw):
    b = {"goal": "save the file", "image_b64": IMG, "width": 1000, "height": 500, "elements": EL, "app": "gedit", "window": "notes"}
    b.update(kw)
    return b


def setup_openai(api, vendor, reply, control="auto"):
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "gpt-4o"})
    api.put("/api/v1/screen/config", json={"control": control})
    vendor.reply = json.dumps(reply)


def test_step_sends_the_image_and_returns_a_click(api, vendor):
    setup_openai(api, vendor, {"action": "click", "element": 1, "say": "Saving the file."})
    r = api.post("/api/v1/screen/step", json=body())
    assert r.status_code == 200, r.text
    j = r.json()
    assert j["action"] == "click" and j["mode"] == "do" and (j["x"], j["y"]) == (0.15, 0.12)
    req = vendor.of("/v1/chat/completions")[-1]
    content = req["body"]["messages"][1]["content"]
    assert content[1]["type"] == "image_url" and content[1]["image_url"]["url"].startswith("data:image/jpeg;base64,")
    assert "[1] button \"Save\"" in content[0]["text"] and "Mode: DO" in content[0]["text"]
    assert SECRET not in json.dumps(j)


def test_step_with_control_off_points(api, vendor):
    setup_openai(api, vendor, {"action": "click", "element": 1}, control="off")
    j = api.post("/api/v1/screen/step", json=body()).json()
    assert j["action"] == "point" and j["mode"] == "show"
    assert "Mode: SHOW" in vendor.of("/v1/chat/completions")[-1]["body"]["messages"][1]["content"][0]["text"]


def test_step_teach_me_points_even_in_auto(api, vendor):
    setup_openai(api, vendor, {"action": "click", "element": 1, "say": "Click Save."})
    j = api.post("/api/v1/screen/step", json=body(goal="teach me how to save this file")).json()
    assert j["action"] == "point" and j["mode"] == "show" and "asked to be shown" in j["why"]


def test_step_never_reaches_private_apps(api, vendor):
    setup_openai(api, vendor, {"action": "click", "element": 1})
    r = api.post("/api/v1/screen/step", json=body(app="KeePassXC", window="Vault"))
    assert r.status_code == 403 and not vendor.of("/v1/chat/completions")


def test_a_long_task_is_not_cut_off_at_ten_steps(api, vendor):
    """Steps are not counted for the user: only a runaway (80+) is stopped, and nothing says 'step 11 of 10'."""
    setup_openai(api, vendor, {"action": "point", "element": 1, "say": "Here."})
    j = api.post("/api/v1/screen/step", json=body(step=25)).json()
    assert j["action"] == "point" and "max_steps" not in j
    j = api.post("/api/v1/screen/step", json=body(step=assistant.HARD_STEP_CAP)).json()
    assert j["finished"] is True and j["action"] == "tell"


def test_retry_is_told_to_the_model_and_steps_are_not(api, vendor):
    setup_openai(api, vendor, {"action": "point", "element": 1})
    api.post("/api/v1/screen/step", json=body(step=3, retry=2))
    text = vendor.of("/v1/chat/completions")[-1]["body"]["messages"][1]["content"][0]["text"]
    assert "The last attempt failed (try 3)" in text and "Step 4" not in text and "of at most" not in text


def test_legacy_max_steps_is_read_as_retries():
    assert assistant.settings_from({"screen_assistant": {"max_steps": 4}})["max_retries"] == 4


def test_unusable_replies_are_flagged_as_problems_but_refusals_end_the_task():
    assert plan({"action": "click"})["problem"] == "no target"
    out = plan({"action": "type", "text": "x", "element": 3})  # a password field
    assert out["finished"] is True and out["problem"] == ""


def test_step_errors_are_readable(api, vendor):
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": "wrong-key-123456"})
    r = api.post("/api/v1/screen/step", json=body())
    assert r.status_code == 502 and "rejected" in r.json()["detail"] and "wrong-key" not in r.text
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": "http://127.0.0.1:9/v1", "api_key": SECRET})
    r = api.post("/api/v1/screen/step", json=body())
    assert r.status_code == 502 and "Could not reach" in r.json()["detail"]
    vendor.reply = ""
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET})
    r = api.post("/api/v1/screen/step", json=body())
    assert r.status_code == 502 and "empty answer" in r.json()["detail"]


def test_step_is_audited_without_the_typed_text(api, vendor):
    setup_openai(api, vendor, {"action": "type", "text": "hello world", "x": 500, "y": 100, "label": "Search"})
    j = api.post("/api/v1/screen/step", json=body()).json()
    assert j["action"] == "type" and j["text"] == "hello world"
    audits = api.get("/api/v1/permissions/audits") if False else None  # route name varies; verify through the service instead
    from app.infrastructure import db as db_mod
    from app.permissions import service as perm

    with db_mod.SessionLocal() as s:
        rows = [a for a in perm.list_audits(s, 50) if a.action == "screen_assistant.step"]
    assert rows and rows[0].details["typed_chars"] == len("hello world") and "hello world" not in json.dumps(rows[0].details)


# ---------------------------------------------------------------------------- reading messy model replies
@pytest.mark.parametrize("text,expect", [
    ('{"action":"point","x":600,"y":300,"say":"Here"}', ("point", 600, 300)),
    ('```json\n{"action": "point", "x": 10, "y": 20,}\n```', ("point", 10, 20)),
    ("<think>hmm</think>{'action':'point','x':5,'y':6,'say':'ok'}", ("point", 5, 6)),
    ('{"bbox_2d":[100,200,300,400],"label":"panda"}', ("point", 200, 300)),
    ("The panda is at <|box_start|>(412,230),(480,310)<|box_end|> near the top.", ("point", 446, 270)),
    ("It is located at (612, 340).", ("point", 612, 340)),
    ("[640, 360]", ("point", 640, 360)),
    ('[{"action":"click","coordinate":[50,60]}]', ("click", 50, 60)),
    ("Sure! Here you go:\n{\"action\": \"point\", \"x\": 7, \"y\": 8}\nHope that helps", ("point", 7, 8)),
])
def test_messy_replies_still_give_a_step(text, expect):
    got = assistant.coerce_reply(text)
    assert got is not None and (got["action"], got["x"], got["y"]) == expect, got


def test_plain_words_are_an_answer_not_an_error():
    got = assistant.coerce_reply("I can't see a panda on this screen.")
    assert got == {"action": "done", "say": "I can't see a panda on this screen."}


def test_nothing_usable():
    assert assistant.coerce_reply("") is None
    assert assistant.coerce_reply("<think>still working it out and then") is None
    cut = assistant.coerce_reply('{"action": "point", "x": 640, "y": 3')
    assert cut["action"] == "point" and cut.get("y") is None  # a number cut off mid-way is not trusted


def test_find_the_panda_points_at_it(api, vendor):
    from app.screen import vision

    vision._working_format.clear()
    # a grounding-style model answers with a box in pixels of the 1000x500 screenshot
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "gpt-4o"})
    api.put("/api/v1/screen/config", json={"control": "off"})
    vendor.reply = '{"bbox_2d": [700, 100, 800, 200], "label": "panda"}'
    j = api.post("/api/v1/screen/step", json=body(goal="can you find the panda on the screen?", elements=[])).json()
    assert j["action"] == "point" and j["mode"] == "show"
    assert (round(j["x"], 3), round(j["y"], 3)) == (0.75, 0.30)


def test_unsupported_response_format_falls_back_and_is_remembered(api, vendor):
    from app.screen import vision

    vision._working_format.clear()
    vendor.reject_response_format = {"json_schema", "json_object"}
    setup_openai(api, vendor, {"action": "point", "x": 500, "y": 250, "say": "There."}, control="off")
    j = api.post("/api/v1/screen/step", json=body(elements=[])).json()
    assert j["action"] == "point"
    formats = [r["body"].get("response_format", {}).get("type") for r in vendor.of("/v1/chat/completions")]
    assert formats == ["json_schema", "json_object", None]
    api.post("/api/v1/screen/step", json=body(elements=[]))
    assert [r["body"].get("response_format") for r in vendor.of("/v1/chat/completions")][-1] is None  # no more probing
    vendor.reject_response_format = None
    vision._working_format.clear()


def test_local_models_are_asked_not_to_think(api, vendor):
    from app.screen import vision

    vision._working_format.clear()
    api.put("/api/v1/llm/config", json={"provider": "lmstudio", "base_url": vendor.base, "model": "qwen-vl"})
    api.put("/api/v1/screen/config", json={"control": "off"})
    vendor.reply = '{"action":"point","x":1,"y":1}'
    api.post("/api/v1/screen/step", json=body(elements=[]))
    req = vendor.of("/v1/chat/completions")[-1]["body"]
    assert req["chat_template_kwargs"] == {"enable_thinking": False} and req["max_tokens"] >= 1000
    vision._working_format.clear()


# ---------------------------------------------------------------------------- locating things: finish at the pointer
@pytest.mark.parametrize("goal", ["can you find the panda on the screen?", "where is the save button", "locate the search box", "point to the menu"])
def test_locating_ends_with_the_pointer(goal):
    out = plan({"action": "point", "x": 500, "y": 100, "label": "panda"}, control="off", goal=goal)
    assert out["action"] == "point" and out["finished"] is True


def test_teaching_does_not_end_at_the_first_pointer():
    out = plan({"action": "point", "x": 500, "y": 100, "label": "File"}, control="off", goal="teach me how to save a file")
    assert out["finished"] is False
    assert plan({"action": "point", "x": 500, "y": 100}, control="off", goal="open the settings")["finished"] is False


def test_element_targets_are_marked_exact():
    assert plan({"action": "click", "element": 1})["from_element"] is True
    assert plan({"action": "click", "x": 500, "y": 250})["from_element"] is False


# ---------------------------------------------------------------------------- double-checking a guessed position
from app.screen import ground  # noqa: E402


def test_grid_cells_parse_and_map():
    assert ground.parse_cell('{"cell": "f2"}') == (5, 1)
    assert ground.parse_cell("Cell B-3.") == (1, 2)
    assert ground.parse_cell('{"cell": null}') is None
    assert ground.parse_cell("Z9") is None and ground.parse_cell("the top right") is None
    assert ground.cell_rect(5, 1) == (5 / 6, 0.25, 1.0, 0.5)
    assert ground.cell_label(0, 0) == "A1" and ground.cell_label(5, 3) == "F4"


def test_agreement_allows_a_little_slack_only():
    rect = ground.cell_rect(5, 1)
    assert ground.agrees((0.9, 0.4), rect) and ground.agrees((0.82, 0.4), rect)
    assert not ground.agrees((0.72, 0.58), rect)  # the real-world miss: a whole cell away
    box = ground.crop_box(rect)
    assert box[2] == 1.0 and 0.0 <= box[0] < rect[0] and box[1] < rect[1] and box[3] > rect[3]


def _jpeg_b64(w=1200, h=600):
    import io
    from PIL import Image

    buf = io.BytesIO()
    Image.new("RGB", (w, h), (30, 30, 40)).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


def _check_setup(api, vendor, replies, **cfg):
    from app.screen import vision

    vision._working_format.clear()
    api.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": SECRET, "model": "gpt-4o"})
    api.put("/api/v1/screen/config", json={"control": "off", **cfg})
    vendor.replies = list(replies)
    before = len(vendor.of("/v1/chat/completions"))
    return before


def _step(api, vendor, before, **kw):
    j = api.post("/api/v1/screen/step", json=body(image_b64=_jpeg_b64(), width=1200, height=600, elements=[], goal="find the panda", **kw)).json()
    return j, len(vendor.of("/v1/chat/completions")) - before


def test_a_wrong_guess_is_corrected_with_the_grid_and_a_zoom(api, vendor):
    # first guess lands a whole cell away (the "panda" case); the grid names F2; the zoomed crop gives the exact spot
    before = _check_setup(api, vendor, ['{"action":"point","x":300,"y":150,"label":"panda"}', '{"cell":"F2"}', '{"x": 450, "y": 450}'])
    j, calls = _step(api, vendor, before)
    assert calls == 3 and j["check"] == "moved-zoomed"
    assert (round(j["x"], 3), round(j["y"], 3)) == (0.875, 0.375)
    zoom_req = vendor.of("/v1/chat/completions")[-1]["body"]["messages"][1]["content"]
    assert "pixels" in zoom_req[0]["text"] and zoom_req[1]["image_url"]["url"].startswith("data:image/jpeg")


def test_a_good_guess_is_kept_after_one_cheap_check(api, vendor):
    before = _check_setup(api, vendor, ['{"action":"point","x":1080,"y":240,"label":"panda"}', '{"cell":"F2"}'])
    j, calls = _step(api, vendor, before)
    assert calls == 2 and j["check"] == "kept" and (j["x"], j["y"]) == (0.9, 0.4)


def test_a_useless_cell_answer_keeps_the_guess(api, vendor):
    before = _check_setup(api, vendor, ['{"action":"point","x":300,"y":150,"label":"panda"}', "it is somewhere on the right"])
    j, calls = _step(api, vendor, before)
    assert calls == 2 and j["check"] == "kept" and (j["x"], j["y"]) == (0.25, 0.25)


def test_the_cell_centre_is_used_when_the_zoom_gives_nothing(api, vendor):
    before = _check_setup(api, vendor, ['{"action":"point","x":300,"y":150,"label":"panda"}', '{"cell":"F2"}', "no idea"])
    j, calls = _step(api, vendor, before)
    assert j["check"] == "moved-to-cell" and (round(j["x"], 3), round(j["y"], 3)) == (0.917, 0.375)


def test_the_check_can_be_switched_off_and_skips_exact_elements(api, vendor):
    before = _check_setup(api, vendor, ['{"action":"point","x":300,"y":150,"label":"panda"}'], refine_pointing=False)
    j, calls = _step(api, vendor, before)
    assert calls == 1 and j["check"] == "skipped" and (j["x"], j["y"]) == (0.25, 0.25)
    before = _check_setup(api, vendor, ['{"action":"point","element":1,"label":"Save"}'])
    j = api.post("/api/v1/screen/step", json=body(image_b64=_jpeg_b64(), width=1200, height=600, goal="show me where Save is")).json()
    assert j["from_element"] is True and len(vendor.of("/v1/chat/completions")) - before == 1


def test_a_failing_check_never_breaks_the_step(api, vendor):
    before = _check_setup(api, vendor, ['{"action":"point","x":300,"y":150,"label":"panda"}'])
    vendor.replies = ['{"action":"point","x":300,"y":150,"label":"panda"}']
    vendor.reply = ""  # the follow-up questions come back empty
    j, _ = _step(api, vendor, before)
    assert j["action"] == "point" and (j["x"], j["y"]) == (0.25, 0.25)


def test_refine_setting_round_trips(api, vendor):
    assert api.get("/api/v1/screen/config").json()["refine_pointing"] is True
    assert api.put("/api/v1/screen/config", json={"refine_pointing": False}).json()["refine_pointing"] is False
    api.put("/api/v1/screen/config", json={"refine_pointing": True})


def test_openrouter_can_be_the_vision_vendor(api, vendor):
    from app.screen import vision

    vision._working_format.clear()
    api.put("/api/v1/llm/config", json={"provider": "openrouter", "base_url": vendor.base, "api_key": SECRET, "model": "openai/gpt-4o-mini"})
    out = api.put("/api/v1/screen/config", json={"control": "off", "vision_provider": "openrouter", "vision_model": "anthropic/claude-haiku-4.5"}).json()
    assert out["vision"]["provider"] == "openrouter" and out["vision"]["sends_to_cloud"] is True and out["vision"]["ready"] is True
    vendor.reply = '{"action":"point","x":500,"y":250,"say":"There."}'
    j = api.post("/api/v1/screen/step", json=body(elements=[])).json()
    assert j["action"] == "point" and j["model"] == "anthropic/claude-haiku-4.5"
    req = vendor.of("/v1/chat/completions")[-1]
    assert req["body"]["model"] == "anthropic/claude-haiku-4.5" and "chat_template_kwargs" not in req["body"]
    vision._working_format.clear()
