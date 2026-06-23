"""Tests for the poll loop healthy path and crash recovery — Build Order steps 2, 3, 4, 5, 6.

Step 2 behaviors:
  - A queued job with all earlier siblings done gets assigned and starts printing.
  - A finished print (OctoPrint idle + filename match at 100%) moves to awaiting_bed_clear.
  - No new job starts outside 7am–11pm.
  - A print already running (OctoPrint reporting Printing + filename match) is not touched.
  - State comes from polling OctoPrint; no other signal.
  - Loop order: reconcile runs before assign each cycle.

Step 3 behaviors:
  - A stranded job (OctoPrint idle, no filename match, past freshness) → failed + Discord alert.
  - A stranded job with wrong filename → failed + Discord alert.
  - A print interrupted mid-way (matching filename, <100%) → failed + Discord alert.
  - A job only seconds old is never stranded this cycle (freshness skip).
  - A null printing_started_at is treated as old enough to judge.

Step 5 behaviors:
  - Overnight awaiting_bed_clear job → done; queued siblings → cancelled;
    printer → available with reserved_for_submission_id nulled; Discord alert fired.
  - Sweep only runs once per calendar day (subsequent cycles skip it).
  - On restart spanning 7am: reconcile runs first; still-running print + its siblings
    are untouched by the sweep (sweep only acts on awaiting_bed_clear jobs).

Step 6 behaviors:
  - TA sets a mid-print job to 'cancelled' in Supabase → worker stops OctoPrint,
    printer enters bed-clear gate (reserved), queued siblings cancelled, Discord fires.
  - If OctoPrint is unreachable when cancelling, skip this cycle (retry next tick).
  - A cancel that was already handled (printer no longer printing) is not reprocessed.
  - reconcile_cancelled_printing_jobs is called in every poll cycle.
"""
import uuid
from datetime import date, datetime, timezone, timedelta
from unittest.mock import MagicMock, call, patch

import pytest

from fuv3dprint.assigner import assign_queued_jobs, within_operating_hours
from fuv3dprint.canceller import cancel_siblings_of_queued_cancels
from fuv3dprint.octoprint_client import JobState
from fuv3dprint.reconciler import reconcile_cancelled_printing_jobs, reconcile_printing_jobs
from fuv3dprint.sweeper import sweep_overnight_if_needed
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
    db.get_awaiting_bed_clear_jobs.return_value = []
    db.get_cancelled_jobs_with_assigned_printer.return_value = []
    db.get_submissions_with_queued_and_cancelled_plates.return_value = []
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


# ---------------------------------------------------------------------------
# Step 3: Crash recovery — stranded jobs
# ---------------------------------------------------------------------------


