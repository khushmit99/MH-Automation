"""
database.py – SQLite database management for MH-Automation.
Completely independent from any other state's automation.
"""
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime

logger = logging.getLogger("mh_automation")


SCHEMA = """
CREATE TABLE IF NOT EXISTS fir_records (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    fir_uid             TEXT    NOT NULL UNIQUE,   -- stable ID: district|ps|year|fir_number
    state               TEXT,
    district            TEXT    NOT NULL,
    police_station      TEXT    NOT NULL,
    year                TEXT,
    fir_number          TEXT    NOT NULL,
    fir_formatted       TEXT,
    registration_date   TEXT,
    sections            TEXT,                      -- Original Sections text
    normalized_sections TEXT,                      -- JSON list of normalized sections
    matching_sections   TEXT,                      -- JSON list of matched target sections
    match_status        TEXT    DEFAULT 'REVIEW_REQUIRED', -- MATCH / NO_MATCH / REVIEW_REQUIRED
    download_eligible   INTEGER DEFAULT 0,         -- 1 only when match_status == 'MATCH'
    match_reason        TEXT,
    download_type       TEXT,                      -- form_submit / direct_pdf / etc.
    download_value      TEXT,                      -- button_id or URL
    download_mechanism  TEXT,                      -- asp_net_postback / click_new_tab / etc.
    download_notes      TEXT,
    discovered_at       TEXT    NOT NULL,
    search_date_from    TEXT,
    search_date_to      TEXT,
    status              TEXT    DEFAULT 'discovered'  -- discovered / pdf_downloaded / error
);

CREATE TABLE IF NOT EXISTS search_log (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    district_id         TEXT    NOT NULL,
    district_name       TEXT    NOT NULL,
    ps_id               TEXT    NOT NULL,
    ps_name             TEXT    NOT NULL,
    date_from           TEXT    NOT NULL,
    date_to             TEXT    NOT NULL,
    executed_at         TEXT    NOT NULL,
    records_found       INTEGER DEFAULT 0,
    new_records         INTEGER DEFAULT 0,
    duplicate_records   INTEGER DEFAULT 0,
    status              TEXT    DEFAULT 'pending',  -- pending / completed / failed
    error_message       TEXT
);

CREATE INDEX IF NOT EXISTS idx_fir_uid          ON fir_records(fir_uid);
CREATE INDEX IF NOT EXISTS idx_fir_district     ON fir_records(district);
CREATE INDEX IF NOT EXISTS idx_fir_ps           ON fir_records(police_station);
CREATE INDEX IF NOT EXISTS idx_fir_match_status ON fir_records(match_status);
CREATE INDEX IF NOT EXISTS idx_search_log_key   ON search_log(district_id, ps_id, date_from, date_to);
"""

_MIGRATION_COLUMNS = [
    ("fir_formatted",           "TEXT"),
    ("normalized_sections",     "TEXT"),
    ("matching_sections",       "TEXT"),
    ("match_status",            "TEXT DEFAULT 'REVIEW_REQUIRED'"),
    ("download_eligible",       "INTEGER DEFAULT 0"),
    ("match_reason",            "TEXT"),
    # Phase 1 fix – download lifecycle columns
    ("download_status",         "TEXT DEFAULT 'PENDING'"),
    ("download_path",           "TEXT"),
    ("download_size_bytes",     "INTEGER"),
    ("download_elapsed_ms",     "INTEGER"),
    ("download_attempted_at",   "TEXT"),
    # Website evidence columns
    ("identified_act",          "TEXT"),
    ("website_row_index",       "INTEGER"),
    ("page_number",             "INTEGER DEFAULT 1"),
    # BNS PDF validation columns
    ("validation_status",       "TEXT"),
    ("validation_mode",         "TEXT"),
    ("sections_found",          "TEXT"),
    ("target_sections_found",   "TEXT"),
    ("validation_reason",       "TEXT"),
    ("validation_attempted_at", "TEXT"),
    ("validated_pdf_size",      "INTEGER"),
    # Separate extraction status (never confused with validation_status)
    ("extraction_status",       "TEXT DEFAULT 'PENDING'"),
    ("extracted_at",            "TEXT"),
]


