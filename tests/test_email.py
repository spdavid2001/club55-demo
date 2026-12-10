"""Tests for email delivery (the Grand Unveiling and daily memory emails)."""

from __future__ import annotations

from datetime import date
from pathlib import Path

from fastapi.testclient import TestClient

import club55.app as app_module
from club55 import mailer
from club55.app import create_app
from club55.mailer import EmailContent, build_mime, compose_email
from club55.news import NewsItem
from club55.renderer import dither_photo_to_1bit_png
from club55.store import Club55Store
from club55.weather import DEFAULT_WEATHER

from test_club55 import _make_sample_jpeg


def _content(**kw) -> EmailContent:
    base = dict(
        name="Tata <script>",
        relationship="family",
        relationship_detail="",
        language="es",
        memory="Café Landwer con Mr T\nsegunda línea",
        year_place="Miami, 2025",
        photo_png=dither_photo_to_1bit_png(_make_sample_jpeg()),
        ticket_png=None,
        day=date(2026, 12, 10),
        memory_index=1,
        memory_total=5,
        news=(NewsItem("business", "NEGOCIOS", "Titular & más", "Fuente"),),
        unveiling=True,
        contributors=("David", "Tata"),
    )
    base.update(kw)
    return EmailContent(**base)


def test_compose_unveiling_and_daily_editions():
    unveil = compose_email(_content())
    assert "La Gran Revelación" in unveil.subject
    assert "LA GRAN REVELACI" in unveil.html.upper()
    assert "CON LA COMPLICIDAD DE" in unveil.html
    assert "Tata &lt;script&gt;" in unveil.html and "<script>" not in unveil.html
    assert "Titular &amp; más" in unveil.html
    assert "viene en camino" in unveil.html
    cids = {img.cid for img in unveil.images}
    assert cids == {"club55-crest", "club55-photo"}
    for cid in cids:
        assert f"cid:{cid}" in unveil.html
    preview = unveil.html_with_data_uris()
    assert "cid:" not in preview and "data:image/png;base64," in preview

    daily = compose_email(_content(unveiling=False, language="en", photo_png=None))
    assert daily.subject.startswith("Club 55 · Today's memory, from Tata")
    assert "Good morning, Daniel." in daily.html
    assert "COMPLICITY" not in daily.html
    assert {img.cid for img in daily.images} == {"club55-crest"}

    msg = build_mime(unveil, sender="club@example.com", to=["dad@example.com"])
    assert msg["To"] == "dad@example.com"
    raw = msg.as_string()
    assert "Content-ID: <club55-crest>" in raw and "multipart/related" in raw


