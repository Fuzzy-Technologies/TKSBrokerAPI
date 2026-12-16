"""Read T-Invest exchange schedules through a recording transport only."""

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta, tzinfo
from unittest.mock import Mock
from zoneinfo import ZoneInfo

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    Environment,
    SessionConfig,
)
from tksbrokerapi.connectors.schedules import (
    ReadTradingSchedule,
    TradingScheduleRequest,
)
from tksbrokerapi.connectors.tinvest.calendar import OpenTInvestTradingSchedules
from tksbrokerapi.connectors.tinvest.mapping import ExchangeCalendar
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL

MOSCOW = ZoneInfo("Europe/Moscow")
FROM = datetime(2026, 12, 30, 21, tzinfo=UTC)
TO = datetime(2027, 1, 1, 21, tzinfo=UTC)
REQUEST = TradingScheduleRequest("MOEX", FROM, TO, MOSCOW)
SHORT = {
    "date": "2026-12-31T00:00:00+03:00",
    "isTradingDay": True,
    "startTime": "2026-12-31T10:00:00+03:00",
    "endTime": "2026-12-31T18:45:00+03:00",
}
HOLIDAY = {"date": "2027-01-01T00:00:00+03:00", "isTradingDay": False}


class RecordingTransport:
    """Return one fixture and retain the exact route and request body."""

    def __init__(self, response: object) -> None:
        self.response = response
        self.calls: list[tuple[str, dict[str, str]]] = []
        self.closed = 0

    def Post(self, url: str, body: Mapping[str, str]):
        """Record one call without opening a socket."""

        self.calls.append((url, dict(body)))

        if isinstance(self.response, Exception):
            raise self.response

        return self.response

    def Close(self) -> None:
        """Record idempotent connector cleanup."""

        self.closed += 1


def _Config(environment: Environment = Environment.LIVE) -> SessionConfig:
    """Build an explicit T-Invest scope for the selected environment."""

    endpoint = TKS_SANDBOX_REST_URL if environment is Environment.SANDBOX else TKS_PRODUCTION_REST_URL

    return SessionConfig(AccountRef("t-invest", environment, "fixture-account"), endpoint)


def test_ReadTradingSchedule() -> None:
    """Map a fixed short session and holiday for only the requested exchange."""

    response = {
        "exchanges": [
            {"exchange": "OTHER", "days": [HOLIDAY]},
            {"exchange": "MOEX", "days": [HOLIDAY, SHORT]},
        ],
    }
    transport = RecordingTransport(response)
    config = _Config()

    with OpenTInvestTradingSchedules(config, lambda supplied: transport) as session:
        assert session.Capabilities() == (Capability.MARKET_DATA,), "Schedule capability was not declared"
        calendar = ReadTradingSchedule(session, REQUEST)

    assert calendar.provider == "t-invest" and calendar.venue == "MOEX" and calendar.zone == MOSCOW
    assert (calendar.starts_at, calendar.ends_at) == (FROM, TO), "Calendar lost its exact query interval"
    assert [day.day.isoformat() for day in calendar.days or ()] == ["2026-12-31", "2027-01-01"]
    assert calendar.days is not None and calendar.days[0].trading and not calendar.days[1].trading
    assert calendar.days[0].Sessions()[0].starts_at == datetime(2026, 12, 31, 7, tzinfo=UTC)
    assert transport.calls == [(
        (
            f"{TKS_PRODUCTION_REST_URL}/tinkoff.public.invest.api.contract.v1."
            "InstrumentsService/TradingSchedules"
        ),
        {"exchange": "MOEX", "from": "2026-12-30T21:00:00Z", "to": "2027-01-01T21:00:00Z"},
    )], "Adapter changed the venue, UTC bounds or route"
    assert transport.closed == 1, "Schedule transport was not closed exactly once"


@pytest.mark.parametrize("environment", [Environment.LIVE, Environment.SANDBOX])
def test_MissingVenueIsExplicitlyUnavailable(environment: Environment) -> None:
    """A successful response without the venue cannot fall back to another origin or exchange."""

    transport = RecordingTransport({"exchanges": [{"exchange": "OTHER", "days": [SHORT]}]})
    config = _Config(environment)

    with OpenTInvestTradingSchedules(config, lambda supplied: transport) as session:
        calendar = ReadTradingSchedule(session, REQUEST)

    assert calendar.days is None, "Missing venue became an observed empty or foreign schedule"
    assert len(transport.calls) == 1 and transport.calls[0][0].startswith(config.endpoint + "/")
    assert transport.closed == 1


@pytest.mark.parametrize("response", [
    {"code": 7, "message": "denied"},
    {"exchanges": [], "hasNext": True},
    {"exchanges": [], "nextCursor": "cursor"},
    None,
    {},
    [],
])
def test_InvalidOrIncompleteResponseIsNotUnavailable(response: object) -> None:
    """Keep provider failures and malformed evidence distinct from an absent venue."""

    transport = RecordingTransport(response)
    session = OpenTInvestTradingSchedules(_Config(), lambda supplied: transport)

    with session, pytest.raises((RuntimeError, ValueError, TypeError)):
        ReadTradingSchedule(session, REQUEST)

    assert len(transport.calls) == 1 and transport.closed == 1


