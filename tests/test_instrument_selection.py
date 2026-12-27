"""Exercise complete instrument selection at the SDK, CLI and prepared REST boundary."""

import json
import os
import re
import shlex
import sys
from copy import deepcopy
from decimal import Decimal
from pathlib import Path
from time import time
from unittest.mock import Mock
from urllib.parse import urlsplit

import pytest
import requests
from openpyxl import load_workbook

from order_contract_fixtures import OrderExample
from tksbrokerapi import TKSBrokerAPI as broker

_ACCOUNT = "test-account"
_T_RU = "TCS80A107UL4"
_T_US = "BBG000BSJK37"
_SBER = "BBG004730N88"
_TMON = "QA-TMON-FUND"
_LONG = "BBG00R0Z4YW8"
_SHORT = "BBG002PD3452"
_BOND_RUB = "QA000A10DT08"
_BOND_CNY = "QA100A10DT08"
_SHARED_SHARE = "QA-SHARED-SHARE"
_SHARED_BOND = "QA-SHARED-BOND"
_MISSING = "QANOTATICKER"
_STATUS = "SECURITY_TRADING_STATUS_NORMAL_TRADING"
_CATALOGUE_METHODS = frozenset(broker.TKS_INSTRUMENTS)
_WRITE_METHODS = frozenset(("PostOrder", "PostStopOrder", "PostSandboxOrder", "PostSandboxStopOrder", "ReplaceOrder"))


def Quote(units, nano=0):
    return {"units": str(units), "nano": nano}


def ListingRow(number, figi, ticker, class_code, currency, lot, name):
    return {
        "figi": figi, "uid": f"00000000-0000-4000-8000-{number:012}", "ticker": ticker,
        "classCode": class_code, "currency": currency, "lot": lot, "name": name,
        "tradingStatus": _STATUS, "apiTradeAvailableFlag": True, "buyAvailableFlag": True,
        "sellAvailableFlag": True, "minPriceIncrement": Quote(0, 100_000),
    }


def UIDOnlyRow(number, ticker):
    row = ListingRow(number, "", ticker, "TQBR", "rub", 5, ticker)
    del row["figi"]
    return row


def BondRow(number, figi, ticker, class_code, currency, lot=1):
    return {
        **ListingRow(number, figi, ticker, class_code, currency, lot, ticker),
        "isin": ticker, "nominal": {**Quote(1_000), "currency": currency},
        "aciValue": {**Quote(0), "currency": currency}, "couponQuantityPerYear": 2,
        "maturityDate": "2031-07-04T00:00:00Z", "riskLevel": "RISK_LEVEL_LOW",
    }


class BrokerModel:
    """Record prepared JSON and respond with operation-specific T-Invest 1.55 messages."""

    def __init__(self):
        self.shares = [
            ListingRow(1, _T_RU, "T", "TQBR", "rub", 10, "T Technologies"),
            ListingRow(2, _T_US, "T", "SPBXM", "usd", 1, "AT&T"),
            ListingRow(3, _SBER, "SBER", "TQBR", "rub", 10, "Sberbank"),
            ListingRow(8, "QA-DIOD-RUB", "DIOD", "TQBR", "rub", 10, "DIOD"),
            ListingRow(9, "QA-DIOD-USD", "DIOD", "SPBXM", "usd", 1, "DIOD"),
            ListingRow(10, "QA-ROST-RUB", "ROST", "TQBR", "rub", 10, "ROST"),
            ListingRow(11, "QA-ROST-USD", "ROST", "SPBXM", "usd", 1, "ROST"),
        ]
        self.bonds = [
            BondRow(4, _BOND_RUB, "RU000A10DT08", "TQCB", "rub", 10),
            BondRow(5, _BOND_CNY, "RU000A10DT08", "TQOY", "cny", 1),
            BondRow(6, _LONG, "SU29027RMFS8", "TQOB", "rub"),
            BondRow(7, _SHORT, "SU26238RMFS4", "TQOB", "rub"),
        ]
        self.currencies = []
        self.etfs = [ListingRow(17, _TMON, "TMON@", "TQTF", "rub", 1, "Synthetic money market fund")]
        self.requests = []
        self.no_fetch = False
        self.fail_fetch = ""
        self.empty_book = set()
        self.empty_coupons = set()
        self.overrides = {}
        self.quotes_by_uid = {}
        self.coupons_by_uid = {}
        self.omit_fields = {}
        self.response_status = {}
        self.response_headers = {}
        self.portfolio = {"positions": []}
        self.positions = {"securities": []}
        self.orders = []
        self.post_response = None

    def Find(self, identifier):
        rows = self.shares + self.bonds + self.etfs + self.currencies
        exact = [row for row in rows if row["uid"] == identifier]
        if exact:
            row, = exact
            return row
        matches = [row for row in rows if identifier and row.get("figi") == identifier]
        assert len(matches) == 1, f"Provider request did not identify one listing: {identifier!r}"
        return matches[0]

    @property
    def writes(self):
        return [(method, payload) for method, payload in self.requests if method in _WRITE_METHODS]

    def RequestIds(self, method):
        return [payload.get("instrumentId", payload.get("figi")) for rpc, payload in self.requests if rpc == method]

    def QuoteFor(self, row):
        quotes = {
            _T_RU: Quote(100, 123_400_000), _T_US: Quote(18, 654_300_000), _SBER: Quote(250),
            _BOND_RUB: Quote(97, 510_000_000), _BOND_CNY: Quote(88, 330_000_000),
        }
        return self.quotes_by_uid.get(row["uid"], quotes.get(row.get("figi"), Quote(99)))

    def Reply(self, method, body):
        if method in _CATALOGUE_METHODS:
            assert not self.no_fetch, f"Unexpected catalogue refresh: {method}"
            if method == self.fail_fetch:
                return 400, {"code": 3, "message": "Synthetic catalogue unavailable"}
            rows = {"Shares": self.shares, "Bonds": self.bonds, "Etfs": self.etfs, "Currencies": self.currencies}
            return 200, {"instruments": rows.get(method, [])}
        if method in ("GetAccounts", "GetSandboxAccounts"):
            return 200, {"accounts": [{
                "id": _ACCOUNT, "type": "ACCOUNT_TYPE_TINKOFF", "status": "ACCOUNT_STATUS_OPEN", "name": "Fixture",
                "openedDate": "2025-01-01T00:00:00Z", "accessLevel": "ACCOUNT_ACCESS_LEVEL_FULL_ACCESS",
            }]}
        if method in ("GetPortfolio", "GetSandboxPortfolio"):
            return 200, self.portfolio
        if method in ("GetPositions", "GetSandboxPositions"):
            return 200, self.positions
        if method in ("GetOrders", "GetSandboxOrders"):
            return 200, {"orders": self.orders}
        if method in ("GetStopOrders", "GetSandboxStopOrders"):
            return 200, {"stopOrders": []}
        if method in ("PostStopOrder", "PostSandboxStopOrder"):
            reply = OrderExample("PostStopOrder")["PostStopOrderResponse"]
            reply.update(stopOrderId=f"stop-{len(self.writes)}", orderRequestId=body["orderId"])
            return 200, reply
        if method in ("GetOrderState", "GetSandboxOrderState"):
            assert self.post_response is not None, "Readback preceded submission"
            reply = OrderExample("GetOrderState")["OrderState"]
            reply.update(self.post_response, currency=self.Find(self.post_response["instrumentUid"])["currency"])
            if "figi" not in self.post_response:
                del reply["figi"]
            reply["stages"][0].update(quantity=reply["lotsExecuted"], price=reply["executedOrderPrice"])
            return 200, reply
        row = self.Find(body.get("instrumentId") or body.get("figi"))
        identity = {"instrumentUid": row["uid"], "ticker": row["ticker"], "classCode": row["classCode"]}
        if row.get("figi"):
            identity["figi"] = row["figi"]
        quote = self.QuoteFor(row)
        if method == "GetOrderBook":
            reply = {**identity, "depth": body["depth"], "bids": [], "asks": [], "priceCurrency": row["currency"]}
            if row.get("figi") not in self.empty_book:
                reply.update(bids=[{"price": quote, "quantity": "50"}], asks=[{"price": quote, "quantity": "40"}],
                             lastPrice=quote, closePrice=quote)
            return 200, reply
        if method == "GetTradingStatus":
            return 200, {**identity, "tradingStatus": row["tradingStatus"], "limitOrderAvailableFlag": True,
                         "marketOrderAvailableFlag": True, "apiTradeAvailableFlag": row["apiTradeAvailableFlag"]}
        if method == "GetCandles":
            return 200, {"candles": [], "priceCurrency": row["currency"]}
        if method == "GetBondCoupons":
            if row["figi"] in self.empty_coupons:
                return 200, {"events": []}
            return 200, {"events": [{
                "figi": row["figi"], "couponNumber": "1", "couponPeriod": 184, "couponType": "COUPON_TYPE_CONSTANT",
                "couponDate": "2031-07-04T00:00:00Z", "couponStartDate": "2031-01-01T00:00:00Z",
                "couponEndDate": "2031-07-04T00:00:00Z",
                "payOneBond": {**self.coupons_by_uid.get(row["uid"], Quote(40, 510_000_000)), "currency": row["currency"]},
            }]}
        assert method in ("PostOrder", "PostSandboxOrder"), f"Unexpected offline method: {method}"
        reply = OrderExample("PostOrder")["PostOrderResponse"]
        is_limit = body["orderType"] == "ORDER_TYPE_LIMIT"
        reply.update(identity, orderId=f"entry-{len(self.writes)}", orderRequestId=body["orderId"], lotsRequested=body["quantity"],
                     direction=body["direction"], orderType=body["orderType"], lotsExecuted="0" if is_limit else body["quantity"],
                     executionReportStatus=f"EXECUTION_REPORT_STATUS_{'NEW' if is_limit else 'FILL'}")
        if not is_limit:
            reply["executedOrderPrice"] = {**quote, "currency": row["currency"]}
        if "figi" not in identity:
            del reply["figi"]
        self.post_response = deepcopy(reply)
        return 200, reply

    def Send(self, adapter, request, **kwargs):
        assert request.url.startswith(broker.TKS_SANDBOX_REST_URL + "/")
        method = urlsplit(request.url).path.rsplit("/", 1)[-1]
        payload = json.loads(request.body)
        self.requests.append((method, payload))
        status, reply = self.Reply(method, payload)
        response = requests.Response()
        response.status_code = self.response_status.get(method, status)
        response.request = request
        response.url = request.url
        response.headers["Content-Type"] = "application/json"
        response.headers.update(self.response_headers.get(method, {}))
        evidence = {**reply, **self.overrides.get(method, {}), **self.overrides.get((method, reply.get("figi")), {})}
        for field in self.omit_fields.get(method, ()):
            evidence.pop(field, None)
        response._content = json.dumps(evidence).encode()
        response._content_consumed = True
        return response


