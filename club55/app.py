"""FastAPI application for Club 55 (memory form, admin queue, Epson Server Direct Print)."""

from __future__ import annotations

import asyncio
from datetime import datetime
import hashlib
import hmac
import json
import os
from pathlib import Path
import time
from typing import Any
from urllib.parse import parse_qs, quote
from zoneinfo import ZoneInfo

from fastapi import Depends, FastAPI, File, Form, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from pydantic import BaseModel

from .mailer import (
    ComposedEmail,
    EmailContent,
    EmailNotConfigured,
    compose_email,
    delivery_mode,
    email_configured,
    email_recipients,
    send_email,
)
from .epson import build_print_request_xml, parse_set_response_xml
from .renderer import (
    TicketPayload,
    dither_photo_to_1bit_png,
    image_to_epson_raster_b64,
    image_to_png_bytes,
    photo_to_color_jpeg,
    render_ticket_image,
)
from .store import Club55Store, MemoryRecord
from .news import fetch_daily_news, news_from_json, news_to_json
from .weather import fetch_miami_weather

ROOT_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = Path(__file__).resolve().parent / "templates"
MIAMI_TZ = ZoneInfo("America/New_York")

# The printer polls /api/epson-print every ~30 seconds. Any database query keeps
# Neon's free compute awake for 5 minutes, so querying on every poll would keep it
# on around the clock (~180 CU-hours a month against the 100 included) and the
# database would stop mid-month. Polls therefore only reach the database when a
# job may be waiting; see should_check_print_queue().
QUEUE_SWEEP_MINUTES = 30  # worst-case delay for a job queued from another instance
DAILY_WINDOW_MINUTES = (7 * 60, 8 * 60 + 15)  # Hobby crons fire any time within the hour
QUEUE_HINT_SECONDS = 15 * 60  # after a job is queued or the admin page is open
MAX_PHOTO_BYTES = 8 * 1024 * 1024  # 8 MB upload cap


class LoginBody(BaseModel):
    password: str


class MemoryPatch(BaseModel):
    name: str | None = None
    relationship: str | None = None
    relationship_detail: str | None = None
    language: str | None = None
    memory: str | None = None
    year_place: str | None = None
    preferred_date: str | None = None
    status: str | None = None
    queue_order: int | None = None


class EmailSendBody(BaseModel):
    to: str | None = None  # a test address; when set, nothing is marked delivered
    unveiling: bool | None = None  # None: unveiling edition only if never sent before


def _admin_password() -> str:
    return os.environ.get("ADMIN_PASSWORD", "").strip()


def _printer_secret() -> str:
    return os.environ.get("PRINTER_SECRET", "").strip()


def _cron_secret() -> str:
    return os.environ.get("CRON_SECRET", "").strip()


def _cookie_token(password: str) -> str:
    return hmac.new(password.encode("utf-8"), b"club55-admin-session-v1", hashlib.sha256).hexdigest()


def _is_admin(request: Request) -> bool:
    pw = _admin_password()
    if not pw:
        return False
    hdr = request.headers.get("x-admin-password", "")
    if hdr and hmac.compare_digest(hdr, pw):
        return True
    cookie = request.cookies.get("club55_admin", "")
    return bool(cookie and hmac.compare_digest(cookie, _cookie_token(pw)))


def _verify_admin(request: Request) -> None:
    if not _admin_password():
        raise HTTPException(status_code=503, detail="ADMIN_PASSWORD is not configured")
    if not _is_admin(request):
        raise HTTPException(status_code=401, detail="Admin authentication required")


def _verify_printer_token(request: Request) -> None:
    secret = _printer_secret()
    if not secret:
        raise HTTPException(status_code=503, detail="PRINTER_SECRET is not configured")
    token = request.query_params.get("token", "") or request.headers.get("x-printer-token", "")
    if not token or not hmac.compare_digest(token, secret):
        raise HTTPException(status_code=403, detail="Invalid printer token")


