# Trailing levels

Use one `TrailingState` per position and normalized quote stream. The caller
supplies the instrument, direction, current tick, break-even price including
fees and any buffer, and an offset policy. All absolute values use the same
quotation unit. `Percent(Decimal("2"))` means 2% of the current quote even
when the instrument itself is quoted in percent of par.

## Replay a position

The same quotes below move a fixed trail and a trail with an adaptive gap.
This synthetic example takes the mean of two previous completed candle ranges
as its first estimate. The caller chooses the statistic and provides the
confirmed history. The component has no default volatility model.

```pycon
>>> from datetime import UTC, datetime, timedelta
>>> from decimal import Decimal
>>> from tksbrokerapi.connectors.contract import InstrumentRef, NativeIdentifier
>>> from tksbrokerapi.domain.money import Quotation
>>> from tksbrokerapi.trailing import AdaptiveWindow, Direction, Estimate, Sample, TrailingState
>>> asset = InstrumentRef("example", NativeIdentifier("symbol", "AAA"))
>>> at = datetime(2026, 1, 2, 12, tzinfo=UTC)
>>> threshold, tick = Quotation(100, "RUB"), Quotation("0.25", "RUB")
>>> fixed = TrailingState(asset, Direction.LONG, threshold, tick, Quotation(2, "RUB"))
>>> window = AdaptiveWindow(2, timedelta(minutes=5))
>>> adaptive = TrailingState(asset, Direction.LONG, threshold, tick, window)
>>> ranges = (Decimal("2.50"), Decimal("3.50"))
>>> gap = Quotation(sum(ranges) / window.count, "RUB")
>>> estimate = Estimate(asset, window, at, gap)
>>> quote = Quotation("105.10", "RUB")
>>> fixed, change = fixed.Advance(Sample(asset, 1, at, quote))
>>> print(change, fixed.stop.value)
activate 103.00
>>> adaptive, change = adaptive.Advance(Sample(asset, 1, at, quote, estimate))
>>> print(change, adaptive.stop.value)
activate 102.00
>>> reversal = Sample(asset, 2, at + timedelta(seconds=1), Quotation(103, "RUB"))
>>> fixed, change = fixed.Advance(reversal)
>>> print(change, fixed.triggered)
trigger True
>>> adaptive, change = adaptive.Advance(reversal)
>>> print(change, adaptive.stop.value)
missing 102.00

```

## Transition rules

For a long position, subtract the distance and round down to the tick.
For a short position, add it and round up. The rounded level must reach
break-even or better before activation. A subsequent change requires both
a new favorable price extreme and a stricter rounded stop. A reversal or a
wider estimate cannot loosen the existing level. Intermediate arithmetic
rejects inexact results beyond 64 significant digits.

Use increasing sequence numbers and nondecreasing UTC timestamps. Zero-offset
times are normalized to UTC so replaying the latest sample returns `DUPLICATE`
even during a repeated local hour. Conflicting or older samples, foreign
instruments, incompatible units or windows, and future candle closes raise
an error. Keep the entire immutable state to continue the same stream.
For a fixed distance or percentage, restoration checks the exact stop implied
by the best observed quote, including whether activation was possible. An
adaptive stop depends on the earlier estimates. Replay the original samples
to verify its history.

An adaptive estimate must identify the configured number and interval of
completed candles and their latest close. It expires one interval after
that close. With a missing quote or unavailable estimate, `MISSING` preserves
the stop. A known price still updates the extreme and can trigger an existing
level. The caller is responsible for candle completeness and quote freshness.

A touch or gap through the active level emits `TRIGGER` once. The trail is
terminal and subsequent new samples return `FINISHED`. No fill or working
order is inferred. The component performs no I/O. Any connector integration
must separately reconcile the linked order and remaining quantity before
considering another exit.
