"""Verify immutable configuration, scoped authentication and isolated diagnostics."""

import json
import logging
import subprocess
import sys
import traceback
from concurrent.futures import ThreadPoolExecutor
from dataclasses import asdict
from io import StringIO
from pathlib import Path
from threading import Event
from types import SimpleNamespace
from unittest.mock import Mock
from uuid import UUID

import pytest
import requests

from tksbrokerapi import configuration
from tksbrokerapi.configuration import Authentication, Settings
from tksbrokerapi.connectors.contract import Environment
from tksbrokerapi.diagnostics import Diagnostics, RequestFailure


def _Session(provider="t-invest", environment=Environment.LIVE):
    """Build a minimal connector context without an account or token."""

    return SimpleNamespace(account=SimpleNamespace(provider=provider, environment=environment))


def test_ConfigurationPrecedenceAndIsolation():
    """Only explicit environment input can override application configuration."""

    base = {"account_id": "file-account", "timeout": 12}
    env = {
        "TKS_ACCOUNT_ID": "env-account", "TKS_LOG_LEVEL": "debug",
        "TKS_API_TOKEN": "synthetic-secret-live", "TKS_SANDBOX_TOKEN": "synthetic-secret-sandbox",
    }
    assert Settings.Resolve() == Settings(), "Ambient process settings changed the defaults."
    assert Settings.Resolve(base).account_id == "file-account", "The application settings were ignored."
    settings = Settings.Resolve(base, environ=env)
    assert (settings.account_id, settings.log_level, settings.timeout) == ("env-account", "debug", 12), (
        "The supplied environment must override only its declared keys."
    )
    explicit = Settings.Resolve(base, environ=env, overrides={"account_id": "caller-account", "log_level": "quiet"})
    assert explicit.account_id == "caller-account" and explicit.log_level == "quiet", "Explicit options lost precedence."
    assert explicit.Update({"timeout": 5}).timeout == 5 and explicit.timeout == 12, "An update mutated the source settings."
    assert "account" not in repr(explicit) and "synthetic-secret" not in repr(explicit), "The settings repr exposed credentials."
    assert "synthetic-secret" not in repr(asdict(explicit)), "A private token was stored in the settings."


@pytest.mark.parametrize("changes", [
    {"token": "private-token"}, {"update": True}, {"timeout": -1}, {"timeout": float("inf")}, {"timeout": True},
    {"log_level": "verbose"}, {"log_file": False}, {"max_bytes": 0}, {"backups": 0}, {"buffer_capacity": 0},
])
def test_InvalidUpdatesAreAtomic(changes):
    """Reject undeclared or invalid options before applying any field."""

    original = Settings()

    with pytest.raises((TypeError, ValueError)) as failure:
        original.Update({"account_id": "new-account", **changes})

    assert original == Settings(), "The rejected update mutated its source."
    assert "private-token" not in str(failure.value), "A rejected configuration leaked a secret."


def test_ProviderHookIsSessionScoped():
    """Do not resolve credentials when another connector or account attempts to reuse a hook."""

    session = _Session("memory")
    resolve = Mock(return_value={"X-Provider-Key": "private-token"})
    credentials = Authentication(session, "memory", resolve)

    with pytest.raises(ValueError, match="different connector session"):
        credentials.Headers(_Session("memory"))

    with pytest.raises(ValueError, match="provider"):
        Authentication.TInvest(session, token="private-token")

    resolve.assert_not_called()
    original = credentials.Headers(session)
    original.clear()
    assert credentials.Headers(session) == {"X-Provider-Key": "private-token"}, "Returned headers shared mutable state."
    assert "private-token" not in repr(credentials), "Credential material was exposed by repr."


@pytest.mark.parametrize(("token", "environ", "expected"), [
    ("caller", {"TKS_API_TOKEN": "env"}, "caller"),
    ("", {"TKS_API_TOKEN": "env"}, None),
    (None, {"TKS_API_TOKEN": "env"}, "env"),
    (None, {}, None),
    ("bad\r\nvalue", {}, None),
])
def test_TInvestTokenPrecedence(token, environ, expected):
    """Never fall back to another credential when the provided token is empty."""

    config = _Session()
    credentials = Authentication.TInvest(config, token=token, environ=environ)

    if expected is None:
        with pytest.raises(RuntimeError, match="resolve connector"):
            credentials.Headers(config)

    else:
        assert credentials.Headers(config) == {"Authorization": f"Bearer {expected}"}, "A different token was selected."


