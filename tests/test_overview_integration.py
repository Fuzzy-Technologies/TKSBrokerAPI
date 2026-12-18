"""Exercise the installed 2.x overview command and its real snapshot and output adapters."""

import csv
import json
import runpy
import sys
from collections.abc import Mapping
from contextlib import closing
from decimal import Decimal
from html import unescape
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from typing import Any
from xml.etree import ElementTree

import pytest
from openpyxl import load_workbook
from test_overview import CashSnapshot, OffsetSnapshot, Position, Snapshot

from tksbrokerapi._version import __version__
from tksbrokerapi.overview import ReadOverview

if (
    __version__ == "1.6"
    and find_spec("tksbrokerapi.presentation") is None
    and find_spec("tksbrokerapi.projections") is None
):
    pytest.skip("Standalone 1.6 overview draft has no projection or presentation modules", allow_module_level=True)

else:
    from tksbrokerapi.presentation.renderers import Renderers
    from tksbrokerapi.presentation.serialization import (
        DeserializeProjection,
        SerializeProjection,
    )
    from tksbrokerapi.projections import Projection


def Command(monkeypatch: pytest.MonkeyPatch, source: Path, *options: str) -> int:
    """Run the module as a command under the test process's socket restrictions."""

    module = "tksbrokerapi.overview"

    with monkeypatch.context() as context, pytest.raises(SystemExit) as result:
        context.delitem(sys.modules, module)
        context.setattr(sys, "argv", [module, str(source), *options])
        runpy.run_module(module, run_name="__main__", alter_sys=True)

    assert isinstance(result.value.code, int), "the overview command returned no numeric status"

    return result.value.code


@pytest.mark.parametrize("entry", ["module", "console"])
def test_OneSnapshotAcrossOutputs(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str) -> None:
    """Compare every exported byte against one projection with two unresolved currencies."""

    snapshot = CashSnapshot()
    assert snapshot["orders"] and snapshot["calendar"], "the fixture needs an order and a bond payment"
    snapshot["positions"][1]["value"] = Decimal("160.000000001")
    snapshot["positions"][2]["value"] = Decimal("269.999999999")
    wire = SerializeProjection("overview_snapshot", snapshot)
    source = tmp_path / "input.json"
    source.write_text(wire, encoding="utf-8")
    view = ReadOverview(wire)
    data: Mapping[str, Any] = view.data
    rows = data["positions"]

    assert isinstance(view, Projection) and view.name == "overview", "the result bypassed the projection contract"
    assert tuple(row["source_id"] for row in rows) == ("R", "U", "E", "C"), "cash identities changed"
    assert tuple(row["metadata_resolved"] for row in rows) == (True, False, False, True), "missing metadata was lost"
    assert rows[1]["reserved_units"] == Decimal(1), "USD reservations disappeared"
    assert data["allocation"]["country"]["unknown"]["value"] == Decimal(430), "unresolved value was lost"
    totals = {
        "base_currency": "RUB", "nav": Decimal(990), "known_value": Decimal(990), "complete": True, "position_count": 4,
        "data_complete": True, "nav_reconciliation": "exact", "delta": Decimal(0),
        "rounded_nav": Decimal("990.00"), "rounded_known_value": Decimal("990.00"),
        "currency_rule": {
            "currency": "RUB", "version": "ISO4217-2026-09-17/v1", "minor_unit": Decimal("0.01"),
            "rounding": "ROUND_HALF_EVEN", "status": "known",
        },
    }
    assert data["totals"] == totals, "account totals changed"

    for block in ("positions", "orders", "calendar"):
        assert data[block] == snapshot[block], f"Python changed {block}"

    reports = Renderers(SerializeProjection)

    for name in ("console", "markdown", "html", "json", "yaml", "xml", "csv", "xlsx"):
        target = tmp_path / f"report.{name}"
        options = ["--format", name, "--output", str(target)]

        if entry == "module":
            code = Command(monkeypatch, source, *options)

        else:
            from tksbrokerapi import TKSBrokerAPI as broker

            monkeypatch.setattr(broker, "TinkoffBrokerServer", lambda **kwargs: pytest.fail("Unexpected broker access"))
            monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "overview", str(source), *options])

            with pytest.raises(SystemExit) as result:
                broker.Main()

            code = result.value.code

        expected = reports.Render(view, name)
        content = target.read_bytes()

        assert code == 0, f"{name} export failed"
        assert content == (expected.encode("utf-8") if isinstance(expected, str) else expected), f"{name} differs"

        if name in ("json", "yaml", "xml"):
            decoded = DeserializeProjection(content.decode("utf-8"), format=name)["data"]
            assert decoded["totals"] == totals, f"{name} changed totals"

            for block in ("positions", "orders", "calendar"):
                assert decoded[block] == list(snapshot[block]), f"{name} changed {block}"

        elif name == "csv":
            table = dict(csv.reader(StringIO(content.decode("utf-8"))))
            assert table["orders[0].order_id"] == "pending", "CSV lost the pending order"
            assert table["calendar[0].amount"] == "20", "CSV changed the bond payment"
            assert Decimal(table["totals.known_value"]) == totals["known_value"], "CSV changed the portfolio value"
            assert Decimal(table["positions[1].value"]) == snapshot["positions"][1]["value"], "CSV rounded USD"

    assert source.read_text(encoding="utf-8") == wire, "an export modified its input"


