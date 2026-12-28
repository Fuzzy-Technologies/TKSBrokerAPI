"""Daily functional scenarios for the installed distribution and one guarded, funded sandbox account."""

import argparse
import ast
import csv
import inspect
import io
import os
import sys
import time
from collections.abc import Callable
from contextlib import closing, redirect_stderr, redirect_stdout
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from functools import partial
from importlib.metadata import version
from pathlib import Path
from typing import Any
from unittest.mock import patch
from uuid import uuid4

from openpyxl import load_workbook

from tksbrokerapi import TKSBrokerAPI as api
from tksbrokerapi import UniLogger
from tksbrokerapi._cli_status import ExitCode
from tksbrokerapi.connectors.bonds import BondCatalogue
from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.bond_report import ReadBondReport
from tksbrokerapi.connectors.tinvest.bonds import DecodeBonds
from tksbrokerapi.connectors.tinvest.overview import ReadTInvestOverviewSnapshot
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation
from tksbrokerapi.connectors.tinvest.reads import (
    CursorRequest,
    MaxLotsRequest,
    OperationsRequest,
)
from tksbrokerapi.cost_evidence import PreviewRequest, TradeSide
from tksbrokerapi.domain.bonds import BondTerms
from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.overview import ReadOverview
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.TKSEnums import TKS_SANDBOX_REST_URL, TKS_TRADING_STATUSES

from .reporting import CliExit

FIGI = "BBG004730N88"
LIFECYCLE = ("open-account", "pay-in", "close-account")
ACTIONS = (
    "--help -h", "--version --ver", "--list -l", "--list-xlsx -x", "--bonds-xlsx -b", "--search -s",
    "--search-literal", "--info -i", "--calendar -c", "--price", "--prices -p", "--overview -o",
    "--overview-digest", "--overview-positions", "--overview-orders", "--overview-analytics", "--overview-calendar",
    "--deals -d", "--history --get-history -gh", "--load-history -lh", "--render-chart", "--history-auto-updater -hu",
    "--limits --withdrawal-limits -w", "--user-info -u", "--account --accounts -a",
)
TRADES = (
    "--trade", "--buy", "--sell", "--order", "--buy-limit", "--sell-limit", "--buy-stop", "--sell-stop",
    "--close-order --cancel-order", "--close-orders --cancel-orders", "--close-trade --cancel-trade",
    "--close-trades --cancel-trades", "--close-all --cancel-all",
)
ORDER_COMMANDS = ("submit", "state", "cancel")
SDK_TRADES = (
    "sdk.preview", "sdk.buy", "sdk.sell", "sdk.buy-limit", "sdk.cancel-limit", "sdk.buy-stop", "sdk.cancel-stop",
    "sdk.reserved", "sdk.released", "sdk.reconcile", "sdk.flat", "sdk.cancel-protection",
)
NEGATIVE = ("cli.bad-lots", "cli.bad-depth", "cli.bad-limit", "cli.missing-token", "cli.missing-csv")
OPTIONS = {
    "--no-cache", "--sandbox", "--token", "--account-id", "--ticker -t", "--uid", "--class-code", "--figi -f",
    "--depth", "--no-cancelled --no-canceled", "--output", "--html --HTML", "--interval", "--only-missing",
    "--csv-sep", "--crontab", "--date-start -ds", "--wait-after-iteration -wa", "--wait-next -wn",
    "--debug-level --log-level --verbosity -v", "--log-file", "--more --more-debug", "--tag",
}
MANAGEMENT_OPTIONS = {
    "--help", "--sandbox", "--account-id", "--account-name", "--confirm-close", "--token",
    "--debug-level --log-level --verbosity -v", "--log-file", "--more --more-debug", "--tag",
}


def Coverage() -> dict[str, tuple[str, ...]]:
    """Bind each command and its aliases to one positive functional case."""

    return {
        **{"cli." + action.split()[0][2:]: tuple(action.split()) for action in ACTIONS + TRADES},
        **{"cli." + name: ("--" + name,) for name in LIFECYCLE},
        **{"cli.orders." + name: ("orders " + name,) for name in ORDER_COMMANDS},
        "cli.saved-overview": ("overview",),
        "cli.saved-bonds": ("bonds",),
    }


def Planned() -> tuple[str, ...]:
    """Include the account guard's cases and all conditional scenarios in the run inventory."""

    return (
        *Coverage(), *NEGATIVE, "sdk.inventory", "sdk.funding", "sdk.cleanup", "sdk.instruments", "sdk.prices",
        "sdk.history", "sdk.bonds", "sdk.coupons", "sdk.bond-report", "sdk.overview", "sdk.snapshot",
        "sdk.portfolio", "sdk.operations", "sdk.limits", "sdk.user-info", "sdk.trading-status", *SDK_TRADES,
    )


def Require(condition: object) -> None:
    """Fail closed without exposing account data or depending on interpreter assertions."""

    if not condition:
        raise RuntimeError("Functional scenario evidence missing or inconsistent")


class _Captured(BaseException):
    """Stop parsing after the installed package has built its full argument tree."""


def _Parser(*args: str) -> argparse.ArgumentParser:
    """Inspect one real dispatch path without initializing a client or taking an action."""

    def Capture(parser: argparse.ArgumentParser, *unused: Any, **kwargs: Any) -> None:
        """Return the completed parser through the installed command stack."""

        raise _Captured(parser)

    with patch.object(sys, "argv", ["tksbrokerapi", *args]), patch.object(argparse.ArgumentParser, "parse_args", Capture):
        try:
            api.Main()

        except _Captured as captured:
            return captured.args[0]

    raise RuntimeError("Installed CLI dispatch did not reach argparse")


def _Inventory(parser: argparse.ArgumentParser, *, orders: bool = False) -> set[str]:
    """Preserve option grouping, including short names, and expose any new positional command."""

    Require(sum(isinstance(action, argparse._SubParsersAction) for action in parser._actions) == int(orders))

    return {
        " ".join(action.option_strings) or action.dest
        for action in parser._actions if not isinstance(action, argparse._SubParsersAction)
    }


