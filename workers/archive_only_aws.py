"""The document archive of towns with no site of their own (the engine's pipeline/archive_only.py), on AWS Batch:
their items sent after each state's coverage job, and each item's run made ready and finished. The coverage bucket
(COVERAGE_BUCKET) holds what they read and write; the network has no folder for such a town.

    dispatch  (workers/coverage-state.sh, after the state's coverage job) The state's archive-only towns, from
              archive-towns/<st>.json, which the coverage job writes, each put on the archive-only queue
              (ARCHIVE_ONLY_QUEUE_URL) as an item {"kind": "archive-only", "town": "<st>-<geoid>", "state", "geoid",
              "entry", "commit", "run", "first_sent"}, largest first, in the town's own message group, marked queued in
              the daily table as archive_aws.py's are. That queue yields to the archive's (the feeder starts none of
              its jobs while archive.fifo has a town waiting), so the towns with sites are archived first. entry is the
              town's entry in the list, so its job needn't read the state's whole list. A state whose watch reads its
              meetings portal (watch.json's portal) sends its towns' items to the archive-portal queue instead
              (ARCHIVE_PORTAL_QUEUE_URL), as kind archive-portal (own_queue()): its own cap, fed ahead of the
              archive's and the other archive-only towns', so they never wait behind those. A portal state's town is
              sent there at once, even while an archive-only item of it stands (that item finishes unrun once fed:
              prepare); an archive-only town whose portal item is still queued or running isn't sent (again sends
              its next item). Sends nothing while
              switches.json's archive_only doesn't switch the state on (switched_on()). Its items are fed at any
              hour: the feeder stops archive-only jobs when the daily runs need their slots. Not sent: a town whose
              config is kept as none (below) and still fresh; and a town whose last run caught up (its archive had
              nothing more to do then) less than RUN_EVERY_HOURS ago, spread by its geoid, so one caught up the night
              before is sent again tonight, its listing read again at once (relist_now: document_archive --relist-now).
              A town's item still queued or running isn't sent again; a site's town is never in the list (the coverage job leaves out a town with a
              site, or that had one), and its item names its folder, never <st>-<geoid>, so no town is sent twice.
              Where the archive-fresh queue is given (ARCHIVE_FRESH_QUEUE_URL), also starts the state's watch (below)
              when none has run for WATCH_STALE and none is queued.
    watch     (workers/archive-town.sh, for a watch item) A state's portal watched between its coverage jobs: an item
              {"kind": "archive-fresh", "town": "<st>-watch", "state", "watch": true, "commit", "run"} on the
              archive-fresh queue, which sends its own next item WATCH_EVERY later (its not_before), so each state has
              one chain of them. Its run, holding the state's watch lease (vendor:watch-<st>, so two can't run at
              once): the engine's pipeline.portal_watch, given the state's list and the snapshot the last run kept
              (archive-config/<st>/watch.json), names the towns whose meetings on the state's portal changed since;
              each of them that's caught up (its own items don't bring it) and has no archive-only item queued or
              running (its mark) is sent a fresh item, an archive-only item
              of kind archive-fresh with relist_now, on the archive-fresh queue (yielding to the daily runs only, so
              it runs ahead of the backfill), marked queued in the town's archive-fresh group; then
              archive-only/<st>/listed.json is written in the documents bucket (the towns whose archive holds a
              document, less those switched off or no longer in the state's list, for the meetings MCP server);
              then the next item. watch.json names the next item's run (none
              when an item was queued already): an item that isn't it, nor sent by the run watch.json names (its
              after: that run couldn't write watch.json), does nothing (a job's retry after its run went through, a
              second chain), unless no watch has run for WATCH_STALE, when it takes the chain over. A state with
              no portal still has its chain, for listed.json; one switched off ends it, its listed.json emptied.
    prepare   (workers/archive-town.sh, for such an item) The run's folder under OUT: towns/<slug>/config/<slug>.toml,
              its config; towns/<slug>/data/meetings/meetings.json, an empty store; entry.json, the town's entry, its
              sources switched off since it was sent added to its off; and verify.json, its last check, where it has
              one that's this town's, of the format the engine reads. Not run (exit 5) when it's an archive-only item
              of a town whose portal item is queued or running (moved()). Not run (exit 4) when switches.json no longer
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
    again     (workers/archive-town.sh, after a whole run, once its item is finished; a fresh item's next is the
              town's own, on its own queue: own_queue()) A town still backfilling (the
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
import concurrent.futures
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
# A town of a state whose meetings portal its watch reads (its watch.json's portal: Rhode Island's): its own items on
# the archive-portal queue, which has a cap of its own and is fed ahead of the archive-only queue (own_queue()).
PORTAL = "archive-portal"
# A town's run sent by its state's watch (watch()), and the watch's own items: on the archive-fresh queue.
FRESH = "archive-fresh"
LIST, CONFIGS, VERIFY, SWITCHES = "archive-towns", "archive-config", "verify", "switches.json"
# How long after its first send a town's item is sent again by its own run (again()): the archive job command takes
# a commit of main's last fifteen days, an item may wait up to the queue's seven, and the commit its state's coverage
# job sent may be a few days old already (main's head when that job started).
AGAIN_DAYS = 5
# How long a town whose listing has more to read waits before its next item is fed: short, so the vendor's turns (the
# gate's limit, each request its reader's delay apart) are used rather than left free between a town's passes. The
# gate gives a turn in no order: a slot let go stays free at least this long and a job's start before its own town
# asks again, for a town waiting for one (below) to take.
LISTING_WAIT = 3 * 60
# The longest a town that keeps finding its vendor's turn taken waits before its next item is fed: a turn is held
# for one listing step at most (the engine's TURN_STEP_SECONDS), so one comes free well within it.
TURN_WAIT_MAX = 3600
CONFIG_DAYS, CONFIG_SPREAD_DAYS, NO_CONFIG_DAYS, CONFIG_SECONDS = 30, 7, 7, 900
# A town whose last run caught up is sent again after this many hours (and up to RUN_SPREAD_HOURS more, by its geoid):
# less than a day, so a town caught up last night is sent again by tonight's coverage job, whenever its run ran.
RUN_EVERY_HOURS, RUN_SPREAD_HOURS = 18, 4
# A state's watch: run every WATCH_EVERY; started again by dispatch, or taken over by any watch item, once none has run
# for WATCH_STALE; its queued mark kept WATCH_MARK_HOURS (past its wait, so a chain behind the daily runs isn't doubled,
# and short enough that a lost one is started again the next night); pipeline.portal_watch given WATCH_SECONDS.
WATCH_EVERY, WATCH_STALE, WATCH_MARK_HOURS, WATCH_SECONDS = 3 * 3600, 4 * 3600, 6, 15 * 60
WATCH, LISTED = "watch.json", "listed.json"
LISTED_FORMAT, WATCH_FORMAT = "publick-archive-listed", "publick-portal-watch"
# The documents bucket's archive-only towns (archive_only.prefix() in the engine), and holdings files read at once.
ARCHIVE_ONLY_PREFIX, HOLDINGS_READERS = "archive-only", 16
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

    def put(self, key: str, body: bytes, **more) -> None:
        self.client.put_object(Bucket=self.name, Key=key, Body=body, ContentType="application/json", **more)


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


def item_for(state: str, town: dict, commit: str, run: str, now: float, kind: str = KIND) -> dict:
    return {"kind": kind, "town": f"{state}-{town['geoid']}", "commit": commit, "run": run, "state": state,
            "geoid": town["geoid"], "entry": town, "first_sent": int(now)}


def watch_item(state: str, commit: str, now: float) -> dict:
    return {"kind": FRESH, "town": f"{state}-watch", "state": state, "watch": True, "commit": commit,
            "run": f"w{int(now)}"}


def is_portal(watched: dict) -> bool:
    """Whether a state's watch reads its meetings portal: its watch.json's portal, or, kept before that was, a
    snapshot (only a portal's watch keeps one)."""
    if "portal" in watched:
        return watched["portal"] is True
    return watched.get("snapshot") is not None


def own_queue(bucket: Bucket, state: str, env=os.environ) -> tuple[str | None, str]:
    """The queue and kind of a state's towns' own items: the archive-portal queue's for a state whose watch reads its
    meetings portal (is_portal()), where that queue is given; else the archive-only queue's (None where it isn't)."""
    if env.get("ARCHIVE_PORTAL_QUEUE_URL") and is_portal(_watch_kept(bucket, state)):
        return env["ARCHIVE_PORTAL_QUEUE_URL"], PORTAL
    return env.get("ARCHIVE_ONLY_QUEUE_URL") or None, KIND


def fresh_queue(env=os.environ) -> tuple[str | None, str]:
    """The queue a fresh item goes to, and its kind: the archive-fresh queue, else the archive-only queue (each queue
    takes only its own kind)."""
    if env.get("ARCHIVE_FRESH_QUEUE_URL"):
        return env["ARCHIVE_FRESH_QUEUE_URL"], FRESH
    return env.get("ARCHIVE_ONLY_QUEUE_URL") or None, KIND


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


def _stamp(now: float) -> str:
    return datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")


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
            and _age_days(kept.get("ran_at"), now) * 24 < RUN_EVERY_HOURS + _spread(town.get("geoid"),
                                                                                    RUN_SPREAD_HOURS)):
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
    queue, kind = own_queue(bucket, state, env)
    items, resting, moving = [], {}, 0
    for town in listing(bucket, state):
        town = with_off(town, found)
        kept = _kept(bucket, state, town["geoid"])
        if why := rests(kept, town, code, now):
            resting[why] = resting.get(why, 0) + 1
        elif kind == KIND and _marked_quietly(table, PORTAL, f"{state}-{town['geoid']}", now):
            # Its portal item still queued or running: its run sends its next item here (again). A portal state's
            # town is sent while an archive-only item of it stands: that item finishes unrun once it's fed (moved()),
            # and the feeder runs one job of a town at a time.
            moving += 1
        else:
            new = item_for(state, town, commit, run, now, kind)
            if kept and kept.get("caught_up"):
                # Caught up: only its listing has anything new, and the run reads it again at once.
                new["relist_now"] = True
            items.append(new)
    watched = seed_watch(state, commit, bucket, sqs, table, env, now)
    if not items:
        print(json.dumps({"state": state, "kind": kind, "sent": 0, "moving": moving, "resting": resting,
                          "watch": watched}))
        return 0
    if why := daily_aws.image_waited(ecr, env["ENGINE_IMAGE_REPOSITORY"].split("/", 1)[-1], env["ENGINE_VERSION"]):
        print(f"Not sent: {why}. The state's next coverage job sends them.")
        return 1
    sent, still, failed = send_marked(sqs, table, queue, items, now)
    print(json.dumps({"state": state, "kind": kind, "sent": sent, "still_queued": still, "failed": failed,
                      "moving": moving, "resting": resting, "watch": watched}))
    return 1 if failed else 0


