"""Reconcile exit cash, fee-dependent break-even prices and translated holding returns offline."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal, Inexact, localcontext
from typing import Any, cast

import pytest

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.domain.money import FxRate, Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import (
    BrokerMark,
    EstimateExitProfit,
    ExitBasis,
    ExitOrigin,
    ExitReason,
    ExitReceipt,
    ExitSale,
    ExitStatus,
    FeeOrigin,
    SaleFee,
)

ENTRY = datetime(2026, 12, 12, 16, tzinfo=UTC)
EXIT = datetime(2026, 12, 15, 0, 45, tzinfo=timezone(timedelta(hours=3)))
CENT = Decimal("0.01")


def Cash(amount: str | int) -> Money:
    """Denominate anonymized fixtures in rubles."""

    return Money(amount, "RUB")


ZERO = Cash(0)
BASIS = ExitBasis(
    "TMON@", InstrumentKind.FUND, 1, ENTRY, "entry", Cash("169.59"),
    OrderCharges(estimated_fee=Cash(2), posted_fee=ZERO), receipts=(),
)
SALE = ExitSale(
    "TMON@", 1, EXIT, "scenario", Quotation("169.58", "RUB"), OrderCharges(),
    tick=Quotation(CENT, "RUB"), fee_schedule=SaleFee("exempt", ZERO),
)
OFZ_26207 = "RU000A0JS3W6"
OFZ_26232 = "RU000A1014N4"
PERCENT_FEE = SaleFee("assumed clean turnover", ZERO, Decimal("0.003"), CENT)


@pytest.mark.parametrize(
    ("isin", "entry", "accrued", "later", "quote", "fee", "net", "loss", "raw", "coarse", "variable"),
    [
        (OFZ_26207, "992.20", "29.48", "29.48", "99.176", "2.98", "1018.26", "-6.40", "998.16", "998.20", "998.17"),
        (OFZ_26207, "992.20", "29.48", "29.70", "99.176", "2.98", "1018.48", "-6.18", "997.94", "997.95", "997.95"),
        (OFZ_26232, "942.77", "11.34", "11.34", "94.320", "2.83", "951.71", "-5.23", "948.43", "948.45", "948.45"),
        (OFZ_26232, "942.77", "11.34", "11.51", "94.320", "2.83", "951.88", "-5.06", "948.26", "948.30", "948.27"),
    ],
)
def test_BondReconciliation(
    isin: str, entry: str, accrued: str, later: str, quote: str, fee: str, net: str, loss: str,
    raw: str, coarse: str, variable: str,
) -> None:
    """Check both accrual snapshots, fee assumptions, unrounded gaps and adjacent tradable ticks."""

    basis = ExitBasis(
        isin, InstrumentKind.BOND, 1, ENTRY, "allocated buy", Cash(entry),
        OrderCharges(posted_fee=Cash(fee), accrued_interest=Cash(accrued)), receipts=(),
    )
    sale = ExitSale(
        isin, 1, EXIT, "hypothetical exit", Quotation(quote, "percent"),
        OrderCharges(accrued_interest=Cash(later)), nominal=Cash(1000),
    )
    fixed = SaleFee("assumed flat sale commission", Cash(fee))
    outlay = Decimal(entry) + Decimal(accrued) + Decimal(fee)

    for schedule, tick, threshold, first in (
        (fixed, "0.001", raw, raw), (fixed, "0.005", raw, coarse), (PERCENT_FEE, "0.001", variable, variable),
    ):
        scenario = replace(sale, tick=Quotation(tick, "percent"), fee_schedule=schedule)
        result = EstimateExitProfit(basis, scenario)

        assert result.status is ExitStatus.ESTIMATED and not result.reasons, "Complete scenario flagged as incomplete"
        assert result.acquisition_fee == result.sale_fee == Cash(fee), "The two commissions must each be charged once"
        assert result.acquisition_fee_origin is FeeOrigin.POSTED, "The historical fee must stay posted"
        assert result.sale_fee_origin is FeeOrigin.SCHEDULE, "An assumed future fee must stay hypothetical"
        assert result.net_proceeds == Cash(net), "Exit cash must include the sale accrual once"
        assert result.acquisition_outlay == Money(outlay, "RUB"), "Entry fee or accrual missing from basis"
        assert result.exit_performance and result.exit_performance.profit_loss == Decimal(loss), "Incorrect pre-tax P&L"
        assert result.accrued_change == Money(Decimal(later) - Decimal(accrued), "RUB"), "Accrual delta is independent"
        assert result.total_holding == result.exit_performance, "No scheduled coupon belongs in received income"
        assert result.required_clean_cash == Cash(threshold), "Unexpected clean cash threshold before tick adjustment"
        assert result.break_even_price == Cash(first), "Expected clean cash per bond on the first feasible tick"
        assert result.break_even_quote == Quotation(Decimal(first) / 10, "percent"), "Expected percent of par"

        for offset in (0, 1):
            candidate = Decimal(first) / 10 - offset * Decimal(tick)
            priced = EstimateExitProfit(basis, replace(scenario, price=Quotation(candidate, "percent")))
            expected_fee = Decimal(fee) if schedule == fixed else (
                candidate * 10 * Decimal("0.003")
            ).quantize(CENT, rounding=ROUND_HALF_UP)

            assert priced.sale_fee == Money(expected_fee, "RUB"), "Fee must be repriced at each candidate"
            assert priced.exit_performance is not None, "A complete candidate must have P&L"
            assert (priced.exit_performance.profit_loss >= 0) == (offset == 0), "Prior valid tick must still lose money"


def test_FundMarkScenarioAndPostedSale() -> None:
    """Keep the observed mark, one-cent execution loss, quoted spread and final posting independent."""

    mark = BrokerMark("TMON@", 1, EXIT, "broker", Cash("0.17"))
    scenario = replace(SALE, observed_spread=Quotation("0.02", "RUB"))
    forecast = EstimateExitProfit(BASIS, scenario, broker_mark=mark)
    posted = replace(
        scenario, origin=ExitOrigin.POSTED, price=Cash("169.58"), source="fill",
        charges=OrderCharges(estimated_fee=Cash(3), posted_fee=ZERO), fee_schedule=None,
    )
    realized = EstimateExitProfit(BASIS, posted, broker_mark=mark)

    assert forecast.status is ExitStatus.ESTIMATED and realized.status is ExitStatus.REALIZED, "Finality lost"
    assert forecast.broker_mark == realized.broker_mark == mark, "The provider's mark must survive unchanged"
    assert forecast.exit_performance == realized.exit_performance, "Matching cash legs should reconcile"
    assert realized.exit_performance and realized.exit_performance.profit_loss == Decimal("-0.01"), "Spread repeated"
    assert realized.gross_price_change == Cash("-0.01"), "Price change is independent of observed market width"
    assert realized.acquisition_fee == realized.sale_fee == ZERO, "Confirmed zeros must override estimated charges"
    assert realized.break_even_price is None and forecast.break_even_price == BASIS.clean_cost, "Posting extrapolated"
    assert realized.holding_status is ExitStatus.REALIZED, "Confirmed receipts allow realized return"
    assert realized.tax_effect is None, "Tax cannot be inferred from trading costs"

    with pytest.raises(FrozenInstanceError):
        cast(Any, realized).sale_fee = Cash(1)


def test_PartialBasisAndReceipts() -> None:
    """Sell three selected FIFO units out of five without allocating the remaining two units' charges."""

    receipt = ExitReceipt(EXIT, "cash distribution", Cash(3), Cash(7))
    basis = replace(
        BASIS, units=3, clean_cost=Cash(310), charges=OrderCharges(posted_fee=Cash("0.05")), receipts=(receipt,),
    )
    sale = replace(SALE, units=3, price=Quotation(110, "RUB"), fee_schedule=SaleFee("fixed", Cash("0.10")))
    result = EstimateExitProfit(basis, sale)

    assert result.acquisition_outlay == Cash("310.05") and result.net_proceeds == Cash("329.90"), "Wrong slice totals"
    assert result.income == Cash(3) and result.returned_principal == Cash(7), "Capital returned must stay separate"
    assert result.exit_performance and result.exit_performance.profit_loss == Decimal("19.85"), "Exit includes income"
    assert result.total_holding and result.total_holding.profit_loss == Decimal("29.85"), "Cash missing or repeated"
    assert result.break_even_price == Cash("103.39"), "Break-even must divide by three before taking the ceiling"
    assert result.required_clean_cash == Cash("310.15"), "Receipts must stay out of the clean sale threshold"

    with pytest.raises(ValueError, match="units"):
        EstimateExitProfit(basis, replace(sale, units=5))


