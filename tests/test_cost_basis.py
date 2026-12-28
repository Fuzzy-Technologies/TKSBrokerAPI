"""Allocate exact acquisition evidence without broker access or order mutation."""

from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal, Inexact, localcontext
from fractions import Fraction
from itertools import product
from math import ceil, floor
from typing import Any, cast

import pytest

from tksbrokerapi.cost_basis import (
    AllocateCostBasis,
    BasisMethod,
    BuildAcquisitionBook,
    CashReceipt,
    ConvertCostBasis,
    FxRateEvidence,
    ReplayCostBasis,
    UnresolvedBasis,
)
from tksbrokerapi.ledger import (
    LotPeriod,
    Posting,
    PostingKind,
    ReconcileLedger,
    UnresolvedHistory,
)

AT = datetime(2026, 12, 1, tzinfo=UTC)


def Buy(
    order: str, event: str, units: int, clean: str, *, at: datetime = AT, accrued: str = "0",
) -> Posting:
    """Create one synthetic purchase whose payment includes any bond accrual."""

    total = Decimal(clean) + Decimal(accrued)
    return Posting(
        "demo", order, event, f"source-{event}", "bond", at, PostingKind.BUY, "RUB",
        -total, units=units, accrued_interest=Decimal(accrued), accrued_in_payment=bool(Decimal(accrued)),
    )


def Fee(order: str, event: str, amount: str, *, at: datetime = AT) -> Posting:
    return Posting(
        "demo", order, event, f"source-{event}", "bond", at, PostingKind.FEE, "RUB", -Decimal(amount),
    )


def Sale(order: str, event: str, units: int, cash: str, *, at: datetime) -> Posting:
    return Posting(
        "demo", order, event, f"source-{event}", "bond", at, PostingKind.SELL, "RUB",
        Decimal(cash), units=units, accrued_in_payment=False,
    )


def IdentifiedOrder(
    order: str,
    uid: str | None,
    side: PostingKind,
    cash: str,
) -> tuple[Posting, Posting]:
    """Create one execution and zero fee with optional future UID evidence."""

    aliases = () if uid is None else (("instrument_uid", uid),)
    at = AT if side is PostingKind.BUY else AT + timedelta(days=1)
    payment = -Decimal(cash) if side is PostingKind.BUY else Decimal(cash)

    def Create(
        event: str,
        source: str,
        occurred_at: datetime,
        kind: PostingKind,
        amount: Decimal,
        units: int = 0,
    ) -> Posting:
        """Construct against either the current or future posting schema."""

        arguments = (
            "demo", order, event, source, "figi:SYNTHETIC001", occurred_at,
            kind, "RUB", amount,
        )
        keywords: dict[str, Any] = {"units": units}
        if kind is not PostingKind.FEE:
            keywords["accrued_in_payment"] = False
        if "instrument_aliases" in Posting.__dataclass_fields__:
            return Posting(
                *arguments,
                **keywords,
                instrument_namespace="figi",
                instrument_aliases=aliases,
            )

        class IdentifiedPosting(Posting):
            """Expose future ledger identity fields to the compatibility test."""

            __slots__ = ()

            @property
            def instrument_namespace(self) -> str:
                """Return the primary native namespace."""

                return "figi"

            @property
            def instrument_aliases(self) -> tuple[tuple[str, str], ...]:
                """Return aliases retained by the posting bridge."""

                return aliases

        return IdentifiedPosting(*arguments, **keywords)

    execution = Create(f"trade-{order}", f"source-{order}", at, side, payment, units=10)
    fee = Create(
        f"fee-{order}", f"fee-source-{order}",
        at + timedelta(microseconds=1), PostingKind.FEE, Decimal(0),
    )

    return execution, fee


def FixtureLedger(*extra: Posting):
    """Build the two-layer acceptance ledger: 2 at 100 and 3 at 110."""

    first = Buy("a", "buy-a", 2, "200")
    second = Buy("b", "buy-b", 3, "330", at=AT + timedelta(seconds=1))
    return ReconcileLedger("demo", [first, Fee("a", "fee-a", ".03"), second, Fee("b", "fee-b", ".06"), *extra])


