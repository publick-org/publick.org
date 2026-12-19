"""Daily runs of the towns set to `[runs] daily = "aws"`, run by workers on AWS Batch: network.yml's plan and aws job,
and the commands its workers use.

    split     (network.yml's plan) Reads the plan's matrix on stdin and writes {"matrix": the matrix less the towns
              set to `[runs] daily = "aws"`, "aws": those towns}. A town set to "aws" that can't run there stays in the
              matrix, with a warning: its data isn't kept in the bucket alone ([town_data] mode = "store"). The plan
              then fails for the towns left in the matrix; nothing runs them on GitHub.
    dispatch  (network.yml's aws job) Checks that the image repository's `current-daily` image is the engine
              engine-version pins, asking again for up to IMAGE_WAIT seconds while it isn't (the image workflow,
              started by the same push, is still building it): if it still isn't, nothing is sent, and the towns
              wait for the next run. Then marks each town queued in the daily table (DAILY_TABLE), unless its run from
              an earlier send is still queued or running, and puts an item a town on the daily queue
              (DAILY_QUEUE_URL), in the town's message group (<town>:daily, or <town>:publish for a run that only
              publishes), so one town's runs never overlap. The queue's feeder submits a Batch job for each. It
              doesn't wait for them: each town's run record, which
              its job pushes, is what the home job reads, then or at its next run. It says how many items wait, and
              lists by town the items in the dead-letter queue, and in those of the other queues the job names
              (REPORTED_QUEUES: the first fetches', the archive's). A publish also writes its item as the town's
              wanted publish (want()): on its daily group, and, for a town whose publish is still queued or
              running, on its publish group, which is then marked again in case that run ended meanwhile. A run's
              worker sends the wanted publish when it finishes, if it built an older commit (finish()), so a push
              that came while the town's run was under way isn't lost.
    keep      (a worker) Keeps its item hidden while the run goes on, and renews its job's vendor turns, every 5 minutes
              (KEEP_EVERY), until stopped.
    hold      (a worker stopped by a signal) Hides its item for HOLD_SECONDS, so Batch's next attempt of the job,
              not a new job, runs the town again.
    ran       (a worker, first) Exits 4 if the item has already been finished: a job given it again with a handle
              that had gone stale doesn't run the town a second time.
    finish    (a worker) Records the item done, deletes it, and takes away the town's queued mark: the run is over,
              whatever its result. Then sends the publish wanted of its group, if it ran at an older commit than
              the publish's, or (a publish) `--not-run`, given up before its run (send_wanted()).
    floor     (a worker, before its run) `floor COMMIT`: prints the item as it runs at COMMIT, main's latest, a later
              commit than the item's that pins the image's engine. The item's commit is the oldest it runs at: a push
              made while it waited is in what it builds.
    moved     (a worker whose image is a newer engine than its item's commit pins: engine-version moved while the
              item waited) `moved COMMIT`: prints the item as it runs at COMMIT, a later commit on main that pins
              the image's engine, for the worker to run in the same job. Exits 1, saying why, for an item moved once
              already, a collect (given up, and its batch's next collect sent: requeue), or a town whose queued mark
              isn't this item's run any more (it ran out, so a later send may be queued behind it): those are given
              up.
    follow    (a worker) Puts the item that follows on the queue: a collect of the town's summaries batch, due
              BATCH_WAIT later, in the town's group, behind this one. Its attempts count from 1 again for a new
              batch (one the last collect sent, such as its translations).
    requeue   (a worker giving up a collect before its run: its image not the engine its commit pins, or its data
              not pulled) `requeue [--commit COMMIT]`: puts the same batch's next collect on the queue, as
              follow does, under COLLECT_ATTEMPTS, at COMMIT if given (main's, when it pins the image's engine and
              the item's commit doesn't), else at the item's own, and due at random within REQUEUE_SPREAD after
              BATCH_WAIT, so the collects a shared failure gives up together (an image not built yet, the town data
              bucket out) come back apart. Without it the batch waits for the town's next daily run, which can be
              more than a day off. Does nothing for an item that isn't a collect. A collect sent again at main's
              commit may run a newer engine than the one that sent its batch: the engine reads an older engine's
              batch file (its pipeline/summarize.py, BATCH_FILE).
    again     (a worker, after a town's first fetch item, kind first) Decides from what the town's readers left waiting
              whether its first fetches go on, and if so puts the next first item on the first fetches' queue
              (FIRST_QUEUE_URL), handing the town's queued mark over to it in one conditional write. Writes where they
              stand to the town data bucket (<prefix>/first-fetches.json), and tells ALERTS_TOPIC_ARN (SNS), if set,
              when they end: done, or stopped and why.
    ended     (a worker whose first item stopped before its run: its pull refused, its image wrong) `ended WHY`: the
              first fetches stopped, written and told as again does.
    alerts    (a worker, after a run that published a town with address alerts) `alerts HOST [--record RUN_JSON]`:
              posts to the site's /alerts/send with ALERTS_HOOK_SECRET, and with --record writes how it went in the
              town's run record (alerts_send: sent, nothing, or failed and why), for the worker to push, where the
              engine's daily alert reads it (pipeline/network.py's alerts_send_problem()). Exits 0 once that's
              written, whatever the send's result; 1 if the record couldn't be written.
    gate      (the engine's PUBLICK_VENDOR_GATE) `gate acquire <vendor> <holder>` and `gate release <vendor> <holder>`:
              a turn at a vendor that limits how many towns read it at once (workers/vendor-limits.json, a vendor's
              name to its limit), held in the daily table until released or its lease runs out (LEASE_SECONDS,
              renewed by keep while the job that took it runs, AWS_BATCH_JOB_ID, and its process too). A vendor with no limit of its own
              is limited only by how many towns run at once: nothing is asked.
    first-open (network.yml's budget job) Prints how many towns' first fetches are under way on AWS (first_open()):
              each is one item on the first fetches' queue (FIRST_QUEUE_URL) until they end, so the budget job counts
              them among the towns that share what's left of the month's summary budget. Read with one request,
              however many towns. 0 without FIRST_QUEUE_URL; nothing printed, and exit 1, when the queue's counts
              can't be read.
    busy      (a worker, after a daily item's run) `busy REPORT`: the steps of the run's update (the town's report)
              that found their vendor's turns all taken, put on the queue as the town's daily item for those steps
              alone, BUSY_WAIT later (defer()), so a step that waits behind other towns runs later that day rather
              than failing it.

The item, a JSON object: kind (daily, collect, publish, first), town (its folder), commit (this repository's, on main, whose
workers/ the job runs), run (the workflow run that sent it), and the run's options: fetch, deploy, sources, sample,
force, batch (summaries sent as a batch), allowance_share and backlog_share (the budget job's), attempt and
batch_id (a collect's); moved, set by a worker that runs it at a later commit than it was sent at; resent, the
group whose worker sent a wanted publish (send_wanted()); memory, the
MiB its town's config asks its jobs to have ([runs] memory), which a collect or a moved item keeps. A first item (a
town's first fetches, add-town.yml) is a daily run whose pull may start from an empty store (the engine's town_data
pull --first), on its own queue, whose jobs take a share of the daily runs' slots (the feeder's), with the job
definition's memory, and
carries first_run (1 for the first), first_left (the runs left, this one counted), first_waiting (what the run
before left waiting), first_by (runs: a number given at dispatch; backlog: sized from the town's own backlog) and
first_sized (whether that number is known yet), and first_allowance_share_left and first_backlog_share_left (the
dispatch's shares not yet given to a run); it shares the town's daily group and queued mark.

Run dispatch with AWS credentials that may send to the queue, read its attributes, write the daily table, and
describe the images:

    python workers/daily_aws.py dispatch --towns lowell-ma,salem-ma --commit SHA --run RUN [--fetch] [--deploy]
        [--sources meetings] [--sample] [--full-towns "a b"] [--force] [--batch] [--allowance-share N]
        [--backlog-share N] [--first RUNS | --first backlog]

--first RUNS (network.yml's first_fetches, for one town): the town's first fetches, at most RUNS runs: one first item
on FIRST_QUEUE_URL, whose worker sends the next. A town still queued or running isn't sent, and that fails the
dispatch. --first backlog: as many runs as the town's own backlog needs. A run reads about as much as the one before
it, so once two runs in a row have counted what they left waiting, the drop between them is what a run reads, and
the runs left are what's waiting divided by it, rounded up, within FIRST_MOST_RUNS in all (first_next()). The first
run can't be measured so (nothing was counted before it), so the number is set after the second at the soonest; runs
still unsized after FIRST_UNSIZED_RUNS stop.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import math
import os
import random
import socket
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import town_config  # noqa: E402

SEND_AT_ONCE = 10
# This repository's checkout, in a worker: the commit its item runs at.
ROOT = Path(__file__).resolve().parent.parent
# The kinds whose worker sends a wanted publish when it finishes (send_wanted()): every kind on the daily queue.
WANTED_KINDS = ("daily", "first", "collect", "publish")
# The image tag the daily jobs run.
IMAGE_TAG = "current-daily"
# How long dispatch waits for that image, asking again every IMAGE_EVERY seconds, before the towns wait for
# the next run: the Engine image workflow, started by the same push, takes about two minutes.
IMAGE_WAIT = 600
IMAGE_EVERY = 30
# How long an item stays hidden after each keep: past the next keep, so a worker that stops keeping it (killed)
# gives it back soon after.
KEEP_SECONDS = 1800
# Every 5 minutes: the vendor turns a job holds (renew()) outlast two missed renewals of their LEASE_SECONDS.
KEEP_EVERY = 300
# How long a stopped worker's item stays hidden for Batch's next attempt: a Spot instance's replacement can wait.
HOLD_SECONDS = 3 * 3600
# How long a finished item's record is kept: longer than the queue keeps an item (4 days).
DONE_DAYS = 5
# A summaries batch is asked for again this long after it was sent; the last try waits for it, or gives it up, as
# the last collect does.
BATCH_WAIT = 1800
COLLECT_ATTEMPTS = 8
# A collect sent again after it was given up before its run (requeue()) is due BATCH_WAIT later and at random within
# this much more: a cause every pending collect meets at once gives them all up in the same minute, and they'd come
# back together on each attempt.
REQUEUE_SPREAD = 1800
# A town's queued mark lets no other send of its group through until its job finishes, or this long after it was
# sent (an item that went to the dead-letter queue): past the queue's four days would be too long, a day too short
# for a backlog.
QUEUED_HOURS = 30
# A turn at a vendor: given back by the process at its end, or let go when its lease runs out. The lease is short,
# and kept up while the job runs by its keeper (keep(), every KEEP_EVERY), which renews each turn its job holds: a job
# killed outright (a Spot interruption, Batch's timeout) stops renewing, and its turn is free within LEASE_SECONDS,
# not hours. A wait for one is short: a step that finds no turn is put off for later (BUSY_WAIT), so a job doesn't
# hold its slot waiting.
LEASE_SECONDS = 20 * 60
GATE_WAIT = 90
# A process may wait less (gate's VENDOR_GATE_WAIT, in seconds): the document archive (workers/archive-town.sh), which
# takes a vendor's turn a slice of links at a time and asks again later, waits less than a daily step, so a daily step
# waiting at the same time is the likelier to get a turn let go.
GATE_WAIT_ENV = "VENDOR_GATE_WAIT"
# A step that found every turn at its vendor taken (the engine's error_kind vendor_busy) isn't failed for the day: the
# town's run is put off, that step alone (the engine's --step), BUSY_WAIT later, at random within it so towns put off
# together come back apart, at most BUSY_ATTEMPTS times.
BUSY_WAIT = (20 * 60, 45 * 60)
BUSY_ATTEMPTS = 8
LIMITS = Path(__file__).with_name("vendor-limits.json")
# A town's first fetches: the most runs a dispatch may ask for, and how many runs in a row may leave as much waiting as
# the run before before they stop (a reader that isn't reading what it counts).
FIRST_MOST_RUNS = 99
FIRST_STALLS = 2
# --first's value for runs sized from the town's backlog, and, until they're sized, the share of what's left of the
# dispatch's summary shares each run is given (a half: together never more than the dispatch's).
FIRST_BACKLOG = "backlog"
FIRST_UNSIZED_SPLIT = 2
# Runs from the backlog still unsized after this many (no two counts in a row that went down: cut off, a source that
# didn't answer, a count that rose) stop, rather than run on unmeasured.
FIRST_UNSIZED_RUNS = 4
# Where a town's first fetches stand, under its prefix in the town data bucket.
FIRST_STATUS = "first-fetches.json"
# The least memory a town's config may ask its jobs to have, in MiB.
MIN_MEMORY = 1024
# A town's last address alerts send, in its run record (the engine's pipeline/network.py ALERTS_SEND), and how long
# a send may take and how much of a failed one's answer is kept.
ALERTS_SEND = "alerts_send"
ALERTS_TIMEOUT = 120
ALERTS_WHY = 200


def on_aws(root: Path, town: str) -> bool:
    """Whether the town's config, merged over the network's defaults (town_config.py), sends its daily runs to AWS; a
    warning when it says so but can't, or can't be read."""
    try:
        config = town_config.config_of(root, town)
    except (SystemExit, OSError, ValueError) as e:
        print(f"::warning::{town}: its config can't be read ({e}); it isn't run.", file=sys.stderr)
        return False
    on, why = town_config.runs_on(config, "daily")
    if why:
        print(f"::warning::{town}: {why}; it isn't run.", file=sys.stderr)
        return False
    return on == "aws"


def memory_of(root: Path, town: str) -> int | None:
    """The MiB of memory the town's config asks its jobs on AWS to have ([runs] memory, the town's own: no layer sets
    it), in place of the job definition's; None for the job definition's, with a warning when it says something that
    isn't a whole number of MiB of at least MIN_MEMORY, or its config can't be read. The daily queue's feeder gives no
    more than it allows (publick-internal's infra/production/daily.tf)."""
    try:
        runs = town_config.config_of(root, town).get("runs") or {}
    except (SystemExit, OSError, ValueError) as e:
        print(f"::warning::{town}: its config can't be read ({e}), so its jobs get the job definition's memory.",
              file=sys.stderr)
        return None
    memory = runs.get("memory") if isinstance(runs, dict) else None
    if memory is None:
        return None
    if type(memory) is int and memory >= MIN_MEMORY:
        return memory
    print(f"::warning::{town}: [runs] memory is a whole number of MiB, at least {MIN_MEMORY}, not {memory!r}; "
          f"its jobs get the job definition's.", file=sys.stderr)
    return None


def split(matrix: dict, root: Path) -> dict:
    aws, include = [], []
    for job in matrix.get("include", []):
        towns = job["towns"].split()
        kept = [t for t in towns if not on_aws(root, t)]
        aws += [t for t in towns if t not in kept]
        if kept:
            name = kept[0] + (f" +{len(kept) - 1}" if len(kept) > 1 else "")
            include.append({**job, "towns": " ".join(kept), "name": name})
    return {"matrix": {**matrix, "include": include}, "aws": sorted(aws)}


def group(kind: str, town: str) -> str:
    """The item's message group and queued mark: its town's and its writer's. A publish has its own, and so does an
    archive item (workers/archive_aws.py) and an archive-only town's (workers/archive_only_aws.py: archive-only, or
    archive-portal for a town read from its state's meetings portal, and archive-fresh for its runs sent by its state's
    watch and the watch's own items), each on its own
    queue, as the feeder groups them; every other kind is the daily writer's."""
    return f"{town}:{kind if kind in ('publish', 'archive', 'archive-only', 'archive-portal', 'archive-fresh') else 'daily'}"


def prefix_of(root: Path, town: str) -> str:
    """The town's prefix in the town data bucket ([storage] prefix), from its own config; "" if it has none."""
    import tomllib
    for path in sorted((root / "towns" / town / "config").glob("*.toml")):
        storage = tomllib.loads(path.read_text()).get("storage") or {}
        return str(storage.get("prefix") or "").strip("/") if isinstance(storage, dict) else ""
    return ""


def share_of(share: str, runs: int) -> str:
    """A share of the month's summary budget (the budget job's), spread over a town's first fetches' runs, so that
    all of them together never spend more than the dispatch's one run was given: "" stays "" (no share)."""
    if not share or runs <= 1:
        return share
    # Rounded down, so the parts never add up to more than the share.
    return f"{math.floor(float(share) / runs * 1e10) / 1e10:.10f}".rstrip("0").rstrip(".") or "0"


def share_less(share: str, given: str) -> str:
    """What's left of a share once a run is given its part: "" stays "" (no share)."""
    if not share:
        return share
    return f"{max(0.0, float(share) - float(given or 0)):.10f}".rstrip("0").rstrip(".") or "0"


def first_most(value) -> tuple[int, bool] | None:
    """--first's value: (the most runs, whether that number is known now). A number from 1 to FIRST_MOST_RUNS is
    known; FIRST_BACKLOG is sized from the town's backlog later, within FIRST_MOST_RUNS. None for anything else."""
    value = str(value or "")
    if value == FIRST_BACKLOG:
        return FIRST_MOST_RUNS, False
    if value.isdigit() and 1 <= int(value) <= FIRST_MOST_RUNS:
        return int(value), True
    return None


def canaries_of(root: Path) -> set[str]:
    """The network's canaries, the towns an engine release publishes first (the engine's pipeline/network.py
    canaries(): the fewest towns that between them have every town's features), for item_for to mark: the queue's
    consumer may run a marked item differently. An empty set, with a warning, if they can't be found: then no item is
    marked, and every item runs as an unmarked one."""
    try:
        from pipeline.network import canaries
        return set(canaries(root))
    except (Exception, SystemExit) as e:  # an engine without canaries(), or a config it can't read
        print(f"::warning::The canaries couldn't be found ({e}); no item is marked as one.", file=sys.stderr)
        return set()


def item_for(town: str, args, kind: str, memory: int | None = None, canary: bool = False) -> dict:
    full = set((args.full_towns or "").split())
    first, runs = {}, 1
    if kind == "first":
        most, sized = first_most(args.first)
        # A first item's shares, each run's: what's left of the dispatch's spread over the runs left, or, until
        # their number is known, half of it (first_next gives each later run its part the same way).
        runs = most if sized else FIRST_UNSIZED_SPLIT
        first = {"first_run": 1, "first_left": most, "first_by": "runs" if sized else FIRST_BACKLOG,
                 "first_sized": sized, "prefix": prefix_of(args.root, town)}
    shares = {k: share_of(getattr(args, k) or "", runs) for k in ("allowance_share", "backlog_share")}
    if first:
        first |= {f"first_{k}_left": share_less(getattr(args, k) or "", v) for k, v in shares.items()}
    return ({"memory": memory} if memory else {}) | ({"canary": True} if canary else {}) | first | {
        "kind": kind, "town": town, "commit": args.commit, "run": args.run,
        "fetch": args.fetch, "deploy": args.deploy, "sources": args.sources or "",
        "sample": args.sample or bool(full and town not in full), "force": args.force, "batch": args.batch,
    } | shares


def dedup(item: dict) -> str:
    """The item's own id: its run, kind and town, for a collect its batch and attempt, whether it was moved to a
    later commit, and for a wanted publish, which group's worker sent it."""
    batch = hashlib.sha256(item["batch_id"].encode()).hexdigest()[:10] + "-" if item.get("batch_id") else ""
    moved_to = "m" if item.get("moved") else ""
    run = f"f{item['first_run']}" if item.get("first_run") else ""
    busy = f"b{item['busy_attempt']}" if item.get("busy_attempt") else ""
    resent = f"r{item['resent'][:1]}" if item.get("resent") else ""
    return (f"{item['run']}-{item['kind']}-{batch}{item.get('attempt', 0)}{moved_to}{run}{busy}{resent}"
            f"-{item['town']}")[:128]


def send(sqs, queue: str, items: list[dict]) -> dict[str, str]:
    """Each item on the queue, in its town's group, deduplicated by its run, kind and attempt; why each item not
    sent wasn't, by town."""
    failed = {}
    for i in range(0, len(items), SEND_AT_ONCE):
        chunk = items[i:i + SEND_AT_ONCE]
        entries = [{"Id": str(n), "MessageBody": json.dumps(item, sort_keys=True),
                    "MessageGroupId": group(item["kind"], item["town"]), "MessageDeduplicationId": dedup(item)}
                   for n, item in enumerate(chunk)]
        try:
            answer = sqs.send_message_batch(QueueUrl=queue, Entries=entries)
        except Exception as e:  # botocore's errors: throttled, or the network
            # Its code alone: these lines are in the network workflow's public log, and an AWS error's text can name
            # the account and its roles.
            failed.update({item["town"]: f"not sent: {error_code(e)}" for item in chunk})
            continue
        for f in answer.get("Failed", []):
            failed[chunk[int(f["Id"])]["town"]] = f"not sent: {f.get('Code') or 'unknown'}"
    return failed


def conditional_failed(e: Exception) -> bool:
    return getattr(e, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def mark_queued(table, item: dict, now: float, hours: float = QUEUED_HOURS) -> bool:
    """The town's group marked queued for `hours`, unless an earlier send's mark still stands; True if marked."""
    try:
        table.put_item(Item={"key": f"queued:{group(item['kind'], item['town'])}",
                             "until": int(now + hours * 3600), "run": item["run"],
                             "expires": int(now + hours * 3600 + 86400)},
                       ConditionExpression="attribute_not_exists(#k) OR #u < :now",
                       ExpressionAttributeNames={"#k": "key", "#u": "until"},
                       ExpressionAttributeValues={":now": int(now)})
        return True
    except Exception as e:
        if conditional_failed(e):
            return False
        raise


def unmark(table, item: dict) -> None:
    """The town's queued mark taken away, if it's this item's run's: not a later send's."""
    try:
        table.delete_item(Key={"key": f"queued:{group(item['kind'], item['town'])}"},
                          ConditionExpression="#r = :run", ExpressionAttributeNames={"#r": "run"},
                          ExpressionAttributeValues={":run": item["run"]})
    except Exception as e:
        if not conditional_failed(e):
            raise


def commit_time(root: Path, commit: str) -> int | None:
    """When `commit` was made (its committer time), read from the checkout at `root`; None if it can't be. main's
    commits are made in order, so the later of two is the newer (the checkouts are shallow: no ancestry)."""
    try:
        out = subprocess.run(["git", "-C", str(root), "show", "-s", "--format=%ct", commit], capture_output=True,
                             text=True, timeout=60)
    except (OSError, subprocess.SubprocessError):
        return None
    at = out.stdout.strip()
    return int(at) if out.returncode == 0 and at.isdigit() else None


def want(table, wanted: dict, of: str, at: int, now: float) -> None:
    """`wanted`, a publish of its town at a commit made at `at`, written as the town's wanted publish for the group
    `of` (daily or publish), unless one at a later commit is there already: the worker of that group's run sends it
    when it finishes, if it ran at an older commit (send_wanted()). It lasts as long as a queued mark."""
    try:
        table.put_item(Item={"key": f"wanted:{wanted['town']}:{of}", "item": json.dumps(wanted, sort_keys=True),
                             "at": int(at), "expires": int(now + QUEUED_HOURS * 3600 + 86400)},
                       ConditionExpression="attribute_not_exists(#k) OR #a < :at",
                       ExpressionAttributeNames={"#k": "key", "#a": "at"},
                       ExpressionAttributeValues={":at": int(at)})
    except Exception as e:
        if not conditional_failed(e):
            raise


def send_wanted(sqs, table, current: dict, now: float, env=os.environ, root: Path = ROOT,
                not_run: bool = False) -> str | None:
    """Once `current` is over: the town's wanted publish for its group (want()), sent if it's at a later commit than
    `current` ran at (a push made after this run had checked out its commit), or, for a publish given up before its
    run (not_run: its lock held, its data not pulled), whatever its commit, BATCH_WAIT later: nothing was published.
    A daily group's run sends it only if it ran and published (--deploy): dispatch sent the publish itself, and it's
    wanted again only if this run may have published an older commit after it; one that didn't leaves the record
    for the next that does. While the town's publish group is marked (a
    publish queued or running, which takes main's latest, or a mark left over), it isn't sent, and the record stays
    for that run, or the group's next, to read. Otherwise the record is taken away, unless a later one was written
    meanwhile. What was done, or None if nothing was wanted.

    A sent item has a run of its own (`<run>-r<group's initial>`, with no "~", which a first item's runs use), so a
    redelivered item of the dispatch's run never takes its mark away (unmark()).

    Rarely, a wanted publish waits: its send fails (the record stays), or a mark left over by a job that never
    finished holds the publish group. It's sent by the group's next run or the town's next send, at the latest once
    that mark runs out (QUEUED_HOURS); the town's daily runs publish main's latest meanwhile. And a daily run that
    published an older commit while the publish it was wanted for was still finishing sends nothing (that publish's
    mark is held, and it reads its own group's record): the town's next daily run publishes main's latest."""
    of = group(current["kind"], current["town"]).rsplit(":", 1)[1]
    key = f"wanted:{current['town']}:{of}"
    record = table.get_item(Key={"key": key}, ConsistentRead=True).get("Item")
    if not record:
        return None
    at, wanted = int(record.get("at", 0)), json.loads(record["item"])
    ran = commit_time(root, current.get("commit", ""))
    said = f"ran at {current.get('commit')}, no older than the wanted publish's commit"
    if of != "publish" and (not_run or not current.get("deploy")):
        # Not the run the record guards (a deploying daily run under way), which reads it when it finishes.
        return f"{'given up' if not_run else 'ran'} at {current.get('commit')} without publishing"
    if not_run or (wanted.get("commit") != current.get("commit") and (ran is None or ran < at)):
        again_ = wanted | {"resent": of, "run": f"{wanted['run']}-r{of[:1]}"}
        if not_run:
            # What made this one give up (its lock held by another run, its data not pulled) may not be past yet.
            again_["not_before"] = int(now + BATCH_WAIT)
        if not mark_queued(table, again_, now):
            return "not sent: the town's publish is marked queued or running"
        if failed := send(sqs, env["DAILY_QUEUE_URL"], [again_]):
            unmark(table, again_)
            # The record stays, for the group's next run to send.
            return f"the publish wanted at {wanted.get('commit')}: {failed[current['town']]}"
        else:
            said = f"the publish wanted at {wanted.get('commit')} sent again"
    try:
        table.delete_item(Key={"key": key}, ConditionExpression="#a = :at", ExpressionAttributeNames={"#a": "at"},
                          ExpressionAttributeValues={":at": at})
    except Exception as e:
        if not conditional_failed(e):  # one written meanwhile, at a later commit: the group's next run reads it
            raise
    return said


def floor(current: dict, commit: str) -> dict:
    """The item as it runs at `commit`, main's latest, a later commit than the item's: its commit is the oldest it
    runs at, so the collect, put-off steps or first fetch it sends next are at `commit` too."""
    return {**current, "commit": commit}


def image_ready(ecr, repository: str, engine: str) -> str | None:
    """None if the repository's `current-daily` image is the engine's daily release; else why not."""
    try:
        images = ecr.describe_images(repositoryName=repository,
                                     imageIds=[{"imageTag": f"{engine}-daily"}])["imageDetails"]
    except Exception as e:  # botocore's ImageNotFoundException, or the registry unreachable
        return f"no daily image of engine {engine} ({type(e).__name__})"
    if IMAGE_TAG not in (images[0].get("imageTags") or []):
        return f"the {IMAGE_TAG} image isn't engine {engine} yet"
    return None


# The queues whose dead-letter queues the daily dispatch's report lists: the variable naming each, and what it's
# called.
REPORTED_QUEUES = (("DAILY_QUEUE_URL", "daily"), ("FIRST_QUEUE_URL", "first fetches"), ("ARCHIVE_QUEUE_URL", "archive"),
                   ("ARCHIVE_ONLY_QUEUE_URL", "archive-only"), ("ARCHIVE_PORTAL_QUEUE_URL", "archive-portal"),
                   ("ARCHIVE_FRESH_QUEUE_URL", "archive-fresh"))
# A dead-letter queue's items are listed by town, at most DEAD_LISTED of them; each read is hidden for DEAD_PEEK
# seconds, then made visible again at once (dead_items()).
DEAD_LISTED = 100
DEAD_PEEK = 60


def queue_state(sqs, queue: str, env=os.environ) -> None:
    """How many items wait and run, and the items in the dead-letter queue, by town: an error for those. Then the
    dead-letter queues of the other queues the job names (REPORTED_QUEUES), so one report lists them all."""
    names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"]
    said = {env.get(var): name for var, name in REPORTED_QUEUES if env.get(var)}
    try:
        here = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=names)["Attributes"]
    except Exception as e:  # botocore's errors
        print(f"::warning::The {said.get(queue, 'daily')} queue's state couldn't be read ({type(e).__name__}).")
    else:
        print(f"The {said.get(queue, 'daily')} queue: {here[names[0]]} items waiting, {here[names[1]]} taken by jobs "
              f"or deferred.")
    dead_state(sqs, queue, said.get(queue, "daily"))
    for other, name in said.items():
        if other != queue:
            dead_state(sqs, other, name)


def dead_state(sqs, queue: str, name: str, more: str = "") -> None:
    """The items in a queue's dead-letter queue (<name>-dead.fifo), by town, as an error; nothing if it's empty. Where
    they can't be read, they're counted alone, and the error says why (its code)."""
    dead = queue.replace(".fifo", "-dead.fifo")
    count = "ApproximateNumberOfMessages"
    try:
        lost = int(sqs.get_queue_attributes(QueueUrl=dead, AttributeNames=[count])["Attributes"][count])
    except Exception as e:  # botocore's errors
        print(f"::warning::The {name} dead-letter queue couldn't be read ({type(e).__name__}).")
        return
    if not lost:
        return
    try:
        items = dead_items(sqs, dead)
    except Exception as e:  # botocore's errors
        listed = f" They couldn't be listed ({error_code(e)})."
    else:
        towns: dict[str, list[str]] = {}
        for i in items:
            towns.setdefault(i["town"], []).append(i["kind"])
        listed = " By town: " + ", ".join(f"{t} ({', '.join(sorted(set(k)))})" for t, k in sorted(towns.items()))
        if not items:
            listed = " None could be read: another read has them hidden, or the count is behind."
        elif lost > len(items):
            listed += f", and {lost - len(items)} more."
        else:
            listed += "."
        for i in sorted(items, key=lambda i: (i["town"], i["sent"])):
            sent = datetime.fromtimestamp(i["sent"], timezone.utc).strftime("%Y-%m-%d %H:%M UTC") if i["sent"] else "?"
            print(f"{name} dead-letter queue: {i['town']}: {i['kind']}, sent {sent}, run {i['run']}")
    print(f"::error::{lost} items are in the {name} dead-letter queue: each was received ten times without being "
          f"finished.{listed}{more}")


def dead_items(sqs, dead: str, most: int = DEAD_LISTED, wait: int = 1) -> list[dict]:
    """The items in a dead-letter queue, read without taking any: each {town, kind, run, sent (epoch seconds, 0 if
    not given)}, at most `most`. Received ten at a time, each hidden for DEAD_PEEK seconds so the next receive gives
    others, then all made visible again at once; if that fails, they're visible again DEAD_PEEK after. None is
    deleted. A FIFO queue gives a message group's next item only once its first is visible again, so a town with two
    items there may be listed once. While they're hidden, another read lists none of them, and a redrive started then
    leaves them in the queue (start it again). Raises botocore's errors from the first receive; a later one that
    fails ends the listing with what was read."""
    found, handles = [], []
    try:
        while len(found) < most:
            try:
                got = sqs.receive_message(QueueUrl=dead, MaxNumberOfMessages=min(10, most - len(found)),
                                          VisibilityTimeout=DEAD_PEEK, WaitTimeSeconds=wait,
                                          MessageSystemAttributeNames=["SentTimestamp"]).get("Messages") or []
            except Exception:
                if not handles:
                    raise
                break  # botocore's errors after the first receive: what was read is listed
            if not got:
                break
            for message in got:
                handles.append(message["ReceiptHandle"])
                try:
                    body = json.loads(message.get("Body") or "")
                except ValueError:
                    body = None
                body = body if isinstance(body, dict) else {}
                sent = str((message.get("Attributes") or {}).get("SentTimestamp", ""))
                found.append({"town": str(body.get("town") or "?"), "kind": str(body.get("kind") or "?"),
                              "run": str(body.get("run") or "?"), "sent": int(sent) // 1000 if sent.isdigit() else 0})
    finally:
        for i in range(0, len(handles), 10):
            entries = [{"Id": str(n), "ReceiptHandle": h, "VisibilityTimeout": 0}
                       for n, h in enumerate(handles[i:i + 10])]
            try:
                sqs.change_message_visibility_batch(QueueUrl=dead, Entries=entries)
            except Exception:  # noqa: BLE001 - visible again DEAD_PEEK after the receive anyway
                pass
    return found


def first_open(sqs, queue: str) -> int:
    """How many towns' first fetches are under way on AWS: the items on the first fetches' queue, waiting, taken by a
    job, or not yet due. A town's first fetches keep one item there from dispatch until they end: a run's worker sends
    the next (again()) before it deletes its own (finish()), so a town may count twice for a moment, never less. The
    queue's own counts, one request whatever the number of towns; approximate, as SQS gives them. Raises botocore's
    errors."""
    names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible",
             "ApproximateNumberOfMessagesDelayed"]
    found = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=names)["Attributes"]
    return sum(int(found.get(name) or 0) for name in names)


def building(why: str) -> bool:
    """Whether image_ready's reason may be an image still being built (none of that tag yet, or the tag not moved
    yet), so worth asking again; not a refusal, a missing repository, or the registry unreachable."""
    return "(ImageNotFoundException)" in why or "isn't engine" in why


def image_waited(ecr, repository: str, engine: str, wait: float = IMAGE_WAIT, sleep=time.sleep,
                 clock=time.monotonic) -> str | None:
    """image_ready, asked again every IMAGE_EVERY seconds for up to `wait` seconds while the image may still be building: a
    push that moves engine-version starts the Engine image workflow beside this one, which builds the image a few
    minutes after this job asks for it."""
    end = clock() + wait
    while (why := image_ready(ecr, repository, engine)) and building(why) and clock() + IMAGE_EVERY <= end:
        sleep(IMAGE_EVERY)
    return why


def dispatch(args, sqs, table, ecr, env=os.environ, now=None) -> int:
    towns = [t for t in args.towns.split(",") if t]
    engine = env["ENGINE_VERSION"]
    if why := image_waited(ecr, env["ENGINE_IMAGE_REPOSITORY"].split("/", 1)[-1], engine):
        print(f"::error::Not run on AWS: {why}. The Engine image workflow builds it when engine-version moves; "
              f"these towns wait for the next run: {', '.join(towns)}")
        return 1
    first = bool(getattr(args, "first", ""))
    if first and not (args.fetch and first_most(args.first) and env.get("FIRST_QUEUE_URL")):
        print(f"::error::A town's first fetches fetch, in 1 to {FIRST_MOST_RUNS} runs or as many as its backlog "
              f"needs ({FIRST_BACKLOG}), on the first fetches' queue (FIRST_QUEUE_URL): not sent: {', '.join(towns)}")
        return 1
    kind = "first" if first else "daily" if args.fetch or not args.deploy else "publish"
    now = now or time.time()
    queue = env["FIRST_QUEUE_URL"] if first else env["DAILY_QUEUE_URL"]
    # A publish is the town's wanted publish (want()), at this commit's time: a run of the town under way (its daily
    # run, or an earlier publish still queued or running) that built an older commit sends it when it ends.
    at = commit_time(args.root, args.commit) if kind == "publish" else None
    items, still, failed = [], [], {}
    # A publish collects nothing, so only the runs' items are marked; their collects carry the mark (follow()).
    canary = canaries_of(args.root) if kind != "publish" else set()
    # A chunk at a time, marked then sent, so a job stopped between the two leaves at most a chunk marked unsent.
    for i in range(0, len(towns), SEND_AT_ONCE):
        marked = []
        for town in towns[i:i + SEND_AT_ONCE]:
            new = item_for(town, args, kind, memory_of(args.root, town), town in canary)
            try:
                if at is not None:
                    try:  # for a daily run under way: the publish below goes out without it
                        want(table, new, "daily", at, now)
                    except Exception as e:  # botocore's errors
                        print(f"::warning::{town}: its daily run's wanted publish couldn't be written "
                              f"({error_code(e)}): a daily run under way may publish an older commit after this one")
                if mark_queued(table, new, now):
                    marked.append(new)
                    continue
                if kind == "publish" and at is None:
                    # Nothing to compare a run's commit with: the push is failed, so the next one sends it again.
                    failed[town] = "still queued or running, and this commit's time couldn't be read"
                    continue
                if kind == "publish":
                    # Wanted of the run still queued or running, then marked again: if that run ended meanwhile,
                    # it may have read no wanted publish, so this one is sent now.
                    want(table, new, "publish", at, now)
                    if mark_queued(table, new, now):
                        marked.append(new)
                        continue
                still.append(new)
            except Exception as e:  # botocore's errors: this town waits for the next run
                failed[town] = f"not marked queued: {error_code(e)}"
        not_sent = send(sqs, queue, marked)
        for new in marked:
            if new["town"] in not_sent:
                try:
                    unmark(table, new)
                except Exception:  # the mark runs out by itself
                    pass
        failed.update(not_sent)
        items += marked
    if still and first:
        # The first fetches follow their own items: behind another run of the town (a daily item, which can't start
        # its data from empty), they'd wait for nothing. Sent again once that run is done.
        for i in still:
            failed[i["town"]] = "its first fetches weren't sent: a run of the town is still queued or running"
    elif still and kind == "publish":
        print(f"::notice::Still queued or running from an earlier run, so not sent again: each runs at main's latest "
              f"commit when it starts, and sends this publish again when it ends if it started before this commit: "
              f"{', '.join(i['town'] for i in still)}")
    elif still:
        print(f"::notice::Still queued or running from an earlier run, so not sent again: "
              f"{', '.join(i['town'] for i in still)}")
    sent = [i["town"] for i in items if i["town"] not in failed]
    print(f"Sent {len(sent)} towns to the {'first fetches' if first else 'daily'} queue: {', '.join(sent) or 'none'}")
    for town, why in failed.items():
        print(f"::error::{town}: its daily run on AWS: {why}")
    queue_state(sqs, queue, env)
    return 1 if failed else 0


def item() -> dict:
    return json.loads(os.environ["ITEM"])


def keep(sqs, env=os.environ, sleep=time.sleep, rounds: int | None = None, table=None) -> None:
    n = 0
    while rounds is None or n < rounds:
        try:
            sqs.change_message_visibility(QueueUrl=env["QUEUE_URL"], ReceiptHandle=env["RECEIPT_HANDLE"],
                                          VisibilityTimeout=KEEP_SECONDS)
        except Exception as e:  # past SQS's 12 hours, or the network: the run goes on; the feeder won't start a
            print(f"::warning::the item couldn't be kept hidden ({type(e).__name__})")  # second job while it runs
        if table is not None and env.get("AWS_BATCH_JOB_ID"):
            try:
                renew(table, env["AWS_BATCH_JOB_ID"])
            except Exception as e:  # the turn runs out at its lease, and the step's next request is refused then
                print(f"::warning::the job's vendor turns couldn't be renewed ({type(e).__name__})")
        n += 1
        sleep(KEEP_EVERY)


def hold(sqs, env=os.environ) -> None:
    sqs.change_message_visibility(QueueUrl=env["QUEUE_URL"], ReceiptHandle=env["RECEIPT_HANDLE"],
                                  VisibilityTimeout=HOLD_SECONDS)


def done_key(current: dict) -> str:
    return f"done:{dedup(current)}"


def done(table, current: dict) -> bool:
    return bool(table.get_item(Key={"key": done_key(current)}, ConsistentRead=True).get("Item"))


def finish(sqs, table, current: dict, env=os.environ, now=None, root: Path = ROOT, not_run: bool = False) -> None:
    now = now or time.time()
    try:  # first, so that if the delete fails and the item comes back, its next job sees it's done
        table.put_item(Item={"key": done_key(current), "expires": int(now + DONE_DAYS * 86400)})
    except Exception as e:  # botocore's errors
        print(f"::warning::the item couldn't be recorded done ({type(e).__name__})")
    try:
        sqs.delete_message(QueueUrl=env["QUEUE_URL"], ReceiptHandle=env["RECEIPT_HANDLE"])
    except Exception as e:  # a handle no longer current (the item came back): its next job finds it done
        print(f"::warning::the item couldn't be deleted ({type(e).__name__}); its next job finds it done")
    if current["kind"] != "collect":
        try:
            unmark(table, current)
        except Exception as e:  # the mark runs out by itself
            print(f"::warning::the town's queued mark couldn't be taken away ({type(e).__name__})")
    if current["kind"] in WANTED_KINDS:
        try:
            said = send_wanted(sqs, table, current, now, env, root, not_run)
        except Exception as e:  # botocore's errors: the record stays, for the group's next run
            print(f"::warning::the town's wanted publish couldn't be read or sent ({type(e).__name__})")
        else:
            if said:
                print(f"{current['town']}: wanted publish: {said}")


def moved(table, current: dict, commit: str, now: float) -> tuple[dict | None, str]:
    """The item as it runs at `commit`, a later commit on main than it was sent at; else None and why not."""
    if current.get("moved"):
        return None, "it was moved to a later commit once already"
    if current.get("kind") == "collect":
        return None, "a collect isn't moved: its worker gives it up and sends its batch's next collect (requeue)"
    if not commit or commit == current.get("commit"):
        return None, "no later commit"
    mark = table.get_item(Key={"key": f"queued:{group(current['kind'], current['town'])}"},
                          ConsistentRead=True).get("Item")
    live = mark and int(mark.get("until", 0)) >= now
    if current.get("busy_attempt"):
        # A put-off item has no mark of its own (the run it follows took the town's away when it finished): it's
        # moved unless a later send has marked the town, which runs it whole.
        if live and mark.get("run") != current["run"]:
            return None, "a later send has marked the town: it runs the town, these steps included"
        return {**current, "commit": commit, "moved": True}, ""
    if not live or mark.get("run") != current["run"]:
        return None, "the town's queued mark isn't this item's run any more: a later send runs the town"
    return {**current, "commit": commit, "moved": True}, ""


def follow(sqs, current: dict, batch_id: str, now: float, env=os.environ, due: float = BATCH_WAIT) -> str | None:
    """The town's next collect of batch `batch_id` on the queue, `due` seconds from now, unless it has been asked for
    too often; why not, else None. A batch other than the one this item collected starts its attempts again."""
    same = current.get("kind") == "collect" and current.get("batch_id") == batch_id
    attempt = int(current.get("attempt", 0)) + 1 if same else 1
    if attempt > COLLECT_ATTEMPTS:
        return f"the summaries batch wasn't collected after {COLLECT_ATTEMPTS} tries"
    # A collect is the daily queue's, as any: a first item's carries none of its first fetches' count.
    nxt = {k: v for k, v in current.items() if not k.startswith("first_")} | {"kind": "collect", "attempt": attempt, "batch_id": batch_id, "not_before": int(now + due)}
    failed = send(sqs, env["DAILY_QUEUE_URL"], [nxt])
    return failed.get(current["town"])


def requeue(sqs, current: dict, now: float, commit: str = "", env=os.environ, wait=random.uniform) -> str | None:
    """A given-up collect's next attempt at the same batch on the queue (follow()), at `commit` if given, else the
    item's own, due BATCH_WAIT later and at random within REQUEUE_SPREAD more; why not, else None. An item that isn't
    a collect isn't sent again: a daily run's next send runs it."""
    if current.get("kind") != "collect":
        return "not a collect"
    if not current.get("batch_id"):
        return "the collect names no batch"
    return follow(sqs, {**current, "commit": commit or current["commit"]}, current["batch_id"], now, env,
                  due=BATCH_WAIT + wait(0, REQUEUE_SPREAD))


def next_shares(current: dict, runs: int) -> dict:
    """The next first run's shares: what's left of the dispatch's spread over `runs`, taken off what's left. An item
    sent before this was kept (no first_..._left) keeps its own."""
    shares = {}
    for k in ("allowance_share", "backlog_share"):
        if f"first_{k}_left" in current:
            rest = str(current[f"first_{k}_left"] or "")
            shares |= {k: share_of(rest, runs), f"first_{k}_left": share_less(rest, share_of(rest, runs))}
    return shares


def first_next(current: dict, waiting: int | None, failed: str, ok: bool,
               busy: bool = False) -> tuple[dict | None, str, str]:
    """After a first item's run: (the next first item or None, the state: going, done or stopped, and why). waiting:
    what the town's readers left for a later run (None if it couldn't be read: the run stopped short of counting, or
    a source didn't answer); failed: the meeting sources the run couldn't fetch; ok: whether the run's data was
    saved; busy: whether a step of the run found its vendor's turns all taken (the engine's vendor_busy), so the run
    read less than it could, and what it counted waiting can't be taken as the town's (a reader that never read
    counts nothing). Such a run counts as none of the town's runs (first_busy_runs, never reset, is left out of
    FIRST_MOST_RUNS and FIRST_UNSIZED_RUNS), nor a stall, its share spent as any run's, up to
    BUSY_ATTEMPTS in a row (first_busy), and the next is sent BUSY_WAIT later (next_item). One more busy run after
    those stops them, said why: never done on what a reader that never read counted."""
    n = int(current.get("first_run", 1))
    busy_runs = int(current.get("first_busy_runs", 0))
    if busy and ok and not failed and int(current.get("first_busy", 0)) >= BUSY_ATTEMPTS:
        # Never done on a count a reader that never read gave: the chain stops, said why.
        return None, "stopped", f"a vendor was busy {BUSY_ATTEMPTS + 1} runs in a row, the last run {n}"
    if busy and ok and not failed:
        keep = {k: v for k, v in current.items() if k not in ("moved", "attempt", "batch_id", "not_before")}
        sized = bool(current.get("first_sized", True))
        runs = max(1, int(current.get("first_left", 1))) if sized else FIRST_UNSIZED_SPLIT
        # The run's share isn't given back: a first run is the whole update, so its summaries may have spent it on the
        # town's backlog while one step waited, and what they spent isn't in the run's report (the cost log keeps it,
        # privately). The first fetches' spend stays within the dispatch's share (share_of), the next run given its
        # part of what's left.
        return keep | next_shares(current, runs) | {
            "run": f"{str(current['run']).split('~')[0]}~{n + 1}", "first_run": n + 1,
            "first_busy": int(current.get("first_busy", 0)) + 1, "first_busy_runs": busy_runs + 1}, \
            "going", f"run {n} found a vendor busy: not counted, run {n + 1} sent later"
    # The town's own runs: those that weren't put off by a busy vendor.
    counted = n - busy_runs
    left = int(current.get("first_left", 1)) - 1
    by, sized = current.get("first_by", "runs"), bool(current.get("first_sized", True))
    if not ok:
        return None, "stopped", f"run {n} didn't save the town's data"
    if failed:
        return None, "stopped", f"run {n} couldn't fetch meetings from: {failed}"
    if waiting == 0:
        return None, "done", f"nothing left waiting after {counted} runs"
    before = current.get("first_waiting")
    stalls = int(current.get("first_stalls", 0)) + 1 if waiting is not None and before is not None and waiting >= before \
        else 0
    if stalls >= FIRST_STALLS:
        return None, "stopped", (f"{FIRST_STALLS} runs in a row, the last run {n}, each left as much waiting as the run "
                                 f"before ({waiting}): a reader isn't reading what it counts")
    sized_now = ""
    # What a run reads: the drop since the run before, both counted (not a count carried over an unknown one). The
    # runs left: what's waiting, at that pace.
    if not sized and waiting is not None and current.get("first_counted") and before is not None and before > waiting:
        read = before - waiting
        left, sized = min(math.ceil(waiting / read), FIRST_MOST_RUNS - counted), True
        sized_now = f" ({read} read a run: at most {counted + left} runs)"
    if not sized and counted >= FIRST_UNSIZED_RUNS:
        return None, "stopped", (f"after {counted} runs, no two counts in a row went down, so how many more runs the "
                                 f"backlog needs couldn't be told; {'an unknown number' if waiting is None else waiting} "
                                 f"still waiting")
    if left < 1:
        most = "the most asked for" if by != FIRST_BACKLOG else \
            f"the most there may be ({FIRST_MOST_RUNS})" if counted >= FIRST_MOST_RUNS else "as many as the backlog asked for"
        return None, "stopped", (f"after {counted} runs, {most}, "
                                 f"{'an unknown number' if waiting is None else waiting} still waiting")
    keep = {k: v for k, v in current.items() if k not in ("moved", "attempt", "batch_id", "not_before")}
    # The next run's shares: what's left of the dispatch's spread over the runs left, or half of it while their
    # number isn't known.
    shares = next_shares(current, left if sized else FIRST_UNSIZED_SPLIT)
    return keep | shares | {"run": f"{str(current['run']).split('~')[0]}~{n + 1}", "first_run": n + 1, "first_busy": 0,
                            "first_left": left, "first_sized": sized, "first_counted": waiting is not None,
                            "first_waiting": waiting if waiting is not None else before, "first_stalls": stalls}, \
        "going", f"run {n} done, {'an unknown number' if waiting is None else waiting} waiting{sized_now}: " \
                 f"run {n + 1} sent"


def next_item(current: dict, waiting: int | None, failed: str, ok: bool, commit: str, after: float,
              now: float, busy: bool = False, wait=random.uniform) -> tuple[dict | None, str, str]:
    """first_next()'s next item, at the commit given (if any), and not before `after` (a collect queued behind this
    one: the next waits for it), nor, after a run that found a vendor busy, BUSY_WAIT from now: the same for its
    first send and a retry's."""
    nxt, state, why = first_next(current, waiting, failed, ok, busy)
    if nxt is not None:
        if commit:
            nxt["commit"] = commit
        if int(nxt.get("first_busy", 0)) > int(current.get("first_busy", 0)):
            after = max(after, now + wait(*BUSY_WAIT))
        if after > now:
            nxt["not_before"] = int(after)
    return nxt, state, why


def hand_over(table, current: dict, nxt: dict, now: float) -> bool:
    """The town's queued mark given to the next first item in one write: only while it's still the current item's
    (or, gone or run out, taken afresh as dispatch takes it). False if another send holds it."""
    until = int(now + QUEUED_HOURS * 3600)
    try:
        table.update_item(Key={"key": f"queued:{group(current['kind'], current['town'])}"},
                          UpdateExpression="SET #r = :new, #u = :until, #e = :expires",
                          ConditionExpression="#r = :run",
                          ExpressionAttributeNames={"#r": "run", "#u": "until", "#e": "expires"},
                          ExpressionAttributeValues={":new": nxt["run"], ":until": until, ":expires": until + 86400,
                                                     ":run": current["run"]})
        return True
    except Exception as e:
        if not conditional_failed(e):
            raise
    return mark_queued(table, nxt, now)


def first_status(s3, bucket: str, prefix: str, status: dict) -> None:
    """Where the town's first fetches stand, in the town data bucket: never fatal to the run."""
    try:
        s3.put_object(Bucket=bucket, Key=f"{prefix}/{FIRST_STATUS}", ContentType="application/json",
                      Body=(json.dumps(status, indent=1, sort_keys=True) + "\n").encode())
    except Exception as e:  # botocore's errors
        print(f"::warning::where the first fetches stand couldn't be saved ({type(e).__name__})")


def first_told(sns, topic: str, status: dict) -> None:
    """The end of a town's first fetches, told to the alerts topic (SNS), if there is one."""
    if not topic:
        print("::notice::ALERTS_TOPIC_ARN isn't set: the first fetches' end is in the bucket alone.")
        return
    word = "done" if status["state"] == "done" else "stopped"
    try:
        sns.publish(TopicArn=topic, Subject=f"First fetches of {status['town']}: {word}"[:100],
                    Message=json.dumps(status, indent=1, sort_keys=True))
    except Exception as e:  # botocore's errors
        print(f"::warning::the first fetches' end couldn't be told ({type(e).__name__})")


def handed_on(table, current: dict) -> int | None:
    """The later run of the town's first fetches the queued mark is already this chain's, if it is (this item's job
    tried again after its run sent the next): None if it isn't."""
    mark = table.get_item(Key={"key": f"queued:{group(current['kind'], current['town'])}"},
                          ConsistentRead=True).get("Item") or {}
    base, _, k = str(mark.get("run", "")).partition("~")
    n = int(current.get("first_run", 1))
    if base == str(current["run"]).split("~")[0] and k.isdigit() and int(k) > n:
        return int(k)
    return None


def again(sqs, table, s3, sns, current: dict, waiting: int | None, failed: str, ok: bool, prefix: str,
          after: float = 0, commit: str = "", env=os.environ, now=None, busy: bool = False) -> str:
    """After a first item's run: the next item sent with the mark, or the first fetches' end written and told. Returns
    the state. after: the earliest the next item may run (a collect queued behind this one: the next waits for it);
    commit: the network's commit the next runs at (main's latest), if given. Any error ends them, said so."""
    now = now or time.time()
    handed: dict = {}
    try:
        queue = env["FIRST_QUEUE_URL"]  # read before the mark is handed over, so a missing one hands nothing over
        n = int(current.get("first_run", 1))
        if (later := handed_on(table, current)) is not None:
            if later == n + 1:
                # The mark is the next run's but its send may not have happened (the job stopped between the two):
                # sent again, with the same dedup id, so a copy already on the queue is dropped or found done.
                nxt, _, _ = next_item(current, waiting, failed, ok, commit, after, now, busy)
                if nxt is None:
                    # This retry ends them (its run decided otherwise): the mark handed to a run that won't come is
                    # let go, and the end written and told as any.
                    unmark(table, {"kind": current["kind"], "town": current["town"],
                                   "run": f"{str(current['run']).split('~')[0]}~{later}"})
                    return first_after(sqs, table, s3, sns, current, waiting, failed, ok, prefix, after, commit, env,
                                       now, queue, handed, busy)
                if (not_sent := send(sqs, queue, [nxt]).get(current["town"])):
                    print(f"First fetches of {current['town']}: run {later} sent again: {not_sent}", file=sys.stderr)
            print(f"First fetches of {current['town']}: run {later} was sent already (this job is a retry); nothing more.")
            return "going"
        return first_after(sqs, table, s3, sns, current, waiting, failed, ok, prefix, after, commit, env, now,
                           queue, handed, busy)
    except Exception as e:  # botocore's errors: the first fetches end, written and told, rather than stop unsaid
        if handed.get("nxt") is not None and not handed.get("sent"):
            try:
                unmark(table, handed["nxt"])  # handed over to a run never sent: let the town be sent again
            except Exception:  # the mark runs out by itself
                pass
        # The error's own text (which can name accounts and roles) goes to the job's log alone; what's written and
        # told, which public logs and issues show, has only its code.
        print(f"First fetches of {current['town']}: {type(e).__name__}: {e}", file=sys.stderr)
        status = {"town": current["town"], "state": "stopped", "runs": int(current.get("first_run", 1)),
                  "why": f"run {current.get('first_run', 1)} ended, but the next couldn't be sent ({error_code(e)})",
                  "waiting": waiting, "run": str(current["run"]).split("~")[0],
                  "at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")}
        if prefix:
            first_status(s3, env.get("TOWN_DATA_BUCKET", ""), prefix, status)
        first_told(sns, env.get("ALERTS_TOPIC_ARN", ""), status)
        print(f"::error::First fetches of {current['town']}: {status['why']}")
        return "stopped"


