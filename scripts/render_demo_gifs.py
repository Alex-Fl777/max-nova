#!/usr/bin/env python3
"""Generate crisp animated GIF demos of the 25x16 white LED matrix and 24-LED RGB ring.

Usage:
  python3 scripts/render_demo_gifs.py [output_dir]

Outputs (default: docs/demo/):
  - matrix_snow.gif       : Falling snowflakes on 25x16 matrix
  - matrix_tree.gif       : Animated Christmas tree with twinkling garlands
  - matrix_fire.gif       : Fireplace flames & rising embers
  - matrix_clock_snow.gif : Clock + falling snow
  - matrix_rain.gif       : Digital "Matrix" falling streams (music visualizer)
  - matrix_stars.gif      : Twinkling stars (music visualizer)
  - matrix_pulse.gif      : Radial pulse waves (music visualizer)
  - ring_showcase.gif     : 24-LED RGB ring modes (Rainbow / Flow / Fire / Sunrise)
"""

from __future__ import annotations

import math
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont

W, H = 25, 16
DOT_PITCH = 14
DOT_RADIUS = 5
PAD = 18
BG = (10, 14, 22)
LED_OFF = (22, 28, 38)

DIGITS = {
    "0": ["111", "101", "101", "101", "111"],
    "1": ["010", "110", "010", "010", "111"],
    "2": ["111", "001", "111", "100", "111"],
    "3": ["111", "001", "111", "001", "111"],
    "4": ["101", "101", "111", "001", "001"],
    "5": ["111", "100", "111", "001", "111"],
    "6": ["111", "100", "111", "101", "111"],
    "7": ["111", "001", "001", "001", "001"],
    "8": ["111", "101", "111", "101", "111"],
    "9": ["111", "101", "111", "001", "111"],
    ":": ["0", "1", "0", "1", "0"],
}


def render_matrix_frame(buf: list[list[float]], label: str = "") -> Image.Image:
    img_w = W * DOT_PITCH + PAD * 2
    img_h = H * DOT_PITCH + PAD * 2 + (24 if label else 0)
    im = Image.new("RGB", (img_w, img_h), BG)
    dr = ImageDraw.Draw(im)
    # Subtle rounded bezel
    dr.rounded_rectangle(
        [PAD - 10, PAD - 10, PAD + W * DOT_PITCH + 10, PAD + H * DOT_PITCH + 10],
        radius=12,
        fill=(6, 9, 14),
        outline=(34, 45, 64),
        width=2,
    )
    for y in range(H):
        for x in range(W):
            v = max(0.0, min(1.0, buf[y][x]))
            cx = PAD + x * DOT_PITCH + DOT_PITCH // 2
            cy = PAD + y * DOT_PITCH + DOT_PITCH // 2
            if v < 0.03:
                col = LED_OFF
            else:
                # Soft warm-white LED glow
                c = int(35 + 220 * (v ** 0.85))
                col = (c, min(255, int(c * 0.99)), min(255, int(c * 0.96)))
                if v > 0.35:
                    g = int(45 * v)
                    dr.ellipse(
                        [cx - DOT_RADIUS - 2, cy - DOT_RADIUS - 2, cx + DOT_RADIUS + 2, cy + DOT_RADIUS + 2],
                        fill=(g, g, int(g * 0.95)),
                    )
            dr.ellipse([cx - DOT_RADIUS, cy - DOT_RADIUS, cx + DOT_RADIUS, cy + DOT_RADIUS], fill=col)
    if label:
        try:
            font = ImageFont.truetype("arial.ttf", 14)
        except Exception:
            font = ImageFont.load_default()
        dr.text((PAD, PAD + H * DOT_PITCH + 14), label, fill=(140, 160, 190), font=font)
    return im


def empty_buf() -> list[list[float]]:
    return [[0.0] * W for _ in range(H)]


def put(buf: list[list[float]], x: int, y: int, v: float) -> None:
    if 0 <= x < W and 0 <= y < H:
        buf[y][x] = max(buf[y][x], max(0.0, min(1.0, v)))


