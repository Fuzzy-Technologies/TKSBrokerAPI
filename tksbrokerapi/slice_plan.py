"""Plan whole-lot children from a single, scoped snapshot without trading or I/O.

Use PlanNext only after the caller has reconciled every prior child. Preview
consumes the same book and resources across all hypothetical children. Neither
function grants permission to trade or assumes that liquidity will replenish.
"""

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, localcontext
from enum import StrEnum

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
    DepthStatus,
    EstimateDepth,
    EstimateLimit,
    OrderBook,
    Side,
)
from tksbrokerapi.domain.money import Money, Quotation, TickRounding, _CurrencyCode
from tksbrokerapi.domain.records import InstrumentTerms


class SplitMode(StrEnum):
    """Choose sizes independently of order lifetime and execution strategy."""

    BALANCED = "BALANCED"
    MAX = "MAX"
    FIXED = "FIXED"


class Pause(StrEnum):
    """Explain the first binding constraint on a requested child."""

    PROOF = "unproven_strict_ceiling"
    EXPIRED = "stale_or_future_capacity"
    COUNT = "child_budget_exhausted"
    PROVIDER = "provider_lot_limit"
    AMOUNT = "settlement_limit"
    CASH = "insufficient_cash"
    STOCK = "insufficient_free_lots"
    MARGIN = "insufficient_collateral"
    DEPTH = "insufficient_visible_depth"
    PRICE = "outside_limit_price"
    SLIPPAGE = "outside_slippage"


def _Lots(value: int, minimum: int = 0) -> None:
    """Reject implicit Boolean and fractional quantities, including in resource limits."""

    if type(value) is not int or value < minimum:
        raise ValueError(f"expected a whole number of at least {minimum}")


def _Cash(value: Money, currency: str) -> Decimal:
    """Require nonnegative exact evidence without implicit currency conversion."""

    if (type(currency) is not str or currency != _CurrencyCode(currency)
            or type(value) is not Money or type(value.currency) is not str or value.currency != currency
            or type(value.amount) is not Decimal or not value.amount.is_finite() or value.amount < 0):
        raise ValueError("expected nonnegative money in the settlement currency")

    return value.amount


def _UTC(value: datetime) -> None:
    """Require a fixed UTC clock for replay without timezone callbacks."""

    if type(value) is not datetime or type(value.tzinfo) is not timezone or value.utcoffset() != timedelta(0):
        raise ValueError("expected UTC datetime")


@dataclass(frozen=True, slots=True, kw_only=True)
class ExecutionPolicy:
    """Apply slippage to each visible fill price and to the order limit itself.

    Count adverse ticks from the initial best ask for buys or best bid for
    sales. Reserve buy limits at the limit price, and value eligible sale
    bids at their observed price to include improvements in the amount cap.
    """

    max_children: int
    quote_max_age: timedelta
    split: bool = False
    mode: SplitMode | None = None
    lots_per_order: int | None = None
    max_order_amount: Money | None = None
    strict_amount: bool = False
    slippage_ticks: int | None = None

    def __post_init__(self) -> None:
        """Distinguish omitted sizing options from contradictory requests."""

        _Lots(self.max_children, 1)

        if type(self.quote_max_age) is not timedelta or self.quote_max_age < timedelta(0):
            raise ValueError("invalid maximum quote age")

        if type(self.split) is not bool or type(self.strict_amount) is not bool:
            raise ValueError("split and strict_amount require Boolean values")

        if self.mode is not None and (not self.split or type(self.mode) is not SplitMode):
            raise ValueError("select a SplitMode only when splitting")

        if self.mode is SplitMode.FIXED and self.lots_per_order is not None:
            _Lots(self.lots_per_order, 1)

        elif self.mode is SplitMode.FIXED or self.lots_per_order is not None:
            raise ValueError("lots_per_order is required exclusively for FIXED")

        if self.slippage_ticks is not None:
            _Lots(self.slippage_ticks)

        if self.max_order_amount is not None:
            if type(self.max_order_amount) is not Money or _Cash(self.max_order_amount, self.max_order_amount.currency) <= 0:
                raise ValueError("expected a positive per-child amount")

        elif self.strict_amount:
            raise ValueError("strict_amount requires a per-child amount")


