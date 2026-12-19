# Resume historical bar downloads

`DownloadHistory(session, query)` in [connectors.history](../tksbrokerapi/connectors/history.py)
returns an immutable tuple ordered by bar opening time. It uses a read-only
`READ_HISTORY_PAGE` operation under `Capability.MARKET_DATA`. Check the operation
itself for support.

The T-Invest adapter in
[`connectors.tinvest.history`](../tksbrokerapi/connectors/tinvest/history.py)
registers its read-only `GetCandles` route for exchange-sourced one-minute
candles. It divides an arbitrarily long query into half-open daily windows;
the common page journal resumes between those windows. The adapter accepts an
explicit instrument UID or FIGI, exact price unit and `lots` as the volume
unit. Other intervals, sources, identifier namespaces and volume units raise
`UnsupportedHistoryRange` before a transport call. This does not change the
legacy `History()` DataFrame and CSV interface.

T-Invest currently documents a maximum one-day period for one-minute
`GetCandles` reads. The adapter therefore does not combine the exchange source
selector with a `limit`, and it never widens a daily window. See the official
[GetCandles contract](https://developer.tbank.ru/invest/api/market-data-service-get-candles).

## Connector responsibilities

A query selects a provider and native instrument, a single data source, an
interval, price and volume units, and a half-open UTC range `[start, end)`.
The connector maps those selectors to native fields, including the actual
source and completion flag on each bar. Use exact `Decimal` OHLCV values and
UTC datetimes. Zero-offset times are normalized to UTC before comparing
boundaries or deduplicating bars, including during a repeated local hour.
Reject unsupported precision instead of rounding timestamps
to the nearest minute. An unsupported range raises `UnsupportedHistoryRange`.
A missing binding raises `UnsupportedOperation` on dispatch.

The first request offers the remaining range. Choose a positive chunk
within that range using the provider's own time and row limits. Echo the
request and return the exclusive `chunk_end`. A nonempty next cursor keeps
the same chunk active. Return `None` only after establishing complete coverage
of that chunk, including a confirmed empty window. Raise on truncated or
uncertain responses. Never infer coverage from the last bar or invent
missing minutes for holidays. Repeated cursors within a chunk are rejected.

A later chunk may repeat a known earlier observation. A completed bar wins
over a provisional one in either order. For the same timestamp and completion
status, all values including decimal scale must agree. Conflicting records,
foreign sources and out-of-range bars raise `ValueError`.

## Interrupted reads

Pass a single writer's atomic page append function as `save_page`. To restart,
supply the committed pages in order as `checkpoint`. Keep the request and its
rows together. Storing only a cursor would lose data after a crash. Protect
the journal like other session data since it contains account identifiers
and opaque cursors. The caller owns persistence and integrity. Replay checks
the session configuration, query and page chain before any subsequent read.
A finished journal needs no adapter call. Storage and connector errors
propagate. A retry uses the last durable prefix, even if an append succeeded
but its acknowledgement was lost.

This example uses an in-memory connector and saves one page before a timeout.

```pycon
>>> from datetime import UTC, datetime, timedelta
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import (
...     AccountRef, ConnectorSession, Environment, InstrumentRef, NativeIdentifier, SessionConfig,
... )
>>> from tksbrokerapi.connectors.history import (
...     READ_HISTORY_PAGE, DownloadHistory, HistoryBar, HistoryPage, HistoryQuery,
... )
>>> config = SessionConfig(AccountRef("demo", Environment.SANDBOX, "sample"), "memory://bars")
>>> instrument = InstrumentRef("demo", NativeIdentifier("symbol", "TEST"))
>>> start = datetime(2026, 12, 31, 23, 59, tzinfo=UTC)
>>> query = HistoryQuery(instrument, "exchange", "1m", "RUB", "lots", start, start + timedelta(minutes=2))
>>> def Read(request):
...     """Return a provisional bar and simulate a failed continuation."""
...
...     if request.cursor is not None:
...         raise TimeoutError("interrupted")
...
...     bar = HistoryBar(start, "exchange", False, Decimal(100), Decimal(120), Decimal(90), Decimal(99), Decimal(5))
...
...     return HistoryPage(request, request.end, (bar,), "next")
>>> journal = []
>>> with ConnectorSession(config, [READ_HISTORY_PAGE.Bind(Read)]) as session:
...     DownloadHistory(session, query, save_page=journal.append)
Traceback (most recent call last):
...
TimeoutError: interrupted
>>> len(journal)
1
>>> def Resume(request):
...     """Complete the same bar on the next page."""
...
...     assert request.cursor == "next", "The saved page was requested twice"
...     bar = HistoryBar(start, "exchange", True, Decimal(100), Decimal(120), Decimal(90), Decimal(111), Decimal(7))
...
...     return HistoryPage(request, request.end, (bar,), None)
>>> with ConnectorSession(config, [READ_HISTORY_PAGE.Bind(Resume)]) as session:
...     bars = DownloadHistory(session, query, checkpoint=journal, save_page=journal.append)
>>> [bar.close for bar in bars]
[Decimal('111')]

```

Replay is linear in observed rows, followed by sorting the distinct opening
times. In memory, the reader keeps at most two bars per timestamp and the
current chunk's cursor set. A caller can stream the journal from storage.
