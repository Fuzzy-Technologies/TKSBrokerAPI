"""Offline adversarial controls for the synthetic #391 evidence experiment."""

from dataclasses import replace
from datetime import timedelta
from fractions import Fraction

import pytest

from research.bond_risk.evidence import (
    AS_OF,
    BUDGETS,
    Evaluate,
    Experiment,
    Policy,
    Profile,
)

_FULL = Profile("FULL")
_ADAPTIVE = Policy("Adaptive")
_CUSTOM = Policy("Custom", "mask-v1", "researcher", "imputation stress", AS_OF)
_UPPER = replace(_CUSTOM, mode="Conservative", rationale="upper endpoint of the allowed range")


def _Study(rows, policy=_ADAPTIVE):
    """Hold all five initial budgets constant."""

    return Evaluate(rows, BUDGETS, AS_OF, policy)


def test_ProviderProfiles():
    """The same issuer can look less risky after a provider loses adverse observations."""

    full = _Study(_FULL)
    sparse = _Study(Profile("SPARSE"))
    assert full.total.Comparable == Fraction(145, 4), "Full provider reference changed"
    assert sparse.states["agency_rating"] == "empty_list", "An empty list cannot stand for a low grade"
    assert sparse.states["turnover"] == "unsupported", "Unavailable capability lost"
    assert sparse.states["broker_risk"] == "omitted", "Omitted opinion lost"
    assert sparse.groups["credit"].observed == Fraction(2, 3), "Issue grade must remain applicable"
    assert sparse.groups["liquidity"].score is None, "A completely missing group must abstain"
    assert sparse.total.score == 9 and sparse.total.Comparable is None, "Partial estimate entered ranking"
    assert sparse.total.observed == sparse.total.usable == Fraction(5, 8), "Redistribution inflated coverage"
    assert sparse.total.bounds == (Fraction(45, 8), Fraction(345, 8)), "Unobserved endpoints changed"
    assert sparse.total.original["issuer_rating"] == Fraction(1, 8), "Initial weight was lost"
    assert sparse.total.redistributed["issuer_rating"] == Fraction(1, 5), "Wrong conditional mass"


def test_CorporateVersusSovereignDenominator():
    """Use a 2:1:1 credit slice with a genuine zero, issue grade and missing corporate-only issuer grade."""

    payment = replace(_FULL[4], weight=2)
    grade = replace(_FULL[1], state="validated_user", source="verified release supplied by caller")
    missing = replace(_FULL[0], points=None, state="empty_list", raw=())
    rows = (payment, grade, missing)
    policy = replace(_CUSTOM, fills=(("issuer_rating", "imputed", 50),))
    adaptive = Evaluate(rows, {"credit": 1}, AS_OF, Policy("Adaptive")).groups["credit"]
    imputed = Evaluate(rows, {"credit": 1}, AS_OF, policy).groups["credit"]
    sovereign = Evaluate(
        (payment, grade, replace(missing, state="not_applicable")), {"credit": 1}, AS_OF, Policy("Adaptive"),
    ).groups["credit"]
    assert adaptive.observed == imputed.observed == Fraction(3, 4), "Observed mass must remain three quarters"
    assert adaptive.score == Fraction(70, 3) and imputed.score == 30, "Scenario failed to distinguish observed zero"
    assert imputed.usable == 1 and imputed.Comparable is None, "Imputation became observational evidence"
    assert sovereign.observed == 1 and sovereign.Comparable == Fraction(70, 3), "Sovereign denominator changed"


@pytest.mark.parametrize("state", ["conflicting", "invalid", "stale", "unsupported", "omitted"])
def test_CriticalGapsWithholdComparison(state):
    """Separate adaptive diagnostics from strict abstention and keep original source timestamps."""

    rows = tuple(replace(row, state=state) if row.field == "payment_status" else row for row in _FULL)
    strict = _Study(rows, Policy("Strict"))
    adaptive = _Study(rows)
    assert strict.groups["credit"].score is strict.total.score is None, "Strict must block the affected group and total"
    assert adaptive.total.score is not None and adaptive.total.Comparable is None, "Critical gap was hidden"
    assert "required:payment_status" in adaptive.total.warnings, "Required field must be named"
    assert adaptive.rows[4].raw == "current" and adaptive.rows[4].available_at == _FULL[4].available_at, "Source lost"


@pytest.mark.parametrize("mode", ["Strict", "Adaptive", "Conservative", "Custom"])
def test_DefaultSurvivesOptionalMaskAndZeroWeight(mode):
    """A critical state precedes both numeric weighting and user scenarios."""

    rows = list(_FULL)
    rows[0] = replace(rows[0], state="omitted")
    rows[4] = replace(rows[4], raw="default", points=100, weight=0)
    policy = {
        "Strict": Policy("Strict"), "Adaptive": Policy("Adaptive"),
        "Custom": replace(_CUSTOM, fills=(("payment_status", "overridden", 0),)),
        "Conservative": replace(_UPPER, fills=(("issuer_rating", "assumed", 100),)),
    }[mode]
    result = _Study(tuple(rows), policy)
    assert result.policy == policy and result.rows[4].raw == "default", "A scenario replaced the original"
    assert "unresolved_default" in result.total.warnings, "Known default was masked"
    assert result.groups["credit"].score is result.total.score is None, "Weighted averaging hid the default"


def test_ReplacementCannotChangeHistory():
    """An authenticated scenario is still separate from genuine evidence."""

    policy = replace(_CUSTOM, fills=(("agency_rating", "overridden", 0),))
    study = _Study(_FULL, policy)
    assert study.total.observed == 1 and study.total.Comparable is None, "Scenario was treated as a measured result"
    assert study.total.score == Fraction(110, 4) and study.rows[1].points == 70, "Raw observation changed"
    assert study.policy.author == "researcher" and study.policy.revision == "mask-v1", "Policy provenance lost"