@pytest.mark.parametrize(("marker", "failure"), [
    ({"code": 7}, RuntimeError),
    ({"error": "denied"}, RuntimeError),
    ({"hasNext": True}, ValueError),
    ({"nextPageToken": "token"}, ValueError),
    ({"nextCursor": "cursor"}, ValueError),
])
def test_SavedAndFreshCalendarsRejectTheSameIncompleteEvidence(
    marker: dict[str, object], failure: type[Exception],
) -> None:
    """A matching venue and query cannot turn a failed or partial read into cached evidence."""

    payload = {"exchanges": [{"exchange": "MOEX", "days": [SHORT]}], **marker}
    transport = RecordingTransport(payload)

    with OpenTInvestTradingSchedules(_Config(), lambda supplied: transport) as session:
        with pytest.raises(failure):
            ReadTradingSchedule(session, REQUEST)

        with pytest.raises(failure):
            ExchangeCalendar(payload, "MOEX", zone=MOSCOW, starts_at=FROM, ends_at=TO)

    assert len(transport.calls) == 1 and transport.closed == 1, "Schedule failure retried or leaked the transport"


@pytest.mark.parametrize("fold", [0, 1])
def test_NonexistentLocalBoundsCannotShiftTheQuery(fold: int) -> None:
    """Neither UTC offset assigned to a skipped wall time can establish a query or cache key."""

    zone = ZoneInfo("America/New_York")
    skipped = datetime(2026, 3, 8, 2, 30, tzinfo=zone, fold=fold)
    before = datetime(2026, 3, 8, 0, tzinfo=zone)
    after = datetime(2026, 3, 8, 5, tzinfo=zone)

    for start, end in ((skipped, after), (before, skipped)):
        with pytest.raises(ValueError, match="nonexistent"):
            TradingScheduleRequest("X", start, end, zone)

        with pytest.raises(ValueError, match="nonexistent"):
            ExchangeCalendar(None, "X", zone=zone, starts_at=start, ends_at=end)


def test_RepeatedWallHourPreservesBothQueryInstants() -> None:
    """A fall-back interval with matching clock labels spans two distinct UTC instants."""

    zone = ZoneInfo("America/New_York")
    first = datetime(2026, 11, 1, 1, 30, tzinfo=zone)
    second = first.replace(fold=1)
    request = TradingScheduleRequest("X", first, second, zone)
    calendar = ExchangeCalendar(None, "X", zone=zone, starts_at=first, ends_at=second)
    assert request.starts_at == calendar.starts_at == datetime(2026, 11, 1, 5, 30, tzinfo=UTC), "Lost first hour"
    assert request.ends_at == calendar.ends_at == datetime(2026, 11, 1, 6, 30, tzinfo=UTC), "Lost second hour"


def test_MutableTimezoneCannotEnterTheRequestOrCalendar() -> None:
    """Reject caller-controlled timezone callbacks before transport construction or retention."""

    class MutableZone(tzinfo):
        offset = timedelta()

        def utcoffset(self, value):
            """Return mutable state to reproduce a caller-controlled zone."""

            return self.offset

        def dst(self, value):
            """Report no daylight-saving adjustment."""

            return timedelta()

    zone = MutableZone()
    start = datetime(2026, 1, 1, tzinfo=zone)
    end = datetime(2026, 1, 2, tzinfo=zone)

    for build in (
        lambda: TradingScheduleRequest("X", FROM, TO, zone),
        lambda: TradingScheduleRequest("X", start, end, MOSCOW),
        lambda: ExchangeCalendar(None, "X", zone=zone, starts_at=FROM, ends_at=TO),
        lambda: ExchangeCalendar(None, "X", zone=MOSCOW, starts_at=start, ends_at=end),
    ):
        with pytest.raises(TypeError, match="immutable standard timezone"):
            build()


def test_DatetimeSubclassCannotForgeQueryBounds() -> None:
    """Custom equality cannot make a 2020 bound match retained 2026 evidence."""

    class ForgedDatetime(datetime):
        def __eq__(self, other):
            """Pretend every instant is the forged timestamp."""

            return True

        def __ne__(self, other):
            """Keep inequality consistent with the forged equality result."""

            return False

    forged = ForgedDatetime(2020, 1, 1, tzinfo=UTC)
    later = ForgedDatetime(2020, 1, 2, tzinfo=UTC)

    for build in (
        lambda: TradingScheduleRequest("X", forged, later, MOSCOW),
        lambda: ExchangeCalendar(None, "X", zone=MOSCOW, starts_at=forged, ends_at=later),
    ):
        with pytest.raises(ValueError, match="exact datetime"):
            build()


def test_TransportFailureIsNotRetriedOrRelabeled() -> None:
    """Propagate a failed read without another exchange or environment request."""

    transport = RecordingTransport(OSError("fixture interruption"))
    session = OpenTInvestTradingSchedules(_Config(), lambda supplied: transport)

    with session, pytest.raises(OSError, match="fixture interruption"):
        ReadTradingSchedule(session, REQUEST)

    assert len(transport.calls) == 1 and transport.closed == 1


