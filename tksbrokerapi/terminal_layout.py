"""Pure full-screen layout for the optional keyboard workspace.

The terminal adapter owns key handling, cursor placement and alternate-screen
lifetime. Every frame reserves the rightmost column to prevent a soft wrap.
"""

import re
import unicodedata

from tksbrokerapi.terminal_workspace import Workspace

_TITLES = {
    "overview": "Portfolio", "depth": "Order book", "orders": "Orders", "history": "Trade history",
    "palette": "Command palette", "help": "Commands", "chart": "Chart",
    "monitor": "Monitor / Watchlist", "reports": "Reports",
}
_EXAMPLES = {
    "depth": "Compare the best bid and ask",
    "monitor": "Watch prices change with refresh, pause and resume",
    "reports": "Explore holdings and the bond calendar",
}
_INK = "38;5;254;48;5;234"
_MUTED = "38;5;250;48;5;234"
_ACCENT = "1;38;5;51;48;5;234"
_BRAND = "1;38;5;232;48;5;51"
_BAR = "38;5;255;48;5;17"
_GREEN = "1;38;5;84;48;5;234"
_VIOLET = "1;38;5;147;48;5;234"
_NOTICE = "38;5;222;48;5;234"

_ASCII = str.maketrans("┌┬┐├┼┤└┴┘─│·█", "+++++++++-|.#")
_ROBOT = (
    r"    _/^^\_    ",
    r"  _/ o  o \_  ",
    r" <  _|__|_  > ",
    r" ] [|o  o|] [ ",
    r" <  |_==_|  > ",
    r"  \_/____\_/  ",
)
_TKS = (
    r" _____ _  __ ___ ",
    r"|_   _| |/ // __|",
    r"  | | | ' < \__ " + "\\",
    r"  |_| |_|\_\|___/",
)
_BROKER = (
    r" ___           _            _   ___ ___ ",
    r"| _ )_ _ ___ | |_____ _ _ /_\ | _ \_ _|",
    r"| _ \ '_/ _ \| / / -_) '_/ _ \|  _/| | ",
    r"|___/_| \___/|_\_\___|_|/_/ \_\_| |___|",
)
_SLOGAN = "The Trade Automation Platform"
_VALUES = "Technologies · Knowledge · Science"


def _Banner(width: int, height: int) -> tuple[tuple[str, str, str], ...]:
    """Keep the antenna robot, wordmark and straplines together when space permits."""

    if height < 7:
        return ()
    if width < 73 or height < 16:
        return (
            ("   o  o   ", "TKS", "BrokerAPI"),
            (" [|o  o|] ", _SLOGAN, ""),
            (r"  \_==_/  ", _VALUES, ""),
        )
    return (
        *((_ROBOT[i], _TKS[i], _BROKER[i]) for i in range(4)),
        (_ROBOT[4], " " + _SLOGAN, ""),
        (_ROBOT[5], " " + _VALUES, ""),
    )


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


def _Help(panels: tuple[str, ...], live: bool) -> tuple[str, ...]:
    """Describe only available commands and distinguish keys from typed words."""

    watch = "Select with Up/Down, open depth with Enter" if live else "Track prices and replay a quote gap"
    return (
        "1  overview        Portfolio and positions",
        "2  depth TICKER    Order book for the selected symbol" if live else "2  depth           Best bid and ask",
        "3  orders          Open orders",
        "4  history         Recent operations" if live else "4  history         Trade history",
        *((f"   monitor         {watch}", "                   refresh   pause   resume") if "monitor" in panels else ()),
        *(("   reports         show positions   show calendar",) if "reports" in panels else ()),
        "   :               Select a command, Enter to edit",
        "   exit            Leave the terminal",
    )


def _Box(rows: tuple[str, ...], width: int) -> tuple[str, ...]:
    """Enclose cached demo rows, preserving complete values and column alignment."""

    def Bound(row: str) -> str:
        """Pad by visible cell count rather than the number of characters."""

        value, used = _Clip(_Clean(row), width - 4)
        return "│ " + value + " " * (width - 4 - used) + " │"

    rule = "─" * (width - 2)
    if rows and all(row[15:16] == "│" for row in rows):
        return ("┌" + rule[:16] + "┬" + rule[17:] + "┐", *map(Bound, rows),
                "└" + rule[:16] + "┴" + rule[17:] + "┘")
    return ("┌" + rule + "┐", *map(Bound, rows), "└" + rule + "┘")


