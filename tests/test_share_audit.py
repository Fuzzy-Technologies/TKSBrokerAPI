"""Reconcile share-audit rules with a hand-checked ledger and the shared projection codec."""

from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from typing import Any

import pytest

from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.cost_evidence import EvidenceScope
from tksbrokerapi.ledger import (
    Posting,
    PostingKind,
    ReconcileLedger,
    UnresolvedHistory,
)
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.share_audit import (
    QueryShareAudit,
    QueryShareAuditTable,
    ShareAuditInput,
)

START = datetime(2026, 1, 5, tzinfo=UTC)
ACCOUNT = AccountRef("sample", Environment.SANDBOX, "0001")
SCOPE = EvidenceScope(ACCOUNT, "fixture", START + timedelta(days=1), "v2")
REQUEST = ShareAuditInput(SCOPE, "figi:example", "RUB", history_complete=True, expected_units=0)


def _Row(order: str, hour: int, units: int, cash: str, key: str = "1") -> Posting:
    """Build a signed buy, sale or separately posted order fee."""

    kind = PostingKind.BUY if units > 0 else PostingKind.SELL if units < 0 else PostingKind.FEE

    return Posting(
        ACCOUNT.account_id, order, key, f"{order}-{kind}-{key}", REQUEST.instrument_id,
        START + timedelta(hours=hour), kind, "RUB", Decimal(cash), abs(units),
    )


BUY = _Row("A", 0, 4, "-80")
SELL = _Row("B", 3, -4, "80")
ZERO = _Row("A", 0, 0, "0")
ROUND_TRIP = (BUY, SELL, ZERO, _Row("B", 4, 0, "0"))


@pytest.mark.parametrize("format", ("json", "csv", "yaml", "xml"))
def test_HandCheckedLedgerAndExport(format: str) -> None:
    """Trace two complete cycles and one open position through every interchange format."""

    rows = (
        BUY, replace(BUY, operation_id="revision"), _Row("A", 1, 1, "-20", "2"),
        _Row("A", 11, 0, "-0.50"), _Row("B", 2, -1, "30"), _Row("B", 3, 0, "-0.20"),
        _Row("C", 5, -4, "100"), _Row("C", 5, 0, "-0.70"), _Row("C", 6, 0, "-0.10", "2"),
        _Row("D", 6, 2, "-80"), _Row("D", 6, 0, "0"),
        _Row("E", 9, -2, "60"), _Row("E", 9, 0, "-0.50"), _Row("F", 10, 1, "-10"),
        replace(_Row("G", 4, 1, "-3000"), instrument_id="other", currency="USD"),
    )
    request = replace(REQUEST, expected_units=1)

    with localcontext() as context:
        context.prec = 1
        report = QueryShareAudit(ReconcileLedger("0001", reversed(rows)), request)

    assert report == QueryShareAudit(ReconcileLedger("0001", rows), request), "replay or precision changed results"
    wire = SerializeProjection(report.name, report.data, format=format)
    restored = DeserializeProjection(wire, format=format)
    data = restored["data"]
    assert (restored["name"], data["schema_version"]) == ("share.audit", 1), "versioned query identity lost"
    assert (data["provider"], data["environment"], data["account_id"]) == ("sample", "sandbox", "0001"), "scope drift"
    assert (data["source"], data["revision"], data["observed_at"]) == (
        "fixture", "v2", SCOPE.observed_at,
    ), "lost source"
    assert (data["currency"], data["instrument_id"], data["expected_units"]) == (
        "RUB", "figi:example", 1,
    ), "wrong share"
    assert data["summary"] == {
        "status": "ok", "rule": "closed_cycles", "closed_count": 2, "mean_holding_seconds": 14400,
        "total_profit": Decimal("8.00"), "mean_profit": Decimal("4.00"),
    }, "closed trades must exclude open inventory, unrelated shares and duplicate revisions"
    first, second, current = data["trades"]
    assert str(data["rounded"]["values"]["mean_profit"]) == "4.00"
    assert data["rounded"]["trade_profits"] == [Decimal("28.50"), Decimal("-20.50"), None]
    assert [first["profit"], second["profit"]] == [Decimal("28.50"), Decimal("-20.50")], "signed posted cash changed"
    assert first["rule"] == second["rule"] == "flat_to_flat", "partial exits or orders became separate trades"
    assert first["holding_microseconds"] == 18_000_000_000, "a late fee moved the close"
    assert current["status"] == "open" and current["remaining_units"] == 1, "open position lost"
    assert current["profit"] is current["closed_at"] is current["holding_microseconds"] is None, "invented close"
    events = data["events"]
    indices = [index for trade in data["trades"] for index in trade["event_indices"]]
    assert sorted(indices) == list(range(13)) and len(events) == 13, "evidence was omitted or counted twice"
    assert events[0]["source_ids"] == ["A-buy-1", "revision"], "the revised source trail was lost"
    assert events[first["event_indices"][-1]]["order_key"] == "A", "late fee escaped its opening order"


