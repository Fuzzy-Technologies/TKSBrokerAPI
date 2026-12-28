"""Issuer-disjoint, point-in-time validation controls for #393. No holdout reader or model selection."""

from collections import defaultdict
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from itertools import groupby
from math import exp, sumprod
from statistics import fmean
from typing import Protocol, TypeGuard, runtime_checkable

_MOSCOW = timezone(timedelta(hours=3))
_HORIZON = timedelta(days=90)
_FREEZE = _HORIZON + timedelta(days=7)
# A release at the first protected instant is already inside the sealed period.
_VALIDATION_LIMIT = datetime(2023, 1, 1, tzinfo=_MOSCOW) - _FREEZE
_FEATURES = ("interest_cover", "relative_spread", "depth_fraction", "drawdown", "modified_duration")
_BROKER = "broker_risk"
_STATUS = "payment_status"
_ORIGINS = {"issuer", "exchange", "terms", "agency", "broker_opinion"}
_EVENTS = {"clear", "cured", "technical_delay", "unresolved_default"}
_MODELS = ("equal", "weighted", "logistic")
_EXTRA = ("hierarchy", "mamdani", "zero", "first")
type Key = tuple[str, datetime]
type Value = float | str | None
type Version = tuple[datetime, int]
type Vector = tuple[float, ...]


@runtime_checkable
class DecisionResult(Protocol):
    """Minimal matched-control result accepted without importing another research branch."""

    comparable: float | None


type ComparisonCallback = Callable[..., Mapping[str, object]]


def _Controls(result: Mapping[str, object]) -> dict[str, DecisionResult]:
    """Validate the minimal #392 result without importing its sibling research module."""

    controls = result.get("controls")

    if not isinstance(controls, Mapping):
        raise TypeError("Missing comparison controls")

    if (
        any(not isinstance(name, str) or not isinstance(value, DecisionResult) for name, value in controls.items())
        or any(name not in controls for name in _EXTRA)
    ):
        raise TypeError("Invalid comparison controls")

    return dict(controls)


@dataclass(frozen=True, slots=True)
class Reading:
    """One normalized adverse grade or payment state, with all transitive origins and release clocks."""

    field: str
    value: Value
    origins: frozenset[str]
    effective_at: datetime
    published_at: datetime
    available_at: datetime
    revision: int = 1
    captured_at: datetime | None = None


@dataclass(frozen=True, slots=True)
class Sample:
    """One listed issue at a cutoff. The issuer ID represents a consolidated issuer group."""

    issuer_id: str
    security_id: str
    as_of: datetime
    readings: tuple[Reading, ...]


@dataclass(frozen=True, slots=True)
class Endpoint:
    """One issuer follow-up vintage with defaults dated after contractual grace.

    For a competing exit, through gives the last instant of exposure.
    """

    through: datetime
    available_at: datetime
    default_at: datetime | None = None
    competing_exit: bool = False


type History = Mapping[Key, tuple[Endpoint, ...]]
type TrainingLabels = tuple[tuple[Key, str], ...]


@dataclass(frozen=True, slots=True)
class Split:
    """Forward membership before accessing any predictor payload or label."""

    train: tuple[Sample, ...]
    validation: tuple[Sample, ...]
    purged: tuple[Sample, ...]
    year: int


def _Clock(stamp: datetime) -> datetime:
    """Require offset-aware evidence. Compare all calendar boundaries on the study clock."""

    if not isinstance(stamp, datetime) or stamp.utcoffset() is None:
        raise ValueError("Missing or naive timestamp")

    return stamp.astimezone(_MOSCOW)


def _Bucket(issuer_id: str) -> int:
    """Use the predeclared UTF-8 group hash, independent of order, issue ID and outcomes."""

    digest = sha256(f"bond-risk-v1|{issuer_id}".encode()).hexdigest()

    return int(digest[:8], 16) % 10


def Partition(samples: tuple[Sample, ...], year: int) -> Split:
    """Return one development fold. Never open test issuers or the 2023–2025 period."""

    if type(year) is not int or year not in (2020, 2021, 2022):
        raise ValueError("Only the three forward validation years are available")

    train, validation, sealed = [], [], []
    owners: dict[str, str] = {}
    seen = set()

    for item in samples:
        stamp = _Clock(item.as_of)

        if not 2017 <= stamp.year <= year:
            continue

        if any(not key or key.strip() != key for key in (item.issuer_id, item.security_id)):
            raise ValueError("Missing or ambiguous identity")

        bucket = _Bucket(item.issuer_id)

        if bucket >= 8:
            continue

        key = item.security_id, stamp

        if key in seen or owners.setdefault(item.security_id, item.issuer_id) != item.issuer_id:
            raise ValueError("Duplicate observation or unstable issuer crosswalk")

        seen.add(key)

        if bucket < 6 and stamp.year < year:
            train.append(item)

        elif bucket >= 6 and stamp.year == year:
            if stamp >= _VALIDATION_LIMIT:
                sealed.append(item)

            else:
                validation.append(item)

    if not validation:
        raise ValueError("No validation observations after the holdout purge")

    first = min(_Clock(item.as_of) for item in validation)
    purged = tuple(item for item in train if _Clock(item.as_of) + _FREEZE >= first)
    retained = tuple(item for item in train if _Clock(item.as_of) + _FREEZE < first)

    if not retained:
        raise ValueError("No training history after the 97-day purge")

    return Split(retained, tuple(validation), (*purged, *sealed), year)


