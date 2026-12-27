# TKSBrokerAPI 2.0 user guide

[Русский](ru/guide.md) · [Migration from 1.6](migration.md) · [Release notes](../CHANGELOG.md) · [1.x guide](1.x/README.md)

![Target architecture. Strategies read through a connector and reuse a portfolio snapshot for reporting.](media/TKSBrokerAPI-architecture.svg)

A connector translates the broker response into a portfolio snapshot. A strategy and its reports can reuse the same positions. These examples use the T-Invest connector in TKSBrokerAPI 2.0.

1. [Getting started](#getting-started)
2. [First sandbox session](#first-sandbox-session)
3. [CLI reference](#cli-reference)
4. [Instruments and quotes](#instruments-and-quotes)
5. [Portfolio and exports](#portfolio-and-exports)
6. [Account reports](#account-reports)
7. [Trading](#trading)
8. [History and bonds](#history-and-bonds)
9. [Python walkthroughs](#python-walkthroughs)

## Getting started

In a fresh Python 3.14 or 3.15 environment, install a stable 2.0 wheel from [PyPI](https://pypi.org/project/tksbrokerapi/#files) and check its exact version.

```sh
python -m pip install --only-binary=tksbrokerapi "tksbrokerapi>=2.0,<2.1"
python -c "from importlib.metadata import version; print(version('tksbrokerapi'))"
```

Find the matching version tag in [GitHub Releases](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases) and unpack **Source code (zip)**. Run examples from the unpacked project root. If the wheel or tag is missing, wait for publication.

Keep the 1.6 installation in its original environment. The [migration guide](migration.md#what-changes) lists the intentional compatibility changes.

### AI agent quickstart

Give this prompt to an agent that can download files and run Python. It can show you the [2.0 features](../CHANGELOG.md#tksbrokerapi-20) and run the [portfolio demo](examples/portfolio_exits.py) without a token. The [sandbox checks](#first-sandbox-session) are optional.

```text
Show me TKSBrokerAPI 2.0 in a private folder with a fresh Python 3.14 or 3.15 environment.
Install the stable PyPI wheel with python -m pip install --only-binary=tksbrokerapi "tksbrokerapi>=2.0,<2.1"
Read V with python -c "from importlib.metadata import version; print(version('tksbrokerapi'))"
Require a stable 2.0.N version. Replace {V} with V and unpack the matching release archive.
https://github.com/Fuzzy-Technologies/TKSBrokerAPI/archive/refs/tags/{V}.zip
If the wheel or tag is unavailable, stop and say so. Never substitute a development build.
Use docs/guide.md and CHANGELOG.md to explain liquidity, exit profit and reports.
From the unpacked folder run python -I docs/examples/portfolio_exits.py --overview --en without a token.
Explain the 8,800 RUB portfolio and the 495 RUB pre-tax profit after fees.
Only with my consent and a configured TKS_SANDBOX_TOKEN, run both sandbox reads below.
tksbrokerapi --sandbox --accounts
tksbrokerapi --sandbox --ticker SBER:TQBR --price
No live access, trades or account changes. Keep tokens, IDs, logs and reports private.
Report V, demo results, account count, order book status, errors and skipped checks.
```

## First sandbox session

Set `TKS_SANDBOX_TOKEN` in your private environment before running a sandbox command. Use `--sandbox` on every sandbox CLI command. The CLI defaults to live, and `TKS_API_TOKEN` belongs to the live environment.

```sh
tksbrokerapi --sandbox --accounts
```

A successfully verified list may be empty. Choose an open sandbox account and use `--account-id` for commands that operate on one account. Keep IDs and saved reports private. Follow [Sandbox accounts](sandbox-lifecycle.md) for the account lifecycle.

## CLI reference

Run `tksbrokerapi --help` for the installed options and aliases. The help and version commands work offline. Read the [exit-code reference](exit-codes.md) before calling the CLI from a scheduled job or another program. Redirect stderr separately if you consume report output.

## Instruments and quotes

Use `--list` for the catalogue and `--search-literal` for plain text. A search can return several listings. A quote, a history query or an order requires **one listing matching every supplied identifier**. A ticker can refer to different companies or trading boards.

```text
tksbrokerapi --sandbox --search "^T$"
tksbrokerapi --sandbox -t T:TQBR --price
tksbrokerapi --sandbox -t T:SPBXM --price
tksbrokerapi --sandbox --prices SBER:TQBR GAZP:TQBR T:TQBR T:SPBXM
tksbrokerapi --sandbox --search-literal TCS80A107UL4
```

Write `TICKER:CLASS` without spaces. Both `-t T:TQBR` and `--ticker T --class-code TQBR` select the same listing. In `--prices` the class applies to just one item. The report can show both `T` listings with distinct FIGIs and currencies. Omit the class only if the current catalogue has one match. Even `SBER` and `GAZP` can trade on several boards.

One Sandbox snapshot contained five classes for `T`, six for `SBER` and seven for `GAZP`. In that catalogue, `--prices SBER GAZP T:TQBR T:SPBXM` returns the two `T` rows and exit code `10` when both quotes are available. The CLI names the skipped `SBER` and `GAZP` on stderr. Specify all four classes as shown above to request all four prices.

If the catalogue contains both T-Technologies (TQBR, RUB) and AT&T (SPBXM, USD), `--ticker T` alone exits with code `8`. A table on stderr shows the matching listings and commands to read their order books. Check the name, class, currency and lot size. A conflicting or unknown ID stops the operation even if the ticker is unique. The CLI never prompts for a choice or sends an order on ambiguity. For a shared ticker or FIGI, download history to a separate file for each listing. The headerless CSV cannot identify the original listing, so `--only-missing` refuses to append to it. In `--history-auto-updater` filenames the colon becomes `%3A`, as in `T%3ATQBR_hour.csv`.

In Python, use `client.ResolveInstrument(ticker="T:TQBR")` or `client.ResolveInstrument(ticker="T", classCode="TQBR")`. The SDK also accepts `class_code`. All supplied class values must agree. To repeat a selection, keep the returned `uid` and pass it to `client.ResolveInstrument(uid=uid)`.

**Several listings can share a FIGI.** Their currencies and lot sizes can differ. Use `--search-literal` to check the listings. For automation, pass the instrument UID from the intended broker and environment with `--uid`. Position and asset UIDs identify other entities. If a FIGI or even a ticker and class still match several listings, the CLI shows the candidates. Once the selection is unique, the client uses the listing UID for the order book, entry and protection. Check the class and UID on each report row.

**Zero lot size.** If the broker reports `lot=0`, the catalogue and cache keep the listing, its UID and the original zero. You can still find the listing and request prices for other instruments. The SDK cannot derive lots from a quantity or submit an order for that listing until the broker supplies a positive integer lot size. In `Overview()`, the holding keeps its original quantity. For a zero lot size, `lotSize` and `lots` are `None` and `availableLots` is `0`. If cash has no catalogue entry, the report shows only a lot count supplied by the broker when it agrees with the holding.

The next explicit selector starts a new lookup. A unique ticker key remains available inside its catalogue section. Iterate over `client.iList["Shares"].values()` to see every listing. Version 2 of the cache records the broker endpoint. The first use of an older cache requires a complete refresh.

For `--prices`, `--calendar` and `--bonds-xlsx`, pass a list of identifiers. Check [exit codes](exit-codes.md) and stderr before consuming a file. The SDK records omissions in `client.instrumentIssues`. To export every bond, use `--bonds-xlsx` without arguments. The word `all` is read as a ticker. In saved command profiles use only one of the aliases `--cancel-all` and `--close-all`. The filter `--cancel-all orders` limits the action to orders.

## Portfolio and exports

In Python, `TInvest.ReadPortfolio()` returns a normalized portfolio snapshot. Render multiple reports from one observation to keep their positions consistent. Use `--sandbox --overview` for the classic report from a sandbox account. Use `tksbrokerapi overview snapshot.json` to read a saved `overview_snapshot` offline. The [export walkthrough](migration.md#export-the-same-observation) shows the separate `portfolio` projection and explains what a saved overview requires.

## Account reports

Use `--deals START END` for account operations over a period. In Python, `Deals()` gives the classic view and `QueryDeals()` gives structured rows. `--limits` shows funds available for withdrawal. `--user-info` shows account information, margin status and tariff limits, and `--accounts` lists accessible accounts. Verify the selected account before reconciling its reports.

## Trading

Use integer lots and check instrument price units, tick size and available lots before creating market, limit or stop orders. Broker capabilities determine which operations are available. See [order prices and protection](order-prices.md). Cancellation takes an order ID or stop order ID. Before closing a position, account for active reservations. An unresolved write returns CLI code `64`. Reconcile the broker state before deciding on another action.

## History and bonds

Use `--uid`, `--ticker` or `--figi` with `--history START END` to request OHLCV candles. Set `--output` to keep the result, and check the requested interval and the observations received. For bonds, distinguish a percentage quote from clean cash per bond and from accrued interest. See [bond price units](order-prices.md#bond-prices) before using quotations or comparing a coupon calendar with valuation output.

## Python walkthroughs

[Will the price touch 105 in the next 30 minutes?](timeframes.md) Compare that probability with the chance of finishing at or above 105. The offline example uses two timeframes and shows how to handle a missing observation.

Start with the [offline connector example](migration.md#try-the-connector-offline) and the [export example](migration.md#export-the-same-observation). For an order-capable strategy, read the [step-by-step script](examples/scenario1.py) and [class-based version](examples/scenario1a.py). The archived guides retain the original [Jupyter walkthrough](1.x/README.md#using-in-jupyter-notebook) and [Anomaly Volumes Detector](1.x/README.md#anomaly-volumes-detector) documentation.
