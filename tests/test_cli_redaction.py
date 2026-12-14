"""Exercise real broker diagnostics with local, credential-free Requests responses."""

import json
import sys
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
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

    path = tmp_path / "explicit.log"
    handler = broker.uLog.EnableLogger(path)
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TKS_API_TOKEN", raising=False)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    Path("dump.sandbox.json").write_text('{"Shares":{"DEMO":{}}}', encoding="utf-8")

    try:
        yield

    finally:
        broker.uLog.DisableLogger(handler)

    assert MARKER.encode() not in path.read_bytes()


@pytest.mark.usefixtures("local_catalog")
@pytest.mark.parametrize("more", [False, True])
def test_AccountsCliDoesNotLogRejectedBearer(monkeypatch, caplog, more):
    """The CLI must keep an echoed token out of the requested DEBUG file and --more output."""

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


def test_ConsoleOnlyStartupAndExplicitLog(monkeypatch, tmp_path):
    """Keep the caller's streams and handlers intact across repeated CLI invocations."""

    monkeypatch.chdir(tmp_path)
    default = tmp_path / broker.uLog.defaultLogFile
    default.mkdir()
    path = tmp_path / "run.log"
    handlers = tuple(broker.uLogger.handlers)
    streams = sys.stdout, sys.stderr
    assert broker.uLog.fileLogHandler is None, "Import installed a file logger"
    assert broker.Main(version=True) == 0
    assert list(tmp_path.iterdir()) == [default], "Version output wrote a diagnostic file"

    for _ in range(2):
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--log-file", str(path), "--version"])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        assert result.value.code == 0
        assert tuple(broker.uLogger.handlers) == handlers, "A CLI invocation leaked a handler"

    assert path.read_text(encoding="utf-8").count("Platform started at") == 2, "Log records missing or duplicated"
    assert (sys.stdout, sys.stderr) == streams
    path.unlink()


def test_LogOpenFailureStopsCommand(monkeypatch, tmp_path):
    """Never start a trade if the explicitly requested diagnostic destination failed."""

    with patch.object(broker, "TinkoffBrokerServer") as constructor:
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--log-file", str(tmp_path), "--buy"])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        assert result.value.code != 0
        constructor.assert_not_called()


def test_LogClosedOnInterrupt(tmp_path):
    """The owner can release or rename the requested file after interruption."""

    path = tmp_path / "interrupt.log"
    handlers = tuple(broker.uLogger.handlers)

    with patch.object(broker, "TinkoffBrokerServer", side_effect=KeyboardInterrupt), pytest.raises(KeyboardInterrupt):
        broker.Main(log_file=path, account=True)

    assert tuple(broker.uLogger.handlers) == handlers
    path.unlink()


def test_ConcurrentCommandsKeepSeparateLogs(monkeypatch, tmp_path):
    """Overlapping calls must retain their own tags, levels and files without changing the host."""

    barrier = Barrier(2)
    original = broker.uLog.streamHandler
    before = (original.level, original.formatter, tuple(broker.uLogger.handlers))

    def Report(args):
        """Force both sinks to be open during both writes."""

        barrier.wait(timeout=10)
        broker.uLogger.info("report for %s", args.account_id)
        barrier.wait(timeout=10)

        return 0

    def Run(name, level):
        """Run one Python command in its own logging context."""

        path = tmp_path / f"{name}.log"
        assert broker.Main(account_id=name, log_file=path, tag=name, debug_level=level) == 0

        return path.read_text(encoding="utf-8")

    monkeypatch.setattr(broker, "_RunLegacyCommand", Report)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(Run, "alpha", 50)
        second = pool.submit(Run, "bravo", 10)
        left, right = first.result(timeout=15), second.result(timeout=15)

    assert "alpha report for alpha" in left and "bravo" not in left
    assert "bravo report for bravo" in right and "alpha" not in right
    assert (original.level, original.formatter, tuple(broker.uLogger.handlers)) == before
