"""
SQLite database persistence layer for Google Maps Scraper.
Stores jobs (scraping sessions) and businesses (extracted data).
Supports resume/pause and deduplication.
"""

import sqlite3
import uuid
import json
from datetime import datetime, timezone
from pathlib import Path
from threading import Lock


DB_PATH = Path(__file__).parent / "scraper.db"


class Database:
    """Thread-safe SQLite database manager for scraping jobs and results."""

    def __init__(self, path: Path = DB_PATH):
        self.path = path
        self._lock = Lock()
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.path), check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    def _init_db(self):
        with self._lock:
            conn = self._get_conn()
            try:
                conn.executescript("""
                    CREATE TABLE IF NOT EXISTS jobs (
                        id TEXT PRIMARY KEY,
                        location TEXT NOT NULL,
                        keyword TEXT NOT NULL,
                        max_results INTEGER DEFAULT 200,
                        extract_email INTEGER DEFAULT 1,
                        extract_whatsapp INTEGER DEFAULT 1,
                        extract_website INTEGER DEFAULT 1,
                        status TEXT DEFAULT 'pending',
                        progress INTEGER DEFAULT 0,
                        total_found INTEGER DEFAULT 0,
                        error_message TEXT,
                        created_at TEXT NOT NULL,
                        updated_at TEXT NOT NULL
                    );

                    CREATE TABLE IF NOT EXISTS businesses (
                        id INTEGER PRIMARY KEY AUTOINCREMENT,
                        job_id TEXT NOT NULL,
                        place_id TEXT,
                        name TEXT,
                        phone TEXT,
                        website TEXT,
                        email TEXT,
                        whatsapp TEXT,
                        address TEXT,
                        category TEXT,
                        rating REAL,
                        review_count INTEGER,
                        opening_hours TEXT,
                        plus_code TEXT,
                        latitude REAL,
                        longitude REAL,
                        raw_data TEXT,
                        created_at TEXT NOT NULL,
                        UNIQUE(job_id, place_id),
                        FOREIGN KEY (job_id) REFERENCES jobs(id) ON DELETE CASCADE
                    );

                    CREATE INDEX IF NOT EXISTS idx_businesses_job ON businesses(job_id);
                    CREATE INDEX IF NOT EXISTS idx_businesses_place ON businesses(place_id);
                    CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
                """)
                conn.commit()
            finally:
                conn.close()

    # ── Job operations ──────────────────────────────────────────────

    def create_job(self, location: str, keyword: str, max_results: int = 200,
                   extract_email: bool = True, extract_whatsapp: bool = True,
                   extract_website: bool = True) -> str:
        """Create a new scraping job and return its ID."""
        job_id = uuid.uuid4().hex[:12]
        now = datetime.now(timezone.utc).isoformat()
        with self._lock:
            conn = self._get_conn()
            try:
                conn.execute("""
                    INSERT INTO jobs (id, location, keyword, max_results,
                                     extract_email, extract_whatsapp, extract_website,
                                     status, progress, total_found, created_at, updated_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', 0, 0, ?, ?)
                """, (job_id, location, keyword, max_results,
                      int(extract_email), int(extract_whatsapp), int(extract_website),
                      now, now))
                conn.commit()
                return job_id
            finally:
                conn.close()

    def update_job(self, job_id: str, **kwargs):
        """Update job fields. Supported: status, progress, total_found, error_message."""
        allowed = {'status', 'progress', 'total_found', 'error_message'}
        updates = {k: v for k, v in kwargs.items() if k in allowed}
        if not updates:
            return
        updates['updated_at'] = datetime.now(timezone.utc).isoformat()
        set_clause = ", ".join(f"{k} = ?" for k in updates)
        values = list(updates.values()) + [job_id]

        with self._lock:
            conn = self._get_conn()
            try:
                conn.execute(f"UPDATE jobs SET {set_clause} WHERE id = ?", values)
                conn.commit()
            finally:
                conn.close()

    def get_job(self, job_id: str) -> dict | None:
        """Get a single job by ID."""
        conn = self._get_conn()
        try:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
            return dict(row) if row else None
        finally:
            conn.close()

    def get_jobs(self, limit: int = 50) -> list[dict]:
        """List recent jobs, newest first."""
        conn = self._get_conn()
        try:
            rows = conn.execute(
                "SELECT * FROM jobs ORDER BY created_at DESC LIMIT ?", (limit,)
            ).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    # ── Business operations ─────────────────────────────────────────

    def save_business(self, job_id: str, data: dict) -> bool:
        """
        Save a scraped business. Returns True if inserted, False if duplicate.
        Deduplication is by (job_id, place_id) when place_id is available,
        otherwise by (job_id, name, address).
        """
        place_id = data.get("place_id") or ""
        now = datetime.now(timezone.utc).isoformat()

        with self._lock:
            conn = self._get_conn()
            try:
                if place_id:
                    existing = conn.execute(
                        "SELECT id FROM businesses WHERE job_id = ? AND place_id = ?",
                        (job_id, place_id)
                    ).fetchone()
                    if existing:
                        return False  # duplicate
                else:
                    # Fallback dedup by name+address
                    existing = conn.execute(
                        "SELECT id FROM businesses WHERE job_id = ? AND name = ? AND address = ?",
                        (job_id, data.get("name", ""), data.get("address", ""))
                    ).fetchone()
                    if existing:
                        return False

                conn.execute("""
                    INSERT INTO businesses
                        (job_id, place_id, name, phone, website, email, whatsapp,
                         address, category, rating, review_count, opening_hours,
                         plus_code, latitude, longitude, raw_data, created_at)
                    VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """, (
                    job_id, place_id,
                    data.get("name"), data.get("phone"), data.get("website"),
                    data.get("email"), data.get("whatsapp"),
                    data.get("address"), data.get("category"),
                    data.get("rating"), data.get("review_count"),
                    data.get("opening_hours"), data.get("plus_code"),
                    data.get("latitude"), data.get("longitude"),
                    json.dumps(data, ensure_ascii=False), now
                ))
                conn.commit()
                return True
            finally:
                conn.close()

    def get_businesses(self, job_id: str, offset: int = 0,
                       limit: int = 500) -> list[dict]:
        """Get businesses for a job, paginated."""
        conn = self._get_conn()
        try:
            rows = conn.execute("""
                SELECT id, job_id, place_id, name, phone, website, email, whatsapp,
                       address, category, rating, review_count, opening_hours,
                       plus_code, latitude, longitude, created_at
                FROM businesses
                WHERE job_id = ?
                ORDER BY id
                LIMIT ? OFFSET ?
            """, (job_id, limit, offset)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def count_businesses(self, job_id: str) -> int:
        """Count businesses for a job."""
        conn = self._get_conn()
        try:
            row = conn.execute(
                "SELECT COUNT(*) as cnt FROM businesses WHERE job_id = ?", (job_id,)
            ).fetchone()
            return row["cnt"] if row else 0
        finally:
            conn.close()

    def get_businesses_for_export(self, job_id: str) -> list[dict]:
        """Get all businesses for export (no pagination)."""
        conn = self._get_conn()
        try:
            rows = conn.execute("""
                SELECT name, phone, website, email, whatsapp, address, category,
                       rating, review_count, opening_hours, plus_code, latitude, longitude
                FROM businesses
                WHERE job_id = ?
                ORDER BY id
            """, (job_id,)).fetchall()
            return [dict(r) for r in rows]
        finally:
            conn.close()

    def delete_job(self, job_id: str):
        """Delete a job and its businesses (cascade)."""
        with self._lock:
            conn = self._get_conn()
            try:
                conn.execute("DELETE FROM jobs WHERE id = ?", (job_id,))
                conn.commit()
            finally:
                conn.close()
