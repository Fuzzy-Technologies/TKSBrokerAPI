"""Exercise terminal display with synthetic broker payloads only."""

from typing import Any

from tksbrokerapi.terminal_tables import OrderedRows, RenderTable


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
        frames = [RenderTable(view, width, 16, local=False, **source) for view in ("overview", "monitor", "depth")]
        assert all(len(line) == width for frame in frames for line in frame)
        overview, monitor, depth = ("\n".join(frame) for frame in frames)
        assert "712.000000001 EUR" in overview and "2.00000002 EUR" in overview
        assert "> BOND" in overview and "780.000000001" in overview and "USD" in overview
        assert "CASH" in overview and "-0.000000001" in overview
        assert "97.500000001" in monitor and "00:04:05" in monitor
        assert "Bid" not in monitor and "Ask" not in monitor  # Only the depth panel owns the book.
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


def test_PortfolioAndAllocation() -> None:
    """Keep broker P/L, cost and allocation currencies separate without duplicating cash."""

    positions = [
        {"instrumentUid": "u", "ticker": "USD", "instrumentType": "currency", "quantity": _Wire(2),
         "currentPrice": _Wire(90)},
        {"instrumentUid": "s", "ticker": "AAA", "instrumentType": "share", "quantity": _Wire(2),
         "currentPrice": _Wire(12, currency="usd"), "averagePositionPrice": _Wire(10, currency="usd"),
         "expectedYield": {"units": "4", "nano": 0}},
        {"instrumentUid": "b", "ticker": "BBB", "instrumentType": "bond", "quantity": _Wire(1),
         "currentPrice": _Wire(150), "currentNkd": _Wire(10), "averagePositionPrice": _Wire(200), "expectedYield": _Wire(-50)},
    ]
    portfolio = {"positions": positions, "totalAmountPortfolio": _Wire(2500), "totalAmountCurrencies": _Wire(180),
                 "totalAmountShares": _Wire(2160), "totalAmountBonds": _Wire(160)}
    symbols = {"BBB": "b", "AAA": "s"}
    source: dict[str, Any] = dict(portfolio=portfolio, symbols=symbols, symbol="AAA", prices={}, book={},
                                  instruments={"s": {"name": "Very long company name " * 10, "figi": "SYNTHETIC"}})
    overview = "\n".join(RenderTable("overview", 120, 16, grouped=True, figi=True, **source))
    assert "+4 " in overview and "+20.00%" in overview and "-25.00%" in overview
    assert "SYNTHETIC" in overview and "company" in overview and "…" in overview
    assert OrderedRows("overview", portfolio=portfolio, symbols=symbols, sort="-pct") == (("AAA", "s"), ("BBB", "b"))

    for mode, expected in (("type", "86.40%"), ("currency", "93.60%"), ("positions", "6.40%")):
        assert expected in "\n".join(RenderTable("allocation", 88, 14, breakdown=mode, **source))
    positions[2].pop("currentNkd")  # Missing ACI cannot be treated as zero.
    positions[1]["averagePositionPrice"] = _Wire(10)  # RUB cost and USD P/L are not comparable.
    assert "unavailable" in "\n".join(RenderTable("allocation", 88, 14, breakdown="currency", **source))
    assert "+20.00%" not in "\n".join(RenderTable("overview", 120, 12, **source))


def test_QuotesAndDepth() -> None:
    """Check favorite marks, a UTC year boundary, a zero volume and the bond lot multiplier."""

    instrument = {"instrumentType": "bond", "lot": 5, "currency": "rub", "nominal": _Wire(800)}
    source: dict[str, Any] = dict(
        portfolio={}, symbols={"BOND": "b"}, symbol="BOND", instruments={"b": instrument},
        prices={"b": {"price": {"units": "98", "nano": 0}, "time": "2026-01-01T01:00:00+03:00"}},
        daily={"b": {"volume": "0", "closePrice": {"units": "100", "nano": 0}}},
        book={"asks": [{"price": _Wire(97, 500000000), "quantity": "3"}]},
    )
    monitor = "\n".join(RenderTable("monitor", 100, 12, local=False, lang="ru", **source))
    assert "BOND*" in monitor and "-2.00%" in monitor and "31.12.25 22:00:00" in monitor
    assert "Лоты" in monitor and " 0 " in monitor
    assert "11700 RUB" in "\n".join(RenderTable("depth", 80, 12, **source))
    instrument["instrumentType"] = "futures"  # Points are not a cash price.
    assert "11700 RUB" not in "\n".join(RenderTable("depth", 80, 12, **source))
