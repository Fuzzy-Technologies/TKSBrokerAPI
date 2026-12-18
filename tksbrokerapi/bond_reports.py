"""Present a previously collected public bond projection without opening a broker session."""

import argparse
import sys
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, NoReturn

import pandas as pd

from tksbrokerapi.presentation._bond_fields import PublicBondRows
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import DeserializeProjection, SerializeProjection
from tksbrokerapi.projections import Projection


def _PublicRows(report: Projection) -> tuple[Mapping[str, Any], ...]:
    """Accept only a public bond report with unique scoped listing identities."""

    if type(report) is not Projection:
        raise ValueError("expected a public bond projection")
    return PublicBondRows(report.name, report.data)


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
    if envelope["extensions"]:
        raise ValueError("public bond reports cannot contain provider evidence")
    report = Projection(envelope["name"], envelope["data"])
    _PublicRows(report)
    return report


def _Failure(code: int) -> int:
    """Emit the standard local CLI status without echoing paths, arguments or captured evidence."""

    diagnostic = {
        2: "PLATFORM_USAGE Check the bonds command arguments.",
        8: "PLATFORM_INVALID_DATA Check the public bond snapshot and its format.",
        9: "PLATFORM_IO_ERROR Check the file or output stream.",
    }[code]
    try:
        print(code, diagnostic, file=sys.stderr)
    except (OSError, ValueError):
        pass
    return code


class _Parser(argparse.ArgumentParser):
    """Keep arbitrary user input out of diagnostics."""

    def error(self, message: str) -> NoReturn:
        """Report usage consistently for both parser and argument validation failures."""

        raise SystemExit(_Failure(2))


def Main(argv: Sequence[str]) -> int:
    """Convert saved bond JSON to the selected report format without credentials or network."""

    parser = _Parser(description="Render a saved public bond report offline.", allow_abbrev=False)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--instrument-id")
    parser.add_argument("--format", default="console", choices=Renderers(SerializeProjection).Formats())
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)
    if args.format == "xlsx" and args.output is None:
        return _Failure(2)

    try:
        if args.output is not None and args.output.exists() and args.output.samefile(args.snapshot):
            return _Failure(2)
        text = args.snapshot.read_text(encoding="utf-8")
    except UnicodeError:
        return _Failure(8)
    except (OSError, ValueError):
        return _Failure(9)

    try:
        report = LoadBondReport(text)
    except (ValueError, TypeError, RecursionError, ArithmeticError, KeyError):
        return _Failure(8)

    try:
        rendered = RenderBondReport(report, args.format, instrument_id=args.instrument_id)
    except ValueError:
        return _Failure(2)

    try:
        if args.output is None:
            print(rendered, end="" if rendered.endswith("\n") else "\n", flush=True)
        else:
            args.output.write_bytes(rendered if isinstance(rendered, bytes) else rendered.encode("utf-8"))
    except (OSError, ValueError):
        return _Failure(9)
    return 0
