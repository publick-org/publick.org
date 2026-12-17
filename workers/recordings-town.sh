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
# finished is pushed even when it failed partway, or was stopped, as recordings.yml commits it:
# pipeline.fetch_recordings saves recordings.json after each recording. The script stops the run itself at HOURS
# and a half, half an hour before Batch's timeout, so its push is inside the lock; a SIGTERM (Batch's timeout, or
# a Spot instance's stop, which leaves seconds rather than the two-minute notice) stops it the same way.
#
# A pull with no recordings manifest starts the town's recordings from empty only if the bucket has none of its
# recordings files and no deleted manifest of theirs (the engine's town_data pull): a town kept in "store" from the
# start, before its first recording. Otherwise it fails rather than start them over.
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
# Renewed while the run goes on, so a lock left by a job that was killed runs out within half an hour (town-lock.sh).
. "$root/workers/town-lock.sh"
if ! out=$(take_lock 2>&1); then
  echo "$out"
  # Another run of this town's recordings (one started by hand beside the schedule) has it: that run does the work.
  if grep -q "lock is held by run" <<<"$out"; then
    echo "Another run holds $TOWN's recordings; not run."
    exit 0
  fi
  exit 1
fi
echo "$out"
keep_lock
# The job role's credentials, kept for the push after a SIGTERM, when the ECS agent no longer serves them
# (workers/role_credentials.py): saved now, while it does, and kept current while the run goes on.
# saved runs a command with them, while they last. The EXIT trap tries a failed unlock again with them: a SIGTERM
# outside the TERM trap's window (during the pull, or after the run) ends the script through it too.
creds="" creds_dir="" creds_keeper=""
saved() {
  [ -n "$creds" ] && python3 "$root/workers/role_credentials.py" fresh "$creds" && AWS_SHARED_CREDENTIALS_FILE="$creds" "$@"
}
trap 'kill ${creds_keeper:+"$creds_keeper"} 2>/dev/null || true
stop_keeping_lock
town_data unlock || saved town_data unlock || echo "The town data lock was not let go; it runs out at its time."
[ -z "$creds_dir" ] || rm -rf "$creds_dir"' EXIT
creds_dir=$(mktemp -d)
creds="$creds_dir/credentials"
python3 "$root/workers/role_credentials.py" save "$creds" || true
python3 "$root/workers/role_credentials.py" keep "$creds" &
creds_keeper=$!
town_data pull

sent=()
AGAIN="${AGAIN:-}" REDO="${REDO:-}"
for id in ${AGAIN//,/ }; do sent+=(--again "$id"); done
for id in ${REDO//,/ }; do sent+=(--redo "$id"); done
find_only=()
[ "${FIND_ONLY:-}" = true ] && find_only=(--find-only)

# In the background, so a signal reaches this script at once (bash runs a trap only between commands): it stops
# the run, which keeps what it finished, and pushes that, within the time Batch gives before it kills the job.
python -m pipeline.fetch_recordings --town "$TOWN_SLUG" --hours "$HOURS" "${find_only[@]}" "${sent[@]}" &
run=$!
stopped() {
  # Once: a second SIGTERM (a stop sends more than one), or the deadline's USR1, would run this again, after the EXIT
  # trap has let the lock go. A SIGTERM after the deadline's still runs it again as a stop, with the saved credentials.
  if [ "$2" = 143 ]; then trap '' TERM USR1; else trap '' USR1; fi
  echo "$1: saving what the run finished."
  # After a SIGTERM (not the run's own deadline), the push and the lock's unlock with the role's saved credentials,
  # while they last. The renewals stop then (they'd use the ECS agent's credentials, gone): the push renews the lock
  # once, with these.
  kill "$creds_keeper" 2>/dev/null || true
  if [ "$2" = 143 ]; then
    kill ${renewer:+"$renewer"} 2>/dev/null || true
    if python3 "$root/workers/role_credentials.py" fresh "$creds"; then export AWS_SHARED_CREDENTIALS_FILE="$creds"; fi
  fi
  kill -TERM "$run" 2>/dev/null || true
  wait "$run" || true
  renew_lock
  town_data push || true
  exit "$2"
}
trap 'stopped Stopped 143' TERM
trap 'stopped "Out of time" 124' USR1
# The run's own deadline: fetch_recordings plans its work to fit HOURS; this stops one that runs over.
(sleep "$(python3 -c "print(int(($HOURS + 0.5) * 3600))")" && kill -USR1 $$) &
timer=$!
status=0
wait "$run" || status=$?
trap - TERM USR1
kill "$timer" 2>/dev/null || true
renew_lock
town_data push
exit "$status"
