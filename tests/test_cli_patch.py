"""Regression checks for the 1.x CLI, order receipts and instrument workbook."""

import json
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
from openpyxl import load_workbook

from tksbrokerapi import TKSBrokerAPI as broker


@pytest.fixture
def sandbox_cli(monkeypatch, tmp_path):
    """Run the normal console entry point with a local catalog and synthetic broker receipts."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_API_TOKEN", "synthetic")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "example-account")
    instrument = {"ticker": "DEMO", "figi": "TEST-FIGI", "lot": 1, "currency": "rub", "currentPrice": {"lastPrice": 100}}
    catalog = {category: {} for category in broker.TKS_INSTRUMENTS}
    catalog["Shares"]["DEMO"] = {**instrument, "nominal": {"units": "1", "nano": 500000000}}
    Path("dump.sandbox.json").write_text(json.dumps(catalog), encoding="utf8")
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SearchByTicker", lambda *args, **kwargs: instrument)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "GetCurrentPrices", lambda *args, **kwargs: {"closePrice": 100, "lastPrice": 100})
    submitted = []
    responses = []

    def Send(client, url, **kwargs):
        """Capture each synthetic order in submission order."""

        assert url.startswith("https://sandbox-invest-public-api.tbank.ru/rest/")
        submitted.append((url.rsplit("/", 1)[-1], json.loads(client.body)))

        return responses.pop(0)

    def Run(*args):
        """Return the process exit code of the parsed CLI command."""

        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--ticker", "DEMO", *args])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        return result.value.code

    monkeypatch.setattr(broker.TinkoffBrokerServer, "SendAPIRequest", Send)

    return Run, submitted, responses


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
    (["--buy", "1"], {"orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"}, True),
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
    assert broker.Main(sandbox=True, load_history="missing.csv") == 255, "A command failure must return 255"
    responses.append({"orderId": "rejected", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"})
    assert broker.Main(sandbox=True, ticker="DEMO", buy=[]) == 1, "A rejected order must return one"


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


def test_PartialFillAndRejectedProtection(sandbox_cli):
    """Place protection only for the confirmed fill and still try SL if TP fails."""

    run, submitted, responses = sandbox_cli
    responses.extend([
        {"orderId": "partial", "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL", "lotsExecuted": "1"},
        {"code": 3, "message": "declined"},
        {"stopOrderId": "accepted-sl"},
    ])
    assert run("--buy", "3", "105", "95") != 0
    assert [request["quantity"] for _, request in submitted] == ["3", "1", "1"]
    assert [request["stopOrderType"] for _, request in submitted[1:]] == [
        "STOP_ORDER_TYPE_TAKE_PROFIT", "STOP_ORDER_TYPE_STOP_LOSS",
    ]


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
            return {"stopOrderId": "stop"}

        if method in ("CancelOrder", "CancelStopOrder"):
            return {"time": "2026-01-01T10:00:00Z"}

        return {"orderId": "market", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1"}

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
def test_RejectInvalidLotsBeforeConnection(sandbox_cli, monkeypatch, caplog, command, lots):
    """Invalid quantities must fail even when the broker would acknowledge an order."""

    run, submitted, responses = sandbox_cli
    responses.append({"orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"})
    market = command[0] in ("--buy", "--sell", "--trade")
    constructor = Mock(wraps=broker.TinkoffBrokerServer)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    assert run(*command, lots, *([] if market else ["100"])) != 0, "CLI accepted an invalid size"
    assert not submitted, "CLI submitted an invalid order"
    constructor.assert_not_called()
    assert any(row.levelname == "WARNING" and "lots" in row.message for row in caplog.records)


@pytest.mark.parametrize("extra", ["--buy", "--sell", "--buy-limit"])
def test_RepeatedOptionCannotHideInvalidSize(sandbox_cli, extra):
    """An invalid first order must not become a default purchase."""

    run, submitted, _ = sandbox_cli
    assert run("--buy", "0", extra, *(["1", "100"] if extra == "--buy-limit" else [])) != 0
    assert not submitted, "A later option hid an invalid first order"


@pytest.mark.parametrize("lots", [True, False, 1.5, 1.0, None, "1.0", "1_0", "", str(2**63)])
def test_MainRejectsLossyLotConversion(sandbox_cli, lots):
    """Direct calls to Main must never truncate a fractional size or coerce a boolean."""

    _, submitted, responses = sandbox_cli
    responses.append({"orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"})
    assert broker.Main(sandbox=True, ticker="DEMO", buy=[lots]) != 0
    assert not submitted, "Main converted an invalid quantity to a valid integer"


@pytest.mark.parametrize("args", [["--buy"], ["--sell"], ["--trade", "Buy"], ["--trade", "Sell"]])
@pytest.mark.parametrize("size", [[], ["1"], ["2"]])
def test_CliMarketLots(sandbox_cli, args, size):
    """Only omitted sizes may default to one lot."""

    run, submitted, responses = sandbox_cli
    responses.append({"orderId": "filled", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"})
    assert run(*args, *size) == 0
    assert [payload["quantity"] for _, payload in submitted] == (size or ["1"])


def test_VersionCannotHideInvalidOrder(sandbox_cli):
    """An invalid trading request must not be reported as a successful version lookup."""

    run, submitted, _ = sandbox_cli
    assert run("--version", "--buy", "0") != 0
    assert broker.Main(version=True, buy=[False]) != 0
    assert not submitted
