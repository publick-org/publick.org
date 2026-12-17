"""Tests of scripts/home_behind.py: python -m unittest scripts/test_home_behind.py, with the engine on PYTHONPATH (it
reads the towns' configs and run records with it)."""
from __future__ import annotations

import contextlib
import io
import os
import re
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_home  # noqa: E402
import home_behind  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
NOW = datetime(2026, 12, 14, 23, 0, tzinfo=timezone.utc)
INDEX = """<?xml version="1.0" encoding="UTF-8"?>
<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
  <sitemap><loc>https://publick.org/sitemap-home.xml</loc><lastmod>2026-12-14</lastmod></sitemap>
  <sitemap><loc>https://a-ma.publick.org/sitemap.xml</loc><lastmod>2026-12-14</lastmod></sitemap>
  <sitemap><loc> https://B-MA.publick.org/sitemap.xml </loc><lastmod>2026-12-14</lastmod></sitemap>
</sitemapindex>
"""


class ListedHostsTest(unittest.TestCase):
    def test_hosts_of_the_index(self):
        self.assertEqual(home_behind.listed_hosts(INDEX), {"publick.org", "a-ma.publick.org", "b-ma.publick.org"})


class BuiltTest(unittest.TestCase):
    def test_build_home_stamps_when_it_started(self):
        started = datetime(2026, 12, 14, 22, 56, 10, 500, tzinfo=timezone.utc)
        town = {"url": "https://a-ma.publick.org", "updated": "2026-12-14"}
        xml = build_home.sitemap_index([town], started.date(), started)
        self.assertEqual(home_behind.built_at(xml), started.replace(microsecond=0))
        self.assertEqual(home_behind.listed_hosts(xml), {"publick.org", "a-ma.publick.org"})

    def test_an_index_without_a_stamp(self):
        self.assertIsNone(home_behind.built_at(INDEX))

    def test_times(self):
        utc = datetime(2026, 12, 14, 22, 28, tzinfo=timezone.utc)
        self.assertEqual(home_behind.parse_time("2026-12-14T22:28:00Z"), utc)
        self.assertEqual(home_behind.parse_time("2026-12-14T17:28:00-05:00"), utc)
        self.assertEqual(home_behind.parse_time("2026-12-14T22:28:00"), utc)
        self.assertIsNone(home_behind.parse_time("yesterday"))


class ScheduleTest(unittest.TestCase):
    """network.yml's plan takes every scheduled run for a daily run, so the home check is a dispatch alone, and the
    workflow has no GitHub schedule: the network's scheduler starts its daily runs, and GitHub started scheduled
    runs hours late."""

    def test_no_schedule_and_the_home_check_by_dispatch(self):
        text = (ROOT / ".github" / "workflows" / "network.yml").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'^\s*- cron: "([^"]+)"', text, re.M), [])
        self.assertNotRegex(text, r"(?m)^\s+schedule\s*:\s*$|^on:.*\bschedule\b")
        self.assertNotIn("github.event.schedule", text)
        self.assertIn("HOME_CHECK: ${{ inputs.home_check }}", text)

    def test_the_engine_and_recordings_workflows_have_no_schedule(self):
        """The scheduler starts both; GitHub ran their schedules hours late, each a full run."""
        for name in ("engine.yml", "recordings.yml"):
            text = (ROOT / ".github" / "workflows" / name).read_text(encoding="utf-8")
            self.assertEqual(re.findall(r'^\s*- cron: "([^"]+)"', text, re.M), [], name)
            self.assertNotRegex(text, r"(?m)^\s+schedule\s*:\s*$|^on:.*\bschedule\b", name)


