"""Validate complete candle intervals against exchange sessions without I/O."""

from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
from decimal import Decimal
from itertools import pairwise
from zoneinfo import ZoneInfo

from tksbrokerapi.connectors.contract import InstrumentRef, NativeIdentifier
from tksbrokerapi.deals_series import DealInterval
from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.domain.records import (
    SessionKind,
    TradingCalendar,
    TradingDay,
    TradingSession,
)


def _Instant(value: datetime) -> datetime:
    """Normalize one representable aware instant without guessing a timezone."""

    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("series timestamps require an explicit timezone")

    instant = value.astimezone(UTC)
    canonical = datetime.fromisoformat(instant.isoformat()).replace(fold=0)

    if instant.astimezone(value.tzinfo).replace(tzinfo=None) != value.replace(tzinfo=None):
        raise ValueError("nonexistent local series time")

    if instant != canonical:
        raise ValueError("series timestamps must be representable at microsecond precision")

    return canonical


def _Instrument(value: object) -> InstrumentRef:
    """Require exact immutable provider identities at the alignment boundary."""

    if type(value) is not InstrumentRef or type(value.provider) is not str or type(value.aliases) is not tuple:
        raise TypeError("expected an exact instrument reference")

    try:
        InstrumentRef.__post_init__(value)

    except AttributeError as error:
        raise TypeError("instrument reference is missing owned contract fields") from error

    identifiers = (value.primary, *value.aliases)

    if any(
        type(item) is not NativeIdentifier
        or type(item.namespace) is not str or type(item.value) is not str
        for item in identifiers
    ):
        raise TypeError("expected exact native instrument identifiers")

    for identifier in identifiers:
        NativeIdentifier.__post_init__(identifier)

    if len({item.namespace for item in identifiers}) != len(identifiers):
        raise ValueError("instrument identifier namespaces must be unique")

    return value


def _CopyInstrument(value: object) -> InstrumentRef:
    """Detach one validated instrument graph from caller-owned frozen shells."""

    instrument = _Instrument(value)

    return InstrumentRef(
        instrument.provider,
        NativeIdentifier(instrument.primary.namespace, instrument.primary.value),
        tuple(NativeIdentifier(item.namespace, item.value) for item in instrument.aliases),
    )


def _Calendar(value: object, provider: str) -> TradingCalendar:
    """Require one exact immutable calendar scope, including an explicit result."""

    if (
        type(value) is not TradingCalendar or type(value.provider) is not str
        or type(value.venue) is not str or value.provider != provider
    ):
        raise ValueError("calendar and candle instrument require one provider")

    if value.days is None:
        raise ValueError("an unavailable calendar cannot validate candle sessions")

    if type(value.days) is not tuple:
        raise TypeError("calendar days must be an immutable tuple")

    try:
        TradingCalendar.__post_init__(value)

    except AttributeError as error:
        raise TypeError("calendar is missing owned contract fields") from error

    # Validate all owned nested day/session values even for an empty candle range.
    _Sessions(value, SessionKind.MAIN)

    return value


def _CopyCalendar(value: object, provider: str) -> TradingCalendar:
    """Detach all owned calendar values after validating the nested sessions."""

    calendar = _Calendar(value, provider)
    assert calendar.days is not None

    if type(calendar.zone) not in (timezone, ZoneInfo):
        raise TypeError("calendar zone must be an immutable standard timezone")

    days = tuple(
        TradingDay(
            day.venue,
            day.day,
            day.trading,
            day.opens_at,
            day.closes_at,
            tuple(
                TradingSession(
                    session.kind, session.starts_at, session.ends_at, session.source_type,
                )
                for session in day.phases
            ),
            day.holiday,
            day.shortened,
        )
        for day in calendar.days
    )

    # Preserve query provenance when detaching an interval-scoped calendar.
    return replace(calendar, days=days)


