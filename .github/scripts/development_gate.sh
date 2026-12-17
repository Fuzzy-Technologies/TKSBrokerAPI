#!/usr/bin/env bash
# Dispatch must be intentional, exclusive and bound to the release owner's exact develop revision.
set -euo pipefail

[[ "$GITHUB_EVENT_NAME" == workflow_dispatch && "$GITHUB_RUN_ATTEMPT" == 1 ]]
[[ "$GITHUB_REPOSITORY" == Fuzzy-Technologies/TKSBrokerAPI && "$GITHUB_REF" == refs/heads/develop ]]
[[ "$GITHUB_ACTOR_ID" == 7660870 && "$GITHUB_ACTOR" == "$GITHUB_TRIGGERING_ACTOR" ]]
[[ "$DEVELOPMENT_SHA" =~ ^[0-9a-f]{40}$ && "$DEVELOPMENT_SHA" == "$GITHUB_SHA" ]]
[[ "$PUBLISH_DEVELOPMENT" == true && "$OTHER_MODE" == false && -z "$RELEASE_SHA" ]]
current=$(gh api "repos/$GITHUB_REPOSITORY/git/ref/heads/develop" --jq .object.sha)
[[ "$current" == "$DEVELOPMENT_SHA" ]] || { echo "develop has advanced. Review the new head." >&2; exit 1; }
