# Render a projection

The application supplies the [projection codec](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/255)
once. [Renderers](../tksbrokerapi/presentation/renderers.py) accepts any
[query result](https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/254)
with a text name and structured data. It requires no session or credentials.
This example combines the query, codec and renderer modules in a 2.x checkout.

```python
from decimal import Decimal
from pathlib import Path

from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Projection

view = Projection("positions", {"rows": [{"asset": "DEMO", "units": Decimal("12.5")}]})
reports = Renderers(SerializeProjection)
print(reports.Render(view, "console"), end="")
reports.Save(view, "markdown", Path("positions.md"))
```

| Format | Result |
| --- | --- |
| `console` | Plain text with aligned field and value columns. |
| `markdown`, `html` | Escaped Markdown table or self-contained HTML document. |
| `json`, `yaml`, `xml` | Versioned text produced by the supplied codec. |
| `csv` | Two-column display table with guarded formula prefixes on text fields. |
| `xlsx` | Workbook bytes. All cells use literal text, including long IDs and exact amounts. |

Table paths retain field names and row indexes, such as `rows[0].units`.
An unknown value displays as `null`. For typed interchange, use a versioned
format. Import display CSV columns as text to avoid automatic conversion
by spreadsheet software. The codec's separate `format="csv"` profile
preserves the full machine-readable envelope.

`Render` returns the result in memory. `Save` writes to the supplied path
after rendering and replaces any previous contents. Display tables show
control characters, surrogate code points, U+FFFE and U+FFFF as visible
escapes. XLSX cells over 32,767 UTF-16 code units after escaping raise an
error before writing. Workbook timestamps are omitted to make repeated
exports comparable.

Call `reports.Register("custom", adapter)` with a function that takes the
same projection and returns text or bytes. Registration is local to one
registry. `reports.Formats()` lists its available formats. Adapters should
use only the supplied data and leave delivery to the application.
