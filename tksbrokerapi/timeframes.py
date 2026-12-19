"""Pool terminal upper-tail estimates for one instrument on aligned fixed-duration bars."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from math import erfc, exp, fsum, isfinite, log, log1p, pi, sqrt
from sys import float_info
from zoneinfo import ZoneInfo

from fuzzyroutines.presets import CreateUniversalFuzzyScale, UniversalFuzzyScalePolicy

_SCALE = CreateUniversalFuzzyScale()
_POLICY = UniversalFuzzyScalePolicy()
_FIRST_PASSAGE_MODEL = "drifted-log-brownian"
_FIRST_PASSAGE_BASIS = "completed sampled closes with a continuous log-Brownian path model"


def _Price(value: float) -> float:
    """Require a positive binary64 analytical price without coercing text or flags."""

    if type(value) not in (int, float) or not 0 < value <= float_info.max:
        raise ValueError("prices must be finite positive numbers")

    if float(value) != value:
        raise ValueError("integer prices must be exactly representable in binary64")

    return float(value)


def _Duration(value: timedelta) -> None:
    """Reject missing, nonpositive and unitless durations."""

    if type(value) is not timedelta or value <= timedelta(0):
        raise ValueError("expected a positive duration")


def _RequireSequence(values: object) -> None:
    """Keep mappings, unordered samples and raw byte values out of the series."""

    if not isinstance(values, Sequence) or isinstance(values, (str, bytes, bytearray, memoryview)) or not values:
        raise ValueError("expected a nonempty ordered sequence of observations or Timeframe objects")


@dataclass(frozen=True, slots=True)
class Timeframe:
    """Completed closes in oldest-first order, ending at the UTC forecast origin."""

    closes: tuple[float, ...]
    as_of: datetime
    interval: timedelta
    horizon_bars: int

    def __post_init__(self) -> None:
        """Validate one immutable series, its time units and representable endpoint."""

        if type(self.closes) is not tuple or len(self.closes) < 2:
            raise ValueError("supply at least two closes as an immutable tuple")

        for price in self.closes:
            _Price(price)

        if type(self.as_of) is not datetime:
            raise ValueError("as_of must be a UTC timestamp")

        zone = self.as_of.tzinfo

        if not (type(zone) is timezone or type(zone) is ZoneInfo and type(zone.key) is str):
            raise ValueError("as_of must use an immutable standard time zone")

        if self.as_of.utcoffset() != timedelta(0):
            raise ValueError("as_of must be a UTC timestamp")

        # A zero-offset local time in a repeated hour can compare unequal to UTC.
        object.__setattr__(self, "as_of", self.as_of.astimezone(UTC))
        _Duration(self.interval)

        if type(self.horizon_bars) is not int or self.horizon_bars <= 0:
            raise ValueError("horizon_bars must be a positive integer")

        if self.horizon_bars > (datetime.max - self.as_of.replace(tzinfo=None)) // self.interval:
            raise ValueError("forecast endpoint is out of range")

    @property
    def horizon(self) -> timedelta:
        """Return elapsed forecast time, independent of the bar count."""

        return self.interval * self.horizon_bars


def _ValidatedFrames(frames: Sequence[Timeframe]) -> tuple[Timeframe, ...]:
    """Freeze aligned exact timeframe records before analytical evaluation."""

    _RequireSequence(frames)
    supplied = tuple(frames)

    if not all(type(frame) is Timeframe for frame in supplied):
        raise ValueError("supply at least one Timeframe")

    series = tuple(Timeframe(frame.closes, frame.as_of, frame.interval, frame.horizon_bars) for frame in supplied)

    if len({frame.interval for frame in series}) != len(series):
        raise ValueError("duplicate timeframe interval")

    if len({(frame.as_of, frame.horizon) for frame in series}) != 1:
        raise ValueError("all frames must share the same forecast origin and horizon")

    return series


def _LogRatio(new: float, old: float) -> float:
    """Retain small price changes and avoid taking logs of an overflowed ratio."""

    ratio = new / old

    if 0.5 <= ratio <= 1.5:
        return log1p((new - old) / old)

    if ratio < float_info.min or not isfinite(ratio):
        return log(new) - log(old)

    return log(ratio)


def _Terminal(frame: Timeframe, log_target: float, ddof: int) -> tuple[float, float]:
    """Return one terminal probability and the log-price deviation over its horizon."""

    returns = tuple(_LogRatio(float(new), float(old)) for old, new in pairwise(frame.closes))
    count = len(returns)

    if count <= ddof:
        raise ValueError("the return count must exceed ddof in every timeframe")

    if min(returns) == max(returns):
        raise ValueError("constant returns have no usable volatility")

    mean = fsum(returns) / count
    variance = fsum((value - mean) ** 2 for value in returns) / (count - ddof)
    deviation = sqrt(variance * frame.horizon_bars)
    # Match the historical ZScore drift convention, without recursive Bayesian fusion.
    drift = (mean - variance / 2) * frame.horizon_bars
    z = (log_target - drift) / deviation

    return erfc(z / sqrt(2)) / 2, deviation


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
    terms = [_Terminal(frame, log_target, ddof) for frame in sorted(series, key=lambda item: item.interval)]
    probability = fsum(p / deviation for p, deviation in terms) / fsum(1 / deviation for _, deviation in terms)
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


def _FirstPassageTerm(
    frame: Timeframe, current_price: float, threshold: float, direction: str, ddof: int,
) -> tuple[float, float]:
    """Return one drifted-log-Brownian barrier probability and horizon deviation."""

    returns = tuple(_LogRatio(float(new), float(old)) for old, new in pairwise(frame.closes))
    count = len(returns)

    if count <= ddof:
        raise _InsufficientFirstPassageEvidence("insufficient returns for ddof in every timeframe")

    if min(returns) == max(returns):
        raise _InsufficientFirstPassageEvidence("constant returns provide no usable volatility")

    mean = fsum(returns) / count
    variance = fsum((value - mean) ** 2 for value in returns) / (count - ddof)

    if variance <= 0 or not isfinite(variance):
        raise _InsufficientFirstPassageEvidence("returns provide no finite usable volatility")

    deviation = sqrt(variance * frame.horizon_bars)
    drift = (mean - variance / 2) * frame.horizon_bars

    if direction == "above":
        distance = _LogRatio(threshold, current_price)
        oriented_drift = drift

    else:
        distance = _LogRatio(current_price, threshold)
        oriented_drift = -drift

    if distance <= 0:
        return 1.0, deviation

    terminal_z = (oriented_drift - distance) / deviation
    terminal = erfc(-terminal_z / sqrt(2)) / 2
    reflection_argument = (oriented_drift + distance) / (deviation * sqrt(2))

    if reflection_argument >= 0:
        reflected = exp(-(terminal_z * terminal_z) / 2) * _ErfcxPositive(reflection_argument) / 2

    else:
        per_bar_drift = oriented_drift / frame.horizon_bars
        reflected = exp(2 * per_bar_drift * distance / variance) * erfc(reflection_argument) / 2

    return min(1.0, max(0.0, terminal + reflected)), deviation


def EstimateFirstPassageProbability(
    frames: Sequence[Timeframe], current_price: float, target_price: float, *, price_unit: str,
    direction: str, model: str, inclusive: bool = True, include_origin: bool = True, ddof: int = 2,
) -> FirstPassageEstimate:
    """Estimate a declared continuous-path barrier event without changing terminal estimates.

    The only supported model is ``drifted-log-brownian``. Completed sampled
    closes estimate drift and volatility; the model, not the observations,
    supplies continuous path coverage between samples. Unsupported models and
    insufficient nondegenerate histories return ``probability=None`` with a
    reason. Malformed or incoherent inputs raise ``ValueError``.
    """

    if type(ddof) is not int or ddof < 0:
        raise ValueError("ddof must be a nonnegative integer")

    if type(inclusive) is not bool or type(include_origin) is not bool:
        raise ValueError("inclusive and include_origin must be booleans")

    if type(model) is not str or not model:
        raise ValueError("model must be a nonempty string")

    unit = _Unit(price_unit)
    event_direction = _Direction(direction)
    series = _ValidatedFrames(frames)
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

    try:
        terms = [
            _FirstPassageTerm(frame, current, threshold, event_direction, ddof)
            for frame in sorted(series, key=lambda item: item.interval)
        ]

    except _InsufficientFirstPassageEvidence as error:
        return Result(None, str(error))

    probability = fsum(value / deviation for value, deviation in terms) / fsum(
        1 / deviation for _, deviation in terms
    )

    return Result(min(1.0, max(0.0, probability)), None)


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
    """Label sampled closes without inferring a cross inside a missing interval."""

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
