"""Fixed exchange schedules across a year change, independent of host timezone and network."""

from dataclasses import replace
from datetime import UTC, date, datetime
from zoneinfo import ZoneInfo

import pytest

from tksbrokerapi.connectors.tinvest.mapping import ExchangeCalendar, Schedule
from tksbrokerapi.domain.records import (
    SessionKind,
    TradingCalendar,
    TradingDay,
    TradingSession,
)

MOSCOW = ZoneInfo("Europe/Moscow")
YEAR_END = date(2026, 12, 31)
NEW_YEAR = date(2027, 1, 1)
OPEN = datetime(2026, 12, 31, 7, tzinfo=UTC)
CLOSE = datetime(2026, 12, 31, 11, tzinfo=UTC)
SHORT = {
    "date": "2026-12-31T00:00:00+03:00", "isTradingDay": True,
    "startTime": "2026-12-31T10:00:00+03:00", "endTime": "2026-12-31T11:00:00Z",
}
CLOSED = {"date": "2027-01-01T00:00:00+03:00", "isTradingDay": False}
VENUE = {"exchange": "X", "days": [CLOSED, SHORT]}


def test_ExchangeCalendar():
    """Match one exchange to a second provider's declared short day and named holiday."""

    other = {"exchange": "Y", "days": [dict(CLOSED, isTradingDay=True)]}
    mapped = ExchangeCalendar({"exchanges": [other, VENUE]}, "X", zone=MOSCOW)
    short = TradingDay("X", YEAR_END, True, OPEN, CLOSE, shortened=True)
    holiday = TradingDay("X", NEW_YEAR, False, None, None, holiday="New Year")
    reference = TradingCalendar("test-provider", "X", MOSCOW, (short, holiday))

    assert mapped.provider == "t-invest" and mapped.zone == MOSCOW, "Calendar lost source or exchange zone"
    assert mapped.days == (replace(short, shortened=None), replace(holiday, holiday=None)), (
        "Keep venue-local dates and actual hours without guessing holiday names or a short-day flag"
    )
    assert mapped.On(YEAR_END).Sessions() == reference.On(YEAR_END).Sessions(), "UTC intervals diverged"
    assert mapped.On(NEW_YEAR).Sessions() == (), "A holiday acquired a session"
    assert mapped.On(date(2027, 1, 2)) is None, "A gap became a scheduled closure"


def test_Availability():
    """Distinguish unavailable schedules, no returned dates and missing trading hours."""

    assert ExchangeCalendar(None, "X").days is None, "Unavailable calendar became a successful read"
    assert ExchangeCalendar({"exchanges": [VENUE]}, "Y").days is None, "A different venue supplied hours"
    assert ExchangeCalendar({"exchanges": [dict(VENUE, days=[])]}, "X").days == (), "Empty response changed"
    unknown, = Schedule(dict(VENUE, days=[dict(CLOSED, isTradingDay=True)]))
    assert unknown.trading and not unknown.Sessions(), "Unreported hours became a full-day session"

    with pytest.raises(TypeError, match="calendar date"):
        ExchangeCalendar(None, "X").On(OPEN)


def test_QueryIntervalEvidence():
    """Normalize complete query bounds and reject partial or ambiguous provenance."""

    local_start = datetime(2026, 12, 31, 10, tzinfo=MOSCOW)
    local_end = datetime(2027, 1, 1, 10, tzinfo=MOSCOW)
    calendar = ExchangeCalendar(
        None, "X", zone=MOSCOW, starts_at=local_start, ends_at=local_end,
    )
    assert (calendar.starts_at, calendar.ends_at) == (
        local_start.astimezone(UTC), local_end.astimezone(UTC),
    )

    invalid = (
        {"starts_at": local_start},
        {"ends_at": local_end},
        {"starts_at": local_start.replace(tzinfo=None), "ends_at": local_end},
        {"starts_at": local_end, "ends_at": local_start},
    )

    for bounds in invalid:
        with pytest.raises(ValueError):
            ExchangeCalendar(None, "X", zone=MOSCOW, **bounds)


def test_CalendarDetachesCallerOwnedDaysAndPhases():
    """Mutation of validated inputs cannot alter cached calendar evidence."""

    phase = TradingSession(SessionKind.CLEARING, OPEN, CLOSE)
    day = TradingDay("X", YEAR_END, True, OPEN, CLOSE, (phase,))
    calendar = TradingCalendar(
        "test-provider",
        "X",
        MOSCOW,
        (day,),
        datetime(2026, 12, 30, 21, tzinfo=UTC),
        datetime(2026, 12, 31, 21, tzinfo=UTC),
    )

    object.__setattr__(phase, "ends_at", datetime(2030, 1, 1, tzinfo=UTC))
    object.__setattr__(day, "day", date(2020, 1, 1))

    assert calendar.days is not None and calendar.days[0].day == YEAR_END
    clearing, = calendar.days[0].phases
    assert clearing.ends_at == CLOSE


