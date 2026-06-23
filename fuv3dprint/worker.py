"""Main worker poll loop.

Cycle order is load-bearing (ADR 0001 + ADR 0007):
  1. reconcile  — heals Supabase vs OctoPrint divergences
  2. 7am sweep  — overnight bed-clear auto-release (implemented in step 5)
  3. assign     — picks up eligible queued jobs
  4. slice tick — checks/starts slicing subprocesses

Never interrupt an active print; never start new jobs outside 7am–11pm.
"""
from __future__ import annotations

import logging
import time

from .assigner import assign_queued_jobs
from .config import POLL_INTERVAL_SECS
from .db import DB
from .octoprint_client import OctoPrintClient
from .reconciler import reconcile_printing_jobs
from .slicer import Slicer
from .sweeper import sweep_overnight_if_needed

log = logging.getLogger(__name__)


def run() -> None:
    db = DB()
    slicer = Slicer()
    octoprint = OctoPrintClient()
    last_sweep_date = None

    log.info("Worker starting (poll interval %ds)", POLL_INTERVAL_SECS)

    while True:
        try:
            last_sweep_date = _one_cycle(db, slicer, octoprint, last_sweep_date)
        except Exception:
            log.exception("Unhandled error in poll cycle")

        time.sleep(POLL_INTERVAL_SECS)


def _one_cycle(db: DB, slicer: Slicer, octoprint: OctoPrintClient, last_sweep_date=None):
    """One complete poll cycle. Called by run() and directly in tests.

    Cycle order is load-bearing (ADR 0001 + ADR 0007): reconcile must run
    before the 7am sweep so the sweep acts on trustworthy status.
    """
    db.write_heartbeat()

    reconcile_printing_jobs(db, octoprint)

    last_sweep_date = sweep_overnight_if_needed(db, last_sweep_date)

    assign_queued_jobs(db, octoprint)
    slicer.tick(db)

    return last_sweep_date


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    run()
