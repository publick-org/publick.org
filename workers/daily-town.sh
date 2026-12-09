#!/usr/bin/env bash
# One town's daily run (or a collect of its summaries, or a publish), by a worker on AWS Batch rather than by
# network.yml's towns job: for a town whose config says `[runs] daily = "aws"` and keeps its data in the town data
# bucket alone ([town_data] mode = "store"). network.yml's aws job puts an item a town on the daily queue
# (workers/daily_aws.py dispatch); the queue's feeder submits a job for it, whose command checks out this repository
# at the item's commit, this folder only, and runs this script in the engine's daily image, which holds the engine at
# /engine (its Dockerfile, FLAVOR=daily).
#
# The script checks out the town's config, the network's defaults and states at that commit; refuses to run when the
# image isn't the engine engine-version pins, or the town isn't set as above; then, as the town data's daily writer
# (the publish writer, for a publish): takes the town's lock, pulls its data, runs pipeline.network run as the towns
# job runs it, with the item's options, pushes, and lets the lock go. A run whose summaries went out as a batch puts
# a collect on the queue, due half an hour later, behind this item in the town's group; a collect not ready yet puts
# the next. The item is deleted once the run is pushed, whatever its result: a source that failed is the next day's
# to try again, as on GitHub. A run stopped (Batch's timeout, a Spot instance's two-minute notice) pushes what it
# finished and leaves the item, which comes back for the job's next attempt or, after its last, the queue's next
# receive. The vendors' turns are the engine's (PUBLICK_VENDOR_GATE), through workers/daily_aws.py gate.
#
# Given by the job: ITEM (workers/daily_aws.py), RECEIPT_HANDLE and QUEUE_URL (the feeder's), AWS_BATCH_JOB_ID
# (the same on each attempt, so an attempt retried after its instance was stopped takes back its own lock),
# TOWN_DATA_BUCKET, TOWN_DATA_REGION, DAILY_QUEUE_URL and VENDOR_SLOTS_TABLE; the keys the towns job gives a run come
# from the job's secrets.
set -euo pipefail

: "${ITEM:?}" "${RECEIPT_HANDLE:?}" "${QUEUE_URL:?}" "${AWS_BATCH_JOB_ID:?}" "${TOWN_DATA_BUCKET:?}"
# The run's own deadline, half an hour inside Batch's (infra's daily_job_timeout_seconds, 3 hours).
HOURS="${HOURS:-2.5}"

eval "$(python3 - <<'PY'
import json, os, re, shlex
item = json.loads(os.environ["ITEM"])
town, kind = item.get("town", ""), item.get("kind", "")
if not re.fullmatch(r"[a-z0-9-]+", town) or kind not in ("daily", "collect", "publish"):
    raise SystemExit(f"Not an item this script runs: {item!r}")
sources = item.get("sources") or ""
if not re.fullmatch(r"[a-z0-9,]*", sources):
    raise SystemExit(f"Not a list of sources: {sources!r}")
for share in ("allowance_share", "backlog_share"):
    if not re.fullmatch(r"[0-9.]*", str(item.get(share) or "")):
        raise SystemExit(f"Not a share: {item.get(share)!r}")
values = {"TOWN": town, "KIND": kind, "NETWORK_COMMIT": item.get("commit", ""), "SOURCES": sources,
          "FETCH": "1" if item.get("fetch") else "", "DEPLOY": "1" if item.get("deploy") else "",
          "SAMPLE": "1" if item.get("sample") else "", "FORCE": "1" if item.get("force") else "",
          "BATCH": "1" if item.get("batch") else "", "ALLOWANCE_SHARE": str(item.get("allowance_share") or ""),
          "BACKLOG_SHARE": str(item.get("backlog_share") or "")}
print("\n".join(f"{k}={shlex.quote(v)}" for k, v in values.items()))
PY
)"

root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[ "$(git -C "$root" rev-parse HEAD)" = "$NETWORK_COMMIT" ] || { echo "The checkout isn't at $NETWORK_COMMIT." >&2; exit 1; }
# Files people write once, at setup, stay in git (the engine's town_data.IN_GIT); the rest comes from the bucket.
git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /states/ /engine-version "/towns/$TOWN/config/" \
  "/towns/$TOWN/data/README.md" "/towns/$TOWN/data/static/"
[ -d "$root/towns/$TOWN/config" ] || { echo "No town folder towns/$TOWN at $NETWORK_COMMIT." >&2; exit 1; }

aws_py() { python3 "$root/workers/daily_aws.py" "$@"; }

