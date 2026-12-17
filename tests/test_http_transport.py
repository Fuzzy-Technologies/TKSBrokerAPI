"""Exercise the actual Requests preparation and redirect handling without a socket."""

from decimal import Decimal
from types import MappingProxyType
from unittest.mock import Mock

import pytest
import requests
from urllib3.exceptions import DecodeError, ProtocolError, ReadTimeoutError

from tksbrokerapi.http_transport import HTTPTransport
from tksbrokerapi.TKSEnums import TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL
from tksbrokerapi.transport_errors import RateLimitHeaders, TransportError, TransportErrorKind

_ENDPOINT = "https://broker.invalid/rest"
_ROUTE = "/tinkoff.public.invest.api.contract.v1.OperationsService/GetPortfolio"


class RecordingAdapter(requests.adapters.HTTPAdapter):
    """Provide deterministic HTTP responses below the Session redirect handler."""

    def __init__(self, status=200, *, location=_ENDPOINT + "/other"):
        """Keep all sent requests and count resource releases."""

        super().__init__()
        self.status = status
        self.location = location
        self.sent = []
        self.closed = 0

    def send(self, request, **kwargs):
        """Record a prepared HTTP message and supply a synthetic reply."""

        self.sent.append((request, kwargs))
        response = requests.Response()
        response.request = request
        response.url = request.url
        response.status_code = self.status
        response._content = b'{"positions":[]}'
        response._content_consumed = True

        if 300 <= self.status < 400:
            response.headers["Location"] = self.location

        return response

    def close(self):
        """Count calls from the owning session."""

        self.closed += 1
        super().close()


def _Session(adapter):
    """Keep normal Requests preparation but replace all HTTPS I/O."""

    session = requests.Session()
    session.mount("https://", adapter)

    return session


def test_PreparedMessagesAndLifecycle():
    """Reuse the connector's session and preserve canonical bytes and credentials."""

    adapter = RecordingAdapter()
    session = _Session(adapter)
    observed = []
    session.hooks["response"].append(lambda response, **kwargs: observed.append(response.status_code))
    factory = Mock(return_value=session)
    headers = {"Authorization": "Bearer synthetic"}
    transport = HTTPTransport(_ENDPOINT + "/", decode=requests.Response.json, headers=headers, session_factory=factory)
    headers["Authorization"] = "Bearer replacement"
    body = MappingProxyType({"z": [True, None, {"b": 1, "a": "café"}], "a": "007"})
    route = _ENDPOINT + _ROUTE

    with transport:
        assert transport.Post(route, body) == {"positions": []}, "The connector lost the decoded result."
        transport.Request(" post ", route, {"a": "007", "z": body["z"]})
        transport.Request("gEt", route + "?page=2")

    factory.assert_called_once_with()
    assert not session.trust_env, "An ambient .netrc or proxy can override the configured session."
    first, second, third = [message for message, _ in adapter.sent]
    assert first.body == second.body == '{"a":"007","z":[true,null,{"a":"café","b":1}]}'.encode(), (
        "Wire JSON changed with mapping order, text encoding or Python literal formatting."
    )
    assert first.headers["Content-Type"] == "application/json", "The request lost its JSON media type."
    assert first.headers["Authorization"] == "Bearer synthetic", "The session followed an external header mutation."
    assert (third.method, third.body, third.url) == ("GET", None, route + "?page=2"), "The GET inherited POST data."
    assert "Content-Type" not in third.headers, "The GET inherited the POST media type."

    for _, options in adapter.sent:
        assert options["timeout"] == 15 and options["verify"] is True, "The default timeout or TLS policy changed."
        assert not options["proxies"], "An ambient proxy reached the request."

    transport.Close()
    assert adapter.closed == 1, "The owned session was closed more than once."
    assert observed == [200, 200, 200], "An existing response hook was lost or registered more than once"

    with pytest.raises(RuntimeError, match="closed"):
        transport.Post(route, {})

    assert len(adapter.sent) == 3, "A closed session was reused."


def test_ExplicitConnectionSettings():
    """Apply the scoped CA, proxy and timeout without modifying global settings."""

    adapter = RecordingAdapter()
    proxies = {"https": "https://proxy.invalid:8443"}
    endpoint = "https://broker.invalid:9443/service"

    with HTTPTransport(
        endpoint, decode=requests.Response.json, session_factory=lambda: _Session(adapter),
        timeout=2.5, ca_bundle="/ca/custom.pem", proxies=proxies,
    ) as transport:
        proxies.clear()
        transport.Post(endpoint + _ROUTE, {})

    _, options = adapter.sent[0]
    assert options["verify"] == "/ca/custom.pem" and options["timeout"] == 2.5, "Custom TLS or timeout was ignored."
    assert options["proxies"]["https"] == "https://proxy.invalid:8443", "The transport lost its configured proxy."


