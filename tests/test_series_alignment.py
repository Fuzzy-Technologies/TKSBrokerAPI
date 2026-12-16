"""Align immutable candles and Deals markers without a provider or renderer."""

from collections.abc import Callable
from copy import deepcopy
from dataclasses import fields, make_dataclass, replace
from datetime import UTC, date, datetime, timedelta, tzinfo
from decimal import Decimal
from typing import Any, cast
from zoneinfo import ZoneInfo

import pytest

import tksbrokerapi.series_alignment as alignment
from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentRef,
    NativeIdentifier,
)
from tksbrokerapi.cost_evidence import Evidence, EvidenceScope, EvidenceStatus
from tksbrokerapi.deals_series import (
    DealInterval,
    DealsMark,
    DealsSeriesInput,
    QueryDealsSeries,
)
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.domain.records import (
    SessionKind,
    TradingCalendar,
    TradingDay,
    TradingSession,
)
from tksbrokerapi.ledger import Posting, PostingKind, ReconcileLedger
from tksbrokerapi.series_alignment import AlignCandles, AlignedCandleSeries, CandleBar

AT = datetime(2026, 12, 15, 7, tzinfo=UTC)
MINUTE = timedelta(minutes=1)
ACCOUNT = AccountRef("memory", Environment.SANDBOX, "account")
INSTRUMENT = InstrumentRef(
    "memory", NativeIdentifier("instrument_uid", "A"), (NativeIdentifier("figi", "FIGI-A"),),
)
DAY = TradingDay("X", date(2026, 12, 15), True, AT, AT + 3 * MINUTE, shortened=True)
CALENDAR = TradingCalendar("memory", "X", ZoneInfo("Europe/Moscow"), (DAY,))


def Bar(
    index: int | str,
    start: datetime,
    end: datetime,
    *,
    close: str = "101",
    instrument: InstrumentRef = INSTRUMENT,
    session: SessionKind = SessionKind.MAIN,
    source: str = "fixture",
) -> CandleBar:
    """Build one exact completed bar in native cash-per-unit quotations."""

    return CandleBar(
        instrument, index, start, end,
        Quotation("100", "RUB"), Quotation("105", "RUB"),
        Quotation("99", "RUB"), Quotation(close, "RUB"),
        Decimal("12.5"), "instrument_units", session, source, end, "r1",
    )


def Fill(order: str, event: str, at: datetime, units: int, cash: str) -> tuple[Posting, Posting]:
    """Create one execution and its independently posted zero fee."""

    fill = Posting(
        "account", order, event, f"operation-{order}", "instrument_uid:A", at,
        PostingKind.BUY, "RUB", Decimal(cash), units,
        instrument_namespace="instrument_uid", instrument_aliases=(("figi", "FIGI-A"),),
    )
    fee = replace(
        fill, event_key=f"fee-{event}", operation_id=f"fee-{order}",
        kind=PostingKind.FEE, payment=Decimal(0), units=0,
    )

    return fill, fee


def test_AlignOverlapGapShortSessionAndDealsBoundaries() -> None:
    """Collapse exact page overlap while keeping a gap and the session close unmatched."""

    first = Bar("first", AT, AT + MINUTE)
    last = Bar("last", AT + 2 * MINUTE, AT + 3 * MINUTE, close="103")
    series = AlignCandles(
        INSTRUMENT, CALENDAR, (last, first, first),
        interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
    )
    postings = (
        *Fill("open", "1", AT, 1, "-100"),
        *Fill("gap", "1", AT + MINUTE, 1, "-100"),
        *Fill("last", "1", AT + 2 * MINUTE, 1, "-100"),
        *Fill("close", "1", AT + 3 * MINUTE, 1, "-100"),
    )
    scope = EvidenceScope(ACCOUNT, "ledger", AT + 4 * MINUTE, "r1")
    mark = Evidence(
        EvidenceStatus.OBSERVED, scope, DealsMark(INSTRUMENT, 4, Money(400, "RUB")),
    )
    request = DealsSeriesInput(
        scope=scope, instrument=INSTRUMENT, currency="RUB", expected_units=4,
        history_complete=True, mark=mark, bars=series.Intervals, bar_source="aligned candles",
    )
    data = cast(dict[str, Any], QueryDealsSeries(ReconcileLedger("account", postings), request).data)

    assert series.bars == (first, last), "Exact page overlap was not deduplicated"
    assert [bar.index for bar in series.Intervals] == ["first", "last"]
    assert [row["bar_index"] for row in data["executions"]] == ["first", None, "last", None]
    assert [bar["execution_indices"] for bar in data["bars"]] == [(0,), (2,)]
    assert data["summary"]["status"] == "ok" and data["summary"]["current_profit_loss"] == 0


