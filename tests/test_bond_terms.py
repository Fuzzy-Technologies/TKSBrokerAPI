"""Check scoped bond evidence with independent offline wire and domain controls."""

import json
from dataclasses import FrozenInstanceError, replace
from datetime import UTC, datetime, timedelta
from decimal import localcontext
from unittest.mock import Mock

import pytest

from tksbrokerapi.connectors.bonds import (
    LIST_BONDS, READ_BOND_ASSET, BondCatalogue, BondSnapshot, ReadBondAsset, ReadBonds,
)
from tksbrokerapi.connectors.contract import (
    AccountRef, ConnectorSession, Environment, InstrumentRef, NativeIdentifier, SessionConfig, UnsupportedOperation,
)
from tksbrokerapi.connectors.tinvest.bonds import DecodeBondAsset, DecodeBonds, OpenTInvestBonds
from tksbrokerapi.domain.bonds import AgencyRating, BondAsset, BondTerms, Brand, BrokerRisk, MarginTerms, RiskQuality
from tksbrokerapi.domain.money import Money, Quotation

_CAPTURE = datetime(2026, 12, 14, 21, 45, tzinfo=UTC)
_DAY = datetime(2026, 12, 1, tzinfo=UTC)
_CONFIG = SessionConfig(AccountRef("t-invest", Environment.SANDBOX, "client-A"), "https://example.test/rest")
_UID = InstrumentRef("t-invest", NativeIdentifier("instrument_uid", "uid-A"))
_FIGI = InstrumentRef("t-invest", NativeIdentifier("figi", "figi-A"))
_PREFIX = "https://example.test/rest/tinkoff.public.invest.api.contract.v1.InstrumentsService/"


def _Quote(units: int, nano: int = 0) -> dict:
    """Encode the test fixture without relying on the production converter."""

    return {"units": str(units), "nano": nano}


def _Money(units: int, nano: int = 0, currency: str = "rub") -> dict:
    """Set independent settlement and face currencies in cross-currency controls."""

    return {**_Quote(units, nano), "currency": currency}


def _Listing() -> dict:
    """All 61 documented fields, including false, zero, divergent currencies and long counts."""

    return {
        "uid": "uid-A", "figi": "figi-A", "ticker": "BND", "isin": "TEST", "name": "Sample",
        "classCode": "BOARD", "positionUid": "position", "assetUid": "asset", "exchange": "VENUE",
        "realExchange": "REAL_EXCHANGE_MOEX",
        "brand": {"logoName": "brand", "logoBaseColor": "#123", "textColor": "#456"},
        "bondType": "BOND_TYPE_FUTURE_CODE", "issueKind": "documentary", "stateRegDate": "2021-01-02T00:00:00Z",
        "placementDate": "2021-01-03T00:00:00Z", "placementPrice": _Money(971),
        "issueSize": "9007199254740993", "issueSizePlan": "9223372036854775807",
        "maturityDate": "2032-01-04T00:00:00Z", "callDate": "2031-02-01T00:00:00Z",
        "currency": "rub", "initialNominal": _Money(1000, currency="usd"), "nominal": _Money(800, 1, "usd"),
        "indexedNominalFlag": False, "amortizationFlag": True, "perpetualFlag": False,
        "aciValue": _Money(0), "couponQuantityPerYear": 2, "floatingCouponFlag": True,
        "baseTypeName": "reference", "rateSpreadPct": _Quote(-1, -3),
        "riskLevel": "RISK_LEVEL_MODERATE",
        "ratings": [{
            "agencyName": "Test Agency", "ratingLevel": "AAA(Local)", "ratingDate": "2026-12-01T03:00:00+03:00",
            "forecast": "Stable", "isUnderWatch": False, "pressReleaseLink": "https://example.test/announcement",
        }],
        "liquidityFlag": True, "subordinatedFlag": False, "countryOfRisk": "RU", "countryOfRiskName": "Russia",
        "sector": "transport", "requiredTests": ["test-for-A"], "forIisFlag": True, "forQualInvestorFlag": False,
        "blockedTcaFlag": True, "weekendFlag": False, "otcFlag": True, "lot": 10,
        "minPriceIncrement": _Quote(0, 1), "tradingStatus": 8, "buyAvailableFlag": True,
        "sellAvailableFlag": False, "apiTradeAvailableFlag": True, "shortEnabledFlag": False,
        "first1minCandleDate": "2021-01-06T00:00:00Z", "first1dayCandleDate": "2021-01-05T00:00:00Z",
        "klong": _Quote(2), "kshort": _Quote(1), "dlong": _Quote(0, 490000000), "dshort": _Quote(0, 510000000),
        "dlongMin": _Quote(0, 300000000), "dshortMin": _Quote(0, 350000000),
        "dlongClient": _Quote(0, 400000000), "dshortClient": _Quote(0, 450000000),
    }