pinned=$(cat "$root/engine-version")
if [ "$pinned" != "${PUBLICK_ENGINE_VERSION:-}" ] || [ "${PUBLICK_IMAGE_FLAVOR:-}" != daily ]; then
  echo "The image is engine ${PUBLICK_ENGINE_VERSION:-unknown} (${PUBLICK_IMAGE_FLAVOR:-no flavor}); engine-version pins $pinned, daily. Not run." >&2
  exit 1
fi

export PUBLICK_TOWN_DIR="$root/towns/$TOWN" PUBLICK_NETWORK_DIR="$root" AWS_DEFAULT_REGION="${TOWN_DATA_REGION:-${AWS_DEFAULT_REGION:-}}"
cd /engine

if ! python - <<'PY'
import sys
from pipeline import town_data
from pipeline.config import DEFAULT_TOWN, load_config
config = load_config(DEFAULT_TOWN)
on = (config.get("runs") or {}).get("daily", "github")
kept = town_data.mode(config)
if on != "aws" or kept != "store":
    sys.exit(f"{DEFAULT_TOWN}: [runs] daily is {on!r} and [town_data] mode is {kept or 'git'!r}; a worker runs "
             f"only a town set to \"aws\" and \"store\". Not run.")
PY
then
  # Set back to GitHub since it was sent: the towns job runs it now. Nothing to do here.
  aws_py finish
  exit 0
fi

# The item stays hidden while the run goes on.
aws_py keep &
keeper=$!

writer=daily; [ "$KIND" = publish ] && writer=publish
data="$PUBLICK_TOWN_DIR/data"
town_data() {
  python -m pipeline.town_data "$1" --data "$data" --writer "$writer" --run "$AWS_BATCH_JOB_ID" "${@:2}"
}
if ! out=$(town_data lock --hours "$(python3 -c "print($HOURS + 1)")" 2>&1); then
  echo "$out"
  kill "$keeper" 2>/dev/null || true
  # A run of this town's on GitHub (a town just set to "aws", whose last GitHub run is still going), or by hand,
  # has it: that run does the work.
  if grep -q "lock is held by run" <<<"$out"; then
    echo "Another run holds $TOWN's $writer data; not run."
    aws_py finish
    exit 0
  fi
  exit 1
fi
echo "$out"
trap 'kill "$keeper" 2>/dev/null || true; town_data unlock || echo "The town data lock was not let go; it runs out at its time."' EXIT
town_data pull

# The run as the towns job gives it (network.yml), with the vendors' turns taken through the gate.
export PUBLICK_VENDOR_GATE="python3 $root/workers/daily_aws.py gate"
if [ -n "$ALLOWANCE_SHARE" ]; then
  export PUBLICK_SUMMARY_ALLOWANCE_SHARE="$ALLOWANCE_SHARE" PUBLICK_SUMMARY_BACKLOG_SHARE="$BACKLOG_SHARE" \
    PUBLICK_SUMMARY_ALLOWANCE=0 PUBLICK_SUMMARY_BACKLOG_ALLOWANCE=0
fi
[ -n "$BATCH" ] && export PUBLICK_SUMMARY_BATCH=1
args=(--root "$root" --towns "$TOWN" --reports /tmp/reports)
[ -n "$DEPLOY" ] && args+=(--deploy)
case "$KIND" in
  daily)
    [ -n "$FETCH" ] && args+=(--fetch)
    [ -n "$SOURCES" ] && [ "$SOURCES" != all ] && args+=(--sources "$SOURCES")
    [ -n "$FORCE" ] && args+=(--force)
    [ -n "$SAMPLE" ] && args+=(--sample-checks)
    ;;
  collect) args+=(--collect --ready --sample-checks) ;;
  publish) [ -n "$SAMPLE" ] && args+=(--sample-checks) ;;
esac

# In the background, so a signal reaches this script at once (bash runs a trap only between commands): it stops
# the run, which keeps what it finished, and pushes that, within the time Batch gives before it kills the job. The
# item stays: the job's next attempt, or the queue, runs it again.
python -m pipeline.network run "${args[@]}" &
run=$!
stopped() {
  echo "$1: saving what the run finished."
  kill -TERM "$run" 2>/dev/null || true
  wait "$run" || true
  town_data push || true
  exit "$2"
}
trap 'stopped Stopped 143' TERM
trap 'stopped "Out of time" 124' USR1
(sleep "$(python3 -c "print(int($HOURS * 3600))")" && kill -USR1 $$) &
timer=$!
status=0
wait "$run" || status=$?
trap - TERM USR1
kill "$timer" 2>/dev/null || true
town_data push

# Summaries sent as a batch are collected once it's due: a collect, behind this item in the town's group.
if [ "$KIND" != publish ] && [ -n "$BATCH" ] && [ -f "$data/summary-batch.json" ]; then
  aws_py follow || status=1
fi
aws_py finish
exit "$status"
