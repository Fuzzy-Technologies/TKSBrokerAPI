# TKSBrokerAPI 2.x design brief

**Target architecture** · [Architecture](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/168) · [2.0 scope](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/milestone/7)

A strategy should be able to ask what it owns, what it can trade and what happened to an order without parsing a broker response or a report. Version 2.0 ships one production connector, T-Invest. A deterministic test connector with different identifiers and fewer capabilities must run the same workflow. Additional brokers implement the same contract.

![Sandbox, trading and market data share one connector interface. Reports use a snapshot.](media/TKSBrokerAPI-architecture.svg)

The diagram shows request flow. A broker implements the interface without becoming a dependency of the core. Sandbox account management is separate from trading. Once a session selects its environment, the same trading and portfolio operations use that session. An unsupported operation never falls back to a live account.

## Public surface

- Keep [TKSBrokerAPI.py](../tksbrokerapi/TKSBrokerAPI.py) as the Python entry point. Preserve `TinkoffBrokerServer`, subclassing, familiar method names and all existing CLI operations and aliases. New broker clients can add typed provider-specific methods.
- Keep the callable implementations and import path in [TradeRoutines.py](../tksbrokerapi/TradeRoutines.py). Preserve formulas, defaults, fuzzy labels and the FuzzyRoutines integration. See [target probabilities](adr/0002-target-probability.md).
- Maintain every shipped [example](examples), including both Hampel notebooks, throughout migration. Record intentional signature, return value, default and file changes with a runnable replacement. Private and third-party robots may require migration.

## Dependencies

The entry points assemble the client. A command and its Python equivalent call the same application service. Services depend on domain values and small capability interfaces. Adapters implement these interfaces. Domain code imports no broker SDK, network client, logger setup, chart engine or renderer.

| Boundary       | Responsibility                                                                    |
| -------------- | --------------------------------------------------------------------------------- |
| Client session | Bind provider, environment, account and endpoint. Own the transport and caches.     |
| Connector      | Resolve identifiers, map payloads and declare capabilities for the selected mode.   |
| Domain         | Carry instruments, quantities, money, timestamps, order states and source identity. |
| Services       | Coordinate reads, trading, reconciliation, enrichment and analytics.              |
| Presentation   | Select fields from a snapshot. Format, serialize or export only when requested.    |

Only the [connector](adr/0001-connectors.md) understands T-Invest wire formats. New brokers supply adapters without branching on broker names in the core. Keep strategy thresholds, signal selection and portfolio allocation in the caller.

## First vertical slice

1. Read positions, orders, money and quotes into a timestamped account snapshot. Preserve every reported holding and reservation even when the instrument catalog lacks a match. Mark missing metadata explicitly. Never infer permission to trade from a balance. Cache by provider, mode and account where applicable.
2. Normalize quantities once. Retain currency, quotation scale, lot size and raw identifiers. Use exact arithmetic for money and explicit tick rounding at the provider boundary. Keep analytical arrays separate.
3. Build `Overview` from independent positions, orders, totals, analytics and calendar projections. Distinguish zero, unavailable and unsupported values. An absent optional price must never become an executable price.
4. Return data to Python and render the same totals in the CLI. Formatting an existing snapshot performs no network calls. Support explicit Markdown, HTML, JSON, CSV, XLSX and chart outputs where applicable. Keep an explicit refresh-to-file mode for existing consumers.

Print reports and diagnostics to separate console streams by default. Make file logging independent of exports, optional and rotatable. Bound buffered writes, flush on shutdown, redact credentials and avoid global stream changes on import. An embedded client must be able to silence diagnostics.

## Documentation

Open the Python API reference with the shared diagram above. Show it in the user guide with a short explanation and a link to the matching API reference. Reuse the same asset in both languages and supply localized descriptions. Generate signatures from the Python source and keep user guides in Markdown.

Link English release notes to the root `CHANGELOG.md` and the Russian edition to `docs/ru/CHANGELOG.md`. The [milestones](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/milestones) own release sequencing.

## Migration and acceptance

| Step | Evidence required before moving on |
| ---- | ---------------------------------- |
| 1. Delivery and baseline | Ordinary pushes cannot publish. Preserve the sandbox heartbeat. Inventory the 1.6.287 API, CLI, examples, units and side effects before moving code. |
| 2. Runtime | Install the wheel with Python `>=3.14`. Test 3.14 and 3.15 with PriceGenerator charts and FuzzyRoutines. Keep 1.6 support separate. |
| 3. Read workflows | Run search, info, depth, overview, deals and bond calendars against recorded fixtures and both connectors. Compare Python, CLI and explicit exports. |
| 4. Trading | Prove identity, reservations, partial fills and recovery offline, then repeat applicable cases in an isolated sandbox. Reconcile all test orders. |
| 5. Release candidate | Run every shipped example with controlled inputs. Check both languages, migration notes, clean wheel installs and Docker CLI. Test the exact artifacts proposed for release. |

Target 70–80% coverage with focused type, positive and negative cases. Benchmark hot paths separately. A coverage number cannot waive a failed trading case. Each feature carries its acceptance checklist, copyable commands, expected observations and a short result linked to the tested revision in GitHub.

Analytical changes require a separate decision and a comparison with the preserved baseline.

## Decisions before enabling writes

- Decide when the next instrument must see a fresh buying-power snapshot after a fill.
- Agree the operator recovery policy for partially protected positions. Until then, surface the exposed quantity and stop that workflow for reconciliation. Never infer permission to flatten or resubmit.
