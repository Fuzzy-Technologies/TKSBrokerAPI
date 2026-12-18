"""Check that Orders Grid Setter pauses BUY without making broker requests."""

import multiprocessing
import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker

ROOT = Path(__file__).resolve().parents[1]
GRID = ROOT / "docs" / "examples" / "OrdersGridSetter" / "TKSOrdersGridSetter.py"

if not GRID.is_file() and not (ROOT / ".git").exists():
    pytest.skip("The installed distribution does not ship the example scripts", allow_module_level=True)

yaml = pytest.importorskip("yaml", reason="Orders Grid Setter requires PyYAML")


@pytest.fixture
def grid(tmp_path, monkeypatch):
    """Load the real example with only synthetic account and market data."""

    monkeypatch.chdir(tmp_path)
    orders = Mock(return_value={"stopOrderId": "synthetic-stop"})
    reports = Mock()
    logger = Mock(handlers=[])

    class Simulator:
        """Replace the entire client before it can read credentials or make requests."""

        Paused = False

        def __init__(self, token, accountId, *, sandbox):
            """Select only the synthetic account scope used by these tests."""

            assert sandbox is True, "The example did not select the sandbox"
            self.Overview = reports

        def SearchByTicker(self, **kwargs):
            """Identify the futures test ticker and attach a fixed price step."""

            kind = {"FUT": {"type": "Futures"}, "FUT-REST": {"instrumentType": "future"}}

            return {"figi": self.ticker, "step": 0.01, **kind.get(self.ticker, {"type": "Shares"})}

        def GetCurrentPrices(self, **kwargs):
            """Return a nonempty book without a broker read."""

            return {"buy": [{"price": 101}], "sell": [{"price": 100}]}

        def Order(self, **kwargs):
            """Record each requested mutation and return the configured acknowledgement."""

            receipt = orders(ticker=self.ticker, **kwargs)
            self.Paused = isinstance(receipt, dict) and receipt.get("code") == 2

            return receipt

    monkeypatch.setattr(multiprocessing, "cpu_count", lambda: 4)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", Simulator)
    monkeypatch.setattr(broker, "uLogger", logger)
    namespace = runpy.run_path(str(GRID))

    return namespace, orders, reports, logger


@pytest.mark.parametrize(("order_type", "response", "outcome", "detail"), [
    ("Limit", {"orderId": "limit", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "2"}, "paused", "fill"),
    ("Limit", {"orderId": "limit", "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL", "lotsExecuted": "1"}, "paused", "fill"),
    ("Limit", {"orderId": "limit", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "lotsExecuted": "0"}, "paused", "pending"),
    ("Limit", {"orderId": "limit", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"}, "failure", "rejected"),
    ("Limit", {"orderId": "limit"}, "paused", "confirmation"),
    ("Limit", {"code": 2, "message": "private-detail"}, "paused", "confirmation"),
    ("Limit", TimeoutError("private-detail"), "paused", "unconfirmed"),
    ("Stop", {"stopOrderId": "stop"}, "paused", "pending"),
    ("Stop", {}, "paused", "confirmation"),
])
def test_GridStopsAfterOneBuyAttempt(grid, order_type, response, outcome, detail):
    """A BUY attempt never exposes another grid level or ticker to an unreconciled order."""

    namespace, orders, _, logger = grid
    trader = namespace["TradeScenario"](userToken=None, userAccount="fixture", userName="", comment="")
    trader.testMode = False
    trader.type = order_type
    trader.volume = 2

    if isinstance(response, Exception):
        orders.side_effect = response

    else:
        orders.return_value = response

    results = trader.Run(["FIRST", "SECOND"])

    assert len(results) == 1, "A second ticker ran after the first BUY attempt"
    assert results[0]["result"] == outcome and detail in results[0]["message"], "The BUY outcome was misreported"
    assert "private-detail" not in results[0]["message"], "Raw broker diagnostics escaped the result"
    assert trader.Steps()["result"] == "paused", "A second call on the same trader resumed BUY without reconciliation"
    orders.assert_called_once()
    request = orders.call_args.kwargs
    assert request["ticker"] == "FIRST" and request["lots"] == 2, "The wrong grid level was submitted"
    diagnostics = str(logger.mock_calls)

    for private in ("private-detail", "'limit'", "'stop'", "fixture"):
        assert private not in diagnostics, "Order and account data must stay out of diagnostics"


def test_GridManagerStopsBuyAcrossPipelines(grid):
    """The real configuration entry point keeps every ticker on the same BUY guard."""

    namespace, orders, reports, logger = grid
    orders.return_value = {"orderId": "limit", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1"}
    config = {"tickers": ["FIRST", "SECOND", "THIRD"], "fields": {"direction": "Buy", "testMode": False, "count": 2},
              "logfileVerbosity": 10, "consoleVerbosity": 20}
    credentials = {"userToken": None, "userAccount": "fixture", "userName": "", "comment": ""}
    Path("config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
    Path("secrets.yaml").write_text(yaml.safe_dump(credentials), encoding="utf-8")
    namespace["TradeManager"](config="config.yaml", secrets="secrets.yaml")

    orders.assert_called_once()
    assert orders.call_args.kwargs["ticker"] == "FIRST", "Another pipeline began trading before the first receipt"
    assert any("incomplete grid" in str(call) for call in logger.warning.call_args_list), "The run hid the skipped grid levels"
    reports.assert_called_once_with(show=False, details="orders", onlyFiles=True)


def test_GridHonorsExistingSdkPause(grid):
    """An existing SDK uncertainty or protection pause prevents even the first BUY."""

    namespace, orders, _, _ = grid
    trader = namespace["TradeScenario"](userToken=None, userAccount="fixture", userName="", comment="")
    trader.testMode = False
    trader.Paused = True

    assert trader.Run(["FIRST"])[0]["result"] == "paused", "The grid bypassed the broker client's pause"
    orders.assert_not_called()


@pytest.mark.parametrize(("direction", "test_mode", "ticker", "attempts", "outcome"), [
    ("Buy", False, "FUT", 0, "paused"),
    ("Buy", False, "FUT-REST", 0, "paused"),
    ("Buy", True, "FUT", 0, "success"),
    ("Sell", False, "FIRST", 3, "success"),
])
def test_GridCollateralAndUnrelatedPaths(grid, direction, test_mode, ticker, attempts, outcome):
    """A missing futures collateral source blocks futures buys and preserves sales and dry runs."""

    namespace, orders, _, _ = grid
    trader = namespace["TradeScenario"](userToken=None, userAccount="fixture", userName="", comment="")
    trader.direction = direction
    trader.testMode = test_mode
    trader.count = 3

    result = trader.Run([ticker])[0]

    assert result["result"] == outcome, "The grid misidentified the requested run mode"
    assert orders.call_count == attempts, "The run submitted the wrong number of mutations"

    if outcome == "paused":
        assert "collateral" in result["message"], "The run hid the missing futures collateral requirement"
