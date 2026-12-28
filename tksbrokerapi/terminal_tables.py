"""Format multilingual terminal views from immutable observations without any broker calls."""

from datetime import UTC, datetime
from fractions import Fraction

from tksbrokerapi._portfolio import NANOS_PER_UNIT as N
from tksbrokerapi._portfolio import _CashNanos
from tksbrokerapi.terminal_positions import (
    BREAKDOWNS,
    Allocation,
    Instrument,
    Position,
    Positions,
    Row,
    Scoped,
)
from tksbrokerapi.terminal_positions import MISSING as _MISSING
from tksbrokerapi.terminal_positions import Rows as _Rows
from tksbrokerapi.terminal_positions import Text as _Text
from tksbrokerapi.terminal_positions import Unit as _Unit
from tksbrokerapi.terminal_venues import VenueLabel

type Level = tuple[int, int]
_RU = {
    "Ticker": "Тикер", "Qty": "Кол-во", "Price": "Цена", "Unit": "Вал.", "Type": "Тип",
    "P/L": "Рез-т", "P/L%": "Дох.%", "Value": "Сумма", "Name": "Имя", "Last": "Сделка",
    "Lots": "Лоты", "Local": "Местн.", "Time": "Время", "Total": "Итого", "Cash": "Валюты",
    "Day": "День", "Comment": "Комментарий", "Cash delta": "Разница валют",
    "share": "Акции", "bond": "Облигации", "etf": "Фонды", "currency": "Валюта",
    "option": "Опционы", "futures": "Фьючерсы", "sp": "Структ. продукты", "points": "пункты",
    "positions": "Позиции", "position": "Позиции", "type": "Категории", "quote": "котир.",
    "Ask": "Прод", "Bid": "Пок", "Spread": "Спред", "Order book": "Стакан", "Side": "Тип",
    "Size": "Объём", "Clean value": "Сумма без НКД", "Enlarge terminal": "Увеличьте окно",
    "No rows available": "Нет данных", "Order book unavailable": "Стакан недоступен",
    "Allocation unavailable": "Нет надёжной оценки долей", "Depth": "Стакан",
}


def _Label(key: str, ru: bool) -> str:
    """Translate display labels only. Provider identifiers remain unchanged."""

    return _RU.get(key, key) if ru else key


def _Number(value: int | Fraction | None, signed: bool = False) -> str:
    """Print exact money, including fractional billionths from quantity and nominal conversions."""

    if value is None:
        return _MISSING
    sign = "-" if value < 0 else "+" if signed and value > 0 else ""
    if isinstance(value, int):
        units, nano = divmod(abs(value), N)
        return (sign + f"{units}.{nano:09}").rstrip("0").rstrip(".")
    scaled = abs(Fraction(value)) * 10**18
    if scaled.denominator != 1:
        return _MISSING
    units, nano = divmod(int(scaled), 10**27)
    return (sign + f"{units}.{nano:027}").rstrip("0").rstrip(".")


def _Percent(value: Fraction | None, signed: bool = True) -> str:
    """Round only the displayed percentage, never the input to a sort or reconciliation."""

    if value is None:
        return _MISSING
    rounded = round(value * 100)
    units, part = divmod(abs(rounded), 100)
    sign = "-" if rounded < 0 else "+" if signed and rounded > 0 else ""
    return f"{sign}{units}.{part:02}%"


def _Money(money: object, signed: bool = False) -> str:
    """Present reported money in its own currency, optionally marking positive flows."""

    return f"{_Number(_CashNanos(money), signed)} {_Unit(money) or _MISSING}"


def _Time(value: object, local: bool, width: int) -> str:
    """Display an offset-aware last trade or book time in the selected zone."""

    try:
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value)
            if stamp.utcoffset() is not None:
                return stamp.astimezone(None if local else UTC).strftime("%d.%m.%y %H:%M:%S" if width >= 76 else "%d.%m %H:%M:%S")
    except (ValueError, OverflowError, OSError):
        pass
    return _MISSING


