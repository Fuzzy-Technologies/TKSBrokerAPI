# ADR 0016 · Separate broker account facts from analytics and risk decisions

**Accepted** · 2026-12-19 · Agreed with Tim, project owner · [Trading #177](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177) · [Connectors #247](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/247)

## Context

A closed futures position can leave a payment outstanding. In the [BRF7 sandbox run](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/177#issuecomment-7863565328), posted fees reduced cash immediately while the account still reported pending variation margin. The [fill receipt](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/558#issuecomment-7863559476) also mixed points and money. Treating every amount as cash misstates buying power.

## Decision

**The broker is the source of truth for account state. The platform provides independent analytics and risk control.**

- Validate identity, scope, units, freshness, coverage and consistency before using broker evidence. Preserve reported balances, positions, reservations, fills, booked charges, settlement postings and trading permissions. Keep discrepancies visible. Estimates never overwrite facts.
- Each connector translates provider and environment conventions into typed quantities, prices, money, executions and settlement events. It owns quote units, lot and tick rules, accrued interest, fee and tax semantics, calendars, trading dates and the treatment of pending obligations in buying power. Retain source values, timestamps and mapping versions for replay. Keep provider exceptions out of shared validation and isolate sandbox from production.
- The core calculates economic P&L, expected costs, yields, risk and safe order size independently. Apply [ADR 0015](0015-currency-rounding.md). Compare exact amounts, aggregate before final currency rounding and preserve postings as booked.
- Separate posted cash, reservations, collateral, pending settlement and economic P&L. Futures notionals are trade evidence. Count actual cash postings once. Preserve account-level obligations after the last position closes. Never allocate an aggregate to individual instruments without evidence.
- Cap orders by both verified broker availability and platform risk limits. Reserve only the portion of a pending loss that the broker has yet to deduct from available funds. Withhold anticipated gains until availability is confirmed. Never count collateral twice. Unknown coverage blocks dependent increases in exposure.

## Reconciliation

Report status, reason, scope, evidence time and affected actions consistently across Python, CLI, reports, terminals and robots. Reassess after fills, postings and fresh observations.

| Status | Evidence and action |
| --- | --- |
| `RECONCILED` | Required facts agree. Apply normal permissions and risk checks. |
| `PENDING_SETTLEMENT` | Verified pending events explain the full difference. Allow only actions within independently established limits. |
| `INCOMPLETE` | Required facts are absent, stale or ambiguous. Withhold dependent decisions. |
| `CONFLICT` | Evidence contradicts itself or leaves an unexplained difference despite complete coverage. Block affected trading and reconcile explicitly. |

Track each obligation until a matching posting replaces it. Use the trading calendar to schedule checks. A clock alone cannot prove settlement. Preserve independent restrictions on unresolved orders. A status never authorizes a retry, liquidation or automatic resume.

## Consequences

The extra evidence can delay a trade. It prevents double spending and lets unrelated operations continue safely. For 2.0, constrain the T-Invest correction and settlement checks to the observed scope under #177. For 2.2, qualify each declared capability against [ADR 0001](0001-connectors.md) across providers. Approval of this decision is separate from implementation acceptance.