@pytest.mark.parametrize("endpoint", [TKS_PRODUCTION_REST_URL, TKS_SANDBOX_REST_URL, _ENDPOINT])
@pytest.mark.parametrize("status", [301, 302, 303, 307, 308])
def test_RedirectStopsAfterOneSend(endpoint, status):
    """A redirect cannot replay a write even if the decoder accepts its body."""

    adapter = RecordingAdapter(status)
    route = endpoint + "/tinkoff.public.invest.api.contract.v1.OrdersService/PostOrder"
    decoder = Mock(return_value={})

    with (
        pytest.raises(RuntimeError, match=f"HTTP {status}"),
        HTTPTransport(endpoint, decode=decoder, session_factory=lambda: _Session(adapter)) as transport,
    ):
        transport.Post(route, {"orderId": "synthetic"})

    assert len(adapter.sent) == 1 and adapter.sent[0][0].url == route, "The adapter replayed or rerouted a POST."
    assert adapter.max_retries.total == 0, "A hidden adapter retry can replay the request."
    assert decoder.call_args.args[0].status_code == status, "The result handler did not see the original response."
    assert adapter.closed == 1, "The failing request leaked its session."


@pytest.mark.parametrize("location", [TKS_PRODUCTION_REST_URL, "https://[broken.invalid", "/fran\xe7ais"])
def test_RedirectKeepsStatusWithoutParsingLocation(location):
    """Keep the original response even if Requests cannot construct an unused redirect target."""

    adapter = RecordingAdapter(307, location=location)
    session = _Session(adapter)
    observed = []
    decoder = Mock(return_value={})

    def Observe(received, **kwargs):
        """Track the original response and provide a quota hint to the transport."""

        observed.append(received)
        received.close = Mock(wraps=received.close)
        received.headers["Retry-After"] = "9"

        return received

    session.hooks["response"].append(Observe)

    with (
        HTTPTransport(TKS_SANDBOX_REST_URL, decode=decoder, session_factory=lambda: session) as transport,
        pytest.raises(TransportError) as failure,
    ):
        transport.Post(TKS_SANDBOX_REST_URL + _ROUTE, {})

    error = failure.value
    assert error.kind is TransportErrorKind.UNEXPECTED_STATUS and error.status_code == 307, "Redirect status was lost"
    assert error.rate_limit == RateLimitHeaders(retry_after=9), "The observer's response headers were lost"
    assert error.__context__ is None and location not in str(error), "The redirect target escaped into diagnostics"
    assert len(adapter.sent) == adapter.closed == len(observed) == 1, "Redirect replayed or skipped the observer"
    response = observed[0]
    decoder.assert_called_once_with(response)
    response.close.assert_called_once_with()
    assert response.headers["Location"] == location and response.next is None, "An unused redirect was prepared"


def test_RedirectPreservesObserverFailure():
    """Keep a caller's own validation exception separate from redirect handling."""

    adapter = RecordingAdapter(307)
    session = _Session(adapter)
    error = ValueError("observer failure")
    observer = Mock(side_effect=error)
    session.hooks["response"].append(observer)
    decoder = Mock()

    with (
        HTTPTransport(_ENDPOINT, decode=decoder, session_factory=lambda: session) as transport,
        pytest.raises(ValueError) as failure,
    ):
        transport.Post(_ENDPOINT + _ROUTE, {})

    assert failure.value is error, "Redirect handling hid the observer's exception"
    assert len(adapter.sent) == adapter.closed == 1, "A failed observer caused a retry or session leak"
    observer.assert_called_once()
    decoder.assert_not_called()


@pytest.mark.parametrize("url", [
    "https://broker.invalid.evil.invalid/rest/GetPortfolio",
    "https://broker.invalid@evil.invalid/rest/GetPortfolio",
    "https://user:pass@broker.invalid/rest/GetPortfolio",
    "https://broker.invalid:8443/rest/GetPortfolio",
    "http://broker.invalid/rest/GetPortfolio",
    "https://broker.invalid/rest-other/GetPortfolio",
    "https://broker.invalid//rest/GetPortfolio",
    "https://broker.invalid/rest//evil.invalid",
    "https://broker.invalid/rest/../other",
    "https://broker.invalid/rest/./other",
    "https://broker.invalid/rest/%2e%2e/other",
    "https://broker.invalid/rest/a%2fb",
    "https://broker.invalid/rest/\\other",
    "https://broker.invalid/rest/GetPortfolio#fragment",
    "https://broker.invalid/rest/\nother",
    "//evil.invalid/rest/other",
])
def test_RequestCannotEscapeItsEndpoint(url):
    """Reject ambiguous paths, origins and ports before exposing session credentials."""

    adapter = RecordingAdapter()

    with (
        HTTPTransport(_ENDPOINT, decode=requests.Response.json, session_factory=lambda: _Session(adapter)) as transport,
        pytest.raises(ValueError),
    ):
        transport.Post(url, {})

    assert not adapter.sent, "An unbound target received a request."


