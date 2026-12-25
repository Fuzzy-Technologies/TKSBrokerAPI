"""Regression checks for the 1.x CLI, order receipts and instrument workbook."""

import json
import logging
import sys
from decimal import Decimal
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook
from order_contract_fixtures import OrderExample

from tksbrokerapi import TKSBrokerAPI as broker


@pytest.fixture
def sandbox_requests(monkeypatch, tmp_path):
    """Run the normal console entry point with a local catalog and synthetic broker receipts."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "synthetic")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "example-account")
    instrument = {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": 1, "currency": "rub", "currentPrice": {"lastPrice": 100}}
    catalog = {category: {} for category in broker.TKS_INSTRUMENTS}
    catalog["Shares"]["DEMO"] = {**instrument, "nominal": {"units": "1", "nano": 500000000}}
    Path("dump.sandbox.json").write_text(json.dumps(catalog), encoding="utf8")
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByTicker", lambda *args, **kwargs: instrument)
    submitted = []
    responses = []

    def Send(client, url, **kwargs):
        """Capture each synthetic request in dispatch order."""

        assert url.startswith("https://sandbox-invest-public-api.tbank.ru/rest/")
        payload = kwargs.get("_internalBody", client.body)
        submitted.append((url.rsplit("/", 1)[-1], payload if isinstance(payload, dict) else json.loads(payload)))

        return responses.pop(0)

    def Run(*args):
        """Return the process exit code of the parsed CLI command."""

        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--ticker", "DEMO", *args])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        return result.value.code

    monkeypatch.setattr(broker.TinkoffBrokerServer, "SendAPIRequest", Send)

    return Run, submitted, responses


@pytest.fixture
def sandbox_cli(sandbox_requests, monkeypatch):
    """Keep auxiliary quote reads separate from the scripted order receipts."""

    monkeypatch.setattr(broker.TinkoffBrokerServer, "GetCurrentPrices", lambda *args, **kwargs: {"closePrice": 100, "lastPrice": 100})

    return sandbox_requests


@pytest.fixture
def redirected_cli(sandbox_cli, tmp_path, monkeypatch, capsys, encoding):
    """Use the CLI entry point with a strict stdout and optional file diagnostics."""

    run, submitted, responses = sandbox_cli
    output = tmp_path / "stdout.txt"
    log_path = tmp_path / "trade.log"

    def Run(*args: str) -> tuple[int, str, str, str]:
        """Read both console channels and the UTF-8 diagnostic file after the CLI exits."""

        with monkeypatch.context() as redirect, output.open("w", encoding=encoding, errors="strict") as stdout:
            redirect.setattr(sys, "stdout", stdout)
            redirect.setattr(broker.uLog.streamHandler, "stream", stdout)
            redirect.setattr(logging, "raiseExceptions", True)
            status = run("--log-file", str(log_path), *args)

        return status, output.read_text(encoding=encoding), capsys.readouterr().err, log_path.read_text(encoding="utf-8")

    return Run, submitted, responses


@pytest.fixture
def cli_traders(monkeypatch):
    """Observe the live CLI client after it finishes handling the synthetic order."""

    clients = []
    initialize = broker.TinkoffBrokerServer.__init__

    def Initialize(client, *args, **kwargs):
        """Construct the normal trader and retain it for the pause assertions."""

        initialize(client, *args, **kwargs)
        clients.append(client)

    monkeypatch.setattr(broker.TinkoffBrokerServer, "__init__", Initialize)

    return clients


@pytest.mark.parametrize(("args", "depth"), [
    pytest.param([], 1, id="default"),
    pytest.param(["--depth", "1"], 1, id="minimum"),
    pytest.param(["--depth", "5"], 5, id="five-levels"),
    pytest.param(["--depth", "50"], 50, id="fifty-levels"),
])
def test_CliPriceDepth(sandbox_requests, args: list[str], depth: int) -> None:
    """Preserve the requested depth through CLI parsing and order book serialization."""

    run, submitted, responses = sandbox_requests
    responses.append({"asks": [], "bids": []})
    assert run("--price", *args) == 0, "A valid price request failed before reaching the order book"
    assert submitted == [
        ("GetOrderBook", {"instrumentId": "TEST-FIGI", "depth": depth}),
    ], "The CLI changed the requested depth or dispatched an unexpected request"
    assert type(submitted[0][1]["depth"]) is int, "The order book requires an integer depth on the wire"


@pytest.mark.parametrize("args", [
    ["--trade"], ["--buy", "1", "2", "3", "4", "5"], ["--sell", "1", "2", "3", "4", "5"],
    ["--order"], ["--buy-stop", "1", "10", "10", "TP", "Undefined", "extra"], ["--sell-stop"],
    ["--load-history", "missing.csv"], ["--load-history", "missing.csv", "--render-chart", "ni"],
])
def test_InvalidInputNeverSucceeds(sandbox_cli, args):
    """Malformed commands and unavailable inputs fail before any order is sent."""

    run, submitted, _ = sandbox_cli
    assert run(*args) != 0
    assert not submitted


@pytest.mark.parametrize(("args", "receipt", "success"), [
    (["--buy"], {"orderId": "accepted", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, True),
    (["--buy", "1"], {
        "orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
        "lotsExecuted": "1",
    }, True),
    (["--sell"], {"orderId": "rejected", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"}, False),
    (["--trade", "Buy"], {"code": 3, "message": "declined"}, False),
    (["--buy-limit", "1", "128"], {"orderId": "working", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, True),
    (["--sell-limit", "1", "90"], {"orderId": "cancelled", "executionReportStatus": "EXECUTION_REPORT_STATUS_CANCELLED"}, False),
    (["--buy-stop", "1", "128"], {"stopOrderId": "stop"}, True),
    (["--sell-stop", "1", "90"], {"orderId": "wrong-id-type"}, False),
    (["--order", "Buy", "Limit", "1", "110"], {}, False),
])
def test_CliReflectsBrokerAcknowledgement(sandbox_cli, args, receipt, success):
    """Read the actual order receipt and preserve the one-lot market default."""

    run, submitted, responses = sandbox_cli
    responses.append(receipt)
    assert (run(*args) == 0) is success
    assert len(submitted) == 1
    assert submitted[0][1]["quantity"] == "1"


def test_PythonMainReturnsCommandCodes(sandbox_cli):
    """Return the success, rejection and command failure codes to Python callers."""

    _, _, responses = sandbox_cli
    assert broker.Main(version=True) == 0, "A successful Python invocation must return zero"
    assert broker.Main(sandbox=True, load_history="missing.csv") == 9, "An inaccessible file must report local I/O"
    responses.append({"orderId": "rejected", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"})
    assert broker.Main(sandbox=True, ticker="DEMO", buy=[]) == 63, "An explicit rejection must be distinguished from a lost receipt"


@pytest.mark.parametrize("error_type", [KeyboardInterrupt, SystemExit])
@pytest.mark.parametrize("options", [{}, {"list": True}], ids=["cli", "python"])
def test_MainPropagatesInterruptions(monkeypatch, error_type, options):
    """Preserve exceptions that request interruption or termination in either entry point."""

    interruption = error_type(17)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--list"])
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Mock(side_effect=interruption))

    with pytest.raises(error_type) as result:
        broker.Main(**options)

    assert result.value is interruption, "Main replaced an interruption raised by the command"


@pytest.mark.parametrize(("args", "detail"), [
    (["--buy", "2", "105", "95"], {}),
    (["--sell", "2", "95", "105"], {}),
    (["--buy-limit", "2", "105"], {}),
    (["--sell-limit", "2", "95"], {"lotsExecuted": "2", "stages": [{"tradeId": "one", "quantity": "1"}]}),
])
def test_UnverifiedExecutionStopsAfterOneSubmission(sandbox_cli, args: list[str], detail: dict) -> None:
    """Preserve the acknowledged order but report incomplete evidence without another write."""

    run, submitted, responses = sandbox_cli
    responses.extend([
        {"orderId": "exchange", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", **detail},
        {"stopOrderId": "unexpected"},
    ])
    assert run(*args) == 70, "An incomplete fill was reported as fully verified"
    assert [route for route, _ in submitted] == ["PostOrder"], "An unverified fill triggered a second submission"


def test_MissingPartialCountCannotBeReconstructedFromOneStage(sandbox_cli) -> None:
    """A partial receipt gives no evidence that the supplied stage covers every execution."""

    run, submitted, responses = sandbox_cli
    responses.append({
        "orderId": "exchange", "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
        "stages": [{"tradeId": "one", "quantity": "1"}],
    })
    assert run("--buy", "3", "105", "95") == 64, "The CLI reported an unverified partial fill as confirmed"
    assert [route for route, _ in submitted] == ["PostOrder"], "A partial stage authorized protection"


def test_ClassicCliPausesWithAggregateProtection(sandbox_cli, cli_traders) -> None:
    """Keep the partial exit code and single protective write for a classic CLI fallback."""

    run, submitted, responses = sandbox_cli
    entry = OrderExample("PostOrder")["PostOrderResponse"]
    entry.update(orderId="aggregate", lotsRequested="2", lotsExecuted="2", figi="TEST-FIGI")
    del entry["orderRequestId"]
    state = OrderExample("GetOrderState")["OrderState"]
    state.update(entry)
    del state["stages"], state["orderRequestId"]
    responses.extend([entry, state, {"stopOrderId": "profit"}])

    assert run("--buy", "2", "105", "95") == 70, "Classic aggregate protection changed the partial exit code"
    assert len(cli_traders) == 1 and cli_traders[0].Paused, "The CLI did not retain the aggregate fill pause"
    assert [route for route, _ in submitted] == ["PostOrder", "GetOrderState", "PostStopOrder"], (
        "Aggregate protection retried or submitted the second leg"
    )
    stop = submitted[2][1]
    assert (stop["stopOrderType"], stop["quantity"]) == ("STOP_ORDER_TYPE_TAKE_PROFIT", "2"), (
        "The fallback changed the first protective leg or its confirmed quantity"
    )


def test_PartialFillAndRejectedProtection(sandbox_cli):
    """Report the partial fill and end the command immediately after a rejected take profit."""

    run, submitted, responses = sandbox_cli
    entry = {
        "orderId": "partial", "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL", "lotsExecuted": "1",
    }
    state = OrderExample("GetOrderState")["OrderState"]
    state.update(entry, lotsRequested="3", figi="TEST-FIGI")
    del state["orderRequestId"]
    responses.extend([
        entry, state,
        {"code": 3, "message": "declined"},
    ])
    assert run("--buy", "3", "105", "95") == 64, "The CLI hid incomplete protection"
    assert [route for route, _ in submitted] == ["PostOrder", "GetOrderState", "PostStopOrder"]
    assert [submitted[i][1]["quantity"] for i in (0, 2)] == ["3", "1"], "The CLI continued after a refusal"
    assert submitted[-1][1]["stopOrderType"] == "STOP_ORDER_TYPE_TAKE_PROFIT", "The CLI changed stop order"


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize(("scenario", "expected", "sent"), [
    ("confirmed", 0, ["a", "b", "c"]), ("duplicate", 2, []), ("ambiguous", 6, []),
    ("missing", 6, []), ("late-missing", 10, ["a"]), ("absent", 64, ["a"]), ("conflict", 64, ["a"]), ("wrong-kind", 64, ["a"]),
    ("foreign", 64, ["a"]), ("late-conflict", 64, ["a", "b"]),
])
def test_CliCancellationBatchExitCode(sandbox_cli, monkeypatch, capsys, stop, scenario, expected, sent):
    """Check both cancellation routes, including an unresolved second write after a confirmed first."""

    run, submitted, responses = sandbox_cli
    field = "stopOrderId" if stop else "orderId"
    other = "orderId" if stop else "stopOrderId"
    targets = ["a", "b", "c"]
    active = [{field: key} for key in targets]
    overlap = [{other: "b"}] if scenario == "ambiguous" else []
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestPendingOrders", Mock(return_value=overlap if stop else active))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestStopOrders", Mock(return_value=active if stop else overlap))
    timestamp = {"time": "2026-01-05T12:00:00Z"}
    first = {
        "absent": {}, "conflict": {**timestamp, field: "b"}, "wrong-kind": {**timestamp, other: "a"},
        "foreign": {**timestamp, "accountId": "foreign"},
    }.get(scenario, timestamp)
    second = {**timestamp, field: "c"} if scenario == "late-conflict" else timestamp
    responses.extend([first, second, timestamp])
    arguments = {
        "duplicate": ["a", "b", "a"], "missing": ["missing", "a"], "late-missing": ["a", "missing", "b"],
    }.get(scenario, targets)
    assert run("--close-orders", *arguments) == expected
    assert [body[field] for _, body in submitted] == sent, "Unexpected cancellation after failed validation or receipt"

    if expected == 64:
        assert "64 CONNECTOR_WRITE_UNRESOLVED" in capsys.readouterr().err


def test_ExportCatalogWorkbook(sandbox_cli):
    """Read the workbook back and verify the per-type sheets and a converted quotation."""

    run, _, _ = sandbox_cli
    assert run("--list-xlsx") == 0
    book = load_workbook("dump.sandbox.xlsx", read_only=True)

    try:
        assert book.sheetnames == list(broker.TKS_INSTRUMENTS)
        headers, record = book["Shares"].values
        assert record[0] == "DEMO"
        assert record[headers.index("nominal")] == 1.5

    finally:
        book.close()


def test_SameTickerAcrossAssetTypes(monkeypatch, tmp_path):
    """Close and protect the GOLD ETF without selling the share with the same ticker."""

    monkeypatch.chdir(tmp_path)
    share = "BBG000BB07P9"
    etf = "BBG00V9V16J8"
    catalog = {category: {} for category in broker.TKS_INSTRUMENTS}
    catalog["Shares"]["GOLD"] = {"ticker": "GOLD", "figi": share, "lot": 1, "currency": "usd"}
    catalog["Etfs"]["GOLD"] = {"ticker": "GOLD", "figi": etf, "lot": 1, "currency": "rub"}
    Path("dump.sandbox.json").write_text(json.dumps(catalog), encoding="utf8")
    client = broker.TinkoffBrokerServer("synthetic", accountId="example", sandbox=True)
    monkeypatch.setattr(client, "GetCurrentPrices", lambda **kwargs: {"closePrice": 100, "lastPrice": 100})
    calls = []

    def Send(url, **kwargs):
        """Capture actual order identities and return a complete simulated fill."""

        request = json.loads(client.body)
        method = url.rsplit("/", 1)[-1]
        calls.append((method, request))

        if method == "PostStopOrder":
            return {"stopOrderId": f"stop-{request['orderId']}"}

        if method in ("CancelOrder", "CancelStopOrder"):
            return {"time": "2026-01-01T10:00:00Z"}

        return {
            "orderId": f"market-{request['orderId']}", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1",
            "stages": [{"tradeId": f"trade-{len(calls)}", "quantity": "1"}],
        }

    monkeypatch.setattr(client, "SendAPIRequest", Send)
    stats = {key: [] for key in broker.TKS_INSTRUMENTS}
    position = {"ticker": "GOLD", "direction": "Long", "lots": 1, "volume": 1, "blocked": 0, "availableLots": 1}
    stats["Shares"] = [dict(position, figi=share)]
    stats["Etfs"] = [dict(position, figi=etf)]
    client.CloseAllTrades("Etfs", {"stat": stats})
    assert [(m, request["instrumentId"]) for m, request in calls] == [("PostOrder", etf)]
    assert client.ticker == "GOLD" and client.figi == etf
    calls.clear()
    client.ticker = ""
    client.figi = etf
    client.Buy(lots=1, tp=110, sl=90)
    assert [(m, request["instrumentId"]) for m, request in calls] == [
        ("PostOrder", etf), ("PostStopOrder", etf), ("PostStopOrder", etf),
    ]
    assert client.ticker == "GOLD" and client.figi == etf
    calls.clear()
    stats["orders"] = [dict(position, figi=i, orderID=i) for i in (share, etf)]
    stats["stopOrders"] = []
    monkeypatch.setattr(client, "Overview", lambda **kwargs: {"stat": stats})
    client.CloseAllByTicker("GOLD")
    assert [(m, r.get("instrumentId") or r["orderId"]) for m, r in calls] == [
        ("CancelOrder", share), ("PostOrder", share),
    ]


@pytest.mark.parametrize("command", [
    ["--buy"], ["--sell"], ["--trade", "Buy"], ["--trade", "Sell"],
    ["--buy-limit"], ["--sell-limit"], ["--buy-stop"], ["--sell-stop"],
    ["--order", "Buy", "Limit"], ["--order", "Sell", "Stop"],
])
@pytest.mark.parametrize("lots", ["0", "-1", "1.5", "True"])
def test_RejectInvalidLotsBeforeConnection(sandbox_cli, monkeypatch, capfd, caplog, command, lots):
    """Invalid quantities must fail even when the broker would acknowledge an order."""

    run, submitted, responses = sandbox_cli
    responses.append({"orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"})
    market = command[0] in ("--buy", "--sell", "--trade")
    constructor = Mock(wraps=broker.TinkoffBrokerServer)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    assert run(*command, lots, *([] if market else ["100"])) != 0, "CLI accepted an invalid size"
    assert not submitted, "CLI submitted an invalid order"
    constructor.assert_not_called()
    output = capfd.readouterr()
    assert output.out == "" and output.err.count("Invalid lots.") == 1, "Lot validation wrote duplicate diagnostics"
    assert not any("Invalid lots." in row.message for row in caplog.records), "The parser also logged the usage error"


@pytest.mark.parametrize("extra", ["--buy", "--sell", "--buy-limit"])
def test_RepeatedOptionCannotHideInvalidSize(sandbox_cli, capfd, extra):
    """An invalid first order must not become a default purchase."""

    run, submitted, _ = sandbox_cli
    assert run("--buy", "0", extra, *(["1", "100"] if extra == "--buy-limit" else [])) != 0
    assert not submitted, "A later option hid an invalid first order"
    output = capfd.readouterr()
    assert output.out == "" and output.err.count("error:") == 1, "Conflicting options wrote duplicate diagnostics"


@pytest.mark.parametrize("entry_point", [broker.ParseArgs, broker.Main], ids=["parser", "cli"])
@pytest.mark.parametrize(("args", "diagnostic"), [
    (["--buy", "1", "--sell", "1"], "Specify a single order"),
    (["--close-order", "one", "--cancel-order", "two"], "Repeated option"),
    (["--cancel-orders", "one", "--close-orders", "two"], "Repeated option"),
    (["--close-trade", "--cancel-trade"], "Repeated option"),
    (["--cancel-trades", "DEMO", "--close-trades", "OTHER"], "Repeated option"),
    (["--cancel-all", "shares", "--close-all"], "Repeated option"),
    (["--close-order", "one", "--close-all"], "Specify a single order"),
    (["--close-trade", "--close-trades", "DEMO"], "Specify a single order"),
    (["--buy", "--list"], "Specify a single order"),
    (["--buy", "--limits"], "Specify a single order"),
    (["--buy", "--user-info"], "Specify a single order"),
    (["--overview-orders", "--overview-calendar", "--buy", "--output", "chosen.md"], "Specify a single order"),
    (["--version", "--close-all"], "Specify a single order"),
    (["--overview", "--sell-stop", "1", "100"], "Specify a single order"),
    (["--history", "--cancel-orders", "one"], "Specify a single order"),
    (["-hu", "DEMO", "--buy"], "Specify a single order"),
    (["--sell", "1", "--buy", "1"], "Specify a single order"),
    (["--buy", "--close-all"], "Specify a single order"),
    (["--close-trade", "--sell"], "Specify a single order"),
    (["--buy", "--close-trades", "DEMO"], "Specify a single order"),
    (["--cancel-order", "demo-order", "--buy"], "Specify a single order"),
    (["--sell", "--cancel-orders", "demo-order"], "Specify a single order"),
    (["--buy-limit", "1.9", "100"], "Supply a positive integer"),
    (["--sell-limit", "1.9", "100"], "Supply a positive integer"),
    (["--order", "Sell", "Limit", "1.9", "100"], "Supply a positive integer"),
    (["--buy-stop", "1"], "--buy-stop requires 2 to 5 arguments"),
    (["--order", "Buy", "Limit", "1"], "--order requires 4 to 7 arguments"),
    (["--buy", "1", "0", "0", "Undefined", "extra"], "--buy requires 0 to 4 arguments"),
    (["--trade", "Hold"], "Specify Buy or Sell"),
    (["--order", "Buy", "Market", "1", "100"], "Specify Limit or Stop"),
    (["--buy-limit", "1", "nonsense"], "Supply a positive finite decimal price"),
    (["--sell-limit", "1", "0"], "Supply a positive finite decimal price"),
    (["--buy-stop", "1", "NaN"], "Supply a positive finite decimal price"),
    (["--sell-stop", "1", "100", "Infinity"], "Invalid limit price"),
    (["--buy-stop", "1", "100", "0", "Typo"], "Specify Limit, SL or TP"),
    (["--sell-stop", "1", "100", "0", "sl"], "Specify Limit, SL or TP"),
    (["--order", "Buy", "Stop", "1", "100", "0", "Typo"], "Specify Limit, SL or TP"),
    (["--trade", "Buy", "1", "-1"], "Invalid take-profit price"),
    (["--sell", "1", "0", "-0.1"], "Invalid stop-loss price"),
    (["--order", "Buy", "Stop", "1", "1e-10"], "representable in signed 64-bit units and billionths"),
    (["--buy-limit", "1", "9223372036854775808"], "representable in signed 64-bit units and billionths"),
])
def test_RejectAccidentalOrderInputsDuringParsing(monkeypatch, capfd, caplog, entry_point, args, diagnostic):
    """Reject conflicting, malformed and unrepresentable orders with a local usage error."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *args])
    constructor = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(broker, "HistoryAutoUpdater", Mock())

    with pytest.raises(SystemExit) as result:
        entry_point()

    assert result.value.code == 2, "Invalid trading input did not produce a usage error"
    output = capfd.readouterr()
    assert output.out == "" and output.err.count(diagnostic) == 1, "The usage diagnostic must appear once on stderr"
    assert not any(diagnostic in row.message for row in caplog.records), "The parser also logged the usage error"
    constructor.assert_not_called()
    constructor.return_value.SendAPIRequest.assert_not_called()