@pytest.mark.parametrize("format", ("json", "csv", "yaml", "xml"))
def test_PerInstrumentAuditTableKeepsCurrenciesAndIncompleteCyclesSeparate(format: str) -> None:
    """Aggregate accepted audits without recomputing or pooling their money."""

    closed = tuple(replace(row, instrument_id="figi:closed") for row in ROUND_TRIP)
    opened = (
        replace(BUY, order_key="O", instrument_id="figi:open", currency="USD", operation_id="open-buy"),
        replace(ZERO, order_key="O", instrument_id="figi:open", currency="USD", operation_id="open-fee"),
    )
    incomplete = (
        replace(BUY, order_key="I", instrument_id="figi:incomplete", operation_id="incomplete-buy"),
        replace(SELL, order_key="J", instrument_id="figi:incomplete", operation_id="incomplete-sell"),
        replace(ZERO, order_key="J", instrument_id="figi:incomplete", operation_id="incomplete-fee"),
    )
    requests = (
        replace(REQUEST, instrument_id="figi:open", currency="USD", expected_units=4),
        replace(REQUEST, instrument_id="figi:incomplete"),
        replace(REQUEST, instrument_id="figi:closed"),
    )
    report = QueryShareAuditTable(ReconcileLedger("0001", (*opened, *incomplete, *closed)), requests)
    restored = DeserializeProjection(SerializeProjection(report.name, report.data, format=format), format=format)

    assert restored["name"] == "share.audit.table" and restored["data"]["schema_version"] == 1
    rows = restored["data"]["rows"]
    assert [(row["currency"], row["instrument_id"]) for row in rows] == [
        ("RUB", "figi:closed"), ("RUB", "figi:incomplete"), ("USD", "figi:open"),
    ]
    closed_row, incomplete_row, open_row = rows
    assert closed_row["closed_count"] == 1 and closed_row["total_profit"] == 0
    assert closed_row["open_count"] == closed_row["incomplete_count"] == 0
    assert incomplete_row["closed_count"] == 1 and incomplete_row["incomplete_count"] == 1
    assert incomplete_row["rule"] == "missing_posted_fee" and incomplete_row["total_profit"] is None
    assert open_row["closed_count"] == 0 and open_row["open_count"] == 1
    assert open_row["total_profit"] is None and open_row["currency"] == "USD"


def test_AuditTableRejectsDuplicateAndMixedScopes() -> None:
    """A table is one observation and contains one row per native money scope."""

    ledger = ReconcileLedger("0001", ROUND_TRIP)

    with pytest.raises(UnresolvedHistory, match="unique"):
        QueryShareAuditTable(ledger, (REQUEST, REQUEST))

    other_scope = replace(SCOPE, revision="other")
    with pytest.raises(UnresolvedHistory, match="one evidence scope"):
        QueryShareAuditTable(ledger, (REQUEST, replace(REQUEST, instrument_id="other", scope=other_scope)))

    with pytest.raises(TypeError, match="nonempty"):
        QueryShareAuditTable(ledger, ())


def test_MissingChargeWithholdsProfitOnly() -> None:
    """One missing fee invalidates aggregate profit without losing a known close."""

    rows = (*ROUND_TRIP, _Row("C", 5, 1, "-7"), _Row("D", 6, -1, "10"), _Row("D", 8, 0, "0"))
    report = QueryShareAudit(ReconcileLedger("0001", rows), REQUEST)
    trades = report.data["trades"]
    assert isinstance(trades, tuple), "trade rows must be immutable"
    first, second = trades
    assert first["status"] == "closed" and first["profit"] == Decimal(0), "confirmed zero fees were lost"
    assert second["status"] == "incomplete" and second["missing_fee_orders"] == ("C",), "missing buy fee became zero"
    assert second["profit"] is None, "unverified profit was reported"
    assert report.data["summary"] == {
        "status": "incomplete", "rule": "missing_posted_fee", "closed_count": 2,
        "mean_holding_seconds": 7200, "total_profit": None, "mean_profit": None,
    }, "missing fees must withhold both aggregates, preserving known durations"


