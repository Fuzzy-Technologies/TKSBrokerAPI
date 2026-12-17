"""Verify that active orders constrain position closes before any trade is sent."""

from copy import deepcopy
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker

_NEW = "EXECUTION_REPORT_STATUS_NEW"
_PARTIAL = "EXECUTION_REPORT_STATUS_PARTIALLYFILL"
_BUY = "ORDER_DIRECTION_BUY"
_SELL = "ORDER_DIRECTION_SELL"
_PRICE = {"currency": "rub", "units": "1", "nano": 0}
_ORDER = {
    "figi": "A", "orderId": "active", "direction": _SELL, "orderType": "ORDER_TYPE_LIMIT",
    "lotsRequested": "2", "lotsExecuted": "0", "executionReportStatus": _NEW,
    "orderDate": "2026-01-01T10:00:00Z", "initialSecurityPrice": _PRICE, "currency": "rub",
}


def _Client(orders, quantity=50):
    """Provide two holdings, a real GetOrders decoder and a recording trade boundary."""

    client = object.__new__(broker.TinkoffBrokerServer)
    client.accountId = "fixture"
    client.server = broker.TKS_SANDBOX_REST_URL
    client.moreDebug = False
    client.iList = {section: {} for section in broker.TKS_INSTRUMENTS}
    portfolio = {field: _PRICE for field in (
        "totalAmountCurrencies", "totalAmountShares", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures",
    )}
    portfolio["positions"] = []

    for figi, units in (("A", quantity), ("B", 30)):
        client.iList["Shares"][figi] = {
            "ticker": figi, "figi": figi, "currency": "rub", "lot": 10, "type": "Shares", "step": .01,
        }
        portfolio["positions"].append({
            "figi": figi, "instrumentType": "share", "quantity": dict(_PRICE, units=str(units)), "currentPrice": _PRICE,
        })

    client.RequestPortfolio = Mock(return_value=portfolio)
    client.RequestPositions = Mock(return_value={"money": [], "blocked": [], "securities": [
        {"figi": "A", "balance": str(quantity), "blocked": "0"},
        {"figi": "B", "balance": "30", "blocked": "0"},
    ]})
    client.RequestStopOrders = list
    client.SendAPIRequest = Mock(return_value={"orders": orders})
    client.GetCurrentPrices = Mock(return_value={"buy": [], "sell": [], "closePrice": None})
    client.GetUniqueFIGIs = Mock(side_effect=list)
    client.Trade = Mock(return_value={"orderId": "closed", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"})

    return client


@pytest.mark.parametrize("change", [
    {"direction": "ORDER_DIRECTION_UNSPECIFIED"}, {"direction": "OTHER"}, {"direction": []},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_CANCELLED"}, {"executionReportStatus": None},
    {"lotsRequested": "0"}, {"lotsRequested": True}, {"lotsRequested": "1.5"},
    {"executionReportStatus": _PARTIAL, "lotsRequested": str(2**63), "lotsExecuted": str(2**63 - 1)},
    {"lotsExecuted": "1"}, {"lotsExecuted": "3"}, {"lotsExecuted": -1}, {"lotsExecuted": False},
    {"lotsExecuted": None}, {"lotsExecuted": 0.5},
    {"executionReportStatus": _PARTIAL, "lotsExecuted": "0"},
    {"executionReportStatus": _PARTIAL, "lotsExecuted": "2"},
    {"executionReportStatus": _PARTIAL, "lotsExecuted": "3"},
])
def test_ContradictoryReservationBlocksOnlyTheAffectedInstrument(change):
    """A valid order cannot repair a conflicting row or transfer its uncertainty to a different FIGI."""

    orders = [dict(_ORDER, **change), dict(_ORDER, orderId="another", lotsRequested="1")]
    original = deepcopy(orders)
    client = _Client(orders)
    view = client.Overview()
    available = {row["figi"]: row["availableLots"] for row in view["stat"]["Shares"]}
    assert available == {"A": 0, "B": 3}, "Uncertain reservations changed the wrong holding or authorized a close"
    assert view["raw"]["orders"] == original, "Validation rewrote the broker evidence"
    assert [row["orderID"] for row in view["stat"]["orders"]] == ["active", "another"], "An order disappeared"
    client.CloseTrades(["A"], view)
    client.Trade.assert_not_called()
    client.SendAPIRequest.assert_called_once()


def test_ReservationConflictExpiresOnlyOnANewSnapshot():
    """Keep the original close blocked while a later consistent snapshot permits the correct remainder."""

    client = _Client([dict(_ORDER, orderType="ORDER_TYPE_BESTPRICE", lotsExecuted="1")])
    stale = client.Overview()
    row, = stale["stat"]["orders"]
    assert row["type"] == "Best price", "The order type disappeared with the disputed counts"
    assert row["lotsRequested"] == row["lotsExecuted"] == "N/A", "Contradictory lot counts looked confirmed"
    client.SendAPIRequest.return_value = {"orders": [dict(_ORDER, executionReportStatus=_PARTIAL, lotsExecuted="1")]}
    current = client.Overview()
    client.CloseTrades(["A"], stale)
    client.Trade.assert_not_called()
    client.CloseTrades(["B"], stale)
    client.Trade.assert_called_once_with(operation="Sell", lots=3)
    client.Trade.reset_mock()
    client.CloseTrades(["A"], current)
    client.Trade.assert_called_once_with(operation="Sell", lots=4)
    assert client.SendAPIRequest.call_count == 2, "A close reused an implicit additional order read"


@pytest.mark.parametrize("field", ["direction", "executionReportStatus", "lotsRequested", "lotsExecuted"])
def test_MissingPartialReservationFieldBlocksShortCover(field):
    """An incomplete buy reservation cannot release any lots on the short side."""

    order = dict(_ORDER, executionReportStatus=_PARTIAL, lotsExecuted="1", direction=_BUY)
    del order[field]
    client = _Client([order], quantity=-50)
    view = client.Overview()
    assert view["stat"]["Shares"][0]["availableLots"] == 0, "An incomplete order authorized a short cover"
    client.CloseTrades(["A"], view)
    client.Trade.assert_not_called()


@pytest.mark.parametrize(("quantity", "direction", "operation"), [(50, _SELL, "Sell"), (-50, _BUY, "Buy")])
@pytest.mark.parametrize("omit_zero", [False, True])
def test_ActiveReservationUsesOnlyTheRemainder(quantity, direction, operation, omit_zero):
    """One new lot and two outstanding partial lots leave two of five lots available."""

    new = dict(_ORDER, direction=direction, lotsRequested="1")

    if omit_zero:
        del new["lotsExecuted"]

    partial = dict(
        _ORDER, direction=direction, orderId="partial", executionReportStatus=_PARTIAL, lotsRequested=3, lotsExecuted=1,
    )
    client = _Client([new, partial], quantity)
    view = client.Overview()
    assert ("lotsExecuted" not in view["raw"]["orders"][0]) is omit_zero, "The default changed the source response"
    assert view["stat"]["Shares"][0]["availableLots"] == 2, "Filled lots remained reserved"
    client.CloseTrades(["A"], view)
    client.Trade.assert_called_once_with(operation=operation, lots=2)


@pytest.mark.parametrize("figi", [None, "", " A "])
def test_UnscopedReservationCannotAuthorizeAnyClose(figi):
    """Without a usable FIGI no holding can be proven independent of the order."""

    client = _Client([dict(_ORDER, figi=figi)])

    with pytest.raises(broker.UnresolvedOrder, match="FIGI"):
        client.CloseTrades(["A"])

    client.Trade.assert_not_called()


def test_RepeatedExchangeIdCannotAuthorizeAClose():
    """A repeated exchange order cannot reserve different holdings in a single active list."""

    client = _Client([_ORDER, dict(_ORDER, figi="B")])

    with pytest.raises(broker.UnresolvedOrder, match="identity"):
        client.CloseTrades(["A", "B"])

    client.Trade.assert_not_called()


def test_ActiveInstrumentUidCannotContradictTheCatalogue():
    """Opposing FIGI and UID evidence must stop the batch before either holding can be closed."""

    client = _Client([dict(_ORDER, instrumentUid="uid-B")])
    client.iList["Shares"]["A"]["uid"] = "uid-A"
    client.iList["Shares"]["B"]["uid"] = "uid-B"

    with pytest.raises(broker.UnresolvedOrder, match="instrument"):
        client.CloseTrades(["B", "A"])

    client.Trade.assert_not_called()
    client.SendAPIRequest.return_value = {"orders": [dict(_ORDER, instrumentUid="uid-A")]}
    client.CloseTrades(["A"])
    client.Trade.assert_called_once_with(operation="Sell", lots=3)


@pytest.mark.parametrize(("sign", "side", "action"), [(1, _SELL, "Sell"), (-1, _BUY, "Buy")])
@pytest.mark.parametrize(("quantity", "nano", "blocked", "expected"), [
    (49_999_999, 999_999_999, None, 4_999_997),
    (50_000_000, 0, None, 4_999_998),
    (1_000_000_000, 0, {"units": "2", "nano": 1}, 99_999_997),
    (1_000_000_000, 0, {"units": "2", "nano": 0}, 99_999_998),
])
def test_CloseKeepsNanounitsAcrossTheLotBoundary(sign, side, action, quantity, nano, blocked, expected):
    """A missing unit fraction or an extra reservation fraction costs one whole executable lot."""

    client = _Client([dict(_ORDER, direction=side)], quantity=sign * quantity)
    position = client.RequestPortfolio.return_value["positions"][0]
    position["quantity"]["nano"] = sign * nano

    if blocked is not None:
        position["blockedLots"] = blocked

    view = client.Overview()
    client.CloseTrades(["A"], view)
    client.Trade.assert_called_once_with(operation=action, lots=expected)
    assert view["stat"]["Shares"][0]["availableLots"] == expected, "The report lost a fractional reservation"


def test_OneNanoLotMismatchCannotAuthorizeClose():
    """A rounded aggregate must not hide a contradictory signed quantityLots observation."""

    client = _Client([_ORDER], quantity=1_000_000_000)
    position = client.RequestPortfolio.return_value["positions"][0]
    position["quantityLots"] = {"units": "100000000", "nano": 1}
    client.CloseTrades(["A"])
    client.Trade.assert_not_called()


@pytest.mark.parametrize("identity", [
    {"figi": "X", "instrumentUid": "uid-B"},
    {"figi": "X", "instrumentUid": "unknown"},
    {"figi": "X", "instrumentId": "B"},
    {"figi": "b", "instrumentUid": "uid-B"},
    {"figi": "b"},
])
def test_UnresolvedOrderIdentityCannotBypassTheReservation(identity):
    """Do not skip contradictory identities just because the catalogue lookup missed."""

    client = _Client([dict(_ORDER, **identity)])
    client.iList["Shares"]["A"]["uid"] = "uid-A"
    client.iList["Shares"]["B"]["uid"] = "uid-B"

    with pytest.raises(broker.UnresolvedOrder, match="instrument"):
        client.CloseTrades(["B"])

    client.Trade.assert_not_called()


def test_IndependentUnlistedOrderPreservesAvailableLots():
    """An unrelated FIGI without conflicting identifiers can stay outside the local catalogue."""

    order = dict(_ORDER, figi="X")
    client = _Client([order])
    view = client.Overview()
    assert view["raw"]["orders"] == [order], "Missing metadata erased an active order"
    client.CloseTrades(["B"], view)
    client.Trade.assert_called_once_with(operation="Sell", lots=3)


@pytest.mark.parametrize("uid", ["uid-A", "uid-B"])
def test_ActiveOrderBookMustMatchThePinnedUid(uid):
    """The correct FIGI cannot make a foreign order book safe for an active order."""

    client = _Client([dict(_ORDER, instrumentUid="uid-A")])
    client.iList["Shares"]["A"]["uid"] = "uid-A"
    client.iList["Shares"]["B"]["uid"] = "uid-B"
    client.depth = 1
    del client.GetCurrentPrices
    book = {
        "figi": "A", "instrumentUid": uid, "bids": [{"price": {"units": "9", "nano": 0}, "quantity": "2"}], "asks": [],
    }
    client.SendAPIRequest.side_effect = [client.SendAPIRequest.return_value, book]

    if uid == "uid-A":
        order, = client.Overview()["stat"]["orders"]
        assert order["currentPrice"] == 9, "Discarded the book for the confirmed instrument"

    else:
        with pytest.raises(ValueError, match="order book"):
            client.CloseTrades(["A"])

    assert client.SendAPIRequest.call_count == 2, "Identity checks triggered another broker call"
    client.Trade.assert_not_called()


@pytest.mark.parametrize(("metadata", "expected"), [
    ({"instrumentKind": "INSTRUMENT_TYPE_FUTURES"}, None),
    ({"instrumentKind": "INSTRUMENT_TYPE_CURRENCY"}, None),
    ({"instrumentType": "bond"}, None),
    ({"instrumentKind": []}, None),
    ({"type": "UNRECOGNIZED"}, None),
    ({"instrumentKind": "INSTRUMENT_TYPE_SHARE", "instrumentType": "share"}, 800),
])
def test_ActivePriceRequiresConsistentInstrumentTypes(metadata, expected):
    """Conflicting type evidence cannot make a point quote look like cash."""

    client = _Client([_ORDER])
    client.iList["Shares"]["A"].update(metadata)
    client.GetCurrentPrices.return_value["sell"] = [{"price": 9}]
    order, = client.Overview()["stat"]["orders"]
    assert order["percentChanges"] == expected, "The report compared prices with unverified units"

    if expected is None:
        assert order["currentPriceUnit"] is order["initialPriceUnit"] is None, "Conflicting units appeared confirmed"


@pytest.mark.parametrize(("first", "second"), [("uid-A", "uid-A"), ("uid-B", "uid-A"), ("uid-B", "uid-B")])
def test_ActiveUidConflictWithPortfolioCannotAuthorizeAClose(first, second):
    """An order and catalogue that agree cannot override a contradictory holding."""

    client = _Client([dict(_ORDER, instrumentUid="uid-A")])
    client.iList["Shares"]["A"]["uid"] = "uid-A"
    client.iList["Shares"]["B"]["uid"] = "uid-B"
    a, b = client.RequestPortfolio.return_value["positions"]
    a["instrumentUid"], b["instrumentUid"] = first, second

    with pytest.raises(broker.UnresolvedOrder, match="instrument"):
        client.CloseTrades(["B"])

    client.Trade.assert_not_called()
    a["instrumentUid"], b["instrumentUid"] = "uid-A", "uid-B"
    client.CloseTrades(["B"])
    client.Trade.assert_called_once_with(operation="Sell", lots=3)


def test_DuplicateCatalogueUidBlocksLegacyHoldingWithoutUid():
    """A missing UID in the position cannot hide a shared UID in the catalogue."""

    client = _Client([dict(_ORDER, instrumentUid="uid-A")])
    client.iList["Shares"]["A"]["uid"] = client.iList["Shares"]["B"]["uid"] = "uid-A"

    with pytest.raises(broker.UnresolvedOrder, match="instrument"):
        client.CloseTrades(["B"])

    client.Trade.assert_not_called()


@pytest.mark.parametrize(("stages", "expected"), [
    ([], 4),
    ([{"tradeId": "one", "quantity": "3"}, {"tradeId": "two", "quantity": 1}], 4),
    ([{"tradeId": "one", "quantity": "1"}], 0),
    ([{"tradeId": "one", "quantity": "40"}], 0),
    ([{"tradeId": "one", "quantity": "2"}] * 2, 0),
    ([{"tradeId": "one", "quantity": 4.5}], 0),
])
def test_ActiveStagesReconcileInLots(stages, expected: int) -> None:
    """GetOrders stages count lots, so a four-lot fill of a ten-unit lot cannot report forty."""

    order = dict(_ORDER, lotsRequested="5", lotsExecuted="4", executionReportStatus=_PARTIAL, stages=stages)
    client = _Client([order])
    view = client.Overview()
    assert view["stat"]["Shares"][0]["availableLots"] == expected, "The active fill disagrees with supplied stages"
    client.CloseTrades(["A"], view)

    if expected:
        client.Trade.assert_called_once_with(operation="Sell", lots=expected)

    else:
        client.Trade.assert_not_called()


def test_NewOrderCannotAlreadyHaveAnExecution() -> None:
    """An active order with a zero fill must carry no trades."""

    client = _Client([dict(_ORDER, stages=[{"tradeId": "first", "quantity": "1"}])])
    client.CloseTrades(["A"])
    client.Trade.assert_not_called()


@pytest.mark.parametrize("limits", [{}, {"securities": []}, {"futures": [{"figi": "A", "balance": "50", "blocked": "0"}]}])
def test_EmptySecurityInventoryKeepsHoldingsVisibleWithoutPermittingClose(limits: dict) -> None:
    """A missing custody line cannot authorize a close against an earlier portfolio read."""

    client = _Client([_ORDER])
    client.RequestPositions.return_value = limits
    view = client.Overview()
    assert view["stat"]["Shares"][0]["volume"] == 50, "An empty custody read erased the earlier holding"
    assert view["stat"]["Shares"][0]["availableLots"] == 0, "Empty securities inventory released the holding"
    client.CloseTrades(["A"], view)
    client.Trade.assert_not_called()


@pytest.mark.parametrize("limits", [
    {"message": "failed"}, {"hasNext": True}, {"nextCursor": "other"}, {"isPartial": True},
    {"securities": [{"figi": "A", "balance": 3.99, "blocked": 2.99}]},
    {"securities": [{"figi": "A", "balance": "4", "blocked": True}]},
    {"securities": [{"figi": "A", "balance": "50", "blocked": None}]},
    {"securities": [{"figi": "B", "instrumentUid": "uid-A", "balance": "0", "blocked": "50"}]},
    {"securities": [{"figi": "A", "instrumentUid": "uid-B", "balance": "50", "blocked": "0"}]},
])
def test_ContradictoryCustodyCannotAuthorizeClose(limits: dict) -> None:
    """Reject partial responses, lossy counts and conflicting secondary identities before dispatch."""

    client = _Client([dict(_ORDER, instrumentUid="uid-A")])
    client.iList["Shares"]["A"]["uid"] = "uid-A"
    client.iList["Shares"]["B"]["uid"] = "uid-B"
    client.RequestPositions.return_value = limits

    with pytest.raises(broker.UnresolvedOrder, match="custody"):
        client.CloseTrades(["A"])

    client.Trade.assert_not_called()


def test_ReadOnlyBookAcceptsMatchingFigiWithUnpinnedUid() -> None:
    """Support old catalogues for quotes without letting that exception authorize a write."""

    client = _Client([])
    client.figi = "A"
    client.ticker = ""
    client.depth = 1
    del client.GetCurrentPrices
    book = {
        "figi": "A", "instrumentUid": "uid-A", "asks": [{"price": {"units": "1", "nano": 2}, "quantity": "1"}], "bids": [],
    }
    client.SendAPIRequest.return_value = book
    assert client.GetCurrentPrices(show=False)["buy"][0]["price"] == 1.000000002, "An unpinned UID blocked a matching quote"

    with pytest.raises(ValueError, match="order book"):
        client.BuyLimit(1, 1)

    assert all(call.args[0].endswith("/GetOrderBook") for call in client.SendAPIRequest.call_args_list), "A write escaped"
    client.iList["Shares"]["B"]["uid"] = "uid-A"

    with pytest.raises(ValueError, match="order book"):
        client.GetCurrentPrices(show=False)


def test_FuturesCloseUsesFuturesOnly() -> None:
    """An empty securities section cannot hide a valid futures balance."""

    client = _Client([_ORDER])
    client.RequestPortfolio.return_value["positions"][0]["instrumentType"] = "futures"
    future = client.iList["Shares"].pop("A")
    client.iList["Futures"]["A"] = dict(future, type="Futures")
    client.RequestPositions.return_value = {"futures": [{"figi": "A", "balance": "30", "blocked": "20"}]}
    client.CloseTrades(["B", "A"])
    client.Trade.assert_called_once_with(operation="Sell", lots=3)
    assert client.figi == "A", "The futures balance authorized another holding"


def test_IncompleteCustodyWithActiveOrderRequiresBalance() -> None:
    """A positive blocked amount alone cannot substantiate the available remainder of an active order."""

    client = _Client([_ORDER])
    client.RequestPositions.return_value = {"securities": [{"figi": "A", "blocked": "1"}]}
    client.CloseTrades(["A"])
    client.Trade.assert_not_called()


def test_MalformedActiveRequestKeyBlocksOnlyItsOwnHolding() -> None:
    """An unhashable order key must not hide an unrelated available position."""

    order = dict(_ORDER, orderRequestId=[], lotsExecuted="1", executionReportStatus=_PARTIAL,
                 stages=[{"tradeId": "first", "quantity": "1"}])
    client = _Client([order])
    client.CloseTrades(["A", "B"])
    client.Trade.assert_called_once_with(operation="Sell", lots=3)
    assert client.figi == "B", "An invalid active key authorized the disputed holding"
