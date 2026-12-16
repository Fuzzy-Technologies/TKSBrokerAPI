"""Exercise the read-only shell with a synthetic backend and no terminal."""

from collections.abc import Callable, Mapping
from datetime import UTC, datetime
from threading import Event, Thread
from time import monotonic, sleep

import pytest

from tksbrokerapi.account_aliases import AccountAlias, AccountAliases
from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
)
from tksbrokerapi.command_registry import (
    CommandAccess,
    CommandOutcome,
    CommandSpec,
    InvalidCommand,
    OutcomeStatus,
    ParameterSpec,
    ParameterType,
    QueryCommandRegistry,
)
from tksbrokerapi.connectors.contract import AccountRef, Capability, Environment
from tksbrokerapi.projections import Projection
from tksbrokerapi.shell_session import ShellSession


def test_ExtendQueryRegistryOnlyWithReads() -> None:
    """Check symbol validation on both parsing and invocation and keep old aliases."""

    def Lookup(arguments: Mapping[str, object]) -> Projection:
        """Return one normalized request for independent inspection."""

        return Projection("lookup", arguments)

    parameter = ParameterSpec("symbol", ParameterType.SYMBOL, True, "Exact symbol.")
    spec = CommandSpec("lookup", (), (parameter,), Capability.INSTRUMENTS, CommandAccess.READ, "Lookup.", "lookup")
    registry = QueryCommandRegistry(
        lambda: Projection("overview", {}), lambda days: Projection("deals", {"days": days}),
        extra_reads=((spec, Lookup),),
    )
    invocation = registry.Parse(("lookup", "BRK.B"))
    assert registry.Invoke(invocation, (Capability.INSTRUMENTS,)).data == {"symbol": "BRK.B"}
    assert registry.Parse(("-d", "30")).arguments == {"days": 30}
    assert registry.Parse(("-o",)).spec.name == "overview"

    for token in ("", "A\nB", "a" * 65, "--buy", "1 2", "X;Y"):
        with pytest.raises(InvalidCommand):
            registry.Parse(("lookup", token))

    object.__setattr__(invocation, "arguments", {"symbol": "untrusted\nrecord"})

    with pytest.raises(ValueError):
        registry.Invoke(invocation, (Capability.INSTRUMENTS,))

    trade = CommandSpec("trade", (), (), Capability.EXECUTION, CommandAccess.TRADE, "Trade.", "lookup")

    with pytest.raises(ValueError, match="only accepts read"):
        QueryCommandRegistry(
            lambda: Projection("overview", {}), lambda _: Projection("deals", {}), extra_reads=((trade, Lookup),),
        )


_ENV = Environment.SANDBOX
_FIRST = "SENSITIVE-101"
_SECOND = "SENSITIVE-202"


def _Account(key: str, provider: str = "fixture", environment: Environment = _ENV) -> AccountRef:
    """Return one opaque identity with an explicit scope."""

    return AccountRef(provider, environment, key)


class _Backend:
    """Record all provider interactions, including unauthorized calls."""

    def __init__(
        self, provider: str, environment: Environment, entries: tuple[DirectoryEntry, ...], complete: bool,
    ) -> None:
        """Expose a synthetic token-visible directory without loading any catalogue."""

        self.provider = provider
        self.environment = environment
        self.commands = frozenset(("overview", "deals", "search", "info", "depth", "calendar", "buy"))
        self.directory = AccountDirectory(
            provider, environment, entries, datetime(2026, 12, 16, tzinfo=UTC), complete, "recording",
        )
        self.closed = self.discovery = self.writes = 0
        self.calls: list[tuple[str, dict[str, object], AccountRef | None]] = []
        self.before_return: Callable[[], None] | None = None

    def Discover(self) -> AccountDirectory:
        """Count directory requests independently from account reads."""

        self.discovery += 1

        return self.directory

    def Read(self, command: str, arguments: Mapping[str, object], account: AccountRef | None) -> Projection:
        """Expose synthetic values only and allow a deterministic mid-read interruption."""

        assert not self.closed
        self.calls.append((command, dict(arguments), account))

        if command == "buy":
            self.writes += 1

        interrupt, self.before_return = self.before_return, None

        if interrupt is not None:
            interrupt()

        if command == "orders":
            return Projection(command, {"rows": ({"order_id": "private-key", "lots": 2},)})

        if command == "stops":
            return Projection(command, {"rows": ()})

        return Projection(command, arguments if command == "order-state" else {"received": arguments})

    def Close(self) -> None:
        """Count close attempts, including duplicates."""

        self.closed += 1


