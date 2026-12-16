"""Exercise history pagination, checkpoint replay and native bar precision offline."""

from collections.abc import Callable
from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Any

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    InstrumentRef,
    NativeIdentifier,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.history import (
    READ_HISTORY_PAGE,
    DownloadHistory,
    HistoryBar,
    HistoryPage,
    HistoryQuery,
    HistoryRequest,
    UnsupportedHistoryRange,
)

ACCOUNT = AccountRef("fixture", Environment.SANDBOX, "synthetic")
CONFIG = SessionConfig(ACCOUNT, "memory://history")
ASSET = InstrumentRef("fixture", NativeIdentifier("symbol", "TEST"))
START = datetime(2026, 12, 31, 23, 58, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
QUERY = HistoryQuery(ASSET, "exchange", "1m", "RUB", "lots", START, START + 4 * MINUTE)
FIRST = HistoryRequest(CONFIG, QUERY, QUERY.start, QUERY.end, None)
FINAL = HistoryBar(START, "exchange", True, Decimal(100), Decimal(120), Decimal(90), Decimal(111), Decimal(5))
PROVISIONAL = replace(FINAL, close=Decimal(99), complete=False)


def _Session(handler: Callable[[HistoryRequest], HistoryPage]) -> ConnectorSession:
    """Bind the normalized operation to an in-memory connector."""

    return ConnectorSession(CONFIG, [READ_HISTORY_PAGE.Bind(handler)])


@pytest.mark.parametrize("final_first", [False, True])
def test_CompletionOrderCannotChangeTheClose(final_first: bool) -> None:
    """Keep 111 in both arrival orders, including across a failed page and restart."""

    left, right = (FINAL, PROVISIONAL) if final_first else (PROVISIONAL, FINAL)
    batch = _Session(lambda request: HistoryPage(request, request.end, (left, right), None))

    assert DownloadHistory(batch, QUERY) == (FINAL,), "A worker's completion order changed the final bar"
    saved: list[HistoryPage] = []
    calls: list[HistoryRequest] = []

    def Read(request: HistoryRequest) -> HistoryPage:
        """Return out-of-order minute bars and interrupt once on the opaque cursor."""

        calls.append(request)
        middle = START + 2 * MINUTE

        if request.start == middle:
            assert request.cursor is None, "A new chunk inherited a stale cursor"

            return HistoryPage(request, request.end, (
                replace(FINAL, time=middle + MINUTE), right, replace(FINAL, time=middle),
            ), None)

        if request.cursor is None:
            return HistoryPage(request, middle, (replace(FINAL, time=START + MINUTE), left), "second")

        if len(calls) == 2:
            raise TimeoutError("interrupted page")

        return HistoryPage(request, middle, (right, right), None)

    with pytest.raises(TimeoutError, match="interrupted"):
        DownloadHistory(_Session(Read), QUERY, save_page=saved.append)

    assert len(saved) == 1, "The failed page advanced the checkpoint"
    result = DownloadHistory(_Session(Read), QUERY, checkpoint=iter(saved), save_page=saved.append)

    assert calls[1] == calls[2] == replace(FIRST, end=START + 2 * MINUTE, cursor="second"), "Wrong resume request"
    assert len(calls) == 4, "A previously committed page was re-read"
    assert result == tuple(replace(FINAL, time=START + i * MINUTE) for i in range(4)), "Missing or duplicate minute"
    assert result[0].close == Decimal(111), "A late provisional close displaced the completed bar"
    assert DownloadHistory(ConnectorSession(CONFIG, []), QUERY, checkpoint=saved) == result, "Replay changed history"


class _AutumnFold(tzinfo):
    """Model a repeated hour without depending on the host's timezone database."""

    def __init__(self, standard_hours: int) -> None:
        """Set the offset after summer time ends."""

        self.standard = timedelta(hours=standard_hours)

    def tzname(self, dt: datetime | None) -> str:
        """Identify this fixture."""

        return "synthetic"

    def utcoffset(self, dt: datetime | None) -> timedelta:
        """Use either side of the transition as the zero-offset observation."""

        return self.standard + self.dst(dt)

    def dst(self, dt: datetime | None) -> timedelta:
        """Only the first occurrence uses summer time."""

        return timedelta(hours=0 if dt is not None and dt.fold else 1)


@pytest.mark.parametrize("final_first", [False, True])
@pytest.mark.parametrize("fold", [0, 1])
def test_ZeroOffsetFoldUsesOneInstant(final_first: bool, fold: int) -> None:
    """A repeated wall time and its UTC equivalent must share one completion decision."""

    folded = START.replace(tzinfo=_AutumnFold(fold - 1), fold=fold)
    provisional = replace(PROVISIONAL, time=folded)
    rows = (FINAL, provisional) if final_first else (provisional, FINAL)
    saved: list[HistoryPage] = []
    session = _Session(lambda request: HistoryPage(request, request.end, rows, None))

    assert DownloadHistory(session, QUERY, save_page=saved.append) == (FINAL,), "One instant yielded two bars"
    assert DownloadHistory(ConnectorSession(CONFIG, []), QUERY, checkpoint=saved) == (FINAL,), "Replay changed bars"

    with pytest.raises(ValueError):
        replace(FINAL, time=folded.replace(fold=1 - fold))


def test_FoldedChunkEndClosesTheRange() -> None:
    """One completed window must not trigger a second request for the same instant."""

    zone = _AutumnFold(0)
    start = START.replace(tzinfo=zone, fold=1)
    end = QUERY.end.replace(tzinfo=zone, fold=1)
    saved: list[HistoryPage] = []

    def Read(request: HistoryRequest) -> HistoryPage:
        """Serve the final window using another representation of the end instant."""

        assert request.start < request.end, "A completed chunk triggered a zero-length request"

        return HistoryPage(request, end, (FINAL,), None)

    assert DownloadHistory(_Session(Read), QUERY, save_page=saved.append) == (FINAL,), "Unexpected final chunk"
    assert saved[0].chunk_end.tzinfo is UTC, "The checkpoint retained an ambiguous chunk boundary"
    echoed = replace(FIRST, start=start, end=end)
    assert echoed == FIRST, "Reconstructed request changed its scope"
    query = replace(QUERY, start=start, end=end)
    assert DownloadHistory(ConnectorSession(CONFIG, []), query, checkpoint=saved) == (FINAL,), "Replay lost coverage"


@pytest.mark.parametrize("minutes", [13, 1440])
def test_ConnectorOwnsChunkSize(minutes: int) -> None:
    """Two provider limits yield the same partial last chunk and contiguous series."""

    query = replace(QUERY, end=START + 10001 * MINUTE)
    journal: list[HistoryPage] = []

    def Read(request: HistoryRequest) -> HistoryPage:
        """Clip the remaining interval inside the adapter, with no global page limit."""

        end = min(request.end, request.start + minutes * MINUTE)
        count = (end - request.start) // MINUTE
        rows = tuple(replace(FINAL, time=request.start + i * MINUTE) for i in reversed(range(count)))

        return HistoryPage(request, end, rows, None)

    bars = DownloadHistory(_Session(Read), query, save_page=journal.append)

    assert len(journal) == (10000 // minutes) + 1, "The service overrode the connector limit"
    assert len(bars) == 10001, "Chunk boundaries changed coverage"
    assert all(row.time == START + i * MINUTE for i, row in enumerate(bars)), "A minute moved or disappeared"
    assert DownloadHistory(_Session(Read), query, checkpoint=journal[:-1]) == bars, "A resumed tail differs"


@pytest.mark.parametrize("committed", [True, False])
def test_InterruptedStorage(committed: bool) -> None:
    """Restart from durable records whether interruption precedes or follows append."""

    journal: list[HistoryPage] = []

    def Save(page: HistoryPage) -> None:
        """Simulate a lost acknowledgement or a failure before commit."""

        if committed:
            journal.append(page)

        raise OSError("storage failure")

    session = _Session(lambda request: HistoryPage(request, QUERY.end, (FINAL,), None))

    with pytest.raises(OSError, match="storage failure"):
        DownloadHistory(session, QUERY, save_page=Save)

    bars = DownloadHistory(session, QUERY, checkpoint=journal, save_page=journal.append)

    assert len(journal) == 1 and bars == (FINAL,), "Storage retry duplicated or lost the committed bar"


def test_ExactValuesAndSparseWindows() -> None:
    """Preserve fractional times, price scale and fractional volume without filling gaps."""

    bar = replace(FINAL, time=START + timedelta(microseconds=1), close=Decimal("110.000000001"),
                  volume=Decimal("1234567890123456789.010000000"))
    early = HistoryPage(FIRST, START + MINUTE, (bar, bar, FINAL), None)
    session = _Session(lambda request: HistoryPage(request, request.end, (), None))
    result = DownloadHistory(session, QUERY, checkpoint=(early,))

    assert result == (FINAL, bar), "Timestamp rounding or fabricated empty minutes changed the stream"
    assert str(result[1].volume) == "1234567890123456789.010000000", "Native quantity precision changed"


@pytest.mark.parametrize("row", [FINAL, PROVISIONAL])
@pytest.mark.parametrize("changes", [{"close": Decimal(101)}, {"volume": Decimal("5.00")}])
def test_ConflictingEvidenceStopsBeforeSaving(row: HistoryBar, changes: dict[str, Any]) -> None:
    """Conflicting same-rank evidence or scale cannot silently become the winner."""

    journal = [HistoryPage(FIRST, FIRST.end, (row,), "next")]
    session = _Session(lambda request: HistoryPage(request, request.end, (replace(row, **changes),), None))

    with pytest.raises(ValueError, match="conflicting"):
        DownloadHistory(session, QUERY, checkpoint=journal, save_page=journal.append)

    assert len(journal) == 1, "A contradictory page reached durable storage"


@pytest.mark.parametrize("changes", [
    {"start": START.replace(tzinfo=None)}, {"end": START}, {"source": ""}, {"interval": " "},
    {"price_unit": None}, {"volume_unit": " padded "}, {"instrument": "TEST"},
])
def test_InvalidSelection(changes: dict[str, Any]) -> None:
    """Malformed queries never reach a provider."""

    with pytest.raises((TypeError, ValueError)):
        replace(QUERY, **changes)


@pytest.mark.parametrize("changes", [
    {"time": START.replace(tzinfo=None)}, {"source": ""}, {"complete": 1},
    {"volume": Decimal(-1)}, {"open": 0.1}, {"low": Decimal(110)},
    {"close": Decimal(140)}, {"high": Decimal("NaN")}, {"volume": Decimal("Infinity")},
])
def test_InvalidBar(changes: dict[str, Any]) -> None:
    """Reject ambiguous completion, inexact prices and incoherent OHLCV."""

    with pytest.raises(ValueError):
        replace(FINAL, **changes)


@pytest.mark.parametrize("changes", [
    {"config": replace(CONFIG, account=replace(ACCOUNT, account_id="another"))},
    {"config": replace(CONFIG, account=replace(ACCOUNT, environment=Environment.LIVE))},
    {"config": replace(CONFIG, endpoint="memory://other")},
    {"query": replace(QUERY, instrument=InstrumentRef("fixture", NativeIdentifier("uid", "TEST")))},
    {"query": replace(QUERY, source="other")}, {"query": replace(QUERY, interval="1h")},
    {"query": replace(QUERY, end=QUERY.end + MINUTE)}, {"query": replace(QUERY, volume_unit="shares")},
    {"cursor": "skipped"}, {"start": START + MINUTE},
])
def test_MismatchedCheckpoint(changes: dict[str, Any]) -> None:
    """Reject a changed stream or skipped page before dispatching any request."""

    page = HistoryPage(replace(FIRST, **changes), FIRST.end, (FINAL,), None)

    with pytest.raises(ValueError, match="scope"):
        DownloadHistory(ConnectorSession(CONFIG, []), QUERY, checkpoint=(page,))


@pytest.mark.parametrize("changes", [
    {"chunk_end": START}, {"chunk_end": QUERY.end + MINUTE}, {"chunk_end": START.replace(tzinfo=None)},
    {"bars": [FINAL]}, {"bars": (None,)}, {"bars": (replace(FINAL, source="another"),)},
    {"bars": (replace(FINAL, time=START - MINUTE),)}, {"bars": (replace(FINAL, time=QUERY.end),)},
    {"next_cursor": ""}, {"next_cursor": 7}, {"request": replace(FIRST, cursor="unrequested")},
])
def test_MalformedResponse(changes: dict[str, Any]) -> None:
    """Reject malformed or unrelated pages before checkpointing."""

    page = HistoryPage(FIRST, FIRST.end, (FINAL,), None)
    saved: list[HistoryPage] = []

    with pytest.raises(ValueError):
        DownloadHistory(_Session(lambda request: replace(page, **changes)), QUERY, save_page=saved.append)

    assert not saved, "A malformed response reached the journal"


def test_BrokenPagination() -> None:
    """A restart must retain cursor history, chunk bounds and terminal state."""

    first = HistoryPage(FIRST, FIRST.end, (), "a")
    second = HistoryPage(replace(FIRST, cursor="a"), FIRST.end, (), "b")
    session = ConnectorSession(CONFIG, [])

    with pytest.raises(ValueError, match="cursor"):
        third = HistoryPage(replace(FIRST, cursor="b"), FIRST.end, (), "a")
        DownloadHistory(session, QUERY, checkpoint=(first, second, third))

    with pytest.raises(ValueError, match="changed"):
        DownloadHistory(session, QUERY, checkpoint=(first, replace(second, chunk_end=START + MINUTE)))

    with pytest.raises(ValueError, match="after completion"):
        DownloadHistory(session, QUERY, checkpoint=(replace(first, next_cursor=None), second))


def test_UnsupportedAndForeignRequests() -> None:
    """Distinguish a missing capability, foreign ID and unsupported time range."""

    def Refuse(request: HistoryRequest) -> HistoryPage:
        """Expose a local range limitation instead of fabricating empty data."""

        raise UnsupportedHistoryRange("unsupported period")

    session = _Session(Refuse)

    assert session.Capabilities() == (Capability.MARKET_DATA,), "History should only require market data"

    with pytest.raises(UnsupportedHistoryRange, match="period"):
        DownloadHistory(session, QUERY)

    with pytest.raises(UnsupportedOperation):
        DownloadHistory(ConnectorSession(CONFIG, []), QUERY)

    with pytest.raises(ValueError, match="session provider"):
        DownloadHistory(session, replace(QUERY, instrument=replace(ASSET, provider="other")))


def test_StatefulInstrumentCannotChangeProviderAfterValidation() -> None:
    """Validate and consume one owned provider identity before any connector call."""

    class ChangingInstrument(InstrumentRef):
        """Return the expected provider once and a foreign provider afterwards."""

        __slots__ = ("armed", "reads")

        def __getattribute__(self, name: str) -> object:
            """Drift only after the inherited constructor has validated its fields."""

            if name == "provider":
                try:
                    armed = object.__getattribute__(self, "armed")
                except AttributeError:
                    armed = False

                if armed:
                    reads = object.__getattribute__(self, "reads")
                    object.__setattr__(self, "reads", reads + 1)

                    return "fixture" if reads == 0 else "foreign"

            return super().__getattribute__(name)

    instrument = ChangingInstrument("fixture", NativeIdentifier("symbol", "TEST"))
    object.__setattr__(instrument, "reads", 0)
    object.__setattr__(instrument, "armed", True)

    with pytest.raises(TypeError, match="exact instrument"):
        replace(QUERY, instrument=instrument)

    query = replace(QUERY)
    object.__setattr__(query, "instrument", instrument)
    calls: list[HistoryRequest] = []

    with pytest.raises(TypeError, match="exact instrument"):
        DownloadHistory(_Session(lambda request: calls.append(request)), query)

    assert not calls, "A drifting provider identity reached the connector"


def test_AdapterCannotRewriteTheValidatedRequestScope() -> None:
    """Compare a reply with an owned request after dispatch, not the adapter's shell."""

    def Rewrite(request: HistoryRequest) -> HistoryPage:
        """Mutate the handler-owned query and echo that compromised request."""

        object.__setattr__(request.query.instrument, "provider", "foreign")

        return HistoryPage(request, request.end, (), None)

    with pytest.raises(ValueError, match="scope"):
        DownloadHistory(_Session(Rewrite), QUERY)


@pytest.mark.parametrize(("target", "field", "value"), [
    ("config", "endpoint", "memory://foreign"),
    ("account", "provider", "foreign"),
    ("account", "environment", Environment.LIVE),
    ("account", "account_id", "foreign"),
])
def test_AdapterCannotRewriteTheValidatedSessionScope(target: str, field: str, value: object) -> None:
    """Keep the validation oracle separate from every adapter-owned scope record."""

    def Rewrite(request: HistoryRequest) -> HistoryPage:
        """Mutate the outbound config or account and echo the compromised request."""

        record = request.config if target == "config" else request.config.account
        object.__setattr__(record, field, value)

        return HistoryPage(request, request.end, (), None)

    session = _Session(Rewrite)

    with pytest.raises(ValueError, match="scope"):
        DownloadHistory(session, QUERY)

    assert session.Config == CONFIG, "Adapter mutation escaped into the connector session"


@pytest.mark.parametrize(("field", "value"), [
    ("complete", 1),
    ("time", START.replace(tzinfo=None)),
    ("source", "foreign"),
    ("close", Decimal("NaN")),
    ("volume", Decimal(-1)),
    ("open", 0.1),
])
def test_PostConstructionBarMutationFailsBeforeStorage(field: str, value: object) -> None:
    """Re-run exact bar invariants instead of trusting a formerly valid shell."""

    bar = replace(FINAL)
    object.__setattr__(bar, field, value)
    saved: list[HistoryPage] = []
    session = _Session(lambda request: HistoryPage(request, request.end, (bar,), None))

    with pytest.raises(ValueError, match="bar"):
        DownloadHistory(session, QUERY, save_page=saved.append)

    assert not saved, "An invalid mutated bar reached durable storage"


def test_StorageCallbackCannotRewriteAcceptedBars() -> None:
    """Give durable storage a detached record while retaining validated output."""

    saved: list[HistoryPage] = []

    def Save(page: HistoryPage) -> None:
        """Keep the page, then corrupt only the callback-owned copy."""

        saved.append(page)
        object.__setattr__(page.bars[0], "close", Decimal("NaN"))

    session = _Session(lambda request: HistoryPage(request, request.end, (FINAL,), None))

    assert DownloadHistory(session, QUERY, save_page=Save) == (FINAL,), "Storage mutation changed accepted output"
    assert saved[0].bars[0].close.is_nan(), "The probe did not mutate its callback-owned copy"
