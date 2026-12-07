"""render_series.py - script.json (series_gen.py) -> output.mp4

Look (reference video jaisa): dark flat 2D, phone message close-ups with red circle + pointing hand, pale blob hero (YOU),
glowing eyes in the dark, door light crack, live clock top-left, word-by-word captions, A/B poll ending.
Sab kuch code se draw hota hai (koi image API nahi) -> har part mein characters/background same rehte hain, render tez hai.

PREVIEW=1 python render_series.py   -> preview.png (har scene ka ek frame, bina voice/video; test ke liye)
VOICE_ENGINE=fake python render_series.py   -> offline test (bina Kokoro/internet)
"""
import faulthandler
import json
import math
import multiprocessing as mp
import os
import subprocess
import sys
import tempfile
import time
import zlib

import cv2
import numpy as np
from PIL import Image, ImageDraw, ImageFont

import music
import voice

HERE = os.path.dirname(os.path.abspath(__file__))
W, H, FPS = 1080, 1920, 30
MAX_SEC = float(os.environ.get("SERIES_MAX_SEC", "170"))
END_HOLD = 2.2                                              # aakhri scene (poll/end) voice ke baad itni der ruke
YELLOW, RED, GREEN = (255, 214, 40), (232, 44, 44), (46, 190, 90)
BOLD = [os.path.join(HERE, "fonts", "Poppins-Bold.ttf"), "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf", "DejaVuSans-Bold.ttf"]
REG = ["/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf", "DejaVuSans.ttf", os.path.join(HERE, "fonts", "Poppins-Bold.ttf")]
_F = {}


def fnt(sz, bold=True):
    key = (int(sz), bold)
    if key not in _F:
        for p in (BOLD if bold else REG):
            try:
                _F[key] = ImageFont.truetype(p, int(sz))
                break
            except Exception:
                pass
        else:
            _F[key] = ImageFont.load_default()
    return _F[key]


class Cv:
    """Supersampled RGBA canvas: coordinates logical pixels mein, out() logical size wapas deta hai."""

    def __init__(s, w, h, ss=2):
        s.w, s.h, s.ss = int(w), int(h), ss
        s.im = Image.new("RGBA", (s.w * ss, s.h * ss), (0, 0, 0, 0))
        s.d = ImageDraw.Draw(s.im)

    def _b(s, b):
        return [v * s.ss for v in b]

    def ell(s, b, fill=None, outline=None, width=1):
        s.d.ellipse(s._b(b), fill=fill, outline=outline, width=int(width * s.ss))

    def rr(s, b, r, fill=None, outline=None, width=1):
        s.d.rounded_rectangle(s._b(b), radius=r * s.ss, fill=fill, outline=outline, width=int(width * s.ss))

    def poly(s, pts, fill):
        s.d.polygon([(x * s.ss, y * s.ss) for x, y in pts], fill=fill)

    def line(s, pts, fill, width):
        s.d.line([(x * s.ss, y * s.ss) for x, y in pts], fill=fill, width=int(width * s.ss), joint="curve")
        r = width * s.ss / 2
        for x, y in (pts[0], pts[-1]):
            s.d.ellipse([x * s.ss - r, y * s.ss - r, x * s.ss + r, y * s.ss + r], fill=fill)

    def arc(s, b, a0, a1, fill, width):
        s.d.arc(s._b(b), a0, a1, fill=fill, width=int(width * s.ss))

    def text(s, xy, t, size, fill, bold=True, anchor="la", stroke=0, stroke_fill=(0, 0, 0, 255)):
        s.d.text((xy[0] * s.ss, xy[1] * s.ss), t, font=fnt(size * s.ss, bold), fill=fill, anchor=anchor, stroke_width=int(stroke * s.ss), stroke_fill=stroke_fill)

    def out(s):
        im = s.im.resize((s.w, s.h), Image.LANCZOS) if s.ss > 1 else s.im
        return np.array(im)


def paste(dst, spr, x, y, alpha=1.0):
    """RGBA sprite (numpy) ko dst (RGB) par (x, y) top-left se alpha-blend."""
    h, w = spr.shape[:2]
    x0, y0 = int(round(x)), int(round(y))
    dx0, dy0, dx1, dy1 = max(x0, 0), max(y0, 0), min(x0 + w, W), min(y0 + h, H)
    if dx1 <= dx0 or dy1 <= dy0 or alpha <= 0:
        return
    s = spr[dy0 - y0:dy1 - y0, dx0 - x0:dx1 - x0]
    a = s[..., 3:4].astype(np.float32) * (alpha / 255.0)
    reg = dst[dy0:dy1, dx0:dx1].astype(np.float32)
    dst[dy0:dy1, dx0:dx1] = (reg * (1 - a) + s[..., :3].astype(np.float32) * a).astype(np.uint8)


# ================================================================== backgrounds (dark, flat, moody)
def _grad(a, y0, y1, c0, c1):
    y0, y1 = int(y0), int(y1)
    t = np.linspace(0, 1, max(1, y1 - y0))[:, None, None]
    a[y0:y1] = (np.array(c0, np.float32)[None, None] * (1 - t) + np.array(c1, np.float32)[None, None] * t).astype(np.uint8)


def _glow(a, cx, cy, r, color, k=1.0):
    y0, y1, x0, x1 = max(0, int(cy - r)), min(H, int(cy + r)), max(0, int(cx - r)), min(W, int(cx + r))
    if y1 <= y0 or x1 <= x0:
        return
    yy, xx = np.mgrid[y0:y1, x0:x1]
    f = np.clip(1 - np.sqrt((xx - cx) ** 2 + (yy - cy) ** 2) / r, 0, 1) ** 2 * k
    a[y0:y1, x0:x1] = np.clip(a[y0:y1, x0:x1].astype(np.float32) + f[..., None] * np.array(color, np.float32), 0, 255).astype(np.uint8)


def _new(c0=(10, 12, 24), c1=None):
    a = np.zeros((H, W, 3), np.uint8)
    _grad(a, 0, H, c0, c1 or c0)
    im = Image.fromarray(a)
    return im, ImageDraw.Draw(im)


def _fin(im, glows=(), blur=1.3):
    a = np.array(im)
    for g in glows:
        _glow(a, *g)
    return cv2.GaussianBlur(a, (0, 0), blur)


def bg_bedroom():
    im, d = _new((14, 18, 40), (24, 30, 58))
    d.rectangle([0, 0.60 * H, W, H], fill=(24, 20, 28))
    d.rectangle([0, 0.595 * H, W, 0.612 * H], fill=(38, 42, 74))
    d.rectangle([0.54 * W, 0.10 * H, 0.88 * W, 0.31 * H], fill=(36, 42, 74))
    d.rectangle([0.56 * W, 0.115 * H, 0.86 * W, 0.295 * H], fill=(24, 44, 96))
    d.line([0.71 * W, 0.115 * H, 0.71 * W, 0.295 * H], fill=(36, 42, 74), width=10)
    d.line([0.56 * W, 0.205 * H, 0.86 * W, 0.205 * H], fill=(36, 42, 74), width=10)
    d.ellipse([0.62 * W - 34, 0.15 * H - 34, 0.62 * W + 34, 0.15 * H + 34], fill=(226, 230, 244))
    d.polygon([(0.56 * W, 0.295 * H), (0.86 * W, 0.295 * H), (0.98 * W, 0.60 * H), (0.40 * W, 0.60 * H)], fill=(20, 26, 50))      # moon light on wall
    d.rounded_rectangle([0.06 * W, 0.40 * H, 0.94 * W, 0.56 * H], 30, fill=(54, 38, 46))
    d.rounded_rectangle([0.08 * W, 0.50 * H, 0.92 * W, 0.66 * H], 40, fill=(46, 72, 142))
    d.rounded_rectangle([0.08 * W, 0.50 * H, 0.92 * W, 0.53 * H], 22, fill=(68, 102, 184))
    for x in (0.38, 0.55, 0.72):
        d.line([x * W, 0.54 * H, (x + 0.03) * W, 0.64 * H], fill=(38, 60, 120), width=6)
    d.rounded_rectangle([0.10 * W, 0.452 * H, 0.38 * W, 0.53 * H], 36, fill=(196, 203, 224))
    d.rectangle([0.08 * W, 0.66 * H, 0.92 * W, 0.735 * H], fill=(3, 3, 7))
    d.rectangle([0.08 * W, 0.66 * H, 0.105 * W, 0.76 * H], fill=(54, 38, 46))
    d.rectangle([0.895 * W, 0.66 * H, 0.92 * W, 0.76 * H], fill=(54, 38, 46))
    return _fin(im, [(0.62 * W, 0.15 * H, 560, (36, 48, 92), 0.9)])


