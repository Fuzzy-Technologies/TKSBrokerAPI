"""Version 1 of the provider connector contract for TKSBrokerAPI 2.x.

A session owns adapter resources for one provider, environment, account, and
endpoint. Adapters resolve authentication and configuration in their factories.
The core receives a credential-free context and typed operation bindings.

Capabilities are ordered by declaration and apply to the selected session.
A capability means at least one operation in that group is available. Query
individual operations when a workflow needs a particular operation. Discovery
is local and stays available after close. Calls to unsupported operations fail
before dispatch. The caller owns a synchronous session and closes it once.
"""

from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any, Final, Self, cast

CONTRACT_VERSION: Final = 1


class Environment(StrEnum):
    """Select the environment for the lifetime of a session."""

    LIVE = "live"
    SANDBOX = "sandbox"


class Capability(StrEnum):
    """Stable groups of operations a connector can expose."""

    MARKET_DATA = "market_data"
    INSTRUMENTS = "instruments"
    ACCOUNTS = "accounts"
    PORTFOLIO = "portfolio"
    COSTS = "costs"  # Read marks, previews, tariff context and posted charges.
    ORDERS = "orders"  # Read and reconcile broker order state.
    EXECUTION = "execution"  # Submit or modify orders.
    SANDBOX = "sandbox"  # Manage sandbox accounts within that environment.
    STREAMING = "streaming"


@dataclass(frozen=True, slots=True)
class AccountRef:
    """An opaque native account ID scoped to a provider and environment."""

    provider: str
    environment: Environment
    account_id: str

    def __post_init__(self) -> None:
        """Reject an incomplete account scope before it can bind an operation."""

        if not all(isinstance(value, str) and value.strip() for value in (self.provider, self.account_id)):
            raise ValueError("provider and account ID must be non-empty")

        if not isinstance(self.environment, Environment):
            raise TypeError("account environment must be an Environment")


@dataclass(frozen=True, slots=True)
class SessionConfig:
    """The immutable connection context that adapter factories receive."""

    account: AccountRef
    endpoint: str

    def __post_init__(self) -> None:
        """Require an explicit endpoint so the session has no fallback route."""

        if not isinstance(self.account, AccountRef):
            raise TypeError("connector requires an account reference")

        if not isinstance(self.endpoint, str) or not self.endpoint.strip():
            raise ValueError("connector endpoint must be non-empty")


@dataclass(frozen=True, slots=True)
class NativeIdentifier:
    """A provider-owned identifier and the namespace that gives it meaning."""

    namespace: str
    value: str

    def __post_init__(self) -> None:
        """Keep missing values out of the identity map."""

        if not all(isinstance(field, str) and field.strip() for field in (self.namespace, self.value)):
            raise ValueError("identifier namespace and value must be non-empty")


@dataclass(frozen=True, slots=True)
class InstrumentRef:
    """An instrument identity with optional additional native identifiers."""

    provider: str
    primary: NativeIdentifier
    aliases: tuple[NativeIdentifier, ...] = ()

    def __post_init__(self) -> None:
        """Ensure the primary identifier and aliases are immutable and scoped."""

        if not isinstance(self.provider, str) or not self.provider.strip():
            raise ValueError("instrument provider must be non-empty")

        if not isinstance(self.primary, NativeIdentifier) or not isinstance(self.aliases, tuple) or not all(
            isinstance(alias, NativeIdentifier) for alias in self.aliases
        ):
            raise TypeError("instrument references require immutable native identifiers")


class InstrumentKind(StrEnum):
    """Normalized asset classes shared by portfolio consumers."""

    CURRENCY = "currency"
    SHARE = "share"
    BOND = "bond"
    FUND = "fund"
    FUTURE = "future"
    OPTION = "option"
    UNKNOWN = "unknown"


@dataclass(frozen=True, slots=True)
class PortfolioPosition:
    """Signed instrument units and optional lots, never a tradable balance.

    The provider can report fractional or negative amounts. Missing lot data
    stays unavailable, and a reservation cannot be inferred from these fields.
    """

    instrument: InstrumentRef
    kind: InstrumentKind
    quantity: Decimal
    lots: Decimal | None = None
    source_kind: str | None = None
    source_id: str | None = None

    def __post_init__(self) -> None:
        """Reject inexact and non-finite quantities at the adapter boundary."""

        if not isinstance(self.quantity, Decimal) or not self.quantity.is_finite():
            raise ValueError("quantity must be a finite Decimal")

        if self.lots is not None and (not isinstance(self.lots, Decimal) or not self.lots.is_finite()):
            raise ValueError("reported lots must be a finite Decimal")


