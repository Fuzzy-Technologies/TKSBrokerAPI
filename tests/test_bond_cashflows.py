"""Offline GetBondCoupons controls for #370. The coupon numbers and record dates here are synthetic."""

from copy import deepcopy
from datetime import date, datetime
from decimal import Decimal

import pytest

from tksbrokerapi.bond_pricing import BondCoupon
from tksbrokerapi.connectors.tinvest.bond_cashflows import DecodeCouponSchedule
from tksbrokerapi.domain.money import Money

_SETTLEMENT = date(2026, 12, 15)
_OCTOBER = date(2027, 10, 6)
_FIRST = {
    "figi": "BBG00R0Z4YW8", "couponNumber": "13", "couponType": "COUPON_TYPE_FIX",
    "couponDate": "2027-04-07T00:00:00Z", "couponPeriod": 182,
    "couponStartDate": "2026-10-07T00:00:00Z", "couponEndDate": "2027-04-07T00:00:00Z",
    "payOneBond": {"currency": "rub", "units": "29", "nano": 920000000},
}
_LAST = dict(
    _FIRST, couponNumber="14", couponStartDate="2027-04-07T00:00:00Z",
    couponEndDate="2027-10-06T00:00:00Z", couponDate="2027-10-06T00:00:00Z",
)


def _Decode(payload, **options):
    """Use the OFZ 26232 exercise dates and explicitly assume entitlement unless overridden."""

    criteria = {"figi": "BBG00R0Z4YW8", "settlement": _SETTLEMENT, "maturity": _OCTOBER, "assume_entitled": True}

    return DecodeCouponSchedule(payload, **(criteria | options))


def test_SingleRemainingOfz26207Coupon():
    """Pass through the scheduled 40.64 RUB and project UTC dates using the legacy calendar layout."""

    coupon = {
        "figi": "BBG002PD3452", "couponNumber": "30", "couponType": "COUPON_TYPE_CONSTANT",
        "couponDate": "2027-02-03T03:00:00.000000000+03:00", "couponPeriod": 182,
        "couponStartDate": "2026-08-05T00:00:00Z", "couponEndDate": "2027-02-03T00:00:00Z",
        "payOneBond": {"currency": "rub", "units": "40", "nano": 640000000},
    }
    maturity = date(2027, 2, 3)
    result = _Decode({"events": [coupon]}, figi="BBG002PD3452", maturity=maturity)
    assert result.complete and result.reason is None, "A complete schedule became unavailable"
    assert result.coupons == (BondCoupon(maturity, Money("40.64", "RUB"), 182),), "Incorrect final coupon"
    assert result.calendar == [{
        "couponDate": "2027-02-03T00:00:00Z", "couponNumber": 30, "fixDate": "",
        "payCurrency": "rub", "payOneBond": Decimal("40.64"), "couponType": "Constant",
        "couponStartDate": "2026-08-05T00:00:00Z", "couponEndDate": "2027-02-03T00:00:00Z",
        "couponPeriod": 182,
    }], "Calendar contract or precision changed"


def test_UnorderedOfz26232Coupons():
    """Keep both future payments without mutating the source or treating past coupons as income."""

    history = dict(
        _FIRST, couponNumber="12", couponDate="2026-10-07T00:00:00Z",
        couponStartDate="2026-04-08T00:00:00Z", couponEndDate="2026-10-07T00:00:00Z",
    )
    payload = {"events": [_LAST, history, _FIRST]}
    original = deepcopy(payload)
    result = _Decode(payload)
    assert result.coupons == (
        BondCoupon(date(2027, 4, 7), Money("29.92", "RUB"), 182),
        BondCoupon(_OCTOBER, Money("29.92", "RUB"), 182),
    ), "Historical or missing payments change the pricing cash flows"
    assert [row["couponNumber"] for row in result.calendar] == [12, 13, 14], "Calendar history changed"
    assert payload == original, "Decoding mutated the source"
    shifted = _Decode(payload, settlement=date(2027, 4, 7))
    assert shifted.coupons == result.coupons[1:], "A payment on settlement was counted again"


