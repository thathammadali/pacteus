"""What the screen assistant has learned about one vision model.

Vision models differ in ways nobody should have to configure by hand: how they write a position (pixels, 0..1000, 0..1,
or pixels of their own internal picture), how big a screenshot they can still read, whether structured output slows them
down, and whether their own guess is accurate enough to click on. `tune.py` measures these on generated test screens and
stores the answer here, per vendor and model; the request path then simply reads it.

Everything in this module is pure (no network, no database) so it can be tested with plain numbers."""
from __future__ import annotations

import time
from statistics import median
from typing import Any

VERSION = 1
FORMATS = ("schema", "object", "none")
POINTING = ("direct", "verify", "zoom")  # cheapest first: 0, 1-2 and 2 extra looks per step
SIZES = (1280, 896, 640)  # longest side of the screenshot, largest first
COORD_TOLERANCE = 0.03  # a fitted scale this close to 1 or 1000 is read as "0..1" or "0..1000" (896 is not 1000: it is its own frame)
MAX_RESIDUAL = 0.10  # after fitting, the typical miss (fraction of the screen) above which positions are not trusted
SIZE_SLACK = 0.02  # a smaller picture may be this much less accurate (fraction of screen width) and still be preferred
POINTING_SLACK = 0.012  # a dearer pointing method has to beat a cheaper one by more than this to be chosen
FORMAT_SLOWDOWN = 1.4  # structured output is dropped when another mode is at least this many times faster


# ------------------------------------------------------------------------------------------------ storage
def key(provider: str, model: str) -> str:
    return f"{provider}|{model}"


def get(stored: dict[str, Any] | None, provider: str, model: str) -> dict[str, Any] | None:
    prof = ((stored or {}).get("screen_profiles") or {}).get(key(provider, model))
    return prof if isinstance(prof, dict) and prof.get("version") == VERSION else None


def put(stored: dict[str, Any], provider: str, model: str, prof: dict[str, Any]) -> None:
    stored.setdefault("screen_profiles", {})[key(provider, model)] = prof


def forget(stored: dict[str, Any], provider: str, model: str) -> bool:
    return bool((stored.get("screen_profiles") or {}).pop(key(provider, model), None))


def summary(prof: dict[str, Any] | None) -> dict[str, Any] | None:
    """The part of a profile the settings screen shows."""
    if not prof:
        return None
    coord = prof.get("coord") or {}
    return {
        "measured_at": prof.get("measured_at"),
        "format": prof.get("format"),
        "max_side": prof.get("max_side"),
        "coords": coord.get("mode") if coord.get("reliable", False) else "unreliable",
        "pointing": prof.get("pointing"),
        "step_s": prof.get("step_s"),
        "notes": list(prof.get("notes") or [])[:8],
    }


# ------------------------------------------------------------------------------------------------ coordinates
def fit_coords(samples: list[tuple[float, float, float, float]], sent_w: int, sent_h: int) -> dict[str, Any]:
    """How does this model write a position? `samples` are (model x, model y, true x, true y) with the true position as
    fractions of the picture. The model's number is `fraction * K`: K is 1 for 0..1, 1000 for 0..1000, the picture's own
    size for pixels, or the size of a fixed internal frame (a model that squeezes every picture to 896x896 answers in that).
    K is fitted per axis from the samples, then the best reading is chosen and checked against the same samples."""
    rx = [mx / fx for mx, _my, fx, _fy in samples if fx >= 0.12 and mx > 0]
    ry = [my / fy for _mx, my, _fx, fy in samples if fy >= 0.12 and my > 0]
    if len(rx) < 3 or len(ry) < 3 or sent_w <= 0 or sent_h <= 0:
        return {"mode": "unknown", "reliable": False, "residual": None}
    kx, ky = median(rx), median(ry)
    near = lambda k, target: abs(k / target - 1.0) <= COORD_TOLERANCE  # noqa: E731
    out: dict[str, Any] = {"kx": kx, "ky": ky}
    if near(kx, 1.0) and near(ky, 1.0):
        out.update(mode="unit", kx=1.0, ky=1.0)
    elif near(kx, 1000.0) and near(ky, 1000.0):
        out.update(mode="norm1000", kx=1000.0, ky=1000.0)
    else:
        sx, sy = kx / sent_w, ky / sent_h
        # similar scale on both axes: the model's picture is the one we sent, just resized (so it follows our size);
        # different scales: it uses a fixed frame of its own (so its extents stay as measured).
        out.update(mode="px", sx=sx, sy=sy, relative=abs(sx / sy - 1.0) <= 0.12)
        if out["relative"]:
            s = (sx + sy) / 2.0
            out.update(sx=s, sy=s)
    errs = []
    for mx, my, fx, fy in samples:
        px, py = _read(mx, my, out, sent_w, sent_h)
        errs.append(((px - fx) ** 2 + (py - fy) ** 2) ** 0.5)
    out["residual"] = round(median(errs), 4)
    out["reliable"] = out["residual"] <= MAX_RESIDUAL
    return out


