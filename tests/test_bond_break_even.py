"""Exercise the dated bond adapter using synthetic evidence and the #378 controls."""

from dataclasses import replace
from datetime import UTC, date, datetime, time, timedelta
from decimal import ROUND_HALF_UP, Decimal, Inexact, localcontext
from typing import Any

import pytest

from tksbrokerapi.bond_break_even import (
    AdaptBondBreakEven,
    BondBreakEvenPlan,
    BondBreakEvenPoint,
    BondExitWindow,
    EstimateBondBreakEvenDays,
)
from tksbrokerapi.bond_cashflows import BondPayment, BondSchedule, CouponEstimate
from tksbrokerapi.break_even import (
    BreakEvenStatus,
    DatedExitStatus,
    EstimateBreakEvenDays,
    EstimateExitAt,
    EstimateExitHorizons,
)
from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import ExitBasis, ExitReceipt, ExitSale, SaleFee
from tksbrokerapi.ledger import MeasurePerformance

BUY = date(2026, 12, 15)
FRIDAY = date(2026, 12, 18)
CUT = date(2026, 12, 21)
END = date(2027, 2, 3)
DAY = timedelta(days=1)
ZERO = Money(0, "RUB")
PAR = Money(1000, "RUB")
COUPON = BondPayment(CUT, Money(40, "RUB"), "coupon", record_date=FRIDAY - DAY)
REDUCTION = BondPayment(CUT, Money(300, "RUB"), "principal")
REDEMPTION = BondPayment(END, Money(700, "RUB"), "principal")
SCHEDULE = BondSchedule(
    source="calendar/v1", observed_on=BUY, opening_date=BUY, nominal=PAR,
    maturity=END, covered_through=END, payments=(COUPON, REDUCTION, REDEMPTION),
)
BASIS = ExitBasis(
    "bond", InstrumentKind.BOND, 1, datetime.combine(BUY, time(), UTC), "allocation", PAR,
    OrderCharges(estimated_fee=Money(3, "RUB"), accrued_interest=Money(30, "RUB")), (),
)
TERMINAL = BondExitWindow(END, END, redemption=True)


def Sale(day: date, *, quote: str = "98", fee: Money | None = ZERO, accrued: Money | None = ZERO) -> ExitSale:
    """Quote one scenario in percent with explicit charges allocated to the full order."""

    return ExitSale(
        "bond", 1, datetime.combine(day, time(12), UTC), "bid", Quotation(quote, "percent"),
        OrderCharges(estimated_fee=fee, accrued_interest=accrued),
    )


def Plan(*windows: BondExitWindow) -> BondBreakEvenPlan:
    """Bind the supplied eligible calendar to one per-bond schedule."""

    return BondBreakEvenPlan(
        basis=BASIS, schedule=SCHEDULE, valuation=BUY, entry_settlement=BUY, horizon_end=END,
        name="explicit exits", settlement_assumption="supplied dates", source="fixture", eligible_exits=windows,
    )


def test_RedemptionCrossesAfterAmortizationWithoutASale() -> None:
    """Reconcile proceeds on each date including a Friday trade with a Monday settlement."""

    plan = Plan(
        BondExitWindow(BUY, BUY, Sale(BUY, accrued=Money(30, "RUB"))),
        BondExitWindow(FRIDAY, CUT, Sale(FRIDAY, fee=Money(1, "RUB"))),
        TERMINAL,
    )

    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        scenario = AdaptBondBreakEven(plan)
        before, partial, final = EstimateExitHorizons(scenario, (0, FRIDAY, END))
        result = EstimateBondBreakEvenDays(plan)

    assert before.net_result == Money(-23, "RUB"), "Paid entry accrual twice"
    assert partial.gross_proceeds == Money(686, "RUB") and partial.net_proceeds == Money(685, "RUB")
    assert partial.settlement_date == CUT and partial.net_result == Money(-8, "RUB"), "Lost holiday settlement"
    assert partial.point and partial.point.forecast_principal == Money(300, "RUB")
    assert isinstance(final.point, BondBreakEvenPoint) and final.point.exit_result is None, "Invented a sale"
    assert final.gross_proceeds is final.net_proceeds is None and final.acquisition_outlay == Money(1033, "RUB")
    assert final.point.horizon.posted_principal == ZERO and final.point.horizon.projected_principal == PAR
    assert result.income == Money(40, "RUB") and result.proceeds == PAR, "Principal became income"
    assert final.net_result == result.net_result == Money(7, "RUB"), "Lost or duplicated terminal cash"
    assert result.exit_date == result.settlement_date == END and result.elapsed_calendar_days == 50


