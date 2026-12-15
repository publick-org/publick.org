"""The document archive of towns with no site of their own (the engine's pipeline/archive_only.py), on AWS Batch:
their items sent after each state's coverage job, and each item's run made ready and finished. The coverage bucket
(COVERAGE_BUCKET) holds what they read and write; the network has no folder for such a town.

    dispatch  (workers/coverage-state.sh, after the state's coverage job) The state's archive-only towns, from
              archive-towns/<st>.json, which the coverage job writes, each put on the archive queue (ARCHIVE_QUEUE_URL)
              as an item {"kind": "archive", "town": "<st>-<geoid>", "state", "geoid", "entry", "commit", "run",
              "not_before"}, largest first, in the town's own message group, marked queued in the daily table as
              archive_aws.py's are. entry is the town's entry in the list, so its job needn't read the state's whole
              list. Sends nothing while switches.json's archive_only isn't true, nor from QUIET_FROM to QUIET_UNTIL
              (UTC), while the daily runs have the job queue. Each item is fed no earlier than the next NOT_BEFORE
              (UTC), after archive.yml's nightly sends (the feeder doesn't order one town's group before another's,
              so that's a start after them, not a place behind them). A town whose config is kept as none (below) and
              still fresh isn't sent. A town's item still queued or running isn't sent again; a site's town is never
              in the list (the coverage job leaves out a town with a site, or that had one), and its item names its
              folder, never <st>-<geoid>, so no town is sent twice.
    prepare   (workers/archive-town.sh, for such an item) The run's folder under OUT: towns/<slug>/config/<slug>.toml,
              its config; towns/<slug>/data/meetings/meetings.json, an empty store; entry.json, the town's entry, its
              sources switched off since it was sent added to its off; and verify.json, its last check, where it has
              one that's this town's, of the format the engine reads. Not run (exit 4) when switches.json no longer
              turns archive-only towns on, or switches the town off. The config is the one kept at
              archive-config/<st>/<geoid>.json while it was written for the same entry (its website, sources and
              those switched off) and engine (PUBLICK_ENGINE_VERSION), and is younger than CONFIG_DAYS (spread over
              a further CONFIG_SPREAD_DAYS by the town's geoid, so towns first written together aren't read again
              together); else it's written again by the engine's pipeline.archive_only config, within CONFIG_SECONDS,
              and kept. A town the engine gives no config for, or whose website doesn't answer in time, is kept as
              such for NO_CONFIG_DAYS, and not run (exit 3). Prints SLUG=... for the script.
    finish    (workers/archive-town.sh, after the run, or once it's stopped) The run's check (verify.json) saved to
              verify/<st>/<geoid>.json, where it differs from the one kept.

Run dispatch with credentials that may read the coverage bucket, send to the queue, write the daily table and
describe the images; prepare and finish with the archive job's role.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import archive_aws  # noqa: E402
import daily_aws  # noqa: E402

LIST, CONFIGS, VERIFY, SWITCHES = "archive-towns", "archive-config", "verify", "switches.json"
# Minutes of the UTC day: no send while the daily runs have the job queue, and no item fed before archive.yml's
# nightly sends.
QUIET_FROM, QUIET_UNTIL, NOT_BEFORE = 7 * 60 + 35, 14 * 60 + 35, 4 * 60 + 15
CONFIG_DAYS, CONFIG_SPREAD_DAYS, NO_CONFIG_DAYS, CONFIG_SECONDS = 30, 7, 7, 900
VERIFY_FORMAT, VERIFY_VERSION = "publick-archive-verify", 1
STATE = re.compile(r"[a-z]{2}")
GEOID = re.compile(r"[0-9]{7}")
SLUG = re.compile(r"[a-z0-9]+(?:-[a-z0-9]+)*-[a-z]{2}")
# The engine's empty meetings store (pipeline/data_format.py): a town with no data of its own.
EMPTY_STORE: dict = {}


class Bucket:
    """The coverage bucket's keys: get (None for a key that isn't there) and put."""

    def __init__(self, client, name: str):
        self.client, self.name = client, name

    def get(self, key: str) -> bytes | None:
        try:
            return self.client.get_object(Bucket=self.name, Key=key)["Body"].read()
        except self.client.exceptions.NoSuchKey:
            return None

    def put(self, key: str, body: bytes) -> None:
        self.client.put_object(Bucket=self.name, Key=key, Body=body, ContentType="application/json")


def quiet(now: float) -> bool:
    minute = int(now // 60) % (24 * 60)
    return QUIET_FROM <= minute < QUIET_UNTIL


def not_before(now: float) -> int:
    """The next NOT_BEFORE of the UTC day, from now."""
    day = datetime.fromtimestamp(now, timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
    at = day + timedelta(minutes=NOT_BEFORE)
    if at.timestamp() <= now:
        at += timedelta(days=1)
    return int(at.timestamp())


def switches(bucket: Bucket) -> dict:
    body = bucket.get(SWITCHES)
    try:
        found = json.loads(body) if body else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def switched_on(found: dict) -> bool:
    """Whether the switches turn archive-only towns' runs on: only a true value does."""
    return found.get("archive_only") is True


