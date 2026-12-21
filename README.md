![TKSBrokerAPI — The Trade Automation Platform](docs/media/TKSBrokerAPI-Logo-neon.png)

# TKSBrokerAPI

**Check your portfolio in the terminal. Automate your strategy in Python.**

**TKSBrokerAPI 2.0** · [User guide](docs/guide.md) · [Release notes](CHANGELOG.md) | [Руководство](docs/ru/guide.md) · [История изменений](docs/ru/CHANGELOG.md)

**Try 2.0 with your AI agent** · [Copy the demo prompt](docs/guide.md#ai-agent-quickstart) · [Промпт для ИИ-агента](docs/ru/guide.md#быстрый-старт-с-ии-агентом)

**1.6.287** · [English 1.x guide](docs/1.x/README.md) · [Python API 1.x](https://fuzzy-technologies.com/TKSBrokerAPI/docs/tksbrokerapi/TKSBrokerAPI.html) · [Руководство 1.x на русском](docs/1.x/README_RU.md)

TKSBrokerAPI is an open-source Python trading platform and CLI from [Fuzzy Technologies](https://fuzzy-technologies.com/TKSBrokerAPI-Overview/). With one command you can see your holdings, their current value and which orders are still open. Planning next month's cash flow? Build a [bond payment calendar](docs/1.x/README.md#build-a-bond-payment-calendar) to see when coupons are due and how much to expect in each currency.

We built TKSBrokerAPI alongside [our own trading algorithm](https://fuzzy-technologies.com/articles/2025-05-13-trading-algorithm-history/). Every strategy we tried needed the same things from the broker, from price history and lot sizes to the status of an order. The platform handles those requests so you can focus on the rules your bot follows.

Start with historical prices in a notebook, explore the data in pandas or export it to a spreadsheet. When you're ready to automate a rule, compare the [step-by-step Python example](docs/examples/scenario1.py) with the [same strategy written as a class](docs/examples/scenario1a.py). Both scripts can place orders. Start with the [2.0 sandbox walkthrough](docs/guide.md#first-sandbox-session).

## Get started with 2.0

The T-Invest connector reads your portfolio through a provider-neutral interface. Use one snapshot to build several reports without querying the broker again. The architecture brief describes the planned scope for additional connectors and trading workflows.

Use Python 3.14 or 3.15 in a separate environment. Follow the [installation instructions](docs/guide.md#getting-started). Read the [migration guide](docs/migration.md) ([Русский](docs/ru/migration.md)) and the [architecture brief](docs/architecture.md). Contributors changing public behavior should follow the [2.x compatibility policy](docs/compatibility-policy.md) and test the migration path.

Try the [offline portfolio example](docs/examples/portfolio_exits.py). From the root of the matching checkout, run `python docs/examples/portfolio_exits.py --overview --en`. The synthetic portfolio is worth 8,800 RUB. Selling 50 shares in this scenario would earn 495 RUB after commissions and before tax. This example needs no token.

## Quick start for 1.6.287

[1.6.287](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases/tag/1.6.287) works with T-Invest. Use a fresh **Python 3.12 or 3.13** environment and an empty working directory.

```sh
python -m pip install tksbrokerapi==1.6.287
tksbrokerapi --version
```

For **1.6.287 only**, set `TKS_API_TOKEN` to a [T-Invest sandbox token](docs/1.x/README.md#sandbox) in a separate shell or IDE profile. **TKSBrokerAPI 2.0** reads `TKS_SANDBOX_TOKEN` for the sandbox and reserves `TKS_API_TOKEN` for live access. Include `--sandbox` on every sandbox command in either version. The CLI defaults to live.

```sh
tksbrokerapi --sandbox --accounts --output sandbox-accounts.md
```

Open `sandbox-accounts.md`. An empty table means the sandbox returned no accounts for this token. You can still look up an instrument in Python without an account ID.

```python
from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer

client = TinkoffBrokerServer(token=None, sandbox=True)
client.ticker = "SBER"
instrument = client.SearchByTicker()

if instrument:
    print(instrument["ticker"], instrument["name"], instrument["lot"])
```

To see a portfolio, set `TKS_ACCOUNT_ID` to an open **sandbox** account ID from the table. The next command prints the report and saves it to `portfolio.md`.

```sh
tksbrokerapi --sandbox --overview --output portfolio.md
```

[PyPI](https://pypi.org/project/tksbrokerapi/1.6.287/) · [Docker image](https://hub.docker.com/r/tim55667757/tksbrokerapi/tags?name=1.6.287) · [More CLI examples](docs/1.x/README.md#usage-examples)

## Quick start for AI agents on 1.6.287

Give your agent the following task in the environment you prepared above.

> Check that `tksbrokerapi --version` reports 1.6.287. Use a fresh working directory.
> If a sandbox token is already configured in `TKS_API_TOKEN`, run only
> `tksbrokerapi --sandbox --accounts --output sandbox-accounts.md`.
> Report the version, account count and report path. Keep tokens, account IDs and logs private.
> If setup is incomplete or a command fails, stop and explain what is missing.
> Do not create accounts, submit orders or connect to live trading.

[Follow the roadmap on GitHub Milestones](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/milestones)
