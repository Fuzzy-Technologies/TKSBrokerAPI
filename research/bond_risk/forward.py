"""Reproduce the synthetic #393 development folds. Never read or write external data."""

import json
from argparse import ArgumentParser
from collections import Counter
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from random import Random
from typing import TypedDict

from research.bond_risk.validation import (
    ComparisonCallback,
    Discrimination,
    Endpoint,
    Freeze,
    Frozen,
    History,
    Label,
    Partition,
    Reading,
    Sample,
    Snapshot,
    Value,
    _Clock,
)

SEED = 386
_TRAIN = ("I01", "I03", "I06", "I10", "I14", "I15", "I16", "I19", "I21")
_VALIDATION = ("I04", "I09", "I11", "I12", "I18", "I20", "I23", "I27", "I34", "I35", "I51", "I56", "I59")
_INCIDENTS = dict(enumerate((("I09", "I51"), ("I04", "I11"), ("I34", "I56")), 2020))
_FIELDS = {
    "interest_cover": "issuer", "relative_spread": "exchange", "depth_fraction": "exchange",
    "drawdown": "exchange", "modified_duration": "terms", "broker_risk": "broker_opinion",
}


def Universe() -> tuple[Sample, ...]:
    """Build annual synthetic observations and November purge probes, with no loaded test records."""

    rng = Random(SEED)
    samples = []

    for year in range(2017, 2023):
        dates: list[tuple[datetime, tuple[str, ...]]] = [(datetime(year, 1, 31, 12, tzinfo=UTC), _TRAIN + _VALIDATION)]

        if year >= 2019:
            dates.append((datetime(year, 11, 30, 12, tzinfo=UTC), ("I21",)))

        for cutoff, issuers in dates:
            for issuer in issuers:
                for suffix in ("A", "B") if issuer in ("I01", "I04") else ("A",):
                    status = {"I23": "unresolved_default", "I27": None, "I04": "technical_delay"}.get(issuer, "clear")
                    values: list[tuple[str, Value, str]] = [
                        (name, rng.randrange(101) / 100, origin) for name, origin in _FIELDS.items()
                    ]
                    values.append(("payment_status", status, "issuer"))
                    readings = tuple(
                        Reading(name, value, frozenset({origin}), cutoff, cutoff, cutoff, captured_at=cutoff)
                        for name, value, origin in values
                        if not (name == "broker_risk" and issuer in ("I09", "I34"))
                        and not (name == "depth_fraction" and (issuer == "I35" or (issuer == "I04" and suffix == "B")))
                    )
                    samples.append(Sample(issuer, issuer + suffix, cutoff, readings))

    return tuple(samples)


def Outcomes(rows: tuple[Sample, ...]) -> History:
    """Assign fixed independent test labels after selecting a partition. Never use predictor values."""

    events = {}

    for sample in rows:
        issuer, stamp = sample.issuer_id, _Clock(sample.as_of)
        incident = issuer in _INCIDENTS.get(stamp.year, ()) or issuer == _TRAIN[stamp.year - 2017]
        days = 55 if issuer in ("I12", "I20") else 90
        lag = 98 if issuer == "I18" else 97
        events[issuer, stamp] = (Endpoint(
            stamp + timedelta(days=days), stamp + timedelta(days=lag),
            stamp + timedelta(days=30) if incident else None, competing_exit=issuer == "I20",
        ),)

    return events


class ManifestRecord(TypedDict):
    """JSON-safe record emitted before validation outcomes are opened."""

    seed: int
    augmented: bool
    splits: dict[str, list[tuple[str, str, str]]]
    coefficients: tuple[float, ...] | None
    methods: tuple[str, ...]
    input_sha256: str
    predictions: list[tuple[str, str, str, int, int, tuple[float | None, ...], tuple[int, ...]]]


class EvaluationCounts(TypedDict):
    """Cohort counts kept separate from per-model measurements."""

    eligible: int
    active: int
    labels: dict[str, int]
    observed: int
    events: int
    unknown_broker: int
    unknown_broker_labels: dict[str, int]
    matched: int
    matched_events: int


class EvaluationResult(TypedDict):
    """One model's deterministic validation measurements."""

    panel: str
    method: str
    abstain: int
    labeled: int
    partial: int
    events: int
    own: tuple[float | None, float | None]
    paired: tuple[float | None, float | None]


def Folds(compare: ComparisonCallback | None = None) -> tuple[tuple[Frozen, Frozen], ...]:
    """Produce predictions before evaluating anything. The optional #392 callback is independent only."""

    samples = Universe()
    folds = []

    for year in range(2020, 2023):
        training = Outcomes(Partition(samples, year).train)
        folds.append((
            Freeze(samples, year, training, compare=compare),
            Freeze(samples, year, training, augmented=True),
        ))

    return tuple(folds)


def Manifest(run: Frozen) -> ManifestRecord:
    """Record actual memberships, coefficients and predictions without validation outcomes."""

    splits = {
        name: sorted((row.issuer_id, row.security_id, row.as_of.isoformat()) for row in rows)
        for name, rows in (
            ("train", run.split.train), ("purged", run.split.purged), ("validation", run.split.validation),
        )
    }

    inputs = sorted(
        (row.issuer_id, row.security_id, row.as_of.isoformat(), Snapshot(row, augmented=run.augmented))
        for row in (*run.split.train, *run.split.validation)
    )

    return {
        "seed": SEED, "augmented": run.augmented, "splits": splits, "coefficients": run.beta, "methods": run.names,
        "input_sha256": _Digest(inputs),
        "predictions": [
            (row.key[0], row.key[1].isoformat(), row.state, row.issues, row.complete, row.scores, row.support)
            for row in run.predictions
        ],
    }


