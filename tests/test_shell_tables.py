"""Verify the shell's display contract on independent, offline projection fixtures."""

from decimal import Decimal
from functools import partial
from typing import NamedTuple

import pytest

from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.presentation.shell import RenderOutcome, RenderShell
from tksbrokerapi.projections import (
    Deal,
    DealKind,
    Projection,
    QueryDeals,
    QueryRows,
    View,
)


class Outcome(NamedTuple):
    """Match the result fields of the dispatcher without exposing a handler."""

    status: str
    result: Projection | None = None
    error: str | None = None


def test_MarketDepth() -> None:
    """Compare complete wide and stacked rows, including unknown and zero prices."""

    depth = QueryRows(
        View.MARKET_DATA,
        (("AAA", None), ("BBB", Decimal("0.00"))),
        lambda row: {"symbol": row[0], "bid": row[1], "currency": "RUB"},
    )
    assert RenderOutcome(Outcome("ok", depth)) == (
        "market_data\ncontext  {}\n[rows]\n"
        "symbol  bid        currency\n"
        "AAA     <unknown>  RUB\n"
        "BBB     0.00       RUB\n"
    )
    assert RenderShell(depth, columns=16) == (
        "market_data\ncontext  {}\n[rows]\n"
        "[0]\nsymbol  AAA\nbid  <unknown>\ncurrency  RUB\n"
        "[1]\nsymbol  BBB\nbid  0.00\ncurrency  RUB\n"
    )


def test_InstrumentSelection() -> None:
    """Keep long identifiers, Cyrillic names, wide symbols and combining accents."""

    name = "Газпром"
    symbol = "LONG-SYMBOL-0000123456789"
    view = Projection("instruments", {"rows": (
        {"symbol": symbol, "name": name}, {"symbol": "界界", "name": "e\u0301"},
    )})
    text = RenderShell(view, columns=12)
    assert name in text and symbol in text.replace("\n  ", "")
    assert all(len(line) + line.count("界") <= 12 for line in text.splitlines())
    wide = RenderShell(view).splitlines()
    assert wide[-1].index("e") + 2 == wide[-2].index(name)


def test_OverviewReadback() -> None:
    """Preserve four currencies, unknown metadata and reserves without revaluing #283."""

    view = Projection("overview", {
        "totals": {"nav": Decimal("990.000000001"), "base_currency": "RUB"},
        "positions": (
            {"currency": "RUB", "value": Decimal("500.000000001"), "reserved_units": 0},
            {"currency": "USD", "value": 160, "reserved_units": 1},
            {"currency": "EUR", "value": 270, "reserved_units": None},
            {"currency": "CNY", "value": 60, "reserved_units": 0},
        ),
        "calendar": ({"coupon": Decimal("1.020"), "currency": "RUB"},),
        "orders": (),
    })
    formats = Renderers(SerializeProjection)
    original = {key: formats.Render(view, key) for key in ("console", "json", "csv")}
    formats.Register("shell", partial(RenderShell, columns=40))
    wire = original["json"]
    assert isinstance(wire, str)
    # JSON canonicalizes keys. Preserve the field order of each input snapshot.
    decoded = DeserializeProjection(wire)
    restored = Projection(decoded["name"], decoded["data"])
    assert restored == view
    text = formats.Render(view, "shell")
    assert isinstance(text, str) and text == RenderShell(view, columns=40)
    assert "totals.nav  990.000000001" in text
    assert "totals.base_currency  RUB" in text
    assert [line.split() for line in text.splitlines() if line.startswith(("RUB", "USD", "EUR", "CNY"))] == [
        ["RUB", "500.000000001", "0"], ["USD", "160", "1"],
        ["EUR", "270", "<unknown>"], ["CNY", "60", "0"],
    ]
    assert "[calendar]\ncoupon  currency\n1.020   RUB\norders  []" in text
    assert formats.Render(view, "shell") == text
    replay = RenderShell(restored, columns=40)
    assert "totals.nav  990.000000001" in replay
    assert [line.split() for line in replay.splitlines() if line.startswith("USD")] == [["USD", "1", "160"]]
    assert {key: formats.Render(view, key) for key in original} == original


def test_PendingDeals() -> None:
    """A pending payment without a price or currency must not acquire either."""

    result = QueryDeals((Deal("demo", DealKind.BUY, None, False),))
    text = RenderShell(result, columns=24)
    assert "posted  False" in text and "currency  <unknown>" in text and "amount  <unknown>" in text


def test_UntrustedCellsAndErrors() -> None:
    """Escape controls in descriptions, field names and errors before measuring."""

    view = Projection("calendar", {"events": (
        {"date": "2027-01-01", "name": "\x1b[2JТест\r\n"},
        {"date": None, "unit": "\u202eRUB", "a\x07": "x"},
    )})
    text = RenderShell(view)
    assert "\\x1b[2JТест\\r\\n" in text and "\\u202eRUB" in text
    assert "\\x07" in text and "[1]\ndate  <unknown>" in text
    assert RenderOutcome(Outcome("invalid", error="Bad\tinput")) == "invalid  Bad\\tinput\n"
    with pytest.raises(ValueError, match="inconsistent"):
        RenderOutcome(Outcome("ok", error="private details"))
    with pytest.raises(ValueError, match="columns"):
        RenderShell(view, columns=3)
