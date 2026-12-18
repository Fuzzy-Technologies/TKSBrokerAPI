"""Reconcile synthetic money market fund paths with independent cash controls offline."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from typing import Any, cast

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.cost_evidence import (
    CommissionEvidence,
    CommissionHistory,
    Evidence,
    EvidenceScope,
    EvidenceStatus,
    FeeFinality,
    ResolveCommission,
)
from tksbrokerapi.depth import (
    BookLevel,
    BookTerms,
    DepthEstimate,
    DepthStatus,
    EstimateDepth,
    OrderBook,
)
from tksbrokerapi.domain.money import Money, OrderCharges, Quotation
from tksbrokerapi.domain.records import InstrumentTerms
from tksbrokerapi.exit_profit import (
    EstimateExitProfit,
    ExitBasis,
    ExitOrigin,
    ExitReason,
    ExitReceipt,
    FeeOrigin,
    SaleFee,
)
from tksbrokerapi.fund_economics import (
    EstimateFundPath,
    FundCompounding,
    FundExpenses,
    FundIncome,
    FundPoint,
    FundPrice,
    FundRate,
    FundReason,
    FundResult,
    FundScenario,
)


def _Rub(value: int | str) -> Money:
    """Price a synthetic cash leg in rubles."""

    return Money(value, "RUB")


def _Quote(value: int | str) -> Quotation:
    """Price one fund unit in rubles."""

    return Quotation(value, "RUB")


AT = datetime(2026, 12, 31, 12, tzinfo=UTC)
DAY = timedelta(days=1)
ACCOUNT = AccountRef("memory", Environment.SANDBOX, "fixture")
SCOPE = EvidenceScope(ACCOUNT, "valuation", AT, "r1")
OPENING = Evidence(EvidenceStatus.OBSERVED, replace(SCOPE, source="opening bid"), _Quote(100))
RATE = FundRate("symbol:TMON@", OPENING, Decimal("0.1825"), Decimal("0.0365"), 365, FundCompounding.SIMPLE)
ZERO = _Rub(0)
FREE = SaleFee("confirmed assumption", ZERO)
TICK = _Quote("0.01")
BASIS = ExitBasis(
    RATE.instrument_id, InstrumentKind.FUND, 3, AT - DAY, "allocated", _Rub(300),
    OrderCharges(posted_fee=ZERO), receipts=(),
)
POINT = FundPoint(AT + 2 * DAY, "fixture", RATE, FundExpenses.GROSS, FundIncome.REINVESTED)
SCENARIO = FundScenario(scope=SCOPE, basis=BASIS, points=(POINT,), sale_fees=(FREE,), tick=TICK)


def _One(point: FundPoint = POINT, **changes: Any) -> FundResult:
    """Evaluate one independent endpoint through the public entry point."""

    return EstimateFundPath(replace(SCENARIO, points=(point,), **changes)).results[0]


@pytest.mark.parametrize(("compounding", "gross", "net"), [
    (FundCompounding.SIMPLE, "300.30", "300.24"),
    (FundCompounding.DAILY, "300.300075", "300.240048"),
])
@pytest.mark.parametrize("income", [FundIncome.CASH, FundIncome.REINVESTED])
def test_EquivalentRatePaths(compounding: FundCompounding, gross: str, net: str, income: FundIncome) -> None:
    """Compare two days at gross 0.05% and net 0.04% per day on three units."""

    path = replace(RATE, compounding=compounding)
    point = replace(POINT, path=path, income=income)
    published = replace(point, expenses=FundExpenses.INCLUDED, path=replace(path, annual_rate=Decimal("0.146")))

    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        computed, adjusted = _One(point), _One(published)

    delta = Decimal(net) - 300
    assert computed.gross_value == _Rub(gross), "Gross proceeds should include the payout just once"
    assert computed.expense_drag == Money(Decimal(gross) - Decimal(net), "RUB"), "Wrong expense drag"
    assert computed.net_value == adjusted.net_value == _Rub(net), "Expenses charged twice"
    assert adjusted.expense_drag is adjusted.gross_value is None, "A net publication cannot prove gross performance"
    assert computed.holding == adjusted.holding, "Equivalent paths must have the same total return"
    assert computed.holding and computed.holding.profit_loss == delta, "Wrong holding gain"
    assert computed.exit and computed.exit.income == ZERO, "Forecasts are not posted receipts"
    assert computed.exit.total_holding and computed.exit.total_holding.profit_loss == (
        0 if income is FundIncome.CASH else delta
    ), "An ex-distribution sale cannot contain the same payout"
    expected = Money(delta, "RUB") if income is FundIncome.CASH else ZERO
    assert computed.forecast_payout == expected, "The cash payout must exclude reinvested income"
    assert computed.exit == EstimateExitProfit(BASIS, computed.exit.sale), "Shared exit calculation diverged"


def test_ExplicitPricesKeepForecastAndHistoricalCashSeparate() -> None:
    """Reconcile the ex-distribution sale, one historical receipt and one cumulative forecast."""

    basis = replace(BASIS, receipts=(ExitReceipt(AT, "posted income", _Rub(10), ZERO),))
    gross = replace(POINT, path=FundPrice(_Quote("101.40"), _Rub("0.40"), _Rub("0.25")), income=FundIncome.CASH)
    net = replace(gross, expenses=FundExpenses.INCLUDED, path=FundPrice(_Quote(101), _Rub("0.40"), _Rub("0.25")))
    value = _One(gross, basis=basis)
    assert value.gross_value == _Rub("304.95") and value.expense_drag == _Rub("1.20"), "Wrong per-unit scaling"
    assert value.net_value == _Rub("303.75") and value.forecast_payout == _Rub("0.75"), "Lost cash distribution"
    assert value.exit and value.exit.income == _Rub(10), "Historical payment lost"
    assert value.exit.net_proceeds == _Rub(303), "Sale proceeds include a distribution"
    assert value.holding and value.holding.profit_loss == Decimal("13.75"), "Distribution counted twice"
    assert value.holding == _One(net, basis=basis).holding, "Net quote was adjusted again"


def test_MissingQuoteKeepsKnownDistributionAndExpense() -> None:
    """Keep independent cash legs without inventing a sale or a profitable date."""

    point = replace(POINT, path=FundPrice(None, _Rub("0.40"), _Rub("0.25")), income=FundIncome.CASH)
    result = _One(point)
    assert result.reason is FundReason.MISSING_QUOTE and result.exit is None, "A gap cannot price a sale"
    assert result.forecast_payout == _Rub("0.75"), "Lost a confirmed cash payout during a price gap"
    assert result.expense_drag == _Rub("1.20"), "Lost an independent expense on three units"
    assert result.net_value is result.gross_value is None and result.holding is None, "A gap became a holding value"
    adjusted = _One(replace(point, expenses=FundExpenses.INCLUDED))
    assert adjusted.expense_drag is None, "Published net data cannot establish the expense drag"
    assert adjusted.forecast_payout == _Rub("0.75"), "A missing adjusted quote erased the payout"


def test_MissingCashDistributionKeepsThePricedExitOnly() -> None:
    """Preserve #373 sale economics when only the separate forecast payout is unknown."""

    point = replace(POINT, path=FundPrice(_Quote("101.40"), _Rub("0.40")), income=FundIncome.CASH)
    result = _One(point, sale_fees=(SaleFee("sell", _Rub(1)),))
    assert result.reason is FundReason.MISSING_DISTRIBUTION, "Missing distribution became a zero"
    assert result.exit and result.exit.acquisition_outlay == _Rub(300), "Lost the known entry cost"
    assert result.exit.net_proceeds == _Rub(302), "Loss of payout evidence changed the priced sale"
    assert result.exit == EstimateExitProfit(BASIS, result.exit.sale), "Shared exit calculation diverged"
    assert result.expense_drag == _Rub("1.20"), "Known expense was erased"
    assert result.forecast_payout is result.net_value is None and result.holding is None, "Invented a holding result"
    assert result.recovered is None, "A sale alone cannot confirm recovery with missing cash evidence"