def _ScopedOrders() -> tuple[Posting, ...]:
    """Give each order the same local fill and charge IDs but distinct evidence."""

    return (
        replace(Buy("A", "1", 1, "100"), operation_id="A-buy"),
        replace(Fee("A", "1", "1"), operation_id="A-fee"),
        replace(Buy("B", "1", 1, "100"), operation_id="B-buy"),
        replace(Fee("B", "1", "3"), operation_id="B-fee"),
    )


@pytest.mark.parametrize("reverse", [False, True])
def test_OrderLocalFeesKeepNativeFillIdentity(reverse: bool) -> None:
    """Changing input order cannot change either fill's charge or its audit evidence."""

    rows = _ScopedOrders()
    ledger = ReconcileLedger("demo", rows[::-1] if reverse else rows)
    book = BuildAcquisitionBook(ledger, "bond", "RUB", expected_units=2)
    assert ledger.totals[0].posted_fees == -4 and book.totals.fee == 4, "acquisition fees diverged from ledger"
    assert [(row.acquisition_key, row.source_ids, row.fee_source_ids, row.fee) for row in book.slices] == [
        ("1", ("A-buy",), ("A-fee",), Decimal(1)),
        ("1", ("B-buy",), ("B-fee",), Decimal(3)),
    ], "one order supplied another order's acquisition fee"


def test_OrderLocalFeesHandleOpaqueKeysAndEarlierSecondOrder() -> None:
    """Keep distinct identities even when concatenating them with a colon would collide."""

    first, fee, second, other_fee = _ScopedOrders()
    earlier = AT - timedelta(seconds=1)
    rows = (
        replace(first, order_key="A:1", event_key="2"), replace(fee, order_key="A:1"),
        replace(second, order_key="A", event_key="1:2", occurred_at=earlier),
        replace(other_fee, order_key="A", occurred_at=earlier),
    )
    book = BuildAcquisitionBook(ReconcileLedger("demo", rows), "bond", "RUB")
    assert [(row.acquisition_key, row.fee) for row in book.slices] == [
        ("1:2", Decimal(3)), ("2", Decimal(1)),
    ], "opaque identities collided or canonical execution order changed"


@pytest.mark.parametrize(("method", "selected", "remaining"), [
    (BasisMethod.FIFO, "0.34", "3.67"),
    (BasisMethod.AVERAGE, "1.00", "3.01"),
])
def test_OrderLocalSplitFillAndPartialExit(method: BasisMethod, selected: str, remaining: str) -> None:
    """Apportion both posted charges for order A while preserving order B's fee."""

    first, fee, second, other_fee = _ScopedOrders()
    rows = (
        replace(first, units=2, payment=Decimal(-200)), Buy("A", "2", 1, "100"),
        replace(fee, payment=Decimal("-.60")), Fee("A", "fee-adjustment", ".41"), second, other_fee,
    )
    ledger = ReconcileLedger("demo", rows)
    book = BuildAcquisitionBook(ledger, "bond", "RUB", method=method, expected_units=4)
    assert [(row.fee, row.fee_source_ids) for row in book.slices] == [
        (Decimal(".67"), ("A-fee", "source-fee-adjustment")),
        (Decimal(".34"), ("A-fee", "source-fee-adjustment")),
        (Decimal(3), ("B-fee",)),
    ], "one posted charge or its evidence was dropped during the order-local split"

    exit_basis = AllocateCostBasis(book, 1)
    assert exit_basis.totals.fee == Decimal(selected), "partial exit took another order's fee"
    assert exit_basis.remaining.totals.fee == Decimal(remaining), "remaining fee was lost or counted twice"
    assert exit_basis.totals.fee + exit_basis.remaining.totals.fee == Decimal("4.01"), "fee conservation failed"

    sale = Sale("C", "1", 1, "110", at=AT + timedelta(days=1))
    after = ReconcileLedger("demo", (*rows, sale))
    replayed = BuildAcquisitionBook(after, "bond", "RUB", method=method, expected_units=3)
    assert replayed.totals == exit_basis.remaining.totals, "confirmed sale disagrees with partial allocation"


