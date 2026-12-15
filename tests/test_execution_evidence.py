"""Bind normalized fills to ledger postings and execution-time lot terms offline."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.domain.market import Execution
from tksbrokerapi.domain.money import Money
from tksbrokerapi.execution_evidence import (
    BuildLotHistory,
    HistoricalLotTerm,
    PostingFromExecution,
    PostingsForAccount,
    ScopedPosting,
)
from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger, UnresolvedHistory

AT = datetime(2026, 12, 15, tzinfo=UTC)
ACCOUNT = AccountRef("t-invest", Environment.LIVE, "demo")


def _Instrument(
    value: str,
    *,
    namespace: str = "instrument_uid",
    aliases: tuple[NativeIdentifier, ...] = (),
) -> InstrumentRef:
    return InstrumentRef("t-invest", NativeIdentifier(namespace, value), aliases)


def _Fill(
    instrument: str,
    order: str,
    trade: str,
    quantity: str,
    payment: str,
) -> Execution[Money]:
    return Execution(_Instrument(instrument), order, trade, Decimal(quantity), Money(payment, "RUB"))


def _Posting(
    fill: Execution[Money],
    operation: str,
    *,
    at: datetime = AT,
    kind: InstrumentKind = InstrumentKind.SHARE,
    accrued: str | None = None,
    included: bool | None = None,
) -> ScopedPosting:
    interest = None if accrued is None else Money(accrued, "RUB")
    return PostingFromExecution(
        ACCOUNT,
        fill,
        operation_id=operation,
        occurred_at=at,
        instrument_kind=kind,
        accrued_interest=interest,
        accrued_in_payment=included,
    )


def _Fee(order: str, instrument: str, source: str, amount: str, *, at: datetime) -> ScopedPosting:
    """Create one namespaced fee observation for the execution order."""

    return ScopedPosting(
        ACCOUNT,
        Posting(
            ACCOUNT.account_id,
            order,
            f"fee-{order}",
            source,
            f"instrument_uid:{instrument}",
            at,
            PostingKind.FEE,
            "RUB",
            Decimal(amount),
            instrument_namespace="instrument_uid",
        ),
    )


def test_NativeFillIdentityAndRevisionSourceStaySeparate():
    """Keep the order/trade key stable while retaining changed operation evidence."""

    fill = _Fill("uid", "order-native", "trade-native", "10", "-99.01")
    original = _Posting(fill, "operation-original")
    revision = _Posting(fill, "operation-revision")
    postings = PostingsForAccount(ACCOUNT, (revision, original))
    ledger = ReconcileLedger(ACCOUNT.account_id, postings)
    movement, = ledger.movements

    assert (movement.posting.order_key, movement.posting.event_key) == ("order-native", "trade-native")
    assert movement.source_ids == ("operation-original", "operation-revision")
    assert movement.posting.units == 10 and movement.posting.payment == Decimal("-99.01")


def test_NamespacedInstrumentAndAliasesSurvivePostingEvidence():
    """Reject a namespace or alias change hidden behind the same raw value."""

    instrument = _Instrument(
        "shared",
        aliases=(NativeIdentifier("figi", "BBG000SHARED"), NativeIdentifier("ticker", "DEMO")),
    )
    fill = replace(_Fill("unused", "order", "trade", "1", "-10"), instrument=instrument)
    original = _Posting(fill, "source-a")
    reordered = _Posting(
        replace(fill, instrument=replace(instrument, aliases=tuple(reversed(instrument.aliases)))),
        "source-b",
    )

    assert original.posting.instrument_namespace == "instrument_uid"
    assert original.posting.instrument_id == "instrument_uid:shared"
    assert original.posting.instrument_aliases == (("figi", "BBG000SHARED"), ("ticker", "DEMO"))
    PostingsForAccount(ACCOUNT, (original, reordered))

    changed_namespace = _Posting(
        replace(
            fill,
            instrument=_Instrument(
                "shared",
                namespace="figi",
                aliases=(NativeIdentifier("instrument_uid", "shared"), NativeIdentifier("ticker", "DEMO")),
            ),
        ),
        "source-c",
    )
    changed_alias = _Posting(
        replace(
            fill,
            instrument=replace(
                instrument,
                aliases=(NativeIdentifier("figi", "BBG000OTHER"), NativeIdentifier("ticker", "DEMO")),
            ),
        ),
        "source-d",
    )

    for changed in (changed_namespace, changed_alias):
        with pytest.raises(UnresolvedHistory, match="inconsistent evidence|distinct native"):
            PostingsForAccount(ACCOUNT, (original, changed))


def test_OperationIdentityCannotCrossNativeOrderOrSideScope():
    """Allow split fills within one order but never reuse a source across orders or sides."""

    first = _Posting(_Fill("uid", "order-a", "trade-a", "1", "-10"), "shared-operation")
    split = _Posting(_Fill("uid", "order-a", "trade-b", "2", "-20"), "shared-operation")
    other_order = _Posting(_Fill("uid", "order-b", "trade-c", "1", "-10"), "shared-operation")
    other_side = _Posting(_Fill("uid", "order-a", "trade-d", "-1", "10"), "shared-operation")

    assert len(PostingsForAccount(ACCOUNT, (split, first))) == 2

    for changed in (other_order, other_side):
        with pytest.raises(UnresolvedHistory, match="operation identity crosses"):
            PostingsForAccount(ACCOUNT, (first, changed))


def test_BuySellAndBondComponentsPreserveExactSigns():
    """Do not mix signed units, clean consideration and bond accrued interest."""

    purchase = _Posting(
        _Fill("bond", "buy", "fill-buy", "2", "-102.03"),
        "buy-operation",
        kind=InstrumentKind.BOND,
        accrued="2.03",
        included=True,
    )
    sale = _Posting(
        _Fill("bond", "sell", "fill-sell", "-2", "112.03"),
        "sell-operation",
        kind=InstrumentKind.BOND,
        accrued="2.03",
        included=True,
        at=AT + timedelta(seconds=1),
    )
    ledger = ReconcileLedger(ACCOUNT.account_id, PostingsForAccount(ACCOUNT, (sale, purchase)))
    bought, sold = ledger.movements

    assert (bought.posting.kind, bought.posting.units, bought.clean, bought.accrued) == (
        PostingKind.BUY,
        2,
        Decimal(-100),
        Decimal("-2.03"),
    )
    assert (sold.posting.kind, sold.posting.units, sold.clean, sold.accrued) == (
        PostingKind.SELL,
        2,
        Decimal(110),
        Decimal("2.03"),
    )


@pytest.mark.parametrize(
    ("fill", "changes", "message"),
    [
        (_Fill("uid", "", "trade", "1", "-1"), {}, "order"),
        (_Fill("uid", "order", "trade", "1.5", "-1"), {}, "integral"),
        (_Fill("uid", "order", "trade", "1", "1"), {}, "opposite sign"),
        (_Fill("uid", "order", "trade", "-1", "-1"), {}, "opposite sign"),
        (_Fill("uid", "order", "trade", "1", "-1"), {"operation_id": " "}, "operation"),
        (_Fill("uid", "order", "trade", "1", "-1"), {"occurred_at": AT.replace(tzinfo=None)}, "offset"),
    ],
)
def test_MalformedFillNeverProducesPosting(fill, changes, message):
    """Fail closed on ambiguous identity, units, signs and time."""

    arguments = {"operation_id": "operation", "occurred_at": AT, **changes}

    with pytest.raises(ValueError, match=message):
        PostingFromExecution(ACCOUNT, fill, instrument_kind=InstrumentKind.SHARE, **arguments)


def test_AccruedInterestRequiresExplicitBondEvidence():
    """Missing and inapplicable accrued interest cannot silently become clean cash."""

    bond = _Fill("bond", "order", "trade", "1", "-10")

    with pytest.raises(UnresolvedHistory, match="explicit accrued"):
        _Posting(bond, "source", kind=InstrumentKind.BOND)

    with pytest.raises(ValueError, match="currency"):
        PostingFromExecution(
            ACCOUNT,
            bond,
            operation_id="source",
            occurred_at=AT,
            instrument_kind=InstrumentKind.BOND,
            accrued_interest=Money(1, "USD"),
            accrued_in_payment=True,
        )

    with pytest.raises(ValueError, match="only applicable"):
        _Posting(bond, "source", accrued="0", included=False)


def test_ScopeAndContradictoryIdentityAreRejectedBeforeLedgerUse():
    """One native trade cannot cross account scope or acquire new economics."""

    fill = _Fill("uid", "order", "trade", "1", "-10")
    original = _Posting(fill, "source-a")
    changed = _Posting(replace(fill, consideration=Money("-10.01", "RUB")), "source-b")
    sandbox = replace(ACCOUNT, environment=Environment.SANDBOX)

    with pytest.raises(UnresolvedHistory, match="scope"):
        PostingsForAccount(ACCOUNT, (replace(original, account=sandbox),))

    with pytest.raises(UnresolvedHistory, match="inconsistent evidence"):
        PostingsForAccount(ACCOUNT, (original, changed))

    foreign = replace(fill, instrument=InstrumentRef("other", fill.instrument.primary))

    with pytest.raises(UnresolvedHistory, match="another provider"):
        _Posting(foreign, "source")


def test_TGKNChangeUsesDatedTermsAndLeavesGapUnknown():
    """The 1,000,000-to-10 lot change must not rewrite earlier or uncovered fills."""

    changed_at = datetime(2024, 3, 1, tzinfo=UTC)
    history = BuildLotHistory(
        "t-invest",
        Environment.LIVE,
        (
            HistoricalLotTerm(
                "t-invest",
                Environment.LIVE,
                "tgkn",
                changed_at - timedelta(days=2),
                changed_at - timedelta(days=1),
                1_000_000,
                "old-catalogue",
                instrument_namespace="instrument_uid",
            ),
            HistoricalLotTerm(
                "t-invest",
                Environment.LIVE,
                "tgkn",
                changed_at,
                changed_at + timedelta(days=1),
                10,
                "new-catalogue",
                instrument_namespace="instrument_uid",
            ),
        ),
    )
    old = _Posting(
        _Fill("tgkn", "old", "trade-old", "3000000", "-30"),
        "old-fill",
        at=changed_at - timedelta(days=2),
    )
    gap = _Posting(
        _Fill("tgkn", "gap", "trade-gap", "30", "-31"),
        "gap-fill",
        at=changed_at - timedelta(hours=12),
    )
    current = _Posting(
        _Fill("tgkn", "current", "trade-current", "30", "-32"),
        "current-fill",
        at=changed_at,
    )
    ledger = ReconcileLedger(
        ACCOUNT.account_id,
        PostingsForAccount(ACCOUNT, (current, gap, old)),
        lot_history=history.periods,
    )

    assert [row.Lots for row in ledger.movements] == [3, None, 3]
    assert [row.posting.units for row in ledger.movements] == [3_000_000, 30, 30]


def test_LotEvidenceDeduplicatesExactTermsButRejectsPartialOverlap():
    """Retain source provenance without accepting ambiguous effective periods."""

    first = HistoricalLotTerm(
        "t-invest", Environment.LIVE, "uid", AT, AT + timedelta(days=1), 10, "catalogue-a",
        instrument_namespace="instrument_uid",
    )
    duplicate = replace(first, source_id="catalogue-b")
    history = BuildLotHistory("t-invest", Environment.LIVE, (duplicate, first))

    assert len(history.sources) == 2 and len(history.periods) == 1
    assert tuple(row.source_id for row in history.sources) == ("catalogue-a", "catalogue-b")

    with pytest.raises(UnresolvedHistory, match="overlapping"):
        BuildLotHistory(
            "t-invest",
            Environment.LIVE,
            (first, replace(first, start=AT + timedelta(hours=1), source_id="overlap")),
        )

    with pytest.raises(UnresolvedHistory, match="overlapping"):
        BuildLotHistory(
            "t-invest",
            Environment.LIVE,
            (first, replace(first, instrument_aliases=(("ticker", "OTHER"),), source_id="alias-conflict")),
        )

    with pytest.raises(UnresolvedHistory, match="scope"):
        BuildLotHistory(
            "t-invest",
            Environment.LIVE,
            (replace(first, environment=Environment.SANDBOX),),
        )


def test_HistoricalLotTermsDoNotCrossNativeInstrumentNamespaces():
    """The same raw value in two namespaces must never share dated lot terms."""

    uid_fill = replace(
        _Fill("unused", "uid-order", "uid-trade", "20", "-20"),
        instrument=_Instrument("shared", aliases=(NativeIdentifier("ticker", "UID"),)),
    )
    figi_fill = replace(
        _Fill("unused", "figi-order", "figi-trade", "30", "-30"),
        instrument=_Instrument("shared", namespace="figi", aliases=(NativeIdentifier("ticker", "FIGI"),)),
    )
    prefix_fill = _Fill("instrument_uid:shared", "prefix-order", "prefix-trade", "25", "-25")
    history = BuildLotHistory(
        "t-invest",
        Environment.LIVE,
        (
            HistoricalLotTerm(
                "t-invest", Environment.LIVE, "shared", AT - timedelta(days=1), AT + timedelta(days=1),
                10, "uid-catalogue", "instrument_uid", (("ticker", "UID"),),
            ),
            HistoricalLotTerm(
                "t-invest", Environment.LIVE, "shared", AT - timedelta(days=1), AT + timedelta(days=1),
                15, "figi-catalogue", "figi", (("ticker", "FIGI"),),
            ),
            HistoricalLotTerm(
                "t-invest", Environment.LIVE, "shared", AT - timedelta(days=1), AT + timedelta(days=1),
                1, "legacy-raw-catalogue",
            ),
            HistoricalLotTerm(
                "t-invest", Environment.LIVE, "instrument_uid:shared",
                AT - timedelta(days=1), AT + timedelta(days=1), 5, "prefix-looking-raw-id",
                "instrument_uid",
            ),
        ),
    )
    ledger = ReconcileLedger(
        ACCOUNT.account_id,
        PostingsForAccount(
            ACCOUNT,
            (
                _Posting(figi_fill, "figi-operation"),
                _Posting(prefix_fill, "prefix-operation"),
                _Posting(uid_fill, "uid-operation"),
            ),
        ),
        lot_history=history.periods,
    )

    lots = {row.posting.instrument_id: row.Lots for row in ledger.movements}
    assert lots == {"figi:shared": 2, "instrument_uid:instrument_uid:shared": 5, "instrument_uid:shared": 2}

    unscoped = BuildLotHistory(
        "t-invest",
        Environment.LIVE,
        (
            HistoricalLotTerm(
                "t-invest", Environment.LIVE, "shared", AT - timedelta(days=1), AT + timedelta(days=1),
                1, "raw-only-catalogue",
            ),
        ),
    )
    unresolved = ReconcileLedger(
        ACCOUNT.account_id,
        PostingsForAccount(ACCOUNT, (_Posting(figi_fill, "figi-only-operation"),)),
        lot_history=unscoped.periods,
    )
    assert unresolved.movements[0].Lots is None


def test_SixFillControlReconcilesCleanAccruedFeesAndEffectiveLots():
    """Reproduce the six-fill #180 control, revisions and a confirmed zero fee."""

    clean = ("120.01", "992.11", "1111.11", "1001.00", "990.01", "100.00")
    accrued = ("1.05", "2.02", "0", "0", "0", "0")
    fees = ("-0.20", "-0.21", "-0.22", "-0.20", "0", "-0.21")
    lot_sizes = (1, 10, 100_000, 1, 1, 10)
    evidence: list[ScopedPosting] = []
    terms: list[HistoricalLotTerm] = []

    for index, (principal, interest, fee, lot_size) in enumerate(zip(clean, accrued, fees, lot_sizes, strict=True)):
        instant = AT + timedelta(seconds=index)
        instrument = f"instrument-{index}"
        order = f"order-{index}"
        quantity = 3 * lot_size
        payment = -(Decimal(principal) + Decimal(interest))
        fill = _Fill(instrument, order, f"trade-{index}", str(quantity), str(payment))
        evidence.append(
            _Posting(
                fill,
                f"fill-source-{index}",
                at=instant,
                kind=InstrumentKind.BOND,
                accrued=interest,
                included=True,
            ),
        )
        evidence.append(_Fee(order, instrument, f"fee-source-{index}", fee, at=instant + timedelta(microseconds=1)))
        terms.append(
            HistoricalLotTerm(
                "t-invest",
                Environment.LIVE,
                instrument,
                AT - timedelta(days=1),
                AT + timedelta(days=1),
                lot_size,
                f"term-source-{index}",
                instrument_namespace="instrument_uid",
            ),
        )

    # Overlapping reads revise source IDs while keeping native economic identity.
    evidence.extend(
        (
            replace(evidence[0], posting=replace(evidence[0].posting, operation_id="fill-source-revision")),
            replace(evidence[1], posting=replace(evidence[1].posting, operation_id="fee-source-revision")),
        ),
    )
    history = BuildLotHistory("t-invest", Environment.LIVE, reversed(terms))
    ledger = ReconcileLedger(
        ACCOUNT.account_id,
        PostingsForAccount(ACCOUNT, reversed(evidence)),
        lot_history=history.periods,
    )
    fills = [row for row in ledger.movements if row.posting.kind is PostingKind.BUY]
    total, = ledger.totals

    assert len(fills) == 6 and len(ledger.movements) == 12
    assert [row.Lots for row in fills] == [3] * 6
    assert total.clean == Decimal("-4314.24")
    assert total.accrued == Decimal("-3.07")
    assert total.posted_fees == Decimal("-1.04")
    assert total.amount == Decimal("-4318.35")
    assert fills[0].source_ids == ("fill-source-0", "fill-source-revision")
    assert ledger.movements[1].source_ids == ("fee-source-0", "fee-source-revision")