@pytest.fixture
def model(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fixture = BrokerModel()
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", lambda adapter, request, **kwargs: fixture.Send(adapter, request, **kwargs))
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "synthetic-token")
    return fixture


def Client():
    return broker.TinkoffBrokerServer(token="synthetic-token", accountId=_ACCOUNT, sandbox=True, environ={})


def Cli(monkeypatch, *args):
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--token", "synthetic-token", "--account-id", _ACCOUNT, *args])
    with pytest.raises(SystemExit) as stopped:
        broker.Main()
    return stopped.value.code


def ResolveFailure(client, reason, **selectors):
    with pytest.raises(ValueError) as failure:
        client.ResolveInstrument(**selectors)
    assert type(failure.value).__name__ == "InstrumentSelectionError"
    assert failure.value.reason == reason
    return failure.value


def ReportRows(report):
    """Read Markdown table data by the visible column names."""

    header, _, *rows = (line.strip("|").split("|") for line in report.read_text(encoding="utf-8").splitlines()
                        if line.startswith("|"))
    return [dict(zip(map(str.strip, header), map(str.strip, row), strict=True)) for row in rows]


@pytest.mark.parametrize("reverse", [False, True])
def test_ColdAndReopenedCatalogueKeepEveryTradingListing(model, reverse):
    if reverse:
        model.shares.reverse()
        model.bonds.reverse()
    model.shares.append(deepcopy(model.Find(_T_RU)))
    client = Client()
    model.no_fetch = True
    for current in (client, Client()):
        for row in model.shares + model.bonds:
            for selectors in ({"figi": row["figi"]}, {"uid": row["uid"]}, {"ticker": row["ticker"], "class_code": row["classCode"]}):
                match = current.ResolveInstrument(**selectors)
                assert tuple(match[field] for field in ("figi", "uid", "classCode", "lot", "currency")) == tuple(
                    row[field] for field in ("figi", "uid", "classCode", "lot", "currency")
                )
        assert current.ResolveInstrument(ticker="SBER")["figi"] == _SBER
        search = current.SearchInstruments(r"^T\s", show=False)
        assert {row["figi"] for row in search["Shares"].values()} == {_T_RU, _T_US}
        ambiguous = ResolveFailure(current, "Ambiguous", ticker="T")
        assert {row["figi"] for row in ambiguous.candidates} == {_T_US, _T_RU}
        assert len(ambiguous.candidates) == 2
        for symbol in ("DIOD", "ROST", "RU000A10DT08"):
            assert len(ResolveFailure(current, "Ambiguous", ticker=symbol).candidates) == 2
    assert not model.writes


def test_StableDiagnosticDespiteReorderedRowsAndTradingFlags(model, monkeypatch, capsys):
    seen = []
    for _ in range(2):
        assert Cli(monkeypatch, "--no-cache", "--ticker", "T", "--buy-limit", "2", "18.6001") == 8
        err = capsys.readouterr().err
        for term in ("TQBR", "SPBXM", "RUB", "USD", _T_RU, _T_US, "--figi"):
            assert term.upper() in err.upper()
        seen.append(err.index(_T_RU) < err.index(_T_US))
        model.shares.reverse()
        model.Find(_T_US)["apiTradeAvailableFlag"] = False
    assert seen[0] == seen[1]
    assert not model.RequestIds("GetOrderBook") and not model.writes


@pytest.mark.parametrize(("selectors", "reason"), [
    ({"ticker": "T", "figi": _SBER}, "Conflict"),
    ({"ticker": "T", "figi": _MISSING}, "NotFound"),
    ({"ticker": "T", "class_code": "TQOY"}, "Conflict"),
    ({"figi": _T_RU, "uid": "00000000-0000-4000-8000-000000000002"}, "Conflict"),
])
def test_ExplicitSelectorsAreConjunctive(model, selectors, reason):
    ResolveFailure(Client(), reason, **selectors)
    assert not model.RequestIds("GetOrderBook") and not model.writes


@pytest.mark.parametrize("conflicting", ["figi", "lot", "currency", "classCode"])
def test_ConflictingDuplicateUIDCannotReplaceCompleteCache(model, conflicting):
    client = Client()
    cache = Path(client.iListDumpFile)
    snapshot = cache.read_bytes()
    duplicate = deepcopy(model.Find(_T_RU))
    duplicate[conflicting] = 100 if conflicting == "lot" else "contradictory"
    model.shares.append(duplicate)
    with pytest.raises((ValueError, RuntimeError)):
        client.DumpInstruments()
    assert cache.read_bytes() == snapshot
    assert not model.writes


@pytest.mark.parametrize("available", [False, True])
def test_FreshLegacyCacheCannotProveTickerUniqueness(model, available):
    cache = Path("dump.sandbox.json")
    cache.write_text(json.dumps({"Shares": {"T": model.Find(_T_RU)}}), encoding="utf-8")
    previous = cache.read_bytes()
    if available:
        client = Client()
        ResolveFailure(client, "Ambiguous", ticker="T")
        assert json.loads(cache.read_text(encoding="utf-8"))["schema_version"] == 2
    else:
        model.fail_fetch = "Shares"
        with pytest.raises(RuntimeError, match="Shares"):
            Client()
        assert cache.read_bytes() == previous
    assert any(method == "Shares" for method, _ in model.requests)
    assert not model.writes


@pytest.mark.parametrize("entry_point", ["cli", "sdk"])
@pytest.mark.parametrize("target", [_T_RU, _T_US])
def test_ProtectedTradeKeepsSelectedListingAndExactQuotes(model, monkeypatch, entry_point, target):
    row = model.Find(target)
    lots = "3"
    tp, sl = ("110.1234", "90.4321") if target == _T_RU else ("20.1234", "17.4321")
    prices = [Quote(110, 123_400_000), Quote(90, 432_100_000)] if target == _T_RU else [
        Quote(20, 123_400_000), Quote(17, 432_100_000),
    ]
    if entry_point == "cli":
        assert Cli(monkeypatch, "--ticker", "T", "--class-code", row["classCode"], "--buy", lots, tp, sl) == 0
    else:
        client = Client()
        client.uid = row["uid"]
        receipt = client.Buy(int(lots), tp=tp, sl=sl)
        assert receipt["figi"] == target and not client.Paused
        assert receipt["executedOrderPrice"]["currency"] == row["currency"]
    assert [method for method, _ in model.writes] == ["PostOrder", "PostStopOrder", "PostStopOrder"]
    order, profit, loss = [body for _, body in model.writes]
    selected_ids = {row["uid"], target}
    book_ids = model.RequestIds("GetOrderBook")
    assert book_ids and set(book_ids) <= selected_ids
    assert {body["instrumentId"] for body in (order, profit, loss)} <= selected_ids
    assert all(body["quantity"] == lots and body["accountId"] == _ACCOUNT for body in (order, profit, loss))
    assert order["direction"] == "ORDER_DIRECTION_BUY" and "price" not in order
    assert [item["stopOrderType"] for item in (profit, loss)] == ["STOP_ORDER_TYPE_TAKE_PROFIT", "STOP_ORDER_TYPE_STOP_LOSS"]
    assert all(item["direction"] == "STOP_ORDER_DIRECTION_SELL" for item in (profit, loss))
    assert [item["stopPrice"] for item in (profit, loss)] == prices
    assert [item["price"] for item in (profit, loss)] == prices
    assert len({item["orderId"] for item in (order, profit, loss)}) == 3
    state, = [payload for method, payload in model.requests if method == "GetOrderState"]
    assert state == {"accountId": _ACCOUNT, "orderId": "entry-1", "orderIdType": "ORDER_ID_TYPE_EXCHANGE"}


def test_SDKSelectionDoesNotCarryStaleSelectorsIntoNextOrder(model):
    client = Client()
    client.figi = _T_RU
    assert client.SearchByFIGI()["figi"] == _T_RU
    client.ticker = "SBER"
    assert client.BuyLimit(2, "249.0102")["figi"] == _SBER
    client.figi = _T_US
    assert client.BuyLimit(3, "18.0102")["figi"] == _T_US
    client.ticker = "T"
    with pytest.raises(ValueError) as failure:
        client.BuyStop(1, "20.0001")
    assert type(failure.value).__name__ == "InstrumentSelectionError" and failure.value.reason == "Ambiguous"
    assert [method for method, _ in model.writes] == ["PostOrder", "PostOrder"]
    for (_, order), figi, quantity, price in zip(model.writes, (_SBER, _T_US), ("2", "3"),
                                                 (Quote(249, 10_200_000), Quote(18, 10_200_000)), strict=True):
        assert order["instrumentId"] in {figi, model.Find(figi)["uid"]}
        assert order["quantity"] == quantity and order["price"] == price


