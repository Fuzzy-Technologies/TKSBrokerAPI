"""Compare gross annual effective yields for one bond without inferring exercise terms.

Use one result per contractual redemption path, including any unresolved rights.
Supply yields in percentage points on the same dirty price per bond. Determine
entitlement, notice periods, dated cash flows and payoffs upstream. This module
does not price contracts, infer eligibility, access markets or select trades.

>>> from dataclasses import replace
>>> maturity = RedemptionYield(
...     instrument_id="example/bond", source="terms/v1", scenario="no exercise",
...     kind="maturity", eligible=True, settlement=date(2026, 12, 15),
...     horizon=date(2030, 12, 15), dirty_price=Money(1000, "RUB"),
...     day_basis=365, gross_annual_effective_pct=Decimal("6.2"),
... )
>>> call = replace(maturity, scenario="call", kind="issuer_call",
...                horizon=date(2028, 12, 15), gross_annual_effective_pct=Decimal("4.85"))
>>> put = replace(call, scenario="put", kind="holder_put", gross_annual_effective_pct=Decimal("3"))
>>> result = CompareRedemptionYields((maturity, call, put), issuer_rights_complete=True, perpetual=False)
>>> result.requested.minimum_pct, result.requested.winners
(Decimal('3'), ('put',))
>>> result.yield_to_worst_pct, result.issuer_adverse.winners
(Decimal('4.85'), ('call',))
"""

from dataclasses import dataclass
from datetime import date
from decimal import Decimal
from typing import Literal

from tksbrokerapi.domain.money import Money


def _Money(value: object) -> Money:
    """Revalidate and detach one exact canonical money value."""

    if (
        type(value) is not Money
        or type(value.amount) is not Decimal
        or not value.amount.is_finite()
        or type(value.currency) is not str
    ):
        raise ValueError("dirty price must be exact finite money")

    copied = Money(value.amount, value.currency)

    if copied.currency != value.currency:
        raise ValueError("dirty-price currency must already be canonical")

    return copied


@dataclass(frozen=True, slots=True, kw_only=True)
class RedemptionYield:
    """One named gross yield or an explicit gap on a common ACT/day_basis valuation.

    The maturity row represents no exercise. Use unknown for an unresolved
    direction and eligible=None for unresolved eligibility. Supply a reason
    instead of a yield for missing or excluded outcomes. The source identifies
    the evidence and assumptions used to solve the path, before fees and taxes.
    """

    instrument_id: str
    source: str
    scenario: str
    kind: Literal["maturity", "issuer_call", "holder_put", "unknown"]
    eligible: bool | None
    settlement: date
    horizon: date | None
    dirty_price: Money
    day_basis: int
    gross_annual_effective_pct: Decimal | None
    reason: str | None = None

    def __post_init__(self) -> None:
        """Reject contradictory evidence before an observation can enter a minimum."""

        for label in (self.instrument_id, self.source, self.scenario):
            if type(label) is not str or not label or label.strip() != label:
                raise ValueError("instrument, source and scenario need unambiguous text")

        if type(self.kind) is not str or self.kind not in ("maturity", "issuer_call", "holder_put", "unknown"):
            raise ValueError("expected maturity, issuer call, holder put or unresolved direction")

        if self.eligible is not None and type(self.eligible) is not bool:
            raise TypeError("eligibility requires an explicit boolean or None")

        if self.kind == "maturity" and self.eligible is not True:
            raise ValueError("the no-exercise path cannot be excluded")

        if type(self.settlement) is not date or (self.horizon is not None and type(self.horizon) is not date):
            raise TypeError("settlement and redemption require calendar dates")

        if self.horizon is not None and self.horizon <= self.settlement and self.eligible is not False:
            raise ValueError("applicable redemptions must follow settlement")

        if type(self.day_basis) is not int or self.day_basis <= 0:
            raise ValueError("the ACT basis must be a positive number of days")

        if _Money(self.dirty_price).amount <= 0:
            raise ValueError("dirty price per bond must be positive money")

        rate = self.gross_annual_effective_pct

        if rate is None:
            if type(self.reason) is not str or not self.reason or self.reason.strip() != self.reason:
                raise ValueError("missing and excluded yields require a reason")

        elif (
            type(rate) is not Decimal or not rate.is_finite() or rate <= -100 or self.reason is not None
            or self.eligible is not True or self.horizon is None or self.kind == "unknown"
        ):
            raise ValueError("a yield requires an eligible dated outcome and a finite percent above -100")