def test_TradingPreflightPreservesPriceInputs(monkeypatch):
    """Keep raw parsed prices and dispatch valid typed Python arguments unchanged."""

    order = ["Buy", "Limit", "+001", "12.5000", "1e-10", "ignored"]
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--order", *order])
    assert broker.ParseArgs().order == order, "Preflight changed the public parser namespace"

    constructor = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    assert broker.Main(order=("Buy", "Limit", 1, Decimal("12.5000"), "1e-10", "ignored")) == 0
    constructor.return_value.Order.assert_called_once_with(
        operation="Buy", orderType="Limit", lots=1, targetPrice=Decimal("12.5000"),
        limitPrice=Decimal("1e-10"), stopType="ignored", expDate="Undefined",
    )


@pytest.mark.parametrize("options", [
    {"buy": [], "close_all": []},
    {"close_all": [], "close_order": ["one"]},
    {"close_trade": True, "overview": True},
    {"buy": [], "list": True},
    {"buy_stop": (1,)},
    {"buy_stop": (1, 100, 0, "Typo")},
    {"sell_limit": (1, Decimal("NaN"))},
])
def test_TradingPreflightValidatesPythonOptions(monkeypatch, caplog, options):
    """Make the keyword entry point reject malformed or conflicting orders before connection."""

    constructor = Mock()
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    assert broker.Main(**options) != 0, "Invalid Python options returned success"
    constructor.assert_not_called()
    warnings = [record for record in caplog.records if record.levelname == "WARNING"]
    assert len(warnings) == 1, "Python callers lost the order validation warning"


