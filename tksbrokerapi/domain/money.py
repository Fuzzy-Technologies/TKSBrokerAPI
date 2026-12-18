"""Exact decimal amounts for money and quotations.

Construct values from finite Decimal instances, integers, or decimal strings.
Currency codes and quotation units identify the denomination independently of
the numeric value. Calculations preserve fractional digits. Carry decimals as
strings when serializing domain values to JSON. Presentation may format its own
copy to a display precision. Order prices may round to an explicit tick under
the caller's policy before the connector validates its wire precision.
"""

import re
from dataclasses import dataclass
from decimal import (
    MAX_EMAX,
    MIN_EMIN,
    Context,
    Decimal,
    Inexact,
    InvalidOperation,
    Overflow,
)
from enum import StrEnum
from fractions import Fraction
from math import ceil, floor

type DecimalInput = Decimal | int | str

_CURRENCY_CODE = re.compile(r"[A-Za-z]{3}")
_MAX_EXTRA_TICK_DIGITS = 1000


def _ExactDecimal(value: DecimalInput) -> Decimal:
    """Parse an exact finite value, including scientific notation."""

    if isinstance(value, bool) or not isinstance(value, (Decimal, int, str)):
        raise TypeError("amount must be a Decimal, integer, or decimal string")

    try:
        amount = Decimal(value, context=Context(traps=[InvalidOperation]))

    except InvalidOperation as error:
        raise ValueError("invalid decimal amount") from error

    if not amount.is_finite():
        raise ValueError("amount must be finite")

    return amount


def _CurrencyCode(currency: str) -> str:
    """Canonicalize the three-letter currency code without a currency registry."""

    if not isinstance(currency, str) or not _CURRENCY_CODE.fullmatch(currency):
        raise ValueError("currency must be a three-letter ASCII code")

    return currency.upper()


def _ExactProduct(left: Decimal, right: Decimal) -> Decimal:
    """Multiply with enough precision for both coefficients and reject overflow."""

    context = Context(
        prec=len(left.as_tuple().digits) + len(right.as_tuple().digits),
        Emin=MIN_EMIN,
        Emax=MAX_EMAX,
        traps=[Inexact, InvalidOperation, Overflow],
    )

    return context.multiply(left, right)


def _TickRatio(value: Decimal, tick: Decimal) -> Fraction:
    """Cancel common powers of ten before constructing the exact tick ratio."""

    if value.is_zero():
        return Fraction(0)

    value_parts = value.as_tuple()
    tick_parts = tick.as_tuple()
    exponent_gap = int(value_parts.exponent) - int(tick_parts.exponent)
    digit_budget = max(len(value_parts.digits), len(tick_parts.digits)) + _MAX_EXTRA_TICK_DIGITS

    # A compact scientific-notation input can otherwise allocate a huge integer.
    if abs(exponent_gap) > digit_budget:
        raise ValueError("quotation and tick decimal scales are too far apart")

    scaled_value = Decimal((value_parts.sign, value_parts.digits, exponent_gap))
    tick_coefficient = int(Decimal((0, tick_parts.digits, 0)))

    return Fraction(scaled_value) / tick_coefficient


@dataclass(frozen=True, slots=True, init=False)
class Money:
    """An exact amount in the major units of an explicit currency."""

    amount: Decimal
    currency: str

    def __init__(self, amount: DecimalInput, currency: str) -> None:
        """Preserve the amount's decimal precision and canonicalize its currency."""

        object.__setattr__(self, "amount", _ExactDecimal(amount))
        object.__setattr__(self, "currency", _CurrencyCode(currency))


class _OffTickGrid(ValueError):
    """The exact tick policy rejected an otherwise valid quotation."""


class TickRounding(StrEnum):
    """Order-price policies on the grid of integer multiples of the tick."""

    EXACT = "exact"
    FLOOR = "floor"
    CEILING = "ceiling"
    NEAREST_EVEN = "nearest_even"


