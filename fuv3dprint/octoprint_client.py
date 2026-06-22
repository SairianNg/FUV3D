"""Thin OctoPrint HTTP client.

Only the worker reads from OctoPrint (polling) and writes to OctoPrint
(upload + start, stop). No webhook receiver is built — see ADR 0005.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

import requests

_TIMEOUT_SHORT = 5   # state reads
_TIMEOUT_UPLOAD = 30  # file uploads can be larger


@dataclass
class JobState:
    """Snapshot of what OctoPrint reports for a printer's current/last job."""

    printer_state: str          # e.g. "Printing", "Operational", "Offline"
    filename: Optional[str]     # last/current job filename (None if no job ever)
    completion: Optional[float]  # 0.0–100.0; meaningful when Operational

    @property
    def is_printing(self) -> bool:
        return self.printer_state in ("Printing", "Finishing")

    @property
    def is_operational(self) -> bool:
        return self.printer_state == "Operational"


class OctoPrintClient:
    """Stateless HTTP client; pass base_url + api_key on each call."""

    def get_job_state(self, base_url: str, api_key: str) -> JobState:
        """Poll OctoPrint's /api/job endpoint."""
        url = base_url.rstrip("/") + "/api/job"
        resp = requests.get(
            url, headers={"X-Api-Key": api_key}, timeout=_TIMEOUT_SHORT
        )
        resp.raise_for_status()
        data = resp.json()

        filename = (data.get("job") or {}).get("file", {}).get("name")
        completion = (data.get("progress") or {}).get("completion")
        state = data.get("state", "Unknown")
        return JobState(printer_state=state, filename=filename, completion=completion)

    def upload_and_print(
        self, base_url: str, api_key: str, gcode_content: bytes, filename: str
    ) -> None:
        """Upload a G-code file and immediately start printing it."""
        url = base_url.rstrip("/") + "/api/files/local"
        resp = requests.post(
            url,
            headers={"X-Api-Key": api_key},
            files={"file": (filename, gcode_content, "application/octet-stream")},
            data={"select": "true", "print": "true"},
            timeout=_TIMEOUT_UPLOAD,
        )
        resp.raise_for_status()

    def cancel_print(self, base_url: str, api_key: str) -> None:
        """Cancel the current print job (used by TA cancel flow — step 6)."""
        url = base_url.rstrip("/") + "/api/job"
        resp = requests.post(
            url,
            headers={"X-Api-Key": api_key},
            json={"command": "cancel"},
            timeout=_TIMEOUT_SHORT,
        )
        resp.raise_for_status()
