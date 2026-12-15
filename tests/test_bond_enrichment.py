"""Public bond table, calendar and CLI regression tests using the dated #370 exercise.

The purchase amounts stand in for clean market quotes on the chosen settlement
date. Coupon sequence numbers are synthetic and record dates are unavailable.
"""

import json
import sys
from copy import deepcopy
from datetime import date
from decimal import Decimal
from functools import partial
from itertools import pairwise
from unittest.mock import Mock, call

import pytest
from openpyxl import load_workbook

from tksbrokerapi import TKSBrokerAPI

_SETTLEMENT = date(2026, 12, 15)
_SHORT = "BBG002PD3452"
_LONG = "BBG00R0Z4YW8"


def _Quote(value):
    """Encode the positive decimal test inputs as REST quotations."""

    amount = Decimal(value)

    return {"units": str(int(amount)), "nano": int(amount % 1 * 10**9)}


def _Bond(figi, ticker, isin, price, accrued, coupon, dates):
    """Prepare a listing and the two independent API replies for a single OFZ."""

    stamps = [day + "T00:00:00Z" for day in dates]
    listing = {
        "type": "Bonds", "name": ticker, "ticker": ticker, "figi": figi, "isin": isin, "lot": 1,
        "currency": "rub", "nominal": {"currency": "rub", **_Quote("1000")},
        "aciValue": {"currency": "rub", **_Quote(accrued)}, "maturityDate": stamps[-1],
        "riskLevel": "RISK_LEVEL_LOW", "ratings": [], "couponQuantityPerYear": 2,
        "floatingCouponFlag": False, "indexedNominalFlag": False, "amortizationFlag": False, "perpetualFlag": False,
    }
    events = [
        {
            "figi": figi, "couponNumber": str(number), "couponPeriod": 182, "couponType": "COUPON_TYPE_CONSTANT",
            "couponStartDate": start, "couponEndDate": end, "couponDate": end,
            "payOneBond": {"currency": "rub", **_Quote(coupon)},
        }
        for number, (start, end) in enumerate(pairwise(stamps), 1)
    ]

    return {
        "listing": listing,
        "GetOrderBook": {"figi": figi, "lastPrice": _Quote(price), "bids": [], "asks": []},
        "GetBondCoupons": {"events": events},
    }


@pytest.fixture
def bond_api():
    """Exercise the real request and report paths with no initialization, credentials or network."""

    responses = {
        _SHORT: _Bond(_SHORT, "SU26207RMFS9", "RU000A0JS3W6", "99.220", "29.48", "40.64",
                      ["2026-08-05", "2027-02-03"]),
        _LONG: _Bond(_LONG, "SU26232RMFS7", "RU000A1014N4", "94.277", "11.34", "29.92",
                     ["2026-10-07", "2027-04-07", "2027-10-06"]),
    }
    broker = object.__new__(TKSBrokerAPI.TinkoffBrokerServer)
    broker.figi = broker.ticker = ""
    broker.moreDebug = False
    broker.depth = 1
    broker.server = "https://example.invalid"

    def Respond(url, reqType):
        """Route each POST by its requested identifier without copying the response."""

        assert reqType == "POST", "Bond collection must use REST POST requests"
        figi = json.loads(broker.body)["instrumentId"]

        return responses[figi][url.rsplit("/", 1)[-1]]

    broker.SendAPIRequest = Mock(side_effect=Respond)
    broker.GetUniqueFIGIs = Mock(side_effect=lambda instruments: list(dict.fromkeys(instruments)))
    broker.SearchByFIGI = Mock(side_effect=lambda **kwargs: responses[broker.figi]["listing"])

    return broker, responses