def test_LaterCandleCorrectionIsOrderIndependentAndIdempotent() -> None:
    """Select one later explicit revision across overlapping page replay orders."""

    original = Bar(1, AT, AT + MINUTE)
    corrected = replace(
        original, close=Quotation("102", "RUB"), volume=Decimal(13),
        source_at=original.source_at + timedelta(seconds=1), revision="r2",
    )
    forward = AlignCandles(
        INSTRUMENT, CALENDAR, (original, corrected, corrected),
        interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
    )
    reverse = AlignCandles(
        INSTRUMENT, CALENDAR, (corrected, original, original),
        interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
    )

    assert forward == reverse and forward.bars == (corrected,)
    assert forward.bars[0].close == Quotation(102, "RUB") and forward.bars[0].volume == Decimal(13)


@pytest.mark.parametrize("bars", [
    lambda original, corrected, conflict: (original, corrected, conflict),
    lambda original, corrected, conflict: (original, conflict, corrected),
    lambda original, corrected, conflict: (corrected, original, conflict),
])
def test_RejectCorrectionConflictRegardlessOfReplayOrder(
    bars: Callable[[CandleBar, CandleBar, CandleBar], tuple[CandleBar, ...]],
) -> None:
    """A newer winner cannot hide conflicting evidence at an older timestamp."""

    original = Bar(1, AT, AT + MINUTE)
    corrected = replace(
        original, close=Quotation("102", "RUB"),
        source_at=original.source_at + timedelta(seconds=2), revision="r2",
    )
    conflict = replace(original, close=Quotation("103", "RUB"), revision="rX")

    with pytest.raises(ValueError, match="conflicting duplicate"):
        AlignCandles(
            INSTRUMENT, CALENDAR, bars(original, corrected, conflict),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )


def test_ExplicitOffsetsAndConfirmedZeroVolumeSurviveAlignment() -> None:
    """Normalize absolute instants while preserving sparse indexes, prices and zero volume."""

    moscow = ZoneInfo("Europe/Moscow")
    bar = replace(
        Bar(17, AT.astimezone(moscow), (AT + MINUTE).astimezone(moscow)),
        volume=Decimal(0),
    )
    series = AlignCandles(
        INSTRUMENT, CALENDAR, (bar,),
        interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
    )

    assert series.bars[0].start == AT and series.bars[0].end == AT + MINUTE
    assert series.bars[0].volume == Decimal(0) and series.bars[0].close == Quotation(101, "RUB")
    assert series.Intervals[0].index == 17


def test_RejectNonexistentLocalCandleTime() -> None:
    """Never normalize a daylight-saving gap into a different wall time."""

    berlin = ZoneInfo("Europe/Berlin")
    missing_start = datetime(2026, 3, 29, 2, tzinfo=berlin)
    missing_end = datetime(2026, 3, 29, 2, 30, tzinfo=berlin)

    with pytest.raises(ValueError, match="nonexistent local series time"):
        replace(Bar(1, AT, AT + MINUTE), start=missing_start, end=missing_end)


def test_EmptyPeriodRetainsExplicitIdentityAndUnits() -> None:
    """A successful empty range remains typed without inventing a bar or price."""

    series = AlignCandles(
        INSTRUMENT, CALENDAR, (),
        interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
    )

    assert series.instrument == INSTRUMENT and series.instrument is not INSTRUMENT
    assert series.quote_unit == "RUB"
    assert series.volume_unit == "instrument_units" and series.bars == () and series.Intervals == ()


