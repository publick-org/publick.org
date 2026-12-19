#!/usr/bin/env bash
# One town's document archive, by a worker on AWS Batch rather than by archive.yml's matrix: for a town whose config
# says `[runs] archive = "aws"` and keeps its data in the town data bucket alone ([town_data] mode = "store").
# archive.yml's aws job puts an item a town on the archive queue (workers/archive_aws.py dispatch); the queue's feeder
# submits a job for it in the slots the daily runs leave (and stops it when they need them), whose command checks out
# this repository at the item's commit (refused unless it's on main), this folder only, and runs this script in the
# engine's daily image, which holds the engine at /engine with Tesseract and pdftoppm.
#
# The script checks out the town's config and the network's defaults at that commit; when the image isn't the engine
# engine-version pins there (engine-version moved while the item waited), runs at main's commit instead if that pins
# the image's engine, else gives the item up (a town with no site of its own runs at main's commit whenever that pins
# the image's engine, below). It refuses a town not set as above, at the item's commit or at main's:
# a town set back to "github" while its item waited is archived by archive.yml's matrix, and two runs at once would
# each write the year's manifest. Then it pulls the town's data from the bucket with no lock, as archive.yml's jobs
# read it (it writes none of it), and runs pipeline.document_archive with the vendor gate (PUBLICK_VENDOR_GATE, a
# limited vendor's turn held while the run reads it, and renewed by the keeper), until HOURS after the job started. The archive saves its manifests as it goes, so a run stopped partway keeps what it
# saved.
#
# The item is deleted (daily_aws.py finish) once the run is over, whatever its result: what's left is the town's next
# item's (an archive-only town still backfilling sends it at once: archive_only_aws.py again). A run stopped by a signal
# before its hours were up (a Spot instance's two-minute notice, or the feeder stopping it for the daily runs) leaves
# its item, held for three hours, for the job's next attempt or, after the feeder's stop, the item's next receive; one
# stopped after them (Batch's timeout) finishes it. After a signal the ECS agent no longer serves the role's
# credentials, so the hold or finish uses the ones saved while it did (workers/role_credentials.py).
#
# A town with no site of its own (an item with its state and geoid, workers/archive_only_aws.py) has no folder: its run's
# folder is made from the coverage bucket (archive_only_aws.py prepare: its config, an empty meetings store, its entry
# in its state's list and its last check), with no town data pulled, and its run checks its sources' first documents
# (pipeline.document_archive --archive-only), the check saved back once the run is over (archive_only_aws.py finish).
# A town no longer on its state's list, or that has no config, isn't run; its item is over. Its items are of kind
# archive-only, or archive-portal where its state's meetings portal is read (their own queue), and run alike; one of kind
# archive-fresh (sent by its state's watch, with relist_now) runs the same way, reading its listing again at once
# (document_archive --relist-now). A state's watch item (archive-fresh, "watch": true, no geoid) runs no archive: the
# watch (archive_only_aws.py watch), at main's commit where that pins the same engine, and run even where the image
# isn't the engine its commit pins (it reads the engine's portal watch only, and an engine without one is a state with
# no portal), so its chain of items goes on; then its item is over.
#
# Given by the job: ITEM (workers/archive_aws.py, or workers/archive_only_aws.py), RECEIPT_HANDLE and QUEUE_URL (the
# feeder's), AWS_BATCH_JOB_ID, TOWN_DATA_BUCKET, TOWN_DATA_REGION, DAILY_TABLE, HOURS (the run's own deadline from the
# job's start, inside Batch's timeout), STORAGE_CREDENTIALS (the documents bucket, with the job's role), and
# COVERAGE_BUCKET (for a town with no site of its own).
set -euo pipefail

: "${ITEM:?}" "${RECEIPT_HANDLE:?}" "${QUEUE_URL:?}" "${AWS_BATCH_JOB_ID:?}" "${TOWN_DATA_BUCKET:?}"
HOURS="${HOURS:-1.25}"
# The job's start, kept across the exec below, so every deadline counts from it, as Batch's timeout does.
export ARCHIVE_JOB_STARTED="${ARCHIVE_JOB_STARTED:-$(date +%s)}"
export AWS_DEFAULT_REGION="${TOWN_DATA_REGION:-${AWS_DEFAULT_REGION:-}}"