def test_CredentialProviderErrorIsPrivate():
    """Never expose raw provider errors to the caller, including through exception chaining."""

    config = _Session()
    credentials = Authentication(config, "t-invest", Mock(side_effect=RuntimeError("private-token")))

    with pytest.raises(RuntimeError) as failure:
        credentials.Headers(config)

    assert failure.value.__context__ is None and "private-token" not in str(failure.value), "Credential details escaped."


def test_TInvestMappingErrorIsPrivate():
    """Fail closed without leaking a mapping exception or consulting the other mode."""

    config = _Session(environment=Environment.SANDBOX)
    source = Mock()
    source.get.side_effect = RuntimeError("private-token")

    with pytest.raises(RuntimeError, match="TKS_SANDBOX_TOKEN") as failure:
        Authentication.TInvest(config, environ=source).Headers(config)

    source.get.assert_called_once_with("TKS_SANDBOX_TOKEN")
    assert "private-token" not in "".join(traceback.format_exception(failure.value)), "Mapping error text escaped."


def test_ImportIsInert(tmp_path):
    """Check import side effects in a fresh interpreter, independent of legacy suite order."""

    root = Path(configuration.__file__).resolve().parents[1]
    script = """
import logging
import sys

sys.path.insert(0, sys.argv[1])
before = (sys.stdout, sys.stderr, logging.root.level, tuple(logging.root.handlers))
import tksbrokerapi.configuration
import tksbrokerapi.diagnostics
assert before == (sys.stdout, sys.stderr, logging.root.level, tuple(logging.root.handlers))
assert 'tksbrokerapi.UniLogger' not in sys.modules
"""
    result = subprocess.run(
        [sys.executable, "-IB", "-c", script, str(root)], cwd=tmp_path, capture_output=True, check=True, timeout=15,
    )
    assert not result.stdout and not result.stderr, "Import printed to the host streams."
    assert not list(tmp_path.iterdir()), "Import created runtime files."


def test_DefaultConsoleOnly(capsys, monkeypatch, tmp_path):
    """Keep normal report output and default diagnostics on separate streams."""

    monkeypatch.chdir(tmp_path)

    with Diagnostics() as diagnostics:
        assert diagnostics.Call(lambda: 42) == 42, "A successful call lost its result."

    output = capsys.readouterr()
    assert not output.out and "Request completed" in output.err, "Diagnostics polluted normal report output."
    assert not list(tmp_path.iterdir()), "Default diagnostics created a file."


@pytest.mark.parametrize(("level", "expected"), [("quiet", 0), ("info", 1), ("debug", 2)])
def test_HostControlsVerbosity(level, expected, tmp_path):
    """A borrowed stream stays open and global handlers remain untouched."""

    console = StringIO()
    path = tmp_path / "events.log"
    before = (sys.stdout, sys.stderr, tuple(logging.root.handlers))

    with Diagnostics(Settings(log_level=level, log_file=path), stream=console) as diagnostics:
        diagnostics.Call(lambda: "private-token")

    assert before == (sys.stdout, sys.stderr, tuple(logging.root.handlers)), "The host streams or handlers changed."
    assert not console.closed, "The session closed its caller's stream."
    lines = console.getvalue().splitlines()
    assert len(lines) == expected, "The host's verbosity setting was ignored."
    assert all("private-token" not in line for line in lines), "Diagnostics logged a result payload."

    if expected:
        assert path.read_text().splitlines() == lines, "The console and file received different events."

    else:
        assert not path.exists(), "A quiet session opened a diagnostic file."


def test_BoundedFileAndFinalFlush(tmp_path):
    """Drain a full batch at capacity and a partial batch on exceptional shutdown."""

    path = tmp_path / "events.log"
    console = StringIO()

    with pytest.raises(KeyboardInterrupt), Diagnostics(Settings(log_file=path, buffer_capacity=2), stream=console) as log:
        log.Response(200, UUID(int=1))
        assert not path.exists(), "A partial batch was flushed before the configured threshold."
        log.Response(200, UUID(int=2))
        assert len(path.read_text().splitlines()) == 2, "The buffer grew beyond its configured capacity."
        log.Response(200, UUID(int=3))

        raise KeyboardInterrupt

    log.Close()
    assert len(path.read_text().splitlines()) == 3, "The last partial batch was lost or duplicated."

    with pytest.raises(RuntimeError, match="closed"):
        log.Call(lambda: pytest.fail("A closed diagnostic boundary dispatched a request."))


