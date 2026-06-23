"""Reconciliation pass — run before every assignment cycle (ADR 0007).

Step 2 implements the healthy cases:
  - OctoPrint printing + filename matches → leave alone
  - OctoPrint idle + filename matches at 100% → advance to awaiting_bed_clear

Step 3 adds Crash Moment 1 (strand-and-surface bias):
  - OctoPrint idle + filename does NOT match (or job was interrupted) → failed + alert
  - Fresh job (within PRINTING_FRESHNESS_SECS) → skip, re-check next cycle

The filename-match advance-to-awaiting_bed_clear from step 2 also covers
step 4's "finished while worker was dead" — same branch, no extra code.
"""
from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Optional

from .config import PRINTING_FRESHNESS_SECS
from . import discord_alerts

log = logging.getLogger(__name__)


def _utcnow() -> datetime:
    return datetime.now(timezone.utc)


def reconcile_cancelled_printing_jobs(db, octoprint) -> None:
    """Handle mid-print TA cancels (ADR 0006).

    A TA writes 'cancelled' directly to a Plate Job in Supabase while it is
    mid-print. The worker detects this by finding cancelled jobs whose printer
    is still in 'printing' state, stops OctoPrint, routes the printer through
    the bed-clear gate (plastic is on the bed), and cancels queued siblings.
    """
    jobs = db.get_cancelled_jobs_with_assigned_printer()
    for job in jobs:
        printer = db.get_printer(job["assigned_printer_id"])
        if printer is None:
            log.warning("Cancelled job %s has no printer record — skipping", job["id"])
            continue
        if printer["status"] != "printing":
            continue  # already handled (printer routed to bed-clear or freed)
        _handle_mid_print_cancel(db, octoprint, job, printer)


def _handle_mid_print_cancel(db, octoprint, job: dict, printer: dict) -> None:
    """Stop OctoPrint, cancel siblings, route printer to bed-clear gate (ADR 0006)."""
    try:
        octoprint.cancel_print(printer["octoprint_url"], printer["octoprint_api_key"])
    except Exception:
        log.warning(
            "OctoPrint unreachable for printer %s during TA cancel of job %s — skipping this cycle",
            printer["id"],
            job["id"],
        )
        return

    db.handle_cancelled_mid_print_job(job["id"], job["submission_id"], printer["id"])
    msg = (
        f"🛑 TA cancel processed — bed needs clearing\n"
        f"Job `{job['id'][:8]}…` cancelled mid-print on printer `{printer['id'][:8]}…`. "
        f"OctoPrint stopped. Un-started siblings cancelled."
    )
    discord_alerts.post(msg)
    log.info("TA cancel handled: job %s on printer %s", job["id"], printer["id"])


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
        # Print finished (either just now, or while worker was dead — same branch).
        db.advance_to_awaiting_bed_clear(job["id"], job["submission_id"], printer["id"])
        log.info("Job %s → awaiting_bed_clear (print complete)", job["id"])
        return

    if state.is_operational:
        # OctoPrint is idle but the job did not complete correctly.
        # Either the job never started (Crash Moment 1 — worker marked it
        # 'printing' then died before sending G-code), or the print was
        # interrupted. Per strand-and-surface bias (ADR 0007): fail + alert,
        # never silently retry.
        _strand_and_surface(db, job, printer)
        return

    # Non-operational, non-printing states (Paused, Error, Offline, etc.):
    # not yet specified — skip this cycle.


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _strand_and_surface(db, job: dict, printer: dict) -> None:
    """Fail a stranded job and alert TAs via Discord (ADR 0007)."""
    db.mark_job_failed_stranded(job["id"], printer["id"])
    msg = (
        f"⚠️ Stranded job auto-failed\n"
        f"Plate Job `{job['id'][:8]}…` was `printing` in Supabase but "
        f"OctoPrint (printer `{printer['id'][:8]}…`) shows no matching completed job.\n"
        f"The bed should be empty. Job set to `failed`; student will need to resubmit."
    )
    discord_alerts.post(msg)
    log.warning("Stranded job %s auto-failed on printer %s", job["id"], printer["id"])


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
