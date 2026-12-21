"""Offline controls for the chronological break-even search."""

from dataclasses import replace
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal, localcontext
from typing import Any, cast

import pytest

from tksbrokerapi.break_even import (
    BreakEvenPoint,
    BreakEvenPointStatus,
    BreakEvenReason,
    BreakEvenScenario,
    BreakEvenStatus,
    DatedExitStatus,
    EstimateBreakEvenDays,
    EstimateExitAt,
    EstimateExitHorizons,
)
from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import (
    EstimateExitProfit,
    ExitBasis,
    ExitReceipt,
    ExitSale,
)

AS_OF = date(2026, 12, 15)
CENT = Decimal("0.01")


def Cash(value: str | int | Decimal) -> Money:
    """Construct exact test cash."""

    return Money(value, "RUB")


def Point(
    day: int,
    proceeds: Any,
    costs: Any,
    income: Any = 0,
    *,
    net_result: Any = None,
    status: BreakEvenPointStatus = BreakEvenPointStatus.AVAILABLE,
    reason: str | None = None,
    limitations: tuple[str, ...] = (),
) -> BreakEvenPoint:
    """Create one T+1 candidate with explicit synthetic evidence."""

    exit_date = AS_OF + timedelta(days=day)

    return BreakEvenPoint(
        exit_date,
        exit_date + timedelta(days=1),
        None if proceeds is None else Cash(proceeds),
        None if costs is None else Cash(costs),
        None if income is None else Cash(income),
        (f"point-{day}",),
        None if net_result is None else Cash(net_result),
        status,
        reason,
        limitations,
    )


def Scenario(
    points: tuple[BreakEvenPoint, ...], *, dates: tuple[date, ...] | None = None,
    kind: InstrumentKind = InstrumentKind.BOND,
) -> BreakEvenScenario:
    """Build one named, fully offline scenario."""

    eligible = dates if dates is not None else tuple(point.exit_date for point in points)
    horizon = max(eligible, default=AS_OF)

    return BreakEvenScenario(
        "control",
        "bond-1",
        kind,
        "rub",
        AS_OF,
        horizon,
        "T+1 supplied calendar",
        "synthetic-control",
        eligible,
        points,
        ("pre-tax",),
    )


def LinearBondScenario(clean: str, coupon: str, rate: str) -> BreakEvenScenario:
    """Create the issue #378 constant-price, daily-accrual control."""

    clean_cash = Decimal(clean)
    fee = (clean_cash * Decimal(rate)).quantize(CENT, rounding=ROUND_HALF_UP)
    cost = clean_cash + fee
    daily = Decimal(coupon) / 182
    points = tuple(Point(day, clean_cash + daily * day, cost + fee) for day in range(61))

    return Scenario(points)


@pytest.mark.parametrize(
    ("clean", "coupon", "rate", "expected"),
    [
        ("992.20", "40.64", "0.003", 27),
        ("992.20", "40.64", "0.0005", 5),
        ("992.20", "40.64", "0.0004", 4),
        ("992.20", "40.64", "0.00025", 3),
        ("942.77", "29.92", "0.003", 35),
        ("942.77", "29.92", "0.0005", 6),
        ("942.77", "29.92", "0.0004", 5),
        ("942.77", "29.92", "0.00025", 3),
    ],
)
def test_LinearControls(clean: str, coupon: str, rate: str, expected: int) -> None:
    """Reproduce the eight fresh-purchase controls and reject the preceding day."""

    scenario = LinearBondScenario(clean, coupon, rate)
    result = EstimateBreakEvenDays(scenario)
    previous = scenario.points[expected - 1]

    assert result.status is BreakEvenStatus.FUTURE and result.elapsed_calendar_days == expected
    assert result.exit_date == AS_OF + timedelta(days=expected), "Wrong first eligible exit"
    assert result.settlement_date == result.exit_date + timedelta(days=1), "Settlement assumption lost"
    assert previous.proceeds is not None and previous.costs is not None
    assert previous.proceeds.amount < previous.costs.amount, "Not first"


