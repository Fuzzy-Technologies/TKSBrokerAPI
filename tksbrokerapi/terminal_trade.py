"""An isolated paper order ticket for the read-only terminal.

Every confirmation is a one-shot simulation against a supplied book snapshot.
No connector, credentials, background execution, account or file storage is
available here. Paper records never contribute to a portfolio projection.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from time import monotonic
from typing import Any

from tksbrokerapi._portfolio import NANOS_PER_UNIT, _CashNanos, _CurrencyCode
from tksbrokerapi.execution import InstrumentTerms, OrderIntent, ValidateOrder

type Row = dict[str, Any]
type Level = tuple[int, int]

_LIMIT = 64
_KINDS = {"market": 0, "limit": 1, "stop": 1, "stop-loss": 1, "take-profit": 1, "stop-limit": 2}


def _Count(value: object) -> int:
    """Parse bounded, strictly positive integers without accepting floats."""

    if type(value) not in (int, str) or not re.fullmatch(r"[1-9][0-9]{0,17}", str(value)):
        raise ValueError("lots")
    return int(str(value))


def _Price(value: str) -> int:
    """Keep operator quotations in integer billionths throughout planning."""

    if not re.fullmatch(r"[0-9]{1,18}(?:[.][0-9]{1,9})?", value):
        raise ValueError("price")
    units, _, fraction = value.partition(".")
    nano = int(units) * NANOS_PER_UNIT + int(fraction.ljust(9, "0"))
    if not nano:
        raise ValueError("price")
    return nano


def _Show(price: int) -> str:
    """Convert a positive price to an exact plain decimal."""

    units, nano = divmod(price, NANOS_PER_UNIT)
    return f"{units}.{nano:09}".rstrip("0").rstrip(".")


def _Inside(book: Row, uid: str, side: str) -> str:
    """Show the current touch as a reference only, without implying a fill."""

    if book.get("instrumentUid") != uid or book.get("isConsistent", True) is not True:
        return "—"
    levels = book.get(side)
    if not isinstance(levels, (list, tuple)):
        return "—"
    prices = [
        value for row in levels if isinstance(row, dict)
        and (value := _CashNanos(row.get("price"))) is not None and value > 0
    ]
    return _Show(max(prices) if side == "bids" else min(prices)) if prices else "—"


@dataclass(frozen=True)
class _Instrument:
    """Bind the simulated ticket to one instrument and its quotation units."""

    ticker: str
    uid: str
    lot: int
    tick: int
    unit: str


def _Selected(symbol: str, instrument: Row) -> _Instrument:
    """Reject ambiguous, stale or incomplete terms before preparing a ticket."""

    uid = instrument.get("uid") or instrument.get("instrumentUid")
    tick = _CashNanos(instrument.get("minPriceIncrement"))
    if (
        not re.fullmatch(r"[A-Z0-9._@-]{1,32}", symbol)
        or str(instrument.get("ticker", symbol)).upper() != symbol
        or type(uid) is not str or not uid.strip() or tick is None or tick <= 0
    ):
        raise ValueError("terms")
    unit = _CurrencyCode(instrument.get("currency", "")).upper() or "quote"
    if instrument.get("instrumentType") in ("bond", "future", "futures") or instrument.get("instrumentKind") in (
        "INSTRUMENT_TYPE_BOND", "INSTRUMENT_TYPE_FUTURES",
    ):
        unit = "pts"
    return _Instrument(symbol, uid, _Count(instrument.get("lot")), tick, unit)


@dataclass(frozen=True)
class _Order:
    """A session-local instruction and its independent simulated result in lots."""

    asset: _Instrument
    side: str
    lots: int
    kind: str
    prices: tuple[int, ...]
    state: str = "open"
    filled: int = 0

    def Describe(self) -> str:
        """Show triggers before limits in exactly the operator's input order."""

        return f"{self.side} {self.lots} {self.kind} " + " ".join(map(_Show, self.prices))


