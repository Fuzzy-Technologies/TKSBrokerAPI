"""Evaluate money market fund scenarios from a fixed observation, without reading a broker or clock."""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from decimal import Context, Decimal, Inexact, InvalidOperation, Overflow, localcontext
from enum import StrEnum
from fractions import Fraction

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.cost_evidence import Evidence, EvidenceScope
from tksbrokerapi.depth import DepthEstimate, DepthStatus, EstimateDepth
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.domain.rounding import CurrencyRule
from tksbrokerapi.exit_profit import (
    EstimateExitProfit,
    ExitBasis,
    ExitOrigin,
    ExitReceipt,
    ExitResult,
    ExitSale,
    SaleFee,
)
from tksbrokerapi.ledger import LEDGER_PRECISION, MeasurePerformance, Performance


class FundCompounding(StrEnum):
    """Apply a nominal annual rate to the original value or roll it up daily."""

    SIMPLE = "simple"
    DAILY = "daily"


class FundIncome(StrEnum):
    """Specify whether forecast income remains in the price or is paid separately."""

    REINVESTED = "reinvested"
    CASH = "cash"


class FundExpenses(StrEnum):
    """State whether the supplied path still needs its expense deduction."""

    GROSS = "gross"
    INCLUDED = "included"


class FundReason(StrEnum):
    """Identify why a complete holding result cannot be established."""

    MISSING_BASIS = "missing_basis"
    MISSING_RATE = "missing_rate"
    SETTLEMENT_REQUIRED = "settlement_required"
    MISSING_QUOTE = "missing_quote"
    MISSING_EXPENSE_TREATMENT = "missing_expense_treatment"
    MISSING_EXPENSE = "missing_expense"
    MISSING_DISTRIBUTION = "missing_distribution"
    UNAVAILABLE_DEPTH = "unavailable_depth"
    INCOMPLETE_EXIT = "incomplete_exit"


@dataclass(frozen=True, slots=True)
class FundRate:
    """A constant nominal annual fraction from the valuation date to one endpoint.

    Opening sell quotes are per unit. Count actual UTC calendar days on a fixed
    360 or 365 basis. Supply a quantum only for an explicit per-unit
    settlement convention. The default has no per-unit rounding.
    """

    instrument_id: str
    opening: Evidence[Quotation]
    annual_rate: Decimal | None
    annual_expense: Decimal | None
    days_per_year: int
    compounding: FundCompounding
    quantum: Decimal | None = None

    def __post_init__(self) -> None:
        """Reject inexact input types or ambiguous forecast conventions."""

        key = self.instrument_id

        if not isinstance(key, str) or not key or key != key.strip():
            raise ValueError("expected a canonical fund identifier")

        if not isinstance(self.opening, Evidence) or not isinstance(self.compounding, FundCompounding):
            raise TypeError("expected scoped evidence and a compounding convention")

        if type(self.days_per_year) is not int or self.days_per_year not in (360, 365):
            raise ValueError("use ACT/360 or ACT/365 fixed")

        for amount in (self.annual_rate, self.annual_expense, self.quantum):
            if amount is not None and (not isinstance(amount, Decimal) or not amount.is_finite()):
                raise ValueError("expected finite decimal assumptions")

        if self.annual_expense is not None and self.annual_expense < 0:
            raise ValueError("annual expense must be nonnegative")

        if self.quantum is not None and (not 0 < self.quantum <= 1 or self.quantum.as_tuple().digits != (1,)):
            raise ValueError("use a decimal power of ten for per-unit precision")


@dataclass(frozen=True, slots=True)
class FundPrice:
    """A terminal sell quote, cumulative expense and separate payout, all per unit.

    Gross prices require a cumulative expense in cash. Expense-adjusted prices
    already include it. A cash payout is additional to the ex-distribution quote.
    """

    quote: Quotation | None
    expense: Money | None = None
    distribution: Money | None = None


