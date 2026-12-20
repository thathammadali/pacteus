"""Tuning the chat model to this app: the decision rules, and whole runs against simulated models.

A simulated model answers the app's real benchmark cases (it looks the expected answer up) the way a real model of a given
kind would: slow under grammar-constrained output, unable to produce clean JSON from the prompt alone, thinking out loud
unless told not to, or writing garbage when the sampling does not suit it. The tuning run has to find that out by itself."""
from __future__ import annotations

import asyncio
import json
import random
import socket
import threading
import time
import zlib
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.testclient import TestClient
from test_llm_providers import api, vendor  # noqa: F401  (fixtures)

from app.agent import text_tune
from app.agent.providers import registry, text_profile as tp
from app.agent.providers.pydantic_ai_provider import PydanticAIProvider

SUITES = json.loads(text_tune.SUITES_PATH.read_text(encoding="utf-8"))
INTENT = {c["input"]["message"]: c for c in SUITES["intent_routing"]}
COMMIT = {c["input"]["message"]: c for c in SUITES["commitment_extraction"]}


# ---------------------------------------------------------------------------------------------- the decision rules
def _row(ok, ms=1000, tokens=40, n=11):
    return {"n": n, "ok": ok, "ms": ms, "tokens": tokens}


def test_native_is_kept_unless_prompted_is_clearly_better():
    assert tp.choose_structured({"native": _row(10, 1000), "prompted": _row(10, 900)}, "native")[0] == "native"
    assert tp.choose_structured({"native": _row(10, 4000), "prompted": _row(10, 1500)}, "native")[0] == "prompted"
    assert tp.choose_structured({"native": _row(11, 4000), "prompted": _row(8, 1500)}, "native")[0] == "native"  # speed never buys wrong answers
    assert tp.choose_structured({"native": _row(5, 1000), "prompted": _row(10, 3000)}, "native")[0] == "prompted"


def test_the_do_not_think_switch_is_adopted_only_when_it_stops_real_thinking():
    assert tp.adopt_no_think(_row(10, tokens=400), _row(10, tokens=30))[0] is True
    assert tp.adopt_no_think(_row(10, tokens=40), _row(10, tokens=38))[0] is False
    assert tp.adopt_no_think(_row(10, tokens=400), _row(6, tokens=30))[0] is False  # cheaper but wrong


def test_the_recommended_sampling_wins_ties_and_loses_to_a_better_writer():
    rows = {"gemma": {"passed": 3, "total": 3}, "app default": {"passed": 3, "total": 3}, "neutral": {"passed": 3, "total": 3}}
    assert tp.choose_sampling(rows, ["gemma", "app default", "neutral"])[0] == "gemma"
    rows["gemma"]["passed"] = 1
    assert tp.choose_sampling(rows, ["gemma", "app default", "neutral"])[0] == "app default"


def test_sampling_candidates_follow_the_model_family():
    names = [n for n, _ in tp.sampling_candidates("unsloth/gemma-3-4b-it-GGUF")]
    assert names[0] == "gemma" and "app default" in names
    qwen = tp.sampling_candidates("qwen3.5-4b")
    assert qwen[0][0] == "qwen" and qwen[0][1] == tp.app_default() and [n for n, _ in qwen].count("app default") == 0  # identical presets are not run twice
    assert tp.sampling_candidates("some-unknown-model")[0][0] == "app default"


def test_plain_replies_are_judged_on_what_the_app_needs():
    assert tp.prose_problems("That sounds hard. Want to try a short walk tomorrow instead?") == []
    assert "empty reply" in tp.prose_problems("  ")
    assert tp.prose_problems("Sure!<end_of_turn>")[0].startswith("leaked")
    assert "answered with code or JSON instead of prose" in tp.prose_problems('{"reply": "hi"}')
    assert "repeats itself" in tp.prose_problems("I understand. " * 12)
    assert any("too long" in p for p in tp.prose_problems("word " * 200))
    assert "drifted out of English" in tp.prose_problems("これは日本語の返事です。とても長い文章になっています。")


