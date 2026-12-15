"""Reconcile scoped stream observations into immutable, fail-closed snapshots.

This module owns no transport or recovery loop.  A caller supplies normalized
immutable values from one subscription and explicitly reports overflow or
retirement.  Sequence gaps and inconsistent evidence retain the last trusted
value as stale until a complete baseline restores continuity.
"""

from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import date, datetime, timedelta
from decimal import (
    Context,
    Decimal,
    DecimalException,
    Inexact,
    InvalidOperation,
    Overflow,
)
from enum import Enum, StrEnum
from threading import RLock
from typing import cast

from tksbrokerapi.connectors.contract import AccountRef, InstrumentRef
from tksbrokerapi.connectors.streams import StreamClosed, Subscription, Topic


class ObservationKind(StrEnum):
    """Distinguish a complete baseline from one ordered delta."""

    BASELINE = "baseline"
    DELTA = "delta"


class SnapshotStatus(StrEnum):
    """Whether consumers can use the current value."""

    MISSING = "missing"
    CURRENT = "current"
    STALE = "stale"


class StaleReason(StrEnum):
    """Why continuity cannot currently be proven."""

    MISSING_BASELINE = "missing_baseline"
    SEQUENCE_GAP = "sequence_gap"
    UNSEQUENCED_DELTA = "unsequenced_delta"
    INCONSISTENT = "inconsistent"
    OVERFLOW = "overflow"
    CONFLICT = "conflicting_update"
    OUT_OF_ORDER = "out_of_order"
    SESSION_RETIRED = "session_retired"


def _Utc(value: datetime, field: str) -> datetime:
    """Require an aware UTC instant without silently converting a local clock."""

    if not isinstance(value, datetime) or value.utcoffset() != timedelta(0):
        raise ValueError(f"{field} must be a UTC datetime")

    return value


def _CheckImmutable(value: object) -> None:
    """Accept only recursively inspectable immutable normalized values."""

    if value is None or isinstance(value, (str, bytes, int, Decimal, date, timedelta)):
        return

    if isinstance(value, Enum):
        _CheckImmutable(value.value)

        return

    if isinstance(value, (tuple, frozenset)):
        for item in value:
            _CheckImmutable(item)

        return

    if is_dataclass(value):
        parameters = getattr(type(value), "__dataclass_params__", None)

        if parameters is not None and parameters.frozen:
            for field in fields(value):
                _CheckImmutable(getattr(value, field.name))

            return

    raise TypeError("stream values require explicit recursively immutable types")


@dataclass(frozen=True, slots=True)
class StreamObservation[Value]:
    """One normalized value from an exact session and topic."""

    session_id: str
    topic: Topic
    kind: ObservationKind
    value: Value
    received_at: datetime
    sequence: int | None = None
    source_at: datetime | None = None
    consistent: bool = True

    def __post_init__(self) -> None:
        """Keep missing identity, mutable time bases and ambiguous deltas out."""

        if not isinstance(self.session_id, str) or not self.session_id.strip():
            raise ValueError("a stream observation requires a session ID")

        if not isinstance(self.topic, Topic) or not isinstance(self.kind, ObservationKind):
            raise TypeError("a stream observation requires a topic and kind")

        if self.value is None:
            raise ValueError("a stream observation requires an explicit value")

        _CheckImmutable(self.value)

        _Utc(self.received_at, "receipt time")

        if self.source_at is not None:
            _Utc(self.source_at, "source time")

            if self.source_at > self.received_at:
                raise ValueError("source time cannot be later than receipt time")

        if self.sequence is not None and (type(self.sequence) is not int or self.sequence < 0):
            raise ValueError("a sequence must be a nonnegative integer")

        if self.kind is ObservationKind.DELTA and self.sequence is None:
            raise ValueError("a delta requires a sequence")

        if type(self.consistent) is not bool:
            raise TypeError("consistency evidence must be boolean")


