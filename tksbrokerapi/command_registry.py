"""Describe and dispatch presentation-neutral application commands.

The registry owns validation and capability admission only.  It never opens a
connector, writes output, chooses process exit codes or handles signals.  A
host supplies already constructed query handlers and decides how to present a
structured outcome.
"""

import re
import shlex
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from enum import StrEnum
from types import MappingProxyType
from typing import Final

from tksbrokerapi.connectors.contract import Capability
from tksbrokerapi.projections import Projection


class CommandAccess(StrEnum):
    """Maximum side-effect class authorized by one command description."""

    READ = "read"
    TRADE = "trade"


class ParameterType(StrEnum):
    """Stable argument kinds that every command host can validate equally."""

    POSITIVE_INTEGER = "positive_integer"
    SYMBOL = "symbol"
    ORDER_REFERENCE = "order_reference"


class OutcomeStatus(StrEnum):
    """Structured result states independent of process exit conventions."""

    OK = "ok"
    INVALID = "invalid"
    UNAVAILABLE = "unavailable"
    FAILED = "failed"


_SYMBOL: Final = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._-]{0,31}")
_ORDER_REFERENCE: Final = re.compile(r"o-[0-9a-f]{12}")
_NAME: Final = re.compile(r"[a-z][a-z0-9._-]*")
_ALIAS: Final = re.compile(r"(?:[a-z][a-z0-9._-]*|-[a-z]|--[a-z][a-z0-9-]*)")


def _Token(value: object, field: str, *, command_name: bool = False) -> str:
    """Require exact printable command metadata without normalization."""

    if (
        type(value) is not str
        or not value
        or value != value.strip()
        or not value.isprintable()
        or (command_name and _NAME.fullmatch(value) is None)
    ):
        raise ValueError(f"{field} must be an exact printable name")

    return value


def _Alias(value: object) -> str:
    """Require one addressable shell name, short flag or long flag."""

    alias = _Token(value, "command alias")

    if _ALIAS.fullmatch(alias) is None:
        raise ValueError("command alias must be a shell name, short flag or long flag")

    return alias


@dataclass(frozen=True, slots=True)
class ParameterSpec:
    """Describe one ordered positional argument and its validation contract."""

    name: str
    kind: ParameterType
    required: bool
    help: str

    def __post_init__(self) -> None:
        """Keep parameter descriptions portable across every host."""

        _Token(self.name, "parameter name", command_name=True)

        if not isinstance(self.kind, ParameterType) or type(self.required) is not bool:
            raise TypeError("a parameter requires a normalized kind and required flag")

        _Token(self.help, "parameter help")

    def Parse(self, value: str) -> object:
        """Validate one exact token without consulting process or connector state."""

        if type(value) is not str:
            raise TypeError("command arguments must be text tokens")

        if self.kind is ParameterType.POSITIVE_INTEGER:
            if (
                not value.isascii()
                or not value.isdecimal()
                or value.startswith("0")
                or len(value) > 4
            ):
                raise InvalidCommand(f"{self.name} requires a positive integer")

            parsed = int(value)

            if parsed > 3650:
                raise InvalidCommand(f"{self.name} exceeds the supported limit")

            return parsed

        if self.kind is ParameterType.SYMBOL:
            if _SYMBOL.fullmatch(value) is None:
                raise InvalidCommand(f"{self.name} requires one instrument symbol")

            return value

        if self.kind is ParameterType.ORDER_REFERENCE:
            if _ORDER_REFERENCE.fullmatch(value) is None:
                raise InvalidCommand("expected a reference from the current orders view")

            return value

        raise InvalidCommand(f"unsupported parameter kind: {self.kind}")

    def Validate(self, value: object) -> None:
        """Reject a forged normalized value before an application handler sees it."""

        if self.kind is ParameterType.POSITIVE_INTEGER and (
            type(value) is not int or not 1 <= value <= 3650
        ):
            raise ValueError(f"{self.name} requires a normalized positive integer")

        if self.kind is ParameterType.SYMBOL and (type(value) is not str or _SYMBOL.fullmatch(value) is None):
            raise ValueError(f"{self.name} requires one instrument symbol")

        if self.kind is ParameterType.ORDER_REFERENCE and (
            type(value) is not str or _ORDER_REFERENCE.fullmatch(value) is None
        ):
            raise ValueError("invalid order reference")


