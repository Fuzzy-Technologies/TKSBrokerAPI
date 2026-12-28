"""Adapt explicit fund endpoint economics to the chronological break-even search.

The fund model evaluates only caller-supplied endpoints.  This adapter also
requires the caller to supply the complete eligible exit calendar and its
settlement dates.  It never invents a trading day, interpolates a price or
reads a provider.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Context, Inexact, InvalidOperation, Overflow, localcontext
from itertools import pairwise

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


def _Point(plan: FundBreakEvenPlan, result: FundResult, window: FundExitWindow) -> BreakEvenPoint:
    """Bind the allocated sale and forecast without discarding partial evidence."""

    exit_result = result.exit
    proceeds = exit_result.net_proceeds if exit_result is not None else None
    costs = exit_result.acquisition_outlay if exit_result is not None else None
    historical = exit_result.income if exit_result is not None else None
    forecast = result.forecast_payout
    income = None

    if historical is not None and forecast is not None:
        with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
            income = Money(historical.amount + forecast.amount, historical.currency)

    status = BreakEvenPointStatus.UNAVAILABLE
    net = None

    if result.reason is None:
        if result.holding is None or proceeds is None or costs is None or income is None:
            raise ValueError("an available fund endpoint requires complete economics")

        status = BreakEvenPointStatus.AVAILABLE
        net = Money(result.holding.profit_loss, costs.currency)

    return BreakEvenPoint(
        window.exit_date,
        window.settlement_date,
        proceeds,
        costs,
        income,
        _Evidence(plan, result),
        status=status,
        reason=result.reason.value if result.reason is not None else None,
        exit_result=exit_result,
        forecast_income=forecast,
        net_result=net,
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

    adapted = BreakEvenScenario(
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
        basis=next((result.exit.basis for result in projection.results if result.exit is not None), basis),
    )

    # The generic scenario can check settlement dates only for exits with supplied economics.
    for earlier, later in pairwise(plan.eligible_exits):
        if later.settlement_date < earlier.settlement_date:
            raise ValueError("settlement dates cannot regress across eligible exits")

    return adapted


def EstimateFundBreakEvenDays(plan: FundBreakEvenPlan) -> BreakEvenResult:
    """Search only the exact fund endpoints and calendar supplied by the caller."""

    return EstimateBreakEvenDays(AdaptFundBreakEven(plan))
