"""Offline cross-checks for the #390 experiment and the shared directional scale."""

from dataclasses import FrozenInstanceError, replace
from math import inf, nan, nextafter

import pytest
from fuzzyroutines.linguistic import LinguisticScale

from research.bond_risk.memberships import (
    _OUTPUT,
    _POLICY,
    CANDIDATES,
    Classify,
    Compare,
    Experiment,
)
from tksbrokerapi import TradeRoutines as trade

_NAMES = ("Min", "Low", "Med", "High", "Max")


def _Parity(coordinate: float) -> None:
    """Compare every grade and the selected term against the deployed compatibility facade."""

    actual = Classify(coordinate)
    levels = trade.FUZZY_SCALE.levels
    expected = tuple((level["name"], level["fSet"].mFunction.mju(coordinate)) for level in levels)
    assert actual.grades == expected, f"Grade drift at {coordinate!r}"
    assert tuple(name for name, _ in actual.grades) == _NAMES
    assert actual.label == trade.FUZZY_SCALE.Fuzzy(coordinate)["name"], f"Winner drift at {coordinate!r}"
    assert actual.peak == max(grade for _, grade in expected)


def test_UniversalScaleGrid():
    """Measure 50,005 grades without mutating signal settings or directional outputs."""

    def Snapshot():
        """Freeze scalar evidence and identities rather than retaining mutable references."""

        return (
            id(trade.FUZZY_SCALE),
            tuple(
                (id(level["fSet"]), level["name"], level["fSet"].mFunction.accuracy)
                for level in trade.FUZZY_SCALE.levels
            ),
            trade.RiskLong(17, 100, 0), trade.RiskShort(17, 100, 0),
        )

    before = Snapshot()

    for index in range(10001):
        _Parity(index / 10000)

    assert Snapshot() == before
    assert _OUTPUT is not trade.FUZZY_SCALE

    with pytest.raises(FrozenInstanceError):
        _OUTPUT.terms = ()

    with pytest.raises(FrozenInstanceError):
        _POLICY.tieTolerance = 1

    with pytest.raises(TypeError):
        CANDIDATES["drawdown"] = CANDIDATES["interest_cover"]

    assert Classify(0.37).label == "Low" and Snapshot() == before


def test_AnalyticalBreakpoints():
    """Probe the exact binary64 branch points, their decimal labels and both neighboring floats."""

    knots = {0, 0.17, 0.20, 0.23, 0.34, 0.37, 0.40, 0.60, 0.63, 0.66, 0.77, 0.80, 0.83, 0.86, 0.95, 1}
    knots.add((0.77 + 0.95) / 2)

    for left, start, end in ((0.17, 0.23, 0.34), (0.34, 0.40, 0.60), (0.60, 0.66, 0.77)):
        right = end + start - left
        knots.update(((left + start) / 2, right, (end + right) / 2))

    for knot in knots:
        for point in (nextafter(knot, -inf), knot, nextafter(knot, inf)):
            if 0 <= point <= 1:
                _Parity(point)

            else:
                with pytest.raises(ValueError):
                    Classify(point)


def test_ExactLastWinnerAndNearTie():
    """A synthetic triple tie separates historical last from the generic first policy."""

    terms = tuple(replace(_OUTPUT.terms[0], name=name) for name in _NAMES[:3])
    equal = LinguisticScale(terms)
    assert equal.Fuzzify(0).selectedTerms == terms[:1]

    for value in (0, 0.17, 1):
        result = equal.Fuzzify(value, _POLICY)
        assert result.tiedTerms == terms and result.selectedTerms == terms[-1:]

    assert _POLICY.tieTolerance == _POLICY.minimumConfidence == 0
    near = Classify(0.37)
    assert 0 < dict(near.grades)["Low"] - dict(near.grades)["Med"] < 1e-14
    assert near.label == "Low"
    crossing = Classify(0.3701)
    assert crossing.label == "Med" and crossing.points == near.points == 37
    assert crossing.coordinate == 0.3701


def test_WeakSupportAndTail():
    """Keep the original peak and positive Min tail even with a weak winner."""

    weak = Classify(0.17)
    assert weak.label == "Min" and weak.points == 17
    assert weak.peak == pytest.approx(0.0021295898943666483)
    assert sum(grade for _, grade in weak.grades) == weak.peak
    assert weak.WeakSupport(0.05) and not weak.WeakSupport(weak.peak)
    assert Classify(0).points == 0 and Classify(1).points == 100
    assert dict(Classify(1).grades)["Min"] > 0
    assert sum(grade for _, grade in Classify(0.23).grades) > 1

    with pytest.raises(ValueError):
        weak.WeakSupport(1.1)


@pytest.mark.parametrize("value", [-0.01, 1.01, nan, inf, -inf, True, None, "0.17"])
def test_InvalidCoordinate(value):
    """No substitution, clipping or text coercion at the historical output scale."""

    with pytest.raises((TypeError, ValueError)):
        Classify(value)


