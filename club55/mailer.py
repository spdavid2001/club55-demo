"""Email delivery for Club 55: the Grand Unveiling and the daily memory, by email.

Used when the thermal printer is not there yet (DELIVERY_MODE=email) or alongside
it (DELIVERY_MODE=both). The very first email is the unveiling edition, which
introduces the gift; later ones are daily editions.

The HTML is built for email clients: tables, inline styles, web-safe serif fonts,
and images sent as inline attachments (cid:) so nothing loads from the web.

Sending uses Resend when RESEND_API_KEY is set, otherwise SMTP (SMTP_HOST,
SMTP_PORT, SMTP_USER, SMTP_PASSWORD or SMTP_PASS; a Gmail app password works).
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import date
from email.message import EmailMessage
from email.utils import formataddr, make_msgid
from html import escape
import io
import os
from pathlib import Path
import smtplib
import ssl

import httpx
from PIL import Image

from .news import NewsItem
from .puzzles import MiniSudoku, sudoku_for_date
from .renderer import _format_date, _REL_LABELS
from .weather import DEFAULT_WEATHER, WeatherSummary

ASSETS_DIR = Path(__file__).resolve().parent / "assets"
CREST_PATH = ASSETS_DIR / "email-crest.png"

# Palette: deep forest enamel, metallic gold, ivory paper.
PAGE = "#0a1611"
FRAME = "#10241b"
GOLD = "#d4b46a"
GOLD_SOFT = "#b89a58"
GOLD_PALE = "#f1e3b5"
IVORY = "#f7f1e1"
INK = "#1d2a24"
INK_SOFT = "#55625b"
SERIF = "'Bodoni 72','Didot','Bodoni MT','Playfair Display',Georgia,'Times New Roman',serif"
BODY_SERIF = "Georgia,'Times New Roman',Times,serif"


class EmailNotConfigured(RuntimeError):
    pass


@dataclass(frozen=True)
class InlineImage:
    cid: str
    filename: str
    data: bytes
    mime: str = "image/png"


@dataclass(frozen=True)
class ComposedEmail:
    subject: str
    html: str  # references images as cid:<InlineImage.cid>
    text: str
    images: tuple[InlineImage, ...] = ()

    def html_with_data_uris(self) -> str:
        """Same HTML with images embedded, for an in-browser preview."""
        out = self.html
        for img in self.images:
            b64 = base64.b64encode(img.data).decode("ascii")
            out = out.replace(f"cid:{img.cid}", f"data:{img.mime};base64,{b64}")
        return out


@dataclass(frozen=True)
class EmailContent:
    name: str
    relationship: str
    relationship_detail: str
    language: str
    memory: str
    year_place: str
    photo_png: bytes | None
    ticket_png: bytes | None
    day: date
    memory_index: int
    memory_total: int
    weather: WeatherSummary = DEFAULT_WEATHER
    news: tuple[NewsItem, ...] = ()
    puzzle: MiniSudoku | None = None
    unveiling: bool = False
    contributors: tuple[str, ...] = ()
    printer_pending: bool = True
    recipient: str = "Daniel"
    # Unveiling only: printer setup steps with this Server Direct Print URL.
    printer_setup_url: str = ""
    photo_jpeg: bytes | None = None


# --- Configuration ---


def delivery_mode() -> str:
    mode = os.environ.get("DELIVERY_MODE", "printer").strip().lower()
    return mode if mode in ("printer", "email", "both") else "printer"


def email_recipients() -> list[str]:
    raw = os.environ.get("EMAIL_TO", "")
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def email_sender() -> str:
    return os.environ.get("EMAIL_FROM", "").strip() or os.environ.get("SMTP_USER", "").strip()


def _smtp_password() -> str:
    return (os.environ.get("SMTP_PASSWORD", "") or os.environ.get("SMTP_PASS", "")).strip()


def email_transport() -> str:
    if os.environ.get("RESEND_API_KEY", "").strip():
        return "resend"
    if os.environ.get("SMTP_HOST", "").strip() and _smtp_password():
        return "smtp"
    return ""


def email_configured() -> bool:
    return bool(email_transport() and email_sender())


# --- Image helpers ---


def _engraving_png(photo_png: bytes, *, scale: int = 2) -> bytes:
    """Tint the 1-bit dithered photo ink-on-ivory, so it reads like an engraving."""
    with Image.open(io.BytesIO(photo_png)) as im:
        mono = im.convert("L")
    if scale > 1:
        mono = mono.resize((mono.width * scale, mono.height * scale), Image.Resampling.NEAREST)
    ink = Image.new("RGB", mono.size, (0x1D, 0x2A, 0x24))
    paper = Image.new("RGB", mono.size, (0xF7, 0xF1, 0xE1))
    out = Image.composite(paper, ink, mono.point(lambda v: 255 if v > 127 else 0))
    buf = io.BytesIO()
    out.save(buf, format="PNG", optimize=True)
    return buf.getvalue()


def _image_size(data: bytes) -> tuple[int, int]:
    with Image.open(io.BytesIO(data)) as im:
        return im.size


# --- Copy ---


def _copy(spanish: bool) -> dict[str, str]:
    if spanish:
        return {
            "eyebrow": "DESPACHO DIARIO",
            "unveil_eyebrow": "LA GRAN REVELACIÓN",
            "daily_greeting": "Buenos días, {r}.",
            "daily_lede": "Llegó el recuerdo de hoy, con el café y la brisa de Miami.",
            "unveil_open": "{r},",
            "unveil_p1": "Llegaste a los 55, y tu gente se puso de acuerdo en secreto.",
            "unveil_p2": (
                "Familia y amigos escribieron recuerdos, chistes internos y fotos — pedacitos "
                "de una vida bien vivida — para que cada mañana, a las 7:00, te llegue uno nuevo."
            ),
            "unveil_pending": (
                "Tu impresora de Club 55 viene en camino. Mientras llega, los recuerdos vendrán "
                "por aquí, con toda la ceremonia que merecen."
            ),
            "unveil_printer": "A partir de hoy, cada recuerdo saldrá impreso en tu escritorio.",
            "unveil_welcome": "Bienvenido a Club 55.",
            "setup_title": "CÓMO PONER EN MARCHA TU IMPRESORA",
            "setup_intro": (
                "Es una Epson TM-m30III. Se configura una sola vez y toma unos 15 minutos. "
                "Necesitas un cable de red (Ethernet) que llegue hasta tu router y el celular "
                "conectado al Wi-Fi de la casa."
            ),
            "setup_steps": (
                "Conéctala. Por debajo, quita la tapa, enchufa el cable de corriente y el cable "
                "de red, y vuelve a poner la tapa. El otro extremo del cable de red va al router.",
                "Pon el papel. Abre la tapa con la palanca, coloca el rollo como muestra el dibujo, "
                "deja salir un poco de papel y ciérrala. No pongas la guía pequeña de 58 mm.",
                "Enciéndela. En un minuto imprime una hoja con su dirección IP. Si dice "
                "192.168.192.168, no tiene red: revisa el cable o prueba otro puerto del router.",
                "En el celular, abre http:// seguido de esa IP (por ejemplo http://192.168.1.50), "
                "acepta el aviso de seguridad y entra en «Advanced Settings». La contraseña está en "
                "la etiqueta de la impresora; si no hay etiqueta, es el número de serie.",
                "Busca «Server Direct Print» (dentro de TM-Intelligent) y actívalo. En «URL 1» "
                "pega la dirección de abajo, pon un intervalo de 30 segundos, deja ID y contraseña "
                "en blanco y guarda. La impresora puede reiniciarse.",
                "Listo. Avísanos y te mandamos un ticket de prueba. Desde entonces, cada mañana "
                "a las 7:00 sale un recuerdo nuevo.",
            ),
            "setup_url_label": "Dirección para «URL 1» (cópiala tal cual, no la compartas):",
            "accomplices": "CON LA COMPLICIDAD DE",
            "drumroll": "Y ahora, con ustedes…",
            "drumroll2": "el primer recuerdo.",
            "memory": "EL RECUERDO DE HOY",
            "of": "Recuerdo n.º {i}",
            "from": "De",
            "weather": "EL CLIMA EN MIAMI",
            "headlines": "LOS TITULARES",
            "paper": "ASÍ SE VERÁ EN PAPEL",
            "paper_note": "Tu ticket de hoy, tal cual lo imprimirá la máquina.",
            "solution": "Solución",
            "footer": "Club 55 · Hecho con cariño por tu gente",
            "footer2": "Un recuerdo nuevo cada mañana, 7:00 a. m., Miami",
            "subject_unveil": "Club 55 · La Gran Revelación — para ti, {r}",
            "subject_daily": "Club 55 · El recuerdo de hoy, de {name}",
            "preheader_unveil": "Tu gente te preparó algo. Ábrelo despacio.",
            "preheader_daily": "Un recuerdo de {name} te espera.",
        }
    return {
        "eyebrow": "DAILY DISPATCH",
        "unveil_eyebrow": "THE GRAND UNVEILING",
        "daily_greeting": "Good morning, {r}.",
        "daily_lede": "Today's memory has arrived, right on time with the coffee.",
        "unveil_open": "{r},",
        "unveil_p1": "You have reached 55, and your people have been conspiring.",
        "unveil_p2": (
            "Family and friends wrote down memories, inside jokes and photos — small pieces "
            "of a life well lived — so that every morning at 7:00 a new one reaches you."
        ),
        "unveil_pending": (
            "Your Club 55 printer is on its way. Until it lands, the memories will arrive here, "
            "with all the ceremony they deserve."
        ),
        "unveil_printer": "From today, each memory prints right on your desk.",
        "unveil_welcome": "Welcome to Club 55.",
        "setup_title": "HOW TO SET UP YOUR PRINTER",
        "setup_intro": (
            "It is an Epson TM-m30III. It is set up once and takes about 15 minutes. You need "
            "a network (Ethernet) cable that reaches your router, and your phone on the home Wi-Fi."
        ),
        "setup_steps": (
            "Connect it. Underneath, remove the cover, plug in the power cable and the network "
            "cable, and put the cover back. The other end of the network cable goes into the router.",
            "Load the paper. Open the cover with the lever, drop in the roll as the picture shows, "
            "leave a little paper sticking out and close it. Do not fit the small 58 mm guide.",
            "Turn it on. Within a minute it prints a sheet with its IP address. If it says "
            "192.168.192.168 it has no network: check the cable or try another router port.",
            "On your phone, open http:// followed by that IP (for example http://192.168.1.50), "
            "accept the security warning and choose \u201cAdvanced Settings\u201d. The password is on "
            "the printer's label; if there is no label, it is the serial number.",
            "Find \u201cServer Direct Print\u201d (under TM-Intelligent) and enable it. In "
            "\u201cURL 1\u201d paste the address below, set the interval to 30 seconds, leave ID and "
            "password blank, and save. The printer may restart.",
            "That's it. Tell us and we will send a test ticket. From then on, a new memory prints "
            "every morning at 7:00.",
        ),
        "setup_url_label": "Address for \u201cURL 1\u201d (copy it exactly, and keep it private):",
        "accomplices": "WITH THE COMPLICITY OF",
        "drumroll": "And now, ladies and gentlemen…",
        "drumroll2": "the very first memory.",
        "memory": "TODAY'S MEMORY",
        "of": "Memory No. {i}",
        "from": "From",
        "weather": "MIAMI WEATHER",
        "headlines": "THE HEADLINES",
        "paper": "HOW IT LOOKS ON PAPER",
        "paper_note": "Today's ticket, exactly as the printer will print it.",
        "solution": "Solution",
        "footer": "Club 55 · Made with love by your people",
        "footer2": "A new memory every morning, 7:00 a.m., Miami",
        "subject_unveil": "Club 55 · The Grand Unveiling — for you, {r}",
        "subject_daily": "Club 55 · Today's memory, from {name}",
        "preheader_unveil": "Your people made you something. Open it slowly.",
        "preheader_daily": "A memory from {name} is waiting for you.",
    }


# --- HTML building blocks ---


def _ornament(color: str = GOLD, width: int = 64) -> str:
    return (
        f'<table role="presentation" align="center" cellpadding="0" cellspacing="0" border="0"><tr>'
        f'<td style="width:{width}px;border-top:1px solid {color};font-size:0;line-height:0">&nbsp;</td>'
        f'<td style="padding:0 12px;color:{color};font-family:{BODY_SERIF};font-size:14px;line-height:14px">&#10022;</td>'
        f'<td style="width:{width}px;border-top:1px solid {color};font-size:0;line-height:0">&nbsp;</td>'
        f"</tr></table>"
    )


def _caps(text: str, *, color: str = GOLD, size: int = 12, spacing: int = 4, weight: str = "normal") -> str:
    return (
        f'<div style="font-family:{BODY_SERIF};font-size:{size}px;letter-spacing:{spacing}px;'
        f'color:{color};font-weight:{weight};text-transform:uppercase;line-height:1.5">{escape(text)}</div>'
    )


def _sudoku_table(puzzle: MiniSudoku) -> str:
    rows = []
    for r, row in enumerate(puzzle.grid):
        cells = []
        for c, v in enumerate(row):
            right = f"2px solid {GOLD_SOFT}" if c == 2 else f"1px solid #d9cfb5"
            bottom = f"2px solid {GOLD_SOFT}" if r in (1, 3) else f"1px solid #d9cfb5"
            cells.append(
                f'<td align="center" valign="middle" style="width:36px;height:36px;border-right:{right};'
                f"border-bottom:{bottom};font-family:{BODY_SERIF};font-size:18px;color:{INK};"
                f'font-weight:bold">{v if v else "&nbsp;"}</td>'
            )
        rows.append("<tr>" + "".join(cells) + "</tr>")
    return (
        f'<table role="presentation" align="center" cellpadding="0" cellspacing="0" border="0" '
        f'style="border:2px solid {GOLD_SOFT};border-collapse:collapse;background:#fffdf6">'
        + "".join(rows)
        + "</table>"
    )


def compose_email(c: EmailContent) -> ComposedEmail:
    spanish = c.language != "en"
    t = _copy(spanish)
    r = escape(c.recipient)
    puzzle = c.puzzle or sudoku_for_date(c.day)
    weather = c.weather or DEFAULT_WEATHER
    images: list[InlineImage] = []

    crest = CREST_PATH.read_bytes()
    images.append(InlineImage("club55-crest", "club55-crest.png", crest))

    photo_html = ""
    if c.photo_jpeg or c.photo_png:
        try:
            photo_name = "recuerdo" if spanish else "memory"
            if c.photo_jpeg:
                photo = InlineImage("club55-photo", f"{photo_name}.jpg", c.photo_jpeg, "image/jpeg")
            else:
                photo = InlineImage("club55-photo", f"{photo_name}.png", _engraving_png(c.photo_png))
            pw, ph = _image_size(photo.data)
            disp_w = min(440, pw)
            disp_h = max(1, round(ph * disp_w / pw))
            images.append(photo)
            photo_html = (
                f'<tr><td align="center" style="padding:6px 28px 26px">'
                f'<table role="presentation" cellpadding="0" cellspacing="0" border="0" '
                f'style="border:1px solid {GOLD_SOFT};background:{IVORY}"><tr>'
                f'<td style="padding:10px;border:6px solid {IVORY};outline:1px solid {GOLD_SOFT}">'
                f'<img src="cid:club55-photo" width="{disp_w}" height="{disp_h}" alt="" '
                f'style="display:block;width:{disp_w}px;max-width:100%;height:auto;border:0"></td>'
                f"</tr></table></td></tr>"
            )
        except Exception:
            photo_html = ""

    ticket_html = ""
    if c.ticket_png:
        images.append(InlineImage("club55-ticket", "club55-ticket.png", c.ticket_png))
        tw, th = _image_size(c.ticket_png)
        disp_w = 288
        disp_h = round(th * disp_w / tw)
        ticket_html = f"""
