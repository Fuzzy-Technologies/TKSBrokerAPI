"""Estimate terminal and first-passage probabilities on aligned fixed-duration bars."""

from collections.abc import Sequence
from dataclasses import dataclass, fields
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise, repeat
from math import erfc, exp, fsum, isfinite, ldexp, log, log1p, pi, sqrt
from operator import is_
from sys import float_info
from zoneinfo import ZoneInfo

import numpy as np
from fuzzyroutines.presets import CreateUniversalFuzzyScale, UniversalFuzzyScalePolicy
from numpy.typing import NDArray

_SCALE = CreateUniversalFuzzyScale()
_POLICY = UniversalFuzzyScalePolicy()
_FIRST_PASSAGE_MODEL = "drifted-log-brownian"
_FIRST_PASSAGE_BASIS = "completed sampled closes with a continuous log-Brownian path model"
_BULK_MIN_CLOSES = 256
_SQRT_TWO = sqrt(2)
_PASSAGE_SCALE_BITS = 512
_PASSAGE_UNIT = ldexp(1.0, _PASSAGE_SCALE_BITS)


def _Price(value: float) -> float:
    """Require a positive binary64 analytical price without coercing text or flags."""

    value_type = type(value)

    if (value_type is not int and value_type is not float) or not 0 < value <= float_info.max:
        raise ValueError("prices must be finite positive numbers")

    price = float(value)

    if price != value:
        raise ValueError("integer prices must be exactly representable in binary64")

    return price


def _Duration(value: timedelta) -> None:
    """Reject missing, nonpositive and unitless durations."""

    if type(value) is not timedelta or value <= timedelta(0):
        raise ValueError("expected a positive duration")


def _RequireSequence(values: object) -> None:
    """Keep mappings, unordered samples and raw byte values out of the series."""

    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray, memoryview)) or not values:
        raise ValueError("expected a nonempty ordered sequence of observations or Timeframe objects")


def _ValidateCloses(closes: tuple[float, ...]) -> None:
    """Validate an immutable tuple of positive, exactly representable prices."""

    if type(closes) is not tuple or len(closes) < 2:
        raise ValueError("supply at least two closes as an immutable tuple")

    if len(closes) >= _BULK_MIN_CLOSES:
        # Compare identities without invoking equality or hashing on foreign metaclasses.
        float_only = all(map(is_, map(type, closes), repeat(float)))
        bounded_types = float_only or (
            set(map(id, map(type, closes))) <= {id(float), id(int)} and max(closes) <= 2**53
        )

        if bounded_types:
            if 0 < min(closes) and all(map(isfinite, closes)):
                return

            raise ValueError("prices must be finite positive numbers")

    for price in closes:
        _Price(price)


def _ForecastOrigin(as_of: datetime, interval: timedelta, horizon_bars: int) -> datetime:
    """Validate time metadata and return the forecast origin in UTC."""

    if type(as_of) is not datetime:
        raise ValueError("as_of must be a UTC timestamp")

    zone = as_of.tzinfo

    if not (type(zone) is timezone or type(zone) is ZoneInfo and type(zone.key) is str):
        raise ValueError("as_of must use an immutable standard time zone")

    if as_of.utcoffset() != timedelta(0):
        raise ValueError("as_of must be a UTC timestamp")

    # A zero-offset local time in a repeated hour can compare unequal to UTC.
    origin = as_of.astimezone(UTC)
    _Duration(interval)

    if type(horizon_bars) is not int or horizon_bars <= 0:
        raise ValueError("horizon_bars must be a positive integer")

    if horizon_bars > (datetime.max - origin.replace(tzinfo=None)) // interval:
        raise ValueError("forecast endpoint is out of range")

    return origin


