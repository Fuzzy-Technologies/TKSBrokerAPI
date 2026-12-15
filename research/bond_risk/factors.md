# Candidate evidence for bond risk

The [register](factors.csv) proposes one hypothesis per row for
[the bond study](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/386).
[Register()](factors.py) adds the shared defaults and missing policy. No weights,
thresholds or production factors have been selected. The eventual score is
separate from a probability of default.

## Evidence contract

Freeze the profile, horizon, sale size, price band, valuation currency and cutoff
before inspecting connector coverage. Apply these fields to **every** row.

| Record | Contents and checks |
| --- | --- |
| Identity | Stable `security_id`, `issuer_id`, `field`, `scope` (issuer or issue), provider, original `source`, event ID and `revision`. Retain the agency, scale, currency and grade subject. |
| Value | Preserve the raw payload or immutable reference, exact `value`, `unit`, `state` and parent observation IDs. Record transformations and their versions. Use decimal strings for serialized prices and money. |
| Visibility | Use offset-aware instants. Require `published_at ≤ available_at ≤ as_of` and `available_at ≤ retrieved_at`. An archived vintage needs proof of first availability. Require contemporaneous capture for broker opinions. |
| Validity | Require `effective_at ≤ as_of < valid_until`. Use the earliest of source expiry, the row's expiry and any parent expiry. A window ends at the last complete observation known by the cutoff. Exclude unknown timestamps and unverified revisions. |
| Expiry | For books, freeze a maximum quote age and venue session end before the experiment. Recompute on any input change. Preserve a known unresolved default until a verified outcome, even when a refresh is overdue. Flag the stale feed separately. |
| Missing | Keep unsupported, omitted, empty, stale, invalid and conflicting readings distinct. A required gap withholds the strict comparison. Report optional gaps and unavailable groups. No numerical default is justified here. |
| Override | A verified user observation needs the same lineage and timing. A hypothetical replacement carries a separate scenario ID, author, reason and timestamp. Retain the original and never raise observed coverage or hide a confirmed default. |