<tr><td style="padding:44px 40px 0" align="center">
  {_caps(t["paper"], size=12, spacing=5)}
  <div style="font-family:{BODY_SERIF};font-style:italic;font-size:15px;color:{GOLD_PALE};opacity:.85;padding:8px 0 22px">{escape(t["paper_note"])}</div>
  <table role="presentation" cellpadding="0" cellspacing="0" border="0" style="background:#ffffff;border:1px solid {GOLD_SOFT}"><tr>
    <td style="padding:14px 10px"><img src="cid:club55-ticket" width="{disp_w}" height="{disp_h}" alt="Club 55 ticket"
      style="display:block;width:{disp_w}px;height:auto;border:0"></td>
  </tr></table>
</td></tr>"""

    rel_es, rel_en = _REL_LABELS.get(c.relationship, _REL_LABELS["other"])
    rel_text = c.relationship_detail.strip() or (rel_es if spanish else rel_en)
    memory_html = "<br>".join(escape(line) for line in c.memory.strip().splitlines() if line.strip())

    # --- Opening (unveiling vs daily) ---
    if c.unveiling:
        eyebrow = t["unveil_eyebrow"]
        preheader = t["preheader_unveil"]
        subject = t["subject_unveil"].format(r=c.recipient)
        names = [escape(n) for n in c.contributors if n.strip()]
        accomplices = ""
        if names:
            sep = f'<span style="color:{GOLD_SOFT};padding:0 10px">&#10022;</span>'
            accomplices = f"""
