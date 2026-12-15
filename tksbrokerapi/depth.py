"""Estimate clean consideration from one synchronized order book without I/O.

Use bids to sell a long holding and asks to buy. Only visible lots contribute
to cash. The midpoint comparison explains that cash before charges and accrued
interest. No estimate represents an order, a fill or a tradable balance.
"""

from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, localcontext
from enum import StrEnum
from typing import Literal, cast

from tksbrokerapi.connectors.contract import AccountRef, InstrumentKind, InstrumentRef
from tksbrokerapi.domain.market import Observation
from tksbrokerapi.domain.money import (
    CleanBondValue,
    Money,
    Quotation,
    TickRounding,
    _CurrencyCode,
)
from tksbrokerapi.domain.records import InstrumentTerms

type Side = Literal["buy", "sell"]


def _Count(value: object) -> None:
    """Keep fractional, zero and Boolean quantities out of whole-lot calculations."""

    if type(value) is not int or value <= 0:
        raise ValueError("depth, lot size and lot counts must be positive integers")


def _Time(value: datetime) -> None:
    """Match the UTC convention of normalized market observations."""

    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError("expected an explicit UTC instant")


@dataclass(frozen=True, slots=True)
class BookTerms:
    """Freeze the listing, lot and denomination used when observing a ladder.

    Shares and funds quote cash per unit. Bond quotations are percentages of
    the current outstanding nominal in the same currency as settlement.
    """

    listing: InstrumentTerms[InstrumentRef, Quotation]
    kind: InstrumentKind
    currency: str
    nominal: Money | None = None

    def __post_init__(self) -> None:
        """Reject unknown multipliers and unsupported quotation conventions."""

        if not isinstance(self.listing, InstrumentTerms) or not isinstance(self.listing.instrument, InstrumentRef):
            raise TypeError("expected normalized instrument terms and a stable reference")

        selectors = self.listing.symbol, self.listing.board, self.listing.venue

        if any(value is not None and (not isinstance(value, str) or not value.strip()) for value in selectors):
            raise ValueError("listing selectors must be nonempty text when supplied")

        _Count(self.listing.lot_size)
        object.__setattr__(self, "currency", _CurrencyCode(self.currency))

        if not isinstance(self.kind, InstrumentKind) or self.kind not in (
            InstrumentKind.BOND, InstrumentKind.FUND, InstrumentKind.SHARE,
        ):
            raise ValueError("unsupported instrument kind for spot depth")

        if self.kind == InstrumentKind.BOND:
            if not isinstance(self.nominal, Money) or self.nominal.amount <= 0 or self.nominal.currency != self.currency:
                raise ValueError("bond depth requires positive current nominal in the settlement currency")

        elif self.nominal is not None:
            raise ValueError("only a bond uses a percent-of-par quote")

        tick = self.listing.tick

        if tick is not None and (not isinstance(tick, Quotation) or tick.unit != self.quote_unit or tick.value <= 0):
            raise ValueError("tick must be positive in the native quotation unit")

    @property
    def lot_size(self) -> int:
        """Return the validated unit count even though incomplete catalogue rows can lack it."""

        return cast(int, self.listing.lot_size)

    @property
    def quote_unit(self) -> str:
        """Identify the ladder's native price unit."""

        return "percent" if self.nominal is not None else self.currency

    def CashPrice(self, quote: Quotation) -> Money:
        """Convert one positive native quotation to clean cash for one security."""

        if not isinstance(quote, Quotation) or quote.unit != self.quote_unit or quote.value <= 0:
            raise ValueError("expected a positive quote in the listing's native unit")

        if self.nominal is not None:
            return CleanBondValue(quote, self.nominal)

        return Money(quote.value, self.currency)