def _Plan(asset: _Instrument, tokens: list[str]) -> tuple[_Order, ...]:
    """Build single, grid or balanced child orders with shared domain validation."""

    now = datetime.now(UTC)
    terms = InstrumentTerms(asset.uid, asset.lot, Decimal(_Show(asset.tick)), now + timedelta(minutes=1), True)

    def Build(side: str, lots: int, kind: str, values: tuple[int, ...]) -> _Order:
        """Validate all legs before accepting even the first preview row."""

        if _KINDS.get(kind) != len(values) or any(value <= 0 for value in values):
            raise ValueError("syntax")
        native = {"stop-loss": "stop", "take-profit": "stop", "stop-limit": "stop_limit"}.get(kind, kind)
        intent = OrderIntent(
            "paper", asset.uid, asset.lot, lots, side, native,
            limit=Decimal(_Show(values[-1])) if native in ("limit", "stop_limit") else None,
            trigger=Decimal(_Show(values[0])) if native.startswith("stop") else None,
        )
        ValidateOrder(intent, terms, now)
        return _Order(asset, side, lots, kind, values)

    if tokens[0] == "grid":
        _, side, size, first, *args = tokens
        if first == "levels" and args:
            levels = [_Price(price) for price in args]
        else:
            step, count = args
            if _Count(count) > _LIMIT:
                raise ValueError("limit")
            delta = _Price(step) * (-1 if side == "buy" else 1)
            levels = [_Price(first) + index * delta for index in range(_Count(count))]
        if len(levels) > _LIMIT or len(set(levels)) != len(levels):
            raise ValueError("limit")
        return tuple(Build(side, _Count(size), "limit", (price,)) for price in levels)

    if tokens[0] == "split":
        _, side, quantity, ceiling, kind, *args = tokens
        total, cap = _Count(quantity), _Count(ceiling)
        children = (total + cap - 1) // cap
        if children > _LIMIT:
            raise ValueError("limit")
        base, residual = divmod(total, children)
        values = tuple(map(_Price, args))
        return tuple(Build(side, base + int(i < residual), kind, values) for i in range(children))

    side, quantity, kind, *args = tokens
    return (Build(side, _Count(quantity), kind, tuple(map(_Price, args))),)


def _Match(orders: tuple[_Order, ...], book: Row) -> tuple[_Order, ...]:
    """Consume each visible level once per ticket. Stops remain staged without a trigger feed."""

    buy = orders[0].side == "buy"
    if orders[0].kind not in ("market", "limit"):
        return orders
    if book.get("instrumentUid") != orders[0].asset.uid or book.get("isConsistent", True) is not True:
        raise ValueError("book")
    levels: list[Level] = []
    for row in book.get("asks" if buy else "bids", ()):
        price = _CashNanos(row.get("price")) if isinstance(row, dict) else None
        if price is None or price <= 0:
            raise ValueError("book")
        levels.append((price, _Count(row.get("quantity"))))
    levels.sort(reverse=buy)
    matched = []
    for order in orders:
        filled = 0
        while levels and filled < order.lots:
            price, size = levels[-1]
            if order.prices and (price > order.prices[0] if buy else price < order.prices[0]):
                break
            take = min(order.lots - filled, size)
            filled += take
            if size == take:
                levels.pop()
            else:
                levels[-1] = (price, size - take)
        state = "filled" if filled == order.lots else ("expired" if order.kind == "market" else "open")
        matched.append(replace(order, filled=filled, state=state))
    return tuple(matched)


@dataclass(frozen=True)
class _Ticket:
    """Retain the complete staged change until confirmed or discarded."""

    asset: _Instrument
    orders: tuple[_Order, ...]
    target: int | None
    expires: float

_MESSAGES = {
    "syntax": ("Check the command. Type help.", "Проверьте команду. Введите help."),
    "terms": ("Waiting for lot size and tick.", "Ждём размер лота и шаг цены."),
    "price": ("Use a positive price on the tick grid.", "Укажите положительную цену с шагом инструмента."),
    "lots": ("Use a positive whole number of lots.", "Количество лотов должно быть целым и больше нуля."),
    "limit": ("Use 1–64 distinct levels or 1–64 slices.", "Нужно 1–64 разных уровня или 1–64 части."),
    "book": ("Matching book unavailable.", "Нет стакана выбранного инструмента."),
    "order": ("No matching local order.", "Нет подходящей учебной заявки."),
    "expired": ("No current preview. Enter a new ticket.", "Нет актуального просмотра. Введите заявку заново."),
    "cleared": ("Preview dismissed.", "Предпросмотр сброшен."),
    "confirmed": ("Recorded locally. No broker writes.", "Записано локально. Брокеру ничего не отправлено."),
    "full": ("Local history full. Restart the panel.", "История заполнена. Перезапустите панель."),
}


