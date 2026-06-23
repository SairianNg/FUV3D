"""Tests for worker health monitoring — Build Order step 7.

Observable behaviors verified:
  Heartbeat staleness:
  - A stale heartbeat (last_seen > HEARTBEAT_STALE_SECS ago) fires a Discord alert.
  - A fresh heartbeat fires no Discord alert.
  - A missing heartbeat row fires a Discord alert.

  Slice duration warning:
  - A slice running longer than SLICE_DURATION_WARNING_SECS fires a Discord warning
    naming the submission.
  - A slice within the threshold fires no Discord warning.
  - The duration warning fires at most once per submission (no repeat noise).
"""
import uuid
from datetime import datetime, timezone, timedelta
from unittest.mock import MagicMock, patch

import pytest

from fuv3dprint.health import check_heartbeat
from fuv3dprint.slicer import Slicer, _SliceJob


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _make_db(last_seen_secs_ago: int | None) -> MagicMock:
    """Return a mock DB whose get_heartbeat() returns a row with the given age."""
    db = MagicMock()
    if last_seen_secs_ago is None:
        db.get_heartbeat.return_value = None
    else:
        ts = (datetime.now(timezone.utc) - timedelta(seconds=last_seen_secs_ago)).isoformat()
        db.get_heartbeat.return_value = {"id": "singleton", "last_seen": ts}
    return db


def _running_proc() -> MagicMock:
    proc = MagicMock()
    proc.poll.return_value = None
    proc.pid = 9999
    return proc


def _slicer_with_old_job(sub_id: str, started_ago_secs: int) -> Slicer:
    """Return a Slicer with one active job that started N seconds ago."""
    slicer = Slicer()
    proc = _running_proc()
    tmpdir = MagicMock()
    started_at = datetime.now(timezone.utc) - timedelta(seconds=started_ago_secs)
    job = _SliceJob(
        submission_id=sub_id,
        proc=proc,
        tmpdir=tmpdir,
        started_at=started_at,
    )
    slicer._active[sub_id] = job
    return slicer


# ---------------------------------------------------------------------------
# Heartbeat staleness tests
# ---------------------------------------------------------------------------


class TestHeartbeatStaleness:
    def test_stale_heartbeat_fires_discord(self):
        db = _make_db(last_seen_secs_ago=300)  # 5 minutes ago, threshold is 120s
        with patch("fuv3dprint.health.discord_alerts.post") as mock_post:
            check_heartbeat(db)
        mock_post.assert_called_once()
        msg = mock_post.call_args[0][0]
        assert "stale" in msg.lower() or "heartbeat" in msg.lower()

    def test_stale_heartbeat_message_mentions_minutes(self):
        db = _make_db(last_seen_secs_ago=300)  # 5 min ago
        with patch("fuv3dprint.health.discord_alerts.post") as mock_post:
            check_heartbeat(db)
        msg = mock_post.call_args[0][0]
        assert "5m" in msg

    def test_fresh_heartbeat_no_discord(self):
        db = _make_db(last_seen_secs_ago=30)  # 30s ago, well within 120s threshold
        with patch("fuv3dprint.health.discord_alerts.post") as mock_post:
            check_heartbeat(db)
        mock_post.assert_not_called()

    def test_missing_heartbeat_fires_discord(self):
        """No row in the table at all — worker may never have started."""
        db = _make_db(last_seen_secs_ago=None)
        with patch("fuv3dprint.health.discord_alerts.post") as mock_post:
            check_heartbeat(db)
        mock_post.assert_called_once()
        msg = mock_post.call_args[0][0]
        assert "missing" in msg.lower() or "heartbeat" in msg.lower()

    def test_just_under_threshold_no_discord(self):
        """A heartbeat 1s under the threshold is not stale."""
        db = _make_db(last_seen_secs_ago=119)
        with patch("fuv3dprint.health.discord_alerts.post") as mock_post:
            check_heartbeat(db)
        mock_post.assert_not_called()


# ---------------------------------------------------------------------------
# Slice duration warning tests
# ---------------------------------------------------------------------------


class TestSliceDurationWarning:
    def test_slow_slice_fires_discord_warning(self):
        sub_id = str(uuid.uuid4())
        slicer = _slicer_with_old_job(sub_id, started_ago_secs=300)  # 5 min > 3 min threshold

        db = MagicMock()
        db.claim_received_submission.return_value = None  # no new work
        with patch("fuv3dprint.slicer.discord_alerts.post") as mock_post:
            slicer.tick(db)

        mock_post.assert_called_once()
        msg = mock_post.call_args[0][0]
        assert sub_id in msg

    def test_fast_slice_no_discord_warning(self):
        sub_id = str(uuid.uuid4())
        slicer = _slicer_with_old_job(sub_id, started_ago_secs=30)  # 30s < 3 min threshold

        db = MagicMock()
        db.claim_received_submission.return_value = None
        with patch("fuv3dprint.slicer.discord_alerts.post") as mock_post:
            slicer.tick(db)

        mock_post.assert_not_called()

    def test_duration_warning_fires_only_once_per_submission(self):
        """Repeated ticks on a slow slice must not spam Discord."""
        sub_id = str(uuid.uuid4())
        slicer = _slicer_with_old_job(sub_id, started_ago_secs=300)

        db = MagicMock()
        db.claim_received_submission.return_value = None
        with patch("fuv3dprint.slicer.discord_alerts.post") as mock_post:
            slicer.tick(db)
            slicer.tick(db)
            slicer.tick(db)

        assert mock_post.call_count == 1

    def test_warned_flag_cleared_after_completion(self):
        """After the slice completes, the warned flag is cleared so a new submission
        of the same ID (edge case) would warn again."""
        sub_id = str(uuid.uuid4())
        slicer = _slicer_with_old_job(sub_id, started_ago_secs=300)
        slicer._warned.add(sub_id)

        # Simulate completion: proc returns 0, no gcode → slice_failed path
        proc = slicer._active[sub_id].proc
        proc.poll.return_value = 1
        proc.returncode = 1
        proc.stderr.read.return_value = b"error"

        db = MagicMock()
        db.claim_received_submission.return_value = None
        slicer.tick(db)

        assert sub_id not in slicer._warned
