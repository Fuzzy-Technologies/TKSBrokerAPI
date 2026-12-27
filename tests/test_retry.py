"""Verify retry classification, timing and replay safety at the REST boundary."""

import json
from unittest.mock import Mock, patch

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.retry import ParseServerDelay

SERVICE_PREFIX = "tinkoff.public.invest.api.contract.v1."
REQUEST_ID = "025c5656-adec-47ba-9f4e-7b6a43d468d4"


@pytest.fixture
def client(tmp_path, monkeypatch):
    """Use a local catalog and synthetic credentials for every scenario."""

    monkeypatch.chdir(tmp_path)
    cache = tmp_path / "catalog.json"
    WriteCatalogueCache(cache)
    trader = broker.TinkoffBrokerServer(token="test-token", accountId="test-account", defaultCache=str(cache), sandbox=True)
    trader.retry = 2
    trader.pause = 1

    return trader


def Reply(status, headers=None, *, payload=None):
    """Return a real Requests response so HTTP errors retain their falsey behavior."""

    response = requests.Response()
    response.status_code = status
    response.headers.update(headers or {})

    if payload is None:
        payload = {"ok": True} if status == 200 else {"message": "simulated failure"}

    response._content = json.dumps(payload).encode()
    response._content_consumed = True

    return response


@pytest.mark.parametrize("error_type", [requests.ConnectionError, requests.ConnectTimeout, requests.ReadTimeout])
def test_TransientReadErrorRetries(client, monkeypatch, error_type):
    """Retry broker POST reads with the same body and a fresh rate-limit check."""

    send = Mock(side_effect=[error_type("simulated network error"), Reply(200)])
    wait = Mock()
    limit = Mock()
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker, "sleep", wait)
    monkeypatch.setattr(client.rateLimiter, "CheckRateLimit", limit)
    url = f"{client.server}/{SERVICE_PREFIX}UsersService/GetAccounts?format=json"
    result = client.SendAPIRequest(url, reqType="POST", _internalBody={"status": "ACCOUNT_STATUS_OPEN"})

    assert result == {"ok": True}, "The successful retry response was lost"
    assert send.call_count == 2, "A retryable transport error did not produce exactly one replay"
    requests_sent = [call.args[0] for call in send.call_args_list]
    assert requests_sent[0].body == requests_sent[1].body, "The read body changed between attempts"
    assert [call.args for call in limit.call_args_list] == [("GetAccounts",), ("GetAccounts",)], "A retry bypassed throttling"
    wait.assert_called_once_with(1)


@pytest.mark.parametrize("error_type", [requests.exceptions.InvalidURL, requests.exceptions.SSLError, ValueError])
def test_PermanentClientErrorDoesNotRetry(client, monkeypatch, error_type):
    """Invalid requests, TLS failures, and unexpected local exceptions end the exchange."""

    send = Mock(side_effect=error_type("simulated local failure"))
    monkeypatch.setattr(requests.Session, "send", send)

    assert client.RequestAccounts() == {}, "The legacy failure return value changed"
    assert send.call_count == 1, "A permanent client failure was replayed"


@pytest.mark.parametrize(("status", "headers", "delay"), [
    (408, {}, 1),
    (429, {"Retry-After": "7"}, 7),
    (429, {"Retry-After": "invalid", "x-ratelimit-remaining": "0", "x-ratelimit-reset": "3"}, 3),
    (429, {"x-ratelimit-remaining": "0", "x-ratelimit-reset": "-1"}, 1),
    (500, {}, 1),
    (502, {}, 1),
    (503, {"Retry-After": "4"}, 4),
    (504, {}, 1),
    (400, {}, None),
    (401, {}, None),
    (501, {}, None),
    (429, {"Retry-After": "61"}, None),
    (429, {"Retry-After": "9" * 512}, None),
    (503, {"Retry-After": "Thu, 01 Jan 2099 00:00:00 GMT"}, None),
])
def test_ReadStatusRetryDelay(client, monkeypatch, cooldown, status, headers, delay):
    """Replay transient statuses with bounded backoff and respect server delay instructions."""

    send = Mock(side_effect=[Reply(status, headers), Reply(200)])
    _, wait = cooldown
    monkeypatch.setattr(requests.Session, "send", send)
    result = client.RequestAccounts()

    if delay is None:
        assert send.call_count == 1, "A terminal status or excessive server delay permitted replay"
        assert result == {"message": "simulated failure"}, "The last HTTP error was lost"
        wait.assert_not_called()

    else:
        assert send.call_count == 2, "A transient status should permit exactly one successful replay"
        assert result == {"ok": True}, "The read retry did not return the successful response"
        wait.assert_called_once_with(delay)


