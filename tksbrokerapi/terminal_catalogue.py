"""Bounded account, instrument search and coupon views. No transport calls from renderers."""

from datetime import UTC, datetime

from tksbrokerapi.connectors.tinvest.terminal import Row
from tksbrokerapi.terminal_positions import Text as _Text
from tksbrokerapi.terminal_tables import _Money
from tksbrokerapi.terminal_venues import Comment, Groups, VenueLabel


def _Stamp(value: str, local: bool, *, day: bool = False) -> str:
    """Show broker UTC instants in the selected display zone."""

    try:
        instant = datetime.fromisoformat(value)
        if instant.utcoffset() is None:
            return "—"
        return instant.astimezone(None if local else UTC).strftime("%Y-%m-%d" if day else "%Y-%m-%d %H:%M")
    except (ValueError, TypeError, OverflowError):
        return "—"


def Box(lines: list[str], width: int, height: int) -> tuple[str, ...]:
    """Bound a keyboard view without wrapping provider-supplied values."""

    def Fit(line: str) -> str:
        value = _Text(line) if line else ""
        limit = width - 4
        return value.ljust(limit) if len(value) <= limit else value[:limit - 1] + "…"

    if width < 24 or height < 4:
        return tuple(line[:width] for line in lines[:height])
    edge = "─" * (width - 2)
    return ("┌" + edge + "┐", *("│ " + Fit(row) + " │" for row in lines[:height - 2]), "└" + edge + "┘")


def Activity(view: str, rows: list[Row], offset: int, width: int, height: int, ru: bool, local: bool) -> tuple[str, ...]:
    """Display stop and exchange orders in separate, one-based lists."""

    gap = [""] if height >= 7 else []
    visible = rows[offset:offset + max(1, height - 4 - len(gap))]
    if view == "history":
        zone = ("мест." if ru else "local") if local else "UTC"
        headings = (("Дата" if ru else "Date") + f" {zone}", "Тикер" if ru else "Ticker",
                    "Операция" if ru else "Operation", "Сумма" if ru else "Payment")
        data = [(_Stamp(row.get("date", ""), local), _Text(row.get("ticker")),
                 _Text(row.get("type")).removeprefix("OPERATION_TYPE_"), _Money(row.get("payment"), signed=True)) for row in visible]
        # Reserve the frame, date, three gaps and the complete cash amount first.
        money = max(len(headings[3]), max((len(item[3]) for item in data), default=0))
        room = width - 4 - 17 - 6 - money
        ticker = max(6, min(14, room - len(headings[2])))
        operation = max(1, min(40, room - ticker))

        def Format(stamp: str, symbol: str, kind: str, payment: str) -> str:
            symbol = symbol if len(symbol) <= ticker else symbol[:ticker - 1] + "…"
            prefix = f"{stamp:<17}  {symbol:<{ticker}}  "
            label = kind if len(kind) <= operation else kind[:operation - 1] + "…"
            return prefix + f"{label:<{operation}}  {payment}"

        lines = [Format(*headings), *gap, *(Format(*item) for item in data)]
    else:
        orders = view == "orders"
        symbol_label = ("Тикер" if ru else "Ticker") if orders else ("Стоп-заявки" if ru else "Stop orders")
        direction = "Сторона" if ru else "Side"
        lots_label = ("Исполнено / лоты  · stops" if ru else "Filled / requested lots  · stops") if orders else (
            "Лоты    Цена  · orders" if ru else "Lots    Trigger  · orders")
        lines = [f"  #  {symbol_label:<13} {direction:<12} {lots_label}", *gap]
        for i, row in enumerate(visible, offset + 1):
            ticker_text = _Text(row.get("ticker"))[:13]
            side = _Text(row.get("direction")).split("_")[-1]
            lots = str(row.get("lotsRequested", "—"))
            if orders:
                value = str(row.get("lotsExecuted", "—")) + " / " + lots
            else:
                value = f"{lots:<7} " + _Money(row.get("stopPrice"))
            lines.append(f"{i:>3}  {ticker_text:<13} {side:<12} {value}")
    if not rows:
        lines.append("Нет записей" if ru else "No entries")
    lines.append(f"↑ ↓   {offset + 1 if rows else 0} / {len(rows)}")
    return Box(lines, width, height)


def _Fit(value: str, space: int) -> str:
    return value.ljust(space) if len(value) <= space else value[:space - 1] + "…"


