# Can one weak rule force a maximum bond risk score?

[Experiment #392](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/392)
uses five synthetic inputs. A credit rule firing at just **1/18** gives
a zero-order Sugeno result of **1** because no competing rule fires.
Keep strengths and abstentions visible. This small rule base is a test of
mechanics. No factor, threshold or algorithm has production approval.

## Matched inputs

Take the linear adverse grades from [#390](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/390).
Interest cover 0.80 proxies credit, relative spread 0.20 and depth shortfall
0.25 proxy liquidity, drawdown 0.25 proxies market risk and modified duration
0.30 proxies rate risk. All five observations are present. Leave yield
premium out to isolate these four groups. Use [#391](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/391)
upstream for incomplete evidence and dated event verification. Its executable
research implementation is [PR #411](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/411);
integrate that experiment before interpreting these complete-data controls
together with missing or stale evidence policies.

The arithmetic control divides the sum of weighted grades by total mass.
Equal factor weights give 0.36. Group means in the order above are 0.80,
0.225, 0.25 and 0.30. Passing those scalars with budgets 1, 2, 1, 1
reproduces 0.36. Equal group weights reduce the combined influence of
the two liquidity observations and give 0.39375. This difference comes
from allocating mass, independent of any fuzzy operator.

## Shared hypotheses

Fuzzify the four unrounded group scalars on the unchanged Universal Fuzzy
Scale from FuzzyRoutines 2.1.0. Use minimum for AND, maximum for OR.
Multiply each antecedent grade by its rule weight once. The last rule
creates a competing explanation for a single stressed market dimension.

| Antecedent | Weight | Mamdani output | Sugeno singleton | Matched firing |
| --- | ---: | --- | ---: | ---: |
| Credit Max | 1 | Max | 1 | 1/18 |
| Liquidity High AND market High | 1 | Max | 1 | 0 |
| Credit Low AND liquidity Low AND rate Low | 1 | Low | 0.25 | 0 |
| Liquidity High OR market High | 0.5 | High | 0.70 | 0 |

[Mamdani and Sugeno](https://github.com/Fuzzy-Technologies/FuzzyRoutines/blob/bbc47529cf1e0baa17d74b0f008d26f5b36ef68b/fuzzyroutines/inference.py)
share the same firing strengths. Mamdani applies minimum implication,
maximum union and one final centroid over [0, 1], yielding **0.894881**.
Sugeno normalizes firing strengths and averages consequences. Zero order
gives **1**. First order blends each singleton equally with the group
mean to test whether continuous exposure can temper a lone rule.
Its affine consequence has half the singleton as intercept and four
coefficients of 1/8, bounded by construction. The result is **0.696875**.
No label passes between stages. No clipping corrects invalid outputs.

## Counterexamples and hand checks

- With credit 1 and other groups 0, the full Max shoulder has area
  0.14 and first moment 0.129525. The centroid is 0.925179.
  The two Sugeno results are 1 and 0.625. At credit 0.77 all three
  abstain. One binary64 step higher, a firing below 1e-25 yields
  a zero-order score of 1. Tiny areas warrant a separate numerical study.
- With credit and rate 0.5, increasing both liquidity and market from
  0.64 to 0.70 raises the flat mean from 0.584 to 0.62, yet lowers
  the centroid from 0.841360 to 0.840565. At 0.70 the AND and OR
  rules fire at 1 and 0.5. Their singleton average is only 0.90.
- Four groups at 0.25 activate Low alone. Raising market risk to
  0.70 creates a conflict and raises the singleton average to 0.40.
  Repeating the OR rule raises it again to 0.475. Maximum union
  leaves the Mamdani centroid unchanged. Audit correlated evidence
  even when rule identifiers differ.
- One confirmed event graded 1 among eight equally weighted zeros
  averages to 1/9. Keep the raw result. A separate experimental
  floor raises the constrained coordinate to 1. A veto withholds
  comparison even when no rule fires. Only externally verified
  unresolved default triggers this precedence. A high credit grade,
  technical delay or cured default alone cannot trigger it.
  These controls assume the status known at the observation cutoff.

## Reproduction and limits

From the checkout with FuzzyRoutines 2.1.0 run the
[controls](aggregation.py) and [tests](test_aggregation.py).

```sh
python -B -m research.bond_risk.aggregation
python -B -m pytest -q --disable-socket research/bond_risk/test_aggregation.py
python -B -c "from research.bond_risk.aggregation import Costs; print(Costs())"
```

Median process CPU microseconds per four-group evaluation on this host,
five batches of 20, including rule traces and excluding construction.

| CPython | Group mean | Zero order | First order | Mamdani |
| --- | ---: | ---: | ---: | ---: |
| 3.14.10 | 11.14 | 69.13 | 72.79 | 1786.71 |
| 3.15.2 | 10.10 | 76.17 | 70.74 | 1694.38 |

The mean costs less here and remains defined in the rule gap.
Adaptive centroid integration adds work per evaluation. These timings
provide no throughput guarantee. [Upstream #426](https://github.com/Fuzzy-Technologies/FuzzyRoutines/issues/426)
proposes named parallel outputs from independent scalar models. This
experiment also passes group means downstream and applies a separate
financial veto. Keep those decisions local. Broader rule growth,
correlated factors, data gaps, empirical validation and model selection
remain open. The scores express relative risk, never default probability.
