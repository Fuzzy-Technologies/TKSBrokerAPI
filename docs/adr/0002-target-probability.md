# ADR 0002 · Preserve the terminal target estimate

**Accepted** · [Design brief](../architecture.md) · [TradeRoutines](../../tksbrokerapi/TradeRoutines.py)

## Context

“Reach a target” can mean ending at or above the target or touching it at any time up to the horizon. A trading rule may use these events differently.

## Decision

Keep `EstimateTargetReachability()`, its signature, default arguments and numerical behavior. Describe each timeframe's upper-tail estimate as the probability of being at or above the target **at its forecast horizon**.

For the same price process, upper target $K$, and observation interval including $T$,

$$
\Pr(S_T \ge K) \le \Pr(\exists\,t \in [0,T] : S_t \ge K).
$$

Every path satisfying the left event satisfies the right event at $T$. With a target of 105, the path 100 → 106 → 102 touches the target but finishes below it. The path 100 → 102 → 106 satisfies both events.

## Consequences

The inequality applies to matching events under one model. Check that the two bar counts represent the same elapsed time before comparing horizons. The function blends two estimates and optionally adjusts for confidence. The resulting `pFinal` has no proven lower-bound guarantee for a measured touch frequency.

Preserve the returned probability and fuzzy label, the optional Hampel step and the existing confidence parameters. A caller applying confidence separately should pass neutral weights here. The later opt-in `EstimateFirstPassageProbability` has its own name, declared continuous-path model, observation contract and validation; it does not change this terminal decision.
