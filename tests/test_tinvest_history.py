"""Exercise multi-day T-Invest minute history through an offline REST fixture."""

from collections.abc import Callable, Mapping
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from unittest.mock import Mock

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    Environment,
    InstrumentRef,
    NativeIdentifier,
    SessionConfig,
)
from tksbrokerapi.connectors.history import (
    READ_HISTORY_PAGE,
    DownloadHistory,
    HistoryPage,
    HistoryQuery,
    HistoryRequest,
    UnsupportedHistoryRange,
)
from tksbrokerapi.connectors.tinvest.history import OpenTInvestHistory
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL

MINUTE = timedelta(minutes=1)
START = datetime(2026, 12, 31, tzinfo=UTC)
END = datetime(2027, 1, 2, tzinfo=UTC)
ACCOUNT = AccountRef("t-invest", Environment.LIVE, "fixture-account")
CONFIG = SessionConfig(ACCOUNT, TKS_PRODUCTION_REST_URL)
INSTRUMENT = InstrumentRef(
    "t-invest", NativeIdentifier("instrument_uid", "fixture-uid")
)
QUERY = HistoryQuery(INSTRUMENT, "exchange", "1m", "RUB", "lots", START, END)


def _Quote(value: int, nano: int = 0) -> dict[str, object]:
    """Build one exact REST quotation."""

    return {"units": str(value), "nano": nano}


def _Candle(time: datetime, value: int = 100) -> dict[str, object]:
    """Build one completed exchange minute with a unique integer close."""

    return {
        "time": time.isoformat().replace("+00:00", "Z"),
        "open": _Quote(value),
        "high": _Quote(value + 2),
        "low": _Quote(value - 1),
        "close": _Quote(value + 1, 1),
        "volume": "7",
        "isComplete": True,
        "candleSourceType": "CANDLE_SOURCE_EXCHANGE",
    }


class RecordingTransport:
    """Return fixture pages and retain every exact REST request."""

    def __init__(self, respond: Callable[[Mapping[str, object]], object]) -> None:
        self.respond = respond
        self.calls: list[tuple[str, dict[str, object]]] = []
        self.closed = 0

    def Post(self, url: str, body: Mapping[str, object]):
        """Record a request without opening a socket."""

        self.calls.append((url, dict(body)))
        result = self.respond(body)

        if isinstance(result, Exception):
            raise result

        return result

    def Close(self) -> None:
        """Record connector cleanup."""

        self.closed += 1


