"""Export an explicit candle range and matching Deals evidence without browser or provider calls."""

import csv
import json
import os
from collections.abc import Iterator, Mapping
from datetime import datetime
from html import escape
from io import Writer
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import cast

from tksbrokerapi.terminal_chart import ChartSnapshot, ChartViewer

_COLUMNS = (
    "kind", "instrument", "observed_utc", "revision", "freshness", "index", "index_type",
    "start_utc", "end_utc", "open", "high", "low", "close", "price_unit", "volume", "volume_unit",
    "indicators", "occurred_utc", "source_id", "order", "event", "signed_units", "cash", "currency",
    "fee_ids", "snapshot_status", "snapshot_profit_loss",
)


def _Rows(snapshot: ChartSnapshot, first: int | str, last: int | str) -> Iterator[dict[str, object]]:
    """Select inclusive source indexes, using time to retain executions in gaps."""

    positions = {bar.interval.index: i for i, bar in enumerate(snapshot.bars)}
    if (
        type(first) not in (int, str) or type(last) not in (int, str)
        or first not in positions or last not in positions or positions[first] > positions[last]
    ):
        raise ValueError("choose two existing bar indexes in chronological order")

    start, stop = positions[first], positions[last] + 1
    bars = snapshot.bars[start:stop]
    left, right = bars[0].interval.start, bars[-1].interval.end
    deals = snapshot.deals.data
    summary = cast(Mapping[str, object], deals["summary"])
    base = {
        "instrument": deals["instrument_id"], "observed_utc": snapshot.request.scope.observed_at.isoformat(),
        "revision": deals["revision"], "freshness": "stale" if snapshot.stale else "current",
        "currency": deals["currency"],
    }
    # Keep full-snapshot P/L separate. A visible range can begin halfway through a position.
    yield {
        **base, "kind": "snapshot", "start_utc": left.isoformat(), "end_utc": right.isoformat(),
        "snapshot_status": summary["status"], "snapshot_profit_loss": summary["current_profit_loss"],
    }
    for pos, bar in enumerate(bars, start):
        indicators = {
            overlay.name: str(overlay.values[pos]) if overlay.values[pos] is not None else None
            for overlay in snapshot.overlays
        }
        yield {
            **base, "kind": "bar", "index": bar.interval.index, "index_type": type(bar.interval.index).__name__,
            "start_utc": bar.interval.start.isoformat(), "end_utc": bar.interval.end.isoformat(),
            "open": bar.open.value, "high": bar.high.value, "low": bar.low.value, "close": bar.close.value,
            "price_unit": bar.open.unit, "volume": bar.volume, "volume_unit": bar.volume_unit,
            "indicators": json.dumps(indicators, ensure_ascii=False),
        }

    # Multiple fills can share an order fee. Link it to each fill and emit it only once.
    orders = set()
    for group in ("executions", "fees"):
        for event in cast(tuple[Mapping[str, object], ...], deals[group]):
            occurred = cast(datetime, event["occurred_at"])
            if group == "executions":
                if not left <= occurred < right:
                    continue
                orders.add(event["order_key"])
            elif event["order_key"] not in orders:
                continue
            index = event.get("bar_index")
            yield {
                **base, "kind": event["kind"], "occurred_utc": occurred.isoformat(),
                "source_id": event["source_id"], "order": event["order_key"], "event": event["event_key"],
                "index": index, "index_type": type(index).__name__ if index is not None else None,
                "signed_units": event.get("signed_units"), "cash": event["amount"],
                "fee_ids": json.dumps(event["order_fee_ids"]) if group == "executions" else None,
            }


def _Csv(output: Writer[str], rows: Iterator[dict[str, object]]) -> None:
    """Preserve exact decimals and reject ambiguous spreadsheet formulas in text fields."""

    writer = csv.DictWriter(output, fieldnames=_COLUMNS)
    writer.writeheader()
    for row in rows:
        if any(isinstance(v, str) and v.lstrip().startswith(("=", "+", "-", "@")) for v in row.values()):
            raise ValueError("unsafe CSV text cell")
        writer.writerow(row)


def _Html(output: Writer[str], rows: Iterator[dict[str, object]]) -> None:
    """Write a self-contained, source-ordered ledger and candle table."""

    output.write(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Chart range</title>'
        '<style>body{font:15px system-ui}table{border-collapse:collapse}th,td{padding:6px;white-space:nowrap;'
        'border:1px solid #bbb}th{position:sticky;top:0;background:#eee}tr:nth-child(even){background:#eef6ff}</style>'
        '<h1>Chart range</h1><p>UTC intervals include the start and exclude the end. '
        'Profit and loss cover the full snapshot. Fees refer to the selected orders. '
        'Blank values are unavailable or inapplicable.</p><table><thead><tr>'
    )
    output.write("".join(f"<th>{column}</th>" for column in _COLUMNS))
    output.write("</tr></thead><tbody>")
    for row in rows:
        output.write("<tr>")
        for column in _COLUMNS:
            value = row.get(column)
            output.write(f"<td>{escape(str(value)) if value is not None else ''}</td>")
        output.write("</tr>")
    output.write("</tbody></table></html>")


def ExportChart(
    viewer: ChartViewer, path: Path, *, first: int | str, last: int | str, cancelled: bool = False,
) -> bool:
    """Publish a new UTF-8 CSV or HTML file for inclusive source indexes, ignoring viewport zoom.

    Return False on cancellation. Invalid inputs raise ValueError. Hard-link publication
    requires a supporting file system and fails with FileExistsError for any existing target.
    """

    if cancelled:
        return False
    suffix = path.suffix.lower()
    if suffix not in (".csv", ".html"):
        raise ValueError("expected an explicit .csv or .html destination")

    rows = _Rows(viewer.Snapshot, first, last)
    with NamedTemporaryFile(mode="w", encoding="utf-8", newline="", dir=path.parent, delete_on_close=False) as output:
        (_Csv if suffix == ".csv" else _Html)(output, rows)
        output.close()
        os.link(output.name, path)
        return True
