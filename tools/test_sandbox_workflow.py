"""Replay the exact sandbox status filter with a synthetic command and no credentials."""

import os
import subprocess
from pathlib import Path
from textwrap import dedent

import pytest

WORKFLOW = Path(__file__).resolve().parents[1] / ".github/workflows/python-package-ci-cd.yml"
SKIP = "PASS_SANDBOX_SKIP_USER_INFO_MULTI_ACCOUNT"


@pytest.mark.parametrize(("ref", "attempt", "conflict", "allowed"), [
    ("refs/heads/develop", "1", "false", True),
    ("refs/heads/feature/example", "1", "false", False),
    ("refs/heads/integration/2.0", "1", "false", False),
    ("refs/heads/master", "1", "false", False),
    ("refs/tags/develop", "1", "false", False),
    ("", "1", "false", False),
    ("refs/heads/develop", "2", "false", False),
    ("refs/heads/develop", "", "false", False),
    ("refs/heads/develop", "1", "true", False),
    ("refs/heads/develop", "1", "", False),
])
def test_TradeRequiresANewExclusiveDevelopDispatch(tmp_path, ref, attempt, conflict, allowed):
    """Run the first workflow step with synthetic contexts and verify its exit status."""

    source = WORKFLOW.read_text(encoding="utf-8").split("\n  sandbox-accounts:\n", 1)[1]
    job = source.split("\n\n  publish:", 1)[0]
    first = job.split("\n    steps:\n", 1)[1].split("\n      - ", 1)[0]
    setup, script = first.split("\n        run: |\n", 1)

    assert "secrets." not in first
    assert "if: inputs.sandbox_trade" in setup, "The guard must leave read-only acceptance available"

    for field in ("sandbox_accounts", "publish_development", "publish_release", "development_sha", "release_sha"):
        assert f"inputs.{field}" in setup, "A competing mode is invisible to the guard"

    result = subprocess.run(
        ["bash", "-euo", "pipefail", "-c", dedent(script)], cwd=tmp_path, text=True, capture_output=True, check=False,
        env={"PATH": os.environ["PATH"], "GITHUB_REF": ref, "GITHUB_RUN_ATTEMPT": attempt, "CONFLICTING_MODE": conflict},
    )
    assert result.returncode == int(not allowed), "Unexpected sandbox trading authorization"
    assert result.stdout == result.stderr == "", "The authorization check disclosed dispatch context"


@pytest.mark.parametrize(("trade", "output", "code", "expected"), [
    ("false", "unexpected", 1, "PASS"),
    ("", "unexpected", 1, "FAIL"),
    ("TRUE", "unexpected", 1, "FAIL"),
    ("true", "PASS_SANDBOX\\n", 0, "PASS_SANDBOX"),
    ("true", SKIP + "\\n", 0, SKIP),
    ("true", "PASS_SANDBOX\\n", 1, "FAIL"),
    ("true", "PASS_SANDBOX\\n\\n", 0, "FAIL"),
    ("true", "PASS_SANDBOX\\0\\n", 0, "FAIL"),
    ("true", "private\\nPASS_SANDBOX\\n", 0, "FAIL"),
    ("true", "PASS_SANDBOX\\nprivate\\n", 0, "FAIL"),
    ("true", "::warning::private\\n", 0, "FAIL"),
    ("true", "", 0, "FAIL"),
])
def test_OnlyPublicSandboxStatusEscapes(tmp_path, trade, output, code, expected):
    """Match complete bytes and successful exit together. Never echo untrusted output."""

    source = WORKFLOW.read_text(encoding="utf-8")
    start = source.index('          if [[ "$SANDBOX_TRADE" == true ]]')
    script = dedent(source[start:source.index("\n\n  publish:", start)])
    stub = """
python() {
  echo private >&2
  printf '%b' "$OUTPUT"
  return "$STATUS"
}
"""
    result = subprocess.run(
        ["bash", "-e", "-o", "pipefail", "-c", stub + script], cwd=tmp_path, text=True, capture_output=True, check=False,
        env={
            "PATH": os.environ["PATH"], "SANDBOX_TRADE": trade, "OUTPUT": output,
            "STATUS": str(code), "GITHUB_WORKSPACE": str(tmp_path),
        },
    )
    assert result.returncode == int(expected == "FAIL"), "The sandbox gate used an incorrect exit status"
    assert result.stdout == expected + "\n" and not result.stderr, "Unexpected sandbox output escaped the filter"
