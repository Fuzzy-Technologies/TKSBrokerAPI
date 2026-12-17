"""Exact conversions for the T-Invest REST quotation and money formats.

REST values carry signed int64 units and a signed fractional part in billionths.
The two parts share a sign when both are nonzero. Serialization uses a string
for units and an integer for nano. It rejects excess precision and range.

See https://developer.tbank.ru/invest/intro/intro/faq_custom_types
"""

import re
from collections.abc import Iterable, Mapping
from decimal import Context, Decimal, Inexact, InvalidOperation

from tksbrokerapi.domain.money import Money, Quotation, TickRounding

_NANOS_PER_UNIT = 1_000_000_000
_NANO_INCREMENT = Decimal("1e-9")
_MIN_UNITS = -(2 ** 63)
_MAX_UNITS = 2 ** 63 - 1
_MIN_AMOUNT = Decimal(f"{_MIN_UNITS}.{_NANOS_PER_UNIT - 1}")
_MAX_AMOUNT = Decimal(f"{_MAX_UNITS}.{_NANOS_PER_UNIT - 1}")
_UNITS_TEXT = re.compile(r"-?[0-9]{1,19}")


def _DecodeAmount(payload: Mapping[str, object]) -> Decimal:
    """Decode the two required wire fields with integer arithmetic."""

    if not isinstance(payload, Mapping):
        raise TypeError("T-Invest quotation must be a mapping")

    units = payload.get("units")
    nano = payload.get("nano")

    if isinstance(units, str) and _UNITS_TEXT.fullmatch(units):
        units = int(units)

    if type(units) is not int or not _MIN_UNITS <= units <= _MAX_UNITS:
        raise ValueError("T-Invest units must be a signed 64-bit integer")

    if type(nano) is not int or not -_NANOS_PER_UNIT < nano < _NANOS_PER_UNIT:
        raise ValueError("T-Invest nano must be a signed fractional part in billionths")

    if units * nano < 0:
        raise ValueError("T-Invest units and nano must have consistent signs")

    total = units * _NANOS_PER_UNIT + nano
    digits = Decimal(abs(total)).as_tuple().digits

    return Decimal((int(total < 0), digits, -9))


def _EncodeAmount(amount: Decimal) -> dict[str, str | int]:
    """Split a representable value into canonical signed wire parts."""

    if not _MIN_AMOUNT <= amount <= _MAX_AMOUNT:
        raise ValueError("amount exceeds the T-Invest signed 64-bit units range")

    # Nineteen whole-unit digits and nine fractional digits cover the wire range.
    context = Context(prec=28, Emin=-9, Emax=18, traps=[Inexact, InvalidOperation])

    try:
        wire_amount = context.quantize(amount, _NANO_INCREMENT)

    except Inexact as error:
        raise ValueError("amount is not exactly representable in T-Invest billionths") from error

    numerator, denominator = wire_amount.as_integer_ratio()
    total = numerator * _NANOS_PER_UNIT // denominator
    units, nano = divmod(abs(total), _NANOS_PER_UNIT)

    if total < 0:
        units, nano = -units, -nano

    return {"units": str(units), "nano": nano}


def DecodeQuotation(payload: Mapping[str, object], *, unit: str) -> Quotation:
    """Decode an exact quotation in the unit supplied by its instrument context."""

    return Quotation(_DecodeAmount(payload), unit)


def EncodeQuotation(quotation: Quotation) -> dict[str, str | int]:
    """Serialize an exact quotation with no tick adjustment."""

    return _EncodeAmount(quotation.value)


def EncodeOrderPrice(
    quotation: Quotation,
    *,
    tick: Quotation,
    rounding: TickRounding,
) -> dict[str, str | int]:
    """Apply the order's explicit tick policy before exact T-Invest serialization."""

    EncodeQuotation(tick)

    price = quotation.RoundToTick(tick, rounding=rounding)

    if price.value.is_zero():
        raise ValueError("order price cannot be zero after tick rounding")

    return EncodeQuotation(price)


def DecodeMoney(payload: Mapping[str, object]) -> Money:
    """Decode a T-Invest MoneyValue with its required currency."""

    amount = _DecodeAmount(payload)
    currency = payload.get("currency")

    if not isinstance(currency, str):
        raise TypeError("T-Invest MoneyValue requires a currency code")

    return Money(amount, currency)


def DecodeMoneyRows(rows: Iterable[Mapping[str, object]], *, nonnegative: bool = False) -> tuple[Money, ...]:
    """Decode a collection with one exact amount per currency."""

    amounts: dict[str, Money] = {}

    for row in rows:
        money = DecodeMoney(row)

        if nonnegative and money.amount < 0:
            raise ValueError("T-Invest reserved or withdrawal money must be nonnegative")
        if money.currency in amounts:
            raise ValueError("duplicate T-Invest currency")

        amounts[money.currency] = money

    return tuple(amounts.values())


def EncodeMoney(money: Money) -> dict[str, str | int]:
    """Serialize a MoneyValue with the lowercase code used by the REST client."""

    return {"currency": money.currency.lower(), **_EncodeAmount(money.amount)}
