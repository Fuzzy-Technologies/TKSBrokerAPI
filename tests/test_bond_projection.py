"""Offline payment projections with synthetic calendars and dated controls from #370."""

from dataclasses import FrozenInstanceError, replace
from datetime import date, datetime
from decimal import Decimal, Inexact, localcontext

import pytest

from tksbrokerapi.bond_cashflows import (
    AccruedInterestObservation,
    BondMark,
    BondPayment,
    BondSchedule,
    BuildFloatingCouponEstimates,
    CouponEstimate,
    FloatingCouponRate,
    MeasureAccruedInterestChanges,
    ModelDailyBondAccrual,
    ProjectBondCashFlows,
    ProjectedPayment,
)
from tksbrokerapi.domain.money import Money, Quotation

_OPEN = date(2024, 1, 2)
_BUY = date(2024, 2, 28)
_RECORD = date(2024, 2, 29)
_FRIDAY = date(2024, 3, 1)
_PARTIAL = date(2024, 3, 4)
_RESET = date(2024, 5, 6)
_END = date(2024, 6, 3)
_AFTER = date(2024, 6, 4)
_PAR = Money(1000, "RUB")
_FIRST = BondPayment(_PARTIAL, Money(30, "RUB"), "coupon", record_date=_RECORD)
_CAPITAL = BondPayment(_PARTIAL, Money(300, "RUB"), "principal")
_LAST = BondPayment(_END, Money(21, "RUB"), "coupon", record_date=date(2024, 5, 31))
_REDEMPTION = BondPayment(_END, Money(700, "RUB"), "principal")
_FIXED = BondSchedule(
    source="synthetic/v1", observed_on=_BUY, opening_date=_OPEN, nominal=_PAR,
    maturity=_END, covered_through=_END, payments=(_REDEMPTION, _FIRST, _LAST, _CAPITAL),
)
_PENDING = replace(_LAST, amount=None, reset_date=_RESET)
_FLOATING = replace(_FIXED, payments=(_CAPITAL, _FIRST, _PENDING, _REDEMPTION))
_FORECAST = CouponEstimate(
    payment_date=_END, reset_date=_RESET, amount=Money(25, "RUB"), source="synthetic forward curve",
    vintage=_BUY, convention="supplied cash per security, ACT/365",
)


def _Project(schedule=_FIXED, **changes):
    """Price a single bond under a constant percent quote and explicit entry charges."""

    inputs = {
        "valuation": _BUY, "settlement": _BUY, "horizon": _END, "quote": Quotation(98, "percent"),
        "accrued_interest": Money("29.12", "RUB"), "fee": Money("0.30", "RUB"),
    }

    return ProjectBondCashFlows(schedule, **(inputs | changes))


def test_AmortizationRedemptionAndCostSeparation():
    """Revalue 98 percent against 1,000 then 700, preserving each payment at both dates."""

    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        plan = _Project()

    assert plan.status == "scheduled" and not plan.gaps, "A covered interval should be conclusive"
    assert plan.marks == (
        BondMark(_BUY, _PAR, Money(980, "RUB")),
        BondMark(_PARTIAL, Money(700, "RUB"), Money(686, "RUB")),
        BondMark(_END, Money(0, "RUB"), None),
    ), "Repricing reused the original nominal or quoted a redeemed bond"
    assert plan.dirty_price == Money("1009.12", "RUB"), "Dirty price must include accrual only once"
    assert plan.acquisition_outlay == Money("1009.42", "RUB"), "Entry fee must affect only outlay"
    assert [(leg.payment_date, leg.kind, leg.amount.amount) for leg in plan.cash_flows] == [
        (_PARTIAL, "coupon", 30), (_PARTIAL, "principal", 300), (_END, "coupon", 21), (_END, "principal", 700),
    ], "Same-day principal and income must remain separate"
    assert all(leg.source == _FIXED.source for leg in plan.cash_flows), "Scheduled cash lost its source"
    revised = replace(_FIXED, source="synthetic/v2", payments=tuple(reversed(_FIXED.payments)))
    assert _Project(revised).marks == plan.marks, "The order of reported rows changed the balance"
    assert plan.schedule == _FIXED and plan.schedule.payments[0] == _REDEMPTION, "Source revision was overwritten"

    with pytest.raises(FrozenInstanceError):
        plan.cash_flows[0].amount = _PAR


