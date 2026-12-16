"""Reconcile scoped stream observations into immutable, fail-closed snapshots.

This module owns no transport or recovery loop.  A caller supplies normalized
immutable values from one subscription and explicitly reports overflow or
retirement.  Sequence gaps and inconsistent evidence retain the last trusted
value as stale until a complete baseline restores continuity.
"""

from collections.abc import Callable
from dataclasses import dataclass, fields, is_dataclass, replace
from datetime import UTC, date, datetime, timedelta, timezone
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
from zoneinfo import ZoneInfo

from tksbrokerapi.connectors.contract import (
    AccountRef,
    Environment,
    InstrumentKind,
    InstrumentRef,
    NativeIdentifier,
    PortfolioPosition,
    PortfolioSnapshot,
)
from tksbrokerapi.connectors.streams import Channel, StreamClosed, Subscription, Topic
from tksbrokerapi.depth import BookLevel, BookTerms, OrderBook
from tksbrokerapi.domain.money import Money, Quotation
from tksbrokerapi.domain.records import InstrumentTerms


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

    if type(value) is not datetime or value.tzinfo is not UTC:
        raise ValueError(f"{field} must be a UTC datetime")

    return value


def _OwnedAccount(value: object) -> None:
    """Reject subclasses whose uninspected state could escape immutable evidence checks."""

    if (
        type(value) is not AccountRef or type(value.provider) is not str
        or type(value.environment) is not Environment or type(value.account_id) is not str
    ):
        raise TypeError("expected an exact owned account reference")


def _OwnedIdentifier(value: object) -> None:
    """Require the exact immutable native identifier and scalar leaves."""

    if (
        type(value) is not NativeIdentifier or type(value.namespace) is not str
        or type(value.value) is not str
    ):
        raise TypeError("expected an exact owned native identifier")


def _OwnedInstrument(value: object) -> None:
    """Require an exact provider reference with exact immutable identifiers."""

    if type(value) is not InstrumentRef or type(value.provider) is not str or type(value.aliases) is not tuple:
        raise TypeError("expected an exact owned instrument reference")

    _OwnedIdentifier(value.primary)

    for alias in value.aliases:
        _OwnedIdentifier(alias)


def _OwnedQuotation(value: object) -> None:
    """Require exact quotation ownership down to its scalar leaves."""

    if type(value) is not Quotation or type(value.value) is not Decimal or type(value.unit) is not str:
        raise TypeError("expected an exact owned quotation")


def _OwnedMoney(value: object) -> None:
    """Require exact money ownership down to its scalar leaves."""

    if type(value) is not Money or type(value.amount) is not Decimal or type(value.currency) is not str:
        raise TypeError("expected exact owned money")


def _OwnedTopic(value: object) -> None:
    """Require exact topic ownership and repeat every selector invariant."""

    if type(value) is not Topic or type(value.channel) is not Channel:
        raise TypeError("expected an exact owned stream topic")

    _OwnedAccount(value.account)

    if value.instrument is not None:
        _OwnedIdentifier(value.instrument)

    if value.channel in (Channel.ORDER_BOOK, Channel.CANDLE):
        if value.instrument is None:
            raise ValueError("market streams require an instrument")

    elif value.instrument is not None:
        raise ValueError("account streams cannot select an instrument")

    if value.channel is Channel.ORDER_BOOK:
        if type(value.depth) is not int or value.depth <= 0:
            raise ValueError("expected a positive book depth")

    elif value.depth is not None:
        raise ValueError("only order books have a depth")

    if value.channel is Channel.CANDLE:
        if type(value.interval) is not timedelta or value.interval <= timedelta():
            raise ValueError("expected a positive candle interval")

    elif value.interval is not None:
        raise ValueError("only candles have an interval")


