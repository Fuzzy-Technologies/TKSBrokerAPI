"""Verify credential isolation on the public Python and CLI paths with synthetic HTTP replies."""

import os
import sys
import traceback
from collections import defaultdict
from pathlib import Path
from unittest.mock import MagicMock, Mock

import pytest
import requests
from tinvest_fixtures import ACCOUNT, AccountList, Payload, Record

from instrument_cache_fixtures import WriteCatalogueCache
from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi.configuration import Authentication
from tksbrokerapi.connectors.contract import AccountRef, Environment, SessionConfig

_LIVE = "TKS_API_TOKEN"
_SANDBOX = "TKS_SANDBOX_TOKEN"
_VALUES = {_LIVE: "synthetic-live-481", _SANDBOX: "synthetic-sandbox-481"}
_PREFIX = "/rest/tinkoff.public.invest.api.contract.v1."
_MODES = [
    (True, _SANDBOX, "https://sandbox-invest-public-api.tbank.ru"),
    (False, _LIVE, "https://invest-public-api.tbank.ru"),
]


@pytest.fixture(autouse=True)
def _Isolate(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """Supply distinct credentials and a local catalogue for each mode."""

    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("TKS_ACCOUNT_ID", raising=False)
    monkeypatch.setenv("NETRC", str(tmp_path / "unused"))

    for name, value in _VALUES.items():
        monkeypatch.setenv(name, value)

    for cache in ("dump.json", "dump.sandbox.json"):
        WriteCatalogueCache(Path(cache), {"Shares": {"DEMO": {"ticker": "DEMO", "figi": "FIXTURE", "lot": 1}}}, sandbox="sandbox" in cache)


@pytest.fixture
def token_reads(monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """Observe process credential reads without replacing the process environment."""

    lookups: list[str] = []
    original = type(os.environ).__getitem__

    def Observe(mapping, key):
        """Track the names of the two token variables only."""

        if key in _VALUES:
            lookups.append(key)

        return original(mapping, key)

    monkeypatch.setattr(type(os.environ), "__getitem__", Observe)

    return lookups


def _Command(monkeypatch: pytest.MonkeyPatch, *args: str) -> object:
    """Run the actual argument parser and capture the process status."""

    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *args])

    with pytest.raises(SystemExit) as result:
        broker.Main()

    return result.value.code


def _CheckRequests(captured: list[requests.PreparedRequest], origin: str, token: str, *routes: str) -> None:
    """Check all dispatched requests including the one used for account discovery."""

    assert [r.url for r in captured] == [origin + _PREFIX + route for route in routes], "Wrong host or action"
    assert all(r.headers["Authorization"] == f"Bearer {token}" for r in captured), "Credential crossed scopes"
    captured.clear()


@pytest.mark.parametrize("both", [True, False])
def test_SwitchModesInProcess(
    both: bool, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture, token_reads: list[str],
) -> None:
    """Mode changes must leave the process intact and isolate each discovery and read."""

    captured = Record(monkeypatch, Payload("GetPortfolio"), directory=AccountList(ACCOUNT["accountId"]))
    directory = "UsersService/GetAccounts"

    for sandbox, key, origin in [*_MODES, _MODES[0]]:
        if not both:
            monkeypatch.setenv(key, _VALUES[key])
            monkeypatch.delenv(_LIVE if sandbox else _SANDBOX, raising=False)

        before = {name: os.getenv(name) for name in _VALUES}
        token_reads.clear()
        flags = ["--sandbox"] if sandbox else []
        assert _Command(monkeypatch, *flags, "--accounts") == 0, "CLI account listing failed"
        _CheckRequests(captured, origin, _VALUES[key], directory)
        legacy = broker.TinkoffBrokerServer(sandbox=True) if sandbox else broker.TinkoffBrokerServer()
        legacy.RequestAccounts()
        _CheckRequests(captured, origin, _VALUES[key], directory)

        with broker.TInvest(sandbox=sandbox) as client:
            client.ReadPortfolio()

        route = "SandboxService/GetSandboxPortfolio" if sandbox else "OperationsService/GetPortfolio"
        _CheckRequests(captured, origin, _VALUES[key], directory, route)
        assert set(token_reads) == {key}, "A client consulted the wrong variable"
        assert before == {name: os.getenv(name) for name in _VALUES}, "Mode switch changed process credentials"

    assert all(v not in caplog.text for v in _VALUES.values()), "Logged a process token"


