from __future__ import annotations

import sqlite3
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable, Optional

from .config import Settings


def _connect(db_path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(str(db_path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")   # safe for concurrent readers
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


@contextmanager
def get_connection(settings: Settings):
    conn = _connect(settings.db_path)
    try:
        yield conn
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        conn.close()


def _ensure_column(conn: sqlite3.Connection, table: str, col: str, col_type: str) -> None:
    existing = {row[1] for row in conn.execute(f"PRAGMA table_info({table})")}
    if col not in existing:
        conn.execute(f"ALTER TABLE {table} ADD COLUMN {col} {col_type}")


def init_db(settings: Settings) -> None:
    settings.db_path.parent.mkdir(parents=True, exist_ok=True)
    settings.photo_dir.mkdir(parents=True, exist_ok=True)
    settings.backup_dir.mkdir(parents=True, exist_ok=True)

    with get_connection(settings) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS daily_log (
                id              INTEGER PRIMARY KEY AUTOINCREMENT,
                datum           TEXT NOT NULL,
                uhrzeit_start   TEXT NOT NULL,
                stimmung        INTEGER,
                stress_wert     INTEGER,
                stress_text     TEXT,
                angst_wert      INTEGER,
                angst_text      TEXT,
                schlaf          TEXT,
                abendessen      TEXT,
                alkohol         TEXT,
                alkohol_text    TEXT,
                sport           TEXT,
                zyklustag       TEXT,
                haut_text       TEXT,
                foto_pfad       TEXT,
                status          TEXT NOT NULL DEFAULT 'pending',
                erstellt_am     TEXT NOT NULL
            )
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS session_state (
                chat_id             INTEGER PRIMARY KEY,
                entry_id            INTEGER NOT NULL,
                question_index      INTEGER NOT NULL,
                awaiting_answer     INTEGER NOT NULL DEFAULT 1,
                last_prompt_at      TEXT,
                started_at          TEXT NOT NULL,
                reminder_sent       INTEGER NOT NULL DEFAULT 0,
                final_reminder_sent INTEGER NOT NULL DEFAULT 0,
                FOREIGN KEY(entry_id) REFERENCES daily_log(id) ON DELETE CASCADE
            )
        """)
        # Additive migrations — never drop columns
        _ensure_column(conn, "daily_log", "zyklustag", "TEXT")
        _ensure_column(conn, "daily_log", "haut_text", "TEXT")
        _ensure_column(conn, "daily_log", "pflegeprodukte", "TEXT")


# ── daily_log helpers ─────────────────────────────────────────────────────────

ALLOWED_FIELDS = {
    "stimmung", "stress_wert", "stress_text", "angst_wert", "angst_text",
    "schlaf", "abendessen", "alkohol", "alkohol_text", "sport",
    "zyklustag", "haut_text", "pflegeprodukte", "foto_pfad", "status",
}


def create_daily_entry(settings: Settings, datum: str, uhrzeit_start: str) -> int:
    now_iso = datetime.utcnow().isoformat()
    with get_connection(settings) as conn:
        cur = conn.execute(
            "INSERT INTO daily_log (datum, uhrzeit_start, erstellt_am) VALUES (?, ?, ?)",
            (datum, uhrzeit_start, now_iso),
        )
        return cur.lastrowid


def update_entry_field(settings: Settings, entry_id: int, field: str, value: Any) -> None:
    if field not in ALLOWED_FIELDS:
        raise ValueError(f"Unknown field: {field}")
    with get_connection(settings) as conn:
        conn.execute(f"UPDATE daily_log SET {field} = ? WHERE id = ?", (value, entry_id))


def fetch_entry(settings: Settings, entry_id: int) -> Optional[sqlite3.Row]:
    with get_connection(settings) as conn:
        return conn.execute("SELECT * FROM daily_log WHERE id = ?", (entry_id,)).fetchone()


def mark_entry_status(settings: Settings, entry_id: int, status: str) -> None:
    update_entry_field(settings, entry_id, "status", status)


def fetch_last_n_entries(settings: Settings, n: int = 7) -> list[sqlite3.Row]:
    with get_connection(settings) as conn:
        return conn.execute(
            "SELECT * FROM daily_log ORDER BY datum DESC, id DESC LIMIT ?", (n,)
        ).fetchall()


def fetch_week_entries(settings: Settings) -> list[sqlite3.Row]:
    """Return all entries from the last 7 calendar days."""
    with get_connection(settings) as conn:
        return conn.execute(
            "SELECT * FROM daily_log WHERE datum >= date('now','-7 days') ORDER BY datum"
        ).fetchall()


# ── session_state helpers ─────────────────────────────────────────────────────

def upsert_session(
    settings: Settings,
    chat_id: int,
    entry_id: int,
    question_index: int,
    awaiting_answer: bool,
    last_prompt_at: str,
    started_at: str,
    reminder_sent: bool = False,
    final_reminder_sent: bool = False,
) -> None:
    with get_connection(settings) as conn:
        conn.execute("""
            INSERT INTO session_state
                (chat_id, entry_id, question_index, awaiting_answer,
                 last_prompt_at, started_at, reminder_sent, final_reminder_sent)
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
            ON CONFLICT(chat_id) DO UPDATE SET
                entry_id=excluded.entry_id,
                question_index=excluded.question_index,
                awaiting_answer=excluded.awaiting_answer,
                last_prompt_at=excluded.last_prompt_at,
                started_at=excluded.started_at,
                reminder_sent=excluded.reminder_sent,
                final_reminder_sent=excluded.final_reminder_sent
        """, (
            chat_id, entry_id, question_index, int(awaiting_answer),
            last_prompt_at, started_at, int(reminder_sent), int(final_reminder_sent),
        ))


def update_session_fields(settings: Settings, chat_id: int, **fields: Any) -> None:
    if not fields:
        return
    assignments = ", ".join(f"{k} = ?" for k in fields)
    values = list(fields.values()) + [chat_id]
    with get_connection(settings) as conn:
        conn.execute(f"UPDATE session_state SET {assignments} WHERE chat_id = ?", values)


def get_session(settings: Settings, chat_id: int) -> Optional[sqlite3.Row]:
    with get_connection(settings) as conn:
        return conn.execute(
            "SELECT * FROM session_state WHERE chat_id = ?", (chat_id,)
        ).fetchone()


def delete_session(settings: Settings, chat_id: int) -> None:
    with get_connection(settings) as conn:
        conn.execute("DELETE FROM session_state WHERE chat_id = ?", (chat_id,))


def iter_active_sessions(settings: Settings) -> list[sqlite3.Row]:
    with get_connection(settings) as conn:
        return conn.execute(
            "SELECT * FROM session_state WHERE awaiting_answer = 1"
        ).fetchall()