def listing(bucket: Bucket, state: str) -> list[dict]:
    """The state's list, largest town first."""
    body = bucket.get(f"{LIST}/{state}.json")
    if body is None:
        return []
    found = json.loads(body)
    if found.get("format") != "publick-archive-towns" or found.get("version") != 1 or found.get("state") != state:
        raise ValueError(f"{LIST}/{state}.json isn't a version 1 list of {state}'s archive-only towns")
    towns = [t for t in found.get("towns") or [] if isinstance(t, dict) and GEOID.fullmatch(str(t.get("geoid")))]
    return sorted(towns, key=lambda t: (-int(t.get("population") or 0), t["geoid"]))


def item_for(state: str, town: dict, commit: str, run: str, now: float) -> dict:
    return {**archive_aws.item_for(f"{state}-{town['geoid']}", commit, run), "state": state, "geoid": town["geoid"],
            "entry": town, "not_before": not_before(now)}


def _age_days(stamp: str | None, now: float) -> float:
    try:
        return (now - datetime.fromisoformat(str(stamp)).timestamp()) / 86400
    except ValueError:
        return float("inf")


def written_for(town: dict, engine: str) -> str:
    """What a kept config was written for: the town's website, sources and those switched off, and the engine."""
    basis = {"website": town.get("website"), "off": sorted(town.get("off") or []), "engine": engine,
             "sources": sorted((str(s.get("id")), str(s.get("reader")), str(s.get("listing_url")))
                               for s in town.get("sources") or [])}
    return hashlib.sha256(json.dumps(basis, sort_keys=True).encode()).hexdigest()


def fresh(kept: dict | None, town: dict, engine: str, now: float) -> bool:
    """Whether a kept config (or none) stands for the town: written for this entry and engine, and young enough."""
    if not isinstance(kept, dict) or kept.get("for") != written_for(town, engine):
        return False
    if kept.get("no_config"):
        return _age_days(kept.get("at"), now) < NO_CONFIG_DAYS
    spread = int(hashlib.sha256(str(town.get("geoid")).encode()).hexdigest()[:8], 16) % (CONFIG_SPREAD_DAYS + 1)
    return bool(kept.get("config")) and _age_days(kept.get("at"), now) < CONFIG_DAYS + spread


def _kept(bucket: Bucket, state: str, geoid: str) -> dict | None:
    try:
        kept = json.loads(bucket.get(f"{CONFIGS}/{state}/{geoid}.json") or b"null")
    except ValueError:
        return None
    return kept if isinstance(kept, dict) else None


