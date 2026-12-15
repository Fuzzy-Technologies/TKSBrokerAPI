"""Find the first eligible exit date from caller-supplied economics.

This module owns only the chronological search.  Instrument models, market
calendars, settlement rules, price paths, fees and cash-flow projections must
produce the immutable points supplied here.  A missing earlier eligible point
therefore prevents a later point from being described as the first crossing.
"""

from dataclasses import dataclass
from datetime import date
from decimal import Context, Inexact, InvalidOperation, Overflow, localcontext
from enum import StrEnum

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money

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
    """Why no first eligible crossing can be reported."""

    UNSUPPORTED_INSTRUMENT = "unsupported_instrument"
    NO_ELIGIBLE_EXIT = "no_eligible_exit"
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

    def __post_init__(self) -> None:
        """Reject ambiguous dates, cash signs and mutable evidence."""

        if type(self.exit_date) is not date or type(self.settlement_date) is not date:
            raise TypeError("break-even dates must be date values")

        if self.settlement_date < self.exit_date:
            raise ValueError("settlement cannot precede the eligible exit date")

        for value in (self.proceeds, self.costs, self.income):
            if value is not None and (not isinstance(value, Money) or value.amount < 0):
                raise ValueError("break-even components must be nonnegative money or unknown")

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


@dataclass(frozen=True, slots=True)
class BreakEvenScenario:
    """One fully declared search horizon and its eligible exit calendar.

    ``eligible_exit_dates`` is the caller's deterministic calendar.  The
    inclusive ``horizon_end`` must already be truncated at any instrument
    terminal or redemption boundary; this generic search does not infer one.
    ``points`` may omit a date only to represent an evidence gap, which makes
    the result insufficient unless a crossing was established earlier.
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

            for cash in (point.proceeds, point.costs, point.income, point.net_result):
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
    with localcontext(Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])):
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

            if point.status is BreakEvenPointStatus.UNAVAILABLE:
                return BreakEvenResult(
                    scenario,
                    BreakEvenStatus.INSUFFICIENT_DATA,
                    (BreakEvenReason.UNAVAILABLE_POINT,),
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

            missing = _Missing(point)

            if missing:
                return BreakEvenResult(
                    scenario,
                    BreakEvenStatus.INSUFFICIENT_DATA,
                    missing,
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

            if point.net_result is not None:
                net_result = point.net_result

            else:
                assert point.proceeds is not None and point.costs is not None and point.income is not None
                net_result = Money(
                    point.proceeds.amount + point.income.amount - point.costs.amount,
                    scenario.currency,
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