def _Grade(value: object) -> TypeGuard[float]:
    """Reject missing, non-finite, boolean and out-of-domain grades."""

    return isinstance(value, (float, int)) and not isinstance(value, bool) and 0 <= value <= 1


def Snapshot(item: Sample, *, augmented: bool, reference: str | None = None) -> dict[str, Value]:
    """Select visible revisions after excluding prohibited roots, including indirect copies."""

    if reference not in (None, "agency", "broker_opinion") or type(augmented) is not bool:
        raise ValueError("Unknown evidence panel")

    excluded = set() if augmented else {"broker_opinion"}

    if reference:
        excluded.add(reference)

    cutoff = _Clock(item.as_of)
    visible: dict[tuple[str, Version], Reading] = {}
    latest: dict[str, tuple[Version, Value]] = {}

    for row in item.readings:
        if row.origins & excluded:
            continue

        effective, published, available = map(_Clock, (row.effective_at, row.published_at, row.available_at))

        if max(effective, published, available) > cutoff:
            continue

        if (
            row.field not in (*_FEATURES, _BROKER, _STATUS) or not row.origins or not row.origins <= _ORIGINS
            or row.field == _BROKER and "broker_opinion" not in row.origins
            or row.field == _STATUS and row.origins != {"issuer"}
            or published > available or type(row.revision) is not int or row.revision < 1
        ):
            raise ValueError("Invalid predictor identity, lineage or publication order")

        if "broker_opinion" in row.origins:
            if row.captured_at is None or _Clock(row.captured_at) > cutoff:
                continue

            if row.captured_at < available:
                raise ValueError("Broker capture predates availability")

        if row.value is not None:
            if row.field == _STATUS:
                if row.value not in _EVENTS:
                    raise ValueError("Unknown payment state")

            elif not _Grade(row.value):
                raise ValueError("Expected finite normalized adverse grade")

        version = effective, row.revision

        if visible.setdefault((row.field, version), row) != row:
            raise ValueError("Conflicting predictor revisions")

        if row.field not in latest or version > latest[row.field][0]:
            latest[row.field] = version, row.value

    return {name: pair[1] for name, pair in latest.items()}


def Label(key: Key, history: History) -> str:
    """Freeze first incident status at day 97. Censored follow-up never supplies a negative."""

    cutoff = _Clock(key[1])

    if cutoff >= _VALIDATION_LIMIT or _Bucket(key[0]) >= 8:
        raise ValueError("The study holdout is sealed")

    end = cutoff + _HORIZON
    visible: dict[datetime, Endpoint] = {}

    for row in history.get(key, ()):
        release = _Clock(row.available_at)

        if release > cutoff + _FREEZE:
            continue

        if (
            not cutoff <= _Clock(row.through) <= release or type(row.competing_exit) is not bool
            or row.default_at is not None and not cutoff < _Clock(row.default_at) <= min(end, row.through)
            or visible.setdefault(release, row) != row
        ):
            raise ValueError("Invalid or conflicting follow-up evidence")

    if not visible:
        return "unresolved"

    incidents = {_Clock(row.default_at) for row in visible.values() if row.default_at is not None}
    exits = {_Clock(row.through) for row in visible.values() if row.competing_exit}

    if len(incidents) > 1:
        raise ValueError("Conflicting incident dates require adjudication")

    if len(exits) > 1 or any(exit_at > end for exit_at in exits):
        raise ValueError("Ambiguous competing exit dates require adjudication")

    if exits and incidents and min(incidents) >= min(exits):
        raise ValueError("Default at or after a competing exit requires adjudication")

    if incidents:
        return "default"

    if exits:
        return "exit"

    row = visible[max(visible)]

    if row.through < end:
        return "censored"

    return "clear"


@dataclass(frozen=True, slots=True)
class _Issuer:
    """Retain the at-risk denominator and partial issue coverage before outcome lookup."""

    key: Key
    state: str
    issues: int
    usable: tuple[tuple[str, Vector], ...]