@pytest.mark.parametrize(("args", "kind"), [
    (["--buy-stop", "1", "100"], "STOP_LIMIT"),
    (["--sell-stop", "1", "100", "0", "Limit"], "STOP_LIMIT"),
    (["--buy-stop", "1", "100", "0", "SL"], "STOP_LOSS"),
    (["--order", "Sell", "Stop", "1", "100", "0", "TP"], "TAKE_PROFIT"),
    (["--buy-stop", "1", "100", "0", "", "2099-06-01 12:00:00"], "STOP_LIMIT"),
])
def test_TradingPreflightKeepsStopType(sandbox_cli, args, kind):
    """Send the documented stop type or the default through the synthetic transport."""

    run, submitted, responses = sandbox_cli
    responses.append({"stopOrderId": "accepted"})

    assert run(*args) == 0, "CLI rejected a documented stop type"
    assert [payload["stopOrderType"] for _, payload in submitted] == [f"STOP_ORDER_TYPE_{kind}"], "CLI changed the stop type"

    if args[-1] == "2099-06-01 12:00:00":
        assert submitted[0][1]["expirationType"] == "STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_DATE", "CLI dropped the explicit expiry"


@pytest.mark.parametrize("lots", [True, False, 1.5, 1.0, None, "1.0", "1_0", "", str(2**63)])
def test_MainRejectsLossyLotConversion(sandbox_cli, lots):
    """Direct calls to Main must never truncate a fractional size or coerce a boolean."""

    _, submitted, responses = sandbox_cli
    responses.append({"orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"})
    assert broker.Main(sandbox=True, ticker="DEMO", buy=[lots]) != 0
    assert not submitted, "Main converted an invalid quantity to a valid integer"


