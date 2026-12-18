#!/usr/bin/env bash
# Query public registry manifests independently of the local Docker cache.
set -euo pipefail

image=tim55667757/tksbrokerapi
mode=${1:-}
case "$mode" in
    preflight|publish|verify) [[ "$RELEASE_VERSION" =~ ^2\.0\.dev[1-9][0-9]*$ ]] ;;
    stable-preflight|stable-publish) [[ "$RELEASE_VERSION" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] ;;
    *) exit 2 ;;
esac
tagged="$image:$RELEASE_VERSION"
candidate=tksbrokerapi:candidate

registry_manifest() {
    local token headers status attempt digest
    token=$(curl -fsS --max-time 30 "https://auth.docker.io/token?service=registry.docker.io&scope=repository:$image:pull" | jq -er .token) || return
    for attempt in {1..7}; do
        headers=$(curl -sSI --max-time 30 -H "Authorization: Bearer $token" \
            -H 'Accept: application/vnd.oci.image.index.v1+json, application/vnd.oci.image.manifest.v1+json, application/vnd.docker.distribution.manifest.list.v2+json, application/vnd.docker.distribution.manifest.v2+json' \
            "https://registry-1.docker.io/v2/$image/manifests/$1") || return
        status=$(awk '/^HTTP\// {code=$2} END {print code}' <<< "$headers" | tr -d '\r')
        if [[ "$status" != 404 || "$2" == absent || "$attempt" == 7 ]]; then break; fi
        sleep 5
    done
    if [[ "$2" == absent ]]; then
        [[ "$status" == 404 ]] || { echo "Cannot confirm an unused Docker tag (HTTP $status)." >&2; return 1; }
    else
        [[ "$status" == 200 ]] || { echo "Expected a public Docker manifest (HTTP $status)." >&2; return 1; }
        digest=$(awk 'tolower($1)=="docker-content-digest:" {print $2}' <<< "$headers" | tr -d '\r') || return
        [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]] || { echo 'Expected one public Docker manifest digest.' >&2; return 1; }
        printf '%s\n' "$digest"
    fi
}

require_manifest() {
    local observed
    observed=$(registry_manifest "$1" present) || return
    [[ "$observed" == "$2" ]] || { echo "The public Docker tag $1 changed." >&2; return 1; }
}

verify_image() {
    local pinned="$image@$1" observed
    docker pull "$pinned"
    observed=$(docker image inspect --format '{{.Id}}' "$pinned")
    [[ "$observed" == "$2" ]]
    bash "$(dirname "$0")/check_docker_cli.sh" "$pinned" "$RELEASE_VERSION"
}

case "$mode" in
    preflight|stable-preflight)
        registry_manifest "$RELEASE_VERSION" absent
        original=$(registry_manifest latest present)
        echo "latest=$original" >> "$GITHUB_OUTPUT"
        echo "Original latest digest $original"
        ;;
    publish)
        [[ "$ORIGINAL_LATEST" =~ ^sha256:[a-f0-9]{64}$ ]]
        require_manifest latest "$ORIGINAL_LATEST"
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
        require_manifest "$RELEASE_VERSION" "$DIGEST"
        require_manifest latest "$ORIGINAL_LATEST"
        verify_image "$DIGEST" "$IDENTITY"
        echo "Verified $tagged at $DIGEST. Unchanged latest digest $ORIGINAL_LATEST"
        ;;
    stable-publish)
        [[ "$ORIGINAL_LATEST" =~ ^sha256:[a-f0-9]{64}$ ]]
        identity=$(docker image inspect --format '{{.Id}}' "$candidate")
        [[ "$identity" =~ ^sha256:[a-f0-9]{64}$ ]]
        require_manifest latest "$ORIGINAL_LATEST"
        registry_manifest "$RELEASE_VERSION" absent
        docker tag "$candidate" "$tagged"
        pushed=$(docker push "$tagged")
        printf '%s\n' "$pushed"
        digest=$(awk -v tag="$RELEASE_VERSION:" '$1 == tag && $2 == "digest:" {print $3}' <<< "$pushed")
        [[ "$digest" =~ ^sha256:[a-f0-9]{64}$ ]]
        require_manifest "$RELEASE_VERSION" "$digest"
        verify_image "$digest" "$identity"
        require_manifest "$RELEASE_VERSION" "$digest"
        require_manifest latest "$ORIGINAL_LATEST"
        docker tag "$image@$digest" "$image:latest"
        docker push "$image:latest"
        require_manifest "$RELEASE_VERSION" "$digest"
        require_manifest latest "$digest"
        echo "Verified $tagged and latest at $digest from image $identity"
        ;;
esac