def send_marked(sqs, table, queue: str, items: list[dict], now: float,
                hours: float = archive_aws.QUEUED_HOURS) -> tuple[int, int, int]:
    """Each item marked queued in its town's group and sent, unless its group's mark still stands (an item of it
    queued or running); (sent, still queued, failed). One not sent is unmarked."""
    sent, still, failed = 0, 0, 0
    for i in range(0, len(items), daily_aws.SEND_AT_ONCE):
        marked = []
        for new in items[i:i + daily_aws.SEND_AT_ONCE]:
            try:
                if daily_aws.mark_queued(table, new, now, hours):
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
    return sent, still, failed


def _watch_kept(bucket: Bucket, state: str) -> dict:
    try:
        kept = json.loads(bucket.get(f"{CONFIGS}/{state}/{WATCH}") or b"{}")
    except ValueError:
        print(f"{state}: its {WATCH} isn't JSON: read as a state with no watch (its towns sent as {KIND}).",
              file=sys.stderr)
        return {}
    return kept if isinstance(kept, dict) else {}


def seed_watch(state: str, commit: str, bucket: Bucket, sqs, table, env=os.environ, now=None) -> str:
    """The state's watch started (its first item sent at once), where the archive-fresh queue is given and no watch has
    run for WATCH_STALE; and none is queued (its mark: a chain held back behind the daily runs isn't doubled). What
    was done, for the log."""
    now = now or time.time()
    if not env.get("ARCHIVE_FRESH_QUEUE_URL"):
        return "no queue"
    if _age_days(_watch_kept(bucket, state).get("ran_at"), now) * 86400 < WATCH_STALE:
        return "running"
    try:
        sent, still, _ = send_marked(sqs, table, env["ARCHIVE_FRESH_QUEUE_URL"], [watch_item(state, commit, now)],
                                     now, WATCH_MARK_HOURS)
    except Exception as e:  # botocore's errors: the next coverage job starts it
        return f"not started ({type(e).__name__})"
    return "started" if sent else "queued" if still else "not started"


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


