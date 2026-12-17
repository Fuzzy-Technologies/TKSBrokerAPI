"""Integrate explicit fund endpoints with the fail-closed date search offline."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any, cast

import pytest

from tksbrokerapi.break_even import (
    BreakEvenReason,
    BreakEvenStatus,
    DatedExitStatus,
    EstimateBreakEvenDays,
    EstimateExitAt,
)
from tksbrokerapi.connectors.contract import AccountRef, Environment, InstrumentKind
from tksbrokerapi.cost_evidence import Evidence, EvidenceScope, EvidenceStatus
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import ExitBasis, ExitReceipt, SaleFee
from tksbrokerapi.fund_break_even import (
    AdaptFundBreakEven,
    EstimateFundBreakEvenDays,
    FundBreakEvenPlan,
    FundExitWindow,
)
from tksbrokerapi.fund_economics import (
    EstimateFundPath,
    FundCompounding,
    FundExpenses,
    FundIncome,
    FundPoint,
    FundPrice,
    FundProjection,
    FundRate,
    FundReason,
    FundScenario,
)

AT = datetime(2026, 12, 15, 12, tzinfo=UTC)
DAY = timedelta(days=1)
ACCOUNT = AccountRef("memory", Environment.SANDBOX, "fixture")
SCOPE = EvidenceScope(ACCOUNT, "valuation-evidence", AT, "r1")
ZERO = Money(0, "RUB")
BASIS = ExitBasis(
    "symbol:TMON@", InstrumentKind.FUND, 1, AT - DAY, "allocated purchase",
    Money("169.59", "RUB"), OrderCharges(posted_fee=ZERO), receipts=(),
)
OPENING = Evidence(EvidenceStatus.OBSERVED, SCOPE, Quotation("169.58", "RUB"))
RATE = FundRate(BASIS.instrument_id, OPENING, Decimal(0), None, 365, FundCompounding.SIMPLE)
FREE = SaleFee("confirmed waiver", ZERO)


def _Point(day: int, path: FundRate | FundPrice, source: str | None = None) -> FundPoint:
    """Build one explicit endpoint without a provider or clock read."""

    return FundPoint(
        AT + day * DAY, source or f"endpoint-{day}", path,
        FundExpenses.INCLUDED, FundIncome.REINVESTED,
    )


def _Projection(points: tuple[FundPoint, ...], *, basis: ExitBasis | None = BASIS) -> FundProjection:
    """Evaluate exact endpoints through the #434 public contract."""

    return EstimateFundPath(FundScenario(scope=SCOPE, basis=basis, points=points, sale_fees=(FREE,)))


def _Windows(*days: int) -> tuple[FundExitWindow, ...]:
    """Declare every eligible exit with an explicit T+1 settlement."""

    return tuple(FundExitWindow((AT + day * DAY).date(), (AT + (day + 1) * DAY).date()) for day in days)


def _Plan(
    projection: FundProjection, *, windows: tuple[FundExitWindow, ...] | None = None, horizon: int = 2,
) -> FundBreakEvenPlan:
    """Bind a projection to a complete synthetic search calendar."""

    return FundBreakEvenPlan(
        projection=projection, name="fund control", horizon_end=(AT + horizon * DAY).date(),
        settlement_assumption="explicit T+1 fixture", source="fund-adapter-control",
        eligible_exits=windows if windows is not None else _Windows(0, 1, 2), limitations=("pre-tax",),
    )


def test_FirstFundCrossingUsesExplicitCalendarAndExactNet() -> None:
    """Find day two only after two proven negative endpoints."""

    growth = replace(RATE, annual_rate=Decimal("0.0365"))
    projection = _Projection((_Point(0, FundPrice(Quotation("169.58", "RUB"))), _Point(1, RATE), _Point(2, growth)))
    result = EstimateFundBreakEvenDays(_Plan(projection))

    assert result.status is BreakEvenStatus.FUTURE and result.elapsed_calendar_days == 2
    assert result.exit_date == (AT + 2 * DAY).date() and result.settlement_date == (AT + 3 * DAY).date()
    assert result.net_result == Money("0.023916", "RUB")
    assert result.proceeds and result.costs and result.income
    assert result.proceeds.amount + result.income.amount - result.costs.amount == result.net_result.amount
    assert result.evidence == ("valuation-evidence", "endpoint-2")
    assert result.checked_evidence == tuple(("valuation-evidence", f"endpoint-{day}") for day in range(3))