def test_DepthTotalPreservesNonTerminatingAverage() -> None:
    """An exact covered total of 2,990 already includes 30 of spread and 10 of extra slippage."""

    basis = replace(BASIS, units=30, clean_cost=Cash(3030))
    sale = replace(
        SALE, units=30, origin=ExitOrigin.DEPTH, price=Cash(2990), source="bids", observed_spread=Quotation(2, "RUB"),
    )

    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        result = EstimateExitProfit(basis, sale)

    assert result.net_proceeds == Cash(2990), "A rounded weighted price must never replace gross clean cash"
    assert result.exit_performance and result.exit_performance.profit_loss == -40, "Spread or slippage counted twice"
    assert result.status is ExitStatus.ESTIMATED, "A book observation is not a posted fill"


def test_FxLegsAndIncompleteCoverage() -> None:
    """Separate native performance from FX on cost and translate receipts at their own dates."""

    receipt = ExitReceipt(ENTRY + timedelta(days=1), "coupon", Cash(2), Cash(3), FxRate("RUB", "USD", "0.015"))
    basis = replace(BASIS, clean_cost=Cash(100), receipts=(receipt,), fx=FxRate("RUB", "USD", "0.01"))
    sale = replace(SALE, price=Quotation(105, "RUB"), fx=FxRate("RUB", "USD", "0.02"))
    result = EstimateExitProfit(basis, sale, report_currency="usd")
    report = result.report

    assert result.exit_performance and result.exit_performance.return_percent == 5, "Native gain should be five percent"
    assert report and report.native_at_exit == Money("0.10", "USD"), "Translate native gain at the sale rate"
    assert report.fx_revaluation == Money(1, "USD"), "The opening outlay must be revalued separately"
    assert report.exit_performance.profit_loss == Decimal("1.10"), "Translated gain must include FX once"
    assert report.exit_performance.return_percent == 110, "Report denominator must use the acquisition FX rate"
    assert report.total_holding and report.total_holding.profit_loss == Decimal("1.175"), "Wrong receipt FX date"

    later = ExitReceipt(ENTRY + timedelta(days=2), "payout", Cash(4), ZERO, FxRate("RUB", "USD", "0.0125"))
    multiple = replace(basis, receipts=(receipt, later))
    translated = EstimateExitProfit(multiple, sale, report_currency="USD").report
    assert translated and translated.total_holding, "A second dated receipt blocked the holding return"
    assert translated.total_holding.profit_loss == Decimal("1.225"), "The later payment must add exactly USD 0.05"

    incomplete = EstimateExitProfit(basis, replace(sale, fx=None), report_currency="USD")

    assert incomplete.report_currency == "USD", "The requested denomination should survive incomplete rates"
    assert incomplete.report is None and ExitReason.MISSING_FX in incomplete.reasons, "Missing FX cannot imply parity"
    assert incomplete.exit_performance == result.exit_performance, "Missing FX must preserve native results"

    unpaid_fx = replace(basis, receipts=(replace(receipt, fx=None),))
    partial = EstimateExitProfit(unpaid_fx, sale, report_currency="USD")

    assert partial.report and partial.report.total_holding is None, "Only the translated holding return lacks a rate"
    assert ExitReason.MISSING_RECEIPT_FX in partial.reasons, "Missing payment-time FX must remain visible"
    assert partial.report.exit_performance == report.exit_performance, "Exit cash does not depend on income FX"

    identity = EstimateExitProfit(BASIS, SALE, report_currency="RUB")

    assert identity.report and identity.report.fx_revaluation == ZERO, "Native cash needs no external FX rate"


