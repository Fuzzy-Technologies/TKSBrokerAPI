"""Offline tests for the HTTP transport contract and server rate-limit headers."""

from datetime import UTC, datetime
from io import BytesIO
from unittest.mock import Mock

import pytest
import requests
from urllib3.response import HTTPResponse

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi.TKSBrokerAPI import TinkoffBrokerServer
from tksbrokerapi.transport_errors import (
    ParseRateLimitHeaders,
    RateLimitHeaders,
    TransportError,
    TransportErrorKind,
)

_ORDER_BOOK_PATH = "/tinkoff.public.invest.api.contract.v1.MarketDataService/GetOrderBook"


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Create a client whose initial instruments come from the offline cache fixture."""

    monkeypatch.chdir(tmp_path)
    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache)
    broker = TinkoffBrokerServer(token="test", accountId="test", defaultCache=str(cache), sandbox=True)
    broker.retry = 0
    broker.pause = 0

    return broker


def _Response(status_code, body=b"{}", headers=None):
    """Build a real Requests response so 4xx and 5xx responses are falsey."""

    response = requests.Response()
    response.status_code = status_code
    response._content = body
    response.headers.update(headers or {})

    return response


@pytest.mark.parametrize(("status_code", "kind"), [
    (302, TransportErrorKind.UNEXPECTED_STATUS),  # A redirect is not a broker result.
    (400, TransportErrorKind.CLIENT),
    (401, TransportErrorKind.AUTHENTICATION),
    (403, TransportErrorKind.AUTHORIZATION),
    (404, TransportErrorKind.NOT_FOUND),
    (429, TransportErrorKind.RATE_LIMIT),
    (500, TransportErrorKind.SERVER),
    (503, TransportErrorKind.SERVER),
])
def test_StrictHTTPFailure(client, monkeypatch, status_code, kind):
    """Classify HTTP failures by status without reading an error envelope."""

    response = _Response(status_code, b'{"message":"private response"}', {"Retry-After": "9"})
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(TransportError) as failure:
        client.SendAPIRequest(client.server + _ORDER_BOOK_PATH, strict=True)

    error = failure.value
    assert error.kind is kind, "HTTP error kind did not match the received status."
    assert error.status_code == status_code, "The received HTTP status was lost."
    assert error.operation == "GetOrderBook", "The diagnostic lost the RPC name."
    assert error.rate_limit.retry_after == 9, "The validated retry hint was lost."
    assert "private response" not in str(error), "The diagnostic disclosed the raw response payload."
    assert send.call_count == 1, "A request was retried with zero configured retries."


@pytest.mark.parametrize(("status_code", "body", "expected"), [
    (200, b"{}", {}),
    (200, b'{"code":401,"message":"valid response fields"}', {"code": 401, "message": "valid response fields"}),
    (200, b"", None),
    (204, b"", None),  # An absent body cannot prove an empty broker JSON object.
    (200, b"<html>", None),
    (200, b"[]", None),
    (200, b"null", None),
    (200, b'{"value":NaN}', None),
    (200, b'{"value":1e9999}', None),
    (200, b'{"value":"\xff"}', None),
    (200, b'{"positions":[{"quantity":1}],"positions":[]}', None),
    (200, br'{"securities":[{"blocked":10,"bl\u006fcked":0}]}', None),
])
def test_StrictSuccessPayload(client, monkeypatch, status_code, body, expected):
    """Require a JSON object and accept an explicit empty object."""

    monkeypatch.setattr(requests.Session, "send", Mock(return_value=_Response(status_code, body)))
    url = client.server + _ORDER_BOOK_PATH

    if expected is not None:
        assert client.SendAPIRequest(url, strict=True) == expected, "The valid JSON result changed."

    else:
        with pytest.raises(TransportError) as failure:
            client.SendAPIRequest(url, strict=True)

        assert failure.value.kind is TransportErrorKind.INVALID_PAYLOAD, "A malformed payload appeared successful."
        assert failure.value.status_code == status_code, "The payload error lost its HTTP status."


@pytest.mark.parametrize("rpc_path", [
    _ORDER_BOOK_PATH,
    "/tinkoff.public.invest.api.contract.v1.MarketDataService/GetTradingStatus",
    "/tinkoff.public.invest.api.contract.v1.InstrumentsService/GetBondCoupons",
])
@pytest.mark.parametrize(("status", "headers", "complete"), [
    (200, {}, True),
    (200, {"Content-Range": "bytes 0-19/120"}, False),
    (206, {}, False),
])
def test_StrictMarketReadRequiresCompleteHttpResponse(client, monkeypatch, rpc_path, status, headers, complete):
    """Strict market reads reject incomplete HTTP metadata independently of the JSON body."""

    response = _Response(status, b'{"figi":"fixture"}', headers)
    monkeypatch.setattr(requests.Session, "send", Mock(return_value=response))
    url = client.server + rpc_path

    if complete:
        assert client.SendAPIRequest(url, reqType="POST", strict=True) == {"figi": "fixture"}

    else:
        with pytest.raises(TransportError) as failure:
            client.SendAPIRequest(url, reqType="POST", strict=True)

        assert failure.value.kind is TransportErrorKind.INVALID_PAYLOAD
        assert failure.value.status_code == status


@pytest.mark.parametrize("with_response", [False, True])
def test_StrictRequestException(client, monkeypatch, with_response):
    """Preserve an attached HTTP response even when Requests considers it falsey."""

    response = _Response(404) if with_response else None
    error = requests.RequestException("private request details", response=response)
    monkeypatch.setattr(requests.Session, "send", Mock(side_effect=error))

    with pytest.raises(TransportError) as failure:
        client.SendAPIRequest(client.server + _ORDER_BOOK_PATH, strict=True)

    expected = TransportErrorKind.NOT_FOUND if with_response else TransportErrorKind.NETWORK
    assert failure.value.kind is expected, "An attached response was treated as a no-response failure."
    assert failure.value.status_code == (404 if with_response else None), "The diagnostic lost the HTTP status."
    assert "private request details" not in str(failure.value), "The diagnostic disclosed raw request details."


@pytest.mark.parametrize(("status", "kind"), [
    (200, TransportErrorKind.INVALID_PAYLOAD),
    (307, TransportErrorKind.UNEXPECTED_STATUS),
    (401, TransportErrorKind.AUTHENTICATION),
    (403, TransportErrorKind.AUTHORIZATION),
    (404, TransportErrorKind.NOT_FOUND),
    (429, TransportErrorKind.RATE_LIMIT),
    (503, TransportErrorKind.SERVER),
])
def test_IncompletePositionReadRetainsStatus(client, monkeypatch, status, kind):
    """An interrupted body must not discard a received rejection or its cooldown."""

    client.retry = 1
    raw = HTTPResponse(
        body=BytesIO(b"{}"), status=status, preload_content=False,
        headers={"Content-Length": "4", "Retry-After": "120", "Location": "https://example.invalid/other"},
    )
    responses = []

    def Send(adapter, request, **kwargs):
        """Return a complete second response to expose any blind retry."""

        response = _Response(200) if responses else adapter.build_response(request, raw)
        response.close = Mock(wraps=response.close)
        responses.append(response)

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)

    with pytest.raises(TransportError) as failure:
        client.RequestPositions()

    error = failure.value
    assert (error.kind, error.status_code) == (kind, status), "An incomplete transfer lost the HTTP failure category"
    assert error.rate_limit.retry_after == 120, "An interrupted transfer discarded the provider delay"
    assert error.__context__ is None, "A raw body exception escaped into the public diagnostic"

    if status == 429:
        with pytest.raises(TransportError) as blocked:
            client.RequestPositions()

        assert blocked.value.kind is TransportErrorKind.RATE_LIMIT, "A second read bypassed the cooldown"

    assert len(responses) == 1, "An interrupted HTTP response triggered a retry as if no headers arrived"
    responses[0].close.assert_called_once_with()


@pytest.mark.parametrize("location", ["https://[broken.invalid", "/fran\xe7ais"])
def test_RedirectNeverPreparesAnotherOrder(client, monkeypatch, location):
    """Reject the original redirect without interpreting the target or replaying a write."""

    response = _Response(307, headers={"Location": location})
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    url = f"{client.server}/tinkoff.public.invest.api.contract.v1.OrdersService/PostOrder"

    with pytest.raises(TransportError) as failure:
        client.SendAPIRequest(url, reqType="POST", _internalBody={"orderId": "synthetic"})

    assert failure.value.status_code == 307, "The original redirect status was lost"
    assert response.next is None, "An unused redirect target was prepared"
    send.assert_called_once()


@pytest.mark.parametrize("status", [200, 503])
def test_IncompleteWriteCannotConfirmOrReplay(client, monkeypatch, status):
    """Keep the legacy unknown outcome even when the received prefix resembles an order."""

    client.retry = 2
    body = b'{"orderId":"synthetic"}'
    raw = HTTPResponse(
        body=BytesIO(body), status=status, preload_content=False, headers={"Content-Length": str(len(body) + 1)},
    )
    raw.stream = Mock(wraps=raw.stream)
    response = requests.Response()
    response.status_code = status
    response.raw = raw
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)
    url = f"{client.server}/tinkoff.public.invest.api.contract.v1.OrdersService/PostOrder"

    result = client.SendAPIRequest(url, reqType="POST", _internalBody={"orderId": "synthetic"})

    assert result == {}, "A partial acknowledgement looked like a confirmed order"
    send.assert_called_once()
    raw.stream.assert_called_once()


@pytest.mark.parametrize("network_last", [False, True])
def test_StrictReportsFinalAttempt(client, monkeypatch, network_last):
    """Retain the final failure category across a change in failure mode."""

    client.retry = 1
    attempts = [_Response(503), requests.ConnectionError("offline")]

    if not network_last:
        attempts.reverse()

    send = Mock(side_effect=attempts)
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(TransportError) as failure:
        client.SendAPIRequest(client.server + _ORDER_BOOK_PATH, strict=True)

    expected = TransportErrorKind.NETWORK if network_last else TransportErrorKind.SERVER
    assert failure.value.kind is expected, "The error from the first attempt masked the final failure."
    assert send.call_count == 2, "The request did not use both configured attempts."


@pytest.mark.parametrize(("headers", "expected"), [
    ({}, RateLimitHeaders()),  # The local limiter supplies the fallback policy.
    ({"X-RateLimit-Remaining": " 0 ", "x-ratelimit-RESET": "12", "rEtRy-AfTeR": "0"}, RateLimitHeaders(0, 12, 0)),
    ({"x-ratelimit-remaining": "-1", "x-ratelimit-reset": "1.5", "retry-after": "now"}, RateLimitHeaders()),
    ({"x-ratelimit-remaining": "٣", "x-ratelimit-reset": "NaN", "retry-after": "9" * 5000}, RateLimitHeaders(excessive_delay=True)),
    ({"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT"}, RateLimitHeaders(retry_after=15)),
    ({"retry-after": "Wed, 21 Oct 2015 07:27:00 GMT"}, RateLimitHeaders(retry_after=0)),
    ({"retry-after": "Wed Oct 21 07:28:00 2015"}, RateLimitHeaders(retry_after=15)),
    ({"retry-after": "Wed, 21 Oct 2015 07:28:00 GMT, 60"}, RateLimitHeaders()),
])
def test_ParseRateLimitHeaders(headers, expected):
    """Validate metadata independently across casing, dates, missing values, and malformed values."""

    now = datetime(2015, 10, 21, 7, 27, 45, tzinfo=UTC)

    assert ParseRateLimitHeaders(headers, now=now) == expected, "Invalid values reached the limiter or valid values were ignored."


@pytest.mark.parametrize(("reset", "wait"), [
    ("2", 2),
    ("malformed", None),
    ("-3", None),
    ("999999999", None),  # A proxy can supply an epoch timestamp in the broker's delta field.
])
def test_LegacyRateLimitWaitIsBounded(client, monkeypatch, reset, wait):
    """Malformed or implausible remote metadata cannot crash or stall a successful legacy request."""

    response = _Response(200, headers={"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": reset})
    monkeypatch.setattr(requests.Session, "send", Mock(return_value=response))
    wait_for_limit = Mock()
    monkeypatch.setattr(client.rateLimiter, "HandleServerRateLimit", wait_for_limit)

    assert client.SendAPIRequest(client.server + _ORDER_BOOK_PATH) == {}, "A rate-limit hint spoiled a successful payload."

    if wait is None:
        wait_for_limit.assert_not_called()

    else:
        wait_for_limit.assert_called_once_with("GetOrderBook", wait)


@pytest.mark.parametrize("method", [
    "RequestPortfolio", "RequestPositions", "RequestPendingOrders", "RequestStopOrders",
])
def test_ReservationReadsAreAlwaysStrict(client, monkeypatch, method):
    """A failed reservation query must never be treated as an empty portfolio or order list."""

    response = _Response(403, b"{}")
    monkeypatch.setattr(requests.Session, "send", Mock(return_value=response))

    with pytest.raises(TransportError) as failure:
        getattr(client, method)()

    assert failure.value.kind is TransportErrorKind.AUTHORIZATION, "The client lost the authorization failure."


def test_MissingOrderStateIsNotConfirmation(client, monkeypatch):
    """Unknown order state must remain unknown even if the HTTP error body looks like a fill."""

    response = _Response(404, b'{"executionReportStatus":"EXECUTION_REPORT_STATUS_FILL"}')
    monkeypatch.setattr(requests.Session, "send", Mock(return_value=response))
    url = client.server + "/tinkoff.public.invest.api.contract.v1.OrdersService/GetOrderState"

    with pytest.raises(TransportError) as failure:
        client.SendAPIRequest(url, reqType="post")

    assert failure.value.kind is TransportErrorKind.NOT_FOUND, "A lookup miss was decoded as confirmation."


def test_InterruptedSuccessIsNotAValidResponse(client, monkeypatch):
    """An incomplete transfer can carry a 200 status and a syntactically valid partial object."""

    error = requests.RequestException("private details", response=_Response(200))
    monkeypatch.setattr(requests.Session, "send", Mock(side_effect=error))

    with pytest.raises(TransportError) as failure:
        client.RequestPositions()

    assert failure.value.kind is TransportErrorKind.INVALID_PAYLOAD, "A failed transfer looked complete."
    assert failure.value.status_code == 200, "The partial response status was lost."
    assert failure.value.__context__ is None, "A raw transport exception was chained to the public diagnostic."


def test_StrictExclusionSkipsTransport(client, monkeypatch):
    """An exclusion is neither a failed connection nor a confirmed empty response."""

    client.exclude = ["GetPositions"]
    send = Mock()
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(TransportError) as failure:
        client.RequestPositions()

    assert failure.value.kind is TransportErrorKind.EXCLUDED, "A configured exclusion looked like a broker response."
    send.assert_not_called()


@pytest.mark.parametrize("strict", [False, True])
def test_DiagnosticsDoNotExposeTransportData(client, monkeypatch, strict):
    """Avoid raw request paths, credentials, payloads and server metadata in both modes."""

    logger = Mock()
    client.moreDebug = True
    client.headers["Authorization"] = "Bearer private-token"
    response = _Response(503, b'{"message":"private-body"}', {"Set-Cookie": "private-cookie"})
    response.reason = "private-reason"
    monkeypatch.setattr(requests.Session, "send", Mock(return_value=response))
    monkeypatch.setattr("tksbrokerapi.TKSBrokerAPI.uLogger", logger)
    url = "https://example.invalid/private-path?key=private-query"
    client.body = {"accountId": "private-account"}

    if strict:
        with pytest.raises(TransportError) as failure:
            client.SendAPIRequest(url, reqType="POST", strict=True)

        assert failure.value.operation is None, "The diagnostic exposed a custom URL path."
        assert "private-" not in str(failure.value), "The public exception exposed sensitive transport data."

    else:
        result = client.SendAPIRequest(url, reqType="POST")
        assert result == {"message": "private-body"}, "Legacy callers lost the broker's failure payload."

    assert logger.debug.called, "The test did not exercise debug diagnostics."
    assert "private-" not in str(logger.mock_calls), "Debug logs exposed sensitive request or response data."


def test_StrictCustomEndpointRejectsRedirect(client, monkeypatch):
    """A received redirect is a failure even if its body is an empty JSON object."""

    response = _Response(307, headers={"Location": "https://example.invalid/other"})
    send = Mock(return_value=response)
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(TransportError) as failure:
        client.SendAPIRequest("https://example.invalid/custom", reqType="POST", strict=True)

    assert failure.value.kind is TransportErrorKind.UNEXPECTED_STATUS, "A redirect was interpreted as a result."
    assert send.call_args.kwargs["allow_redirects"] is False, "Requests may hide the original HTTP failure."