@dataclass(frozen=True, slots=True)
class FundPoint:
    """One independent assumption over the interval from valuation through at."""

    at: datetime
    source: str
    path: FundRate | FundPrice | DepthEstimate
    expenses: FundExpenses | None
    income: FundIncome | None


@dataclass(frozen=True, slots=True, kw_only=True)
class FundScenario:
    """Select a fund position, one valuation and strictly increasing UTC endpoints.

    Entry schedules price a planned purchase at valuation only. Historical
    charges belong to the supplied basis. An active override replaces only
    the forecast sale schedule. No order or provider interaction is performed.
    """

    scope: EvidenceScope
    basis: ExitBasis | None
    points: tuple[FundPoint, ...]
    entry_fees: tuple[SaleFee, ...] = ()
    sale_fees: tuple[SaleFee, ...] = ()
    sale_override: SaleFee | None = None
    tick: Quotation | None = None


@dataclass(frozen=True, slots=True)
class FundResult:
    """One pre-tax endpoint. Values include forecast payouts and exclude trading charges.

    Gross value and expense drag are unknown for already adjusted paths.
    The shared exit includes historical receipts only. Holding performance
    also includes the scenario's separate cash payout, if any. An explicit
    quote and a separate payout remain independent when either is missing.
    """

    point: FundPoint
    reason: FundReason | None
    exit: ExitResult | None = None
    gross_value: Money | None = None
    expense_drag: Money | None = None
    net_value: Money | None = None
    forecast_payout: Money | None = None
    holding: Performance | None = None
    exact_rate_change: Fraction | None = None
    rounded_rate_change: Money | None = None

    @property
    def recovered(self) -> bool | None:
        """Report coverage at this endpoint only, without searching earlier dates."""

        return None if self.holding is None else self.holding.profit_loss >= 0


@dataclass(frozen=True, slots=True)
class FundProjection:
    """Retain the original evidence and tariff assumptions even for unavailable results."""

    scenario: FundScenario
    results: tuple[FundResult, ...]


@dataclass(frozen=True, slots=True)
class _Cash:
    """Keep the sale and forecast cash components independent. Rate paths already cover the holding."""

    price: Quotation | Money | None
    payout: Decimal | None = Decimal(0)
    drag: Decimal | None = None


def _Active(fees: tuple[SaleFee, ...], day: date) -> SaleFee | None:
    """Use one half-open tariff interval. An uncovered day has no assumed charge."""

    matches = [
        fee for fee in fees
        if (fee.start is None or day >= fee.start) and (fee.end is None or day < fee.end)
    ]

    if len(matches) > 1:
        raise ValueError("ambiguous fee schedules at the requested date")

    return matches[0] if matches else None


def _Entry(scenario: FundScenario) -> ExitBasis | None:
    """Preserve allocated evidence and apply a buy tariff only to a new unpriced entry."""

    basis = scenario.basis

    if basis is None:
        return None

    if not (
        isinstance(basis, ExitBasis) and basis.kind is InstrumentKind.FUND
        and isinstance(basis.at, datetime) and isinstance(basis.charges, OrderCharges)
        and isinstance(basis.clean_cost, Money)
    ):
        raise TypeError("expected an allocated fund position")

    when = scenario.scope.observed_at

    if basis.at.utcoffset() is None or basis.at.astimezone(UTC) > when:
        raise ValueError("fund acquisition must be known by valuation")

    if type(basis.units) is not int or basis.units <= 0:
        raise ValueError("fund cash components require a positive number of units")

    if basis.receipts is not None and (
        not isinstance(basis.receipts, tuple) or any(
            not isinstance(row, ExitReceipt) or not isinstance(row.at, datetime)
            or row.at.utcoffset() is None or row.at.astimezone(UTC) > when
            for row in basis.receipts
        )
    ):
        raise ValueError("forecast payouts cannot be supplied as historical receipts")

    override = () if scenario.sale_override is None else (scenario.sale_override,)

    for schedules in (scenario.entry_fees, scenario.sale_fees, override):
        if not isinstance(schedules, tuple) or any(
            not isinstance(fee, SaleFee) or fee.minimum.currency != basis.clean_cost.currency for fee in schedules
        ):
            raise ValueError("expected immutable tariffs in the fund currency")

    if basis.at.astimezone(UTC) == when and basis.charges.posted_fee is None and basis.charges.estimated_fee is None:
        fee = _Active(scenario.entry_fees, when.date())

        if fee is not None:
            amount = Money(fee._Charge(basis.clean_cost.amount), basis.clean_cost.currency)

            return replace(basis, charges=replace(basis.charges, estimated_fee=amount))

    return basis


