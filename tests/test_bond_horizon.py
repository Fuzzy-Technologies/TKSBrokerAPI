"""Reconcile projected and received bond cash with hypothetical exits, entirely offline."""

from dataclasses import replace
from datetime import UTC, date, datetime
from decimal import Inexact, localcontext

import pytest

from tksbrokerapi.bond_cashflows import BondPayment, BondSchedule, CouponEstimate
from tksbrokerapi.bond_horizon import EstimateBondHorizon
from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import ExitBasis, ExitOrigin, ExitReceipt, ExitSale

_BUY = date(2026, 1, 5)
_CUTOFF = date(2026, 4, 2)
_FRIDAY = date(2026, 4, 3)
_PARTIAL = date(2026, 4, 7)
_END = date(2026, 7, 1)
_ZERO = Money(0, "RUB")
_FIRST = BondPayment(_PARTIAL, Money(300, "RUB"), "principal")
_LAST = BondPayment(_END, Money(700, "RUB"), "principal")
_COUPON = BondPayment(_PARTIAL, Money(30, "RUB"), "coupon", record_date=_CUTOFF)
_SCHEDULE = BondSchedule(
    source="synthetic", observed_on=_BUY, opening_date=_BUY, nominal=Money(1000, "RUB"),
    maturity=_END, covered_through=_END, payments=(_LAST, _FIRST),
)
_BASIS = ExitBasis(
    "bond", InstrumentKind.BOND, 1, datetime(2026, 1, 5, tzinfo=UTC), "allocated",
    Money(1000, "RUB"), OrderCharges(posted_fee=_ZERO, accrued_interest=_ZERO), (),
)


def _Sale(day, units=1):
    """Quote a per-unit percentage with explicit zero sale charges."""

    return ExitSale(
        "bond", units, datetime(day.year, day.month, day.day, tzinfo=UTC), "synthetic quote",
        Quotation(98, "percent"), OrderCharges(estimated_fee=_ZERO, accrued_interest=_ZERO),
    )


def _Estimate(day, **changes):
    """Use same-day settlement unless the fixture specifies a different calendar."""

    defaults = {
        "schedule": _SCHEDULE, "basis": _BASIS, "valuation": _BUY, "entry_settlement": _BUY,
        "exit_date": day, "settlement_date": day, "sale": _Sale(day) if day < _END else None,
    }

    return EstimateBondHorizon(**(defaults | changes))


def test_AmortizationRedemptionAndHoldingPeriod():
    """Capital return offsets the reduced clean price exactly once."""

    before = _Estimate(_FRIDAY)
    after = _Estimate(_PARTIAL)
    final = _Estimate(_END)
    later = _Estimate(date(2026, 7, 3))
    assert before.exit.clean_sale == Money(980, "RUB"), "The first quote requires full par"
    assert before.holding.profit_loss == -20, "Future principal changed an earlier result"
    assert after.exit.clean_sale == Money(686, "RUB"), "The quote ignored the 300 amortization"
    assert after.projected_principal == Money(300, "RUB"), "Principal was lost or counted twice"
    assert after.projected_income == after.posted_principal == _ZERO, "Principal became posted income"
    assert after.holding.profit_loss == -14, "686 plus 300 must leave a 14 loss against 1000"
    assert final.exit is later.exit is None, "A matured bond cannot be quoted for sale"
    assert final.projected_principal == Money(1000, "RUB"), "Final principal was counted twice"
    assert final.holding == later.holding and final.holding.profit_loss == 0, "Terminal cash changed"


def test_EntitlementIsNotCashBeforePayment():
    """Record date transfers rights at the close and never creates immediate cash."""

    schedule = replace(_SCHEDULE, payments=(_COUPON, _LAST, _FIRST))
    at_cutoff = _Estimate(_CUTOFF, schedule=schedule)
    pending = _Estimate(_FRIDAY, schedule=schedule)
    settled = _Estimate(_FRIDAY, schedule=schedule, settlement_date=_PARTIAL)
    late_entry = _Estimate(_FRIDAY, schedule=schedule, entry_settlement=_FRIDAY)
    assert not at_cutoff.pending_entitlements, "A sale settling by the cutoff kept the right"
    assert pending.pending_entitlements == (_COUPON,), "The later payment disappeared"
    assert pending.projected_income == _ZERO and pending.holding.profit_loss == -20, "Premature cash"
    assert not late_entry.pending_entitlements, "An ex-coupon purchase acquired a detached right"
    assert settled.projected_income == Money(30, "RUB") and not settled.pending_entitlements, "Holiday lag lost"
    assert settled.exit.clean_sale == Money(686, "RUB"), "Pricing ignored the supplied Tuesday settlement"
    assert settled.holding.profit_loss == 16 and settled.posted_income == _ZERO, "A forecast became a posting"


