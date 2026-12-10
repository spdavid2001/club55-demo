"""Storage layer for Club 55 (PostgreSQL via DATABASE_URL, SQLite fallback for local/dev)."""

from __future__ import annotations

import base64
from contextlib import closing
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
import os
from pathlib import Path
import sqlite3
from typing import Any
import uuid


STALE_SENT_SECONDS = 300


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass
class MemoryRecord:
    id: str
    name: str
    relationship: str
    relationship_detail: str
    language: str
    memory: str
    year_place: str
    preferred_date: str  # YYYY-MM-DD or ""
    contact: str
    photo_b64: str  # base64 1-bit PNG or ""
    status: str  # "pending" | "approved" | "printed" | "archived"
    queue_order: int
    created_at: str
    printed_at: str

    def to_dict(self, *, include_photo: bool = False) -> dict[str, Any]:
        d: dict[str, Any] = {
            "id": self.id,
            "name": self.name,
            "relationship": self.relationship,
            "relationship_detail": self.relationship_detail,
            "language": self.language,
            "memory": self.memory,
            "year_place": self.year_place,
            "preferred_date": self.preferred_date,
            "contact": self.contact,
            "has_photo": bool(self.photo_b64),
            "status": self.status,
            "queue_order": self.queue_order,
            "created_at": self.created_at,
            "printed_at": self.printed_at,
        }
        if include_photo:
            d["photo_b64"] = self.photo_b64
        return d

    @property
    def photo_bytes(self) -> bytes | None:
        if not self.photo_b64:
            return None
        return base64.b64decode(self.photo_b64)


@dataclass
class PrintJobRecord:
    id: str
    memory_id: str
    label: str
    width: int
    height: int
    raster_b64: str
    status: str  # "queued" | "sent" | "printed" | "error"
    error_code: str
    created_at: str
    sent_at: str
    completed_at: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "memory_id": self.memory_id,
            "label": self.label,
            "width": self.width,
            "height": self.height,
            "status": self.status,
            "error_code": self.error_code,
            "created_at": self.created_at,
            "sent_at": self.sent_at,
            "completed_at": self.completed_at,
        }


_SCHEMA_SQL = (
    """
    CREATE TABLE IF NOT EXISTS club55_memories (
        id TEXT PRIMARY KEY,
        name TEXT NOT NULL,
        relationship TEXT NOT NULL,
        relationship_detail TEXT NOT NULL DEFAULT '',
        language TEXT NOT NULL DEFAULT 'es',
        memory TEXT NOT NULL,
        year_place TEXT NOT NULL DEFAULT '',
        preferred_date TEXT NOT NULL DEFAULT '',
        contact TEXT NOT NULL DEFAULT '',
        photo_b64 TEXT NOT NULL DEFAULT '',
        status TEXT NOT NULL DEFAULT 'pending',
        queue_order INTEGER NOT NULL DEFAULT 0,
        created_at TEXT NOT NULL,
        printed_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS club55_print_jobs (
        id TEXT PRIMARY KEY,
        memory_id TEXT NOT NULL DEFAULT '',
        label TEXT NOT NULL DEFAULT '',
        width INTEGER NOT NULL,
        height INTEGER NOT NULL,
        raster_b64 TEXT NOT NULL,
        status TEXT NOT NULL DEFAULT 'queued',
        error_code TEXT NOT NULL DEFAULT '',
        created_at TEXT NOT NULL,
        sent_at TEXT NOT NULL DEFAULT '',
        completed_at TEXT NOT NULL DEFAULT ''
    )
    """,
    """
    CREATE TABLE IF NOT EXISTS club55_meta (
        key TEXT PRIMARY KEY,
        value TEXT NOT NULL
    )
    """,
)


