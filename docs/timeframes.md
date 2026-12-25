# Will the price touch the target before the deadline?

[Русский](ru/timeframes.md) · [User guide](guide.md) · [Python API](../tksbrokerapi/timeframes.py)

A price rises from 100 to 106, then closes at 102. It reached 105 during
the period. It finished below 105. Choose the event before running a forecast.

| Question | Python call | Result |
| --- | --- | --- |
| Will the price reach the upper or lower level at least once by the deadline? | `EstimateFirstPassageProbability` | Probability in [0, 1] or `None` with a reason |
| Will the final price be at or above the target? | `EstimateTargetReachabilityMulti` | Probability and fuzzy label |
| Did the sampled prices reach the level? | `ObserveFirstPassage` | Separate `touched` and `terminal` labels, each possibly unknown |

The original two-series `TradeRoutines.EstimateTargetReachability` keeps its
own aggregation, trust adjustments and return values under [ADR 0002](adr/0002-target-probability.md).
Its existing keyword arguments still configure the Hampel filter.

## Compare two forecasts offline

Six future five-minute bars span the same half hour as two future
fifteen-minute bars. Both synthetic histories end at 12:00 UTC. From 101,
what is the chance of reaching 105 by 12:30?

```python
>>> from datetime import UTC, datetime, timedelta
>>> from tksbrokerapi.timeframes import (
...     Timeframe, EstimateFirstPassageProbability, EstimateTargetReachabilityMulti,
...     ObserveFirstPassage, ObserveTarget,
... )
>>> origin = datetime(2026, 1, 2, 12, tzinfo=UTC)
>>> frames = (
...     Timeframe((100, 103, 99, 104, 100, 102, 101), origin, timedelta(minutes=5), 6),
...     Timeframe((96, 99, 102, 100, 104, 101), origin, timedelta(minutes=15), 2),
... )
>>> estimate = EstimateFirstPassageProbability(
...     frames, current_price=101, target_price=105, price_unit="RUB/share",
...     direction="above", model="drifted-log-brownian",
... )
>>> probability, label = EstimateTargetReachabilityMulti(frames, current_price=101, target_price=105)
>>> print(estimate.reason if estimate.probability is None else f"{estimate.probability:.2%}")
62.75%
>>> print(f"{probability:.2%}", label)
35.76% Low

```

The higher figure includes paths that touch 105 and then retreat.
Use `direction="below"` for a lower level. For a strategy that requires a
touch forecast, skip the decision when `estimate.probability is None` and
record `estimate.reason`. A probability of zero is a valid result.
Apply Hurst and phase filters separately to signal quality. The estimator
never uses these filters or places an order.

## Aligned inputs

Use one asset, one quote unit and one UTC forecast origin. Each frame stores
its zero-offset timestamp in UTC before comparing origins. Supply completed
closes as oldest-first tuples, each with a distinct positive fixed bar duration
and a positive integer forecast count. The caller checks series identity,
spacing, completeness and absence of future observations. A close-only tuple
cannot establish those facts. Session gaps and variable calendar bars need
alignment before this calculation.

Use ordered sequences such as lists or tuples for the frames and observed
paths. Sets, mappings, iterators, text and raw byte buffers raise `ValueError`.
The current price is an independent spot input shared by all estimates.
Prices are finite positive binary64 analytical values or exactly representable
integers. Invalid data, duplicate intervals, different origins or unequal
elapsed horizons raise `ValueError`. No timeframe is silently dropped.

## Model and aggregation

For each timeframe, multiply the bar count `h` by the bar duration. This
must give the same elapsed horizon for every frame. For `n` adjacent pairs
of closes, compute log returns `r = ln(new / previous)` and their mean `μ`.
Use a nonnegative integer `d` (`ddof`, default 2), with `n > d` and
nonconstant returns. Write `K` for the target, `S₀` for the spot price and
`Φ` for the standard normal cumulative distribution function.

```text
σ² = Σ(r − μ)² / (n − d)
s  = σ √h
m  = μ − σ²/2
p  = Φ((m h − ln(K / S₀)) / s)
```

The implementation uses `erfc` to preserve small upper tails. Pool all
frames once in interval order, with one weight per timeframe.

```text
weightᵢ = 1 / sᵢ
pooled probability = Σ(weightᵢ × pᵢ) / Σ(weightᵢ)
```

Inverse horizon deviation gives a narrower forecast more influence at the
same elapsed time. Opposing estimates offset each other. This convex pool
stays between the individual tails and avoids multiplying evidence from
overlapping histories as though the samples were independent. This weighting
is a modeling choice. Its forecast accuracy requires out-of-sample validation.

## Calibration labels

`ObserveTarget` accepts equally spaced observations from the origin through
the endpoint, inclusive. Supply the actual observation interval and the same
elapsed horizon. It rejects incomplete or extended paths. Use `terminal` for
this estimator. `touched` records any sampled price at or above the target.
Prices between observations remain unknown.