@pytest.mark.parametrize("options", [
    ("--buy", "1", "110", "90"), ("--buy-stop", "1", "110"), ("--sell-limit", "1", "110"),
])
def test_AmbiguousTradeMakesNoBrokerWrites(model, monkeypatch, options):
    assert Cli(monkeypatch, "--ticker", "T", *options) == 8
    assert not model.RequestIds("GetOrderBook") and not model.writes


@pytest.mark.parametrize(("selectors", "expected"), [
    (("--ticker", "T", "--figi", _T_RU), _T_RU),
    (("--uid", "00000000-0000-4000-8000-000000000002"), _T_US),
    (("--ticker", "T", "--figi", _SBER), None),
    (("--ticker", "T", "--figi", _MISSING), None),
    (("--figi", _T_RU, "--uid", "00000000-0000-4000-8000-000000000002"), None),
])
def test_CLIOrderHonorsEveryExplicitSelector(model, monkeypatch, capsys, selectors, expected):
    rc = Cli(monkeypatch, *selectors, "--buy-limit", "2", "18.1234")
    if expected is None:
        assert rc == 8 and capsys.readouterr().err
        assert not model.RequestIds("GetOrderBook") and not model.writes
    else:
        assert rc == 0
        (_, order), = model.writes
        assert order["instrumentId"] in {expected, model.Find(expected)["uid"]}
        assert order["quantity"] == "2" and order["price"] == Quote(18, 123_400_000)


@pytest.mark.parametrize(("method", "field"), [
    ("GetOrderBook", "instrumentUid"), ("GetOrderBook", "classCode"),
    ("PostOrder", "instrumentUid"), ("GetOrderState", "figi"), ("GetOrderState", "classCode"),
])
def test_ForeignSameTickerReplyCannotAuthorizeFurtherWrites(model, monkeypatch, method, field):
    rival = model.Find(_T_US)
    model.overrides[method] = {field: rival["uid"] if field == "instrumentUid" else rival[field]}
    assert Cli(monkeypatch, "--figi", _T_RU, "--buy", "2", "110", "90") != 0
    assert [rpc for rpc, _ in model.writes] == ([] if method == "GetOrderBook" else ["PostOrder"])