def test_EmptyAndOpenOnlyHaveNoProfit() -> None:
    """Separate an empty ledger and an open position from a break-even sale."""

    for rows, units in (((), 0), ((BUY, ZERO), 4)):
        audit = QueryShareAudit(ReconcileLedger("0001", rows), replace(REQUEST, expected_units=units))
        assert audit.data["summary"] == {
            "status": "ok", "rule": "closed_cycles", "closed_count": 0, "mean_holding_seconds": None,
            "total_profit": None, "mean_profit": None,
        }, "no completed trade means there is no measured profit"


def test_MeansRoundOnlyAfterExactSummation() -> None:
    """Preserve subsecond durations and independent cash precision before dividing by three."""

    rows: list[Posting] = []

    for hour, micros in enumerate((1, 1, 2)):
        buy, sale = f"open-{hour}", f"exit-{hour}"
        closing = START + timedelta(hours=hour, microseconds=micros)
        rows.extend((
            _Row(buy, hour, 1, "-10000000.000000001"),
            _Row(buy, hour, 0, "0"),
            replace(_Row(sale, hour, -1, "10000001.000000001" if hour == 0 else "10000000.000000001"),
                    occurred_at=closing),
            replace(_Row(sale, hour, 0, "0"), occurred_at=closing),
        ))

    with localcontext() as context:
        context.prec = 2
        summary = QueryShareAudit(ReconcileLedger("0001", rows), REQUEST).data["summary"]

    assert summary == {
        "status": "ok", "rule": "closed_cycles", "closed_count": 3,
        "mean_holding_seconds": Decimal("0.000001333333333333333333333333333333333"),
        "total_profit": Decimal(1), "mean_profit": Decimal("0.3333333333333333333333333333333333"),
    }, "rounding the inputs changed the profit or the holding-time mean"


@pytest.mark.parametrize(("rows", "request_data", "rule"), [
    (ROUND_TRIP, replace(REQUEST, history_complete=False), "incomplete_history"),
    (ROUND_TRIP, replace(REQUEST, expected_units=1), "custody_mismatch"),
    ((SELL,), REQUEST, "unmatched_sale"),
    ((BUY, replace(SELL, units=5)), REQUEST, "unmatched_sale"),
    ((BUY, replace(SELL, occurred_at=START)), REQUEST, "ambiguous_execution_time"),
    ((*ROUND_TRIP, _Row("A", 5, 1, "-1", "2")), REQUEST, "order_spans_trades"),
    ((*ROUND_TRIP, _Row("C", 4, 0, "-1")), REQUEST, "unmatched_fee"),
])
def test_UnresolvedHistoryPreservesEvents(
    rows: tuple[Posting, ...], request_data: ShareAuditInput, rule: str,
) -> None:
    """Never infer trade boundaries from a contradictory or truncated ledger."""

    report = QueryShareAudit(ReconcileLedger("0001", rows), request_data)
    assert report.data["summary"] == {
        "status": "incomplete", "rule": rule, "closed_count": None,
        "mean_holding_seconds": None, "total_profit": None, "mean_profit": None,
    }, "an unresolved history produced statistics"
    events = report.data["events"]
    assert isinstance(events, tuple) and len(events) == len(rows), "unresolved events lost"
    assert not report.data["trades"], "unresolved history manufactured a trade"


@pytest.mark.parametrize("change", [
    {"instrument_id": " share"}, {"instrument_id": ""}, {"currency": "rub"}, {"currency": "EUR "},
    {"currency": "US1"}, {"currency": "UŠD"}, {"history_complete": 1}, {"scope": None},
    {"expected_units": True}, {"expected_units": -1},
])
def test_InvalidRequestIsRejected(change: dict[str, Any]) -> None:
    """An empty result must never conceal invalid selection or coverage metadata."""

    with pytest.raises((TypeError, ValueError)):
        replace(REQUEST, **change)


