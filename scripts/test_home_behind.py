"""Tests of scripts/home_behind.py: python -m unittest scripts/test_home_behind.py, with the engine on PYTHONPATH (it
reads the towns' configs and run records with it)."""
from __future__ import annotations

import contextlib
import io
import os
import sys
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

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


class BehindTest(unittest.TestCase):
    """behind() with the towns' domains and records given: which towns it reads, and which it prints."""

    def run_behind(self, domains: dict[str, str], found: dict[str, dict], unread: set[str] = frozenset(),
                   listed: set[str] | None = None):
        asked = []

        def records(root, names):
            asked.append(list(names))
            return {n: found.get(n, {}) for n in names}, set(unread)

        listed = home_behind.listed_hosts(INDEX) if listed is None else listed
        with mock.patch.object(home_behind, "town_domains", return_value=domains), \
                mock.patch.object(home_behind, "records", side_effect=records), \
                contextlib.redirect_stderr(io.StringIO()):
            out = home_behind.behind(ROOT, listed, 24, NOW)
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
        out, _ = self.run_behind(domains, {"c-ma": {"launched_at": "2026-12-13T21:00:00+00:00"}})
        self.assertEqual(out, [])

    def test_a_record_from_before_launched_at_is_no_new_launch(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        out, _ = self.run_behind(domains, {"c-ma": {"finished_at": "2026-12-14T22:00:00+00:00"}})
        self.assertEqual(out, [])

    def test_a_record_that_cant_be_read_isnt_printed(self):
        domains = {"a-ma": "a-ma.publick.org", "b-ma": "b-ma.publick.org", "c-ma": "c-ma.publick.org"}
        out, _ = self.run_behind(domains, {"c-ma": {"launched_at": "2026-12-14T22:28:00+00:00"}}, unread={"c-ma"})
        self.assertEqual(out, [])

    def test_a_sitemap_missing_most_towns_reads_nothing(self):
        domains = {f"t{i}-ma": f"t{i}-ma.publick.org" for i in range(5)}
        out, asked = self.run_behind(domains, {}, listed={"publick.org", "t0-ma.publick.org"})
        self.assertEqual((out, asked), ([], []))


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
