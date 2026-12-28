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
from tksbrokerapi.connectors.tinvest import bonds as bond_decoder
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney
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
PRIVATE_PLACEMENT_UNITS = "987654321012345"
PRIVATE_SANDBOX_TOKEN = "fixture-private-sandbox-token"
OVERVIEW_READS = ("SandboxService/GetSandboxPortfolio", "OperationsService/GetPositions", "OrdersService/GetOrders")
PLACEMENT_CASH = {"currency": "rub", "units": "713492", "nano": 123_456_789}
PLACEMENT_STOCK = {
    "figi": "BBG004730N88", "uid": "fixture-placement-stock", "lot": 10,
    "minPriceIncrement": {"units": "0", "nano": 10_000_000},
}
EMPTY_PLACEMENT = {"currency": "", "units": "0", "nano": 0}
UNLABELLED_PLACEMENT = {"currency": "", "units": PRIVATE_PLACEMENT_UNITS, "nano": 0}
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


class _PlacementScope(_BondScope):
    """Provide independent account, market and bond responses for the scenario entry point."""

    def __init__(self, *, market_open: bool) -> None:
        """Expose the sandbox identity expected by the real scenario and session checks."""

        super().__init__()
        self.trading = True
        self.client = Mock(accountId=self.account, server="https://sandbox-invest-public-api.tbank.ru/rest")
        self.client.RequestTradingStatus.return_value = TRADING_STATUS | {
            "figi": PLACEMENT_STOCK["figi"], "instrumentUid": PLACEMENT_STOCK["uid"],
            "tradingStatus": "SECURITY_TRADING_STATUS_NORMAL_TRADING" if market_open
            else "SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING",
        }
        self._Check = Mock()
        self.transport_failure: BaseException | None = None

    def rpc(self, method: str, **body: object) -> dict:
        """Serve the real saved overview projection and the exact stock used by the session check."""

        if method == BONDS and self.transport_failure is not None:
            self.requests.append((method, body))
            raise self.transport_failure

        if method in OVERVIEW_READS:
            assert body == {"accountId": self.account}, "Overview inspected a different account"
            responses = {
                OVERVIEW_READS[0]: {"accountId": self.account, "totalAmountPortfolio": PLACEMENT_CASH, "positions": []},
                OVERVIEW_READS[1]: {"accountId": self.account, "money": [PLACEMENT_CASH], "blocked": [],
                                    "limitsLoadingInProgress": False},
                OVERVIEW_READS[2]: {"orders": []},
            }
            reply = deepcopy(responses[method])

        elif method == BOOK and body.get("instrumentId") == PLACEMENT_STOCK["uid"]:
            assert body == {"instrumentId": PLACEMENT_STOCK["uid"], "depth": 1}
            reply = {
                "figi": PLACEMENT_STOCK["figi"], "instrumentUid": PLACEMENT_STOCK["uid"],
                "bids": [{"price": {"units": "100", "nano": 0}, "quantity": "2"}],
                "asks": [{"price": {"units": "102", "nano": 0}, "quantity": "2"}],
            }

        else:
            return super().rpc(method, **body)

        self.requests.append((method, body))
        self.calls.append((method.rsplit("/", 1)[-1], 200, reply))

        return reply


def _PlacementExercise(scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch) -> tuple[Any, dict[str, Mock]]:
    """Replace unrelated scenario groups while running the production orchestrator, projection and parser."""

    reporting = import_module("functional.reporting")
    report = reporting.Report(scenarios.Planned(), "2.0.391", "stable")
    phases = {name: Mock(name=name) for name in ("_Local", "_Reports", "_Market", "_History", "_Accounts", "_Trade")}

    for name, run in phases.items():
        monkeypatch.setattr(scenarios, name, run)

    monkeypatch.setattr(scenarios, "_Select", lambda scope: (PLACEMENT_STOCK.copy(), SELECTED_BOND.copy()))
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", PRIVATE_SANDBOX_TOKEN)

    return report, phases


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