def error_code(e: Exception) -> str:
    """An AWS error's code (AccessDeniedException, ThrottlingException), or its class's name: never its message."""
    return str((getattr(e, "response", None) or {}).get("Error", {}).get("Code") or type(e).__name__)


def first_after(sqs, table, s3, sns, current: dict, waiting: int | None, failed: str, ok: bool, prefix: str,
                after: float, commit: str, env, now: float, queue: str, handed: dict, busy: bool = False) -> str:
    nxt, state, why = next_item(current, waiting, failed, ok, commit, after, now, busy)
    if nxt is not None:
        if not hand_over(table, current, nxt, now):
            nxt, state, why = None, "stopped", "another run of the town was queued: run the first fetches again after it"
        else:
            handed["nxt"] = nxt
            if (not_sent := send(sqs, queue, [nxt]).get(current["town"])):
                try:
                    unmark(table, nxt)
                except Exception:  # the mark runs out by itself
                    pass
                # Its text to the job's log alone (it can name accounts); written and told: that it wasn't.
                print(f"First fetches of {current['town']}: run {nxt['first_run']} {not_sent}", file=sys.stderr)
                nxt, state, why = None, "stopped", f"run {current.get('first_run', 1) + 1} couldn't be sent"
            else:
                handed["sent"] = True
    status = {"town": current["town"], "state": state, "why": why, "runs": int(current.get("first_run", 1)),
              "waiting": waiting, "run": str(current["run"]).split("~")[0],
              "at": datetime.fromtimestamp(now, timezone.utc).isoformat(timespec="seconds")}
    if prefix:
        first_status(s3, env.get("TOWN_DATA_BUCKET", ""), prefix, status)
    print(f"First fetches of {current['town']}: {state}: {why}")
    if state != "going":
        first_told(sns, env.get("ALERTS_TOPIC_ARN", ""), status)
    return state


