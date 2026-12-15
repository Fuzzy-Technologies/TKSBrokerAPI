"""Reconcile point-quoted futures from a single opening cohort without reading an account."""

from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, localcontext
from enum import IntEnum, StrEnum

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import (
    FxRate,
    Money,
    OrderCharges,
    Quotation,
    TickRounding,
)
from tksbrokerapi.exit_profit import BrokerMark, ExitReason, ExitStatus
from tksbrokerapi.ledger import LEDGER_PRECISION, MeasurePerformance, Performance


class FuturesSide(IntEnum):
    """Exposure sign for a positive contract count."""

    LONG = 1
    SHORT = -1


class SettlementReason(StrEnum):
    """Missing or incompatible evidence specific to settlement accounting."""

    INCOMPLETE_HISTORY = "incomplete_history"
    MISSING_EXPIRY = "missing_expiry"
    MISSING_TERMINAL = "missing_terminal"
    MISSING_TICK_VALUE = "missing_tick_value"
    QUOTE_UNIT = "incompatible_quote_unit"
    CURRENCY = "incompatible_currency"
    MISSING_MARGIN = "missing_posted_margin"
    MISSING_FEES = "missing_fees"
    MISSING_BASIS = "missing_return_basis"


@dataclass(frozen=True, slots=True)
class FuturesBasis:
    """Capital selected only as a return denominator, with FX as of its observation."""

    instrument_id: str
    at: datetime
    source: str
    cash: Money
    fx: FxRate | None = None


@dataclass(frozen=True, slots=True)
class FuturesFee:
    """One uniquely identified order's attributable costs at the supplied time."""

    instrument_id: str
    at: datetime
    source: str
    charges: OrderCharges
    fx: FxRate | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FuturesPosition:
    """One initial fill cohort. The caller attests complete coverage of all term changes."""

    instrument_id: str
    kind: InstrumentKind
    source: str
    opened_at: datetime
    as_of: datetime
    expiry: datetime | None
    side: FuturesSide
    contracts: int
    entry: Quotation
    currency: str
    history_complete: bool
    fees: tuple[FuturesFee, ...] | None = None


@dataclass(frozen=True, slots=True)
class MarginPosting:
    """Signed instrument-level variation margin effective at one settlement boundary."""

    instrument_id: str
    at: datetime
    source: str
    amount: Money


@dataclass(frozen=True, slots=True, kw_only=True)
class FuturesPeriod:
    """Terms for [start, end), priced through the end boundary before any exits.

    price is a settlement, exit or mark in points. tick_value is cash per
    tick per contract. fx applies to the change and postings at end. An empty
    posted tuple attests no postings. None leaves the posting history unknown.
    """

    instrument_id: str
    source: str
    start: datetime
    end: datetime
    price: Quotation
    tick: Quotation | None
    tick_value: Money | None
    posted: tuple[MarginPosting, ...] | None
    closed: int = 0
    terminal: bool = False
    fx: FxRate | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class SettlementAmounts:
    """Pre-tax totals. Closed and open changes partition gross change before fees."""

    gross_price_change: Money | None = None
    closed_change: Money | None = None
    open_change: Money | None = None
    posted_variation_margin: Money | None = None
    unsettled_change: Money | None = None
    fees: Money | None = None
    net_change: Money | None = None
    exit_performance: Performance | None = None
    total_holding: Performance | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class FuturesResult(SettlementAmounts):
    """Typed estimate retaining its evidence. A broker mark is for comparison only."""

    position: FuturesPosition
    periods: tuple[FuturesPeriod, ...]
    return_basis: FuturesBasis | None
    broker_mark: BrokerMark | None
    status: ExitStatus
    reasons: tuple[ExitReason | SettlementReason, ...]
    report_currency: str | None
    report: SettlementAmounts | None = None
    native_at_exit: Money | None = None
    fx_revaluation: Money | None = None
    break_even_date: None = None
    tax_effect: None = None


