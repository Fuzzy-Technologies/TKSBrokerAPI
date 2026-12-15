"""Research controls for incomplete bond evidence (#391). All points are synthetic."""

from dataclasses import dataclass, replace
from datetime import datetime
from decimal import Decimal
from fractions import Fraction
from random import Random
from typing import cast

from fuzzyroutines.presets import CreateUniversalFuzzyScale, UniversalFuzzyScalePolicy

_SCALE = CreateUniversalFuzzyScale()
_SELECTION = UniversalFuzzyScalePolicy()
_LEVELS = ("Min", "Low", "Med", "High", "Max")

_OBSERVED = {"observed", "validated_user"}
_GAPS = {"unsupported", "empty_list", "omitted", "stale", "invalid", "conflicting"}
_ARCHIVE_SOURCES = {"agency_rating": "agency", "payment_status": "registry"}
_REQUIRED = {"payment_status", "currency_legs", "perpetual", "coupon_type"}


@dataclass(frozen=True, slots=True)
class Evidence:
    """Preserve the raw source even when a points hypothesis is ineligible."""

    field: str
    group: str
    raw: object
    points: int | None
    source: str
    available_at: datetime
    expires_at: datetime
    weight: int = 1
    state: str = "observed"
    effective_at: datetime | None = None
    published_at: datetime | None = None
    retrieved_at: datetime | None = None
    security_id: str | None = None
    revision: int | None = None


@dataclass(frozen=True, slots=True)
class ArchiveRecord:
    """One independently verified source revision selected by the historical replay."""

    security_id: str
    field: str
    source: str
    value: str
    effective_at: datetime
    published_at: datetime
    available_at: datetime
    retrieved_at: datetime
    revision: int


@dataclass(frozen=True, slots=True)
class Policy:
    """One immutable experiment specification with field, substitution kind and points triples."""

    mode: str
    revision: str = ""
    author: str = ""
    rationale: str = ""
    issued_at: datetime | None = None
    fills: tuple[tuple[str, str, int], ...] = ()


@dataclass(frozen=True, slots=True)
class Estimate:
    """Exact coverage, conditional mean and worst-case range before any replacements."""

    original: dict[str, Fraction]
    redistributed: dict[str, Fraction]
    observed: Fraction | None
    usable: Fraction | None
    bounds: tuple[Fraction, Fraction] | None
    score: Fraction | None
    warnings: tuple[str, ...]

    @property
    def Comparable(self) -> Fraction | None:
        """Expose a separate complete-evidence comparator for the ablation."""

        return self.score if not self.warnings else None


@dataclass(frozen=True, slots=True)
class Study:
    """Keep inputs, effective states, policy and computed diagnostics together."""

    rows: tuple[Evidence, ...]
    as_of: datetime
    policy: Policy
    states: dict[str, str]
    groups: dict[str, Estimate]
    total: Estimate
    verified_archive: tuple[ArchiveRecord, ...] = ()


def _Aware(value: datetime) -> bool:
    """Require an explicit offset on the experiment clock."""

    return isinstance(value, datetime) and value.utcoffset() is not None


def _Points(value: object) -> bool:
    """Prevent flags or absent values from silently entering arithmetic."""

    return type(value) is int and 0 <= value <= 100


def _ArchiveMatch(row: Evidence, record: ArchiveRecord) -> None:
    """Bind the retrieval exception to the exact selected record, never to a field name alone."""

    if (
        _ARCHIVE_SOURCES.get(row.field) != row.source or row.group != "credit" or row.state != "observed"
        or not isinstance(row.security_id, str) or not row.security_id.strip()
        or type(row.revision) is not int or row.revision < 1 or type(record.revision) is not int
        or not isinstance(row.raw, str) or not row.raw.strip()
        or row.effective_at is None or row.published_at is None or row.retrieved_at is None
        or not row.published_at <= row.available_at <= row.retrieved_at
        or record != ArchiveRecord(
            row.security_id, row.field, row.source, row.raw, row.effective_at, row.published_at,
            row.available_at, row.retrieved_at, row.revision,
        )
    ):
        raise ValueError("Invalid or mismatched archive evidence")


def _State(row: Evidence, as_of: datetime, archive: ArchiveRecord | None) -> str:
    """Honor provider gaps, point-in-time eligibility and freshness independently of policy."""

    if (
        not row.field.strip() or not row.group.strip() or not row.source.strip()
        or type(row.weight) is not int or row.weight < 0
        or not _Aware(row.available_at) or not _Aware(row.expires_at) or row.available_at >= row.expires_at
        or row.state not in _OBSERVED | _GAPS | {"not_applicable"}
        or row.field in _REQUIRED and row.state == "not_applicable"
    ):
        raise ValueError("Invalid evidence specification")

    times: tuple[datetime | None, ...] = (
        row.available_at, row.effective_at, row.published_at, row.retrieved_at,
    )

    if any(not _Aware(time) for time in times if time is not None):
        raise ValueError("Observation timestamps require explicit offsets")

    if archive is not None:
        _ArchiveMatch(row, archive)
        times = (row.available_at, row.effective_at, row.published_at)

    if any(time > as_of for time in times if time is not None):
        return "future"

    if row.state not in _OBSERVED:
        return row.state

    if row.expires_at <= as_of:
        return "stale"

    if row.raw in (None, (), [], "") or not _Points(row.points):
        return "invalid"

    if row.field == "payment_status" and row.raw not in ("current", "late", "default", "cured"):
        return "invalid"

    return row.state


