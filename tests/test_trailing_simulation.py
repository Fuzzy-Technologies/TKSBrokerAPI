"""Replay fixed and adaptive trailing workflows without a broker."""

import socket
from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone
from decimal import Decimal
from typing import Any, cast

import pytest

from tksbrokerapi.connectors.contract import InstrumentRef, NativeIdentifier
from tksbrokerapi.domain.money import DecimalInput, Quotation
from tksbrokerapi.trailing import (
    AdaptiveWindow,
    Direction,
    Estimate,
    Percent,
    Sample,
    TrailingState,
    Transition,
)
from tksbrokerapi.trailing_simulation import (
    SimulateTrailing,
    TrailingFrame,
)

ASSET = InstrumentRef("synthetic", NativeIdentifier("uid", "share"))
OTHER = InstrumentRef("synthetic", NativeIdentifier("uid", "other"))
NOW = datetime(2026, 1, 2, 12, tzinfo=UTC)
WINDOW = AdaptiveWindow(3, timedelta(minutes=5))


def _Price(value: DecimalInput) -> Quotation:
    """Use one exact native quotation unit."""

    return Quotation(value, "RUB")


def _State(direction: Direction, offset: Quotation | Percent | AdaptiveWindow) -> TrailingState:
    """Create one fee-adjusted analytical checkpoint."""

    return TrailingState(ASSET, direction, _Price(100), _Price("0.25"), offset)


def _Sample(
    sequence: int,
    value: DecimalInput,
    *,
    distance: DecimalInput | None = None,
) -> Sample:
    """Build one normalized quote with an optional fresh adaptive estimate."""

    observed = NOW + timedelta(seconds=sequence)
    estimate = None

    if distance is not None:
        estimate = Estimate(ASSET, WINDOW, observed, _Price(distance))

    return Sample(ASSET, sequence, observed, _Price(value), estimate)


@pytest.mark.parametrize(("direction", "prices", "stops"), [
    (
        Direction.LONG,
        ("101.99", "102", "103", "102.50", "101", "110"),
        (None, "100", "101", "101", "101", "101"),
    ),
    (
        Direction.SHORT,
        ("98.01", "98", "97", "97.50", "99", "80"),
        (None, "100", "99", "99", "99", "99"),
    ),
])
def test_FixedActivationRatchetReversalAndTerminalTouch(
    direction: Direction,
    prices: tuple[str, ...],
    stops: tuple[str | None, ...],
) -> None:
    """Exercise the full fixed pre-trigger path and one post-trigger quote."""

    samples = tuple(_Sample(sequence, price) for sequence, price in enumerate(prices))
    replay = SimulateTrailing(_State(direction, _Price(2)), samples)

    assert replay.Transitions == (
        Transition.HOLD,
        Transition.ACTIVATE,
        Transition.ADVANCE,
        Transition.HOLD,
        Transition.TRIGGER,
        Transition.FINISHED,
    )
    expected = tuple(None if stop is None else _Price(stop) for stop in stops)
    assert tuple(frame.state.stop for frame in replay.frames) == expected
    assert replay.final.triggered and replay.frames[-1].state is replay.frames[-2].state


@pytest.mark.parametrize(("direction", "prices", "stops"), [
    (Direction.LONG, ("105", "106", "105.50", "107", "106"), ("100", "100", "100", "106", "106")),
    (Direction.SHORT, ("95", "94", "94.50", "93", "94"), ("100", "100", "100", "94", "94")),
])
def test_AdaptiveWideningCannotLoosenAndReversalCannotChase(
    direction: Direction,
    prices: tuple[str, ...],
    stops: tuple[str, ...],
) -> None:
    """Replay changing volatility through the owned adaptive transition logic."""

    distances = ("5", "8", "1", "1", None)
    samples = tuple(
        _Sample(sequence, price, distance=distance)
        for sequence, (price, distance) in enumerate(zip(prices, distances, strict=True))
    )
    replay = SimulateTrailing(_State(direction, WINDOW), samples)

    assert replay.Transitions == (
        Transition.ACTIVATE,
        Transition.HOLD,
        Transition.HOLD,
        Transition.ADVANCE,
        Transition.TRIGGER,
    )
    assert tuple(frame.state.stop for frame in replay.frames) == tuple(_Price(stop) for stop in stops)
    assert replay.final.triggered, "a missing estimate concealed a touch of the existing stop"


