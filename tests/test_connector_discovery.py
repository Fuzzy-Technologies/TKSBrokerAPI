"""Verify explicit provider selection, exact discovery and one-shot CLI behavior."""

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from typing import Self
from unittest.mock import Mock

import pytest

import tksbrokerapi.TKSBrokerAPI as broker
from tksbrokerapi._cli_status import ExitCode
from tksbrokerapi.configuration import ProviderSettings
from tksbrokerapi.connectors.contract import (
    AccountRef,
    Capability,
    Environment,
    Operation,
    SessionConfig,
)
from tksbrokerapi.connectors.discovery import (
    AvailableConnectors,
    ConnectorDescriptor,
    ConnectorProfile,
    ConnectorRegistry,
    SelectConnector,
)
from tksbrokerapi.connectors.streams import Channel
from tksbrokerapi.connectors.tinvest.bonds import OpenTInvestBonds
from tksbrokerapi.connectors.tinvest.calendar import OpenTInvestTradingSchedules
from tksbrokerapi.connectors.tinvest.options import OpenTInvestOptions
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio
from tksbrokerapi.connectors.tinvest.streams import OpenTInvestStreams

_OPERATIONS = (
    "list_bonds", "read_bond", "read_bond_asset", "read_portfolio",
    "read_option", "read_trading_schedule", "check_stream", "subscribe",
)
_CAPABILITIES = (Capability.MARKET_DATA, Capability.INSTRUMENTS, Capability.PORTFOLIO, Capability.STREAMING)

_PING = Operation[None, None]("ping", Capability.ACCOUNTS)
_MANAGE_SANDBOX = Operation[None, None]("manage_sandbox", Capability.SANDBOX)


