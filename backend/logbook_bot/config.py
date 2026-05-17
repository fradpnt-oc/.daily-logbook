from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()


@dataclass
class Settings:
    bot_token: str
    chat_id: int
    timezone: str
    db_path: Path
    photo_dir: Path
    backup_dir: Path
    summary_html: Path
    ollama_url: str
    ollama_model: str
    mistral_api_key: str
    mistral_summary_model: str
    webserver_url: str
    questionnaire_time: str   # "HH:MM"
    summary_day: str          # "sunday"
    summary_time: str         # "HH:MM"

    @classmethod
    def load(cls) -> "Settings":
        def req(key: str) -> str:
            v = os.environ.get(key, "").strip()
            if not v:
                raise RuntimeError(f"Missing required env var: {key}")
            return v

        return cls(
            bot_token=req("TELEGRAM_BOT_TOKEN"),
            chat_id=int(req("TELEGRAM_ALLOWED_CHAT_ID")),
            timezone=os.environ.get("LOGBOOK_TIMEZONE", "Europe/Berlin"),
            db_path=Path(os.environ.get("LOGBOOK_DB_PATH", "/data/logbook.sqlite3")),
            photo_dir=Path(os.environ.get("LOGBOOK_PHOTO_DIR", "/data/fotos")),
            backup_dir=Path(os.environ.get("LOGBOOK_BACKUP_DIR", "/data/backups")),
            summary_html=Path(os.environ.get("LOGBOOK_SUMMARY_HTML", "/data/summary.html")),
            ollama_url=os.environ.get("OLLAMA_URL", "http://192.168.0.108:11434"),
            ollama_model=os.environ.get("OLLAMA_MODEL", "mistral"),
            mistral_api_key=os.environ.get("MISTRAL_API_KEY", ""),
            mistral_summary_model=os.environ.get("MISTRAL_SUMMARY_MODEL", "mistral-large-latest"),
            webserver_url=os.environ.get("WEBSERVER_URL", "http://localhost:3400/summary"),
            questionnaire_time=os.environ.get("QUESTIONNAIRE_TIME", "07:00"),
            summary_day=os.environ.get("SUMMARY_DAY", "sunday"),
            summary_time=os.environ.get("SUMMARY_TIME", "18:00"),
        )