@dataclass(frozen=True, slots=True)
class CommandSpec:
    """One shared command description without its application handler."""

    name: str
    aliases: tuple[str, ...]
    parameters: tuple[ParameterSpec, ...]
    capability: Capability
    access: CommandAccess
    help: str
    result_name: str

    def __post_init__(self) -> None:
        """Reject descriptions that different hosts could interpret differently."""

        _Token(self.name, "command name", command_name=True)

        if not isinstance(self.aliases, tuple):
            raise TypeError("command aliases must be an immutable tuple")

        for alias in self.aliases:
            _Alias(alias)

        if self.name in self.aliases or len(set(self.aliases)) != len(self.aliases):
            raise ValueError("command aliases must be an exact unique tuple")

        if (
            not isinstance(self.parameters, tuple)
            or not all(type(parameter) is ParameterSpec for parameter in self.parameters)
            or len({parameter.name for parameter in self.parameters}) != len(self.parameters)
        ):
            raise TypeError("command parameters must be a unique immutable tuple")

        # A frozen value can still be manufactured through ``object.__new__``.
        # Re-run the owned parameter contract instead of trusting construction.
        for parameter in self.parameters:
            ParameterSpec(
                parameter.name,
                parameter.kind,
                parameter.required,
                parameter.help,
            )

        optional_seen = False

        for parameter in self.parameters:
            optional_seen = optional_seen or not parameter.required

            if optional_seen and parameter.required:
                raise ValueError("required parameters cannot follow optional parameters")

        if not isinstance(self.capability, Capability) or not isinstance(self.access, CommandAccess):
            raise TypeError("a command requires normalized capability and access metadata")

        _Token(self.help, "command help")
        _Token(self.result_name, "result name", command_name=True)

    @property
    def Names(self) -> tuple[str, ...]:
        """Return the canonical name followed by exact aliases."""

        return (self.name, *self.aliases)


@dataclass(frozen=True, slots=True)
class CommandInvocation:
    """Normalized arguments bound to one exact registered command."""

    spec: CommandSpec
    arguments: Mapping[str, object]
    _owner: object | None = field(default=None, repr=False, compare=False)

    def __post_init__(self) -> None:
        """Detach arguments so a host cannot rewrite a validated invocation."""

        if type(self.spec) is not CommandSpec or not isinstance(self.arguments, Mapping):
            raise TypeError("an invocation requires a command and named arguments")

        arguments = dict(self.arguments)
        expected = tuple(parameter.name for parameter in self.spec.parameters)
        required = sum(parameter.required for parameter in self.spec.parameters)

        if (
            not required <= len(arguments) <= len(expected)
            or tuple(arguments) != expected[:len(arguments)]
        ):
            raise ValueError("invocation arguments do not match command parameter order")

        for parameter in self.spec.parameters[:len(arguments)]:
            parameter.Validate(arguments[parameter.name])

        object.__setattr__(self, "arguments", MappingProxyType(arguments))


@dataclass(frozen=True, slots=True)
class CommandOutcome:
    """One result or sanitized failure returned to an interactive host."""

    status: OutcomeStatus
    invocation: CommandInvocation | None = None
    result: Projection | None = None
    error: str | None = None

    def __post_init__(self) -> None:
        """Keep success and failure payloads mutually exclusive."""

        if not isinstance(self.status, OutcomeStatus):
            raise TypeError("an outcome requires a normalized status")

        if self.status is OutcomeStatus.OK:
            if self.invocation is None or not isinstance(self.result, Projection) or self.error is not None:
                raise ValueError("a successful outcome requires invocation and projection only")

        elif self.result is not None or not isinstance(self.error, str) or not self.error:
            raise ValueError("a failed outcome requires a sanitized error without a result")


class CommandFailure(Exception):
    """A deterministic admission or validation failure before application work."""


class InvalidCommand(CommandFailure):
    """The name or arguments do not match one registered command."""


class UnavailableCommand(CommandFailure):
    """The selected connector does not expose the required capability."""


@dataclass(frozen=True, slots=True)
class _CommandEntry:
    """Internal association between public metadata and one application query."""

    spec: CommandSpec
    handler: Callable[[Mapping[str, object]], Projection]
    contract: tuple[object, ...]


