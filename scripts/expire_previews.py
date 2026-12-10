"""Take down the previews of towns' sites that are older than a week.

The Preview workflow (.github/workflows/preview.yml) publishes a preview of a
town's site at preview-<town>.publick.org, in the sites bucket beside the
towns' own sites. Nothing else removes one, so this does, once a day: a
preview last published more than DAYS days ago stops being served, and its
manifests are deleted. Its files are deleted by the daily prune, like any
build's no site uses (the engine's pipeline/deploy.py).

A site is deleted only when both are true:

- its address is preview-<name>.publick.org;
- its live build's robots.txt (its newest build's, when a deletion was cut
  short and left no live one) is the one a preview is built with (the
  engine's build_site --preview), which no town's own site has.

So a town whose own address began with "preview-" would be left alone, and so
is anything under sites/ this doesn't recognize: only a site's own manifests
(current.json, builds/<build>.json) are ever deleted. It lists the bucket by
the "sites/preview-" prefix, a folder at a time: its work grows with the
previews and their builds, not the towns or the previews' files.

Each site is listed again just before it is judged, and its manifest's date
is read again with the manifest, so one published again while this runs is
kept. A publish that lands in the moment between that and the deletion is
found right after it, and its build made live again. One site's failure (a manifest that can't be read, a
deletion refused) doesn't stop the others: each is reported as it happens,
and the run fails at the end if any did.

The bucket is Cloudflare R2's (SITES_ENDPOINT) or Amazon S3's (SITES_REGION,
with a role's SITES_SESSION_TOKEN beside its keys, as the second sites bucket
has it). --hosts only lists the previews in the bucket, one address a line, for
the Preview workflow to prune each one in the second sites bucket, where a
preview's files are kept under its own folder (the engine's SITES_BLOBS=site).

--check-site DIR is for the Preview workflow, before it publishes: it fails
unless DIR was built as a preview, by the same test, so that nothing is
published at a preview's address that this would later refuse to take down.

    SITES_ENDPOINT=... SITES_BUCKET=... SITES_ACCESS_KEY_ID=... SITES_SECRET_ACCESS_KEY=... \\
        python scripts/expire_previews.py [--days 7] [--dry-run]
    SITES_REGION=... SITES_BUCKET=... SITES_ACCESS_KEY_ID=... SITES_SECRET_ACCESS_KEY=... SITES_SESSION_TOKEN=... \\
        python scripts/expire_previews.py [--hosts]
    python scripts/expire_previews.py --check-site _site
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

DAYS = 7
PREFIX = "sites/preview-"
PREVIEW_HOST = re.compile(r"preview-[a-z0-9]([a-z0-9-]*[a-z0-9])?\.publick\.org")
# A site's own manifests, the only objects this deletes.
MANIFEST = re.compile(r"sites/[^/]+/(current\.json|builds/[^/]+\.json)")
# A preview's robots.txt, by its content: files are stored under the SHA-256 of what they hold.
PREVIEW_ROBOTS = hashlib.sha256(b"User-agent: *\nDisallow: /\n").hexdigest()


def list_objects(client, bucket: str, prefix: str) -> list[dict]:
    return [o for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix)
            for o in page.get("Contents", [])]


def list_folder(client, bucket: str, prefix: str) -> tuple[list[dict], list[str]]:
    """The objects directly under prefix, and the folders under it: one listing entry a folder, however many
    files it holds."""
    objects, folders = [], []
    for page in client.get_paginator("list_objects_v2").paginate(Bucket=bucket, Prefix=prefix, Delimiter="/"):
        objects += page.get("Contents", [])
        folders += [p["Prefix"] for p in page.get("CommonPrefixes", [])]
    return objects, folders


def site_hosts(client, bucket: str) -> list[str]:
    """The addresses of the sites under the "sites/preview-" prefix, from their folders alone."""
    return sorted(f[len("sites/"):-1] for f in list_folder(client, bucket, PREFIX)[1])


def preview_hosts(client, bucket: str) -> list[str]:
    """The addresses of the previews in the bucket."""
    return [h for h in site_hosts(client, bucket) if PREVIEW_HOST.fullmatch(h)]


def list_manifests(client, bucket: str, host: str) -> tuple[list[dict], list[str]]:
    """A site's manifests (current.json, builds/<build>.json), and the keys and folders beside them, which this
    never deletes: listed without the files under them (a bucket that keeps each site's files under its own
    blobs/ folder, the engine's SITES_BLOBS=site), so the work grows with its builds, not its files."""
    top, folders = list_folder(client, bucket, f"sites/{host}/")
    builds = f"sites/{host}/builds/"
    objects = top + (list_objects(client, bucket, builds) if builds in folders else [])
    manifests = [o for o in objects if MANIFEST.fullmatch(o["Key"])]
    others = [o["Key"] for o in objects if not MANIFEST.fullmatch(o["Key"])] + [f for f in folders if f != builds]
    return manifests, others


def built_as_preview(manifest) -> bool:
    """Whether a build's manifest lists a preview's robots.txt. Anything that isn't a manifest isn't one."""
    files = manifest.get("files") if isinstance(manifest, dict) else None
    robots = files.get("robots.txt") if isinstance(files, dict) else None
    return isinstance(robots, dict) and robots.get("blob") == PREVIEW_ROBOTS


def expire_site(client, bucket: str, host: str, days: int, now: datetime, dry_run: bool = False) -> tuple[str, str]:
    """Judge one preview, from a listing made now, and delete it if it's due. Returns "deleted", "kept" or
    "skipped", and why. Raises when a manifest can't be read or a deletion fails."""
    manifests, others = list_manifests(client, bucket, host)
    left = f"; {', '.join(o[len(f'sites/{host}/'):] for o in others)} under it left alone" if others else ""
    if not manifests:
        # Taken down already, in a bucket that keeps each site's files under its own folder: the prune deletes them.
        if others == [f"sites/{host}/blobs/"]:
            return "kept", "taken down; its files are left for the prune"
        return "skipped", "no builds" + left
    newest = max(manifests, key=lambda o: o["LastModified"])
    if now - newest["LastModified"] <= timedelta(days=days):
        return "kept", f"last published {newest['LastModified']:%Y-%m-%d}"
    # The live build says what the site is; with none (a deletion cut short), its newest build does.
    live = next((o for o in manifests if o["Key"] == f"sites/{host}/current.json"), None)
    judged = live or newest
    response = client.get_object(Bucket=bucket, Key=judged["Key"])
    # Published again since the listing: the manifest read is a new one.
    if now - response["LastModified"] <= timedelta(days=days):
        return "kept", "published again just now"
    if not built_as_preview(json.loads(response["Body"].read())):
        return "skipped", "its robots.txt isn't a preview's"
    if not dry_run:
        # The live manifest first, so the preview stops being served even if a later deletion fails; the next
        # run finishes one cut short.
        if live:
            client.delete_object(Bucket=bucket, Key=live["Key"])
        rest = [o["Key"] for o in manifests if o is not live]
        for i in range(0, len(rest), 1000):
            response = client.delete_objects(Bucket=bucket, Delete={
                "Objects": [{"Key": k} for k in rest[i:i + 1000]], "Quiet": True})
            if response.get("Errors"):
                raise RuntimeError(f"{len(response['Errors'])} deletions failed, e.g. {response['Errors'][0].get('Key')}")
        # A publish that landed between the read above and the deletion: its build's manifest, written before its
        # live one, is still here. Make it live again, as a rollback to it would.
        after = list_manifests(client, bucket, host)[0]
        fresh = [o for o in after if now - o["LastModified"] <= timedelta(days=days)]
        if fresh:
            current = f"sites/{host}/current.json"
            if not any(o["Key"] == current for o in after):
                build = max(fresh, key=lambda o: o["LastModified"])
                client.copy_object(Bucket=bucket, Key=current, CopySource={"Bucket": bucket, "Key": build["Key"]})
            return "kept", "published again while its old builds were deleted; its new build is live"
    return "deleted", f"last published {newest['LastModified']:%Y-%m-%d}" + left


def expire(client, bucket: str, days: int = DAYS, now: datetime | None = None, dry_run: bool = False,
           say=print) -> dict:
    """Delete each preview last published more than `days` days ago, saying what happens to each as it
    happens. Returns the addresses deleted, kept, skipped (with why), and failed (with the error)."""
    now = now or datetime.now(timezone.utc)
    hosts = site_hosts(client, bucket)
    result: dict = {"deleted": [], "kept": [], "skipped": {}, "failed": {}}
    for host in hosts:
        if not PREVIEW_HOST.fullmatch(host):
            outcome, why = "skipped", "not a preview's address"
        else:
            try:
                outcome, why = expire_site(client, bucket, host, days, now, dry_run)
            except Exception as e:  # noqa: BLE001 (one site's failure, whatever it is, doesn't stop the others)
                outcome, why = "failed", f"{type(e).__name__}: {e}"
        if outcome == "deleted":
            result["deleted"].append(host)
            say(f"{'Would delete' if dry_run else 'Deleted'} {host} ({why}).")
        elif outcome == "kept":
            result["kept"].append(host)
            say(f"Kept {host} ({why}).")
        elif outcome == "skipped":
            result["skipped"][host] = why
            say(f"::warning::Left sites/{host}/ alone: {why}.")
        else:
            result["failed"][host] = why
            say(f"::error::sites/{host}/: {why}")
    return result


def check_site(site_dir: Path) -> bool:
    """Whether a built site is a preview, by the test expire() uses: its robots.txt."""
    robots = site_dir / "robots.txt"
    return robots.is_file() and hashlib.sha256(robots.read_bytes()).hexdigest() == PREVIEW_ROBOTS


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--days", type=int, default=DAYS, help="how long a preview stays up after it's published")
    parser.add_argument("--dry-run", action="store_true", help="say what would be deleted, and delete nothing")
    parser.add_argument("--hosts", action="store_true", help="only list the previews' addresses, one a line; "
                        "deletes nothing")
    parser.add_argument("--check-site", type=Path, metavar="DIR", help="only check that the site built in DIR is a "
                        "preview, as this would recognize one; needs no keys")
    args = parser.parse_args()
    if args.check_site:
        if check_site(args.check_site):
            print(f"{args.check_site} was built as a preview.")
            return 0
        print(f"::error::{args.check_site} wasn't built as a preview (its robots.txt isn't a preview's): it isn't "
              "published at a preview's address, where nothing would take it down.")
        return 1
    if args.days < 1:
        parser.error("--days must be at least 1")
    import boto3
    endpoint, region = os.environ.get("SITES_ENDPOINT") or None, os.environ.get("SITES_REGION") or None
    if not endpoint and (not region or region == "auto"):
        parser.error("set SITES_ENDPOINT for Cloudflare R2, or SITES_REGION for Amazon S3")
    client = boto3.client("s3", endpoint_url=endpoint, region_name=region or "auto",
                          aws_access_key_id=os.environ["SITES_ACCESS_KEY_ID"],
                          aws_secret_access_key=os.environ["SITES_SECRET_ACCESS_KEY"],
                          aws_session_token=os.environ.get("SITES_SESSION_TOKEN") or None)
    if args.hosts:
        print("\n".join(preview_hosts(client, os.environ["SITES_BUCKET"])))
        return 0
    result = expire(client, os.environ["SITES_BUCKET"], days=args.days, dry_run=args.dry_run)
    if not any(result.values()):
        print("No previews.")
    return 1 if result["failed"] else 0


if __name__ == "__main__":
    sys.exit(main())
