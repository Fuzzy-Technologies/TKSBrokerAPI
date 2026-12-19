"""Display reconciled projections on the UI thread, independently of feed frequency."""

from collections.abc import Callable, Mapping
from contextlib import ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Protocol

from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.projections import Projection


class Watch(Protocol):
    """Read local FeedWatch state without claiming a network read."""

    @property
    def Health(self) -> str:
        """Return the host's current health label."""
        ...

    @property
    def Mode(self) -> str | None:
        """Return stream, poll or unavailable."""
        ...

    def Close(self) -> object | None:
        """Release one listener and return an optional upstream cancellation."""
        ...


@dataclass(frozen=True, slots=True)
class Observation:
    """One reconciled projection bound to its original account and session."""

    session: str = field(repr=False)
    account: AccountRef = field(repr=False)
    received_at: datetime
    projection: Projection
    usable: bool


_FIELDS = {
    "quotes": ("symbol", "last", "bid", "ask", "currency"),
    "holdings": ("symbol", "held", "reserved", "unit"),
    "orders": ("symbol", "side", "remaining", "unit"),
}


def _Value(row: Mapping[str, object], key: str) -> str:
    """Preserve exact provider units and confirmed zeros without inferring missing amounts."""

    value = row.get(key)
    text = str(value)
    return text if value is not None and text.isprintable() else "n/a"


def _Detach(watch: Watch, cancel: Callable[[object], None]) -> None:
    """Cancel the transport only after its final shared view closes."""

    attempt = watch.Close()
    if attempt is not None:
        cancel(attempt)


class Monitor:
    """One latest value per topic. Serialize updates and keyboard events on the UI thread."""

    def __init__(
        self, session: str, account: AccountRef, watches: Mapping[str, Watch], *,
        refresh: Callable[[], None], cancel: Callable[[object], None],
    ) -> None:
        """Take ownership of watches for a single session. The workspace owns the masked banner."""

        if not session or not watches or not watches.keys() <= _FIELDS.keys():
            raise ValueError("Invalid monitor scope")
        self._session = session
        self._account = account
        self._watches = dict(watches)
        self._refresh = refresh
        self._cleanup = ExitStack()
        for watch in self._watches.values():
            self._cleanup.callback(_Detach, watch, cancel)
        self._latest: dict[str, Observation] = {}
        self._held: dict[str, Observation] | None = None
        self._selected = 0
        self._closed = False

    def Update(self, event: Observation) -> bool:
        """Accept complete replacement snapshots from this registration, including stale markers."""

        name = event.projection.name
        if self._closed or event.session != self._session or event.account != self._account or name not in self._watches:
            return False
        previous = self._latest.get(name)
        if event.received_at.utcoffset() is None or (previous and event.received_at < previous.received_at):
            return False
        rows = event.projection.data.get("rows")
        if event.usable is not True or type(rows) is not tuple or not all(isinstance(row, Mapping) for row in rows):
            event = Observation(event.session, event.account, event.received_at, Projection(name, {"rows": ()}), False)
        self._latest[name] = event
        return True

    def Handle(self, key: str) -> None:
        """Pause the presentation only. Explicit refresh goes through the host's rate policy."""

        if self._closed:
            return
        if key == "pause" and self._held is None:
            self._held = self._latest.copy()
        elif key == "resume":
            self._held = None
        elif key == "refresh":
            self._refresh()
        elif key in ("up", "down"):
            self._selected = max(0, self._selected + (1 if key == "down" else -1))

    def Render(self, width: int, height: int) -> tuple[str, ...]:
        """Render the watchlist and selected bid/ask from exactly the same observation."""

        if width <= 0 or height <= 0 or self._closed:
            return ()
        data = self._held if self._held is not None else self._latest
        lines = ["PAUSED   resume" if self._held is not None else "Monitoring   pause / refresh   up / down"]
        for name, watch in self._watches.items():
            event = data.get(name)
            health = watch.Health
            mode = {"poll": "POLL", "stream": "STREAM"}.get(watch.Mode or "", "UNAVAILABLE")
            permitted = health in ("current", "stale") and mode != "UNAVAILABLE"
            status = "CURRENT" if health == "current" and event and event.usable and self._held is None else "STALE"
            at = event.received_at.isoformat() if event and permitted else "unknown"
            lines.append(f"{name} | {mode} | {status if permitted else 'UNAVAILABLE'} | {at}")
            if not permitted or event is None or not event.usable:
                lines.append("Unavailable")
                continue
            rows = event.projection.data["rows"]
            if not isinstance(rows, tuple) or not rows:
                lines.append("Empty")
                continue
            fields = _FIELDS[name]
            start = 0
            if name == "quotes":
                selected = min(self._selected, len(rows) - 1)
                row = rows[selected]
                lines.append("Book {}  Bid {}  Ask {}  {}".format(
                    *(_Value(row, key) for key in ("symbol", "bid", "ask", "currency"))
                ))
                start = max(0, selected - 2)
            lines.append("  ".join(fields))
            for row in rows[start:start + min(5, height)]:
                lines.append("  ".join(_Value(row, key) for key in fields))
        return tuple(line[:width] for line in lines[:height])

    def Close(self) -> None:
        """Retire the session before detaching, even if an upstream cancellation fails."""

        self._closed = True
        self._latest.clear()
        self._held = None
        self._cleanup.close()


class _DemoWatch:
    """Represent a local replay without registering an actual feed."""

    Mode = "poll"
    Health = "current"

    def Close(self) -> None:
        """Retire the simulated subscription."""

        self.Health = "cancelled"


def DemoMonitor() -> Monitor:
    """Step fixed observations forward on explicit refresh, including a stale interval."""

    account = AccountRef("DEMO", Environment.SANDBOX, "synthetic-001")
    watches = {name: _DemoWatch() for name in _FIELDS}
    step = 0

    def Refresh() -> None:
        """Repeat a four-step scenario with a gap before recovery."""

        nonlocal step
        at = datetime(2026, 1, 1, tzinfo=UTC) + timedelta(seconds=step)
        bid = 99 + step % 4
        watches["quotes"].Health = "stale" if step % 4 == 2 else "current"
        rows = {
            "quotes": [{"symbol": "AAA", "last": bid + 1, "bid": bid, "ask": bid + 2, "currency": "RUB"}],
            "holdings": [{"symbol": "AAA", "held": 2, "reserved": 0, "unit": "share"}],
            "orders": [],
        }
        for name, items in rows.items():
            if watches[name].Health == "current":
                monitor.Update(Observation("fixture", account, at, Projection(name, {"rows": items}), True))
        step += 1

    monitor = Monitor("fixture", account, watches, refresh=Refresh, cancel=lambda _: None)
    Refresh()
    return monitor
