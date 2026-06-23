"""Supabase operations for the FUV PrintingHub worker."""
from __future__ import annotations

import os
from datetime import datetime, timezone
from typing import Optional

from supabase import Client, create_client

from .config import GCODE_BUCKET, STL_BUCKET, SUPABASE_KEY, SUPABASE_URL


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat()


class DB:
    def __init__(self, client: Optional[Client] = None):
        self._client: Client = client or create_client(SUPABASE_URL, SUPABASE_KEY)

    # ------------------------------------------------------------------
    # Slicing
    # ------------------------------------------------------------------

    def claim_received_submission(self, slicer_id: str) -> Optional[dict]:
        """Atomically claim one received+unclaimed submission for slicing.

        Uses an update-where pattern: only rows with status=received and
        claimed_by IS NULL are touched, so a second slicer sees nothing to claim.
        Returns the submission dict or None.
        """
        result = (
            self._client.table("submissions")
            .update(
                {
                    "status": "slicing",
                    "claimed_by": slicer_id,
                    "slicing_started_at": _utcnow(),
                }
            )
            .eq("status", "received")
            .is_("claimed_by", "null")
            .limit(1)
            .execute()
        )
        data = result.data
        return data[0] if data else None

    def set_submission_slice_failed(self, submission_id: str) -> None:
        self._client.table("submissions").update({"status": "slice_failed"}).eq(
            "id", submission_id
        ).execute()

    def download_stl_files(self, stl_refs: list[str], dest_dir: str) -> list[str]:
        """Download STL files from Supabase Storage into dest_dir.

        Returns local file paths in the same order as stl_refs.
        """
        local_paths: list[str] = []
        for ref in stl_refs:
            filename = ref.split("/")[-1]
            local_path = os.path.join(dest_dir, filename)
            data = self._client.storage.from_(STL_BUCKET).download(ref)
            with open(local_path, "wb") as fh:
                fh.write(data)
            local_paths.append(local_path)
        return local_paths

    def upload_gcode_files(
        self, local_paths: list[str], submission_id: str
    ) -> list[str]:
        """Upload G-code files to Supabase Storage.

        Returns storage refs (paths within the bucket) in the same order.
        """
        refs: list[str] = []
        for lp in local_paths:
            filename = os.path.basename(lp)
            storage_path = f"{submission_id}/{filename}"
            with open(lp, "rb") as fh:
                self._client.storage.from_(GCODE_BUCKET).upload(storage_path, fh)
            refs.append(storage_path)
        return refs

    def create_plate_jobs_and_mark_sliced(
        self,
        submission_id: str,
        plate_job_ids: list[str],
        gcode_refs: list[str],
    ) -> None:
        """Insert Plate Job rows then set submission status to sliced.

        Plate Jobs are inserted first so the submission never enters sliced
        with zero children. A crash between the two writes leaves the submission
        in slicing with children present — reconciliation can detect and fix.
        """
        plate_jobs = [
            {
                "id": pj_id,
                "submission_id": submission_id,
                "sequence_number": i + 1,
                "gcode_file_ref": ref,
                "status": "queued",
            }
            for i, (pj_id, ref) in enumerate(zip(plate_job_ids, gcode_refs))
        ]
        self._client.table("plate_jobs").insert(plate_jobs).execute()
        self._client.table("submissions").update({"status": "sliced"}).eq(
            "id", submission_id
        ).execute()

    # ------------------------------------------------------------------
    # Reconciliation
    # ------------------------------------------------------------------

    def get_printing_plate_jobs(self) -> list[dict]:
        """All Plate Jobs currently in the 'printing' state."""
        return (
            self._client.table("plate_jobs")
            .select("*")
            .eq("status", "printing")
            .execute()
            .data
        )

    def get_printer(self, printer_id: str) -> Optional[dict]:
        result = (
            self._client.table("printers")
            .select("*")
            .eq("id", printer_id)
            .limit(1)
            .execute()
        )
        return result.data[0] if result.data else None

    def mark_job_failed_stranded(self, job_id: str, printer_id: str) -> None:
        """Fail a stranded job and release the printer back to available.

        A stranded job never actually printed, so the bed is empty and the
        printer can accept new work immediately. Two writes in sequence; the
        printer is freed last so it isn't grabbed before the job is failed.
        """
        self._client.table("plate_jobs").update({"status": "failed"}).eq(
            "id", job_id
        ).execute()
        self._client.table("printers").update(
            {"status": "available", "reserved_for_submission_id": None}
        ).eq("id", printer_id).execute()

    def advance_to_awaiting_bed_clear(
        self, job_id: str, submission_id: str, printer_id: str
    ) -> None:
        """Mark the plate job awaiting_bed_clear and the printer reserved.

        Two writes in sequence. If the worker crashes between them the
        inconsistency is repairable: a 'printing' printer with an
        'awaiting_bed_clear' job is safe — no new job will be assigned to a
        non-available printer.
        """
        self._client.table("plate_jobs").update(
            {"status": "awaiting_bed_clear", "awaiting_bed_clear_since": _utcnow()}
        ).eq("id", job_id).execute()

        self._client.table("printers").update(
            {"status": "reserved", "reserved_for_submission_id": submission_id}
        ).eq("id", printer_id).execute()

    # ------------------------------------------------------------------
    # Assignment
    # ------------------------------------------------------------------

    def get_eligible_queued_jobs(self) -> list[dict]:
        """Queued jobs where every lower-sequence sibling is terminal (done/cancelled/failed).

        These are the only jobs safe to assign — assigning out-of-order would
        print plates on the wrong printer or in the wrong order.
        """
        queued = (
            self._client.table("plate_jobs")
            .select("*")
            .eq("status", "queued")
            .order("created_at")
            .execute()
            .data
        )
        eligible = []
        for job in queued:
            if job.get("sequence_number", 1) == 1:
                eligible.append(job)
            else:
                blocking = (
                    self._client.table("plate_jobs")
                    .select("id")
                    .eq("submission_id", job["submission_id"])
                    .lt("sequence_number", job["sequence_number"])
                    .not_.in_("status", ["done", "cancelled", "failed"])
                    .execute()
                    .data
                )
                if not blocking:
                    eligible.append(job)
        return eligible

    def get_available_printers(self, filament_type: str) -> list[dict]:
        return (
            self._client.table("printers")
            .select("*")
            .eq("status", "available")
            .eq("current_filament", filament_type)
            .execute()
            .data
        )

    def get_reserved_printer_for_submission(
        self, submission_id: str
    ) -> Optional[dict]:
        result = (
            self._client.table("printers")
            .select("*")
            .eq("status", "reserved")
            .eq("reserved_for_submission_id", submission_id)
            .limit(1)
            .execute()
        )
        return result.data[0] if result.data else None

    def get_submission(self, submission_id: str) -> Optional[dict]:
        result = (
            self._client.table("submissions")
            .select("*")
            .eq("id", submission_id)
            .limit(1)
            .execute()
        )
        return result.data[0] if result.data else None

    def download_gcode(self, gcode_ref: str) -> bytes:
        """Download a G-code file from Supabase Storage. Returns raw bytes."""
        return self._client.storage.from_(GCODE_BUCKET).download(gcode_ref)

    def mark_job_printing(self, job_id: str, printer_id: str) -> None:
        """Transition a queued job to printing, stamp printing_started_at, and mark the printer busy.

        Order matters: stamp the job first (sets printing_started_at so the
        freshness guard works immediately), then update the printer.
        """
        self._client.table("plate_jobs").update(
            {
                "status": "printing",
                "printing_started_at": _utcnow(),
                "assigned_printer_id": printer_id,
            }
        ).eq("id", job_id).execute()

        self._client.table("printers").update({"status": "printing"}).eq(
            "id", printer_id
        ).execute()

    # ------------------------------------------------------------------
    # 7am overnight sweep
    # ------------------------------------------------------------------

    def get_awaiting_bed_clear_jobs(self) -> list[dict]:
        return (
            self._client.table("plate_jobs")
            .select("*")
            .eq("status", "awaiting_bed_clear")
            .execute()
            .data
        )

    def sweep_complete_overnight_job(
        self, job_id: str, submission_id: str, printer_id: str
    ) -> None:
        """7am sweep: mark job done, cancel queued siblings, release printer.

        Printer status + FK are updated in a single write (atomic per ADR 0002).
        """
        self._client.table("plate_jobs").update({"status": "done"}).eq(
            "id", job_id
        ).execute()
        self._client.table("plate_jobs").update({"status": "cancelled"}).eq(
            "submission_id", submission_id
        ).eq("status", "queued").execute()
        self._client.table("printers").update(
            {"status": "available", "reserved_for_submission_id": None}
        ).eq("id", printer_id).execute()

    # ------------------------------------------------------------------
    # TA cancel (ADR 0006)
    # ------------------------------------------------------------------

    def get_cancelled_jobs_with_assigned_printer(self) -> list[dict]:
        """Cancelled jobs that still have an assigned printer.

        Used to detect mid-print TA cancels: the TA sets a printing job to
        'cancelled' in Supabase; the printer remains in 'printing' state until
        the worker stops OctoPrint and routes it through the bed-clear gate.
        """
        return (
            self._client.table("plate_jobs")
            .select("*")
            .eq("status", "cancelled")
            .not_.is_("assigned_printer_id", "null")
            .execute()
            .data
        )

    def handle_cancelled_mid_print_job(
        self, job_id: str, submission_id: str, printer_id: str
    ) -> None:
        """After OctoPrint is stopped for a TA cancel: cancel siblings and route printer to bed-clear gate.

        The plate job is already 'cancelled' (the TA wrote it directly).
        We only need to cancel queued siblings and put the printer in the
        bed-clear gate — there is physical plastic on the bed (ADR 0006).
        """
        self._client.table("plate_jobs").update({"status": "cancelled"}).eq(
            "submission_id", submission_id
        ).eq("status", "queued").execute()
        self._client.table("printers").update(
            {"status": "reserved", "reserved_for_submission_id": submission_id}
        ).eq("id", printer_id).execute()

    def cancel_queued_plates_for_submission(self, submission_id: str) -> None:
        """Cancel all queued plate jobs for a submission.

        Used for queued-job TA cancels: no OctoPrint action needed, but later
        plates of the same submission must not be assigned (ADR 0006). Idempotent.
        """
        self._client.table("plate_jobs").update({"status": "cancelled"}).eq(
            "submission_id", submission_id
        ).eq("status", "queued").execute()

    def get_submissions_with_queued_and_cancelled_plates(self) -> list[str]:
        """Submission IDs that have both a cancelled plate and still-queued plates.

        Used to catch queued-job TA cancels where the TA cancelled one plate
        but queued siblings still exist and must not print (ADR 0006).
        """
        cancelled = (
            self._client.table("plate_jobs")
            .select("submission_id")
            .eq("status", "cancelled")
            .execute()
            .data
        )
        if not cancelled:
            return []
        sub_ids = list({row["submission_id"] for row in cancelled})
        queued = (
            self._client.table("plate_jobs")
            .select("submission_id")
            .eq("status", "queued")
            .in_("submission_id", sub_ids)
            .execute()
            .data
        )
        return list({row["submission_id"] for row in queued})

    # ------------------------------------------------------------------
    # Heartbeat (written by the poll loop, declared here for co-location)
    # ------------------------------------------------------------------

    def write_heartbeat(self) -> None:
        self._client.table("worker_heartbeat").upsert(
            {"id": "singleton", "last_seen": _utcnow()}
        ).execute()

    def get_heartbeat(self) -> Optional[dict]:
        result = (
            self._client.table("worker_heartbeat")
            .select("*")
            .eq("id", "singleton")
            .limit(1)
            .execute()
        )
        return result.data[0] if result.data else None