def _FeeApportionmentOracle(minor_units: int, weights: tuple[int, ...]) -> tuple[int, ...]:
    """Enumerate conserving allocations and minimize their error from the exact quotas."""

    total_weight = sum(weights)
    quotas = tuple(Fraction(minor_units * weight, total_weight) for weight in weights)
    options = (range(floor(quota), ceil(quota) + 1) for quota in quotas)
    candidates = (parts for parts in product(*options) if sum(parts) == minor_units)

    # Prefer earlier executions when several allocations have the same error.
    return min(candidates, key=lambda parts: (
        sum((part - quota) ** 2 for part, quota in zip(parts, quotas, strict=True)),
        tuple(-part for part in parts),
    ))


@pytest.mark.parametrize("fill_units", [(2, 2, 1), (3, 1, 1), (4, 2, 3)])
@pytest.mark.parametrize("quantum", [Decimal("0.01"), Decimal("0.000000001")])
def test_MultiFillFeeAcrossCurrencyPrecisions(fill_units: tuple[int, ...], quantum: Decimal) -> None:
    """Preserve native minor units through multiple fill remainders and a partial exit."""

    total_units = sum(fill_units)

    for minor_units in (0, 1, total_units - 1, total_units, total_units + 1, 2**53 + 1):
        posted_fee = minor_units * quantum
        unit_price = max(Decimal(100), posted_fee * 100)
        fills = tuple(
            Buy("multi", f"fill-{index}", units, str(unit_price * units), at=AT + timedelta(seconds=index))
            for index, units in enumerate(fill_units)
        )
        fee = Fee("multi", "commission", str(posted_fee), at=AT + timedelta(seconds=len(fills)))
        ledger = ReconcileLedger("demo", (fee, *reversed(fills)))
        book = BuildAcquisitionBook(ledger, "bond", "RUB", quantum=quantum, expected_units=total_units)
        expected = _FeeApportionmentOracle(minor_units, fill_units)
        expected_cash = tuple(part * quantum for part in expected)
        context = f"charge={minor_units} minor units, fills={fill_units}, quantum={quantum}"
        assert tuple(row.fee for row in book.slices) == expected_cash, f"incorrect fill fees for {context}"

        allocation = AllocateCostBasis(book, 1)
        selected, left = _FeeApportionmentOracle(expected[0], (1, fill_units[0] - 1))
        assert allocation.totals.fee == selected * quantum, f"incorrect selected fee for {context}"
        assert tuple(row.fee for row in allocation.remaining.slices) == (left * quantum, *expected_cash[1:]), (
            f"incorrect remaining fees for {context}"
        )


def test_ReusedFillCannotSupplyMissingOrConflictingFeeEvidence() -> None:
    """Require each acquisition's posted charge and reject contradictory reports."""

    rows = _ScopedOrders()

    with pytest.raises(UnresolvedBasis, match="missing posted acquisition fee evidence for order B"):
        BuildAcquisitionBook(ReconcileLedger("demo", rows[:-1]), "bond", "RUB")

    with pytest.raises(UnresolvedHistory, match="inconsistent evidence"):
        ReconcileLedger("demo", (*rows, replace(rows[-1], payment=Decimal(-5))))


def test_FifoAndAverageReconcileEveryMinorUnit() -> None:
    """Reproduce #372 and show the selected average basis differs from FIFO."""

    ledger = FixtureLedger()
    fifo = AllocateCostBasis(BuildAcquisitionBook(ledger, "bond", "RUB"), 3)
    average = AllocateCostBasis(BuildAcquisitionBook(
        ledger, "bond", "RUB", method=BasisMethod.AVERAGE,
    ), 3)

    assert (fifo.totals.clean_cost, fifo.totals.fee) == (Decimal(310), Decimal(".05"))
    assert (fifo.remaining.totals.clean_cost, fifo.remaining.totals.fee) == (Decimal(220), Decimal(".04"))
    assert (average.totals.clean_cost, average.totals.fee) == (Decimal(318), Decimal(".05"))
    assert (average.remaining.totals.clean_cost, average.remaining.totals.fee) == (Decimal(212), Decimal(".04"))
    assert {source for row in fifo.selected for source in row.fee_source_ids} == {"source-fee-a", "source-fee-b"}

    for allocation in (fifo, average):
        assert allocation.totals.clean_cost + allocation.remaining.totals.clean_cost == 530
        assert allocation.totals.fee + allocation.remaining.totals.fee == Decimal(".09")
        assert allocation.totals.units + allocation.remaining.totals.units == 5