def _Expected() -> BondTerms:
    """Expected normalized values, including all eight independent margin terms."""

    return BondTerms(
        instrument=replace(_UID, aliases=(_FIGI.primary,)),
        ticker="BND", isin="TEST", name="Sample", class_code="BOARD",
        position_id="position", asset_id="asset", exchange="VENUE", settlement_exchange="REAL_EXCHANGE_MOEX",
        brand=Brand("brand", "#123", "#456"), bond_type="BOND_TYPE_FUTURE_CODE", issue_kind="documentary",
        registration_date=datetime(2021, 1, 2, tzinfo=UTC), placement_date=datetime(2021, 1, 3, tzinfo=UTC),
        placement_price=Money(971, "RUB"), issue_size=9007199254740993, planned_issue_size=9223372036854775807,
        maturity_date=datetime(2032, 1, 4, tzinfo=UTC), call_date=datetime(2031, 2, 1, tzinfo=UTC),
        settlement_currency="RUB", initial_nominal=Money(1000, "USD"), nominal=Money("800.000000001", "USD"),
        indexed_nominal=False, amortizing=True, perpetual=False, accrued_interest=Money(0, "RUB"),
        coupons_per_year=2, floating_coupon=True, base_type_name="reference", rate_spread=Quotation("-1.000000003", "percent"),
        risk_level=BrokerRisk.MODERATE, risk_quality=RiskQuality.REPORTED,
        ratings=(AgencyRating("Test Agency", "AAA(Local)", _DAY, "Stable", False, "https://example.test/announcement"),),
        liquidity_flag=True, subordinated=False, country_of_risk="RU", country_of_risk_name="Russia",
        sector="transport", required_tests=("test-for-A",), individual_savings_account=True, qualified_only=False,
        blocked_tca=True, weekend=False, otc=True, lot_size=10, tick=Quotation("0.000000001", "percent"),
        trading_status=8, buy_available=True, sell_available=False, api_trade_available=True, short_enabled=False,
        first_minute_candle=datetime(2021, 1, 6, tzinfo=UTC), first_daily_candle=datetime(2021, 1, 5, tzinfo=UTC),
        margin=MarginTerms(
            Quotation(2, "coefficient"), Quotation(1, "coefficient"),
            Quotation("0.49", "ratio"), Quotation("0.51", "ratio"), Quotation("0.30", "ratio"),
            Quotation("0.35", "ratio"), Quotation("0.40", "ratio"), Quotation("0.45", "ratio"),
        ),
    )


class Recorder:
    """Record all attempted dispatches, including unexpected operations."""

    def __init__(self, *payloads: dict):
        """Use a finite sequence of independent REST replies."""

        self.payloads = iter(payloads)
        self.calls = []
        self.closed = 0

    def Post(self, url, body):
        """Fail on any extra network attempt."""

        self.calls.append((url, body))

        return next(self.payloads)

    def Close(self):
        """Count releases of the transport owned by the session."""

        self.closed += 1