def test_MissingExpenseKeepsOnlySupportedGrossValues() -> None:
    """Include the known payout in gross value while leaving the expense-adjusted price unknown."""

    point = replace(POINT, path=FundPrice(_Quote(101), distribution=_Rub("0.25")), income=FundIncome.CASH)
    result = _One(point)
    assert result.reason is FundReason.MISSING_EXPENSE and result.exit is None, "An unknown expense became zero"
    assert result.gross_value == _Rub("303.75") and result.forecast_payout == _Rub("0.75"), "Lost gross evidence"
    assert result.expense_drag is result.net_value is None, "A missing expense produced a net value"
    unknown = _One(replace(point, path=FundPrice(_Quote(101))))
    assert unknown.gross_value is unknown.forecast_payout is None, "Assumed an unconfirmed payout"


def test_RateGapDoesNotImplyACashDistribution() -> None:
    """Only reinvestment establishes the absence of separate cash across an uncovered interval."""

    gap = replace(POINT, path=replace(RATE, annual_rate=None))
    reinvested = _One(gap)
    paid = _One(replace(gap, income=FundIncome.CASH))
    assert reinvested.reason is paid.reason is FundReason.MISSING_RATE, "A rate interval was extrapolated"
    assert reinvested.forecast_payout == ZERO and paid.forecast_payout is None, "Confused zero and unknown payout"
    assert reinvested.holding is paid.holding is None, "Missing rate became a holding result"