def test_SuccessiveExitsSplitFillsRemaindersAndHistoricalLots() -> None:
    """Retain a one-cent remainder and historical lot evidence over two exits."""

    first = Buy("split", "part-1", 2, "20.01")
    second = Buy("split", "part-2", 1, "10.00", at=AT + timedelta(microseconds=1))
    fee = Fee("split", "fee", ".01", at=AT + timedelta(seconds=1))
    terms = (
        LotPeriod("bond", AT - timedelta(days=1), AT + timedelta(microseconds=1), 2),
        LotPeriod("bond", AT + timedelta(microseconds=1), AT + timedelta(days=1), 1),
    )
    book = BuildAcquisitionBook(ReconcileLedger("demo", [second, fee, first], lot_history=terms), "bond", "RUB")
    one = AllocateCostBasis(book, 1)
    two = AllocateCostBasis(one.remaining, 1)

    assert one.totals.clean_cost == Decimal("10.01") and one.totals.fee == Decimal(".01")
    assert two.totals.clean_cost == Decimal("10.00") and two.totals.fee == 0
    assert two.remaining.totals.clean_cost == Decimal("10.00")
    assert {row.lot_size for row in (*one.selected, *two.selected, *two.remaining.slices)} == {1, 2}
    assert two.remaining.totals.clean_cost + one.totals.clean_cost + two.totals.clean_cost == Decimal("30.01")


def test_ReplayCostBasisRetainsEachConfirmedExit() -> None:
    """Expose sold slices without changing the existing remaining-book contract."""

    first = Buy("a", "first", 2, "200")
    second = Buy("b", "second", 1, "120", at=AT + timedelta(seconds=1))
    sale = Sale("s", "sale", 2, "230", at=AT + timedelta(days=1))
    ledger = ReconcileLedger("demo", (first, Fee("a", "fee-a", "2"), second, Fee("b", "fee-b", "1"), sale))
    replay = ReplayCostBasis(ledger, "bond", "RUB")

    assert replay.book == BuildAcquisitionBook(ledger, "bond", "RUB")
    assert len(replay.exits) == 1
    assert replay.exits[0].event_key == "sale" and replay.exits[0].source_ids == ("source-sale",)
    assert replay.exits[0].totals.units == 2
    assert replay.exits[0].totals.clean_cost == Decimal(200)
    assert replay.exits[0].totals.fee == Decimal(2)
    assert replay.book.totals.clean_cost == Decimal(120) and replay.book.totals.fee == Decimal(1)


def test_SameTimeTiesPreserveLedgerOrderBeforeReceiptEntitlement() -> None:
    """Use canonical order/event ties and attach a same-time receipt only after postings."""

    buy = Buy("a-buy", "buy", 2, "20")
    sale = Sale("z-sale", "sale", 1, "11", at=AT)
    receipt = CashReceipt(
        "demo", "bond", "same-time-income", ("cash",), AT, "RUB", income=Decimal(3),
    )
    book = BuildAcquisitionBook(
        ReconcileLedger("demo", [sale, buy, Fee("a-buy", "zero-fee", "0")]),
        "bond", "RUB", receipts=[receipt],
    )
    assert book.totals.units == 1 and book.totals.clean_cost == 10 and book.totals.income == 3

    prior_sale = replace(sale, order_key="a-sale")
    later_buy = replace(buy, order_key="z-buy")
    with pytest.raises(UnresolvedBasis, match="insufficient"):
        BuildAcquisitionBook(
            ReconcileLedger("demo", [later_buy, prior_sale, Fee("z-buy", "zero-fee", "0")]), "bond", "RUB",
        )