def bg_hallway():
    im, d = _new((10, 11, 20))
    x0, x1, y0, y1 = 0.30 * W, 0.70 * W, 0.30 * H, 0.58 * H
    d.polygon([(0, 0), (W, 0), (x1, y0), (x0, y0)], fill=(16, 18, 34))
    d.polygon([(0, 0), (x0, y0), (x0, y1), (0, 0.97 * H)], fill=(30, 32, 56))
    d.polygon([(W, 0), (x1, y0), (x1, y1), (W, 0.97 * H)], fill=(24, 26, 46))
    d.polygon([(0, 0.97 * H), (x0, y1), (x1, y1), (W, 0.97 * H)], fill=(36, 27, 32))
    d.rectangle([x0, y0, x1, y1], fill=(14, 15, 28))
    d.rectangle([0.44 * W, 0.35 * H, 0.56 * W, y1], fill=(6, 6, 10))
    d.rectangle([0.44 * W, y1 - 7, 0.56 * W, y1], fill=(255, 200, 120))
    d.polygon([(0.04 * W, 0.20 * H), (0.22 * W, 0.30 * H), (0.22 * W, 0.55 * H), (0.04 * W, 0.74 * H)], fill=(44, 32, 38))
    d.polygon([(0.96 * W, 0.20 * H), (0.78 * W, 0.30 * H), (0.78 * W, 0.55 * H), (0.96 * W, 0.74 * H)], fill=(38, 28, 34))
    return _fin(im, [(0.5 * W, y1, 300, (120, 80, 30), 0.8)])


def bg_door():
    im, d = _new((16, 18, 34))
    d.rectangle([0, 0.88 * H, W, H], fill=(20, 16, 20))
    d.rectangle([0.14 * W, 0.08 * H, 0.86 * W, 0.87 * H], fill=(40, 30, 40))
    d.rectangle([0.17 * W, 0.10 * H, 0.83 * W, 0.865 * H], fill=(68, 48, 42))
    for (a, b, c, e) in ((0.23, 0.14, 0.77, 0.46), (0.23, 0.50, 0.77, 0.82)):
        d.rectangle([a * W, b * H, c * W, e * H], fill=(56, 38, 34), outline=(44, 30, 28), width=8)
    d.ellipse([0.72 * W - 28, 0.50 * H - 28, 0.72 * W + 28, 0.50 * H + 28], fill=(206, 184, 120))
    d.rectangle([0.17 * W, 0.862 * H, 0.83 * W, 0.882 * H], fill=(255, 214, 140))
    return _fin(im, [(0.5 * W, 0.875 * H, 520, (150, 100, 40), 0.9)])


def bg_bathroom():
    im, d = _new((52, 70, 84), (36, 50, 62))
    for x in range(0, W, 90):
        d.line([x, 0, x, 0.72 * H], fill=(34, 48, 58), width=3)
    for y in range(0, int(0.72 * H), 90):
        d.line([0, y, W, y], fill=(34, 48, 58), width=3)
    d.rectangle([0, 0.72 * H, W, H], fill=(20, 24, 32))
    d.rounded_rectangle([0.16 * W, 0.10 * H, 0.84 * W, 0.46 * H], 24, fill=(150, 160, 170))
    d.rounded_rectangle([0.19 * W, 0.12 * H, 0.81 * W, 0.44 * H], 16, fill=(70, 90, 112))
    d.rounded_rectangle([0.22 * W, 0.52 * H, 0.78 * W, 0.60 * H], 40, fill=(190, 200, 210))
    d.rectangle([0.48 * W, 0.47 * H, 0.52 * W, 0.52 * H], fill=(160, 170, 180))
    a = np.array(im)
    a = (a * 0.55).astype(np.uint8)
    return _fin(Image.fromarray(a), [(0.5 * W, 0.05 * H, 700, (60, 90, 120), 0.8)])


def bg_kitchen():
    im, d = _new((22, 24, 40))
    d.rectangle([0, 0.66 * H, W, H], fill=(28, 24, 28))
    d.rectangle([0, 0.50 * H, 0.55 * W, 0.66 * H], fill=(42, 38, 50))
    d.rectangle([0, 0.47 * H, 0.55 * W, 0.50 * H], fill=(88, 84, 98))
    d.rectangle([0.03 * W, 0.12 * H, 0.50 * W, 0.30 * H], fill=(40, 36, 48), outline=(30, 28, 38), width=6)
    d.rounded_rectangle([0.62 * W, 0.14 * H, 0.95 * W, 0.66 * H], 20, fill=(112, 122, 140))
    d.line([0.62 * W, 0.34 * H, 0.95 * W, 0.34 * H], fill=(70, 78, 92), width=6)
    d.rectangle([0.64 * W, 0.20 * H, 0.655 * W, 0.30 * H], fill=(60, 66, 80))
    return _fin(im, [(0.62 * W, 0.40 * H, 520, (110, 150, 190), 0.9)])


def bg_stairs():
    im, d = _new((8, 8, 14))
    for i in range(9):
        t = i / 8
        y = 0.30 * H + (t ** 1.6) * 0.62 * H
        hh = 0.03 * H + t * 0.06 * H
        w = 0.34 * W + t * 0.66 * W
        d.rectangle([(W - w) / 2, y, (W + w) / 2, y + hh], fill=(58, 44, 48) if i % 2 else (50, 38, 42))
        d.rectangle([(W - w) / 2, y + hh, (W + w) / 2, y + hh * 1.5], fill=(26, 20, 24))
    d.polygon([(0, 0.20 * H), (0.30 * W, 0.28 * H), (0.30 * W, 0.34 * H), (0, 0.30 * H)], fill=(34, 36, 60))
    d.rectangle([0.34 * W, 0.12 * H, 0.66 * W, 0.30 * H], fill=(3, 3, 6))
    return _fin(im, [(0.5 * W, 0.20 * H, 360, (30, 30, 60), 0.6)])


def bg_street():
    im, d = _new((6, 8, 20), (26, 30, 62))
    d.ellipse([0.78 * W - 40, 0.10 * H - 40, 0.78 * W + 40, 0.10 * H + 40], fill=(220, 224, 240))
    for x, wd, top in ((0.00, 0.30, 0.34), (0.30, 0.26, 0.40), (0.56, 0.24, 0.30), (0.80, 0.24, 0.38)):
        d.rectangle([x * W, top * H, (x + wd) * W, 0.70 * H], fill=(14, 16, 30))
        for wx in (0.2, 0.6):
            for wy in (0.15, 0.5):
                lit = (int(x * 10 + wx * 10 + wy * 7) % 3 == 0)
                d.rectangle([(x + wd * wx) * W, (top + (0.70 - top) * wy) * H, (x + wd * wx + 0.05) * W, (top + (0.70 - top) * wy + 0.05) * H], fill=(250, 210, 120) if lit else (20, 24, 44))
    d.rectangle([0, 0.70 * H, W, H], fill=(22, 22, 30))
    d.rectangle([0, 0.70 * H, W, 0.73 * H], fill=(50, 50, 62))
    d.rectangle([0.18 * W, 0.28 * H, 0.195 * W, 0.72 * H], fill=(30, 30, 40))
    return _fin(im, [(0.19 * W, 0.28 * H, 380, (200, 150, 70), 0.9)])