@dataclass(frozen=True, slots=True, init=False)
class Quotation:
    """An exact quoted value and its unit, such as RUB, points, or percent."""

    value: Decimal
    unit: str

    def __init__(self, value: DecimalInput, unit: str) -> None:
        """Require the caller to identify the quotation unit."""

        if not isinstance(unit, str) or not unit or unit != unit.strip():
            raise ValueError("quotation unit must be a non-empty unit identifier")

        object.__setattr__(self, "value", _ExactDecimal(value))
        object.__setattr__(self, "unit", unit)

    def RoundToTick(self, tick: "Quotation", *, rounding: TickRounding) -> "Quotation":
        """Apply an explicit policy using a positive tick in the same unit.

        Floor and ceiling are directed toward negative and positive infinity.
        Nearest-even resolves ties using the parity of the tick count. The
        exponent gap may exceed the larger coefficient length by up to 1000.
        """

        if self.unit != tick.unit or tick.value <= 0:
            raise ValueError("tick must be positive and use the same quotation unit")

        ticks = _TickRatio(self.value, tick.value)

        if rounding is TickRounding.EXACT:
            if ticks.denominator != 1:
                raise _OffTickGrid("quotation is off the tick grid")

            return self

        if rounding is TickRounding.FLOOR:
            tick_count = floor(ticks)

        elif rounding is TickRounding.CEILING:
            tick_count = ceil(ticks)

        elif rounding is TickRounding.NEAREST_EVEN:
            tick_count = round(ticks)

        else:
            raise ValueError("rounding must be a TickRounding policy")

        return Quotation(_ExactProduct(tick.value, Decimal(tick_count)), self.unit)


@dataclass(frozen=True, slots=True, init=False)
class FxRate:
    """An explicit number of quote currency units per one base currency unit."""

    base_currency: str
    quote_currency: str
    rate: Decimal

    def __init__(self, base_currency: str, quote_currency: str, rate: DecimalInput) -> None:
        """Require a positive rate and preserve identity for matching currencies."""

        base = _CurrencyCode(base_currency)
        quote = _CurrencyCode(quote_currency)
        multiplier = _ExactDecimal(rate)

        if multiplier <= 0 or (base == quote and multiplier != 1):
            raise ValueError("FX rate must be positive and equal one for the same currency")

        object.__setattr__(self, "base_currency", base)
        object.__setattr__(self, "quote_currency", quote)
        object.__setattr__(self, "rate", multiplier)

    def Convert(self, money: Money) -> Money:
        """Convert a base amount by exact multiplication with the supplied rate."""

        if money.currency != self.base_currency:
            raise ValueError("money currency must match the FX rate base currency")

        return Money(_ExactProduct(money.amount, self.rate), self.quote_currency)


@dataclass(frozen=True, slots=True)
class OrderCharges:
    """Unsigned costs for a single order, kept separate from clean consideration.

    Missing posted evidence is None. A posted zero is final and never falls
    back to the estimate. Interest can be denominated separately from fees.
    """

    estimated_fee: Money | None = None
    posted_fee: Money | None = None
    accrued_interest: Money | None = None

    def __post_init__(self) -> None:
        """Reject ambiguous costs and inconsistent currencies across fee revisions."""

        for amount in (self.estimated_fee, self.posted_fee, self.accrued_interest):
            if amount is not None and (not isinstance(amount, Money) or amount.amount < 0):
                raise ValueError("order charges must be non-negative money values")

        if (
            self.estimated_fee is not None
            and self.posted_fee is not None
            and self.estimated_fee.currency != self.posted_fee.currency
        ):
            raise ValueError("estimated and posted fees must use the same currency")


def CleanBondValue(quote: Quotation, nominal: Money, *, units: int = 1) -> Money:
    """Convert a percent-of-face quote into clean consideration for individual bonds.

    Nominal is the outstanding face value per bond at execution. The caller
    supplies bond count after converting lots. No interest or fees are added.
    """

    if not isinstance(quote, Quotation) or quote.unit != "percent" or quote.value <= 0:
        raise ValueError("bond price must be a positive percent quotation")

    if not isinstance(nominal, Money) or nominal.amount <= 0:
        raise ValueError("bond nominal must be positive money")

    if type(units) is not int or units <= 0:
        raise ValueError("bond units must be a positive integer")

    fraction = _ExactProduct(quote.value, Decimal("0.01"))
    per_bond = _ExactProduct(nominal.amount, fraction)

    return Money(_ExactProduct(per_bond, Decimal(units)), nominal.currency)
