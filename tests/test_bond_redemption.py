"""Check gross redemption minima independently of pricing, fee and exercise models."""

from dataclasses import replace
from datetime import date, datetime
from decimal import Decimal, Inexact, localcontext
from typing import Any

import pytest

from tksbrokerapi.bond_redemption import (
    CompareRedemptionYields,
    RedemptionComparison,
    RedemptionYield,
)
from tksbrokerapi.domain.money import Money

_MATURITY = RedemptionYield(
    scenario="no exercise", kind="maturity", instrument_id="listing/bond", source="public terms/v1",
    settlement=date(2026, 12, 15), horizon=date(2030, 12, 15), dirty_price=Money(1000, "RUB"),
    day_basis=365, eligible=True, gross_annual_effective_pct=Decimal("6.2"),
)
_CALL = replace(
    _MATURITY, scenario="call A", kind="issuer_call", horizon=date(2028, 12, 15),
    gross_annual_effective_pct=Decimal("4.85"),
)
_PUT = replace(
    _CALL, scenario="put", kind="holder_put", horizon=date(2027, 12, 15),
    gross_annual_effective_pct=Decimal("-1.1"),
)


def _Compare(
    *scenarios: RedemptionYield, complete: bool = True, perpetual: bool = False,
) -> RedemptionComparison:
    """Supply explicit coverage of rights independently of the available rows."""

    return CompareRedemptionYields(scenarios, issuer_rights_complete=complete, perpetual=perpetual)


def test_HolderPutAndMultipleIssuerRights() -> None:
    """A low voluntary put affects the requested minimum but cannot set the issuer minimum."""

    second = replace(_CALL, scenario="call B", horizon=date(2029, 12, 15), gross_annual_effective_pct=Decimal(3))
    rows = (_MATURITY, second, _PUT, _CALL)
    result = _Compare(*rows)
    assert result == _Compare(*reversed(rows)), "Receipt order changed a comparison"
    assert result.requested.minimum_pct == Decimal("-1.1"), "A voluntary redemption disappeared"
    assert result.requested.holder_puts_participate and result.requested.winners == ("put",), "Lost the put"
    assert result.yield_to_worst_pct == Decimal(3), "Expected the lower of both calls and maturity"
    assert result.issuer_adverse.winners == ("call B",), "Selected the first call instead of the lowest"
    assert result.issuer_adverse.included == ("call A", "call B", "no exercise"), "Incorrect issuer set"
    assert not result.issuer_adverse.holder_puts_participate, "Put leaked into issuer rights"


def test_ExactTiesAndNearMatches() -> None:
    """Rounding a yield to display precision would manufacture a third winner."""

    tie = replace(_MATURITY, gross_annual_effective_pct=Decimal("4.8500"))
    near = replace(_CALL, scenario="call B", gross_annual_effective_pct=Decimal("4.8500000000000000001"))

    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        result = _Compare(tie, near, _CALL)

    assert result.requested == result.issuer_adverse, "A call-only comparison disagrees with issuer rights"
    assert result.issuer_adverse.winners == ("call A", "no exercise"), "Wrong tie or premature rounding"
    assert result.issuer_adverse.status == "available", "A measured tie became a gap"


def test_NoExerciseAndExpiredCall() -> None:
    """Ineligible rights with known reasons cannot depress a zero yield."""

    zero = replace(_MATURITY, gross_annual_effective_pct=Decimal(0))
    expired = replace(
        _CALL, eligible=False, horizon=_MATURITY.settlement, gross_annual_effective_pct=None,
        reason="notice period expired",
    )
    result = _Compare(expired, zero)
    assert result.yield_to_worst_pct == 0 and result.issuer_adverse.winners == ("no exercise",), "Lost zero"
    assert result.issuer_adverse.missing == () and expired in result.scenarios, "Lost exclusion evidence"
    assert result.requested == _Compare(zero).requested, "An excluded call altered coverage"


@pytest.mark.parametrize("changes", [
    {"reason": "missing payoff"},
    {"eligible": None, "reason": "eligibility disputed"},
    {"kind": "unknown", "reason": "ambiguous direction"},
    {"horizon": None, "reason": "unknown exercise date"},
])
def test_UnresolvedRightBlocksBothMinima(changes: dict[str, Any]) -> None:
    """A complete inventory alone does not establish a numeric minimum."""

    missing = replace(_CALL, gross_annual_effective_pct=None, **changes)
    result = _Compare(_MATURITY, missing, _PUT)

    for summary in (result.requested, result.issuer_adverse):
        assert summary.minimum_pct is None and not summary.winners, "An incomplete result has a winner"
        assert summary.status == "unavailable" and summary.missing == ("call A",), "Gap not identified"

    assert missing in result.scenarios and result.yield_to_worst_pct is None, "An eligible right was dropped"


def test_UnresolvedPutAffectsOnlyRequestedMinimum() -> None:
    """Incomplete put terms have no effect on a complete set of issuer rights."""

    missing = replace(_PUT, gross_annual_effective_pct=None, reason="unresolved exercise amount")
    result = _Compare(_MATURITY, _CALL, missing)
    assert result.requested.minimum_pct is None and result.requested.missing == ("put",), "Missing put ignored"
    assert result.yield_to_worst_pct == Decimal("4.85"), "Put mistakenly counted as issuer right"