@pytest.mark.parametrize("options", [
    {"timeout": 0}, {"timeout": -1}, {"timeout": True}, {"timeout": float("inf")}, {"timeout": float("nan")},
    {"ca_bundle": False}, {"ca_bundle": " "}, {"headers": {"Host": "other.invalid"}},
    {"headers": {"Host ": "other.invalid"}}, {"headers": {"content-Type": "text/plain"}}, {"headers": {"Authorization": "Bearer unsafe\r\nvalue"}},
])
def test_InvalidSettingsDoNotCreateASession(options):
    """Refuse invalid connection settings and conflicting HTTP controls."""

    factory = Mock()

    with pytest.raises(ValueError):
        HTTPTransport(_ENDPOINT, decode=requests.Response.json, session_factory=factory, **options)

    factory.assert_not_called()


@pytest.mark.parametrize(("method", "body"), [
    ("GET", {}), ("PUT", {}), ("POST", None), ("POST", "{}"), ("POST", []), ("POST", {1: "not a string"}),
    ("POST", {"nested": [{1: True}]}), ("POST", {"amount": Decimal("12.34")}),
    ("POST", {"n": float("inf")}), ("POST", {"n": float("nan")}),
])
def test_InvalidRequestsDoNotReachTheAdapter(method, body):
    """Fail closed on unsupported methods, ambiguous values and nonstandard JSON."""

    adapter = RecordingAdapter()

    with (
        HTTPTransport(_ENDPOINT, decode=requests.Response.json, session_factory=lambda: _Session(adapter)) as transport,
        pytest.raises((TypeError, ValueError)),
    ):
        transport.Request(method, _ENDPOINT + _ROUTE, body)

    assert not adapter.sent, "An invalid input reached the transport."


def test_DecoderFailureIsPreserved():
    """Let the typed response handler classify errors without another attempt."""

    adapter = RecordingAdapter(401)
    error = PermissionError("Rejected credentials")
    decoder = Mock(side_effect=error)

    with (
        pytest.raises(PermissionError) as failure,
        HTTPTransport(_ENDPOINT, decode=decoder, session_factory=lambda: _Session(adapter)) as transport,
    ):
        transport.Post(_ENDPOINT + _ROUTE, {})

    assert failure.value is error, "The transport replaced the connector error."
    assert len(adapter.sent) == adapter.closed == 1, "A failed POST was retried or leaked resources."


@pytest.mark.parametrize(("status", "kind"), [
    (None, TransportErrorKind.NETWORK),
    (200, TransportErrorKind.INVALID_PAYLOAD),
    (401, TransportErrorKind.AUTHENTICATION),
    (403, TransportErrorKind.AUTHORIZATION),
    (404, TransportErrorKind.NOT_FOUND),
    (429, TransportErrorKind.RATE_LIMIT),
    (503, TransportErrorKind.SERVER),
])
def test_InterruptedExchange(status, kind):
    """Keep the received status without decoding a partial body or leaking the request exception."""

    response = None

    if status is not None:
        response = requests.Response()
        response.status_code = status
        response.headers.update({"Retry-After": "7", "X-RateLimit-Reset": "invalid"})
        response.raw = Mock()

    adapter = RecordingAdapter()
    adapter.send = Mock(side_effect=requests.ConnectionError("private endpoint", response=response))
    decoder = Mock(return_value={})

    with (
        HTTPTransport(_ENDPOINT, decode=decoder, session_factory=lambda: _Session(adapter)) as transport,
        pytest.raises(TransportError) as failure,
    ):
        transport.Post(_ENDPOINT + _ROUTE, {})

    error = failure.value
    assert (error.kind, error.status_code) == (kind, status), "An interrupted response lost its status"
    assert error.__context__ is None and "private" not in str(error), "The request exception escaped"
    adapter.send.assert_called_once()
    decoder.assert_not_called()

    if response is not None:
        assert error.rate_limit == RateLimitHeaders(retry_after=7), "The valid delay was lost"
        response.raw.close.assert_called_once()


