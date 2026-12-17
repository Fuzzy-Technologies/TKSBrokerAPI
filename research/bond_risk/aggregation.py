"""Research #392. Matched synthetic inputs, incomplete hypotheses and explicit event controls."""

from dataclasses import dataclass
from fractions import Fraction
from math import isfinite
from statistics import median
from time import process_time
from timeit import repeat
from typing import TypedDict

from fuzzyroutines import (
    ContinuousUniverse,
    IntegrationDomain,
    NegationPolicy,
    SNormPolicy,
    TNormPolicy,
)
from fuzzyroutines.exceptions import UndefinedResultError
from fuzzyroutines.inference import (
    AffineConsequent,
    AllOf,
    AnyOf,
    ConstantConsequent,
    FuzzyVariable,
    InferencePolicy,
    MamdaniModel,
    MamdaniResult,
    MamdaniRule,
    SugenoModel,
    SugenoResult,
    SugenoRule,
    TermCondition,
)
from fuzzyroutines.presets import CreateUniversalFuzzyScale


def Mean(rows: tuple[tuple[str, float, float], ...]) -> float:
    """Combine distinct (evidence ID, normalized risk, mass) triples without intermediate overflow."""

    seen = set()
    total = mass = Fraction(0)

    for name, risk, weight in rows:
        if not name or name in seen:
            raise ValueError("missing or duplicate evidence ID")

        if type(risk) not in (int, float) or not 0 <= risk <= 1:
            raise ValueError("invalid risk")

        if type(weight) not in (int, float) or not isfinite(weight) or weight < 0:
            raise ValueError("invalid mass")

        seen.add(name)
        total += Fraction(risk) * Fraction(weight)
        mass += Fraction(weight)

    if not mass:
        raise ValueError("zero total mass")

    return float(total / mass)


@dataclass(frozen=True, slots=True)
class Decision:
    """Parallel experimental constraints, with veto taking precedence for comparison."""

    event: str
    raw: float | None
    floor: float | None
    comparable: float | None


class Comparison(TypedDict):
    """Typed research evidence returned by one matched comparison."""

    groups: dict[str, float]
    strengths: tuple[float, ...]
    traces: tuple[MamdaniResult, SugenoResult, SugenoResult] | tuple[()]
    controls: dict[str, Decision]


def Constrain(raw: float | None, event: str) -> Decision:
    """Preserve externally verified unresolved defaults even when the rules abstain."""

    if event not in ("clear", "technical_delay", "cured", "unresolved_default"):
        raise ValueError("unknown payment status")

    if raw is not None and (type(raw) not in (int, float) or not 0 <= raw <= 1):
        raise ValueError("invalid model output")

    if event == "unresolved_default":
        return Decision(event, raw, 1.0, None)

    return Decision(event, raw, raw, raw)


_SCALE = CreateUniversalFuzzyScale()


def _ScaleUniverse() -> ContinuousUniverse:
    """Require the continuous domain used by the declared universal scale."""

    universe = _SCALE.terms[0].fuzzySet.universe

    if not isinstance(universe, ContinuousUniverse):
        raise TypeError("the universal fuzzy scale must use a continuous universe")

    return universe


_UNIVERSE = _ScaleUniverse()
_INPUTS = tuple(FuzzyVariable(name, _SCALE.terms) for name in ("credit", "liquidity", "market", "rate"))
_LOGIC = InferencePolicy(TNormPolicy("logic"), SNormPolicy("logic"), NegationPolicy("standard"))
_HIGH = (TermCondition("liquidity", "High"), TermCondition("market", "High"))
_LOW = tuple(TermCondition(name, "Low") for name in ("credit", "liquidity", "rate"))
_RULES = (
    ("credit stress", TermCondition("credit", "Max"), "Max", 1.0, 1.0),
    ("joint stress", AllOf(_HIGH), "Max", 1.0, 1.0),
    ("low exposures", AllOf(_LOW), "Low", 0.25, 1.0),
    ("either stress", AnyOf(_HIGH), "High", 0.70, 0.5),
)
_MAMDANI = MamdaniModel(
    _INPUTS, FuzzyVariable("total", _SCALE.terms),
    tuple(MamdaniRule(name, condition, term, weight) for name, condition, term, _, weight in _RULES),
    _LOGIC, _LOGIC.conjunction, _LOGIC.disjunction,
)


