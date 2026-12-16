# Align candles to exchange sessions

`AlignCandles` validates already-normalized, complete OHLCV evidence without
downloading history, interpolating a gap or rendering a chart. The result keeps
the canonical instrument, native quotation and volume units, sparse indexes,
source timestamps and revisions. Its half-open `Intervals` can be passed to
`DealsSeriesInput` from the `deals.series` projection.

A complete candle must be observed at or after its closing instant. Evidence
timestamped before the interval ends is contradictory and fails closed before
deduplication or correction ordering.

```pycon
>>> from datetime import UTC, date, datetime, timedelta
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import InstrumentRef, NativeIdentifier
>>> from tksbrokerapi.domain.money import Quotation
>>> from tksbrokerapi.domain.records import SessionKind, TradingCalendar, TradingDay
>>> from tksbrokerapi.series_alignment import AlignCandles, CandleBar
>>> start = datetime(2026, 12, 15, 7, tzinfo=UTC)
>>> minute = timedelta(minutes=1)
>>> instrument = InstrumentRef("memory", NativeIdentifier("uid", "A"))
>>> day = TradingDay("X", date(2026, 12, 15), True, start, start + 3 * minute, shortened=True)
>>> calendar = TradingCalendar("memory", "X", UTC, (day,))
>>> def Bar(index, opening, closing):
...     """Make one complete synthetic native-currency candle."""
...
...     return CandleBar(
...         instrument, index, opening, closing,
...         Quotation(100, "RUB"), Quotation(102, "RUB"),
...         Quotation(99, "RUB"), Quotation(101, "RUB"),
...         Decimal(0), "instrument_units", SessionKind.MAIN,
...         "fixture", closing, "r1",
...     )
>>> first = Bar("first", start, start + minute)
>>> last = Bar("last", start + 2 * minute, start + 3 * minute)
>>> series = AlignCandles(
...     instrument, calendar, (last, first, first),
...     interval=minute, quote_unit="RUB", volume_unit="instrument_units",
... )
>>> [bar.index for bar in series.bars]
['first', 'last']
>>> [(bar.index, bar.start, bar.end) for bar in series.Intervals]
[('first', datetime.datetime(2026, 12, 15, 7, 0, tzinfo=datetime.timezone.utc), datetime.datetime(2026, 12, 15, 7, 1, tzinfo=datetime.timezone.utc)), ('last', datetime.datetime(2026, 12, 15, 7, 2, tzinfo=datetime.timezone.utc), datetime.datetime(2026, 12, 15, 7, 3, tzinfo=datetime.timezone.utc))]
>>> series.bars[0].volume
Decimal('0')

```

Exact duplicates from overlapping pages collapse once. For the same index and
bounds, a later source timestamp under a different explicit revision replaces
the earlier value once; replaying the old or revised page changes nothing.
Equal timestamps, unchanged/missing revisions, different sources, reused
indexes or reused bounds with other coordinates are conflicts. Different bars
must be non-overlapping after normalization. A missing interval is kept as a
gap; no candle is synthesized. The exchange opening instant belongs to the
first bar, while a fill at a bar or session closing instant does not.

The selected interval is explicit and phased from the reported session open.
Every full bar starts at an integer multiple of that interval. A shorter final
bar is allowed only when it starts on the same cadence and ends exactly at the
reported session close.

Every nonempty bar must fit exactly one complete session of its declared
`SessionKind`. This covers shortened days and explicit provider phases without
assuming a full-day session. Unavailable calendars, incomplete session bounds,
ambiguous overlapping phases and bars outside the reported session fail
closed. Timezone-aware inputs normalize to UTC; nonexistent or unrepresentable
source instants are rejected by the calendar or candle contract.

The caller still owns provider decoding, symbol/FIGI resolution to one
`InstrumentRef`, page completeness and the account-scoped execution ledger.
This slice does not fetch candles, infer a missing bar, convert currencies,
calculate indicators, render output or perform any account or order operation.
