"""Run from a checkout with its installed wheel and example dependencies.

python -m pytest --disable-socket -q tests/example_workflows.py
"""

import importlib
import json
import multiprocessing
import os
import random
import re
import runpy
import subprocess
import sys
import webbrowser
from pathlib import Path
from unittest.mock import Mock, patch

import numpy as np
import pytest
import requests
import yaml

from tksbrokerapi import TKSBrokerAPI as broker

EXAMPLES = Path(__file__).resolve().parents[1] / "docs" / "examples"
GRID = "OrdersGridSetter/TKSOrdersGridSetter.py"
DETECTOR = "AnomalyVolumesDetector/TKSAVDetector.py"
PORTFOLIO_EXITS = "portfolio_exits.py"
BOND_REPORT = "bond_report.py"
NOTEBOOKS = ("HampelFilteringExample.ipynb", "HampelFilteringExample_EN.ipynb")


@pytest.fixture(autouse=True)
def IsolatedRun(tmp_path, monkeypatch, request):
    """Refuse network access, live clients and browser launches on every run."""

    if not request.config.getoption("--disable-socket", default=False):
        pytest.fail("Run the example checks with pytest-socket and --disable-socket")

    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(requests.Session, "send", Mock(side_effect=AssertionError("Unexpected HTTP call")))
    monkeypatch.setattr(os, "system", Mock(return_value=0))
    monkeypatch.setattr(webbrowser, "open", Mock(return_value=False))
    monkeypatch.setattr(multiprocessing, "cpu_count", lambda: 2)
    monkeypatch.setattr(broker, "uLogger", Mock(handlers=[Mock()]))

    for variable in ("TKS_API_TOKEN", "TKS_SANDBOX_TOKEN", "TKS_ACCOUNT_ID", "TKS_BOT_TOKEN"):
        monkeypatch.delenv(variable, raising=False)