def _Change(path: FundRate, opening: Decimal, rate: Decimal, days: int) -> Fraction:
    """Keep the rational growth factor exact through the terminal half-even tie."""

    # Bound integer expansion before converting decimal exponents or raising powers.
    for amount in (opening, rate, path.quantum or Decimal(1)):
        parts = amount.as_tuple()

        if len(parts.digits) > LEDGER_PRECISION or abs(int(parts.exponent)) > 1000:
            raise ValueError("forecast exceeds exact decimal input budget")

    daily = Fraction(rate) / path.days_per_year

    if path.compounding is FundCompounding.SIMPLE:
        growth = daily * days

    else:
        factor = 1 + daily

        if factor <= 0:
            raise ValueError("daily growth factor must be positive")

        if factor != 1 and days * max(factor.numerator.bit_length(), factor.denominator.bit_length()) > 1_000_000:
            raise ValueError("forecast exceeds exact compounding budget")

        growth = factor ** days - 1

    change = Fraction(opening) * growth

    if path.quantum is None:
        return change

    # Only a declared settlement convention may fix the amount paid for each unit.
    quantum = Fraction(path.quantum)

    return round(change / quantum) * quantum


def _ExactCash(value: Fraction) -> Decimal:
    """Require a lossless transition from a rate assumption to the decimal exit engine."""

    return Decimal(value.numerator) / Decimal(value.denominator)


def _RateCash(
    path: FundRate, scope: EvidenceScope, point: FundPoint, currency: str, units: int,
) -> _Cash | FundReason | FundResult:
    """Apply an annual expense to a gross rate before compounding."""

    observed = path.opening.scope

    if (
        observed.account != scope.account or observed.observed_at != scope.observed_at
        or (scope.revision is not None and scope.revision != observed.revision)
    ):
        raise ValueError("opening evidence does not match the valuation scope")

    quote = path.opening.value

    if quote is None:
        return FundReason.MISSING_QUOTE

    if not isinstance(quote, Quotation) or quote.unit != currency or quote.value <= 0:
        raise ValueError("expected a positive opening sell quote in the fund currency")

    rate = path.annual_rate

    if rate is None:
        return FundReason.MISSING_RATE

    days = (point.at.date() - scope.observed_at.date()).days
    gross_change = None

    if point.expenses is FundExpenses.GROSS:
        if path.annual_expense is None:
            return FundReason.MISSING_EXPENSE

        gross_change = _Change(path, quote.value, rate, days)
        rate -= path.annual_expense

    change = _Change(path, quote.value, rate, days) * units
    distribution = max(Fraction(), change) if point.income is FundIncome.CASH else Fraction()
    sale = Fraction(quote.value) * units + change - distribution

    if sale <= 0:
        raise ValueError("projected fund price must be positive")

    try:
        # A repeating unit return can have an exact decimal total for the selected holding.
        price = Money(_ExactCash(sale), currency)
        payout = _ExactCash(distribution)
        drag = _ExactCash(gross_change * units - change) if gross_change is not None else None

    except Inexact:
        # Retain the rational forecast. A display copy cannot authorize an exit or fee.
        rule = CurrencyRule(currency)
        display = rule.RoundMean(Decimal(change.numerator), change.denominator)

        return FundResult(
            point, FundReason.SETTLEMENT_REQUIRED, exact_rate_change=change,
            rounded_rate_change=Money(display, currency) if display is not None else None,
        )

    try:
        # Keep a per-unit quotation when it is itself exactly representable.
        quote_price = Quotation(_ExactCash(sale / units), currency)

    except Inexact:
        return _Cash(price, payout, drag)

    return _Cash(quote_price, payout, drag)