def CheckCoverage() -> None:
    """Stop before funding on command, alias, positional route or subparser drift."""

    coverage = Coverage()
    routes = {
        node.elts[0].value for node in ast.walk(ast.parse(inspect.getsource(api.Main)))
        if isinstance(node, ast.List) and len(node.elts) == 1 and isinstance(node.elts[0], ast.Constant)
    }
    Require(routes == {"orders", "bonds", "overview"})
    legacy = _Inventory(_Parser())
    management = _Inventory(_Parser("--open-account"))
    Require(legacy.issuperset(OPTIONS) and management.issuperset(MANAGEMENT_OPTIONS))
    Require("-h --help" in legacy)
    legacy.remove("-h --help")
    legacy.add("--help -h")
    Require(management - MANAGEMENT_OPTIONS == {"--" + name for name in LIFECYCLE})
    installed = (legacy - OPTIONS) | (management - MANAGEMENT_OPTIONS)
    orders = _Parser("orders")
    Require(_Inventory(orders, orders=True) == {"-h --help", "--account-id", "--token", "--sandbox"})
    commands, = [item for item in orders._actions if isinstance(item, argparse._SubParsersAction)]
    expected = {
        "submit": {"request_id", "direction", "instrument_id", "lots", "--limit"},
        "state": {"id_type", "order_id"},
        "cancel": {"idempotency_key", "direction", "id_type", "order_ids", "--instrument"},
    }
    Require(commands.choices.keys() == expected.keys())

    for command, parser in commands.choices.items():
        Require(_Inventory(parser) == expected[command] | {"-h --help"})
        installed.add("orders " + command)

    for command in ("bonds", "overview"):
        fields = {"-h --help", "snapshot", "--format", "--output"}
        Require(_Inventory(_Parser(command)) == (fields | {"--instrument-id"} if command == "bonds" else fields))
        installed.add(command)

    Require(len(coverage) == len(installed) and {" ".join(pair) for pair in coverage.values()} == installed)
    Require(len(set(Planned())) == len(Planned()))


def _SubmitStage(attempts: list[str], calls: list[tuple[str, int, dict]], args: tuple[str, ...]) -> str:
    """Classify a failed submit from this invocation only. Never issue a diagnostic RPC."""

    replies = {method: row for method, status, row in calls if status == 200}
    submit, lookup = "PostSandboxOrderAsync", "GetSandboxOrderState"

    if submit not in attempts:
        if "GetSandboxMaxLots" in attempts:
            return "limits"

        if "GetTradingStatus" in attempts:
            return "status"

        if "GetInstrumentBy" in attempts:
            instrument = replies.get("GetInstrumentBy", {}).get("instrument")

            return "eligibility" if isinstance(instrument, dict) and instrument.get("requiredTests") != [] else "instrument"

        return "before"

    if submit not in replies:
        return "attempt"

    receipt = replies[submit]
    state = replies.get(lookup)

    if not receipt.keys() <= {"orderRequestId", "tradeIntentId", "executionReportStatus"}:
        return "schema"

    intent = receipt.get("tradeIntentId")

    if "tradeIntentId" in receipt and (
        not isinstance(intent, str) or not intent.strip() or intent == receipt.get("orderRequestId")
        or state is not None and intent == state.get("orderId")
    ):
        return "intent"

    if receipt.get("executionReportStatus") not in tuple(
        "EXECUTION_REPORT_STATUS_" + suffix for suffix in ("NEW", "PARTIALLYFILL", "FILL", "REJECTED", "CANCELLED")
    ):
        return "status-code"

    if state is None:
        return "lookup" if lookup in attempts else "receipt"

    if "lotsExecuted" not in state:
        return "lots"

    price = state.get("initialSecurityPrice")

    if not isinstance(price, dict):
        return "price"

    if not price.get("currency"):
        return "currency"

    executed = state.get("executedOrderPrice")

    if isinstance(executed, dict) and not executed.get("currency"):
        return "execution"

    if "--limit" in args:
        try:
            if DecodeMoney(price).amount != Decimal(args[args.index("--limit") + 1]):
                return "limit"

        except (ValueError, TypeError, ArithmeticError, IndexError):
            return "state"

    return "state"


def CLI(scope: Any, *args: str, expected: int = 0) -> str:
    """Run the installed console entry in-process so the same transport guard covers every request."""

    selection = ("--sandbox", "--account-id", scope.account)
    argv = [*selection, *args]

    if args[0] == "orders":
        argv = ["orders", *selection, *args[1:]]

    elif args[0] in ("bonds", "overview"):
        argv = list(args)

    submit = args[:2] == ("orders", "submit")

    if submit:
        attempted, accepted = len(scope.attempts), len(scope.calls)

    output, errors = io.StringIO(), io.StringIO()

    with (
        patch.object(sys, "argv", ["tksbrokerapi", *argv]),
        patch.object(UniLogger.streamHandler, "stream", output),
        redirect_stdout(output), redirect_stderr(errors),
    ):
        try:
            api.Main()

        except SystemExit as result:
            code = int(result.code) if isinstance(result.code, ExitCode) else result.code

            if type(code) is not int or code != expected:
                stage = _SubmitStage(scope.attempts[attempted:], scope.calls[accepted:], args) if submit else ""

                raise CliExit(code, stage) from None

        else:
            raise RuntimeError("CLI did not exit")

    diagnostic = errors.getvalue().strip()

    if expected:
        Require(diagnostic.split()[:2] == [str(expected), ExitCode(expected).name])

    else:
        Require(not diagnostic)

    return output.getvalue()


def _One(scope: Any, start: int, method: str) -> dict:
    """Require one successful provider interaction for the particular case."""

    row, = [(code, body) for name, code, body in scope.calls[start:] if name == method]
    Require(row[0] == 200 and isinstance(row[1], dict) and not {"code", "error"}.intersection(row[1]))

    return row[1]


