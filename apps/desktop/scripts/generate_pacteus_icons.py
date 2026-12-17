#!/usr/bin/env python3
"""Render crisp Pacteus mascot app icons and state-driven tray sprites using Cairo + Pillow."""
from __future__ import annotations

import math
from pathlib import Path
import cairo
from PIL import Image

ROOT = Path(__file__).resolve().parents[3]
TAURI_ICONS = ROOT / "apps" / "desktop" / "src-tauri" / "icons"
TRAY_DIR = TAURI_ICONS / "tray"
WEB_ICON = ROOT / "apps" / "web" / "src" / "app" / "icon.png"


def hex_rgb(value: str) -> tuple[float, float, float]:
    h = value.lstrip("#")
    return tuple(int(h[i : i + 2], 16) / 255.0 for i in (0, 2, 4))


def rounded_rect(ctx: cairo.Context, x: float, y: float, w: float, h: float, r: float) -> None:
    r = min(r, w / 2.0, h / 2.0)
    ctx.new_sub_path()
    ctx.arc(x + w - r, y + r, r, -math.pi / 2, 0)
    ctx.arc(x + w - r, y + h - r, r, 0, math.pi / 2)
    ctx.arc(x + r, y + h - r, r, math.pi / 2, math.pi)
    ctx.arc(x + r, y + r, r, math.pi, 3 * math.pi / 2)
    ctx.close_path()


