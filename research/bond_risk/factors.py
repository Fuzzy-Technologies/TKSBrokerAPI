"""Research controls for #388. These hypotheses do not produce an instrument score."""

import csv
from collections import defaultdict
from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from fractions import Fraction
from itertools import pairwise
from math import isfinite
from pathlib import Path
from statistics import correlation, mean
from typing import TypedDict, cast


class _FactorRow(TypedDict):
    """The versioned CSV columns accepted by the research register."""

    field: str
    group: str
    rationale: str
    direction: str
    unit: str
    domain: str
    source: str
    window: str
    expiry: str
    applies: str
    requirement: str
    family: str
    calibration: str
    overlap: str


@dataclass(frozen=True, slots=True)
class Factor:
    """One hypothesis with common handling for absent observations and scenario overrides."""

    field: str
    group: str
    rationale: str
    direction: str
    unit: str
    domain: str
    source: str
    window: str
    expiry: str
    applies: str
    requirement: str
    family: str
    calibration: str
    overlap: str
    status: str = "hypothesis"
    override: str = "scenario_only"
    default: None = None

    @property
    def MissingPolicy(self) -> str:
        """Keep required gaps visible before evaluating any policy in #391."""

        return "withhold" if self.requirement == "required" else "report_gap"


def Register() -> tuple[Factor, ...]:
    """Read the local register and attach the common research conventions."""

    with Path(__file__).with_suffix(".csv").open(encoding="utf-8", newline="") as stream:
        return tuple(Factor(**cast(_FactorRow, row)) for row in csv.DictReader(stream))


@dataclass(frozen=True, slots=True)
class Profile:
    """Select applicable candidates before looking at provider coverage."""

    scopes: frozenset[str]
    required_groups: frozenset[str]

    def Candidates(self, *, augmented: bool = False) -> dict[str, Factor]:
        """Restrict the optional opinion block to the augmented bond comparison."""

        tags = self.scopes - {"augmented"}

        if augmented and "bond" in tags:
            tags = tags | {"augmented"}

        return {factor.field: factor for factor in Register() if factor.applies in tags}


CORPORATE = Profile(
    frozenset({"listed", "bond", "finite", "finite_fixed", "plain_bullet", "corporate", "nonfinancial_corporate"}),
    frozenset({"credit", "structure", "currency"}),
)
SOVEREIGN = Profile(
    (CORPORATE.scopes - {"corporate", "nonfinancial_corporate"}) | {"sovereign"},
    CORPORATE.required_groups,
)
EQUITY = Profile(frozenset({"listed"}), frozenset({"market", "liquidity"}))


@dataclass(frozen=True, slots=True)
class FactorInput:
    """One raw field in the shared synthetic snapshot, including its transitive input kinds."""

    field: str
    scope: str
    source: str
    lineage: tuple[str, ...]
    value: str | Decimal | bool | tuple[str, ...] | None
    unit: str
    state: str = "observed"

    def Allowed(self, candidates: dict[str, Factor]) -> bool:
        """Filter lineage before computing coverage. Preserve gaps in applicable fields."""

        factor = candidates.get(self.field)

        if not factor or not self.lineage:
            return False

        permitted = {"agency", "exchange", "issuer", "terms"}

        if factor.group == "broker_assessment":
            return "broker_opinion" in self.lineage and set(self.lineage) <= permitted | {"broker_opinion"}

        if self.field in {"issuer_rating", "agency_rating", "sovereign_rating"}:
            scope = "issue" if self.field == "agency_rating" else "issuer"

            return self.lineage == ("agency",) and self.scope == scope

        return set(self.lineage) <= permitted