@dataclass(frozen=True)
class Timeframe:
    """Completed closes in oldest-first order, ending at the UTC forecast origin."""

    # Keep the optional validation marker outside the public dataclass fields.
    __slots__ = ("closes", "as_of", "interval", "horizon_bars", "_validated_closes")  # noqa: RUF023

    closes: tuple[float, ...]
    as_of: datetime
    interval: timedelta
    horizon_bars: int

    def __post_init__(self) -> None:
        """Validate one immutable series, its time units and representable endpoint."""

        closes = self.closes
        _ValidateCloses(closes)
        object.__setattr__(self, "as_of", _ForecastOrigin(self.as_of, self.interval, self.horizon_bars))

        if len(closes) >= _BULK_MIN_CLOSES:
            object.__setattr__(self, "_validated_closes", closes)

    def __getstate__(self) -> list[object]:
        """Serialize the public fields in the original slotted dataclass format."""

        return [getattr(self, field.name) for field in fields(self)]

    def __setstate__(self, state: list[object]) -> None:
        """Restore and validate the original slotted dataclass state."""

        timeframe_fields = fields(self)

        if hasattr(self, "closes") or len(state) != len(timeframe_fields):
            raise ValueError("invalid timeframe state")

        for field, value in zip(timeframe_fields, state, strict=True):
            object.__setattr__(self, field.name, value)

        Timeframe.__post_init__(self)

    @property
    def horizon(self) -> timedelta:
        """Return elapsed forecast time, independent of the bar count."""

        return self.interval * self.horizon_bars


@dataclass(frozen=True, slots=True)
class _FrameSnapshot:
    """Save validated values and the optional numerical buffer for one estimate."""

    closes: tuple[float, ...]
    as_of: datetime
    interval: timedelta
    horizon_bars: int
    horizon: timedelta
    prices: NDArray[np.float64] | None


def _ValidatedFrames(frames: Sequence[Timeframe], *, vectorize: bool = False) -> tuple[_FrameSnapshot, ...]:
    """Freeze aligned exact timeframe records before analytical evaluation."""

    _RequireSequence(frames)
    supplied = tuple(frames)

    if not all(type(frame) is Timeframe for frame in supplied):
        raise ValueError("supply at least one Timeframe")

    series = []

    for frame in supplied:
        closes, as_of, interval, horizon_bars = frame.closes, frame.as_of, frame.interval, frame.horizon_bars

        # A missing marker or a forced replacement always requires revalidation.
        if type(closes) is not tuple or getattr(frame, "_validated_closes", None) is not closes:
            _ValidateCloses(closes)

        origin = _ForecastOrigin(as_of, interval, horizon_bars)
        prices = None

        if vectorize and len(closes) >= _BULK_MIN_CLOSES:
            prices = np.fromiter(closes, dtype=np.float64, count=len(closes))

        series.append(_FrameSnapshot(closes, origin, interval, horizon_bars, interval * horizon_bars, prices))

    if len({frame.interval for frame in series}) != len(series):
        raise ValueError("duplicate timeframe interval")

    if len({(frame.as_of, frame.horizon) for frame in series}) != 1:
        raise ValueError("all frames must share the same forecast origin and horizon")

    return tuple(series)


def _LogRatio(new: float, old: float) -> float:
    """Retain small price changes and avoid taking logs of an overflowed ratio."""

    ratio = new / old

    if 0.5 <= ratio <= 1.5:
        return log1p((new - old) / old)

    if ratio < float_info.min or not isfinite(ratio):
        return log(new) - log(old)

    return log(ratio)


def EstimateTargetReachabilityMulti(
    frames: Sequence[Timeframe], current_price: float, target_price: float, *, ddof: int = 2,
) -> tuple[float, str]:
    """Estimate P(price at T >= target) and its historical fuzzy label, without I/O.

    Supply distinct intervals for one asset and quote unit at the same UTC origin
    and elapsed horizon T. Each series contributes once with weight proportional
    to inverse horizon deviation. A single series gives its unpooled estimate.
    Invalid, ambiguous or degenerate inputs raise ValueError.
    """

    if type(ddof) is not int or ddof < 0:
        raise ValueError("ddof must be a nonnegative integer")

    series = _ValidatedFrames(frames)

    log_target = _LogRatio(_Price(target_price), _Price(current_price))
    probability = _PooledProbability(series, log_target, ddof)
    label = _SCALE.Fuzzify(probability, _POLICY).selectedTerms[0].name

    return probability, label


@dataclass(frozen=True, slots=True)
class FirstPassageEstimate:
    """Declared finite-horizon first-passage estimate or an unavailable reason."""

    probability: float | None
    reason: str | None
    threshold: float
    price_unit: str
    direction: str
    inclusive: bool
    include_origin: bool
    origin: datetime
    horizon: timedelta
    observation_basis: str
    coverage: float
    model: str


class _InsufficientFirstPassageEvidence(ValueError):
    """Mark valid inputs that cannot identify a nondegenerate diffusion."""