@pytest.mark.parametrize(("settlement", "accrual", "clean", "first_legs", "excluded"), [
    (_BUY, "29.12", 980, ["coupon", "principal"], ()),
    (_RECORD, "29.30", 980, ["coupon", "principal"], ()),
    (_FRIDAY, "29.50", 980, ["principal"], (_FIRST,)),
    (_PARTIAL, "0", 686, [], ()),
    (date(2024, 3, 5), "0.23", 686, [], ()),
])
def test_EntitlementUsesSettlementAcrossLeapDayAndWeekend(settlement, accrual, clean, first_legs, excluded):
    """Use the caller's resolved settlement date, including Monday after a Friday trade."""

    plan = _Project(settlement=settlement, accrued_interest=Money(accrual, "RUB"))
    assert [leg.kind for leg in plan.cash_flows if leg.payment_date == _PARTIAL] == first_legs, "Cutoff moved"
    assert plan.excluded == excluded, "The reason for an ex-coupon purchase was lost"
    assert plan.dirty_price == Money(Decimal(accrual) + clean, "RUB"), "Wrong entry balance or coupon reset"


def test_SettlementLagUsesTheProvidedMonday():
    """Friday's valuation cannot claim income or principal due before the Monday purchase settles."""

    plan = _Project(valuation=_FRIDAY, settlement=_PARTIAL, accrued_interest=Money(0, "RUB"))
    assert plan.dirty_price == Money(686, "RUB"), "Friday's trade date replaced Monday's settlement"
    assert [leg.amount.amount for leg in plan.cash_flows] == [21, 700], "Lag created same-day income"


def test_RepaymentReducesPrincipalEvenIfBuyerIsIneligible():
    """An earlier principal record date changes entitlement independently of the face value."""

    payment = replace(_CAPITAL, record_date=_RECORD)
    plan = _Project(replace(_FIXED, payments=(_FIRST, payment, _LAST, _REDEMPTION)), settlement=_FRIDAY)
    assert plan.excluded == (_FIRST, payment), "Both earlier record dates must be respected"
    assert plan.marks[-2].outstanding == Money(700, "RUB"), "Ineligible capital left the wrong balance"
    assert [leg.amount.amount for leg in plan.cash_flows] == [21, 700], "Past entitlement produced buyer income"


def test_ExistingHoldingAndInclusiveHorizon():
    """A valuation after settlement cannot count earlier payments again."""

    before = _Project(horizon=_FRIDAY)
    assert before.status == "scheduled" and not before.cash_flows, "Payment escaped beyond the horizon"
    assert before.marks[-1].outstanding == _PAR, "Principal changed on a record date"
    at = _Project(horizon=_PARTIAL)
    assert [leg.amount.amount for leg in at.cash_flows] == [30, 300], "Horizon must include its last day"
    held = _Project(valuation=_PARTIAL)
    assert [leg.amount.amount for leg in held.cash_flows] == [21, 700], "Valuation date cash was double counted"
    assert held.acquisition_outlay == at.acquisition_outlay, "Historical entry costs used today's nominal"


@pytest.mark.parametrize("settlement", [_END, _AFTER])
def test_RedemptionStopsValuation(settlement):
    """No clean, dirty or acquisition price can accrue to a new buyer after redemption."""

    plan = _Project(settlement=settlement, horizon=_AFTER)
    assert plan.status == "matured" and not plan.cash_flows, "A settled redemption was projected again"
    assert plan.dirty_price is None and plan.acquisition_outlay is None, "A redeemed bond was still purchasable"
    assert plan.marks[-1] == BondMark(_END, Money(0, "RUB"), None), "A post-maturity mark was generated"


def test_ForecastChangesOnlyTheMissingCoupon():
    """An explicit reset scenario can change future income without rewriting known contractual legs."""

    base = _Project(_FLOATING)
    assert base.status == "incomplete" and base.gaps == ((_END, "missing_future_reset"),), "Last coupon extrapolated"
    assert [leg.amount.amount for leg in base.cash_flows] == [30, 300, 700], "Known principal disappeared"
    first = _Project(_FLOATING, estimates=(_FORECAST,))
    second = _Project(_FLOATING, estimates=(replace(_FORECAST, amount=Money(19, "RUB")),))
    assert first.status == second.status == "assumed", "Forecast lost its provenance"
    assert first.cash_flows[-2].estimate == _FORECAST, "Estimate lost its basis or vintage"
    assert first.cash_flows[-2].source == _FORECAST.source, "Assumed payment was labelled contractual"
    assert first.cash_flows[-2].amount != second.cash_flows[-2].amount, "Scenario amount was ignored"
    assert tuple(leg for leg in second.cash_flows if leg.estimate is None) == base.cash_flows, "Known legs changed"
    assert first.marks == second.marks == base.marks, "Reset scenario changed principal"
    assert first.acquisition_outlay == second.acquisition_outlay == base.acquisition_outlay, "Entry cash changed"
    assert _Project(_FLOATING, estimates=(_FORECAST,), horizon=_PARTIAL).status == "scheduled", "Unused assumption"
    history = _Project(_FLOATING, valuation=_RESET)
    assert history.gaps == ((_END, "missing_reset_history"),), "A due fixing was labelled a future unknown"


