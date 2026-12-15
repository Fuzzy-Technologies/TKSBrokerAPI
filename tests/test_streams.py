"""Exercise session-local sharing, bounded fan-out and cancellation without a broker."""

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from queue import Empty
from threading import Event, Thread

import pytest

from tksbrokerapi.client import BrokerClient
from tksbrokerapi.connectors.contract import (
    LIST_ACCOUNTS,
    AccountRef,
    Capability,
    Environment,
    NativeIdentifier,
    SessionConfig,
    UnsupportedOperation,
)
from tksbrokerapi.connectors.streams import (
    CHECK_STREAM,
    SUBSCRIBE,
    Channel,
    Feed,
    Listen,
    OpenStreams,
    StreamClosed,
    Topic,
)

ACCOUNT = AccountRef("memory", Environment.SANDBOX, "one")
SECOND = AccountRef("memory", Environment.SANDBOX, "two")
SYMBOL = NativeIdentifier("symbol", "DEMO")
BOOK = Topic(ACCOUNT, Channel.ORDER_BOOK, SYMBOL, depth=10)


class Memory:
    """Hold synthetic producers by registration, including retired callbacks for replay."""

    def __init__(self) -> None:
        """Count upstream transitions independent of the number of readers."""

        self.started: list[Feed] = []
        self.stopped: list[Feed] = []
        self.closed = 0

    def Start(self, feed: Feed):
        """Keep the request pending until the fixture acknowledges it."""

        self.started.append(feed)

        return lambda: self.stopped.append(feed)

    def Close(self):
        """Count joins of all transport resources."""

        self.closed += 1

    def Open(self, account: AccountRef = ACCOUNT):
        """Attach streaming beside a synchronous operation on a non-FIGI provider."""

        return OpenStreams(
            SessionConfig(account, "memory://fixture"),
            supports=lambda topic: topic.channel is not Channel.CANDLE,
            start=self.Start, close=self.Close, operations=(LIST_ACCOUNTS.Bind(lambda _: (account,)),),
        )


def test_OneRegistrationOwnsBothReaders() -> None:
    """Share a pending subscription and ignore stale traffic after its final detach."""

    memory = Memory()

    with memory.Open() as session:
        assert session.Capabilities() == (Capability.ACCOUNTS, Capability.STREAMING), "Missing stream capability"
        assert session.Invoke(CHECK_STREAM, BOOK) and not memory.started, "Local discovery started a producer"
        first = session.Invoke(SUBSCRIBE, Listen(BOOK))
        second = session.Invoke(SUBSCRIBE, Listen(BOOK, capacity=1))
        feed, = memory.started
        assert not first.Active and not second.Active, "A pending subscription appears active"
        feed.Publish(b"premature")

        with pytest.raises(Empty):
            second.Read(0)

        feed.Accept()
        feed.Publish(b"shared")
        assert first.Active and second.Active and first.Topic == BOOK, "Acceptance did not reach both listeners"
        assert first.Read(0) == second.Read(0) == b"shared", "A competing reader consumed a shared event"
        first.Close()
        first.Close()
        assert memory.stopped == [], "First detach stopped the other listener"
        second.Close()
        second.Close()
        assert memory.stopped == [feed], "Final detach did not release exactly one producer"
        later = session.Invoke(SUBSCRIBE, Listen(BOOK))
        feed.Fail("late failure")
        feed.Publish(b"stale")
        memory.started[1].Accept()
        memory.started[1].Publish(b"new")
        assert later.Read(0) == b"new", "Retired callback entered a new feed"

    session.Close()
    assert memory.stopped == memory.started and memory.closed == 1, "Session cleanup lost or repeated a release"
    assert later.Failure == "session_closed", "Session closure was not visible"


def test_IdleFeedCannotBlockIndependentReadOrShutdown() -> None:
    """An idle producer and blocked reader both terminate without another market event."""

    memory = Memory()
    waiting = Event()
    cancelled = Event()
    worker = Thread(target=cancelled.wait, name="idle-stream-test", daemon=True)
    client = BrokerClient(memory.Open)

    def Start(feed: Feed):
        """Start a worker that waits only for an explicit cancellation."""

        worker.start()
        feed.Accept()

        return cancelled.set

    def Close():
        """Join the worker during adapter shutdown."""

        worker.join(2)

    memory.Start = Start
    memory.Close = Close

    with ThreadPoolExecutor(max_workers=2) as pool, client:
        handle = client.Invoke(SUBSCRIBE, Listen(BOOK))

        def Read():
            """Simulate a view waiting for the next observation."""

            waiting.set()
            handle.Read(5)

        reader = pool.submit(Read)
        assert waiting.wait(2), "Reader did not enter the wait"
        assert pool.submit(client.Invoke, LIST_ACCOUNTS, None).result(2) == (ACCOUNT,), "Independent read blocked"
        pool.submit(client.Close).result(3)

        with pytest.raises(StreamClosed, match="session_closed"):
            reader.result(2)

    assert not worker.is_alive() and cancelled.is_set(), "An idle worker survived close"


