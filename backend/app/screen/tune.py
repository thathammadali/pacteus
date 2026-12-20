"""Tune the screen assistant to one vision model by measuring it.

Models differ in what they need and nobody should have to know that: the right picture size, whether structured output
slows them down, how they write a position, whether their own position is good enough to click on. This module draws a
test screen whose buttons are at known places, asks the model to find them under different settings, and stores which
settings worked best (see `profile.py`). The request path (`vision.py`, `routes/screen.py`) then adapts on its own.

About 20-30 looks in all; a few minutes on a local model. It runs in the background, one at a time, and can be cancelled."""
from __future__ import annotations

import asyncio
import base64
import io
import logging
import time
from dataclasses import dataclass, field
from statistics import median
from typing import Any

from app.agent.providers import config_service
from app.infrastructure import db as db_mod
from app.infrastructure.models import LLMConfig
from app.screen import assistant, ground, profile, vision
from app.screen.assistant import ScreenError

log = logging.getLogger("pacteus.screen")

SCENE_W, SCENE_H = 1920, 1080
DEADLINE_S = 20 * 60
EST_CALLS = 27

# label, fill colour, centre (fractions of the screen), size in pixels at 1920x1080. Big ones first, small "menu-like" ones last.
TARGETS: list[tuple[str, tuple[int, int, int], tuple[float, float], tuple[int, int]]] = [
    ("Export", (235, 125, 30), (0.15, 0.23), (260, 64)),
    ("Share", (25, 170, 160), (0.84, 0.30), (210, 64)),
    ("Archive", (150, 85, 225), (0.52, 0.56), (180, 50)),
    ("Refresh", (70, 180, 75), (0.22, 0.84), (124, 32)),
    ("Upload", (235, 70, 140), (0.80, 0.87), (112, 30)),
]
DISTRACTORS: list[tuple[str, tuple[float, float]]] = [
    ("Back", (0.32, 0.40)), ("Next", (0.70, 0.47)), ("Help", (0.40, 0.74)), ("Close", (0.62, 0.15)), ("Cancel", (0.08, 0.55)),
]
HARD = (2, 3, 4)  # the medium and small targets: where picture size and pointing methods make a difference
HIT_MARGIN = 0.004  # a point this close (fraction of width) to a button still counts as on it


# ------------------------------------------------------------------------------------------------ the test screen
@dataclass
class Scene:
    b64: str
    rects: dict[str, tuple[float, float, float, float]]  # label -> (x0, y0, x1, y1) as fractions
    colours: dict[str, tuple[int, int, int]]


