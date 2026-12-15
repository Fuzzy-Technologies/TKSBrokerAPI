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


@pytest.mark.parametrize("error", [
    {"error": "declined"}, {"executionReportStatus": "EXECUTION_REPORT_STATUS_REJECTED"},
    {"executionReportStatus": "EXECUTION_REPORT_STATUS_CANCELLED"},
])
def test_StopIdentifierCannotOverrideRejection(trader, monkeypatch, error):
    """Report a rejected stop even when its reply contains a stop identifier."""

    sent = Record(monkeypatch, (200, _FILL), (200, {"stopOrderId": "stop", **error}))
    trader.Trade("Buy", tp=1, request_id=_KEY)
    assert trader._order_submission_failed
    assert [method for method, _ in sent] == ["PostOrder", "PostStopOrder"]


@pytest.mark.parametrize("issue", [{"error": "declined"}, {"time": "not-a-date"}, {"time": True}])
def test_AmbiguousCancellation(trader, monkeypatch, issue):
    """Malformed cancellation markers cannot authorize a success report."""

    sent = Record(monkeypatch, (200, {"time": _TIME, **issue}))
    trader.CloseOrders(["id"], ["id"], [])
    assert trader._order_submission_failed and len(sent) == 1