@dataclass(frozen=True, slots=True, kw_only=True)
class FutureTop:
    """Positive linear futures quoted in points, with one observed level per side.

    Tick cash applies to one contract. Margin applies to one lot at this
    snapshot. Available collateral excludes cash reserved for commission.
    """

    account: AccountRef = field(repr=False)
    listing: InstrumentTerms[InstrumentRef, Quotation]
    quoted_at: datetime
    bid: BookLevel
    ask: BookLevel
    tick_cash: Money
    margin_per_lot: Money
    available_margin: Money


@dataclass(frozen=True, slots=True, kw_only=True)
class SliceEvidence:
    """One side's remaining resources after reservations, valid on [observed_at, expires_at).

    Supply a cash budget including fees for purchases and a free inventory
    count for sales. Linear futures require a separate fee budget on either
    side. A bond needs explicit accrued interest per individual security.
    Limit buys may supply an all-in amount per lot to reconcile against the
    clean price, accrual and proportional commission, never to add again.
    """

    account: AccountRef = field(repr=False)
    instrument: InstrumentRef
    side: Side
    observed_at: datetime
    expires_at: datetime
    broker_lots: int
    fee_per_lot: Money
    market: OrderBook | FutureTop | None
    terms: BookTerms | None = None
    limit: Quotation | None = None
    buy_budget: Money | None = None
    free_lots: int | None = None
    accrued_per_unit: Money | None = None
    inclusive_buy_per_lot: Money | None = None


@dataclass(frozen=True, slots=True)
class ChildEstimate:
    """One indicative child, showing clean consideration, accrued interest and fees separately."""

    lots: int
    clean: Money
    accrued: Money
    settlement: Money
    commission: Money
    collateral: Money | None
    available_lots: int


@dataclass(frozen=True, slots=True)
class SlicePlan:
    """The priced prefix and any pause. An incomplete preview is never a full plan."""

    children: tuple[ChildEstimate, ...]
    remaining_lots: int
    pause: Pause | DepthStatus | None = None
    available_lots: int = 0
    required_lots: int | None = None


def _Text(value: str) -> bool:
    """Compare only native nonblank identifiers, never caller-defined equality."""

    return type(value) is str and bool(value.strip())


def _Account(account: AccountRef) -> None:
    """Validate a retained account before checking it against another scope."""

    if (type(account) is not AccountRef or type(account.environment) is not Environment
            or not _Text(account.provider) or not _Text(account.account_id)):
        raise ValueError("invalid account identity")


def _Instrument(instrument: InstrumentRef) -> None:
    """Check all native identifiers, including aliases, before comparing references."""

    if type(instrument) is not InstrumentRef or not _Text(instrument.provider) or type(instrument.aliases) is not tuple:
        raise ValueError("invalid instrument reference")

    for key in (instrument.primary, *instrument.aliases):
        if type(key) is not NativeIdentifier or not _Text(key.namespace) or not _Text(key.value):
            raise ValueError("invalid native identifier")


def _Tick(listing: InstrumentTerms[InstrumentRef, Quotation]) -> Quotation:
    """Validate the entire listing before any use of its grid or multiplier."""

    if type(listing) is not InstrumentTerms or not _Text(listing.symbol):
        raise ValueError("invalid instrument listing")

    _Instrument(listing.instrument)

    if any(value is not None and not _Text(value) for value in (listing.board, listing.venue)):
        raise ValueError("invalid board or venue")

    if type(listing.lot_size) is not int or listing.lot_size <= 0 or type(listing.tick) is not Quotation:
        raise ValueError("expected positive lot size and explicit tick")

    _Grid(listing.tick, listing.tick)

    return listing.tick


def _Spot(terms: BookTerms | None) -> Quotation:
    """Revalidate both the expected terms and the book's own terms without mutating either."""

    if type(terms) is not BookTerms or type(terms.kind) is not InstrumentKind or type(terms.currency) is not str:
        raise ValueError("invalid spot terms")

    tick = _Tick(terms.listing)

    if terms.nominal is not None:
        _Cash(terms.nominal, terms.currency)

    if terms != BookTerms(terms.listing, terms.kind, terms.currency, terms.nominal):
        raise ValueError("noncanonical spot terms")

    return tick


