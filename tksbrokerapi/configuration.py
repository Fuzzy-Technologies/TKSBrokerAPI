"""Immutable client settings and session-scoped credential resolution for 2.x."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, fields, replace
from math import isfinite
from pathlib import Path
from types import MappingProxyType
from typing import Any, Protocol, cast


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

        return replace(self, **cast(Any, changes))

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


class ProviderSettings:
    """Keep provider-owned configuration in isolated named namespaces."""

    __slots__ = ("_namespaces",)

    def __init__(self, namespaces: Mapping[str, Mapping[str, object]]) -> None:
        """Freeze a plain configuration graph without invoking value-owned hooks."""

        if type(namespaces) is not dict:
            raise TypeError("provider settings must be a plain dictionary")

        copied: dict[str, Mapping[str, object]] = {}

        for provider, options in namespaces.items():
            if (
                type(provider) is not str
                or not provider
                or provider != provider.strip().lower()
                or any(character not in "abcdefghijklmnopqrstuvwxyz0123456789-" for character in provider)
                or provider.startswith("-")
                or provider.endswith("-")
                or "--" in provider
            ):
                raise ValueError("provider settings require lowercase ASCII namespace identifiers")

            if type(options) is not dict:
                raise TypeError("provider namespace options must be plain dictionaries")

            copied[provider] = cast(Mapping[str, object], _FreezeConfiguration(options))

        self._namespaces = MappingProxyType(copied)

    def Providers(self) -> tuple[str, ...]:
        """List configured namespaces without exposing provider-owned values."""

        return tuple(sorted(self._namespaces))

    def Namespace(self, provider: str) -> Mapping[str, object]:
        """Return only the selected provider's immutable option mapping."""

        if type(provider) is not str:
            raise TypeError("provider namespace must be text")

        try:
            return self._namespaces[provider]

        except (KeyError, TypeError):
            raise LookupError(f"provider configuration is not available: {provider}") from None

    def __repr__(self) -> str:
        """Describe configured providers without rendering credentials or private options."""

        return f"ProviderSettings(providers={self.Providers()!r})"


def _FreezeConfiguration(value: object, active: set[int] | None = None, depth: int = 0) -> object:
    """Freeze JSON-shaped values without calling arbitrary copy or representation hooks."""

    if type(value) in (str, int, bool, type(None)):
        return value

    if type(value) is float:
        if not isfinite(value):
            raise ValueError("provider configuration numbers must be finite")

        return value

    if type(value) not in (dict, list, tuple):
        raise TypeError("provider configuration values must be JSON-shaped scalars, objects or arrays")

    if depth >= 64:
        raise ValueError("provider configuration nesting exceeds 64 levels")

    seen = set() if active is None else active
    identity = id(value)

    if identity in seen:
        raise ValueError("provider configuration cannot contain cycles")

    seen.add(identity)

    try:
        if type(value) is dict:
            mapping = cast(dict[object, object], value)

            if not all(type(name) is str and name for name in mapping):
                raise TypeError("provider configuration object keys must be non-empty strings")

            return MappingProxyType({
                cast(str, name): _FreezeConfiguration(item, seen, depth + 1) for name, item in mapping.items()
            })

        return tuple(
            _FreezeConfiguration(item, seen, depth + 1)
            for item in cast(list[object] | tuple[object, ...], value)
        )

    finally:
        seen.remove(identity)


class _Account(Protocol):
    """The provider identity exposed by the connector contract."""

    @property
    def provider(self) -> str:
        """Identify the connector that may acquire the credentials."""

        ...


class _Session(Protocol):
    """Only the account is inspected. Identity binds the complete immutable session."""

    @property
    def account(self) -> _Account:
        """Return the account selected by the host."""

        ...


def _TInvestHeaders(value: str | None) -> dict[str, str]:
    """Validate a bearer before either account discovery or a bound session acquires resources."""

    if not isinstance(value, str) or not value.isascii() or not value.isprintable() or not value or " " in value:
        raise RuntimeError("Unable to resolve connector credentials")

    return {"Authorization": f"Bearer {value}"}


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
        """Consult the caller's environment only if the explicit token was omitted."""

        value = (environ or {}).get("TKS_API_TOKEN") if token is None else token

        def ResolveBearer() -> Mapping[str, str]:
            """Build headers at the point of use without exposing credentials to configuration."""

            return _TInvestHeaders(value)

        return cls(config, "t-invest", ResolveBearer)

    def Headers(self, config: _Session) -> dict[str, str]:
        """Resolve a private copy without forwarding credential-provider error text."""

        if config is not self._config:
            raise ValueError("Credentials belong to a different connector session")

        try:
            headers = dict(self._resolve())

        except Exception:  # noqa: BLE001 - custom credential providers can throw secret-bearing exceptions.
            headers = {}

        if headers and all(isinstance(key, str) and isinstance(value, str) for key, value in headers.items()):
            return headers

        # Raising outside the handler avoids retaining a secret-bearing exception chain.
        raise RuntimeError("Unable to resolve connector credentials")
