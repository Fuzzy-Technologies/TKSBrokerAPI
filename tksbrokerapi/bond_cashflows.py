"""Project scheduled cash per security from an explicitly covered payment calendar.

Dates are in the caller's settlement calendar. Resolve the trade date, lag and
holidays before calling. The opening balance is outstanding principal at the
close of that date. A constant percent quote is a scenario applied to the
balance after each dated repayment. Cash flows exclude fees and entry accrual.
Neither a due date nor a projected payment establishes a personal receipt.

>>> first = date(2027, 1, 1)
>>> cut = date(2027, 4, 1)
>>> end = date(2027, 7, 1)
>>> schedule = BondSchedule(
...     source="example/v1", observed_on=first, opening_date=first, nominal=Money(1000, "RUB"),
...     maturity=end, covered_through=end, payments=(
...         BondPayment(cut, Money(300, "RUB"), "principal"),
...         BondPayment(end, Money(700, "RUB"), "principal"),
...     ),
... )
>>> plan = ProjectBondCashFlows(
...     schedule, valuation=first, settlement=first, horizon=end, quote=Quotation(98, "percent"),
... )
>>> [mark.clean_price.amount for mark in plan.marks if mark.clean_price]
[Decimal('980.00'), Decimal('686.00')]
>>> plan.status, plan.marks[-1].outstanding
('scheduled', Money(amount=Decimal('0'), currency='RUB'))
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
    Subnormal,
)
from itertools import pairwise
from typing import Literal

from tksbrokerapi.domain.money import CleanBondValue, Money, Quotation

type PaymentKind = Literal["coupon", "principal"]
type AccruedInterestGap = Literal["missing_amount", "incompatible_convention"]


@dataclass(frozen=True, slots=True)
class BondPayment:
    """One contractual leg or an unresolved candidate date for a revised payment.

    A zero coupon is known. Disputed dates establish neither cash nor entitlement.
    """

    payment_date: date
    amount: Money | None
    kind: PaymentKind
    record_date: date | None = None
    reset_date: date | None = None
    date_disputed: bool = field(default=False, kw_only=True)


@dataclass(frozen=True, slots=True, kw_only=True)
class BondSchedule:
    """One immutable revision, covering event dates in (opening_date, covered_through].

    Include all principal repayments, including the final one. A coupon needs
    its own record date. Principal attaches to the bond until the payment date
    unless a distinct record date is supplied. Include a dated placeholder for
    every pending reset. An incomplete calendar must end at its last covered day.
    """

    source: str
    observed_on: date
    opening_date: date
    nominal: Money
    maturity: date | None
    covered_through: date
    payments: tuple[BondPayment, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class CouponEstimate:
    """Caller-supplied cash per security for one future reset under a stated convention."""

    payment_date: date
    reset_date: date
    amount: Money
    source: str
    vintage: date
    convention: str


@dataclass(frozen=True, slots=True, kw_only=True)
class FloatingCouponRate:
    """One caller-supplied floating-rate path point with explicit units.

    ``annual_rate`` uses ``percent_per_annum`` and ``accrual_factor`` uses
    ``year_fraction``. ``principal`` is the contractual base per security for
    this period; it is not inferred from a current nominal after amortization.
    """

    payment_date: date
    reset_date: date
    annual_rate: Quotation
    accrual_factor: Quotation
    principal: Money
    source: str
    vintage: date
    convention: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AccruedInterestObservation:
    """One sparse accrued-interest total per security, never a generated daily row.

    ``amount`` is the observed total in major currency units. ``None`` remains
    unavailable; an explicit zero is evidence. ``principal`` records the dated
    base when known but is not used to manufacture accrual. Basis, convention
    and rounding are labels supplied by the evidence owner; no rounding occurs.
    """

    day: date
    currency: str
    amount: Money | None
    principal: Money | None
    source: str
    vintage: date
    basis: str
    convention: str
    rounding: str

    def __post_init__(self) -> None:
        """Require exact dated provenance while preserving missing cash."""

        _Dates(self.day, self.vintage)

        if self.vintage < self.day:
            raise ValueError("accrued-interest vintage cannot precede its observation")

        if type(self.currency) is not str:
            raise TypeError("accrued-interest currency must be exact text")

        currency = Money(0, self.currency).currency
        object.__setattr__(self, "currency", currency)

        if self.amount is not None and (
            type(self.amount) is not Money
            or self.amount.currency != currency
            or self.amount.amount < 0
        ):
            raise ValueError("accrued interest must be nonnegative money in its stated currency")

        if self.principal is not None and (
            type(self.principal) is not Money
            or self.principal.currency != currency
            or self.principal.amount <= 0
        ):
            raise ValueError("accrued-interest principal must be positive money in its stated currency")

        if any(
            type(text) is not str or not text.strip() or text != text.strip()
            for text in (self.source, self.basis, self.convention, self.rounding)
        ):
            raise ValueError("accrued-interest provenance and conventions are required")


@dataclass(frozen=True, slots=True)
class AccruedInterestChange:
    """One change between adjacent observations, without interpolation."""

    start: AccruedInterestObservation
    end: AccruedInterestObservation
    elapsed_days: int
    change: Money | None
    gap: AccruedInterestGap | None

    @property
    def observed_daily_change(self) -> Money | None:
        """Expose a one-day observation, including reset drops, without filling sparse intervals."""

        return self.change if self.elapsed_days == 1 else None


def _AccruedObservationCopy(value: object) -> AccruedInterestObservation:
    """Revalidate and detach one exact observation at the public boundary."""

    if type(value) is not AccruedInterestObservation:
        raise TypeError("expected typed accrued-interest observations")

    try:
        amount = (
            Money(value.amount.amount, value.amount.currency)
            if value.amount is not None
            else None
        )
        principal = (
            Money(value.principal.amount, value.principal.currency)
            if value.principal is not None
            else None
        )
        return AccruedInterestObservation(
            day=value.day,
            currency=value.currency,
            amount=amount,
            principal=principal,
            source=value.source,
            vintage=value.vintage,
            basis=value.basis,
            convention=value.convention,
            rounding=value.rounding,
        )

    except AttributeError as error:
        raise TypeError("incomplete accrued-interest observation") from error


@dataclass(frozen=True, slots=True)
class ProjectedPayment:
    """An entitled future coupon or return of capital, with the evidence used."""

    payment_date: date
    amount: Money
    kind: PaymentKind
    source: str
    estimate: CouponEstimate | None


@dataclass(frozen=True, slots=True)
class DailyBondAccrual:
    """One modeled daily amount per bond with the original coupon and any forecast evidence."""

    payment: ProjectedPayment
    day: date
    period_start: date
    period_end: date
    daily_accrued_interest: Money
    basis: str = field(init=False, default="coupon cash / actual calendar days in period")
    rounding: str = field(init=False, default="60 significant digits, half even")

    @property
    def period_days(self) -> int:
        """Return the length of the explicitly supplied accrual interval."""

        return (self.period_end - self.period_start).days


def ModelDailyBondAccrual(
    payment: ProjectedPayment, *, day: date, period_start: date, period_end: date,
) -> DailyBondAccrual:
    """Allocate a known or explicitly estimated coupon linearly over (period_start, period_end].

    Supply the actual accrual boundaries independently of payment lag. Each
    period uses its own cash amount, including any change of principal or
    reset. This model never infers a coupon rate from provider observations.
    """

    _Dates(day, period_start, period_end)

    if type(payment) is not ProjectedPayment or payment.kind != "coupon":
        raise ValueError("daily accrual requires an entitled coupon payment")

    _Dates(payment.payment_date)

    if not period_start < day <= period_end <= payment.payment_date:
        raise ValueError("expected a day in the accrual period ending by payment")

    if type(payment.source) is not str or not payment.source.strip():
        raise ValueError("coupon source is required")

    if (
        type(payment.amount) is not Money or type(payment.amount.amount) is not Decimal
        or not payment.amount.amount.is_finite() or payment.amount.amount < 0
    ):
        raise ValueError("coupon cash must be nonnegative money per bond")

    estimate = payment.estimate

    if estimate is not None and (
        type(estimate) is not CouponEstimate or estimate.payment_date != payment.payment_date
        or estimate.source != payment.source or estimate.amount != payment.amount
    ):
        raise ValueError("coupon estimate must match the projected payment")

    if estimate is not None:
        _Dates(estimate.vintage, estimate.reset_date, estimate.payment_date)

        if (
            not estimate.vintage < estimate.reset_date <= payment.payment_date
            or type(estimate.convention) is not str or not estimate.convention.strip()
        ):
            raise ValueError("coupon forecast requires a convention and evidence dated before its reset")

    context = Context(prec=60, rounding=ROUND_HALF_EVEN)
    context.traps[Subnormal] = True
    amount = context.divide(payment.amount.amount, Decimal((period_end - period_start).days))

    return DailyBondAccrual(payment, day, period_start, period_end, Money(amount, payment.amount.currency))


@dataclass(frozen=True, slots=True)
class BondMark:
    """End-of-day balance and hypothetical clean cash. No quote survives redemption."""

    day: date
    outstanding: Money | None
    clean_price: Money | None


@dataclass(frozen=True, slots=True)
class BondProjection:
    """Dated cash and entry costs per bond. Status applies to the requested flow window.

    Missing entry evidence affects only the dependent entry amounts. A missing
    payment or principal history appears in gaps with the affected date.
    """

    schedule: BondSchedule
    valuation: date
    settlement: date
    horizon: date
    quote: Quotation | None
    accrued_interest: Money | None
    fee: Money | None
    dirty_price: Money | None
    acquisition_outlay: Money | None
    marks: tuple[BondMark, ...]
    cash_flows: tuple[ProjectedPayment, ...]
    excluded: tuple[BondPayment, ...]
    gaps: tuple[tuple[date | None, str], ...]

    @property
    def status(self) -> Literal["incomplete", "matured", "assumed", "scheduled"]:
        """Flag partial evidence before offering the result for further valuation."""

        if self.gaps:
            return "incomplete"

        if self.schedule.maturity is not None and max(self.valuation, self.settlement) >= self.schedule.maturity:
            return "matured"

        return "assumed" if any(item.estimate for item in self.cash_flows) else "scheduled"

    @property
    def positive_cash_flows(self) -> tuple[ProjectedPayment, ...]:
        """Select strictly positive legs for discounting after checking projection status.

        A zero coupon stays in cash_flows with its record or forecast evidence.
        Filtering leaves the projection's assumptions and coverage gaps unchanged.
        """

        return tuple(leg for leg in self.cash_flows if leg.amount.amount > 0)


def _Dates(*values: date) -> None:
    """Require resolved calendar dates, avoiding implicit timestamp truncation."""

    if any(type(value) is not date for value in values):
        raise TypeError("expected settlement calendar dates")


def _Cash(amount: Money, currency: str, *, principal: bool = False) -> None:
    """Prevent arithmetic across currencies or with unsigned costs of the wrong sign."""

    if not isinstance(amount, Money) or amount.currency != currency:
        raise ValueError("all amounts must be money in the principal currency")

    if amount.amount < 0 or (principal and not amount.amount):
        raise ValueError("expected positive principal and nonnegative coupons and costs")


def _ValidatePayment(item: BondPayment, schedule: BondSchedule) -> None:
    """Check each amount and the chronology of its record and reset dates."""

    if not isinstance(item, BondPayment) or item.kind not in ("coupon", "principal"):
        raise TypeError("expected a coupon or principal payment")

    _Dates(item.payment_date)

    if type(item.date_disputed) is not bool:
        raise TypeError("expected a boolean payment date dispute flag")

    if item.date_disputed and any(value is not None for value in (item.amount, item.record_date, item.reset_date)):
        raise ValueError("a disputed payment date cannot establish cash, entitlement or a reset")

    if (
        not schedule.opening_date < item.payment_date <= schedule.covered_through
        or (schedule.maturity is not None and item.payment_date > schedule.maturity)
    ):
        raise ValueError("payment outside the covered term")

    if item.amount is not None:
        _Cash(item.amount, schedule.nominal.currency, principal=item.kind == "principal")

    if item.record_date is not None:
        _Dates(item.record_date)

        if item.record_date > item.payment_date:
            raise ValueError("record date cannot follow payment")

    if item.reset_date is not None:
        _Dates(item.reset_date)

        if item.kind != "coupon" or item.reset_date > item.payment_date:
            raise ValueError("invalid coupon reset date")

        if item.amount is not None and item.reset_date > schedule.observed_on:
            raise ValueError("a future reset needs an explicit estimate")


def _Validate(schedule: BondSchedule, valuation: date) -> tuple[BondPayment, ...]:
    """Reject ambiguous, duplicated or contradictory schedules before selecting a horizon."""

    if not isinstance(schedule, BondSchedule) or not isinstance(schedule.payments, tuple):
        raise TypeError("expected a bond schedule with an immutable payment tuple")

    if not isinstance(schedule.source, str) or not schedule.source.strip():
        raise ValueError("a schedule source is required")

    if not isinstance(schedule.nominal, Money) or schedule.nominal.amount <= 0:
        raise ValueError("expected a positive opening nominal")

    _Dates(schedule.opening_date, schedule.observed_on, schedule.covered_through)

    if (
        not schedule.opening_date <= schedule.observed_on <= valuation
        or schedule.covered_through < schedule.opening_date
    ):
        raise ValueError("opening, observation and coverage dates are inconsistent with valuation")

    if schedule.maturity is not None:
        _Dates(schedule.maturity)

        if schedule.maturity <= schedule.opening_date:
            raise ValueError("opening nominal must precede maturity")

    seen = set()

    for item in schedule.payments:
        _ValidatePayment(item, schedule)
        key = item.payment_date, item.kind

        if key in seen:
            raise ValueError("duplicate payment date and kind")

        seen.add(key)

    return tuple(sorted(schedule.payments, key=lambda event: (event.payment_date, event.kind)))


def _Estimates(
    schedule: BondSchedule, valuation: date, estimates: tuple[CouponEstimate, ...],
) -> dict[date, CouponEstimate]:
    """Accept an assumption only for an unresolved future coupon reset."""

    if not isinstance(estimates, tuple):
        raise TypeError("expected an immutable estimate tuple")

    pending = {
        (item.payment_date, item.reset_date) for item in schedule.payments
        if item.reset_date is not None and item.reset_date > valuation
    }
    selected = {}

    for estimate in estimates:
        if not isinstance(estimate, CouponEstimate):
            raise TypeError("expected dated coupon estimates")

        _Dates(estimate.payment_date, estimate.reset_date, estimate.vintage)
        _Cash(estimate.amount, schedule.nominal.currency)

        if (estimate.payment_date, estimate.reset_date) not in pending or estimate.payment_date in selected:
            raise ValueError("expected one estimate per pending future reset")

        if estimate.vintage > valuation or any(
            not isinstance(text, str) or not text.strip() for text in (estimate.source, estimate.convention)
        ):
            raise ValueError("a forecast requires a source, convention and eligible vintage")

        selected[estimate.payment_date] = estimate

    return selected


def BuildFloatingCouponEstimates(
    schedule: BondSchedule,
    *,
    valuation: date,
    path: tuple[FloatingCouponRate, ...],
) -> tuple[CouponEstimate, ...]:
    """Convert an explicit floating-rate path into cash per security without I/O.

    The caller resolves the reset path, year fractions and period principal.
    This function applies only the stated ``principal * rate * fraction``
    convention. It accepts points solely for unresolved future resets in the
    schedule. Missing path points remain missing when the returned estimates
    are projected; a passed reset cannot be backfilled by a forecast.
    """

    _Dates(valuation)
    _Validate(schedule, valuation)

    if not isinstance(path, tuple):
        raise TypeError("expected an immutable floating-rate path")

    exact = Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])
    estimates = []

    for point in path:
        if not isinstance(point, FloatingCouponRate):
            raise TypeError("expected typed floating-rate path points")

        _Dates(point.payment_date, point.reset_date, point.vintage)
        _Cash(point.principal, schedule.nominal.currency, principal=True)

        if (
            not isinstance(point.annual_rate, Quotation)
            or point.annual_rate.unit != "percent_per_annum"
            or point.annual_rate.value < 0
        ):
            raise ValueError("annual rate must be nonnegative percent_per_annum")

        if (
            not isinstance(point.accrual_factor, Quotation)
            or point.accrual_factor.unit != "year_fraction"
            or point.accrual_factor.value <= 0
        ):
            raise ValueError("accrual factor must be a positive year_fraction")

        amount = exact.multiply(
            exact.multiply(point.principal.amount, point.annual_rate.value),
            exact.multiply(point.accrual_factor.value, Decimal("0.01")),
        )
        estimates.append(
            CouponEstimate(
                payment_date=point.payment_date,
                reset_date=point.reset_date,
                amount=Money(amount, point.principal.currency),
                source=point.source,
                vintage=point.vintage,
                convention=point.convention,
            )
        )

    result = tuple(estimates)
    _Estimates(schedule, valuation, result)
    return result


def MeasureAccruedInterestChanges(
    observations: tuple[AccruedInterestObservation, ...],
) -> tuple[AccruedInterestChange, ...]:
    """Compare only adjacent sparse totals, preserving resets and unavailable rows.

    The input order is authoritative and must be strictly increasing. A
    negative change can identify an observed coupon reset, but this function
    does not classify it or calculate model accrual. Missing cash and changed
    basis, convention or rounding produce a gap instead of a numeric delta.
    Weekend, leap-year and irregular intervals remain one interval each.
    """

    if type(observations) is not tuple:
        raise TypeError("expected immutable typed accrued-interest observations")

    validated = tuple(_AccruedObservationCopy(item) for item in observations)
    changes = []
    exact = Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])

    for start, end in pairwise(validated):
        if end.day <= start.day:
            raise ValueError("accrued-interest observations must be strictly increasing")

        if end.currency != start.currency:
            raise ValueError("accrued-interest observations cannot mix currencies")

        gap: AccruedInterestGap | None = None
        change = None

        if start.amount is None or end.amount is None:
            gap = "missing_amount"

        elif (
            start.basis != end.basis
            or start.convention != end.convention
            or start.rounding != end.rounding
        ):
            gap = "incompatible_convention"

        else:
            change = Money(
                exact.subtract(end.amount.amount, start.amount.amount),
                start.currency,
            )

        changes.append(
            AccruedInterestChange(
                start,
                end,
                (end.day - start.day).days,
                change,
                gap,
            )
        )

    return tuple(changes)


def _Balances(
    schedule: BondSchedule, ordered: tuple[BondPayment, ...], exact: Context,
) -> dict[date, Money | None]:
    """Reconcile the entire revision before applying any buyer or horizon filters.

    After an unknown repayment the sum of known capital returns still bounds
    the residual principal, but cannot supply an exact balance for pricing.
    """

    balance = schedule.nominal
    complete = True
    balances: dict[date, Money | None] = {}

    for item in ordered:
        if not balance.amount:
            raise ValueError("payment after full principal redemption")

        if item.kind != "principal":
            continue

        if item.amount is None:
            complete = False

        else:
            balance = Money(exact.subtract(balance.amount, item.amount.amount), balance.currency)

            if balance.amount < 0 or (not balance.amount and not complete):
                raise ValueError("principal repayments exceed outstanding nominal")

            if not balance.amount and schedule.maturity is not None and item.payment_date != schedule.maturity:
                raise ValueError("principal redeems before the stated maturity")

        balances[item.payment_date] = balance if complete else None

    return balances


def _Payments(
    ordered: tuple[BondPayment, ...], source: str, valuation: date, settlement: date, last: date,
    forecasts: dict[date, CouponEstimate], gaps: list[tuple[date | None, str]],
) -> tuple[tuple[ProjectedPayment, ...], tuple[BondPayment, ...]]:
    """Select obligations the buyer can receive, flagging insufficient evidence."""

    start = max(settlement, valuation)
    flows = []
    excluded = []

    for item in ordered:
        day = item.payment_date

        if day > last:
            break

        if item.date_disputed:
            if item.kind == "principal" or day > start:
                gaps.append((day, f"conflicting_{item.kind}_date"))

            continue

        if item.kind == "principal" and item.amount is None:
            reason = "missing_principal_history" if day <= valuation else "missing_repayment"
            gaps.append((day, reason))
            continue

        if day <= start:
            continue

        if item.record_date is not None and settlement > item.record_date:
            excluded.append(item)
            continue

        if item.kind == "coupon" and item.record_date is None:
            gaps.append((day, "unknown_record_date"))
            continue

        estimate = forecasts.get(day) if item.kind == "coupon" else None
        amount = estimate.amount if estimate else item.amount

        if amount is not None:
            origin = estimate.source if estimate else source
            flows.append(ProjectedPayment(day, amount, item.kind, origin, estimate))

        elif item.reset_date is None:
            gaps.append((day, "missing_coupon_amount"))

        else:
            reason = "missing_reset_history" if item.reset_date <= valuation else "missing_future_reset"
            gaps.append((day, reason))

    return tuple(flows), tuple(excluded)


def _Marks(
    schedule: BondSchedule, balances: dict[date, Money | None], quote: Quotation | None,
    valuation: date, settlement: date, last: date, gaps: list[tuple[date | None, str]],
) -> tuple[BondMark, ...]:
    """Apply the percent scenario after each reduction, including a same-day purchase."""

    days = {valuation, settlement, last, *(item.payment_date for item in schedule.payments)}
    remaining: Money | None = schedule.nominal
    marks = []

    for day in sorted(days):
        if not schedule.opening_date <= day <= last:
            continue

        remaining = balances.get(day, remaining)

        if day == schedule.maturity and remaining is not None and remaining.amount:
            gaps.append((day, "missing_redemption"))
            remaining = None

        clean = CleanBondValue(quote, remaining) if quote and remaining and remaining.amount else None
        marks.append(BondMark(day, remaining, clean))

    return tuple(marks)


def ProjectBondCashFlows(
    schedule: BondSchedule, *, valuation: date, settlement: date, horizon: date,
    quote: Quotation | None = None, accrued_interest: Money | None = None, fee: Money | None = None,
    estimates: tuple[CouponEstimate, ...] = (),
) -> BondProjection:
    """Project one proposed or held bond through an inclusive horizon without I/O.

    Use scheduled dates strictly after both settlement and valuation. Settlement
    by the record date qualifies. A passed cutoff excludes the payment, even
    when the cash date is later. Outstanding nominal changes independently of
    buyer entitlement. The optional constant quote is in percent of that balance.
    Supplied accrual and fees apply once at acquisition. A historical entry
    uses the same hypothetical percent. Reconcile posted trade cash separately.
    No accrual is generated after maturity. Invalid evidence raises. Incomplete
    evidence leaves gaps. Decimal arithmetic raises on loss of precision.
    """

    _Dates(valuation, settlement, horizon)
    ordered = _Validate(schedule, valuation)
    start = max(settlement, valuation)

    if horizon < start:
        raise ValueError("horizon must cover valuation and settlement")

    currency = schedule.nominal.currency

    for cost in (accrued_interest, fee):
        if cost is not None:
            _Cash(cost, currency)

    if quote is not None:
        CleanBondValue(quote, schedule.nominal)

    forecasts = _Estimates(schedule, valuation, estimates)
    end = min(horizon, schedule.maturity or horizon)
    last = min(end, schedule.covered_through)
    gaps: list[tuple[date | None, str]] = []

    if settlement < schedule.opening_date:
        gaps.append((settlement, "missing_principal_history"))

    if schedule.maturity is None:
        gaps.append((None, "unknown_maturity"))

    if last < end:
        gaps.append((last, "incomplete_calendar"))

    exact = Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])
    balances = _Balances(schedule, ordered, exact)
    flows, excluded = _Payments(ordered, schedule.source, valuation, settlement, last, forecasts, gaps)
    marks = _Marks(schedule, balances, quote, valuation, settlement, last, gaps)
    clean = next((mark.clean_price for mark in marks if mark.day == settlement), None)
    dirty = outlay = None

    if clean is not None and accrued_interest is not None:
        dirty = Money(exact.add(clean.amount, accrued_interest.amount), currency)

        if fee is not None:
            outlay = Money(exact.add(dirty.amount, fee.amount), currency)

    return BondProjection(
        schedule, valuation, settlement, horizon, quote, accrued_interest, fee, dirty, outlay,
        marks, flows, excluded, tuple(gaps),
    )