def test_RecordDateRequiresEvidenceOrExplicitAssumption():
    """Only omitted cutoffs allow a caller assumption. A passed cutoff always blocks pricing."""

    payload = {"events": [_FIRST, _LAST]}
    unknown = DecodeCouponSchedule(payload, figi=_FIRST["figi"], settlement=_SETTLEMENT, maturity=_OCTOBER)
    assert unknown.reason == "unconfirmed_entitlement", "Missing record date silently assumed entitlement"
    first = dict(_FIRST, fixDate="2026-12-15T00:00:00Z")
    last = dict(_LAST, fixDate="2027-10-05T00:00:00Z")
    eligible = _Decode({"events": [first, last]}, assume_entitled=False)
    assert eligible.complete, "Settlement on the supplied record date was excluded"
    late = _Decode({"events": [first, last]}, settlement=date(2026, 12, 16))
    assert late.reason == "coupon_record_date_passed" and not late.complete, "A passed cutoff was overridden"
    assert late.calendar[0]["fixDate"] == first["fixDate"], "The calendar lost the original record date"


@pytest.mark.parametrize("money", [
    {}, {"units": "0", "nano": 0}, {"currency": "", "units": "5", "nano": 250_000_000},
], ids=["empty-money", "omitted-currency", "empty-currency"])
def test_UnreportedCouponCurrencyKeepsDates(money: dict[str, object]) -> None:
    """Retain the reported coupon dates when the provider supplies no currency."""

    last = dict(_LAST, fixDate="2027-10-05T00:00:00Z", payOneBond=money)
    result = _Decode({"events": [last, _FIRST]})

    assert result.coupons is None and result.reason == "unknown_coupon_amount", "Unidentified cash was used for pricing"
    assert [(row["couponNumber"], row["payOneBond"], row["payCurrency"]) for row in result.calendar] == [
        (13, Decimal("29.92"), "rub"), (14, None, ""),
    ], "The calendar lost a coupon or inferred cash"
    pending = result.calendar[-1]

    for field in ("couponDate", "couponStartDate", "couponEndDate", "fixDate", "couponPeriod"):
        assert pending[field] == last[field], f"The calendar lost the reported {field}"


@pytest.mark.parametrize("payload", [None, {}, {"events": []}])
def test_NoImplicitZeroCoupon(payload):
    """An empty response provides no evidence of a zero-coupon security."""

    result = _Decode(payload)
    assert result.coupons is None and result.reason == "missing_coupon_schedule", "Invented a principal-only flow"


@pytest.mark.parametrize("payload", [{"events": {}}, {"events": [_FIRST, _LAST], "code": 13}, {"events": [None]}])
def test_InvalidEnvelope(payload):
    """Do not let error responses, malformed collections or absent rows confirm payments."""

    result = _Decode(payload)
    assert result.reason == "invalid_coupon_schedule" and not result.calendar, "Invalid broker response was usable"


@pytest.mark.parametrize(("events", "reason"), [
    ([_FIRST], "incomplete_coupon_schedule"),
    ([_LAST], "incomplete_coupon_schedule"),
    ([_FIRST, dict(_LAST, couponNumber="15")], "incomplete_coupon_schedule"),
    ([_FIRST, dict(_LAST, couponPeriod=181)], "incomplete_coupon_schedule"),
    ([_FIRST, dict(_LAST, couponStartDate="2027-04-08T00:00:00Z", couponPeriod=181)], "incomplete_coupon_schedule"),
    ([_FIRST, dict(_LAST, couponEndDate="2027-10-05T00:00:00Z", couponPeriod=181)], "incomplete_coupon_schedule"),
    ([_FIRST, dict(_LAST, couponType="COUPON_TYPE_FLOATING")], "unsupported_coupon_type"),
    ([_FIRST, dict(_LAST, payOneBond=None)], "unknown_coupon_amount"),
    ([_FIRST, dict(_LAST, payOneBond={"units": "0", "nano": 0, "currency": "rub"})], "unknown_coupon_amount"),
    ([_FIRST, dict(_LAST, payOneBond={"units": "30", "nano": 0, "currency": "usd"})], "mixed_coupon_currencies"),
])
def test_UnusableFutureCashFlows(events, reason):
    """A missing period or unexplained amount invalidates pricing while preserving the reported calendar."""

    result = _Decode({"events": events})
    assert result.reason == reason and result.coupons is None, "Incomplete information yielded a cash flow"
    assert len(result.calendar) == len(events), "Valid reported events disappeared"


