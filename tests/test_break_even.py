"""Offline controls for the chronological break-even search."""

from dataclasses import replace
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import Any, cast

import pytest

from tksbrokerapi.break_even import (
    BreakEvenPoint,
    BreakEvenPointStatus,
    BreakEvenReason,
    BreakEvenScenario,
    BreakEvenStatus,
    EstimateBreakEvenDays,
)
from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money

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