def _Guide(ru: bool, width: int, room: int) -> list[str]:
    """Keep the first usable command and its effect visible on small screens."""

    heading = "Примеры команд" if ru else "Command examples"
    if room < 2:
        return [f"{heading}  ·  buy 1 market"]
    lines = []
    if room >= 4:
        lines.append("↑↓ Инструмент   Tab Дополнить   Enter Предпросмотр" if ru else
                     "↑↓ Instrument   Tab Complete   Enter Preview")
    if room >= 5:
        lines.append("buy / sell   лоты   тип заявки   [цена]" if ru else
                     "buy / sell   lots   order type   [price]")
    if room >= 7:
        lines.append("")
    lines.append(heading)
    if room >= 10:
        lines.append("")
    examples = (
        ("buy 1 market", "Купить 1 лот по рынку", "Buy 1 lot at market"),
        ("sell 2 limit 100", "Продать 2 лота от 100", "Sell 2 lots, minimum 100"),
        ("grid buy 2 100 0.5 4", "Сетка · 4 уровня по 2", "Grid · 4 levels of 2 lots"),
        ("split buy 11 4 limit 100", "Разбить 11 → 4 + 4 + 3", "Split 11 → 4 + 4 + 3"),
        ("sell 2 stop-limit 97 96", "Стоп 97, лимит 96", "Trigger 97, limit 96"),
        ("status", "Мои учебные заявки", "My paper orders"),
        ("cancel 1", "Снять учебную заявку №1", "Cancel paper order #1"),
        ("replace 1 2 limit 101", "Заменить №1 · 2 по 101", "Replace #1 · 2 at 101"),
        ("grid sell 2 levels 101 102 105", "Сетка с заданными ценами", "Grid with explicit prices"),
        ("sell 2 stop 97", "Стоп по цене 97", "Trigger at 97"),
        ("sell 2 take-profit 105", "Тейк-профит по 105", "Take profit at 105"),
        ("sell 2 stop-loss 95", "Стоп-лосс по 95", "Stop loss at 95"),
    )
    visible = examples[:room - len(lines)]
    column = max(len(command) for command, _, _ in visible)
    for command, russian, english in visible:
        hint = russian if ru else english
        lines.append(f"{command:<{column}}  │  {hint}" if column + 5 + len(hint) <= width else command)
    return lines


