"""Provider-neutral option terms for a single listing, independent of order permissions."""

from collections.abc import Hashable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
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


def _Utc(instant: datetime) -> datetime:
    """Canonicalize zero-offset instants, including the repeated hour at a time change."""

    if not isinstance(instant, datetime) or instant.utcoffset() != timedelta(0):
        raise ValueError("option time must be in UTC")

    return instant.astimezone(UTC).replace(fold=0)


def _Identifiers(reference: Instrument) -> set[Hashable]:
    """Use all known identities, including aliases when supplied by the reference."""

    provider = getattr(reference, "provider", None)
    aliases = getattr(reference, "aliases", ())

    if not isinstance(provider, str) or not provider.strip() or getattr(reference, "primary", None) is None:
        raise ValueError("option reference requires a provider and a primary identifier")

    if not isinstance(aliases, tuple):
        raise TypeError("expected immutable option aliases")

    return {reference.primary, *aliases}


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

        object.__setattr__(self, "expires_at", _Utc(self.expires_at))
        listing = _Identifiers(self.instrument)
        asset = _Identifiers(self.underlying)

        if self.instrument.provider != self.underlying.provider or listing & asset:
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

        return _Utc(at) >= self.expires_at
