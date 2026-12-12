"""Daily runs of the towns set to `[runs] daily = "aws"`, run by workers on AWS Batch: network.yml's plan and aws job,
and the commands its workers use.

    split     (network.yml's plan) Reads the plan's matrix on stdin and writes {"matrix": the matrix less the towns
              set to `[runs] daily = "aws"`, "aws": those towns}. A town set to "aws" that can't run there stays in the
              matrix, with a warning: its data isn't kept in the bucket alone ([town_data] mode = "store").
    dispatch  (network.yml's aws job) Checks that the image repository's `current-daily` image is the engine
              engine-version pins, asking again for up to IMAGE_WAIT seconds while it isn't (the image workflow,
              started by the same push, is still building it): if it still isn't, nothing is sent, and the towns
              wait for the next run. Then marks each town queued in the daily table (DAILY_TABLE), unless its run from
              an earlier send is still queued or running, and puts an item a town on the daily queue
              (DAILY_QUEUE_URL), in the town's message group (<town>:daily, or <town>:publish for a run that only
              publishes), so one town's runs never overlap. The queue's feeder submits a Batch job for each. It
              doesn't wait for them: each town's run record, which
              its job pushes, is what the home job reads, then or at its next run. It says how many items wait, and
              how many went to the dead-letter queue.
    keep      (a worker) Keeps its item hidden while the run goes on, every 10 minutes, until stopped.
    hold      (a worker stopped by a signal) Hides its item for HOLD_SECONDS, so Batch's next attempt of the job,
              not a new job, runs the town again.
    ran       (a worker, first) Exits 4 if the item has already been finished: a job given it again with a handle
              that had gone stale doesn't run the town a second time.
    finish    (a worker) Records the item done, deletes it, and takes away the town's queued mark: the run is over,
              whatever its result.
    moved     (a worker whose image is a newer engine than its item's commit pins: engine-version moved while the
              item waited) `moved COMMIT`: prints the item as it runs at COMMIT, a later commit on main that pins
              the image's engine, for the worker to run in the same job. Exits 1, saying why, for an item moved once
              already, a collect (the town's next run collects its batch), or a town whose queued mark isn't this
              item's run any more (it ran out, so a later send may be queued behind it): those are given up.
    follow    (a worker) Puts the item that follows on the queue: a collect of the town's summaries batch, due
              BATCH_WAIT later, in the town's group, behind this one. Its attempts count from 1 again for a new
              batch (one the last collect sent, such as its translations).
    gate      (the engine's PUBLICK_VENDOR_GATE) `gate acquire <vendor> <holder>` and `gate release <vendor> <holder>`:
              a turn at a vendor that limits how many towns read it at once (workers/vendor-limits.json, a vendor's
              name to its limit), held in the daily table until released or its lease runs out. A vendor with no
              limit of its own is limited only by how many towns run at once: nothing is asked.

The item, a JSON object: kind (daily, collect, publish), town (its folder), commit (this repository's, on main, whose
workers/ the job runs), run (the workflow run that sent it), and the run's options: fetch, deploy, sources, sample,
force, batch (summaries sent as a batch), allowance_share and backlog_share (the budget job's), attempt and
batch_id (a collect's); moved, set by a worker that runs it at a later commit than it was sent at; memory, the
MiB its town's config asks its jobs to have ([runs] memory), which a collect or a moved item keeps.

Run dispatch with AWS credentials that may send to the queue, read its attributes, write the daily table, and
describe the images:

    python workers/daily_aws.py dispatch --towns lowell-ma,salem-ma --commit SHA --run RUN [--fetch] [--deploy]
        [--sources meetings] [--sample] [--full-towns "a b"] [--force] [--batch] [--allowance-share N]
        [--backlog-share N]
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import random
import sys
import time
from pathlib import Path

SEND_AT_ONCE = 10
# The image tag the daily jobs run.
IMAGE_TAG = "current-daily"
# How long dispatch waits for that image, asking again every IMAGE_EVERY seconds, before the towns wait for
# the next run: the Engine image workflow, started by the same push, takes about two minutes.
IMAGE_WAIT = 600
IMAGE_EVERY = 30
# How long an item stays hidden after each keep: past the next keep, so a worker that stops keeping it (killed)
# gives it back soon after.
KEEP_SECONDS = 1800
KEEP_EVERY = 600
# How long a stopped worker's item stays hidden for Batch's next attempt: a Spot instance's replacement can wait.
HOLD_SECONDS = 3 * 3600
# How long a finished item's record is kept: longer than the queue keeps an item (4 days).
DONE_DAYS = 5
# A summaries batch is asked for again this long after it was sent; the last try waits for it, or gives it up, as
# the towns job's last collect does.
BATCH_WAIT = 1800
COLLECT_ATTEMPTS = 8
# A town's queued mark lets no other send of its group through until its job finishes, or this long after it was
# sent (an item that went to the dead-letter queue): past the queue's four days would be too long, a day too short
# for a backlog.
QUEUED_HOURS = 30
# A turn at a vendor: given back by the process at its end, or let go when its lease runs out (a process killed
# before it gave it back), past the longest step's timeout. A wait for one gives up before the engine's 20 minutes.
LEASE_SECONDS = 3 * 3600
GATE_WAIT = 15 * 60
LIMITS = Path(__file__).with_name("vendor-limits.json")
# The least memory a town's config may ask its jobs to have, in MiB.
MIN_MEMORY = 1024


def on_aws(root: Path, town: str) -> bool:
    """Whether the town's own config sends its daily runs to AWS; a warning when it says so but can't."""
    import tomllib
    for path in sorted((root / "towns" / town / "config").glob("*.toml")):
        config = tomllib.loads(path.read_text())
        runs = config.get("runs") or {}
        where = runs.get("daily", "github") if isinstance(runs, dict) else None
        if where not in ("github", "aws"):
            print(f'::warning::{town}: [runs] daily is "github" or "aws", not {where!r}; run on GitHub.',
                  file=sys.stderr)
            return False
        if where != "aws":
            return False
        if (config.get("town_data") or {}).get("mode") != "store":
            why = 'needs [town_data] mode = "store"'
        else:
            return True
        print(f'::warning::{town}: [runs] daily = "aws" {why}; run on GitHub.', file=sys.stderr)
        return False
    return False


def memory_of(root: Path, town: str) -> int | None:
    """The MiB of memory the town's own config asks its jobs on AWS to have ([runs] memory), in place of the job
    definition's; None for the job definition's, with a warning when it says something that isn't a whole number of
    MiB of at least MIN_MEMORY. The daily queue's feeder gives no more than it allows (publick-internal's
    infra/production/daily.tf)."""
    import tomllib
    paths = sorted((root / "towns" / town / "config").glob("*.toml"))
    if not paths:
        print(f"::warning::{town}: no config under {root / 'towns' / town / 'config'}, so its jobs get the job "
              f"definition's memory.", file=sys.stderr)
    for path in paths:
        runs = tomllib.loads(path.read_text()).get("runs") or {}
        memory = runs.get("memory") if isinstance(runs, dict) else None
        if memory is None:
            return None
        if type(memory) is int and memory >= MIN_MEMORY:
            return memory
        print(f"::warning::{town}: [runs] memory is a whole number of MiB, at least {MIN_MEMORY}, not {memory!r}; "
              f"its jobs get the job definition's.", file=sys.stderr)
        return None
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
    return f"{town}:{'publish' if kind == 'publish' else 'daily'}"


def item_for(town: str, args, kind: str, memory: int | None = None) -> dict:
    full = set((args.full_towns or "").split())
    return ({"memory": memory} if memory else {}) | {
        "kind": kind, "town": town, "commit": args.commit, "run": args.run,
        "fetch": args.fetch, "deploy": args.deploy, "sources": args.sources or "",
        "sample": args.sample or bool(full and town not in full), "force": args.force, "batch": args.batch,
        "allowance_share": args.allowance_share or "", "backlog_share": args.backlog_share or "",
    }


def dedup(item: dict) -> str:
    """The item's own id: its run, kind and town, for a collect its batch and attempt, and whether it was moved to
    a later commit."""
    batch = hashlib.sha256(item["batch_id"].encode()).hexdigest()[:10] + "-" if item.get("batch_id") else ""
    moved_to = "m" if item.get("moved") else ""
    return f"{item['run']}-{item['kind']}-{batch}{item.get('attempt', 0)}{moved_to}-{item['town']}"[:128]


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
            failed.update({item["town"]: f"not sent: {type(e).__name__}: {e}" for item in chunk})
            continue
        for f in answer.get("Failed", []):
            failed[chunk[int(f["Id"])]["town"]] = f"not sent: {f.get('Code')}: {f.get('Message')}"
    return failed


def conditional_failed(e: Exception) -> bool:
    return getattr(e, "response", {}).get("Error", {}).get("Code") == "ConditionalCheckFailedException"


def mark_queued(table, item: dict, now: float) -> bool:
    """The town's group marked queued, unless an earlier send's mark still stands; True if marked."""
    try:
        table.put_item(Item={"key": f"queued:{group(item['kind'], item['town'])}",
                             "until": int(now + QUEUED_HOURS * 3600), "run": item["run"],
                             "expires": int(now + QUEUED_HOURS * 3600 + 86400)},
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


def queue_state(sqs, queue: str) -> None:
    """How many items wait and run, and how many are in the dead-letter queue: an error for those."""
    dead = queue.replace(".fifo", "-dead.fifo")
    names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"]
    try:
        here = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=names)["Attributes"]
        lost = int(sqs.get_queue_attributes(QueueUrl=dead, AttributeNames=names[:1])["Attributes"][names[0]])
    except Exception as e:  # botocore's errors
        print(f"::warning::The daily queue's state couldn't be read ({type(e).__name__}).")
        return
    print(f"The daily queue: {here[names[0]]} items waiting, {here[names[1]]} taken by jobs or deferred.")
    if lost:
        print(f"::error::{lost} items are in the daily dead-letter queue: "
              f"each was received ten times without being finished.")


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
    kind = "daily" if args.fetch or not args.deploy else "publish"
    now = now or time.time()
    queue = env["DAILY_QUEUE_URL"]
    items, still, failed = [], [], {}
    # A chunk at a time, marked then sent, so a job stopped between the two leaves at most a chunk marked unsent.
    for i in range(0, len(towns), SEND_AT_ONCE):
        marked = []
        for town in towns[i:i + SEND_AT_ONCE]:
            new = item_for(town, args, kind, memory_of(args.root, town))
            try:
                (marked if mark_queued(table, new, now) else still).append(new)
            except Exception as e:  # botocore's errors: this town waits for the next run
                failed[town] = f"not marked queued: {type(e).__name__}: {e}"
        not_sent = send(sqs, queue, marked)
        for new in marked:
            if new["town"] in not_sent:
                try:
                    unmark(table, new)
                except Exception:  # the mark runs out by itself
                    pass
        failed.update(not_sent)
        items += marked
    if still:
        print(f"::notice::Still queued or running from an earlier run, so not sent again: "
              f"{', '.join(i['town'] for i in still)}")
    sent = [i["town"] for i in items if i["town"] not in failed]
    print(f"Sent {len(sent)} towns to the daily queue: {', '.join(sent) or 'none'}")
    for town, why in failed.items():
        print(f"::error::{town}: its daily run on AWS: {why}")
    queue_state(sqs, queue)
    return 1 if failed else 0


def item() -> dict:
    return json.loads(os.environ["ITEM"])


def keep(sqs, env=os.environ, sleep=time.sleep, rounds: int | None = None) -> None:
    n = 0
    while rounds is None or n < rounds:
        try:
            sqs.change_message_visibility(QueueUrl=env["QUEUE_URL"], ReceiptHandle=env["RECEIPT_HANDLE"],
                                          VisibilityTimeout=KEEP_SECONDS)
        except Exception as e:  # past SQS's 12 hours, or the network: the run goes on; the feeder won't start a
            print(f"::warning::the item couldn't be kept hidden ({type(e).__name__})")  # second job while it runs
        n += 1
        sleep(KEEP_EVERY)


def hold(sqs, env=os.environ) -> None:
    sqs.change_message_visibility(QueueUrl=env["QUEUE_URL"], ReceiptHandle=env["RECEIPT_HANDLE"],
                                  VisibilityTimeout=HOLD_SECONDS)


def done_key(current: dict) -> str:
    return f"done:{dedup(current)}"


def done(table, current: dict) -> bool:
    return bool(table.get_item(Key={"key": done_key(current)}, ConsistentRead=True).get("Item"))


def finish(sqs, table, current: dict, env=os.environ, now=None) -> None:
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


def moved(table, current: dict, commit: str, now: float) -> tuple[dict | None, str]:
    """The item as it runs at `commit`, a later commit on main than it was sent at; else None and why not."""
    if current.get("moved"):
        return None, "it was moved to a later commit once already"
    if current.get("kind") == "collect":
        return None, "a collect: the town's next run collects its batch"
    if not commit or commit == current.get("commit"):
        return None, "no later commit"
    mark = table.get_item(Key={"key": f"queued:{group(current['kind'], current['town'])}"},
                          ConsistentRead=True).get("Item")
    if not mark or mark.get("run") != current["run"] or int(mark.get("until", 0)) < now:
        return None, "the town's queued mark isn't this item's run any more: a later send runs the town"
    return {**current, "commit": commit, "moved": True}, ""


def follow(sqs, current: dict, batch_id: str, now: float, env=os.environ) -> str | None:
    """The town's next collect of batch `batch_id` on the queue, unless it has been asked for too often; why not,
    else None. A batch other than the one this item collected starts its attempts again."""
    same = current.get("kind") == "collect" and current.get("batch_id") == batch_id
    attempt = int(current.get("attempt", 0)) + 1 if same else 1
    if attempt > COLLECT_ATTEMPTS:
        return f"the summaries batch wasn't collected after {COLLECT_ATTEMPTS} tries"
    nxt = {**current, "kind": "collect", "attempt": attempt, "batch_id": batch_id, "not_before": int(now + BATCH_WAIT)}
    failed = send(sqs, env["DAILY_QUEUE_URL"], [nxt])
    return failed.get(current["town"])


def limits() -> dict[str, int]:
    return json.loads(LIMITS.read_text()) if LIMITS.exists() else {}


def acquire(table, vendor: str, holder: str, limit: int, clock=time.time, sleep=time.sleep) -> bool:
    """A turn at the vendor, waiting up to GATE_WAIT for one; True once taken. The vendor's item holds each holder's
    lease's end and a version, so two workers that read it at once can't both take its last turn."""
    deadline = clock() + GATE_WAIT
    key = f"vendor:{vendor}"
    while True:
        now = clock()
        found = table.get_item(Key={"key": key}, ConsistentRead=True).get("Item") or {}
        holders = {h: int(e) for h, e in (found.get("holders") or {}).items() if int(e) > now}
        if holder in holders or len(holders) < limit:
            holders[holder] = int(now + LEASE_SECONDS)
            if write(table, key, holders, found.get("version")):
                return True
            continue  # another worker wrote first: read again
        if now >= deadline:
            return False
        sleep(random.uniform(5, 20))


def release(table, vendor: str, holder: str, clock=time.time, tries: int = 5) -> None:
    key = f"vendor:{vendor}"
    for _ in range(tries):
        found = table.get_item(Key={"key": key}, ConsistentRead=True).get("Item") or {}
        holders = {h: int(e) for h, e in (found.get("holders") or {}).items() if h != holder and int(e) > clock()}
        if write(table, key, holders, found.get("version")):
            return


def write(table, key: str, holders: dict[str, int], version) -> bool:
    """The vendor's holders, if no one wrote since `version` was read; False if someone did."""
    try:
        table.put_item(
            Item={"key": key, "holders": holders, "version": int(version or 0) + 1},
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
        return 0 if acquire(table, vendor, holder, int(limit)) else 75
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
    for name in ("keep", "hold", "ran", "finish"):
        sub.add_parser(name)
    m = sub.add_parser("moved")
    m.add_argument("commit", help="a later commit on main that pins the image's engine")
    f = sub.add_parser("follow")
    f.add_argument("batch_file", type=Path, help="the town's data/summary-batch.json")
    s = sub.add_parser("split")
    s.add_argument("--root", type=Path, default=Path.cwd())
    g = sub.add_parser("gate")
    g.add_argument("action", choices=("acquire", "release"))
    g.add_argument("vendor")
    g.add_argument("holder")
    args = parser.parse_args()

    if args.command == "gate":
        return gate(args.action, args.vendor, args.holder)
    if args.command == "split":
        print(json.dumps(split(json.load(sys.stdin), args.root), separators=(",", ":")))
        return 0
    import boto3
    from botocore.config import Config
    config = Config(retries={"mode": "adaptive", "max_attempts": 8})
    sqs = boto3.client("sqs", config=config)
    if args.command == "dispatch":
        return dispatch(args, sqs, daily_table(), boto3.client("ecr", config=config))
    if args.command == "keep":
        keep(sqs)
    elif args.command == "hold":
        hold(sqs)
    elif args.command == "ran":
        return 4 if done(daily_table(), item()) else 0
    elif args.command == "finish":
        finish(sqs, daily_table(), item())
    elif args.command == "moved":
        new, why = moved(daily_table(), item(), args.commit, time.time())
        if not new:
            print(f"{item()['town']}: not run at {args.commit}: {why}", file=sys.stderr)
            return 1
        print(json.dumps(new, sort_keys=True))
    elif args.command == "follow":
        batch_id = str(json.loads(args.batch_file.read_text()).get("id") or "")
        why = follow(sqs, item(), batch_id, time.time()) if batch_id else "the batch file names no batch"
        if why:
            print(f"::warning::{item()['town']}: no collect sent: {why}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
