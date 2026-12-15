# Reconcile stream snapshots

The reconciliation layer consumes normalized, immutable values from one
session topic. Values are limited to immutable scalars or enum leaves,
recursively checked tuples or frozensets, and frozen dataclasses whose fields
satisfy the same contract. Mutable built-ins and unknown wrappers are rejected.
It does not open a stream, retry a connection or translate provider payloads.
Callers normalize observations and use `SnapshotSubscription` around a bounded
stream reader. When that reader observes an `overflow` closure, it invalidates
the exact reconciler topic before re-raising `StreamClosed`; other topics remain
independent. Use a complete baseline before applying ordered deltas.

```pycon
>>> from datetime import UTC, datetime, timedelta
>>> from tksbrokerapi.connectors.contract import AccountRef, Environment, NativeIdentifier
>>> from tksbrokerapi.connectors.streams import Channel, Topic
>>> from tksbrokerapi.stream_snapshots import ObservationKind, SnapshotReconciler, StreamObservation
>>> account = AccountRef("memory", Environment.SANDBOX, "demo")
>>> topic = Topic(account, Channel.ORDER_BOOK, NativeIdentifier("uid", "A"), depth=10)
>>> start = datetime(2026, 1, 1, tzinfo=UTC)
>>> engine = SnapshotReconciler("session-1", topic, lambda rows, delta: (*rows, delta))
>>> def Event(sequence, value, kind=ObservationKind.DELTA, *, consistent=True):
...     """Create one scoped synthetic observation."""
...
...     seen = start + timedelta(seconds=sequence)
...     return StreamObservation("session-1", topic, kind, value, seen, sequence, seen, consistent)
>>> engine.Observe(Event(10, (10,), ObservationKind.BASELINE)).Usable
True
>>> engine.Observe(Event(11, 11)).value
(10, 11)
>>> engine.Observe(Event(13, 13)).status
<SnapshotStatus.STALE: 'stale'>
>>> engine.Snapshot().value
(10, 11)
>>> engine.Observe(Event(13, (10, 11, 13), ObservationKind.BASELINE)).Usable
True

```

An identical duplicate (ignoring only its later receipt time) or an older event
changes nothing. A conflicting same-sequence event, gap, overflow, inconsistent
book, failed reducer or retired session keeps the last trustworthy value visible
but stale; `Usable` remains false. Only a complete, consistent baseline can
restore continuity. A heartbeat describes connection health and must not be
submitted as market evidence.

`SnapshotSubscription` requires an injected UTC clock and an exact topic match.
Concurrent or repeated reads report one overflow only. An intentional reader
close is not classified as data loss. The wrapper does not decode frames or run
a background reader: invalidation occurs synchronously when the consumer reads
the terminal `StreamClosed` result. A failing or non-UTC clock cannot mask that
result: a current snapshot becomes stale at its last confirmed receipt time,
while a snapshot without a baseline remains missing and unusable.

`InventoryBalance.Available` subtracts reservations only when held and reserved
units are exact, nonnegative and carry the same revision. Missing or mixed
revisions return `None`; a confirmed zero remains `Decimal(0)`.

## Typed event boundary

The provider-neutral normalizers accept only contracts already owned by the
2.x domain layer. `NormalizeOrderBook` binds a complete `OrderBook` to the
exact account, native instrument selector and depth, preserving its quotation
units, exchange time, receipt time and optional sequence. `NormalizePortfolio`
binds a complete `PortfolioSnapshot` and preserves its `observed_at` receipt;
it leaves source time absent because that contract does not report one. Neither
function parses a provider payload or performs I/O.

Positions use an `InventorySnapshot` baseline and ordered `InventoryUpdate`
deltas. Held and reserved units are separate fields. `ApplyInventoryUpdate`
changes only the reported field, so a confirmed `Decimal(0)` is not confused
with `None`, and different holding/reservation revisions make `Available`
unknown. Use it as the reducer of a `SnapshotReconciler`; the reconciler then
rejects sequence gaps and ignores events from an old session. A complete new
baseline is still required after continuity is lost.

Quote-only, candle and order-update stream normalizers remain deliberately
absent. The connector contract currently has an exact `Quotation` value and an
`OrderUpdate`, but no stream topic that identifies either event family; it has
no immutable typed candle value at all. Guessing those mappings would lose
instrument/interval identity or silently attach an order to a portfolio topic.
Provider adapters must first publish those typed topic contracts. Raw JSON
bytes are never accepted as a substitute.
