# Market observations v1

A connector normalizes identifiers, quantities and native enums before
constructing [market reads](../tksbrokerapi/domain/market.py). A service calls
`MarketReads.Enrich()` once. Projections reuse the returned `MarketSnapshot`
without contacting a provider or formatting the result. Consumers can check
`MARKET_MODEL_VERSION`. A change in units, identity or reconciliation
semantics requires a new major contract version.

| Input | Meaning |
| --- | --- |
| Portfolio | Original immutable holdings. Keep signed instrument units, optional lot counts and source IDs. |
| Custody | Total units and reserved units per instrument. Normalize separate custody rows before reconciliation. |
| Orders | Active orders with unique IDs and confirmed reservations in the same units. |
| Listings | Optional venue, trading session and mark with its quotation unit. A mark offers no guarantee of execution. |
| Executions | Fills carry execution and order IDs, signed units and currency-bearing cash consideration. A later mark cannot change a fill. |
| Capabilities | Copy the capability groups advertised for the bound connector session. |

A T-Invest adapter can pass its normalized account reference, portfolio
positions, quotations and money directly. A crypto exchange can use a
market pair and an asset denomination without a FIGI or a three-letter
currency code. Use immutable, exact values in both cases. The adapter
resolves aliases to a stable, namespaced primary ID. Within an account,
enrichment joins by provider and primary ID. Missing or ambiguous listings
leave `listing=None` and preserve the original holding.

Each `Observation` retains its account, source, UTC timestamp and optional
revision. Provider-specific text pairs remain under `extensions`. Only
normalized fields participate in calculations. The snapshot keeps the
original reads so every derived balance has auditable inputs.
An empty tuple means the read completed with zero records. Use `None`
for unavailable custody or order data.

## Reconcile a changing account

A revision identifies a **shared logical account state** established by
the provider or a connector consistency check. Leave it absent when the
source cannot establish one. Never synthesize it from timestamps, a batch
ID or independent request counters. Listings and historical fills keep
their own observation times and do not establish inventory availability.

For example, a portfolio shows five lots of ten units each. Custody and
an open order both show twenty units reserved. The same reservation
counts once, leaving thirty units. If the order fills between reads, a
portfolio from revision A and reservations from B yield `Conflict.MIXED`
and an unknown balance. A coherent refresh gives thirty units held and
none reserved. See the [offline replay](../tests/test_market.py).

Version 1 derives unreserved units only for fully reconciled nonnegative
inventory. A missing read, uncertain revision, unmatched or duplicate
holding, inconsistent order evidence or inexact arithmetic suppresses
this figure for the entire snapshot. Original holdings remain available,
including shorts. Mixed accounts and environments raise an error.
Unreserved units alone never authorize trading.