def test_BondCapitalAndAccruedInterestReset() -> None:
    """Use outstanding par, a coupon already paid, and one principal return across a reset."""

    receipt = ExitReceipt(ENTRY + timedelta(days=1), "coupon and amortization", Cash(40), Cash(300))
    basis = replace(
        BASIS, kind=InstrumentKind.BOND, clean_cost=Cash(980), receipts=(receipt,),
        charges=OrderCharges(posted_fee=ZERO, accrued_interest=Cash(30)),
    )
    sale = replace(
        SALE, price=Quotation(98, "percent"), nominal=Cash(700), tick=Quotation("0.001", "percent"),
        charges=OrderCharges(accrued_interest=Cash(2)),
    )
    result = EstimateExitProfit(basis, sale)

    assert result.clean_sale == Cash(686) and result.accrued_change == Cash(-28), "Incorrect par or coupon reset"
    assert result.exit_performance and result.exit_performance.profit_loss == -322, "Exit should reflect reduced par"
    assert result.total_holding and result.total_holding.profit_loss == 18, "Prior coupon or principal counted twice"


def test_TariffWindowMinimumAndHalfUpTie() -> None:
    """Check a local-date window, the commission minimum, and an exact half-cent."""

    schedule = SaleFee("dated", Cash("0.01"), Decimal("0.005"), CENT, date(2026, 12, 15), date(2026, 12, 16))
    sale = replace(SALE, fee_schedule=schedule, price=Quotation("0.11", "RUB"))

    assert EstimateExitProfit(BASIS, sale).sale_fee == Cash("0.01"), "Order minimum lost"
    assert EstimateExitProfit(BASIS, replace(sale, price=Quotation(5, "RUB"))).sale_fee == Cash("0.03"), "Wrong tie"

    for day in (-1, 1):
        outside = EstimateExitProfit(BASIS, replace(sale, at=EXIT + timedelta(days=day)))

        assert outside.status is ExitStatus.UNAVAILABLE and outside.sale_fee is None, "Tariff outside its window"
        assert ExitReason.FEE_OUTSIDE_WINDOW in outside.reasons, "Date-dependent costs need explicit coverage"


