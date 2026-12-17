"""recordings_aws.py's choice of the towns that are due: python -m unittest discover -s workers"""

import sys
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import recordings_aws as r  # noqa: E402

NOW = datetime(2026, 12, 17, 10, 23, tzinfo=timezone.utc)


def status(updated: datetime, next_due) -> dict:
    return {"updated_at": updated.isoformat(), "next_due": next_due.isoformat() if isinstance(next_due, datetime) else next_due}


class Due(unittest.TestCase):
    def test_due_once_next_due_has_come(self):
        last = NOW - timedelta(hours=2)
        self.assertTrue(r.due(status(last, last), NOW))
        self.assertTrue(r.due(status(last, NOW), NOW))
        self.assertFalse(r.due(status(last, NOW + timedelta(minutes=1)), NOW))
        self.assertFalse(r.due(status(last, None), NOW))

    def test_next_due_in_the_towns_own_time_zone(self):
        last = (NOW - timedelta(hours=2)).astimezone(timezone(timedelta(hours=-5)))
        self.assertTrue(r.due(status(last, "2026-12-17T05:00:00-05:00"), NOW))
        self.assertFalse(r.due(status(last, "2026-12-17T19:00:00-05:00"), NOW))

    def test_due_a_day_after_the_last_run_whatever_it_said(self):
        self.assertFalse(r.due(status(NOW - r.DAILY + timedelta(minutes=1), None), NOW))
        self.assertTrue(r.due(status(NOW - r.DAILY, None), NOW))
        self.assertTrue(r.due(status(NOW - r.DAILY, NOW + timedelta(days=3)), NOW))

    def test_due_where_the_status_doesnt_say(self):
        last = NOW - timedelta(hours=2)
        self.assertTrue(r.due(None, NOW))
        self.assertTrue(r.due({"updated_at": last.isoformat()}, NOW))  # an engine that doesn't write next_due
        self.assertTrue(r.due({"next_due": None}, NOW))
        self.assertTrue(r.due({"updated_at": "yesterday", "next_due": None}, NOW))
        self.assertTrue(r.due({"updated_at": "2026-12-17T08:00:00", "next_due": None}, NOW))  # no offset
        self.assertTrue(r.due(status(last, "soon"), NOW))
        self.assertTrue(r.due([], NOW))


class DueTowns(unittest.TestCase):
    def test_only_the_towns_due_and_those_whose_status_doesnt_read(self):
        last = NOW - timedelta(hours=2)
        statuses = {"a-ma": status(last, last), "b-ma": status(last, None), "c-ma": None}

        def read(town):
            if town == "d-ma":
                raise SystemExit("bad config")
            if town == "e-ma":
                raise OSError("bucket unreachable")
            return statuses[town]

        todo, idle, unread = r.due_towns(["a-ma", "b-ma", "c-ma", "d-ma", "e-ma"], NOW, read)
        self.assertEqual(todo, ["a-ma", "c-ma", "d-ma", "e-ma"])
        self.assertEqual(idle, ["b-ma"])
        self.assertEqual(unread, {"d-ma": "bad config", "e-ma": "bucket unreachable"})


if __name__ == "__main__":
    unittest.main()
