"""Offline controls for the candidate register. These are synthetic data, not scoring defaults."""

from dataclasses import astuple, replace
from datetime import date
from decimal import Decimal
from fractions import Fraction

import pytest

from research.bond_risk.factors import (
    CORPORATE,
    EQUITY,
    EXAMPLE_CONTEXT,
    FULL,
    RAW_INPUTS,
    REQUIRED,
    SOVEREIGN,
    SPARSE,
    ProxyControl,
    RankDependence,
    Register,
    SovereignPremiumBp,
    YieldBasis,
    YieldPoint,
)

BASIS = YieldBasis("RUB", date(2026, 12, 14), date(2026, 12, 15), "RU")
REFERENCE = YieldPoint(BASIS, 365, Decimal("10.00"))


def test_RegisterContract():
    """Catch missing research fields, silent defaults and orphaned profile selectors."""

    factors = Register()
    keys = {row.field for row in factors}
    groups = {row.group for row in factors}
    assert len(keys) == len(factors), "Duplicate factor identifiers would change the comparison"
    assert groups == {
        "credit", "liquidity", "market", "interest_rate", "structure", "currency",
        "relative_yield", "country_sector", "broker_assessment",
    }, "The register must address all nine risk groups"
    exposed = replace(CORPORATE, scopes=CORPORATE.scopes | {"fx_exposed"})
    candidates = exposed.Candidates(augmented=True) | SOVEREIGN.Candidates()
    assert keys == candidates.keys(), "An unknown applicability tag suppressed a candidate"

    for row in factors:
        assert all(isinstance(value, str) and value.strip() for value in astuple(row)[:-1]), f"Gap in {row.field}"
        assert row.status == "hypothesis", "Production methodology requires an owner decision"
        assert row.default is None and row.override == "scenario_only", "No unobserved evidence by default"
        assert row.requirement in {"optional", "required"}, f"Unknown requirement for {row.field}"
        expected = "withhold" if row.requirement == "required" else "report_gap"
        assert row.MissingPolicy == expected, "Missing inputs must stay visible"


def test_InstrumentApplicability():
    """The same missing corporate rating has different applicability for a sovereign."""

    corporate = CORPORATE.Candidates()
    sovereign = SOVEREIGN.Candidates()
    assert "issuer_rating" in corporate and "issuer_rating" not in sovereign, "Corporate eligibility leaked"
    assert "sovereign_rating" in sovereign and "sovereign_rating" not in corporate, "Sovereign scope leaked"
    assert "agency_rating" in sovereign, "An issue rating is separate from the corporate issuer grade"
    assert "interest_cover" not in sovereign, "Sovereign bonds must not require corporate financials"

    equity = EQUITY.Candidates(augmented=True)
    assert EQUITY.required_groups <= {row.group for row in equity.values()}, "Missing required equity group"
    assert all(row.applies == "listed" for row in equity.values()), "Equities received dummy bond fields"


def test_MatchedProviders():
    """Keep provenance, gaps and exact quotations for two reads of one security."""

    assert EXAMPLE_CONTEXT["published_at"] <= EXAMPLE_CONTEXT["available_at"] <= EXAMPLE_CONTEXT["as_of"], (
        "Example observations must have been available at the cutoff"
    )
    assert {(item.field, item.scope) for item in FULL} == {(item.field, item.scope) for item in SPARSE}, (
        "Matched connectors must describe the same applicable dimensions"
    )
    assert FULL[0] == SPARSE[0] and FULL[0].scope == "issuer", "An unchanged agency grade must survive transport"
    assert FULL[1].scope == "issue" and FULL[1].value != FULL[0].value, "Issuer and issue ratings were merged"
    assert SPARSE[1].value == () and SPARSE[1].state == "empty_list", "Empty ratings are not adverse grades"
    assert SPARSE[2].value is None and SPARSE[2].state == "unsupported", "No turnover capability is not zero"

    mandatory = {name for name, row in CORPORATE.Candidates().items() if row.requirement == "required"}

    for sample in FULL, SPARSE:
        assert mandatory <= {r.field for r in sample if r.state == "observed"}, "A required observation was lost"

    nominal, quote = RAW_INPUTS
    assert (nominal.unit, quote.unit) == ("RUB", "percent_of_par"), "Quote or cash unit lost"
    assert nominal.value.as_tuple() == Decimal("1000.00").as_tuple(), "Nominal lost its decimal scale"
    assert nominal.value * quote.value / 100 == Decimal("942.77"), "Explicit par conversion failed"


def test_OpinionIsolation():
    """Hold the independent inputs fixed under changes, removal and relabeling of a broker opinion."""

    candidates = CORPORATE.Candidates()
    expected = (*FULL[:3], *REQUIRED)
    opinion = FULL[3]

    for sample in (FULL, expected, (*expected, replace(opinion, value="LOW"))):
        allowed = tuple(row for row in sample if row.Allowed(candidates))
        assert allowed == expected, "The independent comparison changed with broker opinion"

    assert all(row.Allowed(CORPORATE.Candidates(augmented=True)) for row in FULL), "Augmented evidence lost"
    assert "broker_risk" not in candidates, "Opinion changed the independent coverage denominator"

    assert not replace(FULL[1], scope="issuer").Allowed(candidates), "A grade changed subjects"
    assert not replace(FULL[0], scope="issue").Allowed(candidates), "Issuer grades cannot stand in for issue grades"

    for lineage in (opinion.lineage, (), ("unverified",)):
        assert not replace(FULL[1], lineage=lineage).Allowed(candidates), "Unverified agency provenance leaked"


