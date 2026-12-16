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

    if view == "history":
        zone = ("мест." if ru else "local") if local else "UTC"
        lines = [("Дата" if ru else "Date") + f" {zone:<12}" +
                 ("Тикер        Операция                       Сумма" if ru else
                  "Ticker       Operation                     Payment")]
    elif view == "orders":
        lines = ["  #  Тикер         Сторона     Исполнено / лоты    · stops" if ru else
                 "  #  Ticker        Side         Filled / requested lots    · stops"]
    else:
        lines = ["  #  Стоп-заявки    Сторона    Лоты    Цена    · orders" if ru else
                 "  #  Stop orders    Side         Lots    Trigger    · orders"]
    for i, row in enumerate(rows[offset:offset + max(1, height - 4)], offset + 1):
        ticker = _Text(row.get("ticker"))[:12]
        if view == "history":
            stamp = _Stamp(row.get("date", ""), local)
            kind = _Text(row.get("type")).removeprefix("OPERATION_TYPE_")
            money = _Money(row.get("payment"))
            prefix = f"{stamp:<18} {ticker:<12} "
            field = max(1, width - len(prefix) - len(money) - 5)
            lines.append(prefix + kind[:field].ljust(field) + " " + money)
        else:
            side = _Text(row.get("direction")).split("_")[-1]
            lots = str(row.get("lotsRequested", "—"))
            if view == "orders":
                value = str(row.get("lotsExecuted", "—")) + " / " + lots
            else:
                value = lots + "   " + _Money(row.get("stopPrice"))
            lines.append(f"{i:>3}  {ticker:<13} {side:<12} {value}")
    if not rows:
        lines.append("Нет записей" if ru else "No entries")
    lines.append(f"↑ ↓   {offset + 1 if rows else 0} / {len(rows)}")
    return Box(lines, width, height)


def Search(rows: list[Row], selected: int, width: int, height: int, ru: bool) -> tuple[str, ...]:
    """Show disambiguating venue and FIGI before adding a selection."""

    lines = ["find <текст>  ·  ↑ ↓ выбор   Enter в избранное   unfav ТИКЕР" if ru else
             "find <text>  ·  ↑ ↓ select   Enter add favorite   unfav TICKER"]
    if rows:
        chosen = rows[selected]
        lines.extend([f"{selected + 1}/{len(rows)}   " + _Text(chosen.get("name")),
                      "FIGI  " + _Text(chosen.get("figi")) + "    ISIN  " + _Text(chosen.get("isin"))])
        count = max(1, height - 5)
        first = max(0, selected - count + 1)
        for i, item in enumerate(rows[first:first + count], first):
            lines.append(f"{'>' if i == selected else ' '} {_Text(item.get('ticker')):<14} "
                         f"{_Text(item.get('classCode')):<9} {_Text(item.get('name'))}")
    else:
        lines.append("find SBER    find Газпром    fav SBER:TQBR")
    return Box(lines, width, height)


def Calendar(events: list[Row], start: int, width: int, height: int, ru: bool, local: bool) -> tuple[str, ...]:
    """Show future payments per bond. Never treat a missing coupon rate as a known payout."""

    lines = ["Портфель  ·  365 дней  ·  на одну облигацию   ↑ ↓" if ru else
             "Holdings  ·  365 days  ·  per bond   ↑ ↓",
             "Дата         Тикер            Выплата    Сумма" if ru else
             "Date         Ticker           Event      Amount"]
    for event in events[start:start + max(1, height - 4)]:
        day = _Stamp(event.get("date", ""), local, day=True)
        kind = ("Погашение" if ru else "Maturity") if event.get("maturity") else ("Купон" if ru else "Coupon")
        amount = event.get("amount")
        money = _Money(amount) if amount else "—"
        lines.append(f"{day}   {event['symbol']:<16} {kind:<10} {money}")
    if not events:
        lines.append("Нет подтверждённых выплат" if ru else "No confirmed payments")
    return Box(lines, width, height)