class _Factory:
    """Supply one recording backend per explicit, lazy credential scope."""

    def __init__(self, *ids: str, complete: bool = True) -> None:
        """Keep selected rows and discovery completeness under caller control."""

        self.ids = ids
        self.complete = complete
        self.backends: list[_Backend] = []

    def Open(self, provider: str, environment: Environment) -> _Backend:
        """Offer both full and read-only accounts alongside unusable rows."""

        entries = (
            DirectoryEntry(_Account("closed", provider, environment), False, AccountAccess.FULL),
            DirectoryEntry(_Account("denied", provider, environment), True, AccountAccess.NONE),
            *(
                DirectoryEntry(
                    _Account(key, provider, environment), True,
                    AccountAccess.READ_ONLY if index else AccountAccess.FULL, "Hidden name",
                )
                for index, key in enumerate(self.ids)
            ),
        )
        client = _Backend(provider, environment, entries, self.complete)
        self.backends.append(client)

        return client


def test_InspectOrdersAcrossShellInputs() -> None:
    """Canonical commands, shortcuts and recalled aliases share read-only admission."""

    factory = _Factory(_FIRST)
    shell = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert shell.Execute("orders").status is OutcomeStatus.UNAVAILABLE
    backend = factory.backends[0]
    assert not backend.calls and not backend.discovery
    backend.commands |= {"orders", "stops", "order-state", "cancel"}
    orders = shell.Execute("open-orders")
    assert orders.result is not None and "private-key" not in repr(orders)
    rows = orders.result.data["rows"]
    assert isinstance(rows, tuple) and len(rows) == 1
    ref = rows[0]["order_ref"]
    assert shell.Execute("state " + ref).result == Projection("order-state", {"order_ref": ref})
    assert backend.calls[-1] == ("order-state", {"order_id": "private-key"}, _Account(_FIRST))
    assert shell.Execute("stop-orders").result == Projection("stops", {"rows": ()})

    # Even full token access and backend write support cannot authorize writes.
    for line in ("cancel " + ref, "buy", "sell", "--cancel", "state private-key", "orders --sell"):
        assert shell.Execute(line).status is OutcomeStatus.INVALID

    assert len(backend.calls) == 3 and not backend.writes

    # A refresh retires all prior references. Reusing the account does too.
    assert shell.Execute("orders").status is OutcomeStatus.OK
    assert shell.Execute("order-state " + ref).status is OutcomeStatus.UNAVAILABLE
    backend.before_return = lambda: shell.Switch(provider="other", environment=_ENV, account_id=_FIRST)
    assert shell.Execute("orders").status is OutcomeStatus.UNAVAILABLE
    assert backend.closed and not backend.writes
    assert shell.Execute("state " + ref).status is OutcomeStatus.UNAVAILABLE
    assert not factory.backends[-1].calls
    shell.Close()


def _Lines(*lines: str | BaseException) -> Callable[[str], str]:
    """Supply individual confirmed submissions, including interrupt and EOF events."""

    submissions = iter(lines)

    def Read(prompt: str) -> str:
        """Check every prompt for accidental account disclosure."""

        assert _FIRST not in prompt and _SECOND not in prompt and "Hidden name" not in prompt
        line = next(submissions)

        if isinstance(line, BaseException):
            raise line

        return line

    return Read