def should_check_print_queue(
    now_miami: datetime, *, now_ts: float, hint_until: float, last_check: float
) -> bool:
    """Decide whether a printer poll should query the database for queued jobs."""
    if now_ts < hint_until:
        return True  # this instance just queued a job, or the admin page is open
    minutes = now_miami.hour * 60 + now_miami.minute
    if DAILY_WINDOW_MINUTES[0] <= minutes < DAILY_WINDOW_MINUTES[1]:
        return True  # the 7 a.m. ticket
    if now_miami.minute % QUEUE_SWEEP_MINUTES == 0:
        return True  # periodic sweep, for jobs queued on another instance
    return now_ts - last_check >= QUEUE_SWEEP_MINUTES * 60


def printer_poll_url(base_url: str = "") -> str:
    """The Server Direct Print URL to type into the printer, token included ("" if unset)."""
    secret = _printer_secret()
    if not base_url:
        host = (
            os.environ.get("PUBLIC_BASE_URL", "").strip()
            or os.environ.get("VERCEL_PROJECT_PRODUCTION_URL", "").strip()
        )
        if not host:
            return ""
        base_url = host if host.startswith("http") else f"https://{host}"
    base_url = base_url.rstrip("/")
    return f"{base_url}/api/epson-print" + (f"?token={quote(secret, safe='')}" if secret else "")