def test_HeldPositionUsesPostedReceiptsAndEntryCostsOnce() -> None:
    """Neither a past coupon nor a posted capital reduction can reappear in the projection."""

    receipt = ExitReceipt(datetime.combine(CUT, time(), UTC), "ledger", Money(80, "RUB"), Money(600, "RUB"))
    charges = OrderCharges(posted_fee=ZERO, estimated_fee=Money(12, "RUB"), accrued_interest=Money(60, "RUB"))
    basis = replace(BASIS, units=2, clean_cost=Money(2000, "RUB"), charges=charges, receipts=(receipt,))
    sale = replace(Sale(CUT, fee=Money(1, "RUB")), units=2)
    plan = replace(Plan(BondExitWindow(CUT, CUT, sale), TERMINAL), basis=basis, valuation=CUT)
    scenario = AdaptBondBreakEven(plan)
    now, final = EstimateExitHorizons(scenario, (0, END))
    assert now.units == 2 and now.net_result == Money(-9, "RUB"), "Multiplied fees or replayed the coupon"
    assert final.net_result == Money(20, "RUB") and final.acquisition_outlay == Money(2060, "RUB")
    assert isinstance(final.point, BondBreakEvenPoint) and final.point.horizon.posted_principal == receipt.principal
    assert final.point.horizon.projected_principal == Money(1400, "RUB"), "Duplicated amortization"
    assert EstimateBreakEvenDays(scenario).elapsed_calendar_days == (END - CUT).days, "Used acquisition date"


def test_EntitlementsGapsAndNonmonotoneExits() -> None:
    """A detached coupon waits for payment and missing earlier bids block only the search."""

    flat = BondExitWindow(FRIDAY, FRIDAY, Sale(FRIDAY, quote="103.3"))
    loss = BondExitWindow(CUT, CUT, Sale(CUT))
    plan = Plan(BondExitWindow(BUY, BUY), flat, loss, TERMINAL)
    path = AdaptBondBreakEven(plan)
    earlier, exact, later = EstimateExitHorizons(path, (0, FRIDAY, CUT))
    assert earlier.status is DatedExitStatus.INSUFFICIENT_DATA and earlier.net_result is None
    assert isinstance(exact.point, BondBreakEvenPoint) and exact.point.horizon.pending_entitlements == (COUPON,)
    assert exact.net_result == ZERO and later.net_result == Money(-7, "RUB"), "Premature income or extrapolation"
    assert EstimateBreakEvenDays(path).blocked_date == BUY, "An earlier unknown bid became a proven loss"
    assert EstimateBondBreakEvenDays(Plan(flat, BondExitWindow(CUT, CUT))).exit_date == FRIDAY


def test_MissingResetAndExplicitRevision() -> None:
    """A future reset can change subsequent forecasts without changing prior observations."""

    reset = replace(COUPON, amount=None, reset_date=FRIDAY)
    schedule = replace(SCHEDULE, payments=(reset, REDUCTION, REDEMPTION))
    plan = replace(Plan(BondExitWindow(BUY, BUY, Sale(BUY)), TERMINAL), schedule=schedule)
    gap = EstimateBondBreakEvenDays(plan)
    assert gap.blocked_date == END and gap.point_reason == "missing_future_reset" and gap.net_result is None
    estimate = CouponEstimate(
        payment_date=CUT, reset_date=FRIDAY, amount=Money(39, "RUB"), vintage=BUY,
        source="reset/v1", convention="per security",
    )
    first = AdaptBondBreakEven(replace(plan, estimates=(estimate,)))
    other = AdaptBondBreakEven(replace(plan, estimates=(replace(estimate, amount=Money(30, "RUB")),)))
    assert first.points[0] == other.points[0], "A future estimate revised historical evidence"
    assert EstimateBreakEvenDays(first).net_result == Money(6, "RUB") and estimate.source in first.points[-1].evidence
    assert EstimateBreakEvenDays(other).status is BreakEvenStatus.NO_CROSSING


@pytest.mark.parametrize("window", [
    BondExitWindow(BUY, BUY, Sale(BUY, fee=None)), BondExitWindow(BUY, BUY, Sale(BUY, accrued=None)),
    BondExitWindow(END, END),
])
def test_MissingSaleOrChargesNeverBecomeImplicitCash(window: BondExitWindow) -> None:
    """A date at maturity alone is insufficient to request terminal payment."""

    result = EstimateBondBreakEvenDays(Plan(window))
    assert result.status is BreakEvenStatus.INSUFFICIENT_DATA and result.net_result is None


