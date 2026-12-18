"""Offline pricing regressions against the dated controls in #370, comment 7715586199."""

from dataclasses import fields, replace
from datetime import date, datetime, timedelta
from decimal import Context, Decimal, Inexact, localcontext

import pytest

from tksbrokerapi.bond_pricing import (
    BondCashFlow,
    BondCoupon,
    BondPricing,
    PriceBond,
    RepriceBond,
)
from tksbrokerapi.domain.money import Money, Quotation

_SETTLEMENT = date(2026, 12, 15)
_PAR = Money(1000, "RUB")
_ZERO = Money(0, "RUB")
_TOLERANCE = Decimal("1e-8")
# The published comparison uses four decimals in percentage points and RUB.
_MOEX_HALF_UNIT = Decimal("0.00005")
_FIRST = BondCoupon(date(2027, 4, 7), Money("29.92", "RUB"), 182)
_LAST = BondCoupon(date(2027, 10, 6), Money("29.92", "RUB"), 182)


def _Price(**changes) -> BondPricing:
    """Start from OFZ 26232 and vary one independent observation at a time."""

    inputs = {
        "settlement": _SETTLEMENT, "maturity": _LAST.payment_date, "nominal": _PAR,
        "quote": Quotation("94.277", "percent"), "accrued_interest": Money("11.34", "RUB"),
        "coupons": (_FIRST, _LAST), "fee": Money("2.83", "RUB"),
    }
    result = PriceBond(**(inputs | changes))

    for item in fields(result):
        if item.name != "reasons":
            missing = getattr(result, item.name) is None
            assert bool(result.Reason(item.name)) == missing, f"Inconsistent reason for {item.name}"
            assert result.Status(item.name) == ("unavailable" if missing else "available")

    return result


@pytest.mark.parametrize(("percent", "clean", "expected"), [
    (90, 900, "11.1111"), (100, 1000, "0.0000"), (110, 1100, "-9.0909"),
])
def test_OneYearZeroCoupon(percent, clean, expected):
    """Discount, par and premium all had a zero legacy coupon-only estimate."""

    result = _Price(
        maturity=_SETTLEMENT + timedelta(days=365), quote=Quotation(percent, "percent"),
        accrued_interest=_ZERO, coupons=(), zero_coupon=True, fee=_ZERO,
    )
    assert result.clean_price == result.dirty_price == result.acquisition_outlay == Money(clean, "RUB")
    assert result.discount_to_par_pct == 100 - percent
    assert result.coupon_rate_pct == result.current_coupon_yield_pct == result.annual_coupon_cash_yield_pct == 0
    assert result.days_to_next_coupon is None and result.Reason("next_coupon_date") == "zero_coupon"
    assert result.days_to_maturity == 365 and len(result.cash_flows) == 1
    assert result.cash_flows[0].kind == "principal" and result.cash_flows[0].amount == _PAR
    old_estimate = 100 * 365 * ((_ZERO.amount - _ZERO.amount) / clean) / result.days_to_maturity
    assert old_estimate == 0 and round(result.yield_to_maturity_pct, 4) == Decimal(expected)
    assert abs(result.repricing_error) <= _TOLERANCE

    if percent != 100:
        assert old_estimate != result.yield_to_maturity_pct, "The old expression ignored capital gain or loss"


@pytest.mark.parametrize("changes", [
    {"accrued_interest": Money(10, "RUB")},
    {"accrued_interest": Money("-0.000000001", "RUB")},
    {"annual_coupon_cash": Money(10, "RUB")},
    {"coupon_rate_pct": Decimal(5)},
    {"coupons": (_FIRST, _LAST)},
])
def test_ContradictoryZeroCouponEvidence(changes):
    """Test each incompatible coupon observation independently of the entry fee."""

    inputs = {"coupons": (), "zero_coupon": True, "accrued_interest": _ZERO, "annual_coupon_cash": _ZERO}

    with pytest.raises(ValueError, match="zero-coupon"):
        _Price(**(inputs | changes))


