# Reference examples

`PortfolioReport2x.py` is the entry point for the packaged provider-neutral 2.x
reference workflow in `tksbrokerapi.examples.portfolio_report`. It opens one
explicitly supplied connector session, reads one normalized portfolio,
closes the session, projects requested native identities and renders the result
through the standard output registry. Run it directly for an offline in-memory
demonstration:

```bash
python docs/examples/PortfolioReport2x.py
```

Requests use exact `namespace:value` identities split at the first colon.
Namespace and value are compared structurally, so a colon inside the value
cannot collide with a colon inside the namespace. Spaces are provider-owned
identity data and are neither trimmed nor normalized. Invalid, unavailable and
ambiguous items remain separate rows and never fall back to another identifier.
The example performs no order or account operation and reads no credentials.

`DepthReport2x.py` reads one normalized share order book, closes the connector
session and explains how much of a requested size the visible levels cover:

```bash
python docs/examples/DepthReport2x.py
```

The report keeps insufficient, stale, future, empty and otherwise unusable
market evidence distinct. Cash and price fields remain unavailable when the
book cannot support them. The example never submits an order, interprets
visible lots as a fill or accesses credentials.

The legacy strategy, anomaly-filtering and notebook examples remain covered
during migration. Their 2.x counterparts, including the controlled bond
portfolio, stay in issue #259. The bond workflow additionally waits for #374
and #380; these initial slices do not emulate those unfinished contracts.