def bg_under_bed():
    im, d = _new((18, 22, 44))
    d.rectangle([0, 0.40 * H, W, 0.52 * H], fill=(46, 68, 138))
    d.rectangle([0, 0.50 * H, W, 0.52 * H], fill=(70, 100, 180))
    d.rectangle([0.04 * W, 0.52 * H, 0.96 * W, 0.80 * H], fill=(3, 3, 6))
    d.rectangle([0, 0.80 * H, W, H], fill=(42, 30, 34))
    for y in range(int(0.80 * H), H, 70):
        d.line([0, y, W, y], fill=(30, 22, 26), width=4)
    return _fin(im)


def bg_living():
    im, d = _new((20, 22, 42))
    d.rectangle([0, 0.62 * H, W, H], fill=(28, 22, 26))
    d.rectangle([0.18 * W, 0.12 * H, 0.82 * W, 0.32 * H], fill=(8, 8, 12))
    d.rectangle([0.20 * W, 0.135 * H, 0.80 * W, 0.305 * H], fill=(38, 66, 112))
    d.rounded_rectangle([0.06 * W, 0.46 * H, 0.94 * W, 0.64 * H], 40, fill=(72, 52, 74))
    d.rounded_rectangle([0.06 * W, 0.38 * H, 0.94 * W, 0.52 * H], 40, fill=(88, 62, 90))
    d.rounded_rectangle([0.12 * W, 0.50 * H, 0.50 * W, 0.60 * H], 24, fill=(100, 72, 102))
    d.rounded_rectangle([0.52 * W, 0.50 * H, 0.88 * W, 0.60 * H], 24, fill=(100, 72, 102))
    d.rounded_rectangle([0.30 * W, 0.70 * H, 0.70 * W, 0.74 * H], 14, fill=(52, 38, 40))
    return _fin(im, [(0.5 * W, 0.22 * H, 640, (40, 70, 120), 0.8)])


def bg_dark():
    im, d = _new((5, 5, 9))
    return _fin(im, [(0.5 * W, 0.45 * H, 600, (10, 12, 24), 0.6)])


def bg_phone():
    im, d = _new((8, 10, 24), (6, 8, 18))
    a = _fin(im, [(0.22 * W, 0.18 * H, 420, (26, 34, 80), 1.0), (0.85 * W, 0.34 * H, 380, (46, 30, 78), 0.8), (0.30 * W, 0.78 * H, 460, (22, 40, 86), 0.8), (0.9 * W, 0.9 * H, 300, (34, 26, 64), 0.7)], blur=8)
    return a


BGS = {"bedroom": bg_bedroom, "hallway": bg_hallway, "door": bg_door, "bathroom": bg_bathroom, "kitchen": bg_kitchen, "stairs": bg_stairs, "street": bg_street,
       "under_bed": bg_under_bed, "living": bg_living, "dark": bg_dark, "phone": bg_phone}
_BG = {}


def get_bg(name):
    if name not in _BG:
        _BG[name] = BGS.get(name, bg_dark)()
    return _BG[name]


# ================================================================== hero (pale blob)
HEAD, HEAD_D, BLANKET, HOODIE, PANTS = (208, 212, 228), (184, 188, 208), (50, 78, 150), (96, 100, 128), (48, 54, 82)
_HERO = {}


def hero_sprite(pose, expr, blink, k=1.0):
    key = (pose, expr, blink, k)
    if key in _HERO:
        return _HERO[key]
    ss = 2 if k <= 1.6 else 1
    cw, ch = int(640 * k), int(900 * k)
    c = Cv(cw, ch, ss)
    K = lambda *v: [x * k for x in v]
    hx, hy, R = 320, 220, 100
    if pose == "standing":
        c.line([(K(250, 350)[0], K(250, 350)[1]), (K(205, 560)[0], K(205, 560)[1])], HOODIE + (255,), 40 * k)
        c.line([(K(390, 350)[0], K(390, 350)[1]), (K(435, 560)[0], K(435, 560)[1])], HOODIE + (255,), 40 * k)
        c.ell(K(182, 545, 228, 595), fill=HEAD + (255,))
        c.ell(K(412, 545, 458, 595), fill=HEAD + (255,))
        c.rr(K(258, 590, 312, 860), 20 * k, fill=PANTS + (255,))
        c.rr(K(328, 590, 382, 860), 20 * k, fill=PANTS + (255,))
        c.ell(K(236, 836, 322, 884), fill=(30, 32, 48, 255))
        c.ell(K(318, 836, 404, 884), fill=(30, 32, 48, 255))
        c.rr(K(236, 316, 404, 620), 44 * k, fill=HOODIE + (255,))
        c.rr(K(236, 316, 404, 350), 18 * k, fill=(120, 124, 154, 255))
    if pose == "sitting":
        c.rr(K(222, 290, 418, 640), 70 * k, fill=HOODIE + (255,))                          # seedha baitha dhad
        c.rr(K(222, 290, 418, 322), 16 * k, fill=(120, 124, 154, 255))
    c.ell(K(hx - R, hy - R, hx + R, hy + R), fill=HEAD_D + (255,))
    c.ell(K(hx - R + 4, hy - R + 4, hx + R - 7, hy + R - 8), fill=HEAD + (255,))
    ink = (12, 12, 18, 255)
    ey, ex = hy - 6, 36
    asleep = pose == "lying" and expr in ("neutral", "blank")
    if asleep:                                                                           # soya hua: band aankhein
        for sx in (-1, 1):
            c.arc(K(hx + sx * ex - 16, ey - 12, hx + sx * ex + 16, ey + 12), 20, 160, ink, 6 * k)
    elif blink or expr == "blank":
        for sx in (-1, 1):
            c.line([K(hx + sx * ex - 14, ey)[:2], K(hx + sx * ex + 14, ey)[:2]], ink, 6 * k)
    elif expr == "shocked":
        for sx in (-1, 1):
            c.ell(K(hx + sx * ex - 19, ey - 19, hx + sx * ex + 19, ey + 19), fill=(255, 255, 255, 255), outline=ink, width=3 * k)
            c.ell(K(hx + sx * ex - 6, ey - 6, hx + sx * ex + 6, ey + 6), fill=ink)
    elif expr == "whisper":
        for sx in (-1, 1):
            c.ell(K(hx + sx * ex - 10, ey - 5, hx + sx * ex + 10, ey + 9), fill=ink)
    else:
        rr_ = 12 if expr == "scared" else 9
        for sx in (-1, 1):
            c.ell(K(hx + sx * ex - rr_, ey - rr_, hx + sx * ex + rr_, ey + rr_), fill=ink)
            if expr == "scared":
                c.ell(K(hx + sx * ex - 5, ey - 6, hx + sx * ex + 1, ey), fill=(255, 255, 255, 255))
    if expr == "scared":
        for sx in (-1, 1):
            c.line([K(hx + sx * (ex + 18), ey - 30)[:2], K(hx + sx * (ex - 14), ey - 40)[:2]], ink, 5 * k)
        c.ell(K(hx + 78, hy - 70, hx + 100, hy - 36), fill=(110, 170, 240, 255))
        c.poly([K(hx + 89, hy - 94)[:2], K(hx + 80, hy - 62)[:2], K(hx + 98, hy - 62)[:2]], (110, 170, 240, 255))
    my = hy + 52
    if expr == "shocked":
        c.ell(K(hx - 13, my - 6, hx + 13, my + 28), fill=ink)
    elif expr == "scared":
        c.line([K(hx - 22, my + 6)[:2], K(hx - 11, my)[:2], K(hx, my + 8)[:2], K(hx + 11, my)[:2], K(hx + 22, my + 6)[:2]], ink, 5 * k)
    elif expr == "whisper":
        c.ell(K(hx - 6, my - 2, hx + 6, my + 10), fill=ink)
    else:
        c.line([K(hx - 18, my)[:2], K(hx + 18, my)[:2]], ink, 5 * k)
    if pose == "peek":
        top = hy + 20
        c.rr(K(hx - 190, top, hx + 330, top + 330), 70 * k, fill=BLANKET + (255,))
        c.rr(K(hx - 190, top, hx + 330, top + 30), 30 * k, fill=(72, 106, 190, 255))
    arr = c.out()
    spr = (arr, int(hx * k), int(hy * k))
    _HERO[key] = spr
    return spr


