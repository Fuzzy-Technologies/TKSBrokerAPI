"""Verify that malformed management commands never dispatch and uncertain writes are never replayed."""

import builtins
import logging
import os
import sys
from collections.abc import Callable, Mapping
from decimal import Decimal
from io import StringIO
from pathlib import Path
from typing import Any, TextIO

import pytest
import requests
from test_sandbox_accounts import (
    DETAIL,
    FIRST,
    LIST,
    LIVE_ID,
    LIVE_TOKEN,
    NAME,
    OPEN,
    SECOND,
    TOKEN,
    _Calls,
    _Directory,
    _Record,
)
from tinvest_fixtures import AccountList

from tksbrokerapi import TKSBrokerAPI as broker
from tksbrokerapi import UniLogger, _sandbox_cli

type Command = list[str] | dict[str, Any]
type RunFailure = Callable[[Command, int], str]

_OPEN = ["--open-account", "--account-name", NAME]
_PAY = ["--account-id", FIRST, "--pay-in", "1"]
_CLOSE = ["--account-id", FIRST, "--close-account", "--confirm-close"]
_CREDENTIALS = {"TKS_SANDBOX_TOKEN": TOKEN, "TKS_API_TOKEN": LIVE_TOKEN, "TKS_ACCOUNT_ID": LIVE_ID}
_PRIVATE = (*_CREDENTIALS.values(), FIRST, SECOND, NAME, DETAIL, "private-argument", "invalid-secret")
_ONE = {"currency": "rub", "units": "1", "nano": 0}
_POSITIONS = ("SandboxService/GetSandboxPositions", {"accountId": FIRST})
_PAYMENT = ("SandboxService/SandboxPayIn", {"accountId": FIRST, "amount": _ONE})
_CLOSURE = ("SandboxService/CloseSandboxAccount", {"accountId": FIRST})


def _Blocked(*args: object, **kwargs: object) -> None:
    """Never prompt, start a legacy client or initialize a client for invalid syntax."""

    pytest.fail("An invalid command reached a prompt, the catalogue or client startup")


@pytest.fixture
def run_failure(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str], caplog: pytest.LogCaptureFixture,
) -> RunFailure:
    """Capture the normal CLI entry point and its Python counterpart with verbose logging requested."""

    console = StringIO()
    invoke: Callable[..., int] = broker.Main
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(builtins, "input", _Blocked)
    monkeypatch.setattr(broker.TinkoffBrokerServer, "__init__", _Blocked)
    monkeypatch.setattr(UniLogger.streamHandler, "stream", console)

    for key, value in _CREDENTIALS.items():
        monkeypatch.setenv(key, value)

    def Run(command: Command, expected: int) -> str:
        """Check status, diagnostics, optional log file and unchanged process configuration."""

        if expected == 2:
            monkeypatch.setattr(broker.TInvest, "__init__", _Blocked)

        log = tmp_path / "command.log"
        before = {key: os.getenv(key) for key in _CREDENTIALS}

        if isinstance(command, list):
            args = ["tksbrokerapi", *command, "--more", "--verbosity", "10", "--log-file", str(log)]
            monkeypatch.setattr(sys, "argv", args)

            with pytest.raises(SystemExit) as stopped:
                invoke()

            status = stopped.value.code

        else:
            status = invoke(more=True, debug_level=10, log_file=str(log), **command)

        streams = capsys.readouterr()
        assert status == expected, "The command returned the wrong failure category"
        assert streams.err.startswith(f"{expected} "), "A caller needs the status and an actionable diagnostic on stderr"
        assert before == {key: os.getenv(key) for key in _CREDENTIALS}, "The command changed process configuration"
        assert not set(tmp_path.iterdir()) - {log}, "A failed mutation created a catalogue or report"
        diagnostics = streams.err + streams.out + caplog.text + console.getvalue()

        if log.exists():
            assert expected != 2, "Usage validation opened the requested log"
            diagnostics += log.read_text(encoding="utf-8")

        assert "Traceback" not in diagnostics, "Raw exception data reached the caller"
        assert all(marker not in diagnostics for marker in _PRIVATE), "Sensitive data escaped through CLI output"

        return streams.err

    return Run


