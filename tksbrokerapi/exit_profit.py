"""Price one allocated long position from immutable, caller-supplied evidence.

Every cash amount covers the selected units. Quoted prices, outstanding par
and ticks are per unit. Historical allocation, tariff discovery and execution
belong to callers. All performance figures are pre-tax holding-period returns.
"""

from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import (
    ROUND_HALF_UP,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
    localcontext,
)
from enum import StrEnum

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import (
    CleanBondValue,
    FxRate,
    Money,
    OrderCharges,
    Quotation,
    TickRounding,
)
from tksbrokerapi.ledger import MeasurePerformance, Performance

EXIT_CAPABILITIES = frozenset({InstrumentKind.SHARE, InstrumentKind.FUND, InstrumentKind.BOND, InstrumentKind.CURRENCY})


class ExitOrigin(StrEnum):
    """The evidence behind the supplied sale consideration."""

    SCENARIO = "scenario"
    FUND_FORECAST = "fund_forecast"
    DEPTH = "depth"
    POSTED = "posted"


class FeeOrigin(StrEnum):
    """Distinguish a posted fee, a single-price estimate and a caller's tariff assumption."""

    POSTED = "posted"
    ESTIMATE = "estimate"
    SCHEDULE = "schedule"


class ExitStatus(StrEnum):
    """Finality of the exit P&L independently of optional projections."""

    ESTIMATED = "estimated"
    REALIZED = "realized"
    UNAVAILABLE = "unavailable"
    UNSUPPORTED = "unsupported"


class ExitReason(StrEnum):
    """Diagnostics for missing or inapplicable components."""

    UNSUPPORTED_INSTRUMENT = "unsupported_instrument"
    MISSING_ACQUISITION_FEE = "missing_acquisition_fee"
    MISSING_SALE_FEE = "missing_sale_fee"
    MISSING_ENTRY_ACCRUAL = "missing_entry_accrual"
    MISSING_EXIT_ACCRUAL = "missing_exit_accrual"
    MISSING_NOMINAL = "missing_nominal"
    MISSING_RECEIPTS = "missing_receipts"
    MISSING_FX = "missing_fx"
    MISSING_RECEIPT_FX = "missing_receipt_fx"
    ZERO_BASIS = "zero_basis"
    MISSING_TICK = "missing_tick"
    MISSING_FEE_SCHEDULE = "missing_fee_schedule"
    FEE_OUTSIDE_WINDOW = "fee_outside_window"
    UNSUPPORTED_FEE_SCHEDULE = "unsupported_fee_schedule"


@dataclass(frozen=True, slots=True)
class SaleFee:
    """One assumed tariff window, inclusive at the start and exclusive at the end.

    The minimum is a fixed cash fee when rate is zero. Positive decimal
    rates apply to clean sale cash, rounded half up to the given precision.
    """

    source: str
    minimum: Money
    rate: Decimal = Decimal(0)
    quantum: Decimal | None = None
    start: date | None = None
    end: date | None = None

    def __post_init__(self) -> None:
        """Reject ambiguous rounding, rates and validity windows."""

        if not isinstance(self.source, str) or not self.source.strip():
            raise ValueError("the fee assumption needs a source")

        if not isinstance(self.minimum, Money) or self.minimum.amount < 0:
            raise ValueError("the fee minimum must be nonnegative money")

        if not isinstance(self.rate, Decimal) or not self.rate.is_finite() or not 0 <= self.rate < 1:
            raise ValueError("the fee rate must be a decimal fraction in [0, 1)")

        if self.quantum is not None and (
            not isinstance(self.quantum, Decimal) or not self.quantum.is_finite() or self.quantum <= 0
            or self.quantum.as_tuple().digits != (1,) or self.quantum > 1
        ):
            raise ValueError("fee precision must be a positive decimal power of ten up to one")

        if self.rate and self.quantum is None:
            raise ValueError("a proportional fee requires explicit rounding precision")

        if any(value is not None and type(value) is not date for value in (self.start, self.end)) or (
            self.start is not None and self.end is not None and self.start >= self.end
        ):
            raise ValueError("fee validity requires an increasing date interval")

    def _Charge(self, clean: Decimal) -> Decimal:
        """Apply one minimum to the order after rounding the proportional charge."""

        if not self.rate or self.quantum is None:
            return self.minimum.amount

        proportional = clean * self.rate

        with localcontext() as rounding:
            rounding.traps[Inexact] = False
            fee = proportional.quantize(self.quantum, rounding=ROUND_HALF_UP)

        return max(self.minimum.amount, fee)


