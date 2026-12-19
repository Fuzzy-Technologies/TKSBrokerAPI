# Terminal probabilities across timeframes

`EstimateTargetReachabilityMulti` estimates the upper-tail event $S_T \ge K$
at one elapsed horizon. It returns a probability and a label on the historical
Universal Fuzzy Scale. The existing two-series `TradeRoutines.EstimateTargetReachability`
retains its own aggregation and defaults under [ADR 0002](adr/0002-target-probability.md).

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

```python
>>> from datetime import UTC, datetime, timedelta
>>> from tksbrokerapi.timeframes import Timeframe, EstimateTargetReachabilityMulti, ObserveTarget
>>> origin = datetime(2026, 1, 2, 12, tzinfo=UTC)
>>> frames = (
...     Timeframe((100, 103, 99, 104, 100, 102, 101), origin, timedelta(minutes=5), 6),
...     Timeframe((96, 101, 100, 105, 97, 103), origin, timedelta(minutes=15), 2),
...     Timeframe((115, 111, 114, 102, 105, 101), origin, timedelta(minutes=30), 1),
... )
>>> probability, label = EstimateTargetReachabilityMulti(frames, current_price=101, target_price=105)
>>> round(probability, 8), label
(0.29863577, 'Low')

```

## Model and aggregation

For frame $i$ let $h_i$ be the number of forecast bars and $\Delta_i$ their
duration. Every $h_i \Delta_i$ must equal $T$. Estimate $\mu_i$ as the mean of
the $n_i$ adjacent log returns $r_j=\log(C_j/C_{j-1})$. Use the historical
effective drift convention and a nonnegative integer $d$ (`ddof`, default 2).
Require $n_i>d$ and nonconstant returns.

$$
\sigma_i^2 = \frac{\sum_j(r_j-\mu_i)^2}{n_i-d}, \qquad
s_i = \sigma_i\sqrt{h_i}, \qquad
p_i = 1-\Phi\left(\frac{\log(K/S_0)-h_i(\mu_i-\sigma_i^2/2)}{s_i}\right).
$$

Here $\Phi$ is the standard normal CDF. The implementation uses `erfc` to
preserve small upper tails. Pool all $N \ge 1$ frames once in interval order.

$$
p=\frac{\sum_i p_i/s_i}{\sum_i 1/s_i}.
$$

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

The [synthetic regression](../tests/test_timeframes.py) fixes the average
signed error $\operatorname{mean}(p-y)$ and Brier score
$\operatorname{mean}((p-y)^2)$ for terminal labels $y$ at seven thresholds.
These diagnostics detect numerical or labeling drift on repeated inputs.
They establish no empirical calibration on market data.

## First-passage probability is a separate opt-in model

`EstimateFirstPassageProbability` estimates whether a continuous modeled path
crosses one declared barrier by the aligned horizon. It does not rename or
modify either terminal estimator. Callers must provide the price unit, the
`above` or `below` direction and the exact model name
`drifted-log-brownian`. The result repeats the threshold, unit, equality and
origin policies, UTC origin, elapsed horizon, observation basis and model
coverage. Unsupported models and histories with insufficient or degenerate
returns produce `probability=None` and a reason; malformed inputs raise
`ValueError`.

Coverage is `1.0` only when the declared model covers the complete horizon or
the event is already determined at an included origin. An unavailable result
has model coverage `0.0` and states that no path model was evaluated, even
when its sampled history was complete.

For one timeframe, let the oriented log-price process be
$X_t=mt+\sigma W_t$, let $a>0$ be the log-distance to the barrier and let
$T$ be the declared horizon. The reflection-principle result is

$$
\Pr(\tau_a\le T)=
\Phi\left(\frac{mT-a}{\sigma\sqrt T}\right)+
\exp\left(\frac{2ma}{\sigma^2}\right)
\Phi\left(\frac{-mT-a}{\sigma\sqrt T}\right).
$$

The first term is the matching terminal probability. The second is a
nonnegative reflection correction, so the first-passage probability cannot be
smaller under the same model, direction, equality convention and horizon.
For a lower barrier the implementation negates the log process. It estimates
the same per-bar drift and variance used by the terminal model, evaluates the
reflection term in a stable scaled-complementary-error-function form and pools
timeframes with the existing inverse-deviation weights.

For a nondegenerate continuous process, strict and inclusive crossing have the
same probability after the origin: a path starting on the boundary crosses it
immediately with probability one. The flags still declare the event contract,
control whether an already qualifying origin settles the result directly and
change the sampled observation labels below.

```python
>>> from tksbrokerapi.timeframes import EstimateFirstPassageProbability
>>> estimate = EstimateFirstPassageProbability(
...     frames, current_price=101, target_price=105,
...     price_unit="RUB/share", direction="above",
...     model="drifted-log-brownian",
... )
>>> estimate.probability is not None
True
>>> estimate.probability >= probability  # matching terminal estimate above
True

```

The continuous-path interpolation is an explicit modeling assumption. It is
not evidence that an unobserved market trade crossed the barrier and it is not
a production trading signal. A seeded independent simulation uses Gaussian
endpoints plus conditional Brownian-bridge crossing probabilities to validate
the closed form on held-out synthetic paths. That numerical oracle does not
establish empirical market calibration.

## Observed first-passage labels

`ObserveFirstPassage` labels sampled closes without filling gaps. It supports
upper and lower targets, inclusive and exclusive boundaries and optional
inclusion of the origin. A known qualifying sample makes `touched=True` even
when another sample is missing. If no known sample qualifies and any relevant
sample is missing, `touched=None`; a known terminal sample still produces its
own terminal label. Coverage is the fraction of relevant samples that are
known.

```python
>>> from tksbrokerapi.timeframes import ObserveFirstPassage
>>> observed = ObserveFirstPassage(
...     (100, None, 102), 105, price_unit="RUB/share", direction="above",
...     origin=origin, interval=timedelta(minutes=15), horizon=frames[0].horizon,
... )
>>> observed.terminal, observed.touched, round(observed.coverage, 3)
(False, None, 0.667)

```