@pytest.mark.parametrize("value", [None, 2, b"2", "", "Wed, 34 May 2099 25:61:01 GMT"])
def test_MalformedServerDelayIsIgnored(value):
    """Malformed headers must leave the policy free to use its normal backoff."""

    assert ParseServerDelay(value, allow_date=True) is None, "Malformed Retry-After was accepted"


@pytest.mark.parametrize(("retries", "pause", "delays"), [
    (0, 3, []),
    (-1, 3, []),
    (3, 5, [5, 10, 20]),
    (3, 40, [40, 60, 60]),
    (100, 100, [60] * 10),
])
def test_ReadRetryBudget(client, monkeypatch, retries, pause, delays):
    """Bound the number of attempts and both the initial and exponential delays."""

    send = Mock(return_value=Reply(503))
    wait = Mock()
    client.retry = retries
    client.pause = pause
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker, "sleep", wait)

    assert client.RequestAccounts() == {"message": "simulated failure"}, "Exhaustion discarded the last HTTP response"
    assert send.call_count == len(delays) + 1, "The attempt count escaped the configured retry budget"
    assert [call.args[0] for call in wait.call_args_list] == delays, "Backoff did not match the bounded schedule"


@pytest.mark.parametrize(("route", "failure"), [
    ("OrdersService/PostOrder", requests.ReadTimeout("uncertain order submission")),
    ("OrdersService/CancelOrder", requests.ConnectionError("uncertain cancellation")),
    ("StopOrdersService/PostStopOrder", 429),
    ("StopOrdersService/CancelStopOrder", 503),
    ("OrdersService/ReplaceOrder", 503),
    ("SandboxService/PostSandboxOrder", requests.ReadTimeout("uncertain sandbox submission")),
    ("SandboxService/SandboxPayIn", 503),
    ("CustomService/GetAccounts", 503),
    ("https://proxy.invalid/rest/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts", 503),
])
def test_WritesAndUnknownRoutesStaySingleAttempt(client, monkeypatch, route, failure):
    """A request body key and a caller-supplied rate-limit alias do not permit replay."""

    url = route if "://" in route else f"{client.server}/{SERVICE_PREFIX}{route}"
    failure = Reply(failure, {"Retry-After": "3"}) if isinstance(failure, int) else failure
    send = Mock(side_effect=[failure, Reply(200)])
    wait = Mock()
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker, "sleep", wait)

    client.SendAPIRequest(url, reqType="POST", methodName="GetAccounts", _internalBody={"orderId": "test-order-id"})

    assert (send.call_count, wait.call_count) == (1, 0), (
        "An ambiguous trading or unknown request was scheduled or sent again"
    )


def test_VerifiedSandboxReadRetries(client, monkeypatch):
    """Explicit read-only SandboxService calls receive the same policy as ordinary reads."""

    url = f"{client.server}/{SERVICE_PREFIX}SandboxService/GetSandboxAccounts"
    send = Mock(side_effect=[Reply(503), Reply(200)])
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker, "sleep", Mock())

    assert client.SendAPIRequest(url, reqType="POST") == {"ok": True}, "Sandbox account read was not retried"
    assert send.call_count == 2, "Sandbox account lookup did not recover after one retry"


