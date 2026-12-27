"""Verify the boundary between broker replies and further order mutations."""

import json
from inspect import Parameter, signature
from unittest.mock import Mock, call

import pytest
import requests

from instrument_cache_fixtures import PublishCatalogueFixture, WriteCatalogueCache
from order_contract_fixtures import OrderExample
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.execution import FillProtectionPolicy
from tksbrokerapi.transport_errors import TransportError, TransportErrorKind

_KEY = "00000000-0000-4000-8000-000000000001"
_FILL = {"orderId": "exchange-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1"}
_LEGACY_DETAILED_FILL = {
    **_FILL, "stages": [{"tradeId": "fill-A", "quantity": "1", "price": {"units": "1", "nano": 0, "currency": "rub"}}],
}
_TIME = "2026-01-05T12:00:00Z"


@pytest.fixture
def trader(tmp_path, monkeypatch, request):
    """Use the actual order builders, catalog and Requests session with synthetic data."""

    monkeypatch.chdir(tmp_path)
    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "lot": 1, "currency": "rub", "step": 0.00001}
    cache = tmp_path / "catalog.json"
    second = {**instrument, "ticker": "NEXT", "figi": "SYNTHETIC-NEXT"}
    options = {**getattr(request, "param", {})}
    sandbox = options.pop("sandbox", True)
    WriteCatalogueCache(cache, {"Shares": {"DEMO": instrument, "NEXT": second}}, sandbox=sandbox)
    client = broker.TinkoffBrokerServer(token="synthetic", accountId="fixture", defaultCache=str(cache), sandbox=sandbox, **options)
    client.ticker = "DEMO"
    client._strict_order_receipts = True
    client.GetCurrentPrices = Mock(return_value={"closePrice": None, "lastPrice": None})

    return client


def Record(monkeypatch, *replies, server=broker.TKS_SANDBOX_REST_URL):
    """Replay status, body and optional headers below Requests' redirect handler."""

    sent = []

    def Send(adapter, request, **kwargs):
        """Collect every actual submission, including accidental follow-ups."""

        assert request.url.startswith(server + "/")
        sent.append((request.url.rsplit("/", 1)[-1], json.loads(request.body)))
        reply = replies[len(sent) - 1]

        if isinstance(reply, Exception):
            raise reply

        status, payload, *headers = reply
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = status
        response.headers.update(headers[0] if headers else {})
        response._content = payload if isinstance(payload, bytes) else json.dumps(payload).encode()
        response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

    return sent


def StateExample(receipt: dict, requested: int) -> dict:
    """Produce separate readback evidence for a synthetic POST acknowledgement."""

    state = OrderExample("GetOrderState")["OrderState"]
    state.update(receipt, lotsRequested=str(requested), orderRequestId=_KEY)
    state["stages"][0]["quantity"] = state["lotsExecuted"]

    return state


def AssertProtectionPause(caplog: pytest.LogCaptureFixture, *, filled: int, tp: str | None = None, sl: str | None = None) -> None:
    """Require the operator's pause warning to distinguish the requested protection legs."""

    warnings = [record.getMessage() for record in caplog.records
                if record.levelname == "WARNING" and record.getMessage().startswith("Trading paused")]
    assert len(warnings) == 1, "A single trade must emit one protection pause warning"
    warning = warnings[0]
    assert f"[{filled}] filled lots" in warning, "The warning lost the confirmed fill quantity"
    assert "[0] lots without confirmed protection" not in warning and "0 lots without confirmed protection" not in warning, (
        "A missing protection leg was presented as zero remaining exposure"
    )
    assert "Reconcile the original order, position and active stops" in warning, "The warning lost recovery guidance"

    if "acknowledged" not in (tp, sl):
        assert f"[{filled}] lots without confirmed protection" in warning, "The warning lost the unprotected exposure"

    for leg, expected in (("TP", tp), ("SL", sl)):
        statuses = [status for status in ("acknowledged", "not submitted", "unconfirmed") if f"{leg} {status}" in warning]
        assert statuses == ([expected] if expected is not None else []), f"Incorrect {leg} status in {warning!r}"


@pytest.mark.parametrize("trader", [{}, {"fill_protection_policy": "strict_halt"}], indirect=True)
@pytest.mark.parametrize("side", ["Buy", "Sell"])
@pytest.mark.parametrize("lots", [1, 3])
def test_ProtectionUsesSeparateMatchingOrderState(trader, monkeypatch, caplog, side: str, lots: int) -> None:
    """Read the exact exchange order and protect its confirmed quantity once per requested stop."""

    entry = OrderExample("PostOrder")["PostOrderResponse"]
    entry.update(orderRequestId=_KEY, direction=f"ORDER_DIRECTION_{side.upper()}", lotsExecuted=str(lots), lotsRequested=str(lots))
    trader.iList["Shares"]["DEMO"]["lot"] = 10
    state = StateExample(entry, lots)
    sent = Record(monkeypatch, (200, entry), (200, state), (200, {"stopOrderId": "profit"}), (200, {"stopOrderId": "loss"}))
    assert trader.Trade(side, lots=lots, tp=2, sl=1, request_id=_KEY) == entry, "The readback replaced the primary receipt"
    assert not trader.Paused, "Two matching stop acknowledgements left the client paused"
    assert "Trading paused" not in caplog.text, "Complete protection emitted a pause warning"
    assert [route for route, _ in sent] == ["PostOrder", "GetOrderState", "PostStopOrder", "PostStopOrder"]
    assert sent[0][1]["orderId"] == _KEY, "The entry lost its request key"
    assert sent[1][1] == {"accountId": "fixture", "orderId": entry["orderId"], "orderIdType": "ORDER_ID_TYPE_EXCHANGE"}
    opposite = "SELL" if side == "Buy" else "BUY"
    assert [(body["stopOrderType"], body["quantity"], body["direction"], body["accountId"], body["instrumentId"])
            for _, body in sent[2:]] == [
        ("STOP_ORDER_TYPE_TAKE_PROFIT", str(lots), f"STOP_ORDER_DIRECTION_{opposite}", "fixture", "SYNTHETIC"),
        ("STOP_ORDER_TYPE_STOP_LOSS", str(lots), f"STOP_ORDER_DIRECTION_{opposite}", "fixture", "SYNTHETIC"),
    ], "Protection differed from the confirmed position"
    assert len({sent[0][1]["orderId"], sent[2][1]["orderId"], sent[3][1]["orderId"]}) == 3, "A mutation reused an idempotency key"


@pytest.mark.parametrize("trader", [{}, {"fill_protection_policy": "strict_halt"}], indirect=True)
@pytest.mark.parametrize("change", [
    {"accountId": "foreign"}, {"figi": "foreign"}, {"direction": "ORDER_DIRECTION_SELL"},
    {"orderId": "foreign"}, {"orderRequestId": "foreign"}, {"lotsRequested": "3"},
    {"lotsExecuted": "1"}, {"executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"},
    {"stages": [{"tradeId": "trade-A", "quantity": "3"}]},
    {"stages": [{"tradeId": "trade-A", "quantity": "2", "price": {"units": "10", "nano": 0, "currency": "usd"}}]},
    {"executedOrderPrice": {"units": "20", "nano": 0, "currency": "usd"}},
])
def test_ConflictingOrderStatePreventsProtection(trader, monkeypatch, change: dict) -> None:
    """Distinguish a conflicting read from a read that supplies no execution detail."""

    entry = OrderExample("PostOrder")["PostOrderResponse"]
    entry.update(orderRequestId=_KEY, lotsRequested="2", lotsExecuted="2")
    state = StateExample(entry, 2) | change
    sent = Record(monkeypatch, (200, entry), (200, state))
    assert trader.Trade("Buy", lots=2, tp=2, sl=1, request_id=_KEY) == entry, "The original acknowledgement was discarded"
    assert trader.Paused, "A contradictory read authorized further trading"
    assert [route for route, _ in sent] == ["PostOrder", "GetOrderState"], "An uncertain fill triggered another write"

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.Buy()

    assert len(sent) == 2, "The paused session replayed the entry"


