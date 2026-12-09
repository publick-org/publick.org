#!/usr/bin/env bash
# A town's data folder kept in the town data bucket as well as in git, for each town whose config says so
# ([town_data] mode = "both"; the engine's pipeline/town_data.py and docs/storage.md). A job calls it around
# its towns' runs:
#   .github/scripts/town-data.sh keep                             keep the bucket's credentials for the job
#   .github/scripts/town-data.sh start <writer> <town folder>...  lock each such town for the writer, and pull
#   .github/scripts/town-data.sh push <writer> <town folder>...   save each started town's folder (after its commit)
#   .github/scripts/town-data.sh stop <writer>                     let each started town's lock go
# The writer is daily, recordings, or publish (a run that publishes without fetching: its record of that). keep is given the bucket (TOWN_DATA_BUCKET, TOWN_DATA_REGION) and the
# job's short-lived credentials (TOWN_DATA_KEY, TOWN_DATA_SECRET, TOWN_DATA_TOKEN) and keeps them in a file of
# the job's own, so the step that runs the towns has them for this script alone, not in the environment its
# towns' steps inherit. The others are given TOWN_DATA_RUN (the job's id: run, attempt, job), and start
# TOWN_DATA_HOURS (the lock's length: the job's timeout and a quarter hour, so it must follow the timeout),
# TOWN_DATA_COMPARE, a folder for each town's comparison of its folder with the bucket (pull --compare), and
# TOWN_DATA_UPDATE (below). Without the credentials, or with an engine that can't sync, it does nothing.
#
# While git keeps the data too, git's copy is the one runs use: a failure here is a warning, and the town's
# run and commit go on. A town kept in the bucket alone ("store") isn't run from git, so these jobs leave it out
# of the sync and say so. A town's daily and recordings runs are one at a time (network.yml's and
# recordings.yml's concurrency), so a job's checkout is older than what the bucket has only if it was checked
# out before the last run finished: with TOWN_DATA_UPDATE (a ref), start brings it up to date with that ref
# after the locks are taken and before the pulls. A job that checks out the commit its run started from sets
# it. A push and a rebuild can run at once, so the publish writer's lock may be taken by the other (that run
# doesn't sync the town), and its push is only for towns the run published: their record is the run's own.
# Its pull compares nothing: the daily run's comparison is the one read.
set -uo pipefail
command="$1"
writer="${2:-}"
shift $(( $# < 2 ? $# : 2 ))
root="${GITHUB_WORKSPACE:-$PWD}"
state="${RUNNER_TEMP:-/tmp}/town-data"
keys="$state/keys"
mkdir -p "$state"

if [ "$command" = keep ]; then
  [ -n "${TOWN_DATA_KEY:-}" ] || exit 0
  (
    umask 077
    for name in TOWN_DATA_KEY TOWN_DATA_SECRET TOWN_DATA_TOKEN TOWN_DATA_BUCKET TOWN_DATA_REGION; do
      printf '%s=%q\n' "$name" "${!name:-}"
    done > "$keys"
  )
  exit 0
fi

started="$state/$writer"
mkdir -p "$started"
if [ ! -f "$keys" ] || [ ! -f "$root/.publick-engine/pipeline/town_data.py" ]; then
  exit 0
fi
# shellcheck source=/dev/null
. "$keys"

# The engine's town_data command for one town, with the town's folder and the bucket's credentials (given to it
# alone, not to the town's other steps), within a time limit, so a bucket that doesn't answer can't take the
# job's hours: after one call runs out of time, the job's other calls are skipped. The engine's annotations are
# made plain lines (the step keeps only ten of each kind, which the towns' own need); this script adds one
# warning a town where its sync stops. With --brief, only those lines are shown.
town_data() {
  local folder="$1" limit="$2" brief=""
  shift 2
  if [ "${1:-}" = --brief ]; then brief=1; shift; fi
  [ ! -e "$state/down" ] || return 1
  local status region="${TOWN_DATA_REGION:-}"
  PUBLICK_TOWN_DIR="$root/towns/$folder" PUBLICK_NETWORK_DIR="$root" \
    TOWN="$(basename "$root/towns/$folder"/config/*.toml .toml)" \
    PYTHONPATH="$root/.publick-engine${PYTHONPATH:+:$PYTHONPATH}" \
    TOWN_DATA_BUCKET="${TOWN_DATA_BUCKET:-}" TOWN_DATA_REGION="$region" AWS_DEFAULT_REGION="$region" \
    AWS_ACCESS_KEY_ID="$TOWN_DATA_KEY" AWS_SECRET_ACCESS_KEY="${TOWN_DATA_SECRET:-}" \
    AWS_SESSION_TOKEN="${TOWN_DATA_TOKEN:-}" \
    timeout "$limit" python -m pipeline.town_data "$@" --data "$root/towns/$folder/data" --writer "$writer" \
    --run "$TOWN_DATA_RUN" 2>&1 \
    | if [ -n "$brief" ]; then sed -n 's/^::[a-z]*::/town data: /p'; else sed 's/^::[a-z]*::/town data: /'; fi
  status=${PIPESTATUS[0]}
  if [ "$status" -eq 124 ]; then
    touch "$state/down"
    echo "::warning::The town data bucket didn't answer within $limit s; the job's towns aren't synced further. Git keeps their data."
  fi
  return "$status"
}

# How the town keeps its data: both, store, or nothing (its folder alone).
kept() {
  PUBLICK_TOWN_DIR="$root/towns/$1" PUBLICK_NETWORK_DIR="$root" \
    TOWN="$(basename "$root/towns/$1"/config/*.toml .toml)" \
    PYTHONPATH="$root/.publick-engine${PYTHONPATH:+:$PYTHONPATH}" TOWN_DATA_BUCKET="${TOWN_DATA_BUCKET:-}" \
    python -c 'from pipeline import town_data; from pipeline.config import DEFAULT_TOWN, load_config
print(town_data.mode(load_config(DEFAULT_TOWN)) or "")'
}

case "$command" in
  start)
    # Each town's lock first, then (with TOWN_DATA_UPDATE) the checkout brought up to date, so it isn't older
    # than what a run before this one saved, then each town's pull.
    locked=()
    for folder in "$@"; do
      mode=$(kept "$folder") || { echo "::warning::$folder: its town data mode couldn't be read; not synced."; continue; }
      case "$mode" in
        both) ;;
        store) echo "::warning::$folder keeps its data in the bucket alone, which this workflow doesn't run yet; not synced."; continue ;;
        *) continue ;;
      esac
      if ! town_data "$folder" 180 lock --hours "$TOWN_DATA_HOURS"; then
        echo "::warning::$folder: the town data lock wasn't taken, so this run doesn't sync it; git keeps its data."
        continue
      fi
      touch "$started/$folder"
      locked+=("$folder")
    done
    [ ${#locked[@]} -gt 0 ] || exit 0
    if [ -n "${TOWN_DATA_UPDATE:-}" ] && ! { git -C "$root" fetch -q origin "$TOWN_DATA_UPDATE" \
        && git -C "$root" merge -q --ff-only FETCH_HEAD; }; then
      echo "::warning::The checkout couldn't be brought up to date, so this run doesn't sync its towns; git keeps their data."
      "$0" stop "$writer"
      exit 0
    fi
    for folder in "${locked[@]}"; do
      compare=()
      if [ -n "${TOWN_DATA_COMPARE:-}" ] && [ "$writer" != publish ]; then
        mkdir -p "$TOWN_DATA_COMPARE"
        compare=(--compare "$TOWN_DATA_COMPARE/$folder.json")
      fi
      # Its notes only: the comparison itself is in its file.
      if ! town_data "$folder" 300 --brief pull "${compare[@]}"; then
        echo "::warning::$folder: its town data couldn't be pulled, so this run doesn't sync it; git keeps its data."
        town_data "$folder" 180 unlock || true
        rm -f "$started/$folder"
      fi
    done
    ;;
  push)
    # Called only after the town's data was committed, so the bucket never has what git doesn't.
    for folder in "$@"; do
      [ -e "$started/$folder" ] || continue
      town_data "$folder" 900 push || echo "::warning::$folder: its town data wasn't all saved to the bucket; git keeps its data."
    done
    ;;
  stop)
    for marker in "$started"/*; do
      [ -e "$marker" ] || continue
      folder=$(basename "$marker")
      town_data "$folder" 180 unlock || echo "::warning::$folder: its town data lock wasn't let go; it runs out at its time."
      rm -f "$marker"
    done
    ;;
  *)
    echo "usage: .github/scripts/town-data.sh keep, or start|push|stop <writer> [<town folder>...]" >&2
    exit 2
    ;;
esac
exit 0