<tr><td align="center" style="padding:34px 48px 0">
  {_caps(t["accomplices"], size=11, spacing=5, color=GOLD_SOFT)}
  <div style="font-family:{SERIF};font-size:22px;letter-spacing:2px;color:{GOLD_PALE};padding-top:10px;line-height:1.6">{sep.join(names)}</div>
</td></tr>"""
        opening = f"""
<tr><td align="center" style="padding:40px 56px 0">
  <div style="font-family:{SERIF};font-style:italic;font-size:46px;line-height:1.1;color:{GOLD_PALE}">{escape(t["unveil_open"].format(r=c.recipient))}</div>
</td></tr>
<tr><td align="center" style="padding:22px 56px 0;font-family:{BODY_SERIF};font-size:19px;line-height:1.7;color:#e9e2cf">
  <p style="margin:0 0 16px">{escape(t["unveil_p1"])}</p>
  <p style="margin:0 0 16px">{escape(t["unveil_p2"])}</p>
  <p style="margin:0 0 16px;font-style:italic;color:{GOLD_PALE}">{escape(t["unveil_pending"] if c.printer_pending else t["unveil_printer"])}</p>
  <p style="margin:6px 0 0;font-family:{SERIF};font-size:26px;letter-spacing:1px;color:{GOLD}">{escape(t["unveil_welcome"])}</p>
