"""Exercise Deals cash, stable execution identities and explicit interval boundaries offline."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal, Inexact, localcontext
from importlib import import_module
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.cost_basis import BasisMethod
from tksbrokerapi.cost_evidence import Evidence, EvidenceScope, EvidenceStatus
from tksbrokerapi.deals_series import (
    DealInterval,
    DealsMark,
    DealsSeriesInput,
    QueryDealsSeries,
)
from tksbrokerapi.domain.market import Execution
from tksbrokerapi.domain.money import Money
from tksbrokerapi.execution_evidence import (
    PostingFromExecution,
    PostingsForAccount,
    ScopedPosting,
)
from tksbrokerapi.ledger import (
    LotPeriod,
    Posting,
    PostingKind,
    ReconcileLedger,
    UnresolvedHistory,
)
from tksbrokerapi.presentation.serialization import (
    DeserializeProjection,
    SerializeProjection,
)
from tksbrokerapi.projections import QueryLedgerDeals

AT = datetime(2026, 12, 14, 11, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
ACCOUNT = AccountRef("memory", Environment.SANDBOX, "0001")
FUND = InstrumentRef("memory", NativeIdentifier("uid", "A"), (NativeIdentifier("alt", "001"),))
SCOPE = EvidenceScope(ACCOUNT, "ledger", AT + 10 * MINUTE, "revision1")
MARK = Evidence(
    EvidenceStatus.OBSERVED, replace(SCOPE, source="gross value"), DealsMark(FUND, 2, Money(30, "RUB")),
    confidence=Decimal("0.95"),
)
BARS = (
    DealInterval(9, AT, AT + MINUTE),
    DealInterval("010", AT + MINUTE, AT + 2 * MINUTE),
    DealInterval(19, AT + 3 * MINUTE, AT + timedelta(seconds=210)),
)
REQUEST = DealsSeriesInput(
    scope=SCOPE, instrument=FUND, currency="RUB", expected_units=2, history_complete=True,
    mark=MARK, bars=BARS, bar_source="session",
)


def _Fill(order: str, event: str, seconds: int, units: int, cash: str) -> Posting:
    """Map a confirmed execution without replacing its order-local trade identity."""

    execution = Execution(FUND, order, event, Decimal(units), Money(cash, "RUB"))

    return PostingFromExecution(
        ACCOUNT, execution, operation_id=f"{order}-{event}", occurred_at=AT + timedelta(seconds=seconds),
        instrument_kind=InstrumentKind.FUND,
    ).posting


def _Fee(posting: Posting, cash: str) -> Posting:
    """Apply one separately posted fee with a deliberately repeated event key."""

    return replace(
        posting, kind=PostingKind.FEE, operation_id=f"{posting.order_key}-fee", payment=Decimal(cash),
        units=0, occurred_at=AT + 5 * MINUTE,
    )


BUY = _Fill("A", "1", 0, 2, "-40")
ZERO = _Fee(BUY, "0")
SELL = _Fill("B", "1", 60, -2, "50")
FLAT = replace(REQUEST, expected_units=0, mark=None)


@pytest.mark.parametrize("format", ("json", "csv", "yaml", "xml"))
def test_ScopedLedgerToChartAndBack(format: str) -> None:
    """Preserve boundary, missing and shortened bars with several simultaneous and partial fills."""

    second = _Fill("B", "1", 60, 2, "-38.50")
    third = _Fill("B", "2", 60, 1, "-20")
    gap = _Fill("C", "1", 120, -1, "25")
    shortened = _Fill("C", "2", 180, -1, "30")
    at_close = _Fill("D", "1", 210, -1, "26")
    other = replace(_Fill("E", "1", 5, 1, "-7"), instrument_id="uid:other", instrument_aliases=(), currency="USD")
    rows = (
        BUY, replace(BUY, operation_id="revised"), _Fee(BUY, "-1"), second, third, _Fee(second, "-0.50"),
        gap, shortened, _Fee(gap, "0"), at_close, _Fee(at_close, "-1"), other,
    )
    terms = (LotPeriod("uid:A", AT, AT + MINUTE, 2, "uid", (("alt", "001"),)),)
    postings = PostingsForAccount(ACCOUNT, (ScopedPosting(ACCOUNT, row) for row in reversed(rows)))
    ledger = ReconcileLedger("0001", postings, lot_history=terms)

    with localcontext() as context:
        context.prec = 1
        context.traps[Inexact] = True
        report = QueryDealsSeries(ledger, REQUEST)

    assert report == QueryDealsSeries(ReconcileLedger("0001", rows, lot_history=terms), REQUEST), "Replay drift"
    wire = SerializeProjection(report.name, report.data, format=format)
    restored = DeserializeProjection(wire, format=format)
    data = restored["data"]
    assert (restored["name"], data["schema_version"]) == ("deals.series", 1), "Schema identity changed"
    assert (data["provider"], data["environment"], data["account_id"]) == ("memory", "sandbox", "0001"), "Scope drift"
    assert data["instrument_id"] == "uid:A" and data["currency"] == "RUB", "Mixed series identity or currency"
    assert data["mark"]["source"] == "gross value" and data["mark"]["confidence"] == Decimal("0.95"), "Lost mark"
    assert data["observed_at"] == SCOPE.observed_at and data["revision"] == "revision1", "Lost valuation"
    summary = data["summary"]
    assert summary["status"] == "ok" and not summary["reasons"], "Confirmed charges became unknown"
    assert (summary["buy_units"], summary["sell_units"], summary["ledger_units"]) == (5, 3, 2), "Wrong exposure"
    assert (summary["purchase_cash"], summary["sale_cash"]) == (Decimal("98.50"), 81), "Wrong native cash flows"
    assert summary["acquisition_outlay"] == 100 and summary["net_sale_cash"] == 80, "Fee counted twice"
    assert summary["current_value"] == 30 and summary["current_profit_loss"] == 10, "Expected 80 + 30 - 100"
    assert summary["return_denominator"] == "acquisition_outlay" and summary["return_percent"] == 10, "Wrong return"
    fills = data["executions"]
    assert [row["signed_units"] for row in fills] == [2, 2, 1, -1, -1, -1], "Units became lots"
    assert [row["lot_size"] for row in fills] == [2, None, None, None, None, None], "Invented historical terms"
    assert [row["bar_index"] for row in fills] == [9, "010", "010", None, 19, None], "Gap or boundary moved"
    assert [bar["execution_indices"] for bar in data["bars"]] == [[0], [1, 2], [4]], "Wrong marker indexes"
    assert data["bars"][-1]["end"] == at_close.occurred_at, "Shortened session extended"
    assert fills[3]["occurred_at"] == gap.occurred_at, "An unmatched fill lost its original timestamp"
    assert fills[-1]["occurred_at"] == at_close.occurred_at, "Session close changed a timestamp"
    assert fills[0]["source_ids"] == ["A-1", "revised"], "Operation revisions became fills"
    assert fills[0]["instrument_aliases"] == [["alt", "001"]], "Native aliases lost"
    assert len({row["source_id"] for row in fills}) == 6 and len(data["fees"]) == 4, "Execution identity collision"
    assert fills[1]["order_fee_ids"] == fills[2]["order_fee_ids"], "An order fee was allocated twice"
    original = cast(tuple[dict[str, Any], ...], QueryLedgerDeals(ledger).data["operations"])

    for row in (*fills, *data["fees"]):
        source = original[row["ledger_index"]]
        assert row["source_id"] == source["source_id"], "Original Deals row no longer resolvable"

    with pytest.raises(TypeError):
        cast(Any, report.data["executions"])[0]["bar_index"] = 8


def _Data(rows: tuple[Posting, ...], request: DealsSeriesInput = REQUEST) -> dict[str, Any]:
    """Read immutable projection values for fine-grained assertions."""

    return dict(QueryDealsSeries(ReconcileLedger("0001", rows), request).data)


def test_EmptyAndClosedPositions() -> None:
    """An empty period, a posted zero and a positive result have distinct semantics."""

    empty = _Data((), FLAT)
    assert not empty["executions"] and not empty["fees"], "Empty query fabricated events"
    assert empty["summary"]["status"] == "empty" and empty["summary"]["current_profit_loss"] is None, "Invented gain"
    assert all(not bar["execution_indices"] for bar in empty["bars"]), "Empty bars acquired markers"
    rows = (BUY, ZERO, SELL, _Fee(SELL, "0"))
    closed = _Data(rows, replace(FLAT, bars=(), bar_source=None))
    assert closed["summary"]["current_profit_loss"] == 10, "Closed position requires no quote"
    assert closed["summary"]["return_percent"] == 25, "Cash was mistaken for a percentage"
    assert all(fill["bar_index"] is None for fill in closed["executions"]), "Missing bar fabricated"
    assert _Data((BUY, ZERO))["summary"]["return_percent"] == -25, "Unrealized loss lost"
    assert _Data((BUY,))["executions"][0]["order_fee_ids"] is None, "Missing fee became a posted zero"


def test_IncludedAccrualAndIndependentFees() -> None:
    """Reconcile a gross bond debit without double-counting accrued interest or split fees."""

    purchase = replace(BUY, payment=Decimal(-42), accrued_interest=Decimal(2), accrued_in_payment=True)
    charge = replace(ZERO, payment=Decimal(-1))
    another = replace(charge, event_key="2", operation_id="second-charge")
    sale = replace(SELL, payment=Decimal(51), accrued_interest=Decimal(3), accrued_in_payment=False)
    report = _Data((purchase, charge, another, sale, _Fee(SELL, "-1")), FLAT)
    fill = report["executions"][0]
    assert (fill["clean"], fill["accrued"], fill["amount"]) == (-40, -2, -42), "Lost accrued component"
    assert len(fill["order_fee_ids"]) == 2, "Split charge was collapsed"
    assert report["summary"]["current_profit_loss"] == 9, "Expected 54 - 1 - 42 - 2"
    assert str(report["rounded"]["values"]["current_profit_loss"]) == "9.00"
    assert "return_percent" not in report["rounded"]["values"]


def test_ExplicitOffsetsAndIndexPreservation() -> None:
    """Compare equal wall times with different offsets as distinct UTC instants."""

    first = AT.astimezone(timezone(timedelta(hours=2)))
    second = first.replace(tzinfo=timezone(timedelta(hours=1)))
    bars = (DealInterval(12, first, first + MINUTE), DealInterval(99, second, second + MINUTE))
    rows = (replace(BUY, occurred_at=first), ZERO, replace(SELL, occurred_at=second), _Fee(SELL, "0"))
    request = replace(FLAT, bars=bars, scope=replace(SCOPE, observed_at=AT + timedelta(hours=2)))
    data = _Data(rows, request)
    assert [row["bar_index"] for row in data["executions"]] == [12, 99], "Repeated wall time collapsed"
    assert [row["occurred_at"] for row in data["executions"]] == [AT, AT + timedelta(hours=1)], "Wrong UTC instant"


@pytest.mark.parametrize("fold", [0, 1])
def test_RejectSkippedDealIntervalBoundary(fold: int) -> None:
    """Neither offset makes a skipped local hour valid at either interval boundary."""

    zone = ZoneInfo("Europe/Berlin")
    skipped = datetime(2026, 3, 29, 2, 15, tzinfo=zone, fold=fold)

    with pytest.raises(ValueError, match="nonexistent local Deals time"):
        DealInterval(1, skipped, datetime(2026, 3, 29, 3, 45, tzinfo=zone))

    with pytest.raises(ValueError, match="nonexistent local Deals time"):
        DealInterval(1, datetime(2026, 3, 29, 1, tzinfo=zone), skipped)


def test_RepeatedDealIntervalBoundaryKeepsBothInstants() -> None:
    """The two real occurrences of a repeated local time bound a valid interval."""

    first = datetime(2026, 10, 25, 2, 15, tzinfo=ZoneInfo("Europe/Berlin"))
    bar = DealInterval(1, first, first.replace(fold=1))
    assert bar.end - bar.start == timedelta(hours=1), "The two autumn offsets collapsed"


def test_EquivalentUtcMarkDuringRepeatedHour() -> None:
    """Compare the second London hour with the same absolute UTC instant."""

    london = datetime(2026, 10, 25, 1, tzinfo=ZoneInfo("Europe/London"), fold=1)
    scope = replace(SCOPE, observed_at=london)
    mark = replace(MARK, scope=replace(scope, observed_at=london.astimezone(UTC)))
    rows = (replace(BUY, occurred_at=london - timedelta(days=1)), replace(ZERO, occurred_at=london))
    data = _Data(rows, replace(REQUEST, scope=scope, mark=mark, bars=(), bar_source=None))
    assert data["summary"]["current_profit_loss"] == -10, "A repeated wall hour invalidated a matching mark"


def test_SubMicrosecondBoundaryCannotMoveOnExport() -> None:
    """Reject finer source instants before assigning a bar that a codec could not reproduce."""

    timestamp = import_module("pandas").Timestamp
    before_open = timestamp("2026-12-14T10:59:59.999999999Z")

    with pytest.raises(ValueError, match="microsecond"):
        _Data((replace(BUY, occurred_at=before_open), ZERO))

    with pytest.raises(ValueError, match="microsecond"):
        DealInterval(1, before_open, AT + MINUTE)

    assert _Data((replace(BUY, occurred_at=timestamp(AT)), ZERO)) == _Data((BUY, ZERO)), "Exact instant changed"


def test_ChargesRequireIndependentSourcesButSplitFillsCanShareOne() -> None:
    """One parent fill operation can identify multiple trades without exposing a fee twice."""

    fee = replace(ZERO, payment=Decimal(-1))
    split = replace(BUY, event_key="2", units=1, payment=Decimal(-20))
    first = replace(BUY, units=1, payment=Decimal(-20))
    data = _Data((first, split, fee))
    assert data["summary"]["current_profit_loss"] == -11, "Split execution changed total cash"

    with pytest.raises(UnresolvedHistory, match="fees"):
        _Data((first, split, fee, replace(fee, event_key="2")))


def test_AlternatePrimaryCannotHidePartOfTheSamePosition() -> None:
    """Find conflicts from later aliases and leave unrelated raw or namespaced IDs alone."""

    unrelated = replace(SELL, instrument_id="other", instrument_namespace=None, instrument_aliases=())
    report = _Data((BUY, ZERO, unrelated))
    assert report["summary"]["current_profit_loss"] == -10, "Unrelated posting entered selected P/L"
    scoped = replace(unrelated, instrument_id="external:A", instrument_namespace="external")
    assert _Data((BUY, ZERO, scoped))["summary"] == report["summary"], "Shared raw value merged namespaces"
    alternate = replace(unrelated, instrument_id="alt:001", instrument_namespace="alt", occurred_at=AT - MINUTE)
    request = replace(REQUEST, instrument=replace(FUND, aliases=()), mark=None)

    with pytest.raises(UnresolvedHistory, match="alias"):
        _Data((alternate, BUY, ZERO), request)


@pytest.mark.parametrize(("rows", "request_data", "reason"), [
    ((BUY, ZERO), replace(REQUEST, mark=None), "missing_current_value"),
    ((BUY, ZERO), replace(REQUEST, mark=Evidence(EvidenceStatus.STALE, SCOPE)), "missing_current_value"),
    ((BUY, ZERO), replace(REQUEST, history_complete=False), "incomplete_history"),
    ((BUY, ZERO), FLAT, "custody_mismatch"),
    ((BUY,), REQUEST, "missing_posted_fee"),
    ((BUY, ZERO, SELL), FLAT, "missing_posted_fee"),
    ((ZERO,), FLAT, "unmatched_fee"),
    ((SELL, _Fee(SELL, "0")), FLAT, "unverified_long_history"),
    ((BUY, ZERO, replace(SELL, occurred_at=AT), _Fee(SELL, "0")), FLAT, "unverified_long_history"),
])
def test_UnknownProfitRetainsEvidence(
    rows: tuple[Posting, ...], request_data: DealsSeriesInput, reason: str,
) -> None:
    """Suppress both measures on unresolved scope, missing charges, marks or execution order."""

    report = _Data(rows, request_data)
    summary = report["summary"]
    assert reason in summary["reasons"] and summary["status"] == "incomplete", "Missing diagnostic"
    assert summary["current_profit_loss"] is None and summary["return_percent"] is None, "Invented P/L"
    assert len(report["executions"]) + len(report["fees"]) == len(rows), "Incomplete rows silently dropped"


@pytest.mark.parametrize("changes", [
    {"scope": None}, {"history_complete": 1}, {"expected_units": True}, {"expected_units": -1},
    {"currency": "rub"}, {"basis_method": "fifo"}, {"bars": []}, {"bar_source": None},
    {"bars": (BARS[0], BARS[0])},
    {"bars": tuple(reversed(BARS))}, {"instrument": replace(FUND, provider="other")},
])
def test_InvalidSeriesContract(changes: dict[str, Any]) -> None:
    """Never allow ambiguous interval membership or malformed request scope."""

    with pytest.raises((ValueError, TypeError)):
        replace(REQUEST, **changes)


@pytest.mark.parametrize("changes", [
    {"index": True}, {"index": " 9"}, {"start": AT.replace(tzinfo=None)}, {"end": AT},
])
def test_InvalidIntervals(changes: dict[str, Any]) -> None:
    """Reject padded indexes, missing zones and empty bounds."""

    with pytest.raises(ValueError):
        replace(BARS[0], **changes)


@pytest.mark.parametrize("mark", [
    replace(MARK, scope=replace(SCOPE, account=replace(ACCOUNT, environment=Environment.LIVE))),
    replace(MARK, scope=replace(SCOPE, observed_at=AT)), replace(MARK, scope=replace(SCOPE, revision="wrong")),
    replace(MARK, value=DealsMark(FUND, 1, Money(30, "RUB"))),
    replace(MARK, value=DealsMark(FUND, 2, Money(30, "USD"))),
    replace(MARK, value=DealsMark(replace(FUND, aliases=()), 2, Money(30, "RUB"))),
    Evidence(EvidenceStatus.STALE, replace(SCOPE, observed_at=SCOPE.observed_at + MINUTE)),
    Evidence(EvidenceStatus.UNAVAILABLE, replace(SCOPE, revision="different")),
])
def test_InvalidCurrentMark(mark: Evidence[DealsMark]) -> None:
    """Prevent global account values or stale marks from contaminating the selected position."""

    with pytest.raises(ValueError):
        _Data((BUY, ZERO), replace(REQUEST, mark=mark))


@pytest.mark.parametrize("row", [
    replace(SELL, operation_id=BUY.operation_id),
    replace(SELL, instrument_id="uid:other", operation_id=BUY.operation_id),
    replace(SELL, instrument_id="A", instrument_namespace=None, instrument_aliases=()),
    replace(SELL, instrument_aliases=(("alt", "002"),)),
    replace(SELL, instrument_id="alt:001", instrument_namespace="alt", instrument_aliases=(("uid", "A"),)),
    replace(SELL, instrument_id="alt:001", instrument_namespace="alt", instrument_aliases=()),
    replace(SELL, instrument_id="isin:other", instrument_namespace="isin"),
    replace(SELL, instrument_id="001", instrument_namespace=None, instrument_aliases=()),
    replace(SELL, instrument_id="alt:001", instrument_namespace=None, instrument_aliases=()),
    replace(SELL, currency="USD"),
    replace(SELL, occurred_at=SCOPE.observed_at + MINUTE),
])
def test_RejectInconsistentLedgerEvidence(row: Posting) -> None:
    """Reject unresolved source, identity, currency and chronology conflicts before projection."""

    with pytest.raises(UnresolvedHistory):
        _Data((BUY, row))


def test_RejectInvalidLedger() -> None:
    """Check primary scope and cash integrity before considering a projection."""

    with pytest.raises(TypeError):
        QueryDealsSeries(cast(Any, None), REQUEST)

    with pytest.raises(UnresolvedHistory, match="account"):
        QueryDealsSeries(ReconcileLedger("foreign", ()), REQUEST)

    with pytest.raises(UnresolvedHistory, match="totals"):
        QueryDealsSeries(replace(ReconcileLedger("0001", (BUY,)), totals=()), REQUEST)


def test_RealizedProfitAcrossBars():
    """A partial sale across candle boundaries retains the exact proceeds and acquisition debit."""

    opening = _Fill("A", "1", 0, 3, "-3")
    sales = [_Fill(str(i), "1", i * 60, -1, f"1.{amount}") for i, amount in enumerate(("123", "234", "345"), 1)]
    rows = [opening, *sales, *[_Fee(fill, "0") for fill in (opening, *sales)]]
    report = QueryDealsSeries(ReconcileLedger("0001", reversed(rows)), FLAT).data
    assert report["summary"]["current_profit_loss"] == Decimal("0.702")
    assert str(report["rounded"]["values"]["current_profit_loss"]) == "0.70"


def test_RealizedAndUnrealizedProfitUseOneExactPartialSaleBasis() -> None:
    """Split the fixed #110 ledger without rounding posted entry costs early."""

    opening = _Fill("A", "1", 0, 20, "-2000")
    sale = _Fill("B", "1", 60, -10, "1030")
    rows = (opening, _Fee(opening, "-2"), sale, _Fee(sale, "-1"))
    mark = Evidence(
        EvidenceStatus.OBSERVED, SCOPE, DealsMark(FUND, 10, Money("1020", "RUB")), confidence=Decimal(1),
    )
    request = replace(REQUEST, expected_units=10, mark=mark, bars=(), bar_source=None)
    report = _Data(rows, request)
    summary = report["summary"]

    assert summary["cost_basis_method"] == "fifo"
    assert summary["cost_basis_status"] == "ok" and not summary["cost_basis_reasons"]
    assert summary["realized_basis"] == Decimal(1001)
    assert summary["remaining_basis"] == Decimal(1001)
    assert summary["realized_profit_loss"] == Decimal(28)
    assert summary["unrealized_profit_loss"] == Decimal(19)
    assert summary["current_profit_loss"] == Decimal(47)
    assert report["rounded"]["values"]["current_profit_loss"] == Decimal("47.00")


