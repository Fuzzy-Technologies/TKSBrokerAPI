# Projection interchange v1

The [JSON Schema](schemas/projection-v1.json) describes the common envelope. A query supplies its own named fields. The [codec](../tksbrokerapi/presentation/serialization.py) reads and writes text in memory without broker calls, calculations or file writes.

```python
from decimal import Decimal
from tksbrokerapi.presentation.serialization import DeserializeProjection, SerializeProjection

fields = {"account_id": "9007199254740993", "amount": Decimal("100000000.000000001"),
          "posted_fee": Decimal("0.00"), "pending_fee": None}
wire = SerializeProjection("portfolio", fields, extensions={"t-invest": {"board": "example"}})
assert DeserializeProjection(wire)["data"] == fields
```

| Field | Contract |
| --- | --- |
| `version` | Integer 1. Readers reject any other version and unexpected envelope keys. |
| `name` | Stable query name matching `[a-z][a-z0-9._-]*`. |
| `data` | Common query fields matching `[A-Za-z_][A-Za-z_0-9.-]*`. |
| `extensions` | A map from provider names to separate objects. Provider names follow the query name syntax. Extension fields never override common values. |

Consumers may ignore unknown optional fields and entire provider namespaces. Adding an optional field keeps v1 compatible. Removing or renaming a required field, changing a unit, changing null semantics or redefining a type tag requires a new major schema version. The package release number is independent.

## Values

| Query value | Wire value |
| --- | --- |
| Opaque ID or text | String, including leading zeroes. A date-like string remains a string. |
| Finite `Decimal` | `{"$decimal":"100000000.000000001"}`. Preserve scale, sign and exponent. Binary floats are rejected. |
| Integer | JSON integer in the inclusive range ±9,007,199,254,740,991. Larger magnitudes use `{"$integer":"9007199254740993"}`. |
| Aware datetime | `{"$utc":"2026-12-13T21:15:00.123456Z"}`, normalized to UTC with six fractional digits. |
| Text-valued enum | The stable string value. Consumers may bind it to a local enum. |
| Missing, unknown and zero | Omit an unrequested field. Use `null` for an explicitly unknown value and `{"$decimal":"0.00"}` for a confirmed zero fee. |
| Boolean, mapping or sequence | JSON boolean, object or array. Mapping keys must be nonempty strings. A leading `$` is reserved for scalar tags. Arrays preserve order. |

Keys and text values must encode as UTF-8. A valid escaped surrogate pair decodes to one Unicode scalar. Readers reject unpaired surrogates, duplicate keys, mixed tags, noncanonical scalar spellings and values nested more than 64 levels from the envelope. Converting a timestamp to UTC must stay within years 1 through 9999. These semantic checks supplement structural schema validation.

## Format profiles

Pass the same lowercase `format` to both functions. All profiles preserve the typed fields above.

| Format | Mapping |
| --- | --- |
| `json` | Compact JSON with sorted object keys. |
| `yaml` | YAML 1.2 flow document containing the same JSON between `---` and `...` on separate lines, with LF line endings. The reader accepts only this JSON subset and never resolves aliases or tags. |
| `xml` | A `projection` root has `name` and `version` attributes. Each `data` or `extensions` element has a `key` attribute and one JSON value as escaped text. Declarations, external entities and nested elements are rejected. |
| `csv` | The columns are `section,key,json`. Two `projection` rows identify the version and name. Each remaining row contains one `data` field or provider object. Read cells as text and parse the third column as JSON. Use JSON for fields beyond the CSV parser's size limit. |

Spreadsheet adapters can use the same three columns as text cells. A human-facing table can have a different layout. Decimal strings and account IDs must remain text throughout the export.