ASYNC_POST = "PostSandboxOrderAsync"
ASYNC_STATE = "GetSandboxOrderState"
ASYNC_REQUEST = "70232c66-d570-4bf8-ac09-00aa7f753c39"
ASYNC_RECEIPT = {"orderRequestId": ASYNC_REQUEST, "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}
ASYNC_ORDER = ASYNC_RECEIPT | {"orderId": "fixture-private-exchange-id", "lotsRequested": "1", "lotsExecuted": "0"}
ASYNC_SECRET = "fixture-provider-private-order-data"


def _AsyncCliResult(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, code: object, *,
    attempts: tuple[str, ...] = (), calls: tuple[tuple[str, int, dict], ...] = (),
) -> dict:
    """Exercise the CI CLI wrapper with one simulated installed entry-point invocation."""

    key = "cli.orders.submit"
    old_attempts = [ASYNC_POST, ASYNC_STATE]
    old_calls = [(ASYNC_POST, 200, ASYNC_RECEIPT), (ASYNC_STATE, 200, ASYNC_ORDER)]
    scope = SimpleNamespace(account=NEW_ACCOUNT, attempts=list(old_attempts), calls=list(old_calls))
    uid = "fixture-private-order-instrument"
    command = ("orders", "submit", ASYNC_REQUEST, "Buy", uid, "1", "--limit", "123.45")
    report_module = import_module("functional.reporting")
    report = report_module.Report((key,), "2.0.391", "stable")

    def Main() -> None:
        """Publish the current invocation's transport evidence, then exit as the CLI would."""

        assert sys.argv == ["tksbrokerapi", "orders", "--sandbox", "--account-id", NEW_ACCOUNT, *command[1:]]
        scope.attempts.extend(attempts)
        scope.calls.extend(calls)
        print("1 NEW 0/1 lots" if type(code) is int and code == 0 else ASYNC_SECRET)

        if type(code) is not int or code != 0:
            print(ASYNC_SECRET, file=sys.stderr)

        raise SystemExit(code)

    entry = Mock(side_effect=Main)
    monkeypatch.setattr(api, "Main", entry)

    def Run() -> str:
        """Record the ordinary CI case result while invoking the real wrapper."""

        return report.Run(key, lambda: scenarios.CLI(scope, *command))

    if type(code) is int and code == 0:
        assert Run() == "1 NEW 0/1 lots\n"

    else:
        with pytest.raises(RuntimeError) as error:
            Run()

        assert ASYNC_SECRET not in str(error.value)

    entry.assert_called_once_with()
    assert scope.attempts == [*old_attempts, *attempts] and scope.calls == [*old_calls, *calls], "Wrapper replayed or rewrote evidence"
    data = report.Finish()
    markdown, html = report_module.Render(data)
    public = str(data) + markdown + html
    assert all(value not in public for value in (ASYNC_SECRET, NEW_ACCOUNT, ASYNC_REQUEST, uid, ASYNC_ORDER["orderId"], "123.45"))
    location = data["rows"][0]["location"]
    assert location in markdown and location in html

    return data


@pytest.mark.parametrize("code", [0, 1, 63, 64, 68, 127, -64, False, True, 64.0, "64", pytest.param(ASYNC_SECRET, id="arbitrary-string"), None])
def test_AsyncCliRecordsOnlyAssignedExitCodes(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, code: object,
) -> None:
    """Emit a static exit classification instead of reflecting unknown runtime values."""

    row, = _AsyncCliResult(scenarios, monkeypatch, code)["rows"]

    if type(code) is int and code == 0:
        assert row["status"] == "PASS" and not row["reason"] and not row["location"]

    else:
        assert row["status"] == "FAIL"
        assert row["reason"] == (f"exit-{code}" if type(code) is int and code in (1, 63, 64, 68) else "exit-unknown")


def test_AsyncCliFailurePhaseUsesOnlyCurrentTransportEvidence(scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinguish five points in the order lifecycle even when they share the same exit code."""

    accepted = (ASYNC_POST, 200, ASYNC_RECEIPT)
    cases = (
        (("GetInstrumentBy",), ()),
        (("GetInstrumentBy", ASYNC_POST), ()),
        ((ASYNC_POST, ASYNC_STATE), (accepted,)),
        ((ASYNC_POST,), ((ASYNC_POST, 200, {"orderRequestId": ASYNC_REQUEST, "message": ASYNC_SECRET}),)),
        ((ASYNC_POST, ASYNC_STATE), (accepted, (ASYNC_STATE, 200, ASYNC_ORDER | {"orderRequestId": ASYNC_SECRET}))),
    )
    reports = [_AsyncCliResult(scenarios, monkeypatch, 64, attempts=attempts, calls=calls) for attempts, calls in cases]
    rows = [data["rows"][0] for data in reports]
    assert all(row["status"] == "FAIL" and row["reason"] == "exit-64" and row["location"] for row in rows)
    assert len({row["location"] for row in rows}) == len(cases), "Different observed phases produced the same diagnostic"
    assert all(phase in row["location"].lower() for phase, row in zip(("instrument", "attempt", "state", "receipt", "state"), rows, strict=True))
    reports[0]["rows"][0]["location"] += " unrecognized phase"

    with pytest.raises(ValueError):
        import_module("functional.reporting").Render(reports[0])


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
@pytest.mark.parametrize("placement", [{}, {"placementPrice": EMPTY_PLACEMENT}], ids=["missing-placement", "empty-placement"])
def test_BondProjectionUsesFullCatalogueAndKeepsTheExactClassicListing(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, alias_collision: bool,
    placement: dict[str, object],
) -> None:
    """Replay the saved CLI from the same uniquely selected UID even when BASE has its sibling."""

    monkeypatch.chdir(tmp_path)
    scope = _BondScope()
    scope.catalogue["instruments"][0].update(placement)

    if alias_collision:
        scope.catalogue["instruments"][1]["ticker"] = SELECTED_BOND["uid"]

    cases = _BondCases(scenarios, scope)
    scenarios._Snapshots(scope, cases, SELECTED_BOND.copy())
    report = DeserializeProjection((tmp_path / "bonds.json").read_text(encoding="utf-8"))
    data = report["data"]
    row, = data["rows"]
    assert row["instrument_id"] == row["uid"] == SELECTED_BOND["uid"]
    assert row["figi"] == SELECTED_BOND["figi"] and row["classCode"] == SELECTED_BOND["classCode"]
    assert row["placementPrice"] is None and row["placementPriceCurrency"] is None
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


@pytest.mark.parametrize(("placement", "reason", "market_open"), [
    pytest.param(EMPTY_PLACEMENT, "placement-empty", False, id="legacy-zero-with-empty-currency-closed-session"),
    pytest.param(UNLABELLED_PLACEMENT, "placement-currency", True, id="nonzero-with-empty-currency-open-session"),
    pytest.param({"currency": "rub", "units": PRIVATE_BOND_DIAGNOSTIC, "nano": 0}, "placement-invalid", False,
                 id="malformed-placement-closed-session"),
])
def test_OnlyPlacementPriceFailureAllowsIndependentChecksToContinue(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture,
    placement: dict, reason: str, market_open: bool,
) -> None:
    """Keep the failing bond result red while the real saved overview and stock session run independently."""

    current_bond = bond_decoder._Bond

    def LegacyBond(listing: dict[str, Any]) -> Any:
        """Reproduce the installed 2.0.391 MoneyValue rejection for this exact legacy fixture."""

        if listing.get("placementPrice") == EMPTY_PLACEMENT:
            DecodeMoney(listing["placementPrice"])

        return current_bond(listing)

    if reason == "placement-empty":
        monkeypatch.setattr(bond_decoder, "_Bond", LegacyBond)

    monkeypatch.chdir(tmp_path)
    scope = _PlacementScope(market_open=market_open)
    scope.catalogue["instruments"][0]["placementPrice"] = placement
    report, phases = _PlacementExercise(scenarios, monkeypatch)
    scenarios.Exercise(scope, report)
    phases["_Accounts"].assert_called_once()
    scope._Check.assert_called()
    scope.client.RequestTradingStatus.assert_called_once_with()
    scope.client.ResolveInstrument.assert_called_once_with(uid=PLACEMENT_STOCK["uid"])
    result = report.Finish()
    rows = {row["key"]: row for row in result["rows"]}
    assert (rows["sdk.bond-report"]["status"], rows["sdk.bond-report"]["reason"]) == ("FAIL", reason)
    assert (rows["cli.saved-bonds"]["status"], rows["cli.saved-bonds"]["reason"]) == ("SKIP", "blocked")
    assert rows["sdk.snapshot"]["status"] == rows["cli.saved-overview"]["status"] == rows["sdk.trading-status"]["status"] == "PASS"
    assert not (tmp_path / "bonds.json").exists(), "A failed bond projection was saved"
    overview = DeserializeProjection((tmp_path / "view.json").read_text(encoding="utf-8"))
    assert overview["name"] == "overview" and overview["data"]["totals"]["nav"] == Decimal("713492.123456789")
    expected = [*OVERVIEW_READS, BONDS]

    if market_open:
        expected.append(BOOK)
        phases["_Trade"].assert_called_once()
        _, _, stock, low, high = phases["_Trade"].call_args.args
        assert stock == PLACEMENT_STOCK and (low, high) == (Decimal(98), Decimal("104.05"))

    else:
        phases["_Trade"].assert_not_called()
        assert (rows["cli.buy"]["status"], rows["cli.buy"]["reason"]) == ("SKIP", "market-closed")

    assert [route for route, _ in scope.requests] == expected, "Placement failure retried or reached bond enrichment"
    markdown, html = import_module("functional.reporting").Render(result)
    assert "placementPrice" in markdown and "placementPrice" in html
    captured = capsys.readouterr()
    public = str(result) + markdown + html + captured.out + captured.err
    assert all(value not in public for value in (
        PRIVATE_BOND_DIAGNOSTIC, PRIVATE_PLACEMENT_UNITS, PRIVATE_SANDBOX_TOKEN, NEW_ACCOUNT,
        SELECTED_BOND["uid"], SELECTED_BOND["figi"], PLACEMENT_CASH["units"], PLACEMENT_STOCK["uid"],
    ))


@pytest.mark.parametrize("fault", [
    "identity", "duplicate", "another-field", "only-another-field", "placement-account", "placement-error",
    "placement-pagination", "nested-placement", "transport", "guard", "deadline",
])
def test_AdditionalFailuresCannotContinueToTradingSession(
    scenarios: ModuleType, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, fault: str,
) -> None:
    """Refuse to treat unrelated contract, transport or guard failures as isolated placement errors."""

    monkeypatch.chdir(tmp_path)
    scope = _PlacementScope(market_open=True)
    listing = scope.catalogue["instruments"][0]

    if fault != "only-another-field":
        listing["placementPrice"] = UNLABELLED_PLACEMENT if fault in {"guard", "deadline"} else EMPTY_PLACEMENT

    if fault == "identity":
        listing["figi"] = "fixture-bond-other-identity"

    elif fault == "duplicate":
        scope.catalogue["instruments"].append(listing.copy())

    elif fault in {"another-field", "only-another-field"}:
        listing["issueSize"] = PRIVATE_BOND_DIAGNOSTIC

    elif fault == "placement-account":
        listing["placementPrice"] = EMPTY_PLACEMENT | {"accountId": PRIVATE_BOND_DIAGNOSTIC}

    elif fault == "placement-error":
        listing["placementPrice"] = EMPTY_PLACEMENT | {"code": 3, "message": PRIVATE_BOND_DIAGNOSTIC}

    elif fault == "placement-pagination":
        listing["placementPrice"] = EMPTY_PLACEMENT | {"hasNext": True, "nextPageToken": PRIVATE_BOND_DIAGNOSTIC}

    elif fault == "nested-placement":
        listing["placementPrice"] = EMPTY_PLACEMENT | {"currency": {"accountId": PRIVATE_BOND_DIAGNOSTIC}}

    elif fault == "transport":
        scope.transport_failure = import_module("functional.guard").TransportFailure()

    elif fault in {"guard", "deadline"}:
        guard = import_module("functional.guard")
        scope._Check.side_effect = guard.GuardError() if fault == "guard" else guard.DeadlineExceeded()

    report, phases = _PlacementExercise(scenarios, monkeypatch)

    with pytest.raises((RuntimeError, ValueError, TypeError)):
        scenarios.Exercise(scope, report)

    phases["_Accounts"].assert_called_once()
    phases["_Trade"].assert_not_called()
    scope.client.RequestTradingStatus.assert_not_called()
    result = report.Finish()
    rows = {row["key"]: row for row in result["rows"]}
    assert rows["sdk.bond-report"]["status"] == "FAIL"
    assert rows["cli.saved-overview"]["status"] == "PASS"
    assert rows["cli.saved-bonds"]["status"] == rows["sdk.trading-status"]["status"] == "SKIP"
    assert [route for route, _ in scope.requests] == [*OVERVIEW_READS, BONDS]
    assert not (tmp_path / "bonds.json").exists()
    markdown, html = import_module("functional.reporting").Render(result)
    assert PRIVATE_BOND_DIAGNOSTIC not in str(result) + markdown + html