def test_LostMarketReplyIsNotRetried(trader, monkeypatch) -> None:
    """A timeout on the original market mutation blocks subsequent submissions."""

    sent = Record(monkeypatch, requests.ReadTimeout("synthetic reply lost"))
    assert trader.Trade("Buy", lots=2, request_id=_KEY) == {}, "The client reported an acknowledgement it never received"

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.Buy()

    assert trader.Paused and [route for route, _ in sent] == ["PostOrder"], "An unresolved mutation was replayed"
    assert sent[0][1]["orderId"] == _KEY, "The submitted request key cannot be reconciled"


def FutureInstrument(trader):
    """Move the synthetic listing to the futures catalogue with an exact point tick."""

    instrument = trader.iList["Shares"].pop("DEMO")
    instrument.update(type="Futures", instrumentType="future", classCode="SPBFUT", step=0.01)
    trader.iList["Futures"]["DEMO"] = instrument
    PublishCatalogueFixture(trader)

    return trader.iList["Futures"]["DEMO"]


def FuturesPointFill(limit: str, fill: str, *, executed: str = "75626.92854") -> dict:
    """Build the exact mixed-unit shape observed from sandbox PostOrder."""

    def Wire(value: str, currency: str | None = None) -> dict:
        whole, _, fraction = value.partition(".")
        row = {"units": whole, "nano": int(fraction.ljust(9, "0")) if fraction else 0}

        if currency is not None:
            row["currency"] = currency

        return row

    return {
        **_FILL,
        "initialOrderPricePt": Wire(limit),
        "initialOrderPrice": Wire(fill, "pt."),
        "initialSecurityPrice": Wire(fill, "pt."),
        "totalOrderAmount": Wire(fill, "pt."),
        "executedOrderPrice": Wire(executed, "rub"),
    }


def TraceStopFailures(trader, monkeypatch):
    """Record the transport classification before Trade preserves the earlier fill."""

    dispatch = trader._DispatchOrder
    failures = []

    def Observe(url, body, instrument, id_field):
        """Keep the actual transport and its original exception."""

        try:
            return dispatch(url, body, instrument, id_field)

        except TransportError as error:
            if id_field == "stopOrderId":
                failures.append(error)

            raise

    monkeypatch.setattr(trader, "_DispatchOrder", Observe)

    return failures


@pytest.mark.parametrize("change", [
    {"lotsExecuted": "2"}, {"lotsExecuted": True}, {"lotsRequested": "3"}, {"orderId": "  "},
    {"executionReportStatus": "UNKNOWN"}, {"executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"},
    {"orderRequestId": "foreign"}, {"accountId": "other"}, {"figi": "different"}, {"direction": "ORDER_DIRECTION_SELL"},
    {"accountId": "fixture", "brokerAccountId": "other"}, {"instrumentId": "other"}, {"instrumentUid": "other"},
    {"stopOrderId": "wrong-kind"}, {"orderType": "ORDER_TYPE_LIMIT"},
    {"ticker": "NEXT"}, {"classCode": "SPBFUT"},
])
def test_InconsistentFillCannotTriggerProtection(trader, monkeypatch, change):
    """Reject ambiguous fills before the first protective write."""

    trader.iList["Shares"]["DEMO"]["classCode"] = "TQBR"
    PublishCatalogueFixture(trader)
    entry = {**_FILL, "figi": "SYNTHETIC", "ticker": "DEMO", "classCode": "TQBR", **change}
    sent = Record(monkeypatch, (200, entry), (200, {"stopOrderId": "unexpected"}))

    with pytest.raises(broker.UnresolvedOrder):
        trader.Trade("Buy", lots=1, tp=1, request_id=_KEY)

    assert trader.Paused and [method for method, _ in sent] == ["PostOrder"]


@pytest.mark.parametrize("trader", [{}, {"fill_protection_policy": "strict_halt"}], indirect=True)
@pytest.mark.parametrize("operation", ["Buy", "Sell"])
@pytest.mark.parametrize("lots", [1, 3])
@pytest.mark.parametrize("readback", ["omitted-stages", "empty-stages", "unavailable"])
def test_AggregateOnlyTradeProtectionIsBoundedByPolicy(trader, monkeypatch, caplog, operation, lots, readback):
    """Use at most one validated stop at the confirmed quantity and pause the classic client."""

    entry = _FILL if lots == 1 else {**_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"}
    state = {**entry, "lotsRequested": str(lots), "orderRequestId": _KEY}
    trader.retry = 0
    detail = {
        "omitted-stages": (200, state), "empty-stages": (200, {**state, "stages": []}),
        "unavailable": (503, {"code": 14, "message": "synthetic unavailable"}),
    }[readback]
    contain = trader.FillProtectionPolicy is FillProtectionPolicy.PROTECT_THEN_PAUSE
    replies = [(200, entry), detail, *([(200, {"stopOrderId": "first"})] if contain else []), (200, state)]
    sent = Record(monkeypatch, *replies)
    assert trader.Trade(operation, lots=lots, tp=1, sl=.5, request_id=_KEY) == entry and trader.Paused

    for call_order in (lambda: trader.Trade(operation, request_id=_KEY), lambda: trader.BuyStop(1, .5), trader.CloseAll):
        with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
            call_order()

    assert trader.ReconcileOrder(_KEY) == state and trader.Paused, "Safe recovery read changed authorization"
    assert [method for method, _ in sent] == ["PostOrder", "GetOrderState", *(["PostStopOrder"] if contain else []), "GetOrderState"]
    assert [payload["orderId"] for method, payload in sent if method == "GetOrderState"] == [entry["orderId"], _KEY]

    if contain:
        stop = sent[2][1]
        assert stop["quantity"] == "1" and stop["stopOrderType"] == "STOP_ORDER_TYPE_TAKE_PROFIT"
        assert stop["direction"] == ("STOP_ORDER_DIRECTION_SELL" if operation == "Buy" else "STOP_ORDER_DIRECTION_BUY")

    AssertProtectionPause(caplog, filled=1, tp="acknowledged" if contain else "not submitted", sl="not submitted")


@pytest.mark.parametrize("trader", [{"fill_protection_policy": "strict_halt"}], indirect=True)
@pytest.mark.parametrize(("tp", "sl", "expected"), [(1, 0, "TP"), (0, .5, "SL")])
def test_StrictHaltDescribesOnlyTheRequestedStop(trader, monkeypatch, caplog, tp: float, sl: float, expected: str) -> None:
    """Report an unsubmitted single leg when strict halt disallows aggregate fallback."""

    entry = OrderExample("PostOrder")["PostOrderResponse"]
    entry.update(orderRequestId=_KEY, lotsRequested="1", lotsExecuted="1")
    state = StateExample(entry, 1)
    del state["stages"]
    sent = Record(monkeypatch, (200, entry), (200, state))

    assert trader.Trade("Buy", tp=tp, sl=sl, request_id=_KEY) == entry and trader.Paused, "Strict halt lost the fill or pause"
    assert [route for route, _ in sent] == ["PostOrder", "GetOrderState"], "Strict halt allowed a protective write"
    AssertProtectionPause(caplog, filled=1, **{expected.lower(): "not submitted"})


@pytest.mark.parametrize("first_acknowledged", [False, True])
@pytest.mark.parametrize("failure", [
    pytest.param((400, {"code": 3, "message": "declined"}), id="rejected"),
    pytest.param(requests.ReadTimeout("synthetic reply lost"), id="lost-acknowledgement"),
])
def test_ProtectionPauseIdentifiesTheAttemptedStop(trader, monkeypatch, caplog, first_acknowledged: bool, failure) -> None:
    """Distinguish a failed attempt from both an acknowledged leg and an unsent leg."""

    entry = OrderExample("PostOrder")["PostOrderResponse"]
    entry.update(orderRequestId=_KEY, lotsRequested="1", lotsExecuted="1")
    state = StateExample(entry, 1)
    first = [(200, {"stopOrderId": "profit"})] if first_acknowledged else []
    sent = Record(monkeypatch, (200, entry), (200, state), *first, failure)
    trader._cli_writes = broker._cli_status.WriteEvidence()

    assert trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY) == entry, "A failed stop replaced the primary acknowledgement"
    assert trader.Paused and trader._order_submission_failed, "A failed stop left further writes enabled"
    assert trader._cli_writes.Result() == 64, "The failed stop lost the unresolved-write exit code"

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.Buy()

    assert [route for route, _ in sent] == [
        "PostOrder", "GetOrderState", *(["PostStopOrder"] if first_acknowledged else []), "PostStopOrder",
    ], "A failed stop triggered a retry or another order"
    stop_types = ["STOP_ORDER_TYPE_TAKE_PROFIT", "STOP_ORDER_TYPE_STOP_LOSS"]
    assert [body["stopOrderType"] for _, body in sent[2:]] == stop_types[:2 if first_acknowledged else 1]
    AssertProtectionPause(
        caplog, filled=1, tp="acknowledged" if first_acknowledged else "unconfirmed",
        sl="unconfirmed" if first_acknowledged else "not submitted",
    )