def _CalendarCovers(calendar: TradingCalendar, bar: CandleBar) -> None:
    """Require coverage of the entire bar when the calendar carries query bounds."""

    start = getattr(calendar, "starts_at", None)
    end = getattr(calendar, "ends_at", None)

    if start is None and end is None:
        return

    if start is None or end is None or bar.start < start or bar.end > end:
        raise ValueError("candle interval falls outside the calendar query interval")


def _Quote(value: object, unit: str) -> Quotation:
    """Require an exact finite quotation in the selected native unit."""

    if (
        type(value) is not Quotation or type(value.value) is not Decimal
        or not value.value.is_finite() or type(value.unit) is not str or value.unit != unit
    ):
        raise ValueError("candle quotations must use the exact selected unit")

    return value


@dataclass(frozen=True, slots=True)
class CandleBar:
    """One complete provider-neutral OHLCV interval with explicit provenance."""

    instrument: InstrumentRef
    index: int | str
    start: datetime
    end: datetime
    open: Quotation
    high: Quotation
    low: Quotation
    close: Quotation
    volume: Decimal
    volume_unit: str
    session: SessionKind
    source: str
    source_at: datetime
    revision: str | None = None
    complete: bool = True

    def __post_init__(self) -> None:
        """Reject ambiguous identities, units, clocks and incomplete bars."""

        _Instrument(self.instrument)

        if type(self.index) is not int and not (
            type(self.index) is str and self.index and self.index == self.index.strip()
        ):
            raise ValueError("expected an integer or canonical text candle index")

        start, end, source_at = _Instant(self.start), _Instant(self.end), _Instant(self.source_at)

        if end <= start:
            raise ValueError("a candle interval must have positive duration")

        if source_at < end:
            raise ValueError("a complete candle cannot be observed before its interval ends")

        if type(self.session) is not SessionKind:
            raise TypeError("a candle requires an exact session kind")

        if type(self.source) is not str or not self.source.strip():
            raise ValueError("a candle requires a source")

        if self.revision is not None and (
            type(self.revision) is not str or not self.revision or self.revision != self.revision.strip()
        ):
            raise ValueError("a candle revision must be canonical when supplied")

        if type(self.complete) is not bool or not self.complete:
            raise ValueError("only a confirmed complete candle can enter an aligned series")

        if type(self.volume) is not Decimal or not self.volume.is_finite() or self.volume < 0:
            raise ValueError("candle volume must be an exact nonnegative decimal")

        if type(self.volume_unit) is not str or not self.volume_unit or self.volume_unit != self.volume_unit.strip():
            raise ValueError("candle volume requires an exact unit")

        unit = self.open.unit if type(self.open) is Quotation and type(self.open.unit) is str else ""
        opening, high, low, close = (
            _Quote(self.open, unit), _Quote(self.high, unit),
            _Quote(self.low, unit), _Quote(self.close, unit),
        )

        if unit == "" or low.value > min(opening.value, close.value) or high.value < max(opening.value, close.value):
            raise ValueError("candle high and low must contain its open and close")

        if low.value <= 0 or low.value > high.value:
            raise ValueError("candle prices must be positive with low not above high")

        object.__setattr__(self, "start", start)
        object.__setattr__(self, "end", end)
        object.__setattr__(self, "source_at", source_at)


def _Bar(value: object) -> CandleBar:
    """Revalidate an exact bar so low-level construction cannot bypass its contract."""

    if type(value) is not CandleBar:
        raise TypeError("expected an exact owned candle bar")

    try:
        CandleBar.__post_init__(value)

    except AttributeError as error:
        raise TypeError("candle bar is missing owned contract fields") from error

    return value


def _CopyBar(value: object) -> CandleBar:
    """Detach a validated candle and its nested identity and quotation values."""

    bar = _Bar(value)

    return CandleBar(
        _CopyInstrument(bar.instrument), bar.index, bar.start, bar.end,
        Quotation(bar.open.value, bar.open.unit), Quotation(bar.high.value, bar.high.unit),
        Quotation(bar.low.value, bar.low.unit), Quotation(bar.close.value, bar.close.unit),
        bar.volume, bar.volume_unit, bar.session, bar.source, bar.source_at, bar.revision, bar.complete,
    )


