"""Offline workspace feed acceptance without real providers or wall-clock sleeps."""

from datetime import UTC, datetime, timedelta

from tksbrokerapi.connectors.contract import AccountRef, Environment
from tksbrokerapi.projections import Projection
from tksbrokerapi.terminal_monitor import Monitor, Observation


class Listener:
    """A synthetic FeedWatch with one active listener."""

    Mode = "stream"
    Health = "current"

    def Close(self) -> object:
        """Return a final cancellation handle."""

        self.Health = "cancelled"
        return self


def test_Monitor() -> None:
    """Coalesce a burst, freeze a frame, recover and retire both subscriptions."""

    account = AccountRef("demo", Environment.SANDBOX, "synthetic")
    at = datetime(2026, 1, 1, tzinfo=UTC)
    calls: list[object] = []
    quotes, holdings = Listener(), Listener()
    monitor = Monitor("A", account, {"quotes": quotes, "holdings": holdings},
                      refresh=lambda: calls.append("refresh"), cancel=calls.append)
    for count in range(1, 101):
        row = {"symbol": "AAA", "last": count, "bid": count, "ask": count + 1, "currency": "RUB"}
        projection = Projection("quotes", {"rows": [row]})
        assert monitor.Update(Observation("A", account, at + timedelta(seconds=count), projection, True))
    frame = "\n".join(monitor.Render(80, 24))
    assert "Bid 100  Ask 101" in frame and "AAA  100  100  101" in frame
    monitor.Handle("pause")
    for value in (1, 0):
        projection = Projection("holdings", {"rows": [{"symbol": "AAA", "held": None, "reserved": value, "unit": "lot"}]})
        monitor.Update(Observation("A", account, at, projection, True))
    assert "PAUSED" in monitor.Render(100, 24)[0] and not calls
    monitor.Handle("resume")
    assert "AAA  n/a  0  lot" in monitor.Render(80, 24)
    quotes.Mode, quotes.Health = "poll", "stale"
    assert "POLL | STALE" in monitor.Render(80, 24)[1]
    quotes.Health = "current"
    assert "POLL | CURRENT" in monitor.Render(80, 24)[1]
    assert not monitor.Update(Observation("retired", account, at, projection, True))
    assert not calls
    monitor.Handle("refresh")
    monitor.Close()
    monitor.Close()
    assert calls == ["refresh", holdings, quotes] and not monitor.Render(80, 24)
    assert not monitor.Update(Observation("A", account, at, projection, True))
