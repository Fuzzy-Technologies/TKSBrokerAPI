"""Offline negative controls for time, entity, source and outcome leakage in #393."""

import json
import sys
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from research.bond_risk import forward
from research.bond_risk.forward import (
    DecisionTable,
    Evaluate,
    Folds,
    Manifest,
    Outcomes,
    Universe,
)
from research.bond_risk.validation import (
    Discrimination,
    Endpoint,
    Freeze,
    Label,
    Partition,
    Snapshot,
)

_INPUTS = Universe()
_FOLD = Partition(_INPUTS, 2020)
_TRAIN = Outcomes(_FOLD.train)
_ITEM = _FOLD.validation[0]
_STAMP = _ITEM.as_of
_KEY = _ITEM.issuer_id, _STAMP
_END = _STAMP + timedelta(days=90)
_FREEZE = _END + timedelta(days=7)
_COMPLETE = Endpoint(_END, _FREEZE)


def test_RollingMembershipAndHoldout():
    """Track repeated issuer groups and decline every attempt to open the protected period."""

    for year, count in zip(range(2020, 2023), (30, 41, 52), strict=True):
        split = Partition(_INPUTS, year)
        train = {row.issuer_id for row in split.train}
        validation = {row.issuer_id for row in split.validation}
        assert len(split.train) == count and len(split.purged) == 1, "Rolling training window or purge changed"
        assert len(train) == 9 and len(validation) == 13 and train.isdisjoint(validation), "Issuer leakage"
        assert len(split.validation) == 14, "The repeated issue was dropped"
        assert {row.as_of.year for row in split.train} == set(range(2017, year)), "Unexpected training dates"
        assert {row.as_of.year for row in split.validation} == {year}, "Validation year leaked across folds"

    with pytest.raises(ValueError, match="validation years"):
        Partition(_INPUTS, 2023)


def test_ExactPurgeAndSealedPayloads():
    """The day-97 boundary is excluded before dereferencing even one forbidden signal."""

    poison = (replace(_ITEM.readings[0], field="future_default"),)
    boundary = _STAMP - timedelta(days=97)
    held = replace(_ITEM, issuer_id="I02", security_id="TEST", readings=poison)
    later = replace(_ITEM, as_of=_STAMP.replace(year=2023), readings=poison)
    purge = replace(_FOLD.train[0], as_of=boundary, readings=poison)
    safe = replace(_FOLD.train[0], as_of=boundary - timedelta(microseconds=1), readings=())
    result = Freeze((held, later, safe, purge, _ITEM), 2020, {})
    assert result.split.train == (safe,) and result.split.purged == (purge,), "Reporting lag purge is off by one"
    assert result.split.validation == (_ITEM,), "Test issuer or sealed year reached validation"


@pytest.mark.parametrize("change", [{}, {"issuer_id": "I01"}, {"security_id": " "}, {"as_of": datetime(2020, 1, 1)}])
def test_RejectAmbiguousKeys(change):
    """Stop duplicate key inflation, group reassignment, missing IDs and wall-clock assumptions."""

    with pytest.raises(ValueError):
        Partition((*_INPUTS, replace(_ITEM, **change)), 2020)


@pytest.mark.parametrize("clock", ["effective_at", "published_at", "available_at"])
def test_FutureRevisionCannotRewriteHistory(clock):
    """The selected grades, fitted control and prediction hash inputs survive each future clock."""

    def Corrupt(row):
        """Add a later release of a current grade with an extreme value."""

        future = replace(row.readings[0], value=1, revision=2, **{clock: row.as_of + timedelta(seconds=1)})

        return replace(row, readings=(future, *row.readings))

    changed = tuple(Corrupt(row) for row in reversed(_INPUTS))
    expected = Freeze(_INPUTS, 2020, _TRAIN)
    assert Manifest(Freeze(changed, 2020, _TRAIN)) == Manifest(expected), "Future revision or row order changed results"


