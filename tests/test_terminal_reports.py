"""Exercise terminal exports with independent report values and no provider."""

from datetime import datetime, timedelta, timezone
from decimal import Decimal
from pathlib import Path

import pytest

from tksbrokerapi.presentation.serialization import DeserializeProjection
from tksbrokerapi.projections import Projection
from tksbrokerapi.terminal_reports import DemoReports, ReportPanel


def test_frozen_file_names(tmp_path: Path) -> None:
    """Keep the original case, timestamp, missing values and revision across two exports."""

    at = datetime(2026, 12, 17, tzinfo=timezone.utc)
    row = {"ticker": "AAA", "lots": 0, "fee": None}
    panel = ReportPanel.Capture("positions", {"rows": [row]}, observed_at=at)
    row["ticker"] = "BBB"
    first, second = tmp_path / "My positions.JSON", tmp_path / "second.xml"
    panel.Save(str(first))
    panel.Save(str(second))
    data = DeserializeProjection(first.read_text(encoding="utf-8"), format="json")["data"]
    assert data == DeserializeProjection(second.read_text(encoding="utf-8"), format="xml")["data"]
    assert data["observed_at"] == at and data["snapshot"]["rows"][0]["ticker"] == "AAA"
    with pytest.raises(FileExistsError):
        panel.Save(str(first))
    with pytest.raises(ValueError):
        panel.Save(str(tmp_path / "invalid.exe"))
    assert len(list(tmp_path.iterdir())) == 2


def test_ReportRoundTrip(tmp_path: Path) -> None:
    """Check exact offset holdings, reservations, fees and coupons across revision changes."""

    source = {"held": Decimal("-2.5"), "reserved": 0, "unit": "RUB", "fee": None, "coupon": Decimal("12.03")}
    views = {"positions": Projection("portfolio", source), "orders": Projection("orders", {"rows": ()})}
    at = datetime(2026, 1, 1, 3, tzinfo=timezone(timedelta(hours=3)))
    panel = ReportPanel(views, allowed=frozenset({"positions"}), revision="case-1", observed_at=at)
    views.clear()
    for codec in ("json", "yaml", "xml"):
        path = tmp_path / codec
        assert panel.Export(codec, path)
        data = DeserializeProjection(path.read_text(encoding="utf-8"), format=codec)["data"]
        assert data == {"revision": "case-1", "observed_at": at, "source": "portfolio", "snapshot": source}
    with pytest.raises(ValueError):
        panel.Select("orders")
    with pytest.raises(ValueError):
        panel.Export("json", tmp_path / "retired")


def test_ReportFiles(tmp_path: Path) -> None:
    """No replacement or partial output after cancellation, conflicts or an unsupported format."""

    panel = DemoReports()
    panel.Select("calendar")
    assert "BBB" in "\n".join(panel.Render(80, 24))
    for codec in ("console", "markdown", "html", "csv", "xlsx"):
        path = tmp_path / codec
        assert panel.Export(codec, path)
        before = path.read_bytes()
        assert before.startswith(b"PK") if codec == "xlsx" else b"BBB" in before
        with pytest.raises(FileExistsError):
            panel.Export(codec, path)
        assert not panel.Export(codec, None)
        with pytest.raises(ValueError):
            panel.Export("unknown", path)
        assert path.read_bytes() == before
    assert len(list(tmp_path.iterdir())) == 5
    panel.Close()
    with pytest.raises(ValueError):
        panel.Export("json", tmp_path / "retired")
