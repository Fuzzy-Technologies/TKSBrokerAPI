"""Keyboard workspace for the optional interactive terminal (ADR 0013).

The host owns discovery and I/O. Only detached, sanitized display rows enter
the workspace. Redrawing cannot dispatch a command or change account scope.
"""

import re
import shutil
import sys
import unicodedata
from collections.abc import Iterable
from contextlib import ExitStack
from datetime import UTC, datetime
from importlib import import_module
from importlib.util import find_spec
from typing import Protocol

from tksbrokerapi.account_discovery import (
    AccountAccess,
    AccountDirectory,
    DirectoryEntry,
    ResolveAccount,
)
from tksbrokerapi.connectors.contract import AccountRef, Environment


class CommandDescription(Protocol):
    """The subset of shared registry metadata used for the palette."""

    @property
    def name(self) -> str:
        """Return the canonical command name."""
        ...

    @property
    def help(self) -> str:
        """Return the short, static description."""
        ...


class Panel(Protocol):
    """A local view with its own keyboard controls."""

    def Handle(self, key: str) -> None:
        """Apply a navigation key without changing the session."""
        ...

    def Render(self, width: int, height: int) -> tuple[str, ...]:
        """Return plain text for the current snapshot."""
        ...


class LiveViews(Protocol):
    """Only snapshots and navigation cross the UI boundary."""

    def Commands(self) -> tuple[str, ...]: ...
    def Handle(self, view: str, key: str) -> str | None: ...
    def Leave(self, view: str) -> None: ...
    def CanSwitch(self) -> bool: ...
    def Frame(self, view: str, width: int, height: int) -> tuple[str, tuple[str, ...]]: ...
    def Close(self) -> None: ...


def _Fit(text: str, width: int) -> str:
    """Clamp printable text to a conservative terminal cell budget."""

    chars = []
    for char in text:
        if not char.isprintable():
            char = "?"
        width -= 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1
        if width < 0:
            break
        chars.append(char)
    return "".join(chars)


_TITLES = {
    "overview": "Portfolio", "depth": "Order book", "orders": "Orders",
    "history": "History", "help": "Commands", "palette": "Command palette",
}
_KEYS = {"1": "overview", "2": "depth", "3": "orders", "4": "history", "?": "help", ":": "palette"}


_EXTRA = ("monitor", "allocation", "account", "search", "calendar", "trade")
_SHORTCUTS = dict(zip("567890", _EXTRA, strict=True))
_ORDER_ACTIONS = frozenset(("buy", "sell", "grid", "split", "cancel", "replace", "confirm", "clear", "status",
                            "review", "send", "revoke", "amend", "abort", "reconcile"))