def _Sugeno(first_order: bool) -> SugenoModel:
    """Blend each singleton equally with the group mean for the affine sensitivity control."""

    coefficients = tuple((item.name, 0.125) for item in _INPUTS)
    rules = tuple(
        SugenoRule(
            name, condition,
            AffineConsequent(value / 2, coefficients) if first_order else ConstantConsequent(value),
            weight,
        )
        for name, condition, _, value, weight in _RULES
    )
    return SugenoModel(_INPUTS, rules, _LOGIC, _UNIVERSE)


_ZERO = _Sugeno(False)
_FIRST = _Sugeno(True)


def Compare(
    *, interest_cover: float, relative_spread: float, depth_fraction: float,
    drawdown: float, modified_duration: float, event: str,
) -> Comparison:
    """Evaluate five observed adverse grades. Missing evidence is outside this matched design."""

    rows = (
        ("interest_cover", interest_cover, 1), ("relative_spread", relative_spread, 1),
        ("depth_fraction", depth_fraction, 1), ("drawdown", drawdown, 1),
        ("modified_duration", modified_duration, 1),
    )
    flat = Mean(rows)
    groups = {
        "credit": interest_cover, "liquidity": Mean(rows[1:3]),
        "market": drawdown, "rate": modified_duration,
    }
    hierarchy = Mean(tuple((key, value, 1) for key, value in groups.items()))

    try:
        zero = _ZERO.Evaluate(groups)

    except UndefinedResultError:
        # All three models share exactly the same antecedents and firing weights.
        traces: tuple[MamdaniResult, SugenoResult, SugenoResult] | tuple[()] = ()
        strengths: tuple[float, ...] = (0.0,) * len(_RULES)
        values: tuple[float | None, float | None, float | None] = (None, None, None)

    else:
        mamdani = _MAMDANI.Evaluate(groups, IntegrationDomain(0, 1))
        first = _FIRST.Evaluate(groups)
        traces = (mamdani, zero, first)
        strengths = tuple(float(rule.firingStrength) for rule in zero.rules)
        values = (
            None if mamdani.value is None else float(mamdani.value),
            float(zero.value),
            float(first.value),
        )

    names = ("flat", "hierarchy", "mamdani", "zero", "first")
    results = zip(names, (flat, hierarchy, *values), strict=True)

    return {
        "groups": groups,
        "strengths": strengths,
        "traces": traces,
        "controls": {name: Constrain(value, event) for name, value in results},
    }


def Costs() -> dict[str, float]:
    """Median CPU microseconds per evaluation in five short batches. Exclude construction."""

    groups = {"credit": 0.8, "liquidity": 0.225, "market": 0.25, "rate": 0.3}
    rows = tuple((key, value, 1) for key, value in groups.items())
    domain = IntegrationDomain(0, 1)
    tasks = {
        "mean": lambda: Mean(rows),
        "zero": lambda: _ZERO.Evaluate(groups),
        "first": lambda: _FIRST.Evaluate(groups),
        "mamdani": lambda: _MAMDANI.Evaluate(groups, domain),
    }
    return {
        name: round(1e6 * median(repeat(task, timer=process_time, repeat=5, number=20)) / 20, 2)
        for name, task in tasks.items()
    }


def Main() -> None:
    """Display the matched example without timing noise."""

    sample = Compare(
        interest_cover=0.8, relative_spread=0.2, depth_fraction=0.25,
        drawdown=0.25, modified_duration=0.3, event="clear",
    )
    print(sample["groups"], sample["strengths"])

    for model, decision in sample["controls"].items():
        print(model, decision)


if __name__ == "__main__":
    Main()