</td></tr>
{accomplices}
<tr><td align="center" style="padding:44px 48px 8px">
  {_ornament(GOLD, 90)}
  <div style="font-family:{SERIF};font-style:italic;font-size:24px;color:{GOLD_PALE};padding-top:22px">{escape(t["drumroll"])}</div>
  <div style="font-family:{SERIF};font-size:30px;letter-spacing:1px;color:{GOLD};padding-top:6px">{escape(t["drumroll2"])}</div>
  <div style="font-size:22px;line-height:22px;color:{GOLD};padding-top:14px">&#9660;</div>
</td></tr>"""
    else:
        eyebrow = t["eyebrow"]
        preheader = t["preheader_daily"].format(name=" ".join(c.name.split()))
        subject = t["subject_daily"].format(name=c.name)
        opening = f"""
<tr><td align="center" style="padding:36px 56px 8px">
  <div style="font-family:{SERIF};font-style:italic;font-size:38px;line-height:1.15;color:{GOLD_PALE}">{escape(t["daily_greeting"].format(r=c.recipient))}</div>
  <div style="font-family:{BODY_SERIF};font-size:18px;line-height:1.6;color:#e9e2cf;padding-top:12px">{escape(t["daily_lede"])}</div>
</td></tr>"""

    # --- Memory card ---
    year_place = (
        f'<div style="font-family:{BODY_SERIF};font-style:italic;font-size:15px;color:{INK_SOFT};padding-top:4px">{escape(c.year_place.strip())}</div>'
        if c.year_place.strip()
        else ""
    )
    memory_card = f"""
