"""Run both source examples with synthetic cash snapshots and a recording broker."""

import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker

EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "examples"

if not EXAMPLES.parent.exists() or (not EXAMPLES.is_dir() and (EXAMPLES.parents[1] / "PKG-INFO").is_file()):
    pytest.skip("Source scenarios are absent from the standalone package test stage", allow_module_level=True)


@pytest.mark.parametrize("script", ["scenario1.py", "scenario1a.py"])
@pytest.mark.parametrize("problem", [
    "free", "freeCostRUB", "loading", "empty", "currency", "incomplete", "nan",
    "missingFree", "missingCost", "oneNano", "zeroAssets",
])
def test_SkipUnknownCashAndResume(script, problem, tmp_path, monkeypatch):
    """Suppress both entry and exit on partial snapshots and resume on a fresh valid one."""

    attempts = []
    orders = []

    class RecordingBroker:
        """Expose a qualifying order book for every simulated decision."""

        def __init__(self, token, accountId, *, sandbox):
            """Replace the entire client before either example can read credentials."""

            assert sandbox is True, "The example no longer selects a sandbox"
            self.GetCurrentPrices = Mock(return_value={
                "buy": [{"price": 101, "quantity": 1}], "sell": [{"price": 100, "quantity": 4}],
            })
            self.SearchByTicker = Mock(return_value={"currency": "rub", "step": .01})
            self.GetInstrumentFromPortfolio = Mock(return_value={
                "currency": "rub", "availableLots": 2, "direction": "Long", "average": 90, "step": .01,
            })

        def Overview(self, show):
            """The first two reads are uncertain, the third has confirmed spendable cash."""

            if show:
                return {}

            attempts.append(len(attempts) + 1)
            fault = problem if len(attempts) < 3 else None
            row = {"free": 500, "freeCostRUB": 500}
            funds = {"usd" if fault == "currency" else "rub": row}

            cost = 0 if fault == "zeroAssets" else 1000

            if fault in row:
                row[fault] = None

            elif fault == "oneNano":
                row.update(free=1e-9, freeCostRUB=1e-9)

            elif fault == "missingFree":
                del row["free"]

            elif fault == "missingCost":
                del row["freeCostRUB"]

            elif fault == "empty":
                funds.clear()

            elif fault == "nan":
                row["free"] = float("nan")

            return {
                "raw": {"positions": {"limitsLoadingInProgress": fault == "loading"}},
                "stat": {"funds": funds, "portfolioCostRUB": 1000, "blockedRUB": 0,
                         "totalChangesRUB": 0, "totalChangesPercentRUB": 0},
                "analytics": {"allocationComplete": fault != "incomplete", "distrByCurrencies": {"rub": {"cost": cost}}},
            }

        def IsInPortfolio(self, portfolio):
            """The second ticker would trigger a profitable exit."""

            return self.ticker == "LKOH"

        def Buy(self, **kwargs):
            """Record a simulated entry."""

            orders.append((self.ticker, "buy", kwargs["lots"]))

            return {}

        def SellLimit(self, **kwargs):
            """Record a simulated exit."""

            orders.append((self.ticker, "sell", kwargs["lots"]))

            return {}

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", RecordingBroker)
    monkeypatch.setattr(broker, "uLogger", Mock(handlers=[Mock()]))
    runpy.run_path(str(EXAMPLES / script), run_name="__main__")
    assert len(attempts) == 3, "An uncertain cash snapshot ended the ticker loop"
    # A known tiny reserve or a zero entry denominator does not prohibit a valid exit.
    expected = [("LKOH", "sell", 2)] if problem in ("oneNano", "zeroAssets") else []
    assert orders == expected + [("GAZP", "buy", 1)], "An uncertain snapshot allowed an order or blocked the next valid one"