@pytest.mark.parametrize(("args", "side"), [
    (["--buy"], "BUY"), (["--sell"], "SELL"), (["--trade", "Buy"], "BUY"), (["--trade", "Sell"], "SELL"),
])
@pytest.mark.parametrize("size", [[], ["1"], ["2"]])
def test_CliMarketLots(sandbox_cli, cli_traders, args, side, size):
    """A stage-free market fill succeeds once for every alias and supported size form."""

    run, submitted, responses = sandbox_cli
    quantity = (size or ["1"])[0]
    receipt = OrderExample("PostOrder_minimal")["PostOrderResponse"]
    receipt["lotsExecuted"] = quantity
    responses.append(receipt)
    assert run(*args, *size) == 0, "A confirmed plain fill reported an incomplete operation"
    assert len(cli_traders) == 1 and not cli_traders[0].Paused, "A confirmed plain fill paused the client"
    assert [(route, payload["direction"], payload["quantity"]) for route, payload in submitted] == [
        ("PostOrder", f"ORDER_DIRECTION_{side}", quantity),
    ], "The CLI read back, replayed or changed a plain fill"
    assert not responses, "The synthetic acknowledgement was discarded"


@pytest.mark.parametrize(("status", "executed"), [("NEW", "0"), ("FILL", "2")], ids=["resting", "filled"])
def test_CliLimitStatus(sandbox_cli, cli_traders, status: str, executed: str) -> None:
    """Preserve the accepted limit order outcome whether it rests or fills immediately."""

    run, submitted, responses = sandbox_cli
    receipt = OrderExample("PostOrder_limit")["PostOrderResponse"]
    receipt.update(figi="TEST-FIGI", executionReportStatus=f"EXECUTION_REPORT_STATUS_{status}", lotsExecuted=executed, lotsRequested="2")
    del receipt["orderRequestId"]
    responses.append(receipt)
    assert run("--buy-limit", "2", "105") == 0, "A consistent limit order was reported incomplete"
    assert len(cli_traders) == 1 and not cli_traders[0].Paused, "The accepted limit order paused the client"
    assert [(route, body["quantity"], body["orderType"], body["price"]) for route, body in submitted] == [
        ("PostOrder", "2", "ORDER_TYPE_LIMIT", {"units": "105", "nano": 0}),
    ], "The limit order was changed, repeated or read unnecessarily"


