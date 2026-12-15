"""The document archive of the towns set to `[runs] archive = "aws"`, run by workers on AWS Batch: archive.yml's plan
and aws job, and what its jobs and archive.yml's own share.

    where     (archive.yml's plan) `where --root ROOT TOWN...`: prints {"github": [...], "aws": [...]}, the towns that
              are archived by archive.yml's matrix and those archived on AWS. A town set to "aws" whose data isn't kept
              in the town data bucket alone ([town_data] mode = "store") stays on GitHub, with a warning; so does one
              whose [runs] archive is neither "github" nor "aws". A town is never in both lists, so no night archives
              it twice: two runs at once each write the year's manifest.
    dispatch  (archive.yml's aws job) Checks that the image repository's `current-daily` image is the engine
              engine-version pins (workers/daily_aws.py), then marks each town queued in the daily table (DAILY_TABLE,
              queued:<town>:archive), unless its item from an earlier send is still queued or running, and puts an
              item a town on the archive queue (ARCHIVE_QUEUE_URL), in the town's own archive message group, so one
              town's archive runs never overlap. The queue's feeder submits a Batch job for each, after the daily
              runs (publick-internal's infra/modules/daily/feeder). It doesn't wait for them.
    skip      (archive.yml's GitHub jobs, which have no vendor gate) Prints the vendors the archive doesn't ask,
              comma-separated: those given a limit in workers/vendor-limits.json, less ARCHIVE_READS. A worker on
              AWS (workers/archive-town.sh) skips none: it reads them holding their turn at the gate.
    gated     (workers/archive-town.sh) Prints the vendors given a limit, comma-separated: the only ones the
              worker's archive takes turns at (the engine's --gate-vendors).

An item is {"kind": "archive", "town", "commit", "run"}. Its worker (workers/archive-town.sh) keeps, holds and finishes
it with daily_aws.py's keep, hold, ran and finish, which key it as its own: done:<run>-archive-0-<town> and
queued:<town>:archive.

Run dispatch with AWS credentials that may send to the queue, read its attributes, write the daily table, and describe
the images:

    python workers/archive_aws.py dispatch --towns rockport-ma,salem-ma --commit SHA --run RUN
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
import daily_aws  # noqa: E402

KIND = "archive"
# The vendors given a limit that the archive reads all the same, at night, outside the gate. The archive takes no turn
# at a vendor (a pass of hours would hold it), so a limited vendor's links wait, except these. "opengov" (Rhode
# Island's Open Meetings portal) is one: its listing pass reads past what the daily reader reads, so its towns' archives
# would otherwise never finish, and a few towns at its reader's 5 s a request are well within what the portal takes.
# Until the archive takes a vendor's turns, a vendor here should have few towns.
ARCHIVE_READS = ("opengov",)
# How long a town's queued mark stands: as long as the archive queue keeps an item (seven days, publick-internal's
# infra/production/daily.tf), since one may wait that long behind the daily runs (archive-waiting alarms at two). So a
# town has one item at most: a send while it waits isn't made. Its job's finish takes the mark away; an item that
# expires or goes to the dead-letter queue leaves it to run out.
QUEUED_HOURS = 7 * 24


def where(root: Path, town: str) -> str:
    """"aws" if the town's own config sends its archive to AWS and it can run there; else "github", with a warning when
    it says "aws" and can't, or says something else."""
    import tomllib
    for path in sorted((root / "towns" / town / "config").glob("*.toml")):
        config = tomllib.loads(path.read_text())
        runs = config.get("runs") or {}
        on = runs.get(KIND, "github") if isinstance(runs, dict) else None
        if on not in ("github", "aws"):
            print(f'::warning::{town}: [runs] archive is "github" or "aws", not {on!r}; archived on GitHub.',
                  file=sys.stderr)
            return "github"
        if on == "aws" and (config.get("town_data") or {}).get("mode") != "store":
            print(f'::warning::{town}: [runs] archive = "aws" needs [town_data] mode = "store"; archived on GitHub.',
                  file=sys.stderr)
            return "github"
        return on
    return "github"


def split(root: Path, towns: list[str]) -> dict[str, list[str]]:
    found = {"github": [], "aws": []}
    for town in towns:
        found[where(root, town)].append(town)
    return found


def skip(limits: Path = daily_aws.LIMITS) -> str:
    if not limits.exists():
        return ""
    return ",".join(sorted(v for v in json.loads(limits.read_text()) if v not in ARCHIVE_READS))