def test_MissingEligibleFundEndpointBlocksLaterProfit() -> None:
    """Do not infer an untested trading day between two supplied endpoints."""

    growth = replace(RATE, annual_rate=Decimal("0.0365"))
    projection = _Projection((_Point(0, FundPrice(Quotation("169.58", "RUB"))), _Point(2, growth)))
    result = EstimateFundBreakEvenDays(_Plan(projection))

    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA and result.exit_date is None
    assert result.reasons == (BreakEvenReason.MISSING_EXIT_POINT,)
    assert result.blocked_date == (AT + DAY).date()


@pytest.mark.parametrize("settlements", [(3, 2, 4), (1, 4, 3), (3, 3, 3)], ids=["into-gap", "out-of-gap", "equal"])
def test_SettlementOrderAcrossMissingEndpoint(settlements: tuple[int, int, int]) -> None:
    """A missing middle quote cannot hide a settlement reversal on either side of the gap."""

    projection = _Projection((_Point(0, RATE), _Point(2, RATE)))
    windows = tuple(
        FundExitWindow((AT + day * DAY).date(), (AT + settlement * DAY).date())
        for day, settlement in enumerate(settlements)
    )
    plan = _Plan(projection, windows=windows)

    if settlements == (3, 3, 3):
        result = EstimateFundBreakEvenDays(plan)
        assert result.status is BreakEvenStatus.INSUFFICIENT_DATA, "Equal settlements must preserve the evidence gap"
        assert result.reasons == (BreakEvenReason.MISSING_EXIT_POINT,), "A missing quote acquired a valuation"
        assert result.blocked_date == (AT + DAY).date(), "The search skipped the unpriced middle exit"

    else:
        with pytest.raises(ValueError, match="settlement dates cannot regress"):
            AdaptFundBreakEven(plan)


def test_UnavailableFundEndpointPreservesModelReason() -> None:
    """Keep a missing rate distinct from a negative endpoint."""

    missing = replace(RATE, annual_rate=None)
    projection = _Projection((_Point(0, FundPrice(Quotation("169.58", "RUB"))), _Point(1, missing)))
    result = EstimateFundBreakEvenDays(_Plan(projection, windows=_Windows(0, 1), horizon=1))

    assert projection.results[1].reason is FundReason.MISSING_RATE
    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA
    assert result.reasons == (BreakEvenReason.UNAVAILABLE_POINT,)
    assert result.point_reason == FundReason.MISSING_RATE.value
    assert result.evidence == ("valuation-evidence", "endpoint-1")
    dated = EstimateExitAt(result.scenario, 1)

    assert dated.units == BASIS.units and dated.scenario.basis is BASIS
    assert dated.net_result is dated.net_proceeds is None, "A missing return was treated as zero"


def test_IncompleteFundExitPreservesKnownComponents() -> None:
    """Keep known outlay and income while an unknown sale fee withholds proceeds."""

    point = _Point(0, FundPrice(Quotation("169.60", "RUB")))
    projection = EstimateFundPath(FundScenario(scope=SCOPE, basis=BASIS, points=(point,)))
    result = EstimateFundBreakEvenDays(_Plan(projection, windows=_Windows(0), horizon=0))

    assert projection.results[0].reason is FundReason.INCOMPLETE_EXIT
    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA
    assert result.point_reason == FundReason.INCOMPLETE_EXIT.value
    assert result.proceeds is None and result.costs == Money("169.59", "RUB")
    assert result.income == ZERO and result.net_result is None


def test_HistoricalAndForecastFundIncomeRemainOneComponent() -> None:
    """Report posted and forecast payouts once while retaining authoritative P&L."""

    basis = replace(BASIS, receipts=(ExitReceipt(AT, "posted", Money("0.01", "RUB"), ZERO),))
    path = FundPrice(Quotation("169.58", "RUB"), distribution=Money("0.02", "RUB"))
    point = replace(_Point(1, path), income=FundIncome.CASH)
    projection = _Projection((point,), basis=basis)
    scenario = AdaptFundBreakEven(_Plan(projection, windows=_Windows(1), horizon=1))
    adapted = scenario.points[0]

    assert adapted.income == Money("0.03", "RUB")
    assert adapted.net_result == Money("0.02", "RUB")
    assert adapted.proceeds == Money("169.58", "RUB") and adapted.costs == Money("169.59", "RUB")
    assert adapted.proceeds.amount + adapted.income.amount - adapted.costs.amount == adapted.net_result.amount


