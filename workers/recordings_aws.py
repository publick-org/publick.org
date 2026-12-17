"""Recordings of the towns set to `[runs] recordings = "aws"`, run by workers on AWS Batch: recordings.yml's aws job.

First checks that the image repository's `current` image is the engine engine-version pins (ENGINE_IMAGE_REPOSITORY,
ENGINE_VERSION): if it isn't (the image workflow hasn't built it yet), nothing is submitted, and the towns wait for the
next run. Then submits a job a town to the queue (RECORDINGS_QUEUE, with RECORDINGS_JOB_DEFINITION), each running
workers/recordings-town.sh at the commit the workflow's run started from, tagged with its town, and stopped by Batch
an hour after its --hours (the worker stops its run half an hour before that, and its lock lasts half an hour after). A town whose job from an earlier run is still waiting or
running is left to it, as recordings.yml's GitHub jobs wait for one another. Waits for the jobs to end, then reads
each town's recordings_status.json from the town data bucket, as its job pushed it, and writes the towns whose job
transcribed something, comma-separated, to the step's `transcribed` output. A job that failed, or that didn't end in
time, fails the command, after the others are read; its log is in the queue's log group under the stream named.

With --when-due (a run the network's scheduler started, which names no towns), a town is submitted only when its
last run's recordings_status.json, in the town data bucket, says it's due (due()): its next_due has come (the engine's
pipeline/fetch_recordings.py writes when its next run has something likely to do), or its last run was DAILY or more
ago, or there's no status to tell, or none that reads.

Run with the engine on PYTHONPATH (it reads each town's config and its place in the bucket through the engine),
PUBLICK_NETWORK_DIR naming this repository's checkout, and AWS credentials that may submit, list and describe the
jobs, describe the images, and read the towns' recordings status (TOWN_DATA_BUCKET, TOWN_DATA_REGION).

    python workers/recordings_aws.py --towns lowell-ma,salem-ma --commit SHA --hours 4 [--find-only] [--when-due]
                                     [--again town:id ...] [--redo town:id ...] [--wait-hours 5]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

# Jobs described in one request, at most (Batch's DescribeJobs).
DESCRIBE_AT_ONCE = 100
DONE = ("SUCCEEDED", "FAILED")
ACTIVE = ("SUBMITTED", "PENDING", "RUNNABLE", "STARTING", "RUNNING")
PREFIX = "recordings-"
# Past a job's hours: its pull, its push, and an attempt retried after its instance was stopped.
JOB_MARGIN_HOURS = 1.0


# A town is run at least this long after its last run, due or not: each run lists every recording of its window, so
# one a day finds what next_due can't foresee (a meeting listed since, a recording posted days after its meeting).
# Under a day, so a town run at one of the day's runs is run again at the same one the next day, not the one after.
DAILY = timedelta(hours=20)


def job_name(town: str, started: datetime) -> str:
    # Letters, digits, hyphens and underscores, up to 128.
    return f"{PREFIX}{town}-{started:%Y%m%dT%H%M%S}"[:128]


def town_of_name(name: str) -> str | None:
    """The town of a job named by job_name(), or None for a name it didn't make."""
    if not name.startswith(PREFIX) or "-" not in name[len(PREFIX):]:
        return None
    return name[len(PREFIX):].rsplit("-", 1)[0]


def sent_back(items: list[str], town: str) -> str:
    """The recording ids given as town:id for this town, comma-separated."""
    return ",".join(item.split(":", 1)[1] for item in items if item.split(":", 1)[0] == town)


def image_ready(ecr, repository: str, engine: str) -> str | None:
    """None if the repository's `current` image is the engine's release; else why not."""
    try:
        images = ecr.describe_images(repositoryName=repository, imageIds=[{"imageTag": engine}])["imageDetails"]
    except Exception as e:  # botocore's ImageNotFoundException, or the registry unreachable
        return f"no image of engine {engine} ({type(e).__name__})"
    if "current" not in (images[0].get("imageTags") or []):
        return (f"the current image isn't engine {engine} (not built yet, or moved to another build by hand: run "
                f"Engine image with no version to put it back)")
    return None


# How long main waits for that image, asking again every IMAGE_EVERY seconds, before the towns wait for the next
# run: a push that moves engine-version starts the Engine image workflow, which takes about two minutes.
IMAGE_WAIT = 600
IMAGE_EVERY = 30


def building(why: str) -> bool:
    """Whether image_ready's reason may be an image still being built (none of that tag yet, or the tag not moved
    yet), so worth asking again; not a refusal, a missing repository, or the registry unreachable."""
    return "(ImageNotFoundException)" in why or "isn't engine" in why


