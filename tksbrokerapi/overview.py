"""Compose a read-only overview from one normalized and independently valued snapshot."""

import argparse
import sys
from collections import defaultdict
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
from decimal import (
    ROUND_HALF_EVEN,
    Context,
    Decimal,
    DecimalException,
    Inexact,
    InvalidOperation,
    Overflow,
)
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol

from tksbrokerapi.domain.market import Conflict
from tksbrokerapi.domain.rounding import POLICY_VERSION, CurrencyRule

if TYPE_CHECKING:
    from tksbrokerapi.projections import Projection

type Fields = Mapping[str, object]
_DIMENSIONS = ("currency", "country", "asset", "sector")


def _Identity(value: object) -> str:
    """Reject missing or ambiguous identifiers before aggregation."""

    if not isinstance(value, str) or not value or value.strip() != value or value.startswith("$"):
        raise ValueError("expected a non-empty source identifier or category")

    return value


def _Currency(value: object) -> str:
    """Validate the original denomination before any case mapping can merge identities."""

    code = _Identity(value)

    if not code.isascii() or not code.isprintable() or " " in code:
        raise ValueError("currency must be an ASCII code")

    return code


def _Amount(value: object) -> Decimal:
    """Accept an exact finite value without converting a binary float."""

    if not isinstance(value, Decimal) or not value.is_finite():
        raise ValueError("expected a finite Decimal")

    return value


def _Sum(values: Iterable[Decimal]) -> Decimal:
    """Keep monetary addition independent of caller precision and reject rounding."""

    context = Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])
    total = Decimal(0)

    for value in values:
        total = context.add(total, value)

    return total


@dataclass(frozen=True, slots=True)
class ValuedHolding:
    """One source holding with all-in base value and optional catalogue attributes.

    Value already includes reserved units and any accrued interest. A missing
    mark stays unknown. This report never infers an executable quantity.
    """

    source_id: str
    instrument_id: str
    asset: str
    currency: str | None
    quantity: Decimal
    reserved_units: Decimal | None
    value: Decimal | None
    metadata_resolved: bool
    country: str | None = None
    sector: str | None = None

    def __post_init__(self) -> None:
        """Validate normalized units and category identifiers at the report boundary."""

        for key in (self.source_id, self.instrument_id, self.asset):
            _Identity(key)

        if self.currency is not None:
            _Currency(self.currency)

        for code in (self.country, self.sector):
            if code is not None:
                _Identity(code)

        if self.country is not None and not (
            len(self.country) == 2 and self.country.isascii() and self.country.isalpha()
        ):
            raise ValueError("country must be a stable two-letter code or null")

        if not isinstance(self.metadata_resolved, bool):
            raise TypeError("metadata resolution requires an explicit status")

        _Amount(self.quantity)

        if self.reserved_units is not None and _Amount(self.reserved_units) < 0:
            raise ValueError("reserved units cannot be negative")

        if self.value is not None:
            _Amount(self.value)


def _Rows(value: object) -> tuple[Mapping[str, Any], ...]:
    """Accept structured rows and reject malformed partial collections."""

    if not isinstance(value, (tuple, list)) or not all(isinstance(row, Mapping) for row in value):
        raise ValueError("expected a sequence of structured rows")

    return tuple(value)


def Positions(snapshot: Fields) -> tuple[ValuedHolding, ...]:
    """Check the enriched position set against source identities recorded before lookup."""

    sources = snapshot.get("source_ids")

    if not isinstance(sources, (tuple, list)):
        raise TypeError("the original holding identities are required")

    expected = {_Identity(source) for source in sources}
    holdings = tuple(ValuedHolding(**row) for row in _Rows(snapshot.get("positions")))

    if len(expected) != len(sources) or len(holdings) != len(sources) or {row.source_id for row in holdings} != expected:
        raise ValueError("duplicate or missing holding identity")

    return holdings


def Totals(
    positions: Sequence[ValuedHolding], nav: Decimal | None, base_currency: str, *,
    conflict: str | None = None, currency_policy_version: str = POLICY_VERSION,
) -> Fields:
    """Compare exact values independently of input coverage and the legacy equality flag."""

    rule = CurrencyRule(_Currency(base_currency), currency_policy_version)

    return _Totals(positions, _Amount(nav) if nav is not None else None, base_currency, rule, conflict)


