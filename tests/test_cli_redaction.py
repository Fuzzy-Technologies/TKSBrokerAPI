"""Exercise real broker diagnostics with local, credential-free Requests responses."""

import json
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor
from importlib.metadata import PackageNotFoundError, version
from pathlib import Path
from threading import Barrier
from unittest.mock import patch

import pytest
import requests

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi._version import __version__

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
    monkeypatch.delenv("TKS_SANDBOX_TOKEN", raising=False)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    WriteCatalogueCache(Path("dump.sandbox.json"), {"Shares": {"DEMO": {"figi": "TEST", "lot": 1}}})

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

    assert result.value.code == 65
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
        if key == "message":
            with pytest.raises(RuntimeError) as failure:
                getattr(client, method)()
            assert MARKER not in str(failure.value)
        else:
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

    assert result.value.code == 9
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

    for options in ([], ["--more"]):
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--log-file", str(path), "--version", *options])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        assert result.value.code == 0
        assert tuple(broker.uLogger.handlers) == handlers, "A CLI invocation leaked a handler"

    log = path.read_text(encoding="utf-8")
    assert log.count("Platform started at") == 2, "Log records missing or duplicated"
    assert log.count("summary code is 0") == 1, "Only the successful verbose run should emit a success summary"
    assert (sys.stdout, sys.stderr) == streams
    path.unlink()


@pytest.mark.parametrize(("encoding", "verbose"), [
    pytest.param("cp1251", False, id="cp1251"),
    pytest.param("utf-8", False, id="utf-8"),
    pytest.param("cp1251", True, id="cp1251-verbose"),
])
def test_RedirectedVersionOutput(tmp_path: Path, encoding: str, verbose: bool) -> None:
    """Print the exact build version on strict redirected stdout, even under UTF-8 mode."""

    root = Path(broker.__file__).resolve().parents[1]

    try:
        build = version("tksbrokerapi")

    except PackageNotFoundError:
        build = ""

    expected = build if build.startswith(__version__) else f"{__version__}.dev0"
    script = """
import runpy
import sys

source, encoding, *options = sys.argv[1:]
sys.path.insert(0, source)
sys.stdout.reconfigure(encoding=encoding, errors="strict")
sys.argv = ["tksbrokerapi", "--version", *options]

def DenyNetwork(event, args):
    \"\"\"Keep the CLI subprocess offline.\"\"\"

    if event in ("socket.connect", "socket.getaddrinfo"):
        raise AssertionError("Version output attempted to connect")


sys.addaudithook(DenyNetwork)
runpy.run_module("tksbrokerapi", run_name="__main__", alter_sys=True)
"""
    options = ["--verbosity", "10"] if verbose else []
    result = subprocess.run(
        [sys.executable, "-IB", "-X", "utf8", "-c", script, str(root), encoding, *options],
        cwd=tmp_path, capture_output=True, check=False, timeout=30,
    )
    assert b"--- Logging error ---" not in result.stderr, "Version diagnostics could not be written to redirected stdout"
    assert result.returncode == 0, f"Version output failed on {encoding}: {result.stderr!r}"
    assert not result.stderr, "The version command emitted an error diagnostic"
    assert not list(tmp_path.iterdir()), "The version command created a local file"

    banner = f"TKSBrokerAPI Platform by Fuzzy Technologies, v{expected}"
    lines = result.stdout.decode(encoding).splitlines()

    if verbose:
        assert any(f"TKSBrokerAPI Platform version used: v{expected}" in line for line in lines), "Debug output was suppressed"
        assert lines.count(banner) == 1, "The verbose fallback omitted or duplicated the exact version banner"
        start = lines.index(banner)
        lines = lines[start:start + 3]

    if encoding == "utf-8":
        assert lines == [f"⚙️ {banner}", "", "Technologies · Knowledge · Science"], "UTF-8 decoration changed"

    else:
        assert len(lines) == 3 and lines[:2] == [banner, ""], "Fallback output omitted or corrupted the exact version"
        assert lines[2].translate(str.maketrans("", "", "·|/-")).split() == ["Technologies", "Knowledge", "Science"], (
            "Fallback output omitted or corrupted the tagline"
        )


