"""
main.py — Daily Logbook Agent

Runs two things concurrently:
  1. APScheduler in a background thread (morning trigger, reminders, Sunday summary, backup)
  2. Telegram long-polling in the main thread

All schedule parameters are read from .env.
"""
from __future__ import annotations

import logging
import threading
import time
from datetime import datetime
from zoneinfo import ZoneInfo

from apscheduler.schedulers.background import BackgroundScheduler
from apscheduler.triggers.cron import CronTrigger

from logbook_bot.bot import run_bot
from logbook_bot.config import Settings
from logbook_bot.tasks import (
    backup_db,
    check_reminders,
    send_sunday_summary,
    start_morning_checkin,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s — %(message)s",
)
logger = logging.getLogger("logbook_bot.main")

DAY_MAP = {
    "monday": 0, "tuesday": 1, "wednesday": 2, "thursday": 3,
    "friday": 4, "saturday": 5, "sunday": 6,
    "montag": 0, "dienstag": 1, "mittwoch": 2, "donnerstag": 3,
    "freitag": 4, "samstag": 5, "sonntag": 6,
}


def main():
    settings = Settings.load()
    tz = settings.timezone

    q_hour, q_min = [int(x) for x in settings.questionnaire_time.split(":")]
    s_hour, s_min = [int(x) for x in settings.summary_time.split(":")]
    s_dow = DAY_MAP.get(settings.summary_day.lower(), 6)

    scheduler = BackgroundScheduler(timezone=tz)

    # Daily backup (one minute before checkin so DB is fresh before questions start)
    scheduler.add_job(
        lambda: backup_db(settings),
        CronTrigger(hour=q_hour, minute=max(0, q_min - 1), timezone=tz),
        id="daily_backup",
        misfire_grace_time=300,
    )

    # Daily morning checkin
    # misfire_grace_time=7200: if the 07:00 trigger is missed (e.g. network outage),
    # APScheduler will still fire the job as soon as connectivity is restored,
    # up to 2 hours late. Beyond that window it silently skips until next day.
    scheduler.add_job(
        lambda: start_morning_checkin(settings),
        CronTrigger(hour=q_hour, minute=q_min, timezone=tz),
        id="morning_checkin",
        misfire_grace_time=7200,
    )

    # Reminder check every 30 minutes
    scheduler.add_job(
        lambda: check_reminders(settings),
        "interval",
        minutes=30,
        id="reminders",
    )

    # Weekly Sunday summary
    scheduler.add_job(
        lambda: send_sunday_summary(settings),
        CronTrigger(day_of_week=s_dow, hour=s_hour, minute=s_min, timezone=tz),
        id="sunday_summary",
        misfire_grace_time=600,
    )

    scheduler.start()
    logger.info(
        "Scheduler running — checkin %02d:%02d daily, summary %s %02d:%02d",
        q_hour, q_min, settings.summary_day, s_hour, s_min,
    )

    # Startup catch-up: if today's 07:00 checkin was missed (e.g. scheduler was
    # blocked past the misfire_grace_time window), run it now.  The idempotency
    # guard in start_morning_checkin makes repeated calls safe.
    def _startup_catchup():
        time.sleep(3)  # let the scheduler settle
        now = datetime.now(ZoneInfo(settings.timezone))
        scheduled_today = now.replace(hour=q_hour, minute=q_min, second=0, microsecond=0)
        if now >= scheduled_today:
            logger.info("Startup catch-up: running morning checkin in case it was missed.")
            try:
                start_morning_checkin(settings)
            except Exception as exc:
                logger.error("Startup catch-up checkin failed: %s", exc)

    threading.Thread(target=_startup_catchup, daemon=True).start()

    # Bot polling runs in main thread (blocks)
    try:
        run_bot()
    finally:
        scheduler.shutdown()


if __name__ == "__main__":
    main()