def test_ExplicitFloatingRatePathBuildsOnlyTheMissingCouponCash():
    """Apply exact caller-supplied rate terms without changing independent legs or principal."""

    point = FloatingCouponRate(
        payment_date=_END,
        reset_date=_RESET,
        annual_rate=Quotation("5", "percent_per_annum"),
        accrual_factor=Quotation("0.5", "year_fraction"),
        principal=_PAR,
        source="synthetic rate path/v1",
        vintage=_BUY,
        convention="caller-supplied principal and ACT/365 year fraction",
    )
    estimates = BuildFloatingCouponEstimates(_FLOATING, valuation=_BUY, path=(point,))
    plan = _Project(_FLOATING, estimates=estimates)
    changed = replace(point, annual_rate=Quotation("3.8", "percent_per_annum"))
    alternative = _Project(
        _FLOATING,
        estimates=BuildFloatingCouponEstimates(_FLOATING, valuation=_BUY, path=(changed,)),
    )
    zero = replace(point, annual_rate=Quotation(0, "percent_per_annum"))
    zero_plan = _Project(
        _FLOATING,
        estimates=BuildFloatingCouponEstimates(_FLOATING, valuation=_BUY, path=(zero,)),
    )

    assert estimates == (
        CouponEstimate(
            payment_date=_END,
            reset_date=_RESET,
            amount=Money("25.000", "RUB"),
            source=point.source,
            vintage=point.vintage,
            convention=point.convention,
        ),
    ), "The supplied percentage or year-fraction unit was not applied exactly"
    assert plan.status == alternative.status == "assumed" and not plan.gaps, "The path lost assumption status"
    assert plan.cash_flows[-2].amount == Money("25", "RUB"), "The rate path produced the wrong coupon cash"
    assert alternative.cash_flows[-2].amount == Money("19", "RUB"), "A changed rate did not change its period"
    assert zero_plan.status == "assumed" and zero_plan.cash_flows[-2].amount == Money(0, "RUB")
    assert tuple(leg for leg in plan.cash_flows if leg.estimate is None) == _Project(_FLOATING).cash_flows
    assert plan.marks == alternative.marks == _Project(_FLOATING).marks, "A coupon path changed principal"


def test_FloatingRatePathCanRemainPartiallyMissing():
    """An empty or partial path leaves each unresolved reset dated and incomplete."""

    estimates = BuildFloatingCouponEstimates(_FLOATING, valuation=_BUY, path=())
    plan = _Project(_FLOATING, estimates=estimates)

    assert not estimates
    assert plan.gaps == ((_END, "missing_future_reset"),), "An absent path point became zero cash"
    assert [leg.amount.amount for leg in plan.cash_flows] == [30, 300, 700], "Known legs vanished"


@pytest.mark.parametrize("change", [
    {"annual_rate": Quotation("5", "percent")},
    {"annual_rate": Quotation("-0.1", "percent_per_annum")},
    {"accrual_factor": Quotation("0.5", "day_count")},
    {"accrual_factor": Quotation("0", "year_fraction")},
    {"principal": Money(1000, "USD")},
    {"principal": Money(0, "RUB")},
    {"payment_date": _PARTIAL},
    {"reset_date": _PARTIAL},
    {"vintage": _FRIDAY},
    {"source": ""},
    {"convention": " "},
])
def test_FloatingRatePathRejectsAmbiguousOrIneligibleEvidence(change):
    """Reject wrong units, terms and dates instead of manufacturing a coupon."""

    point = FloatingCouponRate(
        payment_date=_END,
        reset_date=_RESET,
        annual_rate=Quotation("5", "percent_per_annum"),
        accrual_factor=Quotation("0.5", "year_fraction"),
        principal=_PAR,
        source="synthetic rate path/v1",
        vintage=_BUY,
        convention="caller-supplied principal and ACT/365 year fraction",
    )

    with pytest.raises((TypeError, ValueError)):
        BuildFloatingCouponEstimates(_FLOATING, valuation=_BUY, path=(replace(point, **change),))


@pytest.mark.parametrize("path", [[object()], (object(),)])
def test_FloatingRatePathRequiresImmutableTypedPoints(path):
    """Mutable or untyped path evidence cannot become forecast cash."""

    with pytest.raises(TypeError):
        BuildFloatingCouponEstimates(_FLOATING, valuation=_BUY, path=path)