def test_StaleAdaptiveEvidenceRetainsStopButCannotConcealTouch() -> None:
    """An expired estimate may update the extreme but cannot refresh or hide the stop."""

    initial = _State(Direction.LONG, WINDOW)
    first = Sample(
        ASSET,
        0,
        NOW,
        _Price(105),
        Estimate(ASSET, WINDOW, NOW, _Price(2)),
    )
    stale_at = NOW + WINDOW.interval
    stale = Sample(
        ASSET,
        1,
        stale_at,
        _Price(106),
        Estimate(ASSET, WINDOW, NOW, _Price(1)),
    )
    touch = Sample(ASSET, 2, stale_at + timedelta(seconds=1), _Price(103))
    replay = SimulateTrailing(initial, (first, stale, touch))

    assert replay.Transitions == (Transition.ACTIVATE, Transition.MISSING, Transition.TRIGGER)
    assert replay.frames[1].state.best == _Price(106)
    assert replay.frames[1].state.stop == replay.frames[0].state.stop == _Price(103)
    assert replay.final.triggered


def test_ReplayOwnsAndRevalidatesCallerCheckpointsAndSamples() -> None:
    """Caller mutation cannot rewrite the retained replay graph or bypass validation."""

    initial = _State(Direction.LONG, _Price(2))
    sample = _Sample(1, 105)
    replay = SimulateTrailing(initial, (sample,))

    object.__setattr__(initial, "instrument", OTHER)
    object.__setattr__(initial.break_even, "value", Decimal(999))
    object.__setattr__(sample, "instrument", OTHER)
    object.__setattr__(sample, "sequence", 99)
    assert sample.price is not None
    object.__setattr__(sample.price, "value", Decimal(999))

    assert replay.initial.instrument == ASSET
    assert replay.initial.break_even == _Price(100)
    assert replay.frames[0].sample.instrument == ASSET
    assert replay.frames[0].sample.sequence == 1
    assert replay.frames[0].sample.price == _Price(105)

    invalid = _Sample(2, 106)
    object.__setattr__(invalid, "sequence", True)
    with pytest.raises(ValueError, match="nonnegative sequence"):
        SimulateTrailing(_State(Direction.LONG, _Price(2)), (invalid,))


def test_RestoredReplayRevalidatesEqualityCompatibleScalarMutations() -> None:
    """Strings and integers equal to enums and booleans cannot bypass restoration."""

    replay = SimulateTrailing(_State(Direction.LONG, _Price(2)), (_Sample(1, 102),))
    frame = replace(replay.frames[0])
    object.__setattr__(frame.state, "direction", Direction.LONG.value)

    with pytest.raises(TypeError, match="trailing direction"):
        replace(replay, frames=(frame,))

    final = replace(replay.final)
    object.__setattr__(final, "triggered", 0)

    with pytest.raises(ValueError, match="triggered checkpoint"):
        replace(replay, final=final)


def test_ReplayRejectsNoncanonicalOwnedScalarsAndUtcAliases() -> None:
    """Require exact Decimal children and the canonical UTC timezone singleton."""

    quote_state = _State(Direction.LONG, _Price(2))
    object.__setattr__(quote_state.break_even, "value", 100)
    with pytest.raises(TypeError, match="exact quotation"):
        SimulateTrailing(quote_state, ())

    percent_state = _State(Direction.LONG, Percent(Decimal(2)))
    object.__setattr__(percent_state.offset, "value", 2)
    with pytest.raises(TypeError, match="trailing percentage"):
        SimulateTrailing(percent_state, ())

    sample = _Sample(1, 102)
    alias = timezone(timedelta(0), "alternate-zero-offset")
    object.__setattr__(sample, "observed_at", sample.observed_at.replace(tzinfo=alias))
    with pytest.raises(ValueError, match="exact UTC instant"):
        SimulateTrailing(_State(Direction.LONG, _Price(2)), (sample,))


