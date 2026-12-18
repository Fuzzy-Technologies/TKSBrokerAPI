# Query an existing snapshot

Use [QueryRows](../tksbrokerapi/projections.py) to select structured values
after reading and enriching the data. The selector receives each row once.
Pass a pure function. Preserve units, source identities and missing values.
Use `context` for account scope, observation time, revision and any conflict.
A result exposes `name` and `data`. Renderers can reuse it without access
to a connector. Maps and sequences are detached and immutable.

| View | Input | Example fields |
| --- | --- | --- |
| `ACCOUNT` | Bound accounts | Provider, environment, account ID |
| `PORTFOLIO` | Enriched holdings | Instrument ID, signed units, unreserved units |
| `INSTRUMENTS` | Listing records | Namespaced ID, venue, session |
| `MARKET_DATA` | Observations | Time, mark, quotation unit |
| `ANALYTICS` | Computed metrics | Metric, value, unit |
| `HISTORY` | Execution history | Fill ID, quantity, cash consideration, currency |

For an enriched portfolio, preserve an unknown balance when the source
observations disagree. An absent listing must never remove a row.

```python
from tksbrokerapi.projections import QueryRows, View


def Portfolio(snapshot):
    """Project positions without acquiring or rendering another snapshot."""

    observation = snapshot.reads.portfolio

    return QueryRows(
        View.PORTFOLIO,
        snapshot.holdings,
        lambda row: {
            "namespace": row.position.instrument.primary.namespace,
            "instrument_id": row.position.instrument.primary.value,
            "units": row.position.quantity,
            "unreserved_units": row.unreserved_units,
        },
        context={
            "provider": observation.account.provider,
            "environment": observation.account.environment,
            "account": observation.account.account_id,
            "observed_at": observation.observed_at,
            "revision": observation.revision,
            "conflict": snapshot.conflict,
        },
    )
```

## From Deals() to QueryDeals()

The 1.x client could return an empty summary when report output was
disabled. The 2.x query takes one normalized ledger for a single account
and period. Reconcile overlapping reads and map provider operation types
before calling it. Include a distinct source ID for each row and a signed
exact payment with its currency. A pending row can have no payment.
Only posted payments contribute to totals. A posted zero is explicit.

`QueryDeals(rows).data` always contains `operations` and `summary`.
For a RUB 100 purchase and a RUB 1 fee, `summary["buyTotal"]["rub"]`
is −100 and `summary["brokerCom"]["rub"]` is −1. Totals retain the
familiar keys with lowercase currency codes. Missing flows leave an
empty currency map. The query performs no FX conversion. Pass the
result to as many consumers as needed. Choose console or file output
in the application after evaluating the query.

### Reconcile overlapping reads

Use `QueryLedgerDeals` for [reconciled executions and charges](../tksbrokerapi/ledger.py).
The connector must resolve stable order and event keys first. The same
event key may occur in multiple orders or identify both a fill and a fee.
Each `source_id` encodes the order key, posting kind and event key within
one account. The separate `source_ids` list retains the original source references.

```python
from dataclasses import replace
from datetime import UTC, datetime
from decimal import Decimal

from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger
from tksbrokerapi.projections import QueryLedgerDeals

at = datetime(2026, 3, 1, tzinfo=UTC)
fill = Posting("demo", "order", "1", "op1", "share", at, PostingKind.BUY, "RUB", Decimal(-100), units=2)
fee = Posting("demo", "order", "1", "op2", "share", at, PostingKind.FEE, "RUB", Decimal(-1))
ledger = ReconcileLedger("demo", [fill, fee, replace(fee, operation_id="op3")])
report = QueryLedgerDeals(ledger).data
assert report["summary"]["brokerCom"] == {"rub": Decimal(-1)}, "The same fee was counted twice"
assert report["summary"]["opsCount"] == 1, "The fee was counted as an execution"
```

The example supplies no historical lot terms. The fill keeps two units
and an unknown `lot_size`. The current catalogue cannot establish a past lot size.

### Verify an existing T-Invest operations window