def _PriceCash(path: FundPrice, point: FundPoint, currency: str) -> _Cash:
    """Deduct an explicit cumulative expense once and never recreate reinvested cash."""

    for leg in (path.expense, path.distribution):
        if leg is not None and (not isinstance(leg, Money) or leg.currency != currency or leg.amount < 0):
            raise ValueError("fund expenses and payouts require nonnegative native money")

    if point.income is FundIncome.REINVESTED and path.distribution is not None:
        raise ValueError("reinvested income cannot also be a cash payout")

    payout = Decimal(0) if point.income is FundIncome.REINVESTED else None

    if path.distribution is not None:
        payout = path.distribution.amount

    gross = point.expenses is FundExpenses.GROSS
    drag = path.expense.amount if gross and path.expense is not None else None

    if path.quote is None:
        return _Cash(None, payout, drag)

    if not isinstance(path.quote, Quotation) or path.quote.unit != currency or path.quote.value <= 0:
        raise ValueError("expected a positive terminal sell quote in the fund currency")

    if gross and drag is None:
        return _Cash(None, payout)

    price = path.quote.value if drag is None else path.quote.value - drag

    if price <= 0:
        raise ValueError("terminal fund price must be positive after expenses")

    return _Cash(Quotation(price, currency), payout, drag)


def _DepthCash(depth: DepthEstimate, scope: EvidenceScope, point: FundPoint, basis: ExitBasis) -> _Cash | FundReason:
    """Reprice a current bid snapshot and refuse extrapolation or partial coverage."""

    primary = depth.terms.listing.instrument.primary

    if (
        point.at != scope.observed_at or depth.as_of != point.at or depth.account != scope.account
        or depth.side != "sell" or depth.requested_units != basis.units or depth.terms.kind is not InstrumentKind.FUND
        or depth.terms.currency != basis.clean_cost.currency
        or basis.instrument_id != f"{primary.namespace}:{primary.value}"
        or point.expenses is not FundExpenses.INCLUDED or point.income is not FundIncome.REINVESTED
    ):
        raise ValueError("expected current sell depth for exactly the selected fund and units")

    checked = EstimateDepth(
        account=scope.account, terms=depth.terms, side="sell", lots=depth.requested_lots, book=depth.book,
        as_of=point.at, max_age=depth.max_age, revision=scope.revision,
    )

    if checked != depth:
        raise ValueError("inconsistent fund depth evidence")

    if checked.status is not DepthStatus.COMPLETE or checked.gross_cash is None:
        return FundReason.UNAVAILABLE_DEPTH

    return _Cash(checked.gross_cash)