@dataclass(frozen=True, slots=True, kw_only=True)
class YieldMinimum:
    """Percent and exact ties. Included and missing identify priced and unresolved paths."""

    minimum_pct: Decimal | None
    winners: tuple[str, ...]
    included: tuple[str, ...]
    missing: tuple[str, ...]
    holder_puts_participate: bool
    reason: str | None

    @property
    def status(self) -> Literal["available", "unavailable"]:
        """Keep zero and negative returns distinct from unknown results."""

        return "available" if self.reason is None else "unavailable"


@dataclass(frozen=True, slots=True, kw_only=True)
class RedemptionComparison:
    """Both coverage decisions and their complete evidence, including excluded paths."""

    scenarios: tuple[RedemptionYield, ...]
    issuer_rights_complete: bool
    perpetual: bool
    requested: YieldMinimum
    issuer_adverse: YieldMinimum

    @property
    def yield_to_worst_pct(self) -> Decimal | None:
        """Minimum over maturity and all applicable issuer rights, when established."""

        return self.issuer_adverse.minimum_pct


def _Minimum(rows: tuple[RedemptionYield, ...], reason: str | None = None) -> YieldMinimum:
    """Never infer a minimum by silently dropping a missing eligible payoff."""

    priced = {
        row.scenario: row.gross_annual_effective_pct for row in rows if row.gross_annual_effective_pct is not None
    }
    missing = tuple(row.scenario for row in rows if row.gross_annual_effective_pct is None)

    if reason is None and missing:
        reason = "unresolved_redemption"

    if reason is None and not priced:
        reason = "no_applicable_redemption"

    minimum = min(priced.values()) if reason is None else None

    return YieldMinimum(
        minimum_pct=minimum, winners=tuple(name for name, value in priced.items() if value == minimum),
        included=tuple(priced), missing=missing, reason=reason,
        holder_puts_participate=any(row.kind == "holder_put" for row in rows),
    )


def CompareRedemptionYields(
    scenarios: tuple[RedemptionYield, ...], *, issuer_rights_complete: bool, perpetual: bool,
) -> RedemptionComparison:
    """Compare explicit redemption outcomes for one settlement without rounding.

    The requested minimum includes applicable holder puts. For yield to worst,
    exclude holder puts and require a maturity path plus affirmative coverage of
    all applicable issuer rights. Mark issuer_rights_complete=False for a subset
    or uncertain inventory. A perpetual bond has no finite no-exercise baseline.

    Unknown eligibility or direction blocks each affected comparison. Known
    exclusions remain in scenarios. Exact ties are listed by scenario name.
    Inconsistent terms and incompatible valuation inputs raise.
    """

    if type(issuer_rights_complete) is not bool or type(perpetual) is not bool:
        raise TypeError("coverage and perpetual status require explicit booleans")

    if type(scenarios) is not tuple or not scenarios or any(type(row) is not RedemptionYield for row in scenarios):
        raise TypeError("expected a nonempty tuple of redemption yields")

    detached = []

    for row in scenarios:
        RedemptionYield.__post_init__(row)
        detached.append(RedemptionYield(
            instrument_id=row.instrument_id, source=row.source, scenario=row.scenario, kind=row.kind,
            eligible=row.eligible, settlement=row.settlement, horizon=row.horizon,
            dirty_price=_Money(row.dirty_price), day_basis=row.day_basis,
            gross_annual_effective_pct=row.gross_annual_effective_pct, reason=row.reason,
        ))

    scenarios = tuple(detached)

    if len({row.scenario for row in scenarios}) != len(scenarios):
        raise ValueError("each redemption scenario needs a distinct name")

    if len({(row.instrument_id, row.settlement, row.dirty_price, row.day_basis) for row in scenarios}) != 1:
        raise ValueError("compare one bond at the same settlement, dirty price and day basis")

    maturities = [row for row in scenarios if row.kind == "maturity"]

    if len(maturities) > 1 or (perpetual and maturities):
        raise ValueError("inconsistent no-exercise paths")

    ordered = tuple(sorted(scenarios, key=lambda row: row.scenario))
    applicable = tuple(row for row in ordered if row.eligible is not False)
    end = maturities[0].horizon if maturities else None

    if end is not None and any(row.horizon is not None and row.horizon > end for row in applicable):
        raise ValueError("redemption cannot follow maturity")

    reason = None

    if perpetual:
        reason = "perpetual"

    elif not maturities:
        reason = "missing_maturity"

    elif not issuer_rights_complete:
        reason = "incomplete_issuer_rights"

    return RedemptionComparison(
        scenarios=ordered,
        issuer_rights_complete=issuer_rights_complete, perpetual=perpetual,
        requested=_Minimum(applicable),
        issuer_adverse=_Minimum(tuple(row for row in applicable if row.kind != "holder_put"), reason),
    )