def test_OneYearRepricingPreservesDistanceFromNegativeYieldBoundary() -> None:
    """Retain the positive discount base when the decimal yield is close to -1."""

    flows = (BondCashFlow(_SETTLEMENT + timedelta(days=365), _PAR, "principal"),)

    with localcontext(Context(prec=140)):
        base = Decimal("1.49e-60")
        rate = (base - 1) * 100
        price = RepriceBond(settlement=_SETTLEMENT, cash_flows=flows, yield_pct=rate)
        assert abs(price.amount * base - _PAR.amount) < Decimal("1e-52"), "Discounting lost significant digits"


def test_ZeroCouponFeeIsSeparateFromAccrual():
    """Only outlay changes with a valid fee. Missing accrual cannot be inferred from the terms."""

    inputs = {
        "maturity": _SETTLEMENT + timedelta(days=365), "quote": Quotation(90, "percent"),
        "zero_coupon": True, "coupons": (), "annual_coupon_cash": _ZERO,
    }
    result = _Price(**inputs, accrued_interest=_ZERO, fee=Money(10, "RUB"))
    assert result.dirty_price == Money(900, "RUB") and result.acquisition_outlay == Money(910, "RUB")
    assert round(result.yield_to_maturity_pct, 4) == Decimal("11.1111"), "Fee entered gross yield"
    missing = _Price(**inputs, accrued_interest=None)
    assert missing.Reason("yield_to_maturity_pct") == "missing_accrual", "Missing accrual implied zero"
    invalid = _Price(**inputs, accrued_interest=_ZERO, fee=Money(-1, "RUB"))
    assert invalid.Reason("acquisition_outlay") == "invalid_fee", "Negative fee entered the acquisition cost"

    with pytest.raises(ValueError, match="same currency"):
        _Price(**inputs, accrued_interest=_ZERO, fee=Money(1, "USD"))


