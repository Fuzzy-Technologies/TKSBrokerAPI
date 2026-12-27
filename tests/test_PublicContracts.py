"""Offline checks for compatibility-sensitive behavior from TKSBrokerAPI 1.6.287."""

import json
import os
import re
import runpy
import sys
from pathlib import Path
from unittest.mock import Mock

import pytest

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI, TradeRoutines

BASELINE = json.loads(
    Path(__file__).with_name("fixtures").joinpath("public_contract_1_6_287.json").read_text(encoding="utf-8")
)
UNSUPPORTED_OPTIONS = (*BASELINE["cli"]["inactive_grid_options"], "--show", "--auto-update")


@pytest.fixture(autouse=True)
def BlockBrokerRequests(monkeypatch):
    """Fail immediately if any test attempts to use the real broker transport."""

    blocked = Mock(side_effect=AssertionError("Public contract tests must not use the broker transport"))
    monkeypatch.setattr(TKSBrokerAPI.TinkoffBrokerServer, "SendAPIRequest", blocked)

    yield

    blocked.assert_not_called()


def test_PublicPythonNamesRemainImportable():
    """Preserve legacy Python entry points while allowing new names and implementations."""

    api = BASELINE["python"]

    for name in (*api["broker_methods"], *api["t_invest_only_methods"]):
        assert callable(getattr(TKSBrokerAPI.TinkoffBrokerServer, name, None)), f"Broker method {name} is missing"

    for name in api["inactive_broker_names"]:
        assert not hasattr(TKSBrokerAPI.TinkoffBrokerServer, name), f"Inactive stub {name} is visible in the API"

    for name in api["trade_routines"]:
        assert callable(getattr(TradeRoutines, name, None)), f"TradeRoutines callable {name} is missing"

    assert callable(TKSBrokerAPI.HistoryAutoUpdater), "The history updater import has changed"
    assert callable(TKSBrokerAPI.Main), "The console entry point import has changed"


@pytest.mark.parametrize(
    ("options", "values"),
    [pytest.param(options, values, id=options[0]) for options, values in BASELINE["cli"]["argument_groups"]],
)
def test_CliSpellingsParseEquivalently(monkeypatch, options, values):
    """Check all explicit option groups through the real parser without starting the broker."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi"])
    defaults = vars(TKSBrokerAPI.ParseArgs())
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", options[0], *values])
    expected = vars(TKSBrokerAPI.ParseArgs())
    assert expected != defaults, f"{options[0]} had no effect"

    for alias in options[1:]:
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", alias, *values])
        assert vars(TKSBrokerAPI.ParseArgs()) == expected, f"{alias} must behave like {options[0]}"


def test_ModuleHelpWorksWithoutCredentials(monkeypatch, capsys):
    """Exercise the module entry point's standalone help path."""

    monkeypatch.delenv("TKS_API_TOKEN", raising=False)
    monkeypatch.delenv("TKS_SANDBOX_TOKEN", raising=False)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--help"])
    constructor = Mock(side_effect=AssertionError("Help must not start a broker session"))
    monkeypatch.setattr(TKSBrokerAPI, "TinkoffBrokerServer", constructor)

    with pytest.raises(SystemExit) as result:
        runpy.run_module("tksbrokerapi", run_name="__main__")

    assert result.value.code == 0, "CLI help must exit successfully"
    helpText = capsys.readouterr().out
    options = set(re.findall(r"--?[A-Za-z][A-Za-z0-9-]*", helpText))
    assert "calendar.md" in helpText and "calendar.xlsx" not in helpText, "The CLI exports the calendar as Markdown"
    supported = {option for group, _ in BASELINE["cli"]["argument_groups"] for option in group}
    assert supported <= options, f"Help lost supported 1.x spellings: {supported - options}"
    unsupported = options.intersection(UNSUPPORTED_OPTIONS)
    assert not unsupported, f"Help advertises unsupported commands: {unsupported}"
    constructor.assert_not_called()


@pytest.mark.parametrize("columns", [40, 80, 120])
def test_CliHelpKeepsExamplesUrlOnItsOwnLine(monkeypatch, capsys, columns):
    """Keep the examples URL whole and wrap surrounding help to the terminal width."""

    monkeypatch.setenv("COLUMNS", str(columns))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--help"])

    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()

    assert result.value.code == 0
    sections = capsys.readouterr().out.strip().split("\n\n")
    *description, url = sections[1].splitlines()
    assert url == "https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/master/README.md"
    assert " ".join(description).endswith("See examples:")
    assert all(len(line) <= columns for line in description)
    epilog = next(section for section in sections if section.startswith("Offline report from ")).splitlines()
    assert " ".join(epilog).startswith("Offline report from a saved 2.x snapshot:")
    assert all(len(line) <= columns for line in epilog)


