"""Reconciliation pass — run before every assignment cycle (ADR 0007).

Step 2 implements the healthy cases:
  - OctoPrint printing + filename matches → leave alone
  - OctoPrint idle + filename matches at 100% → advance to awaiting_bed_clear

Crash recovery (stranded job → failed, recovered completion detection on
restart) is added in steps 3 and 4. The filename-match advance-to-
awaiting_bed_clear implemented here naturally covers step 4's "finished
while worker was dead" case as well — the same code path fires on restart.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from .config import PRINTING_FRESHNESS_SECS

log = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def reconcile_printing_jobs(db, octoprint) -> None:
    """Audit every Supabase-printing job against OctoPrint ground truth."""
    jobs = db.get_printing_plate_jobs()
    for job in jobs:
        printer = db.get_printer(job["assigned_printer_id"])
        if printer is None:
            log.warning("Job %s has no assigned printer — skipping", job["id"])
            continue
        _reconcile_one(db, octoprint, job, printer)


def _reconcile_one(db, octoprint, job: dict, printer: dict) -> None:
    expected_filename = f"platejob_{job['id']}.gcode"

    if _is_fresh(job):
        return  # too new to judge; re-check next cycle

    try:
        state = octoprint.get_job_state(
            printer["octoprint_url"], printer["octoprint_api_key"]
        )
    except Exception:
        log.warning(
            "OctoPrint unreachable for printer %s — skipping this cycle",
            printer["id"],
        )
        return

    if state.is_printing and state.filename == expected_filename:
        return  # healthy live print — leave alone

    if (
        state.is_operational
        and state.filename == expected_filename
        and _is_complete(state)
    ):
        # Print finished (either just now, or while worker was down).
        db.advance_to_awaiting_bed_clear(job["id"], job["submission_id"], printer["id"])
        log.info("Job %s → awaiting_bed_clear (print complete)", job["id"])
        return

    # All other divergences (stranded job, no-match idle, etc.) are handled
    # in steps 3 and 4.


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _is_fresh(job: dict) -> bool:
    """Return True if the job is too recently started to judge safely."""
    started_at = _parse_timestamp(job.get("printing_started_at"))
    if started_at is None:
        return False  # no timestamp → can be judged (step 3 covers null-stamp edge case)
    elapsed = (_utcnow() - started_at).total_seconds()
    return elapsed < PRINTING_FRESHNESS_SECS


def _is_complete(state) -> bool:
    return state.completion is not None and state.completion >= 100.0


def _parse_timestamp(value) -> Optional[datetime]:
    if value is None:
        return None
    if isinstance(value, datetime):
        ts = value
    else:
        ts = datetime.fromisoformat(str(value))
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    return ts
