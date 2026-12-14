"""Generate otakrawl's sticker-style brand art: logo, mark and README banner.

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
import math
from pathlib import Path

FILL, LINE, DEPTH, GLOSS = "#ffb0d9", "#ee4c9b", "#a01f63", "#ffffff"
STICKER, SHADOW = "#ffffff", "#3a3d44"
WORD, KANA = "otakrawl", "オタクロール"  # otaku + crawl, sharing the ク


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
            name = self.cmap[ord(ch)]
            glyph = self.gs[name]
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


def width(glyphs: list[dict]) -> tuple[float, float]:
    return min(g["box"][0] for g in glyphs), max(g["box"][2] for g in glyphs)


# ---- shapes ------------------------------------------------------------------------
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
    """Scalloped badge holding a web with a spider hanging from its top thread."""
    ring, inner = scallop(cx, cy, r), scallop(cx, cy, r * 0.8, amp=r * 0.04)
    s = []
    if sticker:
        s.append(f'<path d="{scallop(cx, cy, r + 22, amp=0)}" fill="{SHADOW}" transform="translate(8 14)"/>')
        s.append(f'<path d="{scallop(cx, cy, r + 22, amp=0)}" fill="{STICKER}"/>')
    s += [
        f'<path d="{ring}" fill="#7d8494" transform="translate(0 9)"/>',
        f'<path d="{ring}" fill="#d4d7e0" stroke="#7d8494" stroke-width="6" stroke-linejoin="round"/>',
        f'<path d="{inner}" fill="{FILL}" stroke="{LINE}" stroke-width="6" stroke-linejoin="round"/>',
        f'<path d="{web(cx, cy, r * 0.66)}" fill="none" stroke="#ffffff" stroke-width="{max(2.5, r * 0.035):.1f}" '
        'stroke-linecap="round" opacity="0.95"/>',
        f'<path d="M{cx + r * 0.12:.1f} {cy - r * 0.66:.1f} L{cx + r * 0.12:.1f} {cy + r * 0.02:.1f}" '
        f'stroke="{DEPTH}" stroke-width="{max(2, r * 0.03):.1f}"/>',
        spider(cx + r * 0.12, cy + r * 0.2, r / 120),
        f'<path d="M{cx - r * 0.55:.1f} {cy - r * 0.3:.1f} q{r * 0.12:.1f} {-r * 0.22:.1f} {r * 0.32:.1f} {-r * 0.3:.1f}" '
        'fill="none" stroke="#ffffff" stroke-width="7" stroke-linecap="round" opacity="0.9"/>',
    ]
    return "\n".join(s)


def star_sticker(cx: float, cy: float, r: float) -> str:
    p = star(cx, cy, r)
    return "\n".join(
        [
            f'<path d="{p}" fill="{SHADOW}" stroke="{SHADOW}" stroke-width="30" stroke-linejoin="round" transform="translate(5 9)"/>',
            f'<path d="{p}" fill="{STICKER}" stroke="{STICKER}" stroke-width="30" stroke-linejoin="round"/>',
            f'<path d="{p}" fill="{DEPTH}" stroke="{DEPTH}" stroke-width="8" stroke-linejoin="round" transform="translate(0 5)"/>',
            f'<path d="{p}" fill="{FILL}" stroke="{LINE}" stroke-width="8" stroke-linejoin="round"/>',
        ]
    )


# ---- bubble letters ------------------------------------------------------------------
def tilt(g: dict, rot: float, dy: float) -> str:
    return f"translate(0 {dy}) rotate({rot} {g['cx']:.1f} {g['cy']:.1f})"


def bubble(
    glyphs: list[dict],
    jitter: list[tuple[float, float]],
    *,
    line: float,
    pad: float,
    depth: float,
    sticker: bool = True,
    gloss: bool = True,
    fill: str = FILL,
    edge: str = LINE,
    deep: str = DEPTH,
) -> str:
    """Sticker back (shadow + white edge) under every glyph first, then the glossy letters."""

    def each(fmt: str) -> str:
        return "".join(
            f'<g transform="{tilt(g, r, dy)}">{fmt.format(d=g["d"])}</g>'
            for g, (r, dy) in zip(glyphs, jitter, strict=False)
        )

    j = 'stroke-linejoin="round"'
    out = []
    if sticker:
        out.append(
            each(
                f'<path d="{{d}}" fill="{SHADOW}" stroke="{SHADOW}" stroke-width="{line + pad + 8}" {j} '
                'transform="translate(7 12)"/>'
            )
        )
        out.append(
            each(f'<path d="{{d}}" fill="{STICKER}" stroke="{STICKER}" stroke-width="{line + pad}" {j}/>')
        )
    out.append(
        each(
            f'<path d="{{d}}" fill="{deep}" stroke="{deep}" stroke-width="{line}" {j} '
            f'transform="translate(0 {depth})"/>'
            f'<path d="{{d}}" fill="{edge}" stroke="{edge}" stroke-width="{line}" {j}/>'
            f'<path d="{{d}}" fill="{fill}"/>'
        )
    )
    if gloss:
        shine = []
        for g, (r, dy) in zip(glyphs, jitter, strict=False):
            x0, y0, x1, y1 = g["box"]
            w, h = x1 - x0, y1 - y0
            x, y = x0 + w * 0.2, y0 + h * 0.16
            shine.append(
                f'<g transform="{tilt(g, r, dy)}"><path d="M{x:.1f} {y + h * 0.12:.1f} l0 {-h * 0.08:.1f}" '
                f'stroke="{GLOSS}" stroke-width="{max(5, line * 0.4):.1f}" stroke-linecap="round" '
                'opacity="0.9"/></g>'
            )
        out.append("".join(shine))
    return "\n".join(out)


def svg(w: float, h: float, body: str) -> str:
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {w:.0f} {h:.0f}" '
        f'width="{w:.0f}" height="{h:.0f}">\n{body}\n</svg>\n'
    )


# ---- assets --------------------------------------------------------------------------
def wordmark(latin: Glyphs, kana: Glyphs) -> tuple[str, float, float]:
    """The full logo: bubbly ``otakrawl``, katakana under it, a web badge and two stars."""
    letters = latin.run(WORD, 190, 70, 230, tracking=4)
    jitter = [(-6, 2), (4, -4), (-3, 4), (5, -3), (-4, 2), (3, -4), (-5, 3), (4, -2), (-3, 3)]
    x0, x1 = width(letters)
    kanas = kana.run(KANA, 62, 0, 0)
    k0, k1 = width(kanas)
    kx, ky = (x0 + x1) / 2 - (k0 + k1) / 2 - 40, 330
    kanas = kana.run(KANA, 62, kx, ky)
    W = x1 + 190
    body = "\n".join(
        [
            bubble(letters, jitter, line=15, pad=46, depth=10),
            star_sticker(x0 + 30, 56, 22),
            star_sticker(x1 - 20, 60, 16),
            bubble(kanas, [(0, 0)] * len(kanas), line=10, pad=22, depth=5, gloss=False, fill=LINE, edge=LINE),
            badge(x1 + 90, 250, 70),
        ]
    )
    return body, W, 380


def mark(latin: Glyphs, flat: bool = False) -> str:
    """Square icon: one bubble ``o`` and the web badge."""
    c = latin.run("o", 520, 0, 0)[0]
    dx, dy = 230 - c["cx"], 220 - c["cy"]
    c = latin.run("o", 520, dx, dy)
    body = (
        f'<g transform="rotate(-8 256 256)">'
        f"{bubble(c, [(0, 0)], line=22, pad=0 if flat else 70, depth=14, sticker=not flat)}</g>\n"
        f"{badge(380, 380, 92, sticker=not flat)}"
    )
    if not flat:
        body += "\n" + star_sticker(420, 92, 26)
    return svg(512, 512, f'<g transform="translate(256 256) scale(0.9) translate(-256 -256)">{body}</g>')


def banner(word: str, ww: float, wh: float) -> str:
    """README banner: the wordmark on a dark-to-sakura gradient with a faint icon pattern."""
    BW, BH = 2400, 1260

    def p_web(x: float, y: float) -> str:
        return f'<path d="{web(x, y, 52, rings=3)}" fill="none" stroke-width="7" stroke-linecap="round"/>'

    def p_spider(x: float, y: float) -> str:
        # Solid silhouette: explicit strokes inside would ignore the pattern's stroke-opacity.
        return (
            f'<path d="M{x} {y - 80} L{x} {y - 14}" stroke-width="7"/>'
            f'<g opacity="0.09" stroke-opacity="1">'
            f"{spider(x, y, 1.2, body='#ffffff', eye='#25172a', blush=None)}</g>"
        )

    def p_speech(x: float, y: float) -> str:
        """A manga speech bubble shouting "!"."""
        return (
            f'<g fill="none" stroke-width="8" stroke-linecap="round" stroke-linejoin="round">'
            f'<path d="M{x - 18} {y + 34} L{x - 34} {y + 62} L{x + 4} {y + 38}"/>'
            f'<ellipse cx="{x}" cy="{y}" rx="58" ry="42"/>'
            f'<path d="M{x} {y - 22} V{y + 6} M{x} {y + 20} V{y + 21}"/></g>'
        )

    def p_sakura(x: float, y: float) -> str:
        """A five-petal cherry blossom, each petal notched at the tip."""
        petal = "M0 0 C-22 -18 -20 -44 -8 -52 L0 -44 L8 -52 C20 -44 22 -18 0 0 Z"
        petals = "".join(
            f'<path d="{petal}" transform="translate({x} {y}) rotate({72 * i})"/>' for i in range(5)
        )
        return (
            f'<g fill="none" stroke-width="7" stroke-linejoin="round">{petals}'
            f'<circle cx="{x}" cy="{y}" r="7"/></g>'
        )

    def p_star(x: float, y: float) -> str:
        return (
            f'<path d="{star(x, y, 40, inner=0.48)}" fill="none" stroke-width="8" stroke-linejoin="round"/>'
        )

    def p_sparkle(x: float, y: float) -> str:
        r = 38
        return (
            f'<path d="M{x} {y - r} Q{x} {y} {x + r} {y} Q{x} {y} {x} {y + r} Q{x} {y} {x - r} {y} '
            f'Q{x} {y} {x} {y - r} Z" fill="none" stroke-width="8" stroke-linejoin="round"/>'
        )

    pattern = [p_web, p_speech, p_star, p_spider, p_sakura, p_sparkle]
    icons, k = [], 0
    for row in range(6):
        for col in range(9):
            x = col * 290 + (145 if row % 2 else 0)
            y = row * 230 + 90
            icons.append(
                f'<g transform="rotate({(-14, 9, -6, 12)[k % 4]} {x} {y})">{pattern[k % 6](x, y)}</g>'
            )
            k += 5
    scale = min(1.95, (BW - 360) / ww)
    tx, ty = (BW - ww * scale) / 2, (BH - wh * scale) / 2 + 10
    body = f'''<defs>
<linearGradient id="bg" x1="0" y1="0" x2="0" y2="1">
<stop offset="0" stop-color="#111113"/><stop offset="0.45" stop-color="#25172a"/><stop offset="1" stop-color="#a3266b"/>
</linearGradient>
<clipPath id="r"><rect width="{BW}" height="{BH}" rx="120"/></clipPath>
</defs>
<g clip-path="url(#r)">
<rect width="{BW}" height="{BH}" fill="url(#bg)"/>
<g stroke="#ffffff" stroke-opacity="0.09">{"".join(icons)}</g>
<g transform="translate({tx:.0f} {ty:.0f}) scale({scale:.3f})">{word}</g>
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
