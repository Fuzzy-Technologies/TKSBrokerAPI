# ADR 0008 · Open a T-Invest session and read a portfolio through a public facade

**Accepted** · [Owner decision in #200](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/200#issuecomment-7713175325) · [Architecture](../architecture.md) · [Connector boundary](0001-connectors.md)

## Context

Reading a portfolio through the [low-level client](../client-lifecycle.md) requires a session factory, transport configuration and an operation key. Requiring every trading robot to assemble these parts makes a routine read depend on connector internals.

## Decision

TKSBrokerAPI 2.0 requires a working T-Invest facade. This example defines the minimum public API for release acceptance. Verify it against the release candidate.

```python
from tksbrokerapi.TKSBrokerAPI import TInvest

with TInvest(token=token, accountId=account, sandbox=True) as trader:
    portfolio = trader.ReadPortfolio()
```

Re-export the class from `TKSBrokerAPI.py`. Implement it in a separate broker module using composition over the provider-neutral `BrokerClient`. The facade binds authentication, session configuration and transport to one account and environment. It dispatches the [portfolio operation](../connector-contract.md) internally and returns the normalized snapshot. Shared services retain financial calculations and execution safeguards.

Construction performs no network or file I/O. Entering the context opens the session. Exiting releases it even on failure. Reject unsupported operations locally and never switch environments. Keep `BrokerClient` available for custom integrations and preserve `TinkoffBrokerServer`, subclassing and existing examples during migration.

## Consequences

Each broker adds a small adapter to maintain. Reuse familiar method names and semantics for shared operations. Keep provider extensions on their own facade. Add `SearchByTicker()`, `GetOrderBook()` and `Overview()` as their capabilities become available. The [Overview work](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/257) retains its own acceptance criteria.

Verify the example offline with a recording transport behind the public API. Compare Python and equivalent CLI results against the same independent fixture. Check resource cleanup, zero dispatch for an unsupported operation and compatibility with existing robots' documented extension points.
