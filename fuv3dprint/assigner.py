"""Job assignment — runs after reconciliation every poll cycle.

Assigns eligible queued Plate Jobs to printers within operating hours.
"Eligible" means all lower-sequence siblings are in a terminal state
(done/cancelled/failed). Never touches a running print.
"""
from __future__ import annotations

import logging
from datetime import datetime
from typing import Optional

from .config import OPERATING_END_HOUR, OPERATING_START_HOUR

log = logging.getLogger(__name__)


def _current_hour() -> int:
    """Extracted so tests can patch it without mocking the whole datetime class."""
    return datetime.now().hour


def within_operating_hours() -> bool:
    return OPERATING_START_HOUR <= _current_hour() < OPERATING_END_HOUR


def assign_queued_jobs(db, octoprint) -> None:
    """Assign each eligible queued job to a printer (one attempt per job per cycle)."""
    if not within_operating_hours():
        return

    eligible_jobs = db.get_eligible_queued_jobs()

    for job in eligible_jobs:
        printer = _find_printer_for_job(db, job)
        if printer is None:
            continue

        try:
            gcode = db.download_gcode(job["gcode_file_ref"])
        except Exception:
            log.exception("Failed to download G-code for job %s", job["id"])
            continue

        filename = f"platejob_{job['id']}.gcode"
        try:
            octoprint.upload_and_print(
                printer["octoprint_url"], printer["octoprint_api_key"], gcode, filename
            )
        except Exception:
            log.exception(
                "OctoPrint upload failed for job %s on printer %s",
                job["id"],
                printer["id"],
            )
            continue

        db.mark_job_printing(job["id"], printer["id"])
        log.info("Assigned job %s → printer %s", job["id"], printer["id"])


# ------------------------------------------------------------------
# Internal helpers
# ------------------------------------------------------------------


def _find_printer_for_job(db, job: dict) -> Optional[dict]:
    """Return the correct printer for this job, or None if none is available."""
    sub = db.get_submission(job["submission_id"])
    filament = (sub or {}).get("filament_type", "PLA")

    if job.get("sequence_number", 1) == 1:
        printers = db.get_available_printers(filament)
        return printers[0] if printers else None
    else:
        return db.get_reserved_printer_for_submission(job["submission_id"])
