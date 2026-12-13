# ADR 0003 · Derive reports from one account snapshot

**Proposed** · [Market model and presentation](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/258)

## Context

A fill between reads can pair an old holding with a new reservation. A missing catalogue record can remove a currency from a breakdown even when the headline value remains correct. Rendering a second view must preserve the first result.

## Decision

Let connectors normalize observations with scoped identities, units and provenance. Reconcile holdings, reservations and orders before deriving unreserved units. A shared timestamp alone cannot establish consistency. Keep unresolved holdings and mark missing attributes explicitly.

Services build structured projections against the same snapshot and independent account total. Python, CLI and export adapters consume those projections without requests or changes to domain values.

## Consequences

Consumers can compare each bucket with its original constituents. A missing mark can leave a breakdown incomplete. An inventory conflict can require a refresh before execution. See [offsetting errors](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/283), [market observations](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/293) and [overview composition](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/306).