def again(item: dict, bucket: Bucket, out: Path, sqs, table, queue: str, now=None, kind: str = KIND) -> bool:
    """The town's next item sent, where its run left it still backfilling (the module's docstring), as `kind` on
    `queue` (own_queue()); whether it was."""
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
    # A fresh item's next is the town's own (on its queue): its listing was read again.
    new = dict(item, kind=kind, attempt=int(item.get("attempt") or 0) + 1)
    for key in ("not_before", "turn_waits", "relist_now"):
        new.pop(key, None)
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
    """An archive-only town's item (of any of its kinds), or a state's watch item (watch: true)."""
    item = json.loads(text)
    if item.get("kind") not in (KIND, PORTAL, FRESH) or not STATE.fullmatch(str(item.get("state"))):
        raise ValueError(f"not an archive-only item: {item!r}")
    if item.get("watch") is True:
        if item["kind"] != FRESH or item.get("town") != f"{item['state']}-watch" or "geoid" in item:
            raise ValueError(f"not a watch item: {item!r}")
        return item
    if ("watch" in item or not GEOID.fullmatch(str(item.get("geoid")))
            or item.get("town") != f"{item['state']}-{item['geoid']}"
            or not isinstance(item.get("entry"), dict) or item["entry"].get("geoid") != item["geoid"]):
        raise ValueError(f"not an archive-only item: {item!r}")
    return item


