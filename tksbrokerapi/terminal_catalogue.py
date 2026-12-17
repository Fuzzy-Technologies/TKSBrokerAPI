"""Bounded account, instrument search and coupon views. No transport calls from renderers."""

from datetime import UTC, datetime

from tksbrokerapi.connectors.tinvest.terminal import Row
from tksbrokerapi.terminal_positions import Text as _Text
from tksbrokerapi.terminal_tables import _Money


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
                 _Text(row.get("type")).removeprefix("OPERATION_TYPE_"), _Money(row.get("payment"))) for row in visible]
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


def Search(rows: list[Row], selected: int, width: int, height: int, ru: bool) -> tuple[str, ...]:
    """Show disambiguating venue and FIGI before adding a selection."""

    lines = ["find <текст>  ·  ↑ ↓ выбор   Enter в избранное   unfav ТИКЕР" if ru else
             "find <text>  ·  ↑ ↓ select   Enter add favorite   unfav TICKER"]
    if height >= 8:
        lines.append("")
    if rows:
        chosen = rows[selected]
        lines.extend([f"{selected + 1}/{len(rows)}   " + _Text(chosen.get("name")),
                      "FIGI  " + _Text(chosen.get("figi")) + "    ISIN  " + _Text(chosen.get("isin"))])
        count = max(1, height - 2 - len(lines))
        first = max(0, selected - count + 1)
        for i, item in enumerate(rows[first:first + count], first):
            lines.append(f"{'>' if i == selected else ' '} {_Text(item.get('ticker')):<14} "
                         f"{_Text(item.get('classCode')):<9} {_Text(item.get('name'))}")
    else:
        lines.append("find TMON@    find Газпром    fav TMON@")
    return Box(lines, width, height)


def Calendar(events: list[Row], start: int, width: int, height: int, ru: bool, local: bool) -> tuple[str, ...]:
    """Show future payments per bond. Never treat a missing coupon rate as a known payout."""

    lines = ["Портфель  ·  365 дней  ·  на одну облигацию   ↑ ↓" if ru else
             "Holdings  ·  365 days  ·  per bond   ↑ ↓",
             "Дата         Тикер            Выплата    Сумма" if ru else
             "Date         Ticker           Event      Amount"]
    if height >= 7:
        lines.append("")
    for event in events[start:start + max(1, height - 2 - len(lines))]:
        day = _Stamp(event.get("date", ""), local, day=True)
        kind = ("Погашение" if ru else "Maturity") if event.get("maturity") else ("Купон" if ru else "Coupon")
        amount = event.get("amount")
        money = _Money(amount) if amount else "—"
        lines.append(f"{day}   {event['symbol']:<16} {kind:<10} {money}")
    if not events:
        lines.append("Нет подтверждённых выплат" if ru else "No confirmed payments")
    return Box(lines, width, height)
