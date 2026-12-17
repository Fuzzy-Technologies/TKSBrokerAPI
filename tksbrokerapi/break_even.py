"""Evaluate exact exit dates and find the first crossing from supplied economics.

The two queries use the same dated components.  Instrument models, market
calendars, settlement rules, price paths, fees and cash-flow projections must
produce the immutable points supplied here.  A missing earlier eligible point
therefore prevents a later point from being described as the first crossing.
"""

from dataclasses import dataclass
from datetime import date, timedelta
from decimal import Context, Inexact, InvalidOperation, Overflow, localcontext
from enum import StrEnum

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money, OrderCharges
from tksbrokerapi.exit_profit import EstimateExitProfit, ExitBasis, ExitResult

BREAK_EVEN_CAPABILITIES = frozenset({InstrumentKind.BOND, InstrumentKind.FUND})


class BreakEvenStatus(StrEnum):
    """Result of the chronological search over one named scenario."""

    PROFITABLE_NOW = "profitable_now"
    FLAT_NOW = "flat_now"
    FUTURE = "future"
    NO_CROSSING = "no_crossing"
    INSUFFICIENT_DATA = "insufficient_data"
    UNSUPPORTED = "unsupported"


class BreakEvenReason(StrEnum):
    """Why a requested exit or first eligible crossing cannot be reported."""

    UNSUPPORTED_INSTRUMENT = "unsupported_instrument"
    NO_ELIGIBLE_EXIT = "no_eligible_exit"
    OUTSIDE_HORIZON = "outside_horizon"
    INELIGIBLE_EXIT = "ineligible_exit"
    MISSING_EXIT_POINT = "missing_exit_point"
    MISSING_PROCEEDS = "missing_proceeds"
    MISSING_COSTS = "missing_costs"
    MISSING_INCOME = "missing_income"
    UNAVAILABLE_POINT = "unavailable_point"


class BreakEvenPointStatus(StrEnum):
    """Whether the supplying model could evaluate one eligible exit."""

    AVAILABLE = "available"
    UNAVAILABLE = "unavailable"


@dataclass(frozen=True, slots=True)
class BreakEvenPoint:
    """Cumulative economics for one eligible exit and its settlement.

    Proceeds, costs and income cover the same position from acquisition through
    this candidate settlement.  ``None`` records an unknown component; zero is
    confirmed zero.  Values are cumulative so a non-monotone path is valid.
    An exact ``net_result`` is authoritative when a supplying model has already
    reflected expenses in its return.  It may intentionally differ from the
    gross component arithmetic, but never replaces the report components.

    When an allocated ``exit_result`` is supplied, proceeds are its net sale
    cash, costs are its acquisition outlay and income includes any separately
    declared ``forecast_income`` in addition to receipts. Posted principal and
    ``forecast_principal`` remain separate. Supply only cash included through
    settlement, excluding unpaid entitlements. Missing model coverage requires
    an unavailable point. These components must reconcile to any stated P&L.
    """

    exit_date: date
    settlement_date: date
    proceeds: Money | None
    costs: Money | None
    income: Money | None
    evidence: tuple[str, ...]
    net_result: Money | None = None
    status: BreakEvenPointStatus = BreakEvenPointStatus.AVAILABLE
    reason: str | None = None
    limitations: tuple[str, ...] = ()
    exit_result: ExitResult | None = None
    forecast_income: Money | None = None
    forecast_principal: Money | None = None

    @property
    def allocation(self) -> ExitBasis | None:
        """Identify the allocation used for a sale or a model-specific terminal payment."""

        return self.exit_result.basis if self.exit_result is not None else None

    def __post_init__(self) -> None:
        """Reject ambiguous dates, cash signs and mutable evidence."""

        if type(self.exit_date) is not date or type(self.settlement_date) is not date:
            raise TypeError("break-even dates must be date values")

        if self.settlement_date < self.exit_date:
            raise ValueError("settlement cannot precede the eligible exit date")

        # A verified net sale may be negative if its charge exceeds consideration.
        if self.proceeds is not None and (
            not isinstance(self.proceeds, Money) or (self.proceeds.amount < 0 and self.exit_result is None)
        ):
            raise ValueError("negative proceeds require a reconciled sale")

        for value in (self.costs, self.income, self.forecast_income, self.forecast_principal):
            if value is not None and (not isinstance(value, Money) or value.amount < 0):
                raise ValueError("costs, income and principal must be nonnegative money or unknown")

        if self.net_result is not None and not isinstance(self.net_result, Money):
            raise TypeError("an authoritative net result must be money or unknown")

        if not isinstance(self.status, BreakEvenPointStatus):
            raise TypeError("expected a normalized break-even point status")

        if self.status is BreakEvenPointStatus.UNAVAILABLE:
            if not isinstance(self.reason, str) or not self.reason.strip():
                raise ValueError("an unavailable point needs a reason")

        elif self.reason is not None:
            raise ValueError("an available point cannot carry an unavailable reason")

        if (
            not isinstance(self.evidence, tuple) or not self.evidence
            or any(not isinstance(item, str) or not item.strip() for item in self.evidence)
        ):
            raise ValueError("each break-even point needs immutable evidence identifiers")

        if (
            not isinstance(self.limitations, tuple)
            or any(not isinstance(item, str) or not item.strip() for item in self.limitations)
        ):
            raise ValueError("point limitations must be immutable nonempty strings")

        if self.exit_result is not None:
            _CheckExit(self, self.exit_result)

        elif self.status is BreakEvenPointStatus.AVAILABLE and (
            self.forecast_income is not None or self.forecast_principal is not None
        ):
            raise ValueError("separate forecast cash requires an allocated exit or an unavailable point")

        if self.allocation is not None and self.net_result is not None and (
            _Missing(self) or self.net_result != _CashResult(self)
        ):
            raise ValueError("net result must reconcile to the complete allocated cash components")


