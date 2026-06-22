"""Tests for the poll loop healthy path — Build Order step 2.

Observable behaviors verified:
  - A queued job with all earlier siblings done gets assigned and starts printing.
  - A finished print (OctoPrint idle + filename match at 100%) moves to awaiting_bed_clear.
  - No new job starts outside 7am–11pm.
  - A print already running (OctoPrint reporting Printing + filename match) is not touched.
  - State comes from polling OctoPrint (OctoPrint client is called, no other signal).
  - Loop order: reconcile runs before assign each cycle.
"""
import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, call, patch

import pytest

from fuv3dprint.assigner import assign_queued_jobs, within_operating_hours
from fuv3dprint.octoprint_client import JobState
from fuv3dprint.reconciler import reconcile_printing_jobs
from fuv3dprint.worker import _one_cycle


# ---------------------------------------------------------------------------
# Test fixtures / helpers
# ---------------------------------------------------------------------------


def _job(
    job_id: str | None = None,
    status: str = "printing",
    sequence_number: int = 1,
    submission_id: str | None = None,
    printer_id: str | None = None,
    started_ago_secs: int = 120,
) -> dict:
    jid = job_id or str(uuid.uuid4())
    started_at = (
        datetime.now(timezone.utc) - timedelta(seconds=started_ago_secs)
    ).isoformat()
    return {
        "id": jid,
        "submission_id": submission_id or str(uuid.uuid4()),
        "sequence_number": sequence_number,
        "assigned_printer_id": printer_id or str(uuid.uuid4()),
        "gcode_file_ref": f"submissions/abc/platejob_{jid}.gcode",
        "status": status,
        "printing_started_at": started_at if status == "printing" else None,
    }


def _printer(printer_id: str | None = None, status: str = "available") -> dict:
    return {
        "id": printer_id or str(uuid.uuid4()),
        "status": status,
        "current_filament": "PLA",
        "reserved_for_submission_id": None,
        "octoprint_url": "http://printer1.local:5000",
        "octoprint_api_key": "test-key",
    }


def _mock_db() -> MagicMock:
    db = MagicMock()
    db.get_printing_plate_jobs.return_value = []
    db.get_eligible_queued_jobs.return_value = []
    db.download_gcode.return_value = b"G-code content"
    return db


def _job_state(
    state: str = "Operational", filename: str | None = None, completion: float | None = 100.0
) -> JobState:
    return JobState(printer_state=state, filename=filename, completion=completion)


# ---------------------------------------------------------------------------
# Reconciler — healthy path
# ---------------------------------------------------------------------------


class TestReconcilerHealthyPath:
    def test_printing_with_filename_match_leaves_job_alone(self):
        job = _job()
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Printing", filename=f"platejob_{job['id']}.gcode", completion=45.0
        )

        reconcile_printing_jobs(db, octoprint)

        db.advance_to_awaiting_bed_clear.assert_not_called()

    def test_completed_match_advances_to_awaiting_bed_clear(self):
        job = _job()
        printer = _printer(printer_id=job["assigned_printer_id"])
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational",
            filename=f"platejob_{job['id']}.gcode",
            completion=100.0,
        )

        reconcile_printing_jobs(db, octoprint)

        db.advance_to_awaiting_bed_clear.assert_called_once_with(
            job["id"], job["submission_id"], printer["id"]
        )

    def test_fresh_job_is_skipped(self):
        """Job started only seconds ago must not be judged this cycle."""
        job = _job(started_ago_secs=5)  # only 5 seconds old
        printer = _printer(printer_id=job["assigned_printer_id"])
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational", filename=f"platejob_{job['id']}.gcode", completion=100.0
        )

        reconcile_printing_jobs(db, octoprint)

        # OctoPrint was not even queried for a too-fresh job
        octoprint.get_job_state.assert_not_called()
        db.advance_to_awaiting_bed_clear.assert_not_called()

    def test_octoprint_unreachable_skips_job(self):
        job = _job()
        printer = _printer(printer_id=job["assigned_printer_id"])
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.side_effect = ConnectionError("timeout")

        reconcile_printing_jobs(db, octoprint)  # must not raise

        db.advance_to_awaiting_bed_clear.assert_not_called()

    def test_octoprint_polled_not_pushed(self):
        """Verify state is learned by polling OctoPrint, not by any other signal."""
        job = _job()
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Printing", filename=f"platejob_{job['id']}.gcode"
        )

        reconcile_printing_jobs(db, octoprint)

        octoprint.get_job_state.assert_called_once()


# ---------------------------------------------------------------------------
# Assigner
# ---------------------------------------------------------------------------


