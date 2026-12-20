"""Tuning the screen assistant to a vision model: the measuring maths, and the whole run against simulated models.

A simulated model looks at the picture it is sent (it finds a button by its colour), then answers the way a real model of
a given kind would: in pixels, in 0..1000 or in a fixed internal frame, with a given amount of error, slow when asked for
structured output, and unable to read text that is too small. The tuning run has to discover that without being told."""
from __future__ import annotations

import asyncio
import base64
import io
import json
import random
import re
import socket
import threading
import time
from dataclasses import dataclass

import numpy as np
import pytest
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.testclient import TestClient
from test_llm_providers import api, vendor  # noqa: F401  (fixtures)

from app.screen import ground, profile, tune, vision

TARGET_COLOURS = {label: colour for label, colour, _c, _s in tune.TARGETS}


# ---------------------------------------------------------------------------------------------- the measuring maths
def _samples(k_x: float, k_y: float, noise: float = 0.0, seed: int = 1):
    rnd = random.Random(seed)
    pts = [(0.15, 0.23), (0.84, 0.30), (0.52, 0.56), (0.22, 0.84), (0.80, 0.87)]
    return [((fx + rnd.gauss(0, noise)) * k_x, (fy + rnd.gauss(0, noise)) * k_y, fx, fy) for fx, fy in pts]


def test_positions_in_zero_to_one_are_recognised():
    c = profile.fit_coords(_samples(1, 1, 0.005), 1280, 720)
    assert c["mode"] == "unit" and c["reliable"]
    assert profile.to_fraction(0.25, 0.5, c, 1280, 720) == (0.25, 0.5)


def test_positions_in_thousandths_are_recognised():
    c = profile.fit_coords(_samples(1000, 1000, 0.005), 1280, 720)
    assert c["mode"] == "norm1000" and c["reliable"]
    assert profile.to_fraction(500, 250, c, 1280, 720) == (0.5, 0.25)


def test_pixels_of_the_picture_follow_the_picture_size():
    c = profile.fit_coords(_samples(1280, 720, 0.005), 1280, 720)
    assert c["mode"] == "px" and c["relative"] and c["reliable"]
    assert profile.to_fraction(640, 360, c, 1280, 720) == pytest.approx((0.5, 0.5), abs=0.01)
    # the same model, sent a smaller picture: its numbers shrink with it
    assert profile.to_fraction(448, 252, c, 896, 504) == pytest.approx((0.5, 0.5), abs=0.01)


def test_a_model_that_squeezes_every_picture_into_a_fixed_frame_is_read_in_that_frame():
    c = profile.fit_coords(_samples(896, 896, 0.005), 1280, 720)
    assert c["mode"] == "px" and not c["relative"] and c["reliable"]
    assert profile.to_fraction(448, 448, c, 1280, 720) == pytest.approx((0.5, 0.5), abs=0.01)
    assert profile.to_fraction(448, 448, c, 896, 504) == pytest.approx((0.5, 0.5), abs=0.01)  # the frame does not follow the picture


def test_scattered_answers_are_not_trusted():
    rnd = random.Random(3)
    junk = [(rnd.random() * 1280, rnd.random() * 720, fx, fy) for _a, _b, fx, fy in _samples(1, 1)]
    c = profile.fit_coords(junk, 1280, 720)
    assert not c["reliable"]
    assert profile.to_fraction(100, 100, c, 1280, 720) is None  # the caller falls back to the old guesswork


def test_too_few_samples_mean_no_decision():
    assert not profile.fit_coords(_samples(1, 1)[:2], 1280, 720)["reliable"]


def test_structured_output_is_dropped_only_when_clearly_slower():
    assert profile.choose_format({"schema": {"ok": True, "ms": 5000}, "object": {"ok": True, "ms": 2000}, "none": {"ok": True, "ms": 1900}})[0] == "object"
    assert profile.choose_format({"schema": {"ok": True, "ms": 2300}, "object": {"ok": True, "ms": 2000}, "none": {"ok": True, "ms": 1900}})[0] == "schema"
    assert profile.choose_format({"schema": {"ok": False, "ms": 100}, "object": {"ok": True, "ms": 2000}, "none": {"ok": True, "ms": 1900}})[0] == "object"
    assert profile.choose_format({"schema": {"ok": False, "ms": 1}, "object": {"ok": False, "ms": 1}, "none": {"ok": False, "ms": 1}})[0] == "schema"


