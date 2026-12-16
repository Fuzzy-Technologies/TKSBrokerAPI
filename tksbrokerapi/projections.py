"""Build reusable, presentation-independent views from normalized values."""

import json
import re
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import datetime, timezone
from decimal import (
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
)
from enum import Enum, StrEnum
from types import MappingProxyType
from typing import Protocol
from zoneinfo import ZoneInfo

from tksbrokerapi.ledger import LEDGER_PRECISION, Ledger, UnresolvedHistory


class View(StrEnum):
    """Standard row projections over existing domain data."""

    ACCOUNT = "account"
    PORTFOLIO = "portfolio"
    INSTRUMENTS = "instruments"
    MARKET_DATA = "market_data"
    ANALYTICS = "analytics"
    HISTORY = "history"


def _FreezeFields(
    fields: Mapping[str, object],
    active: set[int] | None = None,
) -> Mapping[str, object]:
    """Take a detached copy so later mutations cannot affect another consumer."""

    if not isinstance(fields, Mapping):
        raise TypeError("projection fields require a mapping")

    stack = set() if active is None else active
    identity = id(fields)

    if identity in stack:
        raise ValueError("projection structures cannot contain cycles")

    stack.add(identity)

    try:
        snapshot = dict(fields)

        if any(type(key) is not str or not key or key.startswith("$") for key in snapshot):
            raise ValueError("projection fields require non-empty, non-reserved text keys")

        return MappingProxyType({key: _Freeze(value, stack) for key, value in snapshot.items()})

    finally:
        stack.remove(identity)


def _Freeze(value: object, active: set[int]) -> object:
    """Preserve exact scalar semantics and recursively freeze structured values."""

    if isinstance(value, Mapping):
        return _FreezeFields(value, active)

    if isinstance(value, (tuple, list)):
        identity = id(value)

        if identity in active:
            raise ValueError("projection structures cannot contain cycles")

        active.add(identity)

        try:
            return tuple(_Freeze(item, active) for item in value)

        finally:
            active.remove(identity)

    if isinstance(value, Enum):
        enum_value = value.value

        if type(enum_value) is not str:
            raise TypeError("projection enums require text values")

        return enum_value

    if type(value) is datetime:
        if value.tzinfo is None:
            raise ValueError("projection timestamps require an explicit time zone")

        if type(value.tzinfo) not in (timezone, ZoneInfo):
            raise TypeError("projection timestamps require an immutable standard time zone")

        if value.utcoffset() is None:
            raise ValueError("projection timestamps require an explicit time zone")

        return datetime(
            value.year,
            value.month,
            value.day,
            value.hour,
            value.minute,
            value.second,
            value.microsecond,
            tzinfo=value.tzinfo,
            fold=value.fold,
        )

    if type(value) is Decimal:
        if not value.is_finite():
            raise ValueError("projection amounts must be finite")

        return value

    if value is None or type(value) in (str, int, bool):
        return value

    if isinstance(value, (str, int, Decimal, datetime)):
        raise TypeError("projection scalars require exact normalized types")

    raise TypeError("project a normalized scalar, mapping or sequence")


@dataclass(frozen=True, slots=True)
class Projection:
    """One named result shared by Python, the CLI and export adapters."""

    name: str
    data: Mapping[str, object]

    def __post_init__(self) -> None:
        """Bind immutable fields independent of the source and output mode."""

        if type(self.name) is not str or not re.fullmatch(r"[a-z][a-z0-9._-]*", self.name):
            raise ValueError("invalid projection name")

        fields = _FreezeFields(self.data)

        if any(not re.fullmatch(r"[A-Za-z_][A-Za-z_0-9.-]*", field) for field in fields):
            raise ValueError("invalid top-level projection field")

        object.__setattr__(self, "data", fields)


def QueryRows[Row](
    view: View,
    rows: Iterable[Row],
    select: Callable[[Row], Mapping[str, object]],
    *,
    context: Mapping[str, object] | None = None,
) -> Projection:
    """Select named fields in source order and attach the observation context once."""

    selected = tuple(select(row) for row in rows)

    if not all(isinstance(row, Mapping) for row in selected):
        raise TypeError("the row selector must return named fields")

    return Projection(view.value, {"context": {} if context is None else context, "rows": selected})


class Payment(Protocol):
    """The monetary fields of an existing signed cash flow."""

    @property
    def currency(self) -> str:
        """Return the denomination without performing FX conversion."""

        ...

    @property
    def amount(self) -> Decimal:
        """Return the exact signed amount in major currency units."""

        ...


class DealKind(StrEnum):
    """Normalized categories of a cash-flow history."""

    BUY = "buy"
    SELL = "sell"
    DEPOSIT = "deposit"
    WITHDRAWAL = "withdrawal"
    DIVIDEND = "dividend"
    COUPON = "coupon"
    BROKER_FEE = "broker_fee"
    SERVICE_FEE = "service_fee"
    MARGIN_FEE = "margin_fee"
    TAX = "tax"


