"""Verify that invalid order inputs cannot reach the broker transport."""

import json
import sys

import pytest

from instrument_cache_fixtures import PublishCatalogueFixture, WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker

_FIGI = "demo-FIGI_1"
_ACK = {"orderId": "entry", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "lotsExecuted": "0"}
_FILL = {
    "orderId": "entry", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1",
    "stages": [{"tradeId": "trade", "quantity": "1"}],
}


@pytest.fixture
def order_client(tmp_path, monkeypatch):
    """Capture reads and writes from the real order paths using a synthetic catalogue."""

    monkeypatch.chdir(tmp_path)
    calls = []
    row = {"ticker": "DEMO", "figi": _FIGI, "lot": 1, "step": 0.01, "currency": "rub"}
    other = {**row, "ticker": "OTHER", "figi": "Other-FIGI"}
    catalogue = tmp_path / "catalogue.json"
    WriteCatalogueCache(catalogue, {"Shares": {"DEMO": row, "OTHER": other}})
    client = broker.TinkoffBrokerServer("fixture", accountId="paper", sandbox=True, defaultCache=str(catalogue))
    client.ticker = "DEMO"

    def Send(url, **kwargs):
        """Acknowledge supported endpoints and record the actual selected instrument."""

        route = url.rsplit("/", 1)[-1]
        payload = kwargs.get("_internalBody", json.loads(client.body))
        calls.append((route, payload["instrumentId"]))

        if route == "GetOrderBook":
            return {"figi": payload["instrumentId"], "asks": [], "bids": []}

        if route == "PostOrder":
            return _ACK.copy()

        assert route == "PostStopOrder", "The order reached an unexpected provider method"
        return {"stopOrderId": "stop"}

    monkeypatch.setattr(client, "SendAPIRequest", Send)

    return client, calls


@pytest.mark.parametrize(("flag", "method", "args", "kwargs"), [
    ("apiTradeAvailableFlag", "Buy", (), {}),
    ("apiTradeAvailableFlag", "SellLimit", (1, 100), {}),
    ("apiTradeAvailableFlag", "BuyStop", (1, 100), {}),
    ("buyAvailableFlag", "Trade", ("Buy",), {}),
    ("sellAvailableFlag", "Sell", (), {}),
    ("sellAvailableFlag", "SellStop", (1, 100), {}),
    ("marketOrderAvailableFlag", "Buy", (), {}),
    ("limitOrderAvailableFlag", "Order", ("Sell", "Limit", 1, 100), {}),
    ("sellAvailableFlag", "Buy", (), {"tp": 100}),
    ("buyAvailableFlag", "Sell", (), {"sl": 100}),
])
def test_ExplicitInstrumentRestrictionsStopOrderBeforeQuote(order_client, flag, method, args, kwargs):
    """Refuse an explicit ban for the entry or its requested protection."""

    client, calls = order_client
    client.iList["Shares"]["DEMO"][flag] = False

    with pytest.raises(ValueError, match=flag):
        getattr(client, method)(*args, **kwargs)

    assert calls == [], "The known instrument restriction allowed a broker request"
    assert not client.Paused, "A local validation failure marked an unsent order uncertain"


@pytest.mark.parametrize(("flag", "value"), [
    ("apiTradeAvailableFlag", "false"), ("buyAvailableFlag", 0), ("marketOrderAvailableFlag", None),
    ("limitOrderAvailableFlag", "true"),
])
def test_MalformedInstrumentAvailabilityStopsOrderBeforeQuote(order_client, flag, value):
    """Keep missing flags compatible while rejecting malformed supplied Booleans."""

    client, calls = order_client
    client.iList["Shares"]["DEMO"][flag] = value

    with pytest.raises(ValueError, match=flag):
        client.Buy()

    assert calls == [], "Malformed availability was treated as permission to trade"


@pytest.mark.parametrize("selection", ["ticker", "figi"])
@pytest.mark.parametrize("bad_figi", [" ", "demo FIGI", "demo-FIGI\t", "demo/FIGI", "demo\x00FIGI"])
def test_MalformedFIGIStopsOrderBeforeQuote(order_client, selection, bad_figi):
    """Refuse invalid identities in both the user selector and a matched catalogue row."""

    client, calls = order_client

    if selection == "ticker":
        client.iList["Shares"]["DEMO"]["figi"] = bad_figi

    else:
        client.ticker, client.figi = "", bad_figi

    with pytest.raises(ValueError, match="FIGI"):
        client.Buy()

    assert calls == [], "The malformed FIGI reached the broker"


@pytest.mark.parametrize("expiry", ["invalid-date", "1970-01-01 00:00:00", "2999-02-29 12:00:00"])
@pytest.mark.parametrize("method", ["Buy", "BuyStop"])
def test_InvalidProtectionExpiryStopsOrderBeforeQuote(order_client, expiry, method):
    """Refuse malformed, past or impossible dates before reading a quote."""

    client, calls = order_client

    with pytest.raises(ValueError, match="expiration"):
        if method == "Buy":
            client.Buy(tp=100, expDate=expiry)

        else:
            client.BuyStop(1, 100, expDate=expiry)

    assert calls == [], "An invalid expiration triggered a broker request"


