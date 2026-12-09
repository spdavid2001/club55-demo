"""576px monochrome thermal ticket renderer (Pillow + Atkinson dithering)."""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date
import io
from pathlib import Path
import unicodedata

from PIL import ExifTags, Image, ImageDraw, ImageFont, ImageOps

try:
    from pillow_heif import register_heif_opener

    register_heif_opener()
except ImportError:
    pass

from .news import NewsItem
from .puzzles import MiniSudoku, sudoku_for_date
from .weather import DEFAULT_WEATHER, WeatherSummary

TICKET_WIDTH = 576
MARGIN = 35
CONTENT_WIDTH = TICKET_WIDTH - 2 * MARGIN  # 506 px

FONTS_DIR = Path(__file__).parent / "fonts"

# Photos may use the full printable width (72 mm) and up to ~9 cm of height.
PHOTO_MAX_WIDTH = TICKET_WIDTH  # 576 px
PHOTO_MAX_HEIGHT = 720  # px at 203 dpi, about 9 cm

_DAYS_ES = ("Lunes", "Martes", "Miércoles", "Jueves", "Viernes", "Sábado", "Domingo")
_DAYS_EN = ("Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday")
_MONTHS_ES = (
    "",
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
)
_MONTHS_EN = (
    "",
    "January",
    "February",
    "March",
    "April",
    "May",
    "June",
    "July",
    "August",
    "September",
    "October",
    "November",
    "December",
)

_REL_LABELS = {
    "family": ("Familia", "Family"),
    "friend": ("Amigo", "Friend"),
    "other": ("Querido", "Close circle"),
}

_CREST_GLYPHS = {
    "C": ("01111", "11000", "11000", "11000", "11000", "11000", "01111"),
    "L": ("11000", "11000", "11000", "11000", "11000", "11000", "11111"),
    "U": ("11011", "11011", "11011", "11011", "11011", "11011", "01110"),
    "B": ("11110", "11011", "11011", "11110", "11011", "11011", "11110"),
    "5": ("11111", "11000", "11000", "11110", "00011", "00011", "11110"),
}

_DOMINO_PIPS = (
    (),
    ((1, 1),),
    ((0, 0), (2, 2)),
    ((0, 0), (1, 1), (2, 2)),
    ((0, 0), (2, 0), (0, 2), (2, 2)),
    ((0, 0), (2, 0), (1, 1), (0, 2), (2, 2)),
    ((0, 0), (2, 0), (0, 1), (2, 1), (0, 2), (2, 2)),
)


@dataclass(frozen=True)
class TicketPayload:
    name: str
    relationship: str  # "family" | "friend" | "other"
    relationship_detail: str = ""
    language: str = "es"  # "es" | "en"
    memory: str = ""
    year_place: str = ""
    photo_png: bytes | None = None  # already dithered 1-bit PNG or raw image bytes
    ticket_date: date | None = None
    weather: WeatherSummary = DEFAULT_WEATHER
    puzzle: MiniSudoku | None = None
    memory_index: int = 1
    memory_total: int = 1
    ticket_number: int = 1
    news: tuple[NewsItem, ...] = ()


def _load_font(size: int, *, bold: bool = False) -> ImageFont.FreeTypeFont | ImageFont.ImageFont:
    filename = "LiberationSansNarrow-Bold.ttf" if bold else "LiberationMono-Regular.ttf"
    path = FONTS_DIR / filename
    if path.exists():
        return ImageFont.truetype(str(path), size)
    return ImageFont.load_default()


def atkinson_dither(img: Image.Image) -> Image.Image:
    """Apply Atkinson error diffusion to a grayscale image, returning mode='1'."""
    gray = img.convert("L")
    w, h = gray.size
    buf = [float(p) for p in gray.tobytes()]
    out = bytearray(w * h)
    for y in range(h):
        row = y * w
        for x in range(w):
            idx = row + x
            old = buf[idx]
            new = 0 if old < 138 else 255
            out[idx] = new
            err = (old - new) * 0.125
            if x + 1 < w:
                buf[idx + 1] += err
            if x + 2 < w:
                buf[idx + 2] += err
            if y + 1 < h:
                nrow = row + w
                if x > 0:
                    buf[nrow + x - 1] += err
                buf[nrow + x] += err
                if x + 1 < w:
                    buf[nrow + x + 1] += err
            if y + 2 < h:
                buf[row + 2 * w + x] += err
    res = Image.frombytes("L", (w, h), bytes(out))
    return res.convert("1", dither=Image.Dither.NONE)