def test_ReferencesAndTheirProxiesAreExcluded():
    """Vary proprietary inputs and copy them through an otherwise admissible feature."""

    altered = []

    for row in _INPUTS:
        proxy = replace(row.readings[0], revision=2, value=1, origins=frozenset({"issuer", "broker_opinion"}))
        retained = tuple(reading for reading in row.readings if reading.field != "broker_risk")
        altered.append(replace(row, readings=(*retained, proxy)))

    plain = Freeze(_INPUTS, 2020, _TRAIN)
    assert Manifest(Freeze(tuple(altered), 2020, _TRAIN)) == Manifest(plain), "Indirect broker judgment leaked"
    assert Freeze(tuple(altered), 2020, _TRAIN, augmented=True).beta is None, "Missing broker grades were filled"
    agency = replace(_ITEM.readings[0], origins=frozenset({"agency", "exchange"}))
    item = replace(_ITEM, readings=(agency,))
    assert Snapshot(item, augmented=True, reference="agency") == {}, "A derivative validates its own reference"
    unverified = replace(agency, origins=frozenset({"broker_opinion"}), field="app_stars", published_at=None)
    assert Snapshot(replace(item, readings=(unverified,)), augmented=False) == {}, "Private diagnostics leaked"


@pytest.mark.parametrize("change", [
    {"value": True}, {"value": float("nan")}, {"value": -0.01}, {"origins": frozenset()},
    {"origins": frozenset({"outcome"})}, {"field": "default_at"}, {"field": "broker_risk"},
    {"published_at": None}, {"available_at": _STAMP - timedelta(seconds=1)}, {"revision": 0},
])
def test_InvalidPredictorContract(change):
    """Reject undeclared sources, direct outcome fields and unverified publication clocks."""

    item = replace(_ITEM, readings=(replace(_ITEM.readings[0], **change),))

    with pytest.raises(ValueError):
        Snapshot(item, augmented=True)


@pytest.mark.parametrize("capture", [None, _STAMP + timedelta(seconds=1)])
def test_LateBrokerCapture(capture):
    """An old publication date cannot certify a retrospective broker opinion."""

    current = Snapshot(_ITEM, augmented=True)
    grades = tuple(
        replace(row, captured_at=capture) if row.field == "broker_risk" else row for row in _ITEM.readings
    )
    altered = Snapshot(replace(_ITEM, readings=grades), augmented=True)
    assert "broker_risk" in current and "broker_risk" not in altered, "Undated or future opinion entered validation"


def test_ConflictingCopiesAndCriticalPrecedence():
    """An active issue excludes the issuer even with a fully supported second issue."""

    conflict = replace(_ITEM.readings[0], value=0.123)
    item = replace(_ITEM, readings=(*_ITEM.readings, conflict))

    with pytest.raises(ValueError, match="Conflicting"):
        Snapshot(item, augmented=False)

    active = replace(_ITEM.readings[-1], value="unresolved_default")
    secondary = replace(_ITEM, security_id="OTHER", readings=(active,))
    compare = Mock(side_effect=AssertionError("Known active default cannot reach a model"))
    frozen = Freeze((*_FOLD.train, _ITEM, secondary), 2020, _TRAIN, compare=compare)
    prediction, = frozen.predictions
    assert prediction.state == "active" and all(x is None for x in prediction.scores), "Critical state lost"
    compare.assert_not_called()


def test_LabelClocksCensoringAndCure():
    """A later cure cannot erase an incident and corrections after freeze stay out of primary analysis."""

    incident = Endpoint(_END, _END, default_at=_END)
    later = replace(_COMPLETE, default_at=_END, available_at=_FREEZE + timedelta(seconds=1))
    short = replace(_COMPLETE, through=_END - timedelta(seconds=1))
    assert Label(_KEY, {_KEY: (_COMPLETE, later)}) == "clear", "Future revision rewrote a negative"
    assert Label(_KEY, {_KEY: (later,)}) == "unresolved", "Late notice supplied an observed outcome"
    assert Label(_KEY, {_KEY: (incident, _COMPLETE)}) == "default", "A later clear status removed a day-90 event"
    assert Label(_KEY, {_KEY: (short,)}) == "censored", "Short follow-up became a negative"
    assert Label(_KEY, {_KEY: (replace(short, competing_exit=True),)}) == "exit", "Competing exit lost"

    for timestamp in (_STAMP, _END + timedelta(seconds=1)):
        with pytest.raises(ValueError, match="follow-up"):
            Label(_KEY, {_KEY: (replace(_COMPLETE, default_at=timestamp),)})


