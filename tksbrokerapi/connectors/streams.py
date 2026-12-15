"""Share read-only feeds inside one connector session, with bounded per-reader delivery."""

from collections.abc import Callable, Iterable
from contextlib import ExitStack
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from queue import Full, Queue, ShutDown
from threading import RLock
from typing import Final

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    ConnectorSession,
    NativeIdentifier,
    Operation,
    SessionConfig,
    UnsupportedOperation,
    _OperationBinding,
)


class Channel(StrEnum):
    """Read channels with distinct subscription parameters."""

    ORDER_BOOK = "order_book"
    CANDLE = "candle"
    PORTFOLIO = "portfolio"
    POSITIONS = "positions"


@dataclass(frozen=True, slots=True)
class Topic:
    """A session-scoped source. Intervals are durations, depths count levels per side."""

    account: AccountRef
    channel: Channel
    instrument: NativeIdentifier | None = None
    depth: int | None = None
    interval: timedelta | None = None

    def __post_init__(self) -> None:
        """Reject ambiguous selectors, including booleans masquerading as depths."""

        if not isinstance(self.account, AccountRef) or not isinstance(self.channel, Channel):
            raise TypeError("expected an account and a stream channel")

        if self.channel in (Channel.ORDER_BOOK, Channel.CANDLE):
            if not isinstance(self.instrument, NativeIdentifier):
                raise ValueError("market streams require an instrument")

        elif self.instrument is not None:
            raise ValueError("account streams cannot select an instrument")

        if self.channel is Channel.ORDER_BOOK:
            if type(self.depth) is not int or self.depth <= 0:
                raise ValueError("expected a positive book depth")

        elif self.depth is not None:
            raise ValueError("only order books have a depth")

        if self.channel is Channel.CANDLE:
            if not isinstance(self.interval, timedelta) or self.interval <= timedelta():
                raise ValueError("expected a positive candle interval")

        elif self.interval is not None:
            raise ValueError("only candles have an interval")


@dataclass(frozen=True, slots=True)
class Listen:
    """Request a separate queue for a potentially shared upstream topic."""

    topic: Topic
    capacity: int = 32

    def __post_init__(self) -> None:
        """Reject unbounded queues before starting any producer."""

        if not isinstance(self.topic, Topic) or type(self.capacity) is not int or self.capacity <= 0:
            raise ValueError("expected a topic and a positive queue capacity")


class StreamClosed(Exception):
    """The subscription ended. The message carries the terminal reason."""


class Subscription:
    """A single consumer. Close explicitly to detach before session shutdown."""

    def __init__(self, feed: "Feed", capacity: int) -> None:
        """Allocate one independent mailbox and bind this handle to its original feed."""

        self._feed = feed
        self._queue = Queue[bytes](capacity)
        self._failure: str | None = None

    @property
    def Topic(self) -> Topic:
        """Expose the immutable scope to the receiving consumer."""

        return self._feed.topic

    @property
    def Active(self) -> bool:
        """Report false while awaiting a positive acknowledgement or after detach."""

        with self._feed._lock:
            return self._feed._accepted and self._failure is None

    @property
    def Failure(self) -> str | None:
        """Return the terminal reason even when no reader was waiting at shutdown."""

        with self._feed._lock:
            return self._failure

    def Read(self, timeout: float | None = None) -> bytes:
        """Wait outside the client lock. Raise queue.Empty on timeout, StreamClosed on termination."""

        try:
            frame = self._queue.get(timeout=timeout)
            self._queue.task_done()

            return frame

        except ShutDown:
            raise StreamClosed(self._failure) from None

    def Close(self) -> None:
        """Discard unread frames and wake any blocked reader exactly once."""

        self._feed._Detach(self, "closed")