def test_VersionRetainsOutputFailure() -> None:
    """Keep the local I/O status when the redirected stream fails for a reason other than encoding."""

    with patch.object(sys, "stdout") as stdout:
        stdout.encoding = "cp1251"
        stdout.write.side_effect = OSError("synthetic write failure")
        assert broker.Main(version=True) == 9, "The fallback hid a real output failure"
        stdout.write.assert_called_once()


def test_LogOpenFailureStopsCommand(monkeypatch, tmp_path):
    """Never start a trade if the explicitly requested diagnostic destination failed."""

    monkeypatch.setenv("TKS_API_TOKEN", "synthetic")

    with patch.object(broker, "TinkoffBrokerServer") as constructor:
        monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--log-file", str(tmp_path), "--ticker", "DEMO", "--account-id", "demo", "--buy"])

        with pytest.raises(SystemExit) as result:
            broker.Main()

        assert result.value.code == 9, "Log setup failures must report local I/O"
        assert broker.Main(log_file=tmp_path, buy=[]) == 9, "Python must return the same setup status"
        constructor.assert_not_called()


@pytest.mark.parametrize("interruption", [KeyboardInterrupt(MARKER), SystemExit(71)])
def test_LogClosedOnInterrupt(tmp_path, interruption):
    """Close the requested file without logging a successful command or the exception text."""

    path = tmp_path / "interrupt.log"
    handlers = tuple(broker.uLogger.handlers)

    with patch.object(broker, "TinkoffBrokerServer", side_effect=interruption):
        with pytest.raises(type(interruption)) as stopped:
            broker.Main(log_file=path, account=True, more=True, token="synthetic")

    log = path.read_text(encoding="utf-8")
    assert stopped.value is interruption, "Command diagnostics replaced the original interruption"
    assert "summary code is 0" not in log, "An interrupted command was logged as successful"
    assert MARKER not in log, "An interruption exposed its message"
    assert "Platform work duration" in log, "The interrupted command lost its timing record"
    assert tuple(broker.uLogger.handlers) == handlers, "An interruption changed the host logger"
    path.unlink()


def test_DebugWrapperRestoresOuterCommand(tmp_path):
    """Nested calls must keep independent log files and return the inner status to Python."""

    outer = tmp_path / "outer.log"
    inner = tmp_path / "inner.log"
    options = broker.Args(version=True, log_file=inner, more=True)

    def Run(args):
        """Nest a parsed command inside the existing dispatch hook."""

        if args is options:
            broker.uLogger.debug("inner command")

            return 1

        broker.uLogger.debug("before nested command")
        status = broker.DebugWrapper(options)
        broker.uLogger.debug("after nested command")

        return status

    with patch.object(broker, "_RunLegacyCommand", side_effect=Run) as dispatch:
        assert broker.Main(version=True, log_file=outer) == 1, "The wrapper replaced a rejection with success"

    assert dispatch.call_count == 2, "A nested call must dispatch each command exactly once"
    parent_log = outer.read_text(encoding="utf-8")
    child_log = inner.read_text(encoding="utf-8")
    assert parent_log.count("nested command") == 2 and "inner command" not in parent_log, "Lost the outer context"
    assert "inner command" in child_log and "nested command" not in child_log, "The child recorded its caller"
    assert "failed with exit code 1" in child_log, "The inner rejection is missing from its own log"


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
        assert broker.Main(account_id=name, log_file=path, tag=name, debug_level=level, token="synthetic") == 0

        return path.read_text(encoding="utf-8")

    monkeypatch.setattr(broker, "_RunLegacyCommand", Report)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(Run, "alpha", 50)
        second = pool.submit(Run, "bravo", 10)
        left, right = first.result(timeout=15), second.result(timeout=15)

    assert "alpha report for alpha" in left and "bravo" not in left
    assert "bravo report for bravo" in right and "alpha" not in right
    assert (original.level, original.formatter, tuple(broker.uLogger.handlers)) == before
