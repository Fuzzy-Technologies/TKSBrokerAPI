"""Reconcile synthetic order books with a separate per-lot calculation, entirely offline."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from random import Random

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.depth import (
    BookLevel,
    BookTerms,
    DepthEstimate,
    DepthStatus,
    EstimateDepth,
    EstimateLimit,
    LimitScenario,
    OrderBook,
)
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.domain.records import InstrumentTerms

_ACCOUNT = AccountRef("memory", Environment.SANDBOX, "fixture")
_INSTRUMENT = InstrumentRef("memory", NativeIdentifier("symbol", "FIXTURE"))
_LISTING = InstrumentTerms(_INSTRUMENT, "FIXTURE", "MAIN", "EXAMPLE", 10, Quotation("0.01", "RUB"))
_TERMS = BookTerms(_LISTING, InstrumentKind.SHARE, "rub")
_EXCHANGE = datetime(2026, 12, 14, 11, 0, tzinfo=UTC)
_RECEIVED = _EXCHANGE + timedelta(milliseconds=450)
_AS_OF = _EXCHANGE + timedelta(seconds=1)


def _Book(
    bids=((99, 1), (100, 2)), asks=((103, 1), (102, 2)), terms=_TERMS,
) -> OrderBook:
    """Supply unsorted arrays with a receipt later than the exchange quote."""

    rows = tuple(
        BookLevel(side, Quotation(price, terms.quote_unit), lots)
        for side, ladder in (("bid", bids), ("ask", asks)) for price, lots in ladder
    )

    return OrderBook(
        _ACCOUNT, "fixture.book", _RECEIVED, rows, revision="a",
        terms=terms, depth=10, quoted_at=_EXCHANGE,
    )


def _Estimate(book: OrderBook | None, **changes) -> DepthEstimate:
    """Evaluate one scoped read with a one-second inclusive freshness policy."""

    request = {
        "account": _ACCOUNT, "terms": _TERMS, "side": "sell", "lots": 3,
        "as_of": _AS_OF, "max_age": timedelta(seconds=1),
    }

    return EstimateDepth(**(request | changes), book=book)


@pytest.mark.parametrize(("side", "gross", "first", "last", "sign"), [
    ("sell", 2990, 100, 99, -1), ("buy", 3070, 102, 103, 1),
])
def test_MidpointReconciliation(side, gross, first, last, sign):
    """Bid proceeds and ask expenditure each include both explanatory impacts once."""

    book = _Book()
    value = _Estimate(book, side=side, revision="a")
    assert value.status == DepthStatus.COMPLETE
    assert (value.requested_lots, value.covered_lots, value.uncovered_lots) == (3, 3, 0)
    assert (value.requested_units, value.covered_units, value.uncovered_units) == (30, 30, 0)
    assert [(row.price.value, row.lots) for row in value.consumed] == [(first, 2), (last, 1)]
    assert value.gross_cash == Money(gross, "RUB"), "Use the correct ladder, lot multiplier and covered size"
    assert value.weighted_price.currency == "RUB"
    assert abs(value.weighted_price.amount - Decimal(gross) / 30) < Decimal("1e-24")
    assert value.reference_price == Money(101, "RUB")
    assert value.spread_width == Quotation(2, "RUB")
    assert round(value.spread_pct, 10) == Decimal("1.9801980198")
    assert value.spread_impact == Money(30, "RUB") and value.depth_slippage == Money(10, "RUB")
    explained = value.reference_price.amount * value.covered_units
    explained += sign * (value.spread_impact.amount + value.depth_slippage.amount)
    assert explained == value.gross_cash.amount, "The spread and depth are already in clean consideration"
    assert value.quote_age == timedelta(seconds=1), "Quote age starts on the exchange, before receipt"
    assert value.book is book and book.rows == _Book().rows, "Reusing the same observation must not consume it"
    assert _Estimate(book, side=side) == value

    with pytest.raises(FrozenInstanceError):
        value.gross_cash = Money(0, "RUB")


def test_PartialLevelAndInsufficientDepth():
    """Never extrapolate a residual lot or charge it spread impact."""

    book = _Book()
    small = _Estimate(book, lots=1)
    assert small.consumed == (BookLevel("bid", Quotation(100, "RUB"), 1),)
    assert small.gross_cash == Money(1000, "RUB") and small.depth_slippage == Money(0, "RUB")
    assert small.spread_impact == Money(10, "RUB")
    large = _Estimate(book, lots=4)
    assert large.status == DepthStatus.INSUFFICIENT
    assert (large.requested_lots, large.covered_lots, large.uncovered_lots) == (4, 3, 1)
    assert (large.requested_units, large.covered_units, large.uncovered_units) == (40, 30, 10)
    assert large.gross_cash == Money(2990, "RUB") and large.spread_impact == Money(30, "RUB")
    assert large.depth_slippage == Money(10, "RUB")
    assert large.weighted_price == _Estimate(book).weighted_price


def test_LockedBookAndFund():
    """Zero quoted width at the top still allows a price change deeper in the ladder."""

    terms = replace(_TERMS, kind=InstrumentKind.FUND)
    value = _Estimate(_Book(asks=((100, 1),), terms=terms), terms=terms)
    assert value.status == DepthStatus.COMPLETE
    assert value.spread_pct == 0 and value.spread_width == Quotation(0, "RUB")
    assert value.spread_impact == Money(0, "RUB") and value.depth_slippage == Money(10, "RUB")


def test_BondCashAndQuotedSpread():
    """A non-default outstanding par changes cash levels and preserves relative width."""

    terms = BookTerms(
        replace(_LISTING, tick=Quotation("0.01", "percent")), InstrumentKind.BOND, "rub", Money(800, "rub"),
    )
    bond = _Estimate(_Book(terms=terms), terms=terms)
    cash = _Estimate(_Book(bids=((800, 2), (792, 1)), asks=((816, 1),)))
    assert bond.reference_price == cash.reference_price == Money(808, "RUB")
    assert bond.gross_cash == cash.gross_cash == Money(23920, "RUB")
    assert bond.spread_width == Quotation(2, "percent") and cash.spread_width == Quotation(16, "RUB")
    assert bond.spread_pct == cash.spread_pct == _Estimate(_Book()).spread_pct
    assert bond.weighted_price == cash.weighted_price
    assert bond.spread_impact == cash.spread_impact == Money(240, "RUB")
    assert bond.depth_slippage == cash.depth_slippage == Money(80, "RUB")
    limit = EstimateLimit(terms=terms, side="sell", lots=3, limit_price=Money("780.08", "RUB"))
    assert limit.gross_cash == Money("23402.40", "RUB")

    with pytest.raises(ValueError, match="tick"):
        EstimateLimit(terms=terms, side="sell", lots=3, limit_price=Money("780.01", "RUB"))


def test_LimitIsAnAssumption():
    """A clean limit prices the requested size without promising any available lots."""

    value = EstimateLimit(terms=_TERMS, side="sell", lots=4, limit_price=Money(101, "RUB"))
    assert isinstance(value, LimitScenario) and not hasattr(value, "covered_lots")
    assert value.assumed_lots == 4 and value.gross_cash == Money(4040, "RUB")
    assert _Estimate(_Book(), lots=4).gross_cash == Money(2990, "RUB")

    for price in (Money(0, "RUB"), Money("1.001", "RUB"), Money(100, "USD"), Quotation(100, "percent")):
        with pytest.raises(ValueError):
            EstimateLimit(terms=_TERMS, side="buy", lots=2, limit_price=price)

    with pytest.raises(ValueError, match="known tick"):
        EstimateLimit(
            terms=replace(_TERMS, listing=replace(_LISTING, tick=None)), side="buy",
            lots=2, limit_price=Money(1, "RUB"),
        )


@pytest.mark.parametrize(("book", "status"), [
    (None, DepthStatus.MISSING),
    (replace(_Book(), quoted_at=None), DepthStatus.MISSING_TIME),
    (replace(_Book(), observed_at=_AS_OF + timedelta(microseconds=1)), DepthStatus.FUTURE),
    (replace(_Book(), quoted_at=_EXCHANGE - timedelta(microseconds=1)), DepthStatus.STALE),
    (_Book((), ()), DepthStatus.EMPTY),
    (_Book(bids=()), DepthStatus.ONE_SIDED),
    (_Book(asks=()), DepthStatus.ONE_SIDED),
    (_Book(asks=((106, 1), (98, 1))), DepthStatus.CROSSED),
    (_Book(bids=((100, 2), (0, 1))), DepthStatus.NONPOSITIVE),
    (_Book(asks=((-1, 1),)), DepthStatus.NONPOSITIVE),
    (_Book(bids=(("100.00", 1), (100, 2))), DepthStatus.DUPLICATE),
])
def test_UnusableEvidence(book, status):
    """Keep distinct reasons and never price an invalid or unsynchronized book."""

    result = _Estimate(book)
    assert result.status == status
    assert result.book is book and result.requested_units == 30
    assert result.gross_cash is result.weighted_price is result.reference_price is None
    assert result.spread_width is result.spread_pct is result.spread_impact is result.depth_slippage is None
    assert result.consumed == ()

    if status == DepthStatus.EMPTY:
        assert result.covered_lots == 0 and result.uncovered_units == 30

    else:
        assert result.covered_lots is result.covered_units is result.uncovered_lots is result.uncovered_units is None

    if status == DepthStatus.STALE:
        assert result.quote_age == timedelta(seconds=1, microseconds=1)


def test_ReplayCannotCrossScopeOrChangeTerms():
    """Reject mixed snapshots and stale lot terms even for a stale or empty book."""

    book = _Book((), ())
    foreign = replace(_INSTRUMENT, primary=NativeIdentifier("symbol", "OTHER"))
    changed = replace(_TERMS, listing=replace(_LISTING, lot_size=5))
    usd = replace(_TERMS, currency="USD", listing=replace(_LISTING, tick=Quotation("0.01", "USD")))

    for changes in (
        {"account": replace(_ACCOUNT, account_id="another")},
        {"account": replace(_ACCOUNT, environment=Environment.LIVE)},
        {"account": replace(_ACCOUNT, provider="other")},
        {"terms": replace(_TERMS, listing=replace(_LISTING, instrument=foreign))},
        {"terms": changed}, {"terms": usd}, {"revision": "b"},
    ):
        with pytest.raises(ValueError):
            _Estimate(book, **changes)

    with pytest.raises(ValueError, match="revision"):
        _Estimate(replace(book, revision=None), revision="a")

    current = _Estimate(_Book(terms=changed), terms=changed)
    assert current.gross_cash == Money(1495, "RUB") and current.covered_units == 15


@pytest.mark.parametrize("quantity", [True, False, None, 2.5, Decimal(1), 0, -2, "2"])
def test_InvalidLotSizes(quantity):
    """Accept only whole positive lot counts, including the current listing multiplier."""

    with pytest.raises(ValueError):
        _Estimate(_Book(), lots=quantity)

    with pytest.raises(ValueError):
        _Book(bids=((100, quantity),))

    with pytest.raises(ValueError):
        replace(_TERMS, listing=replace(_LISTING, lot_size=quantity))


def test_MalformedInput():
    """Fail closed on unknown cash conversions, malformed rows and local timestamps."""

    for changes in (
        {"kind": InstrumentKind.FUTURE}, {"kind": InstrumentKind.OPTION}, {"kind": "share"},
        {"nominal": Money(1000, "RUB")}, {"kind": InstrumentKind.BOND},
        {"kind": InstrumentKind.BOND, "nominal": Money(1000, "USD")},
        {"kind": InstrumentKind.BOND, "nominal": Money(0, "RUB")},
        {"currency": "USD"}, {"listing": replace(_LISTING, tick=Quotation(0, "RUB"))},
    ):
        with pytest.raises(ValueError):
            replace(_TERMS, **changes)

    for changes in (
        {"side": "bid"}, {"as_of": _AS_OF.replace(tzinfo=None)}, {"max_age": timedelta(microseconds=-1)},
        {"max_age": 0.1},
    ):
        with pytest.raises(ValueError):
            _Estimate(_Book(), **changes)

    for changes in (
        {"quoted_at": _AS_OF}, {"quoted_at": _EXCHANGE.replace(tzinfo=None)}, {"depth": 1},
        {"account": replace(_ACCOUNT, provider="another")},
        {"rows": (BookLevel("bid", Quotation(1, "USD"), 1),)},
    ):
        with pytest.raises(ValueError):
            replace(_Book(), **changes)

    with pytest.raises(TypeError):
        replace(_Book(), rows=[])

    with pytest.raises(ValueError):
        BookLevel("buy", Quotation(1, "RUB"), 1)


def test_ExactCashUnderHostileContext():
    """Keep nano increments, half ticks and large lot values independent of caller precision."""

    bid, ask = "9007199254740993.000000001", "9007199254740993.000000002"
    book = _Book(bids=((bid, 3),), asks=((ask, 1),))

    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        value = _Estimate(book)
        assert value.spread_width == Quotation("0.000000001", "RUB")
        assert value.reference_price == Money("9007199254740993.0000000015", "RUB")
        assert value.gross_cash == Money("270215977642229790.000000030", "RUB")
        assert value.spread_impact == Money("0.000000015", "RUB")
        assert value.weighted_price == Money(bid, "RUB") and value.spread_pct > 0
        assert caller.prec == 2 and caller.traps[Inexact]

    with pytest.raises(ValueError, match="scales"):
        _Estimate(_Book(bids=(("1e-999999", 1),)))


def test_WholeLotReference():
    """Expand small ladders and compare exact fractions without the estimator's arithmetic."""

    rng = Random(375)

    for _ in range(60):
        size = rng.randint(1, 50)
        terms = replace(_TERMS, listing=replace(_LISTING, lot_size=size))
        bids = [(100 - i, rng.randint(1, 5)) for i in range(rng.randint(1, 8))]
        asks = [(103 + i, rng.randint(1, 5)) for i in range(rng.randint(1, 8))]
        lots = rng.randint(1, 30)
        book = _Book(reversed(bids), reversed(asks), terms)

        for side, levels, sign in (("sell", bids, -1), ("buy", asks, 1)):
            observed = _Estimate(book, terms=terms, side=side, lots=lots)
            prices = [price for price, quantity in levels for _ in range(quantity)][:lots]
            reference = Fraction(203, 2) * len(prices) * size
            spread = Fraction(3, 2) * len(prices) * size
            slippage = sum(abs(price - prices[0]) for price in prices) * size
            assert observed.covered_lots == len(prices), "Mismatch with the expanded ladder"
            assert observed.gross_cash.amount == sum(prices) * size
            assert observed.spread_impact.amount == spread and observed.depth_slippage.amount == slippage
            assert observed.gross_cash.amount == reference + sign * (spread + slippage)