def portal_watch(state: str, towns: list[dict], snapshot, out: Path, engine: Path,
                 run=subprocess.run) -> tuple[dict | None, str]:
    """The engine's pipeline.portal_watch on the state's list and the last snapshot: its answer ({"portal",
    "changed", "snapshot"}), or None and why not. An engine without it is a state with no portal."""
    out.mkdir(parents=True, exist_ok=True)
    (out / "watch-towns.json").write_text(json.dumps({"format": "publick-archive-towns", "version": 1,
                                                      "state": state, "towns": towns}))
    (out / "watch-snapshot.json").unlink(missing_ok=True)
    if snapshot is not None:
        (out / "watch-snapshot.json").write_text(json.dumps(snapshot))
    try:
        done = run([sys.executable, "-m", "pipeline.portal_watch", state, "--towns", str(out / "watch-towns.json"),
                    "--snapshot", str(out / "watch-snapshot.json"), "--out", str(out / "watch-out.json")],
                   cwd=engine, capture_output=True, text=True, timeout=WATCH_SECONDS)
    except subprocess.TimeoutExpired:
        return None, f"not done within {WATCH_SECONDS} seconds"
    if done.returncode != 0:
        if "No module named pipeline.portal_watch" in (done.stderr or ""):
            return {"portal": False, "changed": [], "snapshot": snapshot}, "this engine has no portal watch"
        return None, (done.stderr or "").strip()[-500:] or f"exit {done.returncode}"
    try:
        found = json.loads((out / "watch-out.json").read_text())
    except (OSError, ValueError):
        return None, "no answer written"
    if (not isinstance(found, dict) or found.get("format") != WATCH_FORMAT or found.get("version") != 1
            or found.get("state") != state or not isinstance(found.get("changed"), list)):
        return None, "not a version 1 answer for this state"
    return found, ""