<tr><td style="padding:22px 28px 0">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{IVORY};border:1px solid {GOLD}">
    <tr><td style="padding:6px">
    <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid {GOLD_SOFT}">
      <tr><td align="center" style="padding:30px 28px 18px">
        {_caps(t["memory"], color="#8a6a2a", size=13, spacing=6, weight="bold")}
        <div style="font-family:{BODY_SERIF};font-style:italic;font-size:14px;color:{INK_SOFT};padding-top:6px">{escape(t["of"].format(i=c.memory_index, n=c.memory_total))}</div>
        <div style="padding-top:16px">{_ornament(GOLD_SOFT, 48)}</div>
      </td></tr>
      {photo_html}
      <tr><td align="center" style="padding:0 40px">
        <div style="font-family:{SERIF};font-size:84px;line-height:60px;height:44px;color:{GOLD_SOFT}">&ldquo;</div>
        <div style="font-family:{SERIF};font-style:italic;font-size:27px;line-height:1.45;color:{INK}">{memory_html}</div>
        <div style="font-family:{SERIF};font-size:84px;line-height:60px;height:30px;color:{GOLD_SOFT}">&rdquo;</div>
      </td></tr>
      <tr><td align="center" style="padding:22px 40px 34px">
        <div style="font-family:{SERIF};font-size:22px;letter-spacing:2px;color:{INK}">&mdash; {escape(c.name.strip())}</div>
        <div style="font-family:{BODY_SERIF};font-size:12px;letter-spacing:4px;text-transform:uppercase;color:#8a6a2a;padding-top:6px">{escape(rel_text)}</div>
        {year_place}
      </td></tr>
    </table>
    </td></tr>
  </table>
