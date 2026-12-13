"""Exercise the installed 2.x overview command and its real snapshot and output adapters."""

import csv
import runpy
import sys
from collections.abc import Mapping
from decimal import Decimal
from html import unescape
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from test_overview import CashSnapshot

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

        assert Command(monkeypatch, source, "--output", str(target)) == 2, "invalid input reached the exporter"

    source.write_text(wire, encoding="utf-8")
    assert Command(monkeypatch, source, "--format", "xlsx") == 2, "binary output reached the terminal"
    assert Command(monkeypatch, source, "--format", "bad\x1b[2J", "--output", str(target)) == 2, "unknown format"
    assert target.read_bytes() == b"keep", "failed export replaced an existing report"
    captured = capsys.readouterr()
    assert not captured.out and "\x1b" not in captured.err, "invalid content reached the terminal"
