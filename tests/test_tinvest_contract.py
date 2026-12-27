"""Check the legacy unary read methods against stable T-Invest sandbox fixtures."""

from pathlib import Path

import pytest
from tinvest_fixtures import ACCOUNT, AssertRequest, Payload, Record

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Start with an isolated instrument cache and no user credentials."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", "fixture-token")
    monkeypatch.setenv("NETRC", str(tmp_path / "unused"))
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    cache = Path("fixture.json")
    WriteCatalogueCache(cache, {"Shares": {"DEMO": {"figi": "TEST-FIGI", "lot": 10}}})
    startup = Record(monkeypatch, {})
    instance = broker.TinkoffBrokerServer(
        token=None, accountId=ACCOUNT["accountId"], defaultCache=str(cache), sandbox=True,
    )
    assert startup == [], "The prepared catalog should avoid an instrument refresh"
    instance.figi = "TEST-FIGI"
    instance.retry = 0

    return instance


@pytest.mark.parametrize(("method", "route", "body", "collection"), [
    ("RequestPortfolio", "OperationsService/GetPortfolio", ACCOUNT, None),
    ("RequestPositions", "OperationsService/GetPositions", ACCOUNT, None),
    ("RequestPendingOrders", "OrdersService/GetOrders", ACCOUNT, "orders"),
    ("RequestStopOrders", "StopOrdersService/GetStopOrders", ACCOUNT, "stopOrders"),
    ("RequestLimits", "OperationsService/GetWithdrawLimits", ACCOUNT, None),
    ("RequestTradingStatus", "MarketDataService/GetTradingStatus", {"instrumentId": "TEST-FIGI"}, None),
    ("RequestTariffLimits", "UsersService/GetUserTariff", {}, None),
])
def test_UnaryRead(client, monkeypatch, method, route, body, collection):
    """Preserve provider fields and the documented collection projection for order lists."""

    response = Payload(route.split("/")[1])
    captured = Record(monkeypatch, response)
    result = getattr(client, method)()
    AssertRequest(captured, route, body)
    assert result == (response[collection] if collection else response), route


@pytest.mark.parametrize(("method", "route", "collection"), [
    ("RequestPendingOrders", "OrdersService/GetOrders", "orders"),
    ("RequestStopOrders", "StopOrdersService/GetStopOrders", "stopOrders"),
])
def test_EmptyCollectionAndProviderError(client, monkeypatch, method, route, collection):
    """A provider error cannot be interpreted as evidence that the order book is empty."""

    captured = Record(monkeypatch, {collection: []})
    assert getattr(client, method)() == []
    AssertRequest(captured, route, ACCOUNT)
    captured = Record(monkeypatch, {"code": 3, "message": "fixture failure"}, status=400)

    with pytest.raises(RuntimeError):
        getattr(client, method)()

    AssertRequest(captured, route, ACCOUNT)