def _Substitutions(policy: Policy, states: dict[str, str], as_of: datetime) -> dict[str, int]:
    """Accept only declared scenario changes, keeping the observed set frozen."""

    if not isinstance(policy.fills, tuple) or not all(isinstance(item, tuple) for item in policy.fills):
        raise ValueError("Substitutions must be immutable")

    if policy.mode in ("Strict", "Adaptive") and not policy.fills:
        return {}

    issued_at = policy.issued_at

    if (
        policy.mode not in ("Custom", "Conservative")
        or not all(isinstance(item, str) and item.strip() for item in (policy.revision, policy.author, policy.rationale))
        or issued_at is None or not _Aware(issued_at) or issued_at > as_of
    ):
        raise ValueError("Invalid policy or missing policy provenance")

    result = {}

    for field, kind, value in policy.fills:
        if (
            field in result or states.get(field) in (None, "not_applicable")
            or kind not in ("assumed", "imputed", "overridden") or not _Points(value)
            or (states[field] in _OBSERVED) != (kind == "overridden")
            or policy.mode == "Conservative" and (kind != "assumed" or value != 100)
        ):
            raise ValueError("Invalid substitution for this policy and evidence")

        result[field] = value

    return result


def _Estimate(
    weights: dict[str, Fraction], observed: dict[str, int], usable: dict[str, int], critical: set[str],
    mode: str, default: bool, scenario: bool,
) -> Estimate:
    """Redistribute available mass once. Report extrema for missing points in [0, 100]."""

    warnings = []

    if default:
        warnings.append("unresolved_default")

    if critical:
        warnings.extend("required:" + key for key in sorted(critical))

    mass = sum(weights.values())

    if not mass:
        return Estimate({}, {}, None, None, None, None, (*warnings, "no_applicable_weight"))

    original = {key: value / mass for key, value in weights.items()}
    coverage = sum((original[key] for key in original.keys() & observed.keys()), Fraction())
    included = {key: value for key, value in original.items() if key in usable and value}
    usable_mass = sum(included.values(), Fraction())
    redistributed = {key: value / usable_mass for key, value in included.items()}
    lower = sum((original[key] * observed[key] for key in original.keys() & observed.keys()), Fraction())
    bounds = lower, lower + (1 - coverage) * 100

    if coverage < 1:
        warnings.append("incomplete")

    if not coverage:
        warnings.append("no_observation")

    if scenario:
        warnings.append("scenario")

    blocked = (
        default or not coverage or not usable_mass or (mode == "Strict" and critical)
        or (mode == "Conservative" and usable_mass < 1)
    )
    score = None if blocked else sum(
        (value * usable[key] for key, value in redistributed.items()), Fraction(),
    )

    return Estimate(original, redistributed, coverage, usable_mass, bounds, score, tuple(warnings))


def Evaluate(
    rows: tuple[Evidence, ...], budgets: dict[str, int], as_of: datetime, policy: Policy,
    *, verified_archive: tuple[ArchiveRecord, ...] = (),
) -> Study:
    """Accept late retrieval only for verified agency and registry revisions supplied by the replay."""

    if not _Aware(as_of) or {row.group for row in rows} != budgets.keys() or any(
        type(value) is not int or value < 0 for value in budgets.values()
    ):
        raise ValueError("Supply the full group inventory, nonnegative budgets and an aware cutoff")

    if not isinstance(verified_archive, tuple) or not all(isinstance(item, ArchiveRecord) for item in verified_archive):
        raise ValueError("Expected verified archive records")

    archive = {item.field: item for item in verified_archive}
    states = {row.field: _State(row, as_of, archive.get(row.field)) for row in rows}

    if len(archive) != len(verified_archive) or archive.keys() - states.keys():
        raise ValueError("Duplicate or unused archive record")

    if verified_archive and any(row.security_id != verified_archive[0].security_id for row in rows):
        raise ValueError("An archive replay must use one security")

    if len(states) != len(rows):
        raise ValueError("A field may enter only once")

    default = any(
        row.field == "payment_status" and row.raw == "default" and states[row.field] != "future" for row in rows
    )
    observed: dict[str, int] = {
        row.field: cast(int, row.points) for row in rows if states[row.field] in _OBSERVED
    }
    fills = _Substitutions(policy, states, as_of)
    usable = observed | fills
    critical = _REQUIRED - observed.keys()
    weights = {}
    groups = {}

    for group, budget in budgets.items():
        local = {
            row.field: row.weight for row in rows if row.group == group and states[row.field] != "not_applicable"
        }
        mass = sum(local.values())
        effective = {key: Fraction(budget * value, mass) if mass else Fraction() for key, value in local.items()}
        weights.update(effective)
        groups[group] = _Estimate(
            effective, observed, usable, critical & local.keys(), policy.mode,
            default and "payment_status" in local, bool(fills.keys() & local.keys()),
        )

    total = _Estimate(weights, observed, usable, critical, policy.mode, default, bool(fills))

    return Study(rows, as_of, policy, states, groups, total, verified_archive)