def _Accrued(
    day: date,
    amount: str | None,
    *,
    currency: str = "RUB",
    principal: str | None = "1000",
    vintage: date | None = None,
    basis: str = "provider total per security",
    convention: str = "observed, not model accrued",
    rounding: str = "provider wire precision",
) -> AccruedInterestObservation:
    """Build one synthetic sparse observation with explicit provenance."""

    return AccruedInterestObservation(
        day=day,
        currency=currency,
        amount=Money(amount, currency) if amount is not None else None,
        principal=Money(principal, currency) if principal is not None else None,
        source="synthetic accrued path/v1",
        vintage=vintage or day,
        basis=basis,
        convention=convention,
        rounding=rounding,
    )


def test_SparseAccruedInterestChangesPreserveCalendarIntervalsAndReset() -> None:
    """Compare observed totals without filling weekends, leap days or irregular periods."""

    observations = (
        _Accrued(date(2024, 2, 28), "28.000000001"),
        _Accrued(date(2024, 3, 1), "30.000000003"),
        _Accrued(date(2024, 3, 4), "0"),
        _Accrued(date(2024, 3, 14), "7.5", principal="700"),
    )
    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        changes = MeasureAccruedInterestChanges(observations)

    assert [item.elapsed_days for item in changes] == [2, 3, 10], "Sparse dates became a daily series"
    assert [item.change for item in changes] == [
        Money("2.000000002", "RUB"),
        Money("-30.000000003", "RUB"),
        Money("7.5", "RUB"),
    ], "Observed accrual changes were rounded, normalized or reset incorrectly"
    assert all(item.gap is None for item in changes)
    assert changes[-1].start.principal == Money(1000, "RUB")
    assert changes[-1].end.principal == Money(700, "RUB"), "A principal revision was overwritten"
    assert tuple(item.end for item in changes) == observations[1:], "Original observations changed"
    assert all(item.end is not original for item, original in zip(changes, observations[1:], strict=True))


def test_AccruedInterestMissingZeroAndConventionChangesStayDistinct() -> None:
    """Withhold incomparable deltas while retaining explicit zero and independent points."""

    missing = _Accrued(date(2024, 3, 1), None)
    zero = _Accrued(date(2024, 3, 4), "0")
    changed = _Accrued(date(2024, 3, 5), "1", basis="different provider basis")
    later = _Accrued(date(2024, 3, 6), "2", basis="different provider basis")
    changes = MeasureAccruedInterestChanges((missing, zero, changed, later))

    assert changes[0].change is None and changes[0].gap == "missing_amount"
    assert zero.amount == Money(0, "RUB"), "A confirmed zero became missing"
    assert changes[1].change is None and changes[1].gap == "incompatible_convention"
    assert changes[2].change == Money(1, "RUB") and changes[2].gap is None


@pytest.mark.parametrize(("cash", "first", "later", "delta"), [
    ("40.64", "29.48", "29.70", "0.22"),
    ("29.92", "11.34", "11.51", "0.17"),
])
def test_ObservedAndModeledDailyAccrualStayDistinct(cash, first, later, delta):
    """The two #370 controls have rounded one-day deltas and different full-period rates."""

    start = date(2026, 12, 15)
    end = date(2026, 12, 16)
    boundary = date(2027, 2, 3) if cash == "40.64" else date(2027, 4, 7)
    previous = date(2026, 8, 5) if cash == "40.64" else date(2026, 10, 7)
    coupon = ProjectedPayment(boundary, Money(cash, "RUB"), "coupon", "schedule/v1", None)
    observed, = MeasureAccruedInterestChanges((_Accrued(start, first), _Accrued(end, later)))

    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        model = ModelDailyBondAccrual(coupon, day=end, period_start=previous, period_end=boundary)

    assert observed.observed_daily_change == Money(delta, "RUB"), "Lost observed one-day movement"
    assert model.day == end and model.period_days == 182, "Used payment lag or a fixed year fraction"
    assert model.payment == coupon and model.daily_accrued_interest.currency == "RUB", "Lost provenance"
    assert model.daily_accrued_interest != observed.change, "Extrapolated a rounded market change"
    assert model.daily_accrued_interest.amount * model.period_days == Decimal(cash), "Coupon no longer reconciles"


def test_DailyAccrualKeepsSparseEvidenceAndIrregularPeriodsSeparate():
    """A leap day, weekend gap, reset and changed par do not imply an interpolated path."""

    changes = MeasureAccruedInterestChanges((
        _Accrued(_BUY, "5"), _Accrued(_RECORD, "6"), _Accrued(_FRIDAY, "0"),
        _Accrued(_PARTIAL, "2", principal="700"),
    ))
    assert [item.observed_daily_change for item in changes] == [
        Money(1, "RUB"), Money(-6, "RUB"), None,
    ], "A reset delta was clipped or a weekend interval became a single day"
    coupon = _Project().cash_flows[0]
    model = ModelDailyBondAccrual(coupon, day=_RECORD, period_start=_BUY, period_end=_FRIDAY)
    assert model.daily_accrued_interest == Money(15, "RUB"), "Used delayed payment instead of accrual end"

    for day in (_BUY, _PARTIAL):
        with pytest.raises(ValueError, match="period"):
            ModelDailyBondAccrual(coupon, day=day, period_start=_BUY, period_end=_FRIDAY)

    with pytest.raises(ValueError, match="coupon"):
        ModelDailyBondAccrual(_Project().cash_flows[1], day=_RECORD, period_start=_BUY, period_end=_FRIDAY)


