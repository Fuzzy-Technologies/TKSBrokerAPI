![TKSBrokerAPI — The Trade Automation Platform](docs/media/TKSBrokerAPI-Logo-neon.png)

# TKSBrokerAPI 2.0

**How much of your position could you sell right now? What would you keep after fees?**

TKSBrokerAPI is an open-source Python library and command-line tool for T-Invest by [Fuzzy Technologies](https://fuzzy-technologies.com/TKSBrokerAPI-Overview/). Inspect the order book, model a trade and test your strategy in the sandbox. Your bot and your reports can work from the same portfolio snapshot.

[User guide](docs/guide.md) · [Руководство](docs/ru/guide.md) · [Release notes](CHANGELOG.md) · [История изменений](docs/ru/CHANGELOG.md)

## Try 2.0 with your AI agent

**[Copy the English prompt](docs/guide.md#ai-agent-quickstart) · [Скопировать промпт на русском](docs/ru/guide.md#быстрый-старт-с-ии-агентом)**

Give the prompt to an agent that can download files and run Python. It installs the library in a separate environment and walks you through a simulated sale. **No token or broker account required.** With your permission and a configured sandbox token, it can also count practice accounts and check the SBER order book.

## Run the demo yourself

Imagine you own **80 shares** worth **110 RUB** each. What happens if you sell **50**? The [portfolio demo](docs/examples/portfolio_exits.py) uses sample data and never sends an order.

Activate a fresh Python 3.14 or 3.15 virtual environment. Run these commands from the root of a clean 2.0 Git checkout.

```sh
python -m pip install .
python docs/examples/portfolio_exits.py --overview --en
```

| What the demo shows | Calculation | Result |
| --- | --- | ---: |
| Portfolio value before the sale | 80 shares × 110 RUB | **8,800 RUB** |
| Sale proceeds | 50 shares × 110 RUB | **5,500 RUB** |
| Profit before fees | 5,500 RUB proceeds − 5,000 RUB purchase cost | **500 RUB** |
| Profit before tax | 500 RUB − 2 RUB purchase fee − 3 RUB estimated sale fee | **495 RUB** |

## What can your bot do?

| Question | What TKSBrokerAPI gives you |
| --- | --- |
| Can I sell four lots if there are bids for only three? | [Order book depth](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/a2973ee032b6302c560e5d58b4ab8a1b86c8eef6/docs/order-book-depth.md) shows the shortfall and estimates proceeds and slippage for the three visible lots. |
| How much could I earn on a partial sale? | [Exit estimates](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/a2973ee032b6302c560e5d58b4ab8a1b86c8eef6/docs/portfolio-exits.md) compare the broker's profit figure with your estimated profit after commissions. |
| When would a trailing stop trigger? | [Trailing stops](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/a2973ee032b6302c560e5d58b4ab8a1b86c8eef6/docs/trailing.md) track a fixed or volatility-based gap. Your strategy decides whether to place an order. |
| How do two bonds compare? | [Bond reports](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/a2973ee032b6302c560e5d58b4ab8a1b86c8eef6/docs/bond-reports.md) show upcoming coupons and effective yield to maturity when cash flows are available. |
| Can I reproduce yesterday's report? | [Offline reports](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/a2973ee032b6302c560e5d58b4ab8a1b86c8eef6/docs/overview.md) turn a saved snapshot into Excel, Markdown and JSON without another broker request. |
| Can I test the whole workflow with virtual funds? | [Sandbox tools](docs/sandbox-lifecycle.md) let you open and fund a practice account, [test orders](docs/guide.md#trading), check the balance and close the account. |

## From a terminal command to a Python strategy

Explore [instruments and quotes](docs/guide.md#instruments-and-quotes) in the CLI, then use the [Python examples](docs/guide.md#python-walkthroughs) to automate the same workflow. The T-Invest connector feeds a shared data model. Other broker connectors in the diagram are planned.

![The Python API and CLI share portfolio, market, trading and sandbox services. The T-Invest connector supplies data for strategies and reports.](docs/media/TKSBrokerAPI-architecture.svg)

**Start in the [sandbox](docs/guide.md#first-sandbox-session).** Set `TKS_SANDBOX_TOKEN` privately and include `--sandbox` on every sandbox command. The CLI defaults to live access.

[Architecture](docs/architecture.md) · [Migration guide](docs/migration.md) · [Переход на 2.0](docs/ru/migration.md) · [Compatibility policy](docs/compatibility-policy.md) · [Roadmap](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/milestones)

---

**1.6 archive** · [Quick start and guide](docs/1.x/README.md) · [Быстрый старт и руководство](docs/1.x/README_RU.md)