@dataclass(frozen=True, slots=True)
class ExitReceipt:
    """Allocated, already received distributions and capital at one payment time."""

    at: datetime
    source: str
    income: Money
    principal: Money
    fx: FxRate | None = None


@dataclass(frozen=True, slots=True)
class ExitBasis:
    """Selected acquisition slice. None means unknown receipt coverage, () confirms no receipts."""

    instrument_id: str
    kind: InstrumentKind
    units: int
    at: datetime
    source: str
    clean_cost: Money
    charges: OrderCharges
    receipts: tuple[ExitReceipt, ...] | None = None
    fx: FxRate | None = None


@dataclass(frozen=True, slots=True)
class ExitSale:
    """A per-unit scenario quote or exact total clean cash from depth or posted fills."""

    instrument_id: str
    units: int
    at: datetime
    source: str
    price: Quotation | Money
    charges: OrderCharges
    origin: ExitOrigin = ExitOrigin.SCENARIO
    nominal: Money | None = None
    tick: Quotation | None = None
    observed_spread: Quotation | None = None
    fee_schedule: SaleFee | None = None
    fx: FxRate | None = None


@dataclass(frozen=True, slots=True)
class BrokerMark:
    """A provider's observed monetary gain for the same selected units."""

    instrument_id: str
    units: int
    at: datetime
    source: str
    profit_loss: Money


@dataclass(frozen=True, slots=True)
class ExitReport:
    """Reconcile native gain at the sale rate with the translated acquisition outlay."""

    native_at_exit: Money
    fx_revaluation: Money
    acquisition_outlay: Money
    net_proceeds: Money
    exit_performance: Performance
    total_holding: Performance | None


@dataclass(frozen=True, slots=True)
class ExitResult:
    """Pre-tax exit economics. Both native percentages use acquisition_outlay as denominator."""

    basis: ExitBasis
    sale: ExitSale
    broker_mark: BrokerMark | None
    status: ExitStatus
    reasons: tuple[ExitReason, ...]
    clean_sale: Money | None = None
    gross_price_change: Money | None = None
    acquisition_fee: Money | None = None
    acquisition_fee_origin: FeeOrigin | None = None
    sale_fee: Money | None = None
    sale_fee_origin: FeeOrigin | None = None
    accrued_change: Money | None = None
    acquisition_outlay: Money | None = None
    net_proceeds: Money | None = None
    exit_performance: Performance | None = None
    income: Money | None = None
    returned_principal: Money | None = None
    total_holding: Performance | None = None
    holding_status: ExitStatus = ExitStatus.UNAVAILABLE
    required_clean_cash: Money | None = None
    break_even_price: Money | None = None
    break_even_quote: Quotation | None = None
    report_currency: str | None = None
    report: ExitReport | None = None
    tax_effect: None = None


def _CheckSource(at: datetime, source: str) -> None:
    """Require a reproducible timestamp with a known offset and an evidence identifier."""

    if not isinstance(at, datetime) or at.utcoffset() is None or not isinstance(source, str) or not source.strip():
        raise ValueError("each observation needs an aware timestamp and source")


def _CheckCash(cash: Money, currency: str) -> None:
    """Require compatible native cash units before adding any components."""

    if not isinstance(cash, Money) or cash.currency != currency or cash.amount < 0:
        raise ValueError("expected nonnegative cash in the acquisition currency")


def _CheckInputs(basis: ExitBasis, sale: ExitSale, mark: BrokerMark | None, target: str | None) -> None:
    """Check identity, quantity, evidence order, currencies and distinct price conventions."""

    if not isinstance(basis, ExitBasis) or not isinstance(sale, ExitSale):
        raise TypeError("exit inputs require a selected basis and sale")

    if not isinstance(basis.kind, InstrumentKind) or not isinstance(sale.origin, ExitOrigin):
        raise TypeError("expected a normalized instrument kind and sale origin")

    if (
        not isinstance(basis.clean_cost, Money) or not isinstance(basis.instrument_id, str)
        or not basis.instrument_id.strip()
    ):
        raise ValueError("expected a clean cost and instrument identity")

    if mark is not None and not isinstance(mark, BrokerMark):
        raise TypeError("expected an observed broker mark")

    for item in (basis, sale, mark):
        if item is None:
            continue

        _CheckSource(item.at, item.source)

        if (
            item.instrument_id != basis.instrument_id or type(item.units) is not int
            or item.units != basis.units or item.units <= 0
        ):
            raise ValueError("the instrument and positive selected units must match")

    currency = basis.clean_cost.currency
    _CheckCash(basis.clean_cost, currency)
    entry_time, sale_time = basis.at.astimezone(UTC), sale.at.astimezone(UTC)

    if sale_time < entry_time:
        raise ValueError("the sale precedes acquisition")

    if mark is not None and (
        not isinstance(mark.profit_loss, Money) or mark.profit_loss.currency != currency
        or not entry_time <= mark.at.astimezone(UTC) <= sale_time
    ):
        raise ValueError("broker mark has inconsistent currency or observation time")

    _CheckReceipts(basis, sale, target, currency)
    _CheckCharges(basis, sale, currency)

    if basis.kind in EXIT_CAPABILITIES:
        _CheckPrice(basis, sale, currency)