@pytest.mark.parametrize(("status", "kind"), [
    (200, TransportErrorKind.INVALID_PAYLOAD),
    (307, TransportErrorKind.UNEXPECTED_STATUS),
    (429, TransportErrorKind.RATE_LIMIT),
    (503, TransportErrorKind.SERVER),
])
@pytest.mark.parametrize("error_type", [ProtocolError, DecodeError, ReadTimeoutError])
def test_InterruptedBodyAfterHeaders(status, kind, error_type):
    """Keep the received status when Requests raises a body error without a response attribute."""

    def InterruptedStream(*args, **kwargs):
        """Simulate a real stream ending after a prefix that already looks like complete JSON."""

        yield b"{}"

        if error_type is ReadTimeoutError:
            raise ReadTimeoutError(None, _ENDPOINT, "private timeout")

        raise error_type("private body")

    response = requests.Response()
    response.status_code = status
    response.url = _ENDPOINT + _ROUTE
    response.headers["Retry-After"] = "9"

    if status == 307:
        response.headers["Location"] = _ENDPOINT + "/other"

    response.raw = Mock()
    response.raw._original_response = None
    response.raw.stream.side_effect = InterruptedStream
    adapter = RecordingAdapter()
    adapter.send = Mock(return_value=response)
    session = _Session(adapter)

    def ReadContent(received, **kwargs):
        """A session observer may try to read the body before returning control."""

        _ = received.content

    session.hooks["response"].append(ReadContent)
    decoder = Mock(return_value={})

    with (
        HTTPTransport(_ENDPOINT, decode=decoder, session_factory=lambda: session) as transport,
        pytest.raises(TransportError) as failure,
    ):
        transport.Post(response.url, {})

    error = failure.value
    assert (error.kind, error.status_code) == (kind, status), "Reading the body discarded the HTTP status"
    assert error.rate_limit == RateLimitHeaders(retry_after=9), "The response delay was lost during the read"
    assert error.__context__ is None and "private" not in str(error), "The raw stream error was disclosed"
    adapter.send.assert_called_once()
    response.raw.close.assert_called_once()
    response.raw.stream.assert_called_once()
    decoder.assert_not_called()


@pytest.mark.parametrize(("status", "malformed", "expected"), [
    (200, False, None),
    (200, True, TransportErrorKind.INVALID_PAYLOAD),
    (404, False, TransportErrorKind.NOT_FOUND),
    (503, True, TransportErrorKind.SERVER),
])
def test_TransportFallbackWithPlainDecoder(status, malformed, expected):
    """Only a successful and complete exchange can yield an empty object."""

    adapter = RecordingAdapter(status)
    decoder = Mock(return_value={})

    if malformed:
        decoder.side_effect = requests.JSONDecodeError("invalid", "private body", 0)

    with HTTPTransport(_ENDPOINT, decode=decoder, session_factory=lambda: _Session(adapter)) as transport:
        if expected is None:
            assert transport.Post(_ENDPOINT + _ROUTE, {}) == {}, "A valid empty object was rejected"

        else:
            with pytest.raises(TransportError) as failure:
                transport.Post(_ENDPOINT + _ROUTE, {})

            assert failure.value.kind is expected and failure.value.status_code == status, "Wrong failure category"
            assert failure.value.__context__ is None, "A parser exception retained the private body"

    decoder.assert_called_once()
    assert len(adapter.sent) == 1, "The transport repeated the request"


def test_AdapterWithAutomaticRetriesIsRefused():
    """Never allow an injected Requests adapter to bypass the operation retry policy."""

    adapter = RecordingAdapter()
    adapter.max_retries = requests.adapters.Retry(total=3)

    with (
        HTTPTransport(_ENDPOINT, decode=requests.Response.json, session_factory=lambda: _Session(adapter)) as transport,
        pytest.raises(ValueError, match="automatic retries"),
    ):
        transport.Post(_ENDPOINT + _ROUTE, {})

    assert not adapter.sent, "A session with its own retry policy reached the network."


def test_NonJSONRedirectPreservesHTTPStatus():
    """Keep the original redirect status even when a proxy emits a non-JSON body."""

    adapter = RecordingAdapter(308)
    decoder = Mock(side_effect=requests.JSONDecodeError("invalid", "text", 0))

    with (
        HTTPTransport(_ENDPOINT, decode=decoder, session_factory=lambda: _Session(adapter)) as transport,
        pytest.raises(RuntimeError, match="HTTP 308"),
    ):
        transport.Post(_ENDPOINT + _ROUTE, {})

    assert len(adapter.sent) == 1, "The redirected POST was replayed."


@pytest.mark.parametrize("endpoint", [
    "https://user:pass@broker.invalid/rest", "https://broker.invalid/rest?key=value",
    "https://broker.invalid/rest#key", "https://broker.invalid:0", "https://broker.invalid:70000",
    "https://broker.invalid/a/../rest", "https://broker.invalid/rest//", "http://broker.invalid/rest",
])
def test_InvalidEndpointRejectedAtConstruction(endpoint):
    """Stop ambiguous configurations before the transport acquires resources."""

    factory = Mock()

    with pytest.raises(ValueError):
        HTTPTransport(endpoint, decode=requests.Response.json, session_factory=factory)

    factory.assert_not_called()