@pytest.mark.parametrize(("case", "expected", "paused"), [
    ("both-confirmed", 0, False), ("sl-confirmed", 0, False), ("partial-confirmed", 70, False),
    ("read-conflict", 70, True), ("tp-unresolved", 64, True), ("sl-unresolved", 64, True),
])
def test_CliRequestedProtectionUsesSeparateReadback(sandbox_cli, cli_traders, case: str, expected: int, paused: bool) -> None:
    """Report entry and protection outcomes separately and bound protection by executed lots."""

    run, submitted, responses = sandbox_cli
    executed = "1" if case == "partial-confirmed" else "2"
    status = "PARTIALLYFILL" if case == "partial-confirmed" else "FILL"
    entry = OrderExample("PostOrder_minimal")["PostOrderResponse"]
    entry.update(executionReportStatus=f"EXECUTION_REPORT_STATUS_{status}", lotsExecuted=executed)
    state = OrderExample("GetOrderState")["OrderState"]
    state.update(entry, lotsRequested="2", figi="TEST-FIGI")
    state["stages"][0]["quantity"] = executed
    del state["orderRequestId"]

    if case == "read-conflict":
        state["orderId"] = "foreign"

    responses.extend([entry, state])

    tp = ("STOP_ORDER_TYPE_TAKE_PROFIT", {"stopOrderId": "profit"})
    sl = ("STOP_ORDER_TYPE_STOP_LOSS", {"stopOrderId": "loss"})
    stops = {
        "read-conflict": [], "tp-unresolved": [(tp[0], {})], "sl-unresolved": [tp, (sl[0], {})], "sl-confirmed": [sl],
    }.get(case, [tp, sl])
    responses.extend(reply for _, reply in stops)
    routes = ["PostOrder", "GetOrderState"] + ["PostStopOrder"] * len(stops)
    assert run("--buy", "2", "0" if case == "sl-confirmed" else "105", "95") == expected, "The CLI misclassified entry or protection evidence"
    assert len(cli_traders) == 1 and cli_traders[0].Paused is paused, "Protection left an incorrect pause state"
    assert [route for route, _ in submitted] == routes and not responses, "The command repeated or skipped a broker operation"
    assert submitted[1][1] == {
        "accountId": "example-account", "orderId": entry["orderId"], "orderIdType": "ORDER_ID_TYPE_EXCHANGE",
    }, "Readback did not target the submitted exchange order"
    assert [(body["stopOrderType"], body["quantity"]) for _, body in submitted[2:]] == [
        (kind, executed) for kind, _ in stops
    ], "Protection differed from the requested stop types or executed lots"


def AssertRedirectedTradeOutput(
    stdout: str, stderr: str, log: str, encoding: str, records: list[tuple[str, str]],
) -> None:
    """Require every trading record to reach both destinations with their supported decoration."""

    missing = [message for _, message in records if stdout.count(message) != 1]
    errors = [error for error in ("--- Logging error ---", "UnicodeEncodeError", "Traceback") if error in stderr]
    assert not missing and not errors, f"Redirected stdout lost or duplicated records: {missing}. Errors on stderr: {errors}"

    for symbol, message in records:
        decorated = f"{symbol} {message}"
        assert log.count(decorated) == 1, f"The UTF-8 file lost or duplicated {decorated!r}"

        if encoding == "utf-8":
            assert stdout.count(decorated) == 1, f"UTF-8 stdout lost or duplicated {decorated!r}"


@pytest.mark.parametrize("encoding", ["cp1251", "utf-8"])
@pytest.mark.parametrize(("expected", "verbose"), [(0, False), (0, True), (64, False), (70, False)])
def test_RedirectedCliProtectedMarketOrder(redirected_cli, cli_traders, encoding: str, expected: int, verbose: bool) -> None:
    """Preserve fill and protection evidence for successful, unresolved and partially protected entries."""

    run, submitted, responses = redirected_cli
    entry = OrderExample("PostOrder_minimal")["PostOrderResponse"]
    state = OrderExample("GetOrderState")["OrderState"]
    state.update(figi="TEST-FIGI")
    del state["orderRequestId"]

    if expected == 70:
        del state["stages"]

    stop = OrderExample("PostStopOrder")["PostStopOrderResponse"]
    responses.extend([entry, state, {} if expected == 64 else dict(stop, stopOrderId="profit-stop")])

    if expected == 0:
        responses.append(dict(stop, stopOrderId="loss-stop"))

    options = ["--more", "--verbosity", "10"] if verbose else []
    status, stdout, stderr, log = run("--buy", "1", "105", "95", *options)
    assert status == expected, "Redirected diagnostics changed the exit code"
    assert len(cli_traders) == 1 and cli_traders[0].Paused is (expected != 0), "The entry left an incorrect pause state"
    routes = ["PostOrder", "GetOrderState", "PostStopOrder"] + ["PostStopOrder"] * int(expected == 0)
    assert [route for route, _ in submitted] == routes and not responses, "The CLI replayed or skipped a broker operation"
    assert submitted[1][1]["orderId"] == "market", "Readback did not target the entry order"
    stops = [("STOP_ORDER_TYPE_TAKE_PROFIT", "1")]

    if expected == 0:
        stops.append(("STOP_ORDER_TYPE_STOP_LOSS", "1"))

    assert [(body["stopOrderType"], body["quantity"]) for _, body in submitted[2:]] == stops, (
        "Protection changed the requested order types or filled quantity"
    )

    records = [("🛒", "[Buy] market order [market], ticker [DEMO], status [EXECUTION_REPORT_STATUS_FILL], filled [1/1] lots.")]

    if expected != 64:
        records.append(("🔔", "Stop-order [profit-stop] was created"))

    if expected == 0:
        records.append(("🔔", "Stop-order [loss-stop] was created"))

    if verbose:
        records.extend([
            ("🚀", "TKSBrokerAPI Platform started at"),
            ("🛒", "Opening [Buy] market order"),
            ("🕒", "TKSBrokerAPI Platform work duration"),
            ("🛬", "TKSBrokerAPI Platform finished"),
        ])

    AssertRedirectedTradeOutput(stdout, stderr, log, encoding, records)

    if verbose:
        assert stdout.count("Creating stop-order:") == 2, "Verbose output lost a protective stop submission record"
        assert "summary code is 0" in stdout, "Verbose output lost the completion status"

    if expected == 0:
        assert not stderr, "A successful trade emitted an error diagnostic"

    else:
        code = "64 CONNECTOR_WRITE_UNRESOLVED" if expected == 64 else "70 CONNECTOR_PARTIAL"
        assert stderr.startswith(code), "The CLI lost the failure classification"


