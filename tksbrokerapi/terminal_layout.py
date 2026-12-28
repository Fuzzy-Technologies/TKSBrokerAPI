"""Pure full-screen layout for the optional keyboard workspace.

The terminal adapter owns key handling, cursor placement and alternate-screen
lifetime. Every frame reserves the rightmost column to prevent a soft wrap.
"""

import re
import unicodedata
from functools import cache

from tksbrokerapi.terminal_workspace import Workspace

_TABS = {
    "overview": ("1 Portfolio", "1 Портфель"), "depth": ("2 Depth", "2 Стакан"),
    "orders": ("3 Orders", "3 Заявки"), "history": ("4 History", "4 История"),
    "monitor": ("5 Monitor", "5 Монитор"), "allocation": ("6 Allocation", "6 Структура"),
    "account": ("7 Account", "7 Счёт"), "search": ("8 Search", "8 Поиск"),
    "calendar": ("9 Calendar", "9 Календарь"), "trade": ("0 Trade", "0 Торговля"),
}
_TITLES = {
    "overview": ("Portfolio positions", "Позиции портфеля"), "depth": ("Order book", "Стакан заявок"),
    "history": ("Recent operations", "Последние операции"),
    "help": ("Commands", "Команды"), "palette": ("Command palette", "Палитра команд"),
    "monitor": ("Quotes & favorites", "Котировки и избранное"),
    "allocation": ("Portfolio breakdown", "Структура портфеля"),
    "account": ("Account & access", "Счёт и доступ"), "search": ("Instrument search", "Поиск инструментов"),
    "calendar": ("Payment calendar", "Календарь выплат"),
    "trade": ("Order ticket", "Торговая заявка"), "chart": ("Chart", "График"), "reports": ("Reports", "Отчёты"),
}
_HINTS = {
    "overview": ("↑↓ Select   Enter Order book", "↑↓ Выбор   Enter Открыть стакан"),
    "monitor": ("↑↓ Select  Enter Book  Ins/+ Find  Del/- Unstar", "↑↓ Выбор  Enter Стакан  Ins/+ Поиск  Del/- Снять *"),
    "depth": ("↑↓ Change ticker", "↑↓ Сменить тикер"),
    "orders": ("↑↓ Scroll", "↑↓ Прокрутка"),
    "history": ("↑↓ Scroll", "↑↓ Прокрутка"),
    "allocation": ("←→ Group by   ↑↓ Scroll", "←→ Группировка   ↑↓ Прокрутка"),
    "account": ("←→ Section  ↑↓ Scroll  I Show/hide ID (15s)", "←→ Раздел  ↑↓ Листать  I Показать/скрыть ID (15 с)"),
    "search": ("↑↓ Select   ←→ Board   Enter Add", "↑↓ Выбор   ←→ Режим   Enter Добавить"),
    "calendar": ("↑↓ Scroll", "↑↓ Прокрутка"),
    "trade": ("↑↓ Instrument   8 Search", "↑↓ Инструмент   8 Поиск"),
    "palette": ("↑↓ Select   Enter Edit", "↑↓ Выбор   Enter Вставить"),
}
_TIPS = {
    "overview": ("Type a view number or command, then press Enter. Try 5.",
                 "Введите номер или команду и нажмите Enter. Пример — 5"),
    "monitor": ("* Favorite   Del/- removes the star and keeps holdings",
                "* Избранное   Del/- снимает метку, позиции сохраняются"),
    "search": ("find TMON@ + Enter   Enter on a result returns to Monitor",
               "find TMON@ + Enter   Enter на результате откроет монитор"),
    "trade": ("buy 2 / sell 1   Market preview   ·   8 Search → Enter → 0",
              "buy 2 / sell 1   Просмотр по рынку   ·   8 Поиск → Enter → 0"),
    "depth": ("buy 2 / sell 1   Preview a market order for the selected ticker",
              "buy 2 / sell 1   Предпросмотр по рынку для выбранной бумаги"),
    "allocation": ("Try allocation sector for a breakdown by industry. F1 More",
                   "Введите allocation sector для разбивки по отраслям. F1 Ещё"),
    "account": ("mode Profiles   token Change key using hidden input only",
                "mode Профили   token Смена ключа через скрытый ввод"),
    "help": ("Numbers and commands need Enter. Hotkeys work immediately.",
             "Номер или команда — затем Enter. Клавиши работают сразу."),
}
_EXAMPLES = {
    "depth": ("Compare the best bid and ask", "Сравнить лучшие цены покупки и продажи"),
    "monitor": ("Watch prices change with refresh, pause and resume", "Наблюдать за изменениями цен"),
    "reports": ("Explore holdings and the bond calendar", "Позиции и календарь выплат"),
    "help": ("See commands and keyboard shortcuts", "Команды и сочетания клавиш"),
}
_LIVE_EXAMPLES = {
    "depth": ("2", "Open the order book", "Открыть стакан цен"),
    "orders": ("3", "Review orders and stops", "Посмотреть заявки и стоп-заявки"),
    "monitor": ("5", "Watch quotes for holdings and favorites", "Котировки позиций и избранного"),
    "search": ("find TMON@", "Search for a ticker or company", "Поиск по тикеру или названию"),
    "allocation": ("6", "Explore portfolio breakdowns with ←→", "Переключать группировки стрелками ←→"),
    "account": ("7", "Check account and access details", "Сведения о счёте и правах"),
    "trade": ("0", "Open the trade ticket", "Открыть форму заявки"),
}
_INK = "38;5;254;48;5;234"
_MUTED = "38;5;250;48;5;234"
_ACCENT = "1;38;5;51;48;5;234"
_BRAND = "1;38;5;232;48;5;51"
_BAR = "38;5;255;48;5;17"
_GREEN = "1;38;5;84;48;5;234"
_VIOLET = "1;38;5;147;48;5;234"
_NOTICE = "38;5;222;48;5;234"