HERO_POS = {"lying": (0.235, 0.466, 1.0), "sitting": (0.235, 0.40, 1.0), "standing": (0.5, 0.40, 1.0), "peek": (0.5, 0.40, 1.7), "closeup": (0.5, 0.40, 2.3)}


BED_TOP = 0.50          # bg_bedroom mein blanket ki upar wali line (H ka hissa)
BLK, BLK_HI = (46, 72, 142), (68, 102, 184)


def _mound(img, xs, ys):
    """Blanket ke neeche jism ka ubhaar: profile (xs, ys as W/H fractions) ko fill + highlight."""
    px = np.linspace(xs[0], xs[-1], 60)
    py = np.interp(px, xs, ys)
    pts = [(int(x * W), int(y * H)) for x, y in zip(px, py)]
    poly = np.array(pts + [(pts[-1][0], int(0.56 * H)), (pts[0][0], int(0.56 * H))], np.int32)
    cv2.fillPoly(img, [poly], BLK, cv2.LINE_AA)
    cv2.polylines(img, [np.array(pts, np.int32)], False, BLK_HI, 12, cv2.LINE_AA)


def _cover(img, bg, pose, px, py, lt, expr="neutral"):
    """Hero paste hone ke baad: bg ka blanket wapas upar (dhad blanket ke ANDAR dikhe) + pose-wise ubhaar/haath."""
    y0, y1, x0, x1 = int(BED_TOP * H), int(0.66 * H), int(0.08 * W), int(0.92 * W)
    reg = get_bg(bg)[y0:y1, x0:x1].astype(np.int32)
    pil = (np.abs(reg - np.array((196, 203, 224))).sum(-1) < 90) & ((np.arange(y0, y1) < int(0.53 * H))[:, None])
    reg[pil] = BLK_HI                                                                    # takiye ka neeche wala hissa blanket ke neeche chhup jaye
    pil2 = (np.abs(reg - np.array((196, 203, 224))).sum(-1) < 90)
    reg[pil2] = BLK
    img[y0:y1, x0:x1] = reg.astype(np.uint8)
    cx, cy = int(px * W), int(py * H)
    if pose == "lying":                                                                  # lete hue: poora jism blanket ke neeche ek lambe ubhaar mein
        _mound(img, [0.30, 0.36, 0.44, 0.56, 0.68, 0.78, 0.86, 0.92], [0.500, 0.486, 0.481, 0.490, 0.488, 0.474, 0.484, 0.500])
        # Zzz (upar uthte hue)
        for i in range(3 if expr in ("neutral", "blank") else 0):                        # Zzz sirf jab soya ho (jaag gaya to nahi)
            ph = (lt * 0.5 + i / 3.0) % 1.0
            zx, zy = cx + 140 + int(ph * 50) + i * 6, cy - 90 - int(ph * 150)
            col = np.array((170, 182, 230), np.float32) * (1 - ph) + np.array((40, 50, 90), np.float32) * ph
            cv2.putText(img, "Z", (zx, zy), cv2.FONT_HERSHEY_DUPLEX, 1.6 - i * 0.35, tuple(int(v) for v in col), 3, cv2.LINE_AA)
    else:                                                                                # baitha hua: ghutne khade (blanket mein tent) + dono haath blanket par
        _mound(img, [0.40, 0.50, 0.60, 0.72, 0.84, 0.92], [0.500, 0.466, 0.458, 0.468, 0.488, 0.500])
        for sx in (-1, 1):
            sh = (cx + sx * 80, cy + 120)
            hd = (cx + sx * 100, int(BED_TOP * H) - 4)
            cv2.line(img, sh, hd, HOODIE, 42, cv2.LINE_AA)
            cv2.circle(img, hd, 24, HEAD, -1, cv2.LINE_AA)


def draw_hero(img, sc, lt, bg):
    pose = sc.get("hero", "none")
    if pose == "none":
        return
    px, py, k = HERO_POS[pose]
    if pose in ("lying", "sitting") and bg != "bedroom":
        pose = "standing"
        px, py, k = HERO_POS[pose]
    expr = sc.get("expr", "neutral")
    blink = (lt % 3.3) < 0.13 and expr not in ("shocked",)
    arr, ax, ay = hero_sprite(pose, expr, blink, k)
    jx = math.sin(lt * 53) * 3.5 if expr in ("scared", "shocked") else 0
    by = math.sin(lt * 2.3) * 4 * k
    paste(img, arr, px * W - ax + jx, py * H - ay + by)
    if pose in ("lying", "sitting"):
        _cover(img, bg, pose, px, py, lt, expr)


EYE_POS = {"under_bed": (0.50, 0.70, 1.0), "window": (0.71, 0.205, 0.8), "door": (0.50, 0.40, 1.0), "hallway": (0.50, 0.435, 0.55), "corner": (0.13, 0.50, 1.0), "behind": (0.50, 0.215, 1.9)}
_EYES = {}


def eyes_sprite(k):
    if k not in _EYES:
        w, h = int(260 * k), int(150 * k)
        c = Cv(w, h, 2)
        for sx in (-1, 1):
            cx = w / 2 + sx * 46 * k
            c.ell([cx - 24 * k, h / 2 - 12 * k, cx + 24 * k, h / 2 + 12 * k], fill=(255, 200, 70, 255))
            c.ell([cx - 9 * k, h / 2 - 7 * k, cx + 9 * k, h / 2 + 7 * k], fill=(255, 250, 200, 255))
        a = c.out()
        g = cv2.GaussianBlur(a, (0, 0), 14 * k)
        g[..., 3] = np.clip(g[..., 3].astype(np.int32) * 2, 0, 200).astype(np.uint8)
        a2 = a.copy()
        al = a[..., 3:4].astype(np.float32) / 255
        out = np.zeros_like(a, np.float32)
        out[..., :3] = a[..., :3] * al + g[..., :3] * (1 - al)
        out[..., 3] = np.maximum(a[..., 3], g[..., 3])
        _EYES[k] = out.astype(np.uint8)
    return _EYES[k]


def draw_eyes(img, sc, lt):
    e = sc.get("eyes", "none")
    if e == "none" or e not in EYE_POS:
        return
    if (lt % 2.4) > 2.25 or (lt < 0.25):                     # blink / pehle thori der andhera
        return
    px, py, k = EYE_POS[e]
    spr = eyes_sprite(k)
    fl = 0.8 + 0.2 * math.sin(lt * 9)
    paste(img, spr, px * W - spr.shape[1] / 2, py * H - spr.shape[0] / 2, fl)


# ================================================================== phone
PW, PH, BZ = 660, 1280, 16
AVC = [(156, 160, 172), (232, 118, 150), (108, 150, 222), (118, 190, 142), (228, 168, 88)]
_PH = {}


def wrap(text, f, maxw):
    lines, cur = [], ""
    for w in text.split():
        t = (cur + " " + w).strip()
        if f.getlength(t) <= maxw:
            cur = t
        else:
            lines.append(cur)
            cur = w
    return lines + ([cur] if cur else [])


def norm(w):
    return "".join(ch for ch in w.lower() if ch.isalnum())