class _Cases:
    """Bind the executing positive CLI command to its actual report row."""

    def __init__(self, scope: Any, report: Any) -> None:
        """Share one account guard and a serial reporter for this run."""

        self.scope = scope
        self.report = report
        self.key = ""
        self.invoked = False
        self.coverage = Coverage()

    def Run[T](self, key: str, fn: Callable[[], T], *, expected_error: bool = False) -> T:
        """Reject successful callbacks that never completed the command they claim to cover."""

        def Checked() -> T:
            """Check dispatch evidence before the reporter records a pass."""

            self.key, self.invoked = key, False
            result = fn()
            Require(self.invoked == (key in self.coverage))

            return result

        return self.report.Run(key, Checked, expected_error=expected_error)

    def Command(self, *args: str) -> str:
        """Select the covered action, retaining any required companion action."""

        action = self.coverage[self.key][0].split()

        if self.key == "cli.render-chart":
            action = ["--load-history", "candles.csv", *action]

        result = CLI(self.scope, *action, *args)
        self.invoked = True

        return result


def _Contains(text: str, *markers: str) -> None:
    """Reject missing content even when the process returned zero."""

    Require(len(text) > 20 and all(marker.casefold() in text.casefold() for marker in markers))


def _Workbook(path: Path, sheet: str, marker: str) -> None:
    """Require an actual row for the selected listing, beyond the sheet headers."""

    with closing(load_workbook(path, read_only=True)) as book:
        rows = book[sheet].iter_rows(min_row=2, values_only=True)
        Require(any(marker in row for row in rows))


def _Reports(scope: Any, report: _Cases, instrument: dict, bond: dict) -> None:
    """Inspect generated reports in the private run directory, including scoped account details."""

    def Markdown(key: str, args: tuple[str, ...], markers: tuple[str, ...]) -> None:
        """Read a fresh file and its HTML companion when requested."""

        path = Path(key + ".md")
        Require(not path.exists())
        report.Command(*args, "--output", str(path))
        _Contains(path.read_text(encoding="utf-8"), *markers)

        if "--html" in args:
            _Contains(path.with_suffix(".html").read_text(encoding="utf-8"), "<html", *markers)

    def Excel(filename: str, sheet: str, marker: str, *args: str) -> None:
        """Test the explicit and default workbook names separately."""

        path = Path(filename)
        Require(not path.exists())
        report.Command(*args)
        _Workbook(path, sheet, marker)

    for key, args, markers in (
        ("cli.list", ("--no-cache",), ("SBER", FIGI)),
        ("cli.search", ("^SBER$", "--html"), ("SBER", FIGI)),
        ("cli.search-literal", (FIGI,), ("SBER", FIGI)),
        ("cli.info", ("--figi", FIGI, "--class-code", "TQBR"), ("SBER", FIGI)),
        ("cli.prices", (instrument["uid"], "GAZP:TQBR"), ("SBER", "GAZP")),
        ("cli.calendar", (bond["uid"],), ("Payment date", bond["ticker"])),
        ("cli.account", (), ("User accounts", scope.account)),
        ("cli.user-info", (), ("Full user information", scope.account, "Tariff name")),
        ("cli.limits", (), ("Withdrawal limits", "RUB")),
        ("cli.deals", ("week", "--no-cancelled", "--html"), ("operations", "Summary")),
        ("cli.overview", (), ("Open positions", "Portfolio cost", scope.account)),
        ("cli.overview-digest", (), ("Portfolio cost", scope.account)),
        ("cli.overview-positions", (), ("Volume (blocked)", scope.account)),
        ("cli.overview-orders", (), ("Active orders", scope.account)),
        ("cli.overview-analytics", (), ("Current total portfolio cost", scope.account)),
        ("cli.overview-calendar", (), ("Bond payments calendar", scope.account)),
    ):
        report.Run(key, partial(Markdown, key, args, markers))

    report.Run("cli.list-xlsx", lambda: Excel("dump.sandbox.xlsx", "Shares", FIGI))
    report.Run("cli.bonds-xlsx", lambda: Excel(
        "bonds.xlsx", "Extended bonds data", bond["ticker"], bond["uid"], "--output", "bonds.xlsx",
    ))


def _Local(scope: Any, report: _Cases) -> None:
    """Check help, package identity and exact local failures with no provider interactions."""

    def Reject(*args: str, expected: int) -> None:
        """A usage, credential or local file error cannot make a trading or account request."""

        start = len(scope.calls)
        CLI(scope, *args, expected=expected)
        Require(len(scope.calls) == start)

    report.Run("cli.help", lambda: _Contains(report.Command(), "--sandbox", "--history", "--buy"))
    report.Run("cli.version", lambda: _Contains(report.Command(), "TKSBrokerAPI", version("tksbrokerapi")))

    with patch.dict(os.environ, {"TKS_SANDBOX_TOKEN": ""}):
        report.Run("cli.missing-token", lambda: Reject("--account", expected=5), expected_error=True)

    for key, args, expected in (
        ("cli.bad-lots", ("--ticker", "SBER", "--buy", "0"), 2),
        ("cli.bad-limit", ("--buy-limit", "1"), 2),
        ("cli.bad-depth", ("--ticker", "SBER", "--price", "--depth", "0"), 2),
        ("cli.missing-csv", ("--load-history", "missing.csv"), 9),
    ):
        report.Run(key, partial(Reject, *args, expected=expected), expected_error=True)


def _Candles(path: Path, separator: str = ",") -> list[datetime]:
    """Validate time ordering, price bounds and traded volume in the seven-column UTC export."""

    times = []

    with path.open(encoding="utf-8", newline="") as source:
        for day, clock, opened, high, low, close, volume in csv.reader(source, delimiter=separator):
            times.append(datetime.strptime(f"{day} {clock}", "%Y.%m.%d %H:%M"))
            prices = tuple(map(Decimal, (opened, close, low, high)))
            Require(all(value.is_finite() and value > 0 for value in prices))
            Require(min(prices) == prices[2] and max(prices) == prices[3] and int(volume) >= 0)

    Require(len(times) > 2 and times == sorted(set(times)))

    return times