def _Grid(price: Quotation, tick: Quotation) -> None:
    """Disallow off-grid and nonpositive prices even on market paths."""

    if (type(price) is not Quotation or not _Text(price.unit) or type(price.value) is not Decimal
            or not price.value.is_finite() or price.value <= 0):
        raise ValueError("expected positive quotation")

    price.RoundToTick(tick, rounding=TickRounding.EXACT)


def _Levels(rows: tuple[BookLevel, ...], tick: Quotation) -> None:
    """Validate both sides before sorting or consuming any prefix of a ladder."""

    if type(rows) is not tuple:
        raise ValueError("expected immutable depth")

    for row in rows:
        if type(row) is not BookLevel or type(row.side) is not str or row.side not in ("bid", "ask"):
            raise ValueError("invalid book level")

        _Lots(row.lots, 1)
        _Grid(row.price, tick)


def _Ladder(
    data: SliceEvidence, policy: ExecutionPolicy, remaining: int, as_of: datetime,
) -> tuple[BookLevel, ...] | DepthStatus:
    """Request a synchronized visible prefix, keeping futures outside spot conventions."""

    book = data.market

    if book is None:
        return DepthStatus.MISSING

    if type(book) is FutureTop:
        _UTC(book.quoted_at)
        _Account(book.account)
        tick = _Tick(book.listing)
        _Levels((book.bid, book.ask), tick)

        if data.terms is not None or book.account != data.account or book.listing.instrument != data.instrument:
            raise ValueError("future scope mismatch")

        if book.quoted_at > data.observed_at:
            return DepthStatus.FUTURE

        if as_of - book.quoted_at > policy.quote_max_age:
            return DepthStatus.STALE

        if book.bid.side != "bid" or book.ask.side != "ask":
            raise ValueError("expected both sides of the future")

        if book.bid.price.value > book.ask.price.value:
            return DepthStatus.CROSSED

        return (book.ask if data.side == "buy" else book.bid,)

    if type(book) is not OrderBook or type(data.terms) is not BookTerms:
        raise ValueError("spot scope mismatch")

    _Account(book.account)
    _Spot(data.terms)
    _Levels(book.rows, _Spot(book.terms))
    _UTC(book.observed_at)

    if book.quoted_at is not None:
        _UTC(book.quoted_at)

    if (not _Text(book.source) or (book.revision is not None and not _Text(book.revision))
            or type(book.extensions) is not tuple or any(
                type(pair) is not tuple or len(pair) != 2 or any(type(item) is not str for item in pair)
                for pair in book.extensions
            )):
        raise ValueError("invalid market provenance")

    book.__post_init__()

    if data.terms.listing.instrument != data.instrument:
        raise ValueError("instrument scope mismatch")

    if book.observed_at > data.observed_at:
        return DepthStatus.FUTURE

    estimate = EstimateDepth(
        account=data.account, terms=data.terms, side=data.side, lots=remaining,
        book=book, as_of=as_of, max_age=policy.quote_max_age,
    )

    if estimate.status not in (DepthStatus.COMPLETE, DepthStatus.INSUFFICIENT):
        return estimate.status

    return estimate.consumed


@dataclass(frozen=True, slots=True)
class _Level:
    """Clean value per lot and the exclusive cumulative depth at that price."""

    end: int
    clean: Decimal


