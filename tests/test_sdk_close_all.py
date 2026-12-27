"""Verify bulk close scope and sequencing through the Python SDK."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker

_ACCOUNT = "fixture-account"
_PENDING = "OrdersService/GetOrders"
_STOPS = "StopOrdersService/GetStopOrders"
_CANCEL_PENDING = "OrdersService/CancelOrder"
_CANCEL_STOP = "StopOrdersService/CancelStopOrder"
_BOOK = "MarketDataService/GetOrderBook"
_MARKET = "OrdersService/PostOrder"
_TICKERS = {
    "Currencies": ("FX",),
    "Shares": ("SHARE", "BLOCKED"),
    "Bonds": ("BOND",),
    "Etfs": ("FUND",),
    "Futures": ("FUTURE", "FUTURE-B"),
}


@pytest.fixture
def CloseBroker(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    """Run the SDK against a local catalogue and record requests below the HTTP client."""

    monkeypatch.chdir(tmp_path)
    catalogue = {
        kind: {
            ticker: {"ticker": ticker, "figi": f"TEST-{ticker}", "lot": 1, "currency": "rub", "type": kind}
            for ticker in tickers
        }
        for kind, tickers in _TICKERS.items()
    }
    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache, catalogue)
    events = []
    replies = {
        _PENDING: {"orders": [{"orderId": "LIMIT-A"}]},
        _STOPS: {"stopOrders": [{"stopOrderId": "STOP-A"}]},
        _CANCEL_PENDING: {"time": "2026-01-01T10:00:00Z"},
        _CANCEL_STOP: {"time": "2026-01-01T10:00:00Z"},
        _BOOK: {
            f"TEST-{ticker}": {"figi": f"TEST-{ticker}", "asks": [], "bids": [], "lastPrice": {"units": "100", "nano": 0}}
            for tickers in _TICKERS.values() for ticker in tickers
        },
    }

    def Send(adapter, request: requests.PreparedRequest, **kwargs: object) -> requests.Response:
        """Serve the synthetic reply for each requested broker operation."""

        assert request.url.startswith(broker.TKS_SANDBOX_REST_URL + "/"), "Close used an unexpected broker URL"
        route = request.url.rsplit(".", 1)[-1]
        assert route in replies, f"Unexpected broker operation {route}"
        payload = json.loads(request.body)

        if route != _BOOK:
            assert payload["accountId"] == _ACCOUNT, f"{route} targeted a different account"

        events.append((route, payload))
        response = requests.Response()
        response.status_code = 200
        response.request = request
        response.url = request.url
        reply = replies[route][payload["instrumentId"]] if route in (_MARKET, _BOOK) else replies[route]
        response._content = json.dumps(reply).encode()
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    client = broker.TinkoffBrokerServer(
        token="synthetic", accountId=_ACCOUNT, defaultCache=str(cache), sandbox=True, environ={},
    )
    return client, events, replies


def Position(ticker: str, lots: int, available_lots: int) -> dict:
    """Build a portfolio row with explicit close capacity."""

    return {
        "figi": f"TEST-{ticker}", "ticker": ticker, "lots": lots, "volume": lots,
        "direction": "Long" if lots > 0 else "Short",
        "lotSize": 1, "availableLots": available_lots, "blocked": abs(lots) - available_lots,
    }


def Fill(figi: str, direction: str, lots: str, *, executed: str | None = None) -> dict:
    """Return one execution with the aggregate quantity reported by the broker."""

    executed = lots if executed is None else executed
    status = "FILL" if executed == lots else "PARTIALLYFILL"

    return {
        "orderId": f"close-{figi}", "figi": figi, "direction": direction,
        "executionReportStatus": f"EXECUTION_REPORT_STATUS_{status}", "lotsRequested": lots, "lotsExecuted": executed,
        "stages": [{
            "tradeId": f"fill-{figi}", "quantity": executed, "price": {"currency": "rub", "units": "100", "nano": 0},
        }],
    }


@pytest.mark.parametrize(("selectors", "cancel_orders", "expected", "paused"), [
    pytest.param((), True, [
        ("TEST-SHARE", "ORDER_DIRECTION_SELL", "2"),
        ("TEST-BOND", "ORDER_DIRECTION_SELL", "1"),
        ("TEST-FUND", "ORDER_DIRECTION_SELL", "1"),
    ], True, id="all"),
    pytest.param(("sHaReS",), False, [
        ("TEST-SHARE", "ORDER_DIRECTION_SELL", "1"),
    ], False, id="one-type"),
    pytest.param(("fUtUrEs", "cUrReNcIeS", "OrDeRs", "sHaReS"), True, [
        ("TEST-SHARE", "ORDER_DIRECTION_SELL", "2"),
    ], True, id="selected-types-and-orders"),
    pytest.param(("fUtUrEs", "OrDeRs"), True, [
        ("TEST-FUTURE", "ORDER_DIRECTION_BUY", "1"),
    ], False, id="short-after-cancellation-only"),
])
def test_CloseAllRespectsPositionScope(
    CloseBroker, monkeypatch: pytest.MonkeyPatch, selectors: tuple, cancel_orders: bool, expected: list, paused: bool,
) -> None:
    """Keep the original asset scope and pause before a buy after any prior close fill."""

    client, events, replies = CloseBroker
    replies[_MARKET] = {figi: Fill(figi, direction, lots) for figi, direction, lots in expected}
    replies[_MARKET]["TEST-FUTURE"] = Fill("TEST-FUTURE", "ORDER_DIRECTION_BUY", "1")

    def Overview(*, show: bool) -> dict:
        """Release reserved lots in the snapshot only after the cancel request."""

        assert show is False, "Bulk close displayed a portfolio report"
        available_lots = 2 if any(route == _CANCEL_PENDING for route, _ in events) else 1
        events.append(("Overview", {}))

        return {"stat": {
            "Currencies": [Position("FX", 1, 1)],
            "Shares": [Position("SHARE", 2, available_lots), Position("BLOCKED", 2, 0)],
            "Bonds": [Position("BOND", 1, 1)],
            "Etfs": [Position("FUND", 1, 1)],
            "Futures": [Position("FUTURE", -2, 1)],
        }}

    monkeypatch.setattr(client, "Overview", Overview)

    assert client.CloseAll(*selectors) is None, "Bulk close changed the SDK return value"
    overview_indices = [index for index, (route, _) in enumerate(events) if route == "Overview"]
    assert len(overview_indices) == 1, "Bulk close must use one fresh portfolio snapshot"
    overview_index = overview_indices[0]
    before_overview = events[:overview_index]
    expected_reads = [(_PENDING, {"accountId": _ACCOUNT}), (_STOPS, {"accountId": _ACCOUNT})] if cancel_orders else []
    expected_cancellations = [
        (_CANCEL_PENDING, {"accountId": _ACCOUNT, "orderId": "LIMIT-A"}),
        (_CANCEL_STOP, {"accountId": _ACCOUNT, "stopOrderId": "STOP-A"}),
    ] if cancel_orders else []
    assert sorted(before_overview[:2], key=lambda event: event[0]) == expected_reads, (
        "Both active-order lists must be read before the first cancellation"
    )
    assert sorted(before_overview[2:], key=lambda event: event[0]) == expected_cancellations, (
        "Each discovered order must be cancelled once before the snapshot"
    )
    actions = events[overview_index + 1:]
    assert [(route, payload["instrumentId"]) for route, payload in actions] == [
        (route, figi) for figi, _, _ in expected for route in (_BOOK, _MARKET)
    ], "Bulk close started an out-of-scope order or quoted a short close that required reconciliation"
    submissions = [(route, payload) for route, payload in actions if route == _MARKET]
    assert all(
        payload["orderType"] == "ORDER_TYPE_MARKET" for _, payload in submissions
    ), "Bulk close sent an unexpected order type"
    closed = [
        (payload["instrumentId"], payload["direction"], payload["quantity"])
        for _, payload in submissions
    ]
    assert closed == expected, "A selected close was missed, misplaced or oversized, or an unrelated position was touched"
    assert client.Paused is paused, "Bulk close did not preserve the buying-power pause state"
    assert client._order_submission_failed is paused, "Bulk close lost the incomplete result"


@pytest.mark.parametrize(("first_lots", "executed"), [
    pytest.param(-2, "2", id="full-buy"),
    pytest.param(-2, "1", id="partial-buy"),
    pytest.param(2, "2", id="full-sell"),
])
def test_CloseTradesHaltsBeforeAnotherPurchase(
    CloseBroker, caplog: pytest.LogCaptureFixture, first_lots: int, executed: str,
) -> None:
    """A close fill cannot authorize another purchase from a pre-trade snapshot."""

    client, events, replies = CloseBroker
    direction = "ORDER_DIRECTION_BUY" if first_lots < 0 else "ORDER_DIRECTION_SELL"
    replies[_MARKET] = {
        "TEST-FUTURE": Fill("TEST-FUTURE", direction, "2", executed=executed),
        "TEST-FUTURE-B": Fill("TEST-FUTURE-B", "ORDER_DIRECTION_BUY", "2"),
    }
    stat = {section: [] for section in broker.TKS_INSTRUMENTS}
    stat["Futures"] = [Position("FUTURE", first_lots, 2), Position("FUTURE-B", -2, 2)]
    portfolio = {
        "stat": stat, "raw": {"positions": {"money": [{"currency": "rub", "units": "1000", "nano": 0}], "blocked": []}},
    }

    assert client.CloseTrades(["FUTURE", "FUTURE-B"], portfolio) is None, "CloseTrades changed its SDK return value"
    assert [(route, payload["instrumentId"]) for route, payload in events] == [
        (_BOOK, "TEST-FUTURE"), (_MARKET, "TEST-FUTURE"),
    ], "CloseTrades read the second order book or placed a second buy after the first fill"
    assert events[1][1]["direction"] == direction, "CloseTrades sent the wrong side for the first close"
    assert client._order_submission_failed, "CloseTrades lost the incomplete result"

    if executed == "2":
        assert client.Paused, "CloseTrades did not pause for missing settlement evidence"
        assert any(
            "Reconcile available and blocked funds against confirmed fills" in message and "collateral for futures" in message
            for message in caplog.messages
        ), "The pause did not identify the missing reconciliation and collateral evidence"

        with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
            client.Buy()

        assert len(events) == 2, "A paused client attempted another quote or order"


def test_SuccessfulCloseAllEndsBatch(CloseBroker, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scope past fills to the command that dispatched them."""

    client, events, replies = CloseBroker
    replies[_MARKET] = {
        "TEST-SHARE": Fill("TEST-SHARE", "ORDER_DIRECTION_SELL", "1"),
        "TEST-FUTURE": Fill("TEST-FUTURE", "ORDER_DIRECTION_BUY", "1"),
    }
    stats = {section: [] for section in broker.TKS_INSTRUMENTS}
    stats["Shares"] = [Position("SHARE", 1, 1)]
    stats["Futures"] = [Position("FUTURE", -1, 1)]
    portfolio = {"stat": stats}
    monkeypatch.setattr(client, "Overview", Mock(return_value=portfolio))

    client.CloseAll("shares")
    client.CloseAllTrades("Futures", portfolio)

    assert [(payload["instrumentId"], payload["direction"]) for route, payload in events if route == _MARKET] == [
        ("TEST-SHARE", "ORDER_DIRECTION_SELL"), ("TEST-FUTURE", "ORDER_DIRECTION_BUY"),
    ], "A fill from a completed batch prevented the first buy in an independent close"
    assert not client.Paused, "A completed batch left the client paused"