@dataclass(frozen=True, slots=True)
class BookLevel:
    """One aggregate price level. Price is per security and quantity is in lots."""

    side: Literal["bid", "ask"]
    price: Quotation
    lots: int

    def __post_init__(self) -> None:
        """Keep nonpositive prices visible for the book quality diagnostic."""

        if self.side not in ("bid", "ask") or not isinstance(self.price, Quotation):
            raise ValueError("expected a bid or ask with an exact quotation")

        _Count(self.lots)


@dataclass(frozen=True, slots=True, kw_only=True)
class OrderBook(Observation[BookLevel]):
    """All levels of one instrument from the same exchange timestamp.

    The inherited observed_at is the receipt time. The separate quoted_at is
    the origin of quote age. An absent exchange time disallows pricing.
    """

    account: AccountRef = field(kw_only=False, repr=False)
    terms: BookTerms
    depth: int
    quoted_at: datetime | None

    def __post_init__(self) -> None:
        """Reject malformed observations before any price or quantity arithmetic."""

        if not isinstance(self.account, AccountRef) or not isinstance(self.terms, BookTerms):
            raise TypeError("expected immutable account and book terms")

        if not isinstance(self.source, str):
            raise TypeError("expected an order book source")

        _Time(self.observed_at)
        Observation.__post_init__(self)
        _Count(self.depth)

        if self.account.provider != self.terms.listing.instrument.provider:
            raise ValueError("order book belongs to a different provider")

        if self.quoted_at is not None:
            _Time(self.quoted_at)

            if self.quoted_at > self.observed_at:
                raise ValueError("exchange quote is newer than its receipt")

        for level in self.rows:
            if not isinstance(level, BookLevel) or level.price.unit != self.terms.quote_unit:
                raise ValueError("order book mixes incompatible quotation units or currencies")

        for side in ("bid", "ask"):
            if sum(level.side == side for level in self.rows) > self.depth:
                raise ValueError("ladder exceeds the requested depth")

    def CheckScope(self, account: AccountRef, terms: BookTerms) -> None:
        """Compare the account, identity, currency and current terms even on replay."""

        if self.account != account or self.terms != terms:
            raise ValueError("order book does not match the account, instrument or current terms")


class DepthStatus(StrEnum):
    """Distinguish a priced subset from evidence that cannot support an estimate."""

    COMPLETE = "complete"
    INSUFFICIENT = "insufficient_depth"
    MISSING = "missing_book"
    MISSING_TIME = "missing_quote_time"
    FUTURE = "future_observation"
    STALE = "stale_book"
    EMPTY = "empty_book"
    ONE_SIDED = "one_sided_book"
    CROSSED = "crossed_book"
    NONPOSITIVE = "nonpositive_price"
    DUPLICATE = "duplicate_price_level"


@dataclass(frozen=True, slots=True, kw_only=True)
class DepthEstimate:
    """An explanation for the covered quantity, with the original market evidence.

    Gross cash is the exact sum of the consumed levels. Weighted price is
    clean cash per security. Spread width is per security in native quotation
    units. All cash impacts refer to the covered quantity only.
    """

    account: AccountRef = field(repr=False)
    terms: BookTerms
    side: Side
    requested_lots: int
    as_of: datetime
    max_age: timedelta
    book: OrderBook | None = field(repr=False)
    quote_age: timedelta | None
    status: DepthStatus
    covered_lots: int | None = None
    consumed: tuple[BookLevel, ...] = ()
    gross_cash: Money | None = None
    weighted_price: Money | None = None
    reference_price: Money | None = None
    spread_width: Quotation | None = None
    spread_pct: Decimal | None = None
    spread_impact: Money | None = None
    depth_slippage: Money | None = None

    @property
    def uncovered_lots(self) -> int | None:
        """Return the unpriced remainder only when visible capacity is known."""

        return None if self.covered_lots is None else self.requested_lots - self.covered_lots

    @property
    def requested_units(self) -> int:
        """Return the requested number of individual securities."""

        return self.requested_lots * self.terms.lot_size

    @property
    def covered_units(self) -> int | None:
        """Return the exact unit denominator of weighted price."""

        return None if self.covered_lots is None else self.covered_lots * self.terms.lot_size

    @property
    def uncovered_units(self) -> int | None:
        """Return the number of unpriced individual securities."""

        return None if self.uncovered_lots is None else self.uncovered_lots * self.terms.lot_size