def test_DailyAccrualRequiresConsistentForecastEvidence():
    """An explicit zero remains a forecast even after principal changes."""

    estimate = replace(_FORECAST, amount=Money(0, "RUB"))
    payment = _Project(_FLOATING, estimates=(estimate,)).cash_flows[-2]
    period = {"day": _RESET, "period_start": _PARTIAL, "period_end": _END}
    model = ModelDailyBondAccrual(payment, **period)
    assert model.daily_accrued_interest == Money(0, "RUB"), "An assumed zero disappeared"
    assert model.payment.estimate == estimate and model.payment.source == estimate.source, "Forecast lost"

    for changes in ({"source": ""}, {"amount": Money(-1, "RUB")}, {"amount": _PAR}):
        with pytest.raises(ValueError):
            ModelDailyBondAccrual(replace(payment, **changes), **period)

    # Direct callers need the same evidence checks as the full schedule projection.
    for changes in ({"convention": " "}, {"vintage": _RESET}, {"reset_date": date(2024, 6, 4)}):
        supplied = replace(estimate, **changes)

        with pytest.raises(ValueError, match="forecast"):
            ModelDailyBondAccrual(replace(payment, estimate=supplied), **period)


@pytest.mark.parametrize("observations", [
    [_Accrued(_BUY, "1")],
    (_Accrued(_BUY, "1"), object()),
    (_Accrued(_BUY, "1"), _Accrued(_BUY, "2")),
    (_Accrued(_FRIDAY, "1"), _Accrued(_BUY, "2")),
    (_Accrued(_BUY, "1"), _Accrued(_FRIDAY, "2", currency="USD")),
])
def test_AccruedInterestPathRejectsMutableUntypedOrAmbiguousOrder(observations) -> None:
    """Do not sort, coerce or combine malformed sparse evidence."""

    with pytest.raises((TypeError, ValueError)):
        MeasureAccruedInterestChanges(observations)


def test_AccruedInterestChangeRejectsLossOfExactDecimalEvidence() -> None:
    """Never round an observed delta to the model's explicit precision boundary."""

    observations = (
        _Accrued(_BUY, "0"),
        _Accrued(_FRIDAY, "8" * 81),
    )

    with pytest.raises(Inexact):
        MeasureAccruedInterestChanges(observations)


@pytest.mark.parametrize("field,value", [
    ("amount", Money(-5, "RUB")),
    ("amount", Money(5, "USD")),
    ("day", datetime(2024, 2, 28)),
    ("source", ""),
    ("principal", Money(0, "RUB")),
])
def test_AccruedInterestPathRevalidatesExactForgedObjects(field, value) -> None:
    """Do not trust an exact frozen instance whose constructor was bypassed."""

    valid = _Accrued(_BUY, "1")
    forged = object.__new__(AccruedInterestObservation)

    for name in (
        "day", "currency", "amount", "principal", "source", "vintage",
        "basis", "convention", "rounding",
    ):
        object.__setattr__(forged, name, getattr(valid, name))

    object.__setattr__(forged, field, value)

    with pytest.raises((TypeError, ValueError)):
        MeasureAccruedInterestChanges((valid, forged))


@pytest.mark.parametrize("change", [
    {"day": datetime(2024, 2, 28)},
    {"vintage": _OPEN},
    {"currency": "RUBLE"},
    {"amount": Money("-0.000000001", "RUB")},
    {"amount": Money(1, "USD")},
    {"principal": Money(0, "RUB")},
    {"principal": Money(1, "USD")},
    {"source": ""},
    {"source": " synthetic "},
    {"basis": " "},
    {"convention": ""},
    {"rounding": ""},
])
def test_AccruedInterestObservationRejectsInvalidEvidence(change) -> None:
    """Reject wrong dates, currencies, signs and missing provenance at construction."""

    with pytest.raises((TypeError, ValueError)):
        replace(_Accrued(_BUY, "1"), **change)