def _Prices(
    data: SliceEvidence, policy: ExecutionPolicy, rows: tuple[BookLevel, ...],
) -> tuple[list[_Level], Pause]:
    """Apply price fences in native units and return cumulative lots with exact cash values."""

    future = data.market if isinstance(data.market, FutureTop) else None
    terms = data.terms
    currency = data.fee_per_lot.currency

    if future is not None:
        listing = future.listing

        if _Cash(future.tick_cash, currency) <= 0 or not listing.tick or listing.tick.unit != "points":
            raise ValueError("expected positive cash per futures tick in points")

    elif terms is not None:
        listing = terms.listing

        if terms.currency != currency:
            raise ValueError("unexpected settlement currency")

    else:
        raise ValueError("instrument terms required")

    tick, units = listing.tick, listing.lot_size

    if type(tick) is not Quotation or tick.value <= 0 or type(units) is not int or units <= 0:
        raise ValueError("expected positive tick and lot size")

    if data.limit is not None:
        _Grid(data.limit, tick)

        if terms is not None:
            EstimateLimit(terms=terms, side=data.side, lots=1, limit_price=terms.CashPrice(data.limit))

    levels: list[_Level] = []
    end = 0
    direction = 1 if data.side == "buy" else -1

    if (data.limit is not None and policy.slippage_ticks is not None
            and direction * (data.limit.value - rows[0].price.value) > policy.slippage_ticks * tick.value):
        return levels, Pause.SLIPPAGE

    for row in rows:
        if data.limit is not None and direction * (row.price.value - data.limit.value) > 0:
            return levels, Pause.PRICE

        adverse = direction * (row.price.value - rows[0].price.value)

        if policy.slippage_ticks is not None and adverse > policy.slippage_ticks * tick.value:
            return levels, Pause.SLIPPAGE

        # A buy limit must reserve the full possible debit even on a better ask.
        price = data.limit if data.limit is not None and data.side == "buy" else row.price

        if future is not None:
            clean = price.value // tick.value * future.tick_cash.amount * units

        elif terms is not None:
            clean = terms.CashPrice(price).amount * units

        else:
            raise ValueError("missing pricing convention")

        end += row.lots
        levels.append(_Level(end, clean))

    return levels, Pause.DEPTH