@pytest.mark.parametrize("option", UNSUPPORTED_OPTIONS)
def test_UnsupportedOptionsStopBeforeClientConstruction(monkeypatch: pytest.MonkeyPatch, option: str) -> None:
    """Reject inactive options even alongside an otherwise valid limit order."""

    constructor = Mock(side_effect=AssertionError("An unsupported option started a broker session"))
    monkeypatch.setattr(TKSBrokerAPI, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", option, "--buy-limit", "1", "100"])

    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()

    assert result.value.code == 2, f"{option} must be a usage error"
    constructor.assert_not_called()


def RunCli(monkeypatch, argv):
    """Run the parsed command while restoring the entry point's logger settings afterward."""

    monkeypatch.setattr(TKSBrokerAPI.uLogger, "level", TKSBrokerAPI.uLogger.level)
    handler = TKSBrokerAPI.uLogger.handlers[0]
    monkeypatch.setattr(handler, "level", handler.level)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--token", "synthetic", *argv])

    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()

    return result.value.code


@pytest.mark.parametrize(("argv", "method", "kwargs"), [
    (["-o"], "Overview", {"show": True, "details": "full"}),
    (["--overview-digest"], "Overview", {"show": True, "details": "digest"}),
    (["--overview-positions"], "Overview", {"show": True, "details": "positions"}),
    (["--overview-orders"], "Overview", {"show": True, "details": "orders"}),
    (["--overview-analytics"], "Overview", {"show": True, "details": "analytics"}),
    (["--overview-calendar"], "Overview", {"show": True, "details": "calendar"}),
    (["-s", "DEMO"], "SearchInstruments", {"pattern": "DEMO", "show": True}),
    (["-i", "-t", "DEMO"], "SearchByTicker", {"requestPrice": True, "show": True}),
    (["-i", "-f", "SYNTHETIC-FIGI"], "SearchByFIGI", {"requestPrice": True, "show": True}),
    (["--price", "-t", "DEMO"], "GetCurrentPrices", {"show": True}),
    (["-p", "DEMO", "OTHER"], "GetListOfPrices", {"instruments": ["DEMO", "OTHER"], "show": True}),
    (["-d", "week", "--no-canceled"], "Deals", {"start": "week", "end": None, "show": True, "showCancelled": False}),
    (["-b", "BOND"], "ExtendBondsData", {"instruments": ["BOND"], "xlsx": True}),
    (["--buy", "-t", "DEMO", "--account-id", "fixture"], "Buy", {
        "lots": BASELINE["cli"]["default_market_lots"], "tp": 0.0, "sl": 0.0, "expDate": "Undefined",
    }),
])
def test_CliDispatchesLegacyOperations(monkeypatch, argv, method, kwargs):
    """Exercise selected read operations and the one-lot default through Main with an offline client."""

    client = Mock(spec=TKSBrokerAPI.TinkoffBrokerServer)
    client.aliasesKeys = []
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    client._DiscoverAccounts.return_value = {"accounts": [{
        "id": "fixture", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
    }]}
    patch = Mock(return_value=client)
    monkeypatch.setattr(TKSBrokerAPI, "TinkoffBrokerServer", patch)

    assert RunCli(monkeypatch, argv) == 0, f"{argv[0]} did not complete successfully"
    assert patch.call_args.kwargs["sandbox"] is True, "The CLI dropped the explicit sandbox selection"
    getattr(client, method).assert_called_once_with(**kwargs)

    if method in ("Overview", "Deals"):
        client._DiscoverAccounts.assert_called_once()
        assert client.accountId == "fixture", "the CLI lost the selected stable account ID"

    else:
        client._DiscoverAccounts.assert_not_called()


def test_CliCalendarUsesSelectedBonds(monkeypatch):
    """Pass the enriched data for the requested bonds to the coupon-calendar report."""

    client = Mock(spec=TKSBrokerAPI.TinkoffBrokerServer)
    monkeypatch.setattr(TKSBrokerAPI, "TinkoffBrokerServer", Mock(return_value=client))

    assert RunCli(monkeypatch, ["-c", "BOND", "--output", "coupons.md"]) == 0, "The coupon-calendar command did not complete successfully"
    assert client.calendarFile == "coupons.md", "The coupon calendar ignored the requested report filename"
    client.ExtendBondsData.assert_called_once_with(instruments=["BOND"], xlsx=False)
    client.ShowBondsCalendar.assert_called_once_with(extBonds=client.ExtendBondsData.return_value, show=True, onlyFiles=False)


@pytest.mark.parametrize("stale", [False, True], ids=["fresh-catalog", "stale-catalog"])
def test_SubclassAndLegacyConfiguration(monkeypatch, tmp_path, stale):
    """Instantiate a sample strategy from a local catalog and check credential and file defaults."""

    class DemoStrategy(TKSBrokerAPI.TinkoffBrokerServer):
        """Use the inherited lookup from a strategy method, like the shipped subclass examples."""

        def ResolveInstrument(self):
            """Select and look up a ticker in the seeded catalog."""

            self.ticker = "DEMO"

            return self.SearchByTicker()

    monkeypatch.chdir(tmp_path)
    credential_env = BASELINE["configuration"]["credential_env"]
    monkeypatch.setenv(credential_env["token"], "synthetic-live")
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "synthetic-env")
    monkeypatch.setenv(credential_env["accountId"], "env-account")
    catalog = {category: {} for category in TKSBrokerAPI.TKS_INSTRUMENTS}
    catalog["Shares"]["DEMO"] = {"ticker": "DEMO", "figi": "SYNTHETIC-FIGI", "lot": 1}

    for filename in BASELINE["serialized_outputs"]["catalog_cache"]:
        cache = Path(filename)
        WriteCatalogueCache(cache, catalog, sandbox="sandbox" in filename)

        if stale:
            os.utime(cache, (1, 1))

    listing = Mock(return_value=catalog)
    monkeypatch.setattr(DemoStrategy, "Listing", listing)

    client = DemoStrategy(token=None, accountId=None, sandbox=True)
    assert (client.token, client.accountId) == ("synthetic-env", "env-account"), "Environment fallback changed"
    assert client.iListDumpFile == "dump.sandbox.json", "Sandbox must keep a separate cache"
    assert client.useHTMLReports is False, "HTML reports must be opt-in"
    for handler in TKSBrokerAPI.uLogger.handlers:
        monkeypatch.setattr(handler, "formatter", handler.formatter)

    client.tag = "demo"
    assert client.tag == "demo", "Strategy log tags must be writable and readable"
    assert client.ResolveInstrument()["figi"] == "SYNTHETIC-FIGI", "Subclass lookup did not use the local catalog"
    assert client.figi == "SYNTHETIC-FIGI", "Ticker lookup did not expose the selected FIGI"

    explicit = DemoStrategy(token="synthetic-explicit", accountId="explicit-account")
    assert (explicit.token, explicit.accountId) == ("synthetic-explicit", "explicit-account"), "Explicit values lost precedence"
    assert explicit.iListDumpFile == "dump.json", "The production cache default changed"
    assert listing.call_count == (2 if stale else 0), "Both stale catalogs must refresh through the synthetic listing"

    for field, filename in BASELINE["serialized_outputs"]["report_files"].items():
        assert getattr(client, field) == filename, f"The default filename for {field} changed"


