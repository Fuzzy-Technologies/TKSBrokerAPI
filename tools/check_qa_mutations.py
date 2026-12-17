"""Reproduce the offline QA mutation checks in temporary copies of this checkout.

Usage: python tools/check_qa_mutations.py [mutation]
Use --help to list cases. The project's existing test environment is required.
Exit 0 means every selected mutation was detected after a clean baseline run.
"""

import argparse
import os
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from xml.etree import ElementTree


@dataclass(frozen=True)
class Mutation:
    """Replace exactly one source fragment and run its offline tests."""

    source: str
    tests: tuple[str, ...]
    original: str
    replacement: str
    functional_error: str = "AssertionError:"


FINANCE = "tksbrokerapi/cost_basis.py"
FINANCE_TESTS = ("tests/test_cost_basis.py", "tests/test_execution_cost_basis_integration.py")
OVERVIEW = "tksbrokerapi/overview.py"
OVERVIEW_TESTS = ("tests/test_overview.py",)
BROKER = "tksbrokerapi/TKSBrokerAPI.py"
ORDER_PRICE_TESTS = ("tests/test_order_prices.py",)
QUANTUM_ERROR = "tksbrokerapi.cost_basis.UnresolvedBasis: a cash component is not representable"
POLICY = "tksbrokerapi/TradeRoutines.py"
POLICY_TESTS = (
    "tests/test_TradeRoutines.py::TestTradeRoutinesMethods::test_CanOpenPositive",
    "tests/test_TradeRoutines.py::TestTradeRoutinesMethods::test_CanClosePositive",
)
MUTATIONS = {
    "open-high-risk": Mutation(
        POLICY, POLICY_TESTS,
        "[False, False, False, False, False],  # High",
        "[False, False, False, False, True],   # High",
    ),
    "close-neutral": Mutation(
        POLICY, POLICY_TESTS,
        "[True, True, False, False, False],    # Med",
        "[True, True, True, False, False],     # Med",
    ),
    "fee-one-remainder": Mutation(FINANCE, FINANCE_TESTS, "order[:remainder]", "order[:min(1, remainder)]"),
    "fee-float-floor": Mutation(
        FINANCE, FINANCE_TESTS,
        "minor * weight // total for weight in weights",
        "int(minor * weight / total) for weight in weights",
    ),
    "fee-fill-cent": Mutation(
        FINANCE, FINANCE_TESTS,
        "tuple(row.posting.units for row in rows), quantum)",
        'tuple(row.posting.units for row in rows), Decimal("0.01"))',
        QUANTUM_ERROR,
    ),
    "fee-exit-cent": Mutation(
        FINANCE, FINANCE_TESTS,
        "fee, fee_left = _Take(row.fee, units, row.units, quantum)",
        'fee, fee_left = _Take(row.fee, units, row.units, Decimal("0.01"))',
        QUANTUM_ERROR,
    ),
    "fee-last-charge": Mutation(
        FINANCE, FINANCE_TESTS,
        "fees.get(movement.posting.order_key, Decimal(0)), movement.amount.copy_abs(),",
        "Decimal(0), movement.amount.copy_abs(),",
    ),
    "fee-last-source": Mutation(
        FINANCE, FINANCE_TESTS,
        "fee_sources.setdefault(movement.posting.order_key, set()).update(movement.source_ids)",
        "fee_sources[movement.posting.order_key] = set(movement.source_ids)",
    ),
    "fee-reverse-ties": Mutation(
        FINANCE, FINANCE_TESTS,
        "minor * weights[index] % total), index)",
        "minor * weights[index] % total), -index)",
    ),
    "fee-heaviest-first": Mutation(
        FINANCE, FINANCE_TESTS,
        "minor * weights[index] % total), index)",
        "weights[index]), index)",
    ),
    "overview-unsigned-total": Mutation(
        OVERVIEW, OVERVIEW_TESTS,
        "known = _Sum(row.value for row in positions",
        "known = _Sum(row.value.copy_abs() for row in positions",
    ),
    "overview-unsigned-bucket": Mutation(
        OVERVIEW, OVERVIEW_TESTS,
        "total = _Sum(values)",
        "total = _Sum(value.copy_abs() for value in values)",
    ),
    "overview-nav-only": Mutation(
        OVERVIEW, OVERVIEW_TESTS,
        "known == nav and all(row.value is not None for row in positions)",
        "known == nav",
    ),
    "overview-partial-bucket": Mutation(
        OVERVIEW, OVERVIEW_TESTS,
        "_Sum(values) if len(values) == len(members) else None",
        "_Sum(values) if values else None",
    ),
    "fx-first-receipt": Mutation(
        "tksbrokerapi/exit_profit.py", ("tests/test_exit_profit.py",),
        "rate = receipt.fx or identity",
        "rate = basis.receipts[0].fx or identity",
    ),
    "futures-absolute-move": Mutation(
        "tksbrokerapi/futures_settlement.py", ("tests/test_futures_settlement.py",),
        "(period.price.value - price.value) / period.tick.value",
        "abs(period.price.value - price.value) / period.tick.value",
    ),
    "cli-depth-cap": Mutation(
        BROKER, ("tests/test_cli_patch.py",),
        'parser.add_argument("--depth", type=int, default=1,',
        'parser.add_argument("--depth", type=lambda raw: min(int(raw), 2), default=1,',
    ),
    "buy-limit-two-lots": Mutation(
        BROKER, ORDER_PRICE_TESTS,
        'return self.Order(operation="Buy", orderType="Limit", lots=lots, targetPrice=targetPrice)',
        'return self.Order(operation="Buy", orderType="Limit", lots=1 if lots == 2 else lots, targetPrice=targetPrice)',
    ),
    "cli-sell-limit-side": Mutation(
        BROKER, ORDER_PRICE_TESTS,
        "trader.SellLimit(lots=command_lots, targetPrice=Decimal(args.sell_limit[1]))",
        "trader.BuyLimit(lots=command_lots, targetPrice=Decimal(args.sell_limit[1]))",
    ),
    "sell-limit-float-price": Mutation(
        BROKER, ORDER_PRICE_TESTS,
        'return self.Order(operation="Sell", orderType="Limit", lots=lots, targetPrice=targetPrice)',
        'return self.Order(operation="Sell", orderType="Limit", lots=lots, targetPrice=float(targetPrice))',
        "ValueError: quotation is off the tick grid",
    ),
}