def test_UncertainRedemptionCannotSupplyTheCrossing() -> None:
    """An unconfirmed final balance or incomplete posted history withholds P&L."""

    partial = replace(SCHEDULE, payments=(COUPON, REDUCTION))
    gap = EstimateBondBreakEvenDays(replace(Plan(TERMINAL), schedule=partial))
    assert gap.point_reason == "missing_redemption" and gap.net_result is None
    assert gap.proceeds is None, "A partial repayment became final redemption proceeds"
    unknown = replace(Plan(TERMINAL), basis=replace(BASIS, receipts=None))
    assert EstimateExitAt(AdaptBondBreakEven(unknown), END).status is DatedExitStatus.INSUFFICIENT_DATA
    incomplete = replace(BASIS, charges=OrderCharges(posted_fee=ZERO))
    result = EstimateBondBreakEvenDays(replace(Plan(TERMINAL), basis=incomplete))
    assert result.point_reason == "missing_entry_costs" and result.costs is None, "Missing accrual became zero"


def test_RedemptionAtValuationUsesOnlyRecordedCash() -> None:
    """An issuer schedule cannot establish a personal receipt on its payment date."""

    plan = replace(Plan(TERMINAL), valuation=END)
    missing = EstimateExitAt(AdaptBondBreakEven(plan), 0)
    assert missing.net_result == Money(-1033, "RUB"), "Scheduled cash was silently posted"
    paid = ExitReceipt(datetime.combine(END, time(), UTC), "statement", Money(40, "RUB"), PAR)
    posted = replace(plan, basis=replace(BASIS, receipts=(paid,)))
    assert EstimateBondBreakEvenDays(posted).net_result == Money(7, "RUB"), "Payment counted twice"


def test_TerminalEvidenceCannotBeRelabeledOrRepriced() -> None:
    """A redemption has the same allocation and reconciliation requirements as a live sale."""

    scenario = AdaptBondBreakEven(Plan(TERMINAL))
    point, = scenario.points

    with pytest.raises(ValueError):
        replace(scenario, instrument_id="another", basis=replace(BASIS, instrument_id="another"))

    with pytest.raises(ValueError):
        replace(point, proceeds=Money(999, "RUB"), income=Money(41, "RUB"))

    for field in ("proceeds", "costs", "income", "net_result"):
        changes: dict[str, Any] = {field: Money(999, "RUB")}

        with pytest.raises(ValueError):
            replace(point, **changes)


@pytest.mark.parametrize("changes", [
    {"holding": MeasurePerformance("RUB", Decimal(1033), Decimal(5000))},
    {"projected_principal": Money(1000, "USD")},
    {"projected_income": Money(40, "USD")},
    {"posted_principal": Money(0, "USD")},
    {"posted_income": Money(0, "USD")},
])
def test_RejectTamperedHorizonCash(changes: dict[str, Any]) -> None:
    """Neither a matching forged result nor equal amounts in another currency may pass."""

    path = AdaptBondBreakEven(Plan(TERMINAL))
    point, = path.points
    assert isinstance(point, BondBreakEvenPoint)
    changed = replace(point.horizon, **changes)
    net = Money(3967, "RUB") if "holding" in changes else point.net_result

    with pytest.raises(ValueError):
        altered = replace(point, horizon=changed, net_result=net)
        EstimateBreakEvenDays(replace(path, points=(altered,)))


def test_RejectReallocatedAmortizationAtRedemption() -> None:
    """Even a balanced total cannot move a posted repayment into the scheduled balance."""

    receipt = ExitReceipt(datetime.combine(CUT, time(), UTC), "ledger", Money(40, "RUB"), Money(300, "RUB"))
    plan = replace(Plan(TERMINAL), valuation=CUT, basis=replace(BASIS, receipts=(receipt,)))
    point, = AdaptBondBreakEven(plan).points
    assert isinstance(point, BondBreakEvenPoint) and point.net_result == Money(7, "RUB")
    altered = replace(point.horizon, posted_principal=ZERO, projected_principal=PAR)

    with pytest.raises(ValueError):
        replace(point, horizon=altered)


@pytest.mark.parametrize("changes", [
    {"basis": replace(BASIS, charges=OrderCharges(estimated_fee=Money(1, "USD"), accrued_interest=ZERO))},
    {"basis": replace(BASIS, at=BASIS.at + DAY)},
    {"basis": replace(BASIS, receipts=(ExitReceipt(BASIS.at, "early", ZERO, PAR),))},
    {"schedule": replace(SCHEDULE, payments=(COUPON, COUPON))},
    {"eligible_exits": (BondExitWindow(BUY, END + DAY),)},
    {"eligible_exits": (BondExitWindow(BUY, END),)},
])
def test_MissingQuoteNeverBypassesEvidenceChecks(changes: dict[str, Any]) -> None:
    """Validate the calendar, principal and purchase history even without an exit price."""

    plan = replace(Plan(BondExitWindow(BUY, BUY)), **changes)

    with pytest.raises(ValueError):
        AdaptBondBreakEven(plan)