def _OwnedEnum(value: Enum) -> None:
    """Admit only project-owned enum members whose name/value map is intact."""

    allowed = (
        Environment, InstrumentKind, Channel, ObservationKind,
        SnapshotStatus, StaleReason, InventoryField,
    )
    enum_type = type(value)

    if enum_type not in allowed:
        raise TypeError("stream evidence requires a project-owned enum")

    if (
        enum_type.__members__.get(value.name) is not value
        or enum_type._value2member_map_.get(value.value) is not value
    ):
        raise TypeError("stream enum identity is inconsistent")

    state = value.__dict__
    expected = {"_value_", "_name_", "__objclass__", "_sort_order_"}

    if set(state) != expected or type(state["_name_"]) is not str:
        raise TypeError("stream enum contains caller-controlled state")

    if state["__objclass__"] is not enum_type or type(state["_sort_order_"]) is not int:
        raise TypeError("stream enum identity is inconsistent")


def _SessionId(value: object) -> None:
    """Require an exact, nonblank session identifier without equality hooks."""

    if type(value) is not str or not value.strip():
        raise ValueError("stream evidence requires a session ID")


def _OwnedTimezoneText(value: str, field: str) -> str:
    """Return a plain UTF-8 round trip or fail without leaking codec exceptions."""

    try:
        return value.encode("utf-8").decode("utf-8")

    except UnicodeError:
        raise ValueError(f"{field} must be valid UTF-8 text") from None


def _TimezoneMetadata(value: datetime) -> None:
    """Require standard timezone implementations with owned scalar metadata."""

    zone = value.tzinfo

    if type(zone) is timezone:
        offset = zone.utcoffset(None)
        name = zone.tzname(None)

        if type(offset) is not timedelta or (name is not None and type(name) is not str):
            raise TypeError("stream timezone metadata must use exact owned scalars")

        if name is not None:
            _OwnedTimezoneText(name, "stream timezone name")

        return

    if type(zone) is ZoneInfo:
        key = zone.key

        if type(key) is not str:
            raise TypeError("stream timezone metadata must use an exact owned key")

        _OwnedTimezoneText(key, "stream timezone key")

        return

    raise TypeError("stream datetimes require an immutable standard timezone")


def _CopyTimezone(value: datetime) -> timezone | ZoneInfo:
    """Recreate standard timezone metadata without retaining caller-owned strings."""

    _TimezoneMetadata(value)
    zone = value.tzinfo

    if type(zone) is ZoneInfo:
        key = zone.key
        assert type(key) is str
        owned_key = _OwnedTimezoneText(key, "stream timezone key")

        return ZoneInfo.no_cache(owned_key)

    assert type(zone) is timezone
    offset = zone.utcoffset(None)
    name = zone.tzname(None)
    assert type(offset) is timedelta
    canonical = timezone(offset)

    if name is None or name == canonical.tzname(None):
        return canonical

    assert type(name) is str
    owned_name = _OwnedTimezoneText(name, "stream timezone name")

    return timezone(offset, owned_name)


def _CheckImmutable(value: object, active: set[int] | None = None) -> None:
    """Accept only recursively inspectable immutable normalized values."""

    if active is None:
        active = set()

    if type(value) is datetime:
        _TimezoneMetadata(value)

        if value.utcoffset() is None:
            raise TypeError("stream datetimes require an explicit timezone offset")

        return

    if value is None or type(value) in (
        str, bytes, bool, int, Decimal, date, timedelta,
    ):
        return

    if isinstance(value, Enum):
        _OwnedEnum(value)
        _CheckImmutable(value.value, active)

        return

    if type(value) is tuple or type(value) is frozenset:
        for item in cast("tuple[object, ...] | frozenset[object]", value):
            _CheckImmutable(item, active)

        return

    if is_dataclass(value):
        owned_records = (
            AccountRef, NativeIdentifier, InstrumentRef, Money, Quotation,
            Topic, StreamObservation, ReconciledSnapshot,
            PortfolioPosition, PortfolioSnapshot, BookLevel, BookTerms,
            OrderBook, InstrumentTerms, InventoryBalance, InventorySnapshot,
            InventoryUpdate,
        )

        if type(value) not in owned_records:
            raise TypeError("stream evidence requires a project-owned frozen record")

        parameters = getattr(type(value), "__dataclass_params__", None)

        if parameters is not None and parameters.frozen:
            identity = id(value)

            if identity in active:
                raise TypeError("cyclic stream evidence is not supported")

            active.add(identity)

            try:
                for field in fields(value):
                    _CheckImmutable(getattr(value, field.name), active)

            finally:
                active.remove(identity)

            return

    raise TypeError("stream values require explicit recursively immutable types")


