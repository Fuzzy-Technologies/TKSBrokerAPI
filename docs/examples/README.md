# Offline portfolio and market depth examples

[Русский](../ru/reference-examples.md) · [User guide](../guide.md)

Install the matching 2.x candidate and run these two examples from the root of
its source checkout. Both use in-memory fixtures. They require no credentials
and send no orders. Other scripts in this directory can trade.

## Read a portfolio

[PortfolioReport2x.py](PortfolioReport2x.py) is the entry point for the packaged provider-neutral 2.x
reference workflow in `tksbrokerapi.examples.portfolio_report`. It opens one
explicitly supplied connector session, reads one normalized portfolio,
closes the session, projects requested native identities and renders the result
through the standard output registry. Run it directly for an offline in-memory
demonstration.

```bash
python docs/examples/PortfolioReport2x.py
```

The first row shows 12.5 units (1.25 lots) of `ticker:DEMO`. The second
reports `ticker:MISSING` as `unavailable`. A missing symbol does not
discard the first holding.

Requests use `NativeIdentifier(namespace, value)` as their structural form.
An exact `namespace:value` string split at the first colon is available as a
convenience when the namespace itself has no colon. Namespace and value remain
separate report fields, so colons and provider-owned spaces are neither
normalized nor made ambiguous. Invalid, unavailable and ambiguous items remain
separate rows and never fall back to another identifier. The example performs
no order or account operation and reads no credentials. The `requested` field
is diagnostic text. Use `requested_namespace`, `requested_value`,
`primary_namespace` and `primary_value` to identify a position.

## Check market depth

[DepthReport2x.py](DepthReport2x.py) reads one normalized share order book, closes the connector
session and explains how much of a requested size the visible levels cover.

```bash
python docs/examples/DepthReport2x.py
```

The book covers three of four requested lots. At ten shares per lot, two
lots at 100 RUB and one at 99 RUB give **2,990.00 RUB** before fees.
`insufficient_depth` leaves one lot unpriced. No execution is implied.

The exact `gross_cash`, `spread_impact` and `depth_slippage` fields feed
calculations. Only the final amounts in `rounded.values` use the currency
rule in `rounded.rule`. An unknown minor unit leaves these display fields
empty. The weighted and reference prices keep their original precision.

The report keeps insufficient, stale, future, empty and otherwise unusable
market evidence distinct. Cash and price fields remain unavailable when the
book cannot support them. The example never submits an order, interprets
visible lots as a fill or accesses credentials. Its instrument namespace and
value also remain separate report fields.

For a separate exit estimate, see the [portfolio replay](../migration.md#export-the-same-observation).
