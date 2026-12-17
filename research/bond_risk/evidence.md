# When missing evidence makes the same bond look safer

[Research question #391](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/391)
asks whether a computable estimate can be compared fairly. In this synthetic
control the full provider gives **36.25 points**. Losing three adverse fields
gives **9 points** with unchanged terms. The ordering against a fixed
30-point peer reverses. The sparse estimate stays out of the comparison.

Run from the checkout with FuzzyRoutines 2.1.0 and the offline test dependencies.

```bash
python -B -m research.bond_risk.evidence
python -B -m pytest -q --disable-socket research/bond_risk/test_evidence.py
```

## Input contract

[The experiment](evidence.py) reproduces the augmented FULL and SPARSE profiles
by field ID from the [factor register in PR #402](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/402)
for [#388](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/388).
Both represent DEMO-BOND-1 of DEMO-ISSUER, revision 1 at 2026-12-14 12:04 UTC.
The effective, publication, availability, retrieval and expiry minutes are
00, 01, 02, 03 and 05 in that hour. The input snapshot and policy travel
with the results. The research fixture assumes verified identity, lineage,
applicability and unresolved-event history supplied upstream.

| Group | Budget | Illustrative inputs in points |
| --- | ---: | --- |
| Credit | 3 | Issuer grade 30, issue grade 70, current payment status 0 |
| Liquidity | 1 | Turnover 85 |
| Broker assessment | 1 | Broker opinion 90 |
| Structure | 2 | Perpetual flag 0, fixed coupon type 15 |
| Currency | 1 | Matched currency legs 0 |

These arbitrary points induce a stress case. They are neither fitted
transformations nor default probabilities. The augmented control deliberately
retains possible overlap between agency and broker opinions. Exclude the
entire proprietary block before an independent run. The same professional
grade delivered through a broker may still qualify with agency provenance.

Declare every expected field before reading observations. Preserve unsupported
capabilities, omitted values, empty lists, invalid observations and conflicts
as distinct gaps. Keep a missing group in the inventory as gap rows.
A field is eligible only when observed or independently validated from a
user, available by the cutoff and unexpired. Zero points count.
Caller scenarios retain their own origin and the original row.
An unrated corporate issuer still has an applicable issuer-grade slot.
Only external scope evidence can exclude it for sovereign debt.

### Historical archive replay

By default, every supplied timestamp through retrieval must be at or
before valuation. This always applies to broker opinions. For an agency
issue grade or a registry payment status, a later download can preserve
an earlier observation. First verify the archive vintage and historical
availability upstream, then select the revision with
[`AsOf` in #389](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/403).
Pass only these selected records to `Evaluate` as `verified_archive`.
The research control trusts the caller to perform that verification.
A source name or a user override alone grants no exception.

The replay checks the security, field, source, value, revision and all
four timestamps. Publication must precede or coincide with first
availability, which cannot follow retrieval. Effective, publication and
first available times each have an inclusive valuation cutoff. The study
keeps the original retrieval timestamp. Expiry still removes the value
from coverage. A verified unresolved default continues to block the
score until a timely verified resolution.

The regression uses a grade and a default effective four minutes before
valuation, published three minutes before, available two minutes before
and retrieved one minute after. Both qualify. A broker observation on
the same timeline and a cure first available after valuation are excluded.
The standalone suite checks these rules independently. Its paired test
also runs when the [cohort module](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/403)
is present in the checkout.

```bash
python -B -m pytest -q --disable-socket research/bond_risk/test_evidence.py tools/test_bond_cohorts.py
```

## Control arithmetic

For applicable fields in group $g$ assign budget $B_g$ and local weights
$w_i$. The initial mass is $a_i=B_g w_i / \sum_{j\in A_g}w_j$. The fixture
uses equal local weights. Normalize the resulting masses within the section
being reported, either group or total, to get $p_i$. A zero local budget or
zero local weight sum contributes no mass. With no applicable mass, coverage,
bounds and score are unavailable.

Compute observed coverage $C=\sum_{i\in O}p_i$ and usable coverage
$U=\sum_{i\in S}p_i$ **before** redistribution. For usable inputs $S$, the
conditional weights are $p_i/U$. The total pools factor masses directly.
An incomplete group accordingly loses influence in proportion to its
unusable mass. Report both weight maps. For weights 2, 1, 1 the first two
observations give 3/4 coverage. Imputation can raise usable mass to 1.
Excluding the third slot as inapplicable gives observed coverage 3/3.

For observed points $x_i$, set $L=\sum_{i\in O}p_i x_i$. The interval
$[L,L+100(1-C)]$ bounds the original complete weighted mean for arbitrary
missing values in [0, 100]. It gives no confidence level. An override may
change the hypothetical observations outside that original interval.

| Candidate | Factor treatment | Group and total diagnostics |
| --- | --- | --- |
| Strict | Use observed values only | Withhold affected groups and total on required gaps. Optional gaps allow a conditional estimate. |
| Adaptive | Redistribute only across eligible positive weights | Show the conditional mean, missing required IDs and coverage. |
| Conservative | Require explicit versioned assumptions of 100 at gaps, the upper endpoint | Suppress estimates with unfilled positive mass. With observations present, complete fills attain the upper bound. |
| Custom | Validate mode, version, author, reason, date and distinct in-range fills | Allow assumptions or imputations for gaps and overrides of observations. Mark changed estimates as scenarios. |

A group with no observed mass abstains. Its explicit substitutions can still
enter a total anchored by observations elsewhere. With no observation at all,
even a fully filled scenario abstains. Groups with missing required facts
and the overall assessment warn independently of numeric weight. Required
IDs are payment status, perpetual flag, coupon type and currency legs.
A confirmed unresolved default vetoes credit and total before comparison,
including at zero weight, after expiry or under an override. The caller must
retain that fact until verified resolution. Future notices cannot veto.
The separate comparison control suppresses incomplete, critical and
scenario results. This is a complete-case benchmark, with no calibrated
minimum coverage or approved production policy.

## Reproduced stress results

The command prints exact fractions. A dash means abstention or an undefined
comparison. `usable` and `conservative` use explicit upper fills.
`level`, `drift`, `down`, `reversal`, warnings and `comparable` refer to
Adaptive. Historical levels use the original Universal Fuzzy Scale with its
[companion winner policy](https://github.com/Fuzzy-Technologies/FuzzyRoutines/blob/bbc47529cf1e0baa17d74b0f008d26f5b36ef68b/fuzzyroutines/presets.py).
A reversal crosses the unchanged 30-point peer strictly.

| Mask | Observed | Adaptive | Level | Upper bound | Comparable |
| --- | ---: | ---: | --- | ---: | --- |
| FULL | 1 | 36.25 | Low | 36.25 | Yes |
| Broker assessment removed | 7/8 | 28.5714 | Low | 37.5 | No |
| SPARSE | 5/8 | 9 | Min | 43.125 | No |
| Credit group removed | 5/8 | 38 | Med | 61.25 | No |
| Random three, seed 391 | 5/8 | 44 | Med | 65 | No |
| All removed | 0 | — | — | 100 | No |

Across 17 incomplete masks the diagnostic mean reverses the order 12 times
and drops a level 8 times. Adaptive and fully specified Conservative abstain
once each. Strict abstains 8 times. All 17 lose comparability. Cases include
successive deletion in descending points with stable input order for ties,
every group, provider loss, random removal, expiry and selective suppression
of values at or above 70. The last two replicate SPARSE numerically while
preserving distinct causes. Several masks overlap. Counts are regression
controls on one synthetic pair, unsuitable for estimating population rates.
Historical validation, repeated sampling, trustworthy source reconciliation
and the owner decision in #394 remain open. No SDK method changes here.
