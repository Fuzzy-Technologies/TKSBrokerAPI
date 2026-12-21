# Read-only feed recovery

Use one `FeedRecovery` per connector session. Give every view of that session
the same coordinator. Its immutable topic keys must identify the account,
channel, instrument and all subscription parameters. Changing the provider,
environment or account requires closing the session and creating a new one
with a new identifier.

## How to schedule a read

1. Supply the supported stream and snapshot topics for the bound account.
   Polling requires both an entry in `polls` and a positive `poll_interval`
   in seconds. A supported stream takes priority. A busy stream slot waits
   for capacity. Setting `max_streams=0` disables streaming.
2. Call `Watch(topic)` per view. Show `Mode`, `PollInterval` and `Health` to
   the user. Redrawing a view never initiates I/O.
3. Call `Claim()` from the adapter's scheduling loop. Only the caller
   receiving a `ReadAttempt` may start a read. For a stream, register once
   and obtain a fresh full baseline. For a poll, read one snapshot.
4. Bind every callback to its original attempt. Forward the reconciler's
   usable full baseline to `Confirm(attempt, snapshot)`. Never relabel
   cached data with a new receipt time. Use the same UTC clock for admission
   and receipt. Require both current feed health and a usable snapshot
   before displaying a value as current.
5. On a gap, overflow or disconnect, invalidate the reconciler, stop the
   upstream read and call `Disconnect(attempt, retry_after=seconds)`.
   The adapter must also report a failed or timed-out baseline so an
   admission cannot remain pending indefinitely. On authorization failure
   call `Deny(attempt)` immediately. It retires all routes in the session.
6. Close each watch on detach. The last close returns any outstanding
   attempt for upstream cancellation. `Deny` and session `Close()` return
   tuples of attempts to cancel. Serialize transport start and cancellation
   in the adapter so a queued admission cannot run after cancellation.

## Limits

Pending and confirmed streams consume capacity. Each stream open or poll,
including a failed read, consumes one admission in the shared sliding window.
The adapter must account for additional wire calls and enforce any wider
provider quotas. Do not layer independent automatic retries on an admission.

A polled snapshot stays current for at most one polling interval from receipt.
Time spent reconciling the snapshot counts toward that limit. An expired
snapshot cannot confirm a read or reset its retry count. Report a failed
baseline with `Disconnect`. After a successful poll, the next request still
waits a full interval from confirmation, even if the display becomes stale
sooner.

A disconnect delays retries by 1, 2, 4, 8, 16, 32 and then 60 seconds,
subject to the configured retry count. A provider delay applies across the
session and can exceed 60 seconds. A successful confirmation resets the
failure count. Detaching and reattaching views preserves cooldowns, exhausted
retry budgets, receipt ordering and polling cadence.

## Offline example

This example passes a synthetic topic and moves the elapsed clock to the
provider deadline. No broker connection is required.

```python
from dataclasses import dataclass

from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.stream_recovery import FeedHealth, FeedRecovery


@dataclass(frozen=True)
class Book:
    """Identify an order book in the offline session."""

    account: AccountRef
    symbol: str


account = AccountRef("memory", Environment.SANDBOX, "demo")
book = Book(account, "A")
now = 0.0
session = FeedRecovery(
    "demo-1", account, streams=(book,), max_streams=1, max_requests=2,
    clock=lambda: now,
)
left, right = session.Watch(book), session.Watch(book)
first = left.Claim()
assert first is not None and right.Claim() is None
session.Disconnect(first, retry_after=10)
now = 9.0
assert right.Claim() is None
now = 10.0
retry = right.Claim()
assert retry is not None and left.Claim() is None
assert left.Health is FeedHealth.STALE
assert session.Close() == (retry,)
```