@dataclass(frozen=True)
class Result:
    """Record a complete pytest outcome and the observed testcase identities."""

    status: str
    detail: str
    cases: tuple[tuple[str, str], ...] = ()


def _Snapshot(source: Path, target: Path, tests: tuple[str, ...]) -> None:
    """Copy package inputs and the selected suites into a private directory."""

    shutil.copytree(source / "tksbrokerapi", target / "tksbrokerapi", ignore=shutil.ignore_patterns("__pycache__"))
    (target / "tests").mkdir()

    files = dict.fromkeys(test.partition("::")[0] for test in tests)

    for path in ("pytest.ini", "tests/conftest.py", *files):
        shutil.copyfile(source / path, target / path)


def _RunTests(root: Path, tests: tuple[str, ...], functional_error: str) -> Result:
    """Use pytest's structured report to distinguish a regression from a broken run."""

    env = {key: value for key, value in os.environ.items() if not key.startswith(("PYTEST_", "TKS_"))}
    env["PYTEST_DISABLE_PLUGIN_AUTOLOAD"] = "1"
    command = [
        sys.executable, "-I", "-B", "-m", "pytest", "-p", "pytest_socket", "-p", "no:cacheprovider",
        "--disable-socket", "-q", "--tb=short", "--basetemp=pytest-tmp", "--junitxml=pytest.xml", *tests,
    ]

    try:
        process = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=30, check=False)

    except subprocess.TimeoutExpired:
        return Result("error", "pytest timed out after 30 seconds")

    try:
        report = ElementTree.parse(root / "pytest.xml")

    except (OSError, ElementTree.ParseError):
        return Result("error", f"pytest exit {process.returncode} with no readable report\n{process.stderr.strip()}")

    testcases = report.findall(".//testcase")
    cases = tuple(sorted((case.get("classname", ""), case.get("name", "")) for case in testcases))
    errors = report.findall(".//error")

    if errors or process.returncode not in (0, 1) or not cases:
        details = [error.get("message", "") for error in errors]

        return Result("error", f"pytest exit {process.returncode}: {', '.join(details) or process.stdout.strip()}")

    skipped = report.findall(".//skipped")

    if skipped:
        return Result("skipped", f"{len(skipped)} test cases skipped or xfailed", cases)

    failures = [
        (case.get("name", ""), failure.get("message", ""))
        for case in testcases
        for failure in case.findall("failure")
    ]

    if process.returncode == 0 and not failures:
        return Result("passed", f"{len(cases)} passed", cases)

    if process.returncode == 1 and failures:
        unexpected = next((
            (name, message) for name, message in failures
            if not message.startswith(("AssertionError:", functional_error))
        ), None)

        if unexpected is not None:
            name, message = unexpected

            return Result("error", f"unexpected test failure in {name}: {message}", cases)

        name, message = failures[0]

        return Result("killed", f"{len(failures)} functional failures, first in {name}: {message.splitlines()[0]}", cases)

    return Result("error", "pytest exit code and testcase report disagree", cases)