_TOTAL_FIELDS = {
    DealKind.BUY: "buyTotal",
    DealKind.SELL: "sellTotal",
    DealKind.DEPOSIT: "payIn",
    DealKind.WITHDRAWAL: "payOut",
    DealKind.DIVIDEND: "divs",
    DealKind.COUPON: "coupons",
    DealKind.BROKER_FEE: "brokerCom",
    DealKind.SERVICE_FEE: "serviceCom",
    DealKind.MARGIN_FEE: "marginCom",
    DealKind.TAX: "allTaxes",
}


@dataclass(frozen=True, slots=True)
class Deal:
    """One normalized ledger row with an explicit posting decision."""

    source_id: str
    kind: DealKind
    payment: Payment | None
    posted: bool


def QueryDeals(deals: Iterable[Deal]) -> Projection:
    """Summarize posted rows once per category and currency, retaining pending evidence."""

    if not isinstance(deals, Iterable) or isinstance(deals, (Mapping, str, bytes, bytearray, memoryview)):
        raise UnresolvedHistory("expected a stream of normalized deals")

    return _QueryDeals((deal, {}) for deal in deals)


def QueryLedgerDeals(ledger: Ledger) -> Projection:
    """Project one reconciled account without using mutable operation IDs as event keys.

    The source ID encodes order, posting kind and event as a JSON array within
    this account. Each row retains all observed operation IDs, executed units
    and historical lot size. Unknown lot sizes remain None. Cash components
    are signed major currency units and contain no estimated fees.
    """

    if not isinstance(ledger, Ledger):
        raise UnresolvedHistory("expected a single account ledger")

    ledger.CheckCash()

    def Rows() -> Iterator[tuple[Deal, Mapping[str, object]]]:
        """Bind each signed cash movement to its own evidence before grouping totals."""

        for movement in ledger.movements:
            posting = movement.posting
            identity = (posting.order_key, posting.kind.value, posting.event_key)
            source_id = json.dumps(identity, separators=(",", ":"))

            yield Deal(source_id, DealKind(posting.kind), movement, posted=True), {
                "order_key": posting.order_key,
                "event_key": posting.event_key,
                "source_ids": movement.source_ids,
                "instrument_id": posting.instrument_id,
                "occurred_at": posting.occurred_at,
                "units": posting.units,
                "lot_size": movement.lot_size,
                "clean": movement.clean,
                "accrued": movement.accrued,
            }

    return _QueryDeals(Rows())


def _QueryDeals(rows: Iterable[tuple[Deal, Mapping[str, object]]]) -> Projection:
    """Apply the same posting and aggregation rules to direct and reconciled deals."""

    context = Context(prec=LEDGER_PRECISION, traps=[Inexact, InvalidOperation, Overflow])
    totals: dict[str, dict[str, Decimal]] = {field: {} for field in _TOTAL_FIELDS.values()}
    counts = {DealKind.BUY: 0, DealKind.SELL: 0}
    operations = []
    seen: set[str] = set()

    for deal, evidence in rows:
        if not isinstance(deal, Deal):
            raise UnresolvedHistory("expected a normalized deal")

        if (
            not isinstance(deal.source_id, str)
            or not deal.source_id
            or deal.source_id != deal.source_id.strip()
            or deal.source_id in seen
        ):
            raise ValueError("deals require unique source identities without surrounding whitespace")

        if not isinstance(deal.kind, DealKind) or not isinstance(deal.posted, bool):
            raise TypeError("a deal requires a normalized kind and explicit posting status")

        seen.add(deal.source_id)
        payment = deal.payment
        amount = getattr(payment, "amount", None)
        code = getattr(payment, "currency", None)

        if payment is not None and (
            not isinstance(amount, Decimal)
            or not amount.is_finite()
            or not isinstance(code, str)
            or not code
            or not code.isascii()
            or not code.isprintable()
            or " " in code
        ):
            raise ValueError("a payment requires an exact amount and currency")

        currency = code.lower() if code is not None else None

        if deal.posted:
            if amount is None or currency is None:
                raise ValueError("a posted deal requires a confirmed payment")

            bucket = totals[_TOTAL_FIELDS[deal.kind]]
            bucket[currency] = context.add(bucket.get(currency, Decimal(0)), amount)

            if deal.kind in counts:
                counts[deal.kind] += 1

        operations.append({
            **evidence,
            "source_id": deal.source_id,
            "kind": deal.kind.value,
            "posted": deal.posted,
            "currency": currency,
            "amount": amount,
        })

    summary = {
        **totals,
        "buyCount": counts[DealKind.BUY],
        "sellCount": counts[DealKind.SELL],
        "opsCount": sum(counts.values()),
    }

    return Projection("deals", {"operations": operations, "summary": summary})