def _Cadence(bar: CandleBar, session: tuple[datetime, datetime], interval: timedelta) -> None:
    """Anchor full and truncated closing bars to the selected session phase."""

    phase = bar.start - session[0]
    duration = bar.end - bar.start

    if phase < timedelta() or phase % interval != timedelta():
        raise ValueError("candle start is off the selected session cadence")

    if duration != interval and (duration >= interval or bar.end != session[1]):
        raise ValueError("candle duration differs from the selected interval away from session close")


def _Correction(left: CandleBar, right: CandleBar) -> CandleBar:
    """Choose a later explicit revision independently of overlapping page order."""

    if left == right:
        return left

    if (
        left.index != right.index or (left.start, left.end) != (right.start, right.end)
        or left.session is not right.session or left.source != right.source
        or left.revision is None or right.revision is None
        or left.revision == right.revision or left.source_at == right.source_at
    ):
        raise ValueError("conflicting duplicate candle evidence")

    return max((left, right), key=lambda bar: bar.source_at)


@dataclass(frozen=True, slots=True)
class AlignedCandleSeries:
    """Deduplicated candles and their exact half-open Deals coordinates."""

    instrument: InstrumentRef
    calendar: TradingCalendar
    interval: timedelta
    quote_unit: str
    volume_unit: str
    bars: tuple[CandleBar, ...]

    def __post_init__(self) -> None:
        """Keep direct construction from bypassing the validated alignment boundary."""

        instrument = _CopyInstrument(self.instrument)
        calendar = _CopyCalendar(self.calendar, instrument.provider)

        if type(self.interval) is not timedelta or self.interval <= timedelta():
            raise ValueError("aligned series requires a positive exact interval")

        if type(self.bars) is not tuple:
            raise TypeError("aligned series requires immutable bars")

        for unit in (self.quote_unit, self.volume_unit):
            if type(unit) is not str or not unit or unit != unit.strip():
                raise ValueError("aligned series units must be canonical nonempty text")

        indexes: set[int | str] = set()
        bounds: set[tuple[datetime, datetime]] = set()

        bars = tuple(_CopyBar(value) for value in self.bars)

        for bar in bars:

            if (
                bar.instrument != instrument
                or bar.open.unit != self.quote_unit or bar.volume_unit != self.volume_unit
            ):
                raise ValueError("aligned series contains foreign candle evidence")

            _CalendarCovers(calendar, bar)

            if bar.index in indexes or (bar.start, bar.end) in bounds:
                raise ValueError("aligned series contains duplicate candle evidence")

            matches = [
                session for session in _Sessions(calendar, bar.session)
                if session[0] <= bar.start and bar.end <= session[1]
            ]

            if len(matches) != 1:
                raise ValueError("aligned candle does not belong to one complete exchange session")

            _Cadence(bar, matches[0], self.interval)

            indexes.add(bar.index)
            bounds.add((bar.start, bar.end))

        if tuple(sorted(bars, key=lambda row: row.start)) != bars:
            raise ValueError("aligned candles must be ordered")

        if any(left.end > right.start for left, right in pairwise(bars)):
            raise ValueError("aligned candle intervals overlap")

        object.__setattr__(self, "instrument", instrument)
        object.__setattr__(self, "calendar", calendar)
        object.__setattr__(self, "bars", bars)

    @property
    def Intervals(self) -> tuple[DealInterval, ...]:
        """Expose the same sparse indexes and bounds to the Deals projection."""

        return tuple(DealInterval(bar.index, bar.start, bar.end) for bar in self.bars)