def _Unit(value: str) -> str:
    """Require one explicit, normalized price unit without guessing currency semantics."""

    if type(value) is not str or not value or value != value.strip():
        raise ValueError("price_unit must be a nonempty normalized string")

    return value


def _Direction(value: str) -> str:
    """Require an explicit upper or lower first-passage event."""

    if type(value) is not str or value not in ("above", "below"):
        raise ValueError("direction must be 'above' or 'below'")

    return value


def _ErfcxPositive(value: float) -> float:
    """Evaluate exp(x**2) * erfc(x) without overflowing for a positive tail."""

    if value <= 26:
        return exp(value * value) * erfc(value)

    inverse = 1 / (2 * value * value)
    total = term = 1.0

    for index in range(1, 9):
        term *= -(2 * index - 1) * inverse
        total += term

    return total / (sqrt(pi) * value)


def _ScaledExp(exponent: float) -> float:
    """Keep small exponential terms representable through the probability pool."""

    if exponent > -700:
        return ldexp(exp(exponent), _PASSAGE_SCALE_BITS)

    half = exp(exponent / 2)

    return ldexp(half, _PASSAGE_SCALE_BITS) * half


def _BulkReturnMoments(prices: NDArray[np.float64], ddof: int) -> tuple[float, float] | None:
    """Vectorize ordinary returns and defer extreme ratios or nearly constant returns to scalar math."""

    previous, current = prices[:-1], prices[1:]

    with np.errstate(over="ignore", under="ignore"):
        ratios = current / previous

    minimum, maximum = ratios.min(), ratios.max()

    if minimum < float_info.min or not isfinite(maximum):
        return None

    if minimum >= 0.5 and maximum <= 1.5:
        returns = np.log1p((current - previous) / previous)

    else:
        near = (0.5 <= ratios) & (ratios <= 1.5)
        returns = np.log(ratios)
        returns[near] = np.log1p((current[near] - previous[near]) / previous[near])

    smallest, largest = float(returns.min()), float(returns.max())

    # A few ULPs in the log can dominate dispersion when all returns are nearly equal.
    if largest - smallest <= 1e-5 * max(abs(smallest), abs(largest)):
        return None

    mean = float(returns.mean())
    variance = float(((returns - mean) ** 2).sum()) / (len(returns) - ddof)

    return mean, variance


def _ReturnMoments(frame: _FrameSnapshot, ddof: int) -> tuple[float, float] | None:
    """Calculate the adjacent log-return mean and corrected sample variance."""

    if frame.prices is not None:
        moments = _BulkReturnMoments(frame.prices, ddof)

        if moments is not None:
            return moments

    returns = tuple(_LogRatio(float(new), float(old)) for old, new in pairwise(frame.closes))

    if min(returns) == max(returns):
        return None

    count = len(returns)
    mean = fsum(returns) / count
    variance = fsum((value - mean) ** 2 for value in returns) / (count - ddof)

    return mean, variance


def _ProbabilityTerm(
    frame: _FrameSnapshot, distance: float, ddof: int, *, first_passage: bool, below: bool,
) -> tuple[float, float]:
    """Return a terminal or scaled first-passage probability and its horizon deviation."""

    if len(frame.closes) - 1 <= ddof:
        if first_passage:
            raise _InsufficientFirstPassageEvidence("insufficient returns for ddof in every timeframe")

        raise ValueError("the return count must exceed ddof in every timeframe")

    moments = _ReturnMoments(frame, ddof)

    if moments is None:
        if first_passage:
            raise _InsufficientFirstPassageEvidence("constant returns provide no usable volatility")

        raise ValueError("constant returns have no usable volatility")

    mean, variance = moments

    if first_passage and (variance <= 0 or not isfinite(variance)):
        raise _InsufficientFirstPassageEvidence("returns provide no finite usable volatility")

    deviation = sqrt(variance * frame.horizon_bars)
    drift = (mean - variance / 2) * frame.horizon_bars
    oriented_drift = -drift if below else drift
    z = (distance - oriented_drift) / deviation
    terminal_argument = z / _SQRT_TWO

    if not first_passage:
        return erfc(terminal_argument) / 2, deviation

    if distance <= 0:
        return _PASSAGE_UNIT, deviation

    reflection_argument = (oriented_drift + distance) / (deviation * _SQRT_TWO)
    gaussian_exponent = -(z * z) / 2

    if z >= 37:
        terminal = _ScaledExp(gaussian_exponent) * _ErfcxPositive(terminal_argument) / 2

    else:
        terminal = ldexp(erfc(terminal_argument), _PASSAGE_SCALE_BITS - 1)

    if reflection_argument >= 0:
        reflected = _ScaledExp(gaussian_exponent) * _ErfcxPositive(reflection_argument) / 2

    else:
        per_bar_drift = oriented_drift / frame.horizon_bars
        reflected = _ScaledExp(2 * per_bar_drift * distance / variance) * erfc(reflection_argument) / 2

    return min(_PASSAGE_UNIT, terminal + reflected), deviation