</td></tr>"""

    # --- Weather + headlines ---
    cond = weather.condition_es if spanish else weather.condition_en
    wind = weather.wind_es if spanish else weather.wind_en
    weather_html = f"""
<tr><td style="padding:40px 48px 0" align="center">
  {_caps(t["weather"], size=12, spacing=5)}
  <div style="font-family:{SERIF};font-size:44px;color:{GOLD_PALE};padding-top:10px;line-height:1.1">{weather.high_f}&deg;<span style="font-size:24px;color:{GOLD_SOFT}"> / {weather.low_f}&deg;F</span></div>
  <div style="font-family:{BODY_SERIF};font-style:italic;font-size:17px;color:#e9e2cf;padding-top:6px">{escape(cond)} &middot; {escape(wind)}</div>
</td></tr>"""

    news_html = ""
    if c.news:
        items = []
        for item in c.news:
            src = (
                f'<div style="font-family:{BODY_SERIF};font-style:italic;font-size:13px;color:{GOLD_SOFT};padding-top:4px">{escape(item.source)}</div>'
                if item.source
                else ""
            )
            items.append(
                f'<tr><td style="padding:16px 0;border-top:1px solid #2c4a3c">'
                f'<div style="font-family:{BODY_SERIF};font-size:11px;letter-spacing:4px;color:{GOLD};font-weight:bold">{escape(item.label)}</div>'
                f'<div style="font-family:{BODY_SERIF};font-size:18px;line-height:1.5;color:#efe8d6;padding-top:6px">{escape(item.headline)}</div>'
                f"{src}</td></tr>"
            )
        news_html = f"""
<tr><td style="padding:40px 48px 0">
  <div style="text-align:center;padding-bottom:14px">{_caps(t["headlines"], size=12, spacing=5)}</div>
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{"".join(items)}</table>
</td></tr>"""

    # --- Puzzle ---
    sol_rows = [
        "".join(str(v) for v in row[:3]) + " " + "".join(str(v) for v in row[3:]) for row in puzzle.solution
    ]
    puzzle_html = f"""
<tr><td style="padding:44px 48px 0" align="center">
  {_caps(puzzle.title_es if spanish else puzzle.title_en, size=12, spacing=5)}
  <div style="font-family:{BODY_SERIF};font-style:italic;font-size:15px;color:#e9e2cf;padding:8px 0 18px">{escape(puzzle.subtitle_es if spanish else puzzle.subtitle_en)}</div>
  {_sudoku_table(puzzle)}
</td></tr>"""

    # --- Printer setup (unveiling only) ---
    setup_html = ""
    if c.unveiling and c.printer_setup_url:
        steps = "".join(
            f'<tr><td valign="top" style="width:34px;padding:0 0 14px;font-family:{SERIF};font-size:22px;'
            f'line-height:1.2;color:{GOLD}">{i}</td>'
            f'<td valign="top" style="padding:0 0 14px;font-family:{BODY_SERIF};font-size:16px;line-height:1.6;'
            f'color:#e9e2cf">{escape(step)}</td></tr>'
            for i, step in enumerate(t["setup_steps"], start=1)
        )
        setup_html = f"""
