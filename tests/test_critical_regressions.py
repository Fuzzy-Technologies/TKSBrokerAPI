"""Replay stateful portfolio and ledger transitions at the final broker request boundary."""

import json
from pathlib import Path
from unittest.mock import Mock

import pytest

from tksbrokerapi import TKSBrokerAPI as broker


def Amount(kopecks):
    """Build a signed, exact RUB amount for the recorded response."""

    sign = -1 if kopecks < 0 else 1
    units, fraction = divmod(abs(kopecks), 100)

    return {"currency": "rub", "units": str(sign * units), "nano": sign * fraction * 10_000_000}


def CloseFill(order_id, lots, *, status="FILL", detailed=True):
    """Return a synthetic close acknowledgement with optional, consistent execution detail."""

    receipt = {"orderId": order_id, "executionReportStatus": f"EXECUTION_REPORT_STATUS_{status}", "lotsExecuted": str(lots)}

    if detailed:
        receipt["stages"] = [{"tradeId": f"execution-{order_id}", "quantity": str(lots), "price": Amount(100)}]

    return receipt


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Use real lookup and payload construction with synthetic instruments and no network."""

    monkeypatch.chdir(tmp_path)
    catalogue = {section: {} for section in broker.TKS_INSTRUMENTS}

    for ticker, figi, lot in (("FIRST", "id-A", 10), ("SECOND", "id-B", 100_000)):
        catalogue["Shares"][ticker] = {
            "ticker": ticker, "figi": figi, "lot": lot, "step": .01, "type": "Shares", "currency": "rub",
        }

    Path("cache.json").write_text(json.dumps(catalogue), encoding="utf-8")
    denied = Mock(side_effect=AssertionError("Unexpected broker call"))
    monkeypatch.setattr(broker.TinkoffBrokerServer, "SendAPIRequest", denied)
    session = broker.TinkoffBrokerServer("fixture", accountId="paper", sandbox=True, defaultCache="cache.json")
    session.GetCurrentPrices = Mock(return_value={"buy": [], "sell": [], "closePrice": 1, "lastPrice": 1})

    return session


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(("first", "completed", "paused"), [
    pytest.param({}, False, True, id="missing-receipt"),
    pytest.param({"code": 3}, False, True, id="error-envelope"),
    pytest.param(CloseFill("first", 0, status="NEW", detailed=False), False, False, id="working"),
    pytest.param(CloseFill("first", 1, status="PARTIALLYFILL"), False, False, id="detailed-partial"),
    pytest.param(CloseFill("first", 1, status="PARTIALLYFILL", detailed=False), False, True, id="aggregate-partial"),
    pytest.param(CloseFill("first", 2, detailed=False), False, True, id="aggregate-full"),
    pytest.param(CloseFill("first", 2), True, False, id="detailed-full"),
])
def test_NextPositionRequiresConfirmedClose(client, strict, first, completed, paused):
    """Advance to a new instrument only after the previous full fill has complete detail."""

    client._strict_order_receipts = strict
    portfolio = {"stat": {section: [] for section in broker.TKS_INSTRUMENTS}}

    for ticker, figi, lot in (("FIRST", "id-A", 10), ("SECOND", "id-B", 100_000)):
        portfolio["stat"]["Shares"].append({
            "ticker": ticker, "figi": figi, "lots": 2, "volume": 2 * lot, "lotSize": lot,
            "blocked": 0, "availableLots": 2, "direction": "Long",
        })

    client.SendAPIRequest = Mock(side_effect=[first, CloseFill("second", 2)])
    client.CloseTrades(["FIRST", "SECOND"], portfolio)
    ids = [call.kwargs["_internalBody"]["instrumentId"] for call in client.SendAPIRequest.call_args_list]
    assert ids == (["id-A", "id-B"] if completed else ["id-A"]), "A close was repeated or followed prematurely"
    assert client._order_submission_failed is not completed, "An incomplete close was lost"
    assert client.Paused is paused, "The close receipt produced the wrong session pause state"


@pytest.mark.parametrize(("first", "expected", "paused"), [
    pytest.param({}, ["Shares"], True, id="missing-receipt"),
    pytest.param(CloseFill("first", 2, detailed=False), ["Shares"], True, id="aggregate-full"),
    pytest.param(CloseFill("first", 2), ["Shares", "Bonds"], False, id="detailed-full"),
])
def test_CloseAllRequiresCompleteFirstCategory(client, first, expected, paused):
    """A second instrument category shares the same close outcome as the first one."""

    stats = {section: [] for section in broker.TKS_INSTRUMENTS}
    stats["Shares"] = [{
        "figi": "id-A", "ticker": "FIRST", "lots": 2, "volume": 20, "lotSize": 10,
        "blocked": 0, "availableLots": 2, "direction": "Long",
    }]
    client.Overview = Mock(return_value={"stat": stats})
    client.CloseAllTrades = Mock(wraps=client.CloseAllTrades)
    client.SendAPIRequest = Mock(return_value=first)
    client.CloseAll("shares", "bonds", "currencies")
    categories = [call.args[0] for call in client.CloseAllTrades.call_args_list]
    assert categories == expected, "Close state did not reach the outer batch"
    assert client.Paused is paused, "The outer batch lost the session pause state"
    client.SendAPIRequest.assert_called_once()


@pytest.mark.parametrize("detailed", [True, False], ids=["detailed", "aggregate-only"])
@pytest.mark.parametrize("reservation", ["position", "order", "both"])
def test_RepeatedCloseAndExplicitCancellation(client, reservation, detailed):
    """Preserve reservation reconciliation and keep explicit cancellation available during a trading pause."""

    held = 50
    active = True
    events = []

    def Snapshot():
        """Return units and broker totals at the current simulation step."""

        events.append(("read", held))
        portfolio = {field: Amount(0) for field in (
            "totalAmountCurrencies", "totalAmountBonds", "totalAmountEtf", "totalAmountFutures",
        )}
        portfolio["totalAmountShares"] = portfolio["totalAmountPortfolio"] = Amount(held * 100)
        portfolio["positions"] = [{
            "figi": "id-A", "instrumentType": "share", "quantity": Amount(held * 100), "currentPrice": Amount(100),
        }]

        return portfolio

    def Limits():
        """Model the custody endpoint reporting a reserve in units, or omitting it."""

        blocked = 20 if active and reservation != "order" else 0

        return {"securities": [{"figi": "id-A", "balance": str(held - blocked), "blocked": str(blocked)}]}

    def Pending():
        """Expose a two-lot sell only to the scenarios with order evidence."""

        if not active or reservation == "position":
            return []

        return [{
            "orderId": "working", "figi": "id-A", "direction": "ORDER_DIRECTION_SELL",
            "lotsRequested": "2", "lotsExecuted": "0", "orderType": "ORDER_TYPE_LIMIT",
            "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "orderDate": "2026-01-05T12:00:00Z",
            "initialSecurityPrice": Amount(120), "currency": "rub",
        }]

    def Send(url, **kwargs):
        """Apply each recorded submission to the next read, without an actual broker."""

        nonlocal held, active
        payload = json.loads(client.body)
        method = url.rsplit("/", 1)[-1]
        assert payload["accountId"] == "paper", "The operation left the simulated account"

        if method == "CancelOrder":
            assert payload["orderId"] == "working" and active, "Unexpected cancellation"
            active = False
            events.append(("cancel", held))

            return {"time": "2026-01-05T12:01:00Z"}

        assert method == "PostOrder" and payload["instrumentId"] == "id-A", "Wrong endpoint or instrument"
        assert payload["direction"] == "ORDER_DIRECTION_SELL", "Position close reversed direction"
        lots = int(payload["quantity"])
        events.append(("sell", lots))
        held -= 10 * lots

        return CloseFill(f"closed-{payload['orderId']}", lots, detailed=detailed)

    client.RequestPortfolio = Snapshot
    client.RequestPositions = Limits
    client.RequestPendingOrders = Pending
    client.RequestStopOrders = list
    client.SendAPIRequest = Send
    client.CloseTrades(["FIRST"])

    if not detailed:
        assert client.Paused and held == 20 and active, "The aggregate fill did not pause before another close"
        assert events == [("read", 50), ("sell", 3)], "An aggregate-only fill triggered another operation"

        with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
            client.CloseAllByFIGI("id-A")

        if reservation != "position":
            client.CloseOrders(["working"])
            assert events[2:] == [("cancel", 20)] and not active, "An explicit cancellation also closed the position"

        with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
            client.CloseTrades(["FIRST"])

        assert client.Paused and held == 20, "The cancellation cleared the pause or sold the remaining position"
        assert [event for event in events if event[0] == "sell"] == [("sell", 3)], "The paused client sold again"

        return

    client.CloseTrades(["FIRST"])
    assert events == [("read", 50), ("sell", 3), ("read", 20)], "Repeat consumed reserved lots or cancelled an order"
    assert held == 20 and active, "The original reservation was disturbed"

    if reservation != "position":
        client.CloseAllByFIGI("id-A")
        assert events[3:] == [("read", 20), ("cancel", 20), ("read", 20), ("sell", 2)], "Missing post-cancel refresh"
        assert held == 0 and not active, "Cancellation did not release the last two lots"


def test_InstrumentSwitchAtSubmission(client):
    """Switch between explicit ticker and FIGI selections on the same live object."""

    submitted = []

    def Send(url, **kwargs):
        """Record the serialized request after lookup and order validation."""

        assert url.endswith("/PostOrder"), "Unexpected transport call"
        submitted.append(json.loads(client.body))

        return {"orderId": str(len(submitted)), "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"}

    client.SendAPIRequest = Send
    client.ticker = "FIRST"
    client.BuyLimit(lots=1, targetPrice=100)
    client.ticker, client.figi = "", "id-B"
    client.BuyLimit(lots=2, targetPrice=101)
    client.ticker, client.figi = "FIRST", ""
    client.BuyLimit(lots=3, targetPrice=102)
    pairs = [(order["instrumentId"], order["quantity"]) for order in submitted]
    assert pairs == [("id-A", "1"), ("id-B", "2"), ("id-A", "3")], "A prior selection leaked into an order"
    assert len({order["orderId"] for order in submitted}) == 3, "Distinct orders shared a request key"


@pytest.mark.parametrize(("estimate", "posted"), [(21, 20), (20, 21), (20, 20), (0, 0)])
def test_LateFeeInOperationsLedger(client, estimate, posted):
    """Observe delayed posting, a real zero and repeated ledger snapshots without replaying a fill."""

    clock = 0
    calls = []
    purchase = {
        "figi": "id-A", "date": "2026-01-05T12:00:00Z", "quantity": "10", "state": "OPERATION_STATE_EXECUTED",
        "operationType": "OPERATION_TYPE_BUY", "payment": Amount(-2000),
    }
    fee = dict(purchase, quantity="0", operationType="OPERATION_TYPE_BROKER_FEE", payment=Amount(-posted))

    def Send(url, **kwargs):
        """Publish the actual charge only when simulated time reaches the second read."""

        method = url.rsplit("/", 1)[-1]
        calls.append(method)

        if method == "PostOrder":
            return {"orderId": "fill", "lotsExecuted": "1", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
                    "initialCommission": Amount(estimate), "executedCommission": Amount(0)}

        assert method == "GetOperations", "The ledger read triggered an unrelated request"

        return {"operations": [purchase, fee] if clock >= 35 and posted else [purchase]}

    client.SendAPIRequest = Send
    client.ticker = "FIRST"
    receipt = client.BuyLimit(lots=1, targetPrice=2)

    for clock, expected in ((0, 0), (35, posted), (70, posted)):
        operations, stats = client.Deals("2026-01-05", "2026-01-05", onlyFiles=True)
        assert len(operations) == 1 + bool(expected), "Wrong ledger cardinality"
        assert round(stats["brokerCom"]["rub"] * 100) == -expected, "Fee estimate replaced an actual charge"
        assert stats["buyTotal"]["rub"] == -20, "Commission changed the purchase amount"

    assert receipt["initialCommission"] == Amount(estimate) and receipt["executedCommission"] == Amount(0)
    assert calls == ["PostOrder", "GetOperations", "GetOperations", "GetOperations"], "The fill was resubmitted"


@pytest.mark.parametrize("change", ["quote", "account", "endpoint", "headers", "positions"])
def test_CloseKeepsOriginalScope(client, change):
    """Reject foreign snapshots and stop a sequential close at the last confirmed position."""

    portfolio = {"stat": {section: [] for section in broker.TKS_INSTRUMENTS}, "raw": {}}

    for ticker, figi, lot in (("FIRST", "id-A", 10), ("SECOND", "id-B", 100_000)):
        portfolio["stat"]["Shares"].append({
            "ticker": ticker, "figi": figi, "lots": 2, "volume": 2 * lot, "lotSize": lot,
            "blocked": 0, "availableLots": 2, "direction": "Long",
        })

    if change in ("headers", "positions"):
        portfolio["raw"][change] = {"accountId": "foreign"}

    def Quote(**kwargs):
        """Switch accounts while resolving the first instrument."""

        if change == "quote":
            client.accountId = "foreign"

        return {"buy": [], "sell": [], "closePrice": 1, "lastPrice": 1}

    def Confirm(url, **kwargs):
        """Acknowledge the first fill and change a single binding on the shared client."""

        assert kwargs["_internalBody"]["accountId"] == "paper" and url.startswith(broker.TKS_SANDBOX_REST_URL)

        if change == "endpoint":
            client.server = broker.TKS_PRODUCTION_REST_URL

        else:
            client.accountId = "foreign"

        return CloseFill("first", 2)

    client.GetCurrentPrices = Quote
    client.SendAPIRequest = Mock(side_effect=Confirm)

    with pytest.raises(ValueError, match="account|Account"):
        client.CloseTrades(["FIRST", "SECOND"], portfolio)

    assert client.SendAPIRequest.call_count == int(change in ("account", "endpoint"))