@pytest.mark.parametrize("encoding", ["cp1251", "utf-8"])
@pytest.mark.parametrize("operation", ["limit", "cancel"])
def test_RedirectedCliAdjacentOrderOutput(redirected_cli, encoding: str, operation: str) -> None:
    """Keep the adjacent limit placement and cancellation receipts visible under redirection."""

    run, submitted, responses = redirected_cli

    if operation == "limit":
        receipt = OrderExample("PostOrder_limit")["PostOrderResponse"]
        receipt.update(figi="TEST-FIGI")
        del receipt["orderRequestId"]
        responses.append(receipt)
        options = ["--buy-limit", "1", "105"]
        routes = ["PostOrder"]
        records = [("📋", "Limit-order [limit], ticker [DEMO]")]

    else:
        responses.extend([
            OrderExample("GetOrders")["GetOrdersResponse"],
            {"stopOrders": []},
            OrderExample("CancelOrder")["CancelOrderResponse"],
        ])
        options = ["--close-orders", "limit"]
        routes = ["GetOrders", "GetStopOrders", "CancelOrder"]
        records = [("❎", "Pending order with ID [limit] was successfully cancelled.")]

    status, stdout, stderr, log = run(*options)
    assert status == 0, "Redirected diagnostics changed the order exit code"
    assert [route for route, _ in submitted] == routes and not responses, "The CLI replayed or skipped a broker operation"
    AssertRedirectedTradeOutput(stdout, stderr, log, encoding, records)
    assert not stderr, "A successful order command emitted an error diagnostic"

    if operation == "limit":
        assert "broker status [EXECUTION_REPORT_STATUS_NEW]" in stdout, "Limit receipt lost its status"


def test_RedirectedSdkInstrumentReport(sandbox_requests, tmp_path, monkeypatch, capsys, caplog) -> None:
    """Keep the instrument name distinguishable on CP1251 and intact in UTF-8 sinks."""

    _, submitted, responses = sandbox_requests
    name = "Тестовая 🦄漢 компания"
    instrument = {"ticker": "DEMO", "figi": "TEST-FIGI", "type": "Shares", "name": name}
    responses.append({"tradingStatus": "SECURITY_TRADING_STATUS_NORMAL_TRADING"})
    client = broker.TinkoffBrokerServer(token="synthetic", accountId="example-account", sandbox=True)
    output = tmp_path / "sdk-stdout.txt"
    log_path = tmp_path / "sdk.log"
    report_path = tmp_path / "instrument.md"
    client.infoFile = str(report_path)
    handler = broker.uLog.EnableLogger(log_path)

    try:
        with monkeypatch.context() as redirect, output.open("w", encoding="cp1251", errors="strict") as stdout:
            redirect.setattr(sys, "stdout", stdout)
            redirect.setattr(broker.uLog.streamHandler, "stream", stdout)
            redirect.setattr(logging, "raiseExceptions", True)
            report = client.ShowInstrumentInfo(instrument)

    finally:
        broker.uLog.DisableLogger(handler)

    assert submitted == [("GetTradingStatus", {"instrumentId": "TEST-FIGI"})] and not responses, (
        "Report rendering changed the instrument lookup"
    )
    assert instrument["name"] == name and name in report, "Console adaptation changed the instrument name or report"
    assert report_path.read_text(encoding="utf-8") == report, "The saved report differs from the original"
    notice = "Info about instrument with ticker [DEMO] and FIGI [TEST-FIGI] saved to file"
    log = log_path.read_text(encoding="utf-8")
    assert report in log and f"📄 {notice}" in log, "The UTF-8 log lost or changed the report or file notice"
    assert report in caplog.messages, "Console adaptation changed the shared log record"

    console = output.read_text(encoding="cp1251")
    display_name = name.encode("cp1251", errors="backslashreplace").decode("cp1251")
    assert display_name in console and notice in console, "CP1251 console lost the instrument identity or report notice"
    assert not capsys.readouterr().err, "The SDK report emitted an error diagnostic"


def test_VersionCannotHideInvalidOrder(sandbox_cli):
    """An invalid trading request must not be reported as a successful version lookup."""

    run, submitted, _ = sandbox_cli
    assert run("--version", "--buy", "0") != 0
    assert broker.Main(version=True, buy=[False]) != 0
    assert not submitted


@pytest.mark.parametrize(("args", "method", "positional", "keywords"), [
    (["--cancel-all", "shares", "orders"], "CloseAll", ("shares", "orders"), {}),
    (["--close-all", "-t", "demo"], "CloseAllByTicker", (), {"instrument": "DEMO"}),
    (["--cancel-trade", "-f", "Figi"], "CloseTrades", (["Figi"],), {}),
    (["--close-trades", "DEMO", "OTHER"], "CloseTrades", (["DEMO", "OTHER"],), {}),
    (["--cancel-order", "demo"], "CloseOrders", (["demo"],), {}),
    (["--close-orders", "one", "two"], "CloseOrders", (["one", "two"],), {}),
])
def test_CloseActionsKeepModifiers(monkeypatch, args, method, positional, keywords):
    """Allow documented selectors, filters and target lists on a single action."""

    constructor = Mock()
    constructor.return_value.aliasesKeys = []
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--account-id", "demo", *args])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "A supported close action failed"
    getattr(constructor.return_value, method).assert_called_once_with(*positional, **keywords)


