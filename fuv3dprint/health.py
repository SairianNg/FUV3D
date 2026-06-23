"""Heartbeat staleness check — run as a cron job or OS scheduler task.

The worker writes `worker_last_heartbeat` to Supabase every poll cycle.
This module reads that timestamp and fires a Discord alert when it is stale,
catching every freeze cause (crash, Wi-Fi death, locked laptop, CPU overload).

Run externally (the worker cannot check its own heartbeat when frozen):
    python -m fuv3dprint.health

Schedule every ~1 min to catch staleness within the 2-min window (ADR 0008).
"""
from __future__ import annotations

import logging
import sys
from datetime import datetime, timezone

from . import discord_alerts
from .config import HEARTBEAT_STALE_SECS
from .db import DB

log = logging.getLogger(__name__)


def check_heartbeat(db: DB) -> None:
    """Read the heartbeat row and fire a Discord alert if stale or missing."""
    row = db.get_heartbeat()

    if row is None:
        discord_alerts.post(
            "Worker heartbeat missing — no row in worker_heartbeat table. "
            "Worker may never have started."
        )
        return

    last_seen_raw: str = row["last_seen"]
    last_seen = datetime.fromisoformat(last_seen_raw)
    if last_seen.tzinfo is None:
        last_seen = last_seen.replace(tzinfo=timezone.utc)

    staleness = (datetime.now(timezone.utc) - last_seen).total_seconds()
    if staleness > HEARTBEAT_STALE_SECS:
        minutes = int(staleness // 60)
        discord_alerts.post(
            f"Worker heartbeat stale — last seen {minutes}m ago. "
            "Printers may be stranding silently. Check the makerspace laptop."
        )
        log.warning("Heartbeat stale: %.0fs since last write", staleness)
    else:
        log.debug("Heartbeat fresh (%.0fs old)", staleness)


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    db = DB()
    check_heartbeat(db)


if __name__ == "__main__":
    main()