class TestStrandedJobDetection:
    def _setup_job_and_printer(self, started_ago_secs: int = 120):
        job = _job(started_ago_secs=started_ago_secs)
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer
        return job, printer, db

    def test_stranded_job_set_failed_and_discord_alert_fires(self):
        """OctoPrint idle, no filename match, job past freshness → failed + alert."""
        job, printer, db = self._setup_job_and_printer()
        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational", filename=None, completion=None
        )

        with patch("fuv3dprint.reconciler.discord_alerts") as mock_discord:
            reconcile_printing_jobs(db, octoprint)

        db.mark_job_failed_stranded.assert_called_once_with(job["id"], printer["id"])
        mock_discord.post.assert_called_once()
        alert_text = mock_discord.post.call_args[0][0]
        assert "auto-failed" in alert_text.lower() or "stranded" in alert_text.lower()

    def test_stranded_job_with_wrong_filename_set_failed(self):
        """OctoPrint ran a different job on this printer — our job never started."""
        job, printer, db = self._setup_job_and_printer()
        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational",
            filename="manual_upload.gcode",  # not our platejob_ file
            completion=100.0,
        )

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_printing_jobs(db, octoprint)

        db.mark_job_failed_stranded.assert_called_once_with(job["id"], printer["id"])

    def test_interrupted_print_set_failed(self):
        """Our filename but <100% completion → print was stopped mid-way."""
        job, printer, db = self._setup_job_and_printer()
        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational",
            filename=f"platejob_{job['id']}.gcode",
            completion=47.0,  # never reached 100%
        )

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_printing_jobs(db, octoprint)

        db.mark_job_failed_stranded.assert_called_once_with(job["id"], printer["id"])
        db.advance_to_awaiting_bed_clear.assert_not_called()

    def test_fresh_job_not_stranded(self):
        """Job only seconds old must not be stranded even if OctoPrint shows idle."""
        job, printer, db = self._setup_job_and_printer(started_ago_secs=5)
        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational", filename=None, completion=None
        )

        with patch("fuv3dprint.reconciler.discord_alerts") as mock_discord:
            reconcile_printing_jobs(db, octoprint)

        db.mark_job_failed_stranded.assert_not_called()
        octoprint.get_job_state.assert_not_called()
        mock_discord.post.assert_not_called()

    def test_null_printing_started_at_is_judged_not_skipped(self):
        """A job with no printing_started_at timestamp is old enough to judge."""
        job = _job(started_ago_secs=0)
        job["printing_started_at"] = None  # stamp was never written (crashed before stamp)
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational", filename=None, completion=None
        )

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_printing_jobs(db, octoprint)

        # Should be judged (not skipped) and stranded
        db.mark_job_failed_stranded.assert_called_once()

    def test_stranded_job_never_advances_to_awaiting_bed_clear(self):
        job, printer, db = self._setup_job_and_printer()
        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational", filename=None, completion=None
        )

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_printing_jobs(db, octoprint)

        db.advance_to_awaiting_bed_clear.assert_not_called()

    def test_paused_state_not_stranded_yet(self):
        """A Paused printer is not yet handled — skip this cycle."""
        job, printer, db = self._setup_job_and_printer()
        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Paused",
            filename=f"platejob_{job['id']}.gcode",
            completion=30.0,
        )

        with patch("fuv3dprint.reconciler.discord_alerts") as mock_discord:
            reconcile_printing_jobs(db, octoprint)

        db.mark_job_failed_stranded.assert_not_called()
        mock_discord.post.assert_not_called()


# ---------------------------------------------------------------------------
# Step 4: Crash recovery — finished while worker was dead
#
# The implementation (is_operational + filename match + 100% → awaiting_bed_clear)
# was written in step 2 and is the SAME branch that fires both for a live
# completion and for a "finished while the worker was dead" restart scenario.
# These tests explicitly verify:
#   (a) the recovered-completion path advances correctly on restart, and
#   (b) both crash moments start with identical Supabase state and are
#       correctly told apart purely by OctoPrint's last-job filename.
# ---------------------------------------------------------------------------


class TestRecoveredCompletion:
    """Crash Moment 2: print finished while worker was dead (ADR 0007)."""

    def _printing_job_on_restart(self) -> tuple[dict, dict]:
        """A job the worker finds in 'printing' after restarting.

        Both crash moments produce this identical Supabase state.
        The only thing that tells them apart is OctoPrint's last-job report.
        """
        job = _job(started_ago_secs=600)  # was printing for 10 min before crash
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")
        return job, printer

    def test_completed_while_dead_advances_to_awaiting_bed_clear(self):
        """OctoPrint idle + filename matches at 100% → awaiting_bed_clear, not failed."""
        job, printer = self._printing_job_on_restart()
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational",
            filename=f"platejob_{job['id']}.gcode",
            completion=100.0,
        )

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_printing_jobs(db, octoprint)

        db.advance_to_awaiting_bed_clear.assert_called_once_with(
            job["id"], job["submission_id"], printer["id"]
        )
        db.mark_job_failed_stranded.assert_not_called()

    def test_strand_and_recovery_told_apart_by_filename_match(self):
        """Same Supabase state, same OctoPrint printer-state — only filename differs."""
        job, printer = self._printing_job_on_restart()
        db_strand = _mock_db()
        db_strand.get_printing_plate_jobs.return_value = [job]
        db_strand.get_printer.return_value = printer

        db_recovered = _mock_db()
        db_recovered.get_printing_plate_jobs.return_value = [job]
        db_recovered.get_printer.return_value = printer

        octoprint_strand = MagicMock()
        octoprint_strand.get_job_state.return_value = _job_state(
            state="Operational",
            filename="some_other_job.gcode",  # doesn't match → strand
            completion=100.0,
        )

        octoprint_recovered = MagicMock()
        octoprint_recovered.get_job_state.return_value = _job_state(
            state="Operational",
            filename=f"platejob_{job['id']}.gcode",  # matches → recovered
            completion=100.0,
        )

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_printing_jobs(db_strand, octoprint_strand)
            reconcile_printing_jobs(db_recovered, octoprint_recovered)

        # Strand: job failed, no advance
        db_strand.mark_job_failed_stranded.assert_called_once_with(job["id"], printer["id"])
        db_strand.advance_to_awaiting_bed_clear.assert_not_called()

        # Recovery: job advances, not failed
        db_recovered.advance_to_awaiting_bed_clear.assert_called_once_with(
            job["id"], job["submission_id"], printer["id"]
        )
        db_recovered.mark_job_failed_stranded.assert_not_called()

    def test_recovery_does_not_fire_discord_alert(self):
        """A genuine completion (Moment 2) must not trigger a strand alert."""
        job, printer = self._printing_job_on_restart()
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational",
            filename=f"platejob_{job['id']}.gcode",
            completion=100.0,
        )

        with patch("fuv3dprint.reconciler.discord_alerts") as mock_discord:
            reconcile_printing_jobs(db, octoprint)

        mock_discord.post.assert_not_called()

    def test_fresh_recovered_job_is_skipped_this_cycle(self):
        """Even a real completion must wait past the freshness window before advancing."""
        job = _job(started_ago_secs=10)  # only 10 seconds old
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")
        db = _mock_db()
        db.get_printing_plate_jobs.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.get_job_state.return_value = _job_state(
            state="Operational",
            filename=f"platejob_{job['id']}.gcode",
            completion=100.0,
        )

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_printing_jobs(db, octoprint)

        db.advance_to_awaiting_bed_clear.assert_not_called()
        db.mark_job_failed_stranded.assert_not_called()