_LOSS = "1;38;5;203;48;5;234"
_BID_MONEY = "1;38;5;232;48;5;84"
_ASK_MONEY = "1;38;5;232;48;5;147"
_WARNING = re.compile(
    r"\b(?:stale|paused|delayed|unavailable|устар\w*|приостанов\w*|пауза|задержка|недоступ\w*)\b", re.IGNORECASE,
)
_RULES = "┌┬┐├┼┤└┴┘─│"
_DECORATE = re.compile(
    rf"([{_RULES}]+|(?=\b(?:Bid|Ask|Прод|Пок)\b)|(?<![\w.:])[-+−]\d+(?:[.,]\d+)?%?(?![\w.:])"
    r"|(?<=  )\d+(?:[.,]\d+)? +(?=█))"
)

_ASCII = str.maketrans("┌┬┐├┼┤└┴┘─│·█↑↓←→−—–▄▀╭╮╰╯○●□≡╱╲", "+++++++++-|.#^v<>---##++++oO#=/\\")
_GEAR = (
    "             ▄█████▄",
    "      ▄▄▄    ███████    ▄▄▄",
    "    ▄█████▄████▀▀▀████▄█████▄",
    "   ███████▀▀         ▀▀███████",
    "    ▀███▀     ○   ○     ▀███▀",
    "    ▄██▀   ╭──┴───┴──╮   ▀██▄",
    "▄█████▀  ╭─┤  ●   ●  ├─╮  ▀█████▄",
    "██████   ╰─┤   ╰─╯   ├─╯   ██████",
    "██████     ╰───┬─┬───╯     ██████",
    "▀█████▄   ╭────┴─┴────╮   ▄█████▀",
    "    ▀██▄  │  □   ≡≡≡  │  ▄██▀",
    "    ▄███▄ ╰───────────╯ ▄███▄",
    "   ███████▄▄         ▄▄███████",
    "    ▀█████▀████▄▄▄████▀█████▀",
    "      ▀▀▀    ███████    ▀▀▀",
    "             ▀█████▀",
)
_GEAR_WIDTH = max(map(len, _GEAR))
_GRADIENT = ((0, 246, 255), (33, 157, 255), (118, 99, 255), (188, 80, 255), (255, 77, 217))
_ROBOT = (
    "     ╭─────╮",
    "  ╭╮╭╯     ╰╮╭╮",
    " ╱ ╰╯ ○   ○ ╰╯ ╲",
    "╭╯  ╭─┴───┴─╮  ╰╮",
    "│  ╭┤ ●   ● ├╮  │",
    "│  ╰┤  ╰─╯  ├╯  │",
    "╰╮  ╰──┬─┬──╯  ╭╯",
    " ╲  ╭──┴─┴──╮  ╱",
    "  ╰─┤ □ ≡≡≡ ├─╯",
    "    ╰───────╯",
)
_FACE = (
    "   ╭──○───○──╮",
    "  ╭┤  ●   ●  ├╮",
    "  ╰┤   ╰─╯   ├╯",
    "   ╰───┬─┬───╯",
    "    ╭──┴─┴──╮",
    "    ╰─□─≡≡≡─╯",
)
_TKS = (
    r" _____ _  __ ___ ",
    r"|_   _| |/ // __|",
    r"  | | | ' < \__ " + "\\",
    r"  |_| |_|\_\|___/",
)
_BROKER = (
    r" ___          _            _   ___ ___ ",
    r"| _ )_ _ ___ | |_____ _ _ /_\ | _ \_ _|",
    r"| _ \ '_/ _ \| / / -_) '_/ _ \|  _/| | ",
    r"|___/_| \___/|_\_\___|_|/_/ \_\_| |___|",
)
_SLOGAN = "The Trade Automation Platform"
_VALUES = "Technologies · Knowledge · Science"


