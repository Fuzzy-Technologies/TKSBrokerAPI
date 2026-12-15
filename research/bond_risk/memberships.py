"""Offline #390 experiment. Synthetic anchors describe hypotheses for six #388 fields."""

from dataclasses import dataclass
from math import isfinite
from types import MappingProxyType
from typing import cast

from fuzzyroutines.membership import SShoulder
from fuzzyroutines.presets import CreateUniversalFuzzyScale, UniversalFuzzyScalePolicy

_OUTPUT = CreateUniversalFuzzyScale()
_POLICY = UniversalFuzzyScalePolicy()
_SMOOTH = SShoulder(0, 1)


@dataclass(frozen=True, slots=True)
class Anchors:
    """Increasing risk moves from calm through the piecewise midpoint to stress."""

    unit: str
    calm: float
    midpoint: float
    stress: float


_LISTED = frozenset({"relative_spread", "depth_fraction", "drawdown"})
_BULLET = _LISTED | {"modified_duration", "yield_premium"}
PROFILES = MappingProxyType({
    "CORPORATE": _BULLET | {"interest_cover"},
    "SOVEREIGN": _BULLET,
    "EQUITY": _LISTED,
})
CANDIDATES = MappingProxyType({
    "relative_spread": Anchors("bp of midpoint", 0, 20, 100),
    "depth_fraction": Anchors("fraction", 1, 0.75, 0),
    "drawdown": Anchors("loss fraction", 0, 0.10, 0.40),
    "modified_duration": Anchors("years", 0, 3, 10),
    "yield_premium": Anchors("bp", 0, 150, 600),
    "interest_cover": Anchors("ratio", 5, 1, 0),
})


@dataclass(frozen=True, slots=True)
class Comparison:
    """Three candidate grades for the same adverse factor and canonical observation."""

    observation: float
    linear: float
    smooth: float
    piecewise: float


def _Finite(value: float) -> None:
    """Limit this binary64 experiment to observed scalar inputs."""

    if type(value) not in (int, float):
        raise TypeError("expected an observed int or float")

    if not isfinite(value):
        raise ValueError("non-finite observation")


def _Domain(field: str, value: float) -> None:
    """Check observations and alternate anchors in the same canonical units."""

    _Finite(value)

    if field == "relative_spread" and not 0 <= value < 20000:
        raise ValueError("expected a valid two-sided relative spread")

    if field in ("depth_fraction", "drawdown") and not 0 <= value <= 1:
        raise ValueError("expected a fraction between zero and one")

    if field == "modified_duration" and value < 0:
        raise ValueError("negative duration outside the fixed bullet study")


def Compare(
    profile: str, field: str, value: float, *, unit: str, anchors: Anchors | None = None,
) -> Comparison:
    """Compare three shapes on valid observed values with optional scenario anchors.

    The listed, plain bullet and nonfinancial corporate scopes mirror #388.
    Use only already screened observations with known dates and lineage.
    """

    if field not in PROFILES.get(profile, ()):
        raise ValueError("unsupported field or profile")

    baseline = CANDIDATES[field]

    if anchors is None:
        anchors = baseline

    else:
        for knot in (anchors.calm, anchors.midpoint, anchors.stress):
            _Domain(field, knot)

        if anchors.unit != baseline.unit:
            raise ValueError("expected canonical anchor units")

        if baseline.calm < baseline.stress:
            ordered = anchors.calm < anchors.midpoint < anchors.stress

        else:
            ordered = anchors.calm > anchors.midpoint > anchors.stress

        if not ordered:
            raise ValueError("anchors must preserve the direction of risk")

    if unit == "percentage points" and field in ("relative_spread", "yield_premium"):
        _Finite(value)
        value *= 100

    elif unit != anchors.unit:
        raise ValueError("unexpected factor unit")

    _Domain(field, value)
    span = anchors.stress - anchors.calm
    _Finite(span)
    midpoint = (anchors.midpoint - anchors.calm) / span

    if not 0 < midpoint < 1:
        raise ValueError("indistinguishable anchors at binary64 precision")

    position = min(1.0, max(0.0, (value - anchors.calm) / span))

    if position <= midpoint:
        piecewise = 0.5 * position / midpoint

    else:
        piecewise = 0.5 + 0.5 * (position - midpoint) / (1 - midpoint)

    return Comparison(value, position, cast(float, _SMOOTH(position)), piecewise)


@dataclass(frozen=True, slots=True)
class Classification:
    """Historical output semantics for a supplied scalar, independent of evidence quality."""

    coordinate: float
    points: int
    label: str
    grades: tuple[tuple[str, float], ...]
    peak: float

    def WeakSupport(self, threshold: float) -> bool:
        """Flag weak classification support without changing the historical winner."""

        _Finite(threshold)

        if not 0 <= threshold <= 1:
            raise ValueError("expected a unit threshold")

        return self.peak < threshold


def Classify(coordinate: float) -> Classification:
    """Map any candidate's final coordinate with the historical exact-last policy."""

    _Finite(coordinate)
    result = _OUTPUT.Fuzzify(coordinate, _POLICY)

    return Classification(
        coordinate,
        round(100 * coordinate),
        result.selectedTerms[0].name,
        tuple((item.term.name, cast(float, item.grade)) for item in result.memberships),
        cast(float, result.confidence),
    )


def Experiment() -> None:
    """Show six shape comparisons and two independent final-coordinate probes."""

    print("field,observation,unit,linear,smooth,piecewise")

    for field, anchors in CANDIDATES.items():
        result = Compare("CORPORATE", field, anchors.midpoint, unit=anchors.unit)
        print(
            f"{field},{result.observation},{anchors.unit},"
            f"{result.linear:.6f},{result.smooth:.6f},{result.piecewise:.6f}"
        )

    for coordinate in (0.17, 0.3701):
        print(Classify(coordinate))


if __name__ == "__main__":
    Experiment()