@pytest.mark.parametrize("units", [True, 0, -1])
def test_InvalidSizeCannotScaleCashDuringQuoteGap(units: int) -> None:
    """Validate quantity even if the missing sale price precludes a full exit."""

    point = replace(POINT, path=FundPrice(None, ZERO, _Rub(1)), income=FundIncome.CASH)

    with pytest.raises(ValueError, match="units"):
        _One(point, basis=replace(BASIS, units=units))


def test_DatedGrossAndNetPricesStayEquivalentAcrossGapsAndTariffChanges() -> None:
    """A later fee change can reverse a gain without altering earlier results or posted charges."""

    basis = replace(BASIS, charges=OrderCharges(posted_fee=_Rub(1)))
    points = tuple(
        replace(POINT, at=AT + day * DAY, path=FundPrice(_Quote("101.40") if day != 2 else None, _Rub("0.40")))
        for day in (1, 2, 3)
    )
    net = tuple(
        replace(point, expenses=FundExpenses.INCLUDED, path=FundPrice(_Quote(101) if day != 2 else None))
        for day, point in enumerate(points, start=1)
    )
    scenario = replace(SCENARIO, basis=basis, points=points)
    future = SaleFee("new tariff", _Rub(3), start=points[-1].at.date())
    changed = replace(scenario, sale_override=future)
    results = EstimateFundPath(changed).results
    assert results[:2] == EstimateFundPath(scenario).results[:2], "A future charge repriced an earlier endpoint"
    assert [row.recovered for row in results] == [True, None, False], "A later loss or gap was hidden"
    adjusted = EstimateFundPath(replace(changed, points=net)).results

    for gross_row, net_row, expected in zip(results, adjusted, (2, None, -1), strict=True):
        assert gross_row.holding == net_row.holding and gross_row.exit == net_row.exit, "Gross and net paths diverged"

        if expected is not None:
            assert net_row.exit and net_row.exit.acquisition_fee == _Rub(1), "Posted fee changed"
            assert net_row.holding and net_row.holding.profit_loss == expected, "Wrong cumulative holding P&L"


