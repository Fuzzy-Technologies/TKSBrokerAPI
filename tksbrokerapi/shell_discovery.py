"""Local command discovery for one read-only shell context.

Build from registry.Commands(), granted capabilities and a local listing snapshot.
Discard the instance, including its history, when switching sessions. No connector,
dispatcher, native line editor, logging or storage is involved.
"""

import re
import shlex
from bisect import bisect_left
from collections.abc import Iterable
from dataclasses import dataclass
from difflib import SequenceMatcher, get_close_matches
from typing import Protocol


class ParameterDescription(Protocol):
    """Read-only subset of the registry's positional parameter metadata."""

    @property
    def name(self) -> str:
        """Return the positional argument name."""
        ...

    @property
    def help(self) -> str:
        """Describe the expected value."""
        ...


class CommandDescription(Protocol):
    """Consume registry descriptions without retaining any query handlers."""

    @property
    def name(self) -> str:
        """Return the canonical spelling."""
        ...

    @property
    def aliases(self) -> tuple[str, ...]:
        """Return exact alternative spellings."""
        ...

    @property
    def parameters(self) -> tuple[ParameterDescription, ...]:
        """Describe arguments in parser order."""
        ...

    @property
    def capability(self) -> str:
        """Return the required provider capability."""
        ...

    @property
    def access(self) -> str:
        """Return the operation's side-effect class."""
        ...

    @property
    def help(self) -> str:
        """Describe the command for the operator."""
        ...


@dataclass(frozen=True, slots=True)
class Listing:
    """One local symbol, scoped to its provider and trading board."""

    provider: str
    board: str
    symbol: str


@dataclass(frozen=True, slots=True)
class Suggestion:
    """Show a candidate with context. A missing replacement means display only."""

    label: str
    detail: str
    replacement: str | None


_SYMBOL = re.compile(r"[A-Za-z0-9][A-Za-z0-9@._-]{0,31}")
_INSTRUMENTS = frozenset({"symbol", "ticker", "instrument"})


def _Rank(prefix: str, candidate: str) -> float:
    """Prefer exact and prefix matches before bounded typo matching."""

    key, name = prefix.casefold(), candidate.casefold()
    if name == key:
        return 3
    if name.startswith(key):
        return 2
    if len(key) < 3 or len(key) > 64:
        return 0
    return SequenceMatcher(None, key, name, autojunk=False).ratio()


def _Tokens(line: str) -> list[str] | None:
    """Reject controls, paste across lines and incomplete shell quoting."""

    if len(line) > 1024 or (line and not line.isprintable()):
        return None
    try:
        return shlex.split(line)
    except ValueError:
        return None