def test_OneLazyReadOnlyTranscript() -> None:
    """Compare every query against independent projections and one set of calls."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    output: list[str] = []
    actual: list[Projection] = []

    def Render(outcome: CommandOutcome) -> str:
        """Check the structured result before presentation."""

        assert outcome.status is OutcomeStatus.OK and outcome.result is not None
        actual.append(outcome.result)

        return outcome.result.name

    assert not factory.backends and len(host.Commands()) == 9 and "account unresolved" in host.Prompt()
    host.Run(
        _Lines("help", "overview", "search GAZP", "info GAZP", "depth GAZP", "deals 30", "calendar", "-o", "exit"),
        output.append, Render,
    )
    host.Close()
    client, = factory.backends
    account = _Account(_FIRST)
    expected = [
        ("overview", {}, account), ("search", {"symbol": "GAZP"}, None), ("info", {"symbol": "GAZP"}, None),
        ("depth", {"symbol": "GAZP"}, None), ("deals", {"days": 30}, account),
        ("calendar", {}, account), ("overview", {}, account),
    ]
    assert client.calls == expected, "The transcript lost scope or issued an unexpected request"
    assert actual == [Projection(name, {"received": arguments}) for name, arguments, _ in expected]
    assert (client.discovery, client.closed, client.writes) == (1, 1, 0)
    assert sum("Auto-selected" in text for text in output) == 1
    assert "***101" in output[1] and _FIRST not in repr(output)
    assert host.Execute("overview").status is OutcomeStatus.UNAVAILABLE


@pytest.mark.parametrize("line", [
    "buy", "--buy", "cancel", "sell", "--accounts", "overview\ncalendar", "overview\r", "deals 0",
    "depth A B", "search --buy", "info \"GAZP", "calendar ; exit", "\x1b[200~overview\x1b[201~",
])
def test_InvalidOrUnframedInputIsInert(line: str) -> None:
    """Prove invalid commands cannot even initialize a connection."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute(line).status is OutcomeStatus.INVALID
    host.Run(_Lines("help", EOFError()), lambda _: None, lambda _: "unexpected")
    assert not factory.backends, "Local help and rejected input must not acquire credentials"


@pytest.mark.parametrize("answer", ["", "Q", "q", "0", "03", " 2", "id:closed", "id:denied", "id:missing", "Hidden name"])
def test_CancelAndRetrySnapshot(answer: str) -> None:
    """Bind a displayed row despite mutation of the caller's original directory."""

    factory = _Factory(_FIRST, _SECOND)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("overview", choose=_Lines(answer)).status is OutcomeStatus.UNAVAILABLE
    client, = factory.backends
    assert not client.calls
    object.__setattr__(client.directory.entries[-1].account, "account_id", "foreign")
    assert host.Execute("-d 6", choose=_Lines("2")).status is OutcomeStatus.OK
    assert client.discovery == 1 and client.calls == [("deals", {"days": 6}, _Account(_SECOND))]
    assert "***202 | token read_only | READ ONLY" in host.Prompt()
    host.Close()


def test_ExplicitIdAndEnvironmentChanges() -> None:
    """Keep operator choices out of subsequent credentials and reset instrument state."""

    factory = _Factory(_FIRST, _SECOND)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("depth GAZP").status is OutcomeStatus.OK
    assert "GAZP" in host.Prompt() and factory.backends[0].discovery == 0
    assert host.Execute("overview", choose=_Lines("id:" + _FIRST)).status is OutcomeStatus.OK
    assert "***101 | token full | READ ONLY" in host.Prompt()
    host.Switch(provider="fixture", environment=_ENV)
    assert "GAZP" not in host.Prompt() and "account unresolved" in host.Prompt()
    assert factory.backends[0].closed == 1
    assert host.Execute("overview").status is OutcomeStatus.UNAVAILABLE
    assert not factory.backends[1].calls
    host.Switch(provider="other", environment=Environment.LIVE, account_id=_FIRST)
    assert host.Execute("overview").status is OutcomeStatus.OK
    assert factory.backends[2].calls[0][2] == _Account(_FIRST, "other", Environment.LIVE)
    host.Close()
    assert all(backend.closed == 1 for backend in factory.backends)


