"""
logbook_bot/tasks.py

Scheduled tasks called by the APScheduler in main.py:
  - start_morning_checkin()   → 07:00 daily
  - check_reminders()         → every 30 min
  - send_sunday_summary()     → Sunday 18:00
  - backup_db()               → 07:00 daily (before checkin)
"""
from __future__ import annotations

import json
import logging
import shutil
import time
from collections import Counter
from datetime import datetime, timedelta
from pathlib import Path
from statistics import fmean
from typing import Optional

import requests
from zoneinfo import ZoneInfo

from .config import Settings
from .database import (
    create_daily_entry,
    delete_session,
    fetch_entry,
    fetch_week_entries,
    get_connection,
    get_session,
    init_db,
    iter_active_sessions,
    mark_entry_status,
    update_session_fields,
    upsert_session,
)
from .questions import QUESTIONS

logger = logging.getLogger("logbook_bot.tasks")


# ── Telegram helper ───────────────────────────────────────────────────────────

def _send_text(settings: Settings, text: str) -> None:
    for attempt in range(1, 4):
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{settings.bot_token}/sendMessage",
                json={"chat_id": settings.chat_id, "text": text, "parse_mode": "HTML"},
                timeout=15,
            )
            r.raise_for_status()
            return
        except Exception as exc:
            if attempt == 3:
                logger.error("_send_text failed after 3 attempts: %s", exc)
                raise
            time.sleep(2 ** attempt)


# ── Morning checkin ───────────────────────────────────────────────────────────

def start_morning_checkin(settings: Settings) -> None:
    init_db(settings)
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)

    session = get_session(settings, settings.chat_id)
    if session:
        entry = fetch_entry(settings, session["entry_id"])
        if entry and entry["datum"] == now.strftime("%Y-%m-%d"):
            logger.info("Morning checkin already active for today — skipping.")
            return
        # Stale session from yesterday
        mark_entry_status(settings, session["entry_id"], "incomplete")
        delete_session(settings, settings.chat_id)

    datum = now.strftime("%Y-%m-%d")

    # Guard: don't create a duplicate entry if one already exists for today.
    with get_connection(settings) as conn:
        existing = conn.execute(
            "SELECT id, status FROM daily_log WHERE datum = ?", (datum,)
        ).fetchone()
    if existing:
        logger.info(
            "Entry for %s already exists (id=%d, status=%s) — skipping checkin.",
            datum, existing["id"], existing["status"],
        )
        return

    uhrzeit = now.strftime("%H:%M")
    entry_id = create_daily_entry(settings, datum=datum, uhrzeit_start=uhrzeit)
    now_iso = now.isoformat()

    upsert_session(
        settings,
        chat_id=settings.chat_id,
        entry_id=entry_id,
        question_index=0,
        awaiting_answer=True,
        last_prompt_at=now_iso,
        started_at=now_iso,
    )

    _send_text(settings, f"Guten Morgen! ☀️\n\n{QUESTIONS[0].prompt}")
    logger.info("Morning checkin started (entry_id=%d, datum=%s)", entry_id, datum)


# ── Reminders ─────────────────────────────────────────────────────────────────

def check_reminders(settings: Settings,
                    hours_first: int = 3,
                    hours_second: int = 6) -> None:
    init_db(settings)
    tz = ZoneInfo(settings.timezone)
    now = datetime.now(tz)

    for session in iter_active_sessions(settings):
        if not session["last_prompt_at"]:
            continue
        last_dt = datetime.fromisoformat(session["last_prompt_at"])
        delta = now - last_dt
        entry_id = session["entry_id"]

        if delta >= timedelta(hours=hours_second) and not session["final_reminder_sent"]:
            # Close the session in DB first so it won't be retried even if the send fails.
            mark_entry_status(settings, entry_id, "incomplete")
            delete_session(settings, settings.chat_id)
            logger.info("Session closed as incomplete (entry_id=%d)", entry_id)
            try:
                _send_text(settings, "Das heutige Logbuch wird als unvollständig gespeichert.")
            except Exception as exc:
                logger.error("Final reminder notification failed (session already closed): %s", exc)
            continue

        if delta >= timedelta(hours=hours_first) and not session["reminder_sent"]:
            # Mark in DB first so a send failure doesn't cause repeated reminders.
            update_session_fields(settings, settings.chat_id, reminder_sent=1)
            logger.info("Reminder sent (entry_id=%d)", entry_id)
            question_idx = session["question_index"]
            current_prompt = (
                QUESTIONS[question_idx].prompt if question_idx < len(QUESTIONS) else ""
            )
            try:
                _send_text(
                    settings,
                    f"Kleiner Reminder! Falls du meine letzte Frage verpasst hast:\n\n{current_prompt}",
                )
            except Exception as exc:
                logger.error("Reminder send failed: %s", exc)