def test_AllFieldsAndSelectedReads():
    """Fetch exact terms by UID after proving a FIGI selects one listing."""

    row = _Listing()
    assert len(row) == 61, "Update the independent fixture when the Bond schema changes"
    recorder = Recorder(
        {"instruments": [row, {"uid": "other", "ticker": "BND"}]}, {"instrument": row},
        {"instruments": [row]}, {"instrument": row},
        {"asset": {"uid": "asset", "type": "ASSET_TYPE_SECURITY", "security": {"type": "bond", "bond": {
            "currentNominal": _Quote(750), "nominal": _Quote(1000), "nominalCurrency": "usd",
            "issueSize": _Quote(1000000), "issueSizePlan": _Quote(1000), "borrowName": "Issuer",
            "interestKind": "coupon", "issueKind": "documentary", "couponQuantityPerYear": 4,
            "indexedNominalFlag": False, "subordinatedFlag": True, "collateralFlag": False,
            "taxFreeFlag": True, "amortizationFlag": True, "floatingCouponFlag": False, "perpetualFlag": False,
            "maturityDate": "2032-01-04T00:00:00Z", "returnCondition": "conditional",
            "stateRegDate": "2021-01-02T00:00:00Z", "placementDate": "2021-01-03T00:00:00Z",
            "placementPrice": _Quote(988),
        }}}},
    )
    query = BondCatalogue(include_all=True, exchange="dealer")

    with OpenTInvestBonds(_CONFIG, lambda _: recorder) as session, localcontext() as context:
        context.prec = 3
        catalogue = ReadBonds(session, query)
        assert catalogue.account == _CONFIG.account and catalogue.observed_at.utcoffset() == timedelta(0)
        assert catalogue.effective_at is None and catalogue.source == "InstrumentsService/Bonds"
        other = InstrumentRef("t-invest", NativeIdentifier("instrument_uid", "other"))
        assert catalogue.rows == (_Expected(), BondTerms(instrument=other, ticker="BND"))
        assert ReadBonds(session, query, snapshot=catalogue) is catalogue
        assert len(recorder.calls) == 1, "a catalogue request must not trigger detail reads"
        selected, = (bond for bond in catalogue.rows if bond.ratings)
        detail = ReadBonds(session, selected.instrument)
        assert detail.source == "InstrumentsService/BondBy" and detail.rows == (_Expected(),)
        assert ReadBonds(session, selected.instrument, snapshot=detail) is detail
        figi_detail = ReadBonds(session, _FIGI)
        assert figi_detail.rows == detail.rows
        assert ReadBonds(session, _FIGI, snapshot=figi_detail) is figi_detail
        asset = ReadBondAsset(session, selected.asset_id)
        assert ReadBondAsset(session, selected.asset_id, snapshot=asset) is asset
        assert asset.source == "InstrumentsService/GetAssetBy"
        assert asset.rows == (BondAsset(
            asset_id="asset", borrower="Issuer", nominal_currency="USD",
            current_nominal=Quotation(750, "USD"), nominal=Quotation(1000, "USD"),
            issue_amount=Quotation(1000000, "issue_amount"), planned_issue_size=Quotation(1000, "securities"),
            issue_kind="documentary", interest_kind="coupon", coupons_per_year=4,
            indexed_nominal=False, subordinated=True, collateralized=False, tax_free_flag=True,
            amortizing=True, floating_coupon=False, perpetual=False, maturity_date=_Expected().maturity_date,
            return_condition="conditional", registration_date=_Expected().registration_date,
            placement_date=_Expected().placement_date, placement_price=Quotation(988, "placement_price"),
        ),)
        assert selected.nominal == Money("800.000000001", "USD"), "asset terms cannot overwrite listing terms"

    assert recorder.closed == 1 and recorder.calls == [
        (_PREFIX + "Bonds", {"instrumentStatus": "INSTRUMENT_STATUS_ALL", "instrumentExchange": "INSTRUMENT_EXCHANGE_DEALER"}),
        (_PREFIX + "BondBy", {"idType": "INSTRUMENT_ID_TYPE_UID", "id": "uid-A"}),
        (_PREFIX + "Bonds", {"instrumentStatus": "INSTRUMENT_STATUS_ALL"}),
        (_PREFIX + "BondBy", {"idType": "INSTRUMENT_ID_TYPE_UID", "id": "uid-A"}),
        (_PREFIX + "GetAssetBy", {"id": "asset"}),
    ]


