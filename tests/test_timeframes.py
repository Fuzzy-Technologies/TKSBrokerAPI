"""Independent numerical, event and replay controls for aligned terminal forecasts."""

from dataclasses import replace
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from itertools import pairwise, permutations
from math import inf, nan
from statistics import mean
from sys import float_info
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tksbrokerapi import TradeRoutines
from tksbrokerapi.timeframes import (
    EstimateTargetReachabilityMulti,
    ObserveTarget,
    TargetEvents,
    Timeframe,
)

_ORIGIN = datetime(2026, 1, 2, 12, tzinfo=UTC)
_FAST = Timeframe((100, 103, 99, 104, 100, 102, 101), _ORIGIN, timedelta(minutes=5), 6)
_MEDIUM = Timeframe((96, 101, 100, 105, 97, 103), _ORIGIN, timedelta(minutes=15), 2)
_SLOW = Timeframe((115, 111, 114, 102, 105, 101), _ORIGIN, timedelta(minutes=30), 1)
_FRAMES = (_FAST, _MEDIUM, _SLOW)
_PATHS = ((100, 110, 105), (100, 103, 110), (100, 102, 105))


def test_ReleasedTwoSeriesBaselineIsIndependent() -> None:
    """Keep the original two-series result while opting in to a distinct linear pool."""

    baseline = TradeRoutines.EstimateTargetReachability(list(_FAST.closes), list(_MEDIUM.closes), 101, 105, 6, 2)
    pooled, label = EstimateTargetReachabilityMulti((_FAST, _MEDIUM), 101, 105)

    assert baseline[0] == pytest.approx(0.34622014211501373, abs=1e-12), "legacy Bayesian blend changed"
    assert baseline[1] == "Low", "legacy two-series winner changed"
    assert pooled == pytest.approx(0.40367292442710206, abs=1e-12), "unexpected aligned two-frame mixture"
    assert label == "Med", "pooled probability lost the historical fuzzy classification"


@pytest.mark.parametrize(("frame", "expected"), [
    (_FAST, 0.36875453626619115), (_MEDIUM, 0.436816986690919), (_SLOW, 0.15719846027029624),
])
def test_IndividualTail(frame: Timeframe, expected: float) -> None:
    """Use one unblended frame as a control for the drift and time scaling."""

    observed, _ = EstimateTargetReachabilityMulti([frame], 101, 105)

    assert observed == pytest.approx(expected, abs=1e-12), "per-frame terminal tail drifted"


@pytest.mark.parametrize(("ddof", "expected"), [
    (0, 0.26488714393710616), (1, 0.27987377372322014), (2, 0.29863576707472195),
])
def test_GlobalPoolIsPermutationInvariant(ddof: int, expected: float) -> None:
    """Check all six orders against independent sample variance and Gaussian tail controls."""

    estimates = {EstimateTargetReachabilityMulti(order, 101, 105, ddof=ddof) for order in permutations(_FRAMES)}

    assert len(estimates) == 1, "the same bars produced an order-dependent estimate"
    probability, label = estimates.pop()
    assert probability == pytest.approx(expected, abs=1e-12), "global weights or volatility correction changed"
    assert label == "Low", "the directional scale must label the pooled estimate once"


def test_FourFramesAndTargetMonotonicity() -> None:
    """A fourth aligned interval contributes once without changing the order of target tails."""

    extra = replace(_FAST, interval=timedelta(minutes=10), horizon_bars=3)
    frames = (*_FRAMES, extra)
    targets = (90, 99, 105, 110, 120)
    pooled = [EstimateTargetReachabilityMulti(frames, 101, target)[0] for target in targets]

    for target, estimate in zip(targets, pooled, strict=True):
        individual = [EstimateTargetReachabilityMulti([frame], 101, target)[0] for frame in frames]
        assert min(individual) < estimate < max(individual), "positive mixture weights lost convexity"

    assert all(left > right for left, right in pairwise(pooled)), "higher targets became more probable"
    assert pooled[2] != EstimateTargetReachabilityMulti(_FRAMES, 101, 105)[0], "fourth timeframe was ignored"


def test_TerminalAndTouchLabels() -> None:
    """Keep the owner-supplied equality and interim-touch controls separate."""

    labels = [ObserveTarget(path, 110, interval=_MEDIUM.interval, horizon=_FAST.horizon) for path in _PATHS]

    assert labels == [TargetEvents(False, True), TargetEvents(True, True), TargetEvents(False, False)], (
        "terminal calibration must have one positive label while observed touch has two"
    )
    initial = ObserveTarget((110, 105, 104), 110, interval=_MEDIUM.interval, horizon=_SLOW.horizon)
    assert initial == TargetEvents(False, True), "the sampled path must include the forecast origin"