@pytest.mark.parametrize(
    ("clean_entry", "clean_exit", "entry_accrual", "observed_accrual", "coupon", "fee", "expected"),
    [
        ("992.20", "991.76", "29.48", "29.48", "40.64", "2.98", 29),
        ("942.77", "943.20", "11.34", "11.34", "29.92", "2.83", 32),
        ("992.20", "991.76", "29.48", "29.70", "40.64", "2.98", 28),
        ("942.77", "943.20", "11.34", "11.51", "29.92", "2.83", 31),
    ],
)
def test_MovedPriceAndLaterAccrualControls(
    clean_entry: str,
    clean_exit: str,
    entry_accrual: str,
    observed_accrual: str,
    coupon: str,
    fee: str,
    expected: int,
) -> None:
    """Reproduce unchanged and later-accrual controls without a bond model dependency."""

    outlay = Decimal(clean_entry) + Decimal(entry_accrual) + Decimal(fee) * 2
    exit_base = Decimal(clean_exit) + Decimal(observed_accrual)
    daily = Decimal(coupon) / 182
    points = tuple(Point(day, exit_base + daily * day, outlay) for day in range(40))
    result = EstimateBreakEvenDays(Scenario(points))

    assert result.elapsed_calendar_days == expected
    previous = points[expected - 1]
    assert previous.proceeds is not None and previous.proceeds.amount < outlay, "Previous day crossed"


@pytest.mark.parametrize(
    ("net", "status"),
    [(1, BreakEvenStatus.PROFITABLE_NOW), (0, BreakEvenStatus.FLAT_NOW)],
)
def test_CurrentCrossing(net: int, status: BreakEvenStatus) -> None:
    """Distinguish a current profit from exact flat and retain zero elapsed days."""

    result = EstimateBreakEvenDays(Scenario((Point(0, 100 + net, 100),)))

    assert result.status is status and result.elapsed_calendar_days == 0
    assert result.exit_date == AS_OF and result.net_result == Cash(net)


def test_NonMonotonePathUsesFirstEligibleCrossing() -> None:
    """A later loss cannot erase an earlier crossing or trigger a monotone shortcut."""

    points = tuple(Point(day, proceeds, 100) for day, proceeds in enumerate((90, 101, 80, 110)))
    result = EstimateBreakEvenDays(Scenario(points))

    assert result.elapsed_calendar_days == 1 and result.net_result == Cash(1)
    assert result.evidence == ("point-1",), "Selected evidence was rewritten"


def test_CompleteNegativeHorizon() -> None:
    """A fully observed negative path proves only that no crossing exists in the horizon."""

    points = (Point(0, 90, 100), Point(2, 99, 100))
    result = EstimateBreakEvenDays(Scenario(points))

    assert result.status is BreakEvenStatus.NO_CROSSING and result.elapsed_calendar_days is None
    assert result.exit_date is None and result.net_result is None and not result.reasons
    assert result.evidence == (), "No crossing must not invent a selected observation"
    assert result.checked_evidence == tuple(point.evidence for point in points)
    assert result.limitations == ("pre-tax",)


def test_InclusiveCallerTruncatedHorizon() -> None:
    """The caller's terminal horizon remains eligible instead of being dropped."""

    points = (Point(0, 99, 100), Point(2, 100, 100))
    result = EstimateBreakEvenDays(Scenario(points))

    assert result.status is BreakEvenStatus.FUTURE
    assert result.exit_date == result.scenario.horizon_end == AS_OF + timedelta(days=2)


def test_EmptyEligibleCalendar() -> None:
    """A confirmed calendar with no eligible exits is not an unknown-data claim."""

    result = EstimateBreakEvenDays(Scenario((), dates=()))

    assert result.status is BreakEvenStatus.NO_CROSSING
    assert result.reasons == (BreakEvenReason.NO_ELIGIBLE_EXIT,)


def test_MissingEarlyPointBlocksLaterProfit() -> None:
    """A missing eligible date prevents a later profit from being called the first crossing."""

    dates = tuple(AS_OF + timedelta(days=day) for day in range(3))
    result = EstimateBreakEvenDays(Scenario((Point(0, 90, 100), Point(2, 110, 100)), dates=dates))

    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA and result.exit_date is None
    assert result.reasons == (BreakEvenReason.MISSING_EXIT_POINT,)
    assert result.blocked_date == AS_OF + timedelta(days=1)
    assert result.evidence == (), "A missing observation has no evidence to preserve"