def test_TmonLossAndRecoveryFromValuation() -> None:
    """Keep the one-kopeck loss across zero-yield endpoints without predicting its recovery."""

    basis = replace(BASIS, units=1, clean_cost=_Rub("169.59"))
    flat = replace(RATE, opening=replace(OPENING, value=_Quote("169.58")), annual_rate=Decimal(0))
    point = replace(POINT, path=flat, expenses=FundExpenses.INCLUDED)
    points = tuple(replace(point, at=AT + day * DAY) for day in (0, 1, 30, 365))
    scenario = replace(SCENARIO, basis=basis, points=points)
    projection = EstimateFundPath(scenario)
    assert projection.scenario == scenario, "Valuation evidence lost"

    for result in projection.results:
        assert result.holding and result.holding.profit_loss == Decimal("-0.01"), "Invented income or spread"
        assert result.recovered is False, "Zero yield cannot cover the persistent loss"
        assert result.exit and result.exit.break_even_price == _Rub("169.59"), "Wrong break-even tick"

    next_day = _One(replace(points[1], path=replace(flat, annual_rate=Decimal("0.0365"))), basis=basis)
    assert next_day.recovered and next_day.holding, "Expected recovery at the supplied rate"
    assert next_day.holding.profit_loss == Decimal("0.006958"), "Applied the rate to purchase cost"
    profitable = _One(replace(points[0], path=FundPrice(_Quote("169.61"))), basis=basis)
    assert profitable.recovered and profitable.holding, "An already profitable holding needs no waiting"
    assert profitable.holding.profit_loss == Decimal("0.02"), "Unexpected trading cost"
    flat_now = _One(replace(points[0], path=FundPrice(_Quote("169.59"))), basis=basis)
    assert flat_now.recovered is True, "Exact equality covers costs"


def test_NegativeRateAndTerminalRounding() -> None:
    """A negative forecast reduces capital. Daily rounding must not erase a positive period return."""

    negative = replace(RATE, annual_rate=Decimal("-0.036"), days_per_year=360)
    point = replace(POINT, expenses=FundExpenses.INCLUDED, income=FundIncome.CASH)
    loss = _One(replace(point, path=negative))
    assert loss.net_value == _Rub("299.94") and loss.forecast_payout == ZERO, "Negative yield created a payout"
    assert loss.recovered is False, "A six-kopeck loss cannot cover the initial purchase"
    rate = replace(negative, annual_rate=Decimal("0.0144"), quantum=Decimal("0.01"))
    assert _One(replace(point, path=rate)).forecast_payout == _Rub("0.03"), "Rounded every daily accrual"
    half = replace(negative, annual_rate=Decimal("0.009"), quantum=Decimal("0.01"))
    assert _One(replace(point, path=half)).forecast_payout == ZERO, "Tie must round half even"


@pytest.mark.parametrize(("days", "opening", "annual", "change"), [
    (1, "182.50", "0.01", "0.00"),
    (1, "912.50", "0.01", "0.02"),
    (2, "1998.375", "1", "10.96"),
    (2, "666.125", "-1", "-3.64"),
])
def test_ExactDailyHalfEvenTies(days: int, opening: str, annual: str, change: str) -> None:
    """A repeating daily rate must never shift an exact terminal half-kopeck tie."""

    rate = replace(
        RATE, opening=replace(OPENING, value=_Quote(opening)), annual_rate=Decimal(annual),
        compounding=FundCompounding.DAILY, quantum=Decimal("0.01"),
    )
    point = replace(POINT, path=rate, at=AT + DAY * days, expenses=FundExpenses.INCLUDED)
    result = _One(point)
    assert result.net_value == Money((Decimal(opening) + Decimal(change)) * 3, "RUB"), "Wrong tie direction"