def _Fit(available: Decimal, unit: Decimal, count: int) -> int:
    """Clamp before division so that even a large surplus needs no huge quotient."""

    return count if unit * count <= available else int(available // unit)


def _Capacity(
    levels: list[_Level], start: int, offset: int, limit: int, reason: Pause, *,
    accrued: Decimal, fee: Decimal, ceiling: Decimal | None, budget: Decimal | None, future: bool,
) -> tuple[int, Pause]:
    """Take a monotone prefix. Settlement limits reset per child, cash does not."""

    filled = 0

    for index in range(start, len(levels)):
        level = levels[index]
        quantity = min(level.end - offset - filled, limit - filled)
        settlement = level.clean + accrued
        debit = fee if future else settlement + fee
        count = quantity

        if ceiling is not None:
            count = _Fit(ceiling, settlement, count)

            if count < quantity:
                reason = Pause.AMOUNT

            ceiling -= settlement * count

        if budget is not None:
            affordable = _Fit(budget, debit, count)

            if affordable < count:
                return filled + affordable, Pause.CASH

            budget -= debit * count

        filled += count

        if count < quantity or filled == limit:
            break

    return filled, reason


def _Size(remaining: int, capacity: int, policy: ExecutionPolicy) -> int:
    """Use only the confirmed remainder and the current whole-lot capacity."""

    if not policy.split:
        return remaining

    if policy.lots_per_order is not None:
        return min(remaining, policy.lots_per_order)

    if not capacity or policy.mode is SplitMode.MAX:
        return capacity

    children = (remaining + capacity - 1) // capacity
    base, extra = divmod(remaining, children)

    return base + int(extra > 0)


def _Plan(
    remaining: int, data: SliceEvidence, policy: ExecutionPolicy, as_of: datetime, children_used: int, single: bool,
) -> SlicePlan:
    """Consume visible lots and remaining resources exactly once per projected child."""

    _Lots(remaining, 1)
    _Lots(children_used)
    _UTC(as_of)

    if type(data) is not SliceEvidence or type(policy) is not ExecutionPolicy:
        raise TypeError("expected slice evidence and execution policy")

    policy.__post_init__()
    _UTC(data.observed_at)
    _UTC(data.expires_at)
    _Lots(data.broker_lots)

    if type(data.side) is not str or data.side not in ("buy", "sell"):
        raise ValueError("side must be buy or sell")

    _Account(data.account)
    _Instrument(data.instrument)

    if data.account.provider != data.instrument.provider:
        raise ValueError("invalid provider scope")

    if not data.observed_at <= as_of < data.expires_at:
        return SlicePlan((), remaining, Pause.EXPIRED)

    if policy.strict_amount:
        # A visible book or a limit scenario cannot certify a connector guarantee.
        return SlicePlan((), remaining, Pause.PROOF)

    children: list[ChildEstimate] = []
    slots = policy.max_children - children_used

    if slots <= 0 or (not policy.split and children_used):
        return SlicePlan((), remaining, Pause.COUNT)

    rows = _Ladder(data, policy, remaining, as_of)

    if isinstance(rows, DepthStatus):
        return SlicePlan((), remaining, rows)

    if type(data.fee_per_lot) is not Money:
        raise ValueError("supply the explicit commission per lot")

    currency = data.fee_per_lot.currency
    fee = _Cash(data.fee_per_lot, currency)
    ceiling = None if policy.max_order_amount is None else _Cash(policy.max_order_amount, currency)
    budget = None if data.buy_budget is None else _Cash(data.buy_budget, currency)
    future = data.market if isinstance(data.market, FutureTop) else None
    margin = Decimal(0)
    margin_lots = remaining

    if (data.side == "buy" or future is not None) != (budget is not None):
        raise ValueError("supply a cash budget for spot buys and futures fees only")

    if (data.side == "sell") != (data.free_lots is not None):
        raise ValueError("supply free inventory on sales only")

    if data.free_lots is not None:
        _Lots(data.free_lots)

    if future is not None:
        margin = _Cash(future.margin_per_lot, currency)

        if margin <= 0:
            raise ValueError("expected positive margin per lot")

        margin_lots = _Fit(_Cash(future.available_margin, currency), margin, remaining)

    accrued = Decimal(0)

    if data.terms is not None and data.terms.kind is InstrumentKind.BOND:
        if data.accrued_per_unit is None:
            raise ValueError("missing accrued interest")

        accrued = _Cash(data.accrued_per_unit, currency) * data.terms.lot_size

    elif data.accrued_per_unit is not None:
        raise ValueError("only a bond uses accrued interest")

    levels, fence = _Prices(data, policy, rows)

    if not levels:
        return SlicePlan((), remaining, fence, 0, _Size(remaining, 0, policy) or None)

    if data.inclusive_buy_per_lot is not None and (
        future is not None or data.side != "buy" or data.limit is None
        or _Cash(data.inclusive_buy_per_lot, currency) != levels[0].clean + accrued + fee
    ):
        raise ValueError("inclusive amount must reconcile to a spot buy limit plus accrual and fees")

    index = offset = 0

    while remaining:
        if len(children) >= slots:
            return SlicePlan(tuple(children), remaining, Pause.COUNT)

        cap, reason = min(
            (data.broker_lots, Pause.PROVIDER),
            (levels[-1].end - offset, fence),
            ((data.free_lots - offset) if data.free_lots is not None else remaining, Pause.STOCK),
            (margin_lots - offset, Pause.MARGIN),
            key=lambda item: item[0],
        )
        available, reason = _Capacity(
            levels, index, offset, min(cap, remaining), reason, accrued=accrued, fee=fee,
            ceiling=ceiling, budget=budget, future=future is not None,
        )
        size = _Size(remaining, available, policy)

        if not available or size > available:
            return SlicePlan(tuple(children), remaining, reason, available, size or None)

        clean = Decimal(0)
        end = offset + size

        while offset < end:
            level = levels[index]
            used = min(end, level.end) - offset
            clean += level.clean * used
            offset += used

            if offset == level.end:
                index += 1

        settlement = clean + accrued * size
        commission = fee * size

        if budget is not None:
            budget -= commission if future is not None else settlement + commission

        children.append(ChildEstimate(
            size, Money(clean, currency), Money(accrued * size, currency), Money(settlement, currency),
            Money(commission, currency), Money(margin * size, currency) if future is not None else None, available,
        ))
        remaining -= size

        if single:
            break

    return SlicePlan(tuple(children), remaining)


def PlanNext(
    *, remaining_lots: int, evidence: SliceEvidence, policy: ExecutionPolicy, as_of: datetime, children_used: int = 0,
) -> SlicePlan:
    """Price at most one child after terminal reconciliation. Leave later lots unplanned."""

    with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
        return _Plan(remaining_lots, evidence, policy, as_of, children_used, True)


def Preview(
    *, remaining_lots: int, evidence: SliceEvidence, policy: ExecutionPolicy, as_of: datetime, children_used: int = 0,
) -> SlicePlan:
    """Forecast the feasible prefix without replenishment, writes or a hidden change of sizing mode."""

    with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
        return _Plan(remaining_lots, evidence, policy, as_of, children_used, False)