def test_TopicAndAccountSeparation() -> None:
    """Separate depth, environment, session and account even for the same native symbol."""

    left, right, twin = Memory(), Memory(), Memory()
    other = Topic(SECOND, Channel.ORDER_BOOK, SYMBOL, depth=10)
    deeper = Topic(ACCOUNT, Channel.ORDER_BOOK, SYMBOL, depth=20)
    live = Topic(AccountRef("memory", Environment.LIVE, "one"), Channel.ORDER_BOOK, SYMBOL, depth=10)
    candle = Topic(ACCOUNT, Channel.CANDLE, SYMBOL, interval=timedelta(minutes=1))

    with left.Open() as one, right.Open(SECOND) as two, twin.Open() as parallel:
        for topic in (live, other, candle):
            assert not one.Invoke(CHECK_STREAM, topic), "Unsupported scope advertised"

            with pytest.raises(UnsupportedOperation):
                one.Invoke(SUBSCRIBE, Listen(topic))

        assert not left.started, "Unsupported operation reached transport"
        handles = [
            one.Invoke(SUBSCRIBE, Listen(BOOK)), one.Invoke(SUBSCRIBE, Listen(deeper)),
            two.Invoke(SUBSCRIBE, Listen(other)), parallel.Invoke(SUBSCRIBE, Listen(BOOK)),
        ]

        for i, feed in enumerate([*left.started, *right.started, *twin.started]):
            feed.Accept()
            feed.Publish(bytes([i]))

        assert [row.Read(0) for row in handles] == [bytes([i]) for i in range(4)], "Two scoped feeds collided"


def test_OverflowInvalidatesOnlyLaggingConsumer() -> None:
    """Refuse a partial queue after loss and avoid blocking a faster listener."""

    memory = Memory()

    with memory.Open() as session:
        slow = session.Invoke(SUBSCRIBE, Listen(BOOK, 2))
        fast = session.Invoke(SUBSCRIBE, Listen(BOOK, 1))
        feed, = memory.started
        feed.Accept()

        for value in (b"A", b"B", b"C"):
            feed.Publish(value)
            assert fast.Read(0) == value, "A stalled view blocked a responsive reader"

        with pytest.raises(StreamClosed, match="overflow"):
            slow.Read(0)

        assert not slow.Active and not memory.stopped, "Overflow cancelled the healthy listener"
        fast.Close()

    assert memory.stopped == memory.started, "An overflow left the upstream attached"


@pytest.mark.parametrize("arguments", [
    (ACCOUNT, "order_book", SYMBOL, 1), (ACCOUNT, Channel.ORDER_BOOK, SYMBOL, True),
    (ACCOUNT, Channel.ORDER_BOOK, SYMBOL, 0), (ACCOUNT, Channel.ORDER_BOOK, None, 1),
    (ACCOUNT, Channel.CANDLE, SYMBOL, None, timedelta()), (ACCOUNT, Channel.POSITIONS, SYMBOL),
    (ACCOUNT, Channel.PORTFOLIO, None, 1), (ACCOUNT, Channel.ORDER_BOOK, SYMBOL, 1, timedelta(hours=1)),
])
def test_InvalidSelections(arguments) -> None:
    """Reject ambiguous selectors before opening a feed."""

    with pytest.raises((TypeError, ValueError)):
        Topic(*arguments)


@pytest.mark.parametrize("capacity", [True, 0, -1, 0.1])
def test_InvalidQueue(capacity) -> None:
    """Reject accidental unbounded queue sizes."""

    with pytest.raises(ValueError):
        Listen(BOOK, capacity)


