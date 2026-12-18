"""Verify exact domain values and the T-Invest monetary wire boundary."""

import json
from decimal import Decimal, Inexact, localcontext

import pytest

from tksbrokerapi.connectors.tinvest.quotations import (
    DecodeMoney,
    DecodeQuotation,
    EncodeMoney,
    EncodeOrderPrice,
    EncodeQuotation,
)
from tksbrokerapi.domain.money import (
    CleanBondValue,
    FxRate,
    Money,
    OrderCharges,
    Quotation,
    TickRounding,
)


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("2.5e-14", "0.000000000000025"),
        ("-1.000000000000001", "-1.000000000000001"),
        (Decimal("1.2300"), "1.2300"),
        (987654321098765432109876543210, "987654321098765432109876543210"),
    ],
)
def test_ExactDomainValues(value, expected):
    """Preserve finite values and decimal scale before a provider is involved."""

    money = Money(value, "rub")
    quote = Quotation(value, "points")
    expected_decimal = Decimal(expected).as_tuple()

    assert money.amount.as_tuple() == expected_decimal, "Money lost decimal precision or scale"
    assert money.currency == "RUB", "Money did not canonicalize the currency code"
    assert quote.value.as_tuple() == expected_decimal, "Quotation lost decimal precision or scale"
    assert quote.unit == "points", "Quotation did not preserve its denomination"


@pytest.mark.parametrize(
    ("value", "error"),
    [(0.01, TypeError), (True, TypeError), (None, TypeError), ("one", ValueError),
     ("NaN", ValueError), (Decimal("sNaN"), ValueError), ("-Infinity", ValueError)],
)
def test_RejectInexactOrInvalidInput(value, error):
    """Reject binary floats, booleans, invalid decimals, and nonfinite values."""

    with pytest.raises(error):
        Money(value, "RUB")

    with pytest.raises(error):
        Quotation(value, "RUB")

    with pytest.raises(error):
        FxRate("USD", "RUB", value)


@pytest.mark.parametrize("currency", ["", "US", "rub ", "ßAA", "123"])
def test_RejectInvalidCurrencyCodes(currency):
    """Require a three-letter currency code for monetary arithmetic."""

    with pytest.raises(ValueError, match="currency"):
        Money("1.25", currency)


@pytest.mark.parametrize(
    ("value", "wire"),
    [
        ("0", {"units": "0", "nano": 0}),
        ("1e-9", {"units": "0", "nano": 1}),
        ("-1e-9", {"units": "0", "nano": -1}),
        ("-200.20", {"units": "-200", "nano": -200_000_000}),
        ("1.000000001000", {"units": "1", "nano": 1}),
        ("9007199254740993.000000001", {"units": "9007199254740993", "nano": 1}),
        ("9223372036854775807.999999999", {"units": "9223372036854775807", "nano": 999_999_999}),
        ("-9223372036854775808.999999999", {"units": "-9223372036854775808", "nano": -999_999_999}),
    ],
)
def test_QuotationRoundTrip(value, wire):
    """Keep both signed wire components exact, even beyond float precision."""

    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        original = Quotation(value, "RUB")
        encoded = EncodeQuotation(original)
        decoded = DecodeQuotation(json.loads(json.dumps(encoded)), unit="RUB")

    assert encoded == wire, "Quotation wire components differ from the expected signed parts"
    assert decoded == original, "Quotation did not survive an exact REST JSON round trip"


@pytest.mark.parametrize(
    ("wire", "expected"),
    [
        ({"units": "-0", "nano": -10_000_000}, "-0.01"),
        ({"units": -3, "nano": -100}, "-3.000000100"),
    ],
)
def test_DecodeDocumentedSignedQuotations(wire, expected):
    """Recognize signed zero and integer-valued units on input."""

    assert DecodeQuotation(wire, unit="points").value == Decimal(expected), "Quotation lost its signed fraction"


def test_MoneyWireCurrency():
    """Canonicalize the currency internally and emit the existing REST spelling."""

    money = DecodeMoney({"currency": "cny", "units": "-0", "nano": -10_000_000})

    assert money == Money("-0.01", "CNY"), "MoneyValue lost its currency or sub-unit amount"
    assert EncodeMoney(money) == {
        "currency": "cny", "units": "0", "nano": -10_000_000,
    }, "MoneyValue did not preserve the provider's currency and signed fraction"

    with pytest.raises(TypeError, match="currency"):
        DecodeMoney({"units": "1", "nano": 0})