@pytest.mark.parametrize("status", [307, 308])
@pytest.mark.parametrize("endpoint", [broker.TKS_PRODUCTION_REST_URL, broker.TKS_SANDBOX_REST_URL, "https://proxy.invalid/rest"])
def test_RedirectCannotReplayPost(client, status, endpoint):
    """Exercise Requests redirect handling below its Session layer without opening a socket."""

    url = f"{endpoint}/{SERVICE_PREFIX}OrdersService/PostOrder"

    def Redirect(adapter, request, **kwargs):
        """Attach the real prepared request so Requests can build the next request."""

        response = Reply(status, {"Location": "https://proxy.invalid/redirect-target"})
        response.request = request
        response.url = request.url

        return response

    with patch.object(requests.adapters.HTTPAdapter, "send", autospec=True, side_effect=Redirect) as send:
        with pytest.raises(RuntimeError, match=str(status)):
            client.SendAPIRequest(url, reqType="POST", _internalBody={"orderId": "test-order-id"})

        assert send.call_count == 1, "Requests followed a redirect and replayed the POST"
        assert send.call_args.args[0].max_retries.total == 0, "The Requests adapter is configured to replay requests"


@pytest.mark.parametrize("kind", ["market", "limit"])
def test_LostAcknowledgementAfterRestart(client, monkeypatch, tmp_path, kind):
    """Use only the persisted request key to find a delayed fill in a fresh client."""

    client.ticker = "DEMO"
    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "lot": 1, "currency": "rub"}
    monkeypatch.setattr(client, "SearchByTicker", lambda **kwargs: instrument)
    fill = {
        "orderId": "exchange-id",
        "orderRequestId": REQUEST_ID,
        "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL",
        "lotsExecuted": "1",
    }
    send = Mock(side_effect=[
        requests.ReadTimeout("order accepted but acknowledgement lost"),
        Reply(404, payload={"code": 5, "message": "not visible yet"}),
        Reply(200, payload=fill),
    ])
    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", send)

    if kind == "market":
        receipt = client.Trade("Buy", request_id=REQUEST_ID)

    else:
        receipt = client.Order("Buy", "Limit", 1, 100.0, request_id=REQUEST_ID)

    assert receipt == {}, "A lost reply must not invent an acknowledgement"
    assert send.call_count == 1, "The original order was replayed after its acknowledgement was lost"
    restarted = broker.TinkoffBrokerServer(
        token="new-test-token", accountId="test-account", defaultCache=str(tmp_path / "catalog.json"), sandbox=True,
    )

    with pytest.raises(broker.UnresolvedOrder, match="unresolved"):
        restarted.ReconcileOrder(REQUEST_ID)

    assert send.call_count == 2, "A temporary miss must not send a replacement order"
    assert restarted.ReconcileOrder(REQUEST_ID) == fill, "The recovered state lost the exchange ID or fill"
    sent = [call.args[0] for call in send.call_args_list]
    service = f"{client.server}/{SERVICE_PREFIX}OrdersService/"
    assert [request.url for request in sent] == [
        service + "PostOrder", service + "GetOrderState", service + "GetOrderState",
    ], "Recovery must submit once and then perform only account-scoped reads"
    assert json.loads(sent[0].body)["orderId"] == REQUEST_ID, "The persisted key was replaced before submission"

    for request in sent[1:]:
        assert json.loads(request.body) == {
            "accountId": "test-account", "orderId": REQUEST_ID, "orderIdType": "ORDER_ID_TYPE_REQUEST",
        }, "The request key was confused with an exchange ID during recovery"