@pytest.mark.parametrize("rate", ["0.003", "0.1", "0.48", "0.77"])
@pytest.mark.parametrize("tick", ["0.0007", "0.003", "0.01", "0.06"])
def test_FirstFeasibleTickAgainstEnumeration(rate: str, tick: str) -> None:
    """A rounded fee can make profit fall at a later tick. Check every earlier tick independently."""

    basis = replace(BASIS, clean_cost=Cash("0.037"))
    schedule = SaleFee("nonlinear", Cash("0.01"), Decimal(rate), CENT)
    sale = replace(SALE, fee_schedule=schedule, tick=Quotation(tick, "RUB"))
    result = EstimateExitProfit(basis, sale)
    prices = (Decimal(tick) * index for index in range(1, 500))
    expected = next(
        price for price in prices
        if price - max(CENT, (price * Decimal(rate)).quantize(CENT, rounding=ROUND_HALF_UP)) >= basis.clean_cost.amount
    )

    assert result.break_even_price == Money(expected, "RUB"), "The solver skipped an earlier feasible tick"


def test_MissingComponentsPreserveIndependentResults() -> None:
    """Incomplete acquisition, fee and income evidence must each block only dependent results."""

    missing_entry = EstimateExitProfit(replace(BASIS, charges=OrderCharges()), SALE)

    assert missing_entry.net_proceeds == Cash("169.58"), "Sale cash is independent of historical charges"
    assert missing_entry.exit_performance is None and missing_entry.status is ExitStatus.UNAVAILABLE, "Entry fee absent"
    assert ExitReason.MISSING_ACQUISITION_FEE in missing_entry.reasons, "Missing acquisition fee lost"

    missing_income = EstimateExitProfit(replace(BASIS, receipts=None), SALE, report_currency="RUB")

    assert missing_income.exit_performance and missing_income.total_holding is None, "Receipt coverage unknown"
    assert missing_income.holding_status is ExitStatus.UNAVAILABLE, "Unknown receipts cannot support a holding result"
    assert missing_income.report and missing_income.report.total_holding is None, "No translated holding total expected"
    assert ExitReason.MISSING_RECEIPTS in missing_income.reasons, "Income history gaps need a reason"

    missing_sale = EstimateExitProfit(BASIS, replace(SALE, fee_schedule=None))

    assert missing_sale.net_proceeds is None and missing_sale.sale_fee is None, "Unknown sale fee treated as zero"
    assert missing_sale.gross_price_change == Cash("-0.01"), "Clean price change should survive a missing fee"
    assert ExitReason.MISSING_SALE_FEE in missing_sale.reasons, "Unpriced sale should explain which cost is absent"

    missing_tick = EstimateExitProfit(BASIS, replace(SALE, tick=None))

    assert missing_tick.break_even_price is None and missing_tick.required_clean_cash == BASIS.clean_cost, "Tick error"
    assert ExitReason.MISSING_TICK in missing_tick.reasons, "Missing trading grid must be explicit"


