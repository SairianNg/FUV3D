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

log = logging.getLogger(__name__)


def run() -> None:
    db = DB()
    slicer = Slicer()
    octoprint = OctoPrintClient()

    log.info("Worker starting (poll interval %ds)", POLL_INTERVAL_SECS)

    while True:
        try:
            _one_cycle(db, slicer, octoprint)
        except Exception:
            log.exception("Unhandled error in poll cycle")

        time.sleep(POLL_INTERVAL_SECS)


def _one_cycle(db: DB, slicer: Slicer, octoprint: OctoPrintClient) -> None:
    """One complete poll cycle. Called by run() and directly in tests."""
    db.write_heartbeat()

    reconcile_printing_jobs(db, octoprint)

    # 7am overnight sweep — wired in step 5
    _sweep_overnight_stub()

    assign_queued_jobs(db, octoprint)
    slicer.tick(db)


def _sweep_overnight_stub() -> None:
    """Placeholder; step 5 replaces this with the real sweep logic."""


if __name__ == "__main__":
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    run()