def test_BondDetailRejectsSharedFIGIBeforeRequestingTerms():
    first = _Listing()
    sibling = dict(first, uid="uid-B", lot=1)
    responses = {_PREFIX + "Bonds": {"instruments": [first, sibling]}, _PREFIX + "BondBy": {"instrument": first}}
    recorder = Mock(spec_set=["Post", "Close"])
    recorder.Post.side_effect = lambda url, _: responses[url]

    with OpenTInvestBonds(_CONFIG, lambda _: recorder) as session, pytest.raises(ValueError):
        ReadBonds(session, _FIGI)

    recorder.Post.assert_called_once_with(_PREFIX + "Bonds", {"instrumentStatus": "INSTRUMENT_STATUS_ALL"})
    recorder.Close.assert_called_once_with()


@pytest.mark.parametrize(("wire", "level", "quality"), [
    ({"riskLevel": value}, expected, "reported")
    for value, expected in (
        (1, "Low"), ("RISK_LEVEL_LOW", "Low"), (2, "Moderate"), ("RISK_LEVEL_MODERATE", "Moderate"),
        (3, "High"), ("RISK_LEVEL_HIGH", "High"),
    )
] + [
    ({}, "Unknown", "missing"), ({"riskLevel": None}, "Unknown", "null"),
    ({"riskLevel": 0}, "Unknown", "unspecified"), ({"riskLevel": "RISK_LEVEL_UNSPECIFIED"}, "Unknown", "unspecified"),
    ({"riskLevel": 99}, "Unknown", "unrecognized"), ({"riskLevel": "NEW"}, "Unknown", "unrecognized"),
])
def test_BrokerRiskEvidence(wire, level, quality):
    """Distinguish unknown codes from omission, null and explicit unspecified."""

    payload = {"instrument": {"uid": "uid-A", **wire}}
    snapshot = DecodeBonds(_CONFIG, _UID, payload, observed_at=_CAPTURE)
    row, = snapshot.rows
    assert (row.risk_level.value, row.risk_quality.value) == (level, quality)
    assert row.ratings is None and row.accrued_interest is None and row.liquidity_flag is None
    assert row.margin == MarginTerms() and row.required_tests is None
    assert json.loads(dict(snapshot.extensions)["t-invest.bonds.v1"]) == payload


def test_AgencyRevisionsAndIndependentEvidence():
    """Preserve unfamiliar agency scales, conflicting revisions and evidence that disagrees."""

    wire = _Listing()
    wire["riskLevel"] = 3
    wire["ratings"] += [
        {"agencyName": "Other", "ratingLevel": "NewScale 1", "forecast": "Positive", "isUnderWatch": True},
        {"agencyName": "Test Agency", "ratingLevel": "D", "ratingDate": "2026-12-10T00:00:00Z",
         "forecast": "Negative", "newAttribute": {"notes": ["changed"]}},
    ]
    wire["futureAttribute"] = {"x": [1, False, None]}
    payload = {"instrument": wire}
    snapshot = DecodeBonds(_CONFIG, _UID, payload, observed_at=_CAPTURE)
    row, = snapshot.rows
    original = json.loads(dict(snapshot.extensions)["t-invest.bonds.v1"])
    assert original == payload and "test-for-A" not in repr(snapshot) and "client-A" not in repr(snapshot)
    wire["ratings"][2]["newAttribute"]["notes"].clear()
    wire["requiredTests"].clear()
    assert json.loads(dict(snapshot.extensions)["t-invest.bonds.v1"]) == original
    assert row.risk_level is BrokerRisk.HIGH and row.required_tests == ("test-for-A",)
    assert row.ratings[0] == _Expected().ratings[0] and row.ratings[0].is_under_watch is False
    assert row.ratings[1] == AgencyRating("Other", "NewScale 1", None, "Positive", True, None)
    assert row.ratings[2] == AgencyRating("Test Agency", "D", datetime(2026, 12, 10, tzinfo=UTC), "Negative", None, None)
    assert row.margin.client_long == Quotation("0.40", "ratio")

    with pytest.raises(FrozenInstanceError):
        row.ratings[0].forecast = "Positive"