def _Totals(
    positions: Sequence[ValuedHolding], nav: Decimal | None, base_currency: str, rule: CurrencyRule, conflict: object,
) -> Fields:
    """Treat unknown revisions as distinct from proven scope conflicts in the valuation."""

    known = _Sum(row.value for row in positions if row.value is not None)
    covered = all(row.value is not None for row in positions)
    comparable = covered and conflict in (None, Conflict.UNVERIFIED)
    delta = _Sum((nav, known.copy_negate())) if comparable and nav is not None else None
    unit = rule.MinorUnit

    if delta is None or unit is None:
        status = "unverifiable"

    elif delta.is_zero():
        status = "exact"

    elif delta.copy_abs() < unit:
        status = "below_minor_unit"

    else:
        status = "mismatch"

    return {
        "base_currency": base_currency,
        "nav": nav,
        "known_value": known,
        "complete": covered and known == nav,
        "position_count": len(positions),
        "data_complete": covered,
        "nav_reconciliation": status,
        "delta": delta,
        "currency_rule": rule.Fields(),
        "rounded_nav": rule.Round(nav),
        "rounded_known_value": rule.Round(known),
    }


def Allocation(positions: Sequence[ValuedHolding], dimension: str, nav: Decimal | None) -> Mapping[str, Mapping[str, Any]]:
    """Group each source once, sharing the same independent denominator across views."""

    if dimension not in _DIMENSIONS:
        raise ValueError("unsupported allocation dimension")

    if nav is not None:
        _Amount(nav)

    groups: defaultdict[str, list[ValuedHolding]] = defaultdict(list)

    for row in positions:
        code = getattr(row, dimension)

        if code is not None and dimension in ("currency", "country"):
            code = code.upper()

        groups[code or "unknown"].append(row)

    result = {}
    ratios = Context(prec=34, rounding=ROUND_HALF_EVEN)
    exact = Context(prec=80, traps=[Inexact, InvalidOperation, Overflow])

    for code, members in sorted(groups.items()):
        values = [row.value for row in members if row.value is not None]
        total = _Sum(values) if len(values) == len(members) else None
        percent = ratios.divide(exact.multiply(total, Decimal(100)), nav) if total is not None and nav is not None and nav > 0 else None
        result[code] = {"value": total, "percent": percent, "sources": tuple(row.source_id for row in members)}

    return result


def _UnallocatedCash(snapshot: Fields, positions: Sequence[ValuedHolding]) -> Fields:
    """Preserve balances and reservations that cannot be assigned to individual holdings."""

    # Custody may report a single aggregate for multiple holdings. Never
    # distribute it across rows or include it again in the valuation.
    evidence = {}

    for key in ("unallocated_cash_balances", "unallocated_cash_reservations"):
        if key not in snapshot:
            continue

        amounts = snapshot[key]

        if not isinstance(amounts, Mapping) or not amounts:
            raise ValueError("expected native cash amounts by currency")

        normalized = {_Currency(code).upper(): _Amount(value) for code, value in amounts.items()}

        if len(normalized) != len(amounts):
            raise ValueError("duplicate native currency")

        if key == "unallocated_cash_reservations" and any(amount <= 0 for amount in normalized.values()):
            raise ValueError("expected positive unallocated reservations")

        assigned = {
            row.currency.upper() for row in positions
            if row.asset == "cash" and row.currency and (key == "unallocated_cash_balances" or row.reserved_units is not None)
        }

        if assigned.intersection(normalized):
            raise ValueError("native cash evidence already assigned to a holding")

        evidence[key] = normalized

    return evidence


def _SnapshotTime(value: object) -> datetime:
    """Require the immutable UTC clock recorded in a normalized observation."""

    if type(value) is not datetime or type(value.tzinfo) is not timezone or value.utcoffset() != timedelta(0):
        raise ValueError("expected a UTC snapshot timestamp")

    return value