@dataclass(frozen=True, slots=True)
class ReconciledSnapshot[Value]:
    """The last trusted value and the continuity decision visible to consumers."""

    session_id: str
    topic: Topic
    status: SnapshotStatus
    value: Value | None
    sequence: int | None
    source_at: datetime | None
    received_at: datetime | None
    reason: StaleReason | None

    def __post_init__(self) -> None:
        """Keep status, value and continuity evidence internally coherent."""

        if not isinstance(self.session_id, str) or not self.session_id.strip() or not isinstance(self.topic, Topic):
            raise ValueError("a reconciled snapshot requires a session and topic")

        if not isinstance(self.status, SnapshotStatus):
            raise TypeError("a reconciled snapshot requires a status")

        if self.sequence is not None and (type(self.sequence) is not int or self.sequence < 0):
            raise ValueError("a snapshot sequence must be a nonnegative integer")

        if self.source_at is not None:
            _Utc(self.source_at, "snapshot source time")

        if self.received_at is not None:
            _Utc(self.received_at, "snapshot receipt time")

        if self.value is not None:
            _CheckImmutable(self.value)

        if self.status is SnapshotStatus.CURRENT:
            if self.value is None or self.received_at is None or self.reason is not None:
                raise ValueError("a current snapshot requires a value without a stale reason")

        elif self.status is SnapshotStatus.MISSING:
            if self.value is not None or self.reason is not StaleReason.MISSING_BASELINE:
                raise ValueError("a missing snapshot cannot contain a value")

        elif self.received_at is None or not isinstance(self.reason, StaleReason):
            raise ValueError("a stale snapshot requires a reason")

    @property
    def Usable(self) -> bool:
        """Permit consumers to act only on a current, confirmed value."""

        return self.status is SnapshotStatus.CURRENT