def dispatch(state: str, commit: str, run: str, bucket: Bucket, sqs, table, ecr, env=os.environ, now=None) -> int:
    now = now or time.time()
    if not switched_on(switches(bucket)):
        print("Archive-only towns aren't switched on (switches.json archive_only): nothing sent.")
        return 0
    if quiet(now):
        print("The daily runs have the job queue now: nothing sent; the state's next coverage job sends them.")
        return 0
    engine = env["ENGINE_VERSION"]
    towns = []
    for town in listing(bucket, state):
        # A town kept as having no config, while that stands, takes no job.
        kept = _kept(bucket, state, town["geoid"])
        if not (kept and kept.get("no_config") and fresh(kept, town, engine, now)):
            towns.append(town)
    if not towns:
        print(f"No archive-only towns to send in {state.upper()}.")
        return 0
    if why := daily_aws.image_waited(ecr, env["ENGINE_IMAGE_REPOSITORY"].split("/", 1)[-1], engine):
        print(f"Not sent: {why}. The state's next coverage job sends them.")
        return 1
    queue, sent, still, failed = env["ARCHIVE_QUEUE_URL"], 0, 0, 0
    for i in range(0, len(towns), daily_aws.SEND_AT_ONCE):
        marked = []
        for town in towns[i:i + daily_aws.SEND_AT_ONCE]:
            new = item_for(state, town, commit, run, now)
            try:
                if daily_aws.mark_queued(table, new, now, archive_aws.QUEUED_HOURS):
                    marked.append(new)
                else:
                    still += 1
            except Exception:  # botocore's errors: this town waits for the next send
                failed += 1
        not_sent = daily_aws.send(sqs, queue, marked)
        for new in marked:
            if new["town"] in not_sent:
                try:
                    daily_aws.unmark(table, new)
                except Exception:  # the mark runs out by itself
                    pass
        sent += len(marked) - len(not_sent)
        failed += len(not_sent)
    print(json.dumps({"state": state, "sent": sent, "still_queued": still, "failed": failed}))
    return 1 if failed else 0


def _last_check(body: bytes | None, state: str, geoid: str) -> bytes | None:
    """The last check, where it's this town's and of the format the engine reads; else None (checked afresh)."""
    try:
        found = json.loads(body) if body else None
    except ValueError:
        return None
    if (not isinstance(found, dict) or found.get("format") != VERIFY_FORMAT or found.get("version") != VERIFY_VERSION
            or found.get("geoid") != geoid or str(found.get("state")).lower() != state):
        return None
    return body


