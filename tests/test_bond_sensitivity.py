"""Verify fixed-path sensitivities against #370 and independent symmetric repricing."""

from datetime import date, datetime, timedelta
from decimal import Context, Decimal, Inexact, localcontext
from typing import Any, Literal, NamedTuple, cast

import pytest

from tksbrokerapi.bond_sensitivity import (
    BondSensitivity,
    CalculateBondSensitivity,
    RateVariable,
)
from tksbrokerapi.domain.money import Money


class _Payment(NamedTuple):
    """Expose the three shared read-only fields without a provider dependency."""

    payment_date: date
    amount: Money
    kind: Literal["coupon", "principal"]


class _ForgedString(str):
    """Pretend to equal canonical evidence while retaining different text."""

    def __eq__(self, other: object) -> bool:
        return True

    def __ne__(self, other: object) -> bool:
        return False

    __hash__ = str.__hash__


_START = date(2026, 12, 15)
_END = _START + timedelta(days=365)
_PAR = _Payment(_END, Money(1000, "RUB"), "principal")
_COUPON = _Payment(_START + timedelta(days=113), Money("29.92", "RUB"), "coupon")
_FIRST = _Payment(_START + timedelta(days=50), Money("40.64", "RUB"), "coupon")
_LAST = _COUPON._replace(payment_date=_START + timedelta(days=295))


def _Measure(**overrides: Any) -> BondSensitivity:
    """Vary a single named path without changing its inputs."""

    terms: dict[str, Any] = {
        "settlement": _START, "horizon": _END, "cash_flows": (_PAR,), "yield_pct": Decimal(0),
        "rate_variable": "annual_effective", "frequency": 1, "scenario": "fixed",
        "source": "fixture/v1", "coverage": "scheduled",
    }

    return CalculateBondSensitivity(**(terms | overrides))


@pytest.mark.parametrize(("flows", "rate", "dirty", "duration", "convexity"), [
    ((_FIRST,), "14.3655045950", "1021.68", "0.1369863014", "0.1190809447"),
    ((_COUPON, _LAST), "14.1580453087", "954.11", "0.7932106440", "1.0970270985"),
])
def test_GrossOfzControls(
    flows: tuple[_Payment, ...], rate: str, dirty: str, duration: str, convexity: str,
) -> None:
    """Reproduce the two fixed ACT/365 schedules in #370, comment 7715586199."""

    maturity = flows[-1].payment_date
    path = (*flows, _PAR._replace(payment_date=maturity))
    result = _Measure(cash_flows=path, horizon=maturity, yield_pct=Decimal(rate))
    assert result.status == "available" and result.reason is None, "A fixed path was suppressed"
    assert result.dirty_present_value and result.dirty_present_value.currency == "RUB", "Lost denomination"
    assert abs(result.dirty_present_value.amount - Decimal(dirty)) < Decimal("1e-8"), "Dirty PV changed"
    assert result.macaulay_duration_years and result.convexity_years_squared, "Risk measures missing"
    assert round(result.macaulay_duration_years, 10) == Decimal(duration), "Duration differs from #370"
    assert round(result.convexity_years_squared, 10) == Decimal(convexity), "Convexity differs from #370"
    assert result == _Measure(cash_flows=path[::-1], horizon=maturity, yield_pct=Decimal(rate)), "Order matters"


def test_EquivalentYieldsHaveDifferentDerivatives() -> None:
    """A 5% semiannual period implies 10.25% annual effective and 10% nominal."""

    nominal = _Measure(yield_pct=Decimal(10), rate_variable="nominal", frequency=2)
    effective = _Measure(yield_pct=Decimal("10.25"))
    assert nominal.dirty_present_value == effective.dirty_present_value, "Equivalent rates changed value"
    assert nominal.macaulay_duration_years == effective.macaulay_duration_years == 1, "Wrong zero-coupon term"
    assert nominal.modified_duration_years and effective.modified_duration_years, "Missing first derivative"
    assert nominal.convexity_years_squared and effective.convexity_years_squared, "Missing second derivative"
    assert nominal.modified_duration_years * Decimal("1.05") == 1, "Wrong nominal scale"
    assert effective.modified_duration_years * Decimal("1.1025") == 1, "Wrong effective scale"
    assert nominal.convexity_years_squared * Decimal("1.05")**2 == Decimal("1.5"), "Wrong nominal convexity"
    assert effective.convexity_years_squared * Decimal("1.1025")**2 == 2, "Wrong effective convexity"


