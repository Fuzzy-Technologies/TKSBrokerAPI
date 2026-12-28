"""Replay the frozen bond research fixture offline and keep evaluation outcomes out of inputs."""

import csv
import hashlib
import io
import json
import re
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from itertools import pairwise
from pathlib import Path
from typing import TypedDict

FIXTURES = Path(__file__).with_name("fixtures")
FOLDS = ("train", "validation", "test")
HORIZON = timedelta(days=90)
REPORTING_LAG = timedelta(days=7)
PRICE_LIMIT = timedelta(days=1)
FIELDS = {"clean_price_pct", "agency_rating", "broker_risk", "payment_status"}
EVENTS = {"late", "cured", "default", "paid", "account_receipt", "drawdown", "liquidity_crisis", "delisted", "no_market"}
FOLLOW_UP = {"complete", "matured", "censored"}
_ISO_OFFSET = re.compile(
    r"(?P<clock>.+[T ].+?)(?P<zone>Z|(?P<sign>[+-])(?:"
    r"(?P<extended_hours>[0-9]{2}):(?P<extended_minutes>[0-9]{2})"
    r"(?::(?P<extended_seconds>[0-9]{2})(?:[.,](?P<extended_fraction>[0-9]+))?)?"
    r"|(?P<basic_hours>[0-9]{2})(?:(?P<basic_minutes>[0-9]{2})"
    r"(?:(?P<basic_seconds>[0-9]{2})(?:[.,](?P<basic_fraction>[0-9]+))?)?)?))$"
)


def Instant(value: str) -> datetime:
    """Normalize offset-aware ISO timestamps without truncating the clock or its UTC offset."""

    # fromisoformat silently drops digits beyond microseconds and Python 3.14
    # also rounds a sub-second UTC offset to zero. Parse the offset ourselves so
    # the same dated evidence has the same cutoff on every supported runtime.
    if re.search(r"[.,][0-9]{6}0*[1-9]", value):
        raise ValueError("Timestamp must be exact at microsecond precision")

    if "T" not in value and " " not in value:
        raise ValueError(f"Missing time component in {value!r}")

    matched = _ISO_OFFSET.fullmatch(value)

    if matched is None:
        raise ValueError(f"Missing UTC offset in {value!r}")

    parsed = datetime.fromisoformat(matched["clock"])

    if parsed.tzinfo is not None:
        raise ValueError(f"Ambiguous UTC offset in {value!r}")

    if matched["zone"] == "Z":
        return parsed.replace(tzinfo=UTC)

    hours = int(matched["extended_hours"] or matched["basic_hours"])
    minutes = int(matched["extended_minutes"] or matched["basic_minutes"] or 0)
    seconds = int(matched["extended_seconds"] or matched["basic_seconds"] or 0)
    fraction = (matched["extended_fraction"] or matched["basic_fraction"] or "")[:6].ljust(6, "0")

    if hours > 23 or minutes > 59 or seconds > 59:
        raise ValueError(f"Invalid UTC offset in {value!r}")

    offset = timedelta(hours=hours, minutes=minutes, seconds=seconds, microseconds=int(fraction or 0))

    if matched["sign"] == "-":
        offset = -offset

    return (parsed - offset).replace(tzinfo=UTC)


def ReadFrozen(path: Path) -> str:
    """Verify the named UTF-8 vintage, normalizing platform line endings only."""

    data = path.read_bytes().replace(b"\r\n", b"\n")
    hashes = json.loads(path.with_name("manifest.json").read_text(encoding="utf-8"))["sha256"]

    if hashlib.sha256(data).hexdigest() != hashes[path.name]:
        raise ValueError(f"Changed vintage for {path.name}")

    return data.decode("utf-8")


@dataclass(frozen=True)
class Sample:
    """Identify a valuation in the dated universe, before any outcomes are known."""

    security_id: str
    issuer_id: str
    as_of: datetime
    fold: str
    stratum: str
    pair: str


@dataclass(frozen=True)
class Reading:
    """Retain the original value and the publication chain of one source revision."""

    security_id: str
    field: str
    source: str
    value: str
    effective_at: datetime
    published_at: datetime | None
    available_at: datetime | None
    retrieved_at: datetime
    revision: int


