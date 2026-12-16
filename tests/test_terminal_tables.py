"""Exercise terminal display with synthetic broker payloads only."""

from typing import Any

from tksbrokerapi.terminal_tables import RenderTable


def _Wire(units: int, nano: int = 0, currency: str = "rub") -> dict[str, object]:
    """Build a signed wire amount in its native currency."""

    return {"units": str(units), "nano": nano, "currency": currency}


def test_RenderTable() -> None:
    """Preserve native portfolio money, quote precision and selected book identity."""

    source: dict[str, Any] = {
        "portfolio": {
            "totalAmountPortfolio": _Wire(712, 1, "eur"),
            "totalAmountCurrencies": _Wire(2, 20, "eur"),
            "positions": [
                {"instrumentUid": "two", "instrumentType": "bond", "quantity": _Wire(1),
                 "currentPrice": _Wire(780, 1, "usd")},
                {"figi": "CASH", "instrumentType": "currency", "quantity": _Wire(0, -1), "currentPrice": _Wire(1)},
            ],
        },
        "prices": {"two": {"instrumentUid": "two", "price": {"units": "97", "nano": 500000001},
                           "time": "2026-01-02T03:04:05+03:00"}},
        "book": {"instrumentUid": "two", "asks": [{"price": _Wire(98), "quantity": "9"},
                                                   {"price": _Wire(97, 2), "quantity": 1}],
                 "bids": [{"price": _Wire(97, 1), "quantity": "5"}], "orderbookTs": "2026-01-02T00:04:06Z"},
        "symbol": "BOND",
        "symbols": {"AAA": "one", "BOND": "two"},
    }

    for width in (60, 80, 140):
        frames = [RenderTable(view, width, 16, **source) for view in ("overview", "monitor", "depth")]
        assert all(len(line) == width for frame in frames for line in frame)
        overview, monitor, depth = ("\n".join(frame) for frame in frames)
        assert "712.000000001 EUR" in overview and "2.00000002 EUR" in overview
        assert "> BOND" in overview and "780.000000001" in overview and "USD" in overview
        assert "CASH" in overview and "-0.000000001" in overview
        assert "97.500000001" in monitor and "00:04:05" in monitor
        assert "Bid 97.000000001" in monitor and "Ask 97.000000002" in monitor
        assert "0.000000001 points" in depth and "█" in depth and "00:04:06 UTC" in depth
        assert "Enter" in overview and "points" in monitor and depth.startswith("┌") and depth.endswith("┘")
        assert depth.index("98") < depth.index("97.000000002") < depth.index("Spread") < depth.index("Bid")

    # A previous symbol's book cannot decorate the active symbol.
    source["symbol"] = "AAA"
    assert "unavailable" in "\n".join(RenderTable("depth", 60, 10, **source))


def test_ScrollAndSanitize() -> None:
    """Keep the selected row visible and reject controls and foreign observations."""

    symbols = {f"T{i}": str(i) for i in range(20)}
    symbols["bad\x1b[31m"] = "bad"
    source: dict[str, Any] = {
        "portfolio": {}, "prices": {"19": {"instrumentUid": "bad", "price": _Wire(555)}},
        "book": {}, "symbol": "T19", "symbols": symbols,
    }
    small = RenderTable("monitor", 60, 6, **source)
    assert len(small) == 6 and any(line.startswith("> T19") for line in small)
    large = "\n".join(RenderTable("monitor", 70, 30, **source))
    assert "555" not in large and "31m" not in large
    assert not RenderTable("monitor", 60, 0, **source)