@pytest.mark.parametrize(("http_status", "change"), [
    (404, {}),
    (503, {}),
    (200, {"code": 5}),
    (200, {"orderRequestId": "wrong-key"}),
    (200, {"accountId": "different-account"}),
    (200, {"orderId": ""}),
    (200, {"executionReportStatus": "EXECUTION_REPORT_STATUS_UNSPECIFIED"}),
    (200, {"executionReportStatus": "UNKNOWN_STATUS"}),
    (200, {"executionReportStatus": []}),
])
def test_InconclusiveRecoveryNeverSubmits(client, monkeypatch, http_status, change):
    """Reject ambiguous states even if some fields happen to resemble a fill."""

    client.retry = 0
    state = {"orderId": "exchange-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", **change}
    send = Mock(return_value=Reply(http_status, payload=state))
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(broker.UnresolvedOrder, match="unresolved"):
        client.ReconcileOrder(REQUEST_ID)

    assert send.call_count == 1, "Recovery exceeded the configured read budget"
    assert send.call_args.args[0].url.endswith("/GetOrderState"), "Recovery attempted a write"


@pytest.mark.parametrize("request_id", ["", "invalid", "0" * 32, 4])
def test_InvalidRequestKeyRejectedBeforeSending(client, monkeypatch, request_id):
    """A malformed caller-provided key must never be replaced with a new one."""

    send = Mock()
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(ValueError):
        client.Trade("Buy", request_id=request_id)

    with pytest.raises(ValueError):
        client.Order("Buy", "Limit", 1, 100.0, request_id=request_id)

    with pytest.raises(ValueError):
        client.ReconcileOrder(request_id)

    send.assert_not_called()


def test_RequireAccountAndSupportedOrderKind(client, monkeypatch):
    """A missing account or unsupported stop recovery fails before any I/O."""

    send = Mock()
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(ValueError, match="market and limit"):
        client.Order("Buy", "Stop", 1, 100.0, request_id=REQUEST_ID)

    client.accountId = None

    with pytest.raises(ValueError, match="Account ID"):
        client.ReconcileOrder(REQUEST_ID)

    send.assert_not_called()


def test_AttachedResponseBlocksBlindNetworkRetry(client, monkeypatch):
    """Network exceptions can carry a terminal HTTP rejection."""

    error = requests.ConnectionError("interrupted error response", response=Reply(403))
    send = Mock(side_effect=[error, Reply(200)])
    monkeypatch.setattr(requests.Session, "send", send)
    client.RequestAccounts()

    assert send.call_count == 1, "An attached HTTP failure was treated as a bare connection error"


def test_FailedWriteCannotConfirmOrProtectAFalseFill(client, monkeypatch):
    """An error body resembling an order must not trigger protective submissions."""

    client.ticker = "DEMO"
    instrument = {"ticker": "DEMO", "figi": "SYNTHETIC", "lot": 1, "currency": "rub"}
    monkeypatch.setattr(client, "SearchByTicker", lambda **kwargs: instrument)
    state = {"orderId": "exchange-id", "executionReportStatus": "EXECUTION_REPORT_STATUS_FILL", "lotsExecuted": "1"}
    send = Mock(return_value=Reply(503, payload=state))
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(RuntimeError, match="503"):
        client.Trade("Buy", tp=105.0, request_id=REQUEST_ID)

    assert send.call_count == 1, "An HTTP error body masqueraded as a fill and triggered a second submission"


def test_RetryDiagnosticsExcludeCredentialsAndBody(client, monkeypatch, caplog):
    """Observe policy decisions without dumping the request, exception or response."""

    client.moreDebug = True
    send = Mock(side_effect=[requests.ReadTimeout("secret-reason"), Reply(200, payload={"result": "secret-result"})])
    monkeypatch.setattr(requests.Session, "send", send)
    monkeypatch.setattr(broker, "sleep", Mock())
    url = f"{client.server}/{SERVICE_PREFIX}UsersService/GetAccounts"
    client.SendAPIRequest(url, reqType="POST", _internalBody={"accountId": "secret-account"})

    assert "Retrying GetAccounts after ReadTimeout (1/2) in 1 s" in caplog.text, "No diagnostic for the retry decision"

    for value in ("test-token", "secret-reason", "secret-account", "secret-result"):
        assert value not in caplog.text, "The log contains sensitive broker data"


