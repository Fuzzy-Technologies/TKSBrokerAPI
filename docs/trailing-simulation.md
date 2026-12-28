# Simulate trailing transitions

`SimulateTrailing` replays an immutable tuple of normalized `Sample` values
through `TrailingState.Advance`. It does not calculate a second trailing level,
read a clock, construct a connector or submit, cancel or replace an order.

```pycon
>>> from datetime import UTC, datetime
>>> from tksbrokerapi.connectors.contract import InstrumentRef, NativeIdentifier
>>> from tksbrokerapi.domain.money import Quotation
>>> from tksbrokerapi.trailing import Direction, Sample, TrailingState
>>> from tksbrokerapi.trailing_simulation import SimulateTrailing
>>> instrument = InstrumentRef("memory", NativeIdentifier("uid", "share"))
>>> initial = TrailingState(
...     instrument, Direction.LONG, Quotation(100, "RUB"),
...     Quotation("0.25", "RUB"), Quotation(2, "RUB"),
... )
>>> samples = (
...     Sample(instrument, 1, datetime(2026, 1, 2, 12, tzinfo=UTC), Quotation(102, "RUB")),
...     Sample(instrument, 2, datetime(2026, 1, 2, 12, 0, 1, tzinfo=UTC), Quotation(100, "RUB")),
... )
>>> replay = SimulateTrailing(initial, samples)
>>> tuple(item.value for item in replay.Transitions)
('activate', 'trigger')
>>> replay.final.triggered
True

```

Each `TrailingFrame` retains its source sample, reported transition and
resulting immutable checkpoint. Restoring a `TrailingReplay` replays the public
transition contract and rejects modified history. `Continue` appends a suffix
from the exact final checkpoint; prefix/suffix execution is identical to one
uninterrupted replay.

The analytical `TRIGGER` means only that a normalized quote touched the current
level. It does not prove that an exchange child exists, an order filled or the
position is flat. `TrailingExitSimulation` in `trailing_recovery` owns the
separate post-trigger child-evidence boundary.