def test_ExplicitZeroCouponPreservesTheScheduledLeg():
    """Only principal carries value in this schedule. Known zero coupons still have evidence."""

    zero = Money(0, "RUB")
    coupon = replace(_LAST, amount=zero)
    plan = _Project(replace(_FIXED, payments=(_CAPITAL, coupon, _REDEMPTION)))
    principal_only = _Project(replace(_FIXED, payments=(_CAPITAL, _REDEMPTION)), accrued_interest=zero)

    assert principal_only.cash_flows == plan.positive_cash_flows, "The same positive principal legs should be priced"
    assert principal_only.cash_flows != plan.cash_flows, "Absence of coupon rows must remain distinct from a known zero"
    assert plan.status == "scheduled" and not plan.gaps, "A contractual zero was treated as a missing amount"
    assert plan.cash_flows[1].amount == zero and plan.cash_flows[1].kind == "coupon", "Zero coupon was discarded"
    assert plan.cash_flows[1].estimate is None and plan.cash_flows[1].source == _FIXED.source, "Wrong provenance"
    assert plan.positive_cash_flows == (plan.cash_flows[0], plan.cash_flows[2]), "A zero coupon reached pricing"
    assert [leg.amount.amount for leg in plan.positive_cash_flows] == [300, 700], "Principal changed with coupon cash"
    assert plan.marks == _Project().marks, "A zero coupon changed outstanding principal"


def test_ZeroResetRetainsItsForecastAndDoesNotMaskMissingEvidence():
    """A supplied zero fixing resolves only its coupon and remains an assumption even after filtering."""

    missing = _Project(_FLOATING)
    estimate = replace(_FORECAST, amount=Money(0, "RUB"))
    plan = _Project(_FLOATING, estimates=(estimate,))

    assert missing.gaps == ((_END, "missing_future_reset"),), "An absent estimate was treated as zero"
    assert plan.status == "assumed" and not plan.gaps, "A zero estimate lost its assumption status"
    assert plan.cash_flows[-2].estimate == estimate, "The zero forecast lost its source or vintage"
    assert plan.cash_flows[-2].amount == estimate.amount, "The explicit zero forecast was replaced"
    assert plan.positive_cash_flows == missing.cash_flows, "Discounting should include all other legs exactly once"
    assert plan.marks == missing.marks and plan.acquisition_outlay == missing.acquisition_outlay, "History changed"


@pytest.mark.parametrize(("leg", "amount"), [(_CAPITAL, 0), (_CAPITAL, -1), (_FIRST, -1)])
def test_NonpositivePrincipalAndNegativeCouponsRemainInvalid(leg, amount):
    """Allow zero only for coupons and costs, keeping capital repayments strictly positive."""

    schedule = replace(_FIXED, payments=(replace(leg, amount=Money(amount, "RUB")), _REDEMPTION))

    with pytest.raises(ValueError, match="positive principal"):
        _Project(schedule)


@pytest.mark.parametrize(("schedule", "gap"), [
    (replace(_FIXED, maturity=None, payments=(_FIRST, _CAPITAL)), (None, "unknown_maturity")),
    (replace(_FIXED, payments=(_FIRST, _CAPITAL, _LAST)), (_END, "missing_redemption")),
    (replace(_FIXED, payments=(_FIRST, _CAPITAL), covered_through=_PARTIAL), (_PARTIAL, "incomplete_calendar")),
    (replace(_FIXED, payments=(_CAPITAL, replace(_LAST, amount=None), _REDEMPTION)), (_END, "missing_coupon_amount")),
    (replace(_FIXED, payments=(_CAPITAL, replace(_LAST, record_date=None), _REDEMPTION)),
     (_END, "unknown_record_date")),
    (replace(_FIXED, payments=(_FIRST, replace(_CAPITAL, amount=None), _REDEMPTION)), (_PARTIAL, "missing_repayment")),
])
def test_UnknownTermsRetainKnownLegs(schedule, gap):
    """Never infer maturity, entitlement or redemption from a calendar gap."""

    plan = _Project(schedule)
    assert plan.status == "incomplete" and plan.gaps == (gap,), "Missing evidence had no dated explanation"
    assert plan.cash_flows, "An independent known leg disappeared"


def test_AmendedScheduleIsUsableOnlyFromItsObservationDate():
    """A later revision changes future principal without mutating the original schedule."""

    larger = replace(_CAPITAL, amount=Money(400, "RUB"))
    smaller = replace(_REDEMPTION, amount=Money(600, "RUB"))
    revision = replace(
        _FIXED, source="synthetic/v2", observed_on=_FRIDAY, payments=(_FIRST, larger, _LAST, smaller),
    )

    with pytest.raises(ValueError, match="valuation"):
        _Project(revision)

    revised = _Project(revision, valuation=_FRIDAY)
    original = _Project(valuation=_FRIDAY)
    assert revised.schedule == revision and original.schedule == _FIXED, "Schedule revisions were mixed"
    assert revised.marks[-2].clean_price == Money(588, "RUB"), "Unchanged quote ignored amended principal"
    assert original.marks[-2].clean_price == Money(686, "RUB"), "The amendment overwrote the earlier balance"
    assert original.dirty_price == revised.dirty_price, "An amendment rewrote an unaffected entry price"