def test_DatedSideSpecificChargesAndOverride() -> None:
    """Exercise a buy minimum, a dated waiver, a sale-rate change and a bounded forecast override."""

    tomorrow = (AT + DAY).date()
    purchase = SaleFee("buy", _Rub(2), Decimal("0.001"), Decimal("0.01"), end=tomorrow)
    waiver = replace(FREE, end=tomorrow)
    sale = SaleFee("sell", _Rub(1), Decimal("0.01"), Decimal("0.01"), start=tomorrow)
    custom = SaleFee("override", _Rub("0.50"), start=(AT + 2 * DAY).date(), end=(AT + 3 * DAY).date())
    points = tuple(
        FundPoint(AT + day * DAY, "bid", FundPrice(_Quote("101.50")), FundExpenses.INCLUDED, FundIncome.REINVESTED)
        for day in range(4)
    )
    basis = replace(BASIS, at=AT, charges=OrderCharges())
    scenario = replace(
        SCENARIO, basis=basis, points=points, entry_fees=(purchase,), sale_fees=(sale, waiver), sale_override=custom,
    )
    projection = EstimateFundPath(scenario)

    for result, fee, active, covered in zip(
        projection.results, (ZERO, _Rub("3.05"), _Rub("0.50"), _Rub("3.05")),
        (waiver, sale, custom, sale), (True, False, True, False), strict=True,
    ):
        assert result.exit and result.exit.acquisition_fee == _Rub(2), "Each leg needs its own minimum"
        assert result.exit.sale_fee == fee and result.exit.sale.fee_schedule == active, "Wrong sale window"
        assert result.exit.sale_fee_origin is FeeOrigin.SCHEDULE, "Forecast tariff lost its source"
        assert result.recovered is covered, "Wrong coverage after repricing both fees"
        assert result.exit.acquisition_fee_origin is FeeOrigin.ESTIMATE, "Assumptions cannot post a commission"

    assert basis.charges == OrderCharges(), "The planned fee changed caller evidence"
    uncovered = _One(basis=basis, entry_fees=(replace(purchase, start=tomorrow, end=None),))
    assert uncovered.exit and ExitReason.MISSING_ACQUISITION_FEE in uncovered.exit.reasons, "Premature fee waiver"


def test_PostedEntryAndUnknownFutureCharge() -> None:
    """Resolve a real history contract with a replaced fee. A prior waiver cannot price a future sale."""

    provisional = CommissionEvidence(ACCOUNT, "buy", "one", 0, _Rub(4), FeeFinality.PROVISIONAL, AT - DAY)
    posted = CommissionEvidence(ACCOUNT, "buy", "two", 1, ZERO, FeeFinality.POSTED, AT, replaces="one")
    history = CommissionHistory(ACCOUNT, (provisional, posted), ())
    resolved = ResolveCommission(history, "buy", estimate=_Rub(3))
    assert isinstance(resolved, CommissionEvidence) and resolved.amount == ZERO, "A posted zero is final"
    basis = replace(BASIS, charges=OrderCharges(estimated_fee=_Rub(3), posted_fee=resolved.amount))
    result = _One(
        basis=basis, entry_fees=(SaleFee("current", _Rub(5)),), sale_fees=(replace(FREE, end=AT.date()),),
    )
    assert result.exit and result.exit.acquisition_fee == ZERO, "A scenario overrode a posted zero"
    assert result.exit.acquisition_fee_origin is FeeOrigin.POSTED, "Posted evidence lost finality"
    assert result.exit.sale_fee is None and ExitReason.MISSING_SALE_FEE in result.exit.reasons, "Expired waiver reused"
    assert result.recovered is None and result.reason is FundReason.INCOMPLETE_EXIT, "Missing charge became zero"
    missing = _One(basis=replace(BASIS, charges=OrderCharges()), entry_fees=(FREE,))
    assert missing.exit and ExitReason.MISSING_ACQUISITION_FEE in missing.exit.reasons, "Backfilled a historical fee"
    assert _One(basis=replace(BASIS, receipts=None)).holding is None, "Unverified income became zero"

    with pytest.raises(FrozenInstanceError):
        cast(Any, basis).charges = OrderCharges()


def _Depth(lots: int, age: timedelta = timedelta(0)) -> DepthEstimate:
    """Use a visible bid ladder with a repeating weighted average for three fund units."""

    instrument = InstrumentRef("memory", NativeIdentifier("symbol", "TMON@"))
    listing = InstrumentTerms(instrument, "TMON@", "MAIN", "EXAMPLE", 1, TICK)
    terms = BookTerms(listing, InstrumentKind.FUND, "RUB")
    rows = (BookLevel("bid", _Quote(101), 1), BookLevel("bid", _Quote(100), lots), BookLevel("ask", _Quote(102), 4))
    book = OrderBook(ACCOUNT, "book", AT, rows, revision="r1", terms=terms, depth=2, quoted_at=AT - age)

    return EstimateDepth(
        account=ACCOUNT, terms=terms, side="sell", lots=3, book=book, as_of=AT, max_age=timedelta(seconds=1),
    )


