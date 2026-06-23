"""7am overnight bed-clear sweep (ADR 0001).

Runs once per calendar day the first time the poll loop ticks at or after 7am.
On a restart spanning the 7am boundary, _one_cycle() calls reconcile first so
that printer / job status is trustworthy before this sweep makes irreversible
decisions (mark done, cancel siblings, release printer).
"""
from __future__ import annotations

import logging
from datetime import date, datetime, timezone
from typing import Optional

from . import discord_alerts

log = logging.getLogger(__name__)


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _current_hour() -> int:
    """Extracted so tests can patch it without mocking the whole datetime class."""
    return datetime.now(timezone.utc).hour


SWEEP_HOUR = 7


def sweep_overnight_if_needed(db, last_sweep_date: Optional[date]) -> date:
    """Run the 7am sweep if it hasn't already run today. Returns the current sweep date."""
    today = _today()
    if _current_hour() >= SWEEP_HOUR and last_sweep_date != today:
        _run_sweep(db)
        return today
    return last_sweep_date


def _run_sweep(db) -> None:
    jobs = db.get_awaiting_bed_clear_jobs()
    if not jobs:
        return

    printer_ids: list[str] = []
    for job in jobs:
        printer_id = job["assigned_printer_id"]
        db.sweep_complete_overnight_job(job["id"], job["submission_id"], printer_id)
        printer_ids.append(printer_id)
        log.info(
            "7am sweep: job %s → done, siblings cancelled, printer %s released",
            job["id"][:8],
            printer_id[:8],
        )

    _post_sweep_alert(printer_ids)


def _post_sweep_alert(printer_ids: list[str]) -> None:
    ids = ", ".join(f"`{pid[:8]}…`" for pid in printer_ids)
    msg = (
        f"🌅 7am sweep complete — beds need clearing before the queue resumes.\n"
        f"Printers with overnight prints: {ids}"
    )
    discord_alerts.post(msg)
