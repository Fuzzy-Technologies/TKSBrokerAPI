# Audit a share's closed trades

`QueryShareAudit(ledger, request)` evaluates a single long share position offline.
It returns an immutable `Projection` named `share.audit` with `schema_version=1`.
The same values can feed a report, a Python client or the
[projection codec](projection-serialization.md).

## Example

The order fees are posted separately. One confirmed zero and a 0.25 RUB fee
leave 4.75 RUB of profit on a position held for two hours.

```pycon
>>> from datetime import UTC, datetime, timedelta
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import AccountRef, Environment
>>> from tksbrokerapi.cost_evidence import EvidenceScope
>>> from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger
>>> from tksbrokerapi.share_audit import QueryShareAudit, QueryShareAuditTable, ShareAuditInput
>>> account = AccountRef("sample", Environment.SANDBOX, "001")
>>> start = datetime(2026, 1, 5, 9, tzinfo=UTC)
>>> end = start + timedelta(hours=2)
>>> ledger = ReconcileLedger("001", (
...     Posting("001", "a", "1", "op1", "abc", start, PostingKind.BUY, "RUB", Decimal("-100"), 1),
...     Posting("001", "a", "2", "op2", "abc", start, PostingKind.FEE, "RUB", Decimal("0")),
...     Posting("001", "b", "1", "op3", "abc", end, PostingKind.SELL, "RUB", Decimal("105"), 1),
...     Posting("001", "b", "2", "op4", "abc", end, PostingKind.FEE, "RUB", Decimal("-0.25")),
... ))
>>> scope = EvidenceScope(account, "sample-ledger", end, "revision-1")
>>> request = ShareAuditInput(scope, "abc", "RUB", history_complete=True, expected_units=0)
>>> report = QueryShareAudit(ledger, request)
>>> summary = report.data["summary"]
>>> summary["closed_count"], summary["mean_holding_seconds"], summary["total_profit"]
(1, Decimal('7200'), Decimal('4.75'))
>>> report.data["trades"][0]["event_indices"]
(0, 1, 2, 3)
>>> table = QueryShareAuditTable(ledger, (request,))
>>> table.name, table.data["rows"][0]["mean_profit"]
('share.audit.table', Decimal('4.75'))

```

## Evidence and units

Supply a reconciled ledger from the selected provider and environment. The
caller verifies the asset class and binds that provenance. The ledger itself
identifies an account by ID only. Select the exact instrument key, including
its namespace when present. Supply the observed closing quantity in share
units as `expected_units`. Set `history_complete=True` only for continuous
execution history from a known flat position through the observation time.

The query rechecks ledger cash. It rejects a different account, mixed
currencies, bond accruals, conflicting identities and selected events after
the observation time. Each native namespace must be distinct within a
posting. A source from the selected revision trail cannot also belong to
another instrument, order or side. Split fills may share a parent operation.
Distinct fee events require independent sources, including their revisions.
No currency conversion, marks, taxes, dividends,
corporate actions, transfers, shorts or investment recommendations enter the
calculation. The caller must establish that posted charges are final.

## Per-instrument table

`QueryShareAuditTable(ledger, requests)` consumes one or more same-scope
`ShareAuditInput` values and copies their accepted summaries into
`share.audit.table` v1. Rows are ordered by currency and instrument identity.
Each row retains closed, open and incomplete counts, the rule, exact duration
and profit statistics, rounded final money and the source event count.

The table rejects duplicate instrument requests or mixed provider,
environment, account, observation, source and revision scopes. It never adds
different currencies together. An unpartitionable audit is one incomplete row;
an explicit incomplete closed cycle is counted once. Empty execution history
for a requested instrument remains a row with zero closed cycles and unknown
duration and profit. Rendering consumes this projection and owns no financial
calculation.

## Result and rules

The result echoes the request fields, including `provider`, `environment`,
`account_id`, `observed_at`, `source` and `revision`. Each entry in `trades`
links to zero-based indices in `events`. Those events retain order, kind,
event key, original and revised source IDs, native identity metadata, UTC
time, units and signed amount. Handle exports as private account data.

| Trade status | Rule | Interpretation |
| --- | --- | --- |
| `closed` | `flat_to_flat` | From first buy until units return to zero. Add all signed fills and posted order fees once, including delayed fees. |
| `open` | `remaining_units` | Keep the remaining units and opening time. Closure, elapsed holding time and profit are unknown. |
| `incomplete` | `missing_posted_fee` | A closed trade lacks one or more order charges. List the affected orders, retain the duration and withhold profit. |

`summary.closed_count` includes positions closed without full fee evidence.
A missing fee on a closure changes the summary rule from `closed_cycles` to
`missing_posted_fee` and withholds both profit fields. With no closed trades,
`closed_count` is zero and all three financial and duration statistics are
unknown. Otherwise `total_profit` is exact pre-tax cash after fees in major
currency units. Divide the total and the sum of elapsed microseconds by the
closed count, converting the latter to seconds. Both means use 34 significant
digits with half-even rounding.

When a reliable partition is impossible, the query returns
`summary.status=incomplete`, retains the events and leaves trades empty.
All statistics, including the count, are unknown. The rule identifies the
first failing check, one of `incomplete_history`, `ambiguous_execution_time`
(opposite sides at one instant), `unmatched_sale`, `order_spans_trades`,
`custody_mismatch` or `unmatched_fee`. Supply corrected evidence before
using those statistics.