@pytest.mark.parametrize("guide", ["migration.md", "ru/migration.md"])
def test_MigrationGuide(guide: str, capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Run the public facade and low-level portfolio examples from both guides offline."""

    text = (EXAMPLES.parent / guide).read_text(encoding="utf-8")
    blocks = re.findall(r"^```python[ \t]*\n(.*?)^```[ \t]*$", text, re.MULTILINE | re.DOTALL)
    assert len(blocks) == 5 and all(block.strip() for block in blocks), f"Check the Python examples in {guide}"
    cli, legacy, facade, read, export = blocks

    def Run(name: str, *parts: str) -> dict:
        """Execute a guide example in the isolated working directory."""

        path = Path(f"migration-{name}.py")
        path.write_text("\n\n".join(parts), encoding="utf-8")

        return runpy.run_path(str(path), run_name="__main__")

    Run("cli", cli)
    assert capsys.readouterr().out.strip() == "['1', '12.50']", f"{guide} lost the 2.0 CLI input strings"
    Run("legacy", legacy)
    directory = requests.Response()
    directory.status_code = 200
    directory._content_consumed = True
    directory._content = json.dumps({"accounts": [{
        "id": "demo", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
    }]}).encode()
    reply = requests.Response()
    reply.status_code = 200
    reply._content_consumed = True
    reply._content = json.dumps({"accountId": "demo", "positions": [{
        "instrumentUid": "demo-share", "instrumentType": "share",
        "quantity": {"units": "12", "nano": 500_000_000},
    }]}).encode()

    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "synthetic")
    monkeypatch.setenv("TKS_API_TOKEN", "unused-live")

    with patch.object(requests.Session, "send", side_effect=[directory, reply]) as send:
        public = Run("facade", 'account = "demo"', facade)
        assert send.call_count == 2, f"{guide} must discover once before reading the portfolio"
        discovery, portfolio = (call.args[0] for call in send.call_args_list)
        prefix = "https://sandbox-invest-public-api.tbank.ru/rest/tinkoff.public.invest.api.contract.v1."
        assert discovery.url == prefix + "UsersService/GetAccounts", f"{guide} changed the directory route"
        assert json.loads(discovery.body) == {"status": "ACCOUNT_STATUS_ALL"}, f"{guide} filtered the directory"
        assert portfolio.url == prefix + "SandboxService/GetSandboxPortfolio", f"{guide} switched environments"
        assert json.loads(portfolio.body) == {"accountId": "demo"}, f"{guide} read another account"
        assert all(request.headers["Authorization"] == "Bearer synthetic" for request in (discovery, portfolio))

    scope = Run("portfolio", read, export)
    assert public["portfolio"].positions == scope["snapshot"].positions, f"{guide} changed the observed holdings"
    assert scope["view"].name == "portfolio", f"{guide} exported the wrong projection"
    requests.Session.send.assert_not_called()


def test_ExampleInventory():
    """Require coverage for every shipped Python script and notebook."""

    shipped = {path.relative_to(EXAMPLES).as_posix() for path in EXAMPLES.rglob("*")
               if path.suffix in (".py", ".ipynb") and ".ipynb_checkpoints" not in path.parts}
    expected = {
        GRID, DETECTOR, PORTFOLIO_EXITS, BOND_REPORT, "scenario1.py", "scenario1a.py", "TestAnomalyFilter.py",
        "PortfolioReport2x.py", "DepthReport2x.py", *NOTEBOOKS,
    }
    assert shipped == expected, "The shipped examples and offline checks differ"


def test_BondReportExample(capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch) -> None:
    """Check both documented bond commands with the installed client and disabled network."""

    runpy.run_path(str(EXAMPLES / BOND_REPORT), run_name="__main__")
    for args in (
        ["--instrument-id", "sample-1", "--format", "markdown"],
        ["--format", "xlsx", "--output", "bonds.xlsx"],
    ):
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "bonds", "bonds.json", *args])
        with pytest.raises(SystemExit) as result:
            broker.Main()
        assert result.value.code == 0
    output = capsys.readouterr().out
    assert "sample-1" in output and "sample-2" not in output
    assert Path("bonds.xlsx").is_file()
    requests.Session.send.assert_not_called()


def test_PortfolioExitsExample(capsys: pytest.CaptureFixture[str]) -> None:
    """Run the shipped scenario and distinguish observed P&L from the hypothetical exit."""

    runpy.run_path(str(EXAMPLES / PORTFOLIO_EXITS), run_name="__main__")
    assert capsys.readouterr().out.strip() == "scenario 50 500 495", "Expected 50 units and separate P&L values"
    requests.Session.send.assert_not_called()


@pytest.mark.parametrize("overview", [False, True])
@pytest.mark.parametrize(("language", "label", "nav"), [
    ("--en", "Pre-tax estimate", "Portfolio NAV"), ("--ru", "Оценка до налога", "СЧА портфеля"),
])
def test_LocalizedPortfolioExits(
    language: str, label: str, nav: str, overview: bool,
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Run both localized examples with the installed client and disabled network."""

    path = str(EXAMPLES / PORTFOLIO_EXITS)
    monkeypatch.setattr(sys, "argv", [path, language, "--overview"] if overview else [path, language])
    runpy.run_path(path, run_name="__main__")
    output = capsys.readouterr().out
    assert "500 RUB" in output and f"{label} 495 RUB" in output
    assert (f"{nav} 8800 RUB" in output) is overview
    requests.Session.send.assert_not_called()


@pytest.mark.parametrize("script", ["scenario1.py", "scenario1a.py", GRID, DETECTOR])
def test_TradingExamples(script, monkeypatch):
    """Run actual entry points with one synthetic book and recorded operations."""

    operations = []
    initialized = []
    response = Mock(status_code=200, json=Mock(return_value={"ok": True}))
    notify = Mock(return_value=response)
    monkeypatch.setattr(requests, "post", notify)

    class Simulator:
        """Bounded, in-memory broker for the example strategies."""

        def __init__(self, token, accountId, *, sandbox):
            """Reject implicit production access before an example can trade."""

            assert sandbox is True, "Example did not explicitly select the sandbox"
            assert token is None, "The example must defer token selection to the sandbox client"
            self.accountId = "synthetic"
            self.ticker = ""
            self.figi = ""
            initialized.append(type(self).__name__)

        def Overview(self, **kwargs):
            """Supply enough free cash for an entry and one position to close."""

            return {
                "stat": {"portfolioCostRUB": 1000, "totalChangesRUB": 0, "totalChangesPercentRUB": 0,
                         "blockedRUB": 0, "funds": {"rub": {"free": 500, "freeCostRUB": 500}}},
                "analytics": {"distrByCurrencies": {"rub": {"cost": 1000}}},
            }

        def SearchByTicker(self, **kwargs):
            """Return the one instrument selected by this scenario."""

            return {"figi": "id-" + self.ticker, "type": "Shares", "name": "Example", "currency": "rub", "step": .01}

        def GetCurrentPrices(self, **kwargs):
            """Use two-sided liquidity, an actionable anomaly and an empty final book."""

            if self.ticker == "GAZP":
                return {"buy": [], "sell": []}

            return {"buy": [{"price": 101, "quantity": 1}] * 5,
                    "sell": [{"price": 100, "quantity": count} for count in (1, 1, 80, 1, 1)]}

        def IsInPortfolio(self, portfolio):
            """Treat only the second ticker as an existing holding."""

            return self.ticker == "LKOH"

        def GetInstrumentFromPortfolio(self, portfolio):
            """Expose three free lots out of five."""

            if self.IsInPortfolio(portfolio):
                return {"availableLots": 3, "direction": "Long", "average": 90, "step": .01, "currency": "rub"}

            return None

        def Buy(self, **kwargs):
            """Record a simulated entry without submitting anything."""

            operations.append((self.ticker, "buy", kwargs["lots"]))

            return {}

        def SellLimit(self, **kwargs):
            """Record the simulated exit size."""

            operations.append((self.ticker, "sell", kwargs["lots"]))

            return {}

        def Order(self, **kwargs):
            """Record the grid without any transport."""

            operations.append((self.ticker, kwargs["operation"], kwargs["lots"]))

            return {}

    monkeypatch.setattr(broker, "TinkoffBrokerServer", Simulator)
    path = EXAMPLES / script
    arguments = [script]

    if script in (GRID, DETECTOR):
        config = yaml.safe_load(path.with_name("config.yaml").read_text(encoding="utf-8"))
        assert config["sandbox"] is True, "The shipped configuration no longer defaults to sandbox"
        config.update(tickers=["DEMO"], infiniteWorkMode=False)

        if script == GRID:
            # Exercise the order loop only on the replacement in-memory class.
            config["fields"].update(testMode=False, count=3, volume=1, direction="Sell")

        template = yaml.safe_load(path.with_name("secrets.example.yaml").read_text(encoding="utf-8"))
        assert template["userToken"] is None, "The sample YAML must leave the token unset"
        secrets = {"userName": "demo", "userToken": template["userToken"], "userAccount": "synthetic",
                   "comment": "fixture", "botToken": "fake", "chatId": "fixture"}
        Path("scenario.yaml").write_text(yaml.safe_dump(config), encoding="utf-8")
        Path("synthetic.yaml").write_text(yaml.safe_dump(secrets), encoding="utf-8")
        arguments.extend(["scenario.yaml", "synthetic.yaml"])

    monkeypatch.setattr(sys, "argv", arguments)
    runpy.run_path(str(path), run_name="__main__")
    assert initialized, "The example failed before it constructed its broker"
    broker.uLogger.error.assert_not_called()
    requests.Session.send.assert_not_called()

    if script != DETECTOR:
        notify.assert_not_called()

    if script == DETECTOR:
        notify.assert_called_once()
        assert notify.call_args.args[0] == "https://api.telegram.org/botfake/sendMessage", "Alert data reached the URL"
        payload = notify.call_args.kwargs["json"]
        assert payload["chat_id"] == "fixture" and "DEMO" in payload["text"] and not operations, "Unexpected alert or trade"

    elif script == GRID:
        assert operations == [("DEMO", "Sell", 1)] * 3, "The simulated grid was not emitted"

    else:
        assert operations == [("SBER", "buy", 1), ("LKOH", "sell", 3)], "Wrong entry, exit or empty-book handling"


@pytest.mark.parametrize("example", ["TestAnomalyFilter.py", *NOTEBOOKS])
def test_HampelExamples(example, monkeypatch):
    """Execute every Python cell with a preinstalled wheel and headless chart outputs."""

    path = EXAMPLES / example
    notebook = path.suffix == ".ipynb"
    inline = []
    random_state = random.getstate()
    numpy_state = np.random.get_state()
    random.seed(42)
    np.random.seed(42)

    def Installed(command):
        """Suppress only the 1.6 notebook's explicit package installation cell."""

        assert command == [sys.executable, "-m", "pip", "install", "TKSBrokerAPI>=1.6.dev0,<1.7"]

        return 0

    monkeypatch.setattr(subprocess, "check_call", Installed)

    if not hasattr(importlib.import_module("pricegenerator"), "GenerationConfig"):
        legacy = importlib.import_module("pricegenerator.PriceGenerator")
        monkeypatch.setattr(legacy, "uLogger", Mock(handlers=[Mock()]))
        monkeypatch.setattr(legacy, "output_notebook", Mock())
        monkeypatch.setattr(legacy, "show", lambda chart, **kwargs: inline.append(chart))

    if notebook:
        cells = json.loads(path.read_text(encoding="utf-8"))["cells"]
        code = ["".join(cell["source"]) for cell in cells if cell["cell_type"] == "code"]
        path = Path("notebook.py")
        path.write_text("\n\n".join(code), encoding="utf-8")

    try:
        scope = runpy.run_path(str(path), run_name="__main__")

    finally:
        random.setstate(random_state)
        np.random.set_state(numpy_state)

    prices = scope["prices"] if "prices" in scope else scope["priceModel"].prices
    markers = scope["markers"]
    assert len(prices) == len(markers) == (75 if notebook else 100), "A candle or marker was dropped"
    assert markers["datetime"].equals(prices["datetime"]), "Marker timestamps drifted"
    assert {"markersUpper", "markersCenter", "markersLower"} <= set(markers.columns), "Missing marker series"
    requests.Session.send.assert_not_called()

    if notebook:
        files = ["test.csv"]

        if "prices" in scope:
            files.extend(["overview.svg", "overview.html", "overview.md", "hampel_default.html", "hampel_custom.html"])

        else:
            assert len(inline) == 3, "The notebook did not produce all three inline charts"
            files.append("googlechart.html")

    else:
        files = ["hampel.html", "hampel.csv"]

    for filename in files:
        assert Path(filename).stat().st_size > 100, f"Empty example output {filename}"