def test_RetryAfterStartFailureAndImmediateRejection() -> None:
    """Release stale local registrations even if the source calls back inside Start."""

    memory = Memory()

    def Start(feed: Feed):
        """Fail once, reject once and accept once without leaking a producer."""

        memory.started.append(feed)

        if len(memory.started) == 1:
            raise OSError("not connected")

        if len(memory.started) == 2:
            feed.Fail("rejected")

        else:
            feed.Accept()

        return lambda: memory.stopped.append(feed)

    memory.Start = Start

    with memory.Open() as session:
        with pytest.raises(OSError):
            session.Invoke(SUBSCRIBE, Listen(BOOK))

        rejected = session.Invoke(SUBSCRIBE, Listen(BOOK))
        assert not rejected.Active and rejected.Failure == "rejected", "Immediate rejection was overwritten"
        assert session.Invoke(SUBSCRIBE, Listen(BOOK)).Active, "Retry did not start a fresh registration"

    assert memory.stopped == memory.started[1:], "A partial registration leaked or was released twice"


def test_ShutdownExhaustsCancellationsAfterOneFailure() -> None:
    """Keep cleanup exhaustive and single-shot even when a cancellation command fails."""

    memory = Memory()

    def Start(feed: Feed):
        """Fail the first stop attempted by the teardown stack."""

        def Stop():
            """Record every attempted stop."""

            memory.stopped.append(feed)

            if len(memory.stopped) == 1:
                raise RuntimeError("cleanup failed")

        return Stop

    memory.Start = Start
    session = memory.Open()
    handles = [session.Invoke(SUBSCRIBE, Listen(key)) for key in (BOOK, Topic(ACCOUNT, Channel.POSITIONS))]

    with pytest.raises(RuntimeError, match="cleanup failed"):
        session.Close()

    session.Close()
    assert all(handle.Failure == "session_closed" for handle in handles), "One listener survived cleanup"
    assert len(memory.stopped) == 2 and memory.closed == 1, "Cleanup was incomplete or duplicated"


def test_ConcurrentDetachAndShutdown() -> None:
    """Drain concurrent cancellation requests without a second upstream release."""

    memory = Memory()
    start = Event()

    with BrokerClient(memory.Open) as client, ThreadPoolExecutor(max_workers=8) as pool:
        handles = list(pool.map(lambda _: client.Invoke(SUBSCRIBE, Listen(BOOK)), range(16)))
        feed, = memory.started
        feed.Accept()

        def Close(handle):
            """Start a mix of repeated close requests alongside client shutdown."""

            assert start.wait(2), "Concurrent cancellation never started"
            handle.Close()

        pending = [pool.submit(Close, target) for target in (*handles[:4], client, *handles, client)]
        start.set()

        for future in pending:
            future.result(2)

    assert memory.stopped == [feed] and memory.closed == 1, "Concurrent closes duplicated an upstream release"
    assert all(not handle.Active for handle in handles), "A view survived shutdown"


def test_FailedSessionConstructionReleasesResources() -> None:
    """Verify ownership if a duplicate binding prevents the session from opening."""

    memory = Memory()

    with pytest.raises(ValueError, match="duplicate connector operation"):
        OpenStreams(
            SessionConfig(ACCOUNT, "memory://fixture"), supports=lambda _: True, start=memory.Start,
            close=memory.Close, operations=(CHECK_STREAM.Bind(lambda _: False),),
        )

    assert memory.closed == 1 and not memory.started, "Failed construction leaked transport resources"


def test_InvalidProducerContract() -> None:
    """Require immutable evidence and a usable cancellation operation."""

    memory = Memory()

    with memory.Open() as session:
        handle = session.Invoke(SUBSCRIBE, Listen(BOOK))
        feed, = memory.started

        with pytest.raises(TypeError, match="immutable bytes"):
            feed.Publish(bytearray(b"example"))

        assert not handle.Active, "Mutable data incorrectly activated a pending stream"

    with OpenStreams(
        SessionConfig(ACCOUNT, "memory://fixture"), supports=lambda _: True,
        start=lambda _: None, close=memory.Close,
    ) as broken, pytest.raises(TypeError, match="cancellation"):
        broken.Invoke(SUBSCRIBE, Listen(BOOK))


def test_CloseDuringCapabilityCheckPreventsLateStart() -> None:
    """Close the raw connector between admission and the final registration lock."""

    memory = Memory()
    checking, resume = Event(), Event()

    def Supports(_):
        """Pause local discovery at the only point before registration."""

        checking.set()
        assert resume.wait(2), "Capability inspection did not resume"

        return True

    session = OpenStreams(
        SessionConfig(ACCOUNT, "memory://fixture"), supports=Supports, start=memory.Start, close=memory.Close,
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        handle = pool.submit(session.Invoke, SUBSCRIBE, Listen(BOOK))
        assert checking.wait(2), "Registration did not enter discovery"
        session.Close()
        resume.set()

        with pytest.raises(RuntimeError, match="closed"):
            handle.result(2)

    assert not memory.started and memory.closed == 1, "Closed transport received a late subscription"