def test_IncompleteBondEvidence() -> None:
    """A missing nominal or accrual is independent of confirmed zero consideration components."""

    basis = replace(BASIS, kind=InstrumentKind.BOND)
    sale = replace(SALE, price=Quotation(95, "percent"), tick=Quotation("0.001", "percent"))
    result = EstimateExitProfit(basis, sale)

    assert result.clean_sale is result.net_proceeds is result.accrued_change is None, "Missing bond terms fabricated"
    assert {ExitReason.MISSING_NOMINAL, ExitReason.MISSING_ENTRY_ACCRUAL, ExitReason.MISSING_EXIT_ACCRUAL} <= set(
        result.reasons,
    ), "Missing bond components must remain distinguishable"

    covered = replace(basis, charges=OrderCharges(posted_fee=ZERO, accrued_interest=ZERO))
    no_par = EstimateExitProfit(covered, replace(sale, charges=OrderCharges(accrued_interest=ZERO)))

    assert no_par.accrued_change == ZERO and no_par.break_even_quote is None, "No par means no percent conversion"
    assert no_par.exit_performance is None, "A percent quote requires outstanding par"


def test_NoPostedFeeSubstitution() -> None:
    """A preview supports a single scenario. It cannot certify an actual sale or a whole schedule."""

    preview = replace(SALE, charges=OrderCharges(estimated_fee=Cash("0.30")), fee_schedule=None)
    planned = replace(BASIS, charges=OrderCharges(estimated_fee=Cash("0.10")))
    estimate = EstimateExitProfit(planned, preview)

    assert estimate.exit_performance and estimate.exit_performance.profit_loss == Decimal("-0.41"), "Preview ignored"
    assert estimate.sale_fee_origin is estimate.acquisition_fee_origin is FeeOrigin.ESTIMATE, "Unknown provenance"
    assert estimate.break_even_price is None and ExitReason.MISSING_FEE_SCHEDULE in estimate.reasons, "Preview reused"

    executed = replace(preview, origin=ExitOrigin.POSTED, price=Cash("169.58"), fee_schedule=PERCENT_FEE)
    pending = EstimateExitProfit(planned, executed)

    assert pending.status is ExitStatus.UNAVAILABLE and pending.exit_performance is None, "Estimate treated as posted"
    assert pending.acquisition_fee is pending.sale_fee is None, "Unconfirmed fees cannot certify realized profit"


def test_ZeroBasisAndBoundedSearch() -> None:
    """Cash profit survives zero cost. Unsupported repricing must never publish an unchecked break-even."""

    zero = EstimateExitProfit(replace(BASIS, clean_cost=ZERO), SALE)

    assert zero.exit_performance and zero.exit_performance.profit_loss == Decimal("169.58"), "Zero cost is known"
    assert zero.exit_performance.return_percent is None and ExitReason.ZERO_BASIS in zero.reasons, "No divisor exists"
    assert zero.break_even_price == Cash("0.01"), "The first valid tick must be strictly positive"

    extreme = EstimateExitProfit(BASIS, replace(SALE, fee_schedule=replace(PERCENT_FEE, rate=Decimal("0.99999"))))

    assert extreme.exit_performance and extreme.break_even_price is None, "Unchecked price must stay unavailable"
    assert ExitReason.UNSUPPORTED_FEE_SCHEDULE in extreme.reasons, "A bounded solver must disclose its limit"


@pytest.mark.parametrize("kind", [InstrumentKind.FUTURE, InstrumentKind.OPTION, InstrumentKind.UNKNOWN])
def test_UnsupportedInstrument(kind: InstrumentKind) -> None:
    """A derivative cannot use the spot cash formula even if both fees are available."""

    result = EstimateExitProfit(replace(BASIS, kind=kind), replace(SALE, price=Quotation(100, "points")))

    assert result.status is ExitStatus.UNSUPPORTED and result.exit_performance is None, "Spot formula misapplied"
    assert result.reasons == (ExitReason.UNSUPPORTED_INSTRUMENT,), "Missing capability must be explicit"


@pytest.mark.parametrize(
    "change",
    [
        {"source": ""}, {"minimum": Cash(-1)}, {"rate": True}, {"rate": 0.1}, {"rate": Decimal("NaN")},
        {"rate": Decimal(-1)}, {"rate": Decimal(1)}, {"quantum": None}, {"quantum": Decimal(0)},
        {"quantum": Decimal("0.05")}, {"quantum": Decimal("Infinity")}, {"quantum": Decimal(10)},
        {"start": EXIT}, {"start": EXIT.date(), "end": EXIT.date()},
    ],
)
def test_InvalidTariff(change: dict[str, Any]) -> None:
    """Reject floating-point, nonfinite and ambiguous commission policies before evaluation."""

    with pytest.raises(ValueError):
        replace(PERCENT_FEE, **change)


RECEIPT = ExitReceipt(ENTRY, "event", Cash(1), ZERO)
MARK = BrokerMark("TMON@", 1, EXIT, "broker", ZERO)


