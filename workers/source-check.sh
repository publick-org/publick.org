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
# Given by the job: ITEM ({"commit", "state", "towns": "geoids" | "due" | "unheld", "geoids": [...] for "geoids"}),
# COVERAGE_BUCKET (the job definition's), and the job's role.
set -euo pipefail

: "${ITEM:?}" "${COVERAGE_BUCKET:?}"
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)
work=$(mktemp -d)

state=$(ITEM_DIR="$work" python3 - <<'PY'
import json, os, re
from pathlib import Path
item = json.loads(os.environ["ITEM"])
state = str(item.get("state", "")).lower()
if not re.fullmatch(r"[a-z]{2}", state):
    raise SystemExit(f"Not a state: {item.get('state')!r}")
towns = item.get("towns")
if towns not in ("geoids", "due", "unheld"):
    raise SystemExit(f"Not a choice of towns: {towns!r}")
geoids = item.get("geoids") or []
if towns == "geoids" and not geoids:
    raise SystemExit("No geoids given")
if not all(isinstance(g, str) and re.fullmatch(r"\d{7}", g) for g in geoids):
    raise SystemExit("Not geoids")
Path(os.environ["ITEM_DIR"], "towns").write_text(towns)
Path(os.environ["ITEM_DIR"], "geoids").write_text("\n".join(geoids))
print(state)
PY
)

git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /engine-version /towns/*/config/ "/states/$state/"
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

towns=$(cat "$work/towns")
case "$towns" in
  geoids) choice=(--geoids "@$work/geoids") ;;
  due) choice=(--due --network "$root") ;;
  unheld) choice=(--unheld --network "$root") ;;
esac

cd /engine
exec python3 -m pipeline.source_check "$state" --municipalities "$root/states/$state/municipalities.csv" \
  --websites "$root/states/$state/websites.csv" --bucket "$COVERAGE_BUCKET" "${choice[@]}"
