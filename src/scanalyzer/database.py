"""
SQLite database layer.

Schema
------
document_types  – one row per discovered "type" of document (e.g. Anthem EOB).
documents       – one row per input file, including processing status, retry
                  count, and final output path.
"""
from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Generator, Optional

from .config import settings

# Thread-local storage so every thread gets its own connection
_local = threading.local()


def _connect() -> sqlite3.Connection:
    conn = sqlite3.connect(settings.db_path, check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def get_connection() -> sqlite3.Connection:
    if not hasattr(_local, "conn") or _local.conn is None:
        _local.conn = _connect()
    return _local.conn


@contextmanager
def transaction() -> Generator[sqlite3.Connection, None, None]:
    conn = get_connection()
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise


# ── Schema ────────────────────────────────────────────────────────────────────

_SCHEMA = """
CREATE TABLE IF NOT EXISTS document_types (
    id          INTEGER PRIMARY KEY AUTOINCREMENT,
    name        TEXT NOT NULL,          -- human-readable label, e.g. "Anthem EOB"
    description TEXT,                   -- LLM description of this document type
    category    TEXT,                   -- car / house / medical / …
    subfolder   TEXT,                   -- folder name under the category dir
    signature   TEXT,                   -- compact LLM-generated signature for matching
    created_at  TEXT NOT NULL,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS documents (
    id                  INTEGER PRIMARY KEY AUTOINCREMENT,
    original_filename   TEXT NOT NULL,
    original_path       TEXT NOT NULL,
    input_hash          TEXT NOT NULL UNIQUE,   -- SHA-256 of file bytes
    -- lifecycle
    status              TEXT NOT NULL DEFAULT 'pending',
        -- pending | processing | completed | error | pending_delete
    retry_count         INTEGER NOT NULL DEFAULT 0,
    next_retry_at       TEXT,                   -- ISO-8601 UTC
    error_message       TEXT,
    -- classification
    detected_date       TEXT,                   -- YYYYMMDD or NULL
    family_members      TEXT,                   -- JSON array of strings
    category            TEXT,
    description         TEXT,
    document_type_id    INTEGER REFERENCES document_types(id),
    -- output
    output_filename     TEXT,
    output_path         TEXT,
    -- copy_then_delete tracking
    delete_after_date   TEXT,                   -- ISO-8601 date when original may be removed
    original_deleted_at TEXT,
    -- timestamps
    created_at          TEXT NOT NULL,
    processed_at        TEXT
);

CREATE INDEX IF NOT EXISTS idx_documents_status ON documents(status);
CREATE INDEX IF NOT EXISTS idx_documents_hash   ON documents(input_hash);
CREATE INDEX IF NOT EXISTS idx_documents_type   ON documents(document_type_id);
"""


def init_db() -> None:
    """Create tables if they don't exist."""
    conn = get_connection()
    conn.executescript(_SCHEMA)
    conn.commit()


# ── Helpers ────────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


# ── Document CRUD ──────────────────────────────────────────────────────────────

def get_document_by_hash(file_hash: str) -> Optional[sqlite3.Row]:
    conn = get_connection()
    return conn.execute(
        "SELECT * FROM documents WHERE input_hash = ?", (file_hash,)
    ).fetchone()


def insert_document(
    original_filename: str,
    original_path: str,
    input_hash: str,
) -> int:
    with transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO documents (original_filename, original_path, input_hash,
                                   status, created_at)
            VALUES (?, ?, ?, 'pending', ?)
            """,
            (original_filename, original_path, input_hash, _now()),
        )
        return cur.lastrowid


def set_status(doc_id: int, status: str, error_message: str | None = None) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE documents SET status = ?, error_message = ? WHERE id = ?",
            (status, error_message, doc_id),
        )


def set_processing(doc_id: int) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE documents SET status = 'processing' WHERE id = ?",
            (doc_id,),
        )


def set_completed(
    doc_id: int,
    detected_date: Optional[str],
    family_members: list[str],
    category: str,
    description: str,
    document_type_id: Optional[int],
    output_filename: str,
    output_path: str,
    delete_after_date: Optional[str],
) -> None:
    with transaction() as conn:
        conn.execute(
            """
            UPDATE documents SET
                status            = 'completed',
                detected_date     = ?,
                family_members    = ?,
                category          = ?,
                description       = ?,
                document_type_id  = ?,
                output_filename   = ?,
                output_path       = ?,
                delete_after_date = ?,
                processed_at      = ?,
                error_message     = NULL
            WHERE id = ?
            """,
            (
                detected_date,
                json.dumps(family_members),
                category,
                description,
                document_type_id,
                output_filename,
                output_path,
                delete_after_date,
                _now(),
                doc_id,
            ),
        )


def increment_retry(doc_id: int, next_retry_at: str, error_message: str) -> None:
    with transaction() as conn:
        conn.execute(
            """
            UPDATE documents SET
                status        = 'pending',
                retry_count   = retry_count + 1,
                next_retry_at = ?,
                error_message = ?
            WHERE id = ?
            """,
            (next_retry_at, error_message, doc_id),
        )


def set_failed(doc_id: int, error_message: str) -> None:
    """Mark permanently failed (retries exhausted)."""
    with transaction() as conn:
        conn.execute(
            """
            UPDATE documents SET status = 'error', error_message = ?
            WHERE id = ?
            """,
            (error_message, doc_id),
        )


def update_output_path(doc_id: int, output_filename: str, output_path: str) -> None:
    """Used when grouper retroactively moves a file to a new subfolder."""
    with transaction() as conn:
        conn.execute(
            """
            UPDATE documents SET output_filename = ?, output_path = ?
            WHERE id = ?
            """,
            (output_filename, output_path, doc_id),
        )


def get_pending_documents(now_iso: str) -> list[sqlite3.Row]:
    """Return pending docs whose retry time has passed (or is not set)."""
    conn = get_connection()
    return conn.execute(
        """
        SELECT * FROM documents
        WHERE status = 'pending'
          AND (next_retry_at IS NULL OR next_retry_at <= ?)
        ORDER BY created_at
        """,
        (now_iso,),
    ).fetchall()


def get_documents_pending_delete(cutoff_date: str) -> list[sqlite3.Row]:
    """Return completed docs whose delete_after_date has passed."""
    conn = get_connection()
    return conn.execute(
        """
        SELECT * FROM documents
        WHERE status = 'completed'
          AND delete_after_date IS NOT NULL
          AND delete_after_date <= ?
          AND original_deleted_at IS NULL
        """,
        (cutoff_date,),
    ).fetchall()


def set_document_type(doc_id: int, document_type_id: int) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE documents SET document_type_id = ? WHERE id = ?",
            (document_type_id, doc_id),
        )


def mark_original_deleted(doc_id: int) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE documents SET original_deleted_at = ? WHERE id = ?",
            (_now(), doc_id),
        )


# ── Document type CRUD ─────────────────────────────────────────────────────────

def get_all_document_types() -> list[sqlite3.Row]:
    conn = get_connection()
    return conn.execute("SELECT * FROM document_types ORDER BY id").fetchall()


def get_document_type(type_id: int) -> Optional[sqlite3.Row]:
    conn = get_connection()
    return conn.execute(
        "SELECT * FROM document_types WHERE id = ?", (type_id,)
    ).fetchone()


def insert_document_type(
    name: str,
    description: str,
    category: str,
    subfolder: str,
    signature: str,
) -> int:
    with transaction() as conn:
        cur = conn.execute(
            """
            INSERT INTO document_types (name, description, category, subfolder,
                                        signature, created_at, updated_at)
            VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (name, description, category, subfolder, signature, _now(), _now()),
        )
        return cur.lastrowid


def update_document_type_subfolder(type_id: int, subfolder: str) -> None:
    with transaction() as conn:
        conn.execute(
            "UPDATE document_types SET subfolder = ?, updated_at = ? WHERE id = ?",
            (subfolder, _now(), type_id),
        )


def get_documents_by_type(type_id: int) -> list[sqlite3.Row]:
    conn = get_connection()
    return conn.execute(
        "SELECT * FROM documents WHERE document_type_id = ? AND status = 'completed'",
        (type_id,),
    ).fetchall()