def send_alerts(host: str, secret: str, opener=None) -> dict:
    """Post to the site's /alerts/send (the engine's worker/edge/forms.mjs, as worker/alerts.js): {"result": "sent" (some
    readers emailed), "nothing" (nothing new for anyone, or a send already made today), or "failed", "why"}. A
    failure is never raised: it's the result, with a short reason."""
    import urllib.error
    import urllib.request
    if not secret:
        return {"result": "failed", "why": "ALERTS_HOOK_SECRET isn't set"}
    opener = opener or urllib.request.urlopen
    request = urllib.request.Request(f"https://{host}/alerts/send", data=b"", method="POST",
                                     headers={"Authorization": f"Bearer {secret}"})
    try:
        with opener(request, timeout=ALERTS_TIMEOUT) as answer:
            code, body = answer.status, answer.read()
    except urllib.error.HTTPError as e:
        code, body = e.code, e.read()
    except Exception as e:  # unreachable, or timed out: the result, never the job's
        return {"result": "failed", "why": f"couldn't be reached ({type(e).__name__})"}
    said = body.decode("utf-8", "replace").strip()
    try:
        answer = json.loads(said)
    except ValueError:
        answer = None
    if not isinstance(answer, dict):
        # A page in its place (a gateway's error, a route that changed): its status alone, not its markup.
        return {"result": "failed", "why": f"HTTP {code}, not the forms' answer"}
    if code != 200 or answer.get("ok") is not True:
        return {"result": "failed", "why": f"HTTP {code}: {' '.join(json.dumps(answer).split())[:ALERTS_WHY]}"}
    sent, held = answer.get("sent"), answer.get("held")
    why = f"{sent} emailed" if isinstance(sent, int) and sent > 0 else str(answer.get("skipped") or "none emailed")
    if isinstance(held, int) and held > 0:
        why += f", {held} held for the next day's send"
    return {"result": "sent" if isinstance(sent, int) and sent > 0 else "nothing", "why": why}


