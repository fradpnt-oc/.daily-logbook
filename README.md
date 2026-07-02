# 📓 Daily Logbook Agent

Selbstgehosteter Telegram-Bot mit täglichem Fragebogen um 07:00 Uhr,  
SQLite-Speicherung aller Antworten und wöchentlicher Analyse via Mistral AI,  
bereitgestellt als HTML-Seite über nginx.

Architektur identisch mit dem `.briefing-assistant` (Docker Backend + nginx).

---

## Stack

| Komponente        | Tech                                           |
| ----------------- | ---------------------------------------------- |
| Bot & Scheduler   | Python 3.12, Requests, APScheduler             |
| Datenbank         | SQLite (WAL-Modus)                             |
| LLM Wochenanalyse | Mistral AI online API (`mistral-large-latest`) |
| Webserver         | nginx 1.25                                     |
| Runtime           | Docker Compose                                 |

---

## Projektstruktur

```
logbook/
├── backend/
│   ├── logbook_bot/
│   │   ├── __init__.py
│   │   ├── bot.py        ← Polling-Loop + Antwortverarbeitung
│   │   ├── config.py     ← Alle Parameter aus .env
│   │   ├── database.py   ← SQLite-Schicht (WAL, additive Migrationen)
│   │   ├── questions.py  ← Frageliste mit bedingten Follow-ups
│   │   └── tasks.py      ← Cron-Tasks: Checkin, Reminder, Backup, Summary
│   ├── main.py           ← Einstiegspunkt: Scheduler + Bot
│   ├── requirements.txt
│   ├── Dockerfile
│   └── .env              ← Alle Konfigparameter hier
├── nginx/
│   └── default.conf      ← Stellt /summary bereit
├── data/                 ← Persistente Daten (Volume)
│   ├── logbook.sqlite3
│   ├── summary.html      ← Wöchentlich überschrieben
│   ├── fotos/
│   └── backups/
├── docker-compose.yml
├── deploy.sh
└── README.md
```

---

## Setup

### 1. .env befüllen

`backend/.env` ist bereits mit deinen Werten vorbefüllt.  
Prüfe insbesondere:

```env
TELEGRAM_BOT_TOKEN=...
TELEGRAM_ALLOWED_CHAT_ID=648513968
MISTRAL_API_KEY=...
WEBSERVER_URL=http://100.81.84.50:3400/summary
```

### 2. Alten Bot stoppen

Den bisherigen openclaw-Bot stoppen, damit kein 409-Konflikt entsteht:

```bash
# Im openclaw workspace
touch /Users/francoisdupont/.openclaw/workspace-thomas/logbook_bot/.disable_system_cron
```

### 3. Deployen

```bash
cd ~/.logbook          # oder wo auch immer du das Verzeichnis ablegst
./deploy.sh --rebuild
```

### 4. Logs prüfen

```bash
docker compose logs -f logbook-backend
```

---

## Täglicher Ablauf

```
07:00  → Bot sendet Frage 1 (Stimmung)
       → Du antwortest → Frage 2, 3, …
       → Bedingte Fragen nur wenn Stress ≥ 2, Angst ≥ 2, Alkohol = Ja
       → Abschluss: "Danke! ✅ Alles gespeichert."
10:00  → Erinnerung falls noch offen
13:00  → Eintrag wird als unvollständig markiert, Session endet
```

## Sonntag 18:00

```
→ Alle Einträge der Woche werden abgerufen
→ Mistral AI erstellt strukturierte Analyse
→ Ergebnis in summary.html geschrieben
→ Telegram: Kurzfassung + Link zur HTML-Seite
```

---

## Fragebogen (13 Fragen, bedingte Folgen)

| #   | Frage                   | Bedingung             |
| --- | ----------------------- | --------------------- |
| 1   | Stimmung (1–5)          | immer                 |
| 2   | Stress (1–5)            | immer                 |
| 3   | Was stresst dich?       | nur wenn Stress ≥ 2   |
| 4   | Angst (1–5)             | immer                 |
| 5   | Welche Ängste?          | nur wenn Angst ≥ 2    |
| 6   | Schlaf (1–5)            | immer                 |
| 7   | Was gegessen gestern?   | immer                 |
| 8   | Alkohol? (Ja/Nein)      | immer                 |
| 9   | Was / wie viel Alkohol? | nur wenn Alkohol = Ja |
| 10  | Sport gestern?          | immer                 |
| 11  | Zyklustag               | immer                 |
| 12  | Hautzustand             | immer                 |
| 13  | Foto 📸                 | immer                 |

**Wichtig:** Keine Nachfragen, keine Erklärungen. Jede Antwort wird direkt  
gespeichert und die nächste Frage folgt sofort.

---

## SQLite-Schema

```sql
CREATE TABLE daily_log (
    id              INTEGER PRIMARY KEY AUTOINCREMENT,
    datum           TEXT,           -- YYYY-MM-DD
    uhrzeit_start   TEXT,           -- HH:MM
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
    status          TEXT,           -- pending | completed | incomplete
    erstellt_am     TEXT
);
```

---

## Zuverlässigkeitsfixes gegenüber openclaw-Version

| Problem                         | Lösung                                                       |
| ------------------------------- | ------------------------------------------------------------ |
| Bot stoppte nach Frage 1        | Session wird erst nach **erfolgreichem** Senden aktualisiert |
| 409 Conflict mit openclaw       | Eigener Token, Datei-Lock verhindert Doppelstart             |
| Stale Updates beim Start        | `_drop_pending()` verwirft alte Nachrichten beim Boot        |
| Kein Retry bei Telegram-Fehlern | 3 Versuche mit exponentiellem Backoff                        |
| SQLite Concurrent Access        | WAL-Modus aktiviert                                          |

---

## Nützliche Befehle

```bash
# Status prüfen
docker compose ps

# Logs live
docker compose logs -f logbook-backend

# Manuell morning checkin triggern (Test)
docker compose exec logbook-backend python -c \
  "from logbook_bot.config import Settings; from logbook_bot.tasks import start_morning_checkin; start_morning_checkin(Settings.load())"

# Manuell Sunday summary triggern (Test)
docker compose exec logbook-backend python -c \
  "from logbook_bot.config import Settings; from logbook_bot.tasks import send_sunday_summary; send_sunday_summary(Settings.load())"

# SQLite direkt abfragen
docker compose exec logbook-backend python -c \
  "import sqlite3; c=sqlite3.connect('/data/logbook.sqlite3'); print(c.execute('SELECT datum,stimmung,stress_wert FROM daily_log ORDER BY id DESC LIMIT 7').fetchall())"

# Neustart
./deploy.sh

# Rebuild nach Code-Änderung
./deploy.sh --rebuild
```