def test_ProfitSplitRetainsNanounitsUntilTheFinalCurrencyResult() -> None:
    """Keep the acquisition remainder exact when one cent spans three units."""

    opening = _Fill("A", "1", 0, 3, "-1.00")
    sale = _Fill("B", "1", 60, -1, "0.34")
    rows = (opening, _Fee(opening, "-0.01"), sale, _Fee(sale, "0"))
    mark = Evidence(EvidenceStatus.OBSERVED, SCOPE, DealsMark(FUND, 2, Money("0.68", "RUB")))
    report = _Data(rows, replace(REQUEST, expected_units=2, mark=mark, bars=(), bar_source=None))
    summary = report["summary"]

    assert summary["realized_basis"] == Decimal("0.336666666")
    assert summary["remaining_basis"] == Decimal("0.673333334")
    assert summary["realized_profit_loss"] == Decimal("0.003333334")
    assert summary["unrealized_profit_loss"] == Decimal("0.006666666")
    assert summary["current_profit_loss"] == Decimal("0.010000000")
    assert report["rounded"]["values"]["realized_profit_loss"] == Decimal("0.00")
    assert report["rounded"]["values"]["unrealized_profit_loss"] == Decimal("0.01")
    assert report["rounded"]["values"]["current_profit_loss"] == Decimal("0.01")


def test_MissingMarkRetainsRealizedProfitAndBasisPolicy() -> None:
    """A missing open-position price cannot erase an independently proved exit."""

    first = _Fill("A", "1", 0, 1, "-100")
    second = _Fill("B", "1", 10, 1, "-200")
    sale = _Fill("C", "1", 60, -1, "150")
    rows = (first, _Fee(first, "0"), second, _Fee(second, "0"), sale, _Fee(sale, "0"))
    request = replace(REQUEST, expected_units=1, mark=None, bars=(), bar_source=None)

    fifo = _Data(rows, request)["summary"]
    average = _Data(rows, replace(request, basis_method=BasisMethod.AVERAGE))["summary"]

    assert fifo["status"] == "incomplete" and fifo["reasons"] == ("missing_current_value",)
    assert fifo["cost_basis_status"] == "partial"
    assert fifo["realized_profit_loss"] == Decimal(50)
    assert fifo["remaining_basis"] == Decimal(200)
    assert fifo["unrealized_profit_loss"] is None and fifo["current_profit_loss"] is None
    assert average["realized_profit_loss"] == Decimal(0)
    assert average["remaining_basis"] == Decimal(150)