def _CheckReceipts(basis: ExitBasis, sale: ExitSale, target: str | None, currency: str) -> None:
    """Require each receipt to be attributable to this holding period exactly once."""

    if basis.receipts is not None:
        if not isinstance(basis.receipts, tuple) or not all(isinstance(item, ExitReceipt) for item in basis.receipts):
            raise TypeError("receipts must be an immutable tuple")

        seen = set()

        for receipt in basis.receipts:
            _CheckSource(receipt.at, receipt.source)
            _CheckCash(receipt.income, currency)
            _CheckCash(receipt.principal, currency)
            instant = receipt.at.astimezone(UTC)
            identity = (instant, receipt.source)

            if identity in seen:
                raise ValueError("duplicate receipt identity")

            seen.add(identity)

            if not basis.at.astimezone(UTC) <= instant <= sale.at.astimezone(UTC):
                raise ValueError("receipt outside the holding period")

    for rate in (basis.fx, sale.fx, *(receipt.fx for receipt in basis.receipts or ())):
        if rate is not None and (
            not isinstance(rate, FxRate) or rate.base_currency != currency
            or (target is not None and rate.quote_currency != target)
        ):
            raise ValueError("FX must convert the native currency directly to the report currency")


def _CheckCharges(basis: ExitBasis, sale: ExitSale, currency: str) -> None:
    """Separate posted evidence, one-price estimates and assumptions for other ticks."""

    for charges in (basis.charges, sale.charges):
        if not isinstance(charges, OrderCharges):
            raise TypeError("expected normalized order charges")

        for money in (charges.estimated_fee, charges.posted_fee, charges.accrued_interest):
            if money is not None:
                _CheckCash(money, currency)

        if (
            basis.kind is not InstrumentKind.BOND and charges.accrued_interest is not None
            and charges.accrued_interest.amount
        ):
            raise ValueError("only bonds support accrued interest")

    if sale.fee_schedule is not None:
        if not isinstance(sale.fee_schedule, SaleFee):
            raise TypeError("expected a normalized fee schedule")

        _CheckCash(sale.fee_schedule.minimum, currency)

    if sale.origin is not ExitOrigin.POSTED and sale.charges.posted_fee is not None:
        raise ValueError("a hypothetical sale cannot have a posted fee")


def _CheckPrice(basis: ExitBasis, sale: ExitSale, currency: str) -> None:
    """Per-unit scenarios carry a quote. Depth, rate forecasts and postings supply total cash."""

    if sale.origin is ExitOrigin.FUND_FORECAST and basis.kind is not InstrumentKind.FUND:
        raise ValueError("a rate forecast must refer to a fund")

    if sale.origin is ExitOrigin.SCENARIO:
        if not isinstance(sale.price, Quotation):
            raise TypeError("a scenario needs a per-unit quotation")

    elif not isinstance(sale.price, Money):
        raise TypeError("depth and posted sales require exact total clean cash")

    if isinstance(sale.price, Money):
        _CheckCash(sale.price, currency)

        if not sale.price.amount:
            raise ValueError("clean sale cash must be positive")

    if sale.nominal is not None:
        _CheckCash(sale.nominal, currency)

        if basis.kind is not InstrumentKind.BOND or not sale.nominal.amount:
            raise ValueError("only bonds accept positive outstanding nominal")

    unit = "percent" if basis.kind is InstrumentKind.BOND else currency

    if sale.observed_spread is not None and (
        not isinstance(sale.observed_spread, Quotation) or sale.observed_spread.unit != unit
        or sale.observed_spread.value < 0
    ):
        raise ValueError("spread must be nonnegative and use the price quotation unit")

    for quote in (sale.price if isinstance(sale.price, Quotation) else None, sale.tick):
        if quote is not None and (not isinstance(quote, Quotation) or quote.unit != unit or quote.value <= 0):
            raise ValueError("price and tick require positive quotations in the instrument's unit")