class TestAssigner:
    def test_eligible_job_gets_assigned_and_printed(self):
        sub_id = str(uuid.uuid4())
        job = _job(status="queued", sequence_number=1, submission_id=sub_id)
        printer = _printer()
        db = _mock_db()
        db.get_eligible_queued_jobs.return_value = [job]
        db.get_submission.return_value = {"id": sub_id, "filament_type": "PLA"}
        db.get_available_printers.return_value = [printer]
        db.download_gcode.return_value = b"G28\nG1 Z0.2\n"

        octoprint = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=14):
            assign_queued_jobs(db, octoprint)

        octoprint.upload_and_print.assert_called_once()
        upload_args = octoprint.upload_and_print.call_args[0]
        assert upload_args[0] == printer["octoprint_url"]
        assert upload_args[2] == b"G28\nG1 Z0.2\n"
        assert upload_args[3] == f"platejob_{job['id']}.gcode"

        db.mark_job_printing.assert_called_once_with(job["id"], printer["id"])

    def test_no_assignment_before_operating_hours(self):
        db = _mock_db()
        db.get_eligible_queued_jobs.return_value = [_job(status="queued")]
        octoprint = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=6):  # 6am
            assign_queued_jobs(db, octoprint)

        db.get_eligible_queued_jobs.assert_not_called()
        octoprint.upload_and_print.assert_not_called()

    def test_no_assignment_after_operating_hours(self):
        db = _mock_db()
        octoprint = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=23):  # 11pm
            assign_queued_jobs(db, octoprint)

        octoprint.upload_and_print.assert_not_called()

    def test_no_available_printer_skips_job(self):
        sub_id = str(uuid.uuid4())
        job = _job(status="queued", submission_id=sub_id)
        db = _mock_db()
        db.get_eligible_queued_jobs.return_value = [job]
        db.get_submission.return_value = {"id": sub_id, "filament_type": "PLA"}
        db.get_available_printers.return_value = []
        octoprint = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            assign_queued_jobs(db, octoprint)

        octoprint.upload_and_print.assert_not_called()
        db.mark_job_printing.assert_not_called()

    def test_subsequent_plate_uses_reserved_printer(self):
        sub_id = str(uuid.uuid4())
        reserved_printer = _printer(status="reserved")
        reserved_printer["reserved_for_submission_id"] = sub_id

        job = _job(status="queued", sequence_number=2, submission_id=sub_id)
        db = _mock_db()
        db.get_eligible_queued_jobs.return_value = [job]
        db.get_submission.return_value = {"id": sub_id, "filament_type": "PLA"}
        db.get_reserved_printer_for_submission.return_value = reserved_printer

        octoprint = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            assign_queued_jobs(db, octoprint)

        db.get_reserved_printer_for_submission.assert_called_once_with(sub_id)
        db.get_available_printers.assert_not_called()
        db.mark_job_printing.assert_called_once_with(job["id"], reserved_printer["id"])

    def test_octoprint_failure_does_not_mark_printing(self):
        sub_id = str(uuid.uuid4())
        job = _job(status="queued", submission_id=sub_id)
        db = _mock_db()
        db.get_eligible_queued_jobs.return_value = [job]
        db.get_submission.return_value = {"id": sub_id, "filament_type": "PLA"}
        db.get_available_printers.return_value = [_printer()]

        octoprint = MagicMock()
        octoprint.upload_and_print.side_effect = ConnectionError("OctoPrint down")

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            assign_queued_jobs(db, octoprint)

        db.mark_job_printing.assert_not_called()


# ---------------------------------------------------------------------------
# Operating hours
# ---------------------------------------------------------------------------


class TestOperatingHours:
    @pytest.mark.parametrize("hour", [7, 10, 14, 22])
    def test_within_hours(self, hour):
        with patch("fuv3dprint.assigner._current_hour", return_value=hour):
            assert within_operating_hours() is True

    @pytest.mark.parametrize("hour", [0, 3, 6, 23])
    def test_outside_hours(self, hour):
        with patch("fuv3dprint.assigner._current_hour", return_value=hour):
            assert within_operating_hours() is False


# ---------------------------------------------------------------------------
# Running print is never cut off
# ---------------------------------------------------------------------------


class TestRunningPrintNotInterrupted:
    def test_printing_job_not_changed_during_healthy_cycle(self):
        """A job OctoPrint reports as actively printing must survive a full cycle unchanged."""
        job = _job()
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")

        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Printing",
            filename=f"platejob_{job['id']}.gcode",
            completion=60.0,
        )

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            _one_cycle(db, MagicMock(), octoprint)

        db.advance_to_awaiting_bed_clear.assert_not_called()
        db.mark_job_printing.assert_not_called()
        octoprint.cancel_print.assert_not_called()


# ---------------------------------------------------------------------------
# Poll loop ordering
# ---------------------------------------------------------------------------


class TestPollLoopOrdering:
    def test_reconcile_runs_before_assign(self):
        """Reconciliation must complete before any assignment in the same cycle."""
        call_order: list[str] = []

        db = _mock_db()
        db.get_printing_plate_jobs.side_effect = lambda: call_order.append("reconcile") or []
        db.get_eligible_queued_jobs.side_effect = lambda: call_order.append("assign") or []

        octoprint = MagicMock()
        slicer = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            _one_cycle(db, slicer, octoprint)

        assert call_order.index("reconcile") < call_order.index("assign")

    def test_heartbeat_written_each_cycle(self):
        db = _mock_db()
        octoprint = MagicMock()
        slicer = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            _one_cycle(db, slicer, octoprint)

        db.write_heartbeat.assert_called_once()
