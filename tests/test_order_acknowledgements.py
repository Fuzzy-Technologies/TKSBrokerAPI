"""Verify the boundary between broker replies and further order mutations."""

import json
from unittest.mock import Mock, call

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.transport_errors import TransportError, TransportErrorKind

_KEY = "00000000-0000-4000-8000-000000000001"
_FILL = {"orderId": "exchange-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1"}
_TIME = "2026-01-05T12:00:00Z"


@pytest.fixture
def trader(tmp_path, monkeypatch):
    """Use the actual order builders, catalog and Requests session with synthetic data."""

    monkeypatch.chdir(tmp_path)
    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "lot": 1, "currency": "rub", "step": 0.00001}
    cache = tmp_path / "catalog.json"
    cache.write_text(json.dumps({"Shares": {"DEMO": instrument}}), encoding="utf-8")
    client = broker.TinkoffBrokerServer(token="synthetic", accountId="fixture", defaultCache=str(cache), sandbox=True)
    client.ticker = "DEMO"
    client._strict_order_receipts = True
    client.GetCurrentPrices = Mock(return_value={"closePrice": None, "lastPrice": None})

    return client


def Record(monkeypatch, *replies):
    """Replay status, body and optional headers below Requests' redirect handler."""

    sent = []

    def Send(adapter, request, **kwargs):
        """Collect every actual submission, including accidental follow-ups."""

        assert request.url.startswith(broker.TKS_SANDBOX_REST_URL + "/")
        sent.append((request.url.rsplit("/", 1)[-1], json.loads(request.body)))
        status, payload, *headers = replies[len(sent) - 1]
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


@pytest.mark.parametrize("change", [
    {"lotsExecuted": "2"}, {"lotsExecuted": True}, {"lotsRequested": "3"}, {"orderId": "  "},
    {"executionReportStatus": "UNKNOWN"}, {"executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"},
    {"orderRequestId": "foreign"}, {"accountId": "other"}, {"figi": "different"}, {"direction": "ORDER_DIRECTION_SELL"},
    {"accountId": "fixture", "brokerAccountId": "other"},
])
def test_InconsistentFillCannotTriggerProtection(trader, monkeypatch, change):
    """Reject ambiguous fills before the first protective write."""

    sent = Record(monkeypatch, (200, {**_FILL, **change}), (200, {"stopOrderId": "unexpected"}))

    with pytest.raises(broker.UnresolvedOrder):
        trader.Trade("Buy", lots=1, tp=1, request_id=_KEY)

    assert [method for method, _ in sent] == ["PostOrder"]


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
    sent = Record(monkeypatch, (200, _FILL), reply, (200, {"stopOrderId": "unexpected"}))
    result = trader.Trade(operation, tp=1, sl=.5, request_id=_KEY)
    assert result == _FILL, "The original market fill was lost"
    assert trader._order_submission_failed, "Missing protection was lost"
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"]
    assert sent[1][1]["stopOrderType"] == "STOP_ORDER_TYPE_TAKE_PROFIT", "The first stop changed"


@pytest.mark.parametrize("strict", [False, True])
@pytest.mark.parametrize("confirmed", [False, True])
def test_PartialFillChecksEachStopIndependently(trader, monkeypatch, strict, confirmed):
    """An incomplete entry still permits a second stop when the first one was confirmed."""

    trader._strict_order_receipts = strict
    entry = {**_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"}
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
    entry = _FILL if lots == 1 else {**_FILL, "executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"}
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

    sent = Record(monkeypatch, (200, _FILL), (status, {"code": 3, "message": "declined"}))

    with pytest.raises(TransportError):
        trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY)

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

    sent = Record(monkeypatch, (200, _FILL), (status, payload), (200, {"stopOrderId": "unexpected"}))

    with pytest.raises(TransportError) as failure:
        trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY)

    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "Another stop followed a malformed reply"
    assert "synthetic-private" not in str(failure.value) + caplog.text, "The raw error body leaked"
    assert failure.value.__context__ is None, "A decoder error exposed the original response"


@pytest.mark.parametrize("change", [
    {"executionReportStatus": "UNKNOWN"}, {"executionReportStatus": "EXECUTION_REPORT_STATUS_FILL"},
    {"lotsExecuted": "1"}, {"lotsRequested": "2"},
])
def test_ContradictoryStopDoesNotConfirmProtection(trader, monkeypatch, change):
    """A stop ID cannot prove protection when the receipt contradicts the request or reports a fill."""

    sent = Record(monkeypatch, (200, _FILL), (200, {"stopOrderId": "stop", **change}))

    with pytest.raises(broker.UnresolvedOrder):
        trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY)

    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"], "An uncertain stop triggered a write"


@pytest.mark.parametrize("change", [
    {"orderId": " padded "}, {"lotsExecuted": False}, {"lotsExecuted": "0"}, {"lotsExecuted": "2"},
    {"lotsRequested": "3"}, {"lotsRequested": None}, {"lotsExecuted": str(2**63), "lotsRequested": str(2**63)},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_NEW"},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_PARTIALLYFILL"},
])
def test_InconsistentRecoveryDoesNotConfirmFill(trader, monkeypatch, change):
    """A matching order key is insufficient when the broker state has inconsistent lot counts."""

    sent = Record(monkeypatch, (200, {**_FILL, "lotsRequested": "1", **change}))

    with pytest.raises(broker.UnresolvedOrder):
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
    sent = Record(monkeypatch, (200, _FILL), (200, stop), (200, {"stopOrderId": "unexpected"}))

    with pytest.raises(broker.UnresolvedOrder):
        trader.Trade("Buy", tp=1, sl=.5, request_id=_KEY)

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