```python
>>> paths = ((100, 110, 105), (100, 103, 110), (100, 102, 105))
>>> events = [ObserveTarget(path, 110, interval=timedelta(minutes=15), horizon=frames[0].horizon)
...           for path in paths]
>>> [(event.terminal, event.touched) for event in events]
[(False, True), (True, True), (False, False)]

```

The synthetic regression suite fixes the average
signed error `mean(p − y)` and Brier score `mean((p − y)²)` for terminal
labels `y` at seven thresholds.
These diagnostics detect numerical or labeling drift on repeated inputs.
They establish no empirical calibration on market data.

## First-passage model

`EstimateFirstPassageProbability` estimates whether a continuous modeled path
crosses one declared barrier by the aligned horizon. It does not rename or
modify either terminal estimator. Callers must provide the price unit, the
`above` or `below` direction and the exact model name
`drifted-log-brownian`. The result repeats the threshold, unit, equality and
origin policies, UTC origin, elapsed horizon, observation basis and model
coverage. An unsupported model returns `probability=None` with a reason. For a supported
model, a qualifying included origin settles the event immediately. Otherwise,
insufficient or constant returns in any frame make the estimate unavailable.
Malformed inputs raise `ValueError`.

Coverage is `1.0` only when the declared model covers the complete horizon or
the event is already determined at an included origin. An unavailable result
has model coverage `0.0` and states that no path model was evaluated, even
when its sampled history was complete.

For an upper target above spot, write `a = ln(K / S₀)`. For a lower
target below spot use `a = ln(S₀ / K)` and reverse the sign of `m`.
Measure time in bars on each timeframe. The oriented log-price change
`X(t) = m t + σ W(t)` follows Brownian motion with drift. By reflection,
the chance of reaching distance `a > 0` by the end of bar `h` is

```text
P(touch) = Φ((m h − a) / s) + exp(2 m a / σ²) × Φ((−m h − a) / s)
```

The first term is the matching terminal probability. The second is a
nonnegative reflection correction, so the first-passage probability cannot be
smaller under the same model, direction, equality convention and horizon.
Both estimates use the same return statistics and inverse-deviation weights.
The code evaluates the correction in scaled form to avoid overflowing the
exponential or rounding away very small probabilities before pooling.

Keep the fitted model, price, origin and crossing rules fixed. Extending the
horizon while retaining all earlier observations cannot lower the probability
of a touch. At the same horizon, moving an upper target higher or a lower
target lower cannot raise it. Both comparisons allow equality. Refitting on
new candles changes the model, so these checks no longer apply.

For a nondegenerate continuous process, strict and inclusive crossing have the
same probability after the origin. A path starting on the boundary crosses it
immediately with probability one. The flags still declare the event contract,
control whether an already qualifying origin settles the result directly and
change the sampled observation labels below.

The continuous model estimates what could happen between closes. Only observations
can confirm a crossing. The caller decides how to use the estimate. A seeded independent simulation uses Gaussian
endpoints plus conditional Brownian-bridge crossing probabilities to validate
the closed form on held-out synthetic paths. That numerical oracle does not
establish empirical market calibration.

## Observed first-passage labels

`ObserveFirstPassage` labels sampled closes without filling gaps. It supports
upper and lower targets, inclusive and exclusive boundaries and optional
inclusion of the origin. A known qualifying sample makes `touched=True` even
when another sample is missing. If no known sample qualifies and any relevant
sample is missing, `touched=None`. A known terminal sample still produces its
own terminal label. Coverage is the fraction of relevant samples that are
known.

```python
>>> def Observe(prices):
...     return ObserveFirstPassage(
...         prices, 105, price_unit="RUB/share", direction="above",
...         origin=origin, interval=timedelta(minutes=15), horizon=frames[0].horizon,
...     )
>>> hit = Observe((100, 106, 102))
>>> hit.touched, hit.terminal
(True, False)
>>> observed = Observe((100, None, 102))
>>> observed.terminal, observed.touched, round(observed.coverage, 3)
(False, None, 0.667)

```

### Touches between closes

For an upper target, compare each future candle’s `High` with the level. For a
lower target, use `Low`. Apply the same equality rule and use only candles
fully inside the forecast window. Keep intrabar hits separate from the
close-only labels returned by `ObserveFirstPassage`.

For example, in the [POSI sample](media/POSI_15min.csv), the 12:45 candle
closed at 1,077.8. A target 0.5% higher was 1,083.189. The next two candles
closed at 1,080.0 and 1,081.8, but the second had a high of 1,084.8.
The price reached the target even though both closes missed it.

## Research and assumptions

T. M. Gilmullin and M. F. Gilmullin describe the original return and volatility
model in their [2025 paper](https://moitvivt.ru/ru/journal/pdf?id=1905).
The authors explain the method with examples in [Will the price reach its target? Estimating probability instead of guessing](https://fuzzy-technologies.com/articles/2025-04-22-target-probability/).
The continuous touch estimate adds the [reflection principle for Brownian motion with drift](https://almostsuremath.com/2023/04/18/the-maximum-of-brownian-motion-and-the-reflection-principle/).
The aligned models pool the timeframes by inverse deviation. The original
two-series estimator uses a different blend.
