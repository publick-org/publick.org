"""The document archive of towns with no site of their own (the engine's pipeline/archive_only.py), on AWS Batch:
their items sent after each state's coverage job, and each item's run made ready and finished. The coverage bucket
(COVERAGE_BUCKET) holds what they read and write; the network has no folder for such a town.

    dispatch  (workers/coverage-state.sh, after the state's coverage job) The state's archive-only towns, from
              archive-towns/<st>.json, which the coverage job writes, each put on the archive-only queue
              (ARCHIVE_ONLY_QUEUE_URL) as an item {"kind": "archive-only", "town": "<st>-<geoid>", "state", "geoid",
              "entry", "commit", "run", "first_sent"}, largest first, in the town's own message group, marked queued in
              the daily table as archive_aws.py's are. That queue yields to the archive's (the feeder starts none of
              its jobs while archive.fifo has a town waiting), so the towns with sites are archived first. entry is the
              town's entry in the list, so its job needn't read the state's whole list. Sends nothing while
              switches.json's archive_only doesn't switch the state on (switched_on()). Its items are fed at any
              hour: the feeder stops archive-only jobs when the daily runs need their slots. Not sent: a town whose
              config is kept as none (below) and still fresh; and a town whose last run caught up (its archive had
              nothing more to do then) less than RUN_EVERY_DAYS ago, spread by its geoid. A town's item still queued or
              running isn't sent again; a site's town is never in the list (the coverage job leaves out a town with a
              site, or that had one), and its item names its folder, never <st>-<geoid>, so no town is sent twice.
    prepare   (workers/archive-town.sh, for such an item) The run's folder under OUT: towns/<slug>/config/<slug>.toml,
              its config; towns/<slug>/data/meetings/meetings.json, an empty store; entry.json, the town's entry, its
              sources switched off since it was sent added to its off; and verify.json, its last check, where it has
              one that's this town's, of the format the engine reads. Not run (exit 4) when switches.json no longer
              turns its state's archive-only towns on, or switches the town off. A town that's had a site since it
              was sent runs once more as it was sent (under its own prefix), and isn't sent again by dispatch: the
              next list leaves it out (again may send it for a few days more while it's backfilling). The
              config is the one kept at archive-config/<st>/<geoid>.json while it was written for the same entry (its
              website, sources and those switched off) and the same engine code that writes configs
              (pipeline/archive_only.py and new_town.py, config_code()), and is younger than CONFIG_DAYS (spread over
              a further CONFIG_SPREAD_DAYS by the town's geoid, so towns first written together aren't read again
              together); else it's written again by the engine's pipeline.archive_only config, within CONFIG_SECONDS,
              and kept. A town the engine gives no config for, or whose website doesn't answer in time, is kept as
              such for NO_CONFIG_DAYS, and not run (exit 3). Prints SLUG=... for the script.
    finish    (workers/archive-town.sh, after the run, or once it's stopped) The run's check (verify.json) saved to
              verify/<st>/<geoid>.json, where it differs from the one kept; and, where the run wrote its summary
              (summary.json: document_archive --summary), when it ran and whether it caught up (more_now false),
              kept with the town's config for dispatch.
    again     (workers/archive-town.sh, after a whole run, once its item is finished) A town still backfilling (the
              run's summary: more to download now, some downloaded, no error) sent its next item at once, in place of
              waiting for its state's next coverage job: the same item as it ran (at main's commit, where the run moved
              to it: archive-town.sh), its attempt counted, marked queued. One whose listing got somewhere and has more
              to read on its next pass (listing_more: a step that read what fits its turn) is sent too, to be fed
              LISTING_WAIT later (its not_before). One whose listing waited for a vendor's turn and got none
              (listing_turn_wait) is sent to wait longer each time it gets none: LISTING_WAIT doubled for each such run
              in a row (the item's turn_waits), at most TURN_WAIT_MAX, and up to a quarter more at random, so towns that
              found the turn taken don't all come back together. Not while its state or the town is switched off, nor
              after AGAIN_DAYS from its first send (its commit, where its runs didn't move to main's, must stay within
              the job command's fifteen days); its state's next coverage job sends it then.

Run dispatch with credentials that may read the coverage bucket, send to the queue, write the daily table and
describe the images; prepare and finish with the archive job's role.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import re
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import archive_aws  # noqa: E402
import daily_aws  # noqa: E402

KIND = "archive-only"
LIST, CONFIGS, VERIFY, SWITCHES = "archive-towns", "archive-config", "verify", "switches.json"
# How long after its first send a town's item is sent again by its own run (again()): the archive job command takes
# a commit of main's last fifteen days, an item may wait up to the queue's seven, and the commit its state's coverage
# job sent may be a few days old already (main's head when that job started).
AGAIN_DAYS = 5
# How long a town whose listing has more to read waits before its next item is fed: long enough for the other towns
# waiting for the same vendor's turn to take theirs.
LISTING_WAIT = 20 * 60
# The longest a town that keeps finding its vendor's turn taken waits before its next item is fed.
TURN_WAIT_MAX = 6 * 3600
CONFIG_DAYS, CONFIG_SPREAD_DAYS, NO_CONFIG_DAYS, CONFIG_SECONDS = 30, 7, 7, 900
# A town whose last run caught up is sent again after this many days (and up to RUN_SPREAD_DAYS more, by its geoid).
RUN_EVERY_DAYS, RUN_SPREAD_DAYS = 7, 3
# The engine's files that write a town's config, with every pipeline module they import (config_code()): a kept config
# stands while they're the same.
CONFIG_CODE = ("pipeline/archive_only.py", "pipeline/new_town.py")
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


def switches(bucket: Bucket) -> dict:
    body = bucket.get(SWITCHES)
    try:
        found = json.loads(body) if body else {}
    except ValueError:
        return {}
    return found if isinstance(found, dict) else {}


def switched_on(found: dict, state: str) -> bool:
    """Whether the switches turn the state's archive-only towns' runs on: true (every state), or a list naming it."""
    on = found.get("archive_only")
    return on is True or (isinstance(on, list) and state in on)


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
    return {"kind": KIND, "town": f"{state}-{town['geoid']}", "commit": commit, "run": run, "state": state,
            "geoid": town["geoid"], "entry": town, "first_sent": int(now)}


def config_code(engine: Path) -> str:
    """The engine's code that writes a town's config, as one digest: CONFIG_CODE's files and each pipeline module they
    import (the helper's readers), so a kept config stands while they're the same, whatever else of the engine has
    changed. A file that isn't there is named in the digest, so a rename doesn't leave it as it was."""
    import ast
    names = set(CONFIG_CODE)
    for name in CONFIG_CODE:
        try:
            tree = ast.parse((engine / name).read_text())
        except (OSError, SyntaxError):
            continue
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module == "pipeline":
                names |= {f"pipeline/{a.name}.py" for a in node.names}
            elif isinstance(node, ast.ImportFrom) and (node.module or "").startswith("pipeline."):
                names.add(node.module.replace(".", "/") + ".py")
    digest = hashlib.sha256()
    for name in sorted(names):
        path = engine / name
        digest.update(name.encode() + b"\0" + (path.read_bytes() if path.is_file() else b"missing") + b"\0")
    return digest.hexdigest()


def with_off(town: dict, found: dict) -> dict:
    """The town's entry with the sources the switches turn off since it was listed added to its off."""
    off = found.get("off") if isinstance(found.get("off"), dict) else {}
    prefix = f"{town['geoid']}:"
    return {**town, "off": sorted(set(town.get("off") or []) | {k[len(prefix):] for k in off if k.startswith(prefix)})}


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


def _spread(geoid, days: int) -> int:
    return int(hashlib.sha256(str(geoid).encode()).hexdigest()[:8], 16) % (days + 1)


def fresh(kept: dict | None, town: dict, engine: str, now: float) -> bool:
    """Whether a kept config (or none) stands for the town: written for this entry and engine code, young enough."""
    if not isinstance(kept, dict) or kept.get("for") != written_for(town, engine):
        return False
    if kept.get("no_config"):
        return _age_days(kept.get("at"), now) < NO_CONFIG_DAYS
    return bool(kept.get("config")) and _age_days(kept.get("at"), now) < CONFIG_DAYS + _spread(town.get("geoid"),
                                                                                              CONFIG_SPREAD_DAYS)


def rests(kept: dict | None, town: dict, engine: str, now: float) -> str | None:
    """Why a town isn't sent tonight, or None: no config, while that stands; or caught up on a run lately."""
    if not isinstance(kept, dict):
        return None
    if kept.get("no_config") and fresh(kept, town, engine, now):
        return "no config"
    if (kept.get("caught_up") and kept.get("for") == written_for(town, engine)
            and _age_days(kept.get("ran_at"), now) < RUN_EVERY_DAYS + _spread(town.get("geoid"), RUN_SPREAD_DAYS)):
        return "caught up"
    return None


def _kept(bucket: Bucket, state: str, geoid: str) -> dict | None:
    try:
        kept = json.loads(bucket.get(f"{CONFIGS}/{state}/{geoid}.json") or b"null")
    except ValueError:
        return None
    return kept if isinstance(kept, dict) else None


def dispatch(state: str, commit: str, run: str, bucket: Bucket, sqs, table, ecr, engine: Path, env=os.environ,
             now=None) -> int:
    now = now or time.time()
    found = switches(bucket)
    if not switched_on(found, state):
        print(f"Archive-only towns aren't switched on in {state} (switches.json archive_only): nothing sent.")
        return 0
    code = config_code(engine)
    towns, resting = [], {}
    for town in listing(bucket, state):
        town = with_off(town, found)
        if why := rests(_kept(bucket, state, town["geoid"]), town, code, now):
            resting[why] = resting.get(why, 0) + 1
        else:
            towns.append(town)
    if not towns:
        print(json.dumps({"state": state, "sent": 0, "resting": resting}))
        return 0
    if why := daily_aws.image_waited(ecr, env["ENGINE_IMAGE_REPOSITORY"].split("/", 1)[-1], env["ENGINE_VERSION"]):
        print(f"Not sent: {why}. The state's next coverage job sends them.")
        return 1
    queue, sent, still, failed = env["ARCHIVE_ONLY_QUEUE_URL"], 0, 0, 0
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
    print(json.dumps({"state": state, "sent": sent, "still_queued": still, "failed": failed, "resting": resting}))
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


def prepare(item: dict, bucket: Bucket, root: Path, out: Path, engine: Path, now=None,
            run=subprocess.run) -> tuple[int, str | None]:
    """The run's folder under out (see the module's docstring); (exit status, slug)."""
    now = now or time.time()
    state, geoid = item["state"], item["geoid"]
    found = switches(bucket)
    off = found.get("off") if isinstance(found.get("off"), dict) else {}
    if not switched_on(found, state) or geoid in off:
        print(f"{state}-{geoid}: switched off since it was sent: not run.", file=sys.stderr)
        return 4, None
    town = with_off(dict(item["entry"]), found)
    engine_version = config_code(engine)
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
        kept = {**{k: v for k, v in (_kept(bucket, state, geoid) or {}).items() if k in ("ran_at", "caught_up")},
                **kept, "for": written_for(town, engine_version)}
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


def record_run(item: dict, bucket: Bucket, out: Path, now: float) -> bool:
    """When the run ran, and whether it caught up, kept with the town's config, where the run wrote its summary."""
    try:
        summary = json.loads((out / "summary.json").read_text())
    except (OSError, ValueError):
        return False
    kept = _kept(bucket, item["state"], item["geoid"])
    if not isinstance(summary, dict) or not kept:
        return False
    # Caught up: nothing left to download, its listing read back to since in full, and no error.
    kept.update(ran_at=datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds"),
                caught_up=(summary.get("more_now") is False and summary.get("listing_complete") is True
                           and not summary.get("errors")))
    bucket.put(f"{CONFIGS}/{item['state']}/{item['geoid']}.json", json.dumps(kept, sort_keys=True).encode())
    return True


def finish(item: dict, bucket: Bucket, out: Path, now=None) -> bool:
    """The run's check saved, where it wrote one this town's and it differs from the last; whether it was. And the
    run recorded (record_run()), after: a record that can't be saved costs only an early run."""
    try:
        return _save_check(item, bucket, out)
    finally:
        try:
            record_run(item, bucket, out, now or time.time())
        except Exception as e:  # botocore's errors: the town is sent as one with more to do
            print(f"{item['state']}-{item['geoid']}: its run couldn't be recorded ({type(e).__name__}).",
                  file=sys.stderr)


def again(item: dict, bucket: Bucket, out: Path, sqs, table, queue: str, now=None) -> bool:
    """The town's next item sent, where its run left it still backfilling (the module's docstring); whether it was."""
    now = now or time.time()
    try:
        summary = json.loads((out / "summary.json").read_text())
    except (OSError, ValueError):
        return False
    found = switches(bucket)
    off = found.get("off") if isinstance(found.get("off"), dict) else {}
    first = item.get("first_sent")
    if (not isinstance(summary, dict) or not switched_on(found, item["state"]) or item["geoid"] in off
            or not isinstance(first, (int, float)) or now - first > AGAIN_DAYS * 86400):
        return False
    backfilling = (summary.get("more_now") is True and not summary.get("errors")
                   and isinstance(summary.get("archived"), int) and summary["archived"] > 0)
    listing = summary.get("listing_more") is True
    turn_wait = summary.get("listing_turn_wait") is True
    if not (backfilling or listing or turn_wait):
        return False
    new = dict(item, attempt=int(item.get("attempt") or 0) + 1)
    new.pop("not_before", None)
    new.pop("turn_waits", None)
    if listing and not backfilling:
        new["not_before"] = int(now + LISTING_WAIT)
    elif not backfilling:
        waits = item.get("turn_waits") if type(item.get("turn_waits")) is int and item["turn_waits"] >= 0 else 0
        wait = min(LISTING_WAIT * 2 ** min(waits, 16), TURN_WAIT_MAX) * random.uniform(1, 1.25)
        new["not_before"], new["turn_waits"] = int(now + wait), waits + 1
    if not daily_aws.mark_queued(table, new, now, archive_aws.QUEUED_HOURS):
        return False
    if daily_aws.send(sqs, queue, [new]):
        try:
            daily_aws.unmark(table, new)
        except Exception:  # botocore's errors: the mark runs out by itself, as dispatch's
            pass
        return False
    return True


def _save_check(item: dict, bucket: Bucket, out: Path) -> bool:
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
    if (item.get("kind") != KIND or not STATE.fullmatch(str(item.get("state")))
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
    d.add_argument("--engine", type=Path, default=Path("/engine"))
    for name in ("prepare", "finish", "again"):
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
                        daily_aws.daily_table(), boto3.client("ecr", config=config), args.engine)
    item = item_of(os.environ["ITEM"])
    if args.command == "prepare":
        status, slug = prepare(item, bucket, args.root, args.out, args.engine)
        if slug:
            print(f"SLUG={slug}")
        return status
    if args.command == "again":
        sent = again(item, bucket, args.out, boto3.client("sqs", config=config), daily_aws.daily_table(),
                     os.environ["QUEUE_URL"])
        print(f"{item['town']}: {'its next item sent' if sent else 'not sent again'}.")
        return 0
    finish(item, bucket, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