@pytest.mark.parametrize("trader", [{}, {"fill_protection_policy": "strict_halt"}], indirect=True)
@pytest.mark.parametrize("operation", ["Buy", "Sell"])
@pytest.mark.parametrize("status", ["FILL", "PARTIALLYFILL"])
def test_MissingExecutedLotsCannotSizeProtection(trader, monkeypatch, caplog, operation: str, status: str) -> None:
    """Keep the original receipt without mistaking requested lots for execution evidence."""

    receipt = {
        "orderId": "exchange-id", "orderRequestId": _KEY, "lotsRequested": "3",
        "executionReportStatus": f"EXECUTION_REPORT_STATUS_{status}",
    }
    sent = Record(monkeypatch, (200, receipt), (200, {"stopOrderId": "unexpected"}))
    result = trader.Trade(operation, lots=3, tp=1, sl=.5, request_id=_KEY)
    assert result == receipt and trader.Paused, "Uncertain execution lost its receipt or allowed another write"
    assert [route for route, _ in sent] == ["PostOrder"], "An unverified count authorized a stop"
    assert "[3] filled lots" not in caplog.text and "filled [3/3]" not in caplog.text, "Requested size became a fill"

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.Trade(operation)

    assert len(sent) == 1, "The pause allowed another submission"


@pytest.mark.parametrize("trader", [{}, {"fill_protection_policy": "strict_halt"}], indirect=True)
@pytest.mark.parametrize("count", [1, 2])
def test_StageSumCannotSubstituteForExecutedLots(trader, monkeypatch, count: int) -> None:
    """Even a matching sum in a legacy extension cannot replace the PostOrderResponse count."""

    stages = [{"tradeId": "first", "quantity": "1"}, {"tradeId": "second", "quantity": count}]
    receipt = {"orderId": "exchange", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "stages": stages}
    sent = Record(monkeypatch, (200, receipt), (200, {"stopOrderId": "unexpected"}))
    assert trader.Trade("Buy", lots=3, tp=1, request_id=_KEY) == receipt, "The primary receipt changed"
    assert trader.Paused, "A stage sum was treated as the executed quantity"
    assert [route for route, _ in sent] == ["PostOrder"], "Legacy detail authorized a protective order"


@pytest.mark.parametrize("operation", ["Buy", "Sell"])
@pytest.mark.parametrize(("detail", "paused"), [
    ({}, True),
    ({"stages": [{"tradeId": "first", "quantity": "2"}]}, True),
    ({"lotsExecuted": "2"}, False),
    ({"lotsExecuted": "2", "stages": [{"tradeId": "first", "quantity": "1"}]}, True),
    ({"lotsExecuted": "2", "stages": [{"tradeId": "first", "quantity": "2"}]}, False),
])
def test_LimitFillRequiresConsistentExecutionEvidence(trader, monkeypatch, operation: str, detail, paused: bool) -> None:
    """An explicit contradictory breakdown must stop further writes without discarding the limit receipt."""

    receipt = {"orderId": "exchange", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", **detail}
    sent = Record(monkeypatch, (200, receipt))
    assert trader.Order(operation, "Limit", 2, 1, request_id=_KEY) == receipt, "The limit receipt changed"
    assert trader.Paused is paused, "The limit acknowledgement produced the wrong pause state"
    assert [route for route, _ in sent] == ["PostOrder"], "The limit order was replayed"


@pytest.mark.parametrize("kind", ["Limit", "Stop"])
@pytest.mark.parametrize(("field", "changed"), [("ticker", "NEXT"), ("classCode", "SPBFUT"), ("uid", "uid-B")])
def test_PinStandaloneIdentity(trader, monkeypatch, kind, field, changed):
    """The live catalogue cannot rebind a standalone order while its receipt is in flight."""

    trader.iList["Shares"]["DEMO"].update(uid="uid-A", classCode="TQBR")
    PublishCatalogueFixture(trader)
    row = trader.iList["Shares"]["DEMO"]
    reply = {"stopOrderId": "stop"} if kind == "Stop" else {
        "orderId": "limit", "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW",
    }
    reply["instrumentUid" if field == "uid" else field] = changed
    sent = Record(monkeypatch, (200, reply))
    send = trader.SendAPIRequest

    def UpdateCatalogue(*args, **kwargs):
        """Refresh the same row after dispatch and before validation."""

        receipt = send(*args, **kwargs)
        row[field] = changed

        return receipt

    monkeypatch.setattr(trader, "SendAPIRequest", UpdateCatalogue)

    with pytest.raises(broker.UnresolvedOrder, match="identity"):
        trader.Order("Buy", kind, 2, 1)

    assert trader.Paused and len(sent) == 1, "A foreign acknowledgement authorized a retry"


@pytest.mark.parametrize("origin", ["receipt", "first_stage"])
@pytest.mark.parametrize("board", ["TQBR", None, " SPBFUT", "TQ\x00BR", 1])
def test_BoardConflictAcrossExecutionEvidence(trader, monkeypatch, origin, board):
    """Enforce a single board even if the local catalogue omits it."""

    entry = dict(_FILL, lotsExecuted="2", stages=[
        {"tradeId": "a", "quantity": "1"}, {"tradeId": "b", "quantity": "1", "classCode": "SPBFUT"},
    ])
    source = entry if origin == "receipt" else entry["stages"][0]
    source["classCode"] = board

    if board != "TQBR":
        del entry["stages"][1]["classCode"]

    sent = Record(monkeypatch, (200, entry), (200, {"stopOrderId": "unexpected"}))
    assert trader.Buy(2, tp=1) == entry and trader.Paused, "A board conflict lost its fill or allowed a retry"
    assert [route for route, _ in sent] == ["PostOrder"], "Mixed boards authorized protection"


@pytest.mark.parametrize("field", [
    "lot", "currency", "uid", "step", "minPriceIncrement", "endpoint", "ticker", "classCode",
    "type", "instrumentType", "instrumentKind",
])
def test_ParentScopeSurvivesCatalogueMutation(trader, monkeypatch, field):
    """Stop when the provider scope or the same mutable catalogue row changes during dispatch."""

    state = StateExample({**_FILL, "direction": "ORDER_DIRECTION_SELL"}, 1)
    sent = Record(monkeypatch, (200, _FILL), (200, state))
    send = trader.SendAPIRequest
    row = trader.iList["Shares"]["DEMO"]
    row.update(classCode="TQBR", type="Shares", instrumentType="share", instrumentKind="INSTRUMENT_TYPE_SHARE")
    row["minPriceIncrement"] = {"units": "0", "nano": 10000}
    PublishCatalogueFixture(trader)
    row = trader.iList["Shares"]["DEMO"]

    def ChangeAfterSubmit(url, *args, **kwargs):
        """Change terms to another valid grid so price validation alone cannot detect the switch."""

        response = send(url, *args, **kwargs)

        if not url.endswith("/PostOrder"):
            return response

        if field == "endpoint":
            trader.server = "https://changed.invalid/rest"

        elif field == "minPriceIncrement":
            row[field]["nano"] *= 2

        else:
            row[field] = {
                "lot": 10, "currency": "eur", "uid": "changed", "step": 0.1, "ticker": "NEXT", "classCode": "SPBFUT",
                "type": "Currencies", "instrumentType": "etf", "instrumentKind": "INSTRUMENT_TYPE_CURRENCY",
            }[field]

        return response

    monkeypatch.setattr(trader, "SendAPIRequest", ChangeAfterSubmit)
    assert trader.Trade("Sell", sl=2, request_id=_KEY) == _FILL and trader.Paused, "A scope change lost the confirmed fill or its pause"
    expected = ["PostOrder"] if field == "endpoint" else ["PostOrder", "GetOrderState"]
    assert [op for op, _ in sent] == expected, "Protection used unverified terms after the entry"


@pytest.mark.parametrize("when", ["entry_reply", "state_reply", "stop_lookup"])
def test_AccountSwitchCannotSendProtectionInAnotherAccount(trader, monkeypatch, caplog, when):
    """Retain the original exposure when the selected account changes during a trade."""

    sent = Record(monkeypatch, (200, _FILL), (200, StateExample(_FILL, 1)))
    send = trader.SendAPIRequest
    prices = trader.GetCurrentPrices

    def SwitchOnEntryReply(url, *args, **kwargs):
        """Change the selected account after the original request reaches the broker."""

        response = send(url, *args, **kwargs)

        if (when, url.rsplit("/", 1)[-1]) in (("entry_reply", "PostOrder"), ("state_reply", "GetOrderState")):
            trader.accountId = "other"

        return response

    def SwitchOnStopLookup(*args, **kwargs):
        """Change the selected account while the protective order resolves its instrument."""

        if when == "stop_lookup" and sent:
            trader.accountId = "other"

        return prices(*args, **kwargs)

    monkeypatch.setattr(trader, "SendAPIRequest", SwitchOnEntryReply)
    monkeypatch.setattr(trader, "GetCurrentPrices", SwitchOnStopLookup)

    assert trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY) == _FILL and trader.Paused
    expected = [("PostOrder", "fixture")]

    if when != "entry_reply":
        expected.append(("GetOrderState", "fixture"))

    assert [(method, payload["accountId"]) for method, payload in sent] == expected
    AssertProtectionPause(caplog, filled=1, tp="not submitted", sl="not submitted")

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.BuyStop(1, .5)


