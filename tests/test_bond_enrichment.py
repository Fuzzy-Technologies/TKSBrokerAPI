"""Public bond table, calendar and CLI regression tests using the dated #370 exercise.

The purchase amounts stand in for clean market quotes on the chosen settlement
date. Coupon sequence numbers are synthetic and record dates are unavailable.
"""

import json
import sys
from copy import deepcopy
from datetime import UTC, date, datetime, timedelta
from decimal import ROUND_DOWN, Decimal, localcontext
from functools import partial
from itertools import pairwise
from pathlib import Path
from unittest.mock import Mock, call

import pytest
import requests
from openpyxl import load_workbook
from test_bond_terms import _CAPTURE, _CONFIG, Recorder, _Listing
from test_sandbox_accounts import _Record

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI, UniLogger
from tksbrokerapi.bond_reports import BondTable, LoadBondReport, RenderBondReport
from tksbrokerapi.connectors.bonds import BondCatalogue
from tksbrokerapi.connectors.tinvest.bond_report import ReadBondReport
from tksbrokerapi.connectors.tinvest.bonds import DecodeBonds
from tksbrokerapi.presentation.renderers import Renderers
from tksbrokerapi.presentation.serialization import SerializeProjection
from tksbrokerapi.projections import Projection

_SETTLEMENT = date(2026, 12, 15)
_SHORT = "BBG002PD3452"
_LONG = "BBG00R0Z4YW8"
_ZERO_FIGI = "BBG0131NQLG8"
_MATURITY_FIGI = "TCS00A10AHJ4"
_MATURITY_ISIN = "RU000A10AHJ4"
_CURRENCY_FIGI = "FIXTURE-COUPONS-FIGI"
_CURRENCY_TICKER = "FIXTURE-COUPONS"
_CURRENCY_SETTLEMENT = date(2026, 1, 1)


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
        identifier = json.loads(broker.body)["instrumentId"]
        selected, = (case for case in responses.values()
                     if identifier in (case["listing"]["figi"], case["listing"].get("uid") or case["listing"].get("instrumentUid")))

        return selected[url.rsplit("/", 1)[-1]]

    broker.SendAPIRequest = Mock(side_effect=Respond)
    broker.GetUniqueFIGIs = Mock(side_effect=lambda instruments: list(dict.fromkeys(instruments)))
    broker.SearchByFIGI = Mock(side_effect=lambda **kwargs: responses[broker.figi]["listing"])

    return broker, responses


@pytest.fixture
def maturity_bond_api(bond_api):
    """Replay the final Positive Group 001P-02 coupon from #525 with synthetic UID evidence."""

    broker, responses = bond_api
    case = _Bond(
        _MATURITY_FIGI, _MATURITY_ISIN, _MATURITY_ISIN, "100", "14.30", "14.79", ["2026-11-17", "2026-12-17"],
    )
    case["listing"].update(
        uid="fixture-maturity", name="Positive Group 001P-02", floatingCouponFlag=True,
        tradingStatus="SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING",
    )
    case["GetOrderBook"]["instrumentUid"] = "fixture-maturity"
    case["GetBondCoupons"]["events"][0].update(
        instrumentUid="fixture-maturity", couponNumber="24", couponPeriod=30,
        couponType="COUPON_TYPE_FLOATING", fixDate="2026-12-16T00:00:00Z",
    )
    case["GetTradingStatus"] = {
        "figi": _MATURITY_FIGI, "instrumentUid": "fixture-maturity",
        "limitOrderAvailableFlag": False, "marketOrderAvailableFlag": False, "apiTradeAvailableFlag": False,
    }
    responses[_MATURITY_FIGI] = case

    return broker, case["listing"]


@pytest.fixture
def zero_coupon_bond_api(bond_api):
    """Use published zero-coupon terms with synthetic historical quotes and complete flags."""

    broker, responses = bond_api
    case = _Bond(
        _ZERO_FIGI, "RU000A103KG4", "RU000A103KG4", "90", "0", "25", ["2024-08-30", "2025-02-28"],
    )
    case["listing"].update(couponQuantityPerYear=0, uid="fixture-discount", placementDate="2021-09-03T00:00:00Z")
    case["GetBondCoupons"]["events"].clear()
    responses[_ZERO_FIGI] = case

    return broker, case


@pytest.mark.parametrize(("quote", "expected"), [("90", "11.1111111111"), ("100", "0"), ("110", "-9.0909090909")])
def test_ConfirmedZeroCouponReachesPublicTable(zero_coupon_bond_api, quote, expected):
    """Price principal exactly once and keep zero coupon yields available on the public path."""

    broker, case = zero_coupon_bond_api
    case["GetOrderBook"]["lastPrice"] = _Quote(quote)
    table = broker.ExtendBondsData(_ZERO_FIGI, settlement=date(2024, 2, 29))
    row = table.iloc[0]
    assert row["days_to_maturity"] == 365, "The example must have an exact one-year redemption"
    assert row["clean_price"] == row["dirty_price"], "A confirmed zero coupon cannot accrue coupon interest"
    assert row["yield_to_maturity_pct_status"] == "available", "Complete principal-only terms should price"
    assert abs(row["yield_to_maturity_pct"] - Decimal(expected)) <= Decimal("1e-8"), "Principal-only yield drifted"
    assert abs(row["repricing_error"]) <= Decimal("1e-8"), "Principal repricing exceeded the RUB tolerance"
    assert row["coupon_rate_pct"] == row["current_coupon_yield_pct"] == row["annual_coupon_cash_yield_pct"] == 0, (
        "A confirmed zero coupon should report explicit zero coupon yields"
    )
    assert row["next_coupon_amount_reason"] == "zero_coupon" and row["calendar"] == [], "Invented a payment"
    assert broker.SendAPIRequest.call_count == 2, "Coupon verification should reuse the existing data requests"


@pytest.mark.parametrize(("listing", "schedule"), [
    ({"couponQuantityPerYear": None}, {"events": []}),
    ({"couponQuantityPerYear": False}, {"events": []}),
    ({"couponQuantityPerYear": 0.0}, {"events": []}),
    ({"indexedNominalFlag": None}, {"events": []}),
    ({"amortizationFlag": True}, {"events": []}),
    ({"floatingCouponFlag": True}, {"events": []}),
    ({"perpetualFlag": True}, {"events": []}),
    ({"callDate": "2025-02-26T00:00:00Z"}, {"events": []}),
    ({"placementDate": "2024-03-01T00:00:00Z"}, {"events": []}),
    ({"placementDate": "2024-02-01T24:00:00Z"}, {"events": []}),
    ({"maturityDate": None}, {"events": []}),
    ({"aciValue": None}, {"events": []}),
    ({"aciValue": {"currency": "rub", "units": "1", "nano": 0}}, {"events": []}),
    ({"aciValue": {"currency": "usd", "units": "0", "nano": 0}}, {"events": []}),
    ({}, {}),
    ({}, {"events": [], "code": 13}),
    ({}, {"events": [], "hasNext": True}),
    ({}, {"events": [], "figi": "other-figi"}),
    ({}, {"events": [], "instrumentUid": "other-uid"}),
])
def test_ZeroFrequencyAloneCannotProveZeroCoupon(zero_coupon_bond_api, listing, schedule):
    """Require both explicit principal-only terms and a complete matching empty calendar."""

    broker, case = zero_coupon_bond_api
    case["listing"].update(listing)
    case["GetBondCoupons"] = schedule
    row = broker.ExtendBondsData(_ZERO_FIGI, settlement=date(2024, 2, 29)).iloc[0]
    assert row["yield_to_maturity_pct_status"] == "unavailable", "Incomplete evidence produced a principal-only yield"
    assert row["coupon_rate_pct"] is None, "Missing or contradictory cash flows were reported as zero coupon"


def _FreezeBondClock(monkeypatch: pytest.MonkeyPatch, timestamp: str) -> None:
    """Set the facade observation time while retaining real timestamp parsing."""

    observed = datetime.fromisoformat(timestamp)

    class FrozenDateTime(datetime):
        """Supply the recorded observation instant to the facade."""

        @classmethod
        def now(cls, tz=None):
            """Return the frozen instant with the requested timezone convention."""

            if tz is None:
                return observed.astimezone(UTC).replace(tzinfo=None)

            return observed.astimezone(tz)

    monkeypatch.setattr(TKSBrokerAPI, "datetime", FrozenDateTime)