@pytest.mark.parametrize("command", [
    _OPEN, _PAY, _CLOSE,
    ["--sandbox", "--pay-in", "1"],
    ["--sandbox", "--close-account", "--confirm-close"],
    ["--sandbox", "--close-account", "--account-id", FIRST],
    ["--sandbox", "--confirm-close"],
    ["--sandbox", "--account-name", NAME],
    ["--sandbox", "--accounts", "--confirm-close"],
    ["--sandbox", "--connectors", *_CLOSE],
    ["--sandbox", *_OPEN, "--confirm-close"],
    ["--sandbox", *_PAY, "--confirm-close"],
    ["--sandbox", *_CLOSE, "--account-name", NAME],
    ["--sandbox", *_PAY, "--account-name", NAME],
    ["--sandbox", *_OPEN, "--account-id", FIRST],
    ["--sandbox", "--open-account", "--account-name", ""],
    ["--sandbox", "--open-account", "--account-name", " private-argument"],
    ["--sandbox", "--open-account", "--account-name", "private-argument\nvalue"],
    ["--sandbox", "--open-account=private-argument"],
    ["--sandbox", *_OPEN, "private-argument"],
    ["--sandbox", *_PAY, "--account-id", SECOND],
    ["--sandbox", *_CLOSE, "--account-id=" + FIRST],
    ["--sandbox", *_OPEN, "--account-name", "private-argument"],
    ["--sandbox", *_OPEN, "--open-account"],
    ["--sandbox", *_PAY, "--pay-in=2"],
    ["--sandbox", *_CLOSE, "--close-account"],
    ["--sandbox", *_CLOSE, "--confirm-close"],
    ["--sandbox", *_PAY, "--sandbox"],
    ["--sandbox", *_CLOSE, "--token", TOKEN, "--token=" + LIVE_TOKEN],
    ["--sandb", *_PAY],
    ["--sandbox", "--open-acc", "--account-name", NAME],
    ["--sandbox", "--open-account", "--account-n", NAME],
    ["--sandbox", "--account-i", FIRST, "--pay-in", "1"],
    ["--sandbox", "--account-id", FIRST, "--pay-i", "1"],
    ["--sandbox", "--account-id", FIRST, "--pay", "private-argument"],
    ["--sandbox", "--open=private-argument"],
    ["--sandbox", "--op=private-argument"],
    ["--sandbox", "--pa=private-argument"],
    ["--sandbox", "--con=private-argument"],
    ["--sandbox", "--close=private-argument"],
    ["--sandbox", "--account-id", FIRST, "--close-acc", "--confirm-close"],
    ["--sandbox", "--account-id", FIRST, "--close-account", "--confirm-cl"],
    ["--sandbox", *_OPEN, "--pay-in", "1"],
    ["--sandbox", *_CLOSE, "--pay-in", "1"],
    ["--sandbox", *_CLOSE, "--open-account"],
    ["overview", "offline.json", "--sandbox", *_CLOSE, "--token", TOKEN],
])
def test_RejectInvalidInvocation(run_failure: RunFailure, command: list[str]) -> None:
    """Require a single fully spelled, explicitly authorized sandbox action."""

    run_failure(command, 2)


@pytest.mark.parametrize("action", [
    ["--buy"], ["--sell", "1"], ["--trade", "Buy"], ["--order", "Buy", "Limit", "1", "100"],
    ["--buy-limit", "1", "100"], ["--sell-stop", "1", "100"], ["--cancel-orders", "private-argument"],
    ["--close-all"], ["--close-trade"], ["--close-trades", "DEMO"], ["--close-order", "private-argument"],
    ["--overview"], ["-o"], ["--overview-orders"], ["--accounts"], ["-a"], ["--limits"], ["--deals"],
    ["--search", "DEMO"], ["--list"], ["--price"], ["--history"], ["-hu", "DEMO"],
])
def test_RejectCompetingActions(run_failure: RunFailure, action: list[str]) -> None:
    """A competing report, scheduler or trade must not take precedence over closure."""

    run_failure(["--sandbox", *action, *_CLOSE], 2)


@pytest.mark.parametrize("amount", [
    "", " ", "-1", "0", "-0", "NaN", "sNaN", "Infinity", "1.0000000001", "30000000.000000001",
    "1e999999", "private-argument",
])
def test_InvalidAmountBeforeClient(run_failure: RunFailure, amount: str) -> None:
    """The CLI must reject invalid payment amounts before any broker setup."""

    run_failure(["--sandbox", "--account-id", FIRST, "--pay-in", amount], 2)