@pytest.mark.parametrize(
    ("basis", "sale", "mark", "fragment"),
    [
        (None, SALE, None, "selected basis"),
        (replace(BASIS, kind=cast(Any, "fund")), SALE, None, "kind"),
        (replace(BASIS, instrument_id=""), SALE, None, "identity"),
        (replace(BASIS, units=True), SALE, None, "units"),
        (replace(BASIS, clean_cost=Cash(-1)), SALE, None, "currency"),
        (replace(BASIS, at=EXIT + timedelta(seconds=1)), SALE, None, "precedes"),
        (replace(BASIS, charges=cast(Any, None)), SALE, None, "order charges"),
        (replace(BASIS, receipts=cast(Any, [])), SALE, None, "immutable"),
        (replace(BASIS, receipts=(RECEIPT, RECEIPT)), SALE, None, "duplicate"),
        (replace(BASIS, receipts=(replace(RECEIPT, at=EXIT + timedelta(days=1)),)), SALE, None, "outside"),
        (replace(BASIS, fx=FxRate("USD", "RUB", 80)), SALE, None, "FX"),
        (BASIS, replace(SALE, fx=FxRate("RUB", "EUR", "0.01")), None, "FX"),
        (BASIS, replace(SALE, instrument_id="other"), None, "instrument"),
        (BASIS, replace(SALE, at=EXIT.replace(tzinfo=None)), None, "timestamp"),
        (BASIS, replace(SALE, source=" "), None, "source"),
        (BASIS, replace(SALE, units=0), None, "units"),
        (BASIS, replace(SALE, fee_schedule=cast(Any, "tiered")), None, "schedule"),
        (BASIS, replace(SALE, fee_schedule=SaleFee("other", Money(1, "USD"))), None, "currency"),
        (BASIS, replace(SALE, charges=OrderCharges(posted_fee=ZERO)), None, "posted"),
        (BASIS, replace(SALE, charges=OrderCharges(accrued_interest=Cash(1))), None, "interest"),
        (BASIS, replace(SALE, charges=OrderCharges(estimated_fee=Money(1, "USD"))), None, "currency"),
        (BASIS, replace(SALE, origin=ExitOrigin.DEPTH), None, "total clean"),
        (BASIS, replace(SALE, origin=ExitOrigin.DEPTH, price=ZERO), None, "positive"),
        (BASIS, replace(SALE, price=Cash(1)), None, "per-unit"),
        (BASIS, replace(SALE, price=Quotation(1, "percent")), None, "unit"),
        (BASIS, replace(SALE, tick=Quotation(0, "RUB")), None, "positive"),
        (BASIS, replace(SALE, nominal=Cash(1000)), None, "nominal"),
        (BASIS, replace(SALE, observed_spread=Quotation(-1, "RUB")), None, "spread"),
        (BASIS, SALE, Cash(1), "mark"),
        (BASIS, SALE, replace(MARK, profit_loss=Money(1, "USD")), "currency"),
        (BASIS, SALE, replace(MARK, at=EXIT + timedelta(seconds=1)), "time"),
    ],
)
def test_InvalidEvidence(basis: Any, sale: Any, mark: Any, fragment: str) -> None:
    """Reject incompatible units, chronology, identities and mixed currencies before computing totals."""

    with pytest.raises((TypeError, ValueError), match=fragment):
        EstimateExitProfit(basis, sale, broker_mark=mark, report_currency="USD")


def test_SubMinorExitComponents():
    """Compute exit P&L from an exact entry, actual fee and a separate scenario charge."""

    basis = replace(BASIS, clean_cost=Cash("0.123"), charges=OrderCharges(posted_fee=Cash("0.234")))
    scenario = replace(
        SALE, price=Quotation("1.408", "RUB"), tick=Quotation("0.001", "RUB"),
        fee_schedule=SaleFee("flat", Cash("0.345")),
    )
    result = EstimateExitProfit(basis, scenario)
    assert result.acquisition_outlay == Cash("0.357") and result.net_proceeds == Cash("1.063")
    assert result.exit_performance.profit_loss == Decimal("0.706")


def test_ForecastCashCannotReplaceShareQuotes():
    """Only a fund rate forecast may supply hypothetical aggregate cash without a quote."""

    scenario = replace(SALE, origin=ExitOrigin.FUND_FORECAST, price=Cash(10))

    with pytest.raises(ValueError, match="refer to a fund"):
        EstimateExitProfit(replace(BASIS, kind=InstrumentKind.SHARE), scenario)
