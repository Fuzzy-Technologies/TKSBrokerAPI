# ADR 0014 · Evaluate OANDA Practice as the second portfolio connector

**Proposed** · [Provider selection #229](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/229) · [Provider ecosystem #247](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/247)

## Context

The [connector contract](../connector-contract.md) needs a second real provider.
Compare documented markets, sandbox isolation and authentication. Judge API and
documentation quality by how readily the response establishes account identity
and exact holdings. Estimate adapter effort from the reads and mapping rules
after account selection. Prefer a different position model from T-Invest.
Provider documentation reviewed on 2026-12-15.

| Candidate and markets | Test environment and authentication | Portfolio evidence and adapter effort |
| --- | --- | --- |
| OANDA REST v20 · [currencies, CFDs, metals][types] | [Practice][practice] host and personal bearer token | One [account read][account] returns ID and positions. Typed [side definitions][sides] require two signed quantities per instrument. |
| Alpaca [Trading API][alpaca] · stocks and crypto | [Paper][paper] host with separate key ID and secret | The [open positions][holdings] route has no account parameter. Verify the [account][identity] separately with the same credentials. |
| Tradier Brokerage · US stocks, ETFs and options | [Sandbox][tradier] bearer token, delayed data | One [account-scoped read][positions] documents symbol and quantity. Distinguish shares from contracts. Tradier requires partner status and OAuth for distributed apps. |

## Decision

Propose **OANDA REST v20 Practice** for [#230](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/230),
pending owner approval. It tests native names without FIGI, opposing exposures
and account verification in one response. The trade-off is a broader private
payload that includes orders and trades. Discard these fields. [Access][access]
depends on the v20 account and division. No regional eligibility, credentials
or provider availability have been verified.

## Consequences

- Exercise only the shared `READ_PORTFOLIO` key with a recording transport
  for `GET /v3/accounts/{accountID}`. Start with a synthetic, independently
  [selected account](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/422).
  Require the OANDA provider, sandbox environment and exact Practice origin
  `https://api-fxpractice.oanda.com` before resolving credentials. Reject
  redirects and mismatched `account.id`. Propagate timeouts without fallback.
- Preserve the native instrument name. Use `UNKNOWN` without class evidence,
  `lots=None` and UTC receipt time. Decode finite decimal strings exactly.
  Require long units ≥ 0 and short units ≤ 0. Reject simultaneous nonzero
  sides until the contract can preserve both. Never net them silently.
- The [account example][account] includes flat rows with `openPositionCount=0`.
  Exclude validated zero pairs and reconcile the remaining count with
  [openPositionCount][counts]. Reject missing sides, duplicate instruments,
  count mismatches and malformed rows as a whole. Test an empty snapshot,
  fractional long and short holdings and a hedged pair with zero net exposure.
- Extend the [common tests](../../tests/test_connector_contract.py) with
  fixture-specific expectations for route, class and units. Keep local discovery,
  zero dispatch for unavailable operations, single cleanup and post-close rejection.
  Require sanitized [portfolio-v1](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/2e99459b7cc526497d847a07bdf33c352a2851d4/docs/provider-scorecard.md) evidence with
  `missing_required=[]` and every [row](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/2e99459b7cc526497d847a07bdf33c352a2851d4/tests/contracts/scorecard.py),
  including `costs`. Only `portfolio` can qualify. Mark `execution`, `extensions`
  and `sandbox` management `unsupported` by design. Mark other gaps `not_implemented`.

The proposed connector excludes account creation, funding and closure.
[Lifecycle #231](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/231)
and [opt-in checks #232](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/232)
remain separate. This proposal establishes no connector qualification.

[types]: https://developer.oanda.com/rest-live-v20/primitives-df/
[practice]: https://developer.oanda.com/rest-live-v20/development-guide/
[account]: https://developer.oanda.com/rest-live-v20/account-ep/
[sides]: https://developer.oanda.com/rest-live-v20/position-df/
[access]: https://developer.oanda.com/rest-live-v20/introduction/
[counts]: https://developer.oanda.com/rest-live-v20/account-df/
[alpaca]: https://docs.alpaca.markets/us/docs/trading-api
[paper]: https://docs.alpaca.markets/us/docs/paper-trading
[holdings]: https://docs.alpaca.markets/us/reference/getallopenpositions
[identity]: https://docs.alpaca.markets/us/reference/getaccount-1
[tradier]: https://docs.tradier.com/brokerage-api/overview
[positions]: https://docs.tradier.com/reference/brokerage-api-accounts-get-account-positions
