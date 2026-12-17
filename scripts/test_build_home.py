"""Tests of scripts/build_home.py's day counting and its About page's figures: python -m unittest
scripts/test_build_home.py, with the engine on PYTHONPATH (build_home reads the towns' configs with it)."""
from __future__ import annotations

import html
import re
import subprocess
import sys
import tempfile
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


def live(name: str, state: str, abbr: str, boards: int | None) -> dict:
    """A live town as live_towns() gives it; boards None for one without a run record."""
    return {"name": f"{name} Public", "town": name, "state": state, "state_abbr": abbr,
            "domain": f"{name.lower()}.example", "url": f"https://{name.lower()}.example", "population": 0,
            "timezone": ZoneInfo("America/New_York"), "updated": None,
            "activity": {"boards": boards, "meetings_by_date": {"2026-12-15": 2}} if boards is not None else None}


def glance(home: str) -> dict[str, int]:
    """The homepage's figures, from its glance, by what each counts."""
    items = re.search(r'<ul class="glance"[^>]*>(.*?)</ul>', home, re.S).group(1)
    found = {}
    for n, words in re.findall(r"<li><strong>([\d,]+)</strong> ([^<]+)</li>", items):
        key = "towns" if words.startswith("town") else "boards" if words.startswith("board") else "meetings"
        found[key] = int(n.replace(",", ""))
    return found


def about_figures(page: str) -> dict[str, int]:
    """The About page's figures, by what each counts, in English or Spanish; and every other number in its text,
    under "other", which should have none."""
    main = re.search(r"<main.*?</main>", page, re.S).group(0)
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", main)).split())
    found = {}
    for key, pattern in (("towns", r"([\d,]+) (?:cities and towns|ciudades y pueblos)"),
                         ("boards", r"([\d,]+) (?:boards and committees|juntas y comités)")):
        if m := re.search(pattern, text):
            found[key] = int(m.group(1).replace(",", ""))
            text = text.replace(m.group(0), "")
    if other := re.findall(r"\d[\d,]*", text):
        found["other"] = other
    return found


TOWNS = [live("Avon", "Connecticut", "ct", 12), live("Boston", "Massachusetts", "ma", 1_204),
         live("Concord", "New Hampshire", "nh", 30)]


class AboutTest(unittest.TestCase):
    """The About page shows the same figures as the homepage's glance, never its own."""

    def pages(self, towns: list[dict]) -> tuple[dict, dict, dict]:
        root = build_home.ROOT
        home = build_home.render((root / "home" / "index.html").read_text(encoding="utf-8"), root, NIGHT, towns)
        about = {lang: build_home.about_page((root / "home" / name).read_text(encoding="utf-8"), towns, NIGHT, lang,
                                             "https://support.example/")
                 for lang, name in (("en", "about.html"), ("es", "about.es.html"))}
        return glance(home), about_figures(about["en"]), about_figures(about["es"])

    def test_same_figures_as_the_homepage(self):
        home, en, es = self.pages(TOWNS)
        self.assertEqual(home["towns"], 3)
        self.assertEqual(home["boards"], 1_246)
        for about in (en, es):
            self.assertEqual({k: v for k, v in home.items() if k != "meetings"}, about)

    def test_without_boards_the_page_leaves_them_out(self):
        towns = [*TOWNS, live("Dover", "New Hampshire", "nh", None)]
        home, en, es = self.pages(towns)
        self.assertEqual(home, {"towns": 4})
        self.assertEqual(en, home)
        self.assertEqual(es, home)

    def test_the_text_reads(self):
        page = build_home.about_page((build_home.ROOT / "home" / "about.html").read_text(encoding="utf-8"), TOWNS,
                                     NIGHT, "en", "https://support.example/")
        self.assertIn("that 3 cities and towns across New England post, from 1,246 boards and committees, and puts",
                      " ".join(page.split()))
        self.assertIn('you can <a href="https://support.example/">support Publick</a>.', page)
        self.assertNotIn("<!-- boards -->", page)
        page = build_home.about_page((build_home.ROOT / "home" / "about.html").read_text(encoding="utf-8"), TOWNS,
                                     NIGHT, "en", "")
        self.assertIn("<p>Publick is free to read.</p>", page)

    def test_region(self):
        self.assertEqual(build_home.region(TOWNS), "New England")
        self.assertEqual(build_home.region(TOWNS, "es"), "Nueva Inglaterra")
        self.assertEqual(build_home.region(TOWNS[1:2]), "Massachusetts")
        ny = live("Albany", "New York", "ny", 3)
        self.assertEqual(build_home.region([ny], "es"), "Nueva York")
        self.assertEqual(build_home.region([*TOWNS, ny]), "the Northeast")
        page = build_home.about_page((build_home.ROOT / "home" / "about.es.html").read_text(encoding="utf-8"),
                                     [*TOWNS, ny], NIGHT, "es", "")
        self.assertIn("4 ciudades y pueblos del Noreste,", page)
        self.assertEqual(build_home.region([*TOWNS, live("Austin", "Texas", "tx", 3)], "es"), "los Estados Unidos")
        self.assertEqual(build_home.region([*TOWNS, live("San Juan", "Puerto Rico", "pr", 3)]), "the United States")

    def test_built_pages_agree(self):
        """The pages as the build writes them, from the network's own towns: about/ and es/about/ show the
        homepage's figures and no others."""
        with tempfile.TemporaryDirectory() as out:
            subprocess.run([sys.executable, str(build_home.ROOT / "scripts" / "build_home.py"), "--out", out],
                           check=True, capture_output=True)
            read = lambda *p: Path(out, *p).read_text(encoding="utf-8")  # noqa: E731
            home = glance(read("index.html"))
            self.assertGreater(home["towns"], 0)
            for page in (read("about", "index.html"), read("es", "about", "index.html")):
                self.assertEqual({k: v for k, v in home.items() if k != "meetings"}, about_figures(page))
                self.assertNotRegex(page, r"\{(towns|boards|region|support_url)\}|<!-- /?(boards|support-line) -->")
            self.assertIn('<li><a href="about/">About</a></li>', read("index.html"))

    def test_the_not_found_page(self):
        """publick.org's 404.html: an HTML page with the homepage's policy (no scripts), and every link and file
        from the site's root, since it's served at any address."""
        with tempfile.TemporaryDirectory() as out:
            subprocess.run([sys.executable, str(build_home.ROOT / "scripts" / "build_home.py"), "--out", out],
                           check=True, capture_output=True)
            page = Path(out, "404.html").read_text(encoding="utf-8")
        self.assertIn("<title>Page not found: Publick</title>", page)
        self.assertIn('<meta name="robots" content="noindex">', page)
        self.assertRegex(page, r'<meta http-equiv="Content-Security-Policy" content="default-src \'self\'; '
                               r"script-src 'none';[^\"]*object-src 'none'; base-uri 'self'; form-action 'none'\">")
        self.assertNotIn("<script", page)
        links = re.findall(r'(?:href|src)="([^"]*)"', page)
        self.assertTrue(links)
        self.assertEqual([u for u in links if not u.startswith(("/", "https://", "mailto:", "#"))], [])
        self.assertNotIn("<!-- support -->", page)


if __name__ == "__main__":
    unittest.main()