def _holds(docs: Bucket, state: str, geoid: str) -> bool:
    """Whether the town's archive holds a document (its holdings.json: a source's total of one or more)."""
    try:
        found = json.loads(docs.get(f"{ARCHIVE_ONLY_PREFIX}/{state}/{geoid}/archive/holdings.json") or b"{}")
    except ValueError:
        return False
    sources = found.get("sources") if isinstance(found, dict) else None
    return isinstance(sources, dict) and any(
        isinstance(s, dict) and type(s.get("total")) is int and s["total"] > 0 for s in sources.values())


def write_listed(docs: Bucket, public_url: str, state: str, towns: list[dict], before: dict | None,
                 always=False) -> dict:
    """archive-only/<st>/listed.json, the state's towns whose archive holds a document, written where it changed (or
    always); the towns listed ({geoid: slug}). Only the towns given (the state's list, less those switched off): one
    dropped from the list or switched off is dropped here too, since the meetings MCP server reads only this file. A
    town listed before isn't read again (an archive is never emptied): only the others' holdings are read,
    HOLDINGS_READERS at once."""
    always = always or not isinstance(before, dict)
    before = before if isinstance(before, dict) else {}
    held = {t["geoid"] for t in towns if t["geoid"] in before}
    unread = [t["geoid"] for t in towns if t["geoid"] not in held]
    if unread:
        with concurrent.futures.ThreadPoolExecutor(HOLDINGS_READERS) as pool:
            held |= {g for g, holds in zip(unread, pool.map(lambda g: _holds(docs, state, g), unread)) if holds}
    listed = {t["geoid"]: t["slug"] for t in towns if t["geoid"] in held and SLUG.fullmatch(str(t.get("slug")))}
    if always or listed != before:
        base = public_url.rstrip("/")
        body = {"format": LISTED_FORMAT, "version": 1, "state": state,
                "towns": [{"slug": slug, "archive": f"{base}/{ARCHIVE_ONLY_PREFIX}/{state}/{geoid}/archive/"}
                          for geoid, slug in sorted(listed.items(), key=lambda gs: gs[1])]}
        docs.put(f"{ARCHIVE_ONLY_PREFIX}/{state}/{LISTED}", json.dumps(body, indent=1).encode(),
                 CacheControl="max-age=300")
    return listed


