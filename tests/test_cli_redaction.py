"""Exercise real broker diagnostics with local, credential-free Requests responses."""

import json
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
import requests

from tksbrokerapi import TKSBrokerAPI as broker

MARKER = "SYNTHETIC_199_CREDENTIAL"


def Reply(status, body):
    """Build a local broker response without opening a socket."""

    response = requests.Response()
    response.status_code = status
    response._content = json.dumps(body).encode()

    return response


@pytest.fixture
def local_catalog(tmp_path, monkeypatch):
    """Avoid external credentials, catalog refreshes and persistent report files."""

    handler = broker.uLog.fileLogHandler
    path = Path(handler.baseFilename)
    start = path.stat().st_size
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TKS_API_TOKEN", raising=False)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    Path("dump.sandbox.json").write_text('{"Shares":{"DEMO":{}}}', encoding="utf-8")

    yield

    handler.flush()
    assert MARKER.encode() not in path.read_bytes()[start:]


@pytest.mark.usefixtures("local_catalog")
@pytest.mark.parametrize("more", [False, True])
def test_AccountsCliDoesNotLogRejectedBearer(monkeypatch, caplog, more):
    """The CLI must keep an echoed token out of the default DEBUG file and --more output."""

    argv = ["tksbrokerapi", "--sandbox", "--token", MARKER, "--accounts"]
    monkeypatch.setattr(sys, "argv", argv + (["--more"] if more else []))
    error = {"code": 16, "message": f"Rejected Bearer {MARKER}"}

    with patch.object(requests.Session, "send", return_value=Reply(401, error)) as send:
        with pytest.raises(SystemExit) as result:
            broker.Main()

    assert result.value.code == 255
    assert send.call_count == 1
    assert send.call_args.args[0].headers["Authorization"] == f"Bearer {MARKER}"
    assert "Authentication token" in caplog.text
    assert MARKER not in caplog.text, "Untrusted response data reached application diagnostics"


@pytest.mark.usefixtures("local_catalog")
def test_OverviewAccountsDoesNotEchoBrokerMessage():
    """Only the raw payload API may expose an untrusted broker message."""

    client = broker.TinkoffBrokerServer(token=MARKER, sandbox=True)
    error = {"code": 16, "message": f"Rejected Bearer {MARKER}"}

    with patch.object(requests.Session, "send", return_value=Reply(401, error)):
        assert client.RequestAccounts() == error

        with pytest.raises(RuntimeError) as failure:
            client.OverviewAccounts()

    assert MARKER not in str(failure.value)
    assert "Authentication token" in str(failure.value)


@pytest.mark.usefixtures("local_catalog")
@pytest.mark.parametrize("method,key", [
    ("GetCurrentPrices", "message"),
    ("RequestPendingOrders", "orders"),
    ("RequestStopOrders", "stopOrders"),
])
def test_RequestDebugDoesNotEchoUntrustedPayload(caplog, method, key):
    """Do not append raw bodies to safe transport diagnostics."""

    client = broker.TinkoffBrokerServer(token=MARKER, accountId="demo", sandbox=True, moreDebug=True)
    client.ticker = "DEMO"
    client.figi = "TEST"
    response = Reply(401, {"message": MARKER}) if key == "message" else Reply(200, {key: [], "note": MARKER})

    with patch.object(requests.Session, "send", return_value=response) as send:
        getattr(client, method)()

    assert send.call_count == 1
    assert "Broker response: HTTP" in caplog.text
    assert MARKER not in caplog.text, "Untrusted response data reached application diagnostics"


@pytest.mark.usefixtures("local_catalog")
def test_CliDoesNotLogRequestConfigurationError(monkeypatch, caplog):
    """A path supplied by external configuration can contain credentials."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", "--token", MARKER, "--overview", "--account-id", "demo"])

    monkeypatch.setenv("REQUESTS_CA_BUNDLE", str(Path.cwd() / MARKER))

    def ValidateBundle(request, **options):
        """Use Requests' real validation without obtaining a connection."""

        adapter = requests.adapters.HTTPAdapter()
        adapter.cert_verify(None, request.url, options["verify"], None)

    client = broker.TinkoffBrokerServer(token=MARKER, accountId="demo", sandbox=True)
    client.retry = 0
    monkeypatch.setattr(broker, "TinkoffBrokerServer", lambda **kwargs: client)

    with patch.object(requests.Session, "send", side_effect=ValidateBundle) as send:
        with pytest.raises(SystemExit) as result:
            broker.Main()

    assert result.value.code == 255
    assert send.call_count == 1
    assert MARKER not in caplog.text, "Untrusted response data reached application diagnostics"


@pytest.mark.parametrize("interruption", [KeyboardInterrupt(), SystemExit(71)])
@pytest.mark.parametrize("cli", [False, True])
def test_CliPropagatesInterruption(monkeypatch, interruption, cli):
    """Neither a process exit nor an interruption can be replaced by summary code zero."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--accounts"])

    with patch.object(broker, "TinkoffBrokerServer", side_effect=interruption):
        with pytest.raises(type(interruption)) as stopped:
            broker.Main(**({} if cli else {"account": True}))

    assert stopped.value is interruption


@pytest.mark.usefixtures("local_catalog")
@pytest.mark.parametrize("debug", [False, True])
def test_LegacyFailedRequestKeepsOnlySafeMetadata(caplog, debug):
    """Neither the URL, headers, body nor a transport failure may become a log message."""

    client = broker.TinkoffBrokerServer(token=MARKER, sandbox=True, moreDebug=debug)
    client.rateLimiter.moreDebug = debug
    client.body = {"credential": MARKER}
    client.retry = 0
    url = f"https://example.invalid/{MARKER}?key={MARKER}"
    response = Reply(503, {"message": MARKER})
    response.reason = MARKER
    response.headers["Set-Cookie"] = MARKER

    with patch.object(requests.Session, "send", return_value=response):
        assert client.SendAPIRequest(url, reqType="POST") == {"message": MARKER}

    with patch.object(requests.Session, "send", side_effect=requests.ConnectionError(MARKER)):
        assert client.SendAPIRequest(url, reqType="POST") == {}

    assert "HTTP 503" in caplog.text
    assert "ConnectionError" in caplog.text
    assert MARKER not in caplog.text, "Untrusted response data reached application diagnostics"


@pytest.mark.usefixtures("local_catalog")
@pytest.mark.parametrize("environment", [True, False])
def test_AccountDiagnosticsExcludeIdentifiers(monkeypatch, caplog, environment):
    """Keep account identifiers out of constructor and margin diagnostics."""

    monkeypatch.setenv("TKS_ACCOUNT_ID", MARKER)
    client = broker.TinkoffBrokerServer(token="demo", accountId=None if environment else MARKER, sandbox=True, moreDebug=True)

    with patch.object(client, "SendAPIRequest", side_effect=[{"code": 3, "description": "30051"}, {}]):
        client.RequestMarginStatus()
        client.RequestMarginStatus()

    assert MARKER not in caplog.text, "The configured account reached a diagnostic"
