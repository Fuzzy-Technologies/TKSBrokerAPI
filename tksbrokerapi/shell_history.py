"""Session-local editing primitives for the read-only shell.

Feed keystrokes from a host with native history disabled. Never attach a second
history recorder. Only a separate, successful command dispatch may call Remember.
Discard the history and any search on provider, environment or account changes.
"""

from collections import deque
from dataclasses import dataclass, field

from tksbrokerapi.shell_discovery import Discovery


@dataclass(frozen=True, slots=True)
class Draft:
    """An editable buffer with a cursor measured in Unicode code points."""

    text: str = field(repr=False)
    cursor: int

    def __post_init__(self) -> None:
        """Require exact text and reject invalid positions without exposing contents."""

        if type(self.text) is not str or type(self.cursor) is not int:
            raise TypeError("draft requires text and an integer cursor")
        if not 0 <= self.cursor <= len(self.text):
            raise ValueError("cursor outside draft")


class ReverseSearch:
    """A temporary Ctrl+R search over a frozen newest-first list of safe entries."""

    def __init__(self, draft: Draft, entries: tuple[str, ...]) -> None:
        """Keep the original buffer separate from the query and the selected match."""

        self._draft = draft
        self._entries = entries
        self._query = ""
        self._index = -1
        self._match: str | None = None

    def Find(self, query: str) -> str | None:
        """Restart on every edit to the query, including backspace."""

        self._query = query.casefold()
        self._index = -1
        self._match = None
        return self.Older()

    def Older(self) -> str | None:
        """Step back on Ctrl+R. At the oldest match, keep that match selected."""

        for index in range(self._index + 1, len(self._entries)):
            if self._query in self._entries[index].casefold():
                self._index = index
                self._match = self._entries[index]
                break
        return self._match

    def Accept(self) -> Draft:
        """Copy the selected match into the editor without submitting it."""

        if self._match is None:
            return self.Cancel()
        return Draft(self._match, len(self._match))

    def Cancel(self) -> Draft:
        """Restore the exact text and cursor on Escape or interruption."""

        return self._draft


class SessionHistory:
    """Bounded in-memory history. No persistence or native input hooks."""

    def __init__(self, discovery: Discovery, *, limit: int = 100) -> None:
        """Use a zero limit to disable history entirely."""

        if type(limit) is not int or limit < 0:
            raise ValueError("history limit must be a non-negative integer")
        self._discovery = discovery
        self._entries: deque[str] = deque(maxlen=limit)

    def Remember(self, line: str) -> None:
        """Filter before storage and collapse consecutive identical queries."""

        safe = self._discovery.Recallable(line)
        if safe and (not self._entries or self._entries[-1] != safe):
            self._entries.append(safe)

    def Search(self, draft: Draft) -> ReverseSearch:
        """Start reverse search without recording the draft."""

        return ReverseSearch(draft, tuple(reversed(self._entries)))

    def Suffix(self, draft: Draft, *, color: bool) -> str:
        """Return a plain suffix for muted display only when it can be distinguished."""

        if color and draft.text and draft.cursor == len(draft.text):
            for entry in reversed(self._entries):
                if entry.startswith(draft.text):
                    return entry[draft.cursor:]
        return ""

    def Preview(self, draft: Draft, *, color: bool) -> str:
        """Render only the untyped part in ANSI bright black and restore foreground."""

        suffix = self.Suffix(draft, color=color)
        return f"\033[90m{suffix}\033[39m" if suffix else ""

    def Right(self, draft: Draft, *, color: bool) -> Draft:
        """Move one character or accept a visible suggestion at the end of the line."""

        if draft.cursor < len(draft.text):
            return Draft(draft.text, draft.cursor + 1)
        text = draft.text + self.Suffix(draft, color=color)
        return Draft(text, len(text))
