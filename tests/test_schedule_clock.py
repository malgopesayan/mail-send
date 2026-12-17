import unittest
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo
from unittest.mock import Mock

import schedule_clock as clock


class ScheduleClockTests(unittest.TestCase):
    def setUp(self):
        self.slot = datetime(2026, 12, 17, 10, 1, tzinfo=ZoneInfo("Asia/Kolkata"))
        self.row = {"run_at": "10:01", "last_run_at": None}

    def timing(self, minutes):
        return clock.timing(self.row, self.slot + timedelta(minutes=minutes), timedelta(minutes=90))

    def test_time_and_restart(self):
        self.assertEqual(self.timing(-1), (None, self.slot))
        for minutes in [0, 1, 60, 90]:
            self.assertEqual(self.timing(minutes)[0], self.slot)
        self.assertIsNone(self.timing(91)[0])

    def test_already_claimed(self):
        self.row["last_run_at"] = "2026-12-17T04:31:05+00:00"
        self.assertIsNone(self.timing(1)[0])
        self.assertEqual(self.timing(1440)[0], self.slot + timedelta(days=1))

    def test_no_backfill_on_creation_or_edit(self):
        for key in ("created_at", "active_from"):
            self.row = {"run_at": "10:01", key: "2026-12-17T10:02:00+05:30"}
            self.assertIsNone(self.timing(5)[0])
            self.assertIsNotNone(self.timing(1441)[0])

    def test_catch_up_after_midnight(self):
        self.slot = self.slot.replace(hour=23, minute=55)
        self.row["run_at"] = "23:55"
        self.assertEqual(self.timing(15)[0], self.slot)

    def test_conflict_aborts_claim(self):
        client, snap = Mock(), Mock()
        batch = client.batch.return_value
        batch.commit.side_effect = RuntimeError("concurrent change")
        with self.assertRaises(RuntimeError):
            clock.claim(client, [snap], "stamp")
        client.write_option.assert_called_once_with(last_update_time=snap.update_time)
        batch.update.assert_called_once_with(snap.reference,
            {"last_run_at": "stamp", "last_status": "running"}, option=client.write_option.return_value)

    def test_old_completion_cannot_overwrite_later_run(self):
        client, snap = Mock(), Mock()
        latest = snap.reference.get.return_value
        latest.to_dict.return_value = {"last_run_at": "later"}
        clock.finish(client, [snap], "older", "done")
        latest.reference.update.assert_not_called()
