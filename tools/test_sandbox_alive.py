"""Check the read-only heartbeat with synthetic credentials and no broker connection."""

import http.client
import runpy
import ssl
import time
import traceback
from pathlib import Path
from unittest.mock import Mock, call

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/sandbox_alive.py"
TOKEN = "fixture-only.a_B-19+/=="


@pytest.fixture
def connect(monkeypatch):
    """Intercept every attempt and offer distinct synthetic credentials for both environments."""

    factory = Mock()
    monkeypatch.setattr(http.client, "HTTPSConnection", factory)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN)
    monkeypatch.setenv("TKS_API_TOKEN", "fixture-live")

    return factory


def test_MissingSandboxTokenNeverFallsBack(connect, monkeypatch, capsys):
    """Keep live credentials out of the heartbeat even when the sandbox token is absent."""

    monkeypatch.delenv("TKS_SANDBOX_TOKEN")

    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert str(error.value) == "The sandbox token is missing."
    assert capsys.readouterr() == ("", "")
    connect.assert_not_called()


@pytest.mark.parametrize("suffix", ["\n", "\r\n", "\n ", "\t", " ", "\x7f", "ё"])
def test_InvalidTokenNeverReachesTransport(connect, monkeypatch, suffix):
    """Reject malformed header data before HTTP can include it in a diagnostic."""

    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN + suffix)

    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert str(error.value) == "Invalid sandbox token format."
    connect.assert_not_called()


@pytest.mark.parametrize(("failure", "message"), [
    (None, ""),
    (ValueError(f"Invalid header value: Bearer {TOKEN}"), "Invalid sandbox request."),
    (ssl.SSLError(TOKEN), "GetAccounts TLS validation or handshake failed."),
])
def test_HeartbeatDiagnostics(connect, capsys, failure, message):
    """Preserve valid opaque tokens and hide validation errors without retrying the request."""

    connection = connect.return_value

    if failure:
        connection.request.side_effect = failure

        with pytest.raises(SystemExit) as error:
            runpy.run_path(str(SCRIPT), run_name="__main__")

        assert str(error.value) == message
        assert TOKEN not in "".join(traceback.format_exception(error.value))
        assert capsys.readouterr() == ("", "")

    else:
        response = connection.getresponse.return_value
        response.status = 200
        response.getheader.return_value = None
        response.read.return_value = b'{"accounts": []}'
        runpy.run_path(str(SCRIPT), run_name="__main__")
        assert capsys.readouterr() == ("Sandbox GetAccounts succeeded.\n", "")

    connect.assert_called_once()
    assert connect.call_args.args == ("sandbox-invest-public-api.tbank.ru",), "Heartbeat left the sandbox host"
    connection.request.assert_called_once_with(
        "POST", "/rest/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts", body=b"{}",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )
    connection.close.assert_called_once_with()


@pytest.mark.parametrize(("body", "partial"), [
    pytest.param(b'{"accounts":[]}', True, id="content-range"),
    pytest.param(b'{"accounts":[],"code":0,"message":"private"}', False, id="error-code"),
    pytest.param(b'{"accounts":[],"error":null}', False, id="error-envelope"),
    pytest.param(b'{"accounts":null,"accounts":[]}', False, id="duplicate-inventory"),
    pytest.param(b'{"accounts":[],"hasNext":true}', False, id="more-results"),
    pytest.param(b'{"accounts":[],"nextPageToken":"private"}', False, id="page-token"),
    pytest.param(b'{"accounts":[],"nextCursor":"private"}', False, id="cursor"),
    pytest.param(b'{"accounts":[null]}', False, id="missing-row"),
    pytest.param(b'{"accounts":[{"id":"private","error":{}}]}', False, id="row-error"),
    pytest.param(b'{"accounts":[{"id":" "}]}', False, id="blank-id"),
    pytest.param(b'{"accounts":[{"id":"private","id":"other"}]}', False, id="duplicate-field"),
    pytest.param(b'{"accounts":[{"id":"private"},{"id":"private"}]}', False, id="duplicate-id"),
])
def test_AmbiguousHeartbeatCannotPass(connect, monkeypatch, capsys, body, partial):
    """Fail the first contradictory HTTP 200 without printing private values or retrying."""

    connection = connect.return_value
    response = connection.getresponse.return_value
    response.status = 200
    response.getheader.return_value = "bytes 0-14/99" if partial else None
    response.read.return_value = body
    sleep = Mock()
    monkeypatch.setattr(time, "sleep", sleep)

    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert str(error.value) == "GetAccounts returned an unexpected response shape."
    assert "private" not in "".join(traceback.format_exception(error.value))
    assert capsys.readouterr() == ("", "")
    connect.assert_called_once()
    connection.close.assert_called_once_with()
    sleep.assert_not_called()


@pytest.mark.parametrize("body", [b'{"accounts":[],"private":NaN}', b'{"accounts":["private', b'\xffprivate'])
def test_InvalidJsonCannotExposeResponse(connect, capsys, body):
    """Reject malformed JSON without leaking decoding errors or response bytes."""

    response = connect.return_value.getresponse.return_value
    response.status = 200
    response.getheader.return_value = None
    response.read.return_value = body

    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert str(error.value) == "GetAccounts returned invalid JSON."
    assert "private" not in "".join(traceback.format_exception(error.value))
    assert capsys.readouterr() == ("", "")
    connect.assert_called_once()
    connect.return_value.close.assert_called_once_with()


def test_RetriesStayInSandbox(connect, monkeypatch, capsys):
    """A temporary failure may repeat only the original sandbox read with the same credential."""

    connection = connect.return_value
    success = Mock(status=200, getheader=Mock(return_value=None))
    success.read.return_value = b'{"accounts":[{"id":"a"},{"id":"b"}]}'
    connection.getresponse.side_effect = [OSError("private"), Mock(status=503), success]
    sleep = Mock()
    monkeypatch.setattr(time, "sleep", sleep)
    runpy.run_path(str(SCRIPT), run_name="__main__")

    assert capsys.readouterr() == ("Sandbox GetAccounts succeeded.\n", "")
    assert [entry.args for entry in connect.call_args_list] == [("sandbox-invest-public-api.tbank.ru",)] * 3
    assert connection.request.call_args_list == [call(
        "POST", "/rest/tinkoff.public.invest.api.contract.v1.UsersService/GetAccounts", body=b"{}",
        headers={"Authorization": f"Bearer {TOKEN}", "Content-Type": "application/json"},
    )] * 3
    assert connection.close.call_count == 3
    assert sleep.call_args_list == [call(1), call(2)]