def test_stored_profiles_apply_only_when_adaptation_is_on():
    stored: dict = {}
    tp.put(stored, "lmstudio", "m", tp.new_profile(structured="prompted"))
    assert tp.get(stored, "lmstudio", "m")["structured"] == "prompted" and tp.get(stored, "lmstudio", "other") is None
    stored["adapt_text_to_model"] = False
    assert tp.get(stored, "lmstudio", "m") is None and tp.peek(stored, "lmstudio", "m") is not None
    assert tp.forget(stored, "lmstudio", "m") and tp.peek(stored, "lmstudio", "m") is None


# ---------------------------------------------------------------------------------------------- a simulated chat model
@dataclass
class Behaviour:
    native_delay: float = 0.0  # extra seconds when the server must enforce the schema while generating
    prompted_broken: float = 0.0  # share of messages it cannot answer in clean JSON from the prompt alone
    thinks_without_switch: bool = False  # spends many tokens reasoning unless told not to
    loops_from_presence: float = 99.0  # presence_penalty at or above this makes plain replies degenerate
    leaks_above_temp: float = 99.0  # temperature above this leaks template tokens into replies
    base_delay: float = 0.01
    wrong_share: float = 0.0  # share of benchmark messages it gets wrong whatever the mode


def _oracle_intent(case) -> dict:
    return {"intents": list(case["expected_any_of"][0]), "needs_clarification": False}


def _oracle_commit(case) -> dict:
    chk = case["check"]
    if chk.get("exact_count") == 0 or not chk.get("min_items"):
        return {"items": []}
    item = {
        "kind": (chk.get("kinds") or ["commitment"])[0], "target_ref": chk.get("target_ref"), "description": "do the thing",
        "due_phrase": "tomorrow" if chk.get("has_due") else None, "counterparty": None,
        "quadrant": (chk.get("quadrant_in") or [None])[0], "is_important": True if chk.get("important") else None, "needs_clarification": False,
    }
    return {"items": [item]}


class SimText:
    def __init__(self, behaviour: Behaviour) -> None:
        self.b = behaviour
        self.requests: list[dict] = []
        app = FastAPI()

        @app.get("/v1/models")
        async def models():
            return {"data": [{"id": "sim"}]}

        @app.post("/v1/chat/completions")
        async def chat(request: Request):
            return await self.answer(await request.json())

        s = socket.socket(); s.bind(("127.0.0.1", 0)); self.port = s.getsockname()[1]; s.close()
        self.server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=self.port, log_level="error"))
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        for _ in range(100):
            if self.server.started:
                break
            time.sleep(0.05)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.port}/v1"

    def stop(self) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5)

    async def answer(self, body: dict) -> dict:
        b = self.b
        msgs = body["messages"]
        system = " ".join(str(m["content"]) for m in msgs if m["role"] == "system")
        user = str(next(m["content"] for m in reversed(msgs) if m["role"] == "user"))
        native = (body.get("response_format") or {}).get("type") == "json_schema"
        no_think = (body.get("chat_template_kwargs") or {}).get("enable_thinking") is False
        self.requests.append({"native": native, "no_think": no_think, "temperature": body.get("temperature"), "presence": body.get("presence_penalty"),
                              "top_k": body.get("top_k"), "min_p": body.get("min_p"), "max_tokens": body.get("max_tokens"), "system": system[:30]})
        await asyncio.sleep(b.base_delay + (b.native_delay if native else 0.0))
        message = {"role": "assistant"}
        tokens = 24
        if "Now process this input:" in user:
            payload = json.loads(user.split("Now process this input:\n", 1)[1])
            text = payload["input"]["message"]
            case = INTENT.get(text) if "Label every intent" in system else COMMIT.get(text)
            h = zlib.crc32(text.encode()) % 100
            if case is None:
                content = "{}"
            else:
                out = _oracle_intent(case) if "Label every intent" in system else _oracle_commit(case)
                if h < b.wrong_share * 100:
                    out = {"intents": ["general_chat"], "needs_clarification": False} if "intents" in out else {"items": []}
                content = json.dumps(out)
                if not native and h >= 100 - b.prompted_broken * 100:
                    content = "I would say this is mostly a general message."  # no JSON at all, whatever it is asked
            if b.thinks_without_switch and not no_think:
                message["reasoning_content"] = "Let me think about this carefully. " * 30
                tokens += 400
        else:
            temp = float(body.get("temperature") or 0)
            if (body.get("presence_penalty") or 0) >= b.loops_from_presence:
                content = "I understand how you feel. " * 14
                tokens += 90
            else:
                content = "That sounds like a lot. A small step today is enough."
                if temp > b.leaks_above_temp:
                    content += "<end_of_turn>"
        message["content"] = content
        return {"id": "x", "object": "chat.completion", "created": 0, "model": body.get("model"),
                "choices": [{"index": 0, "finish_reason": "stop", "message": message}],
                "usage": {"prompt_tokens": 100, "completion_tokens": tokens, "total_tokens": tokens + 100}}


