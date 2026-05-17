"""
logbook_bot/bot.py

Reliable long-polling Telegram bot.

Key reliability design decisions
─────────────────────────────────
1. We SEND the next question BEFORE updating session_index.
   If Telegram throws, the session stays on the current question → user can retry.
2. The polling loop uses drop_pending_updates=True on first start to avoid
   a flood of stale messages triggering duplicate advances.
3. A file lock prevents two bot instances sharing the same token (→ 409 conflicts).
4. All Telegram calls have a retry wrapper (3 attempts, exponential back-off).
"""
from __future__ import annotations

import fcntl
import logging
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, Optional

import requests
from zoneinfo import ZoneInfo

from .config import Settings
from .database import (
    delete_session,
    fetch_entry,
    get_session,
    init_db,
    mark_entry_status,
    update_entry_field,
    update_session_fields,
)
from .questions import QUESTIONS, next_applicable_index

BASE_DIR       = Path(__file__).resolve().parent.parent
LOG_PATH       = BASE_DIR / "bot.log"
LOCK_PATH      = BASE_DIR / "bot.lock"
HEARTBEAT_PATH = BASE_DIR / "heartbeat"

logger = logging.getLogger("logbook_bot.bot")


# ── Logging ───────────────────────────────────────────────────────────────────

def _setup_logging() -> None:
    if logger.handlers:
        return
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(message)s")
    fh = logging.FileHandler(LOG_PATH, encoding="utf-8")
    fh.setFormatter(fmt)
    sh = logging.StreamHandler()
    sh.setFormatter(fmt)
    logger.setLevel(logging.INFO)
    logger.addHandler(fh)
    logger.addHandler(sh)


# ── Single-instance lock ──────────────────────────────────────────────────────

