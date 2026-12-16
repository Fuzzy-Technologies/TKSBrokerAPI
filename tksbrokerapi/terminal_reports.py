"""Inspect a frozen set of authorized projections and export a selected revision."""

import os
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from tempfile import NamedTemporaryFile

from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Projection

_VIEWS = ("orders", "positions", "operations", "calendar", "allocation", "report")


class ReportPanel:
    """Select views in one immutable, already sanitized snapshot without a provider."""

    def __init__(
        self, views: Mapping[str, Projection], *, allowed: frozenset[str], revision: str, observed_at: datetime,
    ) -> None:
        """Intersect granted capabilities with available views and preserve their original identities."""

        if not revision or not revision.isprintable() or observed_at.utcoffset() is None:
            raise ValueError("Missing report revision or time")
        if not isinstance(allowed, frozenset) or not allowed.issubset(_VIEWS):
            raise ValueError("Invalid report permissions")
        self._views = {
            name: Projection(name, {"revision": revision, "observed_at": observed_at,
                                    "source": views[name].name, "snapshot": views[name].data})
            for name in _VIEWS if name in allowed and name in views
        }
        self._outputs = Renderers(SerializeProjection)
        self._selection = next(iter(self._views), "")
        self._offset = 0

    def Select(self, view: str) -> None:
        """Clear the previous selection on failure so a subsequent export cannot use it."""

        self._selection = view if view in self._views else ""
        self._offset = 0
        if not self._selection:
            raise ValueError("Report unavailable")

    def Handle(self, key: str) -> None:
        """Select a named view or scroll the local render. Keyboard navigation never writes."""

        if key in ("up", "down"):
            self._offset = max(0, self._offset + (1 if key == "down" else -1))
        else:
            self.Select(key)

    def Render(self, width: int, height: int) -> tuple[str, ...]:
        """Display a window of the shared console output."""

        if width <= 0 or height <= 0:
            return ()
        title = f"[{self._selection or 'Unavailable'}]  " + "  ".join(self._views)
        lines = [title]
        if self._selection and height > 1:
            rows = str(self._outputs.Render(self._views[self._selection], "console")).splitlines()
            start = min(self._offset, max(0, len(rows) - height + 1))
            lines.extend(rows[start:start + height - 1])
        return tuple(line[:width] for line in lines)

    def Export(self, format: str, destination: Path | None) -> bool:
        """Publish a complete file at an unused path. None cancels. Conflicts never replace data."""

        if destination is None:
            return False
        if not isinstance(destination, Path) or not destination.name or not self._selection:
            raise ValueError("Select an available report and a destination")
        content = self._outputs.Render(self._views[self._selection], format)
        payload = content.encode("utf-8") if isinstance(content, str) else content
        with NamedTemporaryFile(dir=destination.parent, delete_on_close=False) as staged:
            staged.write(payload)
            staged.close()
            os.link(staged.name, destination)
        return True

    def Close(self) -> None:
        """Drop all projections on session retirement."""

        self._selection = ""
        self._views.clear()


def DemoReports() -> ReportPanel:
    """Build six fixed synthetic views without loading any real account or financial history."""

    views = {
        "orders": Projection("orders", {"rows": ()}),
        "positions": Projection("portfolio", {"symbol": "AAA", "held": 2, "reserved": 0, "unit": "share"}),
        "operations": Projection("deals", {"symbol": "AAA", "units": 2, "fee": None, "currency": "RUB"}),
        "calendar": Projection("calendar", {"symbol": "BBB", "coupon": 15, "currency": "RUB", "date": "2027-01-15"}),
        "allocation": Projection("allocation", {"AAA": 100, "unit": "percent"}),
        "report": Projection("overview", {"total": 200, "currency": "RUB"}),
    }
    return ReportPanel(views, allowed=frozenset(views), revision="demo-1", observed_at=datetime(2026, 1, 1, tzinfo=UTC))