def test_FitNeverRequestsValidationLabels():
    """Record all queried keys rather than assuming a disjoint split prevents leakage."""

    lookup = Mock()
    lookup.get.side_effect = _TRAIN.get
    fitted = Freeze(_INPUTS, 2020, lookup)
    keys = {call.args[0] for call in lookup.get.call_args_list}
    assert keys == _TRAIN.keys(), "A held-out or purged outcome entered fitting"
    assert fitted.beta is not None, "The synthetic training set contains both classes"
    assert Freeze(_INPUTS, 2020, {}).beta is None, "Empty training evidence produced a fitted model"


@pytest.mark.parametrize("observed", [True, False], ids=["clear", "unresolved"])
def test_SharedTrainingLabelsMustAgreeBeforeOpeningValidation(observed: bool) -> None:
    """Reject panels trained on different outcomes for the same issuer-date before joining labels."""

    key = next(key for key, rows in _TRAIN.items() if rows[0].default_at)
    changed = (replace(_TRAIN[key][0], default_at=None),) if observed else ()
    independent = Freeze(_INPUTS, 2020, _TRAIN)
    augmented = Freeze(_INPUTS, 2020, {**_TRAIN, key: changed}, augmented=True)
    lookup = Mock()
    lookup.get.return_value = ()

    with pytest.raises(ValueError, match="training outcomes"):
        Evaluate((independent, augmented), lookup)

    lookup.get.assert_not_called()


def test_PanelSpecificAbstentionDoesNotRequireTrainingLabels() -> None:
    """A missing broker grade can remove training support without opening that issuer's outcome."""

    samples = tuple(
        replace(row, readings=tuple(item for item in row.readings if item.field != "broker_risk"))
        if row.issuer_id == "I01" else row for row in _INPUTS
    )
    reduced = {key: value for key, value in _TRAIN.items() if key[0] != "I01"}
    lookup = Mock()
    lookup.get.side_effect = reduced.get
    independent = Freeze(samples, 2020, _TRAIN)
    augmented = Freeze(samples, 2020, lookup, augmented=True)
    counts, _ = Evaluate((independent, augmented), Outcomes(_FOLD.validation))
    assert {call.args[0] for call in lookup.get.call_args_list} == reduced.keys(), "Unusable outcomes were read"
    assert counts["observed"] == 8, "Missing training features changed the validation denominator"


def test_MultipleIssuesUseTheMaximumAndOneTrainingVote():
    """Duplicating identical issue features cannot overweight an issuer in a balanced sample."""

    training = tuple(
        replace(_FOLD.train[0], issuer_id=issuer, security_id=name)
        for issuer, name in (("I01", "A"), ("I01", "B"), ("I03", "C"))
    )
    low = replace(_ITEM, readings=tuple(
        replace(row, value=0) if row.field != "payment_status" else row for row in _ITEM.readings
    ))
    high = replace(_ITEM, security_id="HIGH", readings=tuple(
        replace(row, value=1) if row.field != "payment_status" else row for row in _ITEM.readings
    ))
    run = Freeze((*training, low, high), 2020, Outcomes(training))
    prediction, = run.predictions
    assert prediction.support == (2, 2, 2), "Multiple issues were dropped"
    assert prediction.scores == (1, 1, 0.5), "Wrong issuer maximum or uneven logistic training mass"


def test_OptionalCandidateBoundary():
    """Only anonymous grades reach external controls and no support stays an abstention."""

    def Compare(**values):
        """Stand in for the separately versioned #392 controller."""

        assert set(values) == {
            "interest_cover", "relative_spread", "depth_fraction", "drawdown", "modified_duration", "event",
        }, "A model received an identifier, outcome or extra feature"

        return {"controls": dict.fromkeys(("hierarchy", "mamdani", "zero", "first"), SimpleNamespace(comparable=None))}

    run = Freeze(_INPUTS, 2020, _TRAIN, compare=Compare)
    assert all(row.scores[3:] == (None,) * 4 for row in run.predictions), "Missing support became numeric"

    with pytest.raises(ValueError, match="broker slot"):
        Freeze(_INPUTS, 2020, _TRAIN, compare=Compare, augmented=True)