class Workspace:
    """Maintain focus, draft and selection across sizes. Use one UI thread."""

    def __init__(self, commands: Iterable[CommandDescription] = ()) -> None:
        """Detach the host's read-only command metadata without invoking handlers."""

        self._commands = tuple(f"{spec.name}  {spec.help}" for spec in commands) or tuple(
            f"{name}  {title}" for name, title in _TITLES.items() if name not in ("help", "palette")
        )
        self._cleanup = ExitStack()
        self._Reset()

    def _Reset(self) -> None:
        """Retire all previous views and outstanding publication tickets."""

        cleanup, self._cleanup = self._cleanup, ExitStack()
        self.ticket = object()
        self._account: AccountRef | None = None
        self._source: LiveViews | None = None
        self._identity = ""
        self._notice = ""
        self._views: dict[str, tuple[str, ...]] = {}
        self._panels: dict[str, Panel] = {}
        self._stack: list[tuple[str, int]] = []
        self._status = "Disconnected | No feed | Age unknown"
        self.language = "en"
        self.local_time = True
        self.switch_profile = False
        self.replace_token = False
        self.view = "overview"
        self.focus = "command"
        self.draft = ""
        self.selected = 0
        cleanup.close()

    def Close(self) -> None:
        """Retire the session and release every attached view, including on EOF."""

        self._Reset()

    def Select(self, directory: AccountDirectory, *, row: int | None = None) -> None:
        """Bind a one-based accessible row from this snapshot, or its only open account."""

        self._Reset()
        if type(directory) is not AccountDirectory or type(directory.provider) is not str or not re.fullmatch(
            r"[a-zA-Z0-9._-]{1,24}", directory.provider
        ):
            raise ValueError("Invalid directory")
        selection = ResolveAccount(directory, provider=directory.provider, environment=directory.environment)
        if selection.directory is None:
            raise ValueError("Account unavailable")
        entries = tuple(entry for entry in directory.entries if entry.is_open and entry.access is not AccountAccess.NONE)
        if row is None:
            if selection.account is None:
                raise ValueError("Select an account")
            row_number = 1
        elif type(row) is int and 1 <= row <= len(entries):
            row_number = row
        else:
            raise ValueError("Invalid account row")
        entry = entries[row_number - 1]
        self._account = entry.account
        identifier = entry.account.account_id
        suffix = identifier[-3:] if len(identifier) > 3 and identifier[-3:].isascii() and identifier[-3:].isalnum() else ""
        self._identity = (
            f"{directory.provider} | {directory.environment.name} | Account {row_number} ***{suffix} | READ ONLY"
            f" | token {entry.access.value}"
        )
        self._notice = "Auto-selected the only accessible account." if row is None else "Operator selected the account."

    def TakeNotice(self) -> str:
        """Consume the selection message once, independently of repainting."""

        notice, self._notice = self._notice, ""
        return notice

    @property
    def live(self) -> bool:
        """Return whether the selected account has an attached market source."""

        return self._source is not None

    def BindLive(self, directory: AccountDirectory, source: LiveViews) -> None:
        """Start a separate workspace with exactly one verified read-only account."""

        if (directory.environment is not Environment.LIVE or len(directory.entries) != 1
                or directory.entries[0].access is not AccountAccess.READ_ONLY):
            raise ValueError("Expected a single read-only live account")
        self.Select(directory)
        self._source = source
        self._cleanup.callback(source.Close)
        identifier = directory.entries[0].account.account_id
        suffix = identifier[-3:] if len(identifier) > 3 and identifier[-3:].isascii() and identifier[-3:].isalnum() else ""
        self._identity = f"T-Invest | LIVE | READ ONLY | ***{suffix} | Acct 1 | token read-only"
        self._notice = "Configured account verified.   7 Account   F1 Help"

    def BindProfile(
        self, directory: AccountDirectory, source: LiveViews, mode: str, *, auto_selected: bool = False,
    ) -> None:
        """Keep sandbox and live trading distinct from the original read-only entry."""

        if mode == "readonly":
            self.BindLive(directory, source)
            return
        expected = {"sandbox": Environment.SANDBOX, "live": Environment.LIVE}.get(mode)
        if (directory.environment is not expected or len(directory.entries) != 1
                or directory.entries[0].access is not AccountAccess.FULL):
            raise ValueError("Invalid account or permission for this profile")
        self.Select(directory)
        self._source = source
        self._cleanup.callback(source.Close)
        account = directory.entries[0].account.account_id
        suffix = account[-3:] if len(account) > 3 and account[-3:].isascii() and account[-3:].isalnum() else ""
        name = "SANDBOX | VIRTUAL" if mode == "sandbox" else "LIVE | REAL ORDERS"
        self._identity = f"T-Invest | {name} | ***{suffix} | Acct 1 | token full"
        selection = "Auto-selected sandbox." if mode == "sandbox" and auto_selected else "Configured account verified."
        self._notice = selection + " Confirm each order separately."

    def Accepts(self, command: str) -> bool:
        """Limit dynamic commands to known verbs and reject controls."""

        if not self.live or not command or not command.isprintable():
            return False
        verb = command.split(" ", 1)[0]
        if verb == "export":
            return True
        if verb in _ORDER_ACTIONS:
            return self.view == "trade" or verb in ("buy", "sell", "grid", "split", "revoke", "amend")
        return verb in {"depth", "find", "search", "fav", "unfav", "sort", "allocation", "account", "lang", "time"}

    def Tickers(self) -> tuple[str, ...]:
        """Get bounded local completion data if this provider supports it."""

        symbols = getattr(self._source, "Tickers", None)
        return tuple(symbols()) if callable(symbols) else ()

    def LiveCommands(self) -> tuple[str, ...]:
        """Offer only current session tickers, never generic broker commands."""

        return self._source.Commands() if self._source else ()

    def Publish(self, ticket: object, view: str, lines: tuple[str, ...]) -> bool:
        """Apply prepared rows only to the same selection, even after reselecting it."""

        if ticket is not self.ticket or self._account is None or view not in _TITLES or view in ("help", "palette"):
            return False
        self._views[view] = tuple(lines)
        return True

    def Attach(self, ticket: object, name: str, panel: Panel) -> None:
        """Register a local, session-scoped panel with a single-word command."""

        reserved = {"back", "esc", "exit", "quit", "enter", "up", "down", "tab"}
        if (ticket is not self.ticket or self._account is None or not re.fullmatch("[a-z]{2,16}", name)
                or name in _TITLES or name in reserved or name in self._panels):
            raise ValueError("Invalid panel or expired selection")
        close = getattr(panel, "Close", None)
        if callable(close):
            self._cleanup.callback(close)
        self._panels[name] = panel

    def Status(self, ticket: object, *, connected: bool, streaming: bool, age_seconds: int | None) -> None:
        """Keep connectivity, delivery mode and data age independent of the brokerage environment."""

        if ticket is not self.ticket:
            return
        if age_seconds is not None and (type(age_seconds) is not int or age_seconds < 0):
            raise ValueError("Invalid observation age")
        age = "unknown" if age_seconds is None else f"{age_seconds}s"
        self._status = " | ".join(("Connected" if connected else "Disconnected",
                                   "Streaming" if streaming else "No stream", f"Age {age}"))

    def _Enabled(self, width: int, height: int) -> bool:
        """Never enable account controls with a clipped identity banner."""

        return bool(self._identity) and width >= max(60, len(self._identity)) and height >= 8

    def Enabled(self, width: int, height: int) -> bool:
        """Reserve the last column against wrapping and room for the full-screen controls."""

        return width >= 64 and height >= 12 and self._Enabled(width - 1, height)

    def Panels(self) -> tuple[str, ...]:
        """List the panels installed in this session without loading any new ones."""

        return _EXTRA if self.live else tuple(self._panels)

    def Preview(self, view: str) -> tuple[str, ...]:
        """Return cached display rows without selecting the view or reading the provider."""

        return self._views.get(view, ())

    def Frame(self, width: int, height: int) -> tuple[str, str, tuple[str, ...]]:
        """Return scope, feed status and rows for a content area without line-mode decorations."""

        if self._source is not None:
            status, data = self._source.Frame(self.view, width, height)
            return self._identity, status, self._Rows() if self.view in ("help", "palette") else data
        panel = self._panels.get(self.view)
        rows = panel.Render(width, height)[:height] if panel else self._Rows()
        return self._identity, self._status, rows

    def Handle(self, key: str, width: int, height: int) -> bool:
        """Handle submitted navigation words or adapter keys. False means leave the workspace."""

        command = key.strip().lower()
        if command.startswith("export "):
            command = "export " + key.strip()[7:]
        if command in ("exit", "quit", "q"):
            self._Reset()
            return False
        if not self._Enabled(width, height):
            return True
        target = _KEYS.get(command, command)
        if command in ("lang", "lang en", "lang ru"):
            self.language = command[5:] or ("ru" if self.language == "en" else "en")
            if self._source:
                self._source.Handle(self.view, "lang " + self.language)
            return True
        if command in ("time", "time local", "time utc"):
            self.local_time = command == "time local" if command != "time" else not self.local_time
            if self._source:
                self._source.Handle(self.view, "time local" if self.local_time else "time utc")
            return True
        if command in ("mode", "token"):
            if self._source and not self._source.CanSwitch():
                return True
            self.replace_token = command == "token"
            self.switch_profile = True
            return False
        if self.view == "help" and command in ("up", "down"):
            from tksbrokerapi.terminal_layout import HelpLimit

            limit = HelpLimit(self, width, height)
            self.selected = min(limit, max(0, self.selected + (1 if command == "down" else -1)))
            return True
        if self._source is not None:
            target = _SHORTCUTS.get(command, target)
            if (target not in _TITLES and target not in self.Panels()
                    and (command in self.LiveCommands() or self.Accepts(command)
                         or (command in ("up", "down", "enter", "left", "right") and self.view != "palette"))):
                result = self._source.Handle(self.view, command)
                if not result:
                    return True
                target = result
            if self.view in ("trade", "orders", "account") and target != self.view and (
                target in _TITLES or target in self.Panels() or command in ("back", "esc")
            ):
                self._source.Leave(self.view)
        if command.startswith("show ") and self.view in self._panels:
            self._panels[self.view].Handle(command[5:])
        elif target in _TITLES or target in self.Panels():
            if target != self.view:
                self._stack = [*self._stack[-15:], (self.view, self.selected)]
                self.view, self.selected = target, 0
        elif command in ("back", "esc"):
            if self._stack:
                self.view, self.selected = self._stack.pop()
        elif command == "tab":
            self.focus = "view" if self.focus == "command" else "command"
        elif self.view in self._panels:
            self._panels[self.view].Handle(command)
        elif command in ("up", "down"):
            count = len(self._Rows())
            self.selected = max(0, min(count - 1, self.selected + (1 if command == "down" else -1)))
        elif command == "enter" and self.view == "palette" and self._commands:
            choices = self._Rows()
            self.selected = min(self.selected, len(choices) - 1)
            self.draft = choices[self.selected].split("  ", 1)[0]
            self.focus = "command"
        else:
            raise ValueError("Unknown command. Type help.")
        return True

    def _Rows(self) -> tuple[str, ...]:
        """Provide help or rows for the current snapshot, without fetching anything."""

        if self.view == "help":
            return ("1 overview   2 depth   3 orders   4 history",
                    "tab focus   up/down select   back return   exit quit",
                    ": palette   enter copy command to draft",
                    *(f"{name}   {hint}" for name, hint in _HINTS.items() if name in self._panels))
        if self.view == "palette":
            if self.live:
                return (*self._commands, *self.Panels(), *self.LiveCommands())
            return (*self._commands, *(f"{name}  {_HINTS.get(name, '')}" for name in self._panels))
        return self._views.get(self.view, ("Unavailable",))

    def Render(self, width: int, height: int) -> tuple[str, ...]:
        """Render a bounded monochrome frame without touching focus, selection or draft."""

        if width < 1 or height < 1:
            return ()
        if not self._Enabled(width, height):
            return (_Fit("Disabled. Select an account or enlarge terminal.", width),)
        title = _TITLES.get(self.view, self.view)
        head = (self._identity, self._status, f"[{title}]   Focus {self.focus}")
        budget = height - len(head) - 2
        if self.view in self._panels:
            rows = self._panels[self.view].Render(width, budget)[:budget]
        else:
            lines = self._Rows()
            first = max(0, min(self.selected, len(lines) - 1) - budget + 1)
            rows = tuple(("> " if index == self.selected else "  ") + line
                         for index, line in enumerate(lines[first:first + budget], first))
        hints = (f"Draft: {self.draft}",) if self.draft else ()
        return tuple(_Fit(line, width) for line in (*head, *rows, "? help   back   exit", *hints))


