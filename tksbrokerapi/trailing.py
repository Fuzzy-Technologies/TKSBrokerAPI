"""Pure trailing levels for one instrument. No orders, fills or broker reads."""

from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import (
    Context,
    Decimal,
    DecimalException,
    Inexact,
    InvalidOperation,
    Overflow,
)
from enum import StrEnum
from typing import Self

from tksbrokerapi.connectors.contract import InstrumentRef, NativeIdentifier
from tksbrokerapi.domain.money import Quotation, TickRounding


class Direction(StrEnum):
    """Track a long position's running high or a short position's running low."""

    LONG = "long"
    SHORT = "short"


class Transition(StrEnum):
    """Describe only the latest analytical change, including the first touch."""

    HOLD = "hold"
    MISSING = "missing"
    DUPLICATE = "duplicate"
    ACTIVATE = "activate"
    ADVANCE = "advance"
    TRIGGER = "trigger"
    FINISHED = "finished"


def _Instrument(instrument: InstrumentRef) -> InstrumentRef:
    """Own one exact, immutable instrument scope before comparing or retaining it."""

    if type(instrument) is not InstrumentRef:
        raise TypeError("expected an exact instrument reference")

    provider = instrument.provider
    primary = instrument.primary
    aliases = instrument.aliases

    if type(provider) is not str or type(primary) is not NativeIdentifier or type(aliases) is not tuple:
        raise TypeError("expected an exact instrument reference")

    identifiers = (primary, *aliases)

    if any(
        type(identifier) is not NativeIdentifier
        or type(identifier.namespace) is not str
        or type(identifier.value) is not str
        for identifier in identifiers
    ):
        raise TypeError("expected exact native instrument identifiers")

    owned = tuple(NativeIdentifier(identifier.namespace, identifier.value) for identifier in identifiers)
    return InstrumentRef(provider, owned[0], owned[1:])


@dataclass(frozen=True, slots=True)
class Percent:
    """A relative offset in percentage points, distinct from a percent-of-par quote."""

    value: Decimal

    def __post_init__(self) -> None:
        """Require a positive fraction of the current quote below one whole quote."""

        if not isinstance(self.value, Decimal) or not self.value.is_finite() or not 0 < self.value < 100:
            raise ValueError("percent must be a finite Decimal strictly between 0 and 100")


@dataclass(frozen=True, slots=True)
class AdaptiveWindow:
    """Identify the previous completed candles used by the caller's estimator."""

    count: int
    interval: timedelta

    def __post_init__(self) -> None:
        """Exclude empty samples and unsupported time units."""

        if type(self.count) is not int or self.count <= 0:
            raise ValueError("candle count must be a positive integer")

        if not isinstance(self.interval, timedelta) or self.interval <= timedelta(0):
            raise ValueError("candle interval must be positive")


@dataclass(frozen=True, slots=True)
class Estimate:
    """A caller-calculated adaptive offset as of the last candle close in UTC."""

    instrument: InstrumentRef
    window: AdaptiveWindow
    closed_at: datetime
    distance: Quotation | Percent

    def __post_init__(self) -> None:
        """Reject missing provenance or an invalid estimated distance."""

        if not isinstance(self.instrument, InstrumentRef) or not isinstance(self.window, AdaptiveWindow):
            raise TypeError("expected an instrument and adaptive window")

        object.__setattr__(self, "instrument", _Instrument(self.instrument))

        if not isinstance(self.closed_at, datetime) or self.closed_at.utcoffset() != timedelta(0):
            raise ValueError("expected a UTC candle close")

        object.__setattr__(self, "closed_at", self.closed_at.astimezone(UTC))

        if not isinstance(self.distance, Percent):
            _Positive(self.distance)


def _Positive(quote: Quotation, unit: str | None = None) -> None:
    """Require a positive value in the selected instrument's quotation unit."""

    if not isinstance(quote, Quotation) or quote.value <= 0 or (unit is not None and quote.unit != unit):
        raise ValueError("expected a positive quotation in the same unit")


@dataclass(frozen=True, slots=True)
class Sample:
    """One UTC observation, with a caller-provided sequence for same-time updates."""

    instrument: InstrumentRef
    sequence: int
    observed_at: datetime
    price: Quotation | None
    estimate: Estimate | None = None

    def __post_init__(self) -> None:
        """Require coherent identity, event order and an already closed window."""

        if not isinstance(self.instrument, InstrumentRef):
            raise TypeError("expected an instrument reference")

        object.__setattr__(self, "instrument", _Instrument(self.instrument))

        if type(self.sequence) is not int or self.sequence < 0:
            raise ValueError("expected a nonnegative sequence number")

        if not isinstance(self.observed_at, datetime) or self.observed_at.utcoffset() != timedelta(0):
            raise ValueError("expected a UTC observation")

        object.__setattr__(self, "observed_at", self.observed_at.astimezone(UTC))

        if self.price is not None:
            _Positive(self.price)

        if self.estimate is not None:
            if type(self.estimate) is not Estimate:
                raise ValueError("estimate requires the same instrument as the sample")

            object.__setattr__(self, "estimate", replace(self.estimate))

            if self.estimate.instrument != self.instrument:
                raise ValueError("estimate requires the same instrument as the sample")

            if self.estimate.closed_at > self.observed_at:
                raise ValueError("future candle close cannot determine an offset")


