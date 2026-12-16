"""Immutable terms and status observations alongside the shared reference types."""

from bisect import bisect_left
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta, timezone, tzinfo
from enum import StrEnum
from zoneinfo import ZoneInfo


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


class SessionKind(StrEnum):
    """Distinguish scheduled phases without inferring order eligibility."""

    MAIN = "main"
    PREMARKET = "premarket"
    OPENING_AUCTION = "opening_auction"
    CLOSING_AUCTION = "closing_auction"
    CLEARING = "clearing"
    EVENING = "evening"
    EVENING_OPENING_AUCTION = "evening_opening_auction"
    DEALER = "dealer"
    EXTENSION = "extension"


def _Instant(value: datetime) -> datetime:
    """Compare instants in UTC, including repeated wall times at a daylight saving transition."""

    if type(value) is not datetime or value.utcoffset() is None:
        raise ValueError("session time requires an exact datetime with an explicit timezone")

    instant = value.astimezone(UTC)

    if instant.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
        raise ValueError("nonexistent local session time")

    return instant


def _OwnedZone(value: tzinfo) -> tzinfo:
    """Admit standard immutable zones without retaining caller-controlled callbacks."""

    if type(value) not in (timezone, ZoneInfo):
        raise TypeError("calendar requires an immutable standard timezone")

    return value


def _ScheduleBounds(starts_at: datetime, ends_at: datetime) -> tuple[datetime, datetime]:
    """Use the same real UTC instants for a schedule request and its saved evidence."""

    if (
        not isinstance(starts_at, datetime)
        or not isinstance(ends_at, datetime)
        or starts_at.tzinfo is None
        or ends_at.tzinfo is None
    ):
        raise ValueError("calendar query bounds require explicit timezones")

    _OwnedZone(starts_at.tzinfo)
    _OwnedZone(ends_at.tzinfo)

    start = _Instant(starts_at)
    end = _Instant(ends_at)

    if start >= end:
        raise ValueError("calendar query bounds require an increasing interval")

    return start, end


@dataclass(frozen=True, slots=True)
class TradingSession:
    """One named phase with UTC bounds and an optional original provider type."""

    kind: SessionKind
    starts_at: datetime | None
    ends_at: datetime | None
    source_type: str | None = None

    def __post_init__(self) -> None:
        """Preserve partial observations without manufacturing the other boundary."""

        if not isinstance(self.kind, SessionKind):
            raise TypeError("expected a session kind")

        named = self.source_type is not None or self.kind is SessionKind.EXTENSION

        if named and (not isinstance(self.source_type, str) or not self.source_type.strip()):
            raise ValueError("missing provider session type")

        start = _Instant(self.starts_at) if self.starts_at is not None else None
        end = _Instant(self.ends_at) if self.ends_at is not None else None

        if (start is None and end is None) or (start is not None and end is not None and start >= end):
            raise ValueError("invalid trading session bounds")

        object.__setattr__(self, "starts_at", start)
        object.__setattr__(self, "ends_at", end)

    def Contains(self, instant: datetime) -> bool | None:
        """Include the opening instant, exclude the close, and report unknown for incomplete hours."""

        instant = _Instant(instant)

        if self.starts_at is None or self.ends_at is None:
            return None

        return self.starts_at <= instant < self.ends_at