def test_OnlyCompleteCurrentDepthCanPriceTheSelectedPosition() -> None:
    """Reject partial, stale or inconsistent depth and retain exact gross cash without extra slippage."""

    depth = _Depth(2)
    point = replace(POINT, at=AT, path=depth, expenses=FundExpenses.INCLUDED)
    result = _One(point, tick=None)
    assert result.exit and result.exit.sale.origin is ExitOrigin.DEPTH, "Missing execution origin"
    assert result.exit.sale.tick == TICK and result.exit.clean_sale == _Rub(301), "Rounded a depth average"
    assert result.holding and result.holding.profit_loss == 1, "Spread or slippage was deducted twice"

    for invalid, status in ((_Depth(1), DepthStatus.INSUFFICIENT), (_Depth(2, DAY), DepthStatus.STALE)):
        blocked = _One(replace(point, path=invalid))
        assert invalid.status is status and blocked.reason is FundReason.UNAVAILABLE_DEPTH, "Lost depth diagnostic"
        assert blocked.exit is None and blocked.recovered is None, "An uncovered lot was extrapolated"

    for changed in (
        replace(depth, side="buy"), replace(depth, gross_cash=_Rub(999)), replace(depth, requested_lots=4),
        replace(depth, account=replace(ACCOUNT, account_id="another")),
    ):
        with pytest.raises(ValueError):
            _One(replace(point, path=changed))

    with pytest.raises(ValueError):
        _One(replace(point, at=AT + DAY))

    with pytest.raises(ValueError):
        _One(point, tick=_Quote(1))

    with pytest.raises(ValueError):
        _One(point, basis=replace(BASIS, instrument_id="other:TMON@"))


@pytest.mark.parametrize(("point", "reason"), [
    (replace(POINT, expenses=None), FundReason.MISSING_EXPENSE_TREATMENT),
    (replace(POINT, income=None), FundReason.MISSING_DISTRIBUTION),
    (replace(POINT, path=replace(RATE, annual_expense=None)), FundReason.MISSING_EXPENSE),
    (replace(POINT, path=replace(RATE, annual_rate=None)), FundReason.MISSING_RATE),
    (replace(POINT, path=replace(RATE, opening=Evidence(EvidenceStatus.STALE, SCOPE))), FundReason.MISSING_QUOTE),
    (replace(POINT, path=FundPrice(None)), FundReason.MISSING_QUOTE),
    (replace(POINT, path=FundPrice(_Quote(101))), FundReason.MISSING_EXPENSE),
    (replace(POINT, path=FundPrice(_Quote(101)), income=FundIncome.CASH), FundReason.MISSING_DISTRIBUTION),
])
def test_UnknownInputsStayUnknown(point: FundPoint, reason: FundReason) -> None:
    """No fallback to acquisition price, a cash subsidy or a presumed zero rate."""

    value = _One(point)
    assert value.reason is reason and value.net_value is None, "Missing data produced a net value"
    assert value.holding is None and value.recovered is None, "Unknown coverage produced a holding result"
    assert _One(basis=None).reason is FundReason.MISSING_BASIS, "Unknown cost basis must stay visible"


@pytest.mark.parametrize("changes", [
    {"instrument_id": " fund"}, {"days_per_year": 365.0}, {"days_per_year": 366}, {"annual_rate": 0.1},
    {"annual_rate": Decimal("NaN")}, {"annual_expense": Decimal(-1)}, {"quantum": Decimal("0.05")},
    {"opening": None}, {"compounding": "daily"},
])
def test_RejectInexactAssumptions(changes: dict[str, Any]) -> None:
    """A rate, day count and rounding convention must all be explicit and typed."""

    with pytest.raises((ValueError, TypeError)):
        replace(RATE, **changes)


