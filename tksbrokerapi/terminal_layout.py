"""Pure full-screen layout for the optional keyboard workspace.

The terminal adapter owns key handling, cursor placement and alternate-screen
lifetime. Every frame reserves the rightmost column to prevent a soft wrap.
"""

import unicodedata

from tksbrokerapi.terminal_workspace import Workspace

_TITLES = {
    "overview": "Portfolio", "depth": "Order book", "orders": "Orders", "history": "Trade history",
    "palette": "Command palette", "help": "Commands", "chart": "Chart",
    "monitor": "Monitor", "reports": "Reports",
}
_EXAMPLES = {
    "chart": "Inspect candles, fills and indicators",
    "monitor": "Replay quotes and a feed interruption",
    "reports": "Explore holdings and the bond calendar",
}
_INK = "38;5;254;48;5;234"
_MUTED = "38;5;250;48;5;234"
_ACCENT = "1;38;5;81;48;5;234"
_BRAND = "1;38;5;232;48;5;81"
_BAR = "38;5;255;48;5;24"
_NOTICE = "38;5;222;48;5;234"


def _Clean(text: str) -> str:
    """Replace control sequences and format controls before measuring or decorating."""

    return "".join(char if char.isprintable() else "?" for char in text)


def _Cells(char: str) -> int:
    """Estimate printed width of one sanitized Unicode code point."""

    if unicodedata.combining(char):
        return 0
    return 2 if unicodedata.east_asian_width(char) in ("W", "F") else 1


def _Clip(text: str, width: int) -> tuple[str, int]:
    """Take a printable prefix and return the number of cells it occupies."""

    count = 0
    for index, char in enumerate(text):
        size = _Cells(char)
        if count + size > width:
            return text[:index], count
        count += size
    return text, count


def _Input(text: str, cursor: int, width: int) -> tuple[str, int]:
    """Scroll the input horizontally, keeping a visible cell for the insertion point."""

    cursor = max(0, min(len(text), cursor))
    text = _Clean(text)
    start, column = cursor, 0
    while start:
        size = _Cells(text[start - 1])
        if column + size >= width:
            break
        start -= 1
        column += size
    return _Clip(text[start:], width)[0], column


def _Help(panels: tuple[str, ...]) -> tuple[str, ...]:
    """Describe only available commands and distinguish keys from typed words."""

    examples = {
        "chart": "Left / Right move   + / - zoom   i overlay   r reset",
        "monitor": "pause   refresh   resume",
        "reports": "show positions   show operations   show calendar",
    }
    return (
        "1  overview    Portfolio and quick start",
        "2  depth       Best bid and ask",
        "3  orders      Open orders",
        "4  history     Trades in the selected account",
        *(f"   {name:<12}{examples[name]}" for name in panels if name in examples),
        "   :           Open the palette and press Enter to edit a command",
        "   Ctrl+R      Search command history",
        "   Tab         Switch views or complete a partial command",
        "   Esc         Clear the input or return to the previous view",
        "   exit        Leave the terminal",
    )


