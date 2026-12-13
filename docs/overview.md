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

## Offline application

With the 2.x query, interchange and renderer modules installed, save this
application entry point as `overview_cli.py`. It reads only the named local
JSON snapshot. The application supplies the same adapters as the Python API.

```python
"""Generate one report from a saved 2.x snapshot."""

import sys

from tksbrokerapi.overview import Main
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import DeserializeProjection, SerializeProjection
from tksbrokerapi.projections import Projection

if __name__ == "__main__":
    raise SystemExit(Main(
        sys.argv[1:],
        deserialize=DeserializeProjection,
        project=Projection,
        outputs=Renderers(SerializeProjection),
    ))
```

```shell
python overview_cli.py snapshot.json
python overview_cli.py snapshot.json --format markdown --output holdings.md
python overview_cli.py snapshot.json --format xlsx --output holdings.xlsx
```

Without `--output` the command writes text to stdout. Binary formats
require a path. Explicit exports can replace an existing report. The
input snapshot cannot be used as its own output. No credentials are needed.