def test_ConflictingIdentifiersAreNotOverwrittenWithoutCache(order_client):
    """Reject explicit ticker and FIGI conflicts even with an in-memory catalogue only."""

    client, calls = order_client
    client._instrument_cache = None
    client.figi = "Other-FIGI"

    with pytest.raises(RuntimeError, match="Ticker and FIGI"):
        client.BuyLimit(1, 100)

    assert calls == [], "Ticker precedence overrode the explicitly selected FIGI"
    assert client.figi == "Other-FIGI", "The conflicting FIGI was silently overwritten"


@pytest.mark.parametrize("method", ["Buy", "BuyLimit", "BuyStop"])
def test_ReselectionDuringQuoteStopsOrder(order_client, monkeypatch, method):
    """Do not overwrite a new selection while an earlier quote is in flight."""

    client, calls = order_client
    quote = client.GetCurrentPrices

    def Reselect(**kwargs):
        """Switch selection after the original quote resolves."""

        prices = quote(**kwargs)
        client.ticker, client.figi = "OTHER", "Other-FIGI"

        return prices

    monkeypatch.setattr(client, "GetCurrentPrices", Reselect)

    with pytest.raises(RuntimeError, match="selection changed"):
        if method == "Buy":
            client.Buy()

        else:
            getattr(client, method)(1, 100)

    assert calls == [("GetOrderBook", _FIGI)], "A stale quote authorized an order"
    assert (client.ticker, client.figi) == ("OTHER", "Other-FIGI"), "The new selection was lost"


def test_RevokedPermissionDuringQuoteStopsOrder(order_client, monkeypatch):
    """Detect an in-place catalogue update while the entry reads its quote."""

    client, calls = order_client
    quote = client.GetCurrentPrices

    def Revoke(**kwargs):
        """Publish the new restriction after the original quote resolves."""

        prices = quote(**kwargs)
        client.iList["Shares"]["DEMO"]["marketOrderAvailableFlag"] = False

        return prices

    monkeypatch.setattr(client, "GetCurrentPrices", Revoke)

    with pytest.raises(RuntimeError, match="Instrument terms changed"):
        client.Buy()

    assert calls == [("GetOrderBook", _FIGI)], "A stale permission authorized an order"


def test_ReselectionAfterQuoteStopsOrderAtDispatch(order_client, monkeypatch):
    """Check selection again at the boundary before the prepared order is sent."""

    client, calls = order_client
    check_scope = client._CheckOrderScope

    def Reselect(account, server):
        """Switch selection after instrument preparation and account validation."""

        check_scope(account, server)
        client.ticker, client.figi = "OTHER", "Other-FIGI"

    monkeypatch.setattr(client, "_CheckOrderScope", Reselect)

    with pytest.raises(ValueError, match="selection changed"):
        client.BuyLimit(1, 100)

    assert calls == [("GetOrderBook", _FIGI)], "The dispatch boundary accepted a stale selection"


@pytest.mark.parametrize("change", ["apiTradeAvailableFlag", "sellAvailableFlag", "selection"])
def test_ProtectiveStopRechecksSelectionAndPermissions(order_client, monkeypatch, change):
    """Keep the original fill and pause when its protective stop loses authority."""

    client, calls = order_client
    send = client.SendAPIRequest

    def Confirm(url, **kwargs):
        """Change one order precondition after acknowledging the original market fill."""

        result = send(url, **kwargs)

        if not url.endswith("/PostOrder"):
            return result

        if change == "selection":
            client.ticker, client.figi = "OTHER", "Other-FIGI"

        else:
            client.iList["Shares"]["DEMO"][change] = False

        return _FILL.copy()

    monkeypatch.setattr(client, "SendAPIRequest", Confirm)
    assert client.Buy(tp=100, sl=90) == _FILL, "The original confirmed fill was lost"
    assert client.Paused, "Unsubmitted protection did not pause the acknowledged exposure"
    assert [route for route, _ in calls] == ["GetOrderBook", "PostOrder"], "A stale protective stop was submitted"


def test_OptionalFlagsAndCaseSensitiveFIGIStillPermitMatchingOrder(order_client):
    """Send an eligible order with a legacy catalogue and its verbatim identifier."""

    client, calls = order_client
    client.ticker, client.figi = "", _FIGI
    assert client.BuyLimit(1, 100) == _ACK, "The legacy unflagged instrument was rejected"
    assert calls == [("GetOrderBook", _FIGI), ("PostOrder", _FIGI)], "The selected FIGI was changed"


def test_CliTickerAliasStillSelectsCanonicalInstrument(order_client, monkeypatch):
    """Resolve the documented alias before matching the selected order identity."""

    client, calls = order_client
    row = client.iList["Shares"].pop("DEMO")
    row["ticker"] = "USD000UTSTOM"
    client.iList["Currencies"][row["ticker"]] = row
    PublishCatalogueFixture(client)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", lambda *args, **kwargs: client)
    monkeypatch.setattr(sys, "argv", [
        "tksbrokerapi", "--sandbox", "--token", "fixture", "--account-id", "paper", "--ticker", "usd", "--buy",
    ])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "CLI alias resolution failed before the selected order"
    assert calls == [("GetOrderBook", _FIGI), ("PostOrder", _FIGI)], "The alias selected a different instrument"