class TradePanel:
    """Hold only simulated orders for one terminal lifetime. No account is consulted."""

    def __init__(self, *, clock: Callable[[], float] = monotonic) -> None:
        """Create an empty, isolated paper history and inject a monotone test clock."""

        self._clock = clock
        self._orders: list[_Order] = []
        self._pending: _Ticket | None = None
        self._message = ""
        self._status = False
        self._detail: int | None = None

    def _Find(self, number: int, asset: _Instrument) -> _Order:
        """Reject foreign IDs, even when two instruments use the same ticker."""

        if number > len(self._orders) or self._orders[number - 1].asset != asset:
            raise ValueError("order")
        return self._orders[number - 1]

    def Preview(self, *, symbol: str, instrument: Row) -> tuple[Row, ...]:
        """Copy current new-order inputs only. No account, access or submission authority is conveyed."""

        ticket = self._pending
        if ticket is None or ticket.target is not None or self._clock() >= ticket.expires:
            return ()
        try:
            if ticket.asset != _Selected(symbol, instrument):
                return ()
        except (ValueError, TypeError):
            return ()
        return tuple({
            "side": row.side, "lots": row.lots, "kind": "stop" if row.kind == "stop-loss" else row.kind,
            "price": Decimal(_Show(row.prices[-1])) if row.kind in ("limit", "stop-limit") else None,
            "stop": Decimal(_Show(row.prices[0])) if row.kind not in ("market", "limit") else None,
        } for row in ticket.orders)

    def Handle(self, command: str, *, symbol: str, instrument: Row, book: Row) -> None:
        """Consume input once. Never send these words to a shell or a broker."""

        pending, self._pending = self._pending, None
        self._message, self._detail, self._status = "", None, False
        try:
            if type(command) is not str or not command.isprintable() or not command.strip() or len(command) > 512:
                raise ValueError("syntax")
            tokens = command.lower().split()
            if tokens in (["help"], ["clear"]):
                self._message = "cleared" if tokens == ["clear"] else ""
                return
            asset = _Selected(symbol, instrument)
            if tokens == ["confirm"]:
                if pending is None or pending.asset != asset or self._clock() >= pending.expires:
                    raise ValueError("expired")
                # Apply the complete simulated change or leave the old order untouched.
                result = _Match(pending.orders, book) if pending.orders else ()
                if pending.target is not None:
                    old = self._Find(pending.target, asset)
                    self._orders[pending.target - 1] = replace(old, state="replaced" if result else "cancelled")
                self._orders.extend(result)
                self._status = True
                self._message = "confirmed"
                return
            if tokens[0] == "status" and len(tokens) <= 2:
                if len(tokens) == 2:
                    self._detail = _Count(tokens[1])
                    self._Find(self._detail, asset)
                self._status = True
                return

            target = None
            if tokens[0] in ("cancel", "replace"):
                action, key, *rest = tokens
                target = _Count(key)
                old = self._Find(target, asset)
                if old.state != "open" or (action == "cancel" and rest):
                    raise ValueError("order")
                planned = _Plan(asset, [old.side, *rest]) if action == "replace" else ()
            else:
                planned = _Plan(asset, tokens)
            if len(self._orders) + len(planned) > 256:
                raise ValueError("full")
            self._pending = _Ticket(asset, planned, target, self._clock() + 60)
        except (ValueError, TypeError, ArithmeticError, IndexError) as error:
            reason = str(error)
            self._message = reason if reason in _MESSAGES else ("price" if "tick" in reason else "syntax")

    def Render(
        self, width: int, height: int, *, lang: str, symbol: str, instrument: Row, book: Row,
    ) -> tuple[str, ...]:
        """Display a paper-only ticket or simulated history without exposing native IDs."""

        if width <= 0 or height <= 0:
            return ()
        ru = lang.lower().startswith("ru")
        try:
            asset = _Selected(symbol, instrument)
        except (TypeError, ValueError):
            self._pending = None
            return (_MESSAGES["terms"][int(ru)][:width],)

        lot = "лот" if ru else "lot"
        units = "шт." if ru else "units"
        step = "шаг" if ru else "tick"
        lines = [f"{asset.ticker}  │  1 {lot} = {asset.lot} {units}  │  {step} {_Show(asset.tick)} {asset.unit}"]
        bid, ask = _Inside(book, asset.uid, "bids"), _Inside(book, asset.uid, "asks")
        lines.append(f"Bid {bid}   │   Ask {ask}   {asset.unit}")
        if height >= 8:
            lines.append("")
        ticket = self._pending
        if ticket and (ticket.asset != asset or self._clock() >= ticket.expires):
            ticket = self._pending = None
            self._message = "expired"

        if self._message:
            lines.append(_MESSAGES[self._message][int(ru)])
        if ticket:
            title = "Предпросмотр" if ru else "Preview"
            if ticket.target is not None:
                title += f"  {'replace' if ticket.orders else 'cancel'} #{ticket.target}"
            lots = sum(row.lots for row in ticket.orders)
            if lots:
                quantity = f"Лоты {lots}" if ru else f"{lots} {'lot' if lots == 1 else 'lots'}"
                title += f"  ×{len(ticket.orders)}  │  {quantity}  ·  {lots * asset.lot} {units}"
            seconds = max(0, int(ticket.expires - self._clock()))
            action = "confirm  Только симуляция   clear  Сброс" if ru else "confirm  PAPER ONLY   clear  Discard"
            lines.extend((title, f"{action}  │  {seconds} {'с' if ru else 's'}"))
            if ticket.target is not None:
                lines.append("− " + self._Find(ticket.target, asset).Describe())
            room = max(1, height - len(lines))
            descriptions = [f"+ {i:>2}  {row.Describe()}" for i, row in enumerate(ticket.orders, 1)]
            if len(descriptions) > room >= 3:
                descriptions = [*descriptions[:room - 2], "  ⋮", descriptions[-1]]
            lines.extend(descriptions)
            if ticket.orders and ticket.orders[0].kind not in ("market", "limit"):
                lines.append("Стоп хранится без автоисполнения." if ru else "Stop staged only. No trigger feed.")
        elif self._status:
            lines.append("ID   Исполнено / лоты  Состояние" if ru else "ID    Filled / lots   Status")
            states = {"open": "Открыта", "expired": "Истекла", "filled": "Исполнена",
                      "cancelled": "Снята", "replaced": "Заменена"}
            for i, order in reversed(list(enumerate(self._orders, 1))):
                if order.asset == asset and self._detail in (None, i):
                    state = states[order.state] if ru else order.state
                    lines.append(f"#{i:<3}  {order.filled}/{order.lots}  {state:<9}  {order.Describe()}")
            if not lines[-1].startswith("#"):
                lines.append("Нет учебных заявок." if ru else "No paper orders.")
            lines.append("status ID  ·  cancel ID  ·  replace ID 2 limit 100  ·  help")
        else:
            lines.extend(_Guide(ru, width, height - len(lines)))
        return tuple(line[:width].rstrip() for line in lines[:height])
