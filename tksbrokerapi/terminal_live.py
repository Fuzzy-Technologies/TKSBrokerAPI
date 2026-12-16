"""Interactive terminal with one market reader and an isolated order review worker."""

import json
import os
import re
import sys
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from http.client import HTTPException
from importlib import import_module
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any

from tksbrokerapi.connectors.tinvest.terminal import (
    ExecutionMarket,
    ReadOnlyMarket,
    Row,
    ScopeError,
)
from tksbrokerapi.terminal_catalogue import Activity, Box, Calendar, Search
from tksbrokerapi.terminal_positions import Text as _Text
from tksbrokerapi.terminal_tables import OrderedRows, RenderTable, _Money

_ACTIVITY = ("orders", "stops", "history")
_ERRORS = (OSError, HTTPException, LookupError, TypeError, ValueError, AttributeError)
_SYMBOL = re.compile(r"[A-Z0-9._@-]{1,32}")
_ACKS = {"subscribeOrderBookResponse": "orderBookSubscriptions", "subscribeLastPriceResponse": "lastPriceSubscriptions"}


def _Symbols(portfolio: Row) -> dict[str, str]:
    """Only provide local completion for unambiguous held instruments."""

    names: dict[str, set[str]] = {}
    for item in portfolio.get("positions", []):
        ticker, uid = item.get("ticker"), item.get("instrumentUid")
        if (item.get("instrumentType") != "currency" and isinstance(ticker, str)
                and re.fullmatch(r"[a-zA-Z0-9._@-]{1,32}", ticker) and isinstance(uid, str) and uid):
            names.setdefault(ticker.upper(), set()).add(uid)
    unique = [(key, next(iter(ids))) for key, ids in names.items() if len(ids) == 1]
    return dict(unique[:30])


