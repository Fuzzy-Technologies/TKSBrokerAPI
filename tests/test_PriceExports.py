"""Exercise the public history and price report paths with offline quotations."""

from copy import deepcopy
from datetime import datetime
from decimal import Decimal, localcontext
from pathlib import Path
from unittest.mock import Mock

import pandas as pd
import pytest

from tksbrokerapi import TKSBrokerAPI as broker


def Client():
    """Use only the report and history boundaries without constructing a live session."""

    client = object.__new__(broker.TinkoffBrokerServer)
    client.ticker, client.figi = "TEST", "TEST-FIGI"
    client.moreDebug = False
    client.historyFile = None
    client.SendAPIRequest = Mock(side_effect=AssertionError("Unexpected broker access"))

    return client


def Candle(hour, volume):
    """Include values outside float64's exact representation of a price."""

    return {
        "time": f"2026-01-02T{hour:02d}:00:00Z",
        "open": {"units": "0", "nano": 1},
        "high": {"units": "9007199254740993", "nano": 123456789},
        "low": {"units": "0", "nano": -7},
        "close": {"units": "1", "nano": 0},
        "volume": str(volume),
    }


@pytest.mark.parametrize("separator", [",", ";"])
def test_CsvKeepsWirePricesAndAnalyticalFloats(tmp_path, separator):
    """Compare exact CSV bytes, including an incremental rewrite, and unchanged analytical values."""

    client = Client()
    candles = [Candle(11, 12), Candle(10, 7)]
    original = deepcopy(candles)
    client._DownloadHistoryBlock = Mock(return_value=(None, None, {"candles": candles}))
    options = {"start": "2026-01-02", "end": "2026-01-02", "show": False, "csvSep": separator}
    analytical = client.History(**options)
    path = tmp_path / "candles.csv"
    client.historyFile = str(path)
    expected = (
        "2026.01.02,10:00,0.000000001,9007199254740993.123456789,-0.000000007,1.0,7\n"
        "2026.01.02,11:00,0.000000001,9007199254740993.123456789,-0.000000007,1.0,12\n"
    ).replace(",", separator).encode()

    for incremental in [False, False, True]:
        with localcontext() as context:
            context.prec = 3
            returned = client.History(onlyMissing=incremental, **options)

        assert path.read_bytes() == expected, "History rounded a price, leaked an exponent or changed CSV layout"

        if not incremental:
            pd.testing.assert_frame_equal(returned, analytical, check_exact=True)

        assert list(returned) == list(analytical), "Temporary export data escaped into the analytical frame"

    assert candles == original, "Formatting modified the input quotations"
    client.SendAPIRequest.assert_not_called()


def test_OverlapUsesNewerWindow(tmp_path, monkeypatch):
    """Run the newest request first, then return an older version of the same candle."""

    client = Client()
    path = tmp_path / "overlap.csv"
    client.historyFile = str(path)
    monkeypatch.setitem(broker.TKS_CANDLE_INTERVALS, "hour", ["CANDLE_INTERVAL_HOUR", 60, 12])
    monkeypatch.setattr(broker, "CPU_USAGES", 1)

    def Download(start, end, interval):
        """Both windows include noon. Only the newer one carries its updated volume."""

        return start, end, {"candles": [Candle(12, 9 if start.hour == 12 else 1)]}

    client._DownloadHistoryBlock = Download
    frame = client.History(start="2026-01-02", end="2026-01-02", show=False)

    assert frame["volume"].tolist() == [9], "The older window replaced the newest candle"
    assert path.read_bytes().endswith(b",9\n"), "The CSV and Python retained different candles"


def test_PriceReportsShareDeterministicText(tmp_path, monkeypatch):
    """Freeze report metadata and compare both rendered files against independent prices."""

    class Clock(datetime):
        """Supply a fixed report timestamp."""

        @classmethod
        def now(cls, tz=None):
            """Match datetime.now for this report."""

            return cls(2026, 1, 2, 12, 0, tzinfo=tz)

    monkeypatch.setattr(broker, "datetime", Clock)
    client = Client()
    client.pricesFile = str(tmp_path / "prices.md")
    client.useHTMLReports = True
    instruments = [{
        "ticker": "TEST", "figi": "TEST-FIGI", "type": "Shares", "currency": "rub",
        "currentPrice": {
            "closePrice": 1e-10, "lastPrice": Decimal("9007199254740993.123456789"), "changes": 1.256,
            "limitDown": -0.0, "limitUp": None, "sell": [{"price": Decimal("1.23456789012345")}],
            "buy": [{"price": 0.1 + 0.2}],
        },
    }]
    original = deepcopy(instruments)
    outputs = []

    for precision in (3, 28):
        with localcontext() as context:
            context.prec = precision
            report = client.ShowListOfPrices(instruments, show=False, onlyFiles=True)

        markdown = Path(client.pricesFile).read_bytes()
        html = (tmp_path / "prices.html").read_bytes()
        outputs.append((markdown, html))
        assert markdown == report.encode(), "File and returned price table differ"

        for expected in [b"0.0000000001", b"9007199254740993.123456789", b"+1.26%", b"0.00 / N/A", b"1.23456789012345 / 0.30"]:
            assert expected in markdown and expected in html, f"Incorrect presentation of {expected!r}"

    assert outputs[0] == outputs[1], "Changing the caller's decimal context altered a price export"
    assert instruments == original, "Report generation mutated the source instrument list"
    client.SendAPIRequest.assert_not_called()
