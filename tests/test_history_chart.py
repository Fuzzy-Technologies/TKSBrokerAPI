"""Exercise the PriceGenerator 2 history integration without broker access."""

import json
import sys
from pathlib import Path

import pandas as pd
import pytest

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker

pytestmark = [
    pytest.mark.filterwarnings("error::DeprecationWarning"),
    pytest.mark.filterwarnings("error::FutureWarning"),
    pytest.mark.filterwarnings("error::RuntimeWarning"),
]


@pytest.fixture
def candle_file(monkeypatch, tmp_path):
    """Provide locally cached instruments and a standard headerless candles file."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_API_TOKEN", "synthetic")
    monkeypatch.setenv("TKS_ACCOUNT_ID", "example-account")
    WriteCatalogueCache(Path("dump.json"), sandbox=False)
    candles = Path("candles.csv")
    candles.write_text(
        "".join(f"2026.01.01,12:{minute:02},101,103,100,102,{minute + 10}\n" for minute in range(25)),
        encoding="UTF-8",
    )

    return candles


@pytest.mark.parametrize(("mode", "marker"), [("i", 'id="chart-spec"'), ("ni", "<svg")])
def test_ExportHistoryFromConsole(candle_file, monkeypatch, mode, marker):
    """Write the existing HTML and Markdown paths from the normal CLI command."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--load-history", str(candle_file), "--render-chart", mode])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "The local history chart CLI command failed"
    html = Path("index.html").read_text(encoding="UTF-8")
    assert "<html" in html and marker in html, f"The {mode} chart renderer returned unexpected markup"
    assert "CANDLES.CSV" in html, "The CLI chart title must identify the input file"
    assert "CANDLES.CSV" in Path("index.html.md").read_text(encoding="UTF-8"), "The chart report is missing its title"

    if mode == "i":
        spec_script = '<script id="chart-spec" type="application/json">'
        spec = json.loads(html.split(spec_script, 1)[1].split("</script>", 1)[0])
        assert len(spec["candles"]) == 25, "The chart lost rows from the legacy CSV"


def test_ExportDataFrameWithoutMutation(candle_file):
    """Accept raw History() columns and preserve the original frame for its caller."""

    client = broker.TinkoffBrokerServer(token="synthetic", accountId="example-account")
    candles = pd.read_csv(candle_file, names=["date", "time", "open", "high", "low", "close", "volume"])
    original = candles.copy(deep=True)
    client.ShowHistoryChart(candles)
    pd.testing.assert_frame_equal(candles, original)

    expected = pd.Timestamp("2026-01-01T12:00Z")
    assert client.priceModel.prices.datetime.iloc[0] == expected, "Broker date and time must be interpreted as UTC"
    assert client.priceModel.timeframe == pd.Timedelta(minutes=1), "Expected one minute between candles"


def test_HistoryThroughPriceGeneratorCSV(candle_file):
    """Round-trip the legacy split timestamps through PriceGenerator's native UTC CSV and chart."""

    from pricegenerator import ReadCSV, WriteCSV

    client = broker.TinkoffBrokerServer(token="synthetic", accountId="example-account")
    history = client.LoadHistory(str(candle_file), show=False)
    assert history is not None, "The broker CSV loader caught a parsing error or warning"

    native_file = Path("native.csv")
    WriteCSV(history, native_file, assume_timezone="UTC")
    restored = ReadCSV(native_file)
    expected = pd.DataFrame({
        "datetime": pd.date_range("2026-01-01 12:00", periods=25, freq="min", tz="UTC", unit="ns"),
        "open": 101.0, "high": 103.0, "low": 100.0, "close": 102.0,
        "volume": [10.0 + minute for minute in range(25)],
    })
    pd.testing.assert_frame_equal(restored, expected, check_exact=True)

    client.ShowHistoryChart(restored, interact=False)
    pd.testing.assert_frame_equal(client.priceModel.prices, restored, check_exact=True)
    assert "<svg" in Path("index.html").read_text(encoding="utf-8"), "The restored UTC candles failed to render"


def test_LoadLongerFileAfterShorterFile(candle_file):
    """Use the whole input file even after the same client has loaded a shorter history."""

    client = broker.TinkoffBrokerServer(token="synthetic", accountId="example-account")
    shorter_file = Path("short.csv")
    shorter_file.write_text("\n".join(candle_file.read_text(encoding="UTF-8").splitlines()[:3]), encoding="UTF-8")
    shorter_history = client.LoadHistory(str(shorter_file), show=False)
    assert len(shorter_history) == 3, "Expected the three candles from the first input file"
    assert str(shorter_history.datetime.dtype) == "datetime64[ns]", "LoadHistory must preserve the legacy datetime dtype"

    client.ShowHistoryChart(str(candle_file), interact=False)
    assert client.priceModel.horizon == 25, "The previously loaded row count truncated the next file"
    assert client.priceModel.ticker == candle_file.name, "The source filename must label the chart"