@pytest.mark.parametrize("point", [
    replace(POINT, path=FundPrice(_Quote(101), _Rub(1), _Rub(2))),
    replace(POINT, at=AT, path=FundPrice(_Quote(101), ZERO, _Rub(2)), income=FundIncome.CASH),
    replace(POINT, at=AT, path=FundPrice(None, ZERO, _Rub(2)), income=FundIncome.CASH),
    replace(POINT, path=FundPrice(Quotation(101, "USD"), ZERO), income=FundIncome.CASH),
    replace(POINT, path=FundPrice(_Quote(101), Money(1, "USD"))),
    replace(POINT, path=FundPrice(Quotation(101, "USD"), ZERO)),
    replace(POINT, path=FundPrice(_Quote(101), _Rub(101))),
    replace(POINT, path=replace(RATE, instrument_id="other")),
    replace(POINT, path=replace(RATE, opening=replace(OPENING, value=Quotation(100, "USD")))),
    replace(POINT, path=replace(RATE, opening=replace(OPENING, scope=replace(SCOPE, revision="r2")))),
    replace(POINT, path=replace(RATE, annual_rate=Decimal(-365))),
    replace(POINT, path=replace(RATE, annual_rate=Decimal(-365), compounding=FundCompounding.DAILY)),
    replace(POINT, path=replace(RATE, quantum=Decimal("1e-1001"))),
    replace(POINT, path=replace(RATE, compounding=FundCompounding.DAILY), at=AT + 100_000 * DAY),
    replace(POINT, at=AT - DAY), replace(POINT, at=AT.replace(tzinfo=None)), replace(POINT, source=""),
    replace(POINT, income=cast(Any, "cash")), replace(POINT, path=cast(Any, 100)),
])
def test_RejectContradictoryEndpoints(point: FundPoint) -> None:
    """Reject scope, identity, distribution, negative valuation and currency contradictions."""

    with pytest.raises((ValueError, TypeError)):
        _One(point)


@pytest.mark.parametrize("changes", [
    {"sale_fees": (FREE, FREE)}, {"sale_override": SaleFee("wrong", Money(1, "USD"))},
    {"basis": replace(BASIS, at=AT + DAY)}, {"basis": replace(BASIS, kind=InstrumentKind.SHARE)},
    {"basis": replace(BASIS, receipts=(ExitReceipt(AT + DAY, "future", _Rub(2), ZERO),))},
    {"points": (POINT, POINT)}, {"points": ()}, {"scope": None},
])
def test_RejectInvalidScenarios(changes: dict[str, Any]) -> None:
    """Do not interpret an invalid dated scenario or overlapping fee assumptions."""

    with pytest.raises((ValueError, TypeError)):
        EstimateFundPath(replace(SCENARIO, **changes))


def test_SubMinorPerUnitGrowth():
    """Aggregate daily growth over all three units before determining a monetary result."""

    path = replace(RATE, annual_rate=Decimal("0.42705"), annual_expense=Decimal(0))
    point = replace(POINT, path=path)
    result = _One(point)
    assert result.gross_value == _Rub("300.702")
    assert result.holding.profit_loss == Decimal("0.702")


def test_FractionalGrowthBeforeMultiplyingUnits():
    """Three identical one-third unit returns must give one exact ruble before exit fees."""

    path = replace(RATE, annual_rate=Decimal("0.6"), days_per_year=360)
    point = replace(POINT, path=path, expenses=FundExpenses.INCLUDED)
    result = _One(point)
    assert result.net_value == _Rub(301) and result.holding.profit_loss == Decimal(1)
    tiny = replace(path, annual_rate=Decimal("0.0000000009"))
    assert _One(replace(point, path=tiny)).net_value == _Rub("300.0000000015")

    recurring = _One(point, basis=replace(BASIS, units=1, clean_cost=_Rub(100)))
    assert recurring.reason is FundReason.SETTLEMENT_REQUIRED and recurring.exit is None
    assert recurring.exact_rate_change == Fraction(1, 3) and recurring.rounded_rate_change == _Rub("0.33")