root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
aws_py() { python3 "$root/workers/daily_aws.py" "$@"; }
# The role's credentials saved for after a signal (below); saved runs a command with them, while they last.
creds="" creds_dir="" creds_keeper="" keeper="" run=""
saved() {
  [ -n "$creds" ] && python3 "$root/workers/role_credentials.py" fresh "$creds" && AWS_SHARED_CREDENTIALS_FILE="$creds" "$@"
}
# The item is over: deleted, with the town's queued mark, and the job ends with this status. After a whole run of an
# archive-only town (again set), its next item is sent once this one is done, where it's still backfilling
# or its listing has more to read or waits for a vendor's turn (archive_only_aws.py again).
again=""
give_up() {
  echo "$1" >&2
  if aws_py finish || saved aws_py finish; then
    if [ -n "$again" ]; then
      python3 "$root/workers/archive_only_aws.py" again --out "$work" ||
        echo "$FOLDER: its next item couldn't be sent; its state's next coverage job sends it." >&2
    fi
  else
    echo "The item couldn't be finished; the queue gives it again." >&2
  fi
  exit "${2:-1}"
}
# Held for the job's next attempt (a Spot instance taken back).
hold() {
  aws_py hold || saved aws_py hold || echo "The item couldn't be held for the next attempt; the queue gives it again." >&2
}
trap 'kill ${keeper:+"$keeper"} ${creds_keeper:+"$creds_keeper"} 2>/dev/null || true
[ -z "$creds_dir" ] || rm -rf "$creds_dir"' EXIT
# A signal before the run starts: nothing done yet, held for the next attempt.
trap 'echo "Stopped before the run." >&2; hold; exit 143' TERM