@pytest.mark.parametrize("trader", [{}, {"fill_protection_policy": FillProtectionPolicy.STRICT_HALT}], indirect=True)
@pytest.mark.parametrize("evidence", [
    {"stages": []}, {"stages": None}, {"stages": {}},
    {"stages": [{"tradeId": "fill-A", "quantity": "2"}]},
    {"stages": [{"tradeId": "fill-A", "quantity": True}]},
    {"stages": [{"tradeId": "exchange-id", "quantity": "1"}]},
    {"stages": [{"tradeId": "fill-A", "quantity": "1", "brokerAccountId": "other"}]},
    {"stages": [{"tradeId": "fill-A", "quantity": "1", "ticker": "NEXT"}]},
    {"stages": [{"tradeId": "fill-A", "quantity": "1", "lots": "2"}]},
    {"stages": [{"tradeId": "fill-A", "quantity": "1", "price": "invalid"}]},
    {"stages": [{"tradeId": "fill-A", "quantity": "1", "price": {"units": "1", "nano": 0, "currency": "usd"}}]},
    {"stages": [{"tradeId": "fill-A", "quantity": "1", "price": {"units": "1", "nano": -1, "currency": "rub"}}]},
    {"stages": [{"tradeId": "fill-A", "quantity": "1", "price": {"units": "1", "nano": 0}}]},
    {"stages": _LEGACY_DETAILED_FILL["stages"], "executions": [{"tradeId": "fill-B", "quantity": "1"}]},
])
def test_SuppliedButUnusableStagesNeverAuthorizeProtection(trader, monkeypatch, evidence):
    """Preserve a coherent aggregate fill and halt before either stop on unusable detail."""

    entry = {**_FILL, **evidence}
    sent = Record(monkeypatch, (200, entry))
    assert trader.Trade("Sell", tp=1, sl=.5, request_id=_KEY) == entry and trader.Paused
    assert [method for method, _ in sent] == ["PostOrder"]


@pytest.mark.parametrize("location", [
    "currency", "executedOrderPrice", "totalOrderAmount", "initialOrderPrice", "initialSecurityPrice", "stage",
    "stage-account", "price-account",
])
def test_MarketCurrencyConflictStopsProtectionWithoutLosingFill(trader, monkeypatch, location):
    """A price with a conflicting currency or account cannot authorize default protection."""

    usd = {"units": "1", "nano": 0, "currency": "usd"}
    foreign = {**usd, "currency": "rub", "brokerAccountId": "other"}
    entry = dict(_FILL)

    if location in ("stage", "stage-account"):
        first = _LEGACY_DETAILED_FILL["stages"][0]
        second = {"tradeId": "fill-B", "quantity": "1", "price": usd if location == "stage" else foreign}
        entry.update(lotsExecuted="2", stages=[first, second])

    elif location == "price-account":
        entry["executedOrderPrice"] = foreign

    else:
        entry[location] = "usd" if location == "currency" else usd

    sent = Record(monkeypatch, (200, entry), (200, {"stopOrderId": "unexpected"}))
    result = trader.Trade("Buy", lots=int(entry["lotsExecuted"]), tp=1, sl=.5, request_id=_KEY)
    assert result == entry and trader.Paused, "The original fill must remain visible on the paused client"
    assert [method for method, _ in sent] == ["PostOrder"], "Conflicting price evidence triggered a protective order"


def test_ConsistentMarketPricesAuthorizeProtection(trader, monkeypatch):
    """Preserve aggregation and case-insensitive currency matching across different money fields."""

    price = {"units": "1", "nano": 0, "currency": "RUB", "accountId": "fixture"}
    entry = {
        **_LEGACY_DETAILED_FILL, "ticker": "DEMO", "classCode": "TQBR", "currency": "rub",
        "executedOrderPrice": price, "totalOrderAmount": price,
    }
    sent = Record(monkeypatch, (200, entry), (200, {"stopOrderId": "guard"}))
    assert trader.Trade("Buy", tp=1, request_id=_KEY) == entry and not trader.Paused
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "Valid prices blocked protection"


@pytest.mark.parametrize(("operation", "limit", "fill", "executed"), [
    ("Buy", "90.70", "90.67", "75660.30686"),
    ("Sell", "90.58", "90.63", "75626.92854"),
])
def test_SandboxFuturePointReceiptDoesNotPauseConfirmedLimit(trader, monkeypatch, operation, limit, fill, executed):
    """Accept only the observed mixed-unit one-contract sandbox receipt without rewriting it."""

    FutureInstrument(trader)
    receipt = FuturesPointFill(limit, fill, executed=executed)
    sent = Record(monkeypatch, (200, receipt))

    assert trader.Order(operation, "Limit", 1, limit, request_id=_KEY) == receipt
    assert not trader.Paused
    assert len(sent) == 1 and sent[0][0] == "PostOrder"
    assert sent[0][1]["priceType"] == "PRICE_TYPE_POINT"