Use the [bond inventory](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/370#issuecomment-7715554877)
for terms (#382), timestamped books (#375), contractual and actual flows (#376),
gross yield (#383) and sensitivities (#384). Convert percent of current par
to clean cash exactly once, then add settlement accrued interest to obtain
dirty cash. Keep quote currency and lot units separate. An account posting
does not establish the issuer's payment date. A pending payment remains
unresolved. A paid installment can support current status only after
reconciling all obligations due by the cutoff.

`higher`, `lower`, `worse` and `yes` identify the hypothesized risk-increasing
side. Test conditional categories by scenario without imposing a lexical order.
Treat the calibration column as a data requirement. Fit within training dates,
matching currency, issuer type, rating scale, structure and tenor. Use adjusted
returns for price risk, positive book sides for relative width and the actual
requested exit size for depth. Reject a crossed book or unknown size. For FX,
compare each principal, coupon and settlement currency to the explicit reference
currency. Enable `fx_exposed` for unhedged mismatches. Missing currency terms
leave applicability unresolved.

## Matched connectors

[The fixture](factors.py) uses one synthetic security and one vintage.
`EXAMPLE_CONTEXT` and `RAW_INPUTS` apply to both connectors. `FULL` and `SPARSE`
cover the same eight fields in this comparison. Both include `REQUIRED`.
Select the applicable slice of `CORPORATE.Candidates()` before checking values.
`FactorInput.Allowed()` filters provenance only. A gap remains a gap even
when its field is eligible.

| Observation | Full connector | Sparse connector |
| --- | --- | --- |
| Shared terms | RUB 1,000.00 par, clean quote 94.277% | Identical, RUB 942.77 clean cash |
| Issuer grade | Agency A, national scale, grade A | Same agency action transported unchanged |
| Issue grade | BBB on the same scale | Empty list, no observation |
| Median turnover | RUB 123,456.78 per session | Unsupported |
| Provider assessment | HIGH, incorporating an agency input | Omitted |

An unchanged agency action keeps the agency as its origin. Propagate
`broker_opinion` through **every** derived input containing a proprietary
judgment. Exclude such readings from independent inputs and the opinion block
from the independent denominator. Unknown lineage is ineligible. In the
augmented comparison retain the provenance and test it separately.
[T-Bank's app stars](https://www.tbank.ru/invest/help/educate/high-risk/about/high-yield-bonds/)
combine ratings, liquidity and analyst views. Keep API risk level, app stars,
[liquidity flags](https://developer.tbank.ru/invest/services/instruments/faq_instruments)
and margin requirements distinct. A margin rate is outside this register.

`SOVEREIGN` excludes corporate financials and corporate issuer grades.
Separate issue grades can still apply. `EQUITY` demonstrates a listed instrument
with required market and liquidity groups and no bond fields. These profiles
illustrate applicability. Failure to supply required data cannot change a
profile into another instrument class.

## Comparable yield premium

`SovereignPremiumBp()` compares gross annual effective yields in percentage points.
Multiply the difference by 100 for basis points. Use a single sovereign market,
currency, valuation date, settlement date and ACT/365 basis. This control only
covers fixed, nominal, option-free bullets. Use verified same-vintage sovereign
YTMs at the target residual days or linearly interpolate between adjacent
comparable maturities. Check freshness and comparable terms before supplying
the grid. The control rejects duplicate tenors, mixed conventions, options
and extrapolation. Without a match or bracket, report unavailable.
Keep coupon rate and quoted book width out of the yield difference. A bond
paying 210 on 1,000 par in one year at a dirty price of 1,100 yields 10%.
Against a 10% sovereign YTM the premium is zero. A zero coupon bought at 800
and redeemed at 1,000 in one year yields 25%, a 1,500 bp premium.

The [MOEX zero curve](https://www.moex.com/a3642) uses continuously compounded
spot rates. Before using it with coupon debt, discount the target cash flows
at the corresponding sovereign spot rates, then solve for the comparable
annual effective yield at that price. Preserve the curve vintage and
constituents. A raw spot rate is ineligible as a coupon YTM. The
[four-bond demonstration](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/386#issuecomment-7717456529)
uses a single OFZ proxy and illustrative zero sovereign spreads. Reproduce
that convention separately without substituting it for a missing benchmark.

## Overlap controls

The register's `overlap` labels identify shared economic channels. Do not
award each label a separate weight.

| Pair | Control |
| --- | --- |
| Duration and maturity | Test remaining maturity alone, modified duration alone and one shared horizon budget. [Reset and exercise terms](https://syndication.finra.org/content/duration-what-interest-rate-hike-could-do-your-bond-portfolio) can change sensitivity at equal maturity. |
| Liquidity and yield premium | [Dick-Nielsen, Feldhütter and Lando (2012)](https://doi.org/10.1016/j.jfineco.2011.10.009) found that illiquidity contributed more to US corporate spreads during the crisis. Retest within local maturity and credit cohorts, including stress periods. |
| Agency and broker grades | Deduplicate the same agency release across providers. Test agency-only, broker-only and both under one budget. Hold broker grades out of independent calibration and evaluation inputs. |

Use `RankDependence()` on paired, explicitly normalized inputs within each
matched cohort and regime. Report pair counts and losses to missingness.
Constant or fewer than three pairs give no estimate. Repeat with one issuer
per block and report uncertainty in #393. For each pair, `ProxyControl()`
assigns equal budgets to declared channels and splits each budget among
the distinct proxies in that channel. Compare each proxy alone, both together
and a repeated copy of the same canonical observation. Reject conflicting
copies. Admit both only after held-out
incremental value, robustness and coverage have been evaluated. The
[offline controls](../../tools/test_bond_factors.py) illustrate these checks
on synthetic data. They cannot establish an empirical advantage.
