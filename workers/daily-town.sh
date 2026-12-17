#!/usr/bin/env bash
# One town's daily run (or a collect of its summaries, or a publish), by a worker on AWS Batch rather than by
# network.yml's towns job: for a town whose config says `[runs] daily = "aws"` and keeps its data in the town data
# bucket alone ([town_data] mode = "store"). network.yml's aws job puts an item a town on the daily queue
# (workers/daily_aws.py dispatch); the queue's feeder submits a job for it, whose command checks out this repository
# at the item's commit (refused unless it's on main), this folder only, and runs this script in the engine's daily
# image, which holds the engine at /engine (its Dockerfile, FLAVOR=daily).
#
# The script checks out the town's config, the network's defaults and states at that commit; refuses to run when the
# image isn't the engine engine-version pins, or the town isn't set as above; then, as the town data's daily writer
# (the publish writer, for a publish): takes the town's lock, pulls its data, runs pipeline.network run as the towns
# job runs it, with the item's options, pushes, and lets the lock go. A run whose summaries went out as a batch puts
# a collect on the queue, due half an hour later, behind this item in the town's group; a collect not ready yet puts
# the next, and the last waits for it or gives it up, as the towns job's last collect does.
#
# The item is deleted (daily_aws.py finish) once the run is over, whatever its result, so a day's fetch and its
# summaries never run twice: a source that failed is the next day's to try again, as on GitHub. So is a refusal (the
# wrong image, a town not set to "aws", its lock held), a run out of its own time, and a push that failed; but an
# item whose commit pins an older engine than the image, when main's commit now pins the image's (engine-version moved
# while it waited), is run at main's commit in the same job, once (daily_aws.py moved). Only a run
# stopped by a signal (a Spot instance's stop, Batch's timeout) leaves its item, after pushing what it finished:
# the job's next attempt, or the queue's next receive, runs the town again. The vendors' turns are the engine's
# (PUBLICK_VENDOR_GATE), through daily_aws.py gate.
#
# Given by the job: ITEM (workers/daily_aws.py), RECEIPT_HANDLE and QUEUE_URL (the feeder's), AWS_BATCH_JOB_ID
# (the same on each attempt, so an attempt retried after its instance was stopped takes back its own lock),
# TOWN_DATA_BUCKET, TOWN_DATA_REGION, DAILY_QUEUE_URL and DAILY_TABLE, and for a town's first fetches FIRST_QUEUE_URL
# and ALERTS_TOPIC_ARN (daily_aws.py again); the keys the towns job gives a run come from the job's secrets.
set -euo pipefail

: "${ITEM:?}" "${RECEIPT_HANDLE:?}" "${QUEUE_URL:?}" "${AWS_BATCH_JOB_ID:?}" "${TOWN_DATA_BUCKET:?}"
# The run's own deadline, half an hour inside the job's (3 hours).
HOURS="${HOURS:-2.5}"
export AWS_DEFAULT_REGION="${TOWN_DATA_REGION:-${AWS_DEFAULT_REGION:-}}"

root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
aws_py() { python3 "$root/workers/daily_aws.py" "$@"; }
# Whether commit $1 is no older than the item's own (NETWORK_COMMIT), by their committer times (the checkout is
# shallow, so ancestry can't be asked; main's commits are in order): a collect is never sent again at an older one.
not_older() {
  local at own
  at=$(git -C "$root" show -s --format=%ct "$1" 2>/dev/null) &&
    own=$(git -C "$root" show -s --format=%ct "$NETWORK_COMMIT" 2>/dev/null) &&
    [ -n "$at" ] && [ -n "$own" ] && [ "$at" -ge "$own" ]
}
# The item is over: deleted, with the town's queued mark, and the job ends with this status. A first item's first
# fetches end with it, unless the item already decided whether they go on (first_decided). A collect given up
# before its run for a cause a later try can be past (`give_up WHY STATUS again`: the image not its commit's
# engine, its data not pulled) is sent again first, its next attempt at the same batch (daily_aws.py requeue, under
# COLLECT_ATTEMPTS), at main's commit if the image's engine is the one main pins and that commit is no older than the
# item's (later), else at the item's own: otherwise its batch would wait for the town's next daily run.
PREFIX=""
first_decided=""
later=""
# Until the run starts, a give-up tells finish it wasn't run: a publish wanted of it is sent whatever its commit.
not_run=--not-run
give_up() {
  echo "$1" >&2
  if [ "${KIND:-}" = first ] && [ -z "$first_decided" ]; then aws_py ended "$1" --prefix "$PREFIX" || true; fi
  if [ "${KIND:-}" = collect ] && [ "${3:-}" = again ]; then aws_py requeue ${later:+--commit "$later"} || true; fi
  aws_py finish ${not_run:+"$not_run"} || true
  exit "${2:-1}"
}

