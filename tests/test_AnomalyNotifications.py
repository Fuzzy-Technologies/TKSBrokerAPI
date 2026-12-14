"""Replay detection with a read-only broker and simulated Telegram delivery."""

import runpy
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker

_ROOT = Path(__file__).resolve().parents[1]
_DETECTOR = _ROOT / "docs" / "examples" / "AnomalyVolumesDetector" / "TKSAVDetector.py"

if not _DETECTOR.is_file() and not (_ROOT / ".git").exists():
    pytest.skip("The installed distribution does not ship the example scripts", allow_module_level=True)

pytest.importorskip("pycron", reason="The detector example requires pycron")
pytest.importorskip("yaml", reason="The detector example requires PyYAML")


@pytest.fixture
def detector(monkeypatch, tmp_path):
    """Load the original detection code with a broker exposing only read methods."""

    monkeypatch.chdir(tmp_path)
    network = Mock(side_effect=AssertionError("Fixture attempted network I/O"))
    broker_operation = Mock(side_effect=AssertionError("Fixture attempted an unexpected broker operation"))
    monkeypatch.setattr(requests.Session, "send", network)

    class ReadOnlyBroker:
        """Supply metadata and depth without an order submission surface."""

        def __init__(self, *, token, accountId, sandbox):
            """Keep the replacement broker bound to the fixture sandbox."""

            assert sandbox is True

        def SearchByTicker(self, *, requestPrice, show):
            """Resolve two fixture tickers and simulate a missing catalogue row."""

            assert requestPrice is False and show is False

            if self.ticker == "MISSING":
                return {}

            return {"figi": "fixture-instrument", "type": "Shares", "name": "Fixture", "currency": "rub"}

        def GetCurrentPrices(self, *, show):
            """Use one volume outlier on the sellers' side of the book."""

            assert show is False
            sell_volume = [4, 4, 50, 4, 4] if self.ticker == "ANOMALY" else [4] * 5

            return {
                "buy": [{"price": 10 + index, "quantity": volume} for index, volume in enumerate(sell_volume)],
                "sell": [{"price": 9 - index, "quantity": 4} for index in range(5)],
            }

        def GetInstrumentFromPortfolio(self, portfolio):
            """Use synthetic portfolio context for the alert."""

            assert portfolio == {"positions": []}

            return None

        def __getattr__(self, name):
            """Count any call or lookup outside the notifier's broker read surface."""

            return broker_operation(name)

    monkeypatch.setattr(broker, "TinkoffBrokerServer", ReadOnlyBroker)
    scenario = runpy.run_path(str(_DETECTOR))["TradeScenario"]
    instance = scenario(
        userToken="fixture", userAccount="fixture", userName="fixture", comment="",
        botToken="fixture", chatId="fixture",
    )

    yield instance

    network.assert_not_called()
    broker_operation.assert_not_called()


@pytest.mark.parametrize(("delivery", "status", "summary"), [
    (True, "sent", "success"),
    (False, "failed", "partial"),
    (OSError("Simulated delivery interruption"), "failed", "partial"),
])
def test_DetectionSurvivesNotificationOutcome(detector, monkeypatch, delivery, status, summary):
    """Replay the same genuine Hampel anomaly for each simulated delivery outcome."""

    send = Mock(side_effect=delivery) if isinstance(delivery, OSError) else Mock(return_value=delivery)
    monkeypatch.setattr(detector, "_TGSender", send)
    result, = detector.Run(["ANOMALY"], portfolio={"positions": []})

    assert result["anomalies"] == {
        "buyers": [], "sellers": [{"id": 2, "price": 12, "volume": 50, "value": 600}],
    }, "Notification delivery changed the detected anomaly"
    assert result["notification"] == status and result["result"] == summary
    send.assert_called_once()


def test_UnavailableAndClearBooksDoNotSendAlerts(detector, monkeypatch):
    """Distinguish unavailable data from an observed empty anomaly result."""

    send = Mock()
    monkeypatch.setattr(detector, "_TGSender", send)
    unavailable, clear = detector.Run(["MISSING", "CLEAR"], portfolio={"positions": []})

    assert unavailable["anomalies"] is None and unavailable["notification"] == "not_attempted"
    assert clear["anomalies"] == {"buyers": [], "sellers": []} and clear["notification"] == "not_attempted"
    send.assert_not_called()