def Layout(
    workspace: Workspace, width: int, height: int, text: str, cursor: int, *, color: bool, message: str = "",
    suggestion: str = "",
) -> tuple[tuple[str, ...], int, int]:
    """Return one bounded frame and zero-based cursor coordinates without I/O."""

    if width <= 1 or height <= 0:
        return (), 0, 0
    limit = width - 1
    frame: list[str] = []

    def Paint(value: str, style: str) -> str:
        """Use only locally defined SGR codes. Preserve identical text in monochrome."""

        return f"\x1b[{style}m{value}\x1b[0m" if color else value

    def Line(value: str = "", style: str = _INK, *, highlight: str = "") -> None:
        """Make a single line occupy the writable width, including its background."""

        shown, size = _Clip(_Clean(value), limit)
        padded = shown + " " * (limit - size)
        if highlight and highlight in shown:
            left, active, right = padded.partition(highlight)
            frame.append(Paint(left, style) + Paint(active, _BRAND) + Paint(right, style))
        else:
            frame.append(Paint(padded, style))

    if not workspace.Enabled(width, height):
        Line(" TKSBrokerAPI", _BRAND)
        if height > 1:
            Line(" Controls disabled. Resize to 80x24 or press q to exit.", _NOTICE)
        while len(frame) < height:
            Line()
        return tuple(frame), height - 1, 0

    panels = workspace.Panels()
    view = workspace.view
    budget = height - 8
    identity, status, rows = workspace.Frame(limit - 4, budget)
    brand = "  TKSBrokerAPI  "
    compact = len(identity) + len(brand) + 2 > limit
    if compact:
        Line(brand, _BRAND)
        Line(identity, _BAR)
    else:
        frame.append(Paint(brand, _BRAND) + Paint(identity.rjust(limit - len(brand) - 1) + " ", _BAR))

    # The same brackets mark the active page on a monochrome terminal.
    tabs = {"overview": "1 Portfolio", "depth": "2 Depth", "orders": "3 Orders", "history": "4 History"}
    if limit < 76:
        tabs = {"overview": "1 Home", "depth": "2 Book", "orders": "3 Orders", "history": "4 Trades"}
    tabs.update((name, name) for name in panels)
    separator = "   " if limit >= 90 else "  " if limit >= 75 else " "
    active_tab = f"[{tabs[view]}]" if view in tabs else ""
    navigation = separator.join(active_tab if name == view else label for name, label in tabs.items())
    Line(" " + navigation, _MUTED, highlight=active_tab)
    if not compact:
        Line()
    title = _TITLES.get(view, view.capitalize())
    demo = identity.startswith("DEMO | SANDBOX |")
    hint = "Offline demo" if demo else workspace.focus.capitalize() + " focus"
    Line("  " + title + " " * max(1, limit - len(title) - len(hint) - 4) + hint + "  ", _ACCENT)

    if view == "help":
        rows = _Help(panels)
    selected = 0 if view in panels else min(workspace.selected, max(0, len(rows) - 1))
    first = max(0, selected - budget + 1)
    for index, row in enumerate(rows[first:first + budget], first):
        active = index == selected and (view == "palette" or (workspace.focus == "view" and view not in panels))
        if view == "overview":
            label = "Holdings" if index == 0 else ""
            row = f"{label:<16}{row}" if len(row) + 20 <= limit else row
        Line(("  * " if active else "    ") + row, _BAR if active else _INK)

    if view == "overview":
        for key, label in (("depth", "Best prices"), ("orders", "Open orders"), ("history", "Trade history")):
            preview = workspace.Preview(key)
            if preview and len(frame) < height - 4:
                Line(f"    {label:<16}{preview[0]}")
        if len(frame) + 4 <= height - 4:
            Line()
            Line("  Try a command and press Enter", _ACCENT)
            actions = [(name, _EXAMPLES[name]) for name in panels if name in _EXAMPLES]
            actions.append(("help", "See commands and keyboard shortcuts"))
            for key, action in actions[:height - 4 - len(frame)]:
                Line(f"    {key:<16}{action}")

    while len(frame) < height - 4:
        Line()
    if demo and status == "Disconnected | No feed | Age unknown":
        status = "Sample data   |   No broker connection   |   Trading disabled"
    Line("  " + status, _MUTED)
    Line("  " + message, _NOTICE)
    tab = "Tab Complete" if text else "Tab Next view"
    escape = "Esc Clear" if text else "Esc Back"
    search = "Ctrl+R Search   " if limit >= 68 else ""
    shortcuts = f"F1 Help   {tab}   {search}{escape}   Ctrl+C Exit"
    Line("  " + shortcuts, _BAR)
    prefix = "  tks> "
    visible, column = _Input(text, cursor, limit - len(prefix))
    if color and suggestion and cursor == len(text):
        space = limit - len(prefix) - column
        hint, used = _Clip(_Clean(suggestion), space)
        frame.append(Paint(prefix + visible, _ACCENT) + Paint(hint + " " * (space - used), _MUTED))
    else:
        Line(prefix + visible, _ACCENT)
    return tuple(frame), height - 1, len(prefix) + column
