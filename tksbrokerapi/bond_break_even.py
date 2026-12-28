"""Adapt an explicit sale calendar and one dated bond schedule to the common exit queries.

The caller identifies the instrument, supplies its allocation and resolves every
eligible date and settlement. A contractual redemption requires a separate
explicit endpoint. A missing sale never implies redemption or a market quote.

>>> from datetime import UTC, datetime
>>> from tksbrokerapi.bond_cashflows import BondPayment
>>> from tksbrokerapi.break_even import EstimateExitAt
>>> from tksbrokerapi.domain.money import OrderCharges, Quotation
>>> at = datetime(2027, 1, 5, tzinfo=UTC)
>>> start, end = at.date(), date(2027, 1, 8)
>>> zero, par = Money(0, "RUB"), Money(1000, "RUB")
>>> fees = OrderCharges(estimated_fee=zero, accrued_interest=zero)
>>> entry = ExitBasis("bond", InstrumentKind.BOND, 1, at, "plan", Money(990, "RUB"), fees, ())
>>> bid = ExitSale("bond", 1, at, "scenario", Quotation(98, "percent"), fees)
>>> schedule = BondSchedule(source="terms", observed_on=start, opening_date=start,
...     nominal=par, maturity=end, covered_through=end, payments=(BondPayment(end, par, "principal"),))
>>> plan = BondBreakEvenPlan(basis=entry, schedule=schedule, valuation=start, entry_settlement=start,
...     name="hold to maturity", horizon_end=end, source="example", settlement_assumption="same day",
...     eligible_exits=(BondExitWindow(start, start, bid), BondExitWindow(end, end, redemption=True)))
>>> path = AdaptBondBreakEven(plan)
>>> EstimateExitAt(path, 0).net_result == Money(-10, "RUB")
True
>>> EstimateBreakEvenDays(path).elapsed_calendar_days, EstimateExitAt(path, end).net_result
(3, Money(amount=Decimal('10'), currency='RUB'))
"""

from dataclasses import dataclass, field
from datetime import date
from decimal import Context, Inexact, InvalidOperation, Overflow, localcontext

from tksbrokerapi.bond_cashflows import (
    BondSchedule,
    CouponEstimate,
    ProjectBondCashFlows,
)
from tksbrokerapi.bond_horizon import (
    BondHorizon,
    EstimateBondHorizon,
    _CheckCapital,
    _CheckHistory,
)
from tksbrokerapi.break_even import (
    BreakEvenPoint,
    BreakEvenPointStatus,
    BreakEvenResult,
    BreakEvenScenario,
    EstimateBreakEvenDays,
)
from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money
from tksbrokerapi.exit_profit import ExitBasis, ExitSale
from tksbrokerapi.ledger import LEDGER_PRECISION


@dataclass(frozen=True, slots=True)
class BondExitWindow:
    """One eligible date with a scenario sale, an evidence gap or explicit redemption."""

    exit_date: date
    settlement_date: date
    sale: ExitSale | None = None
    redemption: bool = field(default=False, kw_only=True)

    def __post_init__(self) -> None:
        """Forbid implicit date adjustments and simultaneous sale and redemption."""

        if type(self.exit_date) is not date or type(self.settlement_date) is not date:
            raise TypeError("bond exit and settlement require calendar dates")

        if type(self.redemption) is not bool or (self.sale is not None and not isinstance(self.sale, ExitSale)):
            raise TypeError("expected an explicit redemption flag and an optional scenario sale")

        if self.exit_date > self.settlement_date:
            raise ValueError("bond settlement cannot precede exit")

        if self.redemption and (self.sale is not None or self.exit_date != self.settlement_date):
            raise ValueError("redemption requires its actual date and no sale")