def _Time(at: datetime) -> datetime:
    """Compare real instants across repeated hours and reject skipped local times."""

    if not isinstance(at, datetime) or at.tzinfo is None or at.utcoffset() is None:
        raise ValueError("futures evidence needs an aware date")

    instant = at.astimezone(UTC)

    # A time in a forward clock gap has an offset but aliases a different
    # local time when converted back from UTC. Neither fold makes it real.
    if instant.astimezone(at.tzinfo).replace(tzinfo=None) != at.replace(tzinfo=None):
        raise ValueError("futures evidence uses a nonexistent local time")

    return instant


def _Identity(value: str) -> None:
    """Prevent blank or padded evidence identities from bypassing duplicate checks."""

    if not isinstance(value, str) or not value or value != value.strip():
        raise ValueError("expected an unambiguous futures evidence identifier")


def _Validate(
    position: FuturesPosition, periods: tuple[FuturesPeriod, ...], basis: FuturesBasis | None,
    mark: BrokerMark | None, target: str | None,
) -> None:
    """Reject contradictory inputs before any valuation, including a duplicate cash leg."""

    _Identity(position.instrument_id)
    _Identity(position.source)
    start, end = _Time(position.opened_at), _Time(position.as_of)
    expiry = None if position.expiry is None else _Time(position.expiry)

    if end <= start or (expiry is not None and end > expiry):
        raise ValueError("expected an increasing holding window ending no later than expiry")

    if (
        not isinstance(position.side, FuturesSide) or type(position.contracts) is not int
        or position.contracts <= 0 or type(position.history_complete) is not bool
        or not isinstance(position.entry, Quotation)
    ):
        raise ValueError("invalid futures exposure or history declaration")

    if position.fees is not None and (
        not isinstance(position.fees, tuple) or not all(isinstance(item, FuturesFee) for item in position.fees)
    ):
        raise TypeError("expected immutable dated futures fees")

    currency = Money(0, position.currency).currency
    seen: set[str] = set()
    remaining = position.contracts

    for item in (*periods, *(position.fees or ()), basis, mark):
        if item is None:
            continue

        _Identity(item.source)

        if item.instrument_id != position.instrument_id:
            raise ValueError("futures evidence belongs to another instrument")

        if not isinstance(item, FuturesPeriod) and not start <= _Time(item.at) <= end:
            raise ValueError("futures observation outside the holding period")

        if isinstance(item, BrokerMark):
            if (
                type(item.units) is not int or item.units != position.contracts
                or not isinstance(item.profit_loss, Money) or item.profit_loss.currency != currency
            ):
                raise ValueError("inconsistent broker mark")

            continue

        if item.fx is not None and (
            not isinstance(item.fx, FxRate) or item.fx.base_currency != currency
            or (target is not None and item.fx.quote_currency != target)
        ):
            raise ValueError("expected direct native to report FX")

        if isinstance(item, FuturesBasis):
            if not isinstance(item.cash, Money) or item.cash.amount < 0:
                raise ValueError("invalid return basis")

        elif isinstance(item, FuturesFee):
            if not isinstance(item.charges, OrderCharges) or item.charges.accrued_interest is not None:
                raise ValueError("expected futures fees without accrued interest")

            if item.source in seen:
                raise ValueError("duplicate futures cash leg")

            seen.add(item.source)

        else:
            if (
                not start <= _Time(item.start) < _Time(item.end) <= end
                or type(item.terminal) is not bool or (item.terminal and _Time(item.end) != expiry)
                or type(item.closed) is not int or not remaining or not 0 <= item.closed <= remaining
                or (item.terminal and item.closed not in (0, remaining))
            ):
                raise ValueError("invalid settlement boundary or closing quantity")

            remaining -= item.closed

            if (
                not isinstance(item.price, Quotation)
                or (item.tick is not None and (not isinstance(item.tick, Quotation) or item.tick.value <= 0))
                or (item.tick_value is not None and (
                    not isinstance(item.tick_value, Money) or item.tick_value.amount <= 0
                ))
            ):
                raise ValueError("expected a quotation and positive tick terms")

            if item.posted is not None and not isinstance(item.posted, tuple):
                raise TypeError("expected immutable variation postings")

            for leg in item.posted or ():
                if not isinstance(leg, MarginPosting) or not isinstance(leg.amount, Money):
                    raise TypeError("expected posted variation margin")

                _Identity(leg.source)

                if leg.instrument_id != position.instrument_id or _Time(leg.at) != _Time(item.end):
                    raise ValueError("variation posting requires the selected instrument and settlement date")

                if leg.source in seen:
                    raise ValueError("duplicate futures cash leg")

                seen.add(leg.source)


