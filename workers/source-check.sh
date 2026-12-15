#!/usr/bin/env bash
# One state's source check, by a worker on AWS Batch: the engine's pipeline.source_check, which reads the chosen
# towns' websites as the new-town helper does and writes what it found as observations to the coverage bucket, for
# the state's next coverage job (workers/coverage-state.sh) to merge. Its command checks out this repository's
# workers/ at the commit the job is given (refused unless it's on main) and runs this script in the engine's daily
# image, which holds the engine at /engine.
#
# The script checks out the state's municipalities and websites (states/<st>/municipalities.csv, websites.csv), the
# towns' configs and the network's defaults at that commit, and runs only where the image is the engine
# engine-version pins there.
#
# Its hours: it starts only from HOURS_START until START_BY, and the engine is ended at HOURS_END whatever it's
# doing (the engine stops itself before then, and refuses to start outside the same hours, exiting 3).
#
# Given by the job: ITEM ({"commit", "state", "towns": "geoids" | "due" | "unheld", and for "geoids", "list": the
# key of a file of geoids in the coverage bucket}), COVERAGE_BUCKET (the job definition's), and the job's role.
set -euo pipefail

HOURS_START=14:35 START_BY=06:00 HOURS_END=07:30
export HOURS_START START_BY HOURS_END

: "${ITEM:?}" "${COVERAGE_BUCKET:?}"
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)

parsed=$(python3 - <<'PY'
import json, os, re
item = json.loads(os.environ["ITEM"])
if not isinstance(item, dict):
    raise SystemExit("ITEM isn't an object")
state = str(item.get("state", "")).lower()
if not re.fullmatch(r"[a-z]{2}", state):
    raise SystemExit(f"Not a state: {item.get('state')!r}")
towns = item.get("towns")
if towns not in ("geoids", "due", "unheld"):
    raise SystemExit(f"Not a choice of towns: {towns!r}")
key = item.get("list") or ""
if (towns == "geoids") != bool(key):
    raise SystemExit("A list of towns goes with towns = geoids, and only with it")
if key and not re.fullmatch(r"lists/source-check/[0-9]+/[0-9]+\.txt", key):
    raise SystemExit(f"Not a list's key: {key!r}")
print(state, towns, key or "-")
PY
)
read -r state towns list <<<"$parsed"

git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /engine-version '/towns/*/config/' "/states/$state/"
for file in municipalities.csv websites.csv; do
  if [ ! -s "$root/states/$state/$file" ]; then
    echo "states/$state/$file isn't in this commit: nothing to check." >&2
    exit 1
  fi
done

pinned=$(cat "$root/engine-version")
if [ "$pinned" != "${PUBLICK_ENGINE_VERSION:-}" ]; then
  echo "The image is engine ${PUBLICK_ENGINE_VERSION:-unknown}; engine-version pins $pinned. Not run." >&2
  exit 1
fi

# Seconds left until HOURS_END; nothing when it's from START_BY to HOURS_START (UTC).
left=$(python3 - <<'PY'
import os
from datetime import datetime, timedelta, timezone
now = datetime.now(timezone.utc)
def at(name):
    h, m = map(int, os.environ[name].split(":"))
    return now.replace(hour=h, minute=m, second=0, microsecond=0)
if at("START_BY") <= now < at("HOURS_START"):
    raise SystemExit(0)
end = at("HOURS_END")
print(int(((end if end > now else end + timedelta(days=1)) - now).total_seconds()))
PY
)
if [ -z "$left" ]; then
  echo "It's $(date -u +%H:%M) UTC: a source check starts only from $HOURS_START to $START_BY UTC. Not run." >&2
  exit 3
fi

case "$towns" in
  geoids) choice=(--geoids "bucket:$list") ;;
  due) choice=(--due --network "$root") ;;
  unheld) choice=(--unheld --network "$root") ;;
esac

cd /engine
# Ended at HOURS_END at the latest: SIGTERM, then SIGKILL a minute later (the engine writes what it has on SIGTERM).
exec timeout --signal=TERM --kill-after=60 "$left" python3 -m pipeline.source_check "$state" \
  --municipalities "$root/states/$state/municipalities.csv" --websites "$root/states/$state/websites.csv" \
  --bucket "$COVERAGE_BUCKET" --hours "$HOURS_START-$HOURS_END" --start-by "$START_BY" "${choice[@]}"
