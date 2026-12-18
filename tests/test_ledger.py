"""Reconcile synthetic fills, posted charges, historical terms and independent marks."""

import json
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
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import Deal, DealKind, QueryDeals, QueryLedgerDeals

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


@pytest.mark.parametrize(("start", "end", "size", "ticker"), [
    (CHANGE - timedelta(hours=1), CHANGE, 1_000_000, "OLD"),
    (CHANGE - timedelta(hours=2), CHANGE - timedelta(hours=1), 10, "OLD"),
    (CHANGE - timedelta(days=1), CHANGE, 10, "OTHER"),
], ids=["same-size-partial-overlap", "conflict-outside-fill", "conflicting-alias"])
def test_LedgerRejectsOverlappingLotPeriodsBeforeSelectingFills(
    start: datetime, end: datetime, size: int, ticker: str,
) -> None:
    """Direct lot periods must satisfy the same interval rules as sourced terms."""

    fill = replace(
        BUY, instrument_id="uid:share", instrument_namespace="uid", instrument_aliases=(("ticker", "OLD"),),
    )
    old = LotPeriod(
        fill.instrument_id, CHANGE - timedelta(days=1), CHANGE, 1_000_000,
        fill.instrument_namespace, fill.instrument_aliases,
    )
    other = replace(old, start=start, end=end, lot_size=size, instrument_aliases=(("ticker", ticker),))

    for terms in permutations((old, other)):
        with pytest.raises(UnresolvedHistory, match="historical lot terms"):
            ReconcileLedger("demo", [fill], lot_history=iter(terms))


def test_LedgerAcceptsEquivalentLotPeriodsAcrossOffsets() -> None:
    """Duplicate evidence in another UTC offset must preserve units, cash and posted fees."""

    old = LotPeriod("uid:share", CHANGE - timedelta(days=1), CHANGE, 1_000_000, "uid")
    offset = timezone(timedelta(hours=3))
    duplicate = replace(old, start=old.start.astimezone(offset), end=old.end.astimezone(offset))
    legacy = replace(old, instrument_namespace=None, lot_size=10)
    rows = tuple(replace(row, instrument_id=old.instrument_id, instrument_namespace="uid") for row in (BUY, FEE))
    expected = ReconcileLedger("demo", rows, lot_history=(old,))
    actual = ReconcileLedger("demo", rows, lot_history=(legacy, duplicate, old))

    assert actual.movements[0].Lots == 2, "A raw identifier was mistaken for a namespaced instrument"
    assert actual == expected, "Duplicate terms changed the ledger"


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
    {"accrued_in_payment": "false"}, {"accrued_in_payment": 0},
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

    projection = QueryLedgerDeals(ledger)
    summary = projection.data["summary"]
    assert summary["buyTotal"] == {"rub": Decimal("-2010.50")}, "The query counted accrued interest twice"
    assert summary["brokerCom"] == {"usd": fee}, "A fee was omitted or posted twice"
    assert summary["opsCount"] == 2 and len(projection.data["operations"]) == 3, "Replay changed execution counts"
    details = [row for row in projection.data["operations"] if row["kind"] == "buy"]
    assert [row["lot_size"] for row in details] == [10, 1], "The query replaced historical terms"
    assert all(row["units"] == 10 for row in details), "Executed units changed while projecting lots"
    assert all(row["clean"] == -1000 and row["accrued"] == Decimal("-5.25") for row in details), (
        "The projection lost the separate clean and accrued components"
    )


@pytest.mark.parametrize("history", [{}, "", b"", bytearray(), memoryview(b""), None, [None], [{}]])
def test_InvalidLotHistoryCannotBecomeUnknownTerms(history):
    """Distinguish a broken history response from a valid gap in instrument terms."""

    with pytest.raises(UnresolvedHistory, match="lot"):
        ReconcileLedger("demo", [BUY], lot_history=history)


@pytest.mark.parametrize("instrument", ["", "share ", " share", None])
def test_InvalidHistoricalInstrumentDoesNotHideConflictingTerms(instrument):
    """A malformed instrument identity must not disappear during interval selection."""

    old = LotPeriod("share", CHANGE - timedelta(days=1), CHANGE, 10)
    malformed = replace(old, instrument_id=instrument, lot_size=1)

    with pytest.raises(UnresolvedHistory, match="instrument"):
        ReconcileLedger("demo", [BUY], lot_history=iter([old, malformed]))


def test_LedgerRequiresAnUnambiguousScope():
    """A padded account key cannot form a second ledger for the same account."""

    with pytest.raises(UnresolvedHistory, match="account"):
        ReconcileLedger("demo ", [replace(BUY, account_id="demo ")])