def test_SignedCalibrationErrorAndBrierScore() -> None:
    """Freeze drift-sensitive diagnostics across seven thresholds and three synthetic outcomes."""

    errors = []

    for target in (95, 100, 101, 105, 110, 120, 125):
        probability, _ = EstimateTargetReachabilityMulti(_FRAMES, 100, target)

        for path in _PATHS:
            events = ObserveTarget(path, target, interval=_MEDIUM.interval, horizon=_FAST.horizon)
            errors.append(probability - events.terminal)

    # References use statistics.variance, scipy.stats.norm.sf and direct endpoint comparisons.
    assert mean(errors) == pytest.approx(-0.3314551629919874, abs=1e-12), "systematic forecast bias changed"
    assert mean(error**2 for error in errors) == pytest.approx(0.21761400608844672, abs=1e-12), (
        "Brier score drifted on the fixed terminal outcomes"
    )


@pytest.mark.parametrize(("changed", "reason"), [
    (replace(_MEDIUM, horizon_bars=3), "horizon"),
    (replace(_MEDIUM, interval=_MEDIUM.interval + timedelta(microseconds=1)), "horizon"),
    (replace(_MEDIUM, as_of=_ORIGIN + timedelta(seconds=1)), "origin"),
    (replace(_MEDIUM, interval=_FAST.interval, horizon_bars=_FAST.horizon_bars), "duplicate"),
])
def test_RejectIncoherentFrames(changed: Timeframe, reason: str) -> None:
    """Reject duplicate bars, stale origins and nearly equal elapsed horizons."""

    with pytest.raises(ValueError, match=reason):
        EstimateTargetReachabilityMulti((_FAST, changed), 101, 105)


def test_AlignZeroOffsetInRepeatedHour() -> None:
    """A local zero-offset fold and its UTC instant identify one forecast origin."""

    origin = datetime(2026, 10, 25, 1, tzinfo=UTC)
    london = origin.astimezone(ZoneInfo("Europe/London"))
    fast = replace(_FAST, as_of=origin)
    medium = replace(_MEDIUM, as_of=london)

    assert london.fold == 1 and medium.as_of == origin, "the repeated hour lost its UTC instant"
    assert EstimateTargetReachabilityMulti((fast, medium), 101, 105) == EstimateTargetReachabilityMulti(
        (_FAST, _MEDIUM), 101, 105
    ), "the same instant split aligned horizons"

    with pytest.raises(ValueError, match="UTC"):
        replace(_MEDIUM, as_of=london.replace(fold=0))


@pytest.mark.parametrize("changes", [
    {"as_of": _ORIGIN.replace(tzinfo=None)}, {"as_of": _ORIGIN.astimezone(timezone(timedelta(hours=3)))},
    {"interval": 300}, {"interval": timedelta(0)}, {"interval": -_FAST.interval},
    {"horizon_bars": 0}, {"horizon_bars": -1}, {"horizon_bars": 1.5}, {"horizon_bars": True},
    {"horizon_bars": 10**100}, {"closes": []}, {"closes": [1, 2, 3, 4]}, {"closes": (1,)},
])
def test_InvalidSeriesContract(changes: dict[str, Any]) -> None:
    """A frame must be immutable and have a positive representable horizon."""

    with pytest.raises(ValueError):
        replace(_FAST, **changes)


def test_RejectStatefulFrameAndTimeUnitSubclasses() -> None:
    """Validate and consume one exact immutable frame instead of a changing shell."""

    class ChangingFrame(Timeframe):
        reads = 0

        def __getattribute__(self, name: str) -> Any:
            if name == "horizon_bars":
                type(self).reads += 1
                return 2 if type(self).reads == 1 else 200

            return super().__getattribute__(name)

    class DurationSubclass(timedelta):
        pass

    class DatetimeSubclass(datetime):
        pass

    class ChangingZone(tzinfo):
        reads = 0

        def utcoffset(self, value: datetime | None) -> timedelta:
            type(self).reads += 1
            return timedelta(0) if type(self).reads == 1 else timedelta(hours=1)

        def dst(self, value: datetime | None) -> timedelta:
            return timedelta(0)

    changing = ChangingFrame(_MEDIUM.closes, _ORIGIN, _MEDIUM.interval, _MEDIUM.horizon_bars)
    ChangingFrame.reads = 0

    with pytest.raises(ValueError, match="Timeframe"):
        EstimateTargetReachabilityMulti((_FAST, changing), 101, 105)

    assert ChangingFrame.reads == 0, "a rejected frame shell was consumed"

    with pytest.raises(ValueError, match="duration"):
        ObserveTarget(_PATHS[0], 110, interval=DurationSubclass(minutes=15), horizon=_FAST.horizon)

    with pytest.raises(ValueError, match="UTC"):
        replace(_MEDIUM, as_of=DatetimeSubclass(2026, 1, 2, 12, tzinfo=UTC))

    with pytest.raises(ValueError, match="standard time zone"):
        replace(_MEDIUM, as_of=datetime(2026, 1, 2, 12, tzinfo=ChangingZone()))

    assert ChangingZone.reads == 0, "an unsupported mutable time zone was queried"