def draw_pacteus_face(
    ctx: cairo.Context,
    size: int,
    *,
    accent: str = "#6ee7b7",
    shell: str = "#24343a",
    glow: str = "#34d399",
    eyes: str = "normal",
    mouth: str = "smile",
    brows: str = "gentle",
    squircle_bg: bool = False,
    antenna_pulse: float = 1.0,
    look_dx: float = 0.0,
    aura_alpha: float = 0.42,
    badge: str | None = None,
) -> None:
    s = size / 80.0
    ctx.save()
    ctx.scale(s, s)

    if squircle_bg:
        # Rounded dark obsidian tile matching modern Linux/macOS/Windows app icons
        rounded_rect(ctx, 3.0, 3.0, 74.0, 74.0, 17.5)
        bg_grad = cairo.LinearGradient(8, 6, 72, 74)
        bg_grad.add_color_stop_rgb(0.0, *hex_rgb("#1c222b"))
        bg_grad.add_color_stop_rgb(1.0, *hex_rgb("#101318"))
        ctx.set_source(bg_grad)
        ctx.fill_preserve()
        ctx.set_source_rgba(1.0, 1.0, 1.0, 0.09)
        ctx.set_line_width(1.4)
        ctx.stroke()
        # Slightly smaller mascot centered nicely inside squircle
        ctx.translate(40.0, 41.0)
        ctx.scale(0.84, 0.84)
        ctx.translate(-40.0, -40.0)
    else:
        # Bold high-contrast proportions for small 22–24px top-bar tray icons
        ctx.translate(40.0, 40.5)
        ctx.scale(1.06, 1.06)
        ctx.translate(-40.0, -40.0)

    gr, gg, gb = hex_rgb(glow)
    sr, sg, sb = hex_rgb(shell)
    ar, ag, ab = hex_rgb(accent)

    # Radial aura behind head
    aura = cairo.RadialGradient(40.0, 40.0, 4.0, 40.0, 40.0, 38.0)
    aura.add_color_stop_rgba(0.0, gr, gg, gb, aura_alpha)
    aura.add_color_stop_rgba(1.0, gr, gg, gb, 0.0)
    ctx.set_source(aura)
    ctx.arc(40.0, 40.0, 38.0, 0, 2 * math.pi)
    ctx.fill()

    # Antenna stalk & glowing bulb
    ctx.set_source_rgb(ar, ag, ab)
    ctx.set_line_width(2.9 if not squircle_bg else 2.6)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    ctx.move_to(40.0, 7.5)
    ctx.line_to(40.0, 15.5)
    ctx.stroke()

    bulb_r = 3.6 + 1.1 * (antenna_pulse - 1.0)
    if antenna_pulse > 1.02:
        ctx.set_source_rgba(ar, ag, ab, 0.35)
        ctx.arc(40.0, 6.2, bulb_r + 2.3, 0, 2 * math.pi)
        ctx.fill()
    ctx.set_source_rgb(ar, ag, ab)
    ctx.arc(40.0, 6.2, bulb_r, 0, 2 * math.pi)
    ctx.fill()

    # Side ear pods
    ctx.set_source_rgba(ar, ag, ab, 0.82)
    rounded_rect(ctx, 7.2, 30.5, 6.4, 17.5, 3.2)
    ctx.fill()
    rounded_rect(ctx, 66.4, 30.5, 6.4, 17.5, 3.2)
    ctx.fill()

    # Outer robot head shell
    rounded_rect(ctx, 13.0, 14.5, 54.0, 52.0, 19.5)
    ctx.set_source_rgb(sr, sg, sb)
    ctx.fill_preserve()
    ctx.set_source_rgba(ar, ag, ab, 0.78 if not squircle_bg else 0.72)
    ctx.set_line_width(2.4 if not squircle_bg else 2.1)
    ctx.stroke()

    # Inner dark visor
    rounded_rect(ctx, 19.0, 20.5, 42.0, 36.0, 13.5)
    ctx.set_source_rgb(*hex_rgb("#111318"))
    ctx.fill()

    # Brows
    ctx.set_source_rgb(ar, ag, ab)
    ctx.set_line_width(2.4)
    ctx.set_line_cap(cairo.LINE_CAP_ROUND)
    if brows == "sleep":
        ctx.move_to(22, 25); ctx.curve_to(25, 26.2, 29, 26.2, 32, 25); ctx.stroke()
        ctx.move_to(48, 25); ctx.curve_to(51, 26.2, 55, 26.2, 58, 25); ctx.stroke()
    elif brows == "angry":
        ctx.move_to(21, 20); ctx.line_to(33, 25.5); ctx.stroke()
        ctx.move_to(47, 25.5); ctx.line_to(59, 20); ctx.stroke()
    elif brows == "concerned":
        ctx.move_to(22, 24.5); ctx.line_to(32, 20.5); ctx.stroke()
        ctx.move_to(48, 20.5); ctx.line_to(58, 24.5); ctx.stroke()
    elif brows == "think":
        ctx.move_to(22, 21.5); ctx.curve_to(26, 18.0, 29, 18.0, 32, 21.5); ctx.stroke()
        ctx.move_to(48, 23.0); ctx.curve_to(52, 22.0, 55, 21.5, 58, 21.0); ctx.stroke()
    elif brows == "focused":
        ctx.move_to(22, 22.0); ctx.line_to(32, 23.2); ctx.stroke()
        ctx.move_to(48, 23.2); ctx.line_to(58, 22.0); ctx.stroke()
    else:
        ctx.move_to(22, 22.5); ctx.curve_to(26, 19.8, 29, 19.8, 32, 22.5); ctx.stroke()
        ctx.move_to(48, 22.5); ctx.curve_to(51, 19.8, 54, 19.8, 58, 22.5); ctx.stroke()

    # Eyes
    ctx.set_source_rgb(ar, ag, ab)
    if eyes == "closed":
        ctx.set_line_width(2.6)
        ctx.move_to(25, 34.5); ctx.curve_to(28, 37.5, 31, 37.5, 33, 34.5); ctx.stroke()
        ctx.move_to(47, 34.5); ctx.curve_to(50, 37.5, 53, 37.5, 55, 34.5); ctx.stroke()
    elif eyes == "happy":
        ctx.set_line_width(2.8)
        ctx.move_to(24.5, 35.5); ctx.curve_to(27.5, 29.0, 30.5, 29.0, 33.5, 35.5); ctx.stroke()
        ctx.move_to(46.5, 35.5); ctx.curve_to(49.5, 29.0, 52.5, 29.0, 55.5, 35.5); ctx.stroke()
    elif eyes == "half":
        for cx in (29.0, 51.0):
            ctx.save()
            ctx.translate(cx, 34.2)
            ctx.scale(4.4, 2.5)
            ctx.arc(0, 0, 1.0, 0, 2 * math.pi)
            ctx.fill()
            ctx.restore()
    else:
        er = 4.9 if eyes == "wide" else 4.35
        for cx in (29.0, 51.0):
            ctx.set_source_rgb(ar, ag, ab)
            ctx.arc(cx + look_dx, 34.0, er, 0, 2 * math.pi)
            ctx.fill()
            ctx.set_source_rgba(1.0, 1.0, 1.0, 0.92)
            ctx.arc(cx + look_dx + 1.3, 32.5, 1.45, 0, 2 * math.pi)
            ctx.fill()

    # Mouth
    ctx.set_source_rgb(ar, ag, ab)
    ctx.set_line_width(2.5)
    if mouth == "big_smile":
        ctx.move_to(33.5, 43.0); ctx.curve_to(37.5, 50.0, 42.5, 50.0, 46.5, 43.0); ctx.stroke()
    elif mouth == "frown":
        ctx.move_to(34.5, 47.5); ctx.curve_to(38.0, 42.5, 42.0, 42.5, 45.5, 47.5); ctx.stroke()
    elif mouth == "flat":
        ctx.move_to(35.5, 45.5); ctx.line_to(44.5, 45.0); ctx.stroke()
    elif mouth == "small":
        ctx.move_to(37.0, 45.0); ctx.curve_to(39.0, 47.5, 41.5, 47.0, 43.0, 44.2); ctx.stroke()
    else:
        ctx.move_to(35.0, 44.5); ctx.curve_to(38.5, 48.5, 41.5, 48.5, 45.0, 44.5); ctx.stroke()

    # Small corner status dot for active/alert states on tray sprites
    if badge == "dot":
        ctx.set_source_rgb(ar, ag, ab)
        ctx.arc(65.0, 13.0, 5.2, 0, 2 * math.pi)
        ctx.fill()
        ctx.set_source_rgb(1.0, 1.0, 1.0)
        ctx.arc(65.0, 13.0, 2.0, 0, 2 * math.pi)
        ctx.fill()

    ctx.restore()