def draw_snow(buf: list[list[float]], fi: int, max_h: int = 16) -> None:
    """Weather-style '+' cross snowflakes + soft specks (exact match to idle_ui.rs)."""
    step = fi // 2
    for i in range(3):
        sway = ((step + i) % 3) - 1
        sx = (4 + i * 8 + sway) % W
        sy = 1 + ((step + i * 4) % max(1, max_h - 2))
        put(buf, sx, sy, 0.92)
        put(buf, sx - 1, sy, 0.43); put(buf, sx + 1, sy, 0.43)
        put(buf, sx, sy - 1, 0.43); put(buf, sx, sy + 1, 0.43)
    for i in range(4):
        sx = (1 + i * 6 + (step % 2)) % W
        sy = (step + i * 3 + 2) % max_h
        put(buf, sx, sy, 0.43)


def draw_clock(buf: list[list[float]], hm: str, ox: int = 3, oy: int = 5) -> None:
    cx = ox
    for ch in hm:
        g = DIGITS.get(ch)
        if not g:
            continue
        for r, row in enumerate(g):
            for c, bit in enumerate(row):
                if bit == "1":
                    put(buf, cx + c, oy + r, 1.0)
        cx += len(g[0]) + 1


def make_preset_gif(out: Path, name: str, label: str, n_frames: int = 24, duration_ms: int = 110) -> None:
    frames: list[Image.Image] = []
    for fi in range(n_frames):
        buf = empty_buf()
        if name == "snow":
            draw_snow(buf, fi)
        elif name == "clock_snow":
            draw_snow(buf, fi, max_h=13)
            drift = [1,1,1,2,2,2,2,1,2,2,2,2,2,2,2,1,2,2,2,2,2,1,1,1,1]
            for x in range(W):
                for h in range(drift[x]):
                    put(buf, x, 15 - h, 0.62 if h == drift[x] - 1 else 0.36)
            draw_clock(buf, "21:45", ox=4, oy=5)
        elif name == "tree":
            for y in range(2, 13):
                hw = int((y - 1) * 0.68)
                for x in range(12 - hw, 13 + hw):
                    edge = x == 12 - hw or x == 12 + hw or y == 12
                    put(buf, x, y, 0.45 if edge else 0.16)
            star_b = 1.0 if (fi % 4 < 2) else 0.66
            put(buf, 12, 0, star_b); put(buf, 11, 1, star_b * 0.7); put(buf, 12, 1, 1.0); put(buf, 13, 1, star_b * 0.7)
            put(buf, 12, 13, 0.43); put(buf, 11, 14, 0.38); put(buf, 12, 14, 0.5); put(buf, 13, 14, 0.38)
            bulbs = [
                (12,4,0),(10,6,1),(13,6,2),(15,7,0),(9,8,2),(11,8,3),(14,8,1),
                (8,10,0),(10,10,2),(12,10,1),(15,10,3),(17,10,0),(9,12,1),(13,12,2),(16,12,3),
            ]
            for gx, gy, ph in bulbs:
                put(buf, gx, gy, 1.0 if ((fi + ph * 2) % 6) < 2 else 0.22)
        elif name == "fire":
            ph = (fi / n_frames) * math.tau
            for x in range(3, 22):
                put(buf, x, 2, 0.40); put(buf, x, 15, 0.52)
            for y in range(2, 16):
                put(buf, 3, y, 0.40); put(buf, 4, y, 0.25); put(buf, 20, y, 0.25); put(buf, 21, y, 0.40)
            for x in range(6, 19):
                wave = math.sin(x * 0.75 + ph * 2) * 1.6 + math.cos(x * 0.45 - ph) * 1.2
                arch = 1.0 - abs(x - 12) / 7.2
                h = max(2.0, min(9.5, 4.5 + wave + arch * 3.5))
                for y in range(14, max(4, int(14 - h) - 1), -1):
                    rel = (14 - y) / h
                    put(buf, x, y, (1.0 - rel * 0.68) * 0.96)
            for sx, offset in [(9, 0), (12, 8), (15, 16)]:
                age = (fi + offset) % n_frames
                progress = age / n_frames
                ey = round(11 - progress * 8)
                ex = sx + round(math.sin(progress * math.tau) * 0.8)
                if 3 <= ey <= 11 and progress < 0.85:
                    put(buf, ex, ey, 1.0)
        elif name == "rain":
            for x in range(W):
                speed = 1 + (x * 7) % 3
                head = (fi * speed + x * 5) % (H + 8)
                for trail in range(6):
                    y = head - trail
                    if 0 <= y < H:
                        put(buf, x, y, (1.0 - trail / 6.0) * (1.0 if trail == 0 else 0.65))
        elif name == "stars":
            for s in range(28):
                sx = (s * 11 + 3) % W
                sy = (s * 7 + 5) % H
                tw = 0.5 + 0.5 * math.sin(fi * 0.55 + s * 1.7)
                put(buf, sx, sy, tw ** 1.6)
        elif name == "pulse":
            r_wave = (fi * 0.9) % 14.0
            for y in range(H):
                for x in range(W):
                    d = math.hypot((x - 12.0) * 0.9, y - 7.5)
                    diff = abs(d - r_wave)
                    if diff < 2.2:
                        put(buf, x, y, 1.0 - diff / 2.2)
        elif name == "clock_sun":
            # Exact idle_ui.rs layout: sun corona in top sky (y=0..7), clock at row y=9
            draw_clock(buf, "12:30", ox=4, oy=9)
            scx, scy = 12, 3
            for y in range(scy - 1, scy + 2):
                for x in range(scx - 1, scx + 2):
                    put(buf, x, y, 0.98)
            rays = [(0,-3),(2,-2),(3,0),(2,2),(0,3),(-2,2),(-3,0),(-2,-2)]
            active = (fi // 2) % 8
            for idx, (dx, dy) in enumerate(rays):
                d = (idx - active) % 8
                lvl = 0.98 if d == 0 else (0.61 if d in (1, 7) else 0.22)
                put(buf, scx + dx, scy + dy, lvl)
        elif name == "clock_moon":
            # Exact idle_ui.rs layout: clock at row y=9, cycling all 3 night variants:
            # 0=crescent (opening right), 1=full moon, 2=crescent + small cloud
            draw_clock(buf, "23:15", ox=4, oy=9)
            variant = (fi * 3) // n_frames
            mx = 10
            # Twinkling stars
            for sx, sy, ph in [(2, 6, 0), (11, 2, 3), (22, 6, 5), (5, 2, fi), (19, 3, fi + 6)]:
                tw = 0.25 if ph in (0, 3, 5) else (0.4 + 0.6 * (0.5 + 0.5 * math.sin(ph * 0.6)))
                put(buf, sx, sy, tw)
            if variant == 1:
                # Full moon
                for y in range(2, 5):
                    for x in range(mx + 1, mx + 4):
                        put(buf, x, y, 0.58)
                for px, py, pv in [(mx+1,1,0.4),(mx+2,1,0.58),(mx+3,1,0.4),(mx+1,5,0.4),(mx+2,5,0.58),(mx+3,5,0.4),(mx,2,0.4),(mx,3,0.58),(mx,4,0.4),(mx+4,2,0.4),(mx+4,3,0.58),(mx+4,4,0.4)]:
                    put(buf, px, py, pv)
            else:
                # Crescent moon (exact idle_ui.rs: spine on left mx, opening right)
                for px, py, pv in [(mx+1,1,0.58),(mx+2,1,0.58),(mx+3,1,0.29),(mx,2,0.58),(mx+1,2,0.58),(mx,3,0.58),(mx,4,0.58),(mx,5,0.58),(mx+1,5,0.58),(mx+1,6,0.58),(mx+2,6,0.58),(mx+3,6,0.29)]:
                    put(buf, px, py, pv)
            if variant == 2:
                # Small drifting cloud
                cx = 16 + ((fi // 3) % 4)
                for dx in range(-3, 4): put(buf, cx + dx, 6, 0.42)
                for dx in range(-2, 3): put(buf, cx + dx, 5, 0.42)
                put(buf, cx, 4, 0.42)
        elif name == "weather_cycle":
            # Cycle: room temp (+23°) -> outdoor rain (-1°) -> outdoor snow (-4°)
            phase = (fi * 3) // n_frames
            if phase == 0:
                # Heart icon + +23°
                heart = [(2,5),(3,5),(5,5),(6,5),(1,6),(2,6),(3,6),(4,6),(5,6),(6,6),(7,6),(2,7),(3,7),(4,7),(5,7),(6,7),(3,8),(4,8),(5,8),(4,9)]
                for hx, hy in heart:
                    put(buf, hx, hy, 0.92)
                draw_clock(buf, "23", ox=11, oy=5)
                put(buf, 20, 5, 0.9); put(buf, 21, 5, 0.9); put(buf, 20, 6, 0.9); put(buf, 21, 6, 0.9)
            elif phase == 1:
                # Cloud + rain + 1°
                for x in range(2, 8): put(buf, x, 6, 0.85)
                for x in range(1, 9): put(buf, x, 7, 0.78)
                for r in range(3):
                    put(buf, 2 + r * 2, 9 + ((fi + r) % 4), 0.75)
                draw_clock(buf, "14", ox=11, oy=5)
                put(buf, 20, 5, 0.9); put(buf, 21, 5, 0.9); put(buf, 20, 6, 0.9); put(buf, 21, 6, 0.9)
            else:
                # Snow cloud + -4°
                for x in range(2, 8): put(buf, x, 5, 0.9)
                for x in range(1, 9): put(buf, x, 6, 0.82)
                for r in range(4):
                    put(buf, 1 + r * 2, 8 + ((fi + r * 2) % 5), 0.8)
                put(buf, 10, 7, 0.95); put(buf, 11, 7, 0.95)
                draw_clock(buf, "4", ox=13, oy=5)
                put(buf, 18, 5, 0.9); put(buf, 19, 5, 0.9); put(buf, 18, 6, 0.9); put(buf, 19, 6, 0.9)
        elif name == "viz_bars":
            for x in range(0, W, 2):
                h = int(2 + 12 * (0.5 + 0.5 * math.sin(fi * 0.55 + x * 0.45)) * (0.7 + 0.3 * math.cos(fi * 0.3 - x * 0.25)))
                for y in range(H - 1, max(-1, H - 1 - h), -1):
                    put(buf, x, y, 0.55 + 0.45 * ((H - y) / max(1, h)))
                    if x + 1 < W:
                        put(buf, x + 1, y, 0.4 + 0.4 * ((H - y) / max(1, h)))
        elif name == "viz_wave":
            for x in range(W):
                amp = 2.0 + 4.8 * (0.5 + 0.5 * math.sin(fi * 0.35 + x * 0.2))
                cy = 7.5 + math.sin(x * 0.45 + fi * 0.6) * amp
                for y in range(H):
                    d = abs(y - cy)
                    if d < 1.8:
                        put(buf, x, y, 1.0 - d / 1.8)
        frames.append(render_matrix_frame(buf, label))
    frames[0].save(out, save_all=True, append_images=frames[1:], duration=duration_ms, loop=0, optimize=True)


def hsv_to_rgb(h: float, s: float, v: float) -> tuple[int, int, int]:
    h = h % 1.0
    i = int(h * 6.0)
    f = h * 6.0 - i
    p = v * (1.0 - s)
    q = v * (1.0 - f * s)
    t = v * (1.0 - (1.0 - f) * s)
    r, g, b = [(v, t, p), (q, v, p), (p, v, t), (p, q, v), (t, p, v), (v, p, q)][i % 6]
    return int(r * 255), int(g * 255), int(b * 255)


def make_ring_gif(out: Path, n_frames: int = 48, duration_ms: int = 80) -> None:
    size = 280
    cx, cy = size // 2, size // 2 - 8
    radius = 96
    leds = 24
    try:
        font = ImageFont.truetype("arial.ttf", 14)
    except Exception:
        font = ImageFont.load_default()
    modes = ["Радуга (rainbow)", "Перелив (flow)", "Огонь (fire)", "Рассвет (sunrise)"]
    frames: list[Image.Image] = []
    for fi in range(n_frames):
        mode_idx = (fi * len(modes)) // n_frames
        local_t = (fi % (n_frames // len(modes))) / max(1, (n_frames // len(modes)) - 1)
        im = Image.new("RGB", (size, size), BG)
        dr = ImageDraw.Draw(im)
        dr.ellipse([cx - radius - 20, cy - radius - 20, cx + radius + 20, cy + radius + 20], fill=(7, 10, 16), outline=(34, 45, 64), width=2)
        dr.ellipse([cx - radius + 22, cy - radius + 22, cx + radius - 22, cy + radius - 22], fill=BG)
        for i in range(leds):
            ang = (i / leds) * math.tau - math.pi / 2
            lx = cx + math.cos(ang) * radius
            ly = cy + math.sin(ang) * radius
            if mode_idx == 0:
                col = hsv_to_rgb(i / leds + fi * 0.04, 0.9, 1.0)
            elif mode_idx == 1:
                col = hsv_to_rgb(0.56 + 0.14 * math.sin(ang * 2 + fi * 0.28), 0.85, 0.95)
            elif mode_idx == 2:
                flick = 0.5 + 0.5 * math.sin(fi * 0.9 + i * 1.9)
                col = (int(220 + 35 * flick), int(45 + 95 * flick), int(10 * flick))
            else:
                t = local_t
                col = (int(255 * (0.15 + 0.85 * t)), int(185 * t), int(125 * t * t))
            glow = tuple(int(c * 0.28) for c in col)
            dr.ellipse([lx - 13, ly - 13, lx + 13, ly + 13], fill=glow)
            dr.ellipse([lx - 8, ly - 8, lx + 8, ly + 8], fill=col)
        dr.text((22, size - 26), modes[mode_idx], fill=(160, 180, 210), font=font)
        frames.append(im)
    frames[0].save(out, save_all=True, append_images=frames[1:], duration=duration_ms, loop=0, optimize=True)


def main() -> None:
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path("docs/demo")
    out_dir.mkdir(parents=True, exist_ok=True)
    presets = [
        ("matrix_clock_sun.gif", "clock_sun", "25x16: Часы (день + солнце)"),
        ("matrix_clock_moon.gif", "clock_moon", "25x16: Часы (ночь: 3 варианта)"),
        ("matrix_weather_cycle.gif", "weather_cycle", "25x16: Цикл погоды и дома"),
        ("matrix_viz_bars.gif", "viz_bars", "25x16: Столб. (bars)"),
        ("matrix_viz_wave.gif", "viz_wave", "25x16: Волна (waveCenter)"),
        ("matrix_snow.gif", "snow", "25x16: Снежинки"),
        ("matrix_tree.gif", "tree", "25x16: Ёлка"),
        ("matrix_fire.gif", "fire", "25x16: Камин"),
        ("matrix_clock_snow.gif", "clock_snow", "25x16: Часы + снег"),
        ("matrix_pulse.gif", "pulse", "25x16: Визуализация «Пульс»"),
    ]
    for fname, mode, label in presets:
        p = out_dir / fname
        make_preset_gif(p, mode, label)
        print(f"Generated {p} ({p.stat().st_size // 1024} KB)")
    rp = out_dir / "ring_showcase.gif"
    make_ring_gif(rp)
    print(f"Generated {rp} ({rp.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