def test_NormalizedBoundary():
    """Never infer an account or price unit from free text or untyped payloads."""

    with pytest.raises(TypeError):
        replace(_TERMS, listing="FIXTURE")

    with pytest.raises(ValueError):
        replace(_TERMS, listing=replace(_LISTING, board=[]))

    with pytest.raises(ValueError):
        _TERMS.CashPrice(Quotation(100, "USD"))

    with pytest.raises(TypeError):
        replace(_Book(), source=None)

    with pytest.raises(TypeError):
        replace(_Book(), account="fixture")

    with pytest.raises(TypeError):
        _Estimate(_Book(), account="fixture")

    with pytest.raises(ValueError):
        _Estimate(None, revision="")

    with pytest.raises(TypeError):
        _Estimate({"asks": [], "bids": []})

    with pytest.raises(TypeError):
        EstimateLimit(terms=_LISTING, side="sell", lots=1, limit_price=Money(100, "RUB"))


def test_TerminatingWeightedPricePreservesEveryDigit():
    """A representable long decimal price must not inherit the precision of repeating ratios."""

    price = "100." + "123456789" * 10
    result = _Estimate(_Book(bids=((price, 5),)))
    assert result.weighted_price == Money(price, "RUB"), "A constant-price level must average to itself"


def test_OrderCostFromExactLevels():
    """The cost of sweeping the book must include every sub-kopeck price difference."""

    listing = replace(_LISTING, lot_size=1, tick=Quotation("0.001", "RUB"))
    terms = replace(_TERMS, listing=listing)
    asks = (("0.345", 1), ("0.123", 1), ("0.234", 1))
    book = _Book(bids=(("0.001", 1),), asks=asks, terms=terms)
    assert _Estimate(book, side="buy", terms=terms).gross_cash == Money("0.702", "RUB")
    larger = _Book(bids=(("0.001", 1),), asks=(*asks, ("0.004", 1)), terms=terms)
    assert _Estimate(larger, side="buy", terms=terms, lots=4).gross_cash == Money("0.706", "RUB")
