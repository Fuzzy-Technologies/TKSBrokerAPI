#!/usr/bin/env bash
# Query public registry manifests independently of the local Docker cache.
set -euo pipefail

image=tim55667757/tksbrokerapi
[[ "$RELEASE_VERSION" =~ ^2\.0\.dev[1-9][0-9]*$ ]]
tagged="$image:$RELEASE_VERSION"
candidate=tksbrokerapi:candidate

registry_manifest() {
    local token headers status attempt
    token=$(curl -fsS --max-time 30 "https://auth.docker.io/token?service=registry.docker.io&scope=repository:$image:pull" | jq -er .token)
    for attempt in {1..7}; do
        headers=$(curl -sSI --max-time 30 -H "Authorization: Bearer $token" \
            -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json' \
            "https://registry-1.docker.io/v2/$image/manifests/$1")
        status=$(awk '/^HTTP\// {code=$2} END {print code}' <<< "$headers" | tr -d '\r')
        if [[ "$status" != 404 || "$2" == absent || "$attempt" == 7 ]]; then break; fi
        sleep 5
    done
    if [[ "$2" == absent ]]; then
        [[ "$status" == 404 ]] || { echo "Cannot confirm an unused Docker tag (HTTP $status)." >&2; return 1; }
    else
        [[ "$status" == 200 ]] || { echo "Expected a public Docker manifest (HTTP $status)." >&2; return 1; }
        awk 'tolower($1)=="docker-content-digest:" {print $2}' <<< "$headers" | tr -d '\r' | grep -Ex 'sha256:[a-f0-9]{64}'
    fi
}

case "$1" in
    preflight)
        registry_manifest "$RELEASE_VERSION" absent
        original=$(registry_manifest latest present)
        echo "latest=$original" >> "$GITHUB_OUTPUT"
        echo "Original latest digest $original"
        ;;
    publish)
        [[ "$ORIGINAL_LATEST" =~ ^sha256:[a-f0-9]{64}$ ]]
        [[ "$(registry_manifest latest present)" == "$ORIGINAL_LATEST" ]]
        registry_manifest "$RELEASE_VERSION" absent
        identity=$(docker image inspect --format '{{.Id}}' "$candidate")
        [[ "$identity" =~ ^sha256:[a-f0-9]{64}$ ]]
        docker tag "$candidate" "$tagged"
        docker push "$tagged"
        digest=$(registry_manifest "$RELEASE_VERSION" present)
        echo "digest=$digest" >> "$GITHUB_OUTPUT"
        echo "identity=$identity" >> "$GITHUB_OUTPUT"
        echo "Published $tagged at $digest from image $identity"
        ;;
    verify)
        [[ "$DIGEST" =~ ^sha256:[a-f0-9]{64}$ && "$IDENTITY" =~ ^sha256:[a-f0-9]{64}$ ]]
        [[ "$(registry_manifest "$RELEASE_VERSION" present)" == "$DIGEST" ]]
        [[ "$(registry_manifest latest present)" == "$ORIGINAL_LATEST" ]]
        docker pull "$image@$DIGEST"
        [[ "$(docker image inspect --format '{{.Id}}' "$image@$DIGEST")" == "$IDENTITY" ]]
        bash "$(dirname "$0")/check_docker_cli.sh" "$image@$DIGEST" "$RELEASE_VERSION"
        echo "Verified $tagged at $DIGEST. Unchanged latest digest $ORIGINAL_LATEST"
        ;;
    *) exit 2 ;;
esac