def _Coverage(
    position: FuturesPosition, periods: tuple[FuturesPeriod, ...], basis: FuturesBasis | None, currency: str,
) -> SettlementReason | ExitReason | None:
    """Identify the first limitation that blocks an exact native cash calculation."""

    if position.expiry is None:
        return SettlementReason.MISSING_EXPIRY

    if not position.history_complete or not periods or _Time(periods[-1].end) != _Time(position.as_of):
        return SettlementReason.INCOMPLETE_HISTORY

    if _Time(position.as_of) == _Time(position.expiry) and not periods[-1].terminal:
        return SettlementReason.MISSING_TERMINAL

    previous = _Time(position.opened_at)

    for period in periods:
        if previous != _Time(period.start):
            return SettlementReason.INCOMPLETE_HISTORY

        previous = _Time(period.end)

        if period.tick is None:
            return ExitReason.MISSING_TICK

        if period.tick_value is None:
            return SettlementReason.MISSING_TICK_VALUE

        if any(quote.unit != "points" for quote in (position.entry, period.price, period.tick)):
            return SettlementReason.QUOTE_UNIT

        if period.tick_value.currency != currency or any(
            leg.amount.currency != currency for leg in period.posted or ()
        ):
            return SettlementReason.CURRENCY

    if (basis is not None and basis.cash.currency != currency) or any(
        fee.currency != currency for item in position.fees or ()
        for fee in (item.charges.posted_fee, item.charges.estimated_fee) if fee is not None
    ):
        return SettlementReason.CURRENCY

    return None


def _Amounts(
    position: FuturesPosition, periods: tuple[FuturesPeriod, ...], basis: FuturesBasis | None, currency: str,
) -> SettlementAmounts:
    """Value each interval once, translating at its own rate before summing across dates."""

    def Cash(amount: Money, fx: FxRate | None) -> Decimal:
        """Use the native amount unless a different output currency was requested."""

        if currency == amount.currency:
            return amount.amount

        assert fx is not None, "foreign currency output requires complete dated FX"

        return fx.Convert(amount).amount

    price = position.entry
    remaining = position.contracts
    gross = per_contract = posted = charges = Decimal(0)
    known_margin = True
    known_fees = bool(position.fees)

    for period in periods:
        assert period.tick is not None and period.tick_value is not None, "validated terms required"
        price.RoundToTick(period.tick, rounding=TickRounding.EXACT)
        period.price.RoundToTick(period.tick, rounding=TickRounding.EXACT)
        ticks = (period.price.value - price.value) / period.tick.value
        change = position.side * ticks * Cash(period.tick_value, period.fx)
        gross += remaining * change
        per_contract += change
        remaining = 0 if period.terminal else remaining - period.closed
        price = period.price

        if period.posted is None:
            known_margin = False

        else:
            posted += sum((Cash(leg.amount, period.fx) for leg in period.posted), Decimal(0))

    for fee in position.fees or ():
        amount = fee.charges.posted_fee

        if amount is None:
            amount = fee.charges.estimated_fee

        if amount is None:
            known_fees = False

        else:
            charges += Cash(amount, fee.fx)

    open_change = remaining * per_contract
    unsettled = gross - posted if known_margin else None
    net = unsettled - charges if unsettled is not None and known_fees else None
    performance = total = None

    if basis is not None and basis.cash.amount and known_fees:
        capital = Cash(basis.cash, basis.fx)
        total = MeasurePerformance(currency, capital, capital + gross - charges)

        if net is not None:
            performance = MeasurePerformance(currency, capital, capital + net)

    return SettlementAmounts(
        gross_price_change=Money(gross, currency),
        closed_change=Money(gross - open_change, currency),
        open_change=Money(open_change, currency),
        posted_variation_margin=Money(posted, currency) if known_margin else None,
        unsettled_change=Money(unsettled, currency) if unsettled is not None else None,
        fees=Money(charges, currency) if known_fees else None,
        net_change=Money(net, currency) if net is not None else None,
        exit_performance=performance,
        total_holding=total,
    )


