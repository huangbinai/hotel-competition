#!/usr/bin/env python3
"""Offline generator for A3-Ultra curved head-screen MP4 assets.

Matches the verified `mozai-telepresence` A3-Ultra emoticon spec:
- Canvas: 1344 x 608 px @ 30 FPS
- Video: MP4, H.264 High Profile, YUV420p, faststart, no audio
- Cover: 248 x 112 px RGB PNG
- Metadata: description.yaml matching `/agibot/data/resources/default/emoticon`
- Safe zone: centered x in [240, 1104] to avoid curved-display edge distortion

Generates 21 assets into `--out` (default: `runtime/head_screen_assets`):
- 11 hotel expressions (`hotel_expr_*`) aligned 1:1 with `robot_ws_protocol.md`
- 1 photo countdown (`hotel_photo_countdown_321`)
- 4 multilingual OTA QR screens (`hotel_ota_qr_{zh,en,ja,ko}`)
- 5 short-text banner / safety screens (`hotel_banner_*`)
Plus contact sheets and hero keyframes for visual review.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path
from typing import Callable

import av
import numpy as np
from PIL import Image, ImageDraw, ImageFont

WIDTH = 1344
HEIGHT = 608
SCALE = 2  # 2x supersampling for crisp anti-aliased geometry
SW = WIDTH * SCALE
SH = HEIGHT * SCALE
FPS = 30
COVER_SIZE = (248, 112)

CX = WIDTH / 2.0  # 672.0
EYE_OFFSET_X = 266.0  # left=406, right=938
EYE_Y = 354.0
EYE_W = 146.0
EYE_H = 220.0
EYE_R = 38.0

BROW_OFFSET_X = 270.0  # left=402, right=942
BROW_Y = 126.0
BROW_SPAN = 206.0
BROW_ARCH = 22.0
BROW_THICK = 34.0

# Palette (pure black background for OLED-like seamless bezel integration)
BLACK = (0, 0, 0)
WHITE = (255, 255, 255)
GOLD = (245, 199, 107)
GOLD_SOFT = (214, 168, 82)
ROSE = (255, 92, 138)
AMBER = (255, 176, 32)
TEAL = (76, 214, 190)
CYAN = (92, 208, 255)
MUTED = (165, 176, 184)
DIM = (70, 78, 86)
FEST_RED = (232, 72, 78)

REPO_ROOT = Path(__file__).resolve().parents[3]
DEFAULT_OUT = REPO_ROOT / "runtime" / "head_screen_assets"
DEFAULT_QR = REPO_ROOT / "modules" / "module_c_dashboard" / "frontend" / "src" / "assets" / "ctrip-hotel.png"

WIN_FONTS = Path(os.environ.get("WINDIR", r"C:\Windows")) / "Fonts"


def _find_font(candidates: tuple[str, ...]) -> str:
    for name in candidates:
        p = WIN_FONTS / name
        if p.exists():
            return str(p)
    raise FileNotFoundError(f"None of the font candidates exist in {WIN_FONTS}: {candidates}")


FONT_PATHS = {
    "zh": ("msyhbd.ttc", "msyh.ttc", "simhei.ttf", "simsun.ttc"),
    "en": ("segoeuib.ttf", "arialbd.ttf", "msyhbd.ttc"),
    "ja": ("YuGothB.ttc", "meiryob.ttc", "msgothic.ttc", "msyhbd.ttc"),
    "ko": ("malgunbd.ttf", "malgun.ttf", "msyhbd.ttc"),
}
_FONT_CACHE: dict[tuple[str, int], ImageFont.FreeTypeFont] = {}


def get_font(lang: str, size: int) -> ImageFont.FreeTypeFont:
    px = max(8, int(round(size * SCALE)))
    key = (lang, px)
    font = _FONT_CACHE.get(key)
    if font is None:
        path = _find_font(FONT_PATHS.get(lang, FONT_PATHS["zh"]))
        font = ImageFont.truetype(path, px)
        _FONT_CACHE[key] = font
    return font


def get_screen_font(lang: str, size: int) -> ImageFont.FreeTypeFont:
    """Font sized for direct 1x canvas annotation (contact sheets)."""
    px = max(8, int(round(size)))
    key = (f"1x:{lang}", px)
    font = _FONT_CACHE.get(key)
    if font is None:
        path = _find_font(FONT_PATHS.get(lang, FONT_PATHS["zh"]))
        font = ImageFont.truetype(path, px)
        _FONT_CACHE[key] = font
    return font


# --- Math & easing helpers ---

def clamp(v: float, lo: float = 0.0, hi: float = 1.0) -> float:
    return lo if v < lo else (hi if v > hi else v)


def lerp(a: float, b: float, t: float) -> float:
    return a + (b - a) * t


def smoothstep(t: float) -> float:
    t = clamp(t, 0.0, 1.0)
    return t * t * (3.0 - 2.0 * t)


def pulse_window(u: float, t0: float, t1: float, ramp_in: float = 0.12, ramp_out: float = 0.14) -> float:
    if u <= t0 or u >= t1:
        return 0.0
    if u < t0 + ramp_in:
        return smoothstep((u - t0) / ramp_in)
    if u > t1 - ramp_out:
        return smoothstep((t1 - u) / ramp_out)
    return 1.0


def blink_envelope(u: float, center: float, half_dur: float = 0.035) -> float:
    d = abs(u - center)
    if d >= half_dur:
        return 0.0
    return 0.5 * (1.0 + math.cos(math.pi * d / half_dur))


def scale_color(color: tuple[int, int, int], factor: float) -> tuple[int, int, int]:
    f = clamp(factor, 0.0, 1.0)
    return (int(round(color[0] * f)), int(round(color[1] * f)), int(round(color[2] * f)))


def mix_color(c0: tuple[int, int, int], c1: tuple[int, int, int], t: float) -> tuple[int, int, int]:
    f = clamp(t, 0.0, 1.0)
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * f)),
        int(round(c0[1] + (c1[1] - c0[1]) * f)),
        int(round(c0[2] + (c1[2] - c0[2]) * f)),
    )


# --- Supersampled drawing primitives ---

def new_canvas() -> tuple[Image.Image, ImageDraw.ImageDraw]:
    img = Image.new("RGB", (SW, SH), BLACK)
    return img, ImageDraw.Draw(img)


def downsample(img: Image.Image) -> Image.Image:
    return img.resize((WIDTH, HEIGHT), Image.Resampling.LANCZOS)


def _rot_pt(x: float, y: float, cx: float, cy: float, angle_rad: float) -> tuple[float, float]:
    ca, sa = math.cos(angle_rad), math.sin(angle_rad)
    dx, dy = x - cx, y - cy
    return (cx + dx * ca - dy * sa, cy + dx * sa + dy * ca)


def draw_rounded_eye(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    w: float = EYE_W,
    h: float = EYE_H,
    r: float = EYE_R,
    color: tuple[int, int, int] = WHITE,
) -> None:
    w = max(4.0, w)
    h = max(6.0, h)
    r = min(r, w / 2.0, h / 2.0)
    x0 = (cx - w / 2.0) * SCALE
    y0 = (cy - h / 2.0) * SCALE
    x1 = (cx + w / 2.0) * SCALE
    y1 = (cy + h / 2.0) * SCALE
    draw.rounded_rectangle((x0, y0, x1, y1), radius=r * SCALE, fill=color)


def draw_eyebrow(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    *,
    span: float = BROW_SPAN,
    arch: float = BROW_ARCH,
    tilt_deg: float = 0.0,
    thick: float = BROW_THICK,
    color: tuple[int, int, int] = WHITE,
    steps: int = 24,
) -> None:
    """Thick crisp cubic-Bezier curved eyebrow matching factory style_anthropomorphic."""
    half = span / 2.0
    p0 = (-half, arch * 0.5)
    p1 = (-half * 0.45, -arch)
    p2 = (half * 0.45, -arch)
    p3 = (half, arch * 0.5)
    rad = math.radians(tilt_deg)
    ca, sa = math.cos(rad), math.sin(rad)

    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        mt = 1.0 - t
        lx = mt**3 * p0[0] + 3 * mt**2 * t * p1[0] + 3 * mt * t**2 * p2[0] + t**3 * p3[0]
        ly = mt**3 * p0[1] + 3 * mt**2 * t * p1[1] + 3 * mt * t**2 * p2[1] + t**3 * p3[1]
        wx = (cx + lx * ca - ly * sa) * SCALE
        wy = (cy + lx * sa + ly * ca) * SCALE
        pts.append((wx, wy))
    draw.line(pts, fill=color, width=max(2, int(round(thick * SCALE))), joint="curve")
    # Rounded end caps
    rad_cap = thick * SCALE / 2.0
    for px, py in (pts[0], pts[-1]):
        draw.ellipse((px - rad_cap, py - rad_cap, px + rad_cap, py + rad_cap), fill=color)


def draw_standard_brows(
    draw: ImageDraw.ImageDraw,
    dx_l: float = 0.0,
    dy_l: float = 0.0,
    tilt_l: float = 0.0,
    arch_l: float = BROW_ARCH,
    dx_r: float | None = None,
    dy_r: float | None = None,
    tilt_r: float | None = None,
    arch_r: float | None = None,
    color: tuple[int, int, int] = WHITE,
) -> None:
    if dx_r is None:
        dx_r = -dx_l
    if dy_r is None:
        dy_r = dy_l
    if tilt_r is None:
        tilt_r = -tilt_l
    if arch_r is None:
        arch_r = arch_l
    draw_eyebrow(draw, CX - BROW_OFFSET_X + dx_l, BROW_Y + dy_l, arch=arch_l, tilt_deg=tilt_l, color=color)
    draw_eyebrow(draw, CX + BROW_OFFSET_X + dx_r, BROW_Y + dy_r, arch=arch_r, tilt_deg=tilt_r, color=color)


def draw_arc_eye(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    w: float = 172.0,
    h: float = 76.0,
    thick: float = 36.0,
    upward: bool = True,
    color: tuple[int, int, int] = WHITE,
    steps: int = 32,
) -> None:
    """Crisp ^ (happy) or U curved arc eye with rounded caps."""
    half = w / 2.0
    pts: list[tuple[float, float]] = []
    sign = -1.0 if upward else 1.0
    for i in range(steps + 1):
        t = i / steps
        x = cx + lerp(-half, half, t)
        s = math.sin(math.pi * t)
        y = cy + sign * h * (s - 0.35)
        pts.append((x * SCALE, y * SCALE))
    draw.line(pts, fill=color, width=max(2, int(round(thick * SCALE))), joint="curve")
    cap = thick * SCALE / 2.0
    for px, py in (pts[0], pts[-1]):
        draw.ellipse((px - cap, py - cap, px + cap, py + cap), fill=color)


def draw_heart(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    size: float,
    color: tuple[int, int, int],
    steps: int = 64,
) -> None:
    pts: list[tuple[float, float]] = []
    for i in range(steps):
        t = 2.0 * math.pi * i / steps
        hx = 16.0 * (math.sin(t) ** 3)
        hy = -(13.0 * math.cos(t) - 5.0 * math.cos(2 * t) - 2.0 * math.cos(3 * t) - math.cos(4 * t))
        pts.append(((cx + hx * size / 16.0) * SCALE, (cy + hy * size / 16.0) * SCALE))
    draw.polygon(pts, fill=color)


def draw_sparkle(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    radius: float,
    color: tuple[int, int, int],
    inner_ratio: float = 0.28,
) -> None:
    if radius <= 1.0:
        return
    pts: list[tuple[float, float]] = []
    for i in range(8):
        ang = i * math.pi / 4.0
        r = radius if i % 2 == 0 else radius * inner_ratio
        pts.append(((cx + math.cos(ang) * r) * SCALE, (cy + math.sin(ang) * r) * SCALE))
    draw.polygon(pts, fill=color)


def draw_cheek_blush(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    w: float = 78.0,
    h: float = 28.0,
    color: tuple[int, int, int] = (255, 92, 138),
) -> None:
    draw.ellipse(
        ((cx - w / 2.0) * SCALE, (cy - h / 2.0) * SCALE, (cx + w / 2.0) * SCALE, (cy + h / 2.0) * SCALE),
        fill=color,
    )


def draw_smile_mouth(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    w: float = 136.0,
    depth: float = 42.0,
    thick: float = 20.0,
    color: tuple[int, int, int] = WHITE,
    steps: int = 28,
) -> None:
    half = w / 2.0
    pts: list[tuple[float, float]] = []
    for i in range(steps + 1):
        t = i / steps
        x = cx + lerp(-half, half, t)
        y = cy + depth * math.sin(math.pi * t)
        pts.append((x * SCALE, y * SCALE))
    draw.line(pts, fill=color, width=max(2, int(round(thick * SCALE))), joint="curve")
    cap = thick * SCALE / 2.0
    for px, py in (pts[0], pts[-1]):
        draw.ellipse((px - cap, py - cap, px + cap, py + cap), fill=color)


def draw_text_center(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    color: tuple[int, int, int],
) -> None:
    draw.text((cx * SCALE, cy * SCALE), text, font=font, fill=color, anchor="mm")


def draw_text_left(
    draw: ImageDraw.ImageDraw,
    x: float,
    cy: float,
    text: str,
    font: ImageFont.FreeTypeFont,
    color: tuple[int, int, int],
) -> None:
    draw.text((x * SCALE, cy * SCALE), text, font=font, fill=color, anchor="lm")


def draw_chevron_arrow(
    draw: ImageDraw.ImageDraw,
    cx: float,
    cy: float,
    size: float,
    thick: float,
    color: tuple[int, int, int],
) -> None:
    pts = [
        ((cx - size * 0.45) * SCALE, (cy - size * 0.8) * SCALE),
        ((cx + size * 0.45) * SCALE, cy * SCALE),
        ((cx - size * 0.45) * SCALE, (cy + size * 0.8) * SCALE),
    ]
    w = max(2, int(round(thick * SCALE)))
    draw.line(pts, fill=color, width=w, joint="curve")
    cap = thick * SCALE / 2.0
    for px, py in pts:
        draw.ellipse((px - cap, py - cap, px + cap, py + cap), fill=color)


def draw_decorative_corner_glow(draw: ImageDraw.ImageDraw, accent: tuple[int, int, int], alpha_scale: float = 0.65) -> None:
    """Subtle top/bottom accent hairline strictly inside safe zone."""
    c = scale_color(accent, alpha_scale)
    draw.rounded_rectangle((280 * SCALE, 40 * SCALE, 1064 * SCALE, 44 * SCALE), radius=2 * SCALE, fill=c)
    draw.rounded_rectangle((280 * SCALE, 564 * SCALE, 1064 * SCALE, 568 * SCALE), radius=2 * SCALE, fill=c)


# --- 11 Hotel Expression Renderers ---

def render_expr_neutral(u: float) -> Image.Image:
    """Calm standby eyes with gentle breathing and natural blink."""
    img, draw = new_canvas()
    blink = max(blink_envelope(u, 0.28, 0.032), blink_envelope(u, 0.78, 0.030))
    breath = math.sin(2.0 * math.pi * u) * 5.0
    gx = math.sin(2.0 * math.pi * u) * 14.0
    eh = max(14.0, EYE_H * (1.0 - 0.93 * blink))
    draw_standard_brows(draw, dx_l=gx * 0.35, dy_l=breath * 0.6, dx_r=gx * 0.35, dy_r=breath * 0.6)
    for side in (-1.0, 1.0):
        draw_rounded_eye(draw, CX + side * EYE_OFFSET_X + gx, EYE_Y + breath, EYE_W, eh, EYE_R)
    return downsample(img)


def render_expr_smile(u: float) -> Image.Image:
    """Warm polite hotel smile with soft cheeks and gentle bounce."""
    img, draw = new_canvas()
    bounce = math.sin(2.0 * math.pi * u) * 10.0
    pulse = 0.85 + 0.15 * math.sin(4.0 * math.pi * u)
    draw_standard_brows(draw, dy_l=-10.0 + bounce * 0.5, tilt_l=-5.0, arch_l=28.0)
    for side in (-1.0, 1.0):
        draw_arc_eye(draw, CX + side * EYE_OFFSET_X, EYE_Y + bounce, w=178.0, h=82.0, thick=38.0, upward=True)
        draw_cheek_blush(draw, CX + side * (EYE_OFFSET_X + 68.0), EYE_Y + 96.0 + bounce, color=scale_color(ROSE, 0.52 * pulse))
    draw_smile_mouth(draw, CX, 466.0 + bounce * 0.5, w=120.0, depth=34.0, thick=18.0, color=WHITE)
    return downsample(img)


def render_expr_welcome(u: float) -> Image.Image:
    """Enthusiastic hospitality welcome: bright eyes, warm gold sparkles, subtle greeting."""
    img, draw = new_canvas()
    lift = math.sin(2.0 * math.pi * u) * 12.0
    blink = blink_envelope(u, 0.66, 0.036)
    eh = max(18.0, (EYE_H + 14.0) * (1.0 - 0.88 * blink))
    draw_standard_brows(draw, dy_l=-22.0 + lift * 0.6, tilt_l=-8.0, arch_l=32.0)
    for side in (-1.0, 1.0):
        ex = CX + side * EYE_OFFSET_X
        ey = EYE_Y - 6.0 + lift
        draw_cheek_blush(draw, ex + side * 88.0, ey + 132.0, w=82.0, h=28.0, color=scale_color(GOLD, 0.52))
        draw_rounded_eye(draw, ex, ey, EYE_W + 10.0, eh, EYE_R + 4.0)
        if blink < 0.4:
            # Tiny glossy highlight dot gives welcoming warmth
            draw_sparkle(draw, ex + side * (-28.0), ey - 48.0, 22.0, scale_color(GOLD, 0.95))
    draw_smile_mouth(draw, CX, 456.0 + lift * 0.5, w=150.0, depth=46.0, thick=20.0, color=GOLD)
    for sx, sy, base_r, phase in (
        (235.0, 195.0, 26.0, 0.0),
        (1109.0, 195.0, 26.0, 0.5),
        (285.0, 465.0, 18.0, 0.25),
        (1059.0, 465.0, 18.0, 0.75),
    ):
        tw = 0.45 + 0.55 * abs(math.sin(2.0 * math.pi * (u + phase)))
        draw_sparkle(draw, sx, sy, base_r * tw, scale_color(GOLD, 0.55 + 0.45 * tw))
    return downsample(img)


def render_expr_happy(u: float) -> Image.Image:
    """Joyful laughing eyes with rhythmic bounce."""
    img, draw = new_canvas()
    bounce = -abs(math.sin(4.0 * math.pi * u)) * 22.0
    draw_standard_brows(draw, dy_l=-26.0 + bounce * 0.7, tilt_l=-10.0, arch_l=34.0)
    for side in (-1.0, 1.0):
        ex = CX + side * EYE_OFFSET_X
        draw_arc_eye(draw, ex, EYE_Y - 4.0 + bounce, w=186.0, h=96.0, thick=40.0, upward=True)
        draw_cheek_blush(draw, ex + side * 70.0, EYE_Y + 92.0 + bounce, w=88.0, h=30.0, color=scale_color(ROSE, 0.65))
    draw_smile_mouth(draw, CX, 458.0 + bounce * 0.4, w=178.0, depth=56.0, thick=22.0, color=WHITE)
    return downsample(img)


def render_expr_love(u: float) -> Image.Image:
    """Pulsing rose-pink heart eyes for wedding & warm greetings."""
    img, draw = new_canvas()
    beat = 1.0 + 0.14 * (math.sin(4.0 * math.pi * u) ** 2)
    draw_standard_brows(draw, dy_l=-16.0 - 6.0 * (beat - 1.0), tilt_l=-6.0, arch_l=30.0, color=mix_color(WHITE, ROSE, 0.35))
    for side in (-1.0, 1.0):
        draw_heart(draw, CX + side * EYE_OFFSET_X, EYE_Y + 12.0, 114.0 * beat, ROSE)
    # Floating accent hearts inside safe zone
    for fx, base_y, sz, phase in (
        (250.0, 220.0, 24.0, 0.0),
        (1094.0, 240.0, 24.0, 0.4),
        (672.0, 150.0, 28.0, 0.2),
    ):
        fy = base_y - 24.0 * math.sin(2.0 * math.pi * (u + phase))
        c = scale_color(mix_color(ROSE, GOLD, 0.3), 0.55 + 0.45 * abs(math.sin(2.0 * math.pi * (u + phase))))
        draw_heart(draw, fx, fy, sz, c)
    draw_smile_mouth(draw, CX, 474.0, w=108.0, depth=30.0, thick=18.0, color=WHITE)
    return downsample(img)


def render_expr_celebrate(u: float) -> Image.Image:
    """Gala celebration: bright gold star eyes + rhythmic confetti bursts."""
    img, draw = new_canvas()
    pulse = 1.0 + 0.12 * math.sin(4.0 * math.pi * u)
    bounce = -abs(math.sin(2.0 * math.pi * u)) * 16.0
    draw_standard_brows(draw, dy_l=-28.0 + bounce * 0.6, tilt_l=-9.0, arch_l=36.0, color=GOLD)
    for side in (-1.0, 1.0):
        ex = CX + side * EYE_OFFSET_X
        ey = EYE_Y + bounce
        draw_sparkle(draw, ex, ey, 118.0 * pulse, GOLD, inner_ratio=0.40)
        draw_sparkle(draw, ex, ey, 60.0 * pulse, WHITE, inner_ratio=0.42)
    # Confetti particles symmetrically around safe zone
    particles = (
        (230, 130, ROSE, 0.0), (1114, 130, ROSE, 0.5),
        (195, 310, CYAN, 0.2), (1149, 310, CYAN, 0.7),
        (260, 490, GOLD, 0.35), (1084, 490, GOLD, 0.85),
        (560, 110, TEAL, 0.15), (784, 110, TEAL, 0.65),
        (672, 224, GOLD, 0.45),
    )
    for px, py, col, ph in particles:
        dy = ((u + ph) % 1.0 - 0.5) * 32.0
        r = 11.0 + 7.0 * abs(math.sin(2.0 * math.pi * (u + ph)))
        draw_sparkle(draw, px, py + dy, r, scale_color(col, 0.75 + 0.25 * math.sin(4.0 * math.pi * (u + ph))))
    draw_smile_mouth(draw, CX, 472.0 + bounce * 0.3, w=164.0, depth=48.0, thick=20.0, color=WHITE)
    return downsample(img)


def render_expr_wink(u: float) -> Image.Image:
    """Playful asymmetric wink with sparkle burst."""
    img, draw = new_canvas()
    wink = pulse_window(u, 0.16, 0.84, ramp_in=0.14, ramp_out=0.16)
    draw_eyebrow(draw, CX - BROW_OFFSET_X, BROW_Y - 12.0 * wink, arch=28.0, tilt_deg=-6.0 * wink)
    draw_eyebrow(draw, CX + BROW_OFFSET_X, BROW_Y + 26.0 * wink, arch=18.0, tilt_deg=-12.0 * wink)
    # Left eye open & lively
    draw_rounded_eye(draw, CX - EYE_OFFSET_X, EYE_Y, EYE_W + 8.0 * wink, EYE_H + 6.0 * wink, EYE_R)
    # Right eye morphs into crisp wink chevron
    if wink < 0.35:
        eh = max(24.0, EYE_H * (1.0 - wink * 2.2))
        draw_rounded_eye(draw, CX + EYE_OFFSET_X, EYE_Y, EYE_W, eh, EYE_R)
    else:
        draw_arc_eye(draw, CX + EYE_OFFSET_X, EYE_Y + 12.0, w=178.0, h=64.0, thick=38.0, upward=True)
    if wink > 0.25:
        s = (wink - 0.25) / 0.75
        draw_sparkle(draw, CX + EYE_OFFSET_X + 128.0, EYE_Y - 68.0, 34.0 * s, scale_color(GOLD, s))
        draw_sparkle(draw, CX + EYE_OFFSET_X + 158.0, EYE_Y - 18.0, 18.0 * s, scale_color(WHITE, s))
    draw_smile_mouth(draw, CX + 14.0 * wink, 466.0, w=118.0, depth=32.0, thick=18.0, color=WHITE)
    return downsample(img)


def render_expr_guiding(u: float) -> Image.Image:
    """Friendly guiding gaze with flowing teal directional chevrons."""
    img, draw = new_canvas()
    glance = 18.0 + 12.0 * math.sin(2.0 * math.pi * u)
    draw_standard_brows(draw, dx_l=glance * 0.45, dy_l=-12.0, dx_r=glance * 0.45, dy_r=-12.0)
    for side in (-1.0, 1.0):
        draw_rounded_eye(draw, CX + side * EYE_OFFSET_X + glance, EYE_Y - 8.0, EYE_W, EYE_H - 12.0, EYE_R)
    # Three sequential guiding chevrons clearly separated from right eye
    for i in range(3):
        phase = (u * 2.0 - i * 0.25) % 1.0
        glow = 0.22 + 0.78 * math.sin(math.pi * phase) ** 2
        draw_chevron_arrow(draw, 1108.0 + i * 44.0, EYE_Y - 8.0, 38.0, 14.0, scale_color(TEAL, glow))
    # Subtle center path line below eyes
    draw.rounded_rectangle((460 * SCALE, 512 * SCALE, 884 * SCALE, 520 * SCALE), radius=4 * SCALE, fill=DIM)
    runner_x = lerp(472.0, 872.0, u)
    draw.rounded_rectangle(((runner_x - 42) * SCALE, 510 * SCALE, (runner_x + 42) * SCALE, 522 * SCALE), radius=6 * SCALE, fill=TEAL)
    return downsample(img)


def render_expr_listening(u: float) -> Image.Image:
    """Attentive listening eyes + soft cyan audio equalizer bar at bottom."""
    img, draw = new_canvas()
    lean = math.sin(2.0 * math.pi * u) * 8.0
    blink = blink_envelope(u, 0.72, 0.032)
    eh = max(16.0, (EYE_H + 10.0) * (1.0 - 0.9 * blink))
    draw_standard_brows(draw, dy_l=-18.0 + lean * 0.5, arch_l=28.0, dy_r=-10.0 + lean * 0.5)
    for side in (-1.0, 1.0):
        ex = CX + side * EYE_OFFSET_X
        ey = EYE_Y - 22.0 + lean
        draw_rounded_eye(draw, ex, ey, EYE_W + 6.0, eh, EYE_R + 4.0)
        if blink < 0.45:
            draw.ellipse(((ex - 20) * SCALE, (ey - 54) * SCALE, (ex + 20) * SCALE, (ey - 14) * SCALE), fill=CYAN)
    # Symmetrical audio visualizer bars
    n_bars = 9
    spacing = 46.0
    start_x = CX - (n_bars - 1) * spacing / 2.0
    for i in range(n_bars):
        dist = abs(i - (n_bars - 1) / 2.0)
        amp = (1.0 - dist * 0.14) * (0.35 + 0.65 * abs(math.sin(2.0 * math.pi * (u * 2.0 + i * 0.17))))
        bh = 18.0 + 48.0 * amp
        bx = start_x + i * spacing
        by = 524.0
        col = mix_color(CYAN, WHITE, amp * 0.35)
        draw.rounded_rectangle(((bx - 11) * SCALE, (by - bh / 2.0) * SCALE, (bx + 11) * SCALE, (by + bh / 2.0) * SCALE), radius=11 * SCALE, fill=col)
    return downsample(img)


def render_expr_farewell(u: float) -> Image.Image:
    """Warm gentle farewell with soft tilting arcs and fading gold stars."""
    img, draw = new_canvas()
    sway = math.sin(2.0 * math.pi * u) * 18.0
    draw_standard_brows(draw, dx_l=sway * 0.4, dy_l=-8.0, tilt_l=8.0, arch_l=24.0, dx_r=sway * 0.4)
    for side in (-1.0, 1.0):
        draw_arc_eye(draw, CX + side * EYE_OFFSET_X + sway, EYE_Y + 8.0, w=176.0, h=76.0, thick=36.0, upward=True)
    draw_smile_mouth(draw, CX + sway * 0.5, 466.0, w=126.0, depth=32.0, thick=18.0, color=GOLD_SOFT)
    for sx, sy, ph in ((265.0, 210.0, 0.0), (1079.0, 210.0, 0.5)):
        tw = 0.35 + 0.65 * abs(math.sin(2.0 * math.pi * (u + ph)))
        draw_sparkle(draw, sx, sy + math.sin(2.0 * math.pi * (u + ph)) * 12.0, 24.0 * tw, scale_color(GOLD, tw))
    return downsample(img)


def render_expr_apology(u: float) -> Image.Image:
    """Gentle soothing apology expression (inner brows slightly raised)."""
    img, draw = new_canvas()
    nod = math.sin(2.0 * math.pi * u) * 12.0
    draw_standard_brows(draw, dy_l=18.0 + nod * 0.4, tilt_l=-18.0, arch_l=14.0)
    for side in (-1.0, 1.0):
        draw_rounded_eye(draw, CX + side * EYE_OFFSET_X, EYE_Y + 26.0 + nod, EYE_W, EYE_H - 36.0, EYE_R)
    # Soft calm gentle mouth (slightly curved reassurance)
    draw_smile_mouth(draw, CX, 492.0 + nod * 0.3, w=96.0, depth=12.0, thick=16.0, color=scale_color(CYAN, 0.85))
    return downsample(img)


# --- Photo Countdown 3-2-1-CHEESE (5.0s single shot) ---

def render_countdown_321(u: float) -> Image.Image:
    img, draw = new_canvas()
    t = u * 5.0  # 0..5s
    draw_decorative_corner_glow(draw, GOLD, 0.65)
    if t < 3.6:
        idx = min(2, int(t / 1.2))
        local = (t - idx * 1.2) / 1.2  # 0..1 inside each beat
        digit = str(3 - idx)
        ring_r = lerp(215.0, 168.0, smoothstep(local))
        end_deg = -90.0 + 360.0 * (1.0 - local)
        box = ((CX - ring_r) * SCALE, (304 - ring_r) * SCALE, (CX + ring_r) * SCALE, (304 + ring_r) * SCALE)
        draw.ellipse(box, outline=DIM, width=14 * SCALE)
        draw.arc(box, start=-90.0, end=end_deg, fill=GOLD, width=18 * SCALE)
        pop = 1.0 + 0.14 * (1.0 - smoothstep(min(1.0, local * 3.0)))
        f_num = get_font("en", int(round(230 * pop)))
        draw_text_center(draw, CX, 294.0, digit, f_num, WHITE)
        # Side labels inside safe zone
        f_side = get_font("zh", 36)
        draw_text_center(draw, 315.0, 290.0, "合影", f_side, GOLD)
        draw_text_center(draw, 315.0, 344.0, "倒计时", get_font("zh", 28), MUTED)
        draw_text_center(draw, 1029.0, 290.0, "PHOTO", get_font("en", 32), GOLD)
        draw_text_center(draw, 1029.0, 344.0, "SMILE!", get_font("en", 26), MUTED)
    elif t < 3.9:
        # Soft shutter flash
        flash = 1.0 - (t - 3.6) / 0.3
        v = int(round(240 * flash))
        img = Image.new("RGB", (SW, SH), (v, v, int(round(v * 0.96))))
        return downsample(img)
    else:
        # Happy smiling finish + CHEESE!
        for side in (-1.0, 1.0):
            draw_arc_eye(draw, CX + side * EYE_OFFSET_X, 250.0, w=164.0, h=78.0, thick=34.0, upward=True, color=WHITE)
        draw_text_center(draw, CX, 430.0, "CHEESE!", get_font("en", 96), GOLD)
        draw_text_center(draw, CX, 514.0, "已拍好 · 祝您旅途愉快", get_font("zh", 32), MUTED)
        draw_sparkle(draw, 255.0, 190.0, 30.0, GOLD)
        draw_sparkle(draw, 1089.0, 190.0, 30.0, GOLD)
    return downsample(img)


# --- 4 Multilingual OTA Centered QR Screens ---

@dataclass(frozen=True)
class OtaCopy:
    lang: str
    title: str
    line2: str
    cta: str
    sub: str
    hotel: str


def build_ota_copy(official_review_qr: bool) -> dict[str, OtaCopy]:
    if official_review_qr:
        return {
            "zh": OtaCopy("zh", "欢迎分享", "入住体验", "扫码前往评价", "携程 · 点评有礼", "嘉兴南湖雷迪森酒店"),
            "en": OtaCopy("en", "Share Your", "Stay Review", "Scan to Review", "Ctrip Official", "Radisson Nanhu Jiaxing"),
            "ja": OtaCopy("ja", "ご宿泊の", "感想を投稿", "スキャンして評価", "予約サイト公式", "ラディソン南湖嘉興"),
            "ko": OtaCopy("ko", "투숙 경험을", "남겨 주세요", "스캔하여 후기 작성", "공식 예약 플랫폼", "래디슨 난후 자싱"),
        }
    return {
        "zh": OtaCopy("zh", "查看酒店与", "住客点评", "扫码了解详情", "离店后请在原平台评价", "嘉兴南湖雷迪森酒店"),
        "en": OtaCopy("en", "Hotel Info &", "Guest Reviews", "Scan to Explore", "Review on booking app", "Radisson Nanhu Jiaxing"),
        "ja": OtaCopy("ja", "ホテル情報", "クチコミを見る", "スキャンして確認", "チェックアウト後に投稿", "ラディソン南湖嘉興"),
        "ko": OtaCopy("ko", "호텔 정보 및", "투숙객 후기", "스캔하여 확인", "체크아웃 후 앱에서 작성", "래디슨 난후 자싱"),
    }


def _load_qr_tile(qr_path: Path, size: int = 360, border: int = 20) -> Image.Image:
    src = Image.open(qr_path).convert("RGB")
    inner = src.resize((size, size), Image.Resampling.NEAREST)
    tile = Image.new("RGB", (size + border * 2, size + border * 2), WHITE)
    tile.paste(inner, (border, border))
    return tile


def make_ota_renderer(copy: OtaCopy, qr_tile: Image.Image) -> Callable[[float], Image.Image]:
    qr_sw = qr_tile.width * SCALE
    qr_sh = qr_tile.height * SCALE
    qr_big = qr_tile.resize((qr_sw, qr_sh), Image.Resampling.NEAREST)
    qr_x = (SW - qr_sw) // 2
    qr_y = (SH - qr_sh) // 2

    def _render(u: float) -> Image.Image:
        img, draw = new_canvas()
        glow = 0.65 + 0.35 * math.sin(2.0 * math.pi * u)
        accent = mix_color(GOLD_SOFT, GOLD, glow)
        draw_decorative_corner_glow(draw, accent, 0.72)

        # Glowing frame strictly outside the white quiet zone
        pad = 12 * SCALE
        draw.rounded_rectangle(
            (qr_x - pad, qr_y - pad, qr_x + qr_sw + pad, qr_y + qr_sh + pad),
            radius=22 * SCALE,
            outline=accent,
            width=6 * SCALE,
        )
        img.paste(qr_big, (qr_x, qr_y))

        # Left column inside curved-safe zone (x: 115..445)
        tx_l = 268.0
        for i in range(5):
            draw_sparkle(draw, tx_l - 80.0 + i * 40.0, 178.0, 13.0, GOLD, inner_ratio=0.42)
        draw_text_center(draw, tx_l, 260.0, copy.title, get_font(copy.lang, 46), WHITE)
        draw_text_center(draw, tx_l, 326.0, copy.line2, get_font(copy.lang, 46), GOLD)
        draw_text_center(draw, tx_l, 408.0, copy.hotel, get_font(copy.lang, 24), MUTED)

        # Right column inside curved-safe zone (x: 899..1229)
        tx_r = 1076.0
        draw_text_center(draw, tx_r, 250.0, copy.cta, get_font(copy.lang, 36), GOLD)
        # Animated scan arrow pointing left toward QR
        arrow_dx = math.sin(4.0 * math.pi * u) * 8.0
        pts = [
            ((tx_r - 22.0 + arrow_dx) * SCALE, 312.0 * SCALE),
            ((tx_r - 56.0 + arrow_dx) * SCALE, 332.0 * SCALE),
            ((tx_r - 22.0 + arrow_dx) * SCALE, 352.0 * SCALE),
        ]
        draw.line(pts, fill=WHITE, width=7 * SCALE, joint="curve")
        draw.line(
            [((tx_r - 52.0 + arrow_dx) * SCALE, 332.0 * SCALE), ((tx_r + 56.0 + arrow_dx) * SCALE, 332.0 * SCALE)],
            fill=WHITE,
            width=7 * SCALE,
        )
        draw_text_center(draw, tx_r, 408.0, copy.sub, get_font(copy.lang, 22), MUTED)
        return downsample(img)

    return _render


# --- 5 Short-Text Activity Banner / Safety Screens ---

def render_banner_welcome(u: float) -> Image.Image:
    img, draw = new_canvas()
    glow = 0.65 + 0.35 * math.sin(2.0 * math.pi * u)
    draw_decorative_corner_glow(draw, mix_color(GOLD_SOFT, GOLD, glow), 0.85)
    for sx, sy, ph in ((230.0, 210.0, 0.0), (1114.0, 210.0, 0.5), (275.0, 415.0, 0.25), (1069.0, 415.0, 0.75)):
        tw = 0.4 + 0.6 * abs(math.sin(2.0 * math.pi * (u + ph)))
        draw_sparkle(draw, sx, sy, 22.0 * tw, scale_color(GOLD, tw))
    draw_text_center(draw, CX, 232.0, "嘉兴南湖雷迪森酒店", get_font("zh", 68), WHITE)
    draw_text_center(draw, CX, 332.0, "WELCOME", get_font("en", 62), GOLD)
    draw_text_center(draw, CX, 422.0, "智能迎宾助手为您服务", get_font("zh", 32), MUTED)
    return downsample(img)


def render_banner_wedding(u: float) -> Image.Image:
    img, draw = new_canvas()
    beat = 1.0 + 0.14 * (math.sin(4.0 * math.pi * u) ** 2)
    draw_decorative_corner_glow(draw, ROSE, 0.75)
    draw_heart(draw, 250.0, 304.0, 64.0 * beat, ROSE)
    draw_heart(draw, 1094.0, 304.0, 64.0 * beat, ROSE)
    draw_text_center(draw, CX, 244.0, "新婚快乐", get_font("zh", 94), WHITE)
    draw_text_center(draw, CX, 360.0, "百年好合 · 永结同心", get_font("zh", 42), GOLD)
    draw_text_center(draw, CX, 446.0, "HAPPY WEDDING", get_font("en", 30), ROSE)
    return downsample(img)


def render_banner_gala(u: float) -> Image.Image:
    img, draw = new_canvas()
    draw_decorative_corner_glow(draw, GOLD, 0.8)
    draw_text_center(draw, CX, 222.0, "盛典启幕", get_font("zh", 94), WHITE)
    draw_text_center(draw, CX, 334.0, "欢 迎 莅 临", get_font("zh", 46), GOLD)
    # Animated symmetrical wave bars under title
    n_bars = 13
    spacing = 38.0
    x0 = CX - (n_bars - 1) * spacing / 2.0
    for i in range(n_bars):
        dist = abs(i - (n_bars - 1) / 2.0)
        amp = (1.0 - dist * 0.10) * (0.28 + 0.72 * abs(math.sin(2.0 * math.pi * (u * 2.0 + i * 0.14))))
        bh = 12.0 + 44.0 * amp
        bx = x0 + i * spacing
        draw.rounded_rectangle(
            ((bx - 9) * SCALE, (446 - bh / 2.0) * SCALE, (bx + 9) * SCALE, (446 + bh / 2.0) * SCALE),
            radius=9 * SCALE,
            fill=mix_color(GOLD_SOFT, GOLD, amp),
        )
    draw_sparkle(draw, 250.0, 220.0, 24.0 + 8.0 * math.sin(4.0 * math.pi * u), GOLD)
    draw_sparkle(draw, 1094.0, 220.0, 24.0 + 8.0 * math.cos(4.0 * math.pi * u), GOLD)
    return downsample(img)


def render_banner_festival(u: float) -> Image.Image:
    img, draw = new_canvas()
    glow = 0.7 + 0.3 * math.sin(2.0 * math.pi * u)
    draw_decorative_corner_glow(draw, mix_color(FEST_RED, GOLD, 0.5), 0.85)
    # Festive lantern-like glowing diamond bursts inside safe zone
    for sx, ph in ((248.0, 0.0), (1096.0, 0.5)):
        pulse = 0.88 + 0.12 * math.sin(2.0 * math.pi * (u + ph))
        r = 56.0 * pulse
        draw.ellipse(((sx - r) * SCALE, (304 - r) * SCALE, (sx + r) * SCALE, (304 + r) * SCALE), fill=FEST_RED)
        draw_sparkle(draw, sx, 304.0, 34.0 * pulse, GOLD)
    draw_text_center(draw, CX, 242.0, "佳节安康", get_font("zh", 94), WHITE)
    draw_text_center(draw, CX, 356.0, "阖家欢乐 · 吉祥顺遂", get_font("zh", 42), mix_color(GOLD_SOFT, GOLD, glow))
    draw_text_center(draw, CX, 444.0, "BEST WISHES", get_font("en", 28), MUTED)
    return downsample(img)


def render_banner_clearance_warn(u: float) -> Image.Image:
    img, draw = new_canvas()
    pulse = 0.65 + 0.35 * abs(math.sin(4.0 * math.pi * u))
    warn_col = mix_color((195, 118, 12), AMBER, pulse)
    # Top/bottom amber safety stripes inside safe zone
    draw.rounded_rectangle((220 * SCALE, 44 * SCALE, 1124 * SCALE, 58 * SCALE), radius=6 * SCALE, fill=warn_col)
    draw.rounded_rectangle((220 * SCALE, 550 * SCALE, 1124 * SCALE, 564 * SCALE), radius=6 * SCALE, fill=warn_col)
    # Centered left-side warning triangle
    tx, ty = 290.0, 304.0
    tri = [
        (tx * SCALE, (ty - 92) * SCALE),
        ((tx - 98) * SCALE, (ty + 78) * SCALE),
        ((tx + 98) * SCALE, (ty + 78) * SCALE),
    ]
    draw.polygon(tri, fill=warn_col)
    draw.rounded_rectangle(((tx - 12) * SCALE, (ty - 36) * SCALE, (tx + 12) * SCALE, (ty + 26) * SCALE), radius=10 * SCALE, fill=BLACK)
    draw.ellipse(((tx - 13) * SCALE, (ty + 40) * SCALE, (tx + 13) * SCALE, (ty + 66) * SCALE), fill=BLACK)
    # Clear right-aligned text centered inside safe zone
    draw_text_left(draw, 435.0, 240.0, "请保持 2 米安全距离", get_font("zh", 64), WHITE)
    draw_text_left(draw, 438.0, 344.0, "即将开始互动演出，感谢您的配合", get_font("zh", 30), AMBER)
    draw_text_left(draw, 438.0, 408.0, "Please Keep 2m Clearance", get_font("en", 28), MUTED)
    return downsample(img)


# --- Asset registry ---

@dataclass(frozen=True)
class AssetSpec:
    name: str
    label_zh: str
    group: str
    duration: float
    preview_u: float
    render: Callable[[float], Image.Image]


def build_registry(qr_path: Path, official_review_qr: bool) -> list[AssetSpec]:
    qr_tile = _load_qr_tile(qr_path, size=360, border=20)
    ota_copy = build_ota_copy(official_review_qr)
    return [
        # 11 core expressions (1:1 aligned with contracts/robot_ws_protocol.md EXPRESSIONS)
        AssetSpec("hotel_expr_neutral", "待机守候", "酒店表情", 6.0, 0.08, render_expr_neutral),
        AssetSpec("hotel_expr_smile", "礼貌微笑", "酒店表情", 4.0, 0.25, render_expr_smile),
        AssetSpec("hotel_expr_welcome", "热情迎宾", "酒店表情", 4.0, 0.22, render_expr_welcome),
        AssetSpec("hotel_expr_happy", "开心庆祝", "酒店表情", 4.0, 0.13, render_expr_happy),
        AssetSpec("hotel_expr_love", "比心祝福", "酒店表情", 4.0, 0.12, render_expr_love),
        AssetSpec("hotel_expr_celebrate", "盛典欢呼", "酒店表情", 4.0, 0.25, render_expr_celebrate),
        AssetSpec("hotel_expr_wink", "俏皮眨眼", "酒店表情", 4.0, 0.50, render_expr_wink),
        AssetSpec("hotel_expr_guiding", "引导指路", "酒店表情", 4.0, 0.25, render_expr_guiding),
        AssetSpec("hotel_expr_listening", "倾听专注", "酒店表情", 5.0, 0.26, render_expr_listening),
        AssetSpec("hotel_expr_farewell", "礼貌送别", "酒店表情", 4.0, 0.25, render_expr_farewell),
        AssetSpec("hotel_expr_apology", "安抚致歉", "酒店表情", 4.0, 0.25, render_expr_apology),
        # 1 photo countdown
        AssetSpec("hotel_photo_countdown_321", "合影倒计时 3-2-1", "活动互动", 5.0, 0.10, render_countdown_321),
        # 4 multilingual OTA QR screens
        AssetSpec("hotel_ota_qr_zh", "OTA 扫码（中文）", "评价引导", 6.0, 0.25, make_ota_renderer(ota_copy["zh"], qr_tile)),
        AssetSpec("hotel_ota_qr_en", "OTA 扫码（EN）", "评价引导", 6.0, 0.25, make_ota_renderer(ota_copy["en"], qr_tile)),
        AssetSpec("hotel_ota_qr_ja", "OTA 扫码（JA）", "评价引导", 6.0, 0.25, make_ota_renderer(ota_copy["ja"], qr_tile)),
        AssetSpec("hotel_ota_qr_ko", "OTA 扫码（KO）", "评价引导", 6.0, 0.25, make_ota_renderer(ota_copy["ko"], qr_tile)),
        # 5 short-text banners / safety
        AssetSpec("hotel_banner_welcome", "大堂迎宾主题屏", "主题横幅", 4.0, 0.25, render_banner_welcome),
        AssetSpec("hotel_banner_wedding", "婚宴喜庆主题屏", "主题横幅", 4.0, 0.12, render_banner_wedding),
        AssetSpec("hotel_banner_gala", "盛典年会主题屏", "主题横幅", 4.0, 0.25, render_banner_gala),
        AssetSpec("hotel_banner_festival", "佳节庆典主题屏", "主题横幅", 4.0, 0.25, render_banner_festival),
        AssetSpec("hotel_banner_clearance_warn", "2米净空警示屏", "安全警示", 4.0, 0.15, render_banner_clearance_warn),
    ]


# --- MP4 encoding via PyAV (libx264 High Profile, yuv420p, faststart) ---

def encode_mp4(out_path: Path, spec: AssetSpec) -> Image.Image:
    n_frames = max(1, int(round(spec.duration * FPS)))
    container = av.open(str(out_path), mode="w", format="mp4", options={"movflags": "+faststart"})
    stream = container.add_stream("libx264", rate=FPS)
    stream.width = WIDTH
    stream.height = HEIGHT
    stream.pix_fmt = "yuv420p"
    stream.time_base = Fraction(1, FPS)
    stream.options = {
        "profile": "high",
        "crf": "18",
        "preset": "medium",
        "g": "30",
        "movflags": "+faststart",
    }

    try:
        for i in range(n_frames):
            pil_img = spec.render(i / n_frames)
            frame = av.VideoFrame.from_ndarray(np.asarray(pil_img, dtype=np.uint8), format="rgb24")
            for packet in stream.encode(frame):
                container.mux(packet)
        for packet in stream.encode():
            container.mux(packet)
    finally:
        container.close()

    return spec.render(spec.preview_u)


def file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def write_description_yaml(path: Path, spec: AssetSpec, md5_hex: str) -> None:
    content = (
        f"name: {spec.name}\n"
        f"group: {spec.group}\n"
        f"total_time: {spec.duration:.3f}\n"
        "descriptions:\n"
        f"  zh_CN: {spec.label_zh}\n"
        f"  en_US: {spec.name}\n"
        "display_name:\n"
        f"  zh_CN: {spec.label_zh}\n"
        f"  en_US: {spec.name}\n"
        "tags: []\n"
        'scenes: ["normal-emoticon_list"]\n'
        "usagerights: [AimMaster, Agent]\n"
        f"md5: {md5_hex}\n"
    )
    path.write_text(content, encoding="utf-8", newline="\n")


# --- Contact sheet / preview rendering ---

def build_contact_sheet(
    items: list[tuple[str, str, Image.Image]],
    out_path: Path,
    *,
    title: str,
    subtitle: str,
    cols: int = 3,
    thumb_w: int = 560,
) -> None:
    thumb_h = int(round(thumb_w * HEIGHT / WIDTH))
    pad = 24
    label_h = 46
    header_h = 92
    rows = math.ceil(len(items) / cols)
    sheet_w = pad + cols * (thumb_w + pad)
    sheet_h = header_h + pad + rows * (thumb_h + label_h + pad)
    sheet = Image.new("RGB", (sheet_w, sheet_h), (18, 22, 26))
    draw = ImageDraw.Draw(sheet)

    draw.text((pad, 20), title, font=get_screen_font("zh", 30), fill=WHITE)
    draw.text((pad, 58), subtitle, font=get_screen_font("zh", 18), fill=MUTED)

    f_label = get_screen_font("zh", 18)
    f_id = get_screen_font("en", 14)

    for idx, (label, sub_id, frame) in enumerate(items):
        r, c = divmod(idx, cols)
        x = pad + c * (thumb_w + pad)
        y = header_h + pad + r * (thumb_h + label_h + pad)
        # Card frame
        draw.rounded_rectangle((x - 2, y - 2, x + thumb_w + 2, y + thumb_h + label_h + 2), radius=8, outline=(62, 72, 82), width=2)
        thumb = frame.resize((thumb_w, thumb_h), Image.Resampling.LANCZOS)
        sheet.paste(thumb, (x, y))
        # Subtle safe-zone ticks on preview border
        sz_l = x + int(round(thumb_w * 240 / WIDTH))
        sz_r = x + int(round(thumb_w * 1104 / WIDTH))
        draw.line([(sz_l, y + thumb_h - 4), (sz_l, y + thumb_h + 2)], fill=GOLD_SOFT, width=2)
        draw.line([(sz_r, y + thumb_h - 4), (sz_r, y + thumb_h + 2)], fill=GOLD_SOFT, width=2)
        draw.rectangle((x, y + thumb_h, x + thumb_w, y + thumb_h + label_h), fill=(26, 32, 38))
        draw.text((x + 12, y + thumb_h + 12), label, font=f_label, fill=WHITE)
        draw.text((x + thumb_w - 12, y + thumb_h + 16), sub_id, font=f_id, fill=GOLD_SOFT, anchor="ra")

    sheet.save(out_path, format="PNG")


def generate_previews(out_dir: Path, registry: list[AssetSpec], hero_frames: dict[str, Image.Image]) -> None:
    expr_items = [
        (s.label_zh, f"{s.name} ({s.duration:.0f}s)", hero_frames[s.name])
        for s in registry
        if s.name.startswith("hotel_expr_")
    ]
    expr_items.append(("合影定格 CHEESE!", "countdown_321 (t=4.4s)", render_countdown_321(0.88)))
    build_contact_sheet(
        expr_items,
        out_dir / "preview_expressions.png",
        title="A3-Ultra 头部曲面屏 · 11 款酒店动态表情 + 合影定格预览",
        subtitle="规格：1344×608 px @ 30fps · H.264 High / YUV420p · 金色短标表示中央曲面防畸变安全区 [240..1104]",
        cols=3,
        thumb_w=540,
    )

    func_items = [
        ("合影倒计时 · 3", "t=0.6s", render_countdown_321(0.12)),
        ("合影倒计时 · 2", "t=1.8s", render_countdown_321(0.36)),
        ("合影倒计时 · 1", "t=3.0s", render_countdown_321(0.60)),
    ]
    for s in registry:
        if s.name.startswith("hotel_ota_qr_") or s.name.startswith("hotel_banner_"):
            func_items.append((s.label_zh, f"{s.name} ({s.duration:.0f}s)", hero_frames[s.name]))
    build_contact_sheet(
        func_items,
        out_dir / "preview_functional.png",
        title="A3-Ultra 头部曲面屏 · 倒计时 / 四语 OTA 居中码 / 主题横幅与警示屏预览",
        subtitle="二维码 360×360px 居中 + 20px 纯白静区边框；所有主标题与关键信息收敛在安全区内",
        cols=3,
        thumb_w=540,
    )

    # Full-resolution 1344x608 hero frames for detailed review
    hero_frames["hotel_ota_qr_zh"].save(out_dir / "hero_ota_zh.png", format="PNG")
    render_countdown_321(0.10).save(out_dir / "hero_countdown_3.png", format="PNG")
    hero_frames["hotel_banner_wedding"].save(out_dir / "hero_wedding.png", format="PNG")


def parse_args() -> argparse.Namespace:
    p = argparse.ArgumentParser(description="Generate A3-Ultra hotel head-screen MP4 assets offline.")
    p.add_argument("--out", type=Path, default=DEFAULT_OUT, help="Output directory (gitignored runtime/ path).")
    p.add_argument("--only", type=str, default="", help="Comma-separated asset names to generate.")
    p.add_argument("--qr-image", type=Path, default=DEFAULT_QR, help="Square QR PNG image path.")
    p.add_argument("--official-review-qr", action="store_true", help="Label QR as direct review link only for verified hotel review codes.")
    p.add_argument("--preview-only", action="store_true", help="Render contact sheets and hero frames only (skip MP4 encoding).")
    return p.parse_args()


def main() -> int:
    args = parse_args()
    out_dir = args.out.resolve()
    out_dir.mkdir(parents=True, exist_ok=True)
    if not args.qr_image.exists():
        raise FileNotFoundError(f"QR image not found: {args.qr_image}")

    registry = build_registry(args.qr_image.resolve(), official_review_qr=args.official_review_qr)
    if args.only:
        wanted = {x.strip() for x in args.only.split(",") if x.strip()}
        selected = [s for s in registry if s.name in wanted]
        if not selected:
            raise SystemExit(f"No matching assets for --only={args.only!r}")
    else:
        selected = registry

    hero_frames: dict[str, Image.Image] = {}
    manifest_items: list[dict[str, object]] = []

    for spec in selected:
        if args.preview_only:
            hero = spec.render(spec.preview_u)
            hero_frames[spec.name] = hero
            print(f"[preview] {spec.name} ({spec.label_zh})")
            continue
        asset_dir = out_dir / spec.name
        asset_dir.mkdir(parents=True, exist_ok=True)
        mp4_path = asset_dir / "emoticon.mp4"
        cover_path = asset_dir / "cover.png"
        yaml_path = asset_dir / "description.yaml"

        hero = encode_mp4(mp4_path, spec)
        hero_frames[spec.name] = hero
        hero.resize(COVER_SIZE, Image.Resampling.LANCZOS).save(cover_path, format="PNG")
        md5_hex = file_md5(mp4_path)
        write_description_yaml(yaml_path, spec, md5_hex)
        size_bytes = mp4_path.stat().st_size
        manifest_items.append({
            "name": spec.name,
            "label_zh": spec.label_zh,
            "group": spec.group,
            "duration_sec": spec.duration,
            "width": WIDTH,
            "height": HEIGHT,
            "fps": FPS,
            "codec": "h264",
            "profile": "high",
            "pix_fmt": "yuv420p",
            "md5": md5_hex,
            "size_bytes": size_bytes,
            "official_review_qr": bool(args.official_review_qr) if spec.name.startswith("hotel_ota_qr_") else None,
        })
        print(f"[ok] {spec.name}: {size_bytes // 1024} KB, md5={md5_hex}")

    # Generate previews whenever we have the full set (or preview-only full set)
    if len(selected) == len(registry):
        generate_previews(out_dir, registry, hero_frames)
        print(f"[preview] wrote contact sheets and hero frames in {out_dir}")

    if not args.preview_only:
        manifest = {
            "spec": "a3u_head_screen_v1",
            "resolution": f"{WIDTH}x{HEIGHT}",
            "fps": FPS,
            "codec": "h264_high_yuv420p",
            "official_review_qr": bool(args.official_review_qr),
            "count": len(manifest_items),
            "items": manifest_items,
        }
        (out_dir / "manifest.json").write_text(
            json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
            newline="\n",
        )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