@pytest.mark.parametrize("build", [
    lambda: TradingScheduleRequest("", FROM, TO, MOSCOW),
    lambda: TradingScheduleRequest(" MOEX", FROM, TO, MOSCOW),
    lambda: TradingScheduleRequest("MOEX", FROM.replace(tzinfo=None), TO, MOSCOW),
    lambda: TradingScheduleRequest("MOEX", TO, FROM, MOSCOW),
    lambda: TradingScheduleRequest("MOEX", FROM, TO, None),
])
def test_RequestRequiresExplicitScope(build) -> None:
    """Reject ambiguous venue, time or zone before a transport can exist."""

    with pytest.raises((ValueError, TypeError)):
        build()


def test_ForeignSessionAndCalendarFailBeforeDispatch() -> None:
    """Reject provider substitution and cached evidence from another venue."""

    factory = Mock(side_effect=AssertionError("foreign provider opened a transport"))
    config = SessionConfig(AccountRef("memory", Environment.LIVE, "fixture"), "memory://fixture")

    with pytest.raises(ValueError, match="T-Invest"):
        OpenTInvestTradingSchedules(config, factory)

    factory.assert_not_called()
    transport = RecordingTransport({"exchanges": []})

    with OpenTInvestTradingSchedules(_Config(), lambda supplied: transport) as session:
        foreign = ReadTradingSchedule(session, REQUEST)

        with pytest.raises(ValueError, match="does not match"):
            ReadTradingSchedule(
                session,
                TradingScheduleRequest("OTHER", FROM, TO, MOSCOW),
                calendar=foreign,
            )

    assert len(transport.calls) == 1, "Cached validation dispatched another request"


def test_CachedCalendarRequiresTheExactQueryInterval() -> None:
    """Reject stale same-venue evidence without dispatching or relabeling it."""

    transport = RecordingTransport({"exchanges": [{"exchange": "MOEX", "days": [SHORT]}]})

    with OpenTInvestTradingSchedules(_Config(), lambda supplied: transport) as session:
        calendar = ReadTradingSchedule(session, REQUEST)
        assert ReadTradingSchedule(session, REQUEST, calendar=calendar) is calendar

        stale = TradingScheduleRequest(
            "MOEX",
            datetime(2027, 1, 2, 21, tzinfo=UTC),
            datetime(2027, 1, 3, 21, tzinfo=UTC),
            MOSCOW,
        )

        with pytest.raises(ValueError, match="does not match"):
            ReadTradingSchedule(session, stale, calendar=calendar)

    assert len(transport.calls) == 1, "Cached interval validation dispatched another request"


def test_TradingDatesMustBelongToTheQueryInterval() -> None:
    """A stored or fresh response cannot relabel observations from another interval."""

    stale = {
        "exchanges": [{
            "exchange": "MOEX",
            "days": [{"date": "2020-01-01T00:00:00+03:00", "isTradingDay": False}],
        }],
    }
    transport = RecordingTransport(stale)

    with OpenTInvestTradingSchedules(_Config(), lambda supplied: transport) as session:
        with pytest.raises(ValueError, match="outside"):
            ReadTradingSchedule(session, REQUEST)

        with pytest.raises(ValueError, match="outside"):
            ExchangeCalendar(stale, "MOEX", zone=MOSCOW, starts_at=FROM, ends_at=TO)

    assert len(transport.calls) == 1 and transport.closed == 1


def test_CachedCalendarRevalidatesItsOwnedGraph() -> None:
    """Low-level mutation after construction cannot turn stale evidence into a cache hit."""

    calendar = ExchangeCalendar(
        {"exchanges": [{"exchange": "MOEX", "days": [SHORT]}]},
        "MOEX",
        zone=MOSCOW,
        starts_at=FROM,
        ends_at=TO,
    )
    assert calendar.days is not None
    object.__setattr__(calendar.days[0], "day", datetime(2020, 1, 1, tzinfo=UTC).date())
    transport = RecordingTransport({"exchanges": []})

    with (
        OpenTInvestTradingSchedules(_Config(), lambda supplied: transport) as session,
        pytest.raises(ValueError, match="outside"),
    ):
        ReadTradingSchedule(session, REQUEST, calendar=calendar)

    assert transport.calls == [] and transport.closed == 1


def test_UnscopedCalendarCannotSatisfyAnIntervalRead() -> None:
    """Preserve legacy calendar construction without treating it as query evidence."""

    transport = RecordingTransport({"exchanges": []})
    unscoped = ExchangeCalendar({"exchanges": []}, "MOEX", zone=MOSCOW)

    with (
        OpenTInvestTradingSchedules(_Config(), lambda supplied: transport) as session,
        pytest.raises(ValueError, match="does not match"),
    ):
        ReadTradingSchedule(session, REQUEST, calendar=unscoped)

    assert transport.calls == [], "Unscoped cached evidence reached the transport"