def _PooledProbability(
    series: Sequence[_FrameSnapshot], distance: float, ddof: int, *, first_passage: bool = False, below: bool = False,
) -> float:
    """Pool probabilities once in interval order using inverse horizon deviations."""

    terms = [
        _ProbabilityTerm(frame, distance, ddof, first_passage=first_passage, below=below)
        for frame in sorted(series, key=lambda item: item.interval)
    ]
    probability = fsum(value / deviation for value, deviation in terms) / fsum(1 / deviation for _, deviation in terms)

    if first_passage:
        return min(1.0, ldexp(probability, -_PASSAGE_SCALE_BITS))

    return probability


def EstimateFirstPassageProbability(
    frames: Sequence[Timeframe], current_price: float, target_price: float, *, price_unit: str,
    direction: str, model: str, inclusive: bool = True, include_origin: bool = True, ddof: int = 2,
) -> FirstPassageEstimate:
    """Estimate a declared continuous-path barrier event.

    Supply the common ``price_unit`` for all prices and ``direction`` of
    ``above`` or ``below``. All frames share one UTC origin and elapsed horizon.
    ``inclusive`` counts equality at the barrier and ``include_origin`` counts
    the starting instant. An already qualifying included origin settles the
    supported event at probability one. ``ddof`` is the nonnegative correction
    for each frame's log-return sample variance.

    The ``drifted-log-brownian`` model fits drift and volatility to completed
    sampled closes and extends the process continuously between samples. It
    returns a probability fraction in [0, 1]. Unsupported models and insufficient
    usable histories return ``probability=None`` with a reason. Malformed or
    incoherent inputs raise ``ValueError``.

    The historical terminal drift convention comes from T.M. Gilmullin and
    M.F. Gilmullin, `Statistical Estimation of the Probability of Reaching a
    Target Price Considering Volatility and Returns Across Different Timeframes
    <https://moitvivt.ru/ru/journal/pdf?id=1905>`_ (DOI 10.26102/2310-6018/2025.49.2.030).
    See the authors’ walkthrough of target probability in
    `English <https://fuzzy-technologies.com/articles/2025-04-22-target-probability/>`_ and
    `Russian <https://fuzzy-technologies.com/ru/articles/2025-04-22-target-probability/>`_.
    First passage extends the per-frame terminal tail with the Brownian
    reflection principle and pools frames by inverse horizon deviation.
    """

    if type(ddof) is not int or ddof < 0:
        raise ValueError("ddof must be a nonnegative integer")

    if type(inclusive) is not bool or type(include_origin) is not bool:
        raise ValueError("inclusive and include_origin must be booleans")

    if type(model) is not str or not model:
        raise ValueError("model must be a nonempty string")

    unit = _Unit(price_unit)
    event_direction = _Direction(direction)
    series = _ValidatedFrames(frames, vectorize=model == _FIRST_PASSAGE_MODEL)
    current = _Price(current_price)
    threshold = _Price(target_price)
    origin = series[0].as_of
    horizon = series[0].horizon

    def Result(probability: float | None, reason: str | None) -> FirstPassageEstimate:
        """Bind one available or unavailable value to the validated event contract."""

        basis = _FIRST_PASSAGE_BASIS if probability is not None else "completed sampled closes; no path model evaluated"

        return FirstPassageEstimate(
            probability=probability, reason=reason, threshold=threshold, price_unit=unit,
            direction=event_direction, inclusive=inclusive, include_origin=include_origin,
            origin=origin, horizon=horizon, observation_basis=basis,
            coverage=1.0 if probability is not None else 0.0, model=model,
        )

    if model != _FIRST_PASSAGE_MODEL:
        return Result(None, f"unsupported first-passage model: {model}")

    origin_qualifies = current >= threshold if event_direction == "above" else current <= threshold

    if not inclusive and current == threshold:
        origin_qualifies = False

    if include_origin and origin_qualifies:
        return Result(1.0, None)

    below = event_direction == "below"
    distance = _LogRatio(current, threshold) if below else _LogRatio(threshold, current)

    try:
        probability = _PooledProbability(series, distance, ddof, first_passage=True, below=below)

    except _InsufficientFirstPassageEvidence as error:
        return Result(None, str(error))

    return Result(probability, None)


