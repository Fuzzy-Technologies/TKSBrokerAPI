"""Reconcile synthetic stream values without a provider, account read or order."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from enum import Enum
from threading import Lock

import pytest

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentRef,
    NativeIdentifier,
    SessionConfig,
)
from tksbrokerapi.connectors.streams import (
    SUBSCRIBE,
    Channel,
    Listen,
    OpenStreams,
    StreamClosed,
    Topic,
)
from tksbrokerapi.stream_snapshots import (
    InventoryBalance,
    ObservationKind,
    ReconciledSnapshot,
    SnapshotReconciler,
    SnapshotStatus,
    SnapshotSubscription,
    StaleReason,
    StreamObservation,
)

ACCOUNT = AccountRef("memory", Environment.SANDBOX, "one")
OTHER = AccountRef("memory", Environment.SANDBOX, "two")
INSTRUMENT = NativeIdentifier("instrument_uid", "A")
BOOK = Topic(ACCOUNT, Channel.ORDER_BOOK, INSTRUMENT, depth=10)
OTHER_BOOK = Topic(OTHER, Channel.ORDER_BOOK, INSTRUMENT, depth=10)
START = datetime(2026, 1, 1, tzinfo=UTC)


def Event(
    sequence: int | None, value, *, kind: ObservationKind = ObservationKind.DELTA,
    topic: Topic = BOOK, session: str = "session-a", offset: int | None = None,
    consistent: bool = True,
) -> StreamObservation:
    """Build one UTC observation whose source and receipt clocks agree."""

    elapsed = sequence if offset is None else offset
    observed = START + timedelta(seconds=elapsed or 0)

    return StreamObservation(session, topic, kind, value, observed, sequence, observed, consistent)


def test_ApplyDuplicateGapAndFreshBaseline() -> None:
    """Apply 11 once, withhold 13 after a gap, then restore from a full snapshot."""

    calls = []

    def Apply(value: tuple[int, ...], delta: int) -> tuple[int, ...]:
        """Record actual delta application separately from duplicate delivery."""

        calls.append(delta)

        return (*value, delta)

    reconciler = SnapshotReconciler("session-a", BOOK, Apply)
    baseline = reconciler.Observe(Event(10, (10,), kind=ObservationKind.BASELINE))
    accepted = Event(11, 11)
    applied = reconciler.Observe(accepted)
    duplicate = reconciler.Observe(StreamObservation(
        accepted.session_id, accepted.topic, accepted.kind, accepted.value,
        START + timedelta(seconds=12), accepted.sequence, accepted.source_at,
    ))
    gap = reconciler.Observe(Event(13, 13))
    withheld = reconciler.Observe(Event(12, 12, offset=14))

    assert baseline.Usable and applied.value == (10, 11) and calls == [11]
    assert duplicate is applied, "A duplicate changed snapshot metadata"
    assert gap.status is SnapshotStatus.STALE and gap.reason is StaleReason.SEQUENCE_GAP
    assert gap.value == (10, 11) and gap.sequence == 11, "A disputed delta replaced trusted data"
    assert withheld is gap, "A delta restored continuity without a baseline"

    restored = reconciler.Observe(Event(13, (10, 11, 13), kind=ObservationKind.BASELINE, offset=15))
    assert restored.Usable and restored.value == (10, 11, 13) and restored.reason is None


def test_InconsistentBookStaysVisibleButStaleUntilSnapshot() -> None:
    """A healthy connection cannot make an inconsistent depth usable."""

    book = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    good = book.Observe(Event(20, b"good", kind=ObservationKind.BASELINE))
    stale = book.Observe(Event(21, b"inconsistent", consistent=False))
    heartbeat = book.Snapshot()
    withheld = book.Observe(Event(22, b"delta-after-inconsistency"))
    restored = book.Observe(Event(22, b"", kind=ObservationKind.BASELINE))

    assert good.value == b"good" and good.Usable
    assert stale.value == b"good" and not stale.Usable and stale.reason is StaleReason.INCONSISTENT
    assert heartbeat is stale, "Connection health refreshed market evidence"
    assert withheld is stale, "A delta restored continuity after inconsistent evidence"
    assert restored.Usable and restored.value == b"", "An explicitly empty book was treated as missing"


def test_OverflowInvalidatesOnlyItsTopic() -> None:
    """Map a bounded-queue loss automatically without poisoning another feed."""

    deeper = Topic(ACCOUNT, Channel.ORDER_BOOK, INSTRUMENT, depth=20)
    left = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    right = SnapshotReconciler("session-a", deeper, lambda _, delta: delta)
    left.Observe(Event(1, b"left", kind=ObservationKind.BASELINE))
    right.Observe(Event(1, b"right", kind=ObservationKind.BASELINE, topic=deeper))
    started = []

    def Start(feed):
        """Accept one synthetic upstream and retain its producer callback."""

        started.append(feed)
        feed.Accept()

        return lambda: None

    with OpenStreams(
        SessionConfig(ACCOUNT, "memory://fixture"), supports=lambda _: True,
        start=Start, close=lambda: None,
    ) as session:
        listener = session.Invoke(SUBSCRIBE, Listen(BOOK, capacity=2))
        snapshots = SnapshotSubscription(listener, left, lambda: START + timedelta(seconds=2))

        for value in (b"one", b"two", b"three"):
            started[0].Publish(value)

        with pytest.raises(StreamClosed, match="overflow"):
            snapshots.Read(0)

    stale = left.Snapshot()
    withheld = left.Observe(Event(2, b"withheld", offset=3))

    assert stale.status is SnapshotStatus.STALE and stale.reason is StaleReason.OVERFLOW
    assert stale.value == b"left" and right.Snapshot().Usable and right.Snapshot().value == b"right"
    assert withheld is stale, "A delta restored continuity after queue loss"

    restored = left.Observe(Event(3, b"fresh", kind=ObservationKind.BASELINE, offset=4))
    assert restored.Usable and restored.value == b"fresh"


def test_OverflowIsReportedOnceAcrossConcurrentReaders() -> None:
    """Keep repeated terminal reads from rewriting the stale decision or clock."""

    reconciler = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    reconciler.Observe(Event(1, b"trusted", kind=ObservationKind.BASELINE))
    started = []
    clock_calls = 0
    guard = Lock()

    def Start(feed):
        """Capture one accepted synthetic feed."""

        started.append(feed)
        feed.Accept()

        return lambda: None

    def Clock() -> datetime:
        """Count actual invalidation decisions under concurrent terminal reads."""

        nonlocal clock_calls

        with guard:
            clock_calls += 1

        return START

    with OpenStreams(
        SessionConfig(ACCOUNT, "memory://fixture"), supports=lambda _: True,
        start=Start, close=lambda: None,
    ) as session:
        reader = SnapshotSubscription(
            session.Invoke(SUBSCRIBE, Listen(BOOK, capacity=1)), reconciler, Clock,
        )
        started[0].Publish(b"one")
        started[0].Publish(b"two")

        def ReadClosed(_: int) -> str:
            """Return the terminal reason instead of leaking it from a worker."""

            try:
                reader.Read(0)

            except StreamClosed as error:
                return str(error)

            raise AssertionError("overflowed subscription returned a frame")

        with ThreadPoolExecutor(max_workers=8) as pool:
            reasons = list(pool.map(ReadClosed, range(32)))

    stale = reconciler.Snapshot()
    assert reasons == ["overflow"] * 32 and clock_calls == 1
    assert stale.reason is StaleReason.OVERFLOW and stale.received_at == START + timedelta(seconds=1)


def test_NonOverflowClosureAndForeignBindingDoNotInvalidate() -> None:
    """Keep deliberate close distinct and reject a bridge across topic scopes."""

    deeper = Topic(ACCOUNT, Channel.ORDER_BOOK, INSTRUMENT, depth=20)
    current = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    foreign = SnapshotReconciler("session-a", deeper, lambda _, delta: delta)
    baseline = current.Observe(Event(1, b"trusted", kind=ObservationKind.BASELINE))
    started = []

    def Start(feed):
        """Accept one synthetic registration."""

        started.append(feed)
        feed.Accept()

        return lambda: None

    with OpenStreams(
        SessionConfig(ACCOUNT, "memory://fixture"), supports=lambda _: True,
        start=Start, close=lambda: None,
    ) as session:
        listener = session.Invoke(SUBSCRIBE, Listen(BOOK))

        with pytest.raises(ValueError, match="topics must match"):
            SnapshotSubscription(listener, foreign, lambda: START)

        with pytest.raises(TypeError, match="UTC clock"):
            SnapshotSubscription(listener, current, None)

        reader = SnapshotSubscription(listener, current, lambda: START + timedelta(seconds=2))
        assert reader.Topic == BOOK and reader.Active and reader.Failure is None
        started[0].Publish(b"frame")
        assert reader.Read(0) == b"frame" and current.Snapshot() is baseline
        reader.Close()
        assert not reader.Active and reader.Failure == "closed"

        with pytest.raises(StreamClosed, match="closed"):
            reader.Read(0)

    assert current.Snapshot() is baseline and baseline.Usable


@pytest.mark.parametrize("clock", [
    lambda: datetime(2026, 1, 1),
    lambda: (_ for _ in ()).throw(RuntimeError("clock failed")),
])
def test_InvalidOverflowClockCannotPreserveCurrentSnapshot(clock) -> None:
    """Keep the original terminal reason and fail stale using trusted receipt time."""

    reconciler = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    baseline = reconciler.Observe(Event(1, b"trusted", kind=ObservationKind.BASELINE))
    started = []

    def Start(feed):
        """Accept one synthetic registration."""

        started.append(feed)
        feed.Accept()

        return lambda: None

    with OpenStreams(
        SessionConfig(ACCOUNT, "memory://fixture"), supports=lambda _: True,
        start=Start, close=lambda: None,
    ) as session:
        reader = SnapshotSubscription(
            session.Invoke(SUBSCRIBE, Listen(BOOK, capacity=1)), reconciler, clock,
        )
        started[0].Publish(b"one")
        started[0].Publish(b"two")

        with pytest.raises(StreamClosed, match="overflow"):
            reader.Read(0)

    stale = reconciler.Snapshot()
    assert baseline.Usable and not stale.Usable
    assert stale.reason is StaleReason.OVERFLOW and stale.received_at == baseline.received_at
    assert stale.value == b"trusted", "Clock failure discarded the last trusted value"


def test_InvalidOverflowClockKeepsMissingSnapshotUnusable() -> None:
    """A clock failure cannot turn missing evidence into current data or mask overflow."""

    reconciler = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    missing = reconciler.Snapshot()
    started = []

    def Start(feed):
        """Accept one synthetic registration."""

        started.append(feed)
        feed.Accept()

        return lambda: None

    with OpenStreams(
        SessionConfig(ACCOUNT, "memory://fixture"), supports=lambda _: True,
        start=Start, close=lambda: None,
    ) as session:
        reader = SnapshotSubscription(
            session.Invoke(SUBSCRIBE, Listen(BOOK, capacity=1)), reconciler,
            lambda: (_ for _ in ()).throw(RuntimeError("clock failed")),
        )
        started[0].Publish(b"one")
        started[0].Publish(b"two")

        with pytest.raises(StreamClosed, match="overflow"):
            reader.Read(0)

        with pytest.raises(StreamClosed, match="overflow"):
            reader.Read(0)

    assert reconciler.Snapshot() is missing and not missing.Usable
    assert missing.reason is StaleReason.MISSING_BASELINE and missing.received_at is None


def test_InventoryAvailabilityRequiresOneRevision() -> None:
    """Preserve exact availability and withhold mixed or missing evidence."""

    instrument = InstrumentRef("memory", INSTRUMENT)
    five = InventoryBalance(ACCOUNT, instrument, Decimal(5), Decimal(2), "a", "a")
    three = InventoryBalance(ACCOUNT, instrument, Decimal(3), Decimal(2), "b", "b")
    mixed = InventoryBalance(ACCOUNT, instrument, Decimal(3), Decimal(2), "b", "a")
    zero = InventoryBalance(ACCOUNT, instrument, Decimal(2), Decimal(2), "c", "c")

    assert five.Available == Decimal(3) and three.Available == Decimal(1)
    assert mixed.Available is None and zero.Available == Decimal(0)


def test_RetiredAndForeignSessionEventsChangeNothing() -> None:
    """Ignore a late account event after retirement and keep another account independent."""

    old = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    other = SnapshotReconciler("session-b", OTHER_BOOK, lambda _, delta: delta)
    old.Observe(Event(1, Decimal(5), kind=ObservationKind.BASELINE))
    other.Observe(Event(
        1, Decimal(8), kind=ObservationKind.BASELINE, topic=OTHER_BOOK, session="session-b",
    ))
    retired = old.Retire("session-a", START + timedelta(seconds=2))
    late = old.Observe(Event(2, Decimal(3), offset=3))
    foreign = other.Observe(Event(2, Decimal(4), topic=OTHER_BOOK, session="session-a", offset=3))

    assert late is retired and retired.value == Decimal(5) and retired.reason is StaleReason.SESSION_RETIRED
    assert foreign.value == Decimal(8) and foreign.Usable, "A retired account changed the active account"


def test_ConcurrentDuplicatesApplyOnce() -> None:
    """Serialize equal sequence updates without double-applying one delta."""

    calls = 0
    guard = Lock()

    def Apply(value: int, delta: int) -> int:
        """Count applications under a separate oracle lock."""

        nonlocal calls

        with guard:
            calls += 1

        return value + delta

    reconciler = SnapshotReconciler("session-a", BOOK, Apply)
    reconciler.Observe(Event(10, 10, kind=ObservationKind.BASELINE))
    duplicate = Event(11, 1)

    with ThreadPoolExecutor(max_workers=16) as pool:
        results = list(pool.map(reconciler.Observe, (duplicate,) * 64))

    assert calls == 1 and reconciler.Snapshot().value == 11
    assert all(result.status is SnapshotStatus.CURRENT for result in results)


@pytest.mark.parametrize("event", [
    lambda: StreamObservation("", BOOK, ObservationKind.BASELINE, 1, START),
    lambda: StreamObservation("session-a", BOOK, ObservationKind.DELTA, 1, START),
    lambda: StreamObservation("session-a", BOOK, ObservationKind.BASELINE, None, START),
    lambda: StreamObservation("session-a", BOOK, ObservationKind.BASELINE, 1, START, True),
    lambda: StreamObservation(
        "session-a", BOOK, ObservationKind.BASELINE, 1, datetime(2026, 1, 1), 1,
    ),
    lambda: StreamObservation(
        "session-a", BOOK, ObservationKind.BASELINE, 1, START, 1, START + timedelta(seconds=1),
    ),
])
def test_InvalidObservationsFailBeforeStateChange(event) -> None:
    """Reject missing scope, sequence, value and UTC evidence."""

    with pytest.raises((TypeError, ValueError)):
        event()


@pytest.mark.parametrize("value", [[], {}, {1}, bytearray(b"mutable"), (1, [2]), object()])
def test_RejectKnownMutablePayloads(value) -> None:
    """Reject mutable built-ins and unknown wrappers before retaining them."""

    with pytest.raises(TypeError, match="recursively immutable"):
        Event(1, value, kind=ObservationKind.BASELINE)


def test_RejectFrozenWrapperContainingMutableState() -> None:
    """A frozen shell cannot hide a list that would mutate a published snapshot."""

    @dataclass(frozen=True)
    class Unsafe:
        values: list[int]

    @dataclass(frozen=True)
    class Safe:
        values: tuple[int, ...]

    class NumericSide(Enum):
        BUY = 1

    @dataclass(frozen=True)
    class SafeEnum:
        side: NumericSide

    values = [1]

    with pytest.raises(TypeError, match="recursively immutable"):
        Event(1, Unsafe(values), kind=ObservationKind.BASELINE)

    reconciler = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    snapshot = reconciler.Observe(Event(1, Safe((1,)), kind=ObservationKind.BASELINE))
    domain = reconciler.Observe(Event(2, ACCOUNT, kind=ObservationKind.BASELINE))
    enum_leaf = reconciler.Observe(Event(3, SafeEnum(NumericSide.BUY), kind=ObservationKind.BASELINE))
    values.append(2)
    assert snapshot.value == Safe((1,)), "External mutation changed accepted evidence"
    assert domain.value is ACCOUNT and enum_leaf.value == SafeEnum(NumericSide.BUY)


def test_ConflictAndUnsequencedDeltaFailClosed() -> None:
    """Retain the baseline when an application fails or continuity is unavailable."""

    broken = SnapshotReconciler("session-a", BOOK, lambda *_: (_ for _ in ()).throw(ValueError("bad delta")))
    broken.Observe(Event(1, 1, kind=ObservationKind.BASELINE))
    conflict = broken.Observe(Event(2, 1))
    repeated = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    repeated.Observe(Event(1, b"first", kind=ObservationKind.BASELINE))
    contradictory = repeated.Observe(Event(1, b"different", kind=ObservationKind.BASELINE, offset=2))
    mutable = SnapshotReconciler("session-a", BOOK, lambda *_: ["mutable"])
    mutable.Observe(Event(1, b"trusted", kind=ObservationKind.BASELINE))
    mutable_result = mutable.Observe(Event(2, b"delta"))
    unsequenced = SnapshotReconciler("session-a", BOOK, lambda value, delta: value + delta)
    unsequenced.Observe(Event(None, 1, kind=ObservationKind.BASELINE))
    stale = unsequenced.Observe(Event(1, 1))

    assert conflict.value == 1 and conflict.reason is StaleReason.CONFLICT
    assert contradictory.value == b"first" and contradictory.reason is StaleReason.CONFLICT
    assert mutable_result.value == b"trusted" and mutable_result.reason is StaleReason.CONFLICT
    assert stale.value == 1 and stale.reason is StaleReason.UNSEQUENCED_DELTA


def test_ReducerLookupFailureRetainsTrustedValueAsStale() -> None:
    """A missing reducer key cannot escape while the old value remains current."""

    reconciler = SnapshotReconciler(
        "session-a", BOOK, lambda value, delta: {"known": value + delta}["missing"],
    )
    current = reconciler.Observe(Event(10, 10, kind=ObservationKind.BASELINE))
    stale = reconciler.Observe(Event(11, 1))

    assert current.Usable and current.value == 10
    assert not stale.Usable and stale.value == 10
    assert stale.sequence == 10 and stale.reason is StaleReason.CONFLICT


def test_ConflictingAndInconsistentSameSequenceDeltasFailStale() -> None:
    """Treat only an identical event fingerprint as a benign duplicate."""

    conflict = SnapshotReconciler("session-a", BOOK, lambda value, delta: value + delta)
    conflict.Observe(Event(10, 10, kind=ObservationKind.BASELINE))
    conflict.Observe(Event(11, 1))
    disputed = conflict.Observe(Event(11, 2))
    assert disputed.value == 11 and disputed.reason is StaleReason.CONFLICT

    inconsistent = SnapshotReconciler("session-a", BOOK, lambda value, delta: value + delta)
    inconsistent.Observe(Event(10, 10, kind=ObservationKind.BASELINE))
    inconsistent.Observe(Event(11, 1))
    stale = inconsistent.Observe(Event(11, 1, consistent=False))
    withheld = inconsistent.Observe(Event(12, 1))
    assert stale.value == 11 and stale.reason is StaleReason.INCONSISTENT
    assert withheld is stale, "A delta restored an inconsistent duplicate"


def test_OutOfOrderBaselinesAndDeltasCannotReplaceEvidence() -> None:
    """Reject older sequence, receipt and source clocks without applying a value."""

    old_sequence = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    current = old_sequence.Observe(Event(10, b"current", kind=ObservationKind.BASELINE))
    assert old_sequence.Observe(Event(9, b"old", kind=ObservationKind.BASELINE, offset=20)) is current
    no_sequence = old_sequence.Observe(Event(None, b"unknown", kind=ObservationKind.BASELINE, offset=21))
    assert no_sequence.reason is StaleReason.UNSEQUENCED_DELTA and no_sequence.value == b"current"

    old_receipt = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    old_receipt.Observe(Event(10, b"current", kind=ObservationKind.BASELINE))
    receipt = old_receipt.Observe(Event(11, b"new", kind=ObservationKind.BASELINE, offset=9))
    assert receipt.reason is StaleReason.OUT_OF_ORDER and receipt.value == b"current"

    old_source = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    old_source.Observe(Event(10, b"current", kind=ObservationKind.BASELINE))
    event = StreamObservation(
        "session-a", BOOK, ObservationKind.DELTA, b"new", START + timedelta(seconds=11), 11,
        START + timedelta(seconds=9),
    )
    source = old_source.Observe(event)
    assert source.reason is StaleReason.OUT_OF_ORDER and source.value == b"current"


def test_InvalidationAndRetirementRemainScopedAndMonotonic() -> None:
    """Reject forged reasons and ignore foreign or older lifecycle events."""

    reconciler = SnapshotReconciler("session-a", BOOK, lambda _, delta: delta)
    current = reconciler.Observe(Event(10, b"current", kind=ObservationKind.BASELINE))
    assert reconciler.Invalidate(
        "foreign", BOOK, StaleReason.OVERFLOW, START + timedelta(seconds=11),
    ) is current
    assert reconciler.Invalidate(
        "session-a", BOOK, StaleReason.OVERFLOW, START + timedelta(seconds=9),
    ) is current

    with pytest.raises(ValueError, match="continuity reason"):
        reconciler.Invalidate("session-a", BOOK, StaleReason.SESSION_RETIRED, START + timedelta(seconds=11))

    assert reconciler.Retire("foreign", START + timedelta(seconds=11)) is current
    retired = reconciler.Retire("session-a", START + timedelta(seconds=9))
    assert retired.received_at == current.received_at and retired.reason is StaleReason.SESSION_RETIRED
    assert reconciler.Retire("session-a", START + timedelta(seconds=12)) is retired


@pytest.mark.parametrize("build", [
    lambda: SnapshotReconciler("", BOOK, lambda value, _: value),
    lambda: SnapshotReconciler("session-a", BOOK, None),
    lambda: ReconciledSnapshot("", BOOK, SnapshotStatus.MISSING, None, None, None, None,
                               StaleReason.MISSING_BASELINE),
    lambda: ReconciledSnapshot("session-a", BOOK, "current", 1, 1, START, START, None),
    lambda: ReconciledSnapshot("session-a", BOOK, SnapshotStatus.CURRENT, None, 1, START, START, None),
    lambda: ReconciledSnapshot("session-a", BOOK, SnapshotStatus.CURRENT, 1, 1, START, None, None),
    lambda: ReconciledSnapshot("session-a", BOOK, SnapshotStatus.MISSING, 1, None, None, None,
                               StaleReason.MISSING_BASELINE),
    lambda: ReconciledSnapshot("session-a", BOOK, SnapshotStatus.STALE, 1, 1, START, START, None),
    lambda: ReconciledSnapshot("session-a", BOOK, SnapshotStatus.STALE, 1, 1, START, None,
                               StaleReason.CONFLICT),
])
def test_RejectInvalidReconcilerAndSnapshotContracts(build) -> None:
    """Keep public constructors from fabricating actionable state."""

    with pytest.raises((TypeError, ValueError)):
        build()


@pytest.mark.parametrize("build", [
    lambda: InventoryBalance(ACCOUNT, InstrumentRef("other", INSTRUMENT), Decimal(1), Decimal(0), "a", "a"),
    lambda: InventoryBalance(ACCOUNT, InstrumentRef("memory", INSTRUMENT), Decimal(-1), Decimal(0), "a", "a"),
    lambda: InventoryBalance(ACCOUNT, InstrumentRef("memory", INSTRUMENT), Decimal(1), Decimal(0), "", "a"),
])
def test_RejectInvalidInventoryContracts(build) -> None:
    """Reject foreign identities, negative units and empty revisions."""

    with pytest.raises((TypeError, ValueError)):
        build()