class SnapshotReconciler[Value, Delta]:
    """Apply one topic's ordered observations under a session-local lock."""

    def __init__(
        self, session_id: str, topic: Topic, apply_delta: Callable[[Value, Delta], Value],
    ) -> None:
        """Start without a baseline and bind all future evidence to one scope."""

        if not isinstance(session_id, str) or not session_id.strip() or not isinstance(topic, Topic):
            raise ValueError("snapshot reconciliation requires a session and topic")

        if not callable(apply_delta):
            raise TypeError("snapshot reconciliation requires a delta function")

        self._apply = apply_delta
        self._lock = RLock()
        self._last_event: StreamObservation[Value | Delta] | None = None
        self._retired = False
        self._snapshot: ReconciledSnapshot[Value] = ReconciledSnapshot(
            session_id, topic, SnapshotStatus.MISSING, None, None, None, None, StaleReason.MISSING_BASELINE,
        )

    def Snapshot(self) -> ReconciledSnapshot[Value]:
        """Return the immutable current decision without exposing mutable engine state."""

        with self._lock:
            return self._snapshot

    def _Stale(self, reason: StaleReason, received_at: datetime) -> ReconciledSnapshot[Value]:
        """Retain the last trustworthy value while withholding it from use."""

        self._snapshot = replace(
            self._snapshot, status=SnapshotStatus.STALE, received_at=received_at, reason=reason,
        )

        return self._snapshot

    @staticmethod
    def _SameEvent(left: StreamObservation[object], right: StreamObservation[object]) -> bool:
        """Compare source identity without treating a later receipt as new evidence."""

        return (
            left.kind is right.kind and left.sequence == right.sequence
            and left.source_at == right.source_at and left.consistent == right.consistent
            and left.value == right.value
        )

    def Observe(self, event: StreamObservation[Value | Delta]) -> ReconciledSnapshot[Value]:
        """Apply a complete baseline or the next exact delta; withhold every gap."""

        if not isinstance(event, StreamObservation):
            raise TypeError("expected a stream observation")

        with self._lock:
            current = self._snapshot

            if self._retired or event.session_id != current.session_id or event.topic != current.topic:
                return current

            if event.kind is ObservationKind.BASELINE:
                baseline = cast("Value", event.value)

                if current.sequence is not None and event.sequence is not None and event.sequence < current.sequence:
                    return current

                if (
                    current.status is SnapshotStatus.CURRENT and event.sequence == current.sequence
                    and self._last_event is not None
                ):
                    if not event.consistent:
                        return self._Stale(StaleReason.INCONSISTENT, event.received_at)

                    if self._SameEvent(event, self._last_event):
                        return current

                    return self._Stale(StaleReason.CONFLICT, event.received_at)

                if (
                    current.sequence is not None and event.sequence == current.sequence
                    and current.value is not None and baseline != current.value
                ):
                    return self._Stale(StaleReason.CONFLICT, event.received_at)

                if current.sequence is not None and event.sequence is None:
                    return self._Stale(StaleReason.UNSEQUENCED_DELTA, event.received_at)

                if current.received_at is not None and event.received_at < current.received_at:
                    return self._Stale(StaleReason.OUT_OF_ORDER, current.received_at)

                if (
                    current.source_at is not None and event.source_at is not None
                    and event.source_at < current.source_at
                ):
                    return self._Stale(StaleReason.OUT_OF_ORDER, event.received_at)

                if not event.consistent:
                    return self._Stale(StaleReason.INCONSISTENT, event.received_at)

                self._snapshot = ReconciledSnapshot(
                    current.session_id, current.topic, SnapshotStatus.CURRENT, baseline,
                    event.sequence, event.source_at, event.received_at, None,
                )
                self._last_event = event

                return self._snapshot

            if current.status is not SnapshotStatus.CURRENT:
                return current

            assert event.sequence is not None

            if current.sequence is None:
                return self._Stale(StaleReason.UNSEQUENCED_DELTA, event.received_at)

            if event.sequence < current.sequence:
                return current

            if event.sequence == current.sequence:
                if not event.consistent:
                    return self._Stale(StaleReason.INCONSISTENT, event.received_at)

                if self._last_event is not None and self._SameEvent(event, self._last_event):
                    return current

                return self._Stale(StaleReason.CONFLICT, event.received_at)

            if event.sequence != current.sequence + 1:
                return self._Stale(StaleReason.SEQUENCE_GAP, event.received_at)

            if current.received_at is not None and event.received_at < current.received_at:
                return self._Stale(StaleReason.OUT_OF_ORDER, current.received_at)

            if current.source_at is not None and event.source_at is not None and event.source_at < current.source_at:
                return self._Stale(StaleReason.OUT_OF_ORDER, event.received_at)

            if not event.consistent:
                return self._Stale(StaleReason.INCONSISTENT, event.received_at)

            try:
                assert current.value is not None
                value = self._apply(current.value, cast("Delta", event.value))

                if value is None:
                    raise ValueError("a delta produced no value")

                _CheckImmutable(value)

            except (ArithmeticError, LookupError, TypeError, ValueError):
                return self._Stale(StaleReason.CONFLICT, event.received_at)

            self._snapshot = ReconciledSnapshot(
                current.session_id, current.topic, SnapshotStatus.CURRENT, value,
                event.sequence, event.source_at, event.received_at, None,
            )
            self._last_event = event

            return self._snapshot

    def Invalidate(
        self, session_id: str, topic: Topic, reason: StaleReason, received_at: datetime,
    ) -> ReconciledSnapshot[Value]:
        """Apply an explicit overflow or source invalidation only to its exact scope."""

        _Utc(received_at, "invalidation time")

        if reason not in (StaleReason.OVERFLOW, StaleReason.INCONSISTENT, StaleReason.CONFLICT):
            raise ValueError("expected a terminal continuity reason")

        with self._lock:
            current = self._snapshot

            if self._retired or session_id != current.session_id or topic != current.topic:
                return current

            if current.received_at is not None and received_at < current.received_at:
                return current

            return self._Stale(reason, received_at)

    def Retire(self, session_id: str, received_at: datetime) -> ReconciledSnapshot[Value]:
        """Retire the bound session once and ignore every late callback afterwards."""

        _Utc(received_at, "retirement time")

        with self._lock:
            current = self._snapshot

            if self._retired or session_id != current.session_id:
                return current

            self._retired = True

            if current.received_at is not None and received_at < current.received_at:
                received_at = current.received_at

            return self._Stale(StaleReason.SESSION_RETIRED, received_at)


