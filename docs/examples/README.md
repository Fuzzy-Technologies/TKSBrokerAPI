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

Requests use exact `namespace:value` identities. Invalid, unavailable and
ambiguous items remain separate rows and never fall back to another identifier.
The example performs no order or account operation and reads no credentials.

The legacy strategy, anomaly-filtering and notebook examples remain covered
during migration. Their 2.x counterparts, including the controlled bond
portfolio, stay in issue #259. The bond workflow additionally waits for #374
and #380; this initial slice does not emulate those unfinished contracts.