def _CheckOrders(rows: Sequence[Fields]) -> None:
    """Validate active orders in lots, retaining omitted quantities as unknown."""

    identities: set[str] = set()

    for row in rows:
        if row.keys() != {"order_id", "instrument_id", "side", "status", "requested_lots", "filled_lots"}:
            raise ValueError("invalid active order fields")

        order = _Identity(row["order_id"])
        _Identity(row["instrument_id"])
        requested, filled = row["requested_lots"], row["filled_lots"]

        if (
            order in identities or row["side"] not in ("buy", "sell") or row["status"] not in ("active", "partial")
            or (requested is not None and (type(requested) is not int or not 1 <= requested < 2 ** 63))
            or (filled is not None and (type(filled) is not int or not 0 <= filled < 2 ** 63))
            or (type(requested) is int and type(filled) is int and filled >= requested)
        ):
            raise ValueError("invalid or duplicate active order")

        identities.add(order)


def _CheckCalendar(rows: Sequence[Fields], period: object, positions: Sequence[ValuedHolding]) -> None:
    """Recheck each payment against the observed bond and selected time interval."""

    if not isinstance(period, (tuple, list)) or len(period) != 2:
        raise ValueError("expected a coupon period")

    start, end = _SnapshotTime(period[0]), _SnapshotTime(period[1])

    if start >= end:
        raise ValueError("expected an increasing coupon period")

    bonds = {item.instrument_id for item in positions if item.asset == "bond"}
    identities: set[tuple[str, int]] = set()

    for row in rows:
        if row.keys() != {"instrument_id", "coupon_number", "coupon_date", "amount_per_bond", "currency"}:
            raise ValueError("invalid coupon fields")

        instrument = _Identity(row["instrument_id"])
        number = row["coupon_number"]
        currency = _Currency(row["currency"])

        if (
            instrument not in bonds or type(number) is not int or not 1 <= number < 2 ** 63
            or (instrument, number) in identities or not start <= _SnapshotTime(row["coupon_date"]) <= end
            or _Amount(row["amount_per_bond"]) < 0
            or len(currency) != 3 or not currency.isalpha() or not currency.isupper()
        ):
            raise ValueError("invalid or duplicate bond coupon")

        identities.add((instrument, number))


def QueryOverview[Result](snapshot: Fields, project: Callable[[str, Fields], Result]) -> Result:
    """Build reusable blocks from one observation and hand them to the application projection."""

    observed_at = snapshot.get("observed_at")

    if not isinstance(observed_at, datetime) or observed_at.utcoffset() is None:
        raise ValueError("an overview requires an aware observation time")

    account = {key: _Identity(snapshot.get(key)) for key in ("provider", "environment", "account_id")}
    positions = Positions(snapshot)
    nav = None if "nav" in snapshot and snapshot["nav"] is None else _Amount(snapshot.get("nav"))
    raw_orders = snapshot.get("orders")
    raw_calendar = snapshot.get("calendar")
    orders = None if raw_orders is None else _Rows(raw_orders)
    calendar = None if raw_calendar is None else _Rows(raw_calendar)

    # Legacy projections carry generic rows without a recorded request selection.
    if "include_orders" in snapshot or "coupon_period" in snapshot:
        _SnapshotTime(observed_at)
        period = snapshot.get("coupon_period")

        if (
            not {"orders", "calendar", "include_orders", "coupon_period"} <= snapshot.keys()
            or snapshot["include_orders"] is not (orders is not None)
            or (period is not None) != (calendar is not None)
        ):
            raise ValueError("overview selection and result blocks disagree")

        if orders is not None:
            _CheckOrders(orders)

        if calendar is not None:
            _CheckCalendar(calendar, period, positions)

    currency = _Currency(snapshot.get("base_currency"))
    rule = CurrencyRule(currency, _Identity(snapshot.get("currency_policy_version", POLICY_VERSION)))
    allocation = {dimension: Allocation(positions, dimension, nav) for dimension in _DIMENSIONS}

    return project("overview", {
        "account": account,
        "observed_at": observed_at,
        "conflict": snapshot.get("conflict"),
        "totals": _Totals(positions, nav, currency, rule, snapshot.get("conflict")),
        "positions": tuple(asdict(row) for row in positions),
        "allocation": allocation,
        "rounded": {
            "positions": tuple({"source_id": row.source_id, "value": rule.Round(row.value)} for row in positions),
            "allocation": {
                dimension: {key: rule.Round(bucket["value"]) for key, bucket in groups.items()}
                for dimension, groups in allocation.items()
            },
        },
        "orders": orders,
        "calendar": calendar,
        **_UnallocatedCash(snapshot, positions),
    })


