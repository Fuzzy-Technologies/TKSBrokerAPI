"""Hand calculations and counterexamples for the research-only #392 candidates."""

from dataclasses import replace
from math import inf, nan, nextafter

import pytest
from fuzzyroutines.exceptions import (
    InvalidDomainError,
    InvalidParameterError,
    NumericalError,
)
from fuzzyroutines.inference import AffineConsequent

from research.bond_risk.aggregation import _MAMDANI, _ZERO, Compare, Constrain, Mean


def _Run(credit, liquidity, market, rate, event="clear"):
    """Match both liquidity observations to make group-level controls transparent."""

    return Compare(
        interest_cover=credit, relative_spread=liquidity, depth_fraction=liquidity,
        drawdown=market, modified_duration=rate, event=event,
    )


def test_MatchedCoordinates():
    """Equal factor mass equals budgets 1, 2, 1, 1. Equal group mass changes the result."""

    result = Compare(
        interest_cover=0.8, relative_spread=0.2, depth_fraction=0.25,
        drawdown=0.25, modified_duration=0.3, event="clear",
    )
    groups = result["groups"]
    assert groups == {"credit": 0.8, "liquidity": 0.225, "market": 0.25, "rate": 0.3}
    assert result["strengths"] == pytest.approx((1 / 18, 0, 0, 0))
    controls = result["controls"]
    equivalent = Mean(tuple((key, value, 2 if key == "liquidity" else 1) for key, value in groups.items()))
    assert equivalent == controls["flat"].raw == 0.36
    assert controls["hierarchy"].raw == 0.39375
    assert controls["first"].raw == 0.696875
    assert controls["zero"].raw == 1
    assert controls["mamdani"].raw == pytest.approx(0.8948809523809523, abs=1e-12)


def test_MaximumCreditIsNotAnEvent():
    """Integrate the full Max shoulder by hand and check declared rule order."""

    result = _Run(1, 0, 0, 0)
    mamdani, zero, first = result["traces"]

    for trace in result["traces"]:
        assert [rule.firingStrength for rule in trace.rules] == [1, 0, 0, 0]

    moment = 0.77 * 0.09 + 0.18 ** 2 * 17 / 48 + (1 - 0.95 ** 2) / 2
    assert mamdani.value == pytest.approx(moment / 0.14, abs=1e-12)
    assert zero.value == 1
    assert first.value == 0.625
    assert result["controls"]["first"].comparable == 0.625


@pytest.mark.parametrize("event", ["clear", "technical_delay", "cured", "unresolved_default"])
def test_CriticalFactPrecedesArithmetic(event):
    """The event comes from the evidence layer, independently of any computed grade."""

    raw = Mean(tuple((str(index), int(index == 0), 1) for index in range(9)))
    assert raw == 1 / 9
    decisions = _Run(0.25, 0.25, 0.25, 0.25, event)["controls"]
    assert decisions["mamdani"].raw == pytest.approx(0.285)
    assert decisions["zero"].raw == 0.25

    for decision in (Constrain(raw, event), *decisions.values()):
        assert decision.event == event
        assert decision.raw < 0.30

        if event == "unresolved_default":
            assert decision.floor == 1 and decision.comparable is None

        else:
            assert decision.floor == decision.comparable == decision.raw


def test_ConflictAndJointRisk():
    """Compare AND and OR with equal inputs and with just one adverse exposure."""

    joint = _Run(0.5, 0.7, 0.7, 0.5)
    assert joint["strengths"] == (0, 1, 0, 0.5)
    assert joint["controls"]["zero"].raw == pytest.approx((1 + 0.5 * 0.7) / 1.5)
    assert joint["controls"]["first"].raw == 0.75
    conflict = _Run(0.25, 0.25, 0.7, 0.25)
    assert conflict["strengths"] == (0, 0, 1, 0.5)
    assert conflict["controls"]["zero"].raw == pytest.approx((0.25 + 0.5 * 0.7) / 1.5)
    assert conflict["controls"]["first"].raw == pytest.approx(0.38125)