def test_ExactForeignDenominationWithoutAccrual():
    """A single non-RUB denomination is valid. Missing accrual cannot be treated as zero."""

    face = Money("100.000000001", "USD")
    capital = BondPayment(_PARTIAL, Money("0.000000001", "USD"), "principal")
    redemption = BondPayment(_END, Money(100, "USD"), "principal")
    schedule = replace(_FIXED, nominal=face, payments=(capital, redemption))
    plan = _Project(schedule, accrued_interest=None, fee=Money(0, "USD"))
    assert plan.marks[0].clean_price == Money("98.00000000098", "USD"), "Quote conversion rounded a nano"
    assert plan.marks[1].clean_price == Money(98, "USD"), "Repayment disappeared in rounding"
    assert plan.dirty_price is None and plan.acquisition_outlay is None, "A missing accrual became zero"


def test_PriceIsIndependentOfTheResolvedCalendar():
    """No entry price or cost is required for a calendar of known obligations."""

    plan = _Project(quote=None, accrued_interest=None, fee=None)
    assert plan.cash_flows == _Project().cash_flows, "Missing price changed cash flows"
    assert all(mark.clean_price is None for mark in plan.marks), "An omitted quote became a cash price"
    assert plan.dirty_price is None and plan.acquisition_outlay is None, "Missing cash became a zero"


def test_InconsistentPrincipalCannotHideBehindTheHorizonOrMissingEvidence():
    """A later known overpayment invalidates the supplied schedule even over a short horizon."""

    too_much = replace(_REDEMPTION, amount=Money("700.000000001", "RUB"))

    with pytest.raises(ValueError, match="principal"):
        _Project(replace(_FIXED, payments=(_CAPITAL, too_much)), horizon=_FRIDAY)

    with pytest.raises(ValueError, match="principal"):
        _Project(replace(_FIXED, payments=(replace(_CAPITAL, amount=None), replace(_REDEMPTION, amount=_PAR))))


def test_FutureRepaymentsBeforeEntryAreNotHistorical():
    """A proposed later settlement still depends on principal changes after valuation."""

    schedule = replace(_FIXED, payments=(replace(_CAPITAL, amount=None), _REDEMPTION))
    plan = _Project(schedule, valuation=_FRIDAY, settlement=_PARTIAL)
    assert plan.gaps == ((_PARTIAL, "missing_repayment"),), "Forecast gap was reported as missing history"
    assert plan.dirty_price is None, "Missing future balance allowed an entry price"


def test_ReportedPrincipalCannotSupplyAnUnknownMaturity():
    """Keep the supplied cash even when the instrument terms omit the maturity date."""

    plan = _Project(replace(_FIXED, maturity=None))
    assert plan.gaps == ((None, "unknown_maturity"),), "A payment manufactured a maturity date"
    assert plan.cash_flows == _Project().cash_flows, "A known capital payment was discarded"


def test_HistoricalBalanceIsNeverBackfilled():
    """Missing entry history and a missing past reduction must remain visible."""

    late = replace(_FIXED, observed_on=_FRIDAY, opening_date=_FRIDAY)
    entry = _Project(late, valuation=_FRIDAY)
    assert entry.gaps == ((_BUY, "missing_principal_history"),), "Used a later nominal at settlement"
    assert entry.dirty_price is None and entry.acquisition_outlay is None, "Fabricated an entry price"
    gap = replace(_FIXED, payments=(replace(_CAPITAL, amount=None), _LAST, _REDEMPTION))
    later = _Project(gap, valuation=_PARTIAL)
    assert later.gaps == ((_PARTIAL, "missing_principal_history"),), "Missing reduction treated as zero"
    assert later.marks[-2].clean_price is None, "An unknown outstanding balance was priced"


@pytest.mark.parametrize(("start", "end", "cash", "price", "accrual", "dirty", "days"), [
    (date(2026, 8, 5), date(2027, 2, 3), "40.64", "99.220", "29.48", "1021.68", [50]),
    (date(2026, 10, 7), date(2027, 10, 6), "29.92", "94.277", "11.34", "954.11", [113, 295]),
])
def test_DatedOfzExamples(start, end, cash, price, accrual, dirty, days):
    """Replay #370 with synthetic record dates granting the specified entitlement."""

    buy = date(2026, 12, 15)
    dates = [end] if len(days) == 1 else [date(2027, 4, 7), end]
    coupons = tuple(BondPayment(day, Money(cash, "RUB"), "coupon", record_date=buy) for day in dates)
    schedule = BondSchedule(
        source="issue-370/control", observed_on=buy, opening_date=start, nominal=_PAR,
        maturity=end, covered_through=end, payments=(*coupons, BondPayment(end, _PAR, "principal")),
    )
    plan = ProjectBondCashFlows(
        schedule, valuation=buy, settlement=buy, horizon=end, quote=Quotation(price, "percent"),
        accrued_interest=Money(accrual, "RUB"),
    )
    assert plan.dirty_price == Money(dirty, "RUB") and plan.acquisition_outlay is None, "A missing fee became zero"
    assert [(leg.payment_date - buy).days for leg in plan.cash_flows] == [*days, days[-1]], "Missing final leg"
    assert [leg.amount.amount for leg in plan.cash_flows] == [Decimal(cash)] * len(days) + [1000], "OFZ cash changed"