@pytest.mark.parametrize("field", tuple(CANDIDATES))
def test_AdverseMemberships(field):
    """All candidates increase along the predeclared risk direction, including inverse factors."""

    anchors = CANDIDATES[field]
    observations = [
        anchors.calm + (anchors.stress - anchors.calm) * index / 100
        for index in range(101)
    ]
    curve = [Compare("CORPORATE", field, value, unit=anchors.unit) for value in observations]

    for shape in ("linear", "smooth", "piecewise"):
        grades = [getattr(row, shape) for row in curve]
        assert grades[0] == 0 and grades[-1] == 1
        assert grades == sorted(grades), f"Direction reversed for {shape} of {field}"

    knee = Compare("CORPORATE", field, anchors.midpoint, unit=anchors.unit)
    assert knee.piecewise == 0.5 and knee.linear != knee.smooth


def test_FactorExamplesAndSaturation():
    """Check independent examples, unit conversion and valid signed extremes."""

    width = Compare("EQUITY", "relative_spread", 0.2, unit="percentage points")
    assert width == Compare("SOVEREIGN", "relative_spread", 20, unit="bp of midpoint")
    assert (width.linear, width.smooth, width.piecewise) == pytest.approx((0.20, 0.08, 0.50))
    premium = Compare("CORPORATE", "yield_premium", 1.5, unit="percentage points")
    assert premium.observation == 150
    assert Compare("CORPORATE", "yield_premium", -15, unit="bp").linear == 0
    assert Compare("CORPORATE", "interest_cover", -2, unit="ratio").smooth == 1
    assert Compare("SOVEREIGN", "modified_duration", 35, unit="years").piecewise == 1
    assert Compare("CORPORATE", "interest_cover", 40, unit="ratio").piecewise == 0


@pytest.mark.parametrize(("profile", "field", "value", "unit"), [
    ("SOVEREIGN", "interest_cover", 2, "ratio"),
    ("EQUITY", "yield_premium", 10, "bp"),
    ("UNKNOWN", "relative_spread", 10, "bp of midpoint"),
    ("CORPORATE", "relative_spread", -1, "bp of midpoint"),
    ("CORPORATE", "relative_spread", 20000, "bp of midpoint"),
    ("CORPORATE", "modified_duration", -1, "years"),
    ("CORPORATE", "modified_duration", 1, "days"),
    ("CORPORATE", "drawdown", -0.01, "loss fraction"),
    ("CORPORATE", "depth_fraction", 1.1, "fraction"),
    ("CORPORATE", "depth_fraction", None, "fraction"),
    ("CORPORATE", "yield_premium", nan, "bp"),
    ("CORPORATE", "yield_premium", inf, "bp"),
    ("CORPORATE", "yield_premium", 1e308, "percentage points"),
])
def test_InvalidFactor(profile, field, value, unit):
    """Reject missing, inapplicable and corrupt inputs before the saturation step."""

    with pytest.raises((TypeError, ValueError)):
        Compare(profile, field, value, unit=unit)


def test_ExperimentOutput(capsys):
    """Keep the command-line evidence synchronized with the study."""

    Experiment()
    output = capsys.readouterr().out
    assert "relative_spread,20,bp of midpoint,0.200000,0.080000,0.500000" in output
    assert "points=37, label='Med'" in output


def test_ScenarioAnchorsAreLocal():
    """An alternate economic threshold cannot change the output scale or another experiment."""

    baseline = CANDIDATES["depth_fraction"]
    original = Classify(0.17)
    scenario = replace(baseline, midpoint=0.25)
    trial = Compare("CORPORATE", "depth_fraction", 0.25, unit="fraction", anchors=scenario)
    control = Compare("CORPORATE", "depth_fraction", 0.25, unit="fraction")
    assert trial.piecewise == 0.5 and control.piecewise > 0.5
    assert Classify(0.17) == original and CANDIDATES["depth_fraction"].midpoint == 0.75

    for invalid in (
        replace(baseline, calm=0, stress=1), replace(baseline, midpoint=0),
        replace(baseline, stress=-1), replace(baseline, unit="percent"),
    ):
        with pytest.raises(ValueError):
            Compare("CORPORATE", "depth_fraction", 0.25, unit="fraction", anchors=invalid)

    narrow = replace(CANDIDATES["yield_premium"], midpoint=1e-250, stress=1e250)

    with pytest.raises(ValueError, match="indistinguishable"):
        Compare("CORPORATE", "yield_premium", 5, unit="bp", anchors=narrow)


@pytest.mark.parametrize(("field", "unit", "observed", "linear", "smooth"), [
    ("relative_spread", "bp of midpoint", 20, 0.20, 0.08),
    ("depth_fraction", "fraction", 0.75, 0.25, 0.125),
    ("drawdown", "loss fraction", 0.1, 0.25, 0.125),
    ("modified_duration", "years", 3, 0.30, 0.18),
    ("yield_premium", "bp", 150, 0.25, 0.125),
    ("interest_cover", "ratio", 1, 0.80, 0.92),
])
def test_ReportedComparisons(field, unit, observed, linear, smooth):
    """Independently pin each grade in the six-observation research table."""

    result = Compare("CORPORATE", field, observed, unit=unit)
    assert (result.linear, result.smooth, result.piecewise) == pytest.approx((linear, smooth, 0.5))
