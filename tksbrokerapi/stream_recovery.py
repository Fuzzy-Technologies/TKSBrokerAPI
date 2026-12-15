"""Coordinate read-only recovery for all views of a single connector session.

The adapter owns I/O. It claims one attempt, requests a full baseline and
reports the reconciler's decision. No arbitrary broker action can be replayed.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from enum import StrEnum
from math import inf, nextafter
from sys import float_info
from threading import Lock
from time import monotonic
from typing import Protocol

from tksbrokerapi.connectors.contract import AccountRef


class ScopedTopic(Protocol):
    """The immutable, hashable subscription key supplied by the connector."""

    @property
    def account(self) -> AccountRef:
        """Return the owning provider, environment and account."""

        ...


class ConfirmedRead(Protocol):
    """The subset of a reconciled snapshot needed to prove recovery."""

    @property
    def session_id(self) -> str:
        """Identify the session that received the evidence."""

        ...

    @property
    def topic(self) -> ScopedTopic:
        """Identify the exact channel, selector and stream parameters."""

        ...

    @property
    def received_at(self) -> datetime | None:
        """Report the latest confirmed UTC receipt time."""

        ...

    @property
    def Usable(self) -> bool:
        """True only after the reconciler confirms a consistent value."""

        ...


class ReadMode(StrEnum):
    """A stream providing an initial baseline or a single snapshot read."""

    STREAM = "stream"
    POLL = "poll"


class FeedHealth(StrEnum):
    """Only CURRENT permits use of a confirmed value."""

    STALE = "stale"
    CURRENT = "current"
    UNSUPPORTED = "unsupported"
    EXHAUSTED = "exhausted"
    CANCELLED = "cancelled"
    DENIED = "denied"


@dataclass(frozen=True, slots=True, eq=False)
class ReadAttempt:
    """One admission. Identity binds delayed callbacks to the original registration."""

    session_id: str = field(repr=False)
    topic: ScopedTopic = field(repr=False)
    mode: ReadMode
    started_at: datetime


@dataclass(slots=True)
class _Route:
    """State shared by views with the exact same subscription key."""

    mode: ReadMode | None
    health: FeedHealth
    listeners: int = 0
    due: float = 0
    fresh_until: float = 0
    failures: int = 0
    attempt: ReadAttempt | None = None
    received_at: datetime | None = None


def _Seconds(value: float) -> float:
    """Reject negative, ambiguous or non-finite timing information."""

    if type(value) not in (int, float) or not 0 <= value <= float_info.max:
        raise ValueError("expected finite nonnegative seconds")

    return float(value)


def _Deadline(now: float, delay: float) -> float:
    """Preserve a positive delay even below the clock's current resolution."""

    return max(now + delay, nextafter(now, inf)) if delay else now


def _Utc(value: datetime) -> datetime:
    """Keep admission and receipt times on the same UTC basis."""

    if not isinstance(value, datetime) or value.utcoffset() != timedelta():
        raise ValueError("expected a UTC instant")

    return value