def _CopySpec(spec: CommandSpec) -> CommandSpec:
    """Rebuild metadata without retaining caller-owned frozen object shells."""

    parameters = tuple(
        ParameterSpec(parameter.name, parameter.kind, parameter.required, parameter.help)
        for parameter in spec.parameters
    )

    return CommandSpec(
        spec.name,
        tuple(spec.aliases),
        parameters,
        spec.capability,
        spec.access,
        spec.help,
        spec.result_name,
    )


def _SpecContract(spec: CommandSpec) -> tuple[object, ...]:
    """Snapshot immutable fields so post-parse object mutation fails closed."""

    return (
        spec.name,
        spec.aliases,
        tuple(
            (parameter.name, parameter.kind, parameter.required, parameter.help)
            for parameter in spec.parameters
        ),
        spec.capability,
        spec.access,
        spec.help,
        spec.result_name,
    )


def _CheckEntry(entry: _CommandEntry) -> None:
    """Reject mutation of metadata exposed through a parsed invocation."""

    try:
        current = _SpecContract(entry.spec)

    except Exception as error:
        raise InvalidCommand("registered command metadata changed") from error

    if current != entry.contract:
        raise InvalidCommand("registered command metadata changed")


class CommandRegistry:
    """Parse and invoke immutable command entries with fail-closed admission."""

    def __init__(self, entries: Iterable[tuple[CommandSpec, Callable[[Mapping[str, object]], Projection]]]) -> None:
        """Copy entries and reject every canonical-name or alias collision."""

        registered_list = []

        for spec, handler in entries:
            if type(spec) is not CommandSpec or not callable(handler):
                raise TypeError("registry entries require command metadata and a callable handler")

            # Reconstruct and retain an owned graph. Frozen dataclasses can be
            # modified with object.__setattr__, so caller shells cannot become
            # the registry's authorization metadata after registration.
            owned = _CopySpec(spec)
            registered_list.append(_CommandEntry(owned, handler, _SpecContract(owned)))

        registered = tuple(registered_list)

        if not registered:
            raise ValueError("a command registry requires at least one entry")

        names: dict[str, _CommandEntry] = {}

        for entry in registered:
            for name in entry.spec.Names:
                if name in names:
                    raise ValueError(f"command name collision: {name}")

                names[name] = entry

        self._entries = registered
        self._names = MappingProxyType(names)
        self._owner = object()

    def Commands(self) -> tuple[CommandSpec, ...]:
        """Return stable public descriptions in registration order."""

        for entry in self._entries:
            _CheckEntry(entry)

        return tuple(_CopySpec(entry.spec) for entry in self._entries)

    def Parse(self, tokens: Sequence[str]) -> CommandInvocation:
        """Normalize one token sequence without calling an application handler."""

        if isinstance(tokens, (str, bytes, bytearray)) or not isinstance(tokens, Sequence):
            raise TypeError("command input must be a sequence of text tokens")

        supplied = tuple(tokens)

        if not supplied or any(type(token) is not str for token in supplied):
            raise InvalidCommand("a command name is required")

        try:
            entry = self._names[supplied[0]]

        except KeyError:
            raise InvalidCommand("unknown command") from None

        _CheckEntry(entry)

        values = supplied[1:]
        required = sum(parameter.required for parameter in entry.spec.parameters)

        if not required <= len(values) <= len(entry.spec.parameters):
            raise InvalidCommand(f"wrong argument count for {entry.spec.name}")

        arguments = {
            parameter.name: parameter.Parse(value)
            for parameter, value in zip(entry.spec.parameters, values, strict=False)
        }

        return CommandInvocation(_CopySpec(entry.spec), arguments, self._owner)

    def Invoke(
        self, invocation: CommandInvocation, capabilities: Iterable[Capability],
    ) -> Projection:
        """Call one registered handler once after exact capability admission."""

        if type(invocation) is not CommandInvocation:
            raise TypeError("expected a normalized command invocation")

        # Do not rely solely on construction: callers can manufacture frozen
        # instances without ``__post_init__``.  The detached copy revalidates
        # argument count, order and exact normalized types before admission.
        normalized = CommandInvocation(
            _CopySpec(invocation.spec),
            invocation.arguments,
            getattr(invocation, "_owner", None),
        )

        entry = self._names.get(normalized.spec.name)

        if (
            normalized._owner is not self._owner
            or entry is None
            or _SpecContract(entry.spec) != _SpecContract(normalized.spec)
        ):
            raise InvalidCommand("invocation is not owned by this registry")

        _CheckEntry(entry)

        available = tuple(capabilities)

        if not all(isinstance(capability, Capability) for capability in available):
            raise TypeError("available capabilities must be normalized")

        if normalized.spec.capability not in available:
            raise UnavailableCommand(f"required capability is unavailable: {normalized.spec.capability.value}")

        result = entry.handler(normalized.arguments)

        if type(result) is not Projection:
            raise RuntimeError("command handler returned an incompatible result")

        try:
            owned_result = Projection(result.name, result.data)

        except Exception as error:
            raise RuntimeError("command handler returned an incompatible result") from error

        if owned_result.name != normalized.spec.result_name:
            raise RuntimeError("command handler returned an incompatible result")

        return owned_result

    def Dispatch(self, tokens: Sequence[str], capabilities: Iterable[Capability]) -> CommandOutcome:
        """Return a structured failure so an interactive host can continue safely."""

        invocation = None

        try:
            invocation = self.Parse(tokens)
            result = self.Invoke(invocation, capabilities)

            return CommandOutcome(OutcomeStatus.OK, invocation, result)

        except InvalidCommand as error:
            return CommandOutcome(OutcomeStatus.INVALID, invocation, error=str(error))

        except UnavailableCommand as error:
            return CommandOutcome(OutcomeStatus.UNAVAILABLE, invocation, error=str(error))

        # An interactive host must survive an application handler failure.  Do
        # not expose the original message because it can contain provider data.
        except Exception as error:  # noqa: BLE001
            return CommandOutcome(
                OutcomeStatus.FAILED,
                invocation,
                error=f"command failed: {type(error).__name__}",
            )

    def DispatchText(self, text: str, capabilities: Iterable[Capability]) -> CommandOutcome:
        """Split one shell-style line without evaluating substitutions or opening a terminal."""

        if type(text) is not str:
            raise TypeError("command text must be a string")

        try:
            tokens = shlex.split(text, posix=True)

        except ValueError:
            return CommandOutcome(OutcomeStatus.INVALID, error="malformed command text")

        return self.Dispatch(tokens, capabilities)

    def DispatchBatch(
        self,
        commands: Iterable[Sequence[str]],
        capabilities: Iterable[Capability],
    ) -> tuple[CommandOutcome, ...]:
        """Run independent tokenized requests while retaining every structured outcome."""

        if isinstance(commands, (str, bytes, bytearray)) or not isinstance(commands, Iterable):
            raise TypeError("a command batch must be an iterable of token sequences")

        available = tuple(capabilities)

        if not all(isinstance(capability, Capability) for capability in available):
            raise TypeError("available capabilities must be normalized")

        return tuple(self.Dispatch(command, available) for command in commands)