@pytest.fixture()
def sim():
    made: list[SimText] = []

    def make(**kw) -> SimText:
        m = SimText(Behaviour(**kw))
        made.append(m)
        return m

    yield make
    for m in made:
        m.stop()


def _use(client, model: SimText, name: str) -> None:
    r = client.put("/api/v1/llm/config", json={"provider": "lmstudio", "base_url": model.base, "model": name})
    assert r.status_code == 200, r.text


def _tune(client) -> dict:
    r = client.post("/api/v1/llm/tune")
    assert r.status_code == 200, r.text
    deadline = time.time() + 180
    while time.time() < deadline:
        st = client.get("/api/v1/llm/tune").json()
        if st["state"] != "running":
            return st
        time.sleep(0.3)
    raise AssertionError("tuning did not finish")


# ---------------------------------------------------------------------------------------------- whole runs
def test_a_gemma_like_model_gets_prompted_output_and_its_own_sampling(api, sim):
    """Schema-enforced output is slow here, and the app's default presence penalty makes its replies degenerate."""
    model = sim(native_delay=0.4, loops_from_presence=1.0)
    with TestClient(api.app) as client:
        _use(client, model, "unsloth/gemma-3-4b-it")
        st = _tune(client)
        assert st["state"] == "done", st
        prof = st["profile"]
        assert prof["structured"] == "prompted"  # equally accurate and at least 1.3x faster
        assert prof["sampling"] == "gemma"  # the app's Qwen-style defaults made it repeat itself
        assert prof["no_think"] is False and prof["score"] == "11/11"
        assert any("app default sampling failed a plain-reply check: repeats itself" in n for n in prof["notes"])
        assert client.get("/api/v1/llm/config").json()["text_tuning"]["structured"] == "prompted"

        # the app now talks to it the measured way
        model.requests.clear()
        rt = registry.build_runtime(_stored(client))
        assert rt.text_profile["structured"] == "prompted"
        asyncio.run(_ask(rt, "Hey there!"))
        asyncio.run(_chat(rt))
        json_req, text_req = model.requests[0], model.requests[-1]
        assert json_req["native"] is False and json_req["temperature"] == 0.0
        assert (text_req["temperature"], text_req["top_k"], text_req["presence"], text_req["min_p"]) == (1.0, 64, 0.0, 0.0)
        assert text_req["max_tokens"] <= 1024


def test_a_thinking_qwen_like_model_keeps_native_output_and_gets_the_do_not_think_switch(api, sim):
    model = sim(prompted_broken=0.5, thinks_without_switch=True)
    with TestClient(api.app) as client:
        _use(client, model, "qwen3.5-4b")
        st = _tune(client)
        assert st["state"] == "done", st
        prof = st["profile"]
        assert prof["structured"] == "native"  # the prompt alone gets clean JSON only half of the time
        assert prof["no_think"] is True and any("do-not-think" in n for n in prof["notes"])
        assert prof["sampling"] == "qwen"
        model.requests.clear()
        asyncio.run(_ask(registry.build_runtime(_stored(client)), "Hey there!"))
        assert model.requests[0]["native"] is True and model.requests[0]["no_think"] is True