def _Probe(snapshot: Path, tests: tuple[str, ...], mutation: Mutation | None = None) -> Result:
    """Run a baseline or one validated mutant in a clean, disposable copy."""

    with TemporaryDirectory(prefix="tks-qa-run-") as directory:
        root = Path(directory)
        _Snapshot(snapshot, root, tests)
        functional_error = "AssertionError:"

        if mutation is not None:
            target = root / mutation.source
            source = target.read_text(encoding="utf-8")
            count = source.count(mutation.original)

            if count != 1:
                return Result("error", f"expected one substitution target in {mutation.source}, found {count}")

            target.write_text(source.replace(mutation.original, mutation.replacement, 1), encoding="utf-8")
            functional_error = mutation.functional_error

        return _RunTests(root, tests, functional_error)


def Main() -> int:
    """Require green baselines and a functional failure for every selected mutant."""

    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("mutation", nargs="?", choices=tuple(MUTATIONS), help="restrict the run to one mutation")
    selected = parser.parse_args().mutation
    mutations = {selected: MUTATIONS[selected]} if selected else MUTATIONS
    suites = tuple(dict.fromkeys(mutation.tests for mutation in mutations.values()))
    source = Path(__file__).resolve().parents[1]

    try:
        with TemporaryDirectory(prefix="tks-qa-input-") as directory:
            snapshot = Path(directory)
            _Snapshot(source, snapshot, tuple(dict.fromkeys(test for suite in suites for test in suite)))
            baselines = {}

            for suite in suites:
                baseline = _Probe(snapshot, suite)
                status = "failed" if baseline.status == "killed" else baseline.status
                print(f"baseline {', '.join(suite)}: {status} ({baseline.detail})")

                if baseline.status != "passed":
                    return 2

                baselines[suite] = baseline.cases

            exit_code = 0

            for name, mutation in mutations.items():
                result = _Probe(snapshot, mutation.tests, mutation)
                status, detail = result.status, result.detail

                if status in ("passed", "killed") and result.cases != baselines[mutation.tests]:
                    status, detail = "error", "pytest executed a different set of test cases from the baseline"

                if status == "passed":
                    status = "survived"
                    exit_code = max(exit_code, 1)

                elif status != "killed":
                    exit_code = 2

                print(f"{name}: {status} ({detail})")

    except OSError as error:
        print(f"mutation check could not prepare its temporary inputs: {error}", file=sys.stderr)

        return 2

    return exit_code


if __name__ == "__main__":
    raise SystemExit(Main())