def test_ExpenseAdjustedFundResultIsNotChargedAgain() -> None:
    """Use #434 holding P&L as authoritative when its quote already includes expenses."""

    point = _Point(0, FundPrice(Quotation("169.60", "RUB"), expense=Money("5", "RUB")))
    projection = _Projection((point,))
    result = EstimateFundBreakEvenDays(_Plan(projection, windows=_Windows(0), horizon=0))

    assert result.status is BreakEvenStatus.PROFITABLE_NOW
    assert result.net_result == Money("0.01", "RUB"), "An included expense was deducted twice"


def test_SettlementAndEndpointContradictionsFailClosed() -> None:
    """Reject regressing settlements, duplicate dates and undeclared endpoints."""

    projection = _Projection((_Point(0, FundPrice(Quotation("169.58", "RUB"))), _Point(1, RATE)))
    regressing = (
        FundExitWindow(AT.date(), (AT + 3 * DAY).date()),
        FundExitWindow((AT + DAY).date(), (AT + 2 * DAY).date()),
    )

    with pytest.raises(ValueError, match="settlement dates"):
        AdaptFundBreakEven(_Plan(projection, windows=regressing, horizon=1))

    with pytest.raises(ValueError, match="settlement dates cannot regress"):
        AdaptFundBreakEven(_Plan(_Projection((_Point(0, RATE),)), windows=regressing, horizon=1))

    with pytest.raises(ValueError, match="eligible exit dates must be unique"):
        AdaptFundBreakEven(_Plan(projection, windows=(*regressing, regressing[1]), horizon=1))

    same_day = _Projection((
        _Point(0, FundPrice(Quotation("169.58", "RUB"))),
        replace(_Point(0, RATE), at=AT + timedelta(hours=1)),
    ))

    with pytest.raises(ValueError, match="share one eligible exit date"):
        AdaptFundBreakEven(_Plan(same_day, windows=_Windows(0), horizon=0))

    with pytest.raises(ValueError, match="outside the declared eligible calendar"):
        AdaptFundBreakEven(_Plan(projection, windows=_Windows(0), horizon=1))


def test_ForgedProjectionOrMissingScopeCannotBeAdapted() -> None:
    """Require exact #434 result-to-endpoint binding and a fund acquisition scope."""

    point = _Point(0, FundPrice(Quotation("169.58", "RUB")))
    projection = _Projection((point,))
    forged = replace(projection, results=(replace(projection.results[0], point=replace(point, source="other")),))

    with pytest.raises(ValueError, match="projection"):
        AdaptFundBreakEven(_Plan(forged, windows=_Windows(0), horizon=0))

    holding = projection.results[0].holding
    assert holding is not None
    forged_cash = replace(
        projection,
        results=(replace(projection.results[0], holding=replace(holding, profit_loss=Decimal(999))),),
    )

    with pytest.raises(ValueError, match="projection"):
        AdaptFundBreakEven(_Plan(forged_cash, windows=_Windows(0), horizon=0))

    with pytest.raises(ValueError, match="scoped fund basis"):
        AdaptFundBreakEven(_Plan(_Projection((point,), basis=None), windows=_Windows(0), horizon=0))


@pytest.mark.parametrize("change", [
    {"projection": cast(Any, None)}, {"name": ""},
    {"horizon_end": cast(Any, datetime(2026, 12, 15, tzinfo=UTC))},
    {"settlement_assumption": ""}, {"source": ""},
    {"eligible_exits": cast(Any, [_Windows(0)[0]])}, {"limitations": cast(Any, ["pre-tax"])},
])
def test_InvalidFundBreakEvenPlan(change: dict[str, Any]) -> None:
    """Reject mutable, missing and ambiguous adapter inputs."""

    plan = _Plan(_Projection((_Point(0, FundPrice(Quotation("169.58", "RUB"))),)), windows=_Windows(0), horizon=0)

    with pytest.raises((TypeError, ValueError)):
        replace(plan, **change)