@dataclass(frozen=True, slots=True, kw_only=True)
class BondBreakEvenPlan:
    """One planned or held allocation and a complete calendar in the settlement time zone.

    Use an explicit estimated entry fee for a planned order or retain actual
    costs for a holding. Receipts cover only posted cash through valuation.
    Use estimates solely for the same schedule's unresolved future resets.
    """

    basis: ExitBasis
    schedule: BondSchedule
    valuation: date
    entry_settlement: date
    horizon_end: date
    name: str
    settlement_assumption: str
    source: str
    eligible_exits: tuple[BondExitWindow, ...]
    estimates: tuple[CouponEstimate, ...] = ()
    limitations: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class BondBreakEvenPoint(BreakEvenPoint):
    """Retain posted cash, projected legs and detached rights even at redemption.

    At maturity, proceeds represent cumulative entitled principal in the
    stated scenario. Sale-specific gross and net fields remain absent. No
    redemption fee or tax is modeled. The horizon separates the contractual
    cash through settlement from personal receipts through valuation.
    """

    horizon: BondHorizon

    @property
    def allocation(self) -> ExitBasis:
        """Keep the acquisition slice visible when no sale exists at maturity."""

        return self.horizon.basis

    def __post_init__(self) -> None:
        """Keep the original holding calculation bound to its dates and components."""

        BreakEvenPoint.__post_init__(self)
        result = self.horizon
        projection = result.projection
        forecast = result.exit is not None and not projection.gaps

        if (
            self.exit_result != result.exit or self.exit_date != result.exit_date
            or self.settlement_date != result.settlement_date or self.costs != result.acquisition_outlay
            or (result.exit is None and self.exit_date != projection.schedule.maturity)
            or self.forecast_income != (result.projected_income if forecast else None)
            or self.forecast_principal != (result.projected_principal if forecast else None)
            or (self.proceeds, self.income, self.net_result) != _Components(result)
            or (self.status is BreakEvenPointStatus.AVAILABLE) != (result.holding is not None)
        ):
            raise ValueError("bond point does not match its holding evidence")

        # Equal totals alone cannot distinguish scheduled principal from posted cash.
        if result != EstimateBondHorizon(
            projection.schedule, result.basis, valuation=projection.valuation, entry_settlement=projection.settlement,
            exit_date=self.exit_date, settlement_date=self.settlement_date,
            sale=result.exit.sale if result.exit is not None else None,
            estimates=tuple(leg.estimate for leg in projection.cash_flows if leg.estimate is not None),
        ):
            raise ValueError("bond horizon does not reproduce from its evidence")


def _Total(posted: Money | None, projected: Money) -> Money | None:
    """Leave an incomplete history unknown even when all future legs are supplied."""

    if posted is None:
        return None

    if posted.currency != projected.currency:
        raise ValueError("posted and projected cash must use the same currency")

    with localcontext(Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])):
        return Money(posted.amount + projected.amount, posted.currency)


def _Components(result: BondHorizon) -> tuple[Money | None, Money | None, Money | None]:
    """Keep partial projected subtotals in the horizon without reporting them as complete."""

    holding = result.holding
    net = Money(holding.profit_loss, holding.currency) if holding is not None else None
    proceeds = result.exit.net_proceeds if result.exit is not None else None

    if result.projection.gaps:
        return proceeds, None, None

    if result.exit is None:
        # At maturity principal replaces sale cash and remains separate from income.
        proceeds = _Total(result.posted_principal, result.projected_principal)

    return proceeds, _Total(result.posted_income, result.projected_income), net