@pytest.mark.parametrize("variable,frequency", [("annual_effective", 1), ("nominal", 2)])
def test_DiscountBaseNearNegativeRateBoundary(variable: RateVariable, frequency: int) -> None:
    """Preserve the exact positive distance to the rate boundary before division."""

    with localcontext(Context(prec=150)):
        distance = Decimal("1.49e-60")
        rate = (distance - 1) * (100 * frequency)
        expected = Decimal(1000) / distance**frequency
        result = _Measure(yield_pct=rate, rate_variable=variable, frequency=frequency)
        assert result.dirty_present_value and result.modified_duration_years and result.convexity_years_squared
        assert abs(result.dirty_present_value.amount / expected - 1) < Decimal("1e-55"), "Lost discount digits"
        assert abs(result.modified_duration_years * distance - 1) < Decimal("1e-55"), "Duration lost precision"
        expected_curvature = 1 + Decimal(1) / frequency
        assert abs(result.convexity_years_squared * distance**2 - expected_curvature) < Decimal("1e-55")


def test_FineNominalPeriodsPreserveTheAnnualRate() -> None:
    """A fine compounding grid must approach the continuous discount at the same rate."""

    result = _Measure(yield_pct=Decimal(15), rate_variable="nominal", frequency=10**58)

    with localcontext(Context(prec=80)):
        expected = Decimal(1000) * Decimal("-0.15").exp()
        assert result.dirty_present_value, "Lost a finite discount factor"
        assert abs(result.dirty_present_value.amount - expected) < Decimal("1e-52"), "Rounded each period"


@pytest.mark.parametrize(("variable", "frequency", "rate"), [
    ("annual_effective", 1, "0.053"), ("nominal", 2, "0.053"), ("nominal", 4, "-0.013"),
])
@pytest.mark.parametrize("step_bp", ["1", "0.1"])
def test_RepriceFrozenPath(variable: RateVariable, frequency: int, rate: str, step_bp: str) -> None:
    """Independently discount frozen reset, amortization and dated index cash with log and exp."""

    reset = _COUPON._replace(amount=Money("31.25", "RUB"))
    amortization = _Payment(reset.payment_date, Money(300, "RUB"), "principal")
    indexed = _PAR._replace(amount=Money("721", "RUB"))
    path = (reset, amortization, indexed)
    result = _Measure(
        cash_flows=path, yield_pct=Decimal(rate) * 100, rate_variable=variable, frequency=frequency,
        coverage="assumed", scenario="fixed reset and 1.03 index at redemption", day_basis=360,
    )
    assert result.coverage == "assumed" and result.source == "fixture/v1", "Assumptions were lost"
    assert result.dirty_present_value and result.modified_duration_years, "Missing price or derivative"
    assert result.convexity_years_squared, "Missing convexity"

    def Price(decimal_rate: Decimal) -> Decimal:
        """Use an independently assembled cash table and a daily log discount factor."""

        daily = -frequency * (1 + decimal_rate / frequency).ln() / 360

        return Decimal("331.25") * (113 * daily).exp() + 721 * (365 * daily).exp()

    with localcontext(Context(prec=50)):
        y = Decimal(rate)
        step = Decimal(step_bp) / 10000
        low, center, high = Price(y - step), Price(y), Price(y + step)
        slope = (low - high) / (2 * step * center)
        curvature = (low + high - 2 * center) / (step**2 * center)
        assert abs(center - result.dirty_present_value.amount) < Decimal("1e-40"), "Wrong ACT/360 value"
        assert abs(slope - result.modified_duration_years) < 3 * step**2, "Wrong derivative or shock units"
        assert abs(curvature - result.convexity_years_squared) < 5 * step**2, "Wrong second derivative"


def test_SettlementAcrossCoupon() -> None:
    """Resolve the later entitlement before passing the remaining payment to the same kernel."""

    before = _Measure(cash_flows=(_COUPON, _PAR))
    after = _Measure(settlement=_COUPON.payment_date)
    assert before.dirty_present_value == Money("1029.92", "RUB"), "Future coupon missing"
    assert after.dirty_present_value == Money(1000, "RUB"), "Old coupon carried forward"
    assert after.macaulay_duration_years and round(after.macaulay_duration_years * 365) == 252, "Wrong days"

    with pytest.raises(ValueError, match="window"):
        _Measure(settlement=_COUPON.payment_date, cash_flows=(_COUPON, _PAR))