def _CloneImmutable(value: object, memo: dict[int, object], active: set[int]) -> object:
    """Clone supported containers and frozen dataclasses without invoking user hooks."""

    if type(value) is datetime:
        zone = _CopyTimezone(value)

        return datetime(
            value.year, value.month, value.day, value.hour, value.minute, value.second,
            value.microsecond, tzinfo=zone, fold=value.fold,
        )

    if is_dataclass(value) and not isinstance(value, type):
        identity = id(value)

        if identity in active:
            raise TypeError("cyclic stream evidence is not supported")

        if identity in memo:
            return memo[identity]

        active.add(identity)

        try:
            values = {
                field.name: _CloneImmutable(getattr(value, field.name), memo, active)
                for field in fields(value)
            }

        finally:
            active.remove(identity)

        clone = replace(value, **values)
        memo[identity] = clone

        return clone

    if type(value) is tuple:
        return tuple(_CloneImmutable(item, memo, active) for item in value)

    if type(value) is frozenset:
        return frozenset(_CloneImmutable(item, memo, active) for item in value)

    return value


def _DetachImmutable[Value](value: Value) -> Value:
    """Copy every frozen dataclass shell before retaining caller-owned evidence."""

    _CheckImmutable(value)
    detached = cast("Value", _CloneImmutable(value, {}, set()))
    _CheckImmutable(detached)

    return detached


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

        _SessionId(self.session_id)

        _OwnedTopic(self.topic)

        if type(self.kind) is not ObservationKind:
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

        object.__setattr__(self, "topic", _DetachImmutable(self.topic))
        object.__setattr__(self, "value", _DetachImmutable(self.value))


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

        _SessionId(self.session_id)

        _OwnedTopic(self.topic)

        if type(self.status) is not SnapshotStatus:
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

        elif self.received_at is None or type(self.reason) is not StaleReason:
            raise ValueError("a stale snapshot requires a reason")

        object.__setattr__(self, "topic", _DetachImmutable(self.topic))

        if self.value is not None:
            object.__setattr__(self, "value", _DetachImmutable(self.value))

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

        _SessionId(session_id)

        _OwnedTopic(topic)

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

        if type(event) is not StreamObservation:
            raise TypeError("expected a stream observation")

        event = _DetachImmutable(event)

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

        _SessionId(session_id)
        _OwnedTopic(topic)
        _Utc(received_at, "invalidation time")

        if type(reason) is not StaleReason or reason not in (
            StaleReason.OVERFLOW, StaleReason.INCONSISTENT, StaleReason.CONFLICT,
        ):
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

        _SessionId(session_id)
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

        if type(subscription) is not Subscription or type(reconciler) is not SnapshotReconciler:
            raise TypeError("snapshot subscription requires a subscription and reconciler")

        topic = subscription.Topic
        _OwnedTopic(topic)

        if topic != reconciler.Snapshot().topic:
            raise ValueError("subscription and snapshot topics must match exactly")

        if not callable(clock):
            raise TypeError("snapshot subscription requires a UTC clock")

        self._subscription = subscription
        self._reconciler = reconciler
        self._topic = _DetachImmutable(topic)
        self._clock = clock
        self._lock = RLock()
        self._overflow_reported = False

    @property
    def Topic(self) -> Topic:
        """Expose the exact transport and reconciliation scope."""

        return self._topic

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
                current.session_id, self._topic, StaleReason.OVERFLOW, termination_time,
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

        _OwnedAccount(self.account)
        _OwnedInstrument(self.instrument)

        if self.instrument.provider != self.account.provider:
            raise ValueError("inventory instrument belongs to another provider")

        for value in (self.held, self.reserved):
            if value is not None and (
                type(value) is not Decimal or not value.is_finite() or value < 0
            ):
                raise ValueError("inventory units must be exact nonnegative decimals")

        for revision in (self.holding_revision, self.reservation_revision):
            if revision is not None and (
                type(revision) is not str or not revision or revision != revision.strip()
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


class InventoryField(StrEnum):
    """Identify the independently reported half of an inventory balance."""

    HELD = "held"
    RESERVED = "reserved"


@dataclass(frozen=True, slots=True)
class InventorySnapshot:
    """One immutable account inventory, keyed by exact provider identities."""

    account: AccountRef
    balances: tuple[InventoryBalance, ...]

    def __post_init__(self) -> None:
        """Reject foreign, duplicate or mutable baseline rows."""

        _OwnedAccount(self.account)

        if type(self.balances) is not tuple:
            raise TypeError("inventory snapshots require an account and immutable balances")

        identities: set[InstrumentRef] = set()

        for balance in self.balances:
            if type(balance) is not InventoryBalance or balance.account != self.account:
                raise ValueError("inventory baseline crosses account boundaries")

            _OwnedInstrument(balance.instrument)

            if balance.instrument in identities:
                raise ValueError("inventory baseline contains a duplicate instrument")

            identities.add(balance.instrument)


@dataclass(frozen=True, slots=True)
class InventoryUpdate:
    """One confirmed held or reserved value, including explicit missing evidence."""

    account: AccountRef
    instrument: InstrumentRef
    field: InventoryField
    units: Decimal | None
    revision: str | None

    def __post_init__(self) -> None:
        """Preserve zero and missing while rejecting ambiguous quantities and scope."""

        _OwnedAccount(self.account)
        _OwnedInstrument(self.instrument)

        if self.instrument.provider != self.account.provider:
            raise ValueError("inventory update belongs to another provider")

        if type(self.field) is not InventoryField:
            raise TypeError("inventory updates require a held or reserved field")

        if self.units is not None and (
            type(self.units) is not Decimal or not self.units.is_finite() or self.units < 0
        ):
            raise ValueError("inventory update units must be exact nonnegative decimals")

        if self.revision is not None and (
            type(self.revision) is not str or not self.revision or self.revision != self.revision.strip()
        ):
            raise ValueError("inventory update revision must be present when supplied")


def ApplyInventoryUpdate(state: InventorySnapshot, update: InventoryUpdate) -> InventorySnapshot:
    """Replay one scoped field without manufacturing its independently reported peer."""

    if type(state) is not InventorySnapshot or type(update) is not InventoryUpdate:
        raise TypeError("expected an inventory snapshot and update")

    if update.account != state.account:
        raise ValueError("inventory update crosses account boundaries")

    balances = list(state.balances)

    for index, balance in enumerate(balances):
        if balance.instrument != update.instrument:
            continue

        if update.field is InventoryField.HELD:
            balances[index] = replace(balance, held=update.units, holding_revision=update.revision)

        else:
            balances[index] = replace(balance, reserved=update.units, reservation_revision=update.revision)

        return InventorySnapshot(state.account, tuple(balances))

    balances.append(InventoryBalance(
        state.account, update.instrument,
        update.units if update.field is InventoryField.HELD else None,
        update.units if update.field is InventoryField.RESERVED else None,
        update.revision if update.field is InventoryField.HELD else None,
        update.revision if update.field is InventoryField.RESERVED else None,
    ))

    return InventorySnapshot(state.account, tuple(balances))


def _ScopedTopic(topic: Topic, channel: Channel, account: AccountRef) -> None:
    """Require the exact account and event family before constructing evidence."""

    _OwnedAccount(account)

    if type(topic) is not Topic:
        raise TypeError("normalized events require an exact owned topic")

    _OwnedAccount(topic.account)

    if topic.instrument is not None:
        _OwnedIdentifier(topic.instrument)

    if (
        type(topic.channel) is not Channel
        or (topic.depth is not None and type(topic.depth) is not int)
        or (topic.interval is not None and type(topic.interval) is not timedelta)
        or topic.channel is not channel or topic.account != account
    ):
        raise ValueError("normalized event does not match its stream topic")


def NormalizeOrderBook(
    session_id: str, topic: Topic, book: OrderBook, sequence: int | None,
) -> StreamObservation[OrderBook]:
    """Bind an already-normalized complete book to its exact stream selector."""

    if type(book) is not OrderBook:
        raise TypeError("expected a normalized order book")

    _OwnedAccount(book.account)

    if type(book.terms) is not BookTerms or type(book.terms.listing) is not InstrumentTerms:
        raise TypeError("order book requires exact owned terms")

    listing = book.terms.listing
    _OwnedInstrument(listing.instrument)

    if (
        type(book.rows) is not tuple or type(book.depth) is not int
        or type(book.source) is not str or type(book.terms.currency) is not str
        or type(book.terms.kind) is not InstrumentKind
        or (book.revision is not None and type(book.revision) is not str)
        or type(book.extensions) is not tuple
        or any(
            type(item) is not tuple or len(item) != 2 or any(type(part) is not str for part in item)
            for item in book.extensions
        )
        or type(listing.symbol) is not str
        or any(value is not None and type(value) is not str for value in (listing.board, listing.venue))
        or type(listing.lot_size) is not int
        or any(
            type(level) is not BookLevel or type(level.side) is not str or type(level.lots) is not int
            for level in book.rows
        )
    ):
        raise TypeError("order book contains non-owned mutable or subclassed values")

    if listing.tick is not None:
        _OwnedQuotation(listing.tick)

    if book.terms.nominal is not None:
        _OwnedMoney(book.terms.nominal)

    for level in book.rows:
        _OwnedQuotation(level.price)

    _ScopedTopic(topic, Channel.ORDER_BOOK, book.account)
    instrument = listing.instrument

    if topic.instrument not in (instrument.primary, *instrument.aliases) or topic.depth != book.depth:
        raise ValueError("order book identity or depth differs from its topic")

    return StreamObservation(
        session_id, topic, ObservationKind.BASELINE, book, book.observed_at,
        sequence, book.quoted_at, True,
    )


def NormalizePortfolio(
    session_id: str, topic: Topic, snapshot: PortfolioSnapshot, sequence: int | None,
) -> StreamObservation[PortfolioSnapshot]:
    """Bind one complete holdings baseline without treating missing rows as zero."""

    if type(snapshot) is not PortfolioSnapshot:
        raise TypeError("expected a normalized portfolio snapshot")

    _OwnedAccount(snapshot.account)

    if type(snapshot.positions) is not tuple:
        raise TypeError("portfolio baseline requires an immutable position tuple")

    _ScopedTopic(topic, Channel.PORTFOLIO, snapshot.account)

    for position in snapshot.positions:
        if (
            type(position) is not PortfolioPosition or type(position.kind) is not InstrumentKind
            or type(position.quantity) is not Decimal
            or (position.lots is not None and type(position.lots) is not Decimal)
            or (position.source_kind is not None and type(position.source_kind) is not str)
            or (position.source_id is not None and type(position.source_id) is not str)
        ):
            raise TypeError("portfolio baseline requires owned immutable position values")

        _OwnedInstrument(position.instrument)

    return StreamObservation(
        session_id, topic, ObservationKind.BASELINE, snapshot, snapshot.observed_at,
        sequence, None, True,
    )


def NormalizeInventoryBaseline(
    session_id: str, topic: Topic, snapshot: InventorySnapshot,
    received_at: datetime, sequence: int | None, source_at: datetime | None = None,
) -> StreamObservation[InventorySnapshot]:
    """Bind a complete positions baseline, preserving missing fields and revisions."""

    if type(snapshot) is not InventorySnapshot:
        raise TypeError("expected a normalized inventory snapshot")

    _ScopedTopic(topic, Channel.POSITIONS, snapshot.account)

    return StreamObservation(
        session_id, topic, ObservationKind.BASELINE, snapshot, received_at,
        sequence, source_at, True,
    )


def NormalizeInventoryUpdate(
    session_id: str, topic: Topic, update: InventoryUpdate,
    received_at: datetime, sequence: int, source_at: datetime | None = None,
) -> StreamObservation[InventoryUpdate]:
    """Bind one ordered held/reserved delta to its account positions topic."""

    if type(update) is not InventoryUpdate:
        raise TypeError("expected a normalized inventory update")

    _ScopedTopic(topic, Channel.POSITIONS, update.account)

    return StreamObservation(
        session_id, topic, ObservationKind.DELTA, update, received_at,
        sequence, source_at, True,
    )
