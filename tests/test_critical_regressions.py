"""Replay stateful portfolio and ledger transitions at the final broker request boundary."""

import json
from copy import deepcopy
from pathlib import Path
from unittest.mock import Mock

import pytest

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker


def Amount(minor_units: int, currency: str = "rub") -> dict[str, str | int]:
    """Build a signed wire amount in a currency with two minor-unit digits."""

    sign = -1 if minor_units < 0 else 1
    units, fraction = divmod(abs(minor_units), 100)

    return {"currency": currency, "units": str(sign * units), "nano": sign * fraction * 10_000_000}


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

    WriteCatalogueCache(Path("cache.json"), catalogue)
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
    pytest.param(CloseFill("first", 0, status="NEW", detailed=False), ["Shares"], False, id="working"),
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


@pytest.mark.parametrize("show_cancelled", [True, False], ids=["include-cancelled", "hide-cancelled"])
def test_DealsReconcileSignedCashByCurrency(client: broker.TinkoffBrokerServer, show_cancelled: bool) -> None:
    """Reconcile posted cash against independent statement balances in both report modes."""

    posted = [
        ("INPUT", "rub", 100_000), ("INPUT_SWIFT", "usd", 10_000),
        ("BUY", "rub", -23_425), ("BUY", "usd", -3_005),
        ("SELL", "rub", 19_650), ("SELL", "usd", 2_550), ("SELL", "rub", 405),
        ("OUTPUT", "rub", -8_050), ("OUTPUT", "usd", -1_525), ("OUTPUT_SWIFT", "usd", -225),
        ("DIVIDEND", "rub", 725), ("DIVIDEND", "usd", 310), ("DIVIDEND_TRANSFER", "usd", 72),
        ("COUPON", "rub", 1_275), ("COUPON", "usd", 695),
        ("BROKER_FEE", "rub", -57), ("BROKER_FEE", "usd", -43), ("BROKER_FEE", "rub", -26),
        ("ADVICE_FEE", "rub", -213), ("ADVICE_FEE", "usd", -17),
        ("CASH_FEE", "usd", -11), ("SERVICE_FEE", "rub", -119), ("MARGIN_FEE", "rub", -231),
        ("DIVIDEND_TAX", "rub", -131), ("TAX_CORRECTION", "rub", 27),
    ]
    operations = [
        {
            "id": f"operation-{index}", "figi": "", "quantity": "1" if kind in {"BUY", "SELL"} else "0",
            "date": f"2026-01-05T12:{index:02d}:00Z", "state": "OPERATION_STATE_EXECUTED",
            "operationType": f"OPERATION_TYPE_{kind}", "payment": Amount(amount, currency),
        }
        for index, (kind, currency, amount) in enumerate(posted)
    ]
    operations.extend([
        dict(operations[4], id="cancelled-sell", date="2026-01-05T13:00:00Z",
             state="OPERATION_STATE_CANCELED", payment=Amount(99_999)),
        dict(operations[3], id="pending-buy", date="2026-01-05T13:01:00Z",
             state="OPERATION_STATE_PROGRESS", payment=Amount(-88_888, "usd")),
        dict(operations[0], id="cancelled-advice", date="2026-01-05T13:02:00Z", operationType="OPERATION_TYPE_ADVICE_FEE",
             state="OPERATION_STATE_CANCELED", payment=Amount(-77_777)),
    ])
    transport = Mock(return_value={"operations": deepcopy(operations)})
    client.SendAPIRequest = transport
    rows, stats = client.Deals("2026-01-05", "2026-01-05", onlyFiles=True, showCancelled=show_cancelled)

    transport.assert_called_once_with(
        client.server + "/tinkoff.public.invest.api.contract.v1.OperationsService/GetOperations",
        reqType="POST", strict=True,
    )
    assert rows == operations, "Deals changed the raw broker rows while preparing the report"
    assert (stats["opsCount"], stats["buyCount"], stats["sellCount"]) == (5, 2, 3), (
        "Trade counts included a non-executed trade or non-trade cash movement"
    )
    expected = {
        "buyTotal": {"rub": -234.25, "usd": -30.05},
        "sellTotal": {"rub": 200.55, "usd": 25.50},
        "payIn": {"rub": 1000.00, "usd": 100.00},
        "payOut": {"rub": -80.50, "usd": -17.50},
        "divs": {"rub": 7.25, "usd": 3.82},
        "coupons": {"rub": 12.75, "usd": 6.95},
        "brokerCom": {"rub": -.83, "usd": -.54},
        "serviceCom": {"rub": -3.32, "usd": -.17},
        "marginCom": {"rub": -2.31},
        "allTaxes": {"rub": -1.04},
    }

    for category, amounts in expected.items():
        assert stats[category] == pytest.approx(amounts, rel=0, abs=1e-10), (
            f"{category} lost a payment, changed its sign, or used the wrong currency"
        )

    for currency, fee_total in (("rub", -4.15), ("usd", -.71)):
        assert stats["brokerCom"][currency] + stats["serviceCom"][currency] == pytest.approx(fee_total), (
            f"{currency} lost a broker or service charge or counted it twice"
        )

    for currency, opening, closing in (("rub", 200_000, 289_830), ("usd", 50_000, 58_801)):
        cash_delta = sum(stats[category].get(currency, 0) for category in expected)
        assert cash_delta == pytest.approx((closing - opening) / 100, rel=0, abs=1e-10), (
            f"{currency} signed cash flows failed to reconcile to the statement balance change"
        )

    report = Path(client.reportFile).read_text(encoding="utf-8")
    summary, _, detail = report.partition("All operations")
    cells = [tuple(cell.strip() for cell in line.split("|")[1:-1]) for line in summary.splitlines() if line.startswith("|")]
    assert {"rub, sell: +200.55", "usd, sell: +25.50"} <= {row[2] for row in cells}, (
        "The report lost a sale total or rendered it with the wrong sign"
    )
    assert {
        ("rub: +1000.00", "rub: -80.50", "rub: +7.25", "rub: +12.75"),
        ("usd: +100.00", "usd: -17.50", "usd: +3.82", "usd: +6.95"),
        ("rub: -0.83", "rub: -3.32", "rub: -2.31", "rub: -1.04"),
        ("usd: -0.54", "usd: -0.17", "—", "—"),
    } <= {row[1:] for row in cells}, "The report interchanged cash-flow columns or lost a signed currency amount"
    assert ("+999.99 rub" in detail) == show_cancelled, "The cancellation filter did not control the detailed rows"
    assert ("-777.77 rub" in detail) == show_cancelled, "The cancellation filter did not control cancelled Advice charges"
    assert "-888.88 usd" in detail, "The cancellation filter removed a pending operation"


