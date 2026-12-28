# Read a Deals series

`QueryDealsSeries(ledger, request)` produces an immutable `deals.series`
[projection](queries.md) with `schema_version=1`. Reuse it for analytics,
chart markers and [exports](projection-serialization.md). The query does
no I/O. It emits private account data. Use synthetic fixtures in public
examples.

## Reproduce a partial sale

Run `python -B -m doctest docs/deals-series.md`. This ledger uses one
execution number in two orders. The sale falls at the exclusive end of
the only supplied bar and stays visible without a bar index.

```pycon
>>> from datetime import UTC, datetime, timedelta
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import AccountRef, Environment, InstrumentRef, NativeIdentifier
>>> from tksbrokerapi.cost_evidence import Evidence, EvidenceScope, EvidenceStatus
>>> from tksbrokerapi.deals_series import DealInterval, DealsMark, DealsSeriesInput, QueryDealsSeries
>>> from tksbrokerapi.domain.money import Money
>>> from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger
>>> account = AccountRef("memory", Environment.SANDBOX, "001")
>>> instrument = InstrumentRef("memory", NativeIdentifier("uid", "x"))
>>> at = datetime(2026, 12, 14, 11, tzinfo=UTC)
>>> end = at + timedelta(minutes=5)
>>> scope = EvidenceScope(account, "fixture", end)
>>> ledger = ReconcileLedger("001", (
...     Posting("001", "a", "1", "buy", "uid:x", at, PostingKind.BUY, "RUB",
...             Decimal(-49), 2, instrument_namespace="uid"),
...     Posting("001", "a", "1", "fee-a", "uid:x", at, PostingKind.FEE, "RUB",
...             Decimal(-1), instrument_namespace="uid"),
...     Posting("001", "b", "1", "sell", "uid:x", end, PostingKind.SELL, "RUB",
...             Decimal(30), 1, instrument_namespace="uid"),
...     Posting("001", "b", "1", "fee-b", "uid:x", end, PostingKind.FEE, "RUB",
...             Decimal(0), instrument_namespace="uid"),
... ))
>>> mark = Evidence(EvidenceStatus.OBSERVED, scope, DealsMark(instrument, 1, Money(25, "RUB")))
>>> request = DealsSeriesInput(scope=scope, instrument=instrument, currency="RUB",
...                           history_complete=True, expected_units=1, mark=mark,
...                           bars=(DealInterval(12, at, end),), bar_source="sample bars")
>>> data = QueryDealsSeries(ledger, request).data
>>> summary = data["summary"]
>>> summary["acquisition_outlay"], summary["current_profit_loss"], summary["return_percent"]
(Decimal('50'), Decimal('5'), Decimal('10'))
>>> summary["realized_profit_loss"], summary["unrealized_profit_loss"]
(Decimal('5.000000000'), Decimal('0E-9'))
>>> [row["bar_index"] for row in data["executions"]]
[12, None]

```

## Input and evidence

Use one provider, environment and account. The caller verifies the ledger
origin, chooses the instrument and binds the matching candle stream. Pass
confirmed fills through `PostingFromExecution` and `PostingsForAccount`
before reconciliation. Each fee needs independent posting evidence.
The series checks the ledger account ID and selects the exact native
`namespace:value` key. Resolve conflicting aliases upstream.

Supply independent closing custody in instrument units. Set
`history_complete=True` only for continuous execution history starting
flat, including final posted charges. Chart intervals may cover just a
subset of that history. The caller provides the current gross value of
all remaining units at valuation in the same currency, including any bond
accrual. A positive balance requires an observed mark. No purchase price
or candle substitutes for that evidence.

## Cash and percentages

Amounts use major units of the uppercase native currency. Each posting
retains signed `clean`, `accrued` and `amount`. Buy cash is negative,
sale cash positive and charges nonpositive.

| Summary field | Meaning |
| --- | --- |
| `purchase_cash` | Positive purchase outlay including paid accrual, before charges |
| `sale_cash` | Sale proceeds including received accrual, before charges |
| `acquisition_outlay` | Purchase cash plus paid buy fees |
| `net_sale_cash` | Sale cash less paid sell fees |
| `current_value` | Gross value of the remaining units, zero for flat custody |
| `cost_basis_method` | Declared `fifo` or `average` allocation policy |
| `cost_basis_status` | `ok`, `partial`, `incomplete` or `empty` split availability |
| `realized_basis` | Acquisition cash, paid accrual and posted entry fees allocated to sold units |
| `remaining_basis` | Acquisition cash, paid accrual and posted entry fees allocated to open units |
| `realized_profit_loss` | Net posted sale cash less the selected acquisition basis |
| `unrealized_profit_loss` | Gross current value less the remaining acquisition basis |
| `current_profit_loss` | Net sale cash plus current value less acquisition outlay |
| `return_percent` | 100 times that gain divided by acquisition outlay |

The denominator covers all purchases in the supplied history, including
units already sold. `MeasurePerformance` rounds the percentage to 34
significant digits. This combined trading result excludes distributions,
principal repayments, taxes, financing, FX and hypothetical liquidation
costs. Use it for long holdings with no unrepresented cash flows.

`basis_method` declares either FIFO (the backward-compatible default) or an
average acquisition basis. The split replays the same reconciled ledger and
allocates posted entry fees once. It retains nanounit precision through the
allocation and aggregation; `rounded` applies the currency rule only to final
public amounts. A missing current mark leaves realized P/L available when the
sale and its basis are complete, but unrealized and combined P/L remain
unknown. Never add native currencies together; issue one request per currency.

A successful empty history returns `status=empty` with no P/L or return.
Missing fees, an unpaired fee, a missing current value, incomplete history,
a custody mismatch or a sale unsupported by units held before its instant
produce `status=incomplete` with `reasons`. Both measures remain unknown.
Contradictory identities, currencies or timestamps raise before projection.

## Chart coordinates

The root scope and each original Deals `source_id` identify an execution
by account, order, kind and event. Keep `source_ids` for the revision
trail. `ledger_index` indexes the original reconciled movements, including
fees and unrelated instruments. It is local to this snapshot.

`executions` is chronological. Equal instants retain ledger order.
`units` is positive, `signed_units` is negative for sales and `lot_size`
is historical or unknown. Each fill references its order's `order_fee_ids`
or null. Count the separate `fees` rows once per posting.

Each bar retains its supplied integer or text `index`, UTC `start` and
UTC `end`. Its `execution_indices` are zero-based offsets into
`executions`. The start is inclusive and the end exclusive. An unmatched
fill keeps its original instant in UTC and a null `bar_index`. Times
finer than a microsecond fail before interval assignment or export. No
timestamps are interpolated. The query consumes explicit intervals
without fetching candles, resolving symbols or inferring session hours.