def _CashResult(point: BreakEvenPoint) -> Money:
    """Combine known components once, independently of ambient decimal precision."""

    assert point.proceeds is not None and point.costs is not None and point.income is not None

    with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
        amount = point.proceeds.amount + point.income.amount

        if point.exit_result is not None:
            assert point.exit_result.returned_principal is not None
            amount += point.exit_result.returned_principal.amount

            if point.forecast_principal is not None:
                amount += point.forecast_principal.amount

        return Money(amount - point.costs.amount, point.proceeds.currency)


def _CheckExit(point: BreakEvenPoint, result: ExitResult) -> None:
    """Bind the allocated economics to their immutable inputs and exit date."""

    if not isinstance(result, ExitResult):
        raise TypeError("expected an allocated exit result")

    if result != EstimateExitProfit(
        result.basis, result.sale, broker_mark=result.broker_mark, report_currency=result.report_currency,
    ):
        raise ValueError("allocated exit does not reproduce from its evidence")

    if (
        result.sale.at.date() != point.exit_date or result.net_proceeds != point.proceeds
        or result.acquisition_outlay != point.costs
    ):
        raise ValueError("point date, proceeds and outlay must match the allocated exit")

    for forecast in (point.forecast_income, point.forecast_principal):
        if forecast is not None and forecast.currency != result.basis.clean_cost.currency:
            raise ValueError("forecast cash must use the acquisition currency")

    income = result.income

    if income is not None and point.forecast_income is not None:
        with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
            income = Money(income.amount + point.forecast_income.amount, income.currency)

    if point.income is not None and point.income != income:
        raise ValueError("income must reconcile to receipts and explicit forecast cash")


