"""Immutable terms and status observations alongside the shared reference types."""

from dataclasses import dataclass
from datetime import date, datetime


@dataclass(frozen=True, slots=True)
class InstrumentTerms[Reference, Quote]:
    """Venue-specific terms of an instrument. Missing terms cannot size a trade."""

    instrument: Reference
    symbol: str
    board: str | None
    venue: str | None
    lot_size: int | None
    tick: Quote | None


@dataclass(frozen=True, slots=True)
class AccountDetails[Account]:
    """An account reference and its normalized lifecycle state."""

    account: Account
    status: str
    source_status: str | None


@dataclass(frozen=True, slots=True)
class OrderUpdate[Reference]:
    """Reported order progress in lots, separate from confirmed custody reservations."""

    instrument: Reference
    order_id: str
    request_id: str | None
    side: str
    status: str
    requested_lots: int | None
    filled_lots: int | None
    source_side: str | None
    source_status: str | None


@dataclass(frozen=True, slots=True)
class TradingDay:
    """One venue's trading date and optional main session bounds in UTC."""

    venue: str
    day: date
    trading: bool
    opens_at: datetime | None
    closes_at: datetime | None