def test_RefreshExplicitMarkdown(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Let external readers follow an explicitly selected report without retaining stale orders."""

    snapshot = CashSnapshot()
    source = tmp_path / "input.json"
    target = tmp_path / "holdings.md"

    for identity in ("pending", "replacement"):
        snapshot["orders"][0]["order_id"] = identity
        source.write_text(SerializeProjection("overview_snapshot", snapshot), encoding="utf-8")
        assert Command(monkeypatch, source, "--format", "markdown", "--output", str(target)) == 0, "refresh failed"
        lines = unescape(target.read_text(encoding="utf-8")).splitlines()
        orders = [line for line in lines if line.startswith("| orders[0].order_id |")]
        assert orders == [f"| orders[0].order_id | {identity} |"], "order is missing or stale"


def test_UntrustedReportText(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Treat snapshot paths, terminal sequences and HTML as inert data."""

    monkeypatch.chdir(tmp_path)
    snapshot = CashSnapshot()
    snapshot["positions"][1]["instrument_id"] = "\x1b[2J<script>bad()</script>"
    snapshot["output"] = "unexpected.html"
    source = tmp_path / "input.json"
    source.write_text(SerializeProjection("overview_snapshot", snapshot), encoding="utf-8")

    assert Command(monkeypatch, source) == 0, "the default console view failed"
    console = capsys.readouterr().out
    assert "\x1b" not in console and r"\x1b[2J" in console, "terminal controls reached stdout"

    assert Command(monkeypatch, source, "--format", "html") == 0, "the HTML report failed"
    html = capsys.readouterr().out
    assert "<script>" not in html and "&lt;script&gt;" in html, "a holding injected HTML"
    assert list(tmp_path.iterdir()) == [source], "a snapshot selected an output path"


def test_RejectInvalidSnapshotsAndOutputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """Reject malformed snapshots and unsupported delivery without replacing a previous report."""

    snapshot = CashSnapshot()
    wire = SerializeProjection("overview_snapshot", snapshot)
    source = tmp_path / "input.json"
    target = tmp_path / "existing.md"
    target.write_bytes(b"keep")
    snapshot["positions"][0]["unexpected\x1b[2J"] = "value"
    invalid = (
        SerializeProjection("overview", snapshot),
        wire.replace('"version":1', '"version":2'),
        SerializeProjection("overview_snapshot", CashSnapshot() | {"positions": []}),
        SerializeProjection("overview_snapshot", snapshot),
    )

    for text in invalid:
        source.write_text(text, encoding="utf-8")

        with pytest.raises((ValueError, TypeError)):
            ReadOverview(text)

        assert Command(monkeypatch, source, "--output", str(target)) == 8, "invalid input reached the exporter"

    source.write_text(wire, encoding="utf-8")
    assert Command(monkeypatch, source, "--format", "xlsx") == 2, "binary output reached the terminal"
    assert Command(monkeypatch, source, "--format", "bad\x1b[2J", "--output", str(target)) == 2, "unknown format"
    assert target.read_bytes() == b"keep", "failed export replaced an existing report"
    captured = capsys.readouterr()
    assert not captured.out and "\x1b" not in captured.err, "invalid content reached the terminal"


def _Fields(value: object, key: str = "") -> dict[str, str]:
    """Flatten the fixture and decoded fields independently of the presentation package."""

    if isinstance(value, Mapping):
        if set(value) == {"$decimal"}:
            return {key: value["$decimal"]}

        items = ((f"{key}.{name}" if key else name, item) for name, item in value.items())

    elif isinstance(value, (tuple, list)):
        items = ((f"{key}[{index}]", item) for index, item in enumerate(value))

    else:
        return {key: "null" if value is None else str(value)}

    return {path: scalar for name, item in items for path, scalar in _Fields(item, name).items()}


def _ReadFields(path: Path, name: str) -> dict[str, str]:
    """Read the actual worksheet, text table or interchange document without using the renderer."""

    if name == "xlsx":
        with closing(load_workbook(path, read_only=True)) as book:
            rows = list(book["Report"].values)[1:]

    else:
        text = path.read_text(encoding="utf-8")

        if name in ("json", "yaml"):
            document = text if name == "json" else text.removeprefix("---\n").removesuffix("\n...\n")

            return _Fields(json.loads(document)["data"])

        if name == "xml":
            rows = [(cell.attrib["key"], json.loads(cell.text)) for cell in ElementTree.fromstring(text).findall("data")]
            assert len(dict(rows)) == len(rows), "XML repeated a projection section"

            return _Fields(dict(rows))

        if name == "html":
            body = ElementTree.fromstring("<tbody>" + text.split("<tbody>")[1].split("</tbody>")[0] + "</tbody>")
            rows = [(row[0].text, row[1].text) for row in body]

        elif name == "markdown":
            rows = [unescape(line[2:-2]).split(" | ") for line in text.splitlines()[4:]]

        elif name == "csv":
            rows = list(csv.reader(StringIO(text)))[1:]

        else:
            assert name == "console"
            rows = [line.split(maxsplit=1) for line in text.splitlines()[2:]]

    assert len(dict(rows)) == len(rows), f"{name} repeated a field"

    return dict(rows)


@pytest.mark.parametrize("entry", ["module", "console"])
def test_OffsettingErrorsAcrossExports(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, entry: str) -> None:
    """A duplicated RUB balance and two lost cash rows cancel in NAV but fail each independent oracle."""

    snapshot = OffsetSnapshot()
    wire = SerializeProjection("overview_snapshot", snapshot)
    source = tmp_path / "input.json"
    source.write_text(wire, encoding="utf-8")
    expected = _Fields({
        "positions": snapshot["positions"],
        "totals": {
            "nav": 1000, "known_value": 1000, "base_currency": "RUB", "position_count": 4, "complete": True,
            "data_complete": True, "nav_reconciliation": "exact", "delta": 0,
            "rounded_nav": "1000.00", "rounded_known_value": "1000.00",
            "currency_rule": {
                "currency": "RUB", "version": "ISO4217-2026-09-17/v1", "minor_unit": Decimal("0.01"),
                "rounding": "ROUND_HALF_EVEN", "status": "known",
            },
        },
    })
    buckets = {
        "currency": {"RUB": (900, 90, "SR"), "USD": (60, 6, "U"), "EUR": (40, 4, "E")},
        "country": {"RU": (900, 90, "SR"), "unknown": (100, 10, "UE")},
        "asset": {"share": (800, 80, "S"), "cash": (200, 20, "RUE")},
        "sector": {"industry": (800, 80, "S"), "cash": (200, 20, "RUE")},
    }

    for dimension, groups in buckets.items():
        for key, (amount, weight, ids) in groups.items():
            bucket = {"value": amount, "percent": weight, "sources": tuple(ids)}
            expected.update(_Fields(bucket, f"allocation.{dimension}.{key}"))

    def Check(fields: dict[str, str], label: str) -> None:
        """Reject foreign positions, duplicated contributions, swapped marks and wrong percentages."""

        actual = {k: v for k, v in fields.items() if k.startswith(("allocation.", "positions[", "totals."))}
        assert actual == expected, f"{label} changed the 900/60/40 portfolio"

    Check(_Fields(ReadOverview(wire).data), "Python")

    for name in ("console", "markdown", "html", "json", "yaml", "xml", "csv", "xlsx"):
        target = tmp_path / f"{entry}.{name}"
        options = ["--format", name, "--output", str(target)]

        if entry == "module":
            code = Command(monkeypatch, source, *options)

        else:
            monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "overview", str(source), *options])

            with pytest.raises(SystemExit) as result:
                runpy.run_module("tksbrokerapi", run_name="__main__")

            code = result.value.code

        assert code == 0, f"{entry} rejected the {name} export"
        Check(_ReadFields(target, name), f"{entry} {name}")

    assert source.read_text(encoding="utf-8") == wire, "an exporter changed its original snapshot"