@dataclass(frozen=True, slots=True)
class TrailingState:
    """Immutable checkpoint. The caller includes fees and any buffer in break_even.

    Choose a fixed quote distance, a fixed percentage or an adaptive window.
    Each sample for the latter supplies its own estimate when available.
    """

    instrument: InstrumentRef
    direction: Direction
    break_even: Quotation
    tick: Quotation
    offset: Quotation | Percent | AdaptiveWindow
    last: Sample | None = None
    best: Quotation | None = None
    stop: Quotation | None = None
    triggered: bool = False

    def __post_init__(self) -> None:
        """Reject inconsistent settings and impossible checkpoint levels."""

        if not isinstance(self.instrument, InstrumentRef) or not isinstance(self.direction, Direction):
            raise TypeError("expected an instrument and a trailing direction")

        object.__setattr__(self, "instrument", _Instrument(self.instrument))

        _Positive(self.tick)
        _Positive(self.break_even, self.tick.unit)

        if not isinstance(self.offset, (AdaptiveWindow, Percent)):
            _Positive(self.offset, self.tick.unit)

        if type(self.triggered) is not bool or (self.triggered and self.stop is None):
            raise ValueError("a triggered checkpoint requires a stop")

        if self.last is not None:
            if type(self.last) is not Sample:
                raise TypeError("expected an exact sample")

            object.__setattr__(self, "last", replace(self.last))
            self._Distance(self.last)

        if self.best is not None:
            _Positive(self.best, self.tick.unit)

            if self.last is None:
                raise ValueError("a price extreme requires an observation")

        last_price = self.last.price if self.last is not None else None

        if last_price is not None and (self.best is None or self._Better(last_price, self.best)):
            raise ValueError("checkpoint extreme contradicts the last quote")

        if self.stop is not None:
            _Positive(self.stop, self.tick.unit)
            self.stop.RoundToTick(self.tick, rounding=TickRounding.EXACT)

            if self.best is None or not self._Better(self.best, self.stop) or self._Better(self.break_even, self.stop):
                raise ValueError("stop must lie between break-even and the favorable extreme")

            touched = last_price is not None and not self._Better(last_price, self.stop)

            if touched != self.triggered:
                raise ValueError("trigger state contradicts the last quote")

        if (
            self.best is not None
            and not isinstance(self.offset, AdaptiveWindow)
            and self.stop != self._Level(self.best, self.offset)
        ):
            raise ValueError("checkpoint stop contradicts the fixed offset and price extreme")

    def _Better(self, price: Quotation, reference: Quotation) -> bool:
        """Use strict improvement in the position's favorable direction."""

        if self.direction is Direction.LONG:
            return price.value > reference.value

        return price.value < reference.value

    def _Distance(self, sample: Sample) -> Quotation | Percent | None:
        """Validate scope and withhold the offset when the last window has expired."""

        if type(sample) is not Sample or sample.instrument != self.instrument:
            raise ValueError("sample requires the same instrument as the trail")

        if sample.price is not None:
            _Positive(sample.price, self.tick.unit)

        if isinstance(self.offset, AdaptiveWindow):
            estimate = sample.estimate

            if estimate is None:
                return None

            if estimate.window != self.offset:
                raise ValueError("estimate requires the configured candle window")

            if isinstance(estimate.distance, Quotation):
                _Positive(estimate.distance, self.tick.unit)

            if sample.observed_at - estimate.closed_at >= self.offset.interval:
                return None

            return estimate.distance

        if sample.estimate is not None:
            raise ValueError("a fixed trail cannot consume an adaptive estimate")

        return self.offset

    def _Level(self, price: Quotation, distance: Quotation | Percent) -> Quotation | None:
        """Round away from the quote and withhold levels short of break-even."""

        context = Context(prec=64, traps=[Inexact, InvalidOperation, Overflow])

        try:
            gap = distance.value

            if isinstance(distance, Percent):
                gap = context.multiply(price.value, context.multiply(gap, Decimal("0.01")))

            if self.direction is Direction.LONG:
                value = context.subtract(price.value, gap)
                rounding = TickRounding.FLOOR

            else:
                value = context.add(price.value, gap)
                rounding = TickRounding.CEILING

            level = Quotation(value, price.unit).RoundToTick(self.tick, rounding=rounding)

        except DecimalException as error:
            raise ValueError("trailing level exceeds exact decimal precision") from error

        return None if self._Better(self.break_even, level) else level

    def Advance(self, sample: Sample) -> tuple[Self, Transition]:
        """Process one event without I/O. Reject conflicts and out-of-order data.

        Only a new favorable extreme can move an active level. A touch is
        terminal for this trail and does not establish an order or a fill.
        """

        if type(sample) is not Sample:
            raise TypeError("expected an exact sample")

        sample = replace(sample)
        distance = self._Distance(sample)

        if self.last is not None:
            if self.last == sample:
                return self, Transition.DUPLICATE

            if sample.sequence <= self.last.sequence or sample.observed_at < self.last.observed_at:
                raise ValueError("conflicting or out-of-order sample")

        if self.triggered:
            return self, Transition.FINISHED

        price = sample.price

        if price is None:
            return replace(self, last=sample), Transition.MISSING

        if self.stop is not None and not self._Better(price, self.stop):
            return replace(self, last=sample, triggered=True), Transition.TRIGGER

        improved = self.best is None or self._Better(price, self.best)
        best = price if improved else self.best
        stop = self.stop
        transition = Transition.HOLD

        if distance is None:
            transition = Transition.MISSING

        elif stop is None or improved:
            level = self._Level(price, distance)

            if level is not None and (stop is None or self._Better(level, stop)):
                transition = Transition.ACTIVATE if stop is None else Transition.ADVANCE
                stop = level

        return replace(self, last=sample, best=best, stop=stop), transition
