"""Provider-neutral option terms for a single listing, independent of order permissions."""

from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum

from tksbrokerapi.domain.market import Instrument
from tksbrokerapi.domain.money import Money, _CurrencyCode


class OptionSide(StrEnum):
    """The holder's right, independent of any order direction."""

    CALL = "call"
    PUT = "put"


class ExerciseStyle(StrEnum):
    """When the right may be exercised."""

    AMERICAN = "american"
    EUROPEAN = "european"


class OptionSettlement(StrEnum):
    """How the obligation is discharged on exercise."""

    PHYSICAL = "physical"
    CASH = "cash"


class OptionPayment(StrEnum):
    """How the option itself is paid for."""

    PREMIUM = "premium"
    MARGIN = "margin"


def _CheckUtc(instant: datetime) -> None:
    """Require UTC at both ends of an expiry comparison."""

    if not isinstance(instant, datetime) or instant.utcoffset() != timedelta(0):
        raise ValueError("option time must be in UTC")


@dataclass(frozen=True, slots=True, kw_only=True)
class OptionTerms:
    """A positive cash strike per underlying unit and an explicit expiry instant.

    Multiplier counts underlying units per contract. Lot size counts contracts
    per lot. Neither can replace the other. Missing optional terms stay unknown.
    """

    instrument: Instrument
    underlying: Instrument
    side: OptionSide
    strike: Money
    expires_at: datetime
    multiplier: Decimal | None = None
    lot_size: int | None = None
    exercise_style: ExerciseStyle | None = None
    settlement: OptionSettlement | None = None
    payment: OptionPayment | None = None
    settlement_currency: str | None = None

    def __post_init__(self) -> None:
        """Reject contradictory identities, inexact sizes and untyped contract fields."""

        _CheckUtc(self.expires_at)

        if self.instrument.provider != self.underlying.provider or self.instrument.primary == self.underlying.primary:
            raise ValueError("option and underlying must be distinct and share a provider")

        if not isinstance(self.side, OptionSide):
            raise TypeError("expected an option side")

        if not isinstance(self.strike, Money) or self.strike.amount <= 0:
            raise ValueError("expected a positive cash strike")

        if self.multiplier is not None and (
            not isinstance(self.multiplier, Decimal) or not self.multiplier.is_finite() or self.multiplier <= 0
        ):
            raise ValueError("option multiplier must be a positive finite Decimal")

        if self.lot_size is not None and (type(self.lot_size) is not int or self.lot_size <= 0):
            raise ValueError("option lot size must be a positive integer")

        for value, kind in (
            (self.exercise_style, ExerciseStyle), (self.settlement, OptionSettlement), (self.payment, OptionPayment),
        ):
            if value is not None and not isinstance(value, kind):
                raise TypeError(f"expected {kind.__name__}")

        if self.settlement_currency is not None:
            object.__setattr__(self, "settlement_currency", _CurrencyCode(self.settlement_currency))

    def IsExpired(self, at: datetime) -> bool:
        """Treat equality as expired. A future expiry alone cannot establish tradability."""

        _CheckUtc(at)

        return at >= self.expires_at
