# Migrate from TKSBrokerAPI 1.6 to 2.0

[Русский](ru/migration.md) · [2.0 user guide](guide.md) · [Historical 1.6 guide](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/02253bda1dd22bcb018b9891181059ade53ebc50/README_EN.md) · [Release notes](../CHANGELOG.md)

![Target 2.x architecture. Strategies request data through connectors and reports use a snapshot.](media/TKSBrokerAPI-architecture.svg)

The diagram shows the target design. Start with the portfolio workflow. A connector maps the broker response to a snapshot. Your strategy and reports can then use the same positions without parsing T-Invest fields or fetching the portfolio again.

Explore the [2.0 Python API](../tksbrokerapi) for this revision. To build both editions of the reference, run these commands from the repository root in a Python 3.14 or 3.15 virtual environment.

```sh
python -m pip install -r requirements-dev.txt
python tools/PDocBuilder.py
```

Open `.artifacts/api-reference/tksbrokerapi.html` in your browser.

Keep your 1.6 environment intact. Run the 2.0 examples in a separate environment with the matching version of the package. It includes the portfolio connector, settings, projections, serializers and renderers. Compare account scope, instrument IDs and quantities before switching your reports.

## What changes

The [2.x compatibility policy](compatibility-policy.md) defines the labels used here and in the release notes.
The [legacy guide inventory](compatibility-policy.md#legacy-guide-inventory) maps the original English and Russian sections to proposed 2.0 topics for review.

| Status | Impact and action |
| --- | --- |
| Breaking | Update scripts for the [CLI exit codes](exit-codes.md). Reconcile unresolved writes (`64`) before any further action. |
| Breaking | The 2.0 build requires Python 3.14 or later. Use 3.14 or 3.15 for this checkout. Keep 1.6 on 3.12 or 3.13. |
| Breaking | [Configure the sandbox token](#sandbox-credentials) as `TKS_SANDBOX_TOKEN` in 2.0. Keep `TKS_API_TOKEN` for live access. Replace `token=""` with `token=None` or omit the argument. |
| Breaking | Only an omitted market order size defaults to one lot. For market, limit and stop orders, pass a built-in Python `int` from 1 through `2**63 - 1`. Explicit `None`, booleans and floats fail. Invalid sizes trigger a warning and prevent submission. Python raises `ValueError` and the CLI exits with a nonzero status. |
| Breaking | In classic `Overview()`, bond stop `currentPrice` is clean cash per bond. A quote of 97.5 on nominal 800 gives 780. Check `percentChanges is not None` before using the difference. Futures retain cash `profit` with `percentProfit=None` because the portfolio lacks an invested capital amount. |
| Breaking | File logging is opt-in. Use `--log-file PATH` for one command. In Python, save `handler = UniLogger.EnableLogger(path)` and call `UniLogger.DisableLogger(handler)` when finished. |
| Changed | The history updater logs one outcome per ticker and totals for each cycle to the console and optional `--log-file`. Only a cycle that updates every CSV is `completed`. Empty responses leave files untouched. A partial or failed cycle keeps the schedule running. Ctrl+C stops it normally, so check the cycle log for the result. |
| Breaking | The CLI reads `--buy-limit` and `--sell-limit` lot counts as integers and prices as decimal text. Change a lot argument such as `1.0` to `1`. Check the instrument’s price step. Prices outside a known grid fail validation. |
| Breaking | Check the [fill and protection policy](order-prices.md#choose-how-to-handle-missing-fill-details) before continuing after incomplete or contradictory fill evidence. |
| Breaking | `FastBBands` and `FastPSAR` preserve the pandas Series index. Use `.iloc` for positional access. When both inputs are Series, `FastPSAR(high, low)` returns `None` if labels or their order differ. Check `high.index.equals(low.index)` before pairing candles. |
| Breaking | In 1.6, `DetermineDecimalPrecision` sampled prices at random. In 2.0, `sampleSize` sets the batch size. A rare price anywhere in the input can increase the displayed precision. Set `maxDigits` to cap the number of decimal places. |
| Compatible | Import `TInvest` alongside `TinkoffBrokerServer` and use `ReadPortfolio()` to retrieve a normalized portfolio in one call. |
| Compatible | Run `tksbrokerapi overview snapshot.json` offline on a [saved overview snapshot](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/08e0e0e4dde225e522d33b6734c81bc169fc2fac/docs/overview.md#read-and-export-a-saved-snapshot). The classic `--overview` still requests account data. |
| Compatible | For close sizing, use `Overview()` position field `availableLots`. It counts whole lots available after active reservations and custody checks. Missing or inconsistent evidence can prevent a close. Refresh the portfolio and reconcile pending orders before retrying. |
| Compatible | The `TinkoffBrokerServer` import, `RequestPortfolio()` dictionary, `tksbrokerapi` command, `--help`, `--version` and `--sandbox` remain available. Run `tksbrokerapi --help` to inspect the installed CLI offline. |

### Sandbox credentials

In 1.6 a sandbox launcher used `TKS_API_TOKEN`. In your **2.0** shell, IDE, CI job or scheduled history update, supply the sandbox credential as `TKS_SANDBOX_TOKEN`. Remove any assignment that copies it into `TKS_API_TOKEN`. Leave the live token unchanged. For the YAML examples, update existing `secrets.yaml` files from `userToken: ""` to `userToken: null`.

The read-only check is the same in both versions. Run it in the appropriate environment only if you intend to contact the sandbox.

```sh
tksbrokerapi --sandbox --accounts
```

Expect a list of virtual accounts, which may be empty. In 2.0, a missing or blank sandbox variable produces a nonzero exit naming `TKS_SANDBOX_TOKEN` before any request, even with a live token present. Use `--help` and `--version` offline without credentials.

The CLI and `TinkoffBrokerServer` default to live. Choose the sandbox explicitly with `--sandbox` or `TinkoffBrokerServer(sandbox=True)`, including for the initial catalogue download. `TInvest` always requires an explicit mode. Neither token variable changes the mode.

A valid `--token` or `token=` overrides the selected variable for that call only. Remove `--token ""` from wrappers. An empty or malformed override stops the call before any request. Python checks only the supplied `environ` mapping, even `{}`, or the process environment if no mapping is supplied.

See [Sandbox accounts](sandbox-lifecycle.md) for verified account selection, funding and closure in Python and the CLI.

### Check a CLI wrapper offline

In 2.x, `tksbrokerapi --connectors` prints the installed connector profiles as JSON without a token or network access. `tksbrokerapi --connectors --sandbox` still lists both T-Invest environments. Select the live profile with `tksbrokerapi --connectors --provider t-invest` or the sandbox profile with `tksbrokerapi --connectors --provider t-invest --sandbox`.

The profiles list low-level connector operations. Account permissions remain unknown. The `TInvest` client also provides order controls and [sandbox account management](sandbox-lifecycle.md).

For an offline example, run `tksbrokerapi guide --provider t-invest --sandbox portfolio --text`. Omit `portfolio` for the directory or `--text` for versioned JSON. Check `status` even on exit 0. A known operation can be unsupported in the selected environment. The guide leaves account permissions unknown and never runs a displayed example. Check the effect before using one. The `valuation` calculation runs locally, `funding` changes a sandbox balance, and `order` with `--live` describes a real order submission.

Run this parser check in each environment. It never submits an order. Expect `[1.0, 12.5]` on 1.6 and `['1', '12.50']` on 2.0. Use the latter input strings directly in a wrapper to preserve decimal precision.

```python
from unittest.mock import patch

from tksbrokerapi.TKSBrokerAPI import ParseArgs

with patch("sys.argv", ["tksbrokerapi", "--buy-limit", "1", "12.50"]):
    print(ParseArgs().buy_limit)
```

In 1.6.287, `TinkoffBrokerServer.ParseOrderParameters()` appeared in the generated reference but always returned `None`. The 2.x API omits this stub. Neither version supports `--buy-limit-order-grid` or `--sell-limit-order-grid`. For a single limit order, use `--buy-limit` or `--sell-limit` as in the parser check above.

In 2.0, `--search` and `-s` continue to accept case-insensitive regular expressions. Use `--search-literal 'A.B'` for a literal substring. Choose one search option per command. An invalid expression for a selected search exits with status `2` before the CLI opens a client. In Python, use `Main(search_literal="A.B")` or pass `re.escape(text)` to `SearchInstruments()`. `Main(search=...)` returns `2` for an invalid expression.

## Before · Read the 1.6 response

Run this block separately. The mock supplies the broker response without constructing a client or refreshing the instrument catalogue. The legacy import can create a log in the working directory.

```python
from unittest.mock import Mock

from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer
from tksbrokerapi.TradeRoutines import NanoToFloat

client = Mock(spec=TinkoffBrokerServer)
client.RequestPortfolio.return_value = {"positions": [{
    "instrumentUid": "demo-share", "instrumentType": "share",
    "quantity": {"units": "12", "nano": 500_000_000},
}]}
row, = client.RequestPortfolio()["positions"]
assert NanoToFloat(**row["quantity"]) == 12.5
```

## After · Read a 2.0 snapshot

For a strategy that only needs holdings, use the public `TInvest` client. Set `TKS_SANDBOX_TOKEN` and assign an accessible virtual account ID to `account`. This example contacts the sandbox. For an offline rehearsal, skip to the next section.

```python
from tksbrokerapi.TKSBrokerAPI import TInvest

with TInvest(sandbox=True, accountId=account) as trader:
    portfolio = trader.ReadPortfolio()
```

Construction and context entry perform no I/O. The first read verifies the account through `GetAccounts` and binds it for this context. Exit closes the connection even on failure. You can still use `portfolio.positions` afterwards. Each `quantity` counts instrument units. An empty portfolio has no rows.

An explicit `accountId` wins over `TKS_ACCOUNT_ID` in a supplied `environ=env` mapping. The facade does not read the account ID from the process automatically. A stale ID fails without substitution. For token-only discovery use `TInvest(sandbox=True)`. After the first read, inspect `trader.Selection.status` and the masked `trader.Selection.notice`. On failure, catch `AccountSelectionError` from `tksbrokerapi.account_discovery` and inspect `error.selection`. An unverified directory blocks the portfolio request. Start a new context to retry.

The classic CLI checks `--account-id`, then the process variable `TKS_ACCOUNT_ID`, then the accounts visible to the token. Full and read-only access count equally. With neither selector, a synthetic `tksbrokerapi --sandbox --overview` behaves as follows.

| Open and accessible | stderr | stdout |
| --- | --- | --- |
| Zero | `No accessible open account matches the request.` | No report |
| One | `Auto-selected account ***101. Only one open account is accessible with this token.` | Normal report output |
| Several | `Multiple accounts are accessible. Run --accounts and specify --account-id or TKS_ACCOUNT_ID.` | No report |

Selection errors exit with `6` for an invalid local choice or a [connector code](exit-codes.md) for a failed read. No prompt reads stdin. The same selection applies to all classic Overview variants, `--deals`, `--limits` and `--user-info`. The latter reads margin data only for the selected account. `--accounts` remains list-only. Automatic selection never authorizes a trade. Offline snapshot rendering needs no discovery.

### Try the connector offline

Run the next two blocks in order. Both use a synthetic account and require no network or credentials. The connector binds the provider, environment and native account ID. The application supplies the transport factory.

```python
from decimal import Decimal
from unittest.mock import Mock

from tksbrokerapi.configuration import Settings
from tksbrokerapi.connectors.contract import READ_PORTFOLIO, AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio

settings = Settings.Resolve(environ={"TKS_ACCOUNT_ID": "demo"})
assert settings.account_id is not None
account = AccountRef("t-invest", Environment.SANDBOX, settings.account_id)
config = SessionConfig(account, "https://fixture.invalid")
transport = Mock(spec_set=["Post", "Close"])
transport.Post.return_value = {"accountId": "demo", "positions": [{
    "instrumentUid": "demo-share", "instrumentType": "share",
    "quantity": {"units": "12", "nano": 500_000_000},
}]}
with OpenTInvestPortfolio(config, lambda _: transport) as session:
    assert session.Supports(READ_PORTFOLIO)
    snapshot = session.Invoke(READ_PORTFOLIO, None)

position, = snapshot.positions
assert position.quantity == Decimal("12.5") and position.lots is None
transport.Post.assert_called_once()
transport.Close.assert_called_once()
```

The connector returns a `PortfolioSnapshot` with a UTC observation time and an immutable tuple of positions. Quantities are exact instrument units. Missing lots remain unknown. A portfolio alone cannot establish how much is available to sell.

## Advice service charges in Deals

`Deals()` reports `OPERATION_TYPE_ADVICE_FEE` in `serviceCom`. Move lookups for this charge from `brokerCom` to `serviceCom`. In the Markdown and HTML reports, read the **Service commissions** column.

## Export the same observation

Replace code that parses a formatted report with a selection of named fields. Render the result twice after closing the session.

```python
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import DeserializeProjection, SerializeProjection
from tksbrokerapi.projections import QueryRows, View

view = QueryRows(
    View.PORTFOLIO, snapshot.positions,
    lambda p: {"namespace": p.instrument.primary.namespace, "id": p.instrument.primary.value,
               "units": p.quantity, "lots": p.lots},
    context={"provider": account.provider, "environment": account.environment,
             "observed_at": snapshot.observed_at},
)
reports = Renderers(SerializeProjection)
wire = reports.Render(view, "json")
assert DeserializeProjection(wire)["data"]["rows"][0]["units"] == Decimal("12.5")
assert "demo-share" in reports.Render(view, "console")
transport.Post.assert_called_once()
```

The JSON envelope has its own schema version. Use the decoder for exact decimals. Keep consumers of raw 1.x dictionaries separate until they understand the new fields.

This example exports a `portfolio` projection. The offline overview requires a separate `overview_snapshot` with source IDs, reservation data, position values and an independently observed NAV. A `PortfolioSnapshot` alone cannot supply all these fields. Run the saved snapshot example linked above in an empty directory without credentials.

To combine Overview and an exit estimate from one observation, run `python docs/examples/portfolio_exits.py --overview --en` from a checkout with the matching package installed. The example replays a serialized synthetic snapshot and prints a NAV of 8,800 RUB and an estimated pre-tax exit P&L of 495 RUB.

## Bond yields

For offline reports, run `python docs/examples/bond_report.py` and `tksbrokerapi bonds bonds.json --instrument-id sample-1 --format markdown` in a clean checkout with the package installed. See the [bond report guide](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/ebfc42b720b45a49257d3faf7cde05f1ebf2dc38/docs/bond-reports.md).

**Breaking in 2.0** · Keep `client.ExtendBondsData(instruments, xlsx=False)`. Read the new columns by name. For example, replace `row["currentYield"]` with `row["yield_to_maturity_pct"]` when you need the effective annual yield. Check `yield_to_maturity_pct_status` first. If it is `unavailable`, inspect `yield_to_maturity_pct_reason` and leave the value missing. Zero and negative yields are valid results.

Pass `settlement=date(2026, 12, 15)` for that settlement scenario. Omission uses the UTC observation date once per request. A settlement date does not retrieve historical prices or infer an exchange settlement cycle. Use `assume_entitled=True` only if you can justify entitlement when an otherwise documented coupon lacks a record date.

For a T-Invest listing, principal-only valuation requires an explicit integer `couponQuantityPerYear` of zero, zero accrued interest in the nominal currency, known future maturity, supported issue flags and a matching complete empty coupon response covering the valuation horizon. A missing frequency or an incomplete response leaves the schedule unavailable. The legacy `Bond` and `GetBondCoupons` inputs omit the contractual annual rate for coupon-bearing issues. When verified terms supply that rate, pass `coupon_rate_pct` to `PriceBond`.

| 1.6 field | Meaning and 2.0 migration |
| --- | --- |
| `sumCoupons`, `periodDays` | All returned coupon amounts per bond and their total period days, including past events. Keep for schedule summaries. |
| `sumLastCoupons`, `lastPayments` | Future coupon cash per bond, then that sum less accrued interest. Both exclude principal. Use dated payments for valuation. |
| `daysToMaturity` | Previously truncated elapsed time. Both this field and `days_to_maturity` now count calendar days from settlement to documented maturity. |
| `couponsYield` | Annualized average over returned periods as a percent of par. Use `coupon_rate_pct` only for a documented contractual annual rate. |
| `currentYield` | Annualized remaining coupon cash less accrual as a percent of clean price. Use `yield_to_maturity_pct` for gross annual effective return including principal. |

**Public data only** · The table and workbook exclude `requiredTests`, `dlongClient`, `dshortClient` and unrecognized provider extensions. The legacy `klong` and `kshort` columns stay blank with `client_terms_reason = "requires_scoped_snapshot"`. These [T-Invest terms](https://developer.tbank.ru/invest/services/instruments/methods) depend on the client. Use an account- and environment-specific [bond snapshot](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/382) for them. The generic `dlong`, `dshort`, `dlongMin` and `dshortMin` ratios remain separate from issuer risk.

Read `placementPrice` in `placement_currency` and `aciValue` in `aciCurrency`. Both amounts are per bond. The workbook stores issue counts longer than 15 digits as text to preserve the exact integer. Excel stores decimal metrics such as `clean_price` and `yield_to_maturity_pct` as numbers rounded to 15 significant digits. The same rule applies to coupon amounts in the separate calendar workbook. Missing values stay blank. Values outside Excel’s numeric range are written as text. Use the Python table for full `Decimal` precision.

**Deprecated in 2.0** · `client.ExtendBondsData(instruments, legacy_estimates=True)` requests both old percentage estimates and emits `DeprecationWarning`. Earliest removal is 3.0. The corrected day count can change `currentYield`. Missing inputs or a zero denominator leave an estimate unavailable. An empty calendar leaves the aggregates missing. Mixed currencies prevent coupon totals. A sum of scheduled amounts cannot establish entitlement.

A quote of 90 means 90% of outstanding par. `clean_price` and `dirty_price` are cash per bond in `nominalCurrency`. Dirty price includes accrued interest. A premium makes `discount_to_par_pct` negative. A supplied entry fee affects `acquisition_outlay` only. In the example below, 1.6 returned 0% on a 900 RUB purchase because there were no coupons. The offline calculation includes 1,000 RUB at maturity after 365 days.

```pycon
>>> from datetime import date
>>> from tksbrokerapi.bond_pricing import PriceBond
>>> from tksbrokerapi.domain.money import Money, Quotation
>>> result = PriceBond(
...     settlement=date(2026, 1, 1), maturity=date(2027, 1, 1),
...     nominal=Money(1000, "RUB"), quote=Quotation(90, "percent"),
...     accrued_interest=Money(0, "RUB"), zero_coupon=True,
... )
>>> print(f"{result.yield_to_maturity_pct:.4f}%")
11.1111%

```

For coupon income, `current_coupon_yield_pct` is the next coupon divided by the clean price, times 100. Read `next_coupon_amount` and `next_coupon_period_days` alongside it. For annual coupon cash divided by clean price in percent, supply `annual_coupon_cash` to `PriceBond` and use `annual_coupon_cash_yield_pct`.

`ShowInstrumentInfo()` (`--info`, `-i`) and the extended workbook (`--bonds-xlsx`, `-b`) use the new measures. `CreateBondsCalendar()`, `ShowBondsCalendar()`, `--calendar` (`-c`) and the calendar in `Overview()` use payment rows. A scheduled coupon does not prove receipt or determine portfolio P&L.

The CLI saves a nonempty calendar as Markdown (`calendar.md` or `--output`). In Python, call `CreateBondsCalendar(extBonds, xlsx=True)` to export the calendar to Excel.

## Application setup and planned work

- For the low-level connector, import `Authentication` from `tksbrokerapi.configuration`. Pass the same environment mapping to `Settings.Resolve` and `Authentication.TInvest(config, environ=env)`. The session environment determines which token variable to use. Obtain headers inside the trusted transport factory. Keep credentials out of exports.
- For another provider, bind the same operation on its session and check `Supports` first. The T-Invest portfolio adapter currently binds only `READ_PORTFOLIO`. Account discovery and order submission are separate capabilities in the [connector plan](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/169).

## Monetary results and NAV

In 2.0 Overview, read `totals.data_complete` for valuation coverage and
`totals.nav_reconciliation` for agreement with broker NAV. The legacy
`totals.complete` still requires coverage and exact equality. Compare the
signed `totals.delta` before using `rounded_nav` and `rounded_known_value`
for display. With complete comparable data, −0.005740 RUB is
`below_minor_unit`, while ±0.01 RUB is a `mismatch`. Missing evidence or
a missing currency rule gives `unverifiable`. Check individual positions
even when the outcome is `exact`.

The versioned `CurrencyRule` uses half-even for final display amounts.
The original values stay exact. Read `rounded` on Overview, exit rows,
trade series and share audits, `rounded_summary` on deals and
`rounded_totals` on bond calendars. An unknown minor unit gives null
display amounts. Posted movements and order validation keep their exact rules.

For [fund forecasts](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/382103bb9ebbd0584eb6c932752277b9b7ccfa56/docs/fund-economics.md), the previous implicit per-unit
step of one billionth is gone. Supply `FundRate.quantum` only for a
prescribed settlement convention. Check `settlement_required` before using
a forecast as an exit. Cost basis uses the currency unit by default.
Supply the actual allocation quantum when it differs or is unknown.
Classic float fields remain compatibility outputs. Use the exact 2.x
fields or original wire postings for further calculations.