def _Count(value: object) -> int | None:
    """Parse nonnegative wire integers while rejecting booleans and out-of-range values."""

    if type(value) is str and value.isascii() and value.isdecimal() and len(value) <= 19:
        value = int(value)
    return value if type(value) is int and 0 <= value < 2**63 else None


def _Levels(entries: object, *, bids: bool) -> list[Level]:
    """Sort from the inside out without changing the source arrays."""

    levels = []
    for row in _Rows(entries):
        price, lots = _CashNanos(row.get("price")), _Count(row.get("quantity"))
        if price is not None and lots:
            levels.append((price, lots))
    return sorted(levels, reverse=bids)


def _Notional(kind: str, info: Row, unit: str, level: Level) -> str:
    """Value shares and ETFs by lot. Bond prices are clean percentages of the current nominal."""

    price, lots = level
    lot = _Count(info.get("lot"))
    currency = _Unit(info)
    if not lot or not currency or price < 0:
        return _MISSING
    amount = Fraction(price * lots * lot)
    if kind == "bond":
        nominal = info.get("nominal")
        face = _CashNanos(nominal)
        if face is None or face <= 0 or _Unit(nominal) != currency:
            return _MISSING
        amount *= Fraction(face, 100 * N)
    elif kind not in ("share", "etf") or unit != currency:
        return _MISSING
    return _Number(amount)