@pytest.mark.parametrize("changes", [
    {"quote": Quotation(98, "RUB")}, {"quote": Quotation(0, "percent")}, {"horizon": _OPEN},
    {"valuation": _OPEN}, {"settlement": datetime(2024, 2, 28)}, {"fee": Money(-1, "RUB")},
    {"accrued_interest": Money(1, "EUR")}, {"fee": Money(1, "USD")},
    {"estimates": [_FORECAST]}, {"estimates": ("missing",)}, {"estimates": (_FORECAST, _FORECAST)},
    {"estimates": (replace(_FORECAST, vintage=_FRIDAY),)}, {"estimates": (replace(_FORECAST, convention=""),)},
    {"estimates": (replace(_FORECAST, source=" "),)}, {"estimates": (replace(_FORECAST, amount=Money(1, "GBP")),)},
    {"estimates": (replace(_FORECAST, amount=Money(-1, "RUB")),)},
    {"estimates": (replace(_FORECAST, payment_date=_PARTIAL),)},
    {"estimates": (replace(_FORECAST, reset_date=_PARTIAL),)},
])
def test_IncompatibleScenarioEvidence(changes):
    """No mixing of denominations, mutable assumptions, future vintages or unqualified dates."""

    with pytest.raises((TypeError, ValueError)):
        _Project(_FLOATING, **changes)


@pytest.mark.parametrize("changes", [
    {"source": ""}, {"nominal": Money(0, "RUB")}, {"payments": []}, {"payments": (None,)},
    {"maturity": _OPEN}, {"covered_through": _OPEN}, {"payments": (_FIRST, _FIRST)},
    {"payments": (replace(_FIRST, amount=Money(1, "EUR")),)}, {"payments": (replace(_CAPITAL, amount=_PAR),)},
    {"payments": (replace(_LAST, reset_date=_RESET),)}, {"payments": (replace(_LAST, record_date=_AFTER),)},
    {"payments": (replace(_LAST, kind="put"),)}, {"payments": (replace(_CAPITAL, reset_date=_RECORD),)},
    {"payments": (replace(_LAST, payment_date=_AFTER),), "covered_through": _AFTER},
    {"maturity": None, "payments": (replace(_CAPITAL, amount=_PAR), _LAST)},
])
def test_ContradictoryOrAmbiguousTerms(changes):
    """Unresolved exercise rights, impossible dates and duplicate obligations require upstream evidence."""

    with pytest.raises((TypeError, ValueError)):
        _Project(replace(_FIXED, **changes))


@pytest.mark.parametrize("changes", [
    {"amount": Money(0, "RUB")}, {"record_date": _RECORD}, {"reset_date": _BUY}, {"date_disputed": 1},
])
def test_DisputedDateCannotCarryTerms(changes: dict[str, object]) -> None:
    """Keep ambiguous dates diagnostic even if a caller supplies a known zero."""

    marker = BondPayment(_PARTIAL, None, "coupon", date_disputed=True)

    with pytest.raises((TypeError, ValueError), match="disput"):
        _Project(replace(_FIXED, payments=(replace(marker, **changes),)))


def test_DisputedDatesOnlyAffectDependentCashAndPrices() -> None:
    """A past coupon expires, while a past repayment can still change today's principal."""

    coupon = BondPayment(_PARTIAL, None, "coupon", date_disputed=True)
    capital = BondPayment(_PARTIAL, None, "principal", date_disputed=True)
    schedule = replace(_FIXED, payments=(coupon, capital, _LAST, _REDEMPTION))
    early = _Project(schedule, horizon=_FRIDAY)
    held = _Project(schedule, valuation=_PARTIAL)

    assert early.status == "scheduled" and not early.gaps, "Events outside the horizon blocked valuation"
    assert held.gaps == ((_PARTIAL, "conflicting_principal_date"),), "The old coupon affected future income"
    assert held.marks[-2].outstanding is None, "Disputed amortization left a known balance"
    assert [leg.amount.amount for leg in held.cash_flows] == [21, 700], "Known legs vanished after a dispute"
