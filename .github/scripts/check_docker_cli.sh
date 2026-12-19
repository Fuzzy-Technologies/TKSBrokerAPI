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

# Discovery must run without a terminal, credentials or provider connectivity.
docker run --rm --network none "$image" --connectors --provider t-invest --sandbox \
    >"$output/profile" 2>"$output/profile.err"
test ! -s "$output/profile.err"
python3 - "$output/profile" <<'PY'
import json
import sys
from pathlib import Path

profile = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
expected = {
    "provider": "t-invest",
    "environment": "sandbox",
    "capabilities": ["market_data", "instruments", "portfolio", "streaming"],
    "operations": [
        "list_bonds", "read_bond", "read_bond_asset", "read_portfolio",
        "read_option", "read_trading_schedule", "check_stream", "subscribe",
    ],
}

if profile != expected:
    raise SystemExit("Unexpected T-Invest sandbox connector profile")
PY

# Compare the installed Python API with the image's own CLI without allocating a TTY.
docker run --rm --network none -i --entrypoint python "$image" -I - "$version" <<'PY'
import json
import subprocess
import sys

from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.guide import OperationIndex

for topic, status in (("portfolio", "available"), ("read_order_book", "unsupported"), ("missing", "unknown_operation")):
    guide = OperationIndex("t-invest", Environment.SANDBOX, topic)
    cli = subprocess.run(
        ["tksbrokerapi", "guide", "--provider", "t-invest", "--sandbox", topic],
        capture_output=True, input="", text=True, check=True, timeout=30,
    )

    if guide["package_version"] != sys.argv[1] or guide["status"] != status or cli.stderr or json.loads(cli.stdout) != guide:
        raise SystemExit(f"Installed Python and CLI guide disagree on {topic}")
PY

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

check_cli_failure 2 PLATFORM_USAGE --connectors --provider missing
check_cli_failure 9 PLATFORM_IO_ERROR overview /missing-snapshot.json
check_cli_failure 2 PLATFORM_USAGE --invalid-private-input
check_cli_failure 5 PLATFORM_CREDENTIALS_MISSING --sandbox --accounts