def test_LegacyCandleCsvLoadsWithCombinedTimestamp(tmp_path):
    """Read a headerless 1.x candle CSV with the timestamp and OHLCV values intact."""

    constructor_cache = tmp_path / "catalog.json"
    WriteCatalogueCache(constructor_cache, {"Shares": {"DEMO": {"figi": "SYNTHETIC-FIGI", "lot": 1}}}, sandbox=False)
    client = TKSBrokerAPI.TinkoffBrokerServer(token="synthetic", accountId="account", defaultCache=str(constructor_cache))
    candles = tmp_path / "candles.csv"
    candles.write_text(
        "2026-01-02,10:00:00,100,103,99,102,7\n"
        "2026-01-02,11:00:00,102,104,101,103,11\n"
        "2026-01-02,12:00:00,103,105,102,104,19\n",
        encoding="utf-8",
    )
    frame = client.LoadHistory(str(candles), show=False)
    assert frame is not None, "The legacy candle CSV could not be loaded"
    timestamps = frame["datetime"].dt.strftime("%Y-%m-%d %H:%M").tolist()
    assert timestamps == ["2026-01-02 10:00", "2026-01-02 11:00", "2026-01-02 12:00"], "Loaded candle timestamps changed"
    values = frame[BASELINE["serialized_outputs"]["candle_csv_columns"][2:]].values.tolist()
    assert values == [[100, 103, 99, 102, 7], [102, 104, 101, 103, 11], [103, 105, 102, 104, 19]], "Loaded candle values changed"


@pytest.mark.parametrize(("kwargs", "expected"), [
    ({}, 0.34622014211501373),
    ({"chaosTrust": 0.8, "phaseTrust": 0.7}, 0.30967468266954007),
])
def test_TerminalEstimateAndConfidenceMatchRelease(kwargs, expected):
    """Keep the released terminal estimate, confidence adjustment, label and fallback."""

    low = [100, 103, 99, 104, 100, 102, 101]
    high = [96, 101, 100, 105, 97, 103]
    probability, label = TradeRoutines.EstimateTargetReachability(
        seriesLowTF=low, seriesHighTF=high, currentPrice=101, targetPrice=105,
        horizonLowTF=6, horizonHighTF=2, **kwargs,
    )
    assert probability == pytest.approx(expected, rel=1e-9), "The 1.6.287 terminal estimate changed"
    assert label == "Low", "The released fuzzy classification changed"
    assert TradeRoutines.EstimateTargetReachability([], high, 101, 105, 6, 2) == (0.0, "Min"), "Invalid inputs must return the released fallback"