def test_CloseUsesPositionIdentityAndAvailableLots(model):
    selected = model.Find(_T_RU)
    position = {"figi": _T_RU, "instrumentUid": selected["uid"], "ticker": "T", "classCode": "TQBR", "instrumentType": "share"}
    money = {**Quote(100, 123_400_000), "currency": "rub"}
    total = {**Quote(3_003, 702_000_000), "currency": "rub"}
    model.portfolio = {
        **dict.fromkeys(("totalAmountCurrencies", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures"),
                        {**Quote(0), "currency": "rub"}),
        "accountId": _ACCOUNT, "totalAmountPortfolio": total, "totalAmountShares": total,
        "positions": [{**position, "quantity": Quote(30), "quantityLots": Quote(3), "currentPrice": money,
                       "averagePositionPrice": money}],
    }
    model.positions = {"securities": [{**position, "balance": "20", "blocked": "10"}]}
    client = Client()
    portfolio = client.Overview(show=False)
    holding, = portfolio["stat"]["Shares"]
    assert (holding["figi"], holding["lotSize"], holding["availableLots"], holding["currency"]) == (_T_RU, 10, 2, "rub")
    client.CloseTrades([holding["figi"]], portfolio)
    (method, order), = model.writes
    assert method == "PostOrder" and order["instrumentId"] in {_T_RU, selected["uid"]}
    assert order["quantity"] == "2" and order["direction"] == "ORDER_DIRECTION_SELL"


def test_InfoFailureCannotLookLikeFreshReport(model, monkeypatch, capsys):
    report = Path("info.md")
    report.write_text("previous info\n", encoding="utf-8")
    assert Cli(monkeypatch, "--info", "--ticker", _MISSING, "--output", str(report)) == 8
    assert _MISSING in capsys.readouterr().err
    assert report.read_text(encoding="utf-8") == "previous info\n"
    assert not model.RequestIds("GetOrderBook")
    assert Cli(monkeypatch, "--info", "--figi", _T_RU, "--output", str(report)) == 0
    info = report.read_text(encoding="utf-8")
    assert _T_RU in info and _T_US not in info and "T Technologies" in info


@pytest.mark.parametrize(("targets", "expected_code"), [((_MISSING,), 8), ((_SBER, "T", _MISSING), 10)])
def test_PricesReportPreservesFailuresAndPublishesOnlyResolvedRows(model, monkeypatch, capsys, targets, expected_code):
    report = Path("prices.md")
    report.write_bytes(b"previous prices\n")
    assert Cli(monkeypatch, "--prices", *targets, "--output", str(report)) == expected_code
    diagnostics = capsys.readouterr().err
    assert _MISSING in diagnostics
    if expected_code == 8:
        assert report.read_bytes() == b"previous prices\n"
        assert not model.RequestIds("GetOrderBook")
    else:
        prices = report.read_text(encoding="utf-8")
        assert _SBER in prices and _T_RU not in prices and _T_US not in prices and "previous prices" not in prices
        assert _T_RU in diagnostics and _T_US in diagnostics
        assert model.RequestIds("GetOrderBook") in ([_SBER], [model.Find(_SBER)["uid"]])


@pytest.mark.parametrize("report_flag", ["--calendar", "--bonds-xlsx"])
@pytest.mark.parametrize("partial", [False, True])
def test_BondReportsIdentifyMissingTargetsAndKeepBothOFZ(model, monkeypatch, capsys, report_flag, partial):
    report = Path("bonds.xlsx" if report_flag == "--bonds-xlsx" else "calendar.md")
    report.write_bytes(b"previous report\n")
    targets = ["SU29027RMFS8", _LONG, "SU26238RMFS4", _MISSING] if partial else [_MISSING]
    assert Cli(monkeypatch, report_flag, *targets, "--output", str(report)) == (10 if partial else 8)
    assert _MISSING in capsys.readouterr().err
    if not partial:
        assert report.read_bytes() == b"previous report\n"
        assert not model.RequestIds("GetBondCoupons")
        return
    coupons = model.RequestIds("GetBondCoupons")
    assert len(coupons) == 2 and {model.Find(identifier)["figi"] for identifier in coupons} == {_LONG, _SHORT}
    if report_flag == "--bonds-xlsx":
        workbook = load_workbook(report, read_only=True)
        try:
            entries = {str(cell) for page in workbook for row in page.values for cell in row}
            assert {_LONG, _SHORT} <= entries
        finally:
            workbook.close()
    else:
        calendar = report.read_text(encoding="utf-8")
        assert "SU29027RMFS8" in calendar and "SU26238RMFS4" in calendar and "previous report" not in calendar


def test_KnownInstrumentWithoutQuotesOrCouponsIsNotUnknown(model, monkeypatch, capsys):
    model.empty_book.add(_SBER)
    model.empty_coupons.add(_LONG)
    assert Cli(monkeypatch, "--prices", _SBER, "--output", "empty-book.md") == 0
    assert _SBER in Path("empty-book.md").read_text(encoding="utf-8")
    assert Cli(monkeypatch, "--calendar", _LONG, "--output", "empty-coupons.md") == 0
    assert _LONG not in capsys.readouterr().err
    assert len(model.RequestIds("GetBondCoupons")) == 1


def test_WrongEnvironmentSnapshotCannotSupplyTradeTerms(model):
    client = Client()
    cache = Path(client.iListDumpFile)
    envelope = json.loads(cache.read_text(encoding="utf-8"))
    envelope["scope"] = broker.TKS_PRODUCTION_REST_URL
    cache.write_text(json.dumps(envelope), encoding="utf-8")
    model.requests.clear()
    model.Find(_T_RU)["lot"] = 20
    sandbox = Client()
    assert sandbox.ResolveInstrument(figi=_T_RU)["lot"] == 20
    assert json.loads(cache.read_text(encoding="utf-8"))["scope"] == broker.TKS_SANDBOX_REST_URL
    assert sum(method == "Shares" for method, _ in model.requests) == 1
    assert not model.writes


def test_HistoryReadsOnlyTheExplicitListing(model):
    client = Client()
    client.ticker = "T"
    with pytest.raises(ValueError) as failure:
        client.History("2026-01-05", "2026-01-05", show=False)
    assert getattr(failure.value, "reason", None) == "Ambiguous"
    assert model.RequestIds("GetCandles") == []
    client.ticker = ""
    client.uid = model.Find(_T_RU)["uid"]
    assert client.History("2026-01-05", "2026-01-05", show=False).empty
    assert model.RequestIds("GetCandles") in ([_T_RU], [model.Find(_T_RU)["uid"]])
    assert not model.writes


def test_AllBondExportKeepsBothListingsOfOneIssue(model, monkeypatch):
    report = Path("all-bonds.xlsx")
    assert Cli(monkeypatch, "--bonds-xlsx", "--output", str(report)) == 0
    coupon_requests = model.RequestIds("GetBondCoupons")
    assert len(coupon_requests) == 4
    assert {model.Find(identifier)["figi"] for identifier in coupon_requests} == {_LONG, _SHORT, _BOND_RUB, _BOND_CNY}
    workbook = load_workbook(report, read_only=True)
    try:
        rows = list(workbook.worksheets[0].values)
        figi_col, class_col, currency_col = (rows[0].index(field) for field in ("figi", "classCode", "currency"))
        identity = {(row[figi_col], row[class_col], row[currency_col]) for row in rows[1:]}
        assert {(_BOND_RUB, "TQCB", "rub"), (_BOND_CNY, "TQOY", "cny")} <= identity
    finally:
        workbook.close()


def test_ExplicitTargetCannotBeCombinedWithPositionBatch(model, monkeypatch, capsys):
    assert Cli(monkeypatch, "--figi", _T_RU, "--close-trades", "SBER") == 2
    assert "target" in capsys.readouterr().err.lower()
    assert model.requests == []


def test_TickerAliasDoesNotOverrideNativeTicker(model, monkeypatch, capsys):
    canonical = ListingRow(13, "QA-USD-PAIR", "USD000UTSTOM", "CETS", "rub", 1000, "US Dollar")
    native = ListingRow(14, "QA-USD-SHARE", "USD", "SPBXM", "usd", 1, "A synthetic share")
    model.shares.extend((canonical, native))
    assert Cli(monkeypatch, "--ticker", "USD", "--buy-limit", "1", "92.1234") == 8
    diagnostics = capsys.readouterr().err
    assert canonical["figi"] in diagnostics and native["figi"] in diagnostics
    assert not model.RequestIds("GetOrderBook") and not model.writes


@pytest.mark.parametrize("change", ["matched-row", "mutate-other-row", "replace-other-row"])
def test_EqualSizeCatalogueIdentityEditCannotProveUniqueness(model, change):
    client = Client()
    client.ticker = "SBER"
    shares = client.iList["Shares"]
    if change == "matched-row":
        shares["SBER"]["ticker"] = "T"
    else:
        rival_key = next(key for key, row in shares.items() if row["figi"] == _T_US)
        if change == "replace-other-row":
            shares[rival_key] = {**shares[rival_key], "ticker": "SBER"}
        else:
            shares[rival_key]["ticker"] = "SBER"
    with pytest.raises(ValueError) as failure:
        client.BuyLimit(1, "200")
    assert getattr(failure.value, "reason", None) in ("Conflict", "Ambiguous", "NotFound")
    assert not model.RequestIds("GetOrderBook") and not model.writes


def test_PartialQuoteCannotAuthorizeWrite(model, monkeypatch):
    model.overrides["GetOrderBook"] = {"asks": [{"price": Quote(100), "quantity": "2"}, {"quantity": "1"}]}
    assert Cli(monkeypatch, "--figi", _T_RU, "--buy-limit", "1", "100") != 0
    assert len(model.RequestIds("GetOrderBook")) == 1
    assert not model.writes


def test_AnonymousBookCannotAuthorizeTrade(model, monkeypatch):
    model.omit_fields["GetOrderBook"] = ("figi", "instrumentUid")
    assert Cli(monkeypatch, "--figi", _T_RU, "--buy-limit", "1", "100") != 0
    assert len(model.RequestIds("GetOrderBook")) == 1
    assert not model.writes


@pytest.mark.parametrize(("status", "content_range"), [(200, True), (206, True), (206, False)])
def test_PartialCatalogueCannotPublishIncompleteSnapshot(model, status, content_range):
    client = Client()
    snapshot = Path(client.iListDumpFile)
    original = snapshot.read_bytes()
    model.shares.pop(0)
    model.response_status["Shares"] = status
    if content_range:
        model.response_headers["Shares"] = {"Content-Range": "bytes 0-152/500"}
    with pytest.raises((ValueError, RuntimeError), match="Shares|catalogue"):
        client.DumpInstruments()
    assert snapshot.read_bytes() == original
    assert not model.writes


def test_UIDOnlyListingCanBeSelectedAndTraded(model, monkeypatch):
    row = UIDOnlyRow(15, "UIDONLY")
    model.shares.append(row)
    assert Client().ResolveInstrument(uid=row["uid"])["lot"] == 5
    assert Cli(monkeypatch, "--uid", row["uid"], "--buy-limit", "2", "100.1001") == 0
    assert model.RequestIds("GetOrderBook") == [row["uid"]]
    (method, order), = model.writes
    assert method == "PostOrder" and order["instrumentId"] == row["uid"] and order["quantity"] == "2"


def test_ForeignExecutionCurrencyCannotAuthorizeProtection(model, monkeypatch):
    model.overrides["PostOrder"] = {"executedOrderPrice": {**Quote(100, 123_400_000), "currency": "usd"}}
    assert Cli(monkeypatch, "--figi", _T_RU, "--buy", "2", "110", "90") != 0
    assert [rpc for rpc, _ in model.writes] == ["PostOrder"]


def test_ExplicitNativeSelectorIgnoresTextInOtherFields(model):
    first = model.Find(_T_RU)
    rival = model.Find(_T_US)
    rival.update(ticker=first["figi"], figi=first["uid"], uid=first["figi"])
    client = Client()
    assert client.ResolveInstrument(figi=first["figi"])["uid"] == first["uid"]
    assert client.ResolveInstrument(uid=first["uid"])["figi"] == first["figi"]
    assert client.ResolveInstrument(ticker=first["figi"])["figi"] == first["uid"]
    ResolveFailure(client, "Conflict", uid=first["uid"], figi=first["uid"])
    assert not model.writes


def test_WrongBookCurrencyCannotAuthorizeShareOrder(model, monkeypatch):
    model.overrides["GetOrderBook"] = {"priceCurrency": "usd"}
    assert Cli(monkeypatch, "--figi", _T_RU, "--buy-limit", "1", "100") != 0
    assert len(model.RequestIds("GetOrderBook")) == 1
    assert not model.writes


def test_ErrorHTTPStatusCannotTurnSingleListingIntoTradeEvidence(model, monkeypatch):
    model.shares = [model.Find(_T_RU)]
    model.response_status["Shares"] = 400
    assert Cli(monkeypatch, "--ticker", "T", "--buy-limit", "1", "100") != 0
    assert any(method == "Shares" for method, _ in model.requests)
    assert not list(Path.cwd().glob("dump*.json"))
    assert not model.RequestIds("GetOrderBook") and not model.writes


def test_UIDOnlyPortfolioDoesNotMatchUnrelatedEmptyFIGI(model):
    selected, rival = UIDOnlyRow(15, "UIDONLY"), UIDOnlyRow(16, "OTHERUID")
    model.shares.extend((selected, rival))
    client = Client()
    client.uid = selected["uid"]
    held = {"figi": "", "instrumentUid": rival["uid"], "ticker": rival["ticker"]}
    stats = {section: [] for section in broker.TKS_INSTRUMENTS}
    stats["Shares"].append(held)
    portfolio = {"stat": stats}
    assert client.GetInstrumentFromPortfolio(portfolio) is None
    matching = {"figi": "", "instrumentUid": selected["uid"], "ticker": selected["ticker"]}
    stats["Shares"].append(matching)
    assert client.GetInstrumentFromPortfolio(portfolio) == matching
    assert not model.writes


@pytest.mark.parametrize("status", [200, 206])
def test_PartialTradingStatusCannotPublishInfo(model, monkeypatch, capsys, status):
    report = Path("status.md")
    report.write_bytes(b"previous status\n")
    if status == 206:
        model.response_status["GetTradingStatus"] = status
        model.response_headers["GetTradingStatus"] = {"Content-Range": "bytes 0-152/500"}
    else:
        model.overrides["GetTradingStatus"] = {"isPartial": True}
    assert Cli(monkeypatch, "--info", "--figi", _T_RU, "--output", str(report)) != 0
    assert capsys.readouterr().err
    assert len(model.RequestIds("GetTradingStatus")) == 1
    assert report.read_bytes() == b"previous status\n" and not model.writes


def test_BondInfoLabelsPartialCouponEvidence(model, monkeypatch, capsys):
    report = Path("bond-info.md")
    model.overrides["GetBondCoupons"] = {"isPartial": True}

    assert Cli(monkeypatch, "--info", "--figi", _LONG, "--output", str(report)) == 70
    assert _LONG in capsys.readouterr().err
    text = report.read_text(encoding="utf-8").lower()
    assert "40.51 rub" in text
    assert any("coupon" in line and ("incomplete" in line or "partial" in line) for line in text.splitlines())
    target, = model.RequestIds("GetBondCoupons")
    assert target in {_LONG, model.Find(_LONG)["uid"]}
    assert not model.writes


@pytest.mark.parametrize("partial", [False, True])
def test_PricesIdentifyConflictingBooksWithoutLosingValidQuotes(model, monkeypatch, capsys, partial):
    report = Path("prices.md")
    report.write_bytes(b"previous prices\n")
    model.overrides[("GetOrderBook", _T_RU)] = {"instrumentUid": model.Find(_T_US)["uid"]}
    targets = [_T_RU, _SBER] if partial else [_T_RU]
    assert Cli(monkeypatch, "--prices", *targets, "--output", str(report)) == (70 if partial else 68)
    assert _T_RU in capsys.readouterr().err
    assert not model.writes
    if partial:
        text = report.read_text(encoding="utf-8")
        assert _SBER in text and _T_RU not in text and "previous prices" not in text
    else:
        assert report.read_bytes() == b"previous prices\n"


def test_PricesAcceptUIDOnlyListingsAlongsideFIGI(model, monkeypatch):
    row = UIDOnlyRow(15, "UIDONLY")
    model.shares.append(row)
    report = Path("prices.md")
    assert Cli(monkeypatch, "--prices", row["uid"], _SBER, "--output", str(report)) == 0
    text = report.read_text(encoding="utf-8")
    assert row["uid"] in text and row["ticker"] in text and _SBER in text
    first, second = model.RequestIds("GetOrderBook")
    assert first == row["uid"] and second in {_SBER, model.Find(_SBER)["uid"]}
    assert not model.writes


def Candle():
    return {
        "open": Quote(100, 100_000), "high": Quote(101), "low": Quote(99), "close": Quote(100, 100_000),
        "volume": "12", "time": "2026-01-05T12:00:00Z", "isComplete": True,
    }


@pytest.mark.parametrize("status", [200, 206])
def test_PartialCandlesCannotPublishHistory(model, monkeypatch, capsys, status):
    report = Path("history.csv")
    model.response_status["GetCandles"] = status
    model.overrides["GetCandles"] = {"candles": [Candle()]}
    if status == 200:
        report.write_bytes(b"previous candles\n")
        model.overrides["GetCandles"]["isPartial"] = True
    assert Cli(monkeypatch, "--figi", _T_RU, "--history", "2026-01-05", "2026-01-05", "--output", str(report)) != 0
    assert capsys.readouterr().err and not model.writes
    assert len(model.RequestIds("GetCandles")) == 1
    if status == 200:
        assert report.read_bytes() == b"previous candles\n"
    else:
        assert not report.exists()


@pytest.mark.parametrize("figi", [_T_RU, _T_US, _SBER])
def test_HistoryResumeCannotMergeUnidentifiedCSVAcrossSameTicker(model, monkeypatch, capsys, figi):
    report = Path("resume.csv")
    previous = b"2026.01.05,10:00,42.0,43.0,41.0,42.0,10\n2026.01.05,11:00,42.0,43.0,41.0,42.0,10\n"
    report.write_bytes(previous)
    model.overrides["GetCandles"] = {"candles": [Candle()]}
    code = Cli(monkeypatch, "--figi", figi, "--history", "2026-01-05", "2026-01-05", "--only-missing", "--output", str(report))
    if figi == _SBER:
        assert code == 0
        data = report.read_bytes()
        assert data.startswith(previous.splitlines(keepends=True)[0]) and b"12:00,100.0001" in data
        assert len(model.RequestIds("GetCandles")) == 1
    else:
        assert code != 0 and capsys.readouterr().err
        assert report.read_bytes() == previous
        assert not model.RequestIds("GetCandles")
    assert not model.writes


@pytest.mark.parametrize(("class_code", "figi"), [("TQBR", _T_RU), ("SPBXM", _T_US)])
@pytest.mark.parametrize("command", [("--price",), ("--buy-limit", "2", "19.4321")], ids=["read", "trade"])
def test_QualifiedTickerRoutesOnlyTheSpecifiedBoard(model, monkeypatch, class_code, figi, command):
    assert Cli(monkeypatch, "-t", f"T:{class_code}", *command) == 0
    accepted_ids = {figi, model.Find(figi)["uid"]}
    book, = model.RequestIds("GetOrderBook")
    assert book in accepted_ids
    if command[0] == "--price":
        assert not model.writes
    else:
        (method, order), = model.writes
        assert method == "PostOrder" and order["instrumentId"] in accepted_ids
        assert order["quantity"] == "2" and order["price"] == Quote(19, 432_100_000)


def test_QualifiedTickerAcceptsMatchingExplicitSelectors(model, monkeypatch):
    assert Cli(monkeypatch, "-t", "T:SPBXM", "--class-code", "spbxm", "--figi", _T_US, "--price") == 0
    book, = model.RequestIds("GetOrderBook")
    assert book in {_T_US, model.Find(_T_US)["uid"]}
    assert not model.writes


@pytest.mark.parametrize("selectors", [
    ("-t", "T:UNKNOWN"),
    ("-t", "T:UNKNOWN", "--figi", _T_RU),
    ("-t", "T:UNKNOWN", "--class-code", "TQBR"),
    ("-t", "T:TQBR", "--class-code", "SPBXM"),
    ("-t", "T:TQBR", "--figi", _T_US),
    ("-t", "T:SPBXM", "--figi", _MISSING),
])
@pytest.mark.parametrize("command", [("--price",), ("--buy", "1", "110", "90")], ids=["read", "trade"])
def test_QualifiedTickerRefusesUnknownOrConflictingSelectors(model, monkeypatch, capsys, selectors, command):
    assert Cli(monkeypatch, *selectors, *command) != 0
    assert capsys.readouterr().err
    assert all(method in _CATALOGUE_METHODS for method, _ in model.requests)
    assert not model.writes


def test_QualifiedBatchPricesKeepBothTradingBoards(model, monkeypatch):
    report = Path("qualified-prices.md")
    assert Cli(monkeypatch, "--prices", "SBER", "T:TQBR", "T:SPBXM", "--output", str(report)) == 0
    rows = ReportRows(report)
    assert len(rows) == 3
    assert {row["FIGI"]: (row["Ticker"], row["Curr."].lower(), Decimal(row["Last price"]), row["Class"], row["UID"])
            for row in rows} == {
        _SBER: ("SBER", "rub", Decimal(250), "TQBR", model.Find(_SBER)["uid"]),
        _T_RU: ("T", "rub", Decimal("100.1234"), "TQBR", model.Find(_T_RU)["uid"]),
        _T_US: ("T", "usd", Decimal("18.6543"), "SPBXM", model.Find(_T_US)["uid"]),
    }
    books = model.RequestIds("GetOrderBook")
    assert len(books) == 3 and {model.Find(identifier)["figi"] for identifier in books} == {_SBER, _T_RU, _T_US}
    assert not model.writes


@pytest.mark.parametrize(("ticker", "figi"), [("SBER", _SBER), ("TMON@", _TMON)])
def test_UnqualifiedUniqueTickerRemainsLiteral(model, monkeypatch, ticker, figi):
    assert Client().ResolveInstrument(ticker=ticker)["figi"] == figi
    assert Cli(monkeypatch, "-t", ticker, "--price") == 0
    book, = model.RequestIds("GetOrderBook")
    assert book in {figi, model.Find(figi)["uid"]}
    assert not model.writes


@pytest.mark.parametrize(("class_code", "figi"), [("TQBR", _T_RU), ("SPBXM", _T_US)])
def test_SDKAcceptsBothClassCodeSpellings(model, class_code, figi):
    client = Client()
    assert client.ResolveInstrument(ticker="T", class_code=class_code)["figi"] == figi
    assert client.ResolveInstrument(ticker="T", classCode=class_code)["figi"] == figi
    assert client.ResolveInstrument(ticker="T", class_code=class_code, classCode=class_code.lower())["figi"] == figi
    assert all(method in _CATALOGUE_METHODS for method, _ in model.requests)


@pytest.mark.parametrize("selectors", [
    {"class_code": "TQBR", "classCode": "SPBXM"},
    {"classCode": "SPBXM", "figi": _T_RU},
])
def test_SDKRejectsContradictoryClassAliasesAndFIGI(model, selectors):
    ResolveFailure(Client(), "Conflict", ticker="T", **selectors)
    assert all(method in _CATALOGUE_METHODS for method, _ in model.requests)


@pytest.mark.parametrize("command", [("--price",), ("--buy-limit", "1", "100")], ids=["read", "trade"])
def test_AmbiguousTickerExplainsBothBoardsWithReadOnlySandboxExamples(model, monkeypatch, capsys, command):
    Client()
    model.requests.clear()
    model.no_fetch = True

    assert Cli(monkeypatch, "-t", "T", *command) == 8
    diagnostics = capsys.readouterr().err
    assert not model.requests
    assert "synthetic-token" not in diagnostics and _ACCOUNT not in diagnostics
    table = diagnostics.splitlines()
    assert any(all(field in line.lower() for field in ("ticker", "currency", "figi", "name"))
               and ("board" in line.lower() or "class" in line.lower()) for line in table)
    for figi, board, currency, name in ((_T_RU, "TQBR", "rub", "T Technologies"), (_T_US, "SPBXM", "usd", "AT&T")):
        assert any(re.match(r"^\s*[|│]?\s*T(?:\s|[|│])", line) and all(field.casefold() in line.casefold()
                   for field in (figi, board, currency, name)) for line in table)

    examples = []
    for line in table:
        _, separator, example = line.partition("tksbrokerapi ")
        if separator:
            examples.append(shlex.split(example.rstrip("`'\". ")))

    assert {target for example in examples for target in example if target in {"T:TQBR", "T:SPBXM"}} == {"T:TQBR", "T:SPBXM"}
    assert any("--figi" in example and _T_RU in example for example in examples)
    allowed = {"--sandbox", "--price", "--ticker", "-t", "--class-code", "--figi", "-f", "--uid",
               "T:TQBR", "T:SPBXM", "T", "TQBR", "SPBXM", _T_RU, _T_US,
               model.Find(_T_RU)["uid"], model.Find(_T_US)["uid"]}
    for example in examples:
        assert {"--sandbox", "--price"} <= set(example) <= allowed


@pytest.mark.parametrize("shared", [False, True])
def test_PortfolioCalendarUsesExactHeldBondUID(model, shared):
    row = model.Find(_BOND_RUB)
    if shared:
        BondPairWithSharedFIGI(model)
        model.bonds.reverse()
    position = {"figi": row["figi"], "instrumentUid": row["uid"], "ticker": row["ticker"],
                "classCode": row["classCode"], "instrumentType": "bond"}
    total = {**Quote(9_751), "currency": "rub"}
    model.portfolio = {
        **{key: {**Quote(0), "currency": "rub"}
           for key in ("totalAmountCurrencies", "totalAmountShares", "totalAmountEtf", "totalAmountFutures")},
        "accountId": _ACCOUNT, "totalAmountPortfolio": total, "totalAmountBonds": total,
        "positions": [{**position, "quantity": Quote(10), "quantityLots": Quote(1),
                       "currentPrice": {**Quote(975, 100_000_000), "currency": "rub"}}],
    }
    model.positions = {"securities": [{**position, "balance": "10", "blocked": "0"}]}
    client = Client()

    view = client.Overview(details="calendar", show=True)

    assert view["analytics"]["bondsCalendar"][["uid", "figi"]].values.tolist() == [[row["uid"], row["figi"]]]
    assert model.RequestIds("GetBondCoupons") == [row["uid"]]
    calendar = Path(client.overviewBondsCalendarFile).read_text(encoding="utf-8")
    assert row["figi"] in calendar and _BOND_CNY not in calendar
    assert "40.51 rub" in calendar and "34.12 cny" not in calendar
    assert not model.writes


def test_HistoryUpdaterKeepsQualifiedSelectorsAndUsesSeparateSafePaths(tmp_path, monkeypatch):
    expected = {"T:TQBR": "T%3ATQBR_hour.csv", "T:SPBXM": "T%3ASPBXM_hour.csv", "TMON@": "TMON@_hour.csv"}
    captured = []

    def ClientForHistory(*args, **kwargs):
        client = Mock()

        def Save(**options):
            path = Path(client.historyFile)
            captured.append((client.ticker, path, options["interval"]))
            if path.parent == tmp_path:
                path.write_text(client.ticker + "\n", encoding="utf-8")

        client.History.side_effect = Save
        return client

    monkeypatch.setattr(broker, "TinkoffBrokerServer", ClientForHistory)
    options = {"token": "synthetic-token", "sandbox": True, "outputDir": tmp_path, "interval": "hour"}
    outcomes = [broker._HistoryAutoUpdaterWrapper({"ticker": ticker, "kwargs": options}) for ticker in expected]

    assert captured == [(ticker, tmp_path / filename, "hour") for ticker, filename in expected.items()]
    assert outcomes == ["updated"] * len(expected)
    assert {path.name: path.read_text(encoding="utf-8") for path in tmp_path.iterdir()} == {
        filename: ticker + "\n" for ticker, filename in expected.items()
    }


def test_AliasBoardCollisionSuggestsOnlyExactPriceCommands(model, monkeypatch, capsys):
    pair = ListingRow(18, "QA-HKD-TOM", "HKDRUB_TOM", "CETS", "rub", 1000, "Synthetic dollar pair")
    native = ListingRow(19, "QA-HKD-NATIVE", "HKD", "CETS", "rub", 1, "Synthetic literal HKD")
    model.currencies.append(pair)
    assert Client().ResolveInstrument(ticker="HKD")["figi"] == pair["figi"]
    model.currencies.append(native)
    model.requests.clear()

    assert Cli(monkeypatch, "--no-cache", "-t", "HKD", "--price") == 8
    diagnostics = capsys.readouterr().err
    assert all(method in _CATALOGUE_METHODS for method, _ in model.requests)
    assert pair["figi"] in diagnostics and native["figi"] in diagnostics

    selected = set()
    for line in diagnostics.splitlines():
        _, separator, example = line.partition("tksbrokerapi ")
        if not separator:
            continue
        arguments = shlex.split(example.rstrip("`'\". "))
        assert "HKD:CETS" not in arguments and {"--sandbox", "--price"} <= set(arguments)
        model.requests.clear()
        assert Cli(monkeypatch, *(value for value in arguments if value != "--sandbox")) == 0
        target, = model.RequestIds("GetOrderBook")
        selected.add(model.Find(target)["figi"])
        assert not model.writes

    assert selected == {pair["figi"], native["figi"]}


def test_CloseTradesReportsUnknownQualifiedTargetWithoutEchoingIt(model, monkeypatch, capsys):
    Client()
    model.requests.clear()

    assert Cli(monkeypatch, "--close-trades", "T:UNKNOWN") != 0
    diagnostics = capsys.readouterr().err
    assert all(fragment in diagnostics.lower() for fragment in ("item 1", "notfound", "class"))
    assert "UNKNOWN" not in diagnostics and "t:unknown" not in diagnostics.lower()
    assert not model.requests


def SharePairWithSharedFIGI(model, *, same_board=False):
    first, second = model.Find(_T_RU), model.Find(_T_US)
    if same_board:
        second.update(dict(first, uid=second["uid"], name="Another listing on the same board"))
    first["figi"] = second["figi"] = _SHARED_SHARE
    model.quotes_by_uid.update({first["uid"]: Quote(100, 123_400_000), second["uid"]: Quote(18, 654_300_000)})
    return first, second


def BondPairWithSharedFIGI(model):
    first, second = model.Find(_BOND_RUB), model.Find(_BOND_CNY)
    first["figi"] = second["figi"] = _SHARED_BOND
    model.coupons_by_uid[second["uid"]] = Quote(34, 120_000_000)
    return first, second


@pytest.mark.parametrize("reverse", [False, True])
@pytest.mark.parametrize("stale", [False, True])
def test_SharedFIGICatalogueLoadsRefreshesAndReopens(model, stale, reverse):
    if stale:
        cache = Path(Client().iListDumpFile)
        previous_day = time() - 172_800
        os.utime(cache, (previous_day, previous_day))
        model.requests.clear()
    first, second = SharePairWithSharedFIGI(model)
    bonds = BondPairWithSharedFIGI(model)
    fund = ListingRow(20, _SHARED_SHARE, "QAFUND", "TQTF", "rub", 1, "Synthetic fund")
    model.etfs.append(fund)
    model.shares.append(deepcopy(first))
    if reverse:
        model.shares.reverse()
        model.bonds.reverse()
    current = Client()
    assert {rpc for rpc, _ in model.requests} == _CATALOGUE_METHODS
    model.no_fetch = True
    for client in (current, Client()):
        failure = ResolveFailure(client, "Ambiguous", figi=_SHARED_SHARE)
        assert {candidate["uid"] for candidate in failure.candidates} == {first["uid"], second["uid"], fund["uid"]}
        assert len(failure.candidates) == 3
        for row in (first, second, fund, *bonds):
            for selection in ({"uid": row["uid"], "figi": row["figi"]},
                              {"ticker": f"{row['ticker']}:{row['classCode']}", "figi": row["figi"]}):
                result = client.ResolveInstrument(**selection)
                assert {field: result[field] for field in ("uid", "figi", "lot", "currency")} == {
                    field: row[field] for field in ("uid", "figi", "lot", "currency")
                }
        ResolveFailure(client, "Conflict", uid=first["uid"], ticker="T:SPBXM", figi=_SHARED_SHARE)
        ResolveFailure(client, "NotFound", uid=first["uid"], figi=_MISSING)
        assert client.GetUniqueFIGIs([first["uid"], _SBER]) == [_SBER]
        assert client.instrumentIssues
    assert not model.writes


def test_QualifiedShareBoardsAndUnrelatedTickerUseExactUID(model, monkeypatch):
    first, second = SharePairWithSharedFIGI(model)
    sber = model.Find(_SBER)
    gazp = ListingRow(21, "QA-GAZP", "GAZP", "TQBR", "rub", 10, "Synthetic gas share")
    ydex = ListingRow(22, "QA-YDEX", "YDEX", "TQBR", "rub", 1, "Synthetic tech share")
    model.shares.extend((gazp, ydex))
    for offset, row in enumerate((sber, gazp), start=23):
        model.shares.append(ListingRow(offset, row["figi"], row["ticker"], "TQTD", "rub", 1, row["name"]))
    for row in (sber, gazp, first, second, ydex):
        ticker = row["ticker"] if row is ydex else f"{row['ticker']}:{row['classCode']}"
        model.requests.clear()
        assert Cli(monkeypatch, "--ticker", ticker, "--price") == 0
        assert model.RequestIds("GetOrderBook") == [row["uid"]]
        assert not model.writes


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_SharedFIGIKeepsDifferentInactiveTickersAndTradingTerms(model, monkeypatch, reverse):
    figi = "TCS91237AB60"
    first = ListingRow(61, figi, "QAEB4", "EB4", "eur", 1, "Synthetic EUR listing")
    second = ListingRow(62, figi, "QARB4", "RB4", "usd", 200, "Synthetic USD listing")
    for row in (first, second):
        row["apiTradeAvailableFlag"] = False
    ydex = ListingRow(63, "QA-YDEX", "YDEX", "TQBR", "rub", 1, "Synthetic tech share")
    new_rows = (first, second, ydex)
    model.shares.extend(reversed(new_rows) if reverse else new_rows)
    client = Client()

    fields = ("uid", "figi", "ticker", "classCode", "lot", "currency", "apiTradeAvailableFlag")
    for row in (first, second):
        for selectors in ({"uid": row["uid"]}, {"figi": figi, "class_code": row["classCode"]}, {"ticker": row["ticker"]}):
            selected = client.ResolveInstrument(**selectors)
            assert tuple(selected[field] for field in fields) == tuple(row[field] for field in fields)
    failure = ResolveFailure(client, "Ambiguous", figi=figi)
    assert len(failure.candidates) == 2 and {row["uid"] for row in failure.candidates} == {first["uid"], second["uid"]}

    model.no_fetch = True
    assert Cli(monkeypatch, "--ticker", "YDEX", "--price") == 0
    assert model.RequestIds("GetOrderBook") == [ydex["uid"]] and not model.writes


@pytest.mark.parametrize("reverse", [False, True], ids=["forward", "reverse"])
def test_FullShareBoardMatrixRequiresQualifiedSelectors(model, monkeypatch, reverse):
    listings = {
        "T": (("46E7", "TCS83A107UL4"), ("47CO", "TCS81A107UL4"), ("A25", "TCS5206R1023"),
              ("SPBXM", _T_US), ("TQBR", _T_RU)),
        "SBER": (("37M", "TCS019029540"), ("BEB", "TCS704730N88"), ("RDL", "TCS804730N88"),
                 ("SMAL", "TCS009029540"), ("SPEQ", "TCS109029540"), ("TQBR", _SBER)),
        "GAZP": (("041", "TCS907661625"), ("37M", "TCS407661625"), ("BEB", "TCS107661625"),
                 ("PTEQ", "TCS704730RP0"), ("SMAL", "TCS007661625"), ("SPEQ", "TCSS07661625"), ("TQBR", "BBG004730RP0")),
    }
    rows = {}
    for ticker, boards in listings.items():
        for board, figi in boards:
            row = ListingRow(70 + len(rows), figi, ticker, board, "usd" if board == "SPBXM" else "rub", 1, ticker)
            rows[f"{ticker}:{board}"] = dict(row, apiTradeAvailableFlag=board in {"TQBR", "SPBXM"})
    model.shares = list(rows.values())
    if reverse:
        model.shares.reverse()
    client = Client()
    model.no_fetch = True
    for ticker, count in (("T", 5), ("SBER", 6), ("GAZP", 7)):
        ambiguous = ResolveFailure(client, "Ambiguous", ticker=ticker)
        assert len(ambiguous.candidates) == count
        assert {candidate["classCode"]: candidate["figi"] for candidate in ambiguous.candidates} == dict(listings[ticker])

    all_targets = ("SBER:TQBR", "GAZP:TQBR", "T:TQBR", "T:SPBXM")
    for targets, expected, code in ((("SBER", "GAZP", *all_targets[2:]), all_targets[2:], 10), (all_targets, all_targets, 0)):
        model.requests.clear()
        report = Path(f"board-prices-{code}.md")
        assert Cli(monkeypatch, "--prices", *targets, "--output", str(report)) == code
        actual = ReportRows(report)
        assert [(row["Ticker"], row["Class"], row["FIGI"], row["UID"]) for row in actual] == [
            tuple(rows[target][field] for field in ("ticker", "classCode", "figi", "uid")) for target in expected
        ]
        assert model.RequestIds("GetOrderBook") == [rows[target]["uid"] for target in expected]
        assert not model.writes

    model.requests.clear()
    assert Cli(monkeypatch, "--ticker", "T", "--price") == 8
    assert Cli(monkeypatch, "--ticker", "T", "--buy", "1", "110", "90") == 8
    assert not model.requests


def test_SharedFIGIFallbackRowCannotAuthorizeOrder(model, monkeypatch):
    first, fallback = SharePairWithSharedFIGI(model)
    fallback["uid"] = ""
    client = Client()
    assert client.ResolveInstrument(uid=first["uid"], figi=_SHARED_SHARE)["uid"] == first["uid"]
    assert client.ResolveInstrument(ticker="SBER")["figi"] == _SBER
    ResolveFailure(client, "Ambiguous", figi=_SHARED_SHARE)
    ResolveFailure(client, "Conflict", ticker="T:SPBXM")
    assert Cli(monkeypatch, "--ticker", "T:SPBXM", "--buy-limit", "1", "18") == 8
    assert not model.RequestIds("GetOrderBook") and not model.writes


def test_SameBoardSharedFIGICannotReachTradePreflight(model, monkeypatch, capsys):
    first, second = SharePairWithSharedFIGI(model, same_board=True)
    Client()
    model.requests.clear()
    model.no_fetch = True
    for selectors in (("--figi", _SHARED_SHARE), ("--ticker", "T:TQBR", "--figi", _SHARED_SHARE)):
        assert Cli(monkeypatch, *selectors, "--buy-limit", "1", "100") == 8
        diagnostic = capsys.readouterr().err
        assert all(row["uid"] in diagnostic for row in (first, second))
        assert "ambiguous" in diagnostic.lower()
        assert not model.requests
    for selectors in (("--uid", first["uid"], "--figi", _MISSING), ("--uid", first["uid"], "--figi", _SBER)):
        assert Cli(monkeypatch, *selectors, "--buy-limit", "1", "100") == 8
        assert not model.requests


def test_SharedFIGIProtectedOrderUsesSelectedUIDForEveryLeg(model):
    _, selected = SharePairWithSharedFIGI(model)
    client = Client()
    client.uid = selected["uid"]

    receipt = client.Buy(3, tp="20.1234", sl="17.4321")

    assert receipt["figi"] == _SHARED_SHARE and receipt["instrumentUid"] == selected["uid"]
    assert receipt["executedOrderPrice"] == {**Quote(18, 654_300_000), "currency": "usd"}
    books = model.RequestIds("GetOrderBook")
    assert books and set(books) == {selected["uid"]}
    assert [rpc for rpc, _ in model.writes] == ["PostOrder", "PostStopOrder", "PostStopOrder"]
    entry, profit, loss = [payload for _, payload in model.writes]
    assert all(body["instrumentId"] == selected["uid"] and body["quantity"] == "3" for body in (entry, profit, loss))
    assert [profit["stopOrderType"], loss["stopOrderType"]] == ["STOP_ORDER_TYPE_TAKE_PROFIT", "STOP_ORDER_TYPE_STOP_LOSS"]
    assert [profit["stopPrice"], loss["stopPrice"]] == [Quote(20, 123_400_000), Quote(17, 432_100_000)]


@pytest.mark.parametrize("figi_only", [False, True], ids=["no-instrument-evidence", "ambiguous-figi-echo"])
def test_SharedFIGIStopAcknowledgementCannotAuthorizeAnotherLeg(model, figi_only):
    selected, _ = SharePairWithSharedFIGI(model, same_board=True)
    if figi_only:
        model.overrides["PostStopOrder"] = {"figi": _SHARED_SHARE}
    client = Client()
    client.uid = selected["uid"]

    receipt = client.Buy(2, tp="110", sl="90")

    assert (receipt["instrumentUid"], receipt["figi"], receipt["lotsExecuted"]) == (selected["uid"], _SHARED_SHARE, "2")
    assert client.Paused is figi_only
    expected_stops = ["STOP_ORDER_TYPE_TAKE_PROFIT"]
    if figi_only:
        with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
            client.Buy(2, tp="110", sl="90")
    else:
        expected_stops.append("STOP_ORDER_TYPE_STOP_LOSS")
    assert [rpc for rpc, _ in model.writes] == ["PostOrder", *(["PostStopOrder"] * len(expected_stops))]
    assert [body["stopOrderType"] for _, body in model.writes[1:]] == expected_stops
    assert all(body["instrumentId"] == selected["uid"] for _, body in model.writes)


@pytest.mark.parametrize("rpc", ["PostOrder", "GetOrderState", "PostStopOrder"])
def test_PartialSharedFIGIProtectionReplyCannotAuthorizeAnotherWrite(model, monkeypatch, rpc):
    selected, _ = SharePairWithSharedFIGI(model, same_board=True)
    model.overrides[rpc] = {"isPartial": True}

    assert Cli(monkeypatch, "--uid", selected["uid"], "--buy", "2", "110", "90") != 0

    assert model.RequestIds("GetOrderBook") == [selected["uid"]] * (2 if rpc == "PostStopOrder" else 1)
    assert [method for method, _ in model.writes] == ["PostOrder", *(["PostStopOrder"] if rpc == "PostStopOrder" else [])]
    assert all(body["instrumentId"] == selected["uid"] for _, body in model.writes)
    if rpc == "PostStopOrder":
        assert model.writes[-1][1]["stopOrderType"] == "STOP_ORDER_TYPE_TAKE_PROFIT"


@pytest.mark.parametrize("malformed", [
    pytest.param({"asks": {}}, id="asks-object"), pytest.param({"bids": {}}, id="bids-object"),
    pytest.param({"asks": [{"price": Quote(100), "quantity": True}]}, id="boolean-quantity"),
    pytest.param({"bids": [{"price": Quote(100), "quantity": 1.5}]}, id="fractional-quantity"),
])
def test_MalformedOrderBookCannotAuthorizeOrder(model, monkeypatch, malformed):
    selected, _ = SharePairWithSharedFIGI(model, same_board=True)
    model.overrides["GetOrderBook"] = malformed

    assert Cli(monkeypatch, "--uid", selected["uid"], "--buy-limit", "1", "99") != 0

    assert model.RequestIds("GetOrderBook") == [selected["uid"]]
    assert not model.writes


@pytest.mark.parametrize("evidence", ["none", "selected-uid", "shared-figi", "foreign-uid"])
def test_HistoryValidatesOptionalSharedFIGIListingEvidence(model, monkeypatch, evidence):
    selected, rival = SharePairWithSharedFIGI(model, same_board=True)
    response = {"candles": [Candle()]}
    if evidence != "none":
        response["figi"] = _SHARED_SHARE
    if evidence in ("selected-uid", "foreign-uid"):
        response["instrumentUid"] = (selected if evidence == "selected-uid" else rival)["uid"]
    model.overrides["GetCandles"] = response
    report = Path("history.csv")
    previous = b"previous history\n"
    report.write_bytes(previous)

    code = Cli(monkeypatch, "--uid", selected["uid"], "--history", "2026-01-05", "2026-01-05", "--output", str(report))

    assert model.RequestIds("GetCandles") == [selected["uid"]]
    if evidence in ("shared-figi", "foreign-uid"):
        assert code != 0 and report.read_bytes() == previous
    else:
        assert code == 0 and b"2026.01.05,12:00,100.0001" in report.read_bytes()
    assert not model.writes


@pytest.mark.parametrize("rpc", ["GetOrderBook", "PostOrder", "GetOrderState"])
@pytest.mark.parametrize("missing", [False, True])
def test_SharedFIGIReplyRequiresExactUIDBeforeFurtherWrites(model, monkeypatch, rpc, missing):
    selected, rival = SharePairWithSharedFIGI(model, same_board=True)
    if missing:
        model.omit_fields[rpc] = ("instrumentUid",)
    else:
        model.overrides[rpc] = {"instrumentUid": rival["uid"]}

    assert Cli(monkeypatch, "--uid", selected["uid"], "--buy", "2", "110", "90") != 0

    assert model.RequestIds("GetOrderBook") == [selected["uid"]]
    assert [method for method, _ in model.writes] == ([] if rpc == "GetOrderBook" else ["PostOrder"])


def test_PricesDeduplicateByUIDAndSkipSharedFIGI(model, monkeypatch, capsys):
    first, second = SharePairWithSharedFIGI(model)
    report = Path("shared-prices.md")
    assert Cli(monkeypatch, "--prices", "T:TQBR", first["uid"], second["uid"], _SHARED_SHARE,
               "--output", str(report)) == 10
    assert model.RequestIds("GetOrderBook") == [first["uid"], second["uid"]]
    diagnostic = capsys.readouterr().err
    assert "ambiguous" in diagnostic.lower() and _SHARED_SHARE in diagnostic
    rows = ReportRows(report)
    assert len(rows) == 2
    assert {row["UID"]: (row["FIGI"], row["Class"], row["Curr."], Decimal(row["Last price"])) for row in rows} == {
        first["uid"]: (_SHARED_SHARE, "TQBR", "rub", Decimal("100.1234")),
        second["uid"]: (_SHARED_SHARE, "SPBXM", "usd", Decimal("18.6543")),
    }
    assert not model.writes


@pytest.mark.parametrize("report_flag", ["--calendar", "--bonds-xlsx"])
def test_BondReportsKeepBothSharedFIGIListings(model, monkeypatch, capsys, report_flag):
    first, second = BondPairWithSharedFIGI(model)
    report = Path("shared-bonds.xlsx" if report_flag == "--bonds-xlsx" else "shared-calendar.md")
    assert Cli(monkeypatch, report_flag, f"{first['ticker']}:{first['classCode']}", first["uid"], second["uid"],
               _SHARED_BOND, "--output", str(report)) == 10
    assert model.RequestIds("GetOrderBook") == model.RequestIds("GetBondCoupons") == [first["uid"], second["uid"]]
    assert _SHARED_BOND in capsys.readouterr().err
    if report_flag == "--bonds-xlsx":
        workbook = load_workbook(report, read_only=True)
        try:
            header, *rows = workbook.worksheets[0].values
            columns = [header.index(field) for field in ("uid", "figi", "classCode", "currency", "lot")]
            assert {tuple(row[index] for index in columns) for row in rows} == {
                (row["uid"], _SHARED_BOND, row["classCode"], row["currency"], row["lot"]) for row in (first, second)
            }
        finally:
            workbook.close()
    else:
        rows = ReportRows(report)
        assert len(rows) == 2
        assert {row["UID"]: (row["FIGI"], row["Class"], row["Value"]) for row in rows} == {
            first["uid"]: (_SHARED_BOND, first["classCode"], "40.51 rub"),
            second["uid"]: (_SHARED_BOND, second["classCode"], "34.12 cny"),
        }
    assert not model.writes


def test_SharedFIGIPortfolioLookupFollowsUID(model):
    selected, rival = SharePairWithSharedFIGI(model, same_board=True)
    client = Client()
    client.uid = selected["uid"]
    portfolio = {"stat": {section: [] for section in broker.TKS_INSTRUMENTS}}
    portfolio["stat"]["Shares"] = [{
        "figi": _SHARED_SHARE, "instrumentUid": rival["uid"], "ticker": rival["ticker"], "classCode": rival["classCode"],
    }]
    assert client.GetInstrumentFromPortfolio(portfolio) is None
    holding = {**portfolio["stat"]["Shares"][0], "instrumentUid": selected["uid"]}
    portfolio["stat"]["Shares"].append(holding)
    assert client.GetInstrumentFromPortfolio(portfolio) == holding
    assert not model.writes


def TwoSharedFIGIPortfolioHoldings(model):
    free, blocked = SharePairWithSharedFIGI(model, same_board=True)
    blocked["lot"] = 1
    records = [{
        "figi": row["figi"], "instrumentUid": row["uid"], "positionUid": f"position-{index}",
        "ticker": row["ticker"], "classCode": row["classCode"], "instrumentType": "share",
    } for index, row in enumerate((free, blocked), start=1)]
    money = {**Quote(10), "currency": "rub"}
    total = {**Quote(350), "currency": "rub"}
    model.portfolio = {
        **{key: {**Quote(0), "currency": "rub"}
           for key in ("totalAmountCurrencies", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures")},
        "accountId": _ACCOUNT, "totalAmountPortfolio": total, "totalAmountShares": total,
        "positions": [{**record, "quantity": Quote(units), "quantityLots": Quote(lots), "currentPrice": money}
                      for record, units, lots in zip(records, (30, 5), (3, 5), strict=True)],
    }
    model.positions = {"securities": [
        {**records[1], "balance": "0", "blocked": "5"}, {**records[0], "balance": "30", "blocked": "0"},
    ]}
    return free, blocked


def test_SharedFIGICloseUsesOnlyTheSelectedHoldingCustodyAndLot(model):
    free, blocked = TwoSharedFIGIPortfolioHoldings(model)
    client = Client()
    overview = client.Overview(show=False)
    holdings = {row["instrumentUid"]: row for row in overview["stat"]["Shares"]}
    assert {uid: (row["availableLots"], row["lotSize"], row["blocked"]) for uid, row in holdings.items()} == {
        free["uid"]: (3, 10, 0), blocked["uid"]: (0, 1, 5),
    }
    client.CloseTrades([_SHARED_SHARE], overview)
    assert client.instrumentIssues and not model.writes
    client.CloseTrades([blocked["uid"]], overview)
    assert not model.writes
    client.CloseTrades([free["uid"]], overview)
    (rpc, close), = model.writes
    assert rpc == "PostOrder"
    assert (close["instrumentId"], close["direction"], close["quantity"]) == (free["uid"], "ORDER_DIRECTION_SELL", "3")


@pytest.mark.parametrize("omit_holding_figi", [False, True])
def test_SharedFIGIRestingOrdersReserveOnlyTheirOwnListings(model, omit_holding_figi):
    first, second = TwoSharedFIGIPortfolioHoldings(model)
    if omit_holding_figi:
        del model.portfolio["positions"][0]["figi"]
    model.positions["securities"][0].update(balance="5", blocked="0")
    for row, lots in ((first, "1"), (second, "2")):
        model.orders.append({
            "figi": row["figi"], "instrumentUid": row["uid"], "orderId": f"resting-{lots}",
            "direction": "ORDER_DIRECTION_SELL", "orderType": "ORDER_TYPE_LIMIT",
            "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "lotsRequested": lots, "lotsExecuted": "0",
            "orderDate": "2026-01-05T10:00:00Z", "initialSecurityPrice": {**Quote(25), "currency": "rub"},
            "currency": "rub",
        })
    client = Client()
    overview = client.Overview(show=False)
    assert {row["instrumentUid"]: (row["figi"], row["availableLots"]) for row in overview["stat"]["Shares"]} == {
        first["uid"]: (_SHARED_SHARE, 2), second["uid"]: (_SHARED_SHARE, 3),
    }

    client.CloseTrades([first["uid"]], overview)

    (rpc, close), = model.writes
    assert (rpc, close["instrumentId"], close["direction"], close["quantity"]) == (
        "PostOrder", first["uid"], "ORDER_DIRECTION_SELL", "2",
    )


@pytest.mark.parametrize("source", ["portfolio", "custody"])
def test_SharedFIGIHoldingWithoutUIDCannotAuthorizeClose(model, monkeypatch, source):
    free, _ = TwoSharedFIGIPortfolioHoldings(model)
    record = model.portfolio["positions"][0] if source == "portfolio" else model.positions["securities"][1]
    del record["instrumentUid"]
    del record["positionUid"]

    assert Cli(monkeypatch, "--close-trades", free["uid"]) != 0
    assert not model.writes


def test_SharedFIGICloseRejectsPartialActiveOrderSnapshot(model, monkeypatch):
    free, _ = TwoSharedFIGIPortfolioHoldings(model)
    model.overrides["GetOrders"] = {"isPartial": True}

    assert Cli(monkeypatch, "--close-trades", free["uid"]) != 0

    assert any(rpc == "GetOrders" for rpc, _ in model.requests)
    assert not model.writes


@pytest.mark.parametrize("with_uid", [False, True])
def test_ClassicCashIdentityDoesNotBorrowCurrencyFromSharedFIGI(model, with_uid):
    figi = "BBG0013HGFT4"
    usd = ListingRow(31, figi, "USD000UTSTOM", "CETS", "rub", 10, "Synthetic USD")
    eur = ListingRow(32, figi, "EUR_RUB__TOM", "CETS", "rub", 1, "Synthetic EUR")
    for row, code in ((usd, "usd"), (eur, "eur")):
        row.update(isoCurrencyName=code, nominal={**Quote(1), "currency": code})
    model.currencies.extend((usd, eur))
    total = {**Quote(270), "currency": "rub"}
    holding = {"figi": figi, "positionUid": "currency-position", "instrumentType": "currency", "quantity": Quote(3),
               "quantityLots": Quote(3), "currentPrice": {**Quote(90), "currency": "rub"}}
    if with_uid:
        holding["instrumentUid"] = eur["uid"]
    model.portfolio = {
        **{key: {**Quote(0), "currency": "rub"}
           for key in ("totalAmountBonds", "totalAmountShares", "totalAmountEtf", "totalAmountFutures")},
        "accountId": _ACCOUNT, "totalAmountPortfolio": total, "totalAmountCurrencies": total, "positions": [holding],
    }
    model.positions = {"money": [{**Quote(3), "currency": "eur"}], "blocked": [], "securities": []}

    overview = Client().Overview(show=False)
    row, = overview["stat"]["Currencies"]
    if with_uid:
        assert (row["currency"], row["lotSize"], row["costRUB"]) == ("eur", 1, 270)
        assert overview["stat"]["funds"]["eur"]["total"] == 3
    else:
        assert row["currency"] == "unknown" and row["availableLots"] == 0
    assert "usd" not in overview["stat"]["funds"] and not model.writes