def test_AllocatedCashAndPostedPrincipalRemainIndependentOfTheForecast():
    """Use allocated fees and accrual once per position and multiply scheduled legs only."""

    receipt = ExitReceipt(datetime(2026, 4, 7, tzinfo=UTC), "ledger", Money(60, "RUB"), Money(600, "RUB"))
    charges = OrderCharges(estimated_fee=Money(9, "RUB"), posted_fee=_ZERO, accrued_interest=Money(4, "RUB"))
    basis = replace(_BASIS, units=2, clean_cost=Money(2000, "RUB"), charges=charges, receipts=(receipt,))
    sale = replace(
        _Sale(_PARTIAL, 2), charges=OrderCharges(estimated_fee=Money("0.50", "RUB"), accrued_interest=Money(2, "RUB")),
    )

    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        live = _Estimate(_PARTIAL, basis=basis, valuation=_PARTIAL, sale=sale)
        final = _Estimate(_END, basis=basis, valuation=_PARTIAL)

    assert live.exit.net_proceeds == Money("1373.50", "RUB"), "Exit accrual or sale charge multiplied by size"
    assert live.acquisition_outlay == final.acquisition_outlay == Money(2004, "RUB"), "Posted zero lost"
    assert live.projected_principal == _ZERO and final.projected_principal == Money(1400, "RUB"), "Overlap"
    assert live.posted_principal == final.posted_principal == Money(600, "RUB"), "Principal reallocated"
    assert live.holding.profit_loss == Money("29.50", "RUB").amount, "Holding result omitted receipt or accrual"
    assert final.holding.profit_loss == 56, "Terminal P&L lost posted income or paid accrual"


def test_MissingAndAmendedResetAffectOnlyDependentResults():
    """Unknown cash blocks the total without suppressing known capital or earlier results."""

    pending = replace(_COUPON, amount=None, reset_date=date(2026, 3, 1))
    schedule = replace(_SCHEDULE, payments=(pending, _FIRST, _LAST))
    estimate = CouponEstimate(
        payment_date=_PARTIAL, reset_date=pending.reset_date, amount=Money(29, "RUB"),
        source="path 1", vintage=_BUY, convention="cash per security",
    )
    earlier = _Estimate(_FRIDAY, schedule=schedule)
    gap = _Estimate(_PARTIAL, schedule=schedule)
    first = _Estimate(_PARTIAL, schedule=schedule, estimates=(estimate,))
    other = _Estimate(_PARTIAL, schedule=schedule, estimates=(replace(estimate, amount=Money(24, "RUB")),))
    assert earlier.holding.profit_loss == -20, "A later unresolved reset invalidated a known point"
    assert gap.holding is None and gap.projection.gaps == ((_PARTIAL, "missing_future_reset"),), "False zero"
    assert gap.projected_principal == Money(300, "RUB") and gap.exit == first.exit == other.exit, "Known cash changed"
    assert first.holding.profit_loss == 15 and other.holding.profit_loss == 10, "Rate revision ignored"
    assert first.projection.status == "assumed" and pending.amount is None, "An assumption changed history"


@pytest.mark.parametrize("day", [_FRIDAY, _END])
def test_UnknownHistoryOrEntryCostsDoNotBecomeZero(day):
    """Leave sale and redemption totals unavailable when entry evidence is incomplete."""

    for basis in (
        replace(_BASIS, receipts=None),
        replace(_BASIS, charges=OrderCharges(accrued_interest=_ZERO)),
        replace(_BASIS, charges=OrderCharges(posted_fee=_ZERO)),
    ):
        result = _Estimate(day, basis=basis)
        assert result.holding is None, "Unknown costs or past distributions were treated as zero"