@pytest.mark.parametrize("invalid", [
    replace(SELL, currency="USD"), replace(ZERO, currency="USD"),
    replace(BUY, accrued_in_payment=False), replace(BUY, occurred_at=SCOPE.observed_at + timedelta(microseconds=1)),
    replace(SELL, operation_id=BUY.operation_id),
])
def test_ForeignOrContradictoryEvidenceIsRejected(invalid: Posting) -> None:
    """Reject mixed denomination, bond treatment, future evidence and cross-order source reuse."""

    rows = [invalid, BUY] if invalid.kind is not PostingKind.BUY else [invalid]

    with pytest.raises(UnresolvedHistory):
        QueryShareAudit(ReconcileLedger("0001", rows), REQUEST)


@pytest.mark.parametrize("source", (ZERO.operation_id, "revision"))
def test_OneFeeSourceCannotFundTwoEventKeys(source: str) -> None:
    """Reject duplicate charges even when the shared source appears only in a revision."""

    fee = replace(ZERO, payment=Decimal(-1))
    duplicate = replace(fee, event_key="2", operation_id=source)
    rows = (BUY, SELL, fee, replace(fee, operation_id="revision"), duplicate, ROUND_TRIP[-1])

    with pytest.raises(UnresolvedHistory, match="fees"):
        QueryShareAudit(ReconcileLedger("0001", rows), REQUEST)


def test_SplitFillsAndIndependentFeesRemainDistinct() -> None:
    """Split fills may share an operation, while each distinct charge needs its own source."""

    first = replace(BUY, units=2, payment=Decimal(-40))
    fee = replace(ZERO, payment=Decimal(-1))
    second_fee = replace(fee, event_key="2", operation_id="independent-charge")
    rows = (first, replace(first, event_key="2"), SELL, fee, second_fee, ROUND_TRIP[-1])
    summary = QueryShareAudit(ReconcileLedger("0001", rows), REQUEST).data["summary"]
    assert isinstance(summary, Mapping), "The audit summary is missing"
    assert summary["total_profit"] == Decimal(-2), "A fill or independent charge was dropped"


@pytest.mark.parametrize("source", (BUY.operation_id, "revision"))
def test_AnotherInstrumentCannotReuseAnySelectedSource(source: str) -> None:
    """Check the entire revision trail before projecting only the requested instrument."""

    foreign = replace(BUY, order_key="foreign", instrument_id="other", operation_id=source)
    rows = (foreign, *ROUND_TRIP, replace(BUY, operation_id="revision"))

    with pytest.raises(UnresolvedHistory, match="crosses instruments"):
        QueryShareAudit(ReconcileLedger("0001", rows), REQUEST)


def test_InputLedgerIsRevalidated() -> None:
    """The result cannot bypass account and movement validation by replaying a replaced ledger."""

    ledger = ReconcileLedger("0001", ROUND_TRIP)

    with pytest.raises(TypeError):
        QueryShareAudit(None, REQUEST)  # type: ignore[arg-type]

    with pytest.raises(UnresolvedHistory, match="account"):
        QueryShareAudit(ReconcileLedger("other", ()), REQUEST)

    with pytest.raises(UnresolvedHistory, match="totals"):
        QueryShareAudit(replace(ledger, totals=()), REQUEST)


def test_MutatedExactRequestIsReconstructed() -> None:
    """Post-construction mutation cannot bypass request type and coverage invariants."""

    request = replace(REQUEST)
    object.__setattr__(request, "history_complete", 1)

    with pytest.raises(TypeError):
        QueryShareAudit(ReconcileLedger("0001", ROUND_TRIP), request)

    request = replace(REQUEST)
    object.__setattr__(request, "expected_units", True)

    with pytest.raises(ValueError):
        QueryShareAudit(ReconcileLedger("0001", ROUND_TRIP), request)

    scope = replace(REQUEST.scope)
    object.__setattr__(scope, "observed_at", START.astimezone(timezone(timedelta(hours=3))))

    with pytest.raises(UnresolvedHistory, match="UTC"):
        QueryShareAudit(ReconcileLedger("0001", ROUND_TRIP), replace(REQUEST, scope=scope))


def test_LedgerSnapshotDoesNotRetainCallerOwnedRecords() -> None:
    """Projection data comes from an owned validated ledger graph."""

    ledger = ReconcileLedger("0001", ROUND_TRIP)
    report = QueryShareAudit(ledger, REQUEST)
    movement = ledger.movements[0]
    object.__setattr__(movement.posting, "instrument_id", "other")
    object.__setattr__(movement, "amount", Decimal("NaN"))

    assert report.data["instrument_id"] == REQUEST.instrument_id
    events = report.data["events"]
    assert isinstance(events, tuple) and events, "The original audit evidence is missing"
    assert events[0]["instrument_namespace"] is None
    assert events[0]["amount"].is_finite()


