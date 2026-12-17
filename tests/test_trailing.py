"""Verify deterministic trailing levels against explicit paths without a broker."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, tzinfo
from decimal import Decimal, localcontext
from typing import cast

import pytest

from tksbrokerapi.connectors.contract import InstrumentRef, NativeIdentifier
from tksbrokerapi.domain.money import Quotation
from tksbrokerapi.trailing import (
    AdaptiveWindow,
    Direction,
    Estimate,
    Percent,
    Sample,
    TrailingState,
    Transition,
)

ASSET = InstrumentRef("synthetic", NativeIdentifier("symbol", "AAA"))
OTHER = InstrumentRef("synthetic", NativeIdentifier("uid", "AAA"))
NOW = datetime(2026, 1, 2, 12, tzinfo=UTC)
WINDOW = AdaptiveWindow(20, timedelta(minutes=5))
FIXED = Quotation(2, "RUB")


class _ChangingInstrument(InstrumentRef):
    """Expose a valid provider during construction and a different scope later."""

    __slots__ = ("reads",)

    def __init__(self) -> None:
        object.__setattr__(self, "reads", 0)
        super().__init__("synthetic", NativeIdentifier("symbol", "AAA"))

    def __getattribute__(self, name: str) -> object:
        """Change the provider after the inherited validation has completed."""

        if name == "provider":
            reads = object.__getattribute__(self, "reads")
            object.__setattr__(self, "reads", reads + 1)
            return "synthetic" if reads < 2 else "other"

        return super().__getattribute__(name)


class _AutumnClock(tzinfo):
    """Model the repeated London hour without a system timezone database."""

    def utcoffset(self, dt: datetime | None) -> timedelta:
        """Switch from summer time to UTC at the second occurrence."""

        return timedelta(0) if dt is not None and dt.fold else timedelta(hours=1)

    def dst(self, dt: datetime | None) -> timedelta:
        """Return the seasonal component of the offset."""

        return self.utcoffset(dt)

    def tzname(self, dt: datetime | None) -> str:
        """Name the occurrence of the repeated hour."""

        return "BST" if self.dst(dt) else "GMT"


def _Price(value: str) -> Quotation:
    """Build an exact per-unit price in one currency."""

    return Quotation(value, "RUB")


def _State(
    direction: Direction = Direction.LONG,
    offset: Quotation | Percent | AdaptiveWindow = FIXED,
) -> TrailingState:
    """Use a break-even price including all costs and a non-decimal tick grid."""

    return TrailingState(ASSET, direction, _Price("100"), _Price("0.25"), offset)


def _Sample(sequence: int, value: str, distance: Quotation | Percent | None = None) -> Sample:
    """Supply one normalized observation with an optional fresh estimate."""

    estimate = Estimate(ASSET, WINDOW, NOW, distance) if distance is not None else None

    return Sample(ASSET, sequence, NOW + timedelta(seconds=sequence), _Price(value), estimate)


@pytest.mark.parametrize(("direction", "prices", "advanced"), [
    (Direction.LONG, ("101.99", "102", "102.24", "102.63", "102.27", "100.50", "120"), "100.50"),
    (Direction.SHORT, ("98.01", "98", "97.76", "97.37", "97.73", "99.50", "80"), "99.50"),
])
def test_FixedTrail(direction: Direction, prices: tuple[str, ...], advanced: str) -> None:
    """Activate at break-even, round away, hold on reversal and report a touch once."""

    state = _State(direction)
    expected = (
        (Transition.HOLD, None),
        (Transition.ACTIVATE, _Price("100")),
        (Transition.HOLD, _Price("100")),
        (Transition.ADVANCE, _Price(advanced)),
        (Transition.HOLD, _Price(advanced)),
        (Transition.TRIGGER, _Price(advanced)),
        (Transition.FINISHED, _Price(advanced)),
    )

    for sequence, price in enumerate(prices):
        sample = _Sample(sequence, price)
        previous = state
        state, transition = state.Advance(sample)
        assert (transition, state.stop) == expected[sequence], f"unexpected change at sample {sequence}"

        if transition is Transition.FINISHED:
            assert state is previous, "a completed trail was revived by a later quote"

        else:
            assert state.Advance(sample) == (state, Transition.DUPLICATE), "a repeated sample moved the trail"


@pytest.mark.parametrize(("direction", "price", "stop"), [
    (Direction.LONG, "103.01", "100.75"),
    (Direction.SHORT, "97.01", "99"),
])
def test_PercentUsesCurrentQuote(direction: Direction, price: str, stop: str) -> None:
    """Calculate a relative offset from the quote independently of ambient precision."""

    fixed = _State(direction, Percent(Decimal(2)))
    adaptive = _State(direction, WINDOW)

    with localcontext(prec=2):
        first, _ = fixed.Advance(_Sample(1, price))
        second, _ = adaptive.Advance(_Sample(1, price, Percent(Decimal(2))))

    assert first.stop == second.stop == _Price(stop), "a relative distance lost precision or used the wrong base"


@pytest.mark.parametrize(("direction", "prices", "expected"), [
    (Direction.LONG, ("105", "106", "105.50", "107", "103"), ("103", "103", "103", "106", "106")),
    (Direction.SHORT, ("95", "94", "94.50", "93", "97"), ("97", "97", "97", "94", "94")),
])
def test_AdaptiveRatchet(direction: Direction, prices: tuple[str, ...], expected: tuple[str, ...]) -> None:
    """A wider estimate cannot loosen the stop and a narrower one cannot chase a reversal."""

    state = _State(direction, WINDOW)
    changes = []

    for sequence, (price, distance) in enumerate(zip(prices, ("2", "5", "1", "1", "1"), strict=True)):
        state, change = state.Advance(_Sample(sequence, price, _Price(distance)))
        changes.append(change)
        assert state.stop == _Price(expected[sequence]), f"wrong adaptive level at sample {sequence}"

    assert changes == [
        Transition.ACTIVATE, Transition.HOLD, Transition.HOLD, Transition.ADVANCE, Transition.TRIGGER
    ], "adaptive trail changed on a reversal or failed to tighten at a new extreme"


def test_MissingAndStaleEstimates() -> None:
    """Retain the last stop through missing data and detect a gap without an estimator."""

    state, _ = _State(offset=WINDOW).Advance(_Sample(0, "105", _Price("2")))
    missing = replace(_Sample(1, "106"), price=None)
    state, change = state.Advance(missing)
    assert change is Transition.MISSING and state.best == _Price("105"), "missing quote changed the high"
    state, change = state.Advance(_Sample(2, "108"))
    assert change is Transition.MISSING and state.best == _Price("108"), "missing estimate lost a known high"
    stale = _Sample(300, "109", _Price("1"))
    state, change = state.Advance(stale)
    assert change is Transition.MISSING and state.stop == _Price("103"), "expired estimate moved the stop"
    state, change = state.Advance(_Sample(301, "102"))
    assert change is Transition.TRIGGER and state.triggered, "a missing estimate concealed a crossed level"


def test_ResumeAcrossMissingQuote() -> None:
    """An immutable checkpoint and its copy have the same continuation and duplicate behavior."""

    state, _ = _State().Advance(_Sample(0, "105"))
    checkpoint, _ = state.Advance(Sample(ASSET, 1, NOW, None))
    restored = replace(checkpoint)
    next_sample = _Sample(2, "106")
    assert checkpoint.Advance(next_sample) == restored.Advance(next_sample), "restart changed a transition"
    assert checkpoint.stop == state.stop == _Price("103"), "advancing mutated a previous checkpoint"


def test_SameQuotesWithTwoPolicies() -> None:
    """Compare levels and first touches on identical samples with changing volatility."""

    fixed = _State()
    adaptive = _State(offset=WINDOW)
    history = []

    for sequence, (value, gap) in enumerate((("102", "3"), ("104", "3"), ("105", "1"), ("104", "2"))):
        fixed, _ = fixed.Advance(_Sample(sequence, value))
        adaptive, _ = adaptive.Advance(_Sample(sequence, value, _Price(gap)))
        history.append((fixed.stop, adaptive.stop))

    assert history == [
        (_Price("100"), None), (_Price("102"), _Price("101")),
        (_Price("103"), _Price("104")), (_Price("103"), _Price("104")),
    ], "offsets must be evaluated independently for each strategy"
    assert adaptive.triggered and not fixed.triggered, "only the adaptive level was touched"


def test_ConflictingAndStaleSamples() -> None:
    """Reject revised sequence numbers, stale timestamps and scope changes."""

    sample = _Sample(4, "110")
    state, _ = _State().Advance(sample)

    for invalid in (
        _Sample(4, "111"), _Sample(3, "109"), replace(sample, sequence=5, observed_at=NOW),
        replace(sample, sequence=5, instrument=OTHER), replace(sample, sequence=5, price=Quotation(112, "USD")),
        _Sample(5, "112", _Price("2")),
    ):
        with pytest.raises(ValueError):
            state.Advance(invalid)

    next_state, change = state.Advance(replace(sample, sequence=5, price=_Price("111")))
    assert change is Transition.ADVANCE and next_state.stop == _Price("109"), "same-time sequence was lost"


def test_ClockChangeDuplicate() -> None:
    """Canonical UTC preserves duplicate detection during the repeated London hour."""

    at = datetime(2026, 10, 25, 1, tzinfo=UTC)
    repeated = at.replace(tzinfo=_AutumnClock(), fold=1)
    estimate = Estimate(ASSET, WINDOW, at, FIXED)
    original = Sample(ASSET, 1, at, _Price("110"), estimate)
    state, _ = _State(offset=WINDOW).Advance(original)
    replay = replace(original, observed_at=repeated, estimate=replace(estimate, closed_at=repeated))
    assert state.Advance(replay) == (state, Transition.DUPLICATE), "same UTC instant classified as a revision"

    with pytest.raises(ValueError, match="UTC"):
        replace(original, observed_at=repeated.replace(fold=0))

    with pytest.raises(ValueError, match="UTC"):
        replace(estimate, closed_at=repeated.replace(fold=0))


def test_WrongAdaptiveEvidence() -> None:
    """Reject mismatched candle identity, unit, lookback, timezone and information cutoff."""

    state = _State(offset=WINDOW)
    valid = Estimate(ASSET, WINDOW, NOW, _Price("2"))
    sample = _Sample(0, "110")

    for invalid in (
        replace(valid, instrument=OTHER), replace(valid, closed_at=NOW + timedelta(seconds=1)),
        replace(valid, window=replace(WINDOW, count=10)), replace(valid, distance=Quotation(1, "USD")),
    ):
        with pytest.raises(ValueError):
            state.Advance(replace(sample, estimate=invalid))

    with pytest.raises(ValueError, match="UTC"):
        replace(valid, closed_at=NOW.replace(tzinfo=None))

    with pytest.raises(TypeError, match="instrument"):
        replace(valid, instrument=cast(InstrumentRef, None))


@pytest.mark.parametrize("value", ["0", "-1", "NaN", "Infinity", "100", "120"])
def test_InvalidPercent(value: str) -> None:
    """Reject non-finite, zero, negative and unbounded relative offsets."""

    with pytest.raises(ValueError, match="percent"):
        Percent(Decimal(value))


def test_InvalidPolicyAndObservations() -> None:
    """Reject nonpositive settings, ambiguous identities and impossible event metadata."""

    with pytest.raises(ValueError, match="count"):
        AdaptiveWindow(True, WINDOW.interval)

    with pytest.raises(ValueError, match="interval"):
        AdaptiveWindow(10, timedelta(0))

    with pytest.raises(ValueError, match="positive"):
        _State(offset=_Price("0"))

    with pytest.raises(TypeError, match="direction"):
        replace(_State(), direction=cast(Direction, "sell"))

    with pytest.raises(ValueError, match="sequence"):
        Sample(ASSET, -1, NOW, None)

    with pytest.raises(TypeError, match="instrument"):
        Sample(cast(InstrumentRef, None), 0, NOW, None)

    with pytest.raises(ValueError, match="UTC"):
        Sample(ASSET, 0, NOW.replace(tzinfo=None), None)

    with pytest.raises(ValueError, match="precision"):
        _State(offset=_Price("1e-80")).Advance(_Sample(0, "100"))


def test_TrailOwnsExactInstrumentScope() -> None:
    """Reject stateful shells and retain one detached identity in every checkpoint."""

    changing = _ChangingInstrument()

    with pytest.raises(TypeError, match="exact instrument"):
        TrailingState(changing, Direction.LONG, _Price("100"), _Price("0.25"), FIXED)

    original = InstrumentRef("synthetic", NativeIdentifier("symbol", "AAA"))
    sample = Sample(original, 1, NOW, _Price("110"))
    state = TrailingState(original, Direction.LONG, _Price("100"), _Price("0.25"), FIXED)
    object.__setattr__(original, "provider", "other")

    advanced, transition = state.Advance(sample)
    assert transition is Transition.ACTIVATE and advanced.instrument == ASSET
    assert advanced.last is not None and advanced.last.instrument == ASSET

    object.__setattr__(sample, "instrument", OTHER)

    with pytest.raises(ValueError, match="same instrument"):
        state.Advance(sample)


def test_InconsistentCheckpoints() -> None:
    """Withhold invalid restored stops even when all individual quotations are positive."""

    state, _ = _State().Advance(_Sample(0, "103"))

    for invalid in (
        {"last": None}, {"best": None}, {"best": _Price("102")}, {"triggered": True},
        {"stop": None, "triggered": True}, {"stop": _Price("100.01")}, {"stop": _Price("99")},
        {"stop": _Price("103")}, {"last": _Sample(1, "100")},
    ):
        with pytest.raises(ValueError):
            replace(state, **invalid)


@pytest.mark.parametrize(("direction", "price", "offset", "level", "early", "late"), [
    (Direction.LONG, "110", FIXED, "108", "109", "101"),
    (Direction.SHORT, "90", FIXED, "92", "91", "99"),
    (Direction.LONG, "110", Percent(Decimal(2)), "107.75", "109", "101"),
    (Direction.SHORT, "90", Percent(Decimal(2)), "92", "91", "99"),
])
def test_RestoreExactFixedLevel(
    direction: Direction, price: str, offset: Quotation | Percent, level: str, early: str, late: str,
) -> None:
    """A missing or altered level would change the first touch after restart."""

    state, _ = _State(direction, offset).Advance(_Sample(1, price))
    restored = replace(state)
    assert restored.stop == _Price(level), "restored stop lost the tick-rounded gap"
    assert restored.Advance(_Sample(2, level))[1] is Transition.TRIGGER, "restored stop missed an exact touch"

    for stop in (None, _Price(early), _Price(late)):
        with pytest.raises(ValueError, match="fixed"):
            replace(state, stop=stop)


@pytest.mark.parametrize(("direction", "price"), [(Direction.LONG, "101"), (Direction.SHORT, "99")])
def test_RestoreBeforeActivation(direction: Direction, price: str) -> None:
    """A break-even stop cannot exist before the fixed offset fits in the gain."""

    state, _ = _State(direction).Advance(_Sample(1, price))

    with pytest.raises(ValueError, match="fixed"):
        replace(state, stop=_Price("100"))