def test_ValidMissingHistoricalTermsPreservePublishedMovement():
    """Absence of evidence leaves lots unknown without discarding units or a posted fee."""

    ledger = ReconcileLedger("demo", [BUY, FEE], lot_history=iter(()))
    fill, charge = ledger.movements
    assert fill.Lots is None and fill.posting.units == BUY.units, "Missing terms changed the execution"
    assert charge.amount == FEE.payment, "Missing terms erased the posted fee"


@pytest.mark.parametrize("format_name", ["json", "yaml", "csv", "xml"])
def test_DealIdentitiesSurviveOverlappingWindowsAndExports(format_name):
    """Keep local event keys unique by order and kind, even when keys contain separators."""

    first = replace(BUY, order_key="order:buy:key", event_key='x,"1"')
    other = replace(BUY, event_key='key:buy:x,"1"', operation_id="operation-3")
    third = replace(BUY, order_key="other", event_key=first.event_key, operation_id="operation-4")
    charge = replace(FEE, order_key=first.order_key, event_key=first.event_key)
    revision = [replace(first, operation_id="a-revised"), replace(charge, operation_id="b-revised")]
    rows = (first, other, third, charge)
    initial = QueryLedgerDeals(ReconcileLedger("demo", rows))
    projection = QueryLedgerDeals(ReconcileLedger("demo", [*revision, *reversed(rows)]))
    wire = SerializeProjection(projection.name, projection.data, format=format_name)
    result = DeserializeProjection(wire, format=format_name)["data"]
    operations = result["operations"]
    identities = [row["source_id"] for row in operations]
    assert len(set(identities)) == len(operations) == 4, "Scoped event keys collided or replay was counted twice"
    assert identities == [row["source_id"] for row in initial.data["operations"]], "New operation IDs changed identity"
    assert result["summary"]["buyTotal"] == {"rub": Decimal(-60000)}, "An identical legitimate fill disappeared"
    assert result["summary"]["brokerCom"] == {"rub": Decimal("-0.20")}, "A charge appeared twice after replay"

    for row in operations:
        assert json.loads(row["source_id"]) == [row["order_key"], row["kind"], row["event_key"]], (
            "The original order, kind and event must be recoverable without ambiguous delimiters"
        )
        assert row["lot_size"] is None, "A query invented historical lot evidence"

    revised = [row["source_ids"] for row in operations if row["order_key"] == first.order_key]
    assert revised == [["a-revised", "operation-1"], ["b-revised", "operation-2"]], "The source audit trail changed"


def test_DealProjectionRefusesMixedAccountsOrDuplicateEvents():
    """Reject an assembled ledger that bypasses single-account reconciliation."""

    one = ReconcileLedger("demo", [BUY])
    other = ReconcileLedger("other", [replace(FEE, account_id="other")])

    with pytest.raises(UnresolvedHistory, match="account"):
        QueryLedgerDeals(replace(one, movements=one.movements + other.movements))

    with pytest.raises(UnresolvedHistory, match="account"):
        QueryLedgerDeals(replace(one, account_id=" "))

    total, = one.totals
    doubled = replace(total, clean=total.clean * 2, amount=total.amount * 2)

    with pytest.raises(ValueError, match="unique"):
        QueryLedgerDeals(replace(one, movements=one.movements * 2, totals=(doubled,)))


@pytest.mark.parametrize("change", ["side", "instrument", "duplicate", "totals"])
def test_ConsistentCashCannotHideConflictingOrderEvidence(change):
    """Keep ledger validation, conversion and reporting aligned for reconstructed records."""

    next_fill = replace(BUY, order_key="second", event_key="other", operation_id="another")

    if change == "side":
        next_fill = replace(next_fill, kind=PostingKind.SELL, payment=BUY.payment.copy_negate())

    elif change == "instrument":
        next_fill = replace(next_fill, instrument_id="different")

    elif change == "duplicate":
        next_fill = replace(next_fill, event_key=BUY.event_key)

    ledger = ReconcileLedger("demo", [BUY, next_fill])
    assert ledger.ConvertCash("RUB", {}) == ledger.totals[0].amount, "Separate orders were combined"
    first, second = ledger.movements

    if change == "totals":
        invalid = replace(ledger, totals=())

    else:
        altered = replace(second, posting=replace(second.posting, order_key=BUY.order_key))
        invalid = replace(ledger, movements=(first, altered))

    with pytest.raises(UnresolvedHistory):
        invalid.CheckCash()

    with pytest.raises(UnresolvedHistory):
        invalid.ConvertCash("RUB", {})

    with pytest.raises(UnresolvedHistory):
        QueryLedgerDeals(invalid)