# MOEX ISS captures for SU26207RMFS9 and SU26232RMFS7, checked 2026-12-18 08:58:46–47 UTC.
# Results and both raw requests per issue: https://github.com/Fuzzy-Technologies/TKSBrokerAPI/issues/383#issuecomment-7835695710
# Methodology: https://www.moex.com/ru/documents/6908 (effective 2026-06-22).
# Both tradedate and settledate are 2026-12-15 (T0). Target maturity and gross effective yield.
# Forward: displayed clean par %, clean RUB, effective yield %. Reverse: displayed clean par %,
# clean RUB, dirty RUB, change in clean RUB from re-entering the displayed yield. All cash is per bond.
@pytest.mark.parametrize(("coupon_dates", "cash", "rate", "quote", "accrual", "later", "fee", "dirty", "outlay",
                          "first_days", "last_days", "gross", "shifted", "unrounded", "moex_forward", "moex_reverse"), [
    pytest.param(
        (date(2027, 2, 3),), "40.64", "8.15", "99.220", "29.48", "29.70", "2.98",
        "1021.68", "1024.66", 50, 50, "14.3655045950", "14.4954456101", "14.3694557388",
        ("99.22", "992.2", "14.3655"), ("99.22", "992.2", "1021.68", "0"),
        id="OFZ-26207-RU000A0JS3W6",
    ),
    pytest.param(
        (_FIRST.payment_date, _LAST.payment_date), "29.92", "6.00", "94.277", "11.34", "11.51", "2.83",
        "954.11", "956.94", 113, 295, "14.1580453087", "14.1847103559", "14.1575480325",
        ("94.277", "942.77", "14.158"), ("94.277", "942.7703", "954.1103", "0.0003"),
        id="OFZ-26232-RU000A1014N4",
    ),
])
def test_DatedOfzSchedules(
    coupon_dates, cash, rate, quote, accrual, later, fee,
    dirty, outlay, first_days, last_days, gross, shifted, unrounded, moex_forward, moex_reverse,
):
    """Reproduce dated controls, accrual variants and both published MOEX round trips offline."""

    coupon = Money(cash, "RUB")
    maturity = coupon_dates[-1]
    coupons = tuple(BondCoupon(day, coupon, 182) for day in reversed(coupon_dates))
    inputs = {
        "maturity": maturity, "coupons": coupons, "coupon_rate_pct": Decimal(rate),
        "quote": Quotation(quote, "percent"), "fee": Money(fee, "RUB"),
        "annual_coupon_cash": Money(Decimal(cash) * 2, "RUB"),
    }
    result = _Price(**inputs, accrued_interest=Money(accrual, "RUB"))
    assert result.coupon_rate_pct == Decimal(rate)
    assert result.dirty_price == Money(dirty, "RUB") and result.acquisition_outlay == Money(outlay, "RUB")
    assert result.days_to_next_coupon == first_days and result.days_to_maturity == last_days
    assert result.next_coupon_date == coupon_dates[0] and result.next_coupon_amount == coupon
    assert result.next_coupon_period_days == 182
    assert result.cash_flows == (
        *(BondCashFlow(day, coupon, "coupon") for day in coupon_dates),
        BondCashFlow(maturity, _PAR, "principal"),
    )
    assert abs(result.yield_to_maturity_pct - Decimal(gross)) <= _TOLERANCE
    assert abs(result.repricing_error) <= _TOLERANCE
    current = 100 * coupon.amount / result.clean_price.amount
    assert abs(result.current_coupon_yield_pct - current) <= _TOLERANCE
    assert abs(result.annual_coupon_cash_yield_pct - (current * 2)) <= _TOLERANCE
    assert result.current_coupon_yield_pct != result.coupon_rate_pct
    price = RepriceBond(settlement=_SETTLEMENT, cash_flows=result.cash_flows, yield_pct=Decimal(gross))
    assert abs(price.amount - Decimal(dirty)) <= _TOLERANCE and price.currency == "RUB"

    forward_clean_pct, forward_clean_rub, moex_yield_pct = map(Decimal, moex_forward)
    reverse_clean_pct, reverse_clean_rub, reverse_dirty_rub, clean_shift_rub = map(Decimal, moex_reverse)
    assert result.settlement == _SETTLEMENT and result.day_basis == 365, "MOEX settlement basis drifted"
    assert Decimal(quote) == forward_clean_pct and result.clean_price == Money(forward_clean_rub, "RUB")
    assert abs(result.yield_to_maturity_pct - moex_yield_pct) <= _MOEX_HALF_UNIT, "MOEX forward yield differs"

    repriced_dirty = RepriceBond(settlement=_SETTLEMENT, cash_flows=result.cash_flows, yield_pct=moex_yield_pct)
    repriced_clean_rub = repriced_dirty.amount - Decimal(accrual)
    repriced_clean_pct = 100 * repriced_clean_rub / _PAR.amount
    assert repriced_dirty.currency == "RUB" and abs(repriced_dirty.amount - reverse_dirty_rub) <= _MOEX_HALF_UNIT
    assert abs(repriced_clean_rub - reverse_clean_rub) <= _MOEX_HALF_UNIT, "MOEX reverse cash differs"
    assert abs(repriced_clean_pct - reverse_clean_pct) <= _MOEX_HALF_UNIT, "MOEX reverse quote differs"
    assert abs(repriced_clean_rub - forward_clean_rub - clean_shift_rub) <= _MOEX_HALF_UNIT, (
        "Re-entering the displayed yield changed clean cash by an unexpected amount"
    )

    round_trip_inputs = inputs | {"quote": Quotation(reverse_clean_pct, "percent"), "fee": _ZERO}
    round_trip = _Price(accrued_interest=Money(accrual, "RUB"), **round_trip_inputs)
    assert abs(round_trip.yield_to_maturity_pct - moex_yield_pct) <= _MOEX_HALF_UNIT, "MOEX round trip differs"

    tomorrow = _Price(settlement=date(2026, 12, 16), accrued_interest=Money(later, "RUB"), **inputs)
    assert tomorrow.days_to_next_coupon == first_days - 1 and tomorrow.days_to_maturity == last_days - 1
    assert abs(tomorrow.yield_to_maturity_pct - Decimal(shifted)) <= _TOLERANCE

    with localcontext(Context(prec=58)):
        precise = coupon.amount * (182 - first_days) / 182
        alternative = _Price(accrued_interest=Money(precise, "RUB"), **inputs)
        assert abs(alternative.yield_to_maturity_pct - Decimal(unrounded)) <= _TOLERANCE
        assert alternative.yield_to_maturity_pct != result.yield_to_maturity_pct