def _Issuers(rows: tuple[Sample, ...], augmented: bool) -> tuple[_Issuer, ...]:
    """Withhold unresolved or unknown critical states before taking any issue maximum."""

    features = (*_FEATURES, _BROKER) if augmented else _FEATURES
    grouped = defaultdict(list)

    for item in sorted(rows, key=lambda row: row.security_id):
        grouped[item.issuer_id, _Clock(item.as_of)].append(Snapshot(item, augmented=augmented))

    result = []

    for key, values in sorted(grouped.items()):
        states = {item.get(_STATUS) for item in values}
        state = "eligible"

        if "unresolved_default" in states:
            state = "active"

        elif None in states:
            state = "unknown"

        usable = []

        for snapshot in values:
            event = snapshot.get(_STATUS)
            grades = tuple(value for name in features if _Grade(value := snapshot.get(name)))

            if state == "eligible" and isinstance(event, str) and len(grades) == len(features):
                usable.append((event, grades))

        result.append(_Issuer(key, state, len(values), tuple(usable)))

    return tuple(result)


def _Logistic(train: tuple[_Issuer, ...], history: History) -> tuple[Vector | None, TrainingLabels]:
    """Fit the L2 control with unit mass per issuer-date and retain every consulted training outcome."""

    labels = []
    rows: list[tuple[Vector, int, int]] = []
    count = 0

    for issuer in train:
        if not issuer.usable:
            continue

        label = Label(issuer.key, history)
        labels.append((issuer.key, label))

        if label in ("default", "clear"):
            count += 1
            rows.extend(
                ((1.0, *grades), int(label == "default"), len(issuer.usable)) for _, grades in issuer.usable
            )

    if len({target for _, target, _ in rows}) < 2:
        return None, tuple(labels)

    beta = (0.0,) * len(rows[0][0])

    for _ in range(150):
        gradient = [0.0] * len(beta)

        for vector, target, issues in rows:
            error = (1 / (1 + exp(-sumprod(beta, vector))) - target) / issues

            for i, value in enumerate(vector):
                gradient[i] += error * value

        beta = tuple(value - 0.25 * (gradient[i] / count + (0.1 * value if i else 0)) for i, value in enumerate(beta))

    return beta, tuple(labels)


@dataclass(frozen=True, slots=True)
class Prediction:
    """Bind all model outputs to a single issuer-date before joining validation labels."""

    key: Key
    state: str
    issues: int
    complete: int
    scores: tuple[float | None, ...]
    support: tuple[int, ...]


@dataclass(frozen=True, slots=True)
class Frozen:
    """Preserve fitted coefficients, consulted training outcomes and membership for later controls."""

    split: Split
    augmented: bool
    names: tuple[str, ...]
    beta: Vector | None
    predictions: tuple[Prediction, ...]
    training_labels: TrainingLabels


def Freeze(
    samples: tuple[Sample, ...], year: int, training: History, *, augmented: bool = False,
    compare: ComparisonCallback | None = None,
) -> Frozen:
    """Fit on purged training keys only. A #392 callback receives five grades and payment state only."""

    if augmented and compare is not None:
        raise ValueError("The five-input comparison has no broker slot")

    split = Partition(samples, year)
    beta, training_labels = _Logistic(_Issuers(split.train, augmented), training)
    names = _MODELS + (_EXTRA if compare is not None else ())
    predictions = []

    for issuer in _Issuers(split.validation, augmented):
        columns: list[list[float]] = [[] for _ in names]

        for event, grades in issuer.usable:
            scores: list[float | None] = [fmean(grades), fmean((*grades, grades[0]))]
            scores.append(None if beta is None else 1 / (1 + exp(-sumprod(beta, (1.0, *grades)))))

            if compare is not None:
                controls = _Controls(compare(**dict(zip(_FEATURES, grades, strict=True)), event=event))
                scores.extend(controls[name].comparable for name in _EXTRA)

            for column, score in zip(columns, scores, strict=True):
                if score is not None:
                    if not _Grade(score):
                        raise ValueError("Invalid candidate output")

                    column.append(score)

        maxima = tuple(max(column, default=None) for column in columns)
        predictions.append(Prediction(
            issuer.key, issuer.state, issuer.issues, len(issuer.usable), maxima, tuple(map(len, columns)),
        ))

    return Frozen(split, augmented, names, beta, tuple(predictions), training_labels)


def Discrimination(pairs: tuple[tuple[float, bool], ...]) -> tuple[float | None, float | None]:
    """Return step average precision and trapezoidal ROC area, entering tied observations together."""

    if any(not _Grade(x) or type(y) is not bool for x, y in pairs):
        raise ValueError("Expected normalized scores and binary outcomes")

    positives = sum(y for _, y in pairs)
    negatives = len(pairs) - positives

    if not positives or not negatives:
        return None, None

    tp = fp = 0
    precision = area = 0.0

    for _, tied in groupby(sorted(pairs, reverse=True), key=lambda pair: pair[0]):
        labels = [y for _, y in tied]
        hits = sum(labels)
        misses = len(labels) - hits
        area += misses * (tp + hits / 2)
        tp += hits
        fp += misses
        precision += hits * tp / (tp + fp)

    return precision / positives, area / (positives * negatives)