class Club55Store:
    """Unified Postgres/SQLite store with automatic schema initialization."""

    def __init__(self, database_url: str | None = None, sqlite_path: str | None = None) -> None:
        self.database_url = (database_url or os.environ.get("DATABASE_URL", "")).strip()
        self.is_postgres = self.database_url.startswith(("postgres://", "postgresql://"))
        if not self.is_postgres:
            default_path = os.environ.get("CLUB55_DB_PATH") or (
                "/tmp/club55.db" if os.environ.get("VERCEL") else str(Path(__file__).resolve().parent.parent / "data" / "club55.db")
            )
            self.sqlite_path = sqlite_path or default_path
            Path(self.sqlite_path).parent.mkdir(parents=True, exist_ok=True)
        else:
            self.sqlite_path = ""
        self._init_schema()

    def _connect(self):
        if self.is_postgres:
            import psycopg
            return psycopg.connect(self.database_url, autocommit=True)
        conn = sqlite3.connect(self.sqlite_path)
        conn.row_factory = sqlite3.Row
        return conn

    def _q(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.is_postgres else sql

    def _execute(self, sql: str, params: tuple[Any, ...] = ()) -> list[tuple[Any, ...]]:
        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute(self._q(sql), params)
            rows = cur.fetchall() if cur.description else []
            if not self.is_postgres:
                conn.commit()
            return [tuple(r) for r in rows]
        finally:
            conn.close()

    def _init_schema(self) -> None:
        for stmt in _SCHEMA_SQL:
            self._execute(stmt)
        if self.is_postgres:
            self._execute("ALTER TABLE club55_memories ADD COLUMN IF NOT EXISTS photo_jpeg_b64 TEXT")
        else:
            with closing(self._connect()) as conn, conn:
                conn.execute("BEGIN IMMEDIATE")
                columns = conn.execute("PRAGMA table_info(club55_memories)").fetchall()
                if not any(column[1] == "photo_jpeg_b64" for column in columns):
                    conn.execute("ALTER TABLE club55_memories ADD COLUMN photo_jpeg_b64 TEXT")

    # --- Meta ---

    def get_meta(self, key: str, default: str = "") -> str:
        rows = self._execute("SELECT value FROM club55_meta WHERE key = ?", (key,))
        return str(rows[0][0]) if rows else default

    def set_meta(self, key: str, value: str) -> None:
        self._execute(
            "INSERT INTO club55_meta (key, value) VALUES (?, ?) "
            "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
            (key, value),
        )

    def next_ticket_number(self) -> int:
        current = int(self.get_meta("ticket_counter", "0") or "0") + 1
        self.set_meta("ticket_counter", str(current))
        return current

    # --- Memories ---

    def _row_to_memory(self, row: tuple[Any, ...]) -> MemoryRecord:
        return MemoryRecord(
            id=row[0],
            name=row[1],
            relationship=row[2],
            relationship_detail=row[3],
            language=row[4],
            memory=row[5],
            year_place=row[6],
            preferred_date=row[7],
            contact=row[8],
            photo_b64=row[9],
            status=row[10],
            queue_order=int(row[11]),
            created_at=row[12],
            printed_at=row[13],
        )

    def create_memory(
        self,
        *,
        name: str,
        relationship: str,
        memory: str,
        language: str = "es",
        relationship_detail: str = "",
        year_place: str = "",
        preferred_date: str = "",
        contact: str = "",
        photo_png: bytes | None = None,
        photo_jpeg: bytes | None = None,
        status: str = "pending",
    ) -> MemoryRecord:
        rows = self._execute("SELECT COALESCE(MAX(queue_order), 0) FROM club55_memories")
        next_order = int(rows[0][0]) + 10
        rec = MemoryRecord(
            id=f"mem_{uuid.uuid4().hex[:12]}",
            name=name.strip(),
            relationship=relationship if relationship in ("family", "friend", "other") else "other",
            relationship_detail=relationship_detail.strip(),
            language="en" if language == "en" else "es",
            memory=memory.strip(),
            year_place=year_place.strip(),
            preferred_date=preferred_date.strip(),
            contact=contact.strip(),
            photo_b64=base64.b64encode(photo_png).decode("ascii") if photo_png else "",
            status=status,
            queue_order=next_order,
            created_at=_utc_now(),
            printed_at="",
        )
        self._execute(
            """
            INSERT INTO club55_memories
            (id, name, relationship, relationship_detail, language, memory, year_place,
             preferred_date, contact, photo_b64, status, queue_order, created_at, printed_at, photo_jpeg_b64)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                rec.id,
                rec.name,
                rec.relationship,
                rec.relationship_detail,
                rec.language,
                rec.memory,
                rec.year_place,
                rec.preferred_date,
                rec.contact,
                rec.photo_b64,
                rec.status,
                rec.queue_order,
                rec.created_at,
                rec.printed_at,
                base64.b64encode(photo_jpeg).decode("ascii") if photo_jpeg else None,
            ),
        )
        return rec

    def list_memories(self) -> list[MemoryRecord]:
        rows = self._execute(
            """
            SELECT id, name, relationship, relationship_detail, language, memory, year_place,
                   preferred_date, contact, photo_b64, status, queue_order, created_at, printed_at
            FROM club55_memories
            ORDER BY queue_order ASC, created_at ASC
            """
        )
        return [self._row_to_memory(r) for r in rows]

    def get_memory(self, memory_id: str) -> MemoryRecord | None:
        rows = self._execute(
            """
            SELECT id, name, relationship, relationship_detail, language, memory, year_place,
                   preferred_date, contact, photo_b64, status, queue_order, created_at, printed_at
            FROM club55_memories
            WHERE id = ?
            """,
            (memory_id,),
        )
        return self._row_to_memory(rows[0]) if rows else None

    def get_photo_jpeg(self, memory_id: str) -> bytes | None:
        rows = self._execute("SELECT photo_jpeg_b64 FROM club55_memories WHERE id = ?", (memory_id,))
        return base64.b64decode(rows[0][0]) if rows and rows[0][0] else None

    def update_memory(self, memory_id: str, fields: dict[str, Any]) -> MemoryRecord | None:
        allowed = {
            "name",
            "relationship",
            "relationship_detail",
            "language",
            "memory",
            "year_place",
            "preferred_date",
            "contact",
            "status",
            "queue_order",
            "printed_at",
        }
        updates = {k: v for k, v in fields.items() if k in allowed}
        if not updates:
            return self.get_memory(memory_id)
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        params = tuple(updates.values()) + (memory_id,)
        self._execute(f"UPDATE club55_memories SET {set_clause} WHERE id = ?", params)
        return self.get_memory(memory_id)

    def delete_memory(self, memory_id: str) -> bool:
        existing = self.get_memory(memory_id)
        if not existing:
            return False
        self._execute(
            "DELETE FROM club55_print_jobs WHERE memory_id = ? AND status IN ('queued', 'sent')",
            (memory_id,),
        )
        self._execute("DELETE FROM club55_memories WHERE id = ?", (memory_id,))
        return True

    def pick_next_daily_memory(self, target_day: date) -> MemoryRecord | None:
        """Select the next approved memory for the 7am dispatch.

        Priority:
        1. Approved memory whose preferred_date matches target_day (YYYY-MM-DD).
        2. Next undated (or past-due) approved memory in queue_order, alternating
           family <-> friend relative to the last printed memory when possible.
        Excludes memories already in an active (queued/sent) print job and never
        prints a future-dated memory before its preferred_date.
        """
        active_rows = self._execute(
            "SELECT DISTINCT memory_id FROM club55_print_jobs WHERE status IN ('queued', 'sent') AND memory_id != ''"
        )
        active_ids = {r[0] for r in active_rows}
        approved = [m for m in self.list_memories() if m.status == "approved" and m.id not in active_ids]
        if not approved:
            return None
        iso = target_day.isoformat()
        for m in approved:
            if m.preferred_date == iso:
                return m
        eligible = [m for m in approved if not m.preferred_date or m.preferred_date < iso]
        if not eligible:
            return None
        last_rel = self.get_meta("last_printed_relationship", "")
        target_rel = "friend" if last_rel == "family" else ("family" if last_rel == "friend" else "")
        if target_rel:
            preferred = [m for m in eligible if m.relationship == target_rel]
            if preferred:
                return preferred[0]
        return eligible[0]

    # --- Print Jobs ---

    def _row_to_job(self, row: tuple[Any, ...]) -> PrintJobRecord:
        return PrintJobRecord(
            id=row[0],
            memory_id=row[1],
            label=row[2],
            width=int(row[3]),
            height=int(row[4]),
            raster_b64=row[5],
            status=row[6],
            error_code=row[7],
            created_at=row[8],
            sent_at=row[9],
            completed_at=row[10],
        )

    def enqueue_print_job(
        self,
        *,
        memory_id: str,
        label: str,
        width: int,
        height: int,
        raster_b64: str,
    ) -> PrintJobRecord:
        job = PrintJobRecord(
            id=f"job_{uuid.uuid4().hex[:10]}",
            memory_id=memory_id,
            label=label,
            width=width,
            height=height,
            raster_b64=raster_b64,
            status="queued",
            error_code="",
            created_at=_utc_now(),
            sent_at="",
            completed_at="",
        )
        self._execute(
            """
            INSERT INTO club55_print_jobs
            (id, memory_id, label, width, height, raster_b64, status, error_code, created_at, sent_at, completed_at)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                job.id,
                job.memory_id,
                job.label,
                job.width,
                job.height,
                job.raster_b64,
                job.status,
                job.error_code,
                job.created_at,
                job.sent_at,
                job.completed_at,
            ),
        )
        return job

    def requeue_stale_sent_jobs(self, *, max_age_seconds: int = STALE_SENT_SECONDS) -> int:
        """Re-queue jobs stuck in 'sent' (no SetResponse received, e.g. Wi-Fi drop)."""
        cutoff = (datetime.now(timezone.utc) - timedelta(seconds=max_age_seconds)).isoformat()
        rows = self._execute(
            "SELECT id FROM club55_print_jobs "
            "WHERE status = 'sent' AND sent_at != '' AND sent_at < ? "
            "AND (memory_id = '' OR memory_id IN (SELECT id FROM club55_memories))",
            (cutoff,),
        )
        if not rows:
            return 0
        self._execute(
            "UPDATE club55_print_jobs SET status = 'queued', sent_at = '' "
            "WHERE status = 'sent' AND sent_at != '' AND sent_at < ? "
            "AND (memory_id = '' OR memory_id IN (SELECT id FROM club55_memories))",
            (cutoff,),
        )
        return len(rows)

    def claim_next_print_job(self) -> PrintJobRecord | None:
        self.requeue_stale_sent_jobs()
        now = _utc_now()
        if self.is_postgres:
            rows = self._execute(
                """
                UPDATE club55_print_jobs
                SET status = 'sent', sent_at = ?
                WHERE id = (
                    SELECT id FROM club55_print_jobs
                    WHERE status = 'queued'
                    ORDER BY created_at ASC
                    LIMIT 1
                    FOR UPDATE SKIP LOCKED
                )
                RETURNING id, memory_id, label, width, height, raster_b64, status, error_code, created_at, sent_at, completed_at
                """,
                (now,),
            )
            return self._row_to_job(rows[0]) if rows else None

        conn = self._connect()
        try:
            cur = conn.cursor()
            cur.execute("BEGIN IMMEDIATE")
            cur.execute(
                """
                SELECT id, memory_id, label, width, height, raster_b64, status, error_code, created_at, sent_at, completed_at
                FROM club55_print_jobs
                WHERE status = 'queued'
                ORDER BY created_at ASC
                LIMIT 1
                """
            )
            row = cur.fetchone()
            if not row:
                conn.rollback()
                return None
            job = self._row_to_job(tuple(row))
            cur.execute(
                "UPDATE club55_print_jobs SET status = 'sent', sent_at = ? WHERE id = ? AND status = 'queued'",
                (now, job.id),
            )
            conn.commit()
            if cur.rowcount == 0:
                return None
            job.status = "sent"
            job.sent_at = now
            return job
        finally:
            conn.close()

    def complete_print_job(self, job_id: str, *, success: bool, error_code: str = "") -> None:
        now = _utc_now()
        status = "printed" if success else "error"
        self._execute(
            "UPDATE club55_print_jobs SET status = ?, error_code = ?, completed_at = ? WHERE id = ?",
            (status, error_code, now, job_id),
        )
        if success:
            rows = self._execute("SELECT memory_id FROM club55_print_jobs WHERE id = ?", (job_id,))
            if rows and rows[0][0]:
                mem = self.get_memory(rows[0][0])
                if mem and mem.status in ("pending", "approved"):
                    self.update_memory(mem.id, {"status": "printed", "printed_at": now})
                    self.set_meta("last_printed_relationship", mem.relationship)

    def retry_print_job(self, job_id: str) -> bool:
        rows = self._execute("SELECT id FROM club55_print_jobs WHERE id = ?", (job_id,))
        if not rows:
            return False
        self._execute(
            "UPDATE club55_print_jobs SET status = 'queued', error_code = '', sent_at = '', completed_at = '' WHERE id = ?",
            (job_id,),
        )
        return True

    def update_queued_jobs_for_memory(
        self, memory_id: str, *, label: str, width: int, height: int, raster_b64: str
    ) -> int:
        rows = self._execute(
            "SELECT id FROM club55_print_jobs WHERE memory_id = ? AND status = 'queued'",
            (memory_id,),
        )
        if not rows:
            return 0
        self._execute(
            "UPDATE club55_print_jobs SET label = ?, width = ?, height = ?, raster_b64 = ? "
            "WHERE memory_id = ? AND status = 'queued'",
            (label, width, height, raster_b64, memory_id),
        )
        return len(rows)

    def has_queued_jobs_for_memory(self, memory_id: str) -> bool:
        rows = self._execute(
            "SELECT 1 FROM club55_print_jobs WHERE memory_id = ? AND status = 'queued' LIMIT 1",
            (memory_id,),
        )
        return bool(rows)

    def list_print_jobs(self, limit: int = 40) -> list[PrintJobRecord]:
        rows = self._execute(
            """
            SELECT id, memory_id, label, width, height, raster_b64, status, error_code, created_at, sent_at, completed_at
            FROM club55_print_jobs
            ORDER BY created_at DESC
            LIMIT ?
            """,
            (limit,),
        )
        return [self._row_to_job(r) for r in rows]