def _Digest(record: object) -> str:
    """Hash the unrounded JSON record, including unavailable results."""

    return sha256(json.dumps(record, sort_keys=True, allow_nan=False).encode()).hexdigest()


def Evaluate(
    panels: tuple[Frozen, Frozen], history: History,
) -> tuple[EvaluationCounts, list[EvaluationResult]]:
    """Compare all eligible issuer-dates and the shared subset scored by every control."""

    independent, augmented = panels
    roster = {row.key: row.state for row in independent.predictions}

    if (
        independent.augmented or not augmented.augmented or independent.split != augmented.split
        or roster != {row.key: row.state for row in augmented.predictions}
    ):
        raise ValueError("Both panels must use the same issuer-dates and critical evidence")

    # Missing features can change training support, but shared outcomes must agree.
    training = dict(independent.training_labels)

    if any(key in training and training[key] != label for key, label in augmented.training_labels):
        raise ValueError("Both panels must use the same training outcomes for shared issuer-dates")

    cohort = {key for key, state in roster.items() if state != "active"}
    labels = {key: Label(key, history) if roster[key] == "eligible" else "unknown" for key in cohort}
    binary = {key: label == "default" for key, label in labels.items() if label in ("default", "clear")}
    matched = set(binary)
    observed_broker = {
        (item.issuer_id, item.as_of) for item in augmented.split.validation
        if Snapshot(item, augmented=True).get("broker_risk") is not None
    }
    missing_broker = cohort - observed_broker

    for run in panels:
        matched.intersection_update(row.key for row in run.predictions if None not in row.scores)

    counts: EvaluationCounts = {
        "eligible": len(cohort), "active": len(roster) - len(cohort), "labels": dict(sorted(Counter(labels.values()).items())),
        "observed": len(binary), "events": sum(binary.values()), "unknown_broker": len(missing_broker),
        "unknown_broker_labels": dict(sorted(Counter(labels[key] for key in missing_broker).items())),
        "matched": len(matched), "matched_events": sum(binary[key] for key in matched),
    }
    results: list[EvaluationResult] = []

    for run in panels:
        for index, name in enumerate(run.names):
            available = {row.key: score for row in run.predictions if (score := row.scores[index]) is not None}
            scored = tuple((available[key], label) for key, label in binary.items() if key in available)
            paired = tuple((available[key], binary[key]) for key in matched)
            results.append({
                "panel": "augmented" if run.augmented else "independent", "method": name,
                "abstain": len(cohort) - len(available), "labeled": len(scored),
                "partial": sum(0 < row.support[index] < row.issues for row in run.predictions),
                "events": sum(y for _, y in scored), "own": Discrimination(scored), "paired": Discrimination(paired),
            })

    return counts, results


def _Pair(values: tuple[float | None, float | None]) -> str:
    """Show AP and ROC area side by side, preserving undefined cases."""

    return " / ".join("—" if value is None else f"{value:.4f}" for value in values)


def DecisionTable(panels: tuple[Frozen, Frozen], history: History) -> str:
    """Join follow-up only after both manifests are frozen and identified."""

    digests = [_Digest(Manifest(run)) for run in panels]
    split = panels[0].split
    counts, results = Evaluate(panels, history)
    labels = ", ".join(f"{n} {name}" for name, n in counts["labels"].items())
    unknown = ", ".join(f"{n} {name}" for name, n in counts["unknown_broker_labels"].items()) or "none"
    lines = [
        f"## {split.year} · Insufficient evidence (synthetic only)", "",
        f"Training issue-dates {len(split.train)}, purged {len(split.purged)}, validation issue-dates {len(split.validation)}.",
        f"Active defaults excluded {counts['active']}. Eligible issuer-dates {counts['eligible']} ({labels}).",
        (f"Incident defaults {counts['events']} of {counts['observed']} labeled, "
         f"{counts['matched_events']} of {counts['matched']} matched."),
        f"Missing broker assessments {counts['unknown_broker']} ({unknown}).", "",
        "| Panel | Method | Abstained / eligible | Partial | Events / labeled scores | Own AP / ROC | Matched AP / ROC |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: |",
    ]

    for row in results:
        lines.append(
            f"| {row['panel']} | {row['method']} | {row['abstain']} / {counts['eligible']} | {row['partial']} "
            f"| {row['events']} / {row['labeled']} "
            f"| {_Pair(row['own'])} | {_Pair(row['paired'])} |"
        )

    lines.extend(["", f"Independent manifest `{digests[0]}`.", f"Augmented manifest `{digests[1]}`."])

    return "\n".join(lines)


def Main() -> None:
    """Print development manifests or descriptive diagnostics to stdout."""

    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", action="store_true", help="Emit split IDs and predictions without joining labels.")
    args = parser.parse_args()
    folds = Folds()

    if args.manifest:
        print(json.dumps([Manifest(run) for pair in folds for run in pair], sort_keys=True, allow_nan=False))

    else:
        print("# Synthetic 90-day incident defaults · Development controls\n")
        print("\n\n".join(DecisionTable(pair, Outcomes(pair[0].split.validation)) for pair in folds))


if __name__ == "__main__":
    Main()