@dataclass(frozen=True, slots=True)
class BreakEvenScenario:
    """One fully declared search horizon and its eligible exit calendar.

    ``eligible_exit_dates`` is the caller's deterministic calendar.  The
    inclusive ``horizon_end`` must already be truncated at any instrument
    terminal or redemption boundary; this generic search does not infer one.
    ``points`` may omit a date only to represent an evidence gap, which makes
    the result insufficient unless a crossing was established earlier.
    Optional ``basis`` retains the allocation even when no exit quote exists.
    A planned entry may still need a tariff, so the basis alone does not
    establish a priced acquisition outlay.
    """

    name: str
    instrument_id: str
    kind: InstrumentKind
    currency: str
    as_of: date
    horizon_end: date
    settlement_assumption: str
    source: str
    eligible_exit_dates: tuple[date, ...]
    points: tuple[BreakEvenPoint, ...]
    limitations: tuple[str, ...] = ()
    basis: ExitBasis | None = None

    def __post_init__(self) -> None:
        """Require one ordered, scoped, immutable scenario."""

        for text, label in (
            (self.name, "scenario name"),
            (self.instrument_id, "instrument identity"),
            (self.settlement_assumption, "settlement assumption"),
            (self.source, "scenario source"),
        ):
            if not isinstance(text, str) or not text.strip():
                raise ValueError(f"{label} must be nonempty")

        if not isinstance(self.kind, InstrumentKind):
            raise TypeError("expected a normalized instrument kind")

        currency = Money(0, self.currency).currency

        if currency != self.currency:
            object.__setattr__(self, "currency", currency)

        if self.basis is not None and (
            not isinstance(self.basis, ExitBasis) or self.basis.instrument_id != self.instrument_id
            or self.basis.kind is not self.kind or not isinstance(self.basis.clean_cost, Money)
            or self.basis.clean_cost.currency != currency or self.basis.clean_cost.amount < 0
            or not isinstance(self.basis.charges, OrderCharges)
            or type(self.basis.units) is not int or self.basis.units <= 0
        ):
            raise ValueError("the supplied basis must match the scenario and identify positive units")

        if type(self.as_of) is not date or type(self.horizon_end) is not date:
            raise TypeError("the valuation and horizon must be date values")

        if self.horizon_end < self.as_of:
            raise ValueError("the break-even horizon cannot precede valuation")

        if not isinstance(self.eligible_exit_dates, tuple) or not isinstance(self.points, tuple):
            raise TypeError("calendar dates and points must be immutable tuples")

        previous = None

        for candidate in self.eligible_exit_dates:
            if type(candidate) is not date:
                raise TypeError("eligible exit dates must be date values")

            if not self.as_of <= candidate <= self.horizon_end:
                raise ValueError("eligible exit date lies outside the declared horizon")

            if previous is not None and candidate <= previous:
                raise ValueError("eligible exit dates must be strictly increasing")

            previous = candidate

        eligible = frozenset(self.eligible_exit_dates)
        seen: set[date] = set()
        previous_point = None
        previous_settlement = None
        allocation = self.basis

        for point in self.points:
            if not isinstance(point, BreakEvenPoint):
                raise TypeError("scenario points must be BreakEvenPoint values")

            if point.exit_date in seen:
                raise ValueError("duplicate economics for one eligible exit date")

            if previous_point is not None and point.exit_date <= previous_point:
                raise ValueError("break-even points must be strictly increasing")

            if previous_settlement is not None and point.settlement_date < previous_settlement:
                raise ValueError("settlement dates cannot regress across eligible exits")

            if point.exit_date not in eligible:
                raise ValueError("break-even point is not on the declared eligible calendar")

            seen.add(point.exit_date)
            previous_point = point.exit_date
            previous_settlement = point.settlement_date

            basis = point.allocation

            if basis is not None:
                if (
                    basis.instrument_id != self.instrument_id or basis.kind is not self.kind
                    or basis.clean_cost.currency != currency
                ):
                    raise ValueError("allocated exit does not belong to this scenario")

                if allocation is not None and basis != allocation:
                    raise ValueError("allocated exits must describe the same acquisition slice")

                allocation = basis

            for cash in (
                point.proceeds, point.costs, point.income, point.net_result, point.forecast_income,
                point.forecast_principal,
            ):
                if cash is not None and cash.currency != currency:
                    raise ValueError("all break-even components must use the scenario currency")

        if (
            not isinstance(self.limitations, tuple)
            or any(not isinstance(item, str) or not item.strip() for item in self.limitations)
        ):
            raise ValueError("scenario limitations must be immutable nonempty strings")


@dataclass(frozen=True, slots=True)
class BreakEvenResult:
    """First proven crossing, or a reasoned result without one.

    ``evidence`` is exactly the selected or blocking point's tuple.  A result
    without such a point leaves it empty.  ``checked_evidence`` preserves each
    evaluated tuple separately, including every negative point for a complete
    ``NO_CROSSING`` result.
    """

    scenario: BreakEvenScenario
    status: BreakEvenStatus
    reasons: tuple[BreakEvenReason, ...]
    blocked_date: date | None = None
    point_status: BreakEvenPointStatus | None = None
    point_reason: str | None = None
    point_limitations: tuple[str, ...] = ()
    elapsed_calendar_days: int | None = None
    exit_date: date | None = None
    settlement_date: date | None = None
    proceeds: Money | None = None
    costs: Money | None = None
    income: Money | None = None
    net_result: Money | None = None
    evidence: tuple[str, ...] = ()
    checked_evidence: tuple[tuple[str, ...], ...] = ()
    limitations: tuple[str, ...] = ()


