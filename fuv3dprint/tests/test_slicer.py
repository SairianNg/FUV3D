"""Tests for the slicing pipeline — Build Order step 1.

Observable behaviors verified:
  - A submission moves received → slicing on claim.
  - Successful slice creates Plate Jobs and sets submission to sliced.
  - PrusaSlicer failure (non-zero exit) sets slice_failed; no Plate Jobs created.
  - PrusaSlicer success with no G-code output sets slice_failed.
  - tick() returns in well under 1 s while the subprocess is still running.
"""
import os
import time
import uuid
from unittest.mock import MagicMock, patch

import pytest

from fuv3dprint.slicer import Slicer


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _sub(sub_id: str | None = None) -> dict:
    return {"id": sub_id or str(uuid.uuid4()), "stl_file_refs": ["stl/model.stl"]}


def _mock_db(submission: dict | None = None) -> MagicMock:
    db = MagicMock()
    db.claim_received_submission.return_value = submission
    db.download_stl_files.return_value = ["/tmp/model.stl"]
    db.upload_gcode_files.return_value = ["submissions/abc/platejob_x.gcode"]
    return db


def _running_proc() -> MagicMock:
    proc = MagicMock()
    proc.poll.return_value = None
    proc.pid = 9999
    return proc


# ---------------------------------------------------------------------------
# Tests
# ---------------------------------------------------------------------------


class TestClaimBehavior:
    def test_claim_called_each_tick(self):
        db = _mock_db()
        slicer = Slicer()
        slicer.tick(db)
        slicer.tick(db)
        assert db.claim_received_submission.call_count == 2

    def test_no_submission_starts_no_subprocess(self):
        db = _mock_db(submission=None)
        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            Slicer().tick(db)
        mock_popen.assert_not_called()

    def test_received_submission_starts_subprocess(self):
        sub = _sub()
        db = _mock_db(submission=sub)
        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            mock_popen.return_value = _running_proc()
            slicer = Slicer()
            slicer.tick(db)
        mock_popen.assert_called_once()
        assert sub["id"] in slicer._active


class TestSuccessfulSlice:
    def test_creates_plate_jobs_and_marks_sliced(self):
        sub = _sub()
        db = _mock_db(submission=sub)
        db.claim_received_submission.side_effect = [sub, None]

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            proc.returncode = 0
            mock_popen.return_value = proc

            slicer = Slicer()
            slicer.tick(db)  # claim + start

            # Simulate PrusaSlicer writing a G-code file to the tmpdir
            job = slicer._active[sub["id"]]
            gcode_path = os.path.join(job.tmpdir.name, "plate_01.gcode")
            open(gcode_path, "w").close()

            proc.poll.return_value = 0  # subprocess done
            slicer.tick(db)  # detect completion

        db.create_plate_jobs_and_mark_sliced.assert_called_once()
        submission_id_arg, pj_ids_arg, _ = db.create_plate_jobs_and_mark_sliced.call_args[0]
        assert submission_id_arg == sub["id"]
        assert len(pj_ids_arg) == 1

    def test_multi_plate_creates_correct_count(self):
        sub = _sub()
        db = _mock_db(submission=sub)
        db.claim_received_submission.side_effect = [sub, None]
        db.upload_gcode_files.return_value = [
            "submissions/abc/platejob_a.gcode",
            "submissions/abc/platejob_b.gcode",
        ]

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            proc.returncode = 0
            mock_popen.return_value = proc

            slicer = Slicer()
            slicer.tick(db)

            job = slicer._active[sub["id"]]
            for name in ("plate_01.gcode", "plate_02.gcode"):
                open(os.path.join(job.tmpdir.name, name), "w").close()

            proc.poll.return_value = 0
            slicer.tick(db)

        _, pj_ids_arg, _ = db.create_plate_jobs_and_mark_sliced.call_args[0]
        assert len(pj_ids_arg) == 2

    def test_gcode_files_renamed_to_platejob_convention(self):
        """Uploaded filenames must match platejob_<uuid>.gcode (load-bearing for reconciliation)."""
        sub = _sub()
        db = _mock_db(submission=sub)
        db.claim_received_submission.side_effect = [sub, None]
        captured_paths: list[str] = []
        db.upload_gcode_files.side_effect = lambda paths, _: (
            captured_paths.extend(paths) or ["ref"]
        )

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            proc.returncode = 0
            mock_popen.return_value = proc

            slicer = Slicer()
            slicer.tick(db)

            job = slicer._active[sub["id"]]
            open(os.path.join(job.tmpdir.name, "output.gcode"), "w").close()

            proc.poll.return_value = 0
            slicer.tick(db)

        assert len(captured_paths) == 1
        assert os.path.basename(captured_paths[0]).startswith("platejob_")
        assert captured_paths[0].endswith(".gcode")

    def test_submission_not_in_active_after_completion(self):
        sub = _sub()
        db = _mock_db(submission=sub)
        db.claim_received_submission.side_effect = [sub, None]

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            proc.returncode = 0
            mock_popen.return_value = proc

            slicer = Slicer()
            slicer.tick(db)

            job = slicer._active[sub["id"]]
            open(os.path.join(job.tmpdir.name, "plate.gcode"), "w").close()
            proc.poll.return_value = 0
            slicer.tick(db)

        assert sub["id"] not in slicer._active


