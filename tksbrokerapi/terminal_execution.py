"""Review one exact T-Invest command at a time, independently of the paper ledger.

Run Handle on a dedicated worker. Render and Invalidate never perform I/O.
Create a new controller per verified login and call Invalidate on a ticket edit,
selection change or exit. A durable per-account claim precedes every single
dispatch. Only positive broker evidence retires a claim after interruption.
"""

import hashlib
import json
import re
import secrets
import sqlite3
from collections.abc import Callable
from contextlib import closing
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from fractions import Fraction
from pathlib import Path
from threading import Lock
from time import monotonic
from typing import Any
from uuid import uuid4

from tksbrokerapi._portfolio import NANOS_PER_UNIT, _CashNanos, _CurrencyCode
from tksbrokerapi.account_discovery import AccountAccess, AccountDirectory
from tksbrokerapi.domain.money import CleanBondValue, Money, Quotation
from tksbrokerapi.execution import InstrumentTerms, OrderIntent, ValidateOrder

type Row = dict[str, Any]
type Text = tuple[str, str]

_WAIT = ("Outcome unresolved. Stop and use reconcile.", "Результат неясен. Остановитесь и введите reconcile.")
_DENIED = ("Check failed. Refresh the ticket and account.", "Проверка не прошла. Обновите заявку и счёт.")
_CHANGED = ("Review expired or changed. Review again.", "Условия изменились или истекли. Повторите review.")
_LIMIT = ("Insufficient own funds or lots.", "Недостаточно собственных средств или лотов.")
_UNSUPPORTED = ("Unsupported instrument or order.", "Инструмент или заявка не поддерживается.")
_UNAVAILABLE = ("Trading unavailable for this order.", "Торги для такой заявки недоступны.")
_STOPS = {"stop": "STOP_LOSS", "stop-limit": "STOP_LIMIT", "take-profit": "TAKE_PROFIT"}


class _Reject(Exception):
    """Carry one fixed bilingual error, never a provider diagnostic."""

    def __init__(self, message: Text) -> None:
        """Save the approved display message."""

        super().__init__(message[0])
        self.message = message


def _Require(ok: object, reason: Text = _DENIED) -> None:
    """Stop when evidence is incomplete or contradictory."""

    if not ok:
        raise _Reject(reason)


def _Integer(value: object) -> int:
    """Decode a nonnegative lot count without accepting booleans or floats."""

    _Require(type(value) in (str, int) and re.fullmatch(r"[0-9]{1,19}", str(value)))
    count = int(str(value))
    _Require(count < 2**63)
    return count


def _Amount(raw: object, currency: str | None = None) -> Decimal:
    """Require a complete exact quotation or a matching MoneyValue."""

    nano = _CashNanos(raw)
    if nano is None or not isinstance(raw, dict):
        raise _Reject(_DENIED)
    if currency:
        _Require(_CurrencyCode(raw.get("currency", "")).upper() == currency)
    return Decimal(f"{nano}e-9")


def _Wire(value: Decimal) -> Row:
    """Require an exact, positive wire price with at most nine fractional digits."""

    _Require(type(value) is Decimal and value.is_finite() and value > 0 and -9 <= value.adjusted() <= 18)
    nano = Fraction(value) * NANOS_PER_UNIT
    _Require(nano.denominator == 1)
    units, remainder = divmod(nano.numerator, NANOS_PER_UNIT)
    _Require(units < 2**63)
    return {"units": str(units), "nano": remainder}


def _Show(value: Decimal) -> str:
    """Keep significant fractional digits while suppressing zero padding."""

    text = format(value, "f")
    return text.rstrip("0").rstrip(".") if "." in text else text


def _Valid(row: Row, uid: str) -> None:
    """Reject error envelopes and mismatched instrument identities."""

    _Require(type(row) is dict and "error" not in row and "code" not in row and row.get("instrumentUid", uid) == uid)


