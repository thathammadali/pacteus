"""Double-check where the vision model says a thing is.

Small vision models read a screenshot well but are poor at *exact* pixel positions: they say "top right" correctly and then
give coordinates that land on the wrong picture. Choosing among labelled cells is something they do well, so a guessed
position is checked in two cheap steps:

1. The screenshot is drawn over with a labelled grid (A1, B1 … F4) and the model names the cell that holds the target.
2. If its first guess lies in (or right next to) that cell, the guess is kept: it is more precise than a cell. Otherwise
   the cell is cut out with some margin, enlarged, and the model points inside that small picture, which keeps its error
   to a fraction of a cell. If even that fails, the middle of the cell is used.

Any failure (no Pillow, an unreadable image, a timeout) leaves the first guess untouched: this can only improve a position.
Nothing is stored, except a debug picture when PACTEUS_SCREEN_DEBUG is set."""
from __future__ import annotations

import base64
import io
import json
import logging
import os
import re
from pathlib import Path
from typing import Any

from app.screen import assistant, vision

log = logging.getLogger("pacteus.screen")

COLS, ROWS = 6, 4
MIN_CROP_WIDTH = 900  # enlarge small crops: more pixels per thing makes a small model's guess better
CELL_SLACK = 0.30  # a first guess this far outside the chosen cell (in cells) still counts as agreeing
CROP_MARGIN = 0.5  # the zoomed crop reaches this far beyond the cell (in cells) on every side

_GRID_SYSTEM = (
    "You are given a screenshot with a grid drawn over it. Each cell has a label such as B3 (column letter, row number) "
    "in its top-left corner. Name the cell that contains the CENTRE of the thing you are asked to find. "
    'Reply with ONLY this JSON: {"cell": "B3"}. If the thing is not visible, reply {"cell": null}.'
)
_SPOT_SYSTEM = (
    "You are given a close-up picture and the name of something to find in it. Reply with ONLY this JSON: "
    '{"x": <number>, "y": <number>} where x counts pixels from the left edge and y from the top edge of THIS picture, at the '
    'centre of the thing. If it is not in the picture, reply {"x": null, "y": null}.'
)


# ------------------------------------------------------------------------------------------------ geometry
def cell_label(col: int, row: int) -> str:
    return f"{chr(ord('A') + col)}{row + 1}"


def parse_cell(text: str, cols: int = COLS, rows: int = ROWS) -> tuple[int, int] | None:
    """'B3', '{"cell": "b3"}', 'Cell B-3' -> (col, row) zero-based; None for null, nonsense or a cell outside the grid."""
    t = text or ""
    try:
        data = json.loads(t.strip())
        if isinstance(data, dict):
            t = str(data.get("cell") or "")
    except ValueError:
        pass
    m = re.search(r"\b([A-Za-z])\s*[-_ ]?\s*(\d{1,2})\b", t)
    if not m:
        return None
    col, row = ord(m.group(1).upper()) - ord("A"), int(m.group(2)) - 1
    return (col, row) if 0 <= col < cols and 0 <= row < rows else None


def cell_rect(col: int, row: int, cols: int = COLS, rows: int = ROWS) -> tuple[float, float, float, float]:
    """Fractions of the screenshot: (left, top, right, bottom)."""
    return col / cols, row / rows, (col + 1) / cols, (row + 1) / rows


def agrees(point: tuple[float, float], rect: tuple[float, float, float, float], slack: float = CELL_SLACK) -> bool:
    x0, y0, x1, y1 = rect
    sx, sy = (x1 - x0) * slack, (y1 - y0) * slack
    return x0 - sx <= point[0] <= x1 + sx and y0 - sy <= point[1] <= y1 + sy


def crop_box(rect: tuple[float, float, float, float], margin: float = CROP_MARGIN) -> tuple[float, float, float, float]:
    x0, y0, x1, y1 = rect
    mx, my = (x1 - x0) * margin, (y1 - y0) * margin
    return max(0.0, x0 - mx), max(0.0, y0 - my), min(1.0, x1 + mx), min(1.0, y1 + my)


# ------------------------------------------------------------------------------------------------ pictures
def _pil():
    try:
        import PIL.Image as image
        import PIL.ImageDraw as draw
        import PIL.ImageFont as font
    except Exception:  # pragma: no cover - Pillow ships with fastembed
        return None
    return image, draw, font


def _font(font_mod, size: int):
    for name in ("DejaVuSans-Bold.ttf", "DejaVuSans.ttf", "Arial.ttf"):
        try:
            return font_mod.truetype(name, size)
        except Exception:
            continue
    try:
        return font_mod.load_default(size)
    except Exception:
        return font_mod.load_default()


def _jpeg(img, quality: int = 82) -> str:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=quality)
    return base64.b64encode(buf.getvalue()).decode()


def grid_picture(img, cols: int = COLS, rows: int = ROWS) -> str:
    """The screenshot with thin grid lines and a clear label in every cell's corner (base64 JPEG)."""
    _, draw_mod, font_mod = _pil()
    out = img.convert("RGB").copy()
    w, h = out.size
    d = draw_mod.Draw(out, "RGBA")
    size = max(16, round(min(w, h) / 22))
    font = _font(font_mod, size)
    for c in range(1, cols):
        d.line([(round(c * w / cols), 0), (round(c * w / cols), h)], fill=(255, 40, 40, 200), width=2)
    for r in range(1, rows):
        d.line([(0, round(r * h / rows)), (w, round(r * h / rows))], fill=(255, 40, 40, 200), width=2)
    for c in range(cols):
        for r in range(rows):
            label = cell_label(c, r)
            x, y = round(c * w / cols) + 4, round(r * h / rows) + 4
            box = d.textbbox((x, y), label, font=font)
            d.rectangle((box[0] - 4, box[1] - 2, box[2] + 4, box[3] + 3), fill=(200, 0, 0, 235))
            d.text((x, y), label, font=font, fill=(255, 255, 255, 255))
    return _jpeg(out)