@pytest.mark.parametrize(
    ("point", "reasons"),
    [
        (Point(0, None, None, None), {
            BreakEvenReason.MISSING_PROCEEDS, BreakEvenReason.MISSING_COSTS, BreakEvenReason.MISSING_INCOME,
        }),
        (Point(0, None, 100), {BreakEvenReason.MISSING_PROCEEDS}),
        (Point(0, 100, None), {BreakEvenReason.MISSING_COSTS}),
        (Point(0, 100, 100, None), {BreakEvenReason.MISSING_INCOME}),
    ],
)
def test_IncompletePoint(point: BreakEvenPoint, reasons: set[BreakEvenReason]) -> None:
    """Unknown components stay distinct from confirmed zero cash."""

    result = EstimateBreakEvenDays(Scenario((point, Point(1, 200, 100))))

    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA and set(result.reasons) == reasons
    assert result.blocked_date == AS_OF and result.net_result is None and result.evidence == ("point-0",)
    assert result.proceeds is point.proceeds and result.costs is point.costs and result.income is point.income


def test_AuthoritativeNetResultAvoidsDoubleCharging() -> None:
    """Use an already-net amount for the crossing while retaining all report components."""

    point = Point(0, 100, 10, net_result=0)
    result = EstimateBreakEvenDays(Scenario((point,)))

    assert result.status is BreakEvenStatus.FLAT_NOW, "Costs were applied to an already-net result"
    assert result.net_result is point.net_result and result.proceeds is point.proceeds
    assert result.costs is point.costs and result.income is point.income


def test_AuthoritativeNetDoesNotReplaceMissingComponents() -> None:
    """A known sign cannot produce the required report with unknown cash components."""

    point = Point(0, None, None, None, net_result=1)
    result = EstimateBreakEvenDays(Scenario((point,)))

    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA
    assert set(result.reasons) == {
        BreakEvenReason.MISSING_PROCEEDS,
        BreakEvenReason.MISSING_COSTS,
        BreakEvenReason.MISSING_INCOME,
    }
    assert result.net_result is None and result.blocked_date == AS_OF


def test_UnavailablePointPreservesDiagnostics() -> None:
    """Stop on an unavailable model result without flattening its evidence or limitations."""

    point = Point(
        0,
        None,
        None,
        None,
        status=BreakEvenPointStatus.UNAVAILABLE,
        reason="price path unavailable",
        limitations=("no executable quote",),
    )
    result = EstimateBreakEvenDays(Scenario((point, Point(1, 200, 100))))

    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA
    assert result.reasons == (BreakEvenReason.UNAVAILABLE_POINT,)
    assert result.point_status is point.status and result.point_reason is point.reason
    assert result.point_limitations is point.limitations
    assert result.evidence is point.evidence
    assert result.checked_evidence == (point.evidence,)


def test_SelectedIdentityIsPreserved() -> None:
    """Return the caller's exact scenario, selected components and evidence objects."""

    point = Point(0, 101, 100, limitations=("synthetic",))
    scenario = Scenario((point,))
    result = EstimateBreakEvenDays(scenario)

    assert result.scenario is scenario and result.proceeds is point.proceeds
    assert result.costs is point.costs and result.income is point.income
    assert result.evidence is point.evidence and result.point_limitations is point.limitations


def test_EarlierCrossingDoesNotNeedLaterCoverage() -> None:
    """Evidence after the first crossing cannot change its chronological proof."""

    dates = (AS_OF, AS_OF + timedelta(days=1))
    result = EstimateBreakEvenDays(Scenario((Point(0, 100, 100),), dates=dates))

    assert result.status is BreakEvenStatus.FLAT_NOW and not result.reasons


@pytest.mark.parametrize("kind", [InstrumentKind.SHARE, InstrumentKind.FUTURE, InstrumentKind.UNKNOWN])
def test_UnsupportedInstrument(kind: InstrumentKind) -> None:
    """A generic search cannot silently stand in for an unsupported instrument model."""

    result = EstimateBreakEvenDays(Scenario((Point(0, 200, 100),), kind=kind))

    assert result.status is BreakEvenStatus.UNSUPPORTED and result.net_result is None
    assert result.reasons == (BreakEvenReason.UNSUPPORTED_INSTRUMENT,)