# ---------------------------------------------------------------------------
# Step 5: 7am overnight sweep + startup ordering
# ---------------------------------------------------------------------------


class TestOvernightSweep:
    """Overnight bed-clear auto-release + startup ordering (ADR 0001)."""

    _TODAY = date(2026, 6, 23)

    def _awaiting_job(self, submission_id: str | None = None) -> dict:
        job = _job(status="awaiting_bed_clear", submission_id=submission_id)
        job["printing_started_at"] = None
        return job

    def test_overnight_job_swept_to_done_siblings_cancelled_printer_released(self):
        """awaiting_bed_clear job at 7am → sweep_complete_overnight_job called, Discord fires."""
        sub_id = str(uuid.uuid4())
        job = self._awaiting_job(submission_id=sub_id)
        db = _mock_db()
        db.get_awaiting_bed_clear_jobs.return_value = [job]

        with patch("fuv3dprint.sweeper.discord_alerts") as mock_discord, \
             patch("fuv3dprint.sweeper._current_hour", return_value=7), \
             patch("fuv3dprint.sweeper._today", return_value=self._TODAY):
            sweep_overnight_if_needed(db, last_sweep_date=None)

        db.sweep_complete_overnight_job.assert_called_once_with(
            job["id"], sub_id, job["assigned_printer_id"]
        )
        mock_discord.post.assert_called_once()
        msg = mock_discord.post.call_args[0][0]
        assert any(word in msg.lower() for word in ("clear", "sweep", "bed"))

    def test_sweep_only_runs_once_per_calendar_day(self):
        """A second cycle on the same calendar day must not re-run the sweep."""
        db = _mock_db()
        db.get_awaiting_bed_clear_jobs.return_value = []

        with patch("fuv3dprint.sweeper._current_hour", return_value=10), \
             patch("fuv3dprint.sweeper._today", return_value=self._TODAY):
            result = sweep_overnight_if_needed(db, last_sweep_date=None)
            sweep_overnight_if_needed(db, last_sweep_date=result)

        assert db.get_awaiting_bed_clear_jobs.call_count == 1

    def test_sweep_does_not_run_before_7am(self):
        """At 6am the sweep is skipped entirely."""
        db = _mock_db()

        with patch("fuv3dprint.sweeper._current_hour", return_value=6):
            sweep_overnight_if_needed(db, last_sweep_date=None)

        db.get_awaiting_bed_clear_jobs.assert_not_called()
        db.sweep_complete_overnight_job.assert_not_called()

    def test_sweep_does_not_touch_printing_jobs(self):
        """Sweep queries only awaiting_bed_clear; a still-running print is unaffected."""
        db = _mock_db()
        db.get_awaiting_bed_clear_jobs.return_value = []

        with patch("fuv3dprint.sweeper.discord_alerts"), \
             patch("fuv3dprint.sweeper._current_hour", return_value=7), \
             patch("fuv3dprint.sweeper._today", return_value=self._TODAY):
            sweep_overnight_if_needed(db, last_sweep_date=None)

        db.sweep_complete_overnight_job.assert_not_called()

    def test_reconcile_runs_before_sweep_in_poll_loop(self):
        """In _one_cycle, reconciliation finishes before the sweep acts (ADR 0001 ordering)."""
        call_order: list[str] = []

        db = _mock_db()
        db.get_printing_plate_jobs.side_effect = lambda: call_order.append("reconcile") or []
        db.get_awaiting_bed_clear_jobs.side_effect = lambda: call_order.append("sweep") or []

        octoprint = MagicMock()
        slicer = MagicMock()

        with patch("fuv3dprint.sweeper._current_hour", return_value=7), \
             patch("fuv3dprint.sweeper._today", return_value=self._TODAY), \
             patch("fuv3dprint.sweeper.discord_alerts"), \
             patch("fuv3dprint.assigner._current_hour", return_value=10):
            _one_cycle(db, slicer, octoprint, last_sweep_date=None)

        assert "reconcile" in call_order and "sweep" in call_order
        assert call_order.index("reconcile") < call_order.index("sweep")


