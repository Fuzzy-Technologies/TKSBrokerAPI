# Historical bond cohorts

**Evidence freeze, 15 December 2026.** The offline exercise checks what a researcher could have known at a valuation instant. It has eight synthetic rows, two unlabelled OFZ controls and **zero real rows eligible for model evaluation**. The public cases below establish event semantics. The available history is insufficient to estimate accuracy, prevalence or model superiority.

Run from the checkout with Python 3.14 or 3.15. Only the test command needs pytest and pytest-socket.

```bash
python -m research.bond_risk.cohorts
python -I -m pytest -q --disable-socket tools/test_bond_cohorts.py
```

[The replay](cohorts.py) verifies the [manifest](fixtures/manifest.json), rebuilds the exact [input snapshots](fixtures/snapshots.json) and prints counts by period and class. SHA-256 covers UTF-8 bytes with CRLF normalized to LF. Freeze a new vintage for any correction and retain the previous revision. The SDK has no dependency on this directory.

## Point-in-time contract

Use offset-aware timestamps that are exact to the microsecond. The replay accepts
extra trailing zeros and rejects finer nonzero digits in either the local time
or the UTC offset. Truncation could admit a disclosure after the cutoff.

1. Start with [split membership](fixtures/splits.csv) from the universe at each cutoff, including securities that later disappear. The key is security ID and UTC valuation instant. Resolve ISIN, venue code, issuer and consolidated group via a dated crosswalk. Keep predecessor IDs across corporate actions. Exclude ambiguous mappings and report the gap. A fixture pair shares cutoff, currency, class and remaining-term band with distinct issuers. Match before looking at outcomes. Group repeated issuers in one fold and cluster uncertainty by issuer.
2. Select [observations](fixtures/observations.csv) by economic time, then source revision, within each field. Require an effective, published and first available time at or before valuation. Publication lag equals publication time minus effective time. First availability includes feed delay. Preserve offset timestamps and retrieval times. A later archive download requires proof of historical availability. Broker judgments require an actual contemporaneous capture. Unknown publication or availability excludes the observation. Keep a missingness reason and never supply a safer value. Restrict model features to eligible values and approved missingness indicators. Exclude keys, matches, splits and extraction metadata. Remove broker fields and derived proxies in independent mode.
3. In this **synthetic** exercise, expire clean prices after 24 hours. Evaluate the first occurrence of each endpoint in the next 90 calendar days, excluding the cutoff and including day 90. Allow seven additional days for disclosure and purge the full 97 days before the next fold. Write these dates and rules into each real experiment before sampling. The fixture thresholds are test parameters.
4. Adjudicate [outcomes](fixtures/outcomes.csv) separately. Preserve the missed date, any cure, the contractual default determination and the date evidence became available. A receipt records an account event only. Require a follow-up endpoint for every sample. Missing history before the horizon implies right censoring. Treat maturity as a competing exit. Delisting or an unreliable market ends trading observations while issuer follow-up can continue. Retain the original case and control even if either has no usable inputs.
5. For measured drawdowns, use a chronological total-return path from the initial dirty mark and comparable closes, adjusting for splits and outstanding principal in one currency. Hold paid coupon and principal cash without reinvestment. Record the largest decline from a prior peak. When quotes are stale, halted or absent, censor the market path. Assess depth and spreads against the same session and book size. Freeze the crisis definition separately. The fixture supplies synthetic endpoint flags and does not infer a price path.

### Synthetic audit

| Cutoff (UTC) | Fold       | RUB corporate tenor | Rows | First events and follow-up                                      |
| ------------ | ---------- | ------------------- | ---: | ---------------------------------------------------------------- |
| 2022-01-03   | Train      | 1–3 years           |    2 | 1 late, 1 cure, 1 account receipt, 1 paid, 2 complete             |
| 2022-06-01   | Train      | 1–3 years           |    2 | 1 default, 1 delisting, 1 paid, 2 complete                        |
| 2023-01-03   | Validation | 1–3 years           |    2 | 1 drawdown, 1 liquidity crisis, 1 paid, 2 complete                |
| 2024-01-03   | Test       | Under 1 year        |    2 | 1 paid, 1 maturity, 1 unreliable market, 1 censored               |

The synthetic issuer IDs stand for consolidated groups. Following the [study design](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/387), take the first eight hex digits of SHA-256 over UTF-8 `bond-risk-v1|` plus the group ID. Convert to an integer modulo ten. Buckets 0–5, 6–7 and 8–9 belong to training, validation and test respectively. The dates above exercise a single synthetic walk forward. The actual 2017–2025 rolling design still requires verified session calendars, issuer crosswalks and data rights.

The same issuer appears in both training periods. Events can overlap. S01 must retain its A rating and pending payment on 3 January despite a later BBB release and a corrected payment status. S02 has no verifiable rating publication time. S07 remains in the sample after its price becomes stale.