@pytest.mark.parametrize(("observed", "settlement", "days", "legacy"), [
    ("2026-12-17T02:59:59+03:00", None, 1, True),
    ("2026-12-17T03:00:00+03:00", None, 0, False),
    ("2026-12-17T00:00:01Z", None, 0, True),
    ("2026-12-17T00:00:01+03:00", date(2026, 12, 17), 0, True),
    ("2026-12-17T09:52:19Z", date(2026, 12, 17), 0, True),
    ("2026-12-18T00:00:00Z", None, None, True),
], ids=["before-utc-midnight", "at-utc-midnight", "after-utc-midnight", "local-settlement", "midday", "day-after"])
def test_MaturityDayReachesTableAndWorkbook(maturity_bond_api, monkeypatch, tmp_path, observed, settlement, days, legacy):
    """Export calendar zero and blank yield cells while keeping accrual and the scheduled coupon."""

    broker, _ = maturity_bond_api
    _FreezeBondClock(monkeypatch, observed)
    broker.bondsXLSXFile = str(tmp_path / "positive.xlsx")
    options = {"xlsx": True, "settlement": settlement, "assume_entitled": True}

    if legacy:
        with pytest.warns(DeprecationWarning, match="deprecated coupon-only estimates"):
            table = broker.ExtendBondsData([_MATURITY_FIGI, _LONG], legacy_estimates=True, **options)

    else:
        table = broker.ExtendBondsData([_MATURITY_FIGI, _LONG], **options)

    row = table.loc[_MATURITY_ISIN]
    assert table.loc["SU26232RMFS7", "yield_to_maturity_pct"] > 0, "The floater affected an independent tradable bond"
    assert row["days_to_maturity"] == row["daysToMaturity"] == days, "Calendar distance is wrong at the boundary"
    assert row["days_to_maturity_status"] == ("unavailable" if days is None else "available"), "Calendar status drifted"
    assert row["days_to_maturity_reason"] == ("matured" if days is None else None), "Calendar reason drifted"
    assert row["yield_to_maturity_pct"] is None and row["yield_to_maturity_pct_status"] == "unavailable", (
        "An annualized return was inferred for an unsupported floating coupon"
    )
    assert row["yield_to_maturity_pct_reason"] == "uncertain_flows", "The floater lost its yield reason"
    schedule_reason = "unsupported_coupon_type" if days == 1 else "matured"
    assert row["schedule_reason"] == row["current_coupon_yield_pct_reason"] == schedule_reason, "Coupon reason drifted"
    assert row["current_coupon_yield_pct"] is None, "The unsupported final coupon became a yield"
    assert row["clean_price"] == Decimal(1000) and row["dirty_price"] == Decimal("1014.30"), "The recorded mark changed"
    assert row["lastPayments"] == (Decimal("0.49") if days == 1 else Decimal("-14.30")), "The accrual residual changed"
    assert row["sumLastCoupons"] == (Decimal("14.79") if days == 1 else 0), "A due coupon became prospective"
    assert row["calendar"][0]["payOneBond"] == Decimal("14.79"), "The historical coupon disappeared"
    assert ("currentYield" in row) is legacy, "The default table exposed a deprecated estimate"

    if legacy:
        assert row["currentYield"] == (pytest.approx(17.885) if days == 1 else None), "The legacy ratio used an invalid horizon"

    workbook = load_workbook(broker.bondsXLSXFile, data_only=True)

    try:
        sheet = workbook["Extended bonds data"]
        columns = {cell.value: cell.column for cell in sheet[1]}

        for field in ("days_to_maturity", "daysToMaturity"):
            cell = sheet.cell(2, columns[field])
            assert cell.value == days, f"{field} changed during export"

            if days is not None:
                assert cell.data_type == "n", f"{field} exported a textual calendar value"

        for field in ("days_to_maturity_status", "days_to_maturity_reason", "yield_to_maturity_pct", "yield_to_maturity_pct_reason"):
            assert sheet.cell(2, columns[field]).value == row[field], f"{field} changed during export"

        assert ("currentYield" in columns) is legacy, "The workbook changed the legacy opt-in"

        if legacy:
            assert sheet.cell(2, columns["currentYield"]).value == row["currentYield"], "The legacy yield cell changed"

    finally:
        workbook.close()


def test_MaturityDayCliInstrumentReport(maturity_bond_api, monkeypatch, tmp_path):
    """Run the instrument command through the real Markdown and calendar renderers."""

    broker, listing = maturity_bond_api
    _FreezeBondClock(monkeypatch, "2026-12-17T09:52:19Z")
    broker.calendarFile = None
    broker.useHTMLReports = False
    broker.iList = {kind: {} for kind in TKSBrokerAPI.TKS_INSTRUMENTS}
    broker.iList["Bonds"][_MATURITY_ISIN] = listing
    del broker.SearchByFIGI
    path = tmp_path / "maturity.md"
    monkeypatch.setattr(TKSBrokerAPI, "TinkoffBrokerServer", Mock(return_value=broker))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "-f", _MATURITY_FIGI, "--info", "--output", str(path)])

    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()

    assert result.value.code == 0, "The maturity-day CLI instrument command failed"
    report = path.read_text(encoding="utf-8")
    fields = {
        parts[1].strip(): parts[2].strip() for line in report.splitlines()
        if len(parts := line.split("|")) == 4
    }
    assert fields["Calendar days to maturity"] == "0", "The instrument report hid a legitimate calendar zero"
    assert fields["Effective annual yield to maturity"] == "Unavailable (uncertain_flows)", "The report supplied a yield"
    assert "14.79 rub" in report and "Payment is unverified" in report, "The schedule lost its amount or receipt caveat"


def test_RedeemedAndMaturingIssuesKeepSeparateHistories(bond_api, maturity_bond_api, monkeypatch, tmp_path) -> None:
    """Keep the two Positive 001P-02 issuers separate even with a pre-redemption last trade."""

    broker, responses = bond_api
    _, listing = maturity_bond_api
    _FreezeBondClock(monkeypatch, "2026-12-17T09:52:19Z")
    listing["name"] = "PAO Positive 001P-02"
    isin = "RU000A105JG1"
    figi = "FIXTURE-AO02"
    # Final scheduled coupon from #524. The FIGI and stale last trade are synthetic.
    redeemed = _Bond(figi, isin, isin, "99", "0", "26.30", ["2025-09-03", "2025-12-03"])
    redeemed["listing"].update(name="AO Positive 001P-02", nominal={"currency": "rub", **_Quote("0")})
    redeemed["GetOrderBook"]["lastPriceTs"] = "2025-12-02T09:52:19Z"
    redeemed["GetBondCoupons"]["events"][0].update(couponNumber="12", couponPeriod=91)
    responses[figi] = redeemed
    original = deepcopy(responses)

    with pytest.warns(DeprecationWarning, match="deprecated coupon-only estimates"):
        table = broker.ExtendBondsData([figi, _MATURITY_FIGI, _LONG], legacy_estimates=True, assume_entitled=True)

    past, today = table.loc[isin], table.loc[_MATURITY_ISIN]
    assert past["nominal"] == 0 and past["clean_price"] is None, "A stale mark revived redeemed principal"
    assert past["days_to_maturity"] is None and past["days_to_maturity_reason"] == "matured"
    assert today["days_to_maturity"] == 0 and today["dirty_price"] == Decimal("1014.30")

    for row in (past, today):
        assert row["yield_to_maturity_pct"] is row["currentYield"] is None, "Invented a prospective yield"
        assert row["yield_to_maturity_pct_status"] == "unavailable" and row["yield_to_maturity_pct_reason"]
        assert row["sumLastCoupons"] == 0, "A historical coupon became future income"

    assert table.loc["SU26232RMFS7", "yield_to_maturity_pct"] > 0, "An unrelated future yield was suppressed"
    broker.SendAPIRequest.reset_mock()
    broker.calendarFile = str(tmp_path / "calendar.md")
    calendar = broker.CreateBondsCalendar(table, xlsx=True)
    historical = calendar.loc[calendar["paid"]]
    assert list(zip(historical["ticker"], historical["payOneBond"], strict=True)) == [
        (isin, Decimal("26.30")), (_MATURITY_ISIN, Decimal("14.79")),
    ], "Historical cash was dropped, duplicated or assigned to the wrong issuer"
    report = broker.ShowBondsCalendar(table, show=False)
    assert "Payment is unverified" in report and all(code in report for code in (isin, _MATURITY_ISIN))
    workbook = load_workbook(tmp_path / "calendar.xlsx", data_only=True)

    try:
        headers, *values = workbook["Bond payments calendar"].values
        assert "Due (date only)" in headers, "The calendar must not claim receipt"
        rows = [dict(zip(headers, values_row, strict=True)) for values_row in values]
        assert [(row["Payment date"], row["Ticker"], row["Value"]) for row in rows if row["Due (date only)"]] == [
            ("2025-12-03", isin, 26.30), ("2026-12-17", _MATURITY_ISIN, 14.79),
        ]

    finally:
        workbook.close()

    broker.SendAPIRequest.assert_not_called()
    assert responses == original, "Projecting the payment calendar mutated the provider evidence"


