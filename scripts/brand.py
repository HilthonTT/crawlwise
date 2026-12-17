"""Generate otakrawl's brand art: logo, mark and README banner.

The look is an inked manga sticker: bubbly pink letters with a halftone screentone,
a hard ink shadow, a katakana sound effect, and the web badge from the first design.
The banner is a manga panel with focus lines, a crawl-graph web (its knots are pages, some already visited) and halftone corners.

The letters are real glyph outlines (Fredoka Bold for the Latin wordmark, M PLUS
Rounded 1c Black for the katakana), so the SVGs need no fonts to display.
Both fonts are under the SIL Open Font License and are not stored in the repo:

    pip install fonttools playwright
    python scripts/brand.py --latin Fredoka.ttf --kana MPLUSRounded1c-Black.ttf --png

``--png`` also renders PNGs through Playwright (installed Chromium, or Edge /
Chrome via ``--channel``).
"""

from __future__ import annotations

import argparse
import itertools
import math
import random
from pathlib import Path

FILL, LINE, DEPTH, GLOSS = "#ffb0d9", "#ee4c9b", "#a01f63", "#ffffff"
INK, PAPER = "#2b1631", "#ffffff"
WORD, KANA = "otakrawl", "オタクロール"  # otaku + crawl, sharing the ク
J = 'stroke-linejoin="round"'


# ---- glyph outlines --------------------------------------------------------------
class Glyphs:
    """Turns text into SVG path data, one path (and bounding box) per character."""

    def __init__(self, path: str, wght: int | None = None) -> None:
        from fontTools.ttLib import TTFont

        font = TTFont(path)
        if wght is not None and "fvar" in font:
            from fontTools.varLib.instancer import instantiateVariableFont

            font = instantiateVariableFont(font, {"wght": wght})
        self.font = font
        self.upm = font["head"].unitsPerEm
        self.cmap = font.getBestCmap()
        self.gs = font.getGlyphSet()

    def run(self, text: str, size: float, x: float, y: float, tracking: float = 0.0) -> list[dict]:
        """Lay ``text`` out on a baseline at ``y``; returns ``{d, box, cx, cy}`` per glyph."""
        from fontTools.pens.boundsPen import BoundsPen
        from fontTools.pens.svgPathPen import SVGPathPen
        from fontTools.pens.transformPen import TransformPen

        s = size / self.upm
        out = []
        for ch in text:
            glyph = self.gs[self.cmap[ord(ch)]]
            pen = SVGPathPen(self.gs, ntos=lambda v: f"{v:.1f}")
            glyph.draw(TransformPen(pen, (s, 0, 0, -s, x, y)))  # font units are y-up
            bounds = BoundsPen(self.gs)
            glyph.draw(TransformPen(bounds, (s, 0, 0, -s, x, y)))
            if bounds.bounds:
                x0, y0, x1, y1 = bounds.bounds
                out.append(
                    {
                        "d": pen.getCommands(),
                        "box": (x0, y0, x1, y1),
                        "cx": (x0 + x1) / 2,
                        "cy": (y0 + y1) / 2,
                    }
                )
            x += glyph.width * s + tracking
        return out


def span(glyphs: list[dict]) -> tuple[float, float, float, float]:
    return (
        min(g["box"][0] for g in glyphs),
        min(g["box"][1] for g in glyphs),
        max(g["box"][2] for g in glyphs),
        max(g["box"][3] for g in glyphs),
    )


# ---- shared paint ----------------------------------------------------------------
def defs() -> str:
    """Screentone dots and the mask that fades them in towards the bottom of each shape."""
    return (
        "<defs>"
        '<pattern id="tone" width="11" height="11" patternUnits="userSpaceOnUse" patternTransform="rotate(45)">'
        f'<circle cx="5.5" cy="5.5" r="2.6" fill="{LINE}"/></pattern>'
        '<linearGradient id="fade" x1="0" y1="0" x2="0" y2="1">'
        '<stop offset="0.42" stop-color="#000"/><stop offset="1" stop-color="#fff"/></linearGradient>'
        '<mask id="lower" maskContentUnits="objectBoundingBox">'
        '<rect width="1" height="1" fill="url(#fade)"/></mask>'
        "</defs>"
    )