@pytest.mark.parametrize("changes", [
    {"exit_date": BASIS.at}, {"redemption": 1}, {"settlement_date": END - DAY},
    {"sale": Sale(END)}, {"settlement_date": END + DAY},
])
def test_RejectAmbiguousRedemptionWindows(changes: dict[str, Any]) -> None:
    """Keep settlement explicit and prevent an assumed simultaneous sale."""

    with pytest.raises((ValueError, TypeError)):
        replace(TERMINAL, **changes)


@pytest.mark.parametrize("changes", [
    {"estimates": []}, {"schedule": None}, {"valuation": BASIS.at},
    {"horizon_end": END + DAY}, {"entry_settlement": BUY + DAY},
    {"basis": replace(BASIS, kind=InstrumentKind.FUND)}, {"eligible_exits": []},
    {"eligible_exits": (BondExitWindow(FRIDAY, CUT), BondExitWindow(FRIDAY + DAY, FRIDAY + DAY))},
    {"eligible_exits": (BondExitWindow(FRIDAY, FRIDAY, redemption=True),)},
    {"eligible_exits": (BondExitWindow(BUY, BUY, replace(Sale(BUY), instrument_id="other")),)},
])
def test_RejectMixedScopeAndContradictoryCalendars(changes: dict[str, Any]) -> None:
    """Reject a settlement regression even when both affected dates lack quotes."""

    with pytest.raises((ValueError, TypeError)):
        AdaptBondBreakEven(replace(Plan(BondExitWindow(BUY, BUY, Sale(BUY))), **changes))


@pytest.mark.parametrize("entry,quote,accrual,observed,coupon,rate,days", [
    ("992.20", "99.220", "29.48", "29.48", "40.64", "0.003", 27),
    ("992.20", "99.220", "29.48", "29.48", "40.64", "0.0005", 5),
    ("992.20", "99.220", "29.48", "29.48", "40.64", "0.0004", 4),
    ("992.20", "99.220", "29.48", "29.48", "40.64", "0.00025", 3),
    ("942.77", "94.277", "11.34", "11.34", "29.92", "0.003", 35),
    ("942.77", "94.277", "11.34", "11.34", "29.92", "0.0005", 6),
    ("942.77", "94.277", "11.34", "11.34", "29.92", "0.0004", 5),
    ("942.77", "94.277", "11.34", "11.34", "29.92", "0.00025", 3),
    ("992.20", "99.176", "29.48", "29.48", "40.64", "0.003", 29),
    ("942.77", "94.320", "11.34", "11.34", "29.92", "0.003", 32),
    ("992.20", "99.176", "29.48", "29.70", "40.64", "0.003", 28),
    ("942.77", "94.320", "11.34", "11.51", "29.92", "0.003", 31),
])
def test_ControlDateAndPreviousDay(
    entry: str, quote: str, accrual: str, observed: str, coupon: str, rate: str, days: int,
) -> None:
    """Use the supplied #378 linear price and accrual path before any cash payment."""

    fee = Money((Decimal(entry) * Decimal(rate)).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP), "RUB")
    held = Decimal(quote) * 10 != Decimal(entry)
    tariff = SaleFee("clean consideration", ZERO, Decimal(rate), Decimal("0.01"))
    charges = OrderCharges(
        posted_fee=fee if held else None, estimated_fee=None if held else fee, accrued_interest=Money(accrual, "RUB"),
    )
    basis = replace(
        BASIS, at=BASIS.at - DAY if held else BASIS.at, clean_cost=Money(entry, "RUB"), charges=charges,
    )
    schedule = replace(SCHEDULE, opening_date=basis.at.date(), payments=(BondPayment(END, PAR, "principal"),))
    windows = []

    for offset in range(days + 1):
        day = BUY + offset * DAY
        accrued = Money(Decimal(observed) + Decimal(coupon) * offset / 182, "RUB")
        sale = Sale(day, quote=quote, fee=fee if held else None, accrued=accrued)
        windows.append(BondExitWindow(day, day, sale if held else replace(sale, fee_schedule=tariff)))

    plan = replace(Plan(*windows), schedule=schedule, basis=basis, entry_settlement=basis.at.date(), horizon_end=day)
    path = AdaptBondBreakEven(plan)
    before, at = EstimateExitHorizons(path, (days - 1, days))
    result = EstimateBreakEvenDays(path)
    assert before.net_result and before.net_result.amount < 0, "The preceding day was already covered"
    assert at.net_result and at.net_result.amount >= 0 and result.net_result == at.net_result
    assert result.status is BreakEvenStatus.FUTURE and result.elapsed_calendar_days == days, "Wrong first day"