class TestSliceFailure:
    def test_nonzero_exit_sets_slice_failed(self):
        sub = _sub()
        db = _mock_db(submission=sub)
        db.claim_received_submission.side_effect = [sub, None]

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            proc.returncode = 1
            proc.stderr.read.return_value = b"error: non-manifold geometry"
            mock_popen.return_value = proc

            slicer = Slicer()
            slicer.tick(db)
            proc.poll.return_value = 1
            slicer.tick(db)

        db.set_submission_slice_failed.assert_called_once_with(sub["id"])
        db.create_plate_jobs_and_mark_sliced.assert_not_called()

    def test_zero_exit_no_gcode_sets_slice_failed(self):
        """PrusaSlicer succeeds but writes nothing — treat as failure."""
        sub = _sub()
        db = _mock_db(submission=sub)
        db.claim_received_submission.side_effect = [sub, None]

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            proc.returncode = 0
            mock_popen.return_value = proc

            slicer = Slicer()
            slicer.tick(db)
            proc.poll.return_value = 0
            slicer.tick(db)

        db.set_submission_slice_failed.assert_called_once_with(sub["id"])
        db.create_plate_jobs_and_mark_sliced.assert_not_called()

    def test_stl_download_failure_sets_slice_failed(self):
        sub = _sub()
        db = _mock_db(submission=sub)
        db.download_stl_files.side_effect = RuntimeError("storage error")

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            Slicer().tick(db)
        mock_popen.assert_not_called()
        db.set_submission_slice_failed.assert_called_once_with(sub["id"])


class TestNonBlocking:
    def test_tick_returns_immediately_while_subprocess_runs(self):
        """tick() must not wait for PrusaSlicer to finish."""
        sub = _sub()
        db = _mock_db(submission=sub)

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            mock_popen.return_value = proc

            slicer = Slicer()

            t0 = time.monotonic()
            slicer.tick(db)
            first_tick_elapsed = time.monotonic() - t0

            t1 = time.monotonic()
            slicer.tick(db)  # subsequent tick while subprocess still running
            second_tick_elapsed = time.monotonic() - t1

        assert first_tick_elapsed < 1.0, "First tick blocked"
        assert second_tick_elapsed < 1.0, "Subsequent tick blocked"
        assert sub["id"] in slicer._active

    def test_multiple_ticks_do_not_advance_state_while_running(self):
        sub = _sub()
        db = _mock_db(submission=sub)

        with patch("fuv3dprint.slicer.subprocess.Popen") as mock_popen:
            proc = _running_proc()
            mock_popen.return_value = proc

            slicer = Slicer()
            for _ in range(5):
                slicer.tick(db)

        db.set_submission_slice_failed.assert_not_called()
        db.create_plate_jobs_and_mark_sliced.assert_not_called()
