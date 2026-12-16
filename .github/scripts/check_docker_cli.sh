#!/usr/bin/env bash
# Check the installed entry point in a fresh container for each invocation.
set -euo pipefail

if [[ "${1:-}" == --wheel ]]; then
    wheel=${2:?Candidate wheel required}
    filename=$(basename "$wheel")
    version=${filename#tksbrokerapi-}
    version=${version%%-*}
    image="tksbrokerapi:candidate"
    docker build --build-arg TKS_WHEEL="$filename" -f deploy/Dockerfile -t "$image" "$(dirname "$wheel")"
else
    image=${1:?Docker image required}
    version=${2:?Expected package version required}
fi
output=$(mktemp -d)
trap 'rm -rf "$output"' EXIT

for option in version help; do
    status=0
    docker run --rm "$image" "--$option" >"$output/$option" 2>"$output/$option.err" || status=$?
    cat "$output/$option.err" >&2
    test "$status" -eq 0
    test ! -s "$output/$option.err"
done
cat "$output/version"
printf '⚙️ TKSBrokerAPI Platform by Fuzzy Technologies, v%s\n\nTechnologies · Knowledge · Science\n' "$version" >"$output/expected"
diff -u "$output/expected" "$output/version"
if grep -E 'SyntaxWarning:|Traceback \(most recent call last\):' "$output/help"; then
    exit 1
fi
grep -Fq -- '--sandbox' "$output/help"
echo "Fresh containers passed --version and --help with empty stderr."

status=0
docker run --rm --network none "$image" overview /missing-snapshot.json \
    >"$output/report" 2>"$output/report.err" || status=$?
test "$status" -eq 9
test ! -s "$output/report"
grep -q '^9 PLATFORM_IO_ERROR ' "$output/report.err"
