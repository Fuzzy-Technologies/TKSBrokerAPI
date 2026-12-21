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

Use a separate Python 3.14 or 3.15 environment for the 2.0 package. For a local build, install its wheel in that environment. After publication, use this command to install the latest 2.0 release from PyPI and check its version.

```sh
python -m pip install --upgrade "tksbrokerapi>=2.0,<2.1"
tksbrokerapi --version
```

Keep the 1.6 installation in its original environment. The [migration guide](migration.md#what-changes) lists the intentional compatibility changes.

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

Try [the portfolio and market depth examples](examples/README.md) with an in-memory connector. Both scripts run without a token.

Start with the [offline connector example](migration.md#try-the-connector-offline) and the [export example](migration.md#export-the-same-observation). For an order-capable strategy, read the [step-by-step script](examples/scenario1.py) and [class-based version](examples/scenario1a.py). The archived guides retain the original [Jupyter walkthrough](1.x/README.md#using-in-jupyter-notebook) and [Anomaly Volumes Detector](1.x/README.md#anomaly-volumes-detector) documentation.
