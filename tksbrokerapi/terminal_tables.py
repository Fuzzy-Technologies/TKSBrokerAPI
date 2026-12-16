"""Format T-Invest portfolio, last-price and order-book observations without I/O.

Return plain monochrome text. Hosts may style the leading Ask, Bid and >
markers after layout. No prices or totals are reconstructed from screen text.
"""

from datetime import UTC, datetime
from typing import Any
from unicodedata import combining, east_asian_width

from tksbrokerapi._portfolio import NANOS_PER_UNIT, _CashNanos, _CurrencyCode

type Row = dict[str, Any]
type Level = tuple[int, int]
_MISSING = "—"


def _Text(value: object) -> str:
    """Keep printable single-cell labels and reject control sequences."""

    if type(value) is not str or not value.strip() or not value.isprintable():
        return _MISSING
    return "".join(c if not combining(c) and east_asian_width(c) not in ("W", "F") else "?" for c in value)


def _Rows(value: object) -> list[Row]:
    """Only treat an array of objects as observations."""

    return [item for item in value if isinstance(item, dict)] if isinstance(value, (list, tuple)) else []


def _Number(value: int | None) -> str:
    """Display integer billionths exactly, including a negative fractional unit."""

    if value is None:
        return _MISSING
    units, nano = divmod(abs(value), NANOS_PER_UNIT)
    return (("-" if value < 0 else "") + f"{units}.{nano:09}").rstrip("0").rstrip(".")


def _Unit(money: object) -> str:
    """Do not infer a currency from the account or the portfolio total."""

    return _CurrencyCode(money.get("currency", "")).upper() if isinstance(money, dict) else ""


def _Money(money: object) -> str:
    """Present the broker-reported total in its own currency."""

    return f"{_Number(_CashNanos(money))} {_Unit(money) or _MISSING}"


def _Time(value: object) -> str:
    """Normalize offset-aware last-price times to UTC to the second."""

    try:
        if isinstance(value, str):
            stamp = datetime.fromisoformat(value)
            if stamp.utcoffset() is not None:
                return stamp.astimezone(UTC).strftime("%m-%d %H:%M:%S")
    except (ValueError, OverflowError):
        pass
    return _MISSING


def _Levels(entries: object, *, bids: bool) -> list[Level]:
    """Sort from the inside out without changing the source arrays."""

    levels = []
    for row in _Rows(entries):
        price, lots = _CashNanos(row.get("price")), row.get("quantity")
        if type(lots) is str and lots.isascii() and lots.isdecimal() and len(lots) <= 19:
            lots = int(lots)
        if price is not None and type(lots) is int and 0 < lots < 2**63:
            levels.append((price, lots))
    return sorted(levels, reverse=bids)