@pytest.mark.parametrize(("keys", "complete", "key"), [
    ((), True, None), ((_FIRST,), False, None), ((_FIRST, _FIRST), True, None),
    ((_FIRST,), True, _SECOND), ((_FIRST,), True, "denied"), ((_FIRST,), True, "closed"),
])
def test_NoImplicitFallback(keys: tuple[str, ...], complete: bool, key: str | None) -> None:
    """Reuse an unsuccessful directory decision yet allow independent reads."""

    factory = _Factory(*keys, complete=complete)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV, account_id=key)

    for name in ("overview", "calendar"):
        assert host.Execute(name).status is OutcomeStatus.UNAVAILABLE

    client, = factory.backends
    assert client.discovery == 1 and not client.calls
    assert host.Execute("info GAZP").status is OutcomeStatus.OK
    host.Close()


def test_AliasCannotGrantAccessOrSelectEnvironment() -> None:
    """Check reused aliases, changed providers and a stale mapping beside a sole account."""

    aliases = AccountAliases((
        AccountAlias("Income", _Account(_FIRST)),
        AccountAlias("Income", _Account(_SECOND, environment=Environment.LIVE)),
        AccountAlias("Income", _Account("foreign", provider="other")),
    ))
    factory = _Factory(_FIRST, _SECOND)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV, alias="Income", aliases=aliases)
    assert host.Execute("overview").status is OutcomeStatus.OK
    assert factory.backends[0].calls[0][2] == _Account(_FIRST)
    host.Switch(provider="fixture", environment=Environment.LIVE, alias="Income")
    assert host.Execute("overview").status is OutcomeStatus.OK
    assert factory.backends[1].calls[0][2] == _Account(_SECOND, environment=Environment.LIVE)
    factory.ids = (_FIRST,)

    for alias in ("Income", "Unknown"):
        host.Switch(provider="other", environment=_ENV, alias=alias)
        assert host.Execute("overview").status is OutcomeStatus.UNAVAILABLE
        assert factory.backends[-1].calls == []

    host.Close()


def test_DiscardPendingSelectionAndLateResponses() -> None:
    """Retirement takes effect immediately even with the same provider and account ID."""

    factory = _Factory(_FIRST, _SECOND)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)

    def Select(prompt: str) -> str:
        """Change credentials while the chooser still displays the old directory."""

        assert "***101" in prompt and "***202" in prompt
        host.Switch(provider="fixture", environment=_ENV, account_id=_SECOND)

        return "1"

    assert host.Execute("overview", choose=Select).status is OutcomeStatus.UNAVAILABLE
    assert not factory.backends[0].calls and factory.backends[0].closed == 1
    assert host.Execute("overview").status is OutcomeStatus.OK
    current = factory.backends[1]

    def Retire() -> None:
        """Invalidate an unfinished read and reject reentrant dispatch."""

        host.Switch(provider="other", environment=_ENV, account_id=_SECOND)
        assert current.closed == 0
        assert host.Execute("overview").status is OutcomeStatus.UNAVAILABLE

    current.before_return = Retire
    result = host.Execute("depth GAZP")
    assert result.status is OutcomeStatus.UNAVAILABLE and result.result is None
    assert current.closed == 1 and "GAZP" not in host.Prompt()
    assert host.Execute("overview").status is OutcomeStatus.OK
    assert factory.backends[-1].calls == [("overview", {}, _Account(_SECOND, "other"))]
    host.Close()


