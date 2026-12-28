"""Check the daily functional scenario matrix against the installed CLI and provider evidence."""

import argparse
import sys
from collections.abc import Callable
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from importlib import import_module
from itertools import pairwise
from pathlib import Path
from types import ModuleType, SimpleNamespace
from typing import Any
from unittest.mock import Mock

import pytest
from test_functional_alive_guard import NEW_ACCOUNT

from tksbrokerapi import TKSBrokerAPI as api
from tksbrokerapi._version import __version__
from tksbrokerapi.presentation.serialization import DeserializeProjection

SCRIPTS = Path(__file__).resolve().parents[1] / ".github/scripts"
COMMAND_GROUPS = {
    frozenset(group.split()) for group in (
        "--help -h", "--version --ver", "--list -l", "--list-xlsx -x", "--bonds-xlsx -b", "--search -s",
        "--search-literal", "--info -i", "--calendar -c", "--price", "--prices -p", "--overview -o",
        "--overview-digest", "--overview-positions", "--overview-orders", "--overview-analytics", "--overview-calendar",
        "--deals -d", "--history --get-history -gh", "--load-history -lh", "--render-chart", "--history-auto-updater -hu",
        "--trade", "--buy", "--sell", "--order", "--buy-limit", "--sell-limit", "--buy-stop", "--sell-stop",
        "--close-order --cancel-order", "--close-orders --cancel-orders", "--close-trade --cancel-trade",
        "--close-trades --cancel-trades", "--close-all --cancel-all", "--limits --withdrawal-limits -w", "--user-info -u",
        "--account --accounts -a", "--open-account", "--pay-in", "--close-account", "overview", "bonds",
    )
} | {frozenset({command}) for command in ("orders submit", "orders cancel", "orders state")}
INSTRUMENT = {"figi": "TEST-FIGI", "uid": "fixture-security"}
TRADING_STATUS = {
    "figi": "TEST-FIGI", "instrumentUid": "fixture-security", "tradingStatus": "SECURITY_TRADING_STATUS_NORMAL_TRADING",
    "limitOrderAvailableFlag": True, "marketOrderAvailableFlag": True, "apiTradeAvailableFlag": True, "onlyBestPrice": False,
}
BONDS = "InstrumentsService/Bonds"
BOOK = "MarketDataService/GetOrderBook"
COUPONS = "InstrumentsService/GetBondCoupons"
PRIVATE_BOND_DIAGNOSTIC = "fixture-provider-private-bond-error"
BOND_PLACEMENT = datetime.now(UTC).date() - timedelta(days=30)
COUPON_DATES = tuple(BOND_PLACEMENT + timedelta(days=182 * period) for period in range(4))
SELECTED_BOND = {
    "uid": "fixture-bond-exact", "figi": "fixture-bond-figi", "ticker": "SU262TEST", "classCode": "TQOB",
    "isin": "fixture-bond-isin", "assetUid": "fixture-bond-asset", "name": "Fixture sovereign bond",
    "currency": "rub", "lot": 1, "nominal": {"currency": "rub", "units": "1000", "nano": 0},
    "aciValue": {"currency": "rub", "units": "0", "nano": 0},
    "placementDate": f"{COUPON_DATES[0]}T00:00:00Z", "maturityDate": f"{COUPON_DATES[-1]}T00:00:00Z",
    "couponQuantityPerYear": 2, "floatingCouponFlag": False, "indexedNominalFlag": False,
    "amortizationFlag": False, "perpetualFlag": False, "apiTradeAvailableFlag": True,
}
OTHER_LISTING = SELECTED_BOND | {"uid": "fixture-bond-sibling", "classCode": "TQCB"}


def _CouponRow(number: int, start: date, end: date) -> dict[str, object]:
    """Encode a fixed coupon with exact dates and money in the broker's REST format."""

    return {
        "figi": SELECTED_BOND["figi"], "instrumentUid": SELECTED_BOND["uid"], "couponNumber": str(number),
        "couponPeriod": 182, "couponType": "COUPON_TYPE_CONSTANT", "couponStartDate": f"{start}T00:00:00Z",
        "couponEndDate": f"{end}T00:00:00Z", "couponDate": f"{end}T00:00:00Z",
        "fixDate": f"{end - timedelta(days=1)}T00:00:00Z",
        "payOneBond": {"currency": "rub", "units": "42", "nano": 123_000_000},
    }


COUPON_ROWS = [_CouponRow(number, start, end) for number, (start, end) in enumerate(pairwise(COUPON_DATES), 1)]