@pytest.fixture
def cooldown(monkeypatch):
    """Advance the transport clock only when the retry owner or a peer waits."""

    now = Mock(return_value=55.0)

    def Advance(delay):
        """Apply a synthetic monotonic wait."""

        now.return_value += delay

    wait = Mock(side_effect=Advance)
    monkeypatch.setattr(broker, "monotonic", now)
    monkeypatch.setattr(broker, "sleep", wait)

    return now, wait


@pytest.mark.parametrize("attached", [False, True])
@pytest.mark.parametrize("headers", [
    {"Retry-After": "7"},
    {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "7", "Retry-After": "3"},
    {"X-RateLimit-Remaining": "1", "X-RateLimit-Reset": "9", "Retry-After": "7"},
])
def test_TerminalCooldownIsScoped(client, cooldown, tmp_path, monkeypatch, attached, headers):
    """An exhausted 429 must delay this client's next RPC without clearing its quota."""

    other = broker.TinkoffBrokerServer(token="other", accountId="other", defaultCache=str(tmp_path / "catalog.json"), sandbox=True)
    client.retry = 0
    now, wait = cooldown
    calls = []
    url = f"{client.server}/{SERVICE_PREFIX}OperationsService/GetPositions"

    def Send(*args, **kwargs):
        """Record one error followed by unrelated and same-method requests."""

        calls.append(now())

        if len(calls) == 1:
            response = Reply(429, headers)

            if attached:
                raise requests.RequestException("interrupted", response=response)

            return response

        return Reply(200)

    monkeypatch.setattr(requests.Session, "send", Send)

    with pytest.raises(broker.TransportError) as failure:
        client.SendAPIRequest(url, "POST")

    assert failure.value.kind is broker.TransportErrorKind.RATE_LIMIT
    wait.assert_not_called()
    client.SendAPIRequest(url.replace("GetPositions", "GetPortfolio"), "POST")
    other.SendAPIRequest(url, "POST")
    client.SendAPIRequest(url, "POST")

    assert calls == [55, 55, 55, 62], "A different scope slept or the subsequent reader sent early"
    assert client.rateLimiter.counters["GetPositions"] == 2, "A 429 reset the local request quota"
    wait.assert_called_once_with(7)


@pytest.mark.parametrize("headers", [
    {"Retry-After": "7"}, {"X-RateLimit-Remaining": "0", "X-RateLimit-Reset": "7"},
])
def test_PeerObservesRetryDeadline(client, cooldown, monkeypatch, headers):
    """A second thread receives the same absolute deadline before the first retry."""

    from concurrent.futures import ThreadPoolExecutor
    from threading import Event

    client.retry = 1
    now, wait = cooldown
    blocked, release = Event(), Event()
    calls = []
    url = f"{client.server}/{SERVICE_PREFIX}OperationsService/GetPositions"

    def Send(*args, **kwargs):
        """Reject exactly the first prepared request."""

        calls.append(now())

        return Reply(429, headers) if len(calls) == 1 else Reply(200)

    def Sleep(delay):
        """Hold the retry owner while its peer advances to the same deadline."""

        target = now() + delay

        if not blocked.is_set():
            blocked.set()
            assert release.wait(2), "The second call could not proceed while the first caller slept"

        now.return_value = max(now(), target)

    wait.side_effect = Sleep
    monkeypatch.setattr(requests.Session, "send", Send)

    with ThreadPoolExecutor(max_workers=1) as pool:
        first = pool.submit(client.SendAPIRequest, url, "POST")
        assert blocked.wait(2), "The reader did not enter retry backoff"

        try:
            client.SendAPIRequest(url, "POST")

        finally:
            release.set()

        assert first.result(timeout=2) == {"ok": True}

    assert calls == [55, 62, 62], "The peer sent too early or the retry owner waited twice"
    assert wait.call_count == 2, "Each caller should sleep only once"