if ! [[ "$HOURS" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
  give_up "HOURS is a number of hours, not: $HOURS"
fi
# Seconds left of the job's HOURS.
left() { python3 -c "import time; print(int($ARCHIVE_JOB_STARTED + $HOURS * 3600 - time.time()))"; }

if ! fields=$(python3 - <<'PY'
import json, os, re, shlex
item = json.loads(os.environ["ITEM"])
town, kind, commit = item.get("town", ""), item.get("kind", ""), item.get("commit", "")
archive_only = kind in ("archive-only", "archive-portal", "archive-fresh")
watch = item.get("watch") is True
if (not re.fullmatch(r"[a-z0-9-]+", town)
        or kind not in ("archive", "archive-only", "archive-portal", "archive-fresh")
        or (watch and kind != "archive-fresh") or (archive_only and not watch) != ("geoid" in item)
        or not re.fullmatch(r"[0-9a-f]{40}", commit)):
    raise SystemExit(f"Not an item this script runs: {item!r}")
print(f"FOLDER={shlex.quote(town)}\nNETWORK_COMMIT={shlex.quote(commit)}\nARCHIVE_ONLY={'yes' if archive_only else ''}")
print(f"WATCH={'yes' if watch else ''}\nRELIST_NOW={'yes' if item.get('relist_now') is True else ''}")
PY
); then
  give_up "The item can't be read."
fi
eval "$fields"

# Given again with a handle that had gone stale (its job's attempt outlived the item's hiding): already run.
set +e
aws_py ran
seen=$?
set -e
[ "$seen" = 4 ] && give_up "Already run; finished again with this handle." 0

[ "$(git -C "$root" rev-parse HEAD)" = "$NETWORK_COMMIT" ] || give_up "The checkout isn't at $NETWORK_COMMIT."
# The town's config and the network's defaults; the data itself comes from the bucket, but files people write once, at
# setup, stay in git (the engine's town_data.IN_GIT).
if [ -n "$ARCHIVE_ONLY" ]; then
  # No folder: the network's defaults, and every state's municipalities, which its run's check reads.
  git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /engine-version "/states/*/municipalities.csv"
else
git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /engine-version "/towns/$FOLDER/config/" \
  "/towns/$FOLDER/data/README.md" "/towns/$FOLDER/data/static/"
[ -d "$root/towns/$FOLDER/config" ] || give_up "No town folder towns/$FOLDER at $NETWORK_COMMIT."
fi

# main's latest commit: where the town is set now, and the commit to run at if engine-version moved.
# A fetch or read that fails leaves the item, unfinished, for the queue to give again.
git -C "$root" fetch -q --filter=tree:0 --depth=1 origin main || { echo "main couldn't be fetched." >&2; exit 1; }
head=$(git -C "$root" rev-parse FETCH_HEAD)
if [ -z "$ARCHIVE_ONLY" ]; then
set +e
# Read as the image's engine reads it (on its PYTHONPATH): the town's config merged over main's defaults/.
python3 - "$root" "$FOLDER" "$head" <<'PY'
import subprocess, sys
from pathlib import Path
root, folder, head = sys.argv[1:]
sys.path.insert(0, f"{root}/workers")
import town_config
try:
    config = town_config.config_at(Path(root), head, folder)
except subprocess.CalledProcessError as e:
    print(f"git {e.cmd[3]} failed: {(e.stderr or '').strip()}", file=sys.stderr)
    sys.exit(3)
except FileNotFoundError:
    config = {}
except SystemExit as e:
    # A config the image's engine refuses (a setting a newer engine reads, main's engine-version moved): not read,
    # so the item stays for the queue, rather than finished as if main had moved the town.
    print(f"main's config for {folder} can't be read by this engine: {e}", file=sys.stderr)
    sys.exit(3)
if town_config.runs_on(config, "archive")[0] != "aws":
    sys.exit(f"{folder}: main's config doesn't set [runs] archive = \"aws\" with [town_data] mode = \"store\".")
PY
set_now=$?
set -e
[ "$set_now" = 3 ] && { echo "main's config for $FOLDER couldn't be read." >&2; exit 1; }
[ "$set_now" = 0 ] || give_up "Not run: archive.yml archives the town now." 0
fi

pinned=$(cat "$root/engine-version")
if [ "$pinned" != "${PUBLICK_ENGINE_VERSION:-}" ]; then
  # engine-version moved while the item waited, and the image with it: the item runs at main's
  # commit, which pins the image's engine, in the same job (its item, handle and queued mark are the same: the commit
  # isn't part of its keys). The archive writes nothing a commit holds, so nothing else follows the item.
  if [ -n "${PUBLICK_ENGINE_VERSION:-}" ] && [ "$head" != "$NETWORK_COMMIT" ] &&
    [ "$(git -C "$root" show "$head:engine-version")" = "$PUBLICK_ENGINE_VERSION" ] &&
    moved=$(HEAD_COMMIT="$head" python3 -c 'import json, os; i = json.loads(os.environ["ITEM"]); i["commit"] = os.environ["HEAD_COMMIT"]; print(json.dumps(i, sort_keys=True))') &&
    git -C "$root" checkout -q "$head"; then
    echo "The image is engine $PUBLICK_ENGINE_VERSION; $NETWORK_COMMIT pins $pinned. Run at $head, main's, which pins the image's." >&2
    ARCHIVE_ONLY_MOVED=yes ITEM=$moved exec bash "$root/workers/archive-town.sh"
  fi
  if [ -z "$WATCH" ]; then
    give_up "The image is engine ${PUBLICK_ENGINE_VERSION:-unknown}; engine-version pins $pinned. Not run; the town's next item runs it."
  fi
  echo "The image is engine ${PUBLICK_ENGINE_VERSION:-unknown}; engine-version pins $pinned. The watch runs all the same." >&2
fi
# A town with no site of its own has no folder its commit must match, and its items send themselves again for days
# (archive_only_aws.py again): it runs at main's commit wherever that pins the same engine, so a change to the workers
# or the vendor limits reaches it the day it's merged, not when its state's next coverage job sends it. Its next item
# carries main's commit. Once: a run that's moved (here or above) doesn't move again.
if [ -n "$ARCHIVE_ONLY" ] && [ -z "${ARCHIVE_ONLY_MOVED:-}" ] && [ "$head" != "$NETWORK_COMMIT" ] &&
  [ "$(git -C "$root" show "$head:engine-version" 2>/dev/null)" = "$pinned" ] &&
  moved=$(HEAD_COMMIT="$head" python3 -c 'import json, os; i = json.loads(os.environ["ITEM"]); i["commit"] = os.environ["HEAD_COMMIT"]; print(json.dumps(i, sort_keys=True))'); then
  # A checkout that fails partway can leave the tree part main's: the item is left, unfinished, for the queue.
  git -C "$root" checkout -q "$head" || { echo "main's commit $head couldn't be checked out." >&2; exit 1; }
  echo "$NETWORK_COMMIT isn't main's; run at $head, main's, which pins the same engine ($pinned)." >&2
  ARCHIVE_ONLY_MOVED=yes ITEM=$moved exec bash "$root/workers/archive-town.sh"
fi

if [ -n "$WATCH" ]; then
  [ -n "${COVERAGE_BUCKET:-}" ] || give_up "$FOLDER: no COVERAGE_BUCKET for a state's watch."
  work=$(mktemp -d)
  set +e
  # In the background, waited for, so a signal reaches the trap while it reads the state's portal; the trap stops it
  # before the item is held, so it doesn't go on beside the item's next attempt.
  python3 "$root/workers/archive_only_aws.py" watch --out "$work" --root "$root" &
  watcher=$!
  trap 'echo "Stopped before the run." >&2; kill "$watcher" 2>/dev/null; wait "$watcher" 2>/dev/null; hold; exit 143' TERM
  wait "$watcher"
  watched=$?
  set -e
  give_up "$FOLDER: watch over." "$watched"
fi

archive_args=()
if [ -n "$ARCHIVE_ONLY" ]; then
  [ -n "${COVERAGE_BUCKET:-}" ] || give_up "$FOLDER: no COVERAGE_BUCKET for a town with no site of its own."
  work=$(mktemp -d)
  set +e
  # In the background, waited for, so a signal (a Spot instance taken back) reaches the trap above while it reads the
  # town's website.
  python3 "$root/workers/archive_only_aws.py" prepare --out "$work" --root "$root" > "$work/prepared" &
  wait $!
  ready=$?
  prepared=$(cat "$work/prepared")
  set -e
  if [ "$ready" = 3 ] || [ "$ready" = 4 ]; then
    give_up "$FOLDER: not run (no config, or not on its state's list)." 0
  fi
  if [ "$ready" = 5 ]; then
    give_up "$FOLDER: not run (moved to the archive-portal queue, where its item is queued or running)." 0
  fi
  [ "$ready" = 0 ] || give_up "$FOLDER: its run's folder couldn't be made."
  slug=$(sed -n 's/^SLUG=\([a-z0-9-]*\)$/\1/p' <<<"$prepared")
  [ -n "$slug" ] || give_up "$FOLDER: no slug for its run."
  export PUBLICK_TOWN_DIR="$work/towns/$slug" PUBLICK_NETWORK_DIR="$root"
  archive_args=(--archive-only "$work/entry.json" --verify "$work/verify.json" --municipalities
    "$root"/states/*/municipalities.csv)
  # The run's summary, for when the town's next run is due (archive_only_aws.py finish), where the engine writes one.
  # And for an item that asks (a fresh item from its state's watch, or a caught-up town's), its listing read again at
  # once, where the engine can.
  usage=$(cd /engine && python -m pipeline.document_archive --help)
  if grep -q -- --summary <<<"$usage"; then
    archive_args+=(--summary "$work/summary.json")
  fi
  if [ -n "$RELIST_NOW" ] && grep -q -- --relist-now <<<"$usage"; then
    archive_args+=(--relist-now)
  fi
else
  export PUBLICK_TOWN_DIR="$root/towns/$FOLDER" PUBLICK_NETWORK_DIR="$root"
fi
TOWN_SLUG=$(basename "$PUBLICK_TOWN_DIR"/config/*.toml .toml)
export TOWN="$TOWN_SLUG"
cd /engine

if [ -z "$ARCHIVE_ONLY" ] && ! python - <<'PY'
import sys
from pipeline import town_data
from pipeline.config import DEFAULT_TOWN, load_config
config = load_config(DEFAULT_TOWN)
on = (config.get("runs") or {}).get("archive", "github")
kept = town_data.mode(config)
if on != "aws" or kept != "store" or "document_archive" not in config:
    sys.exit(f"{DEFAULT_TOWN}: [runs] archive is {on!r}, [town_data] mode is {kept or 'git'!r}, and it has "
             f"{'a' if 'document_archive' in config else 'no'} [document_archive]; a worker archives only a town set "
             f"to \"aws\" and \"store\", with [document_archive]. Not run.")
PY
then
  give_up "Not run." 0
fi

# The role's credentials, saved now, while the ECS agent serves them, and kept current while the run goes on.
creds_dir=$(mktemp -d)
creds="$creds_dir/credentials"
python3 "$root/workers/role_credentials.py" save "$creds" || true
python3 "$root/workers/role_credentials.py" keep "$creds" &
creds_keeper=$!
# The item kept hidden while the run goes on, and the vendor turns the run holds renewed (daily_aws.py keep, by the
# job's AWS_BATCH_JOB_ID), as a daily job's are.
python3 "$root/workers/daily_aws.py" keep &
keeper=$!

# The town's data as it is now, with no lock, as archive.yml's jobs read it: pulled as the daily writer's reader, and
# never pushed. A town with no daily data yet (before its first fetch) is pulled as an empty folder.
data="$PUBLICK_TOWN_DIR/data"
# An archive-only town has no data: its folder's empty store is its run's.
[ -n "$ARCHIVE_ONLY" ] ||
  python -m pipeline.town_data pull --first --data "$data" --writer daily || give_up "$FOLDER's data couldn't be pulled."

# A vendor given a limit (workers/vendor-limits.json) is read holding its turn at the gate, as the daily runs read it:
# the engine takes the turn only while it reads that vendor, a slice of links at a time, and only at those vendors
# (--gate-vendors, archive_aws.py gated). It waits less for a turn than a daily step (VENDOR_GATE_WAIT), so a daily
# step waiting too is the likelier to get it. So no vendor is skipped here; archive.yml's GitHub jobs, which have no
# gate, still skip them (archive_aws.py skip).
export PUBLICK_VENDOR_GATE="python3 $root/workers/daily_aws.py gate" VENDOR_GATE_WAIT=20
gated=$(python3 "$root/workers/archive_aws.py" gated)
skip=""
seconds=$(left)
[ "$seconds" -ge 180 ] || give_up "$FOLDER: the job's hours were used up before the run." 0
hours=$(python3 -c "print(round($seconds / 3600, 2))")
echo "$FOLDER: archiving for $hours hours${skip:+, not asking $skip}."

# In its own process group (setsid), in the background, so a signal reaches this script at once (bash runs a trap only
# between commands) and the stop reaches the run's OCR too.
setsid -w python -m pipeline.document_archive --town "$TOWN_SLUG" --hours "$hours" --skip-vendors "$skip" \
  --gate-vendors "$gated" "${archive_args[@]}" &
run=$!
end_run() {
  kill -TERM -- "-$run" 2>/dev/null || kill -TERM "$run" 2>/dev/null || true
  wait "$run" || true
  kill "$keeper" 2>/dev/null || true
  # Credentials may be gone after a signal: the item's hold or finish comes first, whatever this does.
  save_check || true
}
# An archive-only town's check, as the run left it, saved (archive_only_aws.py finish: only a whole check of its own).
save_check() {
  [ -z "$ARCHIVE_ONLY" ] && return 0
  python3 "$root/workers/archive_only_aws.py" finish --out "$work" ||
    saved python3 "$root/workers/archive_only_aws.py" finish --out "$work" ||
    { echo "$FOLDER: its check couldn't be saved." >&2; return 1; }
}
stopped() {
  # From here on with the role's saved credentials, while they last: the ECS agent no longer serves them.
  kill "$creds_keeper" 2>/dev/null || true
  if python3 "$root/workers/role_credentials.py" fresh "$creds"; then
    export AWS_SHARED_CREDENTIALS_FILE="$creds"
  fi
  end_run
  # Batch's timeout, or a signal after the run's hours: the run's work is over. Before them (a Spot instance taken
  # back, or the feeder stopping it for the daily runs): held for the job's next attempt or the item's next receive.
  if [ "$(left)" -le 0 ]; then
    give_up "Stopped after the run's hours: what it saved is kept; the rest is the town's next item's." 143
  fi
  echo "Stopped: what the run saved is kept; the item is held, and its next attempt or receive runs the town again." >&2
  hold
  exit 143
}
out_of_time() {
  end_run
  give_up "Out of time: the run went ten minutes past its hours; what it saved is kept." 124
}
trap stopped TERM
trap out_of_time USR1
# The run's own deadline: document_archive starts no download after its hours, and the document being read then takes
# its retries and OCR; this stops one that runs over by more than ten minutes, five before Batch's timeout.
(sleep "$(( $(left) + 600 ))" && kill -USR1 $$) &
timer=$!
status=0
wait "$run" || status=$?
trap - TERM USR1
kill "$timer" 2>/dev/null || true
[ "$status" = 0 ] || echo "$FOLDER: the archive run failed ($status)." >&2
# An archive-only town's check of its sources, saved for the coverage job, and for the next run to go on from.
save_check || status=1
[ -z "$ARCHIVE_ONLY" ] || [ "$status" != 0 ] || again=yes
give_up "$FOLDER: archive run over." "$status"