def record_send(path: Path, outcome: dict, at: str) -> dict:
    """Write a send's outcome in the town's run record (ALERTS_SEND), with when it was tried, the last send that
    didn't fail, and, for a failure, the first of the failures in a row: each kept from the record's last send (the
    engine keeps it in each run's record). Returns what was written."""
    from pipeline import data_format  # the engine, on the path as for town_config
    record = data_format.load("run", path)
    if record is None:
        raise FileNotFoundError(path)
    last = record.get(ALERTS_SEND) if isinstance(record.get(ALERTS_SEND), dict) else {}
    send = {"at": at, "result": outcome["result"], "why": str(outcome.get("why") or "")[:ALERTS_WHY]}
    if outcome["result"] == "failed":
        if last.get("last_ok_at"):
            send["last_ok_at"] = last["last_ok_at"]
        send["failed_since"] = (last.get("failed_since") or last.get("at") or at) if last.get("result") == "failed" else at
    else:
        send["last_ok_at"] = at
    record[ALERTS_SEND] = send
    # Saved whole and atomically, in the engine's format (its temp file is one the town data's push never saves).
    data_format.save("run", path, record)
    return send


def alerts(host: str, record: Path | None, env=os.environ, opener=None, at: str | None = None) -> int:
    """The alerts command: the send, said in the job's log, and written in the run record if one is given."""
    try:
        outcome = send_alerts(host, env.get("ALERTS_HOOK_SECRET", ""), opener)
    except Exception as e:  # a send that couldn't run is a failed send, recorded as one
        outcome = {"result": "failed", "why": f"couldn't run ({type(e).__name__})"}
    print(f"{host}: address alerts {outcome['result']}: {outcome['why']}")
    if outcome["result"] == "failed":
        print(f"::warning::Address alerts for {host} weren't sent: {outcome['why']}")
    if record is None:
        return 0
    from pipeline import data_format
    try:
        record_send(record, outcome, at or datetime.now(timezone.utc).isoformat(timespec="seconds"))
    except (OSError, ValueError, AttributeError, data_format.FormatError) as e:
        print(f"::warning::{host}: the address alerts send couldn't be written in {record.name}: {e!r}")
        return 1
    return 0