@pytest.mark.parametrize("identifier", ["", " ", " " + FIRST, FIRST + " ", FIRST + "\nvalue"])
def test_RejectInvalidExplicitId(run_failure: RunFailure, identifier: str) -> None:
    """A configured process ID cannot repair a malformed explicit selector."""

    run_failure(["--sandbox", "--account-id", identifier, "--close-account", "--confirm-close"], 2)


@pytest.mark.parametrize("options", [
    {"open_account": True, "sandbox": False},
    {"open_account": True, "sandbox": 1},
    {"open_account": True, "account_id": FIRST},
    {"open_account": True, "account_name": " "},
    {"open_account": True, "confirm_close": True},
    {"pay_in": "1"},
    {"pay_in": True, "account_id": FIRST},
    {"pay_in": 1.0, "account_id": FIRST},
    {"pay_in": Decimal("NaN"), "account_id": FIRST},
    {"pay_in": Decimal(-1), "account_id": FIRST},
    {"pay_in": "1", "account_id": FIRST, "account_name": NAME},
    {"close_account": True, "confirm_close": True},
    {"close_account": True, "account_id": FIRST},
    {"close_account": True, "account_id": FIRST, "confirm_close": "false"},
    {"close_account": True, "account_id": FIRST, "confirm_close": True, "buy": []},
    {"close_account": True, "account_id": FIRST, "confirm_close": True, "overview": True},
    {"open_account": True, "account": True},
    {"open_account": True, "pay_in": "1", "account_id": FIRST},
])
def test_KeywordValidation(run_failure: RunFailure, options: dict[str, Any]) -> None:
    """Python callers get a status instead of process termination or string coercion."""

    run_failure({"sandbox": True, **options}, 2)