MAX_PHOTO_PIXELS = 25_000_000  # 25 MP cap to prevent decompression bombs
Image.MAX_IMAGE_PIXELS = MAX_PHOTO_PIXELS


def photo_to_color_jpeg(raw: bytes) -> bytes:
    """Keep an upright JPEG as uploaded and convert other image formats for email."""
    with Image.open(io.BytesIO(raw)) as img:
        if img.format == "JPEG" and img.getexif().get(ExifTags.Base.Orientation, 1) == 1:
            return raw
        color = ImageOps.exif_transpose(img).convert("RGBA")
        color.thumbnail((1200, 1200))
        background = Image.new("RGB", color.size, "white")
        background.paste(color, mask=color.getchannel("A"))
        with io.BytesIO() as output:
            background.save(output, format="JPEG", quality=90)
            return output.getvalue()


def dither_photo_to_1bit_png(
    raw_bytes: bytes, *, max_width: int = PHOTO_MAX_WIDTH, max_height: int = PHOTO_MAX_HEIGHT
) -> bytes:
    """Auto-orient, resize, contrast-boost, and Atkinson-dither a photo to 1-bit PNG."""
    with Image.open(io.BytesIO(raw_bytes)) as opened:
        if opened.width * opened.height > MAX_PHOTO_PIXELS:
            raise ValueError("Image resolution exceeds 25 MP limit")
        img = ImageOps.exif_transpose(opened).convert("RGB")
    scale = min(max_width / img.width, max_height / img.height, 1.0)
    new_w = max(8, int(round(img.width * scale)))
    new_h = max(8, int(round(img.height * scale)))
    img = img.resize((new_w, new_h), Image.Resampling.LANCZOS)
    gray = ImageOps.autocontrast(img.convert("L"), cutoff=2)
    dithered = atkinson_dither(gray)
    out = io.BytesIO()
    dithered.save(out, format="PNG", optimize=True)
    return out.getvalue()


