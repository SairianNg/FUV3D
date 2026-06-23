"""Non-blocking slicing orchestrator.

Design contract (ADR 0008):
  - tick(db) must return immediately; PrusaSlicer runs as a subprocess.
  - The only I/O this module performs is against Supabase (via db).
    No local file hand-off to the worker — this is what keeps slicing
    relocatable to another machine in v2/v3.
  - G-code files are named platejob_<uuid>.gcode; the uuid IS the Plate Job ID.
    This naming is load-bearing for reconciliation (ADR 0007).
"""
from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone

from . import discord_alerts
from .config import PRUSA_SLICER_BIN, SLICER_ID, SLICE_DURATION_WARNING_SECS

log = logging.getLogger(__name__)


@dataclass
class _SliceJob:
    submission_id: str
    proc: subprocess.Popen
    tmpdir: tempfile.TemporaryDirectory
    started_at: datetime = field(default_factory=lambda: datetime.now(timezone.utc))


class Slicer:
    """Manages in-flight PrusaSlicer subprocesses.

    One Slicer instance lives for the lifetime of the worker process.
    Call tick(db) every poll cycle.
    """

    def __init__(self) -> None:
        self._active: dict[str, _SliceJob] = {}
        self._warned: set[str] = set()

    def tick(self, db) -> None:
        """Check completions, then claim and start one new slice if available."""
        self._check_completions(db)
        self._check_durations()
        self._start_pending(db)

    # ------------------------------------------------------------------
    # Internal helpers
    # ------------------------------------------------------------------

    def _start_pending(self, db) -> None:
        """Claim one received submission and spawn PrusaSlicer for it."""
        submission = db.claim_received_submission(SLICER_ID)
        if submission is None:
            return

        sub_id: str = submission["id"]
        stl_refs: list[str] = submission.get("stl_file_refs") or []

        tmpdir = tempfile.TemporaryDirectory(prefix=f"slice_{sub_id}_")
        try:
            local_stls = db.download_stl_files(stl_refs, tmpdir.name)
        except Exception:
            log.exception("Failed to download STLs for submission %s", sub_id)
            tmpdir.cleanup()
            db.set_submission_slice_failed(sub_id)
            return

        cmd = [PRUSA_SLICER_BIN, "--export-gcode", "--output-dir", tmpdir.name, *local_stls]
        proc = subprocess.Popen(cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
        log.info("Slicing submission %s (pid %d)", sub_id, proc.pid)
        self._active[sub_id] = _SliceJob(submission_id=sub_id, proc=proc, tmpdir=tmpdir)

    def _check_completions(self, db) -> None:
        """Handle any subprocesses that have finished since last tick."""
        done = [sid for sid, job in self._active.items() if job.proc.poll() is not None]
        for sub_id in done:
            job = self._active.pop(sub_id)
            self._warned.discard(sub_id)
            self._handle_completion(db, job)

    def _check_durations(self) -> None:
        """Fire a Discord warning for slices that have run past the duration threshold.

        Fires at most once per submission — repeat warnings would be noise, not signal.
        """
        now = datetime.now(timezone.utc)
        for sub_id, job in self._active.items():
            if sub_id in self._warned:
                continue
            elapsed = (now - job.started_at).total_seconds()
            if elapsed > SLICE_DURATION_WARNING_SECS:
                minutes = int(elapsed // 60)
                discord_alerts.post(
                    f"Slice for submission {sub_id} has been running {minutes}m "
                    f"(threshold: {SLICE_DURATION_WARNING_SECS // 60}m). "
                    "Possible oversized file or CPU overload — check the laptop."
                )
                log.warning(
                    "Slice duration warning for submission %s (%.0fs elapsed)", sub_id, elapsed
                )
                self._warned.add(sub_id)

    def _handle_completion(self, db, job: _SliceJob) -> None:
        try:
            if job.proc.returncode != 0:
                stderr = ""
                if job.proc.stderr:
                    stderr = job.proc.stderr.read().decode("utf-8", errors="replace")
                log.warning(
                    "PrusaSlicer failed for submission %s (rc=%d): %s",
                    job.submission_id,
                    job.proc.returncode,
                    stderr[:300],
                )
                db.set_submission_slice_failed(job.submission_id)
                return

            raw_gcode = sorted(
                os.path.join(job.tmpdir.name, f)
                for f in os.listdir(job.tmpdir.name)
                if f.endswith(".gcode")
            )

            if not raw_gcode:
                log.warning("PrusaSlicer wrote no G-code for submission %s", job.submission_id)
                db.set_submission_slice_failed(job.submission_id)
                return

            # Rename each output file to platejob_<uuid>.gcode.
            # The uuid becomes the Plate Job ID — generating it here lets us
            # embed the ID in the filename before uploading (ADR 0007).
            plate_job_ids: list[str] = []
            renamed: list[str] = []
            for gf in raw_gcode:
                pj_id = str(uuid.uuid4())
                new_path = os.path.join(job.tmpdir.name, f"platejob_{pj_id}.gcode")
                os.rename(gf, new_path)
                plate_job_ids.append(pj_id)
                renamed.append(new_path)

            gcode_refs = db.upload_gcode_files(renamed, job.submission_id)
            db.create_plate_jobs_and_mark_sliced(job.submission_id, plate_job_ids, gcode_refs)
            log.info(
                "Submission %s sliced → %d plate job(s)", job.submission_id, len(plate_job_ids)
            )
        finally:
            job.tmpdir.cleanup()