class LiveSession:
    """Hold only the current account snapshot, portfolio prices and ten levels per instrument."""

    def __init__(self, market: ReadOnlyMarket, executor: Any = None) -> None:
        """Create an inert session. The host verifies account access before starting its worker."""

        self.market = market
        self._stop = Event()
        self._lock = Lock()
        self._worker = Thread(target=self._Run, name="tks-read-only", daemon=True)
        self._portfolio: Row = {}
        self._symbols: dict[str, str] = {}
        self._symbol = ""
        self._prices: dict[str, Row] = {}
        self._books: dict[str, Row] = {}
        self._activity: dict[str, list[Row]] = {}
        self._observed: dict[str, float] = {}
        self._offset = dict.fromkeys(_ACTIVITY, 0)
        self._view = "overview"
        self._mode = "Connecting"
        self._paused = False
        self._refresh = False
        self._failed = False
        self._lang = "en"
        self._local = True
        self._group = self._figi = False
        self._sort = ""
        self._breakdown = "type"
        self._offset.update(calendar=0, allocation=0, search=0)
        self._instruments: dict[str, Row] = {}
        self._daily: dict[str, Row] = {}
        self._coupons: dict[str, list[Row]] = {}
        self._favorites: dict[str, str] = {}
        self._found: list[Row] = []
        self._query: tuple[str, str] | None = None
        self._notice = ""
        self._stops = False
        self._trade: Any = None
        self._executor = executor
        self._dispatch: Thread | None = None
        self._reviewed = False
        self._shown: dict[str, tuple[Row, ...]] = {}
        self._trade_error = False

    def Start(self) -> None:
        """Start the single reader after the UI has bound the verified account."""

        self._worker.start()

    def Close(self) -> None:
        """Signal cancellation even when the network is unavailable."""

        self._stop.set()
        self.Leave("trade")
        if self._worker.is_alive():
            self._worker.join(timeout=6)
        if self._dispatch is not None:
            self._dispatch.join()

    def Commands(self) -> tuple[str, ...]:
        """Offer catalogue and display commands without recording free text in history."""

        with self._lock:
            return ("refresh", "pause", "resume", "group", "figi", "sort", "find", "fav", "unfav", "stops",
                    "allocation type", "allocation currency", "allocation positions",
                    *(f"sort {key}" for key in ("ticker", "name", "type", "qty", "price", "value", "pnl", "pct")),
                    *(f"depth {key.lower()}" for key in self._symbols))

    def CanSwitch(self) -> bool:
        """Block a profile change while a broker operation is still being processed."""

        return self._dispatch is None or not self._dispatch.is_alive()

    def Leave(self, view: str) -> None:
        """Dispose of confirmations on navigation."""

        if view == "trade":
            self._reviewed = False
            if self._trade is not None:
                self._trade.Handle("clear", symbol="", instrument={}, book={})
            if self._executor is not None:
                self._executor.Invalidate()
        if view == "orders":
            self._stops = False

    def _Say(self, en: str, ru: str) -> str:
        return ru if self._lang == "ru" else en

    def _Select(self, symbol: str) -> None:
        if symbol != self._symbol:
            self.Leave("trade")
            self._symbol = symbol
            self._trade = None

    def _Favorite(self, row: Row) -> None:
        """Keep favorites scoped to the current session, keyed by stable instrument ID."""

        name = str(row.get("ticker", "")).upper()
        uid = row.get("uid")
        if not _SYMBOL.fullmatch(name) or not isinstance(uid, str) or not uid:
            self._notice = self._Say("Unsupported instrument", "Инструмент недоступен")
        elif name in self._symbols and self._symbols[name] != uid:
            self._notice = self._Say("Ticker already in use on another venue", "Тикер уже занят другой площадкой")
        elif name not in self._symbols and len(self._symbols) >= 30:
            self._notice = self._Say("30 subscriptions. Remove a favorite first.", "Лимит 30. Удалите инструмент.")
        else:
            if name not in _Symbols(self._portfolio):
                self._favorites[name] = uid
            self._symbols[name] = uid
            self._Select(name)
            self._notice = self._Say("Watching ", "В мониторе ") + name

    def _Move(self, view: str, step: int) -> None:
        if view in self._offset:
            size = {"search": len(self._found), "calendar": len(self._Events()),
                    "allocation": len(self._portfolio.get("positions", ())) + 1}.get(view, len(self._activity.get(view, [])))
            self._offset[view] = max(0, min(self._offset[view] + step, size - 1))
        elif view in ("depth", "overview", "monitor"):
            order = OrderedRows("overview" if view == "overview" else "monitor", portfolio=self._portfolio,
                                symbols=self._symbols, instruments=self._instruments, prices=self._prices,
                                grouped=self._group, sort=self._sort)
            names = tuple(name for name, _ in order)
            if names:
                index = names.index(self._symbol) if self._symbol in names else (-1 if step > 0 else 0)
                self._Select(names[(index + step) % len(names)])

    def Handle(self, view: str, key: str) -> str | None:
        """Handle local commands only. Return an optional destination view."""

        verb, _, value = key.partition(" ")
        value = value.strip()
        with self._lock:
            self._notice = ""
            if key in ("up", "down"):
                self._Move("stops" if self._stops and view == "orders" else view, 1 if key == "down" else -1)
            elif key == "enter" and view == "search" and self._found:
                self._Favorite(self._found[self._offset["search"]])
                return "monitor"
            elif key == "enter" and view in ("overview", "monitor"):
                return "depth"
            elif verb == "lang" and value in ("en", "ru"):
                self._lang = value
            elif verb == "time" and value in ("local", "utc"):
                self._local = value == "local"
            elif key == "stops":
                self._stops = not self._stops
                return "orders"
            elif key == "group":
                self._group = not self._group
            elif key == "figi":
                self._figi = not self._figi
            elif verb == "sort" and value.removeprefix("-") in ("ticker", "name", "type", "qty", "price", "value",
                                                              "pnl", "pct", ""):
                self._sort = value if not value or value != self._sort else "-" + value.lstrip("-")
            elif verb == "allocation" and value in ("type", "currency", "positions"):
                self._breakdown = value
                self._offset["allocation"] = 0
                return "allocation"
            elif verb == "depth" and value.upper() in self._symbols:
                self._Select(value.upper())
                return "depth"
            elif verb in ("find", "search", "fav", "depth") and 0 < len(value) <= 80:
                self._found = []
                self._offset["search"] = 0
                self._query = verb, value
                self._notice = self._Say("Searching…", "Поиск…")
                return "search" if verb in ("find", "search") else "monitor"
            elif verb == "unfav":
                ticker = value.upper() or self._symbol
                self._favorites.pop(ticker, None)
                if ticker not in _Symbols(self._portfolio):
                    self._symbols.pop(ticker, None)
                    if ticker == self._symbol:
                        self._Select(next(iter(self._symbols), ""))
                return "monitor"
            elif key == "pause":
                self.Leave("trade")
                self._paused = True
            elif key == "resume":
                self._paused = False
                self._refresh = True
            elif key == "refresh":
                self._refresh = True
            elif verb in ("buy", "sell", "grid", "split", "cancel", "replace", "confirm", "clear", "status",
                          "review", "send", "revoke", "amend", "abort", "reconcile"):
                self._Ticket(key)
                return "trade"
            else:
                self._notice = self._Say("Check command arguments. F1 for help.", "Проверьте параметры. F1 — помощь.")
        return None

    def _Events(self) -> list[Row]:
        """Include known coupon amounts and identify maturity separately from redemption value."""

        events: list[Row] = []
        now = datetime.now(UTC)
        for row in self._portfolio.get("positions", []):
            if row.get("instrumentType") != "bond":
                continue
            uid = row.get("instrumentUid", "")
            symbol = _Text(row.get("ticker"))
            for entry in self._coupons.get(uid, []):
                events.append({"date": entry.get("couponDate", ""), "symbol": symbol, "amount": entry.get("payOneBond")})
            info = self._instruments.get(uid, {})
            if stamp := info.get("maturityDate"):
                with suppress(ValueError, TypeError):
                    if now <= datetime.fromisoformat(stamp) <= now + timedelta(days=365):
                        events.append({"date": stamp, "symbol": symbol, "maturity": True,
                                       "amount": None if info.get("amortizationFlag") else info.get("nominal")})
        return sorted(events, key=lambda x: x["date"])

    def _Panel(self) -> Any:
        if self._trade is None:
            self._trade = import_module("tksbrokerapi.terminal_trade").TradePanel()
        return self._trade

    def _Ticket(self, key: str) -> None:
        """Route paper commands locally, broker reviews and one-use confirmations to a separate worker."""

        if not self.CanSwitch() or self._failed:
            return
        verb = key.split()[0]
        uid = self._symbols.get(self._symbol, "")
        item, book = self._instruments.get(uid, {}), self._books.get(uid, {})
        try:
            panel = self._Panel()
        except ImportError:
            self._notice = self._Say("Install the ticket panel", "Модуль заявок не установлен")
            return
        if verb not in ("review", "send", "revoke", "amend", "abort", "reconcile"):
            self._reviewed = False
            if self._executor is not None:
                self._executor.Invalidate()
            panel.Handle(key, symbol=self._symbol, instrument=item, book=book)
            return
        if not self._executor:
            self._notice = self._Say("READ ONLY · paper only", "Только учебные заявки")
            return
        if key == "abort":
            self.Leave("trade")
            self._trade = None
            return
        if self._paused or self._mode.startswith("STALE") or self._trade_error:
            self._notice = self._Say("Blocked. Check connection.", "Операции заблокированы. Проверьте связь.")
            return
        if verb == "send" and not self._reviewed:
            self._notice = self._Say("Open the full review first.", "Сначала проверьте заявку полностью.")
            return
        self._reviewed = False
        plan = panel.Preview(symbol=self._symbol, instrument=item)
        scope = self._symbol
        orders = self._shown.get("stops" if key.startswith("revoke stop ") else "orders", ())

        def Process() -> None:
            """Never issue a retry or put an order into a delayed queue."""

            try:
                self._executor.Handle(key, symbol=scope, instrument=item, book=book, plan=plan, orders=orders)
            except Exception:  # noqa: BLE001 - prevent provider diagnostics from reaching the terminal
                self._trade_error = True
            finally:
                if verb in ("send", "reconcile"):
                    with self._lock:
                        self._refresh = True
                        self._shown.clear()
                        self._activity.clear()
                        for name in _ACTIVITY:
                            self._observed.pop(name, None)

        self._dispatch = Thread(target=Process, name="tks-order-review", daemon=False)
        self._dispatch.start()

    def _OrderFrame(self, width: int, height: int) -> tuple[str, ...]:
        """Do not show a confirmation code until every review line fits on screen."""

        self._reviewed = False
        if self._trade_error:
            return (self._Say("Order state unknown. Check the broker.", "Статус неизвестен. Сверьте у брокера."),)
        uid = self._symbols.get(self._symbol, "")
        if self._executor:
            if not self.CanSwitch():
                return (self._Say("Checking with broker…", "Проверка у брокера…"),)
            review = self._executor.Render(width, height, lang=self._lang)
            if review:
                self._reviewed = any(row.startswith("send ") for row in review)
                return tuple(review)
        try:
            panel = self._Panel()
        except ImportError:
            return ("Ticket panel unavailable",)
        heading = self._Say("Paper only. No broker submission.", "Только симуляция. Отправка отключена.")
        if self._executor:
            heading = self._Say("Broker: review → send CODE (one order)  ·  abort  ·  reconcile",
                                "Брокер: review → send КОД (одна заявка)  ·  abort  ·  reconcile")
        rows = panel.Render(width, max(1, height - 2), symbol=self._symbol, instrument=self._instruments.get(uid, {}),
                            book=self._books.get(uid, {}), lang=self._lang)
        return (heading, "─" * width, *rows)[:height]

    def _Account(self, width: int, height: int) -> tuple[str, ...]:
        directory = self.market.directory
        if not directory:
            return ()
        entry = directory.entries[0]
        suffix = entry.account.account_id[-3:] if len(entry.account.account_id) > 3 else ""
        values = [
            f"T-Invest   ·   {directory.environment.name}   ·   {entry.access.value}",
            self._Say("Account", "Счёт") + "    ***" + (suffix if suffix.isalnum() else ""),
            self._Say("Status     Open", "Статус    Открыт"),
            self._Say("Portfolio  ", "Портфель  ") + _Money(self._portfolio.get("totalAmountPortfolio")),
            self._Say("Cash       ", "Валюта    ") + _Money(self._portfolio.get("totalAmountCurrencies")),
            self._Say("Positions  ", "Позиций   ") + str(len(self._portfolio.get("positions", ()))),
            self._Say("mode   Change account profile", "mode   Сменить профиль счёта"),
        ]
        return Box(values, width, height)

    def Frame(self, view: str, width: int, height: int) -> tuple[str, tuple[str, ...]]:
        """Take one coherent frame without waiting on the network."""

        with self._lock:
            view = "stops" if self._stops and view == "orders" else view
            self._view = view
            ru = self._lang == "ru"
            if self._failed:
                return "STOPPED", (self._Say("Check account permissions.", "Проверьте права счёта."),)
            mode = self._Say("PAUSED | resume to reconnect", "ПАУЗА · resume") if self._paused else self._mode
            now = monotonic()
            status = [mode]
            observations = ((self._Say("Portfolio", "Портфель"), "overview"), (self._Say("Feed", "Поток"), "feed"),
                            (self._Say("Activity", "Операции"), view if view in _ACTIVITY else ""))
            for label, key in observations:
                if key in self._observed:
                    age = int(now - self._observed[key])
                    stale = " STALE" if age > (45 if key == "feed" else 75) else ""
                    status.append(f"{label} {age}s{stale}")
            info = "  │  ".join(status)
            if self._notice:
                info = mode + "  │  " + self._notice
            if view in ("palette", "help"):
                return info, ()
            if view == "trade":
                return info, self._OrderFrame(width, height)
            if view == "account":
                return info, self._Account(width, height)
            if view == "search":
                return info, Search(self._found, self._offset[view], width, height, ru)
            if view == "calendar":
                if self._WaitingCoupons():
                    info += self._Say("  │  Loading coupons", "  │  Загрузка купонов")
                return info, Calendar(self._Events(), self._offset[view], width, height, ru, self._local)
            if view in _ACTIVITY:
                if view not in self._activity:
                    return info, (self._Say("Loading activity…", "Загрузка операций…"),)
                self._shown[view] = tuple(self._activity[view])
                return info, Activity(view, self._activity[view], self._offset[view], width, height, ru, self._local)
            if not self._portfolio:
                return info, (self._Say("Loading portfolio…", "Загрузка портфеля…"),)
            if not self._symbols and view in ("depth", "monitor"):
                return info, (self._Say("No symbols. Try find TICKER.", "Нет бумаг. Введите find ТИКЕР."),)
            book = self._books.get(self._symbols.get(self._symbol, ""), {})
            rows = RenderTable(view, width, height, portfolio=self._portfolio, prices=self._prices, book=book,
                               symbol=self._symbol, symbols=self._symbols, offset=self._offset.get(view, 0),
                               lang=self._lang, local=self._local, instruments=self._instruments, daily=self._daily,
                               grouped=self._group, sort=self._sort, figi=self._figi, breakdown=self._breakdown)
            return info, rows

    def _WaitingCoupons(self) -> list[str]:
        return [r["instrumentUid"] for r in self._portfolio.get("positions", ()) if r.get("instrumentType") == "bond"
                and r.get("instrumentUid") and r["instrumentUid"] not in self._coupons]

    def _Enrich(self) -> None:
        """Pace supplementary reads separately from quote delivery. A failed lookup cannot stop the stream."""

        with self._lock:
            if self._paused or self._failed or self._stop.is_set():
                return
            query = self._query
            uids = tuple(dict.fromkeys((self._symbols.get(self._symbol, ""), *self._symbols.values(),
                                        *(r.get("instrumentUid", "") for r in self._portfolio.get("positions", [])))))
            waiting = self._WaitingCoupons() if self._view == "calendar" else []
            now = monotonic()
            details = [uid for uid in uids if uid and uid not in self._instruments
                       and now - self._observed.get("lookup:" + uid, -120) >= 60]
            days = [uid for uid in self._symbols.values() if now - self._observed.get("day:" + uid, -120) >= 60]
        key = ""
        try:
            if query:
                verb, value = query
                needle, _, venue = value.upper().partition(":")
                found = self.market.Find(value.upper())
                exact = [row for row in found if row.get("ticker", "").upper() == needle
                         and (not venue or row.get("classCode") == venue)]
                with self._lock:
                    if query != self._query:
                        return
                    self._query = None
                    self._found = exact + [row for row in found if row not in exact]
                    self._offset["search"] = 0
                    self._notice = "" if found else self._Say("No matches", "Нет совпадений")
                    if verb in ("fav", "depth") and len(exact) == 1:
                        self._Favorite(exact[0])
                    elif verb in ("fav", "depth") and found:
                        self._notice = self._Say("Select venue: 8 → ↑ ↓ → Enter", "Выберите площадку: 8 → ↑ ↓ → Enter")
            elif waiting and now - self._observed.get("coupons:" + waiting[0], -120) > 60:
                key = "coupons:" + waiting[0]
                payments = self.market.Coupons(waiting[0])
                with self._lock:
                    self._coupons[waiting[0]] = payments
            elif details:
                key = "lookup:" + details[0]
                instrument = self.market.Instrument(details[0])
                with self._lock:
                    self._instruments[details[0]] = instrument
            elif days and self._view == "monitor":
                key = "day:" + days[0]
                daily = self.market.Daily(days[0])
                with self._lock:
                    self._daily[days[0]] = daily
                    self._observed[key] = monotonic()
        except _ERRORS:
            with self._lock:
                if query == self._query:
                    self._query = None
                if key:
                    self._observed[key] = monotonic()
                self._notice = self._Say("Some reference data unavailable", "Часть справочных данных недоступна")

    def _Receive(self, raw: str | bytes, ids: tuple[str, ...], pending: set[str]) -> None:
        """Check acknowledgements, then associate updates by UID only."""

        event = json.loads(raw)
        if "error" in event:
            raise ValueError
        for key in _ACKS.keys() & event.keys():
            ack = event[key][_ACKS[key]]
            if ({row["instrumentUid"] for row in ack} != set(ids)
                    or any(row["subscriptionStatus"] != "SUBSCRIPTION_STATUS_SUCCESS" for row in ack)):
                raise ValueError
            pending.discard(key)
        with self._lock:
            if self._paused:
                return
            for key, target in (("orderbook", self._books), ("lastPrice", self._prices)):
                row = event.get(key, {})
                uid = row.get("instrumentUid")
                if uid in ids:
                    if key == "orderbook" and row.get("isConsistent") is not True:
                        self._books.pop(uid, None)
                    else:
                        target[uid] = row
            self._observed["feed"] = monotonic()
            if not pending:
                self._mode = "STREAM"

    def _Run(self) -> None:
        """Limit polling independently of the UI frame rate. Recheck access on every portfolio refresh."""

        stream: Any = None
        pending: set[str] = set()
        ids: tuple[str, ...] = ()
        next_account = next_poll = retry_stream = deadline = last_attempt = next_aux = 0.0
        while not self._stop.is_set():
            now = monotonic()
            with self._lock:
                paused, view = self._paused, self._view
                refresh = self._refresh and now - last_attempt >= 5 and not paused
                if refresh:
                    self._refresh = False
            if paused:
                if stream is not None:
                    with suppress(Exception):
                        stream.close()
                    stream = None
                next_account = next_poll = retry_stream = 0
                self._stop.wait(0.25)
                continue
            try:
                if now >= next_account or refresh:
                    last_attempt = now
                    if next_account or self._portfolio:
                        self.market.Verify()
                    portfolio = self.market.Portfolio()
                    symbols = _Symbols(portfolio)
                    with self._lock:
                        if self._paused:
                            continue
                        for name, uid in self._favorites.items():
                            if len(symbols) < 30:
                                symbols.setdefault(name, uid)
                        if self._symbols.get(self._symbol) != symbols.get(self._symbol):
                            self.Leave("trade")
                            self._trade = None
                        self._portfolio, self._symbols = portfolio, symbols
                        if self._symbol not in symbols:
                            self._Select(next(iter(symbols), ""))
                        self._observed["overview"] = monotonic()
                    next_account = now + 60
                    next_poll = 0
                if now >= next_aux:
                    self._Enrich()
                    next_aux = monotonic() + 0.25
                with self._lock:
                    current = tuple(self._symbols.values())
                    if not current:
                        self._mode = "No subscriptions"
                    if current != ids:
                        self._prices.clear()
                        self._books.clear()
                        self._mode = "Connecting" if current else "No subscriptions"
                if current != ids:
                    ids = current
                    if stream is not None:
                        with suppress(Exception):
                            stream.close()
                        stream = None
                    next_poll = retry_stream = 0
                if self._stop.is_set() or self._paused:
                    continue
                if view in _ACTIVITY and (refresh or now - self._observed.get(view, -60) >= 60):
                    data = self.market.Activity(view)
                    with self._lock:
                        if not self._paused:
                            self._activity[view] = data
                            self._observed[view] = monotonic()
                            self._offset[view] = 0
                if not ids or self._stop.is_set() or self._paused:
                    self._stop.wait(0.25)
                    continue
                with self._lock:
                    uid = self._symbols.get(self._symbol, "")
                    if uid not in ids:
                        continue
                    needs_book = uid not in self._books
                if now >= next_poll and (not stream or needs_book or refresh):
                    prices = self.market.Prices(ids) if not stream or refresh else None
                    if self._stop.is_set() or self._paused:
                        continue
                    book = self.market.Book(uid)
                    with self._lock:
                        if self._paused:
                            continue
                        if prices is not None:
                            self._prices = prices
                        if not stream:
                            self._books.clear()
                        self._books[uid] = book
                        self._observed["feed"] = monotonic()
                        if stream is None:
                            self._mode = "POLL 3s"
                    next_poll = monotonic() + 3
                if stream is None and now >= retry_stream and not self._stop.is_set():
                    try:
                        stream = self.market.Subscribe(ids)
                        pending = set(_ACKS)
                        deadline = monotonic() + 8
                    except ImportError:
                        retry_stream = float("inf")
                    except ScopeError:
                        raise
                    except Exception:  # noqa: BLE001 - optional WS client has version-specific connection errors
                        retry_stream = monotonic() + 60
                if stream is None:
                    self._stop.wait(0.25)
                    continue
                try:
                    if monotonic() > deadline:
                        raise ValueError
                    try:
                        raw = stream.recv(timeout=0.25)
                    except TimeoutError:
                        continue
                    self._Receive(raw, ids, pending)
                    if not pending:
                        deadline = monotonic() + 45
                except Exception:  # noqa: BLE001 - discard failed optional stream and its entire book snapshot
                    with suppress(Exception):
                        stream.close()
                    stream = None
                    retry_stream = monotonic() + 60
                    with self._lock:
                        self._books.clear()
                        self.Leave("trade")
                        self._mode = "STALE | Reconnecting"
            except ScopeError:
                with self._lock:
                    self.Leave("trade")
                    self._failed = True
                break
            except _ERRORS:
                with self._lock:
                    self.Leave("trade")
                    self._mode = "STALE | Retry in 10s"
                if stream is not None:
                    with suppress(Exception):
                        stream.close()
                    stream = None
                self._stop.wait(10)
                next_account = next_poll = 0
        if stream is not None:
            with suppress(Exception):
                stream.close()


