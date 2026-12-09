"""Recordings of the towns set to `[runs] recordings = "aws"`, run by workers on AWS Batch: recordings.yml's aws job.

Submits a job a town to the queue (RECORDINGS_QUEUE, with RECORDINGS_JOB_DEFINITION), each running
workers/recordings-town.sh at the commit the workflow's run started from, tagged with its town; waits for them all
to end; then reads each town's recordings_status.json from the town data bucket, as the job pushed it, and prints the
towns whose job transcribed something, comma-separated, for the workflow's update job. A job that failed, or that
didn't end in time, fails the command, after the others are read.

Run from the engine's folder (it reads each town's config and its place in the bucket through the engine), with
PUBLICK_NETWORK_DIR naming this repository's checkout, and AWS credentials that may submit and describe the jobs and
read the bucket (TOWN_DATA_BUCKET, TOWN_DATA_REGION).

    python ../workers/recordings_aws.py --towns lowell-ma,salem-ma --commit SHA --hours 4 [--find-only]
                                        [--again town:id ...] [--redo town:id ...] [--wait-hours 5]
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

# Jobs described in one request, at most (Batch's DescribeJobs).
DESCRIBE_AT_ONCE = 100
DONE = ("SUCCEEDED", "FAILED")


def job_name(town: str, started: datetime) -> str:
    # Letters, digits, hyphens and underscores, up to 128.
    return f"recordings-{town}-{started:%Y%m%dT%H%M%S}"[:128]


def sent_back(items: list[str], town: str) -> str:
    """The recording ids given as town:id for this town, comma-separated."""
    return ",".join(item.split(":", 1)[1] for item in items if item.split(":", 1)[0] == town)


def submit(batch, towns: list[str], commit: str, hours: float, find_only: bool, again: list[str], redo: list[str],
           queue: str, definition: str, started: datetime) -> dict[str, str]:
    """A job a town; returns each town's job id."""
    ids = {}
    for town in towns:
        environment = {"TOWN": town, "NETWORK_COMMIT": commit, "HOURS": f"{hours:g}",
                       "FIND_ONLY": "true" if find_only else "", "AGAIN": sent_back(again, town),
                       "REDO": sent_back(redo, town)}
        answer = batch.submit_job(
            jobName=job_name(town, started), jobQueue=queue, jobDefinition=definition,
            containerOverrides={"environment": [{"name": k, "value": v} for k, v in environment.items()]},
            tags={"town": town, "writer": "recordings"}, propagateTags=True)
        ids[town] = answer["jobId"]
        print(f"{town}: job {answer['jobId']}")
    return ids


def wait(batch, ids: dict[str, str], deadline: float, every: float = 60, clock=time.monotonic,
         sleep=time.sleep) -> dict[str, dict]:
    """Each town's job as Batch last described it, once every one has ended or the deadline passes."""
    jobs: dict[str, dict] = {}
    town_of = {job: town for town, job in ids.items()}
    while True:
        open_ids = [job for job in ids.values() if jobs.get(town_of[job], {}).get("status") not in DONE]
        for i in range(0, len(open_ids), DESCRIBE_AT_ONCE):
            for job in batch.describe_jobs(jobs=open_ids[i:i + DESCRIBE_AT_ONCE])["jobs"]:
                jobs[town_of[job["jobId"]]] = job
        if all(jobs.get(town, {}).get("status") in DONE for town in ids) or clock() >= deadline:
            return jobs
        sleep(every)


def transcribed(towns: list[str], started: datetime, read_status) -> list[str]:
    """The towns whose recordings_status.json, written since started, lists a recording transcribed."""
    new = []
    for town in towns:
        status = read_status(town)
        if status and status.get("transcribed") and datetime.fromisoformat(status["updated_at"]) >= started:
            new.append(town)
    return new


def bucket_status(network: Path):
    """A function reading a town's recordings_status.json from the town data bucket, as its job pushed it."""
    from pipeline import town_data
    from pipeline.config import read_config

    def read(town: str) -> dict | None:
        config = read_config(next((network / "towns" / town / "config").glob("*.toml")), network)
        store = town_data.Store(config)
        body = store.get(store.key("data", *town_data.RECORDINGS_FILES[1].split("/")))
        return json.loads(body) if body else None
    return read


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--towns", required=True, help="town folders, comma-separated")
    parser.add_argument("--commit", required=True, help="the commit the jobs check out")
    parser.add_argument("--hours", type=float, default=4.0)
    parser.add_argument("--find-only", action="store_true")
    parser.add_argument("--again", action="append", default=[], metavar="TOWN:ID")
    parser.add_argument("--redo", action="append", default=[], metavar="TOWN:ID")
    parser.add_argument("--wait-hours", type=float, default=5.0, help="how long to wait for the jobs to end")
    args = parser.parse_args()
    towns = [t for t in args.towns.split(",") if t]
    started = datetime.now(timezone.utc)

    import boto3
    batch = boto3.client("batch")
    ids = submit(batch, towns, args.commit, args.hours, args.find_only, args.again, args.redo,
                 os.environ["RECORDINGS_QUEUE"], os.environ["RECORDINGS_JOB_DEFINITION"], started)
    jobs = wait(batch, ids, time.monotonic() + args.wait_hours * 3600)

    failed = []
    for town in towns:
        job = jobs.get(town, {})
        if job.get("status") != "SUCCEEDED":
            failed.append(town)
            print(f"::error::{town}: its recordings job {ids[town]} is {job.get('status', 'unknown')}"
                  f"{': ' + job['statusReason'] if job.get('statusReason') else ''}.")
    try:
        new = transcribed(towns, started, bucket_status(Path(os.environ["PUBLICK_NETWORK_DIR"])))
    except Exception as e:  # The bucket or a config: the towns' updates wait for their next daily run.
        print(f"::warning::The towns' recordings status couldn't be read: {e}")
        new = []
    print(f"Transcribed: {','.join(new) or 'none'}")
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a") as f:
            f.write(f"transcribed={','.join(new)}\n")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