class Discovery:
    """Read-only, capability-filtered metadata for a single shell context."""

    def __init__(
        self,
        commands: Iterable[CommandDescription],
        capabilities: Iterable[str],
        listings: Iterable[Listing],
        *,
        provider: str,
        board: str | None = None,
    ) -> None:
        """Index one provider and optional board. Reject ambiguous command metadata."""

        granted = frozenset(capabilities)
        self._commands: dict[str, CommandDescription] = {}
        for command in commands:
            if command.access != "read" or command.capability not in granted:
                continue
            for name in (command.name, *command.aliases):
                if name in self._commands:
                    raise ValueError("ambiguous command or alias")
                self._commands[name] = command

        self._boards: dict[str, set[str]] = {}
        for entry in listings:
            if (
                entry.provider == provider and (board is None or entry.board == board)
                and _SYMBOL.fullmatch(entry.symbol) and _SYMBOL.fullmatch(entry.board)
            ):
                self._boards.setdefault(entry.symbol, set()).add(entry.board)
        self._symbols = sorted((name.casefold(), name) for name in self._boards)

    def _Symbols(self, prefix: str) -> list[str]:
        """Use indexed prefix lookup first. Fall back to spelling hints on a miss."""

        key = prefix.casefold()
        start = bisect_left(self._symbols, (key, ""))
        hits = [name for folded, name in self._symbols[start:start + 20] if folded.startswith(key)]
        if hits or not 3 <= len(key) <= 32:
            return hits
        nearby = get_close_matches(key, (folded for folded, _ in self._symbols), n=20)
        return [name for folded, name in self._symbols if folded in nearby]

    def Help(self, line: str) -> str | None:
        """Resolve exact command names and aliases. Show the next positional argument."""

        tokens = _Tokens(line)
        if not tokens or (command := self._commands.get(tokens[0])) is None:
            return None
        index = len(tokens) - (1 if line.endswith(" ") else 2)
        if 0 <= index < len(command.parameters):
            parameter = command.parameters[index]
            return f"{parameter.name} — {parameter.help}"
        return command.help

    def Complete(self, line: str) -> tuple[Suggestion, ...]:
        """Suggest edits for a line ending at the cursor. Never infer an alias or board."""

        head, separator, word = line.rpartition(" ")
        if _Tokens(head) is None:
            return ()
        quote = word[:1] if word.startswith(("'", '"')) else ""
        tokens = _Tokens(line)
        if tokens is None and quote:
            tokens = _Tokens(line + quote)
        if tokens is None or (word and not tokens):
            return ()

        prefix = tokens[-1] if word else ""
        before = tokens[:-1] if word else tokens
        matches: list[tuple[float, Suggestion]] = []
        if not before:
            if prefix.startswith("-") and prefix not in self._commands:
                return ()
            for name, command in self._commands.items():
                if (name != command.name or prefix in self._commands) and name != prefix:
                    continue
                rank = _Rank(prefix, name)
                if rank >= 0.6:
                    matches.append((rank, Suggestion(name, command.help, name)))
        else:
            current = self._commands.get(before[0])
            if current is None or len(before) > len(current.parameters):
                return ()
            parameter = current.parameters[len(before) - 1]
            # Names describe ordered arguments. Do not invent unsupported CLI flags.
            if parameter.name.startswith(prefix.lstrip("-")):
                matches.append((4, Suggestion(parameter.name, parameter.help, None)))
            if parameter.name in _INSTRUMENTS:
                for symbol in self._Symbols(prefix):
                    boards = self._boards[symbol]
                    rank = _Rank(prefix, symbol)
                    if rank < 0.6:
                        continue
                    replacement = symbol if len(boards) == 1 else None
                    for venue in boards:
                        matches.append((rank, Suggestion(symbol, venue, replacement)))

        def SortKey(item: tuple[float, Suggestion]) -> tuple[float, str, str]:
            """Resolve ties independently of catalogue order."""

            rank, suggestion = item
            return -rank, suggestion.label, suggestion.detail

        result = []
        for _, item in sorted(matches, key=SortKey)[:20]:
            edit = None if item.replacement is None else head + separator + quote + item.replacement + quote
            result.append(Suggestion(item.label, item.detail, edit))
        return tuple(result)

    def Recallable(self, line: str) -> str | None:
        """Rebuild only approved queries from known fields after successful dispatch.

        Unknown commands, identifiers, arbitrary arguments and order instructions
        have no representation in history. Extend this allowlist deliberately.
        """

        tokens = _Tokens(line)
        if not tokens or (command := self._commands.get(tokens[0])) is None:
            return None
        name = command.name
        if not command.parameters and len(tokens) == 1:
            return name
        if len(tokens) != 2 or len(command.parameters) != 1:
            return None
        value = tokens[1]
        parameter = command.parameters[0].name
        if name == "deals" and parameter == "days" and re.fullmatch(r"[1-9][0-9]{0,3}", value) and int(value) <= 3650:
            return f"{name} {value}"
        if (
            name in {"info", "depth", "search"} and parameter in _INSTRUMENTS
            and len(self._boards.get(value, ())) == 1
        ):
            return f"{name} {value}"
        return None
