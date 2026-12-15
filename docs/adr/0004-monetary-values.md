# ADR 0004 · Preserve monetary units through conversion and export

**Proposed** · [Money and quotation contract](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/179)

## Context

A small positive price expressed in scientific notation can turn into zero during string splitting. A bond quotation in percent of nominal and a cash amount can share the same number while describing different quantities.

## Decision

Represent monetary amounts as finite decimals with currency. Give each quotation an explicit unit and each FX rate a direction. Decode provider units and billionths in the connector. Require an explicit rounding policy for a tick adjustment, then validate the final value before sending it. Keep exact values through export and apply display rounding only to a presentation copy.

## Consequences

Adapters reject binary floats, incompatible units and unrepresentable wire amounts. Analytical arrays can retain their numerical representation. A strategy converting a signal to an order must choose a tradable price. Test both the [codec](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/282) and [outgoing order path](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/184).