def _Sessions(calendar: TradingCalendar, kind: SessionKind) -> tuple[tuple[datetime, datetime], ...]:
    """Select only complete exchange intervals of the requested kind."""

    assert calendar.days is not None
    sessions: list[tuple[datetime, datetime]] = []

    for day in calendar.days:
        if (
            type(day) is not TradingDay or type(day.venue) is not str or type(day.day) is not date
            or type(day.trading) is not bool or type(day.phases) is not tuple
            or (day.holiday is not None and type(day.holiday) is not str)
            or (day.shortened is not None and type(day.shortened) is not bool)
        ):
            raise TypeError("calendar days require exact owned values")

        try:
            TradingDay.__post_init__(day)

        except AttributeError as error:
            raise TypeError("calendar day is missing owned contract fields") from error

        for session in day.Sessions():
            if (
                type(session) is not TradingSession or type(session.kind) is not SessionKind
                or (session.starts_at is not None and type(session.starts_at) is not datetime)
                or (session.ends_at is not None and type(session.ends_at) is not datetime)
                or (session.source_type is not None and type(session.source_type) is not str)
            ):
                raise TypeError("calendar sessions require exact owned values")

            try:
                TradingSession.__post_init__(session)

            except AttributeError as error:
                raise TypeError("calendar session is missing owned contract fields") from error

            start, end = session.starts_at, session.ends_at

            if session.kind is kind:
                if start is None or end is None:
                    raise ValueError("selected session kind has incomplete bounds")

                sessions.append((start, end))

    return tuple(sessions)


def AlignCandles(
    instrument: InstrumentRef,
    calendar: TradingCalendar,
    bars: tuple[CandleBar, ...],
    *,
    interval: timedelta,
    quote_unit: str,
    volume_unit: str,
) -> AlignedCandleSeries:
    """Deduplicate exact page overlap and validate every bar against one session."""

    instrument = _CopyInstrument(instrument)

    calendar = _CopyCalendar(calendar, instrument.provider)

    if type(bars) is not tuple:
        raise TypeError("candle evidence must be an immutable tuple")

    if type(interval) is not timedelta or interval <= timedelta():
        raise ValueError("series alignment requires a positive exact interval")

    for unit in (quote_unit, volume_unit):
        if type(unit) is not str or not unit or unit != unit.strip():
            raise ValueError("series units must be canonical nonempty text")

    by_index: dict[int | str, list[CandleBar]] = {}
    by_bounds: dict[tuple[datetime, datetime], list[CandleBar]] = {}

    for value in bars:
        bar = _CopyBar(value)

        if bar.instrument != instrument:
            raise ValueError("candle evidence crosses instrument identities")

        if bar.open.unit != quote_unit or bar.volume_unit != volume_unit:
            raise ValueError("candle evidence crosses quotation or volume units")

        _CalendarCovers(calendar, bar)

        prior_index = by_index.get(bar.index)
        prior_bounds = by_bounds.get((bar.start, bar.end))

        if prior_index is not None or prior_bounds is not None:
            if prior_index is None or prior_bounds is None or prior_index is not prior_bounds:
                raise ValueError("conflicting duplicate candle evidence")

            # Compare against every observation.  Retaining only a rolling
            # winner could hide an equal-timestamp conflict behind a newer
            # revision and make acceptance depend on page order.
            for prior in prior_index:
                _Correction(prior, bar)

            prior_index.append(bar)

            continue

        matches = [
            bounds for bounds in _Sessions(calendar, bar.session)
            if bounds[0] <= bar.start and bar.end <= bounds[1]
        ]

        if len(matches) != 1:
            raise ValueError("candle interval does not belong to one complete exchange session")

        _Cadence(bar, matches[0], interval)

        evidence = [bar]
        by_index[bar.index] = evidence
        by_bounds[(bar.start, bar.end)] = evidence

    winners = (max(evidence, key=lambda row: row.source_at) for evidence in by_index.values())
    ordered = tuple(sorted(winners, key=lambda row: row.start))

    if any(left.end > right.start for left, right in pairwise(ordered)):
        raise ValueError("candle intervals overlap")

    return AlignedCandleSeries(instrument, calendar, interval, quote_unit, volume_unit, ordered)