AS_OF = datetime.fromisoformat("2026-12-14T12:04Z")
_AVAILABLE = datetime.fromisoformat("2026-12-14T12:02Z")
_EXPIRY = datetime.fromisoformat("2026-12-14T12:05Z")
BUDGETS = {"credit": 3, "structure": 2, "currency": 1, "liquidity": 1, "broker_assessment": 1}


def Profile(name: str) -> tuple[Evidence, ...]:
    """Mirror #388 FULL and SPARSE by field ID for the augmented synthetic comparison."""

    if name not in ("FULL", "SPARSE"):
        raise ValueError("Unknown provider profile")

    rows: tuple[tuple[str, str, object, int, str], ...] = (
        ("issuer_rating", "credit", "A", 30, "agency-A"),
        ("agency_rating", "credit", "BBB", 70, "agency-A"),
        ("turnover", "liquidity", Decimal("123456.78"), 85, "venue"),
        ("broker_risk", "broker_assessment", "HIGH", 90, "provider"),
        ("payment_status", "credit", "current", 0, "issuer notice"),
        ("perpetual", "structure", False, 0, "prospectus"),
        ("coupon_type", "structure", "fixed", 15, "prospectus"),
        ("currency_legs", "currency", ("RUB",) * 4, 0, "terms and mandate"),
    )
    full = tuple(
        Evidence(
            row[0], row[1], row[2], row[3], row[4], _AVAILABLE, _EXPIRY,
            effective_at=datetime.fromisoformat("2026-12-14T12:00Z"),
            published_at=datetime.fromisoformat("2026-12-14T12:01Z"),
            retrieved_at=datetime.fromisoformat("2026-12-14T12:03Z"), security_id="DEMO-BOND-1", revision=1,
        )
        for row in rows
    )

    if name == "FULL":
        return full

    return (
        full[0],
        replace(full[1], raw=(), points=None, state="empty_list", source="provider"),
        replace(full[2], raw=None, points=None, state="unsupported", source="provider"),
        replace(full[3], raw=None, points=None, state="omitted"),
        *full[4:],
    )


def _Level(points: Fraction) -> str:
    """Apply the historical winner policy without rounding the input to whole points."""

    return _SCALE.Fuzzify(float(points / 100), _SELECTION).selectedTerms[0].name


def Experiment() -> str:
    """Return a deterministic comparison against a complete 30-point reference instrument."""

    full = Profile("FULL")
    ranked = sorted(full, key=lambda row: -cast(int, row.points))
    baseline = cast(Fraction, Evaluate(full, BUDGETS, AS_OF, Policy("Adaptive")).total.score)
    cases = {"FULL": full, "SPARSE": Profile("SPARSE")}

    for count in range(1, len(full) + 1):
        loss = {row.field for row in ranked[:count]}
        cases[f"top-{count}"] = tuple(replace(row, state="omitted") if row.field in loss else row for row in full)

    for group in BUDGETS:
        cases[group] = tuple(replace(row, state="unsupported") if row.group == group else row for row in full)

    random_loss = Random(391).sample(range(len(full)), 3)
    cases["random"] = tuple(replace(row, state="omitted") if i in random_loss else row for i, row in enumerate(full))
    cases["stale"] = tuple(
        replace(row, expires_at=AS_OF) if row.points is not None and row.points >= 70 else row for row in full
    )
    cases["selective"] = tuple(
        replace(row, state="omitted") if row.points is not None and row.points >= 70 else row for row in full
    )
    output = ["case observed usable adaptive level drift down reversal strict upper conservative warnings comparable"]

    for name, rows in cases.items():
        result = Evaluate(rows, BUDGETS, AS_OF, Policy("Adaptive"))
        total = result.total
        fills = tuple((key, "assumed", 100) for key, state in result.states.items() if state not in _OBSERVED)
        policy = Policy("Conservative", "stress-v1", "study", "upper endpoint", _AVAILABLE, fills)
        conservative = Evaluate(rows, BUDGETS, AS_OF, policy).total
        strict = Evaluate(rows, BUDGETS, AS_OF, Policy("Strict")).total
        score = total.score
        changes = ("-",) * 4 if score is None else (
            _Level(score), score - baseline, int(_LEVELS.index(_Level(score)) < _LEVELS.index(_Level(baseline))),
            int((score - 30) * (baseline - 30) < 0),
        )
        upper = None if total.bounds is None else total.bounds[1]
        fields = (
            name, total.observed, conservative.usable, score, *changes, strict.score, upper,
            conservative.score, ",".join(total.warnings) or "-", total.Comparable,
        )
        output.append(" ".join("-" if value is None else str(value) for value in fields))

    return "\n".join(output)


if __name__ == "__main__":
    print(Experiment())