@pytest.mark.parametrize("reverse", [False, True])
def test_BookedFeesAndTaxCorrections(client, reverse):
    """A large reversed payment must leave every small posting intact in either order."""

    postings = [
        ("INPUT", "rub", 10 ** 16, 0), ("INPUT", "rub", 0, 123_000_000),
        ("INPUT", "rub", 0, 234_000_000), ("INPUT", "rub", 0, 345_000_000),
        ("INPUT", "rub", -(10 ** 16), 0), ("INPUT", "rub", 0, 4_000_000),
        ("DIVIDEND_TAX", "kwd", 0, -123_500_000), ("TAX_CORRECTION", "kwd", 0, 1_000_000),
        ("COUPON", "jpy", 123, 500_000_000), ("COUPON", "xxx", 0, 12_345_678),
    ] + [("BROKER_FEE", "rub", 0, -10_000_000)] * 3
    rows = [
        {
            "id": str(index), "figi": "", "quantity": "0", "date": "2026-01-05T12:00:00Z",
            "state": "OPERATION_STATE_EXECUTED", "operationType": f"OPERATION_TYPE_{kind}",
            "payment": {"currency": code, "units": str(units), "nano": nano},
        }
        for index, (kind, code, units, nano) in enumerate(postings)
    ]
    client.SendAPIRequest = Mock(return_value={"operations": rows[::-1] if reverse else rows})
    _, totals = client.Deals("2026-01-05", "2026-01-05", onlyFiles=True)
    assert totals["payIn"]["rub"] == 0.706 and totals["brokerCom"]["rub"] == -0.03
    assert totals["allTaxes"]["kwd"] == -0.1225
    summary, _, detail = Path(client.reportFile).read_text(encoding="utf-8").partition("All operations")
    assert "rub: +0.71" in summary and "kwd: -0.122" in summary
    assert "jpy: +124" in summary and "xxx: +0.012345678" in summary
    assert "-0.1235 kwd" in detail and "+0.004 rub" in detail