@pytest.mark.parametrize(("dirty", "coupon", "premium"), [("1100", "210", 0), ("800", "0", 1500), ("1000", "80", -200)])
def test_OneYearPremium(dirty, coupon, premium):
    """High coupons may price at ordinary yield while a discount may carry high excess yield."""

    redemption = Decimal(1000) + Decimal(coupon)
    gross_pct = (redemption / Decimal(dirty) - 1) * 100
    target = YieldPoint(BASIS, 365, gross_pct)
    assert SovereignPremiumBp(target, (REFERENCE,)) == premium, "Subtract matched yields in basis points"


def test_GridInterpolation():
    """Interpolate comparable annual yields inside the grid with no endpoint substitution."""

    low = YieldPoint(BASIS, 364, Decimal(9))
    high = YieldPoint(BASIS, 367, Decimal(11))
    assert SovereignPremiumBp(REFERENCE, (low, high)) == Fraction(100, 3), "Early rounding changed the spread"

    for grid in ((), (low,), (high,), (high, low), (low, low, high)):
        assert SovereignPremiumBp(REFERENCE, grid) is None, "A missing or invalid grid produced a benchmark"


@pytest.mark.parametrize("change", [
    {"currency": "USD"}, {"valuation": date(2026, 12, 13)}, {"settlement": date(2026, 12, 16)},
    {"sovereign_market": "US"}, {"day_count": "ACT/360"}, {"compounding": "continuous"}, {"optionality": "call"},
])
def test_BenchmarkMismatch(change):
    """Reject unmatched dates, conventions and contingent cash flows."""

    other = replace(REFERENCE, basis=replace(BASIS, **change))
    assert SovereignPremiumBp(REFERENCE, (other,)) is None, "Mismatch silently changed the benchmark"


def test_UnsupportedYields():
    """Matching labels do not make unsupported structures or malformed yields comparable."""

    callable_point = replace(REFERENCE, basis=replace(BASIS, optionality="call"))
    assert SovereignPremiumBp(callable_point, (callable_point,)) is None, "Unpriced exercise option leaked"

    for value in (Decimal("NaN"), Decimal(-100), Decimal("Infinity"), 0.1):
        assert SovereignPremiumBp(replace(REFERENCE, yield_pct=value), (REFERENCE,)) is None, "Invalid yield"


def test_RegimeDependence():
    """A synthetic liquidity and spread pair need not preserve its ranks across regimes."""

    pairs = tuple(
        ("RUB fixed corporate", regime, width, premium)
        for regime, premiums in (("normal", (40, 60, 50, 30)), ("stress", (50, 70, 180, 400)))
        for width, premium in zip((10, 20, 30, 40), premiums)
    )
    pairs += (("RUB sovereign", "normal", 10, 0),) * 3
    result = RankDependence(pairs)
    assert result["RUB fixed corporate", "normal"] == (4, -0.4), "Wrong within-cohort ranks"
    assert result["RUB fixed corporate", "stress"] == (4, 1.0), "Stress dependence was pooled away"
    assert result["RUB sovereign", "normal"] == (3, None), "Constant data cannot identify dependence"
    assert RankDependence(pairs[:2])["RUB fixed corporate", "normal"] == (2, None), "Two points force a tie or ±1"

    with pytest.raises(ValueError, match="finite"):
        RankDependence((("corporate", "stress", 1, float("nan")),))


@pytest.mark.parametrize(("left", "right", "channel"), [
    ("modified_duration", "remaining_days", "horizon"),
    ("relative_spread", "yield_premium", "friction"),
    ("issuer_rating", "broker_risk", "credit"),
])
def test_ProxyRemovalAndCopies(left, right, channel):
    """A second encoding of a signal must not inflate its group's budget."""

    first = (left, channel, 90)
    second = (right, channel, 70)
    drawdown = ("drawdown", "returns", 20)
    sample = (first, second, drawdown)
    assert ProxyControl(sample) == 50, "Unequal proxy counts changed the group budget"
    assert ProxyControl((first, drawdown)) == 55, f"Removing {right} had no effect"
    assert ProxyControl((second, drawdown)) == 45, f"Removing {left} had no effect"
    assert ProxyControl((*sample, second)) == 50, "Repeated field changed the control"

    with pytest.raises(ValueError, match="Conflicting"):
        ProxyControl((*sample, (right, channel, 20)))


def test_InvalidControls():
    """Reject ambiguous overlap, empty samples and out-of-domain control values."""

    with pytest.raises(ValueError, match="at least one"):
        ProxyControl(())

    for row in (("drawdown", "horizon", 20), ("remaining_days", "horizon", 101), ("turnover", "activity", True)):
        with pytest.raises(ValueError, match="declared overlap"):
            ProxyControl((row,))
