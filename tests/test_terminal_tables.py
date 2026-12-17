"""Exercise terminal display with synthetic broker payloads only."""

from typing import Any

from tksbrokerapi.terminal_catalogue import Activity
from tksbrokerapi.terminal_positions import BREAKDOWNS, Allocation, Positions
from tksbrokerapi.terminal_tables import OrderedRows, RenderTable, _Money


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
    source: dict[str, Any] = {"portfolio": portfolio, "symbols": symbols, "symbol": "AAA", "prices": {}, "book": {},
                                  "instruments": {"s": {"name": "Very long company name " * 10, "figi": "SYNTHETIC"}}}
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
    source: dict[str, Any] = {
        "portfolio": {}, "symbols": {"BOND": "b"}, "symbol": "BOND", "instruments": {"b": instrument},
        "prices": {"b": {"price": {"units": "98", "nano": 0}, "time": "2026-01-01T01:00:00+03:00"}},
        "daily": {"b": {"volume": "0", "closePrice": {"units": "100", "nano": 0}}},
        "book": {"asks": [{"price": _Wire(97, 500000000), "quantity": "3"}]},
    }
    monitor = "\n".join(RenderTable("monitor", 100, 12, local=False, lang="ru", **source))
    assert "BOND*" in monitor and "-2.00%" in monitor and "31.12.25 22:00:00" in monitor
    assert "Лоты" in monitor and " 0 " in monitor
    book = "\n".join(RenderTable("depth", 80, 12, **source))
    assert "11700" in book and "Clean value · RUB" in book and book.count("RUB") == 1
    instrument["instrumentType"] = "futures"  # Points are not a cash price.
    assert "11700" not in "\n".join(RenderTable("depth", 80, 12, **source))


def test_AllocationDimensions() -> None:
    """Reconcile the same source exactly once across six tabs, including cash and missing metadata."""

    def Holding(key: str, kind: str, price: int) -> dict[str, Any]:
        """One unit, already priced in RUB. USD is worth 90 RUB."""

        return {"ticker": key, "instrumentUid": key, "instrumentType": kind,
                "currentPrice": _Wire(price), "quantity": _Wire(1)}

    portfolio = {
        "positions": [Holding("RUB", "currency", 1), Holding("USD", "currency", 90),
                      Holding("AAA", "share", 200), dict(Holding("BBB", "bond", 50), currentNkd=_Wire(5)),
                      Holding("CCC", "etf", 54)],
        "totalAmountPortfolio": _Wire(400, 1), "totalAmountCurrencies": _Wire(91, 1),
        "totalAmountBonds": _Wire(55), "totalAmountShares": _Wire(200), "totalAmountEtf": _Wire(54),
    }
    instruments = {
        "USD": {"countryOfRisk": "US", "nominal": _Wire(1, currency="usd")},
        "AAA": {"companyName": "Fuel", "sector": "energy", "countryOfRisk": "RU"},
        "BBB": {"issuerName": "Fuel", "sector": "Energy", "countryOfRisk": "ru", "name": "Bond 10"},
        "CCC": {"uid": "other", "sector": "energy", "companyName": "Fuel"},  # Foreign metadata must be ignored.
    }
    source: dict[str, Any] = {"portfolio": portfolio, "instruments": instruments, "prices": {}, "book": {}, "symbol": "", "symbols": {}}
    rows = Positions("allocation", portfolio, {}, {}, instruments, False, "")
    for mode in BREAKDOWNS:
        groups = Allocation(portfolio, rows, mode)
        assert sum(groups.values()) == 400_000_000_001
        if mode != "type":
            assert groups["Cash delta"] == 1
        for width, lang in ((80, "en"), (132, "ru")):
            frame = RenderTable("allocation", width, 16, lang=lang, breakdown=mode, **source)
            assert all(len(line) == width for line in frame)
            assert "█" in "".join(frame) and "← →" in frame[-1]
            assert "%" not in next(line for line in frame if ("Доля" if lang == "ru" else "Weight") in line)
    assert Allocation(portfolio, rows, "currency")["USD"] == 90_000_000_000
    assert Allocation(portfolio, rows, "company")["Fuel"] == 255_000_000_000
    assert Allocation(portfolio, rows, "country")["RU"] == 256_000_000_000
    assert Allocation(portfolio, rows, "sector")["Unknown"] == 54_000_000_000
    ru = "\n".join(RenderTable("allocation", 80, 14, breakdown="company", lang="ru", **source))
    assert "Компании и фонды" in ru and "63.75%" in ru and "Нет данных" in ru and "Разница валют" in ru

    # A missing non-cash amount cannot be assigned to the FX difference.
    portfolio["totalAmountShares"] = _Wire(201)
    assert not Allocation(portfolio, rows, "sector")