@pytest.mark.parametrize(
    ("change", "error"),
    [
        ({"exit_date": cast(Any, datetime(2026, 12, 15))}, TypeError),
        ({"settlement_date": AS_OF - timedelta(days=1)}, ValueError),
        ({"proceeds": Cash(-1)}, ValueError),
        ({"costs": cast(Any, 1)}, ValueError),
        ({"net_result": cast(Any, Decimal("NaN"))}, TypeError),
        ({"status": cast(Any, "available")}, TypeError),
        ({"status": BreakEvenPointStatus.UNAVAILABLE}, ValueError),
        ({"reason": "not available"}, ValueError),
        ({"evidence": cast(Any, ["event"])}, ValueError),
        ({"evidence": ()}, ValueError),
        ({"evidence": (" ",)}, ValueError),
        ({"limitations": cast(Any, ["limit"])}, ValueError),
        ({"limitations": ("",)}, ValueError),
    ],
)
def test_InvalidPoint(change: dict[str, Any], error: type[Exception]) -> None:
    """Reject ambiguous dated economics before searching."""

    base = Point(0, 100, 100)

    with pytest.raises(error):
        replace(base, **change)


@pytest.mark.parametrize(
    "change",
    [
        {"name": ""},
        {"instrument_id": " "},
        {"kind": cast(Any, "bond")},
        {"currency": "RUBLE"},
        {"as_of": cast(Any, datetime(2026, 12, 15))},
        {"horizon_end": AS_OF - timedelta(days=1)},
        {"settlement_assumption": ""},
        {"source": ""},
        {"eligible_exit_dates": cast(Any, [AS_OF])},
        {"eligible_exit_dates": (AS_OF + timedelta(days=1), AS_OF)},
        {"eligible_exit_dates": (AS_OF, AS_OF)},
        {"eligible_exit_dates": (AS_OF - timedelta(days=1),)},
        {"eligible_exit_dates": (AS_OF + timedelta(days=1),)},
        {"points": cast(Any, [Point(0, 100, 100)])},
        {"points": (Point(0, 100, 100), Point(0, 101, 100))},
        {"eligible_exit_dates": (AS_OF, AS_OF + timedelta(days=1)),
         "points": (Point(1, 100, 100), Point(0, 101, 100))},
        {"eligible_exit_dates": (AS_OF, AS_OF + timedelta(days=1)),
         "points": (
             replace(Point(0, 100, 100), settlement_date=AS_OF + timedelta(days=5)),
             Point(1, 101, 100),
         )},
        {"points": (Point(1, 100, 100),)},
        {"points": (replace(Point(0, 100, 100), proceeds=Money(100, "USD")),)},
        {"points": (replace(Point(0, 100, 100), net_result=Money(1, "USD")),)},
        {"limitations": cast(Any, ["pre-tax"])},
        {"limitations": ("",)},
    ],
)
def test_InvalidScenario(change: dict[str, Any]) -> None:
    """Reject scope, calendar, currency and mutability defects."""

    with pytest.raises((TypeError, ValueError)):
        replace(Scenario((Point(0, 100, 100),)), **change)


def test_InvalidCall() -> None:
    """Do not coerce mappings into public domain values."""

    with pytest.raises(TypeError, match="scenario"):
        EstimateBreakEvenDays(cast(Any, {}))


@pytest.mark.parametrize("kind", [InstrumentKind.BOND, InstrumentKind.FUND])
@pytest.mark.parametrize("first", [100, 101])
def test_ExactDatesAreIndependentOfFirstCrossing(kind: InstrumentKind, first: int) -> None:
    """Preserve losses after positive or flat crossings and duplicate requested horizons."""

    points = tuple(Point(day, cash, 100) for day, cash in enumerate((90, first, 80, 110)))
    scenario = Scenario(points, kind=kind)
    crossing = EstimateBreakEvenDays(scenario)
    requests = (0, points[1].exit_date, 2, 3, 1)
    results = EstimateExitHorizons(scenario, requests)

    assert tuple(row.net_result for row in results) == tuple(
        Cash(amount) for amount in (-10, first - 100, -20, 10, first - 100)
    ), "First crossing was used to predict later profitability"
    assert results == tuple(EstimateExitAt(scenario, value) for value in requests), "Batch reordered dates"
    assert crossing.elapsed_calendar_days == 1 and crossing.net_result == results[1].net_result
    assert results[2].status is DatedExitStatus.AVAILABLE and not results[2].reasons
    assert results[2].scenario is scenario and results[2].point is points[2]
    assert results[2].requested_date == results[2].exit_date == points[2].exit_date
    assert results[2].settlement_date == points[2].settlement_date
    assert results[2].units is None and results[2].gross_proceeds is None, "Invented a detailed sale"


