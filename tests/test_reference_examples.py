"""Exercise the provider-neutral 2.x reference examples without network access."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any, cast

import pytest

from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    AccountRef,
    ConnectorSession,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
    SessionConfig,
)
from tksbrokerapi.depth import BookLevel, OrderBook
from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.domain.rounding import POLICY_VERSION
from tksbrokerapi.examples import order_book_report, portfolio_report
from tksbrokerapi.presentation.serialization import DeserializeProjection


def test_PortfolioReportKeepsPerItemFailuresAndClosesSession() -> None:
    """Retain invalid, missing and ambiguous items without another connector read."""

    account = AccountRef("memory", Environment.SANDBOX, "scope-A")
    shared = NativeIdentifier("ticker", "DUP")
    positions = (
        PortfolioPosition(
            InstrumentRef("memory", NativeIdentifier("uid", "A"), (NativeIdentifier("ticker", "ONE"), shared)),
            InstrumentKind.SHARE, Decimal("12.5"), None,
        ),
        PortfolioPosition(
            InstrumentRef("memory", NativeIdentifier("uid", "B"), (shared,)),
            InstrumentKind.FUND, Decimal(2), Decimal(1),
        ),
    )
    snapshot = PortfolioSnapshot(account, datetime(2026, 12, 15, 18, tzinfo=UTC), positions)
    reads = []
    closes = []

    def Read(_: None) -> PortfolioSnapshot:
        """Record the only provider-neutral read made by the example."""

        reads.append(READ_PORTFOLIO.name)
        return snapshot

    def Open() -> ConnectorSession:
        """Create a fresh scoped session with observable cleanup."""

        config = SessionConfig(account, "memory://portfolio")
        return ConnectorSession(config, (READ_PORTFOLIO.Bind(Read),), close=lambda: closes.append("closed"))

    text = portfolio_report.RenderPortfolio(
        Open,
        ("ticker:ONE", "ticker:MISSING", "ticker:DUP", "ticker", 7),
        format="json",
    )
    data = cast(dict[str, Any], DeserializeProjection(cast(str, text))["data"])
    rows = data["rows"]

    assert [row["status"] for row in rows] == [
        "observed", "unavailable", "ambiguous", "invalid", "invalid",
    ]
    assert rows[0]["units"] == Decimal("12.5") and rows[0]["lots"] is None
    assert rows[1]["reason"] == "not observed"
    assert rows[2]["reason"] == "identity matches several positions"
    assert rows[3]["reason"] == rows[4]["reason"] == "use NativeIdentifier or namespace:value"
    assert reads == [READ_PORTFOLIO.name] and closes == ["closed"]


def test_PortfolioReportRunsAsOfflineDocumentation(capsys: pytest.CaptureFixture[str]) -> None:
    """Run the shipped entry point with only its bounded in-memory connector."""

    portfolio_report.Main()
    output = capsys.readouterr().out

    assert output.startswith("portfolio\n")
    assert "ticker:DEMO" in output and "observed" in output
    assert "ticker:MISSING" in output and "unavailable" in output


def test_PortfolioReportRejectsMutableRequestCollection() -> None:
    """Reject mutable selection before opening a connector session."""

    session = portfolio_report.OpenExampleSession()
    snapshot = session.Invoke(READ_PORTFOLIO, None)
    session.Close()

    try:
        portfolio_report.QuerySelectedPortfolio(snapshot, ["ticker:DEMO"])

    except TypeError as error:
        assert "immutable tuple" in str(error)

    else:
        raise AssertionError("A mutable requested-instrument collection was accepted")

    opened = []

    def Open() -> ConnectorSession:
        opened.append("opened")
        return portfolio_report.OpenExampleSession()

    with pytest.raises(TypeError, match="immutable tuple"):
        portfolio_report.ReadPortfolioReport(Open, cast(Any, ["ticker:DEMO"]))

    assert opened == []


def test_PortfolioReportIndexesNativeIdentityStructurally() -> None:
    """Address colons in either component without flattening the identity."""

    account = AccountRef("memory", Environment.SANDBOX, "scope-colon")
    first = PortfolioPosition(
        InstrumentRef("memory", NativeIdentifier("ticker", "A:B")),
        InstrumentKind.SHARE,
        Decimal(1),
    )
    second = PortfolioPosition(
        InstrumentRef("memory", NativeIdentifier("ticker:A", "B")),
        InstrumentKind.FUND,
        Decimal(2),
    )
    snapshot = PortfolioSnapshot(account, datetime(2026, 12, 15, 18, tzinfo=UTC), (first, second))
    rows = portfolio_report.QuerySelectedPortfolio(
        snapshot,
        (NativeIdentifier("ticker", "A:B"), NativeIdentifier("ticker:A", "B"), "ticker:A:B"),
    ).data["rows"]

    assert [row["status"] for row in rows] == ["observed", "observed", "observed"]
    assert [row["kind"] for row in rows] == ["share", "fund", "share"]
    assert [(row["requested_namespace"], row["requested_value"]) for row in rows] == [
        ("ticker", "A:B"),
        ("ticker:A", "B"),
        ("ticker", "A:B"),
    ]
    assert [(row["primary_namespace"], row["primary_value"]) for row in rows] == [
        ("ticker", "A:B"),
        ("ticker:A", "B"),
        ("ticker", "A:B"),
    ]
    assert all("primary" not in row for row in rows)


def test_PortfolioReportPreservesWhitespaceInNativeIdentity() -> None:
    """Match provider-owned whitespace exactly instead of trimming it."""

    account = AccountRef("memory", Environment.SANDBOX, "scope-space")
    position = PortfolioPosition(
        InstrumentRef("memory", NativeIdentifier("ticker", " DEMO ")),
        InstrumentKind.SHARE,
        Decimal(1),
    )
    snapshot = PortfolioSnapshot(account, datetime(2026, 12, 15, 18, tzinfo=UTC), (position,))
    rows = portfolio_report.QuerySelectedPortfolio(snapshot, ("ticker: DEMO ", "ticker:DEMO")).data["rows"]

    assert rows[0]["status"] == "observed"
    assert rows[1]["status"] == "unavailable"


def test_DepthReportKeepsInsufficientLiquidityAndClosesSession() -> None:
    """Explain only visible lots and never imply coverage of the remainder."""

    scenario = order_book_report.ExampleScenario()
    opened = []
    closed = []
    source = order_book_report.OpenExampleSession()
    book = source.Invoke(order_book_report.READ_ORDER_BOOK, scenario.request)
    source.Close()

    def Open() -> ConnectorSession:
        """Return the same immutable evidence with observable lifecycle calls."""

        opened.append("opened")
        config = SessionConfig(book.account, "memory://recorded-book")

        return ConnectorSession(
            config,
            (order_book_report.READ_ORDER_BOOK.Bind(lambda _: book),),
            close=lambda: closed.append("closed"),
        )

    text = order_book_report.RenderDepth(Open, scenario, format="json")
    data = cast(dict[str, Any], DeserializeProjection(cast(str, text))["data"])
    row = data["rows"][0]

    assert data["context"]["instrument_namespace"] == "symbol"
    assert data["context"]["instrument_value"] == "DEMO"
    assert "instrument" not in data["context"]
    assert row["status"] == "insufficient_depth"
    assert (row["requested_lots"], row["covered_lots"], row["uncovered_lots"]) == (4, 3, 1)
    assert row["gross_cash"] == Decimal(2990)
    assert row["weighted_price"] == Decimal("99.6666666666666666666666666666666666666666666666666666666667")
    assert opened == ["opened"] and closed == ["closed"]


@pytest.mark.parametrize(("currency", "lots", "exact", "display"), [
    ("RUB", 3, "0.702", "0.70"),
    ("RUB", 4, "0.706", "0.71"),
    ("JPY", 4, "0.706", "1"),
    ("KWD", 4, "0.706", "0.706"),
    ("ZZZ", 4, "0.706", None),
])
def test_DepthReportRoundsOnlyFinalCash(currency: str, lots: int, exact: str, display: str | None) -> None:
    """Replay exact cash and currency-specific display values after consuming three or four levels."""

    sample = order_book_report.ExampleScenario()
    listing = replace(sample.request.terms.listing, lot_size=1, tick=Quotation("0.001", currency))
    terms = replace(sample.request.terms, listing=listing, currency=currency)
    scenario = replace(sample, request=replace(sample.request, terms=terms), lots=lots)
    account = AccountRef("memory", Environment.SANDBOX, "rounding")
    bids = tuple(BookLevel("bid", Quotation(value, currency), 1) for value in ("0.345", "0.234", "0.123", "0.004"))
    book = OrderBook(
        account, "fixture.book", scenario.as_of, (*bids, BookLevel("ask", Quotation("0.347", currency), 1)),
        terms=terms, depth=scenario.request.depth, quoted_at=scenario.as_of,
    )

    def Open() -> ConnectorSession:
        """Supply the four levels as a single offline observation."""

        return ConnectorSession(
            SessionConfig(account, "memory://rounding"),
            (order_book_report.READ_ORDER_BOOK.Bind(lambda _: book),),
        )

    with localcontext(prec=2):
        text = order_book_report.RenderDepth(Open, scenario, format="json")

    row = DeserializeProjection(cast(str, text))["data"]["rows"][0]
    assert row["gross_cash"] == Decimal(exact)
    assert row["weighted_price"] == Decimal(exact) / lots and row["reference_price"] == Decimal("0.346")
    assert row["spread_impact"] == Decimal("0.001") * lots
    assert row["depth_slippage"] == Decimal("0.345") * lots - Decimal(exact)
    rule, values = row["rounded"]["rule"], row["rounded"]["values"]
    assert rule["version"] == POLICY_VERSION and rule["currency"] == currency
    assert set(values) == {"gross_cash", "spread_impact", "depth_slippage"}

    if display is None:
        assert rule["status"] == "unknown_minor_unit" and all(value is None for value in values.values())

    else:
        assert rule["status"] == "known" and str(values["gross_cash"]) == display


def test_DepthReportWithholdsPricesForStaleBook() -> None:
    """Retain a stale diagnostic without publishing a usable price."""

    scenario = order_book_report.ExampleScenario()
    stale = order_book_report.DepthScenario(
        scenario.request,
        scenario.side,
        scenario.lots,
        scenario.as_of,
        timedelta(microseconds=999_999),
    )
    text = order_book_report.RenderDepth(order_book_report.OpenExampleSession, stale, format="json")
    row = DeserializeProjection(cast(str, text))["data"]["rows"][0]

    assert row["status"] == "stale_book"
    assert row["covered_lots"] is None
    assert row["gross_cash"] is row["weighted_price"] is row["spread_pct"] is None
    assert all(value is None for value in row["rounded"]["values"].values())


def test_DepthScenarioRejectsInvalidInputBeforeOpeningSession() -> None:
    """Validate size and direction without touching a connector factory."""

    template = order_book_report.ExampleScenario()
    opened = []

    def Open() -> ConnectorSession:
        """Make any accidental connector access observable."""

        opened.append("opened")
        return order_book_report.OpenExampleSession()

    with pytest.raises(ValueError, match="positive"):
        invalid = order_book_report.DepthScenario(
            template.request,
            template.side,
            0,
            template.as_of,
            template.max_age,
        )
        order_book_report.ReadDepthReport(Open, invalid)

    assert opened == []


def test_DepthReportRevalidatesForgedScenarioBeforeOpeningSession() -> None:
    """A forged dataclass shell cannot move invalid input past preflight."""

    scenario = order_book_report.ExampleScenario()
    object.__setattr__(scenario, "lots", 0)
    opened = []

    def Open() -> ConnectorSession:
        """Make an invalid scenario's attempted read observable."""

        opened.append("opened")
        return order_book_report.OpenExampleSession()

    with pytest.raises(ValueError, match="positive"):
        order_book_report.ReadDepthReport(Open, scenario)

    assert opened == []

    scenario = order_book_report.ExampleScenario()
    object.__setattr__(scenario.request, "depth", 0)

    with pytest.raises(ValueError, match="positive depth"):
        order_book_report.ReadDepthReport(Open, scenario)

    assert opened == []