def layout(ph):
    """Bubbles ki positions (scroll se pehle) + circle ki bbox."""
    f = fnt(31, False)
    y, items = 270, []
    stamp = None
    if ph.get("stamp"):
        stamp = {"y": y, "text": ph["stamp"]}
        y += 56
    for i, m in enumerate(ph["messages"]):
        lines = wrap(m["text"], f, 460)
        w = int(max(f.getlength(l) for l in lines)) + 52
        h = len(lines) * 42 + 32
        x = 36 if m["who"] == "them" else PW - 36 - w
        items.append({"i": i, "x": x, "y": y, "w": w, "h": h, "lines": lines, "who": m["who"], "words": m["text"].split()})
        y += h + 18
    circ = None
    phr = [norm(w) for w in (ph.get("circle") or "").split() if norm(w)]
    if phr:
        fs = fnt(22, False)
        if stamp and all(p in [norm(x) for x in stamp["text"].split()] for p in phr):
            sw = fs.getlength(stamp["text"])
            toks = stamp["text"].split()
            nt = [norm(t) for t in toks]
            for a in range(len(toks)):
                if nt[a:a + len(phr)] == phr:
                    px0 = PW / 2 - sw / 2 + fs.getlength(" ".join(toks[:a]) + (" " if a else ""))
                    circ = {"msg": -1, "box": (px0, stamp["y"], px0 + fs.getlength(" ".join(toks[a:a + len(phr)])), stamp["y"] + 28)}
                    break
        if circ is None:
            for it in items:
                nt = [norm(t) for t in it["words"]]
                for a in range(len(nt)):
                    if nt[a:a + len(phr)] == phr:
                        cnt, hit = 0, None
                        for li, line in enumerate(it["lines"]):
                            n = len(line.split())
                            if cnt <= a < cnt + n:
                                hit = (li, a - cnt)
                                break
                            cnt += n
                        if hit:
                            li, off = hit
                            toks = it["lines"][li].split()
                            span = toks[off:off + len(phr)]
                            x0 = it["x"] + 26 + f.getlength(" ".join(toks[:off]) + (" " if off else ""))
                            circ = {"msg": it["i"], "box": (x0, it["y"] + 16 + li * 42, x0 + f.getlength(" ".join(span)), it["y"] + 16 + li * 42 + 40)}
                        break
                if circ:
                    break
    return stamp, items, circ


def phone_sprite(ph, nvis, pop, cprog, dots, clock_txt):
    key = (id(ph), nvis, pop, cprog, dots, clock_txt)
    if key in _PH:
        return _PH[key]
    c = Cv(PW, PH, 2)
    c.rr([0, 0, PW, PH], 70, fill=(20, 20, 26, 255), outline=(60, 62, 76, 255), width=3)
    if ph["mode"] == "lock":
        c.rr([BZ, BZ, PW - BZ, PH - BZ], 56, fill=(26, 34, 74, 255))
        c.rr([BZ, PH * 0.42, PW - BZ, PH - BZ], 56, fill=(18, 22, 52, 255))
        c.rr([PW / 2 - 62, BZ + 16, PW / 2 + 62, BZ + 54], 19, fill=(0, 0, 0, 255))
        c.text((PW / 2, 190), ph.get("stamp") or "Thursday", 30, (230, 232, 244, 230), anchor="mm")
        c.text((PW / 2, 330), clock_txt, 190, (255, 255, 255, 255), anchor="mm")
        c.rr([PW / 2 - 90, PH - BZ - 30, PW / 2 + 90, PH - BZ - 22], 4, fill=(255, 255, 255, 200))
        nf = ph.get("notif")
        if nf and nvis >= 1:                                                              # topic wali notification (upar se slide hoke aati hai)
            fb, fr = fnt(30), fnt(27, False)
            lines = wrap(nf["text"], fr, 400)[:2] or [""]
            bh = 92 + len(lines) * 36
            yo = 470 - int((1 - pop / 4.0) * 60)
            c.rr([40, yo, PW - 40, yo + bh], 38, fill=(70, 78, 118, 240), outline=(120, 130, 170, 120), width=2)
            c.rr([62, yo + 24, 122, yo + 84], 15, fill=(52, 199, 89, 255))                # Messages jaisa green icon
            c.ell([73, yo + 38, 111, yo + 66], fill=(255, 255, 255, 255))
            c.poly([(82, yo + 62), (80, yo + 74), (95, yo + 64)], (255, 255, 255, 255))
            c.text((142, yo + 20), nf["title"], 30, (255, 255, 255, 255), anchor="la")
            c.text((PW - 66, yo + 24), "now", 22, (190, 196, 220, 255), bold=False, anchor="ra")
            for li, ln in enumerate(lines):
                c.text((142, yo + 62 + li * 36), ln, 27, (226, 230, 246, 255), bold=False, anchor="la")
        return _PH.setdefault(key, c.out())
    stamp, items, circ = layout(ph)
    c.rr([BZ, BZ, PW - BZ, PH - BZ], 56, fill=(250, 250, 252, 255))
    f = fnt(31, False)
    vis = items[:nvis]
    limit = PH - BZ - 130
    bottom = max([it["y"] + it["h"] for it in vis] or [300]) + (66 if (ph.get("typing") and nvis >= len(items)) else 0)
    shift = max(0, bottom - limit)
    for it in vis:
        yo = it["y"] - shift + (int((1 - pop / 4.0) * 34) if it["i"] == nvis - 1 and pop < 4 else 0)
        me = it["who"] == "me"
        c.rr([it["x"], yo, it["x"] + it["w"], yo + it["h"]], 34, fill=(10, 132, 255, 255) if me else (229, 229, 234, 255))
        for li, line in enumerate(it["lines"]):
            c.text((it["x"] + 26, yo + 16 + li * 42), line, 31, (255, 255, 255, 255) if me else (20, 20, 24, 255), bold=False)
    if ph.get("typing") and nvis >= len(items):
        ty = (items[-1]["y"] + items[-1]["h"] + 18 - shift) if items else 280
        c.rr([36, ty, 36 + 120, ty + 54], 27, fill=(229, 229, 234, 255))
        for j in range(3):
            c.ell([66 + j * 26 - 8, ty + 27 - 8, 66 + j * 26 + 8, ty + 27 + 8], fill=(120, 120, 130, 255) if (dots + j) % 3 else (80, 80, 90, 255))
    c.rect = None
    c.d.rectangle([BZ * 2, BZ * 2, (PW - BZ) * 2, 246 * 2], fill=(250, 250, 252, 255))
    c.rr([BZ, BZ, PW - BZ, 150], 56, fill=(250, 250, 252, 255))
    c.d.rectangle([BZ * 2, 100 * 2, (PW - BZ) * 2, 246 * 2], fill=(250, 250, 252, 255))
    c.line([(BZ + 2, 246), (PW - BZ - 2, 246)], (214, 214, 220, 255), 2)
    c.rr([PW / 2 - 62, BZ + 16, PW / 2 + 62, BZ + 54], 19, fill=(0, 0, 0, 255))
    c.text((46, 142), "\u2039", 62, (10, 132, 255, 255), bold=False, anchor="lm")
    av = AVC[sum(ord(ch) for ch in ph["contact"]) % len(AVC)]
    c.ell([PW / 2 - 40, 78, PW / 2 + 40, 158], fill=av + (255,))
    c.text((PW / 2, 118), ph["avatar"], 32, (255, 255, 255, 255), anchor="mm")
    c.text((PW / 2, 188), ph["contact"] + " \u203a", 25, (20, 20, 24, 255), bold=False, anchor="mm")
    c.text((PW / 2, 220), "iMessage", 18, (140, 140, 150, 255), bold=False, anchor="mm")
    if stamp and nvis > 0:
        c.text((PW / 2, stamp["y"] - shift), stamp["text"], 22, (140, 140, 150, 255), bold=False, anchor="ma")
    c.rr([36, PH - BZ - 104, PW - 36, PH - BZ - 40], 32, outline=(200, 200, 208, 255), width=2)
    c.text((72, PH - BZ - 72), "iMessage", 24, (170, 170, 178, 255), bold=False, anchor="lm")
    c.rr([PW / 2 - 90, PH - BZ - 22, PW / 2 + 90, PH - BZ - 14], 4, fill=(20, 20, 24, 255))
    if circ and cprog > 0 and (circ["msg"] < 0 or circ["msg"] < nvis):
        x0, y0, x1, y1 = circ["box"]
        y0 -= shift
        y1 -= shift
        cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2 + 24, (y1 - y0) / 2 + 14
        p = cprog / 8.0
        c.arc([cx - rx, cy - ry, cx + rx, cy + ry], -50, -50 + 370 * p, RED + (255,), 6)
        if p > 0.75:
            c.arc([cx - rx - 5, cy - ry - 3, cx + rx + 5, cy + ry + 3], 200, 200 + 220 * (p - 0.75) * 4, RED + (255,), 5)
    out = c.out()
    _PH[key] = out
    return out


_HAND = []
HAND_TIP = (200, 165)                                            # fingertip ki jagah sprite ke andar