@pytest.mark.parametrize(("isin", "amount", "maturity"), [
    ("RU000A0JS3W6", 29700000000, "2027-02-03"), ("RU000A1014N4", 11510000000, "2027-10-06"),
])
def test_DecemberOfzControls(isin, amount, maturity):
    """December 15 00:45 MSK controls use observed accrued interest and synthetic IDs."""

    units, nano = divmod(amount, 10**9)
    wire = {"uid": "uid-A", "isin": isin, "nominal": _Money(1000), "maturityDate": maturity + "T00:00:00Z",
            "riskLevel": "RISK_LEVEL_LOW", "ratings": [], "aciValue": _Money(units, nano)}
    snapshot = DecodeBonds(_CONFIG, _UID, {"instrument": wire}, observed_at=_CAPTURE)
    bond, = snapshot.rows
    assert bond.isin == isin and bond.risk_level is BrokerRisk.LOW and bond.ratings == ()
    assert bond.nominal == Money(1000, "RUB") and bond.accrued_interest == Money("29.70" if units == 29 else "11.51", "RUB")
    assert bond.maturity_date.date().isoformat() == maturity and snapshot.effective_at is None


def test_DatedPrincipalAndBookRemainIndependent():
    """Do not backfill a historical face value from current terms or use a liquidity flag as depth."""

    dated = DecodeBonds(
        _CONFIG, _UID, {"instrument": {"uid": "uid-A", "nominal": _Money(920, currency="usd")}},
        observed_at=_CAPTURE, effective_at=_DAY,
    )
    current = DecodeBonds(_CONFIG, _UID, {"instrument": _Listing()}, observed_at=_CAPTURE)
    thin_book = {"instrument": _UID.primary, "timestamp": _CAPTURE, "bid_units": 1, "ask_units": 0}
    assert current.rows[0].instrument.primary == thin_book["instrument"]
    assert current.rows[0].liquidity_flag and thin_book["bid_units"] < current.rows[0].lot_size
    assert dated.effective_at == _DAY and dated.observed_at == _CAPTURE
    assert dated.rows[0].nominal == Money(920, "USD")
    assert current.rows[0].nominal == Money("800.000000001", "USD")
    assert current.rows[0].initial_nominal == Money(1000, "USD")