def _extents(coord: dict[str, Any], sent_w: int, sent_h: int) -> tuple[float, float]:
    mode = coord.get("mode")
    if mode == "unit":
        return 1.0, 1.0
    if mode == "norm1000":
        return 1000.0, 1000.0
    if coord.get("relative"):
        return coord["sx"] * sent_w, coord["sy"] * sent_h
    return float(coord["kx"]), float(coord["ky"])


def _read(mx: float, my: float, coord: dict[str, Any], sent_w: int, sent_h: int) -> tuple[float, float]:
    kx, ky = _extents(coord, sent_w, sent_h)
    return mx / kx, my / ky


def to_fraction(x: Any, y: Any, coord: dict[str, Any] | None, sent_w: int, sent_h: int) -> tuple[float, float] | None:
    """The model's numbers -> fractions of the picture, using what was measured. None: not usable, use the old guesswork."""
    if not coord or not coord.get("reliable") or coord.get("mode") in (None, "unknown") or sent_w <= 0 or sent_h <= 0:
        return None
    try:
        fx, fy = _read(float(x), float(y), coord, sent_w, sent_h)
    except (TypeError, ValueError, KeyError, ZeroDivisionError):
        return None
    if not (-0.05 <= fx <= 1.05 and -0.05 <= fy <= 1.05):
        return None
    return min(max(fx, 0.0), 1.0), min(max(fy, 0.0), 1.0)


# ------------------------------------------------------------------------------------------------ choices
def choose_format(rows: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """rows: mode -> {"ok": bool, "ms": number}. -> (mode, why). Structured output is the most reliable, so it stays
    unless it is clearly slower than something that answers just as well (large vocabularies make grammars slow)."""
    good = {m: r for m, r in rows.items() if r.get("ok")}
    if not good:
        return "schema", "no mode produced a usable answer; keeping the default"
    fastest = min(good, key=lambda m: good[m]["ms"])
    for m in FORMATS:  # most reliable first
        if m in good and good[m]["ms"] <= good[fastest]["ms"] * FORMAT_SLOWDOWN:
            if m != "schema" and "schema" in rows and not rows["schema"].get("ok"):
                return m, "structured output was refused or unreadable"
            if m != "schema" and "schema" in good:
                return m, f"structured output took {good['schema']['ms'] / 1000:.1f}s against {good[m]['ms'] / 1000:.1f}s"
            return m, "fastest reliable mode"
    return fastest, "fastest mode"


def choose_size(rows: dict[int, dict[str, Any]]) -> tuple[int, str]:
    """rows: longest side -> {"n", "ok", "ms", "err"} (err: typical miss as a fraction of the screen width)."""
    if not rows:
        return SIZES[0], "no data"
    rate = lambda r: r["ok"] / max(r["n"], 1)  # noqa: E731  (the largest size is probed on more buttons than the others)
    best_ok = max(rate(r) for r in rows.values())
    usable = {s: r for s, r in rows.items() if rate(r) >= best_ok - 1e-9}
    best_err = min(r["err"] for r in usable.values())
    ok = {s: r for s, r in usable.items() if r["err"] <= best_err + SIZE_SLACK}
    size = min(ok, key=lambda s: (ok[s]["ms"], -s))
    top = max(rows)
    if size == top:
        return size, "smaller pictures were not read as well"
    return size, f"{size}px reads as well as {top}px and is {1 - rows[size]['ms'] / max(rows[top]['ms'], 1):.0%} faster"


def choose_pointing(stats: dict[str, dict[str, Any]]) -> tuple[str, str]:
    """stats: method -> {"hits", "n", "err"}; the cheapest method that is as good as the best one."""
    have = [m for m in POINTING if m in stats]
    if not have:
        return "verify", "no data"
    best_hits = max(stats[m]["hits"] for m in have)
    best_err = min(stats[m]["err"] for m in have)
    for m in have:
        if stats[m]["hits"] >= best_hits and stats[m]["err"] <= best_err + POINTING_SLACK:
            if m == "direct":
                return m, "the model's own position is accurate enough, so no extra looks are needed"
            return m, "its own position is off, so it is checked on a grid" + (" and a zoomed picture" if m == "zoom" else "")
    return have[-1], "most accurate method"


def clamp_tokens(observed_max: int) -> int:
    """Room for the answer with plenty to spare, but not enough for a model that rambles to run for a minute."""
    return int(min(1500, max(200, observed_max * 3 + 64)))


def new_profile(**fields: Any) -> dict[str, Any]:
    return {"version": VERSION, "measured_at": time.strftime("%Y-%m-%dT%H:%M:%S%z"), **fields}