def _Arithmetic(amounts: tuple[Decimal, ...], units: int) -> Context:
    """Budget all aligned digits, a unit multiplier, carries and a half tick."""

    parts = tuple(amount.as_tuple() for amount in amounts)
    width = max(amount.adjusted() for amount in amounts) - min(int(part.exponent) for part in parts) + 1

    if width > max(len(part.digits) for part in parts) + 1000:
        raise ValueError("price scales are too far apart for exact cash arithmetic")

    precision = width + len(Decimal(units).as_tuple().digits) + 4

    return Context(prec=precision, traps=[Inexact, InvalidOperation, Overflow])


def _Consume(levels: list[BookLevel], lots: int) -> tuple[BookLevel, ...]:
    """Take a price-ordered prefix and at most one partial level."""

    used = []

    for level in levels:
        count = min(level.lots, lots)
        used.append(replace(level, lots=count))
        lots -= count

        if not lots:
            break

    return tuple(used)


def _ValidateSize(side: Side, lots: int) -> None:
    """Require the caller to choose a direction and a positive number of lots."""

    if side not in ("buy", "sell"):
        raise ValueError("expected buy or sell")

    _Count(lots)


def EstimateDepth(
    *,
    account: AccountRef,
    terms: BookTerms,
    side: Side,
    lots: int,
    book: OrderBook | None,
    as_of: datetime,
    max_age: timedelta,
    revision: str | None = None,
) -> DepthEstimate:
    """Value visible bids for a sale or asks for a purchase at an explicit UTC cutoff.

    Scope errors raise. Missing, stale, future or invalid books have a status
    instead of a manufactured price. The maximum quote age is inclusive.
    If supplied, revision requires matching evidence of a shared account state.
    """

    if not isinstance(account, AccountRef) or not isinstance(terms, BookTerms):
        raise TypeError("expected immutable account and book terms")

    if account.provider != terms.listing.instrument.provider:
        raise ValueError("account and instrument providers differ")

    if not isinstance(max_age, timedelta) or max_age < timedelta(0):
        raise ValueError("expected a nonnegative freshness limit")

    if revision is not None and (not isinstance(revision, str) or not revision.strip()):
        raise ValueError("expected a nonempty account revision")

    _ValidateSize(side, lots)
    _Time(as_of)

    if book is not None:
        if not isinstance(book, OrderBook):
            raise TypeError("expected a normalized order book")

        book.CheckScope(account, terms)

        if revision is not None and book.revision != revision:
            raise ValueError("order book does not match the required account revision")

    age = as_of - book.quoted_at if book and book.quoted_at and book.observed_at <= as_of else None

    def Result(status: DepthStatus, covered: int | None = None) -> DepthEstimate:
        """Retain the complete scope and the caller's freshness policy on every path."""

        return DepthEstimate(
            account=account, terms=terms, side=side, requested_lots=lots, book=book,
            as_of=as_of, max_age=max_age, quote_age=age, status=status, covered_lots=covered,
        )

    if book is None:
        return Result(DepthStatus.MISSING)

    if book.observed_at > as_of:
        return Result(DepthStatus.FUTURE)

    if age is None:
        return Result(DepthStatus.MISSING_TIME)

    if age > max_age:
        return Result(DepthStatus.STALE)

    if not book.rows:
        return Result(DepthStatus.EMPTY, 0)

    if any(row.price.value <= 0 for row in book.rows):
        return Result(DepthStatus.NONPOSITIVE)

    if len({(row.side, row.price.value) for row in book.rows}) != len(book.rows):
        return Result(DepthStatus.DUPLICATE)

    bids = sorted((row for row in book.rows if row.side == "bid"), key=lambda row: row.price.value, reverse=True)
    asks = sorted((row for row in book.rows if row.side == "ask"), key=lambda row: row.price.value)

    if not bids or not asks:
        return Result(DepthStatus.ONE_SIDED)

    bid, ask = bids[0].price, asks[0].price

    if bid.value > ask.value:
        return Result(DepthStatus.CROSSED)

    consumed = _Consume(bids if side == "sell" else asks, lots)
    covered = sum(row.lots for row in consumed)
    status = DepthStatus.COMPLETE if covered == lots else DepthStatus.INSUFFICIENT

    return _Price(Result(status, covered), bid, ask, consumed)