def test_ScopeAndOptionalCapabilities():
    """Reject account, environment and query drift even if the cached listing matches."""

    recorder = Recorder({"instruments": [_Listing()]}, {"asset": {"uid": "asset"}})

    with OpenTInvestBonds(_CONFIG, lambda _: recorder) as session:
        snapshot = ReadBonds(session)
        missing = ReadBondAsset(session, "asset")
        assert missing.rows == (), "a missing supplement has no inferred asset terms"

        with pytest.raises(ValueError):
            ReadBonds(session, BondCatalogue(include_all=True), snapshot=snapshot)

        with pytest.raises(ValueError):
            ReadBonds(session, _UID, snapshot=snapshot)

        with pytest.raises(ValueError):
            ReadBondAsset(session, "other", snapshot=missing)

        with pytest.raises(ValueError):
            ReadBonds(session, BondCatalogue(exchange="not-supported"))

        with pytest.raises(ValueError):
            ReadBonds(session, replace(_UID, provider="another"))

        with pytest.raises(ValueError):
            ReadBonds(session, InstrumentRef("t-invest", NativeIdentifier("ticker", "AMBIGUOUS")))

    assert recorder.calls == [
        (_PREFIX + "Bonds", {"instrumentStatus": "INSTRUMENT_STATUS_BASE"}),
        (_PREFIX + "GetAssetBy", {"id": "asset"}),
    ]

    for account in (
        replace(_CONFIG.account, account_id="client-B"),
        replace(_CONFIG.account, environment=Environment.LIVE),
        replace(_CONFIG.account, provider="another"),
    ):
        with ConnectorSession(replace(_CONFIG, account=account), (LIST_BONDS.Bind(lambda _: snapshot),)) as other:
            with pytest.raises(ValueError, match="session"):
                ReadBonds(other, snapshot=snapshot)

            with pytest.raises(ValueError, match="session"):
                ReadBonds(other)

            with pytest.raises(ValueError, match="session"):
                ReadBondAsset(other, "asset", snapshot=missing)

    with ConnectorSession(_CONFIG, ()) as offline:
        assert ReadBonds(offline, snapshot=snapshot) is snapshot

        with pytest.raises(UnsupportedOperation):
            ReadBonds(offline)

        with pytest.raises(UnsupportedOperation):
            ReadBondAsset(offline, "asset")


def test_ProviderWithoutOptionalEvidence():
    """Run the same list workflow on a second provider with no detail or asset routes."""

    account = AccountRef("memory", Environment.SANDBOX, "local")
    reference = InstrumentRef("memory", NativeIdentifier("local", "A"))
    local = BondTerms(instrument=reference, nominal=Money(500, "EUR"))
    result = BondSnapshot(account, "fixture", _CAPTURE, (local,), selection=BondCatalogue())

    with ConnectorSession(SessionConfig(account, "memory"), (LIST_BONDS.Bind(lambda _: result),)) as session:
        assert ReadBonds(session).rows == (local,) and local.risk_quality is RiskQuality.MISSING
        assert not session.Supports(READ_BOND_ASSET)

        with pytest.raises(UnsupportedOperation):
            ReadBonds(session, reference)


def test_BondCatalogueAndDetailKeepTheReportedZeroLot():
    inactive_status = "SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING"
    inactive = dict(_Listing(), lot=0, tradingStatus=inactive_status, apiTradeAvailableFlag=False)
    sibling = dict(_Listing(), uid="uid-B", figi="figi-B", lot=2)
    recorder = Recorder({"instruments": [inactive, sibling]}, {"instrument": inactive})

    with OpenTInvestBonds(_CONFIG, lambda _: recorder) as session:
        catalogue = ReadBonds(session, BondCatalogue(include_all=True))
        detail, = ReadBonds(session, _UID).rows

    assert detail == replace(_Expected(), lot_size=0, trading_status=inactive_status, api_trade_available=False)
    assert {row.instrument.primary.value: row.lot_size for row in catalogue.rows} == {"uid-A": 0, "uid-B": 2}


@pytest.mark.parametrize("bad", [
    {"uid": "other"}, {"uid": None}, {"uid": "uid-A", "instrumentUid": "different"}, {"riskLevel": True},
    {"ratings": {}}, {"ratings": ["A"]}, {"ratings": [{"isUnderWatch": 0}]}, {"ratings": [{"agencyName": 1}]},
    {"requiredTests": [False]}, {"liquidityFlag": "false"}, {"nominal": {"units": "0", "nano": 0}},
    {"initialNominal": _Money(1, currency="")}, {"aciValue": _Money(1, -1)}, {"brand": []},
    {"maturityDate": "2027-01-01"}, {"minPriceIncrement": 0.1}, {"issueSize": str(2**63)},
    {"lot": -1}, {"lot": False}, {"lot": 0.5}, {"lot": 2**31}, {"couponQuantityPerYear": 2**31},
])
def test_InvalidTermsAreNotUnknownValues(bad):
    """Malformed identity, precision, timestamp and boolean data must not acquire defaults."""

    with pytest.raises((TypeError, ValueError)):
        DecodeBonds(_CONFIG, _UID, {"instrument": {"uid": "uid-A", **bad}}, observed_at=_CAPTURE)


