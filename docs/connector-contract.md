# Connector contract v1

The [contract](../tksbrokerapi/connectors/contract.py) exposes a synchronous
session for a single provider, environment, account and endpoint. Check
`session.contract_version` before using it. New operations can extend v1.
Changes to the meaning of an existing operation require a new version.

## Read holdings offline

Run this example from the checkout with `python -m doctest docs/connector-contract.md`.
It needs no account, token or network connection.

```pycon
>>> from datetime import UTC, datetime
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import (
...     AccountRef, ConnectorSession, Environment, InstrumentKind, InstrumentRef,
...     LIST_ACCOUNTS, NativeIdentifier, PortfolioPosition, PortfolioSnapshot,
...     READ_PORTFOLIO, SessionConfig, UnsupportedOperation,
... )
>>> account = AccountRef("memory", Environment.SANDBOX, "demo")
>>> config = SessionConfig(account, "memory://portfolio")
>>> instrument = InstrumentRef("memory", NativeIdentifier("symbol", "DEMO"))
>>> holding = PortfolioPosition(instrument, InstrumentKind.SHARE, Decimal("20.25"))
>>> observed = PortfolioSnapshot(account, datetime(2026, 1, 1, tzinfo=UTC), (holding,))
>>> reader = READ_PORTFOLIO.Bind(lambda _: observed)
>>> with ConnectorSession(config, (reader,)) as session:
...     print(session.contract_version, [group.value for group in session.Capabilities()])
...     print(session.Supports(READ_PORTFOLIO), session.Supports(LIST_ACCOUNTS))
...     position, = session.Invoke(READ_PORTFOLIO, None).positions
...     print(position.quantity, position.lots)
...     try:
...         session.Invoke(LIST_ACCOUNTS, None)
...     except UnsupportedOperation as error:
...         print(error.provider, error.environment, error.operation)
1 ['portfolio']
True False
20.25 None
memory sandbox list_accounts

```

Quantities count signed instrument units. Lots are separate and optional.
The observation time is UTC. A holding alone cannot determine availability
for trading. An empty positions tuple is a successful observation.

## Bind an adapter

- Construct the session with typed `Operation[Request, Response]` bindings.
  Import the shared key. Reusing its display name creates a different operation.
  Discovery lists groups in declaration order. Use `Supports` for the individual
  operation. An unsupported request fails locally before dispatch.
- The [T-Invest adapter](../tksbrokerapi/connectors/tinvest/portfolio.py)
  binds only `READ_PORTFOLIO`. Pass `OpenTInvestPortfolio(config, transport_factory)`
  a factory that resolves credentials outside the core and uses the configured
  REST base URL. The adapter selects one live or sandbox route. Transport
  failures propagate without switching environments. Sandbox account
  management requires a sandbox session.
- For official T-Invest hosts the adapter checks the environment, HTTPS,
  default port and REST base path before opening the transport. A custom
  endpoint is an explicit trust decision by the caller. Verify its ownership,
  TLS policy and upstream environment before supplying credentials. Reserve
  cleartext test doubles for isolated fixtures with synthetic data.
- A T-Invest UID takes priority over FIGI. Additional IDs retain their native
  namespaces. New instrument classes map to `UNKNOWN` and preserve the source
  class. The [shared workflow tests](../tests/test_connector_contract.py)
  cover both T-Invest routes and a provider using only local symbols.
- Use one session per synchronous owner. Context exit or `Close()` releases
  the transport once. Discovery remains local after closure. Further calls fail.