@pytest.mark.parametrize(("pending", "stops"), [
    pytest.param((), (), id="empty"),
    pytest.param(("LIMIT-A",), (), id="pending-only"),
    pytest.param((), ("STOP-A",), id="stop-only"),
    pytest.param(("LIMIT-A", "LIMIT-B"), ("STOP-A", "STOP-B"), id="both-types"),
])
def test_CloseAllOrdersCancelsDiscoveredOrders(CloseBroker, pending: tuple, stops: tuple) -> None:
    """Read both order lists once and route each discovered ID to the matching service."""

    client, events, replies = CloseBroker
    replies[_PENDING] = {"orders": [{"orderId": order_id} for order_id in pending]}
    replies[_STOPS] = {"stopOrders": [{"stopOrderId": order_id} for order_id in stops]}

    assert client.CloseAllOrders() is None, "Order cancellation changed the SDK return value"
    expected = [
        (_CANCEL_PENDING, {"accountId": _ACCOUNT, "orderId": order_id}) for order_id in pending
    ] + [
        (_CANCEL_STOP, {"accountId": _ACCOUNT, "stopOrderId": order_id}) for order_id in stops
    ]
    assert sorted(events[:2], key=lambda event: event[0]) == [
        (_PENDING, {"accountId": _ACCOUNT}), (_STOPS, {"accountId": _ACCOUNT}),
    ], "Cancellation began before both active-order lists were known"
    cancellations = events[2:]
    assert len(cancellations) == len(expected) and all(event in cancellations for event in expected), (
        "An active ID was missed, cancelled multiple times, or routed to the wrong service"
    )


def test_CloseAllStopsWhenOrderDiscoveryFails(CloseBroker, monkeypatch: pytest.MonkeyPatch) -> None:
    """Propagate a stop-order lookup error before cancelling orders or closing positions."""

    client, events, replies = CloseBroker
    replies[_STOPS] = {"code": 7, "message": "synthetic stop-order read failure"}
    overview = Mock(side_effect=AssertionError("CloseAll read the portfolio after order discovery failed"))
    monkeypatch.setattr(client, "Overview", overview)

    with pytest.raises(broker.UnresolvedOrder, match="Incomplete active order list"):
        client.CloseAll("orders", "shares")

    assert [route for route, _ in events] in ([_STOPS], [_PENDING, _STOPS]), (
        "Discovery must stop at the failed lookup without sending a cancellation"
    )
    overview.assert_not_called()
