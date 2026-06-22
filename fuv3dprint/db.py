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
    # Heartbeat (written by the poll loop, declared here for co-location)
    # ------------------------------------------------------------------

    def write_heartbeat(self) -> None:
        self._client.table("worker_heartbeat").upsert(
            {"id": "singleton", "last_seen": _utcnow()}
        ).execute()
