"""Local connector selection and exact operation discovery.

Discovery describes installed adapters only. It opens no session, resolves no
credentials and performs no provider request. CLI formatting and exit statuses
belong to the command adapter rather than this module.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any, Final

from tksbrokerapi.connectors.bonds import LIST_BONDS, READ_BOND, READ_BOND_ASSET
from tksbrokerapi.connectors.contract import (
    READ_PORTFOLIO,
    Capability,
    Environment,
    Operation,
)
from tksbrokerapi.connectors.options import READ_OPTION
from tksbrokerapi.connectors.schedules import READ_TRADING_SCHEDULE
from tksbrokerapi.connectors.streams import CHECK_STREAM, SUBSCRIBE


@dataclass(frozen=True, slots=True)
class ConnectorSelection:
    """A structured discovery result for one explicit provider environment."""

    provider: str
    environment: Environment
    capabilities: tuple[Capability, ...]
    operations: tuple[str, ...]


@dataclass(frozen=True, slots=True)
class ConnectorProfile:
    """Declare exact operation keys for one connector environment."""

    environment: Environment
    operations: tuple[Operation[Any, Any], ...]

    def __post_init__(self) -> None:
        """Reject ambiguous environments and operation declarations."""

        if not isinstance(self.environment, Environment):
            raise TypeError("connector profile environment must be an Environment")

        if not isinstance(self.operations, tuple) or not all(isinstance(operation, Operation) for operation in self.operations):
            raise TypeError("connector operations must be an immutable tuple of operation keys")

        if self.environment is not Environment.SANDBOX and any(
            operation.capability is Capability.SANDBOX for operation in self.operations
        ):
            raise ValueError("sandbox operations require a sandbox connector profile")

        names = tuple(operation.name for operation in self.operations)

        if len(set(names)) != len(names):
            raise ValueError("connector operation names must be unique within an environment")

    def Discover(self, provider: str) -> ConnectorSelection:
        """Return this exact profile as a structured local selection."""

        if type(provider) is not str:
            raise TypeError("connector provider must be text")

        supported = {operation.capability for operation in self.operations}
        capabilities = tuple(capability for capability in Capability if capability in supported)

        return ConnectorSelection(
            provider=provider,
            environment=self.environment,
            capabilities=capabilities,
            operations=tuple(operation.name for operation in self.operations),
        )


@dataclass(frozen=True, slots=True)
class ConnectorDescriptor:
    """Declare one installed connector without constructing its resources."""

    provider: str
    profiles: tuple[ConnectorProfile, ...]

    def __post_init__(self) -> None:
        """Reject ambiguous identifiers and duplicate environment ownership."""

        if (
            type(self.provider) is not str
            or not self.provider
            or self.provider != self.provider.strip().lower()
            or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in self.provider)
            or self.provider.startswith("-")
            or self.provider.endswith("-")
            or "--" in self.provider
        ):
            raise ValueError("connector provider must be a lowercase ASCII identifier")

        if (
            not isinstance(self.profiles, tuple)
            or not self.profiles
            or not all(isinstance(profile, ConnectorProfile) for profile in self.profiles)
            or len({profile.environment for profile in self.profiles}) != len(self.profiles)
        ):
            raise ValueError("connector profiles must have unique environments")

    @property
    def environments(self) -> tuple[Environment, ...]:
        """Return environments in their explicit declaration order."""

        return tuple(profile.environment for profile in self.profiles)

    def Discover(self, environment: Environment) -> ConnectorSelection:
        """Return this environment and exact declared operations without I/O."""

        if not isinstance(environment, Environment):
            raise TypeError("connector environment must be an Environment")

        if environment not in self.environments:
            raise LookupError(f"connector {self.provider} does not support {environment}")

        return next(profile for profile in self.profiles if profile.environment is environment).Discover(self.provider)


class ConnectorRegistry:
    """Keep a deterministic set of installed connector declarations."""

    def __init__(self, connectors: Iterable[ConnectorDescriptor]) -> None:
        """Copy declarations and reject duplicate provider ownership."""

        declared = tuple(connectors)

        if not all(isinstance(connector, ConnectorDescriptor) for connector in declared):
            raise TypeError("registry entries must be connector descriptors")

        if len({connector.provider for connector in declared}) != len(declared):
            raise ValueError("connector providers must be unique")

        self._connectors = tuple(sorted(declared, key=lambda connector: connector.provider))
        self._providers = {connector.provider: connector for connector in self._connectors}

    def Available(self) -> tuple[ConnectorDescriptor, ...]:
        """Return immutable local declarations in stable provider order."""

        return self._connectors

    def Select(self, provider: str, environment: Environment) -> ConnectorSelection:
        """Select an exact installed connector and environment without fallback."""

        if type(provider) is not str:
            raise TypeError("connector provider must be text")

        try:
            descriptor = self._providers[provider]

        except KeyError:
            raise LookupError("unknown connector") from None

        return descriptor.Discover(environment)


_TINVEST_OPERATIONS: Final = (
    LIST_BONDS, READ_BOND, READ_BOND_ASSET, READ_PORTFOLIO, READ_OPTION, READ_TRADING_SCHEDULE, CHECK_STREAM, SUBSCRIBE,
)
TINVEST: Final = ConnectorDescriptor(
    provider="t-invest",
    profiles=(
        ConnectorProfile(Environment.LIVE, _TINVEST_OPERATIONS),
        ConnectorProfile(Environment.SANDBOX, _TINVEST_OPERATIONS),
    ),
)
REGISTRY: Final = ConnectorRegistry((TINVEST,))


def AvailableConnectors() -> tuple[ConnectorDescriptor, ...]:
    """Inspect every installed connector declaration without selecting one."""

    return REGISTRY.Available()


def SelectConnector(provider: str, environment: Environment) -> ConnectorSelection:
    """Return the selected environment and exact installed operations."""

    return REGISTRY.Select(provider, environment)