class FeedRecovery:
    """Share one sliding request window and a stream ceiling across all session topics.

    Supply exact locally supported topics for each read mode. Polling also
    requires a positive interval in seconds. Use one instance per session
    and a fresh session identifier after any context switch. The injected
    clocks must be local and nonblocking.
    """

    def __init__(
        self, session_id: str, account: AccountRef, *,
        streams: Iterable[ScopedTopic], max_streams: int, max_requests: int,
        window_seconds: float = 60, polls: Iterable[ScopedTopic] = (), poll_interval: float | None = None,
        retry_limit: int = 5, clock: Callable[[], float] = monotonic,
        utc_clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        """Fix the capabilities and limits before admitting any view."""

        if type(session_id) is not str or not session_id.strip() or type(account) is not AccountRef:
            raise ValueError("expected an explicit session and account")

        if type(max_streams) is not int or max_streams < 0 or type(max_requests) is not int or max_requests < 1:
            raise ValueError("expected nonnegative stream and positive request limits")

        if type(retry_limit) is not int or not 0 <= retry_limit <= 10:
            raise ValueError("expected zero to ten automatic retries")

        if not _Seconds(window_seconds) or poll_interval is not None and not _Seconds(poll_interval):
            raise ValueError("window and polling periods must be positive")

        self._session = session_id
        self._account = account
        self._streams = self._Capabilities(streams)
        self._polls = self._Capabilities(polls)

        self._limit = max_requests
        self._window = window_seconds
        self._capacity = max_streams
        self._interval = poll_interval
        self._retry_limit = retry_limit
        self._clock = clock
        self._utc = utc_clock
        self._last = 0.0
        self._cooldown = 0.0
        self._starts: deque[float] = deque()
        self._routes: dict[ScopedTopic, _Route] = {}
        self._lock = Lock()
        self._closed = False

    def _Capabilities(self, topics: Iterable[ScopedTopic]) -> frozenset[ScopedTopic]:
        """Validate all supplied account bindings before deduplicating keys."""

        result = set()

        for topic in topics:
            self._Check(topic)
            result.add(topic)

        return frozenset(result)

    def _Check(self, topic: ScopedTopic) -> None:
        """Reject foreign topics before shared routing or budget consumption."""

        if type(topic.account) is not AccountRef or topic.account != self._account:
            raise ValueError("topic belongs to another account scope")

    def _Now(self) -> float:
        """A regressing clock must never reopen a prior request window."""

        now = _Seconds(self._clock())

        if now < self._last:
            raise ValueError("recovery requires a monotonic clock")

        self._last = now

        return now

    def Watch(self, topic: ScopedTopic) -> FeedWatch:
        """Attach a local view. No request or implicit polling occurs on attachment."""

        self._Check(topic)

        with self._lock:
            if self._closed:
                raise RuntimeError("session is retired")

            if topic not in self._routes:
                route = _Route(None, FeedHealth.UNSUPPORTED)

                if self._capacity and topic in self._streams:
                    route = _Route(ReadMode.STREAM, FeedHealth.STALE)

                elif self._interval is not None and topic in self._polls:
                    route = _Route(ReadMode.POLL, FeedHealth.STALE)

                self._routes[topic] = route

            route = self._routes[topic]
            route.listeners += 1

            return FeedWatch(self, topic, route)

    def _Claim(self, topic: ScopedTopic, route: _Route) -> ReadAttempt | None:
        """Reserve one bounded read under the session lock, without calling the transport."""

        self._Check(topic)

        if self._routes.get(topic) is not route or route.mode is None or route.attempt is not None:
            return None

        now = self._Now()

        if now < max(route.due, self._cooldown):
            return None

        if route.mode is ReadMode.STREAM and sum(
            item.mode is ReadMode.STREAM and item.attempt is not None for item in self._routes.values()
        ) >= self._capacity:
            return None

        while self._starts and now - self._starts[0] >= self._window:
            self._starts.popleft()

        if len(self._starts) >= self._limit:
            return None

        attempt = ReadAttempt(self._session, topic, route.mode, _Utc(self._utc()))
        self._starts.append(now)
        route.attempt = attempt

        if route.mode is ReadMode.POLL:
            assert self._interval is not None, "A poll requires explicit permission"
            route.due = _Deadline(now, self._interval)

        return attempt

    def _Find(self, attempt: ReadAttempt) -> _Route | None:
        """Ignore callbacks for retired sessions, earlier attempts and detached topics."""

        route = self._routes.get(attempt.topic)

        return route if route is not None and route.attempt is attempt else None

    def Confirm(self, attempt: ReadAttempt, snapshot: ConfirmedRead) -> bool:
        """Accept only a fresh reconciled baseline for this exact admission.

        A poll expires one interval after receipt, even when reconciliation
        is delayed. If no valid baseline can arrive, report a disconnect to
        retire the attempt.
        """

        with self._lock:
            route = self._Find(attempt)

            if route is None or route.health is not FeedHealth.STALE:
                return False

            received = snapshot.received_at

            if (
                snapshot.session_id != self._session or snapshot.topic != attempt.topic
                or snapshot.topic.account != self._account or snapshot.Usable is not True
                or received is None or _Utc(received) < attempt.started_at
                or (route.received_at is not None and received <= route.received_at)
            ):
                return False

            confirmed = _Utc(self._utc())

            if received > confirmed:
                return False

            if route.mode is ReadMode.POLL:
                assert self._interval is not None, "A poll requires explicit permission"
                age = (confirmed - received).total_seconds()

                if age >= self._interval:
                    return False

                # Processing consumes freshness but cannot shorten the delay before the next request.
                now = self._Now()
                route.fresh_until = _Deadline(now, self._interval - age)
                route.due = _Deadline(now, self._interval)
                route.attempt = None

            route.received_at = received
            route.health = FeedHealth.CURRENT
            route.failures = 0

            return True

    def Disconnect(self, attempt: ReadAttempt, *, retry_after: float = 0) -> bool:
        """Invalidate a failed read and respect provider-wide cooldown in seconds.

        Local reconnect backoff doubles from one second up to sixty. A
        longer provider delay takes precedence. No reconnect is scheduled
        after the retry budget is exhausted.
        """

        with self._lock:
            route = self._Find(attempt)

            if route is None:
                return False

            route.attempt = None
            route.health = FeedHealth.EXHAUSTED
            route.failures += 1
            now = self._Now()
            self._cooldown = max(self._cooldown, _Deadline(now, _Seconds(retry_after)))

            if route.failures <= self._retry_limit:
                backoff = min(60, 2 ** (route.failures - 1))
                period = self._interval if route.mode is ReadMode.POLL else None
                route.due = _Deadline(now, max(backoff, period or 0))
                route.health = FeedHealth.STALE

            return True

    def _Stop(self, health: FeedHealth) -> tuple[ReadAttempt, ...]:
        """Retire all topics and return outstanding registrations for adapter cancellation."""

        pending = []

        for route in self._routes.values():
            route.health = health

            if route.attempt is not None:
                pending.append(route.attempt)
                route.attempt = None

        self._closed = True
        self._routes.clear()

        return tuple(pending)

    def Deny(self, attempt: ReadAttempt) -> tuple[ReadAttempt, ...]:
        """A current authorization failure retires the session, including any polling fallback."""

        with self._lock:
            if self._Find(attempt) is None:
                return ()

            return self._Stop(FeedHealth.DENIED)

    def Close(self) -> tuple[ReadAttempt, ...]:
        """Cancel local recovery for the entire session before the adapter closes its handles."""

        with self._lock:
            return self._Stop(FeedHealth.CANCELLED)


class FeedWatch:
    """One view of a shared route. Obtain handles through FeedRecovery.Watch."""

    def __init__(self, owner: FeedRecovery, topic: ScopedTopic, route: _Route) -> None:
        """Bind this view to one registration for its entire lifetime."""

        self._owner = owner
        self._topic = topic
        self._route = route
        self._closed = False

    @property
    def Mode(self) -> ReadMode | None:
        """Expose the actual read mode, or None for an unsupported view."""

        return self._route.mode

    @property
    def PollInterval(self) -> float | None:
        """Expose the polling period in seconds only on an explicitly enabled fallback."""

        return self._owner._interval if self.Mode is ReadMode.POLL else None

    def _Health(self) -> FeedHealth:
        """Expire a previous poll at its deadline even when all request slots are busy."""

        if self._closed:
            return FeedHealth.CANCELLED

        if (
            self.Mode is ReadMode.POLL and self._route.health is FeedHealth.CURRENT
            and self._owner._Now() >= self._route.fresh_until
        ):
            self._route.health = FeedHealth.STALE

        return self._route.health

    @property
    def Health(self) -> FeedHealth:
        """Observe local freshness without triggering a request."""

        with self._owner._lock:
            return self._Health()

    def Claim(self) -> ReadAttempt | None:
        """Give exactly one eligible caller permission to start a new read."""

        with self._owner._lock:
            if self._Health() is not FeedHealth.STALE:
                return None

            return self._owner._Claim(self._topic, self._route)

    def Close(self) -> ReadAttempt | None:
        """Detach once. Only the last listener can receive a handle to cancel upstream."""

        with self._owner._lock:
            if self._closed:
                return None

            self._closed = True
            route = self._route
            route.listeners -= 1

            if route.listeners or self._owner._closed:
                return None

            # Known topics retain their session limits and last receipt across redraws.
            if route.mode is None:
                del self._owner._routes[self._topic]

            elif route.health is FeedHealth.CURRENT:
                route.health = FeedHealth.STALE

            pending, route.attempt = route.attempt, None

            return pending