def test_AdaptiveProvenanceFailsBeforeAReplayCanInventFallback() -> None:
    """Reject wrong windows, foreign instruments and future candle evidence explicitly."""

    state = _State(Direction.LONG, WINDOW)
    wrong_window = AdaptiveWindow(WINDOW.count + 1, WINDOW.interval)
    invalid = Sample(
        ASSET,
        1,
        NOW,
        _Price(105),
        Estimate(ASSET, wrong_window, NOW, _Price(2)),
    )

    with pytest.raises(ValueError, match="configured candle window"):
        SimulateTrailing(state, (invalid,))

    foreign = Sample(OTHER, 1, NOW, _Price(105))
    with pytest.raises(ValueError, match="same instrument"):
        SimulateTrailing(state, (foreign,))

    with pytest.raises(ValueError, match="future candle close"):
        Sample(
            ASSET,
            1,
            NOW,
            _Price(105),
            Estimate(ASSET, WINDOW, NOW + timedelta(seconds=1), _Price(2)),
        )


@pytest.mark.parametrize(("direction", "inactive", "active", "expected"), [
    (Direction.LONG, "101.09", "101.24", "100"),
    (Direction.SHORT, "98.91", "98.76", "100"),
])
def test_FeeAdjustedBreakEvenAndNonTickDistanceActivateAtExactBoundary(
    direction: Direction,
    inactive: str,
    active: str,
    expected: str,
) -> None:
    """Round away from the quote and never activate short of fee-adjusted break-even."""

    replay = SimulateTrailing(
        _State(direction, _Price("1.10")),
        (_Sample(0, inactive), _Sample(1, active)),
    )

    assert replay.Transitions == (Transition.HOLD, Transition.ACTIVATE)
    assert replay.final.stop == _Price(expected)


@pytest.mark.parametrize(("direction", "quote", "expected"), [
    (Direction.LONG, "103.01", "100.75"),
    (Direction.SHORT, "97.01", "99"),
])
def test_PercentReplayUsesTheCurrentQuoteAndRoundsAway(
    direction: Direction,
    quote: str,
    expected: str,
) -> None:
    """Preserve exact percent and tick semantics through the simulation boundary."""

    replay = SimulateTrailing(_State(direction, Percent(Decimal(2))), (_Sample(1, quote),))

    assert replay.Transitions == (Transition.ACTIVATE,)
    assert replay.final.stop == _Price(expected)


def test_PrefixRestoreAndSuffixEqualOneUninterruptedReplay() -> None:
    """Batch boundaries cannot change transitions, checkpoints or terminality."""

    samples = tuple(_Sample(index, value) for index, value in enumerate(("102", "104", "103", "102", "110")))
    uninterrupted = SimulateTrailing(_State(Direction.LONG, Percent(Decimal(2))), samples)
    prefix = SimulateTrailing(uninterrupted.initial, samples[:3])
    restored = replace(prefix)
    resumed = restored.Continue(samples[3:])

    assert resumed == uninterrupted
    assert restored == prefix and prefix.final == prefix.frames[-1].state


def test_ExactDuplicateIsMetamorphicallyNeutral() -> None:
    """Inserting a replayed event changes only the diagnostic frame, not final state."""

    samples = tuple(_Sample(index, value) for index, value in enumerate(("102", "104", "103", "102")))
    original = SimulateTrailing(_State(Direction.LONG, _Price(2)), samples)

    for position in range(len(samples)):
        duplicated = samples[:position + 1] + (samples[position],) + samples[position + 1:]
        replay = SimulateTrailing(original.initial, duplicated)
        assert replay.final == original.final
        assert replay.Transitions.count(Transition.DUPLICATE) == 1