def limits() -> dict[str, int]:
    return json.loads(LIMITS.read_text()) if LIMITS.exists() else {}


def live(found: dict, now: float) -> tuple[dict[str, int], dict[str, str]]:
    """A vendor item's holders whose lease hasn't run out, and the job each was taken by."""
    holders = {h: int(e) for h, e in (found.get("holders") or {}).items() if int(e) > now}
    return holders, {h: j for h, j in (found.get("jobs") or {}).items() if h in holders}


def acquire(table, vendor: str, holder: str, limit: int, clock=time.time, sleep=time.sleep,
            job: str | None = None, wait: float = GATE_WAIT) -> bool:
    """A turn at the vendor, waiting up to wait (GATE_WAIT) for one; True once taken. The vendor's item holds each holder's
    lease's end, the job that took it (renew()), and a version, so two workers that read it at once can't both take
    its last turn."""
    job = os.environ.get("AWS_BATCH_JOB_ID", "") if job is None else job
    deadline = clock() + wait
    key = f"vendor:{vendor}"
    while True:
        now = clock()
        found = table.get_item(Key={"key": key}, ConsistentRead=True).get("Item") or {}
        holders, jobs = live(found, now)
        if holder in holders or len(holders) < limit:
            holders[holder] = int(now + LEASE_SECONDS)
            if job:
                jobs[holder] = job
            if write(table, key, holders, found.get("version"), jobs):
                return True
            continue  # another worker wrote first: read again
        if now >= deadline:
            return False
        sleep(random.uniform(5, 20))