def QueryCommandRegistry(
    overview: Callable[[], Projection],
    deals: Callable[[int], Projection],
    *,
    extra_reads: Iterable[tuple[CommandSpec, Callable[[Mapping[str, object]], Projection]]] = (),
) -> CommandRegistry:
    """Build the shared read-only overview and deal-history command descriptions."""

    if not callable(overview) or not callable(deals):
        raise TypeError("query command handlers must be callable")

    overview_spec = CommandSpec(
        "overview",
        ("--overview", "-o"),
        (),
        Capability.PORTFOLIO,
        CommandAccess.READ,
        "Return one structured account overview.",
        "overview",
    )
    deals_spec = CommandSpec(
        "deals",
        ("--deals", "-d"),
        (ParameterSpec("days", ParameterType.POSITIVE_INTEGER, True, "Look back this many calendar days."),),
        Capability.ACCOUNTS,
        CommandAccess.READ,
        "Return structured posted and pending deal history.",
        "deals",
    )

    def Overview(arguments: Mapping[str, object]) -> Projection:
        """Adapt the parameter-free application query."""

        if arguments:
            raise InvalidCommand("overview takes no arguments")

        return overview()

    def Deals(arguments: Mapping[str, object]) -> Projection:
        """Adapt one normalized lookback to the application query."""

        days = arguments.get("days")

        if type(days) is not int:
            raise InvalidCommand("deals requires normalized days")

        return deals(days)

    registry = CommandRegistry(((overview_spec, Overview), (deals_spec, Deals), *extra_reads))

    if any(spec.access is not CommandAccess.READ for spec in registry.Commands()):
        raise ValueError("the query registry only accepts read commands")

    return registry