def test_AlignedSeriesDetachesCallerOwnedEvidence() -> None:
    """Later mutation of validated inputs cannot rewrite a published series."""

    primary = NativeIdentifier("instrument_uid", "A")
    instrument = InstrumentRef("memory", primary, (NativeIdentifier("figi", "FIGI-A"),))
    day = replace(DAY)
    calendar = replace(CALENDAR, days=(day,))
    bar = replace(
        Bar(1, AT, AT + MINUTE, instrument=instrument),
        close=Quotation("101.00", "RUB"), volume=Decimal("12.500"),
    )
    series = AlignCandles(
        instrument, calendar, (bar,),
        interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
    )
    direct = AlignedCandleSeries(
        instrument, calendar, MINUTE, "RUB", "instrument_units", (bar,),
    )
    copied = deepcopy(series)

    object.__setattr__(primary, "value", "mutated")
    object.__setattr__(bar, "end", AT + 2 * MINUTE)
    object.__setattr__(bar, "source_at", AT + 3 * MINUTE)
    object.__setattr__(bar.close, "value", Decimal(-999))
    object.__setattr__(bar, "volume", Decimal(-1))
    object.__setattr__(day, "closes_at", AT + 2 * MINUTE)
    object.__setattr__(calendar, "days", ())

    for result in (series, direct):
        assert result.instrument.primary.value == "A"
        assert result.bars[0].end == AT + MINUTE
        assert result.bars[0].source_at == AT + MINUTE
        assert result.bars[0].close.value.as_tuple() == Decimal("101.00").as_tuple()
        assert result.bars[0].volume.as_tuple() == Decimal("12.500").as_tuple()
        assert result.calendar.days == (DAY,)
        assert result.Intervals == (DealInterval(1, AT, AT + MINUTE),)
    assert copied == series and copied.bars[0] is not series.bars[0]


def test_AlignedSeriesRejectsCallerOwnedMutableTimezone() -> None:
    """Do not retain an arbitrary callback-bearing timezone in the result."""

    class MutableZone(tzinfo):
        """A valid but caller-owned timezone with mutable state."""

        def utcoffset(self, value: datetime | None) -> timedelta:
            return timedelta()

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta()

        def tzname(self, value: datetime | None) -> str:
            return "mutable"

    calendar = object.__new__(TradingCalendar)

    for field in fields(TradingCalendar):
        object.__setattr__(
            calendar,
            field.name,
            MutableZone() if field.name == "zone" else getattr(CALENDAR, field.name),
        )

    with pytest.raises(TypeError, match="immutable standard timezone"):
        AlignCandles(
            INSTRUMENT, calendar, (),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )


@pytest.mark.parametrize("offset", [0, 2])
def test_QueryScopedCalendarBoundsAreRetainedAndEnforced(monkeypatch: pytest.MonkeyPatch, offset: int) -> None:
    """Never detach a bar from the exact schedule query that supports it."""

    # Exercise the same public boundary before and after the calendar extension lands.
    calendar_type: Callable[..., TradingCalendar] = TradingCalendar

    if not hasattr(TradingCalendar, "starts_at"):
        calendar_type = make_dataclass(
            "ScopedCalendar",
            [("starts_at", datetime), ("ends_at", datetime)],
            bases=(TradingCalendar,), frozen=True, slots=True,
        )
        monkeypatch.setattr(alignment, "TradingCalendar", calendar_type)

    scoped = calendar_type(
        CALENDAR.provider, CALENDAR.venue, CALENDAR.zone, CALENDAR.days,
        starts_at=AT + MINUTE, ends_at=AT + 2 * MINUTE,
    )
    inside = Bar(2, AT + MINUTE, AT + 2 * MINUTE)
    series = AlignCandles(
        INSTRUMENT,
        scoped,
        (inside,),
        interval=MINUTE,
        quote_unit="RUB",
        volume_unit="instrument_units",
    )

    assert series.calendar == scoped and series.calendar is not scoped

    outside = Bar(1, AT + offset * MINUTE, AT + (offset + 1) * MINUTE)

    with pytest.raises(ValueError, match="calendar query interval"):
        AlignCandles(
            INSTRUMENT,
            scoped,
            (outside,),
            interval=MINUTE,
            quote_unit="RUB",
            volume_unit="instrument_units",
        )

    with pytest.raises(ValueError, match="calendar query interval"):
        AlignedCandleSeries(
            INSTRUMENT,
            scoped,
            MINUTE,
            "RUB",
            "instrument_units",
            (outside,),
        )


def test_SelectedIntervalAllowsOnlyAShortFinalSessionBar() -> None:
    """Keep the explicit cadence while allowing a truncated bar exactly at the close."""

    close = AT + timedelta(seconds=150)
    short_day = replace(DAY, closes_at=close)
    short_calendar = replace(CALENDAR, days=(short_day,))
    final = Bar(2, AT + 2 * MINUTE, close)
    series = AlignCandles(
        INSTRUMENT, short_calendar, (Bar(1, AT, AT + MINUTE), final),
        interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
    )

    assert series.interval == MINUTE and series.bars[-1].end - series.bars[-1].start == timedelta(seconds=30)

    with pytest.raises(ValueError, match="selected interval"):
        AlignCandles(
            INSTRUMENT, CALENDAR, (Bar(1, AT, AT + MINUTE),),
            interval=2 * MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )

    with pytest.raises(ValueError, match="session cadence"):
        AlignCandles(
            INSTRUMENT, CALENDAR,
            (Bar(1, AT + timedelta(seconds=30), AT + timedelta(seconds=90)),),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )

    with pytest.raises(ValueError, match="positive exact interval"):
        AlignCandles(
            INSTRUMENT, CALENDAR, (), interval=timedelta(),
            quote_unit="RUB", volume_unit="instrument_units",
        )


