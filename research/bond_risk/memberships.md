# How sensitive are bond factor grades to the chosen curve?

[Experiment #390](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/390)
compares three hypotheses on six synthetic observations. At a 20 bp spread,
the grade for costly execution ranges from 0.08 to 0.50. At interest cover
of one, the grade for weak servicing capacity ranges from 0.50 to 0.92.
The experiment establishes sensitivity to the curve. It gives no evidence
of predictive superiority. No thresholds, model or investment policy are approved.

## Observations and transforms

The rows use the field IDs and scopes of
[register #388](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/388)
as proposed in [PR #402](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/402).
`CORPORATE` describes a nonfinancial issuer and `SOVEREIGN` excludes issuer
interest cover. Both assume listed, fixed, option-free bullet bonds.
`EQUITY` exercises the three listed-market inputs only.

Each triple runs from calm through the test observation to stress in the
direction of increasing hypothesized risk. The last three columns report
the grade at the test observation. All inputs must be finite.

| Field and economic rationale | Domain | Synthetic anchors | Linear | Smooth | Piecewise |
| --- | --- | --- | ---: | ---: | ---: |
| `relative_spread` measures round-trip friction | [0, 20000) bp of midpoint | 0, 20, 100 | 0.20 | 0.08 | 0.50 |
| `depth_fraction` measures how much of a fixed sale the bids cover | [0, 1] | 1, 0.75, 0 | 0.25 | 0.125 | 0.50 |
| `drawdown` measures peak-to-trough loss over 60 sessions | [0, 1] loss fraction | 0, 0.10, 0.40 | 0.25 | 0.125 | 0.50 |
| `modified_duration` approximates exposure to rising rates | ≥ 0 years | 0, 3, 10 | 0.30 | 0.18 | 0.50 |
| `yield_premium` measures excess yield against matched sovereign debt | signed bp | 0, 150, 600 | 0.25 | 0.125 | 0.50 |
| `interest_cover` measures operating earnings per unit of interest due | signed ratio | 5, 1, 0 | 0.80 | 0.92 | 0.50 |

Use simultaneous positive bid and ask, with spread equal to 10,000 times
their difference divided by their midpoint. Fix the sale size and price
band before measuring bid depth. Use adjusted prices for drawdown. Match
currency, settlement, convention and tenor for gross sovereign yield.
Multiply percentage-point differences by 100 for bp. Require positive
interest expense over the previous four reported quarters. Convert exact
ratios to binary64 only at the experiment boundary.

For calm, middle and stress anchors $a,b,c$, define
$p(x)=\min(1,\max(0,(x-a)/(c-a)))$. The signed denominator handles
inverse factors. The linear control uses $p$. FuzzyRoutines
`SShoulder(0, 1)` applied to $p$ attenuates small moves near saturation.
The piecewise candidate joins $(0,0), (p(b),0.5), (1,1)$ with straight
segments. The middle anchor can represent a change in sensitivity such as
earnings just covering interest. Pass alternate `Anchors` to `Compare`
without changing the historical output scale.

Keep the observed extreme when its grade saturates. Reject invalid inputs
before saturation. Handle gaps under #391 and discontinuous credit events
separately under #392. A confirmed default cannot be inferred from a yield
spread or smoothed across dates. No empirical fitting occurred here.
For #393, estimate any alternative anchors within each training window
using only then-visible observations. Match sector, currency, tenor and
liquidity regime. Freeze anchors before held-out issuers and later dates.
Report saturation frequency and grade drift in stressed and calm periods
separately. A regime break warrants a new training vintage.

## The common final scale

For each aggregation candidate, supply its unrounded final scalar in [0, 1]
to `Classify`. An unavailable assessment has no coordinate. The immutable
[FuzzyRoutines 2.1.0 preset and policy](https://github.com/Fuzzy-Technologies/FuzzyRoutines/blob/bbc47529cf1e0baa17d74b0f008d26f5b36ef68b/fuzzyroutines/presets.py)
preserve Min, Low, Med, High and Max in order. The last exact maximum wins.
Keep every raw grade including Min's positive tail. Grades need not sum
to one. The index expresses relative risk and has no default-probability
interpretation.

At 0.17, Min wins with peak 0.0021295898943666483. A diagnostic threshold
of 0.05 flags this example without changing the label. The peak measures
support for the linguistic label. Evidence coverage belongs to #391 and
uncertainty across resamples to #393. Neither can be inferred from this peak.
At 0.37 the winner is Low by a tiny binary64 difference. At 0.3701 it is
Med. Both display 37 points using nearest-integer rounding with ties to even.

## Reproduction

From the repository root with its test dependencies and FuzzyRoutines 2.1.0,
run the [experiment](memberships.py) and [checks](test_memberships.py).

```sh
python -B -m research.bond_risk.memberships
python -B -m pytest -q --disable-socket research/bond_risk/test_memberships.py
```

On CPython 3.14.10 and 3.15.2, all 50,005 grades and 10,001 labels matched
[the directional scale](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/0ed611ff1dfbb760ea21636c592687c682a1420a/tksbrokerapi/TradeRoutines.py#L192-L270)
exactly at every `i / 10000` from zero through one. Additional probes cover
knots and adjacent floats, constructed exact ties, invalid coordinates and
preservation of the shared directional settings. These are finite checks.
[Upstream unit normalization](https://github.com/Fuzzy-Technologies/FuzzyRoutines/issues/403)
remains a separate question.
