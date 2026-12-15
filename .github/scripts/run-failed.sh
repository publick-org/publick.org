#!/usr/bin/env bash
# Opens an issue for a failed run of a workflow the scheduler starts (engine.yml, network.yml's daily runs,
# recordings.yml), or comments on the one already open: GitHub emails a failed run's notice to whoever started it,
# and the scheduler's GitHub App has no inbox. One issue for each workflow and cause, the cause being the jobs that
# failed, so a run that fails the same way again is a comment (at most one every COMMENT_HOURS), not another issue.
# A job is named by its id in the workflow; a matrix job, which GitHub lists by its towns ("gloucester-ma +3",
# "youtube (lynn-ma)"), by TOWN_JOB, with its towns in the issue's text rather than its title. Assigned to
# ALERT_ASSIGNEE, if it's set. The issue is closed by hand once the cause is fixed.
#
#   WORKFLOW="Network" JOBS="plan colors budget states aws home report prune" TOWN_JOB=towns \
#     .github/scripts/run-failed.sh
#
# Needs GH_TOKEN (issues: write, actions: read), GH_REPO, and GitHub's GITHUB_SERVER_URL, GITHUB_REPOSITORY,
# GITHUB_RUN_ID and GITHUB_RUN_ATTEMPT. NOW, a time date(1) reads, stands for the clock's (for tests).
set -euo pipefail

: "${WORKFLOW:?the workflow name}"
JOBS=" ${JOBS:-} "
TOWN_JOB=${TOWN_JOB:-towns}
COMMENT_HOURS=${COMMENT_HOURS:-6}
LABEL="run failed"
run_url="$GITHUB_SERVER_URL/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID"

# The jobs that failed, timed out, or were cancelled (a job past its timeout-minutes can be listed so), by name, a
# page of 100 at a time (a daily run can have more).
failed=""
page=1
while [ "$page" -le 10 ]; do
  # A list that can't be read names no job: the issue is still opened, for "the run".
  jobs=$(gh api "repos/$GITHUB_REPOSITORY/actions/runs/$GITHUB_RUN_ID/attempts/$GITHUB_RUN_ATTEMPT/jobs?per_page=100&page=$page") \
    || jobs='{"jobs": []}'
  failed+=$(jq -r '.jobs[] | select(.conclusion == "failure" or .conclusion == "timed_out" or .conclusion == "cancelled") | .name' <<< "$jobs")$'\n'
  [ "$(jq '.jobs | length' <<< "$jobs")" -lt 100 ] && break
  page=$((page + 1))
done
# Each job by its id: one of JOBS as it is, "youtube (lynn-ma)" as youtube, and any other name (a matrix job's
# towns) as TOWN_JOB, its towns kept for the text.
causes=() towns=()
while IFS= read -r name; do
  [ -n "$name" ] || continue
  id=${name%% (*}
  if [[ "$JOBS" == *" $id "* ]]; then
    causes+=("$id")
    if [ "$id" != "$name" ]; then towns+=("$name"); fi
  else
    causes+=("$TOWN_JOB")
    towns+=("$name")
  fi
done <<< "$failed"
cause=$(printf '%s\n' "${causes[@]}" | sed '/^$/d' | sort -u | paste -sd, - | sed 's/,/, /g')
cause=${cause:-the run}
which=""
if [ "${#towns[@]}" -gt 0 ]; then
  which=$(printf '%s\n' "${towns[@]}" | sort -u | head -20 | paste -sd';' - | sed 's/;/; /g')
  if [ "${#towns[@]}" -gt 20 ]; then which+="; and more"; fi
  which=" (jobs: $which)"
fi
title="$WORKFLOW failed: $cause"

gh label create "$LABEL" --color B60205 --description "A run the scheduler started failed" --force >/dev/null
number=$(gh issue list --label "$LABEL" --state open --limit 200 --json number,title \
  | jq -r --arg title "$title" '[.[] | select(.title == $title)][0].number // empty')
if [ -n "$number" ]; then
  # A comment at most every COMMENT_HOURS: a run started every 20 minutes that keeps failing isn't an email each time.
  last=$(gh issue view "$number" --json comments,createdAt --jq '(.comments | last | .createdAt) // .createdAt')
  if [ -n "$last" ] && [ $(( $(date -d "${NOW:-now}" +%s) - $(date -d "$last" +%s) )) -lt $(( COMMENT_HOURS * 3600 )) ]; then
    echo "Issue #$number has a comment from the last $COMMENT_HOURS hours: none added for $run_url"
    exit 0
  fi
  gh issue comment "$number" --body "Failed again$which: $run_url"
else
  body=$(printf '%s\n\n%s\n\n%s' "The $WORKFLOW workflow failed ($cause)$which: $run_url" \
    "A run the scheduler starts sends no failure email (GitHub sends it to whoever started the run). Later runs that fail the same way comment here." \
    "Close this once the cause is fixed.")
  # An assignee who can't be assigned (a login changed, or without access) mustn't cost the issue.
  gh issue create --title "$title" --label "$LABEL" ${ALERT_ASSIGNEE:+--assignee "$ALERT_ASSIGNEE"} --body "$body" \
    || gh issue create --title "$title" --label "$LABEL" --body "$body"
fi