def watch(item: dict, bucket: Bucket, docs: Bucket, public_url: str, sqs, table, engine: Path, out: Path,
          env=os.environ, now=None, run=subprocess.run, lease=daily_aws.acquire, unlease=daily_aws.release) -> int:
    """A state's watch item's run (the module's docstring); its exit status."""
    now = now or time.time()
    state = item["state"]
    found = switches(bucket)
    if not switched_on(found, state):
        print(f"{state}: archive-only towns switched off: the watch ends (dispatch starts it again).")
        try:  # none listed, so the MCP server lists none of the state's towns
            write_listed(docs, public_url, state, [], None)
            kept = _watch_kept(bucket, state)
            if kept:
                bucket.put(f"{CONFIGS}/{state}/{WATCH}", json.dumps(dict(kept, listed={}), sort_keys=True).encode())
        except Exception as e:  # botocore's errors
            print(f"{state}: {LISTED} couldn't be emptied ({type(e).__name__}).", file=sys.stderr)
            return 1
        return 0
    kept = _watch_kept(bucket, state)
    if (kept.get("next") not in (None, item["run"], item.get("after"))
            and _age_days(kept.get("ran_at"), now) * 86400 < WATCH_STALE):
        print(f"{state}: not the watch's next item ({kept.get('next')}): nothing done.")
        return 0
    if not lease(table, f"watch-{state}", item["run"], 1, job="", wait=0):
        print(f"{state}: another watch item is running: nothing done.")
        return 0
    status, log = 0, {"state": state}
    try:
        kept = _watch_kept(bucket, state)  # again, under the lease: a run that just ended may have written it
        if (kept.get("next") not in (None, item["run"], item.get("after"))
                and _age_days(kept.get("ran_at"), now) * 86400 < WATCH_STALE):
            print(f"{state}: not the watch's next item ({kept.get('next')}): nothing done.")
            return 0
        try:
            portal = is_portal(kept)  # kept while the watch can't say
            towns = [with_off(t, found) for t in listing(bucket, state)]
            off = found.get("off") if isinstance(found.get("off"), dict) else {}
            answer, why = portal_watch(state, towns, kept.get("snapshot"), out, engine, run)
            snapshot = kept.get("snapshot")
            if answer is None:
                print(f"{state}: the portal watch failed: {why}", file=sys.stderr)
                status = 1
            else:
                portal = answer.get("portal") is True
                log.update(portal=portal, changed=len(answer["changed"]), why=why or None)
                queue, kind = fresh_queue(env)
                code, by_geoid, items, skipped = config_code(engine), {t["geoid"]: t for t in towns}, [], {}
                for geoid in sorted({str(g) for g in answer["changed"]}):
                    town = by_geoid.get(geoid)
                    town_kept = _kept(bucket, state, geoid) if town and geoid not in off else None
                    why_not = ("not listed" if not town else "off" if geoid in off
                               else "not caught up" if not (town_kept and town_kept.get("caught_up"))
                               else "no config" if rests(town_kept, town, code, now) == "no config"
                               else "queued" if any(_marked(table, k, f"{state}-{geoid}", now)
                                                    for k in (KIND, PORTAL)) else None)
                    if why_not:
                        skipped[why_not] = skipped.get(why_not, 0) + 1
                    else:
                        items.append(dict(item_for(state, town, item["commit"], item["run"], now, kind),
                                          relist_now=True))
                sent, still, failed = (send_marked(sqs, table, queue, items, now) if items and queue
                                       else (0, 0, len(items)))
                log.update(sent=sent, still_queued=still, failed=failed, skipped=skipped)
                # A send that failed keeps the last snapshot, so the next watch finds the change again.
                if not failed:
                    snapshot = answer.get("snapshot")
                status = 1 if failed else 0
            try:
                listed = write_listed(docs, public_url, state, [t for t in towns if t["geoid"] not in off],
                                      kept.get("listed"))
                log["listed"] = len(listed)
            except Exception as e:  # botocore's errors: written by the next watch
                print(f"{state}: {LISTED} couldn't be written ({type(e).__name__}).", file=sys.stderr)
                listed, status = kept.get("listed"), 1
        except Exception as e:  # the list unreadable, botocore's errors: the chain goes on
            print(f"{state}: the watch failed ({type(e).__name__}: {e}).", file=sys.stderr)
            snapshot, listed, status = kept.get("snapshot"), kept.get("listed"), 1
        nxt = dict(watch_item(state, item["commit"], now), not_before=int(now + WATCH_EVERY), after=item["run"])
        if nxt["run"] == item["run"]:
            nxt["run"] += "n"
        log["next"] = send_next_watch(item, nxt, sqs, table, env, now)
        try:  # the next item's run; none when it wasn't sent (one queued already, or none: dispatch starts it)
            bucket.put(f"{CONFIGS}/{state}/{WATCH}", json.dumps(
                {"ran_at": _stamp(now), "next": nxt["run"] if log["next"] == "sent" else None,
                 "snapshot": snapshot, "listed": listed or {}, "portal": portal}, sort_keys=True).encode())
        except Exception as e:  # botocore's errors: the next item names this run (its after)
            print(f"{state}: {WATCH} couldn't be written ({type(e).__name__}).", file=sys.stderr)
            status = 1
        status = status or log["next"] not in ("sent", "another queued")
    finally:
        try:
            unlease(table, f"watch-{state}", item["run"])
        except Exception:  # the lease runs out by itself
            pass
    print(json.dumps(log))
    return int(status)