# ── DB Backup ─────────────────────────────────────────────────────────────────

def backup_db(settings: Settings, retain_days: int = 30) -> None:
    if not settings.db_path.exists():
        return
    today = datetime.now(ZoneInfo(settings.timezone)).strftime("%Y-%m-%d")
    dest = settings.backup_dir / f"logbook-{today}.sqlite3"
    try:
        shutil.copy2(settings.db_path, dest)
        log_line = f"[{datetime.now().isoformat()}] SUCCESS: {dest.name}\n"
        logger.info("DB backup → %s", dest)
    except Exception as exc:
        log_line = f"[{datetime.now().isoformat()}] FAIL: {exc}\n"
        logger.error("DB backup failed: %s", exc)

    backup_log = settings.backup_dir / "backup.log"
    with open(backup_log, "a", encoding="utf-8") as f:
        f.write(log_line)

    # Prune old backups
    cutoff = datetime.now() - timedelta(days=retain_days)
    for old in settings.backup_dir.glob("logbook-*.sqlite3"):
        if datetime.fromtimestamp(old.stat().st_mtime) < cutoff:
            old.unlink()
            logger.info("Pruned old backup: %s", old.name)


# ── Mistral AI summary ────────────────────────────────────────────────────────

def _call_mistral(settings: Settings, prompt: str) -> str:
    headers = {
        "Authorization": f"Bearer {settings.mistral_api_key}",
        "Content-Type": "application/json",
    }
    payload = {
        "model": settings.mistral_summary_model,
        "messages": [{"role": "user", "content": prompt}],
        "temperature": 0.6,
        "max_tokens": 2000,
    }
    r = requests.post(
        "https://api.mistral.ai/v1/chat/completions",
        headers=headers,
        json=payload,
        timeout=60,
    )
    r.raise_for_status()
    return r.json()["choices"][0]["message"]["content"].strip()


def _num(val, default: float = 0.0) -> float:
    if val is None:
        return default
    try:
        return float(str(val).strip().split()[0])
    except Exception:
        return default


def _avg(values) -> Optional[float]:
    nums = [_num(v) for v in values if v is not None]
    return round(fmean(nums), 1) if nums else None


def _top(values, n: int = 3) -> str:
    cleaned = [str(v).strip() for v in values if v and str(v).strip()]
    if not cleaned:
        return "–"
    return ", ".join(f"{t} ({c}×)" for t, c in Counter(cleaned).most_common(n))