def inked(
    glyphs: list[dict],
    moves: list[tuple[float, float]],
    *,
    line: float,
    pad: float,
    depth: float,
    ink: float,
    shadow: tuple[float, float] = (8, 12),
    fill: str = FILL,
    edge: str = LINE,
    deep: str = DEPTH,
    tone: bool = True,
    shine: bool = True,
) -> str:
    """Ink shadow and outline, a white keyline, then the pink letters with depth, screentone and shine."""

    def each(fmt: str) -> str:
        return "".join(
            f'<g transform="translate(0 {dy}) rotate({r} {g["cx"]:.1f} {g["cy"]:.1f})">{fmt.format(d=g["d"])}</g>'
            for g, (r, dy) in zip(glyphs, moves, strict=False)
        )

    out = [
        each(
            f'<path d="{{d}}" fill="{INK}" stroke="{INK}" stroke-width="{line + pad + ink}" {J} '
            f'transform="translate({shadow[0]} {shadow[1]})"/>'
        ),
        each(f'<path d="{{d}}" fill="{INK}" stroke="{INK}" stroke-width="{line + pad + ink}" {J}/>'),
        each(f'<path d="{{d}}" fill="{PAPER}" stroke="{PAPER}" stroke-width="{line + pad}" {J}/>'),
        each(
            f'<path d="{{d}}" fill="{deep}" stroke="{deep}" stroke-width="{line}" {J} transform="translate(0 {depth})"/>'
            f'<path d="{{d}}" fill="{edge}" stroke="{edge}" stroke-width="{line}" {J}/>'
            f'<path d="{{d}}" fill="{fill}"/>'
            + ('<path d="{d}" fill="url(#tone)" mask="url(#lower)" opacity="0.55"/>' if tone else "")
        ),
    ]
    if shine:
        marks = []
        for g, (r, dy) in zip(glyphs, moves, strict=False):
            x0, y0, x1, y1 = g["box"]
            w, h = x1 - x0, y1 - y0
            x, y = x0 + min(w, h) * 0.24, y0 + min(w, h) * 0.30
            k = min(w, h) * 0.16
            marks.append(
                f'<g transform="translate(0 {dy}) rotate({r} {g["cx"]:.1f} {g["cy"]:.1f})">'
                f'<path d="M{x:.1f} {y + k:.1f} Q{x:.1f} {y:.1f} {x + k:.1f} {y - k * 0.35:.1f}" fill="none" '
                f'stroke="{GLOSS}" stroke-width="{max(5, line * 0.45):.1f}" stroke-linecap="round"/>'
                f'<circle cx="{x - k * 0.05:.1f}" cy="{y + k * 1.55:.1f}" r="{max(2.6, line * 0.24):.1f}" fill="{GLOSS}"/></g>'
            )
        out.append("".join(marks))
    return "\n".join(out)


def ticks(x: float, y: float, s: float) -> str:
    """Three impact strokes, the way manga marks a sound going off."""
    d = " ".join(
        f"M{x - (a + 18) * s:.1f} {y + b * s:.1f} L{x - a * s:.1f} {y + c * s:.1f}"
        for a, b, c in ((6, -22, -12), (8, 2, 2), (6, 26, 16))
    )
    return (
        f'<path d="{d}" stroke="{INK}" stroke-width="{11 * s:.1f}" stroke-linecap="round"/>'
        f'<path d="{d}" stroke="{PAPER}" stroke-width="{4.5 * s:.1f}" stroke-linecap="round"/>'
    )


# ---- web badge and star ------------------------------------------------------------
def scallop(cx: float, cy: float, r: float, bumps: int = 14, amp: float | None = None, n: int = 280) -> str:
    amp = r * 0.05 if amp is None else amp
    pts = []
    for i in range(n):
        t = 2 * math.pi * i / n
        rr = r + amp * math.cos(bumps * t)
        pts.append(f"{cx + rr * math.cos(t):.1f},{cy + rr * math.sin(t):.1f}")
    return "M" + " L".join(pts) + " Z"


def star(cx: float, cy: float, r: float, inner: float = 0.5, rot: float = -90) -> str:
    pts = []
    for i in range(10):
        rr = r if i % 2 == 0 else r * inner
        t = math.radians(rot + 36 * i)
        pts.append(f"{cx + rr * math.cos(t):.1f},{cy + rr * math.sin(t):.1f}")
    return "M" + " L".join(pts) + " Z"


