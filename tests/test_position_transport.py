"""Regression tests for the four reads used to decide whether a position can be closed."""
from unittest.mock import Mock

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Create a broker client without downloading a catalog or using real credentials."""

    monkeypatch.chdir(tmp_path)
    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache, {"Shares": {"TEST": {"figi": "TEST", "uid": "test-instrument", "lot": 1}}})
    trader = broker.TinkoffBrokerServer(token="test", accountId="test", defaultCache=str(cache), sandbox=True)
    trader.retry = 1
    trader.pause = 0
    return trader


@pytest.mark.parametrize("method", ["RequestPortfolio", "RequestPositions", "RequestPendingOrders", "RequestStopOrders"])
def test_ReadFailureIsNotAnEmptyAccount(client, monkeypatch, method):
    """An exhausted connection failure must reach the caller of each reservation-related RPC."""

    send = Mock(side_effect=requests.ConnectionError("offline"))
    monkeypatch.setattr(requests.Session, "send", send)
    with pytest.raises(RuntimeError, match="successful response"):
        getattr(client, method)()
    assert send.call_count == 2


def Reply(status, body):
    """Build a response with real requests status and JSON semantics."""

    reply = requests.Response()
    reply.status_code = status
    reply._content = body
    return reply


@pytest.mark.parametrize(("status", "body", "attempts"), [
    (503, b"{}", 2), (403, b"{}", 1), (302, b"{}", 1), (200, b"", 1),
    (200, b"<html>", 1), (200, b"[]", 1),
])
def test_CloseAbortsOnUnknownReservations(client, monkeypatch, status, body, attempts):
    """Any failed reservation read must prevent a close from reaching order submission."""

    send = Mock(return_value=Reply(status, body))
    trade = Mock()
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(client, "RequestPortfolio", lambda: {"positions": [{"figi": "TEST"}]})
    monkeypatch.setattr(client, "Trade", trade)
    with pytest.raises(RuntimeError, match="GetPositions"):
        client.CloseTrades(["TEST"])
    assert send.call_count == attempts
    trade.assert_not_called()


def test_ValidEmptyObjectAfterRetry(client, monkeypatch):
    """A confirmed empty protobuf object is valid even if the preceding attempt failed."""

    send = Mock(side_effect=[Reply(503, b"{}"), Reply(200, b"{}")])
    monkeypatch.setattr(requests.Session, "send", send)
    assert client.RequestPendingOrders() == []
    assert send.call_count == 2
