# Overview from one snapshot

The 1.x `TinkoffBrokerServer.Overview()` entry point retains its own report
structure and file options. New consumers build one normalized observation
and call [QueryOverview](../tksbrokerapi/overview.py). The query performs
no broker calls, calculations from live marks or file writes. Its result
can be passed to any renderer. The original CLI and Python client remain
available during migration.

## Inputs and result

Use the versioned projection codec with name `overview_snapshot` and the
following data fields. Adapters resolve native identifiers and value each
position before this step.

| Field | Contract |
| --- | --- |
| `provider`, `environment`, `account_id`, `observed_at` | One account scope and a timezone-aware observation time. |
| `base_currency`, `nav` | Account currency and independently observed total as a finite Decimal. Explicit null denotes unavailable NAV. This leaves coverage independent and disables reconciliation and weights. |
| `source_ids` | One stable ID per original holding, captured before enrichment. |
| `positions` | One normalized valuation per source ID. Omitted, duplicate and foreign IDs fail the query. |
| `orders`, `calendar` | Optional normalized order and bond-payment rows. Use an empty array for an observed empty result and null for unavailable data. |
| `conflict` | Optional reconciliation status from the market snapshot. |

Each position carries `source_id`, `instrument_id`, `asset`, `currency`,
`quantity`, `reserved_units`, `value` and `metadata_resolved`. Include
`country` as a two-letter code and `sector` where known. Preserve the
reported denomination even when the catalogue cannot identify a country.
Missing classifications enter an explicit `unknown` group. A missing
mark or reservation must never be inferred from other holdings.

Quantity and reservation use instrument units. The all-in base value
includes the reserved portion and any accrued interest exactly once.
Unknown marks leave the affected bucket unpriced. An incomplete valuation
sets `totals.complete` to false. Percentages use the original NAV with
34 significant digits, half even. Nonpositive NAV has no defined weights.
The report does not determine trading availability.

`Positions(snapshot)`, `Totals(positions, nav, base_currency)` and
`Allocation(positions, dimension, nav)` are reusable independently.
`QueryOverview(snapshot, Projection)` combines account, totals, positions,
currency, country, asset and sector breakdowns, orders and calendar rows.
Each bucket retains its source identities.

## Read T-Invest observations

[ReadTInvestOverviewSnapshot](../tksbrokerapi/connectors/tinvest/overview.py)
uses one account and one transport. In this example the mock supplies both
responses. No credentials or network access are required. The portfolio
reports a NAV of 160 RUB. The custody response reserves one of the two USD.
Both USD still contribute to the valuation.

```python
from unittest.mock import Mock

from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig
from tksbrokerapi.connectors.tinvest.overview import ReadTInvestOverviewSnapshot
from tksbrokerapi.overview import QueryOverview, ReadOverview
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Projection

account = AccountRef("t-invest", Environment.SANDBOX, "demo")
config = SessionConfig(account, "https://fixture.invalid/rest")
transport = Mock(spec_set=["Post", "Close"])
transport.Post.side_effect = [
    {
        "accountId": "demo",
        "totalAmountPortfolio": {"currency": "rub", "units": "160", "nano": 0},
        "positions": [{
            "figi": "BBG0013HGFT4", "instrumentType": "currency",
            "quantity": {"units": "2", "nano": 0},
            "currentPrice": {"currency": "rub", "units": "80", "nano": 0},
        }],
    },
    {
        "money": [{"currency": "usd", "units": "2", "nano": 0}],
        "blocked": [{"currency": "usd", "units": "1", "nano": 0}],
        "limitsLoadingInProgress": False,
    },
]
snapshot = ReadTInvestOverviewSnapshot(config, lambda _: transport)
transport.Close.assert_called_once_with()
view = QueryOverview(snapshot.data, Projection)
assert view.data["totals"]["nav"] == view.data["totals"]["known_value"] == 160
assert view.data["positions"][0]["reserved_units"] == 1
assert view.data["conflict"] == "unverified_revision"
wire = SerializeProjection(snapshot.name, snapshot.data)
assert ReadOverview(wire).data == view.data
assert transport.Post.call_count == 2
```

