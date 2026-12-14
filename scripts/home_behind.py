"""The towns launched since the published homepage was built: what network.yml's home check (its HOME_CHECK_CRON,
or a dispatch with home_check) asks before it rebuilds publick.org.

A new town's first fetches run on AWS Batch, and its launch gate puts the town up in one of those runs, after its
Network run has ended: no home job follows it. This says, cheaply, whether one has launched since, so the check
rebuilds the homepage only then:

  1. The towns the homepage lists, from publick.org/sitemap.xml (build_home.py's index of every live town's sitemap):
     one request, whatever the number of towns.
  2. The town folders (each with exactly one config, as build_home.py counts them) whose [site] domain isn't in it:
     the configs alone, no run record. Usually none, or the few towns in their first fetches. When more than half the
     towns are missing, the sitemap isn't a homepage behind by a launch: nothing is read, with a warning.
  3. Those towns' run records alone (the engine's run_record(), read for those towns only, from a root holding just
     them), so a check costs a few reads for each town not yet listed, never one for each town in the network.

A town is printed, one folder a line, when its record says it launched (launched_at) within the last --hours. A town
launched longer ago that's still not listed is left to the daily runs' home job: the check doesn't rebuild the
homepage again and again for a town the build leaves out or a homepage that isn't published. A town whose record
can't be read isn't printed, with a warning; nor is any when the sitemap can't be read (the next check tries again).

    PYTHONPATH=../publick-engine python scripts/home_behind.py [--hours 24]
"""

from __future__ import annotations

import argparse
import sys
import tempfile
import time
import urllib.request
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta, timezone
from pathlib import Path
from urllib.parse import urlsplit

from pipeline.config import read_config
try:
    from pipeline.network import launched, run_record, unread_records
except ImportError:  # An engine from before the launch gate: build_home.py lists every town with a folder.
    launched = run_record = unread_records = None

ROOT = Path(__file__).resolve().parent.parent
SITEMAP = "https://publick.org/sitemap.xml"
# A launch this recent and not on the homepage is rebuilt for; an older one is left to the daily runs.
HOURS = 24
TRIES = 3
TIMEOUT = 30
NS = "{http://www.sitemaps.org/schemas/sitemap/0.9}"


def warn(text: str) -> None:
    print(f"::warning::{text}", file=sys.stderr)


def listed_hosts(xml: str) -> set[str]:
    """The hosts of the sitemaps the network's sitemap index lists: publick.org and each live town's domain."""
    hosts = set()
    for loc in ET.fromstring(xml).iter(f"{NS}loc"):
        host = urlsplit((loc.text or "").strip()).hostname
        if host:
            hosts.add(host.lower())
    return hosts


def fetch(url: str) -> str | None:
    """The sitemap index's text, or None (with a warning) if it can't be had."""
    for attempt in range(1, TRIES + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "publick-home-check"})
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.read().decode("utf-8")
        except OSError as e:
            if attempt == TRIES:
                warn(f"{url} couldn't be read ({e}): no town is checked for a launch this time.")
                return None
            time.sleep(5 * attempt)
    return None


def town_domains(root: Path) -> dict[str, str]:
    """Each town folder with exactly one config (as build_home.py and the engine count them), to its [site] domain. A
    config that can't be read is left out with a warning: the build fails on it anyway."""
    found = {}
    base = root / "towns"
    for folder in sorted(base.iterdir()) if base.is_dir() else []:
        configs = list((folder / "config").glob("*.toml")) if folder.is_dir() else []
        if len(configs) != 1:
            continue
        try:
            domain = read_config(configs[0], root)["site"]["domain"]
        except (SystemExit, OSError, ValueError, KeyError, TypeError) as e:
            warn(f"{folder.name}'s config couldn't be read ({type(e).__name__}): it isn't checked for a launch.")
            continue
        found[folder.name] = str(domain).lower()
    return found


def records(root: Path, names: list[str]) -> tuple[dict[str, dict], set[str]]:
    """The run records of the towns named, and those that couldn't be read. Read from a root that holds only those
    towns (each linked to its folder) and everything else at the top of root, so the engine, which reads the records
    of every town kept in the town data bucket alone at once, reads only these."""
    with tempfile.TemporaryDirectory(prefix="home-behind-") as tmp:
        sub = Path(tmp)
        for entry in root.iterdir():
            if entry.name != "towns":
                (sub / entry.name).symlink_to(entry.resolve(), target_is_directory=entry.is_dir())
        (sub / "towns").mkdir()
        for name in names:
            (sub / "towns" / name).symlink_to((root / "towns" / name).resolve(), target_is_directory=True)
        found = {name: run_record(sub, name) for name in names}
        return found, set(unread_records(sub))


def launched_at(record: dict) -> datetime | None:
    """When the record's town was launched, if its record says so (an engine's record from before launched_at
    doesn't: such a town was up before, and isn't a new launch)."""
    value = record.get("launched_at")
    if not value or not launched(record):
        return None
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def behind(root: Path, listed: set[str], hours: float, now: datetime) -> list[str]:
    """The towns launched within `hours` of now whose domain the homepage's sitemap doesn't list."""
    domains = town_domains(root)
    unlisted = sorted(name for name, domain in domains.items() if domain not in listed)
    if not unlisted:
        return []
    if len(unlisted) > len(domains) / 2:
        # Not a homepage that's behind by a launch or two: a sitemap that isn't the network's own, or a build that
        # left the towns out. Reading most towns' records every check wouldn't fix it; the daily runs' home job builds
        # the homepage from every record.
        warn(f"{len(unlisted)} of {len(domains)} towns aren't in the homepage's sitemap: no town is checked for a "
             f"launch this time.")
        return []
    print(f"Not on the homepage: {len(unlisted)} towns", file=sys.stderr)
    found, unread = records(root, unlisted)
    if unread:
        shown = sorted(unread)
        warn(f"{len(shown)} towns' run records couldn't be read, so whether they launched isn't known: "
             f"{', '.join(shown[:5])}{f' and {len(shown) - 5} more' if len(shown) > 5 else ''}")
    since = now - timedelta(hours=hours)
    out = []
    for name in unlisted:
        if name in unread:
            continue
        at = launched_at(found.get(name) or {})
        if at is not None and since <= at <= now + timedelta(minutes=5):
            out.append(name)
    return out


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--sitemap", default=SITEMAP, help="the homepage's sitemap index (a URL)")
    parser.add_argument("--hours", type=float, default=HOURS, help="how recent a launch is rebuilt for")
    args = parser.parse_args()
    if launched is None:
        warn("This engine has no launch gate: every town is listed from its first build, so none is behind.")
        return 0
    text = fetch(args.sitemap)
    if text is None:
        return 0
    try:
        listed = listed_hosts(text)
    except ET.ParseError as e:
        warn(f"{args.sitemap} isn't a sitemap index ({e}): no town is checked for a launch this time.")
        return 0
    for name in behind(args.root, listed, args.hours, datetime.now(timezone.utc)):
        print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
