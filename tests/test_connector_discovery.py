"""Verify explicit provider selection, exact discovery and one-shot CLI behavior."""

import json
import os
import subprocess
import sys
from collections.abc import Mapping
from io import StringIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

import tksbrokerapi.TKSBrokerAPI as broker
from tksbrokerapi.configuration import ProviderSettings
from tksbrokerapi.connectors.contract import AccountRef, Capability, Environment, Operation, SessionConfig
from tksbrokerapi.connectors.discovery import (
    AvailableConnectors,
    ConnectorDescriptor,
    ConnectorProfile,
    ConnectorRegistry,
    SelectConnector,
)
from tksbrokerapi.connectors.tinvest.bonds import OpenTInvestBonds
from tksbrokerapi.connectors.tinvest.portfolio import OpenTInvestPortfolio

_PING = Operation[None, None]("ping", Capability.ACCOUNTS)
_MANAGE_SANDBOX = Operation[None, None]("manage_sandbox", Capability.SANDBOX)


def test_InstalledConnectorDiscoveryIsExactAndOffline(monkeypatch: pytest.MonkeyPatch) -> None:
    """Return declared operations for both modes without constructing a client."""

    constructor = Mock(side_effect=AssertionError("discovery opened a broker client"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    assert tuple(item.provider for item in AvailableConnectors()) == ("t-invest",)
    live = SelectConnector("t-invest", Environment.LIVE)
    sandbox = SelectConnector("t-invest", Environment.SANDBOX)
    expected = ("list_bonds", "read_bond", "read_bond_asset", "read_portfolio")
    assert live.operations == sandbox.operations == expected
    assert live.capabilities == sandbox.capabilities == (Capability.INSTRUMENTS, Capability.PORTFOLIO)
    assert live.environment is Environment.LIVE and sandbox.environment is Environment.SANDBOX
    constructor.assert_not_called()


def test_DeclaredTInvestOperationsHaveConcreteBindingsWithoutDiscoveryIO() -> None:
    """Match discovery to the installed portfolio and bond factories, excluding unbound keys."""

    class Transport:
        """Record any provider request made while opening a local binding."""

        def __init__(self) -> None:
            self.posts = 0

        def Post(self, url: str, body: Mapping[str, str]) -> Mapping[str, object]:
            self.posts += 1
            raise AssertionError(f"factory performed provider I/O: {url} {body}")

        def Close(self) -> None:
            """Release no synthetic resources."""

    transports: list[Transport] = []

    def Open(_: SessionConfig) -> Transport:
        transport = Transport()
        transports.append(transport)
        return transport

    descriptor = AvailableConnectors()[0]

    for profile in descriptor.profiles:
        config = SessionConfig(AccountRef("t-invest", profile.environment, "fixture"), "https://fixture.invalid/rest")

        with OpenTInvestPortfolio(config, Open) as portfolio, OpenTInvestBonds(config, Open) as bonds:
            assert all(portfolio.Supports(operation) or bonds.Supports(operation) for operation in profile.operations)
            bound = tuple(
                operation.name for operation in profile.operations
                if portfolio.Supports(operation) or bonds.Supports(operation)
            )
            assert bound == descriptor.Discover(profile.environment).operations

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
        def __deepcopy__(self, memo: dict[int, object]) -> "Hostile":
            called.append("deepcopy")
            return self

        def __repr__(self) -> str:
            called.append("repr")
            raise RuntimeError("private-provider-value")

    with pytest.raises(TypeError) as failure:
        ProviderSettings({"t-invest": {"private": Hostile()}})

    assert not called and "private-provider-value" not in str(failure.value)

    class HostileDictionary(dict[str, object]):
        def items(self):
            raise RuntimeError("private-provider-mapping")

    with pytest.raises(TypeError) as failure:
        ProviderSettings({"t-invest": HostileDictionary()})

    assert "private-provider-mapping" not in str(failure.value)

    class HostileName(str):
        def __hash__(self) -> int:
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


def test_CliListsConnectorsFromPipeWithoutClient(monkeypatch: pytest.MonkeyPatch) -> None:
    """Produce one machine-readable document without a TTY, credential or client."""

    constructor = Mock(side_effect=AssertionError("discovery opened a broker client"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    code, output, errors = _Run(monkeypatch, "--connectors")
    report = json.loads(output)
    assert code == 0 and not errors
    profile = {
        "capabilities": ["instruments", "portfolio"],
        "operations": ["list_bonds", "read_bond", "read_bond_asset", "read_portfolio"],
    }
    assert report == {"connectors": [{
        "provider": "t-invest",
        "environments": [
            {"environment": "live", **profile},
            {"environment": "sandbox", **profile},
        ],
    }]}
    constructor.assert_not_called()


def test_CliSelectsExactSandboxAndRejectsInvalidInput(monkeypatch: pytest.MonkeyPatch) -> None:
    """Report an explicit mode, and make invalid or repeated input a usage error without fallback."""

    constructor = Mock(side_effect=AssertionError("provider selection opened a broker client"))
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)
    code, output, errors = _Run(monkeypatch, "--connectors", "--provider", "t-invest", "--sandbox")
    assert code == 0 and not errors
    assert json.loads(output) == {
        "provider": "t-invest", "environment": "sandbox",
        "capabilities": ["instruments", "portfolio"],
        "operations": ["list_bonds", "read_bond", "read_bond_asset", "read_portfolio"],
    }

    for arguments in (
        ("--connectors", "--provider", "missing"),
        ("--connectors", "--provider", "t-invest", "--provider=t-invest"),
    ):
        code, output, errors = _Run(monkeypatch, *arguments)
        assert code == 2 and not output and "usage:" in errors.lower()

    constructor.assert_not_called()


def test_ExplicitProviderRoutesAnOrdinaryLegacyCommand(monkeypatch: pytest.MonkeyPatch) -> None:
    """Accept explicit T-Invest selection outside discovery without changing the legacy adapter."""

    client = Mock(spec=broker.TinkoffBrokerServer)
    client.aliasesKeys = []
    client._order_submission_failed = False
    constructor = Mock(return_value=client)
    monkeypatch.setattr(broker, "TinkoffBrokerServer", constructor)

    code, _, _ = _Run(monkeypatch, "--provider", "t-invest", "--accounts", "--token", "synthetic")
    assert code == 0
    constructor.assert_called_once_with(token="synthetic", accountId=None, useCache=True, sandbox=False)
    client.OverviewAccounts.assert_called_once_with(show=True)


def test_PipedProcessNeedsNoTerminalOrInteractiveFallback(tmp_path) -> None:
    """Exercise the installed-style module boundary with stdin connected to a closed pipe."""

    root = os.fspath(Path(broker.__file__).resolve().parents[1])
    environment = dict(os.environ, PYTHONPATH=root)

    def Run(*arguments: str) -> subprocess.CompletedProcess[str]:
        """Start a fresh command whose stdin is a pipe rather than a terminal."""

        return subprocess.run(
            [sys.executable, "-m", "tksbrokerapi.TKSBrokerAPI", *arguments],
            input="", text=True, capture_output=True, cwd=tmp_path, env=environment, timeout=20, check=False,
        )

    selected = Run("--connectors", "--provider", "t-invest", "--sandbox")
    assert selected.returncode == 0 and json.loads(selected.stdout)["environment"] == "sandbox"
    assert not selected.stderr

    invalid = Run("--connectors", "--provider", "missing")
    assert invalid.returncode == 2 and not invalid.stdout and "usage:" in invalid.stderr.lower()