@pytest.mark.parametrize("shifted", [True, False], ids=["delayed-cash", "unknown-amount"])
def test_UncertainFinalCouponCannotSupplyYield(bond_api, shifted: bool) -> None:
    """A shifted payment or unknown amount cannot be priced as a certain final coupon."""

    broker, responses = bond_api
    event = responses[_SHORT]["GetBondCoupons"]["events"][0]

    if shifted:
        event["couponDate"] = "2027-02-04T00:00:00Z"

    else:
        event.pop("payOneBond")

    with pytest.warns(DeprecationWarning, match="deprecated coupon-only estimates"):
        table = broker.ExtendBondsData(
            [_SHORT, _LONG], settlement=date(2027, 2, 3) if shifted else _SETTLEMENT,
            legacy_estimates=True, assume_entitled=True,
        )

    row = table.loc["SU26207RMFS9"]
    assert row["days_to_maturity"] == (0 if shifted else 50), "Payment timing changed contractual maturity"
    assert row["yield_to_maturity_pct"] is row["currentYield"] is None, "Unsupported future cash was annualized"
    assert row["yield_to_maturity_pct_reason"] == ("matured" if shifted else "unknown_coupon_amount")
    coupon, = row["calendar"]
    assert coupon["couponDate"] == event["couponDate"] and coupon["couponEndDate"] == event["couponEndDate"]
    assert coupon["payOneBond"] == (Decimal("40.64") if shifted else None), "A missing payment became zero"
    assert table.loc["SU26232RMFS7", "yield_to_maturity_pct"] > 0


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


def test_PublicBondProjectionExcludesScopedFields(bond_api, tmp_path):
    """Keep client terms, provider extensions and stale calculated fields out of unscoped exports."""

    broker, responses = bond_api
    listing = responses[_SHORT]["listing"]
    listing.update(
        requiredTests=["private-test"], dlongClient=_Quote("0.4"), dshortClient=_Quote("0.45"),
        extension={"note": "private-extension"}, currentYield=70, couponsYield=80,
        ratings=[{"agencyName": "Agency", "ratingLevel": "A", "isUnderWatch": False, "extension": "private-note"}],
        issueSize="9007199254740993", placementPrice={"currency": "usd", **_Quote("971")},
        klong=_Quote("2"), kshort=_Quote("1"), dlong=_Quote("0.49"),
    )
    original = deepcopy(responses)
    broker.bondsXLSXFile = str(tmp_path / "public.xlsx")
    table = broker.ExtendBondsData(_SHORT, xlsx=True, settlement=_SETTLEMENT, assume_entitled=True)
    excluded = {"requiredTests", "dlongClient", "dshortClient", "extension", "currentYield", "couponsYield"}
    assert excluded.isdisjoint(table.columns), "Scoped or stale fields escaped into the public table"
    row = table.iloc[0]
    assert row["ratings"] == [
        {"agencyName": "Agency", "ratingLevel": "A", "isUnderWatch": False},
    ], "The public agency observation changed or retained scoped extensions"
    assert row["issueSize"] == 9007199254740993, "The catalogue count passed through a float"
    assert row["placement_currency"] == "usd" and row["nominalCurrency"] == "rub", "Money currencies were conflated"
    assert row["klong"] is row["kshort"] is None, "A client risk class escaped into the public table"
    assert row["client_terms_reason"] == "requires_scoped_snapshot", "Redacted client data needs a reason"
    assert row["dlong"] == 0.49, "Standard margin terms were scaled or discarded"
    assert row["clean_price"] == Decimal("992.20"), "Placement terms displaced the current mark"
    row["ratings"][0]["agencyName"] = "Changed locally"
    assert responses == original, "Editing a table row modified cached broker evidence"
    workbook = load_workbook(broker.bondsXLSXFile, data_only=True, read_only=True)

    try:
        headers, values = workbook["Extended bonds data"].values
        exported = dict(zip(headers, values, strict=True))
        assert excluded.isdisjoint(headers), "The workbook exported unscoped client or stale columns"
        assert "private-" not in str(values), "An extension leaked into a nested spreadsheet cell"
        assert exported["klong"] is exported["kshort"] is None, "A client coefficient escaped into the workbook"
        assert exported["issueSize"] == "9007199254740993", "Excel altered an int64 count"

    finally:
        workbook.close()


def test_CouponKeepsItsOwnCurrencyAndMalformedFlagsStayUnknown(bond_api, tmp_path):
    """The coupon has independent units even when missing nominal and accrual prevent a valuation."""

    broker, responses = bond_api
    listing = responses[_SHORT]["listing"]
    listing.update(
        nominal=None, aciValue=None, currency="usd", buyAvailableFlag="false", sellAvailableFlag=0,
        apiTradeAvailableFlag=True, liquidityFlag=1, otcFlag="true", ratings=[{"isUnderWatch": "false"}],
    )
    broker.bondsXLSXFile = str(tmp_path / "coupon.xlsx")
    row = broker.ExtendBondsData(_SHORT, xlsx=True, settlement=_SETTLEMENT, assume_entitled=True).iloc[0]
    assert row["next_coupon_amount"] == Decimal("40.64"), "Independent known coupon disappeared"
    assert row["next_coupon_currency"] == "rub" and row["currency"] == "usd", "Coupon inherited settlement units"
    assert row["ratings"] == [{"isUnderWatch": None}], "A malformed watch flag implied an agency observation"
    assert row["apiTradeAvailableFlag"] is True, "Known availability became unknown"
    workbook = load_workbook(broker.bondsXLSXFile, data_only=True, read_only=True)

    try:
        headers, values = workbook["Extended bonds data"].values
        exported = dict(zip(headers, values, strict=True))
        assert exported["next_coupon_currency"] == "rub", "Coupon units disappeared in the workbook"

        for field in ("buyAvailableFlag", "sellAvailableFlag", "liquidityFlag", "otcFlag"):
            assert row[field] is exported[field] is None, f"Malformed {field} became a permission or restriction"

    finally:
        workbook.close()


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


@pytest.mark.parametrize(("amount", "expected"), [
    ("0", 0.0), ("-0.12345678901234567", -0.123456789012346), ("1E+320", "1E+320"),
    ("1E-320", "1E-320"), ("NaN", None), ("Infinity", None),
])
def test_BondExcelRange(amount: str, expected: float | str | None) -> None:
    """Keep negative yields, true zeros, non-finite and unrepresentable amounts distinct."""

    with localcontext(rounding=ROUND_DOWN):
        result = TKSBrokerAPI._BondExcelValue("yield_to_maturity_pct", Decimal(amount))
    assert type(result) is type(expected) and result == expected, "Workbook conversion changed the metric"


def test_BondWorkbookNumericCells(bond_api, tmp_path):
    """Make Excel sorting and arithmetic independent of pandas Decimal conversion."""

    broker, responses = bond_api
    broker.bondsXLSXFile = str(tmp_path / "typed.xlsx")
    responses[_SHORT]["listing"].update(issueSize="9007199254740993", issueSizePlan="1500")
    frame = broker.ExtendBondsData([_SHORT, _LONG], xlsx=True, settlement=_SETTLEMENT, assume_entitled=True)
    reference = broker.ExtendBondsData([_SHORT, _LONG], settlement=_SETTLEMENT, assume_entitled=True)
    assert frame.drop(columns="actualDateTime").equals(reference.drop(columns="actualDateTime")), "Export changed Python values"
    workbook = load_workbook(broker.bondsXLSXFile, data_only=True)

    try:
        sheet = workbook["Extended bonds data"]
        columns = {cell.value: cell.column for cell in sheet[1]}
        large = sheet.cell(2, columns["issueSize"])
        planned = sheet.cell(2, columns["issueSizePlan"])
        assert large.data_type == "s" and large.value == "9007199254740993", "Issue size lost digits"
        assert planned.data_type == "n" and planned.value == 1500, "Small issue size became text"

        for i, (_, row) in enumerate(frame.iterrows(), start=2):
            for name in ("clean_price", "yield_to_maturity_pct"):
                value = row[name]
                cell = sheet.cell(i, columns[name])
                assert isinstance(value, Decimal), f"Python lost Decimal precision for {name}"
                assert cell.data_type == "n", f"Excel cannot calculate with text in {name}"
                assert cell.value == float(format(value, ".15g")), f"Wrong precision for {name}"

    finally:
        workbook.close()


