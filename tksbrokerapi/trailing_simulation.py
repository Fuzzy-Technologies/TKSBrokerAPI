"""Deterministically replay normalized quotes through one trailing checkpoint.

The simulator owns no trailing arithmetic and performs no I/O.  It delegates
every sample to :meth:`TrailingState.Advance`, records the immutable result and
validates restored replay histories by applying the same public transition
contract again.
"""

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal

from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.trailing import (
    AdaptiveWindow,
    Estimate,
    Percent,
    Sample,
    TrailingState,
    Transition,
)


def _Instant(value: datetime) -> datetime:
    """Own one exact UTC instant without retaining a caller datetime shell."""

    if type(value) is not datetime or value.tzinfo is not UTC:
        raise ValueError("expected an exact UTC instant")

    return datetime(
        value.year, value.month, value.day, value.hour, value.minute, value.second,
        value.microsecond, tzinfo=UTC, fold=value.fold,
    )


def _Quote(value: Quotation | None) -> Quotation | None:
    """Reconstruct an exact quotation before retaining it."""

    if value is None:
        return None

    if (
        type(value) is not Quotation
        or type(value.value) is not Decimal
        or type(value.unit) is not str
    ):
        raise TypeError("expected an exact quotation")

    return Quotation(value.value, value.unit)


def _Percent(value: Percent) -> Percent:
    """Reconstruct an exact percentage without equality-based coercion."""

    if type(value) is not Percent or type(value.value) is not Decimal:
        raise TypeError("expected an exact trailing percentage")

    return Percent(value.value)


def _Window(value: AdaptiveWindow) -> AdaptiveWindow:
    """Detach one exact adaptive window and its time unit."""

    if type(value) is not AdaptiveWindow or type(value.interval) is not timedelta:
        raise TypeError("expected an exact adaptive window")

    interval = timedelta(
        days=value.interval.days,
        seconds=value.interval.seconds,
        microseconds=value.interval.microseconds,
    )
    return AdaptiveWindow(value.count, interval)


def _Estimate(value: Estimate | None) -> Estimate | None:
    """Reconstruct optional adaptive evidence and every retained child."""

    if value is None:
        return None

    if type(value) is not Estimate:
        raise TypeError("expected an exact trailing estimate")

    distance = value.distance
    if type(distance) is Percent:
        owned_distance: Quotation | Percent = _Percent(distance)
    elif type(distance) is Quotation:
        quote = _Quote(distance)
        if quote is None:
            raise TypeError("expected an exact trailing distance")
        owned_distance = quote
    else:
        raise TypeError("expected an exact trailing distance")

    return Estimate(value.instrument, _Window(value.window), _Instant(value.closed_at), owned_distance)


def _Sample(value: Sample) -> Sample:
    """Own and revalidate one normalized observation."""

    if type(value) is not Sample:
        raise TypeError("expected an exact trailing sample")

    return Sample(
        value.instrument,
        value.sequence,
        _Instant(value.observed_at),
        _Quote(value.price),
        _Estimate(value.estimate),
    )


def _State(value: TrailingState) -> TrailingState:
    """Own and revalidate a complete analytical checkpoint graph."""

    if type(value) is not TrailingState:
        raise TypeError("expected an exact trailing checkpoint")

    offset = value.offset
    if type(offset) is AdaptiveWindow:
        owned_offset: Quotation | Percent | AdaptiveWindow = _Window(offset)
    elif type(offset) is Percent:
        owned_offset = _Percent(offset)
    elif type(offset) is Quotation:
        quote = _Quote(offset)
        if quote is None:
            raise TypeError("expected an exact trailing offset")
        owned_offset = quote
    else:
        raise TypeError("expected an exact trailing offset")

    break_even = _Quote(value.break_even)
    tick = _Quote(value.tick)
    if break_even is None or tick is None:
        raise TypeError("expected exact trailing prices")

    return TrailingState(
        value.instrument,
        value.direction,
        break_even,
        tick,
        owned_offset,
        _Sample(value.last) if value.last is not None else None,
        _Quote(value.best),
        _Quote(value.stop),
        value.triggered,
    )


@dataclass(frozen=True, slots=True)
class TrailingFrame:
    """One normalized sample and the analytical checkpoint produced from it."""

    sample: Sample
    transition: Transition
    state: TrailingState

    def __post_init__(self) -> None:
        """Reject restored frames with untyped evidence or decisions."""

        if type(self.sample) is not Sample or type(self.transition) is not Transition:
            raise TypeError("a trailing frame requires a sample and transition")

        if type(self.state) is not TrailingState:
            raise TypeError("a trailing frame requires a trailing checkpoint")

        object.__setattr__(self, "sample", _Sample(self.sample))
        object.__setattr__(self, "state", _State(self.state))


@dataclass(frozen=True, slots=True)
class TrailingReplay:
    """An immutable, reproducible simulation history for one instrument."""

    initial: TrailingState
    frames: tuple[TrailingFrame, ...]
    final: TrailingState

    def __post_init__(self) -> None:
        """Reapply every transition so a corrupt restored history fails closed."""

        if type(self.initial) is not TrailingState or type(self.final) is not TrailingState:
            raise TypeError("a trailing replay requires initial and final checkpoints")

        if type(self.frames) is not tuple or not all(type(frame) is TrailingFrame for frame in self.frames):
            raise TypeError("trailing replay frames must be an immutable tuple")

        initial = _State(self.initial)
        state = initial
        frames: list[TrailingFrame] = []

        for supplied in self.frames:
            sample = _Sample(supplied.sample)
            supplied_state = _State(supplied.state)
            expected, transition = TrailingState.Advance(state, sample)

            if expected != supplied_state or transition is not supplied.transition:
                raise ValueError("restored trailing frame contradicts the transition contract")

            frame = TrailingFrame(sample, transition, expected)
            # The replay owns ``sample`` and ``expected`` already.  Canonicalize
            # the frame to those graph nodes so terminal transitions retain
            # their intentional checkpoint identity within the owned graph.
            object.__setattr__(frame, "sample", sample)
            object.__setattr__(frame, "state", expected)
            frames.append(frame)
            state = expected

        final = _State(self.final)
        if state != final:
            raise ValueError("final trailing checkpoint contradicts the replay history")

        object.__setattr__(self, "initial", initial)
        object.__setattr__(self, "frames", tuple(frames))
        object.__setattr__(self, "final", state)

    @property
    def Transitions(self) -> tuple[Transition, ...]:
        """Return the ordered analytical decisions without exposing mutable state."""

        return tuple(frame.transition for frame in self.frames)

    def Continue(self, samples: tuple[Sample, ...]) -> "TrailingReplay":
        """Append a deterministic suffix from the exact final checkpoint."""

        suffix = SimulateTrailing(self.final, samples)

        return TrailingReplay(self.initial, (*self.frames, *suffix.frames), suffix.final)


def SimulateTrailing(initial: TrailingState, samples: tuple[Sample, ...]) -> TrailingReplay:
    """Replay an immutable sample path exclusively through ``TrailingState.Advance``."""

    if type(initial) is not TrailingState:
        raise TypeError("trailing simulation requires an initial checkpoint")

    if type(samples) is not tuple or not all(type(sample) is Sample for sample in samples):
        raise TypeError("trailing simulation samples must be an immutable tuple")

    initial = _State(initial)
    samples = tuple(_Sample(sample) for sample in samples)
    state = initial
    frames: list[TrailingFrame] = []

    for sample in samples:
        state, transition = TrailingState.Advance(state, sample)
        frames.append(TrailingFrame(sample, transition, state))

    return TrailingReplay(initial, tuple(frames), state)
