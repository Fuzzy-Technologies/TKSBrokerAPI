"""Check the two standalone YAML examples with real logging and simulated broker and Telegram responses."""

import io
import json
import logging
import multiprocessing
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import TradeRoutines

ROOT = Path(__file__).resolve().parents[1]
EXAMPLES = ROOT / "docs" / "examples"
GRID = EXAMPLES / "OrdersGridSetter" / "TKSOrdersGridSetter.py"
DETECTOR = EXAMPLES / "AnomalyVolumesDetector" / "TKSAVDetector.py"
TOKEN = "fixture-secret"
ACCOUNT = "fixture-account"
MESSAGE = "fixture-message"
CHAT = "fixture-chat"

if not EXAMPLES.exists() and not (ROOT / ".git").exists():
    pytest.skip("The installed distribution does not ship the example scripts", allow_module_level=True)

yaml = pytest.importorskip("yaml", reason="The standalone YAML examples require PyYAML")


@pytest.fixture
def run_example(tmp_path, monkeypatch):
    """Run the actual script once in a sandbox and inspect both console and file diagnostics."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(multiprocessing, "cpu_count", lambda: 2)
    monkeypatch.setattr(TradeRoutines, "HampelFilter", lambda series, window: [True])
    transport = Mock(side_effect=AssertionError("Unexpected HTTP request"))
    monkeypatch.setattr(requests.Session, "send", transport)
    console = io.StringIO()
    path = tmp_path / "example.log"
    log_file = logging.FileHandler(path, encoding="utf-8")
    monkeypatch.setattr(broker.uLogger, "handlers", [logging.StreamHandler(console), log_file])
    monkeypatch.setattr(broker.uLogger, "level", logging.DEBUG)

    class Simulator:
        """Provide one in-memory order book without a broker connection."""

        def __init__(self, token, accountId, *, sandbox):
            """Reject any attempt to change the environment."""

            assert sandbox is True
            self.accountId = accountId

        def Overview(self, **kwargs):
            """Mirror the account header of a displayed report."""

            if kwargs.get("show") and not kwargs.get("onlyFiles"):
                broker.uLogger.info(self.accountId)

            if kwargs.get("onlyFiles"):
                broker.uLogger.info("Saved private report")

            return {"positions": []}

        def Order(self, **kwargs):
            """Simulate the complete grid without any transport."""

            return {}

        def SearchByTicker(self, **kwargs):
            """Include a private marker in the generated notification."""

            return {"figi": "id", "type": "Shares", "name": MESSAGE, "currency": "rub", "step": .01}

        def GetCurrentPrices(self, **kwargs):
            """Supply both sides without accessing a broker."""

            return {"buy": [{"price": 5, "quantity": 3}], "sell": [{"price": 4, "quantity": 2}]}

        def GetInstrumentFromPortfolio(self, portfolio):
            """Keep the simulated account empty."""

            return

    monkeypatch.setattr(broker, "TinkoffBrokerServer", Simulator)

    def Run(script, invalid=None):
        """Pass temporary settings through the command line and return the log."""

        config = yaml.safe_load(script.with_name("config.yaml").read_text(encoding="utf-8"))
        config.update(tickers=["DEMO"], infiniteWorkMode=False, consoleVerbosity=10, logfileVerbosity=10)

        if script == GRID:
            config["fields"].update(testMode=False, count=1)

        settings = {"userToken": TOKEN, "userAccount": ACCOUNT, "userName": "fixture-user",
                    "comment": "fixture-comment", "botToken": TOKEN, "chatId": CHAT}
        Path("config.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        Path("secrets.yaml").write_text(invalid or yaml.safe_dump(settings), encoding="utf-8")
        monkeypatch.setattr(sys, "argv", [str(script), "config.yaml", "secrets.yaml"])
        runpy.run_path(str(script), run_name="__main__")
        transport.assert_not_called()
        diagnostics = path.read_text(encoding="utf-8")

        for output in (console.getvalue(), diagnostics):
            assert output, "No diagnostic was emitted"

            for marker in (*settings.values(), MESSAGE, "api.telegram.org"):
                assert marker not in output, "Private information reached a diagnostic"

        return diagnostics

    try:
        yield Run

    finally:
        log_file.close()


@pytest.mark.parametrize("script", [GRID, DETECTOR])
@pytest.mark.parametrize("value", ["!!bool fixture-secret", "!!float fixture-secret", "!!timestamp fixture-secret", "[fixture-secret"])
def test_InvalidCredentials(run_example, script, value):
    """YAML constructors may raise ordinary exceptions that include the original scalar."""

    diagnostics = run_example(script, f"userToken: {value}")
    assert "TradeManager failed (ValueError)" in diagnostics


def test_GridDiagnostics(run_example):
    """A successful test grid must not include account details in its tags."""

    diagnostics = run_example(GRID)
    assert "[success]" in diagnostics
    assert "Saved private report" in diagnostics


@pytest.mark.parametrize(("status", "outcome"), [(200, "success"), (401, "partial"), (None, "partial")])
def test_NotificationDiagnostics(run_example, monkeypatch, status, outcome):
    """Exercise a successful response, an echoed credential and a timeout containing the private URL."""

    response = Mock(status_code=status, text=json.dumps({"ok": True, "message": TOKEN}))
    notify = Mock(return_value=response, side_effect=None if status else requests.Timeout(f"api.telegram.org/{TOKEN}"))
    monkeypatch.setattr(requests, "get", notify)
    diagnostics = run_example(DETECTOR)
    notify.assert_called_once()
    assert notify.call_args.kwargs["allow_redirects"] is False
    assert f"[{outcome}]" in diagnostics

    if status == 401:
        assert "HTTP 401" in diagnostics
