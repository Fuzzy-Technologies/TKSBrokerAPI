# Multi-Factor Fuzzy Risk Assessment of Bonds under Incomplete Information

**Protocol 1 · 15 December 2026 · [Research question](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/386)**

Can an ordinal assessment detect several types of vulnerability when observations disappear? A larger score means greater concern. A value of 0.8 has no frequency interpretation. Estimate default probabilities only in a separate event model with a specified horizon and calibration sample.

This protocol precedes evaluation on the held-out cohort. The [four selected bonds](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/386#issuecomment-7717456529) and the two OFZ settlement examples are engineering controls. Exclude these securities and deliberately selected case histories from confirmatory tests. No production model is selected here.

## Targeted evidence review

Search date **15 December 2026**. Web discovery covered publisher and repository records in ScienceDirect, MDPI, JSTOR, JRC Publications, Informatica and author manuscripts. Queries included the four seed identifiers in [the review task](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/387) and these terms.

- `fuzzy credit bond rating prediction fuzzy inference corporate bond issue ratings empirical dataset bonds issuer fuzzy bond ratings prediction evaluation`
- `Shumway forecasting bankruptcy more accurately simple hazard model 1962 1992 10.1086 issuer scoring`
- `bond liquidity stress corporate bonds illiquidity credit spreads evidence Dick Nielsen corporate bonds`
- `non compensatory composite indicators Munda Nardo 2009 noncompensatory DOI genuine weak sustainability ranking`

Include studies with an identifiable unit, outcome or decision rule bearing on issuer ranking, pricing, missing evidence or compensation. Exclude duplicates, marketing claims, undated vendor rankings and work without a traceable method. Retain theoretical work for mechanisms only. This targeted review uses abstracts where full text was inaccessible. Unknown vintages and missing-data policies remain unknown.

| Evidence | Population and vintage | What was tested | Transfer limit |
| --- | --- | --- | --- |
| [Brabazon and O’Neill, 2006](https://www.informatica.si/index.php/informatica/article/download/100/93) | US corporate issuers, 791 records in 1999/2000 | Evolved classification rules on financial statements, binary S&P grade, balanced sampling and cross-validation | Random grade classification cannot establish forward default performance or robustness to missing feeds. |
| [Karbassi Yazdi et al., 2019](https://doi.org/10.3390/a12070139) | Export credit buyers, Iran, observation vintage unspecified | Expert screening and linguistic rules for buyer ratings | Qualitative ambiguity differs from an absent observation. Prospective bond outcomes require separate evaluation. |
| [Fuzzy defaultable bonds, 2009](https://doi.org/10.1016/j.fss.2008.12.017) | Theoretical corporate debt, no national cohort | Numerical structural pricing with uncertain asset values and bankruptcy costs, effects on spreads and duration | Parameter fuzziness supplies no historical default labels or missing-feed test. |
| [Shumway, 2001](https://doi.org/10.1086/209665) | US firm-years, 1962–1992 | Discrete-time bankruptcy hazard using market and accounting variables | Bankruptcy differs from missed bond payments. Availability of estimates under broker field loss is untested here. |
| [Dick-Nielsen et al., 2012](https://doi.org/10.1016/j.jfineco.2011.10.009) | US corporate bonds, 2005–2009 | Estimate liquidity components of spreads across crisis periods | Yield premium can overlap liquidity. A missing quote alone cannot establish a distressed issuer. |
| [Majority-rule sorting, 2019](https://doi.org/10.1016/j.cor.2019.05.027) | Artificial multicriteria benchmarks | Infer adjacent admissible classes with missing or imprecise evaluations, compare retrieval and run time | Supports testing abstention or an interval. No bond loss observations. |
| [JRC composite methods](https://publications.jrc.ec.europa.eu/repository/handle/JRC31473) and [Munda and Nardo, 2009](https://doi.org/10.1080/00036840601019364) | Composite indices and national rankings, no bond panel | Dependence, weighting, sensitivity and alternatives to compensation | Explicitly test correlated inputs and vetoes. Neither a veto threshold nor an imputation value transfers automatically. |

## Fixed population and clocks

Use all historically admitted RUB corporate bonds on MOEX with identifiable issuer, security and obligation at each Moscow month-end from January 2017 through December 2025. Keep untraded, suspended, restructured and later delisted instruments in the denominator. Preserve dated listings and delistings. Report fixed-rate bullet, amortizing, floating, subordinated and perpetual instruments separately. Sovereigns are benchmark and descriptive controls. A different universe requires a dated amendment before accessing outcomes.

Take the last session close as time **t**. For every input require effective, publication and first available times at or before t. Reconstruct the vintage then available and quarantine ambiguous time zones, revisions without lineage and current-only histories. Record source rights and hashes. Missing evidence stays in the coverage denominator if applicable. Keep user scenarios, later corrections and account postings outside the observation table.

| Question | Unit, direction and window | Outcome and eligibility |
| --- | --- | --- |
| Current distress | Issue at t, active breach is worse | Identify a confirmed unresolved missed obligation known at t. Keep late, disputed, cured and unknown states distinct. Exclude known active defaults from incident prediction. |
| New default (primary) | Issuer at t, higher is worse, next 90 calendar days | First documented new default on an eligible issue after contractual grace, dated in (t, t + 90 days]. Take the maximum available issue score for this issuer and report any partial coverage. A later cure retains the event. |
| Future loss | Issue at t, larger drawdown is worse, next 90 days | Maximum peak-to-trough fractional loss on a positive dirty-value index with coupon and principal cash held, including the initial mark. Require comparable marks through the horizon. |
| Liquidity stress | Issue at t, more impaired sessions are worse, next 90 days | Fraction of eligible sessions with a confirmed halt, verified zero trades or a closing relative spread above the training 95th percentile for its maturity stratum. A feed outage makes the affected label incomplete. |
| External agreement | Matched issue or issuer at t, worse grade ranks higher | Compare same-date ratings separately by agency, scale and entity, and compare broker grades separately. Omit unknown pairs from agreement, report their count. No future horizon or outcome substitution. |

Freeze labels seven calendar days after horizon end. If a necessary confirmation arrives later, classify the endpoint as unresolved at freeze and audit later vintages separately. Assign a negative event label only with complete observation of the risk set. Preserve early redemption and issuer exit as competing exits. Censor incomplete follow-up and unverified delistings, report reasons and repeat event analysis with complete cases and adverse bounds. When the issuer has no surviving obligation, end exposure there. Never infer payment from a scheduled coupon or from lack of broker reports.

## Evaluation sequence

1. Bind group membership to an immutable issuer identifier, grouping related successors and guarantor pools before partitioning. Compute SHA-256 on UTF-8 `bond-risk-v1|` plus the group ID. Convert the first eight hex digits to an integer modulo ten. Reserve buckets 0–5 for training, 6–7 for validation and 8–9 for the final test. Preserve the mapping and dated predecessor records.
2. Fit from 2017 through each of 2019, 2020 and 2021. Validate forward on the respective following calendar year. Purge training rows whose 90-day outcome plus seven-day observation lag reaches the next evaluation cutoff. Select one contender and one simple control using validation only. Refit on development issuers through 2022 under the same purge. Open 2023–2025 test issuers exactly once. Historical case studies and artificial fixtures cannot substitute for this split.
3. Fit transformations, regimes, thresholds, missingness models and any rating mappings only on the training side. Compare an equal mean, weighted mean, regularized logistic regression and an issuer-period hazard model where event counts allow. Compare flat T/S-norm rules, Mamdani, zero-order and affine Sugeno, and group hierarchies. Give each candidate identical cutoffs, eligible features, seeds and at most 50 validation configurations. Exclude unsupported models with reasons.
4. Run independent and broker-augmented panels. Strip vendor judgments and their derived proxies before independent normalization. Remove the reference and all descendants when testing agreement, including agency inputs. Recompute the applicable denominator after changing the profile. Record original weights, evidence age, coverage, abstentions, time and memory. Require deterministic offline scalar and batch parity and zero additional default report calls.
5. Freeze manifests, source trees, dependencies, candidate parameters, split IDs, predictions and exclusions before joining outcomes. Use seed 386 for reproducible perturbations and resampling. Any change after opening the final period is exploratory and needs a fresh holdout for confirmation.

## Rejection criteria

These thresholds are experimental decision rules for this comparison. They have no effect on a trading account or SDK defaults.

- **H1, critical evidence.** Every confirmed active default must remain explicitly critical or withheld with the breach visible, even at maximal liquidity and minimum other risks. One counterexample rejects the candidate. A known breach tests behavior only.
- **H2, independence.** Remove or change every broker judgment, including indirect copies. Independent scores, warnings about model inputs and coverage must remain identical. Compare augmented versus independent discrimination on the same eligible pairs and publish all disagreement cells.
- **H3, missing data.** Mask 10%, 30% and 50% of applicable observations randomly, by entire provider group and preferentially from the worst training-defined decile. Repeat with stale inputs. A candidate fails the stability screen if at 30% masking, within any mechanism, rank correlation falls below 0.85, the 95th percentile downward change exceeds 0.10 on the unit scale, or fewer than 80% of previously scored observations remain scored. Report the worst decline and every abstention. Never convert absence into a zero-risk observation.
- **H4, primary superiority.** Compare average precision for 90-day new defaults with the strongest simple validation control on paired issuers. Require an absolute improvement above 0.02 at the lower end of a two-sided 95% paired interval, no more than two percentage points of additional abstention, and passage of H1–H3. Require at least 30 distinct event issuers, 30 non-event issuers and eight populated calendar quarters in the final cohort. These floors permit analysis without guaranteeing power.

Estimate uncertainty with 2,000 paired resamples of issuer groups and contiguous six-month blocks. Retain multiplicities from both dimensions and keep each paired prediction together. Report undefined resamples and withhold inference if fewer than 95% are estimable. Report event prevalence, full precision–recall and ROC curves, coverage–error trade-offs and top-decile capture alongside the primary estimate. Assess calibration only for separate probability models. See [Saito and Rehmsmeier, 2015](https://doi.org/10.1371/journal.pone.0118432).

Secondary analyses are descriptive. Report Spearman correlation and worst-decile overlap for drawdown and liquidity, ordinal confusion matrices and weighted kappa for comparable grades. Require both tails, comparable observations across at least eight quarters and 30 distinct issuer groups per reported comparison. Vary factor, rule and group weights independently by ±20%, perturb membership knots in order and remove redundant features one family at a time. Show results with and without critical-event rules. Report crisis periods separately and disclose sparse strata.

If the paired interval lies inside ±0.02, prefer the simpler eligible baseline. If it crosses the decision boundary, source history is unavailable, or evidence floors fail, report an inconclusive result. Publish adverse results, failed controls and denominators even if the SDK decision is deferred. Withhold an individual score when critical evidence is unresolved, applicability has zero weight or support is undefined. A potential contribution is the measured trade-off between incomplete evidence and noncompensatory behavior on unseen issuers. Combining established fuzzy operators alone provides no evidence of novelty.