@pytest.mark.parametrize(("scenarios", "complete", "perpetual", "reason"), [
    ((_MATURITY, _CALL), False, False, "incomplete_issuer_rights"),
    ((_CALL,), True, False, "missing_maturity"),
    ((_CALL,), True, True, "perpetual"),
])
def test_SubsetMinimumIsNotUnconditionalYieldToWorst(
    scenarios: tuple[RedemptionYield, ...], complete: bool, perpetual: bool, reason: str,
) -> None:
    """An explicitly requested minimum can exist without a complete issuer comparison."""

    result = _Compare(*scenarios, complete=complete, perpetual=perpetual)
    assert result.requested.minimum_pct == Decimal("4.85"), "Valid requested comparison suppressed"
    assert result.yield_to_worst_pct is None and result.issuer_adverse.reason == reason, "Unqualified YTW"


def test_OnlyExcludedRights() -> None:
    """A nonempty request may contain no applicable exercise."""

    excluded = replace(_PUT, eligible=False, gross_annual_effective_pct=None, reason="ineligible")
    result = _Compare(excluded, perpetual=True)
    assert result.requested.reason == "no_applicable_redemption", "Empty minimum lacks a reason"
    assert not result.requested.holder_puts_participate, "Excluded put was counted"


@pytest.mark.parametrize("changes", [
    {"scenario": " "}, {"source": ""}, {"instrument_id": "listing/bond "}, {"kind": "repo"},
    {"kind": "unknown"}, {"kind": "conversion"}, {"eligible": None}, {"eligible": 1}, {"eligible": False},
    {"settlement": datetime(2026, 12, 15)}, {"horizon": _CALL.settlement}, {"horizon": None},
    {"horizon": datetime(2028, 12, 15)}, {"dirty_price": Money(0, "RUB")}, {"dirty_price": 1000},
    {"day_basis": True}, {"day_basis": 0}, {"reason": "unexpected"}, {"gross_annual_effective_pct": None},
    {"gross_annual_effective_pct": Decimal(-100)}, {"gross_annual_effective_pct": Decimal("NaN")},
    {"gross_annual_effective_pct": Decimal("Infinity")}, {"gross_annual_effective_pct": 5.0},
    {"gross_annual_effective_pct": None, "reason": " "},
    {"kind": "maturity", "eligible": False, "gross_annual_effective_pct": None, "reason": "excluded"},
])
def test_InvalidObservation(changes: dict[str, Any]) -> None:
    """Reject fabricated dates, implied eligibility and ambiguous cash or rate conventions."""

    with pytest.raises((TypeError, ValueError)):
        _Compare(replace(_CALL, **changes))


@pytest.mark.parametrize("changes", [
    {"instrument_id": "listing/other"}, {"dirty_price": Money(1000, "USD")},
    {"dirty_price": Money(1001, "RUB")}, {"settlement": date(2026, 12, 16)}, {"day_basis": 360},
    {"horizon": date(2031, 1, 1)}, {"scenario": _MATURITY.scenario}, {"kind": "maturity"},
])
def test_IncompatibleScenarios(changes: dict[str, Any]) -> None:
    """Never compare different securities, valuation bases or contradictory redemption terms."""

    with pytest.raises(ValueError):
        _Compare(_MATURITY, replace(_CALL, **changes))


@pytest.mark.parametrize(("rows", "complete", "perpetual"), [
    ((), True, False), ([_CALL], True, False), ((object(),), True, False), ((_MATURITY,), True, True),
    ((_CALL,), 1, False), ((_CALL,), True, None),
])
def test_InvalidInventory(rows: Any, complete: Any, perpetual: Any) -> None:
    """The caller must identify the issuer coverage and supply immutable observations."""

    with pytest.raises((TypeError, ValueError)):
        CompareRedemptionYields(rows, issuer_rights_complete=complete, perpetual=perpetual)


def test_RevalidateAndDetachFrozenObservations() -> None:
    """Reject a forged row and keep accepted evidence independent of caller mutation."""

    forged = replace(_MATURITY)
    object.__setattr__(forged, "gross_annual_effective_pct", 1)

    with pytest.raises(ValueError, match="finite percent"):
        _Compare(forged)

    forged_price = Money(1000, "RUB")
    object.__setattr__(forged_price, "amount", 1000)
    forged = replace(_MATURITY)
    object.__setattr__(forged, "dirty_price", forged_price)

    with pytest.raises(ValueError, match="exact finite money"):
        _Compare(forged)

    price = Money(1000, "RUB")
    original = replace(_MATURITY, dirty_price=price)
    result = _Compare(original)
    object.__setattr__(original, "gross_annual_effective_pct", Decimal(1))
    object.__setattr__(price, "amount", Decimal(1))

    retained, = result.scenarios
    assert retained.gross_annual_effective_pct == Decimal("6.2")
    assert retained.dirty_price == Money(1000, "RUB")
    assert retained is not original and retained.dirty_price is not price