def test_DepthReportClosesSessionOnScopeMismatch() -> None:
    """Close connector resources when foreign evidence fails scope validation."""

    scenario = order_book_report.ExampleScenario()
    closed = []
    account = AccountRef("memory", Environment.SANDBOX, "foreign")
    source = order_book_report.OpenExampleSession()
    book = source.Invoke(order_book_report.READ_ORDER_BOOK, scenario.request)
    source.Close()
    foreign = replace(book, account=account)

    def Open() -> ConnectorSession:
        """Bind foreign evidence to the requested local session."""

        config = SessionConfig(AccountRef("memory", Environment.SANDBOX, "local"), "memory://mismatch")
        return ConnectorSession(
            config,
            (order_book_report.READ_ORDER_BOOK.Bind(lambda _: foreign),),
            close=lambda: closed.append("closed"),
        )

    with pytest.raises(ValueError, match="account"):
        order_book_report.ReadDepthReport(Open, scenario)

    assert closed == ["closed"]


def test_DepthReportRunsAsOfflineDocumentation(capsys: pytest.CaptureFixture[str]) -> None:
    """Run the shipped entry point with only its bounded in-memory book."""

    order_book_report.Main()
    output = capsys.readouterr().out

    assert output.startswith("market_data\n")
    assert "insufficient_depth" in output and "2990" in output