def _Depth(
    label: str, unit: str, timestamp: str, bids: list[Level], asks: list[Level], width: int, height: int, offset: int,
) -> list[str]:
    """Center the true spread between the nearest visible asks and bids."""

    if not asks and not bids:
        return [f"> {label}   Order book unavailable"]
    slots = max(0, height - 4)
    start = min(offset, max(len(asks), len(bids)) - 1)
    above = min(len(asks[start:]), slots // 2)
    below = min(len(bids[start:]), slots - above)
    sell = asks[start:start + slots - below]
    buy = bids[start:start + below]
    levels = sell + buy
    price_width = max([12, *(len(_Number(p)) for p, _ in levels)])
    lot_width = max([6, *(len(str(q)) for _, q in levels)])
    peak = max((q for _, q in levels), default=1)
    bar = max(0, width - price_width - lot_width - 10)

    def Line(side: str, level: Level) -> str:
        """Scale horizontal bars against the largest visible size in lots."""

        price, lots = level
        size = (lots * bar + peak - 1) // peak
        return f"{side:<4} {_Number(price):>{price_width}} │ {lots:>{lot_width}}  " + "█" * size

    difference = _Number(asks[0][0] - bids[0][0]) if asks and bids else _MISSING
    title = f"> {label}   Order book  ·  {unit}"
    if timestamp != _MISSING:
        title += (" " + timestamp + " UTC").rjust(max(0, width - len(title)))
    return [
        title,
        f"Side {'Price':>{price_width}} │ {'Lots':>{lot_width}}  Size",
        "─" * width,
        *(Line("Ask", level) for level in reversed(sell)),
        f"Spread   {difference} {unit}  ".ljust(width, "─"),
        *(Line("Bid", level) for level in buy),
    ]


def _Table(
    rows: list[tuple[str, ...]], labels: tuple[str, ...], symbol: str, width: int, height: int, offset: int,
) -> list[str]:
    """Scroll to the selected ticker and reserve space for exact numeric cells."""

    if not rows:
        return ["No rows available"]
    count = max(1, height - 2)
    selected = next((i for i, row in enumerate(rows) if row[0] == symbol), None)
    if selected is not None:
        offset = min(selected, max(offset, selected - count + 1))
    start = min(offset, max(0, len(rows) - count))
    visible = rows[start:start + count]
    sizes = [max(map(len, column)) for column in zip(labels, *visible, strict=True)]
    left = width - 2 * len(labels) - sum(sizes[1:])
    if left < 6 and labels[-1] == "Type":
        # Preserve numeric cells first when a quantity and price are both very wide.
        return _Table([row[:-1] for row in rows], labels[:-1], symbol, width, height, offset)
    if left < 6 and labels[1] == "Qty":
        # Even two signed 64-bit nano values must stay readable at 60 columns.
        return _Table([(name, price, unit) for name, _, price, unit in rows],
                      ("Ticker", "Price", "Unit"), symbol, width, height, offset)
    sizes[0] = max(1, min(left, max(10, sizes[0])))
    space = max(0, width - 2 * len(labels) - sum(sizes))
    gap = " " * (2 + min(8, space // (len(labels) - 1)))

    def Line(row: tuple[str, ...], marker: str) -> str:
        """Abbreviate long names only. Numeric strings are never rounded."""

        name = row[0] if len(row[0]) <= sizes[0] else row[0][:sizes[0] - 1] + "…"
        cells = [name.ljust(sizes[0])]
        for field, value, size in zip(labels[1:], row[1:], sizes[1:], strict=True):
            cells.append(value.rjust(size) if field in ("Qty", "Price", "Last") else value.ljust(size))
        return marker + " " + gap.join(cells).rstrip()

    return [
        Line(labels, " "), "─" * width,
        *(Line(row, ">" if row[0] == symbol else " ") for row in visible),
    ]


def _NativeUnit(position: Row, price: object = None) -> str:
    """Keep order-book and trade points separate from portfolio money."""

    if position.get("instrumentType") in ("bond", "futures", "future"):
        return "points"
    return _Unit(price) or _Unit(position.get("currentPrice")) or "quote"


def _Frame(lines: list[str], width: int, depth: bool) -> tuple[str, ...]:
    """Keep the viewport edges continuous even when the quote feed is empty."""

    hint = " ↑ ↓  Ticker " if depth else " ↑ ↓  Ticker   ·   Enter  Depth "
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
    symbol: str, symbols: dict[str, str], offset: int = 0,
) -> tuple[str, ...]:
    """Render a bounded frame from the host's current snapshots without making requests."""

    if width <= 0 or height <= 0:
        return ()
    framed = width >= 60 and height >= 10
    if framed:
        width -= 4
        height -= 2
    offset = max(0, offset)
    positions = _Rows(portfolio.get("positions"))
    names = {uid: _Text(ticker) for ticker, uid in symbols.items()}
    held = {row["instrumentUid"]: row for row in positions if type(row.get("instrumentUid")) is str}
    label, uid = _Text(symbol), symbols.get(symbol)
    selected = held.get(uid or "", {})
    unit = _NativeUnit(selected)
    if not uid or book.get("instrumentUid", uid) != uid:
        book = {}
    bids = _Levels(book.get("bids"), bids=True)
    asks = _Levels(book.get("asks"), bids=False)
    lines: list[str] = []
    rows: list[tuple[str, ...]] = []

    if view == "depth":
        stamp = _Time(book.get("time") or book.get("orderbookTs"))
        lines = _Depth(label, unit, stamp, bids, asks, width, height, offset)
    elif view == "overview":
        total = "Total  " + _Money(portfolio.get("totalAmountPortfolio"))
        cash = "Cash  " + _Money(portfolio.get("totalAmountCurrencies"))
        lines.extend([f"{total}   │   {cash}"] if len(total) + len(cash) + 7 <= width else [total, cash])
        for item in positions:
            price = item.get("currentPrice")
            ticker = names.get(_Text(item.get("instrumentUid"))) or _Text(item.get("ticker") or item.get("figi"))
            rows.append((
                ticker, _Number(_CashNanos(item.get("quantity"))), _Number(_CashNanos(price)),
                _Unit(price) or _MISSING, _Text(item.get("instrumentType")),
            ))
        lines.extend(_Table(rows, ("Ticker", "Qty", "Price", "Unit", "Type"), label, width, height - len(lines), offset))
    elif view == "monitor":
        bid, ask = (_Number(levels[0][0]) if levels else _MISSING for levels in (bids, asks))
        pair = f"{label}   Bid {bid}  │  Ask {ask}  {unit}"
        if len(pair) <= width:
            lines.append(pair)
        else:
            lines.extend((f"Bid {bid} {unit}", f"Ask {ask} {unit}"))
        for ticker, key in symbols.items():
            entry = prices.get(key, {})
            if not isinstance(entry, dict) or entry.get("instrumentUid", key) != key:
                entry = {}
            position = held.get(key, {})
            price = entry.get("price")
            rows.append((
                _Text(ticker), _Number(_CashNanos(price)), _NativeUnit(position, price), _Time(entry.get("time")),
            ))
        lines.extend(_Table(rows, ("Ticker", "Last", "Unit", "Time UTC"), label, width, height - len(lines), offset))
    else:
        return ()
    if framed:
        return _Frame(lines[:height], width, view == "depth")
    return tuple(line[:width] for line in lines[:height])