def _build_summary_html(settings: Settings, llm_text: str, entries: list) -> None:
    tz = ZoneInfo(settings.timezone)
    today = datetime.now(tz).strftime("%d.%m.%Y")
    total = len(entries)

    mood_avg   = _avg([e["stimmung"]   for e in entries])
    stress_avg = _avg([e["stress_wert"] for e in entries])
    angst_avg  = _avg([e["angst_wert"]  for e in entries])
    schlaf_avg = _avg([e["schlaf"]      for e in entries])
    sport_days = sum(
        1 for e in entries
        if e["sport"] and e["sport"].strip().lower() not in {"nein", "kein", "-", ""}
    )
    alkohol_days = sum(1 for e in entries if (e["alkohol"] or "").lower() == "ja")

    def bar(val, max_val=5, color="#4f86f7"):
        pct = int((val / max_val) * 100) if val else 0
        return f'<div class="bar-wrap"><div class="bar" style="width:{pct}%;background:{color}"></div><span>{val}/{max_val}</span></div>'

    rows = ""
    for e in entries:
        stress_cell = f"{e['stress_wert'] or '–'}" + (f"<br><small>{e['stress_text']}</small>" if e['stress_text'] else "")
        angst_cell  = f"{e['angst_wert'] or '–'}"  + (f"<br><small>{e['angst_text']}</small>"  if e['angst_text']  else "")
        alkohol_cell= f"{e['alkohol'] or '–'}"     + (f"<br><small>{e['alkohol_text']}</small>" if e['alkohol_text'] else "")
        rows += f"""<tr>
            <td>{e['datum']}</td>
            <td>{e['stimmung'] or '–'}</td>
            <td>{stress_cell}</td>
            <td>{angst_cell}</td>
            <td>{e['schlaf'] or '–'}</td>
            <td>{e['abendessen'] or '–'}</td>
            <td>{alkohol_cell}</td>
            <td>{e['sport'] or '–'}</td>
            <td>{e['zyklustag'] or '–'}</td>
            <td>{e['haut_text'] or '–'}</td>
            <td>{e['pflegeprodukte'] or '–'}</td>
        </tr>"""

    html = f"""<!DOCTYPE html>
<html lang="de">
<head>
<meta charset="UTF-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>Logbuch – Wochenanalyse {today}</title>
<style>
  *{{box-sizing:border-box;margin:0;padding:0}}
  body{{font-family:-apple-system,BlinkMacSystemFont,'Segoe UI',sans-serif;background:#0f1117;color:#e0e0e0;padding:24px}}
  h1{{font-size:1.6rem;font-weight:700;margin-bottom:4px;color:#fff}}
  .sub{{color:#888;font-size:.9rem;margin-bottom:32px}}
  .grid{{display:grid;grid-template-columns:repeat(auto-fill,minmax(180px,1fr));gap:16px;margin-bottom:32px}}
  .card{{background:#1a1d27;border-radius:12px;padding:20px}}
  .card-label{{font-size:.75rem;text-transform:uppercase;letter-spacing:.08em;color:#888;margin-bottom:8px}}
  .card-value{{font-size:1.8rem;font-weight:700;color:#fff}}
  .bar-wrap{{display:flex;align-items:center;gap:8px;margin-top:4px}}
  .bar{{height:8px;border-radius:4px;transition:width .4s}}
  .bar-wrap span{{font-size:.8rem;color:#aaa}}
  .llm-box{{background:#1a1d27;border-radius:12px;padding:24px;margin-bottom:32px;line-height:1.7;white-space:pre-wrap}}
  .llm-box h2{{font-size:1rem;text-transform:uppercase;letter-spacing:.08em;color:#888;margin-bottom:12px}}
  table{{width:100%;border-collapse:collapse;background:#1a1d27;border-radius:12px;overflow:hidden}}
  th{{background:#252836;padding:12px 14px;text-align:left;font-size:.75rem;text-transform:uppercase;letter-spacing:.06em;color:#888}}
  td{{padding:11px 14px;border-top:1px solid #252836;font-size:.88rem}}
  tr:hover td{{background:#252836}}
  .footer{{text-align:center;color:#444;font-size:.8rem;margin-top:32px}}
</style>
</head>
<body>
<h1>📓 Logbuch — Wochenanalyse</h1>
<p class="sub">Stand: {today} · {total} Einträge</p>

<div class="grid">
  <div class="card">
    <div class="card-label">Stimmung Ø</div>
    <div class="card-value">{mood_avg if mood_avg else '–'}</div>
    {bar(mood_avg) if mood_avg else ''}
  </div>
  <div class="card">
    <div class="card-label">Stress Ø</div>
    <div class="card-value">{stress_avg if stress_avg else '–'}</div>
    {bar(stress_avg, color="#f76b6b") if stress_avg else ''}
  </div>
  <div class="card">
    <div class="card-label">Angst Ø</div>
    <div class="card-value">{angst_avg if angst_avg else '–'}</div>
    {bar(angst_avg, color="#f7a64f") if angst_avg else ''}
  </div>
  <div class="card">
    <div class="card-label">Schlaf Ø</div>
    <div class="card-value">{schlaf_avg if schlaf_avg else '–'}</div>
    {bar(schlaf_avg, color="#6bf79e") if schlaf_avg else ''}
  </div>
  <div class="card">
    <div class="card-label">Sport</div>
    <div class="card-value">{sport_days}/{total}</div>
  </div>
  <div class="card">
    <div class="card-label">Alkohol</div>
    <div class="card-value">{alkohol_days}/{total}</div>
  </div>
</div>

<div class="llm-box">
  <h2>🧠 Analyse (Mistral AI)</h2>
  {llm_text}
</div>

<table>
  <thead><tr>
    <th>Datum</th><th>Stimmung</th><th>Stress</th><th>Angst</th>
    <th>Schlaf</th><th>Essen</th><th>Alkohol</th><th>Sport</th><th>Zyklus</th><th>Haut</th><th>Pflege</th>
  </tr></thead>
  <tbody>{rows}</tbody>
</table>

<p class="footer">Generiert {today} · Daily Logbook Agent</p>
</body>
</html>"""

    settings.summary_html.parent.mkdir(parents=True, exist_ok=True)
    settings.summary_html.write_text(html, encoding="utf-8")
    logger.info("Summary HTML written to %s", settings.summary_html)