def test_RevalidateMutatedExactFrame() -> None:
    """Object-level mutation cannot bypass the original immutable-frame checks."""

    mutated = replace(_MEDIUM)
    object.__setattr__(mutated, "horizon_bars", True)

    with pytest.raises(ValueError, match="positive integer"):
        EstimateTargetReachabilityMulti((_FAST, mutated), 101, 105)


@pytest.mark.parametrize("price", [0, -1, nan, inf, -inf, True, "100", None, 2**53 + 1, 10**400])
def test_InvalidPricesCannotBecomeZeroProbability(price: Any) -> None:
    """Reject non-observations in historical, spot, target and calibration inputs."""

    with pytest.raises(ValueError, match="price"):
        replace(_FAST, closes=(99, price, 101, 100))

    with pytest.raises(ValueError, match="price"):
        EstimateTargetReachabilityMulti(_FRAMES, price, 105)

    with pytest.raises(ValueError, match="price"):
        EstimateTargetReachabilityMulti(_FRAMES, 101, price)

    with pytest.raises(ValueError, match="price"):
        ObserveTarget((100, price, 105), 110, interval=_MEDIUM.interval, horizon=_FAST.horizon)


@pytest.mark.parametrize("ddof", [-1, True, 1.5, 5])
def test_InvalidDegreesOfFreedom(ddof: Any) -> None:
    """Never drop a timeframe whose sample is too short for the requested correction."""

    with pytest.raises(ValueError, match="ddof"):
        EstimateTargetReachabilityMulti(_FRAMES, 101, 105, ddof=ddof)


@pytest.mark.parametrize("closes", [(100, 100, 100, 100), (1, 2, 4, 8)])
def test_ConstantReturnsAreDegenerate(closes: tuple[int, ...]) -> None:
    """Constant log returns cannot supply a finite inverse volatility weight."""

    with pytest.raises(ValueError, match="volatility"):
        EstimateTargetReachabilityMulti((_FAST, replace(_MEDIUM, closes=closes)), 101, 105)


@pytest.mark.parametrize("frames", [(), (_FAST, 1)])
def test_MissingTimeframes(frames: Any) -> None:
    """Fail before any inference if the required timeframe data is missing."""

    with pytest.raises(ValueError, match="Timeframe"):
        EstimateTargetReachabilityMulti(frames, 101, 105)


@pytest.mark.parametrize(("frames", "path"), [
    (set(_FRAMES), set(_PATHS[0])), (dict.fromkeys(_FRAMES), dict.fromkeys(_PATHS[0])),
    (iter(_FRAMES), iter(_PATHS[0])), ("123", "123"), (b"dni", b"dni"),
    (bytearray(b"dni"), bytearray(b"dni")), (memoryview(b"dni"), memoryview(b"dni")), (None, None),
])
def test_RejectNonSeriesInputs(frames: Any, path: Any) -> None:
    """Prevent accidental labels from mapping keys, arbitrary iteration or raw byte codes."""

    with pytest.raises(ValueError, match="sequence"):
        EstimateTargetReachabilityMulti(frames, 101, 105)

    with pytest.raises(ValueError, match="sequence"):
        ObserveTarget(path, 110, interval=_MEDIUM.interval, horizon=_FAST.horizon)


@pytest.mark.parametrize(("path", "horizon"), [
    ((), _FAST.horizon), ((100, 110), _FAST.horizon), ((100, 110, 105, 115), _FAST.horizon),
    ((100, 110, 105), _FAST.horizon + timedelta(microseconds=1)), ((100,), timedelta(0)),
])
def test_RejectMisalignedOutcome(path: tuple[int, ...], horizon: timedelta) -> None:
    """Neither truncated nor future-extended paths may enter the terminal labels."""

    with pytest.raises(ValueError):
        ObserveTarget(path, 110, interval=_MEDIUM.interval, horizon=horizon)


def test_ExtremeFiniteRatiosAndTailPrecision() -> None:
    """Preserve finite log differences and small tails beyond one minus CDF precision."""

    lower = EstimateTargetReachabilityMulti(_FRAMES, float_info.max, float_info.min)
    upper = EstimateTargetReachabilityMulti(_FRAMES, float_info.min, float_info.max)
    tail, _ = EstimateTargetReachabilityMulti(_FRAMES, 101, 300)

    assert lower == (1, "Max") and upper == (0, "Min"), "extreme finite ratios lost their tail direction"
    assert 0 < tail < 1e-18, "subtraction from one erased a representable tail"
