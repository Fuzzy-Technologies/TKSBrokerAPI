"""Reconcile synthetic fills, posted charges, historical terms and independent marks."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from fractions import Fraction
from itertools import permutations

import pytest

from tksbrokerapi.ledger import (
    LotPeriod,
    MeasurePerformance,
    Posting,
    PostingKind,
    ReconcileLedger,
    UnresolvedHistory,
)
from tksbrokerapi.projections import Deal, DealKind, QueryDeals

CHANGE = datetime(2024, 3, 1, tzinfo=UTC)
BUY = Posting(
    "demo", "order", "fill-1", "operation-1", "share", CHANGE - timedelta(seconds=1),
    PostingKind.BUY, "RUB", Decimal(-20000), units=2_000_000,
)
FEE = Posting(
    "demo", "order", "commission", "operation-2", "share", CHANGE,
    PostingKind.FEE, "RUB", Decimal("-0.20"),
)


def test_ReplayOverlappingWindowsKeepsIdenticalRealFillsSeparate():
    """Changed provider operation IDs must neither duplicate charges nor merge equal fills."""

    second = replace(BUY, event_key="fill-2", operation_id="operation-3")
    first_window = [BUY, FEE]
    next_window = [replace(BUY, operation_id="revision-a"), replace(FEE, operation_id="revision-b"), second]
    expected = ReconcileLedger("demo", [*first_window, *next_window])

    for rows in permutations([*first_window, *next_window]):
        assert ReconcileLedger("demo", rows) == expected, "The order of overlapping observations changed the ledger"

    assert len(expected.movements) == 3, "The ledger must keep exactly two purchases and one charge"
    first, other, charge = expected.movements
    assert first.source_ids == ("operation-1", "revision-a"), "The revised purchase lost its provenance"
    assert charge.source_ids == ("operation-2", "revision-b"), "The revised fee lost its provenance"
    assert first.posting.units == other.posting.units == 2_000_000, "Equal lots were collapsed across fills"
    total, = expected.totals
    assert (total.clean, total.posted_fees, total.amount) == (
        Decimal(-40000), Decimal("-0.20"), Decimal("-40000.20"),
    ), "Two executions and one posted charge must reconcile to the cash debit"


@pytest.mark.parametrize("posted", ["0.20", "0.21", "0.22", "0"])
def test_BondCashAndPostedCommissionAreIndependentOfMarks(posted):
    """Clean consideration and coupon accrual enter the debit exactly once."""

    fee = replace(FEE, payment=Decimal(posted).copy_negate(), instrument_id="bond")
    bond = replace(
        BUY, instrument_id="bond", units=2, payment=Decimal("-1925.00"),
        accrued_interest=Decimal(5), accrued_in_payment=True,
    )
    separate = replace(bond, payment=Decimal(-1920), accrued_in_payment=False)
    assert ReconcileLedger("demo", [bond]).totals[0].posted_fees is None, "A missing fee became a confirmed zero"

    with localcontext() as context:
        context.prec = 2
        ledger = ReconcileLedger("demo", [bond, fee, fee])
        alternative = ReconcileLedger("demo", [separate, fee])
        assert ledger.totals == alternative.totals, "Accrued interest was applied twice or omitted"

    total, = ledger.totals
    assert (total.clean, total.accrued) == (Decimal(-1920), Decimal(-5)), "Bond cash components were conflated"
    assert total.posted_fees == -Decimal(posted), "The fee was silently replaced with its estimate"
    assert total.amount == Decimal(-1925) - Decimal(posted), "Posted bond cash did not reconcile"
    basis = total.amount.copy_abs()
    lower = MeasurePerformance("RUB", basis, Decimal(1900))
    higher = MeasurePerformance("RUB", basis, Decimal(1950))
    assert lower.profit_loss < 0 < higher.profit_loss, "A changed mark failed to change unrealized profit"
    assert ledger.totals == alternative.totals, "Changing the mark rewrote a posted cash movement"


@pytest.mark.parametrize(("units", "expected"), [(1_000_000, [1, 10]), (2_000_000, [2, 20])])
def test_HistoricalLotRevisionUsesActualExecutionTime(units, expected):
    """Use the lot size at each fill, including a single old lot at the UTC boundary."""

    old = LotPeriod("share", CHANGE - timedelta(days=1), CHANGE, 1_000_000)
    current = LotPeriod("share", CHANGE, CHANGE + timedelta(days=1), 100_000)
    first = replace(BUY, units=units)
    later = replace(
        first, operation_id="operation-3", event_key="fill-2",
        occurred_at=CHANGE.astimezone(timezone(timedelta(hours=3))),
    )
    rows = (first, later, FEE)
    dated = ReconcileLedger("demo", rows, lot_history=[current, old])
    partial = ReconcileLedger("demo", rows, lot_history=[current])
    fills = [row for row in dated.movements if row.posting.kind is PostingKind.BUY]
    assert [row.Lots for row in fills] == expected, "The new lot size was applied retroactively"
    assert partial.movements[0].Lots is None, "An unknown historical lot count was guessed from current terms"
    assert all(row.posting.units == units for row in fills), "A lot revision changed executed units"
    assert dated.totals == partial.totals, "A lot revision changed posted principal or fees"
    fractional = ReconcileLedger("demo", [replace(BUY, units=1)], lot_history=[old])
    assert fractional.movements[0].Lots == Fraction(1, 1_000_000), "A sub-lot holding was truncated"


def test_DirectedConversionAndProfitUnits():
    """Convert each currency exactly once and keep amounts distinct from percentage points."""

    sale = replace(
        BUY, order_key="sale", operation_id="operation-4", currency="USD", kind=PostingKind.SELL,
        payment=Decimal("101.25"), accrued_interest=Decimal("1.25"), accrued_in_payment=True,
    )
    ledger = ReconcileLedger("demo", [sale, BUY, FEE])
    rub, usd = ledger.totals
    assert (rub.currency, usd.currency) == ("RUB", "USD"), "Native currency ordering changed"
    assert (usd.clean, usd.accrued) == (Decimal(100), Decimal("1.25")), "Sale cash had the wrong sign"
    assert ledger.ConvertCash("RUB", {("USD", "RUB"): Decimal(90)}) == Decimal("-10887.70"), "FX conversion was duplicated"

    with pytest.raises(UnresolvedHistory):
        ledger.ConvertCash("RUB", {("RUB", "USD"): Decimal(90)})

    performance = MeasurePerformance("USD", Decimal(200), Decimal(215))
    assert performance.profit_loss == Decimal(15), "Profit must be in the supplied currency"
    assert performance.return_percent == Decimal("7.5"), "Return must be in percentage points"
    assert MeasurePerformance("USD", Decimal(0), Decimal(2)).return_percent is None, "Zero cost invented a return"


def test_EmptyLedgerAndAmbiguousExecutionEvidence():
    """Separate valid absence from a conflicting or uncorrelated history."""

    empty = ReconcileLedger("demo", [])
    assert not empty.movements and not empty.totals, "An empty account acquired a synthetic balance"

    with pytest.raises(UnresolvedHistory):
        ReconcileLedger("demo", [BUY, replace(BUY, payment=Decimal(-12), operation_id="changed")])

    with pytest.raises(UnresolvedHistory):
        ReconcileLedger("demo", [FEE, replace(FEE, operation_id="other", payment=Decimal("-0.21"))])

    with pytest.raises(UnresolvedHistory):
        ReconcileLedger("demo", [BUY, replace(FEE, instrument_id="different")])

    with pytest.raises(UnresolvedHistory):
        ReconcileLedger("demo", [BUY, replace(BUY, kind=PostingKind.SELL, payment=Decimal(20))])

    with pytest.raises(UnresolvedHistory):
        ReconcileLedger("demo", [replace(BUY, accrued_interest=Decimal(5))])

    old = LotPeriod("share", CHANGE - timedelta(days=1), CHANGE, 1_000_000)

    with pytest.raises(UnresolvedHistory):
        ReconcileLedger("demo", [BUY], lot_history=[old, replace(old, lot_size=10)])


@pytest.mark.parametrize("change", [
    {"account_id": "different"}, {"event_key": ""}, {"order_key": "  "}, {"operation_id": None},
    {"instrument_id": "missing "}, {"occurred_at": CHANGE.replace(tzinfo=None)}, {"currency": ""},
    {"units": True}, {"units": 0}, {"payment": 0.1}, {"payment": Decimal("NaN")},
    {"payment": Decimal(10)}, {"kind": PostingKind.FEE}, {"kind": PostingKind.SELL},
    {"accrued_interest": Decimal(30000), "accrued_in_payment": True},
])
def test_InvalidPostingNeverProducesTotals(change):
    """Malformed identity, precision and inconsistent signs must abort reconciliation."""

    with pytest.raises(ValueError):
        ReconcileLedger("demo", [replace(BUY, **change)])


@pytest.mark.parametrize("reply", [{}, "", b"", bytearray(), memoryview(b""), None])
def test_InvalidWindowCannotBecomeZeroCash(reply):
    """Distinguish a missing or malformed response from a successful empty posting stream."""

    with pytest.raises(UnresolvedHistory, match="posting"):
        ReconcileLedger("demo", reply)

    empty = ReconcileLedger("demo", iter(()))
    assert not empty.movements and not empty.totals, "A valid empty stream produced cash movements"


@pytest.mark.parametrize("fee", [Decimal(0), Decimal("-0.000000001")])
def test_DealProjectionPreservesReplayedBondCashAcrossLotRevision(fee):
    """Reconcile both sides of a lot revision before projecting fees in a separate currency."""

    old = LotPeriod("bond", CHANGE - timedelta(days=1), CHANGE, 10)
    current = LotPeriod("bond", CHANGE, CHANGE + timedelta(days=1), 1)
    first = replace(
        BUY, instrument_id="bond", units=10, payment=Decimal("-1005.25"),
        accrued_interest=Decimal("5.25"), accrued_in_payment=True,
    )
    second = replace(
        first, operation_id="operation-3", event_key="fill-2", occurred_at=CHANGE,
        payment=Decimal(-1000), accrued_in_payment=False,
    )
    charge = replace(FEE, instrument_id="bond", currency="USD", payment=fee)
    replay = (replace(first, operation_id="revised-fill"), replace(charge, operation_id="revised-fee"))
    ledger = ReconcileLedger("demo", [first, charge, second, *replay], lot_history=[current, old])
    fills = [row for row in ledger.movements if row.posting.kind is PostingKind.BUY]
    assert [row.Lots for row in fills] == [1, 10], "Historical lots crossed the revision boundary"
    assert [row.posting.units for row in fills] == [10, 10], "A lot revision changed executed units"
    rub, usd = ledger.totals
    assert (rub.clean, rub.accrued, rub.amount) == (
        Decimal(-2000), Decimal("-10.50"), Decimal("-2010.50"),
    ), "An overlapping window changed the bond debit"
    assert rub.posted_fees is None and usd.posted_fees == fee, "Fees crossed currency boundaries"

    projection = QueryDeals(
        Deal(row.posting.event_key, DealKind(row.posting.kind), row, posted=True)
        for row in ledger.movements
    )
    summary = projection.data["summary"]
    assert summary["buyTotal"] == {"rub": Decimal("-2010.50")}, "The query counted accrued interest twice"
    assert summary["brokerCom"] == {"usd": fee}, "A fee was omitted or posted twice"
    assert summary["opsCount"] == 2 and len(projection.data["operations"]) == 3, "Replay changed execution counts"
