"""Tests of scripts/build_home.py's day counting: python -m unittest scripts/test_build_home.py, with the engine on
PYTHONPATH (build_home reads the towns' configs with it)."""
from __future__ import annotations

import sys
import unittest
from datetime import date, datetime, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_home  # noqa: E402
from pipeline.config import read_config  # noqa: E402


def town(zone: str, meetings: dict[str, int]) -> dict:
    return {"town": "Testville", "domain": "testville.example", "url": "https://testville.example",
            "timezone": ZoneInfo(zone), "activity": {"boards": 3, "meetings_by_date": meetings}}


# 02:00 UTC on December 15th: 9 in the evening of the 14th in New York, 6 in the evening in Los Angeles.
NIGHT = datetime(2026, 12, 15, 2, 0, tzinfo=timezone.utc)


class ComingTest(unittest.TestCase):
    def test_evening_meeting_counts_after_midnight_utc(self):
        t = town("America/New_York", {"2026-12-14": 2, "2026-12-20": 1, "2026-12-21": 5})
        self.assertEqual(build_home.town_today(t, NIGHT), date(2026, 12, 14))
        # The 14th (that evening's meetings) through the 20th; the 21st is the eighth day.
        self.assertEqual(build_home.coming(t, NIGHT), 3)
        self.assertIn("<strong>3</strong> public meetings in the next 7 days", build_home.glance_html([t], NIGHT))
        self.assertIn("3 meetings this week", build_home.card_news(t, NIGHT))

    def test_each_town_counts_from_its_own_day(self):
        east = town("America/New_York", {"2026-12-14": 1})
        west = town("America/Los_Angeles", {"2026-12-14": 1})
        later = datetime(2026, 12, 15, 6, 0, tzinfo=timezone.utc)  # 1 a.m. in New York, 10 p.m. in Los Angeles
        self.assertEqual(build_home.coming(east, later), 0)
        self.assertEqual(build_home.coming(west, later), 1)

    def test_morning_utc_is_the_same_day(self):
        t = town("America/New_York", {"2026-12-14": 1, "2026-12-15": 2})
        noon = datetime(2026, 12, 15, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(build_home.coming(t, noon), 2)


class ZoneTest(unittest.TestCase):
    def test_missing_or_unknown_zone_is_utc(self):
        self.assertEqual(build_home.zone(None, "testville-ma"), ZoneInfo("UTC"))
        self.assertEqual(build_home.zone("America/NewYork", "testville-ma"), ZoneInfo("UTC"))
        self.assertEqual(build_home.zone("../etc", "testville-ma"), ZoneInfo("UTC"))
        self.assertEqual(build_home.zone("America/New_York", "testville-ma"), ZoneInfo("America/New_York"))


class TownZonesTest(unittest.TestCase):
    def test_every_town_has_a_zone(self):
        """Each town's config, over the network's layers, names a zone ZoneInfo knows: the one live_towns() uses
        (where it doesn't, that town's days are counted in UTC)."""
        root = build_home.ROOT
        for config in sorted(root.glob("towns/*/config/*.toml")):
            with self.subTest(town=config.parent.parent.name):
                ZoneInfo(read_config(config, root)["site"]["timezone"])


if __name__ == "__main__":
    unittest.main()