def test_InvalidEnvelopesAndClocks():
    """Provider failures and foreign records cannot masquerade as empty catalogues."""

    for payload in ({}, {"instruments": {}}, {"instruments": [], "accountId": "client-B"}):
        with pytest.raises((TypeError, ValueError)):
            DecodeBonds(_CONFIG, BondCatalogue(), payload, observed_at=_CAPTURE)

    with pytest.raises(RuntimeError, match="read error"):
        DecodeBonds(_CONFIG, BondCatalogue(), {"instruments": [], "code": 7}, observed_at=_CAPTURE)

    naive = datetime(2026, 12, 14)

    for times in ({"observed_at": naive}, {"observed_at": _CAPTURE, "effective_at": naive}):
        with pytest.raises(ValueError, match="UTC"):
            DecodeBonds(_CONFIG, BondCatalogue(), {"instruments": []}, **times)

    for asset in ({"uid": "elsewhere"}, {"uid": "asset", "type": "ASSET_TYPE_CURRENCY"},
                  {"uid": "asset", "security": {"type": "share", "bond": {}}}):
        with pytest.raises(ValueError):
            DecodeBondAsset(_CONFIG, "asset", {"asset": asset}, observed_at=_CAPTURE)

    with pytest.raises(ValueError):
        DecodeBonds(_CONFIG, _Expected().instrument, {"instrument": {"uid": "uid-A", "figi": "other"}}, observed_at=_CAPTURE)


def test_IndependentMarketAndDisplayEvidence():
    """A synthetic app disagreement or book shock cannot change a broker assessment."""

    wire = {"uid": "uid-A", "riskLevel": 1, "liquidityFlag": True, "ratings": []}
    normal = {"bidUnits": 1000, "askUnits": 1000, "appReliability": "High"}
    stressed = {"bidUnits": 1, "askUnits": 0, "appReliability": "Low"}
    before, after = (
        DecodeBonds(_CONFIG, _UID, {"instrument": wire, "extraEvidence": item}, observed_at=_CAPTURE)
        for item in (normal, stressed)
    )
    assert before.extensions != after.extensions and before.rows == after.rows
    row, = after.rows
    assert row.liquidity_flag is True and row.ratings == () and row.risk_level == "Low"
    assert not hasattr(row, "stars"), "the broker risk field cannot establish mobile app stars"


def test_CustomAdapterRejectsAmbiguousEvidence():
    """Reject mutable collections and mismatches before exposing a custom read."""

    with pytest.raises(TypeError):
        BondTerms(instrument=_UID, ratings=[])

    with pytest.raises(TypeError):
        BondTerms(instrument=_UID, required_tests=["test"])

    with pytest.raises(ValueError):
        BondTerms(instrument=_UID, risk_level=BrokerRisk.LOW)

    with pytest.raises(ValueError):
        BondSnapshot(_CONFIG.account, "fixture", _CAPTURE, (), selection=_UID)

    with pytest.raises(ValueError):
        BondSnapshot(_CONFIG.account, "fixture", _CAPTURE, (BondAsset(asset_id="A"),), selection="B")

    with pytest.raises(ValueError):
        foreign = BondTerms(instrument=replace(_UID, provider="other"))
        BondSnapshot(_CONFIG.account, "fixture", _CAPTURE, (foreign,), selection=BondCatalogue())


