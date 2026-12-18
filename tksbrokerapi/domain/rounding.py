"""Versioned ISO 4217 result precision for ADR 0015, independent of order and posting rules."""

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import ROUND_HALF_EVEN, Context, Decimal, InvalidOperation, Overflow
from types import MappingProxyType

from tksbrokerapi.domain.money import Money, _TickRatio

# SIX List One, publication 2026-09-17. Entries with no numeric minor unit have no rule.
POLICY_VERSION = "ISO4217-2026-09-17/v1"
_CODES = {
    0: (
        "BIF CLP DJF GNF ISK JPY KMF KRW PYG RWF UGX UYI VND VUV XAF XOF XPF"
    ),
    2: (
        "AED AFN ALL AMD AOA ARS AUD AWG AZN BAM BBD BDT BMD BND BOB BOV BRL BSD BTN BWP BYN BZD CAD CDF CHE "
        "CHF CHW CNY COP COU CRC CUP CVE CZK DKK DOP DZD EGP ERN ETB EUR FJD FKP GBP GEL GHS GIP GMD GTQ GYD "
        "HKD HNL HTG HUF IDR ILS INR IRR JMD KES KGS KHR KPW KYD KZT LAK LBP LKR LRD LSL MAD MDL MGA MKD MMK "
        "MNT MOP MRU MUR MVR MWK MXN MXV MYR MZN NAD NGN NIO NOK NPR NZD PAB PEN PGK PHP PKR PLN QAR RON RSD "
        "RUB SAR SBD SCR SDG SEK SGD SHP SLE SOS SRD SSP STN SVC SYP SZL THB TJS TMT TOP TRY TTD TWD TZS UAH "
        "USD USN UYU UZS VED VES WST XAD XCD XCG YER ZAR ZMW ZWG"
    ),
    3: (
        "BHD IQD JOD KWD LYD OMR TND"
    ),
    4: (
        "CLF UYW"
    ),
}
_UNITS = MappingProxyType({
    code: Decimal((0, (1,), -digits))
    for digits, codes in _CODES.items() for code in codes.split()
})


@dataclass(frozen=True, slots=True)
class CurrencyRule:
    """Resolve the reporting unit once and round only final, independently computed results."""

    currency: str
    version: str = POLICY_VERSION

    def __post_init__(self) -> None:
        """Reject invalid identifiers or unsupported replay versions before rounding."""

        if (
            not isinstance(self.currency, str) or not self.currency or not self.currency.isascii()
            or not self.currency.isprintable() or " " in self.currency
        ):
            raise ValueError("expected an ASCII currency identifier")

        if self.version != POLICY_VERSION:
            raise ValueError("unsupported currency policy version")

        object.__setattr__(self, "currency", self.currency.upper())

    @property
    def MinorUnit(self) -> Decimal | None:
        """Return the versioned currency quantum, never an inferred fallback."""

        return _UNITS.get(self.currency)

    def Round(self, amount: Decimal | None) -> Decimal | None:
        """Produce a half-even presentation copy without inheriting the caller's decimal context."""

        if amount is None:
            return None

        if not isinstance(amount, Decimal) or not amount.is_finite():
            raise ValueError("expected a finite Decimal result")

        unit = self.MinorUnit

        if unit is None:
            return None

        # A compact exponent must not expand into an unbounded fixed-point result.
        digits = max(1, amount.adjusted() - unit.adjusted() + 2) if amount else 1

        if digits > len(amount.as_tuple().digits) + 1000:
            raise ValueError("monetary result exceeds the fixed-point output limit")

        context = Context(prec=digits, rounding=ROUND_HALF_EVEN, traps=[InvalidOperation, Overflow])
        result = context.quantize(amount, unit)

        return result if result else result.copy_abs()

    def RoundMean(self, total: Decimal, count: int) -> Decimal | None:
        """Round an exact rational mean once, even when its decimal expansion repeats."""

        if not isinstance(total, Decimal) or not total.is_finite() or type(count) is not int or count < 1:
            raise ValueError("expected an exact total and a positive sample count")

        unit = self.MinorUnit

        if unit is None:
            return None

        # Fraction uses nearest-even without a decimal intermediate.
        ticks = Decimal(round(_TickRatio(total, unit) / count)).as_tuple()

        return Decimal((ticks.sign, ticks.digits, unit.adjusted()))

    def Fields(self) -> dict[str, object]:
        """Record the exact rule or its absence in every derived monetary block."""

        return {
            "currency": self.currency, "version": self.version, "minor_unit": self.MinorUnit,
            "rounding": ROUND_HALF_EVEN if self.MinorUnit is not None else None,
            "status": "known" if self.MinorUnit is not None else "unknown_minor_unit",
        }

    def Results(self, amounts: Mapping[str, Decimal | None]) -> dict[str, object]:
        """Project named display amounts alongside the rule, leaving the original fields intact."""

        return {"rule": self.Fields(), "values": {key: self.Round(value) for key, value in amounts.items()}}


def MonetaryResult(value: Money) -> dict[str, object]:
    """Pair a final Money value from any instrument with its display copy and replay rule."""

    if not isinstance(value, Money):
        raise TypeError("expected an exact monetary result")

    rule = CurrencyRule(value.currency)

    return {"exact": value.amount, "rounded": rule.Round(value.amount), "rule": rule.Fields()}
