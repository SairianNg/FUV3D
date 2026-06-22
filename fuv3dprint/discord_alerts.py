import logging

import requests

from .config import DISCORD_WEBHOOK_URL

log = logging.getLogger(__name__)


def post(message: str) -> None:
    if not DISCORD_WEBHOOK_URL:
        return
    try:
        requests.post(DISCORD_WEBHOOK_URL, json={"content": message}, timeout=5)
    except Exception:
        log.warning("Discord alert failed (message: %s...)", message[:60])