def make_scene() -> Scene:
    import PIL.Image as image
    import PIL.ImageDraw as draw_mod
    import PIL.ImageFont as font_mod

    img = image.new("RGB", (SCENE_W, SCENE_H), (28, 31, 38))
    d = draw_mod.Draw(img)
    bar_font = ground._font(font_mod, 26)
    d.rectangle((0, 0, SCENE_W, 46), fill=(18, 20, 25))
    for i, word in enumerate(("Files", "Edit", "View", "Window", "Help")):
        d.text((24 + i * 120, 9), word, font=bar_font, fill=(190, 194, 205))
    d.rounded_rectangle((60, 90, SCENE_W - 60, SCENE_H - 50), radius=14, fill=(42, 46, 56))
    title_font = ground._font(font_mod, 34)
    d.text((100, 110), "Project overview", font=title_font, fill=(225, 228, 236))
    for row in range(14):  # grey bars that stand for lines of text
        y = 190 + row * 62
        d.rounded_rectangle((100 + (row % 3) * 40, y, 700 + ((row * 97) % 900), y + 14), radius=7, fill=(70, 76, 90))

    def button(label: str, colour: tuple[int, int, int], centre: tuple[float, float], size: tuple[int, int]) -> tuple[float, float, float, float]:
        cx, cy = centre[0] * SCENE_W, centre[1] * SCENE_H
        w, h = size
        box = (round(cx - w / 2), round(cy - h / 2), round(cx + w / 2), round(cy + h / 2))
        d.rounded_rectangle(box, radius=max(6, h // 4), fill=colour)
        f = ground._font(font_mod, max(14, round(h * 0.5)))
        tb = d.textbbox((0, 0), label, font=f)
        d.text((cx - (tb[2] - tb[0]) / 2 - tb[0], cy - (tb[3] - tb[1]) / 2 - tb[1]), label, font=f, fill=(255, 255, 255))
        return box[0] / SCENE_W, box[1] / SCENE_H, box[2] / SCENE_W, box[3] / SCENE_H

    for label, centre in DISTRACTORS:
        button(label, (96, 100, 112), centre, (150, 46))
    rects, colours = {}, {}
    for label, colour, centre, size in TARGETS:
        rects[label] = button(label, colour, centre, size)
        colours[label] = colour
    buf = io.BytesIO()
    img.save(buf, "JPEG", quality=88)
    return Scene(base64.b64encode(buf.getvalue()).decode(), rects, colours)


# ------------------------------------------------------------------------------------------------ one look
@dataclass
class Probe:
    label: str
    ok: bool = False
    ms: int = 0
    tokens: int = 0
    raw_xy: tuple[float, float] | None = None
    sent: tuple[int, int] = (0, 0)
    error: str = ""
    point: tuple[float, float] | None = None  # filled in once the coordinate scale is known
    err: float = 1.0
    hit: bool = False
    b64: str = ""
    mime: str = "image/jpeg"


class _Stop(Exception):
    pass


@dataclass
class Job:
    state: str = "idle"  # idle | running | done | error | cancelled
    phase: str = ""
    done: int = 0
    total: int = EST_CALLS
    lines: list[str] = field(default_factory=list)
    error: str = ""
    started: float = 0.0
    finished: float = 0.0
    cancel: bool = False
    task: asyncio.Task | None = None

    def tick(self, n: int = 1) -> None:
        self.done = min(self.done + n, max(self.total - 1, 0))

    def say(self, text: str) -> None:
        self.lines.append(text)


_job = Job()


def status() -> dict[str, Any]:
    j = _job
    end = j.finished or time.monotonic()
    return {
        "state": j.state, "phase": j.phase, "done": j.done, "total": j.total, "lines": list(j.lines), "error": j.error,
        "seconds": round(end - j.started, 1) if j.started else 0.0,
    }


def start() -> dict[str, Any]:
    if _job.state == "running":
        return status()
    _job.__init__()  # type: ignore[misc]
    _job.state, _job.started = "running", time.monotonic()
    _job.task = asyncio.get_running_loop().create_task(_run(_job))
    return status()


def cancel() -> dict[str, Any]:
    if _job.state == "running":
        _job.cancel = True
    return status()


async def wait_for_finish() -> None:  # used by tests
    task = _job.task
    if task is not None:
        await task


def _fits(p: Probe, coord: dict[str, Any] | None, rect: tuple[float, float, float, float]) -> None:
    """Fill in where the model pointed (as a fraction of the screen) and how far that is from the button."""
    p.point = None
    if p.raw_xy and p.sent[0]:
        p.point = profile.to_fraction(p.raw_xy[0], p.raw_xy[1], coord, p.sent[0], p.sent[1])
    if p.point is None:
        p.err, p.hit = 1.0, False
        return
    _score(p, rect)


def _score(p: Probe, rect: tuple[float, float, float, float]) -> None:
    assert p.point is not None
    cx, cy = (rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2
    p.err = (((p.point[0] - cx) * SCENE_W) ** 2 + ((p.point[1] - cy) * SCENE_H) ** 2) ** 0.5 / SCENE_W
    m = HIT_MARGIN
    p.hit = rect[0] - m <= p.point[0] <= rect[2] + m and rect[1] - m * SCENE_W / SCENE_H <= p.point[1] <= rect[3] + m * SCENE_W / SCENE_H


async def _look(job: Job, stored: dict[str, Any], scene: Scene, label: str, size: int, force: str | None = None) -> Probe:
    if job.cancel:
        raise _Stop("cancelled")
    if time.monotonic() - job.started > DEADLINE_S:
        raise _Stop("This model is too slow to measure here (over 20 minutes). A smaller or faster vision model may suit the screen assistant better.")
    b64, mime, w, h = vision.prepare(scene.b64, "image/jpeg", size)
    p = Probe(label=label, sent=(w, h), b64=b64, mime=mime)
    goal = f"find the {label} button"
    text = assistant.build_user_text(goal=goal, mode="show", width=w, height=h, elements=[], history=[], app="Pacteus", window="Tuning screen", step=0, max_steps=10)
    t0 = time.perf_counter()
    try:
        raw, data, _v, _used, ms = await vision._chat(stored, system=assistant.SYSTEM_PROMPT, user_text=text, image_b64=b64, mime=mime, force=force)
    except ScreenError as exc:
        p.error, p.ms = str(exc), round((time.perf_counter() - t0) * 1000)
        job.tick()
        return p
    p.ms = ms
    p.tokens = int(((data.get("usage") or {}).get("completion_tokens")) or max(1, len(raw) // 4))
    parsed = assistant.coerce_reply(raw) or {}
    try:
        p.raw_xy = (float(parsed["x"]), float(parsed["y"]))
    except (KeyError, TypeError, ValueError):
        p.raw_xy = None
    p.ok = p.raw_xy is not None and str(parsed.get("action") or "") in assistant.TARGETED
    job.tick()
    return p


# ------------------------------------------------------------------------------------------------ the measurement
async def _measure(job: Job, stored: dict[str, Any], v: dict[str, Any]) -> dict[str, Any]:
    scene = make_scene()
    labels = [t[0] for t in TARGETS]
    rect = scene.rects
    notes: list[str] = []
    top = profile.SIZES[0]

    job.phase = "Waking the model up"
    warm = await _look(job, stored, scene, labels[0], top)
    if warm.error:
        raise ScreenError(warm.error)  # a key problem, an unreachable server or a model that cannot take images: nothing to measure
    job.say(f"Model answered in {warm.ms / 1000:.1f}s (the first look includes loading it).")

    # 1. does structured output slow it down? Plain mode first so the model's input cache can only help the default.
    job.phase = "Comparing output modes"
    rows: dict[str, dict[str, Any]] = {}
    for mode in reversed(profile.FORMATS):
        p = await _look(job, stored, scene, labels[0], top, force=mode)
        rows[mode] = {"ok": p.ok, "ms": max(p.ms, 1), "tokens": p.tokens}
    fmt, why = profile.choose_format(rows)
    shown = ", ".join(f"{m} {rows[m]['ms'] / 1000:.1f}s" + ("" if rows[m]["ok"] else " (unusable)") for m in profile.FORMATS)
    job.say(f"Output mode: {fmt}. {why[0].upper()}{why[1:]}. ({shown})")
    if fmt != "schema":
        notes.append(f"Structured output is off for this model ({why}).")
    token = vision._PROFILE_OVERRIDE.set({"format": fmt})  # later looks use what was just chosen, not an old profile

    try:
        # 2. picture size, and how the model writes positions
        job.phase = "Testing picture sizes"
        probes: dict[tuple[int, str], Probe] = {}
        coord: dict[str, Any] | None = None
        rows_size: dict[int, dict[str, Any]] = {}
        for size in profile.SIZES:
            which = list(range(len(labels))) if size == top else list(HARD)
            ps = [await _look(job, stored, scene, labels[i], size, force=None) for i in which]
            for p in ps:
                probes[(size, p.label)] = p
            if size == top:
                samples = []
                for p in ps:
                    r = rect[p.label]
                    if p.ok and p.raw_xy:
                        samples.append((p.raw_xy[0], p.raw_xy[1], (r[0] + r[2]) / 2, (r[1] + r[3]) / 2))
                coord = profile.fit_coords(samples, ps[0].sent[0], ps[0].sent[1])
                where = {"unit": "0 to 1", "norm1000": "0 to 1000", "px": "pixels of the picture it is given" if coord.get("relative") else "a fixed internal frame"}.get(coord["mode"], "no clear scale")
                job.say(f"Positions: it answers in {where}" + (f" (typical miss {coord['residual']:.0%} of the screen)." if coord.get("residual") is not None else "."))
                if not coord.get("reliable"):
                    notes.append("Its positions are not trustworthy, so every position is checked on a grid and a zoomed picture.")
            for p in ps:
                _fits(p, coord, rect[p.label])
            good = [p for p in ps if p.ok]
            rows_size[size] = {
                "n": len(ps), "ok": len(good), "ms": median([p.ms for p in ps]) if ps else 0,
                "err": median([p.err for p in good]) if good else 1.0,
            }
            if not good:
                break  # smaller pictures will not be read any better
        size, why_size = profile.choose_size(rows_size)
        job.say("Picture size: " + ", ".join(f"{s}px {r['ms'] / 1000:.1f}s" + (f" ({r['ok']}/{r['n']} read)" if r["ok"] < r["n"] else "") for s, r in rows_size.items())
                + f". Using {size}px: {why_size}.")
        if size != top:
            notes.append(f"Screenshots are shrunk to {size}px before they are sent ({why_size}).")

        # 3. is the model's own position good enough, or does a grid + zoom help?
        job.phase = "Checking how precisely it points"
        chosen = [probes[(size, labels[i])] for i in HARD if (size, labels[i]) in probes]
        for p in chosen:
            _fits(p, coord, rect[p.label])
        direct = {"hits": sum(p.hit for p in chosen), "n": len(chosen), "err": median([p.err for p in chosen]) if chosen else 1.0}
        stats: dict[str, dict[str, Any]] = {"direct": direct}
        extra_ms: list[float] = []
        clear = direct["n"] > 0 and direct["hits"] == direct["n"] and direct["err"] <= 0.015
        if clear:
            job.say(f"Pointing: its own positions hit {direct['hits']} of {direct['n']} buttons, so no extra checking is needed.")
        else:
            for method in ("verify", "zoom"):
                hits, errs = 0, []
                for p in chosen:
                    if job.cancel:
                        raise _Stop("cancelled")
                    r = rect[p.label]
                    t0 = time.perf_counter()
                    start_pt = p.point or (0.5, 0.5)
                    (fx, fy), _note = await ground.refine(
                        stored, image_b64=p.b64, target=f"{p.label} button", goal=f"find the {p.label} button", point=start_pt, strategy=method,
                    )
                    extra_ms.append((time.perf_counter() - t0) * 1000)
                    job.tick(2 if method == "zoom" else 1)
                    q = Probe(label=p.label, point=(fx, fy), sent=p.sent)
                    _score(q, r)
                    hits += q.hit
                    errs.append(q.err)
                stats[method] = {"hits": hits, "n": len(chosen), "err": median(errs) if errs else 1.0}
            method_name, why_point = profile.choose_pointing(stats)
            job.say("Pointing: " + ", ".join(f"{m} {s['hits']}/{s['n']} on target (miss {s['err']:.1%})" for m, s in stats.items()) + f". Using {method_name}: {why_point}.")
        pointing = "direct" if clear else profile.choose_pointing(stats)[0]
        if pointing != "direct":
            notes.append(f"Positions are double-checked ({pointing}).")
    finally:
        vision._PROFILE_OVERRIDE.reset(token)

    ok_steps = [p for (s, _l), p in probes.items() if s == size and p.ok]
    tokens = [p.tokens for p in ok_steps] or [p.tokens for p in probes.values()]
    max_tokens = profile.clamp_tokens(max(tokens) if tokens else 100)
    step_ms = median([p.ms for p in ok_steps]) if ok_steps else rows_size[size]["ms"]
    extra = median(extra_ms) if (extra_ms and pointing != "direct") else 0
    notes.append(f"Answers are about {max(tokens) if tokens else '?'} tokens long; the limit is {max_tokens} so a rambling reply cannot run for a minute.")
    job.say(f"A step should take about {(step_ms + extra) / 1000:.1f}s.")
    return profile.new_profile(
        format=fmt, max_side=size, coord=coord, pointing=pointing, max_tokens=max_tokens,
        step_s=round((step_ms + extra) / 1000, 1), notes=notes, evidence={"formats": rows, "sizes": {str(k): v for k, v in rows_size.items()}, "pointing": stats},
    )


async def _run(job: Job) -> None:
    try:
        with db_mod.SessionLocal() as db:
            stored = config_service.load_stored(db)
        v = assistant.resolve_vision(stored)
        job.say(f"Tuning for {v['model']} ({v['provider_label']}).")
        vision._PROFILE_OVERRIDE.set({})  # nothing measured is applied while measuring
        prof = await _measure(job, stored, v)
        job.phase = "Saving"
        with db_mod.SessionLocal() as db:
            fresh = config_service.load_stored(db)
            profile.put(fresh, v["provider"], v["model"], prof)
            row = db.get(LLMConfig, "default")
            if row is None:
                row = LLMConfig(id="default", config={})
                db.add(row)
            row.config = fresh
            db.commit()
        job.done, job.state, job.phase = job.total, "done", "Done"
    except _Stop as exc:
        if str(exc) == "cancelled":
            job.state, job.phase = "cancelled", "Cancelled"
        else:
            job.state, job.error, job.phase = "error", str(exc), "Stopped"
    except ScreenError as exc:
        job.state, job.error, job.phase = "error", str(exc), "Stopped"
    except Exception:  # pragma: no cover - the job must end in a readable state
        log.exception("screen tuning failed")
        job.state, job.error, job.phase = "error", "Tuning failed unexpectedly; see the server log.", "Stopped"
    finally:
        job.finished = time.monotonic()