def web(cx: float, cy: float, r: float, spokes: int = 8, rings: int = 3, rot: float = -22.5) -> str:
    """A spider web: straight spokes and rings that sag towards the centre."""
    angles = [math.radians(rot + 360 * i / spokes) for i in range(spokes)]
    d = [f"M{cx:.1f} {cy:.1f} L{cx + r * math.cos(a):.1f} {cy + r * math.sin(a):.1f}" for a in angles]
    for k in range(1, rings + 1):
        rr = r * k / rings
        pts = [(cx + rr * math.cos(a), cy + rr * math.sin(a)) for a in angles]
        seg = [f"M{pts[0][0]:.1f} {pts[0][1]:.1f}"]
        for i in range(spokes):
            (x0, y0), (x1, y1) = pts[i], pts[(i + 1) % spokes]
            mx, my = (x0 + x1) / 2, (y0 + y1) / 2
            qx, qy = mx + (cx - mx) * 0.22, my + (cy - my) * 0.22
            seg.append(f"Q{qx:.1f} {qy:.1f} {x1:.1f} {y1:.1f}")
        d.append(" ".join(seg))
    return " ".join(d)


def spider(
    cx: float, cy: float, s: float, body: str = DEPTH, eye: str = "#ffffff", blush: str | None = FILL
) -> str:
    """A small round spider with eight bent legs, cat ears, two shiny eyes and (optionally) blush."""
    legs = []
    for side in (-1, 1):
        for i, (ang, bend) in enumerate(((-40, -30), (-10, -14), (15, 10), (40, 28))):
            a = math.radians(ang)
            kx = cx + side * 26 * s * math.cos(a)
            ky = cy + 26 * s * math.sin(a) - 12 * s
            fx = cx + side * (40 + 3 * i) * s * math.cos(a)
            fy = cy + 40 * s * math.sin(a) + bend * s * 0.3 + 10 * s
            legs.append(f"M{cx:.1f} {cy:.1f} Q{kx:.1f} {ky:.1f} {fx:.1f} {fy:.1f}")
    return (
        f'<path d="{" ".join(legs)}" fill="none" stroke="{body}" stroke-width="{6 * s:.1f}" stroke-linecap="round"/>'
        f'<ellipse cx="{cx:.1f}" cy="{cy + 6 * s:.1f}" rx="{20 * s:.1f}" ry="{18 * s:.1f}" fill="{body}"/>'
        f'<circle cx="{cx:.1f}" cy="{cy - 12 * s:.1f}" r="{13 * s:.1f}" fill="{body}"/>'
        # Cat ears: the otaku touch.
        f'<path d="M{cx - 12 * s:.1f} {cy - 17 * s:.1f} L{cx - 15 * s:.1f} {cy - 33 * s:.1f} L{cx - 3 * s:.1f} {cy - 24 * s:.1f} Z '
        f'M{cx + 12 * s:.1f} {cy - 17 * s:.1f} L{cx + 15 * s:.1f} {cy - 33 * s:.1f} L{cx + 3 * s:.1f} {cy - 24 * s:.1f} Z" '
        f'fill="{body}" stroke="{body}" stroke-width="{2 * s:.1f}" stroke-linejoin="round"/>'
        f'<circle cx="{cx - 5 * s:.1f}" cy="{cy - 14 * s:.1f}" r="{4 * s:.1f}" fill="{eye}"/>'
        f'<circle cx="{cx + 5 * s:.1f}" cy="{cy - 14 * s:.1f}" r="{4 * s:.1f}" fill="{eye}"/>'
        f'<path d="M{cx - 9 * s:.1f} {cy + 2 * s:.1f} q{4 * s:.1f} {-6 * s:.1f} {9 * s:.1f} {-6 * s:.1f}" '
        f'fill="none" stroke="#ffffff" stroke-width="{3 * s:.1f}" stroke-linecap="round" opacity="0.6"/>'
        + (
            f'<ellipse cx="{cx - 9 * s:.1f}" cy="{cy - 7 * s:.1f}" rx="{3.2 * s:.1f}" ry="{2 * s:.1f}" fill="{blush}"/>'
            f'<ellipse cx="{cx + 9 * s:.1f}" cy="{cy - 7 * s:.1f}" rx="{3.2 * s:.1f}" ry="{2 * s:.1f}" fill="{blush}"/>'
            if blush
            else ""
        )
    )