def test_ReplayConfirmedSaleAndAttachIncomeByEntitlement() -> None:
    """A later buyer receives neither the earlier coupon nor its returned principal."""

    early = Buy("a", "early", 2, "200", accrued="6")
    receipt_at = AT + timedelta(days=1)
    late = Buy("b", "late", 1, "90", at=receipt_at + timedelta(seconds=1))
    sale = Sale("s", "sold", 1, "105", at=receipt_at + timedelta(days=1))
    receipt = CashReceipt(
        "demo", "bond", "coupon-1", ("operation-coupon",), receipt_at, "RUB",
        income=Decimal("40.01"), returned_principal=Decimal(20),
    )
    ledger = ReconcileLedger("demo", [
        late, Fee("b", "late-fee", "0"), sale, early, Fee("a", "early-fee", "0"),
    ])
    book = BuildAcquisitionBook(ledger, "bond", "RUB", receipts=[receipt], expected_units=2)

    assert book.totals == replace(
        book.totals, units=2, clean_cost=Decimal(190), accrued_interest=Decimal(3),
        income=Decimal(20), returned_principal=Decimal(10),
    )
    assert book.totals.fee == 0
    assert all(item.event_key == "coupon-1" for row in book.slices for item in row.receipts)
    assert sum(len(row.receipts) for row in book.slices) == 1, "A post-entitlement buyer inherited a coupon"


def test_AverageBasisPoolsReceiptsWithoutDuplicatingThem() -> None:
    receipt = CashReceipt(
        "demo", "bond", "distribution", ("cash",), AT + timedelta(days=1), "RUB",
        income=Decimal("10.01"), returned_principal=Decimal(5),
    )
    ledger = FixtureLedger()
    allocation = AllocateCostBasis(BuildAcquisitionBook(
        ledger, "bond", "RUB", method=BasisMethod.AVERAGE, receipts=[receipt],
    ), 3)
    assert allocation.totals.income == Decimal("6.01") and allocation.remaining.totals.income == Decimal(4)
    assert allocation.totals.returned_principal == 3 and allocation.remaining.totals.returned_principal == 2
    assert sum(row.units for row in allocation.selected) == 3


def test_AverageBasisPreservesPooledSourcesAndWithholdsCrossDateFx() -> None:
    """Never apply pooled native cost to one arbitrary acquisition-date FX rate."""

    later = AT + timedelta(days=1)
    first = Buy("a", "first", 1, "100")
    second = Buy("b", "second", 1, "200", at=later)
    ledger = ReconcileLedger("demo", [
        first, Fee("a", "fee-first", "0"), second, Fee("b", "fee-second", "0", at=later),
    ])
    allocation = AllocateCostBasis(BuildAcquisitionBook(
        ledger, "bond", "RUB", method=BasisMethod.AVERAGE,
    ), 1)
    expected_sources = {"source-first", "source-second"}
    expected_fee_sources = {"source-fee-first", "source-fee-second"}

    assert allocation.totals.clean_cost == allocation.remaining.totals.clean_cost == 150
    assert allocation.selected[0].acquisition_key == allocation.remaining.slices[0].acquisition_key
    assert allocation.selected[0].acquisition_key == "average:first|second"
    assert set(allocation.selected[0].source_ids) == set(allocation.remaining.slices[0].source_ids) == expected_sources
    assert set(allocation.selected[0].fee_source_ids) == expected_fee_sources
    assert set(allocation.remaining.slices[0].fee_source_ids) == expected_fee_sources

    rates = {
        ("RUB", "USD", AT.date()): FxRateEvidence("RUB", "USD", AT.date(), "day-1", Decimal(".01")),
        ("RUB", "USD", later.date()): FxRateEvidence("RUB", "USD", later.date(), "day-2", Decimal(".02")),
    }
    converted = ConvertCostBasis(allocation, "USD", rates)
    assert converted.totals is None and not converted.missing
    assert converted.unavailable_reason == "average_basis_fx_unsupported"
    assert ConvertCostBasis(allocation, "RUB", {}).totals == allocation.totals

    for dates in ((), (later.date(),), (AT.date(), AT.date())):
        malformed = replace(allocation, selected=(replace(allocation.selected[0], acquisition_dates=dates),))
        rejected = ConvertCostBasis(malformed, "USD", rates)
        assert rejected.totals is None and rejected.unavailable_reason == "invalid_acquisition_dates"

    forged = replace(allocation, selected=(replace(
        allocation.selected[0], acquisition_dates=(allocation.selected[0].occurred_at.date(),),
    ),))
    assert ConvertCostBasis(forged, "USD", rates).unavailable_reason == "average_basis_fx_unsupported"
    contradictory = replace(allocation, method=BasisMethod.FIFO)
    assert ConvertCostBasis(contradictory, "USD", rates).unavailable_reason == "incoherent_allocation"
    contradictory_remainder = replace(allocation, remaining=replace(
        allocation.remaining, method=BasisMethod.FIFO,
    ))
    assert ConvertCostBasis(contradictory_remainder, "USD", rates).unavailable_reason == "incoherent_allocation"

    same_day = AllocateCostBasis(BuildAcquisitionBook(
        FixtureLedger(), "bond", "RUB", method=BasisMethod.AVERAGE,
    ), 3)
    same_day_fx = ConvertCostBasis(same_day, "USD", {
        ("RUB", "USD", AT.date()): FxRateEvidence("RUB", "USD", AT.date(), "same-day", Decimal(".01")),
    })
    assert same_day_fx.totals is None and same_day_fx.unavailable_reason == "average_basis_fx_unsupported"