# ---------------------------------------------------------------------------
# Step 6: TA cancel + cancelled status
# ---------------------------------------------------------------------------


class TestTACancelFlow:
    """TA cancel flow: TA writes 'cancelled' to a printing job in Supabase (ADR 0006)."""

    def _cancelled_printing_job(
        self, submission_id: str | None = None, printer_id: str | None = None
    ) -> dict:
        jid = str(uuid.uuid4())
        return {
            "id": jid,
            "submission_id": submission_id or str(uuid.uuid4()),
            "assigned_printer_id": printer_id or str(uuid.uuid4()),
            "sequence_number": 1,
            "gcode_file_ref": f"submissions/abc/platejob_{jid}.gcode",
            "status": "cancelled",
            "printing_started_at": (
                datetime.now(timezone.utc) - timedelta(minutes=5)
            ).isoformat(),
        }

    def test_mid_print_cancel_stops_octoprint_routes_printer_to_bed_clear_and_alerts(self):
        """Mid-print TA cancel → OctoPrint stopped, printer in bed-clear gate, Discord fires."""
        job = self._cancelled_printing_job()
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")

        db = _mock_db()
        db.get_cancelled_jobs_with_assigned_printer.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()

        with patch("fuv3dprint.reconciler.discord_alerts") as mock_discord:
            reconcile_cancelled_printing_jobs(db, octoprint)

        octoprint.cancel_print.assert_called_once_with(
            printer["octoprint_url"], printer["octoprint_api_key"]
        )
        db.handle_cancelled_mid_print_job.assert_called_once_with(
            job["id"], job["submission_id"], printer["id"]
        )
        mock_discord.post.assert_called_once()

    def test_already_handled_cancel_not_reprocessed(self):
        """If printer is no longer in 'printing' state, the cancel was already handled."""
        job = self._cancelled_printing_job()
        printer = _printer(printer_id=job["assigned_printer_id"], status="reserved")

        db = _mock_db()
        db.get_cancelled_jobs_with_assigned_printer.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()

        reconcile_cancelled_printing_jobs(db, octoprint)

        octoprint.cancel_print.assert_not_called()
        db.handle_cancelled_mid_print_job.assert_not_called()

    def test_octoprint_unreachable_during_cancel_skips_this_cycle(self):
        """If OctoPrint is unreachable when stopping the print, skip until next cycle."""
        job = self._cancelled_printing_job()
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")

        db = _mock_db()
        db.get_cancelled_jobs_with_assigned_printer.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()
        octoprint.cancel_print.side_effect = ConnectionError("OctoPrint down")

        reconcile_cancelled_printing_jobs(db, octoprint)

        db.handle_cancelled_mid_print_job.assert_not_called()

    def test_no_cancelled_jobs_with_printer_does_nothing(self):
        """No cancelled jobs with assigned printers → no OctoPrint or DB calls."""
        db = _mock_db()
        db.get_cancelled_jobs_with_assigned_printer.return_value = []

        octoprint = MagicMock()

        reconcile_cancelled_printing_jobs(db, octoprint)

        octoprint.cancel_print.assert_not_called()
        db.handle_cancelled_mid_print_job.assert_not_called()

    def test_mid_print_cancel_cancels_queued_siblings(self):
        """handle_cancelled_mid_print_job is called, which is responsible for sibling cancellation."""
        sub_id = str(uuid.uuid4())
        job = self._cancelled_printing_job(submission_id=sub_id)
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")

        db = _mock_db()
        db.get_cancelled_jobs_with_assigned_printer.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()

        with patch("fuv3dprint.reconciler.discord_alerts"):
            reconcile_cancelled_printing_jobs(db, octoprint)

        db.handle_cancelled_mid_print_job.assert_called_once_with(
            job["id"], sub_id, printer["id"]
        )

    def test_cancel_reconciliation_wired_into_poll_cycle(self):
        """reconcile_cancelled_printing_jobs is called every poll cycle (Step 6 integration)."""
        db = _mock_db()
        octoprint = MagicMock()
        slicer = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            _one_cycle(db, slicer, octoprint)

        db.get_cancelled_jobs_with_assigned_printer.assert_called_once()

    def test_discord_alert_says_cancelled_not_failed(self):
        """The Discord alert for a mid-print cancel uses 'cancelled', never 'failed'."""
        job = self._cancelled_printing_job()
        printer = _printer(printer_id=job["assigned_printer_id"], status="printing")

        db = _mock_db()
        db.get_cancelled_jobs_with_assigned_printer.return_value = [job]
        db.get_printer.return_value = printer

        octoprint = MagicMock()

        with patch("fuv3dprint.reconciler.discord_alerts") as mock_discord:
            reconcile_cancelled_printing_jobs(db, octoprint)

        alert_text = mock_discord.post.call_args[0][0].lower()
        assert "cancel" in alert_text
        assert "failed" not in alert_text


