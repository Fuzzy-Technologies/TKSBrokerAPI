"""Verify that the sandbox CLI separates an HTTP status from proof of refusal."""

from collections.abc import Iterator
from unittest.mock import Mock

import pytest
import requests
from tinvest_fixtures import PREFIX
from urllib3.exceptions import ProtocolError

from tksbrokerapi import TKSBrokerAPI as broker


_READ = "UsersService/GetAccounts"
_WRITE = "SandboxService/OpenSandboxAccount"
_DETAIL = "private-receipt-detail"


def _InterruptedBody() -> Iterator[bytes]:
    """Interrupt a body read after headers and a plausible JSON prefix."""

    yield b'{"message":"refused"}'

    raise ProtocolError(_DETAIL)


@pytest.mark.parametrize(("http_status", "refused", "symbol"), [
    (403, 65, "BROKER_ACCESS_DENIED"),
    (429, 69, "BROKER_RATE_LIMITED"),
])
@pytest.mark.parametrize(("route", "body", "partial", "definite"), [
    pytest.param(_READ, None, False, True, id="read-interrupted"),
    pytest.param(_READ, b'{"accountId":"private-receipt-detail"}', False, True, id="read-conflicting-body"),
    pytest.param(_WRITE, b'{"code":7,"message":"private-receipt-detail"}', False, True, id="write-denial"),
    pytest.param(_WRITE, b"", False, True, id="write-empty-denial"),
    pytest.param(_WRITE, None, False, False, id="write-interrupted"),
    pytest.param(_WRITE, b'{"accountId":"private-receipt-detail"}', False, False, id="write-conflicting-body"),
    pytest.param(_WRITE, b'{"code":7,"code":8}', False, False, id="write-duplicate-fields"),
    pytest.param(_WRITE, b'{"message":"refused"}', True, False, id="write-partial-range"),
])
def test_SandboxRefusalEvidence(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], http_status: int, refused: int, symbol: str,
    route: str, body: bytes | None, partial: bool, definite: bool,
) -> None:
    """Preserve read classifications and require one complete, unambiguous write refusal."""

    sent: list[str] = []

    def Send(adapter: object, request: requests.PreparedRequest, **options: object) -> requests.Response:
        """Supply a response through Requests' normal hooks and count every dispatch."""

        assert request.method == "POST" and request.url and request.url.startswith(PREFIX)
        method = request.url.removeprefix(PREFIX)
        sent.append(method)
        response = requests.Response()
        response.request = request
        response.url = request.url

        if method != route:
            assert method == _READ
            response.status_code = 200
            response._content = b'{"accounts":[]}'
            response._content_consumed = True

            return response

        response.status_code = http_status

        if partial:
            response.headers["Content-Range"] = "bytes 0-20/40"

        if body is None:
            response.raw = Mock()
            response.raw._original_response = None
            response.raw.stream.return_value = _InterruptedBody()

        else:
            response._content = body
            response._content_consumed = True

        return response

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    actual = broker.Main(sandbox=True, open_account=True, environ={"TKS_SANDBOX_TOKEN": "fixture-only-token"})
    streams = capsys.readouterr()
    code, name = (refused, symbol) if definite else (64, "CONNECTOR_WRITE_UNRESOLVED")

    assert sent == ([_READ] if route == _READ else [_READ, _WRITE]), "The denial replayed or skipped a request"
    assert actual == code and streams.err.startswith(f"{code} {name} "), "The outcome lost its failure evidence"
    assert not streams.out and _DETAIL not in streams.err, "The failure exposed private receipt data"
