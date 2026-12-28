"""Edit a finite set of navigation commands without invoking a shell or saving raw input."""

from tksbrokerapi.terminal_workspace import _ORDER_ACTIONS, _SHORTCUTS, Workspace

_VIEWS = ("overview", "depth", "orders", "history")
_ACTIONS = {
    "chart": ("left", "right", "home", "end", "h", "l", "+", "-", "i", "r"),
    "monitor": ("pause", "refresh", "resume", "up", "down"),
    "reports": ("show orders", "show positions", "show operations", "show calendar", "show allocation", "show report",
                "up", "down"),
}
_ALIASES = {"1": "overview", "2": "depth", "3": "orders", "4": "history", "?": "help", ":": "palette",
            "esc": "back", "quit": "exit", "q": "exit"}


class Editor:
    """One bounded draft and command-name history per workspace ticket."""

    def __init__(self, workspace: Workspace) -> None:
        """Attach to the selected session. The host owns raw keyboard input."""

        self.workspace = workspace
        self._Reset()

    def _Reset(self) -> None:
        """Drop all editable state and history when the selected account changes."""

        workspace = self.workspace
        self._ticket = workspace.ticket
        self._history: list[str] = []
        self._restore = ""
        self._index = 0
        self._armed = False
        self._menu: tuple[str, ...] = ()
        self._selected = 0
        self._query: str | None = None
        self._matches: list[str] = []
        self.text = ""
        self.cursor = 0
        self.message = workspace.TakeNotice()

    def _Replace(self, value: str) -> None:
        """Move the caret to the end of a new draft."""

        self.text, self.cursor = value, len(value)

    def _Choices(self) -> tuple[str, ...]:
        """Offer only installed, local commands for the current view."""

        actions = self.workspace.LiveCommands() if self.workspace.live else _ACTIONS.get(self.workspace.view, ())
        return (*_VIEWS, *self.workspace.Panels(), "help", "palette", "back", "exit",
                "mode", "token", "time", "lang", *actions)

    def Suggestion(self) -> str:
        """Return a provisional suffix only for a safe command used in this context."""

        if not self.text or self.cursor != len(self.text) or self._query is not None:
            return ""
        for item in reversed(self._history):
            if item.startswith(self.text) and item in self._Choices():
                return item[len(self.text):]
        return ""

    def _Candidates(self) -> tuple[str, ...]:
        """Complete grammar and locally cached symbols without issuing a search."""

        if not self.text or self._query is not None or self.cursor != len(self.text):
            return ()
        prefix = self.text.lower()
        verb, space, _ = prefix.partition(" ")
        choices = list(self._Choices())
        choices.extend(("lang en", "lang ru", "time local", "time utc"))
        if self.workspace.live:
            choices.extend(name for name in sorted(_ORDER_ACTIONS) if self.workspace.Accepts(name))
            if not space or verb in ("depth", "find", "search", "fav", "unfav"):
                base = verb + space if space else ""
                choices.extend(base + symbol for symbol in self.workspace.Tickers())
            words = prefix.split(" ")
            if space and verb in ("grid", "split"):
                choices.extend((verb + " buy", verb + " sell"))
            if space and words and verb in ("buy", "sell", "split", "replace"):
                index = {"buy": 2, "sell": 2, "split": 4, "replace": 3}[verb]
                if len(words) == index + 1 and all(words[:index]) and words[index - 1].isdecimal():
                    base = " ".join(words[:index]) + " "
                    kinds = ("market", "limit", "stop", "stop-limit", "stop-loss", "take-profit")
                    choices.extend(base + kind for kind in kinds)
        unique: dict[str, str] = {}
        for choice in choices:
            key = choice.lower()
            if key.startswith(prefix) and (space or " " not in key):
                unique[key] = choice
        return tuple(unique.values())

    def Hints(self, width: int, height: int) -> tuple[str, ...]:
        """Show five inline matches or an expanded keyboard list after a second Tab."""

        if self.workspace.ticket is not self._ticket or self.message:
            return ()
        if self._menu:
            count = max(1, height - 11)
            first = (self._selected // count) * count
            title = "↑↓ Выбор  Enter Вставить  Esc Закрыть" if self.workspace.language == "ru" else (
                "↑↓ Select  Enter Copy  Esc Close")
            return (f"{self._selected + 1}/{len(self._menu)}   {title}",
                    *(("> " if i == self._selected else "  ") + word
                      for i, word in enumerate(self._menu[first:first + count], first)))
        matches = self._Candidates()
        if self.workspace.live and not matches:
            verb = self.text.partition(" ")[0].lower()
            if verb in ("buy", "sell") and len(self.text.split()) <= 2:
                return (("Лоты   Enter Предпросмотр по рынку   ·   или limit ЦЕНА" if self.workspace.language == "ru"
                         else "Lots   Enter Market preview   ·   or limit PRICE"),)
            if verb == "split" and len(self.text.split()) <= 2:
                return ("split buy 11 4 limit 100   →   4 + 4 + 3",)
            if verb == "grid" and len(self.text.split()) <= 2:
                return ("grid buy 2 levels 100 99 97",)
        if not matches or (len(matches) == 1 and matches[0].lower() == self.text.lower()):
            return ()
        shown = list(matches[:5])
        while len(shown) > 1 and len("   ".join(shown)) > width - 18:
            shown.pop()
        more = "   …  Tab Tab" if len(matches) > len(shown) else ""
        return ("   ".join(shown) + more,)

    def _Complete(self, width: int, height: int) -> None:
        """Cycle views on an empty draft or complete the prefix without submitting it."""

        if not self.text:
            views = (*_VIEWS, *self.workspace.Panels())
            current = views.index(self.workspace.view) if self.workspace.view in views else -1
            self.workspace.Handle(views[(current + 1) % len(views)], width, height)
            return
        matches = self._Candidates()
        if not matches:
            self.message = "Нет совпадений" if self.workspace.language == "ru" else "No matches"
            return
        if self._armed and len(matches) > 1:
            self._menu = matches
            self._selected = 0
            return
        prefix = matches[0]
        for item in matches[1:]:
            while not item.lower().startswith(prefix.lower()):
                prefix = prefix[:-1]
        self._Replace(prefix)
        self._armed = True

    def _Search(self, key: str) -> None:
        """Ctrl+R searches only successful command names. Enter copies and Esc cancels."""

        if key in ("escape", "return"):
            if key == "return" and self._matches:
                self._Replace(self._matches[0])
            self._query = None
            self.message = ""
            return
        if key == "search" and self._query is not None:
            if len(self._matches) > 1:
                self._matches.append(self._matches.pop(0))
        else:
            query = self._query or ""
            if key == "backspace":
                query = query[:-1]
            elif len(key) == 1 and key.isprintable() and len(query) < 48:
                query += key
            self._query = query
            self._matches = [entry for entry in reversed(self._history) if query.lower() in entry]
        match = self._matches[0] if self._matches else "no match"
        self.message = (f"Поиск [{self._query}]  {match}    Enter выбрать   Esc отмена" if self.workspace.language == "ru"
                        else f"Find [{self._query}]  {match}    Enter copy   Esc cancel")

    def _Submit(self, width: int, height: int) -> bool:
        """Translate safe navigation words into workspace operations, rejecting arbitrary input."""

        token = self.text.strip().lower()
        command = _ALIASES.get(token, token)
        if token.startswith("export "):
            command = "export " + self.text.strip()[7:]
        if self.workspace.live:
            command = _SHORTCUTS.get(command, command)
            if (token and command == token and command not in self._Choices() and not self.workspace.Accepts(command)
                    and token.upper() in self.workspace.Tickers()):
                target = "depth " if "depth " + token in self.workspace.LiveCommands() else "find "
                command = target + token
            if not command and self.workspace.view in ("overview", "monitor", "search"):
                command = "enter"
        self._Replace("")
        self._index = len(self._history)
        if not command and self.workspace.view == "palette":
            command = "enter"
        if not command:
            return True
        local = ("tab", "up", "down", "enter") if self.workspace.view == "palette" else ("tab",)
        if (command not in self._Choices() and command not in local and not self.workspace.Accepts(command)
                and not (command == "enter" and self.workspace.live)):
            self.message = ("Неизвестная команда. F1 — помощь." if self.workspace.language == "ru"
                            else "Unavailable command. Press F1 for help.")
            return True
        if not self.workspace.Handle(command, width, height):
            return False
        if command == "enter" and self.workspace.view == "palette":
            self._Replace(self.workspace.draft)
            self.workspace.draft = ""
        elif (" " not in command and command in self._Choices() and self._history[-1:] != [command]
              and command.split()[0] in (*_VIEWS, *self.workspace.Panels(), "help", "palette", "back")):
            self._history = [*self._history[-63:], command]
        self._index = len(self._history)
        return True

    def Key(self, key: str, width: int, height: int) -> bool:
        """Consume a decoded character or control key. Return False for a clean exit."""

        if self.workspace.ticket is not self._ticket:
            self._Reset()
        if key == "interrupt":
            raise KeyboardInterrupt
        if key == "eof" and not self.text:
            return False
        if not self.workspace.Enabled(width, height):
            return key != "q"
        self.message = ""
        if self._menu:
            if key in ("up", "down", "complete"):
                self._selected = (self._selected + (-1 if key == "up" else 1)) % len(self._menu)
                return True
            if key == "return":
                self._Replace(self._menu[self._selected])
            self._menu = ()
            self._armed = False
            if key in ("return", "escape"):
                return True
        if key != "complete":
            self._armed = False
        if self._query is not None or key == "search":
            self._Search(key)
        elif key == "return":
            return self._Submit(width, height)
        elif key == "escape":
            if self.text:
                self._Replace("")
            else:
                self.workspace.Handle("back", width, height)
        elif key in ("time", "lang"):
            self.workspace.Handle(key, width, height)
        elif key == "help":
            self.workspace.Handle("help", width, height)
        elif key == "complete":
            self._Complete(width, height)
        elif not self.text and self.workspace.live and self.workspace.view == "monitor" and key in ("insert", "+"):
            self.workspace.Handle("search", width, height)
            self._Replace("find ")
        elif not self.text and self.workspace.live and self.workspace.view == "monitor" and key in ("delete", "-"):
            self.workspace.Handle("unfav", width, height)
        elif not self.text and self.workspace.live and self.workspace.view == "account" and key in ("i", "I"):
            self.workspace.Handle("account id", width, height)
        elif not self.text and (
            (self.workspace.view in ("allocation", "account", "search") and key in ("left", "right"))
            or (self.workspace.view == "chart" and key in ("left", "right", "home", "end", "+", "-"))
        ):
            self.workspace.Handle(key, width, height)
        elif key in ("up", "down"):
            if not self.text and (self.workspace.live or self.workspace.view in ("palette", "monitor", "reports", "help")):
                self.workspace.Handle(key, width, height)
            elif self._history:
                if self._index == len(self._history):
                    self._restore = self.text
                self._index = min(len(self._history), max(0, self._index + (1 if key == "down" else -1)))
                self._Replace((*self._history, self._restore)[self._index])
        elif key == "left":
            self.cursor = max(0, self.cursor - 1)
        elif key == "right":
            suffix = self.Suggestion()
            if suffix:
                self._Replace(self.text + suffix)
            else:
                self.cursor = min(len(self.text), self.cursor + 1)
        elif key in ("home", "end"):
            self.cursor = 0 if key == "home" else len(self.text)
        elif key in ("delete", "eof"):
            self.text = self.text[:self.cursor] + self.text[self.cursor + 1:]
        elif key == "backspace" and self.cursor:
            self.text = self.text[:self.cursor - 1] + self.text[self.cursor:]
            self.cursor -= 1
        elif len(key) == 1 and key.isprintable() and len(self.text) < 256:
            self._index = len(self._history)
            self.text = self.text[:self.cursor] + key + self.text[self.cursor:]
            self.cursor += 1
        return True
