"""Run a synchronous read-only session over one injected, scope-bound backend.

The terminal adapter owns input framing, echo and display. It must supply one
operator-confirmed submission per read, with automatic history disabled.
"""

import re
import shlex
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from secrets import token_hex
from threading import Lock, RLock, current_thread
from typing import Protocol, runtime_checkable

from tksbrokerapi.account_aliases import AccountAliases
from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
    ResolveAccount,
    SelectionStatus,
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
    UnavailableCommand,
)
from tksbrokerapi.connectors.contract import AccountRef, Capability, Environment
from tksbrokerapi.projections import Projection


class ShellBackend(Protocol):
    """Provide one authenticated scope and an exact set of supported read commands."""

    provider: str
    environment: Environment
    commands: frozenset[str]

    def Discover(self) -> AccountDirectory:
        """Observe the token-visible directory without binding a session."""

        ...

    def Read(self, command: str, arguments: Mapping[str, object], account: AccountRef | None) -> Projection:
        """Return one normalized projection without credentials or raw account IDs.

        Orders and stops carry a rows tuple. Each open order and single
        order-state result supplies its exact opaque order_id to this boundary.
        The shell replaces that ID with a temporary operator reference.
        """

        ...

    def Close(self) -> None:
        """Release resources for this scope."""

        ...


@dataclass(slots=True, repr=False)
class _Scope:
    """Own all decisions for one credential lifetime, even between identical selections."""

    provider: str
    environment: Environment
    account_id: str | None
    alias: str | None
    client: ShellBackend | None = None
    discovered: bool = False
    directory: AccountDirectory | None = None
    selected: DirectoryEntry | None = None
    symbol: str | None = None
    symbol_revision: int = 0
    order_ids: dict[str, str] = field(default_factory=dict)

    def __post_init__(self) -> None:
        """Require an explicit route and at most one exact account selector."""

        if (
            type(self.provider) is not str or not re.fullmatch(r"[a-z0-9]+(?:-[a-z0-9]+)*", self.provider)
            or type(self.environment) is not Environment
            or (self.alias is not None and self.account_id is not None)
        ):
            raise ValueError("invalid shell context")

        for selector in (self.alias, self.account_id):
            if selector is not None and (
                type(selector) is not str or not selector or selector != selector.strip() or not selector.isprintable()
            ):
                raise ValueError("invalid account selector")

    def Close(self) -> None:
        """Release the backend at most once, including on an interrupted close."""

        client, self.client = self.client, None

        if client is not None:
            try:
                client.Close()

            except Exception:  # noqa: BLE001 - Leave the exception scope to discard backend details.
                failure = RuntimeError("Shell backend cleanup failed.")

            else:
                return

            raise failure


class _SelectionFailure(Exception):
    """Carry a local diagnostic from the shell or the verified account resolver."""


class _EndInput(EOFError):
    """Distinguish operator EOF at the chooser from a broken provider read."""


def _Masked(entry: DirectoryEntry) -> str:
    """Keep short identifiers and non-ASCII names fully opaque."""

    key = entry.account.account_id

    return "***" + (key[-3:] if len(key) > 3 and key.isascii() and "*" not in key else "")


def _Choose(rows: tuple[DirectoryEntry, ...], choose: Callable[[str], str] | None) -> str:
    """Use one-based rows or explicitly prefixed stable IDs to disambiguate numeric IDs."""

    if choose is None:
        raise _SelectionFailure("Account selection required.")

    lines = ["#   Account   Token access   Status"]
    choices = {}

    for index, row in enumerate(rows, 1):
        choices[str(index)] = row.account.account_id
        lines.append(f"{index:<3} {_Masked(row):<9} {row.access.value:<14} open")

    try:
        answer = choose("\n".join((*lines, "Select a row, id:<account ID> or Q to cancel > ")))

    except EOFError:
        raise _EndInput from None

    if type(answer) is str:
        if answer in choices:
            return choices[answer]

        if answer.startswith("id:") and answer[3:] in choices.values():
            return answer[3:]

    raise _SelectionFailure("Account selection cancelled.")


_ACCOUNT_READS = frozenset(("overview", "deals", "calendar", "orders", "stops", "order-state"))