def test_email_delivery_flow(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setenv("CRON_SECRET", "cron")
    monkeypatch.setattr(app_module, "fetch_miami_weather", lambda: DEFAULT_WEATHER)
    monkeypatch.setattr(app_module, "fetch_daily_news", lambda lang: [])
    sent: list[tuple[str, list[str] | None]] = []
    monkeypatch.setattr(app_module, "send_email", lambda email, to=None: sent.append((email.subject, to)) or {"transport": "fake", "to": to or ["dad@example.com"], "id": "x"})

    store = Club55Store(sqlite_path=str(tmp_path / "t.db"))
    client = TestClient(create_app(store=store))
    assert client.post("/api/admin/login", json={"password": "pw"}).status_code == 200

    m1 = store.create_memory(name="Tata", relationship="family", relationship_detail="", language="es",
                             memory="Cafe Landwer con Mr T", year_place="", preferred_date="", contact="",
                             photo_png=None, status="approved")
    m2 = store.create_memory(name="Carlos", relationship="friend", relationship_detail="", language="es",
                             memory="El dominó del jueves", year_place="", preferred_date="", contact="",
                             photo_png=None, status="approved")

    # Preview and test send change nothing
    prev = client.get(f"/api/admin/memories/{m1.id}/email.html")
    assert prev.status_code == 200 and "Gran Revelaci" in prev.text
    r = client.post(f"/api/admin/memories/{m1.id}/email", json={"to": "test@example.com"})
    assert r.status_code == 200 and r.json()["test"] is True and r.json()["unveiling"] is True
    assert sent[-1][1] == ["test@example.com"]
    assert store.get_meta("email_unveiled_at", "") == ""
    assert store.get_memory(m1.id).status == "approved"
    for invalid_address in ("nope", " "):
        assert client.post(
            f"/api/admin/memories/{m1.id}/email", json={"to": invalid_address}
        ).status_code == 400
    assert len(sent) == 1

    # Printer mode (default) never emails
    monkeypatch.setenv("DELIVERY_MODE", "printer")
    res = client.post("/api/admin/daily-dispatch").json()
    assert "email" not in res and "job" in res
    store._execute("DELETE FROM club55_print_jobs")

    # Email mode: first dispatch is the unveiling, the memory is marked delivered
    monkeypatch.setenv("DELIVERY_MODE", "email")
    res = client.post("/api/admin/daily-dispatch").json()
    assert res["dispatched"] and "job" not in res and res["email"]["unveiling"] is True
    first = res["memory_id"]
    assert store.get_memory(first).status == "printed"
    assert store.get_meta("email_unveiled_at", "")
    assert "Gran Revelaci" in sent[-1][0]

    # Second dispatch: daily edition, a different memory
    res = client.post("/api/admin/daily-dispatch").json()
    assert res["email"]["unveiling"] is False and res["memory_id"] != first
    assert "recuerdo de hoy" in sent[-1][0]
    assert store.get_meta("email_delivered_count") == "2"
    state = client.get("/api/admin/state").json()
    assert state["delivery_mode"] == "email" and state["last_email_delivery"]["memory_id"] == res["memory_id"]

    # A failed email leaves the day undispatched
    def boom(email, to=None):
        raise RuntimeError("smtp down")

    monkeypatch.setattr(app_module, "send_email", boom)
    m3 = store.create_memory(name="Ana", relationship="family", relationship_detail="", language="es",
                             memory="Hola", year_place="", preferred_date="", contact="",
                             photo_png=None, status="approved")
    store.set_meta("last_daily_dispatch_date", "")
    res = client.post("/api/admin/daily-dispatch?force=false").json()
    assert res["dispatched"] is False and "smtp down" in res["error"]
    assert store.get_meta("last_daily_dispatch_date", "") == ""
    assert store.get_memory(m3.id).status == "approved"
    assert m2.id  # silence unused


def test_send_email_requires_configuration(monkeypatch):
    for k in ("RESEND_API_KEY", "SMTP_HOST", "SMTP_PASSWORD", "SMTP_PASS", "EMAIL_FROM", "SMTP_USER", "EMAIL_TO"):
        monkeypatch.delenv(k, raising=False)
    assert not mailer.email_configured()
    try:
        mailer.send_email(compose_email(_content()), to=["a@example.com"])
    except mailer.EmailNotConfigured:
        pass
    else:
        raise AssertionError("expected EmailNotConfigured")
    monkeypatch.setenv("EMAIL_TO", "a@example.com; b@example.com")
    assert mailer.email_recipients() == ["a@example.com", "b@example.com"]


def test_uploaded_jpeg_is_used_in_email(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("ADMIN_PASSWORD", "pw")
    monkeypatch.setattr(app_module, "fetch_miami_weather", lambda: DEFAULT_WEATHER)
    monkeypatch.setattr(app_module, "fetch_daily_news", lambda lang: [])
    sent = []

    def capture(email, to=None):
        sent.append(build_mime(email, sender="club@example.com", to=to))
        return {"transport": "fake", "to": to}

    monkeypatch.setattr(app_module, "send_email", capture)
    db_path = str(tmp_path / "former-schema.db")
    store = Club55Store(sqlite_path=db_path)
    store._execute("ALTER TABLE club55_memories DROP COLUMN photo_jpeg_b64")
    store._execute(
        "INSERT INTO club55_memories (id, name, relationship, memory, created_at) "
        "VALUES ('legacy', 'Tata', 'family', 'Hola', '2026-12-09')"
    )
    store = Club55Store(sqlite_path=db_path)
    assert store.get_memory("legacy").name == "Tata"
    assert store.get_photo_jpeg("legacy") is None
    client = TestClient(create_app(store=store))

    details = {"name": "Tata", "memory": "En Mallorca"}
    assert client.post("/api/memories", data=details).status_code == 400
    assert client.post("/api/memories", data={**details, "relationship": "invalid"}).status_code == 400
    jpeg = _make_sample_jpeg()
    response = client.post(
        "/api/memories",
        data={**details, "relationship": "family"},
        files={"photo": ("mallorca.jpg", jpeg, "image/jpeg")},
    )
    assert response.status_code == 201
    memory_id = response.json()["id"]
    memory = store.get_memory(memory_id)
    assert memory.photo_bytes == dither_photo_to_1bit_png(jpeg)
    assert not memory.preferred_date and not memory.contact

    headers = {"x-admin-password": "pw"}
    preview = client.get(f"/api/admin/memories/{memory_id}/email.html", headers=headers)
    assert preview.status_code == 200 and "data:image/jpeg;base64," in preview.text
    result = client.post(
        f"/api/admin/memories/{memory_id}/email",
        headers=headers,
        json={"to": "test@example.com"},
    )
    assert result.status_code == 200
    photo = next(part for part in sent[0].walk() if part["Content-ID"] == "<club55-photo>")
    assert photo.get_content_type() == "image/jpeg"
    assert photo.get_filename() == "recuerdo.jpg"
    assert photo.get_payload(decode=True) == jpeg


def test_unveiling_includes_printer_setup_steps_only_with_a_url():
    url = "https://club55.example/api/epson-print?token=abc%2Bdef"
    unveil = compose_email(_content(printer_setup_url=url))
    assert "CÓMO PONER EN MARCHA TU IMPRESORA" in unveil.html
    assert "Server Direct Print" in unveil.html and url in unveil.html
    assert url in unveil.text
    english = compose_email(_content(language="en", printer_setup_url=url))
    assert "HOW TO SET UP YOUR PRINTER" in english.html
    assert "PONER EN MARCHA" not in compose_email(_content()).html
    daily = compose_email(_content(unveiling=False, printer_setup_url=url))
    assert url not in daily.html
