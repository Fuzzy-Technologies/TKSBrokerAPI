# ADR 0009 · Price dated bond payments at settlement

**Proposed** · [Bond pricing correction](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/383) · [Trade economics](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/370)

## Context

The 1.6 estimate annualized remaining coupons less accrued interest against the clean price. It returned zero on a zero-coupon bond bought above or below par. It also changed during the settlement day because it truncated a timestamp difference. See the [reproduction](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/383#issuecomment-7715733231).

## Decision

Use one settlement date and one currency per valuation. Keep quotes in percent of outstanding principal until `CleanBondValue` converts them to money per security. Measure the discount as `discount_to_par_pct = 100 × (par − clean_price) / par`. Add accrued interest for dirty cash. An acquisition fee changes the outlay but stays outside gross yield. Follow the [monetary contract](0004-monetary-values.md).

For a fixed bullet bond, discount each entitled coupon and the single principal repayment on their own dates. Solve `dirty_price = Σ cash_i / (1 + y)^(days_i / day_basis)` for the effective annual decimal rate `y > −1`. Reprice the inputs before displaying `100 × y`. A coupon and principal can share a date. Count actual calendar days with an explicit basis, default 365.

The [MOEX methodology effective 22 June 2026](https://www.moex.com/ru/documents/6908) defines current yield in [§3.1, formula (16)](https://www.moex.com/files/4pmhxzvda2tkqs08jcb19jmedh#page=8) and [§3.5, calculator formula (26)](https://www.moex.com/files/4pmhxzvda2tkqs08jcb19jmedh#page=11). Divide the next coupon by the clean price on the same basis and express the result in percent. It has no annualization factor. Keep the contractual annual rate and the ratio of supplied annual coupon cash to the clean price separate.

## Consequences

The connector supplies evidence. The offline calculation returns values, status and reasons. [Views](0003-snapshot-views.md) reuse these results. Unknown maturity, incomplete entitlement or an unresolved redemption scenario can leave yield unavailable even when the price is known. An empty calendar cannot establish zero-coupon terms. Defer changing principal and scenario forecasts to [cash-flow analytics](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/376).

The stricter contract reduces coverage where terms are incomplete. Keep the two legacy estimates behind an explicit [compatibility option](../migration.md#bond-yields) under the [public API policy](0007-public-contracts.md). The [dated OFZ examples](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/370#issuecomment-7715586199) are reproducible offline controls. Exchange calculator evidence is tracked separately in the pricing issue.