def test_MissingExitChargesAndStalePrincipal():
    """Never price a sale from a stale balance, incomplete calendar or guessed commission."""

    sale = _Sale(_PARTIAL)
    unknown = _Estimate(_PARTIAL, sale=replace(sale, charges=OrderCharges(accrued_interest=_ZERO)))
    assert unknown.exit.net_proceeds is None and unknown.holding is None, "An unknown fee became zero"
    schedule = replace(_SCHEDULE, payments=(), covered_through=_FRIDAY)
    gap = _Estimate(_PARTIAL, schedule=schedule)
    assert gap.exit.clean_sale is None and gap.holding is None, "The last observed balance was extrapolated"

    with pytest.raises(ValueError):
        _Estimate(_PARTIAL, sale=replace(sale, nominal=Money(1000, "RUB")))


@pytest.mark.parametrize("day", [_FRIDAY, _END])
def test_RejectIncompatibleHistoryAndMixedScope(day):
    """Require a coherent, immutable acquisition and past receipt history on both paths."""

    receipt = ExitReceipt(_BASIS.at, "payment", Money(1, "RUB"), _ZERO)

    for basis in (
        replace(_BASIS, receipts=(receipt, receipt)),
        replace(_BASIS, receipts=(replace(receipt, at=datetime(2026, 2, 1, tzinfo=UTC)),)),
        replace(_BASIS, receipts=(replace(receipt, income=Money(1, "USD")),)),
        replace(_BASIS, units=True),
        replace(_BASIS, kind=InstrumentKind.FUND),
        replace(_BASIS, clean_cost=Money(1000, "USD")),
    ):
        with pytest.raises((ValueError, TypeError)):
            _Estimate(day, basis=basis)


def test_RejectInvalidDatesAndSaleEvidence():
    """Require resolved calendar dates, a matching scenario and no sale after maturity."""

    for changes in (
        {"settlement_date": _CUTOFF}, {"entry_settlement": _PARTIAL}, {"exit_date": _BASIS.at},
        {"sale": _Sale(_PARTIAL)}, {"sale": replace(_Sale(_FRIDAY), origin=ExitOrigin.POSTED)},
    ):
        with pytest.raises((TypeError, ValueError)):
            _Estimate(_FRIDAY, **changes)

    with pytest.raises(ValueError):
        _Estimate(_END, sale=_Sale(_END))


@pytest.mark.parametrize("day", [_FRIDAY, _END])
def test_FutureReturnOfCapitalCannotAlreadyBePosted(day):
    """Reject principal purportedly received before any eligible capital reduction."""

    receipt = ExitReceipt(_BASIS.at, "premature", _ZERO, Money(300, "RUB"))

    with pytest.raises(ValueError, match="principal"):
        _Estimate(day, basis=replace(_BASIS, receipts=(receipt,)))


def test_UnknownRedemptionAndUnsettledEntry():
    """Neither an absent terminal leg nor a missing historical balance permits total P&L."""

    missing = replace(_SCHEDULE, payments=(_FIRST,))
    result = _Estimate(_END, schedule=missing)
    assert result.exit is None and result.holding is None, "A missing redemption became an invented exit"
    assert result.projection.gaps == ((_END, "missing_redemption"),), "The unresolved payment date was lost"

    with pytest.raises(ValueError):
        _Estimate(_END, entry_settlement=_END)


def test_MissingPrincipalCannotBeOverriddenBySaleTerms():
    """A missing reduction precludes repricing and any dependent result."""

    unknown = replace(_SCHEDULE, payments=(replace(_FIRST, amount=None), _LAST))
    result = _Estimate(_PARTIAL, schedule=unknown)
    assert result.exit.clean_sale is None and result.holding is None, "Missing principal became known"

    with pytest.raises(ValueError):
        _Estimate(_PARTIAL, schedule=unknown, sale=replace(_Sale(_PARTIAL), nominal=Money(700, "RUB")))


def test_ForeignCurrencyTerminalCouponAndFee():
    """Charges and terminal coupons must use the allocation currency, even without a sale."""

    maturity = date(2026, 8, 24)
    schedule = replace(
        _SCHEDULE, nominal=Money(100, "USD"), maturity=maturity, covered_through=maturity,
        payments=(BondPayment(maturity, Money(100, "USD"), "principal"),
                  BondPayment(maturity, Money("3.4", "USD"), "coupon", record_date=_END)),
    )
    basis = replace(
        _BASIS, clean_cost=Money(99, "USD"),
        charges=OrderCharges(estimated_fee=Money("0.3", "USD"), accrued_interest=Money("1.2", "USD")),
    )
    final = _Estimate(maturity, schedule=schedule, basis=basis)
    assert final.projected_income == Money("3.4", "USD"), "The final coupon lost its denomination"
    assert final.holding.profit_loss == Money("2.9", "USD").amount, "Terminal charges or coupon counted twice"

    with pytest.raises(ValueError):
        _Estimate(maturity, schedule=schedule, basis=replace(basis, charges=OrderCharges(estimated_fee=_ZERO)))