def _Missing(point: BreakEvenPoint) -> tuple[BreakEvenReason, ...]:
    """List every unknown cash component at an otherwise known eligible date."""

    reasons = []

    if point.proceeds is None:
        reasons.append(BreakEvenReason.MISSING_PROCEEDS)

    if point.costs is None:
        reasons.append(BreakEvenReason.MISSING_COSTS)

    if point.income is None:
        reasons.append(BreakEvenReason.MISSING_INCOME)

    return tuple(reasons)


def _Evaluate(point: BreakEvenPoint) -> tuple[tuple[BreakEvenReason, ...], Money | None]:
    """Use one availability gate and one cumulative result for both queries."""

    if point.status is BreakEvenPointStatus.UNAVAILABLE:
        return (BreakEvenReason.UNAVAILABLE_POINT,), None

    missing = _Missing(point)

    if missing:
        return missing, None

    return (), point.net_result if point.net_result is not None else _CashResult(point)


class DatedExitStatus(StrEnum):
    """Coverage of a single requested date, independent of earlier dates."""

    AVAILABLE = "available"
    INELIGIBLE = "ineligible"
    INSUFFICIENT_DATA = "insufficient_data"
    UNSUPPORTED = "unsupported"


@dataclass(frozen=True, slots=True)
class DatedExit:
    """One exact requested date and cumulative pre-tax result.

    ``scenario`` retains the valuation date, currency, source and assumptions.
    ``exit_date`` confirms eligibility even when the point is missing.
    ``point`` retains cumulative income, costs, evidence and model diagnostics.
    The original basis can identify units even without a sale quote.
    Allocated exits expose gross cash including accrued interest, net
    proceeds, entry outlay and detailed fees via ``point.exit_result``.
    Other points may still establish P&L without this optional breakdown.
    """

    scenario: BreakEvenScenario
    requested_date: date
    status: DatedExitStatus
    reasons: tuple[BreakEvenReason, ...]
    exit_date: date | None = None
    settlement_date: date | None = None
    point: BreakEvenPoint | None = None
    net_result: Money | None = None
    units: int | None = None
    gross_proceeds: Money | None = None
    net_proceeds: Money | None = None
    acquisition_outlay: Money | None = None


def _RequestedDate(as_of: date, horizon: date | int) -> date:
    """Accept an exact date or a representable nonnegative calendar-day offset."""

    if type(horizon) is date:
        return horizon

    if type(horizon) is not int:
        raise TypeError("expected an exit date or integer day offset")

    if not 0 <= horizon <= (date.max - as_of).days:
        raise ValueError("expected a nonnegative offset within the calendar range")

    return as_of + timedelta(days=horizon)


def _Gross(result: ExitResult) -> Money | None:
    """Keep gross cash observable without assuming an unknown sale charge is zero."""

    clean = result.clean_sale

    if clean is None or result.basis.kind is not InstrumentKind.BOND:
        return clean

    accrued = result.sale.charges.accrued_interest

    if accrued is None:
        return None

    with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
        return Money(clean.amount + accrued.amount, clean.currency)


def _AtDate(
    scenario: BreakEvenScenario, day: date, eligible: frozenset[date], points: dict[date, BreakEvenPoint],
) -> DatedExit:
    """Look up one exact exit without considering neighboring observations."""

    if scenario.kind not in BREAK_EVEN_CAPABILITIES:
        return DatedExit(scenario, day, DatedExitStatus.UNSUPPORTED, (BreakEvenReason.UNSUPPORTED_INSTRUMENT,))

    if day not in eligible:
        inside = scenario.as_of <= day <= scenario.horizon_end
        reason = BreakEvenReason.INELIGIBLE_EXIT if inside else BreakEvenReason.OUTSIDE_HORIZON

        return DatedExit(scenario, day, DatedExitStatus.INELIGIBLE, (reason,))

    point = points.get(day)

    if point is None:
        return DatedExit(
            scenario, day, DatedExitStatus.INSUFFICIENT_DATA, (BreakEvenReason.MISSING_EXIT_POINT,), exit_date=day,
        )

    reasons, net = _Evaluate(point)
    status = DatedExitStatus.INSUFFICIENT_DATA if reasons else DatedExitStatus.AVAILABLE
    result = point.exit_result
    basis = point.allocation or scenario.basis

    return DatedExit(
        scenario, day, status, reasons, exit_date=day, settlement_date=point.settlement_date,
        point=point, net_result=net, units=basis.units if basis else None,
        gross_proceeds=_Gross(result) if result else None, net_proceeds=result.net_proceeds if result else None,
        acquisition_outlay=point.costs if point.allocation is not None else None,
    )