def test_ConcurrentOutputHasNoLostOrTornLines(tmp_path):
    """Prove that the borrowed console and owned file agree on every event under contention."""

    path = tmp_path / "events.log"
    console = StringIO()
    identifiers = [UUID(int=index) for index in range(250)]

    with Diagnostics(Settings(log_file=path, buffer_capacity=11), stream=console) as log, ThreadPoolExecutor(4) as pool:
        list(pool.map(lambda key: log.Response(200, key), identifiers))

    lines = console.getvalue().splitlines()
    assert path.read_text().splitlines() == lines, "The two sinks observed different ordering."
    assert sorted(lines) == [f"HTTP response 200 request={key.hex}" for key in identifiers], "Concurrent events were lost."


def test_EchoedSecretsNeverReachLogsReportsOrErrors(tmp_path):
    """Exercise a falsey HTTP rejection and an offline transport error across file rotation."""

    marker = "sensitive-fixture-credential"
    reply = requests.Response()
    reply.status_code = 401
    reply._content = json.dumps({"message": marker}).encode()
    reply.headers["Authorization"] = f"Bearer {marker}"
    console = StringIO()
    path = tmp_path / "client.log"
    settings = Settings(log_level="debug", log_file=path, max_bytes=190, backups=2, buffer_capacity=3)
    identifiers = set()

    with Diagnostics(settings, stream=console) as diagnostics:
        for error, expected in [(requests.HTTPError(marker, response=reply), 401), (requests.ConnectionError(marker), None)]:
            with pytest.raises(RequestFailure) as failure:
                diagnostics.Call(Mock(side_effect=error))

            public = failure.value
            identifiers.add(public.request_id)
            assert public.Report() == {"request_id": public.request_id.hex, "status_code": expected}, "Wrong safe report."
            assert public.__context__ is None, "A private provider error was chained."
            assert marker not in "".join(traceback.format_exception(public)), "The public exception exposed a secret."
            assert marker not in json.dumps(public.Report()), "The diagnostic report exposed a secret."

    files = list(tmp_path.glob("client.log*"))
    assert 1 < len(files) <= 3, "File rotation or retention did not respect the configured size and count."
    assert len(identifiers) == 2, "Independent requests shared a correlation ID."
    output = console.getvalue()
    assert "HTTP 401" in output and "no HTTP status" in output, "The transport and HTTP failures became indistinguishable."
    assert marker not in output and all(marker not in item.read_text() for item in files), "A sink exposed credentials."
    assert all(output.count(key.hex) == 2 for key in identifiers), "The request and its failure lost their correlation."


def test_CloseWaitsForCommittedOperation(monkeypatch, tmp_path):
    """Stop admission during shutdown without losing or replaying a completed side effect."""

    started = Event()
    release = Event()
    waiting = Event()
    console = StringIO()
    path = tmp_path / "shutdown.log"
    log = Diagnostics(Settings(log_file=path), stream=console)
    wait_for = log._condition.wait_for
    effects = []

    def WaitForDrain(predicate):
        """Signal when the closer has sealed admission and is waiting for the worker."""

        waiting.set()

        return wait_for(predicate)

    def Submit():
        """Simulate a committed write whose receipt has not reached the caller yet."""

        effects.append("submitted")
        started.set()

        if not release.wait(5):
            raise TimeoutError("The test did not release its worker")

        return "confirmed"

    monkeypatch.setattr(log._condition, "wait_for", WaitForDrain)

    with ThreadPoolExecutor(2) as pool:
        future = pool.submit(log.Call, Submit)

        try:
            assert started.wait(5), "The initial request did not start."
            closing = pool.submit(log.Close)
            assert waiting.wait(5), "Close did not reach the in-flight call barrier."
            assert not closing.done(), "Shutdown returned before the pending receipt."

            with pytest.raises(RuntimeError, match="closed"):
                log.Call(Submit)

        finally:
            release.set()

        assert future.result(timeout=5) == "confirmed", "Shutdown obscured an already completed operation."
        closing.result(timeout=5)

    assert effects == ["submitted"], "An admitted operation was replayed during shutdown."
    assert path.read_text() == console.getvalue() and "Request completed" in path.read_text(), "Final outcome was lost."


def test_CloseInsideCallDefersCleanup(tmp_path):
    """Reentrant closure must not deadlock or discard the enclosing receipt."""

    path = tmp_path / "reentrant.log"
    log = Diagnostics(Settings(log_file=path), stream=StringIO())

    def Submit():
        """Request shutdown while returning a successful request outcome."""

        log.Close()

        return 42

    assert log.Call(Submit) == 42, "A reentrant close replaced the successful result."
    assert "Request completed" in path.read_text(), "A deferred shutdown lost the final record."