@pytest.mark.parametrize("scope", ["private-value", "currencies", ""])
def test_RejectInvalidCloseScopeBeforeDispatch(monkeypatch, capsys, scope):
    """An invalid close scope must prevent even the valid part of a mixed request."""

    constructor = Mock()
    constructor.return_value.aliasesKeys = []
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--close-all", "ORDERS", scope])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 2, "An unsupported scope reached the trading dispatcher"
    constructor.assert_not_called()
    streams = capsys.readouterr()
    assert not streams.out and streams.err.startswith("2 PLATFORM_USAGE "), "Expected one safe usage diagnostic"
    assert "private-value" not in streams.err, "The diagnostic echoed the invalid scope"


@pytest.mark.parametrize(("receipt", "expected"), [
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"}, 63),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "accountId": "other"}, 64),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "lotsExecuted": 1}, 64),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "orderRequestId": "other"}, 64),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "orderType": "ORDER_TYPE_LIMIT"}, 64),
    ({"executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"}, 64),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "2"}, 64),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, 0),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"}, 70),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1",
      "executedOrderPrice": {"currency": "usd", "units": "100", "nano": 0}}, 70),
    ({"stopOrderId": "wrong"}, 64), ({"code": 3}, 64), ({}, 64),
])
def test_DispatchResult(sandbox_cli, cli_traders, receipt, expected):
    """Distinguish a definitive rejection from a contradictory receipt without replay."""

    run, submitted, responses = sandbox_cli
    responses.append(receipt)
    assert run("--buy") == expected, "The command misclassified a broker receipt"
    assert len(cli_traders) == 1 and cli_traders[0].Paused is (expected in (64, 70)), "The client misclassified the pause"
    assert [route for route, _ in submitted] == ["PostOrder"] and not responses, "The write was repeated or skipped"


def test_CliPlainPartialFillKeepsPause(sandbox_cli, cli_traders) -> None:
    """Keep an incomplete market fill visible and stop before another broker operation."""

    run, submitted, responses = sandbox_cli
    receipt = OrderExample("PostOrder_minimal")["PostOrderResponse"]
    receipt.update(executionReportStatus="EXECUTION_REPORT_STATUS_PARTIALLYFILL", lotsRequested="2")
    responses.append(receipt)
    assert run("--sell", "2") == 70, "A partial execution was reported as complete"
    assert len(cli_traders) == 1 and cli_traders[0].Paused, "An incomplete market execution cleared the pause"
    assert [route for route, _ in submitted] == ["PostOrder"] and not responses, "The partial execution triggered a write"