def create_app(store: Club55Store | None = None) -> FastAPI:
    app = FastAPI(title="Club 55", docs_url=None, redoc_url=None)
    app.state.store = store
    app.state.queue_hint_until = 0.0
    app.state.last_queue_check = time.time()
    app.state.last_printer_poll = ""

    def _wake_print_queue() -> None:
        app.state.queue_hint_until = time.time() + QUEUE_HINT_SECONDS

    def _last_printer_poll(st: Club55Store) -> str:
        # Polls that skip the database only update this instance's memory.
        return max(app.state.last_printer_poll, st.get_meta("last_printer_poll", ""))

    def get_store() -> Club55Store:
        if app.state.store is None:
            app.state.store = Club55Store()
        return app.state.store

    def _todays_news(language: str) -> tuple:
        """Fetch today's headlines once per day and language, so reprints match."""
        st = get_store()
        lang = "en" if language == "en" else "es"
        key = f"news:{datetime.now(MIAMI_TZ).date().isoformat()}:{lang}"
        cached = st.get_meta(key, "")
        if cached:
            return tuple(news_from_json(cached))
        items = fetch_daily_news(lang)
        if items:
            st.set_meta(key, news_to_json(items))
        return tuple(items)

    def _render_memory_ticket(
        mem: MemoryRecord,
        *,
        ticket_number: int | None = None,
        live_weather: bool = False,
        weather=None,
    ):
        st = get_store()
        all_mems = [m for m in st.list_memories() if m.status != "archived"]
        total = max(len(all_mems), 1)
        idx = next((i + 1 for i, m in enumerate(all_mems) if m.id == mem.id), 1)
        if weather is None:
            weather = fetch_miami_weather() if live_weather else None
        today_miami = datetime.now(MIAMI_TZ).date()
        payload = TicketPayload(
            name=mem.name,
            relationship=mem.relationship,
            relationship_detail=mem.relationship_detail,
            language=mem.language,
            memory=mem.memory,
            year_place=mem.year_place,
            photo_png=mem.photo_bytes,
            ticket_date=today_miami,
            memory_index=idx,
            memory_total=total,
            ticket_number=ticket_number or int(st.get_meta("ticket_counter", "0") or "0") + 1,
            **({"weather": weather} if weather is not None else {}),
            news=_todays_news(mem.language),
        )
        return render_ticket_image(payload)

    def _compose_memory_email(mem: MemoryRecord, *, unveiling: bool | None = None) -> ComposedEmail:
        st = get_store()
        if unveiling is None:
            unveiling = not st.get_meta("email_unveiled_at", "")
        active = sorted((m for m in st.list_memories() if m.status != "archived"), key=lambda m: m.created_at)
        contributors: list[str] = []
        for m in active:
            n = m.name.strip()
            if n and n.lower() not in {c.lower() for c in contributors}:
                contributors.append(n)
        delivered = int(st.get_meta("email_delivered_count", "0") or "0")
        weather = fetch_miami_weather()
        news = _todays_news(mem.language)
        ticket = image_to_png_bytes(_render_memory_ticket(mem, weather=weather))
        return compose_email(
            EmailContent(
                name=mem.name,
                relationship=mem.relationship,
                relationship_detail=mem.relationship_detail,
                language=mem.language,
                memory=mem.memory,
                year_place=mem.year_place,
                photo_png=mem.photo_bytes,
                photo_jpeg=st.get_photo_jpeg(mem.id),
                ticket_png=ticket,
                day=datetime.now(MIAMI_TZ).date(),
                memory_index=delivered + 1,
                memory_total=max(len(active), 1),
                weather=weather,
                news=news,
                unveiling=unveiling,
                contributors=tuple(contributors),
                printer_pending=delivery_mode() == "email",
                # Setup steps until the printer has checked in for the first time.
                printer_setup_url=(
                    printer_poll_url() if unveiling and _printer_secret() and not _last_printer_poll(st) else ""
                ),
                recipient=os.environ.get("RECIPIENT_NAME", "Daniel").strip() or "Daniel",
            )
        )

    def _deliver_email(
        mem: MemoryRecord,
        *,
        to: str | None = None,
        unveiling: bool | None = None,
        mark_delivered: bool = True,
    ) -> dict[str, Any]:
        """Send a memory by email. A test send (to=...) changes no state."""
        st = get_store()
        if unveiling is None:
            unveiling = not st.get_meta("email_unveiled_at", "")
        email = _compose_memory_email(mem, unveiling=unveiling)
        sent = send_email(email, to=[to] if to else None)
        result = {**sent, "subject": email.subject, "unveiling": unveiling, "test": bool(to)}
        if to:
            return result
        now = datetime.now(MIAMI_TZ).isoformat()
        if unveiling and not st.get_meta("email_unveiled_at", ""):
            st.set_meta("email_unveiled_at", now)
        st.set_meta("email_delivered_count", str(int(st.get_meta("email_delivered_count", "0") or "0") + 1))
        if mark_delivered and mem.status in ("pending", "approved"):
            st.update_memory(mem.id, {"status": "printed", "printed_at": now})
            st.set_meta("last_printed_relationship", mem.relationship)
        st.set_meta(
            "last_email_delivery",
            json.dumps({"at": now, "memory_id": mem.id, "name": mem.name, "subject": email.subject, "to": sent["to"]}),
        )
        return result

    # --- Pages ---

    @app.get("/", response_class=HTMLResponse)
    def submit_page() -> HTMLResponse:
        html = (TEMPLATES_DIR / "submit.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    @app.get("/admin", response_class=HTMLResponse)
    def admin_page() -> HTMLResponse:
        html = (TEMPLATES_DIR / "admin.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    @app.get("/demo", response_class=HTMLResponse)
    def demo_page() -> HTMLResponse:
        html = (ROOT_DIR / "index.html").read_text(encoding="utf-8")
        return HTMLResponse(html)

    # --- Health ---

    @app.get("/api/health")
    def health() -> dict[str, Any]:
        st = get_store()
        return {
            "ok": True,
            "storage": "postgres" if st.is_postgres else "sqlite",
            "last_printer_poll": _last_printer_poll(st),
        }

    # --- Public submission & live thermal preview ---

    @app.post("/api/preview")
    async def preview_ticket(
        name: str = Form(""),
        relationship: str = Form(""),
        relationship_detail: str = Form(""),
        language: str = Form("es"),
        memory: str = Form(""),
        year_place: str = Form(""),
        photo: UploadFile | None = File(None),
    ) -> Response:
        photo_png: bytes | None = None
        if photo and photo.filename:
            raw = await photo.read()
            if len(raw) > MAX_PHOTO_BYTES:
                raise HTTPException(status_code=413, detail="Photo exceeds 8 MB limit")
            if raw:
                try:
                    photo_png = dither_photo_to_1bit_png(raw)
                except Exception as exc:
                    raise HTTPException(status_code=400, detail="Unsupported image format") from exc

        today_miami = datetime.now(MIAMI_TZ).date()
        lang = "en" if language == "en" else "es"
        news = await asyncio.to_thread(_todays_news, lang)
        payload = TicketPayload(
            name=name.strip() or ("Tu nombre" if lang != "en" else "Your name"),
            relationship=relationship if relationship in ("family", "friend", "other") else "other",
            relationship_detail=relationship_detail.strip(),
            language=lang,
            memory=memory.strip() or (
                "Escribe tu mensajito arriba para verlo aquí."
                if lang != "en"
                else "Write your note above to preview it here."
            ),
            year_place=year_place.strip(),
            photo_png=photo_png,
            ticket_date=today_miami,
            memory_index=1,
            memory_total=55,
            ticket_number=1,
            news=news,
        )
        img = render_ticket_image(payload)
        return Response(content=image_to_png_bytes(img), media_type="image/png")

    @app.post("/api/memories")
    async def submit_memory(
        name: str = Form(...),
        relationship: str = Form(""),
        relationship_detail: str = Form(""),
        language: str = Form("es"),
        memory: str = Form(...),
        year_place: str = Form(""),
        preferred_date: str = Form(""),
        contact: str = Form(""),
        website: str = Form(""),
        photo: UploadFile | None = File(None),
    ) -> JSONResponse:
        if website.strip():
            # Invisible honeypot triggered by automated spam; succeed silently without storing.
            return JSONResponse({"id": "ignored", "status": "pending", "preview_url": ""}, status_code=201)

        clean_name = name.strip()
        clean_memory = memory.strip()
        if not clean_name or len(clean_name) > 80:
            raise HTTPException(status_code=400, detail="Name is required (max 80 chars)")
        if not clean_memory or len(clean_memory) > 500:
            raise HTTPException(status_code=400, detail="Memory is required (max 500 chars)")

        if relationship not in ("family", "friend", "other"):
            raise HTTPException(status_code=400, detail="Choose how you know Daniel")

        photo_png: bytes | None = None
        photo_jpeg: bytes | None = None
        if photo and photo.filename:
            raw = await photo.read(MAX_PHOTO_BYTES + 1)
            if len(raw) > MAX_PHOTO_BYTES:
                raise HTTPException(status_code=413, detail="Photo exceeds 8 MB limit")
            if raw:
                try:
                    photo_png = dither_photo_to_1bit_png(raw)
                    photo_jpeg = photo_to_color_jpeg(raw)
                except Exception as exc:
                    raise HTTPException(status_code=400, detail="Unsupported image format") from exc

        rec = get_store().create_memory(
            name=clean_name,
            relationship=relationship,
            relationship_detail=relationship_detail[:60],
            language=language,
            memory=clean_memory,
            year_place=year_place[:80],
            preferred_date=preferred_date[:10],
            contact=contact[:120],
            photo_png=photo_png,
            photo_jpeg=photo_jpeg,
            status="pending",
        )
        return JSONResponse(
            {
                "id": rec.id,
                "status": rec.status,
                "preview_url": f"/api/memories/{rec.id}/ticket.png",
            },
            status_code=201,
        )

    @app.get("/api/memories/{memory_id}/ticket.png")
    def memory_ticket_png(memory_id: str, request: Request, live: bool = False) -> Response:
        mem = get_store().get_memory(memory_id)
        if not mem:
            raise HTTPException(status_code=404, detail="Memory not found")
        use_live = live and _is_admin(request)
        img = _render_memory_ticket(mem, live_weather=use_live)
        return Response(content=image_to_png_bytes(img), media_type="image/png")

    # --- Admin Auth ---

    @app.post("/api/admin/login")
    def admin_login(body: LoginBody, response: Response) -> dict[str, Any]:
        pw = _admin_password()
        if not pw:
            raise HTTPException(status_code=503, detail="ADMIN_PASSWORD is not configured")
        if not hmac.compare_digest(body.password, pw):
            raise HTTPException(status_code=401, detail="Wrong password")
        response.set_cookie(
            key="club55_admin",
            value=_cookie_token(pw),
            httponly=True,
            samesite="lax",
            secure=bool(os.environ.get("VERCEL")),
            max_age=60 * 60 * 24 * 30,
        )
        return {"ok": True}

    @app.post("/api/admin/logout")
    def admin_logout(response: Response) -> dict[str, Any]:
        response.delete_cookie("club55_admin")
        return {"ok": True}

    # --- Admin Queue & Printer Controls ---

    @app.get("/api/admin/state", dependencies=[Depends(_verify_admin)])
    def admin_state(request: Request) -> dict[str, Any]:
        st = get_store()
        _wake_print_queue()  # someone is managing the queue; print their jobs promptly
        epson_url = printer_poll_url(str(request.base_url))
        return {
            "storage": "postgres" if st.is_postgres else "sqlite",
            "last_printer_poll": _last_printer_poll(st),
            "last_daily_dispatch_date": st.get_meta("last_daily_dispatch_date", ""),
            "epson_url": epson_url,
            "delivery_mode": delivery_mode(),
            "email_configured": email_configured(),
            "email_to": email_recipients(),
            "email_unveiled_at": st.get_meta("email_unveiled_at", ""),
            "last_email_delivery": json.loads(st.get_meta("last_email_delivery", "") or "null"),
            "memories": [m.to_dict() for m in st.list_memories()],
            "jobs": [j.to_dict() for j in st.list_print_jobs(40)],
        }

    @app.patch("/api/admin/memories/{memory_id}", dependencies=[Depends(_verify_admin)])
    def admin_update_memory(memory_id: str, patch: MemoryPatch) -> dict[str, Any]:
        st = get_store()
        fields = {k: v for k, v in patch.model_dump().items() if v is not None}
        updated = st.update_memory(memory_id, fields)
        if not updated:
            raise HTTPException(status_code=404, detail="Memory not found")
        if st.has_queued_jobs_for_memory(memory_id):
            img = _render_memory_ticket(updated, live_weather=True)
            w, h, b64 = image_to_epson_raster_b64(img)
            st.update_queued_jobs_for_memory(
                memory_id,
                label=f"Memory from {updated.name}",
                width=w,
                height=h,
                raster_b64=b64,
            )
        return updated.to_dict()

    @app.delete("/api/admin/memories/{memory_id}", dependencies=[Depends(_verify_admin)])
    def admin_delete_memory(memory_id: str) -> dict[str, Any]:
        if not get_store().delete_memory(memory_id):
            raise HTTPException(status_code=404, detail="Memory not found")
        return {"deleted": True}

    @app.post("/api/admin/memories/{memory_id}/print", dependencies=[Depends(_verify_admin)])
    def admin_print_memory(memory_id: str) -> dict[str, Any]:
        st = get_store()
        mem = st.get_memory(memory_id)
        if not mem:
            raise HTTPException(status_code=404, detail="Memory not found")
        tnum = st.next_ticket_number()
        img = _render_memory_ticket(mem, ticket_number=tnum, live_weather=True)
        w, h, b64 = image_to_epson_raster_b64(img)
        _wake_print_queue()
        job = st.enqueue_print_job(
            memory_id=mem.id,
            label=f"Memory from {mem.name}",
            width=w,
            height=h,
            raster_b64=b64,
        )
        return job.to_dict()

    @app.get("/api/admin/memories/{memory_id}/email.html", dependencies=[Depends(_verify_admin)])
    def admin_email_preview(memory_id: str, unveiling: bool | None = None) -> HTMLResponse:
        mem = get_store().get_memory(memory_id)
        if not mem:
            raise HTTPException(status_code=404, detail="Memory not found")
        return HTMLResponse(_compose_memory_email(mem, unveiling=unveiling).html_with_data_uris())

    @app.post("/api/admin/memories/{memory_id}/email", dependencies=[Depends(_verify_admin)])
    def admin_email_memory(memory_id: str, body: EmailSendBody) -> dict[str, Any]:
        mem = get_store().get_memory(memory_id)
        if not mem:
            raise HTTPException(status_code=404, detail="Memory not found")
        to = body.to.strip() if body.to is not None else None
        if to is not None and ("@" not in to or len(to) > 254):
            raise HTTPException(status_code=400, detail="Invalid test address")
        try:
            return _deliver_email(mem, to=to, unveiling=body.unveiling)
        except EmailNotConfigured as exc:
            raise HTTPException(status_code=503, detail=str(exc)) from exc
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Email failed: {exc}") from exc

    @app.post("/api/admin/test-print", dependencies=[Depends(_verify_admin)])
    def admin_test_print() -> dict[str, Any]:
        st = get_store()
        tnum = st.next_ticket_number()
        today_miami = datetime.now(MIAMI_TZ).date()
        payload = TicketPayload(
            name="Club 55",
            relationship="family",
            relationship_detail="Prueba / Test",
            language="es",
            memory=(
                "¡Impresora conectada y lista para los 55 de Daniel! "
                "Cada mañana a las 7:00 a. m. saldrá un recuerdo nuevo de su gente."
            ),
            year_place="Prueba de conexión",
            ticket_date=today_miami,
            weather=fetch_miami_weather(),
            news=_todays_news("es"),
            memory_index=0,
            memory_total=55,
            ticket_number=tnum,
        )
        img = render_ticket_image(payload)
        w, h, b64 = image_to_epson_raster_b64(img)
        _wake_print_queue()
        job = st.enqueue_print_job(
            memory_id="",
            label="Test print (Club 55 connected)",
            width=w,
            height=h,
            raster_b64=b64,
        )
        return job.to_dict()

    @app.post("/api/admin/jobs/{job_id}/retry", dependencies=[Depends(_verify_admin)])
    def admin_retry_job(job_id: str) -> dict[str, Any]:
        _wake_print_queue()
        if not get_store().retry_print_job(job_id):
            raise HTTPException(status_code=404, detail="Job not found")
        return {"ok": True}

    def _run_daily_dispatch(*, force: bool = False) -> dict[str, Any]:
        st = get_store()
        today = datetime.now(MIAMI_TZ).date()
        iso = today.isoformat()
        if not force and st.get_meta("last_daily_dispatch_date", "") == iso:
            return {"skipped": True, "reason": f"Already dispatched for {iso}"}
        mem = st.pick_next_daily_memory(today)
        if not mem:
            return {"skipped": True, "reason": "No approved memories in queue"}
        mode = delivery_mode()
        result: dict[str, Any] = {"dispatched": True, "date": iso, "memory_id": mem.id, "mode": mode}
        if mode in ("printer", "both"):
            tnum = st.next_ticket_number()
            img = _render_memory_ticket(mem, ticket_number=tnum, live_weather=True)
            w, h, b64 = image_to_epson_raster_b64(img)
            _wake_print_queue()
            job = st.enqueue_print_job(
                memory_id=mem.id,
                label=f"Daily {iso} · {mem.name}",
                width=w,
                height=h,
                raster_b64=b64,
            )
            result["job"] = job.to_dict()
        if mode in ("email", "both"):
            try:
                result["email"] = _deliver_email(mem, mark_delivered=mode == "email")
            except Exception as exc:
                if mode == "email":
                    # Leave the day undispatched so an admin can retry.
                    return {"dispatched": False, "date": iso, "memory_id": mem.id, "error": f"Email failed: {exc}"}
                result["email_error"] = str(exc)
        st.set_meta("last_daily_dispatch_date", iso)
        return result

    @app.post("/api/admin/daily-dispatch", dependencies=[Depends(_verify_admin)])
    def admin_trigger_daily(force: bool = True) -> dict[str, Any]:
        return _run_daily_dispatch(force=force)

    @app.get("/api/cron/daily")
    def cron_daily(request: Request) -> dict[str, Any]:
        cron_sec = _cron_secret()
        printer_sec = _printer_secret()
        auth = request.headers.get("authorization", "")
        token = request.query_params.get("token", "")
        authorized = False
        if cron_sec and hmac.compare_digest(auth, f"Bearer {cron_sec}"):
            authorized = True
        if delivery_mode() == "printer" and printer_sec and token and hmac.compare_digest(token, printer_sec):
            authorized = True
        if not authorized:
            raise HTTPException(status_code=401, detail="Unauthorized cron call")
        # Both 11:00 UTC (7am EDT) and 12:00 UTC (7am EST) trigger this endpoint;
        # skip the off-season slot unless force=1 is passed.
        now_miami = datetime.now(MIAMI_TZ)
        if request.query_params.get("slot") in ("edt", "est") and now_miami.hour != 7:
            return {"skipped": True, "reason": f"Not 7am Miami time (hour={now_miami.hour})"}
        return _run_daily_dispatch(force=False)

    # --- Epson Server Direct Print ---

    @app.post("/api/epson-print")
    async def epson_server_direct_print(request: Request) -> Response:
        _verify_printer_token(request)
        now_miami = datetime.now(MIAMI_TZ)
        now_ts = time.time()
        app.state.last_printer_poll = now_miami.isoformat()

        raw_body = (await request.body()).decode("utf-8", errors="replace")
        form = {k: v[0] for k, v in parse_qs(raw_body, keep_blank_values=True).items()}
        conn_type = form.get("ConnectionType", "")

        if conn_type == "SetResponse":
            st = get_store()
            st.set_meta("last_printer_poll", app.state.last_printer_poll)
            resp_xml = form.get("ResponseFile", "")
            parsed = parse_set_response_xml(resp_xml)
            if parsed.job_id:
                st.complete_print_job(
                    parsed.job_id,
                    success=parsed.success,
                    error_code=parsed.code,
                )
            return PlainTextResponse("", status_code=200, media_type="text/xml; charset=utf-8")

        if conn_type == "GetRequest" or not conn_type:
            if not should_check_print_queue(
                now_miami,
                now_ts=now_ts,
                hint_until=app.state.queue_hint_until,
                last_check=app.state.last_queue_check,
            ):
                return PlainTextResponse("", status_code=200, media_type="text/xml; charset=utf-8")
            app.state.last_queue_check = now_ts
            st = get_store()
            st.set_meta("last_printer_poll", app.state.last_printer_poll)
            job = st.claim_next_print_job()
            if not job:
                return PlainTextResponse("", status_code=200, media_type="text/xml; charset=utf-8")
            _wake_print_queue()  # more jobs may be right behind this one
            xml = build_print_request_xml(
                job_id=job.id,
                width=job.width,
                height=job.height,
                raster_b64=job.raster_b64,
            )
            return Response(content=xml, status_code=200, media_type="text/xml; charset=utf-8")

        return PlainTextResponse("", status_code=200, media_type="text/xml; charset=utf-8")

    return app


app = create_app()