class SnapshotSubscription[Value, Delta]:
    """Read one bounded subscription and fail its exact snapshot on overflow."""

    def __init__(
        self,
        subscription: Subscription,
        reconciler: SnapshotReconciler[Value, Delta],
        clock: Callable[[], datetime],
    ) -> None:
        """Bind transport loss to one already-scoped reconciler without decoding frames."""

        if not isinstance(subscription, Subscription) or not isinstance(reconciler, SnapshotReconciler):
            raise TypeError("snapshot subscription requires a subscription and reconciler")

        if subscription.Topic != reconciler.Snapshot().topic:
            raise ValueError("subscription and snapshot topics must match exactly")

        if not callable(clock):
            raise TypeError("snapshot subscription requires a UTC clock")

        self._subscription = subscription
        self._reconciler = reconciler
        self._clock = clock
        self._lock = RLock()
        self._overflow_reported = False

    @property
    def Topic(self) -> Topic:
        """Expose the exact transport and reconciliation scope."""

        return self._subscription.Topic

    @property
    def Active(self) -> bool:
        """Preserve the underlying acknowledgement and terminal decision."""

        return self._subscription.Active

    @property
    def Failure(self) -> str | None:
        """Expose the underlying terminal reason without translating it."""

        return self._subscription.Failure

    def _InvalidateOverflow(self) -> None:
        """Map one observed queue loss to one topic-local stale decision."""

        if self._subscription.Failure != "overflow":
            return

        with self._lock:
            if self._overflow_reported:
                return

            current = self._reconciler.Snapshot()
            termination_time: datetime | None

            try:
                termination_time = _Utc(self._clock(), "stream termination time")

            except Exception:  # noqa: BLE001 - a diagnostic clock cannot mask authoritative loss
                # The transport loss is authoritative even when an injected
                # diagnostic clock fails.  Preserve the last confirmed UTC
                # receipt; a reconciler without a baseline is already unusable.
                termination_time = current.received_at

            if termination_time is None:
                self._overflow_reported = True

                return

            if current.received_at is not None and termination_time < current.received_at:
                termination_time = current.received_at

            self._reconciler.Invalidate(
                current.session_id, self._subscription.Topic, StaleReason.OVERFLOW, termination_time,
            )
            self._overflow_reported = True

    def Read(self, timeout: float | None = None) -> bytes:
        """Read one frame, invalidating this topic before an overflow escapes."""

        try:
            return self._subscription.Read(timeout)

        except StreamClosed:
            self._InvalidateOverflow()
            raise

    def Close(self) -> None:
        """Close only this reader; an intentional close is not evidence loss."""

        self._subscription.Close()


@dataclass(frozen=True, slots=True)
class InventoryBalance:
    """Exact held and reserved units observed for one scoped instrument."""

    account: AccountRef
    instrument: InstrumentRef
    held: Decimal | None
    reserved: Decimal | None
    holding_revision: str | None
    reservation_revision: str | None

    def __post_init__(self) -> None:
        """Keep missing values distinct and reject invalid confirmed balances."""

        if not isinstance(self.account, AccountRef) or not isinstance(self.instrument, InstrumentRef):
            raise TypeError("inventory requires an account and instrument")

        if self.instrument.provider != self.account.provider:
            raise ValueError("inventory instrument belongs to another provider")

        for value in (self.held, self.reserved):
            if value is not None and (
                not isinstance(value, Decimal) or not value.is_finite() or value < 0
            ):
                raise ValueError("inventory units must be exact nonnegative decimals")

        for revision in (self.holding_revision, self.reservation_revision):
            if revision is not None and (
                not isinstance(revision, str) or not revision or revision != revision.strip()
            ):
                raise ValueError("inventory revisions must be present when supplied")

    @property
    def Available(self) -> Decimal | None:
        """Subtract only confirmed values from one revision, preserving zero exactly."""

        if (
            self.held is None or self.reserved is None
            or self.holding_revision is None or self.holding_revision != self.reservation_revision
            or self.reserved > self.held
        ):
            return None

        context = Context(prec=64, traps=[Inexact, InvalidOperation, Overflow])

        try:
            return context.subtract(self.held, self.reserved)

        except DecimalException:
            return None
