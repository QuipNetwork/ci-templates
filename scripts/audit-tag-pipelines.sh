#!/usr/bin/env bash
# Find projects where a stable tag would get no pipeline, so the gate never runs.
#
# GitLab creates no pipeline when every matching job is in .pre or .post. For each
# project in the group that includes the dependency gate, this script asks the CI
# lint API to simulate the default-branch config on the newest stable tag.
#
# Usage: scripts/audit-tag-pipelines.sh [group]   (default group: quip.network)
# Needs: glab (authenticated), jq.
# Exit status: 0 if every checked project gets a tag pipeline, 1 if any does not.
set -euo pipefail

group=${1:-quip.network}
stable='^([A-Za-z][A-Za-z0-9_]*-)*v?[0-9]+\.[0-9]+\.[0-9]+$'
status=0

projects=$(glab api --paginate "groups/${group//\//%2F}/projects?include_subgroups=true&archived=false&per_page=100" |
  jq -r '.[] | select(.default_branch != null) | [.id, .path_with_namespace, .default_branch] | @tsv')

while IFS=$'\t' read -r id project branch; do
  merged=$(glab api "projects/$id/ci/lint?content_ref=$branch" </dev/null 2>/dev/null |
    jq -r '.merged_yaml // empty') || {
    printf 'ERROR  %s: CI lint request failed\n' "$project"
    status=1
    continue
  }
  if [ -z "$merged" ]; then
    printf 'ERROR  %s: lint returned no merged_yaml\n' "$project"
    status=1
    continue
  fi
  grep -q 'dep-gate check' <<<"$merged" || continue

  tag=$(glab api --paginate "projects/$id/repository/tags?per_page=100" </dev/null |
    jq -rs --arg re "$stable" '[.[][] | select(.name | test($re))][0].name // empty') || {
    printf 'ERROR  %s: tag list request failed\n' "$project"
    status=1
    continue
  }
  if [ -z "$tag" ]; then
    printf 'SKIP   %s: no stable tag to simulate\n' "$project"
    continue
  fi

  content=$(glab api "projects/$id/repository/files/.gitlab-ci.yml/raw?ref=$branch" </dev/null)
  result=$(jq -n --arg c "$content" --arg r "$tag" '{content: $c, dry_run: true, ref: $r}' |
    glab api -X POST "projects/$id/ci/lint" -H 'Content-Type: application/json' --input -)
  if jq -e '.errors | any(test("would have been empty"))' <<<"$result" >/dev/null; then
    printf 'EMPTY  %s: a stable tag such as %s gets no pipeline\n' "$project" "$tag"
    status=1
  elif jq -e '.valid' <<<"$result" >/dev/null; then
    printf 'OK     %s\n' "$project"
  else
    printf 'ERROR  %s: %s\n' "$project" "$(jq -r '.errors | join("; ")' <<<"$result")"
    status=1
  fi
done <<<"$projects"

exit "$status"