def IssuerFold(group_id: str) -> str:
    """Assign the frozen issuer group before selecting dates or inspecting outcomes."""

    digest = hashlib.sha256(f"bond-risk-v1|{group_id}".encode()).hexdigest()
    bucket = int(digest[:8], 16) % 10

    if bucket < 6:
        return "train"

    return "validation" if bucket < 8 else "test"


def ValidateSplits(samples: list[Sample]) -> None:
    """Require disjoint issuers, matched peers and fully purged prediction windows."""

    ids: dict[str, str] = {}
    pairs: dict[tuple[str, str, datetime], list[str]] = {}
    keys: set[tuple[str, datetime]] = set()
    periods: dict[str, list[datetime]] = {fold: [] for fold in FOLDS}

    for item in samples:
        key = item.security_id, item.as_of

        if not all((item.security_id, item.issuer_id, item.stratum, item.pair)) or key in keys:
            raise ValueError("Missing identity or duplicate sample")

        if ids.setdefault(item.security_id, item.issuer_id) != item.issuer_id:
            raise ValueError("Security changed issuer without a dated identity mapping")

        if item.fold != IssuerFold(item.issuer_id):
            raise ValueError("Unknown fold or issuer crosses frozen split")

        keys.add(key)
        periods[item.fold].append(item.as_of)
        pairs.setdefault((item.pair, item.stratum, item.as_of), []).append(item.issuer_id)

    if any(len(group) != 2 or len(set(group)) != 2 for group in pairs.values()):
        raise ValueError("Each matched pair requires two different issuers in the same stratum and period")

    if not all(periods.values()):
        raise ValueError("Missing evaluation split")

    for earlier, later in pairwise(FOLDS):
        if max(periods[earlier]) + HORIZON + REPORTING_LAG >= min(periods[later]):
            raise ValueError("Label window or reporting lag overlaps the next split")


def AsOf(sample: Sample, readings: list[Reading]) -> tuple[dict[str, Reading], dict[str, str]]:
    """Select the latest observable revision per field and explain unusable data."""

    selected: dict[str, Reading] = {}
    seen: dict[tuple[str, tuple[datetime, int]], Reading] = {}
    gaps: dict[str, str] = {}

    for row in readings:
        if row.security_id != sample.security_id or row.effective_at > sample.as_of:
            continue

        # A later revision must not even change the missingness indicators.
        if any(t > sample.as_of for t in (row.published_at, row.available_at) if t is not None):
            continue

        if row.published_at is None or row.available_at is None:
            if row.retrieved_at <= sample.as_of:
                gaps[row.field] = "unknown_publication_or_availability"

            continue

        if row.field == "broker_risk" and row.retrieved_at > sample.as_of:
            continue

        if row.field not in FIELDS or not row.source or not row.value or row.revision < 1:
            raise ValueError("Unknown or incomplete input field")

        if not row.published_at <= row.available_at <= row.retrieved_at:
            raise ValueError("Impossible publication, availability or retrieval order")

        if row.field == "clean_price_pct" and sample.as_of - row.effective_at > PRICE_LIMIT:
            gaps.setdefault(row.field, "stale_price")
            continue

        version = row.effective_at, row.revision

        if seen.setdefault((row.field, version), row) != row:
            raise ValueError("Conflicting copies of one revision")

        previous = selected.get(row.field)

        if previous and row.source != previous.source:
            raise ValueError("Select one source per field before replay")

        if previous is None or version > (previous.effective_at, previous.revision):
            selected[row.field] = row

    return selected, {field: gaps.get(field, "unobserved") for field in sorted(FIELDS - selected.keys())}


def LoadInputs(folder: Path = FIXTURES) -> tuple[list[Sample], list[Reading]]:
    """Load split membership and candidate vintages without opening the outcome file."""

    splits = csv.DictReader(io.StringIO(ReadFrozen(folder / "splits.csv")))
    samples = [
        Sample(row["security_id"], row["issuer_id"], Instant(row["as_of"]), row["fold"], row["stratum"], row["pair"])
        for row in splits
    ]
    ValidateSplits(samples)
    observations = csv.DictReader(io.StringIO(ReadFrozen(folder / "observations.csv")))
    readings = [
        Reading(
            row["security_id"], row["field"], row["source"], row["value"], Instant(row["effective_at"]),
            Instant(row["published_at"]) if row["published_at"] else None,
            Instant(row["available_at"]) if row["available_at"] else None,
            Instant(row["retrieved_at"]), int(row["revision"]),
        )
        for row in observations
    ]

    return samples, readings