def _History(scope: Any, report: _Cases, instrument: dict) -> None:
    """Cross-check a real hourly download, SDK reload, both chart engines and one cron iteration."""

    path = Path("candles.csv")

    def Download() -> list[datetime]:
        """Require a new candle file from this download."""

        Require(not path.exists())
        report.Command("-14", "--ticker", "SBER:TQBR", "--interval", "hour", "--output", str(path))

        return _Candles(path)

    def History() -> None:
        """Check the classic SDK's loaded timestamps against the CSV and validate a second timeframe."""

        client = scope.client
        loaded = client.LoadHistory(str(path), show=False)
        Require(loaded["datetime"].tolist() == times)
        client.ResolveInstrument(uid=instrument["uid"])
        daily = client.History(start="-30", interval="day", show=False)
        Require(len(daily) > 2 and daily["date"].is_monotonic_increasing and daily["date"].is_unique)
        Require((daily["high"] >= daily["low"]).all() and (daily["volume"] >= 0).all())

    def Charts() -> None:
        """Only files created in the corresponding command can satisfy either renderer."""

        for mode, marker in (("i", 'id="chart-spec"'), ("ni", "<svg")):
            report.Command(mode)
            _Contains(Path("index.html").read_text(encoding="utf-8"), "<html", marker, path.name)
            _Contains(Path("index.html.md").read_text(encoding="utf-8"), path.name)
            Path("index.html").unlink()
            Path("index.html.md").unlink()

    def EndCycle(seconds: float) -> None:
        """Interrupt the infinite scheduler only after workers return from their real network calls."""

        if seconds == 813:
            raise KeyboardInterrupt

        time.sleep(seconds)

    def Updater() -> None:
        """Run one complete scheduled export with a non-default delimiter."""

        with patch.object(api, "sleep", EndCycle):
            report.Command(
                "SBER:TQBR", "--date-start", "-14", "--interval", "hour",
                "--crontab", "* * * * *", "--wait-after-iteration", "813", "--csv-sep", ";", "--output", "updates",
            )

        _Candles(Path("updates/SBER%3ATQBR_hour.csv"), ";")

    times = report.Run("cli.history", Download)
    report.Run("cli.load-history", lambda: _Contains(report.Command(str(path)), f"[{len(times)}] rows"))
    report.Run("sdk.history", History)
    report.Run("cli.render-chart", Charts)
    report.Run("cli.history-auto-updater", Updater)


def _Select(scope: Any) -> tuple[dict, dict]:
    """Verify each native identifier and choose a currently listed fixed-coupon sovereign bond."""

    client = scope.client
    stock = client.ResolveInstrument(ticker="SBER", classCode="TQBR")
    Require(stock["figi"] == FIGI and stock["uid"] and stock["currency"] == "rub" and stock["lot"] > 0)
    Require(client.ResolveInstrument(figi=FIGI, class_code="TQBR")["uid"] == stock["uid"])
    Require(client.ResolveInstrument(uid=stock["uid"])["figi"] == FIGI)
    Require(any(row["uid"] == stock["uid"] for row in client.SearchInstruments("^SBER$", show=False)["Shares"].values()))
    maturity = (datetime.now(UTC) + timedelta(days=365)).date().isoformat()
    bond = min((
        row for row in client.iList["Bonds"].values()
        if row.get("ticker", "").startswith("SU262") and row.get("apiTradeAvailableFlag") is True
        and row.get("uid") and row.get("figi") and row.get("maturityDate", "") > maturity
    ), key=lambda row: row["maturityDate"])

    return stock, bond


def _Quote(value: dict) -> Decimal:
    """Decode a native quotation without rounding a trade price through a float."""

    return DecodeQuotation(value, unit="native").value


def _Market(scope: Any, report: _Cases, stock: dict, bond: dict) -> None:
    """Verify listing-specific book levels and coupon rows, including their public SDK representations."""

    client = scope.client

    def Price() -> None:
        """Require both the requested depth and printed identity, even outside trading hours."""

        start = len(scope.calls)
        text = report.Command("--ticker", "SBER", "--class-code", "TQBR", "--depth", "5")
        book = _One(scope, start, "GetOrderBook")
        Require(book["depth"] == 5 and book["instrumentUid"] == stock["uid"])
        marker = "Depth of Market: [5]" if book["asks"] or book["bids"] else "currently empty"
        _Contains(text, "SBER", FIGI, marker)

    def Prices() -> None:
        """Bind both sides of the parsed SDK book to the same broker response."""

        client.ResolveInstrument(uid=stock["uid"])
        start = len(scope.calls)
        result = client.GetCurrentPrices(show=False)
        book = _One(scope, start, "GetOrderBook")
        Require(book["figi"] == FIGI and book["instrumentUid"] == stock["uid"])

        for side, field in (("buy", "asks"), ("sell", "bids")):
            expected = [(float(_Quote(row["price"])), int(row["quantity"])) for row in book[field]]
            Require([(row["price"], row["quantity"]) for row in result[side]] == expected)

        Require((result["lastPrice"] or result["closePrice"] or 0) > 0)
        rows = client.GetListOfPrices(["SBER:TQBR", "GAZP:TQBR"])
        Require(len(rows) == 2 and {row["ticker"] for row in rows} == {"SBER", "GAZP"})

    def Bonds() -> Any:
        """Require one enriched listing with actual coupon evidence."""

        table = client.ExtendBondsData([bond["uid"]])
        Require(len(table) == 1 and not table.attrs["incomplete_schedules"])
        row = table.iloc[0]
        Require(row["uid"] == bond["uid"] and row["figi"] == bond["figi"] and row["calendar"])

        return table

    def Coupons() -> None:
        """Compare broker coupon numbers with the derived schedule and its exported listing."""

        events = client.RequestBondCoupons(bond)["events"]
        calendar = client.CreateBondsCalendar(table, xlsx=True)
        Require(len(events) == len(calendar) > 0 and set(calendar["uid"]) == {bond["uid"]})
        Require({int(row["couponNumber"]) for row in events} == set(calendar["couponNumber"].astype(int)))
        _Workbook(Path("calendar.xlsx"), "Bond payments calendar", bond["ticker"])

    report.Run("cli.price", Price)
    report.Run("sdk.prices", Prices)
    table = report.Run("sdk.bonds", Bonds)
    report.Run("sdk.coupons", Coupons)


class _PlacementRejected(RuntimeError):
    """The selected bond failed solely on its placement price. Keep the report failed."""


class _EmptyPlacement(_PlacementRejected):
    """The provider returned an explicit zero amount with an empty currency."""


class _UnlabelledPlacement(_PlacementRejected):
    """A nonzero price was returned without a usable currency."""