def _Receipt(action: Row, result: Row, account: str) -> bool:
    """Require matching native IDs and quantities. A partial fill stays unresolved."""

    _Valid(result, action["uid"])
    _Require(result.get("accountId", account) == account)
    if action["route"].endswith("/PostStopOrder"):
        return bool(result.get("stopOrderId") and result.get("orderRequestId") == action["request"])
    if action["route"].endswith("/CancelStopOrder"):
        return result.get("stopOrderId") == action["target"] and result.get("status") == "STOP_ORDER_STATUS_CANCELED"
    state = result.get("executionReportStatus")
    if action["route"].endswith("/CancelOrder"):
        return result.get("orderId") == action["target"] and state == "EXECUTION_REPORT_STATUS_CANCELLED"
    _Require(
        result.get("orderRequestId") == action["request"] and result.get("orderId")
        and result.get("instrumentUid") == action["uid"]
        and result.get("direction") == action["side"] and _Integer(result.get("lotsRequested")) == action["lots"]
    )
    filled = _Integer(result.get("lotsExecuted"))
    if state == "EXECUTION_REPORT_STATUS_FILL":
        return filled == int(action["lots"])
    if state == "EXECUTION_REPORT_STATUS_NEW":
        return filled == 0 and action["kind"] == "limit"
    return state in ("EXECUTION_REPORT_STATUS_REJECTED", "EXECUTION_REPORT_STATUS_CANCELLED") and filled == 0


@dataclass(frozen=True, repr=False)
class _Review:
    """Bind the on-screen proposal to detached exact wire fields and optional child index."""

    command: str
    plan: tuple[Row, ...]
    selected: Row
    operation: Row
    body: Row
    details: tuple[Text, ...]
    code: str
    expires: float


