"""An opt-in read-only terminal. One worker owns all broker I/O and feeds bounded snapshots."""

import json
import os
import re
import sys
from contextlib import suppress
from http.client import HTTPException
from importlib import import_module
from threading import Event, Lock, Thread
from time import monotonic
from typing import Any

from tksbrokerapi.connectors.tinvest.terminal import ReadOnlyMarket, Row, ScopeError
from tksbrokerapi.terminal_tables import RenderTable, _Money, _Text

_ACTIVITY = ("orders", "history")
_ACKS = {"subscribeOrderBookResponse": "orderBookSubscriptions", "subscribeLastPriceResponse": "lastPriceSubscriptions"}


def _Symbols(portfolio: Row) -> dict[str, str]:
    """Only provide local completion for unambiguous held instruments."""

    names: dict[str, set[str]] = {}
    for item in portfolio["positions"]:
        ticker, uid = item.get("ticker"), item.get("instrumentUid")
        if (item.get("instrumentType") != "currency" and isinstance(ticker, str)
                and re.fullmatch(r"[a-zA-Z0-9._@-]{1,32}", ticker) and isinstance(uid, str) and uid):
            names.setdefault(ticker.upper(), set()).add(uid)
    unique = [(key, next(iter(ids))) for key, ids in names.items() if len(ids) == 1]
    return dict(unique[:30])


def _Activity(view: str, rows: list[Row], offset: int, width: int, height: int) -> tuple[str, ...]:
    """Display recent account activity without identifiers or free-form broker text."""

    if width < 40 or height < 4:
        return ("Enlarge the terminal to view activity.",)
    orders = view == "orders"
    lines = ["Ticker        Side        Filled / requested lots" if orders else
             "Date UTC           Ticker       Operation                Payment"]
    for row in rows[offset:offset + height - 4]:
        ticker = _Text(row.get("ticker"))[:12]
        if orders:
            side = _Text(row.get("direction")).removeprefix("ORDER_DIRECTION_")
            lots = " / ".join(_Text(str(row.get(key, "—"))) for key in ("lotsExecuted", "lotsRequested"))
            lines.append(f"{ticker:<13} {side:<11} {lots}")
        else:
            stamp = _Text(row.get("date"))[:16].replace("T", " ")
            kind = _Text(row.get("type")).removeprefix("OPERATION_TYPE_")
            money = _Money(row.get("payment"))
            prefix = f"{stamp:<18} {ticker:<12} "
            field = max(1, width - len(prefix) - len(money) - 5)
            lines.append(prefix + kind[:field].ljust(field) + " " + money)
    if not rows:
        lines.append("No open orders" if orders else "No recent operations")
    edge = "─" * (width - 2)
    result = ["┌" + edge + "┐"]
    for i, line in enumerate(lines):
        result.append("│ " + line[:width - 4].ljust(width - 4) + " │")
        if not i:
            result.append("├" + edge + "┤")
    result.append("└" + f"─ ↑ ↓  Scroll  ·  {len(rows)} rows ".ljust(width - 2, "─") + "┘")
    return tuple(result[:height])