def test_ExtendedOfzBatchAndCalendar(bond_api):
    """Check exact per-bond values in the indexed table and reuse the priced schedule offline."""

    broker, responses = bond_api
    original = deepcopy(responses)
    table = broker.ExtendBondsData([_SHORT, _LONG, _SHORT], False, settlement=_SETTLEMENT, assume_entitled=True)
    assert len(table) == 2, "Repeated identifiers must not duplicate rows"
    assert {"currentYield", "couponsYield"}.isdisjoint(table.columns), "Ambiguous ratios must be opt-in"

    for ticker, clean, dirty, days, maturity, expected in (
        ("SU26207RMFS9", "992.20", "1021.68", 50, 50, "14.3655045950"),
        ("SU26232RMFS7", "942.77", "954.11", 113, 295, "14.1580453087"),
    ):
        row = table.loc[ticker]
        assert row["riskLevel"] == "RISK_LEVEL_LOW" and row["ratings"] == [], "Raw risk or absent ratings changed"
        assert row["clean_price"] == Decimal(clean) and row["dirty_price"] == Decimal(dirty), "Price units crossed"
        assert row["days_to_next_coupon"] == days, "First future payment shifted"
        assert row["days_to_maturity"] == row["daysToMaturity"] == maturity, "Settlement basis changed"
        assert row["yield_to_maturity_pct_status"] == "available", "Complete fixed schedule should be priceable"
        assert abs(row["yield_to_maturity_pct"] - Decimal(expected)) <= Decimal("1e-8"), "OFZ yield drifted"
        assert abs(row["repricing_error"]) <= Decimal("1e-8"), "OFZ repricing exceeded the RUB tolerance"
        assert row["coupon_rate_pct_reason"] == "unknown_contractual_rate", "Coupon cash cannot prove a rate"

    calendar = broker.CreateBondsCalendar(table)
    assert calendar["payOneBond"].tolist() == [Decimal("40.64"), Decimal("29.92"), Decimal("29.92")], "Coupons changed"
    assert responses == original, "Enrichment mutated the raw catalog, quotes or events"
    assert broker.SearchByFIGI.call_args_list == [call(requestPrice=False)] * 2, "Unexpected display-price lookup"
    assert broker.SendAPIRequest.call_count == 4, "Expected one book and one coupon request per distinct bond"


def test_RawQuotePrecisionAndLotSize(bond_api):
    """Guard against routing the valuation through display rounding or multiplying by lot size."""

    broker, responses = bond_api
    responses[_SHORT]["listing"]["lot"] = 10
    responses[_SHORT]["GetOrderBook"]["lastPrice"] = _Quote("99.220123457")
    row = broker.ExtendBondsData(_SHORT, settlement=_SETTLEMENT).iloc[0]
    assert row["clean_price"] == Decimal("992.20123457"), "Wire precision lost or lot size applied"
    assert row["dirty_price"] == Decimal("1021.68123457"), "Accrual must be added once per bond"
    assert row["yield_to_maturity_pct_reason"] == "unconfirmed_entitlement", "Unverified entitlement must be explicit"


def test_PartialBatchKeepsIndependentObservations(bond_api):
    """A missing schedule and a missing price should leave different metrics usable."""

    broker, responses = bond_api
    responses[_SHORT]["GetBondCoupons"]["events"] = []
    del responses[_LONG]["GetOrderBook"]["lastPrice"]
    table = broker.ExtendBondsData([_SHORT, _LONG], settlement=_SETTLEMENT, assume_entitled=True)
    short, long = table.loc["SU26207RMFS9"], table.loc["SU26232RMFS7"]
    assert table["yield_to_maturity_pct"].isna().all(), "Missing cash flows or prices cannot produce YTM"
    assert (table["yield_to_maturity_pct_status"] == "unavailable").all(), "Missing YTM lost its status"
    assert short["yield_to_maturity_pct_reason"] == "missing_coupon_schedule", "Empty events imply unknown coupons"
    assert short["clean_price"] == Decimal("992.20"), "Independent clean quote lost"
    assert long["yield_to_maturity_pct_reason"] == "missing_quote", "Absent last price became a zero"
    assert long["next_coupon_amount"] == Decimal("29.92"), "A missing quote should preserve the coupon"


@pytest.mark.parametrize(("terms", "reason"), [
    ({"amortizationFlag": True}, "amortizing"),
    ({"callDate": "2027-01-15T00:00:00Z"}, "unresolved_option"),
    ({"perpetualFlag": True}, "perpetual"),
    ({"indexedNominalFlag": None}, "unconfirmed_bond_terms"),
    ({"floatingCouponFlag": True}, "uncertain_flows"),
    ({"aciValue": {"currency": "usd", **_Quote("29.48")}}, "currency_mismatch"),
])
def test_BrokerTermsRestrictYield(bond_api, terms, reason):
    """A fixed-looking calendar cannot override uncertain terms or incompatible currencies."""

    broker, responses = bond_api
    responses[_SHORT]["listing"].update(terms)
    row = broker.ExtendBondsData([_SHORT], settlement=_SETTLEMENT, assume_entitled=True).iloc[0]
    assert row["yield_to_maturity_pct"] is None, "Unsupported issue received a bullet yield"
    assert row["yield_to_maturity_pct_reason"] == reason, "Broker terms failed to reach the valuation"
    assert row["clean_price"] == Decimal("992.20"), "Independent clean price was dropped"