def test_InvalidCandidateOutputRejected():
    """Never clip an out-of-domain candidate into a valid ranking."""

    invalid = SimpleNamespace(comparable=float("nan"))
    compare = Mock(return_value={"controls": dict.fromkeys(("hierarchy", "mamdani", "zero", "first"), invalid)})

    with pytest.raises(ValueError, match="candidate output"):
        Freeze(_INPUTS, 2020, _TRAIN, compare=compare)


@pytest.mark.parametrize("result", [{}, {"controls": None}, {"controls": {"hierarchy": object()}}])
def test_MalformedCandidateContractRejected(result):
    """Reject a callback that does not preserve the documented named-decision boundary."""

    with pytest.raises(TypeError, match="comparison controls"):
        Freeze(_INPUTS, 2020, _TRAIN, compare=Mock(return_value=result))


def test_IncompleteCandidateControlsFailBeforeReadingValues():
    """Validate every required control name before consuming one candidate value."""

    class Candidate:
        reads = 0

        @property
        def comparable(self):
            """Record an observable value read without making it fail independently."""

            Candidate.reads += 1

            return 0.5

    result = {"controls": {"hierarchy": Candidate()}}

    with pytest.raises(TypeError, match="comparison controls"):
        Freeze(_INPUTS, 2020, _TRAIN, compare=Mock(return_value=result))

    assert Candidate.reads == 0, "An incomplete callback was partially consumed"


def test_DiscriminationGroupsTies():
    """Hand-check a positive, a tied pair and a negative in descending score order."""

    rows = ((1, True), (0.5, False), (0.5, True), (0, False))
    expected = ((1 + 2 / 3) / 2, 3.5 / 4)
    assert Discrimination(rows) == pytest.approx(expected), "Precision or concordance at a tie is wrong"
    assert Discrimination(tuple(reversed(rows))) == Discrimination(rows), "Input order broke tie handling"
    assert Discrimination(((0, False),)) == (None, None), "Single-class comparison acquired discrimination"
    assert Discrimination(()) == (None, None), "An empty match acquired performance"

    with pytest.raises(ValueError):
        Discrimination(((float("inf"), True),))


def test_DecisionDenominators():
    """Verify both own and matched cohorts retain abstentions and late labels outside the scored subset."""

    for panels in Folds():
        history = Outcomes(panels[0].split.validation)
        counts, results = Evaluate(panels, history)
        assert counts["eligible"] == 12 and counts["active"] == 1, "Active defaults entered the incident cohort"
        assert counts["labels"] == {
            "default": 2, "clear": 6, "censored": 1, "exit": 1, "unresolved": 1, "unknown": 1,
        }, "Incomplete outcomes were silently discarded"
        assert counts["matched"] == 5 and counts["unknown_broker"] == 2, "Provider denominator changed"
        assert {row["labeled"] for row in results} == {5, 7}, "Pairing must not erase the own-score denominator"
        assert {row["abstain"] for row in results} == {2, 4}, "Unsupported results were ranked"
        assert all(row["partial"] == 1 for row in results), "An incomplete sibling issue became invisible"
        assert "Insufficient evidence" in DecisionTable(panels, history), "Synthetic results cannot authorize a model"

    with pytest.raises(ValueError, match="same issuer"):
        Evaluate((panels[1], panels[0]), {})


def test_ManifestCommandPrecedesAnyValidationJoin(monkeypatch, capsys):
    """Ensure prediction-only output never reads validation outcomes or emits reserved years."""

    def TrainingOnly(rows):
        """Forbid access to every label except the three purged training sets."""

        assert all(row.issuer_id in forward._TRAIN for row in rows), "The manifest command opened validation labels"

        return Outcomes(rows)

    monkeypatch.setattr(forward, "Outcomes", TrainingOnly)
    monkeypatch.setattr(sys, "argv", ["forward", "--manifest"])
    forward.Main()
    runs = json.loads(capsys.readouterr().out)
    assert len(runs) == 6, "Each annual fold requires both evidence panels"

    for run in runs:
        assert len(run["input_sha256"]) == 64, "Missing snapshot digest"
        assert len(run["predictions"]) == 13, "Missing issuer-date predictions"
        assert all(int(item[1][:4]) < 2023 for item in run["predictions"]), "Protected period was opened"


