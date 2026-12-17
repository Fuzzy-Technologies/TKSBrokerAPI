# -*- coding: utf-8 -*-
# Author: Timur Gilmullin

"""Exercise the broker client against synthetic responses and a fixed catalog."""

import json
import logging
import os
import sys
from datetime import UTC, datetime
from pathlib import Path
from shutil import copyfile
from unittest.mock import MagicMock, patch

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI

FIXTURE_DIRECTORY = Path(__file__).resolve().parent
CATALOG_SOURCE = FIXTURE_DIRECTORY / "InstrumentsDump.json"
CATALOG_TIME = datetime(2022, 11, 13, 15, tzinfo=UTC)
CATALOG_SAMPLE = {
    "Currencies": ("USD000UTSTOM", "CNYRUB_TOM"),
    "Shares": ("IBM", "POSI", "YNDX"),
    "Bonds": ("RU000A101YV8",),
    "Etfs": ("TGLD",),
    "Futures": ("PZH2",),
}


@pytest.fixture(scope="module")
def CompactCatalog() -> bytes:
    """Keep the complete records used by ticker, FIGI and instrument report checks."""

    with CATALOG_SOURCE.open(encoding="utf-8") as source:
        catalog = json.load(source)

    sample = {
        section: {ticker: catalog[section][ticker] for ticker in tickers}
        for section, tickers in CATALOG_SAMPLE.items()
    }

    return json.dumps(sample, ensure_ascii=False).encode("utf-8")


class CatalogDateTime(datetime):
    """Keep cache freshness and report timestamps independent of wall-clock time."""

    @classmethod
    def now(cls, tz=None):
        """Return the catalog timestamp with the requested timezone semantics."""

        if tz is None:
            return CATALOG_TIME.astimezone().replace(tzinfo=None)

        return CATALOG_TIME.astimezone(tz)


