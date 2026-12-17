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
| `base_currency`, `nav` | Account currency and independently observed total as a finite Decimal. |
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