@pytest.mark.parametrize(
    ("units", "nano", "message"),
    [
        (None, 0, "units"), ("0", None, "nano"), (True, 0, "units"),
        ("0", False, "nano"), ("1e0", 0, "units"), (1.0, 0, "units"),
        ("0", "1", "nano"), ("9223372036854775808", 0, "units"),
        ("-9223372036854775809", 0, "units"), ("0", -1_000_000_000, "nano"),
        ("0", 1_000_000_000, "nano"), ("-1", 1, "signs"), ("1", -1, "signs"),
    ],
)
def test_RejectMalformedWireFields(units, nano, message):
    """Fail on malformed, out-of-range, or contradictory wire components."""

    with pytest.raises(ValueError, match=message):
        DecodeQuotation({"units": units, "nano": nano}, unit="RUB")


def test_RejectMissingWireAmount():
    """Keep a missing quotation distinct from an explicit zero quotation."""

    with pytest.raises(TypeError, match="mapping"):
        DecodeQuotation(None, unit="RUB")

    with pytest.raises(ValueError, match="units"):
        DecodeQuotation({}, unit="RUB")


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("1.0000000001", "exactly representable"),
        ("-1e-10000", "exactly representable"),
        ("9223372036854775808", "range"),
        ("-9223372036854775809", "range"),
        ("1e10000", "range"),
    ],
)
def test_RejectUnrepresentableWireAmounts(value, message):
    """Require explicit rounding for excess precision and reject range overflow."""

    with pytest.raises(ValueError, match=message):
        EncodeQuotation(Quotation(value, "RUB"))

    with pytest.raises(ValueError, match=message):
        EncodeMoney(Money(value, "RUB"))


@pytest.mark.parametrize(
    ("value", "mode", "expected_nano"),
    [
        ("0.15", TickRounding.EXACT, 150_000_000),
        ("0.12600000001", TickRounding.FLOOR, 100_000_000),
        ("0.12600000001", TickRounding.CEILING, 150_000_000),
        ("-0.12600000001", TickRounding.FLOOR, -150_000_000),
        ("-0.12600000001", TickRounding.CEILING, -100_000_000),
        ("0.125", TickRounding.NEAREST_EVEN, 100_000_000),
        ("0.175", TickRounding.NEAREST_EVEN, 200_000_000),
        ("-0.125", TickRounding.NEAREST_EVEN, -100_000_000),
        ("0.125000000000000000001", TickRounding.NEAREST_EVEN, 150_000_000),
    ],
)
def test_SerializeOrderAtExplicitTick(value, mode, expected_nano):
    """Apply the requested policy on 0.05 increments rather than decimal places."""

    with localcontext() as context:
        context.prec = 1
        context.traps[Inexact] = True
        wire = EncodeOrderPrice(Quotation(value, "RUB"), tick=Quotation("5e-2", "RUB"), rounding=mode)

    assert wire == {"units": "0", "nano": expected_nano}, "Order price was rounded to the wrong increment"


def test_PreserveValidNanoOrderPrice():
    """Serialize an on-grid price without losing its final supported digit."""

    wire = EncodeOrderPrice(
        Quotation("9007199254740993.000000001", "RUB"),
        tick=Quotation("1e-9", "RUB"),
        rounding=TickRounding.EXACT,
    )

    assert wire == {"units": "9007199254740993", "nano": 1}, "Order price lost precision at the provider boundary"


@pytest.mark.parametrize(
    ("tick", "mode", "message"),
    [
        (Quotation("0.05", "RUB"), TickRounding.EXACT, "off the tick grid"),
        (Quotation("0.05", "RUB"), "floor", "TickRounding"),
        (Quotation("0.05", "USD"), TickRounding.FLOOR, "same quotation unit"),
        (Quotation("0", "RUB"), TickRounding.FLOOR, "positive"),
        (Quotation("-0.05", "RUB"), TickRounding.CEILING, "positive"),
        (Quotation("1e-10", "RUB"), TickRounding.FLOOR, "exactly representable"),
    ],
)
def test_RejectInvalidOrderPricePolicy(tick, mode, message):
    """Guard the price grid, rounding policy, and provider tick precision."""

    with pytest.raises(ValueError, match=message):
        EncodeOrderPrice(Quotation("0.126", "RUB"), tick=tick, rounding=mode)


@pytest.mark.parametrize("value", ["1e1000000000", "1e-1000000000"])
def test_RejectExtremeTickScaleDifferences(value):
    """Reject calculations that would expand compact input into huge integers."""

    with pytest.raises(ValueError, match="decimal scales"):
        Quotation(value, "points").RoundToTick(Quotation("0.05", "points"), rounding=TickRounding.EXACT)