def test_PriceBasisAndInputIndependence():
    """Annual basis, contract rate and entry fees have separate meanings."""

    with localcontext() as caller:
        caller.prec = 3
        caller.traps[Inexact] = True
        result = _Price()
        assert caller.prec == 3 and caller.traps[Inexact], "pricing must not mutate the caller's context"

    assert result.clean_price == Money("942.77", "RUB") and result.discount_to_par_pct == Decimal("5.723")
    assert result.coupon_rate_pct is None and result.annual_coupon_cash_yield_pct is None
    assert result.yield_to_maturity_pct == _Price(fee=_ZERO).yield_to_maturity_pct
    assert _Price(fee=None).acquisition_outlay is None
    assert _Price(fee=Money(-1, "RUB")).Reason("acquisition_outlay") == "invalid_fee"
    shorter_basis = _Price(day_basis=360)
    assert abs(shorter_basis.yield_to_maturity_pct - 100 * ((1 + result.yield_to_maturity_pct / 100) ** (
        Decimal(360) / 365
    ) - 1)) <= _TOLERANCE
    assert shorter_basis.days_to_maturity == result.days_to_maturity
    assert shorter_basis.day_basis == 360 and result.day_basis == 365 and result.settlement == _SETTLEMENT
    assert shorter_basis.current_coupon_yield_pct == result.current_coupon_yield_pct

    with pytest.raises(KeyError):
        result.Status("currentYield")


@pytest.mark.parametrize(("settlement", "first_coupon", "terms", "accrual"), [
    pytest.param(date(2028, 2, 28), 0, (1, 121, 271), "3.27", id="before-leap-day-coupon"),
    pytest.param(date(2028, 2, 29), 1, (120, 270), "0", id="on-leap-day-coupon"),
    pytest.param(date(2028, 11, 24), 2, (1,), "28", id="before-redemption"),
])
def test_IrregularCouponYieldAtCalendarBoundaries(
    settlement: date, first_coupon: int, terms: tuple[int, ...], accrual: str,
) -> None:
    """Recover a known annual yield from unequal payments and actual calendar days."""

    coupons = (
        BondCoupon(date(2028, 2, 29), Money("7.25", "RUB"), 90),
        BondCoupon(date(2028, 6, 28), Money("19.75", "RUB"), 120),
        BondCoupon(date(2028, 11, 25), Money("28.125", "RUB"), 150),
    )[first_coupon:]
    maturity = date(2028, 11, 25)
    accrued = Money(accrual, "RUB")
    rate = Decimal(16)

    with localcontext(Context(prec=50)):
        factor = 1 + rate / 100
        dirty = sum(
            coupon.amount.amount / factor ** (Decimal(days) / 360)
            for coupon, days in zip(coupons, terms, strict=True)
        )
        dirty += Decimal(1000) / factor ** (Decimal(terms[-1]) / 360)
        clean_percent = (dirty - accrued.amount) / 10

    result = _Price(
        settlement=settlement, maturity=maturity, coupons=coupons[::-1],
        quote=Quotation(clean_percent, "percent"), accrued_interest=accrued, day_basis=360,
    )
    assert result.days_to_next_coupon == terms[0] and result.days_to_maturity == terms[-1], "Calendar days shifted"
    assert result.next_coupon_date == coupons[0].payment_date, "The next eligible payment changed"
    assert result.cash_flows == (
        *(BondCashFlow(coupon.payment_date, coupon.amount, "coupon") for coupon in coupons),
        BondCashFlow(maturity, _PAR, "principal"),
    ), "An irregular coupon or the redemption principal changed"
    assert result.yield_to_maturity_pct is not None, result.Reason("yield_to_maturity_pct")
    assert abs(result.yield_to_maturity_pct - rate) <= _TOLERANCE, "Yield disagrees with the independent dirty price"