def test_BondCalendarWorkbookNumericCells(bond_api, tmp_path):
    """Keep the separate calendar workbook numeric while preserving missing and exact SDK values."""

    broker, responses = bond_api
    broker.calendarFile = str(tmp_path / "calendar.md")
    del responses[_LONG]["GetBondCoupons"]["events"][0]["payOneBond"]
    frame = broker.ExtendBondsData([_SHORT, _LONG], settlement=_SETTLEMENT, assume_entitled=True)
    calendar = broker.CreateBondsCalendar(frame, xlsx=True)
    amounts = calendar["payOneBond"]
    assert amounts.isna().tolist() == [False, True, False], "Missing coupon changed"
    assert amounts.dropna().tolist() == [Decimal("40.64"), Decimal("29.92")], "Calendar changed cash"

    workbook = load_workbook(tmp_path / "calendar.xlsx", data_only=True)

    try:
        sheet = workbook["Bond payments calendar"]
        column = next(cell.column for cell in sheet[1] if cell.value == "Value")
        for index, expected in ((2, 40.64), (4, 29.92)):
            cell = sheet.cell(index, column)
            assert cell.data_type == "n" and cell.value == expected, "Coupon cannot be used in Excel calculations"

        assert sheet.cell(3, column).value is None, "Missing coupon became a payment"

    finally:
        workbook.close()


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


def _InstrumentCard(bond_api):
    """Render a supplied card with independently recorded listing and market evidence."""

    broker, responses = bond_api
    broker.infoFile = broker.calendarFile = None
    broker._CollectBond = partial(broker._CollectBond, settlement=_SETTLEMENT, assume_entitled=True)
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

    return broker, instrument


def test_CardUsesOneSuppliedPrincipalAndAccrual(bond_api):
    """A later catalogue revision cannot silently replace the terms shown in a supplied card."""

    broker, instrument = _InstrumentCard(bond_api)
    instrument.update(nominal={"currency": "rub", **_Quote("700")}, aciValue={"currency": "rub", **_Quote("0")})
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    expected = 100 * ((Decimal("740.64") / Decimal("694.54")) ** (Decimal(365) / 50) - 1)
    assert "694.54 rub" in text and f"{expected:.4f}%" in text, "Cash conversion and YTM used different terms"
    assert broker.SendAPIRequest.call_count == 2, "A supplied listing needs only the price and coupons"
    broker.SearchByFIGI.assert_not_called()
    instrument["nominal"]["currency"] = "usd"
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert "Unavailable (currency_mismatch)" in text and "694.54 usd" not in text, "USD par valued a RUB quote"


@pytest.mark.parametrize("status", [
    {}, None, {"error": "failed", "limitOrderAvailableFlag": True}, {"code": 13, "apiTradeAvailableFlag": True},
    {"hasNext": True, "marketOrderAvailableFlag": True}, {"nextCursor": "more", "limitOrderAvailableFlag": True},
    {"nextPageToken": "more", "apiTradeAvailableFlag": True}, {"limitOrderAvailableFlag": "true"},
])
def test_InvalidStatusCannotRestoreStalePermissions(bond_api, status):
    """Only explicit booleans from a successful, complete status read may describe order access."""

    broker, instrument = _InstrumentCard(bond_api)
    instrument.update(
        limitOrderAvailableFlag=True, marketOrderAvailableFlag=True, apiTradeAvailableFlag=True,
        perpetualFlag="false", otcFlag="false",
    )
    broker.RequestTradingStatus.return_value = status
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    fields = {
        parts[1].strip(): parts[2].strip() for line in text.splitlines()
        if len(parts := line.split("|")) == 4
    }

    for field in (
        "Limit orders allowed:", "Market orders allowed:", "API trade allowed:",
        "Perpetual bond:", "Over-the-counter (OTC) securities:",
    ):
        assert fields[field] == "N/A", f"Invalid or stale {field} reached the card"


def test_InstrumentReportDistinguishesRatesAndMissingTerms(bond_api):
    """Keep the rendered effective yield, unknown contractual rate and calendar distinct."""

    broker, instrument = _InstrumentCard(bond_api)
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert "Effective annual yield to maturity" in text and "14.3655%" in text, "Dated YTM did not reach the report"
    assert "Unavailable (unknown_contractual_rate)" in text, "Rounded coupons must not imply a contractual rate"
    assert "992.20 rub" in text, "A missing close must not erase the available last price"
    instrument["currentPrice"].update(closePrice=90, lastPrice=100)
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert "90% of nominal price (900.00 rub)" in text, "The supplied close was lost"
    assert "99.22% of nominal price (992.20 rub)" in text, "A second mark displaced the YTM price"
    assert "40.64 rub" in text and "2027-02-03" in text, "The payment calendar was lost"


@pytest.mark.parametrize(("field", "payload", "reason"), [
    ("nominal", None, "missing_principal"),
    ("nominal", {"error": "failed", "currency": "rub", **_Quote("1000")}, "missing_principal"),
    ("aciValue", {"error": "failed"}, "missing_accrual"),
])
def test_IncompleteBondCardKeepsUnavailableReason(bond_api, field, payload, reason):
    """Render absent and failed money observations without supplying a zero or trusting an error."""

    bond_api[1][_SHORT]["listing"][field] = payload
    broker, instrument = _InstrumentCard(bond_api)
    instrument.update(tradingStatus=8, realExchange=2)
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert f"Unavailable ({reason})" in text, "The unavailable valuation did not reach the report"
    assert "99.22% of nominal price" in text, "Missing money erased an independent percentage"
    assert ("992.20 rub" in text) == (field != "nominal"), "A failed nominal was used to convert a quote"


def test_InvalidMaturityKeepsBondReportAndCouponRequest(bond_api):
    """An invalid provider date cannot stop the report or enter the request window."""

    broker, instrument = _InstrumentCard(bond_api)
    instrument["maturityDate"] = 20270203
    requests_seen = []
    respond = broker.SendAPIRequest.side_effect

    def Capture(url, reqType):
        """Record the body at the real coupon request boundary."""

        requests_seen.append(json.loads(broker.body))

        return respond(url, reqType)

    broker.SendAPIRequest.side_effect = Capture
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert "Unavailable (unknown_maturity)" in text and "992.20 rub" in text
    assert "20270203" not in text
    assert requests_seen[-1]["to"] == "2099-12-31T23:59:59.000Z"


def test_AccountBoundCardCannotReadMarkets(bond_api):
    """Reject account-specific display inputs before any public read or output."""

    broker, instrument = _InstrumentCard(bond_api)
    instrument["brand"] = {"brokerAccountId": "other"}

    with pytest.raises(ValueError, match="account-scoped"):
        broker.ShowInstrumentInfo(iJSON=instrument, show=False)

    broker.RequestTradingStatus.assert_not_called()
    broker.SendAPIRequest.assert_not_called()


def test_BondStepAndFallbackKeepPercentageUnits(bond_api):
    """A ticket increment is in points. A display quote cannot provide an exchange rate."""

    bond_api[1][_SHORT]["listing"].update(step=0.001, currency="usd")
    broker, instrument = _InstrumentCard(bond_api)
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    assert "0.001% of nominal price" in text, "A percentage tick received a currency label"
    assert "99.22% of nominal price" in text and "992.20 rub" not in text, "An incompatible mark became cash"
    assert "Unavailable (currency_mismatch)" in text, "Unexplained currency mismatch"


def test_UnknownInstrumentFlagsAndEmptyDisplayBook(bond_api):
    """Missing or malformed flags cannot determine access, and an empty display book carries no prices."""

    broker, instrument = _InstrumentCard(bond_api)
    instrument.update(floatingCouponFlag=None, currentPrice={}, buyAvailableFlag="false")
    broker.RequestTradingStatus.return_value = {}
    text = broker.ShowInstrumentInfo(iJSON=instrument, show=False)
    fields = {
        parts[1].strip(): parts[2].strip() for line in text.splitlines()
        if len(parts := line.split("|")) == 4
    }
    assert fields["Buy operations allowed:"] == fields["Limit orders allowed:"] == "N/A", "Unknown access was inferred"
    assert fields["Floating coupon:"] == "N/A", "An unknown coupon type became a negative flag"
    assert fields["Amortization:"] == "No" and fields["Sale operations allowed:"] == "Yes", "Known flags changed"


