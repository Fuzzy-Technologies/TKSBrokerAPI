"""Independent numerical, event and replay controls for aligned price forecasts."""

from dataclasses import asdict, fields, replace
from datetime import UTC, datetime, timedelta, timezone, tzinfo
from inspect import Signature, signature
from itertools import accumulate, pairwise, permutations
from math import erfc, exp, inf, log, nan, nextafter, pi, sqrt, ulp
from pickle import dumps, loads
from random import Random
from statistics import mean, pvariance, variance
from sys import float_info
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from tksbrokerapi import TradeRoutines
from tksbrokerapi.timeframes import (
    EstimateFirstPassageProbability,
    EstimateTargetReachabilityMulti,
    FirstPassageObservation,
    ObserveFirstPassage,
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


def test_FirstPassageIsSeparateFromTerminalProbability() -> None:
    """Keep the opt-in continuous barrier event above its matching terminal tail."""

    estimate = EstimateFirstPassageProbability(
        _FRAMES, 101, 105, price_unit="RUB/share", direction="above", model="drifted-log-brownian",
    )
    terminal = EstimateTargetReachabilityMulti(_FRAMES, 101, 105)[0]

    assert estimate.probability is not None and terminal <= estimate.probability <= 1
    assert estimate.reason is None
    assert estimate.threshold == 105 and estimate.price_unit == "RUB/share"
    assert estimate.direction == "above" and estimate.inclusive and estimate.include_origin
    assert estimate.origin == _ORIGIN and estimate.horizon == _FAST.horizon
    assert estimate.coverage == 1 and "continuous" in estimate.observation_basis


def test_FirstPassageMatchesIndependentBrownianBridgeOracle() -> None:
    """Compare a held-out path event with a seeded endpoint-plus-bridge simulation."""

    frame = _FAST
    estimate = EstimateFirstPassageProbability(
        (frame,), 101, 105, price_unit="RUB/share", direction="above",
        model="drifted-log-brownian", ddof=2,
    )
    returns = [log(new / old) for old, new in pairwise(frame.closes)]
    average = sum(returns) / len(returns)
    variance = sum((value - average) ** 2 for value in returns) / (len(returns) - 2)
    drift = average - variance / 2
    deviation = sqrt(variance)
    barrier = log(105 / 101)
    random = Random(657)
    paths = 40_000
    touched = 0

    for _ in range(paths):
        previous = 0.0
        hit = False

        for _ in range(frame.horizon_bars):
            current = previous + drift + deviation * random.gauss(0, 1)

            if current >= barrier or (
                not hit and random.random() < exp(-2 * (barrier - previous) * (barrier - current) / variance)
            ):
                hit = True

            previous = current

        touched += hit

    oracle = touched / paths

    assert estimate.probability is not None
    assert estimate.probability == pytest.approx(oracle, abs=0.01), "closed form disagrees with bridge oracle"


def test_FirstPassageDirectionsAndFrameOrder() -> None:
    """Support a lower barrier and keep both directional pools permutation invariant."""

    for direction, target in (("above", 105), ("below", 95)):
        estimates = {
            EstimateFirstPassageProbability(
                order, 101, target, price_unit="RUB/share", direction=direction,
                model="drifted-log-brownian",
            ).probability
            for order in permutations(_FRAMES)
        }

        assert len(estimates) == 1, f"{direction} first-passage estimate depends on frame order"
        probability = estimates.pop()
        assert probability is not None and 0 <= probability <= 1


def test_FirstPassageBoundaryAndExtremeTailStayFinite() -> None:
    """Keep the origin policy explicit and avoid overflow in a remote barrier tail."""

    at_origin = EstimateFirstPassageProbability(
        _FRAMES, 105, 105, price_unit="RUB/share", direction="above",
        model="drifted-log-brownian", inclusive=True, include_origin=True,
    )
    excluded = EstimateFirstPassageProbability(
        _FRAMES, 105, 105, price_unit="RUB/share", direction="above",
        model="drifted-log-brownian", inclusive=False, include_origin=False,
    )
    remote = EstimateFirstPassageProbability(
        _FRAMES, float_info.min, float_info.max, price_unit="RUB/share", direction="above",
        model="drifted-log-brownian",
    )

    assert at_origin.probability == 1 and at_origin.include_origin
    assert excluded.probability == 1 and not excluded.inclusive and not excluded.include_origin
    assert remote.probability is not None and 0 <= remote.probability <= 1


@pytest.mark.parametrize(("path", "kwargs", "terminal", "touched"), [
    ((100, 106, 102), {}, False, True),
    ((100, 102, 105), {}, True, True),
    ((100, 102, 105), {"inclusive": False}, False, False),
    ((100, 94, 96), {"direction": "below"}, False, True),
    ((105, 104, 103), {}, False, True),
    ((105, 104, 103), {"include_origin": False}, False, False),
])
def test_ObservedFirstPassageLabels(
    path: tuple[int, ...], kwargs: dict[str, Any], terminal: bool, touched: bool,
) -> None:
    """Separate interim touches, endpoint events, direction, equality and origin inclusion."""

    options = {"direction": "above", "inclusive": True, "include_origin": True, **kwargs}
    observed = ObserveFirstPassage(
        path, 95 if options["direction"] == "below" else 105, price_unit="RUB/share",
        origin=_ORIGIN, interval=timedelta(minutes=15), horizon=_FAST.horizon, **options,
    )

    assert observed.terminal is terminal and observed.touched is touched
    assert observed.coverage == 1 and observed.reason is None
    assert observed.origin == _ORIGIN and observed.observation_basis == "sampled closes"


def test_MissingObservationDoesNotBecomeNegativeTouch() -> None:
    """Keep an unseen interval unknown even when the terminal close is below the upper barrier."""

    observed = ObserveFirstPassage(
        (100, None, 102), 105, price_unit="RUB/share", direction="above", origin=_ORIGIN,
        interval=timedelta(minutes=15), horizon=_FAST.horizon,
    )

    assert observed == FirstPassageObservation(
        terminal=False, touched=None, reason="missing sampled observations leave touch unknown",
        threshold=105.0, price_unit="RUB/share", direction="above", inclusive=True,
        include_origin=True, origin=_ORIGIN, horizon=_FAST.horizon,
        observation_basis="sampled closes", coverage=2 / 3,
    )


@pytest.mark.parametrize("changes", [
    {"path": (100, 102)}, {"path": (100, nan, 102)}, {"price_unit": " rub"},
    {"direction": "either"}, {"origin": _ORIGIN.replace(tzinfo=None)},
    {"interval": timedelta(0)}, {"inclusive": 1}, {"include_origin": 0},
])
def test_InvalidObservedFirstPassageContract(changes: dict[str, Any]) -> None:
    """Reject malformed sampled paths and event declarations instead of inventing labels."""

    options = {
        "path": (100, 101, 102), "target_price": 105, "price_unit": "RUB/share",
        "direction": "above", "origin": _ORIGIN, "interval": timedelta(minutes=15),
        "horizon": _FAST.horizon, "inclusive": True, "include_origin": True, **changes,
    }

    with pytest.raises(ValueError):
        ObserveFirstPassage(**options)


def test_UnavailableFirstPassageIsNotZeroOrTerminalFallback() -> None:
    """Return explicit unavailable evidence for unsupported or degenerate models."""

    unsupported = EstimateFirstPassageProbability(
        _FRAMES, 101, 105, price_unit="RUB/share", direction="above", model="jump-diffusion",
    )
    constant = replace(_FAST, closes=(1, 2, 4, 8))
    insufficient = EstimateFirstPassageProbability(
        (constant,), 101, 105, price_unit="RUB/share", direction="above", model="drifted-log-brownian",
    )

    assert unsupported.probability is None and unsupported.reason == "unsupported first-passage model: jump-diffusion"
    assert unsupported.coverage == 0 and unsupported.observation_basis.endswith("no path model evaluated")
    assert insufficient.probability is None and "volatility" in insufficient.reason
    assert insufficient.coverage == 0 and insufficient.observation_basis.endswith("no path model evaluated")


@pytest.mark.parametrize("changes", [
    {"price_unit": ""}, {"price_unit": " RUB"}, {"direction": "up"}, {"model": ""},
    {"inclusive": 1}, {"include_origin": 0}, {"ddof": True},
])
def test_InvalidFirstPassageContract(changes: dict[str, Any]) -> None:
    """Reject ambiguous event and unit declarations before model evaluation."""

    options = {
        "price_unit": "RUB/share", "direction": "above", "model": "drifted-log-brownian",
        "inclusive": True, "include_origin": True, "ddof": 2, **changes,
    }

    with pytest.raises(ValueError):
        EstimateFirstPassageProbability(_FRAMES, 101, 105, **options)


def _PassageDensityIntegral(distance: float, drift: float, deviation: float) -> float:
    """Integrate the normalized first-passage-time density over one forecast horizon."""

    barrier = distance / deviation
    trend = drift / deviation
    steps = 4096

    def Density(time: float) -> float:
        """Evaluate the barrier-arrival density after rescaling time to the unit interval."""

        return barrier * exp(-((barrier - trend * time) ** 2) / (2 * time)) / sqrt(2 * pi * time**3)

    odd = sum(Density(index / steps) for index in range(1, steps, 2))
    even = sum(Density(index / steps) for index in range(2, steps, 2))

    return (Density(1) + 4 * odd + 2 * even) / (3 * steps)


def _TwoReturnFrame(mean_log_return: float, volatility: float, bars: int) -> Timeframe:
    """Make a short history with prescribed population moments up to float rounding."""

    closes = (1.0, exp(mean_log_return + volatility), exp(2 * mean_log_return))

    return Timeframe(closes, _ORIGIN, timedelta(hours=12 // bars), bars)


def _SampledTouchFrequency(direction: str, target: int, steps: int, *, inclusive: bool = True) -> float:
    """Count eligible sampled touches on four equally likely paths with known outcomes."""

    paths = ((100, 106, 111), (100, 104, 106), (100, 94, 89), (100, 96, 94))
    interval = timedelta(minutes=5)
    observations = [
        ObserveFirstPassage(
            path[:steps + 1], target, price_unit="RUB/share", direction=direction, origin=_ORIGIN,
            interval=interval, horizon=steps * interval, inclusive=inclusive,
        )
        for path in paths
    ]

    assert all(item.coverage == 1 and item.touched is not None for item in observations), (
        "every path must have complete evidence before counting outcomes"
    )

    return sum(item.touched is True for item in observations) / len(paths)


@pytest.mark.parametrize(("direction", "sign"), [("above", 1), ("below", -1)])
def test_ObservedFirstPassageHorizonMonotonicity(direction: str, sign: int) -> None:
    """Count exact increases and plateaus when the same sampled paths gain one observation."""

    probabilities = tuple(_SampledTouchFrequency(direction, 100 + 5 * sign, step) for step in (1, 2))
    plateau = tuple(_SampledTouchFrequency(direction, 100 + 3 * sign, step) for step in (1, 2))
    boundary = tuple(_SampledTouchFrequency(direction, 100 + 6 * sign, step) for step in (1, 2))
    strict = tuple(_SampledTouchFrequency(direction, 100 + 6 * sign, step, inclusive=False) for step in (1, 2))

    assert probabilities == (1 / 4, 1 / 2), "the second observation adds exactly one qualifying path"
    assert plateau == (1 / 2, 1 / 2), "the nearer target has already been reached on both qualifying paths"
    assert boundary == (1 / 4, 1 / 2) and strict == (0, 1 / 4), "strict touching excludes equality at either endpoint"


@pytest.mark.parametrize(("direction", "sign"), [("above", 1), ("below", -1)])
def test_ObservedFirstPassageDistanceMonotonicity(direction: str, sign: int) -> None:
    """Count exact decreases and plateaus as the barrier moves farther on a fixed grid."""

    probabilities = tuple(_SampledTouchFrequency(direction, 100 + distance * sign, 2) for distance in (3, 5, 10, 15))
    boundary = _SampledTouchFrequency(direction, 100 + 11 * sign, 2)
    strict = _SampledTouchFrequency(direction, 100 + 11 * sign, 2, inclusive=False)

    assert probabilities == (1 / 2, 1 / 2, 1 / 4, 0), "moving the barrier farther cannot add qualifying paths"
    assert boundary == 1 / 4 and strict == 0, "the farthest observed close qualifies only at the inclusive boundary"


@pytest.mark.parametrize(("direction", "sign"), [("above", 1), ("below", -1)])
@pytest.mark.parametrize(("drift", "volatility"), [
    pytest.param(0.008, 0.03, id="positive-drift"),
    pytest.param(0.0, 0.03, id="zero-drift"),
    pytest.param(-0.008, 0.03, id="negative-drift"),
    pytest.param(0.0, 2.0, id="exact-zero-drift"),
])
def test_FirstPassageModelHorizonAndDistanceMonotonicity(
    direction: str, sign: int, drift: float, volatility: float,
) -> None:
    """Check unrounded modeled probabilities on nested horizons and at ordered barriers."""

    spot = 100
    frame = _TwoReturnFrame(drift + volatility**2 / 2, volatility, 6)
    horizons = tuple(replace(frame, horizon_bars=bars) for bars in (1, 2, 6))
    targets = tuple(spot * exp(sign * distance * (volatility / 0.03)) for distance in (0.02, 0.05, 0.12))

    if volatility == 2.0:
        # With log returns 4 and 0, the population variance is 4 and the drift is exactly 2 - 4/2.
        returns = [log(new / old) for old, new in pairwise(frame.closes)]
        assert returns == [4.0, 0.0], "the exact-zero-drift history lost its prescribed returns"

    def Probability(window: Timeframe, target: float) -> float:
        """Return a forecast only after the fit is available at the requested window."""

        estimate = EstimateFirstPassageProbability(
            (window,), spot, target, price_unit="RUB/share", direction=direction, model="drifted-log-brownian", ddof=0,
        )

        assert estimate.probability is not None and estimate.coverage == 1, f"unavailable forecast: {estimate.reason}"

        return estimate.probability

    by_horizon = tuple(Probability(window, targets[1]) for window in horizons)
    by_distance = tuple(Probability(horizons[-1], target) for target in targets)

    assert 0 < by_horizon[0] < by_horizon[1] < by_horizon[2] < 1, "nested windows must increase the modeled touch odds"
    assert 1 > by_distance[0] > by_distance[1] > by_distance[2] > 0, "farther targets must lower the modeled touch odds"
    assert all(Probability(window, spot) == 1 for window in horizons), "a qualifying origin settles each horizon equally"


@pytest.mark.parametrize(("direction", "target", "ddof"), [("above", 115, 2), ("below", 90, 1)])
def test_FirstPassagePoolMatchesArrivalDensity(direction: str, target: int, ddof: int) -> None:
    """Verify drift orientation, elapsed horizon and weights through arrival-time integration."""

    spot = 101
    distance = abs(log(target / spot))
    orientation = 1 if direction == "above" else -1
    hit_terms = []
    terminal_terms = []
    weights = []

    for frame in _FRAMES:
        returns = [log(new / old) for old, new in pairwise(frame.closes)]
        sample_variance = variance(returns) * (len(returns) - 1) / (len(returns) - ddof)
        drift = orientation * (mean(returns) - sample_variance / 2) * frame.horizon_bars
        deviation = sqrt(sample_variance * frame.horizon_bars)
        hit_terms.append(_PassageDensityIntegral(distance, drift, deviation) / deviation)
        terminal_terms.append(erfc((distance - drift) / (deviation * sqrt(2))) / (2 * deviation))
        weights.append(1 / deviation)

    expected_touch = sum(hit_terms) / sum(weights)
    expected_terminal = sum(terminal_terms) / sum(weights)
    actual_touch = EstimateFirstPassageProbability(
        _FRAMES, spot, target, price_unit="RUB/share", direction=direction, model="drifted-log-brownian", ddof=ddof,
    ).probability

    assert expected_touch > expected_terminal, "the density integral must include paths ending short of the barrier"
    assert actual_touch == pytest.approx(expected_touch, rel=5e-10, abs=0), (
        "the aligned pool disagrees with arrival density"
    )


@pytest.mark.parametrize(("drift", "volatility", "distance"), [
    pytest.param(0.02, 0.002, 0.24, id="positive-reflection-argument"),
    pytest.param(-0.018, 0.008, 0.11, id="negative-reflection-argument"),
])
def test_FirstPassageLowVolatilityMatchesDensity(drift: float, volatility: float, distance: float) -> None:
    """Verify stable high drift-to-volatility ratios on a small completed history."""

    frame = _TwoReturnFrame(drift + volatility**2 / 2, volatility, 12)
    returns = [log(new) - log(old) for old, new in pairwise(frame.closes)]
    sample_variance = pvariance(returns)
    expected = _PassageDensityIntegral(
        distance, (mean(returns) - sample_variance / 2) * 12, sqrt(sample_variance * 12),
    )
    actual = EstimateFirstPassageProbability(
        (frame,), 1, exp(distance), price_unit="RUB/share", direction="above", model="drifted-log-brownian", ddof=0,
    ).probability

    assert actual == pytest.approx(expected, rel=5e-10, abs=0), "the drifted barrier tail disagrees with arrival density"


@pytest.mark.parametrize(("z_values", "expected_ulps"), [
    pytest.param((38.46,), 3, id="round-once"),
    pytest.param((38.49,), 1, id="smallest-positive"),
    pytest.param((38.52, 38.48), 1, id="pool-before-rounding"),
])
def test_FirstPassagePreservesSubnormalTails(z_values: tuple[float, ...], expected_ulps: int) -> None:
    """Preserve a correctly rounded positive probability at the binary64 underflow boundary."""

    distance = 0.19
    frames = []

    for bars, z in enumerate(z_values, start=1):
        sigma = distance / (z * sqrt(bars))
        frames.append(_TwoReturnFrame(sigma**2 / 2, sigma, bars))

    # High-precision zero-drift Gaussian tails give hit probabilities of
    # 1.3140e-323, 4.1398e-324 and 3.6926e-324 for the weighted pair. Their
    # distances from rounding boundaries dwarf the effect of binary64 closes.
    actual = EstimateFirstPassageProbability(
        frames, 1, exp(distance), price_unit="RUB/share", direction="above", model="drifted-log-brownian", ddof=0,
    ).probability

    assert actual == expected_ulps * ulp(0.0), "the representable tail was rounded before summing its contributions"


@pytest.mark.parametrize(("direction", "seed", "targets"), [
    pytest.param("above", 65721, (105, 109), id="above-65721"),
    pytest.param("below", 65722, (95, 91), id="below-65722"),
])
def test_FirstPassageSyntheticHoldoutCalibration(direction: str, seed: int, targets: tuple[int, int]) -> None:
    """Score forecasts on independent paths with sampled continuous segment maxima."""

    drift, sigma = 0.002, 0.018
    horizon, path_count = 6, 10_000
    orientation = 1 if direction == "above" else -1
    train = Random(65720)
    training = tuple(accumulate((train.gauss(drift + sigma**2 / 2, sigma) for _ in range(16_000)), initial=0.0))
    history = tuple(100 * exp(value - training[-1]) for value in training)
    frame = Timeframe(history, _ORIGIN, timedelta(minutes=5), horizon)
    thresholds = tuple(orientation * log(target / 100) for target in targets)
    touched = [0, 0]
    terminal = [0, 0]
    holdout = Random(seed)

    for _ in range(path_count):
        previous = maximum = 0.0

        for _ in range(horizon):
            current = previous + orientation * holdout.gauss(drift, sigma)
            # Invert the conditional bridge maximum distribution given both endpoints.
            uniform = 1 - holdout.random()
            bridge_maximum = (previous + current + sqrt((current - previous)**2 - 2 * sigma**2 * log(uniform))) / 2
            maximum = max(maximum, bridge_maximum)
            previous = current

        for index, threshold in enumerate(thresholds):
            touched[index] += maximum > threshold
            terminal[index] += previous > threshold

    for index, target in enumerate(targets):
        forecast = EstimateFirstPassageProbability(
            (frame,), 100, target, price_unit="RUB/share", direction=direction, model="drifted-log-brownian",
            inclusive=False, include_origin=False,
        ).probability
        rate = touched[index] / path_count
        terminal_rate = terminal[index] / path_count
        tolerance = 0.008 + 4 * sqrt(rate * (1 - rate) / path_count)

        assert forecast is not None, "the complete synthetic historical sample should identify the diffusion"
        assert touched[index] > terminal[index], "the coupled path oracle did not observe a nonterminal touch"
        assert forecast == pytest.approx(rate, abs=tolerance, rel=0), "forecast calibration failed on independent paths"

        brier = rate * (1 - forecast)**2 + (1 - rate) * forecast**2
        terminal_brier = rate * (1 - terminal_rate)**2 + (1 - rate) * terminal_rate**2

        assert brier < terminal_brier, "using the terminal frequency should degrade continuous-touch scoring"


@pytest.mark.parametrize(("path", "include_origin", "terminal", "touch", "coverage"), [
    ((100, None, 106), True, True, True, 2 / 3),
    ((100, 106, None), True, None, True, 2 / 3),
    ((100, 104, None), True, None, None, 2 / 3),
    ((None, 104, 102), True, False, None, 2 / 3),
    ((None, 104, 102), False, False, False, 1),
    ((None, None, None), False, None, None, 0),
])
def test_FirstPassageRetainsObservedTouchWithIncompleteSamples(
    path: tuple[int | None, ...], include_origin: bool, terminal: bool | None, touch: bool | None, coverage: float,
) -> None:
    """Track positive evidence, unknown endpoints and relevant-sample coverage independently."""

    observed = ObserveFirstPassage(
        path, 105, price_unit="RUB/share", direction="above", origin=_ORIGIN, interval=_MEDIUM.interval,
        horizon=_MEDIUM.horizon, include_origin=include_origin,
    )

    assert observed.terminal is terminal, "the terminal label must depend only on the final sample"
    assert observed.touched is touch, "a missing observation must neither hide a known touch nor count as a miss"
    assert observed.coverage == coverage, "coverage must count only relevant samples"
    assert (observed.reason is None) is (touch is not None), "only an unknown touch requires a reason"


def test_FirstPassageObservationRequiresRepresentableEndpoint() -> None:
    """Accept an exact endpoint at datetime.max and reject an unrepresentable endpoint."""

    interval = timedelta(microseconds=1)
    horizon = 2 * interval
    latest = datetime.max.replace(tzinfo=UTC)
    options: dict[str, Any] = {
        "price_unit": "RUB/share", "direction": "above", "interval": interval, "horizon": horizon,
    }
    valid = ObserveFirstPassage((100, 103, 105), 105, origin=latest - horizon, **options)

    assert valid.touched is True and valid.terminal is True, "the latest representable endpoint lost its touch"

    with pytest.raises(ValueError, match="endpoint"):
        ObserveFirstPassage((100, 103, 105), 105, origin=latest - interval, **options)


@pytest.mark.parametrize(("frames", "current", "target", "reason"), [
    ((_FAST, replace(_MEDIUM, horizon_bars=3)), 101, 100, "horizon"),
    ((_FAST, replace(_MEDIUM, as_of=_ORIGIN + timedelta(seconds=1))), 101, 100, "origin"),
    ((_FAST, _FAST), 101, 100, "duplicate"),
    (_FRAMES, True, 100, "price"),
    (_FRAMES, 101, inf, "price"),
])
def test_FirstPassageValidatesBeforeAvailabilityShortcuts(
    frames: tuple[Timeframe, ...], current: float, target: float, reason: str,
) -> None:
    """Malformed inputs must fail even when the origin qualifies or the model is unsupported."""

    for model in ("drifted-log-brownian", "jump-diffusion"):
        with pytest.raises(ValueError, match=reason):
            EstimateFirstPassageProbability(
                frames, current, target, price_unit="RUB/share", direction="above", model=model,
            )


def test_FirstPassageRequiresEveryAlignedHistory() -> None:
    """A low-resolution frame with too few completed returns cannot be dropped from the pool."""

    sparse = replace(_SLOW, closes=(100, 102, 101))
    result = EstimateFirstPassageProbability(
        (_FAST, sparse), 101, 105, price_unit="RUB/share", direction="above", model="drifted-log-brownian",
    )

    assert result.probability is None and result.coverage == 0, "an unsupported frame was silently dropped"
    assert result.reason and "ddof" in result.reason, "unavailability must identify insufficient return evidence"


@pytest.mark.parametrize("count", [255, 256, 257])
@pytest.mark.parametrize("pattern", [
    pytest.param((100.0, 101.5, 99.0, 106.25, 103.0, 97.0, 104.25), id="float"),
    pytest.param((100, 101.5, 99, 106.25, 103, 97, 104.25), id="mixed"),
])
def test_FirstPassageLongHistoryMatchesScalarReference(count: int, pattern: tuple[float, ...]) -> None:
    """Use scalar moments and an arrival-time integral across the bulk cutoff."""

    closes = (pattern * count)[:count]
    frame = replace(_FAST, closes=closes)
    returns = [log(new / old) for old, new in pairwise(closes)]
    variance_ddof_two = variance(returns) * (count - 2) / (count - 3)
    drift = (mean(returns) - variance_ddof_two / 2) * frame.horizon_bars
    deviation = sqrt(variance_ddof_two * frame.horizon_bars)
    expected = _PassageDensityIntegral(log(113 / 101), drift, deviation)
    actual = EstimateFirstPassageProbability(
        (frame,), 101, 113, price_unit="RUB/share", direction="above", model="drifted-log-brownian",
    ).probability

    assert actual == pytest.approx(expected, rel=5e-10, abs=0), "bulk analysis changed the expected scalar probability"


@pytest.mark.parametrize(("bad_price", "diagnostic"), [
    pytest.param(nan, "finite positive", id="nan"),
    pytest.param(True, "finite positive", id="boolean"),
    pytest.param(2**53 + 1, "exactly representable", id="inexact-int"),
    pytest.param(10**400, "finite positive", id="oversized-int"),
])
def test_FirstPassageRejectsInvalidBulkPrice(bad_price: float, diagnostic: str) -> None:
    """Revalidate the whole immutable-frame snapshot before estimating an origin touch."""

    frame = replace(_FAST, closes=(100.0, 103.0) * 128 + (102.0,))
    object.__setattr__(frame, "closes", frame.closes[:-1] + (bad_price,))

    with pytest.raises(ValueError, match=diagnostic):
        EstimateFirstPassageProbability(
            (frame,), 101, 100, price_unit="RUB/share", direction="above", model="drifted-log-brownian",
        )


def test_FirstPassageBulkPreservesOriginAndVolatilityChecks() -> None:
    """Reject misaligned bulk frames and distinguish a flat history from a zero probability."""

    frame = replace(_FAST, closes=(100.0,) * 257)
    misaligned = replace(_MEDIUM, as_of=_ORIGIN + timedelta(seconds=1))
    options: dict[str, Any] = {"price_unit": "RUB/share", "direction": "above", "model": "drifted-log-brownian"}

    with pytest.raises(ValueError, match="origin"):
        EstimateFirstPassageProbability((frame, misaligned), 101, 105, **options)

    unavailable = EstimateFirstPassageProbability((frame, _MEDIUM), 101, 105, **options)

    assert unavailable.probability is None and unavailable.coverage == 0, "flat bulk history became a valid forecast"
    assert unavailable.reason and "volatility" in unavailable.reason, "the flat history must explain unavailability"


@pytest.mark.parametrize("large_close", [
    pytest.param(float_info.max, id="ratio-overflow-and-underflow"),
    pytest.param(2**53 + 2, id="large-exact-integer"),
])
def test_FirstPassageBulkHandlesExtremeValidRatios(large_close: float) -> None:
    """Retain finite moments when price division overflows or an exact integer needs scalar validation."""

    closes = (100.0, 103.0) * 127 + (float_info.min, large_close, 101.0)
    frame = replace(_FAST, closes=closes)
    returns = [log(new) - log(old) for old, new in pairwise(closes)]
    sample_variance = pvariance(returns)
    bar_drift = mean(returns) - sample_variance / 2
    drift = bar_drift * frame.horizon_bars
    deviation = sqrt(sample_variance * frame.horizon_bars)
    distance = log(205 / 101)
    terminal = erfc((distance - drift) / (deviation * sqrt(2))) / 2
    reflected = exp(2 * bar_drift * distance / sample_variance) * erfc((distance + drift) / (deviation * sqrt(2))) / 2
    expected = terminal + reflected
    actual = EstimateFirstPassageProbability(
        (frame,), 101, 205, price_unit="RUB/share", direction="above", model="drifted-log-brownian", ddof=0,
    ).probability

    assert actual == pytest.approx(expected, rel=5e-13, abs=0), "extreme valid quotes corrupted the scalar fallback"


def test_FirstPassageBulkRetainsAdjacentPriceChanges() -> None:
    """Preserve one-ulp returns and barrier distance in an otherwise nearly flat history."""

    spot = float(2**20)
    target = nextafter(spot, inf)
    frame = replace(_SLOW, closes=(spot, target) * 128 + (spot,))
    actual = EstimateFirstPassageProbability(
        (frame,), spot, target, price_unit="RUB/share", direction="above", model="drifted-log-brownian", ddof=0,
    ).probability

    # Alternating ±log(target / spot) returns have zero mean and a unit
    # standardized distance, with an effective drift below working precision.
    assert actual == pytest.approx(erfc(1 / sqrt(2)), rel=5e-14, abs=0), "adjacent ticks disappeared in bulk analytics"


def test_TimeframeRoundTripRetainsPublicFieldsAndValidation() -> None:
    """Keep the dataclass and pickle contracts while revalidating forced history replacements."""

    frame = replace(_FAST, closes=(100.0, 103.0) * 128 + (102.0,))
    restored = loads(dumps(frame))
    expected = {"closes": frame.closes, "as_of": _ORIGIN, "interval": _FAST.interval, "horizon_bars": _FAST.horizon_bars}

    assert [field.name for field in fields(restored)] == list(expected), "the serialized public fields changed"
    assert asdict(restored) == expected and restored == frame, "the Timeframe pickle round trip changed its data"

    updated = replace(restored, closes=(100.0, 104.0, 101.0, 103.0))
    options: dict[str, Any] = {"price_unit": "RUB/share", "direction": "above", "model": "drifted-log-brownian"}
    original = EstimateFirstPassageProbability((frame,), 101, 105, **options)
    replayed = EstimateFirstPassageProbability((restored,), 101, 105, **options)
    replacement = EstimateFirstPassageProbability((updated,), 101, 105, **options)

    assert replayed == original, "the restored frame changed its forecast"
    assert replacement.probability is not None and replacement.probability != original.probability, (
        "dataclass replacement did not use the updated history"
    )

    object.__setattr__(restored, "closes", restored.closes[:-1] + (nan,))

    with pytest.raises(ValueError, match="price"):
        EstimateFirstPassageProbability((restored,), 101, 105, **options)

    with pytest.raises(ValueError, match="price"):
        EstimateTargetReachabilityMulti((restored,), 101, 105)


def test_TerminalEstimatorSignaturesAreStable() -> None:
    """Preserve caller-visible names, argument kinds and defaults for both terminal estimators."""

    legacy = (
        "(seriesLowTF, seriesHighTF, currentPrice, targetPrice, horizonLowTF, horizonHighTF, "
        "ddof=2, cleanWithHampel=False, chaosTrust=1.0, phaseTrust=1.0, **kwargs)"
    )
    aligned = "(frames, current_price, target_price, *, ddof=2)"

    estimators = ((TradeRoutines.EstimateTargetReachability, legacy), (EstimateTargetReachabilityMulti, aligned))

    for estimator, expected in estimators:
        contract = signature(estimator)
        parameters = [parameter.replace(annotation=Signature.empty) for parameter in contract.parameters.values()]
        actual = contract.replace(parameters=parameters, return_annotation=Signature.empty)

        assert str(actual) == expected, f"{estimator.__name__} changed its public parameters or defaults"