def RunLive(*, profile: Any = None, lang: str = "en") -> int:
    """Open one verified account, returning to the picker only after closing the preceding session."""

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return 2
    try:
        screen = import_module("tksbrokerapi.terminal_screen")
        workspace = import_module("tksbrokerapi.terminal_workspace").Workspace()
        if not hasattr(workspace, "BindProfile"):
            raise ImportError
    except (AttributeError, ImportError):
        print("Install a matching build with the full-screen workspace.", file=sys.stderr)
        return 2
    try:
        token = os.environ.get("TKS_READONLY_TOKEN", "") if profile is None else profile.token
        account = os.environ.get("TKS_ACCOUNT_ID", "") if profile is None else profile.account_id
        mode = "readonly" if profile is None else profile.mode
        market = ReadOnlyMarket(token, account, mode=mode)
        directory = market.Verify()
        executor = None
        if mode in ("live", "sandbox"):
            desk = import_module("tksbrokerapi.terminal_execution")
            executor = desk.Execution(ExecutionMarket(token, market.account_id, mode=mode))
        if profile is not None and profile.save:
            saved = import_module("tksbrokerapi.terminal_profiles").Persist(profile)
            if not saved:
                print("Token was not saved. This session will use it only in memory.", file=sys.stderr)
        source = LiveSession(market, executor)
        workspace.BindProfile(directory, source, mode)
        if lang == "ru":
            workspace.language = lang
            source.Handle("overview", "lang ru")
        source.Start()
        result = screen.RunScreen(workspace)
        if workspace.switch_profile:
            return 76 if workspace.language == "ru" else 75
        if result is not None:
            return int(result)
        print("An interactive VT terminal is required.", file=sys.stderr)
    except ScopeError:
        print("Access denied. Check the profile, token permissions and allowed account ID.", file=sys.stderr)
    except _ERRORS:
        print("Session unavailable. Check the connection and the matching terminal installation.", file=sys.stderr)
    finally:
        workspace.Close()
    return 2