class Feed:
    """A producer callback for one registration. Old callbacks cannot address a new feed."""

    def __init__(self, topic: Topic, owner: "_Streams") -> None:
        """Initialize pending state before any synchronous transport callback."""

        self.topic = topic
        self._feeds = owner.feeds
        self._lock = owner.lock
        self._listeners: set[Subscription] = set()
        self._accepted = False
        self._stop: Callable[[], None] | None = None

    def Accept(self) -> None:
        """Allow delivery after this particular topic was accepted."""

        with self._lock:
            self._accepted = True

    def Publish(self, frame: bytes) -> None:
        """Fan out immutable evidence without waiting for any consumer."""

        if type(frame) is not bytes:
            raise TypeError("stream evidence must be immutable bytes")

        with self._lock:
            if not self._accepted:
                return

            for listener in tuple(self._listeners):
                try:
                    listener._queue.put_nowait(frame)

                except Full:
                    # A dropped delta invalidates this reader's queued history.
                    self._Detach(listener, "overflow")

    def _Detach(self, listener: Subscription, reason: str) -> None:
        """Retire the upstream registration when the last consumer leaves."""

        with self._lock:
            if listener not in self._listeners:
                return

            self._listeners.remove(listener)
            listener._failure = reason
            listener._queue.shutdown(immediate=True)

            if not self._listeners:
                del self._feeds[self.topic]
                self._feeds = {}
                stop, self._stop = self._stop, None

                if stop is not None:
                    stop()

    def Fail(self, reason: str) -> None:
        """Terminate all listeners on this registration without disturbing other topics."""

        with self._lock:
            for listener in tuple(self._listeners):
                self._Detach(listener, reason)


CHECK_STREAM: Final[Operation[Topic, bool]] = Operation("check_stream", Capability.STREAMING)
SUBSCRIBE: Final[Operation[Listen, Subscription]] = Operation("subscribe", Capability.STREAMING)


class _Streams:
    """Serialize only local registration changes and nonblocking transport commands."""

    def __init__(
        self, config: SessionConfig, supports: Callable[[Topic], bool], start: Callable[[Feed], Callable[[], None]],
    ) -> None:
        """Keep all state private to one session, even across equal account references."""

        self.account = config.account
        self.supports = supports
        self.start = start
        self.lock = RLock()
        self.closed = False
        self.feeds: dict[Topic, Feed] = {}

    def Check(self, topic: Topic) -> bool:
        """Check scope and local capability metadata without submitting a request."""

        return isinstance(topic, Topic) and topic.account == self.account and self.supports(topic) is True

    def Subscribe(self, request: Listen) -> Subscription:
        """Join a pending or accepted feed, starting only the first registration."""

        if not isinstance(request, Listen) or not self.Check(request.topic):
            raise UnsupportedOperation(self.account, SUBSCRIBE)

        with self.lock:
            if self.closed:
                raise RuntimeError("stream session is closed")

            feed = self.feeds.get(request.topic)
            first = feed is None

            if feed is None:
                feed = Feed(request.topic, self)
                self.feeds[request.topic] = feed

            listener = Subscription(feed, request.capacity)
            feed._listeners.add(listener)

            if first:
                try:
                    stop = self.start(feed)

                    if not callable(stop):
                        raise TypeError("stream registration needs a cancellation function")

                except BaseException:
                    feed.Fail("start_failed")
                    raise

                if feed._listeners:
                    feed._stop = stop

                else:
                    # The adapter can reject or overflow synchronously during registration.
                    stop()

            return listener

    def Close(self) -> None:
        """Attempt every cancellation even if one producer reports a cleanup error."""

        with self.lock, ExitStack() as pending:
            self.closed = True

            for feed in tuple(self.feeds.values()):
                pending.callback(feed.Fail, "session_closed")


def OpenStreams(
    config: SessionConfig,
    *,
    supports: Callable[[Topic], bool],
    start: Callable[[Feed], Callable[[], None]],
    close: Callable[[], None],
    operations: Iterable[_OperationBinding] = (),
) -> ConnectorSession:
    """Bind streaming alongside synchronous reads.

    The adapter's start and returned cancellation function must only enqueue
    commands and never wait for a worker or another callback. A failed start
    must clean up its own partial registration. Close owns final worker joins
    and resource release after all readers have been woken.
    """

    streams = _Streams(config, supports, start)

    def Close() -> None:
        """Finish transport cleanup outside the registration lock."""

        try:
            streams.Close()

        finally:
            close()

    try:
        return ConnectorSession(
            config, (*operations, CHECK_STREAM.Bind(streams.Check), SUBSCRIBE.Bind(streams.Subscribe)), close=Close,
        )

    except BaseException:
        Close()
        raise
