# Can the same issuers support a fair comparison?

**Insufficient evidence.** In the synthetic 2022 fold the six simple controls
share five labeled issuer-dates including one incident. Adding the four
independent controls from [PR #412](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/412)
leaves two shared observations with **no incident**. Average precision and
ROC area are withheld on that intersection. An apparently perfect result
on five observations cannot resolve the comparison.

This first [#393](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/393)
experiment exercises the 90-day incident endpoint of
[protocol 1](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/400).
It contains no historical bond sample, live calls, SDK changes or selection
of a production model. The selected case histories and OFZ examples are excluded.

## Reproduce

From the checkout, run on Python 3.14 or 3.15 with the offline test dependencies.

```bash
python -B -m research.bond_risk.forward --manifest
python -B -m research.bond_risk.forward
python -B -m research.bond_risk.compare windows.json linux.json
python -B -m pytest -q --disable-socket research/bond_risk/test_validation.py
```

[The fixture](forward.py) uses seed 386 to generate arbitrary normalized
grades independent of the test labels. All issues represent fixed RUB
corporate bullets with known structure and currency legs. Annual January
cutoffs and November purge probes are synthetic timestamps. The first
command emits split IDs, a digest of eligible input values, fitted
coefficients, predictions, critical states and per-method issue support.
It accesses only training labels. The second prints development decision
tables with SHA-256 digests of the individual sorted-key JSON manifests.
Record code and dependency revisions alongside the manifests.

The optional third command compares two retained manifest files after parsing
while preserving the SHA-256 digest of each exact byte stream. It stops on
structure, type, non-finite number or nonnumeric value drift. Finite binary64
differences retain both decimal values, both `float.hex()` values and their ULP
distance at the exact JSON path. This is a provenance diagnostic only. It does
not round results, define an acceptance tolerance or approve a production model.

| Validation | Training issue-dates after purge | Purged | Labeled incidents / labels | Shared simple controls | Shared with PR #412 |
| ---------- | -------------------------------: | -----: | -------------------------: | ---------------------: | ------------------: |
| 2020       |                               30 |      1 |                      2 / 8 |                  1 / 5 |               1 / 3 |
| 2021       |                               41 |      1 |                      2 / 8 |                  2 / 5 |               2 / 4 |
| 2022       |                               52 |      1 |                      2 / 8 |                  1 / 5 |               0 / 2 |

The last two columns count incidents over labeled issuer-dates scored by
every included method. Each validation window has 14 issues in 13 groups.
One active default leaves 12 issuer-dates for the abstention audit. One
unknown current state, one competing exit, one censored record and one
late confirmation leave eight binary outcomes. Independent controls
abstain on 2/12, augmented controls on 4/12. Each reports one issuer
with partial issue support. Two missing broker opinions form a separate
cohort in the output.

## Evidence and comparisons

[The validation functions](validation.py) accept consolidated issuer IDs
and prevalidated normalized inputs. Use the dated identity, historical
listing, source vintage and follow-up checks from
[PR #403](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/403)
upstream. The caller supplies transitive origins and freshness checks.
An admissible observation needs effective, publication and first available
times by the cutoff. Broker judgments also require contemporaneous capture.
Exclude proprietary roots and all descendants before independent revision
selection. The optional reference exclusion applies the same control to
agency or broker roots when preparing a separate comparison.

Assign each group to the first eight hex digits of SHA-256 over UTF-8
`bond-risk-v1|` plus group ID, modulo ten. Fit on buckets 0–5 from 2017
through the preceding year and validate on buckets 6–7. Purge any training
cutoff whose 90-day outcome plus seven-day release lag reaches the first
validation instant. Also purge validation cutoffs whose day-97 freeze
reaches 1 January 2023 at midnight in Moscow. Both exclusions appear in
the purged manifest before any outcome lookup. Use the Moscow year for
fold labels and synthetic events. Buckets 8–9 and 2023–2025 remain sealed.
The harness has no final-period evaluation mode.

An unresolved default on any sibling issue excludes the issuer from incident
prediction. Unknown critical evidence withholds all scores. For each
other issuer-date take the maximum available issue score per method.
A new default after grace must occur in $(t,t+90\text{ days}]$ and be
documented by day 97. A later cure preserves the event. A negative requires
complete follow-up. For a competing exit, `through` records the end of
exposure. An exit up to and including day 90 survives a later generic
report. Preserve an earlier incident. Conflicting exits, exits outside
the horizon and defaults at or after an exit require adjudication.
Late revisions cannot rewrite the frozen result.

- The five adverse grades follow [PR #410](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/410).
  They describe interest cover, relative spread, depth shortfall, drawdown
  and modified duration. Augmentation adds broker risk. Require all panel
  inputs per issue, a complete-case control from the
  [missing evidence study](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/pull/411).
- Compare equal weights, twice the weight on interest cover, and one
  logistic ranking control per panel. Fit mean log loss from zero with
  150 gradient steps of 0.25 and L2 coefficient 0.1 excluding the intercept.
  Split one unit of training weight equally among each issuer-date's complete
  issues. Abstain on single-class training. The two panels can have different
  feature coverage. Before reading validation labels, require the same frozen
  outcome on each training issuer-date consulted by both panels, including
  unresolved and censored cases. No probability calibration is claimed.
- Enter tied scores together. Average precision weights precision at each
  threshold by the recall increase. ROC area awards half credit to ties.
  Report own and matched results alongside event prevalence as motivated
  by [Saito and Rehmsmeier](https://doi.org/10.1371/journal.pone.0118432).

## Optional candidate replay

The standalone experiment requires no other PR. For the last column above,
make `research/bond_risk/aggregation.py` from PR #412 available on the
import path with FuzzyRoutines 2.1.0. The comparison callback only receives
the five independent grades and payment state. It supplies the hierarchy,
Mamdani and both Sugeno variants. Its flat mean duplicates the equal control.
The callback has no broker slot.

```python
from research.bond_risk.aggregation import Compare
from research.bond_risk.forward import DecisionTable, Folds, Outcomes

for pair in Folds(compare=Compare):
    print(DecisionTable(pair, Outcomes(pair[0].split.validation)))
```

The synthetic folds cannot establish superiority, practical equivalence
or uncertainty. Verified history, the hazard benchmark, issuer and time
block resampling, perturbations, rating agreement, market outcomes and
[separate residual tail calibration](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/393#issuecomment-7717484254)
remain open. Keep the final holdout closed pending those checks.
