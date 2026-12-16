# ADR 0010 · Withhold fuzzy risk scores when critical evidence is unreliable

**Accepted** · [Owner decision in #394](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/394#issuecomment-7727323669) · [Missing-evidence controls](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/391) · [Public integration](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/398)

## Context

A numerical risk value is easy for a robot, report or export consumer to treat as comparable even when a critical observation is absent, stale or contradictory. Reweighting the remaining factors can produce a useful research diagnostic, but it does not restore the missing financial fact. A confirmed unresolved default is stronger evidence than any compensating factor or operator preference.

The model, transformations, critical-field register, thresholds, weights and production adoption remain under research in [#386](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/386). This decision defines the public safety boundary independently of those choices.

## Decision

Public fuzzy risk evaluation uses `Strict` by default. Its result distinguishes status, the public score, comparability, observed coverage, affected fields, bounds and warnings. Apply this contract consistently to the SDK, offline entry point, reports, exports and serialized replay.

| Evidence at the assessment time | Status | Public score | Comparable |
| --- | --- | ---: | --- |
| Complete and verified | `OK` | Numeric | Profile-dependent |
| Only non-critical gaps, with sufficient support | `PARTIAL` | Estimate with bounds | Profile-dependent |
| Missing critical evidence | `INSUFFICIENT_DATA` | `None` | No |
| Stale or conflicting critical evidence | `UNVERIFIED` | `None` | No |
| Confirmed unresolved default | `CRITICAL` | `None` | No |

Never substitute zero, a midpoint, a diagnostic value or another sentinel number for a withheld public score. Preserve the unmodified observed coverage and identify every missing, stale or conflicting critical field. A `PARTIAL` result retains the reason for each non-critical gap and explicit lower and upper feasible bounds. A non-monotone profile must supply its own reviewed bounding method rather than assuming endpoint evaluation is sufficient.

Selecting `Adaptive` alone does not relax the critical-evidence boundary. For a critical gap, an operator may request a conditional diagnostic only through a separate explicit opt-in. The diagnostic is stored in a field distinct from the public score, carries a warning naming the gap, and remains excluded from automated comparison. Disabling logs, exporting, reloading or rendering the result cannot expose it as the public score.

A confirmed unresolved default has precedence over all policies. It returns `CRITICAL` with both the public and diagnostic scores withheld. No operator override, zero factor weight, missing-data policy or compensating rule may suppress the event.

## Acceptance controls

Use the eight-factor research fixture from #391 as a permanent public-contract regression. Omitting only `payment_status` retains `7/8` coverage. Default `Strict` returns `INSUFFICIENT_DATA`, `score=None` and `comparable=False`, and names the missing field. `Adaptive` without the explicit diagnostic opt-in behaves the same. With the opt-in, the conditional mean of `290/7` may appear only as the diagnostic value, while the public score remains withheld.

Repeat the control with stale and conflicting critical observations and require `UNVERIFIED`. Repeat it with a confirmed unresolved default and require `CRITICAL`, both scores withheld and comparison disabled, including with the opt-in and a zero weight. Verify the same behavior through the SDK, offline entry point, report, export and reload with logging both enabled and disabled.

For a non-critical missing observation, preserve coverage and feasible bounds. Restoring the observation must place the complete score inside those bounds. Complete verified evidence must retain the ordinary numerical path.

## Deferred decisions and versioning

Historical validation in [#393](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/393) still gates selection of a mathematical model and weights. The critical-field list, support and coverage thresholds, factor transformations, inference, defuzzification, numerical tolerances, supported instruments and horizons, profile digest and production adoption require separate owner review.

Changing any of those items creates a new versioned profile and may require new experiments. Weakening this fail-closed boundary, changing default policy or making a diagnostic comparable requires renewed owner approval and a superseding ADR. Generic `FuzzyRoutines`, legacy `RiskLong` and `RiskShort`, existing signals and default reports do not change silently with this decision.

## Consequences

Some incomplete cases that previously yielded a research number cannot be ranked automatically. Callers must handle typed non-numeric results and expose evidence quality instead of sorting a sentinel. Operators retain an auditable diagnostic path for investigation, while automated consumers remain fail-closed. Accepting this safety contract does not approve empirical performance or production scoring.