def test_a_model_with_nothing_to_fix_is_left_on_the_defaults(api, sim):
    model = sim()
    with TestClient(api.app) as client:
        _use(client, model, "mystery-model-7b")
        st = _tune(client)
        assert st["state"] == "done", st
        prof = st["profile"]
        assert prof["structured"] == "native" and prof["no_think"] is False and prof["sampling"] == "app default"
        assert st["done"] == st["total"]


def test_wrong_answers_are_reported_not_hidden(api, sim):
    model = sim(wrong_share=0.4)
    with TestClient(api.app) as client:
        _use(client, model, "weak-model")
        st = _tune(client)
        prof = st["profile"]
        assert prof["score"] != "11/11" and any("Still wrong on" in n for n in prof["notes"])


def test_adaptation_can_be_switched_off_and_the_measurement_forgotten(api, sim):
    model = sim(native_delay=0.4)
    with TestClient(api.app) as client:
        _use(client, model, "gemma-3-4b-it")
        assert _tune(client)["profile"]["structured"] == "prompted"
        client.put("/api/v1/llm/config", json={"adapt_text_to_model": False})
        assert registry.build_runtime(_stored(client)).text_profile is None
        cfg = client.get("/api/v1/llm/config").json()
        assert cfg["adapt_text_to_model"] is False and cfg["text_tuning"] is not None  # still shown, just not applied
        client.put("/api/v1/llm/config", json={"adapt_text_to_model": True})
        assert client.delete("/api/v1/llm/tune").json()["removed"] is True
        assert client.get("/api/v1/llm/config").json()["text_tuning"] is None


def test_hosted_models_are_not_tuned(api, vendor):
    with TestClient(api.app) as client:
        client.put("/api/v1/llm/config", json={"provider": "openai", "base_url": vendor.base, "api_key": "sk-test-1234567890", "model": "gpt-x"})
        r = client.post("/api/v1/llm/tune")
        assert r.status_code == 400 and "hosted" in r.json()["detail"]


def test_tuning_reports_an_unreachable_model_and_can_be_cancelled(api, sim):
    with TestClient(api.app) as client:
        client.put("/api/v1/llm/config", json={"provider": "lmstudio", "base_url": "http://127.0.0.1:9/v1", "model": "gone"})
        st = _tune(client)
        assert st["state"] == "error" and "Could not get an answer" in st["error"] and st["profile"] is None
        slow = sim(base_delay=0.5)
        _use(client, slow, "slow")
        assert client.post("/api/v1/llm/tune").status_code == 200
        time.sleep(0.7)
        client.post("/api/v1/llm/tune/cancel")
        deadline = time.time() + 30
        while time.time() < deadline and client.get("/api/v1/llm/tune").json()["state"] == "running":
            time.sleep(0.2)
        assert client.get("/api/v1/llm/tune").json()["state"] == "cancelled"


# ---------------------------------------------------------------------------------------------- helpers
def _stored(client) -> dict:
    from app.agent.providers import config_service
    from app.infrastructure import db as db_mod

    with db_mod.SessionLocal() as db:
        return config_service.load_stored(db)


async def _ask(rt, message: str) -> None:
    from app.agent.prompts.loader import load_prompt_artifact
    from app.agent.runtime.validator import get_output_schema

    art = load_prompt_artifact("intent_routing")
    p = PydanticAIProvider()
    p.runtime, p._profile = rt, rt.text_profile or {}
    p.base_url, p.api_key, p.model_name = rt.base_url, rt.api_key, rt.model
    await p.complete_json(capability="intent_routing", system_prompt=art.instructions, user_payload={"input": {"message": message}, "context": {}},
                          json_schema=get_output_schema("intent_routing"), demos=[])


async def _chat(rt) -> None:
    p = PydanticAIProvider()
    p.runtime, p._profile = rt, rt.text_profile or {}
    p.base_url, p.api_key, p.model_name = rt.base_url, rt.api_key, rt.model
    await p.complete_text(system_prompt="You are kind.", user_prompt="I had a rough day.")
