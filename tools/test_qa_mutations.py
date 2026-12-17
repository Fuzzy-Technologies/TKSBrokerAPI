"""Check mutation verdicts against synthetic pytest reports without spawning a subprocess."""

import subprocess
from pathlib import Path
from unittest.mock import patch

import check_qa_mutations as qa
import pytest

SUITE = ("tests/test_order_prices.py",)
EXPECTED = "ValueError: quotation is off the tick grid"
CASE = '<testcase classname="tests.test_order_prices" name="test_OffGrid">{}</testcase>'


@pytest.mark.parametrize(("cases", "exit_code", "status"), [
    pytest.param(CASE.format(""), 0, "passed", id="clean-baseline"),
    pytest.param(CASE.format("") * 2, 0, "error", id="duplicate-identity"),
    pytest.param('<testcase classname="" name="test_OffGrid"/>', 0, "error", id="empty-class"),
    pytest.param('<testcase classname="tests.test_order_prices" name=""/>', 0, "error", id="empty-name"),
    pytest.param(CASE.format("<skipped/>"), 0, "skipped", id="skipped"),
    pytest.param(CASE.format(f'<failure message="{EXPECTED} for SELL"/>'), 1, "killed", id="expected-prefix"),
    pytest.param(CASE.format('<failure message="AssertionError: fixture missing"/>'), 1, "error", id="unrelated-assertion"),
])
def test_MutationVerdict(tmp_path: Path, cases: str, exit_code: int, status: str) -> None:
    """Only a matching failure from unambiguous test identities can detect the selected defect."""

    def Run(command: list[str], *, cwd: Path, **options: object) -> subprocess.CompletedProcess[str]:
        """Emit the same report shape as pytest in the requested checkout."""

        report = f"<testsuites><testsuite>{cases}</testsuite></testsuites>"
        (cwd / "pytest.xml").write_text(report, encoding="utf-8")

        return subprocess.CompletedProcess(command, exit_code, "", "")

    with patch.object(subprocess, "run", side_effect=Run):
        result = qa._RunTests(tmp_path, SUITE, EXPECTED)

    assert result.status == status, f"Incorrect mutation verdict for {cases}: {result.detail}"


def test_MutationTimeout(tmp_path: Path) -> None:
    """A timed-out probe cannot establish whether the mutation was detected."""

    with patch.object(subprocess, "run", side_effect=subprocess.TimeoutExpired("pytest", 30)):
        result = qa._RunTests(tmp_path, SUITE, EXPECTED)

    assert result.status == "timeout" and "timed out" in result.detail, "Timeout lost its diagnostic"


@pytest.mark.parametrize(("target", "original", "replacement", "status"), [
    pytest.param("missing.py", "lots", "shares", "invalid", id="missing-file"),
    pytest.param("order.py", "shares", "lots", "invalid", id="stale-fragment"),
    pytest.param("order.py", "1", "2", "invalid", id="ambiguous-fragment"),
    pytest.param("order.py", "lots", ")", "invalid", id="syntax-error"),
    pytest.param("order.py", "lots", "lots", "equivalent", id="unchanged-source"),
])
def test_MutationPreflight(
    tmp_path: Path, target: str, original: str, replacement: str, status: str,
) -> None:
    """Keep broken and unchanged substitutions out of the functional results."""

    def Snapshot(source: Path, destination: Path, tests: tuple[str, ...]) -> None:
        """Create a minimal, compilable source with a repeated literal."""

        (destination / "order.py").write_text("lots = 1\nprice = 1\n", encoding="utf-8")

    probe = qa.Mutation(target, SUITE, original, replacement, EXPECTED)

    with patch.object(qa, "_Snapshot", side_effect=Snapshot), patch.object(qa, "_RunTests") as run:
        result = qa._Probe(tmp_path, SUITE, probe)

    run.assert_not_called()
    assert result.status == status and not result.cases, f"Unexpected substitution verdict: {result}"


def test_OrderMutationRejectsUnrelatedFailure(tmp_path: Path) -> None:
    """A fixture failure must not count as detection of an order quantity defect."""

    probe = qa.MUTATIONS["buy-limit-two-lots"]
    case = CASE.format('<failure message="AssertionError: Unrelated fixture expired"/>')
    (tmp_path / "pytest.xml").write_text(f"<testsuite>{case}</testsuite>", encoding="utf-8")

    with patch.object(subprocess, "run", return_value=subprocess.CompletedProcess([], 1)):
        result = qa._RunTests(tmp_path, probe.tests, probe.functional_error)

    assert result.status == "error" and "Unrelated fixture" in result.detail, "Unrelated failure accepted as a kill"