def _Price(
    estimate: DepthEstimate, bid: Quotation, ask: Quotation, consumed: tuple[BookLevel, ...],
) -> DepthEstimate:
    """Sum exact consideration before deriving the weighted price and explaining costs."""

    terms = estimate.terms
    units = cast(int, estimate.covered_units)
    cash_bid, cash_ask = terms.CashPrice(bid).amount, terms.CashPrice(ask).amount
    cash_prices = tuple(terms.CashPrice(row.price).amount for row in consumed)

    with localcontext(_Arithmetic((bid.value, ask.value), 1)):
        width = ask.value - bid.value

    with localcontext(_Arithmetic((cash_bid, cash_ask, *cash_prices), units)):
        midpoint = (cash_bid + cash_ask) / 2
        spread = cash_ask - cash_bid
        impact = spread * units / 2
        scaled_width = 100 * spread
        gross = sum(
            (price * row.lots * terms.lot_size for price, row in zip(cash_prices, consumed, strict=True)),
            Decimal(0),
        )
        slippage = cash_bid * units - gross if estimate.side == "sell" else gross - cash_ask * units

    # Allow every terminating average. The number of factors of two in an
    # integer divisor is less than four times its count of decimal digits.
    digits = len(gross.as_tuple().digits) + 4 * len(Decimal(units).as_tuple().digits)
    weighted = Context(prec=max(60, digits)).divide(gross, Decimal(units))
    percentage = Context(prec=60).divide(scaled_width, midpoint)

    return replace(
        estimate,
        consumed=consumed,
        gross_cash=Money(gross, terms.currency),
        weighted_price=Money(weighted, terms.currency),
        reference_price=Money(midpoint, terms.currency),
        spread_width=Quotation(width, terms.quote_unit),
        spread_pct=percentage,
        spread_impact=Money(impact, terms.currency),
        depth_slippage=Money(slippage, terms.currency),
    )


@dataclass(frozen=True, slots=True)
class LimitScenario:
    """Hypothetical clean cash at a user price, independent of observed depth."""

    terms: BookTerms
    side: Side
    assumed_lots: int
    limit_price: Money
    gross_cash: Money


def EstimateLimit(*, terms: BookTerms, side: Side, lots: int, limit_price: Money) -> LimitScenario:
    """Assume the entire size trades at an explicit positive clean cash price.

    Require a known tick and reject off-grid prices without rounding. No
    coverage, timing, commission or trading permission follows from the result.
    """

    if not isinstance(terms, BookTerms):
        raise TypeError("expected normalized book terms")

    _ValidateSize(side, lots)

    if not isinstance(limit_price, Money) or limit_price.currency != terms.currency or limit_price.amount <= 0:
        raise ValueError("expected a positive clean limit in the settlement currency")

    if terms.listing.tick is None:
        raise ValueError("a limit scenario needs a known tick")

    tick = terms.CashPrice(terms.listing.tick)
    quote = Quotation(limit_price.amount, terms.currency)
    quote.RoundToTick(Quotation(tick.amount, tick.currency), rounding=TickRounding.EXACT)
    units = lots * terms.lot_size

    with localcontext(_Arithmetic((limit_price.amount,), units)):
        gross = Money(limit_price.amount * units, terms.currency)

    return LimitScenario(terms, side, lots, limit_price, gross)