def test_InterruptionAndMissingCapability() -> None:
    """A cancelled synchronous read stays single-shot and allows the next command."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("info GAZP").status is OutcomeStatus.OK
    client, = factory.backends
    client.commands = frozenset(("overview", "buy"))
    assert host.Execute("deals 1").status is OutcomeStatus.UNAVAILABLE
    assert host.Execute("buy").status is OutcomeStatus.INVALID
    assert client.discovery == client.writes == 0

    def Interrupt() -> None:
        """Simulate a Ctrl+C arriving inside a connector call."""

        raise KeyboardInterrupt

    client.before_return = Interrupt
    output: list[str] = []
    host.Run(
        _Lines("overview", KeyboardInterrupt(), "overview", EOFError()), output.append,
        lambda result: result.status.value,
    )
    assert output[-3:] == ["unavailable", "Cancelled.", "ok"]
    assert client.closed == 1 and client.discovery == 1 and len(client.calls) == 3


def test_FactoryFailureStaysLocal() -> None:
    """Missing credentials cannot force fallback to another route or disclose provider text."""

    attempts = []

    def Missing(provider: str, environment: Environment) -> _Backend:
        """Raise an exception whose original message must stay private."""

        attempts.append((provider, environment))
        raise PermissionError("PRIVATE")

    host = ShellSession(Missing, provider="fixture", environment=_ENV)
    messages: list[str] = []
    host.Run(
        _Lines("overview", "help", "use other LIVE", "account reset", "calendar", "exit"),
        messages.append, lambda outcome: str(outcome.error),
    )
    assert attempts == [("fixture", _ENV), ("other", Environment.LIVE)]
    assert "PRIVATE" not in repr(messages)


def test_UnexpectedBackendScopeAndMidReadDrift() -> None:
    """Refuse a mismatched client before discovery and a changed route after dispatch."""

    factory = _Factory(_FIRST)

    def Wrong(provider: str, environment: Environment) -> _Backend:
        """Simulate a factory silently choosing a different provider."""

        return factory.Open("other", environment)

    host = ShellSession(Wrong, provider="fixture", environment=_ENV)
    assert host.Execute("overview").status is OutcomeStatus.UNAVAILABLE
    assert not factory.backends[0].calls and factory.backends[0].discovery == 0
    host.Close()
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("overview").status is OutcomeStatus.OK
    client = factory.backends[-1]

    def Drift() -> None:
        """Change the endpoint scope before the result becomes visible."""

        client.environment = Environment.LIVE

    client.before_return = Drift
    result = host.Execute("deals 30")
    assert result.status is OutcomeStatus.UNAVAILABLE and result.result is None
    host.Close()


def test_EOFWhileChoosingAndDuringBackendRead() -> None:
    """Operator EOF exits once, whereas an incomplete provider read leaves the shell usable."""

    factory = _Factory(_FIRST, _SECOND)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    host.Run(_Lines("overview", EOFError()), lambda _: None, lambda _: "unexpected")
    client, = factory.backends
    assert client.closed == 1 and not client.calls
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("info GAZP").status is OutcomeStatus.OK

    def UnexpectedEOF() -> None:
        """Provider messages must not become operator diagnostics."""

        raise EOFError("PRIVATE")

    factory.backends[-1].before_return = UnexpectedEOF
    outcome = host.Execute("info GAZP")
    assert outcome.status is OutcomeStatus.FAILED and "PRIVATE" not in repr(outcome)
    assert host.Execute("info GAZP").status is OutcomeStatus.OK
    host.Close()


def test_RefreshDuringNoticeAndRender() -> None:
    """Callbacks cannot authorize a stale first read or publish an old projection."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)

    def Refresh(text: str) -> None:
        """Rotate the credential without changing the displayed route."""

        host.Switch(provider="fixture", environment=_ENV)

    assert host.Execute("overview", notify=Refresh).status is OutcomeStatus.UNAVAILABLE
    assert not factory.backends[0].calls and factory.backends[0].closed == 1
    output: list[str] = []

    def ChangeView(result: CommandOutcome) -> str:
        """Simulate closing the active view during rendering."""

        host.Close()

        return "STALE"

    host.Run(_Lines("info GAZP"), output.append, ChangeView)
    assert output == [] and factory.backends[1].closed == 1