@pytest.mark.parametrize("exponent", [-1_000_000_000, 1_000_000_000])
def test_CancelCommonTickExponents(exponent):
    """Handle common large exponents without expanding either input."""

    price = Quotation(f"13e{exponent}", "points")
    tick = Quotation(f"2e{exponent}", "points")
    rounded = price.RoundToTick(tick, rounding=TickRounding.NEAREST_EVEN)

    assert rounded.value == Decimal(f"12e{exponent}"), "The common exponent changed nearest-even rounding"


def test_ConvertCurrencyExactly():
    """Multiply by explicit quote units per base unit within any ambient decimal context."""

    with localcontext() as context:
        context.prec = 2
        context.Emax = 2
        context.Emin = -2
        context.traps[Inexact] = True
        rate = FxRate("usd", "rub", "1.00000000000000000001")
        converted = rate.Convert(Money("-1000000000000000000000.1", "USD"))

    expected = Money("-1000000000000000000010.100000000000000000001", "RUB")

    assert converted == expected, "FX conversion lost precision or direction"

    with pytest.raises(ValueError, match="base currency"):
        rate.Convert(Money("1", "RUB"))


@pytest.mark.parametrize(
    ("base", "quote", "rate"), [("USD", "RUB", "0"), ("USD", "RUB", "-1"), ("USD", "usd", "1.1")],
)
def test_RejectInvalidCurrencyRates(base, quote, rate):
    """Reject nonpositive rates and preserve same-currency identity."""

    with pytest.raises(ValueError, match="FX rate"):
        FxRate(base, quote, rate)


@pytest.mark.parametrize("rounding", [TickRounding.FLOOR, TickRounding.NEAREST_EVEN])
def test_PositivePriceCannotRoundToZero(rounding):
    """Keep mathematical rounding separate from order admissibility."""

    quote = Quotation("1e-5", "RUB")
    tick = Quotation("0.01", "RUB")
    assert quote.RoundToTick(tick, rounding=rounding).value == 0

    with pytest.raises(ValueError, match="cannot be zero"):
        EncodeOrderPrice(quote, tick=tick, rounding=rounding)


@pytest.mark.parametrize("posted", [None, Money("0.12", "rub"), Money(0, "RUB")])
def test_CleanBondAndOrderCharges(posted):
    """Separate an estimate of 13 kopecks from a 12-kopeck charge or confirmed zero."""

    estimate = Money("0.13", "RUB")
    accrued = Money("7.49", "RUB")
    charges = OrderCharges(estimated_fee=estimate, posted_fee=posted, accrued_interest=accrued)

    with localcontext() as context:
        context.prec = 2
        context.traps[Inexact] = True
        clean = CleanBondValue(Quotation("97.5125", "percent"), Money("800", "rub"), units=3)

    assert clean == Money("2340.30", "RUB")
    assert charges.accrued_interest == accrued
    assert charges.estimated_fee == estimate
    assert charges.posted_fee == posted


@pytest.mark.parametrize(("quote", "nominal", "units"), [
    (Quotation(97, "RUB"), Money(800, "rub"), 1),
    (Quotation(97, "percent"), Money(0, "rub"), 1),
    (Quotation(97, "percent"), Money(800, "rub"), True),
])
def test_InvalidBondTerms(quote, nominal, units):
    """Require the quote convention, actual outstanding face value and bond count."""

    with pytest.raises(ValueError):
        CleanBondValue(quote, nominal, units=units)


def test_InvalidCharges():
    """Reject implicit currency conversion and signed cash movements as order costs."""

    with pytest.raises(ValueError, match="currency"):
        OrderCharges(estimated_fee=Money("0.13", "rub"), posted_fee=Money("0.12", "usd"))

    with pytest.raises(ValueError, match="non-negative"):
        OrderCharges(posted_fee=Money("-0.12", "rub"))


def test_NativeWireToReportingCurrency():
    """A fractional quote and an FX multiplier must retain all nine input decimals."""

    fx = FxRate("USD", "RUB", "0.001000001")
    wires = [{"units": str(value), "nano": 0, "currency": "usd"} for value in (123, 234, 345, 4)]
    converted = [fx.Convert(DecodeMoney(wire)) for wire in wires]
    assert sum(value.amount for value in converted) == Decimal("0.706000706")
    assert [DecodeMoney(EncodeMoney(value)) for value in converted] == converted
    assert CleanBondValue(Quotation("0.326", "percent"), Money(1, "RUB"), units=300_000) == Money(978, "RUB")