@pytest.mark.parametrize(("changes", "reason"), [
    ({"maturity": None}, "unknown_maturity"),
    ({"maturity": _SETTLEMENT}, "matured"),
    ({"maturity": _SETTLEMENT - timedelta(days=1)}, "matured"),
    ({"perpetual": True}, "perpetual"),
    ({"amortizing": True}, "amortizing"),
    ({"unresolved_option": True}, "unresolved_option"),
    ({"uncertain_flows": True}, "uncertain_flows"),
    ({"coupons": ()}, "unknown_schedule"),
    ({"coupons": None}, "unknown_schedule"),
    ({"coupons": (_FIRST,)}, "incomplete_schedule"),
    ({"coupons": (_LAST,)}, "missing_next_coupon"),
    ({"coupons": (_FIRST, _FIRST, _LAST)}, "duplicate_coupon"),
    ({"coupons": (_FIRST, replace(_LAST, period_days=181))}, "incomplete_schedule"),
    ({"coupons": (replace(_FIRST, payment_date=_SETTLEMENT), _LAST)}, "invalid_coupon"),
    ({"coupons": (replace(_FIRST, amount=_ZERO), _LAST)}, "invalid_coupon"),
    ({"coupons": (replace(_FIRST, period_days=0), _LAST)}, "invalid_coupon"),
    ({"nominal": None}, "missing_principal"),
    ({"nominal": _ZERO}, "invalid_principal"),
    ({"quote": None}, "missing_quote"),
    ({"quote": Quotation(0, "percent")}, "invalid_quote"),
    ({"quote": Quotation(-1, "percent")}, "invalid_quote"),
    ({"accrued_interest": None}, "missing_accrual"),
    ({"accrued_interest": Money(-1, "RUB")}, "invalid_accrual"),
    ({"quote": Quotation("1e-100", "percent"), "accrued_interest": _ZERO, "fee": None,
      "coupons": (), "zero_coupon": True, "maturity": _SETTLEMENT + timedelta(days=1)}, "invalid_yield_root"),
    # At 138% one day before redemption a near -100% rate fails the repricing tolerance.
    ({"quote": Quotation("138", "percent"), "accrued_interest": _ZERO, "coupons": (),
      "zero_coupon": True, "maturity": _SETTLEMENT + timedelta(days=1)}, "invalid_yield_root"),
    ({"quote": Quotation("200", "percent"), "accrued_interest": _ZERO, "coupons": (),
      "zero_coupon": True, "maturity": _SETTLEMENT + timedelta(days=1)}, "invalid_yield_root"),
])
def test_UnavailableYieldIsNeverZero(changes, reason):
    """Incomplete data and unrepresentable roots have explicit per-metric reasons."""

    result = _Price(**changes)
    assert result.yield_to_maturity_pct is None and result.repricing_error is None
    assert result.Reason("yield_to_maturity_pct") == reason


@pytest.mark.parametrize(("offset", "days"), [(1, 1), (0, 0), (-1, None)])
def test_MaturityDistanceAndYieldHorizon(offset: int, days: int | None) -> None:
    """A documented zero-coupon bond needs a positive horizon even with a known principal."""

    maturity = _SETTLEMENT + timedelta(days=offset)
    result = _Price(
        maturity=maturity, quote=Quotation(100, "percent"), accrued_interest=_ZERO, coupons=(), zero_coupon=True,
    )
    assert result.days_to_maturity == days, "Calendar distance lost its zero or extended past maturity"
    assert result.Reason("days_to_maturity") == ("matured" if days is None else None), "Wrong calendar status"

    if offset > 0:
        assert result.yield_to_maturity_pct == 0, "A genuine par yield became unavailable"
        assert result.cash_flows == (BondCashFlow(maturity, _PAR, "principal"),), "Future principal was lost"

    else:
        assert result.cash_flows is None, "A same-day or past principal was inferred as a future receipt"
        assert result.yield_to_maturity_pct is None, "A nonpositive horizon supplied an annualized yield"
        assert result.Reason("yield_to_maturity_pct") == "matured", "The unavailable yield lost its reason"


