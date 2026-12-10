"""End-to-end tests for Club 55 renderer, Epson SDP protocol, and FastAPI app."""

from __future__ import annotations

import base64
from datetime import date
import io
from pathlib import Path

from fastapi.testclient import TestClient
from PIL import Image

from club55.app import create_app
from club55.epson import build_print_request_xml, parse_set_response_xml
from club55.renderer import (
    TICKET_WIDTH,
    TicketPayload,
    dither_photo_to_1bit_png,
    image_to_epson_raster_b64,
    render_ticket_image,
)
from club55.store import Club55Store


def _make_sample_jpeg() -> bytes:
    img = Image.new("RGB", (640, 480), color=(210, 180, 140))
    for x in range(100, 300):
        for y in range(100, 300):
            img.putpixel((x, y), (30, 40, 50))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def test_renderer_produces_576px_1bit_and_valid_epson_raster():
    photo = dither_photo_to_1bit_png(_make_sample_jpeg())
    img = render_ticket_image(
        TicketPayload(
            name="Tío Carlos",
            relationship="family",
            relationship_detail="Hermano",
            language="es",
            memory="Maracaibo, 1989. Volviste con el parachoques amarrado con una cuerda.",
            year_place="Maracaibo, 1989",
            photo_png=photo,
            ticket_date=date(2026, 12, 12),
            memory_index=1,
            memory_total=55,
            ticket_number=1,
        )
    )
    assert img.mode == "1"
    assert img.width == TICKET_WIDTH
    assert img.height > 800

    w, h, b64 = image_to_epson_raster_b64(img)
    assert w == TICKET_WIDTH
    assert h == img.height
    raw = base64.b64decode(b64)
    assert len(raw) == (TICKET_WIDTH // 8) * h
    # Must contain black dots (non-zero bytes)
    assert any(b != 0 for b in raw)


def test_epson_xml_roundtrip():
    xml = build_print_request_xml(job_id="job_123", width=576, height=10, raster_b64="AAAA")
    assert '<PrintRequestInfo Version="2.00">' in xml
    assert "<printjobid>job_123</printjobid>" in xml
    assert '<image width="576" height="10" color="color_1" mode="mono">AAAA</image>' in xml
    assert '<cut type="feed"/>' in xml

    resp_xml = (
        '<?xml version="1.0" encoding="utf-8"?>'
        "<PrintResponseInfo><ePOSPrint><Parameter><printjobid>job_123</printjobid></Parameter>"
        '<PrintResponse><response xmlns="http://www.epson-pos.com/schemas/2011/03/epos-print" '
        'success="true" code="" status="251658262"/></PrintResponse></ePOSPrint></PrintResponseInfo>'
    )
    parsed = parse_set_response_xml(resp_xml)
    assert parsed.job_id == "job_123"
    assert parsed.success is True
    assert parsed.code == ""


def test_full_submission_admin_and_epson_print_flow(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "secret-pw")
    monkeypatch.setenv("PRINTER_SECRET", "printer-tok")
    monkeypatch.setenv("CRON_SECRET", "cron-tok")

    store = Club55Store(sqlite_path=str(tmp_path / "test.db"))
    app = create_app(store=store)
    client = TestClient(app)

    # 1. Pages load
    assert client.get("/").status_code == 200
    assert client.get("/admin").status_code == 200
    assert client.get("/demo").status_code == 200

    # 2. Live thermal preview with photo
    prev = client.post(
        "/api/preview",
        data={
            "name": "David",
            "relationship": "family",
            "relationship_detail": "Son",
            "language": "en",
            "memory": "Happy 55th Dad!",
            "year_place": "Miami, 2026",
        },
        files={"photo": ("sample.jpg", _make_sample_jpeg(), "image/jpeg")},
    )
    assert prev.status_code == 200
    assert prev.headers["content-type"] == "image/png"
    with Image.open(io.BytesIO(prev.content)) as pimg:
        assert pimg.width == TICKET_WIDTH

    # 3. Public memory submission
    sub = client.post(
        "/api/memories",
        data={
            "name": "Gaby",
            "relationship": "friend",
            "relationship_detail": "College",
            "language": "es",
            "memory": "Nunca olvidaré nuestras partidas de dominó hasta las 2am.",
            "year_place": "Caracas, 1994",
            "contact": "+13055551234",
        },
        files={"photo": ("pic.jpg", _make_sample_jpeg(), "image/jpeg")},
    )
    assert sub.status_code == 201
    mem_id = sub.json()["id"]
    assert client.get(f"/api/memories/{mem_id}/ticket.png").status_code == 200

    # 4. Admin requires auth
    assert client.get("/api/admin/state").status_code == 401
    assert client.post("/api/admin/login", json={"password": "wrong"}).status_code == 401
    assert client.post("/api/admin/login", json={"password": "secret-pw"}).status_code == 200

    state = client.get("/api/admin/state").json()
    assert len(state["memories"]) == 1
    assert state["memories"][0]["has_photo"] is True
    assert state["memories"][0]["status"] == "pending"

    # 5. Approve & run daily cron
    assert (
        client.patch(f"/api/admin/memories/{mem_id}", json={"status": "approved"}).status_code == 200
    )
    assert client.get("/api/cron/daily").status_code == 401
    cron = client.get("/api/cron/daily", headers={"Authorization": "Bearer cron-tok"})
    assert cron.status_code == 200
    assert cron.json()["dispatched"] is True
    job_id = cron.json()["job"]["id"]

    # Idempotent second cron call same day
    cron2 = client.get("/api/cron/daily", headers={"Authorization": "Bearer cron-tok"})
    assert cron2.json()["skipped"] is True

    # 6. Epson Server Direct Print polling & SetResponse
    assert client.post("/api/epson-print", content="ConnectionType=GetRequest").status_code == 403

    poll1 = client.post(
        "/api/epson-print?token=printer-tok",
        content="ConnectionType=GetRequest&ID=club55",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert poll1.status_code == 200
    assert f"<printjobid>{job_id}</printjobid>" in poll1.text
    assert '<image width="576"' in poll1.text

    # Second poll returns empty (no more queued jobs)
    poll2 = client.post(
        "/api/epson-print?token=printer-tok",
        content="ConnectionType=GetRequest&ID=club55",
        headers={"Content-Type": "application/x-www-form-urlencoded"},
    )
    assert poll2.status_code == 200
    assert poll2.text == ""

    # Printer reports print success
    resp_xml = (
        f"<PrintResponseInfo><ePOSPrint><Parameter><printjobid>{job_id}</printjobid></Parameter>"
        '<PrintResponse><response success="true" code="" status="0"/></PrintResponse></ePOSPrint></PrintResponseInfo>'
    )
    ack = client.post(
        "/api/epson-print?token=printer-tok",
        data={"ConnectionType": "SetResponse", "ID": "club55", "ResponseFile": resp_xml},
    )
    assert ack.status_code == 200

    # Memory is now marked printed & job is printed
    final_state = client.get("/api/admin/state").json()
    assert final_state["memories"][0]["status"] == "printed"
    assert final_state["jobs"][0]["status"] == "printed"


def test_security_fail_closed_and_queue_edge_cases(tmp_path: Path, monkeypatch):
    # Fail closed when secrets are unset
    monkeypatch.delenv("ADMIN_PASSWORD", raising=False)
    monkeypatch.delenv("PRINTER_SECRET", raising=False)
    monkeypatch.delenv("CRON_SECRET", raising=False)
    store = Club55Store(sqlite_path=str(tmp_path / "sec.db"))
    client = TestClient(create_app(store=store))

    assert client.post("/api/admin/login", json={"password": "club55-dev"}).status_code == 503
    assert client.post("/api/epson-print", content="ConnectionType=GetRequest").status_code == 503
    assert client.get("/api/cron/daily").status_code == 401

    # URL-encoding '+' in PRINTER_SECRET
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("PRINTER_SECRET", "abc+def")
    assert client.post("/api/admin/login", json={"password": "pw"}).status_code == 200
    epson_url = client.get("/api/admin/state").json()["epson_url"]
    assert "token=abc%2Bdef" in epson_url

    # Future-dated memory must not print early
    future = store.create_memory(
        name="Future", relationship="family", memory="Wait for it", preferred_date="2099-01-01", status="approved"
    )
    assert store.pick_next_daily_memory(date(2026, 12, 12)) is None

    # 'other' must not displace 'friend' after a 'family' print
    store.set_meta("last_printed_relationship", "family")
    other_mem = store.create_memory(name="Other", relationship="other", memory="Hi", status="approved")
    friend_mem = store.create_memory(name="Friend", relationship="friend", memory="Yo", status="approved")
    assert store.pick_next_daily_memory(date(2026, 12, 12)).id == friend_mem.id

    # Queued memory cannot be picked again during an outage, and deleting it cancels its queued job
    job = store.enqueue_print_job(memory_id=friend_mem.id, label="test", width=576, height=10, raster_b64="AAAA")
    assert store.pick_next_daily_memory(date(2026, 12, 12)).id == other_mem.id
    assert store.delete_memory(friend_mem.id) is True
    assert store.claim_next_print_job() is None

    # Manual print of a pending memory marks it printed on SetResponse success
    pend = store.create_memory(name="Pending", relationship="family", memory="Manual", status="pending")
    pjob = store.enqueue_print_job(memory_id=pend.id, label="manual", width=576, height=10, raster_b64="AAAA")
    store.complete_print_job(pjob.id, success=True)
    assert store.get_memory(pend.id).status == "printed"
    assert future.id != pend.id



_SAMPLE_FEED = """<?xml version="1.0" encoding="UTF-8"?>
<rss version="2.0"><channel><title>Google News</title>
<item><title>Tesla cae 9% tras romper con SpaceX - Infobae</title><source url="https://www.infobae.com">Infobae</source></item>
<item><title>Segunda historia sin fuente - Otro Medio</title></item>
</channel></rss>"""


def test_news_feed_parsing_and_ticket_section():
    from club55 import news

    entries = news.parse_feed(_SAMPLE_FEED)
    assert entries[0] == ("Tesla cae 9% tras romper con SpaceX", "Infobae")
    assert entries[1] == ("Segunda historia sin fuente", "")

    long_title = "Palabra " * 40 + "- Fuente"
    clipped = news.parse_feed(_SAMPLE_FEED.replace("Segunda historia sin fuente - Otro Medio", long_title))[1][0]
    assert len(clipped) <= news.MAX_HEADLINE_CHARS and clipped.endswith("…")

    items = (
        news.NewsItem("business", "NEGOCIOS", "Tesla cae 9% tras romper con SpaceX", "Infobae"),
        news.NewsItem("venezuela", "VENEZUELA", "Titular de Venezuela", "BBC"),
        news.NewsItem("israel", "ISRAEL", "Titular de Israel", "AP"),
    )
    assert news.news_from_json(news.news_to_json(list(items))) == list(items)
    assert news.news_from_json("not json") == []

    base = TicketPayload(name="Ana", relationship="family", memory="Hola", ticket_date=date(2026, 12, 12))
    without = render_ticket_image(base)
    with_news = render_ticket_image(TicketPayload(**{**base.__dict__, "news": items}))
    assert with_news.width == TICKET_WIDTH and with_news.height > without.height + 150


def test_news_fetch_never_raises(monkeypatch):
    from club55 import news

    class Boom:
        def __init__(self, *a, **k):
            pass

        def __enter__(self):
            return self

        def __exit__(self, *a):
            return False

        def get(self, *a, **k):
            raise RuntimeError("offline")

    monkeypatch.setattr(news.httpx, "Client", Boom)
    assert news.fetch_daily_news("es") == []


def test_audit_hardening_emoji_honeypot_stale_jobs_and_mini_sudoku(tmp_path: Path, monkeypatch):
    from datetime import datetime, timedelta, timezone
    from club55.puzzles import sudoku_for_date
    from club55.renderer import sanitize_thermal_text

    # Emoji sanitization preserves Spanish accents and converts hearts cleanly
    assert sanitize_thermal_text("¡Feliz 55 Daniel! ❤️🎉🎂") == "¡Feliz 55 Daniel! <3"
    assert sanitize_thermal_text("Niño, pingüino, acción · 79°F") == "Niño, pingüino, acción · 79°F"

    # Daily 6x6 Mini Sudoku has valid 1-6 rows/cols/2x3 boxes and a unique solution
    def count_solutions(grid: list[list[int]], limit: int = 2) -> int:
        empties = [(r, c) for r in range(6) for c in range(6) if grid[r][c] == 0]
        if not empties:
            return 1
        r, c = empties[0]
        used = set(grid[r]) | {grid[i][c] for i in range(6)}
        br, bc = (r // 2) * 2, (c // 3) * 3
        for dr in range(2):
            for dc in range(3):
                used.add(grid[br + dr][bc + dc])
        total = 0
        for d in range(1, 7):
            if d in used:
                continue
            grid[r][c] = d
            total += count_solutions(grid, limit - total)
            grid[r][c] = 0
            if total >= limit:
                return total
        return total

    for offset in range(6):
        s = sudoku_for_date(date(2026, 12, 9 + offset))
        assert len(s.grid) == 6 and all(len(r) == 6 for r in s.grid)
        for r in range(6):
            assert sorted(s.solution[r]) == [1, 2, 3, 4, 5, 6]
            assert sorted(s.solution[i][r] for i in range(6)) == [1, 2, 3, 4, 5, 6]
            for c in range(6):
                if s.grid[r][c]:
                    assert s.grid[r][c] == s.solution[r][c]
        assert count_solutions([list(r) for r in s.grid]) == 1

    # Honeypot drops spam silently without saving
    store = Club55Store(sqlite_path=str(tmp_path / "hardening.db"))
    client = TestClient(create_app(store=store))
    spam = client.post(
        "/api/memories",
        data={"name": "Bot", "relationship": "other", "memory": "Buy stuff", "website": "https://spam.example"},
    )
    assert spam.status_code == 201
    assert store.list_memories() == []

    # Stale 'sent' job is automatically re-queued on next printer poll
    job = store.enqueue_print_job(memory_id="", label="stale test", width=576, height=10, raster_b64="AAAA")
    claimed = store.claim_next_print_job()
    assert claimed and claimed.id == job.id
    assert store.claim_next_print_job() is None

    old_ts = (datetime.now(timezone.utc) - timedelta(minutes=10)).isoformat()
    store._execute("UPDATE club55_print_jobs SET sent_at = ? WHERE id = ?", (old_ts, job.id))
    reclaimed = store.claim_next_print_job()
    assert reclaimed and reclaimed.id == job.id



def test_printer_polls_skip_the_database_unless_a_job_may_be_waiting(tmp_path: Path, monkeypatch):
    """Idle polls must not query Postgres, or Neon free compute never sleeps."""
    from datetime import datetime
    import time

    from club55.app import MIAMI_TZ, should_check_print_queue

    def at(hh: int, mm: int) -> datetime:
        return datetime(2026, 12, 15, hh, mm, 17, tzinfo=MIAMI_TZ)

    now = time.time()
    quiet = dict(now_ts=now, hint_until=0.0, last_check=now - 60)
    assert not should_check_print_queue(at(14, 7), **quiet)
    assert should_check_print_queue(at(7, 40), **quiet)  # 7 a.m. ticket window
    assert should_check_print_queue(at(14, 30), **quiet)  # half-hourly sweep
    assert should_check_print_queue(at(14, 7), now_ts=now, hint_until=now + 5, last_check=now - 60)
    assert should_check_print_queue(at(14, 7), now_ts=now, hint_until=0.0, last_check=now - 1801)

    monkeypatch.setenv("PRINTER_SECRET", "printer-tok")
    store = Club55Store(sqlite_path=str(tmp_path / "idle.db"))
    app = create_app(store=store)
    client = TestClient(app)
    store.enqueue_print_job(memory_id="", label="queued elsewhere", width=576, height=8, raster_b64="AA==")

    calls = []
    original_claim = store.claim_next_print_job
    monkeypatch.setattr(store, "claim_next_print_job", lambda: calls.append(1) or original_claim())

    def poll():
        return client.post(
            "/api/epson-print?token=printer-tok",
            content="ConnectionType=GetRequest&ID=club55",
            headers={"Content-Type": "application/x-www-form-urlencoded"},
        )

    monkeypatch.setattr("club55.app.should_check_print_queue", lambda *a, **k: False)
    assert poll().text == ""
    assert calls == []  # the database was not touched
    assert app.state.last_printer_poll  # but the poll was still recorded in memory

    monkeypatch.setattr("club55.app.should_check_print_queue", lambda *a, **k: True)
    assert "<printjobid>" in poll().text
    assert calls == [1]