def test_ProviderPhases():
    """Preserve auctions, clearing, dealer hours, overnight trading and unknown interval types."""

    bounds = {"startTs": "2026-12-31T20:00:00Z", "endTs": "2027-01-01T00:00:00Z"}
    row = dict(
        SHORT,
        premarketStartTime="2026-12-31T05:00:00Z", premarketEndTime="2026-12-31T06:00:00Z",
        openingAuctionStartTime="2026-12-31T06:00:00Z", openingAuctionEndTime="2026-12-31T07:00:00Z",
        clearingStartTime="2026-12-31T09:00:00Z", clearingEndTime="2026-12-31T09:05:00Z",
        closingAuctionStartTime="2026-12-31T11:00:00Z", closingAuctionEndTime="2026-12-31T11:10:00Z",
        eveningOpeningAuctionStartTime="2026-12-31T15:00:00Z",
        eveningStartTime="2026-12-31T16:00:00Z", eveningEndTime="2026-12-31T20:00:00Z",
        intervals=[
            {"type": "dealer_regular_trading_session", "interval": bounds},
            {"type": "custom_window", "interval": bounds},
        ],
    )
    day, = Schedule(dict(VENUE, days=[row]), zone=MOSCOW)
    phases = {phase.kind: phase for phase in day.Sessions()}
    assert phases.keys() == set(SessionKind), "The connector dropped or merged named phases"
    assert phases[SessionKind.EVENING_OPENING_AUCTION].Contains(OPEN) is None, "Invented auction end"
    assert phases[SessionKind.EXTENSION].source_type == "custom_window", "Original interval name was lost"
    changeover = datetime(2026, 12, 31, 20, tzinfo=UTC)
    assert not phases[SessionKind.EVENING].Contains(changeover), "Closing instant counted twice"
    assert phases[SessionKind.DEALER].Contains(changeover), "Opening instant omitted"
    bounds.clear()
    assert phases[SessionKind.DEALER].ends_at.date() == NEW_YEAR, "Overnight boundary or immutability lost"


def test_DealerOutsideExchangeHours():
    """A dealer window on a closure cannot open the exchange or revive placeholder hours."""

    dealer = {
        "type": "dealer_regular_trading_session",
        "interval": {"startTs": "2027-01-01T04:00:00Z", "endTs": "2027-01-01T06:00:00Z"},
    }
    row = dict(CLOSED, startTime="1970-01-01T00:00:00Z", intervals=[dealer])
    day, = Schedule(dict(VENUE, days=[row]), zone=MOSCOW)
    assert not day.trading and day.opens_at is None, "Dealer data opened the exchange"
    phase, = day.Sessions()
    assert phase.kind == SessionKind.DEALER, "Dealer hours disappeared on a venue holiday"


def test_DaylightSavingFold():
    """The repeated New York wall clock hour spans one full hour in UTC."""

    zone = ZoneInfo("America/New_York")
    first = datetime(2026, 11, 1, 1, 30, tzinfo=zone)
    second = first.replace(fold=1)
    window = TradingSession(SessionKind.MAIN, first, second)
    assert (window.ends_at - window.starts_at).total_seconds() == 3600, "Ambiguous clock times collapsed"
    assert window.Contains(first) and not window.Contains(second), "Fold changed the half-open interval"

    with pytest.raises(ValueError, match="timezone"):
        window.Contains(first.replace(tzinfo=None))

    with pytest.raises(ValueError, match="nonexistent"):
        TradingSession(SessionKind.MAIN, datetime(2026, 3, 8, 2, 30, tzinfo=zone), None)


@pytest.mark.parametrize("bad", [
    {"isTradingDay": 1}, {"date": "2026-02-29T00:00:00Z"}, {"startTime": "2026-12-31T10:00:00"},
    {"endTime": "2026-12-31T07:00:00Z"}, {"clearingEndTime": "2026-12-31T09:30:00.123456789Z"},
    {"intervals": {}}, {"intervals": [{"type": "unknown", "interval": {}}]},
])
def test_InvalidTimesAndPhases(bad):
    """Malformed dates, timestamps and interval payloads cannot become normal schedules."""

    with pytest.raises((ValueError, TypeError)):
        Schedule(dict(VENUE, days=[dict(SHORT, **bad)]))


def test_ConflictingDates():
    """Reject duplicate exchanges, dates, closures with hours and foreign day records."""

    with pytest.raises(ValueError, match="duplicate exchange"):
        ExchangeCalendar({"exchanges": [VENUE, VENUE]}, "X")

    with pytest.raises(ValueError, match="duplicate trading date"):
        ExchangeCalendar({"exchanges": [dict(VENUE, days=[SHORT, SHORT])]}, "X")

    with pytest.raises(ValueError, match="closed day"):
        TradingDay("X", NEW_YEAR, False, OPEN, CLOSE)

    with pytest.raises(ValueError, match="one venue"):
        TradingCalendar("test", "Y", UTC, Schedule(VENUE))

    with pytest.raises(ValueError, match="closed day"):
        TradingDay("X", NEW_YEAR, False, None, None, shortened=True)

    with pytest.raises(ValueError, match="holiday"):
        TradingDay("X", YEAR_END, True, OPEN, CLOSE, holiday="Closed")


def test_InvalidCalendarInput():
    """Malformed observations must remain distinguishable from unavailable or empty calendars."""

    for payload in ([], {}, {"exchanges": [None]}, {"exchanges": [{"exchange": "X"}]}):
        with pytest.raises(TypeError):
            ExchangeCalendar(payload, "X")

    with pytest.raises(TypeError, match="timezone"):
        Schedule(VENUE, zone=None)

    with pytest.raises(ValueError, match="provider session type"):
        TradingSession(SessionKind.EXTENSION, OPEN, CLOSE)
