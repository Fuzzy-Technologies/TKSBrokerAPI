"""Resume historical bar reads through a connector's scoped market-data operation."""

from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from typing import Final

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    ConnectorSession,
    Environment,
    InstrumentRef,
    NativeIdentifier,
    Operation,
    SessionConfig,
)


class UnsupportedHistoryRange(ValueError):
    """The connector cannot serve the requested period, source or interval."""


def _UTC(value: datetime) -> datetime:
    """Canonicalize zero-offset instants so repeated wall times share one UTC key."""

    if type(value) is not datetime or value.utcoffset() != timedelta(0):
        raise ValueError("history timestamps require an explicit zero UTC offset")

    return value.astimezone(UTC)


def _IsKey(value: str) -> bool:
    """Reject blank and padded identity fields without changing native spelling."""

    return type(value) is str and bool(value) and value == value.strip()


def _CopyIdentifier(value: NativeIdentifier) -> NativeIdentifier:
    """Own one exact native identifier before it can scope a provider read."""

    if type(value) is not NativeIdentifier:
        raise TypeError("history requires exact native identifiers")

    namespace, native_value = value.namespace, value.value

    if not _IsKey(namespace) or not _IsKey(native_value):
        raise TypeError("history requires exact native identifiers")

    return NativeIdentifier(namespace, native_value)


def _CopyInstrument(value: InstrumentRef) -> InstrumentRef:
    """Detach provider identity from caller-owned or stateful record shells."""

    if type(value) is not InstrumentRef:
        raise TypeError("history requires an exact instrument reference")

    provider, primary, aliases = value.provider, value.primary, value.aliases

    if type(aliases) is not tuple or not _IsKey(provider):
        raise TypeError("history requires an exact instrument reference")

    return InstrumentRef(
        provider,
        _CopyIdentifier(primary),
        tuple(_CopyIdentifier(alias) for alias in aliases),
    )


def _CopyAccount(value: AccountRef) -> AccountRef:
    """Own the provider, environment and account scope used by a page request."""

    if type(value) is not AccountRef:
        raise TypeError("history requires an exact account reference")

    provider, environment, account_id = value.provider, value.environment, value.account_id

    if not _IsKey(provider) or type(environment) is not Environment or not _IsKey(account_id):
        raise TypeError("history requires an exact account reference")

    return AccountRef(provider, environment, account_id)


def _CopyConfig(value: SessionConfig) -> SessionConfig:
    """Detach request routing from the connector's caller-owned configuration."""

    if type(value) is not SessionConfig:
        raise TypeError("history requires an exact session configuration")

    account, endpoint = value.account, value.endpoint

    if type(endpoint) is not str or not endpoint.strip():
        raise TypeError("history requires an exact connector endpoint")

    return SessionConfig(_CopyAccount(account), endpoint)


@dataclass(frozen=True, slots=True)
class HistoryQuery:
    """One named candle stream and its half-open UTC range of bar opening times."""

    instrument: InstrumentRef
    source: str
    interval: str
    price_unit: str
    volume_unit: str
    start: datetime
    end: datetime

    def __post_init__(self) -> None:
        """Require complete identity, units and an increasing range."""

        object.__setattr__(self, "instrument", _CopyInstrument(self.instrument))

        if not all(map(_IsKey, (self.source, self.interval, self.price_unit, self.volume_unit))):
            raise ValueError("history requires a source, interval and units")

        object.__setattr__(self, "start", _UTC(self.start))
        object.__setattr__(self, "end", _UTC(self.end))

        if self.start >= self.end:
            raise ValueError("expected an increasing UTC history range")


def _CopyQuery(value: HistoryQuery) -> HistoryQuery:
    """Materialize one exact selection before checking or dispatching it."""

    if type(value) is not HistoryQuery:
        raise TypeError("history requires an exact query")

    instrument = value.instrument
    source, interval = value.source, value.interval
    price_unit, volume_unit = value.price_unit, value.volume_unit
    start, end = value.start, value.end

    return HistoryQuery(instrument, source, interval, price_unit, volume_unit, start, end)


@dataclass(frozen=True, slots=True)
class HistoryBar:
    """Exact OHLC and volume in query units, with the observed source and finality."""

    time: datetime
    source: str
    complete: bool
    open: Decimal
    high: Decimal
    low: Decimal
    close: Decimal
    volume: Decimal

    def __post_init__(self) -> None:
        """Reject uncertain provenance, inexact values and incoherent ranges."""

        object.__setattr__(self, "time", _UTC(self.time))

        if not _IsKey(self.source) or type(self.complete) is not bool:
            raise ValueError("a bar needs a source and explicit completion status")

        if not all(type(value) is Decimal and value.is_finite() for value in self._Values()):
            raise ValueError("bar values must be finite decimals")

        if self.volume < 0 or not self.low <= self.open <= self.high or not self.low <= self.close <= self.high:
            raise ValueError("inconsistent bar volume or price range")

    def _Values(self) -> tuple[Decimal, ...]:
        """Collect every quantity whose representation must survive a replay."""

        return self.open, self.high, self.low, self.close, self.volume


def _CopyBar(value: HistoryBar) -> HistoryBar:
    """Re-run every bar invariant and retain only an owned exact record."""

    if type(value) is not HistoryBar:
        raise TypeError("history requires an exact bar")

    time, source, complete = value.time, value.source, value.complete
    open_price, high, low, close = value.open, value.high, value.low, value.close
    volume = value.volume

    return HistoryBar(time, source, complete, open_price, high, low, close, volume)


