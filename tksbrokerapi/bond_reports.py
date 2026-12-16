"""Present a previously collected public bond projection without opening a broker session."""

import argparse
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pandas as pd

from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import DeserializeProjection, SerializeProjection
from tksbrokerapi.projections import Projection


def _PublicRows(report: Projection) -> tuple[Mapping[str, Any], ...]:
    """Accept only a public bond report with unique scoped listing identities."""

    if type(report) is not Projection or report.name != "bond_report" or "account_id" in report.data:
        raise ValueError("expected a public bond report")
    rows = report.data.get("rows")
    if type(rows) is not tuple:
        raise ValueError("missing bond rows")
    seen = set()
    for row in rows:
        if not isinstance(row, Mapping) or row.keys() & {
            "requiredTests", "dlongClient", "dshortClient", "klong", "kshort", "accountId", "brokerAccountId",
        }:
            raise ValueError("invalid or account-specific bond row")
        namespace, identity = row.get("namespace"), row.get("instrument_id")
        if (
            namespace not in ("figi", "instrument_uid") or type(identity) is not str or not identity.strip()
            or row.get("uid" if namespace == "instrument_uid" else "figi") != identity
            or (namespace, identity) in seen
        ):
            raise ValueError("invalid or duplicate bond identity")
        seen.add((namespace, identity))
    return rows


def _Copy(value: Any) -> Any:
    """Detach nested rows for pandas consumers that edit a table in place."""

    if isinstance(value, Mapping):
        return {key: _Copy(item) for key, item in value.items()}
    if isinstance(value, tuple):
        return [_Copy(item) for item in value]
    return value


def BondTable(report: Projection) -> pd.DataFrame:
    """Use a stable listing index, keeping repeated tickers and exact decimals separate."""

    rows = _PublicRows(report)
    table = pd.DataFrame([_Copy(row) for row in rows], dtype=object)
    if rows:
        table.index = pd.MultiIndex.from_tuples(
            [(row["namespace"], row["instrument_id"]) for row in rows], names=["namespace", "instrument_id"],
        )
    table.attrs["issues"] = _Copy(report.data.get("issues", ()))
    return table


def RenderBondReport(report: Projection, format: str = "markdown", *, instrument_id: str | None = None) -> str | bytes:
    """Render the complete report or select exactly one recorded native ID."""

    rows = _PublicRows(report)
    if instrument_id is not None:
        selected = tuple(row for row in rows if row["instrument_id"] == instrument_id)
        if len(selected) != 1:
            raise ValueError("expected one matching bond")
        report = Projection(report.name, {**report.data, "rows": selected})
    return Renderers(SerializeProjection).Render(report, format)


def LoadBondReport(text: str, *, format: str = "json") -> Projection:
    """Restore a versioned public projection without resolving any stored links."""

    envelope = DeserializeProjection(text, format=format)
    report = Projection(envelope["name"], envelope["data"])
    _PublicRows(report)
    return report


def Main(argv: Sequence[str]) -> int:
    """Convert saved bond JSON to the selected report format without credentials or network."""

    parser = argparse.ArgumentParser(description="Render a saved public bond report offline.")
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--instrument-id")
    parser.add_argument("--format", default="console", choices=Renderers(SerializeProjection).Formats())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    try:
        report = LoadBondReport(args.snapshot.read_text(encoding="utf-8"))
        rendered = RenderBondReport(report, args.format, instrument_id=args.instrument_id)
        if args.output is None:
            if isinstance(rendered, bytes):
                parser.error("binary output requires --output")
            print(rendered, end="" if rendered.endswith("\n") else "\n")
        else:
            if args.output.exists() and args.output.samefile(args.snapshot):
                parser.error("output must differ from the input snapshot")
            args.output.write_bytes(rendered if isinstance(rendered, bytes) else rendered.encode("utf-8"))
    except (OSError, ValueError, TypeError, RecursionError) as error:
        parser.error(ascii(str(error))[1:-1])
    return 0