def _acquire_lock():
    lf = open(LOCK_PATH, "w")
    try:
        fcntl.flock(lf, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        logger.error("Another bot instance is already running. Exiting.")
        sys.exit(1)
    lf.write(str(os.getpid()))
    lf.flush()
    return lf


# ── Telegram helpers ──────────────────────────────────────────────────────────

def _api(settings: Settings, method: str) -> str:
    return f"https://api.telegram.org/bot{settings.bot_token}/{method}"


def _tg_post_with_retry(settings: Settings, method: str, max_attempts: int = 3, **kwargs) -> dict:
    """POST to Telegram API with exponential back-off retry."""
    for attempt in range(1, max_attempts + 1):
        try:
            r = requests.post(_api(settings, method), timeout=20, **kwargs)
            r.raise_for_status()
            return r.json()
        except Exception as exc:
            if attempt >= max_attempts:
                raise
            wait = 2 ** attempt
            logger.warning("Telegram %s failed (attempt %d/%d): %s — retrying in %ds",
                           method, attempt, max_attempts, exc, wait)
            time.sleep(wait)


def _send_text(settings: Settings, text: str) -> None:
    _tg_post_with_retry(settings, "sendMessage", json={
        "chat_id": settings.chat_id,
        "text": text,
        "parse_mode": "HTML",
    })
    logger.info("→ %s", text[:100])


def _download_photo(settings: Settings, file_id: str, destination: Path) -> None:
    info = requests.get(_api(settings, "getFile"),
                        params={"file_id": file_id}, timeout=20).json()
    file_path = info["result"]["file_path"]
    content = requests.get(
        f"https://api.telegram.org/file/bot{settings.bot_token}/{file_path}",
        timeout=60,
    )
    content.raise_for_status()
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(content.content)


def _clear_webhook(settings: Settings) -> None:
    try:
        _tg_post_with_retry(settings, "deleteWebhook")
        logger.info("Webhook cleared.")
    except Exception as exc:
        logger.warning("deleteWebhook failed (non-fatal): %s", exc)


def _drop_pending(settings: Settings) -> Optional[int]:
    """Consume all pending updates and return the next offset."""
    try:
        r = requests.get(_api(settings, "getUpdates"),
                         params={"timeout": 0, "offset": -1}, timeout=10)
        r.raise_for_status()
        updates = r.json().get("result", [])
        if updates:
            return updates[-1]["update_id"] + 1
    except Exception as exc:
        logger.warning("drop_pending failed: %s", exc)
    return None


# ── Conversation logic ────────────────────────────────────────────────────────

def _advance(settings: Settings, current_global_idx: int, entry_id: int) -> None:
    """
    Determine the next applicable question, SEND IT FIRST, then update session.
    If sending fails the session is NOT advanced → safe to retry on next message.
    """
    entry = fetch_entry(settings, entry_id)
    if entry is None:
        return

    next_idx = next_applicable_index(dict(entry), current_global_idx)

    if next_idx is None:
        # All questions done
        _send_text(settings, "Danke! ✅ Alles gespeichert. Schönen Tag! 🌟")
        mark_entry_status(settings, entry_id, "completed")
        delete_session(settings, settings.chat_id)
        return

    prompt = QUESTIONS[next_idx].prompt

    # ── SEND FIRST ──────────────────────────────────────────────────────────
    _send_text(settings, prompt)   # raises on failure → session not updated

    # ── UPDATE SESSION ONLY AFTER SUCCESSFUL SEND ───────────────────────────
    now_iso = datetime.now(ZoneInfo(settings.timezone)).isoformat()
    update_session_fields(
        settings, settings.chat_id,
        question_index=next_idx,
        last_prompt_at=now_iso,
        awaiting_answer=1,
        reminder_sent=0,
        final_reminder_sent=0,
    )
    logger.info("Advance → Q%d (%s)", next_idx, QUESTIONS[next_idx].key)


def _parse_answer(settings: Settings, question, text: str,
                  message: Dict[str, Any], entry) -> Optional[str]:
    if question.kind == "photo":
        photos = message.get("photo") or []
        if photos:
            file_id = photos[-1]["file_id"]
            date_str = entry["datum"] or str(datetime.now(ZoneInfo(settings.timezone)).date())
            dest = settings.photo_dir / f"{date_str}_gesicht.jpg"
            try:
                _download_photo(settings, file_id, dest)
                return str(dest)
            except Exception as exc:
                logger.error("Photo download failed: %s", exc)
                return "foto_fehler"
        # No photo sent — accept caption or text as fallback
        return (text or "kein foto").strip()

    return (text or "").strip()


def _handle_message(settings: Settings, message: Dict[str, Any]) -> None:
    chat_id = (message.get("chat") or {}).get("id")
    if chat_id != settings.chat_id:
        logger.info("Ignored message from unknown chat %s", chat_id)
        return

    text = (message.get("text") or message.get("caption") or "").strip()

    if text == "/start":
        _send_text(settings, "Hallo! Ich schreibe dir täglich um 07:00 Uhr für dein Logbuch.")
        return

    session = get_session(settings, settings.chat_id)
    if not session:
        _send_text(settings, "Kein aktives Logbuch. Bis morgen früh um 07:00 Uhr! ☀️")
        return

    entry = fetch_entry(settings, session["entry_id"])
    if entry is None:
        delete_session(settings, settings.chat_id)
        return

    question_idx = session["question_index"]
    if question_idx >= len(QUESTIONS):
        delete_session(settings, settings.chat_id)
        return

    question = QUESTIONS[question_idx]
    value = _parse_answer(settings, question, text, message, entry)
    if value is None:
        return

    # Save answer to DB
    try:
        update_entry_field(settings, session["entry_id"], question.key, value)
        logger.info("Saved %s = %r", question.key, value[:60] if value else "")
    except Exception as exc:
        logger.error("DB write failed: %s", exc)
        _send_text(settings, "⚠️ Fehler beim Speichern. Bitte noch einmal senden.")
        return

    # Advance to next question
    try:
        _advance(settings, question_idx, session["entry_id"])
    except Exception as exc:
        logger.error("_advance failed after saving %s: %s", question.key, exc)
        # Answer is already saved; session stays at current index.
        # On next user message we'll try to advance again.


# ── Main polling loop ─────────────────────────────────────────────────────────

def run_bot(poll_timeout: int = 25) -> None:
    _setup_logging()
    lock = _acquire_lock()

    settings = Settings.load()
    init_db(settings)
    _clear_webhook(settings)

    # Drop any stale messages from before bot started
    offset = _drop_pending(settings)
    logger.info("Bot started (chat_id=%s, offset=%s)", settings.chat_id, offset)

    consecutive_errors = 0

    try:
        while True:
            try:
                resp = requests.get(
                    _api(settings, "getUpdates"),
                    params={
                        "timeout": poll_timeout,
                        "offset": offset,
                        "allowed_updates": ["message"],
                    },
                    timeout=poll_timeout + 10,
                )
                resp.raise_for_status()
                consecutive_errors = 0

                # Heartbeat — touched on every successful poll cycle.
                # Docker health check verifies this file is recent.
                HEARTBEAT_PATH.touch()

                for update in resp.json().get("result", []):
                    offset = update["update_id"] + 1
                    msg = update.get("message")
                    if msg:
                        try:
                            _handle_message(settings, msg)
                        except Exception:
                            logger.exception("Unhandled error processing message")

            except requests.HTTPError as exc:
                consecutive_errors += 1
                wait = min(30 * consecutive_errors, 300)
                logger.error("HTTP %s — retry in %ds", exc.response.status_code, wait)
                time.sleep(wait)

            except requests.RequestException as exc:
                consecutive_errors += 1
                wait = min(10 * consecutive_errors, 120)
                logger.warning("Network error: %s — retry in %ds", exc, wait)
                time.sleep(wait)

            except Exception:
                logger.exception("Unexpected polling error")
                time.sleep(5)

    finally:
        lock.close()
        if LOCK_PATH.exists():
            LOCK_PATH.unlink()
        logger.info("Bot stopped.")