# Both synthetic connectors carry the same corporate issue, issuer, cutoff and source vintage.
# The four connector-dependent fields can vary. Verified terms and notices remain shared.
EXAMPLE_CONTEXT = {
    "security_id": "DEMO-BOND-1", "issuer_id": "DEMO-ISSUER", "revision": 1,
    "effective_at": "2026-12-14T12:00Z", "published_at": "2026-12-14T12:01Z",
    "available_at": "2026-12-14T12:02Z", "retrieved_at": "2026-12-14T12:03Z",
    "as_of": "2026-12-14T12:04Z", "valid_until": "2026-12-14T12:05Z",
}
RAW_INPUTS = (
    FactorInput("nominal", "issue", "prospectus", ("terms",), Decimal("1000.00"), "RUB"),
    FactorInput("clean_price_pct", "issue", "venue", ("exchange",), Decimal("94.277"), "percent_of_par"),
)
REQUIRED = (
    FactorInput("payment_status", "issue", "issuer notice", ("issuer",), "current", "event state"),
    FactorInput("perpetual", "issue", "prospectus", ("terms",), False, "flag"),
    FactorInput("coupon_type", "issue", "prospectus", ("terms",), "fixed", "term category"),
    FactorInput("currency_legs", "issue", "terms and mandate", ("terms",), ("RUB",) * 4, "currency codes"),
)
FULL = (
    FactorInput("issuer_rating", "issuer", "agency-A", ("agency",), "A", "A-national"),
    FactorInput("agency_rating", "issue", "agency-A", ("agency",), "BBB", "A-national"),
    FactorInput("turnover", "issue", "venue", ("exchange",), Decimal("123456.78"), "RUB/session"),
    FactorInput("broker_risk", "issue", "provider", ("agency", "broker_opinion"), "HIGH", "demo-v1"),
    *REQUIRED,
)
SPARSE = (
    FULL[0],
    FactorInput("agency_rating", "issue", "provider", ("agency",), (), "A-national", "empty_list"),
    FactorInput("turnover", "issue", "provider", ("exchange",), None, "RUB/session", "unsupported"),
    FactorInput("broker_risk", "issue", "provider", ("broker_opinion",), None, "demo-v1", "omitted"),
    *REQUIRED,
)


@dataclass(frozen=True, slots=True)
class YieldBasis:
    """Identity of one dated comparison on a common gross yield basis."""

    currency: str
    valuation: date
    settlement: date
    sovereign_market: str
    day_count: str = "ACT/365"
    compounding: str = "annual_effective"
    optionality: str = "none"


@dataclass(frozen=True, slots=True)
class YieldPoint:
    """A prevalidated fixed bullet YTM in percentage points at a positive residual tenor."""

    basis: YieldBasis
    days: int
    yield_pct: Decimal


def SovereignPremiumBp(target: YieldPoint, grid: tuple[YieldPoint, ...]) -> Fraction | None:
    """Subtract a comparable sovereign YTM in exact basis points. Never extrapolate."""

    basis = target.basis

    if (
        not basis.currency.strip() or not basis.sovereign_market.strip() or basis.valuation > basis.settlement
        or basis.day_count != "ACT/365" or basis.compounding != "annual_effective" or basis.optionality != "none"
    ):
        return None

    for point in (target, *grid):
        if (
            point.basis != basis or type(point.days) is not int or point.days <= 0
            or not isinstance(point.yield_pct, Decimal) or not point.yield_pct.is_finite()
            or point.yield_pct <= -100
        ):
            return None

    if any(left.days >= right.days for left, right in pairwise(grid)):
        return None

    previous = None

    for point in grid:
        if point.days == target.days:
            return 100 * (Fraction(target.yield_pct) - Fraction(point.yield_pct))

        if previous and previous.days < target.days < point.days:
            weight = Fraction(target.days - previous.days, point.days - previous.days)
            benchmark = (1 - weight) * Fraction(previous.yield_pct) + weight * Fraction(point.yield_pct)

            return 100 * (Fraction(target.yield_pct) - benchmark)

        previous = point

    return None


def RankDependence(
    pairs: tuple[tuple[str, str, float, float], ...],
) -> dict[tuple[str, str], tuple[int, float | None]]:
    """Measure paired Spearman dependence within cohort and regime after explicit normalization."""

    strata: dict[tuple[str, str], list[tuple[float, float]]] = defaultdict(list)

    for cohort, regime, left, right in pairs:
        if not cohort or not regime or not isfinite(left) or not isfinite(right):
            raise ValueError("Require a comparable cohort, regime and two finite measurements")

        strata[cohort, regime].append((left, right))

    results = {}

    for key, observations in strata.items():
        x, y = zip(*observations)
        count = len(observations)
        identifiable = count >= 3 and len(set(x)) > 1 and len(set(y)) > 1
        results[key] = (count, correlation(x, y, method="ranked") if identifiable else None)

    return results


def ProxyControl(rows: tuple[tuple[str, str, int], ...]) -> Fraction:
    """Budget each overlapping block once in a synthetic ablation with integer control points."""

    if not rows:
        raise ValueError("A proxy comparison needs at least one observation")

    labels = {row.field: row.overlap.split() for row in Register()}
    canonical: dict[str, tuple[str, int]] = {}
    blocks = defaultdict(list)

    for identity, block, value in rows:
        if block not in labels.get(identity, ()) or type(value) is not int or not 0 <= value <= 100:
            raise ValueError("Require a declared overlap and an integer control in [0, 100]")

        if canonical.setdefault(identity, (block, value)) != (block, value):
            raise ValueError("Conflicting copies of one observation")

    for block, value in canonical.values():
        blocks[block].append(Fraction(value))

    return mean(mean(values) for values in blocks.values())