def _Orders(scope: _Scope, result: Projection) -> Projection:
    """Issue display handles only for a complete, unambiguous set of order rows."""

    rows = result.data.get("rows")

    if result.name != "orders" or type(rows) is not tuple:
        raise UnavailableCommand("Missing orders.")

    references: dict[str, str] = {}
    visible = []
    seen = set()

    for row in rows:
        if not isinstance(row, Mapping):
            raise UnavailableCommand("Invalid order.")

        fields = dict(row)
        key = fields.pop("order_id", None)
        ref = "o-" + token_hex(6)

        if (
            type(key) is not str or not key or not key.isprintable() or key != key.strip()
            or key in seen or ref in references or "order_ref" in fields
        ):
            raise UnavailableCommand("Ambiguous order.")

        seen.add(key)
        references[ref] = key
        visible.append(dict(fields, order_ref=ref))

    public = Projection("orders", dict(result.data, rows=visible))
    scope.order_ids = references

    return public


@runtime_checkable
class _ViewWorker(Protocol):
    """Let an optional view controller defer prompt changes until collection."""

    def _StageShellView(self, result: object, publish: Callable[[], bool]) -> None:
        """Stage a selection for the matching successful result only."""

        ...


class ShellSession:
    """Serialize reads and discard retired work, including reentrant context changes."""

    def __init__(
        self, factory: Callable[[str, Environment], ShellBackend], *, provider: str,
        environment: Environment, account_id: str | None = None, alias: str | None = None,
        aliases: AccountAliases | None = None,
    ) -> None:
        """Keep construction, local help and syntax errors free of backend I/O."""

        self._factory = factory
        self._aliases = AccountAliases.FromJSON(aliases.ToJSON()) if aliases is not None else AccountAliases(())
        self._scope: _Scope | None = _Scope(provider, environment, account_id, alias)
        self._active: _Scope | None = None
        self._execute_lock = Lock()
        self._state_lock = RLock()
        symbol = ParameterSpec("symbol", ParameterType.SYMBOL, True, "Exact instrument symbol.")

        def Entry(
            name: str, capability: Capability, help_text: str, aliases: tuple[str, ...] = (),
            parameters: tuple[ParameterSpec, ...] = (),
        ) -> tuple[CommandSpec, Callable[[Mapping[str, object]], Projection]]:
            """Bind a fixed query name to this host without dynamic method lookup."""

            spec = CommandSpec(name, aliases, parameters, capability, CommandAccess.READ, help_text, name)

            return spec, lambda arguments: self._Read(name, arguments)

        self._registry = QueryCommandRegistry(
            lambda: self._Read("overview", {}),
            lambda days: self._Read("deals", {"days": days}),
            extra_reads=(
                Entry("search", Capability.INSTRUMENTS, "Search for a symbol.", parameters=(symbol,)),
                Entry("info", Capability.INSTRUMENTS, "Inspect an instrument.", parameters=(symbol,)),
                Entry("depth", Capability.MARKET_DATA, "Read market depth.", parameters=(symbol,)),
                Entry("calendar", Capability.PORTFOLIO, "Read the portfolio calendar."),
                Entry("orders", Capability.ORDERS, "List open orders and temporary references.", ("open-orders",)),
                Entry("stops", Capability.ORDERS, "List active stop orders.", ("stop-orders",)),
                Entry(
                    "order-state", Capability.ORDERS, "Inspect a reference from the latest orders view.",
                    ("state",), (ParameterSpec("ref", ParameterType.ORDER_REFERENCE, True, "Order reference."),),
                ),
            ),
        )

    def Commands(self) -> tuple[CommandSpec, ...]:
        """Expose detached command descriptions for help and completion."""

        return self._registry.Commands()

    def Prompt(self) -> str:
        """Distinguish reported token access from the effective session mode."""

        scope = self._scope

        if scope is None:
            return "Closed"

        row = scope.selected
        account = f"{_Masked(row)} | token {row.access.value}" if row else "account unresolved"

        return f"{scope.provider} | {scope.environment.name} | {account} | READ ONLY | {scope.symbol or '—'} > "

    def Switch(
        self, *, provider: str, environment: Environment, account_id: str | None = None, alias: str | None = None,
    ) -> None:
        """Retire all evidence, including when a credential rotates on the same route."""

        with self._state_lock:
            old = self._scope

            if old is None:
                raise RuntimeError("session is closed")

            self._scope = _Scope(provider, environment, account_id, alias)
            close = old is not self._active

        if close:
            old.Close()

    def Close(self) -> None:
        """Retire the session permanently, deferring cleanup of an in-flight read."""

        with self._state_lock:
            old, self._scope = self._scope, None
            close = old is not None and old is not self._active

        if close and old is not None:
            old.Close()

    def _Check(self, scope: _Scope, name: str) -> ShellBackend:
        """Recheck the active route and exact operation after external callbacks."""

        client = scope.client

        if client is None or self._scope is not scope:
            raise UnavailableCommand("Inactive shell scope.")

        provider, environment, commands = client.provider, client.environment, client.commands

        if (
            type(provider) is not str or provider != scope.provider or environment is not scope.environment
            or type(commands) is not frozenset or not all(type(item) is str for item in commands)
            or name not in commands or self._scope is not scope
        ):
            raise UnavailableCommand("Read unavailable in this context.")

        return client

    def _Read(self, name: str, arguments: Mapping[str, object]) -> Projection:
        """Send a fresh account reference only for reads requiring account scope."""

        scope = self._active

        if scope is None:
            raise UnavailableCommand("No active request.")

        account = None

        if name in _ACCOUNT_READS:
            if (
                scope.selected is None or not scope.selected.is_open
                or scope.selected.access not in (AccountAccess.READ_ONLY, AccountAccess.FULL)
            ):
                raise UnavailableCommand("An account is required.")

            account = AccountRef(scope.provider, scope.environment, scope.selected.account.account_id)

        if name == "order-state":
            ref = arguments["ref"]
            key = scope.order_ids.get(ref) if isinstance(ref, str) else None

            if key is None:
                raise UnavailableCommand("Expired reference.")

            result = self._Check(scope, name).Read(name, {"order_id": key}, account)
            fields = dict(result.data)

            if result.name != name or fields.pop("order_id", None) != key or "order_ref" in fields:
                raise UnavailableCommand("Order identity mismatch.")

            return Projection(name, dict(fields, order_ref=ref))

        if name == "orders":
            scope.order_ids.clear()
            return _Orders(scope, self._Check(scope, name).Read(name, arguments, account))

        result = self._Check(scope, name).Read(name, arguments, account)

        if name == "stops" and type(result.data.get("rows")) is not tuple:
            raise UnavailableCommand("Missing stop orders.")

        return result

    def _Bind(
        self, scope: _Scope, name: str, choose: Callable[[str], str] | None,
        notify: Callable[[str], None] | None,
    ) -> None:
        """Resolve with the shared policy and prompt only against detached evidence."""

        if scope.selected is not None:
            return

        if not scope.discovered:
            raw = self._Check(scope, name).Discover()
            self._Check(scope, name)
            verified = ResolveAccount(raw, provider=scope.provider, environment=scope.environment)

            if verified.directory is not None:
                entries = tuple(
                    DirectoryEntry(
                        AccountRef(scope.provider, scope.environment, row.account.account_id), row.is_open, row.access,
                    )
                    for row in raw.entries
                )
                scope.directory = AccountDirectory(
                    scope.provider, scope.environment, entries, raw.observed_at, raw.complete, raw.source,
                )

            scope.discovered = True

        directory = scope.directory
        selected = ResolveAccount(
            directory, provider=scope.provider, environment=scope.environment, account_id=scope.account_id,
        )

        if directory is None or selected.status in (SelectionStatus.UNAVAILABLE, SelectionStatus.UNVERIFIED):
            raise _SelectionFailure(selected.notice)

        rows = tuple(row for row in directory.entries if row.is_open and row.access is not AccountAccess.NONE)

        if scope.alias is not None or selected.status is SelectionStatus.SELECTION_REQUIRED:
            if scope.alias is not None:
                requested = self._aliases.Resolve(
                    scope.alias, provider=scope.provider, environment=scope.environment,
                    allowed_accounts=frozenset(row.account for row in rows),
                ).account_id

            else:
                requested = _Choose(rows, choose)
                self._Check(scope, name)

            selected = ResolveAccount(
                directory, provider=scope.provider, environment=scope.environment, account_id=requested,
            )

        if selected.account is None:
            raise _SelectionFailure(selected.notice)

        scope.selected = next(row for row in rows if row.account == selected.account)

        if notify is not None:
            notify(selected.notice or f"Selected account {_Masked(scope.selected)}.")

    def _SelectSymbol(self, scope: _Scope, symbol: str, outcome: CommandOutcome) -> None:
        """Select synchronously or wait for the UI owner to accept this exact view."""

        with self._state_lock:
            if self._scope is not scope:
                raise UnavailableCommand("Inactive shell scope.")

            worker = current_thread()

            if not isinstance(worker, _ViewWorker):
                scope.symbol = symbol
                scope.symbol_revision += 1
                return

            revision = scope.symbol_revision

        def Publish() -> bool:
            """Never wait for a factory or overwrite a newer selection or a retired scope."""

            if not self._state_lock.acquire(blocking=False):
                return False

            try:
                if self._scope is not scope or scope.symbol_revision != revision:
                    return False

                scope.symbol = symbol
                scope.symbol_revision += 1

                return True

            finally:
                self._state_lock.release()

        worker._StageShellView(outcome, Publish)

    def Execute(
        self, line: str, *, choose: Callable[[str], str] | None = None, notify: Callable[[str], None] | None = None,
    ) -> CommandOutcome:
        """Run one data request, withholding all backend and operator error details."""

        if not self._execute_lock.acquire(blocking=False):
            return CommandOutcome(OutcomeStatus.UNAVAILABLE, error="Shell closed or busy.")

        try:
            with self._state_lock:
                scope = self._scope

                if scope is None or self._active is not None:
                    return CommandOutcome(OutcomeStatus.UNAVAILABLE, error="Shell closed or busy.")

                self._active = scope

            try:
                if type(line) is not str or not line.isprintable():
                    return CommandOutcome(OutcomeStatus.INVALID, error="Expected one printable command.")

                try:
                    request = self._registry.Parse(shlex.split(line))

                except (InvalidCommand, ValueError):
                    return CommandOutcome(OutcomeStatus.INVALID, error="Invalid command or arguments.")

                name = request.spec.name

                if request.spec.access is not CommandAccess.READ:
                    return CommandOutcome(OutcomeStatus.UNAVAILABLE, error="Read-only shell.")

                with self._state_lock:
                    if self._scope is not scope:
                        raise UnavailableCommand("Inactive shell scope.")

                    if scope.client is None:
                        scope.client = self._factory(scope.provider, scope.environment)

                self._Check(scope, name)

                if name == "order-state" and request.arguments["ref"] not in scope.order_ids:
                    raise UnavailableCommand("Expired reference.")

                if name in _ACCOUNT_READS:
                    self._Bind(scope, name, choose, notify)

                result = self._registry.Invoke(request, (request.spec.capability,))
                self._Check(scope, name)

                outcome = CommandOutcome(OutcomeStatus.OK, request, result)

                if name in ("info", "depth"):
                    self._SelectSymbol(scope, str(request.arguments["symbol"]), outcome)

                return outcome

            except KeyboardInterrupt:
                return CommandOutcome(OutcomeStatus.UNAVAILABLE, error="Read cancelled.")

            except _EndInput:
                raise

            except _SelectionFailure as error:
                return CommandOutcome(OutcomeStatus.UNAVAILABLE, error=str(error))

            except (UnavailableCommand, LookupError, PermissionError):
                return CommandOutcome(OutcomeStatus.UNAVAILABLE, error="Read unavailable or selection cancelled.")

            except Exception:  # noqa: BLE001 - Provider diagnostics stay outside the prompt.
                return CommandOutcome(OutcomeStatus.FAILED, error="Read failed.")

            finally:
                with self._state_lock:
                    self._active = None
                    close = self._scope is not scope

                if close:
                    scope.Close()

        finally:
            self._execute_lock.release()

    def Run(
        self, read: Callable[[str], str], write: Callable[[str], None], render: Callable[[CommandOutcome], str],
    ) -> None:
        """Consume confirmed submissions until exit or EOF, closing once on every path."""

        try:
            while self._scope is not None:
                try:
                    scope = self._scope
                    line = read(self.Prompt())

                    if self._scope is not scope:
                        continue

                    if type(line) is not str or not line.isprintable():
                        write("Expected one printable command.")
                        continue

                    words = line.split()

                    if words == ["exit"]:
                        return

                    if words == ["help"]:
                        write("help | exit | use PROVIDER ENV | account reset\n" + "\n".join(
                            " ".join((spec.name, *(p.name for p in spec.parameters))) + " — " + spec.help
                            for spec in self.Commands()
                        ))

                    elif len(words) == 3 and words[0] == "use":
                        self.Switch(provider=words[1], environment=Environment(words[2].lower()))

                    elif words == ["account", "reset"]:
                        self.Switch(provider=scope.provider, environment=scope.environment)

                    elif words:
                        outcome = self.Execute(line, choose=read, notify=write)

                        if self._scope is scope:
                            output = render(outcome)

                            if self._scope is scope:
                                write(output)

                except KeyboardInterrupt:
                    write("Cancelled.")

                except EOFError:
                    return

                except ValueError:
                    write("Invalid input.")

        finally:
            self.Close()
