"""Exercise the headless chart through workspace keys and immutable provider snapshots."""

from dataclasses import replace
from datetime import timedelta

from tksbrokerapi.connectors.contract import NativeIdentifier
from tksbrokerapi.terminal_chart import DemoChart


def test_ChartNavigation() -> None:
    """Inspect sparse bars, exact volume, both markers and gaps at terminal sizes."""

    chart = DemoChart()
    full = chart.Render(80, 24)
    assert "B" in full[-4] and "S" in full[-4] and "?" in full[-5]
    assert "C 109 RUB" in full[2] and "SMA2 108.5" in full[3]
    chart.Handle("home")
    assert "warm-up" in chart.Render(80, 24)[3]
    chart.Handle("right")
    inspector = chart.Render(80, 24)[1:4]
    assert "SMA2 101.5" in inspector[2]
    for key in ("+", "+", "+", "-"):
        chart.Handle(key)
        resized = chart.Render(56, 14)
        assert len(resized) <= 14 and all(len(line) <= 56 for line in resized)
        assert resized[1:4] == inspector
    for _ in range(5):
        chart.Handle("l")
    assert "unavailable" in chart.Render(80, 24)[3]
    chart.Handle("i")
    assert "off" in chart.Render(80, 24)[3]
    chart.Handle("r")
    assert chart.Render(80, 24) == full


def test_ChartRefresh() -> None:
    """Retired sessions and unrelated instruments cannot replace a stale snapshot."""

    chart = DemoChart()
    data = chart.Snapshot
    assert chart.Refresh(replace(data, stale=True))
    assert "STALE" in chart.Render(30, 10)[0]
    assert not chart.Refresh(data)
    scope = data.request.scope
    newer = replace(scope, observed_at=scope.observed_at + timedelta(seconds=1))
    updated = replace(data, request=replace(data.request, scope=newer))
    assert not chart.Refresh(replace(updated, session=data.session + 1))
    other = replace(data.request.instrument, primary=NativeIdentifier("ticker", "BBB"))
    assert not chart.Refresh(replace(
        updated, request=replace(updated.request, instrument=other),
        bars=tuple(replace(bar, instrument=other) for bar in data.bars),
    ))
    assert chart.Refresh(updated)
    assert not chart.Refresh(data)
    assert chart.Snapshot is updated