def test_ValidationFreezeCannotReachProtectedPeriod():
    """Purge late validation cutoffs before dereferencing even one forbidden predictor or label."""

    # Midnight on January 1 in Moscow is 21:00 UTC on December 31.
    protected = datetime(2022, 12, 31, 21, tzinfo=UTC)
    boundary = protected - timedelta(days=97)
    safe = replace(_ITEM, as_of=boundary - timedelta(microseconds=1))
    poison = (replace(_ITEM.readings[0], field="future_default"),)
    edge = replace(_ITEM, as_of=boundary, readings=poison)
    late = replace(edge, as_of=boundary + timedelta(days=60))
    samples = (*_FOLD.train, safe, edge, late)
    fold = Partition(samples, 2022)
    assert fold.validation == (safe,), "A day-97 freeze at Moscow midnight belongs to the sealed period"
    assert fold.purged == (edge, late), "Report excluded validation observations in the manifest"
    panels = Freeze(samples, 2022, _TRAIN), Freeze(samples, 2022, _TRAIN, augmented=True)
    assert len(Manifest(panels[0])["splits"]["purged"]) == 2, "Retain the excluded IDs without emitting poison grades"
    lookup = Mock()
    lookup.get.return_value = ()
    counts, _ = Evaluate(panels, lookup)
    assert counts["eligible"] == 1, "Purged validation cutoffs cannot enter the denominator"
    lookup.get.assert_called_once_with((_ITEM.issuer_id, safe.as_of), ())

    with pytest.raises(ValueError, match="validation"):
        Freeze((*_FOLD.train, edge, late), 2022, _TRAIN)


def test_SealedLookupStopsBeforeHistoryAccess():
    """A direct label lookup cannot open a test issuer or cross the protected instant."""

    lookup = Mock()
    lookup.get.return_value = ()

    for key in (("I02", _STAMP), (_ITEM.issuer_id, _STAMP.replace(year=2022, month=11, day=30))):
        with pytest.raises(ValueError, match="holdout"):
            Label(key, lookup)

    lookup.get.assert_not_called()


def test_CompetingExitAtHorizonAndLaterFollowUp():
    """A confirmed exit stays visible even when the last endpoint appears complete."""

    day_90 = replace(_COMPLETE, competing_exit=True)
    earlier = replace(day_90, through=_END - timedelta(days=45), available_at=_END)
    assert Label(_KEY, {_KEY: (day_90,)}) == "exit", "Day-90 redemption became a negative"
    assert Label(_KEY, {_KEY: (earlier, _COMPLETE)}) == "exit", "A later report erased a terminal exit"
    assert Label(_KEY, {_KEY: (_COMPLETE, earlier)}) == "exit", "Evidence order changed the endpoint"
    prior = replace(_COMPLETE, default_at=earlier.through - timedelta(days=1))
    assert Label(_KEY, {_KEY: (earlier, prior)}) == "default", "A prior incident must survive redemption"

    with pytest.raises(ValueError, match="adjudication"):
        Label(_KEY, {_KEY: (replace(day_90, through=_END + timedelta(days=1)),)})

    for conflict in (day_90, replace(_COMPLETE, default_at=earlier.through), replace(_COMPLETE, default_at=_END)):
        with pytest.raises(ValueError, match="adjudication"):
            Label(_KEY, {_KEY: (earlier, conflict)})


def test_ReportAndFixtureUseTheMoscowFoldYear():
    """The same study cutoff and yearly fixture must survive an equivalent UTC representation."""

    first = replace(_ITEM, as_of=datetime(2021, 12, 31, 22, tzinfo=UTC))
    samples = (*_FOLD.train, first)
    panels = Freeze(samples, 2022, _TRAIN), Freeze(samples, 2022, _TRAIN, augmented=True)
    history = Outcomes((first,))
    table = DecisionTable(panels, history)
    assert table.startswith("## 2022 "), "A UTC year leaked into the Moscow development fold heading"
    assert Label((first.issuer_id, first.as_of), history) == "clear", "I04's 2021 synthetic incident crossed years"