def test_AllocationScroll() -> None:
    """Retain the scale and signed values on a scrolled tab and preserve long favorite markers."""

    positions = [{"ticker": f"T{index}", "instrumentUid": str(index), "instrumentType": "share",
                  "currentPrice": _Wire(10), "quantity": _Wire(-1 if index == 9 else 1)} for index in range(10)]
    source: dict[str, Any] = {
        "portfolio": {"positions": positions, "totalAmountShares": _Wire(80), "totalAmountPortfolio": _Wire(80)},
        "prices": {}, "book": {}, "symbol": "", "symbols": {"VERYLONGWATCHLISTSYMBOL": "favorite"},
    }
    screen = "\n".join(RenderTable("allocation", 80, 10, offset=100, breakdown="positions", **source))
    assert "T9" in screen and "-12.50%" in screen and "7–10 / 10" in screen
    assert "…*" in "\n".join(RenderTable("monitor", 60, 10, **source))


def test_monitor_venues_and_timestamps() -> None:
    """Keep comments tied to instrument identity and both dates on the right."""

    source: dict[str, Any] = {
        "portfolio": {"positions": [{"instrumentUid": "a", "classCode": "TQBR", "name": "Alpha"}]},
        "prices": {"a": {"price": _Wire(9), "time": "2026-12-01T10:00:00Z"}},
        "instruments": {"a": {"uid": "other", "classCode": "SPEQ"}, "b": {"uid": "b", "classCode": "SPEQ"}},
        "book": {}, "symbol": "AAA", "symbols": {"AAA": "a", "BBB": "b"},
    }
    for language in ("en", "ru"):
        frame = RenderTable("monitor", 160, 9, lang=language, local=False, **source)
        name, comment, day = ("Имя", "Комментарий", "День") if language == "ru" else ("Name", "Comment", "Day")
        assert frame[0].index(name) < frame[0].index(comment) < frame[0].index(day)
        first = next(line for line in frame if "AAA" in line)
        assert first.index("Alpha") < first.index("TQBR") and "SPEQ" not in first
        assert len(first) == 160 and first.endswith("10:00:00")
        assert "SPEQ" in next(line for line in frame if "BBB*" in line)


def test_depth_and_history_alignment() -> None:
    """Anchor amounts at one column and keep the spread adjacent to the inside quotes."""

    for language in ("ru", "en"):
        book = RenderTable(
            "depth", 104, 20, lang=language, portfolio={}, symbols={"AAA": "a"}, symbol="AAA", prices={},
            instruments={"a": {"instrumentType": "share", "lot": 10, "currency": "eur"}},
            book={"asks": [{"price": _Wire(101), "quantity": "750"}],
                  "bids": [{"price": _Wire(100), "quantity": "1"}]},
        )
        ask = next(i for i, line in enumerate(book) if "757500" in line)
        assert book[ask].index("757500") == book[ask + 2].index("1000")
        assert "─" in book[ask + 1] and sum(line.count("EUR") for line in book) == 1
        assert not book[2].strip(" │")
        history = Activity("history", [{"ticker": "AAA", "type": "BUY", "date": "2026-12-01T10:00:00Z",
                                       "payment": _Wire(15)}], 0, 100, 14, language == "ru", False)
        assert history[1].index("Тикер" if language == "ru" else "Ticker") == history[3].index("AAA")
        assert history[1].index("Операция" if language == "ru" else "Operation") == history[3].index("BUY")
        assert history[1].index("Сумма" if language == "ru" else "Payment") == history[3].index("+15 RUB")
        assert not history[2].strip(" │")
    assert _Money(_Wire(0), signed=True) == "0 RUB"
    assert _Money(_Wire(0, 1), signed=True) == "+0.000000001 RUB"
    assert _Money(_Wire(0, -1), signed=True) == "-0.000000001 RUB"