def badge(cx: float, cy: float, r: float, sticker: bool = True) -> str:
    """Scalloped badge holding a web with a spider hanging from its top thread, inked like the letters."""
    ring, inner = scallop(cx, cy, r), scallop(cx, cy, r * 0.8, amp=r * 0.04)
    disc = scallop(cx, cy, r + 22, amp=0)
    s = []
    if sticker:
        s += [
            f'<path d="{disc}" fill="{INK}" stroke="{INK}" stroke-width="16" transform="translate(8 12)"/>',
            f'<path d="{disc}" fill="{INK}" stroke="{INK}" stroke-width="16"/>',
            f'<path d="{disc}" fill="{PAPER}"/>',
        ]
    hx, hy, k = cx - r * 0.5, cy - r * 0.22, r * 0.16
    s += [
        f'<path d="{ring}" fill="{DEPTH}" stroke="{DEPTH}" stroke-width="6" {J} transform="translate(0 9)"/>',
        f'<path d="{ring}" fill="{LINE}" stroke="{LINE}" stroke-width="6" {J}/>',
        f'<path d="{inner}" fill="{FILL}" stroke="{PAPER}" stroke-width="5" {J}/>',
        f'<path d="{inner}" fill="url(#tone)" mask="url(#lower)" opacity="0.55"/>',
        f'<path d="{web(cx, cy, r * 0.66)}" fill="none" stroke="#ffffff" stroke-width="{max(2.5, r * 0.035):.1f}" '
        'stroke-linecap="round" opacity="0.95"/>',
        f'<path d="M{cx + r * 0.12:.1f} {cy - r * 0.66:.1f} L{cx + r * 0.12:.1f} {cy + r * 0.02:.1f}" '
        f'stroke="{DEPTH}" stroke-width="{max(2, r * 0.03):.1f}"/>',
        spider(cx + r * 0.12, cy + r * 0.2, r / 120),
        # The letters' highlight: a short curve and a dot.
        f'<path d="M{hx:.1f} {hy + k:.1f} Q{hx:.1f} {hy:.1f} {hx + k:.1f} {hy - k * 0.35:.1f}" fill="none" '
        f'stroke="{GLOSS}" stroke-width="{max(5, r * 0.07):.1f}" stroke-linecap="round"/>',
        f'<circle cx="{hx:.1f}" cy="{hy + k * 1.55:.1f}" r="{max(2.6, r * 0.04):.1f}" fill="{GLOSS}"/>',
    ]
    return "\n".join(s)


def star_sticker(cx: float, cy: float, r: float) -> str:
    p = star(cx, cy, r)
    return "\n".join(
        [
            f'<path d="{p}" fill="{INK}" stroke="{INK}" stroke-width="44" {J} transform="translate(6 9)"/>',
            f'<path d="{p}" fill="{INK}" stroke="{INK}" stroke-width="44" {J}/>',
            f'<path d="{p}" fill="{PAPER}" stroke="{PAPER}" stroke-width="30" {J}/>',
            f'<path d="{p}" fill="{DEPTH}" stroke="{DEPTH}" stroke-width="8" {J} transform="translate(0 5)"/>',
            f'<path d="{p}" fill="{FILL}" stroke="{LINE}" stroke-width="8" {J}/>',
        ]
    )


# ---- output ------------------------------------------------------------------------
def svg(w: float, h: float, body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
        f'width="{w:.0f}" height="{h:.0f}">\n{body}\n</svg>\n'
    )


# ---- assets --------------------------------------------------------------------------
def wordmark(latin: Glyphs, kana: Glyphs) -> tuple[str, float, float]:
    """The full logo: inked ``otakrawl``, a katakana sound effect and the web badge."""
    letters = latin.run(WORD, 190, 70, 250, tracking=6)
    moves = [(-4, 4), (3, -3), (-2, 3), (3, -4), (-3, 2), (2, -3), (-3, 3), (3, -2)]
    x0, _, x1, _ = span(letters)
    kanas = kana.run(KANA, 66, 0, 0, tracking=2)
    k0 = span(kanas)[0]
    kx = x0 + 150 - k0
    kanas = kana.run(KANA, 66, kx, 372, tracking=2)
    kk0, ky0, kk1, ky1 = span(kanas)
    kcx, kcy = (kk0 + kk1) / 2, (ky0 + ky1) / 2
    W, H = x1 + 190, 430
    body = "\n".join(
        [
            defs(),
            inked(letters, moves, line=15, pad=30, depth=11, ink=16),
            f'<g transform="translate({kcx:.1f} {kcy:.1f}) skewX(-12) translate({-kcx:.1f} {-kcy:.1f})">'
            + ticks(kk0 - 16, kcy, 1.0)
            + inked(
                kanas,
                [(0, 0)] * len(kanas),
                line=9,
                pad=14,
                depth=5,
                ink=12,
                shadow=(6, 8),
                fill=LINE,
                edge=LINE,
                tone=False,
                shine=False,
            )
            + "</g>",
            badge(x1 + 90, 250, 70),
        ]
    )
    return body, W, H