def test_InstalledConnectorDiscoveryIsExactAndOffline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return declared operations for both modes without constructing a client."""

    constructor = Mock(side_effect=AssertionError("discovery opened a broker client"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    assert tuple(item.provider for item in AvailableConnectors()) == ("t-invest",)
    live = SelectConnector("t-invest", Environment.LIVE)
    sandbox = SelectConnector("t-invest", Environment.SANDBOX)
    assert live.operations == sandbox.operations == _OPERATIONS
    assert live.capabilities == sandbox.capabilities == _CAPABILITIES
    assert live.environment is Environment.LIVE and sandbox.environment is Environment.SANDBOX
    constructor.assert_not_called()


def test_DeclaredTInvestOperationsHaveConcreteBindingsWithoutDiscoveryIO() -> None:
    """Match each declared operation to a concrete local binding without starting streams."""

    class Transport:
        """Record any provider request made while opening a local binding."""

        def __init__(self) -> None:
            """Initialize the request counter."""

            self.posts = 0

        def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
            """Refuse any provider operation during local discovery."""

            self.posts += 1

            raise AssertionError(f"factory performed provider I/O: {url} {body}")

        def Close(self) -> None:
            """Release no synthetic resources."""

    transports: list[Transport] = []

    def Open(_: SessionConfig) -> Transport:
        """Track one transport per factory and profile."""

        transport = Transport()
        transports.append(transport)

        return transport

    descriptor = AvailableConnectors()[0]

    for profile in descriptor.profiles:
        config = SessionConfig(AccountRef("t-invest", profile.environment, "fixture"), "https://fixture.invalid/rest")

        wire = Mock(Config=config, Channels=frozenset(Channel))
        wire.Start.side_effect = AssertionError("discovery started a stream")

        with (
            OpenTInvestPortfolio(config, Open) as portfolio,
            OpenTInvestBonds(config, Open) as bonds,
            OpenTInvestOptions(config, Open) as options,
            OpenTInvestTradingSchedules(config, Open) as schedules,
            OpenTInvestStreams(config, lambda _, selected=wire: selected) as streams,
        ):
            bindings = (portfolio, bonds, options, schedules, streams)

            for operation in profile.operations:
                assert sum(session.Supports(operation) for session in bindings) == 1, operation.name

        wire.Start.assert_not_called()
        wire.Close.assert_called_once_with()

    assert transports and all(transport.posts == 0 for transport in transports)


def test_RegistryRejectsFallbackAndAmbiguousDeclarations() -> None:
    """Do not guess providers, environments or duplicate operation ownership."""

    memory = ConnectorDescriptor("memory", (ConnectorProfile(Environment.LIVE, (_PING,)),))
    registry = ConnectorRegistry((memory,))
    assert registry.Select("memory", Environment.LIVE).operations == ("ping",)

    with pytest.raises(LookupError, match="unknown connector"):
        registry.Select("t-invest", Environment.LIVE)

    with pytest.raises(LookupError, match="does not support"):
        registry.Select("memory", Environment.SANDBOX)

    with pytest.raises(ValueError, match="unique"):
        ConnectorRegistry((memory, memory))

    with pytest.raises(ValueError, match="operation names"):
        ConnectorProfile(Environment.LIVE, (_PING, Operation("ping", Capability.PORTFOLIO)))


def test_EnvironmentProfilesNeverAdvertiseSandboxOperationsInLive() -> None:
    """Discover exact per-environment support rather than a connector-wide union."""

    with pytest.raises(ValueError, match="sandbox connector profile"):
        ConnectorProfile(Environment.LIVE, (_PING, _MANAGE_SANDBOX))

    descriptor = ConnectorDescriptor("memory", (
        ConnectorProfile(Environment.LIVE, (_PING,)),
        ConnectorProfile(Environment.SANDBOX, (_PING, _MANAGE_SANDBOX)),
    ))
    live = descriptor.Discover(Environment.LIVE)
    sandbox = descriptor.Discover(Environment.SANDBOX)
    assert live.operations == ("ping",) and Capability.SANDBOX not in live.capabilities
    assert sandbox.operations == ("ping", "manage_sandbox") and Capability.SANDBOX in sandbox.capabilities


def test_ProviderConfigurationNamespacesAreIsolated() -> None:
    """A selected connector cannot receive another provider's private options."""

    source = {
        "t-invest": {"token": "private-tinvest", "routing": {"endpoints": ["https://t.example"]}},
        "memory": {"fixture": "portfolio.json"},
    }
    settings = ProviderSettings(source)
    source["t-invest"]["routing"]["endpoints"].append("https://changed.example")
    assert settings.Providers() == ("memory", "t-invest")
    assert dict(settings.Namespace("memory")) == {"fixture": "portfolio.json"}
    assert "token" not in settings.Namespace("memory") and "private-tinvest" not in repr(settings)

    selected = settings.Namespace("t-invest")
    assert selected["routing"] == {"endpoints": ("https://t.example",)}

    with pytest.raises(TypeError):
        selected["routing"]["endpoints"] = ()

    with pytest.raises(AttributeError):
        selected["routing"]["endpoints"].append("https://caller.example")

    with pytest.raises(TypeError):
        settings.Namespace("memory")["token"] = "leak"

    with pytest.raises(LookupError, match="not available"):
        settings.Namespace("other")


def test_ProviderConfigurationRejectsHostileObjectsWithoutCallingTheirHooks() -> None:
    """Never retain arbitrary objects or expose their copy and representation failures."""

    called: list[str] = []

    class Hostile:
        """Expose copy and formatting hooks that must never run."""

        def __deepcopy__(self, memo: dict[int, object]) -> Self:
            """Record a disallowed deep copy."""

            called.append("deepcopy")

            return self

        def __repr__(self) -> str:
            """Reject a diagnostic that would reveal private fields."""

            called.append("repr")

            raise RuntimeError("private-provider-value")

    with pytest.raises(TypeError) as failure:
        ProviderSettings({"t-invest": {"private": Hostile()}})

    assert not called and "private-provider-value" not in str(failure.value)

    class HostileDictionary(dict[str, object]):
        """Reject mapping subclasses before iteration."""

        def items(self):
            """Fail if the validation code invokes custom iteration."""

            raise RuntimeError("private-provider-mapping")

    with pytest.raises(TypeError) as failure:
        ProviderSettings({"t-invest": HostileDictionary()})

    assert "private-provider-mapping" not in str(failure.value)

    class HostileName(str):
        """Reject string subclasses before lookup."""

        def __hash__(self) -> int:
            """Fail if the validation code invokes custom hashing."""

            raise RuntimeError("private-provider-name")

    settings = ProviderSettings({"t-invest": {}})

    with pytest.raises(TypeError) as failure:
        settings.Namespace(HostileName("t-invest"))

    assert "private-provider-name" not in str(failure.value)

    cycle: dict[str, object] = {}
    cycle["self"] = cycle

    with pytest.raises(ValueError, match="cycles"):
        ProviderSettings({"t-invest": cycle})