def test_DateQuerySkipsGapsWithoutRollingOrChangingTheCrossingProof() -> None:
    """Isolate a missing point from a closed date, the terminal limit and a later profit."""

    dates = tuple(AS_OF + timedelta(days=day) for day in (0, 1, 3))
    scenario = Scenario((Point(0, 90, 100), Point(3, 110, 100)), dates=dates)
    missing, closed, known, late, early = EstimateExitHorizons(scenario, (1, 2, 3, 4, AS_OF - timedelta(days=1)))

    assert missing.status is DatedExitStatus.INSUFFICIENT_DATA and missing.exit_date == dates[1]
    assert missing.reasons == (BreakEvenReason.MISSING_EXIT_POINT,) and missing.settlement_date is None
    assert closed.reasons == (BreakEvenReason.INELIGIBLE_EXIT,) and closed.exit_date is None
    assert early.reasons == late.reasons == (BreakEvenReason.OUTSIDE_HORIZON,)
    assert all(row.net_result is None for row in (missing, closed, late, early)), "Invented an unobserved profit"
    assert known.net_result == Cash(10) and EstimateBreakEvenDays(scenario).blocked_date == dates[1]
    profitable = replace(scenario, points=(Point(0, 100, 100),))

    assert EstimateExitAt(profitable, 3).net_result is None, "A later gap was filled from the crossing"
    assert EstimateBreakEvenDays(profitable).elapsed_calendar_days == 0, "A later gap erased day zero"


def test_DatedEvidenceUsesSearchDiagnosticsAndExactArithmetic() -> None:
    """Share authoritative, incomplete and unavailable component semantics across both operations."""

    unavailable = Point(0, 100, 100, status=BreakEvenPointStatus.UNAVAILABLE, reason="price stale")
    incomplete = Point(1, None, 100, net_result=999)
    exact = Point(2, "100.001", 100)
    net = Point(3, 100, 10, net_result=0)
    scenario = Scenario((unavailable, incomplete, exact, net))

    with localcontext() as context:
        context.prec = 2
        stale, missing, known, authoritative = EstimateExitHorizons(scenario, (0, 1, 2, 3))

    assert stale.point is unavailable and stale.reasons == (BreakEvenReason.UNAVAILABLE_POINT,)
    assert missing.reasons == (BreakEvenReason.MISSING_PROCEEDS,) and missing.net_result is None
    assert known.net_result == Cash("0.001"), "Ambient decimal precision changed the sign"
    assert authoritative.net_result is net.net_result, "Charges deducted twice"
    unsupported = EstimateExitAt(replace(scenario, kind=InstrumentKind.UNKNOWN), 2)

    assert unsupported.status is DatedExitStatus.UNSUPPORTED and unsupported.net_result is None


@pytest.mark.parametrize("value", [True, False, 0.0, "0", None, datetime(2026, 12, 15)])
def test_InvalidHorizonType(value: Any) -> None:
    """Never interpret a timestamp, boolean or rounded day as a calendar horizon."""

    with pytest.raises(TypeError):
        EstimateExitAt(Scenario(()), value)


def test_InvalidHorizonBoundaries() -> None:
    """Reject ambiguous containers, negative offsets and unrepresentable dates."""

    with pytest.raises(TypeError):
        EstimateExitAt(cast(Any, {}), 0)

    with pytest.raises(TypeError):
        EstimateExitHorizons(Scenario(()), cast(Any, [0]))

    for value in (-1, 10 ** 40):
        with pytest.raises(ValueError):
            EstimateExitAt(Scenario(()), value)