def test_LegacyEstimatesRequireOptIn(bond_api):
    """Freeze the old coupon-only formula separately from dated principal-inclusive YTM."""

    broker, _ = bond_api

    with pytest.warns(DeprecationWarning):
        row = broker.ExtendBondsData([_SHORT], settlement=_SETTLEMENT, assume_entitled=True, legacy_estimates=True).iloc[0]

    assert row["legacy_estimates"], "Legacy columns require an explicit marker"
    assert row["couponsYield"] == pytest.approx(36500 * 40.64 / 1000 / 182), "Old coupon ratio was repurposed"
    assert row["currentYield"] == pytest.approx(36500 * (40.64 - 29.48) / 992.20 / 50), "Old estimate changed"
    assert abs(row["yield_to_maturity_pct"] - Decimal("14.3655045950")) <= Decimal("1e-8"), "Opt-in changed YTM"


def test_BondCliExportsUnavailableReason(bond_api, monkeypatch, tmp_path):
    """Pass the original CLI alias through the facade and verify the actual workbook."""

    broker, _ = bond_api
    broker.ExtendBondsData = partial(broker.ExtendBondsData, settlement=_SETTLEMENT)
    path = tmp_path / "bonds.xlsx"
    monkeypatch.setattr(TKSBrokerAPI, "TinkoffBrokerServer", Mock(return_value=broker))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "-b", _SHORT, "--output", str(path)])

    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()

    assert result.value.code == 0, "CLI export failed"
    workbook = load_workbook(path, data_only=True, read_only=True)

    try:
        headers, values = workbook["Extended bonds data"].values
        row = dict(zip(headers, values, strict=True))
        assert row["ticker"] == "SU26207RMFS9", "The requested bond is missing"
        assert "currentYield" not in row and "couponsYield" not in row, "XLSX must omit legacy ratios by default"
        assert row["yield_to_maturity_pct"] is None, "An unavailable yield must export as a blank cell"
        assert row["yield_to_maturity_pct_reason"] == "unconfirmed_entitlement", "XLSX lost the unavailable reason"

    finally:
        workbook.close()


def test_InstrumentReportDistinguishesRatesAndMissingTerms(bond_api):
    """Keep the rendered effective yield, unknown contractual rate and calendar distinct."""

    broker, responses = bond_api
    broker.infoFile = broker.calendarFile = None
    broker.ExtendBondsData = partial(broker.ExtendBondsData, settlement=_SETTLEMENT, assume_entitled=True)
    broker.RequestTradingStatus = Mock(return_value={
        "limitOrderAvailableFlag": True, "marketOrderAvailableFlag": True, "apiTradeAvailableFlag": True,
    })
    instrument = {
        **responses[_SHORT]["listing"], "realExchange": "REAL_EXCHANGE_MOEX", "exchange": "MOEX",
        "tradingStatus": "SECURITY_TRADING_STATUS_NORMAL_TRADING", "buyAvailableFlag": True,
        "sellAvailableFlag": True, "shortEnabledFlag": False, "issueSize": "100", "issueSizePlan": "100",
        "currentPrice": {
            "buy": [], "sell": [], "lastPrice": 99.22, "closePrice": None, "limitDown": None, "limitUp": None, "changes": 0,
        },
    }
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert "Effective annual yield to maturity" in text and "14.3655%" in text, "Dated YTM did not reach the report"
    assert "Unavailable (unknown_contractual_rate)" in text, "Rounded coupons must not imply a contractual rate"
    assert "992.20 rub" in text, "A missing close must not erase the available last price"
    instrument["currentPrice"].update(closePrice=90, lastPrice=100)
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert "90% of nominal price (900.00 rub)" in text, "The supplied close was lost"
    assert "99.22% of nominal price (992.20 rub)" in text, "A second mark displaced the YTM price"
    assert "40.64 rub" in text and "2027-02-03" in text, "The payment calendar was lost"