def zoom_picture(img, box: tuple[float, float, float, float]) -> tuple[str, int, int]:
    """The part of the screenshot inside `box`, enlarged if small. -> (base64 JPEG, width, height of that picture)."""
    image, _, _ = _pil()
    w, h = img.size
    crop = img.convert("RGB").crop((round(box[0] * w), round(box[1] * h), max(round(box[2] * w), round(box[0] * w) + 2), max(round(box[3] * h), round(box[1] * h) + 2)))
    if crop.width < MIN_CROP_WIDTH:
        k = MIN_CROP_WIDTH / crop.width
        crop = crop.resize((MIN_CROP_WIDTH, max(1, round(crop.height * k))), image.LANCZOS)
    return _jpeg(crop), crop.width, crop.height


# ------------------------------------------------------------------------------------------------ the check
async def refine(
    stored: dict[str, Any], *, image_b64: str, target: str, goal: str, point: tuple[float, float], strategy: str = "verify",
) -> tuple[tuple[float, float], str]:
    """-> ((x, y) as fractions, what happened: kept | moved-to-cell | moved-zoomed | skipped). Never raises.
    strategy "verify": keep the model's own position when it agrees with the grid cell it names (one extra look).
    strategy "zoom": always cut the named cell out and ask again, for models whose own positions are poor (two extra looks)."""
    modules = _pil()
    if modules is None:
        return point, "skipped"
    image, _, _ = modules
    try:
        img = image.open(io.BytesIO(base64.b64decode(image_b64)))
        img.load()
    except Exception:
        return point, "skipped"  # not a picture we can read (nothing to check against)
    what = " ".join((target or "").split())[:80] or " ".join((goal or "").split())[:120]
    try:
        grid = grid_picture(img)
        said = await vision.ask_short(
            stored, system=_GRID_SYSTEM, kind="cell", image_b64=grid, mime="image/jpeg",
            user_text=f"Find: {what}\n(The user's request: {goal.strip()[:200]})\nWhich cell contains the centre of it?",
        )
        cell = parse_cell(said)
        if cell is None:
            return point, "kept"
        rect = cell_rect(*cell)
        if strategy != "zoom" and agrees(point, rect):
            return point, "kept"
        centre = ((rect[0] + rect[2]) / 2, (rect[1] + rect[3]) / 2)
        box = crop_box(rect)
        zoom, zw, zh = zoom_picture(img, box)
        said2 = await vision.ask_short(
            stored, system=_SPOT_SYSTEM, kind="spot", image_b64=zoom, mime="image/jpeg",
            user_text=f"Find: {what}\nThis picture is {zw}x{zh} pixels. Where is the centre of it?",
        )
        parsed = assistant.coerce_reply(said2) or {}
        pt = assistant.normalize_point(parsed.get("x"), parsed.get("y"), zw, zh)
        if pt is None:
            return centre, "moved-to-cell"
        x = box[0] + pt[0] * (box[2] - box[0])
        y = box[1] + pt[1] * (box[3] - box[1])
        # a zoomed answer that falls outside the chosen cell's neighbourhood is no better than the cell itself
        return ((x, y), "moved-zoomed") if agrees((x, y), rect, 0.6) else (centre, "moved-to-cell")
    except assistant.ScreenError as exc:
        log.info("screen pointing check skipped: %s", exc)
        return point, "skipped"
    except Exception:  # pragma: no cover - the check must never break a step
        log.exception("screen pointing check failed")
        return point, "skipped"


def save_debug(image_b64: str, first: tuple[float, float], final: tuple[float, float], note: str) -> None:
    """Only when PACTEUS_SCREEN_DEBUG is set: the last screenshot with the first guess (red) and the final spot (green)."""
    if not os.environ.get("PACTEUS_SCREEN_DEBUG"):
        return
    try:
        modules = _pil()
        if modules is None:
            return
        image, draw_mod, _ = modules
        img = image.open(io.BytesIO(base64.b64decode(image_b64))).convert("RGB")
        d = draw_mod.Draw(img)
        w, h = img.size
        for (fx, fy), colour in ((first, (255, 40, 40)), (final, (40, 220, 80))):
            x, y = fx * w, fy * h
            d.ellipse((x - 18, y - 18, x + 18, y + 18), outline=colour, width=4)
            d.line((x - 26, y, x + 26, y), fill=colour, width=2)
            d.line((x, y - 26, x, y + 26), fill=colour, width=2)
        folder = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache") / "pacteus" / "screen-debug"
        folder.mkdir(parents=True, exist_ok=True)
        img.save(folder / "last-step.jpg", "JPEG", quality=85)
        (folder / "last-step.txt").write_text(f"first guess (red)={first}\nfinal (green)={final}\n{note}\nsize={w}x{h}\n")
    except Exception:  # pragma: no cover
        pass
