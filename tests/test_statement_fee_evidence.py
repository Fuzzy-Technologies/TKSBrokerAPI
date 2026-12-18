"""Distinguish statement-confirmed zeros from missing charges in cursor windows."""

from copy import deepcopy
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest

from tksbrokerapi.connectors.tinvest.operations import ReconcileTInvestOperations
from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney
from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger, UnresolvedHistory
from tksbrokerapi.projections import QueryLedgerDeals


@pytest.fixture
def fund_window():
    """Provide one completed fund purchase and a complete cursor without a fee row."""

    fill = Posting(
        "demo", "native-order", "native-fill", "cursor-operation", "instrument_uid:fund-uid",
        datetime(2026, 3, 1, tzinfo=UTC), PostingKind.BUY, "RUB", Decimal(-100), units=2,
        instrument_namespace="instrument_uid",
    )
    operation = {
        "brokerAccountId": "demo", "instrumentUid": "fund-uid", "instrumentType": "etf",
        "id": "cursor-operation", "type": "OPERATION_TYPE_BUY", "state": "OPERATION_STATE_EXECUTED",
        "quantityDone": "2", "payment": {"currency": "rub", "units": "-100", "nano": 0},
    }

    return fill, [(None, {"items": [operation], "hasNext": False})]


@pytest.fixture
def verified_statement_fee(fund_window):
    """Supply the explicit statement zero for the independently matched account and fill."""

    fill, _ = fund_window
    statement_commission = DecodeMoney({"currency": "rub", "units": "0", "nano": 0})

    return replace(
        fill, kind=PostingKind.FEE, event_key="statement-broker-fee", operation_id="statement:fixture-report:row-7",
        occurred_at=fill.occurred_at + timedelta(microseconds=125_000), payment=statement_commission.amount,
        currency=statement_commission.currency, units=0,
    )


@pytest.mark.parametrize("embedded_zero", [False, True])
def test_MissingStatementKeepsFeeUnknown(fund_window, embedded_zero):
    """Keep the fee unknown without a posted charge, even with embedded commission."""

    fill, pages = fund_window

    if embedded_zero:
        pages[0][1]["items"][0]["commission"] = {"currency": "rub", "units": "0", "nano": 0}

    original = deepcopy(pages)
    cursor_ledger = ReconcileTInvestOperations(fill.account_id, pages, evidence=[fill])
    cursor_ledger.CheckCash()
    total, = cursor_ledger.totals
    view = QueryLedgerDeals(cursor_ledger).data
    row, = view["operations"]

    assert (total.amount, total.posted_fees) == (Decimal(-100), None), "Missing fee became a confirmed payment"
    assert view["summary"]["brokerCom"] == {}, "The cursor view acquired an unposted charge"
    assert row["source_ids"] == ("cursor-operation",) and row["kind"] == "buy", "Cursor provenance was changed"
    assert pages == original, "The cursor replay changed its input pages"


@pytest.mark.parametrize("offset_us", [-500_000, 125_000])
def test_StatementZeroKeepsItsOwnSourceWithoutChangingCursor(fund_window, verified_statement_fee, offset_us):
    """Reconcile a statement fee independently and retain its original provenance."""

    fill, pages = fund_window
    original = deepcopy(pages)
    cursor_ledger = ReconcileTInvestOperations(fill.account_id, pages, evidence=[fill])
    verified_statement_fee = replace(
        verified_statement_fee, occurred_at=fill.occurred_at + timedelta(microseconds=offset_us),
    )
    before = QueryLedgerDeals(cursor_ledger).data

    with pytest.raises(UnresolvedHistory, match="posting evidence is absent from the operations window"):
        ReconcileTInvestOperations(fill.account_id, pages, evidence=[fill, verified_statement_fee])

    statement_ledger = ReconcileLedger(fill.account_id, [fill, verified_statement_fee])
    statement_ledger.CheckCash()
    total, = statement_ledger.totals
    report = QueryLedgerDeals(statement_ledger).data
    assert len(report["operations"]) == 2, "Expected exactly one execution and one fee"
    buy, = (row for row in report["operations"] if row["kind"] == "buy")
    fee, = (row for row in report["operations"] if row["source_ids"] == (verified_statement_fee.operation_id,))

    assert statement_ledger.account_id == cursor_ledger.account_id == "demo", "Statement scope was lost"
    assert (total.amount, total.posted_fees) == (Decimal(-100), Decimal(0)), "The signed debit or explicit zero changed"
    assert report["summary"]["brokerCom"] == {"rub": Decimal(0)}, "Statement fee was lost in the report"
    assert report["summary"]["opsCount"] == 1, "A fee observation became a second execution"
    assert (buy,) == before["operations"], "The statement view changed the original execution"
    assert (fee["kind"], fee["order_key"], fee["amount"], fee["currency"], fee["posted"]) == (
        "broker_fee", "native-order", Decimal(0), "rub", True,
    ), "The reported statement evidence has the wrong scope or amount"
    assert fee["source_ids"] == ("statement:fixture-report:row-7",), "The zero lost its statement provenance"
    assert fee["occurred_at"] == verified_statement_fee.occurred_at, "The cursor timestamp replaced the statement timestamp"
    assert QueryLedgerDeals(cursor_ledger).data == before and cursor_ledger.totals[0].posted_fees is None
    assert pages == original, "The statement confirmation added a fictitious cursor operation"


@pytest.mark.parametrize("changes", [{"account_id": "foreign"}, {"instrument_id": "instrument_uid:other-fund"}])
def test_StatementLedgerRejectsConflictingScope(fund_window, verified_statement_fee, changes):
    """Reject a conflicting account or instrument before constructing a statement view."""

    fill, _ = fund_window
    conflicting_fee = replace(verified_statement_fee, **changes)

    with pytest.raises(UnresolvedHistory, match="account|multiple instruments"):
        ReconcileLedger(fill.account_id, [fill, conflicting_fee])


def test_StatementLedgerRejectsConflictingRevision(fund_window, verified_statement_fee):
    """Keep contradictory statement revisions from creating confirmed fee evidence."""

    fill, _ = fund_window
    revised = replace(verified_statement_fee, operation_id="statement:revised-report:row-7", payment=Decimal(-1))

    with pytest.raises(UnresolvedHistory, match="inconsistent evidence"):
        ReconcileLedger(fill.account_id, [fill, verified_statement_fee, revised])


def test_ThreeSeparateBookedFees(fund_window, verified_statement_fee):
    """Retain three statement identities, deduplicate a replay and never recalculate posted cash."""

    fill, _ = fund_window
    fees = [
        replace(verified_statement_fee, payment=Decimal("-0.01"), event_key=f"fee-{i}", operation_id=f"statement:{i}")
        for i in range(3)
    ]
    ledger = ReconcileLedger(fill.account_id, [*fees, fill, fees[1]])
    data = QueryLedgerDeals(ledger).data
    assert len(data["operations"]) == 4 and ledger.totals[0].amount == Decimal("-100.03")
    assert data["summary"]["brokerCom"]["rub"] == Decimal("-0.03")
    assert str(data["rounded_summary"]["rub"]["values"]["brokerCom"]) == "-0.03"