def test_DealProjectionPreservesEmptyAndExactTotals():
    """A query must handle an empty ledger and the full exact precision accepted by reconciliation."""

    assert QueryLedgerDeals(ReconcileLedger("demo", ())) == QueryDeals(()), "Empty summaries diverged"
    payment = Decimal("-" + "1" * 65)
    ledger = ReconcileLedger("demo", [replace(BUY, payment=payment)])
    summary = QueryLedgerDeals(ledger).data["summary"]
    assert summary["buyTotal"] == {"rub": payment}, "Projection precision differs from the ledger"


@pytest.mark.parametrize("reply", [{}, "", b"", bytearray(), memoryview(b""), None, [None]])
def test_MalformedDealStreamIsNotAnEmptyReport(reply):
    """Reject invalid response envelopes before generating a successful empty summary."""

    with pytest.raises(UnresolvedHistory, match="deal"):
        QueryDeals(reply)


def test_MalformedDealPaymentIsNotAConfirmedCharge():
    """Malformed normalized fees must not leak attribute errors or become assumed zeroes."""

    with pytest.raises(ValueError, match="exact amount"):
        QueryDeals([Deal("fee", DealKind.BROKER_FEE, {}, True)])


@pytest.mark.parametrize("change", ["mapping", "missing", "amount", "components", "totals", "source", "duplicate", "lot"])
def test_DealProjectionRequiresVerifiedMovementAndTotals(change):
    """Reject missing movements, fabricated amounts and ambiguous evidence even if NAV is unchanged."""

    source = ReconcileLedger("demo", [BUY, FEE])
    fill, charge = source.movements
    total, = source.totals

    if change == "mapping":
        invalid = replace(source, movements={})

    elif change == "missing":
        invalid = replace(source, movements=())

    elif change == "amount":
        invalid = replace(source, movements=(replace(fill, amount=Decimal(99)), charge))

    elif change == "components":
        fake = replace(fill, clean=fill.clean + 1, accrued=fill.accrued - 1)
        invalid = replace(source, movements=(fake, charge))

    elif change == "totals":
        invalid = replace(source, totals=(replace(total, amount=total.amount + Decimal("0.000000001")),))

    elif change == "source":
        invalid = replace(source, movements=(fill, replace(charge, source_ids=("different",))))

    elif change == "duplicate":
        invalid = replace(source, movements=(fill, replace(charge, source_ids=charge.source_ids * 2)))

    else:
        invalid = replace(source, movements=(replace(fill, lot_size=True), charge))

    with pytest.raises(UnresolvedHistory):
        QueryLedgerDeals(invalid)


def test_ConfirmedZeroCannotBeReplacedByMissingFee():
    """Preserve zero evidence even though removing the fee leaves net cash unchanged."""

    source = ReconcileLedger("demo", [BUY, replace(FEE, payment=Decimal(0))])
    fill, _ = source.movements
    total, = source.totals
    assert QueryLedgerDeals(source).data["summary"]["brokerCom"] == {"rub": Decimal(0)}, "Confirmed zero fee missing"

    with pytest.raises(UnresolvedHistory):
        QueryLedgerDeals(replace(source, movements=(fill,)))

    with pytest.raises(UnresolvedHistory):
        QueryLedgerDeals(replace(source, totals=(replace(total, posted_fees=None),)))


def test_ExactPageReplayAndThreePostedFees():
    """Reconcile overlapping pages with three real fees, one replay and a sub-kopeck fill."""

    fills = [
        replace(BUY, units=1, payment=-Decimal(value), event_key=f"buy-{index}", operation_id=f"b-{index}")
        for index, value in enumerate(("0.123", "0.234", "0.345", "0.004"))
    ]
    fees = [replace(FEE, payment=Decimal("-0.01"), event_key=f"fee-{i}", operation_id=f"f-{i}") for i in range(3)]
    first = ReconcileLedger("demo", fills[:3] + fees)
    assert first.totals[0].clean == Decimal("-0.702")
    assert first.totals[0].posted_fees == Decimal("-0.03")

    for cut in (1, 2, 3):
        pages = [*fills[:cut], *fees, *fills[cut - 1:], fees[1]]
        ledger = ReconcileLedger("demo", reversed(pages))
        total, = ledger.totals
        assert total.clean == Decimal("-0.706") and total.amount == Decimal("-0.736")
        assert total.posted_fees == Decimal("-0.03") and len(ledger.movements) == 7
        assert MeasurePerformance("RUB", -total.amount, Decimal("1.442")).profit_loss == Decimal("0.706")