def test_the_smallest_picture_that_reads_as_well_wins():
    rows = {1280: {"n": 3, "ok": 3, "ms": 4000, "err": 0.010}, 896: {"n": 3, "ok": 3, "ms": 2500, "err": 0.020}, 640: {"n": 3, "ok": 1, "ms": 1500, "err": 0.5}}
    assert profile.choose_size(rows)[0] == 896
    rows[896]["err"] = 0.06  # noticeably worse: keep the big picture
    assert profile.choose_size(rows)[0] == 1280


def test_the_cheapest_pointing_method_that_is_as_good_as_the_best_wins():
    s = {"direct": {"hits": 3, "n": 3, "err": 0.01}, "verify": {"hits": 3, "n": 3, "err": 0.008}, "zoom": {"hits": 3, "n": 3, "err": 0.005}}
    assert profile.choose_pointing(s)[0] == "direct"
    s["direct"] = {"hits": 1, "n": 3, "err": 0.07}
    assert profile.choose_pointing(s)[0] == "verify"
    s["verify"] = {"hits": 2, "n": 3, "err": 0.03}
    assert profile.choose_pointing(s)[0] == "zoom"


def test_prepare_shrinks_but_never_enlarges():
    import PIL.Image as image

    def pic(w, h):
        buf = io.BytesIO(); image.new("RGB", (w, h), (10, 20, 30)).save(buf, "JPEG"); return base64.b64encode(buf.getvalue()).decode()

    b64, mime, w, h = vision.prepare(pic(1920, 1080), "image/jpeg", 896)
    assert (w, h) == (896, 504) and mime == "image/jpeg" and image.open(io.BytesIO(base64.b64decode(b64))).size == (896, 504)
    same = pic(800, 450)
    assert vision.prepare(same, "image/jpeg", 896) == (same, "image/jpeg", 800, 450)
    assert vision.prepare("not a picture", "image/jpeg", 896)[2:] == (0, 0)


# ---------------------------------------------------------------------------------------------- a simulated vision model
@dataclass
class Behaviour:
    convention: str = "px"  # unit | norm1000 | px | frame896 | random (positions carry no information)
    noise: float = 0.01  # spread of its own position, as a fraction of the picture it is shown
    schema_delay: float = 0.0  # extra seconds for structured output (grammar over a huge vocabulary)
    base_delay: float = 0.01
    per_mpx_delay: float = 0.0  # seconds per megapixel (models whose cost grows with the picture)
    min_legible: int = 0  # a button shorter than this many pixels in the picture it is shown cannot be found
    ramble_in_plain_mode: bool = False
    key: str | None = None


class SimModel:
    def __init__(self, behaviour: Behaviour) -> None:
        self.b = behaviour
        self.rnd = random.Random(11)
        self.requests: list[dict] = []
        app = FastAPI()

        @app.get("/v1/models")
        async def models():
            return {"data": [{"id": "sim-vl"}]}

        @app.post("/v1/chat/completions")
        async def chat(request: Request):
            body = await request.json()
            if self.b.key and request.headers.get("authorization") != f"Bearer {self.b.key}":
                return JSONResponse({"error": {"message": "bad key"}}, status_code=401)
            return await self.answer(body)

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
        import PIL.Image as image

        user = body["messages"][1]["content"]
        text = next(p["text"] for p in user if p["type"] == "text")
        data_url = next(p["image_url"]["url"] for p in user if p["type"] == "image_url")
        img = image.open(io.BytesIO(base64.b64decode(data_url.split(",", 1)[1]))).convert("RGB")
        fmt = (body.get("response_format") or {}).get("type", "none")
        self.requests.append({"format": fmt, "size": img.size, "max_tokens": body.get("max_tokens"), "system": body["messages"][0]["content"][:40]})
        b = self.b
        await asyncio.sleep(b.base_delay + b.per_mpx_delay * img.width * img.height / 1e6 + (b.schema_delay if fmt == "json_schema" else 0.0))
        system = body["messages"][0]["content"]
        m = re.search(r"find the (\w+) button", text) or re.search(r"Find: (\w+) button", text)
        label = m.group(1) if m else ""
        found = self._find(img, label) if label in TARGET_COLOURS else None
        W, H = img.size
        if "grid drawn over" in system:
            cell = None
            if found:
                cell = ground.cell_label(min(int(found[0] / W * ground.COLS), ground.COLS - 1), min(int(found[1] / H * ground.ROWS), ground.ROWS - 1))
            content = json.dumps({"cell": cell})
        elif "close-up picture" in system:
            if found:
                x = found[0] + self.rnd.gauss(0, b.noise * W)
                y = found[1] + self.rnd.gauss(0, b.noise * H)
                content = json.dumps({"x": round(x), "y": round(y)})
            else:
                content = json.dumps({"x": None, "y": None})
        elif found:
            fx = found[0] / W + self.rnd.gauss(0, b.noise)
            fy = found[1] / H + self.rnd.gauss(0, b.noise)
            if b.convention == "random":
                fx, fy = self.rnd.random(), self.rnd.random()
            kx, ky = {"unit": (1, 1), "norm1000": (1000, 1000), "px": (W, H), "frame896": (896, 896), "random": (1000, 1000)}[b.convention]
            x, y = fx * kx, fy * ky
            content = json.dumps({"action": "point", "element": None, "x": round(x, 3) if kx == 1 else round(x), "y": round(y, 3) if ky == 1 else round(y),
                                  "label": f"{label} button", "text": "", "key": "", "say": f"The {label} button is here."})
        else:
            content = json.dumps({"action": "done", "element": None, "x": None, "y": None, "label": "", "text": "", "key": "", "say": "I can't see that."})
        tokens = max(8, len(content) // 3)
        if b.ramble_in_plain_mode and fmt == "none":
            content += "\n\nI chose this spot because the button stands out. " * 12
            tokens += 220
        return {"id": "x", "object": "chat.completion", "created": 0, "model": body.get("model"),
                "choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": content}}],
                "usage": {"prompt_tokens": 100, "completion_tokens": tokens, "total_tokens": tokens + 100}}

    def _find(self, img, label: str) -> tuple[float, float] | None:
        """Where the button of this colour is in the picture shown (None when it is too small to read)."""
        px = np.asarray(img).astype(int)
        mask = (np.abs(px - np.array(TARGET_COLOURS[label])).max(axis=2) <= 30)
        ys, xs = np.nonzero(mask)
        if len(xs) < 20:
            return None
        if ys.max() - ys.min() + 1 < self.b.min_legible:
            return None
        return float(xs.mean()), float(ys.mean())