def render_png(path: Path, size: int, **kwargs) -> Image.Image:
    surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, size, size)
    ctx = cairo.Context(surface)
    draw_pacteus_face(ctx, size, **kwargs)
    buf = surface.get_data()
    # Cairo ARGB32 on little-endian is BGRA byte order
    img = Image.frombuffer("RGBA", (size, size), bytes(buf), "raw", "BGRA", 0, 1)
    path.parent.mkdir(parents=True, exist_ok=True)
    img.save(path, format="PNG")
    return img


def main() -> None:
    app_style = dict(
        accent="#6ee7b7",
        shell="#243836",
        glow="#34d399",
        eyes="wide",
        mouth="smile",
        brows="gentle",
        squircle_bg=True,
        antenna_pulse=1.15,
        aura_alpha=0.52,
    )

    render_png(TAURI_ICONS / "icon.png", 512, **app_style)
    img_256 = render_png(TAURI_ICONS / "128x128@2x.png", 256, **app_style)
    img_128 = render_png(TAURI_ICONS / "128x128.png", 128, **app_style)
    img_64 = render_png(TAURI_ICONS / "64x64.png", 64, **app_style)
    img_32 = render_png(TAURI_ICONS / "32x32.png", 32, **app_style)
    img_256.save(WEB_ICON, format="PNG")

    img_16 = img_256.resize((16, 16), Image.Resampling.LANCZOS)
    img_48 = img_256.resize((48, 48), Image.Resampling.LANCZOS)
    img_256.save(
        TAURI_ICONS / "icon.ico",
        format="ICO",
        sizes=[(16, 16), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)],
    )
    # Build minimal ICNS container or via Pillow ICNS writer
    img_512 = Image.open(TAURI_ICONS / "icon.png")
    img_512.save(
        TAURI_ICONS / "icon.icns",
        format="ICNS",
        append_images=[img_256, img_128, img_64, img_32, img_16],
    )

    # State-driven 64x64 tray sprites
    tray_specs = {
        "idle": dict(accent="#e2e8f0", shell="#282c36", glow="#94a3b8", eyes="normal", mouth="smile", brows="gentle", aura_alpha=0.35),
        "sleeping_1": dict(accent="#94a3b8", shell="#2c313d", glow="#64748b", eyes="closed", mouth="flat", brows="sleep", antenna_pulse=0.9, aura_alpha=0.28),
        "sleeping_2": dict(accent="#cbd5e1", shell="#2c313d", glow="#64748b", eyes="closed", mouth="smile", brows="sleep", antenna_pulse=1.1, aura_alpha=0.45),
        "waking": dict(accent="#fde68a", shell="#2b3240", glow="#fbbf24", eyes="half", mouth="smile", brows="gentle", antenna_pulse=1.25, aura_alpha=0.55),
        "listening": dict(accent="#6ee7b7", shell="#253634", glow="#34d399", eyes="wide", mouth="smile", brows="gentle", antenna_pulse=1.2, aura_alpha=0.52),
        "thinking_1": dict(accent="#7dd3fc", shell="#263344", glow="#38bdf8", eyes="normal", mouth="flat", brows="think", look_dx=-1.2, antenna_pulse=1.0, aura_alpha=0.45),
        "thinking_2": dict(accent="#bae6fd", shell="#263344", glow="#38bdf8", eyes="normal", mouth="flat", brows="think", look_dx=0.0, antenna_pulse=1.35, aura_alpha=0.68, badge="dot"),
        "thinking_3": dict(accent="#7dd3fc", shell="#263344", glow="#38bdf8", eyes="normal", mouth="flat", brows="think", look_dx=1.2, antenna_pulse=1.0, aura_alpha=0.45),
        "working_1": dict(accent="#38bdf8", shell="#243242", glow="#38bdf8", eyes="normal", mouth="smile", brows="focused", antenna_pulse=1.05, aura_alpha=0.48),
        "working_2": dict(accent="#7dd3fc", shell="#243242", glow="#38bdf8", eyes="wide", mouth="smile", brows="focused", antenna_pulse=1.32, aura_alpha=0.68),
        "curious": dict(accent="#fcd34d", shell="#2d3442", glow="#fbbf24", eyes="wide", mouth="small", brows="think", look_dx=0.9, antenna_pulse=1.18, aura_alpha=0.5),
        "patient": dict(accent="#fcd34d", shell="#2f333d", glow="#fbbf24", eyes="normal", mouth="smile", brows="gentle", antenna_pulse=1.0, aura_alpha=0.42),
        "concerned_1": dict(accent="#fbbf24", shell="#392e25", glow="#f59e0b", eyes="normal", mouth="frown", brows="concerned", antenna_pulse=1.0, aura_alpha=0.45),
        "concerned_2": dict(accent="#fde68a", shell="#392e25", glow="#f59e0b", eyes="wide", mouth="frown", brows="concerned", antenna_pulse=1.32, aura_alpha=0.68, badge="dot"),
        "impatient_1": dict(accent="#fb923c", shell="#3d2a23", glow="#f97316", eyes="normal", mouth="flat", brows="angry", antenna_pulse=1.05, aura_alpha=0.5),
        "impatient_2": dict(accent="#fdba74", shell="#3d2a23", glow="#f97316", eyes="wide", mouth="frown", brows="angry", antenna_pulse=1.38, aura_alpha=0.72, badge="dot"),
        "angry_1": dict(accent="#fb7185", shell="#42232c", glow="#fb7185", eyes="half", mouth="frown", brows="angry", antenna_pulse=1.15, aura_alpha=0.55, badge="dot"),
        "angry_2": dict(accent="#fda4af", shell="#4a1d28", glow="#f43f5e", eyes="wide", mouth="frown", brows="angry", antenna_pulse=1.45, aura_alpha=0.80, badge="dot"),
        "happy": dict(accent="#6ee7b7", shell="#243934", glow="#34d399", eyes="happy", mouth="big_smile", brows="gentle", antenna_pulse=1.2, aura_alpha=0.55),
        "celebrating_1": dict(accent="#fde047", shell="#2b3b34", glow="#fbbf24", eyes="happy", mouth="big_smile", brows="gentle", antenna_pulse=1.2, aura_alpha=0.58),
        "celebrating_2": dict(accent="#fef08a", shell="#2b3b34", glow="#fbbf24", eyes="happy", mouth="big_smile", brows="gentle", antenna_pulse=1.42, aura_alpha=0.78, badge="dot"),
    }

    for name, spec in tray_specs.items():
        render_png(TRAY_DIR / f"{name}.png", 64, squircle_bg=False, **spec)

    # Default static tray-icon matches idle
    Image.open(TRAY_DIR / "idle.png").save(TAURI_ICONS / "tray-icon.png", format="PNG")
    print(f"Generated Pacteus app icons + {len(tray_specs)} tray sprites.")


if __name__ == "__main__":
    main()