def EstimateExitHorizons(scenario: BreakEvenScenario, horizons: tuple[date | int, ...]) -> tuple[DatedExit, ...]:
    """Evaluate exact dates or day offsets in request order, retaining duplicates.

    Index the supplied evidence once. A missing date affects only its own
    result. No calendar adjustment, interpolation, external read or write occurs.
    """

    if not isinstance(scenario, BreakEvenScenario):
        raise TypeError("expected a break-even scenario")

    if not isinstance(horizons, tuple):
        raise TypeError("expected an immutable tuple of horizons")

    eligible = frozenset(scenario.eligible_exit_dates)
    points = {point.exit_date: point for point in scenario.points}

    return tuple(_AtDate(scenario, _RequestedDate(scenario.as_of, item), eligible, points) for item in horizons)


def EstimateExitAt(scenario: BreakEvenScenario, horizon: date | int) -> DatedExit:
    """Evaluate one date or nonnegative calendar-day offset from the valuation date."""

    return EstimateExitHorizons(scenario, (horizon,))[0]


def _Checked(points: list[BreakEvenPoint]) -> tuple[tuple[str, ...], ...]:
    """Keep every checked point's evidence tuple intact and chronologically grouped."""

    return tuple(point.evidence for point in points)


def EstimateBreakEvenDays(scenario: BreakEvenScenario) -> BreakEvenResult:
    """Return the earliest proven nonnegative result on the supplied calendar.

    The function performs no interpolation, price prediction or network read.
    It stops at the first calendar or component gap because a profitable later
    point cannot prove that it is the first crossing.  A fully covered horizon
    with only negative results returns ``NO_CROSSING``.
    """

    if not isinstance(scenario, BreakEvenScenario):
        raise TypeError("expected a break-even scenario")

    if scenario.kind not in BREAK_EVEN_CAPABILITIES:
        return BreakEvenResult(
            scenario,
            BreakEvenStatus.UNSUPPORTED,
            (BreakEvenReason.UNSUPPORTED_INSTRUMENT,),
            limitations=scenario.limitations,
        )

    if not scenario.eligible_exit_dates:
        return BreakEvenResult(
            scenario,
            BreakEvenStatus.NO_CROSSING,
            (BreakEvenReason.NO_ELIGIBLE_EXIT,),
            limitations=scenario.limitations,
        )

    by_date = {point.exit_date: point for point in scenario.points}
    checked: list[BreakEvenPoint] = []

    for candidate in scenario.eligible_exit_dates:
        point = by_date.get(candidate)

        if point is None:
            return BreakEvenResult(
                scenario,
                BreakEvenStatus.INSUFFICIENT_DATA,
                (BreakEvenReason.MISSING_EXIT_POINT,),
                blocked_date=candidate,
                checked_evidence=_Checked(checked),
                limitations=scenario.limitations,
            )

        checked.append(point)
        reasons, net_result = _Evaluate(point)

        if net_result is None:
            return BreakEvenResult(
                scenario,
                BreakEvenStatus.INSUFFICIENT_DATA,
                reasons,
                blocked_date=candidate,
                point_status=point.status,
                point_reason=point.reason,
                point_limitations=point.limitations,
                proceeds=point.proceeds,
                costs=point.costs,
                income=point.income,
                evidence=point.evidence,
                checked_evidence=_Checked(checked),
                limitations=scenario.limitations,
            )

        if net_result.amount >= 0:
            status = BreakEvenStatus.FUTURE

            if candidate == scenario.as_of:
                status = BreakEvenStatus.FLAT_NOW if not net_result.amount else BreakEvenStatus.PROFITABLE_NOW

            return BreakEvenResult(
                scenario,
                status,
                (),
                point_status=point.status,
                point_reason=point.reason,
                point_limitations=point.limitations,
                elapsed_calendar_days=(candidate - scenario.as_of).days,
                exit_date=candidate,
                settlement_date=point.settlement_date,
                proceeds=point.proceeds,
                costs=point.costs,
                income=point.income,
                net_result=net_result,
                evidence=point.evidence,
                checked_evidence=_Checked(checked),
                limitations=scenario.limitations,
            )

    return BreakEvenResult(
        scenario,
        BreakEvenStatus.NO_CROSSING,
        (),
        checked_evidence=_Checked(checked),
        limitations=scenario.limitations,
    )
