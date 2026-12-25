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
tksbrokerapi --sandbox --ticker SBER --price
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

Use `--list` to inspect the instrument catalogue. `--search` matches a regular expression across instrument identifiers and names. Use `--search-literal` when the query contains punctuation you want matched literally. Use `--ticker` or `--figi` with `--info` for instrument details, `--price --depth N` for the order book, and `--prices` for a list of tickers or FIGIs. Check lot size and the applicable price unit before using market data in an order.

## Portfolio and exports

In Python, `TInvest.ReadPortfolio()` returns a normalized portfolio snapshot. Render multiple reports from one observation to keep their positions consistent. Use `--sandbox --overview` for the classic report from a sandbox account. Use `tksbrokerapi overview snapshot.json` to read a saved `overview_snapshot` offline. The [export walkthrough](migration.md#export-the-same-observation) shows the separate `portfolio` projection and explains what a saved overview requires.

## Account reports

Use `--deals START END` for account operations over a period. In Python, `Deals()` gives the classic view and `QueryDeals()` gives structured rows. `--limits` shows funds available for withdrawal. `--user-info` shows account information, margin status and tariff limits, and `--accounts` lists accessible accounts. Verify the selected account before reconciling its reports.

## Trading

Use integer lots and check instrument price units, tick size and available lots before creating market, limit or stop orders. Broker capabilities determine which operations are available. See [order prices and protection](order-prices.md). Cancellation takes an order ID or stop order ID. Before closing a position, account for active reservations. An unresolved write returns CLI code `64`. Reconcile the broker state before deciding on another action.

## History and bonds

Use `--ticker` or `--figi` with `--history START END` to request OHLCV candles. Set `--output` to keep the result, and check the requested interval and the observations received. For bonds, distinguish a percentage quote from clean cash per bond and from accrued interest. See [bond price units](order-prices.md#bond-prices) before using quotations or comparing a coupon calendar with valuation output.

## Python walkthroughs

[Will the price touch 105 in the next 30 minutes?](timeframes.md) Compare that probability with the chance of finishing at or above 105. The offline example uses two timeframes and shows how to handle a missing observation.

Start with the [offline connector example](migration.md#try-the-connector-offline) and the [export example](migration.md#export-the-same-observation). For an order-capable strategy, read the [step-by-step script](examples/scenario1.py) and [class-based version](examples/scenario1a.py). The archived guides retain the original [Jupyter walkthrough](1.x/README.md#using-in-jupyter-notebook) and [Anomaly Volumes Detector](1.x/README.md#anomaly-volumes-detector) documentation.