def _GearInk(row: int, column: int, glyph: str) -> str:
    """Interpolate only the metal rim, with fixed colors for the robot."""

    if glyph in "█▀▄":
        position = (column / (_GEAR_WIDTH - 1) - 0.5) * 0.81 + (row / (len(_GEAR) - 1) - 0.5) * 0.64 + 0.5
        step = max(0.0, min(position, 1.0)) * (len(_GRADIENT) - 1)
        i = min(int(step), len(_GRADIENT) - 2)
        rgb = (round(a + (b - a) * (step - i)) for a, b in zip(_GRADIENT[i], _GRADIENT[i + 1], strict=True))
        return "38;2;" + ";".join(map(str, rgb)) + ";48;5;234"
    if glyph in "●□":
        return _GREEN
    if glyph == "≡":
        return "1;38;5;207;48;5;234"
    if glyph in "○┴┬" or (row == 7 and 15 <= column <= 17):
        return _ACCENT
    return _VIOLET if abs(column - _GEAR_WIDTH // 2) > 5 else _INK


@cache
def _GearRuns(row: int) -> tuple[tuple[str, str], ...]:
    """Compute each fixed art row once, merging adjacent cells of the same style."""

    parts: list[tuple[str, str]] = []
    for column, glyph in enumerate(_GEAR[row]):
        style = _GearInk(row, column, glyph) if glyph != " " else _INK
        if parts and parts[-1][1] == style:
            parts[-1] = (parts[-1][0] + glyph, style)
        else:
            parts.append((glyph, style))
    return tuple(parts)


def _RobotInk(row: int, column: int, glyph: str) -> str:
    """Keep the compact robot's face readable against the two-tone outline."""

    if glyph in "●□":
        return _GREEN
    if glyph == "≡":
        return "1;38;5;207;48;5;234"
    if glyph in "○┴┬" or (row == 5 and 7 <= column <= 9):
        return _ACCENT
    if row < 3 or column < 3 or column > 13:
        return _ACCENT if column < 8 else _VIOLET
    return _INK


def _Banner(width: int, height: int) -> tuple[tuple[str, str, str], ...]:
    """Align the slogan to the wordmark independently of the robot."""

    if height < 9:
        return ()
    span = len(_TKS[0]) + len(_BROKER[0])
    # Keep at least twelve command rows under the full-size artwork.
    if width >= _GEAR_WIDTH + 3 + span and height >= len(_GEAR) + 16:
        wordmark = [*zip(_TKS, _BROKER, strict=True), ("", ""), (_SLOGAN.center(span), "")]
        start = (len(_GEAR) - len(wordmark)) // 2
        return tuple(
            (icon.ljust(_GEAR_WIDTH + 3), *(wordmark[i - start] if start <= i < start + len(wordmark) else ("", "")))
            for i, icon in enumerate(_GEAR)
        )
    # Reserve room for two columns of commands in short landscape windows.
    icon: tuple[str, ...]
    if height < 12:
        icon = ("    ○   ○", "  [│●   ●│]", "   ╰─╰─╯─╯")
    else:
        icon = _FACE if height < 16 or width >= 123 else _ROBOT
    if width >= 19 + span and len(icon) >= 6:
        label = [*zip(_TKS, _BROKER, strict=True), ("", ""), (_SLOGAN.center(span), "")]
    else:
        label = [("TKS".rjust(12), "BrokerAPI"), (_SLOGAN, "")]
    start = (len(icon) - len(label)) // 2
    return tuple((line.ljust(19), *(label[i - start] if start <= i < start + len(label) else ("", "")))
                 for i, line in enumerate(icon))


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


def _Tabs(
    view: str, panels: tuple[str, ...], width: int, live: bool, ru: bool,
) -> tuple[str, str]:
    """Fit whole labels around the current view, even on a 64-column console."""

    names = ("overview", "depth", "orders", "history", *panels)
    labels = [_TABS[key][ru] if key in _TABS and (live or key not in panels) else key for key in names]
    index = names.index(view) if view in names else 0
    active = f"[{labels[index]}]" if view in names else ""
    if active:
        labels[index] = active
    for gap in ("   ", "  ", " "):
        tabs = gap.join(labels)
        if len(tabs) <= width:
            return tabs, active
    start, stop = 0, len(labels)
    while stop - start > 1:
        if index - start < stop - 1 - index:
            stop -= 1
        else:
            start += 1
        tabs = ("< " if start else "") + " ".join(labels[start:stop]) + (" >" if stop < len(labels) else "")
        if len(tabs) <= width:
            break
    return tabs, active


def _Help(panels: tuple[str, ...], live: bool, ru: bool) -> tuple[str, ...]:
    """Keep command spellings stable, translating only their descriptions."""

    lines: list[str] = []

    def Add(command: str, en: str, ru_text: str) -> None:
        """Align descriptions within the minimum content width."""

        lines.append(command + " " * max(1, 20 - len(command)) + (ru_text if ru else en))

    Add("1  overview", "Portfolio and positions", "Портфель и позиции")
    if live:
        Add("2  depth TICKER", "Order book for a ticker", "Стакан выбранной бумаги")
    else:
        Add("2  depth", "Best bid and ask", "Лучшие цены покупки и продажи")
    Add("3  orders", "Open orders", "Активные заявки")
    Add("4  history", "Recent operations", "Последние операции")
    if "monitor" in panels:
        if live:
            Add("5  monitor", "Ins/+ Find   Del/- Remove favorite (*)", "Ins/+ Поиск   Del/- Убрать звёздочку")
        else:
            Add("   monitor", "Replay changes in quotes", "Имитация изменения котировок")
    if "allocation" in panels:
        Add("6  allocation", "←→ Switch portfolio breakdowns", "←→ Сменить группировку портфеля")
    if "account" in panels:
        Add("7  account", "←→ Section   I Show/hide ID (15s)", "←→ Раздел   I Показать/скрыть ID (15 с)")
    if "search" in panels:
        Add("8  find TEXT", "Enter on a result adds it to Monitor", "Enter на результате добавит в монитор")
    if "calendar" in panels:
        Add("9  calendar", "Payments calendar", "Календарь выплат")
    if "trade" in panels:
        Add("0  trade", "↑↓ Choose a holding or favorite", "↑↓ Позиции и избранное")
        Add("   buy 2 / sell 1", "Market preview in lots, no submission", "Рынок, лоты. Предпросмотр без отправки")
        Add("   Tab Tab", "List matches. ↑↓ then Enter to copy", "Все варианты. ↑↓ и Enter для вставки")
    if live:
        if "monitor" in panels:
            Add("   Insert / +", "In Monitor, start a search with find", "В мониторе открыть поиск с find")
            Add("   find TMON@", "↑↓ Security, ←→ Board, Enter adds", "↑↓ Бумага, ←→ Режим, Enter добавляет")
            Add("   Delete / -", "Unstar in Monitor, keep holdings", "Снять * в мониторе, позиции остаются")
            Add("   fav TICKER", "Add to favorites", "Добавить в избранное")
            Add("   unfav TICKER", "Remove from favorites", "Убрать из избранного")
        Add("   group", "Toggle grouping by asset type", "Группировка по типу актива")
        Add("   sort pnl", "Sort by profit and loss", "Сортировка по прибыли и убытку")
        Add("   figi", "Toggle instrument identifiers", "Показать или скрыть FIGI")
        if "allocation" in panels:
            Add("   allocation type", "By asset type", "По типам активов")
            Add("   allocation currency", "By currency", "По валютам")
            Add("   allocation positions", "By position", "По позициям")
            Add("   allocation company", "By company", "По компаниям")
            Add("   allocation sector", "By sector", "По отраслям")
            Add("   allocation country", "By country", "По странам")
        if "account" in panels:
            Add("   account", "Summary, Access, Margin, Limits", "Сводка, доступ, маржа, лимиты")
            Add("   account id", "Show ID for 15s, repeat to hide", "Показать ID на 15 с, повторить и скрыть")
    Add("   mode", "Open the session profile picker", "Сменить профиль сеанса")
    Add("   token", "Type alone, then use the hidden prompt", "Без аргументов, затем скрытый ввод")
    if live:
        Add("   snapshot", "Freeze current report", "Зафиксировать отчёт")
        Add("   export out.json", "Save frozen report to a new file", "Записать снимок в новый файл")
    Add("   time    F2", "Switch local time and UTC", "Местное время или UTC")
    Add("   lang    F3", "Switch interface language", "Сменить язык интерфейса")
    if "monitor" in panels:
        Add("   refresh", "Update quotes, pause / resume", "Обновить котировки, pause / resume")
    if "reports" in panels:
        Add("   reports", "show positions   show calendar", "show positions   show calendar")
    Add("   Tab", "Next view or complete typed text", "Следующий экран или дополнение ввода")
    Add("   Ctrl+R", "Search command history", "Поиск по истории команд")
    Add("   :", "Select a command, Enter to edit", "Выбрать команду, Enter для вставки")
    Add("   exit", "Leave the terminal", "Выйти из терминала")
    return tuple(lines)


def _HelpRows(panels: tuple[str, ...], live: bool, ru: bool, width: int, budget: int) -> tuple[str, ...]:
    """Use two columns on wide terminals when that removes the need to scroll."""

    rows = _Help(panels, live, ru)
    split = (len(rows) + 1) // 2
    if width >= 123 and split <= budget < len(rows):
        return tuple(f"{left:<59}  │  {rows[index + split] if index + split < len(rows) else ''}"
                     for index, left in enumerate(rows[:split]))
    return rows


def _TitleGap(height: int) -> bool:
    """Separate the view title from its contents unless the terminal is short."""

    return height >= 16


def HelpLimit(workspace: Workspace, width: int, height: int) -> int:
    """Bound the help offset without rendering panels or reading the data source."""

    budget = height - 8 - int(_TitleGap(height))
    banner = _Banner(width - 5, height - 8)
    if banner:
        budget -= len(banner) + 3
    count = len(_HelpRows(workspace.Panels(), workspace.live, False, width - 5, budget))
    return max(0, count - budget)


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
    suggestion: str = "", ascii_only: bool = False, hints: tuple[str, ...] = (),
) -> tuple[tuple[str, ...], int, int]:
    """Return one bounded frame and zero-based cursor coordinates without I/O."""

    if width <= 1 or height <= 0:
        return (), 0, 0
    limit = width - 1
    frame: list[str] = []
    view = workspace.view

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
            warning = bool(_WARNING.search(shown))
            if warning:
                style = _NOTICE
            elif shown.lstrip(" │").startswith((">", "Spread", "Спред")):
                style = _ACCENT
            fragments = _DECORATE.split(padded)
            if view in ("allocation", "account"):
                fragments = [piece for part in fragments for piece in re.split(r"(█+|·{2,}|\[[^\]]+\])", part)]
            for part in fragments:
                if not part:
                    continue
                if part.startswith(("Bid", "Ask", "Пок", "Прод")):
                    style = _NOTICE if stale or warning else _GREEN if part.startswith(("Bid", "Пок")) else _VIOLET
                ink = style
                if view in ("allocation", "account") and part.startswith("[") and part.endswith("]"):
                    ink = _BRAND
                elif view == "allocation" and part.startswith("█"):
                    ink = _MUTED if stale else (_ACCENT, _VIOLET, _GREEN)[len(frame) % 3]
                elif view == "allocation" and part.startswith("··"):
                    ink = "38;5;240;48;5;234"
                elif part[0] in _RULES:
                    ink = _ACCENT
                elif not warning and not stale:
                    if view == "depth" and part[0].isdigit() and part.endswith(" ") and style in (_GREEN, _VIOLET):
                        ink = _BID_MONEY if style == _GREEN else _ASK_MONEY
                    elif part[0] in "+-−" and part[1:2].isdigit():
                        ink = _GREEN if part[0] == "+" else _LOSS
                parts.append(Paint(part, ink))
            frame.append("".join(parts))
        elif highlight and highlight in shown:
            left, active, right = padded.partition(highlight)
            frame.append(Paint(left, style) + Paint(active, _BRAND) + Paint(right, style))
        else:
            frame.append(Paint(padded, style))

    ru = not ascii_only and getattr(workspace, "language", "en") == "ru"
    if not workspace.Enabled(width, height):
        Line(" TKSBrokerAPI", _BRAND)
        if height > 1:
            Line(" Увеличьте окно до 64x12 или нажмите q для выхода." if ru else
                 " Controls disabled. Resize to 64x12 or press q to exit.", _NOTICE)
        while len(frame) < height:
            Line()
        return tuple(frame), height - 1, 0

    panels = workspace.Panels()
    live = getattr(workspace, "live", False)
    gap = _TitleGap(height)
    budget = height - 8 - int(gap)
    content = limit - 4
    boxed = not live and view in ("depth", "orders", "history", "reports") and budget >= 6
    identity, status, rows = workspace.Frame(content - 4 if boxed else content, budget - 2 if boxed else budget)
    # Keep every session scope marker intact on compact and monochrome consoles.
    identity = _Clean(identity)
    if ru and live and "READ ONLY" in identity:
        localized = identity.replace("READ ONLY", "READ ONLY · только чтение")
        if _Clip(localized, limit)[0] == localized:
            identity = localized
    brand = "  TKSBrokerAPI  "
    compact = len(identity) + len(brand) + 2 > limit
    if compact:
        Line(brand, _BRAND)
        Line(identity, _BAR)
    else:
        frame.append(Paint(brand, _BRAND) + Paint(identity.rjust(limit - len(brand) - 1) + " ", _BAR))

    navigation, active_tab = _Tabs(view, panels, content, live, ru)
    Line("  " + navigation, _MUTED, highlight=active_tab)
    if not compact:
        Line("  " + "─" * content, _ACCENT)
    short_title = _TABS[view][ru][2:] if view in _TABS else view.capitalize()
    title = _TITLES[view][ru] if view in _TITLES else short_title
    demo = identity.startswith("DEMO | SANDBOX |")
    if live:
        hint = _HINTS.get(view, ("", ""))[ru]
        if view == "search" and text.lower().startswith("find "):
            hint = "Тикер или название   Enter Найти" if ru else "Ticker or name   Enter Search"
        elif text and view in ("monitor", "allocation", "account", "search", "overview"):
            hint = "←→ Курсор   Enter Выполнить" if ru else "←→ Move cursor   Enter Run command"
    elif view == "monitor":
        title = "Монитор котировок" if ru else "Quote monitor"
        hint = "refresh   pause   resume"
    else:
        hint = ("Автономное демо" if ru else "Offline demo") if demo else workspace.focus.capitalize() + " focus"

    stale = bool(_WARNING.search(" ".join((status, *rows))))
    banner: tuple[tuple[str, str, str], ...] = ()
    if view == "help":
        banner = _Banner(content, height - 8)
        if banner:
            budget -= len(banner) + 3
        rows = _HelpRows(panels, live, ru, content, budget)
        offset = max(0, min(workspace.selected, len(rows) - budget))
        hint = "Esc Назад" if ru else "Esc Back"
        if len(rows) > budget:
            hint = f"↑↓ {offset + 1}–{offset + budget}/{len(rows)}   {hint}"
        rows = rows[offset:offset + budget]
    if len(title) + len(hint) + 2 > content:
        title = short_title
    Line("  " + title + " " * max(1, content - len(title) - len(hint)) + hint, _ACCENT)
    if gap:
        Line()
    if banner:
        for i, (icon, left, right) in enumerate(banner):
            size = len(icon) + len(left) + len(right)
            if len(banner) == len(_GEAR) and color:
                art = Paint("  ", _INK) + "".join(Paint(part, ink) for part, ink in _GearRuns(i))
                art += Paint(icon[len(_GEAR[i]):], _INK)
            elif color:
                art = Paint("  ", _INK) + "".join(Paint(c, _RobotInk(i, j, c)) for j, c in enumerate(icon))
            else:
                art = "  " + Paint(icon, _INK)
            frame.append(art + Paint(left, _ACCENT)
                         + Paint(right, _VIOLET) + Paint(" " * (limit - size - 2), _INK))
        Line()
        Line("  " + _VALUES.rjust(len(navigation.removesuffix(" >"))), _ACCENT)
        Line("  " + "─" * content, _ACCENT)
    if demo and view == "overview":
        labels = ("Позиции", "Лучшие цены", "Заявки", "История") if ru else (
            "Holdings", "Best prices", "Open orders", "Trade history",
        )
        facts = [f"{labels[0]:<15}│ {row}" for row in rows]
        for key, label in zip(("depth", "orders", "history"), labels[1:], strict=True):
            preview = workspace.Preview(key)
            if preview:
                facts.append(f"{label:<15}│ {preview[0]}")
        rows = tuple(facts)
        boxed = budget >= len(facts) + 2
    if boxed:
        rows = _Box(rows, content)
    selected = min(workspace.selected, max(0, len(rows) - 1)) if view == "palette" else 0
    first = max(0, selected - budget + 1)
    for index, row in enumerate(rows[first:first + budget], first):
        active = index == selected and view == "palette"
        Line(("  * " if active else "  ") + row, _BAR if active else _INK, data=not active and view != "help")

    if view == "overview" and (demo or live) and len(frame) + 5 <= height - 4:
        Line()
        if live:
            Line("  С чего начать" if ru else "  Quick start", _ACCENT)
            actions = [(key, label[ru]) for panel, (key, *label) in _LIVE_EXAMPLES.items()
                       if panel in ("depth", "orders", *panels)]
        else:
            Line("  Введите команду и нажмите Enter" if ru else "  Try a command and press Enter", _ACCENT)
            actions = [(name, _EXAMPLES[name][ru]) for name in ("depth", *panels, "help") if name in _EXAMPLES]
        Line()
        for key, action in actions[:height - 4 - len(frame)]:
            Line(f"    {key:<16}{action}")

    while len(frame) < height - 4:
        Line()
    if demo and status == "Disconnected | No feed | Age unknown":
        status = ("Пример   |   Без подключения к брокеру   |   Торги отключены"
                  if ru else "Sample data   |   No broker connection   |   Trading disabled")
    Line("  " + status, _NOTICE if stale else _MUTED)
    if message:
        Line("  " + message, _NOTICE)
    elif hints:
        # Keep the identity, status and editable prompt visible during keyboard selection.
        if len(hints) > 1:
            visible_hints = hints[1:height - 8]
            status_line = frame.pop()
            del frame[-len(visible_hints):]
            for option in visible_hints:
                Line("  " + option, _ACCENT if option.startswith("> ") else _INK)
            frame.append(status_line)
        Line("  " + hints[0], _ACCENT if len(hints) > 1 else _MUTED)
    elif live and view == "search" and text.lower().startswith("find "):
        Line("  После поиска   ↑↓ Выбор   Enter В избранное и в монитор" if ru else
             "  After search   ↑↓ Select   Enter Add favorite and monitor", _MUTED)
    elif not text and (live or view == "help") and view in _TIPS:
        Line("  " + _TIPS[view][ru], _MUTED)
    else:
        Line()
    tab = ("Tab Дополнить" if text else "Tab Далее") if ru else ("Tab Complete" if text else "Tab Next view")
    escape = ("Esc Очистить" if text else "Esc Назад") if ru else ("Esc Clear" if text else "Esc Back")
    zone = ("Мест." if ru else "Local") if getattr(workspace, "local_time", True) else "UTC"
    keys = ["F1 Справка" if ru else "F1 Help", f"F2 {zone}", "F3 RU" if ru else "F3 EN"]
    keys.extend([tab, escape, "Ctrl+C Выход" if ru else "Ctrl+C Exit"])
    search = "Ctrl+R История" if ru else "Ctrl+R History"
    if len("  ".join(keys)) + len(search) + 2 <= content:
        keys.insert(-2, search)
    if len(" ".join(keys)) > content:
        keys[-3] = "Tab"
    spacing = "   " if len("   ".join(keys)) <= content else "  " if len("  ".join(keys)) <= content else " "
    Line("  " + spacing.join(keys), _BAR)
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