class Execution:
    """Run one verified account with explicit single-child operator confirmations."""

    def __init__(self, market: Any, *, journal: Path | None = None, clock: Callable[[], float] = monotonic) -> None:
        """Construct an inert controller. The first claim creates a private recovery journal."""

        self._market = market
        self._account = market.account_id
        self._mode = market.mode
        self._clock = clock
        self._path = journal or Path.home() / ".tksbrokerapi" / "terminal-orders.sqlite3"
        self._scope = hashlib.sha256(json.dumps([self._mode, self._account]).encode()).hexdigest()
        self._lock = Lock()
        self._worker = Lock()
        self._generation = 0
        self._pending: _Review | None = None
        self._lines: tuple[Text, ...] = ()
        self._series: tuple[Row, ...] = ()
        self._index = 0
        self._symbol = ""

    def Invalidate(self) -> None:
        """Retire the current ticket immediately. Never discard an uncertain outcome."""

        with self._lock:
            self._generation += 1
            self._pending = None
            self._series = ()
            self._index = 0
            self._symbol = ""
            self._lines = ()

    def _Journal(self, action: Row | None = None, *, retire: str = "") -> Row | None:
        """Use an atomic durable claim per scope. Save only opaque identity and recovery fields."""

        if action is None and not self._path.exists():
            return None
        self._path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
        with closing(sqlite3.connect(self._path, timeout=1)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS pending(scope TEXT PRIMARY KEY, ref TEXT, action TEXT)")
            if retire:
                db.execute("DELETE FROM pending WHERE scope=? AND ref=?", (self._scope, retire))
            if action is not None:
                db.execute("INSERT INTO pending VALUES(?,?,?)", (self._scope, action["request"], json.dumps(action)))
            row = db.execute("SELECT action FROM pending WHERE scope=?", (self._scope,)).fetchone()
            return dict(json.loads(row[0])) if row else None

    def _Verify(self) -> None:
        """Require one open, full-access account on the same explicit route."""

        _Require(self._mode in ("live", "sandbox") and self._account and self._mode == self._market.mode
                 and self._account == self._market.account_id)
        evidence = self._market.Verify()
        _Require(evidence is not False and self._mode == self._market.mode and self._account == self._market.account_id)
        _Require(isinstance(evidence, AccountDirectory) and evidence.complete is True
                 and len(evidence.entries) == 1 and evidence.environment.value == self._mode)
        row = evidence.entries[0]
        _Require(row.account.account_id == self._account and row.is_open is True and row.access is AccountAccess.FULL
                 and row.account.environment == evidence.environment and row.account.provider == evidence.provider)

    def _Target(self, selected: Row, stop: bool) -> Row:
        """Resolve the same displayed order across refreshes. Never retarget by row index."""

        key = "stopOrderId" if stop else "orderId"
        target = selected.get(key)
        _Require(type(target) is str and target.strip())
        matches = [r for r in self._market.Activity("stops" if stop else "orders") if r.get(key) == target]
        _Require(len(matches) == 1 and selected == matches[0], _CHANGED)
        _Require(selected.get("accountId", self._account) == self._account)
        if stop:
            _Require(selected.get("status") == "STOP_ORDER_STATUS_ACTIVE")
        else:
            _Require(selected.get("executionReportStatus") in (
                "EXECUTION_REPORT_STATUS_NEW", "EXECUTION_REPORT_STATUS_PARTIALLYFILL",
            ))
        return selected

    def _Build(
        self, command: str, plan: tuple[Row, ...], index: int, selected: Row, symbol: str, instrument: Row, key: str,
    ) -> tuple[Row, Row, tuple[Text, ...]]:
        """Construct one action from fresh broker evidence. Repeat before consuming its grant."""

        self._Verify()
        words = command.split()
        action = words[0]
        uid = instrument.get("uid") or instrument.get("instrumentUid")
        if selected:
            target = self._Target(selected, words[1] == "stop")
            uid = target["instrumentUid"]
        if type(uid) is not str or not uid.strip():
            raise _Reject(_DENIED)
        item = self._market.Instrument(uid)
        _Valid(item, uid)
        _Require(item["uid"] == uid and re.fullmatch(r"[a-zA-Z0-9._@-]{1,32}", item["ticker"]))
        ticker = item["ticker"].upper()
        lot = _Integer(item["lot"])
        _Require(lot > 0)
        scope = f"{self._mode.upper()}  ·  ***{self._account[-3:] if len(self._account) > 3 else ''}  ·  {ticker}"
        details: list[Text] = [(scope, scope)]
        meta: Row = {"request": key, "uid": uid, "target": "", "ticker": ticker, "lot": lot}
        if selected:
            stop_order = words[1] == "stop"
            field = "stopOrderId" if stop_order else "orderId"
            meta["target"] = selected[field]
            requested = _Integer(selected["lotsRequested"])
            done = 0 if stop_order else _Integer(selected["lotsExecuted"])
            _Require(requested > done)
            side = {"ORDER_DIRECTION_BUY": "buy", "ORDER_DIRECTION_SELL": "sell",
                    "STOP_ORDER_DIRECTION_BUY": "buy", "STOP_ORDER_DIRECTION_SELL": "sell"}[selected["direction"]]
            ref = f"#{words[-1] if stop_order else words[1]}  {side}  {requested - done}/{requested}"
            details.append((f"Open lots  {ref}", f"Открыто лотов  {ref}"))
            previous = selected.get("stopPrice" if stop_order else "initialSecurityPrice")
            if isinstance(previous, dict):
                old = f"{_Show(_Amount(previous))} {_CurrencyCode(previous.get('currency', '')).upper()}"
                details.append((f"Current price  {old}", f"Текущая цена  {old}"))
            if action == "revoke":
                meta["route"] = "StopOrdersService/CancelStopOrder" if stop_order else "OrdersService/CancelOrder"
                details.append(("CANCEL STOP" if stop_order else "CANCEL ORDER",
                                "СНЯТЬ СТОП" if stop_order else "СНЯТЬ ЗАЯВКУ"))
                details.append(("Fills may race cancellation.", "Возможно исполнение до снятия."))
                return meta, {field: selected[field]}, tuple(details)

            _Require(action == "amend" and not stop_order and not done and selected["orderType"] == "ORDER_TYPE_LIMIT")
            _Require(re.fullmatch(r"[0-9]{1,18}(?:[.][0-9]{1,9})?", words[3]))
            leg: Row = {"side": side, "lots": _Integer(words[2]), "kind": "limit",
                        "price": Decimal(words[3]), "stop": None}
            details.append(("REPLACE LIMIT · original may be cancelled", "ЗАМЕНА · исходная заявка может быть снята"))
        else:
            _Require(ticker == symbol and lot == _Integer(instrument["lot"])
                     and _Amount(item["minPriceIncrement"]) == _Amount(instrument["minPriceIncrement"]), _CHANGED)
            leg = plan[index]
            details.append((f"Child {index + 1}/{len(plan)} · confirm individually",
                            f"Часть {index + 1}/{len(plan)} · подтвердите отдельно"))

        kind, side, lots, price, trigger = (leg[k] for k in ("kind", "side", "lots", "price", "stop"))
        _Require(kind in ("limit", "market", *_STOPS) and side in ("buy", "sell"), _UNSUPPORTED)
        category = item.get("instrumentType")
        _Require(category in ("share", "etf", "bond"), _UNSUPPORTED)
        _Require(item.get("apiTradeAvailableFlag") is True and item.get(side + "AvailableFlag") is True, _UNAVAILABLE)
        for supplied in (price, trigger):
            if supplied is not None:
                _Wire(supplied)
        now = datetime.now(UTC)
        tick = _Amount(item["minPriceIncrement"])
        native = ("stop_limit" if price is not None else "stop") if kind in _STOPS else kind
        ValidateOrder(OrderIntent(key, uid, lot, lots, side, native, price, trigger),
                      InstrumentTerms(uid, lot, tick, now + timedelta(seconds=45), True), now)
        status = self._market.Check("MarketDataService/GetTradingStatus", {"instrumentId": uid})
        _Valid(status, uid)
        availability = "limitOrderAvailableFlag" if price is not None else "marketOrderAvailableFlag"
        _Require(status.get("apiTradeAvailableFlag") is True and status.get(availability) is True, _UNAVAILABLE)
        currency = _CurrencyCode(item.get("currency", "")).upper()
        _Require(currency)
        quote = price or trigger
        if quote is None:
            current = self._market.Book(uid)
            _Require(current.get("instrumentUid") == uid and current.get("isConsistent", True) is True, _UNAVAILABLE)
            entries = current["asks" if side == "buy" else "bids"]
            _Require(entries and sum(_Integer(row["quantity"]) for row in entries) >= lots, _UNAVAILABLE)
            quote = _Amount(entries[0]["price"])
        bond = category == "bond"
        cash = quote
        if bond:
            terms = item if "nominal" in item else self._market.Instrument(uid, "bond")
            _Require(terms["uid"] == uid and _Integer(terms["lot"]) == lot)
            nominal = Money(_Amount(terms["nominal"], currency), currency)
            cash = CleanBondValue(Quotation(quote, "percent"), nominal).amount
            meta["nominal"] = str(nominal.amount)

        direction = "ORDER_DIRECTION_" + side.upper()
        meta.update(lots=lots, kind=kind, side=direction, currency=currency, tick=str(tick))
        quoted = _Wire(cash)
        base = {"instrumentId": uid}
        bounds = self._market.Check("OrdersService/GetMaxLots", dict(base, price=quoted))
        _Valid(bounds, uid)
        maximum = _Integer(bounds[side + "Limits"][side + "MaxLots"])
        if side == "buy" and price is None:
            maximum = min(maximum, _Integer(bounds["buyLimits"]["buyMaxMarketLots"]))
        _Require(maximum >= lots, _LIMIT)
        cost = self._market.Check("OrdersService/GetOrderPrice", dict(
            base, price=quoted, direction=direction, quantity=str(lots),
        ))
        _Valid(cost, uid)
        _Require(_Integer(cost["lotsRequested"]) == lots)
        clean = _Amount(cost["initialOrderAmount"], currency)
        _Require(Fraction(clean) == Fraction(cash) * lots * lot)
        fee = _Amount(cost["executedCommission"], currency)
        interest = _Amount(cost["extraBond"]["aciValue"], currency) if bond else Decimal(0)
        total = _Amount(cost["totalOrderAmount"], currency)
        _Require(fee >= 0 and interest >= 0 and total > 0)
        if side == "buy":
            _Require(_Amount(bounds["buyLimits"]["buyMoneyAmount"]) >= total >= clean, _LIMIT)
            _Require(Fraction(total) >= Fraction(clean) + Fraction(fee) + Fraction(interest))
            # A fresh positions read includes blocked money. Never add it back to buying power.
            positions = self._market.Check("OperationsService/GetPositions", {})
            _Require(positions.get("accountId", self._account) == self._account
                     and positions.get("limitsLoadingInProgress", False) is False)
            for name in ("money", "blocked"):
                balances = [row for row in positions[name] if row["currency"].upper() == currency]
                _Require(len(balances) <= 1)
                amount = _Amount(balances[0], currency) if balances else Decimal(0)
                _Require(amount >= (total if name == "money" else 0), _LIMIT)

        unit = "pts" if bond else currency
        title = f"{side.upper()} {kind.upper()}  {lots} × {lot} = {lots * lot}"
        details.append((f"{title} units", f"{title} шт."))
        tag = f"{_Show(quote)} {unit}"
        if trigger is not None:
            details.append((f"Trigger {_Show(trigger)} {unit} · GTC", f"Триггер {_Show(trigger)} {unit} · GTC"))
        if price is not None:
            details.append((f"Limit {tag}", f"Лимит {tag}"))
        else:
            details.append((f"Reference {tag} · NO PRICE CAP", f"Ориентир {tag} · ЦЕНА НЕ ОГРАНИЧЕНА"))
        details.extend((
            (f"Clean {_Show(clean)}  ·  Fee ~{_Show(fee)} {currency}",
             f"Сумма {_Show(clean)}  ·  Комиссия ~{_Show(fee)} {currency}"),
            (f"Total ~{_Show(total)} {currency}  ·  Own funds only", f"Итого ~{_Show(total)} {currency}  ·  Без плеча"),
        ))
        if bond:
            details.append((f"Accrued {_Show(interest)} {currency}", f"НКД {_Show(interest)} {currency}"))
        body: Row = {"quantity": str(lots), "confirmMarginTrade": False}
        if action == "amend":
            meta["route"] = "OrdersService/ReplaceOrder"
            body.update(orderId=meta["target"], idempotencyKey=key, price=quoted, priceType="PRICE_TYPE_CURRENCY")
        elif kind in _STOPS:
            meta["route"] = "StopOrdersService/PostStopOrder"
            body.update(
                instrumentId=uid, orderId=key, stopPrice=_Wire(trigger), direction="STOP_" + direction,
                expirationType="STOP_ORDER_EXPIRATION_TYPE_GOOD_TILL_CANCEL",
                stopOrderType="STOP_ORDER_TYPE_" + _STOPS[kind],
                exchangeOrderType="EXCHANGE_ORDER_TYPE_" + ("LIMIT" if price is not None else "MARKET"),
                priceType="PRICE_TYPE_POINT" if bond else "PRICE_TYPE_CURRENCY",
            )
            if price is not None:
                body["price"] = _Wire(price)
        else:
            meta["route"] = "OrdersService/PostOrder"
            body.update(instrumentId=uid, orderId=key, direction=direction, orderType="ORDER_TYPE_" + kind.upper())
            if price is not None:
                body.update(price=quoted, priceType="PRICE_TYPE_CURRENCY")
        return meta, body, tuple(details)

    def _Finish(self, operation: Row, reply: Row, generation: int) -> None:
        """Resolve only positive evidence. An absent, partial or conflicting reply stays paused."""

        if not _Receipt(operation, reply, self._account):
            if reply.get("executionReportStatus") == "EXECUTION_REPORT_STATUS_PARTIALLYFILL":
                filled = _Integer(reply["lotsExecuted"])
                self._Set(generation, (f"Partial fill · {filled} lots", f"Частичное исполнение · {filled} лот."), _WAIT)
                return
            raise _Reject(_WAIT)
        state = reply.get("executionReportStatus", "").removeprefix("EXECUTION_REPORT_STATUS_")
        state = state or ("CANCELED" if operation["target"] else "ACCEPTED")
        message = [(f"Broker · {state}", f"Брокер · {state}")]
        if "lotsExecuted" in reply:
            count = _Integer(reply["lotsExecuted"])
            message.append((f"Filled lots · {count}", f"Исполнено лотов · {count}"))
        self._Journal(retire=operation["request"])
        message.append(("No automatic replay. Review each child.", "Без автоповтора. Для каждой части нужен review."))
        self._Set(generation, *message)

    def _Set(self, generation: int, *lines: Text) -> None:
        """Prevent a late response from overwriting a different context."""

        with self._lock:
            if generation == self._generation:
                self._lines = lines

    def _Recover(self, operation: Row, generation: int) -> None:
        """Query a prior operation only. Missing evidence never authorizes a retry."""

        self._Verify()
        route = operation["route"]
        if route.endswith("/CancelStopOrder"):
            rows = self._market.Activity("stops")
            items = [row for row in rows if row.get("stopOrderId") == operation["target"]]
            _Require(len(items) == 1, _WAIT)
            result = items[0]
        elif route.endswith("/PostStopOrder"):
            # T-Invest stop lists do not reliably carry the original request key.
            raise _Reject(_WAIT)
        else:
            body = {"orderId": operation["request"], "orderIdType": "ORDER_ID_TYPE_REQUEST"}
            if route.endswith("/CancelOrder"):
                body = {"orderId": operation["target"]}
            result = self._market.Check("OrdersService/GetOrderState", body)
        self._Finish(operation, result, generation)

    def Handle(
        self, command: str, *, symbol: str, instrument: Row, book: Row, plan: tuple[Row, ...],
        orders: tuple[Row, ...] = (),
    ) -> None:
        """Run one review, send, abort or reconciliation on the host's single worker."""

        if command == "abort":
            self.Invalidate()
            return
        if not self._worker.acquire(blocking=False):
            return
        with self._lock:
            generation, review, index = self._generation, self._pending, self._index
            self._pending = None
            self._lines = (("Verifying…", "Проверка…"),)
        claimed = False
        try:
            _Require(command.isprintable() and len(command) <= 100)
            _Require(self._mode in ("live", "sandbox"), ("READ ONLY", "ТОЛЬКО ЧТЕНИЕ"))
            previous = self._Journal()
            if previous:
                claimed = True
                if command == "reconcile":
                    self._Recover(previous, generation)
                    return
                raise _Reject(_WAIT)
            if command == "reconcile":
                self._Set(generation, ("No pending requests.", "Нет запросов для сверки."))
                return

            instrument, plan = deepcopy(instrument), deepcopy(plan)
            sending = command.startswith("send ")
            if sending:
                if review is None or command != "send " + review.code or self._clock() >= review.expires:
                    raise _Reject(_CHANGED)
                _Require(plan == review.plan, _CHANGED)
                command, selected, key = review.command, review.selected, review.operation["request"]
            else:
                selected = {}
                key = str(uuid4())
                if command != "review":
                    _Require(re.fullmatch(r"revoke (?:stop )?[1-9][0-9]{0,5}|amend [1-9][0-9]{0,5} [0-9]+ [0-9.]+", command))
                    words = command.split()
                    selected = deepcopy(orders[int(words[2] if words[1] == "stop" else words[1]) - 1])
                    _Require(selected)

            if command == "review":
                with self._lock:
                    _Require(generation == self._generation, _CHANGED)
                    if self._series != plan or self._symbol != symbol:
                        self._series, self._symbol, self._index = plan, symbol, 0
                        index = 0
                _Require(0 <= index < len(plan) <= 64,
                         ("Prepare a new ticket first.", "Сначала подготовьте новую заявку."))
            built = self._Build(command, plan, index, selected, symbol, instrument, key)
            operation, body, details = built
            if not sending:
                code = f"{secrets.randbelow(1_000_000):06}"
                with self._lock:
                    if generation == self._generation:
                        self._pending = _Review(command, plan, selected, operation, body, details, code, self._clock() + 45)
                        self._lines = details
                return

            if review is None or built != (review.operation, review.body, review.details):
                raise _Reject(_CHANGED)
            _Require(self._clock() < review.expires, _CHANGED)
            self._Journal(operation)
            with self._lock:
                ready = (
                    generation == self._generation and self._clock() < review.expires
                    and self._market.mode == self._mode and self._market.account_id == self._account
                )
                if ready and command == "review":
                    self._index += 1
            if not ready:
                self._Journal(retire=key)
                raise _Reject(_CHANGED)

            claimed = True
            response = self._market.Submit(operation["route"], body)
            if operation["route"].endswith("/CancelOrder"):
                self._Recover(operation, generation)
            elif operation["route"].endswith("/CancelStopOrder"):
                _Valid(response, operation["uid"])
                _Require(response.get("time"), _WAIT)
                # The synchronous stop cancellation contract returns only its cancellation timestamp.
                self._Journal(retire=key)
                self._Set(generation, ("Stop cancellation acknowledged.", "Снятие стопа подтверждено."))
            else:
                self._Finish(operation, response, generation)
        except _Reject as error:
            self._Set(generation, _WAIT if claimed else error.message)
        except Exception:  # noqa: BLE001 - Do not expose provider diagnostics in the terminal.
            self._Set(generation, _WAIT if claimed else _DENIED)
        finally:
            self._worker.release()

    def Render(self, width: int, height: int, *, lang: str) -> tuple[str, ...]:
        """Render a detached bilingual review, preserving the confirmation code only if it fits."""

        if width <= 0 or height <= 0:
            return ()
        ru = int(lang.lower().startswith("ru"))
        with self._lock:
            review, entries = self._pending, self._lines
        lines = [text[ru] for text in entries]
        if review:
            seconds = review.expires - self._clock()
            if seconds <= 0:
                return (_CHANGED[ru][:width],)
            lines.append(f"send {review.code}   ·   abort   ·   {int(seconds)} s")
            if len(lines) > height or any(len(line) > width for line in lines):
                return (("Enlarge terminal to review." if not ru else "Увеличьте окно для просмотра.")[:width],)
        return tuple(line[:width] for line in lines[:height])
