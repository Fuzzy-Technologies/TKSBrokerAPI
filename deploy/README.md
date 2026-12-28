[![TKSBrokerAPI — The Trade Automation Platform](https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/media/TKSBrokerAPI-Logo-neon.png)](https://fuzzy-technologies.com/TKSBrokerAPI-Overview/)

# TKSBrokerAPI 2.0

**[English guide](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/guide.md) · [Руководство на русском](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/ru/guide.md) · [Image tags](https://hub.docker.com/r/tim55667757/tksbrokerapi/tags) · [GitHub](https://github.com/Fuzzy-Technologies/TKSBrokerAPI)**

TKSBrokerAPI is an open-source Python platform for trading automation and portfolio analytics with T-Invest. Use the same Docker image to inspect an order book from the command line, run a Python strategy or turn a saved portfolio snapshot into a report.

## Quick start

```sh
docker pull tim55667757/tksbrokerapi:latest
docker run --rm --network none tim55667757/tksbrokerapi:latest --version
docker run --rm --network none tim55667757/tksbrokerapi:latest --help
```

The image runs `tksbrokerapi` as a non-root user. Pass CLI options directly after the image name.

## Try a sale without a broker account

**How much of a 500 RUB profit would you keep after fees?** In this example you hold 80 shares and consider selling 50 at 110 RUB each. The Python API uses one synthetic snapshot for both the portfolio value and the sale estimate.

Save [portfolio_exits.py](https://raw.githubusercontent.com/Fuzzy-Technologies/TKSBrokerAPI/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/examples/portfolio_exits.py) in an empty folder. Open Bash or PowerShell in that folder and run the example with networking disabled. Docker mounts only the example file, read-only.

```sh
docker run --rm --network none --mount "type=bind,source=${PWD}/portfolio_exits.py,target=/demo.py,readonly" --entrypoint python tim55667757/tksbrokerapi:latest -I /demo.py --overview --en
```

```text
Portfolio NAV 8800 RUB
Hypothetical sale of 50 shares at 110 RUB
Broker P&L 500 RUB
Pre-tax estimate 495 RUB
```

The purchase fee was 2 RUB and the estimated sale fee is 3 RUB. That leaves **495 RUB before tax**. Replace `--en` with `--ru` for Russian output.

## Explore the T-Invest sandbox

Set `TKS_SANDBOX_TOKEN` in your shell before running these commands. Docker passes its value from the environment. The first command lists your practice accounts. The second requests five levels of the GAZP order book.

```sh
docker run --rm -e TKS_SANDBOX_TOKEN tim55667757/tksbrokerapi:latest --sandbox --accounts
docker run --rm -e TKS_SANDBOX_TOKEN tim55667757/tksbrokerapi:latest --sandbox --ticker GAZP --price --depth 5
```

**Keep `--sandbox` on every practice command.** The CLI defaults to the live environment. Neither example places an order. See [Sandbox accounts](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/sandbox-lifecycle.md) to add virtual funds or manage practice accounts.

## Build your workflow

- **Can the order book fill my order?** [Estimate depth and slippage](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/order-book-depth.md) and see how many lots remain uncovered.
- **How much can I sell?** [Check available units and estimate proceeds](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/portfolio-exits.md) after reservations and fees.
- **When is the next coupon due?** [Compare bond cash flows and yields](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/bond-reports.md).
- **Can I reproduce a report tomorrow?** [Replay a saved snapshot](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/docs/overview.md) and export Markdown, JSON or Excel without another broker request.

---

[**Fuzzy Technologies**](https://fuzzy-technologies.com/TKSBrokerAPI-Overview/) · [PyPI](https://pypi.org/project/tksbrokerapi/) · [Release notes](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/releases) · [Report an issue](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues) · [Apache 2.0 license](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/7ec4233098e2aea8b3783347a36fd89e53ffe248/LICENSE)