@pytest.mark.parametrize("status", [
    {"figi": _LONG}, {"instrumentUid": "different"}, {"uid": "correct", "instrumentUid": "different"},
    {"extension": {"accountId": "other"}},
])
def test_TradingStatusCannotRedirectBondLookup(bond_api, status):
    """Keep a reference to one bond even if the status response supplies another identity."""

    broker, instrument = _InstrumentCard(bond_api)
    instrument["uid"] = "correct"
    broker.RequestTradingStatus.return_value.update(status)

    with pytest.raises(ValueError, match="different listing|account-scoped"):
        broker.ShowInstrumentInfo(iJSON=instrument, show=False)

    broker.SendAPIRequest.assert_not_called()


@pytest.mark.parametrize("aliases", [
    {"uid": "other"}, {"uid": "expected", "instrumentUid": "other"}, {"instrumentUid": None},
])
def test_OrderBookCannotSwitchAliases(bond_api, aliases):
    """An alternate or conflicting UID cannot validate a quote merely because its FIGI matches."""

    broker, responses = bond_api
    responses[_SHORT]["listing"]["instrumentUid"] = "expected"
    responses[_SHORT]["GetOrderBook"].update(aliases)
    row = broker.ExtendBondsData(_SHORT, settlement=_SETTLEMENT, assume_entitled=True).iloc[0]
    assert row["clean_price"] is None and row["yield_to_maturity_pct"] is None, "Conflicting UID price was used"
    assert row["next_coupon_amount"] == Decimal("40.64"), "Rejection of a quote erased independent evidence"


@pytest.mark.parametrize("source, marker, reason", [
    ("GetOrderBook", {"hasNext": True}, "missing_quote"),
    ("GetOrderBook", {"nextCursor": "more"}, "missing_quote"),
    ("GetOrderBook", {"isConsistent": False}, "missing_quote"),
    ("GetOrderBook", {"partial": True}, "missing_quote"),
    ("GetOrderBook", {"lastPriceTs": "invalid"}, "missing_quote"),
    ("GetOrderBook", {"orderbookTs": "2026-12-14T24:00:00Z"}, "missing_quote"),
    ("GetBondCoupons", {"isPartial": True}, "incomplete_coupon_schedule"),
    ("listing", {"maturityDate": "2027-02-02T24:00:00Z"}, "unknown_maturity"),
    ("listing", {"maturityDate": "2027-02-03X00:00:00Z"}, "unknown_maturity"),
    ("listing", {"maturityDate": "2027-02-03T00:00:00.1234567890Z"}, "unknown_maturity"),
])
def test_IncompleteEvidenceCannotYield(bond_api, source, marker, reason):
    """Keep independent observations without pricing partial pages or malformed redemption dates."""

    broker, responses = bond_api
    responses[_SHORT][source].update(marker)
    table = broker.ExtendBondsData([_SHORT, _LONG], settlement=_SETTLEMENT, assume_entitled=True)
    row = table.loc["SU26207RMFS9"]

    assert row["yield_to_maturity_pct"] is None and row["yield_to_maturity_pct_reason"] == reason, (
        "A partial observation or malformed maturity supplied a usable YTM"
    )
    assert table.loc["SU26232RMFS7", "yield_to_maturity_pct_status"] == "available", "Sibling bond was lost"

    if source == "GetOrderBook":
        assert row["clean_price"] is None and row["next_coupon_amount"] == Decimal("40.64"), "Wrong price scope"

    elif source == "GetBondCoupons":
        assert row["clean_price"] == Decimal("992.20") and row["calendar"], "Independent observations were lost"
        assert row["sumCoupons"] is None and row["sumLastCoupons"] is None, "A partial page supplied full totals"

    else:
        assert row["days_to_maturity"] is None, "Malformed maturity became a valid date"


@pytest.mark.parametrize(("source", "status", "headers", "reason"), [
    ("GetOrderBook", 206, {}, "missing_quote"),
    ("GetBondCoupons", 200, {"Content-Range": "bytes 0-152/500"}, "incomplete_coupon_schedule"),
])
def test_PartialHttpEvidenceCannotYield(bond_api, source, status, headers, reason):
    """HTTP completeness matters even when the JSON contains no continuation fields."""

    broker, responses = bond_api
    broker._cli_writes = None
    broker.exclude = []
    del broker.SendAPIRequest

    def Respond(url, send, body, request_options, throttle_method, operation):
        """Return ordinary bond JSON with the specified HTTP metadata."""

        method = url.rsplit("/", 1)[-1]
        listing = json.loads(body)["instrumentId"]
        partial = (listing, method) == (_SHORT, source)
        response = requests.Response()
        response.status_code = status if partial else 200
        response.headers.update(headers if partial else {})
        response._content = json.dumps(responses[listing][method]).encode()

        return response

    broker._SendWithRetry = Respond
    table = broker.ExtendBondsData([_SHORT, _LONG], settlement=_SETTLEMENT, assume_entitled=True)
    row = table.loc["SU26207RMFS9"]
    assert row["yield_to_maturity_pct"] is None and row["yield_to_maturity_pct_reason"] == reason
    assert row["calendar"] and table.loc["SU26232RMFS7", "yield_to_maturity_pct_status"] == "available"

    if source == "GetBondCoupons":
        assert row["clean_price"] == Decimal("992.20") and row["sumCoupons"] is None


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


def test_AnonymousBookCannotSupplyAnotherBondsPrice(bond_api, tmp_path):
    """Reject an unbound mark in the table and workbook while keeping eligible coupons."""

    broker, responses = bond_api
    broker.bondsXLSXFile = str(tmp_path / "unbound.xlsx")
    book = responses[_SHORT]["GetOrderBook"]
    del book["figi"]
    book["lastPrice"] = responses[_LONG]["GetOrderBook"]["lastPrice"]
    table = broker.ExtendBondsData([_SHORT, _LONG], xlsx=True, settlement=_SETTLEMENT, assume_entitled=True)
    row = table.loc["SU26207RMFS9"]
    assert row["clean_price"] is None and row["yield_to_maturity_pct"] is None, "Anonymous mark supplied a yield"
    assert row["yield_to_maturity_pct_reason"] == "missing_quote", "Unbound mark lost its unavailable reason"
    assert row["next_coupon_amount"] == Decimal("40.64"), "Independent coupon disappeared"
    assert table.loc["SU26232RMFS7", "clean_price"] == Decimal("942.77"), "The valid sibling mark disappeared"
    workbook = load_workbook(broker.bondsXLSXFile, data_only=True, read_only=True)

    try:
        headers, first, second = workbook["Extended bonds data"].values
        assert first[headers.index("yield_to_maturity_pct")] is None, "Workbook exposed an unsupported YTM"
        assert second[headers.index("yield_to_maturity_pct_status")] == "available", "Sibling lost its yield"

    finally:
        workbook.close()


def test_UidOnlyBookCanConfirmTheSelectedBond(bond_api):
    """A trusted catalogue alias can still bind the mark when the book omits FIGI."""

    broker, responses = bond_api
    source = responses[_SHORT]
    source["listing"]["uid"] = "bond-A"
    del source["GetOrderBook"]["figi"]
    source["GetOrderBook"]["instrumentUid"] = "bond-A"
    source["GetBondCoupons"]["events"][0]["instrumentUid"] = "bond-A"
    row = broker.ExtendBondsData(_SHORT, settlement=_SETTLEMENT, assume_entitled=True).iloc[0]
    assert abs(row["yield_to_maturity_pct"] - Decimal("14.3655045950")) <= Decimal("1e-8"), "Matching UID was lost"


@pytest.mark.parametrize("scope, aliases", [
    ("page", {"figi": _LONG}),
    ("page", {"instrumentUid": "different"}),
    ("event", {"uid": "different"}),
    ("event", {"uid": "expected", "instrumentUid": "different"}),
    ("event", {"instrumentUid": None}),
    ("book", {"instrumentUid": "different"}),
    ("listing", {"instrumentUid": "different"}),
])
def test_ConflictingCouponIdentityCannotSupplyIncome(bond_api, scope, aliases):
    """Reject an entire mixed calendar instead of moving a coupon to the wrong listing."""

    broker, responses = bond_api
    source = responses[_SHORT]
    page = source["GetBondCoupons"]

    if scope == "book":
        source["GetOrderBook"]["instrumentUid"] = "expected"
        page["events"][0].update(aliases)

    elif scope == "listing":
        source["listing"].update(uid="expected", **aliases)

    else:
        source["listing"]["uid"] = "expected"
        target = page if scope == "page" else page["events"][0]
        target.update(aliases)

    table = broker.ExtendBondsData([_SHORT, _LONG], settlement=_SETTLEMENT, assume_entitled=True)
    row = table.loc["SU26207RMFS9"]
    assert row["yield_to_maturity_pct"] is None, "A foreign coupon supplied the yield"
    assert row["yield_to_maturity_pct_reason"] == "invalid_coupon_schedule", "No reason for the rejected coupon"
    assert row["current_coupon_yield_pct"] is None and not row["calendar"], "Mixed cash appeared under one ticker"
    assert row["clean_price"] == (None if scope == "listing" else Decimal("992.20")), "Wrong price scope"
    assert table.loc["SU26232RMFS7", "yield_to_maturity_pct_status"] == "available", "Sibling lost its yield"