def item_for(town: str, commit: str, run: str) -> dict:
    return {"kind": KIND, "town": town, "commit": commit, "run": run}


def queue_state(sqs, queue: str) -> None:
    """How many items wait or run, and how many are in the dead-letter queue: an error for those."""
    names = ["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"]
    try:
        here = sqs.get_queue_attributes(QueueUrl=queue, AttributeNames=names)["Attributes"]
        dead = queue.replace(".fifo", "-dead.fifo")
        lost = int(sqs.get_queue_attributes(QueueUrl=dead, AttributeNames=names[:1])["Attributes"][names[0]])
    except Exception as e:  # botocore's errors
        print(f"::warning::The archive queue's state couldn't be read ({type(e).__name__}).")
        return
    print(f"The archive queue: {here[names[0]]} items waiting, {here[names[1]]} taken by jobs.")
    if lost:
        print(f"::error::{lost} items are in the archive's dead-letter queue: each was received ten times without "
              f"being finished. Their jobs' log: /aws/batch/archive.")


def dispatch(towns: list[str], commit: str, run: str, sqs, table, ecr, env=os.environ, now=None,
             wait: float = daily_aws.IMAGE_WAIT) -> int:
    engine = env["ENGINE_VERSION"]
    if why := daily_aws.image_waited(ecr, env["ENGINE_IMAGE_REPOSITORY"].split("/", 1)[-1], engine, wait):
        print(f"::error::Not archived on AWS: {why}. The Engine image workflow builds it when engine-version moves; "
              f"these towns wait for the next night: {', '.join(towns)}")
        return 1
    now = now or time.time()
    queue = env["ARCHIVE_QUEUE_URL"]
    sent, still, failed = [], [], {}
    # A chunk at a time, marked then sent, so a job stopped between the two leaves at most a chunk marked unsent.
    for i in range(0, len(towns), daily_aws.SEND_AT_ONCE):
        marked = []
        for town in towns[i:i + daily_aws.SEND_AT_ONCE]:
            new = item_for(town, commit, run)
            try:
                if daily_aws.mark_queued(table, new, now, QUEUED_HOURS):
                    marked.append(new)
                else:
                    still.append(town)
            except Exception as e:  # botocore's errors: this town waits for the next night
                failed[town] = f"not marked queued: {daily_aws.error_code(e)}"
        not_sent = daily_aws.send(sqs, queue, marked)
        for new in marked:
            if new["town"] in not_sent:
                try:
                    daily_aws.unmark(table, new)
                except Exception:  # the mark runs out by itself
                    pass
            else:
                sent.append(new["town"])
        failed.update(not_sent)
    if still:
        print(f"::notice::Still queued or running from an earlier night, so not sent again: {', '.join(still)}")
    print(f"Sent {len(sent)} towns to the archive queue: {', '.join(sent) or 'none'}")
    for town, why in failed.items():
        print(f"::error::{town}: its archive on AWS: {why}")
    queue_state(sqs, queue)
    return 1 if failed else 0


def gated(limits: Path = daily_aws.LIMITS) -> str:
    """The vendors given a limit, comma-separated: those a worker on AWS takes turns at (the engine's
    --gate-vendors)."""
    if not limits.exists():
        return ""
    return ",".join(sorted(json.loads(limits.read_text())))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = parser.add_subparsers(dest="command", required=True)
    w = sub.add_parser("where")
    w.add_argument("--root", type=Path, default=Path.cwd(), help="the network repository, for the towns' configs")
    w.add_argument("towns", nargs="*")
    d = sub.add_parser("dispatch")
    d.add_argument("--towns", required=True, help="town folders, comma-separated")
    d.add_argument("--commit", required=True)
    d.add_argument("--run", required=True, help="the workflow run sending them, for the items' deduplication")
    sub.add_parser("skip")
    sub.add_parser("gated")
    args = parser.parse_args()

    if args.command == "where":
        print(json.dumps(split(args.root, args.towns), separators=(",", ":")))
        return 0
    if args.command == "skip":
        print(skip())
        return 0
    if args.command == "gated":
        print(gated())
        return 0
    import boto3
    from botocore.config import Config
    config = Config(retries={"mode": "adaptive", "max_attempts": 8})
    towns = [t for t in args.towns.split(",") if t]
    return dispatch(towns, args.commit, args.run, boto3.client("sqs", config=config), daily_aws.daily_table(),
                    boto3.client("ecr", config=config))


if __name__ == "__main__":
    sys.exit(main())