def send_sunday_summary(settings: Settings) -> None:
    init_db(settings)
    entries = fetch_week_entries(settings)

    if not entries:
        _send_text(settings, "📊 Keine vollständigen Einträge diese Woche – kein Wochenreport.")
        return

    # Build structured data for Mistral
    data_block = "\n".join(
        f"- {e['datum']}:\n"
        f"  Stimmung={e['stimmung']}/5, Stress={e['stress_wert']}/5"
        + (f" (was: {e['stress_text']})" if e['stress_text'] else "") +
        f", Angst={e['angst_wert']}/5"
        + (f" (was: {e['angst_text']})" if e['angst_text'] else "") +
        f", Schlaf={e['schlaf']}/5\n"
        f"  Essen={e['abendessen']}, Alkohol={e['alkohol']}"
        + (f" ({e['alkohol_text']})" if e['alkohol_text'] else "") +
        f", Sport={e['sport']}\n"
        f"  Zyklustag={e['zyklustag']}, Haut={e['haut_text']}, Pflege={e['pflegeprodukte']}"
        for e in entries
    )
    total = len(entries)
    prompt = f"""Du bist ein erfahrener Gesundheitscoach und Datenanalyst. Analysiere die folgenden persönlichen Tagebuchdaten der letzten Woche sehr sorgfältig und erstelle eine tiefgehende, strukturierte Wochenanalyse auf Deutsch. Alle numerischen Skalen gehen von 1–5 (5 = maximal/besser).

DATEN ({total} Tage):
{data_block}

Erstelle eine detaillierte Analyse mit folgenden Abschnitten:

1. 🔍 ÜBERBLICK
   - Gesamttrend der Woche (Stimmung, Energie, Wohlbefinden)
   - Auffällige Tage (besonders gut oder schlecht) und mögliche Gründe

2. 😴 SCHLAF & ERHOLUNG
   - Schlafqualität im Wochenverlauf
   - Zusammenhang zwischen Schlaf und Stimmung, Stress, Ernährung und Alkohol

3. 😰 STRESS & ANGST
   - Häufige Stressoren und Ängste dieser Woche
   - Muster und Trigger erkennen
   - Zusammenhang mit Zyklustag falls erkennbar

4. 🥗 ERNÄHRUNG & ALKOHOL
   - Essgewohnheiten der Woche
   - Einfluss von Alkohol auf Schlaf und Stimmung

5. 🏃 BEWEGUNG
   - Sportaktivitäten und deren Einfluss auf Stimmung, Angst, Haut und Energie falls erkennbar

6. 🧴 HAUT & PFLEGE
   - Hautzustand im Wochenverlauf
   - Zusammenhänge mit Pflegeprodukten, Ernährung, Zyklustag, Stress, Alkohol

7. 🔄 ZYKLUS
   - Einfluss des Zyklustags auf Stimmung, Angst, Haut und Energie falls erkennbar

8. 💡 EMPFEHLUNGEN
   - 3 konkrete, umsetzbare Tipps für die nächste Woche basierend auf den Daten

Sei präzise und datenbasiert. Weise auf echte Muster hin, nicht auf Allgemeinplätze. Max. 500 Wörter."""

    try:
        llm_text = _call_mistral(settings, prompt)
    except Exception as exc:
        logger.error("Mistral API error: %s", exc)
        llm_text = f"(LLM nicht erreichbar: {exc})"

    # Write HTML
    _build_summary_html(settings, llm_text, entries)

    # Send Telegram message with link
    _send_text(
        settings,
        f"📊 <b>Wochenanalyse bereit!</b>\n\n"
        f"{llm_text[:600]}{'…' if len(llm_text) > 600 else ''}\n\n"
        f"🔗 {settings.webserver_url}"
    )
    logger.info("Sunday summary sent (%d entries).", total)