@pytest.mark.parametrize("kind", ["console", "markdown", "html", "csv", "xlsx", "json", "xml", "yaml"])
def test_SubMinorDeltaAcrossOfflineOutputs(tmp_path, monkeypatch, kind):
    """The exported one-kopeck display difference must not change the exact comparison."""

    snapshot = CashSnapshot()
    snapshot["positions"][0]["value"] += Decimal("0.005740")
    source = tmp_path / "input.json"
    target = tmp_path / f"output.{kind}"
    wire = SerializeProjection("overview_snapshot", snapshot)
    source.write_text(wire, encoding="utf-8")

    assert Command(monkeypatch, source, "--format", kind, "--output", str(target)) == 0
    fields = _ReadFields(target, kind)
    assert fields["totals.data_complete"] == "True" and fields["totals.complete"] == "False"
    assert fields["totals.nav_reconciliation"] == "below_minor_unit"
    assert fields["totals.delta"] == "-0.005740"
    assert fields["totals.rounded_nav"] == "990.00" and fields["totals.rounded_known_value"] == "990.01"
    assert fields["totals.currency_rule.minor_unit"] == "0.01"
    assert source.read_text(encoding="utf-8") == wire


@pytest.mark.parametrize("kind", ["console", "markdown", "html", "csv", "xlsx", "json", "xml", "yaml"])
def test_GroupedValuationAcrossOutputs(tmp_path, monkeypatch, kind):
    """Reorder the same holdings and verify both aggregate levels across the CLI and offline replay."""

    rows = [
        Position(str(index), "RUB", 1, Decimal(value), "RU", asset="share" if index < 3 else "bond")
        for index, value in enumerate(("0.123", "0.234", "0.345", "0.004"))
    ]
    source = tmp_path / "input.json"

    for index, order in enumerate((rows, rows[::-1])):
        snapshot = Snapshot(Decimal("0.71"), *order)
        wire = SerializeProjection("overview_snapshot", snapshot)
        source.write_text(wire, encoding="utf-8")
        replay = ReadOverview(wire).data
        assert replay["totals"]["known_value"] == Decimal("0.706")
        assert replay["allocation"]["asset"]["share"]["value"] == Decimal("0.702")
        assert sum(replay["rounded"]["allocation"]["asset"].values()) == Decimal("0.70")
        target = tmp_path / f"report-{index}.{kind}"
        assert Command(monkeypatch, source, "--format", kind, "--output", str(target)) == 0
        fields = _ReadFields(target, kind)
        assert fields["allocation.asset.share.value"] == "0.702"
        assert fields["rounded.allocation.asset.share"] == "0.70"
        assert fields["totals.known_value"] == "0.706" and fields["totals.rounded_known_value"] == "0.71"
        assert fields["totals.delta"] == "0.004" and fields["totals.nav_reconciliation"] == "below_minor_unit"
        assert source.read_text(encoding="utf-8") == wire