@pytest.mark.parametrize(("reply", "status"), [
    (TimeoutError("private-input"), 64),
    ({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, 9),
])
def test_DispatchCleanup(sandbox_cli, monkeypatch, capsys, reply, status):
    """Preserve unknown and confirmed effects if subsequent command cleanup fails."""

    run, _, _ = sandbox_cli
    send = Mock(side_effect=[reply])
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SendAPIRequest", send)
    original = broker.uLog._EndCommand

    def End(token):
        """Simulate an output failure after restoring the outer logging context."""

        original(token)

        raise OSError("private-path")

    monkeypatch.setattr(broker.uLog, "_EndCommand", End)
    assert run("--buy") == status
    send.assert_called_once()
    streams = capsys.readouterr()
    assert streams.err.startswith(f"{status} ") and "private-" not in streams.err


def test_MixedCommandDiagnostics(sandbox_cli, monkeypatch, capsys):
    """Describe each partial outcome and keep the missing target out of command output."""

    run, submitted, responses = sandbox_cli
    console = Mock()
    monkeypatch.setattr(broker.uLog.streamHandler, "stream", console)
    responses.append({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"})
    assert run("--buy") == 63
    assert "63 BROKER_REJECTED" in capsys.readouterr().err
    console.write.assert_not_called()
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestPendingOrders", Mock(return_value=[{"orderId": "active"}]))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "RequestStopOrders", Mock(return_value=[]))
    responses.append({"time": "2026-01-01T10:00:00Z"})
    assert run("--close-orders", "active", "private-target") == 10
    streams = capsys.readouterr()
    assert "10 PLATFORM_PARTIAL" in streams.err and "[OK, PLATFORM_CONTEXT_INVALID]" in streams.err
    assert "private-target" not in streams.err + str(console.write.call_args_list)
    responses.append({"orderId": "id", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"})
    assert run("--buy", "1", "105") == 70
    streams = capsys.readouterr()
    assert "70 CONNECTOR_PARTIAL" in streams.err and "[OK, CONNECTOR_PARTIAL]" in streams.err
    assert len(submitted) == 3 and not responses


@pytest.mark.parametrize("has_encoding", [False, True], ids=["missing-encoding", "non-string-encoding"])
def test_CliConsoleWithoutTextEncoding(sandbox_cli, monkeypatch, capsys, has_encoding: bool) -> None:
    """Keep receipts and safe failure diagnostics on console streams with no named codec."""

    run, submitted, responses = sandbox_cli
    output = StringIO()
    console = SimpleNamespace(write=output.write, flush=output.flush)

    if has_encoding:
        console.encoding = object()

    responses.extend([
        OrderExample("GetOrders")["GetOrdersResponse"],
        {"stopOrders": []},
        OrderExample("CancelOrder")["CancelOrderResponse"],
    ])

    with monkeypatch.context() as redirect:
        redirect.setattr(sys, "stdout", console)
        redirect.setattr(broker.uLog.streamHandler, "stream", console)
        redirect.setattr(logging, "raiseExceptions", True)
        status = run("--close-orders", "limit", "private-target")

    stdout = output.getvalue()
    stderr = capsys.readouterr().err
    assert status == 10 and "10 PLATFORM_PARTIAL" in stderr, "The partial cancellation lost its status"
    assert [route for route, _ in submitted] == ["GetOrders", "GetStopOrders", "CancelOrder"] and not responses, (
        "The command repeated a cancellation or attempted the missing target"
    )
    receipt = "❎ Pending order with ID [limit] was successfully cancelled."
    assert receipt in stdout and "--- Logging error ---" not in stderr and "Traceback" not in stderr, (
        "The console stream lost the receipt or generated an exception diagnostic"
    )
    assert "private-target" not in stdout + stderr, "The missing target reached command diagnostics"


@pytest.mark.parametrize(("targets", "receipt", "expected"), [
    (["private-missing"], None, 6),
    (["INACTIVE"], None, 6),
    (["DEMO", "private-missing"], {"orderId": "accepted", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, 10),
    (["DEMO", "INACTIVE"], {"orderId": "accepted", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}, 10),
    (["DEMO", "private-missing"], {}, 64),
])
def test_CloseTradesReportsMissingTargets(sandbox_cli, monkeypatch, capsys, targets, receipt, expected):
    """Resolve every requested target before posting and preserve missing and unresolved outcomes."""

    run, submitted, responses = sandbox_cli
    inactive = {"ticker": "INACTIVE", "figi": "TEST-INACTIVE", "lot": 1, "currency": "rub"}
    active = {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": 1, "currency": "rub", "currentPrice": {"lastPrice": 100}}
    instruments = {active["ticker"]: active, inactive["ticker"]: inactive}
    stats = {kind: [] for kind in broker.TKS_INSTRUMENTS}
    stats["Shares"] = [{
        "ticker": "DEMO", "figi": "TEST-FIGI", "direction": "Long", "lots": 1, "volume": 1, "blocked": 0,
        "availableLots": 1, "lotSize": 1,
    }]

    def Search(client, **kwargs):
        """Simulate a catalogue where one instrument has no position and one does not exist."""

        if client.ticker != "DEMO":
            assert not submitted, "A close was sent before resolving all requested instruments"

        return instruments.get(client.ticker, {})

    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByTicker", Search)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", Mock(return_value={"stat": stats}))

    if receipt is not None:
        responses.append(receipt)

    assert run("--close-trades", *targets) == expected, "The command lost an incomplete close outcome"
    writes = [(operation, body["instrumentId"]) for operation, body in submitted]
    assert writes == ([] if receipt is None else [("PostOrder", "TEST-FIGI")]), "A close targeted the wrong instrument or was repeated"
    streams = capsys.readouterr()
    assert streams.err.startswith(f"{expected} ") and "private-missing" not in streams.err, "Unsafe or missing failure diagnostic"


def test_CloseBatchWithReusedRejectionIdIsUnresolved(sandbox_cli, monkeypatch, capsys):
    """An earlier fill ID on a later refusal does not confirm the close batch's outcome."""

    run, submitted, responses = sandbox_cli
    instruments = {
        ticker: {"ticker": ticker, "figi": figi, "lot": 1, "currency": "rub"}
        for ticker, figi in (("DEMO", "TEST-FIGI"), ("NEXT", "NEXT-FIGI"), ("LAST", "LAST-FIGI"))
    }
    Path("dump.sandbox.json").write_text(json.dumps({"Shares": instruments}), encoding="utf-8")
    by_figi = {item["figi"]: item for item in instruments.values()}
    stats = {kind: [] for kind in broker.TKS_INSTRUMENTS}
    stats["Shares"] = [
        {**item, "direction": "Long", "lots": 1, "volume": 1, "lotSize": 1, "availableLots": 1, "blocked": 0}
        for item in instruments.values()
    ]
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByTicker", lambda client, **_: instruments[client.ticker])
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByFIGI", lambda client, **_: by_figi[client.figi])
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", Mock(return_value={"stat": stats}))
    responses.extend([
        {"orderId": "same-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1",
         "stages": [{"tradeId": "first-fill", "quantity": "1"}]},
        {"orderId": "same-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "lotsExecuted": "0"},
    ])

    assert run("--close-trades", "DEMO", "NEXT", "LAST") == 64
    assert [(route, body["instrumentId"]) for route, body in submitted] == [("PostOrder", "TEST-FIGI"), ("PostOrder", "NEXT-FIGI")]
    assert submitted[0][1]["orderId"] != submitted[1][1]["orderId"]
    streams = capsys.readouterr()
    assert streams.err.startswith("64 CONNECTOR_WRITE_UNRESOLVED ") and "same-id" not in streams.err


@pytest.mark.parametrize(("targets", "expected"), [
    (["DEMO"], 0),
    (["DEMO", "OTHER"], 70),
    (["OTHER", "DEMO"], 10),
    (["OTHER"], 6),
])
def test_CloseBatchCannotReportSuccessForSkippedPositions(sandbox_cli, monkeypatch, targets, expected):
    """Distinguish a single accepted order from a batch halted before the next position."""

    run, submitted, responses = sandbox_cli
    stats = {kind: [] for kind in broker.TKS_INSTRUMENTS}
    catalogue = {}

    for name, available in (("DEMO", 1), ("OTHER", 0)):
        figi = "TEST-FIGI" if name == "DEMO" else "OTHER-FIGI"
        catalogue[name] = {"ticker": name, "figi": figi, "lot": 1, "currency": "rub"}
        stats["Shares"].append({
            "ticker": name, "figi": figi, "direction": "Long", "lots": 1, "volume": 1, "lotSize": 1,
            "availableLots": available, "blocked": 1 - available,
        })

    def Search(client, **kwargs):
        """Resolve the current ticker without changing the order of requested closes."""

        return catalogue[client.ticker]

    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByTicker", Search)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "Overview", Mock(return_value={"stat": stats}))
    responses.append({"orderId": "working", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"})
    assert run("--close-trades", *targets) == expected, "The CLI hid an unattempted or blocked close"
    assert len(submitted) == int("DEMO" in targets), "A blocked position caused an extra submission"


@pytest.mark.parametrize(("args", "sell", "code", "hint"), [
    (["--buy-limit", "2", "780.01"], True, 2, "tick"),
    (["--buy", "3", "101", "90"], False, 6, "SELL"),
    (["--buy-limit", "2", "780"], True, 6, "BUY"),
])
def test_TradePreflightDiagnostics(sandbox_cli, monkeypatch, capsys, args, sell, code, hint):
    """Distinguish a converted bond tick from a disabled primary or protective side."""

    run, submitted, _ = sandbox_cli
    row = {
        "ticker": "DEMO", "figi": "TEST-FIGI", "uid": "private-uid", "lot": 1, "currency": "rub",
        "type": "Bonds", "nominal": {"units": "800", "nano": 0, "currency": "rub"},
        "minPriceIncrement": {"units": "0", "nano": 10_000_000}, "step": 0.01,
        "sellAvailableFlag": sell, "buyAvailableFlag": code == 2 or not sell, "apiTradeAvailableFlag": True,
    }
    catalog = {category: {} for category in broker.TKS_INSTRUMENTS}
    catalog["Bonds"]["DEMO"] = row
    monkeypatch.setattr(broker.InstrumentCache, "Load", Mock(return_value=catalog))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByTicker", Mock(return_value=row))

    assert run(*args) == code
    diagnostic = capsys.readouterr().err
    assert hint in diagnostic and "private-uid" not in diagnostic
    assert not submitted