@pytest.mark.parametrize("defect", ["conflicting_uid", "cash_as_quote", "invalid_maturity", "missing_principal"])
def test_UnusableEvidenceIsIsolatedToOneBond(bond_api, defect):
    """Reject inconsistent broker data without aborting another listing in the batch."""

    broker, responses = bond_api
    source = responses[_SHORT]
    instrument = source["listing"]

    if defect == "conflicting_uid":
        instrument["uid"] = "expected-uid"
        source["GetOrderBook"]["instrumentUid"] = "other-uid"

    elif defect == "cash_as_quote":
        source["GetOrderBook"]["lastPrice"] = {"currency": "rub", **_Quote("992.20")}

    elif defect == "invalid_maturity":
        instrument["maturityDate"] = "2027-02-30T00:00:00Z"

    else:
        del instrument["nominal"]
        instrument["aciValue"]["currency"] = "usd"

    table = broker.ExtendBondsData([_SHORT, _LONG], settlement=_SETTLEMENT, assume_entitled=True)
    row = table.loc["SU26207RMFS9"]
    assert row["yield_to_maturity_pct"] is None and row["yield_to_maturity_pct_reason"], "Unsupported YTM went unmarked"
    assert table.loc["SU26232RMFS7", "yield_to_maturity_pct_status"] == "available", "A sibling bond was lost"

    if defect == "invalid_maturity":
        assert row["days_to_maturity"] is None, "A final coupon must not substitute for missing maturity"

    else:
        assert row["clean_price"] is None and row["dirty_price"] is None, "A conflicting amount became usable cash"


def test_CalendarDueDateDoesNotProvePayment(bond_api):
    """Retain a scheduled date without inventing a paid amount or settlement confirmation."""

    broker, responses = bond_api
    broker.calendarFile = None
    del responses[_SHORT]["GetBondCoupons"]["events"][0]["payOneBond"]
    table = broker.ExtendBondsData([_SHORT], settlement=_SETTLEMENT, assume_entitled=True)
    assert table.iloc[0]["yield_to_maturity_pct_reason"] == "unknown_coupon_amount", "Missing cash became a zero coupon"
    text = broker.ShowBondsCalendar(table, show=False)
    assert "| Due " in text and "| Paid " not in text, "Calendar dates cannot establish payment"
    assert "2027-02-03" in text and "N/A" in text, "Calendar lost the due date or fabricated a coupon amount"


def test_BondQuoteLabelsPreserveWholePercentagePoints():
    """Never use percentage points verbatim as cash or truncate a whole-number quote."""

    nominal = TKSBrokerAPI.DecodeMoney({"currency": "rub", **_Quote("1000")})
    assert TKSBrokerAPI._BondQuoteLabel(90, nominal) == "90% (900.00 rub)", "Discounted quote lost its units"
    assert TKSBrokerAPI._BondQuoteLabel(100, nominal) == "100% (1000.00 rub)", "Par was truncated"
    assert TKSBrokerAPI._BondQuoteLabel(105.75, None) == "105.75%", "Missing principal supplied phantom cash"
    assert TKSBrokerAPI._BondQuoteLabel(None, nominal) == "N/A", "Missing market became zero"


@pytest.mark.parametrize("defect", ["account", "nested_account", "foreign_listing"])
def test_ForeignBondSourceRejectedBeforeMarketReads(bond_api, defect):
    """The legacy public table must never export account-tagged terms or price another listing."""

    broker, responses = bond_api
    row = responses[_SHORT]["listing"]

    if defect == "account":
        row.update(accountId="other", requiredTests=["private"])

    elif defect == "nested_account":
        row["extension"] = [{"brokerAccountId": "other"}]

    else:
        row["figi"] = _LONG

    with pytest.raises(ValueError, match="account-scoped|different listing"):
        broker.ExtendBondsData(_SHORT, settlement=_SETTLEMENT)

    broker.SendAPIRequest.assert_not_called()


@pytest.mark.parametrize("field", ["nominal", "aciValue", "lastPrice"])
def test_AmountErrorsAreNotPrices(bond_api, field):
    """An error cannot accompany an otherwise valid price or amount."""

    broker, responses = bond_api
    source = "GetOrderBook" if field == "lastPrice" else "listing"
    responses[_SHORT][source][field]["error"] = "unavailable"
    row = broker.ExtendBondsData(_SHORT, settlement=_SETTLEMENT, assume_entitled=True).iloc[0]
    assert row["yield_to_maturity_pct"] is None, "A failed monetary read contributed to YTM"