@pytest.mark.parametrize(("sandbox", "key", "origin"), _MODES)
@pytest.mark.parametrize("override", [None, "synthetic-override-481"])
def test_InjectedMapping(
    sandbox: bool, key: str, origin: str, override: str | None, monkeypatch: pytest.MonkeyPatch, token_reads: list[str],
) -> None:
    """Both clients and the authentication provider honor the caller's mapping and explicit option."""

    source = {key: "synthetic-injected-481"}
    expected = override or source[key]
    captured = Record(monkeypatch, Payload("GetPortfolio"), directory=AccountList(ACCOUNT["accountId"]))
    assert broker.Main(account=True, token=override, sandbox=sandbox, environ=source) == 0, "Keyword command failed"
    _CheckRequests(captured, origin, expected, "UsersService/GetAccounts")
    legacy = broker.TinkoffBrokerServer(override, "demo", True, None, False, sandbox=sandbox, environ=source)
    legacy.RequestAccounts()
    _CheckRequests(captured, origin, expected, "UsersService/GetAccounts")

    with broker.TInvest(token=override, sandbox=sandbox, environ=source) as client:
        client.ReadPortfolio()

    route = "SandboxService/GetSandboxPortfolio" if sandbox else "OperationsService/GetPortfolio"
    _CheckRequests(captured, origin, expected, "UsersService/GetAccounts", route)
    mode = Environment.SANDBOX if sandbox else Environment.LIVE
    config = SessionConfig(AccountRef("t-invest", mode, "demo"), origin + "/rest")
    auth = Authentication.TInvest(config, token=override, environ=source)
    assert auth.Headers(config) == {"Authorization": f"Bearer {expected}"}, "Provider precedence differs"
    assert expected not in repr(config) + repr(auth) + repr(client) + repr(legacy), "Public repr exposed credentials"
    assert source == {key: "synthetic-injected-481"}, "Injected mapping changed"
    assert not token_reads, "Supplying a mapping still consulted the process"
    assert all(os.environ[k] == v for k, v in _VALUES.items()), "Process credentials changed"


@pytest.mark.parametrize("broken", [False, True])
def test_OptionalAccountLookupPreservesMapping(broken: bool, monkeypatch: pytest.MonkeyPatch) -> None:
    """Missing account IDs must neither invoke a default factory nor expose lookup failures."""

    captured = Record(monkeypatch, {})

    if broken:
        source = MagicMock(spec=dict)
        source.__contains__.return_value = True
        source.__getitem__.side_effect = RuntimeError("private-mapping")
        source.get.side_effect = RuntimeError("private-mapping")

        for constructor in (broker.TinkoffBrokerServer, broker.TInvest):
            with pytest.raises(RuntimeError, match="TKS_ACCOUNT_ID") as failure:
                constructor(sandbox=True, token=_VALUES[_SANDBOX], environ=source)

            assert failure.value.__context__ is None, "A mapping error survived in the exception chain"
            assert "private-mapping" not in "".join(traceback.format_exception(failure.value)), "Mapping text escaped"

    else:
        supplied = defaultdict(str, {_SANDBOX: _VALUES[_SANDBOX]})
        client = broker.TinkoffBrokerServer(sandbox=True, environ=supplied)
        assert supplied == {_SANDBOX: _VALUES[_SANDBOX]}, "Account lookup mutated the caller's mapping"
        assert client.accountId is None, "The mapping factory silently selected an account"

    assert not captured, "Optional account lookup dispatched a request"


@pytest.mark.parametrize("broken_log", [False, True])
def test_MissingCredentialPrecedesFileLogging(
    broken_log: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str],
) -> None:
    """A missing credential must stop the command even before opening an optional log."""

    captured = Record(monkeypatch, {})
    enable = Mock(side_effect=OSError("private-path") if broken_log else None)
    monkeypatch.setattr(broker.uLog, "EnableLogger", enable)
    status = broker.Main(sandbox=True, environ={}, account=True, log_file="fake/log")
    streams = capsys.readouterr()
    assert status == 5 and _SANDBOX in streams.err, "Log setup masked the required sandbox variable"
    enable.assert_not_called()
    assert not captured, "The command reached the broker before credential validation"