def test_OfflineBondReportSelectionAndScope(bond_api):
    """Reuse a full capture without touching a transport, including the no-match case."""

    broker, _ = bond_api
    row = _Listing()
    row["ratings"].append({**row["ratings"][0], "agencyName": "Another"})
    row["extra"] = "private extension"
    original = deepcopy(row)
    other = {"uid": "other", "ticker": "BND", "perpetualFlag": True, "ratings": []}
    catalogue = DecodeBonds(
        _CONFIG, BondCatalogue(include_all=True), {"instruments": [row, other, row]}, observed_at=_CAPTURE,
    )
    factory = Mock(side_effect=AssertionError("warm catalogue unexpectedly opened a transport"))
    report = ReadBondReport(_CONFIG, factory, catalogue=catalogue, predicate=lambda terms: terms.ticker == "BND")
    first, second = report.data["rows"]
    assert row == original and report.data["observed_at"] == _CAPTURE
    assert first["issueSize"] == 9007199254740993 and first["nominal"] == Decimal("800.000000001")
    assert len(first["ratings"]) == 2 and first["ratings"][1]["agencyName"] == "Another"
    assert first["apiTradeAvailableFlag"] is True and first["sellAvailableFlag"] is False
    assert second["riskLevel"] == "Unknown" and second["risk_quality"] == "missing" and second["ratings"] == ()
    assert second["perpetualFlag"] and second["maturityDate"] is None
    table = BondTable(report)
    assert list(table.index) == [("instrument_uid", "uid-A"), ("instrument_uid", "other")]
    table.iloc[0]["ratings"].clear()
    assert len(first["ratings"]) == 2
    for format in ("json", "yaml", "xml"):
        encoded = RenderBondReport(report, format)
        assert not any(name in encoded for name in ("test-for-A", "dlongClient", "private extension", "client-A"))
        assert LoadBondReport(encoded, format=format) == report

    private = ReadBondReport(_CONFIG, catalogue=catalogue, client_scope=_CONFIG.account, instruments="figi-A")
    scoped, = private.data["rows"]
    assert row.keys() - {"extra"} <= scoped.keys()
    assert scoped["requiredTests"] == ("test-for-A",) and scoped["dlongClient"] == Decimal("0.4")
    with pytest.raises(ValueError):
        RenderBondReport(private, "json")
    with pytest.raises(ValueError):
        ReadBondReport(_CONFIG, factory, catalogue=catalogue, client_scope=object())
    empty = ReadBondReport(_CONFIG, factory, catalogue=catalogue, groups=("detail",), instruments=())
    assert broker.CreateBondsCalendar(broker.ExtendBondsData(empty)) is None
    broker.SendAPIRequest.assert_not_called()
    factory.assert_not_called()


def test_OnlySelectedBondDetailsAndSharedAsset():
    """Read ALL once, collect each selected UID once and retain good siblings after bad replies."""

    first = _Listing()
    second = {**first, "uid": "uid-B", "figi": "figi-B"}
    recorder = Recorder(
        {"instruments": [first, {}, second, first, {"uid": "skip"}]},
        {"instrument": second}, {"asset": {"uid": "asset", "security": {"bond": {"borrowName": "Issuer"}}}},
        {"instrument": {**second, "name": "Detail B"}},
    )
    report = ReadBondReport(
        _CONFIG, lambda _: recorder, selection=BondCatalogue(include_all=True), groups=("detail", "asset"),
        instruments=["uid-A", "figi-A", "uid-B", "uid-B"], predicate=lambda bond: bond.ticker == "BND",
    )
    a, b = report.data["rows"]
    assert a["errors"]["detail"] == "unavailable_detail" and a["uid"] == "uid-A"
    assert b["name"] == "Detail B" and b["asset"] is not None and b["asset"] == a["asset"]
    assert LoadBondReport(RenderBondReport(report, "json")) == report
    assert report.data["issues"][0]["index"] == 1
    assert [url.split("/")[-1] for url, _ in recorder.calls] == ["Bonds", "BondBy", "GetAssetBy", "BondBy"]
    assert recorder.calls[0][1] == {"instrumentStatus": "INSTRUMENT_STATUS_ALL"}
    assert [body["id"] for _, body in recorder.calls[1:]] == ["uid-A", "asset", "uid-B"]
    assert recorder.closed == 1


def test_ConflictingCatalogueAliasesKeepIndependentListings():
    """Skip contradictory UID rows before detail reads and keep the original issue indexes."""

    first = _Listing()
    conflict = {**first, "figi": "figi-B"}
    valid = {**first, "uid": "uid-C", "figi": "figi-C"}
    recorder = Recorder({"instruments": [first, {}, conflict, first, valid]}, {"instrument": valid})

    report = ReadBondReport(_CONFIG, lambda _: recorder, groups=("detail",))

    row, = report.data["rows"]
    assert row["instrument_id"] == "uid-C", "An ambiguous alias hid an independent listing"
    assert [(issue["index"], issue["reason"]) for issue in report.data["issues"]] == [
        (0, "conflicting_listing_aliases"), (1, "invalid_listing"),
        (2, "conflicting_listing_aliases"), (3, "conflicting_listing_aliases"),
    ], "Rejected listings lost their original source indexes"
    assert len(recorder.calls) == 2 and recorder.calls[1][1]["id"] == "uid-C", (
        "An ambiguous listing reached a detail read"
    )
    assert LoadBondReport(RenderBondReport(report, "json")) == report, "Listing issues did not survive replay"


def test_TypedBondReportKeepsExactListingsWithSharedFIGI():
    figi = "figi-shared"
    first = _Bond(figi, "BND", "fixture-isin", "99", "0", "2", ["2026-08-05", "2027-02-03"])
    second = _Bond(figi, "BND", "fixture-isin", "98", "0", "3", ["2026-08-05", "2027-02-03"])
    for data, uid, board, lot in ((first, "first-uid", "TQCB", 10), (second, "second-uid", "TQOY", 1)):
        data["listing"].update(uid=uid, classCode=board, lot=lot)
        data["GetOrderBook"]["instrumentUid"] = uid
    recorder = Recorder(
        {"instruments": [first["listing"], second["listing"], first["listing"]]},
        first["GetOrderBook"], first["GetBondCoupons"], second["GetOrderBook"], second["GetBondCoupons"],
    )

    report = ReadBondReport(
        _CONFIG, lambda _: recorder, instruments=["first-uid", "second-uid"], groups=("market", "coupons"),
        settlement=_SETTLEMENT,
    )

    assert [body["instrumentId"] for _, body in recorder.calls[1:]] == ["first-uid"] * 2 + ["second-uid"] * 2
    assert [url.rsplit("/", 1)[-1] for url, _ in recorder.calls] == [
        "Bonds", "GetOrderBook", "GetBondCoupons", "GetOrderBook", "GetBondCoupons",
    ]
    assert [(row["instrument_id"], row["figi"], row["lot"], row["lastPrice"], row["calendar"][0]["payOneBond"])
            for row in report.data["rows"]] == [
        ("first-uid", figi, 10, Decimal(990), Decimal(2)),
        ("second-uid", figi, 1, Decimal(980), Decimal(3)),
    ]
    assert report.data["issues"] == () and recorder.closed == 1
    assert LoadBondReport(RenderBondReport(report, "json")) == report


