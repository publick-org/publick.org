#!/usr/bin/env bash
# A town's data folder kept in the town data bucket, for each town whose config says so ([town_data] mode = "both",
# a copy beside git's, or "store", the bucket alone; the engine's pipeline/town_data.py and docs/storage.md). A job
# calls it around its towns' runs:
#   .github/scripts/town-data.sh keep                             keep the bucket's credentials for the job
#   .github/scripts/town-data.sh start <writer> <town folder>...  lock each such town for the writer, and pull
#   .github/scripts/town-data.sh read <town folder>...            pull each "store" town, with no lock, to build it
#   .github/scripts/town-data.sh blocked <town folder>            whether start or read left the town out (exit 0)
#   .github/scripts/town-data.sh push <writer> [--store-only] <town folder>...
#                                                                 save each started town's folder (after its commit;
#                                                                 --store-only: the "store" towns' alone, when the
#                                                                 commit of the others' failed)
#   .github/scripts/town-data.sh stop <writer>                     let each started town's lock go
# The writer is daily, recordings, or publish (a run that publishes without fetching: its record of that). keep is
# given the bucket (TOWN_DATA_BUCKET, TOWN_DATA_REGION) and the job's short-lived credentials (TOWN_DATA_KEY,
# TOWN_DATA_SECRET, TOWN_DATA_TOKEN) and keeps them in a file of the job's own, so the step that runs the towns has
# them for this script alone, not in the environment its towns' steps inherit. The others are given TOWN_DATA_RUN
# (the job's id: run, attempt, job), and start TOWN_DATA_HOURS (the lock's length: the job's timeout and a quarter
# hour, so it must follow the timeout), TOWN_DATA_COMPARE, a folder for each "both" town's comparison of its folder
# with the bucket (pull --compare), and TOWN_DATA_UPDATE (below). read needs only credentials that can read; given
# TOWN_DATA_NO_ROLE=true (a pull request's run that has no role to ask for: Dependabot's, a fork's), it skips a
# "store" town with a warning rather than block it as an error. read pulls a "store" town with no daily manifest and
# none of its data in the bucket (a new town before its first fetch; or a wrong prefix) as an empty folder, with a
# warning.
#
# "both": git's copy is the one runs use, so a failure here is a warning, and the town's run and commit go on. A
# town's daily and recordings runs are one at a time (network.yml's and recordings.yml's concurrency), so a job's
# checkout is older than what the bucket has only if it was checked out before the last run finished: with
# TOWN_DATA_UPDATE (a ref), start brings it up to date with that ref after the locks are taken and before the
# pulls. A job that checks out the commit its run started from sets it.
#
# "store": the bucket's copy is the only one, so a town whose lock, pull, or credentials fail is blocked: an error,
# and the job doesn't run it (blocked), since its folder is empty or old (the engine's network run refuses it too).
# A push that fails is an error, and push exits 1. Its data folder is kept out of git in the job's checkout
# (.git/info/exclude), so a commit of towns/<town>/data adds nothing but README.md and static/, which git keeps;
# a step that names one of its files to commit leaves out what git check-ignore says is ignored. That holds only
# for files git doesn't track, so a "store" town whose data git still has (moved without git rm --cached) is
# blocked. Its push doesn't wait on a commit: the bucket is its only copy.
#
# A push and a rebuild can run at once, so the publish writer's lock may be taken by the other (a "both" town isn't
# synced by that run; a "store" town is blocked), and its push is only for towns the run published: their record is
# the run's own. Its pull compares nothing: the daily run's comparison is the one read.
set -uo pipefail
command="${1:-}"
shift $(( $# > 0 ? 1 : 0 ))
case "$command" in
  start|push|stop) writer="${1:-}"; shift $(( $# > 0 ? 1 : 0 )) ;;
  *) writer=daily ;;
esac
root="${GITHUB_WORKSPACE:-$PWD}"
state="${RUNNER_TEMP:-/tmp}/town-data"
keys="$state/keys"
mkdir -p "$state/blocked"

if [ "$command" = keep ]; then
  [ -n "${TOWN_DATA_KEY:-}" ] && [ -n "${TOWN_DATA_BUCKET:-}" ] || exit 0
  (
    umask 077
    for name in TOWN_DATA_KEY TOWN_DATA_SECRET TOWN_DATA_TOKEN TOWN_DATA_BUCKET TOWN_DATA_REGION; do
      printf '%s=%q\n' "$name" "${!name:-}"
    done > "$keys"
  )
  exit 0
fi

if [ "$command" = blocked ] || [ "$command" = skipped ]; then
  [ -n "${1:-}" ] && [ -e "$state/$command/$1" ]
  exit $?
fi

started="$state/$writer"
mkdir -p "$started" "$state/skipped"
# An engine without the sync: nothing to do for a "both" town; a "store" town is blocked (below).
synced=""
[ -f "$root/.publick-engine/pipeline/town_data.py" ] && synced=1
if [ -f "$keys" ]; then
  # shellcheck source=/dev/null
  . "$keys"
fi

# The engine's town_data command for one town, with the town's folder and the bucket's credentials (given to it
# alone, not to the town's other steps), within a time limit, so a bucket that doesn't answer can't take the
# job's hours: after one call runs out of time, the job's other calls are skipped. The engine's annotations are
# made plain lines (the step keeps only ten of each kind, which the towns' own need); this script adds one
# warning or error a town where its sync stops. With --brief, only those lines are shown.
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
    AWS_ACCESS_KEY_ID="${TOWN_DATA_KEY:-}" AWS_SECRET_ACCESS_KEY="${TOWN_DATA_SECRET:-}" \
    AWS_SESSION_TOKEN="${TOWN_DATA_TOKEN:-}" \
    timeout "$limit" python -m pipeline.town_data "$@" --data "$root/towns/$folder/data" --writer "$writer" \
    --run "${TOWN_DATA_RUN:-read-${GITHUB_RUN_ID:-local}}" 2>&1 \
    | if [ -n "$brief" ]; then sed -n 's/^::[a-z]*::/town data: /p'; else sed 's/^::[a-z]*::/town data: /'; fi
  status=${PIPESTATUS[0]}
  if [ "$status" -eq 124 ]; then
    touch "$state/down"
    echo "::warning::The town data bucket didn't answer within $limit s; the job's towns aren't synced further."
  fi
  return "$status"
}

# How the town's config keeps its data: both, store, or nothing (its folder alone). Read from the config itself,
# so a "store" town without the bucket's credentials is still known as one.
kept() {
  PUBLICK_TOWN_DIR="$root/towns/$1" PUBLICK_NETWORK_DIR="$root" \
    TOWN="$(basename "$root/towns/$1"/config/*.toml .toml)" \
    PYTHONPATH="$root/.publick-engine${PYTHONPATH:+:$PYTHONPATH}" \
    python -c 'from pipeline.config import DEFAULT_TOWN, load_config
print((load_config(DEFAULT_TOWN).get("town_data") or {}).get("mode") or "")'
}

# A "store" town left out of the job's runs, with why.
block() {
  touch "$state/blocked/$1"
  echo "::error::$1 keeps its data in the town data bucket alone, and $2, so this run doesn't run it."
}

# Why a "store" town can't be pulled here, if it can't: no sync in the engine, no credentials, or its data still in
# git, where a commit of its folder would save the bucket's files.
unready() {
  if [ -z "$synced" ]; then
    echo "the engine in this run has no town data sync"
  elif [ ! -f "$keys" ]; then
    echo "the job has no credentials for the bucket"
  elif git -C "$root" ls-files -- "towns/$1/data" | grep -qvE "^towns/$1/data/(README\.md|static/)"; then
    echo "git still has its data files (git rm -r --cached them, as the move to the bucket alone does)"
  fi
}

# A "store" town's data folder kept out of git in this checkout: its files are the bucket's.
exclude() {
  local file
  file="$root/$(git -C "$root" rev-parse --git-path info/exclude)"
  mkdir -p "$(dirname "$file")"
  grep -qxF "/towns/$1/data/*" "$file" 2>/dev/null || echo "/towns/$1/data/*" >> "$file"
}

status=0
case "$command" in
  start)
    # Each town's lock first, then (with TOWN_DATA_UPDATE, for the "both" towns) the checkout brought up to date,
    # so it isn't older than what a run before this one saved, then each town's pull.
    both=() store=()
    for folder in "$@"; do
      if ! mode=$(kept "$folder"); then
        echo "::warning::$folder: its town data mode couldn't be read; not synced."
        continue
      fi
      case "$mode" in
        both|store) ;;
        *) continue ;;
      esac
      if [ "$mode" = store ]; then
        why=$(unready "$folder")
        if [ -n "$why" ]; then
          block "$folder" "$why"
          continue
        fi
      elif [ -z "$synced" ] || [ ! -f "$keys" ]; then
        continue
      fi
      if ! town_data "$folder" 180 lock --hours "$TOWN_DATA_HOURS"; then
        if [ "$mode" = store ]; then
          block "$folder" "its $writer lock wasn't taken"
        else
          echo "::warning::$folder: the town data lock wasn't taken, so this run doesn't sync it; git keeps its data."
        fi
        continue
      fi
      echo "$mode" > "$started/$folder"
      if [ "$mode" = store ]; then store+=("$folder"); else both+=("$folder"); fi
    done
    if [ ${#both[@]} -gt 0 ] && [ -n "${TOWN_DATA_UPDATE:-}" ] && ! { git -C "$root" fetch -q origin "$TOWN_DATA_UPDATE" \
        && git -C "$root" merge -q --ff-only FETCH_HEAD; }; then
      echo "::warning::The checkout couldn't be brought up to date, so this run doesn't sync its towns that git also keeps."
      for folder in "${both[@]}"; do
        town_data "$folder" 180 unlock || true
        rm -f "$started/$folder"
      done
      both=()
    fi
    for folder in "${both[@]}"; do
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
    for folder in "${store[@]}"; do
      exclude "$folder"
      if ! town_data "$folder" 900 pull; then
        block "$folder" "its data couldn't be pulled"
        town_data "$folder" 180 unlock || true
        rm -f "$started/$folder"
      fi
    done
    ;;
  read)
    # A run that saves nothing (a pull request's, a preview's): the "store" towns' data, as it is now. A "both"
    # town's is git's.
    for folder in "$@"; do
      if ! mode=$(kept "$folder"); then
        echo "::warning::$folder: its town data mode couldn't be read."
        continue
      fi
      [ "$mode" = store ] || continue
      exclude "$folder"
      why=$(unready "$folder")
      if [ "$why" = "the job has no credentials for the bucket" ] && [ "${TOWN_DATA_NO_ROLE:-}" = true ]; then
        touch "$state/blocked/$folder" "$state/skipped/$folder"
        echo "::warning::$folder keeps its data in the town data bucket alone, and this run has no role for it (a Dependabot or fork pull request's), so it isn't built."
      elif [ -n "$why" ]; then
        block "$folder" "$why"
      # --first: a town with no daily manifest and none of its data in the bucket is pulled as an empty folder, and
      # built as a new town in git is. That's a new town before its first fetch, but also a wrong [storage] prefix,
      # so an empty pull is a warning naming the town. Nothing here saves to the bucket.
      elif ! out=$(town_data "$folder" 900 pull --first); then
        echo "$out"
        block "$folder" "its data couldn't be pulled"
      else
        echo "$out"
        if grep -q '"empty": true' <<< "$out"; then
          echo "::warning::$folder: the town data bucket has none of its data (no daily manifest), so it's built from an empty folder: right for a new town before its first fetch, otherwise check its [storage] prefix and the bucket."
        fi
      fi
    done
    ;;
  push)
    # Called only after the town's data was committed (a "both" town's), so the bucket never has what git doesn't;
    # with --store-only, when that commit failed, the "store" towns' alone, whose only copy is the bucket's.
    store_only=""
    if [ "${1:-}" = --store-only ]; then store_only=1; shift; fi
    for folder in "$@"; do
      [ -e "$started/$folder" ] || continue
      [ -z "$store_only" ] || [ "$(cat "$started/$folder")" = store ] || continue
      if town_data "$folder" 900 push; then
        continue
      elif [ "$(cat "$started/$folder")" = store ]; then
        echo "::error::$folder: its data wasn't all saved to the town data bucket, which alone keeps it."
        status=1
      else
        echo "::warning::$folder: its town data wasn't all saved to the bucket; git keeps its data."
      fi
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
    echo "usage: .github/scripts/town-data.sh keep, read|blocked|skipped <town folder>..., or start|push|stop <writer> [<town folder>...]" >&2
    exit 2
    ;;
esac
exit "$status"
