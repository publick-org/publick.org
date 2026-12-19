#!/usr/bin/env bash
# One state's archive coverage, by a worker on AWS Batch: the engine's pipeline.coverage_job, which reads the state's
# towns' archives and the coverage bucket, merges the night (pipeline/coverage_state.py), and saves the state's
# coverage, with its public file under coverage/ in the documents bucket. The coverage workflow
# (.github/workflows/coverage.yml) submits a job a state; its command checks out this repository's workers/ at the
# commit the job is given (refused unless it's on main) and runs this script in the engine's daily image, which holds
# the engine at /engine.
#
# The script checks out the state's municipalities (states/<st>/municipalities.csv), the towns' configs and the
# network's defaults at that commit, and runs only where the image is the engine engine-version pins there: a job that
# waited past an engine move is given up, and the next one runs it.
#
# Once the state's night is merged, its towns with no site of their own are sent to the archive-only queue
# (workers/archive_only_aws.py dispatch, from the archive-towns/<st>.json the job wrote), where the job definition
# gives ARCHIVE_ONLY_QUEUE_URL (a state whose meetings portal its watch reads: to the archive-portal queue, where it
# gives ARCHIVE_PORTAL_QUEUE_URL), and the state's portal watch started where it gives ARCHIVE_FRESH_QUEUE_URL and none
# is running; the dispatch itself sends nothing while switches.json doesn't switch them on. A send
# that fails fails the job, after the night's merge is saved. They're sent when this job runs (coverage.yml), also
# when the state's search files failed to build after the merge (the coverage job's exit 3), which then fails the
# job once they're sent.
#
# Given by the job: ITEM ({"commit", "state"}), COVERAGE_BUCKET and DOCUMENTS_BUCKET (the job definition's), and the
# job's role; for the archive-only towns' sends, ARCHIVE_ONLY_QUEUE_URL, DAILY_TABLE, ENGINE_IMAGE_REPOSITORY and
# AWS_BATCH_JOB_ID, and ARCHIVE_FRESH_QUEUE_URL and ARCHIVE_PORTAL_QUEUE_URL where they're given.
set -euo pipefail

: "${ITEM:?}" "${COVERAGE_BUCKET:?}" "${DOCUMENTS_BUCKET:?}"
root=$(git -C "$(dirname "$0")" rev-parse --show-toplevel)

state=$(python3 - <<'PY'
import json, os, re
item = json.loads(os.environ["ITEM"])
state = str(item.get("state", "")).lower()
if not re.fullmatch(r"[a-z]{2}", state):
    raise SystemExit(f"Not a state: {item!r}")
print(state)
PY
)

git -C "$root" sparse-checkout set --no-cone /workers/ /defaults/ /engine-version /towns/*/config/ "/states/$state/"
if [ ! -s "$root/states/$state/municipalities.csv" ]; then
  echo "states/$state/municipalities.csv isn't in this commit: nothing to merge." >&2
  exit 1
fi

pinned=$(cat "$root/engine-version")
if [ "$pinned" != "${PUBLICK_ENGINE_VERSION:-}" ]; then
  echo "The image is engine ${PUBLICK_ENGINE_VERSION:-unknown}; engine-version pins $pinned. Not run; the next job runs it." >&2
  exit 1
fi

commit=$(python3 -c 'import json, os; print(json.loads(os.environ["ITEM"]).get("commit", ""))')
cd /engine
# Exit 3: the night is merged and saved, but the state's search files couldn't be built. The archive-only towns are
# sent all the same, from the archive-towns file the merge saved, and the job fails after the sends, so it's seen.
status=0
python3 -m pipeline.coverage_job "$state" --municipalities "$root/states/$state/municipalities.csv" \
  --network "$root" --bucket "$COVERAGE_BUCKET" --documents-bucket "$DOCUMENTS_BUCKET" || status=$?
if [ "$status" != 0 ] && [ "$status" != 3 ]; then
  exit "$status"
fi
if [ -n "${ARCHIVE_ONLY_QUEUE_URL:-}" ]; then
  ENGINE_VERSION="$pinned" python3 "$root/workers/archive_only_aws.py" dispatch --state "$state" --commit "$commit" \
    --run "${AWS_BATCH_JOB_ID:?}"
fi
exit "$status"