def test_IsolatedPrecisionAndZeroCoupon() -> None:
    """A known zero leg changes no cash. Ambient rounding cannot affect discounting."""

    expected = _Measure(yield_pct=Decimal("9.987654"))
    zero = _COUPON._replace(amount=Money(0, "RUB"))

    with localcontext() as context:
        context.prec = 3
        context.traps[Inexact] = True
        actual = _Measure(cash_flows=(zero, _PAR), yield_pct=Decimal("9.987654"))
        assert actual == expected, "A zero payment or ambient precision altered the result"


@pytest.mark.parametrize(("overrides", "reason"), [
    ({"coverage": "incomplete"}, "incomplete"),
    ({"coverage": "matured"}, "matured"),
    ({"horizon": None}, "missing_horizon"),
    ({"horizon": _START}, "matured"),
    ({"cash_flows": None}, "missing_cash_flows"),
    ({"cash_flows": ()}, "missing_cash_flows"),
    ({"cash_flows": (_COUPON,)}, "missing_redemption"),
    ({"yield_pct": None}, "missing_yield"),
    ({"yield_pct": Decimal("1e-90")}, "numeric_range"),
    ({"yield_pct": Decimal("1e9999999")}, "numeric_range"),
])
def test_WithholdUnsupportedPaths(overrides: dict[str, Any], reason: str) -> None:
    """A partial schedule must not turn into a smaller positive valuation."""

    result = _Measure(**overrides)
    assert result.status == "unavailable" and result.reason == reason, "Wrong unavailable reason"
    assert result.dirty_present_value is None and result.macaulay_duration_years is None, "Partial value leaked"
    assert result.modified_duration_years is result.convexity_years_squared is None, "Partial measures leaked"


@pytest.mark.parametrize("overrides", [
    {"settlement": datetime(2026, 12, 15)}, {"horizon": "2027-12-15"}, {"day_basis": False}, {"day_basis": 0},
    {"frequency": True}, {"frequency": 0}, {"frequency": 2}, {"rate_variable": "continuous"},
    {"yield_pct": 0.1}, {"yield_pct": Decimal("NaN")}, {"yield_pct": Decimal(-100)},
    {"rate_variable": "nominal", "frequency": 2, "yield_pct": Decimal(-200)},
    {"coverage": "partial"}, {"source": ""}, {"scenario": " "}, {"cash_flows": [_PAR]},
    {"cash_flows": (object(),)}, {"cash_flows": (_PAR, _PAR)},
    {"cash_flows": (_PAR._replace(amount=Money(0, "RUB")),)},
    {"cash_flows": (_COUPON._replace(amount=Money(-1, "RUB")), _PAR)},
    {"cash_flows": (_COUPON._replace(amount=Money(5, "USD")), _PAR)},
    {"cash_flows": (_COUPON._replace(kind=cast(Any, "fee")), _PAR)},
    {"cash_flows": (_PAR._replace(payment_date=_END + timedelta(days=1)),)},
])
def test_RejectContradictoryInputs(overrides: dict[str, Any]) -> None:
    """Refuse invalid day counts, rates, signs and duplicate or incompatible legs."""

    with pytest.raises((TypeError, ValueError)):
        _Measure(**overrides)


def test_RejectForgedPaymentAndLabelEvidence() -> None:
    """Do not let frozen-shell mutation or string equality change a financial path."""

    amount = Money(1000, "RUB")
    object.__setattr__(amount, "currency", _ForgedString("USD"))

    for overrides in (
        {"cash_flows": (_PAR._replace(amount=amount),)},
        {"cash_flows": (_PAR._replace(kind=cast(Any, _ForgedString("principal"))),)},
        {"scenario": " fixed"},
        {"source": "fixture/v1 "},
        {"coverage": cast(Any, _ForgedString("scheduled"))},
        {"rate_variable": cast(Any, _ForgedString("annual_effective"))},
    ):
        with pytest.raises((TypeError, ValueError)):
            _Measure(**overrides)

    forged_amount = Money(1000, "RUB")
    object.__setattr__(forged_amount, "amount", 1000)

    with pytest.raises(ValueError, match="exact finite money"):
        _Measure(cash_flows=(_PAR._replace(amount=forged_amount),))
