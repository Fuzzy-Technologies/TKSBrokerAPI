"""Exercise paper tickets with synthetic broker-shaped snapshots only."""

from decimal import Decimal
from typing import Any

from tksbrokerapi.terminal_trade import TradePanel

_TERMS: dict[str, Any] = {
    "ticker": "AAA", "uid": "synthetic", "lot": 10, "currency": "rub",
    "minPriceIncrement": {"units": "0", "nano": 10000000},
}
_BOOK = {
    "instrumentUid": "synthetic", "asks": [{"price": {"units": "100", "nano": 0}, "quantity": "5"}],
    "bids": [{"price": {"units": "99", "nano": 0}, "quantity": "3"}],
}


def _Input(panel: TradePanel, command: str, *, lang: str = "en") -> str:
    """Enter one command and inspect a compact frame."""

    panel.Handle(command, symbol="AAA", instrument=_TERMS, book=_BOOK)
    lines = panel.Render(68, 18, lang=lang, symbol="AAA", instrument=_TERMS, book=_BOOK)
    assert all(len(line) <= 68 for line in lines)
    return "\n".join(lines)


def test_TradeGuideAndInstrumentSwitch() -> None:
    """Keep the first example visible and discard a preview when the selected market changes."""

    panel = TradePanel()
    for lang, heading in (("ru", "Примеры команд"), ("en", "Command examples")):
        rows = panel.Render(68, 12, lang=lang, symbol="AAA", instrument=_TERMS, book=_BOOK)
        assert heading in rows and "buy 1 market" in rows[rows.index(heading) + 1]
        assert len(rows) <= 12 and all(len(row) <= 68 for row in rows)

    _Input(panel, "buy 1 market")
    rows = panel.Render(68, 12, lang="en", symbol="AAA", instrument=dict(_TERMS, uid="other"), book=_BOOK)
    assert "Bid —" in rows[1] and "Ask —" in rows[1]
    assert "No current" in "\n".join(rows)
    assert not panel.Preview(symbol="AAA", instrument=_TERMS)


def test_TradePanel() -> None:
    """Keep lots distinct from units and consume each book level once per split."""

    panel = TradePanel()
    preview = _Input(panel, "split buy 11 4 limit 100")
    assert "110 units" in preview and "PAPER ONLY" in preview
    legs = panel.Preview(symbol="AAA", instrument=_TERMS)
    assert [leg["lots"] for leg in legs] == [4, 4, 3]
    legs[0]["lots"] = 100
    status = _Input(panel, "confirm")
    assert "4/4" in status and "1/4" in status and "0/3" in status
    assert "No current" in _Input(panel, "confirm")
    assert not panel.Preview(symbol="AAA", instrument=_TERMS)

    # Replacements and cancellations only affect this panel's simulated orders.
    _Input(panel, "replace 2 2 limit 99")
    assert not panel.Preview(symbol="AAA", instrument=_TERMS)
    assert "replaced" in _Input(panel, "confirm")
    _Input(panel, "cancel 4")
    assert "cancelled" in _Input(panel, "confirm")
    assert "Нет учебных" in _Input(TradePanel(), "status", lang="ru")


def test_ExplicitLevelsAndStops() -> None:
    """Generate exact steps in both directions and preserve native stop/limit order."""

    panel = TradePanel()
    for command, expected in (
        ("grid buy 2 100 0.01 3", ["100", "99.99", "99.98"]),
        ("grid sell 2 100 0.01 3", ["100", "100.01", "100.02"]),
        ("grid buy 2 levels 100 90 75", ["100", "90", "75"]),
    ):
        _Input(panel, command)
        assert [leg["price"] for leg in panel.Preview(symbol="AAA", instrument=_TERMS)] == list(map(Decimal, expected))

    _Input(panel, "sell 2 stop-limit 97 96")
    assert panel.Preview(symbol="AAA", instrument=_TERMS) == (
        {"side": "sell", "kind": "stop-limit", "lots": 2, "price": Decimal(96), "stop": Decimal(97)},
    )
    for kind in ("stop", "take-profit", "stop-loss"):
        _Input(panel, f"sell 2 {kind} 110")
        assert "0/2  open" in _Input(panel, "confirm")

    _Input(panel, "sell 5 market")
    assert "3/5  expired" in _Input(panel, "confirm")


def test_RejectInvalidOrStaleTicket() -> None:
    """An invalid edit, changed identity, bad book or expiry must not commit a stale ticket."""

    clock = [0.0]
    panel = TradePanel(clock=lambda: clock[0])
    for command in (
        "buy 0 market", "sell 1.5 market", "buy 1 limit 1.001", "buy 1 limit NaN",
        "grid sell 2 10 1 0", "grid buy 2 10 20 2", "grid buy 2 levels 10 10", "split buy 100 1 market",
        "sell 2 stop-limit 99", "buy 1 market\nconfirm", "cancel 2", "send code",
    ):
        _Input(panel, "buy 1 market")
        _Input(panel, command)
        assert not panel.Preview(symbol="AAA", instrument=_TERMS)

    _Input(panel, "buy 1 market")
    assert not panel.Preview(symbol="AAA", instrument=dict(_TERMS, uid="other"))
    panel.Handle("confirm", symbol="AAA", instrument=_TERMS, book=dict(_BOOK, instrumentUid="other"))
    assert "No paper orders" in _Input(panel, "status")
    _Input(panel, "buy 1 market")
    clock[0] += 60
    assert not panel.Preview(symbol="AAA", instrument=_TERMS)
    assert "No current" in _Input(panel, "confirm")