_HINTS = {
    "chart": "h/l move   +/- zoom   i overlay   r reset",
    "monitor": "refresh next quote   pause   resume",
    "reports": "show calendar   show positions   show operations",
}


def DemoWorkspace() -> Workspace:
    """Build a synthetic, in-memory sandbox without reading configuration or credentials."""

    workspace = Workspace()
    account = AccountRef("DEMO", Environment.SANDBOX, "synthetic-001")
    entry = DirectoryEntry(account, True, AccountAccess.FULL)
    workspace.Select(AccountDirectory("DEMO", Environment.SANDBOX, (entry,), datetime.now(UTC), True, "fixture"))
    for name, line in (("overview", "AAA  2 units  200 RUB"), ("depth", "AAA  Bid 99 RUB  Ask 101 RUB"),
                       ("orders", "No open orders"), ("history", "AAA  BUY  2 units at 100 RUB")):
        workspace.Publish(workspace.ticket, name, (line,))
    for name in _HINTS:
        module = f"tksbrokerapi.terminal_{name}"
        if find_spec(module) is not None:
            factory = getattr(import_module(module), "Demo" + name.capitalize())
            workspace.Attach(workspace.ticket, name, factory())
    return workspace


def RunDemo(*, line: bool = False) -> int:
    """Run an offline demo in a TTY, falling back to lines for basic terminal hosts."""

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return 2
    workspace = DemoWorkspace()
    try:
        if not line:
            from tksbrokerapi.terminal_screen import RunScreen

            result = RunScreen(workspace)
            if result is not None:
                if workspace.switch_profile:
                    return (77 if workspace.replace_token else 75) + int(workspace.language == "ru")
                return result
        print("TKSBrokerAPI  |  Offline demo")
        print(workspace.TakeNotice())
        while True:
            print(*workspace.Render(*shutil.get_terminal_size()), sep="\n")
            print("demo> ", end="", flush=True)
            command = sys.stdin.readline(257)
            if not command:
                return 0
            if len(command) > 256 or not command.endswith("\n"):
                print("Input too long or incomplete.")
                return 2
            try:
                if not workspace.Handle(command, *shutil.get_terminal_size()):
                    return (77 if workspace.replace_token else 75) if workspace.switch_profile else 0
            except ValueError:
                print("Unavailable command. Type help.")
    except KeyboardInterrupt:
        return 130
    finally:
        workspace.Close()