class LiveSession:
    """Hold only the current account snapshot, portfolio prices and ten levels per instrument."""

    def __init__(self, market: ReadOnlyMarket) -> None:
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

    def Start(self) -> None:
        """Start the single reader after the UI has bound the verified account."""

        self._worker.start()

    def Close(self) -> None:
        """Signal cancellation even when the network is unavailable."""

        self._stop.set()
        if self._worker.is_alive():
            self._worker.join(timeout=1.6)

    def Commands(self) -> tuple[str, ...]:
        """Never pass a user's free text to the provider."""

        with self._lock:
            return ("refresh", "pause", "resume", *(f"depth {key.lower()}" for key in self._symbols))

    def Handle(self, view: str, key: str) -> None:
        """Select locally and coalesce repeated refresh requests."""

        with self._lock:
            if key in ("up", "down"):
                step = 1 if key == "down" else -1
                if view in _ACTIVITY:
                    last = len(self._activity.get(view, [])) - 1
                    self._offset[view] = max(0, min(self._offset[view] + step, last))
                elif self._symbol:
                    names = tuple(self._symbols)
                    self._symbol = names[(names.index(self._symbol) + step) % len(names)]
            elif key.startswith("depth ") and key[6:].upper() in self._symbols:
                self._symbol = key[6:].upper()
            elif key == "pause":
                self._paused = True
            elif key == "resume":
                self._paused = False
                self._refresh = True
            elif key == "refresh":
                self._refresh = True

    def Frame(self, view: str, width: int, height: int) -> tuple[str, tuple[str, ...]]:
        """Take one coherent frame without waiting on the network."""

        with self._lock:
            self._view = view
            if self._failed:
                return "STOPPED | Account verification failed", ("Exit and check read-only access.",)
            mode = "PAUSED | resume to reconnect" if self._paused else self._mode
            now = monotonic()
            status = [mode]
            observations = (("Portfolio", "overview"), ("Feed", "feed"), ("Activity", view if view in _ACTIVITY else ""))
            for label, key in observations:
                if key in self._observed:
                    age = int(now - self._observed[key])
                    stale = " STALE" if age > (45 if key == "feed" else 75) else ""
                    status.append(f"{label} {age}s{stale}")
            info = "  │  ".join(status)
            if view in _ACTIVITY:
                if view not in self._activity:
                    return info, ("Waiting for activity…",)
                return info, _Activity(view, self._activity[view], self._offset[view], width, height)
            if not self._portfolio:
                return info, ("Loading portfolio…",)
            if not self._symbols and view in ("depth", "monitor"):
                return info, ("No eligible portfolio symbols.",)
            book = self._books.get(self._symbols.get(self._symbol, ""), {})
            def Table(kind: str, space: int) -> tuple[str, ...]:
                """Use spare rows for the selected book without hiding any holdings."""

                return RenderTable(kind, width, space, portfolio=self._portfolio, prices=self._prices, book=book,
                                   symbol=self._symbol, symbols=self._symbols)

            rows = Table(view, height)
            spare = height - len(rows) - 1
            if view in ("monitor", "overview") and book and spare >= 10:
                rows = (*rows, "", *Table("depth", spare))
            return info, rows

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
        next_account = next_poll = retry_stream = deadline = last_attempt = 0.0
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
                    changed = tuple(symbols.values()) != ids
                    ids = tuple(symbols.values())
                    with self._lock:
                        if self._paused:
                            continue
                        self._portfolio, self._symbols = portfolio, symbols
                        if self._symbol not in symbols:
                            self._symbol = next(iter(symbols), "")
                        self._observed["overview"] = monotonic()
                        if changed:
                            self._prices.clear()
                            self._books.clear()
                        if not ids:
                            self._mode = "No subscriptions"
                    if changed and stream is not None:
                        stream.close()
                        stream = None
                    next_account = now + 60
                    next_poll = 0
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
                    uid = self._symbols[self._symbol]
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
                        self._mode = "STALE | Reconnecting"
            except ScopeError:
                with self._lock:
                    self._failed = True
                break
            except (OSError, HTTPException, LookupError, TypeError, ValueError, AttributeError):
                with self._lock:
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


def RunLive() -> int:
    """Open only the explicit VT view. Never fall back to an ambient trading token."""

    if not sys.stdin.isatty() or not sys.stdout.isatty():
        return 2
    try:
        screen = import_module("tksbrokerapi.terminal_screen")
        workspace = import_module("tksbrokerapi.terminal_workspace").Workspace()
        if not hasattr(workspace, "BindLive"):
            raise ImportError
    except (AttributeError, ImportError):
        print("Install a matching build with the full-screen workspace.", file=sys.stderr)
        return 2
    try:
        market = ReadOnlyMarket(os.environ.get("TKS_READONLY_TOKEN", ""), os.environ.get("TKS_ACCOUNT_ID", ""))
        directory = market.Verify()
        source = LiveSession(market)
        workspace.BindLive(directory, source)
        source.Start()
        result = screen.RunScreen(workspace)
        if result is not None:
            return int(result)
        print("Live viewing requires a full-screen VT terminal.", file=sys.stderr)
    except ScopeError:
        print("Live access denied. Check TKS_READONLY_TOKEN and the single allowed TKS_ACCOUNT_ID.", file=sys.stderr)
    except (OSError, HTTPException, LookupError, TypeError, ValueError, AttributeError):
        print("Live view unavailable. Check the connection and the matching terminal installation.", file=sys.stderr)
    finally:
        workspace.Close()
    return 2