@pytest.mark.parametrize("policy", [
    Policy("Unknown"), Policy("Custom"), replace(_UPPER, rationale=""), replace(_CUSTOM, revision=""),
    replace(_CUSTOM, issued_at=AS_OF + timedelta(seconds=1)),
    replace(_CUSTOM, fills=(("invented", "imputed", 25),)),
    replace(_CUSTOM, fills=(("agency_rating", "imputed", True),)),
    replace(_CUSTOM, fills=(("agency_rating", "imputed", 101),)),
    replace(_CUSTOM, fills=(("agency_rating", "imputed", 20),) * 2),
    replace(_CUSTOM, fills=(("payment_status", "imputed", 25),)),
    replace(_UPPER, fills=(("agency_rating", "assumed", 0),)),
    replace(_UPPER, fills=(("payment_status", "overridden", 100),)),
])
def test_InvalidPolicies(policy):
    """Reject unversioned, contradictory or unsupported scenario inputs."""

    with pytest.raises(ValueError):
        _Study(Profile("SPARSE"), policy)


def test_ConservativeRequiresSupportedAssumptions():
    """An authorized upper scenario needs explicit support for every missing positive-weight field."""

    sparse = Profile("SPARSE")
    partial = replace(_UPPER, fills=(("agency_rating", "assumed", 100),))
    complete = replace(partial, fills=partial.fills + (("turnover", "assumed", 100), ("broker_risk", "assumed", 100)))
    result = _Study(sparse, complete).total
    assert _Study(sparse, partial).total.score is None, "Unspecified assumptions entered the estimate"
    assert result.observed == Fraction(5, 8) and result.usable == 1, "Conservative coverage was inflated"
    assert result.score == result.bounds[1] and result.Comparable is None, "Upper endpoint became comparable"


def test_TimeAndDenominatorGuards():
    """The cutoff is inclusive for release, exclusive for expiry and applies before coverage."""

    rows = list(_FULL)
    rows[0] = replace(rows[0], available_at=AS_OF + timedelta(seconds=1))
    rows[1] = replace(rows[1], expires_at=AS_OF)
    result = _Study(tuple(rows))
    assert result.states["issuer_rating"] == "future" and result.states["agency_rating"] == "stale", "Cutoff leaked"
    assert result.total.observed == Fraction(3, 4), "Stale and future observations were counted"
    zero = Evaluate(_FULL, dict.fromkeys(BUDGETS, 0), AS_OF, Policy("Adaptive")).total
    assert zero.observed is zero.usable is zero.bounds is zero.score is None, "An empty denominator became zero risk"
    assert "no_applicable_weight" in zero.warnings, "Empty denominator requires a diagnostic"

    with pytest.raises(ValueError):
        _Study((*_FULL, _FULL[0]))

    with pytest.raises(ValueError):
        Evaluate(_FULL, BUDGETS | {"credit": -1}, AS_OF, Policy("Adaptive"))


def test_MaskingStress():
    """A transparent paired counterexample must reproduce without network access or random state."""

    lines = Experiment().splitlines()
    cases = {line.split()[0]: dict(zip(lines[0].split(), line.split(), strict=True)) for line in lines[1:]}
    assert len(cases) == 18, "Missing a provider, factor, group or stress mask"
    assert cases["FULL"]["level"] == "Low" and cases["SPARSE"]["level"] == "Min", "Historical scale changed"
    assert cases["top-8"]["adaptive"] == cases["top-8"]["conservative"] == "-", "No evidence requires abstention"
    assert cases["selective"]["drift"] == cases["stale"]["drift"] == "-109/4", "Adverse mask changed"
    assert cases["random"]["drift"] == "31/4" and cases["credit"]["strict"] == "-", "Group result changed"
    assert sum(case["reversal"] == "1" for case in cases.values()) == 12, "Unexpected reversal count"
    assert sum(case["down"] == "1" for case in cases.values()) == 8, "Unexpected downward label count"
    assert sum(case["comparable"] != "-" for case in cases.values()) == 1, "Sparse rows entered rankings"


def test_FutureDefaultCannotLeakButStalenessCannotCure():
    """Only dated unresolved default evidence can veto a diagnostic."""

    rows = list(_FULL)
    rows[4] = replace(rows[4], raw="default", points=100, published_at=AS_OF + timedelta(seconds=1))
    future = _Study(tuple(rows))
    assert future.states["payment_status"] == "future", "Premature publication entered observations"
    assert "unresolved_default" not in future.total.warnings, "Future information altered the veto"
    assert future.total.Comparable is None, "A genuinely unknown status became comparable"
    rows[4] = replace(rows[4], published_at=AS_OF, expires_at=AS_OF)
    stale = _Study(tuple(rows))
    assert "unresolved_default" in stale.total.warnings and stale.total.score is None, "Staleness implied a cure"


def test_InapplicableGroupAndUnratedCorporate():
    """Excluding an opinion block is different from losing every applicable corporate grade."""

    rows = list(_FULL)
    rows[0] = replace(rows[0], state="empty_list", raw=(), points=None)
    rows[1] = replace(rows[1], state="empty_list", raw=(), points=None)
    rows[3] = replace(rows[3], state="not_applicable")
    result = _Study(tuple(rows))
    assert result.groups["broker_assessment"].observed is None, "An excluded group acquired a denominator"
    assert result.groups["credit"].observed == Fraction(1, 3), "Unrated corporate grades disappeared"
    assert result.total.observed == Fraction(5, 7), "Excluded assessments and unavailable grades were conflated"
    assert result.total.Comparable is None, "Unavailable agency evidence became comparable"