def _PlacementFailure(value: object) -> type[_PlacementRejected] | None:
    """Classify an already rejected value locally. Never infer a denomination or a replacement."""

    # Scope, pagination or error evidence must never disappear with a rejected MoneyValue.
    if not isinstance(value, dict) or not value.keys() <= {"currency", "units", "nano"}:
        return None

    if any(isinstance(item, (dict, list)) for item in value.values()):
        return None

    try:
        DecodeMoney(value)
    except (TypeError, ValueError, ArithmeticError):
        if value.get("currency") == "":
            if value == {"units": "0", "nano": 0, "currency": ""} and type(value["nano"]) is int:
                return _EmptyPlacement

            try:
                if DecodeQuotation(value, unit="placement_price").value:
                    return _UnlabelledPlacement
            except (TypeError, ValueError, ArithmeticError):
                return _PlacementRejected

        return _PlacementRejected

    return None


class _ReadTransport:
    """Route public projection adapters through the same sandbox guard as the CLI."""

    def __init__(self, scope: Any) -> None:
        """Borrow the guarded transport for exactly one report."""

        self.scope = scope

    def Post(self, url: str, body: dict) -> dict:
        """Accept only native sandbox report URLs."""

        prefix = TKS_SANDBOX_REST_URL + "/tinkoff.public.invest.api.contract.v1."
        Require(url.startswith(prefix))

        return self.scope.rpc(url.removeprefix(prefix), **body)

    def Close(self) -> None:
        """Retire this adapter without closing the guard-owned transport."""

        self.scope = None


def _Snapshots(scope: Any, report: _Cases, bond: dict) -> None:
    """Save live sandbox observations and replay the installed offline commands without network access."""

    account = AccountRef("t-invest", Environment.SANDBOX, scope.account)
    config = SessionConfig(account, TKS_SANDBOX_REST_URL)

    def Snapshot() -> Decimal:
        """Reconcile the observed RUB NAV with the saved overview projection."""

        rows = ReadTInvestOverviewSnapshot(config, lambda _: _ReadTransport(scope), include_orders=True)
        wire = SerializeProjection(rows.name, rows.data)
        totals = ReadOverview(wire).data["totals"]
        Require(totals["known_value"] == totals["nav"] == rows.data["nav"] > 0)
        Path("snapshot.json").write_text(wire, encoding="utf-8")

        return totals["nav"]

    def Bonds() -> None:
        """Serialize one public bond projection, including its pricing and coupon enrichment."""

        start = len(scope.calls)
        identity = {key: bond[key] for key in ("uid", "figi", "ticker", "classCode")}

        if bond.get("isin"):
            identity["isin"] = bond["isin"]

        def Selected() -> dict[int, dict]:
            """Keep raw catalogue positions so omitted listings can be matched to decoder issues."""

            return {
                index: listing for index, listing in enumerate(_One(scope, start, "Bonds")["instruments"])
                if isinstance(listing, dict) and listing.get("uid") == bond["uid"]
            }

        def Exact(terms: BondTerms) -> bool:
            """Reject aliases and contradictory raw evidence before any enrichment read."""

            ref = terms.instrument.primary

            if ref.namespace != "instrument_uid" or ref.value != bond["uid"]:
                return False

            listing, = Selected().values()
            Require(all(listing.get(key) == value for key, value in identity.items()))

            return True

        Require(all(isinstance(value, str) and value and value.strip() == value for value in identity.values()))
        # Match the classic client's full catalogue. The SDK defaults to the narrower BASE scope.
        selection = BondCatalogue(include_all=True)
        projection = ReadBondReport(
            config, lambda _: _ReadTransport(scope), selection=selection,
            instruments=[bond["uid"]], predicate=Exact, groups=("pricing",),
        )
        listings = Selected()
        Require(len(listings) == 1)
        listing, = listings.values()
        Require(all(listing.get(key) == value for key, value in identity.items()))
        Require(projection.name == "bond_report" and projection.data["include_all"] is True)
        issues = [item for item in projection.data["issues"] if item["index"] in listings]

        if len(issues) == 1 and issues[0]["reason"] == "invalid_listing":
            observed = projection.data["observed_at"]

            try:
                DecodeBonds(config, selection, {"instruments": [listing]}, observed_at=observed)
            except (ValueError, TypeError, ArithmeticError) as error:
                failure = _PlacementFailure(listing.get("placementPrice"))

                if failure is None:
                    raise

                Require(not projection.data["rows"] and len(scope.calls) == start + 1)
                # Offline negative control only. Discard its result and never alter the original evidence.
                other = {key: value for key, value in listing.items() if key != "placementPrice"}
                DecodeBonds(config, selection, {"instruments": [other]}, observed_at=observed)

                raise failure from error

        Require(all(item["reason"] != "conflicting_listing_aliases" for item in issues))
        Require(not issues)
        row, = projection.data["rows"]
        Require(row["namespace"] == "instrument_uid" and row["instrument_id"] == bond["uid"])
        Require(all(row[key] == value for key, value in identity.items()))
        Require(not row["errors"])
        page = _One(scope, start, "GetBondCoupons")
        Require(
            page.get("hasNext", False) is False and page.get("partial", False) is False
            and page.get("isPartial", False) is False and page.get("isConsistent", True) is True
            and page.get("nextPageToken", "") == "" and page.get("nextCursor", "") == ""
        )
        numbers = {int(event["couponNumber"]) for event in page["events"]}
        Require(len(page["events"]) == len(numbers) == len(row["calendar"]) > 0)
        # A gap among historical coupons can leave the future cash flows and maturity intact.
        Require(max(numbers) - min(numbers) + 1 == len(numbers))
        Require(numbers == {item["couponNumber"] for item in row["calendar"]})
        Require(row["schedule_reason"] in (None, "unconfirmed_entitlement", "coupon_record_date_passed"))
        wire = SerializeProjection(projection.name, projection.data)
        Path("bonds.json").write_text(wire, encoding="utf-8")

    def OverviewCLI() -> None:
        """Require matching typed totals after the offline JSON round trip."""

        start = len(scope.calls)
        report.Command("snapshot.json", "--format", "json", "--output", "view.json")
        envelope = DeserializeProjection(Path("view.json").read_text(encoding="utf-8"))
        Require(envelope["name"] == "overview" and envelope["data"]["totals"]["nav"] == nav)
        Require(len(scope.calls) == start)

    def BondCLI() -> None:
        """Filter the saved projection by exact UID and check the exported result."""

        start = len(scope.calls)
        result = report.Command("bonds.json", "--instrument-id", bond["uid"], "--format", "markdown")
        _Contains(result, bond["ticker"], bond["uid"])
        Require(len(scope.calls) == start)

    nav = report.Run("sdk.snapshot", Snapshot)

    with patch.dict(os.environ, {"TKS_SANDBOX_TOKEN": ""}):
        report.Run("cli.saved-overview", OverviewCLI)

    report.Run("sdk.bond-report", Bonds)

    with patch.dict(os.environ, {"TKS_SANDBOX_TOKEN": ""}):
        report.Run("cli.saved-bonds", BondCLI)