@pytest.fixture()
def sim():
    made: list[SimModel] = []

    def make(**kw) -> SimModel:
        m = SimModel(Behaviour(**kw))
        made.append(m)
        return m

    yield make
    for m in made:
        m.stop()


def _use(client, model: SimModel) -> None:
    r = client.put("/api/v1/llm/config", json={"provider": "lmstudio", "base_url": model.base, "model": "sim-vl"})
    assert r.status_code == 200, r.text
    client.put("/api/v1/screen/config", json={"control": "off", "refine_pointing": True})


def _tune(client) -> dict:
    assert client.post("/api/v1/screen/tune").status_code == 200
    deadline = time.time() + 120
    while time.time() < deadline:
        st = client.get("/api/v1/screen/tune").json()
        if st["state"] != "running":
            return st
        time.sleep(0.2)
    raise AssertionError("tuning did not finish")


def _step(client, label: str) -> dict:
    scene = tune.make_scene()
    img, mime, w, h = vision.prepare(scene.b64, "image/jpeg", 1280)
    r = client.post("/api/v1/screen/step", json={"goal": f"find the {label} button", "image_b64": img, "mime": mime, "width": w, "height": h})
    assert r.status_code == 200, r.text
    return r.json()


def _truth(label: str) -> tuple[float, float]:
    r = tune.make_scene().rects[label]
    return (r[0] + r[2]) / 2, (r[1] + r[3]) / 2


def _miss(out: dict, label: str) -> float:
    tx, ty = _truth(label)
    return (((out["x"] - tx) * 1920) ** 2 + ((out["y"] - ty) * 1080) ** 2) ** 0.5 / 1920


# ---------------------------------------------------------------------------------------------- whole runs
def test_a_slow_imprecise_model_is_discovered_and_then_handled_differently(api, sim):
    """Slow structured output, positions in a fixed 896 frame, noisy: the kind of model that needs hand-tuning."""
    model = sim(convention="frame896", noise=0.05, schema_delay=0.5, per_mpx_delay=0.05, min_legible=12)
    with TestClient(api.app) as client:
        _use(client, model)
        t0 = time.perf_counter()
        untuned = _step(client, "Share")
        untuned_s = time.perf_counter() - t0
        assert untuned["tuned"] is False

        st = _tune(client)
        assert st["state"] == "done", st
        prof = st["profile"]
        assert prof["format"] in ("object", "none")  # structured output cost half a second here
        assert prof["coords"] == "px" and prof["pointing"] in ("verify", "zoom")  # its own position is not good enough
        assert prof["max_side"] in (896, 1280)
        assert "Positions" in " ".join(st["lines"]) and st["done"] == st["total"]
        assert client.get("/api/v1/screen/config").json()["tuning"]["format"] == prof["format"]

        model.requests.clear()
        t0 = time.perf_counter()
        tuned = _step(client, "Share")
        tuned_s = time.perf_counter() - t0
        assert tuned["tuned"] is True
        first = model.requests[0]
        assert first["format"] != "json_schema"  # no longer asks for the slow mode
        assert first["max_tokens"] <= 400  # room for the answer, not for rambling (the default before a model is measured is 1500)
        assert _miss(tuned, "Share") < 0.03  # lands on the button (it is 210x64 px wide at 1920)
        assert tuned_s < untuned_s * 0.7  # and a step is clearly faster than with the defaults (which ask for the slow mode three times)

        # turning adaptation off goes back to the defaults
        client.put("/api/v1/screen/config", json={"adapt_to_model": False})
        assert _step(client, "Share")["tuned"] is False
        client.put("/api/v1/screen/config", json={"adapt_to_model": True})

        assert client.delete("/api/v1/screen/tune").json()["removed"] is True
        assert client.get("/api/v1/screen/config").json()["tuning"] is None


