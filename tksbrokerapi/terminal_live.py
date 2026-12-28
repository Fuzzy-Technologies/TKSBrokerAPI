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
from tksbrokerapi.terminal_account import PAGES, Account
from tksbrokerapi.terminal_catalogue import Activity, Calendar, Search
from tksbrokerapi.terminal_positions import BREAKDOWNS, Allocation, Positions
from tksbrokerapi.terminal_positions import Text as _Text
from tksbrokerapi.terminal_tables import OrderedRows, RenderTable
from tksbrokerapi.terminal_venues import Groups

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
        self._missing_stream = False
        self._paused = False
        self._refresh = False
        self._failed = False
        self._lang = "en"
        self._local = True
        self._group = self._figi = False
        self._sort = ""
        self._breakdown = "type"
        self._allocation_capacity = 1
        self._offset.update(calendar=0, allocation=0, search=0, account=0)
        self._account_page = "summary"
        self._account_data: dict[str, Row | None] = {}
        self._last_account_row = 0
        self._reveal_until = 0.0
        self._classified: set[str] = set()
        self._instruments: dict[str, Row] = {}
        self._daily: dict[str, Row] = {}
        self._coupons: dict[str, list[Row]] = {}
        self._favorites: dict[str, str] = {}
        self._found: list[Row] = []
        self._venue = 0
        self._query: tuple[str, str] | None = None
        self._notice = ""
        self._stops = False
        self._trade: Any = None
        self._executor = executor
        self._dispatch: Thread | None = None
        self._reviewed = False
        self._shown: dict[str, tuple[Row, ...]] = {}
        self._trade_error = False
        self._at: dict[str, datetime] = {}
        self._report: Any = None
        self._report_name = ""
        self._writer: Thread | None = None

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
        if self._writer:
            self._writer.join()
        self._report = None

    def Commands(self) -> tuple[str, ...]:
        """Offer catalogue and display commands without recording free text in history."""

        with self._lock:
            return ("snapshot", "export", "refresh", "pause", "resume", "group", "figi", "sort", "find", "fav", "unfav", "stops",
                    "account id", *(f"account {page}" for page in PAGES),
                    *(f"allocation {key}" for key in BREAKDOWNS),
                    *(f"sort {key}" for key in ("ticker", "name", "type", "qty", "price", "value", "pnl", "pct")),
                    *(f"depth {key.lower()}" for key in self._symbols))

    def Tickers(self) -> tuple[str, ...]:
        """Return local symbols only. Typing never starts a broker request."""

        with self._lock:
            matches = (str(row.get("ticker", "")).upper() for row in self._found)
            return tuple(dict.fromkeys((*self._symbols, *(key for key in matches if _SYMBOL.fullmatch(key)))))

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
        if view == "account":
            self._reveal_until = 0.0
        if view == "orders":
            self._stops = False

    def _Say(self, en: str, ru: str) -> str:
        return ru if self._lang == "ru" else en

    def _Select(self, symbol: str) -> None:
        if symbol != self._symbol:
            self.Leave("trade")
            self._symbol = symbol
            self._trade = None

    def _Favorite(self, row: Row) -> bool:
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
            held = name in _Symbols(self._portfolio)
            if not held:
                self._favorites[name] = uid
            self._symbols[name] = uid
            self._Select(name)
            self._notice = (self._Say("Already held · ", "Уже в портфеле · ") if held else
                            self._Say("★ Added · ", "★ Добавлено · ")) + name
            return True
        return False

    def _Move(self, view: str, step: int) -> None:
        if view in self._offset:
            if view == "allocation":
                rows = Positions(view, self._portfolio, self._symbols, self._prices, self._instruments, self._group, self._sort)
                groups = Allocation(self._portfolio, rows, self._breakdown)
                last = max(0, len(groups or {}) - self._allocation_capacity)
            elif view == "calendar":
                last = len(self._Events()) - 1
            elif view == "account":
                last = self._last_account_row
            elif view == "search":
                self._venue = 0
                last = len(Groups(self._found)) - 1
            else:
                last = len(self._activity.get(view, [])) - 1
            self._offset[view] = max(0, min(min(self._offset[view], last) + step, last))
        elif view in ("depth", "overview", "monitor", "trade"):
            if not self.CanSwitch():
                return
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
            if verb in ("snapshot", "export"):
                self._Export(view, verb, value)
                return None
            if view == "search" and self._found and key in ("left", "right"):
                group = Groups(self._found)[self._offset["search"]]
                self._venue = (self._venue + (1 if key == "right" else -1)) % len(group)
                return None
            if view == "account" and key in ("left", "right"):
                verb, value = "account", PAGES[(PAGES.index(self._account_page) + (1 if key == "right" else -1)) % len(PAGES)]
            elif view == "allocation" and key in ("left", "right"):
                value = BREAKDOWNS[(BREAKDOWNS.index(self._breakdown) + (1 if key == "right" else -1)) % len(BREAKDOWNS)]
                verb = "allocation"
            if verb == "account" and value in (*PAGES, "id"):
                now = monotonic()
                self._reveal_until = now + 15 if value == "id" and now >= self._reveal_until else 0
                self._account_page = "summary" if value == "id" else value
                self._offset["account"] = 0
                return "account"
            if key in ("up", "down"):
                self._Move("stops" if self._stops and view == "orders" else view, 1 if key == "down" else -1)
            elif key == "enter" and view == "search" and self._found:
                group = Groups(self._found)[self._offset["search"]]
                return "monitor" if self._Favorite(group[self._venue]) else None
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
            elif verb == "allocation" and value in BREAKDOWNS:
                self._breakdown = value
                self._offset["allocation"] = 0
                return "allocation"
            elif verb == "depth" and value.upper() in self._symbols:
                self._Select(value.upper())
                return "depth"
            elif verb in ("find", "search", "fav", "depth") and 0 < len(value) <= 80:
                self._found = []
                self._venue = 0
                self._offset["search"] = 0
                self._query = verb, value
                self._notice = self._Say("Searching…", "Поиск…")
                return "search" if verb in ("find", "search") else "monitor"
            elif verb == "unfav":
                ticker = value.upper() or self._symbol
                if ticker in _Symbols(self._portfolio):
                    self._notice = self._Say("Holding · always shown", "Позиция в портфеле · видна всегда")
                elif ticker in self._favorites:
                    del self._favorites[ticker]
                    self._symbols.pop(ticker, None)
                    if ticker == self._symbol:
                        self._Select(next(iter(self._symbols), ""))
                    self._notice = self._Say("Removed · ", "Удалено · ") + ticker
                else:
                    self._notice = self._Say("No such favorite", "Нет в избранном")
                return "monitor"
            elif key == "pause":
                self._reveal_until = 0.0
                self.Leave("trade")
                self._paused = True
            elif key == "resume":
                self._paused = False
                self._refresh = True
            elif key == "refresh":
                self._refresh = True
            elif verb in ("buy", "sell", "grid", "split", "cancel", "replace", "confirm", "clear", "status",
                          "review", "send", "revoke", "amend", "abort", "reconcile"):
                if verb in ("buy", "sell", "grid", "split"):
                    if view == "overview" and self._symbol not in _Symbols(self._portfolio):
                        self._notice = self._Say("Select a holding first (↑↓)", "Сначала выберите позицию (↑↓)")
                        return None
                    if verb in ("buy", "sell") and re.fullmatch(r"[1-9][0-9]*", value):
                        key = f"{verb} {value} market"
                self._Ticket(key)
                return "trade"
            else:
                self._notice = self._Say("Check command arguments. F1 for help.", "Проверьте параметры. F1 — помощь.")
        return None

    def _Capture(self, view: str) -> None:
        """Freeze authorized source rows once. Retire the last snapshot on any unsuccessful selection."""

        from tksbrokerapi.terminal_snapshot import ActivityRows, Holdings, Payments

        self._report = None
        self._report_name = ""
        if self._failed:
            raise ValueError
        reports = import_module("tksbrokerapi.terminal_reports")
        view = "stops" if self._stops and view == "orders" else view
        observed = self._at["overview"]
        if view in ("overview", "allocation"):
            name = "positions" if view == "overview" else "allocation"
            data = Holdings(self._portfolio, self._instruments, self._symbols, self._group, self._sort,
                            self._breakdown if view == "allocation" else "")
        elif view == "calendar" and not self._WaitingCoupons():
            name = "calendar"
            data = Payments(self._Events())
        elif view in _ACTIVITY:
            name = "operations" if view == "history" else "orders"
            observed = self._at[view]
            data = ActivityRows(view, self._activity[view])
        else:
            raise ValueError
        self._report = reports.ReportPanel.Capture(name, data, observed_at=observed)
        self._report_name = f"{view} {observed:%H:%M:%S} UTC"

    def _Export(self, view: str, verb: str, value: str) -> None:
        """Export the frozen data outside the UI thread, never the active connection."""

        if self._writer and self._writer.is_alive():
            self._notice = self._Say("Saving…", "Идёт запись…")
            return
        if verb == "snapshot":
            try:
                self._Capture(view)
            except (*_ERRORS, ImportError):
                self._notice = self._Say("No report available for this view", "Отчёт недоступен для этой вкладки")
                return
            self._notice = self._Say("Frozen · ", "Снимок · ") + self._report_name + "   →   export out.json"
            return
        report = self._report
        if report is None or self._failed:
            self._notice = self._Say("Use snapshot first", "Сначала выполните snapshot")
            return
        if not value:
            self._notice = self._report_name + "  ·  export out.json   .md .csv .xlsx .xml .yaml .html .txt"
            return
        self._notice = self._Say("Saving…", "Идёт запись…")

        def Write() -> None:
            try:
                report.Save(value)
                message = self._Say("Saved · ", "Сохранено · ") + self._report_name
            except FileExistsError:
                message = self._Say("File exists. Use another name.", "Файл уже есть. Выберите другое имя.")
            except Exception:  # noqa: BLE001 - never disclose a private destination or report in diagnostics
                message = self._Say("Check destination and format", "Проверьте путь и формат")
            with self._lock:
                self._notice = message

        self._writer = Thread(target=Write, name="tks-export", daemon=False)
        self._writer.start()

    def _Events(self) -> list[Row]:
        """Include known coupon amounts and identify maturity separately from redemption value."""

        events: list[Row] = []
        now = datetime.now(UTC)
        for row in self._portfolio.get("positions", []):
            if row.get("instrumentType") != "bond":
                continue
            uid = row.get("instrumentUid", "")
            symbol = _Text(row.get("ticker"))
            info = self._instruments.get(uid, {})
            name = _Text(info.get("name") or row.get("name") or info.get("issuerName") or info.get("borrowName"))
            issue = {"uid": uid, "symbol": symbol, "name": name}
            for entry in self._coupons.get(uid, []):
                events.append({**issue, "date": entry.get("couponDate", ""), "amount": entry.get("payOneBond")})
            if stamp := info.get("maturityDate"):
                with suppress(ValueError, TypeError):
                    if now <= datetime.fromisoformat(stamp) <= now + timedelta(days=365):
                        events.append({**issue, "date": stamp, "maturity": True,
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

    def Frame(self, view: str, width: int, height: int) -> tuple[str, tuple[str, ...]]:
        """Take one coherent frame without waiting on the network."""

        with self._lock:
            view = "stops" if self._stops and view == "orders" else view
            if view != "account" or self._failed:
                self._reveal_until = 0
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
            if self._missing_stream and not self._paused and mode.startswith("POLL") and not any("STALE" in s for s in status):
                hint = self._Say("For streaming install", "Для стриминга установите") + " tksbrokerapi[terminal]"
                status.insert(1, hint)
            info = "  │  ".join(status)
            if self._notice:
                info = mode + "  │  " + self._notice
            if view in ("palette", "help"):
                return info, ()
            if view == "trade":
                return info, self._OrderFrame(width, height)
            if view == "account":
                lines, self._last_account_row = Account(
                    self.market, self._portfolio, self._account_data, self._account_page,
                    self._reveal_until - now, self._offset["account"], width, height, ru, self._local,
                )
                self._offset["account"] = min(self._last_account_row, self._offset["account"])
                return info, lines
            if view == "search":
                return info, Search(self._found, self._offset[view], width, height, ru, self._venue)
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
            if view == "allocation":
                self._allocation_capacity = max(1, height - 4 - (2 if width >= 60 and height >= 10 else 0))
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
            pages = {"summary": ("info",), "access": ("info",), "margin": ("margin", "fees"), "limits": ("limits",)}
            wanted = pages[self._account_page] if self._view == "account" else ()
            account_key = next((name for name in wanted if now - self._observed.get("account:" + name, -120) >= 60), "")
            categories = [uid for uid in uids if uid in self._instruments and uid not in self._classified
                          and now - self._observed.get("classify:" + uid, -120) >= 60] if self._view == "allocation" else []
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
                    self._venue = 0
                    self._notice = "" if found else self._Say("No matches", "Нет совпадений")
                    if verb in ("fav", "depth") and len(exact) == 1 and self._view != "trade" and self.CanSwitch():
                        self._Favorite(exact[0])
                    elif verb in ("fav", "depth") and found:
                        self._notice = self._Say("Select board: 8 → ↑↓ ←→ → Enter", "Выберите режим: 8 → ↑↓ ←→ → Enter")
            elif account_key:
                try:
                    details_response = self.market.AccountDetails(account_key)
                except (*_ERRORS, ScopeError):
                    details_response = None
                with self._lock:
                    self._account_data[account_key] = details_response
                    self._observed["account:" + account_key] = monotonic()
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
            elif categories:
                uid = categories[0]
                key = "classify:" + uid
                try:
                    extra = self.market.AllocationDetails(self._instruments[uid])
                except ScopeError:
                    extra = {}
                with self._lock:
                    self._instruments[uid] = {**self._instruments[uid], **extra}
                    self._classified.add(uid)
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
                        self._at["overview"] = datetime.now(UTC)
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
                            self._at[view] = datetime.now(UTC)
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
                        self._missing_stream = False
                        pending = set(_ACKS)
                        deadline = monotonic() + 8
                    except ImportError:
                        self._missing_stream = True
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
        workspace.BindProfile(directory, source, mode, auto_selected=mode == "sandbox" and not account)
        if lang == "ru":
            workspace.language = lang
            source.Handle("overview", "lang ru")
        source.Start()
        result = screen.RunScreen(workspace)
        if workspace.switch_profile:
            return (77 if workspace.replace_token else 75) + int(workspace.language == "ru")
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