def _Result(scenario: FundScenario, basis: ExitBasis | None, point: FundPoint) -> FundResult:
    """Keep projected cash separate from historical receipts and the broker's fees."""

    if basis is None:
        return FundResult(point, FundReason.MISSING_BASIS)

    if point.expenses is None:
        return FundResult(point, FundReason.MISSING_EXPENSE_TREATMENT)

    if point.income is None:
        return FundResult(point, FundReason.MISSING_DISTRIBUTION)

    if not isinstance(point.expenses, FundExpenses) or not isinstance(point.income, FundIncome):
        raise TypeError("expected explicit expense and distribution conventions")

    currency = basis.clean_cost.currency
    path = point.path

    if isinstance(path, FundRate):
        if path.instrument_id != basis.instrument_id:
            raise ValueError("opening quote refers to another fund")

        cash = _RateCash(path, scenario.scope, point, currency, basis.units)

        if isinstance(cash, FundResult):
            return cash

    elif isinstance(path, FundPrice):
        cash = _PriceCash(path, point, currency)

    elif isinstance(path, DepthEstimate):
        cash = _DepthCash(path, scenario.scope, point, basis)

    else:
        raise TypeError("expected a fund rate, explicit price or depth estimate")

    if isinstance(cash, FundReason):
        known_zero = Money(0, currency) if point.income is FundIncome.REINVESTED else None

        return FundResult(point, cash, forecast_payout=known_zero)

    if point.at == scenario.scope.observed_at and cash.payout:
        raise ValueError("payouts through valuation belong only to historical receipts")

    multiplier = 1 if isinstance(path, FundRate) else basis.units
    payout = Money(cash.payout * multiplier, currency) if cash.payout is not None else None
    drag = Money(cash.drag * multiplier, currency) if cash.drag is not None else None

    if cash.price is None:
        gross = None
        missing = FundReason.MISSING_QUOTE

        if isinstance(path, FundPrice) and path.quote is not None:
            missing = FundReason.MISSING_EXPENSE

            if payout is not None:
                gross = Money(path.quote.value * basis.units + payout.amount, currency)

        return FundResult(
            point, FundReason.MISSING_DISTRIBUTION if payout is None else missing,
            gross_value=gross, expense_drag=drag, forecast_payout=payout,
        )

    day = point.at.date()
    override = scenario.sale_override
    schedule = _Active((override,), day) if override is not None else None
    tick = scenario.tick

    if isinstance(path, DepthEstimate) and path.terms.listing.tick is not None:
        if tick is not None and tick != path.terms.listing.tick:
            raise ValueError("fund tick disagrees with depth terms")

        tick = path.terms.listing.tick

    origin = ExitOrigin.FUND_FORECAST if isinstance(cash.price, Money) else ExitOrigin.SCENARIO
    sale = ExitSale(
        basis.instrument_id, basis.units, point.at, point.source, cash.price, OrderCharges(),
        origin=ExitOrigin.DEPTH if isinstance(path, DepthEstimate) else origin,
        tick=tick, fee_schedule=schedule or _Active(scenario.sale_fees, day),
    )
    exit_result = EstimateExitProfit(basis, sale)

    if payout is None:
        return FundResult(point, FundReason.MISSING_DISTRIBUTION, exit_result, expense_drag=drag)

    net = Money(exit_result.clean_sale.amount + payout.amount, currency) if exit_result.clean_sale else None
    gross = Money(net.amount + drag.amount, currency) if net and drag else None
    holding = None

    if exit_result.total_holding is not None and exit_result.acquisition_outlay is not None:
        outlay = exit_result.acquisition_outlay.amount
        holding = MeasurePerformance(currency, outlay, outlay + exit_result.total_holding.profit_loss + payout.amount)

    reason = FundReason.INCOMPLETE_EXIT if holding is None else None

    return FundResult(point, reason, exit_result, gross, drag, net, payout, holding)


def EstimateFundPath(scenario: FundScenario) -> FundProjection:
    """Evaluate independent calendar endpoints from one valuation in memory.

    Missing evidence produces a reason per endpoint. Contradictions raise.
    No point feeds the next or implies liquidity at a later time.
    """

    if not isinstance(scenario, FundScenario) or not isinstance(scenario.scope, EvidenceScope):
        raise TypeError("expected a scoped fund scenario")

    if not isinstance(scenario.points, tuple) or not scenario.points:
        raise ValueError("provide a nonempty immutable path")

    previous = None

    for point in scenario.points:
        if not (
            isinstance(point, FundPoint) and isinstance(point.at, datetime) and point.at.utcoffset() == timedelta(0)
        ):
            raise ValueError("expected dated UTC points")

        if point.at < scenario.scope.observed_at or (previous is not None and point.at <= previous):
            raise ValueError("endpoints must increase from the valuation time")

        if not isinstance(point.source, str) or not point.source.strip():
            raise ValueError("each point needs its source")

        previous = point.at

    with localcontext(Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])):
        basis = _Entry(scenario)
        results = tuple(_Result(scenario, basis, point) for point in scenario.points)

    return FundProjection(scenario, results)