def test_FullPrincipalRepaymentStopsQuotesEvenWhenMaturityMetadataIsMissing():
    """Known zero balance cannot support a later price across an uncovered date."""

    schedule = replace(_SCHEDULE, maturity=None)
    horizon = date(2026, 7, 3)
    result = _Estimate(horizon, schedule=schedule)
    assert result.exit is None and result.holding is None, "A gap after repayment became tradable"
    assert result.projected_principal == Money(1000, "RUB"), "Unknown maturity erased observed capital"

    with pytest.raises(ValueError):
        _Estimate(horizon, schedule=schedule, sale=_Sale(horizon))

    with pytest.raises(ValueError):
        _Estimate(horizon, schedule=schedule, entry_settlement=_END)


def test_TerminalRequiresTheSameHistoryEvidenceAsALiveExit():
    """Reject missing provenance, invalid allocation currency and mutable records on redemption."""

    for basis in (
        replace(_BASIS, instrument_id=" "),
        replace(_BASIS, source=" "),
        replace(_BASIS, at=_BASIS.at.replace(tzinfo=None)),
        replace(_BASIS, receipts=[]),
        replace(_BASIS, receipts=(ExitReceipt(_BASIS.at, "payment", Money(-1, "RUB"), _ZERO),)),
        replace(_BASIS, charges=OrderCharges(posted_fee=Money(1, "USD"), accrued_interest=_ZERO)),
    ):
        with pytest.raises((ValueError, TypeError)):
            _Estimate(_END, basis=basis)


@pytest.mark.parametrize("day", [_PARTIAL, _END])
def test_LaterReductionCannotJustifyAnEarlierPrincipalReceipt(day):
    """Check capital availability at each receipt rather than only at valuation."""

    early = ExitReceipt(_BASIS.at, "premature", _ZERO, Money(300, "RUB"))

    with pytest.raises(ValueError, match="principal"):
        _Estimate(day, valuation=_PARTIAL, basis=replace(_BASIS, receipts=(early,)))


def test_DelayedPartialRepaymentsCanArriveOutOfOrder():
    """Each reduction can fund multiple later postings, bounded by the running principal."""

    first = ExitReceipt(datetime(2026, 4, 7, tzinfo=UTC), "batch-1", _ZERO, Money(90, "RUB"))
    second = ExitReceipt(datetime(2026, 4, 9, tzinfo=UTC), "batch-2", _ZERO, Money(210, "RUB"))
    basis = replace(_BASIS, receipts=(second, first))
    result = _Estimate(_END, valuation=second.at.date(), basis=basis)
    assert result.posted_principal == Money(300, "RUB"), "Separate capital postings were lost"
    assert result.holding.profit_loss == 0, "Partial receipts overlapped future principal"

    with pytest.raises(ValueError, match="principal"):
        overflow = replace(second, principal=Money(211, "RUB"))
        _Estimate(_END, valuation=second.at.date(), basis=replace(basis, receipts=(first, overflow)))


def test_SettlementLagCannotBackdateRedemptionToAnEarlierExit():
    """Never make the repayment result available on a trade date before maturity."""

    with pytest.raises(ValueError, match="redemption"):
        _Estimate(_BUY, settlement_date=_END, sale=None)

    with pytest.raises(ValueError, match="redemption"):
        _Estimate(_FRIDAY, settlement_date=_END, sale=None, schedule=replace(_SCHEDULE, maturity=None))


def test_LateFinalPostingCannotExceedTheCoveredMaturityBalance():
    """A later arrival date cannot increase the capital repaid through final maturity."""

    day = date(2026, 7, 3)
    receipt = ExitReceipt(datetime(2026, 7, 3, tzinfo=UTC), "late", _ZERO, Money(1000, "RUB"))
    delayed = _Estimate(day, valuation=day, basis=replace(_BASIS, receipts=(receipt,)))
    assert delayed.holding.profit_loss == 0, "A later posting date changed principal"

    with pytest.raises(ValueError, match="principal"):
        overflow = replace(receipt, principal=Money(1001, "RUB"))
        _Estimate(day, valuation=day, basis=replace(_BASIS, receipts=(overflow,)))
