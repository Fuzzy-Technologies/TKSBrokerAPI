# ADR 0001 · One trading workflow across providers

**Proposed** · [Design brief](../architecture.md) · [Connector contract](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/169)

## Context

A broker may omit data in its sandbox or expose operations unavailable elsewhere. A second implementation of every sandbox method would duplicate trading logic. A single interface requiring every broker operation would hide unsupported cases.

## Decision

Use small interfaces for instruments, market data, accounts and execution. A concrete client binds a session to a provider and environment. T-Invest keeps `sandbox=True` and `--sandbox`, with configurable endpoints. A request never falls back to another environment. Sandbox account creation, funding and closure are available only in the sandbox.

Resolve an immutable instrument and account for each operation. Reject inconsistent identifiers before submission. Distinguish unsupported capabilities, empty books, network failures and stale responses. Give CLI users a short English explanation and Python clients a structured outcome.

## Consequences

- Exercise the same workflow with a test broker that has no FIGI and lacks one capability. Check that the unsupported call makes no network request.
- Treat holdings and reservations as quantities with explicit units. Reconcile overlapping order and balance evidence once. If availability is uncertain, block submission.
- With five lots held and two reserved, a position-only close sends three. A repeat sends zero while the remaining two are reserved. A separate cancel-and-close operation confirms cancellation and refreshes the position before recalculating. Repeat with a lot size above one.
- Record requested, filled, protected and unresolved amounts separately. If one of three lots fills, protection can cover only the confirmed fill. A rejected stop or a lost response must remain visible. Reconcile by request identity before any retry.