def Search(rows: list[Row], selected: int, width: int, height: int, ru: bool, venue: int = 0) -> tuple[str, ...]:
    """One line per security. The selected board always refers to its own instrument UID."""

    lines = ["find <текст>  ↑↓ Бумага  ←→ Режим  Enter В избранное" if ru else
             "find <text>  ↑↓ Security  ←→ Board  Enter Add favorite"]
    groups = Groups(rows)
    if not groups:
        return Box([*lines, "", "find TMON@    find Газпром    fav TMON@"], width, height)
    selected = min(selected, len(groups) - 1)
    group = groups[selected]
    venue %= len(group)
    chosen = group[venue]
    if height < 9:
        return Box([f"{selected + 1}/{len(groups)}  ↑↓  " + _Text(chosen.get("ticker")) + "  " + _Text(chosen.get("name")),
                    "←→  " + VenueLabel(chosen, ru), lines[0]], width, height)
    if height >= 13:
        lines.extend(["", f"{selected + 1}/{len(groups)}   " + _Text(chosen.get("name"))])
    lines.extend(["FIGI  " + _Text(chosen.get("figi")) + "    ISIN  " + _Text(chosen.get("isin")), ""])
    room = width - 12
    ticker = max(8, min(16, room // 4))
    boards = max(10, min(room // 3, max(len(", ".join(_Text(row.get("classCode")) for row in g)) + 2 for g in groups)))
    note = max(7, min(28, (room - ticker - boards) // 2))
    name = max(4, room - ticker - boards - note)

    def Line(mark: str, symbol: str, title: str, comment: str, codes: str) -> str:
        return f"{mark} {_Fit(symbol, ticker)}  {_Fit(title, name)}  {_Fit(comment, note)}  {_Fit(codes, boards)}"

    lines.append(Line(" ", "Тикер", "Имя", "Примечание", "Режимы") if ru else
                 Line(" ", "Ticker", "Name", "Comment", "Boards"))
    ordered = [chosen, *group[:venue], *group[venue + 1:]]
    legend = [VenueLabel(item, ru) for item in ordered]
    footer = [legend[0]]
    for label in dict.fromkeys(legend[1:]):
        if len(footer[-1]) + len(label) + 5 <= width - 4:
            footer[-1] += "  │  " + label
        elif len(footer) < min(3, height - 3 - len(lines)):
            footer.append(label)
        else:
            break
    count = max(1, height - 2 - len(lines) - len(footer))
    first = max(0, selected - count + 1)
    for i, listings in enumerate(groups[first:first + count], first):
        item = chosen if i == selected else listings[0]
        codes = [_Text(r.get("classCode")) for r in (ordered if i == selected else listings)]
        if i == selected:
            codes[0] = f"[{codes[0]}]"
        lines.append(Line(">" if i == selected else " ", _Text(item.get("ticker")), _Text(item.get("name")),
                          Comment(item, ru), ", ".join(codes)))
    return Box(lines + footer, width, height)


def Calendar(events: list[Row], start: int, width: int, height: int, ru: bool, local: bool) -> tuple[str, ...]:
    """Show future payments per bond. Never treat a missing coupon rate as a known payout."""

    lines = ["Портфель  ·  365 дней  ·  на одну облигацию   ↑ ↓" if ru else
             "Holdings  ·  365 days  ·  per bond   ↑ ↓"]
    if height >= 7:
        lines.append("")
    gap = [""] if height >= 8 else []
    visible = events[start:start + max(1, height - 3 - len(lines) - len(gap))]
    payments = [_Money(event["amount"]) if event.get("amount") else "—" for event in visible]
    space = max(11, max(map(len, payments), default=0))
    header = ("Дата", "Тикер", "Выплата", "Сумма", "Выпуск / эмитент") if ru else (
        "Date", "Ticker", "Event", "Amount", "Issue / issuer")

    def Line(day: str, ticker: str, kind: str, amount: str, name: str) -> str:
        return f"{day:<10}  {_Fit(ticker, 14)}  {kind:<9}  {amount:<{space}}  {name}"

    lines.extend([Line(*header), *gap])
    for event, payment in zip(visible, payments, strict=True):
        day = _Stamp(event.get("date", ""), local, day=True)
        kind = ("Погашение" if ru else "Maturity") if event.get("maturity") else ("Купон" if ru else "Coupon")
        lines.append(Line(day, _Text(event["symbol"]), kind, payment, _Text(event.get("name"))))
    if not events:
        lines.append("Нет подтверждённых выплат" if ru else "No confirmed payments")
    return Box(lines, width, height)