def _Clean(quote: Quotation, nominal: Money | None, units: int) -> Money | None:
    """Convert per-unit quotations to clean settlement cash at the selected size."""

    if quote.unit == "percent":
        return CleanBondValue(quote, nominal, units=units) if nominal else None

    return Money(quote.value * units, quote.unit)


def _BreakEven(
    sale: ExitSale, schedule: SaleFee, target: Decimal, reasons: list[ExitReason],
) -> tuple[Money | None, Money | None, Quotation | None]:
    """Find the first positive tick covering acquisition outlay less exit accrual.

    A fee cannot decrease with price. After each failed candidate every tick
    below target plus that candidate's fee must also fail, even on a finer
    grid than the fee quantum. Reprice the fee at each new candidate.
    """

    fixed_target = None

    if not schedule.rate:
        fixed_target = Money(max(Decimal(0), target + schedule.minimum.amount), schedule.minimum.currency)

    if sale.tick is None:
        reasons.append(ExitReason.MISSING_TICK)

        return fixed_target, None, None

    step = _Clean(sale.tick, sale.nominal, sale.units)

    if step is None:
        return fixed_target, None, None

    tick = Quotation(step.amount, step.currency)
    fee = schedule.minimum.amount

    # Bound work for extreme rates close to one. Never return an unchecked tick.
    for _ in range(128):
        required = Quotation(max(tick.value, target + fee), step.currency)
        cash = required.RoundToTick(tick, rounding=TickRounding.CEILING).value
        fee = schedule._Charge(cash)

        if cash >= target + fee:
            quote = Quotation(sale.tick.value * (cash / tick.value), sale.tick.unit)
            required_cash = Money(max(Decimal(0), target + fee), step.currency)

            return required_cash, Money(cash / sale.units, step.currency), quote

    reasons.append(ExitReason.UNSUPPORTED_FEE_SCHEDULE)

    return None, None, None


def _Report(
    basis: ExitBasis, sale: ExitSale, target: str, cost: Money, proceeds: Money,
    performance: Performance, reasons: list[ExitReason],
) -> ExitReport | None:
    """Translate each cash leg at its own rate and isolate the effect of moving FX."""

    native = cost.currency
    identity = FxRate(native, target, 1) if native == target else None
    entry_rate = basis.fx or identity
    exit_rate = sale.fx or identity

    if entry_rate is None or exit_rate is None:
        reasons.append(ExitReason.MISSING_FX)

        return None

    outlay = entry_rate.Convert(cost)
    net = exit_rate.Convert(proceeds)
    translated_gain = exit_rate.Convert(Money(performance.profit_loss, native))
    revaluation = Money(exit_rate.Convert(cost).amount - outlay.amount, target)
    total = None

    if basis.receipts is not None:
        holding_value = net.amount

        for receipt in basis.receipts:
            rate = receipt.fx or identity

            if rate is None:
                reasons.append(ExitReason.MISSING_RECEIPT_FX)
                break

            holding_value += rate.Convert(receipt.income).amount + rate.Convert(receipt.principal).amount

        else:
            total = MeasurePerformance(target, outlay.amount, holding_value)

    return ExitReport(
        translated_gain, revaluation, outlay, net, MeasurePerformance(target, outlay.amount, net.amount), total,
    )


def EstimateExitProfit(
    basis: ExitBasis, sale: ExitSale, *, broker_mark: BrokerMark | None = None, report_currency: str | None = None,
) -> ExitResult:
    """Measure a pre-tax sale for exactly the selected units without fetching data.

    Posted sales require final charges on both legs. A point estimate applies
    only to its observed sale. A separate fee schedule prices hypothetical
    break-even ticks. The issuer's future payments never enter this result.
    """

    target = Money(0, report_currency).currency if report_currency is not None else None
    _CheckInputs(basis, sale, broker_mark, target)

    if basis.kind not in EXIT_CAPABILITIES:
        return ExitResult(
            basis, sale, broker_mark, ExitStatus.UNSUPPORTED, (ExitReason.UNSUPPORTED_INSTRUMENT,),
            holding_status=ExitStatus.UNSUPPORTED, report_currency=target,
        )

    # Match the ledger's exact cash arithmetic regardless of caller context.
    with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
        return _Estimate(basis, sale, broker_mark, target)