class Database:
    def __init__(self, db_path: str):
        self.db_path = db_path
        os.makedirs(os.path.dirname(db_path), exist_ok=True)
        self._init_db()

    def _init_db(self) -> None:
        with self._conn() as conn:
            conn.executescript(SCHEMA)
            # Safe migration if DB was created before section filter columns existed
            existing_cols = {
                row["name"]
                for row in conn.execute("PRAGMA table_info(fir_records)").fetchall()
            }
            for col_name, col_def in _MIGRATION_COLUMNS:
                if col_name not in existing_cols:
                    conn.execute(f"ALTER TABLE fir_records ADD COLUMN {col_name} {col_def}")
        logger.info(f"Database ready: {self.db_path}")

    @contextmanager
    def _conn(self):
        conn = sqlite3.connect(self.db_path)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    # ------------------------------------------------------------------ #
    # FIR Records
    # ------------------------------------------------------------------ #

    def insert_fir(self, record: dict, search_date_from: str = "", search_date_to: str = "") -> bool:
        """
        Insert a FIR record. Returns True if inserted (new), False if duplicate.
        Never overwrites an existing record.
        """
        from scraper.link_identifier import build_fir_id
        fir_uid = build_fir_id(record)
        dl_info = record.get("download_info") or {}
        sec_info = record.get("section_evaluation") or {}

        norm_secs = json.dumps(sec_info.get("normalized_sections", []), ensure_ascii=False)
        match_secs = json.dumps(sec_info.get("matching_sections", []), ensure_ascii=False)
        match_status = sec_info.get("match_status", "REVIEW_REQUIRED")
        download_eligible = 1 if sec_info.get("download_eligible", False) else 0
        match_reason = sec_info.get("match_reason", "")
        identified_act = sec_info.get("identified_act", "UNKNOWN")
        website_row_index = record.get("website_row_index")
        page_number = record.get("page_number", 1)

        dl_value = (
            dl_info.get("url")
            or dl_info.get("button_id")
            or dl_info.get("value")
        )

        try:
            with self._conn() as conn:
                conn.execute("""
                    INSERT INTO fir_records (
                        fir_uid, state, district, police_station, year,
                        fir_number, fir_formatted, registration_date, sections,
                        normalized_sections, matching_sections, match_status,
                        download_eligible, match_reason, identified_act, website_row_index, page_number,
                        download_type, download_value, download_mechanism, download_notes,
                        discovered_at, search_date_from, search_date_to
                    ) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)
                """, (
                    fir_uid,
                    record.get("state"),
                    record.get("district"),
                    record.get("police_station"),
                    record.get("year"),
                    record.get("fir_number"),
                    record.get("fir_formatted"),
                    record.get("registration_date"),
                    record.get("sections"),
                    norm_secs,
                    match_secs,
                    match_status,
                    download_eligible,
                    match_reason,
                    identified_act,
                    website_row_index,
                    page_number,
                    dl_info.get("type"),
                    dl_value,
                    dl_info.get("mechanism"),
                    dl_info.get("notes"),
                    record.get("discovered_at", datetime.now().isoformat()),
                    search_date_from,
                    search_date_to,
                ))
            logger.debug(f"Inserted FIR: {fir_uid} [{match_status}]")
            return True
        except sqlite3.IntegrityError:
            logger.debug(f"Duplicate FIR skipped: {fir_uid}")
            return False

    def insert_firs_batch(
        self,
        records: list[dict],
        search_date_from: str = "",
        search_date_to: str = ""
    ) -> tuple[int, int]:
        """
        Insert a batch of FIR records.
        Returns (new_count, duplicate_count).
        """
        new_count = dup_count = 0
        for rec in records:
            if self.insert_fir(rec, search_date_from, search_date_to):
                new_count += 1
            else:
                dup_count += 1
        return new_count, dup_count

    def fir_exists(self, fir_uid: str) -> bool:
        with self._conn() as conn:
            row = conn.execute(
                "SELECT 1 FROM fir_records WHERE fir_uid=?", (fir_uid,)
            ).fetchone()
            return row is not None

    def get_all_firs(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute("SELECT * FROM fir_records ORDER BY discovered_at").fetchall()
            return [dict(r) for r in rows]

    def total_firs(self) -> int:
        with self._conn() as conn:
            return conn.execute("SELECT COUNT(*) FROM fir_records").fetchone()[0]

    def get_match_records(self) -> list[dict]:
        """Return all MATCH records that are eligible for download."""
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM fir_records WHERE match_status='MATCH' ORDER BY discovered_at"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_download_status(self, fir_uid: str) -> str | None:
        """Return the download_status for a given fir_uid, or None if not found."""
        with self._conn() as conn:
            row = conn.execute(
                "SELECT download_status FROM fir_records WHERE fir_uid=?", (fir_uid,)
            ).fetchone()
            return row["download_status"] if row else None

    def update_download_status(
        self,
        fir_uid: str,
        status: str,
        path: str | None = None,
        size: int | None = None,
        elapsed: int | None = None,
    ) -> None:
        """Update download lifecycle fields for a given FIR."""
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE fir_records
                SET download_status       = ?,
                    download_path         = ?,
                    download_size_bytes   = ?,
                    download_elapsed_ms   = ?,
                    download_attempted_at = ?
                WHERE fir_uid = ?
                """,
                (
                    status,
                    path,
                    size,
                    elapsed,
                    datetime.now().isoformat(),
                    fir_uid,
                ),
            )
        logger.debug(f"Download status updated: {fir_uid} → {status}")

    # ------------------------------------------------------------------ #
    # BNS PDF Validation & MP Extractor Status
    # ------------------------------------------------------------------ #

    def get_firs_for_validation(self, revalidate: bool = False) -> list[dict]:
        """
        Return FIRs eligible for PDF BNS validation:
          1. Website record is MATCH (match_status='MATCH')
          2. Download completed (download_status='COMPLETED')
          3. Not already validated (unless revalidate=True or PDF file size changed)
        """
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM fir_records
                WHERE match_status = 'MATCH'
                  AND download_status = 'COMPLETED'
                  AND download_path IS NOT NULL
                ORDER BY discovered_at
                """
            ).fetchall()

        eligible = []
        for r in rows:
            rec = dict(r)
            if revalidate or not rec.get("validation_status"):
                eligible.append(rec)
                continue
            # Check if PDF changed on disk since last validation
            pdf_path = rec.get("download_path")
            prev_size = rec.get("validated_pdf_size")
            if pdf_path and os.path.exists(pdf_path):
                cur_size = os.path.getsize(pdf_path)
                if prev_size is not None and cur_size != prev_size:
                    eligible.append(rec)
        return eligible

    def update_validation_result(
        self, fir_uid: str, result: dict, pdf_size: int | None = None
    ) -> None:
        """Persist BNS PDF validation result against the FIR record."""
        sections_json = json.dumps(result.get("sections_found", []), ensure_ascii=False)
        targets_json = json.dumps(result.get("target_sections_found", []), ensure_ascii=False)
        if pdf_size is None:
            p = result.get("pdf_path")
            if p and os.path.exists(p):
                pdf_size = os.path.getsize(p)

        with self._conn() as conn:
            conn.execute(
                """
                UPDATE fir_records
                SET validation_status       = ?,
                    validation_mode         = ?,
                    sections_found          = ?,
                    target_sections_found   = ?,
                    validation_reason       = ?,
                    validation_attempted_at = ?,
                    validated_pdf_size      = ?
                WHERE fir_uid = ?
                """,
                (
                    result.get("status"),
                    result.get("mode", "bns"),
                    sections_json,
                    targets_json,
                    result.get("reason", ""),
                    datetime.now().isoformat(),
                    pdf_size,
                    fir_uid,
                ),
            )
        logger.debug(f"Validation updated: {fir_uid} → {result.get('status')}")

    def get_firs_for_extraction(self) -> list[dict]:
        """
        Return FIRs eligible for the copied MP PDF extractor:
          1. match_status == 'MATCH'
          2. download_status == 'COMPLETED'
          3. validation_status == 'VALID'
          4. extraction_status != 'COMPLETED'
        """
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT * FROM fir_records
                WHERE match_status = 'MATCH'
                  AND download_status = 'COMPLETED'
                  AND validation_status = 'VALID'
                  AND (extraction_status IS NULL OR extraction_status != 'COMPLETED')
                ORDER BY discovered_at
                """
            ).fetchall()
            return [dict(r) for r in rows]

    def update_extraction_status(self, fir_uid: str, status: str) -> None:
        """Update extraction_status separately from validation_status."""
        with self._conn() as conn:
            conn.execute(
                """
                UPDATE fir_records
                SET extraction_status = ?,
                    extracted_at      = ?
                WHERE fir_uid = ?
                """,
                (status, datetime.now().isoformat(), fir_uid),
            )
        logger.debug(f"Extraction status updated: {fir_uid} → {status}")

    def get_validation_stats(self) -> dict:
        """Return detailed BNS PDF validation statistics."""
        with self._conn() as conn:
            rows = conn.execute(
                """
                SELECT validation_status, COUNT(*) as cnt
                FROM fir_records
                WHERE validation_status IS NOT NULL
                GROUP BY validation_status
                """
            ).fetchall()
            counts = {r["validation_status"]: r["cnt"] for r in rows}
            return {
                "checked": sum(counts.values()),
                "VALID": counts.get("VALID", 0),
                "INVALID": counts.get("INVALID", 0),
                "REVIEW_REQUIRED": counts.get("REVIEW_REQUIRED", 0),
                "FAILED": counts.get("FAILED", 0),
            }

    # ------------------------------------------------------------------ #
    # Search Log
    # ------------------------------------------------------------------ #

    def log_search_start(
        self, district_id: str, district_name: str,
        ps_id: str, ps_name: str,
        date_from: str, date_to: str
    ) -> int:
        """Record the start of a search. Returns the log entry ID."""
        with self._conn() as conn:
            cur = conn.execute("""
                INSERT INTO search_log (
                    district_id, district_name, ps_id, ps_name,
                    date_from, date_to, executed_at, status
                ) VALUES (?,?,?,?,?,?,?,?)
            """, (
                district_id, district_name, ps_id, ps_name,
                date_from, date_to, datetime.now().isoformat(), "pending"
            ))
            return cur.lastrowid

    def log_search_complete(
        self, log_id: int,
        records_found: int, new_records: int, duplicate_records: int
    ) -> None:
        with self._conn() as conn:
            conn.execute("""
                UPDATE search_log
                SET status='completed', records_found=?, new_records=?, duplicate_records=?
                WHERE id=?
            """, (records_found, new_records, duplicate_records, log_id))

    def log_search_failed(self, log_id: int, error: str) -> None:
        with self._conn() as conn:
            conn.execute("""
                UPDATE search_log
                SET status='failed', error_message=?
                WHERE id=?
            """, (error, log_id))

    def is_search_completed(
        self, district_id: str, ps_id: str, date_from: str, date_to: str
    ) -> bool:
        """Check if this exact search was already completed successfully."""
        with self._conn() as conn:
            row = conn.execute("""
                SELECT 1 FROM search_log
                WHERE district_id=? AND ps_id=? AND date_from=? AND date_to=?
                  AND status='completed'
            """, (district_id, ps_id, date_from, date_to)).fetchone()
            return row is not None

    def get_failed_searches(self) -> list[dict]:
        with self._conn() as conn:
            rows = conn.execute(
                "SELECT * FROM search_log WHERE status='failed' ORDER BY executed_at"
            ).fetchall()
            return [dict(r) for r in rows]

    def get_stats(self) -> dict:
        with self._conn() as conn:
            total_firs     = conn.execute("SELECT COUNT(*) FROM fir_records").fetchone()[0]
            match_count    = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH'").fetchone()[0]
            nomatch_count  = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='NO_MATCH'").fetchone()[0]
            review_count   = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='REVIEW_REQUIRED'").fetchone()[0]
            completed      = conn.execute("SELECT COUNT(*) FROM search_log WHERE status='completed'").fetchone()[0]
            failed         = conn.execute("SELECT COUNT(*) FROM search_log WHERE status='failed'").fetchone()[0]
            districts_done = conn.execute(
                "SELECT COUNT(DISTINCT district_id) FROM search_log WHERE status='completed'"
            ).fetchone()[0]
            val_valid   = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='VALID'").fetchone()[0]
            val_invalid = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='INVALID'").fetchone()[0]
            val_review  = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='REVIEW_REQUIRED'").fetchone()[0]
            val_failed  = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='FAILED'").fetchone()[0]
            ext_done    = conn.execute("SELECT COUNT(*) FROM fir_records WHERE extraction_status='COMPLETED'").fetchone()[0]
            return {
                "total_firs":        total_firs,
                "match_eligible":    match_count,
                "no_match":          nomatch_count,
                "review_required":   review_count,
                "searches_done":     completed,
                "searches_failed":   failed,
                "districts_done":    districts_done,
                "pdf_valid":         val_valid,
                "pdf_invalid":       val_invalid,
                "pdf_review":        val_review,
                "pdf_failed":        val_failed,
                "extracted_done":    ext_done,
            }

    def get_status_dashboard(self) -> dict:
        """Return full pipeline status breakdown for --status command."""
        with self._conn() as conn:
            searches_completed = conn.execute("SELECT COUNT(*) FROM search_log WHERE status='completed'").fetchone()[0]
            searches_failed    = conn.execute("SELECT COUNT(*) FROM search_log WHERE status='failed'").fetchone()[0]
            total_firs         = conn.execute("SELECT COUNT(*) FROM fir_records").fetchone()[0]
            match_cnt          = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH'").fetchone()[0]
            nomatch_cnt        = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='NO_MATCH'").fetchone()[0]
            review_cnt         = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='REVIEW_REQUIRED'").fetchone()[0]

            dl_completed   = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH' AND download_status='COMPLETED'").fetchone()[0]
            dl_unavailable = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH' AND download_status='UNAVAILABLE'").fetchone()[0]
            dl_failed      = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH' AND download_status='FAILED'").fetchone()[0]
            dl_pending     = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH' AND (download_status IS NULL OR download_status IN ('PENDING', 'REQUEST_INITIATED'))").fetchone()[0]

            val_valid   = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='VALID'").fetchone()[0]
            val_invalid = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='INVALID'").fetchone()[0]
            val_review  = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='REVIEW_REQUIRED'").fetchone()[0]
            val_failed  = conn.execute("SELECT COUNT(*) FROM fir_records WHERE validation_status='FAILED'").fetchone()[0]
            val_pending = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH' AND download_status='COMPLETED' AND validation_status IS NULL").fetchone()[0]

            ext_completed = conn.execute("SELECT COUNT(*) FROM fir_records WHERE extraction_status='COMPLETED'").fetchone()[0]
            ext_failed    = conn.execute("SELECT COUNT(*) FROM fir_records WHERE extraction_status='FAILED'").fetchone()[0]
            ext_pending   = conn.execute("SELECT COUNT(*) FROM fir_records WHERE match_status='MATCH' AND download_status='COMPLETED' AND validation_status='VALID' AND (extraction_status IS NULL OR extraction_status='PENDING')").fetchone()[0]

            return {
                "searches_completed": searches_completed,
                "searches_failed":    searches_failed,
                "total_firs":         total_firs,
                "match":              match_cnt,
                "no_match":           nomatch_cnt,
                "review_required":    review_cnt,
                "dl_completed":       dl_completed,
                "dl_pending":         dl_pending,
                "dl_unavailable":     dl_unavailable,
                "dl_failed":          dl_failed,
                "val_valid":          val_valid,
                "val_invalid":        val_invalid,
                "val_review":         val_review,
                "val_failed":         val_failed,
                "val_pending":        val_pending,
                "ext_completed":      ext_completed,
                "ext_pending":        ext_pending,
                "ext_failed":         ext_failed,
            }
