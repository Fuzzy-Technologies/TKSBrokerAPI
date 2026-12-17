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

check_cli_failure() {
    local expected="$1" symbol="$2" status=0
    shift 2
    docker run --rm --network none "$image" "$@" >"$output/report" 2>"$output/report.err" || status=$?
    test "$status" -eq "$expected"
    test ! -s "$output/report"
    test "$(wc -l < "$output/report.err")" -eq 1
    grep -q "^$expected $symbol " "$output/report.err"
    if grep -Eq 'Traceback|private-input' "$output/report.err"; then
        exit 1
    fi
}

check_cli_failure 9 PLATFORM_IO_ERROR overview /missing-snapshot.json
check_cli_failure 2 PLATFORM_USAGE --invalid-private-input
check_cli_failure 5 PLATFORM_CREDENTIALS_MISSING --sandbox --accounts