def test_ParsedLogCommandResolvesCredential(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """The real parser must not require the Python-only injected environment hook."""

    path = tmp_path / "parsed.log"
    monkeypatch.setattr(
        sys,
        "argv",
        ["tksbrokerapi", "--sandbox", "--log-file", str(path), "--accounts"],
    )
    dispatch = Mock(return_value=0)
    monkeypatch.setattr(broker, "_RunLegacyCommand", dispatch)

    with pytest.raises(SystemExit) as result:
        broker.Main()

    assert result.value.code == 0, "A parsed command failed before dispatch"
    assert path.is_file(), "The requested diagnostic log was not opened"
    dispatch.assert_called_once()


@pytest.mark.parametrize(("sandbox", "key", "origin"), _MODES)
def test_EmptyMappingSuppressesProcess(sandbox: bool, key: str, origin: str, monkeypatch: pytest.MonkeyPatch) -> None:
    """An explicitly empty mapping overrides a populated environment at every boundary."""

    captured = Record(monkeypatch, {})
    mode = Environment.SANDBOX if sandbox else Environment.LIVE
    config = SessionConfig(AccountRef("t-invest", mode, "demo"), origin + "/rest")

    with pytest.raises(RuntimeError, match=key):
        Authentication.TInvest(config, environ={}).Headers(config)

    with pytest.raises(RuntimeError, match=key):
        broker.TinkoffBrokerServer(sandbox=sandbox, environ={})

    with pytest.raises(RuntimeError, match=key), broker.TInvest(sandbox=sandbox, environ={}):
        pytest.fail("The facade silently used a process credential")

    assert not captured, "Missing credentials reached the transport"


@pytest.mark.parametrize(("sandbox", "key"), [(True, _SANDBOX), (False, _LIVE)])
@pytest.mark.parametrize(("value", "other"), [
    (None, False), (None, True), ("", True), ("   ", True), ("private-invalid\r\nheader", True),
])
def test_AbsentOrInvalidEnvironment(
    sandbox: bool, key: str, value: str | None, other: bool, monkeypatch: pytest.MonkeyPatch, tmp_path: Path,
    capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
) -> None:
    """The other mode cannot authorize the first request or start a schedule."""

    if value is None:
        monkeypatch.delenv(key)

    else:
        monkeypatch.setenv(key, value)

    if not other:
        monkeypatch.delenv(_LIVE if sandbox else _SANDBOX)

    captured = Record(monkeypatch, {})
    clock = Mock(side_effect=KeyboardInterrupt)
    monkeypatch.setattr(broker.pycron, "is_now", clock)
    output = tmp_path / "worker-output"

    with pytest.raises(RuntimeError, match=key) as legacy:
        broker.TinkoffBrokerServer(token=None, sandbox=sandbox, useCache=False)

    with pytest.raises(RuntimeError, match=key) as facade, broker.TInvest(token=None, sandbox=sandbox):
        pytest.fail("A missing credential opened a session")

    with pytest.raises(RuntimeError, match=key) as direct:
        broker.HistoryAutoUpdater("DEMO", outputDir=str(output), sandbox=sandbox)

    flags = ["--sandbox"] if sandbox else []
    status = _Command(monkeypatch, *flags, "--history-auto-updater", "DEMO", "--output", str(output))
    assert status != 0, "Invalid process credentials returned a successful status"
    streams = capsys.readouterr()
    assert key in streams.err, "The CLI did not identify the missing or invalid variable"
    trace = "".join("".join(traceback.format_exception(error.value)) for error in (legacy, facade, direct))
    diagnostics = streams.out + streams.err + caplog.text + trace
    assert all(marker not in diagnostics for marker in (*_VALUES.values(), "private-invalid")), "Secret in diagnostics"
    assert not captured and not output.exists(), "Invalid credentials reached network or scheduler setup"
    clock.assert_not_called()


@pytest.mark.parametrize("value", ["", "  ", "private-invalid\nvalue"])
def test_InvalidOverridesAreFinal(
    value: str, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
) -> None:
    """An invalid explicit token must never activate the valid sandbox process token."""

    captured = Record(monkeypatch, {"accounts": []})

    with pytest.raises(RuntimeError) as error:
        broker.TinkoffBrokerServer(value, sandbox=True)

    assert _Command(monkeypatch, "--sandbox", "--token", value, "--accounts") != 0, "Invalid explicit token succeeded"
    streams = capsys.readouterr()
    diagnostics = streams.out + streams.err + caplog.text + "".join(traceback.format_exception(error.value))
    assert "private-invalid" not in diagnostics, "Explicit token leaked into failure output"
    assert not captured, "Invalid override silently activated the environment"


@pytest.mark.parametrize(("sandbox", "key", "origin"), _MODES)
@pytest.mark.parametrize("source", ["process", "explicit", "mapping"])
def test_HistoryWorker(
    sandbox: bool, key: str, origin: str, source: str, monkeypatch: pytest.MonkeyPatch, token_reads: list[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Run one scheduler iteration and inspect the real worker's prepared candle request."""

    captured = Record(monkeypatch, {"candles": []})
    worker = Mock(wraps=broker._HistoryAutoUpdaterWrapper)
    monkeypatch.setattr(broker, "_HistoryAutoUpdaterWrapper", worker)
    monkeypatch.setattr(broker.pycron, "is_now", lambda schedule: True)
    monkeypatch.setattr(broker, "sleep", Mock(side_effect=KeyboardInterrupt))
    token = _VALUES[key] if source == "process" else "synthetic-worker-481"

    if source == "mapping":
        broker.HistoryAutoUpdater("DEMO", sandbox=sandbox, environ={key: token})

    else:
        flags = ["--sandbox"] if sandbox else []

        if source == "explicit":
            flags.extend(["--token", token])

        assert _Command(monkeypatch, *flags, "--history-auto-updater", "DEMO") == 0, "Updater failed"

    _CheckRequests(captured, origin, token, "MarketDataService/GetCandles")
    assert token_reads == ([key] if source == "process" else []), "The worker re-read the process credentials"
    worker.assert_called_once()
    diagnostics = repr(worker.call_args) + caplog.text
    assert all(v not in diagnostics for v in (token, *_VALUES.values())), "A job or its log exposed credentials"


@pytest.mark.parametrize("option", ["--help", "--version"])
def test_OfflineCommandsSkipTokenLookup(monkeypatch: pytest.MonkeyPatch, option: str, token_reads: list[str]) -> None:
    """Offline commands must not even consult the token variables."""

    assert _Command(monkeypatch, "--sandbox", option) == 0, "Offline command failed"
    assert not token_reads, "An offline operation read credentials"
