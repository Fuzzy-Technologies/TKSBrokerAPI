# Bond disclosure source register

The packaged `bond-source-register-v1.json` is the canonical source policy for
deterministic bond enrichment. The table below is generated from that file and
checked in the offline test suite. It records publication channels, not a claim
that every document exists or applies to every security.

Routing uses explicit filing, offering and venue jurisdictions. Issuer domicile
is supporting evidence. An ISIN prefix or a broker country flag does not select
a legal regime. Public, exempt, missing and unrouteable offerings remain distinct
outcomes. A missing filing never means that contractual terms do not exist.
An exempt notice is returned only when the caller's named exemption exactly
matches a reviewed `exemption_routes` entry; for example, Rule 144A is not
silently treated as a Regulation D Form D route.

`automated` means that the reviewed official policy explicitly permits the
defined access route subject to its recorded constraints. `manual_only` means a
user may import an official local file and its hash. `restricted` blocks an
automated reader and raw content from redistributable fixtures. Public viewing
alone is not treated as permission for automation, retention or redistribution.

## Reviewed matrix

<!-- BEGIN GENERATED SOURCE MATRIX -->
| Key | Jurisdiction | Role | Documents | Access | Rule / edition | Review before | Owner |
| --- | --- | --- | --- | --- | --- | --- | --- |
| `ru.cbr.securities-register` | RU | official_authority | identity, registration, denomination, issuer_identity | manual_only | [Bank of Russia securities register publication](https://www.cbr.ru/registries/rcb/reestr-cb/) · Register interface and dated full archives reviewed 2026-12-19 | 2027-06-19 | bond-source-policy |
| `ru.issuer.official-disclosure` | RU | issuer | programme, issue_decision, placement_terms, prospectus, supplement, rights_notice | manual_only | [Issuer publication path identified for the dated Positive Technologies control](https://group.ptsecurity.com/ru/disclosure/#emission) · Publication path reviewed 2026-12-19; applicability remains document-specific | 2027-03-19 | bond-source-policy |
| `ru.moex.primary-venue` | RU | primary_venue | listing_identity, coupon_schedule, amortization_schedule, offers, venue_status | manual_only | [MOEX ISS publication for the addressed security and market board](https://iss.moex.com/iss/securities/RU000A10AHJ4.json?iss.meta=off) · ISS routes and pagination reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
| `ru.cbr.benchmark-fixings` | RU | official_authority | benchmark_fixing, benchmark_history | manual_only | [Bank of Russia key-rate history](https://www.cbr.ru/hd_base/KeyRate/) · Public history route reviewed 2026-12-19 | 2027-06-19 | bond-source-policy |
| `ru.rating-agency.release` | RU | vendor | issue_rating, issuer_rating, rating_scale, rating_outlook | restricted | [Agency publication and methodology for the named rating subject](https://raexpert.ru/releases/2026/jun11d) · Positive Technologies control release reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
| `us.sec.edgar-public-filings` | US | official_authority | registration_statement, base_prospectus, prospectus_supplement, final_terms, periodic_report | automated | [Securities Act registered offering and EDGAR public filing access](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) · EDGAR API and fair-access pages reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
| `us.sec.edgar-exempt-notices` | US | official_authority | exempt_notice | automated | [Regulation D and Securities Act Section 4(a)(5) Form D notice](https://www.sec.gov/resources-small-businesses/exempt-offerings/filing-form-d-notice) · SEC exempt-offering guidance reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
| `eea.esma.prospectus-register` | EEA | official_authority | prospectus, base_prospectus, registration_document, final_terms, supplement, translation | manual_only | [Regulation (EU) 2017/1129 Articles 1, 8, 21 and 25](https://registers.esma.europa.eu/publication/searchRegister?core=esma_registers_priii_documents) · Interactive Single Rulebook and register reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
| `eea.home-nca-or-issuer` | EEA | issuer | prospectus, final_terms, supplement, incorporated_document | manual_only | [Regulation (EU) 2017/1129 Article 21 publication route](https://www.esma.europa.eu/publications-and-data/interactive-single-rulebook/prospectus-regulation/article-21-publication) · Article 21 text reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
| `uk.fca.national-storage-mechanism` | UK | official_authority | prospectus, supplement, final_terms, regulated_announcement | manual_only | [FCA PRM and National Storage Mechanism publication](https://www.fca.org.uk/markets/primary-markets/regulatory-disclosures/national-storage-mechanism) · PRM effective 2026-01-19 and NSM page updated 2026-10-23, reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
| `uk.issuer-or-pip-publication` | UK | issuer | prospectus, final_terms, supplement, exemption_summary | manual_only | [FCA PRM 1.4 prospectus requirement and exemptions; PRM 9.5 publication](https://handbook.fca.org.uk/handbook/prm1) · FCA Handbook text effective 2026-01-19, reviewed 2026-12-19 | 2027-03-19 | bond-source-policy |
<!-- END GENERATED SOURCE MATRIX -->

## Replay and imports

`LoadBondSourceRegister()` validates version, duplicate JSON keys, stable source
keys and unique fallback order. `RouteBondDisclosures()` returns an explicit
outcome and never performs acquisition. `ReadAutomatedSource()` calls an injected
reader only after the access mode and review deadline pass. Manual and restricted
sources fail before the reader is invoked.

`ImportOfficialBondDocument()` accepts a regular local file, verifies its
caller-supplied SHA-256 and returns a metadata-only receipt. It neither copies
the source into the repository nor makes the bytes redistributable. Later
adapters must retain the exact source key, locator, hash and policy edition in
the field-level evidence contract.

## Scope

This register is a technical acquisition policy, not legal advice. It does not
decide which prospectus exemption applies, prove completeness, rank securities,
perform pricing or access brokerage accounts. A rule or site change after its
review deadline stops routing until the policy is reviewed again.