def _Page(body: Mapping[str, object]) -> dict[str, object]:
    """Return every minute in the requested half-open daily window."""

    start = datetime.fromisoformat(str(body["from"]))
    end = datetime.fromisoformat(str(body["to"]))
    rows = [
        _Candle(start + index * MINUTE, 100 + index)
        for index in range((end - start) // MINUTE)
    ]

    return {"priceCurrency": "rub", "candles": rows}


def test_ReassemblesEveryMinuteAcrossTheYearBoundary() -> None:
    """Two provider windows form one exact series with neither gaps nor duplicates."""

    transport = RecordingTransport(_Page)

    with OpenTInvestHistory(CONFIG, lambda supplied: transport) as session:
        assert session.Capabilities() == (Capability.MARKET_DATA,)
        bars = DownloadHistory(session, QUERY)

    assert len(bars) == 2 * 24 * 60
    assert len({bar.time for bar in bars}) == len(bars), (
        "A daily boundary duplicated a minute"
    )
    assert all(bar.time == START + index * MINUTE for index, bar in enumerate(bars)), (
        "A minute is missing"
    )
    assert bars[1439].time == datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
    assert bars[1440].time == datetime(2027, 1, 1, tzinfo=UTC)
    assert bars[0].close == Decimal("101.000000001"), "Quotation precision was rounded"
    assert bars[0].volume == Decimal(7), "Lot volume changed representation"
    assert [call[1]["from"] for call in transport.calls] == [
        "2026-12-31T00:00:00Z",
        "2027-01-01T00:00:00Z",
    ]
    assert all(
        call[1]["candleSourceType"] == "CANDLE_SOURCE_EXCHANGE"
        for call in transport.calls
    )
    assert all("limit" not in call[1] for call in transport.calls), (
        "Source and incompatible limit were combined"
    )
    assert transport.closed == 1


def test_ResumeStartsAfterTheLastDurableDailyWindow() -> None:
    """A committed page survives a later transport interruption and is not fetched twice."""

    journal: list[HistoryPage] = []

    def Interrupt(body: Mapping[str, object]) -> object:
        """Serve the first day and fail the second request."""

        if body["from"] == "2027-01-01T00:00:00Z":
            return TimeoutError("offline interruption")

        return _Page(body)

    first = RecordingTransport(Interrupt)

    with (
        OpenTInvestHistory(CONFIG, lambda supplied: first) as session,
        pytest.raises(TimeoutError, match="interruption"),
    ):
        DownloadHistory(session, QUERY, save_page=journal.append)

    assert len(journal) == 1 and len(first.calls) == 2
    resumed = RecordingTransport(_Page)

    with OpenTInvestHistory(CONFIG, lambda supplied: resumed) as session:
        bars = DownloadHistory(
            session, QUERY, checkpoint=journal, save_page=journal.append
        )

    assert len(bars) == 2880 and len(journal) == 2
    assert [call[1]["from"] for call in resumed.calls] == ["2027-01-01T00:00:00Z"]


@pytest.mark.parametrize(
    "changes",
    [
        {"interval": "5m"},
        {"source": "all"},
        {"volume_unit": "shares"},
        {"instrument": InstrumentRef("t-invest", NativeIdentifier("ticker", "TEST"))},
        {"start": START + timedelta(seconds=1)},
    ],
)
def test_UnsupportedSelectionIsReportedBeforeTransport(
    changes: dict[str, object],
) -> None:
    """Do not silently reinterpret unsupported intervals, sources, units or IDs."""

    transport = RecordingTransport(
        lambda body: AssertionError("unsupported query reached transport")
    )

    with (
        OpenTInvestHistory(CONFIG, lambda supplied: transport) as session,
        pytest.raises(UnsupportedHistoryRange),
    ):
        DownloadHistory(session, replace(QUERY, **changes))

    assert not transport.calls


@pytest.mark.parametrize(
    "response",
    [
        None,
        [],
        {},
        {"candles": None},
        {"candles": []},
        {"candles": [], "code": 7},
        {"candles": [], "error": "denied"},
        {"candles": [], "hasNext": True},
        {"candles": [], "nextCursor": "cursor"},
        {"candles": [], "isPartial": True},
        {"candles": [], "priceCurrency": "USD"},
    ],
)
def test_MalformedOrIncompleteEnvelopeFailsClosed(response: object) -> None:
    """A successful-looking empty window cannot hide malformed or partial evidence."""

    transport = RecordingTransport(lambda body: response)
    query = replace(QUERY, end=START + MINUTE)

    with (
        OpenTInvestHistory(CONFIG, lambda supplied: transport) as session,
        pytest.raises((TypeError, ValueError, RuntimeError)),
    ):
        DownloadHistory(session, query)

    assert len(transport.calls) == 1


@pytest.mark.parametrize(
    "changes",
    [
        {"isComplete": None},
        {"isComplete": 1},
        {"candleSourceType": "CANDLE_SOURCE_DEALER_WEEKEND"},
        {"time": "2026-12-31T00:00:00.123456789Z"},
        {"time": "2026-12-31T03:00:00+03:00"},
        {"volume": 1.0},
        {"volume": -1},
        {"open": {"units": "1", "nano": 1_000_000_000}},
        {"high": None},
    ],
)
def test_InvalidCandleNeverReachesTheJournal(changes: dict[str, object]) -> None:
    """Reject uncertain source/finality and inexact native quantities before saving."""

    row = {**_Candle(START), **changes}
    transport = RecordingTransport(
        lambda body: {"priceCurrency": "RUB", "candles": [row]}
    )
    saved: list[HistoryPage] = []

    with (
        OpenTInvestHistory(CONFIG, lambda supplied: transport) as session,
        pytest.raises((TypeError, ValueError)),
    ):
        DownloadHistory(
            session, replace(QUERY, end=START + MINUTE), save_page=saved.append
        )

    assert not saved


def test_ForeignProviderAndEndpointFailBeforeOpeningTransport() -> None:
    """Do not construct a transport for another provider or an unapproved origin."""

    factory = Mock(side_effect=AssertionError("transport opened"))
    foreign = replace(CONFIG, account=replace(ACCOUNT, provider="other"))

    with pytest.raises(ValueError, match="T-Invest"):
        OpenTInvestHistory(foreign, factory)

    with pytest.raises(ValueError):
        OpenTInvestHistory(replace(CONFIG, endpoint=TKS_SANDBOX_REST_URL), factory)

    factory.assert_not_called()


def test_DirectOperationCannotChangeTheSessionOrQueryScope() -> None:
    """Reject a forged low-level request before it reaches the configured origin."""

    transport = RecordingTransport(
        lambda body: AssertionError("forged request reached transport")
    )
    foreign = replace(CONFIG, account=replace(ACCOUNT, account_id="another"))
    request = HistoryRequest(foreign, QUERY, QUERY.start, QUERY.end, None)

    with OpenTInvestHistory(CONFIG, lambda supplied: transport) as session:
        with pytest.raises(ValueError, match="session"):
            session.Invoke(READ_HISTORY_PAGE, request)

        with pytest.raises(ValueError, match="outside"):
            session.Invoke(
                READ_HISTORY_PAGE,
                replace(request, config=CONFIG, start=QUERY.start - MINUTE),
            )

    assert not transport.calls