def Layout(
    workspace: Workspace, width: int, height: int, text: str, cursor: int, *, color: bool, message: str = "",
    suggestion: str = "", ascii_only: bool = False,
) -> tuple[tuple[str, ...], int, int]:
    """Return one bounded frame and zero-based cursor coordinates without I/O."""

    if width <= 1 or height <= 0:
        return (), 0, 0
    limit = width - 1
    frame: list[str] = []

    def Paint(value: str, style: str) -> str:
        """Use only locally defined SGR codes. Preserve identical text in monochrome."""

        if ascii_only:
            value = value.translate(_ASCII).encode("ascii", "replace").decode("ascii")
        return f"\x1b[{style}m{value}\x1b[0m" if color else value

    def Line(value: str = "", style: str = _INK, *, highlight: str = "", data: bool = False) -> None:
        """Make a single line occupy the writable width, including its background."""

        shown, size = _Clip(_Clean(value), limit)
        padded = shown + " " * (limit - size)
        if data and color:
            parts = []
            if re.search(r"\b(?:STALE|PAUSED|UNAVAILABLE|DELAYED)\b", shown, re.IGNORECASE):
                style = _NOTICE
            elif shown.lstrip(" │").startswith((">", "Spread")):
                style = _ACCENT
            for part in re.split(r"([┌┬┐├┼┤└┴┘─│]+|(?=\b(?:Bid|Ask)\b))", padded):
                if not part:
                    continue
                if part.startswith(("Bid", "Ask")) and style != _NOTICE:
                    style = _NOTICE if stale else _GREEN if part.startswith("Bid") else _VIOLET
                parts.append(Paint(part, _ACCENT if part[0] in "┌┬┐├┼┤└┴┘─│" else style))
            frame.append("".join(parts))
        elif highlight and highlight in shown:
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
    live = getattr(workspace, "live", False)
    view = workspace.view
    budget = height - 8
    content = limit - 4
    boxed = not live and view in ("depth", "orders", "history", "reports") and budget >= 6
    identity, status, rows = workspace.Frame(content - 4 if boxed else content, budget - 2 if boxed else budget)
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
        Line("  " + "─" * content, _ACCENT)
    title = _TITLES.get(view, view.capitalize())
    demo = identity.startswith("DEMO | SANDBOX |")
    hint = "Offline demo" if demo else workspace.focus.capitalize() + " focus"
    if live:
        hint = {"overview": "Up/Down select   Enter depth", "depth": "Up/Down change ticker",
                "orders": "Open orders   Up/Down scroll", "history": "Last 50 operations   Up/Down scroll",
                "help": "Esc back"}.get(view, "Read only")
    if view == "monitor":
        hint = "Up/Down select   Enter depth" if live else "refresh   pause   resume"
    Line("  " + title + " " * max(1, limit - len(title) - len(hint) - 4) + hint + "  ", _ACCENT)

    stale = bool(re.search(r"\b(?:STALE|PAUSED|DELAYED)\b", " ".join((status, *rows)), re.IGNORECASE))
    if view == "help":
        banner = _Banner(content, budget)
        if banner:
            for icon, left, right in banner:
                size = len(icon) + len(left) + len(right)
                frame.append(Paint("  " + icon, _GREEN) + Paint(left, _ACCENT)
                             + Paint(right, _VIOLET) + Paint(" " * (limit - size - 2), _INK))
            Line("  " + "─" * content, _ACCENT)
            budget -= len(banner) + 1
        rows = _Help(panels, live)
    if demo and view == "overview":
        facts = [f"Holdings       │ {row}" for row in rows]
        for key, label in (("depth", "Best prices"), ("orders", "Open orders"), ("history", "Trade history")):
            preview = workspace.Preview(key)
            if preview:
                facts.append(f"{label:<15}│ {preview[0]}")
        rows = tuple(facts)
        boxed = budget >= len(facts) + 2
    if boxed:
        rows = _Box(rows, content)
    selected = 0 if view in panels or (live and view != "palette") else min(workspace.selected, max(0, len(rows) - 1))
    first = max(0, selected - budget + 1)
    for index, row in enumerate(rows[first:first + budget], first):
        active = index == selected and view == "palette"
        Line(("  * " if active else "  ") + row, _BAR if active else _INK, data=not active and view != "help")

    if view == "overview" and demo and len(frame) + 4 <= height - 4:
        Line()
        Line("  Try a command and press Enter", _ACCENT)
        actions = [(name, _EXAMPLES[name]) for name in ("depth", *panels) if name in _EXAMPLES]
        actions.append(("help", "See commands and keyboard shortcuts"))
        for key, action in actions[:height - 4 - len(frame)]:
            Line(f"    {key:<16}{action}", _MUTED, highlight=key)

    while len(frame) < height - 4:
        Line()
    if demo and status == "Disconnected | No feed | Age unknown":
        status = "Sample data   |   No broker connection   |   Trading disabled"
    Line("  " + status, _NOTICE if stale else _MUTED)
    Line("  " + message, _NOTICE)
    tab = "Tab Complete" if text else "Tab Next view"
    escape = "Esc Clear" if text else "Esc Back"
    search = "Ctrl+R Search   " if limit >= 68 else ""
    shortcuts = f"F1 Help   {tab}   {search}{escape}   Ctrl+C Exit"
    Line("  " + shortcuts, _BAR)
    prefix = "  tks> "
    if ascii_only:
        text = text.encode("ascii", "replace").decode("ascii")
    visible, column = _Input(text, cursor, limit - len(prefix))
    if color and suggestion and cursor == len(text):
        space = limit - len(prefix) - column
        hint, used = _Clip(_Clean(suggestion), space)
        frame.append(Paint(prefix + visible, _ACCENT) + Paint(hint + " " * (space - used), _MUTED))
    else:
        Line(prefix + visible, _ACCENT)
    return tuple(frame), height - 1, len(prefix) + column
