# ADR 0015 · Round monetary results by currency and reconcile NAV independently

**Accepted** · 2026-12-18 · Tim, project owner · [Financial precision #203](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/203) · [Portfolio views #258](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/258)

## Context

A fully valued portfolio can differ from the broker's net asset value (NAV). The [first two observations](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/257#issuecomment-7835851911) and [follow-up](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/203#issuecomment-7851419774) isolated the difference to currency valuation. The broker's rounding stage remains unknown.

## Decision

1. **Currency.** For every provider and instrument, derive the result currency's minor unit from versioned [ISO 4217](https://www.iso.org/standard/64758.html) data or an explicit settlement rule. Use the reporting currency for NAV. If the unit is unknown, retain exact values and flag the missing rule. Never assume two decimals.
2. **Calculate, aggregate, then round once.** Preserve raw inputs. Use exact decimal components and unrounded subtotals for every calculation. Round the final monetary result to the minor unit of its currency. Never feed display values back into calculations. Sum broker postings exactly as booked. Apply mandatory settlement, fee and tax rules at their prescribed stage. Keep price ticks, FX rates, quantities, percentages and per-unit accruals at source precision.
3. **Reconciliation.** Completeness depends only on valid coverage of required positions, quantities, marks, accruals and FX inputs. Keep both exact totals and the signed difference `Δ = broker NAV − sum of valued holdings`. Compare before rounding. Missing evidence, inconsistent scope or an unknown unit makes reconciliation unverifiable. Otherwise classify zero as exact, `0 < |Δ| < unit` as below one minor unit and `|Δ| ≥ unit` as a mismatch. Preserve independent component checks.

## Consequences

The three observed differences (−0.003640, −0.005740 and +0.001432 RUB) are below 0.01 RUB. Explaining them is follow-up work and **does not block 2.0**. Keep the difference visible even when both displayed totals match. Never adjust holdings to force agreement or apply this allowance to posted cash, fills, fees, reservations or order validation.

This extends [ADR 0003](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/090655f807192d6d6dd2e95b8177a378c6184c39/docs/adr/0003-snapshot-views.md) and [ADR 0004](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/090655f807192d6d6dd2e95b8177a378c6184c39/docs/adr/0004-monetary-values.md). Python, CLI, reports and exports share one policy. Keep exact machine-readable values alongside rounded results. Record the rule and version for replay.

**Implementation recommendation** · Where no specific rounding rule applies, use decimal `ROUND_HALF_EVEN` as the shared default.

## Regression coverage

Add regression tests in every financial module that calculates, aggregates or presents monetary amounts. Exercise the module's public result with the shared example and equivalent domain inputs. Verify that changing row order, grouping, pagination or output format preserves the exact aggregate. Cover posted amounts separately.

Tim's example in RUB uses `ROUND_HALF_EVEN`. The exact sum is `0.123 + 0.234 + 0.345 = 0.702`, which rounds to **0.70**. Rounding each row first gives `0.12 + 0.23 + 0.34 = 0.69` and loses one kopeck. Adding `0.004` to the original subtotal must yield `0.706`, displayed as **0.71**. Three separately posted fees of `0.01` total **0.03**.

**Acceptance examples** · For RUB, EUR and USD test zero, ±0.009999, ±0.010000 and ±0.010001. The boundary itself is a mismatch. Include currencies with zero and three minor-unit digits and a missing currency rule. As a price precision control, 300,000 units × 0.00326 RUB must yield 978.00 RUB. Rounding the unit quotation first would lose the entire position.
