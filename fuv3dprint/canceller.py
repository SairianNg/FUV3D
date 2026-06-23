"""Queued-job TA cancel sibling cleanup (ADR 0006, step 6).

Mid-print TA cancels are handled inside reconcile_cancelled_printing_jobs()
in reconciler.py (OctoPrint stop + bed-clear gate + sibling cancel).

This module handles the other case: a TA cancels a plate job that was still
*queued* (never assigned to a printer). No OctoPrint action is needed, but
the remaining un-started plates of the same submission must also be cancelled —
otherwise later plates print after the project was called off.

Called once per poll cycle from _one_cycle(), after reconcile_printing_jobs
and reconcile_cancelled_printing_jobs, before the 7am sweep.
"""
from __future__ import annotations

import logging

log = logging.getLogger(__name__)


def cancel_siblings_of_queued_cancels(db) -> None:
    """Cancel queued siblings for any submission with a cancelled-but-not-yet-cleaned plate.

    Idempotent: no-op once all siblings are terminal. Each cycle this returns
    only submissions that still have both a cancelled plate and a queued plate.
    """
    submission_ids = db.get_submissions_with_queued_and_cancelled_plates()
    for submission_id in submission_ids:
        db.cancel_queued_plates_for_submission(submission_id)
        log.info(
            "Cancelled queued siblings for submission %s (queued-job TA cancel)",
            submission_id,
        )