def test_SymbolGrammarMatchesCompletion() -> None:
    """Accept board-qualified completions and reject text beyond the editor limit."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("depth " + "A" * 33).status is OutcomeStatus.INVALID
    assert not factory.backends
    assert host.Execute("depth ABC@US").status is OutcomeStatus.OK
    assert host.Execute("search " + "A" * 32).status is OutcomeStatus.OK
    assert factory.backends[0].calls[0] == ("depth", {"symbol": "ABC@US"}, None)
    host.Close()


def test_InterruptedDiscoveryCanBeRetried(monkeypatch: pytest.MonkeyPatch) -> None:
    """A cancelled first discovery produced no directory and no cached decision."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("info GAZP").status is OutcomeStatus.OK
    client, = factory.backends

    def Cancel() -> AccountDirectory:
        """Abort before a token-visible snapshot exists."""

        raise KeyboardInterrupt

    with monkeypatch.context() as patch:
        patch.setattr(client, "Discover", Cancel)
        assert host.Execute("overview").status is OutcomeStatus.UNAVAILABLE

    assert host.Execute("overview").status is OutcomeStatus.OK
    assert len(client.calls) == 2 and client.discovery == 1
    host.Close()


def test_BackendCleanupFailureIsSanitized(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report cleanup failure only once and without private exception text."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("overview").status is OutcomeStatus.OK
    client, = factory.backends

    def FailClose() -> None:
        """Fail after freeing one underlying resource."""

        client.closed += 1
        raise RuntimeError("PRIVATE")

    monkeypatch.setattr(client, "Close", FailClose)

    with pytest.raises(RuntimeError, match="cleanup failed") as caught:
        host.Run(_Lines("exit"), lambda _: None, lambda _: "")

    host.Close()
    assert "PRIVATE" not in str(caught.value) and client.closed == 1


def test_ConcurrentDispatchCannotPassTheBusyBoundaryTwice(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claim the session before parsing so two callers cannot both issue a read."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    entered = Event()
    release = Event()
    original = host._registry.Parse
    parse_calls = 0

    def Paused(tokens: tuple[str, ...]) -> object:
        """Hold the first parser while an independent caller tests admission."""

        nonlocal parse_calls
        parse_calls += 1
        entered.set()
        assert release.wait(2)

        return original(tokens)

    monkeypatch.setattr(host._registry, "Parse", Paused)
    first: list[CommandOutcome] = []
    worker = Thread(target=lambda: first.append(host.Execute("info AAA")))
    worker.start()
    assert entered.wait(2)
    second = host.Execute("info BBB")
    release.set()
    worker.join(2)

    assert not worker.is_alive()
    assert second.status is OutcomeStatus.UNAVAILABLE
    assert [outcome.status for outcome in first] == [OutcomeStatus.OK]
    client, = factory.backends
    assert parse_calls == 1 and client.calls == [("info", {"symbol": "AAA"}, None)]
    host.Close()


def test_RetirementDuringParsingDoesNotAcquireOldCredentials(monkeypatch: pytest.MonkeyPatch) -> None:
    """Claim the old scope before parsing and refuse to open it after a route change."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    entered = Event()
    release = Event()
    original = host._registry.Parse

    def Paused(tokens: tuple[str, ...]) -> object:
        """Expose the scheduling point before backend acquisition."""

        entered.set()
        assert release.wait(2)

        return original(tokens)

    monkeypatch.setattr(host._registry, "Parse", Paused)
    result: list[CommandOutcome] = []
    worker = Thread(target=lambda: result.append(host.Execute("info AAA")))
    worker.start()
    assert entered.wait(2)
    host.Switch(provider="other", environment=Environment.LIVE)
    release.set()
    worker.join(2)

    assert not worker.is_alive()
    assert [outcome.status for outcome in result] == [OutcomeStatus.UNAVAILABLE]
    assert factory.backends == [], "A retired route acquired credentials after parsing"
    assert "other | LIVE" in host.Prompt()
    host.Close()


def test_RouteCannotRetireInsideLazyCredentialAcquisition() -> None:
    """Make the route check and lazy factory call one state transition."""

    factory = _Factory(_FIRST)
    entered = Event()
    release = Event()

    def Paused(provider: str, environment: Environment) -> _Backend:
        """Hold factory entry while another thread attempts to retire its route."""

        entered.set()
        assert release.wait(2)

        return factory.Open(provider, environment)

    host = ShellSession(Paused, provider="fixture", environment=_ENV)
    result: list[CommandOutcome] = []
    reader = Thread(target=lambda: result.append(host.Execute("info AAA")))
    reader.start()
    assert entered.wait(2)
    attempted = Event()
    switched = Event()

    def Switch() -> None:
        """Record entry before waiting for the factory acquisition boundary."""

        attempted.set()
        host.Switch(provider="other", environment=Environment.LIVE)
        switched.set()

    changer = Thread(target=Switch)
    changer.start()
    assert attempted.wait(2)
    assert not switched.wait(0.1), "The route retired while its credential factory was opening"
    release.set()
    reader.join(2)
    changer.join(2)

    assert not reader.is_alive() and not changer.is_alive() and switched.is_set()
    assert [outcome.status for outcome in result] in ([OutcomeStatus.OK], [OutcomeStatus.UNAVAILABLE])
    client, = factory.backends
    assert client.closed == 1 and "other | LIVE" in host.Prompt()
    host.Close()


@pytest.mark.parametrize("command", ["depth", "info"])
@pytest.mark.parametrize("action", ["cancel", "accept", "switch", "close", "newer"])
def test_PromptFollowsAcceptedView(command: str, action: str) -> None:
    """Hold a completed command before collection, including cancellation after provider return."""

    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    assert host.Execute("depth AAA").status is OutcomeStatus.OK
    previous = host.Prompt()
    pending: list[tuple[object, Callable[[], bool]]] = []
    results: list[CommandOutcome] = []

    class Worker(Thread):
        """Model the one-result handoff without importing the optional background controller."""

        def _StageShellView(self, result: object, publish: Callable[[], bool]) -> None:
            """Capture the exact result and the action reserved for its UI owner."""

            pending.append((result, publish))

    worker = Worker(target=lambda: results.append(host.Execute(f"{command} BBB")))
    worker.start()
    worker.join(5)
    assert not worker.is_alive() and results[0].status is OutcomeStatus.OK
    assert host.Prompt() == previous, "A worker changed the instrument before the view was accepted"
    (result, publish), = pending
    assert result is results[0]

    if action == "accept":
        assert publish() and host.Prompt().endswith("BBB > ")
    elif action == "switch":
        host.Switch(provider="fixture", environment=_ENV)
        assert not publish() and host.Prompt().endswith("— > ")
    elif action == "close":
        host.Close()
        assert not publish() and host.Prompt() == "Closed"
    elif action == "newer":
        assert host.Execute("info CCC").status is OutcomeStatus.OK
        assert not publish() and host.Prompt().endswith("CCC > ")
    else:
        pending.clear()
        assert host.Prompt() == previous

    host.Close()
    assert factory.backends[0].closed == 1


def test_CancelledDepthRetainsBothViewAndPrompt() -> None:
    """Replay the public integration path whenever the view controller is installed."""

    jobs = pytest.importorskip("tksbrokerapi.shell_jobs").ViewJobs("fixture")
    factory = _Factory(_FIRST)
    host = ShellSession(factory.Open, provider="fixture", environment=_ENV)
    entered, release = Event(), Event()

    def Pause() -> None:
        """Hold the second provider response until cancellation."""

        entered.set()
        assert release.wait(5)

    def Finish() -> None:
        """Let the owner collect a returned read within a bounded interval."""

        deadline = monotonic() + 5

        while jobs.Inspect().busy:
            assert monotonic() < deadline
            sleep(0.001)

    try:
        assert jobs.Start(lambda _: host.Execute("depth AAA"))
        Finish()
        previous = jobs.Inspect().view
        assert previous.result.data["received"]["symbol"] == "AAA" and host.Prompt().endswith("AAA > ")
        factory.backends[0].before_return = Pause
        assert jobs.Start(lambda _: host.Execute("depth BBB"))
        assert entered.wait(5)
        jobs.Cancel()
        release.set()
        Finish()
        state = jobs.Inspect()
        assert state.status == "cancelled" and state.view is previous and host.Prompt().endswith("AAA > ")
        assert jobs.Start(lambda _: host.Execute("depth BBB"))
        Finish()
        assert jobs.Inspect().view.result.data["received"]["symbol"] == "BBB" and host.Prompt().endswith("BBB > ")

    finally:
        release.set()
        assert jobs.Close(5)
        host.Close()