class _BondScope:
    """Record real projection requests against separate BASE and ALL wire fixtures."""

    account = NEW_ACCOUNT

    def __init__(self) -> None:
        """Supply the exact classic UID exclusively in the full catalogue."""

        self.catalogue: dict[str, Any] = {"instruments": [SELECTED_BOND.copy(), OTHER_LISTING.copy()]}
        self.schedule = {"events": deepcopy(COUPON_ROWS)}
        self.calls: list[tuple[str, int, dict]] = []
        self.requests: list[tuple[str, dict]] = []

    def rpc(self, method: str, **body: object) -> dict:
        """Return the provider-shaped reply for the actual read, including nonselected BASE data."""

        self.requests.append((method, body))

        if method == BONDS:
            response = self.catalogue if body["instrumentStatus"] == "INSTRUMENT_STATUS_ALL" else {"instruments": [OTHER_LISTING]}

        else:
            assert body.get("instrumentId") == SELECTED_BOND["uid"], "Projection requested enrichment for a substitute listing"
            replies = {
                BOOK: {"figi": SELECTED_BOND["figi"], "instrumentUid": SELECTED_BOND["uid"], "bids": [], "asks": [],
                       "lastPrice": {"units": "99", "nano": 200_000_000}},
                COUPONS: self.schedule,
            }
            response = replies[method]

        reply = deepcopy(response)
        self.calls.append((method.rsplit("/", 1)[-1], 200, reply))

        return reply


class _BondCases:
    """Run the bond snapshot and its saved CLI while isolating the unrelated cash snapshot."""

    def __init__(self, scenarios: ModuleType, scope: _BondScope) -> None:
        """Use the production reporter and command entry point for the exercised cases."""

        self.scenarios = scenarios
        self.scope = scope
        self.report = import_module("functional.reporting").Report(("sdk.bond-report", "cli.saved-bonds"), "2.0.391", "stable")

    def Run[T](self, key: str, fn: Callable[[], T]) -> T | None:
        """Exercise the two bond cases in their normal sequence."""

        if key in {"sdk.bond-report", "cli.saved-bonds"}:
            return self.report.Run(key, fn)

        return None

    def Command(self, *args: str) -> str:
        """Invoke the actual installed saved-bonds CLI without a token."""

        return self.scenarios.CLI(self.scope, "bonds", *args)


@pytest.fixture(name="scenarios")
def _Scenarios(monkeypatch: pytest.MonkeyPatch) -> ModuleType:
    """Import the CI implementation without adding the whole checkout to the search path."""

    monkeypatch.syspath_prepend(str(SCRIPTS))

    return import_module("functional.scenarios")


def test_InstalledCommandManifestIsExhaustive(scenarios: ModuleType) -> None:
    """Require every installed action spelling and a report row for its scenario."""

    scenarios.CheckCoverage()
    coverage = scenarios.Coverage()
    assert {frozenset(names) for names in coverage.values()} == COMMAND_GROUPS, "An installed CLI action or alias is untested"
    assert set(coverage) <= set(scenarios.Planned()), "A mapped command is missing from the reporting checklist"
    assert len(coverage) == len(COMMAND_GROUPS), "Several scenarios claim the same action group"


@pytest.mark.parametrize("drift", ["new-action", "new-option", "action-alias", "orders-alias", "overview-option", "bonds-option"])
def test_ActualParserDriftFailsBeforeAnySandboxDispatch(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, drift: str,
) -> None:
    """Inject real argparse changes to ensure coverage is inspected rather than inferred from source text."""

    argument = argparse.ArgumentParser.add_argument
    subcommand = argparse._SubParsersAction.add_parser

    def AddArgument(parser: argparse.ArgumentParser, *args: str, **kwargs: Any) -> argparse.Action:
        """Install one independent modification at the matching parser boundary."""

        if args and args[0] == "--version":
            if drift == "new-action":
                argument(parser, "--fixtures-added", action="store_true", help="Action: a fixture command")

            elif drift == "new-option":
                argument(parser, "--fixtures-option", action="store_true", help="Option: a fixture option")

            elif drift == "action-alias":
                args += ("--fixtures-version",)

        if args == ("snapshot",):
            description = parser.description or ""

            if (drift == "overview-option" and "account snapshot" in description) or (
                drift == "bonds-option" and "bond report" in description
            ):
                argument(parser, "--fixtures-option", action="store_true")

        return argument(parser, *args, **kwargs)

    def AddSubcommand(parser: Any, name: str, **kwargs: Any) -> argparse.ArgumentParser:
        """Simulate a new installed alias for the order-state command."""

        if name == "state" and drift == "orders-alias":
            kwargs["aliases"] = ["fixture-state"]

        return subcommand(parser, name, **kwargs)

    monkeypatch.setattr(argparse.ArgumentParser, "add_argument", AddArgument)
    monkeypatch.setattr(argparse._SubParsersAction, "add_parser", AddSubcommand)

    with pytest.raises(RuntimeError):
        scenarios.CheckCoverage()