if ! fields=$(python3 - <<'PY'
import json, os, re, shlex
item = json.loads(os.environ["ITEM"])
town, kind = item.get("town", ""), item.get("kind", "")
if not re.fullmatch(r"[a-z0-9-]+", town) or kind not in ("daily", "collect", "publish", "first"):
    raise SystemExit(f"Not an item this script runs: {item!r}")
sources = item.get("sources") or ""
if not re.fullmatch(r"[a-z0-9,]*", sources):
    raise SystemExit(f"Not a list of sources: {sources!r}")
for share in ("allowance_share", "backlog_share"):
    if not re.fullmatch(r"[0-9.]*", str(item.get(share) or "")):
        raise SystemExit(f"Not a share: {item.get(share)!r}")
attempt = item.get("attempt", 0)
if not isinstance(attempt, int):
    raise SystemExit(f"Not an attempt: {attempt!r}")
# A daily item put off for some steps alone (daily_aws.py busy): the engine's update steps, by name.
steps = item.get("steps") or []
if not (isinstance(steps, list) and all(isinstance(n, str) and re.fullmatch(r"[A-Za-z0-9 ,'()/-]{1,80}", n) for n in steps)):
    raise SystemExit(f"Not a list of steps: {steps!r}")
values = {"FOLDER": town, "KIND": kind, "NETWORK_COMMIT": item.get("commit", ""), "SOURCES": sources,
          "FETCH": "1" if item.get("fetch") else "", "DEPLOY": "1" if item.get("deploy") else "",
          "SAMPLE": "1" if item.get("sample") else "", "FORCE": "1" if item.get("force") else "",
          "BATCH": "1" if item.get("batch") else "", "ALLOWANCE_SHARE": str(item.get("allowance_share") or ""),
          "BACKLOG_SHARE": str(item.get("backlog_share") or ""), "ATTEMPT": str(attempt),
          "FIRST": "1" if kind == "first" else "", "PREFIX": str(item.get("prefix") or "")}
print("\n".join(f"{k}={shlex.quote(v)}" for k, v in values.items()))
print("STEPS=(" + " ".join(shlex.quote(n) for n in steps) + ")")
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
# (A first item's chain went on from that run: this isn't its end.)
[ "$seen" = 4 ] && { first_decided=1; not_run=""; give_up "Already run; finished again with this handle." 0; }

[ "$(git -C "$root" rev-parse HEAD)" = "$NETWORK_COMMIT" ] || give_up "The checkout isn't at $NETWORK_COMMIT."
# Files people write once, at setup, stay in git (the engine's town_data.IN_GIT); the rest comes from the bucket.
git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /states/ /engine-version "/towns/$FOLDER/config/" \
  "/towns/$FOLDER/data/README.md" "/towns/$FOLDER/data/static/"
[ -d "$root/towns/$FOLDER/config" ] || give_up "No town folder towns/$FOLDER at $NETWORK_COMMIT."

pinned=$(cat "$root/engine-version")
if [ "$pinned" != "${PUBLICK_ENGINE_VERSION:-}" ] || [ "${PUBLICK_IMAGE_FLAVOR:-}" != daily ]; then
  # engine-version moved while the item waited, and the image with it: the item runs at main's commit, which pins the
  # image's engine, as the same job (the same item on the queue, its handle and the town's queued mark), rather than
  # being dropped until the town's next send.
  if [ "${PUBLICK_IMAGE_FLAVOR:-}" = daily ] && [ -n "${PUBLICK_ENGINE_VERSION:-}" ] &&
    git -C "$root" fetch -q --filter=tree:0 --depth=1 origin main &&
    head=$(git -C "$root" rev-parse FETCH_HEAD) &&
    [ "$(git -C "$root" show "$head:engine-version")" = "$PUBLICK_ENGINE_VERSION" ] &&
    { ! not_older "$head" || later=$head; } &&
    moved=$(aws_py moved "$head") &&
    git -C "$root" checkout -q "$head"; then
    echo "The image is engine $PUBLICK_ENGINE_VERSION; $NETWORK_COMMIT pins $pinned. Run at $head, main's, which pins the image's." >&2
    ITEM=$moved exec bash "$root/workers/daily-town.sh"
  fi
  give_up "The image is engine ${PUBLICK_ENGINE_VERSION:-unknown} (${PUBLICK_IMAGE_FLAVOR:-no flavor}); engine-version pins $pinned, daily. Not run." 1 again
fi
# The item's commit is the oldest it runs at: main's latest, if later and pinning the image's engine, is run instead,
# as the same job, once (FLOORED). A push made while the item waited (whose send found the town still queued) is then
# in what it builds; one made after this is sent again when the run ends (daily_aws.py finish).
if [ -z "${FLOORED:-}" ] && git -C "$root" fetch -q --filter=tree:0 --depth=1 origin main &&
  head=$(git -C "$root" rev-parse FETCH_HEAD) && [ "$head" != "$NETWORK_COMMIT" ] &&
  [ "$(git -C "$root" show "$head:engine-version")" = "${PUBLICK_ENGINE_VERSION:-}" ] && not_older "$head" &&
  floored=$(aws_py floor "$head") && git -C "$root" checkout -q "$head"; then
  echo "Run at $head, main's latest, rather than $NETWORK_COMMIT." >&2
  FLOORED=1 ITEM=$floored exec bash "$root/workers/daily-town.sh"
fi

export PUBLICK_TOWN_DIR="$root/towns/$FOLDER" PUBLICK_NETWORK_DIR="$root"
# The engine's TOWN is the town's config file's name, not its folder's.
TOWN=$(basename "$PUBLICK_TOWN_DIR"/config/*.toml .toml)
export TOWN
cd /engine

set +e
python - <<'PY'
import sys
from pipeline import town_data
from pipeline.config import DEFAULT_TOWN, load_config
config = load_config(DEFAULT_TOWN)
on = (config.get("runs") or {}).get("daily", "github")
kept = town_data.mode(config)
if on != "aws" or kept != "store":
    print(f"{DEFAULT_TOWN}: [runs] daily is {on!r} and [town_data] mode is {kept or 'git'!r}: set back since it was "
          f"sent, so the towns job runs it. Not run here.")
    sys.exit(3)
PY
checked=$?
set -e
[ "$checked" = 3 ] && give_up "Not set to AWS." 0
[ "$checked" = 0 ] || give_up "The town's config couldn't be read. Not run."
# The town's prefix in the town data bucket, where its first fetches' state is kept.
# (A first item names it, from dispatch, so a stop before here is written there too.)
[ -n "$PREFIX" ] || PREFIX=$(python -c 'from pipeline import town_data; from pipeline.config import DEFAULT_TOWN, load_config
print(town_data.prefix(load_config(DEFAULT_TOWN)))') || PREFIX=""
# The engine says why a pull may not start from empty (why_not_empty) from the release that lets --first start only a
# store with none of the town's daily data: an older engine's --first would start over a town that lost its manifest.
# A first item also needs the engine's launch gate (network.launch_held), since it runs with --deploy: an engine
# without it would publish the town before its data passes the launch check.
safe_first=""
python -c 'from pipeline import town_data; town_data.why_not_empty' 2>/dev/null && safe_first=1
# The engine runs named steps alone (pipeline.network run --step) from the release with network.all_busy: an older
# one would refuse the option, so an item for named steps waits for it, and no step is put off before it.
named_steps=""
python -c 'from pipeline.network import all_busy' 2>/dev/null && named_steps=1
# The engine saves a file alone (town_data push --only, push_only) from the release that has it: the run record the
# address alerts send writes in is then saved by itself, not with a full push, which hashes the town's whole folder
# and lists its data in the bucket. An older engine's full push saves it the same.
push_only=""
python -c 'from pipeline import town_data; town_data.push_only' 2>/dev/null && push_only=1
# The engine pushes without the weekly snapshot (town_data push --no-snapshot, town_data.NO_SNAPSHOT) from the release
# that has it: a stopped run's push then fits the seconds a stop leaves. An older engine's push makes the snapshot
# when one is due, as before.
no_snapshot=""
python -c 'from pipeline import town_data; town_data.NO_SNAPSHOT' 2>/dev/null && no_snapshot=1
# The steps a put-off item runs after the others to summarize what they fetch: the image's engine's own list
# (network.FOLLOW_ON_STEPS), none from an engine without it, which would run them, and publish, even when the others
# found their vendor busy again.
summary_steps=()
if out=$(python -c 'from pipeline.network import FOLLOW_ON_STEPS; print("\n".join(FOLLOW_ON_STEPS))' 2>/dev/null); then
  mapfile -t summary_steps <<< "$out"
fi
if [ "${#STEPS[@]}" != 0 ] && [ -z "$named_steps" ]; then
  give_up "The image's engine ($PUBLICK_ENGINE_VERSION) can't run named steps alone (network run --step): the steps put off for $TOWN (${STEPS[*]}) are read by its next daily run. Not run." 0
fi
if [ -n "$FIRST" ]; then
  [ -n "$safe_first" ] || give_up "The image's engine ($PUBLICK_ENGINE_VERSION) has no safe --first (town_data.why_not_empty): a town's first fetches wait for one that does. Not run."
  python -c 'from pipeline.network import launch_held' 2>/dev/null ||
    give_up "The image's engine ($PUBLICK_ENGINE_VERSION) has no launch gate (network.launch_held): a town's first fetches wait for one that does. Not run."
fi

# The item stays hidden while the run goes on.
python3 "$root/workers/daily_aws.py" keep &
keeper=$!

writer=daily; [ "$KIND" = publish ] && writer=publish
data="$PUBLICK_TOWN_DIR/data"
town_data() {
  python -m pipeline.town_data "$1" --data "$data" --writer "$writer" --run "$AWS_BATCH_JOB_ID" "${@:2}"
}
. "$root/workers/town-lock.sh"
if ! out=$(take_lock 2>&1); then
  echo "$out"
  kill "$keeper" 2>/dev/null || true
  # Another run of the town (one on GitHub, or by hand) has it, or a job killed outright left its lock to run out
  # (within LOCK_LEASE_HOURS, town-lock.sh). A first item is held for a later receive, rather than end the town's first
  # fetches: its lock runs out by then.
  if [ -n "$FIRST" ]; then
    aws_py hold || echo "The item couldn't be held; the queue gives it again." >&2
    echo "$TOWN's $writer data is locked; the first fetches' item is tried again later." >&2
    exit 75
  fi
  give_up "$TOWN's $writer data is locked; not run."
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
trap 'kill "$keeper" ${creds_keeper:+"$creds_keeper"} 2>/dev/null || true
stop_keeping_lock
town_data unlock || saved town_data unlock || echo "The town data lock was not let go; it runs out at its time."
[ -z "$creds_dir" ] || rm -rf "$creds_dir"' EXIT
creds_dir=$(mktemp -d)
creds="$creds_dir/credentials"
python3 "$root/workers/role_credentials.py" save "$creds" || true
python3 "$root/workers/role_credentials.py" keep "$creds" &
creds_keeper=$!
# A first item may start the town's data from an empty store (the engine allows it only while the store has none of the
# town's daily data). Any other run refuses a missing manifest; for a town that never had its first fetches, the
# engine says so ("--first for a town's first run"), and so does this.
pulled="/tmp/town-data-pull.log"
if ! town_data pull ${FIRST:+--first} 2>&1 | tee "$pulled"; then
  if [ -z "$FIRST" ] && [ -n "$safe_first" ] && grep -q -- "--first for a town's first run" "$pulled"; then
    give_up "$TOWN has no first fetch yet: run Add a town's first fetches (add-town.yml) for it. Not run."
  fi
  give_up "$TOWN's data couldn't be pulled; not run." 1 again
fi

# A put-off item's summary steps aren't run while the town has a summaries batch waiting (the run it follows sent it,
# for its collect): summarizing now would collect that batch first, waiting on it, and send what it hadn't finished one
# at a time. Its documents are summarized by the collect, or the town's next run.
if [ "${#STEPS[@]}" != 0 ] && [ -f "$data/summary-batch.json" ]; then
  kept=()
  for name in "${STEPS[@]}"; do
    summary=""
    for step in "${summary_steps[@]}"; do [ "$name" = "$step" ] && summary=1; done
    [ -n "$summary" ] || kept+=("$name")
  done
  STEPS=("${kept[@]}")
  # Nothing left to run (an item of summary steps alone): finished unrun, not run as a whole daily run.
  [ "${#STEPS[@]}" != 0 ] || give_up "$TOWN's put-off steps were summary steps alone, with a summaries batch waiting: nothing to run." 0
fi

# The run as the towns job gives it (network.yml), with the vendors' turns taken through the gate.
export PUBLICK_VENDOR_GATE="python3 $root/workers/daily_aws.py gate"
if [ -n "$ALLOWANCE_SHARE" ]; then
  export PUBLICK_SUMMARY_ALLOWANCE_SHARE="$ALLOWANCE_SHARE" PUBLICK_SUMMARY_BACKLOG_SHARE="$BACKLOG_SHARE" \
    PUBLICK_SUMMARY_ALLOWANCE=0 PUBLICK_SUMMARY_BACKLOG_ALLOWANCE=0
fi
[ -n "$BATCH" ] && export PUBLICK_SUMMARY_BATCH=1
# The run holding the town's daily lock, as its pushes name it: with it, the engine saves the summaries' batch file in
# the bucket alone the moment the batch is sent (summarize.save_batch_file, town_data push's mid_run), so a job stopped
# before its push leaves the batch for the town's next run to collect, not sent and never collected. An engine without
# it ignores the variable; the push after the run saves the file as before.
[ "$writer" = daily ] && export TOWN_DATA_RUN="$AWS_BATCH_JOB_ID"
args=(--root "$root" --towns "$FOLDER" --reports /tmp/reports)
[ -n "$DEPLOY" ] && args+=(--deploy)
last_collect=$(python3 -c "import sys; sys.path.insert(0, '$root/workers'); import daily_aws; print(daily_aws.COLLECT_ATTEMPTS)")
case "$KIND" in
  daily | first)
    [ -n "$FETCH" ] && args+=(--fetch)
    [ -n "$SOURCES" ] && [ "$SOURCES" != all ] && args+=(--sources "$SOURCES")
    for name in "${STEPS[@]}"; do args+=(--step "$name"); done
    [ -n "$FORCE" ] && args+=(--force)
    [ -n "$SAMPLE" ] && args+=(--sample-checks)
    ;;
  collect)
    # The last try waits for the batch, or gives it up, as the towns job's last collect does.
    args+=(--collect --sample-checks)
    [ "$ATTEMPT" -lt "$last_collect" ] && args+=(--ready)
    ;;
  publish) [ -n "$SAMPLE" ] && args+=(--sample-checks) ;;
esac

# In its own process group, in the background, so a signal reaches this script at once (bash runs a trap only
# between commands) and reaches every step of the run: the run is stopped whole before what it finished is pushed,
# so no step is still writing a file while it's uploaded.
not_run=""
setsid python -m pipeline.network run "${args[@]}" &
run=$!
stop_run() {
  kill -TERM -- "-$run" 2>/dev/null || true
  wait "$run" || true
}
stopped() {
  # Once: a second SIGTERM (a stop sends more than one) would run this again, after the EXIT trap has let the lock go.
  # The deadline's USR1 too, which would push and give the item up while this holds it.
  trap '' TERM USR1
  echo "Stopped: saving what the run finished; the job's next attempt runs the town again."
  # From here on (the push, the item's hold, the lock's unlock) with the role's saved credentials, while they last.
  # The renewals stop (they'd use the ECS agent's credentials, gone now): the push renews the lock once, with these.
  kill "$creds_keeper" ${renewer:+"$renewer"} 2>/dev/null || true
  if python3 "$root/workers/role_credentials.py" fresh "$creds"; then export AWS_SHARED_CREDENTIALS_FILE="$creds"; fi
  stop_run
  # A stop leaves the job seconds, not the Spot notice's two minutes (the host is already shutting down): the push saves
  # the run's files alone, and the weekly snapshot, which uploads the whole folder, waits for the town's next push.
  renew_lock
  town_data push ${no_snapshot:+--no-snapshot} || true
  kill "$keeper" 2>/dev/null || true
  aws_py hold || echo "The item couldn't be held for the next attempt; the queue gives it again." >&2
  exit 143
}
out_of_time() {
  # Once. A SIGTERM still runs stopped, after the command under way: a stop's push and hold, with the saved credentials.
  trap '' USR1
  # Cut off: not a run that ended well, so it counts nothing waiting (first_again).
  status=124
  echo "Out of time: saving what the run finished."
  stop_run
  renew_lock
  if town_data push; then first_again; fi
  local next="the next day's run"
  if [ -n "$FIRST" ]; then next="its first fetches' next run"; fi
  give_up "$TOWN's run took longer than $HOURS hours; $next goes on from what it saved." 124
}
# After a first item's run and push: whether the town's first fetches go on (daily_aws.py again), from what its
# readers left waiting (the engine's pipeline.waiting), unknown unless the minutes reader's status is this run's and
# complete, and from a run that ended well; and the meeting sources the run couldn't fetch. The next run is main's
# latest commit (a config fixed since runs fixed), and waits for a collect queued behind this item to be due. If the
# next can't be decided or sent, the first fetches end, said so.
started=$(date +%s)
first_again() {
  [ -n "$FIRST" ] || return 0
  local waiting failed after=0 head=""
  waiting=$(python - "$data" "$started" <<'PY' 2>/dev/null
import json, subprocess, sys
from datetime import datetime
status = json.load(open(f"{sys.argv[1]}/meetings/minutes_status.json", encoding="utf-8"))
if datetime.fromisoformat(status["updated_at"]).timestamp() < int(sys.argv[2]) or status.get("complete") is False:
    sys.exit(1)
count = subprocess.run([sys.executable, "-m", "pipeline.waiting", "--data", sys.argv[1]], capture_output=True,
                       text=True, check=True).stdout.strip()
print(int(count))
PY
) || waiting=""
  failed=$(python -c 'import json, sys; print(", ".join(json.load(open(sys.argv[1])).get("failed_calendars") or []))' \
    "$data/meetings/status.json" 2>/dev/null) || failed=""
  [ "${status:-0}" = 0 ] || waiting=""
  if [ -n "${followed:-}" ]; then
    after=$(python3 -c "import sys, time; sys.path.insert(0, '$root/workers'); import daily_aws; print(int(time.time() + 2 * daily_aws.BATCH_WAIT))")
  fi
  # main's latest, if it pins this image's engine (one that moved since may not have its image yet): else this
  # item's own commit.
  if git -C "$root" fetch -q --filter=tree:0 --depth=1 origin main 2>/dev/null &&
    [ "$(git -C "$root" show FETCH_HEAD:engine-version 2>/dev/null | tr -d '[:space:]')" = "${PUBLICK_ENGINE_VERSION:-}" ]; then
    head=$(git -C "$root" rev-parse FETCH_HEAD)
  fi
  if ! aws_py again --waiting "$waiting" --failed "$failed" --after "$after" --prefix "$PREFIX" ${head:+--commit "$head"} \
      --report "/tmp/reports/$FOLDER.json"; then
    aws_py ended "run $(python3 -c 'import json, os; print(json.loads(os.environ["ITEM"]).get("first_run", 1))') ended, but whether the first fetches go on couldn't be decided (daily_aws.py again failed)" --prefix "$PREFIX" || true
  fi
  first_decided=1
}
trap stopped TERM
trap out_of_time USR1
(sleep "$(python3 -c "print(int($HOURS * 3600))")" && kill -USR1 $$) &
timer=$!
status=0
wait "$run" || status=$?
trap - TERM USR1
kill "$timer" 2>/dev/null || true
renew_lock
town_data push || give_up "$TOWN's run finished but its data couldn't be pushed."

# Summaries sent as a batch are collected once it's due: a collect, behind this item in the town's group.
followed=""
if [ "$KIND" != publish ] && [ -n "$BATCH" ] && [ "${#STEPS[@]}" = 0 ] && [ -f "$data/summary-batch.json" ]; then
  if aws_py follow "$data/summary-batch.json"; then followed=1; else status=1; fi
fi
first_again

# A daily run's steps that found their vendor's turns all taken (other towns reading it) are put off to later the same
# day, those steps alone, in the town's group (daily_aws.py busy), rather than failing for the day. A first item's
# next run reads them again anyway.
if [ "$KIND" = daily ] && [ "${status:-0}" != 124 ] && [ -n "$named_steps" ]; then
  aws_py busy "/tmp/reports/$FOLDER.json" "${summary_steps[@]/#/--summary-step=}" || echo "::warning::$TOWN's steps put off by a busy vendor weren't queued again; the next day's run reads them." >&2
fi

aws_py finish

# A town with address alerts ([alerts] follow in its config) emails its readers what's new after its last publish
# (the engine's worker/alerts.js, on AWS worker/edge/forms.mjs), as the towns job does: after a run that published
# and puts no collect behind it, since a collect's summaries can add agenda text and so new mentions. It comes after
# the item is finished, so a job stopped here never runs the town's day again. The send takes a town at most once a
# day and records each reader's email before it goes, so a send tried again (a retried job, a run moved to main's
# commit, a second publish) never emails a reader twice. The forms read the site's manifest afresh for a send, and
# the site in the sites bucket they read, so it must have been published there too. A send that fails, or isn't
# reached, is caught up by the town's next one: not a failed run. How it went (sent, nothing to send, or failed and
# why) is written in the town's run record and saved again, that file alone (push_only), with the lock still held, so
# the engine's daily alert lists a town whose last send failed, or that hasn't sent lately (daily_aws.py alerts). A
# publish item's writer doesn't save the run record: its send is said in the log alone, and the town's next daily
# send is recorded.
if [ -z "$followed" ]; then
  host=$(python - "/tmp/reports/$FOLDER.json" <<'PY'
import json, sys
from pipeline.config import DEFAULT_TOWN, load_config
config = load_config(DEFAULT_TOWN)
if not (config.get("alerts") or {}).get("follow"):
    sys.exit(0)
try:
    report = json.load(open(sys.argv[1]))
except (OSError, ValueError):  # no report: a collect still waiting, or a run that stopped short
    sys.exit(0)
if report.get("deployed") is not True or not (report.get("mirror") or {}).get("ok", True):
    sys.exit(0)
print(config["site"]["domain"])
PY
  ) || { echo "::warning::$TOWN's address alerts couldn't be sent: whether one was due couldn't be read."; host=""; }
  if [ -n "$host" ]; then
    record=""
    [ "$writer" = daily ] && [ -f "$data/run.json" ] && record="$data/run.json"
    if aws_py alerts "$host" ${record:+--record "$record"} && [ -n "$record" ]; then
      # A save of run.json alone that fails or is refused (a folder whose last push didn't save every file) falls back
      # to a full push, which saves it all the same.
      if ! { [ -n "$push_only" ] && saving=$(town_data push --only run.json 2>&1); }; then
        [ -z "$push_only" ] || { echo "$saving"; echo "Saving the run record by itself failed; pushing in full."; }
        if ! saving=$(town_data push 2>&1); then
          echo "$saving"
          echo "::warning::$TOWN's address alerts send couldn't be saved in its run record."
        fi
      fi
    fi
  fi
fi
exit "$status"