@pytest.mark.parametrize("bars", [
    lambda: (Bar(1, AT, AT + MINUTE), Bar(1, AT, AT + MINUTE, close="100")),
    lambda: (Bar(1, AT, AT + MINUTE), Bar(2, AT, AT + MINUTE)),
    lambda: (Bar(1, AT, AT + 2 * MINUTE), Bar(2, AT + MINUTE, AT + 3 * MINUTE)),
    lambda: (Bar(1, AT - MINUTE, AT),),
    lambda: (Bar(1, AT, AT + MINUTE, session=SessionKind.EVENING),),
])
def test_RejectConflictingDuplicateOverlapAndSessionMismatch(
    bars: Callable[[], tuple[CandleBar, ...]],
) -> None:
    """Never choose between conflicting pages or move bars into a nearby session."""

    with pytest.raises(ValueError):
        AlignCandles(
            INSTRUMENT, CALENDAR, bars(),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )


def test_RejectAmbiguousSessionAndForeignIdentityOrUnits() -> None:
    """Require one session, one canonical instrument and explicit native units."""

    phase = TradingSession(SessionKind.CLEARING, AT, AT + MINUTE)
    ambiguous_day = replace(DAY, opens_at=None, closes_at=None, phases=(phase, phase))
    ambiguous = TradingCalendar("memory", "X", UTC, (ambiguous_day,))
    clearing = Bar(1, AT, AT + MINUTE, session=SessionKind.CLEARING)
    foreign = InstrumentRef("memory", NativeIdentifier("instrument_uid", "B"))

    with pytest.raises(ValueError, match="one complete"):
        AlignCandles(
            INSTRUMENT, ambiguous, (clearing,),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )

    incomplete_day = replace(
        DAY, opens_at=None, closes_at=None,
        phases=(phase, TradingSession(SessionKind.CLEARING, AT, None)),
    )
    incomplete = TradingCalendar("memory", "X", UTC, (incomplete_day,))

    with pytest.raises(ValueError, match="incomplete bounds"):
        AlignCandles(
            INSTRUMENT, incomplete, (clearing,),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )

    with pytest.raises(ValueError, match="identities"):
        AlignCandles(
            INSTRUMENT, CALENDAR, (Bar(1, AT, AT + MINUTE, instrument=foreign),),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )

    with pytest.raises(ValueError, match="units"):
        AlignCandles(INSTRUMENT, CALENDAR, (Bar(1, AT, AT + MINUTE),),
                     interval=MINUTE, quote_unit="USD", volume_unit="instrument_units")

    with pytest.raises(ValueError, match="provider"):
        AlignCandles(INSTRUMENT, replace(CALENDAR, provider="other"), (),
                     interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units")

    with pytest.raises(ValueError, match="unavailable"):
        AlignCandles(INSTRUMENT, replace(CALENDAR, days=None), (),
                     interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units")


@pytest.mark.parametrize("build", [
    lambda: replace(Bar(1, AT, AT + MINUTE), complete=False),
    lambda: replace(Bar(1, AT, AT + MINUTE), volume=Decimal(-1)),
    lambda: replace(Bar(1, AT, AT + MINUTE), low=Quotation(103, "RUB")),
    lambda: replace(Bar(1, AT, AT + MINUTE), high=Quotation(100, "USD")),
    lambda: replace(Bar(1, AT, AT + MINUTE), source_at=datetime(2026, 12, 15, 8)),
    lambda: replace(Bar(1, AT, AT + MINUTE), source_at=AT + MINUTE - timedelta(microseconds=1)),
])
def test_RejectIncompleteMalformedOrMixedUnitCandle(build: Callable[[], object]) -> None:
    """Reject malformed evidence before it reaches interval assignment."""

    with pytest.raises((TypeError, ValueError)):
        build()


def test_RejectOwnedTypeSubclassForgery() -> None:
    """A frozen shell cannot hide mutable subclass state in the aligned result."""

    class ForgedBar(CandleBar):
        """Mimic a bar while adding state outside the owned dataclass fields."""

    bar = Bar(1, AT, AT + MINUTE)
    forged = ForgedBar(*(getattr(bar, field.name) for field in fields(CandleBar)))

    with pytest.raises(TypeError, match="owned candle"):
        AlignCandles(
            INSTRUMENT, CALENDAR, (forged,),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )

    with pytest.raises(ValueError, match="ordered"):
        AlignedCandleSeries(
            INSTRUMENT, CALENDAR, MINUTE, "RUB", "instrument_units",
            (Bar(2, AT + MINUTE, AT + 2 * MINUTE), Bar(1, AT, AT + MINUTE)),
        )


def _ForgedBar(**changes: object) -> CandleBar:
    """Bypass dataclass initialization to exercise the public trust boundary."""

    source = Bar(1, AT, AT + MINUTE)
    forged = object.__new__(CandleBar)

    for field in fields(CandleBar):
        object.__setattr__(forged, field.name, changes.get(field.name, getattr(source, field.name)))

    return forged


@pytest.mark.parametrize("bar", [
    _ForgedBar(complete=False),
    _ForgedBar(source=""),
    _ForgedBar(volume=Decimal("NaN")),
    _ForgedBar(source_at=AT),
])
def test_RejectLowLevelMalformedCandleShell(bar: CandleBar) -> None:
    """Revalidate complete/source/clock/volume fields even on an exact forged shell."""

    with pytest.raises(ValueError):
        AlignCandles(
            INSTRUMENT, CALENDAR, (bar,),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )


def test_RejectLowLevelQuotationAndClosedDayContradiction() -> None:
    """Reject non-finite OHLC and a forged closed day that still carries hours."""

    quotation = object.__new__(Quotation)
    object.__setattr__(quotation, "value", Decimal("NaN"))
    object.__setattr__(quotation, "unit", "RUB")

    with pytest.raises(ValueError, match="quotations"):
        AlignCandles(
            INSTRUMENT, CALENDAR, (_ForgedBar(open=quotation),),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )

    closed = object.__new__(TradingDay)

    for field in fields(TradingDay):
        object.__setattr__(closed, field.name, getattr(DAY, field.name))

    object.__setattr__(closed, "trading", False)
    forged_calendar = object.__new__(TradingCalendar)

    for field in fields(TradingCalendar):
        object.__setattr__(
            forged_calendar,
            field.name,
            (closed,) if field.name == "days" else getattr(CALENDAR, field.name),
        )

    with pytest.raises(ValueError, match="closed day"):
        AlignCandles(
            INSTRUMENT, forged_calendar, (),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )


@pytest.mark.parametrize(("provider", "primary_bad", "alias_bad"), [
    ("", False, False),
    ("memory", True, False),
    ("memory", False, True),
])
def test_RejectLowLevelInstrumentIdentityShells(
    provider: str, primary_bad: bool, alias_bad: bool,
) -> None:
    """Revalidate provider, primary and alias identifiers after low-level construction."""

    primary = object.__new__(NativeIdentifier)
    object.__setattr__(primary, "namespace", "" if primary_bad else "instrument_uid")
    object.__setattr__(primary, "value", "A")
    alias = object.__new__(NativeIdentifier)
    object.__setattr__(alias, "namespace", "figi")
    object.__setattr__(alias, "value", "" if alias_bad else "FIGI-A")
    instrument = object.__new__(InstrumentRef)
    object.__setattr__(instrument, "provider", provider)
    object.__setattr__(instrument, "primary", primary)
    object.__setattr__(instrument, "aliases", (alias,))

    with pytest.raises(ValueError):
        AlignCandles(
            instrument, CALENDAR, (),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )


@pytest.mark.parametrize("change", [
    {"zone": "UTC"},
    {"venue": ""},
    {"venue": "Y"},
    {"days": (DAY, DAY)},
])
def test_RejectLowLevelCalendarShells(change: dict[str, object]) -> None:
    """Revalidate the calendar itself even when an aligned range is empty."""

    calendar = object.__new__(TradingCalendar)

    for field in fields(TradingCalendar):
        object.__setattr__(calendar, field.name, change.get(field.name, getattr(CALENDAR, field.name)))

    with pytest.raises((TypeError, ValueError)):
        AlignCandles(
            INSTRUMENT, calendar, (),
            interval=MINUTE, quote_unit="RUB", volume_unit="instrument_units",
        )