def _Point(plan: BondBreakEvenPlan, window: BondExitWindow) -> BreakEvenPoint:
    """Translate the horizon result once, preserving cash and provenance per endpoint."""

    day = window.exit_date
    settlement = window.settlement_date
    evidence: tuple[str, ...] = (plan.basis.source, plan.schedule.source)

    if window.redemption and day != plan.schedule.maturity:
        raise ValueError("redemption requires the identified maturity date")

    if not window.redemption and window.sale is None:
        return BreakEvenPoint(
            day, settlement, None, None, None, evidence,
            status=BreakEvenPointStatus.UNAVAILABLE, reason="missing_sale",
        )

    result = EstimateBondHorizon(
        plan.schedule, plan.basis, valuation=plan.valuation, entry_settlement=plan.entry_settlement,
        exit_date=day, settlement_date=settlement, sale=window.sale, estimates=plan.estimates,
    )
    projection = result.projection
    sale = result.exit
    proceeds, income, net = _Components(result)

    if sale is not None:
        evidence += (sale.sale.source,)

    evidence += tuple(dict.fromkeys(leg.source for leg in projection.cash_flows if leg.estimate))
    reason = None

    if projection.gaps:
        reason = projection.gaps[0][1]

    elif result.posted_income is None:
        reason = "missing_receipts"

    elif result.acquisition_outlay is None:
        reason = "missing_entry_costs"

    elif proceeds is None:
        reason = "missing_sale_proceeds"

    return BondBreakEvenPoint(
        day, settlement, proceeds, result.acquisition_outlay, income, evidence, net_result=net,
        status=BreakEvenPointStatus.UNAVAILABLE if reason else BreakEvenPointStatus.AVAILABLE,
        reason=reason, exit_result=sale, horizon=result,
        forecast_income=result.projected_income if sale and not projection.gaps else None,
        forecast_principal=result.projected_principal if sale and not projection.gaps else None,
    )


def _CheckPlan(plan: BondBreakEvenPlan) -> None:
    """Check history and contractual limits even for an empty or unquoted calendar."""

    latest = max(plan.horizon_end, plan.entry_settlement, *(window.settlement_date for window in plan.eligible_exits))
    projection = ProjectBondCashFlows(
        plan.schedule, valuation=plan.valuation, settlement=plan.entry_settlement, horizon=latest, estimates=plan.estimates,
    )
    _CheckHistory(plan.basis, plan.valuation, plan.entry_settlement, plan.schedule.nominal.currency)

    with localcontext(Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])):
        _CheckCapital(plan.basis, projection)

    redemption = next((
        mark.day for mark in projection.marks if mark.outstanding is not None and not mark.outstanding.amount
    ), plan.schedule.maturity)

    if redemption is not None and (
        plan.entry_settlement >= redemption or latest > redemption
        or any(window.exit_date < redemption == window.settlement_date for window in plan.eligible_exits)
    ):
        raise ValueError("the allocation and exit calendar must respect the redemption date")


def AdaptBondBreakEven(plan: BondBreakEvenPlan) -> BreakEvenScenario:
    """Build one scenario with no interpolation, implicit rollover or invented price."""

    if not isinstance(plan, BondBreakEvenPlan) or not isinstance(plan.schedule, BondSchedule):
        raise TypeError("expected a bond plan and dated schedule")

    basis = plan.basis

    if not isinstance(basis, ExitBasis) or basis.kind is not InstrumentKind.BOND:
        raise ValueError("bond break-even requires an allocated bond basis")

    if any(type(day) is not date for day in (plan.valuation, plan.entry_settlement, plan.horizon_end)):
        raise TypeError("expected calendar dates for valuation, entry settlement and horizon")

    if not isinstance(plan.eligible_exits, tuple) or any(
        not isinstance(window, BondExitWindow) for window in plan.eligible_exits
    ):
        raise TypeError("expected an immutable tuple of eligible bond windows")

    if not isinstance(plan.estimates, tuple) or any(not isinstance(item, CouponEstimate) for item in plan.estimates):
        raise TypeError("expected an immutable tuple of bond coupon estimates")

    if any(window.exit_date < plan.entry_settlement for window in plan.eligible_exits):
        raise ValueError("bond exits must follow entry settlement")

    _CheckPlan(plan)

    return BreakEvenScenario(
        plan.name, basis.instrument_id, basis.kind, plan.schedule.nominal.currency, plan.valuation,
        plan.horizon_end, plan.settlement_assumption, plan.source,
        tuple(window.exit_date for window in plan.eligible_exits),
        tuple(_Point(plan, window) for window in plan.eligible_exits), plan.limitations, basis=basis,
    )


def EstimateBondBreakEvenDays(plan: BondBreakEvenPlan) -> BreakEvenResult:
    """Find the first nonnegative result proven by the supplied bond calendar."""

    return EstimateBreakEvenDays(AdaptBondBreakEven(plan))