@dataclass(frozen=True, slots=True)
class _DynamicRequest(ShareAuditInput):
    """A request subclass whose identity changes between reads."""

    reads: int = 0

    def __getattribute__(self, name: str) -> Any:
        if name == "instrument_id":
            reads = object.__getattribute__(self, "reads")
            object.__setattr__(self, "reads", reads + 1)
            return REQUEST.instrument_id if reads == 0 else "other"

        return object.__getattribute__(self, name)


def test_DynamicRequestSubclassIsRejectedBeforeLedgerRead() -> None:
    """Selection and projection cannot consume different request identities."""

    request = _DynamicRequest(REQUEST.scope, REQUEST.instrument_id, "RUB", True, 0)

    with pytest.raises(TypeError):
        QueryShareAudit(ReconcileLedger("0001", ROUND_TRIP), request)


@dataclass(frozen=True, slots=True)
class _NativePosting(Posting):
    """Exercise optional native identifiers without a dependency on a provider adapter."""

    instrument_namespace: str | None = "figi"
    instrument_aliases: tuple[tuple[str, str], ...] = (("uid", "one"),)


NATIVE = _NativePosting("0001", "A", "1", "op", REQUEST.instrument_id, START, PostingKind.BUY, "RUB", Decimal(-1), 1)


@pytest.mark.parametrize("change", [
    {"instrument_namespace": None}, {"instrument_namespace": "figi "}, {"instrument_namespace": "uid"},
    {"instrument_id": "figi:"}, {"instrument_id": "figi: example"},
    {"instrument_aliases": [("uid", "one")]}, {"instrument_aliases": (("uid",),)},
    {"instrument_aliases": (("figi", "OTHER"),)}, {"instrument_aliases": (("uid", "one"), ("uid", "one"))},
    {"instrument_aliases": (("uid", "one"), ("uid ", "two"))}, {"instrument_aliases": (("uid", " one"),)},
])
def test_MalformedNativeIdentityCannotSupportStatistics(change: dict[str, Any]) -> None:
    """A malformed alias or primary cannot establish a second, apparently independent identity."""

    row = replace(NATIVE, **change)
    request = replace(REQUEST, instrument_id=row.instrument_id, expected_units=1)

    with pytest.raises(UnresolvedHistory):
        QueryShareAudit(ReconcileLedger("0001", (row,)), request)


def test_ConflictingAliasesAndUnscopedKeysCannotPool() -> None:
    """The same primary ID must not bridge contradictory instrument evidence."""

    audit = QueryShareAudit(ReconcileLedger("0001", (NATIVE,)), replace(REQUEST, expected_units=1))
    events = audit.data["events"]
    assert isinstance(events, tuple) and events[0]["instrument_aliases"] == (("uid", "one"),), "alias lost"
    other = replace(NATIVE, order_key="D", operation_id="other", instrument_aliases=(("uid", "two"),))

    with pytest.raises(UnresolvedHistory, match="aliases"):
        QueryShareAudit(ReconcileLedger("0001", (NATIVE, other)), REQUEST)

    with pytest.raises(UnresolvedHistory, match="namespace"):
        QueryShareAudit(ReconcileLedger("0001", (NATIVE, SELL)), REQUEST)


def test_UnroundedClosedCycles():
    """Never add the individually displayed gains when computing total profit."""

    rows = []

    for index, gain in enumerate(("123", "234", "345", "004")):
        buy, sale = f"entry{index}", f"exit{index}"
        hour = index * 2
        rows.extend((
            _Row(buy, hour, 1, "-1"), _Row(buy, hour, 0, "0"),
            _Row(sale, hour + 1, -1, f"1.{gain}"), _Row(sale, hour + 1, 0, "0"),
        ))

    for orders, total, shown in [(rows[:12], "0.702", "0.70"), (rows[::-1], "0.706", "0.71")]:
        data = QueryShareAudit(ReconcileLedger("0001", orders), REQUEST).data
        assert data["summary"]["total_profit"] == Decimal(total)
        assert str(data["rounded"]["values"]["total_profit"]) == shown
        assert sum(data["rounded"]["trade_profits"]) == Decimal("0.69")