def mark(latin: Glyphs, flat: bool = False) -> str:
    """Square icon: one inked ``o`` with the web badge and a star."""
    c = latin.run("o", 520, 0, 0)[0]
    dx, dy = 230 - c["cx"], 220 - c["cy"]
    c = latin.run("o", 520, dx, dy)
    if flat:
        o = inked(c, [(0, 0)], line=22, pad=0, depth=14, ink=0, shadow=(0, 0))
        # No ink or keyline round the flat mark: blank out those passes.
        for colour in (INK, PAPER):
            o = o.replace(f'fill="{colour}" stroke="{colour}" stroke-width="22"', 'fill="none" stroke="none"')
    else:
        o = inked(c, [(0, 0)], line=22, pad=50, depth=14, ink=20, shadow=(10, 14))
        # The fat ink and keyline strokes fill the counter; paint it back like the logo's counters.
        hole = "M" + c[0]["d"].split("M")[2]
        o += f'<path d="{hole}" fill="{DEPTH}" stroke="{LINE}" stroke-width="22" {J}/>'
    body = f'<g transform="rotate(-8 256 256)">{o}</g>\n{badge(380, 380, 92, sticker=not flat)}'
    if not flat:
        body += "\n" + star_sticker(420, 92, 26)
    return svg(
        512, 512, f'{defs()}<g transform="translate(256 256) scale(0.9) translate(-256 -256)">{body}</g>'
    )