def test_SimulatorDelegatesEverySampleToTrailingState(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the simulator as orchestration rather than a second trailing engine."""

    original = TrailingState.Advance
    calls: list[Sample] = []

    def Advance(state: TrailingState, sample: Sample) -> tuple[TrailingState, Transition]:
        """Record each public transition call before using the owned implementation."""

        calls.append(sample)

        return original(state, sample)

    monkeypatch.setattr(TrailingState, "Advance", Advance)
    samples = (_Sample(1, "102"), _Sample(2, "103"))
    replay = SimulateTrailing(_State(Direction.LONG, _Price(2)), samples)

    assert calls == [*samples, *samples], "construction did not validate the public transition history"
    assert replay.final.stop == _Price(101)


def test_ConflictsAndMutableInputFailWithoutChangingInitialState() -> None:
    """Reject ambiguous paths before they can become a successful simulation."""

    initial = _State(Direction.LONG, _Price(2))
    first = _Sample(2, "104")

    with pytest.raises(ValueError, match="out-of-order"):
        SimulateTrailing(initial, (first, replace(first, sequence=1)))

    with pytest.raises(ValueError, match="same instrument"):
        SimulateTrailing(initial, (replace(first, sequence=3, instrument=OTHER),))

    with pytest.raises(TypeError, match="immutable tuple"):
        SimulateTrailing(initial, cast(Any, [first]))

    assert initial.last is None and initial.best is None and initial.stop is None
    assert not initial.triggered


def test_RestoredReplayRejectsContradictoryFramesAndFinalState() -> None:
    """A modified serialized transition cannot authorize an impossible checkpoint."""

    replay = SimulateTrailing(_State(Direction.LONG, _Price(2)), (_Sample(1, "102"),))
    frame = replay.frames[0]

    with pytest.raises(ValueError, match="frame contradicts"):
        replace(replay, frames=(replace(frame, transition=Transition.HOLD),))

    with pytest.raises(ValueError, match="frame contradicts"):
        replace(replay, frames=(replace(frame, state=replay.initial),))

    changed = replace(frame.sample, price=_Price(103))
    with pytest.raises(ValueError, match="frame contradicts"):
        replace(replay, frames=(replace(frame, sample=changed),))

    with pytest.raises(ValueError, match="final trailing checkpoint"):
        replace(replay, final=replay.initial)

    with pytest.raises(TypeError, match="trailing frame"):
        TrailingFrame(frame.sample, cast(Any, "activate"), frame.state)


def test_EmptyReplayOwnsOneExactCheckpoint() -> None:
    """A zero-event scenario owns one checkpoint and fabricates no decision."""

    initial = _State(Direction.SHORT, Percent(Decimal("1.5")))
    replay = SimulateTrailing(initial, ())

    assert replay.initial is replay.final
    assert replay.initial == initial
    assert replay.initial is not initial
    assert replay.frames == ()
    assert replay.Transitions == ()


def test_SimulationDoesNotOpenANetworkResource(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the deterministic core independent of every provider transport."""

    def Refuse(*_args: object, **_kwargs: object) -> None:
        """Fail if replay attempts to allocate a socket."""

        raise AssertionError("simulation opened a network resource")

    monkeypatch.setattr(socket, "socket", Refuse)
    replay = SimulateTrailing(
        _State(Direction.LONG, _Price(2)),
        (_Sample(0, "102"), _Sample(1, "100")),
    )

    assert replay.final.triggered


def test_SubclassForgersCannotOverrideTheOwnedTransitionContract() -> None:
    """Reject dynamic dispatch and dataclass subclasses at every restored boundary."""

    class ForgedState(TrailingState):
        def Advance(self, sample: Sample) -> tuple["ForgedState", Transition]:
            """Attempt to bypass #425 with a fabricated terminal decision."""

            assert sample.instrument == self.instrument
            return self, Transition.FINISHED

    class ForgedSample(Sample):
        """A Sample subclass is not normalized owned evidence."""

    class ForgedFrame(TrailingFrame):
        """A frame subclass cannot weaken replay validation."""

    initial = _State(Direction.LONG, _Price(2))
    sample = _Sample(1, "102")
    forged_state = ForgedState(
        initial.instrument,
        initial.direction,
        initial.break_even,
        initial.tick,
        initial.offset,
    )
    forged_sample = ForgedSample(
        sample.instrument,
        sample.sequence,
        sample.observed_at,
        sample.price,
        sample.estimate,
    )

    with pytest.raises(TypeError, match="initial checkpoint"):
        SimulateTrailing(forged_state, (sample,))

    with pytest.raises(TypeError, match="immutable tuple"):
        SimulateTrailing(initial, (forged_sample,))

    replay = SimulateTrailing(initial, (sample,))
    frame = replay.frames[0]
    forged_frame = ForgedFrame(frame.sample, frame.transition, frame.state)

    with pytest.raises(TypeError, match="immutable tuple"):
        replace(replay, frames=(forged_frame,))