def test_InvalidAdapterCallAndCalendarValues() -> None:
    """Do not coerce mappings, datetimes or backwards settlement dates."""

    with pytest.raises(TypeError, match="plan"):
        AdaptFundBreakEven(cast(Any, {}))

    with pytest.raises(TypeError, match="dates"):
        FundExitWindow(cast(Any, AT), AT.date())

    with pytest.raises(ValueError, match="precede"):
        FundExitWindow(AT.date(), (AT - DAY).date())


def test_FundDateUsesExactAllocatedCashIncludingPrincipalAndForecastPayout() -> None:
    """Preserve historical income, returned capital and projected distributions once per holding."""

    basis = replace(
        BASIS, units=2, clean_cost=Money("339.18", "RUB"),
        receipts=(ExitReceipt(AT, "posted", Money("0.01", "RUB"), Money("0.12", "RUB")),),
    )
    path = FundPrice(Quotation("169.58", "RUB"), distribution=Money("0.02", "RUB"))
    point = replace(_Point(1, path), income=FundIncome.CASH)
    projection = _Projection((point,), basis=basis)
    plan = _Plan(projection, windows=_Windows(1), horizon=1)

    with localcontext() as context:
        context.prec = 2
        scenario = AdaptFundBreakEven(plan)
        result = EstimateExitAt(scenario, 1)
        crossing = EstimateFundBreakEvenDays(plan)

    assert result.point is not None and result.point.exit_result is projection.results[0].exit
    assert result.units == 2 and result.gross_proceeds == result.net_proceeds == Money("339.16", "RUB")
    assert result.acquisition_outlay == Money("339.18", "RUB")
    assert result.point.income == Money("0.05", "RUB") and result.point.forecast_income == Money("0.04", "RUB")
    assert result.net_result == crossing.net_result == Money("0.15", "RUB"), "Principal or payout miscounted"


def test_FundDateWithUnknownSaleFeePreservesGrossOnly() -> None:
    """A missing commission cannot become free execution or hide a supplied price."""

    point = _Point(0, FundPrice(Quotation("169.60", "RUB")))
    projection = EstimateFundPath(FundScenario(scope=SCOPE, basis=BASIS, points=(point,)))
    scenario = AdaptFundBreakEven(_Plan(projection, windows=_Windows(0), horizon=0))
    result = EstimateExitAt(scenario, 0)

    assert result.status is DatedExitStatus.INSUFFICIENT_DATA and result.net_result is result.net_proceeds is None
    assert result.gross_proceeds == Money("169.60", "RUB") and result.acquisition_outlay == BASIS.clean_cost
    assert result.point and result.point.reason == FundReason.INCOMPLETE_EXIT.value


def test_FundDateKeepsPricedAllocationAndRejectsCrossPositionEvidence() -> None:
    """Retain a planned entry charge from the priced basis and prevent a changed unit count."""

    basis = replace(BASIS, at=AT, charges=OrderCharges())
    point = _Point(0, FundPrice(Quotation("170", "RUB")))
    fee = SaleFee("planned entry", Money("0.12", "RUB"))
    projection = EstimateFundPath(FundScenario(
        scope=SCOPE, basis=basis, points=(point,), entry_fees=(fee,), sale_fees=(FREE,),
    ))
    scenario = AdaptFundBreakEven(_Plan(projection, windows=_Windows(0), horizon=0))

    assert scenario.basis is not None and scenario.basis.charges.estimated_fee == fee.minimum
    assert EstimateExitAt(scenario, 0).acquisition_outlay == Money("169.71", "RUB")

    for units in (0, True, 2):
        with pytest.raises(ValueError):
            replace(scenario, basis=replace(scenario.basis, units=units))


def test_FundDateAllowsReconciledNegativeSaleProceeds() -> None:
    """A minimum charge may exceed sale cash on an explicitly priced position."""

    point = _Point(1, FundPrice(Quotation(1, "RUB")))
    projection = EstimateFundPath(FundScenario(
        scope=SCOPE, basis=BASIS, points=(point,), sale_fees=(SaleFee("minimum", Money(2, "RUB")),),
    ))
    scenario = AdaptFundBreakEven(_Plan(projection, windows=_Windows(1), horizon=1))
    result = EstimateExitAt(scenario, 1)

    assert result.net_proceeds == Money(-1, "RUB") and result.net_result == Money("-170.59", "RUB")
    assert EstimateBreakEvenDays(scenario).status is BreakEvenStatus.NO_CROSSING