def _Run(monkeypatch: pytest.MonkeyPatch, *arguments: str) -> tuple[int, str, str]:
    """Run one CLI request with streams that provide no terminal behavior."""

    output, errors = StringIO(), StringIO()
    stdin = SimpleNamespace(isatty=lambda: False, read=lambda *_: (_ for _ in ()).throw(AssertionError("stdin read")))
    monkeypatch.setattr(sys, "argv", ["tksbrokerapi", *arguments])
    monkeypatch.setattr(sys, "stdin", stdin)
    monkeypatch.setattr(sys, "stdout", output)
    monkeypatch.setattr(sys, "stderr", errors)

    with pytest.raises(SystemExit) as result:
        broker.Main()

    return result.value.code, output.getvalue(), errors.getvalue()


def test_CliHelpExplainsConnectorSelection(monkeypatch: pytest.MonkeyPatch) -> None:
    """Distinguish the full directory from an explicit sandbox selection."""

    monkeypatch.setenv("COLUMNS", "80")
    code, output, errors = _Run(monkeypatch, "--help")
    help_text = " ".join(output.split())
    assert code == 0 and not errors
    assert "--sandbox alone does not filter the directory" in help_text
    assert "--connectors --provider t-invest --sandbox" in help_text
    assert "Exit codes:" in help_text and "docs/exit-codes.md" in help_text