@pytest.mark.parametrize("defaults", [
    {"open_account": False},
    {"open_account": None},
    {"account_name": None, "pay_in": None},
    {"close_account": False, "confirm_close": False},
    {
        "open_account": False,
        "account_name": None,
        "pay_in": None,
        "close_account": False,
        "confirm_close": False,
    },
])
def test_InactiveKeywordDefaultsRemainLegacy(
    defaults: dict[str, object],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Generic keyword option maps must not opt in to sandbox management."""

    calls = []

    def Dispatch(args: object) -> int:
        """Record the ordinary legacy dispatch without starting a client."""

        calls.append(args)

        return 0

    monkeypatch.setattr(broker, "_RunLegacyCommand", Dispatch)
    assert broker.Main(account=True, **defaults) == 0
    assert len(calls) == 1, "Inactive defaults selected the sandbox manager"


@pytest.mark.parametrize("credential", [None, "", "  ", "invalid-secret\nheader"])
@pytest.mark.parametrize("action", [_OPEN, _PAY, _CLOSE])
def test_RejectMissingSandboxToken(
    monkeypatch: pytest.MonkeyPatch, run_failure: RunFailure, credential: str | None, action: list[str],
) -> None:
    """A live token never authorizes the first sandbox request."""

    if credential is None:
        monkeypatch.delenv("TKS_SANDBOX_TOKEN")

    else:
        monkeypatch.setenv("TKS_SANDBOX_TOKEN", credential)

    captured = _Record(monkeypatch)
    error = run_failure(["--sandbox", *action], 5)
    assert "TKS_SANDBOX_TOKEN" in error, "Credential errors must identify the selected source"
    assert not captured, "A bad token reached account discovery"


@pytest.mark.parametrize("command", [
    ["--sandbox", *_OPEN, "--token", ""],
    ["--sandbox", *_PAY, "--token", "   "],
    ["--sandbox", *_CLOSE, "--token", "invalid-secret\nvalue"],
    {"sandbox": True, "open_account": True, "token": ""},
    {"sandbox": True, "pay_in": "1", "account_id": FIRST, "environ": {}},
    {"sandbox": True, "close_account": True, "confirm_close": True, "account_id": FIRST, "environ": {}},
])
def test_RejectInvalidCredentialOverride(
    monkeypatch: pytest.MonkeyPatch, run_failure: RunFailure, command: Command,
) -> None:
    """An explicit invalid credential or empty mapping cannot use a valid ambient token."""

    captured = _Record(monkeypatch)
    error = run_failure(command, 5)

    if isinstance(command, dict) and "environ" in command:
        assert "TKS_SANDBOX_TOKEN" in error, "Empty mapping did not suppress process credentials"

    assert not captured, "An explicit invalid credential fell back to the environment"


@pytest.mark.parametrize(("directory", "status"), [
    (None, 61), (401, 65), (403, 65), (429, 69), (503, 71),
    (_Directory(SECOND), 6), (AccountList(FIRST), 6), (_Directory(FIRST, FIRST), 68),
    (_Directory(FIRST, status="ACCOUNT_STATUS_CLOSED"), 6), ({"message": DETAIL}, 68),
])
@pytest.mark.parametrize("action", [_PAY, _CLOSE])
def test_FailedVerificationIsNotBrokerRejection(
    monkeypatch: pytest.MonkeyPatch, run_failure: RunFailure, directory: object, action: list[str], status: int,
) -> None:
    """Verify permission before the first mutation and keep directory errors distinct from write errors."""

    captured = _Record(monkeypatch, directory)
    run_failure(["--sandbox", *action], status)
    assert _Calls(captured) == [LIST], "An unverified ID triggered a mutation or instrument lookup"


@pytest.mark.parametrize("keyword", [False, True])
@pytest.mark.parametrize("action", ["open", "pay", "close"])
@pytest.mark.parametrize(("reply", "status"), [
    (400, 63), (401, 65), (403, 65), (429, 69), (408, 64), (503, 64), (None, 64), ({"message": DETAIL}, 64),
])
def test_ProviderFailures(
    monkeypatch: pytest.MonkeyPatch, run_failure: RunFailure, keyword: bool, action: str, reply: object, status: int,
) -> None:
    """A refusal is final. Lost or malformed receipts permit only the scoped read-only reconciliation."""

    before = _Directory(FIRST, SECOND)
    responses = [before, reply]
    flags = _OPEN
    options: dict[str, Any] = {"open_account": True, "account_name": NAME}
    expected: list[tuple[str, Mapping[str, object]]] = [LIST, OPEN]

    if action == "pay":
        flags = _PAY
        options = {"account_id": FIRST, "pay_in": Decimal(1)}
        responses.insert(1, {"accountId": FIRST, "money": []})
        expected = [LIST, _POSITIONS, _PAYMENT]

        if status == 64:
            responses.append({"accountId": FIRST, "money": [_ONE]})
            expected.append(_POSITIONS)

    elif action == "close":
        flags = _CLOSE
        options = {"account_id": FIRST, "close_account": True, "confirm_close": True}
        expected = [LIST, _CLOSURE]

        if status == 64:
            responses.append(_Directory(SECOND))
            expected.append(LIST)

    captured = _Record(monkeypatch, *responses)
    command: Command = {"sandbox": True, **options} if keyword else ["--sandbox", *flags]
    error = run_failure(command, status)
    symbols = {63: "BROKER_REJECTED", 64: "CONNECTOR_WRITE_UNRESOLVED", 65: "BROKER_ACCESS_DENIED", 69: "BROKER_RATE_LIMITED"}
    assert symbols[status] in error, "Unsafe or ambiguous provider diagnostic"
    assert _Calls(captured) == expected, "A failed mutation was replayed or followed by an unrelated operation"


@pytest.mark.parametrize(("timeout_at", "status"), [(1, 67), (2, 64), (3, 64)])
def test_SandboxTimeoutByDispatchPhase(
    monkeypatch: pytest.MonkeyPatch, run_failure: RunFailure, timeout_at: int, status: int,
) -> None:
    """The same HTTP timeout blocks a preflight or leaves the single submitted open unresolved."""

    _Record(monkeypatch, _Directory(), {"accountId": FIRST})
    send = requests.adapters.HTTPAdapter.send
    attempts: list[requests.PreparedRequest] = []

    def Send(adapter: requests.adapters.HTTPAdapter, request: requests.PreparedRequest, **options: Any) -> requests.Response:
        """Interrupt exactly one call at the HTTP adapter without sending any traffic."""

        attempts.append(request)

        if len(attempts) == timeout_at:
            raise requests.Timeout(DETAIL, request=request)

        return send(adapter, request, **options)

    monkeypatch.setattr(requests.adapters.HTTPAdapter, "send", Send)
    error = run_failure(["--sandbox", *_OPEN], status)
    assert ("CONNECTOR_TIMEOUT" if timeout_at == 1 else "CONNECTOR_WRITE_UNRESOLVED") in error
    assert _Calls(attempts) == [LIST, OPEN, LIST][:timeout_at]


@pytest.mark.parametrize("cleanup", ["client", "log"])
@pytest.mark.parametrize(("reply", "status", "symbol"), [
    ({}, 0, "OK"), (400, 63, "BROKER_REJECTED"), (403, 65, "BROKER_ACCESS_DENIED"),
    (429, 69, "BROKER_RATE_LIMITED"), (None, 64, "CONNECTOR_WRITE_UNRESOLVED"),
])
def test_LocalCleanupPreservesCloseOutcome(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    cleanup: str, reply: object, status: int, symbol: str,
) -> None:
    """Keep the original broker outcome and report a log flush failure after a confirmed write."""

    monkeypatch.chdir(tmp_path)
    responses = [_Directory(FIRST), reply]

    if status in (0, 64):
        responses.append(_Directory())

    captured = _Record(monkeypatch, *responses)
    monkeypatch.setattr(
        sys, "argv", ["tksbrokerapi", "--sandbox", *_CLOSE, "--token", TOKEN, "--log-file", "command.log"],
    )

    if cleanup == "client":
        release = requests.Session.close

        def Release(session: requests.Session) -> None:
            """Raise a local failure after the real HTTP session closes."""

            release(session)

            raise OSError(DETAIL)

        monkeypatch.setattr(requests.Session, "close", Release)

    else:
        disable = UniLogger.DisableLogger

        def Flush() -> None:
            """Simulate a file error while flushing the requested log."""

            raise OSError(DETAIL)

        def Disable(handler: logging.Handler, parentHandler: logging.Logger) -> None:
            """Exercise the real log teardown and release the file even when the flush fails."""

            if not isinstance(handler, logging.FileHandler):
                disable(handler, parentHandler)

                return

            try:
                with monkeypatch.context() as patch:
                    patch.setattr(handler, "flush", Flush)
                    disable(handler, parentHandler)

            finally:
                disable(handler, parentHandler)

        monkeypatch.setattr(UniLogger, "DisableLogger", Disable)

    with pytest.raises(SystemExit) as stopped:
        broker.Main()

    output = capsys.readouterr()
    assert output.out == (f"Closed sandbox account {FIRST}\n" if status == 0 else "")

    if status == 0 and cleanup == "log":
        assert stopped.value.code == 9
        assert output.err.startswith("9 PLATFORM_IO_ERROR Sandbox action confirmed.")
        assert "Never repeat a write" in output.err

    else:
        assert stopped.value.code == status

        if status == 0:
            assert "Local client cleanup failed." in output.err

        else:
            assert output.err.startswith(f"{status} {symbol} ")

    if cleanup == "log":
        assert "Sandbox command log cleanup failed." in output.err

    assert all(value not in output.err for value in (FIRST, TOKEN, DETAIL, "Traceback"))
    assert _Calls(captured) == [LIST, _CLOSURE, *([LIST] if status in (0, 64) else [])]


@pytest.mark.parametrize("stream", ["stdout", "stderr"])
@pytest.mark.parametrize(("before", "warning"), [
    ([], "Balance change unverified."),
    ([_ONE], "Balance discrepancy."),
])
def test_PayInOutputFailurePreservesConfirmation(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str],
    stream: str, before: list[dict[str, str | int]], warning: str,
) -> None:
    """Report a confirmed deposit if writing its result or balance warning fails."""

    monkeypatch.chdir(tmp_path)
    balance = {"currency": "rub", "units": "3", "nano": 0}
    captured = _Record(
        monkeypatch, _Directory(FIRST), {"accountId": FIRST, "money": before},
        {"balance": balance}, {"accountId": FIRST, "money": [balance]},
    )
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", "--sandbox", *_PAY, "--token", TOKEN])

    def Print(message: str, *, file: TextIO | None = None, flush: bool = False) -> None:
        """Fail only the selected sandbox output and let the shared status reporter write stderr."""

        if (file is None and stream == "stdout") or (file is sys.stderr and stream == "stderr"):
            raise OSError(DETAIL)

        builtins.print(message, file=file, flush=flush)

    monkeypatch.setattr(_sandbox_cli, "print", Print, raising=False)

    with pytest.raises(SystemExit) as stopped:
        broker.Main()

    output = capsys.readouterr()
    assert stopped.value.code == 9
    assert output.out == ("" if stream == "stdout" else "3 RUB\n")
    assert output.err.startswith("9 PLATFORM_IO_ERROR Sandbox action confirmed.")
    assert "Never repeat a write" in output.err
    assert warning in output.err
    assert all(value not in output.err for value in (FIRST, TOKEN, DETAIL, "Traceback"))
    assert _Calls(captured) == [LIST, _POSITIONS, _PAYMENT, _POSITIONS]