# ---------------------------------------------------------------------------
# Step 6 (cont.): queued-job TA cancel — sibling cleanup
# ---------------------------------------------------------------------------


class TestQueuedJobCancelSiblingCleanup:
    """TA cancels a queued (not printing) plate — siblings must also be cancelled."""

    def test_queued_siblings_cancelled_when_submission_has_cancelled_plate(self):
        """get_submissions_with_queued_and_cancelled_plates returns a sub → siblings cancelled."""
        sub_id = str(uuid.uuid4())
        db = _mock_db()
        db.get_submissions_with_queued_and_cancelled_plates.return_value = [sub_id]

        cancel_siblings_of_queued_cancels(db)

        db.cancel_queued_plates_for_submission.assert_called_once_with(sub_id)

    def test_no_action_when_no_mixed_submissions(self):
        """No submissions with both cancelled and queued plates → no DB writes."""
        db = _mock_db()
        db.get_submissions_with_queued_and_cancelled_plates.return_value = []

        cancel_siblings_of_queued_cancels(db)

        db.cancel_queued_plates_for_submission.assert_not_called()

    def test_multiple_submissions_each_get_siblings_cancelled(self):
        """Two independent submissions with cancelled plates → both get siblings cancelled."""
        sub_a = str(uuid.uuid4())
        sub_b = str(uuid.uuid4())
        db = _mock_db()
        db.get_submissions_with_queued_and_cancelled_plates.return_value = [sub_a, sub_b]

        cancel_siblings_of_queued_cancels(db)

        assert db.cancel_queued_plates_for_submission.call_count == 2

    def test_sibling_cleanup_wired_into_poll_cycle(self):
        """cancel_siblings_of_queued_cancels runs every poll cycle (integration)."""
        db = _mock_db()
        octoprint = MagicMock()
        slicer = MagicMock()

        with patch("fuv3dprint.assigner._current_hour", return_value=10):
            _one_cycle(db, slicer, octoprint)

        db.get_submissions_with_queued_and_cancelled_plates.assert_called_once()

    def test_queued_cancel_does_not_call_octoprint(self):
        """Sibling cleanup for a queued-job cancel must never touch OctoPrint."""
        sub_id = str(uuid.uuid4())
        db = _mock_db()
        db.get_submissions_with_queued_and_cancelled_plates.return_value = [sub_id]

        octoprint = MagicMock()
        cancel_siblings_of_queued_cancels(db)

        octoprint.cancel_print.assert_not_called()