def _marked(table, kind: str, town: str, now: float) -> bool:
    """Whether the town's group of that kind is marked queued (an item queued or running)."""
    found = table.get_item(Key={"key": f"queued:{daily_aws.group(kind, town)}"}, ConsistentRead=True).get("Item")
    return bool(found) and int(found.get("until", 0)) >= now


def _marked_quietly(table, kind: str, town: str, now: float) -> bool:
    """_marked(), or False where the mark can't be read (botocore's errors): the town is sent, as before its state's
    portal was read."""
    try:
        return _marked(table, kind, town, now)
    except Exception:  # botocore's errors
        return False


def moved(item: dict, bucket: Bucket, table, env=os.environ, now=None) -> bool:
    """Whether an archive-only item is of a town now sent to the archive-portal queue (own_queue()) whose portal item
    is queued or running: that item does the town's work, so this one finishes unrun. Where the mark can't be read,
    it runs (its again() doesn't send a second item while the portal item's mark stands)."""
    if item.get("kind") != KIND or own_queue(bucket, item["state"], env)[1] != PORTAL:
        return False
    return _marked_quietly(table, PORTAL, item["town"], now or time.time())


def send_next_watch(item: dict, nxt: dict, sqs, table, env, now: float) -> str:
    """The watch's next item, its queued mark handed over from this one's; what was done."""
    queue = env.get("ARCHIVE_FRESH_QUEUE_URL") or env.get("QUEUE_URL")
    try:
        daily_aws.unmark(table, item)
    except Exception:  # botocore's errors: the mark runs out within WATCH_MARK_HOURS
        pass
    try:
        sent, still, _ = send_marked(sqs, table, queue, [nxt], now, WATCH_MARK_HOURS)
    except Exception as e:  # botocore's errors: dispatch starts it again
        return f"not sent ({type(e).__name__})"
    return "sent" if sent else "another queued" if still else "not sent"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("dispatch")
    d.add_argument("--state", required=True)
    d.add_argument("--commit", required=True)
    d.add_argument("--run", required=True)
    d.add_argument("--engine", type=Path, default=Path("/engine"))
    for name in ("prepare", "finish", "again", "watch"):
        p = sub.add_parser(name)
        p.add_argument("--out", required=True, type=Path)
        if name in ("prepare", "watch"):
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
    if (args.command == "watch") != (item.get("watch") is True):
        parser.error(f"{args.command} isn't for this item: {item['town']}")
    if args.command == "watch":
        import tomllib
        storage = tomllib.loads((args.root / "defaults" / "network.toml").read_text())["storage"]
        docs = Bucket(boto3.client("s3", region_name=storage["region"], config=config), storage["bucket"])
        return watch(item, bucket, docs, storage["public_url"], boto3.client("sqs", config=config),
                     daily_aws.daily_table(), args.engine, args.out)
    if args.command == "prepare":
        if moved(item, bucket, daily_aws.daily_table()):
            print(f"{item['town']}: its portal item is queued or running: this archive-only item isn't run.",
                  file=sys.stderr)
            return 5
        status, slug = prepare(item, bucket, args.root, args.out, args.engine)
        if slug:
            print(f"SLUG={slug}")
        return status
    if args.command == "again":
        # The town's own queue (own_queue()): an item's own queue is the one it came from where the job isn't told
        # it; without one, its state's next coverage job sends it.
        env = dict(os.environ)
        own = {KIND: "ARCHIVE_ONLY_QUEUE_URL", PORTAL: "ARCHIVE_PORTAL_QUEUE_URL"}.get(item["kind"])
        if own and not env.get(own):
            env[own] = env.get("QUEUE_URL", "")
        queue, kind = own_queue(bucket, item["state"], env)
        sent = queue is not None and again(item, bucket, args.out, boto3.client("sqs", config=config),
                                           daily_aws.daily_table(), queue, kind=kind)
        print(f"{item['town']}: {'its next item sent' if sent else 'not sent again'}.")
        return 0
    finish(item, bucket, args.out)
    return 0


if __name__ == "__main__":
    sys.exit(main())