def _draw_domino(draw: ImageDraw.ImageDraw, a: int, b: int, x: int, y: int, w: int = 74) -> None:
    h = int(round(w * 0.52))
    draw.rectangle([x, y, x + w, y + h], outline=0, width=2, fill=255)
    draw.line([(x + w // 2, y + 3), (x + w // 2, y + h - 3)], fill=0, width=2)
    for half, n in enumerate((a, b)):
        for dx, dy in _DOMINO_PIPS[max(0, min(6, n))]:
            cx = x + half * (w / 2) + w * 0.135 + dx * w * 0.115
            cy = y + h * 0.22 + dy * h * 0.28
            r = 2.6
            draw.ellipse([cx - r, cy - r, cx + r, cy + r], fill=0)


def _palm_illustration() -> Image.Image:
    """Simple sun + palm + waves illustration, Atkinson-dithered for thermal paper."""
    w, h = 208, 96
    art = Image.new("L", (w, h), 255)
    draw = ImageDraw.Draw(art)
    # Soft sun circle (dithers nicely into stippled halftone)
    for r in range(32, 0, -2):
        shade = int(145 + (r / 32) * 95)
        draw.ellipse([133 - r, 35 - r, 133 + r, 35 + r], fill=shade)
    # Trunk
    draw.line([(84, 88), (93, 62), (92, 31)], fill=20, width=5)
    # Fronds
    for tx, ty in ((46, 47), (52, 18), (79, 8), (122, 14), (138, 35), (122, 55)):
        mx = (92 + tx) // 2
        my = min(ty, 31) - 10
        draw.polygon([(92, 31), (mx, my), (tx, ty), (mx, my + 8)], fill=40)
    # Waves
    for i in range(3):
        yy = 82 + i * 5
        draw.line([(24 + i * 10, yy), (184 - i * 10, yy)], fill=60, width=1)
    return atkinson_dither(art)


def _format_date(day: date, spanish: bool) -> str:
    if spanish:
        return f"{_DAYS_ES[day.weekday()]}, {day.day} de {_MONTHS_ES[day.month]} de {day.year}"
    return f"{_DAYS_EN[day.weekday()]}, {_MONTHS_EN[day.month]} {day.day}, {day.year}"


_SYMBOL_FALLBACKS = {
    "\u2764": "<3",
    "\u2665": "<3",
    "\u2763": "<3",
    "\U0001f49b": "<3",
    "\U0001f499": "<3",
    "\U0001f49a": "<3",
    "\U0001f49c": "<3",
    "\U0001f90d": "<3",
    "\U0001f9e1": "<3",
    "\u2018": "'",
    "\u2019": "'",
    "\u201c": '"',
    "\u201d": '"',
}


def sanitize_thermal_text(text: str) -> str:
    """Strip emoji/unsupported glyphs that render as tofu boxes in Liberation fonts."""
    out: list[str] = []
    for ch in text or "":
        if ch in ("\n", "\r", "\t"):
            out.append(ch)
            continue
        if ch in _SYMBOL_FALLBACKS:
            out.append(_SYMBOL_FALLBACKS[ch])
            continue
        cp = ord(ch)
        # Drop astral-plane emoji, variation selectors, ZWJ, and misc dingbats/pictographs
        if cp > 0xFFFF or cp in (0x200D, 0xFE0E, 0xFE0F) or 0x2600 <= cp <= 0x27BF:
            continue
        cat = unicodedata.category(ch)
        if cat in ("Cs", "Co", "Cn") or (cat == "So" and cp > 0x00FF):
            continue
        out.append(ch)
    return "".join(out)


def _wrap_text(draw: ImageDraw.ImageDraw, text: str, font: ImageFont.ImageFont, max_w: int) -> list[str]:
    text = sanitize_thermal_text(text)
    lines: list[str] = []
    for paragraph in (text or "").splitlines():
        words = paragraph.split()
        if not words:
            lines.append("")
            continue
        row = ""
        for word in words:
            candidate = f"{row} {word}".strip()
            if draw.textlength(candidate, font=font) <= max_w:
                row = candidate
                continue
            if row:
                lines.append(row)
                row = ""
            # Break overly long single word
            for ch in word:
                if draw.textlength(row + ch, font=font) > max_w and row:
                    lines.append(row)
                    row = ch
                else:
                    row += ch
        if row:
            lines.append(row)
    return lines


def _draw_mini_sudoku(
    draw: ImageDraw.ImageDraw,
    grid: tuple[tuple[int, ...], ...],
    top_y: int,
) -> int:
    """Draw a crisp pen-writable 6x6 Mini Sudoku grid (2x3 boxes), returning bottom y."""
    cell_w = 68
    cell_h = 54
    grid_w = cell_w * 6  # 408 px
    grid_h = cell_h * 6  # 324 px
    x0 = (TICKET_WIDTH - grid_w) // 2
    y0 = top_y

    draw.rectangle([x0, y0, x0 + grid_w, y0 + grid_h], fill=255)

    # Inner grid lines (thin 1px) and box dividers (thick 3px)
    for c in range(7):
        x = x0 + c * cell_w
        thick = 3 if c % 3 == 0 else 1
        draw.rectangle([x - thick // 2, y0 - 1, x + (thick - 1) // 2, y0 + grid_h + 1], fill=0)
    for r in range(7):
        y = y0 + r * cell_h
        thick = 3 if r % 2 == 0 else 1
        draw.rectangle([x0 - 1, y - thick // 2, x0 + grid_w + 1, y + (thick - 1) // 2], fill=0)

    num_font = _load_font(30, bold=True)
    for r in range(6):
        for c in range(6):
            val = grid[r][c]
            if not val:
                continue
            txt = str(val)
            bbox = draw.textbbox((0, 0), txt, font=num_font)
            tw = bbox[2] - bbox[0]
            th = bbox[3] - bbox[1]
            cx = x0 + c * cell_w + (cell_w - tw) / 2 - bbox[0]
            cy = y0 + r * cell_h + (cell_h - th) / 2 - bbox[1]
            draw.text((cx, cy), txt, fill=0, font=num_font)

    return y0 + grid_h


def render_ticket_image(payload: TicketPayload) -> Image.Image:
    """Render a full 576px 1-bit monochrome thermal ticket."""
    spanish = payload.language != "en"
    tr = (lambda es, en: es if spanish else en)
    day = payload.ticket_date or date.today()
    puzzle = payload.puzzle or sudoku_for_date(day)
    weather = payload.weather or DEFAULT_WEATHER

    scratch = Image.new("L", (TICKET_WIDTH, 3400), 255)
    draw = ImageDraw.Draw(scratch)
    y = 32

    def center(text: str, size: int = 23, *, bold: bool = False) -> None:
        nonlocal y
        sz = size
        f = _load_font(sz, bold=bold)
        while draw.textlength(text, font=f) > CONTENT_WIDTH and sz > 14:
            sz -= 1
            f = _load_font(sz, bold=bold)
        tw = draw.textlength(text, font=f)
        draw.text(((TICKET_WIDTH - tw) / 2, y), text, fill=0, font=f)
        y += sz + 11

    def left(text: str, size: int = 23, *, bold: bool = False) -> None:
        nonlocal y
        f = _load_font(size, bold=bold)
        draw.text((MARGIN, y), sanitize_thermal_text(text), fill=0, font=f)
        y += size + 9

    def wrap(text: str, size: int = 23, *, bold: bool = False) -> None:
        f = _load_font(size, bold=bold)
        for row in _wrap_text(draw, text, f, CONTENT_WIDTH):
            left(row, size, bold=bold)

    def rule() -> None:
        nonlocal y
        y += 8
        for x in range(MARGIN, TICKET_WIDTH - MARGIN, 12):
            draw.rectangle([x, y, min(x + 6, TICKET_WIDTH - MARGIN), y + 1], fill=0)
        y += 20

    def heading(text: str) -> None:
        nonlocal y
        left(text, 27, bold=True)
        y += 2

    # Crest: double-five dominoes + 5x7 bitmap "CLUB 55"
    _draw_domino(draw, 5, 5, 41, y + 7, 74)
    _draw_domino(draw, 5, 5, 461, y + 7, 74)
    crest_x = 151
    for ch in "CLUB 55":
        if ch == " ":
            crest_x += 21
            continue
        for r, bits in enumerate(_CREST_GLYPHS[ch]):
            for col, bit in enumerate(bits):
                if bit == "1":
                    draw.rectangle(
                        [crest_x + col * 7, y + r * 7, crest_x + col * 7 + 6, y + r * 7 + 6],
                        fill=0,
                    )
        crest_x += 42
    y += 68

    center(tr("DESPACHO DIARIO", "DAILY DISPATCH"), 25, bold=True)
    palm = _palm_illustration().convert("L")
    scratch.paste(palm, ((TICKET_WIDTH - palm.width) // 2, y))
    y += palm.height + 6
    rule()

    # Date + time
    center(_format_date(day, spanish), 21)
    center("7:00 a. m.", 21)
    rule()

    # Weather
    heading(tr("EL CLIMA DE HOY", "TODAY'S WEATHER"))
    cond = weather.condition_es if spanish else weather.condition_en
    wind = weather.wind_es if spanish else weather.wind_en
    left(f"{cond} · {weather.high_f}°F / {weather.low_f}°F", 22)
    left(wind, 21)
    rule()

    # Three headlines (business, Venezuela, Israel); skipped if none were fetched
    if payload.news:
        heading(tr("LOS TITULARES", "THE HEADLINES"))
        for i, item in enumerate(payload.news):
            if i:
                y += 8
            left(item.label, 20, bold=True)
            wrap(item.headline, 21)
            if item.source:
                left(f"({item.source})", 18)
        rule()

    # Memory
    heading(tr("EL RECUERDO DE HOY", "TODAY'S MEMORY"))
    rel_es, rel_en = _REL_LABELS.get(payload.relationship, _REL_LABELS["other"])
    rel_text = payload.relationship_detail.strip() or (rel_es if spanish else rel_en)
    from_prefix = tr("De", "From")
    wrap(f"{from_prefix} {payload.name.strip()} · {rel_text}", 22)
    if payload.year_place.strip():
        y += 2
        wrap(payload.year_place.strip(), 20)
    y += 10

    # Optional Atkinson-dithered photo
    if payload.photo_png:
        try:
            with Image.open(io.BytesIO(payload.photo_png)) as opened:
                if opened.mode == "1" and opened.width <= PHOTO_MAX_WIDTH:
                    photo_1bit = opened.copy()
                else:
                    raw = dither_photo_to_1bit_png(payload.photo_png)
                    with Image.open(io.BytesIO(raw)) as dimg:
                        photo_1bit = dimg.copy()
            px = (TICKET_WIDTH - photo_1bit.width) // 2
            # Subtle 2px frame, unless the photo runs edge to edge
            if photo_1bit.width <= TICKET_WIDTH - 8:
                draw.rectangle(
                    [px - 2, y - 2, px + photo_1bit.width + 1, y + photo_1bit.height + 1],
                    outline=0,
                    width=2,
                )
            scratch.paste(photo_1bit.convert("L"), (px, y))
            y += photo_1bit.height + 16
        except Exception:
            pass

    wrap(payload.memory.strip(), 23)
    rule()

    # Daily 6x6 Mini Sudoku
    heading(puzzle.title_es if spanish else puzzle.title_en)
    wrap(puzzle.subtitle_es if spanish else puzzle.subtitle_en, 19)
    y += 8
    y = _draw_mini_sudoku(draw, puzzle.grid, y) + 16
    rule()

    # Footer
    center(
        tr(
            f"Recuerdo {payload.memory_index} de {payload.memory_total} · Ticket #{payload.ticket_number} · club55",
            f"Memory {payload.memory_index} of {payload.memory_total} · Ticket #{payload.ticket_number} · club55",
        ),
        19,
    )
    rule()

    # Upside-down Mini Sudoku solution (two compact lines of 3 rows each)
    sol_rows = ["".join(str(v) for v in row[:3]) + " " + "".join(str(v) for v in row[3:]) for row in puzzle.solution]
    ans_lines = (
        tr("Solución:", "Solution:") + "  " + " | ".join(sol_rows[:3]),
        "           " + " | ".join(sol_rows[3:]),
    )
    ans_font = _load_font(17)
    strip_h = 56
    ans_strip = Image.new("L", (TICKET_WIDTH, strip_h), 255)
    ad = ImageDraw.Draw(ans_strip)
    for idx_line, line_txt in enumerate(ans_lines):
        tw = draw.textlength(line_txt, font=ans_font)
        ad.text(((TICKET_WIDTH - tw) / 2, 4 + idx_line * 24), line_txt, fill=0, font=ans_font)
    ans_rot = ans_strip.rotate(180)
    scratch.paste(ans_rot, (0, y))
    y += strip_h + 10

    cropped = scratch.crop((0, 0, TICKET_WIDTH, y))
    return cropped.point(lambda p: 0 if p < 150 else 255, mode="1")


def image_to_png_bytes(img: Image.Image) -> bytes:
    out = io.BytesIO()
    img.save(out, format="PNG", optimize=True)
    return out.getvalue()


def image_to_epson_raster_b64(img: Image.Image) -> tuple[int, int, str]:
    """Encode a 1-bit PIL image into Epson ePOS-Print XML raster base64.

    Epson spec: 1 bit per pixel, 1 = black dot, 0 = white dot, MSB-first,
    zero-padded to byte boundaries per scanline.
    """
    mono = img.convert("1", dither=Image.Dither.NONE)
    w, h = mono.size
    # In PIL mode '1', 0 is black and 255 is white -> invert so 1=black, 0=white.
    # PIL tobytes() packs MSB-first with 1-byte alignment per row, matching Epson!
    inverted = ImageOps.invert(mono.convert("L")).convert("1", dither=Image.Dither.NONE)
    raw = inverted.tobytes()
    return w, h, base64.b64encode(raw).decode("ascii")
