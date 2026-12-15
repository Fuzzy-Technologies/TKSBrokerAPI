"""Offline adversarial controls for the synthetic #391 evidence experiment."""

from dataclasses import asdict, replace
from datetime import timedelta
from fractions import Fraction

import pytest

from research.bond_risk.evidence import (
    AS_OF,
    BUDGETS,
    ArchiveRecord,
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


def _ReplayInput():
    """Prepare an archive grade, a broker lookup and a registry default retrieved one minute after cutoff."""

    rows = list(_FULL)

    for index, source, value, points in ((1, "agency", "BBB", 70), (3, "broker", "HIGH", 90), (4, "registry", "default", 100)):
        rows[index] = replace(
            rows[index], source=source, raw=value, points=points,
            retrieved_at=AS_OF + timedelta(minutes=1),
        )

    return tuple(rows)


def _Record(row):
    """Build the corresponding synthetic source record before testing any mismatches."""

    return ArchiveRecord(
        row.security_id, row.field, row.source, row.raw, row.effective_at, row.published_at,
        row.available_at, row.retrieved_at, row.revision,
    )


def test_VerifiedReplay():
    """Keep actual extraction clocks while retaining a verified breach and excluding a late broker lookup."""

    rows = _ReplayInput()
    unverified = _Study(rows)
    assert unverified.states["agency_rating"] == unverified.states["payment_status"] == "future", "Implicit trust"
    assert "unresolved_default" not in unverified.total.warnings, "Unverified breach leaked into the past"

    verified = (_Record(rows[1]), _Record(rows[4]))
    study = Evaluate(rows, BUDGETS, AS_OF, _ADAPTIVE, verified_archive=verified)
    assert study.verified_archive == verified and study.rows == rows, "Original archive inputs changed"
    assert study.rows[4].retrieved_at == AS_OF + timedelta(minutes=1), "Retrieval was backdated"
    assert study.states["agency_rating"] == study.states["payment_status"] == "observed", "Archive evidence lost"
    assert study.states["broker_risk"] == "future" and study.total.observed == Fraction(7, 8), "Broker backfill"
    assert study.groups["credit"].observed == 1, "Credit evidence was lost"
    assert "unresolved_default" in study.total.warnings, "The known default became a missing-field warning"
    assert study.groups["credit"].score is study.total.score is None, "A default failed to veto the result"


@pytest.mark.parametrize("clock", ["effective_at", "published_at", "available_at"])
@pytest.mark.parametrize("delay", [0, 1])
def test_ArchiveCutoff(clock, delay):
    """Each information clock is inclusive at the cutoff and excludes a one-microsecond delay."""

    rows = list(_ReplayInput())
    timestamp = AS_OF + timedelta(microseconds=delay)
    changes = {clock: timestamp}

    if clock == "published_at":
        changes["available_at"] = timestamp

    rows[4] = replace(rows[4], **changes)
    study = Evaluate(tuple(rows), BUDGETS, AS_OF, _ADAPTIVE, verified_archive=(_Record(rows[4]),))
    assert study.states["payment_status"] == ("future" if delay else "observed"), "Wrong notice boundary"
    assert ("unresolved_default" in study.total.warnings) == (delay == 0), "Default leaked or disappeared"


@pytest.mark.parametrize("changes", [
    {"security_id": "DEMO-BOND-2"}, {"revision": 2}, {"revision": True}, {"source": "agency"},
    {"value": "cured"}, {"published_at": AS_OF}, {"available_at": AS_OF}, {"retrieved_at": AS_OF},
])
def test_ArchiveSubstitution(changes):
    """A verified revision cannot be borrowed by another observation or a different retrieval."""

    rows = _ReplayInput()
    forged = replace(_Record(rows[4]), **changes)

    with pytest.raises(ValueError, match="archive"):
        Evaluate(rows, BUDGETS, AS_OF, _ADAPTIVE, verified_archive=(forged,))


@pytest.mark.parametrize("changes", [
    {"security_id": ""}, {"revision": 0}, {"source": "provider"}, {"state": "validated_user"},
    {"security_id": "DEMO-BOND-2"}, {"group": "structure"},
    {"effective_at": None}, {"published_at": None}, {"retrieved_at": None},
    {"published_at": AS_OF}, {"retrieved_at": AS_OF - timedelta(minutes=3)},
])
def test_InvalidArchiveRecord(changes):
    """A matching record must still carry a complete, coherent and eligible source chain."""

    rows = list(_ReplayInput())
    rows[4] = replace(rows[4], **changes)

    with pytest.raises(ValueError, match="archive"):
        Evaluate(tuple(rows), BUDGETS, AS_OF, _ADAPTIVE, verified_archive=(_Record(rows[4]),))


def test_ArchiveScope():
    """Reject shortcuts, broker approvals and ambiguous or unused authorizations."""

    rows = _ReplayInput()
    grade = _Record(rows[1])

    for proof in (True, (True,), (_Record(rows[3]),), (grade, grade), (replace(grade, field="other"),)):
        with pytest.raises(ValueError, match="archive"):
            Evaluate(rows, BUDGETS, AS_OF, _ADAPTIVE, verified_archive=proof)


def test_ArchiveExpiryAndOverride():
    """Expiry removes coverage but a verified default survives both expiry and an attempted override."""

    rows = list(_ReplayInput())
    rows[4] = replace(rows[4], expires_at=AS_OF)
    verified = (_Record(rows[4]),)
    stale = Evaluate(tuple(rows), BUDGETS, AS_OF, _ADAPTIVE, verified_archive=verified)
    assert stale.states["payment_status"] == "stale", "Late retrieval refreshed an expired record"
    assert stale.total.observed == Fraction(5, 8), "Expiry inflated coverage"
    assert "unresolved_default" in stale.total.warnings and stale.total.score is None, "Expiry cured a default"

    rows[4] = replace(rows[4], expires_at=AS_OF + timedelta(seconds=1), weight=0)
    policy = replace(_CUSTOM, fills=(("payment_status", "overridden", 0),))
    result = Evaluate(tuple(rows), BUDGETS, AS_OF, policy, verified_archive=verified)
    assert "unresolved_default" in result.total.warnings and result.total.score is None, "Override cured a default"


def test_HistoricalHandoff():
    """Replay the same archive through both research stages when the cohort module is present."""

    cohorts = pytest.importorskip("research.bond_risk.cohorts", reason="Requires the #389 historical replay")
    rows = _ReplayInput()
    sample = cohorts.Sample("DEMO-BOND-1", "DEMO-ISSUER", AS_OF, "train", "corporate", "pair")
    readings = [cohorts.Reading(**asdict(_Record(rows[index]))) for index in (1, 3, 4)]
    late = replace(readings[-1], revision=2, value="cured", available_at=AS_OF + timedelta(seconds=1))
    selected, _ = cohorts.AsOf(sample, [*readings, late])
    assert set(selected) == {"agency_rating", "payment_status"}, "Unexpected historical revisions"
    verified = tuple(ArchiveRecord(**asdict(row)) for row in selected.values())
    study = Evaluate(rows, BUDGETS, AS_OF, _ADAPTIVE, verified_archive=verified)
    assert all(study.states[field] == "observed" for field in selected), "Replay lost selected records"
    assert study.states["broker_risk"] == "future", "Late broker assessment entered historical replay"
    assert "unresolved_default" in study.total.warnings and study.total.score is None, "Late cure hid default"

    notice = replace(readings[-1], available_at=AS_OF + timedelta(seconds=1))
    selected, _ = cohorts.AsOf(sample, [readings[0], readings[1], notice])
    assert set(selected) == {"agency_rating"}, "A late payment notice entered cohort selection"
    verified = tuple(ArchiveRecord(**asdict(row)) for row in selected.values())
    late_rows = (*rows[:4], replace(rows[4], available_at=notice.available_at), *rows[5:])
    study = Evaluate(late_rows, BUDGETS, AS_OF, _ADAPTIVE, verified_archive=verified)
    assert study.states["payment_status"] == "future", "A later notice entered the estimate"
    assert "unresolved_default" not in study.total.warnings, "Later default information leaked"