def image_waited(ecr, repository: str, engine: str, wait: float = IMAGE_WAIT, sleep=time.sleep,
                 clock=time.monotonic) -> str | None:
    """image_ready, asked again every IMAGE_EVERY seconds for up to `wait` seconds while the image may still be building."""
    end = clock() + wait
    while (why := image_ready(ecr, repository, engine)) and building(why) and clock() + IMAGE_EVERY <= end:
        sleep(IMAGE_EVERY)
    return why


def still_running(batch, queue: str) -> set[str]:
    """The towns with a recordings job waiting or running in the queue."""
    towns = set()
    for status in ACTIVE:
        token = None
        while True:
            answer = batch.list_jobs(jobQueue=queue, jobStatus=status, **({"nextToken": token} if token else {}))
            towns |= {t for job in answer.get("jobSummaryList", []) if (t := town_of_name(job["jobName"]))}
            token = answer.get("nextToken")
            if not token:
                break
    return towns


def submit(batch, towns: list[str], commit: str, hours: float, find_only: bool, again: list[str], redo: list[str],
           queue: str, definition: str, started: datetime) -> tuple[dict[str, str], dict[str, str]]:
    """A job a town; returns each submitted town's job id, and why each other town wasn't submitted."""
    ids, failed = {}, {}
    for town in towns:
        environment = {"TOWN": town, "NETWORK_COMMIT": commit, "HOURS": f"{hours:g}",
                       "FIND_ONLY": "true" if find_only else "", "AGAIN": sent_back(again, town),
                       "REDO": sent_back(redo, town)}
        try:
            answer = batch.submit_job(
                jobName=job_name(town, started), jobQueue=queue, jobDefinition=definition,
                containerOverrides={"environment": [{"name": k, "value": v} for k, v in environment.items()]},
                timeout={"attemptDurationSeconds": int((hours + JOB_MARGIN_HOURS) * 3600)},
                tags={"town": town, "writer": "recordings"}, propagateTags=True)
        except Exception as e:  # One town's refusal doesn't stop the others'.
            failed[town] = f"not submitted: {e}"
            continue
        ids[town] = answer["jobId"]
        print(f"{town}: job {answer['jobId']}")
    return ids, failed


def wait(batch, ids: dict[str, str], deadline: float, every: float = 60, clock=time.monotonic,
         sleep=time.sleep) -> dict[str, dict]:
    """Each town's job as Batch last described it, once every one has ended or the deadline passes. A request that
    fails is tried again at the next poll."""
    jobs: dict[str, dict] = {}
    town_of = {job: town for town, job in ids.items()}
    while True:
        open_ids = [job for job in ids.values() if jobs.get(town_of[job], {}).get("status") not in DONE]
        for i in range(0, len(open_ids), DESCRIBE_AT_ONCE):
            try:
                described = batch.describe_jobs(jobs=open_ids[i:i + DESCRIBE_AT_ONCE])["jobs"]
            except Exception as e:  # botocore's errors: throttled, or the network
                print(f"::warning::Batch didn't answer ({type(e).__name__}); asking again at the next poll.")
                continue
            for job in described:
                jobs[town_of[job["jobId"]]] = job
        if all(jobs.get(town, {}).get("status") in DONE for town in ids) or clock() >= deadline:
            return jobs
        sleep(every)


def transcribed(towns: list[str], started: datetime, read_status) -> tuple[list[str], dict[str, str]]:
    """The towns whose recordings_status.json, written since started, lists a recording transcribed; and the towns
    whose status couldn't be read, with why."""
    new, unread = [], {}
    for town in towns:
        try:
            status = read_status(town)
            if status and status.get("transcribed") and datetime.fromisoformat(status["updated_at"]) >= started:
                new.append(town)
        except (Exception, SystemExit) as e:  # read_config stops at a bad config with SystemExit.
            unread[town] = str(e) or type(e).__name__
    return new, unread


def bucket_status(network: Path):
    """A function reading a town's recordings_status.json from the town data bucket, as its job pushed it."""
    from pipeline import town_data
    from pipeline.config import read_config

    client = None

    def read(town: str) -> dict | None:
        nonlocal client
        config = read_config(next((network / "towns" / town / "config").glob("*.toml")), network)
        store = town_data.Store(config, client=client)
        client = store.client
        body = store.get(store.key("data", *town_data.RECORDINGS_FILES[1].split("/")))
        return json.loads(body) if body else None
    return read