def test_BondDateRetainsAccrualAndPrincipalSeparateFromIncome() -> None:
    """Bind #373 clean sale, accrued interest, allocated charges and one amortization to an exact exit."""

    at = datetime(2026, 12, 15, tzinfo=UTC)
    basis = ExitBasis(
        "bond-1", InstrumentKind.BOND, 1, at - timedelta(days=2), "purchase", Cash(980),
        OrderCharges(posted_fee=Cash(2), accrued_interest=Cash(3)),
        receipts=(ExitReceipt(at - timedelta(days=1), "posted", Cash(10), Cash(300)),),
    )
    sale = ExitSale(
        "bond-1", 1, at, "supplied", Quotation(98, "percent"),
        OrderCharges(estimated_fee=Cash(1), accrued_interest=Cash(4)), nominal=Cash(700),
    )
    exit_result = EstimateExitProfit(basis, sale)
    point = replace(Point(0, 689, 985, 10), exit_result=exit_result)
    scenario = Scenario((point,))
    result = EstimateExitAt(scenario, AS_OF)

    assert result.units == 1 and result.gross_proceeds == Cash(690), "Accrual missing from gross consideration"
    assert result.net_proceeds == Cash(689) and result.acquisition_outlay == Cash(985)
    assert result.point is point and point.income == Cash(10), "Amortization reported as income"
    assert result.net_result == EstimateBreakEvenDays(scenario).net_result == Cash(14), "Principal omitted or doubled"

    for change in (
        {"proceeds": Cash(690)}, {"income": Cash(310)}, {"costs": Cash(980)}, {"net_result": Cash(314)},
        {"exit_result": replace(exit_result, sale_fee=Cash(0))},
        {"exit_date": AS_OF - timedelta(days=1)},
    ):
        with pytest.raises(ValueError):
            replace(point, **cast(Any, change))

    with pytest.raises(ValueError):
        replace(scenario, instrument_id="different-bond")

    with pytest.raises(ValueError):
        replace(scenario, kind=InstrumentKind.FUND)


def test_ForecastCapitalAndNegativeSaleCashAreDistinct() -> None:
    """Honor a larger fee than the residual sale and keep projected capital separate from coupons."""

    at = datetime(2026, 12, 15, tzinfo=UTC)
    basis = ExitBasis(
        "bond-1", InstrumentKind.BOND, 1, at, "entry", Cash(100),
        OrderCharges(posted_fee=Cash(0), accrued_interest=Cash(0)), receipts=(),
    )
    sale = ExitSale(
        "bond-1", 1, at, "quoted", Quotation(100, "percent"),
        OrderCharges(estimated_fee=Cash(2), accrued_interest=Cash(0)), nominal=Cash(1),
    )
    point = BreakEvenPoint(
        AS_OF, AS_OF, Cash(-1), Cash(100), Cash(3), ("projected",),
        exit_result=EstimateExitProfit(basis, sale), forecast_income=Cash(3), forecast_principal=Cash(99),
    )
    scenario = Scenario((point,))
    result = EstimateExitAt(scenario, 0)

    assert result.gross_proceeds == Cash(1) and result.net_proceeds == Cash(-1)
    assert result.net_result == EstimateBreakEvenDays(scenario).net_result == Cash(1), "Projected cash miscounted"

    with pytest.raises(ValueError, match="currency"):
        replace(point, forecast_principal=Money(99, "USD"))

    with pytest.raises(ValueError, match="nonnegative"):
        replace(point, forecast_income=Cash(-1))

    with pytest.raises(ValueError, match="complete"):
        replace(point, income=None, net_result=Cash(1))

    with pytest.raises(ValueError, match="complete"):
        replace(point, net_result=Cash(100))

    later = AS_OF + timedelta(days=1)
    changed = EstimateExitProfit(replace(basis, source="other slice"), replace(sale, at=at + timedelta(days=1)))
    next_point = replace(point, exit_date=later, settlement_date=later, exit_result=changed)

    with pytest.raises(ValueError, match="acquisition slice"):
        Scenario((point, next_point))


def test_PartialPayoutWithoutSaleCannotEstablishProfit() -> None:
    """Retain a known projected payout when the quote is missing without pricing the exit."""

    missing = Point(0, None, None, None, status=BreakEvenPointStatus.UNAVAILABLE, reason="price missing")
    point = replace(missing, forecast_income=Cash(3))
    result = EstimateExitAt(Scenario((point,)), 0)

    assert result.point is point and result.point.forecast_income == Cash(3)
    assert result.net_result is result.net_proceeds is None, "A partial future payout replaced missing sale cash"

    with pytest.raises(ValueError, match="allocated exit"):
        replace(Point(0, 100, 100), forecast_income=Cash(1))
