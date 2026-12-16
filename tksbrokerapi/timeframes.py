"""Pool terminal upper-tail estimates for one instrument on aligned fixed-duration bars."""

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta, timezone
from itertools import pairwise
from math import erfc, fsum, isfinite, log, log1p, sqrt
from sys import float_info
from zoneinfo import ZoneInfo

from fuzzyroutines.presets import CreateUniversalFuzzyScale, UniversalFuzzyScalePolicy

_SCALE = CreateUniversalFuzzyScale()
_POLICY = UniversalFuzzyScalePolicy()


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

    _RequireSequence(frames)
    supplied = tuple(frames)

    if not all(type(frame) is Timeframe for frame in supplied):
        raise ValueError("supply at least one Timeframe")

    # Reconstruct each exact record so hostile object.__setattr__ mutations made
    # after its original validation cannot cross this analytical boundary.
    series = tuple(Timeframe(frame.closes, frame.as_of, frame.interval, frame.horizon_bars) for frame in supplied)

    if len({frame.interval for frame in series}) != len(series):
        raise ValueError("duplicate timeframe interval")

    if len({(frame.as_of, frame.horizon) for frame in series}) != 1:
        raise ValueError("all frames must share the same forecast origin and horizon")

    log_target = _LogRatio(_Price(target_price), _Price(current_price))
    terms = [_Terminal(frame, log_target, ddof) for frame in sorted(series, key=lambda item: item.interval)]
    probability = fsum(p / deviation for p, deviation in terms) / fsum(1 / deviation for _, deviation in terms)
    label = _SCALE.Fuzzify(probability, _POLICY).selectedTerms[0].name

    return probability, label


@dataclass(frozen=True, slots=True)
class TargetEvents:
    """Observed binary outcomes at the endpoint and anywhere on the sampled path."""

    terminal: bool
    touched: bool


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