def test_ConversionUsesAcquisitionAndReceiptDatesOrWithholdsResult() -> None:
    """Reverse or missing FX never implies parity and native evidence survives."""

    receipt_at = AT + timedelta(days=1)
    receipt = CashReceipt(
        "demo", "bond", "coupon", ("cash-1",), receipt_at, "RUB", income=Decimal(10),
    )
    ledger = ReconcileLedger("demo", [Buy("a", "buy", 2, "200"), Fee("a", "fee", "2")])
    allocation = AllocateCostBasis(BuildAcquisitionBook(ledger, "bond", "RUB", receipts=[receipt]), 1)
    entry_rate = FxRateEvidence("RUB", "USD", AT.date(), "central-bank", Decimal(".01"))
    receipt_rate = FxRateEvidence("RUB", "USD", receipt_at.date(), "central-bank", Decimal(".02"))
    rates = {
        ("RUB", "USD", AT.date()): entry_rate,
        ("RUB", "USD", receipt_at.date()): receipt_rate,
    }
    converted = ConvertCostBasis(allocation, "USD", rates)

    assert converted.totals and converted.totals.clean_cost == 1
    assert converted.totals.fee == Decimal(".01") and converted.totals.income == Decimal(".10")
    missing = ConvertCostBasis(allocation, "USD", {("USD", "RUB", AT.date()): entry_rate})
    assert missing.totals is None and len(missing.missing) == 2
    assert missing.unavailable_reason == "missing_rates"
    assert missing.allocation == allocation and missing.allocation.totals.clean_cost == 100

    extra_fifo_date = replace(
        allocation, selected=(replace(
            allocation.selected[0], acquisition_dates=(AT.date(), receipt_at.date()),
        ),),
    )
    assert ConvertCostBasis(extra_fifo_date, "USD", rates).unavailable_reason == "invalid_acquisition_dates"


@pytest.mark.parametrize(
    ("change", "match"),
    [
        ({"history_complete": False}, "incomplete"),
        ({"expected_units": 6}, "custody"),
        ({"expected_units": -1}, "nonnegative"),
        ({"quantum": Decimal(".03")}, "power of ten"),
    ],
)
def test_IncompleteHistoryAndUnmatchedCustodyFailClosed(change: dict[str, Any], match: str) -> None:
    with pytest.raises(ValueError, match=match):
        BuildAcquisitionBook(FixtureLedger(), "bond", "RUB", **change)