The two [OFZ controls](fixtures/ofz.json) preserve the [contributed observations](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/370#issuecomment-7715586199) at 00:45 MSK on 15 December 2026. Both agency lists are empty. The entry amounts and Moscow settlement date belong to a separate scenario. Neither a default label nor a target score is known.

## Link-and-hash acquisition boundary

The research-only [manifest builder](acquisition.py) accepts externally retained
response bytes and emits only attributed metadata plus their SHA-256 digests. It
requires the stable event URL and ID, reporting and economic entities, issue
and obligation identity, economic date, Moscow publication clock, proven first
availability or an explicit availability gap, UTC acquisition clock, transport
evidence, parser version, factual label and source terms. Canonical output is
independent of acquisition order. A correction is a new record linked to its
predecessor and the same stable obligation; it never replaces the earlier
vintage. Historical visibility requires both publication and proven first
availability at the cutoff. An unknown availability timestamp remains recorded
as a gap and is never eligible for an as-of snapshot.

The offline tests use synthetic response bytes and the two pilot publication
clocks documented in [#389](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/389).
They do not copy a disclosure, authorize automated collection or admit a real
row to the cohort.

```bash
python -I -m pytest -q --disable-socket tools/test_bond_acquisition.py
```

Keep acquired bodies outside Git. A real manifest still requires a recorded
rights decision, hashes from two reproducible acquisitions and affirmative
issuer-filed evidence for every fulfilled-obligation control. Absence from a
current register is not a negative label. Market rows remain blocked until the
exact MOEX route, access result and redistribution terms are approved.

## Public event checks

These retrospective comparisons are descriptive. A report timestamp identifies that report only. Without a verified feed vintage, keep it outside any earlier predictor set.

- **Late and cured, March–April 2025.** [Rosnano 08, RU000A1008V9](https://www.moex.com/ru/listing/emidoc-default.aspx?id=1797) missed the [31 March coupon](https://www.interfax.ru/business/1017624). The [11 April report](https://www.interfax.ru/amp/1020429) distinguishes receipt by NSD on 10 April from onward distribution on 11 April. Pair with the [31 March payment report](https://smart-lab.ru/blog/1135234.php) for [Pioneer Leasing, RU000A1013N6](https://www.moex.com/ru/bonds/ru000a1013n6).
- **Default, April–May 2025.** [Rosgeologia 001P-02, RU000A107AX1](https://www.moex.com/n92095) had a coupon due on 24 April. [The 14 May report](https://www.interfax.ru/russia/1025594) records an actual default and earlier defaults. Compare the [28 April payment report](https://smart-lab.ru/blog/1147421.php) for the same Pioneer issue. Both payment comparisons match domestic corporate RUB coupons within four days. They lack equivalent guarantees, duration and independent full-window control adjudication. The repeated issuer default cannot serve as a first-default example.
- **Drawdown, November 2021.** Compare the same nine Rosnano issues across the [19 November suspension](https://www.moex.com/n37951?nt=101) and [22 November reopening](https://www.moex.com/n37957?nt=106). The [reported price declines](https://www.finmarket.ru/news/5592772) document a stress episode. Do not interpolate a market inside the halt or treat the reported price change as a measured maximum total-return drawdown.
- **Liquidity, February–March 2020.** [Federal Reserve figures 1–2](https://www.federalreserve.gov/econres/notes/feds-notes/what-do-quoted-spreads-tell-us-about-machine-trading-market-stress-march-2020-20200925.html) compare the US ten-year Treasury benchmark on the same venue on 21 February and 13 March. Use the spread and depth contrast as a mechanism check. Keep this US case separate from the RUB sample.

## Coverage and usage inventory

Reviewed on 15 December 2026. No licensed history was retrieved. Across 2017–2025, no external series has verified continuous coverage here. The selected case reports do not establish completeness in those months. The table records acquisition leads. No reuse grant is assumed. Keep restricted files and account evidence outside Git.

| Evidence | Source and coverage constraint |
| -------- | ------------------------------ |
| Prices and book | [MOEX bond results](https://data.moex.com/products/moexdata/trading-results/bonds) expose partial fields. Check [exchange archives](https://www.moex.com/ru/orders?apicalendars=) for licensed trade and order history by board. Daily totals cannot reconstruct depth. |
| Cash flows | Archive dated [coupons](https://developer.tbank.ru/invest/api/instruments-service-get-bond-coupons) and [bond events](https://developer.tbank.ru/invest/api/instruments-service-get-bond-events) with each revision. Reconcile planned, revised and executed amounts separately. |
| Reference curve | Match the [MOEX government curve](https://www.moex.com/a5710) by currency, tenor, timestamp and methodology vintage. Require its first release time. |
| Agency and broker | Preserve scope, scale, announcement, withdrawal and corrections from [agency actions](https://www.acra-ratings.ru/press-releases/6552/). A current [BondBy response](https://developer.tbank.ru/invest/api/instruments-service) gives no verified historic broker vintage. |
| Issuer and payment | Compare [MOEX disclosure procedures](https://www.moex.com/s28), dated issuer notices and depository evidence using the obligation ID, contractual grace period and actual payment dates. Preserve conflicting evidence for adjudication. |

For a real extract, retain the provider, dataset and access terms, UTC retrieval timestamp, file digest, first and last covered sessions, missing date ranges, revision history and source timezone alongside the restricted data. Record publication and feed lag per observation. Do not promote the examples to a historical sample until coverage, rights and split eligibility have been verified.
