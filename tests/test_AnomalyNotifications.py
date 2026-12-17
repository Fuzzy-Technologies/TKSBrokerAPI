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
            self.depth_calls = []

        def SearchByTicker(self, *, requestPrice, show):
            """Resolve two fixture tickers and simulate a missing catalogue row."""

            assert requestPrice is False and show is False

            if self.ticker == "MISSING":
                return {}

            if self.ticker == "NONE-LOOKUP":
                return None

            if self.ticker in {"EMPTY-FIGI", "NONE-FIGI", "BLANK-FIGI"}:
                figi = {"EMPTY-FIGI": "", "NONE-FIGI": None, "BLANK-FIGI": "  "}[self.ticker]

                return {"figi": figi, "type": "Shares", "name": "Fixture", "currency": "rub"}

            if self.ticker in {"VALID-A", "VALID-B"}:
                return {
                    "figi": self.ticker.lower().replace("valid-", "figi-"),
                    "type": "Shares", "name": "Fixture", "currency": "rub",
                }

            if self.ticker == "DRIFTING-FIGI":
                class DriftingInstrument(dict):
                    """Present a different FIGI after the validated read."""

                    def get(self, key, default=None):
                        """Return a forged validation value for the FIGI field."""

                        return "validated-figi" if key == "figi" else super().get(key, default)

                    def __getitem__(self, key):
                        """Return a different value when the caller uses the row."""

                        return "drifted-figi" if key == "figi" else super().__getitem__(key)

                return DriftingInstrument(
                    figi="snapshot-figi", type="Shares", name="Fixture", currency="rub",
                )

            return {"figi": "fixture-instrument", "type": "Shares", "name": "Fixture", "currency": "rub"}

        def GetCurrentPrices(self, *, show):
            """Use one volume outlier on the sellers' side of the book."""

            assert show is False
            self.depth_calls.append((self.ticker, self.figi))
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


@pytest.mark.parametrize("unknown", ["MISSING", "NONE-LOOKUP", "EMPTY-FIGI", "NONE-FIGI", "BLANK-FIGI"])
def test_UnknownInstrumentDoesNotAbortBatch(detector, monkeypatch, caplog, unknown):
    """Report an invalid lookup per ticker and continue with unrelated instruments."""

    send = Mock(return_value=True)
    monkeypatch.setattr(detector, "_TGSender", send)
    unavailable, valid = detector.Run([unknown, "ANOMALY"], portfolio={"positions": []})

    assert unavailable == {
        "result": "failure", "message": f"Instrument [{unknown}] is absent from the broker catalogue",
        "anomalies": None, "notification": "not_attempted",
    }
    assert valid == {
        "result": "success", "message": "Volume anomalies detected and alert sent",
        "anomalies": {
            "buyers": [], "sellers": [{"id": 2, "price": 12, "volume": 50, "value": 600}],
        },
        "notification": "sent",
    }
    assert detector.depth_calls == [("ANOMALY", "fixture-instrument")], "An invalid lookup reached the order-book transport"
    assert unknown in caplog.text and "KeyError" not in caplog.text
    send.assert_called_once()


def test_InvalidLookupCannotReusePreviousInstrument(detector, monkeypatch):
    """Clear per-item identity even when a failed lookup is surrounded by valid instruments."""

    send = Mock()
    monkeypatch.setattr(detector, "_TGSender", send)
    first, invalid, second = detector.Run(["VALID-A", "BLANK-FIGI", "VALID-B"], portfolio={"positions": []})

    assert [first["result"], invalid["result"], second["result"]] == ["cancel", "failure", "cancel"]
    assert invalid["message"] == "Instrument [BLANK-FIGI] is absent from the broker catalogue"
    assert detector.depth_calls == [
        ("VALID-A", "figi-a"),
        ("VALID-B", "figi-b"),
    ], "A failed lookup reused the preceding FIGI or changed result order"
    assert detector.figi == "figi-b"
    send.assert_not_called()


def test_InstrumentIdentityUsesOneOwnedSnapshot(detector, monkeypatch):
    """Validate and consume the same plain-dictionary FIGI snapshot."""

    send = Mock()
    monkeypatch.setattr(detector, "_TGSender", send)
    result, = detector.Run(["DRIFTING-FIGI"], portfolio={"positions": []})

    assert result["result"] == "cancel"
    assert detector.depth_calls == [("DRIFTING-FIGI", "snapshot-figi")]
    assert detector.figi == "snapshot-figi"
    assert type(detector._rawIData) is dict
    send.assert_not_called()


def test_ClearBookDoesNotSendAlerts(detector, monkeypatch):
    """Distinguish a valid observation without anomalies from unavailable instrument data."""

    send = Mock()
    monkeypatch.setattr(detector, "_TGSender", send)
    result, = detector.Run(["CLEAR"], portfolio={"positions": []})

    assert result == {
        "result": "cancel", "message": "No volume anomalies detected",
        "anomalies": {"buyers": [], "sellers": []}, "notification": "not_attempted",
    }
    send.assert_not_called()