<tr><td style="padding:44px 40px 0">
  <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid {GOLD_SOFT}">
    <tr><td style="padding:26px 24px 12px">
      <div style="text-align:center">{_caps(t["setup_title"], size=12, spacing=5)}</div>
      <div style="font-family:{BODY_SERIF};font-style:italic;font-size:15px;line-height:1.6;color:{GOLD_PALE};padding:10px 0 20px;text-align:center">{escape(t["setup_intro"])}</div>
      <table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0">{steps}</table>
      <div style="font-family:{BODY_SERIF};font-size:13px;color:{GOLD_SOFT};padding:6px 0 8px">{escape(t["setup_url_label"])}</div>
      <div style="font-family:'Courier New',Courier,monospace;font-size:13px;line-height:1.5;color:{INK};background:{IVORY};padding:12px;word-break:break-all">{escape(c.printer_setup_url)}</div>
    </td></tr>
  </table>
</td></tr>"""

    date_line = _format_date(c.day, spanish)

    html = f"""<!doctype html>
<html lang="{'es' if spanish else 'en'}"><head>
<meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="color-scheme" content="dark light"><meta name="supported-color-schemes" content="dark light">
<title>{escape(subject)}</title>
</head>
<body style="margin:0;padding:0;background:{PAGE}">
<div style="display:none;max-height:0;overflow:hidden;opacity:0;color:transparent">{escape(preheader)}&#8199;&#847;&#8199;&#847;&#8199;&#847;&#8199;&#847;&#8199;&#847;&#8199;&#847;</div>
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="background:{PAGE}">
<tr><td align="center" style="padding:28px 10px 40px">
<table role="presentation" width="600" cellpadding="0" cellspacing="0" border="0" style="width:100%;max-width:600px;background:{FRAME};border:1px solid {GOLD_SOFT}">
<tr><td style="padding:8px">
<table role="presentation" width="100%" cellpadding="0" cellspacing="0" border="0" style="border:1px solid #3d5a49">

<tr><td align="center" style="padding:22px 24px 0">
  {_caps((c.recipient + " · 55 · Miami").upper(), size=10, spacing=6, color=GOLD_SOFT)}
</td></tr>
<tr><td align="center" style="padding:22px 24px 0">
  <img src="cid:club55-crest" width="230" height="230" alt="Club 55" style="display:block;width:230px;height:230px;border:0">
</td></tr>
<tr><td align="center" style="padding:20px 24px 0">
  <div style="font-family:{SERIF};font-size:50px;letter-spacing:14px;color:{GOLD};line-height:1">CLUB&nbsp;55</div>
</td></tr>
<tr><td align="center" style="padding:16px 24px 0">{_ornament(GOLD, 70)}</td></tr>
<tr><td align="center" style="padding:16px 24px 0">
  {_caps(eyebrow, size=14, spacing=7, color=GOLD_PALE)}
  <div style="font-family:{BODY_SERIF};font-style:italic;font-size:15px;color:{GOLD_SOFT};padding-top:8px">{escape(date_line)} &middot; 7:00 a.&nbsp;m.</div>
</td></tr>
{opening}
{memory_card}
{weather_html}
{news_html}
{puzzle_html}
{ticket_html}
{setup_html}

<tr><td align="center" style="padding:48px 40px 0">{_ornament(GOLD_SOFT, 110)}</td></tr>
<tr><td align="center" style="padding:20px 40px 10px">
  <div style="font-family:{SERIF};font-size:18px;letter-spacing:2px;color:{GOLD}">{escape(t["footer"])}</div>
  <div style="font-family:{BODY_SERIF};font-style:italic;font-size:13px;color:{GOLD_SOFT};padding-top:6px">{escape(t["footer2"])}</div>
</td></tr>
<tr><td align="center" style="padding:18px 40px 26px">
  <div style="font-family:{BODY_SERIF};font-size:11px;letter-spacing:1px;color:#5f7a6c">{escape(t["solution"])}: {" &middot; ".join(sol_rows)}</div>
</td></tr>

