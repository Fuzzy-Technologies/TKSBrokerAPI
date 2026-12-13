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