@pytest.mark.parametrize("trader", [{"sandbox": False}], indirect=True)
def test_ProductionFuturePointReceiptRemainsFailClosed(trader, monkeypatch):
    """Do not generalize the observed sandbox exception to the production endpoint."""

    FutureInstrument(trader)
    receipt = FuturesPointFill("90.70", "90.67", executed="75660.30686")
    sent = Record(monkeypatch, (200, receipt), server=broker.TKS_PRODUCTION_REST_URL)

    assert trader.Order("Buy", "Limit", 1, "90.70", request_id=_KEY) == receipt
    assert trader.Paused and len(sent) == 1


def test_InvalidSandboxFuturePointReceiptPausesWithoutRetry(trader, monkeypatch):
    """Keep a mixed point/money shape fail-closed and block the next write."""

    FutureInstrument(trader)
    receipt = FuturesPointFill("90.70", "90.67")
    receipt["totalOrderAmount"] = {"units": "75610", "nano": 239_380_000, "currency": "rub"}
    sent = Record(monkeypatch, (200, receipt))

    assert trader.Order("Buy", "Limit", 1, "90.70", request_id=_KEY) == receipt
    assert trader.Paused and len(sent) == 1

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.SellLimit(1, 90.8)

    assert len(sent) == 1, "An invalid point receipt authorized a second submission"


@pytest.mark.parametrize("change", [
    "production",
    "non-future",
    "unknown-unit",
    "point-executed-money",
    "zero-executed-money",
    "point-commission",
    "invalid-commission-unit",
    "mixed-point-fields",
    "missing-point-field",
    "missing-executed-money",
    "off-grid-fill",
    "worse-buy-fill",
    "limit-echo-conflict",
    "point-limit-echo",
    "receipt-unit-conflict",
    "supplied-stages",
    "echo-account-conflict",
    "multiple-lots",
])
def test_FuturesPointReceiptExceptionRejectsUnverifiedShapes(trader, change):
    """Confine the provider exception to the one independently observed sandbox shape."""

    instrument = FutureInstrument(trader)
    request = {
        "accountId": "fixture", "orderId": _KEY, "orderType": "ORDER_TYPE_LIMIT", "quantity": "1",
        "price": {"units": "90", "nano": 700_000_000}, "priceType": "PRICE_TYPE_POINT",
        "direction": "ORDER_DIRECTION_BUY",
    }
    receipt = FuturesPointFill("90.70", "90.67")
    allow = True
    filled = 1

    if change == "production":
        allow = False
    elif change == "non-future":
        instrument["type"] = "Shares"
        instrument["instrumentType"] = "share"
    elif change == "unknown-unit":
        for field in broker._FUTURES_POINT_RECEIPT_FIELDS:
            receipt[field]["currency"] = "pts"
    elif change == "point-executed-money":
        receipt["executedOrderPrice"]["currency"] = "pt."
    elif change == "zero-executed-money":
        receipt["executedOrderPrice"] = {"units": "0", "nano": 0, "currency": "rub"}
    elif change == "point-commission":
        receipt["executedCommission"] = {"units": "1", "nano": 0, "currency": "pt."}
    elif change == "invalid-commission-unit":
        receipt["executedCommission"] = {"units": "1", "nano": 0, "currency": "us$"}
    elif change == "mixed-point-fields":
        receipt["totalOrderAmount"]["currency"] = "rub"
    elif change == "missing-point-field":
        receipt.pop("initialSecurityPrice")
    elif change == "missing-executed-money":
        receipt.pop("executedOrderPrice")
    elif change == "off-grid-fill":
        receipt = FuturesPointFill("90.70", "90.675")
    elif change == "worse-buy-fill":
        receipt = FuturesPointFill("90.70", "90.71")
    elif change == "limit-echo-conflict":
        receipt["initialOrderPricePt"]["nano"] = 690_000_000
    elif change == "point-limit-echo":
        receipt["initialOrderPricePt"]["currency"] = "pt."
    elif change == "receipt-unit-conflict":
        receipt["priceType"] = "PRICE_TYPE_CURRENCY"
    elif change == "supplied-stages":
        receipt["stages"] = [
            {"tradeId": "fill-A", "quantity": "1", "price": {"units": "1", "nano": 0, "currency": "rub"}},
        ]
    elif change == "echo-account-conflict":
        receipt["initialOrderPricePt"]["accountId"] = "other"
    elif change == "multiple-lots":
        request["quantity"] = "2"
        filled = 2

    assert broker._OrderFillBreakdown(
        receipt, request, filled, instrument, allow_sandbox_futures_points=allow,
    ) is broker._FillBreakdown.INVALID


@pytest.mark.parametrize("policy", [None, "C", " strict_halt", [], False])
def test_InvalidClassicFillProtectionPolicyPrecedesStartupIO(monkeypatch, policy):
    """Validate settings before credentials, catalogue setup or outbound requests."""

    token = Mock()
    monkeypatch.setattr(broker, "_TInvestToken", token)

    with pytest.raises(ValueError):
        broker.TinkoffBrokerServer(fill_protection_policy=policy)

    token.assert_not_called()


def test_ClassicFillProtectionPolicySupportsSignatureInspection():
    """Publish the keyword option and its enum type through Python introspection."""

    option = signature(broker.TinkoffBrokerServer).parameters["fill_protection_policy"]
    assert option.kind is Parameter.KEYWORD_ONLY and option.annotation == (FillProtectionPolicy | str)
    assert option.default is FillProtectionPolicy.PROTECT_THEN_PAUSE


@pytest.mark.parametrize(("initial_rejected", "stale_rejected"), [(False, False), (False, True), (True, False), (True, True)])
def test_StaleExchangeAcknowledgementCannotAuthorizeProtection(trader, monkeypatch, initial_rejected, stale_rejected):
    """A reused exchange ID cannot identify a second submission, even on a refusal."""

    refusal = {**_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "lotsExecuted": "0"}
    first = refusal if initial_rejected else _LEGACY_DETAILED_FILL
    reply = {**(refusal if stale_rejected else _FILL), "orderRequestId": _KEY}

    sent = Record(monkeypatch, (200, first), (200, reply), (200, _LEGACY_DETAILED_FILL))
    trader._cli_writes = broker._cli_status.WriteEvidence()
    assert trader.Buy() == first and not trader.Paused
    assert trader._cli_writes.Result() == (broker._ExitCode.BROKER_REJECTED if initial_rejected else broker._ExitCode.OK)
    trader.figi = ""
    trader.ticker = "NEXT"

    with pytest.raises(broker.UnresolvedOrder, match="earlier broker identifier"):
        trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY)

    assert trader.Paused, "A stale exchange ID failed to pause the client"
    assert trader._cli_writes.Result() == broker._ExitCode.CONNECTOR_WRITE_UNRESOLVED

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.Trade("Buy", request_id=_KEY)

    assert [body["instrumentId"] for _, body in sent] == ["SYNTHETIC", "SYNTHETIC-NEXT"]
    fresh = broker.TinkoffBrokerServer(
        token="synthetic", accountId="fixture", defaultCache=trader.iListDumpFile, sandbox=True,
    )
    fresh.ticker = "DEMO"
    fresh.GetCurrentPrices = trader.GetCurrentPrices
    assert fresh.Buy() == _LEGACY_DETAILED_FILL and not fresh.Paused, "Order identity tracking escaped the client"
    assert [method for method, _ in sent] == ["PostOrder", "PostOrder", "PostOrder"]