</table>
</td></tr>
</table>
</td></tr>
</table>
</body></html>"""

    # --- Plain text alternative ---
    lines = [f"CLUB 55 — {eyebrow}", date_line, ""]
    if c.unveiling:
        lines += [
            t["unveil_open"].format(r=c.recipient),
            "",
            t["unveil_p1"],
            t["unveil_p2"],
            t["unveil_pending"] if c.printer_pending else t["unveil_printer"],
            t["unveil_welcome"],
            "",
        ]
        if c.contributors:
            lines += [t["accomplices"].capitalize() + ": " + ", ".join(c.contributors), ""]
        lines += [f"{t['drumroll']} {t['drumroll2']}", ""]
    else:
        lines += [t["daily_greeting"].format(r=c.recipient), t["daily_lede"], ""]
    lines += [
        f"{t['memory']} · {t['of'].format(i=c.memory_index, n=c.memory_total)}",
        f"“{c.memory.strip()}”",
        f"— {c.name.strip()} · {rel_text}" + (f" · {c.year_place.strip()}" if c.year_place.strip() else ""),
        "",
        f"{t['weather']}: {cond}, {weather.high_f}°F / {weather.low_f}°F · {wind}",
    ]
    if c.news:
        lines += ["", t["headlines"]] + [f"{n.label}: {n.headline}" for n in c.news]
    if setup_html:
        lines += ["", t["setup_title"], t["setup_intro"]]
        lines += [f"{i}. {step}" for i, step in enumerate(t["setup_steps"], start=1)]
        lines += [t["setup_url_label"], c.printer_setup_url]
    lines += ["", t["footer"]]

    return ComposedEmail(subject=subject, html=html, text="\n".join(lines), images=tuple(images))


# --- Sending ---


def build_mime(email: ComposedEmail, *, sender: str, to: list[str]) -> EmailMessage:
    msg = EmailMessage()
    msg["Subject"] = email.subject
    msg["From"] = sender if "<" in sender else formataddr(("Club 55", sender))
    msg["To"] = ", ".join(to)
    msg["Message-ID"] = make_msgid(domain="club55")
    msg.set_content(email.text)
    msg.add_alternative(email.html, subtype="html")
    html_part = msg.get_payload()[-1]
    for img in email.images:
        maintype, subtype = img.mime.split("/", 1)
        html_part.add_related(img.data, maintype=maintype, subtype=subtype, cid=f"<{img.cid}>", filename=img.filename)
    return msg


def send_email(email: ComposedEmail, *, to: list[str] | None = None) -> dict:
    recipients = to or email_recipients()
    if not recipients:
        raise EmailNotConfigured("EMAIL_TO is not set")
    sender = email_sender()
    transport = email_transport()
    if not transport or not sender:
        raise EmailNotConfigured("Set RESEND_API_KEY or SMTP_HOST/SMTP_USER/SMTP_PASSWORD, and EMAIL_FROM")

    if transport == "resend":
        payload = {
            "from": sender if "<" in sender else f"Club 55 <{sender}>",
            "to": recipients,
            "subject": email.subject,
            "html": email.html,
            "text": email.text,
            "attachments": [
                {
                    "filename": img.filename,
                    "content": base64.b64encode(img.data).decode("ascii"),
                    "content_id": img.cid,
                    "content_type": img.mime,
                }
                for img in email.images
            ],
        }
        resp = httpx.post(
            "https://api.resend.com/emails",
            json=payload,
            headers={"Authorization": f"Bearer {os.environ['RESEND_API_KEY'].strip()}"},
            timeout=20,
        )
        if resp.status_code >= 300:
            raise RuntimeError(f"Resend error {resp.status_code}: {resp.text[:300]}")
        return {"transport": "resend", "to": recipients, "id": resp.json().get("id", "")}

    host = os.environ["SMTP_HOST"].strip()
    port = int(os.environ.get("SMTP_PORT", "465") or "465")
    user = os.environ.get("SMTP_USER", "").strip() or sender
    password = _smtp_password()
    msg = build_mime(email, sender=sender, to=recipients)
    ctx = ssl.create_default_context()
    if port == 465:
        with smtplib.SMTP_SSL(host, port, context=ctx, timeout=20) as s:
            s.login(user, password)
            s.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=20) as s:
            s.starttls(context=ctx)
            s.login(user, password)
            s.send_message(msg)
    return {"transport": "smtp", "to": recipients, "id": msg["Message-ID"]}