def due(status, now: datetime) -> bool:
    """Whether a town's run is due, by its last run's recordings_status.json (None where it has none): its next_due
    has come, or its last run was DAILY or more ago. Due where the status doesn't say (none, an engine that doesn't
    write next_due, a time that doesn't read)."""
    try:
        if not isinstance(status, dict) or "next_due" not in status:
            return True
        if now - datetime.fromisoformat(status["updated_at"]) >= DAILY:
            return True
        return status["next_due"] is not None and datetime.fromisoformat(status["next_due"]) <= now
    except (KeyError, TypeError, ValueError):
        return True


def due_towns(towns: list[str], now: datetime, read_status) -> tuple[list[str], list[str], dict[str, str]]:
    """The towns whose run is due (due()), and those not; and the towns whose status couldn't be read, with why,
    which are due."""
    todo, idle, unread = [], [], {}
    for town in towns:
        try:
            status = read_status(town)
        except (Exception, SystemExit) as e:  # read_config stops at a bad config with SystemExit.
            unread[town] = str(e) or type(e).__name__
            todo.append(town)
            continue
        (todo if due(status, now) else idle).append(town)
    return todo, idle, unread


def failure(job: dict) -> str:
    reason = f": {job['statusReason']}" if job.get("statusReason") else ""
    stream = (job.get("container") or {}).get("logStreamName")
    return f"{job.get('status', 'not described')}{reason}{f' (log stream {stream})' if stream else ''}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--towns", required=True, help="town folders, comma-separated")
    parser.add_argument("--commit", required=True, help="the commit the jobs check out")
    parser.add_argument("--hours", type=float, default=4.0)
    parser.add_argument("--find-only", action="store_true")
    parser.add_argument("--when-due", action="store_true",
                        help="submit only the towns whose last run's status says they're due")
    parser.add_argument("--again", action="append", default=[], metavar="TOWN:ID")
    parser.add_argument("--redo", action="append", default=[], metavar="TOWN:ID")
    parser.add_argument("--wait-hours", type=float, default=5.0, help="how long to wait for the jobs to end")
    args = parser.parse_args()
    towns = [t for t in args.towns.split(",") if t]
    started = datetime.now(timezone.utc)
    # The wait for the jobs ends --wait-hours from here, a wait for the image included, inside the job's timeout.
    deadline = time.monotonic() + args.wait_hours * 3600
    out = os.environ.get("GITHUB_OUTPUT")

    import boto3
    from botocore.config import Config
    retries = Config(retries={"mode": "adaptive", "max_attempts": 8})
    batch, ecr = boto3.client("batch", config=retries), boto3.client("ecr", config=retries)
    queue = os.environ["RECORDINGS_QUEUE"]

    engine = os.environ["ENGINE_VERSION"]
    if why := image_waited(ecr, os.environ["ENGINE_IMAGE_REPOSITORY"].split("/", 1)[-1], engine):
        print(f"::error::Not run on AWS: {why}. The Engine image workflow builds it when engine-version moves; "
              f"these towns wait for the next run: {', '.join(towns)}")
        return 1

    running = still_running(batch, queue)
    for town in sorted(running & set(towns)):
        print(f"::notice::{town}: its recordings job from an earlier run is still going; left to it.")
    todo = [t for t in towns if t not in running]
    read_status = bucket_status(Path(os.environ["PUBLICK_NETWORK_DIR"]))
    if args.when_due:
        todo, idle, unread = due_towns(todo, started, read_status)
        for town, why in unread.items():
            print(f"::warning::{town}: its recordings status couldn't be read, so it's run: {why}")
        print(f"Due: {', '.join(todo) or 'none'}")
        print(f"Not due (nothing likely to do since their last run): {', '.join(idle) or 'none'}")
    ids, failed = submit(batch, todo, args.commit, args.hours, args.find_only, args.again, args.redo, queue,
                         os.environ["RECORDINGS_JOB_DEFINITION"], started)
    jobs = wait(batch, ids, deadline)
    for town in ids:
        if jobs.get(town, {}).get("status") != "SUCCEEDED":
            failed[town] = f"job {ids[town]} {failure(jobs.get(town, {}))}"

    new, unread = transcribed(list(ids), started, read_status)
    for town, why in failed.items():
        print(f"::error::{town}: its recordings on AWS: {why}")
    for town, why in unread.items():
        print(f"::warning::{town}: its recordings status couldn't be read, so it waits for its next daily run: {why}")
    print(f"Transcribed: {','.join(new) or 'none'}")
    if out:
        with open(out, "a") as f:
            f.write(f"transcribed={','.join(new)}\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