@dataclass(frozen=True, slots=True)
class TargetEvents:
    """Observed binary outcomes at the endpoint and anywhere on the sampled path."""

    terminal: bool
    touched: bool


@dataclass(frozen=True, slots=True)
class FirstPassageObservation:
    """Observed endpoint and sampled-path barrier labels with explicit coverage."""

    terminal: bool | None
    touched: bool | None
    reason: str | None
    threshold: float
    price_unit: str
    direction: str
    inclusive: bool
    include_origin: bool
    origin: datetime
    horizon: timedelta
    observation_basis: str
    coverage: float


def ObserveFirstPassage(
    path: Sequence[float | None], target_price: float, *, price_unit: str, direction: str,
    origin: datetime, interval: timedelta, horizon: timedelta, inclusive: bool = True,
    include_origin: bool = True,
) -> FirstPassageObservation:
    """Label sampled closes without inferring a cross inside a missing interval.

    A missed close does not rule out an intrabar touch. For a separate
    intrabar check, compare the upper target with candle highs or the
    lower target with candle lows over the same forecast window.
    """

    _Duration(interval)
    _Duration(horizon)
    _RequireSequence(path)

    if type(inclusive) is not bool or type(include_origin) is not bool:
        raise ValueError("inclusive and include_origin must be booleans")

    unit = _Unit(price_unit)
    event_direction = _Direction(direction)
    threshold = _Price(target_price)

    if type(origin) is not datetime:
        raise ValueError("origin must be a UTC timestamp")

    zone = origin.tzinfo

    if not (type(zone) is timezone or type(zone) is ZoneInfo and type(zone.key) is str):
        raise ValueError("origin must use an immutable standard time zone")

    if origin.utcoffset() != timedelta(0):
        raise ValueError("origin must be a UTC timestamp")

    normalized_origin = origin.astimezone(UTC)

    if horizon > datetime.max - normalized_origin.replace(tzinfo=None):
        raise ValueError("observation endpoint is out of range")

    samples = tuple(path)

    if divmod(horizon, interval) != (len(samples) - 1, timedelta(0)):
        raise ValueError("the observed path must cover the exact horizon")

    for price in samples:
        if price is not None:
            _Price(price)

    def Qualifies(price: float) -> bool:
        """Apply the declared direction and equality convention to one known sample."""

        if event_direction == "above":
            return price >= threshold if inclusive else price > threshold

        return price <= threshold if inclusive else price < threshold

    terminal = None if samples[-1] is None else Qualifies(samples[-1])
    considered = samples if include_origin else samples[1:]
    known = tuple(price for price in considered if price is not None)
    coverage = len(known) / len(considered)

    if any(Qualifies(price) for price in known):
        touched: bool | None = True
        reason = None

    elif len(known) != len(considered):
        touched = None
        reason = "missing sampled observations leave touch unknown"

    else:
        touched = False
        reason = None

    return FirstPassageObservation(
        terminal=terminal, touched=touched, reason=reason, threshold=threshold, price_unit=unit,
        direction=event_direction, inclusive=inclusive, include_origin=include_origin,
        origin=normalized_origin, horizon=horizon, observation_basis="sampled closes",
        coverage=coverage,
    )


def ObserveTarget(
    path: Sequence[float], target_price: float, *, interval: timedelta, horizon: timedelta,
) -> TargetEvents:
    """Label equally spaced samples including the origin and terminal observation.

    Equality counts for both events. Invalid sequences, missing prices or a
    path that does not span exactly the requested horizon raise ValueError.
    """

    _Duration(interval)
    _Duration(horizon)
    _RequireSequence(path)
    target = _Price(target_price)
    prices = tuple(_Price(price) for price in path)

    if divmod(horizon, interval) != (len(prices) - 1, timedelta(0)):
        raise ValueError("the observed path must cover the exact horizon")

    return TargetEvents(terminal=prices[-1] >= target, touched=max(prices) >= target)