def hand_sprite():
    """Seedha kaata hua haath: kalai -> hatheli -> shahadat ki ungli (screen touch) + 3 mudi ungliyan + angoothha."""
    if not _HAND:
        c = Cv(540, 880, 2)
        skin, edge, nail = (238, 226, 206, 255), (120, 108, 96, 255), (250, 214, 204, 255)
        shapes = [("l", [(500, 880), (360, 500)], 128), ("rr", (232, 330, 452, 580), 96),
                  ("l", [(292, 410), (200, 196)], 60),
                  ("e", (318, 292, 388, 372)), ("e", (366, 312, 436, 392)), ("e", (408, 344, 468, 424)),
                  ("l", [(252, 510), (210, 440)], 50)]
        for pass_edge in (True, False):
            col, g = (edge, 8) if pass_edge else (skin, 0)
            for sh in shapes:
                if sh[0] == "l":
                    c.line(sh[1], col, sh[2] + g)
                elif sh[0] == "rr":
                    b = sh[1]; c.rr([b[0] - g / 2, b[1] - g / 2, b[2] + g / 2, b[3] + g / 2], 96, fill=col)
                else:
                    b = sh[1]; c.ell([b[0] - g / 2, b[1] - g / 2, b[2] + g / 2, b[3] + g / 2], fill=col)
        c.line([(330, 372), (352, 384)], edge, 4)                                         # ungliyon ke beech ki lakeer
        c.line([(378, 392), (398, 404)], edge, 4)
        c.ell([184, 158, 216, 196], fill=nail)                                              # nakhun (fingertip)
        _HAND.append(c.out())
    return _HAND[0]


# ================================================================== cards, poll, end
_CARD = {}


def card_sprite(text, style, circle, cprog):
    key = (text, style, circle, cprog)
    if key in _CARD:
        return _CARD[key]
    txt = text.upper() if style == "plain" else text
    if style == "plain":
        size = 150 if len(txt) <= 6 else 112 if len(txt) <= 18 else 84
        f = fnt(size, True)
        lines = wrap(txt, f, 900)
        lh = int(size * 1.25)
        h = lh * len(lines) + 40
        c = Cv(1000, h, 2)
        wpos = []
        for i, l in enumerate(lines):
            c.text((500, 20 + i * lh + lh / 2), l, size, (255, 255, 255, 255), anchor="mm", stroke=3)
            wpos.append(l)
        box = None
        if circle:
            for i, l in enumerate(lines):
                lo = l.lower().find(circle.lower())
                if lo >= 0:
                    lw = f.getlength(l)
                    x0 = 500 - lw / 2 + f.getlength(l[:lo])
                    box = (x0, 20 + i * lh, x0 + f.getlength(l[lo:lo + len(circle)]), 20 + (i + 1) * lh)
                    break
    else:
        size = 46
        f = fnt(size, False)
        lines = wrap(txt, f, 700)
        lh = 62
        h = lh * len(lines) + 80
        c = Cv(860, h, 2)
        c.rr([10, 10, 850, h - 10], 44, fill=(245, 245, 247, 255))
        for i, l in enumerate(lines):
            c.text((430, 40 + i * lh + lh / 2), l, size, (20, 20, 24, 255), bold=False, anchor="mm")
        box = None
        if circle:
            for i, l in enumerate(lines):
                lo = l.lower().find(circle.lower())
                if lo >= 0:
                    lw = f.getlength(l)
                    x0 = 430 - lw / 2 + f.getlength(l[:lo])
                    box = (x0, 40 + i * lh + 4, x0 + f.getlength(l[lo:lo + len(circle)]), 40 + (i + 1) * lh - 4)
                    break
    if box and cprog > 0:
        x0, y0, x1, y1 = box
        cx, cy, rx, ry = (x0 + x1) / 2, (y0 + y1) / 2, (x1 - x0) / 2 + 26, (y1 - y0) / 2 + 6
        p = cprog / 8.0
        c.arc([cx - rx, cy - ry, cx + rx, cy + ry], -50, -50 + 370 * p, RED + (255,), 7)
    out = c.out()
    _CARD[key] = out
    return out


_POLL = {}


def poll_sprite(a, b, stage):
    key = (a, b, stage)
    if key in _POLL:
        return _POLL[key]
    c = Cv(1000, 560, 2)
    f = fnt(84, True)
    w1, w2 = f.getlength("COMMENT "), f.getlength("A OR B")
    x = 500 - (w1 + w2) / 2
    c.text((x, 20), "COMMENT ", 84, (255, 255, 255, 255), stroke=3)
    c.text((x + w1, 20), "A OR B", 84, YELLOW + (255,), stroke=3)
    for i, (lab, txt, col) in enumerate((("A", a, RED), ("B", b, GREEN))):
        y = 170 + i * 118
        c.rr([40, y, 960, y + 94], 14, fill=(14, 14, 18, 235), outline=col + (255,), width=3)
        c.rr([40, y, 134, y + 94], 14, fill=col + (255,))
        c.text((87, y + 47), lab, 52, (255, 255, 255, 255), anchor="mm")
        c.text((166, y + 47), txt.upper(), 40, (255, 255, 255, 255), anchor="lm")
    if stage:
        c.text((500, 450), "THE MAJORITY DECIDES", 36, (225, 225, 232, 255), anchor="mm")
    out = c.out()
    _POLL[key] = out
    return out


_END = []


def end_sprite(part, total):
    if not _END:
        c = Cv(1000, 600, 2)
        c.text((500, 130), "THE END", 150, (255, 255, 255, 255), anchor="mm", stroke=3)
        c.text((500, 290), "A NEW STORY STARTS TOMORROW", 44, YELLOW + (255,), anchor="mm")
        c.text((500, 360), "FOLLOW SO YOU DON'T MISS IT", 34, (210, 210, 220, 255), anchor="mm")
        _END.append(c.out())
    return _END[0]


# ================================================================== HUD + captions
_HUD = {}


def hud_sprite(label, hm, ss, ap, weekday):
    key = (label, hm, ss, ap, weekday)
    if key in _HUD:
        return _HUD[key]
    c = Cv(520, 190, 2)
    c.ell([2, 10, 18, 26], fill=RED + (255,))
    c.text((28, 3), label, 25, RED + (255,), anchor="la")
    fb = fnt(62, True)
    w = fb.getlength(hm)
    c.text((2, 40), hm, 62, (255, 255, 255, 255), anchor="la", stroke=2)
    c.text((2 + w + 4, 64), ":" + ss, 34, (255, 255, 255, 255), anchor="la", stroke=1)
    c.text((2 + w + 4 + fnt(34).getlength(":" + ss) + 8, 70), ap, 26, (255, 255, 255, 220), anchor="la", stroke=1)
    c.text((4, 118), weekday, 22, (200, 204, 214, 230), anchor="la")
    out = c.out()
    _HUD[key] = out
    return out


def clock_parts(hud, tg):
    sec = int(hud.get("clock_s", 11520) + tg * hud.get("speed", 1.8)) % 86400
    h, m, s = sec // 3600, (sec // 60) % 60, sec % 60
    return (f"{(h % 12) or 12}:{m:02d}", f"{s:02d}", "AM" if h < 12 else "PM")


_CAP = {}


def cap_sprite(words, act):
    key = (tuple(words), act)
    if key in _CAP:
        return _CAP[key]
    ws = [w.upper() for w in words]
    for size in (96, 84, 72, 62):
        f = fnt(size, True)
        sp = f.getlength(" ")
        lines, cur, cw = [], [], 0
        for i, w in enumerate(ws):
            wl = f.getlength(w)
            if cur and cw + sp + wl > 940:
                lines.append(cur)
                cur, cw = [], 0
            cur.append(i)
            cw += (sp if len(cur) > 1 else 0) + wl
        if cur:
            lines.append(cur)
        if len(lines) <= 2:
            break
    lh = int(size * 1.22)
    c = Cv(1040, lh * len(lines) + 30, 2)
    for li, idxs in enumerate(lines):
        tw = sum(f.getlength(ws[i]) for i in idxs) + sp * (len(idxs) - 1)
        x = 520 - tw / 2
        for i in idxs:
            c.text((x, 15 + li * lh), ws[i], size, YELLOW + (255,) if i == act else (255, 255, 255, 255), anchor="la", stroke=9)
            x += f.getlength(ws[i]) + sp
    out = c.out()
    _CAP[key] = out
    return out


