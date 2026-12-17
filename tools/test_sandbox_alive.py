"""Check the read-only heartbeat with synthetic credentials and no broker connection."""

import http.client
import runpy
import traceback
from pathlib import Path
from unittest.mock import Mock

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / ".github/scripts/sandbox_alive.py"
TOKEN = "fixture-only.a_B-19+/=="


@pytest.mark.parametrize("suffix", ["\n", "\r\n", "\n ", "\t", " ", "\x7f", "ё"])
def test_InvalidTokenNeverReachesTransport(monkeypatch, suffix):
    """Reject malformed header data before HTTP can include it in a diagnostic."""

    connection = Mock()
    monkeypatch.setattr(http.client, "HTTPSConnection", connection)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN + suffix)

    with pytest.raises(SystemExit) as error:
        runpy.run_path(str(SCRIPT), run_name="__main__")

    assert str(error.value) == "Invalid sandbox token format."
    connection.assert_not_called()


@pytest.mark.parametrize("reject", [False, True])
def test_HeartbeatDiagnostics(monkeypatch, capsys, reject):
    """Preserve valid opaque tokens and hide validation errors without retrying the request."""

    connection = Mock()
    connect = Mock(return_value=connection)
    monkeypatch.setattr(http.client, "HTTPSConnection", connect)
    monkeypatch.setenv("TKS_SANDBOX_TOKEN", TOKEN)

    if reject:
        connection.request.side_effect = ValueError(f"Invalid header value: Bearer {TOKEN}")

        with pytest.raises(SystemExit) as error:
            runpy.run_path(str(SCRIPT), run_name="__main__")

        assert str(error.value) == "Invalid sandbox request."
        assert TOKEN not in "".join(traceback.format_exception(error.value))
        assert capsys.readouterr() == ("", "")

    else:
        response = connection.getresponse.return_value
        response.status = 200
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
