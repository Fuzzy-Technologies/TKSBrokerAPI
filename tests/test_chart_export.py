"""Cross-check selected bar ranges and immutable trade evidence through local chart adapters."""

import csv
import json
from collections.abc import Callable, Mapping
from dataclasses import replace
from decimal import Decimal
from html import unescape
from pathlib import Path
from typing import cast
from unittest.mock import Mock, patch

import pandas as pd
import pytest

from tksbrokerapi import TKSBrokerAPI as cli
from tksbrokerapi.chart_export import ExportChart
from tksbrokerapi.terminal_chart import ChartViewer, DemoChart, Overlay
from tksbrokerapi.TradeRoutines import FastPSAR


def test_ExportChart(tmp_path: Path) -> None:
    """Check time, units, gaps, full P/L and order-specific charges against fixed values."""

    viewer = DemoChart()
    viewer.Handle("+")
    viewer.Handle("+")
    viewer.Handle("+")
    table, page = tmp_path / "candles.csv", tmp_path / "candles.html"
    for path in (table, page):
        assert ExportChart(viewer, path, first=14, last=28)

    with table.open(encoding="utf-8", newline="") as source:
        rows = list(csv.DictReader(source))
    headline, *bars, buy, sell, fee1, fee2 = rows
    assert headline["snapshot_profit_loss"] == "8.00" and len(bars) == 8
    assert [bar["start_utc"][11:16] for bar in bars] == [
        "09:02", "09:03", "09:04", "09:05", "09:07", "09:08", "09:09", "09:10",
    ]
    assert [bars[0][key] for key in ("open", "high", "low", "close", "price_unit", "volume", "volume_unit")] == [
        "100", "102", "99", "101", "RUB", "46", "units",
    ]
    assert buy["source_id"] == '["buy","buy","1"]' and sell["source_id"] == '["sell","sell","1"]'
    assert [row["cash"] for row in (buy, sell, fee1, fee2)] == ["-101", "110", "-0.50", "-0.50"]
    assert json.loads(buy["fee_ids"]) == [fee1["source_id"]]
    assert json.loads(sell["fee_ids"]) == [fee2["source_id"]]
    assert json.loads(bars[4]["indicators"]) == {"SMA2": None}
    html = unescape(page.read_text(encoding="utf-8"))
    assert "<script" not in html and "http" not in html
    assert all(f"<td>{value}</td>" in html for value in ("8.00", "2026-01-12T09:02:00+00:00", "-0.50", "101"))
    assert buy["source_id"] in html and sell["source_id"] in html
    summary = viewer.Snapshot.deals.data["summary"]
    assert isinstance(summary, Mapping) and summary["current_profit_loss"] == Decimal("8.00")


def test_ExportChartPreservesFiles(tmp_path: Path) -> None:
    """Cancelling, invalid ranges, missing indexes and collisions leave the destination intact."""

    viewer = DemoChart()
    path = tmp_path / "existing.csv"
    path.write_bytes(b"untouched")
    assert not ExportChart(viewer, path, first=10, last=32, cancelled=True)
    for start, end in ((11, 12), (32, 10)):
        with pytest.raises(ValueError):
            ExportChart(viewer, path, first=start, last=end)
    with pytest.raises(FileExistsError):
        ExportChart(viewer, path, first=10, last=32)
    assert list(tmp_path.iterdir()) == [path] and path.read_bytes() == b"untouched"


def test_IndexedOverlays(tmp_path: Path) -> None:
    """Short PSAR histories keep sparse indexes. Shifted tails never wrap into initial rows."""

    chart = DemoChart().Snapshot
    high = pd.Series([101., 104., 102.], index=[10, 12, 14])
    low = pd.Series([98., 101., 99.], index=high.index)
    assert FastPSAR(high.iloc[:1], low.iloc[:1]) is None
    for offset, expected in ((1, [None, None, "98.0"]), (-1, ["98.0", "98.0", None])):
        psar = FastPSAR(high, low, offset=offset)
        assert psar is not None and psar.index.equals(high.index)
        values = tuple(None if pd.isna(value) else Decimal(str(value)) for value in psar["long"])
        indicator = Overlay("PSAR", values + (None,) * (len(chart.bars) - len(values)))
        viewer = ChartViewer(replace(chart, overlays=(indicator,)))
        viewer.Handle("home")
        assert ("unavailable" if offset > 0 else "98.0") in viewer.Render(80, 24)[3]
        path = tmp_path / f"{offset}.csv"
        ExportChart(viewer, path, first=10, last=14)
        with path.open(encoding="utf-8", newline="") as source:
            actual = [json.loads(row["indicators"])["PSAR"] for row in csv.DictReader(source) if row["kind"] == "bar"]
            assert actual == expected


def test_DealsCommand(tmp_path: Path) -> None:
    """Replay the same cash events through the existing Deals command using a recording account."""

    report = tmp_path / "deals.md"
    trader = Mock(spec=cli.TinkoffBrokerServer)
    trader.moreDebug = trader.useHTMLReports = False
    trader.server = "fixture"
    trader._DiscoverAccounts.return_value = {"accounts": [{
        "id": "synthetic-001", "status": "ACCOUNT_STATUS_OPEN", "accessLevel": "ACCOUNT_ACCESS_LEVEL_READ_ONLY",
    }]}
    trader.Deals.side_effect = cli.TinkoffBrokerServer.Deals.__get__(trader)
    trader.SendAPIRequest.return_value = {"operations": [
        {
            "state": "OPERATION_STATE_EXECUTED", "operationType": "OPERATION_TYPE_" + kind, "figi": "",
            "quantity": int(kind != "BROKER_FEE"), "date": f"2026-01-12T09:{minute}:00Z",
            "payment": {"units": units, "nano": nano, "currency": "rub"},
        }
        for kind, minute, units, nano in (
            ("BUY", "02", -101, 0), ("SELL", "10", 110, 0),
            ("BROKER_FEE", "03", 0, -500000000), ("BROKER_FEE", "11", 0, -500000000),
        )
    ]}
    with patch.object(cli, "TinkoffBrokerServer", return_value=trader):
        main = cast(Callable[..., int], cli.Main)
        assert main(sandbox=True, account_id="synthetic-001", deals=["2026-01-12"], output=str(report)) == 0
    text = report.read_text(encoding="utf-8")
    assert "-101.00 rub" in text and "+110.00 rub" in text and text.count("-0.50 rub") == 2
    trader.SendAPIRequest.assert_called_once()