def banner(word: str, ww: float, wh: float) -> str:
    """README banner: a manga panel with focus lines, crawl-graph webs and halftone corners."""
    BW, BH = 2400, 1260
    rnd = random.Random(7)
    scale = min(1.9, (BW - 420) / ww)
    tx, ty = (BW - ww * scale) / 2, (BH - wh * scale) / 2 - 10
    cx, cy = BW / 2, BH / 2

    # Focus lines: thin wedges aimed at the wordmark, leaving its middle clear.
    rays = []
    for _ in range(170):
        a = rnd.uniform(0, 2 * math.pi)
        r0 = rnd.uniform(0.78, 1.15)
        w = rnd.uniform(0.004, 0.014)
        ox, oy = 1700 * math.cos(a), 1700 * math.sin(a)
        ix, iy = r0 * 820 * math.cos(a), r0 * 470 * math.sin(a)
        px, py = -math.sin(a) * w * 1700, math.cos(a) * w * 1700
        rays.append(
            f"M{cx + ix:.0f} {cy + iy:.0f} L{cx + ox + px:.0f} {cy + oy + py:.0f} L{cx + ox - px:.0f} {cy + oy - py:.0f} Z"
        )

    def crawl_web(ox: float, oy: float, a0: float, a1: float, r: float, rings: int, spokes: int) -> str:
        """A web as a link graph: knots where silk crosses are pages, a few already visited."""
        angs = [math.radians(a0 + (a1 - a0) * i / (spokes - 1)) for i in range(spokes)]
        lines, knots = [], []
        for a in angs:
            lines.append(f"M{ox:.0f} {oy:.0f} L{ox + r * math.cos(a):.0f} {oy + r * math.sin(a):.0f}")
        for k in range(1, rings + 1):
            rr = r * k / rings
            pts = [(ox + rr * math.cos(a), oy + rr * math.sin(a)) for a in angs]
            seg = [f"M{pts[0][0]:.0f} {pts[0][1]:.0f}"]
            for (ax, ay), (bx, by) in itertools.pairwise(pts):
                mx, my = (ax + bx) / 2, (ay + by) / 2
                seg.append(f"Q{mx + (ox - mx) * 0.12:.0f} {my + (oy - my) * 0.12:.0f} {bx:.0f} {by:.0f}")
            lines.append(" ".join(seg))
            for x, y in pts:
                hit = rnd.random() < 0.28
                knots.append(
                    f'<circle cx="{x:.0f}" cy="{y:.0f}" r="{9 if hit else 7}" '
                    + (f'fill="{LINE}" fill-opacity="0.55" stroke="none"/>' if hit else 'fill="none"/>')
                )
        return (
            f'<path d="{" ".join(lines)}" fill="none" stroke-width="4"/>'
            f'<g stroke-width="4">{"".join(knots)}</g>'
        )

    def halftone(ox: float, oy: float, reach: float) -> str:
        dots, step = [], 28
        for gy in range(0, BH + step, step):
            for gx in range(0, BW + step, step):
                x, y = gx + (step / 2 if (gy // step) % 2 else 0), gy
                t = 1 - math.hypot(x - ox, y - oy) / reach
                if t > 0.06:
                    dots.append(f'<circle cx="{x:.0f}" cy="{y:.0f}" r="{11 * t**1.2:.1f}"/>')
        return "".join(dots)

    body = f'''<defs>
<linearGradient id="bg" x1="0" y1="0" x2="0.35" y2="1">
<stop offset="0" stop-color="#140c18"/><stop offset="0.55" stop-color="#2b1631"/><stop offset="1" stop-color="#7a1d52"/>
</linearGradient>
<radialGradient id="glow" cx="0.5" cy="0.5" r="0.5">
<stop offset="0" stop-color="{LINE}" stop-opacity="0.32"/><stop offset="1" stop-color="{LINE}" stop-opacity="0"/>
</radialGradient>
<clipPath id="r"><rect width="{BW}" height="{BH}" rx="120"/></clipPath>
</defs>
<g clip-path="url(#r)">
<rect width="{BW}" height="{BH}" fill="url(#bg)"/>
<g fill="{LINE}" fill-opacity="0.30">{halftone(BW, 0, 900)}{halftone(0, BH, 900)}</g>
<path d="{" ".join(rays)}" fill="#ffffff" fill-opacity="0.07"/>
<ellipse cx="{cx}" cy="{cy}" rx="1050" ry="520" fill="url(#glow)"/>
<g stroke="#ffffff" stroke-opacity="0.16">{crawl_web(-30, -30, 0, 90, 560, 5, 6)}{crawl_web(BW + 30, BH + 30, 180, 270, 560, 5, 6)}</g>
<g transform="translate({tx:.0f} {ty:.0f}) scale({scale:.3f})">{word}</g>
<rect x="34" y="34" width="{BW - 68}" height="{BH - 68}" rx="92" fill="none" stroke="#ffffff" stroke-opacity="0.18" stroke-width="6"/>
</g>'''
    return svg(BW, BH, body)


def render_png(svg_path: Path, png_path: Path, scale: float, channel: str | None) -> None:
    from playwright.sync_api import sync_playwright

    text = svg_path.read_text("utf-8")
    head = text[: text.index(">")]
    w = float(head.split('width="')[1].split('"')[0])
    h = float(head.split('height="')[1].split('"')[0])
    with sync_playwright() as p:
        browser = p.chromium.launch(channel=channel) if channel else p.chromium.launch()
        page = browser.new_page(viewport={"width": int(w), "height": int(h)}, device_scale_factor=scale)
        page.set_content(f'<html><body style="margin:0;background:transparent">{text}</body></html>')
        page.screenshot(
            path=str(png_path), omit_background=True, clip={"x": 0, "y": 0, "width": w, "height": h}
        )
        browser.close()


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--latin", required=True, help="Fredoka variable or Bold TTF")
    ap.add_argument("--kana", required=True, help="M PLUS Rounded 1c Black TTF")
    ap.add_argument("--out", default="assets/brand")
    ap.add_argument("--png", action="store_true", help="also render PNGs with Playwright")
    ap.add_argument("--channel", default=None, help="Playwright browser channel, e.g. msedge or chrome")
    args = ap.parse_args()

    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    latin, kana = Glyphs(args.latin, wght=700), Glyphs(args.kana)

    word, ww, wh = wordmark(latin, kana)
    files = {
        "logo.svg": svg(ww, wh, word),
        "mark.svg": mark(latin),
        "mark-flat.svg": mark(latin, flat=True),
        "banner.svg": banner(word, ww, wh),
    }
    for name, text in files.items():
        (out / name).write_text(text, "utf-8")
    if args.png:
        for name, scale in (("logo", 2), ("mark", 1), ("banner", 1)):
            render_png(out / f"{name}.svg", out / f"{name}.png", scale, args.channel)
    print("wrote", ", ".join(sorted(p.name for p in out.iterdir())))


if __name__ == "__main__":
    main()