def test_FutureUnknownDoesNotEraseKnownCoupon():
    """Report the next payment without treating it as redemption or annual income."""

    result = _Price(coupons=(_FIRST,), uncertain_flows=True, maturity=None)
    assert result.next_coupon_amount == _FIRST.amount and result.days_to_next_coupon == 113
    assert result.current_coupon_yield_pct > 0 and result.annual_coupon_cash_yield_pct is None
    assert result.yield_to_maturity_pct is None and result.days_to_maturity is None
    assert _Price(quote=None).cash_flows == _Price().cash_flows
    assert _Price(accrued_interest=None).current_coupon_yield_pct == result.current_coupon_yield_pct


@pytest.mark.parametrize("changes", [
    {"quote": Quotation("94.277", "RUB")}, {"accrued_interest": Money(1, "EUR")},
    {"coupons": (replace(_FIRST, amount=Money(1, "EUR")),)}, {"fee": Money(1, "USD")},
    {"day_basis": 0}, {"day_basis": True}, {"uncertain_flows": 0},
    {"settlement": datetime(2026, 12, 15, 23, 59)}, {"maturity": datetime(2027, 10, 6, 11)},
    {"coupons": ("unknown",)}, {"fee": 0.1},
    {"annual_coupon_cash": Money(-5, "RUB")}, {"coupon_rate_pct": Decimal("NaN")},
])
def test_IncompatibleInputsFailClosed(changes):
    """Do not convert money to percentage points or mix calendars or currencies."""

    with pytest.raises((ValueError, TypeError)):
        _Price(**changes)


def test_RepriceRejectsAmbiguousLegs():
    """Reject duplicate principal or coupons and invalid annual factors before discounting."""

    flows = _Price().cash_flows

    for rate in (Decimal(-100), Decimal(-101), Decimal("Infinity")):
        with pytest.raises(ValueError):
            RepriceBond(settlement=_SETTLEMENT, cash_flows=flows, yield_pct=rate)

    for invalid in ((), (*flows, flows[-1]), (*flows, flows[0]), (replace(flows[0], amount=_ZERO),)):
        with pytest.raises(ValueError):
            RepriceBond(settlement=_SETTLEMENT, cash_flows=invalid, yield_pct=Decimal(0))


def test_FractionalAccrualRetainsInputPrecision():
    """The solver's internal precision cannot truncate cash or fee inputs."""

    with localcontext(Context(prec=95)):
        precise = Decimal("29.92") * 69 / 182

    with localcontext(Context(prec=105)):
        expected = Decimal("942.77") + precise
        result = _Price(accrued_interest=Money(precise, "RUB"))
        assert result.dirty_price.amount == expected
        assert result.acquisition_outlay.amount == expected + Decimal("2.83")

    with pytest.raises(ValueError, match="cash scales"):
        _Price(fee=Money("1e-999999", "RUB"))


def test_ExactPrincipalAccrualAndCharge():
    """A fractional clean price, accrued coupon and fee stay exact through outlay."""

    result = _Price(
        nominal=Money(1, "RUB"), quote=Quotation("12.3", "percent"),
        accrued_interest=Money("0.234", "RUB"), fee=Money("0.345", "RUB"),
    )
    assert result.clean_price == Money("0.123", "RUB") and result.dirty_price == Money("0.357", "RUB")
    assert result.acquisition_outlay == Money("0.702", "RUB")


def test_UndiscountedPaymentsKeepEveryDigit():
    """Repricing at zero must preserve even the digits beyond the numerical yield solver's precision."""

    amounts = ("0.123", "0.234", "0.345", "0.004", "1e-70")
    flows = tuple(
        BondCashFlow(_SETTLEMENT + timedelta(days=index), Money(value, "RUB"), "coupon")
        for index, value in enumerate(amounts, 1)
    )
    expected = Money("0.706" + "0" * 66 + "1", "RUB")

    for order in (flows, flows[::-1]):
        assert RepriceBond(settlement=_SETTLEMENT, cash_flows=order, yield_pct=Decimal(0)) == expected