def _Fee(charges: OrderCharges, posted: bool) -> tuple[Money | None, FeeOrigin | None]:
    """A posted zero is final. A realized sale requires final charges on both legs."""

    if charges.posted_fee is not None:
        return charges.posted_fee, FeeOrigin.POSTED

    if not posted and charges.estimated_fee is not None:
        return charges.estimated_fee, FeeOrigin.ESTIMATE

    return None, None


def _Estimate(basis: ExitBasis, sale: ExitSale, mark: BrokerMark | None, target: str | None) -> ExitResult:
    """Keep independent cash components available when a dependent metric is unknown."""

    reasons: list[ExitReason] = []
    currency = basis.clean_cost.currency
    posted = sale.origin is ExitOrigin.POSTED
    clean = sale.price if isinstance(sale.price, Money) else _Clean(sale.price, sale.nominal, sale.units)
    entry_fee, entry_origin = _Fee(basis.charges, posted)
    sale_fee, sale_origin = _Fee(sale.charges, posted)
    schedule = sale.fee_schedule
    entry_accrued = basis.charges.accrued_interest
    exit_accrued = sale.charges.accrued_interest

    if basis.kind is not InstrumentKind.BOND:
        entry_accrued = exit_accrued = Money(0, currency)

    elif sale.nominal is None:
        reasons.append(ExitReason.MISSING_NOMINAL)

    if schedule is None:
        reasons.append(ExitReason.MISSING_FEE_SCHEDULE)

    elif (schedule.start and sale.at.date() < schedule.start) or (schedule.end and sale.at.date() >= schedule.end):
        reasons.append(ExitReason.FEE_OUTSIDE_WINDOW)
        schedule = None

    if not posted and sale_fee is None and schedule is not None and clean is not None:
        sale_fee = Money(schedule._Charge(clean.amount), currency)
        sale_origin = FeeOrigin.SCHEDULE

    for component, reason in (
        (entry_fee, ExitReason.MISSING_ACQUISITION_FEE), (sale_fee, ExitReason.MISSING_SALE_FEE),
        (entry_accrued, ExitReason.MISSING_ENTRY_ACCRUAL), (exit_accrued, ExitReason.MISSING_EXIT_ACCRUAL),
    ):
        if component is None:
            reasons.append(reason)

    outlay = proceeds = income = principal = required_cash = break_even_price = None
    performance = total = report = break_even_quote = None
    status = ExitStatus.UNAVAILABLE

    if entry_fee is not None and entry_accrued is not None:
        outlay = Money(basis.clean_cost.amount + entry_fee.amount + entry_accrued.amount, currency)

        if not outlay.amount:
            reasons.append(ExitReason.ZERO_BASIS)

        if exit_accrued is not None and schedule is not None:
            required_cash, break_even_price, break_even_quote = _BreakEven(
                sale, schedule, outlay.amount - exit_accrued.amount, reasons,
            )

    if clean is not None and exit_accrued is not None and sale_fee is not None:
        proceeds = Money(clean.amount + exit_accrued.amount - sale_fee.amount, currency)

    if basis.receipts is None:
        reasons.append(ExitReason.MISSING_RECEIPTS)

    else:
        income = Money(sum((row.income.amount for row in basis.receipts), Decimal(0)), currency)
        principal = Money(sum((row.principal.amount for row in basis.receipts), Decimal(0)), currency)

    if outlay is not None and proceeds is not None:
        status = ExitStatus.REALIZED if posted else ExitStatus.ESTIMATED
        performance = MeasurePerformance(currency, outlay.amount, proceeds.amount)

        if income is not None and principal is not None:
            total = MeasurePerformance(currency, outlay.amount, proceeds.amount + income.amount + principal.amount)

        if target is not None:
            report = _Report(basis, sale, target, outlay, proceeds, performance, reasons)

    return ExitResult(
        basis, sale, mark, status, tuple(reasons),
        clean_sale=clean,
        gross_price_change=Money(clean.amount - basis.clean_cost.amount, currency) if clean else None,
        acquisition_fee=entry_fee,
        acquisition_fee_origin=entry_origin,
        sale_fee=sale_fee,
        sale_fee_origin=sale_origin,
        accrued_change=(
            Money(exit_accrued.amount - entry_accrued.amount, currency) if entry_accrued and exit_accrued else None
        ),
        acquisition_outlay=outlay,
        net_proceeds=proceeds,
        exit_performance=performance,
        income=income,
        returned_principal=principal,
        total_holding=total,
        holding_status=status if total is not None else ExitStatus.UNAVAILABLE,
        required_clean_cash=required_cash,
        break_even_price=break_even_price,
        break_even_quote=break_even_quote,
        report_currency=target,
        report=report,
    )