def prepare(item: dict, bucket: Bucket, root: Path, out: Path, engine: Path, engine_version: str, now=None,
            run=subprocess.run) -> tuple[int, str | None]:
    """The run's folder under out (see the module's docstring); (exit status, slug)."""
    now = now or time.time()
    state, geoid, town = item["state"], item["geoid"], dict(item["entry"])
    found = switches(bucket)
    off = found.get("off") if isinstance(found.get("off"), dict) else {}
    if not switched_on(found) or geoid in off:
        print(f"{state}-{geoid}: switched off since it was sent: not run.", file=sys.stderr)
        return 4, None
    town["off"] = sorted(set(town.get("off") or []) | {k.split(":", 1)[1] for k in off if k.startswith(f"{geoid}:")})
    slug = town.get("slug") or ""
    if not SLUG.fullmatch(slug):
        raise ValueError(f"{state}-{geoid}: its slug {slug!r} isn't one")
    out.mkdir(parents=True, exist_ok=True)
    (out / "entry.json").write_text(json.dumps(town, sort_keys=True))
    kept = _kept(bucket, state, geoid)
    if not fresh(kept, town, engine_version, now):
        (out / "list.json").write_text(json.dumps({"format": "publick-archive-towns", "version": 1, "state": state,
                                                   "towns": [town]}))
        stamp = datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")
        try:
            done = run([sys.executable, "-m", "pipeline.archive_only", "config", "--towns", str(out / "list.json"),
                        "--geoid", geoid, "--network", str(root), "--out", str(out / "config.toml")],
                       cwd=engine, capture_output=True, text=True, timeout=CONFIG_SECONDS)
        except subprocess.TimeoutExpired:
            done = subprocess.CompletedProcess([], 3, "", f"its website wasn't read within {CONFIG_SECONDS} seconds")
        if done.returncode == 0:
            kept = {"at": stamp, "config": (out / "config.toml").read_text()}
        elif done.returncode == 3:
            kept = {"at": stamp, "no_config": (done.stderr or "").strip()[-500:] or "no config"}
        else:
            raise RuntimeError(f"{state}-{geoid}: its config couldn't be written: {(done.stderr or '').strip()[-500:]}")
        kept["for"] = written_for(town, engine_version)
        bucket.put(f"{CONFIGS}/{state}/{geoid}.json", json.dumps(kept, sort_keys=True).encode())
    if kept.get("no_config"):
        print(f"{state}-{geoid}: no config ({kept['no_config']}); not run.", file=sys.stderr)
        return 3, None
    folder = out / "towns" / slug
    (folder / "config").mkdir(parents=True, exist_ok=True)
    (folder / "config" / f"{slug}.toml").write_text(kept["config"])
    (folder / "data" / "meetings").mkdir(parents=True, exist_ok=True)
    (folder / "data" / "meetings" / "meetings.json").write_text(json.dumps(EMPTY_STORE))
    last = _last_check(bucket.get(f"{VERIFY}/{state}/{geoid}.json"), state, geoid)
    if last is not None:
        (out / "verify.json").write_bytes(last)
    return 0, slug


def finish(item: dict, bucket: Bucket, out: Path) -> bool:
    """The run's check saved, where it wrote one this town's and it differs from the last; whether it was."""
    path = out / "verify.json"
    if not path.exists():
        return False
    body = path.read_bytes()
    if _last_check(body, item["state"], item["geoid"]) is None:
        return False
    key = f"{VERIFY}/{item['state']}/{item['geoid']}.json"
    if bucket.get(key) == body:
        return False
    bucket.put(key, body)
    return True


def item_of(text: str) -> dict:
    item = json.loads(text)
    if (item.get("kind") != "archive" or not STATE.fullmatch(str(item.get("state")))
            or not GEOID.fullmatch(str(item.get("geoid"))) or item.get("town") != f"{item['state']}-{item['geoid']}"
            or not isinstance(item.get("entry"), dict) or item["entry"].get("geoid") != item["geoid"]):
        raise ValueError(f"not an archive-only item: {item!r}")
    return item


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("dispatch")
    d.add_argument("--state", required=True)
    d.add_argument("--commit", required=True)
    d.add_argument("--run", required=True)
    for name in ("prepare", "finish"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True, type=Path)
        if name == "prepare":
            p.add_argument("--root", required=True, type=Path, help="the network's repository")
            p.add_argument("--engine", type=Path, default=Path("/engine"))
    args = parser.parse_args()
    import boto3
    from botocore.config import Config
    config = Config(retries={"mode": "adaptive", "max_attempts": 8})
    bucket = Bucket(boto3.client("s3", config=config), os.environ["COVERAGE_BUCKET"])
    if args.command == "dispatch":
        state = args.state.lower()
        if not STATE.fullmatch(state):
            parser.error(f"not a state: {args.state}")
        return dispatch(state, args.commit, args.run, bucket, boto3.client("sqs", config=config),
                        daily_aws.daily_table(), boto3.client("ecr", config=config))
    item = item_of(os.environ["ITEM"])
    if args.command == "prepare":
        status, slug = prepare(item, bucket, args.root, args.out, args.engine,
                               os.environ.get("PUBLICK_ENGINE_VERSION", ""))
        if slug:
            print(f"SLUG={slug}")
        return status
    finish(item, bucket, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
