"""Render the gold Club 55 medallion used at the top of the unveiling email.

The output is committed as club55/assets/email-crest.png, so this only needs to
run again if the design changes. Any high-contrast serif works; the committed
image used Bodoni.

    python scripts/make_email_crest.py --serif BOD_R.TTF --serif-bold BOD_B.TTF
"""

from __future__ import annotations

import argparse
import math
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter, ImageFont

OUT = Path(__file__).resolve().parent.parent / "club55" / "assets" / "email-crest.png"
SIZE = 1200  # drawn large, saved at 600px for crisp retina display at 220-300px
FINAL = 600
GREEN = (16, 36, 27, 255)
GREEN_DEEP = (10, 24, 18, 255)


def gold_texture(w: int, h: int) -> Image.Image:
    """Diagonal metallic gold: dark bronze -> pale highlight bands -> warm gold."""
    stops = [
        (0.00, (122, 88, 34)),
        (0.18, (214, 178, 98)),
        (0.30, (248, 232, 170)),
        (0.42, (196, 156, 72)),
        (0.58, (140, 102, 40)),
        (0.72, (232, 204, 130)),
        (0.84, (250, 238, 186)),
        (1.00, (150, 110, 44)),
    ]

    def color_at(t: float) -> tuple[int, int, int]:
        for (t0, c0), (t1, c1) in zip(stops, stops[1:]):
            if t <= t1:
                k = (t - t0) / (t1 - t0) if t1 > t0 else 0
                return tuple(round(a + (b - a) * k) for a, b in zip(c0, c1))  # type: ignore[return-value]
        return stops[-1][1]

    line = Image.new("RGB", (w + h, 1))
    px = line.load()
    for x in range(w + h):
        px[x, 0] = color_at(x / (w + h - 1))
    tex = Image.new("RGB", (w, h))
    for y in range(h):
        tex.paste(line.crop((y, 0, y + w, 1)), (0, y))
    return tex


def centered_text(draw: ImageDraw.ImageDraw, cx: float, cy: float, text: str, font, spacing: float = 0) -> None:
    if not spacing:
        bbox = draw.textbbox((0, 0), text, font=font)
        draw.text((cx - (bbox[0] + bbox[2]) / 2, cy - (bbox[1] + bbox[3]) / 2), text, font=font, fill=255)
        return
    widths = [draw.textlength(ch, font=font) for ch in text]
    total = sum(widths) + spacing * (len(text) - 1)
    bbox = draw.textbbox((0, 0), text, font=font)
    x = cx - total / 2
    for ch, w in zip(text, widths):
        draw.text((x, cy - (bbox[1] + bbox[3]) / 2), ch, font=font, fill=255)
        x += w + spacing


def pip(draw: ImageDraw.ImageDraw, x: float, y: float, r: float) -> None:
    draw.ellipse([x - r, y - r, x + r, y + r], fill=255)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--serif", required=True)
    ap.add_argument("--serif-bold", required=True)
    args = ap.parse_args()

    c = SIZE / 2
    base = Image.new("RGBA", (SIZE, SIZE), (0, 0, 0, 0))

    # Soft gold glow behind the medallion
    glow = Image.new("L", (SIZE, SIZE), 0)
    ImageDraw.Draw(glow).ellipse([60, 60, SIZE - 60, SIZE - 60], fill=120)
    glow = glow.filter(ImageFilter.GaussianBlur(40))
    base.paste(Image.new("RGBA", (SIZE, SIZE), (214, 178, 98, 255)), (0, 0), glow.point(lambda v: v // 3))

    # Green enamel disc with a darker inner field
    disc = ImageDraw.Draw(base)
    disc.ellipse([90, 90, SIZE - 90, SIZE - 90], fill=GREEN)
    disc.ellipse([250, 250, SIZE - 250, SIZE - 250], fill=GREEN_DEEP)

    mask = Image.new("L", (SIZE, SIZE), 0)
    m = ImageDraw.Draw(mask)
    # Outer rings
    m.ellipse([90, 90, SIZE - 90, SIZE - 90], outline=255, width=18)
    m.ellipse([128, 128, SIZE - 128, SIZE - 128], outline=255, width=4)
    m.ellipse([250, 250, SIZE - 250, SIZE - 250], outline=255, width=6)
    m.ellipse([268, 268, SIZE - 268, SIZE - 268], outline=255, width=2)

    # Fifty-five pips around the band, one for each year
    ring_r = (SIZE / 2 - 128 + SIZE / 2 - 250) / 2 + 2
    for i in range(55):
        a = -math.pi / 2 + 2 * math.pi * i / 55
        r = 11 if i % 5 == 0 else 7
        pip(m, c + ring_r * math.cos(a), c + ring_r * math.sin(a), r)

    serif = ImageFont.truetype(args.serif, 74)
    serif_big = ImageFont.truetype(args.serif_bold, 300)
    serif_small = ImageFont.truetype(args.serif, 44)

    centered_text(m, c, 400, "CLUB", serif, spacing=26)
    centered_text(m, c, 610, "55", serif_big)
    # Thin rules either side of the year
    m.rectangle([c - 290, 788, c - 170, 791], fill=255)
    m.rectangle([c + 170, 788, c + 290, 791], fill=255)
    centered_text(m, c, 790, "MMXXVI", serif_small, spacing=8)

    # Double-five domino pips flanking the numerals
    for side in (-1, 1):
        x0 = c + side * 238
        for dx, dy in ((-22, -22), (22, -22), (0, 0), (-22, 22), (22, 22)):
            pip(m, x0 + dx, 610 + dy, 8)

    gold = gold_texture(SIZE, SIZE).convert("RGBA")
    base.paste(gold, (0, 0), mask)

    out = base.resize((FINAL, FINAL), Image.Resampling.LANCZOS)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    out.save(OUT, optimize=True)
    print(f"wrote {OUT} ({OUT.stat().st_size // 1024} KB)")


if __name__ == "__main__":
    main()
