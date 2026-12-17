"""The towns launched since the published homepage was built: what network.yml's home check (a dispatch with
home_check) asks before it rebuilds publick.org.

A new town's first fetches run on AWS Batch, and its launch gate puts the town up in one of those runs, after its
Network run has ended: no home job follows it. This says, cheaply, whether one has launched since, so the check
rebuilds the homepage only then:

  1. The towns the homepage lists, from publick.org/sitemap.xml (build_home.py's index of every live town's sitemap),
     and when that build started (its "built:" comment): one request, whatever the number of towns.
  2. The town folders (each with exactly one config, as build_home.py counts them) whose [site] domain isn't in it:
     the configs alone, no run record. Usually none, or the few towns in their first fetches or held by the launch
     gate. A sitemap that lists no town at all isn't a homepage behind by a launch: nothing is read, with a warning.
  3. Those towns' run records alone (the engine's run_record(), read for those towns only, from a root holding just
     them), so a check costs a few reads for each town not yet listed, never one for each town in the network.

A town is printed, one folder a line, when its record says it launched (launched_at) after the published homepage's
build started, and within the last --hours. A build that started after the launch read the town's record, so a
town it left out isn't rebuilt for again; and a homepage that's built but not published (its records unread, its
publish failed) is tried again only until the launch is --hours old, then left to the daily runs' home job. A town
whose record can't be read isn't printed, with a warning; nor is any when the sitemap can't be read (the next check
tries again).

With --refresh-due it says instead whether the status page is due to be built again, from publick.org/home-check.json
(build_home.py home_check()): "due" when the published homepage's build began while the daily runs' queue still held
towns, whose jobs on AWS Batch write their run records after the Network run that sent them has ended, and its
refresh_after has come. Nothing when it hasn't, or when the file can't be read (the next check tries again).

    PYTHONPATH=../publick-engine python scripts/home_behind.py [--hours 3]
    PYTHONPATH=../publick-engine python scripts/home_behind.py --refresh-due
"""

from __future__ import annotations

import argparse
import json
import re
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
HOME_CHECK = "https://publick.org/home-check.json"
# A launch this recent, after the homepage's build, is rebuilt for; an older one is left to the daily runs. A few
# checks' worth, so a homepage that isn't published is tried a few times, not every check of the day.
HOURS = 3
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


def built_at(xml: str) -> datetime | None:
    """When the sitemap index's build started (build_home.py's "built:" comment), or None if it doesn't say."""
    found = re.search(r"<!--\s*built:\s*(\S+)\s*-->", xml)
    return parse_time(found.group(1)) if found else None


def parse_time(value: object) -> datetime | None:
    """An ISO time, in UTC if it names no zone, or None if it isn't one."""
    try:
        at = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    except ValueError:
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def fetch(url: str, left: str = "no town is checked for a launch this time") -> str | None:
    """The sitemap index's text (or the home check's file's), or None (with a warning saying what's `left`) if it
    can't be had."""
    for attempt in range(1, TRIES + 1):
        try:
            request = urllib.request.Request(url, headers={"User-Agent": "publick-home-check"})
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.read().decode("utf-8")
        except OSError as e:
            if attempt == TRIES:
                warn(f"{url} couldn't be read ({e}): {left}.")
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
    return parse_time(value)


def behind(root: Path, listed: set[str], built: datetime | None, hours: float, now: datetime) -> list[str]:
    """The towns launched after `built` and within `hours` of now whose domain the homepage's sitemap doesn't list."""
    domains = town_domains(root)
    unlisted = sorted(name for name, domain in domains.items() if domain not in listed)
    if not unlisted:
        return []
    if len(unlisted) == len(domains):
        # Not a homepage behind by a launch: a sitemap that isn't the network's own, or a build that listed no town.
        # Reading every town's record each check wouldn't fix it; the daily runs' home job builds from every record.
        warn(f"The homepage's sitemap lists none of the {len(domains)} towns: no town is checked for a launch.")
        return []
    print(f"Not on the homepage: {len(unlisted)} towns", file=sys.stderr)
    found, unread = records(root, unlisted)
    if unread:
        shown = sorted(unread)
        warn(f"{len(shown)} towns' run records couldn't be read, so whether they launched isn't known: "
             f"{', '.join(shown[:5])}{f' and {len(shown) - 5} more' if len(shown) > 5 else ''}")
    since = now - timedelta(hours=hours)
    if built is not None:
        since = max(since, built)
    out = []
    for name in unlisted:
        if name in unread:
            continue
        at = launched_at(found.get(name) or {})
        if at is not None and since < at <= now + timedelta(minutes=5):
            out.append(name)
    return out


def refresh_due(check: object, now: datetime) -> bool:
    """Whether the home check's file (build_home.py home_check()) says the status page is due to be built again: its
    build began while the daily runs' queue held towns, and its refresh_after has come."""
    value = check.get("refresh_after") if isinstance(check, dict) else None
    at = parse_time(value) if value else None
    return at is not None and at <= now


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=ROOT)
    parser.add_argument("--sitemap", default=SITEMAP, help="the homepage's sitemap index (a URL)")
    parser.add_argument("--hours", type=float, default=HOURS, help="how recent a launch is rebuilt for")
    parser.add_argument("--refresh-due", action="store_true",
                        help='print "due" if the status page is due to be built again (home-check.json), and nothing else')
    parser.add_argument("--home-check", default=HOME_CHECK, help="the home check's file (a URL)")
    args = parser.parse_args()
    if args.refresh_due:
        text = fetch(args.home_check, "the status page isn't built again this time")
        try:
            check = json.loads(text) if text is not None else None
        except ValueError:
            warn(f"{args.home_check} isn't JSON: the status page isn't built again this time.")
            check = None
        if refresh_due(check, datetime.now(timezone.utc)):
            print("due")
        return 0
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
    built = built_at(text)
    if built is None:
        warn(f"{args.sitemap} doesn't say when it was built: a town launched in the last {args.hours:g} hours and not "
             f"listed is rebuilt for.")
    for name in behind(args.root, listed, built, args.hours, datetime.now(timezone.utc)):
        print(name)
    return 0


if __name__ == "__main__":
    sys.exit(main())
