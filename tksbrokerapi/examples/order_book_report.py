"""Read and explain one provider-neutral order book without placing an order."""

from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Literal, cast

from tksbrokerapi.connectors.contract import (
    AccountRef,
    ConnectorSession,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    SessionConfig,
)
from tksbrokerapi.connectors.order_book import (
    READ_ORDER_BOOK,
    BookRequest,
    ReadOrderBook,
)
from tksbrokerapi.depth import (
    BookLevel,
    BookTerms,
    DepthEstimate,
    EstimateDepth,
    OrderBook,
)
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.domain.records import InstrumentTerms
from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Projection, QueryRows, View

type SessionFactory = Callable[[], ConnectorSession]
type Side = Literal["buy", "sell"]


@dataclass(frozen=True, slots=True)
class DepthScenario:
    """Bind one listing, direction, size and explicit freshness cutoff."""

    request: BookRequest
    side: Side
    lots: int
    as_of: datetime
    max_age: timedelta

    def __post_init__(self) -> None:
        """Reject an invalid scenario before opening a connector session."""

        self.Validate()

    def Validate(self) -> None:
        """Recheck every field without connector or clock access."""

        if not isinstance(self.request, BookRequest):
            raise TypeError("expected one normalized order book request")

        BookRequest.__post_init__(self.request)

        EstimateDepth(
            account=AccountRef(
                self.request.terms.listing.instrument.provider,
                Environment.SANDBOX,
                "preflight",
            ),
            terms=self.request.terms,
            side=self.side,
            lots=self.lots,
            book=None,
            as_of=self.as_of,
            max_age=self.max_age,
        )


def QueryDepth(estimate: DepthEstimate) -> Projection:
    """Project exact visible liquidity without implying an order or fill."""

    if not isinstance(estimate, DepthEstimate):
        raise TypeError("expected one normalized depth estimate")

    def Amount(value: Money | None) -> Decimal | None:
        """Keep unavailable money unavailable instead of replacing it with zero."""

        return None if value is None else value.amount

    cash = {
        "gross_cash": Amount(estimate.gross_cash),
        "spread_impact": Amount(estimate.spread_impact),
        "depth_slippage": Amount(estimate.depth_slippage),
    }
    row = {
        "status": estimate.status,
        "side": estimate.side,
        "requested_lots": estimate.requested_lots,
        "covered_lots": estimate.covered_lots,
        "uncovered_lots": estimate.uncovered_lots,
        "requested_units": estimate.requested_units,
        "covered_units": estimate.covered_units,
        "uncovered_units": estimate.uncovered_units,
        **cash,
        "rounded": CurrencyRule(estimate.terms.currency).Results(cash),
        "weighted_price": Amount(estimate.weighted_price),
        "reference_price": Amount(estimate.reference_price),
        "currency": estimate.terms.currency,
        "spread_pct": estimate.spread_pct,
    }

    return QueryRows(
        View.MARKET_DATA,
        (row,),
        lambda value: value,
        context={
            "provider": estimate.account.provider,
            "environment": estimate.account.environment,
            "account": estimate.account.account_id,
            "instrument_namespace": estimate.terms.listing.instrument.primary.namespace,
            "instrument_value": estimate.terms.listing.instrument.primary.value,
            "quoted_at": None if estimate.book is None else estimate.book.quoted_at,
            "observed_at": None if estimate.book is None else estimate.book.observed_at,
            "as_of": estimate.as_of,
        },
    )


def ReadDepthReport(factory: SessionFactory, scenario: DepthScenario) -> Projection:
    """Read one scoped book, close the session and explain the visible depth."""

    if not isinstance(scenario, DepthScenario):
        raise TypeError("expected one validated depth scenario")

    DepthScenario.Validate(scenario)

    with factory() as session:
        book = ReadOrderBook(session, scenario.request)
        account = session.Config.account

    estimate = EstimateDepth(
        account=account,
        terms=scenario.request.terms,
        side=scenario.side,
        lots=scenario.lots,
        book=book,
        as_of=scenario.as_of,
        max_age=scenario.max_age,
    )

    return QueryDepth(estimate)


def RenderDepth(factory: SessionFactory, scenario: DepthScenario, *, format: str = "console") -> str | bytes:
    """Render the same closed-session projection through a canonical adapter."""

    projection = ReadDepthReport(factory, scenario)

    return cast(str | bytes, Renderers(SerializeProjection).Render(projection, format))


def ExampleScenario() -> DepthScenario:
    """Return the bounded share scenario used by the executable documentation."""

    instrument = InstrumentRef("memory", NativeIdentifier("symbol", "DEMO"))
    listing = InstrumentTerms(instrument, "DEMO", "MAIN", "EXAMPLE", 10, Quotation("0.01", "RUB"))
    terms = BookTerms(listing, InstrumentKind.SHARE, "RUB")
    exchange_time = datetime(2026, 12, 15, 18, tzinfo=UTC)

    return DepthScenario(BookRequest(terms, 10), "sell", 4, exchange_time + timedelta(seconds=1), timedelta(seconds=2))


def OpenExampleSession() -> ConnectorSession:
    """Return one in-memory order book with three visible bid lots."""

    scenario = ExampleScenario()
    account = AccountRef("memory", Environment.SANDBOX, "example-account")
    exchange_time = datetime(2026, 12, 15, 18, tzinfo=UTC)
    book = OrderBook(
        account,
        "example.book",
        exchange_time + timedelta(milliseconds=250),
        (
            BookLevel("bid", Quotation(100, "RUB"), 2),
            BookLevel("bid", Quotation(99, "RUB"), 1),
            BookLevel("ask", Quotation(102, "RUB"), 2),
        ),
        terms=scenario.request.terms,
        depth=scenario.request.depth,
        quoted_at=exchange_time,
    )
    config = SessionConfig(account, "memory://order-book")

    return ConnectorSession(config, (READ_ORDER_BOOK.Bind(lambda _: book),))


def Main() -> None:
    """Show a partial visible sale estimate without submitting anything."""

    output = RenderDepth(OpenExampleSession, ExampleScenario())
    assert isinstance(output, str)
    print(output, end="")