def EstimateFuturesSettlement(
    position: FuturesPosition, periods: tuple[FuturesPeriod, ...], *, return_basis: FuturesBasis | None,
    report_currency: str | None = None, broker_mark: BrokerMark | None = None,
) -> FuturesResult:
    """Calculate pre-tax settlement without spot proceeds, implicit collateral or trading.

    Contradictory inputs raise. Missing evidence produces explicit limitations.
    The exit return uses net unsettled change. Total holding uses all gross
    movement less the same fees, without adding posted variation a second time.
    """

    if (
        not isinstance(position, FuturesPosition) or not isinstance(position.kind, InstrumentKind)
        or not isinstance(periods, tuple) or not all(isinstance(item, FuturesPeriod) for item in periods)
        or (return_basis is not None and not isinstance(return_basis, FuturesBasis))
        or (broker_mark is not None and not isinstance(broker_mark, BrokerMark))
    ):
        raise TypeError("expected immutable futures evidence")

    target = Money(0, report_currency).currency if report_currency is not None else None
    reasons: list[ExitReason | SettlementReason] = []
    status = ExitStatus.UNAVAILABLE
    native = SettlementAmounts()
    report = None
    translated = revaluation = None

    if position.kind is not InstrumentKind.FUTURE:
        status = ExitStatus.UNSUPPORTED
        reasons.append(ExitReason.UNSUPPORTED_INSTRUMENT)

    else:
        _Validate(position, periods, return_basis, broker_mark, target)
        currency = Money(0, position.currency).currency
        blocked = _Coverage(position, periods, return_basis, currency)

        if blocked is not None:
            reasons.append(blocked)

        else:
            with localcontext(Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])):
                native = _Amounts(position, periods, return_basis, currency)

                if target == currency:
                    report = native

                elif target is not None:
                    legs = (*periods, *(position.fees or ()), return_basis)

                    if any(item is not None and item.fx is None for item in legs):
                        reasons.append(ExitReason.MISSING_FX)

                    else:
                        report = _Amounts(position, periods, return_basis, target)

                if report is not None and report.net_change is not None and native.net_change is not None:
                    final_rate = periods[-1].fx
                    translated = final_rate.Convert(native.net_change) if final_rate else native.net_change
                    revaluation = Money(report.net_change.amount - translated.amount, report.net_change.currency)

            if native.posted_variation_margin is None:
                reasons.append(SettlementReason.MISSING_MARGIN)

            if native.fees is None:
                reasons.append(SettlementReason.MISSING_FEES)

            if return_basis is None:
                reasons.append(SettlementReason.MISSING_BASIS)

            elif not return_basis.cash.amount:
                reasons.append(ExitReason.ZERO_BASIS)

            if native.exit_performance is not None:
                status = ExitStatus.ESTIMATED

    return FuturesResult(
        position=position, periods=periods, return_basis=return_basis, broker_mark=broker_mark,
        status=status, reasons=tuple(reasons), report_currency=target, report=report,
        native_at_exit=translated, fx_revaluation=revaluation,
        gross_price_change=native.gross_price_change, closed_change=native.closed_change,
        open_change=native.open_change, posted_variation_margin=native.posted_variation_margin,
        unsettled_change=native.unsettled_change, fees=native.fees, net_change=native.net_change,
        exit_performance=native.exit_performance, total_holding=native.total_holding,
    )
