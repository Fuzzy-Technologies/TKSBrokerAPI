# Migrate from TKSBrokerAPI 1.6 to 2.0

[Русский](ru/migration.md) · [Historical 1.6 guide](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/02253bda1dd22bcb018b9891181059ade53ebc50/README_EN.md) · [Release notes](../CHANGELOG.md)

![Target 2.x architecture. Strategies request data through connectors and reports use a snapshot.](media/TKSBrokerAPI-architecture.svg)

The diagram shows the target design. Start with the portfolio workflow. A connector maps the broker response to a snapshot. Your strategy and reports can then use the same positions without parsing T-Invest fields or fetching the portfolio again.

Explore the [2.0 Python API](../tksbrokerapi) for this revision. To build the reference locally, install the development dependencies and run `python tools/PDocBuilder.py` from the repository root. Open `.artifacts/api-reference/tksbrokerapi.html` in your browser.

Keep your 1.6 environment intact. Run the 2.0 examples in a separate environment with the development build. It includes the portfolio connector, settings, projections, serializers and renderers. Compare account scope, instrument IDs and quantities before switching your reports.

## What changes

The [2.x compatibility policy](compatibility-policy.md) defines the labels used here and in the release notes.

| Status | Impact and action |
| --- | --- |
| Breaking | The 2.0 build requires Python 3.14 or later. Use 3.14 or 3.15 for this checkout. Keep 1.6 on 3.12 or 3.13. |
| Breaking | Only an omitted market order size defaults to one lot. For market, limit and stop orders, pass a built-in Python `int` from 1 through `2**63 - 1`. Explicit `None`, booleans and floats fail. Invalid sizes trigger a warning and prevent submission. Python raises `ValueError` and the CLI exits with a nonzero status. |
| Breaking | File logging is opt-in. Use `--log-file PATH` for one command. In Python, save `handler = UniLogger.EnableLogger(path)` and call `UniLogger.DisableLogger(handler)` when finished. |
| Changed | The history updater logs one outcome per ticker and totals for each cycle to the console and optional `--log-file`. Only a cycle that updates every CSV is `completed`. Empty responses leave files untouched. A partial or failed cycle keeps the schedule running. Ctrl+C stops it normally, so check the cycle log for the result. |
| Breaking | The CLI reads `--buy-limit` and `--sell-limit` lot counts as integers and prices as decimal text. Change a lot argument such as `1.0` to `1`. Check the instrument’s price step. Prices outside a known grid fail validation. |
| Breaking | `FastBBands` and `FastPSAR` preserve the pandas Series index. Use `.iloc` for positional access. When both inputs are Series, `FastPSAR(high, low)` returns `None` if labels or their order differ. Check `high.index.equals(low.index)` before pairing candles. |
| Breaking | In 1.6, `DetermineDecimalPrecision` sampled prices at random. In 2.0, `sampleSize` sets the batch size. A rare price anywhere in the input can increase the displayed precision. Set `maxDigits` to cap the number of decimal places. |
| Compatible | Import `TInvest` alongside `TinkoffBrokerServer` and use `ReadPortfolio()` to retrieve a normalized portfolio in one call. |
| Compatible | Run `tksbrokerapi overview snapshot.json` offline on a [saved overview snapshot](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/blob/08e0e0e4dde225e522d33b6734c81bc169fc2fac/docs/overview.md#read-and-export-a-saved-snapshot). The classic `--overview` still requests account data. |
| Compatible | The `TinkoffBrokerServer` import, `RequestPortfolio()` dictionary, `tksbrokerapi` command, `--help`, `--version` and `--sandbox` remain available. Run `tksbrokerapi --help` to inspect the installed CLI offline. |

### Check a CLI wrapper offline

Run this parser check in each environment. It never submits an order. Expect `[1.0, 12.5]` on 1.6 and `['1', '12.50']` on 2.0. Use the latter input strings directly in a wrapper to preserve decimal precision.

```python
from unittest.mock import patch

from tksbrokerapi.TKSBrokerAPI import ParseArgs

with patch("sys.argv", ["tksbrokerapi", "--buy-limit", "1", "12.50"]):
    print(ParseArgs().buy_limit)
```

In 2.1, `--search` and `-s` continue to accept case-insensitive regular expressions. Use `--search-literal 'A.B'` for a literal substring. Choose one search option per command. An invalid expression for a selected search exits with status `2` before the CLI opens a client. In Python, use `Main(search_literal="A.B")` or pass `re.escape(text)` to `SearchInstruments()`. `Main(search=...)` returns `255` for an invalid expression.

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

For a strategy that only needs holdings, use the public `TInvest` client. This example assumes the host already supplies `token` and `account` for the same sandbox session. It makes a sandbox request. For an offline rehearsal, skip to the next section.

```python
from tksbrokerapi.TKSBrokerAPI import TInvest

with TInvest(token=token, accountId=account, sandbox=True) as trader:
    portfolio = trader.ReadPortfolio()
```

All three arguments are explicit. Construction performs no I/O. The context owns the connection and closes it even if the read fails. You can still use `portfolio.positions` afterwards. Each `quantity` counts instrument units. An empty portfolio has no rows. A failed read raises an error and never changes the selected environment.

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

## Application setup and planned work

- The legacy client reads process environment variables. Import `Authentication` from `tksbrokerapi.configuration` for the new connector. Pass an environment mapping explicitly to `Settings.Resolve` and `Authentication.TInvest(config, environ=env)`. Resolve `TKS_API_TOKEN` inside the trusted transport factory. An explicitly empty token fails. Keep credentials out of exports.
- For another provider, bind the same operation on its session and check `Supports` first. The T-Invest portfolio adapter currently binds only `READ_PORTFOLIO`. Account discovery and order submission are separate capabilities in the [connector plan](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/169).