@dataclass(frozen=True, slots=True)
class TradingDay:
    """A venue date with optional UTC main hours and separately reported phases."""

    venue: str
    day: date
    trading: bool
    opens_at: datetime | None
    closes_at: datetime | None
    phases: tuple[TradingSession, ...] = ()
    holiday: str | None = None
    shortened: bool | None = None

    def __post_init__(self) -> None:
        """Reject contradictory closures and keep the original five-field constructor usable."""

        if not isinstance(self.venue, str) or not self.venue.strip() or type(self.day) is not date:
            raise ValueError("a trading day requires a venue and date")

        if type(self.trading) is not bool or (self.shortened is not None and type(self.shortened) is not bool):
            raise TypeError("trading and shortened flags must be booleans")

        if not isinstance(self.phases, tuple) or not all(
            isinstance(phase, TradingSession) and phase.kind is not SessionKind.MAIN for phase in self.phases
        ):
            raise TypeError("additional phases require a tuple of non-main sessions")

        if self.holiday is not None and (not isinstance(self.holiday, str) or not self.holiday.strip() or self.trading):
            raise ValueError("a named holiday requires a closed day")

        has_hours = self.opens_at is not None or self.closes_at is not None
        exchange_hours = any(phase.kind not in (SessionKind.DEALER, SessionKind.EXTENSION) for phase in self.phases)

        if not self.trading and (has_hours or exchange_hours or self.shortened is not None):
            raise ValueError("a closed day cannot have exchange sessions or a shortened schedule")

        if has_hours:
            main = TradingSession(SessionKind.MAIN, self.opens_at, self.closes_at)
            object.__setattr__(self, "opens_at", main.starts_at)
            object.__setattr__(self, "closes_at", main.ends_at)

    def Sessions(self) -> tuple[TradingSession, ...]:
        """Return the main span if reported, followed by phases that may overlap it."""

        if self.opens_at is None and self.closes_at is None:
            return self.phases

        return (TradingSession(SessionKind.MAIN, self.opens_at, self.closes_at), *self.phases)


@dataclass(frozen=True, slots=True)
class TradingCalendar:
    """One provider, venue and optional query interval.

    ``days=None`` means unavailable and an empty tuple means a successful
    empty read.  A pair of UTC-normalized bounds ties provider evidence to the
    exact query that produced it; legacy locally constructed calendars may
    omit both bounds but cannot satisfy an interval-scoped connector read.
    """

    provider: str
    venue: str
    zone: tzinfo
    days: tuple[TradingDay, ...] | None
    starts_at: datetime | None = None
    ends_at: datetime | None = None

    def __post_init__(self) -> None:
        """Order venue dates and reject mismatched or duplicate observations."""

        if not all(isinstance(item, str) and item.strip() for item in (self.provider, self.venue)):
            raise ValueError("calendar requires provider and venue")

        _OwnedZone(self.zone)

        if (self.starts_at is None) != (self.ends_at is None):
            raise ValueError("calendar query bounds must be provided together")

        if self.starts_at is not None and self.ends_at is not None:
            starts_at, ends_at = _ScheduleBounds(self.starts_at, self.ends_at)
            object.__setattr__(self, "starts_at", starts_at)
            object.__setattr__(self, "ends_at", ends_at)

        if self.days is None:
            return

        if not isinstance(self.days, tuple) or not all(isinstance(day, TradingDay) for day in self.days):
            raise ValueError("expected immutable days for one venue")

        days = tuple(
            TradingDay(
                day.venue,
                day.day,
                day.trading,
                day.opens_at,
                day.closes_at,
                tuple(
                    TradingSession(phase.kind, phase.starts_at, phase.ends_at, phase.source_type)
                    for phase in day.phases
                ),
                day.holiday,
                day.shortened,
            )
            for day in self.days
        )

        if any(day.venue != self.venue for day in days):
            raise ValueError("expected immutable days for one venue")

        if len({day.day for day in days}) != len(days):
            raise ValueError("duplicate trading date")

        if self.starts_at is not None and self.ends_at is not None:
            first = self.starts_at.astimezone(self.zone).date()
            last = (self.ends_at - timedelta(microseconds=1)).astimezone(self.zone).date()

            if any(not first <= day.day <= last for day in days):
                raise ValueError("trading date outside calendar query interval")

        object.__setattr__(self, "days", tuple(sorted(days, key=lambda row: row.day)))

    def On(self, day: date) -> TradingDay | None:
        """Look up an exchange date without inventing a holiday for an absent row."""

        if type(day) is not date:
            raise TypeError("expected a calendar date")

        days = self.days or ()
        index = bisect_left(days, day, key=lambda row: row.day)

        return days[index] if index < len(days) and days[index].day == day else None