class TestTKSBrokerAPIMethods:
    """Exercise legacy broker methods with an isolated cache per test."""

    @pytest.fixture(scope="function", autouse=True)
    def BrokerServer(self, tmp_path, monkeypatch, caplog, request, CompactCatalog):
        """Load a private copy and restore global settings after each test."""

        monkeypatch.chdir(tmp_path)
        monkeypatch.setattr(TKSBrokerAPI, "datetime", CatalogDateTime)
        caplog.set_level(logging.CRITICAL, logger=TKSBrokerAPI.uLogger.name)
        cache = tmp_path / CATALOG_SOURCE.name

        if request.node.get_closest_marker("full_catalog"):
            copyfile(CATALOG_SOURCE, cache)

        else:
            cache.write_bytes(CompactCatalog)

        timestamp = CATALOG_TIME.timestamp()
        os.utime(cache, (timestamp, timestamp))

        # The shared cache has its own wall clock. Leave lock deadlines on monotonic time.
        cache_module = sys.modules.get("tksbrokerapi.instrument_cache")

        if cache_module is not None:
            monkeypatch.setattr(cache_module, "time", CATALOG_TIME.timestamp)

        self.server = TKSBrokerAPI.TinkoffBrokerServer(
            token="TKSBrokerAPI_unittest_fake_token",
            accountId="TKSBrokerAPI_unittest_fake_accountId",
            useCache=True,
            defaultCache=str(cache),
        )

    def test_ConsistentOfVariablesNames(self):
        mainVarNames = [
            "token", "accountId", "version", "aliases", "aliasesKeys", "exclude", "ticker", "figi", "depth",
            "server", "timeout", "headers", "body", "moreDebug",
            "historyFile", "htmlHistoryFile", "instrumentsFile", "searchResultsFile", "pricesFile", "infoFile",
            "bondsXLSXFile", "calendarFile", "overviewFile", "overviewDigestFile", "overviewPositionsFile",
            "overviewOrdersFile", "overviewAnalyticsFile", "overviewBondsCalendarFile", "reportFile",
            "withdrawalLimitsFile", "userInfoFile", "userAccountsFile", "iListDumpFile", "iList", "priceModel",
        ]
        actualNames = dir(self.server)

        for vName in mainVarNames:
            assert vName in actualNames, "One of main variables changed it's name! Problem is with variable [{}]".format(vName)

    def test__ParseJSONCheckType(self):
        assert isinstance(self.server._ParseJSON(rawData="{}"), dict), "Not dict type returned!"

    def test__ParseJSONPositive(self):
        testData = [
            ("{}", {}),
            ('{"x":123}', {"x": 123}),
            ('{"x":""}', {"x": ""}),
            ('{"abc": "123", "xyz": 123}', {"abc": "123", "xyz": 123}),
            ('{"abc": {"abc": "123", "xyz": 123}}', {"abc": {"abc": "123", "xyz": 123}}),
            ('{"abc": {"abc": "", "xyz": 0}}', {"abc": {"abc": "", "xyz": 0}}),
        ]

        for raw_input, expected_output in testData:
            result = self.server._ParseJSON(rawData=raw_input)

            assert result == expected_output, (
                f"Expected: _ParseJSON(rawData={raw_input!r}) == {expected_output!r}, "
                f"but got: {result!r}"
            )

    def test__ParseJSONNegative(self):
        testData = [
            ("{[]}", {}),  # invalid structure
            ([], {}),  # invalid type (list)
            (123, {}),  # invalid type (int)
            (None, {}),  # invalid type (None)
            ("some string", {}),  # non-JSON string
            ("{\"unclosed\": true", {}),  # invalid JSON (unclosed brace)
            ("   ", {}),  # whitespace only
            ("", {}),  # empty string
        ]

        for raw_input, expected_output in testData:
            result = self.server._ParseJSON(rawData=raw_input)

            assert result == expected_output, (
                f"Expected: _ParseJSON(rawData={raw_input!r}) == {expected_output!r}, "
                f"but got: {result!r}"
            )

    def test_SendAPIRequestPositive(self):
        self.server.body = {"instrumentStatus": "INSTRUMENT_STATUS_UNSPECIFIED"}

        # Create a fake successful response object:
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.reason = "OK"
        fake_response.text = '{"success": true}'
        fake_response.headers = {}

        expected_result = {"success": True}

        with patch("requests.get", return_value=fake_response), patch("requests.post", return_value=fake_response):
            result = self.server.SendAPIRequest(
                url=self.server.server + r"/tinkoff.public.invest.api.contract.v1.InstrumentsService/Currencies",
                reqType="POST",
                methodName="TestMethod"  # manual override entrypoint method
            )

            assert result == expected_result, f"Expected: {expected_result}, actual: {result}"
            assert self.server.rateLimiter.counters["TestMethod"] >= 1, "RateLimiter did not count the overridden method name."

    def test_SendAPIRequestNegative(self):
        self.server.retry = 0
        self.server.body = {"instrumentStatus": "INSTRUMENT_STATUS_UNSPECIFIED"}

        # Scenario 1: 401 Unauthorized (client error, 4xx):
        fake_response_401 = MagicMock()
        fake_response_401.status_code = 401
        fake_response_401.reason = "Unauthorized"
        fake_response_401.text = '{"message": "Authentication token is missing or invalid"}'
        fake_response_401.headers = {}

        with patch("requests.get", return_value=fake_response_401), patch("requests.post", return_value=fake_response_401):
            result = self.server.SendAPIRequest(
                url=self.server.server + r"/tinkoff.public.invest.api.contract.v1.InstrumentsService/Currencies",
                reqType="POST",
            )

            assert isinstance(result, dict), "Not dict type returned when 401 error!"
            assert result == {"message": "Authentication token is missing or invalid"}, f"Unexpected result: {result}"

        # Scenario 2: 500 Internal Server Error (server error, 5xx):
        fake_response_500 = MagicMock()
        fake_response_500.status_code = 500
        fake_response_500.reason = "Internal Server Error"
        fake_response_500.text = '{"message": "Internal server error"}'
        fake_response_500.headers = {}

        with patch("requests.get", return_value=fake_response_500), patch("requests.post", return_value=fake_response_500):
            result = self.server.SendAPIRequest(
                url=self.server.server + r"/tinkoff.public.invest.api.contract.v1.InstrumentsService/Currencies",
                reqType="POST",
            )

            assert isinstance(result, dict), "Not dict type returned when 500 error!"
            assert result == {"message": "Internal server error"}, f"Expected empty dict on 500 error, actual: {result}"

        # Scenario 3: RequestException (connection problem, timeout, DNS error, etc.):
        with patch("requests.get", side_effect=requests.exceptions.RequestException("Mocked connection error")), \
                patch("requests.post", side_effect=requests.exceptions.RequestException("Mocked connection error")):
            result = self.server.SendAPIRequest(
                url=self.server.server + r"/tinkoff.public.invest.api.contract.v1.InstrumentsService/Currencies",
                reqType="POST",
            )

            assert isinstance(result, dict), "Not dict type returned when RequestException occurred!"
            assert result == {}, f"Expected empty dict on RequestException, actual: {result}"

    def test_SendAPIRequestNegativeWithEmptyToken(self):
        self.server.headers["Authorization"] = "Bearer "
        self.server.retry = 0

        fake_response = MagicMock()
        fake_response.status_code = 401
        fake_response.reason = "Unauthorized"
        fake_response.text = '{"message": "Authentication token is missing or invalid"}'
        fake_response.headers = {}

        with patch("requests.get", return_value=fake_response), patch("requests.post", return_value=fake_response):
            result = self.server.SendAPIRequest(
                url=self.server.server + r"/tinkoff.public.invest.api.contract.v1.InstrumentsService/Currencies",
                reqType="POST",
            )

            assert isinstance(result, dict), "Result must be a dict even when empty token!"
            assert result == {"message": "Authentication token is missing or invalid"}

    @pytest.mark.full_catalog
    def test_OverviewCheckType(self):
        # Basic check that Overview returns the correct structure:
        fakePortfolio = {
            "positions": [{
                "figi": "RUB000UTSTOM",
                "ticker": "RUB",
                "instrumentType": "currency",
                "quantity": {"units": 10000, "nano": 0},
                "quantityLots": {"units": 10000, "nano": 0},
                "currentPrice": {"units": 1, "nano": 0, "currency": "rub"},
                "averagePositionPriceFifo": {"units": 1, "nano": 0},
                "expectedYield": {"units": 0, "nano": 0}
            }],
            "totalAmountCurrencies": {"units": 10000, "nano": 0},
            "totalAmountShares": {"units": 0, "nano": 0},
            "totalAmountBonds": {"units": 0, "nano": 0},
            "totalAmountEtf": {"units": 0, "nano": 0},
            "totalAmountFutures": {"units": 0, "nano": 0},
        }

        with patch.object(self.server, "SendAPIRequest", side_effect=[
            fakePortfolio, {"blocked": [], "securities": []}, {"orders": []}, {"stopOrders": []}
        ]):
            result = self.server.Overview()

            assert isinstance(result, dict), "Overview must return a dict"
            assert "raw" in result and "stat" in result and "analytics" in result, "Missing sections in Overview result"

    @pytest.mark.full_catalog
    def test_OverviewPositive(self):
        # Test a positive, full Overview response
        fakePortfolio = {
            "positions": [{
                "figi": "RUB000UTSTOM",
                "ticker": "RUB",
                "instrumentType": "currency",
                "quantity": {"units": 10000, "nano": 0},
                "quantityLots": {"units": 10000, "nano": 0},
                "currentPrice": {"units": 1, "nano": 0, "currency": "rub"},
                "averagePositionPriceFifo": {"units": 1, "nano": 0},
                "expectedYield": {"units": 0, "nano": 0}
            }],
            "totalAmountCurrencies": {"units": 10000, "nano": 0},
            "totalAmountShares": {"units": 0, "nano": 0},
            "totalAmountBonds": {"units": 0, "nano": 0},
            "totalAmountEtf": {"units": 0, "nano": 0},
            "totalAmountFutures": {"units": 0, "nano": 0},
        }

        with patch.object(self.server, "SendAPIRequest", side_effect=[
            fakePortfolio, {"blocked": [], "securities": []}, {"orders": []}, {"stopOrders": []}
        ]):
            result = self.server.Overview()

            assert result["stat"]["portfolioCostRUB"] >= 0, "Portfolio cost should be non-negative"
            assert isinstance(result["analytics"], dict), "Analytics section must exist"

    @pytest.mark.full_catalog
    def test_OverviewNegative(self):
        # Case 1: all four API responses are minimally valid
        fakePortfolio = {
            "positions": [{
                "figi": "RUB000UTSTOM",
                "ticker": "RUB",
                "instrumentType": "currency",
                "quantity": {"units": 0, "nano": 0},
                "quantityLots": {"units": 0, "nano": 0},
                "currentPrice": {"units": 1, "nano": 0, "currency": "rub"},
                "averagePositionPriceFifo": {"units": 1, "nano": 0},
                "expectedYield": {"units": 0, "nano": 0}
            }],
            "totalAmountCurrencies": {"units": 0, "nano": 0},
            "totalAmountShares": {"units": 0, "nano": 0},
            "totalAmountBonds": {"units": 0, "nano": 0},
            "totalAmountEtf": {"units": 0, "nano": 0},
            "totalAmountFutures": {"units": 0, "nano": 0},
        }

        with patch.object(self.server, "SendAPIRequest", side_effect=[
            fakePortfolio, {"blocked": [], "securities": []}, {"orders": []}, {"stopOrders": []}
        ]):
            result = self.server.Overview()

            assert isinstance(result, dict), "Result must be dict even if empty"
            assert isinstance(result["raw"], dict), "Raw section must exist"
            assert isinstance(result["raw"]["Currencies"], list), "Currencies must be a list"
            assert isinstance(result["raw"]["Shares"], list), "Shares must be a list"

    @pytest.mark.full_catalog
    def test_OverviewNegativeWithEmptyToken(self):
        # Case 2: simulate empty auth token errors
        fakeError = {
            "message": "Authentication token is missing or invalid",
            "positions": [],
            "totalAmountCurrencies": {"units": 0, "nano": 0},
            "totalAmountShares": {"units": 0, "nano": 0},
            "totalAmountBonds": {"units": 0, "nano": 0},
            "totalAmountEtf": {"units": 0, "nano": 0},
            "totalAmountFutures": {"units": 0, "nano": 0}
        }

        with patch.object(self.server, "SendAPIRequest", side_effect=[
            fakeError, fakeError, fakeError, fakeError
        ]):
            result = self.server.Overview()

            assert isinstance(result, dict), "Result must still be dict with auth error"
            assert "raw" in result, "Raw section must still exist"
            assert isinstance(result["raw"], dict), "Raw must be dict"

    def test_ListingCheckType(self):
        with patch.object(self.server, "_IWrapper", return_value=("Shares", [])):
            result = self.server.Listing()

            assert isinstance(result, dict), "Not dict type returned!"

    def test_ListingPositive(self):
        with patch.object(self.server, "_IWrapper", side_effect=lambda params: (
                "Shares", [{"ticker": "AAPL", "minPriceIncrement": {"units": 0, "nano": 10000000}}]
        ) if params["iType"] == "Shares" else (
                "Bonds", [{"ticker": "BND", "minPriceIncrement": {"units": 0, "nano": 1000000}}]
        )):
            result = self.server.Listing()

            assert isinstance(result, dict), "Result should be a dict!"
            assert "Shares" in result, "Shares not in result!"
            assert "Bonds" in result, "Bonds not in result!"
            assert "AAPL" in result["Shares"], "Ticker AAPL not found!"
            assert "BND" in result["Bonds"], "Ticker BND not found!"
            assert result["Shares"]["AAPL"]["step"] == 0.01, "Incorrect step calculated!"
            assert result["Bonds"]["BND"]["step"] == 0.001, "Incorrect step calculated!"

    def test_ListingNegative(self):
        # Mock _IWrapper to return incorrect/empty structures
        with patch.object(self.server, "_IWrapper", return_value=("Unknown", [])):
            result = self.server.Listing()

            assert isinstance(result, dict), "Result should be a dict even on error!"
            assert "Unknown" in result, "Expected 'Unknown' key not found!"
            assert result["Unknown"] == {}, "Expected empty dict for Unknown instruments!"

    def test_ShowInstrumentInfoCheckType(self):
        assert isinstance(self.server.ShowInstrumentInfo(iJSON={}, show=False), str), "Not str type returned!"

    def test_ShowInstrumentInfoPositive(self):
        testData = [
            {"figi": "TCS00A103X66", "ticker": "POSI", "name": "Positive Technologies"},
            {"figi": "TCS00A101YV8", "ticker": "RU000A101YV8", "name": "Позитив Текнолоджиз выпуск 1"},
            {"figi": "BBG222222222", "ticker": "TGLD", "name": "Тинькофф Золото"},
            {"figi": "FUTPLZL03220", "ticker": "PZH2", "name": "PLZL-3.22 Полюс Золото"},
            {"figi": "BBG0013HRTL0", "ticker": "CNYRUB_TOM", "name": "Юань"},
        ]

        # Prepare fake successful response
        fake_response = MagicMock()
        fake_response.status_code = 200
        fake_response.reason = "OK"
        fake_response.text = "{}"
        fake_response.headers = {}

        with patch("tksbrokerapi.TKSBrokerAPI.requests.get", return_value=fake_response), \
                patch("tksbrokerapi.TKSBrokerAPI.requests.post", return_value=fake_response):
            for test in testData:
                self.server.ticker = test["ticker"]
                self.server.figi = ""

                searched = self.server.SearchByTicker(requestPrice=False, show=False)
                searched["limitOrderAvailableFlag"] = False
                searched["sellAvailableFlag"] = False
                searched["shortEnabledFlag"] = False
                searched["marketOrderAvailableFlag"] = False
                searched["apiTradeAvailableFlag"] = False

                if searched["type"] == "Bonds":
                    searched = searched | {"currentPrice": {
                        "closePrice": 99, "lastPrice": 100, "changes": 1,
                        "limitDown": 90, "limitUp": 110, "sell": [], "buy": [],
                    }}

                result = self.server.ShowInstrumentInfo(iJSON=searched, show=False)

                assert test["name"] in result, "Some data in report is incorrect!"

                if searched["type"] == "Bonds":
                    assert "99% of nominal price (" in result, "Expected the bond price from ticker-indexed data"

    def test_SearchByTickerCheckType(self):
        self.server.ticker = "IBM"
        self.server.figi = ""

        assert isinstance(self.server.SearchByTicker(requestPrice=False, show=False), dict), "Not dict type returned!"

    def test_SearchByTickerPositive(self):
        testData = [  # tickers and their corresponding instruments:
            ("IBM", {'figi': 'BBG000BLNNH6', 'ticker': 'IBM', 'classCode': 'SPBXM', 'isin': 'US4592001014', 'lot': 1, 'currency': 'usd', 'klong': {'units': '2', 'nano': 0}, 'kshort': {'units': '2', 'nano': 0}, 'dlong': {'units': '0', 'nano': 999000000}, 'dshort': {'units': '0', 'nano': 999000000}, 'dlongMin': {'units': '0', 'nano': 968400000}, 'dshortMin': {'units': '0', 'nano': 413900000}, 'shortEnabledFlag': False, 'name': 'IBM', 'exchange': 'SPB_MORNING', 'ipoDate': '1915-11-11T00:00:00Z', 'issueSize': '896320073', 'countryOfRisk': 'US', 'countryOfRiskName': 'Соединенные Штаты Америки', 'sector': 'it', 'issueSizePlan': '4687500000', 'nominal': {'currency': 'usd', 'units': '0', 'nano': 200000000}, 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'divYieldFlag': True, 'shareType': 'SHARE_TYPE_COMMON', 'minPriceIncrement': {'units': '0', 'nano': 10000000}, 'apiTradeAvailableFlag': True, 'uid': 'ca370ca5-e42b-44e4-a0a5-daf5e51d02a7', 'realExchange': 'REAL_EXCHANGE_RTS', 'positionUid': 'b70a8cfc-90c1-4a66-8c39-f6239705b2fe', 'forIisFlag': True, 'first1minCandleDate': '2018-01-23T08:51:00Z', 'first1dayCandleDate': '1988-09-12T00:00:00Z', 'type': 'Shares', 'step': 0.01}),
            ("YNDX", {'figi': 'BBG006L8G4H1', 'ticker': 'YNDX', 'classCode': 'TQBR', 'isin': 'NL0009805522', 'lot': 1, 'currency': 'rub', 'klong': {'units': '2', 'nano': 0}, 'kshort': {'units': '2', 'nano': 0}, 'dlong': {'units': '0', 'nano': 405400000}, 'dshort': {'units': '0', 'nano': 399100000}, 'dlongMin': {'units': '0', 'nano': 228900000}, 'dshortMin': {'units': '0', 'nano': 182800000}, 'shortEnabledFlag': True, 'name': 'Yandex', 'exchange': 'MOEX_EVENING_WEEKEND', 'ipoDate': '2011-05-24T00:00:00Z', 'issueSize': '326016891', 'countryOfRisk': 'RU', 'countryOfRiskName': 'Российская Федерация', 'sector': 'telecom', 'issueSizePlan': '0', 'nominal': {'currency': 'eur', 'units': '0', 'nano': 10000000}, 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'divYieldFlag': False, 'shareType': 'SHARE_TYPE_COMMON', 'minPriceIncrement': {'units': '0', 'nano': 200000000}, 'apiTradeAvailableFlag': True, 'uid': '10e17a87-3bce-4a1f-9dfc-720396f98a3c', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': 'cb51e157-1f73-4c62-baac-93f11755056a', 'forIisFlag': True, 'first1minCandleDate': '2018-03-07T18:38:00Z', 'first1dayCandleDate': '2014-06-04T07:00:00Z', 'type': 'Shares', 'step': 0.2}),
            ("USD000UTSTOM", {'figi': 'BBG0013HGFT4', 'ticker': 'USD000UTSTOM', 'classCode': 'CETS', 'isin': '', 'lot': 1000, 'currency': 'rub', 'klong': {'units': '2', 'nano': 0}, 'kshort': {'units': '2', 'nano': 0}, 'dlong': {'units': '0', 'nano': 980000000}, 'dshort': {'units': '0', 'nano': 980000000}, 'dlongMin': {'units': '0', 'nano': 858600000}, 'dshortMin': {'units': '0', 'nano': 407100000}, 'shortEnabledFlag': True, 'name': 'Доллар США', 'exchange': 'FX', 'nominal': {'currency': 'usd', 'units': '1', 'nano': 0}, 'countryOfRisk': '', 'countryOfRiskName': '', 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'isoCurrencyName': 'usd', 'minPriceIncrement': {'units': '0', 'nano': 2500000}, 'apiTradeAvailableFlag': True, 'uid': 'a22a1263-8e1b-4546-a1aa-416463f104d3', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': '6e97aa9b-50b6-4738-bce7-17313f2b2cc2', 'forIisFlag': True, 'first1minCandleDate': '2018-03-07T16:16:00Z', 'first1dayCandleDate': '2000-05-16T00:00:00Z', 'type': 'Currencies', 'step': 0.0025}),
            ("RU000A101YV8", {'figi': 'TCS00A101YV8', 'ticker': 'RU000A101YV8', 'classCode': 'TQCB', 'isin': 'RU000A101YV8', 'lot': 1, 'currency': 'rub', 'shortEnabledFlag': False, 'name': 'Позитив Текнолоджиз выпуск 1', 'exchange': 'MOEX', 'couponQuantityPerYear': 4, 'maturityDate': '2023-07-26T00:00:00Z', 'nominal': {'currency': 'rub', 'units': '750', 'nano': 0}, 'stateRegDate': '2020-07-21T00:00:00Z', 'placementDate': '2020-07-29T00:00:00Z', 'placementPrice': {'currency': 'rub', 'units': '1000', 'nano': 0}, 'aciValue': {'currency': 'rub', 'units': '3', 'nano': 70000000}, 'countryOfRisk': 'RU', 'countryOfRiskName': 'Российская Федерация', 'sector': 'it', 'issueKind': 'non_documentary', 'issueSize': '500000', 'issueSizePlan': '500000', 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'floatingCouponFlag': False, 'perpetualFlag': False, 'amortizationFlag': True, 'minPriceIncrement': {'units': '0', 'nano': 10000000}, 'apiTradeAvailableFlag': True, 'uid': '2ee80fbd-356f-4a01-8d64-d2bd1e73745c', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': '0500b20b-1a28-4ed5-bf63-958b16a40080', 'forIisFlag': True, 'first1minCandleDate': '2020-07-29T13:21:00Z', 'first1dayCandleDate': '2020-07-29T07:00:00Z', 'type': 'Bonds', 'step': 0.01}),
            ("TGLD", {'figi': 'BBG222222222', 'ticker': 'TGLD', 'classCode': 'TQTD', 'isin': 'RU000A101X50', 'lot': 100, 'currency': 'usd', 'shortEnabledFlag': False, 'name': 'Тинькофф Золото', 'exchange': 'MOEX', 'fixedCommission': {'units': '0', 'nano': 450000000}, 'focusType': 'equity', 'releasedDate': '2020-07-13T00:00:00Z', 'countryOfRisk': '', 'countryOfRiskName': '', 'sector': '', 'rebalancingFreq': '', 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'minPriceIncrement': {'units': '0', 'nano': 100000}, 'apiTradeAvailableFlag': True, 'uid': 'a4b3adc6-4e04-4f06-9048-431aa1ed07ac', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': '548bde28-a5ea-4b7b-83d3-47b4c56a0167', 'forIisFlag': True, 'first1minCandleDate': '2020-08-26T07:00:00Z', 'first1dayCandleDate': '2020-08-26T07:00:00Z', 'type': 'Etfs', 'step': 0.0001}),
        ]

        for test in testData:
            self.server.ticker = test[0]
            self.server.figi = ""

            result = self.server.SearchByTicker(requestPrice=False, show=False)
            assert result == test[1], 'Ticker: {}\nExpected: {}\nActual: {}'.format(test[0], test[1], result)

    def test_SearchByFIGICheckType(self):
        self.server.ticker = ""
        self.server.figi = "BBG000BLNNH6"

        assert isinstance(self.server.SearchByFIGI(requestPrice=False, show=False), dict), "Not dict type returned!"

    def test_SearchByFIGIPositive(self):
        testData = [  # FIGIs and their corresponding instruments:
            ("BBG000BLNNH6", {'figi': 'BBG000BLNNH6', 'ticker': 'IBM', 'classCode': 'SPBXM', 'isin': 'US4592001014', 'lot': 1, 'currency': 'usd', 'klong': {'units': '2', 'nano': 0}, 'kshort': {'units': '2', 'nano': 0}, 'dlong': {'units': '0', 'nano': 999000000}, 'dshort': {'units': '0', 'nano': 999000000}, 'dlongMin': {'units': '0', 'nano': 968400000}, 'dshortMin': {'units': '0', 'nano': 413900000}, 'shortEnabledFlag': False, 'name': 'IBM', 'exchange': 'SPB_MORNING', 'ipoDate': '1915-11-11T00:00:00Z', 'issueSize': '896320073', 'countryOfRisk': 'US', 'countryOfRiskName': 'Соединенные Штаты Америки', 'sector': 'it', 'issueSizePlan': '4687500000', 'nominal': {'currency': 'usd', 'units': '0', 'nano': 200000000}, 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'divYieldFlag': True, 'shareType': 'SHARE_TYPE_COMMON', 'minPriceIncrement': {'units': '0', 'nano': 10000000}, 'apiTradeAvailableFlag': True, 'uid': 'ca370ca5-e42b-44e4-a0a5-daf5e51d02a7', 'realExchange': 'REAL_EXCHANGE_RTS', 'positionUid': 'b70a8cfc-90c1-4a66-8c39-f6239705b2fe', 'forIisFlag': True, 'first1minCandleDate': '2018-01-23T08:51:00Z', 'first1dayCandleDate': '1988-09-12T00:00:00Z', 'type': 'Shares', 'step': 0.01}),
            ("BBG006L8G4H1", {'figi': 'BBG006L8G4H1', 'ticker': 'YNDX', 'classCode': 'TQBR', 'isin': 'NL0009805522', 'lot': 1, 'currency': 'rub', 'klong': {'units': '2', 'nano': 0}, 'kshort': {'units': '2', 'nano': 0}, 'dlong': {'units': '0', 'nano': 405400000}, 'dshort': {'units': '0', 'nano': 399100000}, 'dlongMin': {'units': '0', 'nano': 228900000}, 'dshortMin': {'units': '0', 'nano': 182800000}, 'shortEnabledFlag': True, 'name': 'Yandex', 'exchange': 'MOEX_EVENING_WEEKEND', 'ipoDate': '2011-05-24T00:00:00Z', 'issueSize': '326016891', 'countryOfRisk': 'RU', 'countryOfRiskName': 'Российская Федерация', 'sector': 'telecom', 'issueSizePlan': '0', 'nominal': {'currency': 'eur', 'units': '0', 'nano': 10000000}, 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'divYieldFlag': False, 'shareType': 'SHARE_TYPE_COMMON', 'minPriceIncrement': {'units': '0', 'nano': 200000000}, 'apiTradeAvailableFlag': True, 'uid': '10e17a87-3bce-4a1f-9dfc-720396f98a3c', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': 'cb51e157-1f73-4c62-baac-93f11755056a', 'forIisFlag': True, 'first1minCandleDate': '2018-03-07T18:38:00Z', 'first1dayCandleDate': '2014-06-04T07:00:00Z', 'type': 'Shares', 'step': 0.2}),
            ("BBG0013HGFT4", {'figi': 'BBG0013HGFT4', 'ticker': 'USD000UTSTOM', 'classCode': 'CETS', 'isin': '', 'lot': 1000, 'currency': 'rub', 'klong': {'units': '2', 'nano': 0}, 'kshort': {'units': '2', 'nano': 0}, 'dlong': {'units': '0', 'nano': 980000000}, 'dshort': {'units': '0', 'nano': 980000000}, 'dlongMin': {'units': '0', 'nano': 858600000}, 'dshortMin': {'units': '0', 'nano': 407100000}, 'shortEnabledFlag': True, 'name': 'Доллар США', 'exchange': 'FX', 'nominal': {'currency': 'usd', 'units': '1', 'nano': 0}, 'countryOfRisk': '', 'countryOfRiskName': '', 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'isoCurrencyName': 'usd', 'minPriceIncrement': {'units': '0', 'nano': 2500000}, 'apiTradeAvailableFlag': True, 'uid': 'a22a1263-8e1b-4546-a1aa-416463f104d3', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': '6e97aa9b-50b6-4738-bce7-17313f2b2cc2', 'forIisFlag': True, 'first1minCandleDate': '2018-03-07T16:16:00Z', 'first1dayCandleDate': '2000-05-16T00:00:00Z', 'type': 'Currencies', 'step': 0.0025}),
            ("TCS00A101YV8", {'figi': 'TCS00A101YV8', 'ticker': 'RU000A101YV8', 'classCode': 'TQCB', 'isin': 'RU000A101YV8', 'lot': 1, 'currency': 'rub', 'shortEnabledFlag': False, 'name': 'Позитив Текнолоджиз выпуск 1', 'exchange': 'MOEX', 'couponQuantityPerYear': 4, 'maturityDate': '2023-07-26T00:00:00Z', 'nominal': {'currency': 'rub', 'units': '750', 'nano': 0}, 'stateRegDate': '2020-07-21T00:00:00Z', 'placementDate': '2020-07-29T00:00:00Z', 'placementPrice': {'currency': 'rub', 'units': '1000', 'nano': 0}, 'aciValue': {'currency': 'rub', 'units': '3', 'nano': 70000000}, 'countryOfRisk': 'RU', 'countryOfRiskName': 'Российская Федерация', 'sector': 'it', 'issueKind': 'non_documentary', 'issueSize': '500000', 'issueSizePlan': '500000', 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'floatingCouponFlag': False, 'perpetualFlag': False, 'amortizationFlag': True, 'minPriceIncrement': {'units': '0', 'nano': 10000000}, 'apiTradeAvailableFlag': True, 'uid': '2ee80fbd-356f-4a01-8d64-d2bd1e73745c', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': '0500b20b-1a28-4ed5-bf63-958b16a40080', 'forIisFlag': True, 'first1minCandleDate': '2020-07-29T13:21:00Z', 'first1dayCandleDate': '2020-07-29T07:00:00Z', 'type': 'Bonds', 'step': 0.01}),
            ("BBG222222222", {'figi': 'BBG222222222', 'ticker': 'TGLD', 'classCode': 'TQTD', 'isin': 'RU000A101X50', 'lot': 100, 'currency': 'usd', 'shortEnabledFlag': False, 'name': 'Тинькофф Золото', 'exchange': 'MOEX', 'fixedCommission': {'units': '0', 'nano': 450000000}, 'focusType': 'equity', 'releasedDate': '2020-07-13T00:00:00Z', 'countryOfRisk': '', 'countryOfRiskName': '', 'sector': '', 'rebalancingFreq': '', 'tradingStatus': 'SECURITY_TRADING_STATUS_NOT_AVAILABLE_FOR_TRADING', 'otcFlag': False, 'buyAvailableFlag': True, 'sellAvailableFlag': True, 'minPriceIncrement': {'units': '0', 'nano': 100000}, 'apiTradeAvailableFlag': True, 'uid': 'a4b3adc6-4e04-4f06-9048-431aa1ed07ac', 'realExchange': 'REAL_EXCHANGE_MOEX', 'positionUid': '548bde28-a5ea-4b7b-83d3-47b4c56a0167', 'forIisFlag': True, 'first1minCandleDate': '2020-08-26T07:00:00Z', 'first1dayCandleDate': '2020-08-26T07:00:00Z', 'type': 'Etfs', 'step': 0.0001}),
        ]

        for test in testData:
            self.server.ticker = ""
            self.server.figi = test[0]

            result = self.server.SearchByFIGI(requestPrice=False, show=False)

            assert result == test[1], 'FIGI: {}\nExpected: {}\nActual: {}'.format(test[0], test[1], result)

    @pytest.mark.full_catalog
    def test_ShowInstrumentsInfoCheckType(self):
        assert isinstance(self.server.ShowInstrumentsInfo(show=False), str), "Not str type returned!"

    @pytest.mark.full_catalog
    def test_ShowInstrumentsInfoPositive(self):
        """Compare the catalog report and its timestamp against the captured output."""

        expected = (FIXTURE_DIRECTORY / "InstrumentsInfoDump.md").read_text(encoding="utf-8")
        result = self.server.ShowInstrumentsInfo(show=False)

        # The captured Markdown includes one additional trailing blank line.
        assert result.splitlines() == expected.removesuffix("\n").splitlines(), (
            "ShowInstrumentsInfo() differs from the captured catalog report"
        )

    def test_HistoryAutoUpdaterPositive(self):
        testData = [
            {
                "task": {
                    "ticker": "GAZP",
                    "kwargs": {
                        "token": "t1", "accountId": "acc1", "useCache": True,
                        "interval": "hour", "onlyMissing": True, "show": False
                    }
                }
            },
            {
                "task": {
                    "ticker": "SBER",
                    "kwargs": {
                        "token": "t2", "accountId": "acc2", "useCache": False,
                        "interval": "day", "onlyMissing": False, "show": True
                    }
                }
            },
            {
                "task": {
                    "ticker": "YNDX",
                    "kwargs": {
                        "token": "t3", "accountId": "acc3", "interval": "15min"
                    }
                }
            },
        ]

        # Check _HistoryAutoUpdaterWrapper()
        for item in testData:
            with patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.History", return_value=None) as mockHistory, \
                 patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.__init__", return_value=None):
                TKSBrokerAPI._HistoryAutoUpdaterWrapper(item["task"])

                assert mockHistory.call_count == 1, f"History() not used for {item['task']['ticker']}"

        # Check HistoryAutoUpdater()
        tickersList = [item["task"]["ticker"] for item in testData]
        kwargs = testData[0]["task"]["kwargs"]  # All used the same kwargs for updater tests

        with patch("tksbrokerapi.TKSBrokerAPI.pycron.is_now", return_value=True), \
             patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.History", return_value=None) as mockHistory, \
             patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.__init__", return_value=None), \
             patch("tksbrokerapi.TKSBrokerAPI.sleep", side_effect=KeyboardInterrupt):

            TKSBrokerAPI.HistoryAutoUpdater(
                tickersList=tickersList,
                crontabExpr="* * * * *",
                waitAfterIteration=0,
                waitNext=0,
                **kwargs
            )

            assert mockHistory.call_count == len(tickersList), "History() must be call once for every ticker"

        # Check string ticker instead of list
        singleTicker = "GAZP"
        kwargsSingle = {
            "token": "t4", "accountId": "acc4", "useCache": True,
            "interval": "hour", "onlyMissing": True, "show": False
        }

        with patch("tksbrokerapi.TKSBrokerAPI.pycron.is_now", return_value=True), \
             patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.History", return_value=None) as mockSingle, \
             patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.__init__", return_value=None), \
             patch("tksbrokerapi.TKSBrokerAPI.sleep", side_effect=KeyboardInterrupt):

            TKSBrokerAPI.HistoryAutoUpdater(
                tickersList=singleTicker,
                crontabExpr="* * * * *",
                waitAfterIteration=0,
                waitNext=0,
                **kwargsSingle
            )

            assert mockSingle.call_count == 1, "History() must be called once when single ticker passed as string"

    def test_HistoryAutoUpdaterNegative(self):
        # Errors in _HistoryAutoUpdaterWrapper
        testData = [
            {
                "task": {
                    "ticker": "BAD1",
                    "kwargs": {
                        "token": "err1", "accountId": "acc", "interval": "hour"
                    }
                }
            },
            {
                "task": {
                    "ticker": "BAD2",
                    "kwargs": {
                        "token": "err2", "interval": "5min"
                    }
                }
            },
        ]

        for item in testData:
            with patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.History", side_effect=Exception("mocked error")), \
                    patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.__init__", return_value=None):

                try:
                    TKSBrokerAPI._HistoryAutoUpdaterWrapper(item["task"])

                except Exception:
                    assert False, f"_HistoryAutoUpdaterWrapper should NOT raise for {item['task']['ticker']}"

        # Check HistoryAutoUpdater if cron broken
        with patch("tksbrokerapi.TKSBrokerAPI.pycron.is_now", return_value=False), \
             patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.History") as mockHistory, \
             patch("tksbrokerapi.TKSBrokerAPI.TinkoffBrokerServer.__init__", return_value=None), \
             patch("tksbrokerapi.TKSBrokerAPI.sleep", side_effect=KeyboardInterrupt):

            TKSBrokerAPI.HistoryAutoUpdater(
                tickersList=["GAZP", "SBER"],
                crontabExpr="* * * * *",
                waitAfterIteration=0,
                waitNext=0,
                token="x", accountId="y", interval="hour"
            )

            assert mockHistory.call_count == 0, "History() do not run if cron not triggered"
