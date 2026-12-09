"""Daily runs of the towns set to `[runs] daily = "aws"`, run by workers on AWS Batch: network.yml's plan and aws job,
and the commands its workers use.

    split     (network.yml's plan) Reads the plan's matrix on stdin and writes {"matrix": the matrix less the towns
              set to `[runs] daily = "aws"`, "aws": those towns}. A town set to "aws" that can't run there stays in the
              matrix, with a warning: its data isn't kept in the bucket alone ([town_data] mode = "store"), or it
              sends address alerts ([alerts] follow), which the towns job sends after its last publish.
    dispatch  (network.yml's aws job) Checks that the image repository's `current-daily` image is the engine
              engine-version pins: if it isn't (the image workflow hasn't built it yet), nothing is sent, and the towns
              wait for the next run. Then marks each town queued in the daily table (DAILY_TABLE), unless its run from
              an earlier send is still queued or running, and puts an item a town on the daily queue
              (DAILY_QUEUE_URL), in the town's message group (<town>:daily, or <town>:publish for a run that only
              publishes), so one town's runs never overlap. The queue's feeder submits a Batch job for each
              (publick-internal's infra/production/daily.tf). It doesn't wait for them: each town's run record, which
              its job pushes, is what the home job reads, then or at its next run. It says how many items wait, and
              how many went to the dead-letter queue.
    keep      (a worker) Keeps its item hidden while the run goes on, every 10 minutes, until stopped.
    finish    (a worker) Deletes its item and the town's queued mark: the run is over, whatever its result.
    follow    (a worker) Puts the item that follows on the queue: a collect of the town's summaries batch, due
              BATCH_WAIT later, in the town's group, behind this one.
    gate      (the engine's PUBLICK_VENDOR_GATE) `gate acquire <vendor> <holder>` and `gate release <vendor> <holder>`:
              a turn at a vendor that limits how many towns read it at once (workers/vendor-limits.json, a vendor's
              name to its limit), held in the daily table until released or its lease runs out. A vendor with no
              limit of its own is limited only by how many towns run at once: nothing is asked.

The item, a JSON object: kind (daily, collect, publish), town (its folder), commit (this repository's, on main, whose
workers/ the job runs), run (the workflow run that sent it), and the run's options: fetch, deploy, sources, sample,
force, batch (summaries sent as a batch), allowance_share and backlog_share (the budget job's), attempt (a collect's).

Run dispatch with AWS credentials that may send to the queue, read its attributes, write the daily table, and
describe the images:

    python workers/daily_aws.py dispatch --towns lowell-ma,salem-ma --commit SHA --run RUN [--fetch] [--deploy]
        [--sources meetings] [--sample] [--full-towns "a b"] [--force] [--batch] [--allowance-share N]
        [--backlog-share N]
"""

from __future__ import annotations

import argparse
import json
import os
import random
import sys
import time
from pathlib import Path

SEND_AT_ONCE = 10
# The image tag the daily jobs run (infra's module.daily image_tag).
IMAGE_TAG = "current-daily"
# How long an item stays hidden after each keep: past the next keep, so a worker that stops keeping it (killed)
# gives it back soon after.
KEEP_SECONDS = 1800
KEEP_EVERY = 600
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
        elif (config.get("alerts") or {}).get("follow"):
            why = "sends address alerts, which only the towns job sends"
        else:
            return True
        print(f'::warning::{town}: [runs] daily = "aws" {why}; run on GitHub.', file=sys.stderr)
        return False
    return False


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


def item_for(town: str, args, kind: str) -> dict:
    full = set((args.full_towns or "").split())
    return {
        "kind": kind, "town": town, "commit": args.commit, "run": args.run,
        "fetch": args.fetch, "deploy": args.deploy, "sources": args.sources or "",
        "sample": args.sample or bool(full and town not in full), "force": args.force, "batch": args.batch,
        "allowance_share": args.allowance_share or "", "backlog_share": args.backlog_share or "",
    }


def dedup(item: dict) -> str:
    return f"{item['run']}-{item['kind']}-{item.get('attempt', 0)}-{item['town']}"[:128]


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
                             "until": int(now + QUEUED_HOURS * 3600), "run": item["run"]},
                       ConditionExpression="attribute_not_exists(#k) OR #u < :now",
                       ExpressionAttributeNames={"#k": "key", "#u": "until"},
                       ExpressionAttributeValues={":now": int(now)})
        return True
    except Exception as e:
        if conditional_failed(e):
            return False
        raise


def unmark(table, item: dict) -> None:
    table.delete_item(Key={"key": f"queued:{group(item['kind'], item['town'])}"})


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
        print(f"::error::{lost} items are in the daily dead-letter queue: their towns failed ten times "
              f"(RUNBOOK.md, Daily runs on AWS Batch).")


def dispatch(args, sqs, table, ecr, env=os.environ, now=None) -> int:
    towns = [t for t in args.towns.split(",") if t]
    engine = env["ENGINE_VERSION"]
    if why := image_ready(ecr, env["ENGINE_IMAGE_REPOSITORY"].split("/", 1)[-1], engine):
        print(f"::error::Not run on AWS: {why}. The Engine image workflow builds it when engine-version moves; "
              f"these towns wait for the next run: {', '.join(towns)}")
        return 1
    kind = "daily" if args.fetch or not args.deploy else "publish"
    now = now or time.time()
    items, still = [], []
    for town in towns:
        new = item_for(town, args, kind)
        (items if mark_queued(table, new, now) else still).append(new)
    if still:
        print(f"::notice::Still queued or running from an earlier run, so not sent again: "
              f"{', '.join(i['town'] for i in still)}")
    failed = send(sqs, env["DAILY_QUEUE_URL"], items)
    for item in items:
        if item["town"] in failed:
            unmark(table, item)
    sent = [i["town"] for i in items if i["town"] not in failed]
    print(f"Sent {len(sent)} towns to the daily queue: {', '.join(sent) or 'none'}")
    for town, why in failed.items():
        print(f"::error::{town}: its daily run on AWS: {why}")
    queue_state(sqs, env["DAILY_QUEUE_URL"])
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


def finish(sqs, table, current: dict, env=os.environ) -> None:
    try:
        sqs.delete_message(QueueUrl=env["QUEUE_URL"], ReceiptHandle=env["RECEIPT_HANDLE"])
    except Exception as e:  # a handle no longer current (the item came back): it runs again, and its lock holds it
        print(f"::warning::the item couldn't be deleted ({type(e).__name__}); it may run once more")
    if current["kind"] != "collect":
        try:
            unmark(table, current)
        except Exception as e:  # the mark runs out by itself
            print(f"::warning::the town's queued mark couldn't be taken away ({type(e).__name__})")


def follow(sqs, current: dict, now: float, env=os.environ) -> str | None:
    """The town's next collect on the queue, unless the batch has been asked for too often; why not, else None."""
    attempt = int(current.get("attempt", 0)) + 1
    if attempt > COLLECT_ATTEMPTS:
        return f"the summaries batch wasn't collected after {COLLECT_ATTEMPTS} tries"
    nxt = {**current, "kind": "collect", "attempt": attempt, "not_before": int(now + BATCH_WAIT)}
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
    for name in ("keep", "finish", "follow"):
        sub.add_parser(name)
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
    elif args.command == "finish":
        finish(sqs, daily_table(), item())
    elif args.command == "follow":
        if why := follow(sqs, item(), time.time()):
            print(f"::warning::{item()['town']}: no collect sent: {why}")
            return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