def test_NoCredentialResolutionForWrongEnvironment():
    """Reject an incompatible provider or REST endpoint before constructing a transport."""

    def Unexpected(_):
        """Detect any attempt to access the configured credential factory."""

        pytest.fail("foreign configurations must not open the transport")

    with pytest.raises(ValueError):
        OpenTInvestBonds(replace(_CONFIG, account=replace(_CONFIG.account, provider="other")), Unexpected)

    with pytest.raises(ValueError):
        OpenTInvestBonds(replace(_CONFIG, endpoint="https://invest-public-api.tbank.ru/rest/"), Unexpected)


@pytest.mark.parametrize(("marker", "error"), [
    ({"accountId": "client-A", "brokerAccountId": "client-B"}, ValueError),
    ({"brokerAccountId": None}, ValueError),
    ({"error": {}}, RuntimeError),
    ({"hasNext": True}, ValueError),
    ({"hasNext": 0}, ValueError),
    ({"nextCursor": "more"}, ValueError),
    ({"nextPageToken": False}, ValueError),
])
def test_IncompleteOrForeignEnvelopes(marker, error):
    """Do not accept plausible rows from an errored, foreign or partial response."""

    with pytest.raises(error):
        DecodeBonds(_CONFIG, BondCatalogue(), {"instruments": [_Listing()], **marker}, observed_at=_CAPTURE)

    with pytest.raises(error):
        DecodeBondAsset(_CONFIG, "asset", {"asset": {"uid": "asset"}, **marker}, observed_at=_CAPTURE)


@pytest.mark.parametrize(("marker", "error"), [
    ({"brokerAccountId": "client-B"}, ValueError),
    ({"ratings": [{"accountId": "client-B"}]}, ValueError),
    ({"nominal": dict(_Money(1000), brokerAccountId="client-B")}, ValueError),
    ({"dlongClient": dict(_Quote(1), error="failed")}, RuntimeError),
    ({"brand": {"code": 7}}, RuntimeError),
    ({"hasNext": True}, ValueError),
    ({"futureExtension": [{"info": {"accountId": "client-B"}}]}, ValueError),
])
def test_ListingScopeAppliesToTheWholeRead(marker, error):
    """A single contradictory listing must invalidate the entire catalogue and its raw evidence."""

    invalid = {"uid": "uid-A", **marker}

    with pytest.raises(error):
        DecodeBonds(_CONFIG, BondCatalogue(), {"instruments": [{"uid": "ok"}, invalid]}, observed_at=_CAPTURE)

    with pytest.raises(error):
        DecodeBonds(_CONFIG, _UID, {"instrument": invalid}, observed_at=_CAPTURE)


@pytest.mark.parametrize(("marker", "error"), [
    ({"accountId": "client-B"}, ValueError),
    ({"security": {"brokerAccountId": "client-B"}}, ValueError),
    ({"security": {"bond": {"error": None}}}, RuntimeError),
    ({"security": {"bond": {"currentNominal": dict(_Quote(1000), accountId="client-B")}}}, ValueError),
])
def test_AssetScopeIncludesNestedEvidence(marker, error):
    """A private supplement must agree with the session through the security and amount layers."""

    with pytest.raises(error):
        DecodeBondAsset(_CONFIG, "asset", {"asset": {"uid": "asset", **marker}}, observed_at=_CAPTURE)


def test_RetainUnknownScopedExtensions():
    """Allow explicit complete reads, matching aliases and unrecognized domain metadata."""

    extra = {"code": "region", "error": 0.02, "hasNext": True}
    payload = {
        "accountId": "client-A", "brokerAccountId": "client-A", "hasNext": False, "nextCursor": "", "nextPageToken": "",
        "instrument": {"uid": "uid-A", "brokerAccountId": "client-A", "futureAttribute": extra},
    }
    snapshot = DecodeBonds(_CONFIG, _UID, payload, observed_at=_CAPTURE)
    assert json.loads(dict(snapshot.extensions)["t-invest.bonds.v1"]) == payload