def test_RejectedStatusWithPositiveExecutionEvidenceIsUnresolved(trader, monkeypatch):
    """A contradictory refusal cannot authorize a protection order or the next instrument."""

    trader._cli_writes = broker._cli_status.WriteEvidence()
    receipt = {**_LEGACY_DETAILED_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED", "lotsExecuted": "0"}
    sent = Record(monkeypatch, (200, receipt))
    assert trader.Buy(tp=1) == receipt and trader.Paused
    assert trader._cli_writes.Result() == broker._ExitCode.CONNECTOR_WRITE_UNRESOLVED
    trader.figi = ""
    trader.ticker = "NEXT"

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.Sell(tp=1)

    assert [method for method, _ in sent] == ["PostOrder"]


def test_PreviousStopAcknowledgementCannotCoverAnotherTrade(trader, monkeypatch, caplog):
    """An accepted stop identifier from the previous trade cannot confirm a new take profit."""

    guard = {"stopOrderId": "stop-A"}
    next_fill = {**_LEGACY_DETAILED_FILL, "orderId": "exchange-next", "stages": [{"tradeId": "fill-next", "quantity": "1"}]}
    sent = Record(monkeypatch, (200, _LEGACY_DETAILED_FILL), (200, guard), (200, next_fill), (200, guard))
    assert trader.Buy(tp=1) == _LEGACY_DETAILED_FILL and not trader.Paused
    trader.figi = ""
    trader.ticker = "NEXT"
    assert trader.Buy(tp=1, sl=.5) == next_fill and trader.Paused
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder", "PostOrder", "PostStopOrder"]
    AssertProtectionPause(caplog, filled=1, tp="unconfirmed", sl="not submitted")


def test_InvalidReceiptEncodingCannotConfirmFill(trader, monkeypatch):
    """Do not replace an invalid byte in an exchange ID and act on the damaged receipt."""

    raw = json.dumps(_FILL).encode().replace(b"exchange-id", b"exchange-\xff")
    sent = Record(monkeypatch, (200, raw), (200, {"stopOrderId": "unexpected"}))

    with pytest.raises(TransportError) as failure:
        trader.Trade("Buy", tp=1, request_id=_KEY)

    assert failure.value.kind is TransportErrorKind.INVALID_PAYLOAD
    assert len(sent) == 1


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("status", [307, 308, 403, 429, 503])
def test_CancellationRequiresHTTPSuccess(trader, monkeypatch, status, stop):
    """A time-shaped error body cannot turn an HTTP failure into a cancellation."""

    sent = Record(monkeypatch, (status, {"time": _TIME}, {"Location": trader.server + "/other"}))

    with pytest.raises(TransportError) as failure:
        trader.CloseOrders(["id"], [] if stop else ["id"], ["id"] if stop else [])

    assert failure.value.status_code == status
    assert [method for method, _ in sent] == ["CancelStopOrder" if stop else "CancelOrder"]


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("error", [False, True])
def test_CancellationMarkerAndErrorAreDistinct(trader, monkeypatch, stop, error):
    """A code contradicts a successful timestamp even when HTTP returned 200."""

    sent = Record(monkeypatch, (200, {"time": _TIME, **({"code": 7} if error else {})}))
    trader.CloseOrders(["id"], [] if stop else ["id"], ["id"] if stop else [])
    assert trader._order_submission_failed is error
    assert len(sent) == 1


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("first", [{}, {"error": "declined"}, {"time": _TIME}])
def test_CancelEachOrderOnceAndStopOnAmbiguity(trader, monkeypatch, strict, stop, first):
    """Only a successful cancellation permits the next distinct request."""

    trader._strict_order_receipts = strict
    active = ["a", "b"]
    sent = Record(monkeypatch, (200, first), (200, {"time": _TIME}), (200, {"time": _TIME}))
    trader.CloseOrders(active, [] if stop else active, active if stop else [])
    field = "stopOrderId" if stop else "orderId"
    expected = active if "time" in first else ["a"]
    assert [body[field] for _, body in sent] == expected, "A cancellation was replayed or followed after an error"
    assert trader._order_submission_failed is ("time" not in first), "Cancellation failure was lost"


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("scope", ["all", "orders", "instrument"])
def test_UnconfirmedCancellationPreventsPositionClose(trader, monkeypatch, strict, scope):
    """A failed cancellation in a nested operation also stops the enclosing close."""

    trader._strict_order_receipts = strict
    trader.RequestPendingOrders = Mock(return_value=[{"orderId": "pending"}])
    trader.RequestStopOrders = Mock(return_value=[{"stopOrderId": "stop"}])
    trader.Overview = Mock(return_value={"stat": {
        "orders": [{"orderID": "pending", "figi": "SYNTHETIC"}],
        "stopOrders": [{"orderID": "stop", "figi": "SYNTHETIC"}],
    }})
    trader.CloseAllTrades = Mock()
    trader.CloseTrades = Mock()
    trader.IsInPortfolio = Mock(return_value=True)
    sent = Record(monkeypatch, (200, {}), (200, {"time": _TIME}))

    if scope == "instrument":
        trader.CloseAllByFIGI("SYNTHETIC")

    elif scope == "orders":
        trader.CloseAll("orders", "shares")

    else:
        trader.CloseAll()

    assert [method for method, _ in sent] == ["CancelOrder"], "An ambiguous cancellation triggered another write"
    assert trader._order_submission_failed, "The enclosing close lost a cancellation error"
    trader.CloseAllTrades.assert_not_called()
    trader.CloseTrades.assert_not_called()


@pytest.mark.parametrize("pending", [[], ["ambiguous"]])
def test_MissingOrAmbiguousOrderCannotAuthorizeCancellation(trader, monkeypatch, pending):
    """A missing ID or one shared by a stop and pending order needs reconciliation first."""

    sent = Record(monkeypatch, (200, {"time": _TIME}))

    if pending:
        with pytest.raises(ValueError, match="ambiguous"):
            trader.CloseOrders(["other", "ambiguous"], [*pending, "other"], pending)

    else:
        trader.CloseOrders(["ambiguous", "other"], ["other"], [])

    assert not sent and trader._order_submission_failed, "The client guessed which order to cancel"


@pytest.mark.parametrize(("field", "identifier"), [("orders", "orderId"), ("stopOrders", "stopOrderId")])
@pytest.mark.parametrize("case", [
    "error", "incomplete", "null", "blank", "padded", "foreign", "wrong_type", "empty",
    "foreign_envelope", "foreign_alias", "row_error", "row_code",
    "more_pages", "cursor", "bad_cursor", "bad_token", "terminal",
])
def test_CloseAllValidatesBothOrderListsBeforeWriting(trader, monkeypatch, field, identifier, case):
    """Even a valid first order cannot be cancelled if either active-order list is uncertain."""

    valid = {identifier: "active", "accountId": "fixture"}
    cases = {
        "error": {"error": "synthetic-private"}, "incomplete": {"hasNext": True}, "null": {field: None},
        "blank": {field: [valid, {identifier: ""}]}, "padded": {field: [valid, {identifier: " padded "}]},
        "foreign": {field: [valid, {identifier: "other", "accountId": "synthetic-private"}]},
        "wrong_type": {field: [valid, 42]}, "empty": {},
        "foreign_envelope": {"accountId": "fixture", "brokerAccountId": "synthetic-private", field: [valid]},
        "foreign_alias": {field: [valid, {identifier: "other", "brokerAccountId": "synthetic-private"}]},
        "row_error": {field: [valid, {identifier: "other", "error": "synthetic-private"}]},
        "row_code": {field: [valid, {identifier: "other", "code": 7}]},
        "more_pages": {field: [valid], "nextPageToken": "more"},
        "cursor": {field: [valid], "hasNext": False, "nextCursor": "more"},
        "bad_cursor": {field: [valid], "nextCursor": None},
        "bad_token": {field: [valid], "nextPageToken": False},
        "terminal": {field: [], "hasNext": False, "nextCursor": "", "nextPageToken": ""},
    }
    lists = {"orders": {"orders": [{"orderId": "pending"}]}, "stopOrders": {"stopOrders": [{"stopOrderId": "stop"}]}}
    lists[field] = cases[case]
    sent = Record(monkeypatch, (200, lists["orders"]), (200, lists["stopOrders"]), (200, {"time": _TIME}))
    trader.Overview = Mock()

    if case in ("empty", "terminal"):
        trader.CloseAll("orders")
        cancellation = "CancelStopOrder" if field == "orders" else "CancelOrder"
        assert [method for method, _ in sent] == ["GetOrders", "GetStopOrders", cancellation], "Empty list was rejected"

    else:
        with pytest.raises(broker.UnresolvedOrder) as failure:
            trader.CloseAll()

        assert "synthetic-private" not in str(failure.value), "The response body leaked"
        assert all(method in ("GetOrders", "GetStopOrders") for method, _ in sent), "An invalid list allowed a write"
        trader.Overview.assert_not_called()


def test_RetryOnlyTheReadAfterRedirectedOrder(trader, monkeypatch):
    """A redirected exact-price order stays single-shot while state reads retain their retry budget."""

    wait = Mock()
    monkeypatch.setattr(broker, "monotonic", lambda: sum(item.args[0] for item in wait.call_args_list))
    monkeypatch.setattr(broker, "sleep", wait)
    trader.pause = 1
    sent = Record(
        monkeypatch, (308, _FILL, {"Location": trader.server + "/other"}),
        (429, _FILL, {"Retry-After": "2"}), (503, _FILL), (200, {**_FILL, "orderRequestId": _KEY}),
    )

    with pytest.raises(TransportError) as failure:
        trader.Order("Buy", "Limit", 1, 0.00001, request_id=_KEY)

    assert failure.value.status_code == 308
    assert trader.ReconcileOrder(_KEY)["orderId"] == _FILL["orderId"]
    assert [method for method, _ in sent] == ["PostOrder", "GetOrderState", "GetOrderState", "GetOrderState"]
    assert sent[0][1]["price"] == {"units": "0", "nano": 10_000}
    assert sent[0][1]["orderId"] == _KEY
    assert all(body["orderId"] == _KEY and body["orderIdType"] == "ORDER_ID_TYPE_REQUEST" for _, body in sent[1:])
    assert wait.call_args_list == [call(2), call(2)]


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("operation", ["Buy", "Sell"])
@pytest.mark.parametrize("reply", [
    (200, {}), (503, {"code": 3}), (200, {"stopOrderId": "stop", "error": "declined"}),
    (200, {"code": 3, "message": " "}), (200, {"code": 3, "message": "declined", "stopOrderId": "stop"}),
    (200, {"code": 3.0, "message": "declined"}), (200, {"code": 3, "message": "declined", "error": "timeout"}),
    (200, {"stopOrderId": "stop", "executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"}),
    (200, {"stopOrderId": "stop", "executionReportStatus": "EXECUTION_REPORT_STATUS_CANCELLED"}),
])
def test_UnconfirmedTakeProfitStopsFurtherWrites(trader, monkeypatch, strict, operation, reply):
    """Keep the original fill visible and send no second stop after an ambiguous or rejected first stop."""

    trader._strict_order_receipts = strict
    sent = Record(monkeypatch, (200, _LEGACY_DETAILED_FILL), reply, (200, {"stopOrderId": "unexpected"}))
    result = trader.Trade(operation, tp=1, sl=.5, request_id=_KEY)
    assert result == _LEGACY_DETAILED_FILL, "The original market fill was lost"
    assert trader._order_submission_failed, "Missing protection was lost"
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"]
    assert sent[1][1]["stopOrderType"] == "STOP_ORDER_TYPE_TAKE_PROFIT", "The first stop changed"


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("confirmed", [False, True])
def test_PartialFillChecksEachStopIndependently(trader, monkeypatch, strict, confirmed):
    """An incomplete entry still permits a second stop when the first one was confirmed."""

    trader._strict_order_receipts = strict
    entry = {**_LEGACY_DETAILED_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"}
    last = {"stopOrderId": "second"} if confirmed else {"error": "declined"}
    sent = Record(monkeypatch, (200, entry), (200, {"stopOrderId": "first"}), (200, last))
    assert trader.Trade("Buy", lots=2, tp=1, sl=.5, request_id=_KEY) == entry, "The partial fill was lost"
    assert trader._order_submission_failed is (strict or not confirmed), "An incomplete entry or rejected stop was forgotten"
    assert [body["quantity"] for _, body in sent] == ["2", "1", "1"], "An unfilled lot was protected or retried"
    assert [body["stopOrderType"] for _, body in sent[1:]] == [
        "STOP_ORDER_TYPE_TAKE_PROFIT", "STOP_ORDER_TYPE_STOP_LOSS",
    ], "Stops were reordered or duplicated"


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("status", [200, 400])
@pytest.mark.parametrize("operation", ["Buy", "Sell"])
@pytest.mark.parametrize("lots", [1, 3])
def test_ExplicitTakeProfitRefusalStopsBatch(trader, monkeypatch, strict, status, operation, lots):
    """Stop at a definitive refusal and leave the confirmed exposure for the caller."""

    trader._strict_order_receipts = strict
    entry = _LEGACY_DETAILED_FILL if lots == 1 else {**_LEGACY_DETAILED_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"}
    sent = Record(monkeypatch, (200, entry), (status, {"code": 3, "message": "declined"}), (200, {"stopOrderId": "unexpected"}))
    result = trader.Trade(operation, lots=lots, tp=1, sl=.5, request_id=_KEY)
    assert result == entry, "The original fill or its executed quantity was lost"
    assert trader._order_submission_failed, "The rejected protection was reported as complete"
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "A refusal triggered another submission"
    assert sent[1][1]["stopOrderType"] == "STOP_ORDER_TYPE_TAKE_PROFIT", "The first stop changed"
    assert sent[1][1]["quantity"] == "1", "The stop covered unfilled lots"


@pytest.mark.parametrize("status", [429, 503])
def test_TransportFailureCannotAuthorizeStopLoss(trader, monkeypatch, status):
    """Never infer a definitive refusal from an error body after a transient HTTP failure."""

    sent = Record(monkeypatch, (200, _LEGACY_DETAILED_FILL), (status, {"code": 3, "message": "declined"}))
    failures = TraceStopFailures(trader, monkeypatch)

    assert trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY) == _LEGACY_DETAILED_FILL and trader.Paused
    assert len(failures) == 1 and failures[0].status_code == status, "A transient failure looked like a definitive refusal"
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "An uncertain stop triggered a write"


@pytest.mark.parametrize(("status", "payload"), [
    (400, b'{"code":3,"message":"synthetic-private-\xff"}'),
    (400, b'{"code":13,"code":3,"message":"synthetic-private"}'),
    (200, b'{"code":13,"code":3,"message":"synthetic-private"}'),
    (200, b'{"stopOrderId":"","stopOrderId":"synthetic-private"}'),
    (200, b'{"stopOrderId":"synthetic-private","lotsExecuted":1,"lotsExecuted":0}'),
])
def test_MalformedProtectionCannotAuthorizeAnotherWrite(trader, monkeypatch, caplog, status, payload):
    """Reject duplicate fields and corrupted bytes without disclosing the response."""

    sent = Record(monkeypatch, (200, _LEGACY_DETAILED_FILL), (status, payload), (200, {"stopOrderId": "unexpected"}))
    failures = TraceStopFailures(trader, monkeypatch)

    assert trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY) == _LEGACY_DETAILED_FILL and trader.Paused
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "Another stop followed a malformed reply"
    assert len(failures) == 1 and failures[0].__context__ is None, "A decoder error exposed the original response"
    assert "synthetic-private" not in str(failures[0]) + caplog.text, "The raw error body leaked"


@pytest.mark.parametrize("change", [
    {"executionReportStatus": "UNKNOWN"}, {"executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"},
    {"lotsExecuted": "1"}, {"lotsRequested": "2"},
    {"stopOrderId": _LEGACY_DETAILED_FILL["orderId"]}, {"stopOrderType": "STOP_ORDER_TYPE_STOP_LOSS"}, {"accountId": "other"},
])
def test_ContradictoryStopDoesNotConfirmProtection(trader, monkeypatch, caplog, change):
    """A stop ID cannot prove protection when the receipt contradicts the request or reports a fill."""

    sent = Record(monkeypatch, (200, _LEGACY_DETAILED_FILL), (200, {"stopOrderId": "stop", **change}))

    assert trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY) == _LEGACY_DETAILED_FILL and trader.Paused
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "An uncertain stop triggered a write"
    AssertProtectionPause(caplog, filled=1, tp="unconfirmed", sl="not submitted")