@pytest.mark.parametrize("foreign", [{"provider": "another-broker"}, {"environment": "live"}])
def test_ForeignBondReportEvidenceDoesNotEnterTheSnapshot(foreign):
    """Reject foreign scopes before enrichment and keep unrelated selected listings."""

    a = {"figi": "a", "nominal": {"currency": "rub", **_Quote("750")}, "currency": "rub"}
    b = {**a, "figi": "b"}
    recorder = Recorder({"instruments": [a], **foreign})

    with pytest.raises(ValueError, match="session"):
        ReadBondReport(_CONFIG, lambda _: recorder, groups=("market",))

    assert len(recorder.calls) == recorder.closed == 1, "A foreign catalogue triggered enrichment"

    recorder = Recorder({"instruments": [{**a, **foreign}, b]}, {"figi": "b", "lastPrice": _Quote("98")})
    report = ReadBondReport(_CONFIG, lambda _: recorder, groups=("market",))
    row, = report.data["rows"]
    assert row["instrument_id"] == "b" and row["lastPrice"] == Decimal(735)
    assert [body.get("instrumentId") for _, body in recorder.calls] == [None, "b"]
    assert report.data["issues"] == ({"index": 0, "reason": "invalid_listing"},)

    recorder = Recorder(
        {"instruments": [a, b]}, {"figi": "a", "lastPrice": {**_Quote("96"), **foreign}},
        {"figi": "b", "lastPrice": _Quote("98")},
    )
    report = ReadBondReport(_CONFIG, lambda _: recorder, groups=("market",))
    bad, good = report.data["rows"]
    assert bad["lastPrice"] is None and bad["errors"]["market"] == "unavailable_market"
    assert good["lastPrice"] == Decimal(735), "The foreign quote hid an independent market observation"
    assert len(recorder.calls) == 3 and recorder.closed == 1


def test_ExactBondBookAndUnavailableQuotes():
    """No clean cash is inferred for an empty side, a missing quote or a foreign nominal."""

    listing = {"figi": "a", "nominal": {"currency": "rub", **_Quote("750")}, "currency": "rub"}
    book = {
        "figi": "a", "bids": [{"price": _Quote("98.2")}], "asks": [{"price": _Quote("98.8")}],
        "lastPrice": _Quote("98.7"), "closePrice": _Quote("97"), "limitDown": _Quote("90"), "limitUp": _Quote("110"),
    }
    recorder = Recorder(
        {"instruments": [listing, {**listing, "figi": "b", "currency": "usd"}, {**listing, "figi": "c"}]},
        book, {**book, "figi": "b"}, {"figi": "c", "asks": [], "bids": []},
    )
    report = ReadBondReport(_CONFIG, lambda _: recorder, groups=("market",))
    a, b, c = report.data["rows"]
    for field, points in (
        ("bid", "98.2"), ("ask", "98.8"), ("lastPrice", "98.7"), ("closePrice", "97"),
        ("limitDown", "90"), ("limitUp", "110"),
    ):
        assert a[field + "Percent"] == Decimal(points) and a[field] == Decimal(points) * Decimal("7.5")
        assert a[field + "Currency"] == "RUB" and a[field + "_reason"] is None
        assert b[field + "Currency"] is None and b[field] is None and b[field + "_reason"] == "currency_mismatch"
        assert c[field] is None and c[field + "_reason"] == "missing_quote"
    assert len(recorder.calls) == 4 and recorder.closed == 1


def test_PublicBondReplayParity(bond_api, tmp_path, monkeypatch):
    """Render one capture in every supported format and replay it through the public CLI."""

    broker, records = bond_api
    before = deepcopy(records)
    recorder = Recorder(
        {"instruments": [records[_SHORT]["listing"], records[_LONG]["listing"]]},
        records[_SHORT]["GetOrderBook"], records[_SHORT]["GetBondCoupons"],
        records[_LONG]["GetOrderBook"], records[_LONG]["GetBondCoupons"],
    )
    report = ReadBondReport(
        _CONFIG, lambda _: recorder, groups=("pricing",), settlement=_SETTLEMENT, assume_entitled=True,
    )
    assert [url.split("/")[-1] for url, _ in recorder.calls] == ["Bonds", "GetOrderBook", "GetBondCoupons",
                                                               "GetOrderBook", "GetBondCoupons"]
    broker.bondsXLSXFile = str(tmp_path / "report.xlsx")
    table = broker.ExtendBondsData(report, xlsx=True)
    assert len(broker.CreateBondsCalendar(table)) == 3
    for figi, clean, expected in ((_SHORT, "992.20", "14.3655045950"), (_LONG, "942.77", "14.1580453087")):
        row = table.loc[("figi", figi)]
        assert row["clean_price"] == Decimal(clean) and row["lastPrice"] == row["clean_price"]
        assert abs(row["yield_to_maturity_pct"] - Decimal(expected)) <= Decimal("1e-8")
    workbook = load_workbook(broker.bondsXLSXFile, read_only=True)
    try:
        cells = dict(workbook["Report"].values)
        assert cells["rows[0].clean_price"] == str(report.data["rows"][0]["clean_price"])
    finally:
        workbook.close()

    for format in ("console", "markdown", "html", "csv", "xlsx", "json", "yaml", "xml"):
        rendered = RenderBondReport(report, format)
        assert rendered == RenderBondReport(report, format)
        if format in ("json", "yaml", "xml"):
            assert LoadBondReport(rendered, format=format) == report
    source, target = tmp_path / "capture.json", tmp_path / "one.json"
    source.write_text(RenderBondReport(report, "json"), encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "bonds", str(source), "--instrument-id", _SHORT,
                                      "--format", "json", "--output", str(target)])
    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()
    assert result.value.code == 0
    one = LoadBondReport(target.read_text(encoding="utf-8"))
    assert one.data["rows"] == (report.data["rows"][0],)
    assert broker.ShowInstrumentInfo(one, show=False) == RenderBondReport(one, "markdown")
    assert len(recorder.calls) == 5 and recorder.closed == 1 and before == records
    broker.SendAPIRequest.assert_not_called()


def test_LegacyBondSelectionRestored(bond_api):
    """Preserve the current search and request context on success and a failed lookup."""

    broker, records = bond_api
    broker.figi, broker.ticker, broker.body = "ORIGINAL", "CHOSEN", "pending"
    broker.ExtendBondsData(_SHORT)
    assert (broker.figi, broker.ticker, broker.body) == ("ORIGINAL", "CHOSEN", "pending")
    records[_SHORT]["listing"]["accountId"] = "other"
    with pytest.raises(ValueError):
        broker.ExtendBondsData(_SHORT)
    assert (broker.figi, broker.ticker, broker.body) == ("ORIGINAL", "CHOSEN", "pending")


@pytest.mark.parametrize("injection", [
    "private", "renamed", "private_marker", "top_level", "row_account", "rating", "cash", "issues", "extensions",
])
def test_BondReplayRejectsHiddenAccountTerms(injection, tmp_path, monkeypatch, capsys):
    """Stop a renamed private projection and nested fields before rendering even an unrelated row."""

    catalogue = DecodeBonds(
        _CONFIG, BondCatalogue(), {"instruments": [{"uid": "safe"}, _Listing()]}, observed_at=_CAPTURE,
    )
    public = ReadBondReport(_CONFIG, catalogue=catalogue)
    private = ReadBondReport(_CONFIG, catalogue=catalogue, client_scope=_CONFIG.account)
    first, other = public.data["rows"]
    data = dict(public.data)
    secret = "unpublished-test-data"
    name = "bond_report"
    extensions = None
    if injection == "private":
        name, data = private.name, dict(private.data)
    elif injection == "renamed":
        data = {key: value for key, value in private.data.items() if key != "account_id"}
    elif injection == "top_level":
        data["unexpected"] = {"client_long": secret}
    elif injection == "issues":
        data["issues"] = [{"index": 1, "reason": {"account_id": secret}}]
    elif injection == "extensions":
        extensions = {"t-invest": {"account_id": secret}}
    else:
        replacement = {
            "private_marker": {"client_terms_reason": None},
            "row_account": {"account_id": secret},
            "rating": {"ratings": [{"agencyName": "Agency", "requiredTests": [secret]}]},
            "cash": {"nominal": {"client_long": secret}},
        }[injection]
        data["rows"] = (first, {**other, **replacement})

    report = Projection(name, data)
    if not extensions:
        with pytest.raises(ValueError):
            BondTable(report)
        with pytest.raises(ValueError):
            RenderBondReport(report, "xlsx", instrument_id="safe")
        with pytest.raises(ValueError):
            Renderers(SerializeProjection).Render(report, "html")

    encoded = SerializeProjection(name, report.data, extensions=extensions)
    with pytest.raises(ValueError):
        LoadBondReport(encoded)
    path, target = tmp_path / "source.json", tmp_path / "output.json"
    path.write_text(encoded, encoding="utf-8")
    target.write_text("unchanged", encoding="utf-8")
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "bonds", str(path), "--instrument-id", "safe",
                                      "--format", "json", "--output", str(target)])
    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()
    output = capsys.readouterr()
    assert result.value.code == 8 and output.err.startswith("8 PLATFORM_INVALID_DATA ")
    assert not output.out and not any(token in output.err for token in (secret, "client-A", "test-for-A"))
    assert target.read_text(encoding="utf-8") == "unchanged"