def _Accounts(scope: Any, report: _Cases) -> None:
    """Compare classic and normalized cash, operations, limits and analytics on a fresh account."""

    legacy = scope.client
    account = AccountRef("t-invest", Environment.SANDBOX, scope.account)

    def Portfolio() -> Decimal:
        """Require consistent positive cash and no securities before any orders are submitted."""

        with api.TInvest(sandbox=True, accountId=scope.account) as client:
            snapshot = client.ReadPortfolio()
            positions = client.ReadPositions()

        Require(snapshot.account == positions.scope.account == account and not positions.value.securities)
        cash, = positions.value.money
        Require(cash.currency == "RUB" and cash.amount > 0 and not any(m.amount for m in positions.value.blocked_money))
        Require(_Quote(legacy.RequestPortfolio()["totalAmountPortfolio"]) == cash.amount)

        return cash.amount

    def Overview() -> None:
        """Reconcile exact free RUB and verify the allocation result."""

        view = legacy.Overview(show=False)
        Require(view["analytics"]["allocationComplete"] and view["analytics"]["distrByAssets"])
        Require(view["stat"]["fundsNanos"]["rub"]["free"] == cash * 10**9)
        Require(not view["stat"]["orders"] and not view["stat"]["stopOrders"])

    def Operations() -> None:
        """Require the bounded UTC window and a complete cursor response for the same account."""

        end = datetime.now(UTC)
        interval = OperationsRequest(end - timedelta(days=1), end)

        with api.TInvest(sandbox=True, accountId=scope.account) as client:
            history = client.ReadOperations(interval)
            cursor = client.ReadOperationsByCursor(CursorRequest(interval))

        Require(history.scope.account == cursor.scope.account == account and history.pages == cursor.pages == 1)
        deals, _ = legacy.Deals(start="week", show=False)
        Require(isinstance(deals, list) and len(history.items) == len(cursor.items))

    def Limits() -> None:
        """Check both withdrawal-limit adapters before any reservations."""

        with api.TInvest(sandbox=True, accountId=scope.account) as client:
            limits = client.ReadWithdrawLimits()

        Require(limits.scope.account == account and any(row.currency == "RUB" for row in limits.available))
        Require(legacy.OverviewLimits()["limits"]["money"]["rub"] == float(cash))

    def User() -> None:
        """Use token-level calls only. OverviewUserInfo would inspect every account's margin."""

        Require(legacy.RequestUserInfo()["tariff"] and legacy.RequestTariffLimits()["unaryLimits"])

    cash = report.Run("sdk.portfolio", Portfolio)
    report.Run("sdk.overview", Overview)
    report.Run("sdk.operations", Operations)
    report.Run("sdk.limits", Limits)
    report.Run("sdk.user-info", User)


def TradingStatus(scope: Any, instrument: dict) -> str:
    """Return a controlled skip reason only for a complete, matching trading-status response."""

    row = scope.client.RequestTradingStatus()
    Require(isinstance(row, dict) and not {"code", "error"}.intersection(row))
    Require(row.get("figi") == instrument["figi"] and row.get("instrumentUid") == instrument["uid"])
    status = row.get("tradingStatus")
    flags = ("apiTradeAvailableFlag", "marketOrderAvailableFlag", "limitOrderAvailableFlag")
    Require(isinstance(status, str) and status in TKS_TRADING_STATUSES and status != "SECURITY_TRADING_STATUS_UNSPECIFIED")
    Require(all(type(row.get(name)) is bool for name in (*flags, "onlyBestPrice")))

    if status != "SECURITY_TRADING_STATUS_NORMAL_TRADING":
        return "market-closed"

    if not all(row[name] for name in flags) or row["onlyBestPrice"]:
        return "orders-unavailable"

    return ""


