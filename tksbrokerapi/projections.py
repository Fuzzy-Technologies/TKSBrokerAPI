"""Build reusable, presentation-independent views from normalized values."""

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import datetime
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


class View(StrEnum):
    """Standard row projections over existing domain data."""

    ACCOUNT = "account"
    PORTFOLIO = "portfolio"
    INSTRUMENTS = "instruments"
    MARKET_DATA = "market_data"
    ANALYTICS = "analytics"
    HISTORY = "history"


def _FreezeFields(fields: Mapping[str, object]) -> Mapping[str, object]:
    """Take a detached copy so later mutations cannot affect another consumer."""

    if not isinstance(fields, Mapping) or any(
        type(key) is not str or not key or key.startswith("$") for key in fields
    ):
        raise ValueError("projection fields require non-empty, non-reserved text keys")

    return MappingProxyType({key: _Freeze(value) for key, value in fields.items()})


def _Freeze(value: object) -> object:
    """Preserve exact scalar semantics and recursively freeze structured values."""

    if isinstance(value, Mapping):
        return _FreezeFields(value)

    if isinstance(value, (tuple, list)):
        return tuple(_Freeze(item) for item in value)

    if isinstance(value, Enum):
        if type(value.value) is not str:
            raise TypeError("projection enums require text values")

        return value.value

    if isinstance(value, datetime) and value.utcoffset() is None:
        raise ValueError("projection timestamps require an explicit time zone")

    if isinstance(value, Decimal) and not value.is_finite():
        raise ValueError("projection amounts must be finite")

    if value is None or isinstance(value, (str, int, Decimal, datetime)):
        return value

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

    context = Context(prec=64, traps=[Inexact, InvalidOperation, Overflow])
    totals: dict[str, dict[str, Decimal]] = {field: {} for field in _TOTAL_FIELDS.values()}
    counts = {DealKind.BUY: 0, DealKind.SELL: 0}
    operations = []
    seen: set[str] = set()

    for deal in deals:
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
        amount = payment.amount if payment is not None else None
        code = payment.currency if payment is not None else None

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
