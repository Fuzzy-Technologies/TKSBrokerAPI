"""Immutable client settings and session-scoped credential resolution for 2.x."""

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields, replace
from math import isfinite
from pathlib import Path
from typing import Protocol

from tksbrokerapi.connectors.contract import Environment


@dataclass(frozen=True, slots=True)
class Settings:
    """Declared non-secret options. Authentication material never enters this object."""

    account_id: str | None = field(default=None, repr=False)
    timeout: float = 15
    log_level: str = "info"
    log_file: Path | None = field(default=None, repr=False)
    max_bytes: int = 5 * 1024 * 1024
    backups: int = 4
    buffer_capacity: int = 64

    def __post_init__(self) -> None:
        """Reject implicit type changes and unbounded output policies."""

        if self.account_id is not None and (not isinstance(self.account_id, str) or not self.account_id.strip()):
            raise ValueError("Invalid account identifier")

        if type(self.timeout) not in (int, float) or self.timeout <= 0 or not isfinite(self.timeout):
            raise ValueError("Expected a finite positive timeout")

        if self.log_level not in ("quiet", "info", "debug"):
            raise ValueError("Expected quiet, info or debug logging")

        if self.log_file is not None and not isinstance(self.log_file, Path):
            raise TypeError("Expected a Path for file diagnostics")

        if any(type(value) is not int or value < 1 for value in (self.max_bytes, self.backups, self.buffer_capacity)):
            raise ValueError("Rotation and buffering limits must be positive integers")

    def Update(self, changes: Mapping[str, object]) -> "Settings":
        """Return a validated copy, rejecting undeclared settings as a group."""

        if not set(changes).issubset({option.name for option in fields(self)}):
            raise ValueError("Unknown client setting")

        return replace(self, **changes)

    @classmethod
    def Resolve(
        cls,
        config: Mapping[str, object] | None = None,
        *,
        environ: Mapping[str, str] | None = None,
        overrides: Mapping[str, object] | None = None,
    ) -> "Settings":
        """Resolve defaults, application config, injected environment and explicit overrides in order."""

        values = dict(config or {})
        environment = environ or {}

        if environment.get("TKS_ACCOUNT_ID"):
            values["account_id"] = environment["TKS_ACCOUNT_ID"]

        if environment.get("TKS_LOG_LEVEL"):
            values["log_level"] = environment["TKS_LOG_LEVEL"]

        values.update(overrides or {})

        return cls().Update(values)


class _Account(Protocol):
    """The provider identity exposed by the connector contract."""

    @property
    def provider(self) -> str:
        """Identify the connector that may acquire the credentials."""

        ...

    @property
    def environment(self) -> Environment:
        """Identify the selected environment independently of the available credentials."""

        ...


class _Session(Protocol):
    """Only the account is inspected. Identity binds the complete immutable session."""

    @property
    def account(self) -> _Account:
        """Return the account selected by the host."""

        ...


class _TInvestTokenError(RuntimeError):
    """Local validation failure containing only the expected credential source."""


def _ConfiguredAccountId(environ: Mapping[str, str]) -> str | None:
    """Distinguish a missing account from invalid data without invoking a mapping's default factory."""

    missing = object()

    try:
        value = environ.get("TKS_ACCOUNT_ID", missing)

    except Exception:  # noqa: BLE001 - Discard private mapping errors before raising a safe diagnostic.
        pass

    else:
        if value is missing:
            return None

        if type(value) is not str:
            raise ValueError("Configured account ID must be non-empty")

        return value

    raise RuntimeError("Unable to read TKS_ACCOUNT_ID")


class _TInvestToken:
    """Snapshot one environment-specific credential without retaining the caller's mapping."""

    __slots__ = ("_value", "_variable")

    def __init__(
        self, sandbox: bool, token: str | None, environ: Mapping[str, str] | None = None,
    ) -> None:
        """Never consult an environment variable when an explicit token was supplied."""

        if type(sandbox) is not bool:
            raise TypeError("sandbox must be a boolean")

        self._variable: str | None = None
        self._value = token

        if token is None:
            self._variable = "TKS_SANDBOX_TOKEN" if sandbox else "TKS_API_TOKEN"
            source = os.environ if environ is None else environ

            try:
                self._value = source.get(self._variable)

            except Exception:  # noqa: BLE001 - A mapping error can contain private values.
                self._value = None

    def Value(self) -> str:
        """Reject empty, padded and non-ASCII input before opening a file or transport."""

        value = self._value

        if type(value) is not str or not value.isascii() or not value.isprintable() or not value or " " in value:
            suffix = f". Check {self._variable}" if self._variable else ""

            raise _TInvestTokenError(f"Unable to resolve connector credentials{suffix}")

        return value

    def __call__(self) -> dict[str, str]:
        """Return a fresh bearer header for the selected session."""

        return {"Authorization": f"Bearer {self.Value()}"}


class Authentication:
    """Resolve provider headers only for the exact connector configuration that owns them."""

    def __init__(self, config: _Session, provider: str, resolve: Callable[[], Mapping[str, str]]) -> None:
        """Bind credentials to a provider and a single immutable session configuration."""

        if config.account.provider != provider:
            raise ValueError("Authentication provider does not match the connector")

        self._config = config
        self._resolve = resolve

    @classmethod
    def TInvest(
        cls, config: _Session, *, token: str | None = None, environ: Mapping[str, str] | None = None,
    ) -> "Authentication":
        """Bind credentials to the selected provider and environment before the first read."""

        if config.account.provider != "t-invest":
            raise ValueError("Authentication provider does not match the connector")

        environment = config.account.environment

        if not isinstance(environment, Environment):
            raise TypeError("Expected a T-Invest session environment")

        return cls(config, "t-invest", _TInvestToken(environment is Environment.SANDBOX, token, environ))

    def Headers(self, config: _Session) -> dict[str, str]:
        """Resolve a private copy without forwarding credential-provider error text."""

        if config is not self._config:
            raise ValueError("Credentials belong to a different connector session")

        if type(self._resolve) is _TInvestToken:
            return self._resolve()

        try:
            headers = dict(self._resolve())

        except Exception:  # noqa: BLE001 - custom credential providers can throw secret-bearing exceptions.
            headers = {}

        if headers and all(isinstance(key, str) and isinstance(value, str) for key, value in headers.items()):
            return headers

        # Raising outside the handler avoids retaining a secret-bearing exception chain.
        raise RuntimeError("Unable to resolve connector credentials")