@dataclass(frozen=True, slots=True)
class PortfolioSnapshot:
    """Holdings observed for one scoped account at an aware UTC timestamp."""

    account: AccountRef
    observed_at: datetime
    positions: tuple[PortfolioPosition, ...]

    def __post_init__(self) -> None:
        """Preserve provider identity and a common time basis across adapters."""

        if self.observed_at.utcoffset() != timedelta(0):
            raise ValueError("portfolio observation time must be in UTC")

        if not isinstance(self.positions, tuple):
            raise TypeError("portfolio positions must be an immutable tuple")

        if any(position.instrument.provider != self.account.provider for position in self.positions):
            raise ValueError("portfolio instrument belongs to another provider")


@dataclass(frozen=True, slots=True, eq=False)
class Operation[Request, Response]:
    """A typed operation key shared by callers and adapters.

    The published key is the operation's identity. Independent operations may
    have matching display names without becoming interchangeable.
    """

    name: str
    capability: Capability

    def __post_init__(self) -> None:
        """Require a declared group so a string cannot bypass the sandbox guard."""

        if not isinstance(self.capability, Capability):
            raise TypeError("operation capability must be a Capability")

        if not isinstance(self.name, str) or not self.name.strip():
            raise ValueError("operation name must be non-empty")

    def Bind(self, handler: Callable[[Request], Response]) -> "_OperationBinding":
        """Associate this operation with an adapter handler of the same type."""

        return _OperationBinding(self, cast("Callable[[object], object]", handler))


@dataclass(frozen=True, slots=True)
class _OperationBinding:
    """A handler whose type is preserved by the operation key at registration."""

    operation: Operation[Any, Any]
    handler: Callable[[object], object]


# The portfolio request uses the session's immutable account scope.
READ_PORTFOLIO: Final[Operation[None, PortfolioSnapshot]] = Operation("read_portfolio", Capability.PORTFOLIO)
LIST_ACCOUNTS: Final[Operation[None, tuple[AccountRef, ...]]] = Operation("list_accounts", Capability.ACCOUNTS)


class UnsupportedOperation(Exception):
    """The selected session has no handler for the requested operation."""

    def __init__(self, account: AccountRef, operation: Operation[Any, Any]) -> None:
        """Expose the failed operation and its provider and environment."""

        self.provider = account.provider
        self.environment = account.environment
        self.operation = operation.name
        self.capability = operation.capability
        super().__init__(f"{self.provider}/{self.environment} does not support {self.operation}")


class ConnectorSession:
    """A synchronous session with fixed operations and explicit resource ownership."""

    contract_version = CONTRACT_VERSION

    def __init__(
        self,
        config: SessionConfig,
        operations: Iterable[_OperationBinding],
        *,
        close: Callable[[], None] | None = None,
    ) -> None:
        """Bind local operation metadata and take ownership of adapter cleanup."""

        self._config = config
        self._handlers: dict[Operation[Any, Any], Callable[[object], object]] = {}
        self._close = close
        self._closed = False

        for binding in operations:
            operation = binding.operation

            if operation in self._handlers:
                raise ValueError(f"duplicate connector operation: {operation.name}")

            if operation.capability is Capability.SANDBOX and config.account.environment is Environment.LIVE:
                raise ValueError("sandbox management requires a sandbox session")

            self._handlers[operation] = binding.handler

        supported = {operation.capability for operation in self._handlers}
        self._capabilities = tuple(capability for capability in Capability if capability in supported)

    @property
    def Config(self) -> SessionConfig:
        """Return the immutable provider, environment, account, and endpoint."""

        return self._config

    def Capabilities(self) -> tuple[Capability, ...]:
        """Discover supported capability groups with no adapter or transport calls."""

        return self._capabilities

    def Supports(self, operation: Operation[Any, Any]) -> bool:
        """Check support for this exact operation without invoking the adapter."""

        return operation in self._handlers

    def Invoke[Request, Response](self, operation: Operation[Request, Response], request: Request) -> Response:
        """Dispatch a supported request within the session's existing scope."""

        if self._closed:
            raise RuntimeError("connector session is closed")

        if not self.Supports(operation):
            raise UnsupportedOperation(self._config.account, operation)

        response = self._handlers[operation](request)

        if operation is READ_PORTFOLIO:
            if not isinstance(response, PortfolioSnapshot):
                raise TypeError("portfolio operation must return a PortfolioSnapshot")

            if response.account != self._config.account:
                raise ValueError("portfolio does not match the session account")

        return cast(Response, response)

    def Close(self) -> None:
        """Close the adapter resources once and invalidate future calls."""

        if self._closed:
            return

        self._closed = True

        if self._close is not None:
            self._close()

    def __enter__(self) -> Self:
        """Use the open session as a context manager."""

        if self._closed:
            raise RuntimeError("connector session is closed")

        return self

    def __exit__(self, exc_type: object, exc: object, traceback: object) -> None:
        """Release adapter resources when the caller leaves the context."""

        self.Close()