@pytest.mark.parametrize("change", [
    {"orderId": " padded "}, {"lotsExecuted": False}, {"lotsExecuted": "0"}, {"lotsExecuted": "2"},
    {"lotsRequested": "3"}, {"lotsRequested": None}, {"lotsExecuted": str(2**63), "lotsRequested": str(2**63)},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"},
    {"stages": [{"tradeId": "fill-A", "quantity": "2"}]},
    {"stages": [{"tradeId": _KEY, "quantity": "1"}]},
])
def test_InconsistentRecoveryDoesNotConfirmFill(trader, monkeypatch, change):
    """A matching order key is insufficient when the broker state has inconsistent fills."""

    sent = Record(monkeypatch, (200, {**_FILL, "lotsRequested": "1", **change}))

    with pytest.raises(broker.UnresolvedOrder, match="matching order state"):
        trader.ReconcileOrder(_KEY)

    assert [method for method, _ in sent] == ["GetOrderState"], "Recovery triggered another order"


@pytest.mark.parametrize(("status", "filled"), [
    ("NEW", 0), ("REJECTED", 0), ("CANCELLED", 0), ("PARTIALLYFILL", 1), ("CANCELLED", 1), ("FILL", 3),
])
def test_RecoverConsistentOrderState(trader, monkeypatch, status, filled):
    """Keep actual executions visible even when the remaining lots have been cancelled."""

    state = {
        "orderId": "exchange-id", "lotsRequested": "3", "executionReportStatus": f"EXECUTION_REPORT_STATUS_{status}",
    }

    if filled:
        state["lotsExecuted"] = str(filled)
        state["stages"] = [{"tradeId": "fill-A", "quantity": str(filled)}]

    sent = Record(monkeypatch, (200, state))
    assert trader.ReconcileOrder(_KEY) == state, "The confirmed order state was lost"
    assert [method for method, _ in sent] == ["GetOrderState"], "Recovery repeated a write"