def test_TransfersConflictsInsufficientUnitsAndInvalidPrecisionFailClosed() -> None:
    """Do not manufacture basis for transfers, corrections, excess exits or sub-quantum cash."""

    ledger = FixtureLedger()
    book = BuildAcquisitionBook(ledger, "bond", "RUB")
    with pytest.raises(UnresolvedBasis, match="insufficient"):
        AllocateCostBasis(book, 6)
    with pytest.raises(ValueError, match="positive"):
        AllocateCostBasis(book, 0)
    with pytest.raises(UnresolvedBasis, match="representable"):
        BuildAcquisitionBook(
            ReconcileLedger("demo", [Buy("a", "tiny", 1, "1.001"), Fee("a", "tiny-fee", "0")]), "bond", "RUB",
        )

    with pytest.raises(UnresolvedBasis, match="fee evidence"):
        BuildAcquisitionBook(ReconcileLedger("demo", [Buy("a", "unpriced", 1, "1")]), "bond", "RUB")

    receipt = CashReceipt("demo", "bond", "same", ("one",), AT, "RUB", income=Decimal(1))
    conflict = replace(receipt, source_ids=("two",), income=Decimal(2))
    with pytest.raises(UnresolvedBasis, match="conflicting"):
        BuildAcquisitionBook(ledger, "bond", "RUB", receipts=[receipt, conflict])

    wrong = replace(receipt, account_id="other")
    with pytest.raises(UnresolvedBasis, match="account"):
        BuildAcquisitionBook(ledger, "bond", "RUB", receipts=[wrong])


def test_NativeInstrumentNamespacePreventsRawIdentityPooling() -> None:
    """Equal provider values in distinct native namespaces never share basis."""

    def namespaced(
        namespace: str, order: str, event: str, clean: str, kind: PostingKind,
    ) -> Posting:
        arguments = (
            "demo", order, event, f"source-{event}", f"{namespace}:shared", AT,
            kind, "RUB", -Decimal(clean),
        )
        keywords: dict[str, Any] = {
            "units": 10 if kind is PostingKind.BUY else 0,
            "accrued_in_payment": False if kind is PostingKind.BUY else None,
        }
        if "instrument_namespace" in Posting.__dataclass_fields__:
            return Posting(*arguments, **keywords, instrument_namespace=namespace)

        class NamespacedPosting(Posting):
            __slots__ = ()

            @property
            def instrument_namespace(self) -> str:
                return namespace

        return NamespacedPosting(*arguments, **keywords)

    figi = namespaced("figi", "figi-order", "figi-buy", "100", PostingKind.BUY)
    figi_fee = namespaced(
        "figi", "figi-order", "figi-fee", "0", PostingKind.FEE,
    )
    uid = namespaced("instrument_uid", "uid-order", "uid-buy", "200", PostingKind.BUY)
    uid_fee = namespaced(
        "instrument_uid", "uid-order", "uid-fee", "0", PostingKind.FEE,
    )
    ledger = ReconcileLedger("demo", [figi, figi_fee, uid, uid_fee])

    with pytest.raises(UnresolvedBasis, match="custody"):
        BuildAcquisitionBook(ledger, "shared", "RUB", expected_units=20)

    figi_book = BuildAcquisitionBook(
        ledger, "figi:shared", "RUB", instrument_namespace="figi",
    )
    uid_book = BuildAcquisitionBook(
        ledger, "instrument_uid:shared", "RUB", instrument_namespace="instrument_uid",
    )

    assert (figi_book.instrument_namespace, figi_book.totals.units) == ("figi", 10)
    assert (uid_book.instrument_namespace, uid_book.totals.units) == ("instrument_uid", 10)
    assert (figi_book.totals.clean_cost, uid_book.totals.clean_cost) == (100, 200)
    assert AllocateCostBasis(figi_book, 1).instrument_namespace == "figi"

    unscoped_receipt = CashReceipt(
        "demo", "figi:shared", "income", ("cash",), AT, "RUB", income=Decimal(1),
    )
    with pytest.raises(UnresolvedBasis, match="receipt instrument"):
        BuildAcquisitionBook(
            ledger, "figi:shared", "RUB", instrument_namespace="figi",
            receipts=[unscoped_receipt],
        )

    scoped_receipt = replace(unscoped_receipt, instrument_namespace="figi")
    scoped = BuildAcquisitionBook(
        ledger, "figi:shared", "RUB", instrument_namespace="figi",
        receipts=[scoped_receipt],
    )
    assert scoped.totals.income == 1