def _Session(scope: Any, stock: dict) -> tuple[str, Decimal, Decimal]:
    """Choose exact passive RUB prices inside the exchange bands. Reject missing or crossed quotes."""

    scope.client.ResolveInstrument(uid=stock["uid"])
    reason = TradingStatus(scope, stock)

    if reason or not scope.trading:
        return reason or "orders-unavailable", Decimal(0), Decimal(0)

    book = scope.rpc("MarketDataService/GetOrderBook", instrumentId=stock["uid"], depth=1)
    Require(book["instrumentUid"] == stock["uid"] and book["figi"] == FIGI)
    tick = _Quote(stock["minPriceIncrement"])
    Require(tick > 0 and all(isinstance(book[field], list) for field in ("bids", "asks")))

    for field in ("bids", "asks"):
        if book[field]:
            Require(len(book[field]) == 1 and int(book[field][0]["quantity"]) > 0)

    if any(not book[field] or int(book[field][0]["quantity"]) < 2 for field in ("bids", "asks")):
        return "orders-unavailable", Decimal(0), Decimal(0)

    bid, ask = (_Quote(book[side][0]["price"]) for side in ("bids", "asks"))
    Require(0 < bid <= ask and ask * stock["lot"] * 2 < 80000)
    low = (bid * Decimal("0.98") // tick) * tick
    high = ((ask * Decimal("1.02") // tick) + 1) * tick

    if "limitDown" in book:
        low = max(low, (_Quote(book["limitDown"]) // tick + 1) * tick)

    if "limitUp" in book and _Quote(book["limitUp"]):
        high = min(high, (_Quote(book["limitUp"]) // tick) * tick)

    if not 0 < low < bid - tick or high <= ask + tick:
        return "orders-unavailable", Decimal(0), Decimal(0)

    return "", low, high


def _Preview(scope: Any, stock: dict, price: Decimal) -> None:
    """Check one lot's non-margin ceiling, exact principal and buy-side fees before trading."""

    quote = Quotation(price, "RUB")

    with api.TInvest(sandbox=True, accountId=scope.account) as client:
        lots = client.ReadMaxLots(MaxLotsRequest(stock["uid"], quote))
        result = client.ReadOrderPrice(PreviewRequest(stock["uid"], TradeSide.BUY, 1, quote))

    Require(result.scope.account == lots.scope.account and lots.scope.account.account_id == scope.account)
    Require(lots.buy_max_lots >= 2 and result.clean_amount.amount == price * stock["lot"])
    Require(result.total_amount.currency == "RUB" and result.total_amount.amount >= result.clean_amount.amount)


def _Async(scope: Any, report: _Cases, stock: dict, price: Decimal) -> None:
    """Submit once by UUID, verify both ID namespaces, then cancel the exact exchange order."""

    uid = stock["uid"]
    request = str(uuid4())

    def Submit() -> str:
        """An intent receipt alone cannot establish that the order was accepted."""

        start = len(scope.calls)

        with scope.Write("PostSandboxOrderAsync", stock):
            text = report.Command(request, "Buy", uid, "1", "--limit", str(price))

        Require(text.strip() == "1 NEW 0/1 lots")
        Require(_One(scope, start, "PostSandboxOrderAsync")["orderRequestId"] == request)
        row = _One(scope, start, "GetSandboxOrderState")
        Require(row["orderRequestId"] == request and row["instrumentUid"] == uid and row["figi"] == FIGI)

        return row["orderId"]

    def State() -> None:
        """Require an actual provider lookup of the order placed above."""

        start = len(scope.calls)
        text = report.Command("request", request)
        Require(text.strip() == "1 NEW 0/1 lots" and _One(scope, start, "GetSandboxOrderState")["orderId"] == exchange)

    def Reconcile() -> None:
        """Cross-check the regular order through the SDK exchange-ID namespace."""

        with api.TInvest(sandbox=True, accountId=scope.account) as client:
            state = client.ReconcileOrder(exchange, id_type="exchange")

        Require(state.request_id == request and state.instrument_uid == uid and state.status == "NEW")
        Require(state.requested == 1 and state.executed == 0 and state.initial_price.amount == price)

    def Cancel() -> None:
        """Confirm the cancellation key, terminal state and empty active directory."""

        key = str(uuid4())
        start = len(scope.calls)

        with scope.Write("CancelSandboxOrders", exchange):
            text = report.Command(key, "Buy", "exchange", exchange, "--instrument", uid)

        Require(text.strip() == "1 CANCELLED 0/1 lots")
        Require(_One(scope, start, "CancelSandboxOrders")["orderRequestId"] == key)
        Require(_One(scope, start, "GetSandboxOrderState")["orderId"] == exchange)
        Require(scope.client.RequestPendingOrders() == [])

    exchange = report.Run("cli.orders.submit", Submit)
    report.Run("cli.orders.state", State)
    report.Run("sdk.reconcile", Reconcile)
    report.Run("cli.orders.cancel", Cancel)


def _Position(scope: Any, stock: dict, lots: int, *, previous: int | None = None) -> None:
    """Observe settlement only while a complete portfolio still shows the exact pre-fill units."""

    for delay in (0, 3, 5):
        if delay:
            time.sleep(delay)

        rows = [
            row for row in scope.client.RequestPortfolio()["positions"]
            if row["instrumentType"] != "currency"
        ]
        Require(len(rows) <= 1 and all(row["figi"] == FIGI and row["instrumentUid"] == stock["uid"] for row in rows))
        amount = _Quote(rows[0]["quantity"]) if rows else 0

        if amount == lots * stock["lot"]:
            return

        Require(previous is not None and amount == previous * stock["lot"])

    raise RuntimeError("Sandbox position did not reconcile")


def _Trade(scope: Any, report: _Cases, stock: dict, low: Decimal, high: Decimal) -> None:
    """Match one write per step to its receipt, order state and effect on this temporary account."""

    client = scope.client
    uid = stock["uid"]

    def Submit(*args: str, stop: bool = False, sdk: Callable | None = None) -> str:
        """Check the public return and independently retained transport evidence for the same order."""

        method = "PostStopOrder" if stop else "PostOrder"
        field = "stopOrderId" if stop else "orderId"
        start = len(scope.calls)

        with scope.Write(method, stock):
            if sdk:
                client.ResolveInstrument(uid=uid)
                result = sdk()

            else:
                report.Command(*args)

        reply = _One(scope, start, method)
        Require(not client.Paused)

        if sdk:
            Require(result[field] == reply[field])

        return reply[field]

    def Pending(side: str, target: Decimal, *args: str, stop: bool = False, sdk: Callable | None = None) -> str:
        """Verify the exact exchange or stop ID, direction, size, listing and target price."""

        order = Submit(*args, "--uid", uid, stop=stop, sdk=sdk)
        row, = client.RequestStopOrders() if stop else client.RequestPendingOrders()
        Require(row["stopOrderId" if stop else "orderId"] == order and int(row["lotsRequested"]) == 1)
        Require(row.get("instrumentUid", uid) == uid and row["figi"] == FIGI)
        Require(row["direction"] == ("STOP_ORDER_DIRECTION_" if stop else "ORDER_DIRECTION_") + side)
        Require(_Quote(row["stopPrice" if stop else "initialSecurityPrice"]) == target)

        if not stop:
            Require(row["executionReportStatus"] == "EXECUTION_REPORT_STATUS_NEW" and int(row["lotsExecuted"]) == 0)

        return order

    def Cancel(order: str, *, stop: bool = False) -> None:
        """Cancel only an observed order and check it disappeared from the matching active list."""

        method = "CancelStopOrder" if stop else "CancelOrder"
        start = len(scope.calls)

        with scope.Write(method, order):
            if report.key.startswith("cli."):
                report.Command(order)

            else:
                client.CloseOrders([order])

        _One(scope, start, method)
        Require(not client.Paused and (client.RequestStopOrders() if stop else client.RequestPendingOrders()) == [])

        if not stop:
            state = scope.rpc("OrdersService/GetOrderState", accountId=scope.account, orderId=order)
            Require(state["executionReportStatus"] == "EXECUTION_REPORT_STATUS_CANCELLED" and int(state["lotsExecuted"]) == 0)

    def Fill(before: int, after: int, *args: str, sdk: Callable | None = None) -> None:
        """Require the requested lots and the observed portfolio delta, never resubmitting a write."""

        order = Submit(*args, sdk=sdk)

        for delay in (0, 3, 5):
            if delay:
                time.sleep(delay)

            row = scope.rpc("OrdersService/GetOrderState", accountId=scope.account, orderId=order)
            Require(row["orderId"] == order and row["instrumentUid"] == uid and row["figi"] == FIGI)
            Require(row["direction"] == ("ORDER_DIRECTION_BUY" if after > before else "ORDER_DIRECTION_SELL"))

            if row["executionReportStatus"] != "EXECUTION_REPORT_STATUS_NEW":
                break

            Require(int(row["lotsRequested"]) == abs(after - before) and int(row["lotsExecuted"]) == 0)

        Require(row["executionReportStatus"] == "EXECUTION_REPORT_STATUS_FILL")
        Require(int(row["lotsRequested"]) == int(row["lotsExecuted"]) == abs(after - before))

        if report.key == "cli.buy-limit":
            Require(0 < _Quote(row["executedOrderPrice"]) <= high)

        _Position(scope, stock, after, previous=before)

    def Reserved() -> None:
        """One of two lots is reserved. Custody counts units and the overview reports lots."""

        view = client.Overview()
        holding, = view["stat"]["Shares"]
        wallet, = view["raw"]["positions"]["securities"]
        Require(holding["figi"] == FIGI and holding["lots"] == 2 and holding["availableLots"] == 1)
        Require(wallet["instrumentUid"] == uid and int(wallet["blocked"]) == int(wallet["balance"]) == stock["lot"])
        Require(client.GetLimitOrderIDs(view) == [reserved])

    def Released() -> None:
        """Confirm that cancelling the passive order releases both lots before a close."""

        row, = client.RequestPendingOrders()
        Require(row["orderId"] == reserved)
        Cancel(reserved)
        holding, = client.Overview()["stat"]["Shares"]
        Require(holding["figi"] == FIGI and holding["lots"] == holding["availableLots"] == 2)

    def Flat() -> None:
        """Check no trade, security reservation or order remains before the account guard takes over."""

        _Position(scope, stock, 0)
        wallet = client.RequestPositions()
        Require(not wallet["securities"] and not any(_Quote(row) for row in wallet["blocked"]))
        Require(client.RequestPendingOrders() == client.RequestStopOrders() == [])

    report.Run("sdk.preview", lambda: _Preview(scope, stock, low))
    _Async(scope, report, stock, low)
    limit = report.Run("sdk.buy-limit", lambda: Pending("BUY", low, sdk=lambda: client.BuyLimit(1, low)))
    report.Run("sdk.cancel-limit", lambda: Cancel(limit))
    stop = report.Run("sdk.buy-stop", lambda: Pending("BUY", high, stop=True, sdk=lambda: client.BuyStop(1, high)))
    report.Run("sdk.cancel-stop", lambda: Cancel(stop, stop=True))
    generic = report.Run("cli.order", lambda: Pending("BUY", low, "Buy", "Limit", "1", str(low)))
    report.Run("cli.close-order", lambda: Cancel(generic))
    entry = report.Run("cli.buy-stop", lambda: Pending("BUY", high, "1", str(high), stop=True))
    report.Run("cli.close-orders", lambda: Cancel(entry, stop=True))

    report.Run("cli.buy", lambda: Fill(0, 2, "2", "--uid", uid))
    reserved = report.Run("cli.sell-limit", lambda: Pending("SELL", high, "1", str(high)))
    report.Run("sdk.reserved", Reserved)
    report.Run("sdk.released", Released)
    report.Run("cli.sell", lambda: Fill(2, 1, "1", "--uid", uid))
    report.Run("cli.close-trade", lambda: Fill(1, 0, "--uid", uid))

    report.Run("sdk.buy", lambda: Fill(0, 1, sdk=client.Buy))
    protective = report.Run("cli.sell-stop", lambda: Pending("SELL", low, "1", str(low), "0", "SL", stop=True))
    report.Run("sdk.cancel-protection", lambda: Cancel(protective, stop=True))
    report.Run("cli.close-trades", lambda: Fill(1, 0, uid))
    report.Run("cli.trade", lambda: Fill(0, 1, "Buy", "1", "--uid", uid))
    report.Run("sdk.sell", lambda: Fill(1, 0, sdk=client.Sell))
    report.Run("cli.buy-limit", lambda: Fill(0, 1, "1", str(high), "--uid", uid))
    report.Run("cli.close-all", lambda: Fill(1, 0, "--uid", uid))
    report.Run("sdk.flat", Flat)


def Exercise(scope: Any, report: Any) -> None:
    """Stop on uncertain evidence. A failed placement price does not invalidate the stock session."""

    Require(scope.account and scope.client.accountId == scope.account and scope.client.server == TKS_SANDBOX_REST_URL)
    cases = _Cases(scope, report)
    _Local(scope, cases)
    stock, bond = cases.Run("sdk.instruments", lambda: _Select(scope))
    _Reports(scope, cases, stock, bond)
    _Market(scope, cases, stock, bond)
    _History(scope, cases, stock)
    _Accounts(scope, cases)
    try:
        _Snapshots(scope, cases, bond)
    except _PlacementRejected:
        # Report.Run already recorded FAIL. Its dependent saved bond command stays blocked.
        scope._Check()

    reason, low, high = cases.Run("sdk.trading-status", lambda: _Session(scope, stock))

    if reason:
        for action in TRADES:
            report.Skip("cli." + action.split()[0][2:], reason)

        for command in ORDER_COMMANDS:
            report.Skip("cli.orders." + command, reason)

        for key in SDK_TRADES:
            report.Skip(key, reason)

        return

    _Trade(scope, cases, stock, low, high)
