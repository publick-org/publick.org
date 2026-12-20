"""Tests of the coverage map page: python -m unittest scripts/test_coverage_page.py (also runs the page's
node tests when node is installed). Needs the engine on PYTHONPATH, as build_home does."""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import build_home  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent
PAGE = ROOT / "home" / "coverage"
GEOMETRY = sorted((PAGE / "geometry").glob("*.json"))


class CoveragePage(unittest.TestCase):
    def test_state_list_comes_from_the_geometry_files(self):
        template = (PAGE / "index.html").read_text(encoding="utf-8")
        out = build_home.coverage_page(template, ROOT)
        self.assertIn('data-states="%s"' % " ".join(p.stem for p in GEOMETRY), out)

    def test_csv_links_are_in_the_page_without_the_script(self):
        template = (PAGE / "index.html").read_text(encoding="utf-8")
        out = build_home.coverage_page(template, ROOT)
        for p in GEOMETRY:
            self.assertIn(f'<li data-csv="{p.stem}"><a href="https://files.publick.org/coverage/{p.stem}.csv">{p.stem.upper()}</a></li>', out)
        self.assertEqual(out.count("data-csv="), len(GEOMETRY))
        self.assertIn("linked under Download at the end of this page", out)
        with self.assertRaises(SystemExit):
            build_home.coverage_page(template.replace(' data-csv-links', ""), ROOT)

    def test_template_without_placeholder_fails(self):
        with self.assertRaises(SystemExit):
            build_home.coverage_page("<html></html>", ROOT)

    def test_hosts_the_page_may_reach(self):
        page = (PAGE / "index.html").read_text(encoding="utf-8")
        csp = re.search(r'Content-Security-Policy" content="([^"]+)"', page).group(1)
        hosts = set(re.findall(r"https://[a-z.]+", csp))
        self.assertEqual(hosts, {"https://publick.goatcounter.com", "https://files.publick.org"})
        self.assertNotIn("unsafe", csp)
        for url in re.findall(r'(?:src|href)="(https?://[^"]+)"', page):
            self.assertRegex(url, r"^https://(publick\.org|publick\.goatcounter\.com|www\.goatcounter\.com|files\.publick\.org|github\.com)")

    def test_geometry_files_are_small_topologies_keyed_by_census_code(self):
        self.assertTrue(GEOMETRY)
        for path in GEOMETRY:
            
            topo = json.loads(path.read_text(encoding="utf-8"))
            self.assertEqual(topo["type"], "Topology")
            geoms = [g for o in topo["objects"].values() for g in o["geometries"]]
            self.assertTrue(geoms)
            self.assertLess(path.stat().st_size, 400 * len(geoms), path.name)  # a few hundred bytes a town
            for g in geoms:
                self.assertRegex(str(g["id"]), r"^\d{7}$")

    def test_site_status_has_a_color_and_a_legend_entry(self):
        page = (PAGE / "index.html").read_text(encoding="utf-8")
        css = (PAGE / "coverage.css").read_text(encoding="utf-8")
        script = (PAGE / "coverage.js").read_text(encoding="utf-8")
        self.assertIn('<rect class="site"', page)
        self.assertIn("Publick site</li>", page)
        self.assertRegex(css, r"\.site \{ fill: var\(--site\)")
        self.assertRegex(css, r"\.swatch\.site \{")
        self.assertIn('STATUS_ORDER = ["site", "held"', script)

    def test_node_tests(self):
        node = shutil.which("node")
        if not node:
            self.skipTest("node is not installed")
        run = subprocess.run([node, "--test", str(ROOT / "scripts" / "coverage_page.test.js")], capture_output=True, text=True)
        self.assertEqual(run.returncode, 0, run.stdout + run.stderr)


if __name__ == "__main__":
    unittest.main()