@pytest.mark.parametrize("issue", [{"error": "declined"}, {"time": "not-a-date"}, {"time": True}])
def test_AmbiguousCancellation(trader, monkeypatch, issue):
    """Malformed cancellation markers cannot authorize a success report."""

    sent = Record(monkeypatch, (200, {"time": _TIME, **issue}))
    trader.CloseOrders(["id"], ["id"], [])
    assert trader._order_submission_failed and len(sent) == 1


@pytest.mark.parametrize("stop", [False, True])
@pytest.mark.parametrize("account", [
    {"accountId": "other"}, {"accountId": "fixture", "brokerAccountId": "other"},
    {"accountId": "fixture", "brokerAccountId": "fixture"},
])
def test_CancellationMustMatchTheSelectedAccount(trader, monkeypatch, stop, account):
    """Only a cancellation for the selected account can authorize the next request."""

    sent = Record(monkeypatch, (200, {"time": _TIME, **account}), (200, {"time": _TIME}))
    active = ["a", "b"]
    trader.CloseOrders(active, [] if stop else active, active if stop else [])
    accepted = "other" not in account.values()
    expected = active if accepted else ["a"]
    field = "stopOrderId" if stop else "orderId"
    assert [body[field] for _, body in sent] == expected, "A foreign cancellation authorized another write"
    assert trader._order_submission_failed is not accepted, "Cancellation scope was ignored"


def test_ForeignAccountAliasCannotResolveAnOrderAfterRestart(trader, monkeypatch):
    """A matching order request ID cannot override an explicit account conflict."""

    sent = Record(monkeypatch, (200, {**_FILL, "orderRequestId": _KEY, "accountId": "fixture", "brokerAccountId": "other"}))

    with pytest.raises(broker.UnresolvedOrder):
        trader.ReconcileOrder(_KEY)

    assert [method for method, _ in sent] == ["GetOrderState"], "A conflicting read caused another request"


@pytest.mark.parametrize("strict", [False, True])
def test_ForeignStopCannotAuthorizeAnotherProtectiveOrder(trader, monkeypatch, strict):
    """Stop after a conflicting take-profit acknowledgement even with a nonempty stop ID."""

    trader._strict_order_receipts = strict
    stop = {"stopOrderId": "first", "accountId": "fixture", "brokerAccountId": "other"}
    sent = Record(monkeypatch, (200, _LEGACY_DETAILED_FILL), (200, stop), (200, {"stopOrderId": "unexpected"}))

    assert trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY) == _LEGACY_DETAILED_FILL and trader.Paused
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "A foreign stop triggered a write"


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize(("method", "field"), [("CancelOrder", "orderId"), ("CancelStopOrder", "stopOrderId")])
@pytest.mark.parametrize("echo", ["omitted", "matching", "foreign", "null", "wrong-kind", "both"])
def test_CancelReceiptMustIdentifyTheSubmittedOrder(trader, monkeypatch, strict, method, field, echo):
    """Only an unambiguous cancellation may authorize the next request in either receipt mode."""

    trader._strict_order_receipts = strict
    stop = field == "stopOrderId"
    other = "orderId" if stop else "stopOrderId"
    replies = {
        "omitted": {}, "matching": {field: "first"}, "foreign": {field: "second"},
        "null": {field: None}, "wrong-kind": {other: "first"}, "both": {field: "first", other: "second"},
    }
    sent = Record(monkeypatch, (200, {"time": _TIME, **replies[echo]}), (200, {"time": _TIME}))
    active = ["first", "second"]
    trader.CloseOrders(active, [] if stop else active, active if stop else [])
    accepted = echo in ("omitted", "matching")
    expected = active if accepted else ["first"]
    assert sent == [(method, {"accountId": "fixture", field: key}) for key in expected]
    assert trader._order_submission_failed is not accepted, "An ambiguous receipt was reported as success"


@pytest.mark.parametrize("kind", ["Limit", "Stop"])
@pytest.mark.parametrize("status", [307, 503])
def test_UncertainStandaloneOrderPausesClient(trader, monkeypatch, kind, status):
    """A lost standalone receipt bars any subsequent entry on the same client."""

    sent = Record(monkeypatch, (status, {"code": 13, "message": "unavailable"}), (200, _LEGACY_DETAILED_FILL))

    if status == 307:
        with pytest.raises(TransportError):
            trader.Order("Buy", kind, 1, 100.0)

    else:
        trader.Order("Buy", kind, 1, 100.0)

    assert trader.Paused

    with pytest.raises(broker.UnresolvedOrder, match="Trading paused"):
        trader.Buy()

    assert len(sent) == 1, "An uncertain order was followed by another write"


def test_NewOrderWithExecutionDetailStopsBeforeProtection(trader, monkeypatch):
    """The broker cannot claim zero fills and report a trade on the same acknowledgement."""

    receipt = {**_LEGACY_DETAILED_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_NEW", "lotsExecuted": "0"}
    sent = Record(monkeypatch, (200, receipt), (200, {"stopOrderId": "unexpected"}))

    with pytest.raises(broker.UnresolvedOrder, match="Execution detail conflicts"):
        trader.Buy(tp=101, sl=98)

    assert trader.Paused and [method for method, _ in sent] == ["PostOrder"]