class Snapshot(TypedDict):
    """Expose the key, eligible inputs and gaps independently from matching and labels."""

    security_id: str
    issuer_id: str
    as_of: str
    values: dict[str, str]
    gaps: dict[str, str]


def Snapshots(samples: list[Sample], readings: list[Reading]) -> list[Snapshot]:
    """Build the frozen predictor view without join metadata or future revisions."""

    snapshots = []

    for sample in samples:
        selected, gaps = AsOf(sample, readings)
        snapshots.append(Snapshot(
            security_id=sample.security_id, issuer_id=sample.issuer_id, as_of=sample.as_of.isoformat(),
            values={name: row.value for name, row in selected.items()}, gaps=gaps,
        ))

    return snapshots


def CountOutcomes(samples: list[Sample], outcomes: list[dict[str, str]]) -> dict[str, Counter[str]]:
    """Count separate endpoints per valuation period and class after the inputs are frozen."""

    index = {(item.security_id, item.as_of): item for item in samples}
    counts: dict[str, Counter[str]] = {}
    follow_up: dict[tuple[str, datetime], tuple[str, datetime]] = {}
    events: dict[tuple[str, datetime], dict[str, datetime]] = {}

    for row in outcomes:
        key = row["security_id"], Instant(row["as_of"])
        event = row["event"]
        occurred = Instant(row["occurred_at"])
        known = Instant(row["known_at"])
        horizon_end = key[1] + HORIZON

        if key not in index or event not in EVENTS | FOLLOW_UP:
            raise ValueError("Unregistered sample or outcome")

        if not key[1] < occurred <= horizon_end or not occurred <= known <= horizon_end + REPORTING_LAG:
            raise ValueError("Event or disclosure outside its evaluation window")

        if event in FOLLOW_UP:
            if key in follow_up or (event == "complete" and occurred != horizon_end):
                raise ValueError("Ambiguous or incomplete follow-up")

            follow_up[key] = event, occurred

        else:
            history = events.setdefault(key, {})

            if event in history:
                raise ValueError("Fixture expects the first occurrence of each endpoint")

            history[event] = occurred

    for key, sample in index.items():
        if key not in follow_up:
            raise ValueError("Missing follow-up cannot count as a negative example")

        status, end = follow_up[key]
        group = f"{sample.fold} {sample.as_of.date()} {sample.stratum}"
        totals = counts.setdefault(group, Counter())
        totals["samples"] += 1
        totals[status] += 1

        history = events.get(key, {})
        market_ends = [history[name] for name in ("no_market", "delisted") if name in history]

        if "cured" in history and ("late" not in history or history["late"] >= history["cured"]):
            raise ValueError("Fixture cure requires a preceding missed payment")

        for event, when in history.items():
            if when > end:
                raise ValueError("Outcome after end of follow-up")

            if event in {"drawdown", "liquidity_crisis"} and any(stop <= when for stop in market_ends):
                raise ValueError("Market outcome without reliable trading")

            totals[event] += 1

    return counts


def Main(folder: Path = FIXTURES) -> None:
    """Print the fixture audit without producing estimates or fitted parameters."""

    samples, readings = LoadInputs(folder)
    snapshots = Snapshots(samples, readings)

    if snapshots != json.loads(ReadFrozen(folder / "snapshots.json")):
        raise ValueError("Input replay diverged from frozen snapshots")

    gaps = Counter(reason for row in snapshots for reason in row["gaps"].values())
    outcomes = list(csv.DictReader(io.StringIO(ReadFrozen(folder / "outcomes.csv"))))
    counts = CountOutcomes(samples, outcomes)
    controls = json.loads(ReadFrozen(folder / "ofz.json"))
    print(json.dumps({"synthetic": counts, "gaps": gaps, "unlabelled_controls": len(controls["bonds"])}, indent=2))


if __name__ == "__main__":
    Main()