class BehindTest(unittest.TestCase):
    """behind() with the towns' domains and records given: which towns it reads, and which it prints."""

    def run_behind(self, domains: dict[str, str], found: dict[str, dict], unread: set[str] = frozenset(),
                   listed: set[str] | None = None, built: datetime | None = None):
        asked = []

        def records(root, names):
            asked.append(list(names))
            return {n: found.get(n, {}) for n in names}, set(unread)

        listed = home_behind.listed_hosts(INDEX) if listed is None else listed
        with mock.patch.object(home_behind, "town_domains", return_value=domains), \
                mock.patch.object(home_behind, "records", side_effect=records), \
                contextlib.redirect_stderr(io.StringIO()):
            out = home_behind.behind(ROOT, listed, built, 3, NOW)
        return out, asked

    def test_every_town_listed_reads_no_record(self):
        out, asked = self.run_behind({"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org"}, {})
        self.assertEqual((out, asked), ([], []))

    def test_reads_only_the_towns_not_listed(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        out, asked = self.run_behind(domains, {"c-ma": {"launched_at": "2026-12-14T22:28:00+00:00"}})
        self.assertEqual(asked, [["c-ma"]])
        self.assertEqual(out, ["c-ma"])

    def test_not_launched_yet(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        for record in ({}, {"launched_at": None, "finished_at": "2026-12-14T22:00:00+00:00"}):
            out, _ = self.run_behind(domains, {"c-ma": record})
            self.assertEqual(out, [], record)

    def test_an_old_launch_is_left_to_the_daily_runs(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        out, _ = self.run_behind(domains, {"c-ma": {"launched_at": "2026-12-14T19:30:00+00:00"}})
        self.assertEqual(out, [])

    def test_a_launch_before_the_build_isnt_rebuilt_for(self):
        # The build read the town's record after it launched: one that left it out won't list it the next time either.
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        found = {"c-ma": {"launched_at": "2026-12-14T22:28:00+00:00"}}
        self.assertEqual(self.run_behind(domains, found, built=datetime(2026, 12, 14, 22, 40, tzinfo=timezone.utc))[0], [])
        self.assertEqual(self.run_behind(domains, found, built=datetime(2026, 12, 14, 20, 26, tzinfo=timezone.utc))[0],
                         ["c-ma"])

    def test_a_launch_in_the_future_is_no_launch(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        out, _ = self.run_behind(domains, {"c-ma": {"launched_at": "2026-12-15T01:00:00+00:00"}})
        self.assertEqual(out, [])

    def test_a_record_from_before_launched_at_is_no_new_launch(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        out, _ = self.run_behind(domains, {"c-ma": {"finished_at": "2026-12-14T22:00:00+00:00"}})
        self.assertEqual(out, [])

    def test_a_record_that_cant_be_read_isnt_printed(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        out, _ = self.run_behind(domains, {"c-ma": {"launched_at": "2026-12-14T22:28:00+00:00"}}, unread={"c-ma"})
        self.assertEqual(out, [])

    def test_a_sitemap_listing_no_town_reads_nothing(self):
        domains = {f"t{i}-ma": f"t{i}-ma.publick.org" for i in range(5)}
        out, asked = self.run_behind(domains, {}, listed={"publick.org"})
        self.assertEqual((out, asked), ([], []))

    def test_many_new_towns_are_all_read(self):
        # A state's towns added at once, more than the network had: each is read, none left out.
        domains = {f"t{i}-ma": f"t{i}-ma.publick.org" for i in range(5)}
        found = {"t4-ma": {"launched_at": "2026-12-14T22:28:00+00:00"}}
        out, asked = self.run_behind(domains, found, listed={"publick.org", "t0-ma.publick.org"})
        self.assertEqual(asked, [["t1-ma", "t2-ma", "t3-ma", "t4-ma"]])
        self.assertEqual(out, ["t4-ma"])


class HomeCheckTest(unittest.TestCase):
    """publick.org/home-check.json (build_home.py home_check()), and whether it says the status page is due to be built
    again (home_behind.py --refresh-due)."""

    def test_the_file(self):
        started = datetime(2026, 12, 14, 13, 6, 30, tzinfo=timezone.utc)
        self.assertEqual(build_home.home_check(5, 4, started, runs_pending=True),
                         {"built": "2026-12-14T13:06:30Z", "launch_pending": True,
                          "refresh_after": "2026-12-14T14:01:30Z"})
        self.assertEqual(build_home.home_check(4, 4, started, runs_pending=False),
                         {"built": "2026-12-14T13:06:30Z", "launch_pending": False, "refresh_after": None})

    def test_refresh_due(self):
        check = build_home.home_check(4, 4, NOW, runs_pending=True)
        after = NOW.replace(minute=55)
        self.assertFalse(home_behind.refresh_due(check, after.replace(minute=54)))
        self.assertTrue(home_behind.refresh_due(check, after))
        # The queue held no towns: never due. Nor is a file that isn't the home check's.
        self.assertFalse(home_behind.refresh_due(build_home.home_check(4, 4, NOW, runs_pending=False), after))
        for other in (None, [], {}, {"refresh_after": "soon"}, {"refresh_after": 5}):
            self.assertFalse(home_behind.refresh_due(other, after), other)

    def run_main(self, text):
        out = io.StringIO()
        with mock.patch.object(home_behind, "fetch", return_value=text) as fetch, \
                mock.patch.object(sys, "argv", ["home_behind.py", "--refresh-due"]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(home_behind.main(), 0)
        self.assertEqual(fetch.call_args.args[0], home_behind.HOME_CHECK)
        return out.getvalue()

    def test_main_prints_due_alone(self):
        self.assertEqual(self.run_main('{"refresh_after": "2026-12-14T00:00:00Z"}'), "due\n")
        self.assertEqual(self.run_main('{"refresh_after": "2999-01-01T00:00:00Z"}'), "")
        self.assertEqual(self.run_main('{"refresh_after": null}'), "")
        self.assertEqual(self.run_main("<html>"), "")
        self.assertEqual(self.run_main(None), "")


class RecordsTest(unittest.TestCase):
    """records() on this repository: the engine is asked for the towns named alone, not every town."""

    def test_reads_only_the_towns_named(self):
        towns = sorted(p.parent.parent.name for p in (ROOT / "towns").glob("*/config/*.toml"))
        name = towns[0]
        err = io.StringIO()
        # Without the town data bucket, a town kept there alone can't be read: the engine's warning counts the towns
        # it tried, which are the root's.
        with mock.patch.dict(os.environ, {"TOWN_DATA_BUCKET": ""}), contextlib.redirect_stderr(err):
            found, unread = home_behind.records(ROOT, [name])
        self.assertEqual(list(found), [name])
        self.assertLessEqual(unread, {name})
        self.assertNotIn(f"{len(towns)} towns", err.getvalue())


if __name__ == "__main__":
    unittest.main()