[ReconcileTInvestOperations](../tksbrokerapi/connectors/tinvest/operations.py)
checks previously collected [cursor pages](https://developer.tbank.ru/invest/api/operations-service-get-operations-by-cursor)
against an independent execution journal. It does no network or file I/O.
Use a single account and period, filtered to executed purchases, sales and
standalone broker fees. Supply each pair of sent cursor and response in order,
starting with `None`. A terminal empty page is valid. Missing pages, unsupported
rows and unconfirmed allocations raise `UnresolvedHistory`.

The [provider warns](https://developer.tbank.ru/invest/services/operations/operations_problems)
that operation IDs can change and trade IDs can differ between services. Use
the current operation ID only to locate a row in this window. Supply stable
order and event keys, execution time, instrument UID, units and signed cash
per execution from independently matched records. For each revised ID, include
the same postings with their original keys and the revised `operation_id`.
Never invent a match from equal prices, dates or totals.

```python
from datetime import UTC, datetime
from decimal import Decimal

from tksbrokerapi.connectors.tinvest.operations import ReconcileTInvestOperations
from tksbrokerapi.ledger import Posting, PostingKind
from tksbrokerapi.projections import QueryLedgerDeals

fill = Posting(
    "demo", "order", "fill", "observed", "instrument_uid:fund-uid", datetime(2026, 3, 1, tzinfo=UTC),
    PostingKind.BUY, "RUB", Decimal(-100), units=2, instrument_namespace="instrument_uid",
)
row = {
    "brokerAccountId": "demo", "instrumentUid": "fund-uid", "instrumentType": "etf",
    "id": "observed", "type": "OPERATION_TYPE_BUY", "state": "OPERATION_STATE_EXECUTED",
    "quantityDone": "2", "payment": {"currency": "rub", "units": "-100", "nano": 0},
}
pages = [(None, {"items": [row], "hasNext": False})]
ledger = ReconcileTInvestOperations("demo", pages, evidence=[fill])
summary = QueryLedgerDeals(ledger).data["summary"]
assert summary["buyTotal"] == {"rub": Decimal(-100)}, "The verified debit changed"
assert ledger.totals[0].posted_fees is None, "A missing fee was treated as confirmed"
```

The adapter checks signed payment, currency and `quantityDone` in units.
It supports cash purchases and sales of shares, ETFs, bonds and currencies.
Split operations require `tradesInfo.trades`. Every supplied breakdown must
match execution times and units. Revised identifiers and regrouped
operations cannot change the reported execution prices. Fills with identical
times and units and different prices must stay together for replay checks.
A replay can narrow the candidate executions for a repeated trade number.
The remaining candidates must still allow distinct executions for the trades
reported together. The order date does not establish execution time. Trade
times that lose sub-microsecond precision are rejected.

When two purchases or sales cover exactly the same order and set of fills,
the adapter compares any supplied operation prices at wire precision, including
the currency. A conflict requires checking the source records. A regrouped
subset can have a different price. The adapter never computes an average from
trade prices or uses a quote to replace a posted payment.

Bonds require explicit `accrued_in_payment` and independently verified accrued
interest totals. Provide `lot_history` only for documented effective intervals.
Within the cursor window, only a separate posted broker fee can confirm zero or a charge. If the fee
names a parent purchase or sale in this window, both must refer to the same
order. A missing parent cannot establish a link to an order. An embedded
`commission` field cannot verify a fee. The ledger cannot establish that the
upstream source was complete or that the journal is independent. Verify the
requested period and filters separately before passing pages to the adapter.

### Reconcile an independently confirmed statement fee

A complete broker statement can explicitly report zero `brokerCommission`
for an execution whose cursor window has only the purchase row. Verify each
source for the same account, period and filters. Bind the statement row to
one independently identified execution using the order ID and confirmed
instrument, side, executed units, currency and signed cash components. Keep
the fee unknown when the statement field is absent. Treat ambiguous order-to-fill
allocations or inconsistent scope or cash as unresolved. Trade IDs from
different services use separate namespaces.

First verify the cursor with `ReconcileTInvestOperations` as above. Then use
`ReconcileLedger` to build a separate statement view of this independently
matched execution. Use the statement's observed timestamp and a source
reference to its immutable report and row. Keep that reference out of the
cursor matcher and keep the original cursor pages intact. Reconcile any
overlapping charges between sources before choosing which evidence to count.

```python
from dataclasses import replace

from tksbrokerapi.connectors.tinvest.quotations import DecodeMoney
from tksbrokerapi.ledger import ReconcileLedger, UnresolvedHistory

# Synthetic statement evidence already verified for the single fund fill above.
commission = DecodeMoney({"currency": "rub", "units": "0", "nano": 0})
statement_ref = "statement:demo-report:row-7"
statement_time = datetime(2026, 3, 1, microsecond=125000, tzinfo=UTC)
if commission.currency != fill.currency or not commission.amount.is_zero():
    raise UnresolvedHistory("expected an explicit statement zero in the execution currency")

statement_fee = replace(
    fill, kind=PostingKind.FEE, event_key="statement-broker-fee", operation_id=statement_ref,
    occurred_at=statement_time, payment=commission.amount, units=0,
)
statement_ledger = ReconcileLedger(fill.account_id, [fill, statement_fee])
statement_ledger.CheckCash()
statement_view = QueryLedgerDeals(statement_ledger).data
assert statement_ledger.totals[0].amount == Decimal(-100), "The confirmed zero changed net cash"
assert statement_view["summary"]["brokerCom"] == {"rub": Decimal(0)}, "The reported zero was lost"
matches = [row for row in statement_view["operations"] if row["source_ids"] == (statement_ref,)]
assert len(matches) == 1 and matches[0]["kind"] == "broker_fee", "Expected one statement fee"
assert QueryLedgerDeals(ledger).data["summary"]["brokerCom"] == {}, "The cursor acquired a charge"
```