def test_ScenarioInvokesRealVersionAndRejectsAnUnexpectedExit(scenarios: ModuleType) -> None:
    """Exercise the installed entry point for a success, a known usage error and an unexpected error."""

    scope = SimpleNamespace(account=NEW_ACCOUNT, calls=[])
    assert __version__ in scenarios.CLI(scope, "--version"), "Scenario did not capture the installed version"
    scenarios.CLI(scope, "--ticker", "SBER", "--buy", "0", expected=2)

    with pytest.raises(RuntimeError):
        scenarios.CLI(scope, "--ticker", "SBER", "--buy", "0")

    assert scope.calls == [], "Local argument validation performed a broker request"


def test_UnexpectedCliStderrIsAFailureWithoutLeakingOutput(scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Reject an apparent success when the CLI emits a diagnostic to stderr."""

    def FaultyMain() -> None:
        """Simulate an application that fails to set its exit status on a diagnostic."""

        print("fixture-private-cli-message", file=sys.stderr)
        raise SystemExit(0)

    monkeypatch.setattr(api, "Main", FaultyMain)
    scope = SimpleNamespace(account=NEW_ACCOUNT, calls=[])

    with pytest.raises(RuntimeError) as failure:
        scenarios.CLI(scope, "--version")

    assert "fixture-private-cli-message" not in str(failure.value)


@pytest.mark.parametrize(("amended", "expected"), [
    ({}, ""),
    ({"tradingStatus": "SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING"}, "market-closed"),
    ({"limitOrderAvailableFlag": False}, "orders-unavailable"),
    ({"onlyBestPrice": True}, "orders-unavailable"),
    ({"tradingStatus": "SECURITY_TRADING_STATUS_UNSPECIFIED"}, None),
    ({"tradingStatus": "UNKNOWN_STATUS"}, None),
    ({"marketOrderAvailableFlag": "false"}, None),
    ({"instrumentUid": "fixture-wrong-instrument"}, None),
])
def test_OnlyDocumentedPreconditionsMaySkipTrading(
    scenarios: ModuleType, amended: dict[str, object], expected: str | None,
) -> None:
    """Distinguish a known provider state from malformed or misrouted evidence."""

    client = Mock()
    client.RequestTradingStatus.return_value = TRADING_STATUS | amended
    scope = SimpleNamespace(client=client)

    if expected is None:
        with pytest.raises(RuntimeError):
            scenarios.TradingStatus(scope, INSTRUMENT)

    else:
        assert scenarios.TradingStatus(scope, INSTRUMENT) == expected

    client.RequestTradingStatus.assert_called_once()


@pytest.mark.parametrize("alias_collision", [False, True], ids=["all-only-uid", "sibling-alias-matches-uid"])
def test_BondProjectionUsesFullCatalogueAndKeepsTheExactClassicListing(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, alias_collision: bool,
) -> None:
    """Replay the saved CLI from the same uniquely selected UID even when BASE has its sibling."""

    monkeypatch.chdir(tmp_path)
    scope = _BondScope()

    if alias_collision:
        scope.catalogue["instruments"][1]["ticker"] = SELECTED_BOND["uid"]

    cases = _BondCases(scenarios, scope)
    scenarios._Snapshots(scope, cases, SELECTED_BOND.copy())
    report = DeserializeProjection((tmp_path / "bonds.json").read_text(encoding="utf-8"))
    data = report["data"]
    row, = data["rows"]
    assert row["instrument_id"] == row["uid"] == SELECTED_BOND["uid"]
    assert row["figi"] == SELECTED_BOND["figi"] and row["classCode"] == SELECTED_BOND["classCode"]
    assert data["include_all"] is True and row["schedule_reason"] is None and not row["errors"]
    assert [coupon["couponNumber"] for coupon in row["calendar"]] == [1, 2, 3]
    assert {coupon["payOneBond"] for coupon in row["calendar"]} == {Decimal("42.123")}
    assert scope.requests[0] == (BONDS, {"instrumentStatus": "INSTRUMENT_STATUS_ALL"})
    assert [route for route, _ in scope.requests] == [BONDS, BOOK, COUPONS]
    assert {row["key"]: row["status"] for row in cases.report.Finish()["rows"]} == {
        "sdk.bond-report": "PASS", "cli.saved-bonds": "PASS",
    }


@pytest.mark.parametrize(("fault", "expected"), [
    ("missing", [BONDS]),
    ("empty", [BONDS]),
    ("foreign-figi", [BONDS]),
    ("foreign-ticker", [BONDS]),
    ("foreign-board", [BONDS]),
    ("foreign-isin", [BONDS]),
    ("duplicate", [BONDS]),
    ("conflicting-uid-records", [BONDS]),
    ("invalid-listing", [BONDS]),
    ("malformed-catalogue", [BONDS]),
    ("missing-coupons", [BONDS, BOOK, COUPONS]),
    ("incomplete-coupons", [BONDS, BOOK, COUPONS]),
    ("missing-historical-coupon", [BONDS, BOOK, COUPONS]),
])
def test_BondProjectionRejectsIncompleteEvidenceWithoutFallbackOrRetry(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture,
    fault: str, expected: list[str],
) -> None:
    """Reject unverified selection or enrichment before writing a reusable snapshot."""

    monkeypatch.chdir(tmp_path)
    scope = _BondScope()
    replacements = {
        "missing": [OTHER_LISTING], "empty": [],
        "foreign-figi": [SELECTED_BOND | {"figi": "fixture-foreign-figi"}],
        "foreign-ticker": [SELECTED_BOND | {"ticker": "fixture-foreign-issuer"}],
        "foreign-board": [SELECTED_BOND | {"classCode": "TQCB"}],
        "foreign-isin": [SELECTED_BOND | {"isin": "fixture-foreign-isin"}],
        "duplicate": [SELECTED_BOND, SELECTED_BOND],
        "conflicting-uid-records": [SELECTED_BOND, SELECTED_BOND | {"figi": "fixture-foreign-figi"}],
        "invalid-listing": [SELECTED_BOND | {"issueSize": PRIVATE_BOND_DIAGNOSTIC}],
        "malformed-catalogue": {"error": PRIVATE_BOND_DIAGNOSTIC},
    }

    if fault in replacements:
        scope.catalogue = {"instruments": replacements[fault]}

    elif fault == "missing-coupons":
        scope.schedule = {"events": []}

    elif fault == "incomplete-coupons":
        scope.schedule = {"events": deepcopy(COUPON_ROWS), "nextPageToken": PRIVATE_BOND_DIAGNOSTIC}

    else:
        end = COUPON_DATES[0] - timedelta(days=182)
        start = end - timedelta(days=182)
        scope.catalogue["instruments"][0]["placementDate"] = f"{start}T00:00:00Z"
        future = [_CouponRow(number, first, last) for number, (first, last) in enumerate(pairwise(COUPON_DATES), 3)]
        scope.schedule = {"events": [_CouponRow(1, start, end), *future]}

    cases = _BondCases(scenarios, scope)

    with pytest.raises((RuntimeError, ValueError, TypeError)) as caught:
        scenarios._Snapshots(scope, cases, SELECTED_BOND.copy())

    assert scope.requests[0] == (BONDS, {"instrumentStatus": "INSTRUMENT_STATUS_ALL"})
    assert [route for route, _ in scope.requests] == expected, "Invalid evidence triggered an extra or fallback read"
    assert not (tmp_path / "bonds.json").exists(), "An incomplete projection was saved"
    result = cases.report.Finish()
    statuses = {row["key"]: row["status"] for row in result["rows"]}
    assert statuses == {"sdk.bond-report": "FAIL", "cli.saved-bonds": "SKIP"}
    markdown, html = import_module("functional.reporting").Render(result)

    if fault == "invalid-listing":
        decoder = import_module("tksbrokerapi.connectors.tinvest.bonds")
        source = Path(decoder.__file__).read_text(encoding="utf-8").splitlines()
        source_line, = [index for index, content in enumerate(source, 1) if 'issue_size=_Count(row, "issueSize")' in content]
        location = f"bonds.py:{source_line}"
        assert result["rows"][0]["location"] == location
        assert location in markdown and location in html

    output = capsys.readouterr()
    assert PRIVATE_BOND_DIAGNOSTIC not in str(caught.value) + str(result) + markdown + html + output.out + output.err
