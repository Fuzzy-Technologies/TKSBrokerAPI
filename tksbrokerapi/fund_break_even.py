"""Adapt explicit fund endpoint economics to the chronological break-even search.

The fund model evaluates only caller-supplied endpoints.  This adapter also
requires the caller to supply the complete eligible exit calendar and its
settlement dates.  It never invents a trading day, interpolates a price or
reads a provider.
"""

from dataclasses import dataclass
from datetime import date

from tksbrokerapi.break_even import (
    BreakEvenPoint,
    BreakEvenPointStatus,
    BreakEvenResult,
    BreakEvenScenario,
    EstimateBreakEvenDays,
)
from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money
from tksbrokerapi.fund_economics import EstimateFundPath, FundProjection, FundResult


@dataclass(frozen=True, slots=True)
class FundExitWindow:
    """One caller-confirmed eligible exit and its settlement date."""

    exit_date: date
    settlement_date: date

    def __post_init__(self) -> None:
        """Keep calendar instants exact and settlement causal."""

        if type(self.exit_date) is not date or type(self.settlement_date) is not date:
            raise TypeError("fund exit and settlement values must be dates")

        if self.settlement_date < self.exit_date:
            raise ValueError("fund settlement cannot precede its exit date")


@dataclass(frozen=True, slots=True, kw_only=True)
class FundBreakEvenPlan:
    """Bind one fund projection to a complete caller-supplied search calendar."""

    projection: FundProjection
    name: str
    horizon_end: date
    settlement_assumption: str
    source: str
    eligible_exits: tuple[FundExitWindow, ...]
    limitations: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        """Reject mutable or unscoped adapter inputs before conversion."""

        if not isinstance(self.projection, FundProjection):
            raise TypeError("expected a fund projection")

        for value, label in (
            (self.name, "fund break-even plan name"),
            (self.settlement_assumption, "fund settlement assumption"),
            (self.source, "fund break-even source"),
        ):
            if not isinstance(value, str) or not value.strip() or value != value.strip():
                raise ValueError(f"{label} must be present")

        if type(self.horizon_end) is not date:
            raise TypeError("fund break-even horizon must be a date")

        if (
            not isinstance(self.eligible_exits, tuple)
            or any(not isinstance(item, FundExitWindow) for item in self.eligible_exits)
        ):
            raise TypeError("fund eligible exits must be an immutable tuple")

        if (
            not isinstance(self.limitations, tuple)
            or any(not isinstance(item, str) or not item.strip() for item in self.limitations)
        ):
            raise ValueError("fund break-even limitations must be immutable nonempty strings")


def _Evidence(plan: FundBreakEvenPlan, result: FundResult) -> tuple[str, ...]:
    """Preserve the exact model and endpoint source identifiers in order."""

    return (plan.projection.scenario.scope.source, result.point.source)


def _AvailablePoint(
    plan: FundBreakEvenPlan, result: FundResult, window: FundExitWindow,
) -> BreakEvenPoint:
    """Retain the fund model's exact cash components and authoritative net result."""

    exit_result = result.exit
    performance = result.holding

    if exit_result is None or performance is None:
        raise ValueError("an available fund endpoint requires complete exit economics")

    proceeds = exit_result.net_proceeds
    costs = exit_result.acquisition_outlay
    historical = exit_result.income
    forecast = result.forecast_payout

    if any(value is None for value in (proceeds, costs, historical, forecast)):
        raise ValueError("an available fund endpoint requires proceeds, costs and income")

    assert proceeds is not None and costs is not None and historical is not None and forecast is not None
    currency = costs.currency

    if any(value.currency != currency for value in (proceeds, historical, forecast)):
        raise ValueError("fund endpoint components require one currency")

    income = Money(historical.amount + forecast.amount, currency)
    net = Money(performance.profit_loss, currency)

    if proceeds.amount + income.amount - costs.amount != net.amount:
        raise ValueError("fund endpoint components disagree with its authoritative net result")

    return BreakEvenPoint(
        window.exit_date,
        window.settlement_date,
        proceeds,
        costs,
        income,
        _Evidence(plan, result),
        net_result=net,
    )


def _Point(plan: FundBreakEvenPlan, result: FundResult, window: FundExitWindow) -> BreakEvenPoint:
    """Convert one endpoint without turning unavailable evidence into a loss."""

    if result.reason is None:
        return _AvailablePoint(plan, result, window)

    exit_result = result.exit
    proceeds = exit_result.net_proceeds if exit_result is not None else None
    costs = exit_result.acquisition_outlay if exit_result is not None else None
    historical = exit_result.income if exit_result is not None else None
    forecast = result.forecast_payout
    income = None

    if historical is not None and forecast is not None:
        if historical.currency != forecast.currency:
            raise ValueError("fund endpoint income components require one currency")

        income = Money(historical.amount + forecast.amount, historical.currency)

    return BreakEvenPoint(
        window.exit_date,
        window.settlement_date,
        proceeds,
        costs,
        income,
        _Evidence(plan, result),
        status=BreakEvenPointStatus.UNAVAILABLE,
        reason=result.reason.value,
    )


def AdaptFundBreakEven(plan: FundBreakEvenPlan) -> BreakEvenScenario:
    """Build a generic search scenario without inferring any missing endpoint."""

    if not isinstance(plan, FundBreakEvenPlan):
        raise TypeError("expected a fund break-even plan")

    projection = plan.projection
    scenario = projection.scenario
    basis = scenario.basis

    if basis is None or basis.kind is not InstrumentKind.FUND:
        raise ValueError("fund break-even adaptation requires a scoped fund basis")

    if EstimateFundPath(scenario) != projection:
        raise ValueError("fund projection does not reproduce from its source scenario")

    if len(projection.results) != len(scenario.points) or any(
        result.point != point for result, point in zip(projection.results, scenario.points, strict=True)
    ):
        raise ValueError("fund projection results do not match their source endpoints")

    windows: dict[date, FundExitWindow] = {}

    for window in plan.eligible_exits:
        if window.exit_date in windows:
            raise ValueError("fund eligible exit dates must be unique")

        windows[window.exit_date] = window

    seen: set[date] = set()
    points = []

    for result in projection.results:
        candidate = result.point.at.date()

        if candidate in seen:
            raise ValueError("fund endpoints must not share one eligible exit date")

        if candidate not in windows:
            raise ValueError("fund endpoint is outside the declared eligible calendar")

        seen.add(candidate)
        points.append(_Point(plan, result, windows[candidate]))

    return BreakEvenScenario(
        plan.name,
        basis.instrument_id,
        InstrumentKind.FUND,
        basis.clean_cost.currency,
        scenario.scope.observed_at.date(),
        plan.horizon_end,
        plan.settlement_assumption,
        plan.source,
        tuple(window.exit_date for window in plan.eligible_exits),
        tuple(points),
        plan.limitations,
    )


def EstimateFundBreakEvenDays(plan: FundBreakEvenPlan) -> BreakEvenResult:
    """Search only the exact fund endpoints and calendar supplied by the caller."""

    return EstimateBreakEvenDays(AdaptFundBreakEven(plan))
