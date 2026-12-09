#!/usr/bin/env bash
# One town's recordings, found and transcribed by a worker on AWS Batch rather than by recordings.yml's jobs: for
# a town whose config says `[runs] recordings = "aws"` and keeps its data in the town data bucket alone
# ([town_data] mode = "store"). recordings.yml's aws job submits a job a town; the job's command checks out this
# repository at the commit that run started from (NETWORK_COMMIT), this folder only, and runs this script in the
# engine's image, which holds the engine at /engine (its Dockerfile).
#
# The script checks out the town's config and the network's defaults at that commit; refuses to run when the image
# isn't the engine engine-version pins, or the town isn't set as above; then, as the recordings writer of the
# town's data (the engine's pipeline/town_data.py): takes the town's lock, pulls its data from the bucket, runs
# pipeline.fetch_recordings, pushes recordings.json and recordings_status.json, and lets the lock go. What a run
# finished is pushed even when it failed partway, or was stopped (SIGTERM: Batch's timeout, or its instance taken
# back), as recordings.yml commits it: pipeline.fetch_recordings saves recordings.json after each recording.
#
# A town keeps its data in the bucket before it's set to "aws" (its daily run made the recordings writer's manifest
# while the town was in "both"): a pull with no manifest fails rather than start the town's recordings from empty.
#
# Given by the job: TOWN (the town's folder), NETWORK_COMMIT, HOURS (the time it may spend; a recording that
# wouldn't fit waits), and, from a person through recordings.yml, FIND_ONLY ("true"), AGAIN and REDO
# (recording ids, comma-separated). AWS_BATCH_JOB_ID names the run, the same on each attempt, so an attempt
# retried after its instance was stopped takes back its own lock. TOWN_DATA_BUCKET and TOWN_DATA_REGION name the bucket, reached
# with the job's role; the documents bucket's and the private store's keys, and Gemini's and YouTube's, come
# from the job's secrets, as recordings.yml gives them.
set -euo pipefail

: "${TOWN:?TOWN names the town folder}" "${NETWORK_COMMIT:?}" "${AWS_BATCH_JOB_ID:?}" "${TOWN_DATA_BUCKET:?}"
HOURS="${HOURS:-4}"
if ! [[ "$TOWN" =~ ^[a-z0-9-]+$ ]]; then
  echo "TOWN is a town folder's name, not: $TOWN" >&2
  exit 2
fi
if ! [[ "$HOURS" =~ ^[0-9]+(\.[0-9]+)?$ ]]; then
  echo "HOURS is a number of hours, not: $HOURS" >&2
  exit 2
fi

root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
[ "$(git -C "$root" rev-parse HEAD)" = "$NETWORK_COMMIT" ] || { echo "The checkout isn't at $NETWORK_COMMIT." >&2; exit 1; }
# Files people write once, at setup, stay in git (the engine's town_data.IN_GIT); the rest comes from the bucket.
git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /engine-version "/towns/$TOWN/config/" \
  "/towns/$TOWN/data/README.md" "/towns/$TOWN/data/static/"
[ -d "$root/towns/$TOWN/config" ] || { echo "No town folder towns/$TOWN at $NETWORK_COMMIT." >&2; exit 1; }

pinned=$(cat "$root/engine-version")
if [ "$pinned" != "${PUBLICK_ENGINE_VERSION:-}" ]; then
  echo "The image is engine ${PUBLICK_ENGINE_VERSION:-unknown}; engine-version pins $pinned. Not run." >&2
  exit 1
fi

export PUBLICK_TOWN_DIR="$root/towns/$TOWN" PUBLICK_NETWORK_DIR="$root" AWS_DEFAULT_REGION="${TOWN_DATA_REGION:-${AWS_DEFAULT_REGION:-}}"
TOWN_SLUG=$(basename "$PUBLICK_TOWN_DIR"/config/*.toml .toml)
export TOWN="$TOWN_SLUG"
cd /engine

python - <<'PY'
import sys
from pipeline import town_data
from pipeline.config import DEFAULT_TOWN, load_config
config = load_config(DEFAULT_TOWN)
on = (config.get("runs") or {}).get("recordings", "github")
kept = town_data.mode(config)
if on != "aws" or kept != "store":
    sys.exit(f"{DEFAULT_TOWN}: [runs] recordings is {on!r} and [town_data] mode is {kept or 'git'!r}; a worker runs "
             f"only a town set to \"aws\" and \"store\". Not run.")
PY

data="$PUBLICK_TOWN_DIR/data"
town_data() {
  python -m pipeline.town_data "$1" --data "$data" --writer recordings --run "$AWS_BATCH_JOB_ID" "${@:2}"
}
# As long as the job may run, and a quarter hour: a lock left by a job that was killed runs out by itself.
town_data lock --hours "$(python3 -c "print($HOURS + 1.25)")"
trap 'town_data unlock || echo "The town data lock was not let go; it runs out at its time."' EXIT
town_data pull

sent=()
AGAIN="${AGAIN:-}" REDO="${REDO:-}"
for id in ${AGAIN//,/ }; do sent+=(--again "$id"); done
for id in ${REDO//,/ }; do sent+=(--redo "$id"); done
find_only=()
[ "${FIND_ONLY:-}" = true ] && find_only=(--find-only)

# In the background, so a SIGTERM reaches this script at once (bash runs a trap only between commands): it stops
# the run, which keeps what it finished, and pushes that, within the time Batch gives before it kills the job.
python -m pipeline.fetch_recordings --town "$TOWN_SLUG" --hours "$HOURS" "${find_only[@]}" "${sent[@]}" &
run=$!
stopped() {
  echo "Stopped: saving what the run finished."
  kill -TERM "$run" 2>/dev/null || true
  wait "$run" || true
  town_data push || true
  exit 143
}
trap stopped TERM
status=0
wait "$run" || status=$?
trap - TERM
town_data push
exit "$status"