def test_a_precise_model_gets_no_extra_looks_and_a_smaller_picture(api, sim):
    model = sim(convention="px", noise=0.002, per_mpx_delay=0.25, min_legible=12)
    with TestClient(api.app) as client:
        _use(client, model)
        st = _tune(client)
        assert st["state"] == "done", st
        prof = st["profile"]
        assert prof["format"] == "schema"  # nothing was slow, so the most reliable mode stays
        assert prof["coords"] == "px" and prof["pointing"] == "direct"
        assert prof["max_side"] == 896  # 640px makes the small buttons unreadable (found by looking, not assumed), 896 is as good and faster
        model.requests.clear()
        out = _step(client, "Archive")
        assert [r["size"][0] for r in model.requests] == [896]  # one look, at the measured size, no grid or zoom checks
        assert out["check"] == "skipped" and out["image"] == "896x504" and _miss(out, "Archive") < 0.02


def test_a_model_whose_positions_mean_nothing_is_pointed_by_grid_and_zoom(api, sim):
    model = sim(convention="random", noise=0.004)
    with TestClient(api.app) as client:
        _use(client, model)
        st = _tune(client)
        assert st["state"] == "done", st
        assert st["profile"]["coords"] == "unreliable" and st["profile"]["pointing"] == "zoom"
        out = _step(client, "Refresh")
        assert out["check"] == "moved-zoomed" and _miss(out, "Refresh") < 0.02


def test_models_that_ramble_in_plain_mode_get_a_short_answer_limit(api, sim):
    model = sim(convention="norm1000", noise=0.005, schema_delay=0.6, ramble_in_plain_mode=True)
    with TestClient(api.app) as client:
        _use(client, model)
        st = _tune(client)
        assert st["state"] == "done", st
        prof = st["profile"]
        assert prof["coords"] == "norm1000"
        assert prof["format"] == "object"  # plain mode is fast but rambles, structured is slow: JSON mode is the middle road
        assert any("tokens" in n for n in prof["notes"])


def test_tuning_stops_with_a_clear_message_when_the_server_refuses(api, sim):
    model = sim(key="the-right-key")
    with TestClient(api.app) as client:
        client.put("/api/v1/llm/config", json={"provider": "lmstudio", "base_url": model.base, "model": "sim-vl", "api_key": "wrong"})
        st = _tune(client)
        assert st["state"] == "error" and st["error"] and st["profile"] is None


def test_tuning_can_be_cancelled(api, sim):
    model = sim(base_delay=0.4)
    with TestClient(api.app) as client:
        _use(client, model)
        assert client.post("/api/v1/screen/tune").status_code == 200
        time.sleep(0.5)
        client.post("/api/v1/screen/tune/cancel")
        deadline = time.time() + 30
        while time.time() < deadline and client.get("/api/v1/screen/tune").json()["state"] == "running":
            time.sleep(0.2)
        st = client.get("/api/v1/screen/tune").json()
        assert st["state"] == "cancelled" and st["profile"] is None


def test_the_test_screen_has_distinct_buttons_at_known_places():
    scene = tune.make_scene()
    assert set(scene.rects) == {t[0] for t in tune.TARGETS}
    for label, (x0, y0, x1, y1) in scene.rects.items():
        assert 0 < x0 < x1 < 1 and 0 < y0 < y1 < 1
    import PIL.Image as image

    img = image.open(io.BytesIO(base64.b64decode(scene.b64))).convert("RGB")
    assert img.size == (tune.SCENE_W, tune.SCENE_H)
    for label, (x0, y0, x1, y1) in scene.rects.items():  # the colour the simulated models look for really is where the rectangle says
        px = img.getpixel((round((x0 + 0.005) * img.width), round((y0 + y1) / 2 * img.height)))
        assert max(abs(a - b) for a, b in zip(px, TARGET_COLOURS[label])) < 40