def release(table, vendor: str, holder: str, clock=time.time, tries: int = 5) -> None:
    key = f"vendor:{vendor}"
    for _ in range(tries):
        found = table.get_item(Key={"key": key}, ConsistentRead=True).get("Item") or {}
        holders, jobs = live(found, clock())
        holders.pop(holder, None)
        jobs.pop(holder, None)
        if write(table, key, holders, found.get("version"), jobs):
            return


def running(holder: str, host: str | None = None) -> bool:
    """Whether a holder (the engine's VendorGate: "<host>:<pid>:<id>") is a process still running on this machine.
    A step's process killed at its timeout never gives its turn back (atexit isn't run), and a job's earlier attempt
    (the same job id, after a Spot interruption) ran on another machine: neither is renewed."""
    name, _, rest = holder.partition(":")
    pid = rest.partition(":")[0]
    if name != (host or socket.gethostname()) or not pid.isdigit():
        return False
    try:
        os.kill(int(pid), 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def renew(table, job: str, clock=time.time, tries: int = 5, alive=running) -> int:
    """Each turn the job holds, at each vendor given a limit, whose process still runs, renewed for LEASE_SECONDS
    from now; how many."""
    renewed = 0
    for vendor in limits():
        key = f"vendor:{vendor}"
        for _ in range(tries):
            now = clock()
            found = table.get_item(Key={"key": key}, ConsistentRead=True).get("Item") or {}
            holders, jobs = live(found, now)
            mine = [h for h, j in jobs.items() if j == job and alive(h)]
            if not mine:
                break
            holders.update({h: int(now + LEASE_SECONDS) for h in mine})
            if write(table, key, holders, found.get("version"), jobs):
                renewed += len(mine)
                break
    return renewed


def read_report(path: Path | None) -> dict:
    """A town run's report (pipeline.network run --reports), or {} if there's none or it isn't one: a run that
    stopped short has nothing to put off."""
    try:
        report = json.loads(path.read_text()) if path else {}
    except (OSError, ValueError):
        return {}
    return report if isinstance(report, dict) else {}


def busy_steps(report: dict) -> list[str]:
    """The steps of a town run's update that found every turn at their vendor taken; none from a report that isn't
    shaped as one."""
    update = report.get("update") if isinstance(report, dict) else None
    steps = update.get("steps") if isinstance(update, dict) else None
    if not isinstance(steps, list):
        return []
    return [s["name"] for s in steps if isinstance(s, dict) and isinstance(s.get("name"), str)
            and s.get("error_kind") == "vendor_busy"]


def defer(sqs, current: dict, steps: list[str], now: float, env=os.environ, wait=random.uniform,
          summary_steps: tuple[str, ...] = ()) -> str | None:
    """The town's daily item for `steps` alone (those that found their vendor busy), on the queue in the town's
    group, BUSY_WAIT later; why not, else None. Its attempts count on from the item it follows.

    With summary_steps (the engine's network.FOLLOW_ON_STEPS, from the image the worker runs: none from an engine
    without them), it also summarizes what it fetches, where the run it follows did (all sources or the meetings),
    one document at a time with that run's allowance share: not a batch of its own, since the run it follows may have
    one waiting for its collect; and no backlog share, so it summarizes only what it fetched, not the town's older
    documents. The engine runs none of those steps when the others found their vendor busy again."""
    attempt = int(current.get("busy_attempt", 0)) + 1
    if attempt > BUSY_ATTEMPTS:
        return f"its vendor's turns were all taken {BUSY_ATTEMPTS} times after the first"
    keep_ = {k: v for k, v in current.items() if not k.startswith("first_") and k not in
             ("moved", "attempt", "batch_id", "not_before", "prefix", "batch")}
    summarized = current.get("sources") in ("", "all", "meetings", None) and (
        not current.get("steps") or any(s in summary_steps for s in current["steps"]))
    # The summary steps read the town's saved documents from its storage and ask the model's API, neither through the
    # vendor gate: they never come back vendor_busy themselves (busy_steps gives only fetch steps).
    fetches = list(dict.fromkeys(s for s in steps if s not in summary_steps))
    if not fetches:
        return None  # Nothing to fetch again: summary steps alone have nothing new to summarize.
    named = [*fetches, *(s for s in summary_steps if summarized)]
    nxt = keep_ | {"kind": "daily", "fetch": True, "steps": named, "busy_attempt": attempt,
                   "not_before": int(now + wait(*BUSY_WAIT)), "backlog_share": "0"}
    return send(sqs, env["DAILY_QUEUE_URL"], [nxt]).get(current["town"])


def write(table, key: str, holders: dict[str, int], version, jobs: dict[str, str] | None = None) -> bool:
    """The vendor's holders, if no one wrote since `version` was read; False if someone did."""
    try:
        table.put_item(
            Item={"key": key, "holders": holders, "version": int(version or 0) + 1, **({"jobs": jobs} if jobs else {})},
            ConditionExpression="attribute_not_exists(#k)" + (" OR version = :v" if version is not None else ""),
            ExpressionAttributeNames={"#k": "key"},
            **({"ExpressionAttributeValues": {":v": version}} if version is not None else {}))
        return True
    except Exception as e:
        if conditional_failed(e):
            return False
        raise


def daily_table():
    import boto3
    return boto3.resource("dynamodb").Table(os.environ["DAILY_TABLE"])


def gate(action: str, vendor: str, holder: str, table=None) -> int:
    limit = limits().get(vendor)
    if limit is None:
        return 0  # No limit of its own: as many as run at once.
    table = table or daily_table()
    if action == "acquire":
        wait = min(float(os.environ.get(GATE_WAIT_ENV) or GATE_WAIT), GATE_WAIT)
        return 0 if acquire(table, vendor, holder, int(limit), wait=wait) else 75
    release(table, vendor, holder)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    d = sub.add_parser("dispatch")
    d.add_argument("--towns", required=True, help="town folders, comma-separated")
    d.add_argument("--commit", required=True)
    d.add_argument("--run", required=True, help="the workflow run sending them, for the items' deduplication")
    for flag in ("--fetch", "--deploy", "--sample", "--force", "--batch"):
        d.add_argument(flag, action="store_true")
    d.add_argument("--sources", default="")
    d.add_argument("--full-towns", default="")
    d.add_argument("--allowance-share", default="")
    d.add_argument("--backlog-share", default="")
    d.add_argument("--root", type=Path, default=Path.cwd(), help="the network repository, for the towns' configs")
    d.add_argument("--first", default="", metavar="RUNS",
                   help=f"the towns' first fetches, at most RUNS runs, or {FIRST_BACKLOG}: as many as the town's "
                        f"backlog needs, at most {FIRST_MOST_RUNS} (one town: add-town.yml's)")
    for name in ("keep", "hold", "ran"):
        sub.add_parser(name)
    fi = sub.add_parser("finish")
    fi.add_argument("--not-run", action="store_true",
                    help="given up before its run (daily-town.sh): a wanted publish is sent whatever its commit")
    b = sub.add_parser("busy")
    b.add_argument("report", type=Path, help="the town's run report (pipeline.network run --reports)")
    b.add_argument("--summary-step", action="append", default=[],
                   help="a step a put-off item runs after the others (the engine's network.FOLLOW_ON_STEPS)")
    m = sub.add_parser("moved")
    m.add_argument("commit", help="a later commit on main that pins the image's engine")
    fl = sub.add_parser("floor")
    fl.add_argument("commit", help="main's latest commit, later than the item's, that pins the image's engine")
    f = sub.add_parser("follow")
    f.add_argument("batch_file", type=Path, help="the town's data/summary-batch.json")
    r = sub.add_parser("requeue")
    r.add_argument("--commit", default="", help="main's commit, when it pins the image's engine and the item's doesn't")
    sub.add_parser("first-open")
    s = sub.add_parser("split")
    s.add_argument("--root", type=Path, default=Path.cwd())
    a = sub.add_parser("again")
    a.add_argument("--waiting", default="", help="what the town's readers left waiting (pipeline.waiting); empty if unknown")
    a.add_argument("--failed", default="", help="the meeting sources the run couldn't fetch")
    a.add_argument("--not-saved", action="store_true", help="the run's data wasn't saved")
    a.add_argument("--after", type=float, default=0, help="the earliest the next item may run (epoch seconds)")
    a.add_argument("--prefix", default="", help="the town's prefix in the town data bucket")
    a.add_argument("--commit", default="", help="the network's commit the next run is at (main's latest)")
    a.add_argument("--report", type=Path, help="the run's report: a step that found its vendor busy (busy_steps) "
                   "makes the run count as none of the first fetches' runs")
    e = sub.add_parser("ended")
    e.add_argument("why")
    e.add_argument("--prefix", default="")
    al = sub.add_parser("alerts")
    al.add_argument("host", help="the town's site host ([site] domain)")
    al.add_argument("--record", type=Path, help="the town's data/run.json, to write the send's outcome in")
    g = sub.add_parser("gate")
    g.add_argument("action", choices=("acquire", "release"))
    g.add_argument("vendor")
    g.add_argument("holder")
    args = parser.parse_args()

    if args.command == "gate":
        return gate(args.action, args.vendor, args.holder)
    if args.command == "alerts":
        return alerts(args.host, args.record)
    if args.command == "split":
        print(json.dumps(split(json.load(sys.stdin), args.root), separators=(",", ":")))
        return 0
    if args.command == "floor":
        print(json.dumps(floor(item(), args.commit), sort_keys=True))
        return 0
    import boto3
    from botocore.config import Config
    config = Config(retries={"mode": "adaptive", "max_attempts": 8})
    sqs = boto3.client("sqs", config=config)
    if args.command == "first-open":
        queue = os.environ.get("FIRST_QUEUE_URL", "")
        try:
            print(first_open(sqs, queue) if queue else 0)
        except Exception as e:  # botocore's errors: its code alone, since the message can name the account
            print(f"::warning::The first fetches' queue couldn't be read ({error_code(e)}): the towns whose first "
                  f"fetches are under way on AWS aren't counted in this run's summary shares.", file=sys.stderr)
            return 1
        return 0
    if args.command == "dispatch":
        return dispatch(args, sqs, daily_table(), boto3.client("ecr", config=config))
    if args.command == "keep":
        keep(sqs, table=daily_table() if os.environ.get("DAILY_TABLE") else None)
    elif args.command == "busy":
        current = item()
        steps = busy_steps(read_report(args.report))
        if not steps or current.get("kind") != "daily":
            return 0
        if not [s for s in steps if s not in args.summary_step]:
            print(f"{current['town']}: only summary steps were busy ({', '.join(steps)}); nothing put off")
            return 0
        why = defer(sqs, current, steps, time.time(), summary_steps=tuple(args.summary_step))
        if why:
            print(f"::warning::{current['town']}: {', '.join(steps)} not put off for later: {why}")
            return 1
        print(f"{current['town']}: {', '.join(steps)} put off for later (their vendor's turns were all taken)")
    elif args.command == "hold":
        hold(sqs)
    elif args.command == "ran":
        return 4 if done(daily_table(), item()) else 0
    elif args.command == "finish":
        finish(sqs, daily_table(), item(), not_run=args.not_run)
    elif args.command == "moved":
        new, why = moved(daily_table(), item(), args.commit, time.time())
        if not new:
            print(f"{item()['town']}: not run at {args.commit}: {why}", file=sys.stderr)
            return 1
        print(json.dumps(new, sort_keys=True))
    elif args.command in ("again", "ended"):
        current = item()
        if current.get("kind") != "first":
            return 0
        s3, sns = boto3.client("s3", config=config), boto3.client("sns", config=config)
        if args.command == "ended":
            status = {"town": current["town"], "state": "stopped", "why": args.why,
                      "runs": int(current.get("first_run", 1)), "run": str(current["run"]).split("~")[0],
                      "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            if args.prefix:
                first_status(s3, os.environ.get("TOWN_DATA_BUCKET", ""), args.prefix, status)
            first_told(sns, os.environ.get("ALERTS_TOPIC_ARN", ""), status)
            return 0
        waiting = int(args.waiting) if args.waiting.isdigit() else None
        busy = bool(args.report and busy_steps(read_report(args.report)))
        again(sqs, daily_table(), s3, sns, current, waiting, args.failed, not args.not_saved, args.prefix, args.after,
              args.commit, busy=busy)
    elif args.command == "follow":
        batch_id = str(json.loads(args.batch_file.read_text()).get("id") or "")
        why = follow(sqs, item(), batch_id, time.time()) if batch_id else "the batch file names no batch"
        if why:
            print(f"::warning::{item()['town']}: no collect sent: {why}")
            return 1
    elif args.command == "requeue":
        current = item()
        why = requeue(sqs, current, time.time(), args.commit)
        if why == "not a collect":
            return 0
        attempt = int(current.get("attempt", 0)) + 1
        line = (f"{current['town']}: requeue: kind {current['kind']}, batch {current.get('batch_id') or 'none'}, "
                f"attempt {attempt}/{COLLECT_ATTEMPTS}, commit {args.commit or current.get('commit')}")
        if why:
            print(f"::warning::{line}: not sent: {why}")
            return 1
        print(f"{line}: sent")
    return 0


if __name__ == "__main__":
    sys.exit(main())
