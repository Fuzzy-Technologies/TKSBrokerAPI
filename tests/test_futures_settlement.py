"""Reconcile synthetic futures settlements with independent contract and cash controls."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, localcontext
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tksbrokerapi.connectors.contract import InstrumentKind
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney, DecodeQuotation
from tksbrokerapi.domain.money import FxRate, Money, OrderCharges, Quotation
from tksbrokerapi.exit_profit import (
    BrokerMark,
    EstimateExitProfit,
    ExitBasis,
    ExitReason,
    ExitSale,
    ExitStatus,
)
from tksbrokerapi.futures_settlement import (
    EstimateFuturesSettlement,
    FuturesBasis,
    FuturesFee,
    FuturesPeriod,
    FuturesPosition,
    FuturesSide,
    MarginPosting,
    SettlementReason,
)

START = datetime(2026, 12, 9, 15, tzinfo=UTC)
BOUNDARY = START + timedelta(days=1)
END = START + timedelta(days=2)
EXPIRY = START + timedelta(days=3)
INSTRUMENT = "future-A"


def Rub(value: str | int) -> Money:
    """Express a synthetic amount in major currency units."""

    return Money(value, "RUB")


def Points(value: str | int) -> Quotation:
    """Label an exact futures quote in points."""

    return Quotation(value, "points")


FEE = FuturesFee(INSTRUMENT, START, "entry order", OrderCharges(estimated_fee=Rub(3), posted_fee=Rub(0)))
BASIS = FuturesBasis(INSTRUMENT, START, "allocated capital", Rub(400))
POSITION = FuturesPosition(
    instrument_id=INSTRUMENT, kind=InstrumentKind.FUTURE, source="opening fill",
    opened_at=START, as_of=END, expiry=EXPIRY, side=FuturesSide.LONG, contracts=2,
    entry=Points(100), currency="RUB", history_complete=True, fees=(FEE,),
)
FIRST = FuturesPeriod(
    instrument_id=INSTRUMENT, source="clearing", start=START, end=BOUNDARY,
    price=Points(102), tick=Points("0.5"), tick_value=Rub(10),
    posted=(MarginPosting(INSTRUMENT, BOUNDARY, "vm1", Rub(80)),),
)
SECOND = replace(FIRST, source="current", start=BOUNDARY, end=END, price=Points(103), posted=())
PERIODS = (FIRST, SECOND)


@pytest.mark.parametrize("side", [FuturesSide.LONG, FuturesSide.SHORT])
def test_SignedSettlementAndTypedExit(side: FuturesSide) -> None:
    """Reconcile the 120 / 80 / 40 control and keep the broker mark out of returns."""

    position = replace(POSITION, side=side)
    periods = (replace(FIRST, posted=(MarginPosting(INSTRUMENT, BOUNDARY, "vm1", Rub(side * 80)),)), SECOND)
    mark = BrokerMark(INSTRUMENT, 2, END, "provider", Rub(9999))

    with localcontext(prec=1):
        result = EstimateFuturesSettlement(position, periods, return_basis=BASIS, broker_mark=mark)

    assert result.status is ExitStatus.ESTIMATED and not result.reasons, "Complete settlement became unavailable"
    assert result.broker_mark == mark and result.periods == periods, "Input provenance was lost"
    assert result.gross_price_change == Rub(side * 120), "Two contracts must each earn six ticks"
    assert result.posted_variation_margin == Rub(side * 80), "The earlier clearing changed sign or scale"
    assert result.unsettled_change == result.net_change == Rub(side * 40), "Posted margin must be removed once"
    assert result.fees == Rub(0), "A posted zero is final"
    assert result.exit_performance and result.exit_performance.return_percent == side * 10, "Wrong return basis"
    assert result.total_holding and result.total_holding.profit_loss == side * 120, "Collateral or mark entered P&L"
    assert result.break_even_date is result.tax_effect is None, "A point estimate cannot establish a recovery date"

    with pytest.raises(FrozenInstanceError):
        result.status = ExitStatus.REALIZED  # type: ignore[misc]


def test_ShortReversalAfterClearing() -> None:
    """Two shorts lose four ticks each at clearing, then earn six each on the decline."""

    position = replace(POSITION, side=FuturesSide.SHORT)
    first = replace(FIRST, posted=(MarginPosting(INSTRUMENT, BOUNDARY, "vm1", Rub(-80)),))
    second = replace(SECOND, price=Points(99))
    result = EstimateFuturesSettlement(position, (first, second), return_basis=BASIS)
    assert result.gross_price_change == Rub(40), "The move from 102 to 99 must reverse the short's initial loss"
    assert result.net_change == Rub(120), "The earlier debit was already settled at 102"


def test_ChangingTickAndPartialExit() -> None:
    """Apply new tick economics to the next interval and no earlier exposure."""

    first = replace(FIRST, price=Points(101), posted=(MarginPosting(INSTRUMENT, BOUNDARY, "vm1", Rub(20)),))
    changed = replace(SECOND, tick=Points("0.25"), tick_value=Rub(5))
    one = replace(POSITION, contracts=1)
    result = EstimateFuturesSettlement(one, (first, changed), return_basis=BASIS)
    assert result.gross_price_change == Rub(60) and result.unsettled_change == Rub(40), "Term boundary counted twice"
    repriced = EstimateFuturesSettlement(one, (first, replace(changed, tick_value=Rub(7))), return_basis=BASIS)
    assert repriced.gross_price_change == Rub(76), "Do not reprice earlier settlements at the latest tick value"
    partial = EstimateFuturesSettlement(POSITION, (replace(FIRST, closed=1), SECOND), return_basis=BASIS)
    assert partial.closed_change == Rub(40) and partial.open_change == Rub(60), "Exit must apply after interval gain"
    assert partial.gross_price_change == Rub(100), "A closed contract earned a later tick"
    assert partial.posted_variation_margin == Rub(80) and partial.net_change == Rub(20), "Earlier posting rescaled"


def test_ChargesAndCurrencyAtEachBoundary() -> None:
    """Translate signed movements, costs and the explicit denominator at their own dated rates."""

    entry_fx, first_fx, final_fx = (FxRate("USD", "RUB", n) for n in (80, 90, 100))
    basis = replace(BASIS, cash=Money(400, "USD"), fx=entry_fx)
    fees = (
        replace(FEE, charges=OrderCharges(posted_fee=Money(1, "USD")), fx=entry_fx),
        FuturesFee(INSTRUMENT, END, "exit order", OrderCharges(estimated_fee=Money(2, "USD")), final_fx),
    )
    position = replace(POSITION, currency="usd", fees=fees)
    credit = MarginPosting(INSTRUMENT, BOUNDARY, "vm1", Money(80, "USD"))
    first = replace(FIRST, tick_value=Money(10, "USD"), posted=(credit,), fx=first_fx)
    second = replace(SECOND, tick_value=Money(10, "USD"), fx=final_fx)
    result = EstimateFuturesSettlement(position, (first, second), return_basis=basis, report_currency="rub")
    assert result.net_change == Money(37, "USD"), "Two independent charges must be deducted once"
    report = result.report
    assert report and report.gross_price_change == Rub(11_200), "A single FX rate replaced the dated evidence"
    assert report.posted_variation_margin == Rub(7200) and report.fees == Rub(280), "Posting or charge FX changed"
    assert report.net_change == Rub(3720), "Expected remaining 40 USD at 100 less both fees"
    assert result.native_at_exit == Rub(3700) and result.fx_revaluation == Rub(20), "Dated fee FX effect lost"
    assert report.exit_performance and report.exit_performance.return_percent == Decimal("11.625"), "Wrong basis FX"
    assert report.total_holding and report.total_holding.profit_loss == 10_920, "Reported total double-counted margin"

    for incomplete, periods, missing in (
        (position, (first, second), replace(basis, fx=None)),
        (position, (replace(first, fx=None), second), basis),
        (replace(position, fees=(replace(fees[0], fx=None), fees[1])), (first, second), basis),
    ):
        native = EstimateFuturesSettlement(incomplete, periods, return_basis=missing, report_currency="RUB")
        assert native.report is None and native.reasons == (ExitReason.MISSING_FX,), "Missing FX cannot be imputed"
        assert native.net_change == result.net_change and native.status is ExitStatus.ESTIMATED, "Native result lost"


def test_ExpiryAndEarlyClosure() -> None:
    """Demand an explicit last settlement and prohibit valuation past expiry."""

    expiring = replace(POSITION, expiry=END)
    incomplete = EstimateFuturesSettlement(expiring, PERIODS, return_basis=BASIS)
    assert incomplete.reasons == (SettlementReason.MISSING_TERMINAL,), "A mark cannot replace terminal settlement"
    terminal = replace(SECOND, terminal=True, posted=(MarginPosting(INSTRUMENT, END, "vm2", Rub(40)),))
    final = EstimateFuturesSettlement(expiring, (FIRST, terminal), return_basis=BASIS)
    assert final.closed_change == Rub(120) and final.open_change == Rub(0), "Expiry must close all remaining contracts"
    assert final.net_change == Rub(0), "Terminal posting was counted twice"
    early = EstimateFuturesSettlement(POSITION, (FIRST, replace(SECOND, closed=2)), return_basis=BASIS)
    assert early.closed_change == final.closed_change, "The same endpoint gives the same gross change"

    with pytest.raises(ValueError, match="expiry"):
        EstimateFuturesSettlement(replace(POSITION, expiry=BOUNDARY), PERIODS, return_basis=BASIS)


@pytest.mark.parametrize(("position", "periods", "reason"), [
    (replace(POSITION, expiry=None), PERIODS, SettlementReason.MISSING_EXPIRY),
    (replace(POSITION, history_complete=False), PERIODS, SettlementReason.INCOMPLETE_HISTORY),
    (POSITION, (), SettlementReason.INCOMPLETE_HISTORY),
    (POSITION, (FIRST,), SettlementReason.INCOMPLETE_HISTORY),
    (POSITION, (SECOND,), SettlementReason.INCOMPLETE_HISTORY),
    (POSITION, (FIRST, replace(SECOND, start=BOUNDARY - timedelta(seconds=1))), SettlementReason.INCOMPLETE_HISTORY),
    (POSITION, (FIRST, replace(SECOND, start=BOUNDARY + timedelta(seconds=1))), SettlementReason.INCOMPLETE_HISTORY),
    (POSITION, (FIRST, replace(SECOND, tick=None)), ExitReason.MISSING_TICK),
    (POSITION, (FIRST, replace(SECOND, tick_value=None)), SettlementReason.MISSING_TICK_VALUE),
    (POSITION, (FIRST, replace(SECOND, price=Quotation(103, "RUB"))), SettlementReason.QUOTE_UNIT),
    (POSITION, (FIRST, replace(SECOND, tick_value=Money(10, "USD"))), SettlementReason.CURRENCY),
    (POSITION, (replace(FIRST, posted=(MarginPosting(INSTRUMENT, BOUNDARY, "vm1", Money(80, "USD")),)), SECOND),
     SettlementReason.CURRENCY),
    (replace(POSITION, fees=(replace(FEE, charges=OrderCharges(posted_fee=Money(1, "USD"))),)),
     PERIODS, SettlementReason.CURRENCY),
])
def test_UnknownTermsNeverBecomeSpot(
    position: FuturesPosition, periods: tuple[FuturesPeriod, ...], reason: SettlementReason | ExitReason,
) -> None:
    """Require the specific limitation and withhold unverified cash."""

    result = EstimateFuturesSettlement(position, periods, return_basis=BASIS)
    assert result.status is ExitStatus.UNAVAILABLE and result.reasons == (reason,), "Missing limitation"
    assert result.gross_price_change is result.net_change is None, "Missing terms manufactured cash"


def test_UnknownFeesMarginAndDenominator() -> None:
    """Retain independently known gross change when a dependent metric cannot be reported."""

    for fees in (None, (), (replace(FEE, charges=OrderCharges()),)):
        result = EstimateFuturesSettlement(replace(POSITION, fees=fees), PERIODS, return_basis=BASIS)
        assert result.reasons == (SettlementReason.MISSING_FEES,) and result.net_change is None, "Fee became zero"
        assert result.unsettled_change == Rub(40), "Known pending change lost"

    result = EstimateFuturesSettlement(POSITION, (replace(FIRST, posted=None), SECOND), return_basis=BASIS)
    assert result.reasons == (SettlementReason.MISSING_MARGIN,) and result.net_change is None, "Posting assumed absent"
    assert result.gross_price_change == Rub(120), "Price evidence is independent of margin posting history"

    for basis, reason in ((None, SettlementReason.MISSING_BASIS), (replace(BASIS, cash=Rub(0)), ExitReason.ZERO_BASIS)):
        result = EstimateFuturesSettlement(POSITION, PERIODS, return_basis=basis)
        assert result.reasons == (reason,) and result.status is ExitStatus.UNAVAILABLE, "Basis must be explicit"
        assert result.exit_performance is None and result.net_change == Rub(40), "Missing basis changed economic gain"


def test_DerivativeCapabilitiesAndNormalizedWireUnits() -> None:
    """Integrate exact wire decoders and confirm the spot exit path still rejects derivatives."""

    price = DecodeQuotation({"units": "103", "nano": 0}, unit="points")
    value = DecodeMoney({"units": "10", "nano": 1, "currency": "rub"})
    second = replace(SECOND, price=price, tick_value=value)
    result = EstimateFuturesSettlement(POSITION, (FIRST, second), return_basis=BASIS, report_currency="RUB")
    assert result.report and result.report.net_change == Rub("40.000000004"), "Nanos lost in the point conversion"

    for kind in (InstrumentKind.FUTURE, InstrumentKind.OPTION):
        basis = ExitBasis(INSTRUMENT, kind, 2, START, "entry", Rub(100), FEE.charges)
        sale = ExitSale(INSTRUMENT, 2, END, "mark", price, OrderCharges())
        assert EstimateExitProfit(basis, sale).status is ExitStatus.UNSUPPORTED, "Derivative fell through to spot"

    option = EstimateFuturesSettlement(replace(POSITION, kind=InstrumentKind.OPTION), (), return_basis=None)
    assert option.status is ExitStatus.UNSUPPORTED and option.net_change is None, "An option needs a separate model"


@pytest.mark.parametrize("change", [
    {"side": 1}, {"history_complete": 1}, {"contracts": True}, {"contracts": 0}, {"source": " bad"},
    {"opened_at": START.replace(tzinfo=None)}, {"fees": [FEE]}, {"fees": (FEE, FEE)},
    {"fees": (replace(FEE, source="vm1"),)}, {"fees": (replace(FEE, at=EXPIRY),)},
    {"fees": (replace(FEE, charges=OrderCharges(accrued_interest=Rub(1))),)},
])
def test_RejectInvalidPosition(change: dict[str, Any]) -> None:
    """No implicit side, missing time zone, bond charge or repeated order is valid evidence."""

    with pytest.raises((TypeError, ValueError)):
        EstimateFuturesSettlement(replace(POSITION, **change), PERIODS, return_basis=BASIS)


@pytest.mark.parametrize("change", [
    {"terminal": True}, {"start": END}, {"instrument_id": "another"}, {"closed": 3}, {"closed": True},
    {"price": Points("102.25")}, {"tick": Points(0)}, {"tick_value": Rub(-1)}, {"posted": []},
    {"posted": (FEE,)}, {"posted": FIRST.posted}, {"fx": FxRate("USD", "RUB", 90)},
    {"posted": (MarginPosting(INSTRUMENT, END, "vm1", Rub(40)),)},
])
def test_RejectInvalidPeriod(change: dict[str, Any]) -> None:
    """Reject off-grid movements, wrong scope, repeated postings and unsupported reversals."""

    with pytest.raises((TypeError, ValueError)):
        EstimateFuturesSettlement(POSITION, (FIRST, replace(SECOND, **change)), return_basis=BASIS)


@pytest.mark.parametrize("instrument", ["", "other"])
def test_RejectAggregateOrForeignPosting(instrument: str) -> None:
    """An account total can have its own operation ID alongside a valid instrument event."""

    credit = MarginPosting(INSTRUMENT, BOUNDARY, "vm1", Rub(80))
    additional = MarginPosting(instrument, BOUNDARY, "separate-id", Rub(80))

    with pytest.raises(ValueError, match="selected instrument"):
        EstimateFuturesSettlement(POSITION, (replace(FIRST, posted=(credit, additional)), SECOND), return_basis=BASIS)


def test_RejectInvalidEvidence() -> None:
    """Keep provenance consistent across the comparison mark, denominator and interval list."""

    with pytest.raises(TypeError):
        EstimateFuturesSettlement(POSITION, [FIRST, SECOND], return_basis=BASIS)  # type: ignore[arg-type]

    with pytest.raises(ValueError, match="basis"):
        EstimateFuturesSettlement(POSITION, PERIODS, return_basis=replace(BASIS, cash=Rub(-1)))

    with pytest.raises(ValueError, match="broker mark"):
        mark = BrokerMark(INSTRUMENT, 1, END, "foreign quantity", Rub(999))
        EstimateFuturesSettlement(POSITION, PERIODS, return_basis=BASIS, broker_mark=mark)

    with pytest.raises(ValueError, match="closing quantity"):
        EstimateFuturesSettlement(POSITION, (replace(FIRST, closed=2), SECOND), return_basis=BASIS)

    with pytest.raises(ValueError, match="tick grid"):
        off_grid = replace(POSITION, entry=Points("100.25"))
        EstimateFuturesSettlement(off_grid, (replace(FIRST, price=Points("102.25")), SECOND), return_basis=BASIS)


def test_RepeatedWallHourIsAnActualInterval() -> None:
    """Two distinct instants with equal local representations still accrue one movement."""

    start = datetime(2026, 10, 25, 1, 30, tzinfo=ZoneInfo("Europe/London"))
    end = start.replace(fold=1)
    position = replace(POSITION, opened_at=start, as_of=end, fees=(replace(FEE, at=start),))
    period = replace(FIRST, start=start, end=end, posted=(MarginPosting(INSTRUMENT, end, "vm", Rub(80)),))
    result = EstimateFuturesSettlement(position, (period,), return_basis=replace(BASIS, at=start))
    assert result.gross_price_change == Rub(80) and result.net_change == Rub(0), "Repeated local hour was dropped"


@pytest.mark.parametrize("fold", [0, 1])
@pytest.mark.parametrize("field", [
    "opening", "as_of", "expiry", "start", "end", "posting", "fee", "basis", "mark",
])
def test_RejectNonexistentSettlementEvidence(field: str, fold: int) -> None:
    """A skipped hour must not alias an actual clearing under either possible offset."""

    gap = datetime(2026, 3, 29, 1, 30, tzinfo=ZoneInfo("Europe/London"), fold=fold)
    alias = gap.astimezone(UTC)
    hour = timedelta(hours=1)
    start = alias + {"opening": 0, "start": 0, "expiry": -2}.get(field, -1) * hour
    end = start + hour

    def At(name: str, valid: datetime) -> datetime:
        """Corrupt just one observation while keeping its apparent UTC instant unchanged."""

        return gap if field == name else valid

    fee = replace(FEE, at=At("fee", end))
    position = replace(
        POSITION, opened_at=At("opening", start), as_of=At("as_of", end),
        expiry=At("expiry", end + hour), fees=(fee,),
    )
    posting = MarginPosting(INSTRUMENT, At("posting", end), "vm", Rub(80))
    period = replace(FIRST, start=At("start", start), end=At("end", end), posted=(posting,))
    basis = replace(BASIS, at=At("basis", end))
    mark = BrokerMark(INSTRUMENT, 2, At("mark", end), "comparison", Rub(80))

    with pytest.raises(ValueError, match="nonexistent local time"):
        EstimateFuturesSettlement(position, (period,), return_basis=basis, broker_mark=mark)


def test_ValidEquivalentOffsetsAcrossTheGap() -> None:
    """A UTC posting and a local settlement can still refer to the same actual instant."""

    london = ZoneInfo("Europe/London")
    start = datetime(2026, 3, 29, 0, 30, tzinfo=london)
    end = datetime(2026, 3, 29, 2, 30, tzinfo=london)
    posted_at = datetime(2026, 3, 29, 1, 30, tzinfo=UTC)
    position = replace(POSITION, opened_at=start, as_of=end, fees=(replace(FEE, at=start),))
    period = replace(FIRST, start=start, end=end, posted=(MarginPosting(INSTRUMENT, posted_at, "vm", Rub(80)),))
    result = EstimateFuturesSettlement(position, (period,), return_basis=replace(BASIS, at=start))
    assert result.status is ExitStatus.ESTIMATED, "Equivalent UTC evidence was rejected"
    assert result.net_change == Rub(0), "The valid posting was missed or credited twice"


def test_SubMinorVariationMargin():
    """Subtract posted margin once without rounding the individual clearing legs."""

    postings = tuple(
        MarginPosting(INSTRUMENT, BOUNDARY, f"vm{index}", Rub(amount))
        for index, amount in enumerate(("0.123", "0.234", "0.345", "0.004"))
    )
    result = EstimateFuturesSettlement(POSITION, (replace(FIRST, posted=postings), SECOND), return_basis=BASIS)
    assert result.posted_variation_margin == Rub("0.706")
    assert result.net_change == Rub("119.294")