def test_ZeroSupportAndBoundaryJump():
    """A sole weak antecedent can produce a maximal singleton. Never convert abstention to zero."""

    boundary = _Run(0.77, 0, 0, 0, "unresolved_default")
    assert boundary["strengths"] == (0, 0, 0, 0)

    for name in ("zero", "first", "mamdani"):
        decision = boundary["controls"][name]
        assert decision.raw is None and decision.floor == 1 and decision.comparable is None

    nearby = _Run(nextafter(0.77, 1), 0, 0, 0)
    assert 0 < nearby["strengths"][0] < 1e-25
    assert nearby["controls"]["zero"].raw == 1


def test_MonotonicityCounterexample():
    """A rise in both adverse grades can decrease the centroid despite a rising mean."""

    before = _Run(0.5, 0.64, 0.64, 0.5)["controls"]
    after = _Run(0.5, 0.7, 0.7, 0.5)["controls"]
    assert before["flat"].raw < after["flat"].raw
    assert before["mamdani"].raw > after["mamdani"].raw


def test_DuplicateRulesAndOrder():
    """Max union is idempotent. Repeated singleton evidence changes its relative mass."""

    result = _Run(0.25, 0.25, 0.7, 0.25)
    mamdani, zero, _ = result["traces"]

    for model, trace in ((_MAMDANI, mamdani), (_ZERO, zero)):
        reversed_model = replace(model, rules=model.rules[::-1], inputs=model.inputs[::-1])
        options = {"integrationDomain": mamdani.integrationDomain} if model is _MAMDANI else {}
        assert reversed_model.Evaluate(result["groups"], **options).value == pytest.approx(trace.value)

    doubled = replace(_ZERO, rules=_ZERO.rules + (replace(_ZERO.rules[-1], name="copy"),))
    repeated = doubled.Evaluate(result["groups"])
    assert repeated.rules[-1].firingStrength == repeated.rules[-2].firingStrength == 0.5
    assert repeated.value == pytest.approx((0.25 + 0.7) / 2)
    extra = replace(_MAMDANI, rules=_MAMDANI.rules + (replace(_MAMDANI.rules[-1], name="copy"),))
    assert extra.Evaluate(result["groups"], mamdani.integrationDomain).value == pytest.approx(mamdani.value)


def test_WeightAndEvidenceContracts():
    """Scale and ordering preserve the matched mean even at large finite masses."""

    rows = (("a", 0.25, 1), ("b", 1, 2))
    assert Mean(rows) == Mean(rows[::-1]) == Mean((("a", 0.25, 5e307), ("b", 1, 1e308))) == 0.75

    for invalid in ((), rows + rows, (("a", 1, 0),)):
        with pytest.raises(ValueError):
            Mean(invalid)

    with pytest.raises(ValueError):
        Constrain(0.5, "unverified")


@pytest.mark.parametrize("bad", [nan, inf, -0.01, 1.01, True])
def test_InvalidNumbers(bad):
    """Reject malformed data and coefficients before decision constraints."""

    with pytest.raises(ValueError):
        Constrain(bad, "unresolved_default")

    with pytest.raises(ValueError):
        _Run(bad, 0, 0, 0)

    if bad != 1.01:
        with pytest.raises(ValueError):
            Mean((("a", 1, bad),))

    with pytest.raises((InvalidParameterError, TypeError)):
        replace(_ZERO.rules[0], weight=bad)


def test_AffineDomainFailure():
    """An invalid consequent cannot be rescued by clipping the aggregate."""

    invalid = replace(_ZERO.rules[0], consequent=AffineConsequent(1, (("credit", 1),)))
    model = replace(_ZERO, rules=(invalid,))

    with pytest.raises(InvalidDomainError):
        model.Evaluate({"credit": 1, "liquidity": 0, "market": 0, "rate": 0})


def test_UnderflowIsNotZeroSupport():
    """A positive grade times a tiny positive rule weight may vanish in binary64."""

    tiny = replace(_ZERO.rules[0], weight=nextafter(0, 1))
    model = replace(_ZERO, rules=(tiny,))

    with pytest.raises(NumericalError):
        model.Evaluate({"credit": 0.8, "liquidity": 0, "market": 0, "rate": 0})


def test_TiedConflict():
    """Equal firing strengths preserve both contributions regardless of declaration order."""

    result = _Run(0.20, 0.25, 0.70, 0.25)
    assert result["strengths"] == pytest.approx((0, 0, 0.5, 0.5))
    assert result["controls"]["zero"].raw == pytest.approx(0.475)