def caption_groups(words):
    """words: [(w, t0, t1)] -> groups [{words:[(w,t0,t1)], start, end}] (max 4 lafz, ~24 chars, punctuation par break)."""
    groups, cur = [], []
    for wd in words:
        cur.append(wd)
        chars = sum(len(x[0]) + 1 for x in cur)
        if len(cur) >= 4 or chars >= 24 or (wd[0][-1:] in ".,!?:;\u2026" and len(cur) >= 2):
            groups.append(cur)
            cur = []
    if cur:
        if groups and len(cur) == 1 and len(groups[-1]) < 4:
            groups[-1] += cur
        else:
            groups.append(cur)
    out = []
    for i, g in enumerate(groups):
        out.append({"words": g, "start": g[0][1], "end": (groups[i + 1][0][1] if i + 1 < len(groups) else g[-1][2] + 0.45)})
    return out


# ================================================================== scene frames
_VIG = []


def post(img, sc, lt, hold, f):
    """Camera zoom/shake + fx + vignette + grain (RGB frame in/out)."""
    fx = sc.get("fx", "none")
    z = 1.0 + (0.12 if fx == "slow_zoom" else 0.05) * (lt / max(hold, 1e-6))
    dx = dy = 0.0
    if fx == "shake" or (fx == "glitch" and lt < 0.5):
        r = np.random.RandomState(f % 9973)
        dx, dy = r.uniform(-9, 9), r.uniform(-9, 9)
    if sc["kind"] in ("room", "poll"):
        M = np.float32([[z, 0, (1 - z) * W / 2 + dx], [0, z, (1 - z) * H / 2 + dy]])
        img = cv2.warpAffine(img, M, (W, H), flags=cv2.INTER_LINEAR, borderMode=cv2.BORDER_REPLICATE)
    if fx == "flicker":
        r = np.random.RandomState((f // 3) % 997)
        img = (img.astype(np.float32) * (0.35 + 0.65 * r.rand() ** 0.5)).astype(np.uint8)
    elif fx == "flash" and lt < 0.25:
        q = 1 - lt / 0.25
        img = cv2.addWeighted(img, 1 - 0.8 * q * q, np.full_like(img, 255), 0.8 * q * q, 0)
    elif fx == "glitch" and lt < 0.5 and (f % 5) < 2:
        r = np.random.RandomState(f)
        for _ in range(7):
            y0 = int(r.uniform(0, H - 120))
            hh = int(r.uniform(20, 120))
            img[y0:y0 + hh] = np.roll(img[y0:y0 + hh], int(r.uniform(-70, 70)), axis=1)
        img[..., 0] = np.roll(img[..., 0], 8, axis=1)
    if not _VIG:
        yy, xx = np.mgrid[0:H, 0:W].astype(np.float32)
        rr_ = ((xx - W / 2) / (W * 0.72)) ** 2 + ((yy - H / 2) / (H * 0.66)) ** 2
        v = (np.clip(1.08 - 0.75 * rr_, 0.30, 1.0) * 255).astype(np.uint8)
        _VIG.append(cv2.cvtColor(v, cv2.COLOR_GRAY2RGB))
    img = cv2.multiply(img, _VIG[0], scale=1 / 255.0)                          # vignette (uint8, tez)
    r = np.random.RandomState((f // 2) % 61)
    up = lambda a: cv2.cvtColor(cv2.resize(a, (W, H), interpolation=cv2.INTER_NEAREST), cv2.COLOR_GRAY2RGB)
    img = cv2.add(img, up(r.randint(0, 5, (H // 4, W // 4)).astype(np.uint8)))      # film grain
    return cv2.subtract(img, up(r.randint(0, 5, (H // 4, W // 4)).astype(np.uint8)))


def get_notif(ph):
    n = ph.get("notif")
    if n and n.get("text"):
        return n
    if ph.get("messages"):
        m = ph["messages"][-1]
        return {"title": ph.get("contact") or "Unknown", "text": m["text"]}
    return {"title": ph.get("contact") or "Unknown", "text": "1 new message"}


def phone_times(ph, hold):
    n = len(ph["messages"])
    if n == 0:
        return ([0.7], 1.2) if ph.get("mode") == "lock" else ([], 0.5)
    first, last = 0.45, max(0.45, min(hold * 0.62, 0.45 + 1.1 * (n - 1)))
    ts = [first + (last - first) * i / max(1, n - 1) for i in range(n)]
    return ts, ts[-1] + 0.55


def scene_phone(sc, si, lt, hold, ctx):
    ph = sc["phone"]
    img = get_bg("phone").copy()
    if ph["mode"] == "lock" and not ph.get("notif"):
        ph["notif"] = get_notif(ph)
    ts, ct = phone_times(ph, hold)
    nvis = sum(1 for t in ts if lt >= t)
    pop = 4 if not ts or nvis == 0 else int(min(1.0, (lt - ts[nvis - 1]) / 0.22) * 4)
    cp = int(max(0.0, min(1.0, (lt - ct) / 0.55)) * 8) if ph.get("circle") else 0
    dots = int(lt * 3.5) % 3
    spr = phone_sprite(ph, nvis, pop, cp, dots if ph.get("typing") else 0, ctx["lock_clock"][si])
    z = 1.0 + 0.07 * lt / max(hold, 1e-6)
    sw, sh = int(spr.shape[1] * z), int(spr.shape[0] * z)
    big = cv2.resize(spr, (sw, sh), interpolation=cv2.INTER_LINEAR)
    sx, sy = 0.47 * W + math.sin(lt * 1.1) * 7, 0.43 * H + math.sin(lt * 0.8) * 8
    if ph["mode"] == "lock" and ts:                                                   # notification aate hi phone buzz/vibrate karta hai
        d = lt - ts[0]
        if 0 <= d < 0.8:
            f = 1 - d / 0.8
            sx += math.sin(lt * 95) * 11 * f
            sy += math.cos(lt * 83) * 7 * f
    px, py = sx - sw / 2, sy - sh / 2
    paste(img, big, px, py)
    if ph["mode"] == "lock":
        return img                                                                    # lock screen par haath nahi (phone akela buzz kar raha hai)
    hs = hand_sprite()
    tap = 0.0
    for t in ts:
        d = lt - t
        if 0 <= d < 0.3:
            tap = max(tap, math.sin(d / 0.3 * math.pi))
    tx, ty = px + sw * 0.62 - tap * 10, py + sh * 0.80 - tap * 12
    paste(img, hs, tx - HAND_TIP[0], ty - HAND_TIP[1])
    return img


def scene_room(sc, si, lt, hold, ctx):
    bg = sc.get("bg", "dark")
    img = get_bg(bg).copy()
    draw_hero(img, sc, lt, bg)
    draw_eyes(img, sc, lt)
    return img


def scene_card(sc, si, lt, hold, ctx):
    cd = sc["card"]
    img = np.zeros((H, W, 3), np.uint8)
    img[:] = (42, 42, 46) if cd["style"] == "plain" else (6, 6, 10)
    cp = int(max(0.0, min(1.0, (lt - 0.5) / 0.5)) * 8) if cd.get("circle") else 0
    spr = card_sprite(cd["text"], cd["style"], cd.get("circle", ""), cp)
    p = min(1.0, lt / 0.2)
    paste(img, spr, W / 2 - spr.shape[1] / 2, 0.42 * H - spr.shape[0] / 2 + (1 - p) * 30, p)
    return img


def scene_poll(sc, si, lt, hold, ctx):
    img = (get_bg(sc.get("bg", "bedroom")).astype(np.float32) * 0.45).astype(np.uint8)
    po = sc["poll"]
    spr = poll_sprite(po["a"], po["b"], 1 if lt > min(hold * 0.55, 2.4) else 0)
    p = min(1.0, lt / 0.3)
    paste(img, spr, W / 2 - spr.shape[1] / 2, 0.20 * H + (1 - p) * 40, p)
    return img


def scene_end(sc, si, lt, hold, ctx):
    img = get_bg("dark").copy()
    spr = end_sprite(0, 0)
    p = min(1.0, lt / 0.4)
    paste(img, spr, W / 2 - spr.shape[1] / 2, 0.30 * H, p)
    return img


SCENES = {"phone": scene_phone, "room": scene_room, "card": scene_card, "poll": scene_poll, "end": scene_end}
CTX = {}


def render_frame(args):
    si, lf, gf = args
    ctx, sc = CTX, CTX["scenes"][si]
    info = ctx["infos"][si]
    lt, hold, tg = lf / FPS, info["hold"], info["start"] + lf / FPS
    img = SCENES[sc["kind"]](sc, si, lt, hold, ctx)
    img = post(img, sc, lt, hold, gf)
    hud = ctx["hud"]
    if hud.get("label") is not None and sc["kind"] != "end":
        hm, ss, ap = clock_parts(hud, tg)
        paste(img, hud_sprite(hud["label"], hm, ss, ap, hud.get("weekday", "")), 46, 62)
    if ctx["series"]:
        pt = f"PART {ctx['series']['part']}/{ctx['series']['total']}"
        s = Cv(240, 50, 2)
        s.text((236, 8), pt, 26, (255, 255, 255, 200), anchor="ra", stroke=1)
        paste(img, s.out(), W - 46 - 240, 70)
    k = None
    for gi, g in enumerate(ctx["groups"][si]):
        if g["start"] <= lt + 1e-6 < g["end"]:
            k = g
    if k is not None and sc["kind"] != "end":
        ws = k["words"]
        act = max([i for i, w in enumerate(ws) if w[1] <= lt + 1e-6] or [0])
        spr = cap_sprite([w[0] for w in ws], act)
        pop = 1.0 + 0.10 * max(0.0, 1 - (lt - ws[act][1]) / 0.10)
        if pop > 1.001:
            spr = cv2.resize(spr, (int(spr.shape[1] * pop), int(spr.shape[0] * pop)), interpolation=cv2.INTER_LINEAR)
        paste(img, spr, W / 2 - spr.shape[1] / 2, 0.795 * H - spr.shape[0] / 2)
    return cv2.cvtColor(img, cv2.COLOR_RGB2BGR)


def prepare(data, infos):
    scenes = data["scenes"]
    hud = data.get("hud") or {}
    lock_clock = []
    for sc, nf in zip(scenes, infos):
        hm, _, _ = clock_parts(hud, nf["start"])
        lock_clock.append(hm)
    groups = [caption_groups(nf["words"]) for nf in infos]
    CTX.update(scenes=scenes, infos=infos, hud=hud, series=data.get("series"), groups=groups, lock_clock=lock_clock)


def create(data, out_path):
    t_start = time.time()
    scenes = data["scenes"]
    tmp = tempfile.mkdtemp()
    vox, infos, total = voice.build([{"text": s["narration"]} for s in scenes], tmp, FPS)
    infos[-1]["hold"] += END_HOLD                                   # poll / end card ko padhne ka waqt
    vox = np.pad(vox, (0, int(END_HOLD * voice.SR)))
    total += END_HOLD
    total = min(total, MAX_SEC)
    counts = [int(round(nf["hold"] * FPS)) for nf in infos]
    starts_f = np.concatenate([[0], np.cumsum(counts)])
    n_frames = min(int(starts_f[-1]), int(total * FPS))
    prepare(data, infos)
    # ---- audio: voice + dark ambient music + sfx
    seed = zlib.crc32(data.get("topic", "x").encode()) % 100000
    v44 = np.interp(np.linspace(0, len(vox), int(len(vox) * music.SR / voice.SR), endpoint=False), np.arange(len(vox)), vox).astype(np.float32)
    ev = []
    for si, (s, nf) in enumerate(zip(scenes, infos)):
        t0 = nf["start"]
        if s["kind"] == "phone":
            ts, _ = phone_times(s["phone"], nf["hold"])
            for m, t in zip(s["phone"]["messages"], ts):
                ev.append((t0 + t, "ping" if m["who"] == "them" else "click", 0.35))
            if (s.get("sfx") in ("buzz",) or s["phone"]["mode"] == "lock") and ts:
                ev.append((t0 + ts[0] - 0.05, "buzz", 0.9))
        if s.get("sfx") not in (None, "none") and not (s["kind"] == "phone" and (s["sfx"] == "buzz" or s["phone"]["mode"] == "lock")):
            ev.append((t0 + 0.05, s["sfx"], 0.8))
        if s.get("fx") in ("glitch", "flash", "shake") and s.get("sfx") in (None, "none"):
            ev.append((t0 + 0.03, "punch", 0.6))
        if s["kind"] == "poll":
            ev.append((t0 + 0.05, "rise", 0.5))
        if s["kind"] == "end":
            ev.append((t0 + 0.1, "ding", 0.5))
    mixed, credit = music.mix(v44, total, data.get("music_mood", "mysterious"), seed, ev)
    audio_path = os.path.join(tmp, "mix.wav")
    music.write_wav(audio_path, mixed)
    print(f"[render] audio ok ({total:.1f}s)", flush=True)
    # ---- frames
    tasks = [(si, lf, int(starts_f[si]) + lf) for si, c in enumerate(counts) for lf in range(c)][:n_frames]
    procs = max(1, int(os.environ.get("RENDER_PROCS", os.cpu_count() or 2)))
    cmd = ["ffmpeg", "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{W}x{H}", "-r", str(FPS), "-i", "-", "-i", audio_path,
           "-c:v", "libx264", "-preset", "veryfast", "-crf", "23", "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "192k",
           "-t", f"{n_frames / FPS:.3f}", "-movflags", "+faststart", os.path.abspath(out_path)]
    proc = subprocess.Popen(cmd, stdin=subprocess.PIPE)
    faulthandler.dump_traceback_later(300, repeat=True)
    pool = mp.get_context("fork").Pool(procs)
    f = 0
    try:
        for fr in pool.imap(render_frame, tasks, chunksize=4):
            try:
                proc.stdin.write(fr.tobytes())
            except BrokenPipeError:
                break
            f += 1
            if f % 120 == 0:
                print(f"[render] frame {f}/{n_frames} ({time.time() - t_start:.0f}s)", flush=True)
        proc.stdin.close()
    finally:
        pool.terminate()
        faulthandler.cancel_dump_traceback_later()
        try:
            proc.stdin.close()
        except Exception:
            pass
        rc = proc.wait()
    if rc != 0:
        sys.exit(f"ERROR: ffmpeg fail (code {rc})")
    print(f"Video created: {out_path} ({n_frames / FPS:.1f}s, {len(scenes)} scenes, {time.time() - t_start:.0f}s lagay)")
    return credit


def preview(data):
    """Har scene ka ek frame -> preview.png (voice/video ke bina)."""
    scenes = data["scenes"]
    infos = []
    t = 0.0
    for s in scenes:
        ws = s["narration"].split()
        words = [(w, 0.3 + i * 0.3, 0.3 + (i + 1) * 0.3) for i, w in enumerate(ws)]
        infos.append({"start": t, "hold": 4.0, "words": words})
        t += 4.0
    prepare(data, infos)
    tiles = []
    for si in range(len(scenes)):
        fr = render_frame((si, int(2.6 * FPS), 50 + si * 7))
        tiles.append(cv2.resize(fr, (270, 480), interpolation=cv2.INTER_AREA))
    cols = 6
    while len(tiles) % cols:
        tiles.append(np.zeros_like(tiles[0]))
    rows = [np.hstack(tiles[i:i + cols]) for i in range(0, len(tiles), cols)]
    cv2.imwrite("preview.png", np.vstack(rows))
    print("preview.png ban gayi")


def main():
    if not os.path.exists("script.json"):
        sys.exit("script.json nahi mila (pehle series_gen.py chalayein)")
    data = json.load(open("script.json", encoding="utf-8"))
    if os.environ.get("PREVIEW") == "1":
        return preview(data)
    credit = create(data, "output.mp4")
    if credit:
        data["description"] = (data.get("description", "") + "\n\n" + credit).strip()
        json.dump(data, open("script.json", "w", encoding="utf-8"), ensure_ascii=False, indent=2)


if __name__ == "__main__":
    main()