@pytest.mark.parametrize(("arguments", "code", "symbol"), [
    (["--unknown-option"], 2, "PLATFORM_USAGE"),
    (["--format", "xlsx"], 2, "PLATFORM_USAGE"),
    ([], 9, "PLATFORM_IO_ERROR"),
])
def test_BondCommandFailures(arguments, code, symbol, tmp_path, monkeypatch, capsys):
    """Keep usage and missing-file failures distinct while protecting paths and input values."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "bonds", str(tmp_path / "private-path.json"), *arguments])
    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()
    output = capsys.readouterr()
    assert result.value.code == code and output.err.startswith(f"{code} {symbol} ")
    assert not output.out and "private-path" not in output.err and "--unknown-option" not in output.err


def test_PublicBondPaymentAndAccrualTotals(bond_api):
    """Preserve both future coupons and the current accrual in the public table and calendar."""

    broker, responses = bond_api
    data = responses[_LONG]
    data["listing"]["aciValue"] = {"currency": "rub", **_Quote("0.004")}
    events = data["GetBondCoupons"]["events"]

    for event, amount in zip(events, ("0.357", "0.345"), strict=True):
        event["payOneBond"] = {"currency": "rub", **_Quote(amount)}

    table = broker.ExtendBondsData(_LONG, settlement=date(2026, 12, 15), assume_entitled=True)
    row = table.iloc[0]
    assert row["sumCoupons"] == row["sumLastCoupons"] == Decimal("0.702")
    assert row["lastPayments"] == Decimal("0.698")
    assert row["dirty_price"] == row["clean_price"] + Decimal("0.004")
    assert sum(broker.CreateBondsCalendar(table)["payOneBond"]) == Decimal("0.702")


def _CurrencySchedule(known: int, unknown: int) -> dict[str, dict]:
    """Generate synthetic consecutive coupons with a record date before each payment."""

    dates = [date(2022, 1, 1) + timedelta(days=182 * number) for number in range(known + unknown + 1)]
    case = _Bond(
        _CURRENCY_FIGI, _CURRENCY_TICKER, "FIXTURE-ISIN", "99.50", "1.25", "29.92",
        [day.isoformat() for day in dates],
    )
    case["listing"]["placementDate"] = f"{dates[0]}T00:00:00Z"

    for index, event in enumerate(case["GetBondCoupons"]["events"]):
        event["fixDate"] = f"{dates[index + 1] - timedelta(days=1)}T00:00:00Z"

        if index >= known:
            event["payOneBond"] = {"currency": "", "units": "0", "nano": 0}

    return case


def _CalendarValues(report: str) -> list[tuple[str, str, str]]:
    """Read the public report's payment date, coupon number and value for the fixture listing."""

    rows = (
        line.strip("|").split("|") for line in report.splitlines() if line.startswith("|") and _CURRENCY_FIGI in line
    )

    return [(row[1].strip(), row[4].strip(), row[5].strip()) for row in rows]


@pytest.mark.parametrize(("known", "unknown"), [(8, 39), (40, 0), (0, 11)], ids=["mixed", "all-known", "all-unknown"])
def test_PublicCouponCalendarKeepsUndisclosedPayments(bond_api, tmp_path: Path, known: int, unknown: int) -> None:
    """Make the dates and known cash available through the SDK table and saved report."""

    broker, responses = bond_api
    case = _CurrencySchedule(known, unknown)
    responses[_CURRENCY_FIGI] = case
    events = case["GetBondCoupons"]["events"]
    target = tmp_path / "coupons.md"
    broker.calendarFile = str(target)
    broker.useHTMLReports = False
    table = broker.ExtendBondsData(_CURRENCY_FIGI, settlement=_CURRENCY_SETTLEMENT)
    row = table.iloc[0]
    calendar = broker.CreateBondsCalendar(table)

    assert calendar is not None, "Missing currency erased the entire calendar"
    assert list(calendar["couponDate"]) == [event["couponDate"] for event in events], "Payment dates changed"
    assert list(calendar["payOneBond"]) == [Decimal("29.92")] * known + [None] * unknown, "Scheduled cash changed"
    assert list(calendar["payCurrency"]) == ["rub"] * known + [""] * unknown, "Report inferred a coupon currency"

    if unknown:
        assert row["schedule_reason"] == "unknown_coupon_amount", "Undisclosed cash lost its explanation"

        for field in ("sumCoupons", "sumLastCoupons", "lastPayments", "yield_to_maturity_pct"):
            assert row[field] is None, f"Undisclosed cash produced {field}"

    else:
        assert row["sumCoupons"] == Decimal("1196.80"), "Known coupons did not sum to their exact total"
        assert row["yield_to_maturity_pct_status"] == "available", "Complete fixed cash flows lost their yield"

    report = broker.ShowBondsCalendar(table)
    assert target.read_text(encoding="utf-8") == report, "The saved SDK report differs from the returned report"
    assert _CalendarValues(report) == [
        (event["couponDate"][:10], event["couponNumber"], value)
        for event, value in zip(events, ["29.92 rub"] * known + ["N/A"] * unknown, strict=True)
    ], "The calendar report changed a date or payment"


@pytest.mark.parametrize(("schedule", "expected"), [
    ("mixed", 0), ("empty", 0), ("malformed", 68), ("foreign-empty", 68), ("partial-empty", 68),
])
def test_SandboxCalendarReportsCouponEvidence(
    schedule: str, expected: int, monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
) -> None:
    """Exercise the parsed sandbox command through the HTTP boundary and default report file."""

    case = _CurrencySchedule(8, 39)
    listing = case["listing"]
    events = case["GetBondCoupons"]["events"]
    reply: dict[str, object] = {"events": [] if schedule.endswith("empty") else events}

    if schedule == "malformed":
        events[-1]["payOneBond"]["units"] = "invalid"

    elif schedule == "foreign-empty":
        reply["figi"] = "FOREIGN-COUPONS-FIGI"

    elif schedule == "partial-empty":
        reply["hasNext"] = True

    catalogue = {kind: {} for kind in TKSBrokerAPI.TKS_INSTRUMENTS}
    catalogue["Bonds"][_CURRENCY_TICKER] = listing
    WriteCatalogueCache(tmp_path / "dump.sandbox.json", catalogue)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    monkeypatch.setattr(UniLogger.streamHandler, "stream", sys.stdout)
    _FreezeBondClock(monkeypatch, f"{_CURRENCY_SETTLEMENT}T00:00:00Z")
    captured = _Record(monkeypatch, case["GetOrderBook"], reply)
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--token", "fixture", "--calendar", _CURRENCY_TICKER])

    with pytest.raises(SystemExit) as result:
        TKSBrokerAPI.Main()

    output = capsys.readouterr()
    assert [request.url for request in captured] == [
        f"{TKSBrokerAPI.TKS_SANDBOX_REST_URL}/tinkoff.public.invest.api.contract.v1.{route}"
        for route in ("MarketDataService/GetOrderBook", "InstrumentsService/GetBondCoupons")
    ], "The CLI did not receive the fixture on the requested sandbox route"
    assert json.loads(captured[-1].body) == {
        "instrumentId": _CURRENCY_FIGI, "from": listing["placementDate"], "to": listing["maturityDate"],
    }, "The CLI read a different listing or date range"
    assert result.value.code == expected, "The CLI reported the wrong status for the coupon schedule"
    target = tmp_path / "calendar.md"

    if schedule == "mixed":
        values = [
            (event["couponDate"][:10], event["couponNumber"], "29.92 rub" if index < 8 else "N/A")
            for index, event in enumerate(events)
        ]
        assert target.is_file(), "The CLI did not save its calendar file"
        assert _CalendarValues(output.out) == values and not output.err, "The console lost scheduled payments"
        assert _CalendarValues(target.read_text(encoding="utf-8")) == values, "The saved report lost scheduled payments"

    elif schedule == "empty":
        assert "no data" in output.out.lower() and not output.err, "The CLI silently accepted an empty calendar"
        assert not target.exists(), "An empty schedule created a calendar file"

    else:
        assert output.err.startswith("68 CONNECTOR_INVALID_RESPONSE "), "Invalid schedule diagnostics are missing"
        assert not target.exists(), "A malformed schedule created a calendar file"
