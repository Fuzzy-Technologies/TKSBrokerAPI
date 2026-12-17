# TKSBrokerAPI 2.x design brief

**Target architecture** · [Architecture](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/168) · [2.0 scope](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/milestone/7)

A strategy should be able to ask what it owns, what it can trade and what happened to an order without parsing a broker response or a report. Version 2.0 ships one production connector, T-Invest. A deterministic test connector with different identifiers and fewer capabilities must run the same workflow. Additional brokers implement the same contract.

![Sandbox, trading and market data share one connector interface. Reports use a snapshot.](media/TKSBrokerAPI-architecture.svg)

The diagram shows request flow. A broker implements the interface without becoming a dependency of the core. Sandbox account management is separate from trading. Once a session selects its environment, the same trading and portfolio operations use that session. An unsupported operation never falls back to a live account.

## Public surface

- Keep [TKSBrokerAPI.py](../tksbrokerapi/TKSBrokerAPI.py) as the Python entry point. Preserve `TinkoffBrokerServer`, subclassing, familiar method names and all existing CLI operations and aliases. New broker clients can add typed provider-specific methods.
- Require the [T-Invest facade](adr/0008-broker-facade.md) for 2.0. A strategy opens one session and calls `ReadPortfolio()` without assembling a connector. Re-export `TInvest` from the entry point and keep its implementation in a separate module.
- Keep the callable implementations and import path in [TradeRoutines.py](../tksbrokerapi/TradeRoutines.py). Preserve formulas, defaults, fuzzy labels and the FuzzyRoutines integration. See [target probabilities](adr/0002-target-probability.md).
- Maintain every shipped [example](examples), including both Hampel notebooks, throughout migration. Record intentional signature, return value, default and file changes with a runnable replacement. Private and third-party robots may require migration.

### Before binding an account

In 2.0 the [discovery step](adr/0011-account-discovery.md) fixes the provider and environment before resolving a native ID. The adapter supplies a complete token-scoped directory. A provider-neutral resolver validates the explicit or configured ID, or selects the sole accessible open account with a notice. Only successful selection can bind an immutable account session. Ambiguous, unavailable and unverified results stop account reads. Neither Python nor one-shot reports prompt for input.

In 2.3 the [command registry](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/319) can surface the same typed result. The [shell](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/320) and [workspace](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/324) own interactive choice and context changes. Selection never upgrades access.

## Dependencies

The entry points assemble the client. A command and its Python equivalent call the same application service. Services depend on domain values and small capability interfaces. Adapters implement these interfaces. Domain code imports no broker SDK, network client, logger setup, chart engine or renderer.

| Boundary       | Responsibility                                                                    |
| -------------- | --------------------------------------------------------------------------------- |
| Broker facade  | Offer familiar Python methods and assemble a provider-specific client session.      |
| Client session | Bind provider, environment, account and endpoint. Own the transport and caches.     |
| Connector      | Resolve identifiers, map payloads and declare capabilities for the selected mode.   |
| Domain         | Carry instruments, quantities, money, timestamps, order states and source identity. |
| Services       | Coordinate reads, trading, reconciliation, enrichment and analytics.              |
| Presentation   | Select fields from a snapshot. Format, serialize or export only when requested.    |

Only the [connector](adr/0001-connectors.md) understands T-Invest wire formats. New brokers supply adapters without branching on broker names in the core. Keep strategy thresholds, signal selection and portfolio allocation in the caller.

Run `python -m pytest -q --disable-socket tests/test_architecture.py` to check static imports in the package under test. Domain modules use standard Python values and other domain modules. The client, connector contract, execution, ledger and projections can share provider-neutral helpers. Include each new helper in the check before importing it into the core. In `overview.py`, only `ReadOverview` and the command adapter load serialization, and only the command adapter loads renderers.

Keep network clients, servers and logging setup in adapters or application entry points. The check rejects standard network modules, direct stream factories such as `asyncio.open_connection` and logging setup such as `logging.basicConfig`. URL parsing, locks and logger types remain available. The check resolves relative imports and direct module aliases. It does not evaluate dynamic imports or follow assignments at runtime.

## First vertical slice

1. Read positions, orders, money and quotes into a timestamped account snapshot. Preserve every reported holding and reservation even when the instrument catalog lacks a match. Mark missing metadata explicitly. Never infer permission to trade from a balance. Cache by provider, mode and account where applicable.
2. Normalize quantities once. Retain currency, quotation scale, lot size and raw identifiers. Use exact arithmetic for money and explicit tick rounding at the provider boundary. Keep analytical arrays separate.
3. Build `Overview` from independent positions, orders, totals, analytics and calendar projections. Distinguish zero, unavailable and unsupported values. An absent optional price must never become an executable price.
4. Return data to Python and render the same totals in the CLI. Formatting an existing snapshot performs no network calls. Support explicit Markdown, HTML, JSON, CSV, XLSX and chart outputs where applicable. Keep an explicit refresh-to-file mode for existing consumers.

Print reports and diagnostics to separate console streams by default. Make file logging independent of exports, optional and rotatable. Bound buffered writes, flush on shutdown, redact credentials and avoid global stream changes on import. An embedded client must be able to silence diagnostics.

## Migration order

Start with the 1.6.287 public API, commands, examples and units. Establish the Python 3.14 and 3.15 runtime first. Migrate read workflows and reports before execution. Verify the same behavior on both connectors, then exercise supported operations in the sandbox. Preserve the existing analytical results unless a separate decision changes the model.

See [migration criteria](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/168) and [execution safeguards](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177).