@pytest.mark.parametrize("options", [(), ("--sandbox",)], ids=["default", "sandbox-without-provider"])
def test_CliListsConnectorsFromPipeWithoutClient(monkeypatch: pytest.MonkeyPatch, options: tuple[str, ...]) -> None:
    """List both environments without a provider, even when --sandbox is present."""

    constructor = Mock(side_effect=AssertionError("discovery opened a broker client"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    code, output, errors = _Run(monkeypatch, "--connectors", *options)
    report = json.loads(output)
    assert code == 0 and not errors
    profile = {
        "capabilities": [item.value for item in _CAPABILITIES],
        "operations": list(_OPERATIONS),
    }
    assert report == {"connectors": [{
        "provider": "t-invest",
        "environments": [
            {"environment": "live", **profile},
            {"environment": "sandbox", **profile},
        ],
    }]}
    constructor.assert_not_called()


@pytest.mark.parametrize(("flags", "environment"), [((), "live"), (("--sandbox",), "sandbox")])
def test_CliSelectsExactProfile(monkeypatch: pytest.MonkeyPatch, flags: tuple[str, ...], environment: str) -> None:
    """Return one exact profile without opening a session."""

    constructor = Mock(side_effect=AssertionError("provider selection opened a broker client"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    code, output, errors = _Run(monkeypatch, "--connectors", "--provider", "t-invest", *flags)
    assert code == 0 and not errors
    assert json.loads(output) == {
        "provider": "t-invest", "environment": environment,
        "capabilities": [item.value for item in _CAPABILITIES],
        "operations": list(_OPERATIONS),
    }

    constructor.assert_not_called()


@pytest.mark.parametrize("arguments", [
    ("--provider", "private-input"), ("--provider", "t-invest", "--provider=t-invest"),
    ("--connectors",), ("--version",), ("--accounts",), ("--history",), ("--buy",), ("--close-all",),
    ("--sandbox", "--open-account"),
])
def test_DiscoveryRejectsConflictingCommands(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, arguments: tuple[str, ...],
) -> None:
    """Reject ambiguous commands before opening a log, reading credentials or dispatching a request."""

    log = tmp_path / "private-input"
    token = Mock(side_effect=AssertionError("discovery requested credentials"))
    constructor = Mock(side_effect=AssertionError("invalid command opened a broker client"))
    monkeypatch.setattr(broker, "_TInvestToken", token)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    monkeypatch.setattr(broker, "TInvest", constructor)
    code, output, errors = _Run(monkeypatch, "--connectors", *arguments, "--log-file", str(log))
    assert code == ExitCode.PLATFORM_USAGE and not output
    assert errors.startswith("2 PLATFORM_USAGE ") and len(errors.splitlines()) == 1
    assert "private-input" not in errors and not log.exists()
    token.assert_not_called()
    constructor.assert_not_called()


def test_KeywordDiscoveryValidatesBeforeLogging(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    """Keyword requests must reject an unknown provider before creating the log."""

    log = tmp_path / "private-input"
    code = broker.Main(connectors=True, provider="private-input", log_file=str(log))
    streams = capsys.readouterr()
    assert code == ExitCode.PLATFORM_USAGE and not streams.out and not log.exists()
    assert streams.err.startswith("2 PLATFORM_USAGE ") and "private-input" not in streams.err


def test_DiscoveryWithLogRemainsCredentialFree(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    """A local command may open its log without resolving an API credential."""

    token = Mock(side_effect=AssertionError("discovery requested credentials"))
    monkeypatch.setattr(broker, "_TInvestToken", token)
    code, output, errors = _Run(
        monkeypatch, "--connectors", "--provider", "t-invest", "--sandbox", "--log-file", str(tmp_path / "run.log"),
    )

    assert code == 0 and not errors and json.loads(output)["environment"] == "sandbox"
    token.assert_not_called()


def test_ExplicitProviderRoutesAnOrdinaryLegacyCommand(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept explicit T-Invest selection outside discovery without changing the legacy adapter."""

    client = Mock(spec=broker.TinkoffBrokerServer)
    client.aliasesKeys = []
    client._order_submission_failed = False
    constructor = Mock(return_value=client)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    code, _, _ = _Run(monkeypatch, "--provider", "t-invest", "--accounts", "--token", "synthetic")
    assert code == 0
    constructor.assert_called_once_with(token="synthetic", accountId=None, useCache=True, sandbox=False, environ=None)
    client.OverviewAccounts.assert_called_once_with(show=True)


def test_PipedProcessNeedsNoTerminalOrInteractiveFallback(tmp_path: Path) -> None:
    """Exercise the installed-style module boundary with stdin connected to a closed pipe."""

    root = os.fspath(Path(broker.__file__).resolve().parents[1])
    environment = dict(os.environ, PYTHONPATH=root)

    def Run(*arguments: str) -> subprocess.CompletedProcess[str]:
        """Start a fresh command whose stdin is a pipe rather than a terminal."""

        return subprocess.run(
            [sys.executable, "-m", "tksbrokerapi.TKSBrokerAPI", *arguments],
            input="", text=True, capture_output=True, cwd=tmp_path, env=environment, timeout=20, check=False,
        )

    selected = Run("--connectors", "--provider", "t-invest", "--sandbox", "--verbosity", "10")
    assert selected.returncode == 0 and json.loads(selected.stdout)["environment"] == "sandbox"
    assert not selected.stderr

    invalid = Run("--connectors", "--provider", "private-input")
    assert invalid.returncode == ExitCode.PLATFORM_USAGE and not invalid.stdout
    assert invalid.stderr.startswith("2 PLATFORM_USAGE ") and len(invalid.stderr.splitlines()) == 1
    assert "private-input" not in invalid.stderr and "Traceback" not in invalid.stderr