@pytest.mark.parametrize(
    ("second_uid", "buy", "expected"),
    [
        ("A", True, (20, Decimal(300))),
        ("A", False, (0, Decimal(0))),
        (None, True, (20, Decimal(300))),
        (None, False, (0, Decimal(0))),
    ],
)
def test_MatchingOrMissingNativeAliasesPreserveCrossOrderBasis(
    second_uid: str | None,
    buy: bool,
    expected: tuple[int, Decimal],
) -> None:
    """Accept matching aliases and keep a missing alias distinct from a contradiction."""

    second_side = PostingKind.BUY if buy else PostingKind.SELL
    postings = (
        *IdentifiedOrder("first", "A", PostingKind.BUY, "100"),
        *IdentifiedOrder("second", second_uid, second_side, "200"),
    )
    book = BuildAcquisitionBook(ReconcileLedger("demo", postings), "figi:SYNTHETIC001", "RUB")

    assert (book.totals.units, book.totals.clean_cost) == expected


@pytest.mark.parametrize("buy", [True, False])
def test_ConflictingNativeAliasesRejectCrossOrderBasis(buy: bool) -> None:
    """Never pool or consume basis across contradictory explicit UID aliases."""

    second_side = PostingKind.BUY if buy else PostingKind.SELL
    postings = (
        *IdentifiedOrder("first", "A", PostingKind.BUY, "100"),
        *IdentifiedOrder("second", "B", second_side, "200"),
    )

    with pytest.raises(UnresolvedBasis, match="aliases conflict"):
        BuildAcquisitionBook(ReconcileLedger("demo", postings), "figi:SYNTHETIC001", "RUB")


def test_InputsAndResultsAreImmutable() -> None:
    ledger = FixtureLedger()
    with localcontext() as caller:
        caller.prec = 2
        caller.traps[Inexact] = True
        book = BuildAcquisitionBook(ledger, "bond", "RUB")
        allocation = AllocateCostBasis(book, 1)
    assert book.totals.units == 5 and allocation.remaining.totals.units == 4
    with pytest.raises(FrozenInstanceError):
        cast(Any, allocation).currency = "USD"


def test_SettlementScaleBeforeAllocatingBasis():
    """Keep booked milliruble amounts and allocate each acquisition fee exactly once."""

    rows = []

    for index, value in enumerate(("0.123", "0.234", "0.345", "0.004")):
        at = AT + timedelta(seconds=index)
        rows.extend([Buy(str(index), f"buy-{index}", 1, value, at=at), Fee(str(index), f"fee-{index}", "0.01", at=at)])

    book = BuildAcquisitionBook(ReconcileLedger("demo", reversed(rows)), "bond", "RUB", quantum=Decimal("0.001"))
    selected = AllocateCostBasis(book, 3)
    assert selected.totals.clean_cost == Decimal("0.702") and selected.totals.fee == Decimal("0.03")
    assert selected.remaining.totals.clean_cost == Decimal("0.004")
    assert book.totals.clean_cost == Decimal("0.706")


def test_CurrencyAllocationQuantum():
    """Choose the allocation unit from the settlement currency and reject unsupported defaults."""

    for code, unit in [("JPY", "1"), ("KWD", "0.001"), ("XAU", None)]:
        rows = [replace(row, currency=code) for row in [Buy("order", "fill", 3, "100"), Fee("order", "fee", "1")]]
        ledger = ReconcileLedger("demo", rows)

        if unit is None:
            with pytest.raises(UnresolvedBasis, match="explicit settlement"):
                BuildAcquisitionBook(ledger, "bond", code)

            assert BuildAcquisitionBook(ledger, "bond", code, quantum=Decimal("0.1")).totals.fee == 1

        else:
            book = BuildAcquisitionBook(ledger, "bond", code)
            assert book.quantum == Decimal(unit)
            split = AllocateCostBasis(book, 1)
            assert split.totals.fee + split.remaining.totals.fee == 1