@dataclass(frozen=True, slots=True)
class HistoryRequest:
    """First ask for the remaining range, then page within the connector's chosen chunk."""

    config: SessionConfig = field(repr=False)
    query: HistoryQuery
    start: datetime
    end: datetime
    cursor: str | None = field(repr=False)

    def __post_init__(self) -> None:
        """Normalize echoed bounds before comparing a replayed request."""

        object.__setattr__(self, "start", _UTC(self.start))
        object.__setattr__(self, "end", _UTC(self.end))


def _CopyRequest(value: HistoryRequest) -> HistoryRequest:
    """Reconstruct one request so adapter mutation cannot rewrite the validator's scope."""

    if type(value) is not HistoryRequest:
        raise TypeError("history requires an exact request")

    config, query = value.config, value.query
    start, end, cursor = value.start, value.end, value.cursor

    if cursor is not None and not _IsKey(cursor):
        raise TypeError("history requires an exact cursor")

    return HistoryRequest(_CopyConfig(config), _CopyQuery(query), start, end, cursor)


@dataclass(frozen=True, slots=True)
class HistoryPage:
    """One checkpoint record. A null next cursor explicitly commits coverage through chunk_end."""

    request: HistoryRequest
    chunk_end: datetime
    bars: tuple[HistoryBar, ...]
    next_cursor: str | None = field(repr=False)

    def __post_init__(self) -> None:
        """Keep the saved boundary and the next request on the same UTC timeline."""

        object.__setattr__(self, "chunk_end", _UTC(self.chunk_end))


READ_HISTORY_PAGE: Final[Operation[HistoryRequest, HistoryPage]] = Operation(
    "read_history_page", Capability.MARKET_DATA,
)


class _History:
    """Reconstruct progress and validate overlaps in one pass over the page journal."""

    def __init__(self) -> None:
        """Track cursors only within their chunk and retain both ranks for conflict checks."""

        self.cursors: set[str] = set()
        self.provisional: dict[datetime, HistoryBar] = {}
        self.completed: dict[datetime, HistoryBar] = {}

    def Accept(self, request: HistoryRequest, page: HistoryPage) -> tuple[HistoryRequest | None, HistoryPage]:
        """Validate one response before saving it or requesting further evidence."""

        if type(page) is not HistoryPage or type(page.bars) is not tuple:
            raise ValueError("unexpected history page or request scope")

        try:
            echoed = _CopyRequest(page.request)
            end = _UTC(page.chunk_end)
        except (TypeError, ValueError) as error:
            raise ValueError("unexpected history page or request scope") from error

        if echoed != request:
            raise ValueError("unexpected history page or request scope")

        cursor = page.next_cursor

        if not request.start < end <= request.end:
            raise ValueError("history chunk failed to advance within the requested range")

        if request.cursor is not None and end != request.end:
            raise ValueError("history chunk changed during pagination")

        if cursor is not None and (not _IsKey(cursor) or cursor in self.cursors):
            raise ValueError("invalid or repeated history cursor")

        accepted_bars: list[HistoryBar] = []

        for raw_bar in page.bars:
            try:
                bar = _CopyBar(raw_bar)
            except (TypeError, ValueError) as error:
                raise ValueError("unexpected historical bar or source") from error

            if bar.source != request.query.source:
                raise ValueError("unexpected historical bar or source")

            # Overlapping windows may repeat known bars but cannot backfill a committed gap.
            if bar.time >= end or (
                bar.time < request.start and bar.time not in self.completed and bar.time not in self.provisional
            ):
                raise ValueError("bar lies outside the history chunk")

            by_time = self.completed if bar.complete else self.provisional
            previous = by_time.get(bar.time)

            if previous is not None and any(
                left.compare_total(right) for left, right in zip(previous._Values(), bar._Values(), strict=True)
            ):
                raise ValueError("conflicting history bars with the same completion status")

            by_time[bar.time] = bar
            accepted_bars.append(bar)

        accepted_page = HistoryPage(
            _CopyRequest(request),
            end,
            tuple(_CopyBar(bar) for bar in accepted_bars),
            cursor,
        )

        if cursor is not None:
            self.cursors.add(cursor)

            return HistoryRequest(request.config, request.query, request.start, end, cursor), accepted_page

        self.cursors.clear()

        if end == request.query.end:
            return None, accepted_page

        return HistoryRequest(request.config, request.query, end, request.query.end, None), accepted_page

    def Finish(self) -> tuple[HistoryBar, ...]:
        """Choose final bars over provisional ones independently of arrival order."""

        self.provisional.update(self.completed)

        return tuple(self.provisional[time] for time in sorted(self.provisional))


def DownloadHistory(
    session: ConnectorSession,
    query: HistoryQuery,
    *,
    checkpoint: Iterable[HistoryPage] = (),
    save_page: Callable[[HistoryPage], None] | None = None,
) -> tuple[HistoryBar, ...]:
    """Read chronological bars, replaying an ordered prefix before any adapter call.

    Atomically append each validated page with save_page. After interruption,
    pass the committed pages as checkpoint. A finished journal needs no read.
    Malformed evidence raises ValueError. Connector and storage errors propagate
    without retries. The connector owns native range limits and cursor syntax.
    """

    query = _CopyQuery(query)
    config = _CopyConfig(session.Config)

    if query.instrument.provider != config.account.provider:
        raise ValueError("history query must belong to the session provider")

    history = _History()
    request: HistoryRequest | None = HistoryRequest(config, query, query.start, query.end, None)

    for page in checkpoint:
        if request is None:
            raise ValueError("unexpected history page after completion")

        request, _ = history.Accept(request, page)

    while request is not None:
        # The adapter receives a fully detached equivalent. A buggy handler
        # therefore cannot mutate the account or query that validates its reply.
        outbound = _CopyRequest(request)
        page = session.Invoke(READ_HISTORY_PAGE, outbound)
        request, accepted_page = history.Accept(request, page)

        if save_page is not None:
            save_page(accepted_page)

    return history.Finish()