def _Depth(
    label: str, uid: str, book: Row, held: Row, info: Row, width: int, height: int,
    offset: int, local: bool, ru: bool,
) -> list[str]:
    """Center the true spread between the nearest visible asks and bids."""

    if not uid or book.get("instrumentUid", uid) != uid or book.get("isConsistent") is False:
        book = {}
    bids, asks = _Levels(book.get("bids"), bids=True), _Levels(book.get("asks"), bids=False)
    if not asks and not bids:
        return [f"> {label}   " + _Label("Order book unavailable", ru)]
    kind = Instrument(held.get("instrumentType") or info.get("instrumentType") or info.get("instrumentKind"))
    unit = "points" if kind in ("bond", "futures") else _Unit(held.get("currentPrice")) or _Unit(info) or "quote"
    stamp = _Time(book.get("time") or book.get("orderbookTs"), local, width)
    gap = [""] if height >= 8 else []
    slots = max(0, height - 4 - 2 * len(gap))
    start = min(offset, max(len(asks), len(bids)) - 1)
    above = min(len(asks[start:]), slots // 2)
    below = min(len(bids[start:]), slots - above)
    sell = asks[start:start + slots - below]
    buy = bids[start:start + below]
    levels = sell + buy
    price_width = max([12 if width >= 52 else 8, *(len(_Number(p)) for p, _ in levels)])
    lot_width = max([9 if width >= 52 else 5, *(len(str(q)) for _, q in levels)])
    peak = max((q for _, q in levels), default=1)
    values = {level: _Notional(kind, info, unit, level) for level in levels}
    room = width - price_width - lot_width - 10
    if room < 1:
        return [_Label("Enlarge terminal", ru)]
    amount_width = max((len(text) for text in values.values() if len(text) <= room), default=1)
    bar = max(0, room - amount_width - 1)

    def Line(side: str, level: Level) -> str:
        """Fit each bar and its complete monetary label in the same fixed-width cell."""

        price, lots = level
        amount = values[level] if len(values[level]) <= room else _MISSING
        cells = "█" * ((lots * bar + peak - 1) // peak)
        prefix = f"{_Label(side, ru):<4} {_Number(price):>{price_width}} │ {lots:>{lot_width}}  "
        return prefix + f"{amount:<{amount_width}} {cells}".rstrip()

    difference = _Number(asks[0][0] - bids[0][0]) if asks and bids else _MISSING
    title = f"> {label}   {_Label('Order book', ru)}  ·  {_Label(unit, ru)}"
    if stamp != _MISSING:
        title += (" " + stamp + " " + _Label("Local" if local else "UTC", ru)).rjust(max(0, width - len(title)))
    amount_title = _Label("Clean value" if kind == "bond" else "Size", ru)
    if kind == "bond" and _Unit(info):
        amount_title += " · " + _Unit(info)
    spread_unit = " " + _Label(unit, ru) if unit == "points" else ""
    return [
        title, *gap,
        f"{_Label('Side', ru):<4} {_Label('Price', ru):>{price_width}} │ {_Label('Lots', ru):>{lot_width}}  {amount_title}",
        "─" * width, *gap,
        *(Line("Ask", level) for level in reversed(sell)),
        f"{_Label('Spread', ru)}   {difference}{spread_unit}  ".ljust(width, "─"),
        *(Line("Bid", level) for level in buy),
    ]


def _Fit(value: str, width: int) -> str:
    """Truncate labels without displacing adjacent numbers."""

    return value if len(value) <= width else value[:max(0, width - 1)] + "…"


def OrderedRows(
    view: str, *, portfolio: Row, symbols: dict[str, str], prices: dict[str, Row] | None = None,
    instruments: dict[str, Row] | None = None, daily: dict[str, Row] | None = None,
    grouped: bool = False, sort: str = "",
) -> tuple[tuple[str, str], ...]:
    """Return selectable ticker and UID pairs in the displayed order, excluding group headings."""

    rows = Positions(view, portfolio, symbols, prices or {}, instruments or {}, grouped, sort)
    return tuple((row.ticker, row.uid) for row in rows if row.uid and symbols.get(row.ticker) == row.uid)


def _Cells(
    row: Position, monitor: bool, prices: dict[str, Row], daily: dict[str, Row], ru: bool, local: bool, width: int,
    comments: dict[str, str],
) -> dict[str, str]:
    """Compare native quotes to native prior closes, distinguishing zero volume from missing data."""

    cells = {
        "Ticker": row.ticker + ("*" if row.favorite else ""), "Name": row.name, "FIGI": row.figi,
        "Type": _Label(row.kind, ru), "Unit": _Label(row.unit, ru) or _MISSING,
    }
    if monitor:
        quote = Scoped(prices, row.uid)
        day = Scoped(daily, row.uid)
        close = _CashNanos(day.get("closePrice"))
        volume = _Count(day.get("volume"))
        change = None
        if row.price is not None and close and close > 0 and _Unit(day.get("closePrice")) in ("", row.unit):
            change = Fraction((row.price - close) * 100, close)
        cells.update({
            "Last": _Number(row.price), "Δ%": _Percent(change), "Lots": str(volume) if volume is not None else _MISSING,
            "Comment": comments[row.uid],
            "Time": _Time(quote.get("time"), local, width),
            "Day": _Time(day.get("time"), False, 76).split(" ")[0],
        })
    else:
        cells.update({
            "Qty": _Number(row.qty), "Price": _Number(row.price), "Value": _Number(row.value),
            "P/L": _Number(row.pnl, True), "P/L%": _Percent(row.pct),
        })
    return cells


def _Table(
    rows: list[Position], monitor: bool, symbol: str, width: int, height: int, offset: int,
    prices: dict[str, Row], daily: dict[str, Row], grouped: bool, figi: bool, ru: bool, local: bool,
    comments: dict[str, str],
) -> list[str]:
    """Keep the selected row visible and drop optional columns before clipping numbers."""

    if not rows:
        return [_Label("No rows available", ru)]
    lines: list[Position | str] = []
    previous = ""
    for item in rows:
        if grouped and previous != item.kind:
            previous = item.kind
            lines.append(_Label(item.kind, ru))
        lines.append(item)
    spacer = [""] if height >= 7 else []
    count = max(1, height - 2 - len(spacer))
    if not offset:
        index = next((i for i, row in enumerate(lines) if isinstance(row, Position) and row.ticker == symbol), 0)
        offset = max(0, index - count + 1)
    start = min(offset, max(0, len(lines) - count))
    visible = lines[start:start + count]
    data = [_Cells(row, monitor, prices, daily, ru, local, width, comments) if isinstance(row, Position) else row
            for row in visible]
    fields = ["Ticker", *(["FIGI"] if figi else [])]
    if monitor:
        fields += ["Last", "Unit", "Δ%", "Lots", "Name", "Comment", "Day", "Time"]
    else:
        fields += ["Qty", "Price", "Unit", "P/L", "P/L%", "Value"]
        if not grouped:
            fields.append("Type")
        fields.append("Name")
    labels = {key: _Label(key, ru) for key in fields}
    if monitor:
        labels["Time"] += " " + _Label("Local" if local else "UTC", ru)
    sizes = {key: max([len(labels[key]), *(len(c[key]) for c in data if isinstance(c, dict))]) for key in fields}
    sizes["Ticker"] = min(sizes["Ticker"], max(10, width // 4))
    name_width = sizes["Name"]
    comment_width = sizes.get("Comment", 0)
    sizes["Name"] = 6
    if monitor:
        sizes["Comment"] = 6
    for key in ("Name", "Comment", "Type", "Value", "Day", "Lots", "Qty", "P/L%", "FIGI",
                "Δ%", "Time", "P/L", "Unit", "Price", "Last"):
        if sum(sizes[k] + 1 for k in fields) + 1 <= width:
            break
        if key in fields:
            fields.remove(key)
    extra = max(0, width - sum(sizes[k] + 1 for k in fields) - 1)
    gap = "  " if extra >= len(fields) - 1 else " "
    extra -= (len(gap) - 1) * (len(fields) - 1)
    if monitor:
        # Keep the timestamps flush right and share spare space between the two text columns.
        if "Name" in fields:
            allowance = max(extra // 2, extra + sizes["Comment"] - comment_width)
            growth = min(max(0, name_width - sizes["Name"]), allowance)
            sizes["Name"] += growth
            extra -= growth
        for key in ("Comment", "Day", "Time"):
            if key in fields:
                sizes[key] += extra
                break
    elif "Name" in fields:
        sizes["Name"] += extra

    def Line(values: dict[str, str], marker: str) -> str:
        """Right-align quantities and preserve optional ticker and company labels."""

        cells = []
        for field in fields:
            size, value = sizes[field], values[field]
            if field == "Ticker" and monitor and value.endswith("*"):
                cells.append((_Fit(value[:-1], size - 1) + "*").ljust(size))
            elif field in ("Ticker", "Type", "Unit", "Name", "Comment", "FIGI"):
                cells.append(_Fit(value, size).ljust(size))
            else:
                cells.append(value.rjust(size))
        return marker + " " + gap.join(cells).rstrip()

    result = [Line(labels, " "), "─" * width, *spacer]
    for entry, record in zip(visible, data, strict=True):
        if isinstance(record, str):
            result.append(f"  {record} ".ljust(width, "─"))
        else:
            result.append(Line(record, ">" if isinstance(entry, Position) and entry.ticker == symbol else " "))
    return result


_TABS = {
    "type": ("Type", "Тип"), "currency": ("Currency", "Валюта"),
    "positions": ("Positions", "Позиции"), "company": ("Companies & funds", "Компании и фонды"),
    "sector": ("Sector", "Сектор"), "country": ("Country", "Страна"),
}
_ASSETS = {
    "share": "Shares", "bond": "Bonds", "currency": "Cash", "etf": "Funds",
    "futures": "Futures", "option": "Options", "sp": "Structured products",
}
_SECTORS = {
    "financial": ("Financials", "Финансы"), "it": ("Technology", "Технологии"),
    "energy": ("Energy", "Энергетика"), "materials": ("Materials", "Сырьё"),
    "telecom": ("Telecom", "Связь"), "industrials": ("Industrials", "Промышленность"),
    "consumer": ("Consumer", "Потребительский сектор"), "utilities": ("Utilities", "ЖКХ"),
    "real_estate": ("Real estate", "Недвижимость"), "health_care": ("Health care", "Здравоохранение"),
    "government": ("Government", "Государство"), "municipal": ("Municipal", "Муниципалитеты"),
}


def _Categories(breakdown: str, width: int, ru: bool) -> str:
    """Keep the selected category visible in monochrome and on compact screens."""

    tabs = []
    for key in BREAKDOWNS:
        title = _TABS[key][ru]
        if key == "company" and width < 68:
            title = "Компании" if ru else "Companies"
        tabs.append(f"[{title}]" if key == breakdown else title)
    for spaces in (4, 2, 1):
        switch = (" " * spaces).join(tabs)
        if len(switch) <= width:
            return switch.center(width)
    index = BREAKDOWNS.index(breakdown)
    return f"←  {tabs[index]}  {index + 1}/{len(tabs)}  →".center(width)


def _GroupTitle(key: str, breakdown: str, countries: dict[str, str], ru: bool) -> str:
    """Translate financial categories while retaining the source names of companies and symbols."""

    if breakdown == "type":
        return _Label(key, True) if ru else _ASSETS[key]
    if key == "Cash delta":
        return "Разница валют" if ru else key
    if breakdown == "positions":
        return key
    if key == "Unknown":
        return "Нет данных" if ru else key
    if key == "Cash":
        return "Деньги" if ru else key
    if breakdown == "country":
        name = countries.get(key, "")
        if key == "RU":
            name = "Россия" if ru else "Russia"
        return f"{key}  {name}".rstrip()
    if breakdown == "sector":
        return _SECTORS[key][ru] if key in _SECTORS else key.replace("_", " ").capitalize()
    return key


def _Chart(values: list[Fraction], nav: int, width: int) -> list[str]:
    """Use one zero baseline for shorts and longs, expanding the scale for weights above 100%."""

    if width < 10:
        return [""] * len(values)
    negative, positive = max(Fraction(), -min(values)), max(Fraction(nav), max(values))
    count = width - int(bool(negative))
    left = max(1, min(count - 1, round(count * negative / (negative + positive)))) if negative else 0
    right = count - left
    result: list[str] = []
    for amount in values:
        loss = round(-amount * left / negative) if amount < 0 else 0
        gain = round(amount * right / positive) if amount > 0 else 0
        before = ("█" * loss).rjust(left, "·") + "│" if left else ""
        result.append(before + ("█" * gain).ljust(right, "·"))
    return result


def _Weights(
    portfolio: Row, rows: list[Position], breakdown: str, width: int, height: int, offset: int, ru: bool,
) -> list[str]:
    """Show broker or reconciled position weights using the actual reported NAV denominator."""

    breakdown = "positions" if breakdown == "position" else breakdown
    if breakdown not in BREAKDOWNS:
        return [_Label("Allocation unavailable", ru)]
    tabs = _Categories(breakdown, width, ru)
    groups = Allocation(portfolio, rows, breakdown)
    total = portfolio.get("totalAmountPortfolio")
    nav = _CashNanos(total)
    title = f"{_Label('Total', ru)}  {_Money(total)}"
    if len(title) > width:
        return [tabs, _Label("Enlarge terminal", ru)]
    if not groups or not nav:
        return [tabs, title, "─" * width, _Label("Allocation unavailable", ru),
                "Проверьте оценки, курсы валют и НКД." if ru else "Check valuations, FX rates and accrued interest."]
    groups = dict(sorted(groups.items(), key=lambda pair: pair[1], reverse=True))
    countries = {r.country: r.country_name for r in rows if r.country_name != _MISSING}
    names = [_GroupTitle(key, breakdown, countries, ru) for key in groups]
    values = [_Number(value) for value in groups.values()]
    weights = [_Percent(value * 100 / nav, False) for value in groups.values()]
    name_header = _TABS[breakdown][ru]
    amount_header = ("Сумма" if ru else "Value") + ", " + _Unit(total)
    pct_header = "Доля" if ru else "Weight"
    amounts = max(len(amount_header), max(map(len, values)))
    pct = max(len(pct_header), max(map(len, weights)))
    room = width - amounts - pct - 6
    if room < len(name_header):
        return [tabs, title, _Label("Enlarge terminal", ru)]
    size = min(max(len(name_header), max(map(len, names)), 12), width // 3, room)
    bars = _Chart(list(groups.values()), nav, room - size)
    count = max(1, height - 4)
    start = min(offset, max(0, len(groups) - count))
    end = min(start + count, len(groups))
    pages = f"{start + 1}–{end} / {len(groups)}"
    delta = groups.get("Cash delta")
    if delta:
        note = f"  │  Δ FX {_Number(delta, True)} {_Unit(total)}"
        if len(title + note + pages) < width:
            title += note
    if len(title + pages) < width:
        title += pages.rjust(width - len(title))
    result = [tabs, title, "─" * width,
              f"{name_header:<{size}}  {amount_header:>{amounts}}  {pct_header:>{pct}}"]
    for i in range(start, end):
        result.append(f"{_Fit(names[i], size):<{size}}  {values[i]:>{amounts}}  {weights[i]:>{pct}}  {bars[i]}")
    return result


def _Frame(lines: list[str], width: int, view: str, ru: bool) -> tuple[str, ...]:
    """Keep the viewport edges continuous even when the quote feed is empty."""

    hint = " ↑ ↓  " + _Label("Ticker", ru) + " "
    if view == "allocation":
        hint = " ← →  Категория   ·   ↑ ↓  Прокрутка " if ru else " ← →  Category   ·   ↑ ↓  Scroll "
    elif view != "depth":
        hint += "  ·   Enter  " + _Label("Depth", ru) + " "
    top = "┌" + "─" * (width + 2) + "┐"
    bottom = "└─" + hint.ljust(width + 1, "─") + "┘"
    body = []
    for line in lines:
        if line.startswith("──"):
            body.append("├" + "─" * (width + 2) + "┤")
        else:
            body.append(f"│ {line[:width]:<{width}} │")
    return top, *body, bottom


def RenderTable(
    view: str, width: int, height: int, *, portfolio: Row, prices: dict[str, Row], book: Row,
    symbol: str, symbols: dict[str, str], offset: int = 0, lang: str = "en", local: bool = True,
    instruments: dict[str, Row] | None = None, daily: dict[str, Row] | None = None,
    grouped: bool = False, sort: str = "", figi: bool = False, breakdown: str = "type",
) -> tuple[str, ...]:
    """Render a bounded frame from the host's current snapshots without making requests."""

    if width <= 0 or height <= 0 or view not in ("depth", "overview", "monitor", "allocation"):
        return ()
    framed = width >= 60 and height >= 10
    if framed:
        width -= 4
        height -= 2
    ru = lang == "ru"
    if width < 30:
        return (_Fit(_Label("Enlarge terminal", ru), width),)
    offset = max(0, offset)
    instruments = instruments or {}
    label, uid = _Text(symbol), symbols.get(symbol, "")
    if view == "depth":
        held = next((row for row in _Rows(portfolio.get("positions")) if row.get("instrumentUid") == uid), {})
        lines = _Depth(label, uid, book, held, Scoped(instruments, uid), width, height, offset, local, ru)
    else:
        rows = Positions(view, portfolio, symbols, prices, instruments, grouped, sort)
        if view == "allocation":
            lines = _Weights(portfolio, rows, breakdown, width, height, offset, ru)
        else:
            lines = []
            comments: dict[str, str] = {}
            if view == "monitor":
                holdings = {item["instrumentUid"]: item for item in _Rows(portfolio.get("positions"))
                            if isinstance(item.get("instrumentUid"), str)}
                for row in rows:
                    info = Scoped(instruments, row.uid)
                    held = Scoped(holdings, row.uid)
                    comments[row.uid] = VenueLabel({**held, **info}, ru)
            if view == "overview":
                total = _Label("Total", ru) + "  " + _Money(portfolio.get("totalAmountPortfolio"))
                cash = _Label("Cash", ru) + "  " + _Money(portfolio.get("totalAmountCurrencies"))
                lines.extend([f"{total}   │   {cash}"] if len(total) + len(cash) + 7 <= width else [total, cash])
                if height >= 8:
                    lines.append("")
            lines.extend(_Table(rows, view == "monitor", label, width, height - len(lines), offset,
                                prices, daily or {}, grouped, figi, ru, local, comments))
    if framed:
        return _Frame(lines[:height], width, view, ru)
    return tuple(line[:width] for line in lines[:height])
