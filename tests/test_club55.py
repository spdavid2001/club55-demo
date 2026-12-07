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
