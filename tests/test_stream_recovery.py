"""Verify shared feed recovery with deterministic clocks and no provider I/O."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
from threading import Barrier
from typing import Any

import pytest

from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.stream_recovery import (
    FeedHealth,
    FeedRecovery,
    FeedWatch,
    ReadAttempt,
    ReadMode,
    ScopedTopic,
)

_ACCOUNT = AccountRef("memory", Environment.SANDBOX, "demo")
_START = datetime(2026, 12, 15, tzinfo=UTC)


@dataclass(frozen=True)
class _Topic:
    """Stand in for an immutable connector selector."""

    account: AccountRef = field(compare=False)
    symbol: str


_A = _Topic(_ACCOUNT, "A")
_B = _Topic(_ACCOUNT, "B")


@dataclass(frozen=True)
class _Snapshot:
    """A reconciler result, including receipt evidence from the original session."""

    session_id: str
    topic: ScopedTopic
    received_at: datetime | None
    usable: bool = True

    @property
    def Usable(self) -> bool:
        """Expose the actual confirmation decision."""

        return self.usable


@dataclass
class _Clock:
    """Change simulated UTC and elapsed time independently of host time."""

    seconds: float = 0

    def Now(self) -> float:
        """Return elapsed seconds."""

        return self.seconds

    def Utc(self) -> datetime:
        """Supply the receipt clock for the same fixture."""

        return _START + timedelta(seconds=self.seconds)

    def Read(self, attempt: ReadAttempt) -> _Snapshot:
        """Simulate a successfully reconciled new baseline on the admitted route."""

        return _Snapshot(attempt.session_id, attempt.topic, self.Utc())

    def Open(self, **options: Any) -> FeedRecovery:
        """Open an independent local scheduler with the specified limits."""

        defaults: dict[str, Any] = {"streams": (_A, _B), "max_streams": 2, "max_requests": 20}

        return FeedRecovery("session", _ACCOUNT, clock=self.Now, utc_clock=self.Utc, **(defaults | options))


def _Claim(view: FeedWatch) -> ReadAttempt:
    """Fail the scenario at the first missed admission."""

    attempt = view.Claim()
    assert attempt is not None, "A required read was not admitted"

    return attempt


def test_SharedRecoveryAndLateEvidence() -> None:
    """Two views compete for the same deadline. A stale event cannot satisfy either."""

    clock = _Clock()
    session = clock.Open()
    left, right = session.Watch(_A), session.Watch(replace(_A))
    first = _Claim(left)
    assert first.mode is ReadMode.STREAM and right.PollInterval is None, "Stream scope was lost"
    assert session.Confirm(first, clock.Read(first)), "First baseline was not accepted"
    assert (left.Health, right.Health) == (FeedHealth.CURRENT,) * 2, "Views disagree about the confirmed baseline"
    assert right.Claim() is None, "View reopened an active stream"
    assert session.Disconnect(first, retry_after=10), "Disconnect was ignored"
    assert left.Health is right.Health is FeedHealth.STALE, "Disconnect left a trusted value"

    for now in (0, 5, 9.999):
        clock.seconds = now
        assert left.Claim() is right.Claim() is None, "A retry preceded the provider deadline"

    clock.seconds = 10
    barrier = Barrier(2)

    def Race(view: FeedWatch) -> ReadAttempt | None:
        """Race two consumers without introducing a wall-clock sleep."""

        barrier.wait(timeout=10)

        return view.Claim()

    with ThreadPoolExecutor(max_workers=2) as pool:
        winner, = [attempt for attempt in pool.map(Race, [left, right]) if attempt is not None]

    assert left.Health is right.Health is FeedHealth.STALE, "A registration acknowledgement confirmed the data"
    snapshot = clock.Read(winner)
    assert not session.Confirm(first, snapshot), "A retired registration was revived"
    assert not session.Deny(first), "A delayed authorization failure retired the new registration"
    assert not session.Disconnect(first, retry_after=60), "Duplicate failure extended the cooldown"

    for invalid in (
        replace(snapshot, usable=False), replace(snapshot, session_id="retired"), replace(snapshot, topic=_B),
        replace(snapshot, received_at=None), replace(snapshot, received_at=_START),
        replace(snapshot, received_at=clock.Utc() + timedelta(seconds=1)),
    ):
        assert not session.Confirm(winner, invalid), "Invalid evidence cleared a stale state"
        assert left.Health is FeedHealth.STALE and right.Claim() is None, "Repeated work during reconciliation"

    assert session.Confirm(winner, snapshot), "Fresh baseline was rejected"
    assert (left.Health, right.Health) == (FeedHealth.CURRENT,) * 2, "The views did not recover together"
    assert not session.Confirm(winner, snapshot), "One proof was applied twice"
    assert left.Close() is left.Close() is None, "An individual view retired a shared feed"
    assert right.Close() is winner and right.Close() is None, "Upstream cancellation must happen once"


def test_PollCadenceAndRollingBudget() -> None:
    """Count actual admissions, including failed polls, across two independent consumers."""

    clock = _Clock()
    session = clock.Open(max_streams=0, polls=(_A,), poll_interval=5, max_requests=2)
    views = [session.Watch(_A), session.Watch(_A)]
    reads = []

    for second in range(65):
        clock.seconds = second

        for view in views * 3:
            assert view.Mode is ReadMode.POLL and view.PollInterval == 5, "Polling must be visible"
            attempt = view.Claim()

            if attempt is not None:
                assert attempt.mode is ReadMode.POLL, "Polling attempted to open a stream"
                reads.append(second)

                if second == 0:
                    session.Disconnect(attempt)

                else:
                    assert session.Confirm(attempt, clock.Read(attempt)), "Poll could not confirm a snapshot"

            if 10 <= second < 60:
                assert view.Health is FeedHealth.STALE, "An expired poll stayed current while quota was unavailable"

    assert reads == [0, 5, 60], "Redraws, retries or window boundaries exceeded the shared budget"


@pytest.mark.parametrize("delay", [5, 30])
def test_ExpiredPollCannotResetTheRetryBudget(delay: int) -> None:
    """A baseline already one poll period old must not clear staleness or fund another retry."""

    clock = _Clock()
    session = clock.Open(max_streams=0, polls=(_A,), poll_interval=5, retry_limit=1)
    left, right = session.Watch(_A), session.Watch(_A)
    session.Disconnect(_Claim(left))
    clock.seconds = 5
    retry = _Claim(right)
    received = clock.Read(retry)
    clock.seconds += delay
    assert not session.Confirm(retry, received), "Late processing revived an expired poll"
    assert (left.Health, right.Health) == (FeedHealth.STALE,) * 2, "A view trusted the expired baseline"
    assert left.Claim() is right.Claim() is None, "A delayed confirmation reopened the pending read"
    assert session.Disconnect(retry), "The adapter could not retire its failed baseline"
    clock.seconds += 60
    assert left.Health is FeedHealth.EXHAUSTED and right.Claim() is None, "A stale poll reset the retry budget"


def test_PollFreshnessStartsAtReceiptWithoutAcceleratingReads() -> None:
    """Distinguish time in transit from time spent reconciling a received snapshot."""

    clock = _Clock()
    session = clock.Open(max_streams=0, polls=(_A,), poll_interval=5)
    left, right = session.Watch(_A), session.Watch(_A)
    first = _Claim(left)
    clock.seconds = 3
    received = clock.Read(first)
    clock.seconds = 6
    assert session.Confirm(first, received), "Transport latency shortened the receipt's usable lifetime"
    clock.seconds = 7.999
    assert (left.Health, right.Health) == (FeedHealth.CURRENT,) * 2, "The snapshot expired before its receipt deadline"
    clock.seconds = 8
    assert (left.Health, right.Health) == (FeedHealth.STALE,) * 2, "Confirmation extended the original receipt time"
    assert right.Claim() is None, "A stale display shortened the configured polling interval"
    clock.seconds = 11
    second = _Claim(right)
    assert left.Claim() is None and session.Confirm(second, clock.Read(second)), "The shared poll did not recover"
    assert (left.Health, right.Health) == (FeedHealth.CURRENT,) * 2, "A new receipt retained the old deadline"


@pytest.mark.parametrize("options", [{}, {"polls": (_A,)}, {"poll_interval": 1}, {"polls": (_B,), "poll_interval": 1}])
def test_PollingNeedsPermissionAndCapability(options: dict[str, Any]) -> None:
    """Unsupported reads and omitted policy must never become implicit transport calls."""

    clock = _Clock()
    view = clock.Open(max_streams=0, **options).Watch(_A)
    assert view.Health is FeedHealth.UNSUPPORTED and view.Mode is None, "Unexpected fallback"

    for clock.seconds in (0, 1, 60):
        assert view.Claim() is None, "Unsupported work was admitted"


def test_ProviderWindowAcrossTopicsAndModes() -> None:
    """Streaming and polling contend for the same calls, including after a view closes."""

    clock = _Clock()
    session = clock.Open(streams=(_A,), max_requests=2, polls=(_B,), poll_interval=2)
    source, fallback = session.Watch(_A), session.Watch(_B)
    session.Disconnect(_Claim(source), retry_after=70)
    clock.seconds = 60
    assert source.Claim() is fallback.Claim() is None, "A long provider delay was truncated"
    clock.seconds = 70
    stream = _Claim(source)
    read = _Claim(fallback)
    assert fallback.Close() is read and source.Close() is stream, "A pending admission leaked"
    assert session.Watch(_A).Claim() is None, "Reattachment reset the shared budget"


def test_CapacityAndGeneration() -> None:
    """A pending registration occupies its slot and a reopened topic requires new evidence."""

    clock = _Clock()
    session = clock.Open(max_streams=1)
    first, second = session.Watch(_A), session.Watch(_B)
    retired = _Claim(first)
    assert second.Claim() is None, "A pending stream did not reserve capacity"
    assert first.Close() is retired, "Last close lost the pending registration"
    active = _Claim(second)
    assert session.Confirm(active, clock.Read(active)), "Second topic was not confirmed"
    reopened = session.Watch(_A)
    assert reopened.Claim() is None, "A confirmed stream exceeded capacity"
    second.Close()
    replacement = _Claim(reopened)
    assert not session.Confirm(retired, clock.Read(replacement)), "A late response rebound to a new view"
    assert session.Close() == (replacement,) and session.Close() == (), "Session did not drain once"
    assert reopened.Claim() is None and reopened.Close() is None, "Closed session resumed work"


def test_AuthorizationDenialAndCancellation() -> None:
    """An authorization failure retires all work. Closing the final view cancels retries."""

    clock = _Clock()
    session = clock.Open()
    first, second = session.Watch(_A), session.Watch(_B)
    session.Disconnect(_Claim(first), retry_after=10)
    first.Close()
    clock.seconds = 60
    assert first.Health is FeedHealth.CANCELLED and first.Claim() is None, "Detached view recovered"
    other = session.Watch(_A)
    session.Disconnect(_Claim(other))
    denied = _Claim(second)
    assert session.Deny(denied) == (denied,), "The denied pending request was not retired"
    clock.seconds += 60
    assert other.Health is second.Health is FeedHealth.DENIED, "A retired session still trusts a topic"
    assert other.Claim() is second.Claim() is None, "Authorization refusal triggered a retry"

    with pytest.raises(RuntimeError):
        session.Watch(_A)


@pytest.mark.parametrize("foreign", [
    replace(_ACCOUNT, provider="other"), replace(_ACCOUNT, account_id="another"),
    replace(_ACCOUNT, environment=Environment.LIVE),
])
def test_RejectScopeChange(foreign: AccountRef) -> None:
    """Provider, account and environment must match before registration."""

    clock = _Clock()
    topic = _Topic(foreign, "A")

    with pytest.raises(ValueError):
        clock.Open(polls=(_A, topic))

    session = clock.Open()

    with pytest.raises(ValueError):
        session.Watch(topic)

    attempt = _Claim(session.Watch(_A))
    assert not session.Confirm(attempt, replace(clock.Read(attempt), topic=topic)), "Foreign receipt was trusted"


def test_RetryBudgetAndBoundedBackoff() -> None:
    """An outage cannot cause spin, unbounded delays or unlimited attempts."""

    clock = _Clock()
    session = clock.Open(retry_limit=8, window_seconds=1)
    view = session.Watch(_A)

    for delay in (1, 2, 4, 8, 16, 32, 60, 60):
        assert session.Disconnect(_Claim(view)), "Active failure was not recorded"
        clock.seconds += delay - 0.125
        assert view.Claim() is None, "Backoff ended too early"
        clock.seconds += 0.125

    session.Disconnect(_Claim(view))
    clock.seconds += 1000
    assert view.Health is FeedHealth.EXHAUSTED and view.Claim() is None, "Retry budget was ignored"


@pytest.mark.parametrize("options", [
    {"max_streams": True}, {"max_streams": -1}, {"max_requests": 0}, {"max_requests": False},
    {"retry_limit": 11}, {"retry_limit": -1}, {"poll_interval": 0}, {"window_seconds": 0},
    {"poll_interval": -0.5}, {"poll_interval": float("inf")}, {"window_seconds": float("nan")}, {"window_seconds": 10**400},
])
def test_RejectInvalidLimits(options: dict[str, Any]) -> None:
    """An ill-defined budget cannot authorize a read."""

    with pytest.raises(ValueError):
        _Clock().Open(**options)


def test_InvalidTimesFailClosed() -> None:
    """A malformed provider wait or clock cannot silently authorize a new request."""

    clock = _Clock(5)
    session = clock.Open()
    view = session.Watch(_A)
    attempt = _Claim(view)

    with pytest.raises(ValueError):
        session.Confirm(attempt, replace(clock.Read(attempt), received_at=datetime(2026, 1, 1)))

    with pytest.raises(ValueError):
        session.Disconnect(attempt, retry_after=float("nan"))

    assert view.Health is FeedHealth.EXHAUSTED, "Malformed retry guidance left an active route"
    clock.seconds = 1

    with pytest.raises(ValueError):
        session.Watch(_B).Claim()


def test_ReattachPreservesRecoveryHistory() -> None:
    """Losing the last view cannot bypass backoff, exhaustion or receipt order."""

    clock = _Clock()
    session = clock.Open(retry_limit=1)
    view = session.Watch(_A)
    original = _Claim(view)
    receipt = clock.Read(original)
    assert session.Confirm(original, receipt) and view.Close() is original, "Initial stream failed"
    reopened = session.Watch(_A)
    next_read = _Claim(reopened)
    assert not session.Confirm(next_read, receipt), "A cached receipt confirmed a new registration"
    session.Disconnect(next_read)
    reopened.Close()
    replacement = session.Watch(_A)
    assert replacement.Claim() is None, "Reattachment skipped backoff"
    clock.seconds += 1
    session.Disconnect(_Claim(replacement))
    replacement.Close()
    clock.seconds += 60
    final = session.Watch(_A)
    assert final.Health is FeedHealth.EXHAUSTED and final.Claim() is None, "Reattachment reset retries"


@pytest.mark.parametrize("confirmed", [True, False])
def test_ReattachPreservesPollInterval(confirmed: bool) -> None:
    """Closing and reopening a view cannot accelerate pending or completed polls."""

    clock = _Clock()
    session = clock.Open(max_streams=0, polls=(_A,), poll_interval=30)
    first = session.Watch(_A)
    read = _Claim(first)

    if confirmed:
        assert session.Confirm(read, clock.Read(read)), "Poll was not confirmed"

    first.Close()
    next_view = session.Watch(_A)
    assert next_view.Health is FeedHealth.STALE and next_view.Claim() is None, "Poll period was reset"
    clock.seconds += 30
    assert _Claim(next_view) is not read, "Reused an old admission"


def test_RequireSessionAndDiscardUnsupportedTopic() -> None:
    """A missing session is invalid and a detached unsupported topic cannot trigger work."""

    with pytest.raises(ValueError):
        FeedRecovery(" ", _ACCOUNT, streams=(), max_requests=1, max_streams=0)

    unsupported = _Clock().Open(streams=()).Watch(_A)
    assert unsupported.Close() is None and unsupported.Claim() is None, "Unsupported read became active"


def test_NonzeroDelayBelowClockResolution() -> None:
    """Even a small policy interval cannot permit multiple polls during one tick."""

    clock = _Clock(100.0)
    session = clock.Open(max_streams=0, polls=(_A,), poll_interval=1e-16)
    view = session.Watch(_A)
    read = _Claim(view)
    assert session.Confirm(read, clock.Read(read)), "First poll was not confirmed"
    assert view.Claim() is None, "A sub-tick interval allowed an immediate repeat"