def _ProjectSnapshot[Result](envelope: Fields, project: Callable[[str, Fields], Result]) -> Result:
    """Accept only a decoded input snapshot, never a previously rendered report."""

    snapshot = envelope.get("data")

    if envelope.get("name") != "overview_snapshot" or not isinstance(snapshot, Mapping):
        raise ValueError("expected an overview_snapshot projection")

    return QueryOverview(snapshot, project)


def ReadOverview(text: str) -> "Projection":
    """Validate a versioned JSON snapshot and return an immutable overview without I/O."""

    from tksbrokerapi.presentation.serialization import DeserializeProjection
    from tksbrokerapi.projections import Projection

    return _ProjectSnapshot(DeserializeProjection(text), Projection)


class Outputs[Result](Protocol):
    """The subset of the application renderer registry needed by the CLI."""

    def Render(self, projection: Result, format: str) -> str | bytes:
        """Return an in-memory representation of an existing projection."""

        ...

    def Save(self, projection: Result, format: str, path: Path) -> None:
        """Export to an explicitly requested destination."""

        ...


class _InvalidSnapshot(ValueError):
    """The input bytes or decoded holdings failed validation before rendering."""


def _ProjectCommand[Result](
    argv: Sequence[str],
    parser: argparse.ArgumentParser,
    deserialize: Callable[[str], Fields],
    project: Callable[[str, Fields], Result],
    outputs: Outputs[Result],
) -> int:
    """Distinguish bad local data from invalid delivery options and file errors."""

    parser.add_argument("snapshot", type=Path)
    parser.add_argument("--format", default="console")
    parser.add_argument("--output", type=Path)
    args = parser.parse_args(argv)

    try:
        envelope = deserialize(args.snapshot.read_text(encoding="utf-8"))
        result = _ProjectSnapshot(envelope, project)

    except (ValueError, TypeError, DecimalException, RecursionError):
        raise _InvalidSnapshot from None

    if args.output is not None:
        if args.output.exists() and args.output.samefile(args.snapshot):
            raise ValueError("output must differ from the input snapshot")

        outputs.Save(result, args.format, args.output)

    else:
        text = outputs.Render(result, args.format)

        if isinstance(text, bytes):
            raise ValueError("binary formats require --output")

        sys.stdout.write(text if text.endswith("\n") else text + "\n")

    return 0


def Main[Result](
    argv: Sequence[str],
    *,
    deserialize: Callable[[str], Fields],
    project: Callable[[str, Fields], Result],
    outputs: Outputs[Result],
) -> int:
    """Run the offline snapshot command with the application's query and presentation adapters."""

    parser = argparse.ArgumentParser(description="Project one saved account snapshot without broker access.")

    try:
        return _ProjectCommand(argv, parser, deserialize, project, outputs)

    except (OSError, ValueError, TypeError, DecimalException, RecursionError):
        parser.error("Check the input snapshot, format and destination.")


def _RunCommand(argv: Sequence[str]) -> int:
    """Use the same offline adapters for the package command and the module entry point."""

    from tksbrokerapi import _cli_status
    from tksbrokerapi.presentation.renderers import Renderers
    from tksbrokerapi.presentation.serialization import (
        DeserializeProjection,
        SerializeProjection,
    )
    from tksbrokerapi.projections import Projection

    parser = _cli_status.CommandParser(
        description="Project one saved account snapshot without broker access.",
    )

    try:
        return _ProjectCommand(argv, parser, DeserializeProjection, Projection, Renderers(SerializeProjection))

    except _InvalidSnapshot:
        return _cli_status.Report(_cli_status.ExitCode.PLATFORM_INVALID_DATA)

    except ValueError:
        return _cli_status.Report(_cli_status.ExitCode.PLATFORM_USAGE)

    except Exception as error:
        return _cli_status.Report(_cli_status.Failure(error))


if __name__ == "__main__":
    raise SystemExit(_RunCommand(sys.argv[1:]))