@pytest.mark.parametrize("delay", ["61", "9" * 512])
def test_ExcessiveCooldownRejectsWithoutSleeping(client, cooldown, tmp_path, monkeypatch, delay):
    """An excessive server delay prevents an early request without exceeding the wait budget."""

    _, wait = cooldown
    send = Mock(return_value=Reply(429, {"Retry-After": delay}))
    monkeypatch.setattr(requests.Session, "send", send)
    url = f"{client.server}/{SERVICE_PREFIX}OperationsService/GetPositions"

    for _ in range(2):
        with pytest.raises(broker.TransportError) as failure:
            client.SendAPIRequest(url, "POST")

        assert failure.value.kind is broker.TransportErrorKind.RATE_LIMIT
        assert failure.value.status_code == 429 and failure.value.operation == "GetPositions"

    assert failure.value.rate_limit.excessive_delay is (len(delay) > 20), "An oversized hint was retained as a delay"
    assert send.call_count == client.rateLimiter.counters["GetPositions"] == 1, "The budget admitted an early request"
    send.return_value = Reply(200)
    restarted = broker.TinkoffBrokerServer(token="test", accountId="test", defaultCache=str(tmp_path / "catalog.json"), sandbox=True)
    assert restarted.SendAPIRequest(url, "POST") == {"ok": True}, "A new client inherited a previous cooldown"
    assert client.SendAPIRequest(url.replace("GetPositions", "GetPortfolio"), "POST") == {"ok": True}
    wait.assert_not_called()


def test_ConcurrentShorterHintCannotShortenCooldown(client, cooldown, monkeypatch):
    """Two in-flight terminal responses must preserve the longest validated deadline."""

    client.retry = 0
    _, wait = cooldown
    url = f"{client.server}/{SERVICE_PREFIX}OperationsService/GetPositions"
    calls = []

    def Send(*args, **kwargs):
        """Return the longer delay while the first request is still in flight."""

        calls.append(url)

        if len(calls) == 1:
            with pytest.raises(broker.TransportError):
                client.SendAPIRequest(url, "POST")

            return Reply(429, {"Retry-After": "3"})

        if len(calls) == 2:
            return Reply(429, {"Retry-After": "7"})

        return Reply(200)

    monkeypatch.setattr(requests.Session, "send", Send)

    with pytest.raises(broker.TransportError):
        client.SendAPIRequest(url, "POST")

    client.SendAPIRequest(url, "POST")
    wait.assert_called_once_with(7)


def test_FrozenCooldownClockNeverRepeatsSleepOrWrite(client, cooldown, monkeypatch):
    """Reject an early wakeup without spinning or sending a second request."""

    _, wait = cooldown
    wait.side_effect = None
    send = Mock(return_value=Reply(429, {"Retry-After": "7"}))
    monkeypatch.setattr(requests.Session, "send", send)

    with pytest.raises(broker.TransportError) as failure:
        client.SendAPIRequest(f"{client.server}/{SERVICE_PREFIX}OperationsService/GetPositions", "POST")

    assert failure.value.kind is broker.TransportErrorKind.RATE_LIMIT
    assert send.call_count == 1, "An unchanged clock authorized a new attempt"
    wait.assert_called_once_with(7)


@pytest.mark.parametrize("suffix", ["?format=json", "/?format=json", "/#fragment"])
def test_DefaultQuotaDoesNotMergeKnownSandboxRPCs(client, cooldown, monkeypatch, suffix):
    """Two verified sandbox reads may share a local quota without sharing HTTP 429 hints."""

    client.retry = 0
    _, wait = cooldown
    send = Mock(side_effect=[Reply(429, {"Retry-After": "7"}), Reply(200), Reply(200)])
    monkeypatch.setattr(requests.Session, "send", send)
    base = f"{client.server}/{SERVICE_PREFIX}SandboxService/"

    with pytest.raises(broker.TransportError):
        client.SendAPIRequest(base + "GetSandboxPositions", "POST", strict=True)

    client.SendAPIRequest(base + "GetSandboxAccounts", "POST")
    wait.assert_not_called()
    client.SendAPIRequest(base + "GetSandboxPositions" + suffix, "GET", methodName="GetInfo")
    wait.assert_called_once_with(7)