@pytest.mark.parametrize("marker", [
    {"hasNext": True}, {"nextPageToken": "more"}, {"nextCursor": "continue"},
    {"partial": True}, {"isPartial": True}, {"isConsistent": False}, {"hasNext": 0},
])
def test_PartialEnvelope(marker):
    """A page marker invalidates even a plausible pair of coupons."""

    result = _Decode({"events": [_FIRST, _LAST], **marker})
    assert result.reason == "incomplete_coupon_schedule" and not result.complete, "A partial page was priced"


@pytest.mark.parametrize("extra", [
    _FIRST, dict(_LAST, couponNumber="13"), dict(_FIRST, couponNumber="14"),
])
def test_ConflictingIdentity(extra):
    """Neither an identical row, reused number nor repeated payment day is additive."""

    result = _Decode({"events": [_FIRST, extra]})
    assert result.reason == "duplicate_coupon" and result.calendar == [], "Double counting was possible"


@pytest.mark.parametrize("change", [
    {"figi": "BBG002PD3452"}, {"couponNumber": True}, {"couponPeriod": 0}, {"couponPeriod": 2 ** 31},
    {"couponDate": "2027-04-07"}, {"couponStartDate": "2026-10-07T00:00:00"},
    {"couponDate": "2027-04-06T24:00:00Z"}, {"couponEndDate": "2027-04-06T24:00:00.000000001Z"},
    {"couponEndDate": "2026-10-07T00:00:00Z"}, {"fixDate": "2027-04-08T00:00:00Z"},
    {"payOneBond": {"currency": "rub", "units": "-1", "nano": 0}},
    {"payOneBond": {"currency": "rub", "units": "29", "nano": True}},
    {"payOneBond": {"currency": " rub ", "units": "29", "nano": 0}},
    {"payOneBond": {"currency": "", "units": "-1", "nano": 0}},
    {"payOneBond": {"units": "invalid", "nano": 0}},
    {"payOneBond": {"units": "0", "nano": 1_000_000_000}},
    {"figi": "foreign-fixture", "payOneBond": {}},
    {"error": "failed"}, {"isPartial": True}, {"payOneBond": dict(_FIRST["payOneBond"], partial=True)},
])
def test_InvalidOrForeignEvidence(change):
    """Never place malformed or unrelated data into either projection."""

    result = _Decode({"events": [_FIRST | change, _LAST]})
    assert result.reason == "invalid_coupon_schedule", "Invalid evidence was accepted"
    assert result.coupons is None and not result.calendar, "Invalid events leaked into reports"


@pytest.mark.parametrize(("maturity", "reason"), [(None, "missing_maturity"), (_SETTLEMENT, "matured")])
def test_ExplicitMaturity(maturity, reason):
    """The last coupon cannot replace the instrument's redemption terms."""

    result = _Decode({"events": [_FIRST, _LAST]}, maturity=maturity)
    assert result.reason == reason and not result.complete, "Inferred or replaced maturity"


@pytest.mark.parametrize("options", [{"settlement": datetime(2026, 12, 15)}, {"assume_entitled": "False"}])
def test_InvalidSelection(options):
    """Reject ambiguous caller options before looking at broker data."""

    with pytest.raises(TypeError):
        _Decode({"events": [_FIRST, _LAST]}, **options)


@pytest.mark.parametrize("reverse", [False, True])
def test_OneFigiCannotJoinTwoCouponUids(reverse):
    """Treat conflicting instrument aliases as a scope error in either response order."""

    events = [dict(_FIRST, uid="bond-A"), dict(_LAST, instrumentUid="bond-B")]
    result = _Decode({"events": events[::-1] if reverse else events})

    assert result.reason == "invalid_coupon_schedule", "One FIGI overrode conflicting instrument UIDs"
    assert not result.calendar and not result.complete, "A mixed calendar supplied cash flows"


def test_CouponWirePrecision():
    """Keep per-security payments at source precision through provider normalization."""

    first = dict(_FIRST, payOneBond={"currency": "rub", "units": "0", "nano": 123_000_001})
    last = dict(_LAST, payOneBond={"currency": "rub", "units": "0", "nano": 345_000_002})
    assert [row.amount for row in _Decode({"events": [last, first]}).coupons] == [
        Money("0.123000001", "RUB"), Money("0.345000002", "RUB"),
    ]
