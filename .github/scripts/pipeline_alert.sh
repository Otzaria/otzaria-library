#!/usr/bin/env bash
# pipeline_alert.sh <title> <body file>: keep exactly one open issue with this title in
# step with the body. New body: open. Changed: update and comment, so watchers are
# notified. Unchanged: silent. Missing or empty: close.
set -euo pipefail
title=$1 file=$2 repo=$GITHUB_REPOSITORY
run_url="${GITHUB_SERVER_URL:-https://github.com}/$repo/actions/runs/$GITHUB_RUN_ID"
found=$(gh issue list -R "$repo" --state open --author app/github-actions --limit 100 --json number,title,body)
number=$(TITLE="$title" jq -r 'map(select(.title==env.TITLE)) | .[0].number // empty' <<< "$found")
if [ ! -s "$file" ]; then
  [ -z "$number" ] || gh issue close "$number" -R "$repo" --comment "הבעיה נפתרה ($run_url)."
elif [ -z "$number" ]; then
  gh issue create -R "$repo" --title "$title" --body-file "$file"
elif [ "$(jq -r --argjson n "$number" '.[] | select(.number==$n) | .body' <<< "$found" | tr -d '\r')" != "$(cat "$file")" ]; then
  gh issue edit "$number" -R "$repo" --body-file "$file"
  gh issue comment "$number" -R "$repo" --body "המצב השתנה, והפירוט למעלה עודכן ($run_url)."
fi