Pass currency catalogue rows with `currency_catalogue` for optional metadata.
Use `include_orders=True` to read active exchange orders. A `coupon_period`
of two increasing timezone-aware datetimes requests a coupon schedule for
each held bond. Coupon amounts are per bond. The adapter leaves unrequested
blocks null and does not request stop orders.

Set `include_exit_holdings=True` to keep native aliases and reported lots for
[an optional exit estimate](portfolio-exits.md#use-the-same-observation-for-overview-and-exit-estimates)
([пример на русском](portfolio-exits.md#тот-же-снимок-для-обзора-и-оценки-продажи)).
The flag adds no reads. Pass the same flag when replaying an opt-in snapshot.

Replay a previously collected immutable snapshot by passing it back through
`snapshot`. The account, environment, order switch and normalized coupon
window must match exactly. Replay performs no connector call and returns the
same evidence object. Omit the catalogue during replay. Enrichment belongs
to the original observation.

Both replay and saved-file projection validate recorded optional blocks.
Active orders must have distinct IDs and valid lot counts when supplied.
Coupons must be nonnegative and unique per held bond and coupon number.
Payment dates must fall in the requested period and be exactly representable
at microsecond precision. A UID learned only from custody can identify a
calendar request. The saved payment retains the portfolio listing ID so the
join is reproducible offline.

```python
def NoTransport(_config):
    raise AssertionError("replay opened a transport")

replayed = ReadTInvestOverviewSnapshot(config, NoTransport, snapshot=snapshot)
assert replayed is snapshot
```

Account reads are sequential. The status `unverified_revision` means they
do not establish a common settlement revision, even if the marks reconcile
exactly to NAV. When custody loading has finished, an unmatched security,
future or option must have both `balance` and `blocked` explicitly set to
zero. Otherwise the read stops before optional requests. Custody rows never add
another mark to NAV. Multiple pools for one listing retain separate position
IDs. An ambiguous security reservation stays unknown.

For each currency, compare the gross portfolio quantity with the sum of
`GetPositions.money` rows. If they differ, the money and `blocked` rows
must add up to that quantity exactly. For example, 90 RUB free and 10 RUB
reserved still contribute 100 RUB to NAV. If custody already reports 100 RUB,
the same 10 RUB reservation leaves 90 RUB free. A sell order can reserve
both cash and shares. Order lots and futures collateral do not determine
either reservation.

If a native cash balance or reserve cannot be attributed to an
individual row, the optional `unallocated_cash_balances` or
`unallocated_cash_reservations` field preserves it by currency. These fields
do not contribute extra value to NAV. A shared reserve leaves the individual
`reserved_units` unknown. When custody reports a positive cash reserve
without a matching portfolio row, the observed amount is retained but its
gross value and free amount remain unknown.

## Read and export a saved snapshot

Run this example in an empty directory with the integrated 2.x package.
It writes one synthetic [versioned JSON snapshot](projection-serialization.md).
The source IDs come from the original account read, before catalogue lookup.
Two currencies lack metadata. One USD is reserved.

```python
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

from tksbrokerapi.overview import ReadOverview
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import SerializeProjection

cash = [
    ("R", "RUB", 500, 0, 500, "RU"),
    ("U", "USD", 2, 1, 160, None),
    ("E", "EUR", 3, 0, 270, None),
    ("C", "CNY", 5, 0, 60, "CN"),
]
snapshot = {
    "provider": "fixture", "environment": "sandbox", "account_id": "demo",
    "observed_at": datetime(2026, 12, 12, tzinfo=UTC),
    "base_currency": "RUB", "nav": Decimal(990), "source_ids": ["R", "U", "E", "C"],
    "positions": [
        {
            "source_id": key, "instrument_id": "cash-" + key, "asset": "cash",
            "currency": code, "quantity": Decimal(units), "reserved_units": Decimal(reserved),
            "value": Decimal(amount), "country": country, "metadata_resolved": country is not None,
        }
        for key, code, units, reserved, amount, country in cash
    ],
}
wire = SerializeProjection("overview_snapshot", snapshot)

with Path("snapshot.json").open("x", encoding="utf-8") as output:
    output.write(wire)

view = ReadOverview(wire)
print(Renderers(SerializeProjection).Render(view, "console"), end="")
```

Pass this JSON file to the offline `overview` subcommand. It works through
the installed console script and both module entry points. The existing
`--overview` option still reads the broker account and uses the legacy layout.

```shell
tksbrokerapi overview snapshot.json
python -m tksbrokerapi overview snapshot.json --format json
python -m tksbrokerapi.overview snapshot.json
python -m tksbrokerapi.overview snapshot.json --format markdown --output holdings.md
python -m tksbrokerapi.overview snapshot.json --format xlsx --output holdings.xlsx
```

Expect four positions, 990 RUB in known value and 430 RUB in the unknown
country bucket. The USD position retains its two units and one reserved unit.
`ReadOverview(text)` returns the immutable `overview` projection. A rendered
report is not a valid input snapshot. Applications with custom adapters can
still call `Main(argv, deserialize=..., project=..., outputs=...)`.

Use any [registered output format](renderers.md). Without `--output` the
command writes text to stdout. Binary formats require an explicit path.
Exports can replace an existing report but cannot overwrite the input.
No credentials are needed.

## Monetary results and NAV

[ADR 0015](adr/0015-currency-rounding.md) distinguishes coverage from agreement with the broker.
Check these fields under `totals` in Python or in the output of `tksbrokerapi overview snapshot.json`.

| Field | Meaning |
| --- | --- |
| `data_complete` | Every source holding has a value. Missing optional catalogue labels have no effect. |
| `nav`, `known_value` | Exact independent NAV and sum of valued holdings in `base_currency`. |
| `delta` | Exact NAV minus known value, or null if coverage or scope prevents comparison. |
| `nav_reconciliation` | `exact` for zero, `below_minor_unit` for a nonzero magnitude strictly below one unit, `mismatch` at or above the unit, `unverifiable` for missing evidence, incompatible observations or an unknown currency rule. |
| `complete` | Legacy flag. All positions are valued and the exact totals are equal. |
| `rounded_nav`, `rounded_known_value` | Final display amounts. Null when the rule is missing. |
| `currency_rule` | Reporting currency, minor unit, rounding mode, status and policy version. |

For a complete RUB portfolio, NAV 100.00 minus holdings 100.005740 gives
−0.005740 RUB. This is `below_minor_unit` even though the displayed amounts
are 100.00 and 100.01. A difference of either sign at 0.01 RUB is a mismatch.
A small difference alone does not block release. Still verify each position,
cash movement, fee and reservation independently. An exact sum can hide offsetting errors.
Sequential custody reads with `unverified_revision` do not prove buying power.
The NAV comparison uses the marks and NAV from the same portfolio observation.

Use the `rounded` block for position and allocation display copies. Totals
derive from exact components. Currency rules never change quantities, ticks,
rates, percentages, per-unit interest or settled entries. Apply contractual
fee, settlement and tax rules at their required stage. The default for final
display values is decimal half-even.

```python
from decimal import Decimal
from tksbrokerapi.domain.money import Money
from tksbrokerapi.domain.rounding import CurrencyRule, MonetaryResult

rub = CurrencyRule("RUB")
value = Decimal("0.00326") * 300_000
assert str(rub.Round(value)) == "978.00"
assert CurrencyRule("JPY").Round(Decimal("2.5")) == Decimal("2")
assert CurrencyRule("KWD").Round(Decimal("1.2345")) == Decimal("1.234")
assert CurrencyRule("XAU").Round(value) is None
assert MonetaryResult(Money("10.00051", "KWD"))["rounded"] == Decimal("10.001")
```

Policy `ISO4217-2026-09-17/v1` uses the 165 numeric entries by distinct
currency code from [SIX List One](https://www.six-group.com/dam/download/financial-information/data-center/iso-currrency/lists/list-one.xml),
published 2026-09-17 (SHA-256 `33139b438657d1cee116ba737807ea71d19d6de4b90f799a09c56f0cc6a1b0ff`).
The table is local. Codes with no numeric unit and unknown codes retain
their exact amounts and report `unknown_minor_unit`. New T-Invest snapshots
pin `currency_policy_version`. Older snapshots without this field use v1.
Unsupported versions fail replay instead of silently adopting a different rule.
